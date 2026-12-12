"""Local device controls for durable recording and gallery extraction jobs."""
import json
import os
import subprocess
import sys
from threading import Lock, Thread
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from capture.queue import SegmentQueue
from capture.sessions import RecordingSessions
from capture.settings import CaptureSettings, last_worker_settings, read_settings, save_settings
from .model_registry import models
from .network_camera import CameraInput, get_preview
from .paths import ROOT
from .trajectory_store import trajectory_db


CAMERA_ID = r"^[A-Za-z0-9_-]{1,32}$"


class Start(BaseModel):
    camera: str = Field(pattern=CAMERA_ID)
    modality: Literal["visible", "thermal"]
    mode: Literal["trial", "continuous"]
    connection: CameraInput | None = None
    preview: str | None = Field(default=None, max_length=64)


def start_job(workspace, spec):
    sessions = RecordingSessions(SegmentQueue(workspace / "capture"))
    existing = sessions.status(spec.camera)
    if existing and existing["active"]:
        raise HTTPException(409, "这个机位已有采集任务。")
    if spec.connection is not None:
        config = spec.connection
    elif spec.preview:
        preview = get_preview(spec.preview)
        with preview.lock:
            config = preview.config
            if config is None or preview.failure or preview.stop.is_set():
                raise HTTPException(409, "预览已结束，请重新输入设备密码。")
    else:
        raise HTTPException(422, "请先填入设备账号密码，或连接该机位的网络预览。")
    config.rtsp_url()
    job_id = uuid4().hex
    payload = dict(id=job_id, camera=spec.camera, modality=spec.modality, mode=spec.mode,
                   connection=config.model_dump(mode="json") | {"password": config.password.get_secret_value()})
    python = os.getenv("METAEYE_CAPTURE_PYTHON") or sys.executable
    # A different local Python environment can supply the detector dependencies.
    # Put the trusted project root on sys.path even for embedded Python distributions.
    launch = "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('capture.device_job',run_name='__main__')"
    try:
        process = subprocess.Popen([python, "-c", launch, str(ROOT)], cwd=ROOT,
            env=os.environ | {"METAEYE_WEB_STATE": str(workspace)}, stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), start_new_session=os.name != "nt")
    except OSError:
        raise HTTPException(503, "无法启动采集解释器，请核对 METAEYE_CAPTURE_PYTHON 配置。") from None
    try:
        with process.stdin as pipe:
            pipe.write(json.dumps(payload).encode() + b"\n")
    except OSError:
        process.wait(timeout=5)
        raise HTTPException(503, "采集进程未能接收设备参数。") from None
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        job = sessions.status(spec.camera)
        if job and job["id"] == job_id:
            Thread(target=process.wait, daemon=True).start()
            return job
        code = process.poll()
        if code is not None:
            if code == 4:
                raise HTTPException(409, "这个机位已有采集任务。")
            raise HTTPException(503, "采集进程启动失败，请核对采集环境的项目依赖。")
        time.sleep(0.1)
    process.terminate()
    process.wait(timeout=5)
    raise HTTPException(503, "采集进程启动超时，请检查本机运行环境。")


class Recovery(BaseModel):
    action: Literal["retry", "drain", "reindex"]
    model: str | None = Field(None, max_length=128)
    device: Literal["auto", "cpu", "gpu"] = "auto"
    sha: str | None = Field(None, pattern="^[0-9a-f]{64}$")


def create_router(workspace):
    router = APIRouter(prefix="/api/collection")

    lock = Lock()
    task = {"state": "idle", "detail": ""}

    @router.get("/history")
    def history(camera: str = Query(pattern=CAMERA_ID), page: int = Query(1, ge=1, le=1000000)):
        return RecordingSessions(SegmentQueue(workspace() / "capture")).history(camera, page)

    @router.get("/recovery")
    def recovery():
        with lock:
            return task.copy()

    @router.post("/recovery")
    def recover(body: Recovery):
        root = workspace()
        if body.action == "reindex":
            if not body.sha or not any(m["id"] == body.model and m["trajectory_ready"] for m in models()):
                raise HTTPException(422, "请选择可用的轨迹模型。")
            args = ["reindex", "--model=" + body.model, "--reid-device=" + body.device, "--expected-sha=" + body.sha]
        else:
            args = ["worker", "--drain"]
            if body.action == "retry":
                args.append("--retry-failed")

        def monitor(process):
            # Keep only the last diagnostic even when draining a long queue.
            detail = ""
            with process.stderr as stream:
                for line in stream:
                    detail = line.decode("utf-8", errors="replace").strip()[:300] or detail
            process.wait()
            with lock:
                task.update(state="failed" if process.returncode else "done",
                            detail=(detail or "请查看录像队列和建库环境。")
                            if process.returncode else "任务完成，已刷新录像状态。")

        with lock:
            if task["state"] == "running":
                raise HTTPException(409, "已有补建任务正在执行。")
            python = os.getenv("METAEYE_CAPTURE_PYTHON") or sys.executable
            launch = "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('capture',run_name='__main__')"
            try:
                process = subprocess.Popen([python, "-c", launch, str(ROOT), *args], cwd=ROOT,
                    env=os.environ | {"METAEYE_WEB_STATE": str(root), "PYTHONIOENCODING": "utf-8"},
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError:
                raise HTTPException(503, "无法启动采集解释器，请检查本机采集环境。") from None
            task.update(state="running", detail="正在补建，请稍候…")
            Thread(target=monitor, args=(process,), daemon=True).start()
            return task.copy()

    @router.get("/settings")
    def settings():
        entries = [{"id": model["id"], "name": model["name"], "stage": model["stage"],
                    "ready": model["trajectory_ready"]} for model in models()]
        return {"settings": read_settings(workspace()), "models": entries}

    @router.put("/settings")
    def update_settings(body: CaptureSettings):
        root = workspace()
        if body.model and body.model != read_settings(root).model and not any(m["id"] == body.model for m in models()):
            raise HTTPException(422, "所选模型未登记，请刷新后重选。")
        save_settings(root, body)
        return body

    @router.get("/status")
    def status(camera: str = Query(pattern=CAMERA_ID)):
        root = workspace()
        queue = SegmentQueue(root / "capture")
        sessions = RecordingSessions(queue)
        with trajectory_db(root) as db:
            count, retained = db.execute("""SELECT COALESCE(SUM(t.images),0),COALESCE(SUM(b.tracks),0)
                FROM bundles b JOIN bundle_image_totals t ON t.bundle=b.id WHERE b.camera=?""", (camera,)).fetchone()
        return {"camera": camera, "images": count, "retained": retained, "last_worker_settings": last_worker_settings(root),
                "job": sessions.status(camera), "indexing": queue.indexing_status(camera),
                "detector": sessions.detector_status(camera), "cameras": sessions.cameras()}

    @router.post("/start", status_code=202)
    async def start(request: Request):
        # Pydantic's default validation response may echo rejected credential inputs.
        try:
            spec = Start.model_validate(await request.json())
        except (ValidationError, ValueError, UnicodeError):
            raise HTTPException(422, "请核对机位编号、模式、地址、端口及设备登录信息。") from None
        return await run_in_threadpool(start_job, workspace(), spec)

    @router.post("/{camera}/{job_id}/stop", status_code=202)
    def stop(camera: str, job_id: str):
        sessions = RecordingSessions(SegmentQueue(workspace() / "capture"))
        if not sessions.stop(camera, job_id):
            raise HTTPException(409, "原采集任务已结束，请刷新后查看当前任务。")
        return {"requested": True}

    return router

"""Per-workspace video index and point-level trajectory retrieval."""

from datetime import datetime, timezone
import json
from threading import BoundedSemaphore
from pathlib import Path
from typing import Literal
from tempfile import TemporaryDirectory
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import AwareDatetime, BaseModel, Field


from metaeye.trajectory_schema import MODALITIES, FrameRef
from .recording_window import describe
from .model_registry import artifact_paths
from .reid_preferences import read_preference
from .reid_runtime import artifact_hashes
from .trajectory_results import build_route, recording_page, result_page, save_query, stage_query, update_route
from .trajectory_store import trajectory_db, import_index, jpeg, list_gallery, snapshot_time, utc


class Camera(BaseModel):
    id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    name: str = Field(min_length=1, max_length=40)
    modality: str = Field(pattern=r"^(visible|thermal)$")
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class Connection(BaseModel):
    source: str
    target: str
    min_seconds: int = Field(ge=0, le=3600)
    max_seconds: int = Field(ge=1, le=3600)
    bidirectional: bool = True


class Review(BaseModel):
    track: str
    decision: str = Field(pattern=r"^(confirmed|rejected|pending)$")


def create_router(workspace, available_models, encode=None, *, encode_with_info=None, catalog_image=None):
    router = APIRouter(prefix="/api/trajectory")

    def db():
        return trajectory_db(workspace())

    def options():
        return [entry for entry in available_models()
                if entry.get("trajectory_ready", entry.get("ready") and entry.get("backend") == "onnx")]

    def model_for(model_id):
        for entry in options():
            if entry["id"] == model_id:
                return entry
        raise HTTPException(404, "该轨迹检索模型尚未接入。")

    def export_files(entry):
        onnx, _, manifest = artifact_paths(entry)
        if onnx and onnx.is_file() and manifest.is_file():
            return {"inference.onnx": onnx, "inference.json": manifest}
        return {}

    @router.get("/setup")
    def setup():
        choices = []
        for entry in options():
            hashes = artifact_hashes(entry)
            downloads = list(export_files(entry))
            choices.append({"id": entry["id"], "name": entry["name"], "stage": entry["stage"],
                            "sha256": next(iter(hashes), None), "artifact_hashes": hashes, "downloads": downloads})
        versions = sorted({sha for model in choices for sha in model["artifact_hashes"]})
        with db() as connection:
            connection.execute("BEGIN")
            cameras = [dict(row) for row in connection.execute("SELECT * FROM cameras ORDER BY id")]
            links = [dict(row) for row in connection.execute("SELECT * FROM links ORDER BY source,target")]
            inventory = recording_page(connection, 1)
            plan = bool(connection.execute("SELECT 1 FROM plan WHERE id=1").fetchone())
            # A bundle version is published together with its track features.
            # Count nonempty recordings once across all matching artifacts.
            inventory["searchable_total"] = 0
            if versions:
                slots = ",".join("?" for _ in versions)
                inventory["searchable_total"] = connection.execute(
                    f"SELECT COUNT(DISTINCT id) FROM bundle_versions WHERE tracks > 0 AND model IN ({slots})",
                    versions).fetchone()[0]
        return {"cameras": cameras, "links": links, **inventory, "plan": plan, "models": choices}

    @router.get("/bundles")
    def recordings(page: int = Query(1, ge=1)):
        with db() as connection:
            connection.execute("BEGIN")
            return recording_page(connection, page)

    @router.get("/capture-status")
    def capture_status():
        from capture.queue import SegmentQueue
        root = workspace() / "capture"
        if not (root / "capture.sqlite").is_file():
            return {"registered": False}
        return {"registered": True, **SegmentQueue(root).status()}

    @router.get("/timeline")
    def timeline(start: AwareDatetime, end: AwareDatetime, scope: Literal["all", "cross"],
                 modality: Literal["visible", "thermal"],
                 sha: str | None = Query(None, pattern="^[a-f0-9]{64}$")):
        if start >= end:
            raise HTTPException(422, "结束时间需晚于开始时间。")
        with db() as connection:
            connection.execute("BEGIN")
            info = describe(connection, workspace(), utc(start), utc(end), sha, scope, modality)
        info.pop("spans")
        info["total"] = len(info["intervals"])
        info["intervals"] = info["intervals"][:300]
        return info

    @router.get("/gallery")
    def gallery(page: int = Query(1, ge=1, le=100_000_000), page_size: int = Query(24, ge=1, le=100),
                modality: str = Query("all", pattern=r"^(all|visible|thermal)$"),
                camera: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,32}$"),
                start: AwareDatetime | None = None, end: AwareDatetime | None = None,
                sha: str | None = Query(None, pattern="^[a-f0-9]{64}$"),
                order: str = Query("appearance", pattern=r"^(appearance|recent)$")):
        if start is not None and end is not None and start >= end:
            raise HTTPException(422, "结束时间需晚于开始时间。")
        with db() as connection:
            return list_gallery(connection, page, page_size, modality, camera,
                                utc(start) if start is not None else None, utc(end) if end is not None else None,
                                order=order, sha=sha)

    @router.get("/models/{model_id}/{filename}")
    def download_model(model_id: str, filename: str):
        if filename not in {"inference.json", "inference.onnx"}:
            raise HTTPException(404)
        entry = model_for(model_id)
        path = export_files(entry).get(filename)
        if path is None:
            raise HTTPException(404, "该模型未提供此导出文件。")
        return FileResponse(path, filename=filename, media_type="application/octet-stream")

    @router.post("/plan", status_code=204)
    def upload_plan(file: UploadFile = File(...)):
        raw = file.file.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise HTTPException(413, "平面图最大为 8 MB。")
        image = jpeg(raw, 20_000_000, (2400, 2400))
        with db() as connection:
            connection.execute("INSERT OR REPLACE INTO plan VALUES(1,?)", (image,))
        return Response(status_code=204)

    @router.get("/plan")
    def read_plan():
        with db() as connection:
            row = connection.execute("SELECT image FROM plan WHERE id=1").fetchone()
        if row is None:
            raise HTTPException(404, "请先上传平面图。")
        return Response(row["image"], media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    @router.put("/cameras")
    def put_camera(camera: Camera):
        with db() as connection:
            old = connection.execute("SELECT modality FROM cameras WHERE id=?", (camera.id,)).fetchone()
            if old and old["modality"] != camera.modality and connection.execute(
                    "SELECT 1 FROM bundles WHERE camera=? LIMIT 1", (camera.id,)).fetchone():
                raise HTTPException(409, "该摄像头已有录像索引，请为不同模态使用独立编号。")
            connection.execute("INSERT OR REPLACE INTO cameras VALUES(:id,:name,:modality,:x,:y)", camera.model_dump())
        return camera

    @router.put("/links")
    def put_link(link: Connection):
        if link.source == link.target or link.min_seconds > link.max_seconds:
            raise HTTPException(422, "请选择两个不同机位，并核对最短和最长通行时间。")
        with db() as connection:
            count = connection.execute("SELECT count(*) FROM cameras WHERE id IN (?,?)", (link.source, link.target)).fetchone()[0]
            if count != 2:
                raise HTTPException(404, "请先保存两个机位。")
            connection.execute("""INSERT OR REPLACE INTO links VALUES
                (:source,:target,:min_seconds,:max_seconds,:bidirectional)""", link.model_dump())
        return link

    @router.post("/bundles", status_code=201)
    def import_bundle(file: UploadFile = File(...)):
        hashes = {sha for entry in options() for sha in artifact_hashes(entry)}
        return import_index(workspace(), file.file, hashes)

    @router.get("/tracks/{track_id}/image")
    def evidence(track_id: str):
        with db() as connection:
            row = connection.execute("SELECT image FROM tracks WHERE id=?", (track_id,)).fetchone()
        if row is None:
            raise HTTPException(404)
        return Response(row["image"], media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    media_slots = BoundedSemaphore(2)

    def recording_response(track_id, clip, *, marked=True):
        # Workspace selection is resolved from the authenticated request on each call.
        owner = workspace()
        with trajectory_db(owner) as connection:
            row = connection.execute("""SELECT t.bundle,t.offset,f.recording,f.ref FROM tracks t
                JOIN local_frames f ON f.track=t.id WHERE t.id=?""", (track_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "该工作区没有此候选对应的本地原帧。")

        from capture.queue import SegmentQueue
        from capture.playback import render_frame, render_clip, render_saved_frame
        from capture.evidence import evidence_path
        if not media_slots.acquire(blocking=False):
            raise HTTPException(429, "正在读取其他录像，请稍后重试。")
        try:
            ref = FrameRef.model_validate_json(row["ref"])
            archived = evidence_path(owner, row["recording"], ref.index)
            if not clip and archived.is_file():
                data = render_saved_frame(archived, ref) if marked else archived.read_bytes()
            else:
                queue = SegmentQueue(owner / "capture")
                segment = queue.segment_for_bundle(row["bundle"])
                if segment is None or segment.id != row["recording"]:
                    detail = "对应录像已移走或按策略清理，无法播放附近片段。" if clip else "对应原帧或录像已移走。"
                    raise HTTPException(404, detail)
                data = render_clip(segment, queue.neighbors(segment), row["offset"]) if clip else render_frame(segment.path, ref, marked=marked)
        except (ValueError, OSError, RuntimeError, ImportError, IndexError) as error:
            raise HTTPException(422, "暂时无法解码原始录像，请核对文件和本机编解码器。") from error
        finally:
            media_slots.release()
        return Response(data, media_type="video/mp4" if clip else "image/jpeg",
                        headers={"Cache-Control": "private, no-store"})

    @router.get("/tracks/{track_id}/frame")
    def original_frame(track_id: str):
        return recording_response(track_id, clip=False)

    @router.get("/tracks/{track_id}/original-frame")
    def unmarked_frame(track_id: str):
        return recording_response(track_id, clip=False, marked=False)

    @router.get("/tracks/{track_id}/clip")
    def original_clip(track_id: str):
        return recording_response(track_id, clip=True)

    @router.post("/search")
    def search(model: str = Form(...), start: AwareDatetime = Form(...), end: AwareDatetime = Form(...),
               modality: str = Form(...), threshold: float = Form(0.55, ge=0, le=1),
               scope: str = Form("cross"), file: UploadFile | None = File(None), query_id: str | None = Form(None),
               device: Literal["auto", "cpu", "gpu"] | None = Form(None)):
        import numpy as np

        if not start < end or modality not in MODALITIES or scope not in {"cross", "all"}:
            raise HTTPException(422, "请核对时间范围、查询图模态和搜索范围。")
        entry = model_for(model)
        if (file is None) == (not query_id):
            raise HTTPException(422, "请选择一张查询图。")
        if file is not None:
            raw = file.file.read(8 * 1024 * 1024 + 1)
            if len(raw) > 8 * 1024 * 1024:
                raise HTTPException(413, "查询图最大为 8 MB。")
        else:
            if catalog_image is None:
                raise HTTPException(404, "当前工作区未接入图片目录。")
            item = catalog_image(query_id)
            if modality != item["modality"]:
                raise HTTPException(422, "查询图模态与已保存的图片不同，请重新带入。")
            try:
                raw = item["path"].read_bytes()
            except FileNotFoundError:
                raise HTTPException(404, "查询图已移走，请重新选择。") from None
        image = jpeg(raw, 20_000_000, (864, 864))
        start_utc, end_utc = utc(start), utc(end)
        preference = device or read_preference(workspace())
        with TemporaryDirectory(dir=workspace()) as directory:
            query = Path(directory) / "query.jpg"
            query.write_bytes(image)
            if encode_with_info is not None:
                vector, runtime = encode_with_info(entry, query, preference)
                sha = runtime["model_sha256"]
            else:
                # The original two-argument callback always encoded the ONNX export.
                if preference != "auto":
                    raise HTTPException(409, "此自定义编码器未声明设备选择能力。")
                manifest = export_files(entry).get("inference.json")
                sha = json.loads(manifest.read_text(encoding="utf-8")).get("model_sha256") if manifest else None
                if not sha or sha not in artifact_hashes(entry):
                    raise HTTPException(409, "自定义编码器的 ONNX 导出未通过版本校验。")
                vector = encode(entry, query)
                runtime = None
        result = {"id": uuid.uuid4().hex, "created_at": utc(datetime.now(timezone.utc)),
                  "start": start_utc, "end": end_utc, "modality": modality, "threshold": threshold, "scope": scope,
                  "model": model, "model_name": entry["name"], "model_sha256": sha, "runtime": runtime, "searched": 0}
        with db() as connection:
            stage_query(connection)
            connection.execute("BEGIN")
            window = describe(connection, workspace(), start_utc, end_utc, sha, scope, modality)
            links = [dict(row) for row in connection.execute("SELECT * FROM links")]
            result["cameras"] = window["cameras"]
            rows = connection.execute("""SELECT t.id,t.camera,t.start,t.end,t.offset,t.embedding,
                c.name,c.modality,b.source_name,b.start AS recording_start,f.ref AS local_frame
                FROM track_versions t JOIN cameras c ON c.id=t.camera LEFT JOIN local_frames f ON f.track=t.id
                JOIN bundles b ON b.id=t.bundle WHERE t.model=? AND t.embedding IS NOT NULL AND t.start<? AND t.end>=?
                AND (?='all' OR c.modality!=?)""", (sha, end_utc, start_utc, scope, modality))

            def matches():
                for row in rows:
                    result["searched"] += 1
                    similarity = float(vector @ np.frombuffer(row["embedding"], dtype="<f4"))
                    if similarity < threshold:
                        continue
                    snapshot = snapshot_time(row["recording_start"], row["offset"])
                    candidate = {key: row[key] for key in row.keys()
                                 if key not in {"embedding", "recording_start", "local_frame"}}
                    candidate.update(score=similarity, snapshot_at=utc(snapshot), snapshot_in_window=start <= snapshot < end)
                    if row["local_frame"]:
                        candidate["frame_index"] = json.loads(row["local_frame"])["index"]
                    yield candidate

            save_query(connection, result, image, matches(), window["spans"], links, intervals=window["intervals"])
            return result_page(connection, result["id"])

    @router.get("/queries")
    def history():
        with db() as connection:
            return {"items": [dict(row) for row in connection.execute("""SELECT id,created_at,
                json_extract(payload,'$.start') AS start,json_extract(payload,'$.end') AS end
                FROM queries ORDER BY rowid DESC""")]}

    @router.get("/queries/{query_id}")
    def prior_query(query_id: str, page: int = Query(1, ge=1), day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                    camera: str | None = Query(None, max_length=32), route_page: int = Query(1, ge=1),
                    gap_page: int = Query(1, ge=1)):
        with db() as connection:
            connection.execute("BEGIN")
            return result_page(connection, query_id, page, day, camera, route_page, gap_page)

    @router.get("/queries/{query_id}/image")
    def query_image(query_id: str):
        with db() as connection:
            row = connection.execute("SELECT image FROM queries WHERE id=?", (query_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        return Response(row["image"], media_type="image/jpeg")

    @router.post("/queries/{query_id}/review")
    def review(query_id: str, choice: Review, page: int = Query(1, ge=1),
               day: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
               camera: str | None = Query(None, max_length=32), route_page: int = Query(1, ge=1),
               gap_page: int = Query(1, ge=1)):
        with db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not connection.execute("SELECT 1 FROM queries WHERE id=?", (query_id,)).fetchone():
                raise HTTPException(404)
            changed = connection.execute("UPDATE query_matches SET decision=? WHERE query_id=? AND track=?",
                                         (choice.decision, query_id, choice.track))
            if not changed.rowcount:
                raise HTTPException(422, "请在当前任务内选择候选。")
            update_route(connection, query_id, connection.execute("SELECT * FROM links"))
            return result_page(connection, query_id, page, day, camera, route_page, gap_page)

    return router

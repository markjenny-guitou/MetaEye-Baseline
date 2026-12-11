"""Loopback-only web workbench for trusted local ReID artifacts.

Run with: python -m uvicorn webapp.server:app --host 127.0.0.1 --port 8765
No training is initiated by this application.
"""

from __future__ import annotations

import csv
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import AwareDatetime, BaseModel, Field

from .network_camera import router as network_camera_router
from .paths import ROOT, STATE
from .model_registry import models
from .sqlite_backup import backup_before_migration
from .team import COOKIE, Team
from .trajectory import create_router as trajectory_router


STATIC = Path(__file__).parent / "static"
STATE.mkdir(parents=True, exist_ok=True)
(STATE / "images").mkdir(exist_ok=True)
(STATE / "features").mkdir(exist_ok=True)
MAX_UPLOAD = 12 * 1024 * 1024
MODALITIES = {"visible": "可见光", "thermal": "红外"}
PUBLIC_HOST = os.environ.get("METAEYE_PUBLIC_HOST", "").strip().lower()
TEAM = Team(STATE, secure=bool(PUBLIC_HOST)) if os.environ.get("METAEYE_TEAM_MODE") == "1" else None
MEMBER = ContextVar("metaeye_member", default=None)
RECORD_LIMIT = 90
INITIALIZED = set()
SCHEMA_LOCK = threading.Lock()
MAX_TRAINING_UPLOAD = 512 * 1024 * 1024


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def workspace():
    member = MEMBER.get()
    if member is None:
        return STATE
    root = STATE / "members" / str(member)
    for directory in ("images", "features", "training"):
        (root / directory).mkdir(parents=True, exist_ok=True)
    return root


def initialize_db(connection, path):
    if path in INITIALIZED:
        return
    with SCHEMA_LOCK:
        if path in INITIALIZED:
            return
        connection.execute("BEGIN IMMEDIATE")
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "images" in tables and "image_capture" not in tables:
            backup_before_migration(path, "image-capture-time")
        schema = """CREATE TABLE IF NOT EXISTS images (
            id TEXT PRIMARY KEY, modality TEXT NOT NULL, label TEXT NOT NULL,
            camera TEXT NOT NULL, created_at TEXT NOT NULL, in_gallery INTEGER NOT NULL,
            width INTEGER NOT NULL, height INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS image_capture (
            image_id TEXT PRIMARY KEY REFERENCES images(id), captured_at TEXT NOT NULL, capture_time_source TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS training_files (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL, created_at TEXT NOT NULL
        );"""
        for statement in schema.split(";"):
            if statement.strip():
                connection.execute(statement)
        connection.commit()
        INITIALIZED.add(path)


@contextmanager
def db():
    path = workspace() / "workbench.sqlite"
    connection = sqlite3.connect(path, timeout=20)
    connection.row_factory = sqlite3.Row
    try:
        initialize_db(connection, path)
        with connection:
            yield connection
    finally:
        connection.close()


def public_image(item):
    return {k: v for k, v in item.items() if k != "path"} | {"url": "/api/image/" + item["id"]}


class Catalog:
    local_image_select = """SELECT i.*, c.captured_at, c.capture_time_source FROM images i
                            LEFT JOIN image_capture c ON c.image_id=i.id"""
    def __init__(self):
        self.regdb = {}
        self.by_path = {}
        self.public_gallery = {"name": "RegDB 公开测试图库", "description": "RegDB 第 1 组测试划分"}
        demo_root = os.environ.get("METAEYE_DEMO_DIR")
        self.is_demo = bool(demo_root)
        if demo_root:
            root = Path(demo_root).resolve()
            manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
            self.public_gallery = manifest["gallery"]
            for item in manifest["items"]:
                path = (root / item["file"]).resolve()
                if item["modality"] not in MODALITIES or not path.is_relative_to(root) or not path.is_file():
                    raise ValueError(f"Invalid demo gallery image: {item['file']}")
                self.regdb[item["id"]] = {
                    "id": item["id"], "path": path, "modality": item["modality"], "label": item["label"],
                    "camera": self.public_gallery["name"], "created_at": None, "source": "regdb",
                }
            return
        root = ROOT / "data/RegDB"
        for modality in MODALITIES:
            manifest = root / "idx" / f"test_{modality}_1.txt"
            if not manifest.exists():
                continue
            for index, line in enumerate(manifest.read_text().splitlines()):
                relative, _identity = line.rsplit(maxsplit=1)
                path = (root / relative.removeprefix("./")).resolve()
                image_id = f"regdb-{modality}-{index:05d}"
                item = {"id": image_id, "path": path, "modality": modality,
                        "label": f"RegDB {modality} {index + 1:04d}",
                        "camera": "公开数据集", "created_at": None, "source": "regdb"}
                self.regdb[image_id] = item
                self.by_path[str(path).casefold()] = item

    def get(self, image_id):
        if image_id in self.regdb:
            return self.regdb[image_id]
        with db() as connection:
            row = connection.execute(self.local_image_select + " WHERE i.id=?", (image_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "图片不存在，请重新选择查询图。")
        return dict(row) | {"source": "local", "path": workspace() / "images" / f"{row['id']}.png"}

    def list(self, source, modality):
        items = [v for v in self.regdb.values() if v["modality"] == modality] if source in {"regdb", "all"} else []
        if source in {"local", "all"}:
            with db() as connection:
                rows = connection.execute(
                    self.local_image_select + " WHERE i.modality=? AND i.in_gallery=1 ORDER BY i.created_at DESC, i.id",
                    (modality,)).fetchall()
            image_directory = workspace() / "images"
            items += [dict(row) | {"source": "local", "path": image_directory / f"{row['id']}.png"} for row in rows]
        return items


catalog = Catalog()


def public_model(entry):
    return {k: v for k, v in entry.items() if k != "run_path"}


class RetrievalEngine:
    """One in-process model, serialized inference and versioned local features."""
    def __init__(self):
        self.lock = threading.Lock()
        self.key = None
        self.model = None

    def load(self, entry):
        import torch
        from metaeye.model import ReIDEncoder
        path = entry["run_path"] / "checkpoint_last.pt"
        key = (str(path), path.stat().st_size, path.stat().st_mtime_ns)
        if self.key == key:
            return
        self.key = None
        self.model = None
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        state = torch.load(path, map_location="cpu", weights_only=False)
        self.config = state["config"]
        if self.config.get("trial") != 1:
            raise HTTPException(409, "当前公开样例使用 RegDB 第 1 组测试划分，请接入匹配该划分的模型。")
        self.device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        torch.set_num_threads(4)
        self.model = ReIDEncoder(self.config, pretrained=False).to(self.device)
        self.model.load_state_dict(state["model"])
        self.model.eval()
        self.epoch = state["epoch"]
        with path.open("rb") as handle:
            self.sha = hashlib.file_digest(handle, "sha256").hexdigest()
        self.bundle = torch.load(entry["run_path"] / "gallery_features.pt", map_location="cpu", weights_only=False)
        if self.bundle.get("checkpoint_sha256") and self.bundle["checkpoint_sha256"] != self.sha:
            raise HTTPException(409, "图库特征与模型权重校验值不匹配，请重新导出对应特征。")
        # Old exports do not contain a hash: compare their declared model reference.
        if not self.bundle.get("checkpoint_sha256"):
            reference = Path(self.bundle.get("checkpoint", "")).resolve()
            if reference != path:
                raise HTTPException(409, "旧版图库特征指向不同权重，请重新导出带校验值的图库特征。")
        self.key = key

    def encode(self, items):
        import torch
        from torch.nn import functional as F
        from metaeye.data import image_transform
        transform = image_transform(self.config["height"], self.config["width"])
        output = []
        for start in range(0, len(items), 8):
            images = []
            for item in items[start:start + 8]:
                with Image.open(item["path"]) as image:
                    images.append(transform(image.convert("RGB")))
            batch = torch.stack(images).to(self.device)
            with torch.inference_mode(), torch.autocast(device_type=self.device.type, enabled=self.config["amp"] and self.device.type == "cuda"):
                feature = F.normalize(self.model(batch) + self.model(batch.flip(-1)), dim=1)
            output.append(feature.float().cpu())
        return torch.cat(output)

    def search(self, query, entry, gallery_source, top_k):
        if entry.get("backend") == "onnx":
            return self.search_cpu(query, entry, gallery_source, top_k)
        import torch
        started = time.perf_counter()
        self.load(entry)
        load_ms = (time.perf_counter() - started) * 1000
        target = "thermal" if query["modality"] == "visible" else "visible"
        prepare = time.perf_counter()
        if gallery_source == "regdb":
            features = self.bundle["features"][target].float().cpu()
            paths = self.bundle["paths"][target]
            items = []
            for path in paths:
                item = catalog.by_path.get(str(Path(path).resolve()).casefold())
                if item is None or item["modality"] != target:
                    raise HTTPException(409, "图库特征包含当前第 1 组测试图库之外的图片，请检查模型配置。")
                items.append(item)
            if len(items) != len(features) or not torch.isfinite(features).all():
                raise HTTPException(409, "图库特征数量或数值异常，请重新导出。")
        else:
            items = catalog.list("local", target)
            if not items:
                raise HTTPException(409, f"本地图库中没有{MODALITIES[target]}图片，请先到设备页或图库页添加。")
            parts = []
            for item in items:
                cache = workspace() / "features" / f"{self.sha}-{item['id']}.pt"
                if cache.exists():
                    feature = torch.load(cache, map_location="cpu", weights_only=True)
                else:
                    feature = self.encode([item])
                    temporary = cache.with_suffix(".partial")
                    torch.save(feature, temporary)
                    temporary.replace(cache)
                parts.append(feature)
            features = torch.cat(parts)
        prepare_ms = (time.perf_counter() - prepare) * 1000
        extraction = time.perf_counter()
        vector = self.encode([query])[0]
        extraction_ms = (time.perf_counter() - extraction) * 1000
        sorting = time.perf_counter()
        scores = features @ vector
        if not torch.isfinite(scores).all():
            raise HTTPException(409, "模型产生了无效相似度，请检查权重。")
        order = torch.argsort(scores, descending=True, stable=True)[:top_k].tolist()
        return self.output(entry, items, scores, order, self.epoch, self.sha, str(self.device),
                           load_ms, prepare_ms, extraction_ms, sorting, started)

    def load_cpu(self, entry):
        from .cpu_encoder import CpuEncoder

        path = entry["run_path"] / "inference.onnx"
        metadata = path.with_suffix(".json")
        key = (str(path), path.stat().st_mtime_ns, metadata.stat().st_mtime_ns)
        if self.key != key:
            self.key = None
            self.model = None
            self.model = CpuEncoder(path, STATE / "features")
            self.key = key
        return self.model

    def search_cpu(self, query, entry, gallery_source, top_k):
        import numpy as np

        started = time.perf_counter()
        encoder = self.load_cpu(entry)
        load_ms = (time.perf_counter() - started) * 1000
        target = "thermal" if query["modality"] == "visible" else "visible"
        prepare = time.perf_counter()
        items = catalog.list(gallery_source, target)
        if not items:
            raise HTTPException(409, f"图库中没有{MODALITIES[target]}图片，请先添加目标模态的图片。")
        private_cache = workspace() / "features"
        features = np.stack([encoder.feature(item, private_cache) for item in items])
        prepare_ms = (time.perf_counter() - prepare) * 1000
        extraction = time.perf_counter()
        vector = encoder.feature(query, private_cache)
        extraction_ms = (time.perf_counter() - extraction) * 1000
        sorting = time.perf_counter()
        scores = features @ vector
        if not np.isfinite(scores).all():
            raise HTTPException(409, "模型产生了无效相似度，请检查权重。")
        order = np.argsort(-scores, kind="stable")[:top_k].tolist()
        return self.output(entry, items, scores, order, encoder.metadata["epoch"],
                           encoder.metadata["checkpoint_sha256"], "cpu",
                           load_ms, prepare_ms, extraction_ms, sorting, started) | {
                               "inference_sha256": encoder.metadata["model_sha256"]
                           }

    @staticmethod
    def output(entry, items, scores, order, epoch, checkpoint_sha, device,
               load_ms, prepare_ms, extraction_ms, sorting, started):
        results = [public_image(items[i]) | {"rank": rank + 1, "score": float(scores[i])}
                   for rank, i in enumerate(order)]
        signature = hashlib.sha256("\n".join(item["id"] for item in items).encode()).hexdigest()
        return {"model_id": entry["id"], "model_name": entry["name"], "stage": entry["stage"],
                "epoch": epoch, "checkpoint_sha256": checkpoint_sha, "gallery_size": len(items),
                "gallery_signature": signature, "device": device, "results": results,
                "timing": {"model_load_ms": round(load_ms, 2), "gallery_prepare_ms": round(prepare_ms, 2),
                           "feature_ms": round(extraction_ms, 2), "ranking_ms": round((time.perf_counter() - sorting) * 1000, 2),
                           "total_ms": round((time.perf_counter() - started) * 1000, 2)}}


engine = RetrievalEngine()


def encode_trajectory_query(entry, path):
    if not engine.lock.acquire(blocking=False):
        raise HTTPException(429, "模型正在处理另一项查询，请稍后重试。")
    try:
        return engine.load_cpu(entry).feature({"source": "local", "path": path}, path.parent)
    finally:
        engine.lock.release()


app = FastAPI(title="玄瞳 MetaEye 行人检索工作台", docs_url="/api/docs", redoc_url=None)
app.include_router(network_camera_router)
app.include_router(trajectory_router(workspace, models, encode_trajectory_query))
if TEAM:
    app.include_router(TEAM.router)


@app.middleware("http")
async def local_boundary(request: Request, call_next):
    host = request.headers.get("host", "").split(":")[0].lower()
    if host not in {"127.0.0.1", "localhost", "testserver"} and (not PUBLIC_HOST or host != PUBLIC_HOST):
        return JSONResponse({"detail": "此工作台仅接受已授权域名访问。"}, status_code=403)
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
        return JSONResponse({"detail": "请从本地工作台页面发起操作。"}, status_code=403)
    path = request.url.path
    member = None
    if TEAM and not path.startswith("/static/") and path != "/api/team/login":
        member = TEAM.identify(request.cookies.get(COOKIE))
        if path == "/login":
            if member:
                return RedirectResponse("/", status_code=303)
        elif member is None:
            if path == "/":
                return RedirectResponse("/login", status_code=303, headers={"Cache-Control": "no-store"})
            return JSONResponse({"detail": "请先登录玄瞳。"}, status_code=401)
    request.state.member = member["member"] if member else None
    token = MEMBER.set(request.state.member)
    try:
        response = await call_next(request)
    finally:
        MEMBER.reset(token)
    if TEAM and not path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@app.get("/api/status")
def status():
    entries = models()
    return {"name": "玄瞳 MetaEye", "version": "0.4.0", "mode": "public" if PUBLIC_HOST else "local",
            "team": TEAM is not None,
            "public_gallery": catalog.public_gallery,
            "models": [public_model(entry) for entry in entries],
            "default_model": next((entry["id"] for entry in entries if entry["ready"]), None),
            "counts": {source: {modality: len(catalog.list(source, modality)) for modality in MODALITIES}
                       for source in ("regdb", "local")},
            "camera": "browser", "network_camera": "rtsp", "automatic_detection": False}


@app.get("/api/samples")
def samples(modality: str = Query("visible", pattern="^(visible|thermal)$")):
    items = catalog.list("regdb", modality)
    selected = items[:8] if catalog.is_demo else items[::10][:8]
    return {"items": [public_image(item) for item in selected], "total": len(items)}


@app.get("/api/gallery")
def gallery(source: str = Query("regdb", pattern="^(regdb|local|all)$"),
            modality: str = Query("thermal", pattern="^(visible|thermal)$"),
            page: int = Query(1, ge=1), size: int = Query(20, ge=1, le=60), q: str = ""):
    items = [item for item in catalog.list(source, modality) if q.casefold() in item["label"].casefold()]
    return {"items": [public_image(item) for item in items[(page - 1) * size:page * size]],
            "total": len(items), "page": page, "pages": max(1, (len(items) + size - 1) // size)}


@app.get("/api/image/{image_id}")
def image(image_id: str):
    item = catalog.get(image_id)
    if not item["path"].exists():
        raise HTTPException(404, "图片文件已不存在。")
    with Image.open(item["path"]) as source:
        converted = source.convert("RGB")
        converted.thumbnail((640, 640))
        buffer = io.BytesIO()
        converted.save(buffer, format="JPEG", quality=90)
    return Response(buffer.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


@app.get("/api/images/{image_id}")
def image_metadata(image_id: str):
    return public_image(catalog.get(image_id))


@app.post("/api/images")
async def upload(file: UploadFile = File(...), modality: str = Form(...),
                 label: str = Form(""), camera: str = Form("本地上传"), in_gallery: bool = Form(False),
                 captured_at: AwareDatetime | None = Form(None), capture_time_source: str | None = Form(None)):
    if modality not in MODALITIES:
        raise HTTPException(422, "请选择真实图像的模态。")
    if (captured_at is None) != (capture_time_source is None) or capture_time_source not in {
        None, "frame_received", "browser_snapshot"
    }:
        raise HTTPException(422, "截图时间和时间来源须一起提供。")
    try:
        captured_utc = captured_at.astimezone(timezone.utc).isoformat(timespec="milliseconds") if captured_at else None
    except (OverflowError, ValueError) as error:
        raise HTTPException(422, "截图时间超出允许范围。") from error
    raw = await file.read(MAX_UPLOAD + 1)
    await file.close()
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, "图片超过 12 MB，请压缩后上传。")
    try:
        with Image.open(io.BytesIO(raw)) as original:
            if original.width * original.height > 25_000_000:
                raise HTTPException(422, "图片像素过大，请裁剪至行人区域后上传。")
            decoded = ImageOps.exif_transpose(original).convert("RGB")
            decoded.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise HTTPException(422, "无法读取图片，请选择 JPG、PNG、BMP 或 WebP 图片。")
    image_id = uuid.uuid4().hex
    label = (label.strip() or Path(file.filename or "行人截图").name)[:100]
    image_path = workspace() / "images" / f"{image_id}.png"
    try:
        with db() as connection:
            decoded.save(image_path)
            saved_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            connection.execute("INSERT INTO images VALUES (?,?,?,?,?,?,?,?)",
                               (image_id, modality, label, camera.strip()[:80], saved_at, int(in_gallery), decoded.width, decoded.height))
            if captured_utc is not None:
                connection.execute("INSERT INTO image_capture(image_id,captured_at,capture_time_source) VALUES(?,?,?)",
                                   (image_id, captured_utc, capture_time_source))
    except Exception:
        image_path.unlink(missing_ok=True)
        raise
    return public_image(catalog.get(image_id))


@app.post("/api/gallery/{image_id}")
def add_to_gallery(image_id: str):
    item = catalog.get(image_id)
    if item["source"] != "local":
        raise HTTPException(409, "公开样例已在公开图库中；本地图库用于上传或摄像头截图。")
    with db() as connection:
        connection.execute("UPDATE images SET in_gallery=1 WHERE id=?", (image_id,))
    return {"ok": True, "image": public_image(catalog.get(image_id))}


class SearchRequest(BaseModel):
    query_id: str
    model_ids: list[str] = Field(min_length=1, max_length=2)
    gallery: str = Field(default="regdb", pattern="^(regdb|local)$")
    top_k: int = Field(default=5, ge=1, le=20)


@app.post("/api/search")
def search(body: SearchRequest):
    query = catalog.get(body.query_id)
    record = {"id": uuid.uuid4().hex[:12], "created_at": now(), "query": public_image(query),
              "gallery": body.gallery, "target_modality": "thermal" if query["modality"] == "visible" else "visible",
              "model_ids": body.model_ids, "review": {"decision": "pending"},
              "type": "test" if query["source"] == "regdb" or len(body.model_ids) > 1 else "query"}
    try:
        record["outputs"] = search_models(body, query)
    except HTTPException as error:
        if TEAM:
            save_record(record | {"status": "failed", "error": str(error.detail), "outputs": []})
        raise
    record["status"] = "complete"
    save_record(record)
    return record


def search_models(body, query):
    available = {entry["id"]: entry for entry in models()}
    if len(set(body.model_ids)) != len(body.model_ids):
        raise HTTPException(422, "对照需要选择两个不同的模型。")
    for model_id in body.model_ids:
        if model_id not in available or not available[model_id]["ready"]:
            raise HTTPException(409, "所选模型尚未就绪，请选择已接入的模型。")
    if not engine.lock.acquire(blocking=False):
        raise HTTPException(429, "模型正在处理另一项查询，请稍后重试。")
    try:
        outputs = [engine.search(query, available[model_id], body.gallery, body.top_k) for model_id in body.model_ids]
        if len({output["gallery_signature"] for output in outputs}) != 1:
            raise HTTPException(409, "两个模型的图库图片或顺序不一致，请重新生成同图同库的特征。")
    except HTTPException:
        raise
    except Exception as error:
        import logging
        logging.getLogger("metaeye.web").exception("Retrieval failed")
        raise HTTPException(500, "模型检索失败，请检查启动窗口的日志及模型、图库配置。") from error
    finally:
        engine.lock.release()
    return outputs


def save_record(record):
    with db() as connection:
        connection.execute("INSERT INTO records VALUES (?,?,?)", (record["id"], record["created_at"], json.dumps(record, ensure_ascii=False)))
        if TEAM:
            connection.execute("""DELETE FROM records WHERE rowid IN (
                SELECT rowid FROM records ORDER BY created_at DESC,rowid DESC LIMIT -1 OFFSET ?
            )""", (RECORD_LIMIT,))


def read_records():
    with db() as connection:
        rows = connection.execute("SELECT payload FROM records ORDER BY created_at DESC, rowid DESC").fetchall()
    return [json.loads(row["payload"]) for row in rows]


@app.get("/api/records")
def records():
    return {"items": read_records(), "limit": RECORD_LIMIT if TEAM else None}


class ReviewRequest(BaseModel):
    decision: str = Field(pattern="^(pending|candidate|no_match)$")
    image_id: str | None = None


@app.patch("/api/records/{record_id}/review")
def review(record_id: str, body: ReviewRequest):
    with db() as connection:
        row = connection.execute("SELECT payload FROM records WHERE id=?", (record_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "任务记录不存在。")
        record = json.loads(row["payload"])
        if record.get("status") == "failed":
            raise HTTPException(409, "失败的任务没有候选可复核。")
        candidates = {item["id"] for output in record["outputs"] for item in output["results"]}
        if body.decision == "candidate" and body.image_id not in candidates:
            raise HTTPException(422, "请选择本次检索结果中的候选。")
        record["review"] = {"decision": body.decision, "image_id": body.image_id if body.decision == "candidate" else None, "updated_at": now()}
        connection.execute("UPDATE records SET payload=? WHERE id=?", (json.dumps(record, ensure_ascii=False), record_id))
    return record


def csv_cell(value):
    value = str(value)
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


@app.get("/api/export/{format}")
def export(format: str):
    items = read_records()
    if format == "json":
        data = json.dumps({"exported_at": now(), "records": items}, ensure_ascii=False, indent=2).encode("utf-8")
        media = "application/json"
    elif format == "csv":
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow(["任务编号", "时间", "查询图片", "查询模态", "目标模态", "图库", "模型", "模型SHA256", "图库签名", "图库数量", "候选名次", "候选图片", "相似度", "总耗时ms", "人工复核", "确认候选ID", "任务类型", "状态", "错误"])
        for record in items:
            base = [record["id"], record["created_at"], record["query"]["label"],
                    record["query"]["modality"], record["target_modality"], record["gallery"]]
            kind = "测试" if record.get("type") == "test" else "查询"
            if record.get("status") == "failed":
                writer.writerow([csv_cell(value) for value in base + [""] * 10 + [kind, "失败", record["error"]]])
            for output in record["outputs"]:
                for item in output["results"]:
                    values = base + [output["model_name"], output["checkpoint_sha256"], output["gallery_signature"], output["gallery_size"], item["rank"], item["label"], item["score"], output["timing"]["total_ms"], record["review"]["decision"], record["review"].get("image_id", ""), kind, "完成", ""]
                    writer.writerow([csv_cell(value) for value in values])
        data, media = buffer.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8"
    else:
        raise HTTPException(404, "仅支持 CSV 或 JSON 导出。")
    return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="MetaEye-records.{format}"'})


@app.get("/api/diagnostics")
def diagnostics():
    verification = json.loads((ROOT / "docs/rahsm_verification.json").read_text(encoding="utf-8"))
    runs = []
    for entry in models():
        path = entry["run_path"]
        metrics = json.loads((path / "metrics.json").read_text()) if (path / "metrics.json").exists() else None
        rows = []
        if (path / "training.jsonl").exists():
            for line in (path / "training.jsonl").read_text().splitlines():
                if line.strip():
                    rows.append(json.loads(line))
        runs.append(public_model(entry) | {"metrics": metrics, "epochs": rows})
    return {"verification": verification, "runs": runs,
            "extensions": [{"name": "难样本角色诊断", "state": "待研究日志接入"},
                           {"name": "KHN 缓存与分块", "state": "待实现与对照验证"},
                           {"name": "置信度自适应 λ", "state": "待实现与对照验证"}]}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/login")
def login_page():
    if TEAM is None:
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC / "login.html")


@app.get("/api/training/files")
def training_files():
    if not TEAM:
        raise HTTPException(404)
    with db() as connection:
        rows = connection.execute("SELECT * FROM training_files ORDER BY created_at DESC,rowid DESC").fetchall()
    return {"items": [dict(row) for row in rows], "max_bytes": MAX_TRAINING_UPLOAD}


@app.post("/api/training/files", status_code=201)
def upload_training(file: UploadFile = File(...)):
    if not TEAM:
        raise HTTPException(404)
    name = Path((file.filename or "").replace(chr(92), "/")).name.strip()
    if not name or name in {".", ".."} or not name.isprintable() or len(name) > 180:
        raise HTTPException(422, "请选择一个文件名有效的训练文件。")
    if file.size is not None and file.size > MAX_TRAINING_UPLOAD:
        raise HTTPException(413, "训练文件最大为 512 MB。")
    item = {"id": uuid.uuid4().hex, "name": name, "size": 0, "created_at": now()}
    directory = workspace() / "training"
    target = directory / item["id"]
    temp = target.with_suffix(".partial")
    try:
        with temp.open("xb") as handle:
            while chunk := file.file.read(1024 * 1024):
                item["size"] += len(chunk)
                if item["size"] > MAX_TRAINING_UPLOAD:
                    raise HTTPException(413, "训练文件最大为 512 MB。")
                handle.write(chunk)
        if not item["size"]:
            raise HTTPException(422, "训练文件为空。")
        with db() as connection:
            connection.execute("INSERT INTO training_files VALUES(:id,:name,:size,:created_at)", item)
            temp.replace(target)
    except Exception:
        temp.unlink(missing_ok=True)
        target.unlink(missing_ok=True)
        raise
    return item


@app.get("/api/training/files/{file_id}")
def download_training(file_id: str):
    if not TEAM:
        raise HTTPException(404)
    with db() as connection:
        row = connection.execute("SELECT * FROM training_files WHERE id=?", (file_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "找不到此训练文件。")
    return FileResponse(workspace() / "training" / row["id"], filename=row["name"], media_type="application/octet-stream")

"""Per-workspace video index and point-level trajectory retrieval."""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import io
import json
import sqlite3
from tempfile import TemporaryDirectory
import uuid
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps
from pydantic import AwareDatetime, BaseModel, Field, ValidationError


MODALITIES = {"visible", "thermal"}
MAX_ARCHIVE = 48 * 1024 * 1024
DIMENSIONS = 768


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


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


class Track(BaseModel):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    snapshot: float | None = Field(default=None, ge=0)
    image: str = Field(pattern=r"^tracks/[0-9]{1,6}\.jpg$")
    embedding: list[float] = Field(min_length=DIMENSIONS, max_length=DIMENSIONS)


class Bundle(BaseModel):
    version: int = Field(ge=1, le=1)
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    camera: str = Field(pattern=r"^[A-Za-z0-9_-]{1,32}$")
    modality: str = Field(pattern=r"^(visible|thermal)$")
    model_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_name: str = Field(min_length=1, max_length=180)
    start: AwareDatetime
    duration: float = Field(gt=0, le=86400)
    tracks: list[Track] = Field(max_length=2000)


class Review(BaseModel):
    track: str
    decision: str = Field(pattern=r"^(confirmed|rejected|pending)$")


def jpeg(content, max_pixels, thumbnail):
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.width * image.height > max_pixels:
                raise ValueError
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail(thumbnail)
            output = io.BytesIO()
            image.save(output, "JPEG", quality=92)
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise HTTPException(422, "无法读取图像，或图像尺寸过大。") from error


def build_route(candidates, links):
    """Highest total similarity above threshold along feasible, ordered transitions."""
    if not candidates:
        return []
    by_pair = {}
    for link in links:
        by_pair[link["source"], link["target"]] = link
        if link["bidirectional"]:
            by_pair[link["target"], link["source"]] = link
    candidates = sorted(candidates, key=lambda item: (item["start"], item["end"], item["id"]))
    times = [(datetime.fromisoformat(item["start"]), datetime.fromisoformat(item["end"])) for item in candidates]
    totals = [item["score"] for item in candidates]
    parents = [None] * len(candidates)
    for j, right in enumerate(candidates):
        for i in range(j):
            link = by_pair.get((candidates[i]["camera"], right["camera"]))
            if not link:
                continue
            gap = (times[j][0] - times[i][1]).total_seconds()
            if link["min_seconds"] <= gap <= link["max_seconds"] and totals[i] + right["score"] > totals[j]:
                totals[j] = totals[i] + right["score"]
                parents[j] = i
    current = max(range(len(candidates)), key=totals.__getitem__)
    route = []
    while current is not None:
        route.append(candidates[current]["id"])
        current = parents[current]
    return list(reversed(route))


def create_router(workspace, available_models, encode):
    router = APIRouter(prefix="/api/trajectory")

    @contextmanager
    def db():
        with closing(sqlite3.connect(workspace() / "trajectory.sqlite", timeout=12)) as connection:
            connection.row_factory = sqlite3.Row
            with connection:
                connection.executescript("""
                    CREATE TABLE IF NOT EXISTS cameras (id TEXT PRIMARY KEY, name TEXT, modality TEXT, x REAL, y REAL);
                    CREATE TABLE IF NOT EXISTS links (source TEXT, target TEXT, min_seconds INTEGER,
                        max_seconds INTEGER, bidirectional INTEGER, PRIMARY KEY(source,target));
                    CREATE TABLE IF NOT EXISTS plan (id INTEGER PRIMARY KEY, image BLOB);
                    CREATE TABLE IF NOT EXISTS bundles (id TEXT PRIMARY KEY, camera TEXT, model TEXT, source_name TEXT,
                        start TEXT, end TEXT, tracks INTEGER);
                    CREATE TABLE IF NOT EXISTS tracks (id TEXT PRIMARY KEY, bundle TEXT, camera TEXT,
                        start TEXT, end TEXT, offset REAL, image BLOB, embedding BLOB);
                    CREATE INDEX IF NOT EXISTS tracks_window ON tracks(start,end);
                    CREATE TABLE IF NOT EXISTS queries (id TEXT PRIMARY KEY, created_at TEXT, payload TEXT, image BLOB);
                """)
                yield connection

    def options():
        for entry in available_models():
            if entry["ready"] and entry.get("backend") == "onnx":
                metadata = json.loads((entry["run_path"] / "inference.json").read_text(encoding="utf-8"))
                yield entry, metadata

    def model_for(model_id):
        for entry, metadata in options():
            if entry["id"] == model_id:
                return entry, metadata
        raise HTTPException(404, "该轨迹检索模型尚未接入。")

    @router.get("/setup")
    def setup():
        with db() as connection:
            cameras = [dict(row) for row in connection.execute("SELECT * FROM cameras ORDER BY id")]
            links = [dict(row) for row in connection.execute("SELECT * FROM links ORDER BY source,target")]
            bundles = [dict(row) for row in connection.execute("SELECT * FROM bundles ORDER BY start DESC")]
            plan = bool(connection.execute("SELECT 1 FROM plan WHERE id=1").fetchone())
        return {"cameras": cameras, "links": links, "bundles": bundles, "plan": plan,
                "models": [{"id": entry["id"], "name": entry["name"], "stage": entry["stage"],
                            "sha256": metadata["model_sha256"]} for entry, metadata in options()]}

    @router.get("/models/{model_id}/{filename}")
    def download_model(model_id: str, filename: str):
        if filename not in {"inference.json", "inference.onnx"}:
            raise HTTPException(404)
        entry, _ = model_for(model_id)
        return FileResponse(entry["run_path"] / filename, filename=filename, media_type="application/octet-stream")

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
        import numpy as np

        if file.size and file.size > MAX_ARCHIVE:
            raise HTTPException(413, "索引包最大为 48 MB，请分段导入。")
        try:
            with ZipFile(file.file) as archive:
                infos = archive.infolist()
                if len(infos) > 2001 or sum(info.file_size for info in infos) > 64 * 1024 * 1024:
                    raise HTTPException(413, "索引包内容过大，请分段导入。")
                names = set(archive.namelist())
                if len(names) != len(infos):
                    raise HTTPException(422, "索引包有重复文件。")
                bundle = Bundle.model_validate_json(archive.read("manifest.json"))
                if not any(metadata["model_sha256"] == bundle.model_sha256 for _, metadata in options()):
                    raise HTTPException(409, "索引使用的模型与网站上的模型不同，请用当前模型重新建库。")
                with db() as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    existing = connection.execute("SELECT tracks FROM bundles WHERE id=?", (bundle.id,)).fetchone()
                    if existing:
                        return {"id": bundle.id, "tracks": existing["tracks"], "duplicate": True}
                    camera = connection.execute("SELECT * FROM cameras WHERE id=?", (bundle.camera,)).fetchone()
                    if not camera or camera["modality"] != bundle.modality:
                        raise HTTPException(409, "请先在地图上登记该摄像头，并使编号与模态和索引包一致。")
                    connection.execute("INSERT INTO bundles VALUES(?,?,?,?,?,?,?)",
                                       (bundle.id, bundle.camera, bundle.model_sha256, bundle.source_name,
                                        utc(bundle.start), utc(bundle.start + timedelta(seconds=bundle.duration)), len(bundle.tracks)))
                    for index, track in enumerate(bundle.tracks):
                        snapshot = track.start if track.snapshot is None else track.snapshot
                        if not track.start < track.end <= bundle.duration or not track.start <= snapshot <= track.end:
                            raise HTTPException(422, "片段时间超出录像覆盖范围。")
                        image = jpeg(archive.read(track.image), 3_000_000, (400, 640))
                        vector = np.asarray(track.embedding, dtype="<f4")
                        norm = float(np.linalg.norm(vector))
                        if not np.isfinite(norm) or not 0.98 <= norm <= 1.02:
                            raise HTTPException(422, "索引包含无效的行人特征。")
                        connection.execute("INSERT INTO tracks VALUES(?,?,?,?,?,?,?,?)",
                                           (f"{bundle.id}-{index}", bundle.id, bundle.camera,
                                            utc(bundle.start + timedelta(seconds=track.start)),
                                            utc(bundle.start + timedelta(seconds=track.end)), snapshot,
                                            image, (vector / norm).tobytes()))
        except (BadZipFile, KeyError, ValidationError, RuntimeError, NotImplementedError, OverflowError) as error:
            raise HTTPException(422, "索引包格式无效，请导入本地建库脚本生成的 ZIP。") from error
        return {"id": bundle.id, "tracks": len(bundle.tracks), "duplicate": False}

    @router.get("/tracks/{track_id}/image")
    def evidence(track_id: str):
        with db() as connection:
            row = connection.execute("SELECT image FROM tracks WHERE id=?", (track_id,)).fetchone()
        if row is None:
            raise HTTPException(404)
        return Response(row["image"], media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})

    @router.post("/search")
    def search(model: str = Form(...), start: AwareDatetime = Form(...), end: AwareDatetime = Form(...),
               modality: str = Form(...), threshold: float = Form(0.55, ge=0, le=1),
               scope: str = Form("cross"), file: UploadFile = File(...)):
        import numpy as np

        if not start < end or modality not in MODALITIES or scope not in {"cross", "all"}:
            raise HTTPException(422, "请核对时间范围、查询图模态和搜索范围。")
        entry, metadata = model_for(model)
        raw = file.file.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise HTTPException(413, "查询图最大为 8 MB。")
        image = jpeg(raw, 20_000_000, (864, 864))
        start_utc, end_utc = utc(start), utc(end)
        with db() as connection:
            bundles = [dict(row) for row in connection.execute("""SELECT b.camera,b.start,b.end,b.tracks
                FROM bundles b JOIN cameras c ON c.id=b.camera WHERE b.model=? AND b.start<? AND b.end>?
                AND (?='all' OR c.modality!=?) ORDER BY b.start""",
                (metadata["model_sha256"], end_utc, start_utc, scope, modality))]
            links = [dict(row) for row in connection.execute("SELECT * FROM links")]
            cameras = [dict(row) for row in connection.execute("SELECT id,name FROM cameras WHERE ?='all' OR modality!=?",
                                                               (scope, modality))]
        matches = []
        count = 0
        if bundles:
            with TemporaryDirectory(dir=workspace()) as directory:
                from pathlib import Path
                query = Path(directory) / "query.jpg"
                query.write_bytes(image)
                vector = encode(entry, query)
            with db() as connection:
                rows = connection.execute("""SELECT t.id,t.camera,t.start,t.end,t.offset,t.embedding,
                    c.name,c.modality,b.source_name FROM tracks t JOIN cameras c ON c.id=t.camera
                    JOIN bundles b ON b.id=t.bundle WHERE b.model=? AND t.start<? AND t.end>?
                    AND (?='all' OR c.modality!=?)""", (metadata["model_sha256"], end_utc, start_utc, scope, modality))
                for row in rows:
                    count += 1
                    similarity = float(vector @ np.frombuffer(row["embedding"], dtype="<f4"))
                    if similarity >= threshold:
                        matches.append({key: row[key] for key in row.keys() if key != "embedding"} | {"score": similarity})
        matches.sort(key=lambda item: (-item["score"], item["start"], item["id"]))
        result = {"id": uuid.uuid4().hex, "created_at": utc(datetime.now(timezone.utc)),
                  "start": start_utc, "end": end_utc, "modality": modality, "threshold": threshold, "scope": scope,
                  "model": model, "model_name": entry["name"], "model_sha256": metadata["model_sha256"],
                  "coverage": bundles, "cameras": cameras, "searched": count, "matched": len(matches),
                  "candidates": matches[:100], "reviews": {}}
        result["route"] = build_route(result["candidates"], links)
        with db() as connection:
            connection.execute("INSERT INTO queries VALUES(?,?,?,?)",
                               (result["id"], result["created_at"], json.dumps(result, ensure_ascii=False), image))
            connection.execute("DELETE FROM queries WHERE rowid IN (SELECT rowid FROM queries ORDER BY rowid DESC LIMIT -1 OFFSET 90)")
        return result

    @router.get("/queries")
    def history():
        with db() as connection:
            return {"items": [{key: item[key] for key in ("id", "created_at", "start", "end")}
                              for (payload,) in connection.execute("SELECT payload FROM queries ORDER BY rowid DESC")
                              for item in [json.loads(payload)]]}

    @router.get("/queries/{query_id}")
    def prior_query(query_id: str):
        with db() as connection:
            row = connection.execute("SELECT payload FROM queries WHERE id=?", (query_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "该查询不存在或已超出保留范围。")
        return json.loads(row["payload"])

    @router.get("/queries/{query_id}/image")
    def query_image(query_id: str):
        with db() as connection:
            row = connection.execute("SELECT image FROM queries WHERE id=?", (query_id,)).fetchone()
        if not row:
            raise HTTPException(404)
        return Response(row["image"], media_type="image/jpeg")

    @router.post("/queries/{query_id}/review")
    def review(query_id: str, choice: Review):
        with db() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT payload FROM queries WHERE id=?", (query_id,)).fetchone()
            if not row:
                raise HTTPException(404)
            result = json.loads(row["payload"])
            if choice.track not in {item["id"] for item in result["candidates"]}:
                raise HTTPException(422, "请在当前任务内选择候选。")
            result["reviews"][choice.track] = choice.decision
            allowed = [item for item in result["candidates"] if result["reviews"].get(item["id"]) != "rejected"]
            result["route"] = build_route(allowed, [dict(link) for link in connection.execute("SELECT * FROM links")])
            connection.execute("UPDATE queries SET payload=? WHERE id=?", (json.dumps(result, ensure_ascii=False), query_id))
        return result

    return router

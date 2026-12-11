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
from .model_registry import artifact_paths
from .reid_preferences import read_preference
from .reid_runtime import artifact_hashes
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


def create_router(workspace, available_models, encode=None, *, encode_with_info=None):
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
        with db() as connection:
            connection.execute("BEGIN")
            cameras = [dict(row) for row in connection.execute("SELECT * FROM cameras ORDER BY id")]
            links = [dict(row) for row in connection.execute("SELECT * FROM links ORDER BY source,target")]
            bundles = [dict(row) for row in connection.execute("SELECT * FROM bundles ORDER BY start DESC")]
            versions = {item["id"]: [] for item in bundles}
            for row in connection.execute("SELECT id,model,backend,device,device_name,feature_source FROM bundle_versions"):
                versions[row["id"]].append(dict(row))
            for bundle in bundles:
                bundle["versions"] = versions[bundle["id"]]
            plan = bool(connection.execute("SELECT 1 FROM plan WHERE id=1").fetchone())
        choices = []
        for entry in options():
            hashes = artifact_hashes(entry)
            downloads = list(export_files(entry))
            choices.append({"id": entry["id"], "name": entry["name"], "stage": entry["stage"],
                            "sha256": next(iter(hashes), None), "artifact_hashes": hashes, "downloads": downloads})
        return {"cameras": cameras, "links": links, "bundles": bundles, "plan": plan, "models": choices}

    @router.get("/capture-status")
    def capture_status():
        from capture.queue import SegmentQueue
        root = workspace() / "capture"
        if not (root / "capture.sqlite").is_file():
            return {"registered": False}
        return {"registered": True, **SegmentQueue(root).status()}

    @router.get("/gallery")
    def gallery(page: int = Query(1, ge=1, le=100_000_000), page_size: int = Query(24, ge=1, le=100),
                modality: str = Query("all", pattern=r"^(all|visible|thermal)$"),
                camera: str | None = Query(None, pattern=r"^[A-Za-z0-9_-]{1,32}$"),
                start: AwareDatetime | None = None, end: AwareDatetime | None = None,
                order: str = Query("appearance", pattern=r"^(appearance|recent)$")):
        if start is not None and end is not None and start >= end:
            raise HTTPException(422, "结束时间需晚于开始时间。")
        with db() as connection:
            return list_gallery(connection, page, page_size, modality, camera,
                                utc(start) if start is not None else None, utc(end) if end is not None else None,
                                order=order)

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

    def recording_response(track_id, clip):
        # Workspace selection is resolved from the authenticated request on each call.
        owner = workspace()
        with trajectory_db(owner) as connection:
            row = connection.execute("""SELECT t.bundle,t.offset,f.recording,f.ref FROM tracks t
                JOIN local_frames f ON f.track=t.id WHERE t.id=?""", (track_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "该工作区没有此候选对应的本地原帧。")

        from capture.queue import SegmentQueue
        from capture.playback import render_frame, render_clip
        queue = SegmentQueue(owner / "capture")
        try:
            segment = queue.segment_for_bundle(row["bundle"])
        except FileNotFoundError:
            segment = None
        if segment is None or segment.id != row["recording"]:
            raise HTTPException(404, "对应的本地录像尚未就绪或已移走。")
        if not media_slots.acquire(blocking=False):
            raise HTTPException(429, "正在读取其他录像，请稍后重试。")
        try:
            if clip:
                data = render_clip(segment, queue.neighbors(segment), row["offset"])
            else:
                data = render_frame(segment.path, FrameRef.model_validate_json(row["ref"]))
        except (ValueError, OSError, RuntimeError, ImportError, IndexError) as error:
            raise HTTPException(422, "暂时无法解码原始录像，请核对文件和本机编解码器。") from error
        finally:
            media_slots.release()
        return Response(data, media_type="video/mp4" if clip else "image/jpeg",
                        headers={"Cache-Control": "private, no-store"})

    @router.get("/tracks/{track_id}/frame")
    def original_frame(track_id: str):
        return recording_response(track_id, clip=False)

    @router.get("/tracks/{track_id}/clip")
    def original_clip(track_id: str):
        return recording_response(track_id, clip=True)

    @router.post("/search")
    def search(model: str = Form(...), start: AwareDatetime = Form(...), end: AwareDatetime = Form(...),
               modality: str = Form(...), threshold: float = Form(0.55, ge=0, le=1),
               scope: str = Form("cross"), file: UploadFile = File(...),
               device: Literal["auto", "cpu", "gpu"] | None = Form(None)):
        import numpy as np

        if not start < end or modality not in MODALITIES or scope not in {"cross", "all"}:
            raise HTTPException(422, "请核对时间范围、查询图模态和搜索范围。")
        entry = model_for(model)
        raw = file.file.read(8 * 1024 * 1024 + 1)
        if len(raw) > 8 * 1024 * 1024:
            raise HTTPException(413, "查询图最大为 8 MB。")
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
        matches = []
        count = 0
        with db() as connection:
            connection.execute("BEGIN")
            bundles = [dict(row) for row in connection.execute("""SELECT b.camera,b.start,b.end,b.tracks,b.feature_source
                FROM bundle_versions b JOIN cameras c ON c.id=b.camera WHERE b.model=? AND b.start<? AND b.end>?
                AND (?='all' OR c.modality!=?) ORDER BY b.start""", (sha, end_utc, start_utc, scope, modality))]
            links = [dict(row) for row in connection.execute("SELECT * FROM links")]
            cameras = [dict(row) for row in connection.execute("SELECT id,name FROM cameras WHERE ?='all' OR modality!=?",
                                                               (scope, modality))]
            if bundles:
                rows = connection.execute("""SELECT t.id,t.camera,t.start,t.end,t.offset,t.embedding,
                    c.name,c.modality,b.source_name,b.start AS recording_start,f.ref AS local_frame
                    FROM track_versions t JOIN cameras c ON c.id=t.camera LEFT JOIN local_frames f ON f.track=t.id
                    JOIN bundles b ON b.id=t.bundle WHERE t.model=? AND t.start<? AND t.end>=?
                    AND (?='all' OR c.modality!=?)""", (sha, end_utc, start_utc, scope, modality))
                for row in rows:
                    count += 1
                    similarity = float(vector @ np.frombuffer(row["embedding"], dtype="<f4"))
                    if similarity >= threshold:
                        snapshot = snapshot_time(row["recording_start"], row["offset"])
                        candidate = {key: row[key] for key in row.keys()
                                     if key not in {"embedding", "recording_start", "local_frame"}}
                        candidate.update(score=similarity, snapshot_at=utc(snapshot),
                                         snapshot_in_window=start <= snapshot < end)
                        if row["local_frame"]:
                            candidate["frame_index"] = json.loads(row["local_frame"])["index"]
                        matches.append(candidate)
        matches.sort(key=lambda item: (-item["score"], item["start"], item["id"]))
        result = {"id": uuid.uuid4().hex, "created_at": utc(datetime.now(timezone.utc)),
                  "start": start_utc, "end": end_utc, "modality": modality, "threshold": threshold, "scope": scope,
                  "model": model, "model_name": entry["name"], "model_sha256": sha, "runtime": runtime,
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

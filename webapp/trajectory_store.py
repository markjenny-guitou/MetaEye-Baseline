"""Persistent trajectory schema and transactional index import shared by HTTP and capture."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import io
import json
import re
from pathlib import Path
import sqlite3
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException
from PIL import Image, ImageOps
from pydantic import ValidationError

from metaeye.trajectory_schema import Bundle, MAX_ARCHIVE, MAX_EXPANDED_ARCHIVE, MAX_TRACKS, MODALITIES
from .sqlite_backup import backup_before_migration
from .trajectory_results import ensure_query_schema


def utc(value):
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


_SCHEMA = """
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
CREATE TABLE IF NOT EXISTS local_frames (track TEXT PRIMARY KEY, recording TEXT NOT NULL, ref TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS managed_recordings (recording TEXT PRIMARY KEY, bundle TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS sample_frames (track TEXT PRIMARY KEY, refs TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reid_bundles (bundle TEXT, model TEXT, feature_source TEXT NOT NULL,
    PRIMARY KEY(bundle,model));
CREATE TABLE IF NOT EXISTS reid_features (track TEXT, model TEXT, embedding BLOB NOT NULL,
    PRIMARY KEY(track,model));
CREATE INDEX IF NOT EXISTS reid_features_model ON reid_features(model,track);
CREATE TABLE IF NOT EXISTS reid_runs (bundle TEXT, model TEXT, backend TEXT, device TEXT, device_name TEXT,
    PRIMARY KEY(bundle,model));
CREATE TABLE IF NOT EXISTS evidence_frames (recording TEXT NOT NULL, frame_index INTEGER NOT NULL,
    path TEXT NOT NULL, PRIMARY KEY(recording,frame_index));
CREATE TABLE IF NOT EXISTS reid_pending (bundle TEXT PRIMARY KEY, retry_after REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS reid_pending_due ON reid_pending(retry_after);
CREATE VIEW IF NOT EXISTS bundle_versions AS
    SELECT variants.*,r.backend,r.device,r.device_name FROM (
        SELECT id,camera,model,source_name,start,end,tracks,'original' AS feature_source FROM bundles WHERE model IS NOT NULL
        UNION ALL SELECT b.id,b.camera,v.model,b.source_name,b.start,b.end,b.tracks,v.feature_source
                  FROM reid_bundles v JOIN bundles b ON b.id=v.bundle
    ) variants LEFT JOIN reid_runs r ON r.bundle=variants.id AND r.model=variants.model;
CREATE VIEW IF NOT EXISTS track_versions AS
    SELECT t.id,t.bundle,t.camera,t.start,t.end,t.offset,b.model,t.embedding
    FROM tracks t JOIN bundles b ON b.id=t.bundle WHERE b.model IS NOT NULL AND t.embedding IS NOT NULL
    UNION ALL SELECT t.id,t.bundle,t.camera,t.start,t.end,t.offset,v.model,v.embedding
              FROM reid_features v JOIN tracks t ON t.id=v.track;
"""


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def _ensure_schema(db, path):
    if _table(db, "bundle_image_totals"):
        return
    db.execute("BEGIN IMMEDIATE")
    if not _table(db, "bundle_image_totals"):
        if _table(db, "tracks"):
            backup_before_migration(path, "frame-evidence")
        db.execute("DROP VIEW IF EXISTS bundle_versions")
        db.execute("DROP VIEW IF EXISTS track_versions")
        for statement in _SCHEMA.split(";"):
            if statement.strip():
                db.execute(statement)
        # Preserve lifetime admissions when the retention policy removes browsable images.
        db.execute("CREATE TABLE bundle_image_totals (bundle TEXT PRIMARY KEY, images INTEGER NOT NULL)")
        db.execute("INSERT INTO bundle_image_totals SELECT id,tracks FROM bundles")
        for event, action in (("insert", "INSERT"), ("update", "UPDATE OF tracks")):
            db.execute(f"""CREATE TRIGGER bundle_image_total_{event} AFTER {action} ON bundles BEGIN
                INSERT INTO bundle_image_totals VALUES (NEW.id,NEW.tracks)
                ON CONFLICT(bundle) DO UPDATE SET images=MAX(images,excluded.images);
                END""")
        db.execute("""INSERT OR IGNORE INTO managed_recordings(recording,bundle)
                      SELECT DISTINCT f.recording,t.bundle FROM local_frames f JOIN tracks t ON t.id=f.track""")
        db.execute("""INSERT OR IGNORE INTO reid_pending(bundle) SELECT b.id FROM bundles b
                      WHERE b.model IS NULL AND NOT EXISTS (SELECT 1 FROM reid_bundles v WHERE v.bundle=b.id)""")
    db.commit()


@contextmanager
def trajectory_db(workspace_dir):
    path = Path(workspace_dir) / "trajectory.sqlite"
    existing = path.is_file()
    with closing(sqlite3.connect(path, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        with db:
            _ensure_schema(db, path)
            ensure_query_schema(db, path, existing)
            yield db


def snapshot_time(recording_start, offset):
    return datetime.fromisoformat(recording_start) + timedelta(seconds=offset)


def list_gallery(connection, page, page_size, modality, camera, start, end, *, order="appearance", sha=None):
    # An importer may commit while the browser is open. Read counts and cards from one snapshot.
    connection.execute("BEGIN")
    summary = dict(connection.execute("""
        SELECT COUNT(*) AS recordings, COALESCE(SUM(b.tracks), 0) AS tracklets,
               COALESCE(SUM(totals.images), 0) AS ingested,
               COALESCE(SUM(CASE WHEN c.modality='visible' THEN b.tracks END), 0) AS visible,
               COALESCE(SUM(CASE WHEN c.modality='thermal' THEN b.tracks END), 0) AS thermal
        FROM bundles b JOIN cameras c ON c.id=b.camera LEFT JOIN bundle_image_totals totals ON totals.bundle=b.id
    """).fetchone())
    latest_start = connection.execute("SELECT MAX(start) FROM tracks").fetchone()[0]
    # Indexed rowid lookup detects a completed backfill even when the gallery count is unchanged.
    summary["version"] = sha
    summary["feature_revision"] = connection.execute("SELECT COALESCE(MAX(rowid),0) FROM reid_bundles").fetchone()[0]
    summary["latest_at"] = None
    if latest_start is not None:
        # The last snapshot must come from a track ending at or after the newest track's start.
        # The earliest overlapping bundle bounds the scan on the existing tracks_window index.
        recent = connection.execute("""
            SELECT b.start, t.offset FROM tracks t JOIN bundles b ON b.id=t.bundle
            WHERE t.start >= (SELECT MIN(start) FROM bundles WHERE tracks>0 AND end>=?)
              AND t.end >= ?
        """, (latest_start, latest_start))
        summary["latest_at"] = utc(max(snapshot_time(row["start"], row["offset"]) for row in recent))

    filters = []
    params = []
    for clause, value in (("c.modality = ?", None if modality == "all" else modality),
                          ("t.camera = ?", camera), ("t.end >= ?", start), ("t.start < ?", end)):
        if value is not None:
            filters.append(clause)
            params.append(value)
    where = " WHERE " + " AND ".join(filters) if filters else ""
    total = summary["tracklets"] if modality == "all" else summary[modality]
    if camera is not None or start is not None or end is not None:
        total = connection.execute(
            "SELECT COUNT(*) FROM tracks t JOIN cameras c ON c.id=t.camera" + where, params
        ).fetchone()[0]
    # Older footage can be indexed after newer footage. Use insertion order for the live gallery.
    ordering = "t.rowid DESC" if order == "recent" else "t.start DESC, t.end DESC, t.id DESC"
    rows = connection.execute("""
        SELECT t.id, t.camera, c.name AS camera_name, c.modality, t.start, t.end,
               b.start AS recording_start, t.offset, f.track IS NOT NULL AS has_local_frame,
               f.recording AS recording_id, json_extract(f.ref,'$.index') AS frame_index,
               (t.embedding IS NOT NULL OR EXISTS (
                    SELECT 1 FROM reid_features v WHERE v.track=t.id)) AS searchable,
               ((b.model=? AND t.embedding IS NOT NULL) OR EXISTS (
                    SELECT 1 FROM reid_features v WHERE v.track=t.id AND v.model=?)) AS compatible
        FROM tracks t JOIN bundles b ON b.id=t.bundle JOIN cameras c ON c.id=t.camera
        LEFT JOIN local_frames f ON f.track=t.id
        """ + where + " ORDER BY " + ordering + " LIMIT ? OFFSET ?",
        (sha, sha, *params, page_size, (page - 1) * page_size))
    items = []
    for row in rows:
        item = dict(row)
        item["snapshot_at"] = utc(snapshot_time(item.pop("recording_start"), item.pop("offset")))
        item["has_local_frame"] = bool(item["has_local_frame"])
        encoded = item.pop("searchable")
        compatible = item.pop("compatible")
        item["feature_status"] = ("ready" if compatible else "pending" if not encoded
                                  else "version" if sha else "unchecked")
        item["image_url"] = f"/api/trajectory/tracks/{item['id']}/image"
        items.append(item)
    return {"summary": summary, "total": total, "page": page, "page_size": page_size, "items": items}


def ensure_local_camera(workspace_dir, camera_id, modality):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", camera_id) or modality not in MODALITIES:
        raise HTTPException(422, "机位编号或模态不正确。")
    with trajectory_db(workspace_dir) as connection:
        connection.execute("INSERT OR IGNORE INTO cameras(id,name,modality,x,y) VALUES(?,?,?,0.5,0.5)",
                           (camera_id, camera_id, modality))
        registered = connection.execute("SELECT modality FROM cameras WHERE id=?", (camera_id,)).fetchone()
        if registered["modality"] != modality:
            raise HTTPException(409, "该机位已使用其他模态，请核对输入或注册独立机位。")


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


def import_index(workspace_dir, source, model_hashes, *, recording_id=None, evidence_frames=None):
    import numpy as np

    source.seek(0, 2)
    size = source.tell()
    source.seek(0)
    if size > MAX_ARCHIVE:
        raise HTTPException(413, "索引包最大为 48 MB，请分段导入。")
    try:
        with ZipFile(source) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_TRACKS + 1 or sum(info.file_size for info in infos) > MAX_EXPANDED_ARCHIVE:
                raise HTTPException(413, "索引包内容过大，请分段导入。")
            names = set(archive.namelist())
            if len(names) != len(infos):
                raise HTTPException(422, "索引包有重复文件。")
            bundle = Bundle.model_validate_json(archive.read("manifest.json"))
            if recording_id is not None and (bundle.version not in (2, 3) or recording_id != bundle.recording_id):
                raise HTTPException(422, "索引与本机登记的录像不匹配。")
            if bundle.version == 3:
                required = {ref.index for t in bundle.tracks for ref in (t.sample_frames or [t.frame])}
                if recording_id is None or evidence_frames is None or required != set(evidence_frames):
                    raise HTTPException(422, "无特征的检测结果必须由本机建库任务与对应原帧一起保存。")
            elif bundle.model_sha256 not in model_hashes:
                raise HTTPException(409, "索引使用的模型与网站上的模型不同，请用当前模型重新建库。")
            with trajectory_db(workspace_dir) as connection:
                connection.execute("BEGIN IMMEDIATE")
                if recording_id is not None:
                    published = connection.execute("""SELECT b.id,b.tracks FROM managed_recordings m
                        JOIN bundles b ON b.id=m.bundle WHERE m.recording=?""", (recording_id,)).fetchone()
                    if published:
                        return {"id": published["id"], "tracks": published["tracks"], "duplicate": True}
                source_key = (bundle.camera, bundle.model_sha256, bundle.source_name,
                              utc(bundle.start), utc(bundle.start + timedelta(seconds=bundle.duration)))
                existing = connection.execute("""
                    SELECT tracks, (camera=? AND model=? AND source_name=? AND start=? AND end=?) AS same_source
                    FROM bundles WHERE id=?
                """, (*source_key, bundle.id)).fetchone()
                if existing and recording_id is None:
                    if existing["tracks"] or not bundle.tracks or bundle.version != 1:
                        return {"id": bundle.id, "tracks": existing["tracks"], "duplicate": True}
                    if not existing["same_source"]:
                        raise HTTPException(409, "索引编号已存在，但录像来源、模型或时段不一致。")
                camera = connection.execute("SELECT * FROM cameras WHERE id=?", (bundle.camera,)).fetchone()
                if not camera or camera["modality"] != bundle.modality:
                    raise HTTPException(409, "请先在地图上登记该摄像头，并使编号与模态和索引包一致。")
                if existing:
                    # Refill/replace changes the observations underlying any previously derived features.
                    connection.execute("DELETE FROM reid_features WHERE track IN (SELECT id FROM tracks WHERE bundle=?)",
                                       (bundle.id,))
                    connection.execute("DELETE FROM reid_bundles WHERE bundle=?", (bundle.id,))
                    connection.execute("DELETE FROM reid_runs WHERE bundle=?", (bundle.id,))
                if existing and recording_id is None:
                    # Fill a matching empty offline index in place. The inserts below validate every track.
                    connection.execute("UPDATE bundles SET tracks=? WHERE id=?", (len(bundle.tracks), bundle.id))
                else:
                    # A previously uploaded package can never grant access to local video.
                    if existing:
                        connection.execute("DELETE FROM local_frames WHERE track IN (SELECT id FROM tracks WHERE bundle=?)", (bundle.id,))
                        connection.execute("DELETE FROM tracks WHERE bundle=?", (bundle.id,))
                        connection.execute("DELETE FROM bundles WHERE id=?", (bundle.id,))
                    connection.execute("INSERT INTO bundles(id,camera,model,source_name,start,end,tracks) VALUES(?,?,?,?,?,?,?)",
                                       (bundle.id, *source_key, len(bundle.tracks)))
                for index, track in enumerate(bundle.tracks):
                    snapshot = track.start if track.snapshot is None else track.snapshot
                    if (track.end > bundle.duration or not track.start <= snapshot <= track.end or
                            (bundle.version < 3 and track.start == track.end)):
                        raise HTTPException(422, "片段时间超出录像覆盖范围。")
                    image = jpeg(archive.read(track.image), 3_000_000, (400, 640))
                    feature = None
                    if track.embedding is not None:
                        vector = np.asarray(track.embedding, dtype="<f4")
                        norm = float(np.linalg.norm(vector))
                        if not np.isfinite(norm) or not 0.98 <= norm <= 1.02:
                            raise HTTPException(422, "索引包含无效的行人特征。")
                        feature = (vector / norm).tobytes()
                    connection.execute("INSERT INTO tracks(id,bundle,camera,start,end,offset,image,embedding) VALUES(?,?,?,?,?,?,?,?)",
                                       (f"{bundle.id}-{index}", bundle.id, bundle.camera,
                                        utc(bundle.start + timedelta(seconds=track.start)),
                                        utc(bundle.start + timedelta(seconds=track.end)), snapshot,
                                        image, feature))
                    if recording_id is not None:
                        connection.execute("INSERT INTO local_frames(track,recording,ref) VALUES(?,?,?)",
                                           (f"{bundle.id}-{index}", recording_id, track.frame.model_dump_json()))
                        if track.sample_frames:
                            refs = json.dumps([frame.model_dump() for frame in track.sample_frames])
                            connection.execute("INSERT INTO sample_frames VALUES(?,?)", (f"{bundle.id}-{index}", refs))
                if recording_id is not None:
                    connection.execute("INSERT INTO managed_recordings VALUES(?,?)", (recording_id, bundle.id))
                    if bundle.version == 3:
                        connection.execute("INSERT INTO reid_pending(bundle) VALUES(?)", (bundle.id,))
                    if evidence_frames:
                        from capture.evidence import register_frames
                        register_frames(connection, recording_id, evidence_frames)
                if bundle.inference:
                    connection.execute("INSERT INTO reid_runs VALUES(?,?,?,?,?)",
                                       (bundle.id, bundle.model_sha256, bundle.inference.backend,
                                        bundle.inference.device, bundle.inference.device_name))
    except (BadZipFile, KeyError, ValidationError, RuntimeError, NotImplementedError, OverflowError) as error:
        raise HTTPException(422, "索引包格式无效，请导入本地建库脚本生成的 ZIP。") from error
    return {"id": bundle.id, "tracks": len(bundle.tracks), "duplicate": bool(existing and recording_id is not None)}

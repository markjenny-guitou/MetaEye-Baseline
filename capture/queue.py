"""Durable queue and local media registry scoped to one MetaEye workspace."""

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from uuid import uuid4


class QueueBusy(RuntimeError):
    """An operating-system lock is owned by another recorder or worker."""


@dataclass(frozen=True)
class Segment:
    id: str
    camera: str
    modality: str
    path: Path
    start: datetime
    session: str | None


def capture_metadata(camera, modality, start):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", camera):
        raise ValueError("摄像头编号应为 1 至 32 位字母、数字、下划线或短横线。")
    if modality not in {"visible", "thermal"}:
        raise ValueError("请选择 visible 或 thermal 模态。")
    if start.utcoffset() is None:
        raise ValueError("录像开始时间必须带时区。")
    return start.astimezone(timezone.utc)


class SegmentQueue:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.media = self.root / "recordings"
        self.media.mkdir(exist_ok=True)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS segments (
                    id TEXT PRIMARY KEY, camera TEXT NOT NULL, modality TEXT NOT NULL,
                    path TEXT NOT NULL UNIQUE, start TEXT NOT NULL, session TEXT,
                    state TEXT NOT NULL, bundle TEXT, error TEXT
                );
                CREATE INDEX IF NOT EXISTS segments_pending ON segments(state,start);
                CREATE INDEX IF NOT EXISTS segments_session ON segments(session,camera,start);
                CREATE UNIQUE INDEX IF NOT EXISTS segments_bundle ON segments(bundle);
            """)

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.root / "capture.sqlite", timeout=12)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def _path(self, stored):
        path = (self.root / stored).resolve()
        if not path.is_relative_to(self.media) or path == self.media:
            raise ValueError("录像位置超出当前工作区。")
        return path

    def _segment(self, row):
        return Segment(row["id"], row["camera"], row["modality"], self._path(row["path"]),
                       datetime.fromisoformat(row["start"]), row["session"])

    def _new_segment(self, key, camera, modality, start, suffix, session):
        start = capture_metadata(camera, modality, start)
        folder = self.media / camera / start.strftime("%Y-%m-%d")
        path = self._path((folder / f"{key}{suffix}").relative_to(self.root))
        path.parent.mkdir(parents=True, exist_ok=True)
        return Segment(key, camera, modality, path, start, session)

    def _insert(self, db, segment, state):
        db.execute("""INSERT INTO segments (id,camera,modality,path,start,session,state)
                      VALUES (?,?,?,?,?,?,?)""",
                   (segment.id, segment.camera, segment.modality,
                    segment.path.relative_to(self.root).as_posix(),
                    segment.start.isoformat(timespec="microseconds"), segment.session, state))

    def begin_recording(self, camera, modality, start, session):
        segment = self._new_segment(uuid4().hex, camera, modality, start, ".mkv", session)
        with self._db() as db:
            self._insert(db, segment, "recording")
        return segment

    def publish(self, segment, temporary):
        # A final filename is visible only once the muxer has written its trailer.
        # claim() also promotes it if the process stops between rename and commit.
        os.replace(temporary, segment.path)
        with self._db() as db:
            db.execute("UPDATE segments SET state='pending' WHERE id=? AND state='recording'",
                       (segment.id,))

    def register_file(self, path, camera, modality, start):
        """Copy an existing recording. Same bytes/camera/modality/start reuse one job."""
        start = capture_metadata(camera, modality, start)
        source = Path(path).resolve(strict=True)
        if not source.is_file() or source.suffix.lower() not in {".mkv", ".mp4", ".mov", ".avi", ".ts", ".m4v"}:
            raise ValueError("请选择本地录像文件（MKV、MP4、MOV、AVI、TS 或 M4V）。")
        if shutil.disk_usage(self.root).free < source.stat().st_size:
            raise OSError("本地磁盘空间不足以复制该录像。")
        temporary = self.media / f".{uuid4().hex}.part"
        digest = hashlib.sha256()
        try:
            with source.open("rb") as reader, temporary.open("xb") as writer:
                while block := reader.read(1024 * 1024):
                    digest.update(block)
                    writer.write(block)
            identity = json.dumps([camera, modality, start.isoformat(), digest.hexdigest()])
            key = hashlib.sha256(identity.encode()).hexdigest()
            segment = self._new_segment(key, camera, modality, start, source.suffix.lower(), None)
            with self.registration_lock(key), self._db() as db:
                # An explicit re-import can restore a video after its original retention window.
                from .retention import forget_progress
                forget_progress(self.root, key)
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT * FROM segments WHERE id=?", (key,)).fetchone()
                if row:
                    existing = self._segment(row)
                    if not existing.path.is_file() or row["state"] == "expired":
                        os.replace(temporary, existing.path)
                    if row["state"] == "expired":
                        db.execute("UPDATE segments SET state='pending',error=NULL WHERE id=?", (key,))
                    return existing
                os.replace(temporary, segment.path)
                self._insert(db, segment, "pending")
            return segment
        finally:
            temporary.unlink(missing_ok=True)

    @contextmanager
    def _lock(self, name):
        # OS-backed SQLite locks release even after a forced process exit.
        with closing(sqlite3.connect(self.root / f"{name}.lock.sqlite", timeout=0)) as guard:
            try:
                guard.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorname in {"SQLITE_BUSY", "SQLITE_LOCKED"}:
                    raise QueueBusy("同一工作区已有相同任务正在运行。") from None
                raise
            yield

    def registration_lock(self, recording):
        if not re.fullmatch(r"(?:[a-f0-9]{32}|[a-f0-9]{64})", recording):
            raise ValueError("无效的录像段编号。")
        return self._lock("registration-" + recording[:2])

    def media_lock(self, bundle):
        if not re.fullmatch(r"[a-f0-9]{64}", bundle):
            raise ValueError("无效的录像索引编号。")
        # Recompute and expiry of the same bundle are exclusive, with bounded lock files over time.
        return self._lock("media-" + bundle[:2])

    @contextmanager
    def worker_lock(self):
        with self._lock("worker"):
            with self._db() as db:
                db.execute("UPDATE segments SET state='pending' WHERE state='processing'")
            yield

    @contextmanager
    def recorder_lock(self, camera):
        capture_metadata(camera, "visible", datetime.now(timezone.utc))
        with self._lock(f"recorder-{camera}"):
            with self._db() as db:
                rows = db.execute("SELECT * FROM segments WHERE camera=? AND state='recording'",
                                  (camera,)).fetchall()
                for row in rows:
                    if self._segment(row).path.is_file():
                        db.execute("UPDATE segments SET state='pending' WHERE id=?", (row["id"],))
                    else:
                        db.execute("UPDATE segments SET state='incomplete', error=? WHERE id=?",
                                   ("录制中断，保留未封装的临时文件。", row["id"]))
            yield

    def mark_incomplete(self, segment, message):
        with self._db() as db:
            db.execute("UPDATE segments SET state='incomplete', error=? WHERE id=? AND state='recording'",
                       (message, segment.id))

    def claim(self):
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            for row in db.execute("SELECT * FROM segments WHERE state='recording'").fetchall():
                if self._segment(row).path.is_file():
                    db.execute("UPDATE segments SET state='pending' WHERE id=?", (row["id"],))
            row = db.execute("SELECT * FROM segments WHERE state='pending' ORDER BY start,id LIMIT 1").fetchone()
            if row is None:
                return None
            db.execute("UPDATE segments SET state='processing' WHERE id=?", (row["id"],))
            return self._segment(row)

    def complete(self, segment_id, bundle_id):
        with self._db() as db:
            changed = db.execute("""UPDATE segments SET state='completed',bundle=?,error=NULL
                                    WHERE id=? AND state='processing'""", (bundle_id, segment_id))
            if not changed.rowcount:
                raise RuntimeError("录像段未处于处理中。")

    def fail(self, segment_id, message):
        with self._db() as db:
            db.execute("UPDATE segments SET state='failed', error=? WHERE id=? AND state='processing'",
                       (message, segment_id))

    def retry_failed(self):
        with self._db() as db:
            return db.execute("UPDATE segments SET state='pending',error=NULL WHERE state='failed'").rowcount

    def camera_backlog(self, camera):
        with self._db() as db:
            return db.execute("""SELECT 1 FROM segments WHERE camera=?
                AND state IN ('pending','processing') LIMIT 1""", (camera,)).fetchone() is not None

    def status(self):
        with self._db() as db:
            counts = dict.fromkeys(("recording", "pending", "processing", "completed", "failed", "incomplete"), 0)
            counts.update(dict(db.execute("SELECT state,count(*) FROM segments GROUP BY state")))
            counts["latest_completed_start"] = db.execute(
                "SELECT max(start) FROM segments WHERE state='completed'").fetchone()[0]
            counts["recent_errors"] = [dict(row) for row in db.execute(
                "SELECT id,camera,start,error FROM segments WHERE error IS NOT NULL ORDER BY start DESC LIMIT 10")]
        return counts

    def segment_for_bundle(self, bundle_id):
        with self._db() as db:
            row = db.execute("SELECT * FROM segments WHERE bundle=? AND state='completed'", (bundle_id,)).fetchone()
        if row:
            segment = self._segment(row)
            if segment.path.is_file():
                return segment
        return None

    def path_for_bundle(self, bundle_id):
        segment = self.segment_for_bundle(bundle_id)
        return segment.path if segment else None

    def neighbors(self, segment):
        if not segment.session:
            return None, None
        adjacent = []
        with self._db() as db:
            for condition in ("start < ? ORDER BY start DESC", "start > ? ORDER BY start"):
                row = db.execute("SELECT * FROM segments WHERE session=? AND camera=? AND " + condition + " LIMIT 1",
                                 (segment.session, segment.camera, segment.start.isoformat(timespec="microseconds"))).fetchone()
                neighbor = self._segment(row) if row else None
                adjacent.append(neighbor if neighbor and neighbor.path.is_file() else None)
        return tuple(adjacent)

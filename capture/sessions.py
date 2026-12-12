"""One durable control record per camera. Credentials never enter the control store."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import sqlite3
from time import monotonic
from uuid import uuid4

from webapp.sqlite_backup import backup_before_migration
from .queue import QueueBusy, capture_metadata

ACTIVE = ("preparing", "connecting", "receiving", "reconnecting", "draining")


def utcnow():
    return datetime.now(timezone.utc)


class RecordingSessions:
    def __init__(self, queue):
        self.queue = queue
        self.path = queue.root / "sessions.sqlite"
        with self._db() as db:
            ready = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_history'"
            if db.execute(ready).fetchone():
                return
            db.execute("BEGIN IMMEDIATE")
            if db.execute(ready).fetchone():
                return
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sessions'").fetchone():
                backup_before_migration(self.path, "session-history")
            db.execute("""CREATE TABLE IF NOT EXISTS sessions (
                camera TEXT PRIMARY KEY, id TEXT NOT NULL, origin TEXT NOT NULL, mode TEXT NOT NULL,
                state TEXT NOT NULL, started_at TEXT NOT NULL, planned_end TEXT, last_frame_at TEXT,
                ended_at TEXT, stop_requested INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT ''
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS detector_status (
                camera TEXT PRIMARY KEY, segment TEXT NOT NULL, device TEXT NOT NULL,
                reason TEXT NOT NULL, updated_at TEXT NOT NULL)""")

            db.execute("CREATE TABLE session_history AS SELECT * FROM sessions")
            db.execute("CREATE UNIQUE INDEX history_id ON session_history(id)")
            db.execute("CREATE INDEX history_camera ON session_history(camera,started_at DESC)")
            for event in ("INSERT", "UPDATE"):
                db.execute(f"""CREATE TRIGGER history_{event} AFTER {event} ON sessions BEGIN
                    INSERT OR REPLACE INTO session_history SELECT * FROM sessions WHERE id=NEW.id;
                END""")

    def history(self, camera, page):
        self.status(camera)
        with self._db() as db:
            rows = db.execute("""SELECT * FROM session_history WHERE camera=?
                ORDER BY started_at DESC,id LIMIT 11 OFFSET ?""", (camera, (page - 1) * 10)).fetchall()
        return {"items": [dict(r) for r in rows[:10]], "more": len(rows) > 10}

    @contextmanager
    def _db(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    @contextmanager
    def open(self, camera, seconds, origin, job_id=None, mode=None):
        with self.queue.recorder_lock(camera):
            job = RecordingSession(self, camera, job_id or uuid4().hex)
            start = utcnow()
            with self._db() as db:
                db.execute("""UPDATE sessions SET state='interrupted',ended_at=?,detail=?
                              WHERE camera=? AND ended_at IS NULL""",
                           (start.isoformat(), "上次进程中断，结束时间为发现中断的时间。", camera))
                db.execute("""INSERT OR REPLACE INTO sessions(camera,id,origin,mode,state,started_at)
                              VALUES (?,?,?,?,'preparing',?)""",
                           (camera, job.id, origin, mode or ("continuous" if seconds is None else "timed"),
                            start.isoformat()))
            try:
                yield job
            except KeyboardInterrupt:
                job.finish("stopped", "操作员已停止采集。")
                raise
            except BaseException as exc:
                from .recorder import RecordingError
                if isinstance(exc, RecordingError):
                    detail = str(exc)
                elif isinstance(exc, ImportError):
                    detail = "录像环境缺少所需依赖，请检查采集解释器和 PyAV 安装。"
                else:
                    detail = "录像任务失败，请核对视频输入及本地磁盘。"
                job.finish("failed", detail)
                raise
            else:
                job.finish("stopped", "操作员已停止采集。" if job.stop_seen or seconds is None else "已到设定录制时长。")

    def status(self, camera):
        capture_metadata(camera, "visible", utcnow())
        with self._db() as db:
            row = db.execute("SELECT * FROM sessions WHERE camera=?", (camera,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        if result["state"] in ACTIVE:
            # A terminated process cannot retain this SQLite write lock. Check under
            # the same lock used to install a new owner, then condition on its ID.
            try:
                with self.queue.recorder_lock(camera):
                    with self._db() as db:
                        updated = db.execute("""UPDATE sessions SET state='interrupted', ended_at=?,detail=?
                            WHERE camera=? AND id=? AND ended_at IS NULL""",
                            (utcnow().isoformat(), "采集进程已退出。已完成的录像可继续建库。", camera, row["id"]))
                        if updated.rowcount:
                            result = dict(db.execute("SELECT * FROM sessions WHERE camera=?", (camera,)).fetchone())
            except QueueBusy:
                pass
        result["active"] = result["state"] in ACTIVE
        return result

    def record_detector(self, segment, device, reason):
        # Only the worker holding the workspace lease writes these fields.
        with self._db() as db:
            db.execute("""INSERT OR REPLACE INTO detector_status(camera,segment,device,reason,updated_at)
                VALUES (?,?,?,?,?)""", (segment.camera, segment.id, device, reason, utcnow().isoformat()))

    def detector_status(self, camera):
        with self._db() as db:
            row = db.execute("SELECT segment,device,reason,updated_at FROM detector_status WHERE camera=?",
                             (camera,)).fetchone()
        return dict(row) if row else None

    def cameras(self):
        with self._db() as db:
            return [row[0] for row in db.execute("SELECT camera FROM sessions ORDER BY camera")]

    def stop(self, camera, job_id):
        with self._db() as db:
            return bool(db.execute("""UPDATE sessions SET stop_requested=1
                WHERE camera=? AND id=? AND ended_at IS NULL""", (camera, job_id)).rowcount)


class RecordingSession:
    def __init__(self, sessions, camera, job_id):
        self.sessions = sessions
        self.camera = camera
        self.id = job_id
        self.next_stop_check = 0
        self.stop_seen = False
        self.last_frame = None
        self.next_frame_update = 0

    def set_state(self, state):
        with self.sessions._db() as db:
            db.execute("UPDATE sessions SET state=?,last_frame_at=COALESCE(?,last_frame_at) WHERE id=?",
                       (state, self.last_frame, self.id))

    def begin_stream(self, seconds):
        end = utcnow() + timedelta(seconds=seconds) if seconds is not None else None
        with self.sessions._db() as db:
            db.execute("UPDATE sessions SET state='connecting',planned_end=? WHERE id=?",
                       (end.isoformat() if end else None, self.id))

    def received(self):
        self.last_frame = utcnow().isoformat(timespec="milliseconds")
        now = monotonic()
        if now >= self.next_frame_update:
            self.set_state("receiving")
            self.next_frame_update = now + 1

    def stopping(self):
        now = monotonic()
        if not self.stop_seen and now >= self.next_stop_check:
            with self.sessions._db() as db:
                row = db.execute("SELECT stop_requested FROM sessions WHERE id=?", (self.id,)).fetchone()
            self.stop_seen = row is None or bool(row[0])
            self.next_stop_check = now + 0.5
        return self.stop_seen

    def finish(self, state, detail):
        with self.sessions._db() as db:
            db.execute("""UPDATE sessions SET state=?,ended_at=?,last_frame_at=COALESCE(?,last_frame_at),
                detail=? WHERE id=?""", (state, utcnow().isoformat(), self.last_frame, detail, self.id))

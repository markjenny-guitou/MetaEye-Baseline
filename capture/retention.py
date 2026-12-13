"""Expire owned camera media with durable, idempotent cleanup and per-recording scheduling."""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import sqlite3
from threading import Event, Thread

from .queue import QueueBusy, SegmentQueue
from webapp.sqlite_backup import backup_before_migration
from webapp.trajectory_store import trajectory_db, utc


LOG = logging.getLogger(__name__)
DEFAULT_EVIDENCE_DAYS = 30
DEFAULT_VIDEO_DAYS = 3
INTERVAL = 300


class PolicyChanged(Exception):
    pass


@contextmanager
def policy_db(workspace):
    folder = Path(workspace) / "capture"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "retention.sqlite"
    with closing(sqlite3.connect(path, timeout=15)) as db, db:
        def table(name):
            return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()

        if not table("maintenance_progress"):
            db.execute("BEGIN IMMEDIATE")
            if not table("maintenance_progress"):
                if table("policy"):
                    backup_before_migration(path, "maintenance-progress")
                db.execute("""CREATE TABLE IF NOT EXISTS policy (
                    id INTEGER PRIMARY KEY, evidence_days INTEGER NOT NULL, video_days INTEGER NOT NULL,
                    next_run REAL NOT NULL DEFAULT 0)""")
                db.execute("INSERT OR IGNORE INTO policy VALUES (1,?,?,0)", (DEFAULT_EVIDENCE_DAYS, DEFAULT_VIDEO_DAYS))
                db.execute("""CREATE TABLE maintenance_progress (
                    recording TEXT PRIMARY KEY, state TEXT NOT NULL, evidence_days INTEGER NOT NULL,
                    video_days INTEGER NOT NULL, next_due REAL)""")
            db.commit()
        yield db


def forget_progress(capture_root, recording):
    if (capture_root / "retention.sqlite").is_file():
        with policy_db(capture_root.parent) as db:
            db.execute("DELETE FROM maintenance_progress WHERE recording=?", (recording,))


def policy(workspace):
    with policy_db(workspace) as db:
        evidence, video = db.execute("SELECT evidence_days,video_days FROM policy WHERE id=1").fetchone()
    return {"evidence_days": evidence, "video_days": video}


def save_policy(workspace, evidence_days, video_days):
    if not all(type(n) is int and 1 <= n <= 3650 for n in (evidence_days, video_days)):
        raise ValueError("保存天数须为 1 至 3650 的整数。")
    with policy_db(workspace) as db:
        db.execute("UPDATE policy SET evidence_days=?,video_days=?,next_run=0 WHERE id=1",
                   (evidence_days, video_days))
    return {"evidence_days": evidence_days, "video_days": video_days}


@contextmanager
def current_policy(workspace, periods):
    # Serialize irreversible decisions with a change made in the settings form.
    with policy_db(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT evidence_days,video_days FROM policy WHERE id=1").fetchone() != periods:
            raise PolicyChanged()
        yield


def owned_video(queue, row):
    expected = queue.root / row["path"]
    video = queue._path(row["path"])
    if video != expected or video.stem != row["id"]:
        raise ValueError("录像路径与该段的登记位置不一致。")
    return video


def _expire_images(workspace, recording, bundle, cutoff, periods):
    from .evidence import evidence_path

    with current_policy(workspace, periods), trajectory_db(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT start,end FROM bundles WHERE id=?", (bundle,)).fetchone()
        if row is None:
            raise ValueError("录像索引与登记的段不一致。")
        start = datetime.fromisoformat(row["start"])
        expired = [r[0] for r in db.execute("SELECT id FROM tracks WHERE bundle=? AND offset<?",
                                             (bundle, (cutoff-start).total_seconds()))]
        if expired:
            for table in ("reid_features", "sample_frames", "local_frames"):
                db.executemany(f"DELETE FROM {table} WHERE track=?", ((t,) for t in expired))
            db.executemany("DELETE FROM tracks WHERE id=?", ((t,) for t in expired))
            db.execute("UPDATE bundles SET tracks=(SELECT count(*) FROM tracks WHERE bundle=?) WHERE id=?",
                       (bundle, bundle))
        first = db.execute("SELECT min(offset) FROM tracks WHERE bundle=?", (bundle,)).fetchone()[0]
        refs = db.execute("""SELECT f.ref,s.refs FROM local_frames f LEFT JOIN sample_frames s
            ON s.track=f.track WHERE f.recording=?""", (recording,))
        retained = set()
        for ref, samples in refs:
            retained.add(json.loads(ref)["index"])
            retained.update(sample["index"] for sample in json.loads(samples or "[]"))
        known = {index for (index,) in db.execute(
            "SELECT frame_index FROM evidence_frames WHERE recording=?", (recording,))}
        folder = evidence_path(workspace, recording, 0).parent
        if folder.is_dir():
            known.update(int(p.stem) for p in folder.iterdir() if re.fullmatch(r"(0|[1-9][0-9]*)\.jpg", p.name))
        orphaned = known - retained

    # Commit removal of owners first. The remaining evidence_frames entries are the durable
    # unlink requests. A crash or a Windows file-in-use error leaves them available for retry.
    if orphaned:
        for index in orphaned:
            evidence_path(workspace, recording, index).unlink(missing_ok=True)
        with trajectory_db(workspace) as db:
            db.executemany("DELETE FROM evidence_frames WHERE recording=? AND frame_index=?",
                           ((recording, index) for index in orphaned))
    first_image = start + timedelta(seconds=first) if first is not None else None
    return datetime.fromisoformat(row["end"]), first_image


def _completed(workspace, queue, row, now, periods):
    from .evidence import archive_bundle_frames

    evidence_days, video_days = (timedelta(days=n) for n in periods)
    recording, bundle = row["id"], row["bundle"]
    with queue.media_lock(bundle):
        end, first = _expire_images(workspace, recording, bundle, now-evidence_days, periods)
        due = [first + evidence_days] if first is not None else []
        video = owned_video(queue, row)
        if video.is_file():
            if end + video_days < now:
                if archive_bundle_frames(workspace, bundle, video):
                    with current_policy(workspace, periods):
                        video.unlink(missing_ok=True)
                elif not due:
                    raise ValueError("尚未齐备的原帧归档，保留完整录像。")
            else:
                due.append(end + video_days)
        return min(due).timestamp() if due else None


def _remove_unpublished(workspace, queue, row, now, periods):
    from .evidence import evidence_path

    # 'expired' in the capture registry is a durable unlink intent. claim() cannot acquire it.
    # Recheck actual ownership and state under the queue's write lock before setting the intent.
    with current_policy(workspace, periods), queue._db() as db:
        db.execute("BEGIN IMMEDIATE")
        actual = db.execute("SELECT * FROM segments WHERE id=?", (row["id"],)).fetchone()
        if actual is None or actual["state"] not in {"pending", "failed", "incomplete", "expired"}:
            return now.timestamp()
        with trajectory_db(workspace) as index:
            published = index.execute("SELECT bundle FROM managed_recordings WHERE recording=?", (row["id"],)).fetchone()
        if published:
            # The worker can crash between the index commit and its queue update.
            db.execute("UPDATE segments SET state='completed',bundle=?,error=NULL WHERE id=?", (published[0], row["id"]))
            return now.timestamp()
        video = owned_video(queue, row)
        media = [video]
        if actual["session"] and video.suffix == ".mkv":
            partial = video.with_suffix(".mkv.part")
            if partial.resolve() != partial:
                raise ValueError("录像临时文件位置与登记位置不一致。")
            media.append(partial)
        if actual["state"] != "expired":
            latest = max([datetime.fromisoformat(row["start"]).timestamp()] +
                         [p.stat().st_mtime for p in media if p.is_file()])
            due = latest + periods[1] * 86400
            if due >= now.timestamp():
                return due
            db.execute("UPDATE segments SET state='expired',error=? WHERE id=?",
                       ("到达完整录像保留期限，未完成建库。", row["id"]))

    for path in media:
        path.unlink(missing_ok=True)
    # A worker could have written JPEGs or the completed index archive before publishing them.
    # Restrict cleanup to application-generated names below the validated recording directory.
    recording = row["id"]
    directory = evidence_path(workspace, recording, 0).parent
    if directory.is_dir():
        for file in directory.iterdir():
            if re.fullmatch(r"(0|[1-9][0-9]*)\.jpg", file.name):
                evidence_path(workspace, recording, int(file.stem)).unlink(missing_ok=True)
    staging = queue.root / "index-staging" / f"{recording}-observations.zip"
    if staging.resolve() == staging:
        staging.unlink(missing_ok=True)
    return None


def _run_sweep(workspace, queue, now):
    prefs = policy(workspace)
    periods = (prefs["evidence_days"], prefs["video_days"])
    before = utc(now - timedelta(days=min(periods)))
    after = 0
    while True:
        with queue._db() as db:
            db.execute("ATTACH DATABASE ? AS maintenance", (str(queue.root / "retention.sqlite"),))
            rows = db.execute("""SELECT s.rowid AS seq,s.id,s.bundle,s.path,s.state,s.start,s.camera
                FROM segments s LEFT JOIN maintenance.maintenance_progress p ON p.recording=s.id
                WHERE s.rowid>? AND s.start<? AND s.state IN ('completed','pending','failed','incomplete','expired','recording')
                AND (p.recording IS NULL OR p.state<>s.state OR (p.next_due IS NOT NULL AND
                      (p.next_due<=? OR p.evidence_days<>? OR p.video_days<>?)))
                ORDER BY s.rowid LIMIT 128""", (after, before, now.timestamp(), *periods)).fetchall()
        if not rows:
            return
        for row in rows:
            after = row["seq"]
            try:
                with queue.registration_lock(row["id"]):
                    if row["state"] == "completed":
                        due = _completed(workspace, queue, row, now, periods)
                        state = "completed"
                    elif row["state"] == "recording":
                        # A dead recorder may leave an unsealed segment without another recorder to recover it.
                        with queue.recorder_lock(row["camera"]):
                            pass
                        continue
                    else:
                        due = _remove_unpublished(workspace, queue, row, now, periods)
                        state = "expired" if due is None else row["state"]
                    with policy_db(workspace) as db:
                        db.execute("INSERT OR REPLACE INTO maintenance_progress VALUES (?,?,?,?,?)",
                                   (row["id"], state, *periods, due))
            except PolicyChanged:
                return
            except QueueBusy:
                continue
            except (RuntimeError, ValueError, OSError, sqlite3.Error):
                LOG.warning("录像段 %s 本次未完成保留期维护，将重试。", row["id"], exc_info=True)


def sweep(workspace, now=None):
    workspace = Path(workspace)
    if not (workspace / "capture" / "capture.sqlite").is_file():
        return
    queue = SegmentQueue(workspace / "capture")
    try:
        with queue._lock("retention"):
            _run_sweep(workspace, queue, now or datetime.now(timezone.utc))
    except QueueBusy:
        pass


def _periodic(workspace, stop):
    while not stop.is_set():
        try:
            if (Path(workspace) / "capture" / "capture.sqlite").is_file():
                with policy_db(workspace) as db:
                    now = datetime.now(timezone.utc).timestamp()
                    due = db.execute("UPDATE policy SET next_run=? WHERE id=1 AND next_run<=?",
                                     (now + INTERVAL, now)).rowcount
                if due:
                    sweep(workspace)
        except Exception:
            LOG.exception("摄像头保留期维护暂未完成")
        stop.wait(30)


@contextmanager
def retention_service(workspace):
    stop = Event()
    thread = Thread(target=_periodic, args=(Path(workspace), stop), name="camera-retention", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=2)

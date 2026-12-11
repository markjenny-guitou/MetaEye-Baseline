"""Consume closed recordings and publish them to the local trajectory workspace."""

from pathlib import Path
import json
import sys
from threading import Event
from zipfile import BadZipFile, ZipFile

from webapp.trajectory_store import ensure_local_camera, import_index, trajectory_db
from .reindex import reindex_bundle


def process_segment(queue, workspace, indexer, segment):
    ensure_local_camera(workspace, segment.camera, segment.modality)
    staging = queue.root / "index-staging"
    staging.mkdir(exist_ok=True)
    package = staging / f"{segment.id}-{indexer.model_sha}.zip"
    # Keep a fully built package until both the trajectory DB and queue have
    # committed. A retry after either process exits can safely reimport it.
    with trajectory_db(workspace) as db:
        result = db.execute("""SELECT b.id,b.tracks FROM managed_recordings m
            JOIN bundles b ON b.id=m.bundle WHERE m.recording=?""", (segment.id,)).fetchone()
    if result is None:
        legacy = staging / (segment.id + ".zip")
        if legacy.is_file() and not package.exists():
            try:
                with ZipFile(legacy) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                if manifest.get("recording_id") == segment.id and manifest.get("model_sha256") == indexer.model_sha:
                    package = legacy
            except (BadZipFile, KeyError, ValueError):
                pass  # Leave an unusable old package for inspection; rebuild from the recording.
        if not package.is_file():
            indexer.build(segment.path, package, camera=segment.camera, modality=segment.modality,
                          start=segment.start, recording_id=segment.id)
        with package.open("rb") as source:
            result = import_index(Path(workspace), source, {indexer.model_sha}, recording_id=segment.id)
    # The previous worker may have committed with another encoder just before stopping.
    reindex_bundle(workspace, result["id"], indexer.encoder, segment)
    queue.complete(segment.id, result["id"])
    try:
        package.unlink(missing_ok=True)
    except OSError:
        print(f"索引已入库，临时包清理失败：{package.name}", file=sys.stderr)
    return result["tracks"]


def consume(queue, workspace, indexer, *, drain=False, producer_done=None, stop=None):
    """With drain=True, return when the current backlog has been consumed."""
    stop = stop if stop is not None else Event()
    failures = 0
    with queue.worker_lock():
        while not stop.is_set():
            last_pass = drain or (producer_done is not None and producer_done.is_set())
            segment = queue.claim()
            if segment is None:
                if last_pass:
                    break
                stop.wait(1)
                continue
            try:
                count = process_segment(queue, workspace, indexer, segment)
            except Exception as error:
                detail = getattr(error, "detail", None) or str(error) or type(error).__name__
                queue.fail(segment.id, str(detail)[:500])
                print(f"{segment.id} 建库失败：{detail}", file=sys.stderr, flush=True)
                failures += 1
            else:
                print(f"{segment.camera} {segment.start.isoformat()} 已入库，{count} 个候选片段。", flush=True)
    return failures

"""Consume closed recordings and publish them to the local trajectory workspace."""

from pathlib import Path
import sys
from threading import Event

from webapp.trajectory_store import ensure_local_camera, import_index


def process_segment(queue, workspace, indexer, segment):
    ensure_local_camera(workspace, segment.camera, segment.modality)
    staging = queue.root / "index-staging"
    staging.mkdir(exist_ok=True)
    package = staging / (segment.id + ".zip")
    # Keep a fully built package until both the trajectory DB and queue have
    # committed. A retry after either process exits can safely reimport it.
    if not package.is_file():
        indexer.build(segment.path, package, camera=segment.camera, modality=segment.modality,
                      start=segment.start, recording_id=segment.id)
    with package.open("rb") as source:
        result = import_index(Path(workspace), source, {indexer.model_sha}, recording_id=segment.id)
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

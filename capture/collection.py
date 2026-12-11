"""Shared recording lifecycle for local CLI and device-page capture."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event

from .queue import QueueBusy
from .recorder import RecordingError, record_camera
from .sessions import RecordingSessions


def claim_worker(leases, queue):
    try:
        leases.enter_context(queue.worker_lock())
        return True
    except QueueBusy:
        return False


def collect(queue, workspace, config, camera, modality, *, seconds, mode, segment_seconds=10,
            min_free_bytes=2 * 1024**3, indexer_factory=None, origin="cli", job_id=None):
    stop = Event()
    with RecordingSessions(queue).open(camera, seconds, origin, job_id, mode) as job, ExitStack() as leases:
        options = dict(segment_seconds=segment_seconds, min_free_bytes=min_free_bytes, stop=stop,
                       duration_seconds=seconds, job=job)
        if indexer_factory is None:
            record_camera(config, queue, camera, modality, **options)
            return

        from .worker import consume

        # Only the process holding the shared worker lease allocates detector/GPU memory.
        # Other cameras can record concurrently and take over after that worker exits.
        indexer = indexer_factory() if claim_worker(leases, queue) else None
        if job.stopping():
            return
        done = Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            def record():
                try:
                    record_camera(config, queue, camera, modality, **options)
                finally:
                    try:
                        job.set_state("draining")
                    finally:
                        done.set()

            recording = pool.submit(record)
            try:
                while indexer is None:
                    if done.is_set() and not queue.camera_backlog(camera):
                        break
                    if claim_worker(leases, queue):
                        indexer = indexer_factory()
                    else:
                        stop.wait(0.5)
                failures = consume(queue, workspace, indexer, producer_done=done, worker_owned=True) if indexer else 0
            finally:
                stop.set()
            recording.result()
            if failures:
                raise RecordingError("有录像段未能建库，请查看队列中的失败原因。")

"""Shared recording lifecycle for local CLI and device-page capture."""
from .recorder import record_camera
from .sessions import RecordingSessions
from .worker_process import WorkerSupervisor


def collect(queue, workspace, config, camera, modality, *, seconds, mode, segment_seconds=10,
            min_free_bytes=2 * 1024**3, auto_index=False, worker_options=None, origin="cli", job_id=None):
    supervisor = None
    try:
        with RecordingSessions(queue).open(camera, seconds, origin, job_id, mode) as job:
            if auto_index:
                supervisor = WorkerSupervisor(queue, workspace, camera, worker_options)
                supervisor.start()
            record_camera(config, queue, camera, modality, segment_seconds=segment_seconds,
                          min_free_bytes=min_free_bytes, duration_seconds=seconds, job=job)
    finally:
        # A new recording can start as soon as the muxer seals the final segment.
        # Indexing drains independently, including after recording/input errors.
        if supervisor is not None:
            supervisor.finish()

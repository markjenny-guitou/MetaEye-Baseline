"""Publish closed recordings first and compute ReID features independently."""
from contextlib import contextmanager, nullcontext
import sqlite3
import sys
from threading import Event
from time import monotonic, time
from zipfile import ZipFile

from metaeye.trajectory_schema import Bundle
from webapp.model_registry import models
from webapp.reid_runtime import registry_revision
from webapp.trajectory_store import ensure_local_camera, import_index, trajectory_db
from .evidence import archive_frames
from .reindex import reindex_bundle
from .sessions import RecordingSessions
from .settings import record_worker_settings, select_model


@contextmanager
def report_detector(queue, segment, detector):
    def report():
        device = str(detector.device)
        reason = detector.fallback_reason
        message = f"{segment.camera} {segment.id} 行人检测设备 {device.upper()}"
        print(f"{message}。{reason}" if reason else message, file=sys.stderr, flush=True)
        try:
            RecordingSessions(queue).record_detector(segment, device, reason)
        except (sqlite3.Error, OSError):
            print(f"{segment.camera} {segment.id} 检测设备状态暂未保存。", file=sys.stderr, flush=True)

    previous = detector.on_device_change
    detector.on_device_change = report
    try:
        report()
        yield
    finally:
        detector.on_device_change = previous


def process_segment(queue, workspace, indexer, segment):
    ensure_local_camera(workspace, segment.camera, segment.modality)
    staging = queue.root / "index-staging"
    staging.mkdir(exist_ok=True)
    package = staging / f"{segment.id}-observations.zip"
    # Retain the package across both commits. The same recording, track and frame IDs can be retried.
    with trajectory_db(workspace) as db:
        result = db.execute("""SELECT b.id,b.tracks FROM managed_recordings m
            JOIN bundles b ON b.id=m.bundle WHERE m.recording=?""", (segment.id,)).fetchone()
    if result is None:
        frames = None
        if not package.is_file():
            with report_detector(queue, segment, indexer.detector):
                indexer.build(segment.path, package, camera=segment.camera, modality=segment.modality,
                              start=segment.start, recording_id=segment.id)
                frames = getattr(indexer, "decoded", {}).get("frames")
        with ZipFile(package) as archive:
            manifest = Bundle.model_validate_json(archive.read("manifest.json"))
        if manifest.recording_id != segment.id or manifest.version != 3:
            raise ValueError("暂存检测结果与本机录像不一致。")
        queue.set_length(segment, manifest.duration, frames)
        refs = (ref for track in manifest.tracks for ref in (track.sample_frames or [track.frame]))
        files = archive_frames(workspace, segment.id, refs, segment.path)
        with package.open("rb") as source:
            result = import_index(workspace, source, set(), recording_id=segment.id, evidence_frames=files)
    queue.complete(segment.id, result["id"])
    try:
        package.unlink(missing_ok=True)
    except OSError:
        print(f"检测结果已入库，临时包清理失败：{package.name}", file=sys.stderr)
    return result["tracks"]


class FeatureBackfill:
    """At most one pending segment per turn, so new detections keep reaching the gallery."""
    def __init__(self, queue, workspace, indexer):
        self.queue = queue
        self.workspace = workspace
        self.loader = indexer.encoder_loader
        self.encoder = indexer.encoder
        self.settings = None
        self.model_revision = None
        self.retry_at = 0

    def report_settings(self):
        if self.settings is not None:
            model = self.encoder.info.get("model_id") if self.encoder is not None else None
            try:
                record_worker_settings(self.workspace, self.settings, model)
            except OSError as error:
                print(f"建库设置状态暂未保存：{error}", file=sys.stderr, flush=True)

    def refresh_settings(self, indexer):
        if indexer.settings_reader is None:
            return
        settings = indexer.settings_reader()
        if self.settings == settings:
            return
        if self.settings is not None and self.settings.model != settings.model:
            self.encoder = None
            self.retry_at = 0
        indexer.fps = settings.fps
        indexer.confidence = settings.confidence
        indexer.detector.min_width_ratio = settings.min_width_ratio
        indexer.detector.min_height_ratio = settings.min_height_ratio
        self.settings = settings
        self.report_settings()

    def prepare_encoder(self):
        settings = self.settings
        if settings is not None:
            # A newly installed model can make auto selection ambiguous, and a
            # registered file can be replaced under the same ID between segments.
            entry = select_model(models(), settings.model)
            revision = registry_revision(entry)
            if self.encoder is not None and self.model_revision == revision:
                return
            self.encoder = None
            settings = settings.model_copy(update={"model": entry["id"]})
            self.model_revision = revision
        if self.encoder is None:
            self.encoder = self.loader(settings) if settings is not None else self.loader()
            self.report_settings()

    def step(self):
        if (self.loader is None and self.encoder is None) or monotonic() < self.retry_at:
            return False
        with trajectory_db(self.workspace) as db:
            row = db.execute("""SELECT bundle FROM reid_pending WHERE retry_after<=?
                ORDER BY retry_after,rowid LIMIT 1""", (time(),)).fetchone()
        if row is None:
            return False
        try:
            self.prepare_encoder()
        except Exception as error:
            self.encoder = None
            self.report_settings()
            self.retry_at = monotonic() + 60
            print(f"行人图已保存，等待提取特征。{error}", file=sys.stderr, flush=True)
            return False
        bundle = row["bundle"]
        try:
            reindex_bundle(self.workspace, bundle, self.encoder,
                           self.queue.segment_for_bundle(bundle), queue=self.queue)
        except Exception as error:
            with trajectory_db(self.workspace) as db:
                db.execute("UPDATE reid_pending SET retry_after=? WHERE bundle=?", (time() + 60, bundle))
            print(f"{bundle} 已保存，特征仍待补算：{error}", file=sys.stderr, flush=True)
        return True


def consume(queue, workspace, indexer, *, drain=False, producer_done=None, stop=None, worker_owned=False):
    """Drain outstanding detections. First-time features are optional and retried by long-running workers."""
    stop = stop if stop is not None else Event()
    failures = 0
    features = FeatureBackfill(queue, workspace, indexer)
    with (nullcontext() if worker_owned else queue.worker_lock()):
        while not stop.is_set():
            # CLI overrides and persisted defaults apply to every camera at a segment boundary.
            features.refresh_settings(indexer)
            last_pass = drain or (producer_done is not None and producer_done.is_set())
            segment = queue.claim()
            if segment is not None:
                try:
                    count = process_segment(queue, workspace, indexer, segment)
                except Exception as error:
                    detail = getattr(error, "detail", None) or str(error) or type(error).__name__
                    queue.fail(segment.id, str(detail)[:500])
                    print(f"{segment.id} 建库失败：{detail}", file=sys.stderr, flush=True)
                    failures += 1
                else:
                    print(f"{segment.camera} {segment.start.isoformat()} 已入库，{count} 个候选片段。", flush=True)
            featured = features.step()
            if segment is None and not featured:
                if last_pass:
                    break
                stop.wait(1)
    return failures

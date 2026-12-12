"""Record a single local RTSP video stream independently of the browser preview."""

from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from fractions import Fraction
import math
import shutil
from threading import Event
import time
from uuid import uuid4

import av

from .queue import capture_metadata
from .sessions import RecordingSessions


class RecordingError(RuntimeError):
    """A local recording problem that should stop collection."""


class StreamInterrupted(Exception):
    """The RTSP input may be reconnected; never include the credential-bearing URL."""


def _check_disk(queue, minimum):
    if shutil.disk_usage(queue.root).free < minimum:
        raise RecordingError("剩余磁盘空间低于配置下限，已停止采集。")


@contextmanager
def _input(url):
    try:
        source = av.open(url, format="rtsp", timeout=(9.0, 5.0), options={
            "rtsp_transport": "tcp", "allowed_media_types": "video", "protocol_whitelist": "rtsp,tcp,rtp",
        })
    except av.error.HTTPUnauthorizedError:
        raise RecordingError("摄像头拒绝认证，请核对账号和密码。") from None
    except (av.error.FFmpegError, OSError):
        raise StreamInterrupted() from None
    try:
        yield source
    finally:
        source.close()


def _packets(source, stream):
    try:
        yield from source.demux(stream)
    except av.error.HTTPUnauthorizedError:
        raise RecordingError("摄像头拒绝认证，请核对账号和密码。") from None
    except (av.error.FFmpegError, OSError):
        raise StreamInterrupted() from None


class _SegmentWriter:
    def __init__(self, queue, camera, modality, wall_start, session, stream, first_pts, job_id=None):
        self.queue = queue
        self.segment = queue.begin_recording(camera, modality, wall_start, session, job_id)
        self.duration = 0.0
        self.frame_interval = 1 / float(stream.average_rate or 25)
        self.temporary = self.segment.path.with_suffix(".mkv.part")
        self.first_pts = first_pts
        self.count = 0
        self.container = None
        try:
            self.container = av.open(str(self.temporary), mode="w", format="matroska")
            self.stream = self.container.add_stream_from_template(stream)
        except Exception:
            self.abort()
            raise RecordingError("无法建立本地 MKV 录像，请核对编码和磁盘。") from None

    def write(self, packet):
        # PTS and DTS share the input packet's rational time base. Subtract the
        # same origin from both before muxing to preserve B-frame ordering.
        origin = round(self.first_pts / packet.time_base)
        packet.pts -= origin
        if packet.dts is not None:
            packet.dts -= origin
        interval = float((packet.duration or 0) * packet.time_base)
        self.duration = max(self.duration, float(packet.pts * packet.time_base) +
                            (interval if interval > 0 else self.frame_interval))
        packet.stream = self.stream
        try:
            self.container.mux(packet)
        except (av.error.FFmpegError, OSError, ValueError):
            self.abort()
            raise RecordingError("写入录像失败，保留临时文件用于检查。") from None
        self.count += 1

    def abort(self):
        if self.container is not None:
            try:
                self.container.close()
            except (av.error.FFmpegError, OSError, ValueError):
                pass
            self.container = None
        self.queue.mark_incomplete(self.segment, "录像未能正常封装。")

    def finish(self):
        if self.container is None:
            return
        if self.count == 0:
            self.abort()
            return
        try:
            self.container.close()
            self.container = None
            self.queue.publish(self.segment, self.temporary, self.duration)
        except (av.error.FFmpegError, OSError, ValueError):
            self.abort()
            raise RecordingError("完成本地录像失败，已停止采集。") from None


def _record_session(url, queue, camera, modality, segment_seconds, min_free_bytes, stopped, job):
    session = uuid4().hex
    writer = None
    anchor_pts = None
    last_key_pts = None
    last_presentation = None
    next_disk_check = 0.0
    first_packet_deadline = time.monotonic() + max(30.0, 3 * segment_seconds)
    with _input(url) as source:
        if not source.streams.video:
            raise RecordingError("摄像头没有提供视频流。")
        stream = source.streams.video[0]
        try:
            for packet in _packets(source, stream):
                now = time.monotonic()
                if stopped():
                    return
                if now >= next_disk_check:
                    _check_disk(queue, min_free_bytes)
                    next_disk_check = now + 1.0
                if anchor_pts is None and now > first_packet_deadline:
                    raise StreamInterrupted()
                if not packet.size or packet.pts is None or packet.time_base is None:
                    continue
                pts = Fraction(packet.pts) * packet.time_base
                if anchor_pts is None:
                    if not packet.is_keyframe:
                        continue
                    anchor_pts = pts
                    anchor_time = datetime.now(timezone.utc)
                if last_presentation is not None and (last_presentation - pts > 3 or pts - last_presentation > 15):
                    # Reset the wall-clock anchor after a broken source timeline.
                    raise StreamInterrupted()
                last_presentation = pts
                split = packet.is_keyframe and (last_key_pts is None or pts - last_key_pts >= segment_seconds)
                if split:
                    if writer is not None:
                        writer.finish()
                    writer = _SegmentWriter(queue, camera, modality,
                                            anchor_time + timedelta(seconds=float(pts - anchor_pts)),
                                            session, stream, pts, job.id)
                    last_key_pts = pts
                writer.write(packet)
                job.received()
        finally:
            if writer is not None:
                writer.finish()
    if not stopped():
        raise StreamInterrupted()


def record_camera(config, queue, camera, modality, *, segment_seconds=10.0,
                  min_free_bytes=2 * 1024**3, stop=None, duration_seconds=None, job=None):
    """Block until stopped; finished segments are published atomically for the worker."""
    capture_metadata(camera, modality, datetime.now(timezone.utc))
    if not math.isfinite(segment_seconds) or segment_seconds <= 0:
        raise ValueError("录像段时长必须为正数。")
    if min_free_bytes < 0:
        raise ValueError("最低剩余磁盘空间不能为负数。")
    if duration_seconds is not None and (not math.isfinite(duration_seconds) or duration_seconds <= 0):
        raise ValueError("录制总时长必须为正数。")
    url = config.rtsp_url()
    event = stop if stop is not None else Event()
    end = time.monotonic() + duration_seconds if duration_seconds is not None else math.inf

    def stopped():
        return event.is_set() or time.monotonic() >= end or job.stopping()

    context = nullcontext(job) if job else RecordingSessions(queue).open(camera, duration_seconds, "cli")
    with context as job:
        job.begin_stream(duration_seconds)
        failures = 0
        while not stopped():
            _check_disk(queue, min_free_bytes)
            opened = time.monotonic()
            try:
                _record_session(url, queue, camera, modality, segment_seconds, min_free_bytes, stopped, job)
            except StreamInterrupted:
                if stopped():
                    break
                job.set_state("reconnecting")
                if time.monotonic() - opened > max(60, 3 * segment_seconds):
                    failures = 0
                failures += 1
                if failures >= 4:
                    raise RecordingError("摄像头连续连接中断，已保留完成的录像段。") from None
                event.wait(max(0, min(2 ** (failures - 1), end - time.monotonic())))
        if event.is_set():
            job.stop_seen = True

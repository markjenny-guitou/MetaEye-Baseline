"""Turn one completed recording into a portable index, independently of the web server."""

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import av
import torch
from torchvision.models.detection import SSDLite320_MobileNet_V3_Large_Weights, ssdlite320_mobilenet_v3_large

from metaeye.trajectory_schema import Bundle, FrameRef, MAX_ARCHIVE, MAX_EXPANDED_ARCHIVE, MAX_TRACKS
from webapp.reid_runtime import load_reid
from .track_features import crop_jpeg, track_feature


def file_digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def overlap(first, second):
    left, top = max(first[0], second[0]), max(first[1], second[1])
    right, bottom = min(first[2], second[2]), min(first[3], second[3])
    common = max(0, right - left) * max(0, bottom - top)
    area = (first[2] - first[0]) * (first[3] - first[1]) + (second[2] - second[0]) * (second[3] - second[1])
    return common / max(1, area - common)


@dataclass
class Sample:
    quality: float
    moment: float
    crop: bytes
    frame: FrameRef


@dataclass
class Tracklet:
    start: float
    end: float
    box: tuple
    count: int = 0
    samples: list[Sample] = field(default_factory=list)

    def observe(self, moment, image, box, confidence, index, pts, time_base):
        self.end = moment
        self.box = box
        self.count += 1
        quality = confidence * (box[3] - box[1])
        if len(self.samples) >= 3 and quality <= self.samples[-1].quality:
            return
        content = crop_jpeg(image, box)
        frame = FrameRef(
            index=index, bbox=box, width=image.width, height=image.height, pts=pts,
            time_base_num=time_base.numerator if time_base is not None else None,
            time_base_den=time_base.denominator if time_base is not None else None,
        )
        self.samples.append(Sample(quality, moment, content, frame))
        self.samples.sort(key=lambda sample: sample.quality, reverse=True)
        del self.samples[3:]


class ShortTrackTracker:
    """Associate detections in one segment by overlap; retain at most three crops per track."""

    def __init__(self, max_gap_seconds):
        self.max_gap_seconds = max_gap_seconds
        self.active = []

    def step(self, moment, image, detections, index, pts, time_base):
        expired = [track for track in self.active if moment - track.end > self.max_gap_seconds]
        self.active = [track for track in self.active if moment - track.end <= self.max_gap_seconds]
        pairs = [(overlap(track.box, box), i, j) for i, track in enumerate(self.active)
                 for j, (box, _) in enumerate(detections)]
        linked_tracks, linked_boxes = set(), set()
        for quality, i, j in sorted(pairs, reverse=True):
            if quality < 0.23:
                break
            if i in linked_tracks or j in linked_boxes:
                continue
            self.active[i].observe(moment, image, *detections[j], index, pts, time_base)
            linked_tracks.add(i)
            linked_boxes.add(j)
        for j, (box, confidence) in enumerate(detections):
            if j not in linked_boxes:
                track = Tracklet(moment, moment, box)
                track.observe(moment, image, box, confidence, index, pts, time_base)
                self.active.append(track)
        return expired


class PedestrianDetector:
    def __init__(self, device, confidence):
        weights = SSDLite320_MobileNet_V3_Large_Weights.DEFAULT
        self.model = ssdlite320_mobilenet_v3_large(weights=weights).to(device).eval()
        self.prepare = weights.transforms()
        self.person = weights.meta["categories"].index("person")
        self.device = device
        self.confidence = confidence

    @torch.inference_mode()
    def __call__(self, image):
        output = self.model([self.prepare(image).to(self.device)])[0]
        keep = (output["labels"] == self.person) & (output["scores"] >= self.confidence)
        boxes = output["boxes"][keep].cpu().tolist()
        scores = output["scores"][keep].cpu().tolist()
        for (x1, y1, x2, y2), score in zip(boxes, scores):
            box = (max(0, int(x1)), max(0, int(y1)), min(image.width, int(x2)), min(image.height, int(y2)))
            if box[2] - box[0] >= 16 and box[3] - box[1] >= 28:
                yield box, score


def extract(video, detector, fps, finish):
    """Decode in display order. Send completed tracks downstream before decoding more."""
    sample_interval = 1 / fps
    first_time, last_time, next_sample = None, 0.0, 0.0
    with av.open(str(video)) as container:
        if not container.streams.video:
            raise ValueError("The file contains no video stream.")
        stream = container.streams.video[0]
        video_fps = float(stream.average_rate or 25)
        # Sampling waits for the next decoded frame at or after the target time.
        tracker = ShortTrackTracker(max(1.0, sample_interval + 1 / video_fps))
        for index, frame in enumerate(container.decode(video=0)):
            pts, time_base = frame.pts, frame.time_base
            if pts is None or time_base is None:
                pts, time_base = None, None
                moment = 0.0 if index == 0 else last_time + 1 / video_fps
            else:
                timestamp = float(pts * time_base)
                if first_time is None:
                    first_time = timestamp - (last_time + 1 / video_fps if index else 0.0)
                moment = max(last_time, timestamp - first_time)
            last_time = moment
            if moment > 86400:
                raise ValueError("Split recordings longer than 24 hours before indexing.")
            if moment + 1e-5 < next_sample:
                continue
            next_sample = moment + sample_interval
            image = frame.to_image().convert("RGB")
            finish(tracker.step(moment, image, list(detector(image)), index, pts, time_base))
        if next_sample == 0:
            raise ValueError("The video is empty.")
        finish(tracker.active)
        return last_time + 1 / video_fps


class VideoIndexer:
    """Extract observations for local recordings or export a portable feature index."""

    def __init__(self, encoder_path: Path | None = None, *, encoder=None, encoder_loader=None, reid_device="auto",
                 device="cpu", fps=5, confidence=0.50):
        if not 0.25 <= fps <= 20 or not 0 < confidence <= 1:
            raise ValueError("FPS must be 0.25–20 and confidence must be in (0,1].")
        if encoder is None and encoder_path is not None:
            path = Path(encoder_path)
            if path.suffix.lower() == ".pt":
                entry = {"run_path": path.parent, "checkpoint_filename": path.name, "onnx_filename": None}
            elif path.suffix.lower() == ".onnx":
                entry = {"run_path": path.parent, "onnx_filename": path.name}
            else:
                raise ValueError("模型文件应为 ONNX 导出或可信的 PyTorch checkpoint。")
            encoder = load_reid(entry, reid_device, path.parent)
        self.encoder = encoder
        self.encoder_loader = encoder_loader
        self.model_sha = encoder.metadata["model_sha256"] if encoder is not None else None
        self.detector = PedestrianDetector(device, confidence)
        self.fps = fps
        self.confidence = confidence

    def build(self, video: Path, output: Path, *, camera: str, modality: str, start: datetime,
              recording_id: str | None = None) -> str:
        """Local detections are independent of weights. Offline exports retain their feature contract."""
        if start.utcoffset() is None:
            raise ValueError("Recording start must include its time zone.")
        video, output = Path(video), Path(output)
        if output.exists():
            raise FileExistsError(f"Output already exists: {output}")
        output.parent.mkdir(parents=True, exist_ok=True)
        version = 3 if recording_id is not None else 1
        if version == 1 and self.encoder is None:
            raise ValueError("离线特征索引需要已登记的模型或本地权重。")
        model_sha = self.model_sha if version == 1 else None
        key = [file_digest(video), camera, modality, start.isoformat(), self.fps,
               self.confidence, model_sha, version]
        if recording_id is not None:
            key.append(recording_id)
        bundle_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        manifest = {"version": version, "id": bundle_id, "source_name": video.name,
                    "camera": camera, "modality": modality, "model_sha256": model_sha,
                    "start": start.isoformat(), "tracks": []}
        if recording_id is not None:
            manifest["recording_id"] = recording_id
        else:
            manifest["inference"] = {key: self.encoder.info[key] for key in ("backend", "device", "device_name")}

        with TemporaryDirectory(dir=output.parent) as directory:
            temporary = Path(directory)
            ready = []
            image_bytes = 0

            def finish(tracks):
                nonlocal image_bytes
                for track in tracks:
                    if recording_id is None and (track.count < 2 or track.end <= track.start):
                        continue
                    representative = track.samples[0]
                    image_bytes += len(representative.crop)
                    if len(ready) >= MAX_TRACKS or image_bytes > MAX_EXPANDED_ARCHIVE:
                        raise ValueError("Index is too large; split the recording into shorter segments.")
                    image_path = temporary / f"{len(ready)}.jpg"
                    image_path.write_bytes(representative.crop)
                    row = {"start": track.start, "end": track.end, "snapshot": representative.moment}
                    if recording_id is not None:
                        row["frame"] = representative.frame.model_dump()
                        row["sample_frames"] = [s.frame.model_dump() for s in track.samples]
                    else:
                        row["embedding"] = track_feature(self.encoder, (s.crop for s in track.samples), temporary).tolist()
                    ready.append((row, image_path))

            manifest["duration"] = extract(video, self.detector, self.fps, finish)
            ready.sort(key=lambda item: item[0]["start"])
            package = temporary / "index.zip"
            with ZipFile(package, "w", compression=ZIP_DEFLATED) as archive:
                for number, (row, image_path) in enumerate(ready):
                    row["image"] = f"tracks/{number}.jpg"
                    archive.write(image_path, row["image"])
                    manifest["tracks"].append(row)
                Bundle.model_validate(manifest)
                metadata = json.dumps(manifest, ensure_ascii=False, allow_nan=False).encode("utf-8")
                if len(metadata) + image_bytes > MAX_EXPANDED_ARCHIVE:
                    raise ValueError("Index content exceeds the import limit; shorten the recording.")
                archive.writestr("manifest.json", metadata)
            if package.stat().st_size > MAX_ARCHIVE:
                raise ValueError("Index exceeds the import limit; shorten the recording.")
            # Windows rename refuses to replace an existing output. POSIX link is also create-only.
            if os.name == "nt":
                package.rename(output)
            else:
                os.link(package, output)
        return bundle_id

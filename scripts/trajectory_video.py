"""Build a trajectory index for one completed camera recording on the capture computer."""

import argparse
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import av
import numpy as np
import torch
from torchvision.models.detection import SSDLite320_MobileNet_V3_Large_Weights, ssdlite320_mobilenet_v3_large

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from webapp.cpu_encoder import CpuEncoder
from webapp.trajectory import Bundle, MAX_ARCHIVE


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def overlap(first, second):
    left, top = max(first[0], second[0]), max(first[1], second[1])
    right, bottom = min(first[2], second[2]), min(first[3], second[3])
    common = max(0, right - left) * max(0, bottom - top)
    area = (first[2] - first[0]) * (first[3] - first[1]) + (second[2] - second[0]) * (second[3] - second[1])
    return common / max(1, area - common)


@dataclass
class Tracklet:
    start: float
    end: float
    box: tuple
    count: int = 0
    samples: list = field(default_factory=list)

    def observe(self, moment, image, box, confidence):
        self.end = moment
        self.box = box
        self.count += 1
        quality = confidence * (box[3] - box[1])
        if len(self.samples) < 3 or quality > self.samples[-1][0]:
            crop = image.crop(box)
            crop.thumbnail((432, 768))
            content = BytesIO()
            crop.save(content, "JPEG", quality=92)
            self.samples.append((quality, moment, content.getvalue()))
            self.samples.sort(key=lambda item: item[0], reverse=True)
            del self.samples[3:]


class ShortTrackTracker:
    """Associate detections only within the same camera using box overlap."""

    def __init__(self):
        self.active = []

    def step(self, moment, image, detections):
        expired = [track for track in self.active if moment - track.end > 1.0]
        self.active = [track for track in self.active if moment - track.end <= 1.0]
        pairs = [(overlap(track.box, box), i, j) for i, track in enumerate(self.active)
                 for j, (box, _) in enumerate(detections)]
        linked_tracks, linked_boxes = set(), set()
        for quality, i, j in sorted(pairs, reverse=True):
            if quality < 0.23:
                break
            if i in linked_tracks or j in linked_boxes:
                continue
            self.active[i].observe(moment, image, *detections[j])
            linked_tracks.add(i)
            linked_boxes.add(j)
        for index, (box, confidence) in enumerate(detections):
            if index not in linked_boxes:
                track = Tracklet(moment, moment, box)
                track.observe(moment, image, box, confidence)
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


def extract(video, detector, fps):
    tracker = ShortTrackTracker()
    finished = []
    first_time, last_time, next_sample = None, 0.0, 0.0
    with av.open(str(video)) as capture:
        if not capture.streams.video:
            raise ValueError("The file contains no video stream.")
        stream = capture.streams.video[0]
        video_fps = float(stream.average_rate or 25)
        for index, frame in enumerate(capture.decode(video=0)):
            timestamp = frame.time if frame.time is not None else index / video_fps
            if first_time is None:
                first_time = timestamp
            last_time = max(last_time, timestamp - first_time)
            if last_time + 1e-5 < next_sample:
                continue
            next_sample = last_time + 1 / fps
            image = frame.to_image().convert("RGB")
            finished.extend(tracker.step(last_time, image, list(detector(image))))
        if first_time is None:
            raise ValueError("The video is empty.")
        duration = last_time + 1 / video_fps
    tracks = [track for track in finished + tracker.active if track.count >= 2 and track.end > track.start]
    return duration, sorted(tracks, key=lambda track: track.start)


def export(args, duration, tracks):
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        raise FileExistsError(f"Output already exists: {args.output}")
    with TemporaryDirectory(dir=args.output.parent) as directory:
        temporary = Path(directory)
        encoder = CpuEncoder(args.encoder, temporary)
        model_sha = encoder.metadata["model_sha256"]
        key = json.dumps([digest(args.video), args.camera, args.modality, args.start.isoformat(),
                          args.fps, args.confidence, model_sha, 1])
        manifest = {"version": 1, "id": hashlib.sha256(key.encode()).hexdigest(), "source_name": args.video.name,
                    "camera": args.camera, "modality": args.modality, "model_sha256": model_sha,
                    "start": args.start.isoformat(), "duration": duration, "tracks": []}
        package = temporary / "index.zip"
        with ZipFile(package, "w", compression=ZIP_DEFLATED) as archive:
            for number, track in enumerate(tracks):
                features = []
                for _, _, content in track.samples:
                    crop = temporary / "crop.jpg"
                    crop.write_bytes(content)
                    features.append(encoder.feature({"path": crop, "source": "local"}))
                average = np.mean(features, axis=0)
                average /= np.linalg.norm(average)
                name = f"tracks/{number}.jpg"
                archive.writestr(name, track.samples[0][2])
                manifest["tracks"].append({"start": track.start, "end": track.end, "image": name,
                                           "snapshot": track.samples[0][1],
                                           "embedding": average.tolist()})
            Bundle.model_validate(manifest)
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, allow_nan=False))
        if package.stat().st_size > MAX_ARCHIVE:
            raise ValueError("Index exceeds the website limit. Split the source recording into shorter segments.")
        package.replace(args.output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--camera", required=True, help="Camera identifier configured on the map")
    parser.add_argument("--modality", required=True, choices=["visible", "thermal"])
    parser.add_argument("--start", required=True, type=datetime.fromisoformat,
                        help="Recording start with timezone, e.g. 2026-12-05T15:00:00+08:00")
    parser.add_argument("--encoder", type=Path, default=Path("runs/trajectory_encoder/inference.onnx"))
    parser.add_argument("--fps", type=float, default=5, help="Number of frames to process per second")
    parser.add_argument("--confidence", type=float, default=0.50)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cuda" if torch.cuda.is_available() else "cpu")
    args = parser.parse_args()
    if args.start.utcoffset() is None or not 0.25 <= args.fps <= 20 or not 0 < args.confidence <= 1:
        parser.error("Start must include a timezone. FPS must be 0.25–20 and confidence must be in (0,1].")
    if not args.video.is_file() or not args.encoder.is_file() or not args.encoder.with_suffix(".json").is_file():
        parser.error("Provide a local recording and both matching encoder files (.onnx and .json).")
    if args.output.exists():
        parser.error("Choose a new output path.")
    torch.set_num_threads(4)
    seconds, tracks = extract(args.video, PedestrianDetector(args.device, args.confidence), args.fps)
    print(f"Processed {seconds:.2f} seconds and found {len(tracks)} tracklets. Exporting features.", flush=True)
    export(args, seconds, tracks)
    print(args.output.resolve())


if __name__ == "__main__":
    main()

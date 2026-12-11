"""Build the existing v1 portable trajectory index for one completed recording."""

import argparse
from datetime import datetime
from pathlib import Path
import sys

import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from capture.indexer import VideoIndexer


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
    indexer = VideoIndexer(args.encoder, device=args.device, fps=args.fps, confidence=args.confidence)
    bundle_id = indexer.build(args.video, args.output, camera=args.camera, modality=args.modality, start=args.start)
    print(f"Index {bundle_id}: {args.output.resolve()}", flush=True)


if __name__ == "__main__":
    main()

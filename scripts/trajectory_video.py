"""Build the existing v1 portable trajectory index for one completed recording."""

import argparse
from datetime import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--camera", required=True, help="Camera identifier configured on the map")
    parser.add_argument("--modality", required=True, choices=["visible", "thermal"])
    parser.add_argument("--start", required=True, type=datetime.fromisoformat,
                        help="Recording start with timezone, e.g. 2026-12-05T15:00:00+08:00")
    model = parser.add_mutually_exclusive_group()
    model.add_argument("--encoder", type=Path, help="Trusted exported ONNX or checkpoint path")
    model.add_argument("--model", help="Model ID from the same registry as the workbench")
    parser.add_argument("--reid-device", choices=["auto", "cpu", "gpu"], default="auto",
                        help="Inference device for the person ReID model")
    parser.add_argument("--fps", type=float, default=5, help="Number of frames to process per second")
    parser.add_argument("--confidence", type=float, default=0.50)
    parser.add_argument("--device", choices=["cpu", "cuda"], help="Pedestrian detection device (CUDA runs fall back to CPU on allocation failure)")
    args = parser.parse_args()
    if args.start.utcoffset() is None or not 0.25 <= args.fps <= 20 or not 0 < args.confidence <= 1:
        parser.error("Start must include a timezone. FPS must be 0.25–20 and confidence must be in (0,1].")
    if not args.video.is_file():
        parser.error("Provide a local recording.")
    if args.output.exists():
        parser.error("Choose a new output path.")
    import torch
    from capture.indexer import VideoIndexer
    from webapp.model_registry import models
    from webapp.paths import ROOT
    from webapp.reid_runtime import load_reid

    torch.set_num_threads(4)
    encoder = None
    if args.model:
        entry = next((entry for entry in models() if entry["id"] == args.model and entry["trajectory_ready"]), None)
        if entry is None:
            parser.error("The selected model ID has no ready artifact.")
        encoder = load_reid(entry, args.reid_device, args.output.parent)
    detector_device = args.device or ("cuda" if torch.cuda.is_available() else "cpu")
    path = args.encoder or ROOT / "runs/trajectory_encoder/inference.onnx"
    indexer = VideoIndexer(path, encoder=encoder, reid_device=args.reid_device, device=detector_device,
                           fps=args.fps, confidence=args.confidence)
    print(f"ReID: {indexer.encoder.info['backend']} / {indexer.encoder.info['device_name']}, "
          f"SHA-256 {indexer.model_sha}. Detector: {indexer.detector.device}.", flush=True)
    bundle_id = indexer.build(args.video, args.output, camera=args.camera, modality=args.modality, start=args.start)
    print(f"Index {bundle_id}: {args.output.resolve()} (detector: {indexer.detector.device})", flush=True)


if __name__ == "__main__":
    main()

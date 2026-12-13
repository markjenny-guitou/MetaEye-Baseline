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
    parser.add_argument("--reid-device", choices=["auto", "cpu", "gpu"], help="Override the workspace ReID device")
    parser.add_argument("--fps", type=float, help="Number of frames to process per second")
    parser.add_argument("--confidence", type=float, help="Minimum person detection confidence")
    parser.add_argument("--min-width-ratio", type=float, help="Minimum box width as a fraction of the frame width")
    parser.add_argument("--min-height-ratio", type=float, help="Minimum box height as a fraction of the frame height")
    parser.add_argument("--device", choices=["cpu", "cuda"], help="Pedestrian detection device (default: auto)")
    args = parser.parse_args()
    if args.start.utcoffset() is None:
        parser.error("Start must include a timezone.")
    if not args.video.is_file():
        parser.error("Provide a local recording.")
    if args.output.exists():
        parser.error("Choose a new output path.")
    import torch
    from capture.indexer import VideoIndexer
    from capture.settings import read_settings, select_model, with_overrides
    from webapp.model_registry import models
    from webapp.paths import STATE
    from webapp.reid_preferences import read_preference
    from webapp.reid_runtime import load_reid

    torch.set_num_threads(4)
    preference = args.reid_device or read_preference(STATE)
    encoder = None
    try:
        settings = with_overrides(read_settings(STATE), args)
        if args.encoder is None:
            entry = select_model(models(), settings.model)
            encoder = load_reid(entry, preference, args.output.parent)
        indexer = VideoIndexer(args.encoder, encoder=encoder, reid_device=preference, device=args.device or "auto",
                               fps=settings.fps, confidence=settings.confidence,
                               min_width_ratio=settings.min_width_ratio, min_height_ratio=settings.min_height_ratio)
    except ValueError as error:
        parser.error(str(error))
    print(f"ReID: {indexer.encoder.info['backend']} / {indexer.encoder.info['device_name']}, "
          f"SHA-256 {indexer.model_sha}. Detector: {indexer.detector.device}.", flush=True)
    bundle_id = indexer.build(args.video, args.output, camera=args.camera, modality=args.modality, start=args.start)
    print(f"Index {bundle_id}: {args.output.resolve()} (detector: {indexer.detector.device})", flush=True)


if __name__ == "__main__":
    main()

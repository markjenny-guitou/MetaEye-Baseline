"""Local worker launched by the device page. Read credentials once from a pipe."""
from argparse import Namespace
import json
import os
import sys


def main():
    if os.getenv("METAEYE_TEAM_MODE") == "1" or os.getenv("METAEYE_PUBLIC_HOST", "").strip():
        return 1
    from webapp.network_camera import CameraInput
    from webapp.paths import STATE
    from .__main__ import load_indexer
    from .collection import collect
    from .queue import QueueBusy, SegmentQueue
    from .retention import retention_service

    with sys.stdin.buffer as pipe:
        spec = json.loads(pipe.readline(16384))
    config = CameraInput.model_validate(spec.pop("connection"))
    args = Namespace(model=None, reid_device=None, device=None, fps=5.0, confidence=0.50)
    try:
        with retention_service(STATE):
            collect(SegmentQueue(STATE / "capture"), STATE, config, spec["camera"], spec["modality"],
                    seconds=600 if spec["mode"] == "trial" else None, mode=spec["mode"],
                    origin="web", job_id=spec["id"], indexer_factory=lambda: load_indexer(args))
    except QueueBusy:
        return 4
    except Exception:
        # The control store exposes a sanitized reason. Native libraries may include the RTSP URL.
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

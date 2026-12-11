"""Compatibility entry point for a specific CPU ONNX export."""
from pathlib import Path

from .reid_runtime import load_reid


class CpuEncoder:
    def __init__(self, model_path, cache_dir):
        path = Path(model_path)
        entry = {"run_path": path.parent, "onnx_filename": path.name, "checkpoint_filename": None}
        self._encoder = load_reid(entry, "cpu", cache_dir)
        self.metadata = self._encoder.metadata

    def feature(self, item, private_cache=None):
        return self._encoder.feature(item, private_cache)

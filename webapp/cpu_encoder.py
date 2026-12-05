"""CPU deployment of the exported MetaEye encoder."""

import hashlib
import json

import numpy as np
import onnxruntime as ort
from PIL import Image


class CpuEncoder:
    def __init__(self, model_path, cache_dir):
        self.metadata = json.loads(model_path.with_suffix(".json").read_text(encoding="utf-8"))
        self.cache_dir = cache_dir
        self.size = (self.metadata["width"], self.metadata["height"])
        self.mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)[:, None, None]
        self.std = np.array([0.229, 0.224, 0.225], dtype=np.float32)[:, None, None]
        with model_path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != self.metadata["model_sha256"]:
                raise ValueError("The CPU model does not match its export metadata.")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        options.enable_mem_pattern = False
        self.session = ort.InferenceSession(str(model_path), sess_options=options,
                                            providers=["CPUExecutionProvider"])

    def feature(self, item, private_cache=None):
        with item["path"].open("rb") as handle:
            image_hash = hashlib.file_digest(handle, "sha256").hexdigest()
        directory = self.cache_dir if private_cache is None or item["source"] == "regdb" else private_cache
        cache = directory / f'{self.metadata["model_sha256"]}-{image_hash}.npy'
        if cache.is_file():
            return np.load(cache, allow_pickle=False)

        with Image.open(item["path"]) as source:
            image = source.convert("RGB").resize(self.size, Image.Resampling.BICUBIC)
            pixels = np.asarray(image, dtype=np.float32).transpose(2, 0, 1) / 255.0
        batch = np.ascontiguousarray(((pixels - self.mean) / self.std)[None])
        flipped = np.ascontiguousarray(batch[..., ::-1])
        vector = self.session.run(["embedding"], {"image": batch})[0][0]
        vector += self.session.run(["embedding"], {"image": flipped})[0][0]
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("The CPU encoder produced an invalid embedding.")
        vector /= norm
        temporary = cache.with_suffix(".partial")
        with temporary.open("wb") as handle:
            np.save(handle, vector, allow_pickle=False)
        temporary.replace(cache)
        return vector

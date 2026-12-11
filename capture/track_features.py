"""Crop and pool the same original observations at initial extraction and reindex time."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np


def crop_jpeg(image, box):
    crop = image.crop(box)
    crop.thumbnail((432, 768))
    content = BytesIO()
    crop.save(content, "JPEG", quality=92)
    return content.getvalue()


def track_feature(encoder, crops, directory):
    with TemporaryDirectory(dir=directory) as name:
        cache = Path(name)
        path = cache / "crop.jpg"
        vectors = []
        for crop in crops:
            path.write_bytes(crop)
            vectors.append(encoder.feature({"path": path, "source": "local"}, private_cache=cache))
    average = np.mean(vectors, axis=0)
    norm = np.linalg.norm(average)
    if not np.isfinite(norm) or norm <= 0:
        raise ValueError("Invalid track embedding.")
    return average / norm

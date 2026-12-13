"""Add missing ReID versions while preserving one gallery entry per detection."""
from contextlib import nullcontext
from pathlib import Path

import numpy as np
from PIL import Image

from metaeye.trajectory_schema import DIMENSIONS
from webapp.trajectory_store import trajectory_db
from .evidence import archive_bundle_frames, evidence_path, track_refs
from .queue import SegmentQueue
from .track_features import crop_jpeg, track_feature


def archived_samples(workspace, rows):
    samples = {}
    for row in rows:
        if not row["recording"] or not row["ref"]:
            return {}
        frames = [(evidence_path(workspace, row["recording"], ref.index), ref) for ref in track_refs(row)]
        if not all(path.is_file() for path, _ in frames):
            return {}
        samples[row["id"]] = frames
    return samples


def read_crops(frames):
    for path, ref in frames:
        with Image.open(path) as image:
            if image.size != (ref.width, ref.height):
                raise ValueError("已保存原帧的尺寸与裁剪位置不符。")
            yield crop_jpeg(image.convert("RGB"), ref.bbox)


def reindex_bundle(workspace, bundle, encoder, segment=None, *, queue=None):
    queue = queue or SegmentQueue(Path(workspace) / "capture")
    with queue.media_lock(bundle):
        return _add_features(workspace, bundle, encoder, segment)


def _add_features(workspace, bundle, encoder, segment):
    model = encoder.metadata["model_sha256"]
    with trajectory_db(workspace) as db:
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM bundle_versions WHERE id=? AND model=?", (bundle, model)).fetchone():
            return False
        tracks = db.execute("""SELECT t.id,t.image,f.recording,f.ref,s.refs FROM tracks t
            LEFT JOIN local_frames f ON f.track=t.id LEFT JOIN sample_frames s ON s.track=t.id
            WHERE t.bundle=? ORDER BY t.id""", (bundle,)).fetchall()
    samples = archived_samples(workspace, tracks)
    if tracks and not samples and segment and segment.path.is_file() and all(r["recording"] == segment.id for r in tracks):
        archive_bundle_frames(workspace, bundle, segment.path)
        samples = archived_samples(workspace, tracks)
    features = []
    for row in tracks:
        crops = read_crops(samples[row["id"]]) if samples else (row["image"],)
        vector = np.asarray(track_feature(encoder, crops, workspace), dtype="<f4")
        if vector.shape != (DIMENSIONS,):
            raise ValueError("ReID 模型的特征维度与轨迹索引不一致。")
        features.append((row["id"], model, vector.tobytes()))
    with trajectory_db(workspace) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM bundle_versions WHERE id=? AND model=?", (bundle, model)).fetchone():
            return False
        count = db.execute("SELECT tracks FROM bundles WHERE id=?", (bundle,)).fetchone()
        if count is None or count["tracks"] != len(features):
            raise RuntimeError("源索引已变动，请重新运行重算命令。")
        db.executemany("INSERT INTO reid_features(track,model,embedding) VALUES(?,?,?)", features)
        source = "saved_frame_crops" if samples else "representative_jpeg"
        db.execute("INSERT INTO reid_bundles(bundle,model,feature_source) VALUES(?,?,?)",
                   (bundle, model, source if tracks else "empty"))
        db.execute("INSERT INTO reid_runs VALUES(?,?,?,?,?)",
                   (bundle, model, encoder.info["backend"], encoder.info["device"], encoder.info["device_name"]))
        db.execute("DELETE FROM reid_pending WHERE bundle=?", (bundle,))
    return True


def reindex_missing(queue, workspace, encoder, *, worker_owned=False):
    model = encoder.metadata["model_sha256"]
    with (nullcontext() if worker_owned else queue.worker_lock()):
        with trajectory_db(workspace) as db:
            missing = db.execute("""SELECT id FROM bundles b WHERE tracks>0 AND model IS NOT ? AND NOT EXISTS
                (SELECT 1 FROM reid_bundles v WHERE v.bundle=b.id AND v.model=?) ORDER BY start,id""",
                                 (model, model)).fetchall()
        completed = 0
        for row in missing:
            bundle = row["id"]
            if reindex_bundle(workspace, bundle, encoder, queue.segment_for_bundle(bundle), queue=queue):
                completed += 1
                print(f"已补算录像索引 {bundle}。", flush=True)
    return completed

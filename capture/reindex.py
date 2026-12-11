"""Add another encoder's features without duplicating images, frame links or recording segments."""
from collections import defaultdict
import json

import numpy as np

from metaeye.trajectory_schema import DIMENSIONS, FrameRef
from webapp.trajectory_store import trajectory_db
from .playback import check_frame
from .track_features import crop_jpeg, track_feature


def original_crops(path, rows):
    """Decode a recording once, reconstructing each member of the retained observation sets."""
    import av

    wanted = defaultdict(list)
    crops = {}
    for row in rows:
        refs = json.loads(row["refs"]) if row["refs"] else [json.loads(row["ref"])]
        crops[row["id"]] = [None] * len(refs)
        for position, raw in enumerate(refs):
            ref = FrameRef.model_validate(raw)
            wanted[ref.index].append((row["id"], position, ref))
    with av.open(str(path)) as container:
        for index, frame in enumerate(container.decode(video=0)):
            targets = wanted.pop(index, ())
            if not targets:
                continue
            image = frame.to_image().convert("RGB")
            for track_id, position, ref in targets:
                check_frame(frame, ref)
                crops[track_id][position] = crop_jpeg(image, ref.bbox)
            if not wanted:
                break
    if wanted:
        raise ValueError("原录像缺少建立该索引时使用的帧。")
    return crops


def reindex_bundle(workspace, bundle, encoder, segment=None):
    model = encoder.metadata["model_sha256"]
    with trajectory_db(workspace) as db:
        db.execute("BEGIN")
        if db.execute("SELECT 1 FROM bundle_versions WHERE id=? AND model=?", (bundle, model)).fetchone():
            return False
        tracks = db.execute("""SELECT t.id,t.image,f.recording,f.ref,s.refs FROM tracks t
            LEFT JOIN local_frames f ON f.track=t.id LEFT JOIN sample_frames s ON s.track=t.id
            WHERE t.bundle=? ORDER BY t.id""", (bundle,)).fetchall()
    crops = {}
    source = "representative_jpeg"
    if tracks and segment and all(row["recording"] == segment.id for row in tracks):
        crops = original_crops(segment.path, tracks)
        source = "original_observations" if all(row["refs"] for row in tracks) else "original_frame"
    features = []
    for row in tracks:
        vector = np.asarray(track_feature(encoder, crops.pop(row["id"], (row["image"],)), workspace), dtype="<f4")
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
        db.execute("INSERT INTO reid_bundles(bundle,model,feature_source) VALUES(?,?,?)",
                   (bundle, model, source if tracks else "empty"))
        db.execute("INSERT INTO reid_runs VALUES(?,?,?,?,?)",
                   (bundle, model, encoder.info["backend"], encoder.info["device"], encoder.info["device_name"]))
    return True


def reindex_missing(queue, workspace, encoder):
    model = encoder.metadata["model_sha256"]
    with queue.worker_lock():
        with trajectory_db(workspace) as db:
            missing = db.execute("""SELECT id FROM bundles b WHERE model!=? AND NOT EXISTS
                (SELECT 1 FROM reid_bundles v WHERE v.bundle=b.id AND v.model=?) ORDER BY start,id""",
                                 (model, model)).fetchall()
        completed = 0
        for row in missing:
            bundle = row["id"]
            if reindex_bundle(workspace, bundle, encoder, queue.segment_for_bundle(bundle)):
                completed += 1
                print(f"已补算录像索引 {bundle}。", flush=True)
    return completed

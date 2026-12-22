"""Export research figures from the EPFL Lab 6p run, without exporting raw videos or embeddings."""
import argparse
from collections import defaultdict
from datetime import datetime
import io
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

import av
import numpy as np
from PIL import Image, ImageDraw

from webapp.demo.prepare import data_uri
from webapp.model_registry import models
from webapp.reid_runtime import load_reid
from webapp.trajectory_store import jpeg


def encode(image, quality=86):
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def annotated(image, box, camera, index, color):
    view = image.copy()
    draw = ImageDraw.Draw(view)
    if box:
        draw.rectangle(box, outline="#201707", width=4)
        draw.rectangle(box, outline=color, width=2)
    # The distributed figures are captioned research illustrations, not the video stream.
    text = f"EPFL CVLab  /  C{camera}  /  {index / 25:.1f}s"
    draw.rectangle((0, view.height - 16, 152, view.height), fill="#13171e")
    draw.text((5, view.height - 15), text, fill="white")
    return data_uri(encode(view, 80))


def decode(path, wanted):
    with av.open(str(path)) as stream:
        if stream.streams.video[0].average_rate != 25:
            raise ValueError("需要 EPFL Lab 6p 的 25 fps 原视频")
        for index, frame in enumerate(stream.decode(video=0)):
            if index in wanted:
                if (frame.width, frame.height) != (360, 288):
                    raise ValueError("原图像素框要求 360 × 288")
                yield index, frame.to_image()
                if index == max(wanted):
                    return
    raise ValueError(f"{path.name} 缺少所需帧 {max(wanted)}")


def read_tracks(db, sha):
    db.row_factory = sqlite3.Row
    from_iso = datetime.fromisoformat
    segments = db.execute("SELECT id,start,end,camera FROM bundles ORDER BY start").fetchall()
    if not segments or any(s["camera"] != "EPFL-0" for s in segments):
        raise ValueError("请使用仅含 EPFL-0 的独立实验库")
    origin = from_iso(segments[0]["start"])
    duration = (from_iso(segments[-1]["end"]) - origin).total_seconds()
    segment_ids = {s["id"]: i for i, s in enumerate(segments)}

    def seconds(at):
        return (from_iso(at) - origin).total_seconds()

    rows = db.execute("""
        SELECT t.image, t.start, t.end, t.offset, t.bundle, b.start AS base, v.embedding, f.ref
        FROM tracks t JOIN bundles b ON b.id=t.bundle
        JOIN reid_features v ON t.id=v.track JOIN local_frames f ON f.track=t.id
        WHERE v.model=? ORDER BY t.start,t.end,t.id""", (sha,)).fetchall()
    if not rows or len(rows) != db.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]:
        raise ValueError("轨迹缺少对应模型特征或原帧位置，请检查实验库和权重版本")
    vectors, tracks, frames = [], [], defaultdict(list)
    for r in rows:
        ref = json.loads(r["ref"])
        snapshot = round(seconds(r["base"]) + r["offset"], 3)
        idx = round(snapshot * 25)
        record = dict(camera="0 号机位", seconds=snapshot, start=seconds(r["start"]),
                      end=seconds(r["end"]), segment=segment_ids[r["bundle"]], index=ref["index"],
                      absolute=idx, image=data_uri(r["image"]))
        tracks.append(record)
        vectors.append(np.frombuffer(r["embedding"], dtype="<f4"))
        frames[idx].append((record, ref["bbox"]))
    return duration, vectors, tracks, frames


def export(args):
    registry = next(m for m in models() if m["id"] == args.model)
    config = json.loads(args.boxes.read_text(encoding="utf-8-sig"))
    with TemporaryDirectory() as tmp:
        encoder = load_reid(registry, "cpu", Path(tmp) / "cache")
        sha = encoder.info["model_sha256"]
        db = sqlite3.connect(args.database.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            duration, vectors, tracks, frames = read_tracks(db, sha)
        finally:
            db.close()
        for idx, frame in decode(args.gallery, frames):
            for track, box in frames[idx]:
                track["frame"] = annotated(frame, box, 0, idx, "#ffcf3f")

        queries, scenes = [], []
        by_index = {s["index"]: s["people"] for s in config}
        for idx, frame in decode(args.query, by_index):
            scenes.append(dict(index=idx, image=annotated(frame, None, 1, idx, None)))
            for label, box in by_index[idx]:
                x, y, right, bottom = box
                if not (0 <= x < right <= frame.width and 0 <= y < bottom <= frame.height):
                    raise ValueError("查询框超出图像边界")
                # Reproduce the original web upload including JPEG normalization.
                crop = encode(frame.crop(box), 96)
                path = Path(tmp) / f"query-{len(queries)}.jpg"
                path.write_bytes(jpeg(crop, 20000000, (864, 864)))
                vector = encoder.feature({"path": path, "source": "local"})
                scores = [float(vector @ other) for other in vectors]
                queries.append(dict(label=label, scene=len(scenes)-1, box=box, image=data_uri(crop),
                                    scores=scores))
                hits = [t for t, score in zip(tracks, scores) if score >= 0.55]
                print(idx, label, "全片候选数", len(hits), "前 30 秒",
                      [(t["start"], t["end"], t["absolute"]) for t in hits if t["start"] < 30])
        print("模型", sha, "时长", duration, "轨迹", len(tracks))
        payload = dict(profile="epfl", duration=duration, sha=sha, scenes=scenes, queries=queries,
                       tracks=tracks)
    args.destination.parent.mkdir(parents=True, exist_ok=True)
    args.destination.write_text(json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                           separators=(",", ":")), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("database", "gallery", "query", "boxes", "destination"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--model", default="trajectory-cpu")
    export(parser.parse_args())

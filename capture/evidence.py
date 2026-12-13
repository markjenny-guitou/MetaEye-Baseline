"""Keep one full-size, unmarked JPEG per referenced decoded frame, independently of video retention."""

from collections import defaultdict
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from PIL import Image

from metaeye.trajectory_schema import FrameRef
from .playback import check_frame


def evidence_path(workspace, recording, index):
    if not re.fullmatch(r"(?:[a-f0-9]{32}|[a-f0-9]{64})", recording) or not isinstance(index, int) or index < 0:
        raise ValueError("无效的本地录像或帧标识。")
    root = Path(workspace).resolve()
    expected = root / "capture" / "evidence" / recording / f"{index}.jpg"
    path = expected.resolve()
    if path != expected:
        raise ValueError("原帧证据路径不在本地工作区。")
    return path


def track_refs(row):
    if row["refs"]:
        return [FrameRef.model_validate(raw) for raw in json.loads(row["refs"])]
    return [FrameRef.model_validate_json(row["ref"])]


def _write_frame(path, image):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=path.parent, suffix=".partial", delete=False)
    try:
        with tmp:
            image.save(tmp, "JPEG", quality=95, subsampling=0)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def archive_frames(workspace, recording, references, video):
    """Materialize all referenced frames before publication or removal of their source video."""
    by_index = {ref.index: ref for ref in references}
    files = {index: evidence_path(workspace, recording, index) for index in by_index}
    missing = set()
    for index, path in files.items():
        try:
            with Image.open(path) as image:
                if image.size != (by_index[index].width, by_index[index].height):
                    raise ValueError("证据帧尺寸错误。")
                image.load()
        except (ValueError, OSError):
            missing.add(index)
    if missing:
        import av

        with av.open(str(video)) as container:
            for index, frame in enumerate(container.decode(video=0)):
                if index in missing:
                    check_frame(frame, by_index[index])
                    _write_frame(files[index], frame.to_image().convert("RGB"))
                    missing.remove(index)
                    if not missing:
                        break
        if missing:
            raise ValueError("原录像缺少已登记的帧，无法保存完整证据。")
    return {index: path.relative_to(Path(workspace).resolve()).as_posix() for index, path in files.items()}


def register_frames(db, recording, frames):
    db.executemany("INSERT OR IGNORE INTO evidence_frames(recording,frame_index,path) VALUES(?,?,?)",
                   ((recording, index, path) for index, path in frames.items()))


def archive_bundle_frames(workspace, bundle, video_path):
    """Backfill older managed observations before video expiry; False means provenance was incomplete."""
    from webapp.trajectory_store import trajectory_db

    with trajectory_db(workspace) as db:
        rows = db.execute("""SELECT t.id,f.recording,f.ref,s.refs FROM tracks t
            LEFT JOIN local_frames f ON f.track=t.id LEFT JOIN sample_frames s ON s.track=t.id
            WHERE t.bundle=?""", (bundle,)).fetchall()
    groups = defaultdict(list)
    for row in rows:
        if not row["recording"] or not row["ref"]:
            return False
        groups[row["recording"]].extend(track_refs(row))
    for recording, refs in groups.items():
        files = archive_frames(workspace, recording, refs, video_path)
        with trajectory_db(workspace) as db:
            register_frames(db, recording, files)
    return True

"""Workspace defaults for the shared camera indexing worker and local CLI."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from pydantic import BaseModel, ConfigDict, Field

from .detection_options import DEFAULT_MIN_HEIGHT_RATIO, DEFAULT_MIN_WIDTH_RATIO


class CaptureSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    model: str | None = Field(default=None, min_length=1)
    fps: float = Field(default=5.0, ge=0.25, le=20)
    confidence: float = Field(default=0.50, gt=0, le=1)
    min_width_ratio: float = Field(default=DEFAULT_MIN_WIDTH_RATIO, ge=0, le=1)
    min_height_ratio: float = Field(default=DEFAULT_MIN_HEIGHT_RATIO, ge=0, le=1)


def read_settings(workspace):
    try:
        raw = (Path(workspace) / "capture-settings.json").read_bytes()
    except FileNotFoundError:
        return CaptureSettings()
    return CaptureSettings.model_validate_json(raw)


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = NamedTemporaryFile(dir=path.parent, prefix=".capture-", suffix=".tmp", mode="w",
                                 encoding="utf-8", delete=False)
    temporary = Path(pending.name)
    try:
        with pending as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def save_settings(workspace, settings):
    write_json(Path(workspace) / "capture-settings.json", settings.model_dump())


def with_overrides(settings, args):
    values = settings.model_dump()
    for key in values:
        value = getattr(args, key, None)
        if value is not None:
            values[key] = value
    return CaptureSettings.model_validate(values)


def select_model(entries, model_id):
    ready = [entry for entry in entries if entry["trajectory_ready"]]
    if model_id is not None:
        for entry in ready:
            if entry["id"] == model_id:
                return entry
        raise ValueError(f"所选建库模型 {model_id} 未就绪，请核对登记和权重。")
    if len(ready) == 1:
        return ready[0]
    if not ready:
        raise ValueError("等待已登记的 ReID 模型权重。")
    raise ValueError("已有多个就绪模型，请在设备页保存建库模型，或在命令行指定 --model。")


def record_worker_settings(workspace, settings, model_id):
    write_json(Path(workspace) / "capture" / "last-worker-settings.json", {
        **settings.model_dump(), "loaded_model": model_id, "updated_at": datetime.now(timezone.utc).isoformat(),
    })


def last_worker_settings(workspace):
    try:
        return json.loads((Path(workspace) / "capture" / "last-worker-settings.json").read_bytes())
    except FileNotFoundError:
        return None

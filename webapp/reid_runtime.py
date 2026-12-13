"""Choose a verified ReID artifact and run it on an available device."""

from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
from tempfile import mkstemp
from threading import Lock
from time import monotonic
from typing import NamedTuple
from zipfile import is_zipfile

from metaeye.inference_memory import is_cuda_oom, release_cuda_cache
from metaeye.trajectory_schema import DIMENSIONS
from .model_registry import artifact_paths


_load_lock = Lock()
_recent_failures = {}
_loaded = OrderedDict()


class ReIDDeviceError(ValueError):
    """The requested runtime could not finish encoding the image."""


class _ModelKey(NamedTuple):
    path: Path
    stamp: tuple
    manifest: Path
    manifest_stamp: tuple | None
    backend: str
    gpu: bool


def _stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


def registry_revision(entry):
    """Cheap identity for detecting a changed registration before the next feature batch."""
    revision = []
    for path in artifact_paths(entry):
        try:
            stamp = _stamp(path) if path is not None else None
        except FileNotFoundError:
            stamp = None
        revision.append((path, stamp))
    return entry["id"], entry.get("onnx_gpu") is True, tuple(revision)


@lru_cache(maxsize=64)
def _digest(path, stamp):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _manifest(path):
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("应为 JSON 对象")
        return data
    except (OSError, ValueError) as exc:
        raise ValueError(f"不能读取 {path.name} 的模型元数据。") from exc


def artifact_hashes(entry):
    """Advertise only installed matching artifacts, without importing any inference backend."""
    try:
        onnx, checkpoint, manifest = artifact_paths(entry)
        data = _manifest(manifest)
    except (OSError, ValueError):
        return ()
    versions = []
    for path, field in ((onnx, "model_sha256"), (checkpoint, "checkpoint_sha256")):
        if path is None or not path.is_file():
            continue
        try:
            checksum = _digest(path, _stamp(path))
        except OSError:
            continue
        if checksum == data.get(field) or (path == checkpoint and not manifest.exists()):
            versions.append(checksum)
    return tuple(versions)


@dataclass
class _Model:
    metadata: dict
    backend: str
    device: str
    device_name: str
    forward: Callable

    def embedding(self, batch):
        import numpy as np

        value = np.asarray(self.forward(batch), dtype=np.float32)
        if value.shape != (1, DIMENSIONS) or not np.isfinite(value).all():
            raise ValueError("模型必须输出单张图片的有限 768 维向量。")
        return value[0]


def _onnx_model(path, metadata, gpu):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False
    options.enable_mem_pattern = False
    provider = "CUDAExecutionProvider" if gpu else "CPUExecutionProvider"
    name = "CPU"
    if gpu:
        if provider not in ort.get_available_providers():
            raise ValueError("当前 ONNX Runtime 未提供 CUDAExecutionProvider，请检查 GPU 运行时。")
        # Reject unsupported graph partitions instead of quietly running their nodes on CPU.
        options.add_session_config_entry("session.disable_cpu_ep_fallback", "1")
        if os.name == "nt" and hasattr(ort, "preload_dlls"):
            ort.preload_dlls()
    session = ort.InferenceSession(str(path), sess_options=options, providers=[provider])
    if gpu:
        if session.get_providers()[:1] != [provider]:
            raise ValueError("ONNX Runtime 未能为此模型创建 CUDA 会话。")
        session.disable_fallback()
        index = session.get_provider_options().get(provider, {}).get("device_id")
        name = f"CUDA GPU {index}" if index is not None else "CUDA GPU"
    return _Model(metadata, "onnxruntime", "gpu" if gpu else "cpu", name,
                  lambda batch: session.run(["embedding"], {"image": batch})[0])


def _torch_model(path, metadata, gpu, checksum):
    import torch
    from metaeye.model import ReIDEncoder

    device = torch.device("cuda", torch.cuda.current_device()) if gpu else torch.device("cpu")
    # The training checkpoint also contains optimizer tensors. Map modern zip checkpoints
    # so copying the encoder weights does not first materialize the entire training state.
    checkpoint = torch.load(path, map_location="cpu", weights_only=True, mmap=is_zipfile(path))
    config = checkpoint["config"]
    model = ReIDEncoder(config, pretrained=False)
    model.load_state_dict(checkpoint["model"])
    actual = {key: config[key] for key in ("width", "height", "trial")}
    actual["epoch"] = checkpoint["epoch"]
    if any(metadata[key] != value for key, value in actual.items() if key in metadata):
        raise ValueError("checkpoint 的配置与导出的模型元数据不匹配。")
    del checkpoint
    model.eval().to(device)

    @torch.inference_mode()
    def forward(batch):
        return model(torch.from_numpy(batch).to(device)).cpu().numpy()

    name = torch.cuda.get_device_name(device) if gpu else "CPU"
    return _Model(metadata | actual | {"model_sha256": checksum, "checkpoint_sha256": checksum},
                  "pytorch", "gpu" if gpu else "cpu", name, forward)


def _open_model(path, stamp, manifest, manifest_stamp, backend, gpu):
    import numpy as np

    metadata = _manifest(manifest)
    if backend == "pytorch" and gpu:
        # Check runtime availability before hashing or loading a large checkpoint.
        import torch
        if not torch.cuda.is_available():
            raise ValueError("当前 PyTorch 未检测到可用的 CUDA 设备。")
    checksum = _digest(path, stamp)
    key = "model_sha256" if backend == "onnxruntime" else "checkpoint_sha256"
    if (backend == "onnxruntime" or manifest_stamp is not None) and checksum != metadata.get(key):
        raise ValueError(f"{path.name} 的 SHA-256 与 {manifest.name} 中的 {key} 不匹配。")
    if backend == "onnxruntime":
        model = _onnx_model(path, metadata, gpu)
    else:
        model = _torch_model(path, metadata, gpu, checksum)
    # Some accelerator/runtime combinations fail only during execution.
    height, width = model.metadata["height"], model.metadata["width"]
    trial = model.embedding(np.zeros((1, 3, height, width), dtype=np.float32))
    if np.linalg.norm(trial) <= 0:
        raise ValueError("模型在当前设备上产生了零向量。")
    if _stamp(path) != stamp or (manifest_stamp is not None and _stamp(manifest) != manifest_stamp):
        raise ValueError("模型文件在加载时被更换，请重试。")
    return model


def _remember_failure(key, error, oom):
    if len(_recent_failures) >= 16:
        _recent_failures.clear()
    _recent_failures[key] = (error, monotonic() + 15, oom)


def _try_model(key):
    with _load_lock:
        error, retry_at, oom = _recent_failures.get(key, ("", 0, False))
        if monotonic() < retry_at:
            return None, error, oom
        if key in _loaded:
            _loaded.move_to_end(key)
            return _loaded[key], "", False
        if len(_loaded) >= 2:
            _loaded.popitem(last=False)
        oom = False
        try:
            model = _open_model(*key)
        except ImportError as exc:
            error = f"{key.backend} 缺少或无法加载依赖 {exc.name or str(exc)}。"
        except Exception as exc:
            oom = key.gpu and is_cuda_oom(exc)
            error = "人物比对模型初始化时 GPU 显存不足。" if oom else (
                f"{key.backend} {'GPU' if key.gpu else 'CPU'} 未就绪：{exc}")
        else:
            _loaded[key] = model
            _recent_failures.pop(key, None)
            return model, "", False
        _remember_failure(key, error, oom)
    if oom:
        release_cuda_cache()
    return None, error, oom


class ImageEncoder:
    """A shared loaded model and per-caller cache destination."""

    def __init__(self, model, key, cache_dir, requested, reason):
        self._model = model
        self._key = key
        self.cache_dir = Path(cache_dir)
        self.metadata = model.metadata
        self.info = {"requested": requested, "device": model.device, "device_name": model.device_name,
                     "backend": model.backend, "model_sha256": model.metadata["model_sha256"], "reason": reason}

    def feature(self, item, private_cache=None):
        vector, _ = self.feature_with_source(item, private_cache)
        return vector

    def _forward_pair(self, batch, flipped):
        return self._model.embedding(batch) + self._model.embedding(flipped)

    def _encode(self, batch, flipped):
        if self._model is None:
            self._model, reason, _ = _try_model(self._key)
            if self._model is None:
                raise ReIDDeviceError(reason)
        try:
            return self._forward_pair(batch, flipped)
        except Exception as error:
            if not self._key.gpu or not is_cuda_oom(error):
                raise
        # Drop the failed forward's traceback and the cached GPU model before retrying.
        reason = "提取人物特征时 GPU 显存不足。"
        with _load_lock:
            _loaded.pop(self._key, None)
            _remember_failure(self._key, reason, True)
        self._model = None
        release_cuda_cache()
        if self.info["requested"] != "auto":
            raise ReIDDeviceError(reason + "已指定 GPU，可选择自动或 CPU 后重试。")
        # Keep the model binary and preprocessing fixed even when a different CPU export is installed.
        cpu_key = self._key._replace(gpu=False)
        model, error, _ = _try_model(cpu_key)
        if model is None or model.metadata["model_sha256"] != self.metadata["model_sha256"]:
            raise ReIDDeviceError(reason + "同一权重暂时无法在 CPU 上运行。" + error)
        self._model, self._key = model, cpu_key
        self.info.update(device="cpu", device_name=model.device_name,
                         reason=reason + "已用同一权重在 CPU 上重新计算当前图像。")
        return self._forward_pair(batch, flipped)

    def feature_with_source(self, item, private_cache=None):
        import numpy as np
        from PIL import Image

        with Path(item["path"]).open("rb") as handle:
            image_hash = hashlib.file_digest(handle, "sha256").hexdigest()
        directory = self.cache_dir if private_cache is None or item["source"] == "regdb" else Path(private_cache)
        directory.mkdir(parents=True, exist_ok=True)
        cache = directory / f'{self.metadata["model_sha256"]}-{image_hash}.npy'
        if cache.is_file():
            return np.load(cache, allow_pickle=False), "cache"
        with Image.open(item["path"]) as source:
            image = source.convert("RGB").resize((self.metadata["width"], self.metadata["height"]), Image.Resampling.BICUBIC)
            pixels = np.asarray(image, dtype=np.float32).transpose(2, 0, 1) / 255.0
        mean = np.asarray((0.485, 0.456, 0.406), dtype=np.float32)[:, None, None]
        std = np.asarray((0.229, 0.224, 0.225), dtype=np.float32)[:, None, None]
        batch = np.ascontiguousarray(((pixels - mean) / std)[None])
        vector = self._encode(batch, np.ascontiguousarray(batch[..., ::-1]))
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm <= 0:
            raise ValueError("人物比对模型产生无效特征。")
        vector /= norm
        fd, temporary = mkstemp(dir=directory, suffix=".partial")
        try:
            with os.fdopen(fd, "wb") as output:
                np.save(output, vector, allow_pickle=False)
            os.replace(temporary, cache)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return vector, "inference"


def load_reid(entry, preference, cache_dir):
    """Prefer a registered CUDA-compatible artifact; the default ONNX export targets CPU."""
    if preference not in {"auto", "cpu", "gpu"}:
        raise ValueError("人物比对设备应为 auto、cpu 或 gpu。")
    onnx, checkpoint, manifest = artifact_paths(entry)
    has_export = bool(onnx and onnx.is_file() and manifest.is_file())
    has_checkpoint = bool(checkpoint and checkpoint.is_file())
    attempts = []
    reasons = []
    if preference != "cpu":
        if has_export and entry.get("onnx_gpu") is True:
            attempts.append(("onnxruntime", True, onnx))
        if has_checkpoint:
            attempts.append(("pytorch", True, checkpoint))
        if not attempts:
            reasons.append("此模型没有可用的 PyTorch checkpoint，也没有登记兼容 CUDA 的 ONNX 导出。")
    if preference != "gpu":
        if has_export:
            attempts.append(("onnxruntime", False, onnx))
        if has_checkpoint:
            attempts.append(("pytorch", False, checkpoint))
    for backend, gpu, path in attempts:
        try:
            key = _ModelKey(path, _stamp(path), manifest, _stamp(manifest) if manifest.is_file() else None, backend, gpu)
            model, reason, oom = _try_model(key)
            if oom and preference == "auto":
                # A temporary GPU shortage must not switch an existing checkpoint index to another export.
                reasons.append(reason)
                key = key._replace(gpu=False)
                model, reason, _ = _try_model(key)
        except OSError:
            model, reason = None, f"{path.name} 无法读取，请核对模型目录。"
        if model is not None:
            return ImageEncoder(model, key, cache_dir, preference, " ".join(reasons))
        reasons.append(reason)
    detail = " ".join(reasons) or "缺少可用的 ONNX 导出或 PyTorch checkpoint。"
    raise ValueError(f"无法使用所选人物比对设备（{preference}）。{detail}")

"""Registry of trusted local inference artifacts shared by the web app and the indexer."""
import json
from pathlib import Path

from .paths import ROOT


def artifact_paths(entry):
    """Resolve the trusted filenames for one model; deployment config stores no host paths."""
    run = Path(entry["run_path"])
    def filename(key, default):
        name = entry.get(key, default)
        if name is None:
            return None
        if not isinstance(name, str) or not name or Path(name).name != name or name in {".", ".."}:
            raise ValueError(f"{key} 应为模型目录内的文件名。")
        return run / name

    onnx = filename("onnx_filename", "inference.onnx")
    checkpoint = filename("checkpoint_filename", "checkpoint_last.pt")
    manifest = onnx.with_suffix(".json") if onnx else run / "inference.json"
    return onnx, checkpoint, manifest


def models():
    entries = [
        {"id": "baseline", "name": "ADCA + TransReID", "run": "runs/regdb_trial1_seed1", "stage": "训练模型"},
        {"id": "rahsm", "name": "RAHSM", "run": "runs/rahsm_regdb_trial1_seed1", "stage": "复现模型"},
        {"id": "baseline-pipeline", "name": "ADCA + TransReID", "run": "runs/regdb_pipeline_check", "stage": "短程流程验证"},
    ]
    local_config = Path(__file__).parent / "models.local.json"
    if local_config.exists():
        entries = json.loads(local_config.read_text(encoding="utf-8"))
    elif (ROOT / "runs/trajectory_encoder").is_dir():
        entries.append({"id": "trajectory-cpu", "name": "ADCA + TransReID",
                        "run": "runs/trajectory_encoder", "stage": "轨迹流程验证", "backend": "onnx"})
    result = []
    for entry in entries:
        run = (ROOT / entry["run"]).resolve()
        if not run.is_relative_to(ROOT / "runs"):
            raise RuntimeError("Model run directories must be under the project runs/ directory")
        onnx, checkpoint, manifest = artifact_paths(entry | {"run_path": run})
        has_export = bool(onnx and onnx.is_file() and manifest.is_file())
        has_checkpoint = bool(checkpoint and checkpoint.is_file())
        ready = has_export or has_checkpoint
        result.append(entry | {"ready": ready, "trajectory_ready": ready, "run_path": run,
                               "reason": "推理产物已就绪" if ready else "等待模型权重或配套导出文件"})
    return result

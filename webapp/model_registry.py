"""Registry of trusted local inference artifacts shared by the web app and the indexer."""
import json
from pathlib import Path

from .paths import ROOT


def models():
    entries = [
        {"id": "baseline", "name": "ADCA + TransReID", "run": "runs/regdb_trial1_seed1", "stage": "训练模型"},
        {"id": "rahsm", "name": "RAHSM", "run": "runs/rahsm_regdb_trial1_seed1", "stage": "复现模型"},
        {"id": "baseline-pipeline", "name": "ADCA + TransReID", "run": "runs/regdb_pipeline_check", "stage": "短程流程验证"},
    ]
    local_config = Path(__file__).parent / "models.local.json"
    if local_config.exists():
        entries = json.loads(local_config.read_text(encoding="utf-8"))
    elif (ROOT / "runs/trajectory_encoder/inference.onnx").is_file():
        entries.append({"id": "trajectory-cpu", "name": "ADCA + TransReID",
                        "run": "runs/trajectory_encoder", "stage": "轨迹流程验证 · CPU", "backend": "onnx"})
    result = []
    for entry in entries:
        run = (ROOT / entry["run"]).resolve()
        if not run.is_relative_to(ROOT / "runs"):
            raise RuntimeError("Model run directories must be under the project runs/ directory")
        artifacts = ("inference.onnx", "inference.json") if entry.get("backend") == "onnx" else (
            "checkpoint_last.pt", "gallery_features.pt")
        ready = all((run / name).is_file() for name in artifacts)
        result.append(entry | {"ready": ready, "run_path": run,
                               "reason": "模型已就绪" if ready else "等待模型或图库特征文件"})
    return result

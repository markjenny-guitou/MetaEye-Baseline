"""Export a trained MetaEye checkpoint as a compact CPU inference model."""

import argparse
import gc
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

import numpy as np
import onnxruntime as ort
from onnxruntime.quantization import QuantType, quantize_dynamic
import torch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from metaeye.model import ReIDEncoder


def sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()

    args.output.mkdir(parents=True, exist_ok=False)
    torch.set_num_threads(2)
    state = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    config = state["config"]
    epoch = state["epoch"]
    model = ReIDEncoder(config, pretrained=False).eval()
    model.load_state_dict(state["model"])
    del state
    example = torch.randn(1, 3, config["height"], config["width"],
                          generator=torch.Generator().manual_seed(1))
    model_path = args.output / "inference.onnx"
    with TemporaryDirectory(dir=args.output) as temporary:
        raw_path = Path(temporary) / "encoder.onnx"
        with torch.inference_mode():
            reference = model(example).numpy()[0]
            torch.onnx.export(model, example, raw_path, input_names=["image"],
                              output_names=["embedding"], opset_version=17, dynamo=False)
        del model
        gc.collect()
        quantize_dynamic(raw_path, model_path, weight_type=QuantType.QInt8,
                         per_channel=True, op_types_to_quantize=["MatMul", "Gemm"],
                         extra_options={"MatMulConstBOnly": True})

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(str(model_path), sess_options=options,
                                   providers=["CPUExecutionProvider"])
    embedding = session.run(["embedding"], {"image": example.numpy()})[0][0]
    similarity = float(np.dot(reference, embedding) / (np.linalg.norm(reference) * np.linalg.norm(embedding)))
    if not np.isfinite(similarity) or similarity < 0.98:
        raise SystemExit(f"ONNX export deviates from the source encoder (cosine {similarity:.6f})")
    metadata = {"epoch": epoch, "height": config["height"], "width": config["width"],
                "trial": config["trial"], "checkpoint_sha256": sha256(args.checkpoint),
                "model_sha256": sha256(model_path), "export_check_cosine": similarity}
    (args.output / "inference.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    print(f"Exported {model_path.stat().st_size / 1e6:.1f} MB (embedding cosine {similarity:.6f})")


if __name__ == "__main__":
    main()

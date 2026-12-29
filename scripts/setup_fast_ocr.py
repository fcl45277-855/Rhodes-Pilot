"""Opt in to fixed-shape DirectML OCR for the current checkout, using MAA's local model."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "recognition" / "scripts"))
import fastocr


def install(group, *pkgs):
    subprocess.run([sys.executable, "-B", "-m", "pip", "install", "--only-binary=:all:", "--no-cache-dir",
                    "--no-deps", "--upgrade", "--target", str(fastocr.BASE / group), *pkgs], check=True)


def build(model, dest):
    """Reduce the last vocabulary axis on the GPU. Do not change the original weights."""
    import onnx
    from onnx import helper, TensorProto
    net = onnx.load(model)
    graph = net.graph
    if (len(graph.output) != 1 or graph.node[-1].op_type != "Softmax"
            or len(graph.output[0].type.tensor_type.shape.dim) != 3):
        raise ValueError("unsupported recognizer layout")
    logits = graph.output[0].name
    del graph.output[:]
    graph.node.append(helper.make_node("ArgMax", [logits], ["ids"], axis=2, keepdims=1))
    graph.node.append(helper.make_node("ReduceMax", [logits], ["prob"], axes=[2], keepdims=1))
    for name, dt in [("ids", TensorProto.INT64), ("prob", TensorProto.FLOAT)]:
        graph.output.append(helper.make_tensor_value_info(name, dt, [None, None, 1]))
    onnx.checker.check_model(net)
    onnx.save(net, dest)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--device", type=int, default=0, help="DirectML adapter index")
    p.add_argument("--install", action="store_true", help="install optional packages under .runtime/fastocr only")
    p.add_argument("--disable", action="store_true", help="use native MAA next time the recognition service starts")
    args = p.parse_args()
    base = fastocr.BASE
    marker = base / "enabled.json"
    if args.disable:
        marker.unlink(missing_ok=True)
        print("Native MAA OCR on next start.")
        return
    if os.name != "nt" or args.device < 0:
        p.error("DirectML requires Windows and a nonnegative adapter index")
    model = Path(os.environ.get("ARKFAST_HOME", Path.home() / ".arkfast")) / "bundle" / "model" / "ocr"
    if not all((model / name).is_file() for name in ("det.onnx", "rec.onnx", "keys.txt")):
        p.error("start the normal recognition service once to prepare MAA resources")
    base.mkdir(parents=True, exist_ok=True)
    if args.install:
        install("runtime", "onnxruntime-directml==1.24.4", "pyclipper==1.4.0")
        install("compiler", "onnx==1.24.0", "protobuf==7.37.1", "ml_dtypes==0.7.0",
                "typing_extensions==4.16.0", "packaging==26.4")
    sys.path.insert(0, str(base / "compiler"))
    import cv2
    import numpy as np
    tmp = base / "build.onnx"
    build(model / "rec.onnx", tmp)
    tmp.replace(base / "top1.onnx")
    from portrait_bounds import build as build_portraits
    build_portraits(tmp, fastocr.PORTRAITS)
    tmp.replace(base / "portraits.onnx")
    reader = fastocr.FastOCR(model, base, args.device)
    test = np.zeros((720, 1280, 3), dtype=np.uint8)
    cv2.putText(test, "12345", (200, 310), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 3)
    found = reader.read(test)
    if not any(text == "12345" and score >= .8 for _, text, score in found or []):
        raise RuntimeError("DirectML OCR calibration failed")
    rng = np.random.default_rng(2026)
    portrait = rng.integers(0, 256, (117, 185, 3), dtype=np.uint8)
    entries = [(i, portrait) for i in range(fastocr.PORTRAITS)]
    queries = [[portrait[7:7+n, 13:13+n] for n in (68, 72, 76)]]
    bounds = reader.portrait_bounds(entries, queries)
    if bounds is None or float(bounds.min()) < .999:
        raise RuntimeError("DirectML portrait calibration failed")
    info = dict(source=fastocr.signature(model, base), device=args.device)
    temp = marker.with_suffix(".tmp")
    temp.write_text(json.dumps(info, indent=2), encoding="utf-8")
    temp.replace(marker)
    print("Verified local DirectML OCR on device", args.device, "for next recognition service start.")


if __name__ == "__main__":
    main()

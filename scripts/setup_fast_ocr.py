"""Opt in to fixed-shape DirectML OCR for the current checkout, using MAA's local model."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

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


def adapters():
    """Use Windows video paths as a hint only. Validate every index via DirectML in isolation."""
    count = 2
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\VIDEO") as key:
            values = (winreg.EnumValue(key, i) for i in range(winreg.QueryInfoKey(key)[1]))
            cards = {value.rsplit("\\", 1)[0] for name, value, _ in values
                     if name.startswith(r"\Device\Video") and isinstance(value, str) and "{" in value}
            count = min(4, max(count, len(cards)))
    except (ImportError, OSError):
        pass
    return [1, 0, *range(2, count)]


def stage_models(dest, resource):
    if resource is not None:
        root = resource if resource.name.lower() == "paddleocr" else resource / "PaddleOCR"
        sources = ["det/inference.onnx", "rec/inference.onnx", "rec/keys.txt"]
    else:
        root = Path(os.environ.get("ARKFAST_HOME", Path.home() / ".arkfast")) / "bundle/model/ocr"
        sources = ["det.onnx", "rec.onnx", "keys.txt"]
    for src, target in zip(sources, ("det.onnx", "rec.onnx", "keys.txt")):
        shutil.copyfile(root / src, dest / target)


def probe(stage, device):
    import cv2
    import numpy as np
    sys.path.insert(0, str(fastocr.BASE / "runtime"))
    reader = fastocr.FastOCR(stage, stage, device)
    test = np.zeros((720, 1280, 3), dtype=np.uint8)
    cv2.putText(test, "12345", (200, 310), cv2.FONT_HERSHEY_SIMPLEX, 2, (255, 255, 255), 3)
    rng = np.random.default_rng(2026)
    portrait = rng.integers(0, 256, (117, 185, 3), dtype=np.uint8)
    entries = [(i, portrait) for i in range(fastocr.PORTRAITS)]
    queries = [[portrait[7:7+n, 13:13+n] for n in (68, 72, 76)]]
    samples = []
    for _ in range(4):
        reader.cache.clear()
        start = time.perf_counter()
        found = reader.read(test)
        bounds = reader.portrait_bounds(entries, queries)
        samples.append((time.perf_counter() - start) * 1000)
        if not any(text == "12345" and score >= .8 for _, text, score in found or []):
            raise RuntimeError("DirectML OCR calibration failed")
        if bounds is None or not np.isfinite(bounds).all() or float(bounds.min()) < .999:
            raise RuntimeError("DirectML portrait calibration failed")
    # Ignore graph compilation and first inference. Always test uncached recognition.
    return statistics.median(samples[1:])


def fastest(stage, devices):
    scores = {}
    deadline = time.monotonic() + 48
    for device in devices:
        remaining = deadline - time.monotonic()
        if remaining < 1:
            break
        try:
            result = subprocess.run(
                [sys.executable, "-E", "-s", "-B", "-X", "utf8", __file__,
                 "--probe", stage, "--device", str(device)],
                timeout=min(18, remaining), capture_output=True, encoding="utf8", errors="replace",
                check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            ms = float(result.stdout.strip().splitlines()[-1])
            if math.isfinite(ms) and ms > 0:
                scores[device] = ms
                print(f"DirectML {device}: {ms:.2f} ms")
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            print(f"DirectML {device}: unavailable")
    if not scores:
        raise RuntimeError("No verified DirectML adapter. Native OCR will be used.")
    return min(scores, key=scores.get)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    choices = p.add_mutually_exclusive_group()
    choices.add_argument("--device", type=int, default=0, help="DirectML adapter index")
    choices.add_argument("--auto", action="store_true", help="select the fastest verified adapter")
    choices.add_argument("--disable", action="store_true", help="disable until explicitly enabled")
    p.add_argument("--resource", type=Path, help="local MAA resource folder containing PaddleOCR")
    p.add_argument("--probe", type=Path, help=argparse.SUPPRESS)
    p.add_argument("--install", action="store_true", help="install optional packages under .runtime/fastocr only")
    args = p.parse_args()
    base = fastocr.BASE
    marker = base / "enabled.json"
    disabled = base / "disabled"
    if args.probe:
        print(probe(args.probe, args.device))
        return
    base.mkdir(parents=True, exist_ok=True)
    if args.disable:
        disabled.touch()
        marker.unlink(missing_ok=True)
        print("Native MAA OCR on next start.")
        return
    if os.name != "nt" or args.device < 0:
        p.error("DirectML requires Windows and a nonnegative adapter index")
    if args.auto:
        marker.unlink(missing_ok=True)
    if args.install:
        install("runtime", "onnxruntime-directml==1.24.4", "pyclipper==1.4.0")
        install("compiler", "onnx==1.24.0", "protobuf==7.37.1", "ml_dtypes==0.7.0",
                "typing_extensions==4.16.0", "packaging==26.4")
    sys.path.insert(0, str(base / "compiler"))
    from portrait_bounds import build as build_portraits
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        stage = Path(tmp)
        stage_models(stage, args.resource)
        build(stage / "rec.onnx", stage / "top1.onnx")
        build_portraits(stage / "portraits.onnx", fastocr.PORTRAITS)
        device = fastest(stage, adapters() if args.auto else [args.device])
        info = dict(source=fastocr.signature(stage, stage), device=device)
        for name in ("top1.onnx", "portraits.onnx"):
            (stage / name).replace(base / name)
        temp = stage / "enabled.json"
        temp.write_text(json.dumps(info, indent=2), encoding="utf-8")
        temp.replace(marker)
        disabled.unlink(missing_ok=True)
    print("Verified local DirectML OCR on device", device, "for next recognition service start.")


if __name__ == "__main__":
    main()

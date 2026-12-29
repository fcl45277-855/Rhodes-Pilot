"""Exercise installed DirectML setup without any physical adapter, device or network."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from installer import first_run as launcher
from scripts import setup_fast_ocr as gpu


class InstalledGPU(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "安装 版"
        self.enterContext(patch.object(launcher, "LOCAL", root / ".runtime"))
        self.enterContext(patch.dict(os.environ, ARKFAST_FAST_OCR="1", ARKFAST_HOME=str(root / "unused")))
        self.env = {"MAA_DATA_DIR": str(root / "data")}
        self.resource = root / "data/resource"
        self.base = root / ".runtime/fastocr"
        self.base.mkdir(parents=True)
        self.marker = self.base / "enabled.json"
        for name in ["det/inference.onnx", "rec/inference.onnx", "rec/keys.txt"]:
            file = self.resource / "PaddleOCR" / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text(name, encoding="utf8")
        self.run = self.enterContext(patch.object(launcher.subprocess, "run", side_effect=self.success))

    def success(self, cmd, **options):
        self.assertIn("--auto", cmd)
        self.assertNotIn("--install", cmd)
        self.assertLessEqual(options["timeout"], 70)
        self.assertFalse(self.marker.exists())
        resource = cmd[cmd.index("--resource") + 1]
        self.assertEqual(resource, self.resource)
        with tempfile.TemporaryDirectory(dir=self.base) as stage:
            gpu.stage_models(Path(stage), resource)
            self.assertEqual((Path(stage) / "det.onnx").read_text(), "det/inference.onnx")
            self.assertEqual((Path(stage) / "keys.txt").read_bytes(),
                             (self.resource / "PaddleOCR/rec/keys.txt").read_bytes())
        (self.base / "top1.onnx").touch()
        (self.base / "portraits.onnx").touch()
        launcher.rhodes.save(self.marker, {"device": 1})

    def test_reuse_and_repair_lost_models(self):
        for _ in range(2):
            self.assertIn("显卡 1", launcher.prepare_gpu(self.env, Mock()))
        self.assertEqual(self.run.call_count, 1)
        self.marker.unlink()
        launcher.prepare_gpu(self.env, Mock())
        (self.base / "portraits.onnx").unlink()
        launcher.prepare_gpu(self.env, Mock())
        (self.resource / "PaddleOCR/rec/keys.txt").write_bytes(b"changed")
        launcher.prepare_gpu(self.env, Mock())
        launcher.prepare_gpu(self.env, Mock(), repair=True)
        self.assertEqual(self.run.call_count, 5)
        self.assertFalse(Path(os.environ["ARKFAST_HOME"]).exists())

    def test_timeout_removes_old_marker_and_does_not_retry_until_repair(self):
        launcher.prepare_gpu(self.env, Mock())
        self.run.side_effect = subprocess.TimeoutExpired("probe", 10)
        self.assertIn("原生", launcher.prepare_gpu(self.env, Mock(), repair=True))
        self.assertFalse(self.marker.exists())
        self.assertIn("原生", launcher.prepare_gpu(self.env, Mock()))
        self.assertEqual(self.run.call_count, 2)
        self.run.side_effect = self.success
        self.assertIn("显卡 1", launcher.prepare_gpu(self.env, Mock(), repair=True))

    def test_explicit_disable(self):
        launcher.prepare_gpu(self.env, Mock())
        with patch.object(gpu.fastocr, "BASE", self.base), patch.object(sys, "argv", ["gpu", "--disable"]):
            gpu.main()
        self.assertFalse(self.marker.exists())
        self.assertIn("关闭", launcher.prepare_gpu(self.env, Mock(), repair=True))
        self.assertEqual(self.run.call_count, 1)

    def test_bad_adapters_do_not_prevent_faster_verified_choice(self):
        self.run.side_effect = [
            subprocess.TimeoutExpired("probe", 1), subprocess.CalledProcessError(1, "probe"),
            SimpleNamespace(stdout="nan"), SimpleNamespace(stdout="debug\n9.1"), SimpleNamespace(stdout="4.2")]
        self.assertEqual(gpu.fastest(self.base, [0, 1, 2, 3, 4]), 4)
        self.assertTrue(all(c.kwargs["timeout"] <= 18 for c in self.run.call_args_list))
        self.run.side_effect = subprocess.CalledProcessError(1, "probe")
        with self.assertRaises(RuntimeError):
            gpu.fastest(self.base, [1, 0])

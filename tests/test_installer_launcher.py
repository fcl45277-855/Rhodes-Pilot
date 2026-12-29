"""Exercise the installer without launching MuMu, making network calls or creating a Tk window."""
from pathlib import Path
import queue
import tempfile
import unittest
from unittest import mock

from installer import first_run as launcher
import setup_local


class InstallerTests(unittest.TestCase):
    def test_single_instance(self):
        self.assertEqual(launcher.selected_instance([{"index": 0}], {}, "exe"), "0")
        with self.assertRaises(ValueError):
            launcher.selected_instance([], {}, "exe")

    def test_no_guess_on_multi_instance(self):
        items = [{"index": 1}, {"index": 2}]
        decide = launcher.selected_instance
        saved = {"index": "2", "MUMU_MANAGER": "exe"}
        self.assertIsNone(decide(items, {}, "exe"))
        self.assertEqual(decide(items, saved, "exe"), "2")
        self.assertIsNone(decide(items, saved, "exe", repair=True))
        self.assertIsNone(decide(items, saved, "different"))
        self.assertIsNone(decide(items, dict(saved, index="3"), "exe"))

    def test_mcp_uses_standalone(self):
        import tomllib
        with tempfile.TemporaryDirectory(prefix="安装 测试 ") as tmp:
            directory = Path(tmp)
            executable = directory / "runtime/python.exe"
            with mock.patch.object(setup_local, "LOCAL", directory):
                setup_local.write_mcp_config(executable)
            config = launcher.rhodes.read(directory / "mcp-client.json")["mcpServers"]["rhodes"]
            other = tomllib.loads((directory / "codex-mcp.toml").read_text("utf8"))["mcp_servers"]["rhodes"]
            self.assertEqual(config["command"], str(executable))
            self.assertEqual(config["command"], other["command"])
            self.assertEqual(config["args"], other["args"])
            self.assertIn("-s", config["args"])

    @mock.patch.object(launcher, "start_desktop")
    @mock.patch.object(launcher.maa_bundle, "prepare")
    @mock.patch.object(launcher, "write_mcp_config")
    @mock.patch.object(launcher, "locate", return_value=None)
    def test_no_mumu_still_writes_mcp(self, locate, mcp, prepare, desktop):
        obj = launcher.Launcher.__new__(launcher.Launcher)
        obj.events = queue.Queue()
        obj.manager = None
        obj.worker()
        self.assertEqual(obj.events.get_nowait()[0], "error")
        mcp.assert_called_once_with(launcher.PY)
        prepare.assert_not_called()
        desktop.assert_not_called()

    @mock.patch.object(launcher.rhodes, "save")
    @mock.patch.object(launcher.subprocess, "run")
    def test_persist_only_after_diagnostics(self, run, save):
        with tempfile.TemporaryDirectory(prefix="模拟 设备 ") as tmp:
            folder = Path(tmp)
            (folder / "adb.exe").touch()
            env = {"MAA_DATA_DIR": str(folder)}
            args = (folder / "MuMuManager.exe", "3", env, lambda msg: None)
            run.return_value = mock.Mock(returncode=1, stderr="offline")
            with mock.patch.object(launcher, "LOCAL", folder), self.assertRaises(RuntimeError):
                launcher.configure(*args)
            save.assert_not_called()
            run.return_value = mock.Mock(returncode=0)
            launcher.configure(*args)
            self.assertEqual(save.call_args.args[1]["index"], "3")
            cmd = run.call_args.args[0]
            self.assertIn("--doctor", cmd)
            self.assertIn(folder / "adb.exe", cmd)
            self.assertEqual(cmd[cmd.index("--index") + 1], "3")
            self.assertNotIn("run", cmd)

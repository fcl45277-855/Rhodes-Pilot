import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import harness
import rhodes


class WorkflowTest(unittest.TestCase):
    def test_daily_subset(self):
        items = rhodes.read(rhodes.ROOT / "tasks/daily.json")["tasks"]
        rhodes.daily_subset({"tasks": [items[1],items[-1]]})
        for subset in ([], [items[-1],items[1]], [items[1]] * 2, [{"type":"Fight"}]):
            with self.assertRaises(ValueError):
                rhodes.daily_subset({"tasks": subset})

    def test_stage_is_exact(self):
        from maa_agent.runner import stage_matches
        self.assertTrue(stage_matches("UR-EX-1", ["关卡 UR-EX-1"]))
        self.assertFalse(stage_matches("UR-EX-1", ["UR-EX-10"]))
        self.assertFalse(stage_matches("EX-1", ["UR-EX-1"]))
        self.assertFalse(stage_matches(" ", ["UR-EX-1"]))

    def setUp(self):
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.root = Path(store.name)
        self.spec = {"steps": [{"action":"goto 终端", "before":"scene=home", "expect":"scene=terminal"}]}
        self.calls = []
        self.screen = "# scene=home"

    def api(self, command):
        self.calls.append(command)
        if command == "see":
            return self.screen
        raise ConnectionResetError("lost response after possible input")

    def workflow(self, resume=None, address="device"):
        with patch.object(harness, "device_lock", contextlib.nullcontext), contextlib.redirect_stdout(io.StringIO()):
            return harness.run(self.spec, api=self.api, save=rhodes.save, folder=self.root,
                               address=address, resume=resume)

    def test_uncertain_never_repeats(self):
        with self.assertRaises(ConnectionResetError):
            self.workflow()
        job = next(self.root.iterdir()).name
        self.assertEqual(self.workflow(job), 2)
        self.screen = "# scene=terminal"
        self.assertEqual(self.workflow(job), 0)
        self.assertEqual(self.workflow(job), 0)
        self.assertEqual(self.calls.count("goto 终端"), 1)
        self.assertEqual(rhodes.read(self.root / job / "status.json")["status"], "completed")

    def test_wrong_page_and_changed_device(self):
        self.screen = "# scene=base"
        self.assertEqual(self.workflow(), 2)
        self.assertEqual(self.calls, ["see"])
        job = next(self.root.iterdir()).name
        with self.assertRaises(ValueError):
            self.workflow(job, "another")
        self.spec["steps"][0]["action"] = "tap 终端"
        with self.assertRaises(ValueError):
            self.workflow(job)

    def test_unknown_page_blocks_even_loose_precondition(self):
        self.spec["steps"][0]["before"] = ".+"
        self.screen = "# scene=unknown"
        self.assertEqual(self.workflow(), 2)
        self.assertEqual(self.calls, ["see"])

    def test_reject_unsafe_script(self):
        for action in ("adb shell", "see; tap 1,2", "tap\nback", "", "stop"):
            self.spec["steps"][0]["action"] = action
            with self.assertRaises(ValueError):
                harness.validate(self.spec)

    def test_offline_map_paths(self):
        for file, ap in (("map1", 8), ("map6", 2)):
            raw = subprocess.check_output([sys.executable, "-B", "-X", "utf8", "rhodes.py", "plan", "--json",
                  "--file", "examples/" + file + ".txt", "--squad", "文明开化分队", "--operator", "塔露拉:2"],
                  cwd=rhodes.ROOT)
            data = json.loads(raw)
            route = data["route"]
            self.assertEqual(data["ap"], ap)
            self.assertTrue(route["legs"])
            self.assertEqual(route["ap_used"] + route["ap_left"], ap)
            self.assertGreaterEqual(route["ap_left"], 0)

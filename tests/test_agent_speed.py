"""Offline timing contracts. Never inspect a real device or claim a game decision."""
import asyncio
from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from guide import _handoff, catalog, game_tools, search, session_state, turn_view


class SourceInvalidation(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows directory notifications")
    def test_real_notifications_for_nested_edits_and_renames(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes").mkdir()
            path = root / "notes" / "攻略.md"
            path.write_bytes(b"old")
            for change in (lambda: path.write_bytes(b"new"),
                           lambda: path.replace(path.with_suffix(".md.new")),
                           lambda: path.write_bytes(b"add"),
                           path.unlink):
                watch = _handoff.SourceWatch([(root, True)])
                try:
                    self.assertTrue(watch.unchanged())
                    change()
                    self.assertFalse(watch.unchanged())
                finally:
                    watch.close()
            self.assertFalse(_handoff.SourceWatch([(root / "missing", True)]).unchanged())

    @unittest.skipUnless(os.name == "nt", "Windows directory notifications")
    def test_only_clean_watch_and_matching_manifest_reuse_snapshot(self):
        search._forget_snapshot()
        self.addCleanup(search._forget_snapshot)
        with patch.object(_handoff, "SourceWatch") as watcher, patch.object(search, "_sources") as scan:
            watcher.return_value.unchanged.return_value = True
            scan.return_value = ("v1", "text-v1", "schema", {})
            def check(rebuild=False, key="v1"):
                return search._checked_sources(catalog, rebuild, key)
            check()
            check()
            self.assertEqual(scan.call_count, 1)
            check(key="other")
            check(rebuild=True)
            self.assertEqual(scan.call_count, 3)
            watcher.return_value.unchanged.return_value = False
            check()
            check()
            self.assertEqual(scan.call_count, 5)
            self.assertIsNone(search._snapshot)


class WorkerCLI(unittest.TestCase):
    def setUp(self):
        import agent_worker
        self.worker = agent_worker
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(agent_worker, "LOCAL", root))
        self.key = uuid4().hex
        self.folder = root / "mcp" / self.key
        self.folder.mkdir(parents=True)

    def test_outcome_and_argv(self):
        original = sys.argv
        args = ["plan", "--operator=塔露拉:2", "--file", "map data"]
        self.worker.save(self.folder / "request.json", args)
        def run(path, run_name):
            self.assertEqual(sys.argv, [path, *args])
            self.assertEqual(run_name, "__main__")
            raise SystemExit(2)
        with patch.object(self.worker.runpy, "run_path", side_effect=run):
            self.assertEqual(self.worker.main(self.key), 2)
        self.assertIs(sys.argv, original)
        self.assertEqual(self.worker.read(self.folder / "result.json"), dict(executor="inspect", exit_code=2))

    def test_worker_still_limits_commands(self):
        for args in (["invalid"], ["maa", "invalid"]):
            self.worker.save(self.folder / "request.json", args)
            with patch.object(self.worker.runpy, "run_path") as run, self.assertRaises(ValueError):
                self.worker.main(self.key)
            run.assert_not_called()


@unittest.skipUnless(find_spec("mcp"), "Optional MCP dependency")
class AgentHandoff(unittest.TestCase):
    def setUp(self):
        import agent_server
        self.agent = agent_server
        session = session_state.create("demo", "agent")
        self.state = {"flags": {session_state.KEY: session}, "run_id": "demo"}
        self.req = dict(waiting=True, mode="agent", id="abc", run_id="demo", task="招募",
                        session=session_state.public(session), state={"run": {"hope": 0}},
                        choices=[dict(id="A1", cost={"hope": 0})], tools={"game_recruit":["A1"]},
                        evidence=[dict(id=1, title="攻略", excerpt="测试")])

    def test_first_request_wakes_before_long_running_job_exits(self):
        process = Mock()
        process.wait.side_effect = subprocess.TimeoutExpired("worker", .05)
        with patch.object(self.agent, "read", return_value=self.state), \
             patch.object(game_tools, "available", return_value=self.req):
            turn = self.agent._first_turn(process, "old")
            self.assertEqual(turn, turn_view.compact(self.req))
            process.wait.assert_called_once_with(.05)

    def test_stale_foreign_and_unbound_jobs_never_forward_a_choice(self):
        for patch_req in (dict(id="old"), dict(run_id="another"), dict(preview_only=True),
                          dict(session={}), dict(waiting=False)):
            process = Mock()
            process.wait.side_effect = [subprocess.TimeoutExpired("worker", .05), 0]
            with patch.object(self.agent, "read", return_value=self.state), \
                 patch.object(game_tools, "available", return_value={**self.req, **patch_req}):
                self.assertIsNone(self.agent._first_turn(process, "old"))
        with patch.object(game_tools, "available", side_effect=ValueError("foreign host")):
            process = Mock()
            process.wait.side_effect = subprocess.TimeoutExpired("worker", .05)
            self.assertIsNone(self.agent._first_turn(process, None))

    def test_transport_minifies_without_dropping_decision_fields(self):
        with patch.object(game_tools, "available", return_value=self.req):
            expected = self.agent.game_actions()
            result = asyncio.run(self.agent.server.call_tool("game_actions", {}))
            text = result[0].text
            self.assertEqual(json.loads(text), expected)
            self.assertNotIn("\n", text)
            self.assertLess(len(text), len(json.dumps(expected, ensure_ascii=False, indent=2)))

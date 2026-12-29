"""Offline tests for the MAA task catalog, queue compiler and worker receipts."""
from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from maa_agent import queue, runner
from maa_agent.config import write_json
from maa_agent.daily_plan import build_daily


def task(kind, **params):
    return {"type": kind, "params": params}


def spec(*tasks):
    return {"tasks": list(tasks)}


class QueueCompiler(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.resources = self.root / "resource"
        self.enterContext(patch.object(queue, "ROOT", self.root))
        self.enterContext(patch.object(queue, "RUNTIME", self.root / "runtime"))

    def test_node_search_uses_local_resources_and_paginates_after_filtering(self):
        write_json(self.resources / "tasks.json",
                   {"AwardA": {}, "AwardB": {}, "Other": {}, "$schema": {}, "AwardInfo": "metadata"})
        folder = self.resources / "tasks" / "nested"
        folder.mkdir(parents=True)
        (folder / "more.json").write_text('{"AwardB": {}, "AwardC": {}}', encoding="utf-8-sig")
        (folder / "broken.json").write_text("{", encoding="utf-8")
        page = queue.catalog(self.resources, query="aWaRd", limit=2)
        self.assertEqual(page["task_names"], ["AwardA", "AwardB"])
        self.assertEqual(page["node_count"], 3)
        self.assertEqual(page["next_offset"], 2)
        last = queue.catalog(self.resources, query="award", offset=page["next_offset"], limit=2)
        self.assertEqual(last["task_names"], ["AwardC"])
        self.assertIsNone(last["next_offset"])
        self.assertNotIn("$schema", queue.catalog(self.resources)["task_names"])
        custom = spec(task("Custom", task_names=["AwardB", "AwardA"]), task("Custom", task_names=["AwardC"]))
        with patch.object(queue, "nodes", wraps=queue.nodes) as lookup:
            jobs = queue.compile_queue(custom, self.resources)["tasks"]
            lookup.assert_called_once_with(self.resources)
        self.assertEqual(jobs[0]["params"]["task_names"], ["AwardB", "AwardA"])
        for names in ([], "AwardA", ["AwardB", "Missing"], ["AwardInfo"]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                queue.compile_queue(spec(task("Custom", task_names=names)), self.resources)
        with self.assertRaises(ValueError):
            queue.compile_queue(custom)

    def test_catalog_without_setup_has_runnable_examples(self):
        result = queue.catalog()
        self.assertIn("setup", result)
        self.assertIn("base", result["daily_parts"])
        self.assertIn("Fight", result["queue"])
        self.assertIn("Copilot", result["operations"])
        queue.compile_queue(spec(*result["examples"]))
        for offset, limit in ((-1, 1), (0, 0), (0, 201)):
            with self.subTest(offset=offset, limit=limit), self.assertRaises(ValueError):
                queue.catalog(offset=offset, limit=limit)

    def test_compiles_complete_daily_without_mutating_user_input(self):
        daily = build_daily(stage="1-7", count=2, recruit_times=3)
        original = deepcopy(daily)
        compiled = queue.compile_queue(daily)
        self.assertEqual([t["type"] for t in compiled["tasks"]],
                         ["StartUp", "Infrast", "Recruit", "Fight", "Mall", "Award"])
        self.assertEqual(compiled["tasks"][2]["params"]["times"], 3)
        self.assertEqual(compiled["tasks"][3]["params"]["times"], 2)
        self.assertFalse(compiled["tasks"][2]["params"]["expedite"])
        compiled["tasks"][1]["params"]["facility"].clear()
        self.assertEqual(daily, original)

    def test_explicit_close_last_and_bounded_defaults(self):
        raw = spec({"type": "StartUp"}, task("Fight", stage="CE-6"), task("Mall"),
                   task("Roguelike", theme="Phantom"), task("CloseDown"))
        start, fight, mall, rogue, close = queue.compile_queue(raw)["tasks"]
        self.assertEqual(start["params"]["client_type"], "Official")
        self.assertTrue(start["params"]["start_game_enabled"])
        self.assertEqual(close["params"]["client_type"], "Official")
        self.assertEqual(fight["params"]["times"], 1)
        self.assertEqual(fight["params"]["series"], 1)
        self.assertEqual(rogue["params"]["starts_count"], 1)
        for key in ("stone", "medicine", "expiring_medicine"):
            self.assertEqual(fight["params"][key], 0)
        self.assertFalse(mall["params"]["credit_fight"])
        self.assertFalse(mall["params"]["shopping"])
        self.assertNotIn("params", raw["tasks"][0])
        with self.assertRaises(ValueError):
            queue.compile_queue(spec(task("CloseDown"), task("Award")))

    def test_queue_rejects_unknown_or_incomplete_jobs(self):
        for invalid in (
            None, [], {}, spec(), {"tasks": {}}, dict(spec(task("Award")), profile="other"),
            spec(None), spec({"type": "Award", "extra": 1}), spec({"type": "Mall", "params": []}),
            spec(task("Unlisted")), spec(task("Copilot")), spec(task("SingleStep")),
            spec(dict(task("Award"), name="a]\n[other")), spec(task("Award", enable=False)),
            spec(task("Fight", stage=" ")), spec(task("Roguelike")), spec(task("Infrast", facility=[])),
            spec(task("Recruit", select=[3])), spec(task("Recruit", select=[True], confirm=[3])),
            spec(task("Recruit", select=[3], confirm=[7])), spec(task("Mall", cost=float("nan"))),
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                queue.compile_queue(invalid)
        for value in (0, -1, True, "1", 2**31):
            with self.subTest(value=value), self.assertRaises(ValueError):
                queue.compile_queue(spec(task("Fight", stage="1-7", times=value)))
            with self.subTest(value=value), self.assertRaises(ValueError):
                queue.compile_queue(spec(task("Roguelike", theme="Phantom", starts_count=value)))

    def test_does_not_enable_account_changes_refills_external_reporting_or_expedites(self):
        for key in ("account_name", "adb_path", "command", "shell", "script", "list", "stone", "medicine",
                    "expiring_medicine", "report_to_penguin", "report_to_yituliu", "expedite",
                    "use_sanity_potion", "invest_with_more_score"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                queue.compile_queue(spec(task("Fight", stage="1-7", **{key: 1})))

    def test_local_file_type_and_project_boundary(self):
        project = self.root / "project"
        data = project / "作业" / "plan.json"
        write_json(data, {})
        write_json(self.root / "outside.json", {})
        video = project / "video.mp4"
        video.touch()
        with patch.object(queue, "ROOT", project):
            for kind, extra in (("SSSCopilot", {}), ("ParadoxCopilot", {}),
                                ("Infrast", {"mode": 10000, "facility": ["Trade"]})):
                entry, = queue.compile_queue(spec(task(kind, filename="作业/plan.json", **extra)))["tasks"]
                self.assertEqual(entry["params"]["filename"], str(data))
            item, = queue.compile_queue(spec(task("VideoRecognition", filename="video.mp4")))["tasks"]
            self.assertEqual(item["params"]["filename"], str(video))
            for filename in ("../outside.json", str(data), "missing.json", "video.mp4", None):
                with self.subTest(filename=filename), self.assertRaises(ValueError):
                    queue.compile_queue(spec(task("SSSCopilot", filename=filename)))
            with self.assertRaises(ValueError):
                queue.compile_queue(spec(task("VideoRecognition", filename="作业/plan.json")))
            with self.assertRaises(ValueError):
                queue.compile_queue(spec(task("Award", filename="作业/plan.json")))

    def test_dry_run_keeps_device_binding_and_removes_preflight_file(self):
        settings = Mock(cli=Path("test cli"), profile="test-profile", device="offline")
        settings.cli_environment.return_value = {"MAA_CONFIG_DIR": "offline"}
        compiled = queue.compile_queue(spec(task("Award", mail=True)))
        paths = []

        def check(argv, **kwargs):
            self.assertEqual(argv[:2], [str(settings.cli), "run"])
            self.assertIn("--batch", argv)
            self.assertIn("--dry-run", argv)
            self.assertEqual(argv[argv.index("-p") + 1], settings.profile)
            self.assertEqual(argv[argv.index("-a") + 1], settings.device)
            self.assertFalse(kwargs.get("shell"))
            self.assertEqual(kwargs["env"], settings.cli_environment.return_value)
            path = Path(argv[2])
            paths.append(path)
            self.assertTrue(path.is_relative_to(queue.RUNTIME))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), compiled)
            return CompletedProcess(argv, 0 if len(paths) == 1 else 2, "", "bad task")

        with patch.object(queue.subprocess, "run", side_effect=check):
            preview = queue.dry_run(settings, compiled)
            self.assertTrue(preview["preview_only"])
            self.assertTrue(preview["maa_cli_parsed"])
            self.assertEqual(preview["tasks"], compiled["tasks"])
            with self.assertRaisesRegex(ValueError, "bad task"):
                queue.dry_run(settings, compiled)
        self.assertEqual(len(paths), 2)
        self.assertFalse(any(path.exists() for path in paths))

    def test_summary_uses_last_block_and_preserves_partial_failures(self):
        out = ("[INFO] startup\nSummary\n[过期任务] Completed\nSummary\r\n"
               "---------\r\n[2026-01-01 00:00:00] debug\r\n"
               "[访问好友] Completed  \r\n[基建换班] Failed\r\n[领奖] Unstarted\r\n")
        self.assertEqual(queue.summary(out), [
            {"name": "访问好友", "status": "Completed"},
            {"name": "基建换班", "status": "Failed"},
            {"name": "领奖", "status": "Unstarted"},
        ])
        self.assertEqual(queue.summary(""), [])
        self.assertEqual(queue.summary("[INFO] partial output without a summary\n[领奖] running"), [])


class QueueWorker(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(runner, "RUNTIME", Path(temp)))
        self.enterContext(patch.object(runner.Settings, "load"))
        self.enterContext(patch.object(runner, "device_lock", return_value=nullcontext()))
        self.observe = self.enterContext(patch("maa_agent.vision.Vision")).return_value.observe
        self.execute = self.enterContext(patch.object(runner, "execute"))

    def run_queue(self, *frames, close=False, executor="completed"):
        run_id = "abc"
        folder = runner.run_folder(run_id)
        tasks = [dict(task("Award"), name="领奖")]
        if close:
            tasks.append(dict(task("CloseDown"), name="退出"))
        plan = queue.compile_queue(spec(*tasks))
        request = {"context": {"kind": "queue", "tasks": [item["name"] for item in tasks]},
                   "task": plan, "timeout": 60}
        write_json(folder / "request.json", request)
        self.observe.side_effect = frames

        def execute(settings, job, path, timeout):
            self.assertEqual(job, plan)
            self.assertEqual(timeout, 60)
            self.assertEqual(path, folder)
            self.assertTrue(runner.poll(run_id)["preflight_passed"])
            status = "Completed" if executor == "completed" else "Failed"
            log = f"Summary\n-----\n[领奖] {status}\n" + ("[退出] Completed\n" if close else "")
            (folder / "cli.log").write_text(log, encoding="utf-8")
            return {"executor": executor, "game_result": "unknown", "exit_code": int(executor != "completed")}

        self.execute.side_effect = execute
        runner.worker(run_id)
        return runner.poll(run_id)

    def test_active_battle_exploration_and_account_prompt_stop_before_execution(self):
        for state, text in (("in_battle", ""), ("formation", ""), ("unknown", "目标\n生 命"),
                            ("unknown", "继续战斗"), ("unknown", "输入 验证码"), ("unknown", "用户协议")):
            with self.subTest(state=state, text=text):
                result = self.run_queue({"state": state, "recognized_text": text})
                self.assertFalse(result["preflight_passed"])
                self.assertEqual(result["executor"], "error")
                self.assertEqual(result["game_result"], "unknown")
                self.execute.assert_not_called()

    def test_success_records_summary_and_screen_without_claiming_game_success(self):
        before, after = {"state": "home"}, {"state": "settlement", "stars": 3}
        result = self.run_queue(before, after)
        self.execute.assert_called_once()
        self.assertEqual(result["before"], before)
        self.assertEqual(result["after"], after)
        self.assertTrue(result["preflight_passed"])
        self.assertEqual(result["executor"], "completed")
        self.assertEqual(result["game_result"], "unknown")
        self.assertEqual(result["next"], "review_task_summary_and_screen")
        self.assertEqual(result["task_summary"], [{"name": "领奖", "status": "Completed"}])

    def test_close_does_not_observe_closed_game(self):
        result = self.run_queue({"state": "home"}, close=True)
        self.observe.assert_called_once()
        self.assertNotIn("after", result)
        self.assertEqual(result["task_summary"][-1], {"name": "退出", "status": "Completed"})

    def test_failed_post_observation_preserves_executor_outcome(self):
        result = self.run_queue({"state": "home"}, RuntimeError("offline"), executor="failed")
        self.assertEqual(result["executor"], "failed")
        self.assertEqual(result["observation_error"], "offline")
        self.assertEqual(result["task_summary"], [{"name": "领奖", "status": "Failed"}])
        self.assertEqual(result["game_result"], "unknown")
        self.execute.assert_called_once()

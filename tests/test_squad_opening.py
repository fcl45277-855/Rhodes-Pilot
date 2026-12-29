"""The desktop opening bridge with fake observations and a disposable run state."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, call, patch

with patch.object(sys, "path", list(sys.path)):
    from blackflow.desktop_app import session
    from bfpilot import parse, state, types as T


class PausedInstance(TestCase):
    def test_only_matches_this_adb_port_and_latest_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "nx_main" / "MuMuManager.exe"
            vms = [dict(adb_port=22001,is_process_started=True,index=2,android_version="15.0")]
            self.assertIsNone(session.mumu_logs(exe,vms,"127.0.0.1:22002"))
            logs = session.mumu_logs(exe,vms,"127.0.0.1:22001")
            logs.mkdir(parents=True)
            status = logs / "vboxmanager.log"
            status.write_bytes(b"(VboxMachine::GetState)<79> # return = Paused\n")
            (logs/"shell.log").write_bytes(b"VERR_VD_DISKFULL")
            self.assertIn("磁盘空间不足",session.pause_reason(logs))
            with status.open("ab") as f:
                f.write(b"(VboxMachine::GetState)<79> # return = Running\n")
            self.assertFalse(session.pause_reason(logs))


def cards(step="选择分队", name="地质调查分队"):
    return T.Page(T.PageKind.CARDS, payload=T.CardsPage(step, [T.CardOption(name)]))


def hub():
    return parse.classify(parse.parse_see(
        "# scene=rogue_main texts=2\n# info: 主题=沉沦者的黑流树海 | 有未完成的探索(停在 浅文明之地)"
        " | 继续探索@1093,611 | 放弃本次探索@799,611"))


class SquadOpening(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.path = str(self.folder / "run_state.json")
        old = T.RunState(run_id="previous", floor=5, squad_name="文明开化分队", difficulty=12,
                         flags=dict(squad_override="文明开化分队", difficulty_target=12, strong_team=True,
                                    _model_session={"id": "previous"}), battles=[{"floor": 5}])
        state.save_state(old, self.path)
        self.settings = dict(session.DEFAULTS, squad="地质调查分队", ending="II", difficulty="13")
        self.client = Mock()
        self.client.run.return_value.ok = True
        self.invoke = Mock(return_value=0)

    def drive(self, *pages):
        nav = Mock()
        nav.observe_page.side_effect = pages
        with patch.dict(sys.modules, home_nav=nav), patch.object(T, "LIVE_STATE_PATH", self.path):
            return session.drive_session(self.client, self.settings, self.folder, "start", Mock(), self.invoke)

    def test_only_identifiable_squad_selection_replaces_a_run(self):
        before = Path(self.path).read_bytes()
        for page in (T.Page(T.PageKind.MAP), cards("选择支援"), cards(name="未识别")):
            self.assertFalse(session.adopt_squad_opening(page, self.settings, self.path))
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_start_on_cards_resets_previous_battle_once(self):
        self.assertEqual(self.drive(cards()), 0)
        self.client.run.assert_not_called()
        fresh = state.load_state(self.path, mode="live")
        self.assertNotEqual(fresh.run_id, "previous")
        self.assertEqual(fresh.flags["_opening_fresh"], fresh.run_id)
        self.assertIsNone(fresh.floor)
        self.assertIsNone(fresh.squad_name)
        self.assertEqual(fresh.battles, [])
        self.assertEqual((fresh.target_ending, fresh.difficulty, fresh.flags["difficulty_target"]), ("II", 13, 13))
        self.assertTrue({"squad_override", "_model_session", "strong_team"}.isdisjoint(fresh.flags))
        fresh.flags["_model_session"] = {"id": "new"}
        state.save_state(fresh, self.path)
        before = Path(self.path).read_bytes()
        self.assertFalse(session.adopt_squad_opening(cards(), self.settings, self.path))
        self.assertEqual(Path(self.path).read_bytes(), before)

    def test_continue_then_select_squad_without_starting_another_exploration(self):
        self.assertEqual(self.drive(hub(), T.Page(T.PageKind.UNKNOWN), cards()), 0)
        self.assertEqual(self.client.run.call_args_list,
                         [call("expect 继续探索; tap 1093,611; ready 5"), call("ready 2")])
        run, post = [entry.args[0] for entry in self.invoke.call_args_list]
        self.assertIn("run", run)
        self.assertNotIn("--new-run", run)
        self.assertEqual(run[run.index("--squad") + 1], "地质调查分队")
        self.assertEqual(run[run.index("--ending") + 1], "II")
        self.assertIn("postrun", post)
        self.assertEqual(state.load_state(self.path, mode="live").difficulty, 13)

    def test_never_continue_on_giveup_or_with_no_confirmed_action(self):
        overlap, unverified = hub(), hub()
        overlap.payload.giveup_xy = overlap.payload.continue_xy
        unverified.actions.clear()
        for page in (overlap, unverified):
            with self.assertRaisesRegex(RuntimeError, "未核对到继续探索"):
                self.drive(page)
        self.client.run.assert_not_called()
        self.invoke.assert_not_called()
        self.assertEqual(state.load_state(self.path, mode="live").run_id, "previous")

    def test_continue_only_can_be_the_previous_settlement(self):
        before = hub()
        before.payload.unfinished_at = "玻利瓦尔肤层"
        before.payload.giveup_xy = None
        summary = T.Page(T.PageKind.TRIVIAL, scene="rogue_summary", info=["本次探索结算页: 通过层数 0"])
        self.assertEqual(self.drive(before, summary), 0)
        self.client.run.assert_called_once_with("expect 继续探索; tap 1093,611; ready 5")
        args = self.invoke.call_args.args[0]
        self.assertIn("--new-run", args)
        self.assertEqual(args[args.index("--difficulty")+1], "13")
        self.assertEqual(args[args.index("--ending")+1], "II")

    def test_continue_only_keeps_real_run_and_never_retries_ambiguous_progress(self):
        before = hub()
        before.payload.unfinished_at = "玻利瓦尔肤层"
        before.payload.giveup_xy = None
        self.assertEqual(self.drive(before, T.Page(T.PageKind.MAP)), 0)
        self.assertNotIn("--new-run", self.invoke.call_args_list[0].args[0])
        self.client.run.reset_mock()
        self.invoke.reset_mock()
        with self.assertRaisesRegex(RuntimeError, "未重复点击"):
            self.drive(before, *([before]*5))
        self.assertEqual(sum("tap" in x.args[0] for x in self.client.run.call_args_list), 1)
        self.invoke.assert_not_called()

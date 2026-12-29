"""First-floor emergency 急不可耐. All transport, HUD readings and taps are offline doubles."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bfpilot import autoreplay as ar, battleflow as bf, policy_common, types as T


class EmergencyReplay(unittest.TestCase):
    def setUp(self):
        self.stage = "急不可耐"
        self.team = ("机械师", "卡达", "褐果")
        self.state = T.RunState(floor=1, life=6, squad=[T.OperatorEntry(n, promoted=False) for n in self.team])
        self.state.flags.update(battle_stage=self.stage, battle_stage_floor=1,
                                battle_emergency=True, battle_kind_text="紧急作战")
        self.page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=[T.Member(n, level=l, xy=(270, y)) for n, l, y in zip(self.team, (80, 60, 60), (214, 339, 464))],
            start_xy=(1082, 667)))
        self.env = SimpleNamespace(state=self.state, pd=policy_common.PolicyData(), client=Mock(),
                                   last_page=self.page, mode="offline")
        self.settings = bf.BattleSettings(manual_battles_only=True, angelina_f1_auto=True)

    def candidates(self, variant="emergency"):
        bc = bf.battle_context(self.state, self.page)
        return ar.opening_candidates(self.env, self.page, bc, variant)[0]

    def replay(self, variant="emergency"):
        bc = bf.battle_context(self.state, self.page)
        rp, why = ar.match(self.env.pd, self.page, bc, variant, candidates=self.candidates(variant))
        self.assertIsNotNone(rp, why)
        return rp

    def test_confirmed_shield_drop_counts_as_battle_life_loss(self):
        runner = ar.Runner(self.env, self.replay())
        runner.set_map_life(4, 2)
        runner.state = Mock(side_effect=[dict(in_battle=True, life=x) for x in (6, 5, 6, 5, None, 5, 5)])
        for _ in range(6):
            runner.poll()
        self.assertEqual(runner.life0, 6)
        with self.assertRaisesRegex(ar._Abort, "6→5"):
            runner.poll()

    def test_stale_map_shield_does_not_pause_replay(self):
        runner = ar.Runner(self.env, self.replay())
        runner.set_map_life(4, 2)
        runner.state = Mock(return_value=dict(in_battle=True, life=4))
        runner.poll()
        runner.poll()
        self.assertEqual((runner.life0, runner.low_life), (4, 0))

    def test_only_three_e1_operators_and_three_summons(self):
        rp = self.replay()
        self.assertEqual(rp.required, list(self.team))
        self.assertEqual(rp.entry["plan_file"], ar.JIBU_EMERGENCY_PLAN)
        self.assertEqual(rp.plan["user_confirmed"]["stage_id"], "ro6_e_1_3")
        self.assertEqual([(s.tile, s.direction, s.min_dp) for s in rp.steps if s.kind == "deploy"],
                         [((3, 4), "右", 23), ((4, 3), "左", 21), ((3, 3), "左", 13),
                          ((1, 5), "上", 15), ((3, 3), "左", 13), ((3, 3), "右", 13)])
        self.assertEqual([(s.n, s.kind, s.operator) for s in rp.steps if s.card == "结构性原理"],
                         [(3, "deploy", "机械师"), (4, "retreat", "机械师"),
                          (7, "deploy", "机械师"), (13, "deploy", "机械师")])
        self.assertTrue(rp.steps[-1].previous_summon_gone)
        self.assertEqual([(s.n, s.operator) for s in rp.steps if s.kind == "skill"],
                         [(6, "卡达"), (8, "卡达"), (9, "褐果"), (10, "褐果"), (12, "卡达")])
        self.assertEqual(rp.steps[10].kind, "stop_skill")
        self.assertEqual([s.trigger["time"] for s in rp.steps],
                         [3.5, 25, 37.9, 51.5, 57.5, 63.8, 129.4, 142.7, 151, 155.5, 186, 214, 227])
        for s in rp.steps:
            ar.replay_check(ar.ark_script(s))

    def test_missing_away_and_other_floors(self):
        for missing in self.team:
            self.state.squad = [T.OperatorEntry(n) for n in self.team if n != missing]
            self.state.squad.append(T.OperatorEntry("予愿安洁莉娜", source="initial"))
            self.assertFalse(self.candidates())
            self.state.squad.append(T.OperatorEntry(missing, away=True))
            self.assertFalse(self.candidates())
        self.state.squad = [T.OperatorEntry(n) for n in self.team]
        self.state.floor = self.state.flags["battle_stage_floor"] = 2
        self.assertFalse(self.candidates())

    def test_normal_playbook_separate_and_switch_off(self):
        self.settings.angelina_f1_auto = False
        with patch.object(ar, "_emit"), patch.object(bf, "can_wait") as can_wait:
            ar.maybe_replay(self.env, SimpleNamespace(message=""), self.settings)
            can_wait.assert_not_called()
        self.state.flags.update(battle_emergency=False, battle_kind_text="作战")
        self.assertFalse(self.candidates())
        self.assertEqual(self.replay("normal").entry["plan_file"], "急不可耐_20261204.json")
        self.assertIsNone(ar._playbook(self.stage, "emergency", "急不可耐_20261204.json"))

    def test_prepare_bench_and_switch_all_slots(self):
        full = self.page
        self.env.last_page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=full.payload.members[:1], start_xy=full.payload.start_xy))
        with patch.object(bf, "can_wait", return_value=True), patch.object(ar, "_emit"), \
             patch("bfpilot.replay_formation.prepare", return_value=(full, "")) as prepare, \
             patch("bfpilot.skillset.check_member", return_value="✓") as skill, \
             patch("bfpilot.engine.observe_and_classify", return_value=(None, full)), \
             patch.object(bf, "_save", side_effect=StopIteration):
            with self.assertRaises(StopIteration):
                ar.maybe_replay(self.env, SimpleNamespace(message=""), self.settings)
        self.assertEqual(prepare.call_args.args[2], self.team)
        self.assertEqual([(c.args[1], c.kwargs["required_slot"]) for c in skill.call_args_list],
                         [("机械师", 1), ("卡达", 2), ("褐果", 1)])

    def test_no_upper_or_lower_box_or_unknown(self):
        checks = [c for c in ar.stage_feature_checks(self.env.pd, self.stage)
                  if ar.JIBU_EMERGENCY_PLAN in c["for_plans"]]
        self.assertEqual(len(checks), 1)
        self.assertTrue(ar.floor_one_probes_ready(self.stage, checks))
        self.assertFalse(ar.floor_one_probes_ready(self.stage, [dict(checks[0], first_floor_upper_box=["bad"])]))
        self.env.client.post.return_value = "shot mock.jpg"
        for row in ([0, 0, 0], [66.63, 0, 0], [0, 68.87, 0], [0, 66.84, 0], [65, 66, 0], [0, 0, 6], [], [None, 0, 0]):
            rec = dict(stage=self.stage, variant="emergency", plan=ar.JIBU_EMERGENCY_PLAN)
            with patch("subprocess.run", return_value=SimpleNamespace(stdout=json.dumps([row]))):
                _, _, unsure = ar.probe_features(self.env, checks, sleep=lambda _: None, receipt=rec)
            self.assertEqual(not unsure, row == [0, 0, 0])
            self.assertEqual(rec.get("verified_layout") == "empty", not unsure)

    def test_wrong_or_premature_hud_cannot_start(self):
        for kills, dp in (("0/15", 21), ("0/16", 20), (None, 22), ("1/16", 24)):
            hud = dict(in_battle=True, stage=self.stage, kills=kills, cost=dp)
            with patch.object(bf, "can_wait", return_value=True), patch.object(ar, "_emit"), \
                 patch.object(bf, "_save"), patch.object(ar, "_enter_battle", return_value=None), \
                 patch.object(ar, "opening_skills", return_value=(self.page, "")), \
                 patch.object(ar.Runner, "poll", return_value=hud), patch.object(ar.Runner, "pause"), \
                 patch.object(ar.Runner, "timeline") as timeline:
                result = ar.maybe_replay(self.env, SimpleNamespace(message=""), self.settings, sleep=lambda _: None)
                self.assertEqual(result.kind, "autoreplay_handover")
                timeline.assert_not_called()

    def test_record_only_when_feature_stops_before_a_command(self):
        hud = dict(in_battle=True, stage=self.stage, kills="0/16", cost=21)
        with patch.object(bf, "can_wait", return_value=True), patch.object(ar, "_emit"), \
             patch.object(bf, "_save"), patch.object(ar, "_enter_battle", return_value=None), \
             patch.object(ar, "opening_skills", return_value=(self.page, "")), \
             patch.object(ar.Runner, "poll", return_value=hud), patch.object(ar.Runner, "pause"), \
             patch.object(ar.Runner, "timeline") as timeline, \
             patch.object(ar, "probe_features", return_value=(set(), [], ["箱位"])):
            result = ar.maybe_replay(self.env, SimpleNamespace(message=""), self.settings, sleep=lambda _: None)
            self.assertEqual(result.kind, ar.FEATURE_HANDOVER)
            timeline.assert_not_called()
        for kind, count in ((ar.FEATURE_HANDOVER, 1), ("autoreplay_handover", 0)):
            with patch.object(ar, "maybe_replay", return_value=bf.WaitResult(kind)), \
                 patch.object(bf, "_save"), patch.object(bf, "_emit"), patch.object(bf, "after_battle"), \
                 patch.object(bf, "on_handover", return_value=(None, "")) as start, \
                 patch.object(bf, "wait_battle", return_value=bf.WaitResult("ended")), \
                 patch.object(bf, "can_wait", return_value=True):
                bf.through_battle(self.env, SimpleNamespace(message=""), self.settings)
                self.assertEqual(start.call_count, count)

    def test_simulated_all_thirteen_commands(self):
        rp = self.replay()
        runner = ar.Runner(self.env, rp, sleep=lambda _: None)
        self.state.flags["auto_replay_last"] = dict(plan=ar.JIBU_EMERGENCY_PLAN, variant="emergency",
                                                    verified_layout="empty")
        runner.poll = Mock(return_value={"clock": {"t": 0}})
        runner._speed = Mock()
        runner.state = Mock(return_value=dict(in_battle=True, units=[dict(r=3, c=4)]))
        def trigger(step):
            runner.last = dict(stage=self.stage, in_battle=True, kills="13/16", cost=99,
                               bar=[dict(name=step.card, cost=step.min_dp, state="可放")])
            return step.trigger["time"]
        runner.wait_trigger = trigger
        runner.first_step_now = Mock(return_value=False)
        self.env.client.post_replay.side_effect = lambda cmd, **kw: (
            "已部署 ✓" if cmd.startswith("deployat") else "停技已核实 ✓" if "stop-" in cmd else
            "✓ 格子空了" if cmd.startswith("retreat") else "褐果 ✓ 目标格出现橙色技能条" if "1,5" in cmd else "ok ✓")
        with patch.object(ar, "_emit"):
            runner.timeline()
        self.assertEqual(len(runner.done), 13)
        cmds = [c.args[0] for c in self.env.client.post_replay.call_args_list]
        self.assertEqual(len(cmds), 13)
        self.assertEqual(cmds[3], "retreat 3,3")
        self.assertEqual(cmds[8:11], ["skillat 2:31.0 1,5 max=60", "skillat 2:35.5 1,5 max=60",
                                      "skill stop-mechanist-1of3"])

    def test_unconfirmed_charge_or_retreat_does_not_count(self):
        rp = self.replay()
        runner = ar.Runner(self.env, rp, sleep=lambda _: None)
        for response in ("FAIL 技能正在放", "FAIL 已点一次，未核实充能消耗", "ok", ""):
            runner.send = Mock(return_value=response)
            with self.assertRaises(ar._Abort):
                runner.do_skill(rp.steps[9])
            runner.send.assert_called_once()
        runner.send = Mock(return_value="⚠ 格子上还有单位")
        with self.assertRaises(ar._Abort):
            runner.do_retreat(rp.steps[3])
        runner.send.assert_called_once()

    def test_no_forced_deploy_and_no_blind_stop(self):
        rp = self.replay()
        runner = ar.Runner(self.env, rp, sleep=lambda _: None)
        runner.send = Mock()
        for step in rp.steps:
            if step.kind == "deploy":
                runner.last = dict(in_battle=True, cost=step.min_dp - 1, paused=True,
                                   bar=[dict(name=step.card, cost=step.min_dp, state="可放")])
                with self.assertRaises(ar._Abort):
                    runner.do_deploy(step, 0)
        runner.last = dict(in_battle=True, cost=99, bar=[dict(token="结构性原理", cost=13, state="可放")])
        runner.state = Mock(return_value=dict(in_battle=True, units=[dict(r=3, c=3)]))
        with self.assertRaises(ar._Abort):
            runner.do_deploy(rp.steps[-1], 227)
        self.state.flags["auto_replay_last"] = dict(plan=ar.JIBU_EMERGENCY_PLAN, variant="emergency",
                                                    verified_layout="empty")
        runner.last = dict(stage=self.stage, in_battle=True, kills="12/16")
        with self.assertRaises(ar._Abort):
            runner.do_stop_skill(rp.steps[10])
        runner.send.assert_not_called()
        runner.last["kills"] = "13/16"
        runner.send.return_value = "ok"
        with self.assertRaises(ar._Abort):
            runner.do_stop_skill(rp.steps[10])
        runner.send.assert_called_once()
        with self.assertRaises(ar.ReplayRefused):
            ar.replay_check("skill stop-mechanist-2of3")


class StopSkill(unittest.TestCase):
    def test_requires_identity_skill_stop_last_round_and_confirmation(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[3] / "recognition/scripts"), *sys.path]):
            import arkbattle as battle
        for change in ({}, {"name": "卡达"}, {"sp": "2/3"}, {"state": "ready"}, {"title": "未知"},
                       {"button": "READY"}, {"kills": "13/15"}, {"after": ("技能中", 27)}):
            panel = dict(name=change.get("name", "机械师"),
                         skill=dict(state=change.get("state", "running"), sp=change.get("sp", "1/3"), xy=(854, 473)))
            e = SimpleNamespace(adb_tap=Mock(), cap=Mock(),
                                ocr_line=Mock(side_effect=[change.get("kills", "13/16"), change.get("title", "聚类分析"),
                                                           change.get("button", "STOP")]))
            with self.subTest(change=change), patch.object(battle, "_stage_map", return_value=("急不可耐", {})), \
                 patch.object(battle, "_select"), patch.object(battle, "_close_panel"), \
                 patch.object(battle, "unit_panel", side_effect=[panel] + [None] * 8), \
                 patch.object(battle, "tile_xy", return_value=(593, 322)), \
                 patch.object(battle, "_tile_bars", return_value=dict(sp=change.get("after"))):
                r = SimpleNamespace(e=e, breathe=Mock())
                if change:
                    with self.assertRaises(battle.BattleFail):
                        battle.skill(r, ["stop-mechanist-1of3"])
                else:
                    self.assertIn("停技已核实 ✓", battle.skill(r, ["stop-mechanist-1of3"]))
                self.assertEqual(e.adb_tap.call_count, int(not change or "after" in change))

"""Offline first-floor 遗忘时间, two simultaneous random slots."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bfpilot import autoreplay as ar, battleflow as bf, types as T, policy_common


class YiwangLayout(unittest.TestCase):
    name = "遗忘时间_双箱_20261226.json"
    team = ("机械师", "卡达", "褐果")
    double = [[47.75, 60.39, 0], [0, 0, 0]]
    bare = [[0, 0, 0], [47, 60, 0]]

    def setUp(self):
        state = T.RunState(floor=1, life=4, shield=2, squad=[T.OperatorEntry(n) for n in self.team])
        state.flags.update(battle_stage="遗忘时间", battle_stage_floor=1, battle_emergency=False,
                           battle_kind_text="作战")
        self.page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=[T.Member(n, level=lv, xy=(270, y)) for n,lv,y in zip(self.team,(80,60,60),(210,340,465))],
            start_xy=(1081,667)))
        self.env = SimpleNamespace(pd=policy_common.PolicyData(), client=Mock(), state=state,
                                   mode="offline", last_page=self.page)
        self.checks = ar.stage_feature_checks(self.env.pd, "遗忘时间")
        self.env.client.post.return_value = "shot frame.jpg"

    def test_confirmed_steps(self):
        entry = next(e for e in ar.entries(self.env.pd) if e["plan_file"] == self.name)
        self.assertFalse(ar.approved(entry))
        rp, why = ar.build_replay(entry)
        self.assertIsNotNone(rp, why)
        self.assertEqual(rp.required, list(self.team))
        uc = rp.plan["user_confirmed"]
        self.assertEqual(uc["skills"], dict.fromkeys(self.team, 2))
        self.assertEqual(uc["elite"], dict.fromkeys(self.team, 1))
        self.assertEqual(uc["box_layout"], ar.YIWANG_DOUBLE)
        self.assertEqual([(s.tile,s.direction,s.min_dp) for s in rp.steps if s.kind=="deploy"],
                         [((5,2),"右",20), ((2,7),"左",10), ((1,6),"上",18),
                          ((1,7),"上",12), ((2,7),"左",10)])
        self.assertEqual([(s.n,s.operator) for s in rp.steps if s.card=="结构性原理"], [(2,"机械师"), (7,"机械师")])
        self.assertEqual([(s.n,s.operator) for s in rp.steps if s.kind=="skill"], [(3,"机械师"), (6,"卡达")])
        self.assertTrue(rp.steps[-1].previous_summon_gone)
        self.assertEqual([s.trigger["time"] for s in rp.steps], [10.8,20.7,41.4,46.8,54.5,81.9,90.9])
        for step in rp.steps:
            ar.replay_check(ar.ark_script(step))

    def test_single_frame_and_uncertain(self):
        for matrix, expected in [
            (self.bare, set()), (self.double, set(ar.YIWANG_SLOTS)),
            ([[49.5,61.95,0],[2.92,3.45,0]], set(ar.YIWANG_SLOTS)),
            ([[47,0,0],[0,61,0]], {"普通箱5,4"}), ([[0,61,0],[47,0,0]], {"普通箱3,7"}),
            ([[47,61,0],[7.1,0,0]], None), ([[47,61,5],[0,0,5]], None),
            ([[0,0,0],[0,0,0]], None), ([[0,0,0],[None,55,0]], None),
            ([[0,8,0],[48,60,0]], None), ([[0,0,0]], None), ([], None)
        ]:
            with self.subTest(matrix=matrix):
                self.assertEqual(ar._yiwang_layout(matrix), expected)
        rec = dict(stage="遗忘时间",variant="normal")
        with patch("subprocess.run", return_value=SimpleNamespace(stdout=json.dumps(self.double))) as compare:
            feats,_,unsure = ar.probe_features(self.env,self.checks,sleep=lambda _:None,receipt=rec)
        self.assertEqual(feats,set(ar.YIWANG_SLOTS))
        self.assertEqual(rec.get("verified_layout"),ar.YIWANG_DOUBLE)
        self.assertFalse(unsure)
        self.env.client.post.assert_called_once()
        compare.assert_called_once()
        self.assertFalse(ar.floor_one_probes_ready("遗忘时间",self.checks[:1]))

    def test_normal_and_emergency_are_independent(self):
        bc = bf.battle_context(self.env.state,self.page)
        cands,why = ar.opening_candidates(self.env,self.page,bc,"normal")
        rp,why = ar.match(self.env.pd,self.page,bc,"normal",features=frozenset(),candidates=cands)
        self.assertIsNotNone(rp,why)
        self.assertEqual(rp.entry["plan_file"],"遗忘时间_20261204.json")
        for features in (ar.YIWANG_SLOTS[:1],ar.YIWANG_SLOTS[1:],ar.YIWANG_SLOTS):
            self.assertIsNone(ar.match(self.env.pd,self.page,bc,"normal",
                                       features=frozenset(features),candidates=cands)[0])
        self.assertTrue(ar.manual_variant(self.env,"遗忘时间","emergency"))
        self.env.state.flags.update(battle_emergency=True,battle_kind_text="紧急作战")
        self.assertFalse(ar.opening_candidates(self.env,self.page,bf.battle_context(self.env.state,self.page),
                                               "emergency")[0])

    def test_only_empty_uses_original_after_hud_and_layout(self):
        settings = bf.BattleSettings(manual_battles_only=True,angelina_f1_auto=True)
        hud = dict(stage="遗忘时间",kills="0/18",cost=12,in_battle=True)
        with patch.object(bf,"can_wait",return_value=True), patch.object(bf,"_save"), \
             patch.object(ar,"_emit"), patch.object(ar,"_enter_battle",return_value=None), \
             patch.object(ar,"opening_skills",return_value=(self.page,"")), \
             patch.object(ar.Runner,"poll",side_effect=[dict(hud,cost=11),hud]), \
             patch.object(ar.Runner,"pause"), patch("subprocess.run",return_value=SimpleNamespace(
                 stdout=json.dumps(self.bare))), \
             patch.object(ar.Runner,"timeline",autospec=True,side_effect=ar._Abort("test stop")) as timeline:
            ar.maybe_replay(self.env,SimpleNamespace(message=""),settings,sleep=lambda _: None)
        timeline.assert_called_once()
        self.assertEqual(timeline.call_args.args[0].rp.entry["plan_file"],"遗忘时间_20261204.json")
        self.assertEqual(self.env.state.flags["auto_replay_last"]["verified_layout"],"empty")

    def test_missing_team_cannot_start(self):
        for name in self.team:
            self.env.state.squad = [T.OperatorEntry(n) for n in self.team if n != name]
            bc = bf.battle_context(self.env.state,self.page)
            self.assertFalse(ar.opening_candidates(self.env,self.page,bc,"normal")[0])
            self.env.state.squad.append(T.OperatorEntry(name,away=True))
            self.assertFalse(ar.opening_candidates(self.env,self.page,bc,"normal")[0])

    def test_only_authorized_layout_switches_after_open(self):
        settings = bf.BattleSettings(manual_battles_only=True,angelina_f1_auto=True)
        hud = dict(stage="遗忘时间",kills="0/18",cost=12,in_battle=True)
        for scores, expected in [(self.double,True), ([[47,0,0],[0,61,0]],False),
                                 ([[0,61,0],[47,0,0]],False), ([[48,60,0],[23,0,0]],False)]:
            with self.subTest(scores=scores), patch.object(bf,"can_wait",return_value=True), \
                 patch.object(bf,"_save"), patch.object(ar,"_emit"), \
                 patch.object(ar,"_enter_battle",return_value=None), \
                 patch.object(ar,"opening_skills",return_value=(self.page,"")), \
                 patch.object(ar.Runner,"poll",return_value=hud), patch.object(ar.Runner,"pause"), \
                 patch("subprocess.run",return_value=SimpleNamespace(stdout=json.dumps(scores))), \
                 patch.object(ar.Runner,"timeline",autospec=True,side_effect=ar._Abort("test stop")) as timeline:
                result=ar.maybe_replay(self.env,SimpleNamespace(message=""),settings,sleep=lambda _:None)
                self.assertEqual(timeline.called,expected,result.message)
                if expected:
                    self.assertEqual(timeline.call_args.args[0].rp.entry["plan_file"],self.name)
                    self.assertEqual(self.env.state.flags["auto_replay_last"]["plan"],self.name)

    def test_no_action_before_full_layout(self):
        settings = bf.BattleSettings(manual_battles_only=True,angelina_f1_auto=True)
        for scores, dp, kills in [([[47,62,0],[15,13,0]],12,"0/18"), (self.bare,11,"0/18"),
                                  (self.bare,12,"0/19"), ([[45,0,0],[12,62,0]],12,"0/18"), ([],12,"0/18")]:
            hud = dict(stage="遗忘时间",kills=kills,cost=dp,in_battle=True)
            with patch.object(bf,"can_wait",return_value=True), patch.object(bf,"_save"), \
                 patch.object(ar,"_emit"), patch.object(ar,"_enter_battle",return_value=None), \
                 patch.object(ar,"opening_skills",return_value=(self.page,"")), \
                 patch.object(ar.Runner,"poll",return_value=hud), patch.object(ar.Runner,"pause"), \
                 patch("subprocess.run",return_value=SimpleNamespace(stdout=json.dumps(scores))), \
                 patch.object(ar.Runner,"timeline") as timeline:
                ar.maybe_replay(self.env,SimpleNamespace(message=""),settings,sleep=lambda _:None)
                timeline.assert_not_called()

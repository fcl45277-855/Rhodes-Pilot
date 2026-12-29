"""Offline regression for the ordinary first-floor Mechanist / Click clear."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from bfpilot import autoreplay as ar, battleflow as bf, policy_common, types as T


class GuanshuiReplay(unittest.TestCase):
    def setUp(self):
        self.stage = "灌水贤者"
        self.team = ("机械师", "卡达")
        self.state = T.RunState(floor=1, life=6, squad=[T.OperatorEntry(n) for n in self.team])
        self.state.flags.update(battle_stage=self.stage, battle_stage_floor=1,
                                battle_emergency=False, battle_kind_text="作战")
        self.page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=[T.Member("机械师", level=80, xy=(273, 214)), T.Member("卡达", level=60, xy=(266, 339))],
            start_xy=(1082, 667)))
        self.env = SimpleNamespace(state=self.state, pd=policy_common.PolicyData(), client=Mock(),
                                   last_page=self.page, mode="offline")
        self.bc = bf.battle_context(self.state, self.page)
        self.settings = bf.BattleSettings(manual_battles_only=True, angelina_f1_auto=True)

    def candidates(self):
        return ar.opening_candidates(self.env, self.page, self.bc, "normal")[0]

    def replay(self):
        rp, why = ar.match(self.env.pd, self.page, self.bc, "normal", candidates=self.candidates())
        self.assertIsNotNone(rp, why)
        return rp

    def test_exact_team_and_sequence(self):
        rp = self.replay()
        self.assertEqual(rp.required, list(self.team))
        self.assertEqual(rp.plan["user_confirmed"]["skills"], dict.fromkeys(self.team, 2))
        self.assertEqual(len(rp.steps), 11)
        self.assertEqual([(s.tile, s.direction, s.min_dp) for s in rp.steps if s.kind == "deploy"],
                         [((3, 4), "左", 20), ((2, 3), "上", 18), ((3, 6), "左", 10),
                          ((4, 5), "左", 10), ((3, 5), "左", 10)])
        self.assertEqual([s.tile for s in rp.steps if s.kind == "retreat"], [(3, 6), (4, 5), (3, 5)])
        self.assertEqual([s.operator for s in rp.steps if s.kind == "skill"], ["机械师", "卡达", "卡达"])
        for step in rp.steps:
            ar.replay_check(ar.ark_script(step))

    def test_missing_or_away_cannot_start(self):
        for name in self.team:
            self.state.squad = [T.OperatorEntry(n) for n in self.team if n != name]
            self.assertFalse(self.candidates())
            self.state.squad.append(T.OperatorEntry(name, away=True))
            self.assertFalse(self.candidates())

    def test_old_plan_still_available_and_new_team_takes_priority(self):
        self.state.squad.append(T.OperatorEntry("予愿安洁莉娜", source="initial"))
        self.page.payload.members.append(T.Member("予愿安洁莉娜", xy=(260, 465)))
        self.assertEqual(self.replay().required, list(self.team))
        self.state.squad = self.state.squad[-1:]
        self.page.payload.members = self.page.payload.members[-1:]
        old = self.replay()
        self.assertEqual(old.entry["plan_file"], ar.OPENING_PLAN_FILES[self.stage])
        self.assertEqual(old.required, ["予愿安洁莉娜"])

    def test_prepare_recruited_bench_and_check_skills_before_start(self):
        full = self.page
        self.env.last_page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=full.payload.members[:1], start_xy=full.payload.start_xy))
        with patch.object(bf, "can_wait", return_value=True), patch.object(ar, "_emit"), \
             patch("bfpilot.replay_formation.prepare", return_value=(full, "")) as prepare, \
             patch("bfpilot.skillset.check_member", return_value="✓") as skill, \
             patch("bfpilot.engine.observe_and_classify", return_value=(None, full)), \
             patch.object(bf, "_save", side_effect=StopIteration), patch.object(bf, "_emit"):
            with self.assertRaises(StopIteration):
                ar.maybe_replay(self.env, SimpleNamespace(message=""), self.settings)
        self.assertEqual(prepare.call_args.args[2], self.team)
        self.assertEqual([(c.args[1], c.kwargs["required_slot"]) for c in skill.call_args_list],
                         [("机械师", 2), ("卡达", 2)])

    def test_variant_and_switch(self):
        for floor, enabled, emergency in [(1, False, False), (2, True, False), (1, True, True)]:
            self.state.floor = floor
            self.state.flags.update(battle_stage_floor=floor, battle_emergency=emergency,
                                    battle_kind_text="紧急作战" if emergency else "作战")
            self.settings.angelina_f1_auto = enabled
            with patch.object(ar, "_emit"), patch.object(bf, "can_wait") as can_wait:
                ar.maybe_replay(self.env, SimpleNamespace(message=""), self.settings)
                can_wait.assert_not_called()


    def test_pair_layout_requires_both_types_and_clear_middle(self):
        good = [[60, 68, 0, 0], [4, 6, 0, 0]]
        self.assertEqual(ar._guanshui_layout(good), ar.GUANSHUI_SLOTS)
        self.assertEqual(ar._guanshui_layout(good[::-1]), frozenset())
        for bad in ([[0,68,0,0],[60,4,0,0]], [[60,0,0,0],[3,64,0,0]],
                    [[60,68,30,0],[4,6,32,0]], [[60,68,0,0],[45,44,0,0]],
                    [[60,68,0,5],[4,6,0,5]], [[60,68,0,0],[12,5,0,0]],
                    [[60,68,0,0],[4,None,0,0]], [[0,0,0,0]]*2, []):
            self.assertIsNone(ar._guanshui_layout(bad))

    def test_three_person_only(self):
        rp = self.replay()
        receipt = dict(stage=self.stage, variant="normal", checked_skills=dict(ar.GUANSHUI_SKILLS),
                       plan=ar.GUANSHUI_EMPTY, verified_layout=ar.GUANSHUI_LAYOUT)
        def select():
            return ar._guanshui_candidate(self.env, self.page, rp, receipt, ar.GUANSHUI_SLOTS, None)
        self.assertIsNone(select())
        self.state.squad.append(T.OperatorEntry("褐果"))
        self.page.payload.members.append(T.Member("褐果", level=60, xy=(275,460)))
        pair = select()
        self.assertIsNotNone(pair)
        live, why = ar.match(self.env.pd, self.page, self.bc, "normal",
                             features=ar.GUANSHUI_SLOTS, candidates=[pair])
        self.assertIsNotNone(live, why)
        self.assertEqual(live.required, list(ar.GUANSHUI_SKILLS))
        self.assertEqual([s.min_dp for s in live.steps if s.kind=="deploy"], [20,10,18,10,12])
        self.assertEqual([(s.n, s.tile) for s in live.steps if s.kind=="retreat"], [(3,(3,6)),(8,(3,5))])
        self.assertEqual([s.n for s in live.steps if s.kind=="skill"], [4,6,10])
        self.assertEqual([s.n for s in live.steps if s.card=="结构性原理" and s.kind=="deploy"], [2,7])
        for step in live.steps:
            ar.replay_check(ar.ark_script(step))
        self.assertEqual(self.replay().entry["plan_file"], ar.GUANSHUI_EMPTY)
        for key, wrong in (("stage","遗忘时间"), ("variant","emergency"), ("plan","other"),
                           ("verified_layout","empty"), ("checked_skills",dict.fromkeys(self.team,2))):
            with patch.dict(receipt,{key:wrong}):
                self.assertIsNone(select())
        self.state.floor = 2
        self.assertIsNone(select())
        self.state.floor = 1
        self.state.squad[-1].away = True
        self.assertIsNone(select())
        self.state.squad[-1].away = False
        self.state.squad.append(T.OperatorEntry("梅"))
        self.assertIsNone(select())

    def test_pair_switch_after_skills_and_spawn(self):
        self.state.squad.append(T.OperatorEntry("褐果"))
        self.page.payload.members.append(T.Member("褐果", level=60, xy=(275,460)))
        self.env.client.post.return_value = "shot mock.jpg"
        intro = dict(stage=self.stage, in_battle=True, kills="0/16", cost=11)
        with patch.object(bf, "can_wait", return_value=True), patch.object(ar, "_emit"), \
             patch.object(bf,"_save"), patch.object(bf,"_emit"), patch.object(ar,"_enter_battle",return_value=None), \
             patch("bfpilot.skillset.check_member", return_value="✓") as skill, \
             patch("bfpilot.engine.observe_and_classify", return_value=(None, self.page)), \
             patch.object(ar.Runner,"poll",side_effect=[intro,dict(intro,cost=12)]) as poll, \
             patch("subprocess.run",return_value=SimpleNamespace(stdout="[[60,68,0,0],[4,6,0,0]]")), \
             patch.object(ar.Runner,"timeline",autospec=True,side_effect=KeyboardInterrupt) as start:
            with self.assertRaises(KeyboardInterrupt):
                ar.maybe_replay(self.env,SimpleNamespace(message=""),self.settings,sleep=lambda _:None)
        self.assertEqual([(c.args[1],c.kwargs["required_slot"]) for c in skill.call_args_list],
                         list(ar.GUANSHUI_SKILLS.items()))
        self.assertEqual(poll.call_count,2)
        self.assertEqual(start.call_args.args[0].rp.entry["plan_file"],ar.GUANSHUI_PLAN)

    def test_boxes_and_unknowns(self):
        checks = ar.stage_feature_checks(self.env.pd, self.stage)
        self.assertEqual({tuple(c["tile"]) for c in checks}, {(4, 7), (3, 7), (1, 3)})
        self.env.client.post.return_value = "shot mock.jpg"
        for mask in range(8):
            occupied = {tuple(c["xy"]) for i, c in enumerate(checks) if mask & (1 << i)}
            feats, _, unsure = ar.probe_features(self.env, checks, sleep=lambda _: None,
                probe=lambda shot, ref, xy: 20 if tuple(xy) in occupied else 0)
            self.assertFalse(unsure)
            rp, _ = ar.match(self.env.pd, self.page, self.bc, "normal", candidates=self.candidates(), features=feats)
            self.assertEqual(rp is not None, mask == 0)
        for diff in (None, 8):
            _, _, unsure = ar.probe_features(self.env, checks, sleep=lambda _: None,
                probe=lambda shot, ref, xy: 0 if xy == checks[0]["control_xy"] else diff)
            self.assertEqual(len(unsure), 3)

    def test_wait_for_actual_dp_and_card_including_first_deploy(self):
        rp = self.replay()
        for step in rp.steps:
            if step.kind != "deploy":
                continue
            runner = ar.Runner(self.env, rp, sleep=lambda _: None)
            card = {"token" if step.note == "召唤物" else "name": step.card, "cost": step.min_dp, "state": "可放"}
            ready = dict(in_battle=True, bar=[card], cost=step.min_dp)
            runner.poll = Mock(side_effect=[dict(ready, cost=step.min_dp-1), dict(ready, cost=None),
                                            dict(ready, bar=[dict(card, state="冷却")]), ready])
            runner.send = Mock(return_value="已部署 ✓")
            runner.do_deploy(step, 0)
            self.assertEqual(runner.poll.call_count, 4)
            runner.send.assert_called_once()
            runner.poll = Mock(return_value=dict(ready, cost=0, paused=True))
            runner.send.reset_mock()
            with self.assertRaises(ar._Abort):
                runner.do_deploy(step, 0)
            runner.send.assert_not_called()

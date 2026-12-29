"""Hound: distinguish a user-confirmed zero leak from an executable recording."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bfpilot import autoreplay as ar, battleflow as bf, policy_common, types as T


class HoundMechanist(unittest.TestCase):
    def setUp(self):
        self.pd = policy_common.PolicyData()
        self.name = ar.HOUND_MECHANIST_PLAN
        self.doc = json.loads((Path(ar.PLANS_DIR)/"user_confirmed"/self.name).read_text(encoding="utf8"))
        self.entry = next(e for e in ar.entries(self.pd) if e["plan_file"] == self.name)
        self.stage = "猎犬病原"
        self.team = ["机械师", "褐果", "卡达"]
        self.state = T.RunState(floor=1, life=4, squad=[T.OperatorEntry(n, promoted=False) for n in self.team])
        self.state.flags.update(battle_stage=self.stage, battle_stage_floor=1, battle_emergency=False,
                                battle_kind_text="作战")
        self.page = T.Page(T.PageKind.FORMATION, payload=T.FormationPage(
            members=[T.Member(n, level=80 if n == "机械师" else 60) for n in self.team], start_xy=(1081,667)))
        self.env = SimpleNamespace(state=self.state, pd=self.pd, client=Mock(), last_page=self.page, mode="offline")
        self.checks = ar.stage_feature_checks(self.pd,self.stage)

    def test_touch_order_owner_and_unobserved_triggers(self):
        self.assertEqual(self.doc["stage_id"], "ro6_n_1_1")
        self.assertEqual(self.doc["variant"], "normal")
        self.assertEqual(self.doc["floor"], 1)
        self.assertEqual(self.doc["elite"],dict.fromkeys(self.team,1))
        self.assertEqual(self.entry["require_ops"], self.team)
        self.assertEqual(self.doc["skills"], {"卡达":2})
        self.assertEqual(self.doc["box_layout"], "empty")
        self.assertEqual(self.doc["result_outcome"],"win")
        steps, errors = ar.steps_from_user_confirmed(self.doc,self.entry)
        self.assertEqual(errors,[f"#{n} 没有触发条件" for n in range(1,7)])
        self.assertEqual([(s.kind,s.operator,s.tile,s.direction) for s in steps],[
            ("deploy","机械师",(3,3),"右"), ("deploy","褐果",(4,1),"右"),
            ("skill","机械师",(3,3),None), ("deploy","卡达",(4,2),"右"),
            ("skill","卡达",(4,2),None), ("deploy","机械师",(3,4),"右")])
        self.assertEqual((steps[-1].note,steps[-1].card), ("召唤物","结构性原理"))
        self.assertEqual([s.get("observed_release_s",s.get("observed_press_s")) for s in self.doc["steps"]],
                         [2.059,12.963,15.147,20.215,43.683,69.443])

    def test_new_e2_recording_requires_only_three_actual_operators(self):
        self.state.squad[0].promoted = True
        self.page.payload.members[0].level = 90
        pb = ar.personal_playbook(self.env, self.page)
        self.assertEqual(pb["plan_file"], ar.HOUND_E2_PLAN)
        self.assertEqual(pb["skills"], {"机械师":2,"卡达":2,"褐果":1})
        bc = bf.battle_context(self.state, self.page)
        candidates, why = ar.opening_candidates(self.env, self.page, bc, "normal")
        self.assertEqual(candidates, [])
        self.assertIn("精二机械师", why)
        # The recording remains verifiable offline, but is now manual during a run.
        candidates, why = ar.personal_candidates(self.env, self.page, bc, "normal", pb)
        self.assertEqual([c["plan_file"] for c in candidates], [ar.HOUND_E2_PLAN], why)
        rp, why = ar.match(self.pd, self.page, bc, "normal", candidates=candidates)
        self.assertIsNotNone(rp, why)
        self.assertEqual(set(rp.required), set(self.team))
        self.assertEqual([(x.kind,x.operator,x.tile,x.min_dp) for x in rp.steps], [
            ("deploy","机械师",(3,3),25), ("skill","机械师",(3,3),0),
            ("deploy","卡达",(2,2),21), ("deploy","褐果",(2,1),15),
            ("deploy","机械师",(3,4),13)])
        self.assertEqual(rp.steps[-1].card, "结构性原理")
        self.assertTrue(all(x.direction == "右" for x in rp.steps if x.kind == "deploy"))
        self.page.payload.members.pop()
        self.assertEqual(ar.personal_playbook(self.env,self.page), pb)
        for i in range(3):
            missing = self.state.squad.pop(i)
            self.assertIsNone(ar.personal_playbook(self.env,self.page))
            self.state.squad.insert(i,missing)
        self.state.floor = self.state.flags["battle_stage_floor"] = 2
        self.assertIsNone(ar.personal_playbook(self.env,self.page))
        self.state.floor = self.state.flags["battle_stage_floor"] = 1
        self.state.flags.update(battle_kind_text="紧急作战",battle_emergency=True)
        self.assertIsNone(ar.personal_playbook(self.env,self.page))

    def test_hound_e1_independent_timeline_and_box_gate(self):
        self.state.squad[0].level = 80
        pb = ar.personal_playbook(self.env, self.page)
        self.assertEqual(pb["plan_file"], ar.HOUND_E1_PLAN)
        self.assertEqual(pb["skills"], {"机械师": 2, "卡达": 2, "褐果": 1})
        bc = bf.battle_context(self.state, self.page)
        candidates, why = ar.opening_candidates(self.env, self.page, bc, "normal")
        rp, why = ar.match(self.pd, self.page, bc, "normal", candidates=candidates, features=frozenset())
        self.assertIsNotNone(rp, why)
        self.assertEqual(set(rp.required), set(self.team))
        self.assertEqual([(s.kind,s.tile,s.min_dp) for s in rp.steps], [
            ("deploy",(3,3),20),("skill",(3,3),0),("deploy",(2,3),18),("deploy",(2,1),12),
            ("skill",(2,3),0),("deploy",(3,4),10),("retreat",(3,4),0)])
        self.assertEqual([s.trigger["time"] for s in rp.steps],[5.9,27.9,31.1,40.2,123.3,129.0,140.3])
        for s in rp.steps:
            ar.replay_check(ar.ark_script(s))
            if s.kind=="deploy":
                self.assertEqual(s.direction,"右")
        self.assertIn(ar.HOUND_E1_PLAN, self.checks[0]["for_plans"])
        self.assertIsNone(ar.match(self.pd,self.page,bc,"normal",candidates=candidates,features={"箱子"})[0])
        self.page.payload.members.pop()
        self.assertEqual(ar.personal_playbook(self.env,self.page),pb)
        for op in self.state.squad:
            op.away = True
            self.assertIsNone(ar.personal_playbook(self.env,self.page))
            op.away = False
        self.state.squad[0].promoted = None
        self.assertIsNone(ar.personal_playbook(self.env,self.page))
        self.state.squad[0].promoted = True
        self.assertEqual(ar.personal_playbook(self.env,self.page)["plan_file"], ar.HOUND_E2_PLAN)
        self.state.squad[0].promoted = False
        self.state.flags["battle_emergency"] = True
        self.assertIsNone(ar.personal_playbook(self.env,self.page))

    def test_no_inherited_times_or_authorization(self):
        self.assertNotIn(self.doc["dated_plan"], ar._verified_plans(bf))
        self.assertFalse(ar.approved(dict(self.entry,enabled=True)))
        entry = dict(self.entry,enabled=True,step_triggers={str(i):{"time":1} for i in range(1,7)})
        entry.pop("replay_status")
        plan,why = ar.build_replay(entry)
        self.assertIsNone(plan)
        self.assertIn("待核对",why)
        self.assertIsNone(ar.personal_playbook(self.env,self.page))
        for floor,emergency in [(1,False),(1,True),(2,False)]:
            self.state.floor = floor
            self.state.flags.update(battle_stage_floor=floor,battle_emergency=emergency,
                                    battle_kind_text="紧急作战" if emergency else "作战")
            settings = bf.BattleSettings(manual_battles_only=True,angelina_f1_auto=True)
            out = SimpleNamespace(message="")
            with patch.object(ar,"_emit"), patch.object(bf,"can_wait") as can_wait:
                ar.maybe_replay(self.env,out,settings)
                can_wait.assert_not_called()
            if floor == 1 and not emergency:
                self.assertIn("费用钟",out.message)
            self.assertFalse(self.env.client.mock_calls)

    def test_preserve_angelina_and_separate_box_checks(self):
        self.state.squad += [T.OperatorEntry(n,source="initial") for n in ["予愿安洁莉娜","深海色"]]
        self.page.payload.members += [T.Member("予愿安洁莉娜"),T.Member("深海色")]
        bc = bf.battle_context(self.state,self.page)
        entries,why = ar.opening_candidates(self.env,self.page,bc,"normal")
        self.assertEqual([e["plan_file"] for e in entries], ["猎犬病原.json"],why)
        rp,why = ar.match(self.pd,self.page,bc,"normal",candidates=entries)
        self.assertEqual(rp.required, ["予愿安洁莉娜","深海色"],why)
        self.assertEqual(len(rp.steps),5)
        self.assertFalse(any(entries[0]["plan_file"] in x["for_plans"] for x in self.checks))

    def test_require_complete_same_shot_and_visible_enemies(self):
        self.assertTrue(ar.floor_one_probes_ready(self.stage,self.checks))
        check, = self.checks
        self.assertEqual(sorted(check["tiles"]), self.doc["box_slots"])
        for key in ("tiles","layout_points","layout_limits","approved_layouts","for_plans"):
            self.assertFalse(ar.floor_one_probes_ready(self.stage,[dict(check,**{key:check[key][:-1]})]))
        self.env.client.post.return_value = "shot offline.jpg"
        for mask in range(32):
            receipt = {}
            row = [50 if mask & (1 << i) else 0 for i in range(5)]
            with patch("subprocess.run",return_value=SimpleNamespace(stdout=json.dumps([row]))):
                _,_,unsure = ar.probe_features(self.env,self.checks,sleep=lambda _:None,receipt=receipt)
            self.assertEqual(bool(unsure),bool(mask))
            self.assertEqual(receipt.get("verified_layout"),None if mask else "empty")
        for invalid in ([[0,0,0]], [[0,0,0,0,None]], [], [[0,0,0,0,49]]):
            with patch("subprocess.run",return_value=SimpleNamespace(stdout=json.dumps(invalid))):
                self.assertTrue(ar.probe_features(self.env,self.checks,sleep=lambda _:None)[2])

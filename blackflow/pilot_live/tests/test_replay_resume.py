"""A saved first-floor playback can never restart its deployment or spend an ambiguous second charge."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from bfpilot import autoreplay as ar, replay_resume as resume


class ReplayCheckpoint(TestCase):
    def setUp(self):
        pb=ar._playbook("急不可耐","normal")
        self.rp,why=ar.build_replay(dict(pb,stage="急不可耐",require_ops=pb["team"],opening_playbook=True,
                                         cards={str(n):"结构性原理" for n in (2,8,11)}))
        self.assertIsNotNone(self.rp,why)
        self.rec=dict(stage="急不可耐",outcome="handover",done=[s.label() for s in self.rp.steps[:4]],
                      why=self.rp.steps[4].label()+": 核对失败")
        self.st=SimpleNamespace(life=4,shield=2,flags={"auto_replay_last":self.rec})
        units=[dict(r=s.tile[0],c=s.tile[1],name=s.card,facing=s.direction,sure=True,ready=s.card=="褐果")
               for s in self.rp.steps[:4] if s.card in self.rp.required]
        self.bs=dict(stage="急不可耐",paused=True,panel=False,speed="2X",clock=dict(t=53.13,exact=True),life=6,units=units)

    def test_same_fight_only(self):
        self.assertEqual(resume.checkpoint(self.st,self.rp,5,self.bs),53.13)
        for patching in [dict(stage="不同关卡"),dict(life=5),dict(paused=False),dict(units=[]),
                         dict(clock=dict(t=65,exact=True)),dict(clock=dict(t=53.13,exact=False))]:
            with self.assertRaises(ar.ReplayRefused):
                resume.checkpoint(self.st,self.rp,5,dict(self.bs,**patching))
        self.bs["units"][0]["facing"]="左"
        with self.assertRaises(ar.ReplayRefused):
            resume.checkpoint(self.st,self.rp,5,self.bs)

    def test_resume_needs_a_matching_layout_receipt(self):
        rec = dict(stage="急不可耐", variant="normal", plan="急不可耐_20261204.json", features=[])
        self.assertFalse(resume.verified_opening(rec))
        self.assertTrue(resume.verified_opening(dict(rec, empty_layout_verified=True)))
        self.assertTrue(resume.verified_opening(dict(rec, verified_layout="empty")))
        rec["verified_layout"] = ar.UPPER_BOX_LAYOUT
        self.assertTrue(resume.verified_opening(rec))
        for change in (dict(stage="遗忘时间"), dict(variant="emergency"), dict(plan="急不可耐.json"),
                       dict(features=["未授权箱位"]), dict(verified_layout="急不可耐_1,4", empty_layout_verified=True)):
            self.assertFalse(resume.verified_opening(dict(rec, **change)))

    def test_sent_double_charge_is_not_reissued_or_counted_as_verified(self):
        self.rec.update(plan="急不可耐_20261204.json",features=[])
        runner=ar.Runner(SimpleNamespace(client=None,state=self.st),self.rp)
        runner.done=list(self.rec["done"])
        bs=dict(self.bs,paused=False)
        msg="褐果: 已点一次，未核实充能消耗"
        with patch.object(runner,"state",return_value=bs), patch.object(ar,"_emit"), \
                patch.object(runner,"wait_trigger",return_value=None), \
                patch.object(runner,"do_skill",side_effect=[ar._Abort(msg), ar._Abort(msg), None, None]) as cast, \
                patch.object(runner,"do_deploy"),patch.object(runner,"do_retreat"):
            self.assertFalse(runner.uncertain_charge(self.rp.steps[4],"技能未知"))
            with patch.dict(bs,paused=True):
                self.assertFalse(runner.uncertain_charge(self.rp.steps[4],msg))
            runner.timeline(completed=4)
            self.assertEqual([c.args[0].n for c in cast.call_args_list],[5,6,7,10])
            self.assertEqual(self.rec["unverified_skills"],[5,6])
            self.assertEqual(runner.done,[s.label() for s in self.rp.steps if s.n not in (5,6)])

    def test_skip_only_ambiguous_window(self):
        self.rec.update(confirmed_skill=5,done=[s.label() for s in self.rp.steps[:5]],
                        why=self.rp.steps[5].label()+": 未核实充能消耗")
        self.bs["clock"]["t"]=63.38
        self.assertEqual(resume.checkpoint(self.st,self.rp,5,self.bs,spent_window=True),63.38)
        self.rec["why"]=self.rp.steps[5].label()+": 未执行"
        with self.assertRaises(ar.ReplayRefused):
            resume.checkpoint(self.st,self.rp,5,self.bs,spent_window=True)
        runner=ar.Runner(SimpleNamespace(client=None),self.rp)
        runner.done=list(self.rec["done"])
        with patch.object(runner,"send",side_effect=AssertionError("unexpected clock reset or device call")), \
                patch.object(runner,"wait_trigger",return_value=None) as wait, \
                patch.object(runner,"do_skill"),patch.object(runner,"do_deploy"),patch.object(runner,"do_retreat"):
            runner.timeline(completed=6,skipped=[6])
        self.assertEqual([call.args[0].n for call in wait.call_args_list],[7,8,9,10,11])
        self.assertNotIn(self.rp.steps[5].label(),runner.done)

    def test_last_pair_block_busy_and_wrong_clock(self):
        self.rec.update(confirmed_skill=5,unverified_skills=[6],
                        done=[s.label() for s in self.rp.steps[:9] if s.n!=6],
                        why=self.rp.steps[9].label()+": 还是技能就绪")
        self.bs["clock"]["t"]=233.54
        self.bs.update(cost="99",bar=[dict(token="结构性原理",owner="机械师",cost=10,state="可放")])
        self.bs["units"][-1].update(ready=True,skill="就绪")
        self.assertEqual(resume.final_pair(self.st,self.rp,5,self.bs),233.54)
        for key,value in (("ready",False),("skill","技能中")):
            bs=deepcopy(self.bs)
            bs["units"][-1][key]=value
            with self.assertRaises(ar.ReplayRefused):
                resume.final_pair(self.st,self.rp,5,bs)
        for changes in [dict(bar=[]),dict(units=self.bs["units"]+[dict(r=3,c=3)]),
                        dict(clock=dict(t=245,exact=True))]:
            with self.assertRaises(ar.ReplayRefused):
                resume.final_pair(self.st,self.rp,5,dict(self.bs,**changes))

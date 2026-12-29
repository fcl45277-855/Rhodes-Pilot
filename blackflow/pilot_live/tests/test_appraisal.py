"""Offline checks for reading part prices from shops and boxes."""
from copy import deepcopy
from types import SimpleNamespace as NS
import unittest
from bfpilot import agent_actions, appraisal, engine, inventory_context, llm_decision, policy_nodes, safety, state, types as T
from tests.test_decision_options import shop

class Appraisal(unittest.TestCase):
    def setUp(self):
        self.p = shop("报废假肢")
        self.p.hud = T.Hud(floor=3, box_count=2, box_cap=10, appraisal=29, ap=2)
        self.p.payload.keeper = "古怪商人坎诺特"
        self.p.texts = [T.OcrText("零件箱",773,663)]
        self.st = T.RunState(step=99, floor=3, box_count=2, box_cap=10,
                             parts=[T.PartEntry("回声玉米"),T.PartEntry("标准引擎",value=1,uses_left=2)])
        self.ctx = T.Ctx(self.st,T.PilotConfig(),engine.load_pd(),None,step=100)
        self.ctx.llm_active = True
        self.ctx.llm_session = {"mode":"agent"}

    def test_visible_control_required(self):
        options = list(agent_actions.shop_choices(self.p,self.ctx,{}, {},False,False,None))
        d = next(d for d in options if d.action.kind == T.ActKind.OPEN_BOX)
        self.assertTrue(safety.vet(d,self.p,self.ctx,actions_taken=0).ok)
        other = deepcopy(self.p)
        other.texts.clear()
        self.assertFalse(safety.vet(d,other,self.ctx,actions_taken=0).ok)
        self.assertFalse(llm_decision.unchanged(self.p,other,d.action))
        self.assertFalse(safety.scan_script("parts; parts",self.p,self.ctx).ok)

    def test_residual_and_recheck(self):
        raw = "parts 2件 (零件箱写 2/10 ✓) [3000ms]: 回声玉米(估价) | 标准引擎(估价1)"
        engine._absorb_parts(NS(state=self.st,last_page=self.p), NS(text=raw))
        r = inventory_context.build(self.ctx,self.p)
        self.assertTrue(r["run"]["part_price_check"]["box_verified"])
        self.assertEqual((r["parts"][0]["value"],r["parts"][0]["value_source"]),(28,"总估价差额推算"))
        self.assertEqual(self.st.parts[1].uses_left,2)
        self.st.flags["box_read_f3"] = True
        self.p.kind, self.p.payload = T.PageKind.MAP, T.MapView()
        self.p.hud.appraisal += 3
        self.assertFalse(inventory_context.build(self.ctx,self.p)["run"]["part_price_check"]["balanced"])
        self.assertEqual(policy_nodes.parts_scan(self.p,self.ctx,3).action.script,"parts")

    def test_never_reconstruct_two_blanks_partial_or_conflicting(self):
        for rows in ([("回声玉米",None),("回声玉米",None)], [("回声玉米",1)],
                     [("回声玉米",25),("标准引擎",1)], [("?",None),("标准引擎",1)]):
            self.assertEqual(appraisal.reconcile(rows,2,29),(rows,None,False))

    def test_only_unique_detail_updates_valuation(self):
        detail = T.PartDetailPage("回声玉米",value=25)
        state._absorb_part_detail(self.st,detail)
        self.st.parts.append(T.PartEntry("回声玉米"))
        detail.value = 28
        state._absorb_part_detail(self.st,detail)
        self.assertEqual([i.value for i in self.st.parts],[25,1,None])

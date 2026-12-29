"""Duplicate jetpacks. All observations here are synthetic, no emulator."""
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from bfpilot import agent_actions, llm_decision as llm, parse, policy_nodes as pn, state, types as T


PACK = pn.JETPACK


def panel():
    view = T.MapView(move_panel=parse.parse_move_panel(
        "选择移动方式面板: 一次性喷气背包: 装载后能够移动至任意节点无需行动力(可移动1次） → tap 1060,203"
        " | 一次性喷气背包 剩余1次: 装载后能够移动至任意节点，无需行动力(可移动1次) → tap 1060,343"
        " | 结构性原理(装载中) 剩余2次: 装载后能够移动至任意节点(可移动3次) → tap 1060,484"))
    page = T.Page(T.PageKind.MAP, payload=view, hud=T.Hud(floor=3, ap=5))
    page.actions = parse.build_actions(page)
    return page


class PartialJetpack(TestCase):
    def setUp(self):
        st = T.RunState(floor=3, run_id="test", parts=[T.PartEntry(PACK), T.PartEntry(PACK)])
        self.ctx = T.Ctx(st, T.PilotConfig(), None, None, step=1)
        self.ctx.llm_active = True
        self.page = panel()
        self.pending = T.Pending("move_mode", target=PACK, data={"want": PACK, "stage": "open"}, ttl=8)
        self.view = self.page.payload
        self.rows = self.view.move_panel.options
        state._absorb_move_panel(st, self.view)

    def choose(self, pending=None):
        return pn.move_mode_panel(self.page, self.view, self.ctx, pending or self.pending)

    def test_loaded_row_and_consumption_follow_verified_copy(self):
        st = self.ctx.state
        self.assertEqual(pn.partial_movers(self.ctx), {PACK: 1})
        self.assertEqual([n for n,u in pn.carried_items(self.ctx) if n == PACK], [PACK])
        d = self.choose()
        self.assertEqual(d.action.xy, (1060,343))
        options = agent_actions.alternatives(self.page, self.ctx, d)
        self.assertEqual([x.action.xy for x in options if x.action.target == PACK], [(1060,343)])
        self.rows[2].loaded, self.rows[1].loaded = False, True
        verified = self.choose(d.pending)
        self.assertEqual(verified.action.kind, T.ActKind.CLOSE_PANEL)
        self.assertEqual(verified.pending.data["loaded_uses"], 1)
        state._item_used(st, PACK)
        self.assertEqual([x.uses_left for x in st.parts if x.name == PACK], [None])
        self.assertNotIn(PACK, dict(pn.carried_items(self.ctx)))
        self.assertFalse(pn.partial_movers(self.ctx))

    def test_scrolling_does_not_double_count_one_visible_row(self):
        visible = deepcopy(self.rows[1])
        self.rows[:] = [visible]
        for _ in range(3):
            state._absorb_move_panel(self.ctx.state, self.view)
        self.assertEqual(pn.partial_movers(self.ctx), {PACK: 1})
        self.rows.append(deepcopy(visible))
        self.rows[1].xy = (1060, 484)
        state._absorb_move_panel(self.ctx.state, self.view)
        self.assertFalse(pn.partial_movers(self.ctx))
        self.assertEqual(pn.carried_items(self.ctx).count((PACK, 1)), 2)

    def test_cropped_loaded_copy_is_not_verified_or_deleted(self):
        first = self.choose()
        self.rows[0].loaded, self.rows[2].loaded = True, False
        retry = self.choose(first.pending)
        self.assertEqual(retry.kind, T.DecisionKind.WAIT)
        failed = self.choose(retry.pending)
        self.assertEqual(failed.kind, T.DecisionKind.STOP)
        self.assertNotIn("parts", failed.memo)
        self.rows.clear()
        failed = self.choose()
        self.assertEqual(failed.kind, T.DecisionKind.STOP)
        self.assertNotIn("parts", failed.memo)

    def test_route_packet_counts_only_one_verified_jump(self):
        board = dict(nodes=[dict(cell=[1,0], kind="得偿所愿"), dict(cell=[2,0],kind="险路恶敌")],
                     ap=5, issues=[], coverage={"missing_details":[]},
                     movement={"items":[{"name":PACK, "uses_left":1}]})
        inventory = dict(parts=[dict(name=PACK, uses_left=u, initial_uses=1) for u in (None,1)],
                         counts={"parts":{"gap":0}, "relics":{"gap":0}})
        step = T.Leg(PACK,(0,0),(1,0),[(1,0)],0,"visit")
        leave = T.Leg("walk",(1,0),(2,0),[(2,0)],1,"exit")
        extra = T.Leg(PACK,(1,0),(2,0),[(2,0)],0,"exit")
        good = T.RoutePlan(legs=[step, leave], end="exit", exit=(2,0), ap_left=4)
        bad = T.RoutePlan(legs=[step, extra], end="exit", exit=(2,0), ap_left=5)
        graph = SimpleNamespace(nodes={(1,0): SimpleNamespace(label="得偿所愿"),
                                       (2,0): SimpleNamespace(label="险路恶敌")})
        with patch.object(llm.map_context,"snapshot",return_value=board), \
                patch.object(llm,"candidates",return_value=[bad, good]), \
                patch.object(llm,"references",return_value=(1,[])), \
                patch("bfpilot.inventory_context.build",return_value=inventory), \
                patch("bfpilot.mission.strategic_brief",return_value={}), \
                patch("bfpilot.macroplan.carry_targets",return_value=[]):
            packet, plans = llm.route_packet(graph,None,self.ctx,T.PlanRequest(ap=5),good,self.page)
            self.assertEqual(plans, [good])
            self.assertFalse(packet["blocking"])
            self.assertEqual(packet["map"]["partial_movers"], {PACK: 1})
            summary = packet["comparison"]["parts"][PACK]
            self.assertIsNone(summary["charges"])
            self.assertEqual(summary["verified_charges"], 1)
            del board["partial_movers"]
            self.assertTrue(llm.packet(self.ctx,self.page,"map",[],board)["blocking"])

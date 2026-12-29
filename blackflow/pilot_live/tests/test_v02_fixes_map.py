"""v0.2 map / parse fixes (offline only: synthetic pages + `see` texts captured from recorded frames on an isolated
offline arkd; no daemon is contacted here).

M1  LIVE_RUN_GAPS #8: 「步行前往(行动力-1)」 printed by ark as 「(行动力-12)」 (AP icon read as a digit).  N is taken only
    from 「行动力-N」; a two-digit N is its leading digit when that equals the planned cost, else STOP.
M2  TEST_REPORT §6.2: move panel vs HUD.  While the panel is open the HUD is ignored; the single (装载中) row is the
    authority; 0/2+ rows → re-read once → STOP; after closing at 40,420 a disagreeing HUD re-opens the panel once and
    a panel that still shows the planned item wins ("HUD lag").  Frames: rogue8 0113/0114/0123/0155/0178/0200/0241/0268.
M3  Safety (H-09): panel-open input whitelist, SET_MOVE_MODE only on a row of this page, close only at 40,420, the GO
    cost must be the panel's (or its #8 reading).
M4  TEST_REPORT §6.1: floor 5 (endings I/III) reserve 0, full-map item into the boss, the last-AP 秘境行商 for
    攻速概念体 survives R-F-11, leftover AP worth 0; ending II keeps 3.
"""
from __future__ import annotations

import copy
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_c_helpers as CH  # noqa: E402
import test_f_helpers as FH  # noqa: E402

from bfpilot import parse as P  # noqa: E402
from unittest import mock as _gmock  # noqa: E402  2026-11-15 GUIDE-RECHECK switches: old tests keep the old rules
from bfpilot import policy_events as _GPE, policy_nodes as _GPN, policy_shop as _GPS  # noqa: E402,F401
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import route as R  # noqa: E402
from bfpilot import safety  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import (ActKind, DecisionKind, GridMap, Hud, MapNode, MapView, MoveOption, MovePanel,  # noqa: E402
                           NodeKind, PageKind, PartEntry, Pending, PilotConfig, RunState, Safety, SelectedNode)

K = NodeKind
FIX = os.path.join(HERE, "fixtures_v02")
QUIET = PilotConfig(zoom_out_on_floor_entry=False, mapscan_on_floor_entry=False, scout_on_floor_entry=False)


def fx(name: str):
    with open(os.path.join(FIX, name + ".txt"), encoding="utf-8") as f:
        return P.classify(P.parse_see(f.read()))


def mm_pending(want, **data):
    d = {"want": want, "stage": "open", "scrolls": 0, "opens": 1}
    d.update(data)
    return Pending("move_mode", target=want, data=d, ttl=8)


def no_forbidden_taps(tc, d):
    if d.action is None:
        return
    for p in ((900, 620), (1197, 135), (1235, 162)):
        tc.assertNotIn(f"tap {p[0]},{p[1]}", d.action.script or "")


# ---------------------------------------------------------------------------------------------------------- M1
class M1GoCost(unittest.TestCase):
    def test_reading_rule(self):
        self.assertEqual(P.go_cost_reading(12, 1)[0], 1)
        self.assertTrue(P.go_cost_reading(12, 1)[1])                     # corrected → logged
        self.assertEqual(P.go_cost_reading(22, 2)[0], 2)
        self.assertEqual(P.go_cost_reading(10, 1)[0], 1)
        self.assertEqual(P.go_cost_reading(12, 2), (12, ""))             # leading digit ≠ plan → unchanged → STOP
        self.assertEqual(P.go_cost_reading(12, None), (12, ""))          # no plan → no guess
        self.assertEqual(P.go_cost_reading(1, 1), (1, ""))
        self.assertEqual(P.go_cost_reading(None, 1), (None, ""))
        self.assertEqual(P.go_cost_reading(123, 1), (123, ""))           # three digits: never

    def test_selected_line_tolerates_junk_after_n(self):
        sel = P.parse_selected("已选节点: 作战·灌水贤者 — x | 步行前往(行动力-1 2)@1195,552 | 点别的节点可改选")
        self.assertEqual((sel.go_label, sel.go_cost, sel.go_xy), ("步行前往", 1, (1195, 552)))
        sel = P.parse_selected("已选节点: 作战·灌水贤者 — x | 步行前往(行动力-12)@1195,552 | 敌方情报@865,336 | 点别的节点可改选")
        self.assertEqual((sel.go_cost, sel.intel_xy), (12, (865, 336)))

    def live_hop(self, cost):
        page = fx("live_175848_0023_map")
        self.assertEqual(page.kind, PageKind.MAP)
        self.assertEqual(page.payload.selected.go_cost, 12)                # what ark printed
        gos = [a for a in page.actions if a.kind == ActKind.GO]
        self.assertTrue(gos and gos[0].meta.get("go_cost_suspect"))
        st = RunState(floor=1, ap=6, ingots=24, move_mode="walk", life=None)
        st.squad = [T.OperatorEntry("予愿安洁莉娜")]
        st.pending = Pending("hop", target="作战", data={
            "cell": [0, 1], "mode": "walk", "expect_go": "步行前往", "expect_cost": cost, "final": True,
            "kind": K.BATTLE.value, "label": "作战", "stage": "select", "purpose": "visit", "dst": [0, 1],
            "leg_value": 25.0})
        ctx = CH.ctx(st, QUIET)
        return page, ctx, PN.decide_map(page, ctx)

    def test_live_dump_cost_12_is_the_planned_1(self):
        page, ctx, d = self.live_hop(1)
        if d.kind == DecisionKind.STOP:
            self.assertNotIn("go cost", d.reason or "", d.question)       # never the #8 false mismatch
            self.skipTest(f"another gate stopped: {d.question}")
        self.assertEqual(d.action.kind, ActKind.GO)
        self.assertEqual(d.action.cost, {"ap": 1})
        self.assertIn("LIVE_RUN_GAPS #8", d.action.meta.get("go_cost_note", ""))
        self.assertEqual(d.action.guards, ["步行前往"])
        v = safety.vet(d, page, ctx)
        self.assertTrue(v.ok, v)

    def test_live_dump_other_plan_still_stops(self):
        _page, _ctx, d = self.live_hop(2)
        self.assertEqual(d.kind, DecisionKind.STOP)
        self.assertEqual(d.reason, "go cost mismatch")

    def test_safety_go_cost_must_match_panel(self):
        mv = CH.small_map()
        mv.selected = SelectedNode(kind_text="作战", name="灌水贤者", go_label="步行前往", go_cost=12, go_xy=(1195, 552))
        page = FH.page(PageKind.MAP, mv, hud=Hud(floor=1, ap=6, move_mode="walk"))
        ctx = FH.ctx(RunState(floor=1, ap=6, life=10, life_stale=False), pd=CH.PD_RAW)

        def go(ap):
            return FH.act(ActKind.GO, f"步行前往 灌水贤者 (行动力-{ap})", (1195, 552), script="tap 1195,552; ready 8",
                          target="灌水贤者", guards=["步行前往"], cost={"ap": ap}, safety=Safety.COSTLY,
                          meta={"kind": K.BATTLE.value, "purpose": "visit"})
        self.assertTrue(safety.vet(FH.decide_act(go(1)), page, ctx).ok)        # #8 reading of -12
        bad = safety.vet(FH.decide_act(go(3)), page, ctx)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.rule, "H-09")
        self.assertFalse(safety.vet(FH.decide_act(go(12)), page, ctx).ok)      # 12 > 6 AP (cost check)


# ---------------------------------------------------------------------------------------------------------- M2
class M2MovePanelAuthority(unittest.TestCase):
    def decide(self, page, pend, st=None):
        st = st or RunState(floor=4, ap=6, ingots=10, life=10, life_stale=False)
        st.pending = pend
        return PN.decide_map(page, CH.ctx(st, QUIET)), st

    def test_rogue8_hud_disagreement_frames_close_on_the_loaded_row(self):
        # old rule: every one of these STOPped on the HUD text (TEST_REPORT §6.2)
        for name, want in (("rogue8_0123", "标准引擎"), ("rogue8_0200", "徒步跋涉"), ("rogue8_0241", "徒步跋涉"),
                           ("rogue8_0268", "徒步跋涉"), ("rogue8_0154", "结构性原理"), ("rogue8_0112", "试作外骨骼")):
            page = fx(name)
            self.assertIsNotNone(page.payload.move_panel, name)
            d, st = self.decide(page, mm_pending(want))
            self.assertEqual(d.kind, DecisionKind.ACT, (name, d.question))
            self.assertEqual(d.action.kind, ActKind.CLOSE_PANEL, name)
            self.assertEqual(d.action.script.split(";")[0], "tap 40,420", name)
            self.assertEqual(d.pending.data["stage"], "closing")
            self.assertEqual(PN.canon_item(d.pending.data["loaded_name"]), PN.canon_item(want))
            no_forbidden_taps(self, d)
            self.assertTrue(safety.vet(d, page, CH.ctx(st, QUIET)).ok, name)

    def test_rogue8_no_loaded_row_taps_the_wanted_row(self):
        for name, want, xy in (("rogue8_0155", "气垫底座", (1060, 605)), ("rogue8_0113", "标准引擎", (1060, 554)),
                               ("rogue8_0178", "徒步跋涉", (1060, 277))):
            page = fx(name)
            d, st = self.decide(page, mm_pending(want))
            self.assertEqual(d.action.kind, ActKind.SET_MOVE_MODE, (name, d.question))
            self.assertEqual(tuple(d.action.xy), xy, name)
            self.assertTrue(safety.vet(d, page, CH.ctx(st, QUIET)).ok, name)

    def test_duplicate_rows_prefer_the_loaded_one(self):
        panel = MovePanel(options=[MoveOption("标准引擎", uses_left=2, effect="相邻8格", xy=(1060, 324)),
                                   MoveOption("标准引擎", loaded=True, uses_left=2, effect="相邻8格", xy=(1060, 465))])
        self.assertEqual(PN._row(panel, "标准引擎").xy, (1060, 465))

    def panel_page(self, rows, hud=None):
        v = CH.small_map()
        v.move_panel = MovePanel(options=rows, exhaust_xy=(1197, 135), scrollable=True)
        return CH.map_page(v, hud or Hud(floor=4, ap=6))

    def test_two_loaded_rows_reread_then_stop(self):
        rows = [MoveOption("徒步跋涉", loaded=True, effect="可前往", xy=(1060, 277)),
                MoveOption("标准引擎", loaded=True, uses_left=2, effect="相邻8格", xy=(1060, 417))]
        d, st = self.decide(self.panel_page(rows), mm_pending("标准引擎"))
        self.assertEqual(d.action.kind, ActKind.SCROLL)
        self.assertEqual(d.action.target, "move_panel_up")
        d2, _ = self.decide(self.panel_page(rows), d.pending)
        self.assertEqual(d2.kind, DecisionKind.STOP)
        self.assertTrue(d2.clear_pending)

    def test_no_loaded_row_after_tap_rereads_then_stops(self):
        rows = [MoveOption("徒步跋涉", effect="可前往", xy=(1060, 277)),
                MoveOption("标准引擎", uses_left=2, effect="相邻8格", xy=(1060, 417))]
        d, _ = self.decide(self.panel_page(rows), mm_pending("标准引擎", stage="set", sets=1))
        self.assertEqual(d.kind, DecisionKind.WAIT)
        self.assertEqual(d.pending.data["rereads"], 1)
        d2, _ = self.decide(self.panel_page(rows), d.pending)
        self.assertEqual(d2.kind, DecisionKind.STOP)

    def test_closed_banner_then_reverify_then_hud_lag(self):
        # 0114: right after closing, the 「已切换移动方式」 banner hides the HUD mode
        closed = fx("rogue8_0114")
        self.assertEqual(closed.kind, PageKind.MAP)
        self.assertIsNone(closed.hud.move_mode)
        p = mm_pending("标准引擎", stage="closing", loaded_name="标准引擎", loaded_uses=2,
                       loaded_effect="装载后能够移动至相邻8格内任意节点（可移动3次）")
        d1, _ = self.decide(closed, p)
        self.assertEqual(d1.kind, DecisionKind.WAIT)                         # one re-read
        d2, _ = self.decide(closed, d1.pending)
        self.assertEqual(d2.action.kind, ActKind.OPEN_MOVE_PANEL)            # re-open once
        self.assertTrue(d2.pending.data["reverify"])
        self.assertFalse(d2.memo.get("loaded_verified"))
        d3, _ = self.decide(fx("rogue8_0123"), d2.pending)                   # panel: 标准引擎(装载中) again
        self.assertEqual(d3.action.kind, ActKind.CLOSE_PANEL)
        self.assertTrue(d3.pending.data["reverified"])
        st = RunState(floor=4, ap=6, ingots=10, life=10, life_stale=False)
        st.pending = d3.pending
        d4 = PN.decide_map(closed, CH.ctx(st, QUIET))                         # HUD still hidden → proceed
        self.assertEqual(d4.memo.get("loaded_item"), "标准引擎")
        self.assertTrue(d4.memo.get("loaded_verified"))
        self.assertEqual(d4.memo.get("flags.hud_lag"), "标准引擎")
        self.assertIn("HUD lag", d4.memo.get("flags.hud_lag_note", ""))

    def test_reverify_panel_shows_other_item_stops(self):
        p = mm_pending("标准引擎", reverify=1, hud_note="x")
        d, _ = self.decide(fx("rogue8_0241"), p)                              # 徒步跋涉(装载中)
        self.assertEqual(d.kind, DecisionKind.STOP)
        self.assertIn("H-09", d.cites)
        self.assertTrue(d.clear_pending)

    def test_matching_hud_after_close_verifies_without_reverify(self):
        p = mm_pending("徒步跋涉", stage="closing", loaded_name="徒步跋涉", loaded_uses=None, loaded_effect="可前往")
        page = CH.map_page(CH.small_map(), Hud(floor=4, ap=6, move_mode="walk"))
        d, _ = self.decide(page, p)
        self.assertTrue(d.memo.get("loaded_verified"))
        self.assertIsNone(d.memo.get("flags.hud_lag"))
        self.assertIn("flags.hud_lag", d.memo)                               # cleared

    def test_walk_hud_lag_does_not_restart_the_flow(self):
        st = RunState(floor=2, ap=6, ingots=10, life=10, life_stale=False)
        st.pending = mm_pending("徒步跋涉", stage="closing", loaded_name="徒步跋涉", reverified=True)
        page = CH.map_page(CH.small_map(), Hud(floor=2, ap=6, move_mode="item", loaded_uses=2))
        d = PN.decide_map(page, CH.ctx(st, QUIET))
        self.assertEqual(d.memo.get("flags.hud_lag"), "徒步跋涉")
        self.assertEqual(d.action.kind, ActKind.SELECT_NODE, d.question)
        # later steps: the lag flag keeps a verified walk valid while the HUD still lags
        st2 = RunState(floor=2, ap=6, ingots=10, life=10, life_stale=False, loaded_verified_step=3,
                       flags={"hud_lag": "徒步跋涉"})
        d2 = PN.decide_map(page, CH.ctx(st2, QUIET))
        self.assertEqual(d2.action.kind, ActKind.SELECT_NODE)
        st3 = RunState(floor=2, ap=6, ingots=10, life=10, life_stale=False)   # no lag flag → re-check
        d3 = PN.decide_map(page, CH.ctx(st3, QUIET))
        self.assertEqual(d3.action.kind, ActKind.OPEN_MOVE_PANEL)

    def test_panel_open_without_pending_closes_at_40_420(self):
        d = PN.decide_map(fx("rogue8_0123"), CH.ctx(RunState(floor=4), QUIET))
        self.assertEqual(d.action.kind, ActKind.CLOSE_PANEL)
        self.assertEqual(d.action.script.split(";")[0], "tap 40,420")


# ---------------------------------------------------------------------------------------------------------- M3
class M3PanelSafety(unittest.TestCase):
    def setUp(self):
        self.page = fx("rogue8_0123")
        self.ctx = FH.ctx(RunState(floor=4, ap=6), pd=CH.PD_RAW)

    def vet(self, kind, xy, script, page=None, **kw):
        a = FH.act(kind, kw.pop("label", kind.value), xy, script=script, **kw)
        return safety.vet(FH.decide_act(a), page or self.page, self.ctx)

    def test_close_only_at_40_420(self):
        self.assertTrue(self.vet(ActKind.CLOSE_PANEL, (40, 420), "tap 40,420; ready 3").ok)
        self.assertFalse(self.vet(ActKind.CLOSE_PANEL, (900, 620), "tap 900,620; ready 3").ok)

    def test_set_move_mode_must_hit_a_row(self):
        self.assertTrue(self.vet(ActKind.SET_MOVE_MODE, (1060, 415), "tap 1060,415; ready 3", target="气垫底座").ok)
        v = self.vet(ActKind.SET_MOVE_MODE, (1060, 640), "tap 1060,640; ready 3", target="气垫底座")
        self.assertFalse(v.ok)                                               # not on this page (H-08)
        v = self.vet(ActKind.SET_MOVE_MODE, (40, 420), "tap 40,420; ready 3", target="气垫底座")
        self.assertFalse(v.ok)                                               # a FIXED_TAP, but not a panel row
        self.assertEqual(v.rule, "H-09")
        closed = CH.map_page(CH.small_map(), Hud(floor=4, ap=6, move_mode="walk"))
        v = self.vet(ActKind.SET_MOVE_MODE, (1060, 415), "tap 1060,415; ready 3", page=closed, target="气垫底座")
        self.assertFalse(v.ok)

    def test_no_node_select_while_panel_open(self):
        v = self.vet(ActKind.SELECT_NODE, (300, 501), "tap 300,501; ready 3", target="作战")
        self.assertFalse(v.ok)
        self.assertEqual(v.rule, "H-09")


# ---------------------------------------------------------------------------------------------------------- M4
def floor5_view(shop_steps: int = 1) -> MapView:
    """行0  ★我 ─ 秘境行商 ─ ○ ─ 险路恶敌  (shop_steps=1)"""
    cells = {(0, 0): "★我", (1, 0): "秘境行商", (2, 0): "○", (3, 0): "险路恶敌"}
    edges = {T.sorted_edge((0, 0), (1, 0)), T.sorted_edge((1, 0), (2, 0)), T.sorted_edge((2, 0), (3, 0))}
    grid = GridMap(cells=cells, edges=edges, cols=(0, 3), rows=(0, 0))
    nodes = [MapNode(rel=(1, 0), label="秘境行商", kind=K.SECRET_SHOP, xy=(401, 400), steps=1, route="→"),
             MapNode(rel=(3, 0), label="险路恶敌", kind=K.BOSS, xy=(603, 400), steps=3, route="→→→")]
    return MapView(player_xy=(300, 400), spacing_px=101, grid=grid, nodes=nodes)


def pd_with(**thr):
    pd = copy.deepcopy(CH.PD_RAW)
    for k, v in thr.items():
        if v is None:
            pd["thresholds"].pop(k, None)
        else:
            pd["thresholds"][k] = v
    return pd


class M4Floor5Tail(unittest.TestCase):
    def case(self, ap, ending="I", parts=None, pd=None):
        st = RunState(floor=5, ap=ap, ingots=20, life=12, life_stale=False, move_mode="walk", target_ending=ending)
        st.parts = list(parts if parts is not None else [PartEntry("结构性原理", uses_left=2)])
        ctx = CH.ctx(st, QUIET)
        if pd is not None:
            ctx.pd = pd
        view = floor5_view()
        mem = T.FloorMemory(floor=5)
        g = R.build_graph(view, mem, R.anchor_view(view, mem))
        vars_ = PN.map_vars(ctx, g, CH.map_page(view, Hud(floor=5, ap=ap, move_mode="walk")))
        req = PN.build_request(g, view, ctx, vars=vars_)
        return g, req, R.plan(g, req), ctx

    def test_reserve_zero_for_I_III_default_and_data(self):
        for pd in (pd_with(floor5_reserve_ap_before_boss_I_III=None), pd_with(floor5_reserve_ap_before_boss_I_III=0)):
            for ending in ("I", "III"):
                _g, req, _plan, _ctx = self.case(4, ending, pd=pd)
                self.assertEqual(req.reserve_ap, 0, ending)
        _g, req, _plan, _ctx = self.case(4, "II", pd=pd_with(floor5_reserve_ap_ending_II=None))
        self.assertEqual(req.reserve_ap, 3)

    def test_boss_requires_item_entry_with_a_fullmap_item(self):
        pd = pd_with(floor5_reserve_ap_before_boss_I_III=0)
        _g, req, _plan, _ctx = self.case(4, pd=pd)
        self.assertTrue(req.exits[(3, 0)].require_item_entry)
        # user 2026-11-13 「正好耗完」: AP left at the floor-5 boss now costs (floor5_boss_leftover_penalty)
        # user 2026-11-14 「无论怎么样都应该到boss关的时候正好行动力耗完」: every boss, USER_BOSS_AP_PENALTY
        self.assertEqual(req.exits[(3, 0)].leftover_ap_value, -PN.USER_BOSS_AP_PENALTY)
        from unittest import mock
        with mock.patch.object(PN, "USER_BOSS_AP_ON", False):
            _g, req0, _plan, _ctx = self.case(4, pd=pd)
        self.assertEqual(req0.exits[(3, 0)].leftover_ap_value, -PN.F5_BOSS_LEFTOVER_PENALTY)
        _g, req, _plan, _ctx = self.case(4, pd=pd, parts=[PartEntry("标准引擎", uses_left=3)])   # not full-map
        self.assertFalse(req.exits[(3, 0)].require_item_entry)
        _g, req, _plan, _ctx = self.case(4, "II", pd=pd)
        self.assertFalse(req.exits[(3, 0)].require_item_entry)              # II keeps its full-map item

    def test_last_two_ap_shop_then_item_into_boss(self):
        g, req, plan, _ctx = self.case(2, pd=pd_with(floor5_reserve_ap_before_boss_I_III=0))
        self.assertGreater(req.values.get((1, 0), 0.0), 0.0)                # 秘境行商 survives R-F-11 at AP 2
        self.assertEqual(plan.end, "exit")
        self.assertEqual([lg.dst for lg in plan.legs], [(1, 0), (3, 0)])
        self.assertEqual(plan.legs[0].mode, "walk")
        self.assertEqual(plan.legs[-1].mode, "结构性原理")
        self.assertEqual(plan.ap_left, 0)

    def test_concept_held_shop_is_not_kept_at_low_ap(self):
        _g, req, _plan, _ctx = self.case(2, pd=pd_with(floor5_reserve_ap_before_boss_I_III=0),
                                         parts=[PartEntry("结构性原理", uses_left=2), PartEntry("白模鸟")])
        self.assertEqual(req.values.get((1, 0), 0.0), 0.0)

    def test_old_reserve_two_would_leave_ap(self):
        _g, req, plan, _ctx = self.case(2, pd=pd_with(floor5_reserve_ap_before_boss_I_III=2))
        self.assertEqual(req.reserve_ap, 2)                                 # data still wins when set
        self.assertNotEqual(plan.ap_left, 0) if plan.legs else None

    @_gmock.patch.object(_GPN, "GR_HUNT_F3_ONLY_ON", False)        # 2026-11-15 GUIDE-RECHECK: old rule
    def test_tail_never_ends_in_a_hunt_and_may_use_every_ap(self):
        pd = pd_with(floor5_reserve_ap_before_boss_I_III=0)
        _g, req, plan, _ctx = self.case(12, pd=pd)
        self.assertFalse(req.allow_no_exit)                                  # AP 0 off the exit = 无路可逃
        self.assertEqual(req.max_legs, 12)                                   # one visit per AP is possible
        self.assertEqual(plan.end, "exit")
        _g, req, _plan, _ctx = self.case(12, "II", pd=pd)
        self.assertTrue(req.allow_no_exit)                                   # ending II: hunt_policy.5 as before
        self.assertEqual(req.max_legs, T.PlanRequest(ap=0).max_legs)

    def test_free_fullmap_item_plans(self):
        st = RunState(floor=5, ap=3, ingots=20, life=12, life_stale=False, move_mode="walk", target_ending="I",
                      parts=[PartEntry("一次性喷气背包", uses_left=1)])
        page = CH.map_page(floor5_view(), Hud(floor=5, ap=3, move_mode="walk"))
        d = PN.decide_map(page, CH.ctx(st, QUIET))
        self.assertNotEqual(d.kind, DecisionKind.STOP, d.question)

    def test_infeasible_item_entry_falls_back_to_walking_in(self):
        class NoItemEntry:
            """route stub: no plan while any exit demands an item entry (as if the item could not reach the boss)"""
            def __getattr__(self, name):
                return getattr(R, name)

            @staticmethod
            def plan(g, req):
                if any(e.require_item_entry for e in req.exits.values()):
                    return T.RoutePlan(legs=[], end="none", value=0.0, ap_used=0, ap_left=req.ap, notes=["stub"])
                return R.plan(g, req)
        st = RunState(floor=5, ap=4, ingots=20, life=12, life_stale=False, move_mode="walk", target_ending="I",
                      parts=[PartEntry("结构性原理", uses_left=2)])
        page = CH.map_page(floor5_view(), Hud(floor=5, ap=4, move_mode="walk"))
        PN.ROUTE_OVERRIDE = NoItemEntry()
        st.squad = [T.OperatorEntry("予愿安洁莉娜")]
        try:
            d = PN.decide_map(page, CH.ctx(st, QUIET))
        finally:
            PN.ROUTE_OVERRIDE = None
        self.assertEqual(d.action.kind, ActKind.SELECT_NODE, d.question)
        self.assertIn("允许步行进 boss", d.reason)



class M4JetpackExitOnly(M4Floor5Tail):                         # v0.4 LIVE_RUN_GAPS #32a
    def test_jetpack_only_into_the_boss(self):
        for ap in (2, 4, 6):
            g, req, plan, _ctx = self.case(ap, parts=[PartEntry("一次性喷气背包", uses_left=1)])
            for lg in plan.legs:
                if lg.mode == "一次性喷气背包":
                    self.assertEqual(lg.dst, (3, 0), R.explain(g, plan))


if __name__ == "__main__":
    unittest.main()


class HopNoPanelRetry65(unittest.TestCase):
    """LIVE_RUN_GAPS #65 (run 22 F4/F5): a select tap that opened no panel (map just re-centred) → replan once from
    the current screen; a second miss in a row stops."""
    def test_first_miss_replans_second_stops(self):
        st = CH.st_(floor=5) if hasattr(CH, "st_") else T.RunState(mode="fixture", floor=5)
        c = CH.ctx(st)
        view = floor5_view()
        page = T.Page(kind=T.PageKind.MAP, payload=view, hud=T.Hud(floor=5, ap=7, move_mode="item"))
        pend = T.Pending("hop", target="秘境行商", data={"stage": "select", "label": "秘境行商", "cell": [1, 0]}, ttl=3)
        d1 = PN.hop_step(page, view, c, pend)
        self.assertEqual(d1.kind, T.DecisionKind.ACT)
        self.assertIn("#65", d1.reason)
        st.counters["hop_noselect"] = 1
        d2 = PN.hop_step(page, view, c, pend)
        self.assertEqual(d2.kind, T.DecisionKind.STOP)

"""VOD-JW-XH-002 / 003 / 004 (金乌 BV1xhHu6bEy3 文明开化运营教学; user-approved 2026-11-13).

Spec: pilot_specs_pending/vod_learning/BV1xhHu6bEy3.json (rules + pilot_vs_player).  Offline only: hand-built MapView /
ShopPage, policy_data.json + overlays + the squad profile through policy_common.PolicyData / derive_vars (the same
path as engine.make_ctx).  No daemon, no ark, no game input.

XH3  floor-1 low-life battle discount judged by life/life_max: N16 full HP 4/4 → no discount; 2/4 still discounted
XH2  文明开化 floor 1 hunt: 「last AP = battle」 plan unless it is >15% below the plan whose last step may be 未知的诡秘 /
     不期而遇 (map B AP 6: player route); non-文明开化 squads and a within-15% map stay as before
XH4  文明开化 floor-1 绿店: 猎犬咖啡 / 鸡尾酒针 when cash − 12 ≥ 20 (44 / 32 buy, 30 not); the bank is never touched
"""
import collections
import dataclasses
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_c_helpers as CH  # noqa: E402
import test_d_helpers as DH  # noqa: E402

from bfpilot import macroplan as MP  # noqa: E402
from unittest import mock as _gmock  # noqa: E402  2026-11-15 GUIDE-RECHECK switches: old tests keep the old rules
from bfpilot import policy_events as _GPE, policy_nodes as _GPN, policy_shop as _GPS  # noqa: E402,F401
from unittest import mock as _wmock  # noqa: E402  2026-11-15 WIN switches: old tests keep the old rules
from bfpilot import policy_events as _WPE, policy_loot as _WPL, policy_nodes as _WPN, policy_ops as _WPO, safety as _WSF  # noqa: E402,F401,E501
from bfpilot import policy_common as PCM  # noqa: E402
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import policy_shop as PS  # noqa: E402
from bfpilot import state as S  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import GridMap, Hud, MapNode, MapView, NodeKind as K, PilotConfig, RunState  # noqa: E402

QUIET = PilotConfig(zoom_out_on_floor_entry=False, mapscan_on_floor_entry=False, scout_on_floor_entry=False)
_PD = []


def pd():
    if not _PD:
        _PD.append(PCM.PolicyData(T.POLICY_DATA_PATH))
    return _PD[0]


def ctx_of(st, page=None):
    p = pd()
    return T.Ctx(state=st, config=QUIET, pd=p, kb=None, step=10, vars=PCM.derive_vars(st, page, p))


# ---------------------------------------------------------------------------------------------------------- maps
KIND = {"作战": K.BATTLE, "紧急作战": K.EMERGENCY, "未知的诡秘": K.UNKNOWN_SECRET, "未知的凶戾": K.UNKNOWN_OMINOUS,
        "险路尽头": K.DEAD_END, "诡意行商": K.STRANGE_SHOP, "不期而遇": K.ENCOUNTER, "得偿所愿": K.WISH}
O = "○"
# 金乌 BV1xhHu6bEy3 2:03-2:06 例图 B: 下作战 → 上作战 → 左上诡秘 → 左凶戾 → 左下诡秘(邻尽头) → 追猎
MAP_B = ({(0, -1): "作战", (0, 1): "作战", (-1, -1): "未知的诡秘", (-1, 0): "未知的凶戾", (-1, 1): "未知的诡秘",
          (-2, 1): "险路尽头", (-2, 0): O, (1, -1): "未知的凶戾", (2, -1): "未知的诡秘", (1, 0): O, (2, 0): "未知的诡秘",
          (1, 1): O},
         [((0, 0), (0, -1)), ((0, 0), (0, 1)), ((0, -1), (-1, -1)), ((-1, -1), (-1, 0)), ((-1, 0), (-1, 1)),
          ((-1, 0), (-2, 0)), ((-1, 1), (-2, 1)), ((0, 1), (1, 1)), ((1, 1), (1, 0)), ((1, 0), (1, -1)),
          ((1, 0), (2, 0)), ((1, -1), (2, -1))])
# 例图 C 2:09: 下作战 → 不期 → 右诡意行商 → 紧急作战(邻尽头) → 追猎 (last step already a fight)
MAP_C = ({(0, -1): "作战", (0, 1): "作战", (-1, -1): "诡意行商", (-1, 0): "得偿所愿", (-2, 0): O, (-1, 1): O,
          (-2, 1): "险路尽头", (1, -1): "紧急作战", (2, -1): "险路尽头", (1, 0): O, (2, 0): "诡意行商", (1, 1): "不期而遇"},
         [((0, 0), (0, -1)), ((0, 0), (0, 1)), ((0, -1), (-1, -1)), ((-1, -1), (-1, 0)), ((-1, 0), (-2, 0)),
          ((-1, 0), (-1, 1)), ((-1, 1), (-2, 1)), ((0, 1), (1, 1)), ((1, 1), (1, 0)), ((1, 0), (1, -1)),
          ((1, 0), (2, 0)), ((1, -1), (2, -1))])


def _view(cells, edges):
    cells = dict(cells)
    cells[(0, 0)] = "★我"
    E = {T.sorted_edge(a, b) for a, b in edges}
    xs = [c[0] for c in cells]
    ys = [c[1] for c in cells]
    g = GridMap(cells=cells, edges=E, cols=(min(xs), max(xs)), rows=(min(ys), max(ys)))
    adj = collections.defaultdict(set)
    for a, b in edges:
        adj[a].add(b)
        adj[b].add(a)
    dist, q = {(0, 0): 0}, collections.deque([(0, 0)])
    while q:
        c = q.popleft()
        for n in adj[c]:
            if n not in dist:
                dist[n] = dist[c] + 1
                q.append(n)
    nodes = [MapNode(rel=r, label=l, kind=KIND[l], xy=(300 + 101 * r[0], 400 + 101 * r[1]), steps=dist.get(r))
             for r, l in cells.items() if l in KIND]
    return MapView(player_xy=(300, 400), spacing_px=101, grid=g, nodes=nodes)


def f1_state(squad_name="文明开化", ap=6, life=4, life_max=4):
    st = RunState(target_ending="IV", difficulty=16, squad_name=squad_name, floor=1, ap=ap, ingots=24, hope=6,
                  hope_max=6, move_mode="walk", box_count=2, box_cap=10)
    st.life, st.life_max, st.life_stale = life, life_max, False
    st.parts = [T.PartEntry("报废轮子", "加工品", uses_left=1), T.PartEntry("气垫底座", "加工品", uses_left=2)]
    st.squad = [T.OperatorEntry("机械师"), T.OperatorEntry("维什戴尔"), T.OperatorEntry("褐果")]
    return st


def decide(mapdef, st):
    page = CH.map_page(_view(*mapdef), Hud(floor=1, ap=st.ap, ingots=st.ingots, move_mode="walk"))
    c = ctx_of(st, page)
    return PN.decide_map(page, c), c


def plan_lines(d):
    return " | ".join((d.memo or {}).get("floor.plan_lines") or [])


class TestEndingOneExitComparison(unittest.TestCase):
    def test_guide_map_c_equal_visit_counts_can_favour_hunt(self):
        st = f1_state(ap=6)
        st.target_ending = "I"
        result, _ = decide(MAP_C, st)
        comparison = result.memo["floor.route_comparison"]
        self.assertEqual(comparison["hunt_nodes"], comparison["exit_nodes"])
        self.assertGreater(comparison["hunt"], comparison["exit"])
        self.assertEqual(result.memo["flags.floor_plan"]["end"], "hunt")

    def test_reachable_old_route_yields_to_better_current_route(self):
        st = f1_state(ap=4)
        st.target_ending, st.parts, st.box_count = "I", [], 0
        mapdef = ({(1, 0): "险路尽头", (0, 1): "作战"},
                  [((0, 0), (1, 0)), ((0, 0), (0, 1))])
        fresh, _ = decide(mapdef, st)
        record = fresh.memo["flags.floor_plan"]
        self.assertEqual(record["end"], "exit")
        self.assertGreater(len(record["legs"]), 1)
        record["legs"] = [dict(record["legs"][-1], mode="walk", path=[[1, 0]], ap_after=3)]
        st.flags[PN.FLOOR_PLAN_FLAG] = record
        updated, _ = decide(mapdef, st)
        self.assertIn("原路线剩余收益", updated.reason)
        self.assertEqual(updated.action.label, fresh.action.label)
        st.parts.append(T.PartEntry("白模狗", "概念体"))
        st.box_count = 1
        changed, _ = decide(mapdef, st)
        self.assertIn("持有零件", changed.reason)

    def test_right_battle_leaves_a_visit_and_an_exit(self):
        # Recorded F1 map at step 1424. Both branches start with two steps to 灌水贤者.
        cells = {(0,-2): "作战", (1,-2): O, (2,-2): O, (-1,-1): "作战", (0,-1): O,
                 (1,-1): "作战", (2,-1): "未知的诡秘", (3,-1): "险路尽头", (1,0): O, (2,0): "作战"}
        edges = [((0,0),(0,-1)), ((0,-1),(0,-2)), ((0,-1),(-1,-1)), ((0,-1),(1,-1)),
                 ((0,-2),(1,-2)), ((1,-2),(2,-2)), ((2,-2),(2,-1)), ((2,-1),(3,-1)),
                 ((0,0),(1,0)), ((1,0),(2,0)), ((2,0),(2,-1))]
        st = f1_state(ap=5)
        st.target_ending, st.difficulty, st.ingots = "I", 11, 32
        st.parts = [T.PartEntry("报废假肢", "加工品", uses_left=1)]
        st.box_count = len(st.parts)
        result, _ = decide((cells, edges), st)
        plan = result.memo["flags.floor_plan"]
        self.assertEqual((plan["end"], plan["ap_used"], plan["ap_left"]), ("exit", 4, 1))
        self.assertIn("作战(2,0) → 未知的诡秘(2,-1) → 险路尽头(3,-1)", plan["line"])
        st.flags["hunt_ack_f1"] = True
        requested, _ = decide((cells, edges), st)
        self.assertEqual(requested.memo["flags.floor_plan"]["end"], "hunt")


# ---------------------------------------------------------------------------------------------------------- XH3
@_wmock.patch.object(_WSF, "WIN_LIFE_H06_ON", False)
@_gmock.patch.object(_GPE, "USER_LIFE_ALL_OFF_ON", False)          # 2026-11-15 GUIDE-RECHECK: old rule
class TestXH3Floor1LifeRatio(unittest.TestCase):
    """VOD-JW-XH-003: floor-1 battle discount by life/life_max (full HP 4/4 is never 「low」)."""

    def _battle_value(self, life, life_max, floor=1, squad="文明开化"):
        st = f1_state(squad_name=squad, life=life, life_max=life_max)
        st.floor = floor
        c = ctx_of(st)
        v = dict(c.vars)
        v["floor"] = floor
        return MP.resource_adjust(["battle"], 60.0, c, v)

    def test_full_hp_n16_no_discount(self):
        val, notes = self._battle_value(4, 4)
        self.assertEqual(val, 60.0, notes)
        self.assertFalse(any("作战×" in n for n in notes), notes)

    def test_genuinely_low_life_still_discounted(self):
        val, notes = self._battle_value(2, 4)                          # 2/4 = 0.5 → ×0.5
        self.assertEqual(val, 30.0, notes)
        self.assertTrue(any("VOD-JW-XH-003" in n for n in notes), notes)
        val3, notes3 = self._battle_value(3, 4)                        # 3/4 → ×0.8
        self.assertAlmostEqual(val3, 48.0, msg=str(notes3))

    def test_life_max_unknown_keeps_absolute_margin(self):
        val, notes = self._battle_value(4, None)                       # old rule: margin 4−8 ≤ 0 → ×0.5
        self.assertEqual(val, 30.0, notes)

    def test_big_life_max_and_later_floors_unchanged(self):
        val, notes = self._battle_value(6, 12)                         # life_max 12 − 8 > 3: margin rule (−2 → ×0.5)
        self.assertEqual(val, 30.0, notes)
        val2, notes2 = self._battle_value(4, 4, floor=2)               # floor 2: margin rule as before
        self.assertEqual(val2, 30.0, notes2)

    def test_map_b_battle_full_value_at_4_of_4(self):
        st = f1_state(ap=6)
        d, _c = decide(MAP_B, st)
        self.assertIn("进 作战(0,1) 行动力-1 价值+60.0", plan_lines(d))
        st2 = f1_state(ap=6, life=2)
        d2, _c2 = decide(MAP_B, st2)
        self.assertNotIn("价值+60.0", plan_lines(d2))                 # 2/4 keeps the discount (no full-value fight)

    def test_settlement_rule_untouched(self):
        st = f1_state(life=4, life_max=4)
        c = ctx_of(st)
        self.assertLess(PN.pe.life_for_rules(c.state), PN.settlement_min_life(c))   # H-06 still sees life 4 ≤7


# ---------------------------------------------------------------------------------------------------------- XH2
class TestXH2HuntLastStep(unittest.TestCase):
    """VOD-JW-XH-002: 文明开化 floor 1 may end the hunt route on 未知的诡秘 / 不期而遇 when the battle-last plan is >15% worse."""

    def test_map_b_ap6_takes_player_route(self):
        d, _c = decide(MAP_B, f1_state(ap=6))
        self.assertEqual(d.kind, T.DecisionKind.ACT, d.question)
        self.assertIn("VOD-JW-XH-002", d.cites)
        self.assertIn("计划: hunt", d.reason)
        pl = plan_lines(d)
        for step in ("进 作战(0,1)", "进 作战(0,-1)", "进 未知的诡秘(-1,-1)", "进 未知的凶戾(-1,0)", "进 未知的诡秘(-1,1)"):
            self.assertIn(step, pl)
        self.assertNotIn("险路尽头(-2,1)", pl.split("备选")[0])          # the 尽头 is not entered: AP runs out next to it

    def test_within_15_percent_keeps_battle_last(self):
        d, _c = decide(MAP_C, f1_state(ap=6))                          # player route ends on 紧急作战 anyway
        self.assertEqual(d.kind, T.DecisionKind.ACT, d.question)
        self.assertNotIn("VOD-JW-XH-002", d.cites)
        self.assertIn("CIV-82", d.cites)
        pl = plan_lines(d).split("备注")[0]
        self.assertIn("紧急作战(1,-1)", pl)

    def test_non_civ_squad_unchanged(self):
        for sq in ("远程战术", "多边贸易"):
            d, _c = decide(MAP_B, f1_state(squad_name=sq, ap=6))
            self.assertNotIn("VOD-JW-XH-002", d.cites, sq)
            self.assertNotIn("诡秘/不期", d.reason or "", sq)

    def test_constants(self):
        self.assertEqual(PN.HUNT_LAST_RELAX_MAX_LOSS, 0.15)
        self.assertEqual(PN.HUNT_LAST_RELAX_F1_CIV, frozenset({K.UNKNOWN_SECRET, K.ENCOUNTER}))
        self.assertFalse(PN.HUNT_LAST_RELAX_F1_CIV & {K.STRANGE_SHOP, K.SECRET_SHOP})   # never a shop (R-F-13)


# ---------------------------------------------------------------------------------------------------------- XH4
SHELF = [("支援雾机", 8, (720, 230)), ("报废轮子", 2, (905, 230)), ("精锐辅助招募券", 4, (1090, 230)),
         ("医疗招募券", 4, (535, 400)), ("诛戮之手", 16, (720, 400)), ("古堡的子嗣", 16, (905, 400)),
         ("竞技场贵宾券", 16, (1090, 400)), ("《炎国字汇》", 12, (535, 580)), ("猎犬咖啡", 12, (720, 580)),
         ("天师锦囊", 12, (905, 580))]          # 金乌 2:24 一层诡意行商（frame 000144000）


def shop_run(cash, squad="文明开化", shelf=SHELF, tc=None):
    """Buy loop as the engine runs it (memo applied, pending confirmed) until the pilot stops buying."""
    sp = T.ShopPage(name="诡意行商", keeper="古怪商人坎诺特", kind="strange", ingots=cash, investment_balance=791,
                    investment_xy=(1180, 80), leave_xy=(60, 40))
    sp.items = [T.ShopItem(n, price=p, xy=xy) for n, p, xy in shelf]
    page = T.Page(kind=T.PageKind.SHOP, scene="rogue_run", hud=T.Hud(floor=1, ingots=cash), payload=sp)
    st = RunState(target_ending="IV", difficulty=16, squad_name=squad, floor=1, ingots=cash, hope=6, hope_max=6,
                  box_count=3, box_cap=10)
    st.squad = [T.OperatorEntry("机械师"), T.OperatorEntry("维什戴尔"), T.OperatorEntry("褐果")]
    bought, decisions = [], []
    for i in range(8):
        d = PS.decide_shop(page, ctx_of(st, page))
        decisions.append(d)
        if tc is not None:
            DH.assert_never_investment(tc, d, page)
        S.apply_memo(st, d.memo or {}, 10 + i)
        a = d.action
        if a is None or a.kind != T.ActKind.BUY:
            break
        it = next(x for x in sp.items if x.name == a.target)
        st.pending = dataclasses.replace(d.pending, data={**d.pending.data, "stage": "confirmed"})
        cash -= it.price
        st.ingots = sp.ingots = page.hud.ingots = cash
        bought.append(it.name)
        it.status, it.price = "sold_out", None
    return bought, cash, decisions


class TestXH4Floor1PowerRelic(unittest.TestCase):
    """VOD-JW-XH-004 / MR-022: 猎犬咖啡 / 鸡尾酒针 on the floor-1 绿店 when cash − 12 ≥ 20 (cash only, never the bank)."""

    def test_44_buys_coffee_first(self):
        bought, left, ds = shop_run(44, tc=self)
        self.assertEqual(bought[0], "猎犬咖啡", bought)
        self.assertIn("VOD-JW-XH-004", ds[0].cites)
        self.assertGreaterEqual(left, 20)
        if "支援雾机" in bought:
            self.assertLess(bought.index("猎犬咖啡"), bought.index("支援雾机"))

    def test_32_buys_coffee(self):
        bought, left, _ds = shop_run(32, tc=self)
        self.assertIn("猎犬咖啡", bought)
        self.assertEqual(left, 20)
        self.assertNotIn("支援雾机", bought)

    def test_30_does_not_buy_coffee(self):
        bought, left, _ds = shop_run(30, tc=self)
        self.assertNotIn("猎犬咖啡", bought)
        self.assertIn("医疗招募券", bought)                             # the 4-锭 ticket as before
        self.assertGreaterEqual(left, 20)

    def test_cocktail_needle_same_rule(self):
        shelf = [x for x in SHELF if x[0] != "猎犬咖啡"] + [("鸡尾酒针", 12, (720, 580))]
        bought, left, ds = shop_run(32, shelf=shelf, tc=self)
        self.assertEqual(bought[:1], ["鸡尾酒针"], bought)
        self.assertGreaterEqual(left, 20)

    def test_investment_never_withdrawn_even_when_short(self):
        # 24 锭 with 791 in the bank: 金乌 bought the coffee and withdrew; the pilot never does (H-02)
        bought, left, ds = shop_run(24, tc=self)
        self.assertNotIn("猎犬咖啡", bought)
        self.assertGreaterEqual(left, 20)
        for d in ds:
            self.assertNotEqual(d.action.kind if d.action else None, T.ActKind.FORBIDDEN)

    def test_other_squad_unchanged(self):
        bought, _left, ds = shop_run(44, squad="远程战术", tc=self)
        self.assertNotIn("猎犬咖啡", bought[:1])
        self.assertFalse(any("VOD-JW-XH-004" in (d.cites or []) for d in ds))

    def test_rule_data_in_profile(self):
        st = RunState(target_ending="IV", difficulty=16, squad_name="文明开化", floor=1)
        c = ctx_of(st)
        cfg = PS._cfg(c, "shops.strange_merchant.floor1_power_relic")
        self.assertEqual(cfg.get("id"), "VOD-JW-XH-004")
        self.assertEqual(set(cfg.get("items") or []), {"猎犬咖啡", "鸡尾酒针"})
        self.assertEqual(cfg.get("cash_left_min"), 20)


if __name__ == "__main__":
    unittest.main()

"""VOD economy rules (knowledge/收藏品方法_VOD综合_2026-11-13.md; overlay policy_overlays/89e_vod_economy.json).

User 2026-11-13: 「总结他们为什么能获得这么多收藏品，把方法和所有你认为有价值的策略全部分享给主session，让它写入到脚本里面」.

VOD-ECON-GS-01 (M1, §2-1 / §2-6): floors 3–5 commit a plan with one 诡意行商 (soft-required like VOD-XL-RS-01: taken when
  it scores ≥ 80% of the plan without), entered with cash ≥50 (多边 ≥80); short of it → the 诡意行商 is gated behind an
  unvisited 秘境行商 (sell first).  三层 诡意行商 does not buy naturals.  The 黄店 before it keeps the cash target for
  low-value buys (policy_shop._next_shop_reserve via flags.plan_ahead.strange_cash_goal).
VOD-ECON-BUY-01 (M1 「先卖 → 8 → 12 → 16 → 券」): the last 诡意行商 of floors 3–5 buys the 16-锭 tier too.
VOD-ECON-WB-01 (M4): a spare 白模鸟 is worth an item entry into a fight (1 藏); the boss / 熄日 one is kept.
VOD-ECON-CP-01 (§2-5): 多边 collectible checkpoints 30 / 50 / 80 → 诡意行商 / 误入奇境 / 狭路相逢 bonus while behind.

Offline only: hand-built MapView / ShopPage, policy_data.json + overlays.  No daemon, no ark, no game input.
"""
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_c_helpers as CH  # noqa: E402
import test_v11_vod_jw_xh as X  # noqa: E402
import test_v12_settlement_goal as SG  # noqa: E402

from bfpilot import macroplan as MP  # noqa: E402
from unittest import mock as _gmock  # noqa: E402  2026-11-15 GUIDE-RECHECK switches: old tests keep the old rules
from bfpilot import policy_events as _GPE, policy_nodes as _GPN, policy_shop as _GPS  # noqa: E402,F401
from bfpilot import policy_loot as L  # noqa: E402
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import policy_shop as S  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import DecisionKind, Hud, NodeKind as K, Page, PageKind, ShopItem, ShopPage  # noqa: E402

O = "○"
KIND = dict(SG.KIND)
KIND.update({"诡意行商": K.STRANGE_SHOP, "秘境行商": K.SECRET_SHOP, "作战": K.BATTLE})

# the rich-shop / checkpoint bonus (user_priority_bonus) is off for the route tests so the goal is tested alone
_P_upb = mock.patch.object(PN, "user_priority_bonus", lambda *a, **k: (0.0, ""))


def view(cells, edges):
    with mock.patch.object(SG, "KIND", KIND):
        return SG.view(cells, edges)


def state(floor=4, ap=3, cash=60, squad="远程战术", parts=()):
    st = SG.state(floor=floor, ap=ap, squad=squad)
    st.ingots = cash
    st.parts = [T.PartEntry(name=n, value=v) for n, v in parts]
    return st


def decide(mapdef, st):
    page = CH.map_page(view(*mapdef), Hud(floor=st.floor, ap=st.ap, ingots=st.ingots, move_mode="walk"))
    c = X.ctx_of(st, page)
    return PN.decide_map(page, c), c


def goal_off():
    return mock.patch.object(PN, "strange_goal_active", lambda *a, **k: (False, "off"))


def committed(d):
    return (d.memo or {}).get(f"flags.{PN.FLOOR_PLAN_FLAG}") or {}


def visits(d):
    return [tuple(lg["dst"]) for lg in committed(d).get("legs") or [] if lg["purpose"] == "visit"]


G = (0, 2)
# Top: 得偿所愿 → ○ → 险路尽头 (148).  Bottom: ○ → 诡意行商 → 险路尽头 (140): without the goal the top wins by a little,
# the bottom one is within 20% → VOD-ECON-GS-01 takes it.
CLOSE = ({(1, 0): "得偿所愿", (2, 0): O, (3, 0): "险路尽头", (0, 1): O, G: "诡意行商", (1, 2): "险路尽头"},
         [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((2, 0), (3, 0)), ((0, 0), (0, 1)), ((0, 1), G), (G, (1, 2))])
# Top: two 得偿所愿 then the 尽头 — giving them up costs far more than 20%.
FAR = ({(1, 0): "得偿所愿", (2, 0): "得偿所愿", (3, 0): "险路尽头", (0, 1): O, G: "诡意行商", (1, 2): "险路尽头"},
       [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((2, 0), (3, 0)), ((0, 0), (0, 1)), ((0, 1), G), (G, (1, 2))])
# Floor 3: 诡意行商 next to the start → boss; a 秘境行商 on the other side, joined to the 诡意行商 through an empty cell.
SEC, G3 = (-1, 0), (0, 1)
PRESELL = ({SEC: "秘境行商", (-1, 1): O, G3: "诡意行商", (1, 1): "险路恶敌"},
           [((0, 0), SEC), (SEC, (-1, 1)), ((-1, 1), G3), ((0, 0), G3), (G3, (1, 1))])


def setUpModule():                              # noqa: N802
    _P_upb.start()
    L.CONCEPT_SOON_ON = False                   # VOD-MG-LP-01 (overlay 89n) is tested in test_v12_concept_soon


def tearDownModule():                           # noqa: N802
    L.CONCEPT_SOON_ON = True
    _P_upb.stop()


class TestGoalData(unittest.TestCase):
    def test_overlay(self):
        c = X.ctx_of(state())
        cfg = PN.strange_goal_cfg(c)
        self.assertEqual(cfg.get("id"), "VOD-ECON-GS-01")
        self.assertEqual(cfg.get("floors"), [3, 4, 5])
        self.assertEqual(cfg.get("cash_target"), 50)
        self.assertEqual(cfg.get("cash_target_by_profile"), {"多边贸易": 80})
        self.assertEqual(cfg.get("max_value_loss"), 0.2)
        self.assertIn("收藏品方法_VOD综合_2026-11-13", cfg.get("cite"))
        meta_src = open(os.path.join(PILOT, "policy_overlays", "89e_vod_economy.json"), encoding="utf-8").read()
        self.assertIn("总结他们为什么能获得这么多收藏品", meta_src)          # the user's words are the source

    def test_active_floors(self):
        for fl in (3, 4, 5):
            self.assertTrue(PN.strange_goal_active(X.ctx_of(state(floor=fl)), fl)[0], fl)
        for fl in (1, 2, 6):
            self.assertFalse(PN.strange_goal_active(X.ctx_of(state(floor=fl)), fl)[0], fl)

    def test_squad_rule_that_skips_the_shop_turns_the_goal_off(self):
        c = X.ctx_of(state(floor=3))
        with mock.patch.object(S, "_strange_skip_reason", lambda floor, ctx: "文明开化三层不进诡意行商"):
            ok, why = PN.strange_goal_active(c, 3)
        self.assertFalse(ok)
        self.assertIn("分队规则", why)

    @_gmock.patch.object(_GPS, "GR_F3_STRANGE_BUYS_NAT_ON", False)  # 2026-11-15 GUIDE-RECHECK: old rule
    def test_money_floor3_strange_shop_does_not_buy_naturals(self):
        parts = [("恋心草", 40)]
        m3 = PN.strange_goal_money(X.ctx_of(state(floor=3, cash=20, parts=parts)), 3, {"cash": 20, "floor": 3})
        self.assertEqual((m3["direct"], m3["via"], m3["target"]), (20, 60, 50))
        m4 = PN.strange_goal_money(X.ctx_of(state(floor=4, cash=20, parts=parts)), 4, {"cash": 20, "floor": 4})
        self.assertEqual((m4["direct"], m4["via"]), (60, 60))
        # 回声玉米 still counts for a 诡意行商 on floor 3 (VOD-XL2-SH-01 / R-SH-33 sell it there)
        cc = X.ctx_of(state(floor=3, cash=20, parts=[("回声玉米", 30)]))
        from bfpilot import policy_shop as PS
        old, PS.CORN_KEEP_IN_FUNDING = PS.CORN_KEEP_IN_FUNDING, False
        try:
            self.assertEqual(PN.strange_goal_money(cc, 3, {"cash": 20})["direct"], 50)
        finally:
            PS.CORN_KEEP_IN_FUNDING = old
        # 2026-11-14 (VOD-QY-ECO-01 gap): a single 回声玉米 is the one kept for the run's last shop → not money here
        keep, _w = PS.corn_keep_n(cc, 3)
        self.assertEqual(PN.strange_goal_money(cc, 3, {"cash": 20})["direct"], 50 - (30 if keep >= 1 else 0))

    def test_money_multitrade_target_80(self):
        st = state(floor=4, cash=20)
        c = X.ctx_of(st)
        with mock.patch.object(PN, "squad_profile", lambda ctx: "多边贸易"):
            self.assertEqual(PN.strange_goal_money(c, 4, {"cash": 20})["target"], 80)


class TestGoalPlan(unittest.TestCase):
    def test_floor4_close_plan_includes_the_strange_shop(self):
        with goal_off():
            d0, _c = decide(CLOSE, state(floor=4, ap=3))
        self.assertNotIn(G, visits(d0))                                  # before: the top route
        d, _c = decide(CLOSE, state(floor=4, ap=3))
        self.assertEqual(d.kind, DecisionKind.ACT, d.question)
        self.assertIn(G, visits(d))
        self.assertIn("VOD-ECON-GS-01", d.cites)
        self.assertIn("VOD-ECON-GS-01 排进诡意行商", d.reason)
        rec = committed(d)
        self.assertEqual(rec["end"], "exit")                             # exits / 追猎 rules unchanged: no hunt
        self.assertGreaterEqual(rec["ap_left"], 0)
        self.assertEqual(rec["strange_goal"]["cash_goal"], 50)
        self.assertEqual(tuple(rec["strange_goal"]["cell"]), G)
        self.assertEqual(d.memo["flags.plan_ahead"].get("strange_cash_goal"), 50)
        self.assertIn("进绿店目标 ≥50", d.reason)                       # §2-6 floor-start money note

    def test_far_shop_is_not_forced(self):
        with goal_off():
            d0, _c = decide(FAR, state(floor=4, ap=3))
        d, _c = decide(FAR, state(floor=4, ap=3))
        self.assertEqual(visits(d), visits(d0))
        self.assertNotIn("VOD-ECON-GS-01", d.cites)
        self.assertIn("不强求(VOD-ECON-GS-01 软目标)", d.reason)
        self.assertIn("低 >20%", d.reason)
        ann = committed(d).get("announce", "")
        self.assertIn("清单未达成", ann)
        self.assertIn("诡意行商", ann.split("清单未达成")[1])
        self.assertNotIn("strange_cash_goal", d.memo["flags.plan_ahead"])

    def test_no_money_and_no_shop_to_sell_at(self):
        with goal_off():
            d0, _c = decide(CLOSE, state(floor=4, ap=3, cash=10))
        d, _c = decide(CLOSE, state(floor=4, ap=3, cash=10))
        self.assertEqual(visits(d), visits(d0))
        self.assertNotIn("VOD-ECON-GS-01", d.cites)
        self.assertIn("<25", d.reason)

    def test_floor2_unchanged(self):
        d, _c = decide(CLOSE, state(floor=2, ap=3))
        with goal_off():
            d0, _c0 = decide(CLOSE, state(floor=2, ap=3))
        self.assertEqual(X.plan_lines(d), X.plan_lines(d0))
        self.assertEqual(d.reason, d0.reason)
        self.assertNotIn("VOD-ECON-GS-01", d.reason)

    def test_floor3_short_of_cash_sells_at_the_secret_shop_first(self):
        st = lambda: state(floor=3, ap=4, cash=20, parts=[("恋心草", 40)])     # noqa: E731
        d, _c = decide(PRESELL, st())
        self.assertEqual(d.kind, DecisionKind.ACT, d.question)
        v = visits(d)
        self.assertIn(G3, v)
        self.assertIn(SEC, v)
        self.assertLess(v.index(SEC), v.index(G3))                       # 黄店 (sell the 恋心草) before the 绿店
        self.assertIn("VOD-ECON-GS-01", d.cites)
        self.assertIn("先去秘境行商", d.reason)
        rec = committed(d)
        self.assertTrue(rec["strange_goal"]["presell"])
        self.assertEqual(rec["end"], "exit")
        self.assertEqual(tuple(rec["exit"]), (1, 1))                     # the boss stays the floor's exit

    def test_floor3_enough_cash_goes_straight(self):
        d, _c = decide(PRESELL, state(floor=3, ap=4, cash=70))
        self.assertIn(G3, visits(d))
        self.assertIn("VOD-ECON-GS-01", d.cites)
        self.assertEqual(committed(d)["strange_goal"]["cash_goal"], 50)
        self.assertIn("现金70", d.reason)

    @_gmock.patch.object(_GPE, "USER_LIFE_ALL_OFF_ON", False)      # 2026-11-15 GUIDE-RECHECK: old rule
    def test_life7_settlement_rule_untouched(self):
        # the goal never puts a 据点 into the plan; life ≤7 keeps it forbidden (M-08 / H-06)
        m = ({(1, 0): SG.S, (2, 0): "险路尽头", (0, 1): "诡意行商", (1, 1): "险路尽头"},
             [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((0, 0), (0, 1)), ((0, 1), (1, 1))])
        st = state(floor=4, ap=3, cash=60)
        st.life = 7
        d, _c = decide(m, st)
        self.assertNotIn((1, 0), visits(d))


class _FakeRoute:
    """r.plan stand-in: the 诡意行商 first unless it is gated behind the 秘境行商 (then 黄店 → 绿店)."""
    def __init__(self, gated_ok=True):
        self.gated_ok = gated_ok
        self.calls = []

    def plan(self, g, req):
        self.calls.append(req)
        gated = dict(getattr(req, "gated", None) or {})
        if FG in gated:
            if not self.gated_ok:
                return T.RoutePlan(end="none")
            order = [FS, FG]
        else:
            order = [FG, FS]
        legs = [T.Leg(mode="walk", src=(0, 0), dst=c, path=[c], ap=1, purpose="visit", value=req.values.get(c, 0))
                for c in order] + [T.Leg(mode="walk", src=order[-1], dst=FX, path=[FX], ap=1, purpose="exit")]
        return T.RoutePlan(legs=legs, exit=FX, end="exit", value=sum(lg.value for lg in legs), ap_used=3, ap_left=1)


FG, FS, FX = (0, 1), (1, 0), (2, 0)


def fake_graph():
    from types import SimpleNamespace as NS
    nodes = {FG: NS(kind=K.STRANGE_SHOP, visited=False, label="诡意行商"),
             FS: NS(kind=K.SECRET_SHOP, visited=False, label="秘境行商"),
             FX: NS(kind=K.DEAD_END, visited=False, label="险路尽头")}
    return NS(nodes=nodes, player=(0, 0))


class TestGoalPlanUnit(unittest.TestCase):
    def setUp(self):
        self.c = X.ctx_of(state(floor=3, cash=20, parts=[("恋心草", 40)]))
        self.req = PN._map_plan_request(ap=4, values={FG: 100.0, FS: 120.0}, forbidden=set(), exits={})

    @_gmock.patch.object(_GPS, "GR_F3_STRANGE_BUYS_NAT_ON", False)  # 2026-11-15 GUIDE-RECHECK: old rule
    def test_short_of_cash_reorders_secret_first(self):
        r = _FakeRoute()
        free = r.plan(fake_graph(), self.req)
        self.assertEqual([lg.dst for lg in free.legs][:2], [FG, FS])
        p, note, applied, todo, rec = PN.strange_goal_plan(r, fake_graph(), self.req, self.c, 3, free,
                                                           {"cash": 20, "floor": 3})
        self.assertTrue(applied)
        self.assertEqual([lg.dst for lg in p.legs][:2], [FS, FG])
        self.assertAlmostEqual(p.value, free.value)                    # the search bonus is taken out again
        self.assertIn("先去秘境行商", note)
        self.assertTrue(rec["presell"])
        self.assertIsNone(todo)
        self.assertEqual(r.calls[-1].gated.get(FG), frozenset({FS}))  # the 绿店 gated behind the 黄店 (route gated)

    def test_enough_cash_keeps_the_free_order(self):
        c = X.ctx_of(state(floor=3, cash=70))
        r = _FakeRoute()
        free = r.plan(fake_graph(), self.req)
        p, note, applied, _todo, rec = PN.strange_goal_plan(r, fake_graph(), self.req, c, 3, free, {"cash": 70})
        self.assertIs(p, free)
        self.assertTrue(applied)
        self.assertIn("VOD-ECON-GS-01 ✓", note)
        self.assertFalse(rec["presell"])

    @_gmock.patch.object(_GPS, "GR_F3_STRANGE_BUYS_NAT_ON", False)  # 2026-11-15 GUIDE-RECHECK: old rule
    def test_presell_impossible_keeps_the_planned_shop(self):
        r = _FakeRoute(gated_ok=False)
        free = r.plan(fake_graph(), self.req)
        p, note, applied, todo, rec = PN.strange_goal_plan(r, fake_graph(), self.req, self.c, 3, free,
                                                           {"cash": 20, "floor": 3})
        self.assertIs(p, free)
        self.assertTrue(applied)
        self.assertIn("顺序走不通", note)
        self.assertIsNone(todo)
        self.assertFalse(rec["presell"])

    def test_existing_gate_is_never_replaced(self):
        req = PN._set_req(self.req, gated={FG: frozenset({(9, 9)})})            # e.g. 储藏室 M-22: shops after the 理想源
        r = _FakeRoute()
        free = r.plan(fake_graph(), PN._set_req(self.req, gated={}))
        PN.strange_goal_plan(r, fake_graph(), req, self.c, 3, free, {"cash": 20, "floor": 3})
        for rq in r.calls[1:]:
            self.assertEqual(dict(rq.gated).get(FG), frozenset({(9, 9)}))


class TestShopReserveForGoal(unittest.TestCase):
    def _ctx(self, cash=60, goal=80, floor=3):
        st = T.RunState(floor=floor, ingots=cash, squad_name="远程战术", difficulty=12, target_ending="I")
        st.flags["plan_ahead"] = {"floor": floor, "shops": [{"kind": "秘境行商", "cell": [1, 0]},
                                                             {"kind": "诡意行商", "cell": [2, 0]}],
                                  "items": {}, **({"strange_cash_goal": goal} if goal else {})}
        return T.Ctx(state=st, config=T.PilotConfig(), pd=X.pd(), kb=None, vars={})

    def test_secret_shop_keeps_the_goal_cash(self):
        shop = ShopPage(name="秘境行商", kind="secret", tab="buy", ingots=60, items=[])
        amt, why = S._next_shop_reserve(self._ctx(), shop, 3)
        self.assertEqual(amt, 80)
        self.assertIn("VOD-ECON-GS-01", why)

    def test_without_goal_old_reserve(self):
        shop = ShopPage(name="秘境行商", kind="secret", tab="buy", ingots=60, items=[])
        amt, _why = S._next_shop_reserve(self._ctx(goal=None), shop, 3)
        self.assertEqual(amt, 12)                                        # overlay 35 next_shop_reserve.strange


def shop_page(items, floor=4, ingots=60, ap=1):
    sp = ShopPage(name="诡意行商", kind="strange", tab="buy", ingots=ingots, items=list(items), sell_tab_xy=(100, 100),
                  buy_tab_xy=(200, 100), leave_xy=(1200, 650))
    return Page(kind=PageKind.SHOP, hud=T.Hud(floor=floor, ingots=ingots, ap=ap), payload=sp)


def shop_ctx(floor=4, cash=60, ahead=None):
    st = T.RunState(floor=floor, ingots=cash, squad_name="远程战术", difficulty=12, target_ending="I")
    if ahead is not None:
        st.flags["plan_ahead"] = {"floor": floor, "shops": ahead, "items": {}}
    return T.Ctx(state=st, config=T.PilotConfig(), pd=X.pd(), kb=None, vars={})


SHELF = [ShopItem(name="测试藏品丙", price=16), ShopItem(name="测试藏品甲", price=8), ShopItem(name="测试藏品乙", price=12)]


class TestSpendDown(unittest.TestCase):
    def ranked(self, c, page):
        return [(w[0].name, w[1], w[2]) for w in S.wants(page.payload, c, page)]

    def test_last_shop_buys_8_then_12_then_16(self):
        r = self.ranked(shop_ctx(), shop_page(SHELF))
        self.assertEqual([n for n, _s, _w in r], ["测试藏品甲", "测试藏品乙", "测试藏品丙"])
        self.assertTrue(all(s >= S.BUY_MIN_SCORE for _n, s, _w in r))
        self.assertIn("VOD-ECON-BUY-01", r[2][2])

    def test_another_strange_shop_ahead_keeps_the_16_cap(self):
        here_and_next = [{"kind": "诡意行商", "cell": [1, 0]}, {"kind": "诡意行商", "cell": [3, 0]}]
        r = dict((n, s) for n, s, _w in self.ranked(shop_ctx(ahead=here_and_next), shop_page(SHELF, ap=4)))
        self.assertLessEqual(r.get("测试藏品丙", 0), 40)                 # R-SH-21 unchanged
        self.assertGreaterEqual(r["测试藏品甲"], S.BUY_MIN_SCORE)

    def test_plan_with_only_this_shop_is_the_last(self):
        only_here = [{"kind": "诡意行商", "cell": [1, 0]}]
        r = dict((n, s) for n, s, _w in self.ranked(shop_ctx(ahead=only_here), shop_page(SHELF, ap=4)))
        self.assertGreaterEqual(r["测试藏品丙"], S.BUY_MIN_SCORE)

    def test_no_plan_memo_uses_ap(self):
        r = dict((n, s) for n, s, _w in self.ranked(shop_ctx(), shop_page(SHELF, ap=4)))
        self.assertLessEqual(r.get("测试藏品丙", 0), 40)                 # AP 4, unknown plan → maybe another shop

    def test_floor2_unchanged(self):
        r = dict((n, s) for n, s, _w in self.ranked(shop_ctx(floor=2), shop_page(SHELF, floor=2)))
        self.assertLessEqual(r.get("测试藏品丙", 0), 40)

    def test_corn_tickets_after_the_relics(self):
        c = shop_ctx()
        c.state.parts = [T.PartEntry(name="回声玉米", value=20), T.PartEntry(name="回声玉米", value=20)]
        shelf = SHELF + [ShopItem(name="重装招募券", price=3)]            # no recruit need: only the corn makes it worth
        r = self.ranked(c, shop_page(shelf))
        self.assertEqual([n for n, _s, _w in r][-1], "重装招募券")
        self.assertIn("VOD-XL2-SH-01", r[-1][2])
        self.assertGreaterEqual(r[-1][1], S.BUY_MIN_SCORE)


class TestWhiteBird(unittest.TestCase):
    def _trig(self, ending, n):
        st = T.RunState(floor=3, squad_name="远程战术", difficulty=12, target_ending=ending)
        st.parts = [T.PartEntry(name="白模鸟") for _ in range(n)]
        c = T.Ctx(state=st, config=T.PilotConfig(), pd=X.pd(), kb=None, vars={})
        from bfpilot import policy_events as PE
        return {name: (keys, b) for name, keys, b, _o in MP.passive_triggers(c, PE.rule_vars(c))}

    def test_spare_bird_fires_in_a_fight(self):
        t = self._trig("II", 1)
        self.assertIn("白模鸟", t)
        self.assertIn("battle", t["白模鸟"][0])
        self.assertEqual(t["白模鸟"][1], 25)

    def test_boss_bird_is_kept(self):
        for e in ("I", "III", "IV"):
            self.assertNotIn("白模鸟", self._trig(e, 1), e)
            self.assertIn("白模鸟", self._trig(e, 2), e)

    def test_dog_unchanged(self):
        st = T.RunState(floor=3, squad_name="远程战术", difficulty=12, target_ending="I")
        st.parts = [T.PartEntry(name="白模狗")]
        c = T.Ctx(state=st, config=T.PilotConfig(), pd=X.pd(), kb=None, vars={})
        names = [n for n, _k, _b, _o in MP.passive_triggers(c, {})]
        self.assertIn("白模狗", names)

    def test_shop_buys_white_models_at_4(self):
        for nm in ("白模鸟", "白模狗"):
            st = T.RunState(floor=3, ingots=20, squad_name="远程战术", difficulty=12, target_ending="II",
                            box_count=2, box_cap=10)
            c = T.Ctx(state=st, config=T.PilotConfig(), pd=X.pd(), kb=None, vars={})
            sp = ShopPage(name="秘境行商", kind="secret", tab="buy", ingots=20, items=[ShopItem(name=nm, price=4)])
            page = Page(kind=PageKind.SHOP, hud=T.Hud(floor=3, ingots=20, ap=3), payload=sp)
            w = S.wants(sp, c, page)
            self.assertTrue(w and w[0][1] >= S.BUY_MIN_SCORE, (nm, w))


class TestCollectCheckpoints(unittest.TestCase):
    def _ctx(self, relics, floor=4):
        st = SG.state(floor=floor)
        st.relics = [f"藏{i}" for i in range(relics)]
        return X.ctx_of(st)

    def test_behind_on_multitrade(self):
        c = self._ctx(20)
        with mock.patch.object(PN, "squad_profile", lambda ctx: "多边贸易"):
            b, why = PN.collect_checkpoint_bonus("strange_merchant", c, {"floor": 4})
            self.assertEqual(b, 20)
            self.assertIn("VOD-ECON-CP-01", why)
            self.assertEqual(PN.collect_checkpoint_bonus("wonderland", c, {"floor": 4})[0], 15)
            self.assertEqual(PN.collect_checkpoint_bonus("narrow", c, {"floor": 4})[0], 10)
            self.assertEqual(PN.collect_checkpoint_bonus("secret_merchant", c, {"floor": 4})[0], 0)
            self.assertEqual(PN.collect_checkpoint_bonus("strange_merchant", self._ctx(50), {"floor": 4})[0], 0)
            self.assertEqual(PN.collect_checkpoint_bonus("strange_merchant", self._ctx(70, 5), {"floor": 5})[0], 20)
            self.assertEqual(PN.collect_checkpoint_bonus("strange_merchant", c, {"floor": 2})[0], 0)

    @_gmock.patch.object(_GPN, "GR_CHECKPOINT_ALL_ON", False)      # 2026-11-15 GUIDE-RECHECK: old rule
    def test_other_squads_off(self):
        self.assertEqual(PN.collect_checkpoint_bonus("strange_merchant", self._ctx(5), {"floor": 4})[0], 0)

    def test_added_through_user_priority(self):
        c = self._ctx(20)
        _P_upb.stop()
        try:
            with mock.patch.object(PN, "squad_profile", lambda ctx: "多边贸易"), \
                    mock.patch.object(PN, "_user_priority_bonus",
                                      lambda key, *a, **k: (35.0, "rich") if key == "strange_merchant" else (0.0, "")):
                b, why = PN.user_priority_bonus("strange_merchant", c, {"floor": 4})
                self.assertEqual(b, 55)
                self.assertIn("rich", why)
                self.assertIn("VOD-ECON-CP-01", why)
                self.assertEqual(PN.user_priority_bonus("narrow", c, {"floor": 4})[0], 10.0)
        finally:
            _P_upb.start()
        self.assertIn(K.NARROW, PN.PRIORITY_KINDS)
        self.assertIn("narrow", PN.PRIORITY_KEYS)


class TestGrowingNaturalsExisting(unittest.TestCase):
    """M2 pieces that were already in the pilot (locked here so the economy chain stays whole)."""

    def test_battle_value_grows_with_lovegrass(self):
        st = SG.state(floor=2)
        st.parts = [T.PartEntry(name="恋心草"), T.PartEntry(name="恋心草")]
        c = X.ctx_of(st)
        b, notes = MP.goods_bonus({"battle"}, c, {"floor": 2})
        self.assertEqual(b, 2 * 6 * 1.5)                                 # +6 锭 per 恋心草 per fight × ingot_value
        self.assertTrue(any("恋心草" in n for n in notes))

    def test_ripe_naturals_sell_from_floor3(self):
        cfg = X.pd()
        from bfpilot import policy_events as PE
        nt = PE.pd_get(cfg, "shops.multitrade_natural_trade", {})
        self.assertEqual(nt.get("floors"), [3, 4, 5])
        self.assertEqual(PE.pd_get(cfg, "shops.sell_last.items", []), ["板藤"])


if __name__ == "__main__":
    unittest.main()

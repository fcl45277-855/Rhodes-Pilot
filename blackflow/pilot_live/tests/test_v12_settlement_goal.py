"""VOD-XL-RS-01 + VOD-XL-EM-01 (血狼破军 BV18yM26MEzE; spec pilot_specs_pending/vod_learning/BV18yM26MEzE.json).

VOD-XL-RS-01 (0:14-0:32 「双黄店加一场居民据点是必打」, user 2026-11-13 「Yes, adopt 1」): on floors 3-5 the committed
floor plan includes one 居民据点 when it fits.  Soft-required (route_hints.settlement_goal, policy_overlays/
89_vod_xl_settlement_goal.json): the best plan with a 据点 is taken when it scores ≥ 85% of the best plan without;
otherwise the better plan stays and the reason / 清单 line says why.  Life ≤7 → goal off, 据点 forbidden (M-08 / H-06).

VOD-XL-EM-01 (0:00-0:14 「少打紧急…从三层开始比紧急收益高的节点太多了」, user 2026-11-13 「Yes, follow 血狼」):
USER-EM-01 (+20) only on floors 1-2; from floor 3 an ordinary 紧急's base is capped at 得偿所愿 (route_hints.
emergency_demotion, policy_overlays/89b_vod_xl_emergency.json); the 理想源 keeps its value; M-USER-EM-02 unchanged.

Offline only: hand-built MapView, policy_data.json + overlays through policy_common.PolicyData / derive_vars (the
engine.make_ctx path).  No daemon, no ark, no game input.
"""
import collections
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

from bfpilot import macroplan as MP  # noqa: E402
from unittest import mock as _gmock  # noqa: E402  2026-11-15 GUIDE-RECHECK switches: old tests keep the old rules
from bfpilot import policy_events as _GPE, policy_nodes as _GPN, policy_shop as _GPS  # noqa: E402,F401
from unittest import mock as _wmock  # noqa: E402  2026-11-15 WIN switches: old tests keep the old rules
from bfpilot import policy_events as _WPE, policy_loot as _WPL, policy_nodes as _WPN, policy_ops as _WPO, safety as _WSF  # noqa: E402,F401,E501
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import DecisionKind, GridMap, Hud, MapNode, MapView, NodeKind as K, RunState  # noqa: E402

O = "○"
S = '"居民"据点'
KIND = {"作战": K.BATTLE, "紧急作战": K.EMERGENCY, "险路尽头": K.DEAD_END, "得偿所愿": K.WISH, S: K.SETTLEMENT,
        "险路恶敌": K.BOSS, "秘境行商": K.SECRET_SHOP, "狭路相逢": K.NARROW, "误入奇境": K.WONDERLAND}


def view(cells, edges):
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


def state(floor=4, ap=3, life=12, squad="远程战术"):
    st = RunState(target_ending="I", difficulty=12, squad_name=squad, floor=floor, ap=ap, ingots=30, hope=6,
                  hope_max=10, move_mode="walk", box_count=0, box_cap=10)
    st.life, st.life_max, st.life_stale = life, max(life, 12), False
    st.parts = []
    st.squad = [T.OperatorEntry("机械师"), T.OperatorEntry("维什戴尔"), T.OperatorEntry("褐果")]
    st.relics = [f"藏品{i}" for i in range(40)]
    return st


def decide(mapdef, st):
    page = CH.map_page(view(*mapdef), Hud(floor=st.floor, ap=st.ap, ingots=st.ingots, move_mode="walk"))
    c = X.ctx_of(st, page)
    return PN.decide_map(page, c), c


# 2026-11-13: user_priority (+25 居民据点, overlay 95b) is off here so the VOD-XL-RS-01 goal is tested alone;
# test_v12_rich_shop_wonderland covers the bonus
_P_upb = mock.patch.object(PN, "user_priority_bonus", lambda *a, **k: (0.0, ""))


def setUpModule():                              # noqa: N802
    _P_upb.start()


def tearDownModule():                           # noqa: N802
    _P_upb.stop()


def goal_off():
    """The decision the pilot made before VOD-XL-RS-01."""
    return mock.patch.object(PN, "settlement_goal_active", lambda *a, **k: (False, "off"))


def plan_cells(d):
    pl = X.plan_lines(d).split("备注")[0].split("备选")[0]
    return [tuple(int(x) for x in m.split(",")) for m in re.findall(r"进 \S+?\((-?\d+,-?\d+)\)", pl)]


def committed(d):
    return (d.memo or {}).get(f"flags.{PN.FLOOR_PLAN_FLAG}") or {}


SET = (0, 1)
# Two exits.  Top: 得偿所愿 → ○ → 险路尽头 (the empty cell costs EMPTY_WALK_PENALTY).  Bottom: 据点 → 险路尽头.  Without
# the goal the top route wins by a little; the bottom one is within 15% → VOD-XL-RS-01 takes it.
CLOSE = ({(1, 0): "得偿所愿", (2, 0): O, (3, 0): "险路尽头", SET: S, (1, 1): "险路尽头"},
         [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((2, 0), (3, 0)), ((0, 0), SET), (SET, (1, 1))])
# Top: two 得偿所愿 then the 尽头; bottom: 据点 then a 尽头 — giving up the second 得偿 costs far more than 15%.
FAR = ({(1, 0): "得偿所愿", (2, 0): "得偿所愿", (3, 0): "险路尽头", SET: S, (1, 1): "险路尽头"},
       [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((2, 0), (3, 0)), ((0, 0), SET), (SET, (1, 1))])
SPUR = (1, 1)
# Floor 3: 得偿所愿 → boss, the 据点 on a spur off the 得偿 (4 AP: 得偿, 据点, back, boss; 3 AP: no room for it)
F3 = ({(1, 0): "得偿所愿", (2, 0): "险路恶敌", SPUR: S},
      [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((1, 0), SPUR)])


@_wmock.patch.object(_WSF, "WIN_LIFE_H06_ON", False)
class TestSettlementGoalData(unittest.TestCase):
    def test_rule_data(self):
        c = X.ctx_of(state())
        cfg = PN.settlement_goal_cfg(c)
        self.assertEqual(cfg.get("id"), "VOD-XL-RS-01")
        self.assertEqual(cfg.get("floors"), [3, 4, 5])
        self.assertEqual(cfg.get("max_value_loss"), 0.15)
        self.assertIn("BV18yM26MEzE 0:14", cfg.get("cite"))
        self.assertIn("Yes, adopt 1", cfg.get("user_approved"))
        self.assertEqual(PN.settlement_min_life(c), 8)                 # M-08 / H-06 unchanged

    def test_active(self):
        for fl in (3, 4, 5):
            self.assertTrue(PN.settlement_goal_active(X.ctx_of(state(floor=fl)), fl)[0], fl)
        for fl in (1, 2, 6):
            self.assertFalse(PN.settlement_goal_active(X.ctx_of(state(floor=fl)), fl)[0], fl)
        ok, why = PN.settlement_goal_active(X.ctx_of(state(life=7)), 4)
        self.assertFalse(ok)
        self.assertIn("M-08", why)
        self.assertTrue(PN.settlement_goal_active(X.ctx_of(state(life=8)), 4)[0])


@_wmock.patch.object(_WSF, "WIN_LIFE_H06_ON", False)
class TestSettlementGoalPlan(unittest.TestCase):
    @_gmock.patch.object(_GPE, "USER_LIFE_ALL_OFF_ON", False)      # 2026-11-15 GUIDE-RECHECK: old rule
    def test_floor4_close_plan_includes_settlement(self):
        with goal_off():
            d0, _c = decide(CLOSE, state(floor=4, ap=3))
        self.assertNotIn(SET, plan_cells(d0))                          # before: the top route
        d, _c = decide(CLOSE, state(floor=4, ap=3))
        self.assertEqual(d.kind, DecisionKind.ACT, d.question)
        self.assertIn(SET, plan_cells(d))
        self.assertIn("VOD-XL-RS-01", d.cites)
        self.assertIn("VOD-XL-RS-01 排进居民据点", d.reason)
        self.assertEqual(tuple(d.pending.data["cell"]), SET)
        rec = committed(d)
        self.assertIn("VOD-XL-RS-01", rec.get("line", ""))
        self.assertEqual(rec["legs"][0]["dst"], list(SET))

    def test_floor3_close_plan_includes_settlement(self):
        d, _c = decide(CLOSE, state(floor=3, ap=3))
        self.assertIn(SET, plan_cells(d))
        self.assertIn("VOD-XL-RS-01", d.cites)

    def test_already_planned_is_noted(self):
        # life 20: the 据点 alone outscores the top route, the plan took it without the goal
        with goal_off():
            d0, _c = decide(CLOSE, state(floor=4, ap=3, life=20))
        d, _c = decide(CLOSE, state(floor=4, ap=3, life=20))
        self.assertIn(SET, plan_cells(d))
        self.assertEqual(plan_cells(d), plan_cells(d0))
        self.assertIn("本层规划含居民据点", d.reason)

    def test_life7_no_settlement(self):
        d, _c = decide(CLOSE, state(floor=4, ap=3, life=7))
        self.assertNotIn(SET, plan_cells(d))
        self.assertNotIn("VOD-XL-RS-01", d.cites)
        self.assertIn("M-08", d.reason)
        self.assertIn("VOD-XL-RS-01 关", d.reason)
        _req = None
        c = X.ctx_of(state(floor=4, ap=3, life=7))
        self.assertLess(PN.pe.life_for_rules(c.state), PN.settlement_min_life(c))

    def test_floor2_unchanged(self):
        st = lambda: state(floor=2, ap=3)                               # noqa: E731
        d, _c = decide(CLOSE, st())
        with goal_off():
            d0, _c0 = decide(CLOSE, st())
        self.assertEqual(X.plan_lines(d), X.plan_lines(d0))
        self.assertEqual(d.cites, d0.cites)
        self.assertEqual(d.reason, d0.reason)
        self.assertNotIn("VOD-XL-RS-01", d.reason)

    def test_far_settlement_fallback_with_reason(self):
        with goal_off():
            d0, _c = decide(FAR, state(floor=4, ap=3))
        d, _c = decide(FAR, state(floor=4, ap=3))
        self.assertEqual(d.kind, DecisionKind.ACT, d.question)
        self.assertNotIn(SET, plan_cells(d))
        self.assertEqual(plan_cells(d), plan_cells(d0))                # the better plan, unchanged
        self.assertNotIn("VOD-XL-RS-01", d.cites)
        self.assertIn("不强求(VOD-XL-RS-01 软目标)", d.reason)
        self.assertIn("低 >15%", d.reason)
        ann = committed(d).get("announce", "")
        self.assertIn("清单未达成", ann)
        self.assertIn("居民据点", ann.split("清单未达成")[1])

    def test_floor3_settlement_fits_before_boss(self):
        d, _c = decide(F3, state(floor=3, ap=4))
        self.assertEqual(d.kind, DecisionKind.ACT, d.question)
        rec = committed(d)
        dsts = [tuple(lg["dst"]) for lg in rec["legs"]]
        self.assertIn(SPUR, dsts)
        self.assertEqual(rec["end"], "exit")
        self.assertEqual(tuple(rec["exit"]), (2, 0))                   # the boss stays the floor's only exit
        self.assertLess(dsts.index(SPUR), dsts.index((2, 0)))
        self.assertGreaterEqual(rec["ap_left"], 0)
        self.assertLessEqual(rec["ap_used"], 4)

    def test_floor3_no_room_before_boss(self):
        d, _c = decide(F3, state(floor=3, ap=3))
        self.assertEqual(d.kind, DecisionKind.ACT, d.question)
        rec = committed(d)
        self.assertNotIn(list(SPUR), [lg["dst"] for lg in rec["legs"]])
        self.assertEqual(tuple(rec["exit"]), (2, 0))
        self.assertIn("排不进", rec.get("announce", ""))

    def test_floor3_settlement_valued(self):
        c = X.ctx_of(state(floor=3))
        self.assertEqual(PN.settlement_goal_missing_value(c, 3), 75.0)
        self.assertIsNone(PN.settlement_goal_missing_value(X.ctx_of(state(floor=3, life=7)), 3))
        self.assertIsNone(PN.settlement_goal_missing_value(c, 1))
        self.assertFalse(PN.settlement_possible(3, c))                 # the H-06 凶戾 floor list is unchanged


# ---------------------------------------------------------------------------------------------------------- EM-01
def value(kind, floor, *, squad="远程战术", e2_six=True, utopia=False, life=12):
    st = state(floor=floor, squad=squad, life=life)
    c = X.ctx_of(st)
    v = PN.map_vars(c)
    v["floor"] = floor
    v["has_e2_six_star"] = e2_six
    gn = T.GNode(cell=(1, 0), kind=kind, label=kind.value)
    if utopia:
        v["_utopia_cells"] = {(1, 0)}
    return PN.node_value_why(gn, c, vars=v, steps=2)


class TestEmergencyDemotion(unittest.TestCase):
    def test_rule_data(self):
        c = X.ctx_of(state())
        cfg = PN.pe.pd_get(c.pd, PN.EMERGENCY_DEMOTION_KEY)
        self.assertEqual(cfg.get("id"), "VOD-XL-EM-01")
        self.assertEqual(cfg.get("max_base"), {"3": 40, "4": 45, "5": 45})
        self.assertIn("Yes, follow 血狼", cfg.get("cite"))
        for fl in (3, 4, 5):                                           # = 得偿所愿's base on the floor
            self.assertEqual(PN.emergency_base_cap(c, fl), PN._base_value(c.pd, fl, "wish"))
        self.assertIsNone(PN.emergency_base_cap(c, 2))

    def test_floors_1_2_keep_user_bonus(self):
        for fl in (1, 2):
            b, notes = MP.node_bonus(["emergency"], X.ctx_of(state(floor=fl)), {"floor": fl})
            self.assertTrue(any("USER-EM-01" in n for n in notes), (fl, notes))
            val, why = value(K.EMERGENCY, fl)
            self.assertIn("USER-EM-01", why)
            self.assertNotIn("VOD-XL-EM-01", why)

    def test_floor3_plus_no_bonus_and_below(self):
        for fl in (3, 4, 5):
            b, notes = MP.node_bonus(["emergency"], X.ctx_of(state(floor=fl)), {"floor": fl})
            self.assertFalse(any("USER-EM-01" in n for n in notes), (fl, notes))
        for fl in (3, 4):
            em, why = value(K.EMERGENCY, fl)
            self.assertIn("VOD-XL-EM-01", why)
            self.assertNotIn("USER-EM-01", why)
            for k in (K.SETTLEMENT, K.SECRET_SHOP):
                self.assertLess(em, value(k, fl)[0], (fl, k, why, value(k, fl)[1]))
            self.assertLessEqual(em, value(K.WISH, fl)[0], fl)
        # 树洞 / 狭路: base values (their own modifiers, e.g. M-16 红雾, can still zero them)
        c = X.ctx_of(state())
        for fl in (3, 4, 5):
            cap = PN.emergency_base_cap(c, fl)
            for key in ("wonderland", "narrow", "secret_merchant"):
                self.assertLess(cap, PN._base_value(c.pd, fl, key), (fl, key))
            self.assertLessEqual(cap, PN._base_value(c.pd, fl, "wish"))
            st5 = PN._base_value(c.pd, fl, "settlement")
            if st5 is not None:
                self.assertLess(cap, st5)

    def test_unknown_ominous_emergency_candidate_capped(self):
        c = X.ctx_of(state(floor=4))
        v, why = PN.unknown_prior(K.UNKNOWN_OMINOUS, None, 4, c, cands=["emergency"])
        self.assertAlmostEqual(v, 45 * PN.UNKNOWN_STAGE_DISCOUNT)

    def test_emergency_still_a_filler(self):
        em, why = value(K.EMERGENCY, 3)
        self.assertGreater(em, 0, why)
        # floor 4, 3 AP, an E2 6★ in the squad (M-USER-EM-02 off): only a 紧急 next to the way to the 尽头 → it is still
        # visited for value (not skipped for an empty walk)
        m = ({(1, 0): "紧急作战", (2, 0): "险路尽头"}, [((0, 0), (1, 0)), ((1, 0), (2, 0))])
        st = state(floor=4, ap=3)
        st.squad[1] = T.OperatorEntry("维什戴尔", promoted=True)
        d, _c = decide(m, st)
        self.assertEqual(d.kind, DecisionKind.ACT, d.question)
        self.assertIn((1, 0), plan_cells(d))
        self.assertIn("进 紧急作战(1,0)", X.plan_lines(d))
        self.assertNotIn("过渡 紧急作战", X.plan_lines(d))

    def test_emergency_ranks_below_settlement_in_route(self):
        # 1 AP to spend before the 尽头 on floor 4: 紧急 on one spur, 据点 on the other → the 据点
        m = ({(1, 0): "紧急作战", (2, 0): "险路尽头", (-1, 0): S, (-2, 0): "险路尽头"},
             [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((0, 0), (-1, 0)), ((-1, 0), (-2, 0))])
        with goal_off():
            d, _c = decide(m, state(floor=4, ap=2))
        self.assertIn((-1, 0), plan_cells(d))
        self.assertNotIn((1, 0), plan_cells(d))

    def test_utopia_source_unaffected(self):
        for fl in (3, 4):
            val, why = value(K.EMERGENCY, fl, utopia=True)
            self.assertNotIn("VOD-XL-EM-01 三层起普通紧急", why)
            self.assertIn("VOD-XL-EM-01-UT", why)                      # keeps the +20 USER-EM-01 used to give
        b, notes = MP.node_bonus(["emergency", "utopia_source"], X.ctx_of(state(floor=4)), {"floor": 4})
        self.assertTrue(any("VOD-XL-EM-01-UT" in n for n in notes), notes)
        b2, notes2 = MP.node_bonus(["battle", "utopia_source"], X.ctx_of(state(floor=4)), {"floor": 4})
        self.assertFalse(any("VOD-XL-EM-01-UT" in n for n in notes2), notes2)   # a 作战-type 理想源: as before
        b1, notes1 = MP.node_bonus(["emergency", "utopia_source"], X.ctx_of(state(floor=2)), {"floor": 2})
        self.assertTrue(any("USER-EM-01" in n and "UT" not in n for n in notes1), notes1)

    def test_m_user_em_02_unchanged(self):
        for fl in (4, 5):
            val, why = value(K.EMERGENCY, fl, e2_six=False)
            self.assertEqual(val, 0.0, why)
            self.assertIn("M-USER-EM-02", why)
        val3, _w = value(K.EMERGENCY, 3, e2_six=False)
        self.assertGreater(val3, 0)


if __name__ == "__main__":
    unittest.main()

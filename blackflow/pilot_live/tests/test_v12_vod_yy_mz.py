"""VOD learning 2026-11-13: 幻术杯 余余银 (BV1npW16tEU5, 多边贸易予愿 195 藏) + 绵阳怪兽 (BV1i8Wa6LE4k, 多边贸易机械师 114 藏).

Specs: pilot_specs_pending/vod_learning/BV1npW16tEU5.json / BV1i8Wa6LE4k.json; data policy_overlays/89f_vod_yy_mz.json.

Bugs:  BUG-MZ-01 种荚 natural · BUG-MZ-02 ctx.kb loads (rc_scrap item() only) · BUG-YY-01 shop visit key ·
       BUG-YY-02 (partial) 1 锭 沙盘β in Ⅳ · BUG-YY-03 MB2-038 ticket bonus scoped · BUG-YY-04 hammer refresh ×4 ·
       BUG-YY-05 溯源 without fog colour · BUG-YY-06 金色凝滞 dist_exit.
Rules: VOD-YY-RT-01 revisit when cash grew · VOD-YY-EV-03 湖中仙女 · VOD-YY-SH-02 low-life survival relics ·
       VOD-YY-END-01 floor-6 last shop (sell → deposit → rob hand-over) · VOD-MZ-RT-01 green shop from expected sales +
       re-plan on cash · VOD-MZ-EC-02 至宝指环 battles before the shop · VOD-MZ-SH-01 白模坎诺特 keeper fallback ·
       VOD-MZ-EC-01 moss pump (scoped).
Hard user rules re-checked here: 线人 unchanged, never withdraw, no 喷气背包 to shops, temporary 机械师 not formal.

Offline only: hand-built pages / states, policy_data.json + overlays.  No daemon, no ark, no game input.
"""
import json
import os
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
import test_v12_vod_economy as EC  # noqa: E402
import test_v12_vod_hx as HX  # noqa: E402

from bfpilot import engine as E  # noqa: E402
from unittest import mock as _gmock  # noqa: E402  2026-11-15 GUIDE-RECHECK switches: old tests keep the old rules
from bfpilot import policy_events as _GPE, policy_nodes as _GPN, policy_shop as _GPS  # noqa: E402,F401
from unittest import mock as _wmock  # noqa: E402  2026-11-15 WIN switches: old tests keep the old rules
from bfpilot import policy_events as _WPE, policy_loot as _WPL, policy_nodes as _WPN, policy_ops as _WPO, safety as _WSF  # noqa: E402,F401,E501
from bfpilot import macroplan as MP  # noqa: E402
from bfpilot import policy_events as PE  # noqa: E402
from bfpilot import policy_loot as L  # noqa: E402
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import policy_shop as S  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import ActKind, DecisionKind, Hud, Page, PageKind, ShopItem, ShopPage  # noqa: E402


def setUpModule():
    # the old 金色凝滞 rank (坐下休息 on Ⅳ) predates VOD-MG-EV-03 (多边贸易: +2 行动力 / 整理行囊; tests/test_v12_vod_mg.py)
    PN.SAFE_CORNER_MG = False


def tearDownModule():
    PN.SAFE_CORNER_MG = True

OVERLAY = os.path.join(PILOT, "policy_overlays", "89f_vod_yy_mz.json")


def strange_page(items, floor=4, cash=60, ap=3, **kw):
    sp = ShopPage(name="诡意行商", keeper="古怪商人坎诺特", kind="strange", tab="buy", ingots=cash, items=list(items),
                  sell_tab_xy=(100, 100), buy_tab_xy=(200, 100), leave_xy=(1200, 650), **kw)
    return Page(kind=PageKind.SHOP, scene="rogue_run", hud=Hud(floor=floor, ingots=cash, ap=ap), payload=sp)


def secret_page(items, floor=5, cash=82, ap=3, tab="buy"):
    sp = ShopPage(name="秘境行商·机械师的园圃", keeper="机械师", kind="secret", tab=tab, ingots=cash, items=list(items),
                  sell_tab_xy=(100, 100), buy_tab_xy=(200, 100), leave_xy=(1200, 650))
    return Page(kind=PageKind.SHOP, scene="rogue_run", hud=Hud(floor=floor, ingots=cash, ap=ap), payload=sp)


def ranked(page, st):
    return [(w[0].name, w[1], w[2]) for w in S.wants(page.payload, X.ctx_of(st, page), page)]


def score_of(page, st, name):
    for n, s, why in ranked(page, st):
        if n == name:
            return s, why
    return 0.0, ""


class TestOverlay(unittest.TestCase):
    def test_overlay_loads_and_cites_the_specs(self):
        meta = json.load(open(OVERLAY, encoding="utf-8"))["_meta"]
        self.assertIn("BV1npW16tEU5", meta["source"])
        self.assertIn("BV1i8Wa6LE4k", meta["source"])
        self.assertIn("VOD-YY-EV-01", meta["not_done"])                 # double-sandbox default: the user's call
        rep = []
        from bfpilot import policyload
        raw = policyload.load_policy_raw(report=rep)
        self.assertFalse([r for r in rep if "89f" in r], rep)
        self.assertTrue(raw["shops"]["strange_merchant"]["hammer_refresh"]["enabled"])
        self.assertIn("unknown", raw["wonderland_fog"])


# ================================================================================================ BUG-MZ-01 / MZ-02
class TestBugMZ01SeedPod(unittest.TestCase):
    def test_seed_pod_is_natural(self):
        self.assertEqual(L.item_category("种荚"), "natural")
        self.assertTrue(L.is_part(L.item_category("种荚")))

    def test_seed_pod_is_not_bought_as_an_off_table_relic(self):
        # V5b F5 黄店 (8680): 「买 种荚（6 锭，分 72）：表外藏品；收藏品数量优先」
        st = HX.run(floor=5, cash=100)
        s, why = score_of(secret_page([ShopItem("种荚", price=6)], cash=100), st, "种荚")
        self.assertNotIn("表外藏品", why)
        self.assertLess(s, 72)


class TestBugMZ02Kb(unittest.TestCase):
    def test_load_kb_returns_the_narrow_scrap_kb(self):
        kb = E.load_kb()
        self.assertIsNotNone(kb)
        self.assertEqual(kb.item("种荚")["scrap_type"], "GOODS")
        self.assertEqual(kb.item("“简易遥控器”")["scrap_type"], "MOVE")
        self.assertIsNone(kb.item("不存在的零件"))
        for name in ("identify_event", "event_options", "maa_default", "guide_advice", "relic_scores", "op", "stage"):
            self.assertFalse(hasattr(kb, name), name)                   # those decisions stay as before

    def test_static_tables_agree_with_the_db(self):
        # with the kb loaded nothing known changes category: every rc_scrap row matches the static tables
        kb = E.load_kb()
        want = {"MOVE": "move", "GOODS": "natural", "PASSIVE": "concept"}
        for name, row in kb._scrap.items():
            exp = "seed" if name == "种子" else want[row["scrap_type"]]
            self.assertEqual(L.item_category(name), exp, name)

    def test_kb_fallback_path_now_works(self):
        kb = E.load_kb()
        c = T.Ctx(state=T.RunState(), config=T.PilotConfig(), pd=X.pd(), kb=kb, vars={})
        # a 加工品-hinted card that is really a 概念体 (rc_scrap PASSIVE / 概念体) — the dead branch before
        self.assertEqual(L.item_category("白模鸟", c, hint="加工品"), "concept")
        with mock.patch.object(L, "NATURALS", set()):                  # a natural missing from the static table
            self.assertEqual(L.item_category("种荚", c), "natural")
            self.assertEqual(L.item_category("种荚"), "relic")         # without kb: the old fallback
        self.assertEqual(L.item_category("某个藏品", c), "relic")


# ================================================================================================ BUG-YY-01
class TestBugYY01VisitKey(unittest.TestCase):
    def test_suffix_and_short_names_are_one_visit(self):
        st = HX.run(floor=4)
        long_ = ShopPage(name="秘境行商·机械师的园圃", kind="secret")
        short = ShopPage(name="秘境行商", kind="secret")
        self.assertEqual(S._visit_key(long_, 4), S._visit_key(short, 4))
        st.flags["shop_visit"] = {"key": "4|秘境行商·机械师的园圃", "sell_checked": True, "seeds_done": True,
                                  "refreshes": 2, "bought": [], "sold": ["恋心草"]}    # an old-format key
        v = S._visit(X.ctx_of(st), short, 4)
        self.assertTrue(v["sell_checked"])
        self.assertTrue(v["seeds_done"])
        self.assertEqual(v["refreshes"], 2)
        self.assertNotEqual(S._visit_key(ShopPage(name="诡意行商", kind="strange"), 4), S._visit_key(short, 4))
        self.assertNotEqual(S._visit_key(short, 5), S._visit_key(short, 4))

    def test_sell_tab_then_buy_tab_does_not_loop(self):
        st = HX.run(floor=4, cash=40)
        sell = secret_page([], floor=4, cash=40, tab="sell")
        sell.payload.name = "秘境行商"                                 # ark's short read on the sell tab
        st.flags["shop_visit"] = {"key": "4|秘境行商·机械师的园圃", "sell_checked": True, "seeds_done": True,
                                  "rows_scrolled": False, "refreshes": 0, "bought": [], "sold": []}
        d = S.decide_shop(sell, X.ctx_of(st, sell))
        self.assertEqual(d.action.kind, ActKind.SHOP_TAB)
        st.flags["shop_visit"] = d.memo["flags.shop_visit"]
        buy = secret_page([], floor=4, cash=40)
        d2 = S.decide_shop(buy, X.ctx_of(st, buy))
        self.assertNotIn("进店先看售卖页", d2.reason)                   # was: back to the sell tab, 60+ times


# ================================================================================================ BUG-YY-02
@_wmock.patch.object(_WPE, "WIN_INFORMANT_ON", False)
class TestBugYY02SandboxBeta(unittest.TestCase):
    def test_iv_buys_a_one_ingot_beta(self):
        st = HX.run(floor=1, cash=25, ending="IV")
        s, why = score_of(strange_page([ShopItem("沙盘β", price=1)], floor=1, cash=25), st, "沙盘β")
        self.assertGreaterEqual(s, S.BUY_MIN_SCORE)
        self.assertIn("YY-EV-01", why)

    def test_scope(self):
        self.assertEqual(score_of(strange_page([ShopItem("沙盘β", price=1)], floor=1), HX.run(floor=1, ending="I"),
                                  "沙盘β")[0], 0.0)
        self.assertEqual(score_of(strange_page([ShopItem("沙盘β", price=8)], floor=1), HX.run(floor=1, ending="IV"),
                                  "沙盘β")[0], 0.0)
        self.assertNotIn("BUG-YY-02", score_of(strange_page([ShopItem("沙盘β", price=1)], floor=4),
                                               HX.run(floor=4, ending="IV"), "沙盘β")[1])
        held = HX.run(floor=1, ending="IV", relics=["沙盘α"])
        self.assertEqual(score_of(strange_page([ShopItem("沙盘β", price=1)], floor=1), held, "沙盘β")[0], 0.0)

    def test_informant_choice_unchanged(self):
        st = HX.run(floor=2, ending="IV", relics=["沙盘β"])
        r = HX.choose("线人", [("我受雇于梅兰德", "获得沙盘α"), ("我是一名独立探险家", "")], st)
        self.assertEqual(r[0], "我是一名独立探险家")                     # YY-EV-01 is the user's decision


# ================================================================================================ BUG-YY-03
class TestBugYY03TicketBonus(unittest.TestCase):
    def test_sniper_ticket_without_use_is_not_bought(self):
        # S00 F1 诡意行商 11:37: 予愿 (特种) already E2 → a 4 锭 狙击券 serves nothing
        st = HX.run(floor=1, cash=25)
        s, why = score_of(strange_page([ShopItem("狙击招募券", price=4)], floor=1, cash=25), st, "狙击招募券")
        self.assertLess(s, S.BUY_MIN_SCORE, why)
        self.assertNotIn("MB2-038", why)

    def test_bonus_kept_for_the_mechanist(self):
        ops = [T.OperatorEntry("机械师", promoted=False, source="recruit"),
               T.OperatorEntry("予愿安洁莉娜", promoted=True, source="recruit")]
        st = HX.run(floor=1, cash=25, ops=ops)
        s, why = score_of(strange_page([ShopItem("重装招募券", price=4)], floor=1, cash=25), st, "重装招募券")
        self.assertGreaterEqual(s, S.BUY_MIN_SCORE, why)

    def test_temporary_mechanist_does_not_count(self):
        ops = [T.OperatorEntry("机械师", promoted=False, source="support_temp", temp=True),
               T.OperatorEntry("予愿安洁莉娜", promoted=True, source="recruit")]
        st = HX.run(floor=1, cash=25, ops=ops)
        it = ShopItem("重装招募券", price=4)
        mb = (75.0, "多边攻略买单#4", ["macro_plan.shop_buy", "MB2-038"])
        self.assertTrue(S._ticket_bonus_gated(mb, it, X.ctx_of(st)))


# ================================================================================================ BUG-YY-04
class TestBugYY04HammerRefresh(unittest.TestCase):
    def _choice(self, relics, visit_refreshes, floor_refreshes=3, cash=300, floor=5, squad=HX.MB):
        st = HX.run(floor=floor, cash=cash, relics=relics, squad=squad)
        st.counters[f"shop_refresh_f{floor}_strange"] = floor_refreshes
        page = strange_page([], floor=floor, cash=cash, refresh_xy=(1000, 650), refresh_cost=20)
        return S._refresh_choice(page.payload, page, X.ctx_of(st, page), cash, floor, 0,
                                 {"refreshes": visit_refreshes})

    def test_hammer_refreshes_a_fourth_time(self):
        a, why, cites, cost = self._choice(["锈蚀的铁锤"], 3)
        self.assertIsNotNone(a, why)
        self.assertIn("VOD-YY-SH-01", cites)
        self.assertEqual(cost, 20)

    def test_cap_is_per_visit(self):
        a, why, _c, _cost = self._choice(["锈蚀的铁锤"], 0, floor_refreshes=4)     # the 2nd hammer shop of the floor
        self.assertIsNotNone(a, why)
        a, why, _c, _cost = self._choice(["锈蚀的铁锤"], 4)
        self.assertIsNone(a)
        self.assertIn("上限 4", why)

    def test_other_squads_too(self):
        a, why, _c, _cost = self._choice(["锈蚀的铁锤"], 1, squad="远程战术分队")
        self.assertIsNotNone(a, why)

    def test_without_hammer_old_caps(self):
        a, why, _c, _cost = self._choice([], 3, squad="远程战术分队")
        self.assertIsNone(a, why)

    def test_reserve_still_binds(self):
        st = HX.run(floor=5, cash=30, relics=["锈蚀的铁锤"])
        page = strange_page([], floor=5, cash=30, refresh_xy=(1000, 650), refresh_cost=20)
        a, why, _c, _cost = S._refresh_choice(page.payload, page, X.ctx_of(st, page), 30, 5, 12, {"refreshes": 1})
        self.assertIsNone(a)


# ================================================================================================ BUG-YY-05
PORTAL = [("或许该挑选一下", "消耗零件箱里的1件加工品，进入黑潭 ·标准引擎"),
          ("用这个会更好吗", "消耗零件箱里的1件加工品，进入黑潭 ·结构性原理"),
          ("不应该冒进", "多一事不如少一事")]


class TestBugYY05PortalWithoutFog(unittest.TestCase):
    def _choose(self, life=12, flags=None, parts=None):
        st = HX.run(floor=5, life=life, parts=parts if parts is not None else [
            T.PartEntry("标准引擎", "加工品", uses_left=3), T.PartEntry("结构性原理", "加工品", uses_left=3),
            T.PartEntry("气垫底座", "加工品", uses_left=2)])
        st.flags.update(flags if flags is not None else {"user_ok_event_battle": True})
        p = CH.event_page("溯源", PORTAL, ys=[157, 300, 440], description="黑潭在你面前翻涌",
                          hud=Hud(floor=5, ap=st.ap, ingots=st.ingots))
        return PE.choose(p.payload, X.ctx_of(st, p))

    def test_enters_with_the_cheapest_sacrifice(self):
        t, why, cites = self._choose()
        self.assertEqual(t, "或许该挑选一下", why)                     # 标准引擎, never 结构性原理
        self.assertIn("BUG-YY-05", cites)

    @mock.patch.object(PN, "USER_PORTAL_RELAX_ON", False)   # old behaviour (user 2026-11-14 portal gates off)

    def test_gates_unchanged(self):
        self.assertEqual(self._choose(life=5)[0], "不应该冒进")          # H-06 life ≤7
        self.assertEqual(self._choose(flags={"user_ok_event_battle": False})[0], "不应该冒进")
        thin = [T.PartEntry("标准引擎", "加工品", uses_left=1), T.PartEntry("结构性原理", "加工品", uses_left=1)]
        self.assertEqual(self._choose(parts=thin)[0], "不应该冒进")      # < 3 omni moves after the sacrifice

    def test_no_fog_flag_is_written(self):
        p = CH.event_page("溯源", PORTAL, ys=[157, 300, 440], description="黑潭")
        st = HX.run(floor=5, parts=[T.PartEntry("标准引擎", "加工品", uses_left=3)])
        st.flags["user_ok_event_battle"] = True
        r = PN.special_event(p, p.payload, X.ctx_of(st, p))
        self.assertNotIn("flags.wonderland_fog", (r.memo or {}) if r is not None else {})


# ================================================================================================ BUG-YY-06
CORNER = [("坐下休息", "获得3目标生命值上限"), ("抚摸静止的小动物", "获得2行动力"), ("整理行囊", "零件箱容量+1"),
          ("查看无人机", "获得高级物资配给券")]


def floor_mem(dist=5):
    fm = T.FloorMemory(floor=4, player_cell=(0, 0))
    fm.edges = [((i, 0), (i + 1, 0)) for i in range(dist)] + [((0, 0), (0, 1))]
    fm.exit_cells = [(dist, 0)]
    return fm


@_wmock.patch.object(_WPN, "WIN_CORNER_ON", False)
class TestBugYY06GoldenStasis(unittest.TestCase):
    def _choose(self, ap, dist=5):
        st = HX.run(floor=4, ending="IV")
        st.ap = ap
        st.floors["4"] = floor_mem(dist)
        p = CH.event_page("金色凝滞", CORNER, hud=Hud(floor=4, ap=ap, ingots=st.ingots))
        return PE.choose(p.payload, X.ctx_of(st, p))

    def test_dist_exit_is_computed(self):
        st = HX.run(floor=4)
        st.floors["4"] = floor_mem(5)
        self.assertEqual(PN.dist_to_exit(X.ctx_of(st), 4), 5)
        self.assertEqual(PN.map_vars(X.ctx_of(st))["dist_exit"], 5)
        st.floors["4"].edges = []                                       # no edges: column distance (lower bound)
        self.assertEqual(PN.dist_to_exit(X.ctx_of(st), 4), 5)

    def test_floor_start_takes_two_ap(self):
        t, why, _c = self._choose(ap=7)                                 # 余余银 58:47: AP 7 at floor 4's first step
        self.assertEqual(t, "抚摸静止的小动物", why)
        self.assertNotIn("缺['dist_exit']", why)

    def test_plenty_of_ap_keeps_the_old_rank(self):
        t, why, _c = self._choose(ap=12)
        self.assertEqual(t, "坐下休息", why)                            # 「目标生命上限+3」 (target Ⅳ) as before


# ================================================================================================ VOD-YY-RT-01
class TestRevisitWhenCashGrew(unittest.TestCase):
    def _ctx(self, cash, rec_cash=24):
        st = HX.run(floor=4, cash=cash)
        fm = T.FloorMemory(floor=4, player_cell=(0, 0))
        fm.shops["2,1"] = T.ShopMemo(kind="secret", cell=(2, 1), visits=1)
        st.floors["4"] = fm
        st.flags["shop_left_wanted"] = {"4|2,1": {"cash": rec_cash, "wanted": ["重弹簧", "小八界"], "min_price": 4,
                                                  "kind": "secret"}}
        return X.ctx_of(st)

    def test_bonus_after_the_sale_money(self):
        c = self._ctx(93)
        b, why = MP.revisit_cash_bonus((2, 1), c, {"floor": 4, "cash": 93})
        self.assertEqual(b, 60.0)
        self.assertIn("VOD-YY-RT-01", why)
        v, vwhy = MP.shop_revisit_value("secret_merchant", (2, 1), c, {"floor": 4, "cash": 93})
        self.assertGreaterEqual(v, 60.0)
        self.assertIn("回店买", vwhy)

    def test_no_bonus_without_new_money(self):
        c = self._ctx(40)
        self.assertEqual(MP.revisit_cash_bonus((2, 1), c, {"floor": 4, "cash": 40})[0], 0.0)

    def test_revisited_once_only(self):
        c = self._ctx(93)
        c.state.floors["4"].shops["2,1"].visits = 2
        self.assertEqual(MP.shop_revisit_value("secret_merchant", (2, 1), c, {"floor": 4, "cash": 93})[0], 0.0)

    def test_leave_records_what_was_not_affordable(self):
        st = T.RunState(floor=2, ingots=0, squad_name="远程战术分队", difficulty=12, target_ending="II")
        st.floors["2"] = T.FloorMemory(floor=2, player_cell=(3, 1))
        page = strange_page([ShopItem("沙盘β", price=1)], floor=2, cash=0)
        st.flags["shop_visit"] = {"key": "2|诡意行商", "sell_checked": True, "seeds_done": True,
                                  "rows_scrolled": False, "refreshes": 0, "bought": [], "sold": [],
                                  "refresh_done": True, "fund_done": True}
        d = S.decide_shop(page, X.ctx_of(st, page))
        self.assertEqual(d.action.kind, ActKind.LEAVE, d.reason)
        rec = d.memo["flags.shop_left_wanted"]["2|3,1"]
        self.assertEqual((rec["cash"], rec["wanted"], rec["min_price"]), (0, ["沙盘β"], 1))


# ================================================================================================ VOD-YY-EV-03
LAKE = [("上前看看", "到底是什么事"), ("不理会她", "多一事不如少一事")]


@_wmock.patch.object(_WPE, "WIN_LIFE_OFF_ON", False)
class TestLakeFairy(unittest.TestCase):
    def test_pays_and_fights(self):
        st = HX.run(floor=4, cash=5, life=12)
        st.flags["user_ok_event_battle"] = True
        self.assertEqual(HX.choose("湖中仙女", LAKE, st)[0], "上前看看")
        st2 = HX.run(floor=4, cash=5, life=12)                         # default: life >7 and an E2 carry (予愿)
        self.assertEqual(HX.choose("湖中仙女", LAKE, st2)[0], "上前看看")

    def test_gates(self):
        for kw, flags in (({"life": 5}, {}), ({"cash": 2}, {}), ({}, {"user_ok_event_battle": False})):
            st = HX.run(floor=4, **{"cash": 5, "life": 12, **kw})
            st.flags.update(flags)
            self.assertEqual(HX.choose("湖中仙女", LAKE, st)[0], "不理会她", (kw, flags))


# ================================================================================================ VOD-YY-SH-02
class TestLowLifeSurvival(unittest.TestCase):
    def test_life_one_buys_the_dictionary_first(self):
        st = HX.run(floor=4, cash=22, life=1)
        s, why = score_of(strange_page([ShopItem("染血辞典", price=12)], floor=4, cash=22), st, "染血辞典")
        self.assertGreaterEqual(s, S.CRITICAL_SCORE)
        self.assertIn("VOD-YY-SH-02", why)
        st16 = HX.run(floor=4, cash=22, life=2)
        s16, _w = score_of(strange_page([ShopItem("药枚", price=16)], floor=4, cash=22), st16, "药枚")
        self.assertGreaterEqual(s16, S.CRITICAL_SCORE)                   # the 16-锭 cap does not apply

    def test_healthy_unchanged(self):
        st = HX.run(floor=4, cash=22, life=12)
        _s, why = score_of(strange_page([ShopItem("染血辞典", price=12)], floor=4, cash=22), st, "染血辞典")
        self.assertNotIn("VOD-YY-SH-02", why)


# ================================================================================================ VOD-YY-END-01
class TestFinalShopRob(unittest.TestCase):
    def _decide(self, cash, flags=None, ahead=None):
        st = HX.run(floor=6, cash=cash, life=30)
        st.flags["shop_visit"] = {"key": "6|诡意行商", "sell_checked": True, "seeds_done": True,
                                  "rows_scrolled": False, "refreshes": 0, "bought": [], "sold": []}
        st.flags.update(flags or {})
        if ahead is not None:
            st.flags["plan_ahead"] = {"floor": 6, "shops": ahead, "items": {}}
        page = strange_page([ShopItem("测试藏品甲", price=8)], floor=6, cash=cash, poke_xy=(640, 400),
                            investment_xy=(1180, 80), investment_balance=500)
        return S.decide_shop(page, X.ctx_of(st, page))

    def test_hands_the_rob_to_the_user(self):
        d = self._decide(20)
        self.assertEqual(d.kind, DecisionKind.STOP)
        self.assertIn("VOD-YY-END-01", d.cites)
        self.assertIn("试探性碰碰商品", d.question)
        self.assertTrue(d.memo.get("flags.final_rob_asked_f6"))
        self.assertIsNone(d.action)                                      # never a POKE tap by the pilot

    def test_deposit_first_never_withdraw(self):
        d = self._decide(100)
        self.assertEqual(d.kind, DecisionKind.ACT)
        self.assertEqual(d.action.kind, ActKind.INVEST_DEPOSIT)            # 金乌 CIV-61 30 锭, deposit only
        self.assertNotIn("提取", d.action.target or "")
        self.assertIn("VOD-YY-END-01", d.cites)

    def test_hoard_cup_note(self):
        st_relics = HX.run(floor=6, cash=20, life=30, relics=["金酒之杯"])
        st_relics.flags["shop_visit"] = {"key": "6|诡意行商", "sell_checked": True, "seeds_done": True,
                                         "refreshes": 0, "bought": [], "sold": []}
        page = strange_page([], floor=6, cash=20, poke_xy=(640, 400))
        d = S.decide_shop(page, X.ctx_of(st_relics, page))
        self.assertIn("金酒之杯", d.question)

    def test_asked_once_and_not_before_the_last_shop(self):
        d = self._decide(20, flags={"final_rob_asked_f6": True})
        self.assertNotEqual(d.kind, DecisionKind.STOP)
        d2 = self._decide(20, ahead=[{"kind": "诡意行商", "cell": [1, 0]}, {"kind": "诡意行商", "cell": [4, 0]}])
        self.assertFalse(d2.kind == DecisionKind.STOP and "VOD-YY-END-01" in d2.cites)
        st = HX.run(floor=5, cash=20)
        st.flags["shop_visit"] = {"key": "5|诡意行商", "sell_checked": True, "seeds_done": True, "refreshes": 0,
                                  "bought": [], "sold": []}
        page = strange_page([], floor=5, cash=20, poke_xy=(640, 400))
        self.assertNotIn("VOD-YY-END-01", S.decide_shop(page, X.ctx_of(st, page)).cites)


# ================================================================================================ VOD-MZ-RT-01
class TestGreenShopFromExpectedSales(unittest.TestCase):
    def test_unknown_values_count_as_expected_income(self):
        st = EC.state(floor=4, cash=27, parts=[("多生苔藓", None), ("恋心草", 40)])
        c = X.ctx_of(st)
        c.vars["valuation"] = 250
        m = PN.strange_goal_money(c, 4, {"cash": 27})
        self.assertTrue(m["unknown"])
        self.assertGreaterEqual(m["direct"], 27 + 125)                 # known 40, 0.5 × 估价 250
        self.assertIn("VOD-MZ-RT-01", m["text"])

    @_gmock.patch.object(_GPS, "GR_F3_STRANGE_BUYS_NAT_ON", False)  # 2026-11-15 GUIDE-RECHECK: old rule
    def test_known_values_unchanged(self):
        m = PN.strange_goal_money(X.ctx_of(EC.state(floor=3, cash=20, parts=[("恋心草", 40)])), 3, {"cash": 20})
        self.assertEqual((m["direct"], m["via"]), (20, 60))

    def test_floor4_sale_money_replans_into_the_green_shop(self):
        # 绵阳怪兽 2:03:48: after the 黄店 sale (27 → 103 锭) the 诡意行商 3 steps away was no longer planned
        with EC._P_upb:
            d0, _c = EC.decide(EC.CLOSE, EC.state(floor=4, ap=3, cash=10))
            self.assertNotIn(EC.G, EC.visits(d0))                       # 10 锭 <25: the goal is not forced
            rec = EC.committed(d0)
            self.assertEqual(rec.get("cash"), 10)
            st = EC.state(floor=4, ap=3, cash=103)
            st.flags[PN.FLOOR_PLAN_FLAG] = rec
            d, _c = EC.decide(EC.CLOSE, st)
        self.assertIn(EC.G, EC.visits(d))
        self.assertIn("VOD-MZ-RT-01", d.reason)
        self.assertIn("VOD-ECON-GS-01", d.cites)

    def test_no_replan_without_the_goal_money(self):
        with EC._P_upb:
            d0, _c = EC.decide(EC.CLOSE, EC.state(floor=4, ap=3, cash=10))
            st = EC.state(floor=4, ap=3, cash=20)
            st.flags[PN.FLOOR_PLAN_FLAG] = EC.committed(d0)
            d, _c = EC.decide(EC.CLOSE, st)
        self.assertNotIn("VOD-MZ-RT-01", d.reason)
        self.assertIn("按本层规划继续", d.reason)


# ================================================================================================ VOD-MZ-EC-02
class TestRingBattlesBeforeShop(unittest.TestCase):
    def _gates(self, relics, floor=6):
        st = HX.run(floor=floor, relics=relics)
        c = X.ctx_of(st)
        return [g for g in MP.order_gates(c, floor, {**PE.rule_vars(c), "floor": floor}) if "VOD-MZ-EC-02" in g[2]]

    def test_gate_with_ring(self):
        g = self._gates(["至宝指环"])
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0][0], {"strange_merchant"})
        self.assertEqual(g[0][1], {"battle", "emergency"})

    def test_scope(self):
        self.assertEqual(self._gates([]), [])
        self.assertEqual(self._gates(["至宝指环"], floor=5), [])


# ================================================================================================ VOD-MZ-SH-01
class TestKannoteKeeperFallback(unittest.TestCase):
    def _sells(self, ahead=None, items=(("板藤", 80), ("回声玉米", 40))):
        st = HX.run(floor=4, cash=16, parts=[T.PartEntry("白模坎诺特", "概念体"), T.PartEntry("板藤", "自然物", value=80),
                                             T.PartEntry("回声玉米", "自然物", value=40)])
        if ahead is not None:
            st.flags["plan_ahead"] = {"floor": 4, "shops": ahead, "items": {}}
        return HX.sells(list(items), st, visit={"refresh_done": True})

    def test_last_shop_sells_one_plank(self):
        out = self._sells()
        self.assertTrue(out)
        it, why, cites = out[0]
        self.assertEqual(it.name, "板藤")
        self.assertIn("VOD-MZ-SH-01", cites)

    def test_another_secret_shop_ahead_keeps_the_plank(self):
        out = self._sells(ahead=[{"kind": "秘境行商", "cell": [1, 0]}, {"kind": "秘境行商", "cell": [5, 0]}])
        self.assertFalse(any(it.name == "板藤" for it, _w, _c in out))

    def test_other_natural_still_first(self):
        out = self._sells(items=(("板藤", 80), ("恋心草", 60)))
        self.assertEqual(out[0][0].name, "恋心草")
        self.assertNotIn("VOD-MZ-SH-01", out[0][2])


# ================================================================================================ VOD-MZ-EC-01
def moss_state(n_moss=5, plank=False, cash=82, box_cap=14):
    parts = [T.PartEntry("多生苔藓", "自然物", value=85) for _ in range(n_moss)]
    if plank:
        parts.append(T.PartEntry("板藤", "自然物", value=80))
    return HX.run(floor=5, cash=cash, parts=parts, box_cap=box_cap)


class TestMossPump(unittest.TestCase):
    def test_cheap_parts_feed_the_moss(self):
        s, why = score_of(secret_page([ShopItem("鸣笛", price=2)]), moss_state(), "鸣笛")
        self.assertGreaterEqual(s, S.BUY_MIN_SCORE, why)
        self.assertTrue(why.startswith("苔藓涨估价"), why)

    def test_scope(self):
        for st in (moss_state(n_moss=3), moss_state(plank=True), moss_state(box_cap=6), moss_state(cash=5)):
            _s, why = score_of(secret_page([ShopItem("鸣笛", price=2)], cash=st.ingots), st, "鸣笛")
            self.assertFalse(why.startswith("苔藓涨估价"), why)
        _s, why = score_of(secret_page([ShopItem("浪花", price=6)]), moss_state(), "浪花")
        self.assertNotIn("VOD-MZ-EC-01", why)                            # 2–4 锭 only

    def test_moss_held_until_the_refreshes_are_done(self):
        st = moss_state()
        c = X.ctx_of(st)
        self.assertTrue(S.moss_pump_hold(c, {}, 82))
        self.assertFalse(S.moss_pump_hold(c, {"refresh_done": True}, 82))
        out = HX.sells([("多生苔藓", 85), ("多生苔藓", 85)], st, visit={})
        self.assertFalse(any(it.name == "多生苔藓" for it, _w, _c in out))
        self.assertFalse(S.moss_pump_hold(X.ctx_of(moss_state(n_moss=2)), {}, 82))   # MB2-135 unchanged


if __name__ == "__main__":
    unittest.main()

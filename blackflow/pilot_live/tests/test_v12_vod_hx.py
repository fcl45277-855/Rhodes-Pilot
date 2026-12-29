"""幻术杯 青岛萌香 BV1aqWa66EUV (多边贸易 予愿 N16 结局Ⅳ) — bugs + agreed proposals + 回滚文明 default (2026-11-13 20:30).

Spec: pilot_specs_pending/vod_learning/BV1aqWa66EUV.json; write-up knowledge/sources/BV1aqWa66EUV_幻术杯_青岛萌香_多边贸易予愿_vod决策.md.
Data: policy_overlays/89d_vod_hx.json.

BUG-HX-01  main_c falls back to policy_ops.main_carry (予愿 run: no 85-分 狙击券 「主C 维什戴尔」) (S05 / S07)
BUG-HX-02  多边 sell page sells the highest ripe 回声玉米, keeps a low one (S04s 37 / S09s 94; 解说 2:08:55, 2:51:06)
BUG-HX-03  临时中介所 defines want_promote_le5star (E12)
EC-01      ripe naturals (恋心草 8→70 …) sold at ≥30 on F3–5 (55:46–59:43)
EC-04      多边贸易 ≥100 锭: up to 4 诡意行商 refreshes on F3–5; others keep VOD-XL2-SHOP-02 (1:01:13)
END-01     floor 1 keeps 10 锭 for 谒日之祈 (10:25)
EV-01      沉寂之屋 多边: −2 生命 for 笼控器 only when ≥8 after (25:59, 59:23)
EV-02      无人商店 多边: 林中小手 beats the barrels / pry (22:15)
AP-01      简易遥控器 into the adjacent 狭路 (+3 AP) — route.py already plans it (1:42:39)
SUP-01     多边 N16 support 空间租赁, not 林间代步 (解说 2:36–2:38)
XBJ-01     no 小八界 while a landing may be a 制图桌 (33:39, 47:18)
USER-LG    回滚文明 / 失与得: 复原藏品, one collectible (§4.9 order), then 有点可疑; never 复原零件 (用户 2026-11-13 16:50)
USER-FS    文明开化 先行一步: a formal 机械师 first (用户 2026-11-13 「Yes, 机械师 first」)

Offline only: hand-built pages, policy_data.json + overlays + squad profile (policy_common.PolicyData / derive_vars).
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_c_helpers as CH  # noqa: E402
import test_v11_vod_jw_xh as X  # noqa: E402

from bfpilot import engine as E  # noqa: E402
from unittest import mock as _wmock  # noqa: E402  2026-11-15 WIN switches: old tests keep the old rules
from bfpilot import policy_events as _WPE, policy_loot as _WPL, policy_nodes as _WPN, policy_ops as _WPO, safety as _WSF  # noqa: E402,F401,E501
from bfpilot import policy_events as PE  # noqa: E402
from bfpilot import policy_loot as L  # noqa: E402
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import policy_ops as PO  # noqa: E402
from bfpilot import policy_shop as PS  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import Hud, NodeKind as K, RunState  # noqa: E402

MB = "多边贸易分队"


def run(squad=MB, floor=3, cash=50, life=12, parts=None, relics=None, ending="IV", ops=None, box_cap=14):
    st = RunState(target_ending=ending, difficulty=16, squad_name=squad, floor=floor, ap=4, ingots=cash, hope=6,
                  hope_max=10, move_mode="walk", box_cap=box_cap)
    st.life, st.life_max, st.life_stale = life, max(life, 4), False
    st.flags["lifegame_fin"] = True
    st.squad = list(ops if ops is not None else [T.OperatorEntry("机械师", promoted=True, source="recruit"),
                                                 T.OperatorEntry("予愿安洁莉娜", promoted=True, source="recruit")])
    st.parts = list(parts or [])
    st.box_count = len(st.parts)
    st.relics = list(relics or [])
    return st


def corn(n=1, value=None):
    return [T.PartEntry("回声玉米", "自然物", value=value) for _ in range(n)]


def choose(title, opts, st):
    p = CH.event_page(title, opts, ys=[120 + 100 * i for i in range(len(opts))],
                      hud=Hud(floor=st.floor, ap=st.ap, ingots=st.ingots))
    return PE.choose(p.payload, X.ctx_of(st, p))


def sell_page(items, kind="secret", floor=3, cash=50):
    sp = T.ShopPage(name="秘境行商" if kind == "secret" else "诡意行商", keeper="", kind=kind, tab="sell", ingots=cash,
                    investment_balance=500, investment_xy=(1180, 80), leave_xy=(60, 40))
    sp.items = [T.ShopItem(n, price=pr, sell=True, xy=(400 + 120 * i, 300)) for i, (n, pr) in enumerate(items)]
    return T.Page(kind=T.PageKind.SHOP, scene="rogue_run", hud=Hud(floor=floor, ingots=cash), payload=sp)


def sells(items, st, kind="secret", visit=None):
    page = sell_page(items, kind=kind, floor=st.floor, cash=st.ingots)
    return PS.sell_list(page.payload, X.ctx_of(st, page), page, visit or {})


# ================================================================================================ BUG-HX-01
class TestBugHX01MainC(unittest.TestCase):
    def test_yuyuan_is_main_c(self):
        c = X.ctx_of(run())
        self.assertEqual(L.main_c(c), "予愿安洁莉娜")
        score, why, _c = PS._plain_ticket_score("狙击招募券", c)
        self.assertLess(score, 85.0, why)
        self.assertNotIn("维什戴尔", why)

    def test_shop_does_not_dip_reserve_for_a_sniper_ticket(self):
        # S05 F3 诡意行商: 予愿 already E2 → no 85-分「主C 维什戴尔（狙击）还没招到」 ticket
        sp = T.ShopPage(name="诡意行商", keeper="", kind="strange", ingots=6, investment_balance=500,
                        investment_xy=(1180, 80), leave_xy=(60, 40))
        sp.items = [T.ShopItem("狙击招募券", price=4, xy=(535, 400))]
        page = T.Page(kind=T.PageKind.SHOP, scene="rogue_run", hud=Hud(floor=3, ingots=6), payload=sp)
        d = PS.decide_shop(page, X.ctx_of(run(cash=6), page))
        self.assertFalse(d.action is not None and d.action.kind == T.ActKind.BUY and "维什戴尔" in (d.reason or ""),
                         d.reason)

    def test_wisadel_run_unchanged(self):
        st = run(ops=[T.OperatorEntry("机械师", promoted=True, source="recruit")], squad="远程战术分队")
        c = X.ctx_of(st)
        self.assertEqual(L.main_c(c), "维什戴尔")
        self.assertEqual(PS._plain_ticket_score("狙击招募券", c)[0], 85.0)


# ================================================================================================ BUG-HX-02 / EC-01 / EC-02
class TestBugHX02RipeNaturals(unittest.TestCase):
    def test_f3_sells_highest_corn_keeps_the_rest(self):
        # S04s: 回声玉米 37 / 25 / 4 at the F3 黄店 (pilot: 「没有要卖的东西」)
        out = sells([("回声玉米", 37), ("回声玉米", 25), ("回声玉米", 4)], run(parts=corn(3)))
        self.assertTrue(out, "corn 37 not sold")
        self.assertEqual((out[0][0].name, out[0][0].price), ("回声玉米", 37))
        self.assertEqual(sum(1 for it, _w, _c in out if it.name == "回声玉米"), 1)
        self.assertIn("VOD-HX-EC-02", out[0][2])
        self.assertIn("BUG-HX-02", out[0][2])

    def test_f5_green_shop_sells_94(self):
        out = sells([("回声玉米", 94), ("回声玉米", 22)], run(floor=5, cash=121, parts=corn(2)), kind="strange")
        self.assertEqual((out[0][0].name, out[0][0].price), ("回声玉米", 94))

    def test_keep_one_corn_and_low_prices(self):
        self.assertFalse(any(it.name == "回声玉米" for it, _w, _c in sells([("回声玉米", 80)], run(parts=corn(1)))))
        self.assertFalse(any(it.name == "回声玉米" for it, _w, _c in
                             sells([("回声玉米", 25), ("回声玉米", 20)], run(parts=corn(2)))))

    def test_one_per_visit(self):
        visit = {"sold": ["回声玉米"]}
        out = sells([("回声玉米", 60), ("回声玉米", 50), ("回声玉米", 4)], run(parts=corn(3)), visit=visit)
        self.assertFalse(any(it.name == "回声玉米" for it, _w, _c in out))

    def test_lovegrass_rotation(self):
        st = run(parts=[T.PartEntry("恋心草", "自然物"), T.PartEntry("恋心草", "自然物")])
        out = sells([("恋心草", 70), ("恋心草", 20)], st)
        self.assertEqual((out[0][0].name, out[0][0].price), ("恋心草", 70))
        self.assertIn("VOD-HX-EC-01", out[0][2])

    def test_other_squads_and_floors_unchanged(self):
        self.assertFalse(any(it.name == "回声玉米" for it, _w, _c in
                             sells([("回声玉米", 90), ("回声玉米", 10)], run(squad="远程战术分队", parts=corn(2)))))
        self.assertFalse(any(it.name == "回声玉米" for it, _w, _c in
                             sells([("回声玉米", 90), ("回声玉米", 10)], run(floor=2, parts=corn(2)))))

    def test_sell_tab_checked(self):
        st = run(parts=corn(2))
        sp = T.ShopPage(name="秘境行商", kind="secret", tab="buy", ingots=50, sell_tab_xy=(1000, 135))
        page = T.Page(kind=T.PageKind.SHOP, scene="rogue_run", hud=Hud(floor=3, ingots=50), payload=sp)
        self.assertTrue(PS._should_check_sell(sp, page, X.ctx_of(st, page), {}))
        st2 = run(parts=corn(2, value=12))
        self.assertFalse(PS.ripe_natural_held(X.ctx_of(st2), 3))

    def test_data(self):
        cfg = PE.pd_get(X.pd(), PS.NATURAL_TRADE_KEY)
        self.assertEqual(cfg.get("ripe_min"), 30)
        self.assertEqual(cfg["items"]["回声玉米"]["keep_min"], 1)
        self.assertIn("55:46", cfg.get("cite"))


# ================================================================================================ BUG-HX-03
class TestBugHX03TempAgency(unittest.TestCase):
    OPTS = [("可靠的中介值得信任", "获得2希望，招募1名直升的医疗或狙击5星及以下干员"),
            ("合格的帮手应当仔细挑选", "随机获得一名6星临时招募干员"), ("前行的速度更重要", "获得1行动力")]

    def test_variable_defined(self):
        title, why, cites = choose("临时中介所", self.OPTS, run(floor=4))
        self.assertNotIn("缺变量", why)
        self.assertIn("want_promote_le5star", why)
        self.assertIn("BUG-HX-03", cites)
        self.assertEqual(title, "合格的帮手应当仔细挑选")            # team of 2 → short of people → 6★ 临时

    def test_flag_wins(self):
        st = run(floor=4)
        st.flags["want_promote_le5star"] = True
        self.assertEqual(choose("临时中介所", self.OPTS, st)[0], "可靠的中介值得信任")

    def test_unit(self):
        ev = CH.event_page("临时中介所", self.OPTS).payload
        ops = [T.OperatorEntry(n, promoted=True, source="recruit") for n in ("机械师", "予愿安洁莉娜", "酒神", "a", "b", "c")]
        c = X.ctx_of(run(floor=4, ops=ops))
        with unittest.mock.patch.object(PS, "useful_5stars_for", lambda ctx, cls: ["寒芒克洛丝"] if cls == "狙击" else []):
            ok, why = PE.want_promote_le5star(ev, c, {})
        self.assertTrue(ok, why)
        self.assertIn("寒芒克洛丝", why)


# ================================================================================================ EC-04
class TestEC04StrangeRefresh(unittest.TestCase):
    def _refresh(self, squad=MB, floor=4, cash=120, done=0):
        sp = T.ShopPage(name="诡意行商", keeper="", kind="strange", ingots=cash, investment_balance=500,
                        investment_xy=(1180, 80), leave_xy=(60, 40), refresh_xy=(1000, 100), refresh_cost=8)
        sp.items = [T.ShopItem("鸣笛", price=9, xy=(500, 400))]
        page = T.Page(kind=T.PageKind.SHOP, scene="rogue_run", hud=Hud(floor=floor, ingots=cash), payload=sp)
        st = run(squad=squad, floor=floor, cash=cash)
        st.counters[f"shop_refresh_f{floor}_strange"] = done
        return PS._refresh_choice(sp, page, X.ctx_of(st, page), cash, floor, 4)

    def test_multitrade_100_refreshes(self):
        for floor in (3, 4, 5):
            a, why, cites, _cost = self._refresh(floor=floor)
            self.assertIsNotNone(a, why)
            self.assertIn("VOD-HX-EC-04", cites)

    def test_limits(self):
        a, why, cites, _c = self._refresh(done=4)
        self.assertIsNone(a)
        self.assertIn("VOD-HX-EC-04", cites)
        a, _w, cites, _c = self._refresh(cash=90)
        self.assertIsNone(a)
        self.assertIn("VOD-XL2-SHOP-02", cites)
        a, _w, cites, _c = self._refresh(squad="远程战术分队", cash=160)
        self.assertIsNone(a)
        self.assertIn("VOD-XL2-SHOP-02", cites)
        self.assertNotIn("VOD-HX-EC-04", self._refresh(floor=6)[2])


# ================================================================================================ END-01
class TestEND01Floor1Prayer(unittest.TestCase):
    def test_floor1_hard_line_10(self):
        # 远程战术 (no floor-1 hard line before): 结局Ⅳ without 谒日之祈 → 10; with it / other endings → none
        sq = "远程战术分队"
        self.assertEqual(PS._reserve_hard(1, X.ctx_of(run(squad=sq, floor=1, cash=20))), 10)
        self.assertIsNone(PS._reserve_hard(1, X.ctx_of(run(squad=sq, floor=1, cash=20, relics=["谒日之祈"]))))
        self.assertIsNone(PS._reserve_hard(1, X.ctx_of(run(squad=sq, floor=1, cash=20, ending="I"))))
        c = X.ctx_of(run(floor=1, cash=20))                                     # 多边: max(its line, 10)
        self.assertGreaterEqual(PS._reserve_hard(1, c), 10)
        self.assertGreaterEqual(PS._reserve_base(T.ShopPage(name="秘境行商", kind="secret"), 1, c)[0], 10)

    def test_civ_keeps_20(self):
        self.assertEqual(PS._reserve_hard(1, X.ctx_of(run(squad="文明开化分队", floor=1, cash=30))), 20)
        self.assertEqual(PS.prayer_reserve(X.ctx_of(run(floor=2)), 2), 10)


# ================================================================================================ EV-01
@_wmock.patch.object(_WPE, "WIN_SILENT_ON", False)
class TestEV01SilentHouse(unittest.TestCase):
    OPTS = [("清理门上的人形藤蔓", "消耗2目标生命值，获得笼控器"), ("试图和人形藤蔓交流", "消耗8源石锭，获得笼控器"),
            ("离开", "多一事不如少一事")]

    def test_multitrade(self):
        self.assertEqual(choose("沉寂之屋", self.OPTS, run(floor=2, life=10, cash=40))[0], "清理门上的人形藤蔓")
        self.assertEqual(choose("沉寂之屋", self.OPTS, run(floor=2, life=9, cash=40))[0], "离开")
        self.assertEqual(choose("沉寂之屋", self.OPTS, run(floor=2, life=6, cash=40))[0], "离开")

    def test_other_squads_unchanged(self):
        sq = "远程战术分队"
        self.assertEqual(choose("沉寂之屋", self.OPTS, run(squad=sq, floor=2, life=12, cash=40))[0], "清理门上的人形藤蔓")
        self.assertEqual(choose("沉寂之屋", self.OPTS, run(squad=sq, floor=2, life=10, cash=40))[0], "试图和人形藤蔓交流")


# ================================================================================================ EV-02
class TestEV02ForestHand(unittest.TestCase):
    OPTS = [("搬一个大桶", "获得1件收藏品 ·岩角号"), ("搬两个小桶", "获得1件收藏品 ·林中小手"),
            ("先撬开木桶再说！", "消耗4源石锭，换一批更高级的收藏品")]

    def test_multitrade_takes_the_hand(self):
        title, why, cites = choose("无人商店", self.OPTS, run(floor=2, cash=40, parts=corn(11)))
        self.assertEqual(title, "搬两个小桶")
        self.assertIn("VOD-HX-EV-02", cites)

    def test_full_box_or_other_squad(self):
        self.assertNotEqual(choose("无人商店", self.OPTS, run(floor=2, cash=40, parts=corn(12)))[0], "搬两个小桶")
        self.assertEqual(choose("无人商店", self.OPTS, run(squad="远程战术分队", floor=2, cash=40, parts=corn(3)))[0],
                         "先撬开木桶再说！")

    def test_red_first(self):
        opts = [("搬一个大桶", "获得1件收藏品 ·悲伤的红")] + self.OPTS[1:]
        self.assertEqual(choose("无人商店", opts, run(floor=2, cash=40, parts=corn(3)))[0], "搬一个大桶")


# ================================================================================================ AP-01
class TestAP01RemoteIntoNarrow(unittest.TestCase):
    def test_remote_jumps_into_adjacent_narrow(self):
        X.KIND.setdefault("狭路相逢", K.NARROW)
        cells = {(1, 0): "狭路相逢", (2, 0): "作战", (3, 0): "作战", (4, 0): "险路尽头"}
        edges = [((0, 0), (1, 0)), ((1, 0), (2, 0)), ((2, 0), (3, 0)), ((3, 0), (4, 0))]
        st = run(floor=4, cash=40, parts=[T.PartEntry("简易遥控器", "加工品", uses_left=1),
                                          T.PartEntry("标准引擎", "加工品", uses_left=3)])
        page = CH.map_page(X._view(cells, edges), Hud(floor=4, ap=4, ingots=40, move_mode="walk"))
        d = PN.decide_map(page, X.ctx_of(st, page))
        first = X.plan_lines(d).split("1. ", 1)[1].split(" | ")[0]
        self.assertIn("简易遥控器", first)
        self.assertIn("狭路相逢(1,0)", first)
        self.assertIn("行动力+3", first)

        # With two additional profitable battles and no encounter on this map, the same
        # remote can open the side branch, then the route still gets the duel and reaches the exit.
        cells.update({(-1, 0): "作战", (-2, 0): "作战"})
        edges.extend([((0, 0), (-1, 0)), ((-1, 0), (-2, 0))])
        page = CH.map_page(X._view(cells, edges), Hud(floor=4, ap=4, ingots=40, move_mode="walk"))
        decision = PN.decide_map(page, X.ctx_of(st, page))
        plan = decision.memo["flags.floor_plan"]
        self.assertEqual(plan["legs"][0]["mode"], "简易遥控器")
        self.assertTrue({"狭路相逢", "作战"} <= {leg["label"] for leg in plan["legs"]})
        self.assertEqual(plan["end"], "exit")
        self.assertGreaterEqual(plan["ap_left"], 0)
        self.assertEqual(len({tuple(leg["dst"]) for leg in plan["legs"]}), len(plan["legs"]))


# ================================================================================================ SUP-01
class TestSUP01Support(unittest.TestCase):
    def _pick(self, squad, diff):
        st = run(squad=squad)
        st.difficulty = diff
        cards = T.CardsPage(step="选择支援", options=[T.CardOption(n, (200 + 280 * i, 467), "")
                                                  for i, n in enumerate(("调查预付款", "空间租赁", "林间代步"))])
        return PO.choose_card(cards, X.ctx_of(st))

    def test_multitrade_n16_space_rental(self):
        name, why, _c = self._pick(MB, 16)
        self.assertEqual(name, "空间租赁", why)
        st = run(squad=MB)
        st.flags["lifegame_fin"] = False                       # plain data (no 鳍 profile) agrees
        cards = T.CardsPage(step="选择支援", options=[T.CardOption("空间租赁", (200, 467), ""),
                                                  T.CardOption("林间代步", (480, 467), "")])
        self.assertEqual(PO.choose_card(cards, X.ctx_of(st))[0], "空间租赁")

    def test_tazu_still_forest_ride(self):
        # VOD-PM-SP-01 (2026-11-14) moved 踏足 to 空间租赁 via specs/squad_profile_踏足遍历.json (tests/test_v12_vod_pm.py);
        # this pins the 通用-only data (89d) with the sub-profile switched off
        from unittest import mock
        from bfpilot import profiles as PF
        with mock.patch.object(PF, "TAZU_SUB_ON", False):
            self.assertEqual(self._pick("踏足遍历分队", 10)[0], "林间代步")


# ================================================================================================ XBJ-01
class TestXBJ01Bagua(unittest.TestCase):
    def _graph(self, labels):
        nodes = {(0, 0): T.GNode((0, 0), K.PLAYER, "我")}
        for c, (kind, lab) in labels.items():
            nodes[c] = T.GNode(c, kind, lab)
        return T.FloorGraph(nodes=nodes, adj={}, player=(0, 0), anchor=None)

    def test_unlit_secret_or_table_blocks(self):
        c = X.ctx_of(run(floor=4))
        g = self._graph({(1, 0): (K.UNKNOWN_SECRET, "未知的诡秘"), (2, 0): (K.ENCOUNTER, "不期而遇")})
        self.assertIn("VOD-HX-XBJ-01", PN.bagua_blueprint_risk(g, [(1, 0)], [(1, 0)], c, 4))
        g2 = self._graph({(2, 0): (K.ENCOUNTER, "制图桌")})
        self.assertIn("制图桌", PN.bagua_blueprint_risk(g2, [(2, 0)], [], c, 4))

    def test_lit_floor_or_floor2_free(self):
        c = X.ctx_of(run(floor=4))
        g = self._graph({(2, 0): (K.ENCOUNTER, "不期而遇")})
        self.assertEqual(PN.bagua_blueprint_risk(g, [(2, 0)], [], c, 4), "")
        g2 = self._graph({(1, 0): (K.UNKNOWN_SECRET, "未知的诡秘")})
        self.assertEqual(PN.bagua_blueprint_risk(g2, [(1, 0)], [(1, 0)], c, 2), "")


# ================================================================================================ USER-LG (回滚文明 default)
LG_ENTRY = [("复原藏品", "拿出珍藏赞助研究"), ("复原零件", "拿出工具赞助研究"), ("离开", "多一事不如少一事")]
LG_AFTER = [("继续赞助它", "看看还能有什么把戏"), ("有点可疑", "见好就收")]
PARTS = [T.PartEntry("结构性原理", "加工品", uses_left=1), T.PartEntry("薄葬草", "自然物"), T.PartEntry("薄葬草", "自然物")]


class TestUserLossGainDefault(unittest.TestCase):
    def test_restore_collectible_picked(self):
        for title in ("回滚文明", "失与得"):
            for floor in (2, 3, 4):
                st = run(floor=floor, relics=["探测先锋", "蓝色丝巾"], parts=PARTS)
                t, why, cites = choose(title, LG_ENTRY, st)
                self.assertEqual(t, "复原藏品", (title, floor, why))
                self.assertIn("「探测先锋」", why)
                self.assertNotIn("结构性原理", why)
                self.assertIn("有点可疑", why)
                self.assertIn(PN.LG_USER_RULE, cites)

    def test_suspicious_after_one_trade(self):
        self.assertEqual(choose("回滚文明", LG_AFTER, run(relics=["探测先锋", "蓝色丝巾"]))[0], "有点可疑")

    def test_parts_option_never_chosen(self):
        st = run(relics=[], parts=PARTS)
        self.assertEqual(choose("回滚文明", LG_ENTRY, st)[0], "离开")
        for relics in ([], ["探测先锋"]):
            self.assertNotEqual(choose("回滚文明", LG_ENTRY, run(relics=relics, parts=PARTS))[0], "复原零件")
        only_parts_page = [("复原零件", "拿出工具赞助研究"), ("离开", "多一事不如少一事")]
        self.assertEqual(choose("回滚文明", only_parts_page, run(relics=["探测先锋"], parts=PARTS))[0], "离开")

    def test_order_follows_manual(self):
        c = X.ctx_of(run(relics=["蓝色丝巾", "沙盘β", "探测先锋", "失落之钥"]))
        names = [n for n, _w in PN.loss_gain_relic_order(c)]
        self.assertEqual(names[0], "探测先锋")
        self.assertIn("蓝色丝巾", names)
        self.assertNotIn("沙盘β", names)
        self.assertNotIn("失落之钥", names)                            # not used yet (指挥等级 <10)
        st = run(relics=["蓝色丝巾", "失落之钥"])
        st.command_level = 10
        names = [n for n, _w in PN.loss_gain_relic_order(X.ctx_of(st))]
        self.assertEqual(names, ["蓝色丝巾", "失落之钥"])
        self.assertEqual(PN.loss_gain_relic_order(X.ctx_of(run(relics=["残弩-新典训"]))), [])

    def test_user_may_allow_parts(self):
        st = run(relics=[], parts=PARTS)
        st.flags["loss_gain_parts_ok"] = True
        t, why, _c = choose("回滚文明", LG_ENTRY, st)
        self.assertIsNone(t)                                           # old flow: the user swaps
        self.assertIn("结构性原理", why)

    def test_memo_and_route_value(self):
        st = run(relics=["探测先锋"], parts=PARTS)
        res = PN._loss_gain(CH.event_page("回滚文明", LG_ENTRY).payload, X.ctx_of(st))
        self.assertEqual(res[3].get("flags.loss_gain_give"), "探测先锋")
        self.assertFalse(PN.map_vars(X.ctx_of(run(relics=[], parts=PARTS)))["loss_gain_has_trade"])
        self.assertTrue(PN.map_vars(X.ctx_of(st))["loss_gain_has_trade"])

    SWAP = ("失与得·交换页(收藏品): 从右侧的收藏品列表里选一个交出去, 换来一个随机收藏品 | 可交换3个(名字是按图标认的): "
            "蓝色丝巾@720,220 | 探测先锋(或 猎印 / 探测仪: 图标几乎一样)@840,220 | ?(最像 热水壶, 没认准)@960,220 | "
            "还没选: 点一个图标, 左下角会写出它的名字和效果 | 请选择@1050,594(灰的, 选了才变成“失去, 并等待”) | "
            "上一步@120,600(回到事件选项)")

    def test_swap_page_parse_and_handoff(self):
        sp = PN.loss_gain_swap_page([self.SWAP])
        self.assertEqual(sp["what"], "收藏品")
        self.assertEqual([n for n, _xy, _s in sp["items"]][:2], ["蓝色丝巾", "探测先锋"])
        self.assertEqual(sp["back_xy"], (120, 600))
        st = run(relics=["探测先锋", "蓝色丝巾"])
        st.flags.update({"loss_gain_give": "探测先锋", "loss_gain_give_order": ["探测先锋", "蓝色丝巾"]})
        msg = PN.loss_gain_swap_handoff([self.SWAP], st)
        self.assertIn("「探测先锋」", msg)
        self.assertIn("840,220", msg)
        self.assertIn("有点可疑", msg)
        parts_line = self.SWAP.replace("(收藏品)", "(零件)")
        self.assertIn("上一步", PN.loss_gain_swap_handoff([parts_line], st))
        self.assertIsNone(PN.loss_gain_swap_handoff(["别的页面"], st))

    def test_engine_hands_over_the_swap_page(self):
        st = run(relics=["探测先锋"])
        st.flags.update({"loss_gain_give": "探测先锋", "loss_gain_give_order": ["探测先锋"]})
        env = E.Env(client=None, state=st, config=T.PilotConfig(), pd=X.pd())
        page = T.Page(kind=T.PageKind.UNKNOWN, scene="rogue_run", info=[self.SWAP])
        d = E.builtin(env, page, E.make_ctx(env, page, 1))
        self.assertEqual(d.kind, T.DecisionKind.STOP)
        self.assertIn("840,220", d.question)
        self.assertIn(PN.LG_USER_RULE, d.cites)


# ================================================================================================ USER-FS (文明开化 机械师 first)
class TestCivForwardStepMechFirst(unittest.TestCase):
    def _st(self, floor, mech):
        ops = [mech, T.OperatorEntry("维什戴尔", promoted=False, source="recruit"),
               T.OperatorEntry("褐果", promoted=False, source="recruit")]
        return run(squad="文明开化分队", floor=floor, ops=ops, box_cap=10)

    def test_unpromoted_six_star_before_mechanic(self):
        for floor in (2, 3, 4):
            c = X.ctx_of(self._st(floor, T.OperatorEntry("机械师", promoted=False, source="recruit")))
            option, op, why, cites = PO.forward_step_option(c)
            self.assertEqual((option, op), ("尝试探索树的内部", "维什戴尔"), (floor, why))
            self.assertTrue(why)
            self.assertTrue(PN.map_vars(c)["forward_step_useful"], floor)

    def test_temporary_mechanic_profile_table(self):
        temp = T.OperatorEntry("机械师", promoted=False, source="support_temp")
        c2 = X.ctx_of(self._st(2, temp))
        option, op, why, _c = PO.forward_step_option(c2)
        self.assertNotEqual(op, "机械师", why)
        for floor in (3, 4):
            option, op, why, _c = PO.forward_step_option(X.ctx_of(self._st(floor, temp)))
            self.assertEqual(option, "休息", (floor, why))
            self.assertFalse(PN.map_vars(X.ctx_of(self._st(floor, temp)))["forward_step_useful"])

    def test_e2_mechanic_profile_table(self):
        c = X.ctx_of(self._st(3, T.OperatorEntry("机械师", promoted=True, source="recruit")))
        self.assertNotEqual(PO.forward_step_option(c)[1], "机械师")


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()

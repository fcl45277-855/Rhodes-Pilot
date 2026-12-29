"""Knowledge integration 2026-11-11, area shop_parts_relics (policy_overlays/30_shop.json + bfpilot/policy_shop.py).

Every test builds its Ctx on the overlay-loaded policy (policyload.load_policy_raw), the same data the live pilot uses,
and most compare against the bare policy_data.json so they fail when the overlay key or the code that reads it is gone.
Offline only: no ark port, no game input."""
import json
import os
import sys
import unittest

PILOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PILOT not in sys.path:
    sys.path.insert(0, PILOT)

from bfpilot import policy_loot as L        # noqa: E402
from unittest import mock as _wmock  # noqa: E402  2026-11-15 WIN switches: old tests keep the old rules
from bfpilot import policy_events as _WPE, policy_loot as _WPL, policy_nodes as _WPN, policy_ops as _WPO, safety as _WSF  # noqa: E402,F401,E501
from bfpilot import policy_ops as O         # noqa: E402
from bfpilot import policy_shop as S        # noqa: E402
from bfpilot import policyload as PL        # noqa: E402
from bfpilot import types as T              # noqa: E402
from bfpilot.types import ActKind, Page, PageKind, Pending, ShopItem, ShopPage  # noqa: E402

_RAW = None
_BARE = None



# 2026-11-12: these tests check single rules in isolation; the macro plan (overlay 47: guide synthesis, 收藏品数量
# objective, user 2026-11-12) is switched off here and tested in test_v09_macro_plan.
from unittest import mock as _mock_mp           # noqa: E402
from bfpilot import macroplan as _MP_mp         # noqa: E402
_P_mp = _mock_mp.patch.object(_MP_mp, "cfg", lambda ctx: {})
# 2026-11-13 VOD-YY-END-01 (overlay 89f): the floor-6 last-shop robbery hand-over is tested in test_v12_vod_yy_mz;
# here the old leave path (robbery note only) is checked in isolation
_P_rob = _mock_mp.patch.object(S, "_final_rob", lambda *a, **k: None)


def setUpModule():                              # noqa: N802
    _P_mp.start()
    _P_rob.start()
    S.CORN_KEEP_ON = False                      # VOD-QY-ECO-01 (overlay 89h) is tested in test_v12_vod_qy
    L.CONCEPT_SOON_ON = False                   # VOD-MG-LP-01 (overlay 89n) is tested in test_v12_concept_soon


def tearDownModule():                           # noqa: N802
    L.CONCEPT_SOON_ON = True
    S.CORN_KEEP_ON = True
    _P_rob.stop()
    _P_mp.stop()

def raw():
    global _RAW
    if _RAW is None:
        _RAW = PL.load_policy_raw()
    return _RAW


def bare():
    global _BARE
    if _BARE is None:
        with open(T.POLICY_DATA_PATH, encoding="utf-8") as f:
            _BARE = json.load(f)
    return _BARE


def ctx(pd=None, vars=None, **kw):
    return T.Ctx(state=T.RunState(**kw), config=T.PilotConfig(), pd=pd if pd is not None else raw(), kb=None,
                 vars=dict(vars or {}))


def op(name, promoted=False):
    return T.OperatorEntry(name=name, promoted=promoted)


def parts(*nv):
    return [T.PartEntry(name=x[0], value=x[1]) if isinstance(x, tuple) else T.PartEntry(name=x) for x in nv]


def shop_page(items, kind="secret", floor=3, ingots=50, ap=3, tab="buy", **kw):
    sp = ShopPage(name="秘境行商" if kind == "secret" else "诡意行商", kind=kind, tab=tab, ingots=ingots,
                  items=list(items), sell_tab_xy=(100, 100), buy_tab_xy=(200, 100), leave_xy=(1200, 650), **kw)
    return Page(kind=PageKind.SHOP, hud=T.Hud(floor=floor, ingots=ingots, ap=ap), payload=sp)


def score(page, c, name):
    it = next(i for i in page.payload.items if i.name == name)
    rv = L.relic_values([it.name], page, c, {it.name: it.effect}) if L.item_category(it.name, c) == "relic" else {}
    return S._score_item(it, page.payload, page, c, L.cash_of(page, c, page.payload.ingots), rv)


def sells(page, c, visit=None):
    return [it.name for it, _, _ in S.sell_list(page.payload, c, page, visit)]


def visit_for(page, floor, **extra):
    v = S._visit(ctx(), page.payload, floor)
    v.update({"sell_checked": True, "seeds_done": True})
    v.update(extra)
    return v


class TestOverlayFile(unittest.TestCase):
    def test_loads_clean_and_records_conflicts(self):
        rep = []
        r = PL.load_policy_raw(report=rep)
        self.assertEqual([x for x in rep if "30_shop" in x], [])
        joined = "\n".join(str(x) for x in r["conflicts"])
        for cid in ("C-SH-01", "C-SH-02", "C-SH-03", "C-SH-04", "C-SH-05", "C-SH-07", "C-SH-09", "C-SH-11"):
            self.assertIn(cid, joined)

    def test_user_rules_untouched(self):
        # H-02: the overlay never makes the investment usable; protected keys stay as the base file
        r = raw()
        self.assertEqual(r["shops"]["strange_merchant"]["investment"], bare()["shops"]["strange_merchant"]["investment"])
        self.assertEqual(r["skill_prefs"]["user_fixed"], bare()["skill_prefs"]["user_fixed"])
        self.assertEqual(r["shops"]["shop_robbery"]["活木"], bare()["shops"]["shop_robbery"]["活木"])

    def test_placeholders_replaced(self):
        r = raw()
        self.assertNotIn("医疗相关典训", r["relic_by_ending"]["I"]["want"])
        self.assertIn("医者-新典训", r["relic_by_ending"]["I"]["want"])
        self.assertNotIn("补充子弹类", r["relic_by_ending"]["III"]["want"])
        c = ctx(target_ending="III")
        self.assertIn("结局III想要", L.relic_values(["《雅集》"], None, c)["《雅集》"][1])
        c0 = ctx(pd=bare(), target_ending="III")
        self.assertNotIn("想要", L.relic_values(["《雅集》"], None, c0)["《雅集》"][1])


class TestRelicTiers(unittest.TestCase):
    def val(self, name, c):
        return L.relic_values([name], None, c)[name][0]

    def test_raw_eat_relics_ending_iv(self):
        for n in ("《杜林地上环游记》", "“小格兰法洛”", "荣耀套餐", "热水壶"):
            self.assertGreaterEqual(self.val(n, ctx(target_ending="IV")), 75.0, n)
            self.assertLess(self.val(n, ctx(pd=bare(), target_ending="IV")), 60.0, n)  # relic_eval 2026-12-03: a bare-table effect estimate may reach ~55 but stays below the good tier (60)
        self.assertLess(self.val("《杜林地上环游记》", ctx(target_ending="I")), 50.0)

    def test_snack_box_before_silver(self):
        c = ctx(squad=[op("凛御银灰")])
        self.assertGreaterEqual(self.val("零食盒", c), 60.0)
        self.assertLess(self.val("零食盒", ctx(squad=[op("凛御银灰", promoted=True)])), 50.0)
        self.assertLess(self.val("零食盒", ctx(pd=bare(), squad=[op("凛御银灰")])), 50.0)

    def test_arts_vuln_for_talulah(self):
        c = ctx(squad=[op("塔露拉")])
        self.assertGreaterEqual(self.val("璀璨悲泣", c), 60.0)
        self.assertGreaterEqual(self.val("皇帝的收藏", c), 60.0)
        self.assertLess(self.val("璀璨悲泣", ctx()), 50.0)

    def test_vanguard_relic_with_silver_hand(self):
        c = ctx(squad=[op("凛御银灰")], relics=["开拓之手"])
        self.assertGreaterEqual(self.val("钝爪-先机", c), 60.0)
        self.assertLess(self.val("钝爪-先机", ctx(squad=[op("凛御银灰")])), 50.0)

    def test_unknown_relics_now_valued(self):
        for n in ("圆石祭坛", "幸运饼干", "独奏八音盒", "微缩舞台模型"):
            self.assertGreaterEqual(self.val(n, ctx()), 60.0, n)
            self.assertLess(self.val(n, ctx(pd=bare())), 50.0, n)

    def test_effect_skip_in_shop(self):
        it = ShopItem(name="天穹尘埃", price=8, effect="远程干员在手动开启技能时，使攻击范围内的所有敌人浮空5秒")
        page = shop_page([it], kind="strange", floor=3, ingots=200)
        s, why, _ = score(page, ctx(), "天穹尘埃")
        self.assertLessEqual(s, 20.0)
        self.assertIn("跳过", why)
        ammo = ShopItem(name="传芳雕版", price=8, effect="干员开启弹药类技能后，每次造成伤害时，攻击力+2%")
        page = shop_page([ammo], kind="strange", floor=3, ingots=200)
        self.assertNotIn("跳过", score(page, ctx(), "传芳雕版")[1])                     # 维什戴尔 S3 = 弹药
        self.assertIn("跳过", score(page, ctx(vars={"main_c": "圣聆初雪"}), "传芳雕版")[1])


class TestStrangeShop(unittest.TestCase):
    def test_civ_floor1_nanny_ticket(self):
        page = shop_page([ShopItem(name="重装招募券", price=4)], kind="strange", floor=1, ingots=30)
        c = ctx(squad_name="文明开化", floor=1, hope=8)
        s, why, cites = score(page, c, "重装招募券")
        self.assertGreaterEqual(s, 84.0)
        self.assertIn("保姆", why)
        self.assertLess(score(page, ctx(pd=bare(), squad_name="文明开化", floor=1, hope=8), "重装招募券")[0], 50)
        self.assertLess(score(page, ctx(squad_name="文明开化", floor=1, hope=2), "重装招募券")[0], 50)   # 希望不够
        # already has a nanny → no extra ticket
        c2 = ctx(squad_name="文明开化", floor=1, hope=8, squad=[op("机械师")])
        with _mock_mp.patch.object(S, "ZS_SH01_ON", False):
            self.assertLess(score(page, c2, "重装招募券")[0], 50)
        # VOD-ZS-SH-01 (test_v12_vod_zs): the same ticket now promotes the formal, non-E2 机械师 (not a 2nd nanny)
        s2, why2, cites2 = score(page, c2, "重装招募券")
        self.assertIn("VOD-ZS-SH-01", cites2, why2)
        self.assertNotIn("保姆", why2)

    def test_civ_floor1_dianxun_only_for_nanny(self):
        page = shop_page([ShopItem(name="断杖-新典训", price=8)], kind="strange", floor=1, ingots=40)
        civ = ctx(squad_name="文明开化", floor=1, squad=[op("卡达")])
        self.assertEqual(score(page, civ, "断杖-新典训")[0], 0.0)
        self.assertEqual(S._dianxun_score("断杖-新典训", ctx(squad_name="远程战术", floor=1, squad=[op("卡达")]))[0], 0.0)
        page2 = shop_page([ShopItem(name="锈刃-新典训", price=8)], kind="strange", floor=1, ingots=40)
        civ2 = ctx(squad_name="文明开化", floor=1, squad=[op("结城理")])
        self.assertEqual(S._dianxun_score("锈刃-新典训", civ2)[0], 80.0)

    def test_double_sandbox_lost_constant(self):
        page = shop_page([ShopItem(name="沙盘α", price=1)], kind="strange", floor=2, ingots=30)
        c = ctx(target_ending="II", relics=["沙盘β"], flags={"plan_lost_constant": True})
        self.assertGreaterEqual(score(page, c, "沙盘α")[0], 85.0)
        self.assertEqual(score(page, ctx(target_ending="II", relics=["沙盘β"]), "沙盘α")[0], 0.0)

    def test_highroll_ending_iv_clears_floor5(self):
        page = shop_page([ShopItem(name="猎犬咖啡", price=16)], kind="strange", floor=5, ingots=120)
        hi = ctx(target_ending="IV", vars={"valuation": 750})
        lo = ctx(target_ending="IV", vars={"valuation": 400})
        self.assertGreaterEqual(score(page, hi, "猎犬咖啡")[0], 55.0)
        self.assertLessEqual(score(page, lo, "猎犬咖啡")[0], 40.0)

    def test_hot_kettle_dianxun_slot(self):
        page = shop_page([ShopItem(name="断杖-新典训", price=8)], kind="strange", floor=4, ingots=60)
        c = ctx(target_ending="IV", flags={"raw_eat_plan": True})
        s, why, _ = score(page, c, "断杖-新典训")
        self.assertGreaterEqual(s, S.BUY_MIN_SCORE)
        self.assertIn("热水壶", why)
        self.assertEqual(score(page, ctx(target_ending="IV"), "断杖-新典训")[0], 0.0)
        d = S.decide_shop(page, ctx(target_ending="IV", flags={"raw_eat_plan": True,
                                                              "shop_visit": visit_for(page, 4)}))
        self.assertEqual((d.action.kind, d.action.target), (ActKind.BUY, "断杖-新典训"))
        self.assertTrue(d.pending.data.get("kettle"))
        # the 0-eligible popup does not cancel this buy
        conf = Page(kind=PageKind.SHOP_CONFIRM, payload=T.ShopConfirm(op="buy", name="断杖-新典训", amount=8,
                                                                      ok_xy=(900, 500), cancel_xy=(400, 500),
                                                                      eligible=0))
        c2 = ctx(target_ending="IV", pending=Pending(kind="buy", target="断杖-新典训", ttl=2,
                                                     data=dict(d.pending.data)))
        self.assertEqual(S.decide_shop_confirm(conf, c2).action.kind, ActKind.CONFIRM_TRADE)

    def test_robbery_note_on_floor6_leave(self):
        page = shop_page([], kind="strange", floor=6, ingots=10, poke_xy=(640, 400))
        d = S.decide_shop(page, ctx(flags={"shop_visit": visit_for(page, 6)}))
        self.assertEqual(d.action.kind, ActKind.LEAVE)
        self.assertIn("活木", d.reason)
        self.assertIn("保险箱", d.reason)
        self.assertNotEqual(d.action.kind, ActKind.POKE)

    def test_robbery_stage_tip_in_handover(self):
        ft = raw()["formation_templates"]
        lines = O.template_extras(ctx(), ft, "活木")
        self.assertTrue(any("火力线" in x for x in lines))


class TestSecretShopBuy(unittest.TestCase):
    def test_spring_bagua_not_stacked(self):
        page = shop_page([ShopItem(name="重弹簧", price=3)], floor=2, ingots=40, ap=3)
        self.assertGreaterEqual(score(page, ctx(), "重弹簧")[0], 58.0)
        self.assertLessEqual(score(page, ctx(parts=parts("重弹簧")), "重弹簧")[0], 10.0)
        self.assertLessEqual(score(page, ctx(box_cap=10, box_count=9), "重弹簧")[0], 10.0)

    def test_guofu_buys_one_use_items(self):
        page = shop_page([ShopItem(name="报废轮子", price=3)], floor=2, ingots=40)
        self.assertGreaterEqual(score(page, ctx(relics=["果腹"]), "报废轮子")[0], 60.0)
        self.assertLess(score(page, ctx(), "报废轮子")[0], 50.0)

    def test_ending_iv_white_bird(self):
        page = shop_page([ShopItem(name="白模鸟", price=4), ShopItem(name="白模鱼", price=4)], floor=4, ingots=40)
        c = ctx(target_ending="IV")
        bird, fish = score(page, c, "白模鸟")[0], score(page, c, "白模鱼")[0]
        self.assertGreaterEqual(bird, S.BUY_MIN_SCORE)
        self.assertLess(bird, fish)                                      # 白模鱼 first (existing order)
        self.assertLess(score(page, ctx(pd=bare(), target_ending="IV"), "白模鸟")[0], S.BUY_MIN_SCORE)
        self.assertLess(score(page, ctx(target_ending="IV", parts=parts("涂装黎博利")), "白模鸟")[0], 50)
        self.assertEqual(raw()["part_value"]["concepts_by_ending"]["IV"][:2], ["白模鱼", "白模鸟"])

    def test_civ_ghost_white_bird_floor3(self):
        page = shop_page([ShopItem(name="白模鸟", price=4)], floor=3, ingots=40)
        c = ctx(squad_name="文明开化", target_ending="II", flags={"utopia_ghost_pending": True})
        self.assertGreaterEqual(score(page, c, "白模鸟")[0], 70.0)
        self.assertLess(score(page, ctx(squad_name="文明开化", target_ending="II"), "白模鸟")[0], 50.0)

    def test_white_kannote_buy(self):
        page = shop_page([ShopItem(name="白模坎诺特", price=4)], floor=3, ingots=40)
        c = ctx(parts=parts(("回声玉米", 62)))
        self.assertGreaterEqual(score(page, c, "白模坎诺特")[0], 60.0)
        self.assertLess(score(page, ctx(parts=parts(("回声玉米", 20))), "白模坎诺特")[0], 50.0)

    def test_plank_buys_cheap_parts_and_resells(self):
        page = shop_page([ShopItem(name="鸣笛", price=2)], floor=3, ingots=40, ap=0)
        c = ctx(parts=parts("板藤", "板藤"), box_cap=12, box_count=6)
        s, why, _ = score(page, c, "鸣笛")
        self.assertGreaterEqual(s, 55.0)
        self.assertTrue(why.startswith("板藤涨估价"))
        self.assertLess(score(page, ctx(box_cap=12, box_count=6), "鸣笛")[0], 50.0)
        expensive = shop_page([ShopItem(name="鸣笛", price=12)], floor=3, ingots=40, ap=0)
        self.assertLess(score(expensive, c, "鸣笛")[0], 55.0)                  # 12 > 4×2
        d = S.decide_shop(page, ctx(parts=parts("板藤", "板藤"), box_cap=12, box_count=6,
                                    flags={"shop_visit": visit_for(page, 3)}))
        self.assertEqual((d.action.kind, d.action.target), (ActKind.BUY, "鸣笛"))
        self.assertTrue(d.pending.data.get("plank"))
        # after the buy: leave step first goes back to the sell tab, where the part is resold
        v = visit_for(page, 3, plank_bought=["鸣笛"], bought=["鸣笛"], refresh_done=True)
        empty = shop_page([], floor=3, ingots=38, ap=0)
        d2 = S.decide_shop(empty, ctx(parts=parts("板藤", "板藤", "鸣笛"), flags={"shop_visit": v}))
        self.assertEqual(d2.action.kind, ActKind.SHOP_TAB)
        sell = shop_page([ShopItem(name="鸣笛", price=1, sell=True)], floor=3, ingots=38, tab="sell")
        self.assertEqual(sells(sell, ctx(), v), ["鸣笛"])
        self.assertEqual(sells(sell, ctx(), visit_for(sell, 3)), [])

    def test_late_floor5_only_move_items(self):
        page = shop_page([ShopItem(name="回声玉米", price=10), ShopItem(name="标准引擎", price=6)], floor=5,
                         ingots=80)
        self.assertLessEqual(score(page, ctx(), "回声玉米")[0], 40.0)
        self.assertGreaterEqual(score(page, ctx(), "标准引擎")[0], 75.0)
        self.assertGreater(score(page, ctx(pd=bare()), "回声玉米")[0], 40.0)

    def test_n9_tax_last_shop(self):
        page = shop_page([ShopItem(name="气垫底座", price=6)], floor=3, ingots=45, ap=1)
        legs = parts("标准引擎", "试作外骨骼")
        taxed = ctx(difficulty=10, parts=legs)
        names = {w[0].name: w for w in S.wants(page.payload, taxed, page)}
        self.assertGreaterEqual(names["气垫底座"][1], 55.0)
        self.assertIn("过层扣 10%", names["气垫底座"][2])
        self.assertLess(S._score_item(page.payload.items[0], page.payload, page, ctx(difficulty=7, parts=legs), 45,
                                      {})[0], 50.0)
        not_last = shop_page([ShopItem(name="气垫底座", price=6)], floor=3, ingots=45, ap=4)
        self.assertLess({w[0].name: w for w in S.wants(not_last.payload, taxed, not_last)}["气垫底座"][1], 50.0)
        # floor 4 keeps ≥51 for 传奇团伙
        f4 = shop_page([ShopItem(name="气垫底座", price=6)], floor=4, ingots=55, ap=1)
        self.assertLess({w[0].name: w for w in S.wants(f4.payload, taxed, f4)}["气垫底座"][1], 50.0)
        # leaving shows the expected loss
        d = S.decide_shop(shop_page([], floor=3, ingots=45, ap=1),
                          ctx(difficulty=10, flags={"shop_visit": visit_for(page, 3, refresh_done=True)}))
        self.assertIn("预计少 4 锭", d.reason)

    def test_revisit_backpack(self):
        page = shop_page([ShopItem(name="回声玉米", price=10)], floor=3, ingots=80)
        with _mock_mp.patch.object(L, "PH_BOX_ON", False):               # old behaviour (VOD-PH-BOX-01 off)
            base = {w[0].name: w[1] for w in S.wants(page.payload, ctx(box_cap=10, box_count=8), page)}
            held = {w[0].name: w[1] for w in S.wants(page.payload, ctx(box_cap=10, box_count=8,
                                                                        vars={"secret_revisit_planned": True}), page)}
        self.assertAlmostEqual(base["回声玉米"] - held.get("回声玉米", 0.0), 15.0)
        # VOD-PH-BOX-01: 8/10 = 2 free → a natural bought now would leave 1 → not bought at all
        new = {w[0].name: w[1] for w in S.wants(page.payload, ctx(box_cap=10, box_count=8), page)}
        self.assertNotIn("回声玉米", new)
        roomy = {w[0].name: w[1] for w in S.wants(page.payload, ctx(box_cap=10, box_count=7), page)}
        self.assertIn("回声玉米", roomy)


@_wmock.patch.object(_WPE, "WIN_LIFE_OFF_ON", False)
class TestSecretShopSell(unittest.TestCase):
    def sell_page(self, *items, floor=3, ingots=20):
        return shop_page([ShopItem(name=n, price=p, sell=True) for n, p in items], floor=floor, ingots=ingots,
                         tab="sell")

    def test_frost_tree_before_narrow_duel(self):
        page = self.sell_page(("霜晶树", 20))
        self.assertIn("霜晶树", sells(page, ctx(flags={"next_node_narrow_duel": True})))
        self.assertNotIn("霜晶树", sells(page, ctx(flags={"next_node_narrow_duel": True, "duel_sure": True})))
        self.assertIn("霜晶树", sells(page, ctx(flags={"next_node_settlement": True})))
        self.assertNotIn("霜晶树", sells(page, ctx()))

    def test_lovegrass_low_life(self):
        page = self.sell_page(("恋心草", 18))
        self.assertIn("恋心草", sells(page, ctx(life=6, life_stale=False)))
        self.assertNotIn("恋心草", sells(page, ctx(life=12, life_stale=False)))

    def test_truffle_sold_below_n9(self):
        page = self.sell_page(("光彩松露", 32))
        self.assertIn("光彩松露", sells(page, ctx(difficulty=7)))
        self.assertNotIn("光彩松露", sells(page, ctx(difficulty=10)))

    def test_vip_set_keeps_valuation(self):
        page = self.sell_page(("雾滚草", 30), ("血蕈", 40), floor=6)
        both = sells(page, ctx(vars={"valuation": 500}))
        self.assertEqual(set(both), {"雾滚草", "血蕈"})
        guarded = sells(page, ctx(relics=["树海贵宾套餐"], vars={"valuation": 290}))
        self.assertEqual(guarded, ["雾滚草"] if "雾滚草" in guarded else guarded)
        self.assertLessEqual(len(guarded), 1)
        self.assertEqual(sells(page, ctx(relics=["树海贵宾套餐"], vars={"valuation": 260})), [])

    def test_white_kannote_refresh_then_sell(self):
        page = self.sell_page(("雾滚草", 55), floor=6)
        c = ctx(parts=parts("白模坎诺特", ("雾滚草", 55)))
        self.assertEqual(sells(page, c, visit_for(page, 6)), [])            # refreshes not used yet
        lst = S.sell_list(page.payload, c, page, visit_for(page, 6, refresh_done=True))
        self.assertEqual(lst[0][0].name, "雾滚草")
        self.assertIn("白模坎诺特", lst[0][1])
        self.assertIn("雾滚草", sells(page, ctx(), visit_for(page, 6)))        # no kannote: floor-6 sell-out as before
        # leave step: refreshes done → back to the sell tab once
        buy = shop_page([], floor=6, ingots=10)
        d = S.decide_shop(buy, ctx(parts=parts("白模坎诺特", ("雾滚草", 55)), flags={"shop_visit": visit_for(buy, 6)}))
        self.assertEqual(d.action.kind, ActKind.SHOP_TAB)
        self.assertTrue(d.memo["flags.shop_visit"]["refresh_done"])
        v = dict(d.memo["flags.shop_visit"])
        d2 = S.decide_shop(page, ctx(parts=parts("白模坎诺特", ("雾滚草", 55)), flags={"shop_visit": v}))
        self.assertEqual((d2.action.kind, d2.action.target), (ActKind.SELL, "雾滚草"))
        self.assertTrue(d2.pending.data.get("kannote"))


class TestRefresh(unittest.TestCase):
    def test_n16_price_table(self):
        self.assertEqual(S.refresh_price_table(ctx(), 16), [8, 12, 16, 20])
        self.assertEqual(S.refresh_price_table(ctx(), 18), [8, 12, 16, 20])
        self.assertEqual(S.refresh_price_table(ctx(), 10), [4, 8, 12, 16])
        page = shop_page([ShopItem(name="鸣笛", price=9)], floor=3, ingots=60, refresh_xy=(1000, 100))
        # VOD-XL2-SHOP-02 (overlay 89c): no speculative refresh on floors 3-5 → the price table is checked with it off
        a, why, cites, cost = S._refresh_choice(page.payload, page, ctx(difficulty=16), 60, 3, 4)
        self.assertIsNone(a)
        self.assertIn("VOD-XL2-SHOP-02", cites)
        with _mock_mp.patch.object(S, "_no_midgame_refresh", lambda *a, **k: ""):
            a, why, cites, cost = S._refresh_choice(page.payload, page, ctx(difficulty=16), 60, 3, 4)
            self.assertEqual(cost, 8)
        a, why, cites, cost = S._refresh_choice(page.payload, page, ctx(pd=bare(), difficulty=16), 60, 3, 4)
        self.assertEqual(cost, 4)

    def test_floor3_light_refresh(self):
        page = shop_page([ShopItem(name="鸣笛", price=9)], floor=3, ingots=60, refresh_xy=(1000, 100))
        c = ctx(counters={"shop_refresh_f3_secret": 1})
        self.assertIsNone(S._refresh_choice(page.payload, page, c, 60, 3, 4)[0])       # VOD-XL2-SHOP-02 (89c)
        with _mock_mp.patch.object(S, "_no_midgame_refresh", lambda *a, **k: ""):
            self.assertIsNotNone(S._refresh_choice(page.payload, page, c, 60, 3, 4)[0])
        c2 = ctx(counters={"shop_refresh_f3_secret": 1}, vars={"remaining_high_value_nodes": 2})
        with _mock_mp.patch.object(S, "_no_midgame_refresh", lambda *a, **k: ""):
            a, why, _, _ = S._refresh_choice(page.payload, page, c2, 60, 3, 4)
        self.assertIsNone(a)
        self.assertIn("上限 1", why)


# ======================================================================================================================
# chunk 2/4 (src027–src040)
# ======================================================================================================================
def rval(name, c):
    return L.relic_values([name], None, c)[name][0]


class TestChunk2Relics(unittest.TestCase):
    def test_ending_iii_sp_relics(self):
        c = ctx(target_ending="III", squad=[op("酒神"), op("凯尔希·思衡托")])
        self.assertGreaterEqual(rval("支柱-勤奋", c), 60.0)
        self.assertGreaterEqual(rval("医者-妙手", c), 60.0)
        self.assertLess(rval("支柱-勤奋", ctx(target_ending="I", squad=[op("酒神")])), 50.0)
        self.assertLess(rval("支柱-勤奋", ctx(pd=bare(), target_ending="III", squad=[op("酒神")])), 50.0)
        # survival relics stay above damage / SP ones (want +15)
        self.assertGreater(rval("湖中神盾", c), rval("支柱-勤奋", c))

    def test_ending_iii_rat_line_avoid(self):
        self.assertLess(rval("天师锦囊", ctx(target_ending="III")), rval("天师锦囊", ctx(target_ending="I")) - 30)
        self.assertEqual(rval("天师锦囊", ctx(pd=bare(), target_ending="III")),
                         rval("天师锦囊", ctx(pd=bare(), target_ending="I")))

    def test_talulah_element_relics(self):
        main = ctx(squad=[op("塔露拉")], vars={"main_c": "塔露拉"})
        self.assertGreaterEqual(rval("“阿猛”", main), 90.0)
        self.assertGreaterEqual(rval("冰中火", main), 90.0)
        self.assertGreaterEqual(rval("赐福新生", main), 60.0)
        side = ctx(squad=[op("塔露拉")])
        self.assertGreaterEqual(rval("冰中火", side), 60.0)
        self.assertLess(rval("冰中火", side), 90.0)
        self.assertLess(rval("冰中火", ctx()), 50.0)
        self.assertLess(rval("冰中火", ctx(pd=bare(), squad=[op("塔露拉")], vars={"main_c": "塔露拉"})), 50.0)

    def test_foam_for_wang_and_horn_for_filter(self):
        self.assertGreaterEqual(rval("发泡胶", ctx(squad=[op("望")])), 60.0)
        self.assertLess(rval("发泡胶", ctx(squad=[op("望", promoted=True)])), 50.0)
        self.assertLess(rval("发泡胶", ctx(pd=bare(), squad=[op("望")])), 50.0)
        self.assertGreaterEqual(rval("异香角", ctx(flags={"relic_filter_mode": True})), 60.0)
        self.assertLess(rval("异香角", ctx()), 50.0)

    def test_ranged_initial_cost_relics(self):
        self.assertGreaterEqual(rval("人偶之家", ctx(squad_name="远程战术分队")), 60.0)
        # chunk 4: PRTS A 档 → 人偶之家对所有分队都是 good；裸 policy_data 里仍然不是
        self.assertLess(rval("人偶之家", ctx(pd=bare(), squad_name="远程战术分队")), 50.0)

    def test_stamp_card_ring_and_vip(self):
        self.assertGreaterEqual(rval("至宝指环", ctx(relics=["可疑的集点卡"], floor=3)), 60.0)
        self.assertGreaterEqual(rval("至宝指环", ctx(relics=["竞技场贵宾券"], floor=3)), 60.0)
        self.assertLess(rval("至宝指环", ctx(floor=3)), 50.0)
        # 16-锭 cap exemption in the green shop (floor 3, cash 100 < 340)
        page = shop_page([ShopItem(name="竞技场贵宾券", price=16)], kind="strange", floor=3, ingots=100)
        self.assertGreaterEqual(score(page, ctx(relics=["可疑的集点卡"], floor=3), "竞技场贵宾券")[0], 60.0)
        self.assertLess(score(page, ctx(floor=3), "竞技场贵宾券")[0], 50.0)

    def test_floor1_vip_exception(self):
        page = shop_page([ShopItem(name="竞技场贵宾券", price=16)], kind="strange", floor=1, ingots=60)
        self.assertGreaterEqual(score(page, ctx(squad_name="远程战术分队", floor=1), "竞技场贵宾券")[0], 60.0)
        self.assertEqual(score(page, ctx(squad_name="突击战术分队", floor=1), "竞技场贵宾券")[0], 0.0)
        self.assertEqual(score(page, ctx(pd=bare(), squad_name="远程战术分队", floor=1), "竞技场贵宾券")[0], 0.0)
        p40 = shop_page([ShopItem(name="竞技场贵宾券", price=16)], kind="strange", floor=1, ingots=40)
        self.assertGreaterEqual(score(p40, ctx(floor=1, flags={"sold_cage_f1": True}), "竞技场贵宾券")[0], 60.0)
        p30 = shop_page([ShopItem(name="竞技场贵宾券", price=16)], kind="strange", floor=1, ingots=30)
        self.assertEqual(score(p30, ctx(floor=1, flags={"sold_cage_f1": True}), "竞技场贵宾券")[0], 0.0)

    def test_cage_sale_sets_flag(self):
        page = shop_page([], floor=1, ingots=36)
        v = visit_for(page, 1)
        c = ctx(pending=Pending(kind="sell", target="笼控器", ttl=2,
                                data={"name": "笼控器", "price": 16, "ingots_before": 20, "stage": "confirmed"}),
                flags={"shop_visit": v})
        d = S.decide_shop(page, c)
        self.assertTrue(d.memo.get("flags.sold_cage_f1"))


class TestChunk2Shop(unittest.TestCase):
    def test_sandbox_alpha_pref_flag(self):
        page = shop_page([ShopItem(name="沙盘β", price=1)], kind="strange", floor=1, ingots=30)
        self.assertGreaterEqual(score(page, ctx(target_ending="II"), "沙盘β")[0], 85.0)          # default #67
        pref = ctx(target_ending="II", flags={"prefer_sandbox_alpha": True})
        s, why, _ = score(page, pref, "沙盘β")
        self.assertLess(s, S.BUY_MIN_SCORE)
        self.assertIn("沙盘α", why)
        f3 = shop_page([ShopItem(name="沙盘β", price=1)], kind="strange", floor=3, ingots=30)
        self.assertGreaterEqual(score(f3, pref, "沙盘β")[0], 85.0)                                 # fallback
        self.assertGreaterEqual(score(page, ctx(pd=bare(), target_ending="II",
                                                flags={"prefer_sandbox_alpha": True}), "沙盘β")[0], 85.0)

    def test_hammer_clear_thresholds(self):
        page = shop_page([ShopItem(name="猎犬咖啡", price=16)], kind="strange", floor=3, ingots=220)
        c = ctx(relics=["锈蚀的铁锤"], floor=3)
        s, why, _ = score(page, c, "猎犬咖啡")
        self.assertGreaterEqual(s, 55.0)
        self.assertIn("铁锤", why)
        self.assertLessEqual(score(page, ctx(floor=3), "猎犬咖啡")[0], 40.0)
        self.assertLessEqual(score(page, ctx(pd=bare(), relics=["锈蚀的铁锤"], floor=3), "猎犬咖啡")[0], 40.0)
        rp = shop_page([ShopItem(name="鸣笛", price=9)], kind="strange", floor=3, ingots=150, refresh_xy=(1000, 100),
                       refresh_cost=8)
        self.assertIsNone(S._refresh_choice(rp.payload, rp, c, 150, 3, 4)[0])          # VOD-XL2-SHOP-02 (89c)
        with _mock_mp.patch.object(S, "_no_midgame_refresh", lambda *a, **k: ""):
            self.assertIsNotNone(S._refresh_choice(rp.payload, rp, c, 150, 3, 4)[0])
            self.assertIsNone(S._refresh_choice(rp.payload, rp, ctx(floor=3), 150, 3, 4)[0])

    def test_elite_ticket(self):
        page = shop_page([ShopItem(name="精锐医疗招募券", price=4)], kind="strange", floor=1, ingots=40)
        s, why, _ = score(page, ctx(floor=1), "精锐医疗招募券")
        self.assertGreaterEqual(s, S.BUY_MIN_SCORE)
        self.assertLess(s, 70.0)                                   # not lifted to the floor-1 「为精二主C」 rank
        self.assertIn("5★", why)
        self.assertEqual(score(page, ctx(pd=bare(), floor=1), "精锐医疗招募券")[0], 0.0)
        have = ctx(floor=1, squad=[op(n) for n in S.useful_5stars_for(ctx(), "医疗")])
        self.assertEqual(score(page, have, "精锐医疗招募券")[0], 0.0)
        sn = shop_page([ShopItem(name="精锐狙击招募券", price=4)], kind="strange", floor=1, ingots=40)
        if not S.useful_5stars_for(ctx(), "狙击"):
            # 主C 维什戴尔已招到且精二：普通券部分不服务主C，5★ 部分也没有有用的狙击 → 0
            done = ctx(floor=1, squad=[op("维什戴尔", promoted=True)])
            self.assertEqual(score(sn, done, "精锐狙击招募券")[0], 0.0)

    def test_plank_bought_first(self):
        page = shop_page([ShopItem(name="标准引擎", price=6), ShopItem(name="板藤", price=8)], floor=3, ingots=40)
        c = ctx(box_cap=12, box_count=4, flags={"shop_visit": visit_for(page, 3)})
        d = S.decide_shop(page, c)
        self.assertEqual((d.action.kind, d.action.target), (ActKind.BUY, "板藤"))
        self.assertIn("涨价", d.reason)
        d0 = S.decide_shop(page, ctx(pd=bare(), box_cap=12, box_count=4, flags={"shop_visit": visit_for(page, 3)}))
        self.assertEqual(d0.action.target, "标准引擎")
        poor = shop_page([ShopItem(name="标准引擎", price=6), ShopItem(name="板藤", price=8)], floor=3, ingots=12)
        d2 = S.decide_shop(poor, ctx(box_cap=12, box_count=4, flags={"shop_visit": visit_for(poor, 3)}))
        self.assertEqual(d2.action.target, "标准引擎")             # cannot afford both → no reorder

    def test_agir_skip_when_rich_in_naturals(self):
        page = shop_page([ShopItem(name="涂装阿戈尔", price=4)], floor=3, ingots=40)
        base = ctx(vars={"loss_gain_ahead": True})
        self.assertGreaterEqual(score(page, base, "涂装阿戈尔")[0], 60.0)
        rich = ctx(vars={"loss_gain_ahead": True}, parts=parts("霜晶树", "霜晶树"))
        self.assertLess(score(page, rich, "涂装阿戈尔")[0], S.BUY_MIN_SCORE)
        corn = ctx(vars={"loss_gain_ahead": True}, parts=parts(*["回声玉米"] * 4))
        self.assertLess(score(page, corn, "涂装阿戈尔")[0], S.BUY_MIN_SCORE)
        self.assertGreaterEqual(score(page, ctx(pd=bare(), vars={"loss_gain_ahead": True},
                                                parts=parts("霜晶树", "霜晶树")), "涂装阿戈尔")[0], 60.0)

    def test_white_pool_note(self):
        page = shop_page([ShopItem(name="白模狗", price=4)], floor=3, ingots=40)
        self.assertIn("藏品池", score(page, ctx(flags={"relic_filter_mode": True}), "白模狗")[1])
        self.assertNotIn("藏品池", score(page, ctx(), "白模狗")[1])

    def test_frost_tree_floor2_exception_and_sellback(self):
        page = shop_page([ShopItem(name="霜晶树", price=10)], floor=2, ingots=40)
        ok = ctx(vars={"ap_surplus": 3, "planned_battles_left_floor": 3})
        self.assertGreaterEqual(score(page, ok, "霜晶树")[0], 55.0)
        self.assertEqual(score(page, ctx(), "霜晶树")[0], 0.0)
        self.assertEqual(score(page, ctx(vars={"ap_surplus": 3, "planned_battles_left_floor": 3},
                                         flags={"unstable_battles": True}), "霜晶树")[0], 0.0)
        self.assertEqual(score(page, ctx(pd=bare(), vars={"ap_surplus": 3, "planned_battles_left_floor": 3}),
                               "霜晶树")[0], 0.0)
        d = S.decide_shop(page, ctx(vars={"ap_surplus": 3, "planned_battles_left_floor": 3}, box_cap=12, box_count=4,
                                    flags={"shop_visit": visit_for(page, 2)}))
        self.assertEqual(d.action.target, "霜晶树")
        self.assertTrue(d.pending.data.get("frost_temp"))
        done = ctx(pending=Pending(kind="buy", target="霜晶树", ttl=2, data=dict(d.pending.data, stage="confirmed")),
                   flags={"shop_visit": visit_for(page, 2)})
        after = shop_page([], floor=2, ingots=30)
        self.assertTrue(S.decide_shop(after, done).memo.get("flags.frost_tree_temp"))
        sp = shop_page([ShopItem(name="霜晶树", price=14, sell=True)], floor=3, ingots=20, tab="sell")
        self.assertIn("霜晶树", sells(sp, ctx(flags={"frost_tree_temp": True})))
        self.assertNotIn("霜晶树", sells(sp, ctx()))

    def test_no_legs_mark_on_leave(self):
        page = shop_page([ShopItem(name="浪花", price=30)], floor=3, ingots=10)
        v = visit_for(page, 3, refreshes=2, refresh_done=True)
        d = S.decide_shop(page, ctx(flags={"shop_visit": v}))
        self.assertEqual(d.action.kind, ActKind.LEAVE)
        self.assertTrue(any(d.memo.get("flags.secret_no_legs", {}).values()))
        legs = shop_page([ShopItem(name="标准引擎", price=30)], floor=3, ingots=10)
        d2 = S.decide_shop(legs, ctx(flags={"shop_visit": visit_for(legs, 3, refreshes=2, refresh_done=True)}))
        self.assertNotIn("flags.secret_no_legs", d2.memo)
        d0 = S.decide_shop(page, ctx(pd=bare(), flags={"shop_visit": visit_for(page, 3, refreshes=2,
                                                                                refresh_done=True)}))
        self.assertNotIn("flags.secret_no_legs", d0.memo)

    def test_cage_floors_read_from_data(self):
        sp = shop_page([ShopItem(name="笼控器", price=16, sell=True)], floor=1, ingots=20, tab="sell")
        self.assertNotIn("笼控器", sells(sp, ctx()))                             # default #69: floors 2–3
        self.assertIn("笼控器", sells(sp, ctx(squad_name="文明开化")))
        pd = json.loads(json.dumps(raw()))
        pd["shops"]["secret_merchant"]["sell"]["cage_floors"]["default"] = [1, 2, 3]
        self.assertIn("笼控器", sells(sp, ctx(pd=pd)))


class TestChunk2Data(unittest.TestCase):
    def test_loss_gain_swap_advice(self):
        from bfpilot import policy_events as E
        seat = ctx(parts=parts("紧急逃生座椅"))
        self.assertTrue(any("紧急逃生座椅" in x for x in E.loss_gain_advice(seat)))
        self.assertFalse(any("紧急逃生座椅" in x for x in E.loss_gain_advice(ctx(parts=parts("紧急逃生座椅"),
                                                                              target_ending="IV"))))
        agir = ctx(parts=parts("涂装阿戈尔"), floor=5)
        self.assertTrue(any("涂装阿戈尔" in x for x in E.loss_gain_advice(agir)))
        self.assertFalse(any("涂装阿戈尔换掉" in x for x in E.loss_gain_advice(ctx(parts=parts("涂装阿戈尔"), floor=3))))

    def test_chunk2_conflicts_and_questions(self):
        r = raw()
        joined = "\n".join(str(x) for x in r["conflicts"])
        for cid in ["C-SH-%d" % i for i in range(13, 27)]:
            self.assertIn(cid, joined)
        self.assertIn("BV1DssX6AEsY", joined)                     # H-02 sources recorded, not executed
        qs = "\n".join(str(x) for x in r["open_questions"])
        for q in ("Q-SH-01", "Q-SH-02"):
            self.assertIn(q, qs)
        self.assertEqual(r["shops"]["strange_merchant"]["investment"],
                         bare()["shops"]["strange_merchant"]["investment"])
        self.assertIn("notes", r["part_value"]["lorenz_eye"])
        self.assertFalse(r["shops"]["emergency_aid"]["free_seed"]["verified"])


# ---- chunk 3 (src040–src050) ----------------------------------------------------------------------------------------
def multi(**kw):
    flags = dict(kw.pop("flags", {}) or {})
    flags.setdefault("lifegame_fin", True)
    return ctx(squad_name="多边贸易分队", flags=flags, **kw)


def refresh_page(items, kind="strange", floor=3, ingots=60, cost=4):
    return shop_page(items, kind=kind, floor=floor, ingots=ingots, refresh_xy=(1000, 100), refresh_cost=cost)


SIX_DIANXUN = ["残弩-新典训", "医者-新典训", "锈刃-新典训", "折戟-新典训", "支柱-新典训", "钝爪-新典训"]


class TestChunk3Relics(unittest.TestCase):
    def test_tianshi_jinnang_for_fire_chen(self):
        chen = ctx(squad=[op("赤刃明霄陈")])
        self.assertGreaterEqual(rval("天师锦囊", chen), 90.0)
        self.assertLess(rval("天师锦囊", ctx(squad=[op("赤刃明霄陈")], target_ending="III")), 50.0)   # 卡耗子线
        self.assertLess(rval("天师锦囊", ctx(pd=bare(), squad=[op("赤刃明霄陈")])), 50.0)

    def test_white_ballet_shoes_ending_iv(self):
        # 复核 2026-11-11：货架 / 战利品上的名字是 rc_relics 的「洁白的舞鞋」，「白舞鞋」是俗称（原来的键永远对不上）
        self.assertGreaterEqual(rval("洁白的舞鞋", ctx(target_ending="IV")), 75.0)
        self.assertLess(rval("洁白的舞鞋", ctx(target_ending="I")), 50.0)
        self.assertLess(rval("洁白的舞鞋", ctx(pd=bare(), target_ending="IV")), 50.0)

    def test_tough_hand_for_sentry_protector(self):
        self.assertGreaterEqual(rval("坚御之手", ctx(squad=[op("机械师")])), 60.0)       # 机械师 = 哨戒铁卫 (DB)
        self.assertLess(rval("坚御之手", ctx(squad=[op("维什戴尔")])), 50.0)
        self.assertLess(rval("坚御之手", ctx(pd=bare(), squad=[op("机械师")])), 60.0)  # relic_eval 2026-12-03: a bare-table effect estimate may reach ~55 but stays below the good tier (60)

    def test_rated_relics_and_barrier_set(self):
        for n in ("凯旋号角", "精神治疗录像带", "护愈之手", "黑流树海笔记", "罗德岛战术电台"):
            self.assertGreaterEqual(rval(n, ctx()), 60.0, n)
            self.assertLess(rval(n, ctx(pd=bare())), 60.0, n)  # relic_eval 2026-12-03: a bare-table effect estimate may reach ~55 but stays below the good tier (60)
        for n in ("种植者保单", "战术背心", "染血辞典", "热辣可可", "止痛片"):
            self.assertGreaterEqual(rval(n, ctx(flags={"barrier_build": True})), 60.0, n)
            self.assertLess(rval(n, ctx()), 50.0, n)

    def test_raw_eat_relics_ending_iii_and_iv(self):
        raw_iii = ctx(target_ending="III", relics=["碎片大厦的回忆"])
        for n in ("《杜林地上环游记》", "《旧高卢地名源流考》", "热水壶", "特殊抑制器"):
            self.assertGreaterEqual(rval(n, raw_iii), 60.0, n)
            self.assertLess(rval(n, ctx(target_ending="III")), 50.0, n)
        self.assertGreaterEqual(rval("特殊抑制器", ctx(target_ending="IV")), 75.0)
        self.assertLess(rval("特殊抑制器", ctx(pd=bare(), target_ending="IV")), 50.0)

    def test_glory_set_when_no_control(self):
        self.assertGreaterEqual(rval("荣耀套餐", ctx(squad=[op("维什戴尔")])), 60.0)
        self.assertLess(rval("荣耀套餐", ctx(squad=[op("维什戴尔"), op("酒神")])), 50.0)
        self.assertLess(rval("荣耀套餐", ctx(pd=bare(), squad=[op("维什戴尔")])), 50.0)

    def test_iron_guard_light(self):
        self.assertGreaterEqual(rval("铁卫-轻行", ctx(squad=[op("斩业星熊")])), 60.0)
        self.assertLess(rval("铁卫-轻行", ctx()), 50.0)

    def test_civilization_relic_ending_ii(self):
        self.assertGreaterEqual(rval("文明的存续", ctx(target_ending="II")), 75.0)
        self.assertLess(rval("文明的存续", ctx(pd=bare(), target_ending="II")), 50.0)

    def test_speed_relics_capped(self):
        it = ShopItem(name="猎犬咖啡", price=8, effect="我方全体干员攻击速度+8")
        page = shop_page([it], kind="strange", floor=3, ingots=100)
        self.assertGreaterEqual(score(page, ctx(), "猎犬咖啡")[0], 60.0)
        s, why, _ = score(page, ctx(relics=["金酒之杯"]), "猎犬咖啡")
        self.assertLessEqual(s, 30.0)
        self.assertIn("金酒之杯", why)
        self.assertLessEqual(score(page, ctx(vars={"main_c": "塔露拉"}), "猎犬咖啡")[0], 20.0)
        self.assertGreaterEqual(score(page, ctx(pd=bare(), relics=["金酒之杯"]), "猎犬咖啡")[0], 60.0)
        bird = shop_page([ShopItem(name="白模鸟", price=4)], floor=3, ingots=40)
        self.assertGreaterEqual(score(bird, ctx(), "白模鸟")[0], 60.0)
        self.assertLessEqual(score(bird, ctx(vars={"main_c": "塔露拉"}), "白模鸟")[0], 20.0)


@_wmock.patch.object(_WPE, "WIN_GOLD_CUP_ON", False)
class TestChunk3Shop(unittest.TestCase):
    def test_prayer_reserve_floor2_ending_iv(self):
        page = shop_page([ShopItem(name="标准引擎", price=6)], floor=2, ingots=14)
        iv = ctx(target_ending="IV")
        self.assertEqual(S._reserve(page.payload, 2, iv)[0], 10)
        self.assertEqual(S._reserve_hard(2, iv), 10)
        self.assertEqual(S._reserve(page.payload, 2, ctx(target_ending="IV", relics=["谒日之祈"]))[0], 4)
        self.assertEqual(S._reserve(page.payload, 2, ctx(target_ending="IV", flags={"dead_end_helped": 2}))[0], 4)
        self.assertEqual(S._reserve(page.payload, 2, ctx(target_ending="I"))[0], 4)
        self.assertEqual(S._reserve(page.payload, 2, ctx(pd=bare(), target_ending="IV"))[0], 4)
        d = S.decide_shop(page, ctx(target_ending="IV", box_cap=12, box_count=4, flags={"shop_visit": visit_for(page, 2)}))
        self.assertNotEqual(d.action.kind, ActKind.BUY)
        d1 = S.decide_shop(page, ctx(target_ending="I", box_cap=12, box_count=4, flags={"shop_visit": visit_for(page, 2)}))
        self.assertEqual((d1.action.kind, d1.action.target), (ActKind.BUY, "标准引擎"))

    def test_floor1_secrets_and_encounter_reserve(self):
        page = shop_page([], kind="strange", floor=1, ingots=40)
        self.assertEqual(S._reserve(page.payload, 1, ctx(vars={"count_secrets": 3}))[0], 30)
        self.assertEqual(S._reserve(page.payload, 1, ctx(vars={"count_secrets": 2}))[0], 20)
        self.assertEqual(S._reserve(page.payload, 1, ctx(vars={"count_secrets": 3},
                                                          flags={"visited_secret_merchant_f1": True}))[0], 20)
        self.assertEqual(S._reserve(page.payload, 1, ctx(pd=bare(), vars={"count_secrets": 3}))[0], 20)
        p3 = shop_page([], floor=3)
        self.assertEqual(S._reserve(p3.payload, 3, ctx(flags={"plan_encounter_this_floor": True}))[0], 10)
        self.assertEqual(S._reserve(p3.payload, 3, ctx())[0], 4)

    def test_white_kannote_civ_floor1(self):
        page = shop_page([ShopItem(name="白模坎诺特", price=4)], kind="strange", floor=1, ingots=30)
        civ = ctx(squad_name="文明开化", box_cap=12, box_count=4)
        s, why, _ = score(page, civ, "白模坎诺特")
        self.assertGreaterEqual(s, 60.0)
        self.assertIn("恋心草", why)
        poor = shop_page([ShopItem(name="白模坎诺特", price=4)], kind="strange", floor=1, ingots=22)
        self.assertNotIn("恋心草", score(poor, civ, "白模坎诺特")[1])
        self.assertNotIn("恋心草", score(page, ctx(pd=bare(), squad_name="文明开化", box_cap=12, box_count=4),
                                       "白模坎诺特")[1])

    def test_sad_red_stacks_cheap_parts_floor6(self):
        page = shop_page([ShopItem(name="白模狗", price=3)], floor=6, ingots=40)
        red = ctx(relics=["悲伤的红"], box_cap=12, box_count=4)
        s, why, _ = score(page, red, "白模狗")
        self.assertGreaterEqual(s, 55.0)
        self.assertIn("悲伤的红", why)
        self.assertLess(score(page, ctx(box_cap=12, box_count=4), "白模狗")[0], 55.0)
        self.assertLess(score(page, ctx(pd=bare(), relics=["悲伤的红"], box_cap=12, box_count=4), "白模狗")[0], 55.0)

    def test_seed_in_natural_type_shop(self):
        items = [ShopItem(name="霜晶树", price=20), ShopItem(name="雾滚草", price=6), ShopItem(name="自然物种子", price=4)]
        page = refresh_page(items, kind="secret", floor=3, ingots=40)
        c = ctx(box_cap=12, box_count=4)
        self.assertGreaterEqual(score(page, c, "自然物种子")[0], 55.0)
        self.assertEqual(score(page, ctx(pd=bare(), box_cap=12, box_count=4), "自然物种子")[0], 0.0)
        mixed = refresh_page([ShopItem(name="标准引擎", price=6), ShopItem(name="自然物种子", price=4)], kind="secret")
        self.assertEqual(score(mixed, c, "自然物种子")[0], 0.0)
        self.assertIsNone(S._refresh_choice(page.payload, page, c, 40, 3, 4)[0])                  # 自然物型不刷
        self.assertIsNotNone(S._refresh_choice(page.payload, page, ctx(pd=bare()), 40, 3, 4)[0])
        # a seed bought here is planted at once
        sp = shop_page([], floor=3, ingots=36, seed_xy=(500, 500))
        done = ctx(pending=Pending(kind="buy", target="自然物种子", ttl=2,
                                   data={"name": "自然物种子", "price": 4, "ingots_before": 40, "stage": "confirmed"}),
                   parts=parts("霜晶树"), flags={"shop_visit": visit_for(sp, 3)})
        self.assertEqual(S.decide_shop(sp, done).action.kind, ActKind.PLANT)

    def test_dianxun_push_and_seventh_refresh(self):
        page = refresh_page([ShopItem(name="断杖-新典训", price=8)], floor=3, ingots=60)
        mech = ctx(squad=[op("机械师")], flags={"shop_visit": visit_for(page, 3)})
        s, why, _ = score(page, mech, "断杖-新典训")
        self.assertGreaterEqual(s, S.BUY_MIN_SCORE)
        self.assertIn("典训池推进", why)
        d = S.decide_shop(page, mech)
        self.assertEqual(d.action.target, "断杖-新典训")
        self.assertTrue(d.pending.data.get("kettle"))                 # the 0-eligible popup must not cancel it
        self.assertEqual(score(page, ctx(pd=bare(), squad=[op("机械师")]), "断杖-新典训")[0], 0.0)
        f2 = refresh_page([ShopItem(name="断杖-新典训", price=8)], floor=2, ingots=60)
        self.assertEqual(score(f2, ctx(squad=[op("机械师")]), "断杖-新典训")[0], 0.0)
        # 6 of 8 bought: do not buy the 7th, refresh instead (the next page must be the 8th)
        six = ctx(squad=[op("机械师")], flags={"dianxun_bought": list(SIX_DIANXUN)})
        self.assertLess(score(page, six, "断杖-新典训")[0], S.BUY_MIN_SCORE)
        ra, rwhy, _, _ = S._refresh_choice(page.payload, page, six, 60, 3, 4)
        self.assertIsNotNone(ra)
        self.assertIn("第 8 种", rwhy)
        five = ctx(squad=[op("机械师")], flags={"dianxun_bought": SIX_DIANXUN[:5]})
        self.assertIsNone(S._refresh_choice(page.payload, page, five, 60, 3, 4)[0])
        self.assertIsNone(S._refresh_choice(page.payload, page, ctx(pd=bare(), squad=[op("机械师")],
                                                                    flags={"dianxun_bought": list(SIX_DIANXUN)}),
                                            60, 3, 4)[0])
        # a confirmed 典训 purchase is recorded
        after = shop_page([], kind="strange", floor=3, ingots=52)
        c = ctx(pending=Pending(kind="buy", target="断杖-新典训", ttl=2,
                                data={"name": "断杖-新典训", "price": 8, "ingots_before": 60, "stage": "confirmed"}),
                flags={"shop_visit": visit_for(after, 3)})
        self.assertIn("断杖-新典训", S.decide_shop(after, c).memo.get("flags.dianxun_bought"))

    def test_late_refresh_for_gin_cup(self):
        page = refresh_page([ShopItem(name="某藏品X", price=8)], floor=6, ingots=260, cost=8)
        self.assertIsNotNone(S._refresh_choice(page.payload, page, ctx(), 260, 6, 0)[0])
        self.assertIsNone(S._refresh_choice(page.payload, page, ctx(relics=["金酒之杯", "薄行囊"]), 260, 6, 0)[0])
        self.assertIsNone(S._refresh_choice(page.payload, page, ctx(pd=bare()), 260, 6, 0)[0])
        cup = shop_page([ShopItem(name="金酒之杯", price=16)], kind="strange", floor=5, ingots=250)
        self.assertGreaterEqual(score(cup, ctx(), "金酒之杯")[0], 72.0)
        self.assertLessEqual(score(cup, ctx(pd=bare()), "金酒之杯")[0], 40.0)
        poor = shop_page([ShopItem(name="金酒之杯", price=16)], kind="strange", floor=5, ingots=150)
        self.assertLessEqual(score(poor, ctx(), "金酒之杯")[0], 40.0)

    def test_pool_cycle_twelve_tier(self):
        page = shop_page([ShopItem(name="某藏品X", price=12)], kind="strange", floor=3, ingots=60)
        self.assertGreaterEqual(score(page, ctx(vars={"goal": "百藏"}), "某藏品X")[0], 52.0)
        self.assertLess(score(page, ctx(), "某藏品X")[0], 50.0)
        self.assertLess(score(page, ctx(pd=bare(), vars={"goal": "百藏"}), "某藏品X")[0], 50.0)
        poor = shop_page([ShopItem(name="某藏品X", price=12)], kind="strange", floor=3, ingots=20)
        self.assertLess(score(poor, ctx(vars={"goal": "百藏"}), "某藏品X")[0], 50.0)

    def test_corn_sold_after_recruit(self):
        page = shop_page([ShopItem(name="狙击招募券", price=6)], kind="strange", floor=6, ingots=40)
        fresh = S._visit(ctx(), page.payload, 6)
        d = S.decide_shop(page, ctx(parts=parts("回声玉米"), flags={"shop_visit": fresh}))
        self.assertEqual((d.action.kind, d.action.target), (ActKind.BUY, "狙击招募券"))
        self.assertTrue(d.memo["flags.shop_visit"].get("corn_wait"))
        d0 = S.decide_shop(page, ctx(pd=bare(), parts=parts("回声玉米"), flags={"shop_visit": dict(fresh)}))
        self.assertEqual(d0.action.kind, ActKind.SHOP_TAB)                 # default: corn sold before recruiting
        sp = shop_page([ShopItem(name="回声玉米", price=60, sell=True)], kind="strange", floor=6, ingots=40, tab="sell")
        v = visit_for(sp, 6, corn_wait=True)
        self.assertNotIn("回声玉米", sells(sp, ctx(), v))
        self.assertIn("回声玉米", sells(sp, ctx(), dict(v, refresh_done=True)))

    def test_fish_stack_cap(self):
        page = shop_page([ShopItem(name="涂装阿戈尔", price=4)], floor=3, ingots=40)
        lg = {"loss_gain_ahead": True}
        self.assertLess(score(page, ctx(vars=lg, parts=parts(*["涂装阿戈尔"] * 5)), "涂装阿戈尔")[0], S.BUY_MIN_SCORE)
        self.assertGreaterEqual(score(page, ctx(vars=lg, parts=parts(*["涂装阿戈尔"] * 3)), "涂装阿戈尔")[0], 60.0)
        self.assertGreaterEqual(score(page, ctx(pd=bare(), vars=lg, parts=parts(*["涂装阿戈尔"] * 5)), "涂装阿戈尔")[0],
                                60.0)

    def test_box_cap_gate_civ(self):
        page = shop_page([ShopItem(name="涂装阿戈尔", price=4)], floor=3, ingots=40)
        lg = {"loss_gain_ahead": True}
        self.assertLess(score(page, ctx(squad_name="文明开化", box_cap=12, box_count=4, vars=lg), "涂装阿戈尔")[0],
                        S.BUY_MIN_SCORE)
        self.assertGreaterEqual(score(page, ctx(squad_name="文明开化", box_cap=14, box_count=4, vars=lg),
                                      "涂装阿戈尔")[0], 60.0)
        self.assertGreaterEqual(score(page, ctx(box_cap=12, box_count=4, vars=lg), "涂装阿戈尔")[0], 60.0)

    def test_multitrade_floor5_concept_gate(self):
        page = shop_page([ShopItem(name="涂装阿戈尔", price=4)], floor=5, ingots=200)
        base = {"loss_gain_ahead": True}
        self.assertGreaterEqual(score(page, multi(vars=base), "涂装阿戈尔")[0], 60.0)       # vars missing: unchanged
        self.assertLess(score(page, multi(vars=dict(base, remaining_shops=2)), "涂装阿戈尔")[0], S.BUY_MIN_SCORE)
        self.assertLess(score(page, multi(vars=dict(base, loss_gain_count_floor=1)), "涂装阿戈尔")[0], S.BUY_MIN_SCORE)
        self.assertGreaterEqual(score(page, multi(pd=bare(), vars=dict(base, remaining_shops=2)), "涂装阿戈尔")[0], 60.0)

    def test_iii_raw_eat_white_fish(self):
        page = shop_page([ShopItem(name="白模鱼", price=4)], floor=4, ingots=40)
        self.assertGreaterEqual(score(page, ctx(target_ending="III", relics=["碎片大厦的回忆"]), "白模鱼")[0], 75.0)
        self.assertLess(score(page, ctx(target_ending="III"), "白模鱼")[0], S.BUY_MIN_SCORE)
        self.assertLess(score(page, ctx(pd=bare(), target_ending="III", relics=["碎片大厦的回忆"]), "白模鱼")[0],
                        S.BUY_MIN_SCORE)

    def test_multitrade_plank_feed_and_floor5_sell(self):
        sp = shop_page([ShopItem(name="回声玉米", price=20, sell=True)], floor=4, ingots=20, tab="sell")
        self.assertIn("回声玉米", sells(sp, multi(parts=parts("板藤", "板藤", "回声玉米"))))
        self.assertNotIn("回声玉米", sells(sp, multi(parts=parts("板藤", "回声玉米"))))
        self.assertNotIn("回声玉米", sells(sp, multi(pd=bare(), parts=parts("板藤", "板藤", "回声玉米"))))
        f5 = shop_page([ShopItem(name="霜晶树", price=30, sell=True)], floor=5, ingots=20, tab="sell")
        self.assertIn("霜晶树", sells(f5, multi()))
        self.assertNotIn("霜晶树", sells(f5, ctx()))
        self.assertNotIn("霜晶树", sells(f5, multi(pd=bare())))

    def test_multitrade_extra_refresh_floor3_only(self):
        held = parts("板藤")
        self.assertFalse(S._multitrade_extra_refresh(multi(parts=held), 2)[0])
        self.assertTrue(S._multitrade_extra_refresh(multi(parts=held), 3)[0])
        self.assertTrue(S._multitrade_extra_refresh(multi(pd=bare(), parts=held), 2)[0])

    def test_multitrade_floor1_only_listed(self):
        page = shop_page([ShopItem(name="鸭力板", price=8), ShopItem(name="迷藏", price=8)], kind="strange", floor=1,
                         ingots=60)
        self.assertEqual(score(page, multi(), "鸭力板")[0], 0.0)
        self.assertGreater(score(page, multi(), "迷藏")[0], 50.0)
        self.assertGreater(score(page, ctx(), "鸭力板")[0], 50.0)
        self.assertGreater(score(page, multi(pd=bare()), "鸭力板")[0], 50.0)

    def test_civ_floor1_gaul_inserted(self):
        pd = json.loads(json.dumps(raw()))
        pd["shops"]["strange_merchant"]["floor1_priority"] = [
            "悲伤的红", "迷藏", "铁卫-新典训(机械师未精二)", "招募券/新典训(为精二主C)", "猎犬咖啡", "鸡尾酒针"]
        r = S._strange_floor1_rank("高卢银行支票", "relic", ctx(pd=pd, squad_name="文明开化"))
        self.assertIsNotNone(r)
        self.assertEqual(r[0], 95.0 - 3 * 5)                          # right after 猎犬咖啡
        self.assertIsNone(S._strange_floor1_rank("高卢银行支票", "relic", ctx(pd=pd, squad_name="突击战术分队")))
        del pd["shops"]["strange_merchant"]["floor1_priority_insert"]
        self.assertIsNone(S._strange_floor1_rank("高卢银行支票", "relic", ctx(pd=pd, squad_name="文明开化")))

    def test_blue_hole_kettle_and_corn(self):
        hole = {"in_wonderland": True, "wonderland_fog": "blue"}
        kp = shop_page([ShopItem(name="热水壶", price=8)], kind="strange", floor=4, ingots=60)
        self.assertGreaterEqual(score(kp, ctx(flags=hole), "热水壶")[0], 80.0)
        self.assertLess(score(kp, ctx(flags={"wonderland_fog": "blue"}), "热水壶")[0], 80.0)   # left the hole
        self.assertLess(score(kp, ctx(pd=bare(), flags=hole), "热水壶")[0], 80.0)
        cp = shop_page([ShopItem(name="回声玉米", price=10)], floor=4, ingots=60)
        self.assertGreaterEqual(score(cp, ctx(flags=hole), "回声玉米")[0], 70.0)
        self.assertLess(score(cp, ctx(), "回声玉米")[0], 70.0)

    def test_sell_planning_subset(self):
        mk = lambda n, p: ShopItem(name=n, price=p, sell=True)          # noqa: E731
        items = [mk("板藤", 300), mk("霜晶树", 140), mk("霜晶树", 140)]
        self.assertEqual(sorted(i.price for i in S.plan_sell_subset(items, 250, 4, ctx())), [140, 140])
        self.assertEqual([i.name for i in S.plan_sell_subset(items, 290, 4, ctx())], ["板藤"])
        self.assertEqual(S.plan_sell_subset(items, 1000, 4, ctx()), [])
        # buy tab: a must relic 2 锭 short → one trip to the sell tab with the target cash, then the cheapest cover
        page = shop_page([ShopItem(name="悲伤的红", price=12)], kind="strange", floor=3, ingots=10)
        held = [T.PartEntry(name="浪花", value=8), T.PartEntry(name="霜晶树", value=20), T.PartEntry(name="雾滚草", value=5)]
        d = S.decide_shop(page, ctx(parts=held, flags={"shop_visit": visit_for(page, 3)}))
        self.assertEqual(d.action.kind, ActKind.SHOP_TAB)
        v = d.memo["flags.shop_visit"]
        self.assertEqual(v.get("fund_cash"), 12)
        sp = shop_page([mk("浪花", 8), mk("霜晶树", 20), mk("雾滚草", 5)], kind="strange", floor=3, ingots=10, tab="sell")
        self.assertEqual(sells(sp, ctx(parts=held), v)[0], "雾滚草")
        d0 = S.decide_shop(page, ctx(pd=bare(), parts=held, flags={"shop_visit": visit_for(page, 3)}))
        self.assertNotEqual(d0.action.kind, ActKind.SHOP_TAB)


class TestChunk3Data(unittest.TestCase):
    def test_chunk3_conflicts_and_questions(self):
        r = raw()
        joined = "\n".join(str(x) for x in r["conflicts"])
        for cid in ["C-SH-%d" % i for i in range(27, 38)]:
            self.assertIn(cid, joined)
        for bv in ("BV1o1nG6QEdo", "BV1dEHe6CEWg", "BV1nHYc6XEFF"):          # H-02 sources recorded, not executed
            self.assertIn(bv, joined)
        self.assertIn("Q-SH-03", "\n".join(str(x) for x in r["open_questions"]))
        self.assertTrue(r["shops"]["strange_merchant"]["plank_burst"]["data_only"])
        self.assertTrue(r["items"]["box_composition"]["alt_no_plank"]["data_only"])
        self.assertTrue(r["sell_order_when_tight_by_line"]["data_only"])
        self.assertEqual(r["sell_order_when_tight"], bare()["sell_order_when_tight"])
        self.assertEqual(r["shops"]["strange_merchant"]["investment"],
                         bare()["shops"]["strange_merchant"]["investment"])
        self.assertIn("文明的存续", r["relic_by_ending"]["II"]["want"])
        self.assertIn("洁白的舞鞋", r["relic_by_ending"]["IV"]["want"])       # 复核：俗称白舞鞋，游戏名洁白的舞鞋



# ---- chunk 4 (src051–src059, msc068, jw_*) ---------------------------------------------------------------------------
def no_names_pd():
    pd = json.loads(json.dumps(raw()))
    for row in pd["relic_tiers"]["effect_skip"]:
        row.pop("names", None)
    return pd


class TestChunk4Relics(unittest.TestCase):
    def test_empty_bed_only_with_free_box(self):
        free = dict(box_cap=12, box_count=6, difficulty=8)
        self.assertGreaterEqual(rval("空床", ctx(**free)), 60.0)
        self.assertLess(rval("空床", ctx(box_cap=12, box_count=10, difficulty=8)), 50.0)
        self.assertLess(rval("空床", ctx(box_cap=12, box_count=6, difficulty=12)), 50.0)
        self.assertLess(rval("空床", ctx(relics=["血孩子"], **free)), 50.0)          # 血孩子塞满零件箱，互斥
        self.assertLess(rval("空床", ctx(pd=bare(), **free)), 50.0)

    def test_forest_hand_needs_room(self):
        self.assertGreaterEqual(rval("林中小手", ctx(box_cap=12, box_count=7)), 60.0)
        self.assertLess(rval("林中小手", ctx(box_cap=12, box_count=10)), 50.0)
        self.assertLess(rval("林中小手", ctx(pd=bare(), box_cap=12, box_count=7)), 50.0)

    def test_silver_perpetual_recipe_must(self):
        c = ctx(squad=[op("凛御银灰")], relics=["开拓之手"])
        for n in ("第一法则", "黄金平原"):
            self.assertGreaterEqual(rval(n, c), 90.0, n)
            self.assertLess(rval(n, ctx(squad=[op("凛御银灰")])), 90.0, n)
            self.assertLess(rval(n, ctx(pd=bare(), squad=[op("凛御银灰")], relics=["开拓之手"])), 90.0, n)

    def test_bifeng_for_fire_chen_ending_ii(self):
        self.assertGreaterEqual(rval("折戟-避锋", ctx(squad=[op("赤刃明霄陈")], target_ending="II")), 60.0)
        self.assertGreater(rval("折戟-避锋", ctx(squad=[op("赤刃明霄陈")], target_ending="II")),
                           rval("折戟-避锋", ctx(squad=[op("赤刃明霄陈")], target_ending="I")))
        self.assertLess(rval("折戟-避锋", ctx(pd=bare(), squad=[op("赤刃明霄陈")], target_ending="II")),
                        rval("折戟-避锋", ctx(squad=[op("赤刃明霄陈")], target_ending="II")))

    def test_tactical_vest_with_mechanic(self):
        self.assertGreaterEqual(rval("战术背心", ctx(squad=[op("机械师")])), 60.0)
        self.assertLess(rval("战术背心", ctx(squad=[op("维什戴尔")])), 50.0)
        self.assertLess(rval("战术背心", ctx(pd=bare(), squad=[op("机械师")])), 50.0)

    def test_prts_a_tier_now_good(self):
        for n in ("涌动之餐", "叙拉古人的愤怒", "“复仇者”", "《第二经济改革法》", "缠梦古堡模型", "人偶之家", "残破合影"):
            self.assertGreaterEqual(rval(n, ctx()), 60.0, n)
            self.assertLess(rval(n, ctx(pd=bare())), 60.0, n)  # relic_eval 2026-12-03: a bare-table effect estimate may reach ~55 but stays below the good tier (60)

    def test_tough_hand_name_is_db_name(self):
        names = [c["relic"] for c in raw()["relic_tiers"]["conditional"]]
        self.assertIn("坚御之手", names)
        self.assertNotIn("坚韧之手", names)                    # rc_relics has no 坚韧之手


@_wmock.patch.object(_WPE, "WIN_GOLD_CUP_ON", False)
class TestChunk4Shop(unittest.TestCase):
    def test_effect_skip_by_name_without_effect_text(self):
        page = shop_page([ShopItem(name="天穹尘埃", price=8)], kind="strange", floor=3, ingots=200)
        self.assertLessEqual(score(page, ctx(), "天穹尘埃")[0], 20.0)
        self.assertGreater(score(page, ctx(pd=no_names_pd()), "天穹尘埃")[0], 20.0)
        amm = shop_page([ShopItem(name="传芳雕版", price=8)], kind="strange", floor=3, ingots=200)
        self.assertLessEqual(score(amm, ctx(vars={"main_c": "圣聆初雪"}), "传芳雕版")[0], 20.0)
        self.assertGreater(score(amm, ctx(vars={"main_c": "维什戴尔"}), "传芳雕版")[0], 20.0)   # 弹药主 C：不跳过

    def test_ending_iii_jiushen_speed_and_sp_relics(self):
        it = ShopItem(name="凉拌海草-γ", price=8, effect="可携带干员+1，所有我方单位的攻击速度+7")
        page = shop_page([it], kind="strange", floor=3, ingots=200)
        c = ctx(squad=[op("酒神")], target_ending="III")
        self.assertGreaterEqual(score(page, c, "凉拌海草-γ")[0], 60.0)
        self.assertLess(score(page, ctx(squad=[op("酒神")], target_ending="I"), "凉拌海草-γ")[0], 50.0)
        self.assertLess(score(page, ctx(pd=bare(), squad=[op("酒神")], target_ending="III"), "凉拌海草-γ")[0], 50.0)
        sp = shop_page([ShopItem(name="《第二经济改革法》", price=16)], kind="strange", floor=3, ingots=200)
        self.assertIn("relic_tiers.effect_good", score(sp, c, "《第二经济改革法》")[2])

    def test_gin_cup_only_when_hoarding(self):
        page = shop_page([ShopItem(name="金酒之杯", price=16)], kind="strange", floor=3, ingots=40)
        s, why, _ = score(page, ctx(), "金酒之杯")
        self.assertLessEqual(s, 35.0)
        self.assertIn("囤钱", why)
        self.assertGreater(score(page, ctx(squad=[op("凛御银灰")]), "金酒之杯")[0], 35.0)
        self.assertGreater(score(page, ctx(pd=bare()), "金酒之杯")[0], 35.0)

    def test_multitrade_floor4_cheap_relics_and_reserve(self):
        it = ShopItem(name="凉拌海草", price=8, effect="可携带干员+1，所有我方单位的攻击速度+1")
        f4 = shop_page([it], kind="strange", floor=4, ingots=60)
        self.assertGreaterEqual(score(f4, multi(), "凉拌海草")[0], 50.0)
        self.assertLess(score(f4, ctx(), "凉拌海草")[0], 50.0)
        self.assertLess(score(f4, multi(pd=bare()), "凉拌海草")[0], 50.0)
        f3 = shop_page([it], kind="strange", floor=3, ingots=60)
        self.assertLess(score(f3, multi(), "凉拌海草")[0], 50.0)
        self.assertEqual(S._reserve(f4.payload, 4, multi(flags={"emergency_aid_ahead": True}))[0], 16)
        self.assertLess(S._reserve(f4.payload, 4, multi())[0], 16)
        self.assertLess(S._reserve(f4.payload, 4, multi(pd=bare(), flags={"emergency_aid_ahead": True}))[0], 16)
        poor = shop_page([it], kind="strange", floor=4, ingots=20)
        self.assertLess(score(poor, multi(flags={"emergency_aid_ahead": True}), "凉拌海草")[0], 50.0)

    def test_three_planks_keep_refreshing(self):
        page = shop_page([ShopItem(name="鸣笛", price=9)], floor=3, ingots=60, refresh_xy=(1000, 100))
        three = parts("板藤", "板藤", "板藤")
        c = ctx(parts=three, counters={"shop_refresh_f3_secret": 2})
        a, why, cites, cost = S._refresh_choice(page.payload, page, c, 60, 3, 4)
        self.assertIsNotNone(a, why)
        self.assertIn("shops.secret_merchant.plank3_refresh", cites)
        self.assertIsNone(S._refresh_choice(page.payload, page, ctx(parts=parts("板藤"),
                                                                     counters={"shop_refresh_f3_secret": 2}), 60, 3, 4)[0])
        self.assertIsNone(S._refresh_choice(page.payload, page, ctx(pd=bare(), parts=three,
                                                                     counters={"shop_refresh_f3_secret": 2}), 60, 3, 4)[0])
        a2, why2, _, _ = S._refresh_choice(page.payload, page, ctx(parts=three, counters={"shop_refresh_f3_secret": 1}),
                                           25, 3, 4)
        self.assertIsNone(a2)
        self.assertIn("刷 1 次就停", why2)

    def test_multitrade_lovegrass_rank(self):
        page = shop_page([ShopItem(name="恋心草", price=6), ShopItem(name="生逝", price=6)], floor=2, ingots=60)
        self.assertGreaterEqual(score(page, multi(), "恋心草")[0], 50.0)
        self.assertLessEqual(score(page, ctx(), "恋心草")[0], 0.0)
        self.assertLessEqual(score(page, multi(pd=bare()), "恋心草")[0], 0.0)
        self.assertNotIn("生逝", S._buy_natural_rank(2, multi()))          # 二层不买生逝
        self.assertIn("生逝", S._buy_natural_rank(2, ctx()))
        self.assertIn("生逝", S._buy_natural_rank(2, multi(pd=bare())))
        r3 = S._buy_natural_rank(3, multi())
        self.assertEqual(r3.index("恋心草"), r3.index("回声玉米") + 1)


class TestChunk4Data(unittest.TestCase):
    def test_chunk4_conflicts_and_questions(self):
        r = raw()
        joined = "\n".join(str(x) for x in r["conflicts"])
        for cid in ["C-SH-%d" % i for i in range(38, 51)]:
            self.assertIn(cid, joined)
        oq = "\n".join(str(x) for x in r["open_questions"])
        self.assertIn("Q-SH-04", oq)
        self.assertIn("Q-SH-05", oq)
        self.assertIn("not_for_damage_relics", r["shops"]["strange_merchant"]["late_refresh_targets"])
        self.assertEqual(r["shops"]["strange_merchant"]["investment"],
                         bare()["shops"]["strange_merchant"]["investment"])         # H-02 untouched
        self.assertIn("空床", r["relic_tiers"]["skip"])                               # default stays skip (C-SH-38)
        self.assertIn("金酒之杯", r["relic_tiers"]["good"])


# ---- 复核 2026-11-11 (adversarial verification): regressions for the problems found -----------------------------------
def _db_names(table: str) -> set:
    import sqlite3
    try:
        con = sqlite3.connect(T.DB_URI, uri=True)
        try:
            return {L.key(r[0]) for r in con.execute(f"SELECT name FROM {table}") if r[0]}
        finally:
            con.close()
    except Exception:                                   # noqa: BLE001 - DB optional in a bare checkout
        return set()


class TestReview(unittest.TestCase):
    def test_overlay_relic_names_exist_in_db(self):
        # 「白舞鞋」(俗称) 不在 rc_relics → 条件评级 / want 永远对不上货架上的「洁白的舞鞋」
        names = _db_names("rc_relics")
        if not names:
            self.skipTest("blackflow.db not available")
        ov = json.load(open(os.path.join(PILOT, "policy_overlays", "30_shop.json"), encoding="utf-8"))
        ap, mg = ov["append"], ov["merge"]
        refs = set(ap["relic_tiers.good"]) | {c["relic"] for c in ap["relic_tiers.conditional"]}
        refs |= set(ap["relic_by_ending.IV.want"]) | set(ap["relic_by_ending.II.want"])
        refs |= set(mg["relic_by_ending"]["III"]["want"]) | set(mg["relic_by_ending"]["I"]["want"])
        for row in mg["relic_tiers"]["effect_skip"] + mg["relic_tiers"]["effect_good"]:
            refs |= set(row.get("names") or [])
        refs |= {r["relic"] for r in mg["relic_tiers"]["hoard_only"]}
        parts_ = {"白模鸟", "涂装黎博利"}                                    # concepts in the want lists (rc_scrap)
        missing = sorted(n for n in refs if L.key(n) not in names and n not in parts_)
        self.assertEqual(missing, [])
        self.assertNotIn("白舞鞋", [c["relic"] for c in ap["relic_tiers.conditional"]] + ap["relic_by_ending.IV.want"])

    def test_ballet_shoes_bought_in_shop_ending_iv(self):
        page = shop_page([ShopItem(name="洁白的舞鞋", price=8)], kind="strange", floor=3, ingots=60)
        d = S.decide_shop(page, ctx(target_ending="IV", flags={"shop_visit": visit_for(page, 3)}))
        self.assertEqual((d.action.kind, d.action.target), (ActKind.BUY, "洁白的舞鞋"))

    def test_elite_ticket_keeps_plain_class_pool(self):
        # rc_tickets *_vip: rarityList TIER_1–6 + extraFreeRarity TIER_5 → 精锐券 ⊇ 同职业普通券
        if _db_names("rc_tickets") and "精锐狙击招募券" not in _db_names("rc_tickets"):
            self.skipTest("rc_tickets has no 精锐狙击招募券")
        el = shop_page([ShopItem(name="精锐狙击招募券", price=4)], kind="strange", floor=1, ingots=40)
        pl = shop_page([ShopItem(name="狙击招募券", price=4)], kind="strange", floor=1, ingots=40)
        c = ctx(floor=1)                                                  # 主C 维什戴尔还没招到
        self.assertGreaterEqual(score(el, c, "精锐狙击招募券")[0], score(pl, c, "狙击招募券")[0])
        self.assertGreaterEqual(score(el, c, "精锐狙击招募券")[0], 85.0)
        d = S.decide_shop(el, ctx(floor=1, flags={"shop_visit": visit_for(el, 1)}))
        self.assertEqual((d.action.kind, d.action.target), (ActKind.BUY, "精锐狙击招募券"))
        # 文明开化一层保姆券：精锐重装券也算（机械师 = 保姆）
        civ = ctx(squad_name="文明开化", floor=1, hope=8)
        tk = shop_page([ShopItem(name="精锐重装招募券", price=4)], kind="strange", floor=1, ingots=30)
        self.assertGreaterEqual(score(tk, civ, "精锐重装招募券")[0], 84.0)
        self.assertEqual(S._ticket_classes("精锐医疗招募券"), ["医疗"])

    def test_civ_ghost_white_bird_from_utopia_flags(self):
        # live: utopia_ghost_pending lives only in policy_nodes' map vars → the shop recomputes it from the flags
        # utopia_memo stores (utopia_stage_f3 / utopia_cleared_f3)
        page = shop_page([ShopItem(name="白模鸟", price=4)], floor=3, ingots=40)
        fl = {"utopia_stage_f3": "圆石技艺", "utopia_present_f3": True}
        base = dict(squad_name="文明开化", target_ending="II", floor=3, squad=[op("维什戴尔")])
        d = S.decide_shop(page, ctx(flags=dict(fl, shop_visit=visit_for(page, 3)), **base))
        self.assertEqual((d.action.kind, d.action.target), (ActKind.BUY, "白模鸟"))
        self.assertIn("圆石技艺", d.reason)
        cleared = dict(fl, utopia_cleared_f3=True, shop_visit=visit_for(page, 3))
        self.assertNotEqual(S.decide_shop(page, ctx(flags=cleared, **base)).action.target, "白模鸟")
        other = dict(utopia_stage_f3="储藏室", shop_visit=visit_for(page, 3))
        self.assertNotEqual(S.decide_shop(page, ctx(flags=other, **base)).action.target, "白模鸟")
        strong = dict(base, squad=[op(n, promoted=True) for n in ("维什戴尔", "机械师", "酒神", "圣聆初雪")])
        self.assertFalse(S._utopia_ghost_pending(ctx(flags=fl, **strong), 3))        # ≥4 精二六星：门槛够
        self.assertFalse(S._utopia_ghost_pending(ctx(flags={"utopia_ghost_pending": False}, **base), 3))


if __name__ == "__main__":
    unittest.main()

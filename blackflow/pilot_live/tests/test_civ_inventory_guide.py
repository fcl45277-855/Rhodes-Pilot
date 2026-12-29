"""文明开化 DLC1 shop / relic / backpack rows (bfpilot/civ_inventory.py + hooks in policy_shop / policy_loot / policy_events).

Sources: 凉笙づ BV1zVse6ZE4Z, 学集裁判09 BV1rMsa6WEhr (full audio transcripts); blackflow.db (沙盘α/β = 结局Ⅱ keys,
deploy cost +2/+3; 涂装佩洛 = 「装载加工品移动至得偿所愿节点时，获得1个随机收藏品」).  Rows #8 #20 #28 #38 #39 #44 #46.
Offline: hand-built states, real policy data; no ark, no game input."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_c_helpers as CH  # noqa: E402
import test_v07_k_shop_parts_relics as K  # noqa: E402

from bfpilot import civ_inventory as CI  # noqa: E402
from bfpilot import policy_events as PE  # noqa: E402
from bfpilot import policy_loot as L  # noqa: E402
from bfpilot import policy_shop as S  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import Hud, ShopItem  # noqa: E402

CIV, MB = "文明开化分队", "多边贸易分队"


def civ(**kw):
    kw.setdefault("squad_name", CIV)
    kw.setdefault("box_cap", 10)
    return K.ctx(**kw)


def shelf(c, items, kind="strange", floor=1, ingots=40):
    page = K.shop_page([ShopItem(n, price=p, xy=(300 + 80 * i, 300)) for i, (n, p) in enumerate(items)],
                       kind=kind, floor=floor, ingots=ingots)
    return {it.name: (s, why) for it, s, why, _c in S.wants(page.payload, c, page)}, page


def wish_floor(c, floor, n_wish):
    fm = T.FloorMemory(floor=floor, player_cell=(0, 0))
    for i in range(n_wish):
        fm.nodes[f"{i + 1},0"] = T.NodeMemo(cell=(i + 1, 0), label="得偿所愿", kind=T.NodeKind.WISH)
    c.state.floors[str(floor)] = fm


# ================================================================================================ #8 双沙盘
class Sandbox(unittest.TestCase):
    def plan(self, **kw):
        c = civ(target_ending="II", **kw)
        c.state.flags["plan_blueprint"] = True
        return c

    def test_no_plan_by_default(self):
        self.assertIsNone(CI.double_sandbox_plan(civ(target_ending="I")))
        self.assertIsNone(CI.double_sandbox_plan(civ(target_ending="II")))          # plan_blueprint False (profile)
        self.assertIsNone(CI.double_sandbox_plan(K.ctx(squad_name=MB, target_ending="II",
                                                       flags={"plan_blueprint": True})))

    def test_second_sandbox_timing(self):
        c = self.plan(floor=2, relics=["沙盘β"])
        ok, why = CI.second_sandbox_ok(c, 2)
        self.assertFalse(ok)
        self.assertIn("等到3层", why)
        c2 = self.plan(floor=2, relics=["沙盘β", "高卢银行支票"])
        self.assertTrue(CI.second_sandbox_ok(c2, 2)[0])                              # 学集裁判09 3:17 对冲
        self.assertTrue(CI.second_sandbox_ok(self.plan(floor=3, relics=["沙盘β"]), 3)[0])

    def test_shop_second_sandbox(self):
        early, _p = shelf(self.plan(floor=2, relics=["沙盘α"]), [("沙盘β", 8)], floor=2)
        self.assertNotIn("沙盘β", early)
        ok, _p = shelf(self.plan(floor=3, relics=["沙盘α"]), [("沙盘β", 8)], floor=3)
        self.assertIn("沙盘β", ok)
        first, _p = shelf(self.plan(floor=1), [("沙盘β", 1)], floor=1)
        self.assertIn("沙盘β", first)                                                # first page, floor 1 (凉笙 20:15)

    def test_ending_i_never(self):
        got, _p = shelf(civ(target_ending="I", floor=1), [("沙盘β", 1)], floor=1)
        self.assertNotIn("沙盘β", got)

    def informant(self, c, floor):
        page = CH.event_page("线人", [("我受雇于梅兰德", "获得沙盘α"), ("独立探险家", "")], ys=[200, 320],
                             hud=Hud(floor=floor))
        c.state.floor = floor
        return PE.choose(page.payload, c)

    def test_informant(self):
        t, why, cites = self.informant(self.plan(relics=["沙盘β"]), 3)
        self.assertEqual(t, "我受雇于梅兰德", why)
        self.assertIn("CIV-INV-08", cites)
        t2, why2, _c = self.informant(self.plan(relics=["沙盘β"]), 2)
        self.assertEqual(t2, "独立探险家", why2)
        t3, _w, _c = self.informant(self.plan(relics=["沙盘β", "微缩舞台模型"]), 2)
        self.assertEqual(t3, "我受雇于梅兰德")


# ================================================================================================ #20 迷藏 / 失落之钥
class MysteryKey(unittest.TestCase):
    def test_jinwu_first_floor_purchase_uses_cash_after_purchase(self):
        for cash, mystery_price, key_price, expected in (
                (44, 12, 12, "迷藏"), (32, 12, 12, "迷藏"),
                (30, 12, 8, "失落之钥"), (25, 16, 8, "离开")):
            with self.subTest(cash=cash):
                c = civ(floor=1)
                _, page = shelf(c, [("迷藏", mystery_price), ("失落之钥", key_price)], ingots=cash)
                self.assertEqual(S.decide_shop(page, c).action.target, expected)

    def test_key_above_mystery_on_second_floor(self):
        got, _p = shelf(civ(floor=2), [("迷藏", 12), ("失落之钥", 12)], floor=2, ingots=44)
        self.assertGreater(got["失落之钥"][0], got["迷藏"][0])
        self.assertIn("凉笙", got["失落之钥"][1])

    def test_mystery_not_must_when_tight(self):
        got, _p = shelf(civ(floor=1), [("迷藏", 12)], ingots=28)
        self.assertLessEqual(got.get("迷藏", (0, ""))[0], 60.0)

    def test_other_squad_unchanged(self):
        c = K.ctx(squad_name=MB, floor=1, box_cap=10)
        self.assertIsNone(CI.relic_adjust(c, "失落之钥", 1, 44, 12, 80.0, ("迷藏",)))
        got, _p = shelf(c, [("迷藏", 12), ("失落之钥", 12)], ingots=44)
        self.assertFalse(any("CIV-INV-20" in w for _s, w in got.values()))


# ================================================================================================ #28 涂装佩洛
class Pello(unittest.TestCase):
    def test_needs_reachable_wish_and_movers(self):
        c = civ(floor=3, parts=K.parts("板藤"))
        s, why, _c = CI.pello_score(c, 3, 50.0)
        self.assertLessEqual(s, 20.0)
        self.assertIn("没有加工品能进的得偿所愿", why)

    def test_late_floor_with_wishes(self):
        c = civ(floor=5, parts=K.parts("标准引擎", "报废轮子"))
        wish_floor(c, 5, 2)
        s, why, _c = CI.pello_score(c, 5, 30.0)
        self.assertGreaterEqual(s, 60.0)
        self.assertIn("得偿所愿", why)

    def test_early_floor_low(self):
        c = civ(floor=2, parts=K.parts("标准引擎"))
        wish_floor(c, 2, 1)
        s, _why, _c = CI.pello_score(c, 2, 30.0)
        self.assertLessEqual(s, 45.0)


# ================================================================================================ #38 配比
class BoxRatio(unittest.TestCase):
    def test_quota_by_size(self):
        q = CI.quota(civ(floor=2, box_cap=10))
        self.assertEqual((q["natural_max"], q["concept_max"], q["move_min"]), (4, 1, 5))
        q16 = CI.quota(civ(floor=2, box_cap=16))
        self.assertEqual(q16["move_min"], 8)
        q3 = CI.quota(civ(floor=3, box_cap=12))
        self.assertGreaterEqual(q3["concept_max"], 3)                                 # 学集裁判09 19:26
        self.assertIsNone(CI.quota(K.ctx(squad_name=MB, box_cap=10)))

    def test_box_quota_hook(self):
        self.assertEqual(L.box_quota(civ(box_cap=10))["move_min"], 5)
        self.assertEqual(L.box_quota(K.ctx(squad_name=MB, box_cap=10)).get("move_min"), 4)

    def test_pressure(self):
        full = civ(floor=2, box_count=8, parts=K.parts("板藤", "恋心草", "生逝", "回声玉米", "结构性原理", "标准引擎"))
        d, why = CI.pressure(full, "霜晶树", "natural")
        self.assertLess(d, 0)
        self.assertIn("配比上限", why)
        thin = civ(floor=2, box_count=3, parts=[T.PartEntry("报废轮子", uses_left=1), T.PartEntry("板藤")])
        d2, why2 = CI.pressure(thin, "标准引擎", "move")
        self.assertGreater(d2, 0)
        self.assertIn("剩余次数", why2)

    def test_never_discard_not_penalised(self):
        full = civ(floor=2, box_count=9, parts=K.parts("板藤", "恋心草", "生逝", "回声玉米", "标准引擎"))
        for n in ("谒日之祈", "源私钥"):
            if L.never_discard(L.key(n), full):
                self.assertIsNone(CI.pressure(full, n, "natural"))

    def test_overload_discard_uses_civ_quota(self):
        parts = K.parts("板藤", "恋心草", "生逝", "回声玉米", "霜晶树", "标准引擎", "试作外骨骼")
        c = civ(floor=2, box_cap=10, box_count=len(parts), parts=parts)
        name, why, cites = L.discard_choice_explained(parts, c)
        self.assertEqual(L.key(name), "霜晶树", why)            # 5 naturals over the 4 quota go first; legs stay
        self.assertEqual(L.box_quota(c)["natural_max"], 4)

    def test_pick_value_same_pressure(self):
        full = civ(floor=2, box_count=8, parts=K.parts("板藤", "恋心草", "生逝", "回声玉米", "结构性原理", "标准引擎"))
        v, why, cites = L.pick_value(T.PickCard(name="霜晶树", category="自然物"), full)
        self.assertIn("CIV-INV-38", cites)


# ================================================================================================ #39 / #44 / #46
class HammerCornRemnant(unittest.TestCase):
    def test_hammer_stops_secret_refresh(self):
        c = civ(floor=3, relics=["锈蚀的铁锤"], ingots=120)
        self.assertIn("铁锤", CI.hammer_secret_refresh_block(c))
        self.assertIsNone(CI.hammer_secret_refresh_block(civ(floor=3)))
        self.assertIsNone(CI.hammer_secret_refresh_block(K.ctx(squad_name=MB, relics=["锈蚀的铁锤"])))
        for fl in (2, 6):                       # floors 3–5: 血狼 VOD-XL2-SHOP-02 already blocks speculative refreshes
            with self.subTest(floor=fl):
                cf = civ(floor=fl, relics=["锈蚀的铁锤"], ingots=120)
                page = K.shop_page([], kind="secret", floor=fl, ingots=120)
                page.payload.refresh_xy = (1100, 600)
                a, why, cites, _cost = S._refresh_choice(page.payload, page, cf, 120, fl, 20)
                self.assertIsNone(a)
                self.assertIn("CIV-INV-39", cites, why)

    def test_corn_when_shops_can_be_cleared(self):
        c = civ(floor=4, relics=["锈蚀的铁锤"])
        r = CI.corn_clear_bonus(c, 4, 60, 340, 55.0)
        self.assertEqual(r[0], 80.0)
        self.assertIsNone(CI.corn_clear_bonus(civ(floor=4), 4, 60, 340, 55.0))
        self.assertIsNone(CI.corn_clear_bonus(civ(floor=3, relics=["锈蚀的铁锤"]), 3, 60, 340, 55.0))

    def test_remnant_keeps_last_big_flyer(self):
        parts = K.parts("结构性原理", "板藤", "恋心草", "生逝", "回声玉米", "霜晶树")
        c = civ(floor=4, box_count=len(parts), parts=parts)
        self.assertEqual(CI.remnant_mover_keep(c), "结构性原理")
        name, why, _c = L.discard_choice_explained(parts, c)
        self.assertNotEqual(L.key(name or ""), "结构性原理")
        self.assertIsNone(CI.remnant_mover_keep(civ(floor=2, parts=parts)))

    def test_remnant_buy_bonus(self):
        c = civ(floor=3, parts=K.parts("标准引擎"))
        b = CI.remnant_buy_bonus(c, "一次性喷气背包")
        self.assertEqual(b[0], 8.0)
        self.assertIsNone(CI.remnant_buy_bonus(civ(floor=3, parts=K.parts("结构性原理")), "一次性喷气背包"))


class Switches(unittest.TestCase):
    def test_switch_off_restores(self):
        CI.CIV_INV_ON = False
        try:
            self.assertFalse(CI.applies(civ()))
            self.assertEqual(L.box_quota(civ(box_cap=10)).get("move_min"), 4)
        finally:
            CI.CIV_INV_ON = True


if __name__ == "__main__":
    unittest.main()

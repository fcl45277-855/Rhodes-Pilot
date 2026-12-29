"""Offline inventory fixtures backed by the project game database."""
from copy import deepcopy
import json
import unittest

from bfpilot import engine, types as T
from bfpilot.inventory_context import build


class InventoryContextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def setUp(self):
        self.st = T.RunState(floor=3, ap=3, ap_seen_step=7, ingots=20, life=6, life_stale=False,
                             squad_name="文明开化分队", squad=[T.OperatorEntry("诺威尔", promoted=False, skill="S2")],
                             flags={"squad_band": 2, "plank_appraisal_samples": [{"net": 42}]})
        self.ctx = T.Ctx(self.st, T.PilotConfig(), self.pd, None, step=7, dry_run=True)
        self.hud = T.Hud(ingots=20, box_count=0, relic_count=0)

    def page(self, kind, payload):
        original = deepcopy(self.st)
        result = build(self.ctx, T.Page(kind, hud=self.hud, payload=payload))
        self.assertEqual(original, self.st)
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        return result

    def test_medical_training_is_an_offer_and_needs_an_eligible_recipient(self):
        shop = T.ShopPage("诡意行商", items=[T.ShopItem("医疗电讯", price=8)])
        result = self.page(T.PageKind.SHOP, shop)
        self.assertEqual(result["relics"], [])
        item = result["offers"][0]
        self.assertEqual(item["canonical"], "医者-新典训")
        self.assertIn("2技力", item["effect"])
        self.assertEqual(item["preferred_target"], "诺威尔")
        self.assertTrue(item["target_ready"])
        self.assertEqual(result["squad"][0]["rarity"], 5)
        self.assertIn("4个随机收藏品", result["run"]["squad_effect"])
        self.st.squad[0].away = True
        self.assertFalse(self.page(T.PageKind.SHOP, shop)["offers"][0]["target_ready"])
        self.st.squad[0].away = False
        self.st.squad[0].promoted = None
        self.assertIsNone(self.page(T.PageKind.SHOP, shop)["offers"][0]["target_ready"])

    def test_do_not_overwrite_current_prices_with_catalog_prices(self):
        self.hud.box_count = 4
        self.st.parts = [T.PartEntry("板藤", value=32, seen_step=7), T.PartEntry("板藤", value=16, seen_step=6),
                         T.PartEntry("未知零件"), T.PartEntry("简易遥控器", seen_step=7)]
        data = self.page(T.PageKind.LOOT_PICK, T.LootPickPage(cards=[T.PickCard("生逝")]))
        a, b, _, remote = data["parts"]
        self.assertEqual((a["initial_sell_price"], a["value"], b["value"]), (8, 32, 16))
        self.assertFalse(a["stale"])
        self.assertTrue(b["stale"])
        self.assertIsNone(remote["uses_left"])
        self.assertEqual(remote["initial_uses"], 1)
        self.assertEqual(data["counts"]["parts"]["unidentified"], 1)
        self.assertIn("获得3估价", data["offers"][0]["effect"])
        self.assertEqual(data["flags"]["plank_appraisal_samples"][0]["net"], 42)

    def test_unknown_relic_and_current_panel_disagreement(self):
        self.hud.relic_count = 10
        self.hud.ingots = 24
        self.st.relics = ["医者-妙手", "测试用未知藏品"]
        self.st.flags["relic_count_hud"] = 8
        result = self.page(T.PageKind.LOOT, T.LootPage(entries=[T.LootEntry("源石锭", "收下", kind="ingots", amount=4)]))
        self.assertEqual(result["counts"]["relics"]["gap"], 8)
        self.assertIsNone(result["relics"][1]["effect"])
        self.assertEqual(result["run"]["conflicts"]["ingots"]["memory"], 20)
        self.assertEqual(result["run"]["ingots"], 24)
        self.assertEqual(result["offers"][0]["amount"], 4)
        self.assertTrue(result["issues"])

    def test_recruit_card_is_separate_from_team(self):
        menu = T.RecruitPage(cards=[T.RecruitCard("机械师", temp=True, hope=0)], more_drag=True)
        result = self.page(T.PageKind.RECRUIT, menu)
        self.assertEqual(len(result["squad"]), 1)
        card = result["offers"][0]
        self.assertEqual((card["temp"], card["hope"], card["rarity"], card["profession"]), (True, 0, 6, "重装"))
        self.assertTrue(result["run"]["panel"]["more_drag"])


if __name__ == "__main__":
    unittest.main()

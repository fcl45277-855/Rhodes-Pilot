"""Observation-only accounting, independent of device input and model calls."""
import json
import unittest

from bfpilot import run_memory as memory, types as T

P, A = T.PageKind, T.ActKind


class RunMemoryTest(unittest.TestCase):
    def setUp(self):
        self.st = T.RunState(run_id="a", floor=2, ingots=19, ap=7)

    def observe(self, step, page, ok=True):
        memory.on_observe(self.st, page, step, {"ok": ok})
        return memory.summary(self.st)

    def act(self, step, page, action, expected=None, outcome="acted"):
        d = T.Decision(T.DecisionKind.ACT, action=action, expect=T.Expect(hud=expected or {}))
        out = T.StepOutcome(step=step, kind=outcome)
        memory.on_result(self.st, page, step, d, out, {"choice": "R1", "why": "直达出口", "cite": 1})

    def go(self):
        page = T.Page(P.MAP, hud=T.Hud(ap=7, ingots=19))
        self.observe(1, page)
        self.act(1, page, T.Action(A.GO, "步行", cost={"ap": 2}))

    def test_loading_same_run_restore_and_reread(self):
        self.go()
        loading = T.Page(P.TRIVIAL, payload=T.TrivialPage(T.TrivialKind.LOADING))
        self.assertTrue(self.observe(2, loading)["pending"])
        self.st = T.from_jsonable(T.RunState, json.loads(json.dumps(T.to_jsonable(self.st))))
        page = T.Page(P.MAP, hud=T.Hud(ap=5, ingots=17))
        self.observe(3, page)
        self.observe(3, page)
        info = self.observe(4, page)
        self.assertIsNone(info["pending"])
        self.assertEqual(len(info["recent"]), 1)
        row = info["recent"][0]
        self.assertEqual(row["attributed_delta"], {"ap": -2})
        self.assertEqual(row["unattributed_delta"], {"ingots": -2})
        self.assertEqual(row["model"]["choice"], "R1")
        self.assertEqual((self.st.ap, self.st.ingots), (7, 19))

    def test_trade_shelf_confirmation_and_delayed_cash(self):
        shelf = T.Page(P.SHOP, payload=T.ShopPage("行商", ingots=19))
        self.observe(1, shelf)
        self.act(1, shelf, T.Action(A.BUY, "购买", target="板藤", cost={"ingots": 8}))
        dialog = T.Page(P.SHOP_CONFIRM, payload=T.ShopConfirm("buy", "板藤", amount=8))
        row = self.observe(2, dialog)["recent"][-1]
        self.assertEqual(row["expected_delta"], {})
        self.act(2, dialog, T.Action(A.CONFIRM_TRADE, "确认购买", cost={"ingots": 8}))
        self.act(2, dialog, T.Action(A.CONFIRM_TRADE, "重复记录"))
        self.assertIsNotNone(self.observe(3, shelf, ok=False)["pending"])
        shelf.payload.ingots = 11
        data = self.observe(4, shelf)
        self.assertEqual(len(data["recent"]), 2)
        self.assertEqual(data["recent"][-1]["attributed_delta"], {"ingots": -8})
        self.assertEqual(self.st.ingots, 19)

    def test_training_receipt_waits_for_the_shop_after_recipient_pick(self):
        dialog = T.Page(P.SHOP_CONFIRM, hud=T.Hud(ingots=19),
                        payload=T.ShopConfirm("buy", "医者-新典训", amount=8))
        self.act(1, dialog, T.Action(A.CONFIRM_TRADE, "确认购买"))
        pick = T.Page(P.SQUAD_PICK, payload=T.SquadPickPage(variant="boost_recruit"))
        self.observe(2, pick)
        self.act(2, pick, T.Action(A.PICK_CARD, "选干员", target="凯尔希·思衡托"))
        self.observe(3, pick)
        self.observe(4, T.Page(P.TRIVIAL, payload=T.TrivialPage(T.TrivialKind.ANIMATION)))
        book = self.observe(5, T.Page(P.SHOP, payload=T.ShopPage("行商", ingots=11)))
        self.assertEqual([(x["step"], x["status"]) for x in book["recent"]], [(2, "observed"), (1, "matched")])
        self.assertEqual(book["recent"][-1]["attributed_delta"], {"ingots": -8})
        self.assertFalse(book["warnings"])

    def test_training_receipt_rejects_an_unrelated_balance(self):
        dialog = T.Page(P.SHOP_CONFIRM, hud=T.Hud(ingots=19),
                        payload=T.ShopConfirm("buy", "医者-新典训", amount=8))
        self.act(1, dialog, T.Action(A.CONFIRM_TRADE, "确认购买"))
        self.observe(2, T.Page(P.SQUAD_PICK, payload=T.SquadPickPage(variant="boost_recruit")))
        self.observe(3, T.Page(P.UNKNOWN))
        info = self.observe(4, T.Page(P.SHOP, payload=T.ShopPage("行商", ingots=11)))
        self.assertEqual(info["recent"][-1]["status"], "interrupted")
        self.assertEqual(info["recent"][-1]["attributed_delta"], {})

    def test_third_sale_bonus_and_mismatch(self):
        page = T.Page(P.SHOP_CONFIRM, hud=T.Hud(ingots=19), payload=T.ShopConfirm("sell", "板藤", amount=12))
        self.act(1, page, T.Action(A.CONFIRM_TRADE, "确认出售"), {"ingots": 20})
        info = self.observe(2, T.Page(P.SHOP, hud=T.Hud(ingots=31)), ok=False)
        row = info["recent"][0]
        self.assertEqual(row["expected_delta"], {"ingots": 20})
        self.assertEqual(row["observed_delta"], {"ingots": 12})
        self.assertEqual(row["attributed_delta"], {})
        self.assertEqual(row["status"], "mismatch")
        self.assertTrue(info["warnings"])

    def test_visible_preview_is_not_a_second_hope_charge(self):
        menu = T.Page(P.RECRUIT, payload=T.RecruitPage(hope=7))
        self.act(1, menu, T.Action(A.PICK_CARD, "选卡", target="诺威尔", cost={"hope": 3}))
        preview = T.Page(P.RECRUIT, payload=T.RecruitPage(hope=4, detail_name="诺威尔"))
        self.assertFalse(self.observe(2, preview)["recent"][0]["observed_delta"])
        self.act(2, preview, T.Action(A.RECRUIT_CONFIRM, "招募", cost={"hope": 3}))
        data = self.observe(3, T.Page(P.MAP, hud=T.Hud(hope=4)))
        self.assertEqual(data["recent"][-1]["attributed_delta"], {"hope": -3})

    def test_selected_node_can_hide_ap(self):
        meta = {"cell": [1, 3]}
        self.act(1, T.Page(P.MAP, hud=T.Hud(ap=5)), T.Action(A.SELECT_NODE, "选点", meta=meta))
        panel = T.Page(P.MAP)
        self.observe(2, panel)
        self.act(2, panel, T.Action(A.GO, "前往", cost={"ap": 1}, meta=meta))
        data = self.observe(3, T.Page(P.MAP, hud=T.Hud(ap=4)))
        self.assertEqual(data["recent"][-1]["attributed_delta"], {"ap": -1})

    def test_battle_and_reward_are_separate(self):
        self.go()
        self.observe(2, T.Page(P.FORMATION))
        battle = T.Page(P.BATTLE, hud=T.Hud(life=0))
        self.observe(3, battle)
        self.act(3, battle, T.Action(A.GO, "不应保存战中指令"))
        loot = T.Page(P.LOOT, hud=T.Hud(ap=5, ingots=24),
                      payload=T.LootPage(entries=[T.LootEntry("源石锭", "收下", (1, 2), "ingots", 4)]))
        row = self.observe(4, loot)["recent"][-1]
        self.assertEqual(row["unattributed_delta"], {"ap": -2, "ingots": 5})
        self.assertEqual(row["attributed_delta"], {})
        self.act(4, loot, T.Action(A.TAKE, "源石锭", xy=(1, 2)))
        result = self.observe(5, T.Page(P.MAP, hud=T.Hud(ingots=28, ap=5)))
        self.assertEqual(result["recent"][-1]["attributed_delta"], {"ingots": 4})
        self.assertNotIn("战中指令", str(result))

    def test_unknown_and_floor_change_never_infer_spend(self):
        self.go()
        self.observe(2, T.Page(P.UNKNOWN))
        result = self.observe(3, T.Page(P.MAP, hud=T.Hud(ap=5)))
        self.assertEqual(result["recent"][-1]["status"], "interrupted")
        self.setUp()
        self.go()
        self.st.floor = 3
        row = self.observe(2, T.Page(P.MAP, hud=T.Hud(ap=5)))["recent"][-1]
        self.assertEqual(row["status"], "floor_changed")
        self.assertFalse(row["attributed_delta"])

    def test_old_save_missing_baseline_and_new_run(self):
        self.assertEqual(memory.summary(self.st), {"recent": [], "pending": None, "warnings": []})
        self.assertEqual(self.st.flags, {})
        self.act(1, T.Page(P.MAP), T.Action(A.GO, "步行", cost={"ap": 2}))
        row = self.observe(2, T.Page(P.MAP, hud=T.Hud(ap=5)))["recent"][0]
        self.assertEqual(row["status"], "unknown")
        self.st.run_id = "b"
        self.assertFalse(memory.summary(self.st)["recent"])

    def test_failed_input_and_bounded_history(self):
        page = T.Page(P.SHOP, hud=T.Hud(ingots=19))
        for step, outcome in enumerate(("dry", "guard_fail", "blocked", "error"), 1):
            self.act(step, page, T.Action(A.BUY, "购买"), outcome=outcome)
        self.assertIsNone(memory.summary(self.st)["pending"])
        for step in range(5, 30):
            self.observe(step, page)
            self.act(step, page, T.Action(A.BUY, "购买"))
        self.assertEqual(len(memory.summary(self.st)["recent"]), memory.LIMIT)


if __name__ == "__main__":
    unittest.main()

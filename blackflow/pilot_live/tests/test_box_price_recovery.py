"""Price gaps in the complete box read after discarding one 枯苔藓球."""
from types import SimpleNamespace as NS
from unittest import TestCase

from bfpilot import engine, inventory_context, types as T


class BoxPriceRecovery(TestCase):
    RAW = ("parts 11件 (零件箱写 11/11 ✓) [3016ms]: 紧急逃生座椅(估价1) | 气垫底座(估价1) | "
           "一次性喷气背包(估价1) | 多生苔藓 | 回声玉米×2(估价4) | 枯苔藓球×2(估价2) | 血橙(估价26) | 涂装黎博利 | 涂装佩洛")

    def setUp(self):
        self.page = T.Page(T.PageKind.MAP, payload=T.MapView(),
                           hud=T.Hud(floor=4, ap=4, ingots=17, box_count=11, box_cap=11, appraisal=49))
        self.st = T.RunState(floor=4, ingots=17, step=1489, box_count=11, box_cap=11,
                             flags={"parts_partial": True})
        for step, kind, label in [(1486, "parts_box", "零件箱 往右看"), (1487, "parts_box", "查看 枯苔藓球 估价2"),
                                  (1488, "part_detail", "丢弃 枯苔藓球"), (1489, "parts_box", "收起零件箱")]:
            self.st.decisions.append(T.DecisionRecord(step, "", kind, "act", label=label, outcome="ok"))
        for step, rows in [
            (1489, [("多生苔藓", 6), ("回声玉米", 4), ("回声玉米", 4),
                    ("枯苔藓球", 2), ("枯苔藓球", 2), ("血橙", 26)]),
            (1487, [("涂装黎博利", 1), ("涂装佩洛", 1)]),
            (1486, [("紧急逃生座椅", 1), ("气垫底座", 1), ("一次性喷气背包", 1)]),
        ]:
            self.st.parts.extend(T.PartEntry(n, value=v, seen_step=step) for n, v in rows)

    def scan(self, text=None):
        engine._absorb_parts(NS(state=self.st, last_page=self.page), NS(text=text or self.RAW))
        return self.st.flags["part_receipt"]

    def test_1490_crosschecks_immediate_box_quotes_and_labels_their_sources(self):
        receipt = self.scan()
        self.assertTrue(receipt["verified"])
        self.assertEqual(self.st.ingots, 17)
        self.assertEqual(sum(p.value for p in self.st.parts), 49)
        ctx = T.Ctx(self.st, T.PilotConfig(), engine.load_pd(), None, step=1491)
        packet = inventory_context.build(ctx, self.page)
        by_name = {p["name"]: p for p in packet["parts"]}
        self.assertTrue(packet["run"]["part_price_check"]["box_verified"])
        for name, value, step in [("多生苔藓", 6, 1489), ("涂装黎博利", 1, 1487), ("涂装佩洛", 1, 1487)]:
            self.assertEqual(by_name[name]["value"], value)
            self.assertIn(str(step), by_name[name]["value_source"])
        self.assertEqual(by_name["血橙"]["value_source"], "零件箱")

    def test_fresh_price_always_wins(self):
        self.page.hud.appraisal = 50
        receipt = self.scan(self.RAW.replace("多生苔藓", "多生苔藓(估价7)"))
        self.assertEqual(receipt["items"][3], dict(name="多生苔藓", value=7, source="零件箱"))

    def test_ambiguous_or_stale_readings_leave_prices_unknown(self):
        for reason in ("movement", "gap", "stale-growth", "floor", "total", "roster", "interrupted", "duplicate"):
            with self.subTest(reason=reason):
                self.setUp()
                text = self.RAW
                if reason == "movement":
                    self.st.decisions[-2].page_kind = "map"
                if reason == "gap":
                    self.st.decisions.pop(-2)
                if reason == "stale-growth":
                    self.st.parts[0].seen_step = 1487
                if reason == "floor":
                    self.page.hud.floor = 5
                if reason == "total":
                    self.page.hud.appraisal = 51
                if reason == "roster":
                    self.st.parts[6].name = "白模鸟"
                if reason == "interrupted":
                    self.st.decisions[-1].outcome = "fail"
                if reason == "duplicate":
                    text = text.replace("回声玉米×2(估价4)", "回声玉米(估价4) | 回声玉米")
                receipt = self.scan(text)
                self.assertFalse(receipt["verified"])
                self.assertIsNone(receipt["items"][3]["value"])

    def test_one_blank_uses_current_total_regardless_of_ledger(self):
        self.st.parts[0].value = 40
        text = self.RAW.replace("涂装黎博利", "涂装黎博利(估价1)").replace("涂装佩洛", "涂装佩洛(估价1)")
        self.assertEqual(self.scan(text)["items"][3], dict(name="多生苔藓", value=6, source="总估价差额推算"))

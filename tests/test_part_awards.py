from unittest import TestCase

from recognition.scripts import arkinfo


def word(text, x, y):
    return dict(t=text, x=x-10, y=y-10, w=20, h=20)


class PartAwards(TestCase):
    def test_category_above_real_name(self):
        words = [word("加工品",467,247),word("报废轮子",610,272),word("X",646,547)]
        self.assertEqual(arkinfo.item_popup(words)[0], "报废轮子")
        self.assertIsNone(arkinfo.item_popup(words[::2]))

    def test_unnamed_category_on_harvest(self):
        words = [word("培育收获",638,62),word("襁褓中的猫",639,350),
                 word("下次探索时，初始可额外获",640,398),word("得5源石锭",639,419)]
        result = arkinfo.info_rogue_transition(None,None,words)[0]
        self.assertIn("襁褓中的猫", result)
        self.assertIn("下次探索", result)
        words[-1]["t"] = "得8源石锭"
        self.assertIn("收获: ?", arkinfo.info_rogue_transition(None,None,words)[0])

from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace
from recognition.scripts import arkinfo
from recognition.scripts.arkinfo import _trade_amount


class TradeAmount(TestCase):
    def test_teal_price_is_separate_from_icon_name_and_question_mark(self):
        import numpy as np
        frame = np.zeros((720,1280,3),np.uint8)
        e = SimpleNamespace(_ui_digits=True)
        row = frame[410:445,500:800]
        teal = (170,195,17)
        row[4:28,90:116] = teal
        row[11:26,121:130] = teal
        row[11:26,133:143] = teal
        def check(q="是否消耗16购买物品2？",w=300):
            return arkinfo._trade_teal_amount(e,frame,q,"购买",500,410,w,35)
        with patch.object(arkinfo, "_cached_ocr", return_value="16") as read:
            self.assertEqual(check(), "16")
            self.assertEqual(read.call_args.args[1].shape, (27,38,3))
            self.assertEqual(check("是否消耗6购买物品？"), "")
            self.assertEqual(check("是否消耗18购买物品？"), "")
            self.assertIsNone(check("是否消耗购买物品2？"))
            self.assertIsNone(check(w=143))
            read.return_value = "?"
            self.assertIsNone(check())
            e._ui_digits = False
            self.assertIsNone(check())
            e._ui_digits = True
            row[:,:118] = 0
            self.assertIsNone(check())

    def test_price_is_before_the_purchase_verb(self):
        for white in ("", "16", "162"):
            self.assertEqual(_trade_amount("是否消耗16购买“绽放”2?", "购买", white), "16")
        self.assertEqual(_trade_amount("是否以30的价格出售血橙？", "出售", ""), "30")
        self.assertEqual(_trade_amount("是否消耗8购买物品2？", "购买", ""), "8")
        self.assertEqual(_trade_amount("是否消耗购买物品2？", "购买", ""), "")
        self.assertEqual(_trade_amount("是否消耗16购买物品？", "购买", "18"), "18")

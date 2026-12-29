"""Synthetic shop rows, including the dimmed 16-ingot price and the small -4 refresh label."""
from importlib.util import find_spec
import unittest
from unittest.mock import patch

from recognition.scripts import arkinfo


def word(text, x, y, w=36, h=20):
    return dict(t=text, x=x-w//2, y=y-h//2, w=w, h=h)


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "requires recognition dependencies")
class ShopQuotes(unittest.TestCase):
    def setUp(self):
        import numpy as np
        self.frame = np.zeros((720, 1280, 3), np.uint8)

    def price_card(self, row, digits="16", grey=112):
        import cv2 as cv
        import numpy as np
        y = 321 + row * 211
        right = 799
        width = cv.getTextSize(digits, cv.FONT_HERSHEY_SIMPLEX, 1.28, 2)[0][0]
        left = right - width
        tri = np.array([(left-25, y+14), (left-41, y+43), (left-9, y+43)], dtype=np.int32)
        cv.fillConvexPoly(self.frame, tri, (grey,)*3)
        cv.putText(self.frame, digits, (left, y+43), cv.FONT_HERSHEY_SIMPLEX, 1.28, (grey,)*3, 2)
        return [word("赤金的远征", 680, y-128, 100), word("价格", 786, y), word("7", 1230, 35)]

    def refresh(self):
        import cv2 as cv
        cv.putText(self.frame, "4", (341, 166), cv.FONT_HERSHEY_SIMPLEX, .58, (175,)*3, 1)
        self.frame[160:162, 335:340] = 170
        self.frame[150:171, 310:333] = (158, 173, 12)
        return [word("刷新", 346, 192), word("A", 321, 158)]

    def test_local_fee_and_unaffordable_price_follow_their_labels(self):
        import cv2 as cv
        for row in (0, 1):
            with self.subTest(row=row):
                self.frame.fill(0)
                words = self.price_card(row) + self.refresh()
                with patch.object(arkinfo, "_cached_ocr", side_effect=["16", "4"]) as reader:
                    summary, controls, *_ = arkinfo.rogue_shop(None, self.frame, words)
                self.assertIn("赤金的远征 16锭@", summary)
                self.assertIn("刷新(花费4锭)@346,192", controls)
                self.assertIn("买得起: 无", controls)
                self.assertEqual(reader.call_count, 2)
                for call, expected in zip(reader.call_args_list, (2, 1)):
                    mask = (call.args[1][:, :, 0] == 0).astype("uint8")
                    self.assertEqual(cv.connectedComponents(mask)[0] - 1, expected)

    def test_full_screen_numeric_conflict_never_grants_a_discount(self):
        words = self.price_card(0) + self.refresh() + [word("6", 788, 349), word("-2", 345, 159)]
        with patch.object(arkinfo, "_cached_ocr", side_effect=["16", "4"]):
            summary, controls, *_ = arkinfo.rogue_shop(None, self.frame, words)
        self.assertIn("赤金的远征 价格未读到@", summary)
        self.assertIn("买得起: 无", controls)
        self.assertIn("刷新@346,192", controls)
        self.assertNotIn("花费", controls)

    def test_lost_tens_and_malformed_local_readings_are_not_prices(self):
        words = self.price_card(1) + [word("6", 788, 560)]
        for local in ("6", "", "1?", "016", "A6", "16锭"):
            with self.subTest(local=local), patch.object(arkinfo, "_cached_ocr", return_value=local):
                self.assertIn("价格未读到", arkinfo.rogue_shop(None, self.frame, words)[0])

    def test_half_obscured_leading_digit_cannot_turn_sixteen_into_six(self):
        words = self.price_card(0)
        self.frame[334:347, 744:770] = 0
        with patch.object(arkinfo, "_cached_ocr", return_value="6"):
            self.assertIn("价格未读到", arkinfo.rogue_shop(None, self.frame, words)[0])

    def test_agreeing_signed_ocr_token_keeps_the_refresh_cost(self):
        words = self.refresh() + [word("-4", 344, 159)]
        with patch.object(arkinfo, "_cached_ocr", return_value="4"):
            self.assertIn("刷新(花费4锭)@346,192", arkinfo.rogue_shop(None, self.frame, words)[1])

    def test_no_glyphs_never_backfills_from_the_icon_or_a_token_suffix(self):
        words = self.price_card(0) + self.refresh() + [word("416", 785, 349), word("4", 345, 158)]
        self.frame.fill(0)
        with patch.object(arkinfo, "_cached_ocr") as reader:
            summary, controls, *_ = arkinfo.rogue_shop(None, self.frame, words)
        reader.assert_not_called()
        self.assertIn("价格未读到", summary)
        self.assertIn("刷新@346,192", controls)

    def test_zero_and_white_sale_prices_are_preserved(self):
        for number in ("0", "4", "12"):
            with self.subTest(number=number):
                self.frame.fill(0)
                words = self.price_card(0, number, 245) + [word("批量出售", 840, 135)]
                with patch.object(arkinfo, "_cached_ocr", return_value=number):
                    summary = arkinfo.rogue_shop(None, self.frame, words)[0]
                self.assertIn(f"卖出+{number}锭@", summary)

    def test_sold_stamp_never_exposes_the_price(self):
        words = self.price_card(0) + [word("售罄", 707, 277)]
        with patch.object(arkinfo, "_cached_ocr") as reader:
            self.assertIn("赤金的远征 售罄@", arkinfo.rogue_shop(None, self.frame, words)[0])
        reader.assert_not_called()

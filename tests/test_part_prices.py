"""Synthetic parts-box frames. No live OCR, emulator, or saved run required."""
from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from recognition.scripts import arkinfo


def word(text, x, y, w=60, h=20):
    return dict(t=text, x=x-w//2, y=y-h//2, w=w, h=h)


def card(name, row, value=""):
    return dict(name=name, row=row, col=0, x=426, y=(268, 430, 591)[row], cut=False, value=value)


def totals(side=26, bottom=26, count=2):
    return [word("总估价", 169, 547), word(str(side), 205, 594),
            word("总估价", 549, 663), word(str(bottom), 566, 689), word(f"{count}/10", 776, 691)]


@unittest.skipUnless(find_spec("numpy"), "requires recognition dependencies")
class PartColours(unittest.TestCase):
    def test_green_current_price_excludes_white_base(self):
        import numpy as np
        for colour in ((45, 215, 65), (188, 220, 53)):
            with self.subTest(colour=colour):
                frame = np.zeros((720, 1280, 3), np.uint8)
                frame[155:175, 715:730] = 245
                frame[165:167, 713:732] = 185
                frame[155:175, 735:757] = colour
                words = [word("零件箱容量", 127, 396), word("1/10", 224, 396),
                         word("回声玉米", 426, 268), word("425", 716, 163)]
                with patch.object(arkinfo, "_cached_ocr", return_value="25") as read:
                    pg = arkinfo.rogue_parts_page(SimpleNamespace(frozen=True), frame, words)
                self.assertEqual(pg["items"][0]["value"], "25")
                canvas = read.call_args.args[1]
                self.assertTrue((canvas[16:36, 13:28] == 255).all())
                self.assertTrue((canvas[16:36, 33:55] == 0).all())

    def test_detail_unreadable_green_never_reverts_to_old_price(self):
        import numpy as np
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[400:420, 420:431] = 230
        frame[400:420, 441:452] = (85, 215, 37)
        with patch.object(arkinfo, "_cached_ocr", return_value="2?"), \
                patch.object(arkinfo, "_white_digits", return_value="4") as old:
            self.assertEqual(arkinfo._part_digits(None, frame, 415, 392, 60, 34), "")
            old.assert_not_called()

    def test_white_non_growing_price_with_small_green_noise(self):
        import numpy as np
        frame = np.zeros((36, 55, 3), np.uint8)
        frame[10:12, 10:44] = (45, 215, 65)
        with patch.object(arkinfo, "_white_digits", return_value="1") as white:
            self.assertEqual(arkinfo._part_digits(None, frame, 0, 0, 55, 36), "1")
            white.assert_called_once()

    def test_clipped_green_price_is_not_a_single_digit(self):
        import numpy as np
        frame = np.zeros((36, 55, 3), np.uint8)
        frame[5:25, :3] = (45, 215, 65)
        frame[5:25, 7:18] = (45, 215, 65)
        with patch.object(arkinfo, "_cached_ocr", return_value="5") as read:
            self.assertEqual(arkinfo._part_digits(None, frame, 0, 0, 55, 36), "")
            read.assert_not_called()


class PartTotals(unittest.TestCase):
    def test_unique_fused_or_split_price_with_same_screen_count_and_total(self):
        for text in ("425", "4 25", "25"):
            with self.subTest(text=text):
                items = [card("回声玉米", 0), card("标准引擎", 1, "1")]
                arkinfo._check_part_prices(items, totals()+[word(text, 716, 161)], 2, 10, 1.0)
                self.assertEqual([i["value"] for i in items], ["25", "1"])

    def test_incomplete_conflicting_or_unrelated_evidence_does_not_create_a_price(self):
        for labels, have, clipped in (
            (totals(), 2, False),
            (totals()+[word("425", 716, 222)], 2, False),
            (totals()+[word("425", 716, 161)], 3, False),
            (totals()+[word("425", 716, 161)], 2, True),
            (totals(426, 26)+[word("425", 716, 161)], 2, False),
            (totals(count=3)+[word("425", 716, 161)], 2, False),
            (totals(28, 28)+[word("425", 716, 161)], 2, False),
        ):
            with self.subTest(labels=labels, have=have, clipped=clipped):
                items = [card("回声玉米", 0), card("标准引擎", 1, "1")]
                items[0]["cut"] = clipped
                arkinfo._check_part_prices(items, labels, have, 10, 1.0)
                self.assertEqual([i["value"] for i in items], ["", "1"])

    def test_two_possible_allocations_to_identical_crops_remain_unread(self):
        items = [card("回声玉米", 0), card("回声玉米", 1)]
        words = totals(54, 54)+[word("47", 716, 161), word("47", 716, 321)]
        arkinfo._check_part_prices(items, words, 2, 10, 1.0)
        self.assertEqual([i["value"] for i in items], ["", ""])

    def test_no_old_price_prefix_for_standard_engine(self):
        items = [card("标准引擎", 0), card("回声玉米", 1, "25")]
        words = totals()+[word("11", 716, 161)]
        arkinfo._check_part_prices(items, words, 2, 10, 1.0)
        self.assertEqual([i["value"] for i in items], ["", "25"])

    def test_conflicting_total_cannot_overwrite_direct_reading(self):
        items = [card("回声玉米", 0, "28"), card("标准引擎", 1)]
        words = totals()+[word("425", 716, 161), word("1", 716, 322)]
        arkinfo._check_part_prices(items, words, 2, 10, 1.0)
        self.assertEqual([i["value"] for i in items], ["28", ""])

import unittest
from unittest.mock import Mock, patch

from recognition.scripts import arkinfo


class RunLife(unittest.TestCase):
    def test_overlapping_blue_digits(self):
        left = dict(t="11", x=179, y=32, w=18, h=18)
        right = dict(t="1/12", x=194, y=33, w=26, h=18)
        def read(**changes):
            return arkinfo._overlapping_life(Mock(), object(), [left, dict(right, **changes)])
        with patch.object(arkinfo, "_blue_digits", return_value="11") as blue:
            self.assertEqual(read(), "11/12")
            self.assertIsNone(read(t="1/10"))
            self.assertIsNone(read(t="2/12"))
            self.assertIsNone(read(y=48))
            blue.return_value = "1"
            self.assertIsNone(read())

    def test_lone_current_value_is_not_its_own_cap(self):
        word = dict(t="3", x=178, y=32, w=14, h=18, s=.98)
        self.assertTrue(arkinfo._life_current_only([word]))
        for text in ("3/8", "38/8", "/8", "388"):
            self.assertFalse(arkinfo._life_current_only([dict(word, t=text)]))
        cap = dict(word, x=201, t="8")
        self.assertFalse(arkinfo._life_current_only([word, cap]))
        self.assertFalse(arkinfo._life_current_only([cap]))

    def test_ingot_glyph_needs_clear_icon_and_aligned_digits(self):
        import numpy as np
        import cv2
        frame = np.zeros((720, 1280, 3), np.uint8)
        cv2.line(frame, (1226, 26), (1237, 26), (220,)*3, 2)
        cv2.line(frame, (1237, 27), (1230, 43), (220,)*3, 1)
        read = lambda: arkinfo._recover_map_ingots(None, frame)
        self.assertIsNone(read())
        frame[10:35, 1095:1125] = (160, 200, 0)
        self.assertEqual(read(), "7")
        frame[26:44, 1212:1215] = 255
        self.assertIsNone(read())  # don't drop the tens digit
        frame[26:44, 1212:1215] = 0
        frame[41:44, 1226:1238] = 255
        self.assertIsNone(read())  # 2 has a lower bar

    def test_ingot_recovery_requires_matching_crops(self):
        import numpy as np
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[10:35, 1095:1125] = (160, 200, 0)
        frame[26:44, 1230:1237] = 215
        with patch.object(arkinfo, "_cached_ocr", return_value="1"), \
             patch.object(arkinfo, "_mask_digits", return_value=("1", None)) as digits:
            self.assertEqual(arkinfo._recover_map_ingots(Mock(), frame), "1")
            digits.return_value = ("7", None)
            self.assertIsNone(arkinfo._recover_map_ingots(Mock(), frame))

    def test_weak_joined_slash(self):
        cap = dict(t="19", x=194, y=36, w=14, h=16, s=.68)
        self.assertTrue(arkinfo._weak_life_cap([cap]))
        self.assertTrue(arkinfo._weak_life_cap([dict(cap,t="9",s=.99)]))
        for delta in (dict(x=255), dict(y=160), dict(t="/9"), dict(t="8/8")):
            self.assertFalse(arkinfo._weak_life_cap([dict(cap, **delta)]))

    def test_missing_fullscreen_fraction(self):
        for blue, reads, expected in (
            ("6", ["6/6", "6/6", "616"], "6/6"),
            ("8", ["8/8", "8/8", "8/8"], "8/8"),
            ("8", ["8/9", "8/9", "8/9"], "8/9"),
            ("4", ["4/6", "4/6", "4/6"], "4/6"),
            ("4", ["4/4", "4/4", "4/4"], "4/4"),
            ("6", ["6/6", "6/8", "6/6"], None),
            ("6", ["4/6", "4/6", ""], None),
            ("6", ["6/6", "616", ""], None),
            ("6", ["6/4"] * 3, None),
            ("", ["6/6"] * 3, None),
        ):
            with self.subTest(blue=blue, reads=reads), \
                    patch.object(arkinfo, "_blue_digits", return_value=blue), \
                    patch.object(arkinfo, "_cached_ocr", side_effect=reads):
                self.assertEqual(arkinfo._recover_run_life(Mock(), object()), expected)

"""Fast charge reads from the same parts-box frame, with no game or saved images."""
from importlib.util import find_spec
from pathlib import Path
import sys
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "recognition/scripts"), *sys.path]):
    import arkflow

arkinfo = arkflow.arkinfo


def word(label, x, y, score=.98):
    return dict(t=label, x=x-30, y=y-10, w=60, h=20, s=score)


def draw(frame, x, y, states):
    for state, (dx, dy) in zip(states, [(35, -106), (46, -98), (50, -82)]):
        u, v = x + dx, y + dy
        if state == "?":
            continue
        spot = frame[v-6:v+7, u-6:u+7]
        spot[:] = (85, 60, 155)
        if state == "+":
            spot[1:12, 5:8] = 241
            spot[5:8, 2:11] = 241
        if state == "-":
            spot[4:9, 4:9] = 8


@skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class BoxCharges(TestCase):
    def setUp(self):
        import numpy as np
        self.img = np.zeros((720, 1280, 3), dtype=np.uint8)

    def test_separate_full_and_spent_slots(self):
        for states, total, expected in [
            ("+", 1, 1), ("++", 2, 2), ("+-", 2, 1),
            ("+++", 3, 3), ("++-", 3, 2), ("+--", 3, 1),
            ("-++", 3, None), ("+-+", 3, None), ("+?+", 3, None),
            ("++", 3, None), ("+--", 1, None), ("+++", 2, None),
            ("---", 3, None), ("+", 4, None), ("?", 1, None),
        ]:
            with self.subTest(states=states, total=total):
                self.img.fill(0)
                draw(self.img, 859, 430, states)
                self.assertEqual(arkinfo._part_charges(self.img, 862, 428, total), expected)

    def test_missing_ring_dim_frame_and_title_misalignment_rejected(self):
        draw(self.img, 427, 268, "+--")
        read = arkinfo._part_charges
        self.assertIsNone(read(self.img, 445, 268, 3))
        self.assertIsNone(read(self.img[::2, ::2], 427, 268, 3))
        self.assertIsNone(read(self.img // 2, 427, 268, 3))
        self.img[174:195, 470:487] = 0
        self.assertIsNone(read(self.img, 427, 268, 3))
        self.img[151:174, 451:474] = 255
        self.assertIsNone(read(self.img, 427, 268, 1))

    def test_same_frame_keeps_duplicate_counts_independent_of_price(self):
        draw(self.img, 427, 268, "+--")
        draw(self.img, 427, 430, "+++")
        draw(self.img, 859, 268, "++")
        words = [word("零件箱容量", 128, 396), word("4/10", 220, 396),
                 word("标准引擎", 427, 268), word("标准引擎", 427, 430),
                 word("种子", 427, 591), word("试作外骨骼", 859, 268)]
        captures, lines = [], []

        def see(**kwargs):
            captures.append(True)
            return self.img, words

        e = NS(frozen=self.img, dry=True, screen=see)
        with patch.object(arkinfo, "_part_digits", return_value="1"):
            arkflow.rogue_parts(NS(e=e, say=lines.append), [])
        self.assertEqual(len(captures), 1)
        self.assertIn("标准引擎×2(估价1)", lines[0])
        self.assertIn("  移动件余次: 标准引擎=1 | 标准引擎=3 | 试作外骨骼=2", lines)

    def test_unknown_card_or_conflicting_usage_does_not_claim_charges(self):
        draw(self.img, 427, 268, "+++")
        with patch.object(arkinfo, "_part_digits", return_value="1"):
            for label, score, desc in [
                ("标准引擎", .6, ""), ("标准引", .99, ""),
                ("标准引擎", .99, "装载后能够移动至相邻8格内任意节点（可移动2次）"),
            ]:
                words = [word("零件箱容量", 130, 397), word("1/10", 220, 397),
                         word(label, 427, 268, score)]
                if desc:
                    words.append(word(desc, 630, 224))
                pg = arkinfo.rogue_parts_page(NS(frozen=self.img), self.img, words)
                self.assertIsNone(pg["items"][0].get("remaining"))


class ChargeMerge(TestCase):
    def test_conflicting_swipe_and_inventory_gap_do_not_reuse_other_slots(self):
        col = ((0, "标准引擎"), (1, "种子"), (2, "坎诺特特快"))
        readings = {id(col): {col[0]: 1, col[1]: None, col[2]: 1}, -1: {col[0]: 3}}
        names = [slot[1] for slot in col]
        label = arkflow._box_charges_line
        self.assertEqual(label([col], readings, names, True), "移动件余次: 标准引擎=? | 坎诺特特快=1")
        self.assertEqual(label([col], readings, names, False), "移动件余次: 标准引擎=? | 坎诺特特快=?")
        self.assertEqual(label([col], readings, names[1:], True), "移动件余次: 坎诺特特快=?")
        self.assertIsNone(label([col], readings, ["种子"], False))

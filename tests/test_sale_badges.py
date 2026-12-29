"""Offline sale-label conflicts and overlapping box pages, based on steps 1562 and 1572."""
from importlib.util import find_spec
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "recognition/scripts"), *sys.path]):
    import arkflow

arkinfo = arkflow.arkinfo


def word(text, x, y, width=36, score=.99):
    return dict(t=text, x=x-width//2, y=y-10, w=width, h=20, s=score)


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "requires recognition dependencies")
class Badges(unittest.TestCase):
    def card(self, price, fused, *, sell=True, badge=True, confidence=.7):
        import cv2 as cv
        import numpy as np
        frame = np.zeros((720, 1280, 3), np.uint8)
        x = 792 - 25*(len(price)-1)
        cv.putText(frame, price, (x-14, 363), cv.FONT_HERSHEY_SIMPLEX, 1.28, (245,)*3, 2)
        left = np.where(frame[:, :, 0])[1].min()
        if badge:
            teal = (201, 231, 5)
            base = int(left) - 40
            cv.fillConvexPoly(frame, np.array([(base, 364), (base+31, 364), (base+16, 335)]), teal)
            cv.rectangle(frame, (base-8, 341), (base+6, 344), teal, -1)
            cv.rectangle(frame, (base-2, 335), (base+1, 349), teal, -1)
        words = [word("价格", 786, 320), word("回声玉米", 669, 191, 80),
                 word(fused, 765-12*(len(price)-1), 348, 70, confidence)]
        if sell:
            words.append(word("批量出售", 855, 134))
        return frame, words

    def test_icon_is_not_a_leading_four(self):
        for price, token in (("7", "+47"), ("7", "47"), ("8", "+48"), ("9", "+49"), ("2", "+42"),
                             ("30", "+430"), ("17", "+417")):
            with self.subTest(token=token), patch.object(arkinfo, "_cached_ocr", return_value=price):
                frame, words = self.card(price, token)
                self.assertIn(f"卖出+{price}锭@", arkinfo.rogue_shop(None, frame, words)[0])

    def test_missing_badge_malformed_conflict_hidden_and_purchase_never_guess(self):
        for reason in ("badge", "buy", "badge-only", "high", "mismatch", "partial", "hidden"):
            with self.subTest(reason=reason), patch.object(arkinfo, "_cached_ocr", return_value="7"):
                frame, words = self.card("17" if reason=="partial" else "7", "+48" if reason=="mismatch" else "+47",
                                         badge=reason!="badge", sell=reason!="buy", confidence=.94 if reason=="high" else .7)
                if reason == "badge-only":
                    frame[:, 777:] = 0
                if reason == "hidden":
                    words.pop(0)
                self.assertIn("价格", arkinfo.rogue_shop(None, frame, words)[0])

    def test_real_price_with_a_four_is_not_truncated(self):
        frame, words = self.card("47", "+47")
        with patch.object(arkinfo, "_cached_ocr", return_value="47"):
            self.assertIn("卖出+47锭@", arkinfo.rogue_shop(None, frame, words)[0])


class SaleBox(unittest.TestCase):
    names = ["回声玉米", "回声玉米", "多生苔藓", "枯苔藓球", "枯苔藓球", "血橙",
             "紧急逃生座椅", "鸣笛", "白模狗", "涂装黎博利", "涂装佩洛"]

    def setUp(self):
        self.words = [word("售卖", 1047, 134), word("批量出售", 855, 134),
                      word("前瞻性投资系统", 506, 193, 160), word("零件箱", 774, 663),
                      word("11/11", 772, 690), word("总估价", 548, 663), word("61", 559, 691),
                      word("4", 520, 690, 15, .7)]
        for i, name in enumerate(self.names, 1):
            self.words.append(word(name, 422 + i%4*206 + 10*len(name), 191 + i//4*211, 20*len(name)))

    def test_1562_uses_all_titles_including_below_the_fold(self):
        self.assertEqual(arkflow._sale_box_names(self.words, 11), Counter(self.names))
        self.assertEqual(arkinfo._part_totals(self.words), {61})
        extra = [("鸣笛", "", ()), ("鸣笛", "", ())]
        rows = extra + [(n, "", ()) for n in self.names if n != "鸣笛"]
        fixed = arkflow._joined_box_rows(rows, 11, Counter(self.names), {61})
        self.assertEqual(Counter(n for n, _ in fixed), Counter(self.names))
        self.assertFalse(any(v for _, v in fixed))

    def test_partial_sale_or_grid_drift_never_removes_an_item(self):
        for words in (self.words[:-1], self.words[1:], self.words + [self.words[-1]],
                      self.words[:-1] + [dict(self.words[-1], s=.65)],
                      self.words[:-1] + [dict(self.words[-1], y=530)]):
            self.assertIsNone(arkflow._sale_box_names(words, 11))
        rows = [(n, "", ()) for n in self.names]
        for seen in (None, Counter(self.names[:-1] + ["报废假肢"])):
            self.assertEqual(len(arkflow._joined_box_rows(rows+[("鸣笛", "", ())], 11, seen, {61})), 12)
        for more in ([("回声玉米", "", ())], [("鸣笛", "1", ()), ("鸣笛", "2", ())]):
            merged = [r for r in rows if r[0] != "鸣笛" or len(more) == 1] + more
            self.assertEqual(len(arkflow._joined_box_rows(merged, 11, Counter(self.names), {61})), 12)

    def test_cross_page_badges_need_a_unique_sum(self):
        rows = [("回声玉米", "", ("7", "47")), ("回声玉米", "", ("7", "47")), ("血橙", "30", ())]
        self.assertEqual(arkflow._joined_box_rows(rows, 3, None, {44}),
                         [("回声玉米", "7"), ("回声玉米", "7"), ("血橙", "30")])
        for totals in ({84}, {44, 46}, {26}, set()):
            self.assertEqual(arkflow._joined_box_rows(rows, 3, None, totals),
                             [("回声玉米", ""), ("回声玉米", ""), ("血橙", "30")])

    def test_1562_merged_pages_only_use_visible_price_candidates(self):
        box = [word("零件箱容量", 128, 397), word("收起", 640, 686)]
        frames = iter([self.words, box, box, self.words])
        e = SimpleNamespace(screen=lambda **kw: (None, next(frames)), tap=lambda *a: None, drag=lambda *a: None)
        data = [("鸣笛", "", ()), ("鸣笛", "", ("1",)), ("紧急逃生座椅", "1", ()),
                ("多生苔藓", "", ("8", "18")), ("回声玉米", "", ("7","47")), ("回声玉米", "", ("7","47")),
                ("枯苔藓球", "2", ()), ("枯苔藓球", "2", ()), ("血橙", "30", ()),
                ("白模狗", "1", ()), ("涂装黎博利", "", ("1",)), ("涂装佩洛", "", ("1",))]
        scans = [dict(have=11, cap=11, items=[
            dict(name=n, value=v, badge_prices=b, col=i//3, row=i%3, desc="", known=True)
            for i, (n, v, b) in enumerate(rows)]) for rows in (data[:6], data[6:])]
        lines = []
        with patch.object(arkinfo, "rogue_parts_page", side_effect=scans):
            arkflow.rogue_parts(SimpleNamespace(e=e, say=lines.append, breathe=lambda _: None), [])
        self.assertIn("11件 (零件箱写 11/11 ✓)", lines[0])
        self.assertIn("鸣笛(估价1)", lines[0])
        self.assertIn("回声玉米×2(估价7)", lines[0])
        self.assertIn("多生苔藓(估价8)", lines[0])

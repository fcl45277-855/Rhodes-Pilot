"""Independent checks for alike concept cards and a partial last box column."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
import sys

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "recognition/scripts"), *sys.path]):
    import arkflow

catalog = arkflow.arkinfo.parts_data()["parts"]


def card(name, at, *, effect=None):
    return dict(name=name, raw=name, col=at//3, row=at%3, x=885, y=(268, 430, 591)[at%3],
                value="13" if name == "回声玉米" else "1", known=True, desc=catalog[effect or name]["usage"])


def word(text, x, y):
    return dict(t=text, x=x-16, y=y-9, w=32, h=18)


class SimilarTitles(TestCase):
    frame = NS(shape=(720, 1280, 3))

    def test_card_specific_effect_and_focused_title_agree(self):
        for a, b in (("涂装黎博利", "涂装佩洛"), ("涂装佩洛", "涂装阿戈尔"), ("白模狗", "白模鱼")):
            with self.subTest(a=a, b=b):
                e = NS(ocr_line=Mock(return_value=b))
                first, second = card(a, 4), card(a, 5, effect=b)
                self.assertIs(arkflow._box_concept(e, self.frame, first), first)
                checked = arkflow._box_concept(e, self.frame, second)
                self.assertEqual((checked["name"], checked["raw"], checked["value"]), (b, a, "1"))
                e.ocr_line.assert_called_once_with(self.frame, (822, 576, 126, 32))

    def test_conflict_without_two_confirmations_is_partial(self):
        it = card("涂装黎博利", 5, effect="涂装佩洛")
        for local in ("", "涂装黎博利", "涂装阿戈尔"):
            with self.subTest(local=local):
                e = NS(ocr_line=Mock(return_value=local))
                self.assertIsNone(arkflow._box_concept(e, self.frame, it))
        clipped = dict(it, cut=True, desc="")
        self.assertIsNone(arkflow._box_concept(None, self.frame, clipped))
        prefix = dict(it, name="涂装", raw="涂装", desc="", known=False)
        self.assertIsNone(arkflow._box_concept(None, self.frame, prefix))

    def test_only_a_matching_count_and_row_order_can_finish_a_box(self):
        for count in range(1, 14):
            cols = [tuple((r, "白模狗") for r in range(min(3, count-i))) for i in range(0, count, 3)]
            self.assertIsNone(arkflow._box_gap(cols, count))
            cols[-1] = cols[-1][:-1] + ((1 if count%3 == 1 else 0, "白模狗"),)
            self.assertEqual(arkflow._box_gap(cols, count), len(cols)-1)


class SwipedBox(TestCase):
    def scan(self, last_reads):
        hud = [word("零件箱", 774, 663), word("7/11", 775, 692)]
        box = [word("零件箱容量", 128, 397), word("收起", 640, 686)]
        names = ["报废轮子", "报废假肢", "紧急逃生座椅", "回声玉米", "回声玉米", "涂装黎博利"]
        scans = [[card(name, i) for i, name in enumerate(names)]] + [[it] for it in last_reads]
        frames = iter([hud] + [box]*len(scans) + [hud])
        e = NS(screen=lambda **kw: (None, next(frames)), tap=Mock(), drag=Mock())
        lines = []
        with patch.object(arkflow.arkinfo, "rogue_parts_page",
                          side_effect=[dict(have=7, cap=11, items=its) for its in scans]):
            arkflow.rogue_parts(NS(e=e, say=lines.append, breathe=lambda _: None), [])
        e.drag.assert_called_once()
        return lines

    def test_residual_row_is_read_again_before_claiming_seventh_slot(self):
        lines = self.scan([card("涂装黎博利", 5), card("涂装佩洛", 6)])
        self.assertIn("7/11 ✓", lines[0])
        self.assertIn("涂装黎博利(估价1) | 涂装佩洛(估价1)", lines[0])
        self.assertIn("得偿所愿", " ".join(lines))

    def test_repeated_residual_row_does_not_become_a_second_copy(self):
        lines = self.scan([card("涂装黎博利", 5), card("涂装黎博利", 5)])
        self.assertIn("parts 6件", lines[0])
        self.assertNotIn("✓", lines[0])
        self.assertNotIn("涂装黎博利×2", lines[0])

    def test_true_duplicate_in_the_next_column_is_preserved(self):
        lines = self.scan([card("涂装黎博利", 6)])
        self.assertIn("7/11 ✓", lines[0])
        self.assertIn("涂装黎博利×2", lines[0])

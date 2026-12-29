"""The box opens before the last card settles. Reproduce the F4 7/11 read."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "recognition/scripts"), *sys.path]):
    import arkflow


def word(t, x, y):
    return dict(t=t, x=x-16, y=y-9, w=32, h=18)


class PartsPagination(unittest.TestCase):
    def test_bottom_count_is_scoped_to_the_box(self):
        words = [word("零件箱", 774, 663), word("7/11", 775, 692), word("11/63", 945, 690)]
        self.assertEqual(arkflow._map_box_count(words), (7, 11))
        self.assertEqual(arkflow._map_box_count(words[1:]), (None, None))
        self.assertEqual(arkflow._map_box_count(words + [word("8/11", 780, 692)]), (None, None))

    def test_incomplete_opening_frame_does_not_end_the_scan(self):
        hud = [word("零件箱", 774, 663), word("7/11", 775, 692)]
        box = [word("零件箱容量", 128, 397), word("收起", 640, 686)]
        frames = iter([hud, box, box, box, hud])
        drags, lines = [], []
        e = SimpleNamespace(screen=lambda **kw: (None, next(frames)), tap=lambda *a: None,
                            drag=lambda *a: drags.append(a))
        names = ["报废假肢", "标准引擎", "气垫底座", "一次性喷气背包", "血橙", "涂装黎博利", "涂装佩洛"]
        items = [dict(name=name, col=i//3, row=i%3, value="16" if i == 4 else "1",
                      known=True, desc="") for i, name in enumerate(names)]
        scans = [dict(items=rows, have=None, cap=None) for rows in
                 (items[:3] + items[4:6], items[:6], items[6:])]
        with patch.object(arkflow.arkinfo, "rogue_parts_page", side_effect=scans), \
                patch.object(arkflow.arkinfo, "parts_summary_lines", return_value=[]):
            arkflow.rogue_parts(SimpleNamespace(e=e, say=lines.append, breathe=lambda _: None), [])
        self.assertEqual(len(drags), 1)
        self.assertIn("parts 7件 (零件箱写 7/11 ✓)", lines[0])
        self.assertIn("血橙(估价16)", lines[0])
        self.assertIn("涂装佩洛(估价1)", lines[0])

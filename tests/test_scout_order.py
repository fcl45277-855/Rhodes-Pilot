"""Full-map panel order. No device or private run files are required."""
from collections import Counter
from itertools import product
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from recognition.scripts import arkinfo

with patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkflow as flow


def triangle():
    # The six content cells, three blanks and player from the triangular cave.
    layout = [("作战", 0, -1), ("作战", -1, -1), ("未知的凶戾", 0, -3), ("未知的凶戾", -1, -2),
              ("紧急作战", -2, -1), ("作战", -3, 0), ("空节点", 0, -2), ("空节点", -2, 0),
              ("空节点", -1, 0), ("当前位置", 0, 0)]
    return [dict(ij=(i, j), x=791 + 101*i, y=494 + 101*j, label=name, steps=abs(i)+abs(j))
            for name, i, j in layout]


def repeats(order):
    return sum(a["label"] == b["label"] for a, b in zip(order, order[1:]))


class ScoutOrder(TestCase):
    def setUp(self):
        self.nodes = triangle()
        self.lines = []
        self.r = SimpleNamespace(e=SimpleNamespace(), say=self.lines.append)
        self.enterContext(patch.object(flow, "rogue_on_map", return_value=(None, [], dict(nodes=self.nodes))))
        self.enterContext(patch.object(arkinfo, "floor_best", return_value=None))
        self.cover = self.enterContext(patch.object(flow, "cover_update"))
        self.close = self.enterContext(patch.object(flow, "_close_node_panel", return_value=True))
        self.collect = self.enterContext(patch.object(flow, "scout_collect", side_effect=self.read))

    def read(self, r, targets, **kwargs):
        return [(n, dict(name=str(n["ij"]), kind=n["label"], desc="", go=None), "", (n["x"], n["y"]))
                for n in targets]

    def test_triangle_visits_every_content_cell_and_reports_in_input_order(self):
        flow.rogue_scout(self.r, [])
        targets = self.collect.call_args.args[1]
        self.assertIs(targets[0], self.nodes[0])
        self.assertEqual(repeats(targets), 0)
        self.assertCountEqual(targets, self.nodes[:6])
        self.assertEqual(self.cover.call_args.args[-1], [n["ij"] for n in self.nodes[:6]])
        self.assertEqual(len(self.cover.call_args.args[-2]), 10)
        for n, line in zip(self.nodes[:6], self.lines[1:7], strict=True):
            self.assertIn(f"{n['label']}@{n['x']},{n['y']}", line)
            self.assertIn(f"·{n['ij']}", line)

    def test_unavoidable_same_names_have_minimum_repeats_with_fixed_first(self):
        self.assertEqual(flow._scout_order([]), [])
        for size in range(1, 8):
            for names in product("甲乙丙", repeat=size):
                nodes = [dict(n, label=name) for n, name in zip(self.nodes, names)]
                order = flow._scout_order(nodes)
                self.assertIs(order[0], nodes[0])
                self.assertCountEqual(map(id, order), map(id, nodes))
                # Every occurrence needs a different label to separate it
                # from its predecessor, except for the fixed first cell.
                forced = max(2*count - size - int(name == names[0])
                             for name, count in Counter(names).items())
                self.assertEqual(repeats(order), max(0, forced), names)

    def test_limit_is_applied_before_reordering(self):
        flow.rogue_scout(self.r, ["n=3"])
        self.assertCountEqual(self.collect.call_args.args[1], self.nodes[:3])
        self.assertIn("还有3个超出", self.lines[-1])

    def test_focus_keeps_proof_order(self):
        requested = self.nodes[:3]
        with patch.object(flow, "_scout_focus", return_value=(requested, "abc")), \
                patch.object(flow, "_scout_order", side_effect=AssertionError):
            flow.rogue_scout(self.r, ["focus=0:-1,-1:-1,0:-3", "proof=abc"])
        self.assertIs(self.collect.call_args.args[1], requested)
        self.assertIn("节点补读回执 abc", self.lines[-1])

    def test_panel_failure_stays_with_its_own_node(self):
        def failed(*args, **kwargs):
            return [(n, None, "没读到", xy) if n is self.nodes[1] else (n, info, why, xy)
                    for n, info, why, xy in self.read(*args, **kwargs)]
        self.collect.side_effect = failed
        flow.rogue_scout(self.r, [])
        self.assertIn("作战@690,393(2步): 点了没有出现详情", self.lines[2])
        self.assertIn("·(0, -1)", self.lines[1])
        self.assertNotIn((-1, -1), self.cover.call_args.args[-1])
        self.assertEqual(len(self.cover.call_args.args[-1]), 5)

    def test_incomplete_duplicate_or_foreign_row_has_no_coverage(self):
        rows = self.read(self.r, self.nodes[:6])
        for broken in (rows[1:], rows[1:] + [rows[1]], [(dict(rows[0][0]), *rows[0][1:]), *rows[1:]]):
            self.collect.side_effect = None
            self.collect.return_value = broken
            with self.assertRaisesRegex(flow.FlowFail, "无法逐一对应"):
                flow.rogue_scout(self.r, [])
        self.assertEqual(self.close.call_count, 3)
        self.cover.assert_not_called()
        self.assertFalse(self.lines)

    def test_collector_abort_is_not_retried_or_relabelled(self):
        self.collect.side_effect = flow.FlowFail("待打的战斗")
        with self.assertRaisesRegex(flow.FlowFail, "待打的战斗"):
            flow.rogue_scout(self.r, [])
        self.collect.assert_called_once()
        self.close.assert_not_called()
        self.cover.assert_not_called()

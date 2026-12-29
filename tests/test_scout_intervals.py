"""Scout timing and panel transitions with a virtual clock and no device."""
from collections import Counter
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from recognition.scripts import arkinfo

with patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkflow as flow


class Clock:
    now = 100.

    def perf_counter(self):
        return self.now

    time = perf_counter

    def sleep(self, seconds):
        self.now += seconds


def node(name, i=1, j=0):
    return dict(label=name, ij=(i, j), x=500+i*101, y=345+j*101, steps=1, rel="→1", route="→")


def detail(name, desc=""):
    return dict(name=name, kind="事件", desc=desc, cost="1", go=None, utopia=None)


class ScoutIntervals(TestCase):
    def setUp(self):
        self.clock = Clock()
        self.taps, self.captures, self.panels, self.lines = [], [], [], []
        self.stats = Counter()
        self.e = SimpleNamespace(dry=False, frozen=None, dirty=False, tap=self.tap,
                                 scene=lambda *args: "rogue_run")
        self.r = SimpleNamespace(e=self.e, say=self.lines.append)
        self.views, self.details = [], []
        self.panel_time = .20
        self.enterContext(patch.object(flow, "time", self.clock))
        self.enterContext(patch.object(flow, "rogue_on_map", self.capture))
        self.enterContext(patch.object(flow, "rogue_panel", self.panel))

    def tap(self, x, y):
        self.taps.append((x, y))
        self.e.dirty = True
        self.clock.sleep(.03)

    def capture(self, r, *, scout_position=False):
        self.captures.append(scout_position)
        self.e.frame = object()
        self.e.frame_t = self.clock.time()
        self.e.dirty = False
        self.clock.sleep(.12)
        words, model = self.views.pop(0)
        return self.e.frame, words, model

    def view(self, x=500, *, button=None, nodes=None, position_only=False):
        words = [dict(t=button, x=1100, y=530, w=100, h=20)] if button else []
        model = dict(here=(x, 345), zoom=1., nodes=nodes or [], position_only=position_only)
        self.views.append((words, model))
        return model

    def panel(self, r):
        self.panels.append(self.clock.time())
        self.clock.sleep(self.panel_time)
        return self.details.pop(0)

    def collect(self, todo, **kwargs):
        return flow.scout_collect(self.r, todo, close=False, stats=self.stats, **kwargs)

    def test_overview_swaps_battles_only_after_two_matching_new_names(self):
        self.view()
        self.view(390, button="无法抵达")
        self.details = [dict(detail(n), kind="作战") for n in
                        ("灌水贤者", "灌水贤者", "猎犬病原", "猎犬病原")]
        rows = self.collect([node("作战"), node("作战", 2)], overview=True)
        self.assertEqual([row[1]["name"] for row in rows], ["灌水贤者", "猎犬病原"])
        self.assertEqual(self.taps, [(601, 345), (592, 345)])
        self.assertEqual(len(self.panels), 4)

    def test_overview_ambiguous_switch_requires_a_close(self):
        self.view()
        self.view(390, button="前往")
        self.details = [dict(detail(n), kind="作战") for n in
                        ("灌水贤者", "灌水贤者", "猎犬病原", "灌水贤者", "灌水贤者")]
        with patch.object(flow, "_close_node_panel", return_value=False) as close:
            rows = self.collect([node("作战"), node("作战", 2)], overview=True)
        close.assert_called_once()
        self.assertIsNone(rows[-1][1])

    def test_normal_battle_waits_out_stale_emergency(self):
        self.view()
        self.details = [dict(detail("焦土之家"), kind="紧急作战"), dict(detail("预算否决"), kind="作战")]
        result = self.collect([node("作战")])
        self.assertEqual(result[0][1]["name"], "预算否决")
        self.assertEqual(len(self.taps), 1)

    def test_recover_dot_label_needs_caption_and_two_exact_reads(self):
        import numpy as np
        frame = np.zeros((90, 140, 3), np.uint8)
        gray = np.zeros((90, 140), np.uint8)
        n = dict(x=70, y=35, label="空节点")
        with patch.object(arkinfo, "_cached_ocr", side_effect=["先行", "先行一步", "先", "先行一步", "先行一步"]) as ocr:
            arkinfo._recover_dot_label(self.e, frame, gray, n, 140)
            ocr.assert_not_called()
            gray[46:65:2, 35:105:2] = 255
            for expected in ("未知节点", "未知节点", "先行一步"):
                arkinfo._recover_dot_label(self.e, frame, gray, n, 140)
                self.assertEqual(n["label"], expected)

    def test_partial_title_is_reread_without_a_second_tap(self):
        self.view()
        self.details = [dict(detail("失与得"), kind=None), detail("失与得", "失去的空洞与无措")]
        result = self.collect([node("失与得", 3)])
        self.assertEqual(len(self.taps), 1)
        self.assertEqual(len(self.panels), 2)
        self.assertEqual(result[0][1]["kind"], "事件")
        self.assertEqual(result[0][1]["desc"], "失去的空洞与无措")

    def test_first_map_handoff_then_new_frame_for_next_node(self):
        self.view()
        initial = self.capture(self.r)
        self.view(390, button="前往")
        self.details = [detail("不期而遇"), detail("曲折密道")]
        result = self.collect([node("不期而遇"), node("曲折密道", 2)], initial=initial)
        self.assertEqual([x[1]["name"] for x in result], ["不期而遇", "曲折密道"])
        self.assertEqual(self.taps, [(601, 345), (592, 345)])
        self.assertEqual(self.captures, [False, True])
        self.assertEqual(self.stats["shared"], 1)
        self.assertEqual(len(self.panels), 2)

    def test_full_survey_reads_visible_neighbor_before_recenter_without_mixing_results(self):
        # The second planned tile is behind the panel. The third one's
        # panel moves the camera far enough to expose it.
        todo = [node("不期而遇"), node("曲折密道", 5), node("羽瞰点", 2)]
        for x in (500, 390, 290):
            self.view(x, button="无法抵达" if x < 500 else None, position_only=x < 500)
        self.details = [detail(t) for t in ("不期而遇", "羽瞰点", "曲折密道")]
        with patch.object(flow, "_close_node_panel", side_effect=AssertionError):
            rows = self.collect(todo, flexible=True)
        self.assertEqual(self.taps, [(601,345), (592,345), (795,345)])
        self.assertEqual([r[0]["ij"] for r in rows], [(1,0), (5,0), (2,0)])
        self.assertEqual([r[1]["name"] for r in rows], ["不期而遇", "曲折密道", "羽瞰点"])
        self.assertEqual([r[3] for r in rows], [self.taps[i] for i in (0,2,1)])
        self.assertEqual(self.stats["visible_first"], 1)

    def test_flexible_read_never_substitutes_an_occluded_or_same_label_panel(self):
        todo = [node("不期而遇"), node("曲折密道", 5), node("不期而遇", 2), node("羽瞰点", 4,-2)]
        self.view()
        self.view(390, button="无法抵达")
        self.details = [detail("不期而遇")]
        with patch.object(flow, "_close_node_panel", side_effect=flow.FlowFail("恢复视角")):
            with self.assertRaisesRegex(flow.FlowFail,"恢复视角"):
                self.collect(todo, flexible=True)
        self.assertEqual(self.taps, [(601,345)])
        self.assertFalse(self.stats["visible_first"])

    def test_expired_dirty_and_superseded_captures_are_rejected(self):
        for kind in ("expired", "dirty", "superseded"):
            with self.subTest(kind=kind):
                self.view()
                original = self.capture(self.r)
                if kind == "expired":
                    self.clock.sleep(.9)
                if kind == "dirty":
                    self.e.dirty = True
                if kind == "superseded":
                    self.e.frame = object()
                self.view(420)
                self.details = [detail("不期而遇")]
                self.collect([node("不期而遇")], initial=original)
                self.assertEqual(self.taps[-1], (521, 345))
        self.assertFalse(self.stats["shared"])

    def test_obstructed_node_closes_on_full_map_and_uses_verified_new_view(self):
        self.view(460, button="前往", position_only=True)
        self.view(500)
        self.details = [detail("秘境行商")]
        full = dict(here=(460, 345), nodes=[node("不期而遇")])
        with patch.object(flow, "_map_view", return_value=(object(), self.views[0][0], full)) as expand, \
                patch.object(flow, "_map_blank", return_value=(180, 560)) as blank:
            self.collect([node("秘境行商", 6, 2)])
        expand.assert_called_once()
        self.assertIs(blank.call_args.args[0], full)
        self.assertEqual(self.captures, [True, False])
        self.assertEqual(self.taps, [(180, 560), (1106, 547)])
        self.assertEqual(self.stats["shared"], 1)

    def test_no_panel_label_after_a_tap_requires_an_independent_check(self):
        self.view()
        self.view(460)  # full-frame OCR missed the panel
        self.view(460, button="步行前往")
        self.view()
        self.details = [detail("不期而遇"), detail("秘境行商")]
        with patch.object(flow, "_map_blank", return_value=(180, 560)):
            self.collect([node("不期而遇"), node("秘境行商", 6, 2)])
        self.assertEqual(self.taps, [(601, 345), (180, 560), (1106, 547)])
        self.assertNotIn((1066, 547), self.taps)

    def test_identical_labels_have_independent_panels(self):
        self.view()
        self.view(390, button="无法抵达")
        self.view()
        self.details = [detail("未知的诡秘", "甲"), detail("未知的诡秘", "乙")]
        result = self.collect([node("未知的诡秘"), node("未知的诡秘", 2)])
        self.assertEqual([x[1]["desc"] for x in result], ["甲", "乙"])
        self.assertEqual(len(self.taps), 3)
        self.assertEqual(len(self.captures), 3)
        self.assertEqual(self.stats["panel_count"], 2)

    def test_stuck_panel_does_not_relabel_previous_result(self):
        self.view()
        self.details = [detail("未知的诡秘")]
        with patch.object(flow, "_close_node_panel", return_value=False):
            result = self.collect([node("未知的诡秘"), node("未知的诡秘", 2)])
        self.assertIsNone(result[1][1])
        self.assertEqual(len(self.taps), 1)

    def test_event_battle_button_aborts_without_a_tap(self):
        self.view(button="出发前往")
        with self.assertRaises(flow.FlowFail):
            self.collect([node("秘境行商", 6, 2)])
        self.assertFalse(self.taps)

    def test_panel_poll_includes_ocr_time_but_keeps_initial_animation_wait(self):
        for duration in (.02, .20):
            self.panel_time = duration
            self.view()
            self.details = [detail("错误节点"), detail("目标")]
            start = self.clock.time()
            result = self.collect([node("目标")])
            self.assertEqual(result[0][1]["name"], "目标")
            self.assertAlmostEqual(self.panels[-2]-start, .12+.03+.12)
            self.assertAlmostEqual(self.panels[-1]-self.panels[-2], max(.12, duration))

    def test_scout_output_reports_phases_without_changing_node_rows(self):
        self.view(nodes=[node("不期而遇")])
        self.view()
        self.details = [detail("不期而遇", "同名详情")]
        with patch.object(arkinfo, "floor_best", return_value=None), patch.object(flow, "cover_update"):
            flow.rogue_scout(self.r, [])
        self.assertIn("scout 1个节点 [590ms]", self.lines[0])
        self.assertIn("不期而遇@601,345(1步): 事件·不期而遇", self.lines[1])
        for label in ("准备 120", "定位 0", "点击 30", "等待 120", "详情识别 200", "关面板及复核 120", "地图 1次"):
            self.assertIn(label, self.lines[2])

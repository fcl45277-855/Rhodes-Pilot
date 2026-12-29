"""The early scout camera probe can reject drift but cannot supply a partial map."""
from collections import Counter
import sys
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from recognition.scripts import arkinfo

with patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkflow as flow


class ScoutLatency(TestCase):
    def setUp(self):
        self.origin = dict(here=(540, 320), zoom=1., nodes=[dict(ij=(3, 0), x=843, y=320)])
        self.e = SimpleNamespace(dry=False, dirty=False, frozen=None, tap=Mock())
        self.r = SimpleNamespace(e=self.e)
        self.stats = Counter()

    def frame(self, x=540, dy=0, button=""):
        self.e.frame, self.e.frame_t, self.e.dirty = object(), time.time(), False
        words = [dict(t=button, x=1100)] if button else []
        marker = dict(here=(x, 320+dy), zoom=1., position_only=True, nodes=[])
        return self.e.frame, words, marker

    def test_drift_covered_and_stale_views_cannot_supply_a_map(self):
        for options in (dict(x=537), dict(dy=9), dict(button="步行前往"), dict(button="无法抵达"), {}):
            with self.subTest(options=options):
                view = self.frame(**options)
                if not options:
                    self.e.dirty = True
                with patch.object(flow, "rogue_on_map", return_value=view) as read, \
                        patch.object(flow, "_map_view", side_effect=AssertionError):
                    trial = flow._scout_restore_probe(self.r, self.origin, self.stats)
                    read.assert_called_once_with(self.r, scout_position=True)
                    self.assertFalse(flow._scout_restored(self.e, trial, self.origin))
        self.assertEqual(self.stats["restore_moving"], 5)
        self.e.tap.assert_not_called()

    def test_near_camera_requires_entire_map_and_right_hand_nodes(self):
        view = self.frame(x=542)
        for nodes in (self.origin["nodes"], [], [dict(ij=(3, 0), x=843, inferred=True)]):
            result = (*view[:2], dict(self.origin, nodes=nodes))
            with patch.object(flow, "rogue_on_map", return_value=view), \
                    patch.object(flow, "_map_view", return_value=result) as full:
                trial = flow._scout_restore_probe(self.r, self.origin, self.stats)
                full.assert_called_once_with(self.e, *view[:2], scout_marker=view)
                self.assertIs(trial, result)
                self.assertEqual(flow._scout_restored(self.e, trial, self.origin),
                                 nodes == self.origin["nodes"])

    def test_marker_only_reused_for_expansion_on_the_identical_frame(self):
        self.e.scene = Mock(return_value="rogue_run")
        view = self.frame(x=542)
        with patch.object(arkinfo, "rogue_on_map_screen", return_value=True), \
                patch.object(arkinfo, "rogue_map", return_value=self.origin) as full, \
                patch.object(arkinfo, "floor_fill") as fill:
            self.assertIs(flow._map_view(self.e, *view[:2], scout_marker=view)[2], self.origin)
            self.assertEqual(full.call_args.kwargs["anchor"], (542, 320, 1.))
            self.assertIsNone(flow._map_view(self.e, view[0], [], scout_marker=view)[2])
            fresh = self.frame(x=542)
            self.assertIsNone(flow._map_view(self.e, *fresh[:2], scout_marker=view)[2])
            self.assertIsNone(flow._map_view(self.e, *view[:2], scout_marker=view)[2])
            full.assert_called_once()
            fill.assert_called_once()

    def test_moving_camera_triggers_independent_full_read_or_battle_stop(self):
        for button in ("", "出发前往"):
            with self.subTest(button=button):
                self.stats.clear()
                current = (*self.frame(button="前往")[:2], self.origin)
                calls, verified = [], []

                def capture(r, *, scout_position=False):
                    calls.append(scout_position)
                    if scout_position:
                        return self.frame(x=430, button=button)
                    return (*self.frame()[:2], self.origin)

                def close():
                    return flow._close_node_panel(self.r, current=current, verified=verified,
                                                  scout_origin=self.origin, scout_stats=self.stats)

                with patch.object(flow, "rogue_on_map", capture), patch.object(flow.time, "sleep"):
                    if button:
                        with self.assertRaisesRegex(flow.FlowFail, "待打的战斗"):
                            close()
                        self.assertFalse(verified)
                        self.assertEqual(calls, [True])
                    else:
                        self.assertTrue(close())
                        self.assertEqual(calls, [True, False])
                        self.assertIs(verified[0][2], self.origin)
                        self.assertIs(verified[0][0], self.e.frame)
                        self.assertEqual(self.stats["restore_retry"], 1)
                self.e.tap.assert_called_once()
                self.e.tap.reset_mock()

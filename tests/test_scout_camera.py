"""Panel close timing. All frames and clock readings are synthetic."""
from collections import Counter
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from recognition.scripts import arkinfo

with patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkflow as flow


def model(x=252, y=242):
    return dict(here=(x, y), zoom=1., nodes=[dict(ij=(6, -1), x=x+606, y=y-101)])


def words(label="步行前往"):
    return [dict(t=label, x=1100, y=530, w=100, h=20)]


class ScoutCamera(TestCase):
    def setUp(self):
        self.now = 100.
        self.e = SimpleNamespace(scene=lambda *args: "rogue_run", dry=False, frozen=None,
                                 dirty=False, tap=self.tap)
        self.r = SimpleNamespace(e=self.e)
        self.views, self.captures, self.taps, self.verified = [], [], [], []
        self.stats = Counter()
        self.enterContext(patch.object(flow, "time", self))
        self.enterContext(patch.object(flow, "rogue_on_map", self.capture))
        self.enterContext(patch.object(flow, "_map_blank", return_value=(180, 560)))

    def perf_counter(self):
        return self.now

    time = perf_counter

    def sleep(self, delay):
        self.assertGreater(delay, 0)
        self.now += delay

    def tap(self, *point):
        self.taps.append(point)
        self.e.dirty = True
        self.sleep(.05)

    def frame(self, text, board):
        self.e.frame_t = self.now
        self.e.frame, self.e.words, self.e.dirty = object(), text, False
        return self.e.frame, self.e.words, board

    def capture(self, r, *, scout_position=False):
        self.captures.append(self.now)
        text, board, latency = self.views.pop(0)
        result = self.frame(text, board)
        self.sleep(latency)
        return result

    def close(self, current, **kwargs):
        self.verified.clear()
        return flow._close_node_panel(self.r, current=current, verified=self.verified,
                                      scout_origin=model(), scout_stats=self.stats, **kwargs)

    def test_far_panel_only_shared_for_close_next_tap_needs_a_new_marker(self):
        far = self.frame(words(), None)
        self.assertFalse(flow._same_scout_frame(self.e, far))
        self.views.append(([], model(), .55))
        self.assertTrue(self.close(far))
        self.assertEqual(self.stats, {"close_shared": 1, "restore_early": 1})
        self.assertEqual(len(self.captures), 1)
        self.assertEqual(self.taps, [(180, 560)])
        self.assertAlmostEqual(self.now, 100.94)
        self.assertTrue(flow._same_scout_frame(self.e, self.verified[0]))
        self.assertIsNot(self.verified[0][0], far[0])

    def test_bobbing_marker_needs_a_complete_matching_set_of_live_cells(self):
        def grid(dy):
            return dict(here=(530,300+dy),zoom=1.,nodes=[
                dict(ij=(x,y),label="作战",x=530+x*101,y=300+y*101+dy)
                for x in (1,2,4) for y in (0,1)])
        moved=grid(6)
        self.assertTrue(flow._scout_restored(self.e,self.frame([],moved),grid(0)))
        for change in (dict(label="紧急作战"),dict(inferred=True),dict(x=642)):
            moved=grid(6)
            moved["nodes"][0].update(change)
            self.assertFalse(flow._scout_restored(self.e,self.frame([],moved),grid(0)))

    def test_fast_ocr_still_waits_until_camera_safe(self):
        self.views.append(([], model(), .08))
        self.assertTrue(self.close(self.frame(words(), None)))
        self.assertAlmostEqual(self.now, 100.65)

    def test_expired_dirty_or_partial_read_never_shared(self):
        for key in ("expired", "dirty", "other_frame", "other_words", "frozen", "dry", "other_scene"):
            with self.subTest(key=key):
                current = self.frame(words(), None)
                if key == "expired":
                    self.sleep(.9)
                if key == "dirty":
                    self.e.dirty = True
                if key == "other_frame":
                    self.e.frame = object()
                if key == "other_words":
                    self.e.words = words()
                self.e.frozen = object() if key == "frozen" else None
                self.e.dry = key == "dry"
                self.e.scene = lambda *args: "unknown" if key == "other_scene" else "rogue_run"
                self.assertFalse(flow._scout_panel_frame(self.e, current))

    def test_shifted_marker_or_obscured_map_rechecked_just_once(self):
        for board in (model(228), model(y=199), None, dict(model(), zoom=1.713), dict(model(), nodes=[]),
                      dict(model(), nodes=[dict(model()["nodes"][0], inferred=True)])):
            with self.subTest(board=board):
                self.stats.clear()
                self.views.extend([([], board, .1), ([], model(), .4), ([], model(), .4)])
                self.assertTrue(self.close(self.frame(words(), None)))
                self.assertEqual(self.verified[-1][2], model())
                self.assertEqual(self.stats["restore_retry"], 1)
                start = self.now
                self.assertTrue(self.close(self.frame(words(), None)))
                self.assertAlmostEqual(self.captures[-1] - start, .65)
                self.assertEqual(self.stats["restore_early"], 0)

    def test_start_battle_is_not_a_node_panel(self):
        self.assertFalse(self.close(self.frame(words("出发前往"), None)))
        self.assertFalse(self.taps)
        self.views.append((words("出发前往"), model(), .2))
        with self.assertRaisesRegex(flow.FlowFail, "待打的战斗"):
            self.close(self.frame(words(), None))
        self.assertFalse(self.verified)
        self.assertEqual(self.taps, [(180, 560)])

    def test_non_scout_close_uses_original_schedule(self):
        current = self.frame(words(), None)
        self.views.extend([(words(), None, .4), ([], model(), .55)])
        self.assertTrue(flow._close_node_panel(self.r, current=current, verified=self.verified))
        self.assertEqual(len(self.captures), 2)
        self.assertAlmostEqual(self.now, 101.6)

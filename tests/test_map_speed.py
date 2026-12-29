"""Offline checks for full map scans and marker-only scout lookups."""
import sys
import time
import unittest
from importlib.util import find_spec
from statistics import median
from types import SimpleNamespace
from unittest.mock import Mock, patch

from recognition.scripts import arkinfo

with patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkflow


def old_planes(frame):
    import numpy as np
    return frame.min(axis=2).astype(np.float32), 255.0 - frame.max(axis=2).astype(np.float32)


def scene(*, x=611, panel=False, zoom=1., bright=False):
    """Draw a labelled lattice with gaps, a movable player and a synthetic marker."""
    import cv2
    import numpy as np
    rng = np.random.default_rng(123)
    bg, line = (204, 146) if bright else (19, 83)
    frame = rng.integers(bg, bg+10, (720, 1280, 3), np.uint8)
    marker = rng.integers(0, 256, (29, 23), np.uint8)
    large = cv2.resize(marker, None, fx=1.713, fy=1.713)
    y = 345
    words = [dict(t="行动力", x=1110, y=85, w=60, h=20)]
    if panel:
        words.append(dict(t="前往", x=1100, y=539, w=60, h=20))
    step = 101 * zoom
    cells = {(0, 0)}
    for i in range(-5, 6):
        for j in range(-2, 3):
            px, py = int(x+i*step), int(y+j*step)
            if 80 <= px <= 1205 and 160 <= py <= 600 and (i+j) % 5:
                cells.add((i, j))
                if (i+2*j) % 7 == 0:
                    cv2.circle(frame, (px, py), 7, (125,)*3, 2)
                    cv2.circle(frame, (px, py), 5, (48,)*3, -1)
                else:
                    title = ("不期而遇", "紧急作战", "先行一步", "未知的凶戾")[(i+j) % 4]
                    words.append(dict(t=title, x=px-30, y=py+(15 if zoom == 1. else 25), w=60, h=20))
                    cv2.circle(frame, (px, py), 13, (45, 60, 130), -1)
    for i, j in cells:
        for dx, dy in ((0, 1), (1, 0)):
            if (i+dx, j+dy) in cells and (i*3+j) % 4 != 1:
                px, py = int(x+i*step), int(y+j*step)
                cv2.line(frame, (px+dx*20, py+dy*20), (px+dx*int(step-20), py+dy*int(step-20)), (line,)*3, 2)
    tpl = marker if zoom == 1. else large
    h, w = tpl.shape
    left, top = x-int(w/2+24*zoom), y-int(h/2+2*zoom)
    frame[top:top+h, left:left+w] = tpl[:, :, None]
    return SimpleNamespace(
        gray=lambda f: cv2.cvtColor(f, cv2.COLOR_BGR2GRAY),
        nodes=SimpleNamespace(image=lambda name: None),
        _gray_tpl={("marker", 1.): marker, ("marker", 1.713): large},
        scene=Mock(return_value="rogue_run"), screen=Mock(return_value=(frame, words)),
        ocr_line=lambda *args: "", tap=Mock(),
    )


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "requires recognition dependencies")
class MapSpeed(unittest.TestCase):
    def test_marker_and_dot_pass_uses_one_capture_at_the_actual_zoom(self):
        import numpy as np
        for zoom, panel in ((1.,False),(1.,True),(1.713,False)):
            with self.subTest(zoom=zoom,panel=panel):
                e = scene(zoom=zoom,panel=panel)
                e.frame, words = e.screen()
                if panel:
                    e.frame[543:560,1110:1210] = 238
                gray = e.gray(e.frame)
                e.gray = lambda frame: gray
                e.dry = e.dirty = False
                e.frozen = None
                tpl = np.random.default_rng(41).integers(0,255,(18,18,3),dtype=np.uint8)
                e.nodes.image = lambda _: tpl
                right = 820 if panel else arkinfo.MAP_RIGHT
                expected = arkinfo.rogue_map(e,e.frame,words,right)
                with patch.object(arkinfo,"ap_read",return_value=("5",True,[])):
                    e._prepared_map = arkinfo.prepare_map_pass(e,e.frame)
                self.assertEqual(e._prepared_map[2],right)
                self.assertEqual(e._prepared_map[3].result()[1],zoom)
                with patch.object(arkinfo, "_marker_scores", side_effect=AssertionError), \
                        patch.object(arkinfo, "_empty_features", side_effect=AssertionError):
                    self.assertEqual(arkinfo.rogue_map(e,e.frame,words,right),expected)
                self.assertIsNone(e._prepared_map)
                e.tap.assert_not_called()

    def test_wrong_boundary_superseded_pixels_and_failed_worker_fall_back(self):
        e = scene()
        e.frame, words = e.screen()
        gray = e.gray(e.frame)
        e.gray = lambda frame: gray
        e.dry = e.dirty = False
        e.frozen = None
        expected = arkinfo.rogue_map(e,e.frame,words)
        for case in ("bounds","other_frame","other_gray","clock","dirty","failure"):
            with self.subTest(case=case):
                e.dp_clock = {} if case=="clock" else None
                e.dirty = case=="dirty"
                future = Mock()
                future.result.side_effect = RuntimeError("no worker")
                e._prepared_map = (e.frame.copy() if case=="other_frame" else e.frame,
                                   gray.copy() if case=="other_gray" else gray,
                                   820 if case=="bounds" else arkinfo.MAP_RIGHT, future)
                self.assertEqual(arkinfo.rogue_map(e,e.frame,words),expected)
                self.assertIsNone(e._prepared_map)
                self.assertEqual(future.result.call_count,int(case=="failure"))
                e.tap.assert_not_called()

    def test_whole_model_matches_original_planes(self):
        import numpy as np
        for zoom in (1., 1.713):
            for bright in (True, False):
                with self.subTest(zoom=zoom, bright=bright):
                    e = scene(zoom=zoom, bright=bright)
                    frame, words = e.screen()
                    for old, new in zip(old_planes(frame), arkinfo._line_planes(frame)):
                        np.testing.assert_array_equal(old, new)
                        self.assertEqual(new.dtype, np.float32)
                    with patch.object(arkinfo, "_line_planes", old_planes):
                        expected = arkinfo.rogue_map(e, frame, words)
                    self.assertEqual(expected["zoom"], zoom)
                    self.assertTrue(expected["edges"])
                    self.assertEqual(arkinfo.rogue_map(e, frame, words), expected)

    def test_all_cell_centres_match_after_panel_shift(self):
        for x, panel in ((611, False), (462, True)):
            r = SimpleNamespace(e=scene(x=x, panel=panel))
            full = arkflow.rogue_on_map(r)[2]
            with patch.object(arkinfo, "floor_fill") as fill, patch.object(arkinfo, "_line_planes") as lines:
                marker = arkflow.rogue_on_map(r, scout_position=True)[2]
                fill.assert_not_called()
                lines.assert_not_called()
            self.assertTrue(marker["position_only"])
            self.assertEqual(marker["here"], (x, 345))
            self.assertGreater(len(full["nodes"]), 10)
            for n in full["nodes"]:
                i, j = n["ij"]
                self.assertEqual((n["x"], n["y"]), (x+101*i, 345+101*j))

    def test_scout_reads_every_frame_and_closes_obstructing_panel(self):
        e = scene()
        e.screen.side_effect = [scene(x=462, panel=True).screen(), scene(x=611).screen()]
        node = dict(ij=(4, 0), label="不期而遇")
        with patch.object(arkflow, "_close_node_panel") as close, \
                patch.object(arkflow, "rogue_panel", return_value={"name": node["label"], "kind": "事件"}), \
                patch.object(arkflow.time, "sleep"):
            arkflow.scout_collect(SimpleNamespace(e=e), [node], close=False)
        close.assert_called_once()
        e.tap.assert_called_once_with(1015, 345)
        self.assertEqual(e.screen.call_count, 2)
        self.assertTrue(all(c.kwargs == {"fresh": True} for c in e.screen.call_args_list))
        self.assertEqual(e.scene.call_count, 2)

    def test_scene_and_map_guards_precede_marker_search(self):
        r = SimpleNamespace(e=scene())
        with patch.object(arkinfo, "rogue_map") as model:
            r.e.scene.return_value = "stage_map"
            self.assertIsNone(arkflow.rogue_on_map(r, scout_position=True)[2])
            r.e.scene.return_value = "rogue_run"
            r.e.screen.return_value = (r.e.screen()[0], [])
            self.assertIsNone(arkflow.rogue_on_map(r, scout_position=True)[2])
            model.assert_not_called()

    def test_weak_marker_still_requires_three_crosshair_arms(self):
        import cv2
        import numpy as np
        e = scene()
        for arms in (2, 3):
            peaks = np.zeros((40, 40), np.float32)
            peaks[22, 22] = .66
            with patch.object(cv2, "matchTemplate", side_effect=[peaks, np.zeros_like(peaks)]), \
                    patch.object(arkinfo, "_crosshair_arms", return_value=arms) as check:
                got = arkinfo.rogue_map(e, *e.screen(), scout_position=True)
            check.assert_called_once()
            self.assertEqual(got is not None, arms == 3)

    def test_zoomed_frozen_dry_and_supplied_anchors_still_scan_whole_map(self):
        for mode in ("zoomed", "frozen", "dry", "anchor"):
            with self.subTest(mode=mode):
                e = scene(zoom=1.713 if mode == "zoomed" else 1.)
                if mode in ("frozen", "dry"):
                    setattr(e, mode, True)
                kwargs = {"anchor": (611, 345, 1.)} if mode == "anchor" else {}
                full = arkinfo.rogue_map(e, *e.screen(), **kwargs)
                self.assertTrue(full["edges"])
                self.assertEqual(arkinfo.rogue_map(e, *e.screen(), scout_position=True, **kwargs), full)


def benchmark(repeat=7):
    """Median CPU wall time for one synthetic frame. Capture and OCR are excluded."""
    for panel in (False, True):
        r = SimpleNamespace(e=scene(x=462 if panel else 611, panel=panel))
        def ms(position=False):
            times = []
            for i in range(repeat+1):
                start = time.perf_counter()
                arkflow.rogue_on_map(r, scout_position=position)
                if i:
                    times.append((time.perf_counter()-start)*1000)
            return round(median(times), 2)
        with patch.object(arkinfo, "_line_planes", old_planes):
            old = ms()
        print(f"panel={panel}  original={old} ms  full={ms()} ms  scout={ms(True)} ms")

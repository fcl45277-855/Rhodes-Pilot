"""Frame, template and motion checks. No real controller, screenshots or local profile."""
from collections import Counter
from importlib.util import find_spec
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from recognition.scripts import arkinfo
with patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkd, arkflow


@skipUnless(find_spec("cv2") and find_spec("numpy"), "image libraries required")
class FrameReuse(TestCase):
    def setUp(self):
        import numpy as np
        self.f = np.zeros((720, 1280, 3), np.uint8)
        self.e = arkd.Engine.__new__(arkd.Engine)
        self.e.frame = self.f
        self.e.frame_t = time.time()
        self.e.words = self.e.frozen = self.e.dp_clock = None
        self.e.dirty = self.e.dry = False
        self.e.stats = Counter()

    def test_small_colour_scene_cache(self):
        e = self.e
        e.match = Mock(side_effect=[None, "hit", None])
        rule = dict(tpl=["Home.png"], roi=(0, 180, 180, 190))
        self.assertIsNone(e._scene_template(self.f, rule))
        self.f[3, 3] = 240
        self.assertIsNone(e._scene_template(self.f, rule))
        self.f[211, 33, 2] = 1
        self.assertEqual(e._scene_template(self.f, rule), "hit")
        self.assertIsNone(e._scene_template(self.f, dict(rule, th=.9)))
        self.assertEqual(e.match.call_count, 3)

    def test_native_widget_scan_is_joined_if_ocr_fails(self):
        e = self.e
        e.tasker = object()
        e._gray_tpl = {f: None for files, _, _ in arkd.WIDGETS.values() for f in files}
        e.screen = Mock(side_effect=ValueError("simulate OCR failure"))
        e.widgets = Mock(return_value=[])
        runner = arkd.Runner(e)
        with self.assertRaisesRegex(ValueError, "simulate OCR failure"):
            runner._read_dump_frame({})
        e.widgets.assert_called_once_with(self.f)
        pool = e._controls_pool
        e.screen = Mock(return_value=(self.f, []))
        self.assertEqual(runner._read_dump_frame({}), ([], []))
        self.assertIs(pool, e._controls_pool)
        pool.shutdown()

    def test_changed_pixels_never_hide_behind_sampling_or_ignore_mask(self):
        new = self.f.copy()
        new[60::120,80::160,2] = 1
        self.assertIsNone(self.e._changed_rects(self.f, new, [], []))
        self.assertEqual(self.e._changed_rects(self.f, new, [], [(0,0,1280,720)]), [])
        new = self.f.copy()
        new[713,1263,0] = 1
        self.assertTrue(self.e._changed_rects(self.f, new, [], []))

    def test_box_wait_reads_latest_stable_capture_only(self):
        e = self.e
        newer = self.f + 120
        now = [20.]
        def capture():
            e.frame, e.frame_t, e.words = newer.copy(), now[0], None
            return e.frame
        e.cap = Mock(side_effect=capture)
        e.screen = Mock()
        sleep = lambda s: now.__setitem__(0, now[0]+s)
        with patch.object(arkflow, "time", NS(time=lambda: now[0], perf_counter=lambda: now[0])):
            last = arkflow._box_pause(NS(e=e,breathe=sleep), self.f, .6)
            self.assertIs(last, e.frame)
            self.assertEqual(e.cap.call_count, 2)
            arkflow._read_after_box_motion(e, last)
            e.screen.assert_called_once_with()
            for key, value in [("dirty",True),("dp_clock",{}),("frame",newer.copy()),
                               ("frame_t",now[0]-.11),("words",[]),("frozen",newer),("dry",True)]:
                with self.subTest(key=key), patch.object(e,key,value):
                    e.screen.reset_mock()
                    arkflow._read_after_box_motion(e, last)
                    e.screen.assert_called_once_with(fresh=True)
            arkflow._read_after_box_motion(e, None)
            e.screen.assert_called_with(fresh=True)

    def test_atlas_repeat_skips_enumeration_and_rebuilds_removed_sample(self):
        runner = arkd.Runner(self.e)
        words = [dict(t=t, s=.98) for t in ("零件箱", "指挥等级", "行动力")]
        with tempfile.TemporaryDirectory() as td, patch.object(arkd, "HOME", Path(td)):
            runner.atlas("rogue_run", words, 1)
            jpg, = (Path(td)/"atlas").glob("*.jpg")
            with patch.object(arkd.os, "scandir", wraps=arkd.os.scandir) as scan:
                runner.atlas("rogue_run", words, 1)
                scan.assert_not_called()
            jpg.unlink()
            runner.atlas("rogue_run", words, 1)
            self.assertEqual(len(list((Path(td)/"atlas").glob("*.jpg"))), 1)

    def test_delayed_atlas_has_its_own_frame_and_bounded_queue(self):
        import cv2
        import numpy as np
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        release = Event()
        runner = arkd.Runner(self.e)
        runner.out = ["not in sample", "saved text"]
        words = [dict(t=t, s=.98) for t in ("零件箱", "指挥等级", "行动力")]
        with tempfile.TemporaryDirectory() as td, patch.object(arkd, "HOME", Path(td)):
            with ThreadPoolExecutor(1) as writer:
                self.e._atlas_writer = writer
                writer.submit(release.wait, 4)
                try:
                    for scene in ("first", "first", "second", "third", "fourth"):
                        runner.atlas(scene, words, 1)
                    self.assertFalse(release.is_set())
                    self.assertEqual(len(self.e._atlas_pending), 3)
                    self.f[:] = 255
                    runner.out[:] = ["different text"]
                finally:
                    release.set()
                for job in self.e._atlas_pending.values():
                    self.assertTrue(job.result(timeout=3))
                runner.atlas("first", words, 1)
                self.assertFalse(self.e._atlas_pending)
            files = list((Path(td)/"atlas").glob("*.jpg"))
            self.assertEqual(len(files), 3)
            for file in files:
                frame = cv2.imdecode(np.fromfile(file, dtype=np.uint8), 1)
                self.assertEqual(frame.max(), 0)
                self.assertEqual(file.with_suffix(".txt").read_text(encoding="utf-8"), "saved text")


class OperatorMetadata(TestCase):
    def test_one_read_for_roster_and_rarity_with_older_resource(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            e = NS(cfg={"maa_resource": [td]})
            data = {"chars": {"op": dict(name="机械师", profession="SUPPORT", rarity=6),
                              "summon": dict(name="结构性原理", profession="TOKEN", rarity=1)}}
            (Path(td)/"battle_data.json").write_text(json.dumps(data), encoding="utf8")
            with patch.object(arkinfo.json, "load", wraps=json.load) as load:
                self.assertIn("结构性原理", arkinfo.oper_names(e))
                self.assertNotIn("结构性原理", arkinfo.oper_names_real(e))
                self.assertEqual(arkinfo.oper_rarity(e)["莫菲丝"], 6)
                labels = [dict(t="莫菲丝",x=601,y=309,w=68,h=21,s=.99)]
                self.assertEqual(arkinfo._squad_cards(e, labels)[0][0][0], "莫菲丝")
                self.assertEqual(arkinfo._squad_cards(e, [])[0], [])
                self.assertEqual(load.call_count, 1)
            self.assertFalse(arkinfo.oper_names(NS(cfg={})))


class ScoutHandoff(TestCase):
    def test_only_visible_cells_at_the_same_positions_confirm_the_camera(self):
        cells = [dict(ij=(i,j), x=700+100*i, y=200+100*j, label="作战")
                 for i in range(3) for j in range(2)]
        before = dict(nodes=cells)
        same = arkflow._same_visible_lattice
        self.assertTrue(same(before, dict(nodes=cells[::-1])))
        for change in (dict(x=920),dict(inferred=True),dict(label="未知节点"),
                       dict(label="紧急作战"),dict(ij=(0,0))):
            self.assertFalse(same(before, dict(nodes=[*cells[:-1],dict(cells[-1], **change)])))
        self.assertFalse(same(dict(nodes=cells[:4]),dict(nodes=cells[:4])))

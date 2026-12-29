"""Offline coverage for optional OCR, native fallback and ambiguous HUD/card digits."""
from collections import Counter
from importlib.util import find_spec
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from recognition.scripts import arkbattle, arkclock, arkinfo, fastocr
with patch.object(sys, "path", list(sys.path)), patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkd


class Conditions(unittest.TestCase):
    @unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "vision libraries not installed")
    def test_exact_level_one_needs_ring_shaft_and_base(self):
        import cv2
        import numpy as np
        f = np.zeros((720,1280,3),np.uint8)
        f[180:191,460:462] = 245
        f[180:182,459] = 245
        f[189:191,458:463] = 245
        read = arkinfo._recruit_level_one
        self.assertFalse(read(f,460,184))
        cv2.circle(f,(460,184),15,(10,175,230),1)
        self.assertTrue(read(f,460,184))
        f[184:186,452] = 255
        self.assertTrue(read(f,460,184))
        f[183,452] = 255
        self.assertFalse(read(f,460,184))
        f[183:186,452] = 0
        f[184,453] = 255
        self.assertFalse(read(f,460,184))
        f[184,453] = 0
        f[180:191,466:468] = 245
        self.assertFalse(read(f,460,184))
        f[180:191,466:468] = 0
        f[189:191,458:463] = 0
        self.assertFalse(read(f,460,184))

    @unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "vision libraries not installed")
    def test_missing_name_requires_two_matching_unclipped_crops(self):
        import numpy as np
        f = np.zeros((720,1280,3),np.uint8)
        f[588:604,628:644] = 220
        e = Mock()
        with patch.object(arkinfo,"oper_names_real",return_value={"黍","余"}):
            for reads,expected in ((["黍","黍"],"黍"),(["余","黍"],None),(["未知","未知"],None)):
                e.ocr_line.side_effect = reads
                self.assertEqual(arkinfo._recover_short_name(e,f,649,547),expected)
            self.assertIsNone(arkinfo._recover_short_name(e,f,1221,547))
            self.assertIsNone(arkinfo._recover_short_name(e,f,394,547))

    def test_signature_requires_local_approved_models_and_interpreter(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", {"ARKFAST_FAST_OCR": "1"}):
            path = Path(tmp)
            self.assertIsNone(fastocr.load(path, path))
            for name in ("det.onnx", "rec.onnx", "top1.onnx", "keys.txt"):
                (path / name).write_bytes(name.encode())
            config = {"source": fastocr.signature(path, path), "device": 1}
            (path / "enabled.json").write_text(json.dumps(config))
            with patch.object(fastocr, "FastOCR") as reader:
                fastocr.load(path, path)
                reader.assert_called_once_with(path, path, 1)
                (path / "keys.txt").write_bytes(b"other")
                with self.assertRaises(ValueError):
                    fastocr.load(path, path)
                with patch.dict("os.environ", {"ARKFAST_FAST_OCR": "0"}):
                    self.assertIsNone(fastocr.load(path, path))

    def test_cost_respects_column_and_ambiguity(self):
        def read(*options):
            return arkinfo._recruit_cost_word([dict(t=t, x=x-4, y=285, w=8, h=14)
                                               for t, x in options], 649, 272)
        self.assertEqual(read(("60", 632), ("6", 662)), "6")
        self.assertEqual(read(("0", 645)), "0")
        self.assertEqual(read(("品6", 646)), "6")
        self.assertEqual(read(("12", 664)), "12")
        self.assertIsNone(read(("6", 662), ("1", 660)))
        self.assertIsNone(read(("9", 632), ("60", 660)))

    def test_skill_corrected_only_with_operator_and_effect(self):
        desc = "对目标所在地块上的所有地面敌人造成攻击力490%的法术伤害"
        label = arkinfo._verified_skill_label
        with patch.dict(sys.modules, {"arkbattle": arkbattle}):
            self.assertEqual(label("塔露拉", "照雯白夜", desc), "照霎白夜")
            self.assertEqual(label("塔露拉", "照雯白夜", "获得90%的庇护（持续一段时间后逐渐降低）"), "照雯白夜")
            self.assertEqual(label(None, "照雯白夜", desc), "照雯白夜")
            self.assertEqual(label("卡达", "照雯白夜", desc), "照雯白夜")


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class ImagePaths(unittest.TestCase):
    def test_batch_normalization_is_bit_exact_including_padding(self):
        import numpy as np
        data = np.arange(256, dtype=np.uint8).repeat(3).reshape(1, 3, 16, 16)
        expected = data.astype("float32")*(2/255)-1
        np.testing.assert_array_equal(expected, fastocr._normalized(data))

    def test_background_warmup_and_first_read_share_only_the_same_shape(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Lock, Event
        f = fastocr.FastOCR.__new__(fastocr.FastOCR)
        f.model, f.detector_path, f.device, f.ort = "rec", "det", 1, object()
        f.recognizers, f.panel_detector, f.digit_recognizer = {}, None, None
        f._model_locks = {k:Lock() for k in (*fastocr.WIDTHS, "digits", "panel")}
        f._preparing = False
        started, gate, done = Event(), Event(), Event()
        def compile_model(api, path, device, dims):
            if dims == (fastocr.BATCH, 320):
                started.set()
                if not gate.wait(4):
                    raise AssertionError("background warm-up blocked the caller")
            if path == "det":
                done.set()
            return dims
        with patch.object(fastocr, "_session", side_effect=compile_model) as build:
            f.prepare_ui()
            try:
                self.assertTrue(started.wait(3))
                f.prepare_ui()
                f._load_shape("digits")
                self.assertEqual(f.digit_recognizer, (1, 320))
            finally:
                gate.set()
            with ThreadPoolExecutor(2) as workers:
                list(workers.map(f._load_shape, [320, 640]))
            self.assertTrue(done.wait(4))
            f._load_shape("panel")
            self.assertEqual(set(f.recognizers), set(fastocr.WIDTHS))
            self.assertEqual(build.call_count, len(fastocr.WIDTHS) + 2)

    def test_complete_hp_and_dialog_lines_never_use_substrings(self):
        f = fastocr.FastOCR.__new__(fastocr.FastOCR)
        f._short_line = Mock()
        for value in (None, "3", "3/2", "4/5/6", "0/9", "3/0", "９/９", "03/6", "1/199", "1/9x"):
            f._short_line.return_value = value
            self.assertIsNone(f.fraction(self.frame))
        f._short_line.return_value = "3/18"
        self.assertEqual(f.fraction(self.frame), "3/18")
        f._short_line.return_value = "确认购买"
        self.assertIsNone(f.label_hint(self.frame, ("购买",)))
        self.assertEqual(f.label_hint(self.frame, ("确认购买",)), "确认购买")

    def setUp(self):
        import numpy as np
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.e = arkd.Engine.__new__(arkd.Engine)
        self.e.stats = Counter()
        self.e.cfg = dict(min_score=.6)
        self.e._native_words = Mock(return_value=["native"])
        self.e.fast_ocr = Mock()
        self.full = (0, 0, 1280, 720)
        self.mods = patch.dict(sys.modules, {"arkclock": arkclock})
        self.mods.start()
        self.addCleanup(self.mods.stop)

    def test_small_rois_and_battle_keep_native(self):
        self.assertEqual(self.e._ocr_raw(self.frame, (0, 0, 100, 75)), ["native"])
        self.assertEqual(self.e._ocr_raw(self.frame, self.full, True), ["native"])
        with patch.object(arkclock, "time_state", return_value={"paused": True}):
            self.assertEqual(self.e._ocr_raw(self.frame, self.full), ["native"])
        self.e.fast_ocr.read.assert_not_called()

    def test_single_line_digits_are_complete_high_confidence_ctc_sequences(self):
        import numpy as np
        f = fastocr.FastOCR.__new__(fastocr.FastOCR)
        f.keys = ["", "1", "2", "O", " ", "０"]
        tile = self.frame[:30, :50]
        tile[4:9] = 235
        ids = np.zeros((1, 40, 1), dtype="int64")
        score = np.full(ids.shape, .999, dtype="float32")
        f.digit_recognizer = Mock(return_value=(ids, score))
        ids[0, :5, 0] = [1, 1, 0, 1, 2]
        self.assertEqual(f.digits(tile), "112")
        self.assertEqual(f.digit_recognizer.call_args.args[0].shape, (1, 3, 48, 320))
        score[0, 4, 0] = .969
        self.assertIsNone(f.digits(tile))
        score.fill(.999)
        for new in (3, 4, 5):
            ids[0, 4, 0] = new
            self.assertIsNone(f.digits(tile))
        ids[0, 4:6, 0] = [2, 1]
        self.assertIsNone(f.digits(tile))
        ids.fill(0)
        self.assertIsNone(f.digits(tile))
        for bad in (self.frame[:30, :210], tile[:, :, 0], tile[:3], tile*0):
            f.digit_recognizer.reset_mock()
            self.assertIsNone(f.digits(bad))
            f.digit_recognizer.assert_not_called()
        score[0, 0, 0] = np.nan
        with self.assertRaises(ValueError):
            f.digits(tile)

    def test_digits_are_isolated_from_native_reads_and_errors(self):
        e = self.e
        e.frame = self.frame
        e._line_native = Mock(return_value="native")
        roi = (15, 25, 40, 28)
        with patch.object(arkclock, "time_state", return_value={"sure": False}):
            self.assertFalse(e._allow_ui_digits("rogue_run"))
        with patch.object(arkclock, "time_state", return_value=None), patch.object(arkd, "log"):
            self.assertFalse(e._allow_ui_digits("battle"))
            self.assertTrue(e._allow_ui_digits("rogue_recruit"))
            e._ui_digits = e._allow_ui_digits("rogue_run")
            self.assertTrue(e._ui_digits)
            e.fast_ocr.digits.side_effect = ["0", None, ValueError()]
            with patch.object(arkinfo, "_OCR_CACHE", {}):
                self.assertEqual(arkinfo._cached_ocr(e, self.frame, roi), "0")
                e._ui_digits = False
                self.assertEqual(arkinfo._cached_ocr(e, self.frame, roi), "native")
            e._ui_digits = True
            self.assertEqual(e.ocr_line(self.frame, roi), "0")
            self.frame[26, 15] = 1
            self.assertEqual(e.ocr_line(self.frame, roi), "native")
            self.frame[26, 15] = 2
            self.assertEqual(e.ocr_line(self.frame, roi), "native")
            self.assertIsNotNone(e.fast_ocr)
            self.assertFalse(e._allow_ui_digits("rogue_run"))

    def test_only_first_controller_call_per_http_worker_is_metered(self):
        from concurrent.futures import ThreadPoolExecutor
        def tap(ns):
            with patch.object(arkd.time, "perf_counter_ns", return_value=ns):
                self.e.tap(50, 50)
        self.e.frame = self.frame
        self.e.controller = Mock()
        self.e.dry = True
        arkd._input_meter.first = None
        self.addCleanup(setattr, arkd._input_meter, "first", 0)
        tap(123)
        self.e.controller.post_click.assert_not_called()
        self.assertIsNone(arkd._input_meter.first)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(arkd._mark_input).result()
        self.assertIsNone(arkd._input_meter.first)
        self.e.dry = False
        tap(400)
        tap(520)
        self.assertEqual(arkd._input_meter.first, 400)
        self.assertEqual(self.e.controller.post_click.call_count, 2)

    def test_threshold_and_filter_preserved(self):
        self.e.fast_ocr.read.return_value = [
            ((1, 2, 3, 4), "招募", .78), ((1, 2, 3, 4), "!", .97), ((5, 6, 7, 8), "确认", .57)]
        with patch.object(arkclock, "time_state", return_value=None):
            words = self.e._ocr_raw(self.frame, self.full)
            self.assertEqual(words, [dict(t="招募", n="招募", x=1, y=2, w=3, h=4, s=.78)])
            self.e._native_words.assert_not_called()

    def test_failures_fall_back_in_same_call(self):
        self.frame[300:] = 255
        self.e.fast_ocr.read.side_effect = [None, [], RuntimeError("DML")]
        with patch.object(arkclock, "time_state", return_value=None), patch.object(arkd, "log"):
            for _ in range(4):
                self.assertEqual(self.e._ocr_raw(self.frame, self.full), ["native"])
        self.assertIsNone(self.e.fast_ocr)
        self.assertEqual(self.e.stats["ocr"], 4)

    def test_uncertain_dark_hud_needs_two_distinct_nonbattle_anchors(self):
        line = lambda title, score=.97: ((40, 50, 100, 30), title, score)
        for clock, words, accept in (
            (dict(sure=False), [line("是否跳过剧情")], False),
            (dict(sure=False), [line("编辑零件箱"), line("行动力", .7)], False),
            (dict(sure=False), [line("通过步数"), line("通过层数")], True),
            (dict(sure=False), [line("本次作战"), line("·完美的战术")], True),
            (dict(sure=False), [line("本次作战·完美的战术")], False),
            (dict(sure=False), [line("快捷编队"), line("编队上限", .75)], False),
            (dict(sure=False), [line("快捷编队"), line("编队上限")], True),
            (dict(sure=False, sel=True), [line("快捷编队"), line("编队上限")], False),
            (dict(sure=False, speed=2), [line("本次作战"), line("完美的战术")], False),
            (dict(sure=True), [line("通过步数"), line("通过层数")], False),
            (dict(sure=False, paused=True), [line("OPERATION"), line("ISW-NO")], False),
            (dict(sure=False), [line("确认"), line("取消")], False),
        ):
            self.e.fast_ocr.read.return_value = words
            with patch.object(arkclock, "time_state", return_value=clock):
                result = self.e._ocr_raw(self.frame, self.full)
            self.assertEqual(result != ["native"], accept)

    def test_no_reuse_after_one_pixel_or_position_change(self):
        obj = fastocr.FastOCR.__new__(fastocr.FastOCR)
        obj.cache = {}
        point = (5, 6, 11, 12)
        obj._boxes = lambda img: [point]
        obj._crop = lambda img, box: (box, img[:12, :11])
        obj._decode = Mock(side_effect=lambda inputs, w: [(k, ("9", .99)) for k, _, _ in inputs])
        self.assertEqual(obj.read(self.frame), [(point, "9", .99)])
        obj.read(self.frame.copy())
        self.assertEqual(obj._decode.call_count, 1)
        self.frame[1, 1, 2] ^= 1
        obj.read(self.frame)
        point = (6, 6, 11, 12)
        obj.read(self.frame)
        self.assertEqual(obj._decode.call_count, 3)
        obj._crop = lambda img, box: (box, img[:6, :300])
        self.assertIsNone(obj.read(self.frame))

    def test_shield_needs_two_matching_crops_and_visible_digit_count(self):
        self.frame.fill(30)
        self.frame[48:51, 255:264] = 113
        self.frame[37:51, 273:279] = 146
        read = lambda: arkinfo._recover_run_shield(Mock(), self.frame)
        with patch.object(arkinfo, "_cached_ocr", side_effect=["8", "8", "8", "9", "8", "8", "18", "18"]):
            self.assertEqual(read(), "8")
            self.assertIsNone(read())
            self.frame[37:51, 282:289] = 146
            self.assertIsNone(read())
            self.assertEqual(read(), "18")

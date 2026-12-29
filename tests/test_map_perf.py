"""Offline invariants for per-frame map geometry and part description lookup."""
from importlib.util import find_spec
import random
import re
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from recognition.scripts import arkinfo


def longest(a, b):
    return max((len(a[i:j]) for i in range(len(a)) for j in range(i+1, len(a)+1)
                if a[i:j] in b), default=0)


class PartDescriptionTests(unittest.TestCase):
    def test_longest_contiguous_run(self):
        rng = random.Random(19)
        for _ in range(250):
            a, b = ("".join(rng.choices("零件ae/行", k=rng.randrange(15))) for _ in range(2))
            self.assertEqual(arkinfo._lcs_len(a, b), longest(a, b))

    def test_short_runner_up_must_still_veto(self):
        for strict, n in [(False, 6), (True, 8)]:
            text = "abcdefgh"[:n]
            parts = {"a": {"usage": text}, "b": {"usage": text[:-1] + "x"}}
            with patch.object(arkinfo, "parts_data", return_value={"parts": parts}):
                self.assertIsNone(arkinfo.part_by_desc(text, strict=strict))
                self.assertEqual(arkinfo.part_by_desc(text, ["a"], strict=strict), "a")
                parts["b"]["usage"] = text[:-2] + "xy"
                self.assertEqual(arkinfo.part_by_desc(text, strict=strict), "a")

    def test_catalogue_agrees_with_exhaustive_scoring(self):
        clean = lambda t: re.sub(r"[\s，,。（）()]", "", t)
        parts = {name: clean(p["usage"]) for name, p in arkinfo.parts_data()["parts"].items()}
        self.assertTrue(parts)
        for text in parts.values():
            # A clipped and punctuated OCR fragment, including ambiguous effects.
            query = text[:4] + "， " + text[4:12]
            ranked = sorted(((longest(clean(query), usage), n) for n, usage in parts.items()), reverse=True)
            for strict, n in [(False, 6), (True, 8)]:
                top, name = ranked[0]
                expected = name if top >= n and top - ranked[1][0] >= 2 else None
                self.assertEqual(arkinfo.part_by_desc(query, strict=strict), expected)


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "requires recognition dependencies")
class MapFrameTests(unittest.TestCase):
    def test_filter_cache_stays_with_one_frame_and_centre(self):
        import numpy as np
        plane = np.zeros((128, 128), np.float32)
        first = arkinfo._MapFeat(plane, plane, 1.)
        second = arkinfo._MapFeat(plane.copy(), plane.copy(), 1.)
        with patch.object(arkinfo._MapFeat, "_dot", side_effect=[False, True, True]) as probe:
            self.assertFalse(first.dot(50.1, 46.9))
            self.assertFalse(first.dot(50.8, 46.2))
            self.assertTrue(first.dot(51., 46.2))
            self.assertTrue(second.dot(50.1, 46.9))
            self.assertEqual(probe.call_count, 3)

    def test_empty_scores_survive_peak_suppression(self):
        import numpy as np
        gray = np.zeros((720, 1280), np.uint8)
        tpl = np.zeros((17, 19, 3), np.uint8)
        scores = np.zeros((100, 160), np.float32)
        scores[11, 0] = .98
        scores[14, 25] = .92
        scores[14, 26] = .89
        scores[56, 152] = .62
        scores[60, 85] = .619
        with patch("cv2.matchTemplate", return_value=scores.copy()):
            result, dimensions, peaks = arkinfo._empty_features(gray, tpl, 1., 820)
        self.assertEqual(dimensions, (19, 17))
        self.assertEqual(peaks, [(0, 11), (26, 14), (152, 56)])
        np.testing.assert_array_equal(result, scores)

    def test_frozen_map_uses_same_empty_scores_for_pitch_and_nodes(self):
        import cv2
        import numpy as np
        rng = np.random.default_rng(98)
        frame = np.zeros((720, 1280, 3), np.uint8)
        marker = rng.integers(0, 256, (47, 23), dtype=np.uint8)
        dot = rng.integers(0, 256, (18, 18, 3), dtype=np.uint8)
        frame[300:347, 500:523] = marker[..., None]
        frame[316:334, 627:645] = dot
        e = SimpleNamespace(_gray_tpl={("marker", 1.): marker}, frozen=frame,
                            gray=lambda f: cv2.cvtColor(f, cv2.COLOR_BGR2GRAY),
                            nodes=SimpleNamespace(image=lambda name: dot), ocr_line=lambda *a: "")
        with patch.object(arkinfo, "_empty_features", wraps=arkinfo._empty_features) as dots:
            model = arkinfo.rogue_map(e, frame, [])
            self.assertEqual(model["labels"][(1, 0)], "空节点")
            dots.assert_called_once()
        # A new frame must not inherit the previous match or speculative scores.
        frame[316:334, 627:645] = 0
        self.assertNotIn((1, 0), arkinfo.rogue_map(e, frame, [])["labels"])
        e.frozen = None
        with patch.object(arkinfo, "_empty_features") as dots:
            self.assertTrue(arkinfo.rogue_map(e, frame, [], scout_position=True)["position_only"])
            dots.assert_not_called()

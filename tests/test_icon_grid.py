from importlib.util import find_spec
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from recognition.scripts import arkinfo


class ClippedLabels(TestCase):
    def test_clear_price_or_different_title_is_not_replaced(self):
        recover = arkinfo._clipped_event_effect
        event, title = "金色凝滞", "尝试发出求援信号"
        self.assertEqual(recover(event, title, ["休用留左的切草类"]), ["使用留存的招募券"])
        self.assertEqual(recover(event, title, ["消耗1生命使用留存券"]), ["消耗1生命使用留存券"])
        self.assertEqual(recover(event, "别的选项", ["使用留左"]), ["使用留左"])
        self.assertEqual(recover("未知", title, ["使用留左"]), ["使用留左"])
        self.assertEqual(recover(event, title, []), [])

    def test_joined_hp_on_dimmed_event(self):
        with patch.object(arkinfo, "_blue_digits", return_value=""), \
                patch.object(arkinfo, "_cached_ocr", return_value="10/10"):
            self.assertIsNone(arkinfo._recover_run_life(Mock(), object()))
            self.assertEqual(arkinfo._recover_run_life(Mock(), object(), joined="10/10"), "10/10")
            self.assertIsNone(arkinfo._recover_run_life(Mock(), object(), joined="10/11"))


@skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class BatchRecognition(TestCase):
    def test_offline_icons_do_not_read_or_change_the_live_profile(self):
        import os
        import sys
        from types import SimpleNamespace as NS
        from recognition.scripts import arkicons
        with patch.dict(os.environ, ARKFAST_OFFLINE="1", ARKFAST_ICON_DIR=""), patch.dict(
                sys.modules, arkicons=arkicons), patch.object(arkicons.os.path,"isdir") as probe, patch.object(
                arkicons,"thumb",side_effect=AssertionError("unexpected icon access")):
            self.assertEqual(arkicons._learned(), [])
            probe.assert_not_called()
            self.assertFalse(arkicons.learn("测试","relic",None))
            engine = NS(frozen=None,dry=False)
            with patch.object(arkicons,"learn") as learn:
                arkinfo._learn_icons(engine,Mock(),[("测试","part",80,80)])
                arkinfo._remember_exchange(engine,"relic",[{"sel":False}],"测试")
                self.assertIsNone(engine._exchange_seen)
                learn.assert_not_called()

    def test_exchange_same_slot_needs_same_art_and_adjacent_grid(self):
        import numpy as np
        import sys,os
        from types import SimpleNamespace as NS
        from recognition.scripts import arkicons
        rng = np.random.default_rng(377)
        def cell(i):
            return dict(x=735+110*i, y=225, k=i, r=0, sel=False,
                        crop=rng.integers(30,200,(104,104,3),dtype=np.uint8))
        original = [cell(0),cell(1)]
        tint = original[0]["crop"].copy()
        tint[:,:,1] += 23
        chosen = [dict(original[0],sel=True,crop=tint), original[1]]
        for case in ("same","changed","other","scroll","unknown","dry","left","selected","multiple"):
            e = NS(frozen=None,dry=False)
            with self.subTest(case=case), patch.dict(os.environ,ARKFAST_OFFLINE=""), patch.dict(
                    sys.modules,arkicons=arkicons), patch.object(arkicons,"learn") as save:
                before = list(original)
                after = list(chosen)
                if case=="changed": before[0] = cell(0)
                if case=="other": before[1] = cell(1)
                if case=="scroll": before[0] = dict(before[0],y=224)
                if case=="selected": before = chosen
                if case=="multiple": after[1]=dict(after[1],sel=True)
                arkinfo._remember_exchange(e,"relic",before,None)
                if case=="left": arkinfo.info(e,None,[],"unknown_fixture")
                e.dry = case=="dry"
                arkinfo._remember_exchange(e,"relic",after,None if case=="unknown" else "古怪的长笛")
                if case=="same":
                    save.assert_called_once_with("古怪的长笛","relic",original[0]["crop"])
                else:
                    save.assert_not_called()

    def test_batch_is_identical_to_each_exemplar_and_includes_lookalikes(self):
        import numpy as np
        from recognition.scripts import arkicons as a
        crops = []
        for i in range(7):
            rng = np.random.default_rng(i)
            crop = np.zeros((86, 86, 3), dtype=np.uint8)
            crop[21:63, 18:66] = rng.integers(70, 255, (42, 48, 3), dtype=np.uint8)
            crops.append(crop)
        samples = crops + [crops[0]]
        lib = {"names": list("甲乙丙丁戊己庚辛"), "kinds": ["part"]*4 + ["relic"]*4,
               "alike": {"甲": ["辛"]}, "mat": np.stack([a._vec(a.thumb(c)) for c in samples])}
        cells = crops + [np.zeros_like(crops[0]), crops[1]]
        with patch.object(a, "_LIB", lib):
            for kinds in (None, ("part",), ("relic",)):
                ref = [a.identify(c, lib, kinds) for c in cells]
                self.assertEqual(a.identify_many(cells, kinds=kinds), ref)
                with patch.object(a, "thumb", wraps=a.thumb) as thumb:
                    self.assertEqual(a.identify_many(cells, kinds=kinds), ref)
                    thumb.assert_not_called()
                    cells[0][0, 2, 1] ^= 1
                    a.identify_many(cells, kinds=kinds)
                    self.assertEqual(thumb.call_count, 1)
        self.assertEqual(a.identify_many([], lib), [])
        self.assertEqual(a.identify_many([crops[0]], lib)[0]["or"], ["辛"])

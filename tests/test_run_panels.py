"""Regression tests for the early rows of the inventory and the two dispatch portraits."""
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
import unittest

from recognition.scripts import arkinfo, arkbattle


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "requires recognition dependencies")
class RunPanels(unittest.TestCase):
    def test_inventory_includes_teal_titles_at_top_but_no_background_labels(self):
        import numpy as np
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        words = []
        for title, x, cy, teal in (
            ("玻璃小鸟", 173, 55, True), ("舞者手链", 560, 55, True),
            ("特种作战防暴盾", 960, 55, True), ("竞技场贵宾券", 173, 181, True),
            ("悬丝傀儡", 560, 181, False), ("羽兽肝酱", 173, 308, True),
            ("冰中火", 40, 55, True), ("未知的诡秘", 960, 181, True),
        ):
            words.append(dict(t=title, x=x, y=cy-10, h=20, w=80))
            frame[cy-10:cy+10, x:x+80] = (185, 213, 46) if teal else (210, 210, 210)
        fold = dict(t="收起", x=148, y=680, w=60, h=30)
        line = arkinfo.rogue_collectibles(SimpleNamespace(frozen=True), frame, words, fold)[0]
        self.assertIn("收藏品列表(5个", line)
        for name in ("玻璃小鸟", "舞者手链", "特种作战防暴盾", "竞技场贵宾券", "羽兽肝酱"):
            self.assertIn(name+"@", line)
        self.assertNotIn("悬丝傀儡@", line)

    def test_squad_names_do_not_include_slot_marks_icons_or_scouts(self):
        from unittest.mock import patch
        def label(t,x,y,h=23):
            return dict(t=t, x=x-12, y=y-h//2, w=24, h=h)
        words = [label("梅",1023,184,14), label("阿",714,321), label("W",1090,458),
                 label("临时招募",717,216,17), label("Yo",948,169), label("米",893,240),
                 label("公",668,555,44), label("八",1067,554), label("十",1045,298,60),
                 label("探查中",684,550), label("IN SCOUTING",684,569,15),
                 label("浊心斯卡蒂",657,595), label("卡达",1098,595)]
        with patch.object(arkinfo,"oper_names",return_value={"W","梅","阿","卡达","浊心斯卡蒂"}):
            for banner in (words, [w for w in words if w["t"] != "探查中"]):
                cards, away = arkinfo._squad_cards(None,banner)
                self.assertEqual({n:t for n,t,d in cards}, {"梅":False,"阿":True,"W":False,"卡达":False})
                self.assertEqual(away, ["浊心斯卡蒂"])

    def test_dispatch_alter_truncated_prefix(self):
        from unittest.mock import patch
        words=[dict(t="林斯卡蒂",x=140,y=438,h=12,w=60),
               dict(t="干员浊心斯卡蒂将会在本区域探索结束后归来",x=100,y=580,h=12,w=310)]
        with patch.object(arkinfo,"oper_names",return_value={"斯卡蒂","浊心斯卡蒂","机械师"}), \
             patch.object(arkinfo,"fix_oper",side_effect=lambda e,s:s):
            self.assertEqual(arkinfo.forward_selected_name(None,words),"浊心斯卡蒂")
            for name in ("斯卡蒂","机械师"):
                words[0]["t"]=name
                self.assertIsNone(arkinfo.forward_selected_name(None,words))

    def test_current_card_vs_promotion_preview(self):
        import cv2
        import numpy as np
        path = Path(arkbattle.__file__).resolve().parents[1] / "data/tpl/forward_e2_chevrons.png"
        emblem = cv2.imdecode(np.fromfile(path, dtype=np.uint8), 0)
        h,w = emblem.shape
        rng = np.random.default_rng(10)
        screen = np.zeros((720, 1280), dtype=np.uint8)
        x,y = 150,359
        art = rng.integers(0, 225, (44,93), dtype=np.uint8)
        for shift in (0,309):
            screen[y-74:y-30, x-33+shift:x+60+shift] = art
        left = screen[y:y+h,x:x+w]
        right = screen[y:y+h,x+309:x+309+w]
        right[:] = emblem
        left[:] = emblem
        read = lambda: arkbattle.forward_elite(cv2.cvtColor(screen,cv2.COLOR_GRAY2BGR))
        self.assertEqual(read(), 2)
        noise = rng.integers(0, 160, (h,w), dtype=np.uint8)
        for ratio in range(1,100):
            left[:] = cv2.addWeighted(emblem,ratio/100,noise,1-ratio/100,0)
            score = cv2.matchTemplate(screen[y-5:y+35,x-9:x+38],emblem,cv2.TM_CCOEFF_NORMED).max()
            if 0.42 <= score < 0.48:
                break
        else:
            self.fail("Could not construct the marginal match")
        self.assertEqual(read(), 1)
        screen[y-74:y-30,x-33:x+60] = 0
        self.assertIsNone(read())
        right[:] = 0
        self.assertIsNone(read())

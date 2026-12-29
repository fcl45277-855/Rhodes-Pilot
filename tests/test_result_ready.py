"""Terminal UI transitions. No socket, emulator, recording or account data."""
from importlib.util import find_spec
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from recognition.scripts import arkd


def word(text, x, y):
    return dict(x=x-24, y=y-14, w=48, h=28, t=text, s=.97, n=arkd.norm(text))


EVENT = [word("险路尽头", 367, 507)]
SHOP = [word("确认购买", 985, 492)]
CONFIRM = [word("回滚文明", 198, 507), word("确定这么做？", 1193, 347)]
LOOT = [word("收下", 156, 542), word("直接离开", 704, 413)]
CONTINUE = ["quiet", "tap 640,600", "ready 8"]
TAKE = ["quiet", "tap 156,542", "ready 5"]


class Destination(TestCase):
    def test_sources_and_fallbacks(self):
        hint = arkd.Runner._destination_check
        cases = [
            (EVENT, CONTINUE, ["险路尽头", "目标生命值", "零件箱"]),
            ([word("成功通过",172,550),word("指挥等级",389,18)], CONTINUE, ["收下", "指挥等级","零件箱"]),
            (CONFIRM, ["quiet", "wait 确定这么做 2", "tap 1193,398", "ready 8"], ["回滚文明", ""]),
            (SHOP, ["quiet", "expect 确认购买", "tap 985,492", "ready 8"], ["购买", "售卖","零件箱"]),
            (LOOT, TAKE, ["直接离开", "收下","零件箱"]),
            (LOOT + [word("术师招募券", 155, 352)], TAKE, ["确认招募", "放弃"]),
        ]
        for words, cmds, expected in cases:
            with self.subTest(cmds=cmds, labels=expected):
                markers = hint(words, cmds)[1]
                self.assertEqual([m[1] for m in markers], expected)
                self.assertIsNone(hint([dict(w, s=.7) for w in words], cmds))
                self.assertIsNone(hint(words, ["dry"] + cmds[1:]))
                self.assertIsNone(hint(words, cmds + ["tap 640,600"]))
                self.assertIsNone(hint(words, cmds[:-2] + ["tap 90,90", cmds[-1]]))
        self.assertIsNone(hint(EVENT + EVENT, CONTINUE))
        self.assertIsNone(hint([LOOT[0], word("直接离开", 440, 413)], TAKE))
        self.assertIsNone(hint([LOOT[0], word("直接离开", 670, 413)], TAKE))


@skipUnless(find_spec("cv2") and find_spec("numpy"), "requires OpenCV")
class Motion(TestCase):
    def test_victory_needs_reward_and_exit_at_supported_positions(self):
        e = NS(pre_tap=object())
        r = arkd.Runner(e)
        src = [word("成功通过",172,550),word("指挥等级",389,18)]
        markers = r._destination_check(src, CONTINUE)[1]
        self.assertIsNone(r._destination_check(src + [word("收下",156,542)], CONTINUE))
        for pos in (440,704,970,1232,610,None):
            def read(img, roi):
                if img is e.pre_tap:
                    return ""
                if pos == roi[0]+55:
                    return "直接离开"
                return dict(markers).get(roi, "")
            e.ocr_line = read
            self.assertEqual(r._destination_visible(object(),markers), pos in (440,704,970,1232))

    def test_animated_illustration_can_end_a_terminal_read_only(self):
        import numpy as np
        for case in ("stable", "price", "fading", "wrong_label", "old_marker", "hud", "feedback", "case_title",
                     "value", "capacity",
                     "loading", "nonterminal", "battle", "no_ocr", "no_change"):
            with self.subTest(case=case):
                now = [0.]
                before = np.full((720,1280,3), 40, dtype=np.uint8)
                e = NS(dry=False, frozen=None, pre_tap=before, tap=Mock(), dp_clock={} if case=="battle" else None)
                r = arkd.Runner(e)
                r._rogue_terminal = case != "nonterminal"
                r._destination = r._destination_check(EVENT, CONTINUE)
                r._fast_ready = True
                r._frame_link = "fixture"
                r.breathe = lambda t: now.__setitem__(0, now[0]+t)

                def frame():
                    img = before.copy()
                    if case != "no_change":
                        img[:,:500] = 130
                        img[88:423, :730] = 55 if e.cap.call_count%2 else 199
                        img[677,690] = 0 if e.cap.call_count%2 else 200
                        if case in ("value", "capacity"):
                            img[690,568 if case=="value" else 765] = 6*e.cap.call_count
                        if case == "price":
                            img[348, 974] = 210 if e.cap.call_count%2 else 233
                        if case == "fading":
                            img[436:] = 60 + 6 * e.cap.call_count
                    e.frame, e.frame_t = img, now[0]
                    return img

                def read(img, roi):
                    if case == "no_ocr":
                        raise RuntimeError
                    if roi[0] == 700:
                        return "提交反馈" if case == "feedback" else ""
                    if roi[0] == 170:
                        return "" if case == "hud" else "目标生命值"
                    if roi[0] == 740:
                        return "" if case == "case_title" else "零件箱"
                    if img is before and case != "old_marker":
                        return ""
                    return "不同" if case == "wrong_label" else "险路尽头"

                e.ocr_line = read
                e.cap = Mock(side_effect=frame)
                e.widget = lambda name, img: case == "loading"
                with patch.object(arkd, "time", NS(perf_counter=lambda: now[0])):
                    ms, why = r.wait_ready(max_s=.86)
                if case == "stable":
                    self.assertEqual(why, "ready")
                    self.assertTrue(320 <= ms < 550)
                    self.assertIs(e._settled_ui[1], e.frame)
                else:
                    self.assertEqual(why, "timeout")
                    self.assertFalse(hasattr(e, "_settled_ui"))
                e.tap.assert_not_called()

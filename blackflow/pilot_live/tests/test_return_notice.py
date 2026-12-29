import unittest
from bfpilot.parse import classify, parse_see
from bfpilot.types import PageKind


class ReturnNotice(unittest.TestCase):
    frame = """# scene=rogue_run texts=26
# info: 步骤/位置=未萌生的摇篮 | 护盾8 指挥经验7/65 行动力3 移动方式=徒步 | 收藏品17 | 零件箱7/10
赤刃明霄陈归队了@653,372
干员赤刃明霄陈打破了认知边界，带回了2希望，@654,426
1报废轮子@654,447"""

    def test_notice(self):
        for frame in (self.frame, self.frame.replace("，带回", "，@597,429  带回")):
            page = classify(parse_see(frame))
            self.assertEqual(page.kind, PageKind.TRIVIAL)
            self.assertEqual(page.payload.script, "tap 646,550; ready 3")

    def test_return_above_dimmed_map(self):
        from unittest.mock import patch
        from bfpilot import parse
        raw = self.frame + "\nX@647,549\n"
        with patch.object(parse,"classify_explain",return_value=(PageKind.MAP,"","")):
            good = classify(parse_see(raw))
            self.assertEqual(good.kind,PageKind.TRIVIAL)
            self.assertEqual([a.script for a in good.actions],["tap 646,550; ready 3"])
            for bad in (self.frame,raw.replace("X@", "X?@"),raw.replace("647,549","741,571"),
                        raw.replace("干员赤刃明霄陈","干员机械师"),raw+"X@642,550",
                        raw+"确认购买@900,500"):
                result = classify(parse_see(bad))
                self.assertEqual(result.kind,PageKind.UNKNOWN)
                self.assertFalse(any(a.kind.value in ("select_node","go","continue") for a in result.actions))

    def test_no_tap_on_ambiguous_text(self):
        for old, new in (("干员赤刃明霄陈", "干员机械师"), ("653,372", "653,140"),
                         ("归队了@", "归队了?@"), ("认知边界", "其他提示"), ("rogue_run", "in_battle")):
            self.assertNotEqual(classify(parse_see(self.frame.replace(old, new))).kind, PageKind.TRIVIAL)

    def test_pond_missing_cross_requires_full_notice_and_covered_map(self):
        raw = self.frame.replace("赤刃明霄陈","冻河") + (
            "\n# info: 画面提示: 冻河归队了 干员冻河打破了认知边界，带回了2希望，1标准"
            "\n# info: 地图节点(没找到当前位置标记, 只有名字和坐标): 未知的凶戾@322,487\n")
        from unittest.mock import patch
        with patch("bfpilot.parse.classify_explain",return_value=(PageKind.MAP,"","")):
            self.assertEqual(classify(parse_see(raw)).kind,PageKind.TRIVIAL)
            for bad in (raw.replace("画面提示: 冻河","画面提示: 梅"),raw+"确认招募@1000,500",
                        raw.replace("没找到当前位置标记","当前位置"),raw+"X?@645,550"):
                self.assertEqual(classify(parse_see(bad)).kind,PageKind.UNKNOWN)

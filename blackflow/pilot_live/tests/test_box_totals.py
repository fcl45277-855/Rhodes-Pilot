"""Small offline OCR fragments from the third-floor overload and counterexamples."""
import unittest

from bfpilot import llm_decision, parse, state, types as T


def box_page(*, header="11/10", hud="11/10", side="11@205,394  /10@242,398",
             bottom="11/10@778,692", value=35, side_value="35@204,593",
             footer_value=None, warning=1, title=True, life_max=8, extra_text=""):
    slots = " | ".join(f"{name}(估价1)@{427 + 432 * (i // 3)},{269 + 161 * (i % 3)}"
                       for i, name in enumerate(("报废轮子", "小八界", "一次性喷气背包",
                                                 "标准引擎", "结构性原理", "紧急逃生座椅")))
    header = f" {header}" if header else ""
    hud = f" | 零件箱{hud}" if hud else ""
    warning = f"# info: ⚠ 零件超载: 还要丢弃 {warning} 件才能移动" if warning else ""
    title = "当前零件数量过多，无法移动，请选择部分零件进行丢弃@574,105" if title else ""
    footer_value = footer_value or f"{value}@545,688"
    raw = f"""# scene=rogue_run texts=20
# info: 步骤/位置=血色空脉(第3层) | 目标生命8/{life_max} 护盾8 | 总估价{value}{hud}
# info: 零件箱{header}: {slots} | 关闭: 收起@641,694 | 多于6件在右边: swipe 1000,400 450,400 再 see
{warning}
{title}
零件箱容量@133,397  {side}
总估价@168,548  A?@121,593  {side_value}
总估价@550,663  零件箱@774,663  1@859,678
{footer_value}  收起@641,694  {bottom}
{extra_text}
"""
    return parse.classify(parse.parse_see(raw))


class BoxTotals(unittest.TestCase):
    def assert_totals(self, page, n, cap, value):
        self.assertEqual(page.kind, T.PageKind.PARTS_BOX)
        self.assertEqual((page.hud.box_count, page.hud.box_cap, page.hud.appraisal), (n, cap, value))
        self.assertEqual((page.payload.count, page.payload.cap, page.payload.must_discard), (n, cap, n - cap))
        self.assertEqual(page.hud.box_overload, n > cap)

    def test_split_footer_with_missing_side_limit_corrects_fallback_warning(self):
        page = box_page(header="", hud="", side="12@203,395", bottom="12@760,692  /10@794,693",
                        value=36, side_value="36@205,593")
        self.assert_totals(page, 12, 10, 36)
        self.assertEqual(len(page.payload.slots), 6)
        st = T.RunState(floor=3)
        state.observe(st, page, 1)
        self.assertEqual((st.box_count, st.box_cap), (12, 10))
        self.assertTrue(st.flags["parts_partial"])

    def test_split_and_overlapping_digits_need_corroboration(self):
        for header, side in (("", "11@205,395  10@243,397"), ("11/10", "11@205,394  /10@242,398")):
            with self.subTest(side=side):
                page = box_page(header=header, side=side, hud="1/10", bottom="11@758,691  1/10@788,692")
                self.assert_totals(page, 11, 10, 35)
        # Other values and capacities must use the actual printed numbers.
        self.assert_totals(box_page(header="13/12", hud="3/12", side="13/12@214,397",
                                    bottom="13@758,691  3/12@788,692"), 13, 12, 35)

    def test_icon_in_footer_uses_independent_printed_value(self):
        self.assert_totals(box_page(header="", side="/10@242,398", value=435), 11, 10, 35)
        self.assert_totals(box_page(value=762, side_value="62@204,593"), 11, 10, 62)
        self.assert_totals(box_page(value=435, side_value="435@204,593"), 11, 10, 435)
        self.assert_totals(box_page(value=435, side_value="35@204,593", footer_value="35@545,688"), 11, 10, 35)

    def test_unknown_price_and_ambiguous_or_low_confidence_readings(self):
        for kwargs in (dict(value=435, side_value="36@204,593"),
                       dict(value=435, footer_value="135@545,688"),
                       dict(value=45, side_value="5@204,593")):  # Six visible items already worth six.
            with self.subTest(kwargs=kwargs):
                self.assertIsNone(box_page(**kwargs).hud.appraisal)
        for side_value in ("", "35?@204,593", "35@204,593  37@215,593", "35@412,593"):
            with self.subTest(side_value=side_value):
                page = box_page(value=435, side_value=side_value)
                self.assertNotEqual(page.hud.appraisal, 35)

    def test_unresolved_differences_still_require_rechecking(self):
        for override in (dict(header="12/10"), dict(hud="1/12"), dict(side="11?@205,395  /10@243,397"),
                         dict(side="/10@243,397"), dict(bottom="11@758,691  2/10@788,692"),
                         dict(warning=2), dict(title=False), dict(extra_text="零件箱容量@163,397")):
            with self.subTest(override=override):
                args = dict(hud="1/10", bottom="11@758,691  1/10@788,692")
                page = box_page(**{**args, **override})
                self.assertNotEqual(page.hud.box_count, 11)
        ordinary = box_page(header="7/10", side="7/10@208,395", hud="7/10", bottom="7/10@778,692",
                            title=False, warning=0)
        self.assertEqual(ordinary.payload.must_discard, 0)
        self.assertFalse(ordinary.hud.box_overload)

    def test_recheck_can_match_0803_but_still_rejects_a_life_change(self):
        first = box_page(hud="1/10", bottom="11@758,691  1/10@788,692")
        action = next(a for a in first.actions if a.kind == T.ActKind.DISCARD_SELECT)
        self.assertTrue(llm_decision.unchanged(first, box_page(value=435), action))
        self.assertFalse(llm_decision.unchanged(first, box_page(value=435, life_max=9), action))
        self.assertFalse(llm_decision.unchanged(first, box_page(value=36, side_value="36@204,593"), action))

    def test_detail_overlay_is_not_an_open_inventory(self):
        raw = """# scene=rogue_run texts=6
# info: 步骤/位置=血色空脉(第3层) | 希望10/45
# info: 零件详情: 报废假肢(加工品 估价1) | 丢弃@600,400
零件箱容量@133,397  12@203,395
总估价@168,548  36@203,594
收起@641,695
"""
        page = parse.classify(parse.parse_see(raw))
        self.assertEqual(page.kind, T.PageKind.PART_DETAIL)
        self.assertIsNone(page.hud.appraisal)
        self.assertIsNone(page.hud.box_count)

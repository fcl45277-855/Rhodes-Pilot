"""Exercise the exchange panel with synthetic `see` dumps and no game process."""
import unittest
from dataclasses import replace
from unittest.mock import patch

from bfpilot import agent_actions, decision_options, llm_decision, parse, safety, state, types as T

A = T.ActKind
FIRST, SECOND = "荣耀绶带", "囊中骨"
EFFECT = "目标生命上限增加一点"


def panel(*, selected=None, marked=(1,), size=3, what="收藏品", effect=EFFECT):
    names = [FIRST, SECOND, "?"] + [f"物品{i}" for i in range(4, size + 1)]
    slots = []
    for i, name in enumerate(names[:size]):
        if selected and i + 1 in marked:
            name = selected + "(已选中)"
        slots.append(f"{name}@{737 + i % 5 * 109},{227 + i // 5 * 107}")
    icons = f"可交换{size}个(名字是按图标认的): " + " | ".join(slots) if slots else f"列表里的{what}图标没数出来"
    if selected:
        detail = f"已选中 {selected}" + (f": {effect}" if effect else "")
        text = f"已选择@153,490  {selected}@312,490\n" + (f"{effect}@306,533" if effect else "")
        button, label = "确认交出: 失去, 并等待@1048,594", "失去，并等待"
    else:
        detail = "还没选: 点一个图标, 左下角会写出它的名字和效果"
        text = f"从右侧选择一个{what}来交换@354,514"
        button, label = "请选择@1048,594(灰的, 选了才变成“失去, 并等待”)", "请选择"
    return f"""# scene=rogue_run texts=10
# info: 步骤/位置=未萌生的摇篮 | 目标生命8/8 护盾8 希望12/47 源石锭6 | 收藏品17
# info: 失与得·交换页({what}): 从右侧的{what}列表里选一个交出去, 换来一个随机{what} | {icons} | {detail} | {button} | 上一步@751,597(回到事件选项)
{what}列表@956,132
失与得@316,150
{text}
以上{what}可供交换@950,541
上一步@751,597  {label}@1048,594
"""


def read(raw):
    return parse.classify(parse.parse_see(raw))


class AgentExchange(unittest.TestCase):
    def setUp(self):
        self.st = T.RunState(run_id="offline", floor=7, relics=[FIRST, SECOND])
        self.ctx = T.Ctx(self.st, T.PilotConfig(), None, None, step=10)
        self.ctx.llm_active = True
        self.ctx.llm_session = {"mode": "agent"}

    def menu(self, raw):
        page = read(raw)
        self.assertEqual(page.kind, T.PageKind.EXCHANGE)
        first = agent_actions.dispatch(page, self.ctx)
        choices = decision_options.options(page, self.ctx, first)
        for d in choices:
            verdict = safety.vet(d, page, self.ctx, actions_taken=0)
            self.assertTrue(verdict.ok, (d.action, verdict))
        return choices

    def apply(self, decision):
        state.apply_memo(self.st, decision.memo, self.ctx.step)
        self.assertNotIn("_memo_errors", self.st.flags)
        self.ctx.step += 1

    def preview(self, slot=1, **kwargs):
        decisions = self.menu(panel(**kwargs))
        self.assertFalse(any(d.action.kind == A.EXCHANGE_GIVE for d in decisions))
        choice = next(d for d in decisions if d.action.kind == A.EXCHANGE_PREVIEW and d.action.meta["slot"] == slot)
        self.apply(choice)
        return choice.action

    def no_give(self, raw):
        page = read(raw)
        if page.kind == T.PageKind.EXCHANGE:
            first = agent_actions.dispatch(page, self.ctx)
            choices = decision_options.options(page, self.ctx, first)
            self.assertFalse(any(d.action and d.action.kind == A.EXCHANGE_GIVE for d in choices))
        else:
            self.assertEqual(page.kind, T.PageKind.UNKNOWN)
            self.assertFalse(any(a.kind == A.EXCHANGE_GIVE for a in page.actions))

    def test_icon_grid_only_previews_even_when_the_name_is_unclear(self):
        menu = self.menu(panel())
        previews = [d.action for d in menu if d.action.kind == A.EXCHANGE_PREVIEW]
        self.assertEqual([a.xy for a in previews], [(737, 227), (846, 227), (955, 227)])
        self.assertEqual([a.meta["identified"] for a in previews], [True, True, False])
        self.assertEqual([d.action.xy for d in menu if d.action.kind == A.CANCEL], [(751, 597)])
        self.assertFalse(any(d.action.kind in (A.SCROLL, A.EXCHANGE_GIVE) for d in menu))
        self.assertTrue(all(d.action.xy != (1048, 594) for d in menu))

    def test_give_requires_a_fresh_preview_and_the_selected_owned_item(self):
        selected = panel(selected=FIRST)
        self.no_give(selected)
        self.preview()
        choices = self.menu(selected)
        give, = [d for d in choices if d.action.kind == A.EXCHANGE_GIVE]
        self.assertEqual((give.action.target, give.action.xy), (FIRST, (1048, 594)))
        self.assertEqual((give.action.safety, give.action.cost), (T.Safety.COSTLY, {"relic": 1}))
        self.assertEqual(give.action.meta["effect"], EFFECT)
        self.assertTrue(any(d.action.kind == A.CANCEL for d in choices))
        self.assertEqual(self.st.relics, [FIRST, SECOND])
        self.apply(give)
        self.no_give(selected)

    def test_cost_target_and_slot_must_match_the_current_card_at_execution(self):
        self.preview()
        raw = panel(selected=FIRST)
        page = read(raw)
        give, = [d for d in self.menu(raw) if d.action.kind == A.EXCHANGE_GIVE]
        for change in (dict(cost={}), dict(cost={"relic": 0}), dict(cost={"part": 1}),
                       dict(cost={"relic": 2}), dict(target=SECOND), dict(xy=(751, 597)),
                       dict(meta={**give.action.meta, "slot": 2})):
            with self.subTest(change=change):
                modified = replace(give, action=replace(give.action, **change))
                self.assertFalse(safety.vet(modified, page, self.ctx, actions_taken=0).ok)
        with patch.object(self.st, "relics", []):
            self.assertFalse(safety.vet(give, page, self.ctx, actions_taken=0).ok)

    def test_recheck_rejects_a_changed_selection_or_effect(self):
        self.preview()
        raw = panel(selected=FIRST)
        page = read(raw)
        give, = [d for d in self.menu(raw) if d.action.kind == A.EXCHANGE_GIVE]
        self.assertTrue(llm_decision.unchanged(page, read(raw), give.action))
        for other in (panel(), panel(selected=SECOND), panel(selected=FIRST, marked=()),
                      panel(selected=FIRST, marked=(2,)), panel(selected=FIRST, effect="希望增加一点")):
            with self.subTest(info=other.splitlines()[2]):
                self.assertFalse(llm_decision.unchanged(page, read(other), give.action))

    def test_button_punctuation_can_shift_the_center_but_must_have_a_matching_ocr_hit(self):
        self.preview()
        raw = panel(selected=FIRST)
        left = raw.replace("@1048,594", "@1030,594")
        right = raw.replace("@1048,594", "@1040,594").replace("失去，并等待@", "失去,并等待@")
        give, = [d for d in self.menu(left) if d.action.kind == A.EXCHANGE_GIVE]
        self.assertTrue(llm_decision.unchanged(read(left), read(right), give.action))
        self.no_give(left.replace("失去，并等待@1030,594", "失去，并等待@1040,594"))
        live = raw.replace("@1048,594", "@1051,595").replace("失去，并等待@", "失去,并等待…@")
        self.assertTrue(any(d.action.kind == A.EXCHANGE_GIVE for d in self.menu(live)))
        self.no_give(live.replace("失去,并等待…@", "失去,并等待…取消@"))

    def test_do_not_give_stale_wrong_or_unowned_selection(self):
        self.preview()
        self.no_give(panel(selected=SECOND))
        self.no_give(panel(selected=FIRST, marked=(2,)))
        self.no_give(panel(selected=FIRST, what="零件"))
        with patch.object(self.st, "relics", [SECOND]):
            self.no_give(panel(selected=FIRST))
        with patch.object(self.st, "floor", 3):
            self.no_give(panel(selected=FIRST))
        for step in (10, 14):
            with self.subTest(step=step), patch.object(self.ctx, "step", step):
                self.no_give(panel(selected=FIRST))

    def test_no_selected_icon_or_missing_detail_or_confirmation(self):
        self.preview()
        raw = panel(selected=FIRST)
        for bad in (panel(selected=FIRST, size=0), panel(selected=FIRST, marked=()),
                    panel(selected=FIRST, marked=(1, 2)), panel(selected=FIRST, effect=""),
                    raw.replace("已选中 " + FIRST + ": " + EFFECT, "还没选"),
                    raw.replace("确认交出: 失去, 并等待@1048,594", "确认键没读到"),
                    raw.replace("失去, 并等待@1048,594", "失去, 并等待@840,594")):
            with self.subTest(info=bad.splitlines()[2]):
                self.no_give(bad)

    def test_summary_cannot_replace_the_visible_detail_or_enabled_button(self):
        self.preview()
        raw = panel(selected=FIRST)
        for missing in ("已选择@153,490", FIRST + "@312,490", EFFECT + "@306,533", "失去，并等待@1048,594"):
            with self.subTest(missing=missing):
                self.no_give(raw.replace(missing, ""))
        self.no_give(raw.replace(FIRST + "@312,490", SECOND + "@312,490"))
        self.no_give(raw.replace(FIRST + "@312,490", FIRST + "?@312,490"))
        self.no_give(raw.replace(EFFECT + "@306,533", "希望增加一点@306,533"))
        self.no_give(raw.replace("失去，并等待@1048,594", "请选择@1048,594"))

    def test_cancel_and_scroll_invalidate_the_previous_slot(self):
        for target in ("上一步", "exchange_down", "exchange_up"):
            with self.subTest(target=target):
                self.preview(size=15)
                raw = panel(size=15, selected=FIRST)
                menu = self.menu(raw)
                self.assertEqual({d.action.target for d in menu if d.action.kind == A.SCROLL},
                                 {"exchange_down", "exchange_up"})
                self.assertEqual(sum(d.action.kind == A.EXCHANGE_PREVIEW for d in menu), 15)
                self.apply(next(d for d in menu if d.action.target == target))
                self.no_give(raw)

    def test_untrusted_layout_has_no_exchange_controls(self):
        raw = panel()
        for bad in (panel(size=0), raw.replace("可交换3个", "可交换4个"),
                    raw.replace("@846,227", "@737,227"), raw.replace("@737,227", "@303,227"),
                    raw.replace("失与得@316,150", "失与得?@316,150"), raw.replace("上一步@751,597", "上一步@252,597"),
                    raw.replace("还没选", "格子不在实机的位置")):
            with self.subTest(info=bad.splitlines()[2]):
                page = read(bad)
                self.assertEqual(page.kind, T.PageKind.UNKNOWN)
                self.assertFalse(any(a.kind in (A.EXCHANGE_PREVIEW, A.EXCHANGE_GIVE) for a in page.actions))

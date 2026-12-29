"""Exercise the original policies, confirmation steps and safety checks offline."""
from copy import deepcopy
import unittest

from tests.test_c_helpers import ctx, event_page
from bfpilot import parse, policy_events, policy_loot, policy_shop, recruit_eligibility, safety, types as T
from bfpilot.decision_options import options


def page(kind, payload):
    p = T.Page(kind, scene="rogue_run", hud=T.Hud(), payload=payload)
    p.actions = parse.build_actions(p)
    return p


def shop(*names):
    return page(T.PageKind.SHOP, T.ShopPage(
        "诡异行商", kind="strange", ingots=120,
        items=[T.ShopItem(n, price=8, xy=(250 + 180 * i, 365)) for i, n in enumerate(names)]))


def recruit(*names, temporary=False):
    return page(T.PageKind.RECRUIT, T.RecruitPage(hope=12, cards=[
        T.RecruitCard(n, temp=temporary, level=70, hope=0, xy=(250 + 180 * i, 365))
        for i, n in enumerate(names)]))


def pick(*names):
    return page(T.PageKind.LOOT_PICK, T.LootPickPage(n=len(names), cards=[
        T.PickCard(n, "收藏品", verb="获得", xy=(250 + 180 * i, 365)) for i, n in enumerate(names)]))


class DecisionOptionsTest(unittest.TestCase):
    def setUp(self):
        self.ctx = ctx(T.RunState(floor=4, ingots=120, hope=12))

    def choices(self, p, policy, expected):
        proposed = policy(p, self.ctx)
        before = deepcopy((p, self.ctx.state, proposed))
        decisions = options(p, self.ctx, proposed)
        self.assertIs(decisions[0], proposed)
        self.assertEqual(before, (p, self.ctx.state, proposed))
        self.assertEqual(len(decisions), expected)
        for d in decisions[1:]:
            self.assertIn(d.action, p.actions)
            self.assertNotEqual(d.action.script, proposed.action.script)
            self.assertEqual(d.action.kind, proposed.action.kind)
            verdict = safety.vet(d, p, self.ctx)
            self.assertTrue(verdict.ok, verdict)
        return decisions

    def test_buy_preserves_price_guards_and_confirmation(self):
        p = shop("黑色郁金香", "老近卫军之锋")
        p.texts = [T.OcrText(item.name, *item.xy) for item in p.payload.items]
        p.actions = parse.build_actions(p)
        _, other = self.choices(p, policy_shop.decide_shop, 2)
        self.assertEqual(other.action.guards, ["老近卫军之锋"])
        self.assertEqual(other.action.xy, (430, 365))
        self.assertEqual(other.action.cost, {"ingots": 8})
        self.ctx.state.pending = other.pending
        confirm = page(T.PageKind.SHOP_CONFIRM, T.ShopConfirm("buy", other.action.target, amount=8, ok_xy=(940, 550)))
        d, = self.choices(confirm, policy_shop.decide_shop_confirm, 1)
        self.assertEqual(d.action.kind, T.ActKind.CONFIRM_TRADE)
        self.assertEqual(d.memo["relics_gain"], "老近卫军之锋")
        confirm.payload.amount = 18
        self.assertNotEqual(policy_shop.decide_shop_confirm(confirm, self.ctx).kind, T.DecisionKind.ACT)

    def test_cannot_drop_a_critical_purchase_or_select_a_forbidden_action(self):
        self.choices(shop("金酒之杯", "黑色郁金香"), policy_shop.decide_shop, 1)
        p = shop("黑色郁金香", "老近卫军之锋")
        p.actions[1].safety = T.Safety.FORBIDDEN
        self.choices(p, policy_shop.decide_shop, 1)
        self.choices(shop("坎诺特特快", "报废轮子"), policy_shop.decide_shop, 1)

    def test_civ_can_compare_training_a_six_star_with_leaving(self):
        st = T.RunState(floor=1, ingots=19, difficulty=12, target_ending="I",
                        squad_name="文明开化分队", hope=2,
                        squad=[T.OperatorEntry("凯尔希·思衡托", promoted=False),
                               T.OperatorEntry("褐果", promoted=False)])
        c = ctx(st)
        p = shop("医者-新典训", "断杖-突破")
        p.hud = T.Hud(floor=1, relic_count=1, ingots=19)
        p.payload.ingots = 19
        p.payload.leave_xy = (1219, 545)
        for item in p.payload.items:
            item.affordable = True
        p.texts = [T.OcrText(item.name, *item.xy) for item in p.payload.items]
        p.actions = parse.build_actions(p)
        def plans():
            return options(p, c, policy_shop.decide_shop(p, c))
        leave, buy = plans()
        self.assertEqual(leave.action.kind, T.ActKind.LEAVE)
        self.assertEqual(buy.action.kind, T.ActKind.BUY)
        self.assertTrue(safety.vet(buy, p, c).ok)
        self.assertEqual(buy.pending.data["gap"], {"fill": "promote", "op": "凯尔希·思衡托", "keep": 10})
        self.assertEqual(buy.action.cost, {"ingots": 8})
        for obj, attr, changed in [(p.hud, "ingots", None), (st, "ingots", 18),
                                   (p.payload.items[0], "affordable", False),
                                   (st, "target_ending", "IV"), (st.squad[0], "promoted", True),
                                   (p.hud, "relic_count", 2), (c.config, "bank_mode", "reserve")]:
            old = getattr(obj, attr)
            setattr(obj, attr, changed)
            self.assertFalse(any("F1-TRAINING-OPTION" in d.cites for d in plans()), attr)
            setattr(obj, attr, old)
        st.ingots = p.hud.ingots = p.payload.ingots = 17
        self.assertEqual(len(plans()), 1)

    def test_pick_relic_memo_is_bound_to_the_actual_card(self):
        tile = T.LootEntry("抉择", "收下", (250, 365), "choice")
        before = page(T.PageKind.LOOT, T.LootPage([tile]))
        self.ctx.state.pending = policy_loot.decide_loot(before, self.ctx).pending
        _, d = self.choices(pick("黑色郁金香", "老近卫军之锋"), policy_loot.decide_loot_pick, 2)
        self.assertEqual(d.memo, {"relics_gain": "黑色郁金香"})
        self.assertTrue(d.clear_pending)
        self.assertEqual(d.action.xy, (250, 365))
        self.choices(pick("薄行囊", "黑色郁金香"), policy_loot.decide_loot_pick, 1)

    def test_tickets_carry_their_own_class_and_come_after_ingots(self):
        entries = [T.LootEntry("医疗招募券", "收下", (250, 365), "ticket"),
                   T.LootEntry("近卫招募券", "收下", (430, 365), "ticket")]
        _, d = self.choices(page(T.PageKind.LOOT, T.LootPage(entries)), policy_loot.decide_loot, 2)
        self.assertEqual(d.pending.kind, "recruit")
        self.assertEqual(d.pending.data["cls"], "近卫")
        self.assertIn(T.PageKind.RECRUIT, d.expect.kinds)
        entries.append(T.LootEntry("源石锭", "收下", (600, 365), "ingots"))
        d, = self.choices(page(T.PageKind.LOOT, T.LootPage(entries)), policy_loot.decide_loot, 1)
        self.assertEqual(d.action.target, "源石锭")

    def test_free_recruits_confirm_the_selected_name(self):
        self.ctx.state.pending = T.Pending("recruit", data={"cls": "术师"})
        p = recruit("远山", "深靛")
        _, d = self.choices(p, recruit_eligibility.decide_recruit, 2)
        self.assertEqual(d.pending.target, "深靛")
        self.ctx.state.pending = d.pending
        p.payload.detail_name = "深靛"
        p.payload.confirm_xy = (1150, 650)
        p.actions = parse.build_actions(p)
        d, = self.choices(p, recruit_eligibility.decide_recruit, 1)
        self.assertEqual(d.action.kind, T.ActKind.RECRUIT_CONFIRM)
        self.assertEqual(d.action.target, "深靛")

    def test_temporary_recruit_never_gives_way_to_a_regular_card(self):
        self.ctx.state.pending = T.Pending("recruit", data={"cls": "术师"})
        p = recruit("卡达", "远山", "深靛", temporary=True)
        p.payload.cards[0].temp = False
        p.actions = parse.build_actions(p)
        ds = self.choices(p, recruit_eligibility.decide_recruit, 2)
        self.assertTrue(all(d.pending.data["temp"] for d in ds))
        p.payload.cards[-1].level = 1
        self.choices(page(p.kind, p.payload), recruit_eligibility.decide_recruit, 1)
        self.choices(recruit("卡达", "远山"), recruit_eligibility.decide_recruit, 1)

    def test_free_event_has_a_working_follow_up(self):
        self.ctx.state.floor = 2
        rows = [("唱一首摇篮曲", "获得10源石锭"), ("帮它梳理绒毛", "获得3希望")]
        p = event_page("桑尼的邀请", rows)
        original, d = self.choices(p, policy_events.decide_event, 2)
        self.assertEqual(d.memo, original.memo)
        self.assertEqual(d.pending.data["option"], d.action.target)
        self.ctx.state.pending = d.pending
        confirm = event_page("桑尼的邀请", rows, selected=1, confirm_xy=(1050, 540))
        d, = self.choices(confirm, policy_events.decide_event, 1)
        self.assertEqual(d.action.kind, T.ActKind.EVENT_CONFIRM)

    def test_event_with_a_cost_or_free_box_upgrade_cannot_be_swapped(self):
        self.ctx.state.floor = 2
        p = event_page("桑尼的邀请", [("唱一首摇篮曲", "获得10源石锭"), ("帮它梳理绒毛", "消耗3生命，获得3希望")])
        self.choices(p, policy_events.decide_event, 1)
        p = event_page("奖励", [("领钱", "获得10源石锭"), ("扩容", "零件箱容量+2")])
        d, = self.choices(p, policy_events.decide_event, 1)
        self.assertEqual(d.action.target, "扩容")

    def test_unrecognized_proposal_or_missing_action_never_gets_replaced(self):
        p = shop("黑色郁金香", "老近卫军之锋")
        d = policy_shop.decide_shop(p, self.ctx)
        d.memo["extra"] = 1
        self.assertEqual(options(p, self.ctx, d), [d])
        p.actions.pop(1)
        self.choices(p, policy_shop.decide_shop, 1)
        stop = T.Decision(kind=T.DecisionKind.STOP, reason="交给玩家")
        self.assertEqual(options(p, self.ctx, stop), [stop])

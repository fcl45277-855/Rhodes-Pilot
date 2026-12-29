"""Synthetic recruitment pages, with the same policies as the bundled pilot."""
import unittest
from unittest.mock import patch

from bfpilot import agent_actions, decision_options, engine, parse, policy_common, policy_opening, policy_ops as ops, safety
from bfpilot import recruit_eligibility as eligibility, recruit_systems as systems, types as T


class MidgameRecruitment(unittest.TestCase):
    cases = (("塔露拉", 6, "赤刃明霄陈"), ("冻河", 6, "维什戴尔"), ("诺威尔", 3, "凯尔希·思衡托"))

    def test_angelina_before_dionysus(self):
        for floor in (1, 4):
            ctx = self.context(floor, hope=6)
            rows = [T.RecruitCard(n, hope=6, xy=(641,180+137*i)) for i,n in
                    enumerate(("酒神","傀影","予愿安洁莉娜"))]
            self.assertEqual(self.pick(ctx, *rows), "予愿安洁莉娜")
            page = T.Page(T.PageKind.RECRUIT, payload=T.RecruitPage(hope=6, cards=rows))
            page.actions = parse.build_actions(page)
            self.assertEqual([d.pending.target for d in agent_actions.recruits(page,ctx)
                              if d.action.kind == T.ActKind.PICK_CARD], ["予愿安洁莉娜", "傀影"])
            self.assertFalse(systems.allows_name(ctx, "酒神"))
            self.assertFalse(systems.allows_name(ctx, "酒神", temporary=True))
            with patch.object(rows[0], "temp", True), patch.object(rows[0], "hope", 0):
                self.assertEqual(systems.angelina_pick(page.payload, ctx)[0][1].name, "予愿安洁莉娜")
            for field in ("lacking_hope", "suspect_ocr", "random_direct", "promoted"):
                with patch.object(rows[2], field, True):
                    self.assertIsNone(systems.angelina_pick(page.payload, ctx))
            with patch.object(rows[2], "name", "安洁莉娜"):
                self.assertIsNone(systems.angelina_pick(page.payload, ctx))
            rows[2].hope = 7
            self.assertIsNone(systems.angelina_pick(page.payload, ctx))

    def test_civ_tiers_apply_bans_and_corrected_half_tier(self):
        tiers = systems.civ_recruit_tiers(self.context(3))
        self.assertEqual(tiers["T0"], ["予愿安洁莉娜", "塔露拉"])
        self.assertEqual(tiers["T0.5"], ["莫菲丝", "维什戴尔", "凯尔希·思衡托"])
        self.assertEqual(tiers["T1"], ["赤刃明霄陈", "凛御银灰"])
        self.assertNotIn("T1.5", tiers)

    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def context(self, floor, system="auto", hope=10):
        state = T.RunState(run_id="test", floor=floor, hope=hope, squad_name="文明开化分队",
                           squad=[T.OperatorEntry("机械师", promoted=True)])
        return T.Ctx(state, T.PilotConfig(recruit_system=system), self.pd, None, step=7)

    def pick(self, ctx, *cards):
        rp = T.RecruitPage(hope=ctx.state.hope, cards=list(cards), keep_xy=(1095, 21), kept=0, keep_cap=3)
        (action, card), _, _ = ops.choose_recruit(rp, ctx)
        return card.name if action == "recruit" else action

    def test_ending_ii_visible_cards_and_mixed_ticket(self):
        for name, other, hope in (("凯尔希·思衡托", "乌啾", 8), ("赤刃明霄陈", "桃金娘", 11),
                                  ("赤刃明霄陈", "塔露拉", 6)):
            ctx = self.context(5, hope=hope)
            ctx.state.target_ending = "II"
            card = T.RecruitCard(name, hope=6, xy=(641,595))
            alt = T.RecruitCard(other, hope=3, xy=(639,180))
            rp = T.RecruitPage(hope=hope, cards=[alt,card], more_drag=True)
            page = T.Page(T.PageKind.RECRUIT, payload=rp)
            page.actions = parse.build_actions(page)
            self.assertEqual(self.pick(ctx, alt, card), name)
            self.assertEqual([d.pending.target for d in agent_actions.recruits(page,ctx) if d.pending], [name])
            for key, value in (("random_direct",True),("suspect_ocr",True),("lacking_hope",True),("hope",hope+1)):
                with patch.object(card, key, value):
                    self.assertIsNone(systems.ending_ii_pick(rp,ctx))
            ctx.state.target_ending = "I"
            self.assertIsNone(systems.ending_ii_pick(rp,ctx))
            ctx.state.target_ending = "II"
            ctx.state.squad.append(T.OperatorEntry(name, promoted=False))
            card.promoted, card.hope = True, 3
            self.assertEqual(self.pick(ctx, alt, card), name)
            ctx.state.squad[-1].promoted = True
            self.assertIsNone(systems.ending_ii_pick(rp,ctx))

    def test_vanguard_before_winter_promotion(self):
        ctx = self.context(3, hope=8)
        ctx.state.squad.append(T.OperatorEntry("冬时"))
        winter = T.RecruitCard("冬时", promoted=True, hope=1, xy=(630,184))
        silver = T.RecruitCard("凛御银灰", hope=6, xy=(647,321))
        rp = T.RecruitPage(hope=8, cards=[winter,silver], kept=3, keep_cap=3, more_drag=True)
        page = T.Page(T.PageKind.RECRUIT, payload=rp)
        def offered():
            page.actions = parse.build_actions(page)
            return [d.pending.target for d in agent_actions.recruits(page,ctx) if d.pending]
        self.assertEqual(self.pick(ctx, winter, silver), "凛御银灰")
        for rp.hope in (8,6):
            self.assertEqual(offered(), ["凛御银灰"])
        rp.hope = 5
        self.assertIn("冬时",offered())
        self.assertNotIn("凛御银灰",offered())
        rp.hope = 8
        for field in ["lacking_hope","suspect_ocr","random_direct"]:
            with patch.object(silver, field, True):
                self.assertIn("冬时",offered())
        ctx.state.squad.append(T.OperatorEntry("凛御银灰"))
        self.assertIn("冬时",offered())

    def test_supporter_ticket_searches_for_tocka_and_excludes_skadi_alter(self):
        ctx = self.context(4,hope=13)
        ctx.llm_active=True
        names=("浊心斯卡蒂","酒神","令","铃兰","灵知","电弧","塑心","遥")
        rp=T.RecruitPage(hope=13,more_drag=True,kept=2,keep_cap=3,keep_xy=(1096,21),
                         cards=[T.RecruitCard(n,hope=6,xy=(600+i%4*160,180+i//4*150))
                                for i,n in enumerate(names)])
        page=T.Page(T.PageKind.RECRUIT,payload=rp)
        def options():
            page.actions=parse.build_actions(page)
            return list(agent_actions.recruits(page,ctx))
        rows=options()
        self.assertEqual([r.action.kind for r in rows],[T.ActKind.SCROLL])
        self.assertEqual(ops.choose_recruit(rp,ctx)[0][0],"scroll")
        ctx.state.pending=rows[0].pending
        again=options()
        self.assertTrue(any(r.action.kind==T.ActKind.KEEP_TICKET for r in again))
        self.assertFalse(any(r.pending.target=="浊心斯卡蒂" for r in again))
        rp.cards[-1].name="冻河"
        self.assertEqual(ops.choose_recruit(rp,ctx)[0][1].name,"冻河")
        self.assertIn("冻河",[r.pending.target for r in options()])
        rp.hope=5
        self.assertNotIn("冻河",[r.pending.target for r in options()])
        self.assertFalse(eligibility.verdict(ctx,"浊心斯卡蒂",temporary_offer=True).blocked)
        rp.hope=13
        rp.cards[0].hope=0
        self.assertNotIn("浊心斯卡蒂",[r.pending.target for r in options()])
        rp.cards[0].temp=True
        self.assertIn("浊心斯卡蒂",[r.pending.target for r in options()])
        self.assertIn(rp.cards[0], systems.ticket_view(rp,ctx).cards)
        rp.cards[-1].name="遥"
        ctx.state.pending=None
        self.assertIn("浊心斯卡蒂",[r.pending.target for r in options()])

    def test_both_skadi_forms_excluded_unless_explicitly_temporary(self):
        ctx = self.context(5, hope=10)
        for name in ("斯卡蒂", "浊心斯卡蒂"):
            with self.subTest(name=name):
                self.assertFalse(systems.allows_name(ctx, name))
                self.assertTrue(eligibility.verdict(ctx, name).blocked)
                self.assertFalse(eligibility.verdict(ctx, name, temporary_offer=True).blocked)
                card = T.RecruitCard(name, hope=0)
                page = T.RecruitPage(hope=10, cards=[card])
                self.assertFalse(systems.ticket_view(page, ctx).cards)
                self.assertEqual(self.pick(ctx, card, T.RecruitCard("冻河", hope=6)), "冻河")
                card.temp = True
                self.assertIn(card, systems.ticket_view(page, ctx).cards)

    def test_no_partner_required_at_each_operators_preferred_floor(self):
        for name, cost, other in self.cases:
            start = 3
            for floor in (1, 2, 3, 4, 5):
                with self.subTest(name=name, floor=floor):
                    ctx = self.context(floor)
                    card = T.RecruitCard(name, hope=cost)
                    self.assertEqual(self.pick(ctx, T.RecruitCard(other, hope=6), card),
                                     other if floor < start else name)
                    self.assertEqual(self.pick(ctx, card, T.RecruitCard("褐果", hope=0)),
                                     "褐果" if floor < 3 else name)
                    self.assertEqual(self.pick(ctx, card), "keep" if name == "塔露拉" and floor < 3 else name)
        for system in systems.SYSTEMS:
            ctx = self.context(3, system)
            self.assertEqual(self.pick(ctx, T.RecruitCard("乌啾", hope=3),
                                      T.RecruitCard("诺威尔", hope=3)), "诺威尔")

    def test_floor_three_talulah_does_not_require_an_elite_carry(self):
        from bfpilot import mission
        ctx = self.context(3)
        card = T.RecruitCard("塔露拉", hope=6)
        for absent in ([], [T.OperatorEntry("维什戴尔", promoted=False)],
                       [T.OperatorEntry("维什戴尔", promoted=True, away=True)],
                       [T.OperatorEntry("维什戴尔", promoted=True, hired=True)],
                       [T.OperatorEntry("褐果", promoted=True)]):
            ctx.state.squad = absent
            self.assertTrue(systems.midgame_priority(ctx, "塔露拉"))
            self.assertEqual(self.pick(ctx, card), "塔露拉")
        ctx.state.squad = [T.OperatorEntry("维什戴尔", promoted=True)]
        self.assertTrue(systems.midgame_priority(ctx, "塔露拉"))
        self.assertIn("三层起顺路", mission.strategic_brief(ctx, T.Page(T.PageKind.MAP))["preferences"][0])
        self.assertEqual(self.pick(ctx, card), "塔露拉")
        ctx.state.hope = 5
        self.assertEqual(self.pick(ctx, card), "keep")

    def test_confirmed_card_can_linger_for_one_read(self):
        ctx = self.context(4)
        pk = T.PageKind.RECRUIT
        page = T.Page(pk, payload=T.RecruitPage(detail_name="梅"))
        ctx.state.decisions.append(T.DecisionRecord(6, "", pk.value, "act", "确认招募 梅", outcome="ok"))
        self.assertEqual(engine.builtin(ctx, page, ctx).kind, T.DecisionKind.WAIT)
        page.payload.detail_name = "白雪"
        self.assertIsNone(engine.builtin(ctx, page, ctx))
        page.payload.detail_name = "梅"
        ctx.state.decisions.append(T.DecisionRecord(7, "", pk.value, "wait", outcome="wait"))
        self.assertIsNone(engine.builtin(ctx, page, ctx))

    def test_talulah_does_not_force_stored_voucher_event(self):
        from bfpilot import mission
        for floor in (3, 4, 5):
            ctx = self.context(floor)
            for owned in (False, True):
                ctx.state.squad = [T.OperatorEntry("维什戴尔", promoted=True)]
                if owned:
                    ctx.state.squad.append(T.OperatorEntry("塔露拉", promoted=False))
                brief = mission.strategic_brief(ctx, T.Page(T.PageKind.EVENT))
                self.assertTrue(any("不用为了塔露拉专门调用留存券" in s and "行动力" in s
                                    for s in brief["preferences"]))

    def test_verified_free_temporary_stays_ahead_of_paid_recruit(self):
        for floor in (1, 3):
            ctx = self.context(floor)
            for name, cost, other in self.cases:
                with self.subTest(name=name, floor=floor):
                    self.assertEqual(self.pick(ctx, T.RecruitCard(name, hope=cost),
                                              T.RecruitCard(other, temp=True, hope=0)), other)
                    self.assertEqual(self.pick(ctx, T.RecruitCard(name, temp=True, hope=0),
                                              T.RecruitCard(other, hope=6)), name)
        self.assertEqual(self.pick(ctx, T.RecruitCard("夕", temp=True, hope=0),
                                  T.RecruitCard("诺威尔", temp=True, hope=0)), "诺威尔")

    def test_agent_sees_real_choices_and_other_five_stars_still_need_a_basis(self):
        for floor in (1, 3):
            ctx = self.context(floor)
            ctx.llm_active = True
            ctx.llm_session = {"mode": "agent"}
            cards = [T.RecruitCard(n, hope=h, xy=(600 + 130*i, 183)) for i, (n, h, _) in enumerate(self.cases)]
            cards.extend([T.RecruitCard("松桐", hope=2, xy=(598, 348)),
                          T.RecruitCard("褐果", hope=0, xy=(807, 348))])
            rp = T.RecruitPage(hope=10, cards=cards, confirm_xy=(1180, 676))
            page = T.Page(T.PageKind.RECRUIT, payload=rp)
            page.actions = parse.build_actions(page)
            self.assertTrue(eligibility.verdict(ctx, "松桐", rarity_hint=5).blocked)
            self.assertEqual({d.pending.target for d in agent_actions.recruits(page, ctx)},
                             {"塔露拉", "冻河", "诺威尔", "褐果"})
            rp.hope = 3
            self.assertEqual({d.pending.target for d in agent_actions.recruits(page, ctx)}, {"诺威尔", "褐果"})

    def test_floor_three_guard_ticket_replays_all_eight_cards(self):
        # Step 787 exposed all eight cards to OCR but filtered the fourth one out of the action list.
        # No coordinates are saved in the request, so only the tap positions are synthetic.
        names = ("玛恩纳", "丰川祥子", "赫德雷", "塔露拉", "锏", "耀骑士临光", "乌尔比安", "止颂")
        cards = [T.RecruitCard(n, hope=6, level=1 if i in (5, 7) else 80,
                               xy=(600 + i % 4 * 170, 183 + i // 4 * 155)) for i, n in enumerate(names)]
        rp = T.RecruitPage(hope=16, hope_max=45, cards=cards, more_drag=True, kept=1, keep_cap=3,
                           keep_xy=(1095, 21), confirm_xy=(1179, 676))
        page = T.Page(T.PageKind.RECRUIT, payload=rp)
        page.actions = parse.build_actions(page)
        ctx = self.context(3, hope=16)
        ctx.state.pending = T.Pending("recruit", data={"source": "loot", "cls": "近卫", "ticket": "近卫招募券"})
        ctx.state.flags["agent_recruit_scrolled"] = True
        ctx.vars = policy_common.derive_vars(ctx.state, page, ctx.pd)
        ctx.llm_active = True
        ctx.llm_session = {"mode": "agent"}
        first = eligibility.decide_recruit(page, ctx)
        self.assertEqual(first.action.target, "塔露拉")
        options = decision_options.options(page, ctx, first)
        choices = {d.action.target: d for d in options if d.action.kind == T.ActKind.PICK_CARD}
        self.assertEqual(set(choices), set(names))
        self.assertEqual(choices["塔露拉"].pending.data["hope"], 6)
        self.assertTrue(all(safety.vet(d, page, ctx, actions_taken=0).ok for d in options))

    def test_bad_read_or_missing_hope_never_falls_through_to_an_invalid_card(self):
        for name, cost, _ in self.cases:
            for attrs in (dict(hope=None), dict(hope=-1), dict(hope=11), dict(hope=cost, lacking_hope=True),
                          dict(hope=cost, suspect_ocr=True), dict(hope=0, random_direct=True)):
                with self.subTest(name=name, attrs=attrs):
                    self.assertEqual(self.pick(self.context(3), T.RecruitCard(name, **attrs)), "keep")
            self.assertEqual(self.pick(self.context(3, hope=None), T.RecruitCard(name, hope=cost)), "keep")
            ctx = self.context(3)
            ctx.state.squad.append(T.OperatorEntry(name, promoted=True))
            self.assertNotEqual(self.pick(ctx, T.RecruitCard(name, hope=cost)), name)
            self.assertNotEqual(self.pick(ctx, T.RecruitCard(name, hope=0, promoted=True)), name)

    def test_recheck_seen_card_and_keep_resource_guards(self):
        ctx = self.context(3)
        ctx.state.flags["recruit_seen"] = {"冻河": {"hope": 6}}
        other = T.RecruitCard("维什戴尔", hope=6)
        self.assertEqual(self.pick(ctx, other), "scroll_back")
        self.assertEqual(self.pick(ctx, other, T.RecruitCard("冻河", hope=6, lacking_hope=True)), "维什戴尔")
        ctx.state.flags["recruit_seen"] = {"冻河": {"hope": 6}}
        ctx.state.flags["recruit_back"] = 6
        self.assertEqual(self.pick(ctx, other), "维什戴尔")
        ctx = self.context(3, hope=3)
        ctx.state.squad = [T.OperatorEntry("维什戴尔", promoted=False)]
        self.assertEqual(self.pick(ctx, T.RecruitCard("诺威尔", hope=3)), "keep")
        ctx = self.context(4)
        ctx.state.flags["pending_next_op_relic"] = "老妈的鼓励"
        self.assertEqual(self.pick(ctx, T.RecruitCard("冻河", hope=6)), "keep")

    def test_opening_is_unchanged_and_medical_training_still_goes_to_norwell(self):
        ctx = self.context(1)
        ctx.state.squad_name = "突击战术分队"
        ctx.state.recruit_combo = "取长补短"
        self.assertFalse(policy_opening.mj2_talulah_ok(ctx))
        ctx.config.recruit_system = "talulah"
        self.assertEqual(policy_opening.opening_trio(ctx)[1][0]["pick"], "塔露拉")
        ctx = self.context(3)
        ctx.state.squad = [T.OperatorEntry("凯尔希·思衡托"), T.OperatorEntry("诺威尔")]
        with patch.object(ops, "boss_power_gap", return_value=True), \
                patch.object(ops, "promotion_carries", return_value=["凯尔希·思衡托"]):
            self.assertEqual(ops.training_priority(ctx, "医者-新典训")[0][1], "诺威尔")
            ctx.state.squad[-1].promoted = True
            self.assertEqual(ops.training_priority(ctx, "医者-新典训")[0][1], "凯尔希·思衡托")

"""Offline checks for buying, gaining and assigning 医者-新典训."""
import unittest
from unittest.mock import patch

from bfpilot import agent_actions, engine, mission, parse, policy_loot, policy_ops as ops
from bfpilot import policy_shop, recruit_systems, types as T
from tests.test_decision_options import page, pick, shop

BOOK = "医者-新典训"
NORWELL = "诺威尔"
OTHER = "凯尔希·思衡托"


class NorwellTrainingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def context(self, system="auto", floor=3):
        squad = [T.OperatorEntry("机械师", promoted=True), T.OperatorEntry(OTHER, promoted=False),
                 T.OperatorEntry(NORWELL, promoted=False)]
        state = T.RunState(mode="fixture", floor=floor, ingots=30, hope=3,
                           squad_name="文明开化分队", squad=squad)
        return T.Ctx(state, T.PilotConfig(recruit_system=system), self.pd, None, step=6)

    def store(self, ctx):
        p = shop("迷藏", BOOK, "悲伤的红")
        p.payload.ingots = ctx.state.ingots
        p.hud.floor = ctx.state.floor
        p.payload.leave_xy = (1216, 550)
        p.actions = parse.build_actions(p)
        return p

    def boost(self, ctx, *names):
        ctx.state.flags["training_receipt"] = dict(item=BOOK, floor=ctx.state.floor, step=ctx.step)
        candidates = [T.Member(n, xy=(440 + 140*i, 180)) for i, n in enumerate(names)]
        return page(T.PageKind.SQUAD_PICK, T.SquadPickPage(
            variant="boost_recruit", candidates=candidates, confirm_xy=(1179, 676)))

    def test_training_checks_actual_recipients_before_spending(self):
        ctx = self.context(floor=1)
        caster = "断杖-新典训"
        ctx.state.squad.append(T.OperatorEntry("卡达", promoted=False))
        p = shop(caster, BOOK, "支柱-新典训")
        p.hud.floor = 1
        hint = mission.strategic_brief(ctx, p)
        self.assertIn("默认不买", "".join(hint["preferences"]))
        targets = hint["team"]["training_targets"]
        self.assertEqual(targets[caster], [])
        self.assertEqual(targets[BOOK][0], NORWELL)
        self.assertEqual(targets["支柱-新典训"], [])
        ctx.state.squad.append(T.OperatorEntry("艾雅法拉", promoted=False))
        self.assertEqual(ops.preferred_training_targets(ctx, caster), ["艾雅法拉"])
        self.assertEqual(ops.training_priority(ctx, caster)[0][1], "艾雅法拉")
        for fields in (dict(promoted=True), dict(promoted=False, away=True),
                       dict(promoted=False, hired=True), dict(promoted=None)):
            ctx.state.squad[-1] = T.OperatorEntry("艾雅法拉", **fields)
            self.assertEqual(ops.preferred_training_targets(ctx, caster), [])

    def test_ranks_above_general_relics_in_shop_and_rewards_for_every_system(self):
        for system in ("auto", *recruit_systems.SYSTEMS):
            with self.subTest(system=system):
                ctx = self.context(system)
                p = self.store(ctx)
                ranked = policy_shop.wants(p.payload, ctx, p)
                self.assertEqual(ranked[0][0].name, BOOK)
                self.assertGreater(ranked[0][1], ranked[1][1])
                self.assertEqual(policy_shop.decide_shop(p, ctx).action.target, BOOK)
                prize = pick("迷藏", BOOK, "悲伤的红")
                self.assertEqual(policy_loot.decide_loot_pick(prize, ctx).action.target, BOOK)
                self.assertEqual(ops.training_priority(ctx, BOOK)[0][1], NORWELL)
                for candidate_page in (p, prize):
                    hint = mission.strategic_brief(ctx, candidate_page)["team"]["medical_training"]
                    self.assertEqual((hint["item"], hint["target"], hint["priority"]), (BOOK, NORWELL, "high"))

    def test_first_floor_and_temporary_ticket_recruit(self):
        ctx = self.context(floor=1)
        ctx.state.squad[-1] = T.OperatorEntry(NORWELL, temp=True, source="recruit", promoted=False)
        self.assertEqual(ops.norwell_training_status(ctx), "ready")
        self.assertEqual(policy_shop.decide_shop(self.store(ctx), ctx).action.target, BOOK)

    def test_a_single_book_cannot_also_promote_the_boss_carry(self):
        ctx = self.context()
        with patch.object(ops, "boss_power_gap", return_value=True), \
                patch.object(ops, "promotion_carries", return_value=[OTHER]):
            self.assertEqual(ops.training_priority(ctx, BOOK)[0][1], NORWELL)
            self.assertIsNone(policy_shop.gap_fill(BOOK, ctx))
            ctx.state.squad[-1].away = True
            self.assertEqual(ops.training_priority(ctx, BOOK)[0][1], OTHER)
            self.assertEqual(policy_shop.gap_fill(BOOK, ctx)[1], OTHER)

    def test_no_bonus_or_spending_on_an_unusable_or_unverified_target(self):
        for entry in (None, dict(promoted=True), dict(away=True), dict(hired=True), dict(temp=True),
                      dict(source="emergency"), dict(source="support_temp"), dict(level=90), dict(promoted=None)):
            with self.subTest(entry=entry):
                ctx = self.context()
                ctx.state.squad = [] if entry is None else [
                    T.OperatorEntry(NORWELL, **{"promoted": False, **entry})]
                self.assertEqual(policy_shop._dianxun_score(BOOK, ctx)[0], 0)
                hint = mission.strategic_brief(ctx, self.store(ctx))["team"]["medical_training"]
                self.assertNotIn("priority", hint)
                if entry == dict(promoted=None):
                    self.assertIn("verify", hint)

    def test_missing_card_requires_recheck_instead_of_assigning_other_medic(self):
        ctx = self.context()
        p = self.boost(ctx, OTHER)
        self.assertIsNone(ops.decide_squad_pick(p, ctx).action)
        hint = mission.strategic_brief(ctx, p)["team"]["medical_training"]
        self.assertFalse(hint["target_visible"])
        self.assertIn("verify", hint)
        ctx.state.flags.clear()
        self.assertIsNone(ops.decide_squad_pick(p, ctx).action)
        hint = mission.strategic_brief(ctx, p)["team"]["medical_training"]
        self.assertEqual(hint["inferred"], BOOK)
        self.assertIn("verify", hint)

    def test_confirm_rechecks_and_updates_only_recipient(self):
        ctx = self.context()
        p = self.boost(ctx, OTHER, NORWELL)
        ctx.state.pending = ops.decide_squad_pick(p, ctx).pending
        self.assertEqual(ctx.state.pending.target, NORWELL)
        p.payload.viewing = NORWELL
        d = ops.decide_squad_pick(p, ctx)
        promoted = {e["name"]: e["promoted"] for e in d.memo["squad"]}
        self.assertTrue(promoted[NORWELL])
        self.assertFalse(promoted[OTHER])
        ctx.state.flags["no_effect_" + BOOK] = True
        self.assertEqual(policy_shop._dianxun_score(BOOK, ctx)[0], 0)
        self.assertIsNone(ops.decide_squad_pick(p, ctx).action)

    def test_agent_can_explicitly_select_another_eligible_medic(self):
        ctx = self.context()
        p = self.boost(ctx, OTHER, NORWELL)
        choices = {d.pending.target: d.pending for d in agent_actions.squad(p, ctx) if d.pending}
        self.assertIn(NORWELL, choices)
        ctx.state.pending = choices[OTHER]
        p.payload.viewing = OTHER
        d = ops.decide_squad_pick(p, ctx)
        promoted = {e["name"]: e["promoted"] for e in d.memo["squad"]}
        self.assertFalse(promoted[NORWELL])
        self.assertTrue(promoted[OTHER])

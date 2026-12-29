"""Offline promotion, skill confirmation and the next model observation."""
import unittest
from unittest.mock import patch

from bfpilot import agent_actions, engine, llm_decision, parse, state, types as T

A = T.ActKind
NAME, OLD, NEW = "塔露拉", "阂断骤雪", "日冕重烈"


def panel(viewing=None, current=None, *, confirm=True):
    recipient = "干员=" + viewing if viewing else "?"
    lines = ["# scene=rogue_squad_pick texts=4",
             f"# info: 收藏品增益招募(招募后激活收藏品增益): {recipient} | 右侧干员: {NAME}@650,183"]
    if viewing:
        mark = "(✓当前选用)" if current == NEW else ""
        old = "(✓当前选用)" if current == OLD else ""
        lines.append(f"# info: 技能(从上到下): {OLD}{old}[自动回复/自动触发]@49,462"
                     f" | {NEW}{mark}[自动回复/手动触发]@49,587")
        lines.append(f"# info: 技能图标(选技能点这里; 点名字不一定生效): {OLD}@49,405 | {NEW}@49,530")
    if confirm:
        lines.append("# info: 完成: 招募并增益@1179,676 | 放弃@970,677")
    lines.extend([f"进阶@649,136  {NAME}@650,183", "放弃@970,677  招募并增益@1179,676"])
    return parse.classify(parse.parse_see("\n".join(lines)))


class BoostState(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def setUp(self):
        self.st = T.RunState(run_id="fixture", mode="fixture", floor=3, squad_name="文明开化分队",
                             target_ending="I", hope=12,
                             squad=[T.OperatorEntry(NAME, promoted=False, source="recruit", joined_step=20,
                                                    level=80, skill=OLD),
                                    T.OperatorEntry("机械师", promoted=True, skill="工程学十字星")])
        self.st.flags["training_receipt"] = dict(item="折戟-新典训", floor=3, step=28)
        self.ctx = T.Ctx(self.st, T.PilotConfig(), self.pd, None, step=29)
        self.ctx.llm_active = True
        self.ctx.llm_session = {"mode": "agent"}
        self.act(panel(), A.PICK_CARD)

    def choices(self, page):
        agent_actions.dispatch(page, self.ctx)
        return {d.action.kind: d for d in self.ctx.agent_menu}

    def act(self, page, kind, outcome="acted"):
        decision = self.choices(page)[kind]
        step = self.ctx.step
        state.apply(self.st, decision, T.StepOutcome(step, outcome, page.kind.value), step, page=page)
        self.ctx.step += 1

    def packet(self):
        # Serialize in memory like a resumed run. No on-disk session or guide index.
        self.ctx.state = T.from_jsonable(T.RunState, T.to_jsonable(self.st))
        with patch.object(llm_decision, "references", return_value=("offline", [])):
            return llm_decision.packet(self.ctx, T.Page(T.PageKind.MAP, payload=T.MapView()), "map", [])

    def test_verified_skill_and_promotion_reach_next_model_packet(self):
        self.act(panel(NAME, OLD), A.SKILL)
        self.assertEqual(self.st.pending.data["agent_skill"], NEW)
        self.assertEqual((self.st.squad[0].skill, self.st.squad[0].promoted), (OLD, False))
        self.act(panel(NAME, NEW), A.SQUAD_CONFIRM)
        self.assertIsNone(self.st.pending)
        self.assertIsNone(self.st.flags.get("training_receipt"))
        self.assertEqual(self.st.hope, 12)
        rows = self.packet()["state"]["squad"]
        self.assertEqual([o["name"] for o in rows], [NAME, "机械师"])
        self.assertEqual((rows[0]["promoted"], rows[0]["skill"], rows[0]["joined_step"]), (True, NEW, 20))
        self.assertEqual((rows[0]["source"], rows[0]["level"]), ("recruit", 80))
        self.assertEqual(rows[1]["skill"], "工程学十字星")

    def test_no_switch_keeps_previous_skill_if_current_marker_is_unreadable(self):
        self.act(panel(NAME), A.SQUAD_CONFIRM)
        row = self.packet()["state"]["squad"][0]
        self.assertEqual((row["promoted"], row["skill"]), (True, OLD))

    def test_unverified_selection_or_recipient_does_not_offer_confirmation(self):
        self.act(panel(NAME, OLD), A.SKILL)
        for page in (panel(), panel(NAME), panel(NAME, OLD), panel("机械师", NEW), panel(NAME, NEW, confirm=False)):
            with self.subTest(panel=page.payload):
                self.assertNotIn(A.SQUAD_CONFIRM, self.choices(page))
        self.assertEqual((self.st.squad[0].promoted, self.st.squad[0].skill), (False, OLD))

    def test_unmarked_boost_preview_can_reselect_without_guessing_skill(self):
        self.assertEqual(self.choices(panel(NAME, OLD))[A.SKILL].action.meta["index"], 3)
        self.act(panel(NAME, OLD), A.SKILL)
        self.assertNotIn(A.PICK_CARD, self.choices(panel(NAME, OLD)))
        self.assertNotIn(A.PICK_CARD, self.choices(panel(NAME, confirm=False)))
        self.act(panel(NAME), A.PICK_CARD)
        self.assertNotIn("agent_skill", self.st.pending.data)
        self.assertFalse(self.st.squad[0].promoted)
        self.assertNotIn(A.SQUAD_CONFIRM, self.choices(panel()))
        self.act(panel(), A.PICK_CARD)
        self.act(panel(NAME), A.SQUAD_CONFIRM)
        self.assertEqual((self.st.squad[0].promoted, self.st.squad[0].skill), (True, OLD))

    def test_failed_confirmation_does_not_spend_training_or_commit_skill(self):
        self.act(panel(NAME, OLD), A.SKILL)
        self.act(panel(NAME, NEW), A.SQUAD_CONFIRM, outcome="verify_fail")
        self.assertEqual((self.st.squad[0].promoted, self.st.squad[0].skill), (False, OLD))
        self.assertEqual(self.st.flags["training_receipt"]["item"], "折戟-新典训")
        self.assertIsNotNone(self.st.pending)

    def test_boost_for_a_new_recruit_is_not_recorded_as_a_promotion(self):
        self.st.squad = self.st.squad[1:]
        self.act(panel(NAME), A.SQUAD_CONFIRM)
        recruited, = [o for o in self.st.squad if o.name == NAME]
        self.assertIsNot(recruited.promoted, True)

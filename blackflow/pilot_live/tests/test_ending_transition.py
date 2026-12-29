"""Read-only rolling credits between the story and its on-screen continue button."""
import unittest

from bfpilot import parse, postrun as post
from bfpilot.types import ActKind, DecisionKind


STORY = "# scene=unknown widgets: skip@1184,53 texts=1\n# info: 剧情动画(结局/过场): 跳过@1202,52"
CONFIRM = "# scene=unknown texts=2\n# info: 跳过剧情确认框: 确认✓@799,360 | 取消✗@483,360"
BLANK = "# scene=unknown texts=1\nQ@299,247"
TITLE = "# scene=unknown texts=3\nDr.Example@642,439\nThe Black River@635,483\nof the Seekers@633,519"
ROLL = "# scene=unknown texts=3\nFirst line@595,350\nSecond line@640,381\nLast line@659,418"
FINISH = "# scene=unknown texts=1\n# info: 片尾结束页: 继续✓@638,624 | 回到顶部@121,53"


class EndingTransition(unittest.TestCase):
    def setUp(self):
        self.ctx = post.PostCtx(post.PostrunOptions())
        self.sess = post.Session()

    def observe(self, raw, expected=DecisionKind.WAIT):
        page = parse.classify(parse.parse_see(raw))
        kind = post.post_kind(page)
        decision, status = post.decide_post(page, kind, self.sess, self.ctx)
        self.assertIsNone(status)
        self.assertEqual(decision.kind, expected)
        self.assertTrue(post.vet_post(decision, page, kind, self.sess, self.ctx).ok)
        if expected == DecisionKind.ACT:
            post._after_exec(self.sess, decision)
        elif expected == DecisionKind.WAIT:
            self.assertEqual(decision.action.script, "ready 3")
        return decision

    def test_ending_uses_only_the_observed_continue_button(self):
        for frame in (STORY, CONFIRM, STORY):
            self.observe(frame, DecisionKind.ACT)
        self.observe(BLANK)
        self.observe(TITLE)
        self.observe(TITLE.replace("Black", "Block") + "\nA long verse@566,550")
        for frame in (ROLL, BLANK) * 6:
            self.observe(frame)
        self.assertEqual(self.sess.credit_waits, 14)
        action = self.observe(FINISH, DecisionKind.ACT).action
        self.assertEqual(action.kind, ActKind.CONTINUE)
        self.assertEqual(tuple(action.xy), (638, 624))
        self.assertFalse(self.sess.credits_expected)
        self.assertEqual(self.sess.credit_waits, 0)
        self.observe(TITLE)
        self.observe(TITLE, DecisionKind.STOP)

    def test_title_alone_is_not_enough(self):
        self.observe(TITLE)
        self.observe(TITLE, DecisionKind.STOP)

    def test_skip_does_not_whitelist_unknown_pages(self):
        for frame in (ROLL, TITLE.replace("642,439", "166,439"), TITLE.replace("Black", "Blue"),
                      TITLE.replace("unknown", "unknown widgets: back@89,38"), TITLE + "\n# info: 其他提示"):
            with self.subTest(frame=frame):
                self.sess = post.Session()
                self.observe(STORY, DecisionKind.ACT)
                self.observe(frame)
                self.observe(frame, DecisionKind.STOP)

    def test_read_only_wait_shares_a_budget_across_text_and_gaps(self):
        self.ctx.opts.max_credit_waits = 3
        self.observe(STORY, DecisionKind.ACT)
        self.observe(CONFIRM, DecisionKind.ACT)
        self.observe(TITLE)
        self.observe(BLANK)
        self.observe(ROLL)
        self.observe(BLANK, DecisionKind.STOP)

    def test_unrelated_screen_ends_the_extended_wait(self):
        self.observe(STORY, DecisionKind.ACT)
        self.observe(TITLE)
        unrelated = ROLL.replace("First line", "其他页面")
        self.observe(unrelated)
        self.observe(unrelated, DecisionKind.STOP)

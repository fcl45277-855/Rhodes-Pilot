"""Scoped, read-only guide evidence using the real Markdown anchors."""
from unittest import TestCase
from unittest.mock import patch

from bfpilot import llm_decision as llm, types as T


class EarlGuide(TestCase):
    def excerpt(self, floor, task="整层路线 行动力 出口", *, squad="文明开化分队",
                ending="I", difficulty=16, parts=(), relics=(), tags=(), hunt=False, cached=True):
        state = T.RunState(floor=floor, squad_name=squad, target_ending=ending, difficulty=difficulty,
                           parts=[T.PartEntry(name) for name in parts], relics=list(relics))
        ctx = T.Ctx(state, T.PilotConfig(), None, None)
        board = dict(nodes=[], residents=[], utopia={}, hunt_review={"allowed": True} if hunt else None)
        # Simulate a high-ranked match in both generic and part-specific searches.
        generic = dict(path="knowledge/"+llm._EARL_NOTE, title="文明开化", section="个人抓位",
                       kind="笔记", excerpt="白模坎诺特和个人抓位")
        with patch("guide.search.prepare", return_value={"version": "offline"}), \
                patch.object(llm, "_lookup", return_value=[generic]):
            _, refs = llm.references(ctx, task, board if cached else None, tags)
        self.assertEqual(list(range(1, len(refs)+1)), [r["id"] for r in refs])
        own = [r for r in refs if "BV1iVxw6aEgX" in r["path"]]
        self.assertLessEqual(len(own), 1)
        if not own:
            return ""
        self.assertEqual("https://www.bilibili.com/video/BV1iVxw6aEgX/", own[0]["video"])
        self.assertEqual(own[0]["first"], own[0]["last"])
        self.assertNotIn("个人抓位", own[0]["excerpt"])
        return own[0]["excerpt"]

    def test_movement_reserve_and_return_to_shop(self):
        first = self.excerpt(1)
        self.assertIn("二层找黄店", first)
        self.assertIn("不能跨层", first)
        second = self.excerpt(2, ending="II")
        self.assertIn("秘境行商", second)
        self.assertIn("触须或融雪", second)
        self.assertNotIn("跳过两张沙盘", second)

    def test_shopping_checks_stock_and_difficulty(self):
        menu = "商店 买卖 培育 刷新 离店"
        advice = self.excerpt(4, menu, parts=("白模坎诺特", "无缘果"))
        for term in ("50 锭", "用完刷新", "无缘果", "2 件"):
            self.assertIn(term, advice)
        self.assertIn("白模坎诺特", self.excerpt(2, "商店购买", tags=["白模坎诺特"], cached=False))
        self.assertIn("增加 4 锭", self.excerpt(4, menu, cached=False))
        self.assertFalse(self.excerpt(4, menu, difficulty=13))

    def test_forward_and_hunt_readiness(self):
        forward = self.excerpt(2, "先行一步", hunt=True)
        self.assertIn("机械师已精二", forward)
        self.assertIn("放弃先行", forward)
        review = self.excerpt(3, hunt=True)
        self.assertIn("只有满级", review)
        self.assertIn("净多 1 点", review)
        self.assertFalse(self.excerpt(5, "追猎", ending="II"))

    def test_no_ending_iv_route_without_active_branch(self):
        relic = ("谒日之祈",)
        for floor, expected in ((3, "余径作战"), (4, "湖中仙女"), (5, "大红按钮")):
            self.assertIn(expected, self.excerpt(floor, ending="IV", relics=relic))
            self.assertFalse(self.excerpt(floor, ending="IV"))
            for ending in ("I", "II", "III"):
                self.assertFalse(self.excerpt(floor, ending=ending, relics=relic))
        self.assertFalse(self.excerpt(5, ending="IV", relics=(*relic, "祭日之契")))

    def test_no_recruitment_or_cross_squad_leak_even_with_a_cached_map(self):
        for task in ("招募 进阶 存券", "应急雇佣", "开局选择", "战斗奖励", "不期而遇"):
            self.assertFalse(self.excerpt(2, task, hunt=True, parts=("白模坎诺特",)))
        for squad in ("地质调查分队", "多边贸易分队", ""):
            for task in ("整层路线 行动力 出口", "先行一步", "商店购买"):
                self.assertFalse(self.excerpt(2, task, squad=squad, difficulty=13, ending="II",
                                              hunt=True, parts=("白模坎诺特",)))

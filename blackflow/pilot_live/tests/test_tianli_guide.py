"""Verify scoped advice using the Markdown passages shipped to the player."""
from unittest import TestCase
from unittest.mock import patch

from bfpilot import llm_decision as ll, types as T


class TianliGuide(TestCase):
    def note(self, floor, task="整层路线 行动力 出口", *, squad="地质调查分队",
             ending="II", ops=(), parts=(), tags=(), hunt=False, nodes=()):
        st = T.RunState(floor=floor, squad_name=squad, target_ending=ending,
                        difficulty=13, squad=list(ops), parts=[T.PartEntry(p) for p in parts])
        board = dict(nodes=[dict(kind=k) for k in nodes], residents=[], utopia={},
                     hunt_review={"allowed": True} if hunt else None)
        ctx = T.Ctx(st, T.PilotConfig(), None, None)
        hit = dict(path="knowledge/"+ll._TIANLI_NOTE, section="个人抓位", title="天离",
                   kind="笔记", excerpt="涂装阿戈尔和未筛选的个人抓位")
        with patch("guide.search.prepare", return_value={"version": "unit"}), \
                patch.object(ll, "_lookup", return_value=[hit]):
            _, rows = ll.references(ctx, task, board, tags)
        self.assertEqual(list(range(1, len(rows)+1)), [r["id"] for r in rows])
        own = [r for r in rows if "BV1fhSczyECc" in r["path"]]
        self.assertLessEqual(len(own), 1)
        if not own:
            return ""
        self.assertNotIn("未筛选", own[0]["excerpt"])
        self.assertEqual("https://www.bilibili.com/video/BV1fhSczyECc/", own[0]["video"])
        return own[0]["excerpt"]

    def test_team_and_ending(self):
        self.assertIn("保底和期望", self.note(1))
        self.assertIn("二层移动", self.note(2, hunt=True))
        self.assertIn("二层追猎", self.note(2, squad="文明开化分队", hunt=True))
        self.assertIn("三层主图", self.note(3))
        self.assertIn("四层兑现", self.note(4))
        self.assertIn("命运所指", self.note(5))
        self.assertNotIn("命运所指", self.note(5, ending="IV"))

    def test_only_when_owner_and_target_match(self):
        args = dict(parts=["涂装阿戈尔"], nodes=[T.NodeKind.LOSS_GAIN])
        self.assertIn("阿戈尔换藏", self.note(3, **args))
        self.assertNotIn("阿戈尔换藏", self.note(3, nodes=["失与得"]))
        self.assertNotIn("阿戈尔换藏", self.note(3, parts=["涂装阿戈尔"]))
        self.assertIn("命运所指", self.note(5, **args))
        for task in ("招募 进阶 存券", "开局招募券", "先行一步", "应急雇佣"):
            self.assertFalse(self.note(3, task, **args))

    def test_inventory_and_promotion(self):
        op = T.OperatorEntry("机械师", promoted=False)
        self.assertIn("重装券", self.note(1, "商店购买", ops=[op]))
        for promoted in (True, None):
            op.promoted = promoted
            self.assertNotIn("重装券", self.note(1, "商店购买", ops=[op]))
        self.assertIn("护盾", self.note(2, "藏品 零件选择", tags=["白模鱼 4锭"]))
        self.assertIn("金酒之杯", self.note(3, "藏品选择"))
        self.assertIn("不能带到下一区域", self.note(2, "零件箱"))

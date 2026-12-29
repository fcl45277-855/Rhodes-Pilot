"""Offline checks for the full-floor context sent to the route chooser."""
from copy import deepcopy
import json
from unittest import TestCase
from unittest.mock import patch

from bfpilot import route_ballot, route_review
from guide.agent_view import prepare


def move(dst, mode="walk", ap=1, purpose="visit", **extra):
    return dict(dst=list(dst), path=[list(dst)], mode=mode, ap=ap, purpose=purpose,
                value=12, label="测试目标", **extra)


def route(index, *steps, end="exit"):
    return dict(id=f"R{index}", end=end, legs=list(steps), estimated_score=55,
                exit=steps[-1]["dst"] if end == "exit" else None, ap_left=4-sum(s["ap"] for s in steps))


def fixture():
    portal = move((5, 0))
    source = move((1, 2), "结构性原理", -1)
    wish = move((4, 0), "老妈妈的融雪", passives=["涂装佩洛"])
    boss = move((3, 3), "紧急逃生座椅", purpose="exit")
    node = lambda x, y, k, **extra: dict(cell=[x, y], kind=k, label=k, **extra)
    board = dict(player=[6, 0], ap=4, nodes=[
        node(6, 0, "★我"), node(4, 0, "得偿所愿"), node(5, 0, "误入奇境"),
        node(1, 2, "未知的凶戾", utopia="理想源"), node(3, 3, "险路恶敌"),
        node(2, 2, "作战"), node(2, 3, "狭路相逢", forbidden=True),
        node(1, 1, "○"), node(3, 1, "秘境行商", shop={"visits": 1})],
        coverage={"missing_details": [[2, 2]]},
        movement={"first_legs": [source, wish, move((2, 2))]},
        exit_movement={"first_legs": [boss], "forbidden": [[2, 3]]})
    parts = [dict(name="结构性原理", uses_left=3), dict(name="涂装佩洛", effect="额外获得收藏品"),
             dict(name="老妈妈的融雪", uses_left=1, carry=False, references=[4])]
    choices = [route(1, source, wish, portal, end="hunt"), route(2, source, boss),
               route(3, wish, boss), route(4, boss)]
    return board, choices, dict(parts=parts)


class FloorCoverage(TestCase):
    def test_each_target_and_conditional_first_leg_are_distinct(self):
        board, choices, state = fixture()
        orig = deepcopy((board, choices, state))
        report = route_review.compare(board, choices, state)
        self.assertEqual(report, json.loads(json.dumps(report, allow_nan=False)))
        self.assertEqual(orig, (board, choices, state))
        cells = report["floor_index"]["cells"]
        self.assertEqual(len(cells), len(board["nodes"]))
        self.assertEqual(cells["5,0"]["ends"], ["hunt"])
        self.assertNotIn("first", cells["5,0"])
        self.assertIn("未列为首步", str(cells["5,0"]["gaps"]))
        self.assertEqual(cells["1,2"]["first"], [["结构性原理", -1, "visit", ["exit", "hunt"]]])
        self.assertEqual(cells["3,3"]["first"], [["紧急逃生座椅", 1, "exit", ["exit"]]])
        self.assertEqual(cells["2,2"]["first"], [["walk", 1, "visit", []]])
        self.assertIn("关卡名", str(cells["2,2"]["gaps"]))
        self.assertIn("普通出口搜索禁入", cells["2,3"]["gaps"])
        self.assertTrue(cells["3,1"]["visited"])
        self.assertEqual(report["parts"]["涂装佩洛"]["triggers_at"], ["4,0"])
        self.assertEqual(report["parts"]["老妈妈的融雪"]["references"], [4])
        self.assertFalse(report["parts"]["老妈妈的融雪"]["carry"])

    def test_excluded_items_do_not_become_offers_and_crossing_is_not_a_visit(self):
        board, _, state = fixture()
        board["excluded_movers"] = ["结构性原理"]
        state["parts"].append(dict(name="结构性原理", uses_left=None))
        walk = move((5, 0), ap=2)
        walk["path"].insert(0, [1, 1])
        choices = [route(1, walk, end="hunt")]
        report = route_review.compare(board, choices, state)
        cells = report["floor_index"]["cells"]
        self.assertEqual(cells["1,2"]["ends"], [])
        self.assertIn("同名零件", str(cells["1,2"]["gaps"]))
        self.assertTrue(cells["1,1"]["transit_only"])
        self.assertFalse(cells["1,1"]["ends"])
        self.assertIsNone(report["parts"]["结构性原理"]["charges"])

    def test_agent_sees_future_portal_only_on_hunt_branch_even_when_compacted(self):
        board, choices, state = fixture()
        for row in choices:
            for leg in row["legs"]:
                leg["growth"] = dict(cash_before=4, policy_toll=0, spent=1, appraisal_gain=3, cash_after=3)
        data = dict(choices=choices, map=board, state=state, evidence=[],
                    comparison=route_review.compare(board, choices, state))
        turns = []

        def decide(packet):
            packet = prepare(packet)
            turns.append(packet)
            return {"choice": packet["choices"][0]["id"]}

        with patch.object(route_ballot, "BATCH", 3), patch.object(route_ballot, "VERBOSE", 1):
            result = route_ballot.navigate(data, decide)
        self.assertEqual(result, {"choice": "R1"})
        first = turns[0]["choices"][0]
        self.assertIn("5,0", first["coverage"]["later"]["hunt"])
        self.assertNotIn("5,0", first["coverage"]["later"]["exit"])
        self.assertEqual(first["coverage"]["uses"]["老妈妈的融雪"], [0, 1])
        self.assertEqual(first["coverage"]["uses"]["结构性原理"], [1, 1])
        self.assertEqual(first["coverage"]["passives"], ["涂装佩洛"])
        self.assertEqual(first["ranges"]["appraisal_gain"], [6, 9])
        self.assertIn("segments", turns[-1]["comparison"])
        self.assertNotIn("score", turns[-1]["choices"][0])
        for packet in turns:
            index = packet["comparison"]["floor_index"]
            self.assertEqual(index, data["comparison"]["floor_index"])
            self.assertNotIn("value", json.dumps(index))

    def test_small_last_group_keeps_global_coverage_and_only_exposes_local_ids(self):
        board, choices, state = fixture()
        rows = choices + [route(5, move((3, 3), purpose="exit"))]
        data = dict(choices=rows, map=board, state=state, evidence=[],
                    comparison=route_review.compare(board, rows, state))
        groups = []
        def first(packet):
            groups.append(packet)
            return {"choice": packet["choices"][0]["id"]}
        with patch.object(route_ballot, "BATCH", 3), patch.object(route_ballot, "VERBOSE", 2):
            route_ballot.choose(data, first)
        small = groups[1]
        self.assertEqual([row["id"] for row in small["choices"]], ["R4", "R5"])
        self.assertEqual(small["comparison"]["floor_index"]["cells"]["5,0"]["ends"], ["hunt"])
        self.assertEqual(small["comparison"]["parts"]["涂装佩洛"]["triggers_at"], ["4,0"])

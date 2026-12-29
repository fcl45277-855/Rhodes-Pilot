"""Exercise candidate comparisons entirely from detached planning snapshots."""
from copy import deepcopy
import json
import unittest

from bfpilot.route_review import compare


def board(*names):
    names = ("★我", *names, "险路尽头")
    return dict(player=[0, 0], ap=8, nodes=[
        dict(cell=[i, 0], kind=name, label=name, visited=not i)
        for i, name in enumerate(names)])


def leg(x, path=None, purpose="visit", mode="walk", **extra):
    points = path or [x]
    return dict(mode=mode, dst=[x, 0], path=[[i, 0] for i in points],
                ap=len(points) if mode == "walk" else 0, purpose=purpose, **extra)


def plan(name, *legs):
    return dict(id=name, legs=list(legs), end="exit", exit=legs[-1]["dst"],
                ap_left=8-sum(l["ap"] for l in legs))


class ReviewTest(unittest.TestCase):
    def test_no_choices(self):
        result = compare({}, [], {})
        self.assertEqual(result["routes"], [])
        self.assertIsNone(result["baseline"])

    def test_skipped_battle_and_unknown_reward(self):
        area = board("作战", "未知的诡秘", "不期而遇")
        tail = (leg(2), leg(3), leg(4, purpose="exit"))
        plans = [plan("R1", *tail), plan("R2", leg(1), *tail)]
        inv = dict(run=dict(life=2, shield=1), squad=[
            dict(name="机械师", rarity=6, away=True, available=False),
            dict(name="褐果", rarity=4, available=True)])
        original = deepcopy((area, plans, inv))
        result = compare(area, plans, inv)
        self.assertEqual(original, (area, plans, inv))
        self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
        first, second = result["routes"]
        self.assertEqual(first["missed"], [{"cell": [1, 0], "label": "作战"}])
        self.assertEqual((first["hidden"], first["events"], first["battles"]), (1, 2, 0))
        self.assertEqual(second["vs_baseline"]["battles"], 1)
        self.assertEqual(second["vs_baseline"]["ap_left"], -1)
        self.assertIn("六星", str(second["steps"][0]))
        self.assertIn("生命", str(second["risks"]))
        self.assertEqual(second["dominated_by"], [])

    def test_dispatch_does_not_assume_the_only_six_is_available_afterwards(self):
        area = board("先行一步", "作战")
        inv = dict(run=dict(life=5), squad=[dict(name="机械师", rarity=6, available=True)])
        route, = compare(area, [plan("R", leg(1), leg(2), leg(3, purpose="exit"))], inv)["routes"]
        self.assertIn("只有一名", str(route["steps"][0]))
        self.assertIn("重查", str(route["steps"][1]))

    def test_one_battle_operator_and_stale_life(self):
        area = board("作战", "紧急作战")
        inv = dict(run=dict(life=1, life_stale=True), squad=[
            dict(name="临时干员", rarity=6, available=True, one_battle=True)])
        result = compare(area, [plan("R", leg(1), leg(2), leg(3, purpose="exit"))], inv)
        self.assertIsNone(result["team"]["life"])
        a, b, _ = result["routes"][0]["steps"]
        self.assertIn("一次", str(a))
        self.assertIn("没有已确认", str(b))
        self.assertIn("过期", str(b))

    def test_dominance_is_a_hint_and_keeps_order(self):
        area = board("林间空地", "得偿所愿")
        tail = leg(3, purpose="exit")
        plans = [plan("slow", leg(2, [1, 0, 2]), tail), plan("fast", leg(2), tail)]
        slow, fast = compare(area, plans, {})["routes"]
        self.assertEqual((slow["empty"], slow["revisits"]), (1, 1))
        self.assertEqual(slow["dominated_by"], ["fast"])
        self.assertEqual(fast["dominated_by"], [])
        plans[1]["legs"][0]["mode"] = "重弹簧"
        self.assertFalse(compare(area, plans, {})["routes"][0]["dominated_by"])

    def test_shop_return_and_landing_do_not_count_overflown_cells(self):
        area = board("秘境行商", "○", "误入奇境")
        area["nodes"][1]["shop"] = dict(visits=1, done=True)
        tail = leg(4, purpose="exit")
        a, b = compare(area, [plan("A", leg(1), leg(3, [2, 3]), tail),
                             plan("B", leg(3, [1, 2, 3], mode="弹簧"), tail)], {})["routes"]
        self.assertEqual((a["events"], a["shop_returns"], a["empty"]), (1, 1, 1))
        self.assertEqual((b["events"], b["shop_returns"], b["empty"]), (1, 0, 0))
        self.assertEqual(b["uses"], {"弹簧": 1})

    def test_residents_expelled_and_utopia_cleared(self):
        area = board("不期而遇", "“居民”据点", "作战", "失与得")
        area["residents"] = [[1, 0]]
        area["nodes"][2]["visit_expels"] = [[1, 0]]
        area["utopia"] = dict(active=True, source_cells=[[3, 0]], range_cells=[[2, 0], [4, 0]])
        tail = (leg(2), leg(3), leg(4), leg(5, purpose="exit"))
        a, b = compare(area, [plan("A", leg(1), *tail), plan("B", *tail)], {})["routes"]
        self.assertEqual((a["residents"], a["expelled"], a["battles"]), (1, 0, 3))
        self.assertEqual((b["residents"], b["expelled"], b["battles"]), (0, 1, 2))
        self.assertEqual(a["utopia_hits"], 1)

    def test_growth_follows_moves_not_path_length_and_hunt_warns(self):
        area = board("○", "不期而遇")
        area["movement"] = dict(reserve_ap=6)
        a = leg(2, [1, 2], growth=dict(cash_before=2, policy_toll=1, spent=1, appraisal_gain=3, cash_after=0))
        b = leg(3, purpose="exit", growth=dict(cash_before=0, policy_toll=0, spent=0, appraisal_gain=0, cash_after=0))
        plans = [plan("exit", a, b), dict(plan("chase", a), end="hunt", exit=None)]
        exit_route, hunt = compare(area, plans, {})["routes"]
        self.assertEqual(exit_route["growth"]["appraisal_gain"], 3)
        self.assertEqual(exit_route["growth"]["policy_toll"], 1)
        self.assertEqual(exit_route["growth"]["spent"], 1)
        self.assertEqual(exit_route["growth"]["cash_after"], 0)
        self.assertIn("预留", str(exit_route["risks"]))
        self.assertIn("追猎", str(hunt["risks"]))


if __name__ == "__main__":
    unittest.main()

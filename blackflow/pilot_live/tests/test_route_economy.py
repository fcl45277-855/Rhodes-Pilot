"""Offline checks of route-level costs, landing effects and non-executing branch navigation."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from bfpilot import route_ballot, route_review
from guide import agent_view, game_tools


def move(x, mode="walk", *, path=None, purpose="visit", **kw):
    path = path or [x]
    return dict(dst=[x, 0], mode=mode, label=f"格{x}", purpose=purpose,
                ap=len(path) if mode == "walk" else 1, path=[[i, 0] for i in path], **kw)


def plan(n, *legs):
    return dict(id=f"R{n}", legs=list(legs), end="exit", exit=legs[-1]["dst"],
                ap_left=10-sum(l["ap"] for l in legs), estimated_score=20)


def packet(kinds, parts, choices, **extra):
    area = dict(player=[0, 0], ap=10, nodes=[dict(cell=[i, 0], label=k, kind=k, visited=i == 0)
                for i, k in enumerate(["★我", *kinds])], **extra)
    inventory = dict(parts=[dict(name=name) for name in parts])
    return dict(map=area, state=inventory, choices=choices, evidence=[dict(id=1)],
                comparison=route_review.compare(area, choices, inventory))


class RouteEconomy(unittest.TestCase):
    def test_blood_orange_prices_both_ends_of_a_new_confirmed_tunnel(self):
        kinds = ["曲折密道", "曲折密道", "不期而遇"]
        routes = [plan(1, move(3, path=[1, 2, 3])),
                  plan(2, move(2, path=[1, 2]), move(1, path=[2, 1])),
                  plan(3, move(3, "结构性原理", path=[1, 2, 3]))]
        for leg in (routes[0]["legs"] + routes[1]["legs"]):
            leg["ap"] -= 1
        for choice in routes:
            choice["ap_left"] = 10 - sum(m["ap"] for m in choice["legs"])
        pair = [[[1, 0], [2, 0]]]
        for expected, extra in ((6, dict(doors=pair)), (2, {}),
                                (2, dict(doors=pair, residents=[[1, 0]])),
                                (2, dict(doors=pair, visited_order=[[2, 0]]))):
            result = packet(kinds, ["血橙"], routes, **extra)["comparison"]["routes"]
            self.assertEqual(result[0]["economy"], {"direct": {"appraisal": expected}})
            self.assertEqual(result[2]["economy"], {"direct": {"appraisal": 2}})
        first, reverse, _ = packet(kinds, ["血橙"], routes, doors=pair)["comparison"]["routes"]
        self.assertEqual(reverse["economy"], {"direct": {"appraisal": 4}})
        self.assertEqual(first["events"], 1)
        self.assertIn("血橙", str(first["steps"][0]))

    def test_branch_preserves_mutually_exclusive_item_uses(self):
        engine = "标准引擎"
        routes = [plan(1, move(1,engine), move(2)), plan(2, move(1), move(2,engine))]
        def examples():
            data = packet(["得偿所愿","紧急作战"], ["涂装佩洛","涂装黎博利"], routes)
            reviews = {r["id"]: r for r in data["comparison"]["routes"]}
            return route_review.branch_coverage(routes, 1, reviews)["examples"]
        separate = examples()
        self.assertEqual(set(separate), {"R1","R2"})
        self.assertEqual(separate["R1"]["fires"], [[1,engine,[1,0],["涂装佩洛"]]])
        self.assertEqual(separate["R2"]["fires"], [[2,engine,[2,0],["涂装黎博利"]]])
        routes.append(plan(3,move(1,engine),move(2,"气垫底座")))
        both = examples()
        self.assertEqual(set(both), {"R3"})
        self.assertEqual(both["R3"]["uses"], {engine:1,"气垫底座":1})
        self.assertEqual(both["R3"]["economy"]["direct"]["relics"], 1)

    def test_zero_value_safe_corner_opens_exactly_once(self):
        corner = move(1,purpose="reposition")
        plans = [plan(1, corner, corner), plan(2, move(2,purpose="reposition"))]
        board = dict(ap=10, player=(0,0), nodes=[
            dict(cell=[1,0],kind="安全的角落",passable=False,visited=False),
            dict(cell=[2,0],kind="○",passable=True,visited=False)])
        data = route_review.compare(board,plans,dict(parts=[dict(name="血橙")]))
        a,b = data["routes"]
        self.assertEqual((a["events"],a["effective_stops"],b["events"]),(1,1,0))
        self.assertEqual(a["economy"]["direct"]["appraisal"],2)
        self.assertEqual(corner["purpose"],"reposition")
        self.assertEqual(data["floor_index"]["cells"]["1,0"]["ends"],["exit"])
        self.assertEqual(route_review.branch_coverage(plans,0,{"R1":a,"R2":b})["later"],{"exit":["1,0"]})

    def test_pello_only_on_a_real_first_item_landing(self):
        plans = [plan(1, move(1)), plan(2, move(1, "老妈妈的融雪", passives=["涂装佩洛"] * 2),
                     move(1, "标准引擎", passives=["涂装佩洛"]), move(2, "标准引擎")),
                 plan(3, move(1, "小八界")), plan(4, move(1, "标准引擎", purpose="reposition"))]
        report = packet(["得偿所愿", "得偿所愿"], ["涂装佩洛", "白模狗", "白模鱼"], plans)["comparison"]
        walk, jump, random, reposition = report["routes"]
        self.assertNotIn("economy", walk)
        self.assertEqual(jump["revisits"], 1)
        self.assertEqual(jump["economy"], dict(direct=dict(relics=3, shield=3, hope=2)))
        self.assertNotIn("passives", jump["steps"][1])
        self.assertNotIn("economy", random)
        self.assertEqual(reposition["economy"], dict(direct=dict(shield=3)))
        self.assertEqual(report["parts"]["涂装佩洛"]["triggers_at"], ["1,0", "2,0"])

    def test_attack_speed_is_per_battle_and_after_battle_rewards_are_conditional(self):
        legs = [move(1, "鸣笛"), move(2, "标准引擎"), move(3, "紧急逃生座椅", purpose="exit")]
        kinds = ["作战", "紧急作战", "险路恶敌"]
        parts = ["涂装黎博利", "白模鸟", "血蕈", "恋心草", "霜晶树"]
        row = packet(kinds, parts, [plan(1, *legs)])["comparison"]["routes"][0]
        self.assertEqual(row["economy"]["direct"], {"speed_battles": 3})
        self.assertEqual(row["economy"]["conditional"],
                         {"battle_relics": 1, "battle_appraisal": 24, "perfect_appraisal": 12})
        self.assertIn("白模鸟", row["steps"][0]["passives"])
        self.assertNotIn("白模鸟", row["steps"][1]["passives"])
        for step in row["steps"]:
            self.assertIn("本战攻速+35", str(step))
        self.assertNotIn("+105", str(row))

    def test_already_visited_unknown_and_occupied_cells_do_not_give_wish_rewards(self):
        parts = ["涂装佩洛", "血橙"]
        kinds = ["得偿所愿", "未知的诡秘", "得偿所愿"]
        row = packet(kinds, parts, [plan(1, *(move(i, "标准引擎") for i in range(1, 4)))],
                     visited_order=[[1, 0]], residents=[[3, 0]])["comparison"]["routes"][0]
        self.assertEqual((row["battles"], row["hidden"], row["revisits"]), (1, 1, 1))
        self.assertNotIn("economy", row)

    def test_pond_payoff_is_not_spendable_before_completion(self):
        effect = dict(kind="换心联结", active=True, ingots_per_loss_gain=5, affected_nodes=[[1, 0], [2, 0]])
        reward = move(1, "标准引擎", growth=dict(cash_before=1, spent=1, policy_toll=0,
                                                appraisal_gain=3, cash_after=0))
        next_move = move(2, growth=dict(cash_before=0, spent=0, policy_toll=0,
                                      appraisal_gain=0, cash_after=0))
        row = packet(["失与得", "失与得"], ["涂装阿戈尔", "生逝", "血橙"],
                     [plan(1, reward, next_move)], utopia=effect)["comparison"]["routes"][0]
        self.assertEqual(row["economy"]["direct"], {"relics": 2, "appraisal": 7, "ingots": -1})
        self.assertEqual(row["economy"]["conditional"], {"completion_ingots": 10})
        self.assertEqual(row["growth"]["cash_after"], 0)

    def test_passing_a_shop_is_not_a_second_transaction_or_appraisal_bonus(self):
        route = plan(1, move(1, "坎诺特的触须"), move(3, path=[2, 1, 3]), move(1))
        row = packet(["秘境行商", "林间空地", "不期而遇"], ["无缘果", "血橙"], [route])["comparison"]["routes"][0]
        self.assertEqual((row["events"], row["revisits"], row["shop_returns"], row["empty"]), (2, 2, 1, 1))
        self.assertEqual(row["economy"]["direct"], {"appraisal": 14, "ingots": 4})

    def test_incomplete_growth_and_loss_per_move_not_per_cell(self):
        route = plan(1, move(2, path=[1, 2]), move(3, "坎诺特的触须"))
        data = packet(["○", "得偿所愿", "秘境行商"], ["恋家果", "生逝"], [route])
        row = data["comparison"]["routes"][0]
        self.assertIn("扣款记录不全", str(row["risks"]))
        self.assertEqual(row["economy"]["direct"], {"gross_move_ingots": 4})
        self.assertEqual(row["economy"]["conditional"], {"nominal_decay": -4})
        data["state"]["parts"][0]["value"] = 10
        review = route_review.compare(data["map"], [route], data["state"])
        self.assertEqual(review["routes"][0]["economy"]["direct"]["appraisal"], -4)
        data["state"]["parts"][0]["stale"] = True
        review = route_review.compare(data["map"], [route], data["state"])
        self.assertIn("复核", review["economy_check"])
        self.assertNotIn("appraisal", review["routes"][0]["economy"]["direct"])


class RouteBack(unittest.TestCase):
    def setUp(self):
        self.data = packet(["得偿所愿", "作战", "失与得", "险路恶敌"], ["涂装佩洛", "涂装黎博利"], [
            plan(1, move(1, "标准引擎"), move(2, "标准引擎"), move(3)),
            plan(2, move(1, "标准引擎"), move(2, "标准引擎"), move(4)),
            plan(3, move(1, "标准引擎"), move(3)), plan(4, move(2, "标准引擎"))])

    def run_ballot(self, ids):
        original = deepcopy(self.data)
        seen = []
        def decide(packet):
            current = agent_view.prepare(packet)
            seen.append(current)
            choice = ids[len(seen) - 1]
            tools = game_tools.catalog(current)
            tool = next(k for k, values in tools.items() if choice in values)
            if choice == "A0":
                self.assertEqual(tool, "game_route_back")
            reply = dict(choice=choice, why="比较收益", cite=1)
            return game_tools.decode(current, tool, json.dumps(reply))
        with patch.object(route_ballot, "BATCH", 2), patch.object(route_ballot, "VERBOSE", 1):
            result = route_ballot.navigate(self.data, decide)
        self.assertEqual(self.data, original)
        self.assertEqual(result["choice"], ids[-1])
        return seen

    def test_rewind_nested_branch_and_reconsider_terminal_candidates(self):
        seen = self.run_ballot(["A1", "A1", "A0", "A0", "A2", "R4"])
        self.assertNotIn("game_route_back", game_tools.catalog(seen[0]))
        self.assertEqual(seen[0]["choices"], seen[4]["choices"])
        self.assertEqual(seen[0]["choices"][0]["ranges"]["direct.speed_battles"], [0, 1])
        self.assertEqual(seen[0]["choices"][0]["ranges"]["direct.relics"], [1, 1])
        self.assertIn("涂装黎博利", seen[0]["choices"][0]["coverage"]["passives"])
        final = seen[2]["choices"]
        self.assertEqual([c["id"] for c in final], ["R1", "R2", "A0"])
        self.assertEqual(final[0]["economy"]["direct"], {"relics": 1, "speed_battles": 1})

    def test_identical_back_and_reselect_cannot_loop(self):
        seen = self.run_ballot(["A1", "A0", "A1", "A2", "R3"])
        self.assertIn("game_route_back", game_tools.catalog(seen[1]))
        self.assertNotIn("game_route_back", game_tools.catalog(seen[3]))
        self.assertEqual([v["id"] for v in seen[3]["choices"]], ["A1", "A2"])

    def test_grouped_final_can_restart_without_losing_eliminated_choices(self):
        self.data = packet(["作战", "得偿所愿", "失与得"], [],
                           [plan(1, move(1)), plan(2, move(2)), plan(3, move(3))])
        seen = self.run_ballot(["R1", "A0", "R2", "R2"])
        self.assertEqual(seen[0]["choices"], seen[2]["choices"])
        self.assertEqual([c["id"] for c in seen[1]["choices"]], ["R1", "R3", "A0"])
        self.assertEqual([c["id"] for c in seen[3]["choices"]], ["R2", "R3"])

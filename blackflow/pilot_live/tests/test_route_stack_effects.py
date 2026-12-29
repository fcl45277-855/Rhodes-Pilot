"""Offline checks for per-copy and one-shot effects in the actual model ballot."""
from unittest import TestCase
from unittest.mock import patch

from bfpilot import route_ballot, route_review
from guide import agent_view


def leg(x, mode="标准引擎", **extra):
    return dict(mode=mode, dst=[x, 0], path=[[x, 0]], label=f"格{x}", ap=1, purpose="visit", **extra)


def natural(name, value, **extra):
    return dict(name=name, category="自然物", value=value, **extra)


def ballot(labels, parts, *paths, visited=(), ending="exit", board=None):
    nodes = [dict(cell=[i, 0], label=kind, kind=kind, visited=i in visited)
             for i, kind in enumerate(labels, 1)]
    area = dict(player=[0, 0], nodes=nodes, ap=10)
    area.update(board or {})
    inventory = dict(parts=[dict(name=p) if isinstance(p, str) else p for p in parts])
    plans = [dict(id=f"R{i}", legs=list(path), end=ending, estimated_score=0,
                  exit=path[-1]["dst"] if ending == "exit" else None, ap_left=area["ap"] - len(path))
             for i, path in enumerate(paths, 1)]
    return dict(map=area, state=inventory, choices=plans,
                comparison=route_review.compare(area, plans, inventory))


def rows(*args, **kw):
    return ballot(*args, **kw)["comparison"]["routes"]


class RouteStackEffects(TestCase):
    def test_reusable_paints_count_inventory_not_duplicate_guide_hints(self):
        parts = ["涂装阿戈尔"] * 2 + ["涂装佩洛"] * 2
        path = [leg(i, passives=parts * 2) for i in (1, 2, 1, 3)]
        area = ["失与得", "失与得", "得偿所愿"]
        twice, walk = rows(area, parts, path, [leg(1, "walk"), leg(2, "小八界")])
        self.assertEqual(twice["economy"]["direct"]["relics"], 10)
        self.assertEqual([s.get("passives") for s in twice["steps"]],
                         [["涂装阿戈尔"], ["涂装阿戈尔"], None, ["涂装佩洛"]])
        self.assertNotIn("economy", walk)
        single, = rows(area, ["涂装阿戈尔", dict(name="涂装阿戈尔", uses_left=0)], path)
        self.assertEqual(single["economy"]["direct"]["relics"], 4)

    def test_birds_all_used_on_first_item_fight_and_paint_repeats(self):
        parts = ["白模鸟"] * 2 + ["涂装黎博利"] * 2
        row, = rows(["作战", "紧急作战", "作战"], parts,
                    [leg(1, "walk"), leg(2, passives=parts * 2), leg(3)])
        first, both, paint = row["steps"]
        self.assertNotIn("passives", first)
        self.assertEqual(both["passives"], ["涂装黎博利", "白模鸟"])
        self.assertIn("本战合计攻速+170", both["checks"])
        self.assertEqual(paint["passives"], ["涂装黎博利"])
        self.assertIn("涂装黎博利本战攻速+70", paint["checks"])
        self.assertEqual(row["economy"]["direct"], dict(speed_battles=2, peak_battle_speed_bonus=170))
        self.assertEqual(row["economy"]["conditional"], dict(battle_relics=2))

    def test_bv1nhyc6xeff_four_birds_and_three_dogs_on_return(self):
        parts = ["白模鸟"] * 4 + ["白模狗"] * 3 + ["血橙", "无缘果"]
        by_item, walking, after_event = rows(["作战", "秘境行商", "得偿所愿"], parts,
            [leg(1), leg(2), leg(2)], [leg(1), leg(2, "walk")], [leg(3), leg(2)], visited=(2,))
        self.assertEqual(by_item["economy"]["direct"]["relics"], 3)
        self.assertEqual(by_item["economy"]["conditional"]["battle_relics"], 4)
        self.assertNotIn("appraisal", by_item["economy"]["direct"])
        self.assertNotIn("passives", by_item["steps"][2])
        self.assertNotIn("relics", walking["economy"]["direct"])
        self.assertNotIn("passives", after_event["steps"][1])

    def test_sale_is_conditional_per_natural_and_before_or_after_battle_matters(self):
        labels = ["作战", "秘境行商", "诡意行商"]
        early, late = rows(labels, ["白模坎诺特"] * 2 + [natural("恋心草", 44)],
                           [leg(2), leg(1)], [leg(1, "walk"), leg(2, "walk"), leg(3)])
        self.assertNotIn("sale_relics", early["economy"]["conditional"])
        self.assertEqual(late["economy"]["conditional"], dict(battle_appraisal=6, sale_relics=4))
        self.assertNotIn("direct", late["economy"])
        self.assertIn("恋心草单件预计50", str(late["steps"][1]))
        self.assertNotIn("白模坎诺特", str(late["steps"][2]))

    def test_no_guessing_sale_prices_or_summing_multiple_copies(self):
        for parts in ([natural("回声玉米", 25)] * 2, [natural("恋心草", 49)],
                      [natural("恋家果", 51)], [natural("浪花", 60)],
                      [natural("回声玉米", 60, stale=True)], [natural("板藤", None)],
                      [dict(name="标准引擎", category="加工品", value=60)]):
            with self.subTest(parts=parts):
                row, = rows(["诡意行商"], ["白模坎诺特", *parts], [leg(1)])
                self.assertNotIn("sale_relics", str(row))
        for name, price in (("恋家果", 52), ("无缘果", 40), ("回声玉米", 50)):
            row, = rows(["诡意行商"], ["白模坎诺特", natural(name, price)], [leg(1)])
            self.assertEqual(row["economy"]["conditional"]["sale_relics"], 2)

    def test_growth_before_sale_requires_the_right_outcome_and_funded_copy(self):
        for name, start, prior, requirement in (("霜晶树", 46, "作战", "全完美"),
                                                ("板藤", 46, "安全的角落", "实际收下加工品")):
            stock = ["白模坎诺特", "涂装坎诺特", natural(name, start)]
            route, = rows([prior, "秘境行商"], stock, [leg(1), leg(2)])
            self.assertEqual(route["economy"]["conditional"]["sale_relics"], 2)
            self.assertIn(requirement, str(route["steps"][1]))
        for spent in (1, 2):
            growth = dict(cash_before=2, cash_after=2-spent, spent=spent, policy_toll=0,
                          appraisal_gain=3*spent)
            route, = rows(["秘境行商"], ["白模坎诺特", natural("生逝", 47), natural("生逝", 22)],
                          [leg(1, "walk", growth=growth)])
            self.assertEqual(route["economy"]["direct"], dict(ingots=-spent, appraisal=3*spent))
            self.assertEqual("sale_relics" in route["economy"].get("conditional", {}), spent == 2)

    def test_pond_does_not_warn_about_missing_main_map_exit(self):
        # 90d8f94134: one AP in the pond, two engines and one paint.
        paths = [[leg(1)], [leg(1, "walk")]]
        parts = [dict(name="标准引擎", uses_left=3)] * 2 + ["涂装黎博利"]
        data = ballot(["紧急作战"], parts, *paths, board=dict(ap=1, movement={"reserve_ap": 1}), ending="black_pond")
        self.assertEqual(data["comparison"]["parts"]["标准引擎"]["charges"], 6)
        for row in data["comparison"]["routes"]:
            self.assertNotIn("出口", str(row["risks"]))
            self.assertNotIn("预留", str(row["risks"]))
        full, = rows(["紧急作战"], parts, paths[0], ending="black_pond")
        self.assertNotIn("用完", str(full["risks"]))
        ordinary, = rows(["紧急作战"], parts, paths[0], ending="none")
        self.assertIn("未确认能走到出口。", ordinary["risks"])

    def test_branch_and_compressed_ballot_expose_actual_counts_without_scores(self):
        parts = ["涂装阿戈尔"] * 2 + ["白模鸟"] * 2 + ["白模坎诺特", natural("恋心草", 44)]
        data = ballot(["失与得", "作战", "秘境行商"], parts,
                      [leg(1), leg(2), leg(3)], [leg(1), leg(2, "walk"), leg(3)], [leg(2)])
        seen = []
        def choose(packet):
            presented = agent_view.prepare(packet)
            seen.append(presented)
            return {"choice": presented["choices"][0]["id"]}
        with patch.object(route_ballot, "BATCH", 2), patch.object(route_ballot, "VERBOSE", 1):
            route_ballot.navigate(data, choose)
        branch, compact = seen
        bounds = branch["choices"][0]["ranges"]
        self.assertEqual(bounds["direct.relics"], [4, 4])
        self.assertEqual(bounds["conditional.sale_relics"], [2, 2])
        self.assertEqual(bounds["conditional.battle_relics"], [0, 2])
        first = compact["choices"][0]
        self.assertNotIn("score", first)
        self.assertEqual(first["economy"]["direct"]["peak_battle_speed_bonus"], 100)
        segments = compact["comparison"]["segments"]
        self.assertIn("白模鸟本战攻速+100", str(segments[str(first["via"][1])]))
        self.assertIn("核实卖价≥50", str(segments[str(first["via"][2])]))

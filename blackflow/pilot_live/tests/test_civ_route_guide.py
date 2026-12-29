"""DLC1 route choices, independent of the current game session."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bfpilot import civ_dlc1, policy_nodes as nodes, policy_opening, route, shop_memory, types as T
import test_v14_civ_dlc1 as guide

K = T.NodeKind


def context(st):
    shared = guide.X.ctx_of(st)
    return replace(shared, config=replace(shared.config))


def graph(kinds):
    cells = {c: T.GNode(c, kind, kind.value) for c, kind in kinds.items()}
    edges = {c: {d for d in cells if abs(d[0]-c[0]) + abs(d[1]-c[1]) == 1} for c in cells}
    return T.FloorGraph(cells, edges, (0, 0), T.Anchor((0, 0)))


class GuideRoutes(unittest.TestCase):
    def test_geology_f2_model_can_compare_scouting_with_last_wheel(self):
        for mode, expected in (("agent", 1), ("script", 0)):
            st = guide.state(squad="地质调查分队", floor=2, ending="II", cash=18)
            st.difficulty, st.ap = 13, 6
            st.parts = [T.PartEntry("报废轮子", uses_left=1), T.PartEntry("白模鱼")]
            ctx = context(st)
            ctx.llm_active = mode == "agent"
            ctx.llm_session = {"mode": mode}
            g = graph({(0, 0): K.PLAYER, (1, 0): K.BATTLE, (2, 0): K.STRANGE_SHOP, (3, 0): K.PATH_EXIT})
            req = nodes.build_request(g, T.MapView(), ctx, vars=nodes.map_vars(ctx, g))
            options = nodes._model_items(req)
            self.assertEqual([(i.name, i.max_spend) for i in options.items], [("报废轮子", expected)])
            self.assertEqual(req.items[0].max_spend, 0)

    def test_agent_can_compare_a_wheel_jump_without_overriding_explicit_reserves(self):
        for mode, keep, expected in (("agent", None, 1), ("agent", 1, 0), ("script", None, 0)):
            st = guide.state(squad="地质调查分队", floor=3, ending="II", cash=5)
            st.difficulty, st.ap = 13, 6
            st.parts = [T.PartEntry("报废轮子", uses_left=1), T.PartEntry("结构性原理", uses_left=1)]
            ctx = context(st)
            ctx.llm_active = mode == "agent"
            ctx.llm_session = {"mode": mode}
            g = graph({(0,0): K.PLAYER, (0,1): K.BATTLE, (0,2): K.STRANGE_SHOP, (1,2): K.BOSS})
            with patch.object(nodes.MP, "keep_uses", return_value=keep):
                req = nodes.build_request(g, T.MapView(), ctx, vars=nodes.map_vars(ctx, g))
            expanded = nodes._model_items(req)
            self.assertEqual(req.items[0].max_spend, 0)
            self.assertEqual(expanded.items[0].max_spend, expected)
            self.assertEqual(expanded.items[1], req.items[1])
            planner = route._Planner(g, expanded)
            jumps = {s.legs[0].dst for s in planner.expand(planner.start_state())
                     if s.legs[0].mode == "报废轮子"}
            self.assertEqual((0,2) in jumps, bool(expected))

    def test_exhausted_cave_returns_to_the_forest(self):
        from bfpilot import parse
        raw = "# scene=unknown texts=2\n离开黑潭@637,523\n你耗尽了所有行动力，即将返回林间@642,556"
        page = parse.classify(parse.parse_see(raw))
        self.assertEqual(page.kind, T.PageKind.TRIVIAL)
        self.assertEqual(page.actions[0].kind, T.ActKind.CONTINUE)
        ambiguous = parse.classify(parse.parse_see(raw.replace("你耗尽了所有行动力，即将返回林间", "是否放弃探索")))
        self.assertEqual(ambiguous.kind, T.PageKind.UNKNOWN)

    def test_informant_does_not_duplicate_alpha_or_take_it_before_beta_on_angelina_opening(self):
        from bfpilot import civ_inventory as ci
        st = guide.state(floor=1, ending="II")
        ctx = context(st)
        ctx.config.civ_combo_supplies = True
        st.squad = [T.OperatorEntry("予愿安洁莉娜", source="initial")]
        choices = ["独立探险家", ci.INFORMANT_ALPHA]
        self.assertEqual(ci.informant_choice(ctx, 1, choices)[0], "独立探险家")
        self.assertEqual(ci.informant_choice(ctx, 3, choices)[0], ci.INFORMANT_ALPHA)
        st.relics = ["沙盘α"]
        self.assertEqual(ci.informant_choice(ctx, 3, choices)[0], "独立探险家")

    def test_bank_revisit_only_for_an_explicit_reserve_and_a_verified_gap(self):
        st = guide.state(floor=1, cash=9)
        ctx = context(st)
        cell = (1, 0)
        st.floors["1"] = T.FloorMemory(1, player_cell=(0, 0), battles_done=3,
                                       shops={"1,0": T.ShopMemo("strange", cell, visits=1)})
        st.flags["bank_reserve"] = dict(visit="1|1,0#1", closed=True, dir="withdraw", moved=6,
                                        cash=15, balance=40, seen_step=5)
        ctx.step = 20
        ctx.config.bank_cash_target, ctx.config.bank_keep_balance = 15, 30
        gn = T.GNode(cell, K.STRANGE_SHOP, "诡意行商", visited=True)
        def value():
            return shop_memory.revisit_value(gn, ctx, {"floor":1, "ap":3}, (0, ""))[0]
        for ctx.config.bank_mode in ("off", "guide"):
            self.assertEqual(value(), 0)
        ctx.config.bank_mode = "reserve"
        self.assertGreater(value(), 0)
        st.flags["bank_reserve"]["balance"] = 32
        self.assertEqual(value(), 0)

    def test_pello_rejects_boss_only_jump_and_unknown_future_wish(self):
        from bfpilot import civ_inventory as ci
        st = guide.state(floor=5)
        ctx = context(st)
        st.parts = [T.PartEntry("紧急逃生座椅", "加工品", uses_left=1)]
        st.floors["5"] = T.FloorMemory(5, player_cell=(0, 0), nodes={"1,0": T.NodeMemo((1, 0), "得偿所愿", K.WISH)})
        self.assertLessEqual(ci.pello_score(ctx, 5, 40)[0], 20)
        st.parts = [T.PartEntry("标准引擎", "加工品", uses_left=3)]
        st.floors["5"].nodes.clear()
        self.assertLessEqual(ci.pello_score(ctx, 5, 40)[0], 20)
    def test_actual_fourth_floor_request_carries_the_order(self):
        st = guide.state(floor=4)
        ctx = context(st)
        mem = st.floors["4"] = T.FloorMemory(4)
        k = K.ENCOUNTER
        for c in [(3, 2), (4, 2)]:
            mem.visited_order.append(c)
            mem.nodes[T.cell_key(c)] = T.NodeMemo(c, k.value, k, visited=True)
        g = graph({(0, 0): K.PLAYER, (1, 0): k, (0, 1): K.SECRET_SHOP})
        req = nodes.build_request(g, T.MapView(), ctx, vars=nodes.map_vars(ctx, g))
        self.assertEqual(req.early_encounters, 2)
        self.assertIn((1, 0), req.ordinary_encounters)
        self.assertIn((0, 1), req.development_cells)

    def test_cave_inherits_outer_values_and_recognized_fog_only(self):
        st = guide.state(floor=7)
        st.floor_name, st.ap = "未萌生的摇篮", 2
        st.floors["4"] = T.FloorMemory(4)
        ctx = context(st)
        gn = T.GNode((1, 0), K.ENCOUNTER, K.ENCOUNTER.value)
        def value(fog, floor):
            st.flags.update(wonderland_fog=fog, wonderland_fog_floor=floor)
            return nodes.node_value_why(gn, ctx, vars=nodes.map_vars(ctx))[0]
        self.assertGreater(value("orange", 4), 0)
        self.assertEqual(value("green", 4)-value("orange", 4), 32)
        self.assertEqual(value("blue", 3), value("orange", 4))

    def test_third_encounter_deferred_until_shop(self):
        g = graph({(0, 0): K.PLAYER, (1, 0): K.ENCOUNTER, (0, 1): K.SECRET_SHOP})
        req = route.MapPlanRequest(ap=1, black_pond=True, values={(1, 0): 65, (0, 1): 60})
        self.assertEqual(route.plan(g, req).legs[0].dst, (1, 0))
        req.early_encounters = 2
        req.ordinary_encounters, req.development_cells = frozenset({(1, 0)}), frozenset({(0, 1)})
        self.assertEqual(route.plan(g, req).legs[0].dst, (0, 1))

    def test_historical_development_cancels_penalty(self):
        mem = T.FloorMemory(4)
        for i, k in enumerate([K.ENCOUNTER, K.ENCOUNTER, K.SECRET_SHOP]):
            c = (i, 0)
            mem.nodes[T.cell_key(c)] = T.NodeMemo(c, k.value, k)
            mem.visited_order.append(c)
            self.assertEqual(civ_dlc1.early_events(mem), i+1 if i < 2 else None)

    def test_resident_can_enter_start_but_not_a_shop_or_revisited_start(self):
        g = graph({(0, 0): K.PLAYER, (1, 0): K.BATTLE, (2, 0): K.WISH, (1, 1): K.LOOKOUT,
                   (1,-1): K.SECRET_SHOP})
        r, start = (1, 0), (2, 0)
        mem = T.FloorMemory(2, start_cell=start)
        g.nodes[start].visited = True
        moves = civ_dlc1.resident_moves(g, {r}, mem)
        self.assertEqual(moves[r], {start, (1, 1)})
        self.assertGreater(civ_dlc1.resident_first_step(g, moves)[start], 0)
        mem.visited_order.append(start)
        self.assertEqual(civ_dlc1.resident_moves(g, {r}, mem)[r], {(1, 1)})

    def test_only_confirmed_specialist_shop_discourages_return(self):
        st = guide.state(floor=5)
        ctx = context(st)
        cell = (1, 0)
        m = T.ShopMemo("secret", cell, visits=1)
        st.floors["5"] = T.FloorMemory(5, shops={T.cell_key(cell): m})
        g = T.GNode(cell, K.SECRET_SHOP, "黄店", visited=True)
        def value():
            return shop_memory.revisit_value(g, ctx, {"floor": 5}, (25, "补货"))[0]
        for names, family, expected in [(["种子","恋心草"], None, 25), (["恋心草","回声玉米"], "natural", 0),
                                         (["结构性原理","回声玉米"], "mixed", 25)]:
            sp = T.ShopPage("秘境行商·机械师的园圃", kind="secret", items=[T.ShopItem(n) for n in names])
            shop_memory.observe_family(m, sp)
            self.assertEqual((m.stock_family, value()), (family, expected))

    @patch.object(nodes.MP, "carry_targets", return_value={"fullmap": 0, "legs": 0})
    def test_two_free_target_uses_only_when_requested(self, _base):
        st = guide.state(floor=4, ending="IV")
        ctx = context(st)
        ctx.config.civ_combo_supplies = True
        name = "结构性原理"
        item = T.CarriedItem(name, 3, T.MOVE_ITEMS[name])
        self.assertLessEqual(nodes.carry_reserve([item], ctx, 4)[0].max_spend, 1)
        ctx.config.civ_combo_supplies = False
        a = nodes.carry_reserve([item], ctx, 4)[0]
        self.assertGreater(a.uses_left if a.max_spend is None else a.max_spend, 1)

    def test_eight_hope_opening_respects_selected_system(self):
        st = guide.state()
        st.squad, st.hope, st.support_name = [], 8, "襁褓天马"
        ctx = context(st)
        self.assertEqual(policy_opening.combo_preferences(ctx)[0][0], "稳扎稳打")
        st.recruit_combo = "稳扎稳打"
        self.assertIn("维什戴尔", [r["pick"] for r in policy_opening.opening_trio(ctx)[1]])
        ctx.config.recruit_system = "talulah"
        self.assertFalse(policy_opening._civ_dual_opening(ctx))
        ctx.config.recruit_system = "auto"
        st.hope = 7
        self.assertFalse(policy_opening._civ_dual_opening(ctx))

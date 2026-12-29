"""Map snapshots are generated offline. No test connects to the emulator."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from bfpilot import engine, parse, policy_common, policy_nodes, route, state, types as T
from bfpilot.map_context import snapshot

K = T.NodeKind
EXAMPLES = Path(__file__).resolve().parents[3] / "examples"


class MapContextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def test_offline_examples_keep_partial_graph(self):
        for name, player, count, edges, hidden, unread in (
            ("map1", [3, 4], 34, 37, 4, 0), ("map6", [3, 2], 29, 32, 0, 1)
        ):
            with self.subTest(name=name):
                raw = (EXAMPLES / f"{name}.txt").read_text(encoding="utf-8")
                page = parse.classify(parse.parse_see(raw))
                st = T.RunState()
                state.observe(st, page, 1)
                ctx = T.Ctx(st, T.PilotConfig(), self.pd, None, step=1, dry_run=True,
                            vars=policy_common.derive_vars(st, page, self.pd))
                mem, view = st.floors[str(st.floor)], page.payload
                g = route.build_graph(view, mem, route.anchor_view(view, mem))
                req = policy_nodes.build_request(g, view, ctx, page=page, vars=policy_nodes.map_vars(ctx, g, page))
                result = snapshot(g, view, ctx, req)
                self.assertEqual(result, json.loads(json.dumps(result, allow_nan=False)))
                self.assertEqual(result["player"], player)
                self.assertEqual((len(result["nodes"]), len(result["edges"])), (count, edges))
                cov = result["coverage"]
                self.assertEqual((len(cov["hidden"]), len(cov["unread"])), (hidden, unread))
                self.assertEqual(cov["visible"] + cov["offscreen"], count)
                self.assertTrue(result["issues"])
                self.assertFalse(cov["topology_verified"])
                self.assertTrue(cov["unseen"])
                self.assertTrue(cov["missing_details"])

    def setUp(self):
        self.mem = T.FloorMemory(3, player_cell=(0, 0))
        self.ctx = T.Ctx(T.RunState(floor=3, ap=3, ap_seen_step=6, floors={"3": self.mem}),
                         T.PilotConfig(), self.pd, None, step=6)
        cells = {(0, 0): "★我", (1, 0): "○", (2, 0): "险路尽头", (0, 1): "未知的诡秘", (1, 1): "未知的凶戾"}
        edges = {((0, 0), (1, 0)), ((1, 0), (2, 0)), ((0, 0), (0, 1)), ((1, 0), (1, 1))}
        grid = T.GridMap(cells=cells, edges=edges)
        self.view = T.MapView(player_xy=(110, 120), grid=grid, floor_grid=deepcopy(grid), template_fit="吻合",
                              template="test", floor_node_count=len(cells), offscreen_count=0)
        self.anchor = T.Anchor((0, 0))
        self.req = route.MapPlanRequest(ap=3, exits={(2, 0): T.ExitGoal(K.DEAD_END, 10)})

    def read(self):
        g = route.build_graph(self.view, self.mem, self.anchor)
        return snapshot(g, self.view, self.ctx, self.req)

    def partial(self):
        self.mem.verified_cells = sorted(self.view.grid.cells)
        self.mem.verified_edges = sorted(self.view.grid.edges)
        self.view.offscreen_count = 1
        self.view.grid.cells.pop((1, 1))
        self.view.grid.edges.remove(((1, 0), (1, 1)))
        self.mem.nodes["1,1"] = T.NodeMemo((1, 1), "未知的凶戾", K.UNKNOWN_OMINOUS, last_seen_step=5)

    def test_new_stage_needs_real_scout_after_reveal(self):
        c = (1, 1)
        self.mem.nodes["1,1"] = T.NodeMemo(c, K.BATTLE.value, K.BATTLE, detail=T.NodeDetail(
            name="未知的凶戾", kind_text="盲遇", desc="位置←2 路线←← | 继续向前吧"))
        self.view.grid.cells[c] = self.view.floor_grid.cells[c] = K.BATTLE.value
        b = self.read()
        self.assertEqual(b["coverage"]["missing_details"], [[1,1]])
        self.assertNotIn("detail", next(n for n in b["nodes"] if n["cell"] == [1,1]))
        self.mem.nodes["1,1"].detail = T.NodeDetail(
            name="生存习性", kind_text="作战", desc="位置←1↑1 路线←↑ | 已知敌人")
        b = self.read()
        self.assertFalse(b["coverage"]["missing_details"])
        self.assertEqual(next(n for n in b["nodes"] if n["cell"] == [1,1])["detail"]["desc"], "已知敌人")

    def test_hidden_is_not_unread(self):
        result = self.read()
        self.assertFalse(result["issues"])
        self.assertTrue(result["coverage"]["complete"])
        self.assertEqual(result["coverage"]["hidden"], [[0, 1], [1, 1]])
        self.assertEqual(result["exits"], [[2, 0]])
        self.assertEqual(result["movement"]["first_legs"][-1]["path"], [[1, 0], [2, 0]])
        self.view.grid.cells[(1, 1)] = K.UNREAD.value
        self.assertEqual(self.read()["coverage"]["unread"], [[1, 1]])

    def test_partial_needs_independent_links_and_matching_view(self):
        self.partial()
        result = self.read()
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["coverage"]["topology_source"], "mapscan")
        node = next(n for n in result["nodes"] if n["cell"] == [1, 1])
        self.assertFalse(node["visible"])
        self.assertEqual(node["last_seen_step"], 5)
        self.view.grid.edges.remove(((1, 0), (2, 0)))
        self.assertFalse(self.read()["coverage"]["topology_verified"])
        self.view.grid.edges.add(((1, 0), (2, 0)))
        self.mem.mapscanned = True
        self.mem.verified_edges.clear()
        self.assertFalse(self.read()["coverage"]["topology_verified"])

    def test_offscreen_battle_warns_until_scout_can_read_it(self):
        self.partial()
        memo = T.NodeMemo((1, 1), "紧急作战", K.EMERGENCY)
        self.mem.nodes["1,1"] = memo
        result = self.read()
        self.assertEqual(result["issues"], [])
        self.assertTrue(result["warnings"])
        self.assertEqual(result["coverage"]["missing_details"], [[1, 1]])
        self.assertEqual(result["coverage"]["offscreen_missing_details"], [[1, 1]])
        self.assertTrue(result["coverage"]["topology_verified"])
        self.view.grid.cells[(1, 1)] = memo.label
        self.view.grid.edges.add(((1, 0), (1, 1)))
        self.view.offscreen_count = 0
        result = self.read()
        self.assertFalse(result["warnings"])
        self.assertTrue(any("没读到关卡名" in line for line in result["issues"]))
        memo.detail = T.NodeDetail(name="急不可耐")
        self.assertFalse(self.read()["coverage"]["missing_details"])
        self.assertFalse(self.read()["issues"])

    def test_residents_need_fresh_position_and_retain_evidence(self):
        self.partial()
        memo = self.mem.nodes["1,1"]
        memo.badge = "兽头"
        self.mem.resident_scan_cell = (0, 1)
        self.assertFalse(self.read()["coverage"]["residents_current"])
        self.mem.resident_scan_cell = self.mem.player_cell
        self.mem.nodes["0,1"] = T.NodeMemo((0, 1), "未知的诡秘", K.UNKNOWN_SECRET,
                                         detail=T.NodeDetail(kind_text="“居民”据点", name="据点", xy=(937, 530)))
        self.req.visit_expels = {(0, 1): {(1, 1)}}
        self.req.forbidden = {(1, 1)}
        result = self.read()
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["residents"], [[1, 1]])
        self.assertEqual(result["settlements"], [[0, 1]])
        self.assertNotIn("xy", result["nodes"][1]["detail"])
        self.assertEqual(result["nodes"][1]["visit_expels"], [[1, 1]])
        self.assertTrue(result["nodes"][3]["forbidden"])

    def test_utopia_effect_source_and_clearing(self):
        self.ctx.state.difficulty = 10
        flags = self.ctx.state.flags
        flags.update(utopia_present_f3=True, utopia_type_f3="易碎同盟", utopia_policy_f3="改良")
        self.assertFalse(self.read()["coverage"]["utopia_complete"])
        flags.update(utopia_effect_f3="示例效果", utopia_source_guess_f3=["1,1"])
        self.assertFalse(self.read()["coverage"]["utopia_complete"])
        flags["utopia_source_f3"] = ["1,1"]
        result = self.read()
        self.assertFalse(result["issues"])
        self.assertEqual(result["utopia"]["source_cells"], [[1, 1]])
        self.assertIn([1, 0], result["utopia"]["range_cells"])
        flags["utopia_cleared_f3"] = True
        self.assertFalse(self.read()["utopia"]["active"])

    def test_fresh_ap_and_movement_caps(self):
        self.req.items = [T.CarriedItem("一次性喷气背包", 1, T.MOVE_ITEMS["一次性喷气背包"], max_spend=0)]
        self.req.impassable = {(1, 0)}
        self.assertFalse(self.read()["movement"]["items"][0]["usable"])
        self.assertFalse(any(leg["dst"] == [2, 0] for leg in self.read()["movement"]["first_legs"]))
        self.ctx.state.ap_seen_step = 5
        self.assertTrue(any("行动力" in issue for issue in self.read()["issues"]))

    def test_marker_and_scout_failure(self):
        self.view.marker_missing = True
        self.assertFalse(self.read()["coverage"]["topology_verified"])
        self.view.marker_missing = False
        self.ctx.state.flags["scout_cov_f3"] = False
        self.assertFalse(self.read()["coverage"]["complete"])

    def test_identical_truncated_grids_do_not_verify_an_isolated_node(self):
        for grid in (self.view.grid, self.view.floor_grid):
            grid.edges.remove(((1, 0), (1, 1)))
        self.assertFalse(self.read()["coverage"]["topology_verified"])
        self.view.separate_blocks = [((1, 1),)]
        # Calling an unlinked main-map cell an island still leaves the floor one short.
        self.assertFalse(self.read()["coverage"]["topology_verified"])

    def test_explicit_side_block_allows_unlinked_nodes_only_outside_verified_main_map(self):
        self.partial()
        island = (4, 0)
        self.view.separate_blocks = [(island,)]
        self.view.nodes = [T.MapNode(island, "命运所指", K.FATE, linked=False)]
        self.view.grid.cells[island] = K.FATE.value
        self.view.floor_grid.cells[island] = K.FATE.value
        # An unverified extra node alone cannot supply the missing scan.
        self.assertFalse(self.read()["coverage"]["topology_verified"])
        self.mem.verified_cells.append(island)
        result = self.read()
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["islands"], [[[4, 0]]])
        self.assertTrue(self.read()["coverage"]["topology_verified"])
        self.view.nodes.append(T.MapNode((0, 1), "未知的诡秘", K.UNKNOWN_SECRET, linked=False))
        self.assertFalse(self.read()["coverage"]["topology_verified"])
        self.view.nodes.pop()
        self.view.separate_blocks.clear()
        self.assertFalse(self.read()["coverage"]["topology_verified"])

    def test_island_marker_must_not_hide_a_crossing_edge(self):
        self.partial()
        self.view.separate_blocks = [((0, 1),)]
        self.view.floor_node_count = 4
        self.view.nodes = [T.MapNode((0, 1), "未知的诡秘", K.UNKNOWN_SECRET, linked=False)]
        self.assertFalse(self.read()["coverage"]["topology_verified"])


if __name__ == "__main__":
    unittest.main()

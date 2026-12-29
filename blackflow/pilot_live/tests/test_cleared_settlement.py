"""Fourth floor step 1600. The previous 败叶 panel survived in memory after clearing its cell."""
from dataclasses import replace
import unittest

import test_civ_route_guide as guide
from bfpilot import llm_decision, policy_nodes, route, types as T

K = T.NodeKind
START, OLD, RED, LOOK, END, NORMAL = (3, 4), (2, 4), (3, 3), (2, 3), (1, 3), (4, 2)
HORN = "鸣笛"


class ClearedSettlement(unittest.TestCase):
    def setUp(self):
        self.old = T.NodeMemo(OLD, K.EMPTY.value, K.EMPTY, visited=True, visited_step=1535, last_seen_step=1600,
                              detail=T.NodeDetail(name="败叶", kind_text="“居民”", step_read=1535,
                                                  desc="清除“居民”据点后，流窜“居民”也会从区域中消失"))
        self.mem = T.FloorMemory(4, player_cell=START, nodes={T.cell_key(OLD): self.old},
                                 edges=[(START, OLD), (START, RED), (RED, LOOK), (LOOK, END)])
        self.view = T.MapView(grid=T.GridMap(cells={
            (0, 0): "★我", (-1, 0): "○", (0, -1): "紧急作战", (-1, -1): "羽瞰点",
            (-2, -1): "险路尽头", (1, -2): "作战"}))
        self.g = route.build_graph(self.view, self.mem, T.Anchor(START))
        self.req = route.MapPlanRequest(ap=2, items=[T.CarriedItem(HORN, 1, T.MOVE_ITEMS[HORN])],
                                        values={RED: 115, NORMAL: 28, LOOK: 50}, exits={END: T.ExitGoal(K.DEAD_END, 50)},
                                        allow_no_exit=True, hunt_zero_ap=True,
                                        item_entry={RED: [("涂装黎博利", 0, False)]})

    def test_empty_tile_wins_without_forgetting_the_fight(self):
        node = self.g.nodes[OLD]
        self.assertEqual(node.kind, K.EMPTY)
        self.assertTrue(node.visited and node.passable)
        self.assertIsNone(node.detail)
        self.assertEqual(self.old.detail.name, "败叶")
        st = guide.guide.state(floor=4, ending="I")
        st.floors["4"] = self.mem
        self.assertTrue(policy_nodes._visited_settlement(guide.context(st), 4, self.g))
        self.assertEqual(route.item_targets(self.g, START, T.MOVE_ITEMS[HORN]), [RED])
        self.assertIn(OLD, route.item_targets(self.g, START, T.MOVE_ITEMS["报废假肢"]))

    def test_only_the_two_invalid_hunts_disappear(self):
        g, q = self.g, self.req
        routes = llm_decision.candidates(g, q, route.plan(g, q))
        self.assertEqual(len(routes), 5)
        self.assertTrue(any(p.legs[0].mode == HORN and p.legs[0].dst == RED for p in routes))
        first = [("walk", RED, "visit")]
        self.assertIsNotNone(route.replay(g, q, first + [(HORN, NORMAL, "visit")]))
        for middle in ([], [("walk", LOOK, "visit")]):
            self.assertIsNone(route.replay(g, q, first + middle + [(HORN, OLD, "reposition")]))

    def test_stale_graph_cannot_create_an_exit_or_gain_a_passive(self):
        for kind in (K.SETTLEMENT, K.BATTLE, K.EMERGENCY):
            g = self.g
            g.nodes[OLD] = replace(g.nodes[OLD], kind=kind, label=kind.value, detail=self.old.detail)
            g.adj = {c: set() for c in g.nodes}
            g.adj[OLD].add(END)
            q = replace(self.req, allow_no_exit=False, safe_exits={END}, values={OLD: 500},
                        item_entry={OLD: [("涂装黎博利", 100, False)]})
            self.assertFalse(route.safe_start(g, q))
            self.assertNotIn(OLD, route.item_targets(g, START, T.MOVE_ITEMS[HORN]))
            planner = route._Planner(g, q)
            self.assertNotIn(OLD, planner.values)
            self.assertNotIn(OLD, planner.item_entry)

    def test_unvisited_or_newly_scouted_settlement_is_not_deleted(self):
        self.old.visited = False
        g = route.build_graph(self.view, self.mem, T.Anchor(START))
        self.assertEqual(g.nodes[OLD].kind, K.SETTLEMENT)
        self.assertIn(OLD, route.item_targets(g, START, T.MOVE_ITEMS[HORN]))
        self.old.visited = True
        self.view.details = [replace(self.old.detail, name="枯枝", rel=(-1, 0), step_read=1600)]
        g = route.build_graph(self.view, self.mem, T.Anchor(START))
        self.assertEqual(g.nodes[OLD].detail.name, "枯枝")

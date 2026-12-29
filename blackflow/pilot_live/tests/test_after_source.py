"""Offline checks for the first route request after clearing a third-floor ideal source."""
import unittest
from unittest.mock import patch

import test_civ_route_guide as guide
from bfpilot import llm_decision, policy_nodes as nodes, route, state, types as T

K = T.NodeKind
SOURCE, PLAYER = (1, 2), (4, 2)
FIGHT, SHOP, HOLE, BOSS = (1, 0), (2, 0), (3, 0), (4, 0)
PACK, SEAT = "一次性喷气背包", "紧急逃生座椅"


class SourceVictory(unittest.TestCase):
    def setUp(self):
        st = self.st = guide.guide.state(floor=3)
        st.run_id, st.step = "fixture", 60
        self.node = T.NodeMemo(SOURCE, "○", K.EMPTY, visited=True, visited_step=50)
        self.mem = st.floors["3"] = T.FloorMemory(
            3, template="test", player_cell=PLAYER, utopia_outline=(*SOURCE, 3),
            nodes={T.cell_key(SOURCE): self.node})
        self.info = dict(active=True, source_cells=[list(SOURCE)], outline=list(self.mem.utopia_outline))
        self.board = st.flags["llm_last_map"] = dict(run_id=st.run_id, floor=3, template="test",
                                                   step=48, utopia=self.info)
        self.formation = st.flags["_battle_formation"] = dict(step=51, names=["机械师"], spent=True)
        self.result = dict(floor=3, step=54, success=True)
        st.battles = [self.result]
        self.hud = T.Hud(floor=3)
        self.view = T.MapView(template="test", template_fit="吻合", template_me=PLAYER,
                              grid=T.GridMap(cells={(0, 0): "★我", (-3, 0): "○"}))

    def cleared(self):
        return state._confirmed_source_victory(self.st, self.view, self.hud)

    def test_victory_is_remembered_when_player_has_moved_on(self):
        self.assertNotEqual(self.view.template_me, SOURCE)
        self.assertFalse(state._source_clear_after_handoff(self.st, self.view, self.hud))
        self.assertTrue(self.cleared())
        state.observe(self.st, T.Page(T.PageKind.MAP, payload=self.view, hud=self.hud), 61)
        self.assertTrue(self.st.flags["utopia_cleared_f3"])
        self.assertFalse(self.cleared())  # No duplicate clear on the next observation.

    def test_unmatched_or_stale_battle_and_ambiguous_coordinates_do_not_count(self):
        for obj, changes in ((self.board, dict(run_id="older")), (self.board, dict(floor=2)),
                             (self.info, dict(source_cells=[list(PLAYER)])),
                             (self.info, dict(source_cells=[list(SOURCE), list(PLAYER)])),
                             (self.info, dict(outline_conflict=True)), (self.formation, dict(step=49)),
                             (self.result, dict(floor=2)), (self.result, dict(success=False)),
                             (self.result, dict(success=None)), (self.result, dict(step=51)),
                             (self.result, dict(step=61))):
            with self.subTest(changes=changes), patch.dict(obj, changes):
                self.assertFalse(self.cleared())
        for obj, attr, value in ((self.node, "visited", False), (self.node, "pending_downgrade", "○"),
                                 (self.node, "kind", K.BATTLE), (self.mem, "utopia_outline", None),
                                 (self.hud, "utopia_present", True), (self.hud, "utopia_unread", True),
                                 (self.view, "marker_missing", True), (self.view, "template_fit", "基本吻合"),
                                 (self.view.grid, "utopia_outline_conflict", True), (self.st, "battles", [])):
            with self.subTest(attr=attr), patch.object(obj, attr, value):
                self.assertFalse(self.cleared())


class AfterSourceRoute(unittest.TestCase):
    def setUp(self):
        st = self.st = guide.guide.state(floor=3, cash=12, ending="I")
        st.difficulty, st.ap = 12, 4
        # 结构性原理 covers the separate MP-CARRY-F3 reserve. There is only one pack.
        st.parts = [T.PartEntry(n, "加工品", uses_left=u)
                    for n, u in ((PACK, 1), (SEAT, 1), ("结构性原理", 2))]
        self.mem = st.floors["3"] = T.FloorMemory(3, player_cell=(0, 0))
        self.ctx = guide.context(st)
        self.ctx.llm_active = self.ctx.require_known_uses = True
        self.ctx.llm_session = {"mode": "agent"}
        self.g = guide.graph({(0, 0): K.PLAYER, FIGHT: K.BATTLE, SHOP: K.EMPTY,
                              HOLE: K.WONDERLAND, BOSS: K.BOSS})
        self.g.nodes[FIGHT].detail = T.NodeDetail(name="本性难移", kind_text="作战")

    def request(self):
        facts = dict(nodes.map_vars(self.ctx, self.g), _hunt_pref=nodes.HuntPref(),
                     hunt_preferred_this_floor=False, ap_low_rule_off=False)
        return nodes.build_request(self.g, T.MapView(), self.ctx, vars=facts)

    def test_compare_one_spare_with_a_confirmed_boss_flight(self):
        self.st.flags["utopia_cleared_f3"] = True
        self.st.parts.remove(self.st.parts[1])
        def cap(req):
            return next(i.max_spend for i in req.items if i.name == "结构性原理")
        req = self.request()
        self.assertEqual(cap(req), 0)
        alt = nodes._model_items(req)
        self.assertEqual(cap(alt), 1)
        self.assertEqual(alt.item_min_value, req.item_min_value)
        self.assertEqual(alt.item_never, req.item_never)
        for obj,key,value in ((self.st.parts[0],"uses_left",None),
                              (self.st.parts[1],"uses_left",1),
                              (self.ctx,"llm_active",False)):
            with patch.object(obj,key,value):
                self.assertEqual(cap(nodes._model_items(self.request())), 0)
        self.st.flags["utopia_cleared_f3"] = False
        self.assertEqual(cap(nodes._model_items(self.request())), 0)

    def test_secret_shop_history_satisfies_the_order_without_a_second_battle(self):
        self.assertIn(FIGHT, self.request().gated[HOLE])
        for kind, visits in (("secret", 0), ("strange", 1), ("secret", 1)):
            with self.subTest(kind=kind, visits=visits):
                self.mem.shops[T.cell_key(SHOP)] = T.ShopMemo(kind, SHOP, visits=visits)
                req = self.request()
                self.assertIn(FIGHT, req.values)
                self.assertEqual(HOLE not in req.gated, kind == "secret" and visits > 0)
                self.assertTrue(next(i.exit_only for i in req.items if i.name == PACK))

    def test_pack_to_hole_and_independent_seat_to_boss_are_replayable(self):
        self.st.flags["utopia_cleared_f3"] = True
        req = self.request()
        self.assertNotIn(HOLE, req.gated)
        self.assertGreaterEqual(req.values[HOLE], req.item_min_value[PACK])
        self.assertIn(FIGHT, req.item_never[PACK])
        self.assertNotIn(HOLE, req.item_never[PACK])
        steps = [(PACK, HOLE, "visit"), (SEAT, BOSS, "exit")]
        paths = llm_decision.candidates(self.g, req, route.plan(self.g, req))
        self.assertIn(steps, [[(l.mode, l.dst, l.purpose) for l in p.legs] for p in paths])
        plan = route.replay(self.g, req, steps)
        self.assertEqual(plan.end, "exit")
        self.assertEqual(plan.item_uses, {PACK: 1, SEAT: 1})

    def test_no_unverified_pack_or_seat_or_already_visited_hole(self):
        self.st.flags["utopia_cleared_f3"] = True
        for obj, key, value in ((self.st.parts[0], "uses_left", None), (self.st.parts[1], "uses_left", None),
                                (self.st, "parts", self.st.parts[:1] + self.st.parts[2:]),
                                (self.st, "parts", self.st.parts[:2]),  # the pack itself is reserved
                                (self.g.nodes[HOLE], "visited", True), (self.ctx, "llm_active", False),
                                (self.st, "target_ending", "II"), (self.st, "squad_name", "多边贸易分队")):
            with self.subTest(key=key, value=value), patch.object(obj, key, value):
                req = self.request()
                self.assertFalse(any(i.name == PACK and i.max_spend != 0 and not i.exit_only for i in req.items))
        with patch.dict(self.ctx.llm_session, mode="local"):
            self.assertTrue(next(i.exit_only for i in self.request().items if i.name == PACK))

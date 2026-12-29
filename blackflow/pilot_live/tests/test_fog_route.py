"""Third-floor fog may hide the battle name even with a verified source ring."""
import unittest
from unittest.mock import patch

import test_civ_route_guide as guide
from bfpilot import llm_decision, policy_nodes as nodes, route, types as T

K = T.NodeKind
SOURCE, OTHER, EXIT = (2, 0), (1, 0), (4, 0)
FLY = "结构性原理"


class FogRoute(unittest.TestCase):
    def setUp(self):
        state = guide.guide.state(floor=3, cash=12)
        state.difficulty, state.ap = 12, 7
        state.life = state.life_max = 8
        state.parts = [T.PartEntry(name, "加工品", uses_left=count)
                       for name, count in [(FLY, 3), ("紧急逃生座椅", 1), ("一次性喷气背包", 1)]]
        state.flags.update(utopia_present_f3=True, utopia_type_f3="弥散虚雾", utopia_policy_f3="改良",
                           utopia_effect_f3="无法揭示已连通的节点信息", squad_band=2)
        self.mem = state.floors["3"] = T.FloorMemory(3, player_cell=(0, 0), utopia_outline=(*SOURCE, 3))
        self.ctx = guide.context(state)
        self.ctx.llm_active = True
        self.ctx.llm_session = {"mode": "agent"}
        self.g = guide.graph({(0, 0): K.PLAYER, OTHER: K.UNKNOWN_OMINOUS, SOURCE: K.UNKNOWN_OMINOUS,
                              (3, 0): K.EMPTY, EXIT: K.BOSS})
        self.g.nodes[SOURCE].detail = T.NodeDetail(name=K.UNKNOWN_OMINOUS.value, kind_text="作战")
        self.view = T.MapView()

    def request(self):
        facts = dict(nodes.map_vars(self.ctx, self.g), _hunt_pref=nodes.HuntPref(),
                     hunt_preferred_this_floor=False, ap_low_rule_off=False)
        return nodes.build_request(self.g, self.view, self.ctx, vars=facts)

    def test_only_verified_source_can_be_flown_to_and_exit_replays(self):
        req = self.request()
        self.assertEqual(req.item_never[FLY], {OTHER})
        self.assertIn(SOURCE, req.item_never["一次性喷气背包"])
        self.assertEqual(next(i.max_spend for i in req.items if i.name == FLY), 1)
        choices = llm_decision.candidates(self.g, req, route.plan(self.g, req))
        path = next(p for p in choices if [(leg.mode, leg.dst) for leg in p.legs]
                    == [(FLY, SOURCE), ("紧急逃生座椅", EXIT)])
        steps = [(leg.mode, leg.dst, leg.purpose) for leg in path.legs]
        self.assertEqual(route.replay(self.g, req, steps).end, "exit")

    def test_fog_exception_requires_verified_unique_unvisited_source(self):
        def blocked():
            self.assertIn(SOURCE, self.request().item_never.get(FLY, set()))
        for flags in ({"utopia_unread_f3": True}, {"utopia_cleared_f3": True},
                      {"utopia_type_f3": "储藏室"}, {"utopia_source_f3": ["1,0", "2,0"]}):
            with self.subTest(flags=flags), patch.dict(self.ctx.state.flags, flags):
                blocked()
        with patch.object(self.view, "grid", T.GridMap(utopia_outline_conflict=True)):
            blocked()
        with patch.object(self.mem, "utopia_outline", None), \
                patch.dict(self.ctx.state.flags, utopia_source_guess_f3=["2,0"]):
            blocked()
        with patch.object(self.g.nodes[SOURCE], "visited", True):
            u = nodes.utopia_info(self.ctx, 3, self.g, self.view)
            self.assertIsNone(nodes._agent_fog_source(self.ctx, self.g, self.view, u, 3, {}, set(), set()))

    def test_no_other_mode_or_squad_and_no_hard_override(self):
        u = nodes.utopia_info(self.ctx, 3, self.g, self.view)
        def eligible(exits=(), forbidden=(), impassable=()):
            return nodes._agent_fog_source(self.ctx, self.g, self.view, u, 3, exits, forbidden, impassable)
        self.assertIsNone(eligible(exits=[SOURCE]))
        self.assertIsNone(eligible(forbidden=[SOURCE]))
        self.assertIsNone(eligible(impassable=[SOURCE]))
        with patch.object(self.ctx, "llm_active", False):
            self.assertIn(SOURCE, self.request().item_never[FLY])
        with patch.object(self.ctx.state, "squad_name", "多边贸易分队"):
            self.assertIsNone(eligible())
        with patch.dict(self.ctx.llm_session, mode="local"):
            self.assertIsNone(eligible())

    def test_improved_policy_still_charges_affected_cells_without_immunity(self):
        self.ctx.state.flags.pop("lifegame_fin", None)
        self.ctx.state.flags["squad_band"] = 0
        req = self.request()
        self.assertNotIn(SOURCE, req.walk_penalty)
        self.assertIn(SOURCE, req.walk_penalty_clear)
        self.assertGreater(req.walk_penalty[EXIT], 0)
        self.assertEqual(req.walk_penalty_note, "源石锭")

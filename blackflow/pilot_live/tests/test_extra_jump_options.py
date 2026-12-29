"""Real policy overlays on synthetic main-floor and pond graphs, without a saved run."""
from dataclasses import replace
import unittest

import test_civ_route_guide as guide
from bfpilot import llm_decision, policy_nodes as nodes, route, types as T

K = T.NodeKind
PACK, PRINCIPLE = nodes.JETPACK, "结构性原理"
PAIR = ((PACK, 1), (PACK, 1))
HOLE, END = (3, 0), (3, 1)


def fixture(floor, parts=PAIR, *, outer=4, agent=True, kind=K.WONDERLAND, ending="I"):
    st = guide.guide.state(floor=floor, cash=30, ending=ending)
    st.ap, st.difficulty = 4, 12
    st.parts = [T.PartEntry(name, "加工品", uses_left=u) for name, u in parts]
    st.floors[str(floor)] = T.FloorMemory(floor, player_cell=(0, 0))
    if floor == 7:
        st.floor_name = "未萌生的摇篮"
        st.floors[str(outer)] = T.FloorMemory(outer)
    ctx = guide.context(st)
    ctx.llm_active = ctx.require_known_uses = agent
    ctx.llm_session = {"mode": "agent"} if agent else {}
    last = {4: K.PATH_EXIT, 5: K.BOSS, 7: K.BATTLE}[floor]
    g = guide.graph({(0, 0): K.PLAYER, (1, 0): K.EMERGENCY_AID, (2, 0): K.SAFE_CORNER,
                     HOLE: kind, END: last})
    facts = dict(nodes.map_vars(ctx, g), _hunt_pref=nodes.HuntPref(),
                 hunt_preferred_this_floor=False, ap_low_rule_off=False)
    req = nodes.build_request(g, T.MapView(), ctx, vars=facts)
    return g, nodes._model_items(req) if agent else req


def plans(g, req):
    return llm_decision.candidates(g, req, route.plan(g, req))


class SpareJumps(unittest.TestCase):
    def test_fourth_floor_ballot_contains_walk_and_spare_pack(self):
        g, req = fixture(4)
        options = plans(g, req)
        self.assertTrue(any(p.legs[0].mode == PACK and p.legs[0].dst == HOLE for p in options))
        self.assertTrue(any(all(l.mode == "walk" for l in p.legs) for p in options))
        self.assertTrue(all(p.item_uses.get(PACK, 0) <= 1 and p.exit == END for p in options))
        self.assertEqual(req.beam, T.PlanRequest.beam)

    def test_final_floor_spare_and_final_hop(self):
        g, req = fixture(5)
        options = plans(g, req)
        self.assertTrue(any(p.legs[0].dst == HOLE and p.item_uses.get(PACK) == 2 for p in options))
        self.assertTrue(all(sum(l.mode == PACK for l in p.legs[:-1]) <= 1 for p in options))
        # The usual island exemption cannot consume the protected boss pack.
        g, req = fixture(5, PAIR[:1])
        options = plans(g, replace(req, region=frozenset({HOLE})))
        self.assertTrue(options)
        self.assertTrue(all(l.purpose == "exit" for p in options for l in p.legs if l.mode == PACK))

    def test_fourth_floor_chair_opens_exits_only_with_a_verified_pack(self):
        chair = "紧急逃生座椅"
        for pack, allow in ((1, True), (None, False), (0, False)):
            g, req = fixture(4, ((PACK, pack), (chair, 1)))
            options = plans(g, req)
            self.assertEqual(any(chair in p.item_uses for p in options), allow)
            self.assertFalse(any(PACK in p.item_uses for p in options))
            self.assertTrue(all(l.purpose == "exit" for p in options for l in p.legs if l.mode == chair))

    def test_pond_respects_main_floor_charges(self):
        for outer, uses, available in ((4, 3, 1), (4, 2, 0), (4, 1, 0), (5, 2, 1)):
            with self.subTest(outer=outer, uses=uses):
                g, req = fixture(7, PAIR + ((PRINCIPLE, uses),), outer=outer, kind=K.NARROW)
                options = plans(g, req)
                self.assertTrue(any(p.legs[0].mode == PACK and p.legs[0].dst == HOLE for p in options))
                self.assertTrue(all(p.end == "black_pond" and p.item_uses.get(PACK, 0) <= 1 for p in options))
                self.assertEqual(max(p.item_uses.get(PRINCIPLE, 0) for p in options), available)

    def test_unread_or_last_copy_cannot_fund_a_detour(self):
        for parts in (PAIR[:1], ((PACK, None), (PACK, 1)), ((PACK, 0), (PACK, 1))):
            g, req = fixture(4, parts)
            self.assertTrue(all(PACK not in p.item_uses for p in plans(g, req)))

    def test_landing_prohibitions_value_cutoff_and_ap_still_apply(self):
        for kind in (K.UNKNOWN_OMINOUS, K.UNREAD, K.UNKNOWN_SECRET, K.EMERGENCY, K.SECRET_SHOP,
                     K.STRANGE_SHOP, K.ENCOUNTER, K.WISH):
            with self.subTest(kind=kind):
                g, req = fixture(4, kind=kind)
                forced = replace(req, values={HOLE: 1000}, gated={}, preferred_after={})
                self.assertFalse(any(l.mode == PACK and l.dst == HOLE for p in plans(g, forced) for l in p.legs))
        g, req = fixture(4)
        for changes in (dict(values={HOLE: 79}), dict(forbidden={HOLE}), dict(no_item_into={HOLE}),
                        dict(gated={HOLE: {(-1, 0)}}), dict(ap=0)):
            self.assertFalse(any(l.mode == PACK and l.dst == HOLE
                                 for p in plans(g, replace(req, **changes)) for l in p.legs))

    def test_entry_bonus_is_counted_before_threshold(self):
        g, req = fixture(4)
        req = replace(req, values={HOLE: 75}, item_entry={HOLE: [("concept", 5, True)]})
        self.assertTrue(any(p.legs[0].mode == PACK and p.legs[0].dst == HOLE for p in plans(g, req)))

    def test_script_and_other_endings_keep_original_caps(self):
        for _, req in (fixture(4, agent=False), fixture(4, ending="IV")):
            self.assertTrue(all(i.max_spend == 0 and i.exit_only for i in req.items))
            self.assertFalse(req.verified_flights)
        _, req = fixture(7, ((PRINCIPLE, 2),), agent=False)
        self.assertEqual(req.items[0].max_spend, 1)

"""Reduced fourth-floor graph from step 1522, including both ways out of the green shop."""
from dataclasses import replace
import unittest

import test_civ_route_guide as guide
from bfpilot import llm_decision, policy_nodes as nodes, route, route_review, types as T

K = T.NodeKind
PACK, CHAIR = nodes.JETPACK, "紧急逃生座椅"
START, EMPTY, RED, SHOP, CAMP, LOOKOUT, END = (4,4), (4,3), (3,3), (3,4), (2,4), (2,3), (1,3)


class PairedJumps(unittest.TestCase):
    def setUp(self):
        st = self.st = guide.guide.state(floor=4, cash=17, ending="I")
        st.ap, st.difficulty, st.life, st.shield = 3, 12, 9, 11
        st.squad = [T.OperatorEntry("塔露拉", promoted=True),
                    T.OperatorEntry("机械师", promoted=True, source="initial")]
        st.parts = [T.PartEntry(n, "加工品", uses_left=1) for n in (CHAIR, PACK)]
        st.parts += [T.PartEntry("多生苔藓", "自然物", value=12), T.PartEntry("涂装黎博利", "概念体")]
        st.floors["4"] = T.FloorMemory(4, player_cell=START)
        self.ctx = guide.context(st)
        self.ctx.llm_active = self.ctx.require_known_uses = True
        self.ctx.llm_session = {"mode": "agent"}
        g = self.g = guide.graph({START: K.PLAYER, EMPTY: K.EMPTY, RED: K.EMERGENCY, SHOP: K.STRANGE_SHOP,
                                  CAMP: K.SETTLEMENT, LOOKOUT: K.LOOKOUT, END: K.DEAD_END})
        g.player, g.anchor = START, T.Anchor(START)
        g.adj = {c: set() for c in g.nodes}
        for a,b in ((START, EMPTY), (EMPTY, RED), (RED, SHOP), (SHOP, CAMP), (RED, LOOKOUT), (LOOKOUT, END)):
            g.adj[a].add(b)
            g.adj[b].add(a)
        g.nodes[EMPTY].passable = g.nodes[EMPTY].visited = True
        for c, stage in ((CAMP, "败叶"), (RED, "长刀寒夜")):
            g.nodes[c].detail = T.NodeDetail(name=stage, kind_text=g.nodes[c].kind.value)

    def request(self, hunt=False):
        facts = dict(nodes.map_vars(self.ctx, self.g), _hunt_pref=nodes.HuntPref(allowed=hunt, preferred=hunt),
                     hunt_preferred_this_floor=hunt, ap_low_rule_off=hunt)
        return nodes._model_items(nodes.build_request(self.g, T.MapView(), self.ctx, vars=facts))

    def test_last_point_and_dog_on_fresh_lookout(self):
        self.st.parts = [T.PartEntry(n, "加工品", uses_left=1) for n in ("报废假肢", CHAIR)]
        self.st.parts += [T.PartEntry("白模狗", "概念体")]
        self.st.ap = 1
        self.g.player, self.g.anchor = RED,T.Anchor(RED)
        self.st.floors["4"].player_cell = RED
        for c in (CAMP, SHOP, RED):
            self.g.nodes[c].visited = self.g.nodes[c].passable = True
        q = self.request()
        legs = [("报废假肢", LOOKOUT, "visit"), ("walk", END, "exit")]
        choices = llm_decision.candidates(self.g, q, route.plan(self.g, q))
        self.assertTrue(any(p.legs[0].mode=="walk" for p in choices))
        pick = next(p for p in choices if p.legs[0].mode=="报废假肢" and p.legs[0].dst==LOOKOUT)
        self.assertEqual([l.ap for l in pick.legs],[0,1])
        self.assertEqual(pick.item_uses, {"报废假肢":1})
        self.assertEqual(route.replay(self.g, q, legs).ap_left, 0)
        self.assertIsNone(route.replay(self.g, replace(q, lookout_refund=False), legs))
        self.assertIsNone(route.replay(self.g, replace(q, ap=0), legs))
        self.g.nodes[LOOKOUT].visited = True
        self.assertIsNone(route.replay(self.g, q, legs))

    def test_both_openers_and_the_shared_reserve(self):
        q = self.request()
        choices = llm_decision.candidates(self.g, q, route.plan(self.g, q))
        flights = {tuple(l.dst for l in p.legs): p for p in choices if p.legs[0].mode == PACK}
        first = flights[CAMP, SHOP, RED, LOOKOUT, END]
        second = flights[RED, SHOP, LOOKOUT, END]
        for p in (first, second):
            self.assertEqual(p.ap_left, 0)
            self.assertEqual(p.item_uses, {PACK: 1})
            self.assertIsNotNone(route.replay(self.g, q, [(l.mode,l.dst,l.purpose) for l in p.legs]))
        self.assertEqual(second.legs[2].path, [RED, LOOKOUT])
        self.assertTrue(any(CHAIR in p.item_uses for p in choices))
        self.assertFalse(any(CHAIR in p.item_uses and PACK in p.item_uses for p in choices))
        self.assertIsNone(route.replay(self.g, q, [(PACK, RED, "visit"), ("walk", SHOP, "visit"),
                                                   ("walk", CAMP, "visit"), (CHAIR, END, "exit")]))
        board = dict(ap=3, nodes=[dict(cell=list(n.cell), kind=n.kind.value,
                                       detail=dict(name=n.detail.name) if n.detail else {}) for n in self.g.nodes.values()])
        choice = llm_decision.describe(self.g, q, first, 1)
        review = route_review.compare(board, [choice], {})["routes"][0]
        self.assertIn("败叶", "".join(review["steps"][0]["checks"]))

    def test_hunt_keeps_the_same_pack_option_and_reserve(self):
        q = self.request(hunt=True)
        self.assertFalse(q.exits)
        self.assertTrue(any(l.mode == PACK for l in route.plan(self.g, q).legs))

    def test_single_pack_survives_the_fallback(self):
        for charge in (None, 0):
            self.st.parts[0].uses_left = charge
            q = self.request()
            fallback = replace(q, items=[replace(i, max_spend=None, exit_only=False) for i in q.items])
            planner = route._Planner(self.g, fallback)
            self.assertFalse(any(planner.item_ok(planner.start_state(), i) for i in range(len(q.items))))

    def test_no_guess_about_blocking(self):
        self.assertNotIn(CAMP, self.request().forbidden)
        mech = self.st.squad[1]
        for changes in (dict(promoted=False), dict(away=True), dict(hired=True), dict(source="support_temp"),
                        dict(source="emergency"), dict(name="另一个重装")):
            self.st.squad[1] = replace(mech, **changes)
            self.assertIn(CAMP, self.request().forbidden)
        self.st.squad[1] = mech
        self.st.life = 7
        self.assertIn(CAMP, self.request().forbidden)
        self.st.life = 9
        self.ctx.llm_active = False
        self.assertIn(CAMP, self.request().forbidden)
        self.ctx.llm_active = True
        self.st.flags["has_heavy_blocker"] = False
        self.assertIn(CAMP, self.request().forbidden)

import unittest

import test_civ_route_guide as guide
from bfpilot import policy_nodes as nodes, types as T

K = T.NodeKind
HERE, SHOP, FAR, END = (0, 3), (1, 3), (7, 4), (6, 4)


class FourthShop(unittest.TestCase):
    def setUp(self):
        st = guide.guide.state(floor=4, cash=11, ending="I")
        st.difficulty, st.ap = 12, 7
        st.parts = [T.PartEntry("种子", "自然物", value=2)]
        self.mem = st.floors["4"] = T.FloorMemory(4, player_cell=HERE)
        self.ctx = guide.context(st)
        self.ctx.llm_active = True
        self.ctx.llm_session = {"mode": "agent"}
        self.g = guide.graph({HERE: K.PLAYER, SHOP: K.SECRET_SHOP, FAR: K.ENCOUNTER, END: K.DEAD_END})
        self.memo = self.mem.nodes["0,3"] = T.NodeMemo(HERE, "★我", K.PLAYER,
            detail=T.NodeDetail(name="不期而遇", kind_text="事件"), visited=True)

    def request(self):
        facts = dict(nodes.map_vars(self.ctx, self.g), _hunt_pref=nodes.HuntPref(),
                     hunt_preferred_this_floor=False, ap_low_rule_off=False)
        return nodes.build_request(self.g, T.MapView(), self.ctx, vars=facts)

    def test_prior_stop_counts_even_when_the_player_covers_it(self):
        req = self.request()
        self.assertIn(SHOP, req.values)
        self.assertNotIn(SHOP, req.gated)
        self.assertNotIn(SHOP, req.forbidden)

    def test_cannot_confuse_scouting_with_visiting(self):
        self.memo.visited = False
        req = self.request()
        self.assertIn(FAR, req.gated[SHOP])
        self.assertNotIn(SHOP, nodes._model_items(req).gated)
        self.assertIn(FAR, req.gated[SHOP])

    def test_no_credit_for_wrong_floor_or_other_event(self):
        self.mem.floor = 3
        self.assertFalse(nodes._fourth_shop_order_met(self.mem))
        self.mem.floor = 4
        self.memo.detail.name = "安全的角落"
        self.assertFalse(nodes._fourth_shop_order_met(self.mem))

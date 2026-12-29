"""Offline decisions for the 21-relic multitrade run."""
import unittest

from bfpilot import macroplan, policy_nodes, policy_shop, route, types as T
from tests.test_v11_vod_jw_xh import ctx_of, _view
from tests.test_v12_vod_hx import run
from tests.test_v12_vod_yy_mz import secret_page, strange_page


class RelicEconomy(unittest.TestCase):
    def test_recollection_ap_belongs_to_encounter(self):
        st = run(floor=4, cash=52, ending="I")
        event, exit_cell = (1, 0), (0, 1)
        view = _view({event: "不期而遇", exit_cell: "险路尽头"}, [((0, 0), event), ((0, 0), exit_cell)])
        graph = route.build_graph(view, None, T.Anchor(player_cell=(0, 0)))
        req = policy_nodes.build_request(graph, view, ctx_of(st))
        self.assertEqual(req.reserve_ap, 0)
        self.assertEqual(req.arrive_ap_min, {event: 3})

    def test_make_space_even_before_squad_is_identified(self):
        st = run(floor=3, cash=13)
        st.squad_name = None
        moss = T.ShopItem("枯苔藓球", price=2, sell=True)
        page = secret_page([moss, moss, T.ShopItem("回声玉米", price=4, sell=True)], floor=3, cash=13, tab="sell")
        st.box_count = 14
        decision = policy_shop.decide_shop(page, ctx_of(st, page))
        self.assertEqual(decision.action.target, "枯苔藓球")
        self.assertIn("腾格", decision.reason)
        st.box_count = 12
        picks = policy_shop.sell_list(page.payload, ctx_of(st, page), page)
        self.assertFalse(any("腾格" in reason for _, reason, _ in picks))

    def test_first_growth_purchase_with_spare_capacity(self):
        st = run(floor=4, cash=30, ending="I")
        page = secret_page([T.ShopItem("多生苔藓", price=12, xy=(900, 250))], floor=4, cash=30)
        page.hud.relic_count = 10
        page.payload.sell_tab_xy = None
        for free, action in [(6, T.ActKind.BUY), (3, T.ActKind.LEAVE)]:
            with self.subTest(free=free):
                st.box_count = st.box_cap - free
                self.assertEqual(policy_shop.decide_shop(page, ctx_of(st, page)).action.kind, action)

    def test_return_when_shelf_price_and_reserve_are_covered(self):
        st = run(floor=5, cash=5, ending="I")
        st.floors["5"] = T.FloorMemory(floor=5, player_cell=(4, 2))
        page = strange_page([T.ShopItem("静谧扩香石", price=12, xy=(510, 465))], floor=5, cash=5)
        page.hud.relic_count = 17
        page.payload.sell_tab_xy = None
        d = policy_shop.decide_shop(page, ctx_of(st, page))
        records = d.memo["flags.shop_left_wanted"]
        needed = records["5|4,2"]["relic_return_costs"]["静谧扩香石"]
        self.assertGreaterEqual(needed, 12)
        st.flags["shop_left_wanted"] = records
        for cash, eligible in [(needed - 1, False), (needed, True), (31, True)]:
            bonus, _ = macroplan.revisit_cash_bonus((4, 2), ctx_of(st), {"floor": 5, "cash": cash})
            self.assertEqual(bonus > 0, eligible)

"""Synthetic emergency hire menus. These tests only change an in-memory fixture."""
from copy import deepcopy
from unittest import TestCase

from bfpilot import agent_actions, safety, state, types as T
from tests.test_c_helpers import ctx
from tests.test_decision_options import page


class HireScroll(TestCase):
    def setUp(self):
        self.c = ctx(T.RunState(mode="fixture", floor=2, ingots=9))
        self.c.llm_session = {"mode": "agent"}
        self.p = page(T.PageKind.HIRE, T.HirePage(
            keeper="佩德洛", left=2, hire_xy=(896, 584), leave_xy=(1223, 582),
            cards=[T.HireCard("焰影苇草", 0, xy=(793, 331)),
                   T.HireCard("郁金香", None, "hidden", xy=(1188, 480))]))

    def menu(self):
        agent_actions.dispatch(self.p, self.c)
        return {d.action.target: d for d in self.c.agent_menu}

    def apply(self, choice):
        self.c.step += 1
        state.apply(self.c.state, choice, T.StepOutcome(self.c.step, "acted"), self.c.step, page=self.p)

    def test_scrolling_clears_selection_and_can_return(self):
        self.assertNotIn("shop_rows_down", self.menu())
        self.apply(self.menu()["焰影苇草"])
        self.assertEqual(self.menu()["雇佣"].action.cost, {"ingots": 0})
        up = self.menu()["shop_rows_up"]
        self.assertTrue(safety.vet(up, self.p, self.c).ok)
        self.apply(up)
        self.assertIsNone(self.c.state.pending)
        self.assertNotIn("雇佣", self.menu())
        self.p.payload.cards.pop()
        back = self.menu()["shop_rows_down"]
        self.assertTrue(safety.vet(back, self.p, self.c).ok)
        self.assertIn("800,300 800,520", back.action.script)
        self.assertNotIn("shop_rows_up", self.menu())
        self.apply(self.menu()["焰影苇草"])
        self.apply(self.menu()["shop_rows_down"])
        self.assertIsNone(self.c.state.pending)
        self.assertNotIn("shop_rows_down", self.menu())
        self.assertNotIn("雇佣", self.menu())

    def test_confirm_requires_same_offer(self):
        self.apply(self.menu()["焰影苇草"])
        self.p.payload.cards[0].xy = (794, 330)
        self.assertIn("焰影苇草", self.menu()["雇佣"].action.label)
        original = deepcopy(self.p)
        for key, change in (("xy", (794, 180)), ("name", "嵯峨"), ("price", 4), ("price_state", "unknown")):
            self.p = deepcopy(original)
            setattr(self.p.payload.cards[0], key, change)
            self.assertNotIn("雇佣", self.menu(), key)
        self.p = deepcopy(original)
        self.p.payload.left = 0
        self.assertNotIn("雇佣", self.menu())
        self.assertNotIn("shop_rows_up", self.menu())

    def test_multiple_pages_and_previous_boolean_flag(self):
        self.c.state.flags["hire_rows_scrolled"] = True
        self.apply(self.menu()["shop_rows_up"])
        self.apply(self.menu()["shop_rows_down"])
        self.apply(self.menu()["shop_rows_down"])
        self.assertNotIn("shop_rows_down", self.menu())

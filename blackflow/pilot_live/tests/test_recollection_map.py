import unittest

from bfpilot import state, types as T


class RecollectionTest(unittest.TestCase):
    def setUp(self):
        self.st = st = T.RunState(floor=4, ap=1, ingots=21, hope=11, relics=["追忆", "药枚"],
                                  stored_tickets=["近卫招募券"])
        self.old = state.ensure_floor(st, 4, 1057)
        self.old.template = "floor-4-01"
        self.old.zoomed_out = True
        st.flags.update(_last_go=dict(floor=4, cell=[6, 4], purpose="exit", kind="险路尽头"),
                        shop_trips={"4|1,3": [[1135, 1145]], "3|1,3": [[680, 692]]},
                        utopia_type_f4="旧", llm_last_map={"floor": 4}, floor_plan={"floor": 4})
        st.counters.update(llm_scan_4_0_3=1, battles_done=10)
        self.banner = T.Page(T.PageKind.TRIVIAL, hud=T.Hud(floor=4, ap=1),
                             payload=T.TrivialPage(T.TrivialKind.FLOOR_TITLE, floor=4))

    def test_reenter_once(self):
        st = self.st
        state.observe(st, self.banner, 1349)
        new = state.cur_floor(st)
        self.assertIsNot(new, self.old)
        self.assertIsNone(st.ap)
        self.assertTrue({"llm_last_map", "floor_plan", "utopia_type_f4", "_last_go"}.isdisjoint(st.flags))
        self.assertEqual(st.flags["shop_trips"], {"3|1,3": [[680, 692]]})
        self.assertEqual(st.counters, {"battles_done": 10})
        self.assertEqual((st.hope, st.ingots, st.stored_tickets), (11, 21, ["近卫招募券"]))
        state.observe(st, self.banner, 1350)
        self.assertIs(new, state.cur_floor(st))

    def test_cave_return_restores_memory(self):
        self.st.floor = 7
        state.observe(self.st, self.banner, 1349)
        self.assertIs(state.cur_floor(self.st), self.old)
        self.assertFalse(self.old.zoomed_out)

    def test_hud_alone_does_not_replace_a_map(self):
        page = T.Page(T.PageKind.MAP, hud=T.Hud(floor=4, ap=8),
                      payload=T.MapView(template_me=(6, 4), template_fit="吻合"))
        self.assertFalse(state._reentry_after_exit(self.st, page))
        page.payload.template_me = (0, 3)
        self.assertTrue(state._reentry_after_exit(self.st, page))
        self.st.relics.clear()
        self.assertFalse(state._reentry_after_exit(self.st, page))

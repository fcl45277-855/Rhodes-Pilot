"""Verify map identity when going F3 → cave → F3, including a recorded cave map."""
from copy import deepcopy
from pathlib import Path
import unittest

from bfpilot import parse, state, types as T


NAMES = {3: "血色空脉", 7: "未萌生的摇篮"}


def title(n, hud=None):
    payload = T.TrivialPage(T.TrivialKind.FLOOR_TITLE, floor=n, floor_name=NAMES[n],
                            text="进入黑潭，触发了换心联结" if n == 7 else "")
    return T.Page(T.PageKind.TRIVIAL, hud=hud, payload=payload)


def board(n, ap):
    return T.Page(T.PageKind.MAP, hud=T.Hud(floor=n, ap=ap, title=NAMES.get(n, "")), payload=T.MapView())


class CaveTransitions(unittest.TestCase):
    def setUp(self):
        st = self.st = T.RunState(floor=3, floor_name=NAMES[3], ap=4, ap_seen_step=10,
                                  squad=[T.OperatorEntry("赤刃明霄陈", promoted=False, away=True)])
        st.flags.update(forward_step_floor=3, forward_step_send="赤刃明霄陈", hunt_ack_f3=True,
                        visited_secret_merchant_f3=True, link_cov_f3=True, utopia_cleared_f3=True)
        st.floors["3"] = T.FloorMemory(
            3, name=NAMES[3], entered_step=1, ap_start=7, player_cell=(5, 0),
            visited_order=[(6, 1), (6, 0), (5, 0)], edges=[((5, 0), (6, 0))],
            nodes={"5,0": T.NodeMemo((5, 0), "误入奇境", T.NodeKind.WONDERLAND, visited=True)},
            shops={"6,1": T.ShopMemo("secret", (6, 1), visits=1, done=True)})
        self.before = deepcopy(st.floors["3"])

    def test_outer_memory_and_first_ap_reads(self):
        st = self.st
        st.flags.update(ap_suspect="4→1", ap_suspect_checked=True, ap_stale=True)
        state.observe(st, title(7), 11)
        self.assertEqual((st.floor, st.ap, st.ap_seen_step), (7, None, None))
        self.assertNotIn("ap_suspect", st.flags)
        self.assertNotIn("ap_suspect_checked", st.flags)
        self.assertEqual((st.flags["wonderland_fog"], st.flags["wonderland_fog_floor"]), ("purple", 3))
        self.assertTrue(st.squad[0].promoted)
        self.assertFalse(st.squad[0].away)
        state.observe(st, board(7, 3), 12)
        self.assertEqual((st.ap, st.ap_seen_step, st.floors["7"].ap_start), (3, 12, 3))
        self.assertNotIn("ap_stale", st.flags)
        state.observe(st, board(7, 1), 13)
        state.observe(st, title(3), 14)
        state.observe(st, board(3, None), 15)
        self.assertEqual((st.floor, st.ap, st.ap_seen_step), (3, None, None))
        state.observe(st, board(3, 0), 16)
        self.assertEqual((st.ap, st.ap_seen_step), (0, 16))
        self.assertEqual(st.floors["3"], self.before)
        for key in ("hunt_ack_f3", "visited_secret_merchant_f3", "link_cov_f3", "utopia_cleared_f3"):
            self.assertTrue(st.flags[key])

    def test_real_cave_map_without_banner_or_floor_number(self):
        st = self.st
        path = Path(__file__).parent / "fixtures_cave_bagua/live_20261203_0483_map.txt"
        page = parse.classify(parse.parse_see(path.read_text(encoding="utf8")))
        self.assertIsNone(page.hud.floor)
        state.observe(st, page, 11)
        self.assertEqual((st.floor, st.floor_name, st.ap, st.ap_seen_step), (7, NAMES[7], 2, 11))
        self.assertEqual(st.floors["3"], self.before)
        self.assertTrue(st.floors["7"].nodes)
        self.assertIsNone(page.hud.floor)
        state.observe(st, board(3, None), 12)
        self.assertEqual((st.floor, st.floor_name, st.ap), (3, NAMES[3], None))

    def test_banner_and_background_do_not_change_floors_twice(self):
        st = self.st
        state.observe(st, title(7, T.Hud(floor=3, title=NAMES[3], ap=4)), 11)
        self.assertEqual((st.floor, st.ap), (7, None))
        state.observe(st, board(7, 2), 12)
        state.observe(st, title(3, T.Hud(title=NAMES[7], ap=2)), 13)
        self.assertEqual((st.floor, st.floor_name, st.ap), (3, NAMES[3], None))

    def test_same_cave_repeated_frames_then_new_instance(self):
        st = self.st
        state.observe(st, title(7), 11)
        state.observe(st, board(7, 3), 12)
        old = st.floors["7"]
        old.visited_order.append((1, 0))
        old.shops["1,0"] = T.ShopMemo("secret", (1, 0), done=True)
        old.scouted = True
        st.flags.update(_floor_frame_7="start", scout_cov_f7=True, utopia_cleared_f7=True,
                        visited_secret_merchant_f7=True, llm_last_map={"floor": 7}, plan_ahead={"floor": 7})
        st.counters.update(llm_scan_7_0_0=1, llm_scan_3_0_0=2)
        state.observe(st, title(7, T.Hud(title=NAMES[3], ap=4)), 13)
        self.assertEqual(st.ap, 3)
        state.observe(st, board(7, 2), 14)
        self.assertIs(st.floors["7"], old)
        self.assertEqual((old.entered_step, old.ap_start, st.ap, old.visited_order), (11, 3, 2, [(1, 0)]))
        self.assertTrue(st.flags["scout_cov_f7"])
        state.observe(st, board(3, 2), 15)
        self.assertNotIn("llm_last_map", st.flags)
        self.assertNotIn("plan_ahead", st.flags)
        state.observe(st, board(4, 8), 16)
        st.flags.update(wonderland_fog_floor=4, wonderland_fog="orange", cave_bagua_reserved=True)
        state.observe(st, board(7, 4), 17)
        new = st.floors["7"]
        self.assertEqual((new.entered_step, new.ap_start, new.visited_order, new.shops), (17, 4, [], {}))
        self.assertFalse(new.scouted)
        for key in ("_floor_frame_7", "scout_cov_f7", "utopia_cleared_f7", "visited_secret_merchant_f7",
                    "llm_last_map", "plan_ahead"):
            self.assertNotIn(key, st.flags)
        self.assertNotIn("llm_scan_7_0_0", st.counters)
        self.assertEqual(st.counters["llm_scan_3_0_0"], 2)
        self.assertTrue(st.flags["cave_bagua_reserved"])
        self.assertEqual((st.flags["wonderland_fog_floor"], st.flags["wonderland_fog"]), (4, "orange"))
        self.assertEqual(st.floors["3"], self.before)

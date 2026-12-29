"""Synthetic screen transitions only, no controller or live reads."""
from collections import Counter
from importlib.util import find_spec
import sys
from types import SimpleNamespace as NS
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from recognition.scripts import arkbattle, arkinfo

with patch.object(sys, "path", list(sys.path)), patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkd, arkflow


def word(x, y, title="酒神", confidence=.99):
    return dict(x=x-25, y=y-11, w=50, h=22, t=title, n=arkd.norm(title), s=confidence)


@skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class PositionGuard(TestCase):
    def test_dubious_shield_seven_cannot_replace_a_verified_one(self):
        read = arkinfo._shield_word
        self.assertIsNone(read([word(272,41,"7",.66)], 0, 0))
        self.assertEqual(read([word(267,43,"01")], 0, 0), "01")
        self.assertEqual(read([word(272,41,"7")], 0, 0), "7")
        self.assertIsNone(read([word(272,41,"1"),word(281,41,"7")], 0, 0))
        self.assertIsNone(read([word(325,39,"4")], 0, 0))

    def test_map_relic_count_keeps_both_digits_and_abstains_on_conflict(self):
        import numpy as np
        frame = np.zeros((720,1280,3), np.uint8)
        frame[660:678,166:180] = 220
        frame[660:678,182:195] = 225
        def count(text):
            return arkinfo._relic_counter(None,frame,178,695,text)
        with patch.object(arkinfo,"_cached_ocr",side_effect=["47","47","47","41"]) as reader:
            self.assertEqual(count("47"),"47")
            reader.assert_not_called()
            self.assertEqual(count("4"),"47")
            self.assertIsNone(count("4"))
        frame[660:678,182:195] = 0
        self.assertEqual(count("4"),"4")

    def setUp(self):
        import numpy as np
        self.img = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.img[181:188, 616:650] = 218
        self.words = [word(35, 99), word(633, 183)]
        self.e = NS(stats=Counter(), cfg={"find_timeout": 3.0}, frame=self.img.copy(), words=None, frozen=None, dry=False,
                    dirty=True, cap=Mock(), ocr=Mock(return_value=self.words))
        self.r = arkd.Runner(self.e)
        self.target = arkd.Target("酒神")
        self.r._guard = self.r._bind_guard((self.img, self.words), "expect 酒神", "tap 633,183")

    def test_transition_reference_is_only_for_one_recent_coordinate_action(self):
        for change in ("none", "dirty", "pixel", "expired", "clock", "battle", "other"):
            with self.subTest(change=change):
                e = self.e
                e.frame = self.img.copy()
                e._previous_ui = (self.img.copy(), self.words)
                e.dirty = change == "dirty"
                e.frame_t = {"expired": 99., "clock": 101.}.get(change, 99.85)
                e.dp_clock = object() if change == "battle" else None
                if change == "pixel":
                    e.frame[37, 153, 2] += 1
                e.cap = Mock(return_value=e.frame)
                e.tap = Mock()
                e.drag = Mock()
                r = arkd.Runner(e)
                r.wait_ready = Mock(return_value=(500., "ready"))
                with patch.object(arkd.time, "time", return_value=100.):
                    if change == "other":
                        r.run("quiet")
                    r.run("quiet; tap 640,600; ready 8")
                    self.assertEqual(e.cap.call_count, int(change != "none"))
                    e.tap.assert_called_once_with(640, 600)
                    r.run("quiet; drag 1100,380 500,380; ready 2")
                    self.assertEqual(e.cap.call_count, 1 + int(change != "none"))
                    e.drag.assert_called_once()
                    self.assertEqual(r.wait_ready.call_count, 2)

    def test_skip_locates_widget_with_one_new_capture(self):
        e = self.e
        e.frame_t, e.dirty = 99., False
        e._previous_ui = (self.img.copy(), self.words)
        e.widget = Mock(return_value=(1210, 44, "SKIP"))
        e.tap = Mock()
        self.r.wait_ready = Mock(return_value=(450., "ready"))
        self.r.run("quiet; skip; ready 1")
        e.cap.assert_called_once()
        e.tap.assert_called_once_with(1210, 44)

    def test_prompt_still_located_on_a_fresh_frame(self):
        e = self.e
        e.frame_t, e.dirty = 99.90, False
        e._previous_ui = (self.img.copy(), self.words)
        e.tap = Mock()
        e.cap.side_effect = lambda: setattr(e, "dirty", False)
        self.r.wait_ready = Mock(return_value=(500., "ready"))
        with patch.object(arkd.time, "time", return_value=100.):
            self.r.run("quiet; expect 酒神; tap 633,183; ready 3")
        e.cap.assert_called_once()
        e.tap.assert_called_once_with(633, 183)

    def test_dialog_fast_path_is_the_final_wait_only(self):
        for name, target, response, box in (
            ("确定这么做", "923,159", "确定这么做？", (1128,169,135,32)),
            ("确认购买", "918,463", "确认购买", (926,475,116,35)),
            ("确认出售", "918,463", "确认出售", (926,475,116,35)),
        ):
            cmds = ["quiet", "expect 标签", "tap " + target, f"wait {name} 3"]
            self.assertEqual(self.r._terminal_dialog(cmds), box)
            self.assertIsNone(self.r._terminal_dialog(cmds + ["tap 985,492"]))
            self.assertIsNone(self.r._terminal_dialog(cmds[1:]))
            self.assertIsNone(self.r._terminal_dialog(["quiet", f"wait {name} 2", "tap " + target, "ready 8"]))
            self.r._dialog_roi = box
            self.r.breathe = Mock()
            self.e.ocr_line = Mock(side_effect=["",response])
            self.e.cap = Mock(return_value=self.img)
            self.assertIn(response, self.r.do_wait([name,"3"]))
            self.assertEqual(self.e.cap.call_count, 2)
            self.e.ocr.assert_not_called()

    def test_dialog_fallback_uses_full_screen_and_does_not_accept_the_wrong_action(self):
        self.e.cap.return_value = self.img
        self.r.breathe = Mock()
        self.r._dialog_roi = (926,475,116,35)
        self.e.ocr_line = Mock(return_value="确认出售")
        self.r.probe = Mock(return_value=(978,491,"确认购买",1))
        self.assertIn("确认购买", self.r.do_wait(["确认购买","3"]))
        self.r.probe.assert_called_once()
        self.assertFalse(self.r.probe.call_args.kwargs["fresh"])
        self.e.ocr_line.side_effect = RuntimeError("unavailable")
        self.assertIn("确认购买", self.r.do_wait(["确认购买","3"]))
        self.assertEqual(self.r.probe.call_count, 2)

    def test_floor_entry_wait_needs_all_live_markers_with_periodic_full_probe(self):
        for case in ("ready","clock","unrelated","no_digit","uncertain","loading","feedback","no_header"):
            with self.subTest(case=case):
                e = self.e
                e.dp_clock = {} if case == "clock" else None
                e._floor_splash = case != "unrelated"
                e.cap = Mock(return_value=self.img)
                e.tap = Mock()
                e.widget = Mock(return_value=case=="loading")
                e.ocr_line = Mock(side_effect=lambda f,roi: {
                    1122:"行动力",350:"" if case=="no_header" else "指挥等级",
                    700:"正在提交反馈" if case=="feedback" else ""}[roi[0]])
                self.r.breathe = Mock()
                self.r.probe = Mock(return_value=(1150,93,"行动力",1))
                digit = None if case=="no_digit" else ("7",case!="uncertain",[])
                with patch.dict(sys.modules, {"arkinfo": arkinfo}), patch.object(arkinfo,"ap_read",return_value=digit):
                    self.assertIn("行动力", self.r.run("quiet; wait 行动力 15"))
                self.assertFalse(e._floor_splash)
                if case=="ready":
                    self.r.probe.assert_not_called()
                    e.cap.assert_called_once()
                else:
                    self.r.probe.assert_called_once()
                    self.assertEqual(e.cap.call_count, 0 if case in ("clock","unrelated") else 3)
                e.tap.assert_not_called()

    def test_unique_card_and_change_in_one_channel(self):
        self.assertEqual(self.r.probe(self.target)[:2], (633, 183))
        self.e.cap.assert_called_once()
        self.e.ocr.assert_not_called()
        self.e.frame[181, 621, 2] ^= 1
        self.assertEqual(self.r.probe(self.target)[:2], (633, 183))
        self.e.ocr.assert_called_once()
        self.e.ocr.return_value = [word(35, 99), word(633, 321)]
        self.assertIsNone(self.r.probe(self.target))
        self.e.ocr.return_value = [word(633, 184), word(638, 190)]
        self.assertIsNone(self.r.probe(self.target))

    def test_separate_controls_and_low_confidence_keep_full_check(self):
        for command in ("tap 633,300", "swipe 633,183 633,400", "tap? 633,183"):
            self.assertIsNone(self.r._bind_guard((self.img, self.words), "expect 酒神", command))
        for title in ("酒神#1", "/酒神/", "酒神|银灰", "酒神+1,2"):
            self.assertIsNone(self.r._bind_guard((self.img, self.words), "expect "+title, "tap 633,183"))
        self.assertIsNone(self.r._bind_guard((self.img, [word(633, 183, confidence=.7)]),
                                            "expect 酒神", "tap 633,183"))

    def test_event_check_uses_current_confirmation_line(self):
        snap = (self.img, [word(1193, 265, "确定这么做？")])
        guard = self.r._bind_guard(snap, "wait 确定这么做 1.5", "tap 1193,316")
        self.assertIsNotNone(guard)
        self.assertIsNone(self.r._bind_guard(snap, "wait 确定这么做 1.5", "tap 1193,472"))

    def test_terminal_dialog_check_fused_only_after_expect(self):
        self.e._previous_ui = (self.img, self.words)
        calls = []
        self.r.step = lambda cmd: calls.append((cmd, self.r._guard is not None))
        self.r.run("quiet; expect 酒神; tap 633,183; wait 确定这么做 3")
        self.assertEqual(calls, [("quiet", False), ("expect 酒神", True),
                                  ("tap 633,183 nowait", False), ("wait 确定这么做 3", False)])
        self.r.run("quiet; expect 酒神; tap 633,183; wait 确定这么做 3; quiet")
        self.assertEqual(calls[-4], ("expect 酒神", False))
        self.assertEqual(calls[-3], ("tap 633,183", False))

    def test_selection_highlight_does_not_need_an_identity_search(self):
        with patch.object(arkbattle, "_forward_scores", side_effect=AssertionError):
            x, y = arkbattle.FORWARD_GRID[0]
            self.img[y-51:y+51, x-51:x+51] = [200, 240, 90]
            self.assertEqual(arkbattle.forward_tiles(None, self.img, selection_only=True),
                             [dict(i=1, x=x, y=y, selected=True)])

    def test_all_visible_map_checks_every_cell_edge_and_exclusion(self):
        cells = [(0, 0), (1, 0)]
        model = dict(zoom=1., edges=[tuple(cells)],
                     nodes=[dict(x=460+i*100, y=330, ij=ij, label="空节点") for i, ij in enumerate(cells)])
        match = dict(tn=cells, te={frozenset(cells)}, tpl=dict(id="a"), origin=(1, 2), sure=True)
        with patch.object(arkflow.arkinfo, "floor_best_of", return_value=match), \
                patch.object(arkflow.arkinfo, "rogue_floor_no", return_value=1) as floor:
            def signature(m=model, words=()):
                return arkflow._small_complete_map(None, words, m)
            self.assertIsNotNone(signature())
            for changes in [dict(zoom=1.5), dict(weak=True), dict(inferred=True),
                            dict(edges=[]), dict(nodes=model["nodes"][:1])]:
                self.assertIsNone(signature(dict(model, **changes)))
            for delta in [dict(inferred=True), dict(badge="resident"), dict(label="居民据点"),
                          dict(label="未知节点"), dict(y=114), dict(ij=(0, 0))]:
                self.assertIsNone(signature(dict(model, nodes=[model["nodes"][0], dict(model["nodes"][1], **delta)])))
            self.assertIsNone(signature(words=[word(1135, 440, "前往")]))
            self.assertIsNone(signature(words=[word(610, 48, "实托邦")]))
            floor.return_value = 3
            self.assertIsNone(signature())
            floor.return_value = 2
            self.assertIsNotNone(signature())
            match["island"] = True
            self.assertIsNone(signature())

    def test_dim_shield_needs_independent_joined_suffix_and_both_crops(self):
        self.e.ocr_line = Mock()
        self.img[31:57, 244:297] = 13
        self.img[46:52, 253:262] = 53
        self.img[37:51, 272:280] = 53
        with patch.object(arkinfo, "_cached_ocr", return_value="8") as line:
            for value in (None, "7", "18"):
                self.assertIsNone(arkinfo._recover_run_shield(self.e, self.img, joined=value))
            self.assertEqual(arkinfo._recover_run_shield(self.e, self.img, joined="8"), "8")
            line.side_effect = ["8", "9"]
            self.assertIsNone(arkinfo._recover_run_shield(self.e, self.img, joined="8"))

    def test_grid_probe_matches_every_original_corner_and_centre_check(self):
        import numpy as np
        rng = np.random.default_rng(975)
        self.img[:] = rng.integers(0, 252, size=self.img.shape, dtype=np.uint8)
        self.img[169:373, 636:811] = 229
        self.img[295:451, 810:923] = 13
        read = arkinfo._exchange_probe(self.img)
        for x in (729., 889.4, 987.5, 1156.6):
            for y in range(220, 477, 17):
                cell = arkinfo._exchange_tile(self.img, x, y)
                self.assertEqual(read(x, y), cell["q"] if cell else None)

    def test_extra_reference_can_turn_a_shortlist_winner_into_a_tie(self):
        import numpy as np
        rng = np.random.default_rng(922)
        roster = {str(i): rng.integers(0, 255, (86, 90, 3), dtype=np.uint8) for i in range(32)}
        tile = roster["3"][:72, :72]
        bounds = np.full((len(roster), 1), .3)
        bounds[3] = 1
        e = NS(roster=roster, fast_ocr=NS(portrait_bounds=lambda *args: bounds))
        with patch.object(arkbattle, "roles_of", return_value={"guard"}):
            before = arkbattle._forward_scores(e, [tile], shortlist=True)[0]
            self.assertEqual([s[1] for s in before], ["3"])
            roster["new"] = roster["3"].copy()
            after = arkbattle._forward_scores(e, [tile], shortlist=True)[0]
            full = arkbattle._forward_scores(NS(roster=roster), [tile])[0]
            self.assertEqual(after, full[:2])
            self.assertLess(after[0][0] - after[1][0], .1)
            # Only a full recomputation can recover a fresh runner-up after
            # both strongest portraits are removed.
            del roster["3"], roster["new"]
            self.assertEqual(arkbattle._forward_scores(e,[tile],shortlist=True),
                             arkbattle._forward_scores(NS(roster=roster), [tile]))

    def test_bounds_recheck_potential_ties_and_fail_closed(self):
        import numpy as np
        rng = np.random.default_rng(191)
        roster = {str(i): rng.integers(0, 255, (86, 90, 3), dtype=np.uint8) for i in range(32)}
        tile = roster["17"][:72, :72]
        roster["8"][:72, :72] = tile.copy()
        bounds = np.full((len(roster), 1), .3)
        bounds[17] = 1
        bounds[8] = 1
        with patch.object(arkbattle, "roles_of", return_value={"guard"}):
            for vals in [bounds, None, bounds*np.nan, np.zeros_like(bounds), bounds[:17], bounds[:, :0]]:
                e = NS(roster=roster, fast_ocr=NS(portrait_bounds=lambda *args: vals))
                short = arkbattle._forward_scores(e, [tile], shortlist=True)[0]
                full = arkbattle._forward_scores(e, [tile])[0]
                self.assertEqual(short[:2], full[:2])
                self.assertEqual({k for s, k in short[:2]}, {"17", "8"})
                if vals is not bounds:
                    self.assertEqual(short, full)

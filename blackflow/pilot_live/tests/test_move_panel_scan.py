"""Offline movement inventory checks with synthetic panel rows."""
from copy import deepcopy
from unittest import TestCase

from bfpilot import parse, policy_nodes as pn, state, types as T


ENGINE, BASE, PACK, PRINCIPLE = "标准引擎", "气垫底座", pn.JETPACK, "结构性原理"
FIRST = [(ENGINE, 2, True, 276), (BASE, 2, False, 415), (PACK, 1, False, 555)]
LAST = [(ENGINE, None, True, 204), (BASE, 2, False, 344), (PACK, 1, False, 484),
        (PRINCIPLE, 1, False, 624)]
WALK = (pn.WALK_ROW, None, True, 275)


class MovementInventory(TestCase):
    def start(self, names=(ENGINE, BASE, PACK, PRINCIPLE, "回声玉米", "涂装黎博利", "涂装佩洛"), **flags):
        parts = [T.PartEntry(n, seen_step=8) for n in names]
        st = T.RunState(run_id="local", floor=4, box_count=len(parts), parts=parts,
                        flags={"box_read_f4": True, "parts_partial": False, **flags})
        self.ctx = T.Ctx(st, T.PilotConfig(), None, None, step=9)
        self.ctx.llm_active = True
        self.hud = T.Hud(floor=4, ap=8, box_count=len(parts))
        page = T.Page(T.PageKind.MAP, payload=T.MapView(), hud=self.hud)
        self.pending = pn.parts_scan(page, self.ctx, 4).pending
        self.assertTrue(self.pending.data["scan"])

    def read(self, rows):
        self.ctx.step += 1
        panel = T.MovePanel(scrollable=True, options=[
            T.MoveOption(n, loaded=loaded, uses_left=uses, xy=(1060, y))
            for n, uses, loaded, y in rows])
        view = T.MapView(move_panel=panel)
        page = T.Page(T.PageKind.MAP, payload=view, hud=self.hud)
        page.actions = parse.build_actions(page)
        state._absorb_move_panel(self.ctx.state, view)
        before = deepcopy(self.pending)
        d = pn.move_mode_panel(page, view, self.ctx, self.pending)
        self.assertEqual(self.pending, before)
        self.pending = d.pending
        return d

    def test_first_loaded_engine_survives_clipped_last_page(self):
        self.start()
        self.assertEqual(self.read(FIRST).action.target, "move_panel_down")
        self.assertEqual(self.read(LAST).action.target, "move_panel_up")
        self.assertEqual(self.pending.data["scan_scrolls"], 1)
        self.assertEqual([p.uses_left for p in self.ctx.state.parts[:4]], [2, 2, 1, 1])
        top = [(pn.WALK_ROW, None, False, 275), (ENGINE, 2, True, 416), (BASE, 2, False, 556)]
        self.assertEqual(self.read(top).action.kind, T.ActKind.SET_MOVE_MODE)
        d = self.read([WALK, (ENGINE, 2, False, 416)])
        self.assertEqual(d.action.kind, T.ActKind.CLOSE_PANEL)
        self.assertEqual(d.action.xy, (40, 420))
        self.assertEqual(d.pending.data["stage"], "closing")

    def test_complete_first_page_needs_no_swipe(self):
        self.start((ENGINE, BASE, "回声玉米"))
        d = self.read([WALK, (ENGINE, 2, False, 415), (BASE, 2, False, 555)])
        self.assertEqual(d.action.kind, T.ActKind.CLOSE_PANEL)

    def test_repeated_single_row_cannot_prove_duplicate_packs(self):
        self.start((PACK, PACK))
        for y in (415, 204):
            self.assertEqual(self.read([WALK, (PACK, 1, False, y)]).action.target, "move_panel_down")
        d = self.read([WALK, (PACK, 1, False, 415), (PACK, 1, False, 555)])
        self.assertEqual(d.action.kind, T.ActKind.CLOSE_PANEL)

    def test_partial_or_stale_inventory_still_scrolls(self):
        for why in ("partial", "unsure", "stale", "unknown", "count", "floor"):
            with self.subTest(why=why):
                self.start((ENGINE, "未知零件" if why == "unknown" else "回声玉米"),
                           parts_partial=why == "partial", inv_unsure=why == "unsure")
                if why == "stale":
                    self.ctx.state.parts[0].seen_step = 3
                if why == "count":
                    self.hud.box_count += 1
                if why == "floor":
                    self.hud.floor = 5
                d = self.read([WALK, (ENGINE, 2, False, 415)])
                self.assertEqual(d.action.target, "move_panel_down")

    def test_missing_or_implausible_uses_cannot_reuse_an_older_observation(self):
        for uses, y in ((None, 415), (0, 415), (4, 415), (2, 150)):
            with self.subTest(uses=uses, y=y):
                self.start((ENGINE,))
                self.ctx.state.parts[0].uses_left = 2
                d = self.read([WALK, (ENGINE, uses, False, y)])
                self.assertEqual(d.action.target, "move_panel_down")

    def test_conflicting_readings_disable_shortcut_for_remaining_scan(self):
        self.start()
        self.assertEqual(self.read(FIRST).action.target, "move_panel_down")
        conflict = [(ENGINE, 1, True, 204), *LAST[1:]]
        for _ in range(2):
            self.assertEqual(self.read(conflict).action.target, "move_panel_down")
        self.assertEqual(self.read(conflict).action.target, "move_panel_up")

    def test_two_loaded_rows_still_require_recheck_then_stop(self):
        self.start((ENGINE,))
        conflict = [WALK, (ENGINE, 2, True, 415)]
        self.assertEqual(self.read(conflict).action.target, "move_panel_up")
        self.assertEqual(self.read(conflict).kind, T.DecisionKind.STOP)

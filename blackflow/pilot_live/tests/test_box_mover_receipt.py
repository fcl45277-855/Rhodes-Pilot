"""Offline coverage for reading every mover while counting the box."""
from types import SimpleNamespace as NS
from unittest import TestCase

from bfpilot import engine, parse, policy_nodes as pn, state, types as T


BOX = ("parts 5件 (零件箱写 5/10 ✓) [1898ms]: 坎诺特的触须(估价1) | 标准引擎(估价1) | "
       "坎诺特特快(估价1) | 种子×2(估价2)\n  每件3次\n")
STARS = "坎诺特的触须=2 | 标准引擎=1 | 坎诺特特快=1"


class BoxMoverReceipt(TestCase):
    def count(self, stars=STARS, *, box=BOX, old=(), appraisal=7):
        hud = T.Hud(floor=2, ap=4, box_count=5, box_cap=10, appraisal=appraisal)
        self.page = T.Page(T.PageKind.MAP, payload=T.MapView(), hud=hud)
        self.st = T.RunState(run_id="local", floor=2, step=20, flags=dict(box_read_f2=True),
                             parts=[T.PartEntry(n, uses_left=u) for n,u in old])
        text = box + (f"  移动件余次: {stars}\n" if stars is not None else "") + "  已收起, 回到原页面"
        engine._absorb_parts(NS(state=self.st, last_page=self.page), NS(text=text))
        self.st.step = 21
        self.ctx = T.Ctx(self.st, T.PilotConfig(), None, None, step=22)
        self.ctx.llm_active = self.ctx.require_known_uses = True
        return pn.parts_scan(self.page, self.ctx, 2)

    def panel(self, result, *, gesture="quiet; tap 1235,162; ready 3", first=2):
        self.st.decisions.append(T.DecisionRecord(22, "", "map", "act", script=gesture, outcome="ok"))
        self.st.step, self.ctx.step = 22, 23
        panel = T.MovePanel(scrollable=True, options=[
            T.MoveOption(pn.WALK_ROW, loaded=True, xy=(1060,275)),
            T.MoveOption("坎诺特的触须", uses_left=first, xy=(1060,416)),
            T.MoveOption("标准引擎", uses_left=1, xy=(1060,555))])
        v = T.MapView(move_panel=panel)
        pg = T.Page(T.PageKind.MAP, payload=v, hud=self.page.hud)
        pg.actions = parse.build_actions(pg)
        state._absorb_move_panel(self.st, v)
        return pn.move_mode_panel(pg, v, self.ctx, result.pending)

    def test_full_box_needs_no_panel_and_does_not_assign_capacity(self):
        self.assertIsNone(self.count())
        self.assertEqual([p.uses_left for p in self.st.parts], [2,1,1,None,None])
        self.assertEqual([p.name for p in self.st.parts[3:]], ["种子", "种子"])
        self.assertEqual(pn.carried_items(self.ctx),
                         [("坎诺特的触须",2), ("标准引擎",1), ("坎诺特特快",1)])
        self.assertIsNone(self.st.loaded_item)

    def test_all_duplicate_copies_required(self):
        box = BOX.replace("坎诺特的触须(估价1) | 标准引擎", "标准引擎×2")
        stars = "标准引擎=1 | 标准引擎=3 | 坎诺特特快=1"
        self.assertIsNone(self.count(stars, box=box, old=[("标准引擎",3)]))
        self.assertEqual([p.uses_left for p in self.st.parts[:2]], [3,1])
        for readings in (stars.replace("=3", "=?"), stars.replace("标准引擎=3 | ", ""),
                         stars + " | 标准引擎=1", stars.replace("=3","=4")):
            with self.subTest(readings=readings):
                self.assertEqual(self.count(readings, box=box).action.kind, T.ActKind.OPEN_MOVE_PANEL)
                self.assertEqual([p.uses_left for p in self.st.parts[:2]], [None,None])

    def test_legacy_capacity_and_conflicts_do_not_fill_a_gap(self):
        for stars in (None, STARS.replace("标准引擎=1", "标准引擎=0"),
                      STARS.replace("标准引擎=1", "标准引擎=?"), STARS + "\n  移动件余次: " + STARS,
                      STARS.replace("标准引擎", "结构性原理")):
            with self.subTest(stars=stars):
                self.assertEqual(self.count(stars).action.kind, T.ActKind.OPEN_MOVE_PANEL)
                self.assertIsNone(self.st.parts[1].uses_left)
        self.assertEqual(self.count(old=[("标准引擎",2)]).action.kind, T.ActKind.OPEN_MOVE_PANEL)
        self.assertIsNone(self.st.parts[1].uses_left)
        self.assertIsNone(self.st.loaded_verified_step)

    def test_mismatched_header_or_appraisal_cannot_grant_uses(self):
        for args in (dict(box=BOX.replace("5/10","4/10")), dict(appraisal=9),
                     dict(box=BOX.replace("5/10 ✓", "5/10 ✗")), dict(appraisal=None),
                     dict(box=BOX.replace(" (零件箱写 5/10 ✓)", ""))):
            with self.subTest(**args):
                self.count(**args)
                self.assertFalse(any(p.uses_left for p in self.st.parts))

    def test_first_panel_fills_only_the_gap_from_this_box(self):
        stars = STARS.replace("标准引擎=1","标准引擎=?")
        self.assertEqual(self.panel(self.count(stars)).action.kind, T.ActKind.CLOSE_PANEL)
        self.assertEqual(self.st.parts[1].uses_left, 1)
        self.assertEqual(self.panel(self.count(stars), gesture="quiet; ready 2").action.kind,
                         T.ActKind.SCROLL)
        self.assertEqual(self.panel(self.count(stars), first=None).action.kind, T.ActKind.SCROLL)
        for change in ("run", "floor", "step", "appraisal", "unsure", "recheck"):
            with self.subTest(change=change):
                result = self.count(stars)
                if change == "run":
                    self.st.run_id = "other"
                elif change == "floor":
                    self.page.hud.floor = 3
                elif change == "step":
                    self.st.parts[2].seen_step = 18
                elif change == "appraisal":
                    self.page.hud.appraisal = 8
                else:
                    self.st.flags["inv_unsure" if change == "unsure" else "parts_recheck_f2"] = True
                self.assertEqual(self.panel(result).action.kind, T.ActKind.SCROLL)

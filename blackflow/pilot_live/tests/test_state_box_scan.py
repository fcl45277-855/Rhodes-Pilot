"""A complete parts list must be established by the current inspection."""
from collections import Counter
from pathlib import Path
import unittest

from bfpilot import inventory, parse, state, types as T


def view(count, *names, cap=12, more=True):
    slots = [T.PartSlot(n, xy=(410 + i // 3 * 410, 265 + i % 3 * 160)) for i, n in enumerate(names)]
    return T.Page(T.PageKind.PARTS_BOX, payload=T.PartsBoxPage(
        count=count, cap=cap, slots=slots, more_right=more))


class BoxScanTest(unittest.TestCase):
    def setUp(self):
        self.st = T.RunState(floor=2)
        inventory.mark_unsure(self.st, "待清点", 1)

    def read(self, step, page, complete):
        notes = state.observe(self.st, page, step)
        self.assertFalse(any("state.observe error" in x for x in notes), notes)
        self.assertEqual(self.st.flags["parts_partial"], not complete, notes)
        self.assertEqual(inventory.UNSURE in self.st.flags, not complete, notes)
        return Counter(p.name for p in self.st.parts)

    def test_three_views_survive_state_round_trip_and_repeated_last_page(self):
        self.st.parts = [T.PartEntry("陈旧条目"), T.PartEntry(inventory.UNKNOWN_PART),
                         T.PartEntry("标准引擎", uses_left=2)]
        self.read(2, view(5, "标准引擎", "种子"), False)
        self.st = T.from_jsonable(T.RunState, T.to_jsonable(self.st))
        self.read(3, view(5, "种子", "回声玉米", "板藤"), False)
        last = view(5, "板藤", "恋心草")
        expected = Counter(["标准引擎", "种子", "回声玉米", "板藤", "恋心草"])
        self.assertEqual(self.read(4, last, True), expected)
        self.assertEqual(self.read(5, last, True), expected)
        self.assertEqual(next(p.uses_left for p in self.st.parts if p.name == "标准引擎"), 2)

    def test_repeating_a_page_does_not_invent_extra_copies(self):
        first = view(4, "种子", "板藤")
        self.read(2, first, False)
        self.read(3, first, False)
        self.assertEqual(self.read(4, view(4, "种子", "恋心草"), False)["种子"], 1)
        self.assertEqual(self.read(5, view(4, "种子", "种子"), True)["种子"], 2)

    def test_two_confirmed_copies_survive_an_overlap_showing_only_one(self):
        self.read(2, view(4, "种子", "种子", "板藤"), False)
        parts = self.read(3, view(4, "种子", "回声玉米", more=False), True)
        self.assertEqual(parts, Counter(["种子", "种子", "板藤", "回声玉米"]))

    def test_a_stale_ledger_or_unread_name_cannot_close_the_gap(self):
        self.st.parts = [T.PartEntry("板藤", seen_step=1)]
        self.read(2, view(2, "种子", more=False), False)
        self.read(3, view(2, "种子", inventory.UNKNOWN_PART, more=False), False)
        self.read(4, view(2, "种子", "?", more=False), False)
        self.read(5, view(None, "种子", "板藤", more=False), False)
        self.read(6, view(2, "种子", "板藤", more=False), True)

    def test_different_counts_or_a_change_of_scene_break_the_scan(self):
        self.read(2, view(3, "种子", "板藤"), False)
        self.read(3, view(4, "恋心草", "标准引擎"), False)
        state.observe(self.st, T.Page(T.PageKind.UNKNOWN), 4)
        self.read(5, view(4, "种子", "板藤"), False)
        self.read(7, view(4, "恋心草", "标准引擎"), False)
        self.read(8, view(4, "种子", "板藤", cap=14), False)
        self.st.floor = 3
        self.read(9, view(4, "恋心草", "标准引擎", cap=14), False)

    def test_ocr_duplicates_and_cropped_names_are_ambiguous(self):
        p = view(2, "种子", "种子", more=False)
        p.payload.slots[1].xy = p.payload.slots[0].xy
        self.read(2, p, False)
        self.read(3, view(2, "标准"), False)
        self.read(4, view(2, "标准引擎"), False)

    def test_hud_conflict_or_new_uncertainty_invalidates_earlier_views(self):
        self.read(2, view(3, "种子"), False)
        inventory.mark_unsure(self.st, "新变化", 2)
        self.read(3, view(3, "板藤", "标准引擎"), False)
        p = view(3, "种子", "板藤", "标准引擎")
        p.hud = T.Hud(box_count=4, box_cap=12)
        self.read(4, p, False)
        self.read(5, view(3, "种子"), False)

    def test_a_recent_ledger_entry_is_not_a_verified_slot(self):
        self.st.parts = [T.PartEntry("板藤", seen_step=2)]
        self.read(2, view(3, "种子"), False)
        self.read(3, view(3, "标准引擎"), False)
        self.read(4, view(3, "板藤"), True)

    def test_explicit_zero_replaces_old_entries(self):
        self.st.parts = [T.PartEntry(inventory.UNKNOWN_PART)]
        self.assertEqual(self.read(2, view(0, more=False), True), Counter())

    def test_recording_has_a_swipe_hint_despite_five_of_five_visible(self):
        source = Path(__file__).with_name("fixtures_plank_appraisal") / "BV1hqn36uEQY_1236.txt"
        p = parse.classify(parse.parse_see(source.read_text(encoding="utf8")))
        self.assertTrue(p.payload.more_right)
        self.assertEqual(self.read(2, p, True), Counter({"标准引擎": 1, "恋心草": 1, "种子": 3}))

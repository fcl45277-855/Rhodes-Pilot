"""A box read knows quantities and appraisal, not mover durability. No emulator required."""
from types import SimpleNamespace as NS
from unittest import TestCase

from bfpilot import agent_actions, appraisal, engine, inventory, parse, policy_nodes as pn, state, types as T


ENGINE = "标准引擎"
# Reduced box output from step 1125. The second engine was acquired at 1107.
BOX = ("parts 9件 (零件箱写 9/11 ✓) [13009ms]: 标准引擎×2(估价1) | 气垫底座(估价1) | "
       "结构性原理(估价1) | 一次性喷气背包(估价1) | 种子(估价2) | 回声玉米(估价31) | "
       "涂装黎博利(估价1) | 涂装佩洛\n"
       "  能装载来移动的加工品(规划路线用): 标准引擎×2(可去: 相邻8格内的任意节点, 每件3次)")
WALK = "徒步跋涉(装载中): 正常步行 → tap 1060,275"


def engine_row(y, remaining=None, loaded=False):
    how = "(装载中)" if loaded else ""
    if remaining is not None:
        how += f" 剩余{remaining}次"
    return f"标准引擎{how}: 装载后能够移动至相邻8格内任意节点(可移动3次) → tap 1060,{y}"


def panel(*rows, scroll=True):
    row_text = " | ".join(rows) + (" | 列表能上下滑" if scroll else "")
    mp = parse.parse_move_panel("选择移动方式面板: " + row_text)
    page = T.Page(T.PageKind.MAP, payload=T.MapView(move_panel=mp), hud=T.Hud(floor=4, ap=7, box_count=9))
    page.actions = parse.build_actions(page)
    return page


class DuplicateMovers(TestCase):
    def setUp(self):
        self.st = T.RunState(floor=4, step=1124, box_count=9, box_cap=11,
                             flags={"parts_scan_f4": True, "box_read_f4": True},
                             parts=[T.PartEntry(name, uses_left=left) for name, left in (
                                 (ENGINE, 2), ("气垫底座", 2), ("一次性喷气背包", 1), ("结构性原理", 1))])
        self.page = T.Page(T.PageKind.MAP, payload=T.MapView(),
                           hud=T.Hud(floor=4, ap=7, box_count=9, box_cap=11, appraisal=40))
        engine._absorb_parts(NS(state=self.st, last_page=self.page), NS(text=BOX))
        self.ctx = T.Ctx(self.st, T.PilotConfig(), None, None, step=1128, dry_run=True)
        self.ctx.llm_active = self.ctx.require_known_uses = True

    def remaining(self):
        return [p.uses_left for p in self.st.parts if p.name == ENGINE]

    def test_new_box_supersedes_old_floor_scan_only_once(self):
        self.assertEqual(self.remaining(), [2, None])
        self.assertIn(ENGINE, pn.ambiguous_movers(self.ctx))
        scan = pn.parts_scan(self.page, self.ctx, 4)
        self.assertEqual(scan.action.kind, T.ActKind.OPEN_MOVE_PANEL)
        self.assertEqual(scan.pending.data["scan_box_step"], 1125)
        state.apply_memo(self.st, scan.memo, 1128)
        self.assertIsNone(pn.parts_scan(self.page, self.ctx, 4))
        self.assertEqual(self.remaining(), [2, None])
        self.st.step, self.ctx.step = 1140, 1142
        engine._absorb_parts(NS(state=self.st, last_page=self.page), NS(text=BOX))
        self.assertEqual(pn.parts_scan(self.page, self.ctx, 4).pending.data["scan_box_step"], 1141)

    def test_two_distinct_visible_rows_and_a_clipped_next_page(self):
        scan = pn.parts_scan(self.page, self.ctx, 4)
        # Synthetic second copy has one remaining use, deliberately not its design capacity.
        first = panel(WALK, engine_row(415, 2), engine_row(555, 1))
        state._absorb_move_panel(self.st, first.payload)
        d = pn.move_mode_panel(first, first.payload, self.ctx, scan.pending)
        self.assertEqual(d.action.target, "move_panel_down")
        self.assertEqual(self.remaining(), [2, 1])
        last = panel(engine_row(204), "气垫底座 剩余2次: 效果 → tap 1060,344",
                     "一次性喷气背包 剩余1次: 效果 → tap 1060,484", "结构性原理 剩余1次: 效果 → tap 1060,624")
        state._absorb_move_panel(self.st, last.payload)
        d = pn.move_mode_panel(last, last.payload, self.ctx, d.pending)
        self.assertEqual(d.action.target, "move_panel_up")
        self.assertEqual(d.pending.data["scan_seen"][ENGINE], [1, 2])
        self.assertEqual(self.remaining(), [2, 1])
        self.assertNotIn(ENGINE, pn.ambiguous_movers(self.ctx))
        self.assertEqual([left for n, left in pn.carried_items(self.ctx) if n == ENGINE], [2, 1])

    def test_scroll_overlap_and_bad_readings_do_not_inflate_budget(self):
        for rows in ((engine_row(204), engine_row(344, 2)), (engine_row(405, 2),),
                     (engine_row(405, 1),), (engine_row(405, 2), engine_row(405, 2)),
                     (engine_row(405, 2), engine_row(545, 4)), (engine_row(145, 3),)):
            with self.subTest(rows=rows):
                state._absorb_move_panel(self.st, panel(*rows).payload)
                self.assertEqual(self.remaining(), [2, None])
                self.assertIn(ENGINE, pn.ambiguous_movers(self.ctx))
        self.assertIsNone(appraisal.panel_uses(panel(engine_row(415)).payload.move_panel.options[0]))
        state._absorb_move_panel(self.st, panel(engine_row(415, 2), engine_row(555, 2)).payload)
        self.assertEqual(self.remaining(), [2, 2])

    def test_verified_second_copy_is_debited_not_the_first(self):
        page = panel(engine_row(415, 2), engine_row(555, 1, loaded=True))
        state._absorb_move_panel(self.st, page.payload)
        pending = T.Pending("move_mode", target=ENGINE, data={"want": ENGINE, "stage": "set"}, ttl=8)
        d = pn.move_mode_panel(page, page.payload, self.ctx, pending)
        self.assertEqual(d.pending.data["loaded_uses"], 1)
        self.page.hud.move_mode = "item"
        self.page.hud.loaded_uses = 1
        memo = pn.move_mode_closed(self.page, self.page.payload, self.ctx, d.pending)
        state.apply_memo(self.st, memo, self.ctx.step)
        state._item_used(self.st, ENGINE)
        self.assertEqual(self.remaining(), [2])
        self.assertNotIn("_loaded_mover", self.st.flags)

    def test_unverified_use_never_assumes_unused_capacity(self):
        state._item_used(self.st, ENGINE)
        self.assertEqual(self.remaining(), [None, None])
        self.assertTrue(self.st.flags.get("parts_recheck_f4"))
        self.assertFalse(self.st.flags["parts_scan_f4"])

    def test_clipped_duplicate_is_not_offered_as_an_alternative(self):
        state._absorb_move_panel(self.st, panel(engine_row(415, 2), engine_row(555, 1)).payload)
        p = panel(engine_row(204), engine_row(344, 1), "气垫底座 剩余2次: 效果 → tap 1060,484")
        pending = T.Pending("move_mode", target=ENGINE, data={"want": ENGINE, "stage": "open"}, ttl=8)
        load = pn.move_mode_panel(p, p.payload, self.ctx, pending)
        self.assertEqual(load.action.xy, (1060, 344))
        alts = agent_actions.alternatives(p, self.ctx, load)
        self.assertNotIn((1060, 204), [d.action.xy for d in alts])
        self.assertIn((1060, 484), [d.action.xy for d in alts])


class RandomLoss(TestCase):
    """1295 愈创之心 took two items. Only 1302 identified the surviving engine."""
    BOX7 = ("parts 7件 (零件箱写 7/11 ✓) [3674ms]: 标准引擎(估价1) | 气垫底座(估价1) | "
            "一次性喷气背包(估价1) | 血橙(估价12) | 白模鱼(估价1) | 涂装黎博利(估价1) | 涂装佩洛(估价1)\n"
            "  能装载来移动的加工品(规划路线用): 标准引擎(可去: 相邻8格内的任意节点, 每件3次)")

    def setUp(self):
        self.st = T.RunState(floor=4, step=1299, box_count=7, box_cap=11, parts=[
            T.PartEntry(n, uses_left=u, value=12 if n == "血橙" else 1) for n, u in (
                (ENGINE, 2), (ENGINE, 3), ("气垫底座", 2), ("结构性原理", 1), ("一次性喷气背包", 1),
                ("血橙", None), ("白模鱼", None), ("涂装黎博利", None), ("涂装佩洛", None))],
            flags={"parts_scan_f4": True, "box_read_f4": True, "mover_scan_f4": [1288, []]})
        self.page = T.Page(T.PageKind.MAP, payload=T.MapView(),
                           hud=T.Hud(floor=4, ap=2, box_count=7, box_cap=11, appraisal=18))
        self.ctx = T.Ctx(self.st, T.PilotConfig(), {}, None, step=1301, dry_run=True)
        self.ctx.llm_active = self.ctx.require_known_uses = True

    def scan(self):
        return pn.parts_scan(self.page, self.ctx, 4)

    def read_box(self):
        engine._absorb_parts(NS(state=self.st, last_page=self.page), NS(text=self.BOX7))

    def test_1300_random_loss_requires_1302_panel_before_route(self):
        self.read_box()
        self.assertEqual([p.uses_left for p in self.st.parts[:3]], [None, 2, 1])
        self.assertTrue(self.st.flags["part_receipt"]["verified"])
        self.assertNotIn(ENGINE, dict(pn.carried_items(self.ctx)))
        scan = self.scan()
        self.assertEqual(scan.action.kind, T.ActKind.OPEN_MOVE_PANEL)
        self.assertEqual(scan.pending.data["scan_box_step"], 1300)
        state.apply_memo(self.st, scan.memo, self.ctx.step)
        self.assertIsNone(self.scan())
        state._absorb_move_panel(self.st, panel(WALK, engine_row(417, 3),
                                            "气垫底座 剩余2次: 效果 → tap 1060,556").payload)
        self.assertEqual(dict(pn.carried_items(self.ctx))[ENGINE], 3)
        self.assertIsNone(self.scan())

    def test_unknown_copy_cannot_borrow_a_sibling_count_in_either_order(self):
        for pair in ((None, 2), (2, None), (3, 1)):
            with self.subTest(pair=pair):
                self.setUp()
                self.st.parts[0].uses_left, self.st.parts[1].uses_left = pair
                self.read_box()
                self.assertIsNone(self.st.parts[0].uses_left)
                self.assertEqual(self.scan().action.kind, T.ActKind.OPEN_MOVE_PANEL)

    def test_equal_charges_survive_without_a_scan(self):
        self.st.parts[1].uses_left = 2
        self.read_box()
        self.assertEqual(self.st.parts[0].uses_left, 2)
        self.assertIsNone(self.scan())

    def test_disappearing_copy_invalidates_loaded_proof(self):
        self.st.loaded_item = ENGINE
        self.st.loaded_verified_step = 1280
        self.st.flags["_loaded_mover"] = dict(step=1280, name=ENGINE, uses=2)
        self.read_box()
        self.assertIsNone(self.st.loaded_verified_step)
        self.assertNotIn("_loaded_mover", self.st.flags)

    def test_unidentified_shop_removal_reopens_panel_once(self):
        for source in ("complete", "trade"):
            with self.subTest(source=source):
                self.setUp()
                self.st.parts.pop(3)  # 8 before this sale
                if source == "complete":
                    shop = NS(tab="sell", items=[NS(name=p.name, sell=True) for p in self.st.parts[1:]])
                    inventory.replace_from_sell_tab(self.st, shop, 1300)
                else:
                    inventory.apply_trade(self.st, {"id": "sale", "op": "sell", "name": ENGINE}, 1300)
                self.assertIsNone(self.st.parts[0].uses_left)
                scan = self.scan()
                self.assertEqual(scan.action.kind, T.ActKind.OPEN_MOVE_PANEL)
                state.apply_memo(self.st, scan.memo, self.ctx.step)
                self.assertIsNone(self.scan())


class PartialBox(TestCase):
    """1321 receipt, 1345 acquisition, 1348 duplicated slot, 1357 cropped box."""
    SIX = ("parts 6件 (零件箱写 6/11 ✓) [3808ms]: 标准引擎(估价1) | 气垫底座(估价1) | "
           "一次性喷气背包(估价1) | 血橙(估价14) | 涂装黎博利(估价1) | 涂装佩洛(估价1)")
    EIGHT = ("parts 8件 (零件箱写 7/11, 数目对不上: 再查) [3117ms]: 报废假肢(估价1) | "
             "标准引擎×2(估价1) | 气垫底座(估价1) | 一次性喷气背包(估价1) | 血橙(估价) | "
             "涂装黎博利(估价1) | 涂装佩洛(估价1)")
    FIVE = ("parts 5件 [1828ms]: 报废假肢(估价1) | 标准引擎(估价1) | 气垫底座(估价1) | "
            "血橙(估价) | 涂装黎博利(估价1)")

    def setUp(self):
        self.st = T.RunState(floor=4, step=1320, box_count=6, box_cap=11,
                             flags={"box_read_f4": True, "parts_scan_f4": True})
        self.ctx = T.Ctx(self.st, T.PilotConfig(), {}, None, step=1345, dry_run=True)
        self.ctx.llm_active = self.ctx.require_known_uses = True
        self.page = T.Page(T.PageKind.MAP, payload=T.MapView(),
                           hud=T.Hud(floor=4, ap=1, box_count=6, box_cap=11, appraisal=19))
        self.read(self.SIX)
        for p, left in zip(self.st.parts, (2, 2, 1)):
            p.uses_left = left
        self.st.flags["appraisal_hud"] = 21
        self.st.step = 1344

    def read(self, text):
        engine._absorb_parts(NS(state=self.st, last_page=self.page), NS(text=text))

    def reward(self, name="报废假肢"):
        page = parse.classify(T.SeeDump(scene="unknown", info=[
            f"获得加工品: {name} — 装载后能够移动至相邻8格内任意节点(可移动1次) | 点空白继续: tap 640,600"]))
        d = engine.builtin(NS(state=self.st), page, self.ctx)
        state.apply(self.st, d, T.StepOutcome(1345, "acted", page_kind="trivial"), 1345, page=page)
        self.st.step, self.ctx.step, self.st.box_count = 1347, 1349, 7
        self.page.hud = T.Hud(floor=4, ap=8, box_count=7, box_cap=11, appraisal=22)

    def test_1348_same_slot_counted_twice_then_1357_crop(self):
        self.reward()
        self.read(self.EIGHT)
        self.assertFalse(self.st.flags["parts_partial"])
        self.assertEqual([p.name for p in self.st.parts].count(ENGINE), 1)
        self.assertEqual([p.uses_left for p in self.st.parts[:4]], [None, 2, 2, 1])
        self.assertEqual(self.st.parts[4].value, 16)
        receipt = self.st.flags["part_receipt"]
        self.assertTrue(receipt["verified"])
        self.assertEqual(receipt["items"][4]["source"], "总估价差额推算")
        scan = pn.parts_scan(self.page, self.ctx, 4)
        self.assertEqual(scan.action.kind, T.ActKind.OPEN_MOVE_PANEL)
        state.apply_memo(self.st, scan.memo, self.ctx.step)
        state._absorb_move_panel(self.st, panel(WALK, "报废假肢 剩余1次: 效果 → tap 1060,416",
                                                engine_row(556, 2)).payload)
        for step in (1357, 1364):
            self.st.step, self.ctx.step = step - 1, step + 1
            self.read(self.FIVE)
            self.assertEqual((self.st.box_count, len(self.st.parts)), (7, 7))
            self.assertFalse(self.st.flags["parts_partial"])
            self.assertEqual(self.st.flags["part_receipt"], receipt)
            self.assertEqual(self.st.parts[-1].name, "涂装佩洛")
            self.assertEqual(dict(pn.carried_items(self.ctx)), {
                "报废假肢": 1, ENGINE: 2, "气垫底座": 2, "一次性喷气背包": 1})
            self.assertIsNone(pn.parts_scan(self.page, self.ctx, 4))

    def test_unconfirmed_overlap_remains_partial(self):
        for bad in ("gain", "age", "cap", "appraisal", "price", "other-slot"):
            with self.subTest(bad=bad):
                self.setUp()
                self.reward("重弹簧" if bad == "gain" else "报废假肢")
                text = self.EIGHT
                if bad == "age":
                    self.st.step += 50
                if bad == "cap":
                    self.page.hud.box_cap = 10
                if bad == "appraisal":
                    self.page.hud.appraisal += 1
                if bad == "price":
                    text = text.replace("标准引擎×2(估价1)", "标准引擎(估价1) | 标准引擎(估价2)")
                if bad == "other-slot":
                    text = text.replace("涂装佩洛", "涂装阿戈尔")
                self.read(text)
                self.assertTrue(self.st.flags["parts_partial"])
                self.assertLessEqual(len(self.st.parts), self.st.box_count)
                self.assertEqual(self.st.flags["part_receipt"]["step"], 1321)

    def test_unstamped_crop_does_not_replace_or_certify_older_ledger(self):
        self.reward()
        self.read(self.FIVE)
        self.assertTrue(self.st.flags["parts_partial"])
        self.assertIn("涂装佩洛", [p.name for p in self.st.parts])
        self.assertEqual(dict(pn.carried_items(self.ctx))["一次性喷气背包"], 1)
        self.assertEqual(self.st.flags["part_receipt"]["step"], 1321)

    def test_same_count_after_hop_requires_fresh_evidence(self):
        self.reward()
        self.read(self.EIGHT)
        self.st.step = 1356
        self.st.flags["_last_go"] = {"step": 1355}
        self.read(self.FIVE)
        self.assertTrue(self.st.flags["parts_partial"])

    def test_gain_of_an_actual_second_copy_keeps_both(self):
        self.reward(ENGINE)
        self.read(self.EIGHT.replace("报废假肢(估价1) | 标准引擎×2", "标准引擎×3"))
        self.assertFalse(self.st.flags["parts_partial"])
        self.assertEqual([p.uses_left for p in self.st.parts if p.name == ENGINE], [2, None])
        self.assertIn(ENGINE, pn.ambiguous_movers(self.ctx))


class SplitPanelRows(TestCase):
    """1181 box, 1183 bottom-edge count, 1184 top-edge name and 1187 return."""
    def setUp(self):
        box = ("parts 10件 (零件箱写 10/11 ✓) [4606ms]: 标准引擎×4(估价1) | 气垫底座(估价1) | "
               "结构性原理(估价1) | 一次性喷气背包(估价1) | 血橙(估价4) | 涂装黎博利(估价1) | 涂装佩洛(估价)")
        self.st = T.RunState(floor=4, step=1180, box_count=10, box_cap=11,
                             parts=[T.PartEntry(ENGINE, uses_left=v) for v in (1, 3)],
                             flags=dict(box_read_f4=True, parts_scan_f4=True))
        self.hud = T.Hud(floor=4, box_count=10, box_cap=11, ap=5, appraisal=13)
        page = T.Page(T.PageKind.MAP, payload=T.MapView(), hud=self.hud)
        engine._absorb_parts(NS(state=self.st, last_page=page), NS(text=box))
        self.ctx = T.Ctx(self.st, T.PilotConfig(), {}, None, step=1182, dry_run=True)
        self.ctx.llm_active = self.ctx.require_known_uses = True
        self.st.flags["mover_scan_f4"] = [1181, sorted(p.name for p in self.st.parts if p.name in T.MOVE_ITEMS)]
        scan = pn.parts_scan(page, self.ctx, 4)
        self.assertEqual(scan.action.kind, T.ActKind.OPEN_MOVE_PANEL)
        state.apply(self.st, scan, T.StepOutcome(1182, "acted"), 1182, page=page)

    def upper(self, tail="剩余3次"):
        page = panel(engine_row(276, 1, True), engine_row(417, 3), engine_row(556, 3))
        page.hud = self.hud
        page.texts = [T.OcrText("剩余1次", 954, 221), T.OcrText(ENGINE, 1191, 311),
                      T.OcrText("剩余3次", 955, 362), T.OcrText(ENGINE, 1191, 452),
                      T.OcrText("剩余3次", 953, 501), T.OcrText(ENGINE, 1191, 591),
                      T.OcrText(tail, 954, 641)]
        return page

    def lower(self):
        page = panel(engine_row(204), "气垫底座 剩余2次: 效果 → tap 1060,344",
                     "一次性喷气背包 剩余1次: 效果 → tap 1060,484", "结构性原理 剩余1次: 效果 → tap 1060,624")
        page.hud = self.hud
        page.texts = [T.OcrText(ENGINE, 1191, 239), T.OcrText("剩余2次", 953, 288),
                      T.OcrText("气垫底座", 1191, 379), T.OcrText("剩余1次", 953, 429),
                      T.OcrText("一次性喷气背包", 1190, 519), T.OcrText("剩余1次", 953, 569),
                      T.OcrText("结构性原理", 1189, 659)]
        return page

    def read(self, page):
        self.ctx.step += 1
        n = self.ctx.step
        state.observe(self.st, page, n)
        decision = pn.move_mode_panel(page, page.payload, self.ctx, self.st.pending)
        state.apply(self.st, decision, T.StepOutcome(n, "acted"), n, page=page)
        return decision.action.target

    def remaining(self):
        return [p.uses_left for p in self.st.parts if p.name == ENGINE]

    def walking(self):
        page = panel(WALK, engine_row(417, 1), engine_row(556, 3))
        page.hud = self.hud
        page.texts = [T.OcrText("装载中", 1192, 288), T.OcrText("徒步跋涉", 1190, 310),
                      T.OcrText("剩余1次", 956, 362), T.OcrText(ENGINE, 1191, 452),
                      T.OcrText("剩余3次", 953, 501), T.OcrText(ENGINE, 1191, 591),
                      T.OcrText("剩余3次", 954, 641)]
        return page

    def middle(self):
        page = panel(engine_row(194), engine_row(336, 3), "气垫底座 剩余2次: 效果 → tap 1060,476",
                     "一次性喷气背包 剩余1次: 效果 → tap 1060,616")
        page.hud = self.hud
        page.texts = [T.OcrText(ENGINE, 1191, 229), T.OcrText("剩余3次", 953, 281),
                      T.OcrText(ENGINE, 1191, 371), T.OcrText("剩余2次", 954, 421),
                      T.OcrText("气垫底座", 1191, 511), T.OcrText("剩余1次", 953, 561),
                      T.OcrText("一次性喷气背包", 1190, 651), T.OcrText("剩余1次", 955, 700)]
        return page

    def test_1195_walk_three_views_close_directly_and_recheck_hud(self):
        self.assertEqual(self.read(self.walking()), "move_panel_down")
        self.assertEqual(self.read(self.middle()), "move_panel_down")
        self.assertEqual(self.remaining(), [1, 3, None, None])
        self.assertEqual(self.read(self.lower()), "关闭面板")
        self.assertEqual(self.st.pending.data["stage"], "closing")
        self.assertEqual(self.st.pending.data["scan_scrolls"], 2)
        self.assertEqual(self.remaining(), [1, 3, 3, 3])
        page = T.Page(T.PageKind.MAP, hud=T.Hud(floor=4, move_mode="walk"), payload=T.MapView())
        self.assertEqual(pn.move_mode_closed(page, page.payload, self.ctx, self.st.pending)["move_mode"], "walk")
        page.hud.move_mode = "item"
        self.assertEqual(pn.move_mode_closed(page, page.payload, self.ctx, self.st.pending).action.kind,
                         T.ActKind.OPEN_MOVE_PANEL)

    def test_1195_walk_ambiguous_fragments_do_not_verify_or_close_directly(self):
        for bad in ("not-loaded", "unclear", "low-edge", "stale", "changed-tail", "middle-position"):
            with self.subTest(bad=bad):
                self.setUp()
                walk, mid = self.walking(), self.middle()
                if bad == "not-loaded":
                    walk.payload.move_panel.options[0].loaded = False
                if bad == "unclear":
                    walk.texts[0].low_conf = True
                if bad == "low-edge":
                    walk.texts[-1].low_conf = True
                if bad == "changed-tail":
                    mid.texts[-1].t = "剩余2次"
                if bad == "middle-position":
                    mid.texts[1].y += 10
                self.read(walk)
                if bad == "stale":
                    self.ctx.step += 1
                self.read(mid)
                self.assertEqual(self.read(self.lower()), "move_panel_up")
                self.assertIn(None, self.remaining())
                self.assertNotIn("scan_walk_verified", self.st.pending.data)

    def test_1198_clipped_walking_label_above_three_engines(self):
        page = panel("徒步跋涉: 正常步行 → tap 1060,149", engine_row(289, 1),
                     engine_row(427, 3), engine_row(568, 3))
        page.hud = self.hud
        page.texts = [T.OcrText("徒步跋涉", 1190, 184), T.OcrText("剩余1次", 955, 234),
                      T.OcrText(ENGINE, 1189, 324), T.OcrText("剩余3次", 954, 374),
                      T.OcrText(ENGINE, 1191, 462), T.OcrText("剩余3次", 953, 514),
                      T.OcrText(ENGINE, 1189, 603), T.OcrText("剩余3次", 954, 654)]
        self.assertEqual(self.read(self.lower()), "move_panel_up")
        self.read(page)
        self.assertEqual(self.remaining(), [1, 3, 3, 3])

    def test_two_pages_complete_one_inventory_without_repeated_down_swipes(self):
        self.assertEqual(self.read(self.upper()), "move_panel_down")
        self.assertEqual(self.remaining(), [1, 3, 3, None])
        self.assertEqual(self.read(self.lower()), "move_panel_up")
        self.assertEqual(self.remaining(), [1, 3, 3, 3])
        self.assertEqual(self.st.pending.data["scan_scrolls"], 1)
        self.assertEqual(self.st.pending.data["scan_seen"], {
            ENGINE: [1, 3, 3, 3], "气垫底座": [2], "一次性喷气背包": [1], "结构性原理": [1]})
        self.assertNotIn(ENGINE, pn.ambiguous_movers(self.ctx))

    def test_reverse_scroll_reads_exact_tail_not_item_capacity(self):
        self.assertEqual(self.read(self.lower()), "move_panel_up")
        self.read(self.upper("剩余1次"))
        self.assertEqual(self.remaining(), [1, 3, 3, 1])

    def test_ambiguous_overlap_or_no_box_evidence_leaves_last_copy_unknown(self):
        for bad in ("overlap", "absent", "out-of-place", "duplicate", "contradiction", "copy",
                    "bad-box", "low-confidence", "bad-name", "stale", "unrelated", "wrong-direction"):
            with self.subTest(bad=bad):
                self.setUp()
                upper = self.upper("剩余2次" if bad == "overlap" else "剩余3次")
                lower = self.lower()
                if bad == "absent":
                    upper.texts.pop()
                if bad == "out-of-place":
                    upper.texts[-1].y = 620
                if bad == "duplicate":
                    upper.texts.append(T.OcrText("剩余3次", 954, 642))
                if bad == "contradiction":
                    upper.texts[0].t = "剩余2次"
                if bad == "low-confidence":
                    upper.texts[-1].low_conf = True
                if bad == "bad-name":
                    lower.texts[0].t = "试作外骨骼"
                self.read(upper)
                if bad == "copy":
                    self.st.flags["part_receipt"]["items"][3]["name"] = "报废轮子"
                if bad == "bad-box":
                    self.st.flags["part_receipt"]["verified"] = False
                if bad == "stale":
                    self.ctx.step += 1
                if bad == "unrelated":
                    self.st.pending.data["scan_box_step"] = 1180
                if bad == "wrong-direction":
                    self.st.decisions[-1].script = "swipe 1060,300 1060,550; ready 2"
                self.read(lower)
                self.assertEqual(self.remaining(), [1, 3, 3, None])
                self.assertIn(ENGINE, pn.ambiguous_movers(self.ctx))

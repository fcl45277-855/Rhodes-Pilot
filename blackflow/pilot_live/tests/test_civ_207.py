"""207 藏实录的可观察分支，离线使用实际的路线、商店和丢弃入口。"""
import unittest
from dataclasses import replace
import test_civ_route_guide as G
import test_civ_inventory_guide as I
import test_v02_fixes_map as M
from bfpilot import policy_loot as L, policy_nodes as N, policy_shop as S, types as T

K = T.NodeKind


def setup(floor, kind, via="walk", purpose="visit"):
    st = G.guide.state(floor=floor)
    ctx = G.context(st)
    dst = (1, 0)
    mem = st.floors[str(floor)] = T.FloorMemory(floor, player_cell=(0, 0))
    mem.nodes["1,0"] = T.NodeMemo(dst, kind.value, kind)
    st.flags["plan_ahead"] = dict(floor=floor, origin=[0, 0], confirmed_exit=True,
                                  legs=[dict(cell=list(dst), via=via, purpose=purpose)])
    return ctx, mem


class RecordedDecisions(unittest.TestCase):
    def test_verified_stage_titles_reach_manual_brief(self):
        from bfpilot import policy_ops as ops
        ctx, _ = setup(5, K.BATTLE)
        ft = ops.pdget(ctx, "formation_templates", {})
        for stage, cue in [("长刀寒夜", "上路"), ("一步之遥", "次数盾"), ("木本玉米", "结构性原理朝左")]:
            self.assertIn(cue, " ".join(ops.template_extras(ctx, ft, stage)))
        ctx.state.squad.clear()
        self.assertNotIn("结构性原理朝左", " ".join(ops.template_extras(ctx, ft, "木本玉米")))

    def test_before_shop_is_only_an_order_preference(self):
        ctx, mem = setup(1, K.STRANGE_SHOP)
        ctx.state.hope = 2
        graph = G.graph({(0, 0): K.PLAYER, (1, 0): K.STRANGE_SHOP, (0, 1): K.BATTLE})
        def order():
            return N.build_request(graph, T.MapView(), ctx, vars=N.map_vars(ctx, graph)).visit_before
        self.assertIn((K.BATTLE, K.STRANGE_SHOP), order())
        mem.battles_done = 3
        self.assertFalse(order())
        mem.battles_done = 0
        ctx.state.squad.clear()
        self.assertFalse(order())

    def test_cave_reserves_express_using_outer_floor(self):
        ctx, _ = setup(7, K.ENCOUNTER)
        ctx.state.parts = [T.PartEntry("坎诺特特快", "加工品", uses_left=1)]
        def available():
            return N.plan_items(ctx, 7, carry=False)[0].max_spend
        self.assertEqual(available(), 0)
        ctx.state.floors["4"] = T.FloorMemory(4)
        self.assertEqual(available(), 0)
        ctx.state.floors["6"] = T.FloorMemory(6)
        self.assertNotEqual(available(), 0)

    def test_whistle_only_boosts_a_known_planned_fight(self):
        ctx, mem = setup(4, K.BATTLE)
        ctx.state.relics.append("果腹")
        def cites():
            return L.part_value("鸣笛", "move", None, ctx)[2]
        self.assertIn("BV1mQyuzeEAS 1:40:20", cites())
        ctx.state.relics.clear()
        self.assertNotIn("BV1mQyuzeEAS 1:40:20", cites())
        ctx.state.relics.append("果腹")
        mem.player_cell = (8, 0)
        self.assertNotIn("BV1mQyuzeEAS 1:40:20", cites())

    def test_dog_and_pello_loot_and_protected_discard(self):
        ctx, mem = setup(4, K.SECRET_SHOP, "标准引擎")
        st = ctx.state
        st.parts = [T.PartEntry("标准引擎", "加工品", uses_left=2)]
        def pick(name):
            return L.pick_value(T.PickCard(name, category="概念体"), ctx)
        self.assertGreater(pick("白模狗")[0], pick("涂装佩洛")[0])
        self.assertIn("BV1mQyuzeEAS", str(pick("白模狗")[2]))
        mem.nodes["0,1"] = T.NodeMemo((0, 1), K.WISH.value, K.WISH)
        self.assertNotIn("BV1mQyuzeEAS", str(pick("白模狗")[2]))
        self.assertTrue(L.never_discard("涂装佩洛", ctx))

    def test_zero_ap_dog_needs_an_actual_last_charge(self):
        ctx, _ = setup(4, K.SECRET_SHOP, "标准引擎")
        ctx.state.ap = 0
        ctx.state.relics = ["果腹"]
        ctx.state.parts = [T.PartEntry("标准引擎", "加工品", uses_left=1)]
        self.assertTrue(L.concept_soon("白模狗", None, ctx)[0])
        ctx.state.parts[0].uses_left = 2
        self.assertFalse(L.concept_soon("白模狗", None, ctx)[0])

    def test_spring_when_short_of_full_map_moves(self):
        ctx, _ = setup(4, K.WISH)
        st = ctx.state
        st.target_ending = "IV"
        st.relics = ["果腹"]
        st.parts = [T.PartEntry("标准引擎", "加工品", uses_left=1)] + [T.PartEntry("霜晶树", "自然物") for _ in range(7)]
        st.box_cap, st.box_count = 10, 8
        def pick(name):
            return L.pick_value(T.PickCard(name, category="加工品"), ctx)
        self.assertGreater(pick("一次性喷气背包")[0], pick("重弹簧")[0])
        self.assertIn("1:43:00", str(pick("重弹簧")[2]))
        st.parts[0].uses_left = 2
        self.assertNotIn("1:43:00", str(pick("重弹簧")[2]))

    def test_bag_only_skipped_at_last_confirmed_boss(self):
        ctx, _ = setup(5, K.BOSS, purpose="exit")
        def shelf():
            return I.shelf(ctx, [("薄行囊", 8)], floor=5, ingots=240)[0]
        self.assertNotIn("薄行囊", shelf())
        ctx.state.flags["plan_ahead"]["confirmed_exit"] = False
        self.assertIn("薄行囊", shelf())

    def test_free_item_and_cost_guards_on_recorded_panel(self):
        page, ctx, _ = M.M1GoCost().live_hop(1)
        ctx = replace(ctx, config=replace(ctx.config))
        mode = "标准引擎"
        st = ctx.state
        st.squad = [T.OperatorEntry("维什戴尔", promoted=True, source="recruit"),
                    T.OperatorEntry("予愿安洁莉娜", promoted=True, source="initial")]
        st.relics = ["果腹"]
        st.parts = [T.PartEntry(mode, "加工品", uses_left=1)]
        st.move_mode, st.loaded_item, st.loaded_verified_step = mode, mode, ctx.step
        st.pending.data.update(mode=mode, expect_go="加工品前往")
        page = replace(page, hud=replace(page.hud, move_mode=mode),
                       payload=replace(page.payload, selected=replace(page.payload.selected, go_cost=0,
                                                                       go_label="加工品前往")))
        for uses, expect in [(2, False), (1, True)]:
            st.parts[0].uses_left = uses
            st.pending.data["expect_cost"] = 1
            d = N.decide_map(page, ctx)
            if expect:
                self.assertIsNotNone(d.action, d)
                self.assertEqual(d.action.kind, T.ActKind.GO, d)
                self.assertEqual(d.action.cost, {"ap": 0})
            else:
                self.assertEqual(d.reason, "go cost mismatch")

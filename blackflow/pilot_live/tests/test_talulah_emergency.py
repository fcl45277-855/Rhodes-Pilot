"""Manual-battle route preference and the cave handover in steps 1256–1268."""
import unittest

from bfpilot import engine, mission, parse, policy_nodes as nodes, types as T


class TalulahEmergency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def setUp(self):
        self.op = T.OperatorEntry("塔露拉", promoted=True, source="loot")
        self.st = T.RunState(floor=5, difficulty=12, life=3, shield=8, ap=6, target_ending="I",
                             squad_name="文明开化分队", squad=[self.op],
                             flags={"relic_count_hud": 24})
        self.ctx = T.Ctx(self.st, T.PilotConfig(battle_mode="user"), self.pd, None, step=1260, dry_run=True)
        self.page = T.Page(T.PageKind.MAP, payload=T.MapView(), hud=T.Hud(floor=5, ap=6))

    def test_current_run_only(self):
        for changes, valid in (({}, True), ({"promoted": False}, False), ({"away": True}, False),
                               ({"hired": True}, False), ({"source": "emergency"}, False),
                               ({"source": "support_temp"}, False), ({"temp": True, "source": "recruit"}, True),
                               ({"promoted": None, "level": 90}, True), ({"promoted": None}, False)):
            with self.subTest(changes=changes):
                self.st.squad = [T.OperatorEntry("塔露拉", **dict({"promoted": True}, **changes))]
                self.assertEqual(nodes.talulah_ready(self.ctx), valid)
                brief = mission.strategic_brief(self.ctx, self.page)
                self.assertEqual(brief["team"]["talulah_e2_available"], valid)
        self.st.squad = [T.OperatorEntry("机械师", promoted=True)]
        self.assertFalse(nodes.talulah_ready(self.ctx))

    def test_emergency_replaces_skip_not_unread_or_ordinary(self):
        stage = "灵魂归宿"
        def verdict(emergency):
            return nodes.battle_verdict(5, stage, self.ctx, {"floor": 5, "emergency": emergency})[0]
        self.assertEqual(verdict(True), "fight")
        self.assertEqual(verdict(False), "skip")
        self.assertEqual(nodes.battle_verdict(5, None, self.ctx, {"emergency": True})[0], "unknown")
        self.op.away = True
        self.assertEqual(verdict(True), "skip")

    def test_named_emergency_outranks_ordinary_but_does_not_revive_visited_node(self):
        v = nodes.map_vars(self.ctx, page=self.page)
        def score(kind, visited=False):
            cell = T.GNode(cell=(1, 2), kind=kind, label=kind.value, visited=visited,
                           detail=T.NodeDetail(name="送别仪式", kind_text=kind.value))
            return nodes.node_value_why(cell, self.ctx, vars=v)
        emergency = T.NodeKind.EMERGENCY
        self.assertGreater(score(emergency)[0], score(T.NodeKind.BATTLE)[0])
        self.assertIn("精二塔露拉", score(emergency)[1])
        self.assertEqual(score(emergency, True)[0], 0)
        self.op.promoted = False
        self.assertNotIn("精二塔露拉", score(emergency)[1])

    def test_panel_checks_the_actual_variant(self):
        self.st.floor = self.page.hud.floor = 3
        selected = T.SelectedNode(kind_text="紧急作战", name="圆石技艺", go_cost=1)
        data = dict(kind="紧急作战", purpose="visit")
        self.assertIsNone(nodes._go_gates(selected, data, self.ctx, self.page))
        selected.kind_text = data["kind"] = "作战"
        self.assertIsNotNone(nodes._go_gates(selected, data, self.ctx, self.page))
        selected.kind_text = data["kind"] = "紧急作战"
        self.op.away = True
        self.assertIsNotNone(nodes._go_gates(selected, data, self.ctx, self.page))

    def test_post_battle_auto_zoom_rechecked_only_once(self):
        self.st.floor = 7
        self.st.floors["7"] = T.FloorMemory(floor=7, entered_step=1223, zoomed_out=True,
                                           topology_failures=3, battles_done=1, visited_order=[(2, 2)])
        view = self.page.payload = T.MapView(player_xy=(675,442), zoomed=True)
        self.page.actions = parse.build_actions(self.page)
        decision = nodes._info_gathering(self.page, view, self.ctx, 7)
        self.assertEqual(decision.action.kind, T.ActKind.ZOOM_OUT)
        self.st.flags["map_zoom_stamp"] = decision.memo["flags.map_zoom_stamp"]
        decision = nodes._info_gathering(self.page, view, self.ctx, 7)
        self.assertNotEqual(getattr(decision.action, "kind", None), T.ActKind.ZOOM_OUT)

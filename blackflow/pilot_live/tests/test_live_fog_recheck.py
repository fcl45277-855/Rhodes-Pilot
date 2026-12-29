"""Offline regressions for map and inventory rechecks in 弥散虚雾."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from bfpilot import engine, llm_decision as llm, parse, policy_common, policy_nodes, state, types as T


class DetailScout(TestCase):
    def setUp(self):
        st = T.RunState(floor=3, ingots=2, hope=4, squad_name="文明开化分队", run_id="test",
                        ap=6, ap_seen_step=1, move_mode="walk", life=8, life_max=8, life_stale=False)
        st.squad = [T.OperatorEntry("予愿安洁莉娜", True)]
        st.floors["3"] = T.FloorMemory(3, player_cell=(0, 0))
        st.flags.update(scout_cov_f3=False, link_cov_f3=True)
        self.key = "llm_scan_3_0_0"
        st.counters[self.key] = 2
        cells = {(0, 0): "★我", (0, 1): "未知的诡秘", (1, 0): "不期而遇", (1, 1): "险路恶敌"}
        edges = {((0, 0), (0, 1)), ((0, 0), (1, 0)), ((0, 1), (1, 1)), ((1, 0), (1, 1))}
        grid = T.GridMap(cells=cells, edges=edges)
        view = T.MapView(player_xy=(420, 330), grid=grid, floor_grid=deepcopy(grid), template_fit="吻合",
                         template="test", floor_node_count=4, offscreen_count=0, spacing_px=101)
        for rel, name in list(cells.items())[1:]:
            view.nodes.append(T.MapNode(rel, name, T.node_kind(name), xy=(420+101*rel[0], 330+101*rel[1])))
        self.page = T.Page(T.PageKind.MAP, hud=T.Hud(ap=6, floor=3, move_mode="walk"), payload=view)
        self.page.actions = parse.build_actions(self.page)
        self.ctx = T.Ctx(st, T.PilotConfig(), engine.load_pd(), None, step=1)
        self.ctx.llm_active = True
        self.ctx.llm_session = {"mode": "agent"}
        self.ctx.vars = policy_common.derive_vars(st, self.page, self.ctx.pd)

    def plan(self, issue="侦察报告仍有节点没读全。"):
        # Both general scans have already run. Exercise the live planner's
        # response to an incomplete packet without consulting a model or device.
        with patch.object(policy_nodes, "_info_gathering", return_value=None), \
                patch("bfpilot.agent_move.select", return_value=(None, [issue])) as select:
            result = policy_nodes.plan_and_hop(self.page, self.page.payload, self.ctx, {})
        select.assert_called_once()
        return result

    def test_one_detail_scout_after_general_scan_budget_is_exhausted(self):
        first = self.plan()
        self.assertEqual(first.action.kind, T.ActKind.SCOUT)
        st = self.ctx.state
        state.apply_memo(st, first.memo, self.ctx.step)
        self.assertEqual(st.counters[self.key], 2)
        self.assertEqual(st.counters[self.key + "_details"], 1)
        self.assertEqual(self.plan().kind, T.DecisionKind.STOP)
        self.assertEqual(self.plan("画面内有未访问的作战节点没读到关卡名。").kind, T.DecisionKind.STOP)

    def test_no_detail_scout_for_unverified_links_or_unrelated_gaps(self):
        self.assertEqual(self.plan("当前位置缺失。").kind, T.DecisionKind.STOP)
        for links in (False, None):
            with self.subTest(links=links):
                self.ctx.state.flags["link_cov_f3"] = links
                self.assertEqual(self.plan().kind, T.DecisionKind.STOP)

    def test_inventory_retry_is_independent_and_requires_progress_to_repeat(self):
        st = self.ctx.state
        self.page.hud.relic_count = 5
        self.page.texts = [T.OcrText("收藏品", 174, 690)]
        self.page.actions = parse.build_actions(self.page)
        issue = "收藏品总数与已核实名单不符。"
        for known in (2, 3):
            st.relics = ["霜晶", "琥珀", "冰中火"][:known]
            first = self.plan(issue)
            self.assertEqual(first.action.kind, T.ActKind.OPEN_RELICS)
            state.apply_memo(st, first.memo, self.ctx.step)
            self.assertEqual(st.counters[f"{self.key}_relics_5_{known}"], 1)
            self.assertEqual(st.flags["relic_audit_at"], [3, 5])
            self.assertEqual(st.counters[self.key], 2)
            self.assertEqual(self.plan(issue).kind, T.DecisionKind.STOP)
            st.relics.append("琥珀")
            self.assertEqual(self.plan(issue).kind, T.DecisionKind.STOP)
        self.assertEqual(self.plan().action.kind, T.ActKind.SCOUT)
        self.page.hud.relic_count = 6
        self.assertEqual(self.plan(issue).action.kind, T.ActKind.OPEN_RELICS)

    def test_inventory_needs_readable_count_and_button(self):
        self.page.hud.relic_count = 5
        self.assertEqual(self.plan("收藏品总数").kind, T.DecisionKind.STOP)
        self.page.hud.relic_count = None
        self.page.texts = [T.OcrText("收藏品", 174, 690)]
        self.page.actions = parse.build_actions(self.page)
        self.assertEqual(self.plan("收藏品总数").kind, T.DecisionKind.STOP)


class UtopiaReconnect(TestCase):
    def setUp(self):
        st = T.RunState(floor=3, run_id="test")
        st.flags.update(utopia_read_f3=True, utopia_reads_f3=2, utopia_phase_f3="晚期",
                        scout_cov_f3=True, link_cov_f3=True)
        self.ctx = T.Ctx(st, T.PilotConfig(), None, None, step=4)
        self.ctx.llm_active = True
        hud = T.Hud(floor=3, utopia_unread=True, raw="⚠本层有实托邦 还没点开看过效果")
        view = T.MapView(template_me=(6, 1), template_fit="吻合")
        self.page = T.Page(T.PageKind.MAP, hud=hud, payload=view)

    def scan(self):
        return policy_nodes.utopia_scan(self.page, self.ctx, 3)

    def test_one_extra_read_at_verified_position_without_resetting_floor(self):
        st = self.ctx.state
        result = self.scan()
        self.assertEqual(result.action.kind, T.ActKind.UTOPIA)
        self.assertEqual(result.action.script, "utopia")
        state.apply_memo(st, result.memo, self.ctx.step)
        self.assertEqual(st.counters["utopia_recheck_3_6_1"], 1)
        self.assertEqual(st.flags["utopia_reads_f3"], 3)
        self.assertTrue(st.flags["scout_cov_f3"] and st.flags["link_cov_f3"])
        self.assertIsNone(self.scan())
        self.page.payload.template_me = (5, 1)
        moved = self.scan()
        self.assertEqual(moved.action.kind, T.ActKind.UTOPIA)
        state.apply_memo(st, moved.memo, self.ctx.step + 1)
        self.assertIsNone(self.scan())
        self.page.payload.template_me = (6, 1)
        self.assertIsNone(self.scan())

    def test_no_recheck_without_reconnect_evidence_or_verified_position(self):
        view, hud = self.page.payload, self.page.hud
        for obj, name, value in ((self.ctx, "llm_active", False),
                                 (hud, "utopia_unread", False),
                                 (hud, "raw", "⚠本层有实托邦 弥散虚雾"),
                                 (view, "template_me", None),
                                 (view, "template_fit", "基本吻合"),
                                 (view, "marker_missing", True),
                                 (view, "selected", T.SelectedNode())):
            with self.subTest(name=name), patch.object(obj, name, value):
                self.assertIsNone(self.scan())
        for flag, value in (("utopia_phase_f3", None), ("utopia_cmd_failed_f3", True)):
            with self.subTest(flag=flag), patch.dict(self.ctx.state.flags, {flag: value}):
                self.assertIsNone(self.scan())
        self.ctx.state.flags["utopia_box_open_f3"] = True
        self.assertEqual(self.scan().kind, T.DecisionKind.STOP)


class FogWalk(TestCase):
    def panels(self, distance=4):
        origin = (6, 1)
        dot = (-distance, 0)
        cells = {(-x, 0): "○" for x in range(1, distance+1)}
        cells.update({(0, 0): "★我", (0, -1): "先行一步"})
        edges = {((-x, 0), (1-x, 0)) for x in range(1, distance+1)}
        edges.add(((0, -1), (0, 0)))
        grid = T.GridMap(cells=cells, edges=edges)
        selected = T.SelectedNode(kind_text="事件", name="先行一步", go_label="步行前往",
                                  go_cost=1, go_xy=(1150, 555))
        view = T.MapView(template_me=origin, player_xy=(940, 246), selected=selected,
                         grid=grid, floor_grid=deepcopy(grid), nodes=[T.MapNode(dot, "○", T.NodeKind.EMPTY)])
        go = T.Action(T.ActKind.GO, label="步行前往", target=selected.name, xy=selected.go_xy,
                      cost={"ap": 1}, meta={"mode": "walk", "cell": [6, 0]})
        left = T.Page(T.PageKind.MAP, payload=view, hud=T.Hud(floor=3, ap=6), actions=[go])
        left.signature = parse.page_signature(left)
        right = deepcopy(left)
        right.payload.nodes[0] = T.MapNode(dot, "未知节点", T.NodeKind.UNREAD, steps=distance, route="←"*distance)
        for layer in (right.payload.grid, right.payload.floor_grid):
            layer.cells[dot] = "未知节点"
        board = dict(player=list(origin), utopia={"theme": "弥散虚雾"}, issues=[],
                     nodes=[dict(cell=[origin[0]-distance, origin[1]], kind="○", visible=True)])
        return left, right, go, board

    def test_walk_accepts_only_distant_corroborated_dot(self):
        left, right, go, board = self.panels()
        self.assertTrue(llm.unchanged(left, right, go, board))
        self.assertTrue(llm.unchanged(right, left, go, board))
        self.assertEqual(right.payload.nodes[0].kind, T.NodeKind.UNREAD)
        self.assertFalse(llm.unchanged(*self.panels(distance=3)))
        self.assertFalse(llm.unchanged(left, right, go, None))
        for change in ({"visible": False}, {"badge": "兽头"}, {"kind": "作战"}):
            with self.subTest(change=change), patch.dict(board["nodes"][0], change):
                self.assertFalse(llm.unchanged(left, right, go, board))
        for change in ({"issues": ["整层未核实"]}, {"utopia": {"theme": "储藏室"}}):
            with self.subTest(change=change), patch.dict(board, change):
                self.assertFalse(llm.unchanged(left, right, go, board))

    def test_multistep_walk_and_target_changes_are_blocked(self):
        left, right, go, board = self.panels()
        with patch.dict(go.meta, cell=[4, 1]):
            self.assertFalse(llm.unchanged(left, right, go, board))
        with patch.dict(go.cost, ap=2):
            self.assertFalse(llm.unchanged(left, right, go, board))
        with patch.dict(go.meta, mode="结构性原理", cell=board["nodes"][0]["cell"]):
            # A remote landing is possible with a part. The target itself
            # must never be repaired as an unrelated empty dot.
            self.assertFalse(llm.unchanged(left, right, go, board))
        with patch.object(right.payload.selected, "go_cost", 2):
            self.assertFalse(llm.unchanged(left, right, go, board))
        with patch.object(right.payload, "template_me", (5, 1)):
            self.assertFalse(llm.unchanged(left, right, go, board))
        right.payload.grid.edges.remove(((0, -1), (0, 0)))
        self.assertFalse(llm.unchanged(left, right, go, board))

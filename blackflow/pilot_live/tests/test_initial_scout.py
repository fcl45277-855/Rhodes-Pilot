"""First scout may omit only duplicate icon titles, with an exact live proof."""
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

from bfpilot import engine, parse, policy_nodes as pn, state, types as T
from test_scout_delta import setup_view, arkflow


def initial():
    ctx, page = setup_view()
    st, v = ctx.state, page.payload
    fm = st.floors["4"]
    v.floor_rows, v.floor_cols = 3, 3
    fm.scouted, fm.start_cell = False, fm.player_cell
    st.flags.clear()
    for m in fm.nodes.values():
        m.detail = None
    for n in v.nodes:
        n.badge = None
    return ctx, page, fm


class InitialScout(TestCase):
    def setUp(self):
        self.ctx, self.page, self.fm = initial()
        self.st = self.ctx.state
        self.v = self.page.payload
        self.a = pn._info_gathering(self.page, self.v, self.ctx, 4).action
        self.proof = self.a.meta["scout_delta"]
        self.env = NS(state=self.st, last_page=self.page)
        self.secret = self.fm.nodes["2,1"]

    def read(self, change=None, words=()):
        nodes = [dict(ij=(0, 0), label="当前位置")]
        for n in self.v.nodes:
            nodes.append(dict(ij=n.rel, x=n.xy[0], y=n.xy[1], steps=1,
                              rel=arkflow.arkinfo._rel(*n.rel), route="",
                              label=n.label if n.label != "○" else "空节点"))
        model = dict(nodes=nodes, edges=deepcopy(self.v.grid.edges), zoom=1.)
        best = dict(sure=True, tn=set(self.v.grid.cells), te=set(map(frozenset, model["edges"])),
                    tpl={"id": self.v.template}, origin=(2, 1))
        if change:
            change(model)
        def collect(r, todo, **kwargs):
            def detail(n):
                k, name = ("作战", "取景胜地") if n["label"] == "作战" else ("商店", "秘境行商")
                return dict(kind=k, name=name, desc="", go=None, utopia=None)
            return [(n, detail(n), "", (n["x"], n["y"])) for n in todo]
        lines = []
        with patch.object(arkflow, "rogue_on_map", return_value=(None, list(words), model)), \
                patch.object(arkflow.arkinfo, "floor_best", return_value=best), \
                patch.object(arkflow.arkinfo, "rogue_floor_no", return_value=4), \
                patch.object(arkflow, "scout_collect", side_effect=collect) as probe, \
                patch.object(arkflow, "_close_node_panel", return_value=True):
            arkflow.rogue_scout(NS(e=NS(), say=lines.append), self.a.script.split()[1:])
        return "\n".join(lines), probe

    def receive(self, text):
        engine._absorb_exec(self.env, self.a, T.ArkResult(self.a.script, 1, text=text))
        self.assertNotIn("_absorb_errors", self.st.flags)
        return self.st.flags["scout_delta_f4"]["verified"]

    def agent_action(self):
        self.ctx.llm_active = True
        self.ctx.llm_session = {"mode": "agent"}
        self.a = pn._info_gathering(self.page, self.v, self.ctx, 4).action
        return self.a.meta["scout_delta"]

    def test_overview_only_opens_the_fight_then_verifies_without_taps(self):
        proof = self.agent_action()
        self.assertEqual(proof["targets"], [[0, -1, "作战"]])
        self.assertIn([1, 0, "秘境行商"], proof["labels_only"])
        text, probe = self.read()
        self.assertEqual(len(probe.call_args.args[1]), 1)
        self.assertTrue(self.receive(text))
        shop = self.fm.nodes["2,2"]
        self.assertEqual(shop.checked_label, "秘境行商")
        self.assertIsNone(shop.detail)
        self.assertEqual(self.fm.nodes["1,1"].detail.name, "取景胜地")
        self.secret.checked_label = None
        delta = pn.scout_delta(self.page, self.st, overview=True)
        self.assertEqual(delta["targets"], [])
        self.a = pn.tool_action(self.page, T.ActKind.SCOUT, delta=delta)
        self.assertIn("focus=screen", self.a.script)
        text, probe = self.read()
        probe.assert_not_called()
        self.assertTrue(self.receive(text))
        self.assertEqual(self.secret.checked_label, "未知的诡秘")
        self.assertIsNone(self.secret.detail)

    def test_overview_rejects_old_emergency_panel(self):
        self.agent_action()
        text, _ = self.read()
        self.assertFalse(self.receive(text.replace("作战·取景胜地", "紧急作战·焦土之家")))
        self.assertIsNone(self.secret.checked_label)
        self.assertFalse(self.fm.scouted)

    def test_overview_rechecks_legacy_emergency_under_normal_label(self):
        self.agent_action()
        self.assertTrue(self.receive(self.read()[0]))
        self.fm.nodes["1,1"].detail.kind_text = "紧急作战"
        delta = pn.scout_delta(self.page, self.st, overview=True)
        self.assertEqual(delta["targets"], [[0,-1,"作战"]])

    def test_overview_waits_out_banner_without_taps(self):
        self.agent_action()
        text, probe = self.read(words=[dict(t="已切换移动方式", x=1100, y=110, w=120, h=22)])
        probe.assert_not_called()
        self.assertNotIn("节点补读回执", text)

    def test_transient_link_is_rechecked_once_without_actions(self):
        self.env.mode = "live"
        raw = "地图网格: ○ 画面外还有0个 画面上像有连线、但整层版型"
        self.env.client = Mock()
        obs = [NS(see=NS(info=[], raw=raw, texts=[])) for _ in range(2)]
        self.env.client.observe.side_effect = obs
        self.assertIs(engine._settled_observation(self.env), obs[1])
        self.env.client.run.assert_not_called()

    def test_overview_never_fills_a_changed_graph_or_badge(self):
        self.agent_action()
        for change in (lambda m: m["edges"].pop(),
                       lambda m: m["nodes"][2].update(badge="beast"),
                       lambda m: m["nodes"][2].update(label="空节点"),
                       lambda m: m.update(weak=True)):
            text, probe = self.read(change)
            probe.assert_not_called()
            self.assertNotIn("节点补读回执", text)
        self.assertFalse(self.fm.scouted)

    def test_overview_prunes_only_unverified_extra_edges_after_recheck(self):
        old = list(self.fm.edges)
        self.fm.edges.append(((0,2), (1,1)))
        self.fm.verified_edges = list(self.fm.edges)
        self.assertIsNone(pn.scout_delta(self.page, self.st, overview=True))
        self.fm.verified_edges = []
        self.assertTrue(self.agent_action()["prune"])
        self.assertEqual(len(self.fm.edges), len(old)+1)
        text, _ = self.read()
        self.assertTrue(self.receive(text))
        self.assertEqual(self.fm.edges, old)

    def test_overview_requires_confirmed_zone_and_known_policy(self):
        self.st.difficulty = 14
        hud = self.page.hud
        hud.utopia_present, hud.utopia_kind, hud.utopia_effect = True, "理想源", "已识别"
        self.assertIsNone(pn.scout_delta(self.page, self.st, overview=True))
        self.fm.utopia_outline = (1, 1, 3)
        n = self.v.nodes[0]
        m = self.fm.nodes["1,1"]
        n.kind = m.kind = T.NodeKind.EMERGENCY
        n.label = m.label = self.v.grid.cells[n.rel] = self.v.floor_grid.cells[n.rel] = "紧急作战"
        self.assertIsNone(pn.scout_delta(self.page, self.st, overview=True))
        hud.utopia_policy = "已核实"
        self.assertEqual(pn.scout_delta(self.page, self.st, overview=True)["zone"], [0,-1,3])
        self.v.grid.utopia_outline_conflict = True
        self.assertIsNone(pn.scout_delta(self.page, self.st, overview=True))

    def test_fresh_graph_only_supplies_labels(self):
        self.assertEqual(self.a.kind, T.ActKind.SCOUT)
        self.assertEqual(self.proof["labels_only"], [[1, -1, "未知的诡秘"]])
        text, probe = self.read()
        self.assertEqual([n["label"] for n in probe.call_args.args[1]], ["作战", "秘境行商"])
        self.assertTrue(self.receive(text))
        self.assertTrue(self.fm.scouted)
        self.assertTrue(self.st.flags["scout_cov_f4"])
        self.assertEqual(self.fm.nodes["1,1"].detail.name, "取景胜地")
        self.assertEqual(self.secret.checked_label, "未知的诡秘")
        self.assertIsNone(self.secret.detail)
        self.assertIsNone(pn.scout_delta(self.page, self.st))
        self.v.nodes[2].badge = "兽头"
        state._absorb_map(self.st, self.v, self.st.step+2)
        self.assertIsNone(self.secret.checked_label)

    def test_no_discount_on_incomplete_or_changed_evidence(self):
        for reason in ("visit","start","old_detail","badge","failed","weather","filled","pending","grid"):
            with self.subTest(reason=reason):
                ctx, page, fm = initial()
                if reason == "visit": fm.visited_order.append(fm.player_cell)
                if reason == "start": fm.start_cell = (0, 0)
                if reason == "old_detail": fm.nodes["1,1"].detail = T.NodeDetail(label="作战")
                if reason == "badge": page.payload.nodes[-1].badge = "兽头"
                if reason == "failed": ctx.state.flags["scout_cov_f4"] = False
                if reason == "weather": page.hud.utopia_present = True
                if reason == "filled": page.info = ["画面上不明显、按整层版型(test)补上的"]
                if reason == "pending": fm.nodes["2,1"].pending_downgrade = "○"
                if reason == "grid": page.payload.grid.edges.pop()
                self.assertIsNone(pn.scout_delta(page, ctx.state))

    def test_new_live_ambiguity_prevents_first_tap(self):
        for change in (lambda m: m.update(weak={1}), lambda m: m.update(inferred={"edges": [1]}),
                       lambda m: m["nodes"][3].update(label="作战"),
                       lambda m: m["nodes"][3].update(badge="beast"),
                       lambda m: m["nodes"][3].update(inferred=True)):
            self.read(change)[1].assert_not_called()
        self.read(words=[{"t":"实托邦","x":608,"y":27,"w":105,"h":24}])[1].assert_not_called()

    def test_failed_receipt_falls_back_without_fabricating_details(self):
        good = self.read()[0]
        for bad in (good.replace(self.proof["token"], "0"*64), good.replace("作战·", "紧急作战·"),
                    good.replace("商店·秘境行商", "商店·诡意行商"), good.replace("位置→1", "位置↑1")):
            self.st.flags.clear()
            self.assertFalse(self.receive(bad))
            self.assertIsNone(self.secret.checked_label)
            self.assertIsNone(self.fm.nodes["1,1"].detail)
            self.assertFalse(self.fm.scouted)
            retry = pn._info_gathering(self.page, self.v, self.ctx, 4)
            self.assertNotIn("focus=", retry.action.script)
            self.assertEqual(retry.action.kind, T.ActKind.SCOUT)

    def test_blank_after_panel_close_gets_only_a_fresh_observation(self):
        self.v.grid.cells[1,-1] = "○"
        obs = [NS(see=NS(info=[], raw=f"地图网格: ○{n}")) for n in range(3)]
        self.env.mode = "live"
        self.env.client = Mock()
        self.env.client.observe.side_effect = obs
        with patch.object(parse, "parse_map", return_value=self.v):
            self.assertIs(engine._settled_observation(self.env), obs[-1])
            self.secret.visited = True
            self.assertFalse(engine._transient_map_blank(self.st, obs[0].see))
            self.secret.visited = False
            self.v.template_me = (8, 7)
            self.assertFalse(engine._transient_map_blank(self.st, obs[0].see))
        self.assertEqual(self.env.client.observe.call_count, 3)
        self.env.client.run.assert_not_called()

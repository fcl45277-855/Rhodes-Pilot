"""Exercise the guide and the merged policy used by the live controller."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from bfpilot import engine, llm_decision as llm, macroplan, policy_nodes, route, state, types as T


class GeologyGuide(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def context(self, floor, relics=(), ending="II", squad="地质调查分队"):
        st = T.RunState(floor=floor, squad_name=squad, difficulty=13,
                        target_ending=ending, relics=list(relics))
        return T.Ctx(st, T.PilotConfig(), self.pd, None)

    def rules(self, floor, relics=(), ending="II"):
        ctx = self.context(floor, relics, ending)
        v = dict(floor=floor, target_ending=ending, squad="地质调查")
        return {r["id"]: r for r in macroplan.rules(ctx, floor, v)}

    def test_green_shop_only_until_sandbox(self):
        for floor in (1, 2, 3):
            rules = self.rules(floor)
            self.assertNotIn("MR-052", rules)
            self.assertEqual(["strange_merchant"], rules["K-II-SANDBOX"]["node"])
            for sandbox in ("沙盘α", "沙盘β"):
                self.assertNotIn("K-II-SANDBOX", self.rules(floor, [sandbox]))
        self.assertIn("MR-052", self.rules(2, ["沙盘β"]))
        self.assertNotIn("K-II-SANDBOX", self.rules(4))
        self.assertNotIn("MR-052", self.rules(5, ["沙盘β"]))
        self.assertIn("K-II-FATE", self.rules(5, ["沙盘α"]))
        self.assertNotIn("K-II-SANDBOX", self.rules(1, ending="I"))

    def refs(self, ctx, task="整层路线", board=True):
        view = dict(nodes=[], residents=[], utopia={}) if board else None
        with patch.object(llm, "_lookup", return_value=[]):
            _, refs = llm.references(ctx, task, view, ())
        self.assertEqual([r["id"] for r in refs], list(range(1, len(refs)+1)))
        return "\n".join(r["excerpt"] for r in refs if r["title"].startswith("地质调查 ·"))

    def test_guide_follows_floor_and_task(self):
        self.assertIn("五种节点", self.refs(self.context(1)))
        second = self.refs(self.context(2))
        for word in ("标准引擎", "BV1HzbX6tEfR", "BV1Aj3y68EV8", "沙盘β"):
            self.assertIn(word, second)
        shop = self.refs(self.context(3), "商店购买", False)
        self.assertIn("实时报价", shop)
        self.assertIn("十格包", shop)
        final = self.refs(self.context(5, ["沙盘β"]))
        self.assertIn("修正结果", final)
        self.assertIn("保护证据", final)
        self.assertNotIn("二结局收尾", self.refs(self.context(5, ending="I")))
        self.assertFalse(self.refs(self.context(1, squad="文明开化分队")))

    def test_video_examples_do_not_replace_recruit_order(self):
        ctx = self.context(1)
        self.assertFalse(self.refs(ctx, "招募 进阶 存券"))
        self.assertNotIn("桃金娘", self.refs(ctx, "开局选择", False))
        self.assertEqual("auto", ctx.config.recruit_system)

    def test_compare_whistle_shortcut_with_retaining_it(self):
        ctx = self.context(1)
        ctx.llm_active = True
        ctx.llm_session = {"mode": "agent"}
        ctx.state.ap = 3
        ctx.state.parts = [T.PartEntry("鸣笛", "加工品", uses_left=1)]
        k = T.NodeKind
        cells = {(0,0): k.PLAYER, (-1,0): k.BATTLE, (0,-1): k.BATTLE, (1,-1): k.DEAD_END}
        nodes = {p:T.GNode(p, t, t.value) for p,t in cells.items()}
        edges = {p:{q for q in nodes if abs(p[0]-q[0])+abs(p[1]-q[1]) == 1} for p in nodes}
        g = T.FloorGraph(nodes, edges, (0,0), T.Anchor((0,0)))
        req = policy_nodes.build_request(g,T.MapView(),ctx,vars=policy_nodes.map_vars(ctx,g))
        self.assertEqual(0,req.items[0].max_spend)
        expanded = policy_nodes._model_items(req)
        plans = llm.candidates(g,expanded,route.plan(g,req))
        self.assertTrue(any(p.ap_left == 1 and all(l.mode == "walk" for l in p.legs) for p in plans))
        self.assertTrue(any(p.ap_left == 0 and [l.mode for l in p.legs] == ["walk","鸣笛","walk"]
                            for p in plans))

    def test_walk_not_spent_requires_same_position_action_and_panel(self):
        ctx = self.context(1)
        st = ctx.state
        st.run_id = "geo"
        st.flags["_last_go"] = dict(floor=1,step=43,mode="walk",purpose="visit",cell=[0,1],kind="作战")
        st.flags["llm_last_map"] = dict(floor=1,ap=6,run_id="geo",player=[1,1],template="f1",
            coverage={"complete":True}, nodes=[dict(cell=[0,1],detail={"name":"遗忘时间"})])
        selected = T.SelectedNode(kind_text="作战",name="遗忘时间",go_cost=1,go_label="步行前往")
        view = T.MapView(template_me=(1,1),template="f1",template_fit="吻合",selected=selected)
        page = T.Page(T.PageKind.MAP,payload=view,hud=T.Hud(floor=1,ap=6,move_mode="walk"))
        self.assertTrue(state.unspent_hop(st,page,45))
        self.assertFalse(state.unspent_hop(st,replace(page,hud=replace(page.hud,ap=5)),45))
        self.assertFalse(state.unspent_hop(st,replace(page,payload=replace(view,template_me=(0,1))),45))
        self.assertFalse(state.unspent_hop(st,replace(page,payload=replace(view,
            selected=replace(selected,name="急不可耐"))),45))
        self.assertFalse(state.unspent_hop(st,page,47))

    def test_resumed_panel_recheck_is_read_only_and_bounded(self):
        ctx = self.context(1)
        st = ctx.state
        st.ap = 6
        st.floors["1"] = T.FloorMemory(1, player_cell=(1,1))
        st.last_page_sig = "panel"
        st.last_label = "close"
        st.repeat_count = 3
        st.decisions = [T.DecisionRecord(49,"","map","act",outcome="blocked")]
        view = T.MapView(template_me=(1,1), template_fit="吻合", panel_covers_map=True,
                         selected=T.SelectedNode(name="遗忘时间"))
        page = T.Page(T.PageKind.MAP,payload=view,hud=T.Hud(floor=1,ap=6),signature="panel")
        close = T.Action(T.ActKind.CLOSE_PANEL, "close")
        with patch.object(policy_nodes, "fixed_action", return_value=close), \
                patch.object(route, "full_visible_topology", return_value=False):
            decision = policy_nodes._info_gathering(page,view,ctx,1)
            self.assertEqual(T.ActKind.WAIT,decision.action.kind)
            state.apply_memo(st,decision.memo,50)
            # The second call falls back to normal safety checks, never a second refresh.
            self.assertIs(policy_nodes._info_gathering(page,view,ctx,1).action,close)

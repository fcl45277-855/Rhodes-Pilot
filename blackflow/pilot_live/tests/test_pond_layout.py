"""Ponds observed at steps 0868–0873 and 1223–1245."""
from copy import deepcopy
import unittest

from bfpilot import map_context, parse, policy_nodes, route, state, types as T


INFO = """步骤/位置=未萌生的摇篮 | ⚠本层有实托邦(种类还不知道) | 源石锭6 行动力3 移动方式=徒步
画面提示: 实托邦: 种类未知
当前位置@539,344 | 地图网格: ★=我 ○=空节点, 相邻两格相距101px
列    0           →1          →2
行↑1  失与得 ─────未知的诡秘 ─未知的诡秘
      │                       │
行0   ★我 ────────得偿所愿 ───未知的诡秘
      │                       │
行↓1  ○ ──────────失与得 ─────未知的诡秘"""

SCOUT = """scout 7个节点 [10297ms] (没有移动; 面板已关)
  失与得@539,240(1步): 事件·失与得 | 位置↑1 路线↑ | 步行前往(行动力-1)
  得偿所愿@640,341(1步): 事件·得偿所愿 | 位置→1 路线→ | 步行前往(行动力-1)
  未知的诡秘@640,240(2步): “盲遇”·未知的诡秘 | 位置→1↑1 路线↑→ | 当前不能直接前往
  未知的诡秘@741,341(2步): 盲遇·未知的诡秘 | 位置→2 路线→→ | 当前不能直接前往
  失与得@640,442(2步): 事件·失与得 | 位置→1↓1 路线↓→ | -2步行前往(行动力-2)
  未知的诡秘@741,240(3步): “盲遇”·未知的诡秘 | 位置→2↑1 路线↑→→ | 当前不能直接前往
  未知的诡秘@741,442(3步): “盲遇”·未知的诡秘 | 位置→2↓1 路线↓→→ | 当前不能直接前往
  本层节点覆盖: 这次读了7个有内容的节点; 画面上这部分还对不出整层是哪种版型 → ⚠ 还没看全"""

EFFECT = ("utopia [1782ms]: 实托邦详情框(点标题旁的图标打开的): “?(名字没认出)” | "
          "效果(画面上写的): 每完成一个失与得节点，获得5源石锭平凡的珍贵令我们不再孤独。 | "
          "破坏范围内的理想源节点后消除 | 关闭: 点地图空白处")


def pond():
    view = parse.parse_map(INFO.splitlines())
    st = T.RunState(floor=7, floor_name="未萌生的摇篮", ap=3, ingots=6, flags={
        "wonderland_fog_floor": 3, "wonderland_fog": "purple",
        "scout_cov_f7": parse.parse_scout_coverage(SCOUT)})
    state.ensure_floor(st, 7, 860, st.floor_name)
    state._absorb_map(st, view, 868)
    effect = parse.parse_utopia(EFFECT)
    state.absorb_utopia(st, 7, present=effect["present"], kind=effect["kind"], effect=effect["effect"])
    state.absorb_scout(st, parse.parse_scout(SCOUT), 873)
    return view, st, st.floors["7"]


class PondLayoutTest(unittest.TestCase):
    line = """步骤/位置=未萌生的摇篮 | 行动力3
当前位置@387,345 | 地图网格: ★=我 ○=空节点, 相邻两格相距101px
列    0           →1          →2          →3          →4          →5
行0   ★我 ────────狭路相逢 ───未知的诡秘 ─○ ──────────未知的诡秘 ─未知的诡秘"""

    def test_straight_pond_requires_full_row_and_entrance_effect(self):
        view = parse.parse_map(self.line.splitlines())
        self.assertEqual((view.template,view.template_me,len(view.grid.edges)),("黑潭横排六格",(0,0),5))
        st = T.RunState(floor=7, floor_name="未萌生的摇篮", ap=3,
                        flags={"wonderland_theme":"消耗螺旋", "wonderland_fog":"orange"})
        fm = state.ensure_floor(st, 7, 1, st.floor_name)
        fm.topology_failures = 2
        state._absorb_map(st, view, 3)
        self.assertEqual((len(fm.verified_cells),len(fm.verified_edges),fm.topology_failures),(6,5,0))
        ctx = T.Ctx(st, T.PilotConfig(), {}, None, step=4, dry_run=True)
        g = route.build_graph(view, fm, route.anchor_view(view, fm))
        state.absorb_utopia(st, 7, present=True, kind="?(名字没认出)", effect="每名于员仅可在一场狭路相逢中出战败者亡命")
        effect, ok = map_context._utopia(g, view, fm, ctx, [])
        self.assertTrue(ok)
        self.assertEqual((effect["kind"], len(effect["affected_nodes"])), ("消耗螺旋",6))
        for field, value in (("wonderland_theme","巨人摇篮"),("wonderland_fog","red"),
                             ("utopia_type_f7","全知者盲区"),("utopia_effect_f7","仅可出战")):
            old = st.flags[field]
            st.flags[field] = value
            self.assertFalse(map_context._utopia(g,view,fm,ctx,[])[1])
            st.flags[field] = old

    def test_straight_pond_rejects_fragment_and_missing_link(self):
        for old,new in (("387,345","96,345"),("101px","173px"),("未萌生的摇篮","稀钢之海"),
                        ("─○"," ○"),("─未知的诡秘","─·"),("387,345","387,160")):
            self.assertIsNone(parse.parse_map(self.line.replace(old,new).splitlines()).template)

    def test_emergency_march_cannot_use_talulah_or_stale_relic_count(self):
        from bfpilot import agent_move
        here, dst = (3, 1), (3, 0)
        name, kind = "贫瘠行军", T.NodeKind.EMERGENCY
        g = T.FloorGraph({here:T.GNode(here, T.NodeKind.EMPTY, "○"),
                          dst:T.GNode(dst, kind, kind.value, detail=T.NodeDetail(name=name, kind_text=kind.value))},
                         {here:{dst}, dst:{here}}, here, T.Anchor(here))
        st = T.RunState(floor=7, floor_name="未萌生的摇篮", ap=2,
                        squad=[T.OperatorEntry("塔露拉", promoted=True, source="recruit")])
        ctx = T.Ctx(st, T.PilotConfig(), {}, None, step=2725, dry_run=True)
        self.assertTrue(policy_nodes.talulah_ready(ctx))
        view = T.MapView(player_xy=(740,295))
        panel = T.SelectedNode(kind_text=kind.value, name=name)
        for n in (31, 79, None, 80, 81):
            with self.subTest(n=n):
                st.flags["relic_count_hud"] = n if n is not None else 100
                page = T.Page(T.PageKind.MAP, payload=view, hud=T.Hud(title=st.floor_name, ap=2, relic_count=n))
                facts = policy_nodes.map_vars(ctx, g, page)
                req = policy_nodes.build_request(g, view, ctx, page=page, vars=facts, direct=True)
                req = agent_move.request(g,ctx,req,facts)
                allowed = n is not None and n >= 80
                self.assertEqual(dst not in req.forbidden, allowed)
                self.assertNotIn(dst, facts.get("_soft_fight", {}))
                gate = policy_nodes._go_gates(panel, dict(kind=kind.value,purpose="visit"),ctx,page,advice=[])
                self.assertEqual(gate is None, allowed)
        st.flags["relic_count_hud"] = 31
        self.assertEqual(policy_nodes.battle_verdict(7, name, ctx, {"emergency":True})[0], "skip")
        self.assertFalse(policy_nodes._pond_march_gate(7, name, False, ctx))
        self.assertFalse(policy_nodes._pond_march_gate(6, name, True, ctx))
        self.assertFalse(policy_nodes._pond_march_gate(7, "其他关卡", True, ctx))

    def test_one_missing_icon_after_zoom_is_reread_once_before_scan(self):
        cells = {(x,y):"○" for y in range(-1,2) for x in range(-3,2)}
        cells[0,0], cells[-1,2] = "★我", "○"
        del cells[-2,-1]
        edges = {(c,q) for c in cells for q in ((c[0]+1,c[1]),(c[0],c[1]+1)) if q in cells}
        view = T.MapView(grid=T.GridMap(cells,edges,[],[]), player_xy=(740,291))
        st = T.RunState(floor=7, floor_name="未萌生的摇篮", ap=2)
        state.ensure_floor(st, 7, 2700, st.floor_name)
        ctx = T.Ctx(st, T.PilotConfig(), {}, None, step=2722, dry_run=True)
        page = T.Page(T.PageKind.MAP, payload=view)
        retry = policy_nodes._info_gathering(page,view,ctx,7)
        self.assertEqual(retry.action.kind, T.ActKind.WAIT)
        self.assertEqual(len(view.grid.cells),15)
        st.counters.update({k.removeprefix("counters."): v for k,v in retry.memo.items()})
        self.assertEqual(policy_nodes._info_gathering(page,view,ctx,7).action.kind,T.ActKind.MAPSCAN)

    def test_refresh_pond_requires_all_links_and_refreshes_panels(self):
        cells = {(x,y):"不期而遇" for y in range(-3,0) for x in range(-2,3)}
        cells[0,0] = "★我"
        edges = {((x,y),q) for x,y in cells for q in ((x+1,y),(x,y+1)) if q in cells}
        def view_at(x,y):
            rel = lambda c: (c[0]-x,c[1]-y)
            labels = {rel(c):("○" if c == (0,0) else v) for c,v in cells.items()}
            labels[0,0] = "★我"
            grid = T.GridMap(labels, {(rel(a),rel(b)) for a,b in edges}, [], [])
            return T.MapView(grid=grid, player_xy=(640,493))
        incomplete = view_at(0,0)
        incomplete.grid.edges.pop()
        parse._pond_layout(incomplete)
        self.assertIsNone(incomplete.template)
        st = T.RunState(floor=7, floor_name="未萌生的摇篮", ap=3,
                        flags={"wonderland_theme":"全知者盲区"})
        fm = state.ensure_floor(st, 7, 1, st.floor_name)
        for i,y in enumerate((0,-2), 1):
            view = view_at(0,y)
            parse._pond_layout(view)
            self.assertTrue(route.full_visible_topology(view))
            self.assertEqual((view.template, view.floor_cols, view.floor_rows, len(view.grid.edges)),
                             ("黑潭十六格",5,4,23))
            state._absorb_map(st, view, i)
            self.assertEqual(fm.player_cell, (2,3+y))
            if i == 1:
                fm.scouted = True
                st.flags["scout_runs_f7"] = 3
                fm.nodes[T.cell_key((1,0))].detail = T.NodeDetail(name="旧事件",label="不期而遇")
        self.assertFalse(fm.scouted)
        self.assertEqual(st.flags["scout_runs_f7"], 0)
        self.assertIsNone(fm.nodes[T.cell_key((1,0))].detail)

    triangle = """步骤/位置=未萌生的摇篮 | 行动力2
当前位置@791,494 | 地图网格: ★=我 ○=空节点, 相邻两格相距101px
列    ←3          ←2          ←1          0
行↑3  ·           ·           ·           未知的凶戾
                                          │
行↑2  ·           ·           未知的凶戾 ─○
                              │           │
行↑1  ·           紧急作战 ───作战 ───────作战
                  │           │           │
行0   作战 ───────○ ──────────○ ──────────★我"""

    def test_pond_dance_reward_requires_position_effect_and_description(self):
        text = """# scene=unknown texts=6
G?@43,30
异铁小圆盾@623,271
所有我方单位的防御力+15%@678,319
在异铁被广泛应用于现代工业领域前@705,349
这种材料时常被用来制造军用制式武@703,373
器。@574,397"""
        page = parse.classify(parse.parse_see(text))
        self.assertEqual(page.payload.obtained, "异铁小圆盾")
        self.assertEqual(page.actions[0].script, "tap 646,550; ready 3")
        for changed in (text.replace("+15%", "+16%"), text.replace("623,271", "920,271"),
                        text.replace("军用", "别的"), text + "\n确认招募@950,535"):
            self.assertEqual(parse.classify(parse.parse_see(changed)).kind, T.PageKind.UNKNOWN)

    def test_full_pond_square_requires_both_central_links_and_red_effect(self):
        grid = INFO.replace("│                       │", "│           │           │")
        v = parse.parse_map(grid.splitlines())
        self.assertEqual((v.template, v.template_me, len(v.grid.edges)), ("黑潭九宫格", (0, 1), 12))
        self.assertTrue(route.full_visible_topology(v))
        for text in (grid.replace("│", " ", 1), grid.replace("未萌生的摇篮", "卡德霍之颅"),
                     grid.replace("行↓1  ○", "行↓1  ·")):
            self.assertIsNone(parse.parse_map(text.splitlines()).template)
        st = T.RunState(floor=5)
        state.ensure_floor(st, 5, 100)
        banner = T.TrivialPage(T.TrivialKind.FLOOR_TITLE, floor=7, floor_name="未萌生的摇篮",
                               text="进入黑潭，触发了“巨人摇篮”")
        state.observe(st, T.Page(T.PageKind.TRIVIAL, payload=banner), 120)
        state.absorb_utopia(st, 7, present=True, kind="?(名字没认出)",
                            effect="我方攻击力提升，但对较远的敌人造成的伤害降低外面怎么会有大地?")
        state.observe(st, T.Page(T.PageKind.MAP, payload=v), 121)
        mem = st.floors["7"]
        self.assertEqual((len(mem.verified_cells), len(mem.verified_edges)), (9, 12))
        ctx = T.Ctx(st, T.PilotConfig(), {}, None, step=122, dry_run=True)
        g = route.build_graph(v, mem, route.anchor_view(v, mem))
        effect, complete = map_context._utopia(g, v, mem, ctx, [])
        self.assertTrue(complete)
        self.assertEqual((effect["kind"], len(effect["affected_nodes"])), ("巨人摇篮", 9))
        from bfpilot import context_json
        self.assertEqual(context_json.utopia_block(st)[0]["name"], "巨人摇篮")
        st.flags["wonderland_theme"] = "已知浩劫"
        self.assertFalse(map_context._utopia(g, v, mem, ctx, [])[1])

    def test_red_pond_triangle_requires_every_cell_and_link(self):
        lines = self.triangle
        v = parse.parse_map(lines.splitlines())
        self.assertTrue(route.full_visible_topology(v))
        self.assertEqual((v.template, v.template_me, len(v.grid.cells), len(v.grid.edges)),
                         ("黑潭三角形", (3, 3), 10, 12))
        st = T.RunState(floor=4)
        state.ensure_floor(st,4,100)
        banner = T.TrivialPage(T.TrivialKind.FLOOR_TITLE, floor=7, floor_name="未萌生的摇篮",
                               text="进入黑潭，触发了“巨人摇篮”")
        state.observe(st,T.Page(T.PageKind.TRIVIAL,payload=banner),120)
        state.absorb_utopia(st,7,present=True,kind="?(名字没认出)",
                            effect="我方攻击力提升，但对较远的敌人造成的伤害降低外面怎么会有大地?")
        state.observe(st,T.Page(T.PageKind.MAP,payload=v),121)
        mem = st.floors["7"]
        ctx = T.Ctx(st,T.PilotConfig(),{},None,step=122,dry_run=True)
        g = route.build_graph(v,mem,route.anchor_view(v,mem))
        effect, complete = map_context._utopia(g,v,mem,ctx,[])
        self.assertTrue(complete)
        self.assertEqual(len(effect["affected_nodes"]),10)
        for damaged in (lines.replace("│", " ", 1), lines.replace("未知的凶戾", "·", 1),
                        lines.replace("未萌生的摇篮", "受害者腐殖")):
            self.assertFalse(route.full_visible_topology(parse.parse_map(damaged.splitlines())))

    def test_red_pond_replaces_previous_fog_and_keeps_the_scout_names(self):
        st = T.RunState(floor=4, flags={"wonderland_fog_floor": 3, "wonderland_fog": "purple"})
        state.ensure_floor(st, 4, 1057)
        banner = T.TrivialPage(T.TrivialKind.FLOOR_TITLE, floor=7, floor_name="未萌生的摇篮",
                               text="进入黑潭，触发了“迪斯科狂热”")
        state.observe(st, T.Page(T.PageKind.TRIVIAL, payload=banner), 1223)
        self.assertEqual((st.flags["wonderland_fog_floor"], st.flags["wonderland_fog"]), (4, "red"))
        state.absorb_utopia(st, 7, present=True, kind="迪斯科狂热",
                            effect="我方干员技力需求降低，技能结束后向周围随机移动。")
        st.flags.update(wonderland_fog_floor=3, wonderland_fog="purple", utopia_unread_f7=True)
        v = parse.parse_map(self.triangle.splitlines())
        state.observe(st, T.Page(T.PageKind.MAP, payload=v), 1231)
        self.assertEqual((st.flags["wonderland_fog_floor"], st.flags["wonderland_fog"]), (4, "red"))
        names = {(0,-1): "暴力押运", (-1,-1): "刺生灾害", (-2,-1): "送别仪式", (-3,0): "物欲遮天"}
        state.absorb_scout(st, [T.NodeDetail(label=label, rel=rel, name=names.get(rel, label))
                                for rel, label in v.grid.cells.items() if label not in ("○", "★我")], 1231)
        fm = st.floors["7"]
        self.assertIs(st.flags["link_cov_f7"], True)
        self.assertEqual((len(fm.verified_cells), len(fm.verified_edges)), (10, 12))
        mem = policy_nodes._pond_memory(v, fm)
        self.assertIs(mem, fm)
        ctx = T.Ctx(st, T.PilotConfig(), {}, None, step=1232, dry_run=True)
        g = route.build_graph(v, mem, route.anchor_view(v, mem))
        self.assertEqual(g.nodes[(2, 2)].detail.name, "刺生灾害")
        self.assertEqual(g.nodes[(3, 0)].detail.name, "未知的凶戾")
        effect, complete = map_context._utopia(g, v, mem, ctx, [])
        self.assertTrue(complete)
        self.assertEqual(effect["scope"], "黑潭作战")
        self.assertEqual(len(effect["affected_nodes"]), 6)
        self.assertNotIn("ingots_per_loss_gain", effect)
        v.selected_utopia = True
        self.assertFalse(map_context._utopia(g, v, mem, ctx, [])[1])
        v.selected_utopia = False
        fm.nodes["2,2"].detail.step_read = 869
        self.assertIsNone(policy_nodes._pond_memory(v, fm))
        fm.nodes["2,2"].detail.step_read = 1231
        fm.edges.pop()
        self.assertIsNone(policy_nodes._pond_memory(v, fm))

    def test_ordinary_fight_allows_reusable_paint_but_keeps_the_last_bird(self):
        st = T.RunState(floor=7, target_ending="I", parts=[T.PartEntry("涂装黎博利")])
        ctx = T.Ctx(st, T.PilotConfig(), {}, None, step=1231, dry_run=True)
        self.assertFalse(policy_nodes.concept_kept_for_boss(ctx, 7))
        st.parts.append(T.PartEntry("白模鸟"))
        self.assertTrue(policy_nodes.concept_kept_for_boss(ctx, 7))

    def test_full_visible_layout_and_moved_player(self):
        view = parse.parse_map(INFO.splitlines())
        self.assertEqual((view.template, view.template_fit, view.template_me), ("黑潭三横道", "吻合", (0, 1)))
        self.assertTrue(route.full_visible_topology(view))
        self.assertEqual((view.floor_rows, view.floor_cols, view.floor_node_count), (3, 3, 9))
        self.assertEqual(len(view.floor_grid.edges), 10)
        self.assertNotIn(((1, -1), (1, 0)), view.floor_grid.edges)
        self.assertNotIn(((1, 0), (1, 1)), view.floor_grid.edges)
        moved = INFO.replace("列    0           →1          →2", "列    ←1          0           →1")
        moved = moved.replace("★我 ────────得偿所愿 ───", "○ ──────────★我 ────────")
        centered = parse.parse_map(moved.splitlines())
        self.assertEqual(centered.template_me, (1, 1))
        self.assertTrue(route.full_visible_topology(centered))

    def test_partial_or_different_grid_is_not_a_full_pond(self):
        for defect, text in {
            "ordinary floor": INFO.replace("未萌生的摇篮", "血色空脉(第3层)"),
            "missing cell": INFO.replace("行↓1  ○", "行↓1  ·"),
            "missing edge": INFO.replace("│                       │", "│", 1),
            "extra edge": INFO.replace("│                       │", "│           │           │", 1),
            "no player": INFO.replace("★我", "○  "),
        }.items():
            with self.subTest(defect=defect):
                view = parse.parse_map(text.splitlines())
                self.assertIsNone(view.template)
                self.assertIsNone(view.floor_grid)
                self.assertFalse(route.full_visible_topology(view))

    def test_do_not_overwrite_other_map_evidence(self):
        plain = parse.parse_map(INFO.splitlines()[1:])
        for key, value in (("panel_covers_map", True), ("marker_missing", True),
                           ("offscreen_count", 1), ("template", "floor-3-1")):
            with self.subTest(key=key):
                view = deepcopy(plain)
                setattr(view, key, value)
                parse._pond_layout(view)
                self.assertIsNone(view.floor_grid)
                self.assertEqual(view.template, value if key == "template" else None)

    def test_same_scout_can_verify_the_seven_nonempty_panels(self):
        view, st, fm = pond()
        self.assertIs(st.flags["scout_cov_f7"], False)
        self.assertEqual(sum(bool(n.detail) for n in fm.nodes.values()), 7)
        self.assertTrue(state._pond_scout_complete(view, fm, 873))
        self.assertTrue(state._pond_scout_complete(view, fm, 876))
        self.assertFalse(state._pond_scout_complete(view, fm, 877))
        self.assertFalse(state._pond_scout_complete(view, fm, 872))
        state._absorb_map(st, view, 874)
        self.assertIs(st.flags["scout_cov_f7"], True)

    def test_missing_mixed_or_shifted_panels_cannot_promote_coverage(self):
        for field, value in (("step_read", 872), ("rel", (1, -1)), ("label", "得偿所愿"), ("name", "")):
            with self.subTest(field=field):
                view, st, fm = pond()
                detail = fm.nodes["0,0"].detail
                self.assertEqual((detail.rel, detail.step_read), ((0, -1), 873))
                setattr(detail, field, value)
                self.assertFalse(state._pond_scout_complete(view, fm, 874))
                state._absorb_map(st, view, 874)
                self.assertIs(st.flags["scout_cov_f7"], False)
        view, _, fm = pond()
        fm.nodes["2,2"].detail = None
        self.assertFalse(state._pond_scout_complete(view, fm, 874))

    def test_scout_must_belong_to_current_instance_and_anchor(self):
        view, _, fm = pond()
        for key, value in (("entered_step", 874), ("player_cell", (1, 1)), ("scouted", False)):
            with self.subTest(key=key):
                other = deepcopy(fm)
                setattr(other, key, value)
                self.assertFalse(state._pond_scout_complete(view, other, 874))
        view.grid.edges.pop()
        self.assertFalse(state._pond_scout_complete(view, fm, 874))


class PurpleEffectTest(unittest.TestCase):
    def setUp(self):
        self.view, self.st, self.fm = pond()
        self.ctx = T.Ctx(self.st, T.PilotConfig(), {}, None, step=874, dry_run=True)
        self.g = route.build_graph(self.view, self.fm, route.anchor_view(self.view, self.fm))

    def test_fog_and_effect_agree_even_when_panel_name_is_unreadable(self):
        self.assertEqual(self.st.flags["utopia_type_f7"], "?(名字没认出)")
        u = policy_nodes.utopia_info(self.ctx, 7, self.g, self.view)
        self.assertEqual(u.theme, "换心联结")
        self.assertIsNone(u.phase)
        issues = []
        effect, complete = map_context._utopia(self.g, self.view, self.fm, self.ctx, issues)
        self.assertTrue(complete)
        self.assertEqual(issues, [])
        self.assertEqual((effect["scope"], effect["ingots_per_loss_gain"]), ("黑潭全图", 5))
        self.assertEqual(effect["affected_nodes"], [(0, 0), (1, 2)])
        self.g.nodes[(0, 0)].visited = True
        effect, _ = map_context._utopia(self.g, self.view, self.fm, self.ctx, [])
        self.assertEqual(effect["affected_nodes"], [(1, 2)])

    def test_snapshot_shows_full_map_but_keeps_four_mysteries_hidden(self):
        self.st.flags["utopia_unread_f7"] = True
        self.st.ap_seen_step = 874
        state._absorb_map(self.st, self.view, 874)
        packet = map_context.snapshot(self.g, self.view, self.ctx, T.PlanRequest(ap=3, allow_no_exit=True))
        coverage = packet["coverage"]
        self.assertEqual(packet["issues"], [])
        self.assertTrue(coverage["complete"])
        self.assertTrue(coverage["utopia_complete"])
        self.assertEqual((coverage["visible"], coverage["edges"]), (9, 10))
        self.assertEqual(coverage["hidden"], [[1, 0], [2, 0], [2, 1], [2, 2]])
        self.assertEqual(packet["utopia"]["affected_nodes"], [[0, 0], [1, 2]])
        self.assertEqual(packet["utopia"]["ingots_per_loss_gain"], 5)
        self.assertEqual(self.st.ingots, 6)

    def test_wrong_pond_or_conflicting_effect_does_not_award_five(self):
        for field, value in (("wonderland_fog_floor", 4), ("wonderland_fog", "orange"),
                             ("utopia_type_f7", "黑流地脉"), ("utopia_type_f7", "消耗螺旋"),
                             ("utopia_policy_f7", "激进"), ("utopia_policy_effect_f7", "路过扣1源石锭"),
                             ("utopia_effect_f7", ""), ("utopia_effect_f7", "每完成一个失与得节点，获得4源石锭"),
                             ("utopia_effect_f7", "每完成一个作战节点，获得5源石锭"),
                             ("utopia_source_f7", ["0,0"]), ("utopia_range_f7", ["1,2"])):
            with self.subTest(field=field, value=value):
                old = self.st.flags
                self.st.flags = {**old, field: value}
                try:
                    u = policy_nodes.utopia_info(self.ctx, 7, self.g, self.view)
                    self.assertNotEqual(u.theme, "换心联结")
                    effect, _ = map_context._utopia(self.g, self.view, self.fm, self.ctx, [])
                    self.assertNotIn("ingots_per_loss_gain", effect)
                finally:
                    self.st.flags = old

    def test_conflicting_coverage_still_needs_a_panel_check(self):
        for attr, value in (("template", None), ("utopia_outline", (1, 0, 2)), ("selected_utopia", True)):
            with self.subTest(attr=attr):
                view = deepcopy(self.view)
                setattr(view, attr, value)
                issues = []
                effect, complete = map_context._utopia(self.g, view, self.fm, self.ctx, issues)
                self.assertFalse(complete)
                self.assertTrue(issues)
                self.assertNotIn("scope", effect)
                self.assertNotIn("ingots_per_loss_gain", effect)

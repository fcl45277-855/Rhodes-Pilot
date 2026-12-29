from copy import deepcopy
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from bfpilot import types as T, engine, part_routes, parse, state, llm_decision as L, policy_nodes


class TestReview(unittest.TestCase):
    def test_mover_above_equipped_item(self):
        want="标准引擎"
        st=T.RunState(floor=4,parts=[T.PartEntry(want,uses_left=3,seen_step=1)])
        st.pending=T.Pending("move_mode",want,dict(want=want,stage="open"))
        ctx=NS(state=st,step=2,llm_active=True,config=T.PilotConfig())
        mp=T.MovePanel(options=[T.MoveOption("试作外骨骼",xy=(1060,275),loaded=True,uses_left=1)],
                       scrollable=True)
        pg=T.Page(T.PageKind.MAP,hud=T.Hud(floor=4),payload=T.MapView(move_panel=mp))
        pg.actions=parse.build_actions(pg)
        d=policy_nodes.decide_map(pg,ctx)
        self.assertIn("回到顶部",d.action.label)
        st.pending=d.pending
        ctx.step+=1
        mp.options=[T.MoveOption(policy_nodes.WALK_ROW,xy=(1060,256)),T.MoveOption(want,xy=(1060,537),uses_left=3)]
        pg.actions=parse.build_actions(pg)
        self.assertEqual(policy_nodes.decide_map(pg,ctx).action.label,"装载 标准引擎")

    def test_contract_exact_effect(self):
        from bfpilot.policy_events import mill_option
        o=NS(title="推翻石磨",effect="消耗一半目标生命值，获得5行动力")
        ev=NS(title="沉重的契约",options=[o])
        self.assertIs(mill_option(ev),o)
        ev.options.append(o)
        self.assertIsNone(mill_option(ev))
        ev.options.pop()
        o.effect="消耗5目标生命值，获得5行动力"
        self.assertIsNone(mill_option(ev))

    def test_recording_opening_collectibles(self):
        from bfpilot import context_json as cj
        import json, tempfile
        from pathlib import Path
        ctx=dict(stage=dict(floor=1,name="关卡",variant="normal"),collectibles=["甲","乙"],
                 collectibles_hud_count=2,provenance={"collectibles":"reconstructed"})
        self.assertIsNone(cj.opening_collectibles(ctx))
        ctx["stage"]["floor"]=2
        with tempfile.TemporaryDirectory() as folder:
            file=Path(folder)/"plan.json"
            file.write_text(json.dumps(dict(stage_name="关卡",variant="normal",actions=[1])),encoding="utf8")
            cj._write_into(folder,ctx)
            ctx["collectibles"].append("战后")
            plan=json.loads(file.read_text("utf8"))
            self.assertEqual(plan["actions"],[1])
            self.assertEqual(plan["opening_collectibles"]["collectibles"],["甲","乙"])
            self.assertTrue(plan["opening_collectibles"]["collectibles_complete"])
            self.assertFalse(cj.opening_collectibles(ctx)["collectibles_complete"])
            ctx["collectibles"]=["甲","?"]
            self.assertFalse(cj.opening_collectibles(ctx)["collectibles_complete"])
            self.assertIsNone(cj.opening_collectibles(dict(ctx,superseded=True)))

    def test_after_arrival(self):
        st = T.RunState(floor=3,run_id="local")
        st.flags["plan_ahead"] = dict(origin=[2,1],step=3,floor=3,legs=[
            dict(cell=[0,1],via="报废轮子",ap=1),dict(cell=[0,2],via="walk",ap=0),
            dict(cell=[1,3],via="报废假肢",ap=1),dict(cell=[2,4],via="walk",ap=2),
            dict(cell=[0,4],via="力反馈方向盘",ap=1)])
        board = dict(run_id="local",floor=3,step=3,ap=6,player=[2,1],coverage={"complete":True},
                     nodes=[dict(cell=c,label=k,kind=k,passable=k=="○") for c,k in
                            [([0,1],"秘境行商"),([0,2],"羽瞰点"),([1,3],"应急助力"),([2,3],"○"),
                             ([2,4],"未知的诡秘"),([0,4],"险路恶敌"),([2,1],"★我")]],
                     edges=[[[0,1],[0,2]],[[1,3],[2,3]],[[2,3],[2,4]]],movement={})
        inv=dict(parts=[dict(name="报废假肢",uses_left=1),dict(name="力反馈方向盘",uses_left=2)])
        def report():
            return part_routes.compare(st,board,inv,[dict(id="A1",target="重弹簧"),dict(id="A2",target="小八界")])
        self.assertIn("unknown",report())
        st.decisions.append(T.DecisionRecord(4,"","map","act","加工品前往 秘境行商 (行动力-1)",outcome="ok"))
        r=report()
        self.assertEqual((r["origin"],r["ap_after_entry"]),([0,1],5))
        self.assertEqual(r["items"]["报废假肢"]["short_if_removed"],[1])
        self.assertEqual(r["items"]["小八界"]["direct"],[])
        self.assertEqual(r["steps"][2]["walk_ap"],2)
        self.assertEqual(r["steps"][2]["item_base_ap"]["重弹簧"],0)
        inv["parts"].append(dict(name="报废假肢",uses_left=1))
        self.assertFalse(report()["items"]["报废假肢"]["short_if_removed"])
        board["exits"]=[[0,4]]
        board["ap"]=3
        board["edges"]=[]
        # Only a diagonal jump to the shop detour and a seat out are allowed.
        board["nodes"].append(dict(cell=[1,2],label="不期而遇",kind="不期而遇"))
        inv["parts"]=[dict(name="紧急逃生座椅",uses_left=1),dict(name="报废假肢",uses_left=1)]
        r=report()
        self.assertIn((1,2),r["items"]["报废假肢"]["loss_by_copy"]["2"])
        self.assertIn((1,2),r["items"]["紧急逃生座椅"]["loss_by_copy"]["1"])
        inv["parts"][1]["uses_left"]=None
        r=report()
        self.assertIn((1,2),r["items"]["重弹簧"]["gain_if_fresh"])
        self.assertFalse(r["items"]["小八界"]["gain_if_fresh"])
        board["nodes"][-1]["utopia"]="范围内"
        self.assertNotIn((1,2),report()["items"]["重弹簧"]["gain_if_fresh"])
        board["run_id"]="stale"
        self.assertIn("unknown",report())

    def test_zoom_behind_verified_mover_list_is_not_an_entry_animation(self):
        walk=policy_nodes.WALK_ROW
        st=T.RunState(floor=4,parts=[T.PartEntry(n,uses_left=u,seen_step=1) for n,u in
                      [("试作外骨骼",2),("一次性喷气背包",1),("结构性原理",3),("力反馈方向盘",1)]])
        st.pending=T.Pending("move_mode",walk,dict(scan=True,want=walk,scan_box_step=1,stage="open"))
        ctx=NS(state=st,step=3,llm_active=True,config=T.PilotConfig())
        top=[T.MoveOption(walk,loaded=True,xy=(1060,275)),T.MoveOption("试作外骨骼",uses_left=2,xy=(1060,416)),
             T.MoveOption("一次性喷气背包",uses_left=1,xy=(1060,556))]
        view=T.MapView(zoomed=True,player_xy=(675,209),move_panel=T.MovePanel(options=top,scrollable=True))
        pg=T.Page(T.PageKind.MAP,hud=T.Hud(floor=4,box_count=4,box_cap=10),payload=view)
        pg.actions=parse.build_actions(pg)
        d=policy_nodes.decide_map(pg,ctx)
        self.assertEqual(d.action.kind,T.ActKind.SCROLL)
        st.pending=d.pending
        st.pending.created_step=3
        st.decisions.append(T.DecisionRecord(3,"","map","act",script="quiet; "+d.action.script,outcome="ok"))
        ctx.step=4
        view.zoom_incomplete=True
        view.move_panel.options=[T.MoveOption("试作外骨骼",xy=(1060,203)),T.MoveOption("一次性喷气背包",uses_left=1,xy=(1060,343)),
                                 T.MoveOption("结构性原理",uses_left=3,xy=(1060,484)),T.MoveOption("力反馈方向盘",uses_left=1,xy=(1060,624))]
        pg.actions=parse.build_actions(pg)
        d=policy_nodes.decide_map(pg,ctx)
        self.assertEqual(d.action.kind,T.ActKind.CLOSE_PANEL)
        st.pending=None
        self.assertEqual(policy_nodes.decide_map(pg,ctx).kind,T.DecisionKind.WAIT)

    def test_header_reveal_requires_a_new_remaining_count(self):
        row = T.MoveOption("老妈妈的融雪",xy=(1060,202),effect="可移动1次")
        view = T.MapView(move_panel=T.MovePanel(options=[row],scrollable=True))
        p = T.Page(T.PageKind.MAP,payload=view)
        pending=T.Pending("move_mode",target=row.name,data={"want":row.name})
        d=policy_nodes.move_mode_panel(p,view,NS(llm_active=True),pending)
        self.assertEqual(d.action.kind,T.ActKind.SCROLL)
        self.assertIn("swipe 1060,350 1060,450",d.action.script)
        self.assertIsNone(row.uses_left)
        p.actions=parse.build_actions(p)
        p.texts=[T.OcrText("剩余1次",955,641),T.OcrText("装载后能够移动至相邻8格内任",1016,690)]
        self.assertEqual(policy_nodes.scroll_action(p,"move_panel_down").target,"move_panel_overlap")
        p.texts.pop(0)
        self.assertEqual(policy_nodes.scroll_action(p,"move_panel_down").target,"move_panel_down")

    def test_intermit_shield_is_only_ok_for_opening_movement_menu(self):
        a=T.Page(T.PageKind.MAP,hud=T.Hud(floor=3,ap=1,life=8,shield=9),
                 payload=T.MapView(template="f",template_fit="吻合",template_me=(3,3),
                                   player_xy=(640,445),utopia_outline=(3,-2,3)))
        a.actions=parse.build_actions(a)
        b=deepcopy(a)
        b.hud.shield=b.payload.utopia_outline=None
        board=dict(coverage=dict(complete=True),template="f",floor=3,ap=1,player=[3,3],
                   utopia=dict(outline=[6,1,3]))
        action=next(x for x in a.actions if x.kind==T.ActKind.OPEN_MOVE_PANEL)
        self.assertFalse(L.unchanged(a,b,action))
        self.assertTrue(L._open_move_only(a,b,action,board))
        for kind in (T.ActKind.SELECT_NODE,T.ActKind.GO,T.ActKind.SET_MOVE_MODE):
            act=deepcopy(action)
            act.kind=kind
            self.assertFalse(L._open_move_only(a,b,act,board))
        b.hud.shield=8
        self.assertFalse(L._open_move_only(a,b,action,board))
        b.hud.shield=None
        b.hud.ap=0
        self.assertFalse(L._open_move_only(a,b,action,board))

    def test_hire_refresh_keeps_current_prices_and_full_roster(self):
        p=T.Page(T.PageKind.HIRE,payload=T.HirePage("佩德洛",2,
            [T.HireCard("闪灵",4,same_class=1,xy=(800,330)),T.HireCard("酒神",4,xy=(1199,330))],
            ["闪灵","酒神"],refresh_cost=4,refresh_xy=(417,206)))
        action=next(a for a in parse.build_actions(p) if a.kind==T.ActKind.REFRESH)
        q=deepcopy(p)
        q.payload.affordable.reverse()
        q.payload.cards[0].same_class=None
        self.assertTrue(L.unchanged(p,q,action))
        q.payload.refresh_cost=8
        self.assertFalse(L.unchanged(p,q,action))
        q.payload.refresh_cost=4
        q.payload.cards[1].price=0
        self.assertFalse(L.unchanged(p,q,action))

    def test_lattice_identity(self):
        grid=T.GridMap(cells={(0,0):"★我",(1,0):"○",(2,0):"作战"},edges={((0,0),(1,0)),((1,0),(2,0))})
        text="全部连线(2条): [0]—[→1] [→1]—[→2]\n空节点(1个): ○[→1]\n本层连线核对 → ✓"
        nodes=[T.MapNode((2,0),"作战",T.NodeKind.BATTLE)]
        self.assertTrue(parse.checked_mapscan(text,grid,nodes))
        self.assertFalse(parse.checked_mapscan(text.replace("2条):","2条): [0]—[→1]"),grid,nodes))
        self.assertFalse(parse.checked_mapscan(text,grid,nodes*2))
        self.assertFalse(parse.checked_mapscan(text.replace("1个","2个"),grid,nodes))
        nodes[0].label="紧急作战"
        self.assertFalse(parse.checked_mapscan(text,grid,nodes))

    def test_quoted_reward_and_stale_count_after_event(self):
        st = T.RunState(floor=2, relics=["沙盘β", "童趣玩偶"])
        st.flags.update(relic_audit_active=True, relic_count_hud=1, relic_missing_check=[2,1,2])
        page = T.Page(T.PageKind.COLLECTIBLES, hud=T.Hud(floor=2),
                      payload=T.CollectiblesPage(["沙盘β"]))
        state.observe(st, page, 10)
        self.assertEqual(st.flags["relic_count_hud"], 1)
        page.payload.relics.append("“童趣玩偶”")
        state.observe(st, page, 11)
        self.assertNotIn("relic_count_hud", st.flags)
        self.assertEqual(st.relics, ["沙盘β", "童趣玩偶"])
        st.relics.append("“童趣玩偶”")
        page.hud.relic_count = 2
        state.observe(st, page, 12)
        self.assertEqual(st.flags["relic_count_hud"], 2)
        self.assertEqual(st.relics, ["沙盘β", "童趣玩偶"])

    def test_ledger_partial_then_two_reads(self):
        st=T.RunState(floor=3,relics=["沙盘β","林中小手"])
        st.flags.update(relic_audit_active=True,relic_count_hud=1,relic_audit_at=[3,1])
        pg=T.Page(T.PageKind.COLLECTIBLES,hud=T.Hud(floor=3,relic_count=1),
                  payload=T.CollectiblesPage(["沙盘β"]), info=["收藏品列表(1个在画面上):"])
        for names in (["沙盘β"],[],["沙盘β"]):
            pg.payload.relics=names
            self.assertFalse(state.reconcile_relic_panel(st,pg))
        self.assertTrue(state.reconcile_relic_panel(st,pg))
        self.assertEqual(st.relics,["沙盘β"])

    def test_copy_never_mutates_routes(self):
        leg=T.Leg("walk",(0,0),(1,0),[(1,0)],1)
        original=T.RoutePlan([leg],item_uses={"报废假肢":1})
        rows=[original]*8200
        ctx=NS(route_search_memo=NS(options=[]))
        with patch.object(L,"candidates",return_value=rows) as generate:
            L._options(ctx,None,"same",original,[])
            c=L._options(ctx,None,"same",original,[])
            c[1].legs[0].path.clear()
            c[1].item_uses.clear()
            self.assertEqual(original,L._options(ctx,None,"same",original,[])[1])
            generate.assert_called_once()
            L._options(ctx,None,"changed",original,[])
            self.assertEqual(generate.call_count,2)

    def test_blank_recruit(self):
        st=T.RunState()
        env=NS(state=st)
        st.flags["_unknown_streak"]=1
        st.decisions.append(T.DecisionRecord(1,"","recruit","act","确认招募 谬因",outcome="ok"))
        pg=T.Page(T.PageKind.UNKNOWN)
        self.assertEqual(engine.builtin(env,pg,None).action.script,"ready 1")
        pg.info=["未确认"]
        self.assertEqual(engine.builtin(env,pg,None).action.script,"ready 3")

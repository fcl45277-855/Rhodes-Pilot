"""Recreate the three map overlays and the item detail sequence without a game connection."""
import unittest
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

from bfpilot import engine, llm_decision as llm, parse, state, types as T


class PanelChecks(unittest.TestCase):
    def test_pond_edge_recovery_reasks_without_accepting_old_input(self):
        grid=T.GridMap(cells={(x,y):"○" for x in range(3) for y in range(3)})
        grid.cells[0,0]="★我"
        grid.edges={((x,y),(x+1,y)) for x in (0,1) for y in range(3)}
        grid.edges.update(((x,y),(x,y+1)) for x in (0,2) for y in (0,1))
        move=T.Action(T.ActKind.GO,"步行前往","失与得",xy=(1194,553),cost={"ap":1})
        board=dict(floor=7,template="黑潭三横道",coverage={"complete":True},player=[0,0],edges=sorted(grid.edges))
        node=T.SelectedNode(name="失与得",kind_text="事件",go_label="步行前往",go_cost=1,go_xy=move.xy)
        after=T.Page(T.PageKind.MAP,hud=T.Hud(ap=3,title="未萌生的摇篮"),actions=[move],
                     payload=T.MapView(player_xy=(540,242),grid=grid,selected=node,panel_covers_map=True))
        before=deepcopy(after)
        before.payload.grid.edges.remove(((2,0),(2,1)))
        check=lambda: llm.recovered_pond_panel(before,after,move,board)
        self.assertFalse(llm.unchanged(before,after,move,board))
        self.assertTrue(check())
        after.hud.ap=2
        self.assertFalse(check())
        after.hud.ap=3
        after.payload.selected.name="得偿所愿"
        self.assertFalse(check())

    def test_passive_text_requires_the_actual_notice(self):
        body="许愿的形式千奇百怪，而愿望本身却大同小异。"
        def selected(extra, notice):
            raw=f"""# scene=rogue_run texts=3
# info: 当前位置@591,242 | 地图网格: ★=我
# info: 已选节点: 事件·得偿所愿 — {body}{extra}{notice} | 加工品前往(行动力-1)@1185,553 | 点别的节点可改选
{body}@991,232
{extra}?@1185,310
{notice}@1071,490"""
            return parse.classify(parse.parse_see(raw)).payload.selected.desc
        self.assertEqual(selected("顺","将激活概念体"),body+"将激活概念体")
        self.assertEqual(selected("","Q将激活概念体"),body+"将激活概念体")
        self.assertNotEqual(selected("","不将激活概念体"),body+"将激活概念体")

    def test_duel_flavour_text_only(self):
        a=dict(name="搏杀",kind_text="作战",go_label="出发前往",desc="选择对手讲行战斗.失败不会扣除目标生命值")
        b=dict(a,desc="选择对手进行战斗，失败不会扣除目标生命值")
        self.assertTrue(llm.same_fields(a,b))
        self.assertFalse(llm.same_fields(a,dict(b,desc=b["desc"].replace("不会","会"))))

    def test_uncertain_life_requires_a_new_read(self):
        a=NS(see=NS(raw="地图网格: 目标生命值",texts=[T.OcrText("9",202,43)]))
        b=NS(see=NS(raw="地图网格: 目标生命8/8",texts=[T.OcrText("9",202,43)]))
        client=NS(observe=Mock(side_effect=[a,b]))
        self.assertIs(engine._settled_observation(NS(mode="live",client=client)),b)

    def test_new_load_clears_retry_counter(self):
        st=T.RunState(floor=3)
        st.counters["llm_load_recheck"]=1
        state.apply_memo(st,{"loaded_verified":True},934)
        self.assertEqual(st.loaded_verified_step,934)
        self.assertNotIn("llm_load_recheck",st.counters)

    def test_multiple_real_awards_and_one_stuck_detail(self):
        st=T.RunState(floor=3)
        d=T.Decision(T.DecisionKind.ACT,action=T.Action(T.ActKind.CLOSE,"关闭"))
        def popup(name):
            page=T.Page(T.PageKind.POPUP,payload=T.PopupPage(T.PopupKind.ITEM_DETAIL,text=name+"：说明"))
            return engine._cap_oscillation(st,page,d).kind
        for i in range(engine.OSC_WINDOW+1):
            self.assertEqual(popup(f"不同物品{i}"),T.DecisionKind.ACT)
        st.flags.clear()
        for _ in range(engine.OSC_WINDOW-1):
            self.assertEqual(popup("同一物品"),T.DecisionKind.ACT)
        self.assertEqual(popup("同一物品"),T.DecisionKind.STOP)

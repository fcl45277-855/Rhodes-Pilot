"""Regression cases from the second visit to 受害者腐殖."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from bfpilot import inventory_context as ic, llm_decision as ll, parse, state, types as T


class FloorReceipts(unittest.TestCase):
    def test_event_confirmation_requires_balance_after_one_frame_omission(self):
        item = T.EventOption(1, "搬一个大桶", "获得显圣吊坠", xy=(766,117), selected=True)
        view = T.EventPage("无人商店", [item], confirm_xy=(1192,230))
        a = T.Page(T.PageKind.EVENT, hud=T.Hud(floor=5, life=11, ingots=6), payload=view)
        a.actions, a.signature = parse.build_actions(a), parse.page_signature(a)
        confirm = next(i for i in a.actions if i.kind == T.ActKind.EVENT_CONFIRM)
        blink = replace(a, hud=replace(a.hud, ingots=None))
        self.assertTrue(ll._hud_omission(a, blink, confirm))
        self.assertFalse(ll.unchanged(a, blink, confirm))
        self.assertTrue(ll.unchanged(a, a, confirm))
        for changed in (replace(a, hud=replace(a.hud, ingots=0)),
                        replace(blink, hud=replace(blink.hud, life=10)),
                        replace(blink, payload=replace(view, options=[replace(item, effect="消耗4锭")]))):
            self.assertFalse(ll._hud_omission(a, changed, confirm))
            self.assertFalse(ll.unchanged(a, changed, confirm))

    def test_same_shop_ocr_reorder_and_caption(self):
        def page(items, keeper=""):
            view = T.ShopPage("诡意行商", keeper=keeper, kind="strange", ingots=21, items=items,
                              affordable=[i.name for i in items], next_row=["绿叶菜罐头"])
            p = T.Page(T.PageKind.SHOP, hud=T.Hud(floor=4, ingots=21), payload=view)
            p.actions, p.signature = parse.build_actions(p), parse.page_signature(p)
            return p
        a = T.ShopItem("狙击招募券", 4, xy=(1125,252))
        b = T.ShopItem("特种招募券", 4, xy=(920,251))
        before = page([a,b], "古怪商人坎诺特")
        for action in (next(t for t in before.actions if t.kind==k)
                       for k in (T.ActKind.SCROLL, T.ActKind.BUY)):
            self.assertTrue(ll.unchanged(before, page([replace(b, xy=(921,252)),a]), action))
            self.assertFalse(ll.unchanged(before, page([replace(b, price=8),a]), action))
            self.assertFalse(ll.unchanged(before, page([replace(b, xy=a.xy),replace(a, xy=b.xy)]), action))
            self.assertFalse(ll.unchanged(before, page([b,a],"机械师"), action))

    def test_panel_needs_a_full_recovered_topology_to_request_another_read(self):
        board = dict(player=[3,4],coverage=dict(complete=True),template="floor-4-08",
                     nodes=[dict(cell=[3,4]),dict(cell=[3,3], detail=dict(name="长刀寒夜"))],
                     edges=[[[3,3],[3,4]]])
        view = T.MapView(template_me=(3,4), template="floor-4-08", template_fit="吻合",
                         panel_covers_map=True, player_xy=(576,545),
                         floor_grid=T.GridMap(cells={(0,0):"★我",(0,-1):"紧急作战"},edges={((0,-1),(0,0))}),
                         selected=T.SelectedNode(name="长刀寒夜",go_cost=1,go_label="加工品前往"))
        x = T.Page(T.PageKind.MAP, payload=replace(view,template_fit="基本吻合"), hud=T.Hud(floor=4,ap=2))
        y = replace(x,payload=view)
        action = SimpleNamespace(kind=T.ActKind.GO)
        p = T.Pending("hop","长刀寒夜",dict(dst=[3,3]))
        self.assertTrue(ll._restored_map_panel(x,y,action,board,p))
        self.assertFalse(ll._restored_map_panel(x,replace(y,hud=T.Hud(floor=4,ap=1)),action,board,p))
        board["edges"] = []
        self.assertFalse(ll._restored_map_panel(x,y,action,board,p))

    def test_battle_description_punctuation_only(self):
        node = dict(kind_text="紧急作战", name="长刀寒夜", go_label="加工品前往",
                    go_cost=0, desc="更迭这个愚蠢的王朝。场地中有能预警雪崩的<圣女像>，将激活概念体")
        other = dict(node, desc=node["desc"].replace("。", ""))
        self.assertTrue(ll.same_fields(node, other))
        self.assertFalse(ll.same_fields(node, dict(other, go_cost=1)))
        self.assertFalse(ll.same_fields(node, dict(other, name="败叶")))
        self.assertFalse(ll.same_fields(node, dict(other, desc=other["desc"][:-6])))
        self.assertFalse(ll.same_fields(dict(node, desc="需1。5锭"), dict(node, desc="需15锭")))

    def test_highlighted_ticket_must_not_toggle_off(self):
        from bfpilot import agent_actions
        st = T.RunState(pending=T.Pending("recruit", "", dict(
            ticket="近卫招募券", special_selected=True, slot=[543,134])))
        def choices(tickets):
            line = "干员特别招募(用留存的券): " + tickets + " | 去招募@953,583 | 离开@1237,583"
            page = parse.classify(parse.parse_see("# scene=rogue_run texts=0\n# info: " + line))
            return [d.action.target for d in agent_actions.tickets(page, SimpleNamespace(state=st))]
        self.assertEqual(choices("近卫招募券@542,134"), ["去招募","离开"])
        self.assertNotIn("去招募", choices("近卫招募券@542,334"))
        self.assertNotIn("去招募", choices("辅助招募券@542,134"))
        self.assertNotIn("去招募", choices("近卫招募券@542,134 | 近卫招募券@544,134"))

    def test_item_move_needs_actual_arrival(self):
        board = dict(run_id="same",floor=4,ap=5,player=[7,3],coverage={"complete":True},template="floor-4-08",
                     nodes=[dict(cell=[6,1],label="作战",visible=True,detail=dict(name="取景胜地"))])
        st = T.RunState(run_id="same",floor=4,flags={"llm_last_map":board,
            "_last_go":dict(floor=4, step=1462,mode="标准引擎",purpose="visit",cell=[6,4],kind="得偿所愿")})
        view = T.MapView(template_me=(7,3),template="floor-4-08",template_fit="吻合",panel_covers_map=True,
                         grid=T.GridMap(cells={(-1,-2):"作战"}),
                         selected=T.SelectedNode(name="得偿所愿",go_cost=1,go_label="加工品前往"))
        x = T.Page(T.PageKind.MAP,payload=view,hud=T.Hud(floor=4,ap=5,move_mode="item"))
        self.assertTrue(state.unspent_item_hop(st,x,1464))
        self.assertFalse(state.unspent_item_hop(st,replace(x,hud=replace(x.hud,ap=4)),1464))
        self.assertFalse(state.unspent_item_hop(st,replace(x,payload=replace(view,template_me=(6,4))),1464))
        y = replace(x,payload=replace(view,grid=T.GridMap(cells={(-1,-2):"○"})))
        action = SimpleNamespace(kind=T.ActKind.GO)
        p = T.Pending("hop","得偿所愿",dict(dst=[6,4]))
        self.assertTrue(ll._flickering_distant_label(x,y,action,board,p))
        p.data["dst"] = [6,1]
        self.assertFalse(ll._flickering_distant_label(x,y,action,board,p))

    def test_shifted_rewards_require_new_decision(self):
        take = SimpleNamespace(kind=T.ActKind.TAKE)
        def frame(values):
            return T.Page(T.PageKind.LOOT, hud=T.Hud(floor=7), payload=T.LootPage(entries=[
                T.LootEntry(str(v), "收下", (158+i*264, 540), "ingots" if isinstance(v,int) else "other",
                            v if isinstance(v,int) else None) for i,v in enumerate(values)]))
        a, b = frame([7,5,"抉择","生命"]), frame([5,"抉择","生命","鸭力板","先锋券"])
        self.assertTrue(ll._shifted_battle_loot(a,b,take))
        self.assertFalse(ll._shifted_battle_loot(a,a,take))
        self.assertFalse(ll._shifted_battle_loot(a,frame([5,"抉择","希望"]),take))
        self.assertFalse(ll._shifted_battle_loot(a,b,SimpleNamespace(kind=T.ActKind.LEAVE)))

    def test_missing_refresh_fee_does_not_allow_refresh(self):
        h = parse.parse_hire(["应急雇佣(佩德洛) 剩余2次: X 2锭@926,169 | 缄默德克萨斯 0锭@774,287",
                              "买得起: X 缄默德克萨斯 | 刷新(花费4锭)@417,206"])
        self.assertEqual(h.affordable, ["缄默德克萨斯"])
        self.assertEqual(len(h.cards), 1)
        before = T.Page(T.PageKind.HIRE, hud=T.Hud(ingots=17), payload=h)
        after = replace(before, payload=replace(h, refresh_cost=None))
        scroll = T.Action(T.ActKind.SCROLL, "查看下方雇佣价格")
        self.assertTrue(ll.unchanged(before,after,scroll))
        self.assertFalse(ll.unchanged(before,after,T.Action(T.ActKind.REFRESH,"刷新")))
        after.payload.cards = [replace(h.cards[0],price=2)]
        self.assertFalse(ll.unchanged(before,after,scroll))

    def test_reject_uncommitted_hire_only(self):
        st = T.RunState(squad=[T.OperatorEntry(name=n, source="hire", hired=True, joined_step=s)
                               for n,s in [("冻河",1407), ("缄默德克萨斯",1414)]])
        st.decisions.append(T.DecisionRecord(1414,"","hire","act","确认雇佣 缄默德克萨斯 0锭",outcome="ok"))
        st.counters.update(hires=2)
        hp = T.HirePage("佩德洛",2,[T.HireCard("缄默德克萨斯",0)])
        st.flags["hire_attempt"] = dict(name="缄默德克萨斯", step=1414, left=2, keeper="佩德洛")
        self.assertTrue(state._recheck_hire(st,hp,1415))
        self.assertFalse(state._recheck_hire(st,hp,1416))
        self.assertEqual([o.name for o in st.squad], ["冻河"])
        self.assertEqual(st.counters["hires"], 1)

    def test_named_reward_preserves_cost_without_guessing(self):
        for text, name in (("获得1件收藏品 ·洁白的舞鞋","洁白的舞鞋"),
                           ("获得1件收藏品 “鸡尾酒针”","鸡尾酒针"),
                           ("消耗随机2件加工品，获得收藏品追忆 ·追忆","追忆"),
                           ("获得收藏品同行者 ·同行者","同行者"), ("获得1件收藏品",None),
                           ("获得收藏品追忆碎片",None)):
            result = ic._event_offer(T.EventOption(1,"选项",text),ic._catalog(T.DB_URI),[])
            self.assertEqual(result["effect"],text)
            self.assertEqual(result.get("reward",{}).get("canonical"),name)
            if name:
                self.assertTrue(result["reward"]["effect"])

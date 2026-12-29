"""Host movement is independent of route rankings and retained plans."""
from unittest import TestCase
from unittest.mock import patch
from types import SimpleNamespace
from bfpilot import agent_move, route, types as T, engine, autoreplay


class AgentMoves(TestCase):
    def test_only_the_authorized_unchanged_hop_survives_equipping(self):
        ns = SimpleNamespace
        pending = ns(kind="move_mode",target="标准引擎",data=dict(want="标准引擎",stage="open"))
        ctx = ns(step=10,llm_active=True,llm_session=dict(id="session",mode="agent",turns=2),
                 state=ns(pending=pending,run_id="run"))
        page = ns(kind=T.PageKind.MAP,hud=ns(floor=5,ap=3,life=7,move_mode="item"))
        item = dict(name="标准引擎",usable=True,uses_left=1)
        location = dict(cell=[8,1],detail=dict(name="秘境行商"),last_seen_step=10)
        terms = dict(mode=item["name"],dst=[8,1],expect_cost=1,ap_left=2)
        board = dict(step=10,run_id="run",coverage=dict(complete=True),ap=3,player=[7,0],
                     nodes=[location],edges=[[[7,0],[8,0]]],movement=dict(items=[item]),
                     chosen_move=dict(terms,target="秘境行商"))
        def load():
            return agent_move.load_order(ctx,page,board,ns(pending=pending))
        with patch.dict(item, uses_left=True):
            self.assertIsNone(load())
        order = load()
        self.assertIsNotNone(order)
        ctx.step += 1
        env = ns(move_order=order)
        agent_move.bind_order(env,ctx,page,True)
        self.assertIsNone(env.move_order)
        select = dict(kind="set_move_mode",target=item["name"],terms=dict(want=item["name"]),
                      details=dict(loaded=False,uses_left=1))
        self.assertIs(agent_move.equipment(ctx,[select]),select)
        with patch.dict(select["details"],uses_left=2):
            self.assertIsNone(agent_move.equipment(ctx,[select]))
        pending.data.update(stage="closing",sets=1,loaded_name=item["name"],loaded_uses=1)
        location["last_seen_step"] += 1
        board["step"] += 1
        move = dict(kind="select_node",target="秘境行商",terms=terms)
        rebound = lambda: agent_move.rebind(ctx,page,board,[move])
        self.assertIs(rebound(),move)
        with patch.dict(pending.data, opens=1, reverified=False):
            del pending.data["sets"]
            self.assertIs(rebound(),move)
            for changes in (dict(loaded_uses=2),dict(reverified=True),dict(opens=2),dict(sets=2)):
                with patch.dict(pending.data,changes):
                    self.assertIsNone(rebound())
            with patch.object(page.hud,"ap",2):
                self.assertIsNone(rebound())
            self.assertIsNone(agent_move.rebind(ctx,page,board,[move,move]))
        for mapping, changes in [(item,dict(uses_left=2)),(terms,dict(expect_cost=0)),
                                 (location["detail"],dict(name="作战")),(board,dict(edges=[])),
                                 (pending.data,dict(loaded_name="报废假肢"))]:
            with patch.dict(mapping,changes):
                self.assertIsNone(rebound())
        with patch.object(page.hud,"life",6):
            self.assertIsNone(rebound())
        for key,value in (("turns",3),("id","changed")):
            with patch.dict(ctx.llm_session,{key:value}):
                agent_move.bind_order(ns(move_order=order),ctx,page,True)
                self.assertIsNone(ctx.move_order)
        agent_move.bind_order(ns(move_order=order),ctx,page,False)
        self.assertIsNone(ctx.move_order)

    def test_selected_hop_only_same_ap_mode_target_and_immediate_step(self):
        from bfpilot.llm_decision import _confirmed_move, same_fields
        ns = SimpleNamespace
        dst = [2,1]
        data = dict(mode="气垫底座",dst=dst,cell=dst,expect_cost=1,expect_go="加工品前往",final=True)
        ctx = ns(step=81, state=ns(pending=ns(kind="hop",data=dict(data,stage="select"))))
        board = dict(planning="agent",floor=7,step=80,ap=3,template="黑潭十六格",
                     coverage={"complete":True},chosen_move=dict(data,target="得偿所愿"))
        go = ns(kind=T.ActKind.GO,xy=(1183,553),meta=data,guards=["加工品前往"],
                target="得偿所愿",cost={"ap":1})
        proposed = ns(action=go,pending=ns(kind="hop",data=dict(data,stage="go")),cites=[])
        sel = ns(name="得偿所愿",go_label="加工品前往",go_cost=1,go_xy=go.xy,unreachable=False)
        page = ns(hud=ns(floor=None,title="未萌生的摇篮",ap=3,move_mode="item"),
                  payload=ns(selected=sel),actions=[go])
        self.assertTrue(_confirmed_move(page,ctx,proposed,board))
        for obj,key,value in ((sel,"name","失与得"),(sel,"go_cost",2),(ctx,"step",82),
                              (page.hud,"ap",2),(page.hud,"move_mode","walk"),(page.hud,"title","血色空脉")):
            with patch.object(obj,key,value):
                self.assertFalse(_confirmed_move(page,ctx,proposed,board))
        opt = dict(index=2,selected=True,title="用这个会更好吗",effect="紧急逃生座椅(可移动1次）")
        self.assertTrue(same_fields(opt,dict(opt,effect="紧急逃生座椅(可移动1次)")))
        self.assertFalse(same_fields(opt,dict(opt,effect="紧急逃生座椅(可移动2次)")))
        self.assertFalse(same_fields(opt,dict(opt,effect="试作外骨骼(可移动1次)")))

    def setUp(self):
        k = T.NodeKind
        self.here, self.shop, self.boss, self.secret = (2, 2), (2, 3), (2, 4), (2, 0)
        self.g = T.FloorGraph({c:T.GNode(c,kind,kind.value) for c,kind in [
            (self.here,k.SECRET_SHOP),(self.shop,k.STRANGE_SHOP),
            (self.boss,k.BOSS),(self.secret,k.UNKNOWN_SECRET)]},
            {self.here:{self.shop},self.shop:{self.here,self.boss},
             self.boss:{self.shop}, self.secret:set()}, self.here,T.Anchor(self.here))
        self.req = T.PlanRequest(ap=2, exits={self.boss:T.ExitGoal(k.BOSS,1)},
            items=[T.CarriedItem(name,1,T.MOVE_ITEMS[name]) for name in ("重弹簧","报废轮子","结构性原理")])
        self.board = {"coverage":{"missing_details":[]}}

    def moves(self):
        with patch.object(route,"plan",side_effect=AssertionError), \
                patch.object(route._Planner,"expand",side_effect=AssertionError), \
                patch.object(route._Planner,"finishes",side_effect=AssertionError):
            rows, legs = agent_move.options(self.g,self.req,self.board)
        self.assertTrue(all("score" not in c and "legs" not in c for c in rows))
        return {(l.mode,l.dst):l.ap for l in legs.values()}

    def test_only_one_edge_or_one_item(self):
        moves = self.moves()
        self.assertEqual(moves["walk",self.shop],1)
        self.assertNotIn(("walk",self.boss),moves)
        self.assertNotIn(("walk",self.secret),moves)
        self.assertEqual(moves["重弹簧",self.secret],0)
        self.assertEqual(moves["报废轮子",self.boss],1)

    def test_counts_and_gates(self):
        self.req.forbidden.add(self.secret)
        self.board["excluded_movers"] = ["重弹簧"]
        self.req.items[-1].uses_left = 0
        moves = self.moves()
        self.assertFalse(any(mode in ("重弹簧","结构性原理") or cell==self.secret for mode,cell in moves))
        self.req.ap = 1
        self.g.player = self.shop
        self.assertEqual(self.moves(),{("walk",self.boss):1,("报废轮子",self.boss):1})
        self.req.ap = 0
        self.assertFalse(self.moves())

    def test_zero_ap_cost_and_reward_appear_without_a_route_recommendation(self):
        ctx = SimpleNamespace(state=T.RunState(floor=2), pd={})
        self.board["movement"] = {}
        self.req.ap = 1
        agent_move._compare_hunt(ctx, self.req, self.board)
        self.assertNotIn("hunt_review", self.board)
        self.req.allow_no_exit = True
        before = self.moves()
        with patch.object(route, "plan", side_effect=AssertionError):
            agent_move._compare_hunt(ctx, self.req, self.board)
            rows, _ = agent_move.options(self.g,self.req,self.board)
        self.assertEqual(before, self.moves())
        self.assertEqual(set(self.board["hunt_review"]), {"allowed", "boss", "tradeoff", "check"})
        for row in rows:
            x = row["terms"]
            self.assertEqual(x.get("zero_ap_without_exit", False), x["ap_left"] == 0 and not x["exit"])
        fresh = {"movement": {}}
        self.req.black_pond = True
        agent_move._compare_hunt(ctx, self.req, fresh)
        self.assertTrue(fresh["movement"]["black_pond"])
        self.assertNotIn("hunt_review", fresh)

    def test_first_floor_last_step_only_spare_jump_to_verified_exit(self):
        ctx = SimpleNamespace(state=T.RunState(floor=1, target_ending="II", squad_name="文明开化分队"))
        jump = T.CarriedItem("结构性原理",3,T.MOVE_ITEMS["结构性原理"],max_spend=0)
        self.g.nodes[self.boss].kind = T.NodeKind.DEAD_END
        req = self.req
        req.items, req.ap, req.allow_no_exit = [jump], 1, False
        req.exits = {c:T.ExitGoal(T.NodeKind.DEAD_END,1) for c in (self.boss, self.secret)}
        def targets():
            updated = agent_move.request(self.g,ctx,req,{})
            return [tuple(c["terms"]["dst"]) for c in agent_move.options(self.g,updated,self.board)[0]
                    if c["terms"]["mode"] == jump.name]
        self.assertEqual(targets(), [self.boss])
        self.assertEqual(jump.max_spend,0)
        for obj, key, value in ((jump,"uses_left",2),(req,"ap",2),(req,"allow_no_exit",True),
                                (req,"forbidden",{self.boss}), (req,"black_pond",True),
                                (ctx.state,"target_ending","I"), (req,"item_never",{jump.name:{self.boss}})):
            with patch.object(obj,key,value,create=True):
                self.assertEqual(targets(),[])

    def test_last_shop_jump_with_verified_ending_ii_return(self):
        ctx = SimpleNamespace(state=T.RunState(floor=5, target_ending="II",
                              relics=["沙盘α", "沙盘β"]))
        fate = self.g.nodes[self.boss]
        fate.kind, fate.badge = T.NodeKind.FATE, "人形"
        self.req.exits = {self.boss: T.ExitGoal(T.NodeKind.FATE, 1)}
        name = "坎诺特的触须"
        tentacle = T.CarriedItem(name, 1, T.MOVE_ITEMS[name], max_spend=0)
        jump = self.req.items[-1]
        base = self.req
        base.items = [tentacle, jump]
        def shops():
            self.req = agent_move.request(self.g, ctx, base, {})
            return [c for mode, c in self.moves() if mode == name]
        self.assertEqual(shops(), [self.shop])
        self.assertEqual(tentacle.max_spend, 0)
        for obj, key, value in ((base, "ap", 1), (base, "black_pond", True),
                                (ctx.state, "relics", ["沙盘β"]), (fate, "badge", None),
                                (jump, "uses_left", 0), (base, "forbidden", {self.shop}),
                                (base, "item_never", {jump.name: {self.boss}})):
            with patch.object(obj, key, value, create=True):
                self.assertEqual(shops(), [])

    def test_spare_jump_last_ap_only_for_known_floor_three_boss(self):
        ctx = SimpleNamespace(state=T.RunState(floor=3, target_ending="II",relics=["沙盘α","沙盘β"]))
        boss = self.g.nodes[self.boss]
        boss.detail = T.NodeDetail(label="险路恶敌",name="光荣远征")
        jump = T.CarriedItem("结构性原理",2,T.MOVE_ITEMS["结构性原理"],max_spend=0)
        old = self.req
        old.items, old.ap = [jump], 1
        def targets():
            self.req = agent_move.request(self.g,ctx,old,{})
            return [cell for mode,cell in self.moves() if mode == jump.name]
        self.assertEqual(targets(),[self.boss])
        self.assertEqual(jump.max_spend,0)
        for obj,key,value in ((jump,"uses_left",1),(boss,"visited",True),(boss,"detail",None),
                              (ctx.state,"relics",["沙盘α"]),(old,"black_pond",True),
                              (old,"item_never",{jump.name:{self.boss}})):
            with patch.object(obj,key,value,create=True):
                self.assertFalse(targets())

    def test_two_steps_with_agor_and_confirmed_boss_return(self):
        ctx = SimpleNamespace(state=T.RunState(floor=3, target_ending="II",
            parts=[T.PartEntry("涂装阿戈尔")]))
        node = self.g.nodes[self.shop]
        node.kind = T.NodeKind.LOSS_GAIN
        node.detail = T.NodeDetail(label="失与得",name="失与得")
        self.g.nodes[self.boss].detail = T.NodeDetail(label="险路恶敌",name="狂热敬虔")
        jump = T.CarriedItem("结构性原理",2,T.MOVE_ITEMS["结构性原理"],max_spend=0)
        leg = T.CarriedItem("试作外骨骼",1,T.MOVE_ITEMS["试作外骨骼"])
        old = self.req
        old.items = [jump,leg]
        def targets():
            self.req = agent_move.request(self.g,ctx,old,{})
            return [cell for mode,cell in self.moves() if mode == jump.name]
        self.assertEqual(targets(),[self.shop])
        self.assertEqual(jump.max_spend,0)
        for obj,key,value in ((leg,"uses_left",0),(jump,"uses_left",1),(node,"visited",True),
                              (ctx.state,"parts",[]),(self.g.nodes[self.boss],"detail",None)):
            with patch.object(obj,key,value):
                self.assertFalse(targets())

    def test_ending_two_last_step_seat_is_an_optional_exit(self):
        seat = "紧急逃生座椅"
        ctx = SimpleNamespace(state=T.RunState(floor=1, target_ending="II"))
        end = T.NodeKind.DEAD_END
        self.g.nodes[self.boss].kind = end
        self.req.exits = {self.boss:T.ExitGoal(end,1)}
        self.req.items = [T.CarriedItem(seat,1,T.MOVE_ITEMS[seat],max_spend=0,exit_only=True)]
        self.req.allow_no_exit = True
        self.req.ap = 1
        old = self.req
        self.req = agent_move.request(self.g, ctx, old, {})
        self.assertEqual(self.moves(), {("walk",self.shop):1, (seat,self.boss):1})
        self.assertEqual(old.items[0].max_spend, 0)
        self.board["excluded_movers"] = [seat]
        self.assertNotIn((seat,self.boss),self.moves())
        self.board["excluded_movers"] = []
        for floor, ending, count in [(5,"II",1),(1,"I",1),(1,"II",0)]:
            ctx.state.floor,ctx.state.target_ending = floor,ending
            old.items[0].uses_left = count
            self.req = agent_move.request(self.g,ctx,old,{})
            self.assertNotIn((seat,self.boss),self.moves())

    def test_spare_pack_needs_boss_jump(self):
        ctx = SimpleNamespace(state=T.RunState(floor=5,target_ending="I"))
        jet = "一次性喷气背包"
        self.req.items[0] = T.CarriedItem(jet,1,T.MOVE_ITEMS[jet],exit_only=True)
        self.req = agent_move.request(self.g,ctx,self.req,{})
        self.assertEqual(self.moves()[jet,self.secret],0)
        self.req.items[0].exit_only = True
        self.req.items[-1].uses_left = 0
        self.req = agent_move.request(self.g,ctx,self.req,{})
        self.assertNotIn((jet,self.secret),self.moves())

    def test_no_direction_only_for_learned_cat(self):
        raw = dict(n=1,type="summon",owner="酒神",operator="本能的召唤",tile=[4,3],
                   placement="single_drag",direction="none",trigger={"kills":22})
        sample = dict(replay_status="learning_only",steps=[raw])
        steps,errors = autoreplay.steps_from_user_confirmed(sample,{})
        self.assertFalse(errors)
        self.assertIsNone(steps[0].direction)
        self.assertTrue(autoreplay.steps_from_user_confirmed(dict(steps=[raw]),{})[1])
        raw["owner"]="机械师"
        self.assertTrue(autoreplay.steps_from_user_confirmed(sample,{})[1])

    def test_life_one_requires_blue_stem_and_top(self):
        import numpy as np
        img = np.zeros((720,1280,3),dtype="uint8")
        blue = [220,145,0]
        img[34:52,184:187] = blue
        self.assertFalse(engine._single_life_glyph(img))
        img[37:40,180:185] = blue
        self.assertTrue(engine._single_life_glyph(img))
        img[34:52,168:172] = blue
        self.assertFalse(engine._single_life_glyph(img))

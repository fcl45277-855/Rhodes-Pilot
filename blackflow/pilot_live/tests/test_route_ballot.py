"""Offline route selection. Synthetic maps only."""
import json
from unittest import TestCase
from unittest.mock import patch

from bfpilot import llm_decision as llm, route, route_ballot, route_review, types as T, policy_nodes
from guide import decisions

K = T.NodeKind


def example():
    start, end = (0, 0), (2, 2)
    nodes = {}
    for x in range(3):
        for y in range(3):
            c = x, y
            kind = K.PLAYER if c == start else K.DEAD_END if c == end else K.BATTLE
            nodes[c] = T.GNode(c, kind, kind.value)
    adj = {a:{b for b in nodes if abs(a[0]-b[0])+abs(a[1]-b[1])==1} for a in nodes}
    g = T.FloorGraph(nodes, adj, start, T.Anchor(start))
    req = route.MapPlanRequest(ap=6,values={c:10 for c in nodes if c not in (start,end)},
                                exits={end:T.ExitGoal(K.DEAD_END,50)})
    board = dict(player=start,ap=6,nodes=[dict(cell=c,kind=n.kind.value) for c,n in nodes.items()])
    return g,req,board


class PanelAdvice(TestCase):
    def panel(self, stage, *, mode="agent", hard=None, cost=1):
        st = T.RunState(mode="fixture", floor=2, ap=6)
        st.squad = [T.OperatorEntry("予愿安洁莉娜", promoted=True)]
        ctx = T.Ctx(st, T.PilotConfig(), None, None)
        ctx.llm_session = {"mode": mode}
        sel = T.SelectedNode("作战", stage, go_label="步行前往", go_cost=cost, go_xy=(900, 500))
        view = T.MapView(selected=sel)
        page = T.Page(kind=T.PageKind.MAP, payload=view, hud=T.Hud(floor=2, ap=6))
        pend = T.Pending("hop", target=stage, data=dict(stage="select", label=stage,
                         cell=[1, 0], kind=K.BATTLE.value, purpose="visit", expect_go="步行前往",
                         expect_cost=1), ttl=3)
        with patch.object(policy_nodes, "map_vars", return_value={}), \
             patch.object(policy_nodes, "battle_verdict", return_value=("skip", "队伍缺少对策")), \
             patch.object(policy_nodes, "cobble_block", return_value=hard):
            return ctx, policy_nodes.hop_step(page, view, ctx, pend)

    def test_agent_can_decline_after_reading_advice(self):
        for stage in ("强买强卖", "木本玉米"):
            ctx, d = self.panel(stage)
            self.assertTrue(hasattr(ctx, "agent_menu"), d.reason)
            go, close = ctx.agent_menu
            self.assertEqual(go.action.kind, T.ActKind.GO)
            self.assertIn("队伍缺少对策", go.action.meta["battle_advice"])
            self.assertEqual(go.action.cost, {"ap": 1})
            self.assertNotIn("flags.battle_stage_refused", go.memo)
            self.assertEqual(close.action.kind, T.ActKind.CLOSE_PANEL)
            self.assertTrue(close.clear_pending)
            self.assertEqual(close.memo["flags.battle_stage_refused"], stage)

    def test_advice_never_overrides_hard_checks_or_script_mode(self):
        for kwargs in (dict(mode="script"), dict(hard="缺少必要对策"), dict(cost=2)):
            ctx, d = self.panel("木本玉米", **kwargs)
            self.assertFalse(hasattr(ctx, "agent_menu"))
            self.assertEqual(d.kind, T.DecisionKind.STOP)


class RouteBallot(TestCase):
    def test_shop_glare_cannot_change_stock_or_move_the_target(self):
        from dataclasses import replace
        a = T.Action(kind=T.ActKind.BUY,label="买 融雪",target="融雪",xy=(1128,252))
        p = T.ShopPage(name="机械师的园圃",tab="buy",ingots=18,buy_tab_xy=(1175,134))
        page = T.Page(kind=T.PageKind.SHOP,payload=p,actions=[a],hud=T.Hud(ingots=18))
        fresh = replace(page,payload=replace(p,buy_tab_xy=(1169,134),sell_tab_xy=(1029,134)))
        self.assertTrue(llm.unchanged(page,fresh,a))
        self.assertFalse(llm.unchanged(page,replace(fresh,hud=T.Hud(ingots=8)),a))
        self.assertFalse(llm.unchanged(page,replace(fresh,actions=[]),a))
        self.assertFalse(llm.unchanged(page,replace(fresh,actions=[replace(a,xy=(920,252))]),a))

    def test_duplicate_engine_with_one_unread_count_is_reserved(self):
        st = T.RunState(floor=3, parts=[T.PartEntry("标准引擎", uses_left=3),
            T.PartEntry("标准引擎"), T.PartEntry("结构性原理", uses_left=3),
            T.PartEntry("报废假肢", uses_left=1)])
        ctx = T.Ctx(st, T.PilotConfig(), None, None)
        ctx.llm_active = True
        self.assertEqual(policy_nodes.ambiguous_movers(ctx), {"标准引擎"})
        self.assertEqual(policy_nodes.carried_items(ctx), [("结构性原理",3),("报废假肢",1)])
        self.assertIsNone(st.parts[1].uses_left)
        st.parts.pop(0)
        self.assertFalse(policy_nodes.ambiguous_movers(ctx))

    def test_hunt_question_is_a_model_choice_only_with_an_active_session(self):
        pn = policy_nodes
        ctx = T.Ctx(T.RunState(floor=3), T.PilotConfig(), None, None)
        rule = {"allow": True, "ask_user_if": "boss=='光荣远征'"}
        def read():
            return pn.hunt_pref(3,ctx,dict(boss="光荣远征"))
        with patch.object(pn.pe,"pd_get",return_value=rule), \
             patch.object(pn.pe,"cond",return_value=(True,[])), \
             patch.object(pn,"hunt_tradeoff",return_value="下层少一点行动力"), \
             patch.object(pn,"hunt_allowed",return_value=(True,"可比较")) as allowed:
            self.assertFalse(read().allowed)
            ctx.llm_active = True
            ctx.llm_session = {"mode":"agent"}
            choice = read()
            self.assertTrue(choice.allowed)
            self.assertTrue(choice.ask)
            self.assertNotIn("hunt_ack_f3",ctx.state.flags)
            allowed.return_value = (False,"本层禁用")
            self.assertFalse(read().allowed)
            allowed.return_value = (True,"可比较")
            ctx.state.flags["hunt_ack_f3"] = False
            self.assertFalse(read().allowed)

    def test_leg_payload_matches_generic_clean_and_never_aliases(self):
        g, req, _ = example()
        leg = T.Leg("walk", (0,0), (0,2), [(0,1),(0,2)], 2, "visit", 9.5)
        for value in (9.5, 0, float("-inf")):
            leg.value = value
            self.assertEqual(llm._leg_fields(leg), llm.clean(leg))
        copy = llm._leg_fields(leg)
        copy["path"][0][0] = 8
        self.assertEqual(leg.path[0], (0,1))
        self.assertEqual(llm._leg_fields(leg)["path"][0], [0,1])

    def test_growth_planner_per_search_and_cash_per_route(self):
        from dataclasses import replace
        g, req, _ = example()
        req = replace(req, growth=route.GrowthBudget(1, 5, 0, 1, 1))
        escape = replace(req, growth=replace(req.growth, cash=2))
        plans = [T.RoutePlan(legs=[T.Leg("walk", (0,0), (0,1), [(0,1)], 1)]) for _ in range(4)]
        expected = [llm.describe(g, escape if i%2 == 0 else req, p, i) for i,p in enumerate(plans,1)]
        with patch.object(route, "_Planner", wraps=route._Planner) as planner:
            out = llm._describe_candidates(g, req, plans, {id(p) for p in plans[1::2]}, (None, escape))
        self.assertEqual(planner.call_count, 2)
        self.assertEqual(out, expected)
        self.assertEqual([r["legs"][0]["growth"]["cash_after"] for r in out], [4,1,4,1])

    def test_prefix_and_verified_reuse(self):
        from guide import game_tools,agent_view
        g,req,board = example()
        plans = llm.candidates(g,req,route.plan(g,req))
        choices = [llm.describe(g,req,p,i) for i,p in enumerate(plans,1)]
        data = dict(choices=choices,map=board,state={},evidence=[dict(id=1)],
                    mission={"goal":{"ending":"I"}},screen={"hud":{"ap":6}},
                    comparison=route_review.compare(board,choices,{}))
        calls = []
        def ask(packet):
            packet = agent_view.prepare(packet)
            calls.append(game_tools.catalog(packet))
            return {"choice":packet["choices"][0]["id"]}
        with patch.object(route_ballot,"BATCH",12):
            pick = route_ballot.navigate(data,ask)
            self.assertIn("game_route_branch",calls[0])
            self.assertEqual(pick["choice"],choices[0]["id"])
            prior = {"state":route_ballot.context_key(data),"path":route_ballot._route_key(choices[0])}
            calls.clear()
            data["screen"]["hud"]["move_mode"]="loaded"
            self.assertEqual(route_ballot.navigate(data,ask,prior),pick)
            self.assertEqual(len(calls),1)
            self.assertIn("game_replan",calls[0])
            board["residents"] = [[0,1]]
            calls.clear()
            route_ballot.navigate(data,ask,prior)
            self.assertIn("game_route_branch",calls[0])
            self.assertEqual(route_ballot.navigate(data,lambda p:{"choice":"STOP"})["choice"],"STOP")

    def test_no_six_limit_or_early_merge(self):
        g,req,board = example()
        plans = llm.candidates(g,req,route.plan(g,req))
        self.assertGreater(len(plans),6)
        planner = route._Planner(g,req)
        def expand(state):
            rows = list(planner.finishes(state))
            for nxt in planner.expand(state):
                rows.extend(expand(nxt))
            return rows
        def path(plan):
            return tuple(x.dst for x in plan.legs)
        self.assertEqual({path(d) for d in expand(planner.start_state())},{path(p) for p in plans})
        self.assertLess(len({p.legs[0].dst for p in plans}), len(plans))
        stats = []
        req.beam = 1
        llm.candidates(g,req,route.plan(g,req),searches=stats)
        self.assertGreater(stats[0]["pruned"],0)

    def test_compact_groups_and_final_only(self):
        g,req,board = example()
        plans = llm.candidates(g,req,route.plan(g,req))
        choices = [llm.describe(g,req,p,i) for i,p in enumerate(plans,1)]
        data = dict(choices=choices,map=board,state={},evidence=[dict(id=1)],
                    comparison=route_review.compare(board,choices,{}))
        seen = []
        def decide(packet):
            packet = json.loads(json.dumps(packet,allow_nan=False))
            if not packet["ballot"]["final"]:
                for option in packet["choices"]:
                    seen.append(option["id"])
                    if "via" in option:
                        legs = [packet["comparison"]["segments"][str(i)] for i in option["via"]]
                        original = choices[int(option["id"][1:])-1]["legs"]
                        self.assertEqual([leg["path"] for leg in legs],[leg["path"] for leg in original])
            return decisions.validate(packet,dict(choice=packet["choices"][-1]["id"],why="核对完整路径",cite=1))
        with patch.object(route_ballot,"VERBOSE",2),patch.object(route_ballot,"BATCH",4):
            winner = route_ballot.choose(data,decide)
            self.assertEqual(winner["choice"],choices[-1]["id"])
            self.assertEqual(set(seen),{c["id"] for c in choices})
            with patch.object(decisions,"decide",return_value={"choice":"STOP"}) as stop:
                self.assertEqual(route_ballot.choose(data,stop)["choice"],"STOP")
                stop.assert_called_once()

    def test_dance_confirm_keeps_round_costs_and_a_separate_observation(self):
        state = T.RunState(floor=4, squad_name="文明开化分队", target_ending="I")
        ctx = T.Ctx(state, T.PilotConfig(), None, None)
        with patch.object(llm, "_lookup", return_value=[]):
            _, refs = llm.references(ctx, "确认", None, ["被歌颂的影子", "收下"])
        self.assertTrue(any("L7" in row["excerpt"] for row in refs))
        self.assertTrue(any("护盾不能代付" in row["excerpt"] for row in refs))

    def test_parallel_guide_preserves_citations_if_last_question_finishes_first(self):
        from threading import Event
        done = Event()
        opts = dict(squad="地质调查分队", floor=2, ending="II", operators=["机械师"],
                    parts=["报废轮子", "报废轮子"], relics=["沙盘β"])
        def lookup(version, q, *args):
            if q == "报废轮子":
                done.set()
            if not done.wait(2):
                raise AssertionError("并发查询未完成")
            return version, q, args[-1]
        with patch.object(llm.os, "cpu_count", return_value=8), patch.object(llm, "_lookup", side_effect=lookup):
            items = llm._references_for_queries(dict(version="1", text_version="2"), opts,
                                                ["路线", "商店"], ["报废轮子"])
        self.assertEqual(items, [("2", "路线", 6), ("2", "商店", 6), ("2", "报废轮子", 16)])

    def test_all_parts_get_lookup_even_with_growth_item(self):
        g,req,board = example()
        board.update(residents=[],utopia={})
        names = ["生逝","报废假肢","鸣笛","种子","种子"]
        state = T.RunState(floor=2,squad_name="文明开化分队",target_ending="I",
                           parts=[T.PartEntry(name) for name in names])
        ctx = T.Ctx(state,T.PilotConfig(),None,None)
        with patch.object(llm,"_lookup",wraps=llm._lookup) as search:
            _,refs = llm.references(ctx,"整层路线",board,())
        looked_up = [call.args[1] for call in search.call_args_list]
        self.assertEqual(looked_up.count("种子"),1)
        self.assertTrue(set(names) <= set(looked_up))
        self.assertTrue(set(names) <= {r["title"] for r in refs if r["kind"]=="数据"})
        self.assertTrue(any("金乌" in r["title"] and "二层" in r["title"] for r in refs))

    def test_only_soft_order_is_advisory_for_the_model(self):
        shop, cave, source = (1,0), (0,1), (1,1)
        req = route.MapPlanRequest(ap=3,gated={shop:{source},cave:{shop}},
                                   preferred_after={cave:{shop}})
        expanded = policy_nodes._model_items(req)
        self.assertEqual(expanded.gated,{shop:{source}})
        self.assertEqual(req.gated[cave],{shop})
        req.gated[cave] = {shop,source}
        self.assertEqual(policy_nodes._model_items(req).gated,req.gated)
        board = dict(player=(0,0),ap=3,nodes=[dict(cell=shop,kind="诡意行商"),
                    dict(cell=cave,kind="误入奇境",preferred_after=[shop])])
        def leg(c):
            return dict(mode="walk",dst=c,ap=1,purpose="visit")
        choices = [dict(id="R1",legs=[leg(cave)],end="hunt"),
                   dict(id="R2",legs=[leg(shop),leg(cave)],end="hunt")]
        first, second = route_review.compare(board,choices,dict(parts=[]))["routes"]
        self.assertIn("比较改序收益",str(first["steps"]))
        self.assertNotIn("比较改序收益",str(second["steps"]))

    def test_preserve_named_limits_and_duplicate_parts(self):
        leg = T.CarriedItem("鸣笛",1,T.MOVE_ITEMS["鸣笛"],0)
        free = T.CarriedItem("鸣笛",1,T.MOVE_ITEMS["鸣笛"])
        keep = T.CarriedItem("结构性原理",1,T.MOVE_ITEMS["结构性原理"],0)
        req = route.MapPlanRequest(ap=6,items=[leg,keep],optional_legs=((leg,free),))
        expanded = policy_nodes._model_items(req)
        self.assertEqual(req.items,[leg,keep])
        self.assertEqual(expanded.items,[free,keep])
        shop = (2,2)
        board = dict(player=(0,0), ap=1, nodes=[dict(cell=shop,kind=K.SECRET_SHOP.value)],
                     movement=dict(items=[dict(name="鸣笛",uses_left=1,max_spend=1)]))
        inv = dict(parts=[dict(name="种子"),dict(name="种子"),dict(name="鸣笛",uses_left=1)])
        choices = [dict(id="R1",legs=[dict(mode="walk",dst=shop,ap=1,purpose="visit")],end="hunt")]
        review = route_review.compare(board,choices,inv)
        self.assertEqual(review["parts"]["种子"]["copies"],[1,2])
        self.assertTrue(review["routes"][0]["seed_shop"])
        self.assertEqual(review["routes"][0]["charges_left"],{"鸣笛":1})

    def test_selected_late_route_rechecked_and_blocked_if_stale(self):
        g,req,board = example()
        plans = llm.candidates(g,req,route.plan(g,req))
        ctx = T.Ctx(T.RunState(), T.PilotConfig(),None,None)
        data = dict(choices=[dict(id="R7")],map=board,blocking=[])
        with patch.object(llm,"route_packet",return_value=(data,plans)), \
             patch.object(decisions,"decide",return_value=dict(choice="R7",why="保留移动件",cite=1)):
            selected,gaps = llm.select_route(g,None,ctx,req,plans[0],None)
            self.assertFalse(gaps)
            self.assertEqual(selected.legs,plans[6].legs)
            req.ap=0
            with self.assertRaisesRegex(ValueError,"无法复核"):
                llm.select_route(g,None,ctx,req,plans[0],None)

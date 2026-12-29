"""Local integration tests. No emulator, live account or model required."""

from copy import deepcopy
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bfpilot import engine, policy_common, policy_ops, parse, llm_decision, agent_actions, types as T
from bfpilot.types import ActKind as A, PageKind as P, Pending
from guide import decisions
from tests.test_c_helpers import event_page
from tests.test_decision_options import page, shop


class TestAgentMenus(unittest.TestCase):
    def test_only_explicit_free_boost_consumes_the_buff(self):
        def panel(selected, fee="0", hope="10"):
            title = "干员=古米" if selected else "?"
            tag = "招募后激活收藏品增益" if selected else "招募"
            raw = ("# scene=rogue_squad_pick texts=12\n"
                   f"# info: 收藏品增益招募(招募后激活收藏品增益): {title} | 右侧干员: 古米@744,183\n"
                   "# info: 完成: 招募并增益@1179,676 | 放弃@970,677\n")
            if selected:
                raw += "# info: 技能(从上到下): 备用军粮[自动回复/自动触发]@49,459: 治疗\n古米@36,100\n"
            raw += (f"希望{hope}@521,30  已留存3/3@1095,42\n{tag}@735,137  {fee}@758,157  古米@744,183\n"
                    "放弃@970,677  招募并增益@1179,676")
            return parse.classify(parse.parse_see(raw))

        self.st.run_id = "boost"
        self.st.relics = ["发泡胶"]
        with patch.dict(os.environ,RHODES_LLM_MODE="agent"), patch.object(
                decisions, "decide",return_value=dict(choice="A1",why="核实",cite=1)) as model, patch.object(
                engine,"execute",return_value=("acted",None,"ok",{})) as send:
            for selected in (False,True):
                current = panel(selected)
                for other in (panel(selected,"1"),panel(selected,"0?"),panel(selected,hope="9")):
                    act = next(a for a in current.actions if a.kind == (A.SQUAD_CONFIRM if selected else A.PICK_CARD))
                    self.assertFalse(llm_decision.unchanged(current,other,act))
                with patch.object(engine,"observe_and_classify",return_value=(None,current)):
                    engine.step(self.env)
            self.assertEqual((model.call_count,send.call_count),(1,2))
            self.assertIn("消耗本次收藏品增益",model.call_args.args[0]["choices"][0]["label"])
            self.assertEqual(self.st.decisions[-1].label,"招募并增益")

    def test_dual_sandbox_final_event_requires_chosen_ending_and_real_node(self):
        from bfpilot import policy_events as events
        ev = parse.parse_event(["不期而遇事件=窥视箱中 | 选项1 保护证据，查缴那些机器！(找到传出声音的位置 将遭遇险路恶敌)@1013,240"
                                " | 选项2 她在说什么疯话？(多一事不如少一事)@965,403"])
        board = dict(floor=5, run_id="sandbox", coverage=dict(complete=True), planning="agent",
                     chosen_move=dict(target="命运所指",exit=True,ap_left=0))
        st = self.st
        st.run_id,st.floor,st.target_ending,st.relics = "sandbox",5,"II",["沙盘α","沙盘β"]
        st.flags.update(target_ending_fixed="II",llm_last_map=board)
        ctx = T.Ctx(st,self.env.config,self.pd,self.kb,step=1)
        ctx.llm_session = {"mode":"agent"}
        def allowed():
            return events.gate(ev.options[0].title,ev,ctx)==T.Safety.OK
        self.assertTrue(allowed())
        for key,value in (("target_ending","I"),("floor",4),("run_id","other"),("relics",["沙盘α"])):
            with patch.object(st,key,value):
                self.assertFalse(allowed())
        with patch.dict(board["chosen_move"],ap_left=2):
            self.assertFalse(allowed())
        with patch.object(ev.options[0],"effect","将遭遇险路恶敌"):
            self.assertFalse(allowed())

    def test_exact_event_library_recovers_truncated_effect_only(self):
        info = ["不期而遇事件=溯源 | 选项1 发动引擎规避风险(消耗零件箱里的1件加工品，进入黑潭 ·结构性原理)@973,156"
                " | 选项2 或许该挑选一下(消耗零件箱里的1件加工品，进入黑 ·报废假肢)@959,322 | 选项3 不应该冒进(天 多一事不如少一事)@937,487",
                "事件库(游戏数据里的完整效果): 选项1=发动引擎规避风险[消耗零件]: 消耗零件箱里的1件加工品，进入黑潭"
                " | 选项2=或许该挑选一下[消耗零件]: 消耗零件箱里的1件加工品，进入黑潭 | 选项3=不应该冒进: 多一事不如少一事"]
        self.assertTrue(parse.parse_event(info).options[1].effect.endswith("黑潭 ·报废假肢"))
        for bad in (info[:1],[info[0],info[1].replace("1件","2件")],[info[0].replace("黑潭","黑"),info[1]]):
            self.assertTrue(parse.parse_event(bad).options[1].effect.endswith("黑 ·报废假肢"))

    def test_passage_caption_overrides_old_go_button_without_a_tap(self):
        for scene in ("rogue_run", "unknown"):
            page = parse.classify(parse.parse_see(
                "# scene="+scene+" texts=4\nSKIP@1177,48\n曲折密道@992,153\n"
                "加工品前往@1183,553\n一正在前往曲折密道的彼端一@639,646"))
            self.assertEqual((page.kind,page.payload.kind),(P.TRIVIAL,T.TrivialKind.LOADING))
            self.assertFalse(any(a.kind == A.GO for a in page.actions))

    def test_single_event_battle_caption_needs_previous_commitment(self):
        page = parse.classify(T.SeeDump(scene="rogue_run", info=[
            "不期而遇事件=原始娱乐 | 选项1 应战(遭遇一场特殊的战斗)@935,319"]))
        page.hud = T.Hud(floor=3)
        st = self.st
        st.decisions = [T.DecisionRecord(1,"","event","act","选项1 直视对方(我与它同样渴望战斗)",outcome="ok"),
                        T.DecisionRecord(2,"","event","act","确认 (✓)",outcome="ok"),
                        T.DecisionRecord(3,"","trivial","act","继续 (event_result)",outcome="ok",
                                         reason="事件引子/结果页: 原始娱乐")]
        ctx = SimpleNamespace(step=4,state=st)
        card = dict(kind="event_option",target="应战",cost={})
        def check():
            return llm_decision._single_result(page,ctx,[card])
        with patch("bfpilot.inventory_context.build",return_value={}):
            self.assertIsNotNone(check())
            card["cost"] = {"life":1}
            self.assertIsNone(check())
            card["cost"] = {}
            st.decisions[0].label="选项2 离开"
            self.assertIsNone(check())

    def test_committed_book_still_needs_complete_free_reward(self):
        self.st.decisions = [
            T.DecisionRecord(4310,"","exchange","act","交出收藏品「探测先锋」换取随机收藏品",outcome="ok"),
            T.DecisionRecord(4311,"","trivial","act","继续 (event_result)",outcome="ok",
                             reason="事件引子/结果页: 回滚文明")]
        ctx = T.Ctx(self.st,self.env.config,self.pd,self.kb,step=4312)
        def check(effect):
            raw = ("# scene=rogue_run texts=27\n"
                   "# info: 步骤/位置=甜美的伤口(第2层) | 目标生命4/4 护盾1 指挥经验12/40 希望0/23 源石锭37 | 收藏品4 | 总估价6 | 零件箱4/10\n"
                   f"# info: 不期而遇事件=回滚文明 | 选项1 接过藏品({effect})@921,321")
            pg = parse.classify(parse.parse_see(raw))
            return llm_decision._single_result(pg,ctx,[dict(kind="event_option",target="接过藏品",cost={})])
        self.assertIsNotNone(check("获得1件收藏品 《炎国字汇》"))
        for effect in ("获得1件收藏品 《炎国字汇》 消耗5源石锭","获得1件收藏品 《未知》","获得1件收藏品 血孩子"):
            self.assertIsNone(check(effect))
        self.st.decisions[0].outcome="fail"
        self.assertIsNone(check("获得1件收藏品 《炎国字汇》"))

    def test_shop_event_full_stack_only(self):
        info = ["不期而遇事件=无人商店 | 选项1 搬一个大桶(获得1件收藏品 ·古怪的长笛)@935,154"
                " | 选项2 搬两个小桶(获得1件收藏品 ·锈蚀刀片)@935,320"
                " | 选项3 先撬开木桶再说！(消耗4源石锭，换一批更高级的收藏品)@966,484",
                "事件库(游戏数据里的完整效果): 选项1=搬一个大桶: 获得1件收藏品 "
                "| 选项2=搬两个小桶: 获得1件收藏品 | 选项3=先撬开木桶再说！: 消耗4源石锭"]
        self.assertFalse(parse.parse_event(info).maybe_more_below)
        for frame in (info[:1], [info[0].replace("484","584"),info[1]],
                      [info[0],info[1].replace("两个","三个")],
                      info+["选项列表没有完全显示: 下面还有选项"]):
            self.assertTrue(parse.parse_event(frame).maybe_more_below)

    def test_splash_requires_same_operator_and_a_prior_skip(self):
        def splash(name):
            return parse.classify(T.SeeDump(scene="unknown",info=[
                "干员登场动画: "+name+" | 跳过: skip (没有 SKIP 就 tap 640,600)"]))
        st = self.st
        st.step = 2
        st.decisions = [T.DecisionRecord(1,"","recruit","act","确认招募 酒神",outcome="ok"),
                        T.DecisionRecord(2,"","trivial","act","继续 (animation)",script="skip; ready 1",outcome="ok")]
        with patch.object(engine,"observe_and_classify",return_value=(None,splash("酒神"))):
            self.assertTrue(engine._fresh_recruit_splash(self.env,splash("酒神"),st))
        with patch.object(engine,"observe_and_classify",return_value=(None,splash("机械师"))):
            self.assertFalse(engine._fresh_recruit_splash(self.env,splash("酒神"),st))
        st.decisions[-1].script = "tap 640,600; ready 1"
        self.assertFalse(engine._fresh_recruit_splash(self.env,splash("酒神"),st))

    def test_recruit_confirmation_runs_once_and_requires_same_operator(self):
        self.st.run_id = "test"
        self.st.squad.append(T.OperatorEntry("冻河",promoted=True))
        def choose(packet,session):
            row = next((c for c in packet["choices"] if c["target"] == "维什戴尔"), None)
            return dict(choice=row["id"] if row else "STOP",why="补战力",cite=1)
        card = "# scene=rogue_recruit texts=5\n# info: 希望=10/59 | 可招募: 维什戴尔 Lv80 希望6@631,321\n"
        detail = "# scene=rogue_recruit texts=5\n# info: 希望=4/59 | 可招募: 维什戴尔 Lv80 希望6✗希望不足@631,321\n"
        info = "# info: 点干员卡选中(左侧出现详情)后 确认招募@1179,676 | 放弃@969,677\n# info: 左侧详情: 维什戴尔\n"
        with (patch.dict(os.environ,RHODES_LLM_MODE="agent"),
              patch.object(decisions,"decide",side_effect=choose) as model,
              patch.object(engine,"execute",return_value=("acted",None,"ok",{})) as commands):
            for raw in (card, detail+info):
                pg = parse.classify(parse.parse_see(raw))
                with patch.object(engine,"observe_and_classify",return_value=(None,pg)):
                    out = engine.step(self.env)
                    self.assertEqual(out.kind,"acted",out.message)
            model.assert_called_once()
            self.assertEqual(commands.call_count,2)
            self.assertEqual(commands.call_args.args[1].action.kind, A.RECRUIT_CONFIRM)
            self.assertIsNone(self.env.next_confirmation)
    def test_enter_run_tolerates_jitter_but_not_a_team_change(self):
        p = page(P.RECRUIT_DONE,T.RecruitDone(team=["机械师","卡达","褐果"],enter_xy=(1146,420)))
        p.signature = "招募完成 进入探索: tap 1146,420"
        q = deepcopy(p)
        q.payload.enter_xy = (1146,421)
        q.signature = "招募完成 进入探索: tap 1146,421"
        q.actions = parse.build_actions(q)
        self.assertTrue(llm_decision.unchanged(p,q,p.actions[0]))
        q.payload.team.pop()
        self.assertFalse(llm_decision.unchanged(p,q,p.actions[0]))

    def test_combo_can_scroll_without_edge_hint(self):
        names = ["先手必胜", "稳扎稳打", "取长补短", "灵活部署"]
        p = page(P.CARDS,T.CardsPage(step="选择招募组合", options=[
            T.CardOption(n, (172+283*i,467)) for i,n in enumerate(names)]))
        ds = self.menu(p)
        self.assertEqual(len(ds), 5)
        self.assertEqual(ds[-1].action.kind,A.SCROLL)
        self.st.flags["agent_card_page"]=p.payload.step
        p.payload.options[-1].name="随心所欲"
        p.actions=parse.build_actions(p)
        self.assertEqual([d.action.target for d in self.menu(p) if d.action.kind==A.SCROLL],["cards_right"])

    def test_recheck_focal_stage_preserves_cost_and_target(self):
        marker = "节点(名字@点击坐标[相对位置](步数:路线)): 作誠@591,344[↑1](1步:↑)"
        self.assertEqual(parse.parse_map([marker]).nodes[0].label, "作战")
        old = dict(kind_text="作战", name="焦土之家", go_label="步行前往", go_cost=1,
                   desc="可以阻挡敌人的行进路线的<障碍物>")
        new = dict(old, desc="可以阳挡敌人的行讲路线的<障碍物>")
        self.assertTrue(llm_decision.same_fields(old, new))
        self.assertFalse(llm_decision.same_fields(old, dict(new, go_cost=2)))
        self.assertFalse(llm_decision.same_fields(old, dict(new, name="其他关卡")))

    def test_daily_supply_dismiss_only_for_verified_currency(self):
        from blackflow.desktop_app import home_nav
        raw = "# scene=unknown texts=3\n今日配给@639,153\n8000@652,392\n龙门币@640,444"
        def target(text):
            return home_nav.return_target(parse.classify(engine.parse_see_text(text)))
        self.assertEqual(target(raw), (640,640))
        self.assertIsNone(target(raw.replace("龙门币","支付")))
        self.assertIsNone(target(raw.replace("639,153","239,153")))

    def test_loot_fading_into_recruit_does_not_scroll_past_six_stars(self):
        raw = ("# scene=rogue_recruit texts=3\n"
               "# info: 希望=? | 可招募: 直接离开 Lv?(等级被左侧面板挡住: 把列表往右拖一点再读) 希望?@439,412\n"
               "# info: 点干员卡选中(左侧出现详情)后 确认招募@1179,676 | 放弃@970,677 | 更多干员: drag 1100,380 500,380\n"
               "直接离开@439,412  放弃@970,677  确认招募@1179,676")
        p = parse.classify(engine.parse_see_text(raw))
        self.assertEqual(p.kind, P.UNKNOWN)
        self.assertFalse(any(a.kind == T.ActKind.SCROLL for a in p.actions))

    def test_recruit_skip_after_verified_blank_keeps_fast_wait(self):
        raw = ("# scene=unknown widgets: skip@1222,44 texts=2\n"
               "# info: 动画中(右上角 SKIP): skip\nSKIP@1223,51\nA?@1038,390")
        splash = parse.classify(engine.parse_see_text(raw))
        self.st.step = 4253
        self.st.decisions = [
            T.DecisionRecord(4252,"","recruit","act","确认招募 PhonoR-0",outcome="ok"),
            T.DecisionRecord(4253,"","unknown","wait","等待 ready 1",
                             reason="招募确认后过场，提前复读画面",outcome="wait")]
        check = lambda: engine._recruit_skip_after_wait(splash,self.st)
        self.assertTrue(check())
        for target, key, value in [(self.st.decisions[-1],"reason","其他过场"),
                                   (self.st.decisions[-2],"outcome","fail"),
                                   (self.st.decisions[-2],"step",4251),
                                   (splash.texts[0],"low_conf",True)]:
            with patch.object(target,key,value):
                self.assertFalse(check())

    def test_phonor_caption_zero_read_as_letter(self):
        self.st.step = 4257
        self.st.squad = [T.OperatorEntry("PhonoR-0", hired=True, joined_step=4252)]
        raw = "# scene=unknown texts=3\nRHODE@450,421\nPhonoR-0@784,532\nPHONOR-O@755,584"
        def result(s):
            return engine._recent_hire_intro(parse.classify(engine.parse_see_text(s)), self.st)
        self.assertEqual(result(raw).payload.obtained, "PhonoR-0")
        for txt in (raw.replace("PhonoR-0","PhonoR-O"),raw.replace("584","510"),raw.replace("PHONOR-O","OTHER")):
            self.assertEqual(result(txt).kind, P.UNKNOWN)
        self.st.step += 12
        self.assertEqual(result(raw).kind, P.UNKNOWN)

    def test_english_name_card_requires_recent_matching_hire(self):
        self.st.step = 285
        entry = T.OperatorEntry("Stormeye", hired=True, joined_step=283)
        for text in ("Stormeye", "Stormeyê"):
            raw = f"# scene=unknown texts=3\nSNIPER@528,504\n{text}@733,529\nSTORMEYE@727,584"
            splash = parse.classify(engine.parse_see_text(raw))
            self.assertEqual(splash.kind, P.UNKNOWN)
            self.st.squad = []
            self.assertIs(engine._recent_hire_intro(splash, self.st), splash)
            self.st.squad = [entry]
            result = engine._recent_hire_intro(splash, self.st)
            self.assertEqual(result.kind, P.TRIVIAL)
            self.assertEqual(result.payload.obtained, "Stormeye")
            splash.texts.pop()
            self.assertIs(engine._recent_hire_intro(splash, self.st), splash)

    def test_partial_names_in_hire_list_do_not_hide_a_price_change(self):
        p = page(P.HIRE, T.HirePage(keeper="佩德洛", left=1, cards=[
            T.HireCard("郁金香", 0, xy=(803,437)), T.HireCard("Pith", 0, xy=(1199,436))]))
        q = deepcopy(p)
        q.payload.cards.insert(0, T.HireCard("焰影苇草", None, price_state="unknown", xy=(1179,287)))
        q.actions = parse.build_actions(q)
        q.signature = "hire|焰影苇草,郁金香,Pith|left1"
        action = next(a for a in p.actions if a.target=="郁金香")
        self.assertTrue(llm_decision.unchanged(p,q,action))
        q.payload.cards[1].price = 4
        self.assertFalse(llm_decision.unchanged(p,q,action))
        q.payload.cards[1].price = 0
        q.payload.left = 0
        self.assertFalse(llm_decision.unchanged(p,q,action))

    @classmethod
    def setUpClass(cls):
        cls.pd, cls.kb = engine.load_pd(), engine.load_kb()

    def setUp(self):
        self.st = T.RunState(
            floor=2,
            life=6,
            ingots=30,
            hope=10,
            squad_name="文明开化分队",
            squad=[
                T.OperatorEntry("卡达", promoted=False),
                T.OperatorEntry("机械师", promoted=False),
                T.OperatorEntry("凯尔希·思衡托", promoted=True),
            ],
        )
        self.env = engine.Env(
            SimpleNamespace(), self.st, T.PilotConfig(), pd=self.pd, kb=self.kb, mode="live", save=False
        )

    def menu(self, p, mode="agent"):
        c = T.Ctx(self.st, self.env.config, self.pd, self.kb, step=72)
        c.vars = policy_common.derive_vars(self.st, p, self.pd)
        c.llm_active = True
        c.llm_session = {"mode": mode}
        d = engine.decide(self.env, p, c)
        return agent_actions.alternatives(p, c, d)

    def test_shop_return_to_upper_shelf(self):
        p = shop("标准引擎")
        p.payload.ingots = 21
        ctx = T.Ctx(self.st, self.env.config, self.pd, self.kb, step=72)
        def back(tab, scrolled):
            p.payload.tab = tab
            return [d for d in agent_actions.shop_choices(p, ctx, {"rows_scrolled":scrolled}, {}, False, False, None)
                    if d.action.target == "shop_rows_down"]
        self.assertFalse(back("buy", False))
        self.assertFalse(back("sell", True))
        choice, = back("buy", True)
        self.assertFalse(choice.memo["flags.shop_visit"]["rows_scrolled"])
        self.assertIn("800,300 800,520", choice.action.script)
        p.payload.kind = "strange"
        p.payload.ingots = 0
        p.payload.items[0].xy = (508, 253)
        p.payload.items[0].price = 12
        self.assertTrue(back("buy", False))
        self.assertFalse(back("sell", False))
        p.payload.items[0].xy = (714, 253)
        self.assertFalse(back("buy", False))

    def test_model_can_leave_instead_of_buying_and_can_fail_closed(self):
        for answer in ("leave", "stop", "offline"):
            self.setUp()
            p = shop("回声玉米")
            p.payload.ingots = 30
            p.payload.leave_xy = (1219, 546)
            p.texts = [T.OcrText("离开", 1219, 546), T.OcrText("回声玉米", 250, 365)]
            p.actions = parse.build_actions(p)

            def select(packet, session):
                rows = {r["kind"]: r for r in packet["choices"]}
                self.assertIn("buy", rows)
                self.assertIn("leave", rows)
                if answer == "offline":
                    raise TimeoutError
                return dict(choice="STOP" if answer == "stop" else rows["leave"]["id"], why="保留锭", cite=1)

            with (
                patch.dict(os.environ, RHODES_LLM_MODE="agent"),
                patch.object(engine, "observe_and_classify", return_value=(None, p)),
                patch.object(decisions, "decide", side_effect=select) as model,
                patch.object(engine, "execute", return_value=("acted", None, "ok", {})) as execute,
            ):
                result = engine.step(self.env)
            model.assert_called_once()
            self.assertEqual({r["kind"] for r in model.call_args.args[0]["choices"]}, {"buy", "leave"})
            if answer == "leave":
                self.assertEqual(result.kind, "acted", result)
                self.assertEqual(execute.call_args.args[1].action.kind, A.LEAVE)
            else:
                self.assertEqual(result.kind, "stop")
                execute.assert_not_called()
            self.assertIsNone(self.st.pending)

    def test_free_promotion_and_change_of_mind(self):
        p = page(
            P.RECRUIT,
            T.RecruitPage(
                hope=10,
                confirm_xy=(1180, 676),
                cards=[
                    T.RecruitCard(name, hope=0, promoted=True, xy=(600 + i * 120, 320))
                    for i, name in enumerate(("机械师", "卡达", "凯尔希·思衡托"))
                ],
            ),
        )
        for mode in ("agent", "responses", "local"):
            with patch.object(policy_ops, "choose_recruit", side_effect=AssertionError("ranking")):
                ds = self.menu(p, mode)
            self.assertEqual([d.pending.target for d in ds], ["机械师", "卡达"])
        self.st.pending = ds[1].pending
        p.payload.detail_name = "卡达"
        p.actions = parse.build_actions(p)
        choices = self.menu(p)
        self.assertEqual({d.action.kind for d in choices}, {A.RECRUIT_CONFIRM, A.PICK_CARD})
        confirm = next(d for d in choices if d.action.kind == A.RECRUIT_CONFIRM)
        self.assertIn("ready 1", confirm.action.script)
        for field,value in (("temp",True),("suspect_ocr",True)):
            changed = deepcopy(p)
            setattr(changed.payload.cards[1],field,value)
            self.assertEqual(self.menu(changed)[0].kind,T.DecisionKind.STOP)
        duplicate = deepcopy(p)
        duplicate.payload.cards.append(deepcopy(p.payload.cards[1]))
        self.assertEqual(self.menu(duplicate)[0].kind,T.DecisionKind.STOP)
        alt = next(d for d in choices if d.action.kind == A.PICK_CARD)
        self.assertEqual(alt.pending.target, "机械师")
        self.assertEqual(alt.memo.get("squad"), None)
        p.payload.cards[1].hope = 3
        self.assertEqual(self.menu(p)[0].kind, T.DecisionKind.STOP)

    def test_confirm_can_change_event_without_old_effect(self):
        opts = [("查看无人机", "获得高级物资配给券"), ("坐下休息", "获得3目标生命值上限")]
        p = event_page("金色凝滞", opts, selected=0, confirm_xy=(1160, 248))
        self.st.pending = Pending(
            "event", opts[0][0], dict(title="金色凝滞", option=opts[0][0], tapped=True, memo={"old": 1})
        )
        ds = self.menu(p)
        self.assertEqual([d.action.kind for d in ds], [A.EVENT_CONFIRM, A.EVENT_OPTION])
        self.assertEqual(ds[1].pending.target, opts[1][0])
        self.assertNotIn("old", ds[1].pending.data["memo"])

    def test_forward_rechecks_name_and_elite(self):
        p = page(
            P.FORWARD_STEP,
            T.ForwardStepPage(
                selected_index=1,
                selected_elite=1,
                occupied_indices=[1, 2],
                avatars=[(670, 184), (794, 184)],
                confirm_xy=(1179, 676),
                back_xy=(970, 676),
            ),
        )
        p.payload.selected_name = "机械师"
        ds = self.menu(p)
        self.assertEqual({d.action.kind for d in ds}, {A.AVATAR, A.CONFIRM, A.CANCEL})
        other = deepcopy(p)
        other.payload.selected_name = "卡达"
        self.assertFalse(llm_decision.unchanged(p, other, ds[-1].action))
        p.payload.selected_elite = 2
        self.assertNotIn(A.CONFIRM, [d.action.kind for d in self.menu(p)])

    def test_sell_same_name_different_price(self):
        p = page(
            P.SHOP,
            T.ShopPage(
                "诡异行商",
                kind="strange",
                tab="sell",
                ingots=30,
                items=[
                    T.ShopItem("种子", price=n, sell=True, xy=(300 + i * 200, 360))
                    for i, n in enumerate((3, 6))
                ],
            ),
        )
        ds = self.menu(p)
        self.assertEqual([d.pending.data["price"] for d in ds], [3, 6])
        self.st.pending = ds[1].pending
        confirm = page(
            P.SHOP_CONFIRM, T.ShopConfirm("sell", "种子", amount=6, ok_xy=(990, 600), cancel_xy=(674, 600))
        )
        self.assertEqual({d.action.kind for d in self.menu(confirm)}, {A.CONFIRM_TRADE, A.CANCEL})
        confirm.payload.amount = 3
        self.assertNotIn(A.CONFIRM_TRADE, [d.action.kind for d in self.menu(confirm) if d.action])

    def test_saved_tickets_and_cancel(self):
        self.st.stored_tickets = ["术师招募券", "医疗招募券"]
        p = page(
            P.SPECIAL_RECRUIT,
            T.SpecialRecruitPage(
                tickets=[T.Ticket(n, xy=(550 + i * 220, 335)) for i, n in enumerate(self.st.stored_tickets)],
                go_xy=(1178, 676),
                leave_xy=(962, 676),
            ),
        )
        ds = self.menu(p)
        self.assertEqual(len(ds), 3)
        self.st.pending = ds[1].pending
        ds = self.menu(p)
        self.assertEqual([d.action.target for d in ds], ["去招募", "术师招募券", "离开"])
        self.assertEqual(ds[0].memo["stored_tickets"], ["术师招募券"])
        self.assertNotIn("stored_tickets", ds[1].memo)

    def test_overload_rechecks_appraisal_and_previous_discard(self):
        p = page(
            P.PARTS_BOX,
            T.PartsBoxPage(
                count=8,
                cap=7,
                must_discard=1,
                slots=[
                    T.PartSlot("枯苔藓球", value=3, xy=(310, 290)),
                    T.PartSlot("枯苔藓球", value=4, xy=(510, 290)),
                ],
            ),
        )
        ds = [d for d in self.menu(p) if d.action and d.action.kind == A.DISCARD_SELECT]
        self.assertEqual([d.pending.data["agent_value"] for d in ds], [3, 4])
        self.st.pending = ds[1].pending
        detail = page(P.PART_DETAIL, T.PartDetailPage("枯苔藓球", value=3, discard_xy=(630, 575)))
        self.assertEqual(self.menu(detail)[0].kind, T.DecisionKind.STOP)
        self.st.pending.data["stage"] = "discard"
        self.assertEqual(self.menu(p)[0].kind, T.DecisionKind.STOP)

    def test_opening_can_switch_support(self):
        p = page(
            P.CARDS,
            T.CardsPage(
                step="选择支援",
                options=[T.CardOption("空间租赁", (330, 463)), T.CardOption("调查预付款", (630, 463))],
            ),
        )
        self.st.pending = self.menu(p)[0].pending
        p.payload.selected = "空间租赁"
        p.payload.confirm_xy = (637, 575)
        p.actions = parse.build_actions(p)
        ds = self.menu(p)
        self.assertEqual(ds[0].memo["support_name"], "空间租赁")
        self.assertEqual(ds[1].pending.target, "调查预付款")

    def test_bagua_is_optional_and_cannot_keep_an_incompatible_route(self):
        panel = page(
            P.MAP,
            T.MapView(
                move_panel=T.MovePanel(
                    options=[
                        T.MoveOption("徒步跋涉", loaded=True, xy=(1010, 180)),
                        T.MoveOption("标准引擎", uses_left=2, xy=(1010, 245)),
                        T.MoveOption("老妈妈的融雪", uses_left=1, xy=(1010, 310)),
                    ],
                    scrollable=True,
                )
            ),
        )
        available = [a for a in panel.actions if a.kind == A.SET_MOVE_MODE]
        c = T.Ctx(self.st, self.env.config, self.pd, self.kb, step=3)
        original = agent_actions.act(available[2], pending=Pending("move_mode", "老妈妈的融雪"))
        choices = agent_actions.alternatives(panel, c, original)
        self.assertEqual(
            [d.action.target for d in choices if d.action.kind == A.SET_MOVE_MODE],
            ["老妈妈的融雪", "标准引擎"],
        )
        self.assertTrue(any(d.action.kind == A.CLOSE_PANEL for d in choices))
        self.assertTrue(any(d.action.kind == A.SCROLL for d in choices))
        self.assertEqual(choices[1].pending.data["want"], "标准引擎")
        self.assertIsNone(choices[1].memo["flags.plan_ahead"])
        c.agent_detour = agent_actions.act(
            T.Action(kind=A.OPEN_MOVE_PANEL, label="装载", target="小八界", script="test"),
            memo={"flags.plan_ahead": {"end": "exit"}},
        )
        agent_actions.compare_detour(c, original)
        self.assertEqual(len(c.agent_menu), 2)
        self.assertEqual(c.agent_menu[0].action.script, original.action.script)
        self.assertIsNone(c.agent_menu[1].memo["flags.plan_ahead"])

    def test_map_connections_are_unordered_but_no_edge_can_disappear(self):
        edges = [((i, 0), (i + 1, 0)) for i in range(21)]
        p = page(P.MAP, T.MapView(grid=T.GridMap(edges=set(edges))))
        q = deepcopy(p)
        q.payload.grid.edges = set(reversed(edges))
        a = T.Action(kind=A.CLOSE_PANEL, label="关闭", target="关闭", script="test")
        self.assertTrue(llm_decision.unchanged(p, q, a))
        q.payload.grid.edges.remove(edges[3])
        self.assertFalse(llm_decision.unchanged(p, q, a))

import unittest

from bfpilot import engine, parse, policy_common, policy_events, policy_shop, recruit_eligibility, safety, types as T
from bfpilot.decision_options import options
from tests.test_c_helpers import event_page
from tests.test_decision_options import page


class AgentActions(unittest.TestCase):
    def test_stage_loading_ocr_preserves_recorder_name(self):
        for name in ("遺忘时间","遗忘時間","遺忘時間","遗忘时间","猎犬病原"):
            pg = parse.classify(parse.parse_see(
                "# scene=stage_loading texts=1\n# info: 关卡加载中: 关卡="+name+" 代号=ISW-NO | 用 wait/gone 等它结束, 不要点击"))
            self.assertEqual(pg.payload.stage, "猎犬病原" if name=="猎犬病原" else "遗忘时间")

    def test_forward_scroll_only_when_no_decision_remains(self):
        from bfpilot import agent_actions as aa
        st = T.RunState(hope=4, run_id="test", squad_name="文明开化分队",
                        squad=[T.OperatorEntry("机械师")])
        st.pending = T.Pending("recruit","",dict(initial=True,cls="术师",ticket="术师招募券"))
        ctx = T.Ctx(st,T.PilotConfig(),engine.load_pd(),None,step=10)
        def read(name, hope=2, **flags):
            rp = T.RecruitPage(hope=4, more_drag=True, cards=[
                T.RecruitCard(name,hope=hope,xy=(643,181),**flags)])
            pg = T.Page(T.PageKind.RECRUIT,payload=rp)
            pg.actions = parse.build_actions(pg)
            return aa.empty_recruit_scroll(pg,ctx,list(aa.recruits(pg,ctx)))
        first = read("天火")
        self.assertEqual(first.action.target,"recruit_more")
        st.pending = first.pending
        st.flags["agent_recruit_scrolled"] = True
        self.assertIsNone(read("天火"))
        self.assertEqual(read("寒檀").action.target,"recruit_more")
        self.assertIsNone(read("寒檀",suspect_ocr=True))
        self.assertIsNone(read("卡达",0))
        st.pending.data["empty_forward_pages"] = [["1"],["2"],["3"],["4"]]
        self.assertIsNone(read("寒檀"))

    def test_number_first_title_and_splash(self):
        raw = ("# scene=rogue_recruit texts=3\n# info: 希望=4/53 | 可招募: 12F Lv2 希望0@752,183\n"
               "# info: 点干员卡选中(左侧出现详情)后 确认招募@1180,676\n"
               "# info: 招募卡星级: 12F=2★ Lv2 [已选中]\n12F@21,78  12F@31,99\n")
        self.assertEqual(parse.classify(parse.parse_see(raw)).payload.detail_name,"12F")
        self.assertIsNone(parse.classify(parse.parse_see(raw.replace("12F@31","12X@31"))).payload.detail_name)
        splash = "# scene=unknown texts=3\nCASTER@492,503\n柳12F@575,533\n12F@620,583\n"
        self.assertEqual(parse.classify(parse.parse_see(splash)).kind,T.PageKind.TRIVIAL)
        self.assertFalse(parse.parse_see(splash.replace("12F@620","12X@620")).info)

    def test_forward_faded_selection_requires_matching_operators(self):
        ln = ("先行一步: 干员头像(位置): 730,224 841,224 | 已选中 冻河(页面左下): 确认派出@1044,587 | "
              "#1=梅@730,224 #2=冻河@841,224 | 左卡核验: 姓名=冻河 当前精英=1 头像序号=0 | "
              "已选: 冻河(头像#2) | 派出: 另辟蹊径@1044,587")
        self.assertEqual(parse.parse_forward_step([ln]).selected_index,2)
        for bad in ("头像#1","#1=冻河","姓名=梅","已选中 梅"):
            orig={"头像#1":"头像#2","#1=冻河":"#1=梅","姓名=梅":"姓名=冻河","已选中 梅":"已选中 冻河"}[bad]
            self.assertFalse(parse.parse_forward_step([ln.replace(orig,bad)]).selected_index)

    def test_temp_vulcan_splash_checks_all_titles(self):
        raw = "# scene=unknown texts=4\nR@904,464\nDEFENDER@504,504\n重火神@614,531\nTVULCAN@666,585\n"
        self.assertEqual(parse.classify(parse.parse_see(raw)).kind,T.PageKind.TRIVIAL)
        for line in ("DEFENDER","重火神","TVULCAN"):
            self.assertFalse(parse.parse_see(raw.replace(line,"X")).info)

    def test_shop_toast_then_sell_before_overflow(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock, patch
        from bfpilot import agent_actions
        for msg in ["零件箱已超载", "商品已刷新"]:
            hidden = NS(see=NS(raw="商店=秘境行商 购买页\n" + msg + "@1104,115"))
            visible = NS(see=NS(raw="商店=秘境行商 购买页 售卖页签@1030,134"))
            env = NS(mode="live",client=Mock())
            env.client.observe.side_effect = [hidden, visible]
            with patch.object(engine.time, "sleep"):
                self.assertIs(engine._settled_observation(env),visible)
        pg=page(T.PageKind.SHOP,T.ShopPage("秘境行商",kind="secret",tab="buy",
                ingots=80,sell_tab_xy=(1030,134),leave_xy=(1219,546),
                items=[T.ShopItem("标准引擎",price=4,affordable=True,xy=(920,252))]))
        pg.hud = T.Hud(box_count=10,box_cap=10)
        pg.texts=[T.OcrText("标准引擎",920,252),T.OcrText("离开",1219,546),T.OcrText("售卖",1030,134)]
        pg.actions=parse.build_actions(pg)
        ctx = T.Ctx(T.RunState(floor=3),T.PilotConfig(),self.pd,self.kb)
        def choices(checked):
            v = dict(sell_checked=True,sell_checked_count=checked)
            return {d.action.kind for d in agent_actions.shop_choices(pg,ctx,v,{},False,False,None)}
        self.assertIn(T.ActKind.SHOP_TAB,choices(9))
        self.assertNotIn(T.ActKind.BUY,choices(9))
        pg.hud.box_count=11
        self.assertNotIn(T.ActKind.LEAVE,choices(9))
        self.assertIn(T.ActKind.LEAVE,choices(11))

    def test_after_mechanic_save_hope_with_gummy(self):
        from bfpilot import policy_ops as ops, recruit_systems as rs
        st = T.RunState(squad=[T.OperatorEntry("机械师",promoted=True,level=90)], floor=3, hope=9)
        ctx = T.Ctx(st,T.PilotConfig(),self.pd,self.kb)
        cards = [T.RecruitCard(n,hope=6) for n in ("斩业星熊","星熊","黍","塞雷娅")]
        first = T.RecruitPage(cards=cards,hope=9,more_drag=True)
        self.assertEqual(ops.choose_recruit(first,ctx)[0],("scroll",None))
        self.assertEqual([c.name for c in rs.ticket_view(first,ctx).cards],["黍","塞雷娅"])
        gummy = T.RecruitCard("古米",hope=0,level=60)
        second = T.RecruitPage(cards=[gummy],hope=9)
        self.assertEqual(ops.choose_recruit(second,ctx)[0],("recruit",gummy))
        gummy.hope = 1
        self.assertIsNone(rs.gummy_pick(second,ctx))
        gummy.hope = 0
        st.squad[0].promoted = False
        st.squad[0].level = 60
        self.assertIsNone(rs.gummy_pick(second,ctx))

    def test_red_moss_requires_unplanted_seed(self):
        from bfpilot import agent_actions
        def menu(names, count):
            pg = event_page("呼吸的红苔", [("将种子埋在此处", "种下1枚种子，在下一区域生成“希望的沃土”"),
                                      ("快逃", "多一事不如少一事")], hud=T.Hud(box_count=count))
            state = T.RunState(floor=3, life=2, parts=[T.PartEntry(n) for n in names])
            ctx = T.Ctx(state, T.PilotConfig(), self.pd, self.kb, step=50)
            return [d.pending.target for d in agent_actions.event_choices(pg, ctx, pg.payload, [])]
        self.assertEqual(menu(["报废轮子","标准引擎","结构性原理","血橙","多生苔藓","霜晶树","涂装佩洛"],7), ["快逃"])
        self.assertEqual(menu(["种荚"],1), ["快逃"])
        self.assertEqual(menu(["种子"],0), ["快逃"])
        self.assertEqual(menu(["种子"],1), ["将种子埋在此处","快逃"])

    def test_five_star_medic_order_leaves_other_slots_alone(self):
        from bfpilot import recruit_systems as rs
        from unittest.mock import patch
        ctx = T.Ctx(T.RunState(floor=1), T.PilotConfig(), {}, None)
        cards = [T.RecruitCard(n, hope=3) for n in ("华法琳","乌啾","诺威尔")]
        temp = T.RecruitCard("赫默", hope=0, temp=True)
        promo = T.RecruitCard("乌啾", hope=1, promoted=True)
        with patch("bfpilot.policy_ops.class_of",return_value="医疗"), patch("bfpilot.policy_ops.rarity",return_value=5):
            self.assertEqual(rs.medic_order([cards[0],temp,cards[1],promo,cards[2]],ctx),
                             [cards[2],temp,cards[1],promo,cards[0]])
            self.assertEqual(rs.medic_order(cards[:2],ctx), [cards[1],cards[0]])

    @classmethod
    def setUpClass(cls):
        cls.pd,cls.kb=engine.load_pd(),engine.load_kb()

    def choices(self,p,policy,pending=None,agent=True):
        s=T.RunState(floor=2,difficulty=12,target_ending="I",squad_name="文明开化分队",
                     life=6,life_max=6,shield=2,ingots=14,hope=7,box_count=2,box_cap=12,
                     squad=[T.OperatorEntry("机械师",level=80),T.OperatorEntry("卡达",level=60),
                            T.OperatorEntry("凯尔希·思衡托",promoted=True)],pending=pending)
        c=T.Ctx(s,T.PilotConfig(),self.pd,self.kb,step=50)
        c.vars=policy_common.derive_vars(s,p,self.pd)
        if agent:
            c.llm_session={"mode":"agent"}
        first=policy(p,c)
        ds=options(p,c,first)
        for d in ds:
            self.assertTrue(safety.vet(d,p,c,actions_taken=0).ok,d)
        return ds

    def test_continue_relic_sponsorship_after_selection_changed(self):
        def menu(count):
            raw = ("# scene=rogue_run texts=28\n"
                   "# info: 不期而遇事件=回滚文明 | 选项1 继续赞助它(看看还能有什么把戏 "
                   f"你有{count}个可供交换的收藏品)(已选中)@767,201 | 选项2 有点可疑(见好就收)@923,440 | "
                   "已选中一个选项, 确认: tap 1192,316")
            pp = parse.classify(parse.parse_see(raw))
            pending = T.Pending("event", "有点可疑", {"title":"回滚文明", "option":"有点可疑"})
            ds = self.choices(pp, policy_events.decide_event, pending)
            return [d.action.meta["selected"] for d in ds if d.action.kind == T.ActKind.EVENT_CONFIRM]

        self.assertEqual(menu(8), ["继续赞助它"])
        self.assertEqual(menu(0), [])

    def test_different_rank_six_stars_use_original_cards(self):
        cards=[T.RecruitCard(n,hope=6,level=80,xy=xy) for n,xy in
               [("新约能天使",(1046,184)),("予愿安洁莉娜",(665,320))]]
        p=page(T.PageKind.RECRUIT,T.RecruitPage(hope=7,cards=cards,confirm_xy=(1180,676)))
        def plans(agent=True):
            return self.choices(p,recruit_eligibility.decide_recruit,
                T.Pending("recruit",data={"cls":"特种","source":"loot","ticket":"特种招募券"}),agent)
        self.assertEqual(len(plans(False)),1)
        ds=plans()
        self.assertEqual({d.pending.target for d in ds},{c.name for c in cards})
        for d in ds:
            self.assertIn(d.action,p.actions)
            self.assertEqual(d.action.target,d.pending.target)
            self.assertEqual(d.pending.data["hope"],6)
        cards[0].hope=8
        cards[0].lacking_hope=True
        p.actions=parse.build_actions(p)
        self.assertEqual([d.action.target for d in plans()],["予愿安洁莉娜"])

    def test_single_class_ticket_must_be_observed_not_inferred(self):
        data = {"cls": "术师", "ticket": "术师招募券"}
        st = T.RunState(pending=T.Pending("recruit", data=data))
        ctx = T.Ctx(st, T.PilotConfig(), self.pd, self.kb, step=288)
        check = recruit_eligibility._ticket_mismatch
        self.assertIn("近卫", check(ctx, "山"))
        self.assertFalse(check(ctx, "卡达"))
        self.assertFalse(check(ctx, "阿米娅"))
        data["ticket"] = "高级资深干员进阶券"
        self.assertFalse(check(ctx, "山"))
        del data["ticket"]
        self.assertFalse(check(ctx, "山"))

    def test_corner_gain_requires_exact_effect(self):
        rows=[("查看无人机","获得高级物资配给券 ·高级物资配给券"),("坐下休息","获得3目标生命值上限")]
        def decisions():
            return self.choices(event_page("金色凝滞",rows),policy_events.decide_event)
        ds=decisions()
        self.assertEqual({d.pending.target for d in ds},{"查看无人机","坐下休息"})
        self.assertEqual(ds[0].pending.data["memo"],ds[1].pending.data["memo"])
        rows[1]=("坐下休息","消耗3目标生命值")
        self.assertEqual(len(decisions()),1)

    def test_agent_can_save_cash_on_last_nonessential_item(self):
        p=page(T.PageKind.SHOP,T.ShopPage("秘境行商·机械师的园圃",kind="secret",tab="buy",
               ingots=14,leave_xy=(1219,546),items=[T.ShopItem("回声玉米",price=8,affordable=True,xy=(602,330))]))
        p.texts=[T.OcrText("回声玉米",602,330),T.OcrText("离开",1219,546)]
        p.actions=parse.build_actions(p)
        def decide(p,c):
            c.state.flags["shop_visit"]=dict(policy_shop._visit(c,p.payload,2),sell_checked=True,seeds_done=True)
            return policy_shop.decide_shop(p,c)
        ds=self.choices(p,decide)
        self.assertEqual([d.action.kind for d in ds],[T.ActKind.BUY,T.ActKind.LEAVE])
        self.assertIsNone(ds[1].pending)
        self.assertIsNone(ds[1].memo["flags.shop_visit"])
        self.assertEqual(ds[0].pending.data["price"],8)

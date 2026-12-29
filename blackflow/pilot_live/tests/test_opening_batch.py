"""In-memory opening with real parser, guard, receipts and simulated input."""
from unittest import TestCase
from unittest.mock import patch
from bfpilot import arkclient, engine, opening_batch, types as T
from guide import decisions, session_state


def opening():
    def page(title, hope, info):
        return (f"# scene=rogue_run texts=20\n# info: 步骤/位置={title} | "
                f"目标生命4/4 护盾2 指挥经验0/10 希望{hope}/6 源石锭14\n# info: {info}")
    def cards(names, extra):
        return page("选择招募组合", 6, "选项: " +
                    " ".join(f"{n}@{181+i*282},467" for i,n in enumerate(names)) + " | " + extra)
    yield cards(["先手必胜","稳扎稳打","取长补短","灵活部署"],"先点一张卡片")
    row = ["取长补短","灵活部署","坚不可摧","随心所欲"]
    yield cards(row,"先点一张卡片\n# info: 卡片说明: 坚不可摧: 重装、术师、医疗招募券各一张")
    yield cards(row,"已选中 坚不可摧: 确认 tap 745,596 (点别的卡片可改选)")
    hope = 6
    for i, (_,name,cost) in enumerate(opening_batch.PLAN):
        tickets = [f"{t}(招募一个{t[:2]}干员): 招募@{349+289*j},517"
                   for j,(t,_,_) in enumerate(opening_batch.PLAN) if j>=i]
        yield page("初始招募",hope,"招募券: "+" | ".join(tickets))
        for selected in (False, True):
            if selected:
                hope -= cost
            yield (f"# scene=rogue_recruit texts=20\n# info: 希望={hope}/6 | 可招募: {name} Lv70 希望{cost}@639,458\n"
                   "# info: 点干员卡选中(左侧出现详情)后 确认招募@1180,676 | 放弃@970,678 | 更多干员: drag 1100,380 500,380"
                   + (f"\n# info: 左侧详情: {name}" if selected else ""))
        yield "# scene=unknown widgets: skip@1222,44 texts=2\n# info: 动画中(右上角 SKIP): skip"
        yield f"# scene=unknown texts=2\n# info: 干员登场动画: {name} | 跳过: skip (没有 SKIP 就 tap 640,600)"
    yield page("初始招募",hope,"招募完成(队伍: 机械师 卡达 诺威尔), 进入探索: tap 1147,421 | 进入探索: 沉沦于树海@1147,421")


class Opening(TestCase):
    def test_clipped_outer_card_ocr_does_not_change_free_target(self):
        from bfpilot import llm_decision as llm
        from copy import deepcopy
        from types import SimpleNamespace as NS
        names = ["破坏战术分队","高台突破分队","地面突破分队","本源研修分队","文明开化分队"]
        cards = [T.CardOption(n,(x,467)) for n,x in zip(names,(72,350,635,919,1202))]
        cards[-1].desc = "消除实托邦中的理想源后获得2动力和4个随机收藏品，不受实方针影响，当通过追猎进入下时，触发实托邦概率增加"
        a = NS(kind=T.PageKind.CARDS,payload=T.CardsPage("选择分队",cards),hud={"hope":6})
        b = deepcopy(a)
        b.payload.options[0].name = "波坏战术分队"
        target = b.payload.options[-1]
        target.desc = target.desc.replace("进入下时", "进入下-时")
        cmd = NS(target=names[-1],kind=T.ActKind.CHOOSE_CARD,cost={},xy=(1202,467))
        self.assertTrue(llm._same_civ_card(a,b,cmd))
        for key,value in (("xy",(999,467)),("name","其他分队"),("desc",target.desc.replace("4个","1个"))):
            with patch.object(target,key,value):
                self.assertFalse(llm._same_civ_card(a,b,cmd))
        with patch.dict(b.hud,hope=5):
            self.assertFalse(llm._same_civ_card(a,b,cmd))

    def test_clipped_reserve_is_not_a_new_free_operator(self):
        card = T.RecruitCard("?(名字没认出: 预备)", temp=True, hope=0, level=55,
                             xy=(1254,595), suspect_ocr=True)
        self.assertTrue(opening_batch._reserve(card))
        for key,value in (("level",80),("name","未知"),("xy",(1010,595)),("hope",2)):
            with patch.object(card,key,value):
                self.assertFalse(opening_batch._reserve(card))

    def test_only_current_explicit_squad(self):
        from types import SimpleNamespace as NS
        st = T.RunState(run_id="test")
        st.flags.update(_opening_started=True, squad_override="文明开化分队")
        ctx = NS(state=st, llm_session=dict(run_id="test"), step=6)
        card = T.CardOption("文明开化分队", (1077,466), "消除实托邦中的理想源后获得2点行动力和4个随机收藏品")
        panel = T.CardsPage("选择分队", [card])
        page = NS(kind=T.PageKind.CARDS, payload=panel, hud=True)
        action = NS(target=card.name, kind=T.ActKind.CHOOSE_CARD, cost={}, xy=card.xy)
        def allowed():
            return opening_batch.requested_setting(page,ctx,[NS(action=action)])
        self.assertTrue(allowed())
        with patch.dict(st.flags, squad_override="其他分队"):
            self.assertFalse(allowed())
        with patch.dict(ctx.llm_session, run_id="other"):
            self.assertFalse(allowed())
        with patch.object(panel, "options", [card,card]):
            self.assertFalse(allowed())
        action.kind = T.ActKind.CARD_CONFIRM
        action.xy = panel.confirm_xy = (1067,596)
        panel.selected = card.name
        self.assertFalse(allowed())
        st.pending = T.Pending("card",card.name,dict(step=panel.step, picked=True, desc=card.desc),created_step=5)
        self.assertTrue(allowed())
        panel.selected = "其他分队"
        self.assertFalse(allowed())

    def replay(self, screens, expire_at=None):
        client = arkclient.ScriptedArk([arkclient.FixtureArk(s) for s in screens])
        st = T.RunState(run_id="test", step=30, squad_name="文明开化分队", target_ending="II", difficulty=14)
        st.flags.update(_opening_started=True, _opening_fresh=st.run_id)
        st.flags[session_state.KEY] = session_state.create(st.run_id, "agent")
        env = engine.Env(client,st,T.PilotConfig(),mode="live",new_run=True,save=False)
        def pick(packet,session):
            if session["turns"]:
                raise ValueError("manual decision needed")
            option, = [x for x in packet["choices"] if x.get("details",{}).get("opening_batch")]
            reply = dict(choice=option["id"], why="整套", cite=1)
            session_state.advance(session,packet,reply)
            return reply
        with patch.object(decisions,"decide",side_effect=pick) as model, patch.object(decisions,"stopped",return_value=False):
            for i, _ in enumerate(screens):
                if i == expire_at:
                    env.opening_order.run_id = "previous-run"
                result = engine.step(env)
                if result.kind != "acted":
                    break
        return result, client.sent, model.call_count

    def test_single_decision(self):
        screens = list(opening())
        result, sent, calls = self.replay(screens)
        self.assertEqual(result.kind,"acted", (result.step,result.message))
        self.assertEqual(calls,1)
        self.assertEqual(len(sent),len(screens))
        self.assertIn("1147,421",sent[-1])

    def test_mismatch_needs_another_decision_before_spend(self):
        for i, old, new in [(1,"重装、","先锋、"), (4,"希望2@","希望3@"),
                            (5,"希望=4/6","希望=5/6"), (18,"诺威尔","褐果")]:
            with self.subTest(step=i):
                screens = list(opening())
                screens[i] = screens[i].replace(old,new)
                result, sent, calls = self.replay(screens)
                self.assertEqual(result.kind,"stop")
                self.assertEqual(len(sent),i)
                self.assertEqual(calls,2)

    def test_expired_plan_cannot_spend_on_matching_card(self):
        result, sent, calls = self.replay(list(opening()), expire_at=5)
        self.assertEqual(result.kind, "stop")
        self.assertEqual(len(sent), 5)
        self.assertEqual(calls, 2)

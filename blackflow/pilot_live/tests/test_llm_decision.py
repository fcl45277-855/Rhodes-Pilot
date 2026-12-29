"""Run the live branch against synthetic observations. No device is connected."""
from copy import deepcopy
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bfpilot import engine, parse, state, types as T, policy_common, route, policy_nodes
from bfpilot import llm_decision as llm
from tests.test_decision_options import shop
from guide import decisions

ROOT = Path(__file__).resolve().parents[3]


class ModelTests(unittest.TestCase):
    def test_forced_hunt_transition_requires_a_single_free_mandatory_action(self):
        raw = ("# scene=rogue_run texts=4\n# info: 无路可逃(行动力耗尽, 被追猎): "
               "你耗尽了所有行动力 | 只能进这场特殊战斗: 无路可逃@657,638 → 编队/开始行动 → 交给用户打\n")
        p = parse.classify(parse.parse_see(raw))
        d = SimpleNamespace(action=p.actions[0])
        self.assertTrue(llm._forced_hunt_transition(p,[d]))
        self.assertFalse(llm._forced_hunt_transition(p,[d,d]))
        p.payload.cancel_xy = (40,600)
        self.assertFalse(llm._forced_hunt_transition(p,[d]))
        xy = (1198,552)
        a = SimpleNamespace(kind=T.ActKind.GO, cost={}, xy=xy, target="出发前往",
                            label="出发前往 (追猎·作战·血夜回魂)")
        d = SimpleNamespace(action=a, cites=["ark#53"])
        node = SimpleNamespace(name="血夜回魂",go_xy=xy)
        p = SimpleNamespace(kind=T.PageKind.MAP, payload=SimpleNamespace(selected=node),
            info=["追猎(行动力耗尽, 被追上了): 必须打一场特殊战斗 — 作战·血夜回魂 | 出发前往@1198,552(进编队 / 战斗; 没有别的选项)"])
        self.assertTrue(llm._forced_hunt_transition(p,[d]))
        node.name = "陌生旅伴"
        self.assertFalse(llm._forced_hunt_transition(p,[d]))
        node.name = "血夜回魂"
        a.cost = {"ap":1}
        self.assertFalse(llm._forced_hunt_transition(p,[d]))
        a.cost = {}
        p.info = []
        self.assertFalse(llm._forced_hunt_transition(p,[d]))

    def test_saved_ticket_toast_fading_does_not_change_loot(self):
        raw = ("# scene=rogue_run texts=27\n"
               "# info: 步骤/位置=玻利瓦尔肤层(第1层) | 目标生命4/4 护盾1 指挥经验33/36 希望1/18 源石锭27 | 收藏品3 | 总估价6 | 零件箱4/10\n"
               "# info: 战利品: “小格兰法洛” 每次敌人进入保护目标点时， 立刻对全场所有敌人造成5秒 晕眩 → 收下@156,541 | 都不要: 直接离开@439,412\n")
        def page(s):
            return parse.classify(parse.parse_see(s))
        before = page(raw.replace("锭27", "锭27 (右上提示: 已留存招募券，可在险)"))
        action = before.actions[0]
        self.assertTrue(llm.unchanged(before, page(raw), action))
        for src,dst in (("锭27","锭26"),("小格兰法洛","血孩子"),("@156","@456")):
            self.assertFalse(llm.unchanged(before, page(raw.replace(src,dst)), action))
        before.hud.hint = "其他提示"
        self.assertFalse(llm.unchanged(before, page(raw), action))

    def test_lake_name_requires_event_stage_description(self):
        raw = ("# scene=rogue_run texts=1\n"
               "# info: ⚠当前节点有一场事件带出来的战斗还没打: 紧急作战·湖中魔 | 出发前往@1198,552\n"
               "# info: 已选节点: 紧急作战·湖中魔 — 你被拖下了湖水，场地中有<侦测器> | 出发前往(行动力?)@1198,552\n")
        self.assertTrue(all("湖中魇" in ln for ln in parse.parse_see(raw).info))
        self.assertTrue(all("湖中魔" in ln for ln in parse.parse_see(raw.replace("侦测器","")).info))

    def test_hunt_button_drift_still_checks_the_prompt_and_destination(self):
        def popup(y, suffix="进编队"):
            btn = (657,y)
            return T.Page(T.PageKind.POPUP, payload=T.PopupPage(
                T.PopupKind.NO_ESCAPE, f"追猎 | 无路可逃@657,{y} → {suffix}", ok_xy=btn),
                actions=[T.Action(T.ActKind.CONFIRM, "进追猎", target="无路可逃", xy=btn)])
        p = popup(639)
        self.assertTrue(llm.unchanged(p, popup(638), p.actions[0]))
        self.assertFalse(llm.unchanged(p, popup(638, "不同提示"), p.actions[0]))
        self.assertFalse(llm.unchanged(p, popup(600), p.actions[0]))
        def panel(marker, stage="毛绒游戏", hint="你耗尽了所有行动力"):
            dest = (1198,552)
            view = T.MapView(player_xy=marker, panel_covers_map=True, hint=hint,
                             selected=T.SelectedNode(kind_text="作战", name=stage,
                                                     go_label="出发前往", go_xy=dest))
            return T.Page(T.PageKind.MAP, payload=view, actions=[
                T.Action(T.ActKind.GO, "出发前往", target=stage, xy=dest)])
        a = panel((741,445))
        self.assertTrue(llm.unchanged(a, panel((740,442)), a.actions[0]))
        self.assertFalse(llm.unchanged(a, panel((740,442), "在劫难逃"), a.actions[0]))
        self.assertFalse(llm.unchanged(a, panel((740,442), hint=""), a.actions[0]))

    def test_start_drift_only_on_idle_rogue_menu(self):
        def menu(x, **kwargs):
            xy = (x, 611)
            return T.Page(T.PageKind.ROGUE_MAIN, payload=T.RogueMainPage(start_xy=xy, **kwargs),
                          actions=[T.Action(T.ActKind.ENTER_RUN, "开始新的探索", target="开始探索",
                                            xy=xy, meta={"new_run": True})])
        page = menu(1090)
        act = page.actions[0]
        self.assertFalse(llm.same_point(act.xy, (1095, 611)))
        self.assertTrue(llm.unchanged(page, menu(1095), act))
        for other in (menu(1097), menu(1095, balance=9), menu(1095, continue_xy=act.xy),
                      menu(1095, giveup_xy=act.xy), menu(1095, unfinished_at="二层")):
            self.assertFalse(llm.unchanged(page, other, act))
        act.meta.clear()
        self.assertFalse(llm.unchanged(page, menu(1095), act))

    def test_ticket_price_label_is_not_part_of_the_description(self):
        row = dict(name="狙击招募券",op="buy",amount=4,ok_xy=[985,492],cancel_xy=[622,492],
                   desc="招募一个狙击干员价格价格")
        other = dict(row,desc="招募个狙击干员")
        self.assertTrue(llm.same_fields(row,other))
        for change in (dict(amount=8), dict(name="医疗招募券"), dict(desc="招募个医疗干员"),
                       dict(desc="招募一个狙击干员价格8"),dict(ok_xy=[920,492])):
            self.assertFalse(llm.same_fields(row,dict(other,**change)))

    def test_lullaby_confirmation_accepts_only_glyph_drift(self):
        from bfpilot import parse
        def event(label, effect):
            return parse.classify(parse.parse_see("# scene=rogue_run texts=2\n# info: 不期而遇事件=桑尼的邀请 | 选项1 帮它梳理绒毛(获得3希望)@947,203 | 选项2 "
                + label + "(" + effect + ")(已选中)@781,367 | 已选中一个选项, 确认: tap 1192,480"))
        p = event("唱一首摇篮曲", "获得10源石锭")
        a = next(a for a in p.actions if a.kind == T.ActKind.EVENT_CONFIRM)
        self.assertTrue(llm.unchanged(p,event("唱一首搖篮曲","获得10源石锭"),a))
        self.assertFalse(llm.unchanged(p,event("唱一首搖篮曲","消耗10源石锭"),a))

    def test_opening_rechecks_parsed_menu_after_difficulty(self):
        from bfpilot import parse
        def menu(x):
            return parse.classify(parse.parse_see("# scene=rogue_main texts=1\n# info: 主题=沉沦者的黑流树海 | 前瞻性投资系统余额=889 | 已获增益×2 | 没有进行中的探索: 开始探索@%d,611" % x))
        first = menu(1094)
        action = T.Action(T.ActKind.ENTER_RUN, "开始探索 (新的一局)", target="开始探索",
                          xy=(1094,611), meta={"new_run":True, "opening":True},
                          safety=T.Safety.NEEDS_USER, rule="R-S-01")
        self.assertTrue(llm.unchanged(first, menu(1093), action))
        self.assertFalse(llm.unchanged(first, menu(1050), action))
        action.meta["other"] = True
        self.assertFalse(llm.unchanged(first, menu(1093), action))

    def test_tianli_pond_shop_and_ending_topics_have_matching_sources(self):
        st = T.RunState(floor=7, target_ending="II")
        note = (ROOT/"knowledge"/llm._TIANLI_NOTE).read_text("utf8")
        for floor, task, tags, expected in [
            (7, "整层路线", [], "黑潭越层战"),
            (5, "商店购买", ["医疗招募券"], "刷券的代价"),
            (4, "商店出售", [], "跨层收支"),
            (5, "招募干员", [], "二结局补位"),
            (5, "整层路线", [], "五层二结局")]:
            st.floor = floor
            self.assertEqual(llm._tianli_topic(st, task, {"nodes":[]}, tags), expected)
            self.assertIn("**"+expected+"**", note)

    def test_clipped_balance_retries_without_authorizing_confirmation(self):
        raw = ("# scene=rogue_run texts=1\n"
               "# info: 步骤/位置=未萌生的摇篮 | 目标生命8/8 护盾4 指挥经验32/90 希望8/57 源石锭17 | 收藏品30\n"
               "# info: 不期而遇事件=无人商店 | 选项1 搬一个大桶(获得1件收藏品 ·战术背心)(已选中)@766,117"
               " | 已选中一个选项, 确认: tap 1192,230\n17@1224,34")
        before = parse.classify(parse.parse_see(raw))
        act = next(a for a in before.actions if a.kind == T.ActKind.EVENT_CONFIRM)
        clipped = raw.replace("源石锭17", "源石锭7").replace("17@", "7?@")
        for s, retry in ((clipped, True), (clipped.replace("7?@", "7@"), False),
                         (clipped.replace("战术背心", "悬丝傀儡"), False)):
            after = parse.classify(parse.parse_see(s))
            self.assertFalse(llm.unchanged(before, after, act))
            self.assertEqual(llm._hud_omission(before, after, act), retry)

    def test_clipped_spring_needs_overlapping_panel_for_real_charge(self):
        def panel(tail):
            return parse.classify(parse.parse_see(
                "# scene=rogue_run texts=4\n"
                "# info: 步骤/位置=甜美的伤口(第2层) | 目标生命5/6 指挥经验4/40 移动方式面板开着 | 总估价53 | 零件箱9/10\n"
                "# info: 当前位置@640,392 | 地图网格: ★=我 ○=空节点\n"
                "# info: 选择移动方式面板: 徒步跋涉(装载中): 徒步 → tap 1060,275 | 报废假肢 剩余1次: 相邻 → tap 1060,557 | 列表能上下滑: 滑动\n"
                "剩余1次@953,642  " + tail + "@1013,670"))
        for tail, end in [("装载后能够移动至周围12格内", "450"), ("别的文字", "300")]:
            page = panel(tail)
            action = policy_nodes.scroll_action(page, "move_panel_down")
            self.assertIn("1060,550 1060," + end, action.script)
            self.assertNotIn("重弹簧", [row.name for row in page.payload.move_panel.options])

    def test_barrel_icon_keeps_item_and_price(self):
        def effect(title, value):
            return parse.parse_event(["不期而遇事件=无人商店 | 选项1 " + title + "(" + value + ")@935,154"]).options[0].effect
        self.assertEqual(effect("搬一个大桶", "一 获得1件收藏品 ·渴血钳兽"), "获得1件收藏品 ·渴血钳兽")
        self.assertEqual(effect("先撬开木桶再说！", "“朋 消耗4源石锭，换一批更高级的收藏品"), "消耗4源石锭，换一批更高级的收藏品")
        self.assertIn("消耗8", effect("先撬开木桶再说！", "“朋 消耗8源石锭，换一批更高级的收藏品"))
        self.assertEqual(effect("搬一个大桶", "国 获得1件收藏品 “鸡尾酒针”"), "获得1件收藏品 “鸡尾酒针”")
        self.assertEqual(effect("先撬开木桶再说!", "“朋 消耗4源石锭，换一批更高级的收藏品"), "消耗4源石锭，换一批更高级的收藏品")
        self.assertIn("消耗8", effect("先撬开木桶再说!", "“朋 消耗8源石锭，换一批更高级的收藏品"))

    def test_named_event_rewards_need_confirmation_and_matching_result(self):
        from bfpilot import policy_events
        for event, choice, name, result, gain in (
                ("无人商店", "搬两个小桶", "坚御之手", "无人商店", True),
                ("无人商店", "搬一个大桶", "血孩子", "无人商店", False),
                ("无人商店", "搬一个大桶", "坚御之手", "回滚文明", False),
                ("回滚文明", "接过藏品", "设计师量尺", "回滚文明", True)):
            st = T.RunState(floor=2)
            ctx = T.Ctx(st, T.PilotConfig(), policy_common.PolicyData(), None, step=5)
            ev = T.EventPage(event, [T.EventOption(1, choice, "获得1件收藏品 ·" + name,
                             xy=(754, 270), selected=True)], confirm_xy=(1193, 398))
            page = T.Page(T.PageKind.EVENT, payload=ev)
            d = policy_events.option_decision(page, ev, ctx, choice, "核对", ["LLM"])
            state.apply_memo(st, d.memo, 5)
            self.assertEqual(st.relics, [])
            p = T.TrivialPage(kind=T.TrivialKind.EVENT_RESULT, text="事件引子/结果页: " + result + " | 点空白继续")
            for step in (6, 7):
                state.observe(st, T.Page(T.PageKind.TRIVIAL, payload=p), step)
            self.assertEqual(st.relics, [name] if gain else [])

    def test_replacement_offer_proves_loss_when_count_is_missing(self):
        st = T.RunState(floor=2, relics=["林中小手"])
        st.flags["_lg_swap"] = dict(selected="林中小手", count=6, step=10)
        for title in ("继续赞助它", "接过藏品"):
            ev = T.EventPage("回滚文明", [T.EventOption(1, title, "获得1件收藏品 ·设计师量尺")])
            state.observe(st, T.Page(T.PageKind.EVENT, payload=ev), 12)
            self.assertEqual(st.relics, [] if title == "接过藏品" else ["林中小手"])

    def test_spring_icon_and_punctuation_keep_cost_checks(self):
        def payload(text, effect="获得3希望"):
            return llm.clean(parse.parse_event([
                "不期而遇事件=金色凝滞 | 选项1 抚摸静止的小动物(获得2行动力)@971,159 | "
                f"选项2 向泉水许愿({effect})@934,324", "事件描述: " + text]))
        a = payload("它是何人留在此处的?")
        self.assertEqual(a["options"][1]["effect"], "获得3希望")
        self.assertTrue(llm.same_fields(a, payload("它是何人留在此处的？", "口 获得3希望")))
        self.assertFalse(llm.same_fields(a, payload("它是何人留在此处的？", "口 获得2希望")))
        self.assertFalse(llm.same_fields(a, payload("另一个事件？")))

    def test_exit_pool_title_requires_description_and_both_options(self):
        opts = "选项1 说服同伴(获得1件加工品)@755,121 | 选项2 召集同伴(使用留存的券招募干员)@924,362"
        intro = "你在密林中发现了一处黑色的池塘。"
        def event(labels, text):
            return parse.parse_event(["不期而遇事件=正 | " + labels, "事件描述: " + text])
        repaired = event(opts, "险路尽头" + intro)
        self.assertEqual((repaired.title, repaired.description), ("险路尽头", intro))
        self.assertEqual(event(opts, intro).title, "正")
        self.assertEqual(event(opts.split(" | ")[0], "险路尽头" + intro).title, "正")

    def test_agent_only_skips_low_yield_prompt_after_choosing_an_exit(self):
        plan = T.RoutePlan(end="exit", legs=[T.Leg("walk",(0,0),(1,0))], ap_left=1)
        ctx = SimpleNamespace(llm_active=True, llm_session={"mode":"agent"})
        for choice in ("STOP","A1","R0","",None):
            ctx.llm_route = {"choice":choice}
            self.assertFalse(policy_nodes._agent_kept_route(ctx,plan))
        ctx.llm_route = {"choice":"R1"}
        self.assertTrue(policy_nodes._agent_kept_route(ctx,plan))
        ctx.llm_active = False
        self.assertFalse(policy_nodes._agent_kept_route(ctx,plan))
        ctx.llm_active = True
        plan.end = "hunt"
        self.assertFalse(policy_nodes._agent_kept_route(ctx,plan))

    def test_confirm_level_checks_selection_not_one_pixel_ocr_shift(self):
        from bfpilot.policy_opening import DifficultyView, _select
        from dataclasses import replace
        page = T.Page(T.PageKind.DIFFICULTY, payload=T.TextPage(lines=["保密等级"]),signature="difficulty")
        a = DifficultyView(levels=[(14,(529,226)),(13,(533,379))], middle=13, select_xy=(1218,379),
                           middle_direct=True, locked={14}, support=2)
        b = replace(a, levels=[(14,(529,226)),(13,(521,379))],select_xy=(1219,379))
        action = _select(a,13,"II","",[]).action
        for after, ok in ((b,True), (replace(b,middle=12),False), (replace(b,locked={13,14}),False),
                          (replace(b,conflict=True),False), (replace(b,select_xy=(1219,401)),False)):
            with patch("bfpilot.policy_opening.parse_difficulty",side_effect=[a,after]):
                self.assertEqual(llm.unchanged(page,page,action),ok)

    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def setUp(self):
        self.st = T.RunState(floor=4,ingots=120,hope=12,squad_name="文明开化分队",run_id="test")
        self.ctx = T.Ctx(self.st,T.PilotConfig(),self.pd,engine.load_kb(),step=1)

    def test_boost_tick_glow_needs_both_buttons_and_same_recipient(self):
        def frame(x, name="塔露拉", cancel="放弃@970,677"):
            raw = ("# scene=rogue_squad_pick texts=5\n"
                   f"# info: 收藏品增益招募(招募后激活收藏品增益): 干员={name} | 右侧干员: {name}@650,183\n"
                   "# info: 技能(从上到下): 照霎白夜[自动回复/自动触发]@49,462: 攻击\n"
                   f"# info: 完成: 招募并增益@{x},676 | {cancel} | 换技能: tap 技能名 (第3个技能: swipe 180,600 180,420)\n")
            return parse.classify(parse.parse_see(raw))
        before = frame(1179)
        self.assertEqual(before.payload.confirm_xy,(1158,677))
        for kind in (T.ActKind.SCROLL,T.ActKind.SQUAD_CONFIRM):
            action = next(a for a in before.actions if a.kind == kind)
            self.assertTrue(llm.unchanged(before,frame(1166),action))
            for other in (frame(1166,"陈"),frame(1111),frame(1166,cancel="")):
                self.assertFalse(llm.unchanged(before,other,action))

    def test_boss_synopsis_dashes_never_change_target_or_ap(self):
        x = dict(name="铁腕迷思",kind_text="险路恶敌",desc="碎片一—那些",go_label="加工品前往",go_cost=1)
        y = dict(x,desc="碎片——那些")
        self.assertTrue(llm.same_fields(x,y))
        for changed in [dict(y,name="其他"),dict(y,go_cost=2),dict(y,desc="碎片一那些"),dict(y,desc="碎片——其他")]:
            self.assertFalse(llm.same_fields(x,changed))

    def test_civilization_card_faint_letters_only_on_free_preview(self):
        desc = "消除实托邦中的理想源后获得2点行动力和4个随机收藏品，不受实托邦方针影响"
        option = T.CardOption("文明开化分队", (1032,467), desc)
        after = T.Page(T.PageKind.CARDS, payload=T.CardsPage(step="选择分队",options=[option]))
        after.actions = parse.build_actions(after)
        before = deepcopy(after)
        before.payload.options[0].desc = desc.replace("行动力", "动力").replace("邦方针", "方针")
        action = before.actions[0]
        self.assertTrue(llm.unchanged(before, after, action))
        self.assertNotEqual(before.payload.options[0].desc, desc)
        for modified in (desc.replace("4个","3个"), desc.replace("不受","受"), desc.replace("2点","1点")):
            other = deepcopy(after)
            other.payload.options[0].desc = modified
            self.assertFalse(llm.unchanged(before, other, action))
        action.cost = {"hope":1}
        self.assertFalse(llm.unchanged(before, after, action))

    def test_card_recheck_after_scroll_and_confirm_animation(self):
        option = T.CardOption("文明开化分队",(1032,467))
        before = T.Page(T.PageKind.CARDS,payload=T.CardsPage(step="选择分队",options=[option]))
        before.actions=parse.build_actions(before)
        after=deepcopy(before)
        after.actions[0].xy=(1029,466)
        self.assertTrue(llm.unchanged(before,after,before.actions[0]))
        after.actions[0].xy=(1020,466)
        self.assertFalse(llm.unchanged(before,after,before.actions[0]))
        before.payload.selected="文明开化分队"
        before.payload.confirm_xy=(1028,596)
        after=deepcopy(before)
        after.payload.confirm_xy=(1028,595)
        self.assertTrue(llm.unchanged(before,after,before.actions[0]))
        after.payload.selected="指挥分队"
        self.assertFalse(llm.unchanged(before,after,before.actions[0]))

    def test_bobbing_marker_does_not_hide_map_or_resource_changes(self):
        before=T.Page(T.PageKind.MAP,payload=T.MapView(player_xy=(438,345)),
                      hud=T.Hud(floor=1,ap=6))
        before.signature=parse.page_signature(before)
        action=T.Action(T.ActKind.SELECT_NODE,label="选中 作战",target="作战",xy=(539,345))
        before.actions=[action]
        after=deepcopy(before)
        after.payload.player_xy=(438,342)
        after.actions[0].xy=(539,342)
        after.signature=parse.page_signature(after)
        self.assertTrue(llm.unchanged(before,after,action))
        for obj,attr,new in [(after.hud,"ap",5),(after.payload,"player_xy",(539,342)),
                             (after.payload,"panel_covers_map",True),(after.actions[0],"target","商店")]:
            with patch.object(obj,attr,new):
                self.assertFalse(llm.unchanged(before,after,action))

    def test_weak_shield_digit_requires_new_map_read_not_permission(self):
        a = T.Action(T.ActKind.SELECT_NODE,label="选中 ○",target="○",xy=(940,244))
        p = T.Page(T.PageKind.MAP,payload=T.MapView(player_xy=(740,244)),
                   hud=T.Hud(floor=3,ap=7,life=6,shield=1,ingots=34), actions=[a])
        p.signature = parse.page_signature(p)
        q = deepcopy(p)
        q.hud.shield = 7
        q.payload.player_xy = (740,241)
        q.signature = parse.page_signature(q)
        q.texts = [T.OcrText("7",272,41,True)]
        self.assertFalse(llm.unchanged(p,q,a))
        self.assertTrue(llm._hud_omission(p,q,a))
        with patch.object(q.texts[0],"low_conf",False):
            self.assertFalse(llm._hud_omission(p,q,a))
        with patch.object(q.hud,"ingots",33):
            self.assertFalse(llm._hud_omission(p,q,a))
        with patch.object(q.actions[0],"target","作战"):
            self.assertFalse(llm._hud_omission(p,q,a))
        q.hud.shield = 1
        self.assertTrue(llm.unchanged(p,q,a))

    def test_walk_needs_fresh_hp_matching_run_when_initial_ocr_missed_it(self):
        self.st.life,self.st.life_max,self.st.life_stale=4,4,False
        action=T.Action(T.ActKind.GO,label="步行前往",xy=(1195,552))
        p=T.Page(T.PageKind.MAP,payload=T.MapView(player_xy=(438,342)),
                 hud=T.Hud(floor=4,ap=6),actions=[action])
        q=deepcopy(p)
        q.hud.life=q.hud.life_max=4
        baseline=llm.movement_baseline(p,action,self.st)
        self.assertTrue(llm.unchanged(baseline,q,action))
        self.assertFalse(llm.unchanged(baseline,p,action))
        for field,value in [("life",3),("life_max",5),("ap",5)]:
            with patch.object(q.hud,field,value):
                self.assertFalse(llm.unchanged(baseline,q,action))
        for field,value in [("life_stale",True),("floor",3)]:
            with patch.object(self.st,field,value):
                self.assertIs(llm.movement_baseline(p,action,self.st),p)

    def test_zoomed_map_all_targets_must_follow_marker(self):
        p=T.Page(T.PageKind.MAP,payload=T.MapView(player_xy=(675,513),zoomed=True),
                 hud=T.Hud(floor=1,ap=2))
        p.actions=[T.Action(T.ActKind.SELECT_NODE,label=n,target=n,xy=(x,513))
                   for x,n in [(501,"紧急作战"),(848,"险路尽头")]]
        q=deepcopy(p)
        q.payload.player_xy=(675,506)
        for a in q.actions:
            a.xy=(a.xy[0],506)
        p.signature,q.signature=map(parse.page_signature,(p,q))
        self.assertTrue(llm.unchanged(p,q,p.actions[1]))
        q.actions[0].xy=(501,507)
        self.assertFalse(llm.unchanged(p,q,p.actions[1]))
        q.payload.player_xy=(674,511)
        q.signature=parse.page_signature(q)
        for a,b in zip(p.actions,q.actions):
            b.xy=(a.xy[0]-1,511)
        self.assertTrue(llm.unchanged(p,q,p.actions[1]))
        q.actions[0].xy=(501,511)
        self.assertFalse(llm.unchanged(p,q,p.actions[1]))

    def test_empty_appraisal_preserves_part_name(self):
        raw="parts 2件 (零件箱写 2/12 ✓) [3372ms]: 板藤(估价) | 白模鸟(估价1)"
        self.assertEqual(parse.parse_parts(raw)["items"],[("板藤",None),("白模鸟",1)])

    def test_map_label_behind_parts_box(self):
        raw=("parts 5件 (零件箱写 4/10, 数目对不上: 再查) [1707ms]: "
             "报废假肢(估价1) | 种子×2(估价2) | 白模鱼(估价1) | 险路尽头(估价)")
        out=parse.parse_parts(raw)
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["items"]),4)
        for before,after in [("4/10","5/10"),("5件","6件"),("险路尽头","未识别"),
                             ("白模鱼(估价1)","白模鱼(估价)"),("险路尽头(估价)","险路尽头(估价3)")]:
            self.assertFalse(parse.parse_parts(raw.replace(before,after))["ok"])

    def test_formation_rereads_an_incomplete_roster(self):
        raw="# scene=formation texts=3\n# info: 肉鸽编队 3/7: 机械师 Lv80@273,214 | 卡达 Lv60@266,339"
        def frame(s):
            return SimpleNamespace(see=engine.parse_see_text(raw+s+"\n# info: 开始行动@1081,667"))
        first,last=frame(""),frame(" | 褐果 Lv60@265,462")
        reads=iter([first,first,last])
        env=SimpleNamespace(client=SimpleNamespace(observe=lambda:next(reads)),mode="live")
        self.assertIs(engine._settled_observation(env),last)

    def test_node_panel_waits_for_transient_template_cells(self):
        frames = iter(engine.parse_see_text("# info: 已选节点: 事件·不期而遇\n# info: "+line)
                      for line in ("画面上不明显、按整层版型(fork)补上的: 节点2个: [↑1]", "已稳定"))
        env = SimpleNamespace(client=SimpleNamespace(observe=lambda:SimpleNamespace(see=next(frames))), mode="live")
        self.assertIn("已稳定",engine._settled_observation(env).see.raw)

    def test_distant_walk_hint_with_tied_shortest_paths(self):
        def board(path):
            return llm.canonical_walk_hints({"nodes":[{"steps":3,"route":path}]})
        self.assertEqual(board("→↓→"),board("→→↓"))
        self.assertNotEqual(board("→↓→"),board("→→↑"))
        self.assertNotEqual(board("→↓→"),board("→↓"))

    def test_walk_button_merged_and_split_cost(self):
        def read(x,text):
            raw=("# scene=rogue_run texts=2\n# info: 已选节点: 事件·不期而遇 — 奇遇。 | "
                 f"步行前往(行动力-1)@{x},553 | 点别的节点可改选\n{text}@{x},553")
            return parse._payload_for(T.PageKind.MAP,engine.parse_see_text(raw),None).selected.go_xy
        self.assertTrue(llm.same_point(read(1171,"-1步行前往"),read(1194,"-1@1123,553  步行前往")))
        self.assertEqual(read(1171,"步行前往"),(1171,553))
        self.assertEqual(read(1156,"-1步行前往"),(1194,553))

    def test_hunt_search_keeps_ordinary_exit_and_persuades_at_pool(self):
        st=self.st
        st.floor,st.target_ending=1,"I"
        start,end=(3,2),(4,2)
        graph=SimpleNamespace(player=start)
        hunt=SimpleNamespace(end="hunt",legs=[SimpleNamespace(src=start,dst=(2,2))])
        leave=SimpleNamespace(end="exit",exit=end,ap_left=1,legs=[SimpleNamespace(src=start,dst=end)])
        req=SimpleNamespace(reserve_ap=0,allow_no_exit=True,beam=20)
        alt=T.PlanRequest(ap=2,exits={end:T.ExitGoal(T.NodeKind.DEAD_END,50)})
        board={"coverage":{"missing_details":[]}}
        with patch.object(llm.map_context,"snapshot",return_value=board), \
             patch.object(llm.map_context,"_movement",return_value=({}, {}, {})), \
             patch.object(llm,"candidates",side_effect=[[hunt],[leave]]), \
             patch.object(llm,"describe",side_effect=lambda g,r,p,i:dict(id=f"R{i}",end=p.end)) as desc, \
             patch.object(llm,"packet",return_value={"map":board,"state":{},"blocking":[],"choices":[hunt,leave]}), \
             patch("bfpilot.route_review.compare",return_value={}), \
             patch.object(decisions,"decide",return_value={"choice":"R2","why":"三战出层","cite":1}):
            selected,issues=llm.select_route(graph,None,self.ctx,req,hunt,None,(leave,alt))
            self.assertIs(selected,leave)
            self.assertFalse(issues)
            self.assertIs(desc.call_args.args[1],alt)
        st.flags["plan_ahead"]=dict(floor=1,end="exit",confirmed_exit=True,legs=[dict(purpose="exit")])
        from tests.test_c_helpers import event_page
        event=event_page("险路尽头",[("说服同伴","获得1件加工品"),("离开黑池","返回")])
        with patch.object(policy_nodes,"map_vars",return_value=dict(floor=1,hunt_preferred_this_floor=True)):
            self.assertEqual(policy_nodes._dead_end(event.payload,self.ctx)[0],"说服同伴")
            self.assertFalse(policy_nodes.dead_end_leave_allowed(self.ctx)[0])
        st.target_ending="IV"
        self.assertFalse(policy_nodes._committed_first_exit(self.ctx))

    def test_move_panel_parentheses_keep_range_and_charges_strict(self):
        row=dict(name="报废假肢",loaded=False,uses_left=1,effect="相邻8格(可移动1次)")
        self.assertTrue(llm.same_fields(row,dict(row,effect="相邻8格(可移动1次）")))
        for key,value in [("loaded",True),("uses_left",0),("effect","相邻4格(可移动1次）")]:
            self.assertFalse(llm.same_fields(row,dict(row,**{key:value})))

    def test_encounter_ellipsis_keeps_cost_name_and_effect_strict(self):
        panel=dict(kind_text="事件",name="不期而遇",desc="老对头.....奇遇不会老去",go_label="步行前往",go_cost=1)
        changed=dict(panel,desc="老对头......奇遇不会老去")
        self.assertTrue(llm.same_fields(panel,changed))
        for field,value in [("go_cost",2),("name","得偿所愿"),("desc","老对头......奇遇不会老去-1")]:
            self.assertFalse(llm.same_fields(panel,dict(changed,**{field:value})))

    def test_civ_house_can_save_cash_only_with_verified_life(self):
        from bfpilot import policy_events as events
        from tests.test_c_helpers import event_page
        p=event_page("沉寂之屋",[("清理门上的人形藤蔓","消耗2目标生命值，获得笼控器"),
                               ("试图和人形藤蔓交流","消耗8源石锭，获得笼控器"),("离开","多一事不如少一事")],
                     ys=[151,310,465])
        for hp,shield,stale,expected in [(6,2,False,"清理门上的人形藤蔓"),(6,2,True,"离开"),
                                         (4,2,False,"清理门上的人形藤蔓"),(6,0,False,"清理门上的人形藤蔓"),
                                         (3,0,False,"清理门上的人形藤蔓"),(2,9,False,"离开")]:
            st=T.RunState(floor=2,squad_name="文明开化分队",target_ending="I",difficulty=12,
                          life=hp,life_max=6,life_stale=stale,shield=shield,ingots=14,box_count=4,box_cap=12)
            c=T.Ctx(st,T.PilotConfig(),self.pd,self.ctx.kb,step=3)
            c.vars=policy_common.derive_vars(st,p,self.pd)
            self.assertEqual(events.decide_event(p,c).action.target,expected)

    def test_house_resume_rechecks_selected_payment(self):
        from bfpilot import policy_events as events
        from tests.test_c_helpers import event_page
        vine, cash = "清理门上的人形藤蔓", "试图和人形藤蔓交流"
        for selected, expected in [(0,T.ActKind.EVENT_CONFIRM),(1,T.ActKind.EVENT_OPTION)]:
            p = event_page("沉寂之屋",[(vine,"消耗2目标生命值，获得笼控器 ·笼控器"),
                           (cash,"消耗8源石锭，获得笼控器"),("离开","多一事不如少一事")],
                           selected=selected, confirm_xy=(1192,230), hud=T.Hud(life=4,shield=2,ingots=21))
            st = T.RunState(floor=1,squad_name="地质调查分队",target_ending="II",life=4,life_stale=False,ingots=21,
                            pending=T.Pending("event",target=cash,data={"title":"沉寂之屋","option":cash,"tapped":True}))
            c = T.Ctx(st,T.PilotConfig(),self.pd,self.ctx.kb,step=3)
            c.vars = policy_common.derive_vars(st,p,self.pd)
            result = events.decide_event(p,c)
            self.assertIsNotNone(result.action, result)
            self.assertEqual(result.action.kind, expected)
            if selected == 0:
                self.assertIn(vine, result.reason)
                self.assertEqual(result.action.xy, p.payload.confirm_xy)
            else:
                self.assertEqual(result.pending.target, vine)

    def test_battle_synopsis_punctuation_and_target_check(self):
        panel = dict(kind_text="作战",name="陌生旅伴",desc="不会孤单-“你也迷路了？",go_label="出发前往")
        for text in ("不会孤单—一“你也迷路了？","不会孤单——“你也迷路了?"):
            self.assertTrue(llm.same_fields(panel,dict(panel,desc=text)))
        for change in (dict(go_cost=1),dict(name="急不可耐"),dict(desc="生命-1"),dict(kind_text="紧急作战")):
            self.assertFalse(llm.same_fields(panel,dict(panel,**change)))

    def test_example_growth_and_coverage(self):
        page = parse.classify(parse.parse_see((ROOT/"examples/map1.txt").read_text(encoding="utf-8")))
        st = self.st
        st.parts = [T.PartEntry("生逝",value=13)]
        st.squad = [T.OperatorEntry("塔露拉",True),T.OperatorEntry("诺威尔")]
        st.relics = ["医者-新典训"]
        state.observe(st,page,1)
        self.ctx.vars = policy_common.derive_vars(st,page,self.pd)
        data = {}
        policy_nodes.plan_for_display(page,self.ctx,context_sink=data)
        json.dumps(data,allow_nan=False)
        self.assertTrue(data["preview_only"])
        self.assertEqual(data["mission"]["map"]["source"],"current")
        self.assertEqual(data["feedback"]["recent"],[])
        self.assertEqual(len(data["choices"]),len(data["comparison"]["routes"]))
        self.assertEqual(data["comparison"]["routes"][1]["vs_baseline"]["appraisal_gain"],3)
        self.assertTrue(data["blocking"])
        self.assertEqual(len(data["map"]["nodes"]),34)
        self.assertEqual(data["state"]["parts"][0]["value"],13)
        self.assertEqual(data["state"]["relics"][0]["preferred_target"],"诺威尔")
        self.assertTrue(any("生逝" in row["excerpt"] for row in data["evidence"]))
        self.assertTrue(any("不期" in row["excerpt"] for row in data["evidence"]))
        self.assertGreater(len(data["choices"]),1)
        for c in data["choices"]:
            cash = st.ingots
            for leg in c["legs"]:
                step = leg["growth"]
                self.assertEqual(step["cash_before"],cash)
                self.assertEqual(step["appraisal_gain"],3*min(1,cash))
                cash = max(cash-1,0)
                self.assertEqual(step["cash_after"],cash)
        with self.assertRaises(ValueError):
            decisions.decide(data|dict(preview_only=False),"agent",timeout=0)

    def test_box_prices_are_per_copy(self):
        import sys
        with patch.object(sys,"path",[str(ROOT/"recognition/scripts"),*sys.path]):
            import arkflow
        lines = []
        e = SimpleNamespace(dry=True,screen=lambda **kw:(None,[dict(t="零件箱容量",x=80,y=400,h=5)]))
        r = SimpleNamespace(e=e,say=lines.append)
        # Cards fill down the three rows before starting a second column.
        pg = dict(have=2,cap=8,items=[dict(name="生逝",value=v,known=True,desc="",col=0,row=i)
                                    for i,v in enumerate([13,4])])
        with patch.object(arkflow.arkinfo,"rogue_parts_page",return_value=pg), \
             patch.object(arkflow.arkinfo,"_cy",return_value=400), \
             patch.object(arkflow.arkinfo,"parts_summary_lines",return_value=[]):
            arkflow.rogue_parts(r,[])
        st = self.st
        st.flags["inv_unsure"] = {"step":1}
        engine._absorb_parts(SimpleNamespace(state=st),SimpleNamespace(text="\n".join(lines)))
        self.assertEqual([(x.name,x.value) for x in st.parts],[("生逝",13),("生逝",4)])
        self.assertFalse(st.flags.get("inv_unsure"))

    def test_empty_guide_route_replans_with_available_engine(self):
        cells = {(0,0):"★我",(1,0):"未知的诡秘",(2,0):"险路尽头"}
        grid = T.GridMap(cells=cells, edges={((1,0),(2,0))})
        view = T.MapView(player_xy=(420,330), grid=grid, floor_grid=deepcopy(grid), spacing_px=101)
        graph = route.build_graph(view, T.FloorMemory(1,player_cell=(0,0)), T.Anchor((0,0)))
        item = T.CarriedItem("标准引擎",2,T.MOVE_ITEMS["标准引擎"], max_spend=0)
        req = T.PlanRequest(ap=2, items=[item], exits={(2,0):T.ExitGoal(T.NodeKind.DEAD_END,65)},
                            values={(1,0):100}, allow_no_exit=False)
        guide = route.plan(graph,req)
        self.assertFalse(guide.legs)
        self.assertFalse(llm._options(self.ctx,graph,req,guide,[]))
        item.max_spend = 1
        options = llm._options(self.ctx,graph,req,guide,[])
        self.assertEqual([(leg.mode,leg.dst) for leg in options[0].legs],
                         [("标准引擎",(1,0)),("walk",(2,0))])

    def test_real_route_policy_uses_second_plan(self):
        st,ctx = self.st,self.ctx
        st.ap,st.ap_seen_step,st.move_mode = 4,1,"walk"
        st.squad = [T.OperatorEntry("塔露拉",True)]
        mem = st.floors["4"] = T.FloorMemory(4,player_cell=(0,0))
        cells = {(0,0):"★我",(0,1):"未知的诡秘",(1,0):"不期而遇",(1,1):"险路尽头"}
        edges = {((0,0),(0,1)),((0,0),(1,0)),((0,1),(1,1)),((1,0),(1,1))}
        grid = T.GridMap(cells=cells,edges=edges)
        view = T.MapView(player_xy=(420,330),grid=grid,floor_grid=deepcopy(grid),template_fit="吻合",
                         template="test",floor_node_count=4,offscreen_count=0,spacing_px=101)
        for rel,name in list(cells.items())[1:]:
            view.nodes.append(T.MapNode(rel,name,T.node_kind(name),xy=(420+101*rel[0],330+101*rel[1])))
        flags = st.flags
        # A guessed source cannot become a confirmed cell merely by saving the result twice.
        flags.update(utopia_present_f4=True,utopia_type_f4="易碎同盟",utopia_policy_f4="改良",
                     utopia_source_guess_f4=["0,1"],utopia_effect_f4="测试")
        graph = route.build_graph(view,mem,T.Anchor((0,0)))
        guessed = policy_nodes.utopia_memo(ctx,4,graph,view)
        self.assertNotIn("flags.utopia_source_f4",guessed)
        self.assertNotIn("flags.utopia_range_f4",guessed)
        flags.clear()
        page = T.Page(T.PageKind.MAP,hud=T.Hud(ap=4,floor=4,move_mode="walk"),payload=view)
        page.actions = parse.build_actions(page)
        ctx.llm_active = True
        ctx.vars = policy_common.derive_vars(st,page,self.pd)
        seen = []
        def respond(packet):
            seen.append(packet)
            return dict(choice="R2",why="保留出口",cite=1)
        with patch.object(decisions,"decide",side_effect=respond),patch.object(policy_nodes,"_info_gathering",return_value=None):
            memo = {}
            d = policy_nodes.plan_and_hop(page,view,ctx,memo)
        self.assertTrue(seen,d)
        p = seen[0]
        self.assertFalse(p["blocking"])
        self.assertFalse(p["preview_only"])
        self.assertEqual(d.action.kind,T.ActKind.SELECT_NODE,d)
        first,second = (c["legs"][0]["dst"] for c in p["choices"][:2])
        self.assertNotEqual(first,second)
        self.assertEqual(d.pending.data["dst"],list(second))
        self.assertEqual(memo["flags.plan_ahead"]["visits"][0]["cell"],list(second))

    def test_engine_rechecks_before_buying_second_choice(self):
        for changed in (False,True):
            page = shop("黑色郁金香","老近卫军之锋")
            page.texts = [T.OcrText(item.name,*item.xy) for item in page.payload.items]
            page.actions = parse.build_actions(page)
            after = deepcopy(page)
            if changed:
                after.payload.items[1].price += 1
            env = engine.Env(SimpleNamespace(),T.RunState(floor=4,ingots=120,hope=12),self.ctx.config,
                             pd=self.pd,kb=self.ctx.kb,mode="live",save=False)
            with patch.dict(os.environ,RHODES_LLM_MODE="agent"), \
                 patch.object(engine,"observe_and_classify",side_effect=[(None,page),(None,after)]), \
                 patch.object(decisions,"decide",return_value=dict(choice="A2",why="主力能用",cite=1)) as model, \
                 patch.object(engine,"execute",return_value=("acted",None,"ok",{})) as execute:
                out = engine.step(env)
            self.assertTrue(model.called,out)
            self.assertEqual(len(model.call_args.args[0]["choices"]),2)
            if changed:
                self.assertEqual(out.kind,"stop",out)
                execute.assert_not_called()
                self.assertIsNone(env.state.pending)
            else:
                self.assertEqual(out.kind,"acted",out)
                self.assertEqual(execute.call_args.args[1].action.target,"老近卫军之锋")
                from bfpilot.run_memory import summary
                self.assertEqual(summary(env.state)["pending"]["model"]["choice"],"A2")

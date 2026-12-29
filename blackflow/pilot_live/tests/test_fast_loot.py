import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bfpilot import agent_actions, engine, llm_decision, parse, policy_common, types as T


class FastLootTests(unittest.TestCase):
    def test_verified_stat_bonus_and_quoted_relic_are_free_not_choices(self):
        items = ["古怪的长笛 希望+4，可携带干员+1", "“小格兰法洛” 每次敌人进入保护目标点时， 立刻对全场所有敌人造成5秒 晕眩"]
        for item in items:
            row = "战利品: " + item + " → 收下@156,541 | 都不要: 直接离开@439,412"
            with self.subTest(item=item):
                self.assertEqual(self.review(row).memo, {"relics_gain":item.split()[0]})
                self.review(row.replace(item, item.split()[0]+" 未知效果"), True)
                self.review(row.replace(item, item+" 消耗1点目标生命"), True)

    @classmethod
    def setUpClass(cls):
        cls.pd, cls.kb = engine.load_pd(), engine.load_kb()

    def review(self, row, model=False, count=3):
        raw = ("# scene=rogue_run texts=27\n"
               f"# info: 步骤/位置=玻利瓦尔肤层(第1层) | 目标生命3/4 护盾2 指挥经验7/36 希望4/18 源石锭22 | 收藏品4 | 总估价5 | 零件箱{count}/12\n"
               "# info: " + row)
        page = parse.classify(parse.parse_see(raw))
        state = T.RunState(floor=1, difficulty=14, target_ending="II", squad_name="文明开化分队",
                           box_count=count, box_cap=12)
        ctx = T.Ctx(state, T.PilotConfig(), self.pd, self.kb, step=12)
        ctx.llm_session = {"mode": "agent"}
        ctx.vars = policy_common.derive_vars(state, page, self.pd)
        env = SimpleNamespace(user_choice=None, formation_picks=[], new_run=False, invocation_actions=0)
        first = agent_actions.dispatch(page, ctx)
        with patch("guide.decisions.decide", return_value=dict(choice="STOP", why="model")) as decide:
            d = llm_decision.review(env, page, ctx, first)
        self.assertEqual(decide.call_count, int(model))
        if not model:
            self.assertEqual(d.policy, "free_battle_reward")
            self.assertEqual(d.action.kind, T.ActKind.TAKE)
        return d

    def test_only_open_unambiguous_voucher_selection(self):
        row = "战利品: “抉择” 选择一张招募券 → 选择@156,541 (打开N选1的零件页) | 都不要: 直接离开@440,413"
        self.assertEqual(self.review(row).pending.kind, "loot_pick")
        self.review(row.replace("一张","两张"), True)
        self.review(row.replace("选择一张","消耗2希望选择一张"), True)

    def test_single_protocol_only_opens_verified_ticket(self):
        row = ("战利品: 堡垒协议招募券 招募一个重装或辅助干员 队伍中已有7名同类干员"
               " → 收下@156,541 | 都不要: 直接离开@440,413")
        self.assertEqual(self.review(row).pending.data["ticket"], "堡垒协议招募券")
        self.review(row.replace("辅助","医疗"), True)
        self.review(row.replace("招募一个","扣除1希望招募一个"), True)

    def test_recruit_buttons_on_empty_pick_summary(self):
        row = ("0选1(只能拿一个):  | 点想要那张卡下面的按钮\n"
               "破坏协议招募券@479,322  或是@638,325  前线统合招募券@797,323\n"
               "招募一个术师或特种干员@480,361  招募一个先锋、近卫、重@796,361\n"
               "装或特种干员@796,382\n招募@481,510  招募@795,510")
        self.review(row, True)
        def picks(raw):
            return parse.classify(parse.parse_see("# scene=rogue_run texts=8\n# info: " + raw)).payload.cards
        cards = picks(row)
        self.assertEqual([(c.name, c.xy) for c in cards],
                         [("破坏协议招募券", (481, 510)), ("前线统合招募券", (795, 510))])
        self.assertIn("重装", cards[1].effect)
        for src, dst in [("招募@795", "招募@751"), ("重@796", "重?@796"), ("招募@481", "收下@481")]:
            self.assertFalse(picks(row.replace(src, dst)))

    def test_vanguard_ticket_opens_recruit_without_choosing(self):
        d = self.review("战利品: 先锋招募券 招募一个先锋干员 队伍中已有0名同类干员 → 收下@156,542 | 都不要: 直接离开@439,412")
        self.assertEqual((d.pending.kind, d.pending.target, d.pending.data["cls"]), ("recruit", "", "先锋"))
        self.assertEqual(d.action.xy, (156, 542))
        self.assertFalse(d.memo)

    def test_direct_before_choice_and_refresh_each_button(self):
        choice = "“抉择” 选择一个零件 → 选择@157,539 (打开N选1的零件页)"
        relic = "凯旋号角 敌人受到的一次性晕眩、寒冷、冻结等异常效果影响时间提高75%"
        d = self.review("战利品: " + choice + " | 目标生命 +1 → 收下@421,541 | " + relic + " → 收下@686,541")
        self.assertEqual(d.action.target, "目标生命 +1")
        d = self.review("战利品: " + choice + " | " + relic + " → 收下@421,541")
        self.assertEqual(d.memo, {"relics_gain": "凯旋号角"})
        self.assertEqual(d.action.xy, (421, 541))
        d = self.review("战利品: " + choice + " | 狙击招募券 → 收下@421,541")
        self.assertEqual(d.pending.kind, "loot_pick")
        self.review("2选1(只能拿一个): 紧急逃生座椅(加工品): 移动 → 收下@481,510 或 种子(自然物): 培育 → 收下@743,510", True)

    def test_never_take_banned_unknown_costly_or_negative(self):
        for name in ("血孩子", "他缚", "探测先锋", "未知物品", "目标生命 -1", "先锋招募券 消耗2源石锭"):
            with self.subTest(name=name):
                d = self.review("战利品: " + name + " → 收下@156,542 | 都不要: 直接离开@439,412", True)
                self.assertNotIn("relics_gain", d.memo)
        d = self.review("战利品: 血孩子 → 收下@156,542 | 源石锭 ×2 → 收下@421,541")
        self.assertEqual(d.action.target, "源石锭 ×2")
        self.assertFalse(d.memo)

    def test_ticket_order_and_inventory_limit(self):
        self.review("战利品: 先锋招募券 → 收下@156,542 | 狙击招募券 → 收下@421,541", True)
        row = "战利品: 种子 → 收下@156,542 | 都不要: 直接离开@439,412"
        self.review(row)
        self.review(row, True, count=12)

    def test_settlement_relic_batch_uses_actual_item_not_stage(self):
        def overlay(name, effect, description, result="成功通过"):
            return parse.classify(parse.parse_see(
                "# scene=unknown texts=6\n"
                "# info: 事件引子/结果页: 本性难移 | 点空白继续: tap 640,600\n"
                f"{name}@637,271\n{effect}@709,318\n{description}@713,371\n"
                f"本性难移@133,467\n{result}@169,550  NEXT@650,545"))
        card = ("可疑的集点卡", "每去过一种类型的非战斗节点，战斗掉落的源石锭+10%", "一些“居民”热心地在这张集点卡上盖")
        a = overlay(*card)
        b = overlay("悲伤的红", "零件箱中每有1个零件，所有干员的生命和攻击力+8%", "她在枝头望着我们，我们的骨骼、我们")
        self.assertEqual(a.payload.obtained, card[0])
        self.assertEqual(b.payload.obtained, "悲伤的红")
        self.assertNotEqual(a.signature, b.signature)
        self.assertEqual(a.signature, overlay(*card).signature)
        self.assertFalse(overlay(*card, result="详情").payload.obtained)
        self.assertFalse(overlay("悲伤的红", *card[1:]).payload.obtained)

from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
from bfpilot import engine, parse, state, types as T


CARD = """# scene=rogue_run texts=8
# info: 步骤/位置=未萌生的摇篮 | 目标生命4/10 护盾8 | 收藏品29 | 零件箱3/10
# info: 物品说明卡: 异铁小圆盾 — 所有我方单位的防御力+15% | 关闭: ✕@646,549
异铁小圆盾@624,272
所有我方单位的防御力+15%@678,319
在异铁被广泛应用于现代工业领域前@705,349
这种材料时常被用来制造军用制式武@703,372
器。@575,397
被歌颂的影子@221,506
“我们继续跳舞吧。@234,540  X@646,548
"""
TOAST = """# scene=rogue_run texts=45
# info: 步骤/位置=受害者腐殖(第4层) | 目标生命4/8 指挥经验23/55 希望5/28 源石锭19 (右上提示: 已切换移动方式) | 收藏品17 | 总估价4 | 零件箱4/10
# info: 地图节点(没找到当前位置标记, 只有名字和坐标): 未知的诡秘@285,234 不期而遇@790,235
"""


def stream(*texts):
    client = Mock()
    client.observe.side_effect = [NS(see=parse.parse_see(raw)) for raw in texts]
    return NS(mode="live",client=client)


class UIRecheck(TestCase):
    def test_weather_diagnostics_are_not_shop_resource_changes(self):
        from bfpilot import llm_decision
        icon = "(种类是按标题旁的图标认的; 阶段和方针要点一个范围内的节点, 面板会写)"
        hint = "; 还没点开看过效果: `utopia`(点图标 558,36 读详情框并记录)"
        head = "⚠本层有实托邦=“黑流地脉”: 初期:敌方攻击+10% / 中期:敌方攻击+20%"
        def page(text, cost=12):
            return parse.classify(parse.parse_see(
                "# scene=rogue_run texts=3\n"
                f"# info: 步骤/位置=血色空脉(第3层) | {text} (理想源=带触手/波纹的红色紧急节点, 打赢即消除)"
                " | 目标生命5/8 护盾9 指挥经验21/40 希望6/23 源石锭76 | 收藏品10 | 总估价6 | 零件箱6/10\n"
                f"# info: 商店=诡意行商(古怪商人坎诺特) 购买页 | 持有源石锭76 | 商品: 圆石祭坛 {cost}锭@509,464\n"
                "# info: 买得起: 圆石祭坛 | 按钮: 刷新(花费4锭)@343,190 售卖页签@1029,133 购买页签@1173,135 离开@1218,545\n"
                "圆石祭坛@509,464   零件箱@646,665   离开@1218,545"))
        before = page(head+icon+hint)
        buy = next(a for a in before.actions if a.kind == T.ActKind.BUY)
        self.assertTrue(before.hud.utopia_unread)
        self.assertIn(icon, before.hud.raw)
        self.assertEqual(before.hud.utopia_effect,"初期:敌方攻击+10% / 中期:敌方攻击+20%")
        self.assertTrue(llm_decision.unchanged(before,page(head+hint),buy))
        for revised in (page(head+hint, 16), page(head), page(head.replace("20%", "30%")+hint),
                        page(head.replace("脉”","脉”中期")+hint), page(head+" | 方针 改良:扣锭"+hint)):
            self.assertFalse(llm_decision.unchanged(before,revised,buy))

    def test_weather_policy_keeps_parenthetical_costs_and_unread_flag(self):
        line = "⚠本层有实托邦=“测试”中期: 速度降低(可叠加) | 方针 修正: 扣锭(每次1锭)"
        diag = "(这种实托邦的图标记下了, 以后看图标就能认); 还没点开看过效果: `utopia`"
        h = parse.parse_hud(line + diag + " | 目标生命6/8")
        self.assertTrue(h.utopia_unread)
        self.assertEqual(h.utopia_effect,"速度降低(可叠加)")
        self.assertEqual(h.utopia_policy_effect,"扣锭(每次1锭)")
        self.assertEqual(h.life, 6)

    @patch.object(engine.time,"sleep")
    def test_team_fade_exposes_no_actions(self,sleep):
        fade = ("# scene=rogue_team_transition widgets: back@90,34 texts=4\n"
                "# info: 编队和选人页仍有重叠，等待切换完成\n"
                "技能@78,331  开始行动@1077,668  快捷编队@1003,35  确认@1123,680")
        page = parse.classify(parse.parse_see(fade))
        self.assertEqual(page.kind,T.PageKind.UNKNOWN)
        self.assertEqual(page.actions,[])
        env = stream(fade,"# scene=formation texts=1\n# info: 肉鸽编队 1/9: 梅@286,215")
        self.assertEqual(engine._settled_observation(env).see.scene,"formation")
        env.client.run.assert_not_called()
        with self.assertRaises(engine.EngineError):
            engine._settled_observation(stream(*[fade]*5))

    def test_event_text_behind_inspection_is_never_selectable(self):
        page = parse.classify(parse.parse_see(CARD+"高开了@937,470  天?@1190,473\n"))
        self.assertEqual([x.kind for x in page.actions],[T.ActKind.CLOSE])
        page = parse.classify(parse.parse_see(CARD.replace("X@646,548","X?@646,548")))
        self.assertEqual(page.actions,[])

    def test_inventory_detail_is_not_a_receipt(self):
        page = parse.classify(parse.parse_see(CARD))
        self.assertEqual(page.kind,T.PageKind.POPUP)
        self.assertEqual(page.payload.extra,"inspection")
        self.assertEqual(page.payload.close_xy,(646,548))
        self.assertEqual([x.kind for x in page.actions],[T.ActKind.CLOSE])
        s = NS(relics=[])
        self.assertEqual(state._absorb_item_popup(s,page.payload),[])
        self.assertEqual(s.relics,[])

    def test_missing_close_conflicts_and_mismatched_effect(self):
        for raw in (CARD.replace("X@646,548",""),CARD.replace("X@646,548","X?@646,548"),
                    CARD.replace("15%@","12%@"),CARD+"确认购买@999,540\n",CARD+"X@645,550\n"):
            self.assertEqual(parse.classify(parse.parse_see(raw)).kind,T.PageKind.UNKNOWN)

    @patch.object(engine.time,"sleep")
    def test_suspicious_transition_never_authorizes_skip_or_move(self, sleep):
        for raw in (TOAST,TOAST.replace("已切换移动方式","已切换移"),
                    "# scene=unknown texts=1\nG@43,32\n",
                    "# scene=unknown widgets: skip@1222,44 texts=3\nSKIP@1223,51\nV?@1003,333\nA@205,430",
                    "# scene=rogue_run texts=23\n# info: 地图画面没读出节点(过场 / 小人移动动画 / 提示条盖着)"):
            env=stream(raw,"# scene=rogue_run texts=22\n# info: 已稳定")
            self.assertIn("已稳定",engine._settled_observation(env).see.raw)
            self.assertEqual(env.client.observe.call_count,2)
            env.client.run.assert_not_called()
        env=stream(*([TOAST]*6))
        with self.assertRaises(engine.EngineError):
            engine._settled_observation(env)
        env.client.run.assert_not_called()

    def test_open_equipment_panel_does_not_wait_for_a_hidden_player(self):
        env=stream(TOAST+"# info: 选择移动方式面板: 报废轮子 剩余1次\n")
        self.assertIn("剩余1次",engine._settled_observation(env).see.raw)
        self.assertEqual(env.client.observe.call_count,1)

    def test_recruit_skip_needs_active_successful_action_and_control_pair(self):
        raw = "# scene=unknown widgets: skip@1222,44 texts=3\nSKIP@1223,51\nV?@1003,333\nA@205,430"
        st = T.RunState(run_id="offline", step=15)
        def recover(text):
            return engine._confirmed_recruit_skip(parse.classify(parse.parse_see(text)), st)
        self.assertEqual(recover(raw).kind,T.PageKind.UNKNOWN)
        st.decisions.append(T.DecisionRecord(15, "", "recruit", "act", "确认招募 机械师",
                        "quiet; expect 确认招募; tap 1180,676; ready 2", outcome="ok"))
        self.assertEqual(recover(raw).payload.script,"skip; ready 8")
        for wrong in (raw.replace("SKIP@", "SKIP?@"), raw.replace("1223","780"),
                      raw.replace("A@", "确认@"), raw.replace("skip@1222,44","")):
            self.assertEqual(recover(wrong).kind,T.PageKind.UNKNOWN)
        st.decisions[0].outcome="fail"
        self.assertEqual(recover(raw).kind,T.PageKind.UNKNOWN)
        st.decisions[0].outcome="ok"
        st.step += 1
        self.assertEqual(recover(raw).kind,T.PageKind.UNKNOWN)

    def test_two_postrun_screens_are_not_roguelike_actions(self):
        from bfpilot import postrun
        for line, kind in (("跳过剧情确认框: 确认✓@798,359 | 取消✗@482,359", "end_page"),
                           ("肉鸽主题等级奖励页: LV125 经验? | 可领取0档 | 返回: back", "theme")):
            page = parse.classify(parse.parse_see("# scene=unknown texts=3\n# info: "+line))
            self.assertEqual(postrun.post_kind(page), kind)

    def test_boost_skip_requires_matching_operator_and_owned_boost(self):
        st = T.RunState(step=15, relics=["发泡胶"], squad=[T.OperatorEntry("古米", joined_step=15)])
        st.decisions = [T.DecisionRecord(15,"","squad_pick","act","招募并增益",
                         "quiet; expect 招募并增益; tap 1158,677; ready 2",outcome="ok")]
        raw = ("# scene=unknown widgets: skip@1221,44 texts=3\nSKIP@1222,50\n"
               "古米获得了发泡胶的效@1152,101\n果@1057,132")
        def recover(text):
            return engine._confirmed_recruit_skip(parse.classify(parse.parse_see(text)),st)
        self.assertEqual(recover(raw).payload.script,"skip; ready 8")
        for bad in (raw.replace("古米","角峰"), raw.replace("发泡胶","其他"),
                    raw.replace("果@","果?@"),raw.replace("132","240"),raw.replace("SKIP","确认")):
            self.assertEqual(recover(bad).kind,T.PageKind.UNKNOWN)
        st.step += 1
        self.assertEqual(recover(raw).kind,T.PageKind.UNKNOWN)

    def test_one_splash_fragment_only_causes_reobservation(self):
        env = stream("# scene=unknown texts=1\nyM@708,584\n", CARD)
        with patch.object(engine.time,"sleep"):
            self.assertIn("异铁小圆盾", engine._settled_observation(env).see.raw)
        env.client.run.assert_not_called()

    def test_ap_gap_never_pans_or_moves(self):
        from bfpilot import policy_nodes as nodes
        state_ = T.RunState(run_id="offline",floor=5)
        context = NS(state=state_, llm_map={})
        view = T.MapView(player_xy=(640,310))
        page = T.Page(T.PageKind.MAP, hud=T.Hud(floor=5), payload=view)
        g = NS(player=(2,2))
        read = lambda: nodes._map_gap_action(page,view,context,5,g,["当前行动力缺失、过期或与规划值不符。"])
        d = read()
        self.assertEqual(d.kind,T.DecisionKind.WAIT)
        state.apply_memo(state_,d.memo,2)
        self.assertEqual(read().kind,T.DecisionKind.STOP)
        context.llm_map = dict(coverage=dict(topology_verified=True, topology_source="view",
                                            view_agrees=True, offscreen=0))
        detail = nodes._map_gap_action(page,view,context,5,g,["画面内有未访问的作战节点没读到关卡名。"])
        self.assertEqual(detail.action.kind,T.ActKind.SCOUT)

    @patch("bfpilot.engine.time.sleep")
    def test_switch_without_ap_field_gets_a_fresh_read(self, sleep):
        first = TOAST.replace("地图节点(没找到当前位置标记, 只有名字和坐标)", "地图网格")
        second = first.replace("(右上提示: 已切换移动方式)", "行动力4")
        env = stream(first, second)
        self.assertIn("行动力4", engine._settled_observation(env).see.raw)
        env.client.run.assert_not_called()

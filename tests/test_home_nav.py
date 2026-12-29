"""Offline navigation replays. No controller, account, network or game assets."""
from pathlib import Path
import json
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

with patch.object(sys, "path", list(sys.path)):
    from blackflow.desktop_app import home_nav as nav
    from bfpilot import arkclient, parse, rognav, types as T
    from recognition.scripts import arkd, arknav, ui_report


# Minimal transcription of the 1280x720 terminal, other themes locked, one visible button.
AFFAIRS = """# scene=terminal widgets: back@89,38 menu@269,37 texts=4
请确认当前待办事务@152,156
剿灭作战@615,332  保全派驻@1026,344
常态事务@636,668
"""
EXPLORE = """# scene=terminal widgets: back@89,38 menu@269,37 texts=4
沉沦者的黑流树海@203,240
集成战略@216,498  生息演算@823,496
长期探索@819,669
"""
THEMES = """# scene=integrated_themes widgets: back@89,38 menu@269,37 texts=6
查看收藏@1064,203
沉沦者的黑流树海@805,187
界园志异@265,580  沉沦者的黑流树海@627,572
正在游玩其他主题，无法进入@384,644  探索中@698,643  进入主题》@807,641
"""
HUB = """# scene=rogue_main widgets: back@89,38 menu@269,37 texts=3
# info: 主题=沉沦者的黑流树海 | 有未完成的探索(停在 玻利瓦尔肤层): 继续探索@1093,610
继续探索@1093,610  生命游戏@217,527  常规行动@886,657
"""


def page(text):
    return parse.classify(parse.parse_see(text))


def w(text, x=200, y=150, score=1.):
    return dict(t=text, n=arkd.norm(text), x=x-10, y=y-10, w=20, h=20, s=score)


def run(*frames):
    client = arkclient.ScriptedArk([arkclient.FixtureArk(f) for f in frames])
    result = nav.ensure_blackflow(client, lambda _: None, lambda: False, hub_only=True)
    return result, client.sent


class Navigation(TestCase):
    def test_optional_qr_button_on_wake_title(self):
        raw = ("# scene=login texts=5\n明日方舟@630,305  ARKNIGHTS@637,417\n"
               "开始唤醒@639,510\n扫码登录@619,681  账号管理@767,680")
        title = page(raw)
        self.assertEqual(nav.classify(title),"login")
        self.assertIsNone(nav._vet("tap 639,510; ready 5",title,"login"))
        self.assertTrue(nav._vet("tap 619,681; ready 5",title,"login"))
        self.assertTrue(ui_report.describe(title,nav)["login_redacted"])
        for dialog in (raw.replace("619,681","619,350"), raw+"\n输入验证码@640,340",
                       raw+"\n请扫码@640,400", raw+"\n用户协议@500,310"):
            self.assertEqual(nav.classify(page(dialog)), "protected")
            self.assertTrue(nav._vet("tap 639,510; ready 5",page(dialog),"login"))

    def test_data_sync_single_centered_notice_only(self):
        raw = "# scene=unknown texts=1\n数据已更新，即将进行同步@638,331\n"
        self.assertTrue(nav._resync(page(raw)))
        for other in (raw+"取消@400,490",raw.replace("同步@","同步?@"),
                      raw.replace("638,331","638,430"),raw.replace("同步","购买")):
            self.assertFalse(nav._resync(page(other)))

    def test_ingots_only_return_to_pilot_without_confirming(self):
        text = """# scene=rogue_run texts=6
# info: 步骤/位置=血色空脉(第3层) | 目标生命6/6 护盾4 指挥经验42/55 希望2/32 源石锭21 | 收藏品13 | 总估价35 | 零件箱7/12
# info: 购买确认弹窗: 白模鸟(战斗后获得1个随机收藏品) 花费4锭 | 确认购买@985,492 | 算了@622,492
白模鸟@526,176  是否消耗4购买白模鸟？@795,437
算了@622,492  确认购买@985,492
总估价@549,663  零件箱@773,663
"""
        self.assertEqual(nav.classify(page(text)), "protected")
        split = text.replace("是否消耗4购买白模鸟？@795,437", "是否消耗@666,438  ▲4购买白模鸟？@839,436")
        self.assertTrue(nav._run_ingot_prompt(page(split)))
        for bad in (split.replace("▲4","▲8"), split.replace("▲4","￥4"), split+"安全验证@500,440"):
            self.assertFalse(nav._run_ingot_prompt(page(bad)))
        client = arkclient.ScriptedArk([arkclient.FixtureArk(text)])
        self.assertEqual(nav.ensure_blackflow(client, Mock(), lambda: False), "takeover")
        self.assertFalse(any("tap " in s for s in client.sent))
        for bad in (text.replace("消耗4", "消耗8"), text.replace("花费4锭", "花费4元"),
                    text.replace("零件箱", "账户"), text + "确认支付@460,440",
                    text + "安全验证@500,440", text + "是否放弃探索？@640,390"):
            self.assertFalse(nav._run_ingot_prompt(page(bad)))

    def test_top_description_never_overrides_a_lower_title(self):
        for title in ("沉论者的黑流病海", "沉沦者的黑流树海"):
            words = [w("沉沦者的黑流树海", 805, 187), w(title, 627, 572), w("进入主题》", 807, 641)]
            self.assertEqual(arknav.plan("integrated_themes", words)[:2], ("tap", (807,641)))
            self.assertNotEqual(arknav.plan("integrated_themes", [words[0], words[2]])[0], "tap")
            words[2]["s"] = .6
            self.assertNotEqual(arknav.plan("integrated_themes", words)[0], "tap")

    def test_raw_ark_walk_verifies_theme_and_waits_for_card_to_settle(self):
        def observation(raw):
            p = page(raw)
            return (p.scene, [w(t.t,t.x,t.y) for t in p.texts], p.info, p.widgets)
        engine = Mock(dry=False)
        runner = arkd.Runner(engine)
        first = AFFAIRS.replace("menu@", "explore_tab@817,674 menu@")
        runner.nav_look = Mock(side_effect=[observation(s) for s in (first,EXPLORE,THEMES,THEMES,HUB)])
        with patch.object(arkd.time, "sleep"):
            self.assertIn("已在黑流树海主页", runner.do_goto_rogue([]))
        self.assertEqual([c.args for c in engine.tap.call_args_list], [(817,674), (216,498), (807,641)])

    def test_affairs_icon_verified_before_click_then_wait_for_lower_card(self):
        icon = AFFAIRS.replace("menu@269,37", "menu@269,37 explore_tab@817,674")
        moving = THEMES.replace("807,641", "762,641")
        self.assertEqual(run(icon, EXPLORE, moving, THEMES, THEMES, HUB),
            ("arrived", [arknav.TAB_SCRIPT, "tap 216,498; ready 5", "ready 1",
                         "ready 1", "tap 807,641; ready 5"]))
        self.assertEqual(run(HUB), ("already", []))

    def test_shared_terminal_selection_and_vetoes(self):
        for image, expected in (
                (AFFAIRS, None),
                (EXPLORE, ("card", (216, 498))),
                (AFFAIRS.replace("常态事务@636", "长期探索@813"), ("tab", (813, 668))),
                (AFFAIRS.replace("常态事务", "长期探索"), None),
                (AFFAIRS.replace("常态事务@636", "长期探索?@813"), None),
                (AFFAIRS + "沉沦者的黑流树海@1135,256", ("card", (1135, 256))),
                (EXPLORE.replace("menu@", "cancel@427,485 menu@"), None),
                (EXPLORE + "集成战略@410,515", None)):
            p = page(image)
            self.assertEqual(rognav.terminal_target(p), expected, image)
            if expected:
                self.assertIsNone(nav._vet(rognav.terminal_command(p)[0], p, "terminal"))
        p = page(EXPLORE + "购买@249,508")
        self.assertTrue(nav._vet("tap 216,498; ready 5", p, "terminal"))
        self.assertTrue(nav._vet("tap 216,498; tap 640,380", p, "terminal"))

    def test_icon_on_older_daemon_requires_a_known_node_and_correct_region(self):
        for raw, ok in (("@Roguelike@IntegratedStrategies: 817,674", True),
                        ("@Roguelike@IntegratedStrategies: 817,270", False),
                        ("@Menu: 817,674", False), ("FAIL", False)):
            p = page(AFFAIRS)
            client = Mock(mode="live")
            client.post.return_value = raw
            rognav.probe_terminal(client, p)
            client.post.assert_called_once_with("find @Roguelike@IntegratedStrategies", timeout=10)
            self.assertEqual(nav._vet(arknav.TAB_SCRIPT, p, "terminal") is None, ok)
            self.assertTrue(nav._vet("tap 817,674; ready 3", p, "terminal"))
            self.assertTrue(nav._vet("tap @Menu; ready 3", p, "terminal"))
            self.assertTrue(nav._vet("tap @Roguelike@IntegratedStrategies; tap 640,360", p, "terminal"))
        for p in (page(EXPLORE), page(HUB), page(AFFAIRS.replace("menu@", "confirm@889,450 menu@"))):
            client = Mock(mode="live")
            rognav.probe_terminal(client, p)
            client.post.assert_not_called()

    def test_wait_for_player_without_releasing_a_battle_or_a_transaction(self):
        for scene, label in (("battle_paused", "继续"), ("unknown", "放弃行动"),
                             ("login", "输入验证码"), ("terminal", "确认购买"),
                             ("home", "退出游戏"), ("unknown", "未保存的更改")):
            frame = f"# scene={scene} widgets: back@88,35 confirm@850,460 cancel@425,460 texts=1\n{label}@640,320"
            p = page(frame)
            self.assertIsNone(nav.return_target(p))
            self.assertIn(nav.classify(p), ("takeover", "protected"))
            self.assertEqual(arknav.plan(scene, [w(label)], [], p.widgets)[0], "fail")
            client = Mock()
            with patch.object(nav, "observe_page", side_effect=[p, page(HUB)]), patch.object(nav.time, "sleep"):
                self.assertEqual(nav.ensure_blackflow(client, Mock(), lambda: False, hub_only=True), "already")
            client.run.assert_not_called()

    def test_distinguish_two_formation_views(self):
        raw = "# scene=formation widgets: back@90,34 texts=2\n快捷编队@1003,35  开始行动@1081,667"
        normal = raw + "\n# info: 当前编队5人: 示例"
        rogue = raw + "\n# info: 肉鸽编队 3/7: 机械师 Lv80@273,214\n编队上限@73,683"
        self.assertEqual(run(normal, HUB)[1], ["tap 90,34; ready 3"])
        self.assertEqual(nav.classify(page(rogue)), "takeover")
        self.assertEqual(ui_report.describe(page(rogue), nav)["surface"], "rogue_formation")
        self.assertEqual(ui_report.describe(page(normal), nav)["surface"], "stage_formation")

    def test_main_menu_other_theme_and_announcements(self):
        notice = "# scene=home widgets: close@1200,66 texts=1\n公告@200,120"
        home = "# scene=home texts=3\n仓库@980,676  终端@966,157  基建@814,650"
        other = HUB.replace("沉沦者的黑流树海", "水月与深蓝之树")
        self.assertEqual(run(notice, home, EXPLORE, other, THEMES, THEMES, HUB)[1],
                         ["tap 1200,66; ready 3", "goto terminal", "tap 216,498; ready 5",
                          "back; ready 3", "ready 1", "tap 807,641; ready 5"])

    def test_unknown_subpage_and_unconfirmed_modal(self):
        unknown = "# scene=unknown widgets: back@89,38 menu@269,37 texts=1\n活动@500,500"
        self.assertEqual(run(unknown, HUB)[1], ["goto terminal"])
        block = EXPLORE.replace("menu@", "confirm@880,445 menu@")
        self.assertIsNone(nav.return_target(page(block)))
        self.assertEqual(run(block, HUB)[1], ["ready 3"])
        cancel = block.replace("menu@", "cancel@420,440 menu@")
        self.assertEqual(run(cancel, HUB)[1], ["tap 420,440; ready 3"])
        self.assertEqual(run(AFFAIRS, HUB)[1], ["ready 1"])

    def test_leave_only_base_and_no_retry_on_same_page(self):
        popup = "# scene=leave_base_confirm widgets: confirm@850,475 cancel@420,475 texts=1\n是否确认离开罗德岛基建？@640,310"
        self.assertEqual(run(popup, popup, HUB)[1], ["tap 850,475; ready 3", "ready 1"])
        self.assertNotEqual(nav.return_target(page(popup.replace("罗德岛基建", "本次探索"))), (850,475))

    def test_engine_only_checks_icon_in_bounded_context(self):
        e = Mock()
        e.node_hit.return_value = (817, 674, "template")
        self.assertEqual(arknav.tab_icon(e, None, [w("常态事务")], {}), (817, 674))
        for words, wd in (([w("集成战略", 216, 498)], {}), ([w("常态事务")], {"close": (1000, 90)}),
                          ([w("用户协议")], {})):
            self.assertIsNone(arknav.tab_icon(e, None, words, wd))
        e.node_hit.assert_called_once()
        self.assertEqual(arknav.plan("terminal", [w("常态事务")])[0], "fail")
        self.assertEqual(arknav.plan("terminal", [w("常态事务")], widgets={"explore_tab": (817, 674)})[:2],
                         ("tap", (817, 674)))

    def test_terminal_ocr_and_matching_template_both_need_a_valid_position(self):
        e = Mock()
        e.nodes.get.return_value = {"algorithm": "MatchTemplate"}
        e.node_hit.return_value = (970,161,"@TerminalDefault")
        self.assertEqual(arknav.home_terminal(e,None,[w("终端",966,157)]), (966,157))
        e.node_hit.assert_not_called()
        self.assertEqual(arknav.home_terminal(e,None,[w("仓库")]), (970,161))
        e.node_hit.return_value = (420,476,"@TerminalDefault")
        self.assertIsNone(arknav.home_terminal(e,None,[w("仓库")]))
        e.nodes.get.return_value = {"algorithm": "JustReturn"}
        self.assertIsNone(arknav.tab_icon(e,None,[w("常态事务")],{}))
        self.assertIsNone(arknav.home_terminal(e,None,[w("购买",950,158),w("终端",966,157)]))

    def test_missing_ocr_requires_two_independent_icon_matches(self):
        e = Mock()
        found = {"StartAtHome": (310,381,"@StartAtHome")}
        e.node_hit.side_effect = lambda name, frame: found.get(name)
        self.assertIsNone(arknav.scene_from_icons(e,None,[w("测试")]))
        found["TerminalDefault"] = (970,161,"@TerminalDefault")
        self.assertEqual(arknav.scene_from_icons(e,None,[w("测试")]), "home")
        self.assertIsNone(arknav.scene_from_icons(e,None,[w("指挥等级")]))
        found.clear()
        found["GoTerminalStopflag"] = (530,660,"@GoTerminalStopflag")
        self.assertIsNone(arknav.scene_from_icons(e,None,[w("测试")]))
        found[arknav.TAB_NODE] = (817,674,"@"+arknav.TAB_NODE)
        self.assertEqual(arknav.scene_from_icons(e,None,[w("测试")]), "terminal")
        self.assertIsNone(arknav.scene_from_icons(e,None,[w("剩余可放置角色")]))

    def test_new_scene_rules_and_no_unwarranted_terminal(self):
        e = arkd.Engine.__new__(arkd.Engine)
        e.match = lambda *args: None
        e.scenes = json.loads((Path(arkd.SKILL)/"data/scenes.json").read_text("utf-8"))
        for scene, labels in (("integrated_themes", ["查看收藏", "进入主题》"]),
                              ("terminal", ["集成战略","生息演算"]), ("terminal", ["保全派驻","请确认当前待办事务"]),
                              ("theme_progress", ["如何提升等级","距离解码进展"]),
                              ("annihilation", ["全权委托","本周报酬","剿灭作战"]),
                              ("in_battle", ["剩余可放置角色","集成战略","生息演算"]),
                              ("archive", ["情报处理室","干员密录"]),
                              ("unknown", ["集成战略", "普通活动描述"])):
            self.assertEqual(e.scene(None, [w(t) for t in labels]), scene)

    def test_readonly_context_marks_ambiguity_and_hides_login_data(self):
        p = page("# scene=unknown texts=2\n开始行动@1075,653  开始行动@110,70")
        nodes = Mock(tasks=["StartButton1"])
        nodes.get.return_value = dict(algorithm="OcrDetect", roi=[1010,625,260,61], text=["开始行动"])
        result = ui_report.describe(p, nav, nodes)
        self.assertEqual(result["maa_ocr"], [dict(text="开始行动", xy=[1075,653], nodes=["StartButton1"])])
        self.assertFalse(result["known"])
        self.assertEqual(result["navigation"]["next"], "wait")
        p = page("# scene=login texts=2\n验证码@100,333  短信验证码@550,333")
        self.assertTrue(ui_report.describe(p, nav)["login_redacted"])
        self.assertFalse(ui_report.describe(p, nav)["text"])

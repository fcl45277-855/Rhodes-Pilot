import unittest
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from bfpilot import engine, parse


class SubmissionTests(unittest.TestCase):
    @patch("bfpilot.engine.time.sleep")
    def test_slow_observations_do_not_pay_the_poll_interval_twice(self, sleep):
        overlay = SimpleNamespace(see=SimpleNamespace(raw="# scene=rogue_team_transition"), ms=83)
        instant = SimpleNamespace(see=SimpleNamespace(raw="# scene=rogue_team_transition"), ms=225)
        clear = SimpleNamespace(see=SimpleNamespace(raw="快捷编队"))
        self.env.client.observe.side_effect = [overlay, instant, clear]
        meter = {}
        self.assertIs(engine._settled_observation(self.env, meter=meter), clear)
        self.assertEqual(meter["captures"], 3)
        self.assertAlmostEqual(meter["poll_sleep_ms"], 29)
        self.assertEqual(sleep.call_count, 2)
        self.env.client.run.assert_not_called()
        for unknown in (None, -1, 0, True, "90", float("nan")):
            self.assertEqual(engine._poll_gap(SimpleNamespace(ms=unknown), .1), .1)

    def setUp(self):
        self.busy = SimpleNamespace(see=SimpleNamespace(raw="总估价@549,663  正在提交反馈至神经.@823,664"))
        self.env = SimpleNamespace(mode="live", client=Mock(), printer=None)

    @patch("bfpilot.engine.time.sleep")
    def test_unconfirmed_small_map_link_is_observed_once_without_an_input(self, sleep):
        raw = "画面上不明显、按整层版型补上的(已计入网格): 连线1条\n画面外还有0个"
        a = SimpleNamespace(see=SimpleNamespace(raw=raw),read_ms={"grab":3.1,"info":8.2})
        b = SimpleNamespace(see=SimpleNamespace(raw="完整网格"),read_ms={"grab":1.2,"info":2.8})
        self.env.client.observe.side_effect = [a,b,a,a]
        meter = {}
        self.assertIs(engine._settled_observation(self.env,meter=meter),b)
        self.assertAlmostEqual(meter["grab"],4.3)
        self.assertEqual(meter["info"],11.)
        self.assertEqual(meter["samples"],2)
        self.assertIs(engine._settled_observation(self.env),a)
        self.assertEqual(self.env.client.observe.call_count,4)
        for text in ("移动方式面板","出发前往","已选节点:","173px"):
            c = SimpleNamespace(see=SimpleNamespace(raw=raw+text))
            self.env.client.observe.side_effect = [c]
            self.assertIs(engine._settled_observation(self.env),c)
        for text in ("行动力2","未知节点@552,236"):
            c = SimpleNamespace(see=SimpleNamespace(raw=raw+" 地图网格: "+text))
            self.env.client.observe.reset_mock()
            self.env.client.observe.side_effect = [c]*5
            self.assertIs(engine._settled_observation(self.env),c)
            self.assertEqual(self.env.client.observe.call_count,5)
        sleep.assert_not_called()
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_wait_for_shop_without_resending(self, sleep):
        shop = SimpleNamespace(see=SimpleNamespace(raw="秘境行商 商品"))
        self.env.client.observe.side_effect = [self.busy, self.busy, shop]
        self.assertIs(engine._settled_observation(self.env), shop)
        self.assertEqual(sleep.call_count, 2)
        self.assertLess(sum(c.args[0] for c in sleep.call_args_list), 0.5)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_worn_out_part_overlay_cannot_become_shop_stock(self, sleep):
        toast = SimpleNamespace(see=SimpleNamespace(raw="商店=诡意行商 购买页 狙击@1057,191  白模鱼已损@1238,185"))
        shop = SimpleNamespace(see=SimpleNamespace(raw="商店=诡意行商 购买页 狙击招募券@1057,191"))
        self.env.client.observe.side_effect = [toast, toast, shop]
        self.assertIs(engine._settled_observation(self.env), shop)
        self.assertEqual(sleep.call_count, 2)
        self.env.client.run.assert_not_called()
        self.env.client.observe.reset_mock()
        self.env.client.observe.side_effect = None
        self.env.client.observe.return_value = toast
        with self.assertRaisesRegex(engine.EngineError, "未点击商品"):
            engine._settled_observation(self.env)
        self.assertLessEqual(self.env.client.observe.call_count, 18)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_timeout_does_not_resend(self, sleep):
        self.env.client.observe.return_value = self.busy
        with self.assertRaisesRegex(engine.EngineError, "未重发"):
            engine._settled_observation(self.env)
        self.assertAlmostEqual(sum(c.args[0] for c in sleep.call_args_list), 90.0)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_unload_banner_rechecks_ap_before_scanning_the_whole_floor(self, sleep):
        banner = SimpleNamespace(see=SimpleNamespace(raw=(
            "源石锭5 (右上提示: 已卸下加工品并切换为徒步跋涉模式) 行动力?(被节点面板挡住了) "
            "移动方式=徒步 | 地图网格:")))
        clear = SimpleNamespace(see=SimpleNamespace(raw="源石锭5 行动力1 移动方式=徒步 | 地图网格:"))
        self.env.client.observe.side_effect = [banner, clear] + [banner] * 5
        self.assertIs(engine._settled_observation(self.env), clear)
        self.assertIs(engine._settled_observation(self.env), banner)
        self.assertEqual(sleep.call_count, 5)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_cropped_banner_with_wrong_ap_requires_clear_frame(self, sleep):
        bad=SimpleNamespace(see=SimpleNamespace(raw="(右上提示: 已切换移) 行动力1 移动方式=徒步 | 地图网格:"))
        good=SimpleNamespace(see=SimpleNamespace(raw="源石锭16 行动力2 移动方式=已装载加工品 | 地图网格:"))
        data=dict(stage="closing",loaded_name="报废假肢")
        self.env.state=SimpleNamespace(pending=SimpleNamespace(kind="move_mode",data=data))
        self.env.client.observe.side_effect=[bad,good]+[bad]*4
        self.assertIs(engine._settled_observation(self.env),good)
        with self.assertRaises(engine.EngineError):
            engine._settled_observation(self.env)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_mode_banner_rereads_only_when_reopening_would_be_next(self, sleep):
        banner = SimpleNamespace(see=SimpleNamespace(raw="右上提示: 已切换移动方式 | 地图网格:"))
        data = dict(stage="closing")
        self.env.state = SimpleNamespace(pending=SimpleNamespace(kind="move_mode", data=data))
        settled = SimpleNamespace(see=SimpleNamespace(raw="移动方式=已装载加工品 | 地图网格:"))
        self.env.client.observe.side_effect = [banner, banner, banner, settled] + [banner]*4
        self.assertIs(engine._settled_observation(self.env), banner)
        data.update(hud_waited=1)
        self.assertIs(engine._settled_observation(self.env), settled)
        self.assertIs(engine._settled_observation(self.env), banner)
        self.assertEqual(sleep.call_count, 5)
        self.assertLess(sum(c.args[0] for c in sleep.call_args_list), 0.7)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_cropped_sale_toast_hides_purchase_tab(self, sleep):
        first = SimpleNamespace(see=SimpleNamespace(raw="# info: 商店=诡意行商 售卖页\n零件已成功售@1215,116"))
        last = SimpleNamespace(see=SimpleNamespace(raw="# info: 商店=诡意行商 售卖页 购买页签@1110,133"))
        self.env.client.observe.side_effect = [first, last]
        self.assertIs(engine._settled_observation(self.env), last)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_shop_waits_for_actual_banner_to_clear_without_clicking_under_it(self, sleep):
        page = "# info: 商店=诡意行商 购买页 | 持有源石锭76 | 商品: 近卫招募券 5锭@920,251"
        banner = SimpleNamespace(see=SimpleNamespace(raw=page+" (右上提示: 当前装载的加工品已损毁自动切换为徒步跋涉模式)"))
        clear = SimpleNamespace(see=SimpleNamespace(raw=page+" | 购买页签@1173,135"))
        self.env.client.observe.side_effect = [banner, banner, clear]
        self.assertIs(engine._settled_observation(self.env), clear)
        self.assertLessEqual(sum(c.args[0] for c in sleep.call_args_list), .25)
        self.env.client.observe.side_effect = None
        self.env.client.observe.return_value = banner
        with self.assertRaisesRegex(engine.EngineError, "未点击商品"):
            engine._settled_observation(self.env)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_late_shop_toast_does_not_turn_into_an_error_or_a_purchase(self, sleep):
        # The mover can break during travel. The toast overlaps the shop
        # for longer than 6 reads, and its wording varies while fading.
        shop = "# info: 商店=秘境行商 购买页 | 持有源石锭21 | 商品: 报废轮子 2锭@720,251"
        def frame(msg):
            return SimpleNamespace(see=SimpleNamespace(raw=shop+msg))
        banner = frame(" (右上提示: 当前装载的加工品已损毁自动切换为徒步跋涉模式)")
        clipped = frame("\n已损坏@1117,144")
        clear = frame(" | 售卖页签@1030,134")
        self.env.client.observe.side_effect = [banner]*7+[clipped]*2+[clear]
        self.assertIs(engine._settled_observation(self.env),clear)
        self.assertEqual(self.env.client.observe.call_count,10)
        self.assertLessEqual(max(c.args[0] for c in sleep.call_args_list),.45)
        self.env.client.run.assert_not_called()

    @patch("bfpilot.engine.time.sleep")
    def test_unobstructed_event_continuation_needs_two_clean_readings(self, sleep):
        raw = ("# scene=unknown texts=5\n"
               "# info: 事件引子/结果页: 金色凝滞 (当前装载的加工品已损毁; 自动切换为徒步跋涉模式) | 点空白继续: tap 640,600\n"
               "# info: 事件描述: 在树海的某处，你见到了泉水中溅起而不再落下的水珠\n"
               "当前装载的加工品已损毁@1140,103\n自动切换为徒步跋涉模式@1141,124\n金色凝滞@367,508")
        def obs(text):
            return SimpleNamespace(see=parse.parse_see(text))
        clean = obs(raw)
        for text in (raw, raw.replace("金色凝滞","敲动杠杆"), raw.replace("金色凝滞@", "金色凝滞?@"),
                     raw+"\n白模狗@1070,223", raw+"\n选项@937,430", raw.replace("点空白继续", "确认")):
            with self.subTest(text=text[-30:]):
                self.env.client.observe.reset_mock()
                self.env.client.observe.side_effect = [obs(text),clean,clean]
                self.assertIs(engine._settled_observation(self.env),clean)
                self.assertEqual(self.env.client.observe.call_count,2 if text==raw else 3)
        self.env.client.run.assert_not_called()

    def test_offline_reads_exact_frame(self):
        self.env.mode = "fixture"
        self.env.client.observe.return_value = self.busy
        self.assertIs(engine._settled_observation(self.env), self.busy)
        self.env.client.observe.assert_called_once()

    def test_only_timeout_dialog(self):
        with patch.object(sys, "path", [str(Path(__file__).resolve().parents[2]/"desktop_app"), *sys.path]):
            import home_nav as nav
        def parse_text(text):
            return parse.classify(engine.parse_see_text("# scene=unknown texts=1\n"+text+"\n"))
        raw = "当前信号不稳定，连接超时，请重新同步@639,330"
        page = parse_text(raw)
        self.assertEqual(nav.classify(page), "resync")
        self.assertIsNone(nav._vet(nav._RESYNC, page, "resync"))
        self.assertIsNotNone(nav._vet("back", page, "resync"))
        for text in (raw.replace("同步","登录"), raw.replace("330","200"), raw+"\n放弃@300,400"):
            self.assertIsNotNone(nav._vet(nav._RESYNC, parse_text(text), "resync"))

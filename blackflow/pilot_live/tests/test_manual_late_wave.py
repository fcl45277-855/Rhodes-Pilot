"""Real HUD/result parser with a fake clock. No game connection or player inputs."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from bfpilot import battleflow as bf, engine, parse, types as T


def frame(line, scene="in_battle"):
    return parse.classify(parse.parse_see(f"# scene={scene} texts=0\n# info: {line}"))


NEAR = frame("击杀=5/6 生命=20 费用=70 倍速=2X")
FULL = frame("击杀=6/6 生命=20 费用=92 剩余可放置=4 倍速=2X")
RESULT = frame("作战结算 关卡=败叶(成功通过) | 本次作战: 6/6 | 点空白继续: tap 640,600", "rogue_run")


class ManualLateWave(TestCase):
    def run_feed(self, initial, frames, costs=None, **settings):
        env = SimpleNamespace(mode="live", client=Mock(), state=T.RunState(floor=4))
        opts = replace(bf.BattleSettings(mode="user", manual_battles_only=True, recorder=False), **settings)
        now = 0.
        times, waits = [], []
        feed = iter(zip(frames, costs or [.4] * len(frames)))

        def read(target):
            nonlocal now
            self.assertIs(target, env)
            times.append(now)
            item, cost = next(feed)
            now += cost
            return None, item

        def sleep(wait):
            nonlocal now
            waits.append(round(wait, 2))
            now += wait

        with patch.object(engine, "observe_and_classify", read):
            res = bf.wait_battle(env, opts, initial=initial, sleep=sleep, clock=lambda: now)
        self.assertFalse(env.client.mock_calls)
        return res, waits, [round(t, 2) for t in times]

    def test_full_kills_can_still_be_live_for_42_seconds(self):
        # 败叶 0:59 to 1:41 has uncounted enemies after the counter reaches 6/6.
        res, waits, starts = self.run_feed(FULL, [FULL]*27 + [RESULT])
        self.assertIs(res.page, RESULT)
        self.assertGreaterEqual(res.seconds, 42)
        self.assertEqual(starts[:6], [.95, 1.9, 2.85, 3.8, 4.75, 5.7])
        self.assertEqual(waits[6:], [1.4] * 22)
        self.assertFalse(bf.strong_end(FULL))

    def test_bursts_do_not_reset_after_an_ocr_flicker(self):
        res, waits, _ = self.run_feed(NEAR, [NEAR, FULL]*9 + [RESULT])
        self.assertEqual(res.polls, 19)
        self.assertEqual(waits.count(.55), 9)
        self.assertEqual(waits.count(1.4), 9)

    def test_terminal_read_cost_and_no_extra_read(self):
        res, waits, starts = self.run_feed(NEAR, [FULL, RESULT], [1.32, 3.09])
        self.assertEqual(waits, [.95, .18])
        self.assertEqual(starts, [.95, 2.45])
        self.assertAlmostEqual(res.seconds, 5.54)
        self.assertIn("3.09", res.message)
        self.assertIn("1.50", res.message)

    def test_weak_end_still_needs_two_matching_pages(self):
        weak = T.Page(T.PageKind.MAP)
        menu = frame("击杀=6/6 生命=20", "battle_menu")
        res, waits, _ = self.run_feed(FULL, [weak, menu, weak, weak])
        self.assertEqual(res.polls, 4)
        self.assertEqual(waits, [.95, 1.1, 2.6, 1.1])

    def test_malformed_counters_pause_and_custom_poll(self):
        for line in ("击杀=0/0", "击杀=7/6", "击杀=0/1", "击杀=4/6", "倒计时=0:50", "倒计时=0:051"):
            self.assertIsNone(bf._late_wave_hint(frame(line)))
        self.assertIsNone(bf._late_wave_hint(frame("击杀=6/6", "battle_paused")))
        self.assertIsNone(bf._late_wave_hint(frame("战斗暂停中 击杀=6/6")))
        self.assertEqual(bf._late_wave_hint(frame("费用=20 倒计时=0:05(对决关没有击杀数和生命值)")), "full")
        res, waits, _ = self.run_feed(FULL, [RESULT], poll_s=2.4)
        self.assertEqual(waits, [2.4])
        self.assertEqual(res.kind, "ended")

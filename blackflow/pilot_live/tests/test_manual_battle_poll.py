"""Read-only manual battle timing with scripted observations and a virtual clock."""
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from bfpilot import battleflow as bf, engine, types as T


P = T.PageKind
FORMATION = T.Page(P.FORMATION, payload=T.FormationPage())
BATTLE = T.Page(P.BATTLE, scene="in_battle")
MENU = T.Page(P.BATTLE, scene="battle_menu")
LOADING = T.Page(P.TRIVIAL, scene="loading", payload=T.TrivialPage(T.TrivialKind.LOADING))
UNKNOWN = T.Page(P.UNKNOWN)
RESULT = T.Page(P.TRIVIAL, payload=T.TrivialPage(T.TrivialKind.BATTLE_RESULT))
LOOT = T.Page(P.LOOT)
MAP = T.Page(P.MAP)


class ManualBattlePoll(TestCase):
    def setUp(self):
        self.now = 0.
        self.starts, self.delays = [], []
        self.settings = bf.BattleSettings(mode="user", manual_battles_only=True, recorder=False)
        self.env = SimpleNamespace(mode="live", client=Mock(), state=T.RunState(floor=7, run_id="offline"),
                                   last_page=FORMATION, config=T.PilotConfig(), dry_run=False)
        self.addCleanup(self.no_inputs)

    def no_inputs(self):
        self.assertEqual(self.env.client.mock_calls, [])

    def sleep(self, seconds):
        self.assertGreater(seconds, 0.)
        self.delays.append(seconds)
        self.now += seconds

    def reader(self, pages, cost):
        feed = iter(pages)
        def read(env):
            self.assertIs(env, self.env)
            self.starts.append(self.now)
            self.now += cost
            item = next(feed)
            if isinstance(item, BaseException):
                raise item
            return None, item
        return read

    def poll(self, *pages, initial=BATTLE, cost=1.32, settings=None, sess=None):
        with patch.object(engine, "observe_and_classify", self.reader(pages, cost)):
            return bf.wait_battle(self.env, settings or self.settings, sess, initial=initial,
                                  sleep=self.sleep, clock=lambda: self.now)

    def test_capture_time_counts_toward_period_and_reward_returns_immediately(self):
        result = self.poll(FORMATION, BATTLE, LOADING, LOOT, initial=FORMATION)
        self.assertEqual(result.kind, "ended")
        self.assertIs(result.page, LOOT)
        self.assertEqual([round(s, 2) for s in self.starts], [3., 6., 7.8, 9.27])
        self.assertEqual([round(s, 2) for s in self.delays], [3., 1.68, .48, .15])
        self.assertAlmostEqual(result.seconds, 9.27 + 1.32)
        self.assertIn("1.47", result.message)

    def test_transition_burst_is_bounded_and_never_assumes_a_win(self):
        result = self.poll(*([UNKNOWN, LOADING]*4), RESULT, cost=.1)
        self.assertIs(result.page, RESULT)
        self.assertEqual(result.polls, 9)
        intervals = [round(b-a, 2) for a, b in zip(self.starts, self.starts[1:])]
        self.assertEqual(intervals, [.65]*5 + [1.8]*3)

    def test_slow_ocr_always_leaves_idle_time(self):
        result = self.poll(BATTLE, MENU, LOADING, RESULT, cost=4.)
        self.assertIs(result.page, RESULT)
        self.assertEqual(self.delays, [1.8, .35, .6, .15])

    def test_different_weak_pages_or_an_error_cannot_confirm_exit(self):
        event = T.Page(P.EVENT)
        result = self.poll(MAP, event, MENU, MAP, OSError("busy"), MAP, BATTLE, MAP, MAP)
        self.assertEqual(result.kind, "ended")
        self.assertEqual(result.polls, 8)
        self.assertIs(result.page, MAP)
        self.assertEqual(self.delays[5], self.settings.poll_s)
        self.assertGreaterEqual(self.delays[-1], .55)

    def test_manual_exit_needs_two_reads_and_pause_propagates(self):
        left = self.poll(MAP, FORMATION, MAP, MAP, initial=FORMATION)
        self.assertEqual((left.kind, left.polls, left.battle_seen), ("left", 4, False))
        with self.assertRaises(KeyboardInterrupt):
            self.poll(KeyboardInterrupt())

    def test_recording_custom_interval_and_automated_fighter_are_unchanged(self):
        with patch.object(bf, "session_alive", return_value=True):
            self.poll(BATTLE, LOOT, settings=replace(self.settings, recorder=True), sess=object())
        self.assertEqual(self.delays, [15., 15.])
        for changes, expected in (({"poll_s": 2.1}, 2.1), ({"recorder": True}, 5.),
                                  ({"mode": "fighter"}, 5.), ({"manual_battles_only": False}, 5.)):
            self.poll(BATTLE, LOOT, settings=replace(self.settings, **changes))
            self.assertEqual(self.delays[-2:], [expected, expected])

    def test_same_run_step_receives_loot_without_an_extra_poll_or_sleep(self):
        resumed = []
        def step(env):
            self.assertIs(env, self.env)
            resumed.append((self.now, env.state.run_id))
            return T.StepOutcome(len(resumed), "handover" if len(resumed) == 1 else "done")
        with patch.object(engine, "step", step), \
                patch.object(engine, "observe_and_classify", self.reader([BATTLE, LOADING, LOOT], .4)), \
                patch.object(bf, "_save"), patch.object(bf, "_ctx_hook"), \
                patch.object(bf, "on_handover", return_value=(None, "")):
            result = bf.drive(self.env, settings=replace(self.settings, timeout_s=None),
                              sleep=self.sleep, clock=lambda: self.now)
        self.assertEqual(result.kind, "done")
        self.assertEqual(resumed, [(0., "offline"), (self.starts[-1]+.4, "offline")])
        self.assertEqual(self.env.state.counters["battles_waited"], 1)

"""Offline task composition, independent of maa-cli and any device."""
import json
from pathlib import Path
import unittest

from maa_agent.daily_plan import DAILY_PARTS, DRONES, build_daily


def one(part, **options):
    task, = build_daily(parts=[part], **options)["tasks"]
    return task["params"]


class DailyPlan(unittest.TestCase):
    def test_default_keeps_bundled_tasks_and_collects_event_sign_in(self):
        preset = Path(__file__).resolve().parents[1] / "tasks" / "daily.json"
        expected = json.loads(preset.read_text(encoding="utf-8"))
        expected["tasks"][-1]["params"]["signinevent"] = True
        self.assertEqual(build_daily(), expected)
        self.assertEqual(build_daily(parts=list(reversed(DAILY_PARTS))), expected)

    def test_fight_requested_only_and_bounded_before_rewards(self):
        self.assertNotIn("Fight", [task["type"] for task in build_daily()["tasks"]])
        tasks = build_daily(stage="1-7", count=3)["tasks"]
        self.assertEqual([task["type"] for task in tasks],
                         ["StartUp", "Infrast", "Recruit", "Fight", "Mall", "Award"])
        fight = tasks[3]["params"]
        self.assertEqual((fight["stage"], fight["times"], fight["series"]), ("1-7", 3, 1))
        for key in ("medicine", "expiring_medicine", "stone"):
            self.assertEqual(fight[key], 0)
        self.assertEqual([t["type"] for t in build_daily(parts=["awards"], stage="CE-6")["tasks"]],
                         ["Fight", "Award"])

    def test_single_task_does_not_add_startup_or_other_tasks(self):
        for drones in DRONES:
            self.assertEqual(one("base", drones=drones)["drones"], drones)
        recruit = one("recruit", recruit_times=2)
        self.assertEqual(recruit["times"], 2)
        self.assertFalse(recruit["expedite"])
        self.assertTrue(recruit["skip_robot"])
        self.assertEqual(one("recruit")["times"], 4)

    def test_separate_free_pull_mail_and_missions(self):
        for part, flags in (("mail", {"mail"}), ("free_pull", {"recruit"}), ("awards", {"award"}),
                            ("events", {"mining", "orundum", "specialaccess", "signinevent"})):
            with self.subTest(part=part):
                params = one(part)
                self.assertEqual({k for k, enabled in params.items() if enabled}, {"enable"} | flags)
        award, = build_daily(parts=["mail", "awards"])["tasks"]
        self.assertTrue(award["params"]["mail"])
        self.assertTrue(award["params"]["award"])
        self.assertFalse(award["params"]["recruit"])

    def test_visit_without_shopping_and_vice_versa(self):
        visit = one("friends")
        self.assertTrue(visit["visit_friends"])
        self.assertFalse(visit["shopping"])
        self.assertFalse(visit["credit_fight"])
        self.assertFalse(visit["force_shopping_if_credit_full"])
        shop = one("shopping")
        self.assertFalse(shop["visit_friends"])
        self.assertFalse(shop["credit_fight"])
        self.assertTrue(shop["shopping"])
        combined, = build_daily(parts=["friends", "shopping"])["tasks"]
        self.assertTrue(combined["params"]["visit_friends"])
        self.assertTrue(combined["params"]["shopping"])

    def test_shopping_preferences_survive_priority_and_overflow_passes(self):
        for key in ("only_buy_discount", "reserve_max_credit"):
            with self.subTest(key=key):
                shop = one("shopping", **{key: True})
                self.assertTrue(shop[key])
                self.assertFalse(shop["force_shopping_if_credit_full"])
                self.assertEqual(shop["buy_first"], [])
        shop = one("shopping", blacklist=["许可"])
        self.assertEqual(shop["blacklist"], ["许可"])
        self.assertNotIn("招聘许可", shop["buy_first"])
        self.assertFalse(shop["force_shopping_if_credit_full"])
        shop = one("shopping", buy_first=["龙门币"], blacklist=[], reserve_max_credit=True)
        self.assertEqual(shop["buy_first"], ["龙门币"])
        self.assertEqual(shop["blacklist"], [])
        self.assertTrue(shop["reserve_max_credit"])
        self.assertNotEqual(shop, one("shopping"))

    def test_invalid_and_ambiguous_parameters_rejected(self):
        for options in ({"parts": []}, {"parts": "mail"}, {"parts": ["unknown"]},
                        {"parts": ["recruit", "recruit"]}, {"parts": [False]},
                        {"stage": "1-7 --stone 1"}, {"stage": "last"}, {"stage": None},
                        {"count": 2}, {"stage": "1-7", "count": False},
                        {"stage": "1-7", "count": 0}, {"stage": "1-7", "count": 2**31},
                        {"recruit_times": 5}, {"recruit_times": 0}, {"recruit_times": True},
                        {"drones": "foo"}, {"parts": ["friends"], "buy_first": []},
                        {"parts": ["base"], "recruit_times": 3}, {"parts": ["mail"], "drones": "_NotUse"},
                        {"buy_first": ["招聘许可"], "blacklist": ["许可"]},
                        {"buy_first": ["龙门币", " 龙门币"]}, {"blacklist": [" "]},
                        {"reserve_max_credit": 1}, {"only_buy_discount": "false"}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                build_daily(**options)

"""Offline checks against the bundled public level tables. No account or device state."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch

from bfpilot import types as T
from bfpilot.enemy_context import stage_threats


def by_name(brief):
    return {e["name"]: e for e in brief["threats"]}


class StageGuardTest(unittest.TestCase):
    def test_unknown_or_incomplete_names_are_not_fuzzy_searched(self):
        for name in (None, "", "?", "？？？", "未知的诡秘", "灌水贤", "灌水贤者？", "紧急·灌水贤者",
                     "灌水贤者' OR 1=1 --"):
            with self.subTest(name=name):
                self.assertEqual(stage_threats(name, emergency=False), {})
        self.assertEqual(stage_threats("灌水贤者", emergency="False"), {})

    def test_missing_tables_do_not_leak_an_exception_or_path(self):
        with patch.object(T, "DB_URI", "file:empty-public-tables?mode=memory"):
            self.assertEqual(stage_threats("遗忘时间", emergency=True), {})


@unittest.skipUnless(Path(T.DB_PATH).is_file(), "blackflow.db not bundled")
class StageThreatsTest(unittest.TestCase):
    def test_normal_and_emergency_use_their_respective_replacements(self):
        normal = stage_threats(" 灌水贤者 ", emergency=False)
        raid = stage_threats("灌水贤者", emergency=True)
        self.assertEqual((normal["mode"], raid["mode"]), ("普通", "紧急"))
        self.assertEqual(set(by_name(normal)), {"炮手", "颂水贤者"})
        self.assertEqual(set(by_name(raid)), {"炮击组长", "颂水贤者"})
        gunner = by_name(raid)["炮击组长"]
        self.assertEqual((gunner["fixed"], gunner["hp"], gunner["atk"], gunner["def"]), (5, 6000, 660, 180))
        self.assertIn("超远距离", gunner["ability"])
        self.assertTrue(any("草丛" in note for note in raid["conditions"]))
        self.assertTrue(any("提升" in note for note in raid["conditions"]))
        # Ducks, branch spawns, and the inactive dog group are not confirmed enemies.
        self.assertTrue(normal["random"])
        self.assertEqual(normal["fixed_count"], 13)
        self.assertIn("随机", normal["note"])
        self.assertIn("未计难度档", normal["note"])

    def test_difficulty_changes_wave_count_including_special_stages(self):
        for mode, total, count in ((False, 18, 6), (True, 22, 10)):
            data = stage_threats("遗忘时间", emergency=mode)
            self.assertEqual((data["fixed_count"], by_name(data)["雷遁忍者"]["fixed"]), (total, count))
        self.assertEqual(stage_threats("湖中魇", emergency=True)["mode"], "紧急")
        self.assertEqual(stage_threats("湖中魇", emergency=False)["mode"], "特殊")
        self.assertEqual(stage_threats("陌生旅伴")["fixed_count"], 16)

    def test_unknown_mode_or_conflicting_versions_never_pick_one(self):
        unknown_mode = stage_threats("遗忘时间")
        self.assertTrue(unknown_mode["ambiguous"])
        self.assertNotIn("threats", unknown_mode)
        self.assertEqual(stage_threats("永无安宁", emergency=True), {})
        split = stage_threats("强买强卖", emergency=False)
        self.assertTrue(split["ambiguous"])
        self.assertNotIn("fixed_count", split)
        self.assertEqual(split["threats"], [])
        # The general is common to both DLC variants. One has a 1.3x ALL rune.
        boss = stage_threats("铁腕迷思")
        self.assertTrue(boss["ambiguous"])
        self.assertEqual(len(boss["stage_ids"]), 2)
        general = by_name(boss)["汉科"]
        self.assertEqual((general["fixed"], general["leak"]), (1, 5))
        self.assertIn("照明弹", general["ability"])
        for key in ("hp", "atk", "def"):
            self.assertNotIn(key, general)

    def test_dlc_duplicates_and_enemy_specific_multipliers(self):
        normal = stage_threats("辟路行进", emergency=False)
        raid = stage_threats("辟路行进", emergency=True)
        self.assertEqual(len(raid["stage_ids"]), 2)
        self.assertFalse(raid.get("ambiguous"))
        self.assertEqual(raid["fixed_count"], 24)
        # The level supplies 20000 HP / 2000 ATK instead of the handbook's 15000 / 1700.
        base = by_name(normal)["爆破攻坚手"]
        self.assertEqual((base["hp"], base["atk"]), (20000, 2000))
        buffed = by_name(raid)["爆破攻坚手"]
        self.assertEqual((buffed["fixed"], buffed["hp"], buffed["atk"]), (4, 30000, 3600))
        self.assertEqual(by_name(raid)["乌萨斯裂兽"]["atk"], 456)
        self.assertEqual(by_name(stage_threats("本性难移", emergency=False))["空植体"]["fixed"], 21)

    def test_leaders_and_elites_are_prioritized_and_returned_as_fresh_data(self):
        boss = stage_threats("永无安宁")
        self.assertEqual(boss["mode"], "首领")
        leader = boss["threats"][0]
        self.assertEqual((leader["rank"], leader["name"], leader["leak"]), ("领袖", "卡德霍，黑流之源", 30))
        self.assertIn("痛楚化身", leader["ability"])
        self.assertIn("精英", [e["rank"] for e in boss["threats"]])
        boss["threats"].clear()
        self.assertTrue(stage_threats("永无安宁")["threats"])

    def test_all_bundled_modes_use_fixed_counts_without_duplicate_joins(self):
        with closing(sqlite3.connect(T.DB_URI, uri=True)) as db:
            rows = db.execute("""SELECT s.name, s.is_elite, CASE WHEN s.is_elite THEN l.enemies_fixed_four_star
                                 ELSE l.enemies_fixed_normal END FROM st_stages s
                                 JOIN st_levels l USING(level_key)""").fetchall()
        self.assertTrue(rows)
        for name, mode, fixed in rows:
            with self.subTest(name=name, mode=mode):
                result = stage_threats(name, emergency=bool(mode))
                self.assertEqual(result["source"], "blackflow.db")
                self.assertEqual(result["name"], name)
                if not result.get("ambiguous") or "fixed_count" in result:
                    self.assertEqual(result["fixed_count"], fixed)
                self.assertLessEqual(len(result["threats"]), 5)
                text = json.dumps(result, ensure_ascii=False, allow_nan=False)
                self.assertLess(len(text), 1900)
                self.assertNotIn("file:", text)
                self.assertNotIn("<@", text)
                self.assertNotIn("<$", text)

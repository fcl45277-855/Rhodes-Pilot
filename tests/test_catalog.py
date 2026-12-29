"""Exercise the video catalogue without rebuilding a user's local index."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from guide.catalog import build, lookup


ROOT = Path(__file__).resolve().parents[1]


class VideoLibrary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = sqlite3.connect(":memory:")
        cls.addClassCleanup(cls.db.close)
        cls.stats = build(cls.db, ROOT)

    def test_video_counts_distinguish_files_and_references(self):
        names = list((ROOT / "knowledge/sources").glob("BV*.md"))
        stats = self.stats
        self.assertGreaterEqual(stats["videos_with_notes"], 350)
        self.assertEqual(stats["video_notes"], len(names))
        self.assertEqual(stats["videos"], stats["videos_with_notes"] + stats["videos_referenced_only"])
        videos = lookup(self.db, "", limit=stats["videos"])
        self.assertEqual(len({v["bv"] for v in videos}), stats["videos"])
        self.assertEqual(sum(v["reference_count"] for v in videos), stats["video_references"])
        for video in videos:
            self.assertTrue(video["paths"])
            self.assertTrue(all((ROOT / p).is_file() for p in video["paths"]))
            self.assertLessEqual(len(video["refs"]), 6)
            self.assertIn(video["bv"], video["url"])

    def test_author_and_decision_point_to_original_line(self):
        hits = lookup(self.db, "凉笙 小八界")
        target = next(v for v in hits if v["bv"] == "BV1VA8a6xE93")
        self.assertIn("凉笙", target["author"])
        self.assertIn("多边贸易分队", target["squads"])
        self.assertIn("路线与行动力", target["topics"])
        self.assertEqual(target["coverage"], "有专篇")
        ref = next(r for r in target["refs"] if "消耗螺旋" in r["excerpt"] and "4 节点" in r["excerpt"])
        lines = (ROOT / ref["path"]).read_text(encoding="utf-8-sig").splitlines()
        self.assertIn(ref["excerpt"], lines[ref["first"]-1])
        self.assertEqual(ref["last"], ref["first"])
        self.assertIn(ref["path"], target["note_paths"])
        json.dumps(hits)

    def test_combined_notes_and_exact_case_insensitive_bv(self):
        left, = lookup(self.db, "bv15wgk6mebe")
        right, = lookup(self.db, "BV1iHgC6VE1Q")
        self.assertEqual(left["author"], "有毒的粽子")
        self.assertIn("强力藏品", left["title"])
        self.assertNotEqual(left["author"], right["author"])
        self.assertTrue(set(left["note_paths"]) & set(right["note_paths"]))

    def test_policy_can_cite_two_time_ranges_on_one_line(self):
        a, = lookup(self.db, "BV1zVse6ZE4Z 37:08")
        b, = lookup(self.db, "BV1rMsa6WEhr 17:47")
        self.assertIn("文明开化", a["title"])
        self.assertIn("文明开化分队", a["squads"])
        for item, expected, other in ((a, "37:08", "17:47"), (b, "17:47", "37:08")):
            ref = next(r for r in item["refs"] if r["path"].endswith("civ_dlc1.py")
                       and a["bv"] in r["excerpt"] and b["bv"] in r["excerpt"])
            self.assertIn(expected, " ".join(ref["times"]))
            self.assertNotIn(other, " ".join(ref["times"]))

    def test_bounded_results_and_literal_input(self):
        self.assertEqual(len(lookup(self.db, "文明开化", 3)), 3)
        self.assertEqual(lookup(self.db, "无关搜索词_'的%组合"), [])
        self.assertEqual(lookup(self.db, "", 0), [])


class VideoTransactions(unittest.TestCase):
    def test_rebuild_and_rollback(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "knowledge").mkdir()
            note = root / "knowledge/test.md"
            note.write_text("# 一层\n这里仅引用 BV1000000000 1:23:45\n", encoding="utf-8")
            stats = build(db, root)
            self.assertEqual(stats["videos_referenced_only"], 1)
            self.assertEqual(stats, build(db, root))
            db.commit()
            db.execute("BEGIN")
            note.write_text("没有其他引用", encoding="utf-8")
            self.assertEqual(build(db, root)["videos"], 0)
            self.assertTrue(db.in_transaction)
            db.rollback()
            hit, = lookup(db, "")
            self.assertEqual(hit["coverage"], "仅引用")
            self.assertFalse(hit["note_paths"])
            self.assertEqual(hit["reference_count"], 1)
            self.assertEqual(hit["refs"][0]["times"], ["1:23:45"])


if __name__ == "__main__":
    unittest.main()

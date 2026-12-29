"""Refresh a private guide database without opening the player's index."""
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from guide import catalog, search


class IncrementalGuide(TestCase):
    def setUp(self):
        self.root = root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        pilot = root / "blackflow/pilot_live"
        self.script = pilot / "bfpilot/route.py"
        self.note = root / "knowledge/sources/BV1000000000_例子_路线.md"
        self.profile = pilot / "specs/squad_profile_demo.json"
        for path in (self.script,self.note,self.profile):
            path.parent.mkdir(parents=True,exist_ok=True)
        (pilot / "policy_data.json").write_text("{}",encoding="utf8")
        self.note.write_text("# 路线\n第一层获取小八界，跳到居民据点。\n",encoding="utf8")
        self.script.write_text("# BV1000000000 01:23 先观察战斗。\n",encoding="utf8")
        self.profile.write_text(json.dumps(dict(squad="文明开化分队",
            sources=[dict(id="BV2000000000",title="开局",up="测试")])),encoding="utf8")
        game = root / "blackflow/game.db"
        with closing(sqlite3.connect(game)) as db, db:
            db.execute("CREATE TABLE rc_scrap (id,name,desc_plain)")
            db.execute("INSERT INTO rc_scrap VALUES (1,'板藤','会成长的零件')")
            db.execute("CREATE TABLE rc_relics (id,name,usage_plain)")
            db.execute("CREATE TABLE rc_squads (id,name,usage_plain)")
        self.enterContext(patch.multiple(search,ROOT=root,PILOT=pilot,GAME=game,DB=root / "index.db"))
        self.addCleanup(search._passages.cache_clear)
        self.initial = search.prepare()

    def content(self):
        with closing(sqlite3.connect(search.DB)) as db:
            return [db.execute(f"SELECT * FROM {table} ORDER BY 1,2,3,4,5,6,7").fetchall()
                    for table in ("passages","guide_video_refs","guide_videos")]

    def matches_rebuild(self, stats):
        before = self.content()
        self.assertEqual(search.prepare(rebuild=True),stats)
        self.assertEqual(self.content(),before)

    def test_combined_scan_tracks_the_exact_text_and_citation_inputs(self):
        extra = self.note.parent / "items.json"
        for present in (True, False):
            if present:
                extra.write_text("{}", encoding="utf8")
            else:
                extra.unlink()
            text, videos = search._source_names(catalog.VIDEO_PATTERNS)
            self.assertEqual({self.root / path for path in text} | {search.GAME}, set(search.inputs()))
            self.assertEqual({self.root / path for path in videos}, set(catalog.inputs(self.root)))

    def test_normalized_text_does_not_cache_inventory_or_position(self):
        rows = [
            ("a.md","笔记","路线","选择",1,1,"路线建议用零件甲",-1.0),
            ("b.md","笔记","路线","选择",1,1,"路线建议用零件乙",-1.0),
        ]
        with patch.object(search, "_read_passages", return_value=rows):
            def first(part):
                return search.search("路线", {"parts":[part]})[0]
            self.assertEqual(first("零件甲")["path"], "a.md")
            self.assertEqual(first("零件乙")["path"], "b.md")
            rows[1] = (*rows[1][:4], 12, 13, "路线建议用零件丙", -1.0)
            self.assertEqual(first("零件乙")["path"], "a.md")
            self.assertIn("零件丙", first("零件丙")["excerpt"])

    def test_policy_only_change_refreshes_references_without_retokenizing(self):
        self.script.write_text("# BV2000000000 03:09 升级招募需要医疗券。",encoding="utf8")
        with patch.object(search,"indexed",side_effect=AssertionError("unchanged corpus")):
            fresh = search.prepare()
            self.assertEqual(search.prepare(),fresh)
        self.assertNotEqual(fresh["version"],self.initial["version"])
        self.assertEqual(fresh["text_version"],self.initial["text_version"])
        with closing(sqlite3.connect(search.DB)) as db:
            hit, = catalog.lookup(db,"BV2000000000")
            self.assertEqual(hit["author"],"测试")
            self.assertIn("文明开化分队",hit["squads"])
            self.assertIn("招募与晋升",hit["topics"])
            self.assertIn(["03:09"],[r["times"] for r in hit["refs"]])
            old, = catalog.lookup(db,"BV1000000000")
            self.assertNotIn("blackflow/pilot_live/bfpilot/route.py",old["paths"])
        self.matches_rebuild(fresh)

    def test_note_edit_addition_and_removal_replace_only_affected_passages(self):
        self.assertTrue(search.search("小八界",{},revision=self.initial["version"]))
        self.note.write_text("# 第二层\n精准识别白模鸟。\n\n## 商店\n留下血橙。\n",encoding="utf8")
        with patch.object(search,"records",wraps=search.records) as read:
            fresh = search.prepare()
            read.assert_called_once_with(self.note)
        self.assertNotEqual(fresh["version"],self.initial["version"])
        self.assertNotEqual(fresh["text_version"],self.initial["text_version"])
        self.assertFalse(search.search("小八界",{},revision=fresh["version"]))
        self.assertTrue(search.search("白模鸟",{},revision=fresh["version"]))
        self.matches_rebuild(fresh)
        extra = self.note.with_name("BV3000000000_示例_其他.md")
        extra.write_text("# 临时笔记\n估价计算完成。",encoding="utf8")
        self.note.unlink()
        next_stats = search.prepare()
        self.assertFalse(search.search("白模鸟",{},revision=next_stats["version"]))
        with closing(sqlite3.connect(search.DB)) as db:
            self.assertEqual(catalog.lookup(db,"BV1000000000")[0]["coverage"],"仅引用")
            self.assertTrue(catalog.lookup(db,"BV3000000000")[0]["note_paths"])
        self.matches_rebuild(next_stats)

    def test_agent_keeps_text_hits_only_until_the_note_or_its_location_changes(self):
        pilot = Path(__file__).resolve().parents[1] / "blackflow/pilot_live"
        with patch.object(sys,"path",[str(pilot),*sys.path]):
            from bfpilot import llm_decision as llm
        self.addCleanup(llm._lookup.cache_clear)
        ctx = SimpleNamespace(state=SimpleNamespace(floor=7,target_ending=None,squad_name="",squad=[],
                              parts=[SimpleNamespace(name="小八界")],relics=[]))
        board = dict(nodes=[],residents=[],utopia={})
        def query():
            version, refs = llm.references(ctx,"小八界",board,())
            self.assertEqual([r["id"] for r in refs],list(range(1,len(refs)+1)))
            return version, [r for r in refs if "小八界" in r["excerpt"]]
        initial, refs = query()
        self.assertTrue(refs)
        self.script.write_text("# BV1000000000 00:22 修正引用",encoding="utf8")
        with patch.object(search,"search",side_effect=AssertionError("unchanged text lookup")):
            updated, same_refs = query()
        self.assertNotEqual(updated,initial)
        self.assertEqual(same_refs,refs)
        self.note.unlink()
        new = self.note.with_name("BV3000000000_例子_补充.md")
        new.write_text("# 新笔记\n\n## 路径\n四节点小八界的实际走法。\n",encoding="utf8")
        _, changed = query()
        self.assertTrue(changed)
        for ref in changed:
            self.assertEqual(ref["path"],new.relative_to(self.root).as_posix())
            self.assertEqual((ref["first"],ref["last"]),(4,4))
            self.assertIn("实际走法",ref["excerpt"])
            self.assertIn("BV3000000000",ref["video"])

    def test_data_change_and_rollback_across_both_indexes(self):
        previous = self.content()
        with closing(sqlite3.connect(search.GAME)) as game, game:
            game.execute("UPDATE rc_scrap SET desc_plain='战斗后零件估价变化'")
        self.script.write_text("# BV3000000000 04:20 一个新的引用",encoding="utf8")
        with patch.object(catalog,"refresh",side_effect=ValueError("bad note")), self.assertRaises(ValueError):
            search.prepare()
        self.assertEqual(self.content(),previous)
        fresh = search.prepare()
        self.assertIn("战斗后零件估价变化",search.search("板藤",{},revision=fresh["version"])[0]["excerpt"])
        self.matches_rebuild(fresh)

    def test_legacy_index_without_file_ranges_rebuilds_once(self):
        with closing(sqlite3.connect(search.DB)) as db, db:
            db.execute("DROP TABLE guide_inputs")
            db.execute("UPDATE manifest SET key='legacy'")
        with patch.object(search,"indexed",wraps=search.indexed) as index:
            self.assertEqual(search.prepare(),self.initial)
            count = index.call_count
            self.assertGreater(count,0)
            self.assertEqual(search.prepare(),self.initial)
            self.assertEqual(index.call_count,count)

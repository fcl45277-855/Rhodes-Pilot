"""Offline equivalence checks for guide retrieval, the host view and submission."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json
import sqlite3
import unittest

from guide import agent_view, decisions, game_tools, search, turn_view


class FastTurnTests(unittest.TestCase):
    def test_bm25_ties_straddle_the_cutoff(self):
        with TemporaryDirectory() as td:
            file = Path(td).resolve()/"fts.db"
            db = sqlite3.connect(file)
            try:
                db.execute("""CREATE VIRTUAL TABLE passages USING fts5(
                    path UNINDEXED,kind UNINDEXED,title UNINDEXED,section UNINDEXED,
                    first UNINDEXED,last UNINDEXED,body UNINDEXED,label,tokens,detail=full)""")
                for n in range(230):
                    word = "零件" if n < 210 else "商店"
                    db.execute("INSERT INTO passages VALUES (?,?,?,?,?,?,?,?,?)",
                               (str(300-n),"笔记","题","章",n,n,word,"地图",word))
                db.commit()
                for tokens in [("地图",),("零件","商店"),("商店",),("无命中",)]:
                    with self.subTest(tokens=tokens):
                        expected = tuple(db.execute("""SELECT path,kind,title,section,first,last,body,
                            bm25(passages,0,0,0,0,0,0,0,1.3,1) FROM passages WHERE passages MATCH ?
                            ORDER BY 8,path,first,section LIMIT 130""",
                            (" OR ".join('"'+t+'"' for t in tokens),)))
                        self.assertEqual(search._read_passages(file,tokens),expected)
            finally:
                db.close()

    def test_compact_keeps_actions_staleness_ambiguity_and_all_items(self):
        pkt = dict(waiting=True,id="t",mode="agent",
                   instructions=decisions.SYSTEM+agent_view.PROMPT,
                   session=dict(id="bound",recent_messages=["old"]),
                   state=dict(parts=[dict(name="轮子",canonical="轮子",uses_left=None,stale=True),
                                     dict(name="轮子",uses_left=0,stale=False)],
                              relics=[dict(name="物品",effect="仅一次")],
                              squad=[dict(name="甲",away=True,available=False,promoted=None),
                                     dict(name="乙",available=True,promoted=False)]),
                   map=dict(nodes=[dict(cell=[0,0],kind="空",label="空",visible=True,exit=False,visited=True),
                                   dict(cell=[1,0],kind="诡秘",label="?",visible=None,exit=False,visited=False,
                                        forbidden=True,detail=dict(name="居民"),prediction={"n":1})],
                            edges=[[[0,0],[1,0]]],coverage={"ok":False}),
                   choices=[dict(id="A1",cost={"ingots":6},kind="buy")],blocking=["缺价格"],
                   feedback=dict(warnings=["待核实"],recent=[dict(status="uncertain",before={"hope":5}),
                                                           dict(status="observed",before={"hope":6})]),
                   evidence=[dict(id=1,path="a.md",title="指南",first=1,excerpt="依据")])
        pkt["tools"] = game_tools.catalog(pkt)
        copy = deepcopy(pkt)
        brief = turn_view.compact(pkt)
        self.assertEqual(copy,pkt)
        for key in ("tools","choices","blocking","feedback","id"):
            self.assertEqual(brief[key],pkt[key])
        self.assertEqual(brief["session"]["id"],"bound")
        self.assertEqual(brief["map"]["edges"],pkt["map"]["edges"])
        self.assertEqual(brief["evidence"][0]["excerpt"],"依据")
        self.assertEqual(brief["evidence"][0]["id"],1)
        self.assertEqual(brief["map"]["nodes"][1],dict(cell=[1,0],kind="诡秘",label="?",visible=None,
                                                     forbidden=True,detail=dict(name="居民"),prediction={"n":1}))
        self.assertNotIn("forbidden",brief["view"]["defaults"]["nodes"])
        self.assertTrue(brief["state"]["squad"][0]["away"])
        self.assertFalse(brief["state"]["squad"][0]["available"])
        self.assertEqual([p["uses_left"] for p in brief["state"]["parts"]],[None,0])
        self.assertIsNone(brief["state"]["squad"][0]["promoted"])
        self.assertEqual(turn_view.compact(dict(pkt,instructions="自定"))["instructions"],"自定")
        self.assertEqual(turn_view.compact(dict(waiting=False)),dict(waiting=False))
        self.assertLess(len(brief["instructions"]),len(pkt["instructions"]))

    def test_own_plan_keeps_distances_and_edges_without_a_single_suggested_path(self):
        from guide.agent_view import prepare
        pkt = dict(choices=[dict(id="A1", kind="select_node", target="作战")],
                   map={"planning":"agent", "edges":[[[0,0],[1,0]]]},
                   screen={"exits":[dict(kind="险路尽头", route="←↓", steps=2, ap_short=True)],
                           "hint":"实托邦"})
        result = prepare(pkt)
        self.assertEqual(result["screen"], dict(exits=[dict(kind="险路尽头",steps=2,ap_short=True)], hint="实托邦"))
        self.assertEqual(result["map"], pkt["map"])
        self.assertIn("route", pkt["screen"]["exits"][0])

    def test_single_bound_read_per_submission_and_no_retry(self):
        with TemporaryDirectory() as td, patch.dict("os.environ",RHODES_LLM_DIR=td,RHODES_LLM_STOP=""):
            token = "a"*32
            folder = Path(td)/token
            folder.mkdir()
            decisions.write(Path(td)/"current.json",dict(id=token))
            req = dict(id=token,mode="agent",expires=1e15,preview_only=False,evidence=[dict(id=1)],
                       choices=[dict(id="A1",kind="buy")])
            decisions.write(folder/"request.json",req)
            for bad in (None,"game_sell","game_stop"):
                with self.assertRaises(ValueError):
                    game_tools.perform(token,bad,"A1","核对",1)
            self.assertFalse((folder/"claimed").exists())
            with patch.object(decisions,"load",wraps=decisions.load) as loads:
                answer=game_tools.perform(token,"game_buy","A1","核对",1)
                self.assertTrue(answer["accepted"])
                self.assertEqual(sum(c.args[0].name=="request.json" for c in loads.call_args_list),1)
            with self.assertRaises(ValueError):
                game_tools.perform(token,"game_buy","A1","核对",1)
            self.assertEqual(json.loads((folder/"reply.json").read_text("utf8"))["choice"],"A1")

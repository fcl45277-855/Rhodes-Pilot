"""Offline MCP transport and evidence-cache regression checks."""
import asyncio
import json
import unittest
from unittest.mock import patch
from guide import search
from scripts.agent_mcp import stream


class LiveTools(unittest.TestCase):
    def test_reused_stream_keeps_original_turn_and_filters_operation_fields(self):
        status = {"binding":"matched","session":{"id":"bound"}}
        submitted, emitted = [], []
        async def call(method, **kwargs):
            if method == "game_actions":
                self.assertIs(kwargs["focus"], True)
                return dict(waiting=True,id="now",session=status["session"])
            submitted.append((method,kwargs))
            return dict(status="submitted")
        batch = dict(action="batch",id="now",choices=["A2","A3"],why="留足锭",cite=1,reserve=15,focus=True)
        find = dict(action="find",id="now",names=["褐果"],why="找低费医疗",cite=1,max_pages=2)
        lines = [dict(action="read",focus=True),dict(batch,id="old"),dict(find,tool="game_buy"),
                 dict(batch,focus="true"),dict(find,wait=2),find,batch,
                 dict(action="boost",id="now",name="古米",why="仅0希望给古米",cite=1,max_pages=4)]
        asyncio.run(stream(call,status,map(json.dumps,lines),emitted.append))
        self.assertEqual([m for m,_ in submitted],["find_recruits","call_game_batch","recruit_free_boost"])
        self.assertEqual(submitted[2][1]["name"],"古米")
        self.assertEqual(submitted[0][1]["names"],["褐果"])
        self.assertEqual(submitted[1][1]["reserve"],15)
        self.assertTrue(all(kw["focus"] is True for _,kw in submitted))
        self.assertTrue(all("error" in row for row in emitted[2:6]))

    def test_only_current_exploration_and_current_request_can_submit(self):
        status = {"binding":"matched","session":{"id":"bound"}}
        choice = dict(action="choose",id="now",tool="game_route",choice="R1",why="首领",cite=1)
        replies = iter([("old","bound"),("now","other"),("now","bound")])
        emitted, submitted = [], []
        async def call(method, **kwargs):
            if method == "game_actions":
                token, owner = next(replies)
                return dict(waiting=True, id=token, session={"id":owner})
            submitted.append((method,kwargs))
            return dict(status="submitted")
        lines = [json.dumps(choice)] * 3 + ['{"action":"close"}',json.dumps(choice)]
        asyncio.run(stream(call,status,lines,emitted.append))
        self.assertEqual(len(submitted),1)
        self.assertEqual(submitted[0][0],"call_game_action")
        self.assertEqual(emitted[0],status)
        self.assertTrue(all("error" in row for row in emitted[1:3]))
        self.assertEqual(emitted[-1]["status"],"submitted")

    def test_reused_candidates_still_rank_for_new_inventory(self):
        rows = [("a","手册","甲","策略",1,2,"三层路线 佩洛",-1),
                ("b","手册","乙","策略",3,4,"三层路线 结构性原理",-1)]
        search._passages.cache_clear()
        self.addCleanup(search._passages.cache_clear)
        with patch.object(search, "_read_passages",return_value=rows) as read:
            def first(item, v):
                return search.search("三层路线",dict(parts=[item]),revision=v)[0]["path"]
            self.assertEqual(first("佩洛","v1"),"a")
            self.assertEqual(first("结构性原理","v1"),"b")
            self.assertEqual(read.call_count,1)
            first("佩洛","v2")
            self.assertEqual(read.call_count,2)

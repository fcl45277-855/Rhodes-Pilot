import json
from concurrent.futures import ThreadPoolExecutor
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from guide import decisions, game_tools, session_state


PACKET = dict(run_id="test",step=1,task="商店",preview_only=False,evidence=[dict(id=1)],
              choices=[dict(id="A1",kind="buy",target="标准引擎"),dict(id="A2",kind="leave",target="离开")])
REPLY = dict(choice="A1",why="留给下一层",cite=1)


class GameTools(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ,RHODES_LLM_DIR=temp.name,RHODES_LLM_STOP="")
        env.start()
        self.addCleanup(env.stop)

    def test_single_use_and_current_tool_only(self):
        with ThreadPoolExecutor() as pool:
            future = pool.submit(decisions.decide,PACKET,"agent",timeout=5)
            packet = game_tools.available(3)
            self.assertEqual(packet["tools"]["game_buy"],["A1"])
            for name in ("game_sell","game_leave","game_stop"):
                with self.assertRaises(ValueError):
                    game_tools.perform(packet["id"],name,**REPLY)
            self.assertEqual(game_tools.perform(packet["id"],"game_buy",**REPLY)["status"],"submitted")
            self.assertEqual(future.result(),REPLY)
            with self.assertRaises(ValueError):
                game_tools.perform(packet["id"],"game_buy",**REPLY)

    def test_chat_tool_call_and_parallel_refusal(self):
        fn = dict(name="game_buy",arguments=json.dumps(REPLY))
        action = dict(type="function",function=fn)
        message = dict(tool_calls=[action])
        reply = dict(choices=[dict(message=message,finish_reason="tool_calls")])
        with patch("guide.model._request",return_value=reply) as api:
            self.assertEqual(decisions.decide(PACKET,"local","demo",11434),REPLY)
            self.assertEqual(api.call_args.args[2]["tools"][0]["function"]["name"],"game_buy")
            message["tool_calls"].append(action)
            with self.assertRaises(ValueError):
                decisions.decide(PACKET,"local","demo",11434)

    def test_responses_links_tool_call_and_new_evidence(self):
        def response(i):
            fn = dict(type="function_call",name="game_buy",arguments=json.dumps(REPLY),call_id=f"call{i}")
            return dict(id=f"resp{i}",status="completed",model="demo",output=[fn])
        session = session_state.create("test","responses","demo",11500)
        with patch("guide.model._request",side_effect=[response(1),response(2)]) as api:
            self.assertEqual(decisions.decide(PACKET,session=session),REPLY)
            self.assertEqual(decisions.decide(dict(PACKET,step=2),session=session),REPLY)
        request = api.call_args.args[2]
        self.assertEqual(request["previous_response_id"],"resp1")
        self.assertEqual(request["input"][0]["call_id"],"call1")
        self.assertEqual(request["input"][0]["type"],"function_call_output")
        self.assertEqual(session["pending_call_id"],"call2")
        self.assertEqual(session["turns"],2)

    def test_all_choices_exposed_even_compact_routes(self):
        choices = [dict(id="R"+str(i),via=[i]) for i in range(1,161)]
        menu = game_tools.catalog(dict(choices=choices))
        self.assertEqual(menu["game_route"],[c["id"] for c in choices])
        self.assertEqual(menu["game_stop"],["STOP"])
        with self.assertRaises(ValueError):
            game_tools.decode(PACKET,"game_buy",json.dumps(dict(REPLY,script="tap 1,1")))

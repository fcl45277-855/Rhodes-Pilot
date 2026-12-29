"""The host model handoff and the local JSON adapter need no account."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import patch

from guide import decisions as D
from guide.model import explain

PACKET = dict(task="路线",choices=[{"id":"R1"},{"id":"R2"}],evidence=[{"id":1}],preview_only=False)
ANSWER = dict(choice="R2",why="多走一场仍能出层",cite=1)


class DecisionProtocol(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.stop = Path(temp.name)/"pause"
        env = patch.dict(os.environ,RHODES_LLM_DIR=temp.name,RHODES_LLM_STOP=str(self.stop))
        env.start()
        self.addCleanup(env.stop)

    def wait(self):
        for _ in range(100):
            packet = D.pending()
            if packet["waiting"]:
                return packet["id"]
            time.sleep(.02)
        self.fail("request missing")

    def test_host_answer_is_single_use(self):
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(D.decide,PACKET,"agent",timeout=4)
            token = self.wait()
            for wrong in (dict(choice="tap 1,2"),dict(cite=2),dict(cite=True),dict(why=" ")):
                with self.assertRaises(ValueError):
                    D.answer(token,**(ANSWER|wrong))
            with self.assertRaises(ValueError):
                D.answer("abc",**ANSWER)
            self.assertTrue(D.answer(token,**ANSWER)["accepted"])
            with self.assertRaises(ValueError):
                D.answer(token,**ANSWER)
            self.assertEqual(future.result(),ANSWER)
            self.assertFalse(D.pending()["waiting"])

    def test_wait_for_next_fresh_turn(self):
        def two_turns():
            return [D.decide(PACKET|{"step":step},"agent",timeout=5) for step in (1,2)]
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(two_turns)
            token = self.wait()
            with self.assertRaises(ValueError):
                D.turn(token,**ANSWER,wait_seconds=31)
            data = D.turn(token,**ANSWER,wait_seconds=3)
            following = data["next"]
            self.assertTrue(following["waiting"])
            self.assertEqual(following["step"],2)
            self.assertNotEqual(following["id"],token)
            D.turn(following["id"],"STOP","下一步的条件还不够明确",1)
            self.assertEqual([r["choice"] for r in future.result()],["R2","STOP"])

    def test_next_wait_returns_on_handover_without_closing_the_session(self):
        from guide import game_tools
        for reason in ("player_battle", "session_returned"):
            with self.subTest(reason=reason), ThreadPoolExecutor(1) as pool:
                def pilot():
                    reply = D.decide(PACKET, "agent", timeout=4)
                    D.finish_wait(reason)
                    D.finish_wait("session_returned")
                    return reply
                future = pool.submit(pilot)
                token = self.wait()
                ack = game_tools.perform(token, "game_route", **ANSWER, wait_seconds=3)
                self.assertEqual(ack["next"], {"waiting": False, "reason": reason})
                self.assertEqual(future.result(), ANSWER)
                self.assertEqual(D.pending(), {"waiting": False})
                self.assertFalse(self.stop.exists())
                with self.assertRaises(ValueError):
                    D.answer(token, **ANSWER)

    def test_idle_marker_must_belong_to_the_just_submitted_round(self):
        p = D.folder() / ("f" * 32)
        p.mkdir()
        file = p/"idle.json"
        for data in ({"id":"a"*32, "reason":"player_battle"}, {}, [], {"id":p.name, "reason":"ok"}):
            D.write(file, data)
            self.assertIsNone(D._idle_result(file))
        D.write(file, {"id":p.name, "reason":"player_battle"})
        self.assertEqual(D.pending(0, after=p.name), {"waiting":False})
        self.assertEqual(D.pending(1, after=p.name)["reason"], "player_battle")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(D.decide, PACKET, "agent", timeout=4)
            token = self.wait()
            self.assertEqual(D.pending(1, after=p.name)["id"], token)
            D.answer(token, **ANSWER)
            self.assertEqual(future.result(), ANSWER)

    def test_interrupt_expiry_and_partial_map(self):
        with self.assertRaises(ValueError):
            D.decide(PACKET|{"blocking":["尚未核对连线"]},"agent")
        with self.assertRaises(ValueError):
            D.decide(PACKET,"agent",timeout=0)
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(D.decide,PACKET,"agent",timeout=3)
            token = self.wait()
            self.stop.touch()
            with self.assertRaises(ValueError):
                future.result()
            with self.assertRaises(ValueError):
                D.answer(token,**ANSWER)

    def test_local_model_validates_content(self):
        requests = []
        class Model(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                requests.append((self.path,json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                data = [ANSWER, ANSWER|dict(script="tap"), {"answer":"参考 [1]"}, {"answer":"引用不存在 [3]"}]
                content = json.dumps(data[len(requests)-1])
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"choices":[{"message":{"content":content}}]}).encode())
        with HTTPServer(("127.0.0.1",0),Model) as server:
            worker = Thread(target=server.serve_forever,daemon=True)
            worker.start()
            try:
                port = server.server_port
                self.assertEqual(D.decide(PACKET,"local","test",port),ANSWER)
                self.assertEqual(requests[0][0],"/v1/chat/completions")
                self.assertEqual(json.loads(requests[0][1]["messages"][-1]["content"]),PACKET)
                with self.assertRaises(ValueError):
                    D.decide(PACKET,"local","test",port)
                sample = dict(question="?",context={},answer="资料",reason="",sources=[{"title":"参考"}])
                self.assertEqual(explain(sample,"test",port)["answer"],"参考 [1]")
                self.assertEqual(explain(sample,"test",port)["answer"],"资料")
            finally:
                server.shutdown()
                worker.join()

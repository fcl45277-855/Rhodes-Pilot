"""Round trips through the real game save format, with no game or model service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from guide import decisions, session_state as threads
from bfpilot import engine, parse, state, types as T
from tests.test_decision_options import shop

GOOD = dict(choice="A2",why="第二件适合主力",cite=1)


class ModelSession(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = str(Path(temp.name)/"run_state.json")
        env = patch.dict(os.environ,RHODES_LLM_MODE="responses",RHODES_LLM_MODEL="test/one",
                         RHODES_LLM_PORT="11999",RHODES_LLM_DIR=temp.name,RHODES_LLM_STOP="",
                         CODEX_THREAD_ID="host-one")
        env.start()
        self.addCleanup(env.stop)
        quiet = redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__,None,None,None)
        self.st = state.new_run(None,target_ending="I",mode="live")

    def packet(self):
        return dict(task="商店",run_id=self.st.run_id,preview_only=False,step=self.st.step+1,
                    evidence=[dict(id=1,title="商店规则")],
                    choices=[dict(id="A1",label="第一件"),dict(id="A2",label="第二件")])

    def reopen(self):
        state.save_state(self.st,self.path)
        self.st = state.load_state(self.path,mode="live")
        return threads.bind(self.st)

    def test_restart_and_manual_handoff_keep_original_service(self):
        session = threads.bind(self.st)
        with patch.object(decisions,"respond",side_effect=[(GOOD,"resp_a"),(GOOD,"resp_b")]) as api:
            decisions.decide(self.packet(),session=session)
            self.st.paused_reason = "玩家接手"
            os.environ.update(RHODES_LLM_MODE="rules",RHODES_LLM_MODEL="test/two",RHODES_LLM_PORT="12000")
            second = self.reopen()
            self.assertEqual(second,session)
            decisions.decide(self.packet(),session=second)
        first, nxt = api.call_args_list
        self.assertIsNone(first.kwargs["previous_id"])
        self.assertEqual(nxt.kwargs["previous_id"],"resp_a")
        self.assertEqual(nxt.args[:2],("test/one",11999))
        self.assertEqual(nxt.args[3]["session"]["id"],first.args[3]["session"]["id"])
        self.assertEqual(nxt.args[3]["session"]["turn"],2)
        self.assertNotIn("previous_id",nxt.args[3]["session"])
        self.assertEqual(self.reopen()["previous_id"],"resp_b")

    def test_new_game_resets_even_in_the_same_second(self):
        previous = threads.bind(self.st)
        with patch.object(decisions,"respond",return_value=(GOOD,"resp_a")):
            decisions.decide(self.packet(),session=previous)
        with patch.object(state,"new_run_id",return_value=self.st.run_id):
            self.st = state.new_run(self.st,target_ending="IV",mode="live")
        os.environ["RHODES_LLM_MODEL"]="test/two"
        fresh = self.reopen()
        self.assertEqual(previous["run_id"],fresh["run_id"])
        self.assertNotEqual(previous["id"],fresh["id"])
        self.assertEqual(fresh["turns"],0)
        self.assertEqual(fresh["model"],"test/two")
        self.assertFalse(fresh["history"])
        self.assertIsNone(fresh["previous_id"])

    def test_failed_invalid_or_preview_request_cannot_fork(self):
        session = threads.bind(self.st)
        with patch.object(decisions,"respond",return_value=(GOOD,"resp_good")):
            decisions.decide(self.packet(),session=session)
        checkpoint = deepcopy(session)
        with patch.object(decisions,"respond",side_effect=[ValueError("service offline"),
                         (dict(GOOD,choice="A99"),"resp_bad"),(GOOD,"resp_next")]) as api:
            for packet in (self.packet()|{"preview_only":True},self.packet()|{"run_id":"wrong"},
                           self.packet(),self.packet()):
                with self.assertRaises(ValueError):
                    decisions.decide(packet,session=session)
                self.assertEqual(session,checkpoint)
            decisions.decide(self.packet(),session=session)
            self.assertEqual([x.kwargs["previous_id"] for x in api.call_args_list],["resp_good"]*3)
        self.assertEqual(session["turns"],2)
        session["previous_id"]=None
        with self.assertRaises(ValueError):
            self.reopen()

    def test_local_chat_replays_only_bounded_confirmed_history(self):
        os.environ["RHODES_LLM_MODE"]="local"
        with patch.object(decisions,"complete",return_value=GOOD) as api:
            for step in range(10):
                self.st.step = step
                session = self.reopen()
                decisions.decide(self.packet(),session=session)
                history = api.call_args.kwargs["history"]
                self.assertEqual(len(history),min(step,threads.WINDOW)*2)
                if step:
                    self.assertEqual(json.loads(history[-1]["content"]),GOOD)
                    self.assertEqual(json.loads(history[-2]["content"])["step"],step)
                    self.assertEqual(json.loads(history[-2]["content"])["proposal"],"第二件")
                    self.assertNotIn("choices",history[-2]["content"])

    def test_host_reuses_thread_but_not_request_number(self):
        os.environ["RHODES_LLM_MODE"]="agent"
        session = threads.bind(self.st)
        ids = []
        with ThreadPoolExecutor(1) as pool:
            for turn in range(1,3):
                task = pool.submit(decisions.decide,self.packet(),session=session,timeout=5)
                req = decisions.pending(3)
                ids.append(req["id"])
                self.assertEqual(req["session"]["id"],session["id"])
                self.assertEqual(req["session"]["turn"],turn)
                self.assertEqual(len(req["session"]["recent_messages"]),2*(turn-1))
                self.assertNotIn("host-one",json.dumps(req))
                with patch.dict(os.environ,CODEX_THREAD_ID="other"):
                    with self.assertRaises(ValueError):
                        decisions.answer(req["id"],**GOOD)
                decisions.answer(req["id"],**GOOD)
                self.assertEqual(task.result(),GOOD)
                session = self.reopen()
        self.assertNotEqual(ids[0],ids[1])

    def test_live_engine_persists_session_before_first_request(self):
        page = shop("黑色郁金香","老近卫军之锋")
        page.texts = [T.OcrText(it.name,*it.xy) for it in page.payload.items]
        page.actions = parse.build_actions(page)
        self.st.floor,self.st.ingots,self.st.hope = 4,120,12
        env = engine.Env(SimpleNamespace(),self.st,T.PilotConfig(),pd=engine.load_pd(),kb=engine.load_kb(),
                         mode="live",save=True,state_path=self.path)
        def reply(model,port,system,payload,**kw):
            self.assertEqual(model,"test/one")
            saved = state.load_state(self.path,mode="live")
            self.assertEqual(saved.flags[threads.KEY]["id"],payload["session"]["id"])
            return GOOD,"resp_live"
        def execute(*args):
            # A pause in the device call must not lose the new response ID.
            saved = state.load_state(self.path,mode="live")
            self.assertEqual(saved.flags[threads.KEY]["previous_id"],"resp_live")
            return "acted",None,"ok",{}
        with patch.object(engine,"observe_and_classify",return_value=(None,page)), \
             patch.object(decisions,"respond",side_effect=reply), \
             patch.object(engine,"execute",side_effect=execute):
            out = engine.step(env)
        self.assertEqual(out.kind,"acted",out)
        saved = state.load_state(self.path,mode="live")
        self.assertEqual(saved.flags[threads.KEY]["previous_id"],"resp_live")
        self.assertEqual(saved.flags[threads.KEY]["turns"],1)

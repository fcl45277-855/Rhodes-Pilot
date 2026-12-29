"""Black-box tests for a model served on an ephemeral IPv4 loopback port."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from threading import Thread
import unittest

from guide import model


MODEL = "local/route-pilot:7b"
SYSTEM = "按当前局面选择路线。"
STATE = {"run_id": "局甲", "step": 3, "choices": ["R1", "R2"]}
CHOICE = {"id": "R2", "reason": "先清居民，再去据点。"}


def response(**changes):
    result = {
        "id": "resp_AbC123_xyz",
        "model": MODEL,
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": json.dumps(CHOICE, ensure_ascii=False)}
            ]},
        ],
    }
    result.update(changes)
    return result


class LoopbackHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n)) if n else None
        self.server.requests.append((self.command, self.path, body))
        data = self.server.reply
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = reply


class ModelAPI(unittest.TestCase):
    def setUp(self):
        self.server = HTTPServer(("127.0.0.1", 0), LoopbackHandler)
        self.server.requests = []
        self.port = self.server.server_port
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def test_list_models_preserves_ids_for_selection(self):
        self.server.reply = {"object": "list", "data": [
            {"id": MODEL, "object": "model"}, {"id": "another-local-model", "object": "model"}
        ]}
        names = model.list_models(self.port)
        self.assertIsInstance(names, list)
        self.assertCountEqual(names, [MODEL, "another-local-model"])
        self.assertEqual(self.server.requests, [("GET", "/v1/models", None)])

    def test_responses_reuses_the_exact_id_and_starts_new_runs_without_it(self):
        self.server.reply = response()
        result, first_id = model.respond(MODEL, self.port, SYSTEM, STATE, timeout=3)
        self.assertEqual(result, CHOICE)
        self.assertEqual(first_id, "resp_AbC123_xyz")
        self.server.reply = response(id="resp_NextTurn")
        _, second_id = model.respond(MODEL, self.port, SYSTEM, dict(STATE, step=4),
                                     previous_id=first_id, timeout=3)
        self.assertEqual(second_id, "resp_NextTurn")
        self.server.reply = response(id="resp_DifferentRun")
        model.respond(MODEL, self.port, SYSTEM, dict(STATE, run_id="局乙"), timeout=3)
        first, second, fresh = self.server.requests
        for method, path, body in self.server.requests:
            self.assertEqual((method, path), ("POST", "/v1/responses"))
            self.assertEqual(body["model"], MODEL)
            self.assertEqual(body["instructions"], SYSTEM)
        self.assertNotIn("previous_response_id", first[2])
        self.assertEqual(second[2]["previous_response_id"], first_id)
        self.assertNotIn("previous_response_id", fresh[2])
        for request, expected in ((first, STATE), (second, dict(STATE, step=4)),
                                  (fresh, dict(STATE, run_id="局乙"))):
            current = request[2]["input"]
            if isinstance(current, list):
                current = current[-1]["content"]
            if isinstance(current, list):
                current = current[-1]["text"]
            self.assertEqual(json.loads(current), expected)

    def test_responses_rejects_unusable_session_state(self):
        no_id = response()
        del no_id["id"]
        for why, bad in [
            ("missing id", no_id),
            ("empty id", response(id="")),
            ("whitespace id", response(id="  ")),
            ("reused id", response(id="resp_LastGood")),
            ("error despite completed status", response(error={"message": "generation stopped"})),
            ("in progress", response(status="in_progress")),
            ("truncated", response(status="incomplete")),
            ("failed", response(status="failed")),
            ("wrong model", response(model=MODEL + "-other")),
        ]:
            with self.subTest(why=why):
                self.server.reply = bad
                with self.assertRaises(ValueError):
                    model.respond(MODEL, self.port, SYSTEM, STATE, previous_id="resp_LastGood", timeout=3)

    def test_responses_rejects_invalid_output(self):
        for why, bad in [
            ("invalid HTTP body", b"{"),
            ("no message", response(output=[])),
            ("invalid output collection", response(output=1)),
            ("ambiguous assistant replies", response(output=response()["output"] * 2)),
            ("not an assistant reply", response(output=[{
                "type": "message", "role": "user", "content": [{"type": "output_text", "text": "{}"}]
            }])),
            ("missing content", response(output=[{"type": "message", "role": "assistant"}])),
            ("wrong item type", response(output=[{
                "type": "reasoning", "role": "assistant", "content": [{"type": "output_text", "text": "{}"}]
            }])),
            ("refusal", response(output=[{
                "type": "message", "role": "assistant", "content": [{"type": "refusal", "text": "{}"}]
            }])),
            ("malformed JSON", response(output=[{
                "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": '{"id":'}]
            }])),
            ("array instead of object", response(output=[{
                "type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "[]"}]
            }])),
        ]:
            with self.subTest(why=why):
                self.server.reply = bad
                with self.assertRaises(ValueError):
                    model.respond(MODEL, self.port, SYSTEM, STATE, timeout=3)

    def test_chat_rejects_substituted_model_or_truncated_messages(self):
        message = {"role": "assistant", "content": json.dumps(CHOICE)}
        for name, finish in ((MODEL + "-other", "stop"), (MODEL, "length")):
            with self.subTest(model=name, finish=finish):
                self.server.reply = {"model": name, "choices": [{"message": message, "finish_reason": finish}]}
                with self.assertRaises(ValueError):
                    model.complete(MODEL, self.port, SYSTEM, STATE, timeout=3)

    def test_chat_keeps_history_order_then_sends_current_payload(self):
        history = [
            {"role": "user", "content": '{"step":1}'},
            {"role": "assistant", "content": '{"id":"R4"}'},
            {"role": "user", "content": '{"step":2}'},
            {"role": "assistant", "content": '{"id":"R3"}'},
        ]
        before = deepcopy(history)
        self.server.reply = {"model": MODEL, "choices": [{"message": {
            "role": "assistant", "content": json.dumps(CHOICE, ensure_ascii=False)
        }}]}
        result = model.complete(MODEL, self.port, SYSTEM, STATE, timeout=3, history=history)
        self.assertEqual(result, CHOICE)
        self.assertEqual(history, before)
        (method, path, body), = self.server.requests
        self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
        self.assertEqual(body["model"], MODEL)
        messages = body["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": SYSTEM})
        self.assertEqual(messages[1:-1], before)
        self.assertEqual(messages[-1]["role"], "user")
        self.assertEqual(json.loads(messages[-1]["content"]), STATE)


if __name__ == "__main__":
    unittest.main()

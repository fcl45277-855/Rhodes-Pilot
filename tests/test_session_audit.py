"""A complete local session audit from disposable receipts. No emulator or API."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest

from guide.audit import audit

HOST = "d" * 64
REDACT = "account-or-prompt-must-not-leak"


def write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


class SessionAudit(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.state = self.root / "blackflow/pilot_live/state/run_state.json"
        self.folder = self.root / "blackflow/desktop_app/userdata/sessions/start"
        self.logs = self.folder / "pilot/decisions.jsonl"
        self.run = "20261224-001212"
        self.binding = dict(run_id=self.run, id="a" * 32, model=None, port=None, mode="agent")
        self.seq = 0
        write(self.root / ".runtime/last.json", dict(session=str(self.folder), running=True))

    def save(self, turns, host=HOST, recent=None):
        write(self.state, dict(run_id=self.run, flags={
            "_model_session": dict(self.binding, turns=turns, host=host),
            "_decision_feedback_v1": dict(run_id=self.run, recent=recent or []),
        }))

    def request(self, turn, step, received=True, stamp=HOST, choice="A1", expires=None,
                preview=False, overrides=None, feedback=None):
        self.seq += 1
        folder = self.root / ".runtime/decisions" / f"{self.seq:032x}"
        session = dict(self.binding, turns=turn-1, turn=turn)
        session.update(overrides or {})
        write(folder / "request.json", dict(
            id=folder.name, session=session, step=step, run_id=session["run_id"],
            screen=dict(kind="cards", title=REDACT), task=REDACT, feedback=feedback or {},
            mode=session["mode"], expires=expires or time.time()+500, preview_only=preview))
        if received is not None:
            write(folder / "closed.json", dict(received=received))
            write(folder / "reply.json", dict(choice=choice, why=REDACT, cite=1))
            if stamp:
                (folder / "claimed").write_text(stamp, encoding="utf-8")
        return folder

    def log(self, step, ok=True, check=True, kind="act", model="A1"):
        self.logs.parent.mkdir(parents=True, exist_ok=True)
        with self.logs.open("a", encoding="utf-8") as out:
            print(json.dumps(dict(
                mode="live", dry_run=False, page=dict(kind="cards"), step=step,
                decision=dict(kind=kind, reason=f"模型 {model} · {REDACT}",
                              action=dict(kind="choose_card"), expect=dict(kinds=["cards"])),
                exec=dict(ok=ok, script=REDACT) if kind == "act" else None,
                verify_prev=dict(ok=check))), file=out)

    def test_missing_or_invalid_save(self):
        self.assertFalse(audit(self.root)["available"])
        write(self.state, dict(run_id=self.run, flags={}))
        self.assertFalse(audit(self.root)["available"])
        self.state.write_text("{", encoding="utf-8")
        self.assertFalse(audit(self.root)["available"])

    def test_live_request_is_not_a_missing_turn_or_a_completed_action(self):
        self.save(2)
        self.request(1, 5)
        self.request(2, 6)
        self.request(3, 7, received=None)
        self.request(2, 6, stamp="b"*64, overrides={"run_id": "other"})
        self.request(2, 6, stamp="b"*64, preview=True)
        self.log(5)
        self.log(6)
        result = audit(self.root)
        self.assertTrue(result["continuous"])
        self.assertTrue(result["same_host"])
        self.assertEqual(result["waiting"], [3])
        self.assertEqual(result["unconfirmed"], [2])
        self.assertEqual([r["status"] for r in result["rows"]], ["observed", "sent", "waiting"])
        self.assertEqual([r["executed"] for r in result["rows"]], [True, True, None])
        for secret in (HOST, REDACT, str(self.root), "other"):
            self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))

    def test_retries_and_stopped_or_uncertain_actions(self):
        self.save(4)
        self.request(1, 10, received=False)
        self.request(1, 11)
        self.request(2, 12)
        self.request(3, 13)
        self.request(4, 14, choice="STOP")
        self.request(5, 15, received=None, expires=time.time()-5)
        self.log(11, kind="stop")
        self.log(12, ok=False)
        self.log(13)
        self.log(14, check=False, kind="stop")
        result = audit(self.root)
        self.assertTrue(result["continuous"])
        self.assertEqual([r["status"] for r in result["rows"]],
                         ["rejected", "blocked", "command_failed", "verification_failed", "stopped", "expired"])
        self.assertEqual([r["executed"] for r in result["rows"]], [False, False, None, True, False, False])
        self.assertEqual(result["failed"], [1, 2, 3, 5])
        self.assertEqual(result["unconfirmed"], [2])

    def test_recover_older_resource_evidence_from_later_request(self):
        row = dict(step=1, model=dict(choice="A1"), page="cards", action="choose_card", status="matched")
        self.save(2, recent=[dict(row, step=2, status="mismatch")])
        self.request(1, 1)
        self.request(2, 2, feedback={"recent": [row]})
        self.log(1)
        self.log(2)
        result = audit(self.root)
        self.assertEqual([r["status"] for r in result["rows"]], ["verified", "verification_failed"])
        self.assertEqual(result["failed"], [2])

    def test_duplicate_missing_turn_wrong_session_and_host(self):
        self.save(3)
        self.request(1, 1)
        self.request(1, 2, stamp="b"*64)
        self.request(2, 3, overrides=dict(id="e"*32))
        self.request(3, 4, overrides=dict(mode="responses", model=REDACT))
        result = audit(self.root)
        self.assertFalse(result["continuous"])
        self.assertFalse(result["same_host"])
        self.assertEqual(set(result["issues"]),
                         {"duplicate_turn", "session_mismatch", "turn_gap", "host_mismatch", "model_mismatch"})
        self.assertNotIn(REDACT, json.dumps(result))

    def test_cannot_claim_same_host_when_no_signature_or_service_is_local(self):
        self.save(1, host=None)
        directory = self.request(1, 4, stamp=None)
        self.assertIsNone(audit(self.root)["same_host"])
        (directory / "claimed").write_text("corrupt", encoding="utf-8")
        self.assertIsNone(audit(self.root)["same_host"])
        self.binding.update(mode="responses", model="local/model", port=9999)
        self.save(1, host=None)
        result = audit(self.root)
        self.assertEqual(result["model"], "local/model")
        self.assertIsNone(result["same_host"])

    def test_wrong_session_log_and_ambiguous_entries_never_prove_success(self):
        self.save(1)
        self.request(1, 2)
        self.log(2)
        write(self.root / ".runtime/last.json", dict(session=str(self.folder), run_id="old"))
        self.assertIsNone(audit(self.root)["rows"][0]["executed"])
        write(self.root / ".runtime/last.json", dict(session=str(self.folder), run_id=self.run))
        self.log(2)
        self.assertIsNone(audit(self.root)["rows"][0]["executed"])

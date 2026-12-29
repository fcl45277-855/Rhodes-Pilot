"""Local handoff only. A directory event is a hint, not a decision."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import os
import unittest
from unittest.mock import Mock, call, patch

from guide import _handoff as handoff, decisions


class PublicationWait(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, RHODES_LLM_DIR=str(self.root), RHODES_LLM_STOP=""))

    def pretend_windows(self):
        self.first = Mock(return_value=42)
        self.wait = Mock(return_value=0)
        self.rearm = Mock(return_value=True)
        self.close = Mock()
        self.sleep = Mock()
        self.enterContext(patch.object(handoff, "time", SimpleNamespace(sleep=self.sleep)))
        self.enterContext(patch.object(handoff, "os", SimpleNamespace(name="nt", fspath=os.fspath)))
        self.enterContext(patch.object(handoff, "_windows",
                                      return_value=(self.first, self.wait, self.rearm, self.close, -1)))

    def test_nonblocking_read_and_invalid_directory(self):
        self.pretend_windows()
        self.assertFalse(decisions.pending()["waiting"])
        self.first.assert_not_called()
        self.first.return_value = -1
        with handoff.publication_wait(self.root) as pause:
            pause(.06, .018)
            pause(.005, .018)
        self.assertEqual(self.sleep.call_args_list, [call(.018), call(.005)])
        self.wait.assert_not_called()
        self.close.assert_not_called()

    def test_failed_rearm_falls_back_and_always_closes(self):
        self.pretend_windows()
        self.rearm.return_value = False
        with self.assertRaisesRegex(ValueError, "closed"):
            with handoff.publication_wait(self.root) as pause:
                pause(.060, .012)
                self.sleep.assert_not_called()
                pause(.060, .012)
                raise ValueError("closed")
        self.wait.assert_called_once_with(42, 60)
        self.sleep.assert_called_once_with(.012)
        self.close.assert_called_once_with(42)

    def test_spurious_rename_and_expired_request_do_not_bind(self):
        self.pretend_windows()
        ids = iter([None, "1"*32, "2"*32])
        def publish(handle, timeout):
            token = next(ids)
            if token:
                target = self.root / token
                target.mkdir()
                decisions.write(target / "request.json", dict(mode="agent", id=token,
                    expires=0 if token[0] == "1" else 1e15))
                decisions.write(self.root / "current.json", dict(id=token))
            return 0
        self.wait.side_effect = publish
        self.assertEqual(decisions.pending(2)["id"], "2"*32)
        self.assertEqual(self.rearm.call_count, 3)
        self.close.assert_called_once_with(42)

    def test_failed_notification_does_not_authorize_a_cancelled_request(self):
        self.pretend_windows()
        def cancel(handle, timeout):
            (self.root / "stop").touch()
            return 0xffffffff
        self.wait.side_effect = cancel
        with patch.dict(os.environ, RHODES_LLM_STOP=str(self.root/"stop")):
            self.assertFalse(decisions.pending(2)["waiting"])
        self.sleep.assert_called_once()
        self.close.assert_called_once_with(42)

    @unittest.skipUnless(os.name == "nt", "Windows change notification")
    def test_windows_observes_two_consecutive_atomic_publications(self):
        first, wait, rearm, close, invalid = handoff._windows()
        with patch.object(handoff, "_windows", return_value=(
                first, wait, Mock(wraps=rearm), close, invalid)) as api:
            with handoff.publication_wait(self.root) as pause:
                for i in (1,2):
                    decisions.write(self.root / "current.json", dict(id=str(i)))
                    pause(.5, .018)
                    self.assertEqual(api.return_value[2].call_count, i)

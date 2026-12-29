"""An offline review may describe STOP actions without permitting their execution."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from bfpilot import autoreplay as ar


class ReviewStop(unittest.TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[2] / "battle_plans/user_confirmed"
        self.sample = json.loads((path / "长刀寒夜_紧急_三层黑潭_20261227_094646.json").read_text("utf8"))

    def test_review_only(self):
        steps, errors = ar.steps_from_user_confirmed(self.sample, {}, review_only=True)
        self.assertFalse(errors)
        self.assertEqual(len(steps), 22)
        self.assertEqual([s.operator for s in steps if s.kind == "stop_skill"], ["维什戴尔"] * 2)
        self.assertTrue(ar.steps_from_user_confirmed(self.sample, {})[1])
        with patch.object(ar, "load_plan", return_value=({"user_confirmed": self.sample}, "")):
            replay, reason = ar.build_replay({"stage": "长刀寒夜"})
        self.assertIsNone(replay)
        self.assertIn("仅供学习", reason)

    def test_stop_requires_same_tile_and_frames(self):
        stop = next(s for s in self.sample["steps"] if s["type"] == "stop_skill")
        for key, value in (("tile", [3, 9]), ("frames", [34]), ("gestures", [])):
            with patch.dict(stop, {key: value}):
                self.assertTrue(ar.steps_from_user_confirmed(self.sample, {}, review_only=True)[1])

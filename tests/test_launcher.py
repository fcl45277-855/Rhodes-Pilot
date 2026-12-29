"""Foreground checks are simulated here. These tests never invoke adb."""
from contextlib import nullcontext
from unittest import TestCase
from unittest.mock import Mock, call, patch
import harness


OFFICIAL, BILIBILI = harness.GAME_PACKAGES
HOME = "app.launcher"


def active(package):
    return f"  topResumedActivity=ActivityRecord{{1234 u0 {package}/.Activity t1}}"


class Launcher(TestCase):
    def test_old_tasks_do_not_count_as_the_foreground(self):
        history = f"Hist #1: ActivityRecord{{43 u0 {OFFICIAL}/.Activity t1}}"
        with patch.object(harness, "_android", return_value=history):
            self.assertIsNone(harness.foreground("adb", "test"))
        for label in ("mResumedActivity:", "topResumedActivity=", "ResumedActivity:"):
            value = history + "\n" + active(BILIBILI).replace("topResumedActivity=", label)
            with patch.object(harness, "_android", return_value=value):
                self.assertEqual(harness.foreground("adb", "test"), BILIBILI)

    def test_reuse_running_game_without_starting_again(self):
        for p in harness.GAME_PACKAGES:
            with patch.object(harness, "_android", return_value=active(p)) as shell:
                self.assertEqual(harness.ensure_game("adb", "test", Mock()), p)
                shell.assert_called_once_with("adb", "test", "dumpsys", "activity", "activities")
            with patch.object(harness, "_android", return_value=active(p)) as shell, \
                    patch.object(harness, "device_lock", return_value=nullcontext()), patch("builtins.print"):
                self.assertEqual(harness.launch("adb", "test", p), 0)
                self.assertEqual(shell.call_count, 1)

    def test_launch_from_home_only_once_and_check_the_result(self):
        for p in harness.GAME_PACKAGES:
            responses = [active(HOME), HOME + "/.Home", "package:"+p, active(HOME),
                         "package:base.apk", "Starting...", active(HOME), active(p)]
            with patch.object(harness, "_android", side_effect=responses) as shell, patch.object(harness.time,"sleep"):
                self.assertEqual(harness.ensure_game("adb", "test", Mock()), p)
                launches = [c for c in shell.call_args_list if c.args[2] == "am"]
                self.assertEqual(launches, [call("adb", "test", "am", "start", "-a",
                    "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", "-p", p)])

    def test_other_app_ambiguous_game_or_changed_screen_never_launch(self):
        for script in (
                [active("other.app"), HOME+"/.Home"],
                ["", HOME+"/.Home"],
                [active(HOME), HOME+"/.Home", ""],
                [active(HOME), HOME+"/.Home", "package:"+OFFICIAL+"\npackage:"+BILIBILI],
                [active(HOME), HOME+"/.Home", "package:"+OFFICIAL, active("other.app")]):
            with patch.object(harness, "_android", side_effect=script) as shell:
                with self.assertRaises(RuntimeError):
                    harness.ensure_game("adb", "test", Mock())
                self.assertFalse(any(c.args[2]=="am" for c in shell.call_args_list))

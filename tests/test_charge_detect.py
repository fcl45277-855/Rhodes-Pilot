"""Two-stack instant skill. The READY mark can return almost immediately."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch, Mock
from recognition.scripts import arkbattle as battle


class ChargedSkill(unittest.TestCase):
    def test_wait_for_real_button_after_camera_shift(self):
        def panel(y):
            return dict(retreat=(612,204),name="卡达",skill=dict(xy=(849,y),state="ready"))
        frames = [panel(y) for y in (534,533,522,473,474)]
        with patch.object(battle,"unit_panel",side_effect=frames), patch("time.sleep"):
            p = battle._stable_skill_panel(SimpleNamespace(cap=lambda:None))
            self.assertEqual(p["skill"]["xy"],(849,474))

    def cast(self, signals, message):
        self.assertTrue(battle._stored_skill("褐果"))
        self.assertFalse(battle._stored_skill("卡达"))
        panel = dict(name="褐果",skill=dict(state="ready",ready=True,xy=(853,474)))
        e = SimpleNamespace(cap=lambda:object(),adb_tap=Mock(),dry=False)
        with patch.object(battle,"_stage_map",return_value=("急不可耐",{})), \
             patch.object(battle,"_select",return_value=(2,3,0,0,panel,"测试")), \
             patch.object(battle,"tile_xy",return_value=(493,386)), \
             patch.object(battle,"_cast_frame",side_effect=signals), \
             patch.object(battle,"unit_panel",return_value=None),patch("time.sleep"):
            if message:
                result = battle.skill(SimpleNamespace(e=e),["2,3"])
                self.assertIn(message,result)
            else:
                with self.assertRaisesRegex(battle.BattleFail,"未核实充能"):
                    battle.skill(SimpleNamespace(e=e),["2,3"])
        e.adb_tap.assert_called_once_with(839,406)

    def test_orange_flash_before_ready_returns(self):
        self.cast([None,"active",None],"橙色")

    def test_two_depleted_frames(self):
        self.cast([None,"spent","spent"],"连续两帧")

    def test_unconfirmed_does_not_recast(self):
        self.cast([None,"spent",None]+[None]*21,None)

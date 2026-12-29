"""Offline OCR and pilot-parser checks for the black pond's floor-wide effect."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from recognition.scripts import arkinfo as info

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]/"blackflow"/"pilot_live"), *sys.path]):
    from bfpilot import parse


CAVE = "未萌生的摇篮"
DISCO = "迪斯科狂热"
EFFECT = "我方干员技力需求降低，技能结束后向周围随机移动"
SCOPE = "区域内所有节点均受乌托邦影响，将产生效果："
FLAVOUR = "肢体将死去的语言紧紧搂在怀中。"


def word(t, x, y):
    return dict(t=t, x=x-9*len(t), y=y-10, w=18*len(t), h=20)


def title(name=DISCO, floor=CAVE):
    return [word(f"进入黑潭，触发了“{name}”", 629, 193), word(floor, 639, 590), word("诞生前的炼狱。", 638, 641)]


def hud(floor=CAVE):
    return [word("目标生命值", 214, 18), word("指挥等级", 389, 18), word(floor, 668, 17)]


def detail(floor=CAVE, name=DISCO, effect=EFFECT, scope=SCOPE):
    return hud(floor) + [word(f"“{name}”", 590, 120), word("5", 711, 128), word(scope, 622, 177),
                         word(effect, 647, 216), word(FLAVOUR, 563, 254)]


class DiscoCave(TestCase):
    def setUp(self):
        self.e = SimpleNamespace(frozen=True)
        self.learn = self.enterContext(patch.object(info, "utopia_icon_learn", return_value=False))
        self.cover = self.enterContext(patch.object(info, "utopia_cover_lines", return_value=[]))
        self.enterContext(patch.object(info, "rogue_map", return_value=dict(nodes=[])))
        self.enterContext(patch.object(info, "floor_fill"))
        self.enterContext(patch.object(info, "rogue_map_lines", return_value=[]))
        self.enterContext(patch.object(info, "floor_lines", return_value=[]))

    def test_intro_map_panel_map(self):
        intro = info.info_rogue_transition(self.e, None, title())[0]
        self.assertIn("实托邦 “迪斯科狂热”", intro)
        self.assertNotIn("数据里没有", intro)
        board = hud() + [word("行动力", 1154, 94), word("2", 1144, 138), word("紧急作战", 501, 344)]
        first = info.info_rogue_run(self.e, None, board)
        h = parse.parse_hud(first[0])
        self.assertEqual((h.utopia_kind, h.utopia_effect, h.utopia_unread), (DISCO, None, True))
        line = info.utopia_box_lines(self.e, None, detail(), CAVE)[0]
        box = parse.parse_utopia(line)
        self.assertEqual((box["kind"], box["effect"], box["stage"], box["policy"]), (DISCO, EFFECT, None, None))
        again = info.info_rogue_run(self.e, None, board)
        h = parse.parse_hud(again[0])
        self.assertEqual((h.utopia_kind, h.utopia_effect, h.utopia_unread), (DISCO, EFFECT, False))
        self.assertIn("区域内所有节点", again[0])
        self.assertNotIn("理想源", "".join(first + [line] + again))
        self.cover.assert_not_called()
        self.learn.assert_not_called()

    def test_detail_over_loot_with_no_cached_name(self):
        loot = detail() + [word("近卫招募券", 155, 352), word("直接离开", 440, 413), word("收下", 156, 542)]
        lines = info.info_rogue_run(self.e, None, loot)
        self.assertEqual(parse.parse_hud(lines[0]).utopia_kind, DISCO)
        self.assertEqual(parse.parse_utopia(lines[1])["effect"], EFFECT)
        self.assertIn("区域内所有节点", lines[1])
        self.assertIn("近卫招募券", "".join(lines))
        for wrong in (FLAVOUR, "理想源", "名字没认出", "种类未知"):
            self.assertNotIn(wrong, "".join(lines))

    def test_alternate_ocr_and_joined_flavour(self):
        words = detail(scope=SCOPE.replace("乌", "实"), effect=EFFECT.replace("，", ",") + FLAVOUR)[:-1]
        box = info.utopia_box(words)
        self.assertEqual((box["name"], box["scope"], box["effect"]), (DISCO, "黑潭全图", EFFECT.replace("，", ",")))

    def test_no_match_from_name_or_effect_alone_or_on_regular_floors(self):
        for words in (detail(floor="血色空脉"), detail(name="孤立石林"), detail(effect="获得希望"),
                      detail(scope="受实托邦影响的节点，将产生效果："),
                      detail() + [word("破坏区域内理想源节点后，将消除此实托邦的影响", 620, 318)]):
            self.assertNotEqual((info.utopia_box(words) or {}).get("name"), DISCO)
        self.assertNotEqual(info.utopia_box(detail(), "血色空脉")["name"], DISCO)
        self.assertIsNone(info._weather_name(DISCO))
        self.assertNotIn("实托邦 “迪斯科狂热”", info.info_rogue_transition(self.e, None, title(floor="血色空脉"))[0])

    def test_new_cave_resets_confirmed_effect(self):
        info.utopia_box_lines(self.e, None, detail(), CAVE)
        info.info_rogue_transition(self.e, None, title("换心联结"))
        self.assertNotIn(CAVE, info._weather_mem(self.e))
        board = hud() + [word("行动力", 1154, 94), word("3", 1144, 138)]
        self.assertNotIn(DISCO, "".join(info.info_rogue_run(self.e, None, board)))

    def test_normal_source_and_policy_remain(self):
        words = hud("血色空脉") + [word("改良“弥散虚雾”晚期", 590, 120), word("受实托邦影响的节点，将产生效果：", 600, 177),
                                    word("无法揭示已连通的节点信息", 556, 216),
                                    word("改良：途经受实托邦影响的节点时源石锭-2", 634, 252),
                                    word("破坏区域内理想源节点后，将消除此实托邦的影响", 679, 330)]
        line = info.utopia_box_lines(self.e, None, words, "血色空脉")[0]
        self.assertIn("理想源", line)
        self.assertNotIn("区域内所有节点", line)
        box = parse.parse_utopia(line)
        self.assertEqual((box["kind"], box["policy"], box["stage"], box["effect"]),
                         ("弥散虚雾", "改良", "晚期", "无法揭示已连通的节点信息"))

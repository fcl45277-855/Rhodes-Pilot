"""Regression for an automatic relic award layered over an event introduction."""
from pathlib import Path
import sqlite3
import sys
from unittest import TestCase
from unittest.mock import patch

from recognition.scripts import arkinfo

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "blackflow/pilot_live"), *sys.path]):
    from bfpilot.parse import parse_trivial
    from bfpilot.types import TrivialKind


def label(text, x, y, w=68, h=23):
    return dict(t=text, x=x-w//2, y=y-h//2, w=w, h=h, s=.99)


def overlay():
    # Step 1686. The word 收藏品 is absent and the card hides the end of the event title.
    return [label("彩虹瓮", 599, 271, 82, 33),
            label("每次敌人进入保护目标点时，使随机", 708, 318, 295),
            label("一名再部署中的单位当前再部署时间", 708, 341, 296),
            label("减为0", 586, 364, 53),
            label("它通常被萨米人放在彩虹落下的地方并", 711, 394, 301),
            label("无人商", 356, 467, 83, 33),
            label("你曾在", 347, 500, 63),
            label("盔甲", 341, 525, 54),
            label("友，", 334, 551, 40)]


class EventRelicOverlay(TestCase):
    def test_next_overlay_requires_a_bright_control_and_dim_story(self):
        import numpy as np
        words = [label("迷藏",586,271,56,31),
                 label("每次进入新区域时标记一个节点，探",709,319,297),
                 label("索该节点后获得一个较为稀有的随机",708,341,296),
                 label("自然物",588,364,57),
                 label("藏起一颗橡实，以便让方物都认得我们。",711,394,300),
                 *overlay()[5:],label("NEXT",648,546,76),label("条",917,524,14),
                 label("朋",985,525,26),label("一，木桶",969,551,65),label("果听到犬",944,576,79)]
        frame = np.full((720,1280),80,dtype=np.uint8)
        self.assertFalse(arkinfo._event_next_panel(words,frame))
        frame[542:549,625:665] = 220
        self.assertTrue(arkinfo._event_next_panel(words,frame))
        broken = [dict(w, x=-2, w=1290) if w["t"] == "NEXT" else w for w in words]
        self.assertFalse(arkinfo._event_next_panel(broken,frame))
        lines = arkinfo.info(None,frame,words,"unknown")
        self.assertEqual(parse_trivial(lines,{}).obtained, "迷藏")
        frame[520:529,912:920] = 255
        self.assertFalse(arkinfo._event_next_panel(words,frame))
        self.assertIsNone(arkinfo._event_relic_overlay(words,words[5]))
        words[2]["t"] += "1"
        self.assertIsNone(arkinfo._event_relic_overlay(words,words[5],next_panel=True))

    def test_story_fragment_needs_layout_and_full_static_effect(self):
        opt = label("有点可疑",755,367)
        lines = [label("见好就收",752,456),label("我",820,543,22)]
        story = label("它眯起眼睛，似乎看穿了你的想法，",474,540,650)
        words = [label("回滚文明",199,508,104,32),story,opt,*lines]
        self.assertEqual(arkinfo._event_effect_words(words,opt,lines),lines[:1])
        story["y"] += 20
        self.assertEqual(arkinfo._event_effect_words(words,opt,lines),lines)
        story["y"] -= 20
        for text in ("1", "消耗", "扣除1生命", "获得藏品"):
            lines[-1]["t"] = text
            self.assertEqual(arkinfo._event_effect_words(words,opt,lines),lines)

    def test_label_cache_obeys_updated_catalogue_and_ambiguity(self):
        names = frozenset({"先行一步"})
        self.assertEqual(arkinfo._fix_label("先行", names, 3), "先行一步")
        self.assertEqual(arkinfo._fix_label("先行", names | {"先行两步"}, 3), "先行")
        self.assertEqual(arkinfo._fix_label("先行", names, 1), "先行")
        self.assertEqual(arkinfo._fix_label("先行", set(), 3), "先行")
        self.assertEqual(arkinfo.fix_item("加工品"), "加工品")

    def test_1795_wrapped_percent_and_two_flavor_lines(self):
        raw = [label("绿叶菜罐头", 624, 271, 130),
               label("所有干员技能触发后1秒内攻击力+6", 706, 318, 294),
               label("0%", 577, 341, 34),
               label("很多卡特斯相信吃下这盒罐头，他们就", 710, 371, 302),
               label("会变得力大无穷。出色的广告效果，业", 711, 394, 304)] + overlay()[5:]
        lines = arkinfo.info(None, None, raw, "unknown")
        self.assertEqual(parse_trivial(lines, {}).obtained, "绿叶菜罐头")
        self.assertIn("+60%", lines[0])
        raw[2]["t"] = "%"
        self.assertIsNone(arkinfo._event_relic_overlay(raw, raw[5]))

    def test_1686_without_category_routes_to_existing_obtained_parser(self):
        for extra in ([], [label("当前装载的加工品已损毁", 1141, 103),
                           label("自动切换为徒步跋涉模式", 1141, 124)]):
            lines = arkinfo.info(None, None, extra + overlay(), "unknown")
            self.assertEqual(len(lines), 1)
            self.assertIn("减为0 |", lines[0])
            page = parse_trivial(lines, {})
            self.assertEqual((page.kind, page.obtained), (TrivialKind.OBTAINED, "彩虹瓮"))

    def test_another_exact_catalogue_card_can_match(self):
        card = [label("显圣吊坠", 608, 271, 96), label("所有我方远程单位的攻击力+15%", 696, 318, 272),
                label("信仰悬在你的心口上方十公分处", 692, 394, 264)]
        lines = arkinfo.info(None, None, card + overlay()[5:], "unknown")
        self.assertEqual(parse_trivial(lines, {}).obtained, "显圣吊坠")

    def test_1687_unobstructed_intro_is_not_a_reward(self):
        intro = [label("无人商店", 366, 466, 100, 29),
                 label("你曾在哥伦比亚见过这家商店，也喝过他家的源石虫啤酒。", 658, 500, 682)]
        self.assertTrue(arkinfo.info(None, None, intro, "unknown")[0].startswith("事件引子/结果页"))
        self.assertFalse(arkinfo._event_relic_overlay(overlay()[:5]+intro, intro[0]))

    def test_wrong_card_truncated_number_and_story_conflict_are_not_rewards(self):
        for index, text in [(0, "彩虹"), (0, "显圣吊坠"), (0, "先锋招募券"), (3, "减为"), (3, "减为9"),
                            (4, "另一段无关的说明"), (5, "未收录事件"), (6, "你不会")]:
            with self.subTest(text=text):
                words = overlay()
                words[index]["t"] = text
                self.assertIsNone(arkinfo._event_relic_overlay(words, words[5]))

    def test_options_shop_list_and_details_are_not_rewards(self):
        for text in ("收下", "选择", "直接离开", "详情", "查看", "×", "购买", "价格", "目标生命值", "收藏品列表"):
            with self.subTest(text=text):
                words = overlay() + [label(text, 640, 550)]
                self.assertIsNone(arkinfo._event_relic_overlay(words, words[5]))
        words = overlay() + [label("搬一个大桶", 935, 157), label("获得1件收藏品", 961, 212)]
        self.assertIsNone(arkinfo._event_relic_overlay(words, words[5]))
        details = overlay()[:5]
        self.assertFalse(any(ln.startswith("获得收藏品") for ln in arkinfo.info(None, None, details, "unknown")))

    def test_unavailable_relic_database_cannot_certify_an_award(self):
        words = overlay()
        with patch.object(sqlite3, "connect", side_effect=sqlite3.OperationalError):
            self.assertIsNone(arkinfo._event_relic_overlay(words, words[5]))

import unittest
from unittest.mock import patch
from types import SimpleNamespace

from recognition.scripts import arkinfo


class FormationColumns(unittest.TestCase):
    def test_one_missing_name_uses_only_its_own_level_row(self):
        rows = [("编队上限",74,684), ("4/8",193,685), ("80",96,211), ("机械师",273,214),
                ("60",96,335), ("卡达",267,339), ("60",96,459), ("90",96,582), ("维什戴尔",283,586)]
        words = [dict(t=n, x=x-8, y=y-6, w=16, h=12) for n,x,y in rows]
        names = {"机械师", "卡达", "褐果", "维什戴尔"}
        hit = dict(t="褐果", x=258, y=452, w=39, h=22, s=.999)
        with patch.object(arkinfo, "oper_names", return_value=names), \
             patch.object(arkinfo, "oper_names_real", return_value=names), \
             patch.object(arkinfo, "squad_plus_slots", return_value=[]):
            for hits in ([hit], [dict(hit,s=.84)], [dict(hit,t="卡达")], [dict(hit,t="褐杲")],
                         [dict(hit,y=335)], [hit,hit], []):
                calls = []
                e = SimpleNamespace(ocr=lambda frame,roi: calls.append(roi) or hits)
                line = arkinfo.info_formation(e, None, words)[0]
                self.assertEqual(calls, [(211,440,195,43)])
                self.assertEqual(line.count("@"), 4 if hits == [hit] else 3)
                self.assertEqual("褐果 Lv60@277,463" in line, hits == [hit])
            calls.clear()
            arkinfo.info_formation(e, None, words + [hit])
            arkinfo.info_formation(e, None, [w for w in words if w["y"] != 453])
            self.assertEqual(calls, [])

    def test_clipped_alter_name_keeps_distinctive_suffix(self):
        rows = [("编队上限",73,683), ("1/13",204,684), ("临时招募",1108,490), ("80",925,581)]
        names = {"初雪", "圣聆初雪", "惊蛰", "司霆惊蛰"}
        for raw, expected, extra in (("聆初雪", "圣聆初雪", set()), ("初雪", "初雪", set()),
                                     ("圣聆初雪", "圣聆初雪", set()), ("霆惊蛰", "司霆惊蛰", set()),
                                     ("聆初雪", "聆初雪", {"别聆初雪"})):
            words = [dict(t=name, x=x-8, y=y-6, w=16, h=12)
                     for name,x,y in rows + [(raw,1128,586)]]
            with self.subTest(raw=raw, extra=extra), \
                 patch.object(arkinfo, "oper_names", return_value=names | extra), \
                 patch.object(arkinfo, "oper_names_real", return_value=names | extra), \
                 patch.object(arkinfo, "squad_plus_slots", return_value=[]):
                line = arkinfo.info_formation(SimpleNamespace(frozen=True), None, words)[0]
                self.assertEqual(line, f"肉鸽编队 1/13: {expected}(临时) Lv80@1128,586")

    def test_hire_badges_belong_to_the_card_on_their_right(self):
        badges = [dict(t=f"已有{n}名同类干员", x=cx-65, y=cy-9, w=130, h=18)
                  for n,cx,cy in ((4,581,136),(2,965,136),(2,582,287),(1,966,286))]
        self.assertEqual(arkinfo._hire_class_note(badges, 834, 180), "已有4名同类干员")
        self.assertEqual(arkinfo._hire_class_note(badges, 1220, 180), "已有2名同类干员")
        self.assertEqual(arkinfo._hire_class_note(badges, 1220, 331), "已有1名同类干员")
        self.assertEqual(arkinfo._hire_class_note(badges[1:], 834, 180), "")

    def test_rogue_three_columns_and_lowest_middle_slot(self):
        rows = [("编队上限",73,683), ("5/13",204,684), ("开始行动",1076,667),
                ("卡达",279,215), ("60",97,211), ("凯尔希·思衡托",715,643),
                ("诺威尔",1113,216), ("临时招募",1109,243), ("极境",1105,339),
                ("司霆惊蛰",1123,462), ("仪",937,258), ("90",497,641)]
        words = [dict(t=name, x=x-8, y=y-6, w=16, h=12) for name,x,y in rows]
        names = {"卡达","凯尔希·思衡托","诺威尔","极境","司霆惊蛰"}
        with patch.object(arkinfo, "oper_names", return_value=names), \
             patch.object(arkinfo, "squad_plus_slots", return_value=[]):
            line = arkinfo.info_formation(SimpleNamespace(frozen=True), None, words)[0]
        self.assertEqual(line.count("@"), 5)
        for name in names:
            self.assertIn(name, line)
        self.assertIn("极境(临时)", line)
        self.assertIn("凯尔希·思衡托 Lv90", line)
        self.assertNotIn("开始行动", line)

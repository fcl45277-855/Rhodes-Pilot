"""The background shop's 当前余额 and 售罄 sit on the first parts-box row."""
from unittest import TestCase
from unittest.mock import patch

from recognition.scripts import arkinfo


def word(text, x, y, w=68, h=21):
    return dict(t=text, x=x-w//2, y=y-h//2, w=w, h=h)


class ShopBehindBox(TestCase):
    names = ["报废假肢", "紧急逃生座椅", "回声玉米", "回声玉米", "涂装黎博利", "涂装佩洛"]

    def read(self, extra):
        words = [word("零件箱容量", 130, 397), word("6/11", 221, 394)]
        for i, name in enumerate(self.names):
            x, y = (428, 859)[i//3], (268, 430, 591)[i%3]
            words.extend([word(name, x, y), word(arkinfo.part_info(name)["usage"], x+195, y-70)])
        with patch.object(arkinfo, "_part_digits", return_value=""), patch.object(arkinfo, "_learn_icons"):
            return arkinfo.rogue_parts_page(None, None, extra+words)

    def test_1708_balance_does_not_gain_a_move_from_the_adjacent_card(self):
        page = self.read([word("当前余额", 545, 281, 87, 28)])
        self.assertEqual((page["have"], page["cap"]), (6, 11))
        self.assertEqual([it["name"] for it in page["items"]], self.names)
        self.assertNotIn("当前余额", " ".join(arkinfo.parts_summary_lines(page["items"])))

    def test_also_excludes_sold_stamp_before_matching_by_description(self):
        labels = [word("当前余额", 545, 281, 87, 28), word("售罄", 918, 273, 53, 31)]
        self.assertEqual(self.read(labels), self.read([]))

    def test_shop_controls_and_known_nonpart_goods_do_not_hide_real_parts(self):
        for label in (*arkinfo.SHOP_SKIP, "前瞻性投资系统", "当前余额：839", "狙击招募券", "黄金平原", "作战"):
            with self.subTest(label=label):
                self.assertTrue(arkinfo._box_background_label(label))
        for name in arkinfo.parts_data()["parts"]:
            with self.subTest(name=name):
                self.assertFalse(arkinfo._box_background_label(name))

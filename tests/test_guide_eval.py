"""End-to-end guide evaluation against the shipped corpus, without MuMu or an LLM.

Run from the repository root with
python -B -X utf8 -m unittest discover -s tests -p test_guide_eval.py -v
"""
from contextlib import closing
from functools import lru_cache
import json
from pathlib import Path
import re
import sqlite3
import unittest

from guide.advice import ask

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=32)
def lines(path):
    return path.read_text(encoding="utf-8-sig").splitlines()


def reading(result):
    return " ".join(result[key] for key in ("title", "answer", "reason"))


class GuideEvaluation(unittest.TestCase):
    def test_named_dlc1_sources_precede_generic_tips(self):
        for question, bv, expected in (
            ("伯爵怎么用先行一步", "BV1iVxw6aEgX", "留住强卡"),
            ("BV1iVxw6aEgX 白模坎诺特", "BV1iVxw6aEgX", "50"),
            ("天离beta 二层移动 标准引擎 报废假肢", "BV1fhSczyECc", "重弹簧"),
            ("天离二层追猎", "BV1fhSczyECc", "追猎"),
        ):
            with self.subTest(question=question):
                result = ask(question)
                ref = result["sources"][0]
                self.check_source(ref)
                self.assertIn(bv, ref["path"])
                self.assertIn(expected, result["answer"])
        compared = ask("天离和伯爵怎么看二层追猎")
        for i, bv in enumerate(("BV1iVxw6aEgX", "BV1fhSczyECc")):
            self.check_source(compared["sources"][i])
            self.assertIn(bv, compared["sources"][i]["path"])
            self.assertIn(f"[{i+1}]", compared["answer"])

    def check_source(self, source):
        """Resolve the citation independently, including database rows and clipped excerpts."""
        path = (ROOT / source["path"]).resolve()
        self.assertTrue(path.is_relative_to(ROOT) and path.is_file(), path)
        first, last = source["first"], source["last"]
        if path.suffix == ".db":
            self.assertEqual((first, last), (0, 0))
            table, key = source["section"].split()[-1].split("/", 1)
            queries = {
                "rc_relics": "SELECT name,usage_plain FROM rc_relics WHERE id=?",
                "rc_squads": "SELECT name,usage_plain FROM rc_squads WHERE id=?",
                "rc_scrap": "SELECT name,desc_plain FROM rc_scrap WHERE id=?",
            }
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                row = conn.execute(queries[table], (key,)).fetchone()
            self.assertIsNotNone(row, source["section"])
            original = "　".join(row)
        else:
            text = lines(path)
            self.assertTrue(1 <= first <= last <= len(text), (path, first, last))
            original = "\n".join(text[first - 1:last])
        excerpt = source["excerpt"].strip("…").strip()
        self.assertTrue(excerpt)
        self.assertIn(excerpt, original, (path, first, last))

    def query(self, question, **context):
        result = ask(question, **context)
        refs = result["sources"]
        self.assertTrue(refs, question)
        cited = [int(i) for i in re.findall(r"\[(\d+)\]", reading(result))]
        if result["status"] in ("fact", "advice"):
            self.assertTrue(cited, question)
        self.assertTrue(all(1 <= i <= len(refs) for i in cited), (question, cited))
        # Compare the evidence the agent sees with what the local answer actually cited.
        packet = json.loads(result["prompt"][result["prompt"].index("\n{") + 1:])
        self.assertEqual(packet["question"], question)
        for key, value in context.items():
            self.assertEqual(packet["situation"][key], value)
        self.assertEqual(len(packet["evidence"]), len(refs))
        for i, (ref, item) in enumerate(zip(refs, packet["evidence"]), 1):
            self.check_source(ref)
            self.assertEqual(item["id"], i)
            self.assertEqual(item["passage"], ref["excerpt"])
            self.assertEqual(item["section"], ref["section"])
            self.assertEqual(item["type"], ref["kind"])
            link = ref["path"]
            if ref["first"]:
                link += f'#L{ref["first"]}-L{ref["last"]}'
            self.assertEqual(item["source"], link)
        return result

    def test_same_shop_question_different_squads(self):
        q = "一层离店必须留 20 锭吗？"
        options = dict(floor=1, ending="I", cash=22, price=12)
        civ = self.query(q, squad="文明开化分队", **options)
        trade = self.query(q, squad="多边贸易分队", **options)
        self.assertNotEqual(civ["answer"], trade["answer"])
        self.assertRegex(reading(civ), r"10\s*锭")
        self.assertRegex(reading(civ), r"跳过|不买|别买|不够|低于")
        self.assertIn("鳍", reading(trade))
        self.assertRegex(reading(trade), r"10\s*锭")
        self.assertTrue(any("多边贸易" in s["path"] for s in trade["sources"]))
        self.assertTrue(any("policy_shop.py" in s["path"] for s in civ["sources"]))

    def test_video_sources(self):
        for q, video in (("野人队1层诡异行商要留多少锭？", "BV1xhHu6bEy3"),
                         ("4节点洞里小8界如何用？", "BV1VA8a6xE93")):
            with self.subTest(question=q):
                refs = self.query(q)["sources"]
                self.assertTrue(any(video in r["path"] and video in r.get("video", "")
                                    for r in refs), f"Missing video link for {video}")

    def test_growth_cannot_spend_more_than_current_cash(self):
        for cash, moves, gained in ((2, 5, 6), (9, 4, 12), (0, 4, 0)):
            with self.subTest(cash=cash, moves=moves):
                result = self.query("生逝这条路线一共涨多少估价？", cash=cash, moves=moves)
                self.assertRegex(result["reason"], rf"估价[^\d]{{0,8}}{gained}(?!\d)")

    def test_player_spellings_and_aliases(self):
        for question, concepts in [
            ("术师券能直接抓墨菲斯吗？", ("莫菲丝",)),
            ("五星医疗诺维尔几层招？", ("诺威尔", "塔露拉", "任何体系", "三层起")),
            ("塔鲁拉和东河什么时候抓？", ("塔露拉", "冻河", "一、二层", "三层起", "无需精二主力", "顺路")),
            ("只有卡达要买术师电讯吗？", ("六星", "特殊五星", "诺威尔", "跳过断杖")),
            ("诺为尔能不能优先拿医疗电讯？", ("诺威尔", "医者-新典训", "优先", "任何体系")),
            ("多个临时招募怎么选？", ("0 希望", "三层起", "冻河", "诺威尔")),
            ("多边贸易什么时候该卖最后一根板滕？", ("板藤", "估价")),
            ("未涉足之树能派走唯一的6星吗？", ("六星", "战斗")),
        ]:
            with self.subTest(question=question):
                result = self.query(question)
                for term in concepts:
                    self.assertIn(term, reading(result))

    def test_non_template_retrieval_at_three(self):
        # A document title alone isn't sufficient evidence. Require the salient
        # facts or mechanics together in one of the first three passages.
        for question, concepts in [
            ("三结局怎么解锁畸症？", (r"一结局", r"先行一步|树的源头")),
            ("灌水贤者 洁开 第一手放哪？", (r"灌水贤者", r"洁|安洁莉娜", r"\d[,，]\s*\d")),
            ("安全的角落，扩容还是加行动力？", (r"零件箱|扩容", r"行动力|加火")),
            ("是托邦有哪几种效果？", (r"实托邦", r"途经|经过", r"护盾|生命|锭")),
            ("无主地 开局怎么站位", (r"无主地", r"高台|走廊|部署|站位")),
        ]:
            with self.subTest(question=question):
                refs = self.query(question)["sources"][:3]
                self.assertTrue(any(all(re.search(pattern, s["excerpt"]) for pattern in concepts)
                                    for s in refs), [s["title"] for s in refs])

    def test_numeric_item_facts(self):
        for question, effect in [
            ("锈蚀的铁锤有什么效果？", r"50%"),
            ("报废假肢可以斜着走吗？", r"相邻\s*8\s*格"),
            ("怦然信标对生命有什么影响？", r"20%.*40%"),
        ]:
            with self.subTest(question=question):
                result = self.query(question)
                self.assertRegex(result["answer"], effect)
                self.assertTrue(any(r["path"].endswith(".db") for r in result["sources"]))

    def test_out_of_scope_without_fabricated_citations(self):
        for q in ("明天上海的天气怎么样", "梨花星球的引力常数是多少", "如何去月球买火箭发动机"):
            with self.subTest(question=q):
                result = ask(q)
                self.assertEqual(result["status"], "insufficient")
                self.assertFalse(result["sources"])
                self.assertNotRegex(reading(result), r"\[\d+\]")


if __name__ == "__main__":
    unittest.main()

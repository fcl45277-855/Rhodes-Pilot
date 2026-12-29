"""The guide picker sees observed conditions only. No projected choices or prices."""
from collections import Counter
from unittest import TestCase
from unittest.mock import patch

from guide import video_rules as vr
from guide.advice import named_dlc1_note


class ScopedVideo(TestCase):
    def matches(self, page="map", task="整层路线", floor=1, choices=None, board=None,
                inventory=None, squad="文明开化分队", **goals):
        return vr.relevant("test", goals={"ending":"I","squad":squad,"difficulty":13, **goals},
            floor=floor, board=board, page=page if isinstance(page,dict) else dict(kind=page),
            task=task, choices=[dict(label="走")] if choices is None else choices,
            inventory=inventory or {})

    def test_all_registered_rows_have_real_fields_and_seek_targets(self):
        rows = vr.passages("test")
        sizes = Counter(p.file.split("_")[0] for p in rows)
        for video,count in [("BV1zVse6ZE4Z",77),("BV1xhHu6bEy3",32),
                            ("BV1iVxw6aEgX",29),("BV1nHYc6XEFF",46), ("BV1VA8a6xE93",102)]:
            self.assertGreaterEqual(sizes[video],count)
        self.assertEqual({p.part for p in rows if p.file.startswith("BV1nHYc6XEFF")}, {1,2,3})
        for p in rows:
            hit = p.reference()
            self.assertTrue(hit["video"].endswith(f"/?p={p.part}&t={p.seconds}"))
            self.assertEqual(hit["first"], p.line)
            self.assertEqual(hit["excerpt"], p.text)
            self.assertEqual(p.seconds % 60,int(p.stamp[-2:]))

    def test_each_guide_can_surface_in_a_matching_turn_without_hiding_other_sources(self):
        # Probe all authors together under the real citation limit. Eligibility
        # alone is insufficient if a row always loses to the first general tip.
        pages = {"路线":"map", "追猎":"map", "绿店":"shop", "黄店":"shop", "开局":"cards",
                 "支援":"cards", "选物":"loot_pick", "事件":"event", "结局":"event", "丢弃":"parts_box",
                 "换物":"exchange", "招募":"recruit", "先行":"forward_step"}
        def matches(row):
            for moment in sorted(row.moments):
                for word in (row.triggers or ("",)):
                    for floor in row.floors:
                        label = word.replace("未知诡秘","未知的诡秘").replace("未知凶戾","未知的凶戾")
                        b = dict(nodes=[dict(kind=label)], template_fit="吻合", template=row.layout, visited_order=[],
                                 hunt_review=moment=="追猎")
                        screen = dict(kind=pages[moment], payload=dict(title=label,step=moment,
                                      kind="strange" if moment == "绿店" else "secret"))
                        rows = self.matches(screen, moment, floor, [dict(label=label)], b,
                                            {"relics":[{"name":"谒日之祈"}]},
                                            squad=(row.squad or "地质调查")+"分队",
                                            ending=row.ending or "I", difficulty=row.difficulty or 13)
                        if any(x["path"].endswith(row.file) and x["first"] == row.line for x in rows):
                            return True
            return False
        unreachable = [p.file[:12]+" "+p.stamp for p in vr.passages("test") if not matches(p)]
        self.assertEqual(unreachable, [])

    def test_locational_advice_requires_the_matching_layout(self):
        b = dict(nodes=[dict(kind="未知的诡秘")], template_fit="吻合", visited_order=[])
        for label, template in vr.LAYOUTS.items():
            floor = int(template.split("-")[1])
            with self.subTest(layout=template):
                hits = self.matches(board=dict(b,template=template), floor=floor)
                self.assertEqual([s for s in vr.LAYOUTS if any(s in row["title"] for row in hits)], [label])
                for other in (b, dict(b,template=template,issues=["看不清"]),
                              dict(b,template=template,template_fit="基本吻合")):
                    self.assertFalse(any(s in row["title"] for s in vr.LAYOUTS
                                         for row in self.matches(board=other, floor=floor)))

    def test_first_shop_has_both_views_when_actual_pair_offered(self):
        refs = self.matches(dict(kind="shop",payload=dict(kind="strange",name="诡意行商")),
                            task="购买",choices=[dict(label="迷藏"),dict(label="失落之钥")])
        both = [q for q in refs if "迷藏" in q["excerpt"] and "钥" in q["excerpt"]]
        self.assertEqual({"凉笙づ","金乌"}, {q["title"].split(" · ")[0] for q in both})
        self.assertLessEqual(len(refs), 4)

    def test_unseen_targets_are_not_a_trigger(self):
        row = next(p for p in vr.passages("test") if p.stamp == "03:53" and p.file.startswith("BV1xh"))
        with patch.object(vr, "passages", return_value=(row,)):
            b = {"nodes":[{"kind":"未知的凶戾"}], "forecast":{"cells":[{"possible":["居民据点"]}]}}
            self.assertFalse(self.matches(floor=2,board=b))
            self.assertFalse(self.matches(floor=2,board=dict(b,nodes=[dict(kind="居民据点",visited=True)])))
            self.assertTrue(self.matches(floor=2,board=dict(b,residents=[[2,4]])))
            self.assertFalse(self.matches(floor=2,board=dict(b,residents=[[2,4]]),squad="地质调查分队"))
            self.assertFalse(self.matches(floor=2,board=dict(b,residents=[[2,4]]),task="确认"))

    def test_screen_limits_citations_and_rejects_a_wrong_goal(self):
        self.assertFalse(self.matches(choices=[],board={"nodes":[]}))
        self.assertFalse(self.matches("event","二次确认",choices=[{"kind":"event_confirm"}]))
        for row in vr.passages("test"):
            if not row.difficulty and not row.ending:
                continue
            with patch.object(vr,"passages",return_value=(row,)):
                test = self.matches(board=dict(nodes=[dict(kind=x) for x in row.triggers]),
                                    floor=row.floors.start, difficulty=1, ending="I")
                self.assertFalse(test)

    def test_trade_video_matches_choices_alongside_inventory_and_other_guides(self):
        for floor, page, labels, held, stamp in [
            (1, "loot_pick", "重弹簧 涂装阿戈尔", "标准引擎", "07:35"),
            (2, "loot_pick", "报废轮子 白模狗", "老妈妈的融雪", "27:10"),
            (2, "shop", "雾滚草 霜晶树 刷新", "多生苔藓", "27:54"),
            (2, "shop", "白模鸟 白模狗 白模鱼 涂装阿戈尔", "老妈妈的融雪", "12:07"),
            (2, "exchange", "薄行囊 失落之钥 囊中骨 林中小手", "涂装阿戈尔", "13:36"),
        ]:
            with self.subTest(labels=labels):
                screen = dict(kind=page, payload=dict(kind="secret",name="秘境行商") if page=="shop" else {})
                rows = self.matches(screen,"选物",floor,[dict(label=k) for k in labels.split()],
                                    inventory=dict(parts=[dict(name=held)]),squad="多边贸易分队")
                self.assertTrue(any("BV1VA8" in r["path"] and r["title"].endswith(stamp) for r in rows))
                self.assertLessEqual(len(rows),4)
                if "佩洛" not in labels:
                    self.assertFalse(any(r["title"].endswith("28:25") for r in rows))

    def test_event_names_and_entry_evidence_are_page_scoped(self):
        for title, floor, stamp in [("无人商店",1,"05:04"),("原始娱乐",3,"31:08"),
                                    ("掠夺成性",4,"31:08"),("未涉足之树",2,"24:51"),
                                    ("溯源",4,"31:42"),("沉寂之屋",2,"04:22")]:
            with self.subTest(title=title):
                screen = dict(kind="event",payload=dict(title=title))
                rows = self.matches(screen,"不期而遇",floor,[dict(kind="event_option",target="查看")],
                                    squad="地质调查分队")
                self.assertTrue(any("BV1VA8" in r["path"] and r["title"].endswith(stamp) for r in rows))
                self.assertFalse(self.matches(screen,"确认",floor,[dict(kind="event_confirm")]))
        start = dict(nodes=[dict(kind="未知的凶戾")],residents=[[2,2]],visited_order=[])
        def opening(b):
            return any("入层" in row["title"] for row in self.matches(floor=2,board=b))
        self.assertTrue(opening(start))
        self.assertFalse(opening(dict(start,visited_order=[[2,1]])))
        self.assertFalse(opening(dict(start,settlements=[[3,2]])))
        self.assertFalse(opening(dict(start,residents=[])))

    def test_two_guides_by_same_author_choose_by_video_then_query_then_squad(self):
        for q, squad, video, sec in [
            ("凉笙 多边贸易 一层弹簧", "文明开化分队","BV1VA8a6xE93",455),
            ("凉笙 商店队 重进商店能再拿八锭吗","地质调查分队","BV1VA8a6xE93",29),
            ("凉笙二层黄店雾滚草和霜晶树","多边贸易分队","BV1VA8a6xE93",1674),
            ("凉笙 均藏200 消耗螺旋 小八界",None,"BV1VA8a6xE93",1812),
            ("BV1VA8a6xE93 失落之钥 薄行囊", "文明开化分队","BV1VA8a6xE93",816),
            ("凉笙 文明开化 迷藏失落之钥","多边贸易分队","BV1zVse6ZE4Z",1278),
            ("凉笙 BV1zVse6ZE4Z 迷藏失落之钥","多边贸易分队","BV1zVse6ZE4Z",1278),
        ]:
            with self.subTest(q=q):
                hit = named_dlc1_note(q, "test", squad=squad)[-1][0]
                self.assertTrue(hit["video"].endswith(f"/{video}/?p=1&t={sec}"), hit["video"])

    def test_short_questions_require_matching_floor_phase_and_clip(self):
        for question, video, part, seconds in [
            ("金乌 二层 黄店", "BV1xhHu6bEy3", 1, 267),
            ("金乌2层选路", "BV1xhHu6bEy3", 1, 207),
            ("金乌二楼怎么走", "BV1xhHu6bEy3", 1, 207),
            ("金乌三层黄店", "BV1xhHu6bEy3", 1, 360),
            ("伯爵 文明开化 二层追猎", "BV1iVxw6aEgX", 1, 160),
            ("awsdf9 涂装阿戈尔", "BV1nHYc6XEFF", 3, 159),
            ("凉笙多边贸易二层黄店", "BV1VA8a6xE93", 1, 592),
            ("凉笙多边贸易 二层找黄店", "BV1VA8a6xE93", 1, 1077),
            ("凉笙多边贸易二层黄店怎么找", "BV1VA8a6xE93", 1, 1077),
        ]:
            with self.subTest(question=question):
                hit = named_dlc1_note(question, "test")[-1][0]
                self.assertTrue(hit["video"].endswith(f"/{video}/?p={part}&t={seconds}"), hit)
                self.assertNotIn("|", hit["excerpt"])

    def test_buying_and_finding_a_shop_are_distinct(self):
        for suffix in ("的购买顺序", "怎么买", "先买什么"):
            with self.subTest(suffix=suffix):
                answer = named_dlc1_note("凉笙多边贸易二层黄店" + suffix, "test")
                self.assertIn("先培育", answer[1])
                later = named_dlc1_note("凉笙多边贸易四层黄店" + suffix, "test")
                self.assertNotIn("二层黄店购买顺序", later[1])
                self.assertIn("霜晶树", later[1])

    def test_direct_answers_include_the_matching_clip(self):
        for query, video in [("凉笙迷藏失落之钥","BV1zVse6ZE4Z"),("awsdf9 涂装阿戈尔","BV1nHYc6XEFF")]:
            answer = named_dlc1_note(query.lower(), revision="test")
            hit = answer[-1][0]
            self.assertIn(video, hit["video"])
            self.assertNotIn("|",hit["excerpt"])

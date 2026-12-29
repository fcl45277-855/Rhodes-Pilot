"""The second F4 quote after using a stored guard ticket."""
from unittest import TestCase

from bfpilot import route_goods, route_review


def box():
    contents = [("回声玉米",7), ("回声玉米",7), ("多生苔藓",6), ("枯苔藓球",2),
                ("枯苔藓球",2), ("血橙",28)]
    parts = [dict(name=n, value=v, category="自然物") for n,v in contents]
    parts.extend(dict(name=n, value=1, category="加工品", uses_left=1)
                 for n in ("一次性喷气背包", "紧急逃生座椅"))
    parts.extend(dict(name=n, value=1, category="概念体") for n in ("涂装黎博利", "涂装佩洛"))
    return dict(parts=parts, run=dict(ingots=17, appraisal=56,
                part_price_check=dict(box_verified=True, balanced=True, total=56)),
                counts=dict(parts=dict(current=True,total=10,identified=10)))


class RouteGoods(TestCase):
    def test_shop_price_only_counts_growth_through_arrival(self):
        nodes = [dict(cell=[x,0],label=k,kind=k) for x,k in enumerate(
                 ("“居民”据点","诡意行商","紧急作战","羽瞰点","秘境行商"),1)]
        legs = [dict(mode="walk",dst=n["cell"],path=[n["cell"]],label=n["kind"],ap=1,purpose="visit")
                for n in nodes]
        route = dict(id="R1",legs=legs,end="hunt",ap_left=0)
        def review(inv):
            return route_review.compare(dict(nodes=nodes,player=[0,0],ap=5),[route],inv)["routes"][0]
        current = review(box())
        self.assertIn("到店预计估价54锭",str(current["steps"][1]))
        self.assertEqual(str(current["steps"]).count("到店预计估价"),1)
        self.assertEqual(current["economy"]["direct"],{"appraisal":6})
        inv = box()
        inv["parts"][3]["name"] = "浪花"
        self.assertNotIn("到店预计估价",str(review(inv)["steps"]))
        inv["parts"][3]["name"] = "生逝"
        self.assertNotIn("到店预计估价",str(review(inv)["steps"]))
        for i, leg in enumerate(legs):
            leg["growth"] = dict(appraisal_gain=3,spent=1,policy_toll=0,cash_before=17-i,cash_after=16-i)
        self.assertIn("到店预计估价60锭",str(review(inv)["steps"][1]))

    def test_current_quotes_do_not_turn_into_money(self):
        inventory = box()
        summary = route_goods.overview(inventory)
        self.assertEqual(summary["quoted"], 52)
        self.assertEqual(summary["per_trigger"], {"招募一名干员":6, "收下一件零件":1, "进入非战斗节点":2})
        self.assertEqual(inventory["run"]["ingots"],17)
        for change in ({"stale":True}, {"value":None}, {"value":10}, {"category":"?"}):
            inv = box()
            inv["parts"][0].update(change)
            self.assertNotIn("quoted",route_goods.overview(inv))

    def test_natural_options_do_not_presume_an_event_outcome(self):
        kinds = ["失与得", "不期而遇", "羽瞰点", "秘境行商", "诡意行商"]
        nodes = [dict(cell=[x,0],label=k,kind=k) for x,k in enumerate(kinds,1)]
        legs = [dict(mode="walk",dst=n["cell"],path=[n["cell"]],label=n["kind"],ap=1,purpose="visit")
                for n in nodes]
        inv = dict(parts=[dict(category="自然物",name=n) for n in
                         ("薄葬草","笼控器","雾滚草","种子","无缘果","板藤","板藤","回声玉米")])
        route = dict(id="R1",legs=legs,end="hunt",ap_left=0)
        data = route_review.compare(dict(nodes=nodes,player=[0,0],ap=5),[route],inv)
        self.assertEqual(data["goods"]["per_trigger"]["收下一件零件"],8)
        r = data["routes"][0]
        for step, name in zip(r["steps"], ("薄葬草","笼控器","雾滚草","种子","无缘果"), strict=True):
            self.assertIn(name,str(step["checks"]))
        self.assertEqual(r["economy"]["direct"],{"appraisal":20})

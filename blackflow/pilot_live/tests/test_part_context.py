"""Map/part joins must not turn an estimate into a choice or a past AP into cash."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from bfpilot import types as T, part_context, state, inventory_context


class PartContext(TestCase):
    def setUp(self):
        self.st = T.RunState(run_id="case",floor=2,step=24)
        self.shop = T.Page(T.PageKind.SHOP,hud=T.Hud(floor=2))
        self.fm = T.FloorMemory(2,template="floor-2-test",player_cell=(1,0))
        self.st.floors["2"] = self.fm
        self.board = dict(run_id="case",step=20,player=[1,0],floor=2,template=self.fm.template,
                          coverage={"complete":True},ap=8,nodes=[],edges=[[[1,0],[1,1]],[[1,1],[2,1]]],
                          forecast={"status":"estimate","cells":[
                              {"cell":[0,2],"weights":{"失与得":.4,"诡意行商":.3,"不期而遇":.3}},
                              {"cell":[2,0],"hint":"秘境行商"}]})
        for x,y,label in [(1,0,"★我"),(1,1,"诡意行商"),(3,1,"失与得"),(2,1,"险路恶敌"),
                           (2,3,"作战"),(0,2,"未知的诡秘"),(2,0,"未知的诡秘"),(4,1,"羽瞰点"),
                           (1,2,"安全的角落"),(2,2,"不期而遇"),(1,3,"得偿所愿")]:
            self.fm.nodes[T.cell_key((x,y))] = T.NodeMemo((x,y),label,T.node_kind(label))
            self.board["nodes"].append(dict(cell=[x,y],kind=label,label=label))
        self.board["nodes"][3]["item_only_into"] = True
        self.inv = dict(parts=[dict(name="报废轮子",uses_left=1),dict(name="涂装阿戈尔"),
                               dict(name="白模鸟"),dict(name="报废轮子",uses_left=1)],
                        counts={"parts":{"gap":0}},
                        offers=[dict(name=n,kind="part") for n in
                                ("一次性喷气背包","坎诺特的触须","坎诺特特快","小八界","涂装佩洛")])
        self.choices = [dict(id="T1",kind="buy",target="一次性喷气背包"),
                        dict(id="T2",kind="sell",target="报废轮子")]

    def enter(self):
        self.st.decisions = [T.DecisionRecord(21,"","map","act","步行前往 诡意行商 (行动力-1)",outcome="ok")]
        p = T.Pending("hop","诡意行商",data={"cell":[1,1],"mode":"walk","purpose":"visit"})
        state._mark_go(self.st,None,21,prior=p)

    def read(self):
        return part_context.facts(self.st,self.shop,self.board,self.inv,self.choices,live=False)

    def test_distinct_copies_and_specific_triggers_after_entry(self):
        self.enter()
        before = deepcopy((self.board,self.inv,self.choices))
        result = self.read()
        self.assertEqual((result["basis"],result["origin"],result["ap"]),("last_entry",[1,1],None))
        self.assertEqual(before,(self.board,self.inv,self.choices))
        wheel = result["items"]["报废轮子"]
        self.assertEqual(wheel["held"],[1,4])
        self.assertEqual(wheel["remaining"],[1,1])
        self.assertIn([2,1],wheel["only_mode"])
        self.assertEqual(result["links"]["作战类"]["with_item"],[[2,1]])
        self.assertEqual(result["links"]["失与得"],dict(seen=[[3,1]],if_revealed=[[0,2]],with_item=[[3,1]]))
        self.assertEqual(result["links"]["得偿所愿"]["seen"],[[1,3]])
        jet = result["items"]["一次性喷气背包"]
        self.assertEqual(jet["actions"],["T1"])
        self.assertIn([4,1],jet["extra_if_acquired"])
        self.assertNotIn([3,1],jet["extra_if_acquired"])
        self.assertNotIn("held",jet)
        self.assertTrue(result["items"]["小八界"]["random"])
        self.assertNotIn("range",result["items"]["小八界"])
        self.assertEqual(result["items"]["坎诺特特快"]["range"],[[2,2]])
        self.assertEqual(result["items"]["坎诺特特快"]["if_revealed"],[[0,2]])
        self.assertEqual(result["items"]["坎诺特的触须"]["range"],[])
        self.assertEqual(result["items"]["坎诺特的触须"]["if_revealed"],[[0,2],[2,0]])

    def test_previous_board_cannot_supply_a_move_or_ap(self):
        self.assertIsNone(self.read()["origin"])
        self.enter()
        self.shop.hud.ap = 4
        self.assertEqual(self.read()["ap"],4)
        for reason in ("floor","run","shape","hop","failed","target","missing","second","wrong_step"):
            with self.subTest(reason=reason):
                self.setUp()
                self.enter()
                st, fm, b = self.st, self.fm, self.board
                if reason=="floor": b["floor"]=1
                if reason=="run": b["run_id"]="other"
                if reason=="shape": b["template"]="floor-2-other"
                if reason=="hop": st.flags.clear()
                if reason=="failed": st.decisions[0].outcome="fail"
                if reason=="target": st.decisions[0].label="步行前往 不期而遇"
                if reason=="missing": fm.nodes["1,1"].visited=False
                if reason=="second": st.decisions+=st.decisions
                if reason=="wrong_step": b["step"]=21
                result=self.read()
                self.assertIsNone(result.get("ap"))
                self.assertIsNone(result.get("origin"))
                self.assertFalse(any("range" in r for r in result.get("items",{}).values()))

    def test_missing_usage_and_dynamic_or_spent_nodes(self):
        self.enter()
        self.inv["parts"][0]["uses_left"]=None
        self.board["nodes"][2]["visited"]=True
        self.board["nodes"][5]["badge"]="兽头"
        self.board["nodes"][4]["forbidden"]=True
        result=self.read()
        self.assertTrue(result["stock_uncertain"])
        self.assertEqual(result["links"]["失与得"],dict(seen=[],with_item=[]))
        self.assertEqual(result["links"]["作战类"]["seen"],[[2,1]])
        self.assertNotIn("only_mode",result["items"]["报废轮子"])
        self.assertNotIn("extra_if_acquired",result["items"]["一次性喷气背包"])
        self.assertEqual(result["items"]["报废轮子"]["remaining"],[None,1])

    def test_reward_after_exit_must_not_count_old_targets(self):
        self.enter()
        self.shop.kind = T.PageKind.LOOT
        self.st.flags["_last_go"]["purpose"] = "exit"
        result = self.read()
        self.assertEqual(result["basis"], "exit")
        self.assertTrue(result["carry"]["报废轮子"])
        self.assertFalse(result["carry"]["小八界"])
        self.assertNotIn("links", result)
        self.assertNotIn("ap", result)

    def test_same_destination_new_zero_ap_and_paint_entry(self):
        self.enter()
        self.inv["offers"] += [dict(kind="part",name="重弹簧")]
        f = self.read()["items"]
        self.assertNotIn([3,1],f["重弹簧"].get("extra_if_acquired",[]))
        self.assertIn([3,1],f["重弹簧"]["new_base_zero_ap"])
        self.assertEqual(f["小八界"]["unrevealed_secrets"],2)
        self.assertNotIn("range",f["小八界"])
        self.assertEqual(f["涂装阿戈尔"]["per_copy_on_item_entry"],2)
        self.assertEqual(f["涂装佩洛"]["per_copy_on_item_entry"],1)
        self.assertNotIn("new_paint_entry",f["重弹簧"])
        self.board["nodes"][3].update(kind="失与得",item_only_into=False)
        self.inv["parts"]=[dict(name="涂装阿戈尔"),dict(name="涂装阿戈尔")]
        f=self.read()["items"]
        self.assertEqual(f["涂装阿戈尔"]["held"],[1,2])
        self.assertNotIn([2,1],f["重弹簧"].get("extra_if_acquired",[]))
        self.assertIn([2,1],f["重弹簧"]["new_paint_entry"])
        self.assertNotIn([1,3],f["重弹簧"]["new_paint_entry"])  # 佩洛 is an offer only
        self.inv["counts"]["parts"]["gap"]=1
        f=self.read()["items"]["重弹簧"]
        self.assertNotIn("new_paint_entry",f)
        self.assertNotIn("new_base_zero_ap",f)

    def test_actual_choices_only_and_no_planner(self):
        options = [dict(id="A1",kind="select_node",terms=dict(mode="报废轮子",dst=[3,1])),
                   dict(id="A2",kind="select_node",terms=dict(mode="walk",dst=[3,1]))]
        page = T.Page(T.PageKind.MAP,hud=T.Hud(floor=2,ap=8))
        with patch("bfpilot.route.plan",side_effect=AssertionError), \
                patch("bfpilot.route._Planner.expand",side_effect=AssertionError):
            data=part_context.facts(self.st,page,self.board,self.inv,options,live=True)
        self.assertNotIn("only_mode",data["items"]["报废轮子"])
        self.assertEqual(data["links"]["作战类"]["with_item"],[])
        self.assertEqual(data["links"]["失与得"]["with_item"],[[3,1]])
        self.assertIsNone(part_context.facts(self.st,page,self.board,self.inv,options,live=False))

    def test_sale_condition_is_per_natural_good_offer_not_total_value(self):
        self.inv["parts"] += [dict(name="白模坎诺特"),dict(name="血橙",category="自然物",value=90),
                              dict(name="板藤",category="自然物",sale_quote=50),
                              dict(name="气垫底座",category="加工品",sale_quote=60,uses_left=2)]
        self.assertEqual(self.read()["items"]["白模坎诺特"]["sale_quotes_50"],[7])

    def test_all_catalogued_parts_have_a_condition_or_a_movement_spec(self):
        known = set(T.MOVE_ITEMS) | set(part_context._CONDITION) | set(part_context._RELATED) | set(part_context._LANDING)
        self.assertEqual(len(known),44)
        catalog=inventory_context._catalog(T.DB_URI)[0]
        self.assertEqual(known,set(catalog))
        for n,spec in T.MOVE_ITEMS.items():
            self.assertEqual((spec.uses,spec.ap_cost,spec.carry),
                             tuple(catalog[n][k] for k in ("initial_uses","ap_cost","carry")))

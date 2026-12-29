"""Commerce arithmetic is conditional, exact to the current visit and read-only."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from bfpilot import engine, inventory_context, llm_decision, trade_context, types as T


class Trade(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pd = engine.load_pd()

    def setUp(self):
        self.st = s = T.RunState(run_id="case",step=20,floor=2,difficulty=13,squad_name="多边贸易分队",
                                 ingots=12,box_count=3,box_cap=5,flags=dict(squad_band=1))
        s.parts=[T.PartEntry(n,category="自然物",seen_step=20) for n in ["板藤","多生苔藓","多生苔藓"]]
        s.flags["shop_here"]=dict(floor=2,cell=[1,3],key="1,3",kind="secret",entered_step=18,visit_no=1)
        s.floors["2"]=f=T.FloorMemory(2)
        f.shops["1,3"]=self.memo=T.ShopMemo("secret",cell=(1,3),visits=1)
        self.ctx=T.Ctx(s,T.PilotConfig(),self.pd,None,step=20,dry_run=True)
        self.ctx.llm_active=True
        self.ctx.llm_session={"mode":"agent"}
        self.hud=T.Hud(floor=2,ingots=12,box_count=3,box_cap=5)
        self.shop=T.ShopPage("秘境行商",kind="secret",tab="buy",ingots=12,items=[
            T.ShopItem("多生苔藓",9),T.ShopItem("重弹簧",6),T.ShopItem("血孩子",3),
            T.ShopItem("板藤",3,status="sold_out"),T.ShopItem("种子",None),
            T.ShopItem("气垫底座",9,affordable=False),T.ShopItem("光彩松露",14),
        ],next_row=["老妈妈的融雪"])
        self.page=T.Page(T.PageKind.SHOP,hud=self.hud,payload=self.shop)

    def facts(self):
        inv=inventory_context.build(self.ctx,self.page)
        copy=deepcopy((self.st,inv,self.page))
        actions = [dict(id=f"A{i}",kind="buy",target=o["name"],terms=dict(price=o.get("price")))
                   for i,o in enumerate(inv.get("offers",[]),1)]
        result=trade_context.facts(self.st,self.page,inv,dict(necessary=5,reserve=9),actions)
        self.assertEqual(copy,(self.st,inv,self.page))
        return result

    def test_current_prices_are_not_exchange_values(self):
        result=self.facts()
        self.assertEqual(result["single_buy"],[
            dict(offer=1,choice="A1",cash_left=3,necessary_short=2,reserve_short=6,space_short=2),
            dict(offer=2,choice="A2",cash_left=6,reserve_short=3)])
        self.assertEqual(result["appraisal_per_receipt"]["increase"],6)
        self.st.flags["inv_unsure"]=True
        result=self.facts()
        self.assertNotIn("space_short",result["single_buy"][0])
        self.assertNotIn("appraisal_per_receipt",result)
        self.shop.ingots=10
        self.assertNotIn("single_buy",self.facts())
        self.shop.ingots=self.hud.ingots=None
        self.assertNotIn("single_buy",self.facts())

    def test_selling_three_is_per_cell_and_not_an_advance(self):
        self.st.flags["sell3_nodes"]={"2|1,2":3}
        self.assertEqual(self.facts()["current_shop"]["sales_needed"],3)
        self.st.flags["sell3_nodes"]["2|1,3"]=2
        self.memo.visits=2
        d=self.facts()
        self.assertEqual(d["current_shop"]["sales_needed"],1)
        self.assertEqual(d["current_shop"]["conditional_bonus"],8)
        self.assertEqual(d["single_buy"][1]["cash_left"],6)
        self.st.pending=T.Pending("sell",data={"stage":"confirmed"})
        self.assertNotIn("conditional_bonus",self.facts()["current_shop"])
        self.st.pending=None
        self.st.flags["sell3_nodes"]["2|1,3"]=3
        self.assertNotIn("conditional_bonus",self.facts()["current_shop"])
        del self.st.flags["sell3_nodes"]["2|1,3"]
        self.assertNotIn("conditional_bonus",self.facts()["current_shop"])
        self.memo.visits=1
        self.st.squad_name="地质调查分队"
        self.assertNotIn("conditional_bonus",self.facts()["current_shop"])
        self.st.squad_name="多边贸易分队"
        self.st.flags.pop("squad_band")
        self.assertNotIn("conditional_bonus",self.facts()["current_shop"])
        self.st.flags["shop_here"]["cell"]=None
        self.assertNotIn("current_shop",self.facts())

    def test_surrender_checks_require_real_effects_and_items(self):
        names=["迷藏","薄行囊","林中小手","失落之钥","源私钥","追忆","囊中骨","血孩子"]
        self.st.relics=names
        self.hud.relic_count=len(names)
        self.page=T.Page(T.PageKind.EXCHANGE,hud=self.hud,payload=T.ExchangePage(
            "收藏品",[(n,(100,200),n!="囊中骨") for n in names+["女妖之吻"]],None,None,None))
        row=self.facts()["exchange"]
        self.assertEqual(set(row["instant_effect"]),{"薄行囊","林中小手"})
        self.assertIn("key_check",row)
        self.hud.relic_count+=1
        self.assertNotIn("exchange",self.facts())

    def test_scroll_slivers_stale_prices_and_duplicate_rows_have_no_binding(self):
        inv=inventory_context.build(self.ctx,self.page)
        a=dict(id="A7",kind="buy",target="重弹簧",terms=dict(price=6))
        def estimate(choices):
            return trade_context.facts(self.st,self.page,inv,{},choices).get("single_buy",[])
        for wrong in [[], [dict(a,kind="sell")], [dict(a,terms=dict(price=4))],
                      [dict(a,terms={})], [a,dict(a,id="A8")]]:
            self.assertFalse(estimate(wrong))
        self.assertEqual(estimate([a]),[dict(offer=2,choice="A7",cash_left=6)])
        inv["offers"].append(deepcopy(inv["offers"][1]))
        self.assertFalse(estimate([a]))

    def test_production_packet_carries_only_advisory_trade_facts(self):
        choices=[dict(id="A1",kind="buy",target="重弹簧",terms=dict(price=6))]
        with patch.object(llm_decision,"references",return_value=("test",[])):
            d=llm_decision.packet(self.ctx,self.page,"购买",choices)
        self.assertEqual(d["mission"]["trade"]["current_shop"]["sales_needed"],3)
        single, = d["mission"]["trade"]["single_buy"]
        self.assertEqual((single["offer"],single["choice"],single["cash_left"]),(2,"A1",6))
        self.assertEqual(d["choices"],choices)
        self.assertEqual(d["state"]["run"]["ingots"],12)
        self.assertEqual(len(d["state"]["parts"]),3)

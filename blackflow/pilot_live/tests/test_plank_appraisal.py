"""Replay original OCR and exercise the read / move / battle / sell path offline."""
from pathlib import Path
import unittest

from bfpilot import parse, plank_appraisal as P, policy_loot as L, policy_shop as S, state, types as T
from test_civ_207 import setup
from test_v07_k_shop_parts_relics import shop_page

FIX = Path(__file__).with_name("fixtures_plank_appraisal")


def read(clip, second):
    raw = (FIX / f"{clip}_{second}.txt").read_text(encoding="utf8")
    return parse.classify(parse.parse_see(raw))


def ctx_at_four():
    ctx, mem = setup(4, T.NodeKind.BATTLE)
    ctx.state.squad_name = "多边贸易分队"
    return ctx, mem


class RecordedPrices(unittest.TestCase):
    def test_kuzhi_actual_load_win_and_new_drop(self):
        ctx, _ = ctx_at_four()
        st = ctx.state
        clip = "BV1hqn36uEQY"
        boxes = []
        for step, (sec, side) in enumerate([(1236, "before"), (1386, "after")], 1):
            page = read(clip, sec)
            st.pending = T.Pending("plank_box", data=dict(floor=4, dest=[1, 0], battle=P.battle_count(st),
                                                         pages=[], side=side))
            decision = L.decide_parts_box(page, ctx)
            self.assertEqual(decision.action.kind, T.ActKind.CLOSE)
            data = decision.memo["plank_box_read"]
            state._apply_one(st, "plank_box_read", data, step)
            boxes.append(data)
            if side == "before":
                self.assertEqual(read(clip, 1263).payload.stage, "枯枝")
                st.flags[P.KEY + "_before"]["entered"] = 1
                state.observe(st, read(clip, 1371), 3)
                self.assertTrue(st.battles[-1]["success"])
        self.assertEqual([x["total"] for x in boxes], [29, 36])
        self.assertEqual(P.measured(*(x["items"] for x in boxes))["恋心草"], 6)
        self.assertNotIn(P.KEY + "_samples", st.flags)  # no plank in this footage

    def test_real_fused_prices_and_clipped_inventory(self):
        page = read("BV1uK4u6LEL1", 2127)
        total = P.displayed_total(page)
        cols = P.columns(page.payload, page.texts, total)
        self.assertEqual(cols[1], [["恋心草", [46]], ["回声玉米", [37]]])
        self.assertIsNone(P.assemble([cols], page.payload.count, total))
        from bfpilot import safety
        ctx,_=ctx_at_four()
        ctx.state.pending=T.Pending("plank_box",data=dict(pages=[],dest=[1,0],battle=0,side="before",floor=4))
        drag=L.decide_parts_box(page,ctx)
        self.assertEqual(drag.action.kind,T.ActKind.SCROLL)
        self.assertTrue(safety.vet(drag,page,ctx).ok)
        ctx.state.pending=drag.pending
        self.assertFalse(L.decide_parts_box(page,ctx).memo.get("plank_box_read"))

    def test_overlap_preserves_different_copies_and_rejects_ambiguous_badges(self):
        a = [["板藤", [20]], ["生逝", [1]], ["种子", [2]]]
        b = [["恋心草", [4]], ["恋心草", [10]], ["恋心草", [16]]]
        c = [["回声玉米", [4]]]
        self.assertEqual(len(P.assemble([[a, b], [b, c]], 7, 57)), 7)
        self.assertIsNone(P.assemble([[a, b], [b, c]], 7, 58))
        self.assertIsNone(P.assemble([[[["恋心草", [4, 10]], ["恋心草", [4, 10]]]]], 2, 14))

    def test_net_and_replacement_checks(self):
        self.assertEqual(P.measured([("生逝", 1)], [("生逝", 4)])["生逝"], 2)
        self.assertEqual(sum(P.measured([("血蕈",2),("恋家果",32),("旅行绒",1),("浪花",3)],
                                       [("血蕈",4),("恋家果",30),("旅行绒",5),("浪花",19)]).values()),4)
        for after in [[("恋心草", 10), ("恋心草", 4)], [("恋心草", 16)], []]:
            self.assertIsNone(P.measured([("恋心草", 4)], after))

    def test_new_attempt_resolves_and_same_map_is_not_scanned_twice(self):
        ctx, mem = ctx_at_four()
        st = ctx.state
        st.parts = [T.PartEntry("板藤")]
        page = T.Page(kind=T.PageKind.MAP, payload=T.MapView(),
                      actions=[T.Action(T.ActKind.OPEN_BOX, "打开零件箱", target="零件箱", xy=(75,650))])
        first = P.request(page, ctx, (1,0))
        for k,v in first.memo.items():
            state._apply_one(st,k,v,1)
        self.assertIsNone(P.request(page, ctx, (1,0)))
        before = dict(side="before",floor=4,battle=0,dest=[1,0],items=[("板藤",20)])
        P.remember(st, before)
        state._mark_go(st, first, 4, T.Pending("hop",data={"cell":[1,0]}))
        self.assertEqual(before["entered"], 4)
        state.observe(st, read("BV1hqn36uEQY",1371), 5)
        mem.player_cell=(1,0)
        self.assertEqual(P.request(page,ctx).pending.data["side"], "after")
        P.on_page(st,shop_page([],floor=4))
        self.assertIsNone(P.request(page,ctx))

    def test_shop_requires_two_adjacent_wins_with_same_stock_and_a_price(self):
        ctx, _ = ctx_at_four()
        st = ctx.state
        def cards(n):
            return [("恋心草", 4+6*n)]*6 + [("回声玉米", 4+3*n), ("板藤", 40)]
        st.parts = [T.PartEntry(n,value=v) for n,v in cards(0)]
        st.box_count,st.box_cap=8,9
        page=shop_page([T.ShopItem("板藤",40,sell=True,xy=(500,300))],kind="strange",floor=4,tab="sell")
        def reason():
            return P.sale_reason(ctx,page.payload,4,{})
        for i in (1,2):
            P.remember(st,dict(side="before",floor=4,battle=i-1,dest=[1,0],items=cards(i-1),entered=i))
            st.counters["battles_done"]=i
            st.battles.append(dict(success=True,stage="离线场景"))
            P.remember(st,dict(side="after",floor=4,battle=i,dest=[1,0],items=cards(i)))
            self.assertEqual(bool(reason()),i==2)
        self.assertTrue(S._should_check_sell(page.payload,page,ctx))
        sales = S.sell_list(page.payload,ctx,page)
        self.assertTrue(any(it.name=="板藤" and "39、39" in why for it,why,_ in sales), sales)
        st.flags[P.KEY+"_samples"][0]["plank_gain"]=40
        self.assertFalse(reason())
        st.flags[P.KEY+"_samples"][0]["plank_gain"]=0
        page.payload.items[0].price=None
        self.assertFalse(any(P.CITE in cites for _,_,cites in S.sell_list(page.payload,ctx,page)))
        self.assertFalse(P.sale_reason(ctx,page.payload,4,{"fund_mode":"user"}))
        st.flags["parts_partial"]=True
        self.assertFalse(reason())
        st.flags["parts_partial"]=False
        st.counters["battles_done"]=3
        self.assertFalse(reason())
        st.counters["battles_done"]=2
        st.box_cap=10
        self.assertFalse(reason())
        st.box_cap=9
        st.squad_name="文明开化分队"
        self.assertFalse(reason())
        state._apply_one(st,"inv_trade",dict(id="sellboard",op="sell",category="natural",name="板藤",price=40),10)
        self.assertNotIn(P.KEY+"_samples",st.flags)

    def test_last_refresh_is_reserved_only_for_a_return_to_this_shop(self):
        ctx, _ = setup(4, T.NodeKind.SECRET_SHOP)
        st=ctx.state
        st.squad_name="文明开化分队"
        st.parts=[T.PartEntry("板藤") for _ in range(3)]
        st.box_count, st.box_cap=3,10
        st.flags["shop_here"]=dict(floor=4,cell=[1,0],kind="secret",entered_step=10)
        plan=st.flags["plan_ahead"]
        plan.update(step=8,legs=[dict(cell=c,purpose="visit",via="walk") for c in [[1,0],[2,0],[1,0]]])
        page=shop_page([],kind="secret",floor=4,ingots=100,refresh_cost=12,refresh_xy=(300,180))
        st.counters["shop_refresh_f4_secret"]=3
        self.assertTrue(S._save_refresh_for_return(ctx,4))
        res=S._refresh_choice(page.payload,page,ctx,100,4,0,{})
        self.assertIsNone(res[0])
        self.assertIn("回这家黄店",res[1])
        plan["legs"][-1]["cell"]=[2,1]
        self.assertFalse(S._save_refresh_for_return(ctx,4))
        plan["legs"][-1]["cell"]=[1,0]
        plan["legs"][-1]["purpose"]="transit"
        self.assertFalse(S._save_refresh_for_return(ctx,4))

        st.flags["shop_here"].update(visit_no=2,purpose="visit",entered_step=30)
        st.parts=[T.PartEntry("种子")]
        st.box_count=1
        st.flags["shop_refresh_saved"]={"4|1,0":dict(visit=2,refreshes=3)}
        returned=S._visit(ctx,page.payload,4)
        self.assertTrue(returned["redeem_refresh"])
        self.assertFalse(returned["refresh_done"])
        self.assertIsNotNone(S._refresh_choice(page.payload,page,ctx,100,4,0,returned)[0])
        st.flags["shop_here"]["purpose"]="reposition"
        self.assertFalse(S._visit(ctx,page.payload,4)["redeem_refresh"])

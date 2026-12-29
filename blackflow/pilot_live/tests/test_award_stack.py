import dataclasses
from types import SimpleNamespace as NS
from unittest import TestCase

from bfpilot import engine, parse, llm_decision, safety, state, types as T


class AwardStack(TestCase):
    def test_internal_grant_never_counts_as_a_relic(self):
        st = T.RunState(floor=4, relics=["囊中骨", "发放加工品", "赤金的远征"])
        state.observe(st, T.Page(T.PageKind.TRIVIAL, hud=T.Hud(relic_count=2)), 1)
        self.assertEqual(st.relics, ["囊中骨", "赤金的远征"])
        self.assertEqual(state.note_relic_gain(st, "发放加工品", "物品详情框"), [])
        state.observe(st, T.Page(T.PageKind.TRIVIAL, hud=T.Hud(relic_count=1)), 2)
        self.assertEqual(st.relics, ["囊中骨", "赤金的远征"])

    def card(self, button):
        raw = ("# scene=rogue_run texts=3\n"
               "# info: ⚠ 物品详情弹窗盖在页面上(刚获得的东西): 标准引擎: 装载后能够移动至相邻8格内任意节点"
               " | 先关掉它: tap 645,548(✕)\n加工品@467,247  标准引擎@611,271\n" + button)
        return parse.classify(parse.parse_see(raw))

    def test_two_identical_next_cards_and_final_close(self):
        state = T.RunState(floor=4)
        ctx = T.Ctx(state, T.PilotConfig(), None, None)
        env = NS(state=state)
        p = self.card("NEXT@640,558")
        a = engine.builtin(env, p, ctx).action
        self.assertEqual(a.guards, ["NEXT"])
        self.assertTrue(safety.vet(engine.builtin(env,p,ctx), p, ctx).ok)
        state.last_page_sig, state.last_label = p.signature, a.label
        self.assertEqual(engine.builtin(env,p,ctx).kind, T.DecisionKind.ACT)
        state.repeat_count = 1
        self.assertEqual(engine.builtin(env,p,ctx).kind, T.DecisionKind.STOP)
        last = self.card("X@645,548")
        close = engine.builtin(env,last,ctx).action
        self.assertEqual(close.target, "✕")
        state.last_page_sig, state.last_label = last.signature, close.label
        self.assertEqual(engine.builtin(env,last,ctx).kind, T.DecisionKind.STOP)

    def test_no_inferred_next(self):
        for word in ("NEXT?@640,558", "NEXT@990,558", "NEXT@640,558  丢弃@650,520"):
            self.assertFalse(any(a.target == "NEXT" for a in self.card(word).actions))

    def test_only_navigation_can_tolerate_omitted_overload_fraction(self):
        h = T.Hud(box_overload=True, box_count=12, box_cap=11, appraisal=45, ingots=5)
        a = T.Page(T.PageKind.SHOP, payload=T.ShopPage(name="诡意行商"), hud=h)
        b = dataclasses.replace(a, hud=dataclasses.replace(h, box_count=None, box_cap=None))
        check = llm_decision._same_shop_navigation_hud
        swipe = NS(kind=T.ActKind.SCROLL)
        self.assertTrue(check(a,b,swipe))
        self.assertTrue(check(b,a,NS(kind=T.ActKind.SHOP_TAB)))
        self.assertFalse(check(a,b,NS(kind=T.ActKind.BUY)))
        for kw in (dict(ingots=4), dict(appraisal=44), dict(box_count=13,box_cap=11), dict(box_overload=False)):
            self.assertFalse(check(a,dataclasses.replace(b,hud=dataclasses.replace(b.hud,**kw)),swipe))

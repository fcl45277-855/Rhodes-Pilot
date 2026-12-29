"""文明开化 DLC1 guides → runtime (2026-12-03): policy_overlays/89t_vod_civ_dlc1.json, the 文明开化 profile's natural
ranks, bfpilot/civ_dlc1.py, and macroplan.shop_plan_bonus `route_pull`.

Sources: 凉笙づ BV1zVse6ZE4Z, 学集裁判09 BV1rMsa6WEhr (full audio transcripts); coverage table
../knowledge/sources/文明开化_DLC1_落地覆盖表.md.  Offline: hand-built states, the real policy data + overlays."""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_v11_vod_jw_xh as X  # noqa: E402

from bfpilot import civ_dlc1 as CIV  # noqa: E402
from bfpilot import macroplan as MP  # noqa: E402
from bfpilot import policy_events as PE  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import RunState  # noqa: E402

OVERLAY = os.path.join(PILOT, "policy_overlays", "89t_vod_civ_dlc1.json")
PROFILE = os.path.join(PILOT, "specs", "squad_profile_文明开化.json")
CIV_SQ, MB_SQ = "文明开化分队", "多边贸易分队"


def state(squad=CIV_SQ, floor=1, cash=40, relics=(), parts=(), box_cap=10, box_count=5, ending="I"):
    st = RunState(target_ending=ending, difficulty=16, squad_name=squad, floor=floor, ap=4, ingots=cash, hope=6,
                  hope_max=10, move_mode="walk", box_cap=box_cap)
    st.life, st.life_max, st.life_stale = 10, 10, False
    st.flags["lifegame_fin"] = True
    st.relics = list(relics)
    st.parts = [T.PartEntry(n, "自然物") for n in parts]
    st.box_count = box_count
    st.squad = [T.OperatorEntry("机械师", promoted=True, source="recruit")]
    return st


def vars_of(ctx, st):
    return {**PE.rule_vars(ctx), "floor": st.floor, "cash": st.ingots}


def buy(st, name, cat, kind, price):
    ctx = X.ctx_of(st)
    return MP.shop_buy_score(ctx, name, cat, kind, st.floor, st.ingots, price, vars_of(ctx, st))


def civ_ids(rows):
    return [r.get("id") for r in rows if str(r.get("id", "")).startswith("VOD-CIV")]


# ================================================================================================ data
class Data(unittest.TestCase):
    def test_overlay_rules(self):
        d = json.load(open(OVERLAY, encoding="utf-8"))
        rows = d["append"]["macro_plan.rules"]
        self.assertGreaterEqual(len(rows), 15)
        for r in rows:
            with self.subTest(r["id"]):
                self.assertEqual(r["squad"], "文明开化")
                self.assertTrue(r["cites"] and all(("凉笙" in c or "裁判" in c or "MP-CIV" in c) for c in r["cites"][:1]))
                self.assertTrue(r.get("confidence"))
                if r["type"] == "shop_buy":
                    self.assertIs(r["effect"]["route_pull"], False)
                    self.assertGreaterEqual(r["effect"]["min_cash_after"], 10)

    def test_rules_reach_the_merged_policy(self):
        st = state()
        ctx = X.ctx_of(st)
        ids = {r.get("id") for r in (ctx.pd.get("macro_plan", {}) or {}).get("rules", [])}
        self.assertTrue({"VOD-CIV-LS-01", "VOD-CIV-JD-10", "VOD-CIV-JD-14"} <= ids)

    def test_only_this_squad(self):
        for floor in (1, 2, 3, 4, 5):
            for sq in (MB_SQ, "通用"):
                with self.subTest(floor=floor, squad=sq):
                    st = state(squad=sq, floor=floor, cash=200, relics=["锈蚀的铁锤", "林中小手"])
                    ctx = X.ctx_of(st)
                    self.assertEqual(civ_ids(MP.rules(ctx, floor, vars_of(ctx, st))), [])
        st = state(floor=4, cash=200, relics=["锈蚀的铁锤"])
        ctx = X.ctx_of(st)
        self.assertIn("VOD-CIV-JD-10", civ_ids(MP.rules(ctx, 4, vars_of(ctx, st))))

    def test_profile_natural_ranks(self):
        po = json.load(open(PROFILE, encoding="utf-8"))["policy_overrides"]
        f2, f3 = po["natural_rank_by_floor.2"], po["natural_rank_by_floor.3"]
        self.assertLess(f2.index("血蕈"), f2.index("多生苔藓"))
        self.assertLess(f2.index("无缘果"), f2.index("多生苔藓"))
        self.assertLess(f2.index("恋心草"), f2.index("生逝"))
        self.assertNotIn("雾滚草", f3)                                   # sold by the floor-3 黄店, not bought
        self.assertIn("dlc1_2026-12-03", po["natural_rank_by_floor.civ_notes"])
        ids = {s["id"] for s in json.load(open(PROFILE, encoding="utf-8"))["sources"]}
        self.assertTrue({"BV1zVse6ZE4Z", "BV1rMsa6WEhr"} <= ids)

    def test_profile_reaches_runtime(self):
        ctx = X.ctx_of(state(floor=2))
        self.assertEqual(ctx.pd.get("natural_rank_by_floor.2", None),
                         json.load(open(PROFILE, encoding="utf-8"))["policy_overrides"]["natural_rank_by_floor.2"])


# ================================================================================================ shopping
class Shop(unittest.TestCase):
    def test_floor1_clover_keeps_20(self):
        ok = buy(state(cash=40), "四叶草化石", "relic", "strange", 16)
        self.assertIsNotNone(ok)
        self.assertIn("VOD-CIV-LS-03", ok[2])
        self.assertIsNone(buy(state(cash=30), "四叶草化石", "relic", "strange", 16))   # 30 − 16 < 20

    def test_floor1_movers_and_naturals(self):
        mv = buy(state(cash=40, box_count=6), "报废轮子", "move", "strange", 6)
        self.assertIn("VOD-CIV-LS-01", mv[2])
        nat = buy(state(cash=40, box_count=6), "霜晶树", "natural", "strange", 12)
        self.assertIn("VOD-CIV-LS-02", nat[2])
        self.assertIsNone(buy(state(cash=40, box_count=8), "霜晶树", "natural", "strange", 12))  # 2 free: keep them
        self.assertIsNone(buy(state(squad=MB_SQ, cash=40, box_count=6), "四叶草化石", "relic", "strange", 16))

    def test_rings_only_later(self):
        self.assertIsNone(buy(state(floor=1, cash=80), "至宝指环", "relic", "strange", 16))
        r = buy(state(floor=3, cash=80), "至宝指环", "relic", "strange", 16)
        self.assertIn("VOD-CIV-LS-04a", r[2])
        self.assertIn("VOD-CIV-LS-04b", buy(state(floor=4, cash=80), "竞技场贵宾券", "relic", "strange", 12)[2])

    def test_white_kannot(self):
        r = buy(state(floor=2, cash=40, box_count=6), "白模坎诺特", "concept", "secret", 8)
        self.assertIn("VOD-CIV-LS-05", r[2])
        self.assertIsNone(buy(state(floor=2, cash=40, box_count=9), "白模坎诺特", "concept", "secret", 8))

    def test_agir(self):
        no = buy(state(floor=2, cash=40, box_count=6), "涂装阿戈尔", "concept", "secret", 8)
        self.assertNotIn("VOD-CIV-LS-06", (no or (0, "", []))[2])
        st = state(floor=2, cash=40, box_count=6, relics=["林中小手"])
        self.assertNotIn("VOD-CIV-LS-06", (buy(st, "涂装阿戈尔", "concept", "secret", 8) or (0, "", []))[2])
        st.flags["shop_here"] = {"floor": 2, "cell": [1, 1]}
        st.flags["plan_ahead"] = {"floor": 2, "visits": [{"kind": "秘境行商", "cell": [1, 1]},
                                                          {"kind": "失与得", "cell": [1, 2]}]}
        yes = buy(st, "涂装阿戈尔", "concept", "secret", 8)
        self.assertIn("VOD-CIV-LS-06", yes[2])
        f3 = buy(state(floor=3, cash=40, box_count=6), "涂装阿戈尔", "concept", "secret", 8)
        self.assertIn("VOD-CIV-JD-07", f3[2])
        with_good = buy(state(floor=3, cash=40, box_count=6, parts=["恋心草"]), "涂装阿戈尔", "concept", "secret", 8)
        self.assertNotIn("VOD-CIV-JD-07", (with_good or (0, "", []))[2])

    def test_corn_with_hammer(self):
        self.assertIsNone(buy(state(floor=4, cash=80), "回声玉米", "natural", "secret", 4))
        r = buy(state(floor=4, cash=80, relics=["锈蚀的铁锤"]), "回声玉米", "natural", "secret", 4)
        self.assertIn("VOD-CIV-LS-08", r[2])
        self.assertGreaterEqual(r[0], 85.0)

    def test_sell_transition_naturals_on_floor3(self):
        for name in ("雾滚草", "血橙", "血蕈", "多生苔藓"):
            with self.subTest(name):
                st = state(floor=3, parts=[name])
                ctx = X.ctx_of(st)
                w = MP.shop_sell_wanted(ctx, name, "natural", "secret", 3, vars_of(ctx, st))
                self.assertIsNotNone(w, name)
                self.assertTrue(any(c.startswith("VOD-CIV") for c in w[2]))
        st = state(floor=2, parts=["雾滚草"])
        ctx = X.ctx_of(st)
        w = MP.shop_sell_wanted(ctx, "雾滚草", "natural", "secret", 2, vars_of(ctx, st))
        self.assertFalse(w and any(c.startswith("VOD-CIV") for c in w[2]))


# ================================================================================================ route
class Route(unittest.TestCase):
    def notes(self, st, keys):
        ctx = X.ctx_of(st)
        return MP.node_bonus(keys, ctx, vars_of(ctx, st))

    def test_no_route_pull_from_buy_if_seen_rules(self):
        st = state(floor=3, cash=80)
        ctx = X.ctx_of(st)
        b, notes = MP.shop_plan_bonus({"strange_merchant"}, ctx, vars_of(ctx, st))
        self.assertFalse([n for n in notes if "VOD-CIV" in n], notes)

    def test_route_pull_switch_keeps_old_rules(self):
        st = state(floor=3, cash=80)
        ctx = X.ctx_of(st)
        rule = {"id": "T-PULL", "floor": 3, "squad": "文明开化", "type": "shop_buy", "shop": "strange",
                "item": "迷藏", "priority": 3}
        cfg = dict(MP.cfg(ctx))
        cfg["rules"] = list(cfg.get("rules") or []) + [rule]
        orig = MP.cfg
        MP.cfg = lambda c: cfg
        try:
            _b, notes = MP.shop_plan_bonus({"strange_merchant"}, ctx, vars_of(ctx, st))
            self.assertTrue([n for n in notes if "T-PULL" in n])        # default: pulls as before
            rule["effect"] = {"route_pull": False}
            _b, notes = MP.shop_plan_bonus({"strange_merchant"}, ctx, vars_of(ctx, st))
            self.assertFalse([n for n in notes if "T-PULL" in n])
        finally:
            MP.cfg = orig

    def test_floor4_rich_green_shop(self):
        _d, poor = self.notes(state(floor=4, cash=40), ["strange_merchant"])
        _d, rich = self.notes(state(floor=4, cash=75), ["strange_merchant"])
        self.assertFalse([n for n in poor if "VOD-CIV-JD-10" in n])
        self.assertTrue([n for n in rich if "VOD-CIV-JD-10" in n])

    def test_hammer_green_shop(self):
        _d, n = self.notes(state(floor=3, cash=20, relics=["锈蚀的铁锤"]), ["strange_merchant"])
        self.assertTrue([x for x in n if "VOD-CIV-LS-09" in x])
        _d, n2 = self.notes(state(floor=3, cash=20), ["strange_merchant"])
        self.assertFalse([x for x in n2 if "VOD-CIV-LS-09" in x])


# ================================================================================================ civ_dlc1
class SpawnWindows(unittest.TestCase):
    def test_windows(self):
        ctx = X.ctx_of(state(floor=3))
        self.assertEqual(CIV.possible_kinds(ctx, 3, 3), {"narrow", "forward_step", "secret_merchant"})
        self.assertEqual(CIV.possible_kinds(ctx, 3, 5), {"secret_merchant", "wonderland"})
        self.assertEqual(CIV.excluded_kinds(ctx, 3, 1), {"narrow", "forward_step", "secret_merchant", "wonderland"})
        self.assertEqual(CIV.possible_kinds(ctx, 4, 7), {"wonderland"})
        self.assertIs(CIV.can_spawn(4, "loss_gain", 3), True)
        self.assertIs(CIV.can_spawn(4, "loss_gain", 5), False)
        self.assertIsNone(CIV.can_spawn(2, "narrow", 3))                   # no window on floor 2
        self.assertIsNone(CIV.possible_kinds(ctx, 2, 3))

    def test_other_squads_no_opinion(self):
        ctx = X.ctx_of(state(squad=MB_SQ, floor=3))
        self.assertIsNone(CIV.possible_kinds(ctx, 3, 3))
        self.assertIsNone(CIV.floor1_hint(ctx, 4))

    def test_floor1_hint(self):
        ctx = X.ctx_of(state())
        self.assertIsNone(CIV.floor1_hint(ctx, 2))
        self.assertIn("没探明前不当已知", CIV.floor1_hint(ctx, 3))

    def test_planner_uses_entrance_and_known_layout(self):
        from bfpilot import policy_nodes as nodes
        k = T.NodeKind
        start = (10, 10)
        for shops, exits, event, path in [
            ([(-1, -1), (2, 0)], [(-2, 1), (2, -1)], (1, 1), (-1, 1)),
            ([(3, 0)], [(4, -1), (4, 1)], (2, 0), (3, 1)),
            ([(2, 0)], [(3, 0)], (1, -1), None),
        ]:
            def at(p):
                return (start[0] + p[0], start[1] + p[1])
            cells = {at(p): T.GNode(at(p), kind, "") for positions, kind in (
                (shops, k.STRANGE_SHOP), (exits, k.DEAD_END), ([event], k.UNKNOWN_SECRET),
                ([path] if path else [], k.UNKNOWN_SECRET)) for p in positions}
            g = T.FloorGraph(cells, {}, start, None)
            options = nodes.civ_f1_secret_options(g, start)
            self.assertEqual(options[at(event)], ["wish", "encounter"])
            if path:
                self.assertIn("path_exit", options[at(path)])
            del cells[at(shops[0])]
            self.assertEqual(nodes.civ_f1_secret_options(g, start), {})

    def test_shop_distance_ignores_remnant_and_unknown_start(self):
        from bfpilot import policy_nodes as nodes
        ctx = X.ctx_of(state(floor=3))
        pos = (4, 2)
        facts = {"_start_steps": {pos: 2}}
        self.assertFalse(nodes.possible_shop(pos, ctx, 3, facts, "secret_merchant"))
        self.assertTrue(nodes.possible_shop(pos, ctx, 3, {}, "secret_merchant"))
        self.assertTrue(nodes.possible_shop(pos, ctx, 3, {**facts, "_remnant_cells": [pos]}, "secret_merchant"))

    def test_wish_only_gets_recovery_bonus_for_observed_shortfall(self):
        from bfpilot import policy_nodes as nodes
        st = state(floor=3)
        gn = T.GNode((1, 0), T.NodeKind.WISH, "得偿所愿")
        def value(count):
            st.flags["relic_count_hud"] = count
            ctx = X.ctx_of(st)
            return nodes.node_value_why(gn, ctx, vars=nodes.map_vars(ctx))[0]
        self.assertEqual(value(4) - value(6), 18)
        self.assertEqual(value(None), value(6))

    def test_fifth_floor_special_return_needs_a_net_gain(self):
        from bfpilot import shop_memory
        st = state(floor=5, cash=16, box_count=7)
        ctx = X.ctx_of(st)
        pos = (2, 1)
        gn = T.GNode(pos, T.NodeKind.SECRET_SHOP, "秘境行商", visited=True)
        memo = T.ShopMemo("secret", pos, visits=2, free_on_leave=1,
                          restock_prices={"重弹簧": 8, "一次性喷气背包": 8}, shelves=[["重弹簧", "一次性喷气背包"]])
        st.floors["5"] = T.FloorMemory(5, player_cell=(1, 1), shops={T.cell_key(pos): memo})
        def value():
            return shop_memory.revisit_value(gn, ctx, {"floor":5, "ap":3}, (0, ""))[0]
        self.assertGreater(value(), 0)
        st.ingots = 15
        self.assertEqual(value(), 0)
        st.ingots = 16
        memo.shelves = [["一次性喷气背包"]]
        self.assertEqual(value(), 0)


class RelicChoices(unittest.TestCase):
    def test_collection_check_scrolls_once_then_stops_on_repeated_page(self):
        from pathlib import Path
        from types import SimpleNamespace
        from bfpilot import parse, engine, state as states, safety
        raw = (Path(PILOT) / "fixtures" / "collectibles_1.txt").read_text(encoding="utf-8")
        page = parse.classify(parse.parse_see(raw))
        st = state(floor=3)
        st.flags.update(relic_audit_active=True, relic_audit_at=[3, 15])
        st.relics = list(page.payload.relics)
        ctx = X.ctx_of(st, page)
        decision = engine.builtin(SimpleNamespace(state=st), page, ctx)
        self.assertEqual(decision.action.kind, T.ActKind.SCROLL)
        self.assertTrue(safety.vet(decision, page, ctx).ok)
        states.apply_memo(st, decision.memo, 10)
        self.assertEqual(engine.builtin(SimpleNamespace(state=st), page, ctx).action.kind, T.ActKind.CLOSE)

    def test_same_barrels_change_with_profession(self):
        from bfpilot import policy_nodes as nodes
        event = T.EventPage("无人商店", [T.EventOption(1, "搬一个大桶", "获得1件收藏品 ·折戟-锋刃"),
                                        T.EventOption(2, "搬两个小桶", "获得1件收藏品 ·铁卫-侵掠")])
        st = state(squad="通用", floor=3)
        for operator, title in [("机械师", "搬两个小桶"), ("赤刃明霄陈", "搬一个大桶")]:
            st.squad = [T.OperatorEntry(operator)]
            decision, reason, _, _ = nodes._wish(event, X.ctx_of(st))
            self.assertEqual(decision, title)
            self.assertIn(operator, reason)

    def test_counting_relics_does_not_finance_wrong_class(self):
        import v03_econ_helpers as shops
        from bfpilot import policy_shop as shop
        page = shops.shop_page("strange", items=[("折戟-锋刃", 8), ("支柱-突破", 8)], floor=3, ingots=30)
        st = state(squad=MB_SQ, floor=3, cash=30)
        st.squad = [T.OperatorEntry("赤刃明霄陈")]
        ctx = X.ctx_of(st, page)
        scores = {it.name: s for it, s, _, _ in shop.wants(page.payload, ctx, page)}
        self.assertGreaterEqual(scores["折戟-锋刃"], shop.BUY_MIN_SCORE)
        self.assertLess(scores["支柱-突破"], shop.BUY_MIN_SCORE)
        st.squad = [T.OperatorEntry("罗小黑")]
        scores = {it.name: s for it, s, _, _ in shop.wants(page.payload, X.ctx_of(st, page), page)}
        self.assertLess(scores["折戟-锋刃"], shop.BUY_MIN_SCORE)

    def test_four_star_addition_does_not_raise_guard_relic_value(self):
        from bfpilot import relic_eval as model
        st = state()
        st.squad = [T.OperatorEntry("机械师")]
        def score():
            return model.for_ctx(["折戟-锋刃"], X.ctx_of(st))["折戟-锋刃"].score
        base = score()
        st.squad.append(T.OperatorEntry("罗小黑", promoted=True))
        self.assertEqual(score(), base)
        st.squad.append(T.OperatorEntry("赤刃明霄陈", promoted=True))
        self.assertGreater(score(), base)

    def test_medical_training_prefers_eligible_norwell_at_all_three_entry_points(self):
        import test_e_policy_ops as ops
        from bfpilot import policy_ops, policy_shop, policy_loot
        st = state(floor=4)
        st.squad = [T.OperatorEntry(n, promoted=False) for n in ["凯尔希·思衡托", "诺威尔", "乌啾"]]
        sp = T.SquadPickPage(variant="boost_recruit", candidates=[T.Member(e.name, xy=(440+i*140, 180))
                                                                 for i, e in enumerate(st.squad)], confirm_xy=(1179,676))
        p = ops.page(T.PageKind.SQUAD_PICK, sp)
        ctx = X.ctx_of(st, p)
        self.assertIn("诺威尔", policy_shop._dianxun_score("医者-新典训", ctx)[1])
        self.assertIn("诺威尔", policy_loot.pick_value(T.PickCard("医者-新典训",category="收藏品"), ctx)[1])
        from bfpilot import recruit_eligibility
        decision = recruit_eligibility.decide_squad_pick(p, ctx)
        self.assertEqual(decision.pending.target, "诺威尔")
        self.assertEqual(decision.action.xy, (580,180))
        st.pending = decision.pending
        sp.viewing = "诺威尔"
        decision = recruit_eligibility.decide_squad_pick(p, ctx)
        self.assertTrue(next(e for e in decision.memo["squad"] if e["name"] == "诺威尔")["promoted"])
        st.squad[1].away = True
        self.assertNotEqual(policy_ops.choose_squad_candidate(sp, ctx)[0].name, "诺威尔")
        st.squad[1].away, st.squad[1].promoted = False, True
        self.assertNotEqual(policy_ops.choose_squad_candidate(sp, ctx)[0].name, "诺威尔")


if __name__ == "__main__":
    unittest.main()

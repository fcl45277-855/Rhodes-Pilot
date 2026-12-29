"""bfpilot.relic_eval — every collectible from its real effects × the run (user 2026-12-03 「每一件藏品都按实际效果与手上
干员等权衡」), and its use as policy_loot.relic_values' base (battle loot, N选1, shop shelves through one path).

Reads blackflow.db read-only (T.DB_URI ?mode=ro).  The current saved run (pilot_live/state/run_state.json, 2026-11-27):
多边贸易分队 F1, 冬时 / 深海色 / 予愿安洁莉娜 (initial) + 机械师 (support_temp), no relics, 19 锭 — reproduced by
CURRENT below."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from bfpilot import policy_loot as L  # noqa: E402
from bfpilot import relic_eval as R  # noqa: E402
from bfpilot import types as T  # noqa: E402

import test_v07_k_shop_parts_relics as K  # noqa: E402  (ctx / op / bare helpers)


def facts(names=(), floor=1, presence=None, **kw):
    pres = presence or {}
    return R.Facts(squad=[R.member(n, presence=pres.get(n, "present")) for n in names], floor=floor, **kw)


CURRENT = ("冬时", "深海色", "予愿安洁莉娜", "机械师")
CURRENT_PRES = {"机械师": "support_temp"}


def first_relic(pred):
    d = R.data()
    for rid, effs in d.effects.items():
        if any(pred(e) for e in effs) and not rid.endswith(("_a", "_b", "_c")):
            return d.relics[rid]["name"]
    return None


class Data(unittest.TestCase):
    def test_read_only_release_db(self):
        self.assertIn("mode=ro", R.DB_URI)
        self.assertIsNone(R.data().error)

    def test_whole_db_coverage(self):
        rep = R.coverage_report()
        self.assertEqual(rep["relics"], 395)
        self.assertEqual(rep["effect_rows"], 729)
        self.assertEqual(rep["numeric"] + len(rep["no_numeric"]), rep["relics"])
        self.assertGreaterEqual(rep["numeric"], 360)
        for n in rep["no_numeric"]:                     # honest fallback text for every one without numbers
            ev = R.evaluate(n, R.Facts())
            self.assertTrue(ev.notes, n)

    def test_unknown_name_is_neutral_and_flagged(self):
        ev = R.evaluate("不存在的藏品名XYZ", R.Facts())
        self.assertEqual(ev.score, R.NEUTRAL)
        self.assertIn("unknown_name", ev.flags)
        self.assertIn("库里没有", ev.why())

    def test_names_resolve_with_screen_quotes(self):
        self.assertIsNotNone(R.resolve("鸡尾酒针"))          # DB name is “鸡尾酒针”
        self.assertIsNotNone(R.resolve("“鸡尾酒针”"))


class Squad(unittest.TestCase):
    def test_current_run_members(self):
        f = facts(CURRENT, presence=CURRENT_PRES)
        by = {m.name: m for m in f.squad}
        self.assertEqual(by["予愿安洁莉娜"].profession, "SPECIAL")
        self.assertEqual(by["机械师"].branch, "shotprotector")
        self.assertEqual(by["深海色"].role, "arts")
        self.assertEqual(by["冬时"].weight, 0)                       # 4★ personal combat gain is ignored
        self.assertLess(by["机械师"].weight, by["予愿安洁莉娜"].weight)
        self.assertGreater(by["予愿安洁莉娜"].weight, by["冬时"].weight)  # 6★ core > 4★

    def test_spent_one_shot_mechanic(self):
        class S:
            pass
        st = T.RunState(squad=[T.OperatorEntry("机械师", source="support_temp", temp=True)])
        st.flags["temp_mechanic_used"] = True
        c = S()
        c.state = st
        f = R.facts_from_ctx(c)
        self.assertEqual(f.squad[0].weight, 0.0)

    def test_branch_relic_follows_who_is_really_there(self):
        hand = "坚御之手"                                     # 铁卫 / 哨戒铁卫 / 不屈者
        core = R.evaluate(hand, facts(("机械师", "冬时", "深海色"))).score
        temp = R.evaluate(hand, facts(CURRENT, presence=CURRENT_PRES)).score
        none = R.evaluate(hand, facts(("冬时", "深海色", "予愿安洁莉娜")))
        self.assertGreater(core, temp)
        self.assertGreaterEqual(temp, none.score)
        self.assertEqual(none.fit, "none")
        self.assertIn("没有能吃到", none.why())

    def test_away_member_counts_less(self):
        n = first_relic(lambda e: e.get("target_scope") == "profession:特种" and e.get("kind") == "ally"
                        and (e.get("polarity") or 0) > 0)
        self.assertIsNotNone(n)
        here = R.evaluate(n, facts(("予愿安洁莉娜", "冬时"))).score
        away = R.evaluate(n, facts(("予愿安洁莉娜", "冬时"), presence={"予愿安洁莉娜": "away"})).score
        self.assertGreater(here, away)

    def test_damage_role(self):
        phys = facts(("予愿安洁莉娜", "冬时", "维什戴尔"))        # 赤刃明霄陈 is a 术战者: 「攻击造成法术伤害」
        arts = facts(("圣聆初雪", "艾雅法拉", "伊芙利特"))
        self.assertGreater(R.evaluate("锈蚀刀片", phys).score, R.evaluate("皇帝的收藏", phys).score)
        self.assertGreater(R.evaluate("皇帝的收藏", arts).score, R.evaluate("锈蚀刀片", arts).score)
        self.assertIn("物理输出占比", R.evaluate("锈蚀刀片", phys).why(4))


class Economy(unittest.TestCase):
    def test_battle_income_relics_grow_after_floor1(self):
        sq = ("予愿安洁莉娜", "冬时", "深海色")
        f1 = R.evaluate("至宝指环", facts(sq, floor=1)).score
        f3 = R.evaluate("至宝指环", facts(sq, floor=3)).score
        self.assertLess(f1, f3)                              # 凉笙 22:11: not on floor 1, on 3–4

    def test_repeat_trigger(self):
        f1 = R.evaluate("复得之轮", facts(floor=1)).score
        f5 = R.evaluate("复得之轮", facts(floor=5)).score
        self.assertGreater(f1, f5)
        self.assertIn("加工品耗尽", R.evaluate("复得之轮", facts(floor=1)).why())

    def test_barrier_needs_a_source(self):
        plain = R.evaluate("热辣可可", facts(("予愿安洁莉娜",))).score
        build = R.evaluate("热辣可可", facts(("予愿安洁莉娜",), barrier_build=True)).score
        self.assertGreater(build, plain)


class Semantics(unittest.TestCase):
    def test_instant_gain_has_no_keep_value(self):
        acq = R.evaluate("林中小手", R.Facts(), mode="acquire")
        keep = R.evaluate("林中小手", R.Facts(), mode="keep")
        self.assertGreater(acq.score, keep.score)
        self.assertEqual(keep.score, R.NEUTRAL)
        self.assertIn("no_numeric", keep.flags)

    def test_next_recruit_spent_or_pending(self):
        rid = R.resolve("指中狼")["id"]
        fresh = R.evaluate("指中狼", facts(("予愿安洁莉娜", "冬时")))
        queued = R.evaluate("指中狼", facts(("予愿安洁莉娜", "冬时"), next_recruit_pending=True))
        self.assertGreater(fresh.score, queued.score)                       # a second one waits in line
        used = R.evaluate("指中狼", facts(("予愿安洁莉娜", "冬时"), held={rid}), mode="keep")
        self.assertIn("spent", used.flags)                                  # held, no pending → already fired
        self.assertEqual(used.score, R.NEUTRAL)
        waiting = R.evaluate("指中狼", facts(("予愿安洁莉娜", "冬时"), held={rid}, next_recruit_pending=True),
                             mode="keep")
        self.assertNotIn("spent", waiting.flags)

    def test_next_run_only(self):
        ev = R.evaluate("襁褓中的猫", R.Facts())
        self.assertIn("next_run_only", ev.flags)
        self.assertIn("下次探索开局", ev.why())

    def test_ending_items_follow_the_goal(self):
        ii = R.evaluate("沙盘α", facts(goal=2))
        i = R.evaluate("沙盘α", facts(goal=1))
        self.assertGreater(ii.score, i.score)                 # ENDING_W: ending-II item, a handicap otherwise
        self.assertIn("ending", ii.flags)

    def test_rank_is_the_same_evaluate(self):
        f = facts(CURRENT, presence=CURRENT_PRES)
        names = ["悲伤的红", "坚御之手", "皇帝的收藏", "林中小手"]
        r = R.rank(names, f)
        self.assertEqual([e.name for e in r][0], "悲伤的红")
        for e in r:
            self.assertEqual(e.score, R.evaluate(e.name, f).score)


class Integration(unittest.TestCase):
    def test_relic_values_uses_eval_and_caps(self):
        c = K.ctx(pd=K.bare(), squad=[K.op("机械师"), K.op("冬时")], floor=3)
        v, why, cites = L.relic_values(["坚御之手"], None, c)["坚御之手"]
        self.assertIn("relic_eval", cites)
        self.assertIn("效果评估", why)
        self.assertLessEqual(v, L.RELIC_EVAL_MAX)

    def test_effect_estimate_never_critical(self):
        c = K.ctx(pd=K.bare(), floor=1)
        v, why, _c = L.relic_values(["失落之钥"], None, c)["失落之钥"]
        self.assertLessEqual(v, L.RELIC_EVAL_MAX)
        self.assertIn("封顶", why)

    def test_tier_still_rules_but_fit_caps(self):
        c = K.ctx(squad=[K.op("予愿安洁莉娜")], floor=1)
        self.assertGreaterEqual(L.relic_values(["悲伤的红"], None, c)["悲伤的红"][0], 90.0)   # must stays must
        orig = L.relic_evals

        def no_fit(names, page, ctx, mode="acquire"):
            out = orig(names, page, ctx, mode)
            for ev in out.values():
                ev.fit = "none"
            return out
        L.relic_evals = no_fit
        try:
            v, why, cites = L.relic_values(["悲伤的红"], None, c)["悲伤的红"]
        finally:
            L.relic_evals = orig
        self.assertLess(v, 50)  # a combat-only pickup with no beneficiary cannot win on its list rating
        self.assertIn("relic_eval.fit", cites)

    def test_pick_card_same_path(self):
        c = K.ctx(pd=K.bare(), squad=[K.op("机械师"), K.op("冬时")], floor=3)
        card = T.PickCard(name="坚御之手", category="收藏品", effect="")
        pv, pwhy, pc = L.pick_value(card, c)
        rv = L.relic_values(["坚御之手"], None, c)["坚御之手"]
        self.assertEqual(pv, rv[0])
        self.assertIn("relic_eval", pc)

    def test_unknown_name_keeps_old_fallback(self):
        c = K.ctx(pd=K.bare(), floor=2)
        v, why, cites = L.relic_values(["完全没见过的藏品"], None, c)["完全没见过的藏品"]
        self.assertIn("R-L-22", cites)
        self.assertNotIn("relic_eval", cites)

    def test_keep_values(self):
        c = K.ctx(pd=K.bare(), floor=2)
        kv = L.relic_keep_values(["林中小手"], None, c)["林中小手"]
        self.assertEqual(kv[0], R.NEUTRAL)
        self.assertIn("relic_eval.keep", kv[2])

    def test_switch_off_restores_old_base(self):
        c = K.ctx(pd=K.bare(), squad=[K.op("机械师")], floor=3)
        L.RELIC_EVAL_BASE_ON = False
        try:
            v, why, cites = L.relic_values(["坚御之手"], None, c)["坚御之手"]
        finally:
            L.RELIC_EVAL_BASE_ON = True
        self.assertNotIn("relic_eval", cites)


if __name__ == "__main__":
    unittest.main()

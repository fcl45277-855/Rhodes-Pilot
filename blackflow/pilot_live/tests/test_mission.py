from copy import deepcopy
import json
import unittest

from tests.test_c_helpers import ctx
from bfpilot import mission, types as T


def context(ending="I", floor=2, squad="文明开化分队"):
    return ctx(T.RunState(run_id="a", squad_name=squad, floor=floor, target_ending=ending, box_count=0,
                          ingots=18, ap=3, ap_seen_step=10, flags={"relic_count_hud": 0}))


def board():
    return dict(run_id="a", step=10, floor=2, issues=[], movement=dict(
        policy_applied=True, reserve_ap=1, first_legs=[{"dst": [1, 0]}],
        items=[dict(name="标准引擎", usable=True), dict(name="小八界", usable=False)]),
        nodes=[
            dict(cell=[1, 0], kind="得偿所愿", value=50),
            dict(cell=[2, 0], kind="作战", value=90),
            dict(cell=[3, 0], kind="秘境行商", shop={"visits": 1}, value=100),
            dict(cell=[4, 0], kind="先行一步", value=80, impassable=True),
            dict(cell=[5, 0], kind="不期而遇", value=60, forbidden=True),
            dict(cell=[6, 0], kind="紧急作战", value=99, visited=True)])


class BriefTest(unittest.TestCase):
    def brief(self, c, p=None, snapshot=None):
        p = p or T.Page(T.PageKind.MAP)
        original = deepcopy((c.state, c.config, c.vars, p, snapshot))
        out = mission.strategic_brief(c, p, snapshot)
        self.assertEqual(original, (c.state, c.config, c.vars, p, snapshot))
        self.assertEqual(json.loads(json.dumps(out, allow_nan=False)), out)
        return out

    def test_ending_keys_change_when_the_inventory_is_confirmed(self):
        for ending, name in (("II", "沙盘β"), ("III", "怦然信标"), ("IV", "谒日之祈")):
            with self.subTest(ending=ending):
                c = context(ending)
                def status():
                    return self.brief(c)["stage"]["ending_keys"][0]["status"]
                self.assertEqual(status(), "unmet")
                c.state.flags["relic_count_hud"] = 1
                self.assertEqual(status(), "unknown")
                c.state.relics.append(name)
                self.assertEqual(status(), "met")
        self.assertFalse(self.brief(context())["stage"]["ending_keys"])

    def test_squad_and_ending_filter_goals_and_checks(self):
        c = context(floor=1)
        out = self.brief(c)
        self.assertEqual(out["trade"]["exit_min"], 20)
        self.assertIn("不追猎", out["stage"]["guidance"][0]["advice"])
        checks = {x["id"]: x["status"] for x in out["stage"]["checklist"]}
        self.assertEqual(checks["MP-CIV-F1-C02"], "unmet")
        c.state.ingots = 20
        checks = {x["id"]: x["status"] for x in self.brief(c)["stage"]["checklist"]}
        self.assertEqual(checks["MP-CIV-F1-C02"], "met")
        rows = self.brief(context(squad="多边贸易分队"))["stage"]["guidance"]
        self.assertTrue(any(r["id"].startswith("MP-MB") for r in rows))
        self.assertNotIn("谒日之祈", str(rows))

    def test_relics_before_recruiting(self):
        for floor in (1, 2, 3, 4):
            brief = self.brief(context("II", floor))
            self.assertIn("终局持有藏品净增", brief["priority"])
            self.assertIn("招募只顺路", brief["priority"])
            self.assertIn("前两层不招塔露拉" if floor < 3 else "无需已有精二主力",
                          "".join(brief["preferences"]))

    def test_guide_takes_precedence_over_old_preferences(self):
        brief = self.brief(context())
        self.assertIn("攻略为先", brief["priority"])
        self.assertIn("临时招募", "".join(brief["preferences"]))
        self.assertIn("狙击抓位靠后", "".join(brief["preferences"]))
        self.assertNotIn("狙击", "".join(brief["constraints"]))
        self.assertNotIn("临时招募", "".join(brief["constraints"]))
        self.assertIn("战斗交接", "".join(brief["constraints"]))

    def test_second_floor_goal_counts_only_distinct_deployable_sixes(self):
        c = context(floor=1, squad="地质调查分队")
        c.state.squad = [T.OperatorEntry("机械师"), T.OperatorEntry("维什戴尔", away=True)]
        one = self.brief(c)
        self.assertEqual(one["team"]["second_floor_six_gap"], 1)
        self.assertIn("召集同伴", one["preferences"][0])
        c.state.squad[1].away = False
        two = self.brief(c)
        self.assertEqual(two["team"]["second_floor_six_gap"], 0)
        self.assertFalse(any("进二层前" in msg for msg in two["preferences"]))
        c.state.floor = 2
        self.assertNotIn("second_floor_six_gap", self.brief(c)["team"])

    def test_no_deployable_six_and_visited_shop(self):
        c = context()
        c.state.squad = [T.OperatorEntry("机械师", away=True)]
        out = self.brief(c, snapshot=board())
        self.assertTrue(out["team"]["avoid_fights"])
        self.assertEqual(out["map"]["source"], "current")
        self.assertEqual(out["map"]["usable_items"], ["标准引擎"])
        self.assertEqual([r["cell"] for r in out["map"]["opportunities"]], [[1, 0]])
        c.state.squad[0].away = False
        out = self.brief(c, snapshot=board())
        self.assertFalse(out["team"]["avoid_fights"])
        first = out["map"]["opportunities"][0]
        self.assertEqual(first["kind"], "作战")
        self.assertFalse(first["first_leg"])

    def test_old_map_is_never_a_source_of_live_moves(self):
        c = context()
        p = T.Page(T.PageKind.LOOT)
        old = board()
        old["step"] = 9
        c.state.flags["llm_last_map"] = old
        result = self.brief(c, p)["map"]
        self.assertEqual(result["source"], "previous")
        self.assertEqual(result["opportunities"], [])
        self.assertEqual(self.brief(c, snapshot=old)["map"]["source"], "previous")
        old["floor"] = 1
        self.assertEqual(self.brief(c, p)["map"]["source"], "unknown")
        old.update(floor=2, run_id="b")
        self.assertEqual(self.brief(c, p)["map"]["source"], "unknown")

    def test_map_issues_and_stale_resources_are_visible(self):
        c = context()
        c.state.ap_seen_step = 3
        c.state.life, c.state.life_stale = 6, True
        c.state.flags["inv_unsure"] = True
        snapshot = board()
        snapshot["issues"].append("连线待复核")
        out = self.brief(c, snapshot=snapshot)
        self.assertEqual(out["map"]["opportunities"], [])
        self.assertIsNone(out["resources"]["life"])
        self.assertIsNone(out["resources"]["ap"])
        self.assertFalse(out["resources"]["parts_complete"])

    def test_bank_plan_uses_current_configuration_and_real_shop_type(self):
        c = context()
        c.config.bank_mode = "reserve"
        c.config.bank_cash_target = 15
        c.config.bank_keep_balance = 33
        p = T.Page(T.PageKind.SHOP, payload=T.ShopPage(
            "诡意行商", kind="strange", ingots=18, investment_xy=(780, 401), investment_balance=150))
        trade = self.brief(c, p)["trade"]
        self.assertEqual(trade["bank_min"], 33)
        self.assertEqual(trade["bank_check"]["op"], "open")
        self.assertNotIn("xy", trade["bank_check"])
        p.payload.kind = "secret"
        self.assertNotIn("bank_check", self.brief(c, p)["trade"])
        c.config.bank_mode = "off"
        p.payload.kind = "strange"
        self.assertNotIn("bank_check", self.brief(c, p)["trade"])

    def test_empty_context_is_json_serializable(self):
        out = self.brief(ctx(), T.Page(T.PageKind.UNKNOWN))
        self.assertEqual(out["map"]["source"], "unknown")
        self.assertTrue(out["team"]["squad_unknown"])

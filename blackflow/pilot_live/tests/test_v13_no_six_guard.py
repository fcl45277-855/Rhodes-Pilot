"""USER-NO6-20261127 — no fight without a deployable 6★ (bfpilot/no_six_guard.py + policy_nodes / policy_ops / events).

Live session desktop_app/userdata/sessions/20261127-101220-start-b1d9182e (多边贸易, 难度 10, F2 甜美的伤口):
  1654  plan 先行一步 → 未知的诡秘 → 未知的凶戾(2,3) → 险路尽头(1,3)
  1658  未涉足之树 「尝试探索树的内部」 → 派 予愿安洁莉娜 (the only formal 6★; 机械师 = support_temp).
        policy_ops.rest_floor_no_battle read the plan as battle-free: FS_BATTLE_WORDS had no 「凶戾」.
  1680  选中 未知的凶戾 (AP 2, 命 2) / 1681 步行前往 → 1682 formation 冬时 / 深海色 / 罗小黑 → the user backed out.
State now (fixtures_no6/run_state_after_1682.json, a copy of pilot_live/state/run_state.json): F2 (2,2), AP 2, life 2
(stale), 报废假肢 ×2 (「相邻8格内任意节点，可移动1次」, both reserved max_spend 0 by the carry rule).
Expected: 报废假肢 → 险路尽头(1,3) (diagonal from (2,2)); never the 未知的凶戾, never a hunt.

Fixtures: the session's raw `ark see` pages (1680 / 1681 / 1658), the 1654 floor_plan and 1680 pending from
decisions.jsonl.  Offline: no daemon, no ark, no game input; blackflow.db read-only."""
import copy
import json
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import test_c_helpers as CH  # noqa: E402
import test_v11_vod_jw_xh as X  # noqa: E402

from bfpilot import engine as E  # noqa: E402
from bfpilot import no_six_guard as NG  # noqa: E402
from bfpilot import parse as PA  # noqa: E402
from bfpilot import policy_events as PE  # noqa: E402
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import policy_ops as PO  # noqa: E402
from bfpilot import route as R  # noqa: E402
from bfpilot import state as S  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import ActKind, DecisionKind  # noqa: E402

FX = os.path.join(HERE, "fixtures_no6")
OLD_FS_WORDS = ("作战", "据点", "狭路", "恶敌", "追猎")
_BASE: list = []


def base_state():
    if not _BASE:
        _BASE.append(S.load_state(os.path.join(FX, "run_state_after_1682.json"), mode="live"))
    st = copy.deepcopy(_BASE[0])
    st.pending = None
    return st


def live_1680():
    """The state as it was at steps 1680 / 1681: life 2 read fresh (the console says 命2)."""
    st = base_state()
    st.life_stale = False
    return st


def page(name):
    t = open(os.path.join(FX, name), encoding="utf-8").read()
    i, j = t.find("# scene"), t.find("## exec")
    return PA.classify(T.Observation(see=E.parse_see_text(t[i:j if j > 0 else None]), source="fixture"))


def decisions():
    return json.load(open(os.path.join(FX, "decisions_1654_1680.json"), encoding="utf-8"))


def decide(st, name, guard=True):
    pg = page(name)
    with mock.patch.object(NG, "NO6_ON", guard):
        return PN.decide_map(pg, X.ctx_of(st, pg))


def plan_of(d):
    fp = (d.memo or {}).get("flags.floor_plan") or {}
    return [(lg["mode"], tuple(lg["dst"]), lg["purpose"]) for lg in fp.get("legs") or []], fp.get("end")


def at_1658(parts=True):
    """Step 1658 (未涉足之树 on 先行一步 (2,0), AP 4): 予愿 still present, shop / 诡秘 not visited yet, the 1654 plan."""
    st = base_state()
    for e in st.squad:
        if e.name == "予愿安洁莉娜":
            e.away = False
    st.ap = 4
    fm = st.floors["2"]
    fm.player_cell = (2, 0)
    for k in ("2,1", "2,2"):
        fm.nodes[k].visited = False
    st.flags["floor_plan"] = decisions()["floor_plan_1654"]
    for k in ("forward_step_send", "forward_step_option", "forward_step_floor"):
        st.flags.pop(k, None)
    if not parts:
        st.parts = [p for p in st.parts if p.name != "报废假肢"]
    return st


def no_parts(st):
    st.parts = [p for p in st.parts if p.name != "报废假肢"]
    return st


# ================================================================================================ map replay
class TestSessionMap(unittest.TestCase):
    def test_1680_old_reproduces_the_live_battle_pick(self):
        d = decide(live_1680(), "1680_map.txt", guard=False)
        self.assertEqual(d.action.kind, ActKind.SELECT_NODE, d.reason)
        self.assertIn("未知的凶戾", d.action.label)

    def test_1680_guard_takes_the_item_exit(self):
        d = decide(live_1680(), "1680_map.txt")
        self.assertEqual(d.kind, DecisionKind.ACT, d.reason)
        self.assertEqual(d.action.kind, ActKind.OPEN_MOVE_PANEL, d.reason)      # load 报废假肢 first (H-09)
        self.assertEqual(d.pending.target, "报废假肢")
        legs, end = plan_of(d)
        self.assertEqual(legs, [("报废假肢", (1, 3), "exit")])
        self.assertEqual(end, "exit")

    def test_current_state_guard_never_hunts(self):
        """Even a stale life reading allows the confirmed item exit, regardless of shop revisit value."""
        st = base_state()
        self.assertTrue(st.life_stale)
        d = decide(st, "1680_map.txt")
        self.assertEqual(plan_of(d), ([("报废假肢", (1, 3), "exit")], "exit"))

    def test_1681_stale_battle_hop_is_not_executed(self):
        p = decisions()["pending_1680"]

        def st_with_hop():
            st = live_1680()
            st.pending = T.Pending(p["kind"], p["target"], dict(p["data"]), ttl=p["ttl"])
            return st
        old = decide(st_with_hop(), "1681_map.txt", guard=False)
        self.assertEqual(old.action.kind, ActKind.GO, old.reason)                 # the live 步行前往 未知的凶戾
        d = decide(st_with_hop(), "1681_map.txt")
        self.assertEqual(d.action.kind, ActKind.CLOSE_PANEL, d.reason)           # close, re-plan battle-free
        self.assertTrue(d.clear_pending)
        self.assertIn("USER-NO6-20261127", d.cites)

    def test_no_movers_rechecks_inventory_then_stops(self):
        st = no_parts(live_1680())
        d = decide(st, "1680_map.txt")
        self.assertEqual(d.action.kind, ActKind.OPEN_MOVE_PANEL, d.reason)       # 盘点: read every mover once
        self.assertTrue(d.memo.get("flags.no6_recheck_f2"))
        self.assertTrue(d.pending.data.get("scan"))
        st.flags["no6_recheck_f2"] = True
        d2 = decide(st, "1680_map.txt")
        self.assertEqual(d2.kind, DecisionKind.STOP, d2.reason)
        self.assertIn("没有不经过战斗的出口", d2.question)
        self.assertIn("予愿安洁莉娜", d2.question)
        self.assertIn("下一层开始才归队", d2.question)
        self.assertIn("USER-NO6-20261127", d2.cites)

    def test_formal_six_lifts_the_guard(self):
        st = live_1680()
        st.squad.append(T.OperatorEntry("维什戴尔", promoted=True, source="recruit"))
        d = decide(st, "1680_map.txt")
        self.assertEqual(d.action.kind, ActKind.SELECT_NODE, d.reason)           # the normal planner again
        self.assertIn("未知的凶戾", d.action.label)

    def test_pending_event_battle_not_entered(self):
        st = live_1680()
        with mock.patch.object(PN, "pending_event_battle", return_value=("狭路相逢", (640, 600))):
            d = decide(st, "1680_map.txt")
        self.assertEqual(d.kind, DecisionKind.STOP, d.reason)
        self.assertIn("不点出发前往", d.question)


# ================================================================================================ 先行一步
class TestForwardStep1658(unittest.TestCase):
    def old(self, st):
        with mock.patch.object(NG, "NO6_ON", False), mock.patch.object(PO, "FS_BATTLE_WORDS", OLD_FS_WORDS), \
                mock.patch.object(NG, "battle_free_exit", lambda ctx: (None, "")):
            return PO.forward_step_option(X.ctx_of(st))

    def test_old_sent_the_only_six(self):
        self.assertEqual(self.old(at_1658())[:2], ("尝试探索树的内部", "予愿安洁莉娜"))
        self.assertEqual(self.old(at_1658(parts=False))[:2], ("尝试探索树的内部", "予愿安洁莉娜"))

    def test_safe_route_with_parts_allows_sending(self):
        ok, why = NG.battle_free_exit(X.ctx_of(at_1658()))
        self.assertTrue(ok, why)
        self.assertIn("报废假肢→(1, 3)", why)
        opt, op, why, _c = PO.forward_step_option(X.ctx_of(at_1658()))
        self.assertEqual((opt, op), ("尝试探索树的内部", "予愿安洁莉娜"), why)

    def test_no_safe_route_keeps_the_core(self):
        st = at_1658(parts=False)
        self.assertFalse(NG.battle_free_exit(X.ctx_of(st))[0])
        self.assertIn("最后一个能上场的六星", NG.forward_send_block(X.ctx_of(st), "予愿安洁莉娜"))
        opt, op, why, _cites = PO.forward_step_option(X.ctx_of(st))
        self.assertNotEqual(op, "予愿安洁莉娜", why)                       # rest_floor_no_battle is False now

    def test_send_gate_holds_for_any_rule(self):
        """Even when a rule's own condition says send (here rest_floor_no_battle forced True), the last 6★ stays."""
        st = at_1658(parts=False)
        with mock.patch.object(PO, "rest_floor_no_battle", return_value=True):
            opt, op, why, cites = PO.forward_step_option(X.ctx_of(st))
        self.assertNotEqual(op, "予愿安洁莉娜", why)
        self.assertIn("USER-NO6-20261127", cites)
        self.assertIn("最后一个能上场的六星", why)

    def test_template_exit_is_no_proof(self):
        """(0,1) is a template exit cell labelled 未知的诡秘: walking there is not a proven way out."""
        st = at_1658(parts=False)
        g = NG.memory_graph(X.ctx_of(st))
        self.assertEqual(g.nodes[(0, 1)].kind, T.NodeKind.UNKNOWN_SECRET)
        self.assertNotIn((0, 1), NG.memory_request(X.ctx_of(st), g).exits)

    def test_rest_floor_words(self):
        st = at_1658(parts=False)
        with mock.patch.object(PO, "FS_BATTLE_WORDS", OLD_FS_WORDS), \
                mock.patch.object(NG, "battle_free_exit", lambda ctx: (None, "")):
            self.assertTrue(PO.rest_floor_no_battle(X.ctx_of(st)))            # the live bug
        self.assertFalse(PO.rest_floor_no_battle(X.ctx_of(st)))
        self.assertTrue(PO.rest_floor_no_battle(X.ctx_of(at_1658())))         # the item exit is proven


# ================================================================================================ who counts
class TestSixStatus(unittest.TestCase):
    def test_live_state(self):
        s = NG.six_status(X.ctx_of(base_state()))
        self.assertEqual(s.active, [])
        why = dict(s.excluded)
        self.assertIn("先行一步", why["予愿安洁莉娜"])
        self.assertIn("临时支援", why["机械师"])

    def test_counts(self):
        st = base_state()
        cases = [
            (T.OperatorEntry("维什戴尔", source="recruit"), True),
            (T.OperatorEntry("维什戴尔", hired=True, source="hire"), False),
            (T.OperatorEntry("维什戴尔", source="emergency"), False),
            (T.OperatorEntry("维什戴尔", temp=True, source="recruit"), True),     # a (临时) recruit is a member
            (T.OperatorEntry("维什戴尔", temp=True, source="special"), True),
            (T.OperatorEntry("维什戴尔", temp=True, source="loot"), True),
            (T.OperatorEntry("维什戴尔", temp=True, source="initial"), True),
            (T.OperatorEntry("维什戴尔", temp=True, source=""), False),
            (T.OperatorEntry("某不存在的干员", source="recruit"), False),          # unknown rarity never counts
        ]
        for e, ok in cases:
            with self.subTest(e=e):
                s2 = copy.deepcopy(st)
                s2.squad = list(s2.squad) + [e]
                self.assertEqual(NG.six_status(X.ctx_of(s2)).ok, ok)

    def test_used_one_shot_mechanic(self):
        st = base_state()
        st.squad = [T.OperatorEntry("机械师", source="support_temp", temp=True)]
        st.flags["no6_confirmed"] = ["机械师"]
        self.assertTrue(NG.six_status(X.ctx_of(st)).ok)
        st.flags["temp_mechanic_used"] = True
        self.assertFalse(NG.six_status(X.ctx_of(st)).ok)

    def test_formal_mechanic_after_one_shot_was_used(self):
        st = base_state()
        st.squad = [T.OperatorEntry("机械师", source="recruit")]
        st.flags["temp_mechanic_used"] = True
        self.assertTrue(NG.six_status(X.ctx_of(st)).ok)

    def test_empty_squad_is_guarded(self):
        st = base_state()
        st.squad = []
        s = NG.six_status(X.ctx_of(st))
        self.assertFalse(s.ok)
        self.assertTrue(s.squad_unknown)
        self.assertIn("读不到", s.summary())

    def test_confirmed_flag(self):
        st = base_state()
        st.flags["no6_confirmed"] = ["机械师"]                  # e.g. the user confirmed the support 机械师 deploys
        self.assertEqual(NG.six_status(X.ctx_of(st)).active, ["机械师"])
        st.flags["no6_confirmed"] = ["予愿安洁莉娜"]             # away stays away
        self.assertFalse(NG.six_status(X.ctx_of(st)).ok)


# ================================================================================================ building blocks
class TestGuardParts(unittest.TestCase):
    def test_go_block(self):
        ctx = X.ctx_of(base_state())
        for kt, name, kind in (("作战", "未知的凶戾", "作战"), ("作战", "虫虫游戏厅", "作战"),
                               ("", "险路恶敌", T.NodeKind.BOSS.value), ("", "", T.NodeKind.UNKNOWN_OMINOUS.value)):
            with self.subTest(name=name):
                sel = T.SelectedNode(kind_text=kt, name=name)
                self.assertIsNotNone(NG.go_block(sel, {"kind": kind}, ctx))
        sel = T.SelectedNode(kind_text="事件", name="险路尽头")
        self.assertIsNone(NG.go_block(sel, {"kind": T.NodeKind.DEAD_END.value, "purpose": "exit"}, ctx))
        sel = T.SelectedNode(kind_text="“盲遇”", name="未知的诡秘")
        self.assertIsNone(NG.go_block(sel, {"kind": T.NodeKind.UNKNOWN_SECRET.value}, ctx))

    def tiny(self, mid_kind, exit_kind=T.NodeKind.DEAD_END):
        K = T.NodeKind
        cells = {(0, 0): (K.PLAYER, "★我"), (1, 0): (mid_kind, mid_kind.value), (2, 0): (exit_kind, exit_kind.value)}
        nodes = {}
        for c, (k, lb) in cells.items():
            gn = T.GNode(cell=c, kind=k, label=lb, visited=c == (0, 0))
            gn.passable = R._passable(gn)
            nodes[c] = gn
        adj = {(0, 0): {(1, 0)}, (1, 0): {(0, 0), (2, 0)}, (2, 0): {(1, 0)}}
        g = T.FloorGraph(nodes=nodes, adj=adj, player=(0, 0), anchor=T.Anchor(player_cell=(0, 0)))
        req = T.PlanRequest(ap=3, values={(1, 0): 50.0}, exits={(2, 0): T.ExitGoal(kind=exit_kind, value=10.0)},
                            allow_no_exit=True, hunt_value=5.0)
        return g, req

    def test_guarded_planner_never_crosses_a_fight(self):
        g, req = self.tiny(T.NodeKind.BATTLE)
        self.assertNotEqual(R.plan(g, req).end, "none")                          # unguarded: through the fight
        gr = NG.GuardedRoute(R, NG.Guard(status=NG.SixStatus()))
        p = gr.plan(g, req)
        self.assertEqual(p.end, "none")                                         # no exit, no hunt
        g2, req2 = self.tiny(T.NodeKind.ENCOUNTER)
        self.assertEqual(gr.plan(g2, req2).end, "exit")

    def test_boss_exit_is_no_safe_exit(self):
        g, req = self.tiny(T.NodeKind.ENCOUNTER, exit_kind=T.NodeKind.BOSS)
        gr = NG.GuardedRoute(R, NG.Guard(status=NG.SixStatus()))
        self.assertEqual(gr.plan(g, req).end, "none")

    def test_unread_node_cannot_prove_a_battle_free_route(self):
        graph, request = self.tiny(T.NodeKind.UNREAD)
        planner = NG.GuardedRoute(R, NG.Guard(status=NG.SixStatus()))
        self.assertEqual(planner.plan(graph, request).end, "none")
        ctx = X.ctx_of(base_state())
        self.assertIsNotNone(NG.go_block(T.SelectedNode(name="？"), {"kind": "未知节点"}, ctx))
        self.assertIsNone(NG.go_block(T.SelectedNode(name="险路尽头"), {"kind": "未知节点"}, ctx))

    def test_route_wrap_scope(self):
        ctx = X.ctx_of(base_state())
        self.assertNotIsInstance(PN._route(), NG.GuardedRoute)
        tok = NG.enter(ctx, 2)
        try:
            self.assertIsInstance(PN._route(), NG.GuardedRoute)
        finally:
            NG.leave(tok)
        self.assertNotIsInstance(PN._route(), NG.GuardedRoute)


# ================================================================================================ events
class TestEventVeto(unittest.TestCase):
    def ev(self, opts):
        return CH.event_page("测试事件", opts, ys=[120 + 100 * i for i in range(len(opts))]).payload

    def test_battle_option_becomes_leave(self):
        ev = self.ev([("应战", "遭遇战斗"), ("离开", "多一事不如少一事")])
        with mock.patch.object(PE, "_choose_outer", return_value=("应战", "规则要打", ["X"])):
            t, why, cites = PE.choose(ev, X.ctx_of(base_state()))
        self.assertEqual(t, "离开", why)
        self.assertIn("USER-NO6-20261127", cites)

    def test_only_battle_options_ask(self):
        ev = self.ev([("应战", "遭遇战斗"), ("争夺", "遭遇战斗")])
        with mock.patch.object(PE, "_choose_outer", return_value=("应战", "规则要打", ["X"])):
            t, why, _c = PE.choose(ev, X.ctx_of(base_state()))
        self.assertIsNone(t, why)

    def test_pending_event_combat_is_rechecked_before_confirmation(self):
        pg = CH.event_page("测试事件", [("应战", "遭遇战斗"), ("离开", "结束事件")],
                           selected=0, confirm_xy=(930, 390))
        st = base_state()
        st.pending = T.Pending("event", "应战", {"title": "测试事件", "option": "应战",
                             "tapped": True, "memo": {"flags.event_battle_commit": {"option": "应战"}}})
        decision = PE.decide_event(pg, X.ctx_of(st, pg))
        self.assertEqual(decision.action.kind, ActKind.EVENT_OPTION)
        self.assertEqual(decision.pending.target, "离开")
        self.assertFalse(decision.pending.data["memo"])

    def test_with_six_unchanged(self):
        st = base_state()
        st.squad.append(T.OperatorEntry("维什戴尔", source="recruit"))
        ev = self.ev([("应战", "遭遇战斗"), ("离开", "多一事不如少一事")])
        with mock.patch.object(PE, "_choose_outer", return_value=("应战", "规则要打", ["X"])):
            self.assertEqual(PE.choose(ev, X.ctx_of(st))[0], "应战")


if __name__ == "__main__":
    unittest.main()

"""Tests for bfpilot.policy_ops (implementer E).  Offline only: hand-built pages mirroring the fixtures
(fixtures/option_cards_*, ticket_recruit_initial_1, recruit_1/2, recruit_done_1, ticket_keep_popup_1,
special_recruit_xianlujintou_*, xianxingyibu_*, emergency_hire_*, formation_1, squad_pick_*).  No daemon, no DB
writes (kb is a stub or None)."""
import json
import os
import sys
import unittest

PILOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PILOT_DIR not in sys.path:
    sys.path.insert(0, PILOT_DIR)

from bfpilot import types as T                      # noqa: E402
from bfpilot import policy_ops as P                 # noqa: E402
from bfpilot.types import ActKind, DecisionKind, PageKind, Safety  # noqa: E402

with open(T.POLICY_DATA_PATH, encoding="utf-8") as _f:
    RAW = json.load(_f)


class PD:
    """Minimal PolicyData stand-in (policy_common.PolicyData has the same .raw/.get/.cite_of)."""
    def __init__(self, raw):
        self.raw = raw

    def get(self, dotted, default=None):
        cur = self.raw
        for p in dotted.split("."):
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return default
        return cur

    def cite_of(self, dotted):
        parts = dotted.split(".")
        while parts:
            n = self.get(".".join(parts))
            if isinstance(n, dict) and isinstance(n.get("cite"), str):
                return n["cite"]
            parts.pop()
        return ""


class KbStub:
    """Read-only DB stand-in: v_owned_ops-like rows."""
    ROWS = {
        "维什戴尔": {"name": "维什戴尔", "elite": 2, "rarity": 6, "profession": "狙击"},
        "机械师": {"name": "机械师", "elite": 2, "rarity": 6, "profession": "重装"},
        "卡达": {"name": "卡达", "elite": 2, "rarity": 4, "profession": "术师"},
        "三角初华": {"name": "三角初华", "elite": 2, "rarity": 5, "profession": "辅助"},
    }

    def op(self, name):
        return self.ROWS.get(name)

    def stage(self, name, emergency=False):
        if name == "急不可耐":
            return {"character_limit": 6, "initial_cost": 20, "total_enemies": 16, "elite_count": 7}
        return None


def ctx(squad=(), floor=None, hope=None, ingots=None, squad_name=None, ending="I", flags=None, pending=None,
        step_title=None, config=None, vars=None, kb=None, relics=(), box=(None, None), stored=()):
    st = T.RunState(run_id="test", mode="fixture", floor=floor, hope=hope, ingots=ingots, squad_name=squad_name,
                    target_ending=ending, flags=dict(flags or {}), pending=pending, step_title=step_title,
                    relics=list(relics), stored_tickets=list(stored))
    st.box_count, st.box_cap = box
    st.squad = [e if isinstance(e, T.OperatorEntry) else T.OperatorEntry(name=e) for e in squad]
    return T.Ctx(state=st, config=config or T.PilotConfig(), pd=PD(RAW), kb=kb, step=7, vars=dict(vars or {}))


def op(name, promoted=None, hired=False, temp=False, away=False):
    return T.OperatorEntry(name=name, promoted=promoted, hired=hired, temp=temp, away=away)


def page(kind, payload, actions=(), hud=None):
    return T.Page(kind=kind, payload=payload, actions=list(actions), hud=hud)


def taps(decision):
    a = decision.action
    return a.script if a is not None else ""


def msq(decision):
    """The 'squad' memo as state.apply will store it (T.from_jsonable of JSON dicts)."""
    raw = decision.memo["squad"]
    for e in raw:
        assert isinstance(e, dict), "squad memo must be JSON dicts (state.apply uses from_jsonable)"
    return T.from_jsonable(list[T.OperatorEntry], raw)


class Base(unittest.TestCase):
    def assertDecision(self, d):
        """Every decision carries a reason and citations; never a battle start; never FORBIDDEN/NEEDS_USER."""
        self.assertIsInstance(d, T.Decision)
        self.assertTrue(d.reason, "reason missing")
        self.assertTrue(d.cites, "cites missing")
        if d.action is not None:
            self.assertNotEqual(d.action.kind, ActKind.BATTLE_START)
            self.assertIn(d.action.safety, (Safety.OK, Safety.COSTLY))
            self.assertNotIn("1080,667", d.action.script)
            self.assertNotIn("开始行动", d.action.script)
        if d.kind == DecisionKind.STOP:
            self.assertTrue(d.question)
        return d


# ----------------------------------------------------------------------------------------------------------
class TestCards(Base):
    def cards(self, step, opts, selected=None, confirm=None, more_right=False):
        return T.CardsPage(step=step, options=[T.CardOption(n, xy) for n, xy in opts], selected=selected,
                           confirm_xy=confirm, more_right=more_right)

    def test_squad_cards_1_no_preferred_stops(self):          # option_cards_1: 指挥/特勤/后勤/矛头
        cp = self.cards("选择分队", [("指挥分队", (170, 467)), ("特勤分队", (456, 467)), ("后勤分队", (740, 467)),
                                    ("矛头分队", (1022, 467))])
        d = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx()))
        self.assertEqual(d.kind, DecisionKind.STOP)

    def test_squad_cards_1_more_right_scrolls(self):
        cp = self.cards("选择分队", [("指挥分队", (170, 467)), ("矛头分队", (1022, 467))], more_right=True)
        d = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx()))
        self.assertEqual(d.action.kind, ActKind.SCROLL)
        self.assertTrue(d.action.script.startswith("swipe 1000,467 300,467"))

    def test_squad_cards_2_selected_confirms(self):            # option_cards_2: 远程战术分队 already selected
        cp = self.cards("选择分队", [("堡垒战术分队", (179, 467)), ("远程战术分队", (463, 413)),
                                    ("破坏战术分队", (748, 467)), ("高台突破分队", (1032, 467))],
                        selected="远程战术分队", confirm=(462, 597))
        d = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx(ending="I")))
        self.assertEqual(d.action.kind, ActKind.CARD_CONFIRM)
        self.assertIn("tap 462,597", d.action.script)
        self.assertEqual(d.memo["squad_name"], "远程战术分队")
        self.assertIn("R-S-03", d.cites)

    def test_squad_cards_2_choose(self):
        cp = self.cards("选择分队", [("堡垒战术分队", (179, 467)), ("远程战术分队", (463, 413))])
        d = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx(ending="I")))
        self.assertEqual(d.action.kind, ActKind.CHOOSE_CARD)
        self.assertIn("tap 463,413", d.action.script)
        self.assertEqual(d.pending.kind, "card")
        # ending II prefers 堡垒
        d2 = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx(ending="II")))
        self.assertIn("tap 179,467", d2.action.script)

    def test_support_cards_3(self):                            # option_cards_3
        cp = self.cards("选择支援", [("调查预付款", (355, 467)), ("空间租赁", (640, 467)), ("林间代步", (922, 466))])
        d = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx(squad_name="远程战术分队")))
        self.assertIn("tap 640,467", d.action.script)
        self.assertEqual(d.action.target, "空间租赁")
        # 踏足遍历 exception → 林间代步
        d2 = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx(squad_name="踏足遍历分队",
                                                                             vars={"squad": "踏足遍历"})))
        self.assertEqual(d2.action.target, "林间代步")

    def test_recruit_combo(self):
        cp = self.cards("选择招募组合", [("坚不可摧", (300, 467)), ("稳扎稳打", (640, 467))])
        d = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx(squad_name="远程战术分队")))
        self.assertEqual(d.action.target, "稳扎稳打")
        name, reason, cites = P.choose_card(cp, ctx(squad_name="远程战术分队"))
        self.assertEqual(name, "稳扎稳打")
        self.assertTrue(reason and cites)


# ----------------------------------------------------------------------------------------------------------
INITIAL_TICKETS = [T.Ticket("重装招募券", "招募一个重装干员", xy=(349, 517)),
                   T.Ticket("术师招募券", "招募一个术师干员", xy=(638, 517)),
                   T.Ticket("狙击招募券", "招募一个狙击干员", xy=(927, 517))]


class TestTickets(Base):
    def test_core_first_sniper(self):                          # ticket_recruit_initial_1
        c = ctx(squad_name="远程战术分队", step_title="初始招募", hope=6)
        d = self.assertDecision(P.decide_tickets(page(PageKind.TICKETS, T.TicketsPage(INITIAL_TICKETS)), c))
        self.assertEqual(d.action.kind, ActKind.USE_TICKET)
        self.assertEqual(d.action.target, "狙击招募券")
        self.assertIn("tap 927,517", d.action.script)
        self.assertEqual(d.pending.kind, "recruit")
        self.assertEqual(d.pending.data["cls"], "狙击")
        self.assertTrue(d.pending.data["initial"])

    def test_then_heavy_then_caster(self):
        c = ctx(squad_name="远程战术分队", step_title="初始招募")
        ts = [T.Ticket(t.name, t.desc, xy=None if t.name == "狙击招募券" else t.xy, used=t.name == "狙击招募券")
              for t in INITIAL_TICKETS]
        d = self.assertDecision(P.decide_tickets(page(PageKind.TICKETS, T.TicketsPage(ts)), c))
        self.assertEqual(d.action.target, "重装招募券")

    def test_all_used_stops(self):
        ts = [T.Ticket(t.name, used=True) for t in INITIAL_TICKETS]
        d = self.assertDecision(P.decide_tickets(page(PageKind.TICKETS, T.TicketsPage(ts)), ctx()))
        self.assertEqual(d.kind, DecisionKind.STOP)


# ----------------------------------------------------------------------------------------------------------
def recruit_2():
    cards = [("维什戴尔", 4, (659, 183)), ("提丰", 4, (1031, 184)), ("娜仁图亚", 4, (658, 320)), ("黑", 4, (1013, 320)),
             ("蕾缪安", 4, (639, 457)), ("远牙", 4, (1030, 458)), ("能天使", 4, (638, 595)), ("早露", 4, (1021, 595))]
    rc = [T.RecruitCard(n, hope=h, xy=xy) for n, h, xy in cards]
    rc += [T.RecruitCard("随机直升", hope=None, random_direct=True, xy=(634, 224)),
           T.RecruitCard("Yor", hope=None, suspect_ocr=True, xy=(498, 308)),
           T.RecruitCard("ARX", hope=None, suspect_ocr=True, xy=(499, 601))]
    return T.RecruitPage(hope=6, hope_max=6, cards=rc, confirm_xy=(1179, 677), giveup_xy=(970, 678), more_drag=True)


def recruit_1():
    rc = [T.RecruitCard("稀音", temp=True, promoted=True, hope=1, xy=(641, 183)),
          T.RecruitCard("菲亚梅塔", hope=4, xy=(1047, 183)),
          T.RecruitCard("随机直升", random_direct=True, xy=(1023, 224)),
          T.RecruitCard("三角初华", promoted=True, hope=1, xy=(648, 320)),
          T.RecruitCard("松桐", hope=2, xy=(1021, 321)),
          T.RecruitCard("桃金娘", promoted=True, hope=1, xy=(650, 457)),
          T.RecruitCard("月禾", hope=2, xy=(1021, 458)),
          T.RecruitCard("蕾缪安", hope=4, xy=(640, 594)),
          T.RecruitCard("能天使", hope=4, xy=(1038, 595))]
    return T.RecruitPage(hope=5, hope_max=22, cards=rc, keep_xy=(1095, 21), kept=0, keep_cap=3,
                         confirm_xy=(1179, 676), giveup_xy=(970, 678), more_drag=True)


MIDRUN_SQUAD = [op("维什戴尔", True), op("机械师", None), op("卡达"), op("三角初华"), op("乌啾"),
                op("稀音", temp=True), op("桃金娘")]


class TestRecruit(Base):
    def test_civilization_sniper_ticket_prices_wisadel_at_recruit_cost(self):
        from bfpilot import parse
        for hope in (7, 6, 5):
            with self.subTest(hope=hope):
                pend = T.Pending("recruit", "", {"cls": "狙击", "ticket": "狙击招募券"})
                c = ctx(squad_name="文明开化分队", floor=3, hope=hope, pending=pend)
                rp = parse.parse_recruit([f"希望={hope}/28 | 可招募: 维什戴尔 Lv80 希望6@658,183 | 铅踝 Lv1 希望0@1081,184"])
                decision = P.decide_recruit(page(PageKind.RECRUIT, rp), c)
                target = decision.pending.target if decision.pending else None
                self.assertEqual(target == "维什戴尔", hope >= 6)
                if hope >= 6:
                    self.assertFalse(decision.pending.data["direct"])

    def test_initial_sniper_picks_vish(self):                 # recruit_2
        pend = T.Pending("recruit", "", {"ticket": "狙击招募券", "cls": "狙击", "initial": True}, ttl=3)
        c = ctx(squad_name="远程战术分队", step_title="初始招募", hope=6, pending=pend)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, recruit_2()), c))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertIn("tap 659,183", d.action.script)
        self.assertEqual(d.pending.target, "维什戴尔")
        self.assertTrue(d.pending.data["direct"])
        self.assertIn("R-S-11", d.cites)
        # next observation: detail shows 维什戴尔 → 确认招募 (COSTLY hope 4), squad memo with promoted=True
        rp = recruit_2()
        rp.detail_name = "维什戴尔"
        c2 = ctx(squad_name="远程战术分队", step_title="初始招募", hope=6, pending=d.pending)
        d2 = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), c2))
        self.assertEqual(d2.action.kind, ActKind.RECRUIT_CONFIRM)
        self.assertIn("tap 1179,677", d2.action.script)
        self.assertEqual(d2.action.cost, {"hope": 4})
        self.assertEqual(d2.action.safety, Safety.COSTLY)
        self.assertTrue(d2.clear_pending)
        vish = [e for e in msq(d2) if e.name == "维什戴尔"][0]
        self.assertTrue(vish.promoted)
        self.assertEqual(vish.source, "initial")

    def test_detail_mismatch_stops(self):
        rp = recruit_2()
        rp.detail_name = "提丰"
        pend = T.Pending("recruit", "维什戴尔", {"picked": True, "hope": 4}, ttl=3)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), ctx(pending=pend)))
        self.assertEqual(d.kind, DecisionKind.STOP)

    def test_no_detail_after_pick_stops(self):
        # #54 (run 21): first a retry on the card's 「招募」 label, then (retap already done) a stop
        pend = T.Pending("recruit", "维什戴尔", {"picked": True, "hope": 4}, ttl=3)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, recruit_2()), ctx(pending=pend)))
        if d.kind != DecisionKind.STOP:
            self.assertEqual(d.action.kind, ActKind.PICK_CARD)
            self.assertTrue(d.pending.data.get("retap"))
        pend = T.Pending("recruit", "维什戴尔", {"picked": True, "hope": 4, "retap": True}, ttl=3)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, recruit_2()), ctx(pending=pend)))
        self.assertEqual(d.kind, DecisionKind.STOP)

    def test_midrun_low_value_stores_ticket(self):            # recruit_1: nothing core → keep ticket (R-R-02)
        c = ctx(squad=MIDRUN_SQUAD, floor=2, hope=5, squad_name="远程战术分队")
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, recruit_1()), c))
        self.assertEqual(d.action.kind, ActKind.SCROLL)  # run 13: first the other pages are looked at (recruit_scrolls), then keep
        c.state.flags["recruit_scrolls"] = 4
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, recruit_1()), c))
        # v10 P65 (user 11-12 09:55 order 「强力五星、四星精二 > 免费四星」 + 11-13 「就不要存券了」): the 4★ squad member
        # 桃金娘(进阶) for 1 hope comes before storing the ticket (was: keep, R-R-02) — to be confirmed with the user
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertIn("桃金娘", d.action.target or d.action.label)
        # never the 随机直升 pseudo-card, never a 5★ promotion
        for c_, s, why, _ in P.rank_recruit_cards(recruit_1(), c):
            if c_.random_direct or c_.name == "三角初华":
                self.assertLessEqual(s, 0, why)

    def test_main_carry_promotion_first(self):
        rp = T.RecruitPage(hope=5, cards=[T.RecruitCard("维什戴尔", promoted=True, hope=3, xy=(641, 183)),
                                          T.RecruitCard("机械师", promoted=True, hope=2, xy=(1047, 183)),
                                          T.RecruitCard("酒神", promoted=True, hope=3, xy=(648, 320))],
                           confirm_xy=(1179, 676), keep_xy=(1095, 21), kept=0, keep_cap=3)
        c = ctx(squad=[op("维什戴尔"), op("机械师"), op("酒神")], floor=2, hope=5)
        (kind, card), reason, cites = P.choose_recruit(rp, c)
        # v10 P66(a): user 11-13 「同时精二也是机械师优先精二」 (latest wins over 11-12 「有精二杰哥招杰哥」/ R-R-01)
        self.assertEqual((kind, card.name), ("recruit", "机械师"))
        self.assertIn("USER-RR-MECH-E2-FIRST", cites)
        rp_nomech = T.RecruitPage(hope=5, cards=[rp.cards[0], rp.cards[2]], confirm_xy=(1179, 676), keep_xy=(1095, 21),
                                  kept=0, keep_cap=3)
        (kind, card), reason, cites = P.choose_recruit(rp_nomech, c)
        self.assertEqual((kind, card.name), ("recruit", "维什戴尔"))
        self.assertIn("R-R-01", cites)
        # 酒神 never promoted with hope (R-R-21)
        ranked = {c_.name: s for c_, s, _, _ in P.rank_recruit_cards(rp, c)}
        self.assertLessEqual(ranked["酒神"], 0)
        # main C already E2 → 机械师 promotion (R-R-22)
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师"), op("酒神")], floor=2, hope=5)
        (kind, card), reason, cites = P.choose_recruit(rp, c2)
        self.assertEqual(card.name, "机械师")
        self.assertIn("R-R-22", cites)
        # promotion confirm updates the existing entry
        rp.detail_name = "机械师"
        pend = T.Pending("recruit", "机械师", {"picked": True, "hope": 2, "promotion": True, "promoted": True}, ttl=3)
        c3 = ctx(squad=[op("维什戴尔", True), op("机械师"), op("酒神")], floor=2, hope=5, pending=pend)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), c3))
        self.assertEqual(d.action.cost, {"hope": 2})
        mech = [e for e in msq(d) if e.name == "机械师"]
        self.assertEqual(len(mech), 1)
        self.assertTrue(mech[0].promoted)

    def test_vish_midrun_e1_saves_ticket(self):              # R-R-02: 维什戴尔 精一太弱 → 存券
        rp = T.RecruitPage(hope=7, cards=[T.RecruitCard("维什戴尔", hope=6, xy=(659, 183)),
                                          T.RecruitCard("梅", hope=0, xy=(1031, 184))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676))
        c = ctx(squad=[op("机械师"), op("卡达")], floor=2, hope=7, squad_name="远程战术分队")
        (kind, card), reason, cites = P.choose_recruit(rp, c)
        # user 2026-11-13 「不招五星六星的前提下，有免费四星先招免费四星」: the free 梅 beats storing for 维什戴尔
        self.assertEqual((kind, card.name), ("recruit", "梅"), reason)
        rp.cards = [c_ for c_ in rp.cards if c_.name != "梅"]
        (kind, card), reason, cites = P.choose_recruit(rp, c)
        self.assertEqual(kind, "keep")                       # no free 4★ → R-R-02 store as before
        self.assertIn("R-R-02", cites)
        # with enough hope to recruit AND promote now, take him
        rp.hope = 9
        (kind, card), reason, cites = P.choose_recruit(rp, ctx(squad=[op("机械师")], floor=2, hope=9))
        self.assertEqual((kind, card.name), ("recruit", "维什戴尔"))

    def test_mechanic_first_pick_heavy(self):
        rp = T.RecruitPage(hope=4, cards=[T.RecruitCard("机械师", hope=2, xy=(659, 183)),
                                          T.RecruitCard("古米", hope=0, xy=(1031, 184)),
                                          T.RecruitCard("斩业星熊", hope=4, xy=(658, 320))],
                           confirm_xy=(1179, 676))
        c = ctx(squad=[op("维什戴尔", True)], floor=1, hope=4)
        (kind, card), reason, cites = P.choose_recruit(rp, c)
        self.assertEqual(card.name, "机械师")

    def test_hope_reserved_for_main_c_e2(self):                # R-R-01 ②
        rp = T.RecruitPage(hope=4, cards=[T.RecruitCard("予愿安洁莉娜", hope=4, xy=(659, 183))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676))
        c = ctx(squad=[op("维什戴尔", False), op("机械师")], floor=2, hope=4)
        (kind, card), reason, cites = P.choose_recruit(rp, c)
        # user 2026-11-12 「强力六星精二=强力六星招募」: a T0–T2 6★ recruit is not held back for the main C's 精二
        self.assertEqual(kind, "recruit" if P.six_star_tier(c, "予愿安洁莉娜") in ("T0", "T1", "T2") else "keep")
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师")], floor=2, hope=4)
        (kind, card), reason, cites = P.choose_recruit(rp, c2)
        self.assertEqual((kind, card.name), ("recruit", "予愿安洁莉娜"))

    def test_no_keep_no_choice_stops(self):
        # v0.4 LIVE_RUN_GAPS #17 / #21 (user 「都没有就干脆不招」): with a 放弃 button the ticket is given up;
        # without one (or with hope.giveup_ticket_when_nothing false) it is still a STOP
        rp = T.RecruitPage(hope=0, cards=[T.RecruitCard("能天使", hope=4, lacking_hope=True, xy=(659, 183))],
                           confirm_xy=(1179, 676), giveup_xy=None)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), ctx(floor=3)))
        self.assertEqual(d.kind, DecisionKind.STOP)
        self.assertIn("放弃", d.question)
        self.assertIn("#21", d.cites)
        rp.giveup_xy = (970, 678)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), ctx(floor=3)))
        self.assertEqual(d.action.kind, ActKind.CANCEL)
        self.assertIn("tap 970,678", d.action.script)

    def test_recruit_done_enters_and_records(self):           # recruit_done_1
        rd = T.RecruitDone(team=["机械师", "阿米娅", "维什戴尔"], enter_xy=(1146, 421))
        c = ctx(squad=[op("维什戴尔", True)])
        d = self.assertDecision(P.decide_recruit_done(page(PageKind.RECRUIT_DONE, rd), c))
        self.assertEqual(d.action.kind, ActKind.ENTER_RUN)
        self.assertIn("tap 1146,421", d.action.script)
        names = [e.name for e in msq(d)]
        self.assertEqual(sorted(names), sorted(["维什戴尔", "机械师", "阿米娅"]))
        self.assertTrue([e for e in msq(d) if e.name == "维什戴尔"][0].promoted)


class TestTicketKeepAndSpecial(Base):
    def test_keep_popup_with_pending(self):                    # ticket_keep_popup_1
        tk = T.TicketKeepPopup(ticket="术师招募券(招募一个术师干员)", kept=0, cap=3, ok_xy=(805, 531), cancel_xy=(501, 531))
        c = ctx(pending=T.Pending("ticket_keep", "术师招募券", {}, ttl=3))
        d = self.assertDecision(P.decide_ticket_keep(page(PageKind.TICKET_KEEP, tk), c))
        self.assertEqual(d.action.kind, ActKind.KEEP_TICKET)
        self.assertIn("tap 805,531", d.action.script)
        self.assertEqual(d.memo["stored_tickets"], ["术师招募券"])
        self.assertTrue(d.clear_pending)

    def test_keep_popup_unexpected_cancels(self):
        tk = T.TicketKeepPopup(ticket="术师招募券", kept=0, cap=3, ok_xy=(805, 531), cancel_xy=(501, 531))
        d = self.assertDecision(P.decide_ticket_keep(page(PageKind.TICKET_KEEP, tk), ctx()))
        self.assertEqual(d.action.kind, ActKind.CANCEL)
        self.assertIn("tap 501,531", d.action.script)

    def test_special_recruit_flow(self):                       # special_recruit_xianlujintou_1
        sp = T.SpecialRecruitPage(tickets=[T.Ticket("术师招募券", note="(已有1名同类干员)", xy=(543, 134))],
                                  go_xy=(953, 583), leave_xy=(1237, 583))
        c = ctx(squad=[op("维什戴尔", True), op("机械师")], floor=2, stored=["术师招募券"])
        d = self.assertDecision(P.decide_special_recruit(page(PageKind.SPECIAL_RECRUIT, sp), c))
        self.assertEqual(d.action.kind, ActKind.USE_TICKET)
        self.assertIn("tap 543,134", d.action.script)
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师")], floor=2, stored=["术师招募券"], pending=d.pending)
        d2 = self.assertDecision(P.decide_special_recruit(page(PageKind.SPECIAL_RECRUIT, sp), c2))
        self.assertIn("tap 953,583", d2.action.script)
        self.assertEqual(d2.memo["stored_tickets"], [])
        self.assertEqual(d2.pending.kind, "recruit")

    def test_special_recruit_none_left(self):                  # special_recruit_xianlujintou_2
        sp = T.SpecialRecruitPage(go_xy=(952, 583), none_left=True)
        d = self.assertDecision(P.decide_special_recruit(page(PageKind.SPECIAL_RECRUIT, sp), ctx()))
        self.assertEqual(d.kind, DecisionKind.STOP)
        sp.leave_xy = (1237, 583)
        d = self.assertDecision(P.decide_special_recruit(page(PageKind.SPECIAL_RECRUIT, sp), ctx()))
        self.assertEqual(d.action.kind, ActKind.LEAVE)


# ----------------------------------------------------------------------------------------------------------
AVATARS = [(730, 224), (841, 224), (953, 224), (1064, 224), (1176, 224),
           (730, 334), (841, 334), (953, 334), (1064, 334), (1176, 334)]


def fs_page():
    return page(PageKind.FORWARD_STEP, T.ForwardStepPage(avatars=list(AVATARS), confirm_xy=(1050, 587),
                                                          back_xy=(751, 587)))


class TestForwardStep(Base):
    def test_formation_level_preserves_e2_mechanic(self):
        mech = op("机械师")
        mech.level = 86
        c = ctx(squad=[mech, op("酒神", False), op("凯尔希·思衡托", True)], floor=2,
                squad_name="文明开化分队", box=(4, 10))
        self.assertEqual(P.forward_step_option(c)[1], "酒神")
        self.assertTrue(P.is_e2(c, "机械师"))

    def test_e2_mechanic_excluded_even_with_spare_carry_and_explicit_source_rule(self):
        c = ctx(squad=[op("机械师", True), op("维什戴尔", True)], floor=3, ending="III")
        c.pd = PD({"special_nodes": {"forward_step": {"decision": [
            {"if": "has_beacon", "option": "尝试探索树的源头", "send": "机械师"}, {"else": "休息"}]}}})
        c.state.relics = ["怦然信标"]
        self.assertEqual(P.forward_step_option(c)[:2], ("休息", None))

    def test_option_mechanic_not_e2(self):
        c = ctx(squad=[op("维什戴尔", True), op("机械师", None), op("卡达")], floor=2, box=(4, 10))
        option, who, reason, cites = P.forward_step_option(c)
        self.assertEqual((option, who), ("尝试探索树的内部", "机械师"))
        self.assertIn("R-N-01", cites)

    def test_option_main_carry(self):
        c = ctx(squad=[op("维什戴尔", False), op("机械师", True)], floor=2)
        option, who, reason, cites = P.forward_step_option(c)
        self.assertEqual(who, "维什戴尔")

    def test_option_best_e1_six_star(self):
        c = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("赤刃明霄陈"), op("予愿安洁莉娜"), op("卡达")],
                floor=3)
        option, who, reason, cites = P.forward_step_option(c)
        # v0.4 LIVE_RUN_GAPS #27 / #29⑤ (user 11-10 22:15): 洁 counts and goes first (the old note is overridden)
        self.assertEqual((option, who), ("尝试探索树的内部", "予愿安洁莉娜"))
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("予愿安洁莉娜"), op("塔露拉", hired=True)], floor=3)
        option, who, reason, cites = P.forward_step_option(c2)
        self.assertEqual((option, who), ("尝试探索树的内部", "予愿安洁莉娜"))
        # without 洁: the best E1 6★ by tier; hired ops are never sent
        c3 = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("赤刃明霄陈"), op("卡达"),
                        op("塔露拉", hired=True)], floor=3)
        self.assertEqual(P.forward_step_option(c3)[:2], ("尝试探索树的内部", "赤刃明霄陈"))

    def test_option_source_for_ending_iii(self):
        c = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("卡达"), op("稀音", temp=True)], floor=3, ending="III")
        option, who, reason, cites = P.forward_step_option(c)
        self.assertEqual(option, "尝试探索树的源头")
        self.assertEqual(who, "稀音")

    def test_avatar_page_stops_naming_operator(self):          # xianxingyibu_1
        c = ctx(squad=[op("维什戴尔", True), op("机械师", None)], floor=2)
        d = self.assertDecision(P.decide_forward_step(fs_page(), c))
        self.assertEqual(d.kind, DecisionKind.STOP)
        self.assertIn("机械师", d.question)
        self.assertIn("R-N-02", d.cites)

    def test_avatar_index_given_by_user(self):
        c = ctx(squad=[op("维什戴尔", True), op("机械师", None)], floor=2, flags={"forward_step_avatar": 2})
        d = self.assertDecision(P.decide_forward_step(fs_page(), c))
        self.assertEqual(d.action.kind, ActKind.AVATAR)
        self.assertIn("tap 841,224", d.action.script)
        self.assertIsNone(d.memo["flags.forward_step_avatar"])
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师", None)], floor=2, pending=d.pending)
        selected = fs_page()
        self.assertIsNone(P.decide_forward_step(selected, c2).action)
        selected.payload.selected_name = "机械师"
        d2 = self.assertDecision(P.decide_forward_step(selected, c2))
        self.assertEqual(d2.action.kind, ActKind.CONFIRM)
        self.assertIn("tap 1050,587", d2.action.script)
        self.assertTrue([e for e in msq(d2) if e.name == "机械师"][0].away)


# ----------------------------------------------------------------------------------------------------------
def hire_page(rows, affordable, left=3):
    cards = []
    for n, price, state, xy, same in rows:
        cards.append(T.HireCard(n, price=price, price_state=state, same_class=same, xy=xy))
    return T.HirePage(keeper="佩德洛", left=left, cards=cards, affordable=affordable, hire_xy=(896, 584),
                      refresh_cost=4, refresh_xy=(417, 206), leave_xy=(1223, 582))


HIRE_1 = [("塔露拉", 4, "ok", (804, 180), 2), ("W", 4, "ok", (1210, 181), None), ("黑键", 4, "ok", (813, 331), 1),
          ("卡涅利安", 4, "ok", (1179, 331), 1), ("娜斯提", 4, "ok", (804, 481), 2),
          ("Stormeye", None, "hidden", (1172, 483), 2), ("Pith", None, "below", (814, 629), None),
          ("Touch", None, "below", (1189, 629), None)]
HIRE_2 = [("仇白", 4, "ok", (813, 181), 1), ("黑", 4, "ok", (1209, 181), None), ("浊心斯卡蒂", 4, "ok", (783, 331), 2),
          ("多萝西", 4, "ok", (1189, 331), None), ("予愿安洁莉娜", 4, "ok", (774, 481), None),
          ("郁金香", None, "hidden", (1188, 480), None)]
HIRE_3 = [("号角", 4, "ok", (814, 180), 1), ("年", 4, "ok", (1209, 180), None), ("信仰搅拌机", 4, "ok", (784, 330), 1),
          ("妮芙", 4, "ok", (1198, 330), None), ("真言", 4, "ok", (811, 480), 1)]


class TestHire(Base):
    def test_hire_1_hires_t1_not_planned(self):               # emergency_hire_1: 塔露拉 (T1, not a planned formal pick)
        hp = hire_page(HIRE_1, ["塔露拉", "W", "黑键", "卡涅利安", "娜斯提"])
        c = ctx(config=T.PilotConfig(recruit_system="talulah"), squad=MIDRUN_SQUAD, floor=3, ingots=20)
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), c))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertEqual(d.action.target, "塔露拉")            # operator name, never '4锭'
        self.assertNotIn("4锭", d.action.target)
        self.assertIn("tap 804,180", d.action.script)
        self.assertIn("R-SH-30", d.cites)
        c2 = ctx(config=T.PilotConfig(recruit_system="talulah"), squad=MIDRUN_SQUAD, floor=3, ingots=20, pending=d.pending)
        d2 = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), c2))
        self.assertEqual(d2.action.kind, ActKind.HIRE_CONFIRM)
        self.assertIn("tap 896,584", d2.action.script)
        self.assertEqual(d2.action.cost, {"ingots": 4})
        hired = [e for e in msq(d2) if e.hired]
        self.assertEqual([e.name for e in hired], ["塔露拉"])
        self.assertEqual(d2.memo["counters.hires_this_node"], 1)          # increment (state.py semantics)

    def test_memo_applies_through_state(self):
        """The squad / counters memos go through F's state.apply_memo when it is present."""
        try:
            from bfpilot import state as S
        except Exception as e:                                         # pragma: no cover
            self.skipTest(f"state.py not importable: {e}")
        hp = hire_page(HIRE_1, ["塔露拉"])
        c = ctx(config=T.PilotConfig(recruit_system="talulah"), squad=MIDRUN_SQUAD, floor=3, ingots=20,
                pending=T.Pending("hire", "塔露拉", {"price": 4}, ttl=3))
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), c))
        S.apply_memo(c.state, d.memo, 9)
        self.assertFalse(c.state.flags.get("_memo_errors"), c.state.flags.get("_memo_errors"))
        self.assertTrue(any(e.hired and e.name == "塔露拉" for e in c.state.squad))
        self.assertEqual(c.state.counters["hires_this_node"], 1)
        self.assertIsInstance(c.state.squad[0], T.OperatorEntry)

    def test_hire_2_planned_pick_not_hired_leave(self):       # emergency_hire_2: 予愿安洁莉娜 is a planned formal pick
        hp = hire_page(HIRE_2, ["仇白", "黑", "浊心斯卡蒂", "多萝西", "予愿安洁莉娜"])
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), ctx(squad=MIDRUN_SQUAD, floor=2, ingots=31)))
        # hidden-price cards below the fold (郁金香/Sharn/Touch): look once for 0 锭 5★ (R-SH-30), then leave
        self.assertEqual(d.action.kind, ActKind.SCROLL)
        self.assertEqual(d.memo.get("flags.hire_rows_scrolled"), True)
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), ctx(squad=MIDRUN_SQUAD, floor=2, ingots=31,
                                                                         flags={"hire_rows_scrolled": True})))
        self.assertEqual(d.action.kind, ActKind.LEAVE)
        self.assertIn("tap 1223,582", d.action.script)
        self.assertIsNone(d.memo.get("flags.hire_rows_scrolled"))   # live 11-11: kept until 确认离开 (first 离开 only arms it)

    def test_hire_3_poor_leave(self):                          # emergency_hire_3: cash 4, no T0/T1
        hp = hire_page(HIRE_3, ["号角", "年", "信仰搅拌机", "妮芙", "真言"])
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), ctx(squad=MIDRUN_SQUAD, floor=3, ingots=4)))
        self.assertEqual(d.action.kind, ActKind.LEAVE)

    def test_hire_cash_reserve(self):
        hp = hire_page(HIRE_1, ["塔露拉"])
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), ctx(config=T.PilotConfig(recruit_system="talulah"), squad=MIDRUN_SQUAD, floor=1, ingots=20,
                                                                         flags={"hire_rows_scrolled": True})))
        self.assertEqual(d.action.kind, ActKind.LEAVE)          # floor 1: 20-4 < 20 reserve
        self.assertIn("预留", d.reason)

    def test_hire_zero_cost_five_star(self):
        rows = [("赫默", 0, "ok", (804, 180), None), ("黑", 4, "ok", (1210, 181), None)]
        hp = hire_page(rows, ["赫默", "黑"])
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), ctx(squad=MIDRUN_SQUAD, floor=3, ingots=10)))
        self.assertEqual(d.action.target, "赫默")


# ----------------------------------------------------------------------------------------------------------
def formation_page(with_actions=True):
    members = [("维什戴尔", (281, 214)), ("机械师", (275, 339)), ("卡达", (277, 462)), ("三角初华", (301, 585)),
               ("乌啾", (665, 149)), ("稀音(临时)", (666, 273)), ("圣聆初雪", (683, 396))]
    fp = T.FormationPage(count=7, cap=7, members=[T.Member(n, temp="临时" in n, xy=xy) for n, xy in members],
                         start_xy=(1080, 667), quick_xy=(1003, 35))
    acts = []
    if with_actions:
        acts = [T.Action(ActKind.MEMBER, f"点成员 {n}", n, xy, f"tap {xy[0]},{xy[1]}", safety=Safety.NEEDS_USER)
                for n, xy in members]
        acts.append(T.Action(ActKind.BATTLE_START, "开始行动", "开始行动", (1080, 667), "tap 1080,667",
                             safety=Safety.FORBIDDEN, rule="H-04"))
    return page(PageKind.FORMATION, fp, acts)


class TestFormation(Base):
    def test_handover_only_no_input(self):                     # formation_1
        squad = [op("维什戴尔", True), op("机械师"), op("卡达"), op("酒神"), op("塔露拉", hired=True)]
        c = ctx(squad=squad, floor=1, vars={"stage": "急不可耐", "emergency": True}, kb=KbStub())
        d = self.assertDecision(P.decide_formation(formation_page(), c))
        self.assertEqual(d.kind, DecisionKind.HANDOVER)
        self.assertIsNone(d.action)
        t = d.handover_text
        self.assertIn("维什戴尔 S3 爆裂黎明", t)
        self.assertIn("机械师 S2 协防术式", t)
        self.assertIn("酒神 S2 群体性谵妄", t)
        self.assertIn("不要上: 塔露拉", t)
        self.assertIn("开始行动", t)
        self.assertIn("急不可耐", t)
        self.assertIn("initial_cost=20", t)
        self.assertIn("H-04", d.cites)

    def test_pick_mode_needs_flag_too(self):                   # C-01: config alone is not enough
        cfg = T.PilotConfig(formation_mode="pick_squad_and_skills")
        d = self.assertDecision(P.decide_formation(formation_page(), ctx(squad=[op("维什戴尔", True)], config=cfg)))
        self.assertEqual(d.kind, DecisionKind.HANDOVER)
        self.assertIsNone(d.action)

    def test_pick_mode_taps_member_never_start(self):
        cfg = T.PilotConfig(formation_mode="pick_squad_and_skills")
        c = ctx(squad=[op("维什戴尔", True), op("机械师")], config=cfg, vars={"formation_picks": True})
        d = self.assertDecision(P.decide_formation(formation_page(), c))
        self.assertEqual(d.action.kind, ActKind.MEMBER)
        self.assertIn("tap 281,214", d.action.script)
        self.assertEqual(d.pending.kind, "squad")
        # all H-12 members done → hand over, still no 开始行动
        done = ["维什戴尔", "机械师", "圣聆初雪"]
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师")], config=cfg, vars={"formation_picks": True},
                 pending=T.Pending("squad", "", {"from": "formation", "done": done}, ttl=6))
        d2 = self.assertDecision(P.decide_formation(formation_page(), c2))
        self.assertEqual(d2.kind, DecisionKind.HANDOVER)
        self.assertIsNone(d2.action)

    def test_pick_mode_adds_missing_members(self):
        cfg = T.PilotConfig(formation_mode="pick_squad_and_skills")
        fp = T.FormationPage(count=1, cap=6, members=[T.Member("维什戴尔", xy=(281, 214))], start_xy=(1080, 667),
                             empty_slots=[(275, 339)])
        squad = [op("维什戴尔", True), op("机械师"), op("卡达"), op("塔露拉", hired=True)]
        c = ctx(squad=squad, config=cfg, vars={"formation_picks": True})
        d = self.assertDecision(P.decide_formation(page(PageKind.FORMATION, fp), c))
        self.assertEqual(d.action.kind, ActKind.MEMBER)
        self.assertIn("tap 275,339", d.action.script)
        self.assertEqual(d.pending.data["want"], ["机械师", "卡达"])     # hired 塔露拉 not fielded (non-boss)
        # squad pick (none selected): tap 机械师
        sp = T.SquadPickPage(variant="none_selected", candidates=[T.Member("卡达", xy=(1033, 182)),
                                                                  T.Member("机械师", xy=(641, 183))],
                             confirm_xy=(1182, 676))
        c2 = ctx(squad=squad, config=cfg, vars={"formation_picks": True}, pending=d.pending)
        d2 = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c2))
        self.assertIn("tap 641,183", d2.action.script)
        # viewing 机械师 with S1 current → SKILL 协防术式
        sp3 = T.SquadPickPage(variant="viewing", viewing="机械师", candidates=sp.candidates, skills=list(MECH_SKILLS),
                              confirm_xy=(1182, 676))
        c3 = ctx(squad=squad, config=cfg, vars={"formation_picks": True}, pending=d2.pending)
        d3 = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp3), c3))
        self.assertEqual(d3.action.kind, ActKind.SKILL)
        sk = [T.SkillOption("聚类分析", xy=(50, 461)), T.SkillOption("协防术式", current=True, xy=(48, 520))]
        sp4 = T.SquadPickPage(variant="viewing", viewing="机械师", candidates=sp.candidates, skills=sk,
                              third_skill_hidden=True, confirm_xy=(1182, 676))
        c4 = ctx(squad=squad, config=cfg, vars={"formation_picks": True}, pending=d3.pending)
        d4 = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp4), c4))
        self.assertIn("tap 1033,182", d4.action.script)        # next: 卡达
        self.assertIn("机械师", d4.pending.data["done"])
        sp5 = T.SquadPickPage(variant="viewing", viewing="卡达", candidates=sp.candidates, confirm_xy=(1182, 676))
        c5 = ctx(squad=squad, config=cfg, vars={"formation_picks": True}, pending=d4.pending)
        d5 = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp5), c5))
        self.assertEqual(d5.action.kind, ActKind.SQUAD_CONFIRM)
        self.assertTrue(d5.pending.data["added_done"])
        # back on the formation: 维什戴尔 skill still to set, no re-adding
        fp2 = T.FormationPage(count=3, cap=6, members=[T.Member("维什戴尔", xy=(281, 214)), T.Member("机械师", xy=(275, 339)),
                                                      T.Member("卡达", xy=(277, 462))], start_xy=(1080, 667),
                              empty_slots=[(301, 585)])
        c6 = ctx(squad=squad, config=cfg, vars={"formation_picks": True}, pending=d5.pending)
        d6 = self.assertDecision(P.decide_formation(page(PageKind.FORMATION, fp2), c6))
        self.assertIn("tap 281,214", d6.action.script)
        self.assertTrue(d6.pending.data["added_done"])

    def test_hired_fielded_on_boss(self):
        squad = [op("维什戴尔", True), op("塔露拉", hired=True)]
        c = ctx(squad=squad, floor=3, vars={"stage": "铁腕迷思", "boss": True})
        text = P.suggest_lineup(c, "铁腕迷思")
        self.assertIn("全带上", text)
        self.assertNotIn("不要上", text)


# ----------------------------------------------------------------------------------------------------------
MECH_SKILLS = [T.SkillOption("聚类分析", current=True, xy=(50, 461)), T.SkillOption("协防术式", xy=(48, 520)),
               T.SkillOption("工程学十字星", xy=(49, 624))]


class TestSkillsAndSquadPick(Base):
    def test_choose_skill_by_name_and_garbled(self):
        s, reason, cites = P.choose_skill("机械师", MECH_SKILLS, False, ctx())
        self.assertEqual(s.name, "协防术式")
        self.assertIn("H-12", cites)
        garbled = [T.SkillOption("定点清算", current=True, xy=(50, 461)), T.SkillOption("Q 饱和复仇", xy=(48, 520)),
                   T.SkillOption("爆裂黎", xy=(49, 624))]
        s, _, _ = P.choose_skill("维什戴尔", garbled, False, ctx())
        self.assertEqual(s.xy, (49, 624))
        s, _, _ = P.choose_skill("酒神", [T.SkillOption("嗯", xy=(50, 461)), T.SkillOption("群体性谵", xy=(50, 520))],
                                 True, ctx())
        self.assertEqual(s.name, "群体性谵")
        s, _, _ = P.choose_skill("圣聆初雪", [T.SkillOption("a", xy=(50, 461)), T.SkillOption("b", xy=(50, 520)),
                                            T.SkillOption("c", xy=(50, 600))], False, ctx())
        self.assertEqual(s.name, "b")                         # positional fallback only on a complete list

    def test_choose_skill_scroll_and_keep(self):
        two = [T.SkillOption("定点清算", current=True, xy=(50, 461)), T.SkillOption("饱和复仇", xy=(48, 520))]
        s, _, _ = P.choose_skill("维什戴尔", two, True, ctx())
        self.assertEqual(s, "scroll")
        s, _, cites = P.choose_skill("三角初华", two, False, ctx())
        self.assertEqual(s, "keep")
        s, _, cites = P.choose_skill("维什戴尔", [T.SkillOption("x", xy=(1, 1))], False, ctx())
        self.assertIsNone(s)

    def test_formation_flow_sets_mechanic_s2(self):
        cfg = T.PilotConfig(formation_mode="pick_squad_and_skills")
        pend = T.Pending("squad", "机械师", {"from": "formation", "done": ["维什戴尔"]}, ttl=6)
        sp = T.SquadPickPage(variant="viewing", viewing="机械师", skills=list(MECH_SKILLS), confirm_xy=(1182, 676))
        c = ctx(squad=[op("维什戴尔", True), op("机械师")], config=cfg, vars={"formation_picks": True}, pending=pend)
        d = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c))
        self.assertEqual(d.action.kind, ActKind.SKILL)
        self.assertIn("tap 48,520", d.action.script)
        # re-read: 协防术式 now current → 确认, record done
        sk = [T.SkillOption("聚类分析", xy=(50, 461)), T.SkillOption("协防术式", current=True, xy=(48, 520)),
              T.SkillOption("工程学十字星", xy=(49, 624))]
        sp2 = T.SquadPickPage(variant="viewing", viewing="机械师", skills=sk, confirm_xy=(1182, 676))
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师")], config=cfg, vars={"formation_picks": True}, pending=d.pending)
        d2 = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp2), c2))
        self.assertEqual(d2.action.kind, ActKind.SQUAD_CONFIRM)
        self.assertIn("tap 1182,676", d2.action.script)
        self.assertEqual(d2.pending.data["done"], ["维什戴尔", "机械师"])

    def test_squad_pick_without_flow_stops(self):              # squad_pick_1 opened from the 编队 bar
        sp = T.SquadPickPage(variant="viewing", viewing="三角初华", confirm_xy=(1182, 676))
        d = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), ctx()))
        self.assertEqual(d.kind, DecisionKind.STOP)

    def test_squad_pick_formation_flow_outside_pick_mode_stops(self):
        pend = T.Pending("squad", "机械师", {"from": "formation"}, ttl=6)
        sp = T.SquadPickPage(variant="viewing", viewing="机械师", skills=list(MECH_SKILLS), confirm_xy=(1182, 676))
        d = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), ctx(pending=pend)))
        self.assertEqual(d.kind, DecisionKind.STOP)
        self.assertIn("H-04", d.cites)

    def test_boost_recruit(self):                              # squad_pick_boost_1
        sp = T.SquadPickPage(variant="boost_recruit", candidates=[T.Member("卡达", xy=(631, 183))],
                             confirm_xy=(1179, 676), giveup_xy=(970, 677))
        d = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), ctx(squad=[op("维什戴尔", True)])))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertIn("tap 631,183", d.action.script)
        c2 = ctx(squad=[op("维什戴尔", True)], pending=d.pending)
        self.assertIsNone(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c2).action)
        sp.viewing = "卡达"
        d2 = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c2))
        self.assertEqual(d2.action.kind, ActKind.SQUAD_CONFIRM)
        self.assertIn("招募并增益", d2.action.guards)
        self.assertIn("卡达", [e.name for e in msq(d2)])

    def test_boost_recruit_six_star_first_in_squad(self):     # live run 24 F3 医者-新典训 (user 2026-11-13)
        from bfpilot import parse as PA
        sp = PA.parse_squad_pick(["收藏品增益招募(招募后激活收藏品增益): ? | 右侧干员: 凯尔希·思衡托@631,183 进阶@900,300 褐果@1021,183"])
        self.assertNotIn("进阶", [m.name for m in sp.candidates])           # a UI label is never a candidate
        sp.confirm_xy = (1179, 676)
        c = ctx(squad=[op("予愿安洁莉娜", True), op("凯尔希·思衡托")])
        d = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertIn("tap 631,183", d.action.script)                    # 凯尔希·思衡托 (6★, in squad), not 褐果
        self.assertIn("USER-E2-SIX-FIRST", d.cites)

    def test_training_receipt_protects_missing_six_star(self):
        from bfpilot import parse, recruit_eligibility, state
        c = ctx(squad=[op(n, False) for n in ("机械师", "卡达", "褐果", "凯尔希·思衡托", "阿消")],
                floor=1, squad_name="文明开化分队")
        c.state.step = c.step - 1
        sp = parse.parse_squad_pick(["收藏品增益招募(招募后激活收藏品增益): ? | 右侧干员: 褐果@631,183"])
        sp.confirm_xy = (1179, 676)
        p = page(PageKind.SQUAD_PICK, sp)

        def decide():
            return self.assertDecision(recruit_eligibility.decide_squad_pick(p, c))

        c.state.pending = T.Pending("buy", "医者-新典训", {"stage": "confirmed"}, ttl=2)
        self.assertEqual(decide().kind, DecisionKind.STOP)
        c.state.pending = None
        state.note_relic_gain(c.state, "医者-新典训", "memo")
        blocked = decide()
        self.assertEqual(blocked.kind, DecisionKind.STOP)
        self.assertIn("凯尔希·思衡托", blocked.reason)
        sp.candidates.append(T.Member("凯尔希·思衡托", xy=(1021, 183)))
        d = decide()
        self.assertEqual(d.action.xy, (1021, 183))
        self.assertEqual(d.pending.target, "凯尔希·思衡托")
        c.state.pending = d.pending
        sp.viewing = "褐果"
        self.assertEqual(decide().kind, DecisionKind.STOP)
        c.state.pending.target = "褐果"
        self.assertEqual(decide().kind, DecisionKind.STOP)
        c.state.pending.target = sp.viewing = "凯尔希·思衡托"
        confirm = decide()
        self.assertEqual(confirm.action.kind, ActKind.SQUAD_CONFIRM)
        self.assertEqual([e.name for e in msq(confirm) if e.promoted], ["凯尔希·思衡托"])
        self.assertIsNone(confirm.memo["flags.training_receipt"])

    def test_unrelated_boost_does_not_reuse_training(self):
        sp = T.SquadPickPage(variant="boost_recruit", candidates=[T.Member("褐果", xy=(631, 183))])
        for floor, step in [(1, 0), (2, 6)]:
            receipt = {"item": "医者-新典训", "floor": floor, "step": step}
            c = ctx(squad=[op("褐果", False), op("凯尔希·思衡托", False)], floor=1,
                    flags={"training_receipt": receipt})
            d = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c))
            self.assertEqual(d.pending.target, "褐果")

    def test_mechanist_e2_defaults_to_s3(self):                # user 2026-11-13: 机械师精二之后默认三技能
        self.assertEqual(P.fixed_skill(ctx([op("机械师", promoted=True)]), "机械师"), (3, "工程学十字星"))
        self.assertEqual(P.fixed_skill(ctx([op("机械师", promoted=False)]), "机械师"), (2, "协防术式"))
        self.assertEqual(P.fixed_skill(ctx([op("机械师")]), "机械师"), (2, "协防术式"))      # unknown = E1
        self.assertEqual(P.fixed_skill(ctx([op("酒神", promoted=True)]), "酒神"), (2, "群体性谵妄"))  # others unchanged

    def test_originite_guard_ignores_arts_flavour(self):       # live run 24 F3 特殊抑制器
        from bfpilot import policy_loot as PL
        self.assertFalse(PL.originite_like("目标生命上限+2，回复2目标生命罗德岛改良款抑制器，能够有效遏制感染造成的源石技艺失控。"))
        self.assertFalse(PL.originite_like("源石虫"))
        for t in ("花费1至纯源石", "合成玉", "材料提货券", "消耗源石", "源石 x1"):
            self.assertTrue(PL.originite_like(t), t)
        self.assertFalse(PL.originite_like("源石锭"))

    def test_temp_recruit_sets_h12_skill(self):
        sp = T.SquadPickPage(variant="temp_recruit", viewing="机械师",
                             candidates=[T.Member("机械师", xy=(641, 183)), T.Member("郁金香", xy=(651, 458))],
                             skills=[T.SkillOption("应急维修", current=True, xy=(50, 461)),
                                     T.SkillOption("协防术式", xy=(48, 520))],
                             third_skill_hidden=True, confirm_xy=(1182, 676))
        c = ctx(squad=[op("维什戴尔", True)], floor=2)
        d = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c))
        self.assertEqual(d.action.target, "机械师")
        c2 = ctx(squad=[op("维什戴尔", True)], floor=2, pending=d.pending)
        d2 = self.assertDecision(P.decide_squad_pick(page(PageKind.SQUAD_PICK, sp), c2))
        self.assertEqual(d2.action.kind, ActKind.SKILL)
        self.assertIn("tap 48,520", d2.action.script)


class TestMisc(Base):
    def test_difficulty_always_stops(self):
        tp = T.TextPage(lines=["保密等级(难度)列表: 8@528,232 7@523,373"])
        d = self.assertDecision(P.decide_difficulty(page(PageKind.DIFFICULTY, tp), ctx()))
        self.assertEqual(d.kind, DecisionKind.STOP)
        d = self.assertDecision(P.decide_difficulty(page(PageKind.DIFFICULTY, tp),
                                                    ctx(config=T.PilotConfig(allow_new_run=True))))
        self.assertEqual(d.kind, DecisionKind.STOP)
        self.assertIn("N7", d.question)

    def test_local_cond_three_valued(self):
        self.assertEqual(P._local_eval("floor>=4 or holds_any(['a'])", {"floor": 5}, {"holds_any": lambda x: False})[0], True)
        v, missing = P._local_eval("floor>=4 and x", {"floor": 5}, {})
        self.assertIsNone(v)
        self.assertIn("x", missing)
        self.assertEqual(P._local_eval("target_ending in ['II','III']", {"target_ending": "I"}, {})[0], False)
        self.assertEqual(P._local_eval("not main_c_e2 and main_c!='予愿安洁莉娜'",
                                       {"main_c_e2": False, "main_c": "维什戴尔"}, {})[0], True)
        v, missing = P._local_eval("lookout on route", {}, {})
        self.assertIsNone(v)

    def test_decide_functions_present(self):                   # DESIGN §8.8 API
        for n in ("decide_cards", "decide_tickets", "decide_recruit", "decide_recruit_done", "decide_ticket_keep",
                  "decide_special_recruit", "decide_forward_step", "decide_hire", "decide_formation",
                  "decide_squad_pick", "decide_difficulty", "suggest_lineup", "forward_step_option"):
            self.assertTrue(callable(getattr(P, n)), n)


# ---------------------------------------------------------------------------------------------------------- v0.4
class TestPromotionLRG15(Base):
    def rp(self, hope0=0):
        return T.RecruitPage(hope=4, cards=[T.RecruitCard("阿米娅", promoted=True, hope=hope0, xy=(641, 183)),
                                            T.RecruitCard("拉普兰德", hope=2, xy=(1047, 183))],
                             keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676))

    def test_free_promotion_before_keep(self):
        c = ctx(squad=[op("维什戴尔"), op("机械师"), op("阿米娅")], floor=1, hope=4, squad_name="堡垒战术分队")
        (kind, card), reason, cites = P.choose_recruit(self.rp(), c)
        self.assertEqual((kind, card.name), ("recruit", "阿米娅"))
        self.assertIn("LIVE_RUN_GAPS#15", cites)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, self.rp()), c))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertIn("tap 641,183", d.action.script)
        self.assertTrue(d.pending.data["promotion"])

    def test_paid_noncore_promotion_keeps(self):
        # user 2026-11-13 「可以精二冬时…就不要存券了」+「进三层之前最好要有精二」: with no E2 in the squad a paid
        # promotion of a member beats storing; once someone is E2 the old rule (keep) stands
        c = ctx(squad=[op("维什戴尔"), op("机械师"), op("阿米娅")], floor=1, hope=4, squad_name="堡垒战术分队")
        (kind, card), reason, cites = P.choose_recruit(self.rp(1), c)
        self.assertEqual((kind, card.name), ("recruit", "阿米娅"), reason)
        c = ctx(squad=[op("维什戴尔", True), op("机械师"), op("阿米娅")], floor=1, hope=4, squad_name="堡垒战术分队")
        (kind, card), reason, cites = P.choose_recruit(self.rp(1), c)
        self.assertEqual(kind, "keep")

    def test_free_promotion_of_an_untracked_member(self):
        # verify pass: the user recruited 拉普兰德 by hand while the pilot was stopped (run 7 #17), so the pilot's
        # squad list misses her.  The card's label is 进阶 (an existing member), 0 hope → free E2 before keeping
        # the ticket (#15); before the fix the card was scored as a new non-recommended 5★ and the ticket was kept.
        rp = T.RecruitPage(hope=4, cards=[T.RecruitCard("拉普兰德", promoted=True, hope=0, xy=(641, 183)),
                                          T.RecruitCard("暴行", hope=2, xy=(1047, 183))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676), giveup_xy=(970, 678))
        c = ctx(squad=[op("维什戴尔"), op("机械师")], floor=2, hope=4, squad_name="远程战术分队")
        (kind, card), reason, cites = P.choose_recruit(rp, c)
        self.assertEqual((kind, card.name), ("recruit", "拉普兰德"))
        self.assertIn("LIVE_RUN_GAPS#15", cites)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), c))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        # confirm: the member is added (she was missing) as E2
        rp.detail_name = "拉普兰德"
        c2 = ctx(squad=[op("维什戴尔"), op("机械师")], floor=2, hope=4, pending=d.pending)
        d2 = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), c2))
        self.assertEqual(d2.action.kind, ActKind.RECRUIT_CONFIRM)
        lap = [e for e in msq(d2) if e.name == "拉普兰德"]
        self.assertEqual(len(lap), 1)
        self.assertTrue(lap[0].promoted)
        # a paid promotion of an untracked non-core member is still not bought (R-R-01)
        rp2 = T.RecruitPage(hope=4, cards=[T.RecruitCard("拉普兰德", promoted=True, hope=1, xy=(641, 183))],
                            keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676))
        self.assertEqual(P.choose_recruit(rp2, c)[0][0], "keep")


class TestRecruitOrderLRG21(Base):
    """LIVE_RUN_GAPS #17 / #17b / #21 / REC-1..6 (user 11-10 21:50 / 21:55 / 22:05)."""

    def c(self, **kw):
        base = dict(squad=[op("维什戴尔"), op("机械师")], floor=2, hope=6, squad_name="堡垒战术分队")
        base.update(kw)
        return ctx(**base)

    def test_db_rarity(self):
        want = {"拉普兰德": 5, "卡达": 4, "古米": 4, "苏苏洛": 4, "梅": 4, "桃金娘": 4, "冬时": 4, "乌啾": 5, "稀音": 5,
                "三角初华": 5, "阿米娅": 5, "能天使": 6}
        for n, r in want.items():
            self.assertEqual(P.db_rarity(n), r, n)
            self.assertEqual(P.rarity(self.c(), n), r, n)

    def test_17a_only_weak_5star_no_keep_gives_up(self):
        rp = T.RecruitPage(hope=6, cards=[T.RecruitCard("拉普兰德", hope=2, xy=(1047, 183)),
                                          T.RecruitCard("红", hope=2, xy=(641, 183))],
                           keep_xy=None, giveup_xy=(120, 650), confirm_xy=(1179, 676))
        (kind, card), reason, cites = P.choose_recruit(rp, self.c())
        self.assertEqual(kind, "skip")      # user 2026-11-12 23:30「五星除非攻略里需要的，其他都不要招募」
        pg = page(PageKind.RECRUIT, rp)
        d = P.decide_recruit(pg, self.c())
        self.assertNotEqual(getattr(getattr(d, "action", None), "kind", None), ActKind.PICK_CARD)

    def test_17b_recommended_4star_before_keep(self):
        rp = T.RecruitPage(hope=6, cards=[T.RecruitCard("拉普兰德", hope=2, xy=(1047, 183)),
                                          T.RecruitCard("红", hope=2, xy=(641, 183)),
                                          T.RecruitCard("古米", hope=0, xy=(641, 320))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, giveup_xy=(120, 650), confirm_xy=(1179, 676))
        (kind, card), reason, cites = P.choose_recruit(rp, self.c())
        self.assertEqual((kind, card.name), ("recruit", "古米"))
        self.assertIn("#21", cites)

    def test_17c_zero_hope_4star_when_keep_full(self):
        rp = T.RecruitPage(hope=6, cards=[T.RecruitCard("卡达", hope=0, xy=(641, 183)),
                                          T.RecruitCard("拉普兰德", hope=2, xy=(1047, 183))],
                           keep_xy=(1095, 21), kept=3, keep_cap=3, giveup_xy=(120, 650), confirm_xy=(1179, 676))
        (kind, card), reason, cites = P.choose_recruit(rp, self.c())
        self.assertEqual((kind, card.name), ("recruit", "卡达"))

    def test_17d_unlisted_4star_costing_hope(self):
        # the spec named 松桐, but blackflow.db says 松桐 is 5★; 杰西卡 is a 4★ outside the tables
        rp = T.RecruitPage(hope=6, cards=[T.RecruitCard("杰西卡", hope=1, xy=(641, 183))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, giveup_xy=(120, 650), confirm_xy=(1179, 676))
        self.assertEqual(P.choose_recruit(rp, self.c())[0][0], "keep")
        rp.keep_xy = None
        self.assertEqual(P.choose_recruit(rp, self.c())[0][0], "recruit")   # user 2026-11-11 run 13: never give up a recruit chance (宁可招四星三星)

    def test_17b_weak_5star_scored_minus_one(self):
        rp = T.RecruitPage(hope=5, cards=[T.RecruitCard("拉普兰德", hope=2, xy=(1, 1)),
                                          T.RecruitCard("稀音", hope=2, xy=(2, 2))])
        c = ctx(squad=[op("维什戴尔", True)], floor=2, hope=5)
        rk = {x.name: (s, w) for x, s, w, _ in P.rank_recruit_cards(rp, c)}
        self.assertEqual(rk["拉普兰德"][0], -1)
        self.assertIn("非强势五星", rk["拉普兰德"][1])
        self.assertGreater(rk["稀音"][0], 0)
        (kind, card), _, cites = P.choose_recruit(rp, c)
        self.assertEqual((kind, card.name), ("recruit", "稀音"))           # ③ a 5★ the tables name

    def test_17b_without_db(self):
        rp = T.RecruitPage(hope=5, cards=[T.RecruitCard("拉普兰德", hope=2, xy=(1, 1))], keep_xy=(1095, 21), kept=0,
                           keep_cap=3)
        orig = P.db_rarity
        P.db_rarity = lambda n: None
        try:
            (kind, card), _, _ = P.choose_recruit(rp, ctx(squad=[op("维什戴尔", True)], floor=2, hope=5))
        finally:
            P.db_rarity = orig
        self.assertEqual(kind, "keep")                                          # the old behaviour, no crash

    def test_21a_hope_costing_4star_is_not_recruited(self):
        # user rule 「四星要花希望就不招」 applied to every 4★ (the #21 spec case 古米 at 1 hope conflicts with it)
        rp = T.RecruitPage(hope=3, cards=[T.RecruitCard("拉普兰德", hope=2, xy=(1, 1)),
                                          T.RecruitCard("古米", hope=1, xy=(2, 2))], keep_xy=None, giveup_xy=(970, 678))
        (kind, card), _, _ = P.choose_recruit(rp, self.c(hope=3))
        self.assertEqual((kind, card.name), ("recruit", "古米"))   # user 2026-11-11 run 13: never give up a recruit chance (宁可招四星三星)
        rp.cards[1].hope = 0
        (kind, card), _, _ = P.choose_recruit(rp, self.c(hope=3))
        self.assertEqual((kind, card.name), ("recruit", "古米"))

    def test_21b_weak_5star_at_zero_hope(self):
        rp = T.RecruitPage(hope=3, cards=[T.RecruitCard("拉普兰德", hope=0, xy=(1, 1))], keep_xy=None,
                           giveup_xy=(970, 678))
        (kind, card), _, _ = P.choose_recruit(rp, self.c(hope=3))
        self.assertEqual(kind, "skip")      # user 2026-11-12 23:30「五星除非攻略里需要的，其他都不要招募」

    def test_21c_six_star_first(self):
        rp = T.RecruitPage(hope=6, cards=[T.RecruitCard("维什戴尔", hope=3, xy=(1, 1)),
                                          T.RecruitCard("古米", hope=0, xy=(2, 2))], keep_xy=None, giveup_xy=(970, 678))
        (kind, card), _, _ = P.choose_recruit(rp, ctx(squad=[op("机械师")], floor=2, hope=6))
        self.assertEqual((kind, card.name), ("recruit", "维什戴尔"))

    def test_21d_nothing_no_stop_when_giveup(self):
        rp = T.RecruitPage(hope=3, cards=[T.RecruitCard("杰西卡", hope=1, xy=(1, 1))], keep_xy=None,
                           giveup_xy=(970, 678))
        (kind, card), _, _ = P.choose_recruit(rp, self.c(hope=3))
        self.assertEqual(kind, "recruit")   # user 2026-11-11 run 13: never give up a recruit chance (宁可招四星三星)
        d = P.decide_recruit(page(PageKind.RECRUIT, rp), self.c(hope=3))
        self.assertNotEqual(d.kind, DecisionKind.STOP)

    def test_rec1_bucket_a(self):
        rp = T.RecruitPage(hope=8, cards=[T.RecruitCard("乌啾", hope=3, xy=(1, 1)),
                                          T.RecruitCard("斩业星熊", hope=6, xy=(2, 2)),
                                          T.RecruitCard("苏苏洛", hope=0, xy=(3, 3))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676))
        (kind, card), _, _ = P.choose_recruit(rp, ctx(squad=[op("维什戴尔", True), op("机械师", True)], floor=3,
                                                      hope=8))
        self.assertEqual(kind, "recruit")
        self.assertIn(card.name, ("乌啾", "斩业星熊"))

    def test_rec2_recommended_4star(self):
        rp = T.RecruitPage(hope=5, cards=[T.RecruitCard("苏苏洛", hope=0, xy=(659, 183)),
                                          T.RecruitCard("松桐", hope=2, xy=(1031, 184))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676))
        (kind, card), _, cites = P.choose_recruit(rp, ctx(squad=[op("维什戴尔", True), op("机械师")], floor=2, hope=5))
        self.assertEqual((kind, card.name), ("recruit", "苏苏洛"))
        self.assertIn("#21", cites)

    def test_five_star_medic_preference_before_and_after_floor_three(self):
        kb = KbStub()
        kb.ROWS = {**kb.ROWS, **{n: {"name": n, "elite": 2, "rarity": 5} for n in ("乌啾", "诺威尔")}}
        for floor in (1, 2, 3, 5):
            for blocked in (False, True):
                with self.subTest(floor=floor, blocked=blocked):
                    c = ctx(squad=[op("维什戴尔", True), op("机械师", True)], floor=floor, hope=8, kb=kb)
                    rp = T.RecruitPage(hope=8, cards=[T.RecruitCard("乌啾", hope=3, xy=(1, 1)),
                        T.RecruitCard("诺威尔", hope=3, xy=(2, 2), lacking_hope=blocked)])
                    (kind, card), _, _ = P.choose_recruit(rp, c)
                    self.assertEqual((kind, card.name), ("recruit", "乌啾" if blocked else "诺威尔"))

    def test_rec3_named_5star(self):
        rp = T.RecruitPage(hope=4, cards=[T.RecruitCard("诺威尔", hope=3, xy=(1, 1)),
                                          T.RecruitCard("松桐", hope=2, xy=(2, 2))], keep_xy=None, giveup_xy=(970, 678),
                           confirm_xy=(1179, 676))
        sq = [op("维什戴尔", True), op("机械师", True)]
        # A confirmed E0 is different from the public build's empty account database.
        kb = KbStub()
        kb.ROWS = {**kb.ROWS, "诺威尔": {"name": "诺威尔", "elite": 0, "rarity": 5}}
        (kind, card), _, _ = P.choose_recruit(rp, ctx(squad=sq, floor=3, hope=4, kb=kb, flags={"fire_rain_system": True}))
        self.assertNotEqual((kind, getattr(card, "name", None)), ("recruit", "诺威尔"))
        rp.keep_xy, rp.kept, rp.keep_cap = (1095, 21), 0, 3
        (kind, card), _, _ = P.choose_recruit(rp, ctx(squad=sq, floor=3, hope=4, kb=kb, flags={"fire_rain_system": False}))
        self.assertEqual(kind, "keep")
        kb.ROWS["诺威尔"]["elite"] = 2
        (kind, card), _, _ = P.choose_recruit(rp, ctx(squad=sq, floor=3, hope=4, kb=kb))
        self.assertEqual((kind, card.name), ("recruit", "诺威尔"))

    def test_rec4_weak_5star_never_even_free(self):
        rp = T.RecruitPage(hope=0, cards=[T.RecruitCard("松桐", hope=0, xy=(1, 1))], keep_xy=None,
                           giveup_xy=(970, 678), confirm_xy=(1179, 676))
        self.assertEqual(P.choose_recruit(rp, self.c(hope=0))[0][0], "skip")   # user 2026-11-12 23:30 五星只招攻略点名的

    def test_rec5_hope_costing_4star_minus_one(self):
        rp = T.RecruitPage(hope=5, cards=[T.RecruitCard("苏苏洛", hope=1, xy=(1, 1))], keep_xy=(1095, 21), kept=0,
                           keep_cap=3)
        self.assertEqual(P.choose_recruit(rp, self.c(hope=5))[0][0], "keep")
        (c_, s, w, cites), = P.rank_recruit_cards(rp, self.c(hope=5))
        self.assertEqual(s, -1)
        self.assertIn("#21", cites)

    def test_rec6_zero_hope_4star(self):
        rp = T.RecruitPage(hope=0, cards=[T.RecruitCard("苏苏洛", hope=0, xy=(1, 1)),
                                          T.RecruitCard("能天使", hope=4, lacking_hope=True, xy=(2, 2))], keep_xy=None)
        (kind, card), _, _ = P.choose_recruit(rp, self.c(hope=0))
        self.assertEqual((kind, card.name), ("recruit", "苏苏洛"))

    def test_31_loot_ticket_recruit(self):
        rp = T.RecruitPage(hope=6, cards=[T.RecruitCard("凛御银灰", hope=6, xy=(659, 183)),
                                          T.RecruitCard("桃金娘", hope=0, xy=(1031, 184))],
                           keep_xy=(1095, 21), kept=0, keep_cap=3, confirm_xy=(1179, 676))
        pend = T.Pending("recruit", "", {"source": "loot", "cls": "先锋"}, ttl=4)
        c = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("灵知")], floor=4, hope=6, pending=pend)
        d = self.assertDecision(P.decide_recruit(page(PageKind.RECRUIT, rp), c))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertEqual(d.pending.target, "凛御银灰")


class TestHireLRG33(Base):
    def test_weak_six_stars_not_hired(self):
        hp = hire_page([("黑键", 4, "ok", (813, 331), 1), ("异客", 4, "ok", (1210, 331), 1)], ["黑键", "异客"])
        c = ctx(squad=MIDRUN_SQUAD, floor=4, ingots=30, flags={"hire_rows_scrolled": True})
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), c))
        self.assertEqual(d.action.kind, ActKind.LEAVE)

    def test_exusiai_ok(self):
        hp = hire_page([("黑键", 4, "ok", (813, 331), 1), ("异客", 4, "ok", (1210, 331), 1),
                        ("能天使", 4, "ok", (804, 180), 1)], ["黑键", "异客", "能天使"])
        c = ctx(squad=MIDRUN_SQUAD, floor=4, ingots=30, flags={"hire_rows_scrolled": True})
        d = self.assertDecision(P.decide_hire(page(PageKind.HIRE, hp), c))
        self.assertEqual(d.action.kind, ActKind.PICK_CARD)
        self.assertEqual(d.pending.target, "能天使")

    def test_recruit_blacklist(self):
        c = ctx(floor=3)
        self.assertIsNone(P.score_recruit(T.RecruitCard("黑键", hope=6), c, P.build_vars(c), 10, False)[0])
        self.assertIsNone(P.score_recruit(T.RecruitCard("异客", hope=6), c, P.build_vars(c), 10, False)[0])


class TestForwardStepLRG27(Base):
    def test_jie_counts(self):
        c = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("予愿安洁莉娜")], floor=3)
        self.assertEqual(P.forward_step_option(c)[:2], ("尝试探索树的内部", "予愿安洁莉娜"))

    def test_useful_5star_fallback(self):
        c = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("乌啾")], floor=3)
        self.assertEqual(P.forward_step_option(c)[:2], ("尝试探索树的内部", "乌啾"))
        raw = json.loads(json.dumps(RAW))
        raw["hope"]["useful_5star"] = list(raw["hope"]["useful_5star"]) + ["拉普兰德"]
        c2 = ctx(squad=[op("维什戴尔", True), op("机械师", True), op("拉普兰德")], floor=3)
        c2.pd = PD(raw)
        self.assertEqual(P.forward_step_option(c2)[:2], ("尝试探索树的内部", "拉普兰德"))

    def test_nobody_worth_it_rests(self):
        for low in ("苏苏洛", "卡达", "稀音"):
            c = ctx(squad=[op("维什戴尔", True), op("机械师", True), op(low)], floor=3)
            self.assertEqual(P.forward_step_option(c)[:2], ("休息", None), low)

    def test_main_carry_first(self):
        c = ctx(squad=[op("维什戴尔", False), op("赤刃明霄陈", False), op("机械师", True)], floor=3)
        self.assertEqual(P.forward_step_option(c)[1], "维什戴尔")



class TestSupportEV19(TestCards):                               # v0.4 EV-19: 行动奖励 rank 9 襁褓巨龙
    def test_dragon_over_never_cards(self):
        cp = self.cards("选择支援", [("襁褓巨龙", (355, 467)), ("退行补偿", (640, 467)),
                                                     ("巢寄生", (922, 466))])
        d = self.assertDecision(P.decide_cards(page(PageKind.CARDS, cp), ctx(squad_name="远程战术分队")))
        self.assertEqual(d.action.target, "襁褓巨龙")


if __name__ == "__main__":
    unittest.main()

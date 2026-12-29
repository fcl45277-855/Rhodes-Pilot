from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from guide import game_tools, recruit_scan


def request(n, name):
    row = dict(id=f"A{n}", kind="scroll", target="recruit_more", label="更多干员 (拖动)", cost={})
    card = dict(name=name, temp=False, hope=2)
    choices = [dict(id="A0", kind="pick_card", target=name), row]
    result = dict(id=str(n), run_id="run", session={"id":"session"}, waiting=True, step=n,
                  choices=choices, screen=dict(kind="recruit",payload=dict(cards=[card],hope=5,more_drag=True)),
                  pending=dict(kind="recruit", target="", created_step=n-1, data=dict(ticket="术师招募券")),
                  state=dict(run=dict(floor=2,hope=5),history=dict(decisions=[
                      dict(page="recruit",step=n-1,label=row["label"],outcome="ok")])))
    return dict(result,tools=game_tools.catalog(result))


class RecruitScan(TestCase):
    def setUp(self):
        self.pages = [request(1,"至简"),request(2,"蚀清"),request(3,"莫菲丝")]

    def play(self, limit=4):
        with patch.object(game_tools,"available",return_value=self.pages[0]), patch.object(
                game_tools,"perform",side_effect=[dict(next=p) for p in self.pages[1:]]) as perform:
            result = recruit_scan.find("1",["莫菲丝"],"找莫菲丝",1,limit)
            self.assertEqual(len(result["submitted"]),perform.call_count)
            for n,call in enumerate(perform.call_args_list,1):
                self.assertEqual(call.args[:3],(str(n),"game_scroll",f"A{n}"))
            return result

    def test_stops_at_visible_card_even_if_unaffordable(self):
        self.pages[-1]["screen"]["payload"]["cards"][0].update(hope=6,lacking_hope=True)
        result = self.play()
        self.assertEqual((result["status"],len(result["submitted"])),("visible",2))
        self.assertIs(result["next"],self.pages[2])
        self.pages[0] = request(1,"莫菲丝")
        self.assertEqual(self.play()["submitted"],[])

    def test_changed_or_incomplete_evidence_never_triggers_a_second_drag(self):
        original = self.pages[1]
        for mutation in (lambda p:p.update(waiting=False),lambda p:p.update(step=4),
                         lambda p:p["session"].update(id="other"),lambda p:p.update(preview_only=True),
                         lambda p:p["pending"]["data"].update(ticket="其他"),
                         lambda p:p["state"]["history"]["decisions"][-1].update(outcome="error"),
                         lambda p:p["screen"]["payload"].update(hope=4),
                         lambda p:p["screen"]["payload"]["cards"][0].update(name="至简"),
                         lambda p:p["screen"]["payload"]["cards"][0].update(temp=True),
                         lambda p:p["screen"]["payload"]["cards"][0].update(suspect_ocr=True)):
            self.pages[1] = deepcopy(original)
            mutation(self.pages[1])
            self.assertEqual(len(self.play()["submitted"]),1)

    def test_limit_and_wrong_turn(self):
        self.assertEqual(self.play(limit=1)["status"],"limit")
        self.pages[0]["id"] = "changed"
        with self.assertRaises(ValueError):
            self.play()

    def test_overlapping_cards_must_keep_the_same_cost(self):
        card = deepcopy(self.pages[0]["screen"]["payload"]["cards"][0])
        self.pages[1]["screen"]["payload"]["cards"].append(card)
        self.assertEqual(self.play()["status"], "visible")
        for cost in (None, -1, 0, True, "2", 5):
            card.update(hope=cost)
            result = self.play()
            self.assertEqual((result["status"],len(result["submitted"])),("uncertain",1))

    def test_back_search_uses_only_offered_free_return_gestures(self):
        for i, p in enumerate(self.pages, 1):
            p["choices"].append(dict(id=f"B{i}", kind="scroll", target="recruit_back",
                                     label="招募列表往回翻", cost={}))
            p["tools"] = game_tools.catalog(p)
            p["screen"]["payload"]["more_drag"] = False
            p["state"]["history"]["decisions"][-1]["label"] = "招募列表往回翻"
        def back():
            with patch.object(game_tools,"available",return_value=self.pages[0]), patch.object(
                    game_tools,"perform",side_effect=[dict(next=p) for p in self.pages[1:]]) as send:
                result = recruit_scan.find("1",["莫菲丝"],"回看目标",1,direction="back")
                return result["status"],[c.args[:3] for c in send.call_args_list]
        first = ("1","game_scroll","B1")
        self.assertEqual(back(), ("visible",[first, ("2","game_scroll","B2")]))
        middle = self.pages[1]
        with patch.dict(middle["state"]["history"]["decisions"][-1],label="更多干员 (拖动)"):
            self.assertEqual(back(), ("check_feedback",[first]))
        with patch.dict(middle["choices"][-1], cost={"hope":1}):
            self.assertEqual(back(), ("no_back",[first]))
        with patch.dict(middle["tools"],game_scroll=["A2"]):
            self.assertEqual(back(), ("no_back",[first]))
        with self.assertRaises(ValueError):
            recruit_scan.find("1",["莫菲丝"],"回看目标",1,direction="auto")

    def with_automatic_scroll(self):
        # A single model-requested drag was followed by one pilot-only
        # forward drag before the next available request (4278 -> 4280).
        a, b, c = self.pages
        for i, p in enumerate(self.pages,1):
            p["session"]["turn"] = i
        b.update(step=3)
        b["pending"].update(created_step=2)
        a["pending"]["data"]["empty_forward_pages"] = [["梓兰"]]
        b["pending"]["data"]["empty_forward_pages"] = [["梓兰"],["至简"],["卡达"]]
        rows = b["state"]["history"]["decisions"]
        rows.append(dict(rows[0],step=2))
        c.update(step=4)
        c["pending"].update(created_step=3)
        c["state"]["history"]["decisions"][0]["step"] = 3

    def test_matching_automatic_scroll_consumes_page_budget(self):
        self.with_automatic_scroll()
        result = self.play(limit=3)
        self.assertEqual(result["status"],"visible")
        self.assertEqual([p["step"] for p in result["pages"]],[1,2,3,4])
        self.assertEqual(result["pages"][1],dict(step=2,cards=[dict(name="卡达")],automatic=True))
        self.assertEqual([p["step"] for p in result["submitted"]],[1,3])
        result = self.play(limit=2)
        self.assertEqual(result["status"],"limit")
        self.assertEqual(len(result["submitted"]),1)
        self.pages[1]["pending"]["data"]["empty_forward_pages"][-1] = ["莫菲丝"]
        self.assertEqual(self.play()["status"],"target_passed")

    def test_automatic_scroll_must_have_contiguous_matching_evidence(self):
        self.with_automatic_scroll()
        original = self.pages[1]
        for mutation in (lambda p:p["session"].update(turn=3),
                         lambda p:p["session"].pop("turn"),
                         lambda p:p["state"]["history"]["decisions"][0].update(step=0),
                         lambda p:p["state"]["history"]["decisions"][0].update(label="招募列表往回翻"),
                         lambda p:p["state"]["history"]["decisions"][1].update(outcome="failed"),
                         lambda p:p["state"]["run"].update(stored_tickets=["近卫招募券"]),
                         lambda p:p["pending"].update(created_step=1),
                         lambda p:p["pending"]["data"].update(remaining=2),
                         lambda p:p["pending"]["data"].pop("empty_forward_pages"),
                         lambda p:p["pending"]["data"]["empty_forward_pages"][0].append("杜宾"),
                         lambda p:p["pending"]["data"]["empty_forward_pages"][1].clear(),
                         lambda p:p["pending"]["data"]["empty_forward_pages"][2].append("?"),
                         lambda p:p["pending"]["data"]["empty_forward_pages"].pop()):
            self.pages[1] = deepcopy(original)
            mutation(self.pages[1])
            result = self.play()
            self.assertEqual((result["status"],len(result["submitted"])),("check_feedback",1))

    def test_boost_chain_checks_ticket_and_does_not_pick(self):
        for p in self.pages:
            card = p["screen"]["payload"]["cards"][0]
            p["screen"] = dict(kind="squad_pick",payload=dict(variant="boost_recruit", candidates=[card],
                hope=5,voucher_count="已留存3/3",confirm_xy=[1180,677],giveup_xy=[970,677]))
            p["pending"] = None
            p["state"]["history"]["decisions"][-1]["page"] = "squad_pick"
        self.assertEqual(self.play()["status"],"visible")
        middle = self.pages[1]["screen"]["payload"]
        for change in (dict(hope=4),dict(viewing="蚀清"),dict(voucher_count="已留存1/3"),
                       dict(variant="viewing"),dict(confirm_xy=None),dict(scouting=["其他"])):
            with patch.dict(middle,change):
                self.assertEqual(len(self.play()["submitted"]),1)

    def test_named_free_boost_needs_exact_positive_evidence(self):
        for p in self.pages:
            card = p["screen"]["payload"]["cards"][0]
            p["screen"] = dict(kind="squad_pick",payload=dict(variant="boost_recruit", candidates=[card],
                hope=5,voucher_count="已留存3/3",confirm_xy=[1180,677],giveup_xy=[970,677],free_boost=[]))
            p["pending"] = None
            p["state"]["history"]["decisions"][-1]["page"] = "squad_pick"
        good = self.pages[2]
        good["screen"]["payload"]["free_boost"] = ["莫菲丝"]
        good["screen"]["payload"]["candidates"][0].pop("hope")
        good["choices"][0].update(details=dict(confirm_free_boost=True),selected_target="莫菲丝",cost={})
        def play(end):
            with patch.object(game_tools,"available",return_value=self.pages[0]), patch.object(
                    game_tools,"perform",side_effect=[dict(next=self.pages[1]),dict(next=end),dict(next={"waiting":False})]) as send:
                result = recruit_scan.recruit_free_boost("1","莫菲丝","仅零希望",1)
                return result["status"],[c.args[1] for c in send.call_args_list]
        self.assertEqual(play(good),("submitted",["game_scroll","game_scroll","game_pick_card"]))
        for mutation in (lambda p,c:p.update(free_boost=[]),lambda p,c:c.update(cost={"hope":1}),
                         lambda p,c:c.update(details={}),lambda p,c:c.update(selected_target="至简"),
                         lambda p,c:p["candidates"].append(dict(name="莫菲丝",temp=False)),
                         lambda p,c:p["candidates"].append(dict(name="其他",temp=True)),
                         lambda p,c:p["candidates"][0].update(temp=True),
                         lambda p,c:p["candidates"][0].update(hope=1)):
            bad = deepcopy(good)
            mutation(bad["screen"]["payload"],bad["choices"][0])
            self.assertEqual(play(bad),("check_offer",["game_scroll","game_scroll"]))
        with patch.object(game_tools,"available",return_value=request(1,"莫菲丝")),self.assertRaises(ValueError):
            recruit_scan.recruit_free_boost("1","莫菲丝","不能在普通招募页用",1)

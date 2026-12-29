"""Pure recognition-to-commit checks. No service, replay or private logs required."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from guide import action_batch as batch, latency, turn_view


def pair(kind, page, target, confirm):
    action = dict(kind=kind, target=target, id="A3", details={}, terms={}, cost={})
    old = dict(id="a", run_id="one", step=10, session={"id":"s"}, choices=[action],
               screen=dict(kind=page, hud=dict(life=5, hope=10), payload={}),
               state=dict(run=dict(floor=4, hope=10, life=5)))
    new = deepcopy(old)
    new.update(id="b", step=11, waiting=True,
               feedback=dict(recent=[dict(step=10, action=kind, model={"choice":"A3"},
                                          status="observed", verified_page=True)]),
               pending=dict(target=target, created_step=10, kind=page, data={}),
               choices=[dict(id="A1", kind=confirm, target=target, cost={})])
    return old, action, new


def recruit():
    old, action, new = pair("pick_card", "recruit", "酒神", "recruit_confirm")
    action["details"] = dict(hope=6, level=80, promoted=False, temp=False)
    action["terms"]["hope"] = 6
    new["pending"]["data"] = dict(agent_pick=True, picked=True, hope=6)
    new["state"]["run"]["hope"] = 4
    for p in (old, new):
        p["screen"]["hud"] = None
        p["screen"]["payload"] = dict(hope=p["state"]["run"]["hope"], hope_max=59,
            cards=[dict(action["details"], name="酒神", lacking_hope=p is new)])
    new["screen"]["payload"].update(detail_name="酒神", confirm_xy=[1179,676])
    new["choices"][0]["cost"] = {"hope":6}
    return old, action, new


def event():
    old, action, new = pair("event_option", "event", "搬一个大桶", "event_confirm")
    effect = "获得1件收藏品 ·古怪的长笛"
    action["details"] = dict(index=1, effect=effect, selected=False)
    old["state"]["offers"] = [dict(index=1, name=action["target"], effect=effect,
        reward=dict(kind="relic", effect_source="blackflow.db", name="古怪的长笛", effect="希望+4，可携带干员+1"))]
    for p in (old, new):
        p["screen"]["payload"] = dict(title="无人商店", options=[dict(action["details"], title=action["target"])])
    new["screen"]["payload"]["options"][0].update(selected=True, effect=effect+" 希望+4，可携带 干员+1")
    new["screen"]["payload"]["confirm_xy"] = [1192,230]
    new["pending"]["data"] = dict(tapped=True, title="无人商店")
    new["choices"][0].update(target="确定这么做", details=dict(selected=action["target"]))
    return old, action, new


class ScriptConfirmation(TestCase):
    def test_keep_only_the_requested_ticket_in_a_free_slot(self):
        old,a,new = pair("keep_ticket","recruit","把券存下来","keep_ticket")
        ticket = "狙击招募券"
        a.update(selected_target=ticket,details=dict(kept=2,cap=3))
        old["pending"] = dict(data=dict(ticket=ticket))
        old["screen"]["payload"] = dict(keep_xy=[100,20],kept=2,keep_cap=3)
        new["screen"].update(kind="ticket_keep",payload=dict(ticket=ticket,kept=2,cap=3,
                           ok_xy=[800,530],cancel_xy=[500,530]))
        new["pending"].update(kind="ticket_keep",target=ticket,data={"from":"recruit"})
        new["choices"][0]["target"] = ticket
        self.assertIs(batch.confirmation(old,a,new),new["choices"][0])
        for change in (dict(ticket="术师招募券"),dict(kept=3),dict(cap=4),dict(ok_xy=None)):
            altered = deepcopy(new)
            altered["screen"]["payload"].update(change)
            self.assertIsNone(batch.follow(old,a,altered))

    def test_plant_never_picks_a_quantity(self):
        old,a,new = pair("plant","shop","开始培育","plant")
        old["screen"]["payload"] = dict(seed_xy=[400,300],tab="buy",kind="secret",ingots=8)
        new["screen"].update(kind="seed_plant",payload=dict(count=1,stock=1,confirm_xy=[1,2],cancel_xy=[3,4]))
        new["pending"].update(kind="plant")
        for req in old,new:
            req["screen"]["hud"]["ingots"] = req["state"]["run"]["ingots"] = 8
        new["choices"][0]["target"] = "确认培育"
        self.assertIs(batch.confirmation(old,a,new),new["choices"][0])
        new["screen"]["payload"]["stock"] = 2
        self.assertIsNone(batch.follow(old,a,new))

    def test_opening_card_requires_same_set_name_and_description(self):
        name,desc = "坚不可摧","重装、术师、医疗招募券各一张"
        old,a,new = pair("choose_card","cards",name,"card_confirm")
        a["details"]["desc"] = desc
        for req in old,new:
            req["screen"]["payload"] = dict(step="选择招募组合",options=[dict(name=name,desc=desc)])
        new["screen"]["payload"].update(selected=name,confirm_xy=[90,90])
        new["pending"].update(kind="card",data=dict(picked=True,step="选择招募组合",desc=desc))
        new["choices"][0].update(details=dict(opening=True))
        self.assertIs(batch.confirmation(old,a,new),new["choices"][0])
        new["screen"]["payload"]["options"][0]["desc"]="未知描述"
        self.assertIsNone(batch.follow(old,a,new))

    def test_preview_is_not_a_second_debit(self):
        old, a, new = recruit()
        self.assertIs(batch.confirmation(old,a,new),new["choices"][0])
        for bal in (0,3,5,10,None,True):
            new["screen"]["payload"]["hope"] = new["state"]["run"]["hope"] = bal
            self.assertIsNone(batch.confirmation(old,a,new))

    def test_recruit_requires_exact_identity_and_unchanged_terms(self):
        for key,value in (("suspect_ocr",True),("random_direct",True),("name","另一人"),
                          ("promoted",True),("level",90),("temp",True),("hope",3)):
            old,a,new = recruit()
            new["screen"]["payload"]["cards"][0][key] = value
            self.assertIsNone(batch.confirmation(old,a,new))
        for key,value in (("detail_name","未知"),("hope_max",58),("confirm_xy",None)):
            old,a,new = recruit()
            new["screen"]["payload"][key] = value
            self.assertIsNone(batch.confirmation(old,a,new))

    def test_event_reward_may_expand_but_not_change(self):
        old,a,new = event()
        self.assertIs(batch.confirmation(old,a,new),new["choices"][0])
        for tail in (" 消耗2目标生命值"," 改为扣10锭"," 血孩子"," 希望+3，可携带干员+1"):
            new["screen"]["payload"]["options"][0]["effect"] = a["details"]["effect"] + tail
            self.assertIsNone(batch.confirmation(old,a,new))
        old,a,new = event()
        new["screen"]["hud"]["life"] = 4
        self.assertIsNone(batch.confirmation(old,a,new))
        self.assertIsNone(batch.follow(old,a,new))

    def test_fresh_single_observation(self):
        for f in (event, recruit):
            for mutate in (lambda r:r.update(step=12), lambda r:r.update(run_id="another"),
                           lambda r:r["session"].update(id="other"), lambda r:r.update(preview_only=True),
                           lambda r:r["pending"].update(created_step=9),
                           lambda r:r["feedback"]["recent"][0].update(verified_page=False),
                           lambda r:r["choices"].extend(r["choices"])):
                old,a,new = f()
                mutate(new)
                self.assertIsNone(batch.confirmation(old,a,new))

    def test_recruitment_elapsed_includes_recovery_only_once(self):
        def step(n,t,page,action,label="",decision="act"):
            return dict(step=n,t=f"2026-01-01T12:00:{t:02d}",page=dict(kind=page),
                        decision=dict(kind=decision,action=dict(kind=action,label=label)),
                        exec=dict(ok=decision=="act"))
        rows = [step(1,0,"loot_pick","pick_one","只拿 重装招募券"),
                step(2,4,"squad_pick","pick_card"),step(3,6,"squad_pick","squad_confirm","招募并增益"),
                step(4,7,"unknown",None,decision="stop"),step(5,16,"trivial","continue","继续 (animation)"),
                step(6,17,"trivial","continue","继续 (animation)"),step(7,30,"loot","take")]
        rows[1]["timing_ms"] = dict(capture_to_request=170,request_wait=3050)
        episode, = latency.report(rows)["recent_recruits"]
        self.assertEqual((episode["requests"],episode["stops"],episode["elapsed_s"],episode["after_confirm_s"]),(1,1,17,11))
        self.assertEqual(episode["request_wait_ms"],3050)
        self.assertNotIn("answer_to_input_ms",episode)
        self.assertEqual(latency.report(rows[:-1]+[step(7,26,"trivial","continue","继续 (loot_done)")])["recent_recruits"],[episode])
        for partial in (rows[1:],rows[:-1],rows[:2]+rows[3:]):
            self.assertFalse(latency.report(partial)["recent_recruits"])

    def test_summary_does_not_report_missing_reads_as_zero(self):
        result = latency.report([dict(page=dict(kind="event"),timing_ms=dict(
            reads=[dict(capture_ocr_settle_ms=10), dict(capture_ocr_settle_ms=90)],
            request_wait=1000, capture_to_request=500, step_to_input=1700)),
            dict(page=dict(kind="event"), timing_ms=dict(script_from=3, step_to_input=240))])
        self.assertEqual(result["counts"]["scripted_confirmations"],1)
        self.assertEqual(result["ms"]["event"]["read"]["median"],50)
        self.assertEqual(result["ms"]["event"]["script_to_input"]["median"],240)
        self.assertNotIn("reply_to_input",result["ms"]["event"])

    def test_focus_does_not_affect_map_or_full_request(self):
        r = dict(waiting=True, mode="agent", screen=dict(kind="recruit"), feedback=dict(recent=[]),
                 state=dict(history=dict(decisions=[]), squad=[dict(name="酒神",skills=[1,2])],
                            relics=[dict(name="迷藏",effect="保留原始")]), map=dict(edges=[1]))
        original = deepcopy(r)
        self.assertNotIn("edges",turn_view.focus(r)["map"])
        self.assertEqual(r,original)
        r["map_source"] = "current"
        self.assertEqual(turn_view.focus(r),turn_view.compact(r))

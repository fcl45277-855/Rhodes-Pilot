import unittest
from unittest.mock import patch
from guide import action_batch as batch, game_tools


class ExitEvent(unittest.TestCase):
    def test_summon_keeps_same_ticket_inventory(self):
        title, name = "险路尽头", "召集同伴"
        effect = "使用留存的券招募干员"
        tickets = ["特种招募券", "术师招募券"]
        screen = dict(payload=dict(title=title))
        old = dict(step=2, screen=screen, state=dict(run=dict(stored_tickets=tickets)))
        new = dict(screen=screen, state=dict(run=dict(stored_tickets=tickets.copy())),
                   pending=dict(kind="event", created_step=2, target=name, data=dict(title=title, tapped=True)))
        action = dict(target=name, details=dict(index=1, effect=effect))
        opt = dict(index=1, title=name, selected=True, effect=effect+" 你有2张招募券")
        self.assertTrue(batch.event_match(old, action, new, opt))
        for extra in ("你有1张招募券", "你有2张招募券 消耗1希望"):
            self.assertFalse(batch.event_match(old, action, new, dict(opt, effect=effect+" "+extra)))
        new["state"]["run"]["stored_tickets"][0] = "医疗招募券"
        self.assertFalse(batch.event_match(old, action, new, opt))

    def test_remaining_ap_must_agree_with_exit_move_and_selected_offer(self):
        # The map HUD is stale on the exit page. Step 4331 showed the one AP
        # left after walking on two AP, only once 说服同伴 had been selected.
        from copy import deepcopy
        title, name = "险路尽头", "说服同伴"
        effect = "获得1件加工品，消耗全部行动力，转化为等 量希望，进入下一区域"
        action = dict(id="A1", kind="event_option", target=name, cost={},
                      details=dict(index=1, effect=effect, selected=False))
        move = dict(target=title, mode="walk", exit=True, dst=[1,1], expect_cost=1, ap_left=1)
        board = dict(step=5, run_id="r", floor=2, ap=2, exits=[[1,1]], chosen_move=move)
        rows = [dict(index=1,title=name,effect=effect,selected=False),
                dict(index=2,title="召集同伴",effect="使用留存的券招募干员",selected=False)]
        screen = dict(kind="event",hud=dict(floor=2,hope=0,ingots=37),
                      payload=dict(title=title,options=rows))
        old = dict(id="p", step=10, run_id="r", session={"id":"s"}, map=board, map_source="previous",
                   screen=screen, choices=[action],
                   state=dict(run=dict(floor=2, ap=2, ap_seen_step=6, ap_stale=True)))
        walk = dict(step=6, floor=2, page="map", action="go", target=title, cell=[1,1],
                    label="步行前往 险路尽头 (行动力-1)", verified_page=True, before=dict(ap=2),
                    expected_delta=dict(ap=-1), status="unknown")
        selected = dict(step=10, floor=2, action="event_option", target=name,
                        model=dict(choice="A1"), verified_page=True, status="observed")
        confirm = dict(id="A1",kind="event_confirm",target="确定这么做",details=dict(selected=name),cost={})
        new = dict(id="q", step=11, run_id="r", session={"id":"s"}, choices=[confirm],
                   state=deepcopy(old["state"]), screen=deepcopy(screen),
                   pending=dict(kind="event",target=name,created_step=10,data=dict(title=title,tapped=True)),
                   feedback=dict(recent=[walk,selected]))
        panel = new["screen"]["payload"]
        panel["options"][0].update(effect=effect+" 本区域剩余1点行动力",selected=True)
        panel["confirm_xy"] = [1193,235]
        self.assertIs(batch.confirmation(old,action,new),confirm)
        # Reproduce the 4455 -> 4456 exit: an icon on another disabled row
        # is read as a different glyph after selection.
        other = dict(index=3, title="离开黑池", effect="灯 现在不宜探索它的奥秘", selected=False)
        rows.append(other)
        panel["options"].append(dict(other, effect="天 现在不宜探索它的奥秘"))
        self.assertIs(batch.confirmation(old,action,new),confirm)
        for effect in ("天 现在不宜探索它的奥秘 消耗1希望", "进入黑潭", "天"):
            with patch.dict(panel["options"][-1], effect=effect):
                self.assertIsNone(batch.confirmation(old,action,new))
        for row,change in (
                (move,dict(dst=[3,0])), (move,dict(mode="标准引擎")), (move,dict(ap_left=2)),
                (board,dict(run_id="other")), (board,dict(ap=3)), (walk,dict(verified_page=False)),
                (walk,dict(status="mismatch")), (walk,dict(target="其他")),
                (walk,dict(expected_delta={"ap":-2})), (walk,dict(step=3)),
                (new["state"]["run"],dict(ap_seen_step=7)), (new["screen"]["hud"],dict(ingots=36)),
                (confirm,dict(cost={"hope":1})), (panel,dict(options=panel["options"]+[dict(title="新选择")])),
                (new,dict(choices=[confirm,dict(kind="event_option",target="新选择")])),
                (panel["options"][0],dict(effect=effect+" 本区域剩余2点行动力")),
                (panel["options"][0],dict(effect=effect+" 本区域剩余1点行动力 消耗1希望")),
                (panel["options"][0],dict(effect=effect+" 本区域剩余1点行动力 血孩子"))):
            with self.subTest(change=change), patch.dict(row,change):
                self.assertIsNone(batch.confirmation(old,action,new))

    def test_event_punctuation_only(self):
        name = "赶跑它"
        screen = dict(payload=dict(title="思乡心切"))
        old = dict(step=2, screen=screen)
        new = dict(screen=screen, pending=dict(kind="event", created_step=2, target=name,
                                              data=dict(title="思乡心切", tapped=True)))
        action = dict(target=name, details=dict(index=1,effect="我也迷路了！管不了你！"))
        opt = dict(index=1,title=name,effect="我也迷路了！管不了你!")
        self.assertTrue(batch.event_match(old, action, new, opt))
        self.assertFalse(batch.event_match(old, action, new, dict(opt, effect="我也迷路了！管不了你?")))
        self.assertFalse(batch.event_match(old, action, new, dict(opt, effect=opt["effect"]+"消耗2希望")))

    def test_prayer_expansion_exact_cost_and_catalog(self):
        name, effect = "帮助倒下的探险家同伴", "消耗10源石锭，获得收藏品 ·谒日之祈"
        screen = dict(payload=dict(title="险路尽头"))
        reward = dict(kind="relic", name="谒日之祈", effect_source="blackflow.db",
                      effect="区域III血色空脉及后续区域中出现熄日余径，探险者会出现在熄日余径的战斗中")
        offer = dict(index=3,name=name,effect=effect,reward=reward)
        old = dict(step=1,screen=screen,state=dict(offers=[offer]))
        new = dict(screen=screen,pending=dict(kind="event",created_step=1,target=name,
                   data=dict(title="险路尽头",tapped=True)))
        action = dict(target=name,details=dict(index=3,effect=effect))
        def matches(text):
            return batch.event_match(old,action,new,dict(index=3,title=name,effect=text))
        shown = effect+" 区域Ⅲ血色空脉及后续区域中出现熄日余径 探险者会出现在熄日余径的战斗中"
        self.assertTrue(matches(shown))
        self.assertFalse(matches(shown.replace("10", "12")))
        self.assertFalse(matches(shown+" 消耗1希望"))
        self.assertFalse(matches(shown.replace("Ⅲ","Ⅱ")))


def packet(step, cash, rows, last=None):
    recent = []
    shop = dict(name="秘境行商", tab="buy", ingots=cash)
    if last:
        recent.append(dict(step=step-1, action=last["kind"], model=dict(choice=last["id"]),
                           verified_page=True, status="matched" if last["kind"]=="confirm_trade" else "observed"))
    if rows and rows[0]["kind"] == "confirm_trade":
        shop.update(op="buy", name=rows[0]["target"], amount=batch.price(rows[0]))
    r = dict(id=str(step), step=step, waiting=True, run_id="run", session=dict(id="session"),
             feedback=dict(recent=recent), state=dict(run=dict(ingots=cash, floor=2)),
             choices=rows, screen=dict(kind="shop_confirm" if shop.get("op") else "shop",
                                       payload=shop, hud=dict(ingots=cash)))
    r["tools"] = game_tools.catalog(r)
    if shop.get("op"):
        r["pending"] = dict(created_step=step-1, target=shop["name"], data={"price":shop["amount"]})
    return r


def item(i, name, price, op="buy"):
    return dict(id=i, label=name, target=name, kind=op, details=dict(op="buy"), terms=dict(price=price))


class TestBatch(unittest.TestCase):
    def setUp(self):
        a,b = item("A1","血橙",4), item("A2","涂装佩洛",8)
        ca = item("A1","血橙",4,"confirm_trade")
        moved = item("A4","涂装佩洛",8)
        cb = item("A1","涂装佩洛",8,"confirm_trade")
        self.pages = [packet(1,14,[a,b]),packet(2,14,[ca],a),packet(3,10,[moved],ca),
                      packet(4,10,[cb],moved),packet(5,2,[],cb)]

    def play(self, reserve=2):
        with patch.object(game_tools,"available",return_value=self.pages[0]), patch.object(
                game_tools,"perform",side_effect=[dict(next=p) for p in self.pages[1:]]):
            result = batch.execute("1",["A1","A2"],"留两锭",1,reserve)
            return [r["choice"] for r in result["submitted"]]

    def test_rebind_changed_slot(self):
        self.assertEqual(self.play(),["A1","A1","A4","A1"])

    def test_scripted_confirm_requires_both_receipts(self):
        first, mid, second, end, final = self.pages
        for previous, after, step, name, charge in ((mid,second,1,"血橙",4),(end,final,3,"涂装佩洛",8)):
            recent = after["feedback"]["recent"]
            recent[0].update(script_from=step, target=name, expected_delta={"ingots":-charge})
            recent.insert(0, previous["feedback"]["recent"][0])
        self.pages = [first, second, final]
        self.assertEqual(self.play(),["A1","A4"])
        second["feedback"]["recent"][-1]["script_from"] = 0
        self.assertEqual(self.play(),["A1"])

    def set_box(self, index, used):
        pg = self.pages[index]
        pg["screen"]["payload"]["kind"] = "secret"
        for view in (pg["screen"]["hud"], pg["state"]["run"]):
            view.update(box_count=used, box_cap=10)

    def test_sell_before_whole_basket_overflows(self):
        self.set_box(0,9)
        with self.assertRaisesRegex(ValueError, "先核价卖出"):
            self.play()
        self.set_box(0,10)
        with self.assertRaises(ValueError):
            batch.plan(self.pages[0],["A2"],2)

    def test_extra_part_received_or_count_stale(self):
        self.set_box(0,8)
        self.set_box(2,10)
        self.assertEqual(len(self.play()),2)
        self.set_box(2,9)
        self.pages[2]["screen"]["hud"]["box_count"] = 10
        self.assertEqual(len(self.play()),2)
        self.set_box(2,9)
        self.assertEqual(len(self.play()),4)

    def test_moss_counts_all_three_extra_balls(self):
        self.pages[0]["choices"][0]["target"] = "多生苔藓"
        self.set_box(0,7)
        with self.assertRaises(ValueError):
            batch.plan(self.pages[0],["A1"],0)
        self.set_box(0,6)
        self.assertEqual(len(batch.plan(self.pages[0],["A1"],0)),1)

    def test_reserve_before_first_input(self):
        with self.assertRaises(ValueError):
            self.play(3)

    def test_price_change(self):
        self.pages[2]["choices"][0]["terms"]["price"] = 9
        self.assertEqual(len(self.play()),2)

    def test_stale_cash(self):
        self.pages[2]["state"]["run"]["ingots"] = 14
        self.assertEqual(len(self.play()),2)

    def test_different_confirmation(self):
        self.pages[1]["screen"]["payload"]["name"] = "其他"
        self.assertEqual(len(self.play()),1)

    def test_interruption(self):
        self.pages[2]["screen"]["kind"] = "recruit"
        self.assertEqual(len(self.play()),2)

    def test_session_change(self):
        self.pages[1]["session"]["id"] = "changed"
        self.assertEqual(len(self.play()),1)

    def test_unverified(self):
        self.pages[1]["feedback"]["recent"][0]["verified_page"] = False
        self.assertEqual(len(self.play()),1)

    def test_timeout(self):
        self.pages[1] = dict(waiting=False)
        self.assertEqual(len(self.play()),1)

    def test_remote_batch_cannot_override_a_new_pilot_decision(self):
        old = self.pages[0]
        action = old["choices"][0]
        action.update(kind="select_node", target="作战", terms=dict(mode="walk",dst=[1,0],expect_cost=1))
        new = packet(2,14,[],action)
        old["map"] = new["map"] = {"player":[0,0]}
        new["screen"]["kind"] = "map"
        new["choices"] = [dict(kind="go", target="作战",terms=action["terms"],cost=dict(ap=1))]
        self.assertIsNone(batch.follow(old,action,new))
        new["pending"] = dict(kind="move_mode",target="walk",created_step=old["step"],data=dict(stage="open"))
        new["choices"] = [dict(kind="set_move_mode",target="walk",terms=dict(want="walk"),details=dict(uses_left=1))]
        self.assertIsNone(batch.follow(old,action,new))

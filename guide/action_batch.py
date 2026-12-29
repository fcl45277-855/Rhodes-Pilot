"""Execute an explicit current-page plan. Each input still needs a fresh pilot request."""
import re
from time import monotonic
from . import game_tools


def one(rows):
    return rows[0] if len(rows) == 1 else None


def payload(req):
    return req["screen"].get("payload") or {}


def run(req):
    return req["state"]["run"]


def price(item):
    return item.get("terms", {}).get("price")


def trade_key(item):
    return item["kind"], item.get("target"), price(item), item.get("details", {}).get("effect")


def _title(text):
    return (text or "").replace("！", "!").replace("？", "?")


def _description(text):
    # Only layout and paired punctuation may vary in a catalog description.
    return re.sub(r"[\s()（）]", "", text or "")


def _exit_remainder(old, action, new, opt, extra):
    """Check the selected AP caption against the last one-step walk into this exit."""
    board = old.get("map") or {}
    move = board.get("chosen_move") or {}
    left = move.get("ap_left")
    step = board.get("step")
    before = action["details"]["effect"]
    if (type(left) is not int or left < 1 or extra != f"本区域剩余{left}点行动力"
            or before.replace(" ", "") != "获得1件加工品，消耗全部行动力，转化为等量希望，进入下一区域"
            or action.get("cost") or type(step) is not int or not step < old["step"]
            or old.get("map_source") != "previous" or board.get("issues")
            or board.get("run_id") != old.get("run_id") or board.get("floor") != run(old).get("floor")
            or move.get("mode") != "walk" or move.get("exit") is not True
            or move.get("target") != "险路尽头" or move.get("dst") not in board.get("exits", [])
            or type(move.get("expect_cost")) is not int or move["expect_cost"] != 1
            or type(board.get("ap")) is not int or board["ap"] != left + 1):
        return False
    # The exit HUD hides AP. The saved run still holds the pre-move reading.
    # Require an adjacent, verified walk and the exact post-move amount, not
    # just a new caption or an old route prediction.
    recent = new.get("feedback", {}).get("recent", [])
    if len(recent) < 2:
        return False
    walk = recent[-2]
    if (walk.get("page") != "map" or walk.get("action") != "go" or walk.get("target") != "险路尽头"
            or walk.get("label") != "步行前往 险路尽头 (行动力-1)"
            or walk.get("verified_page") is not True or walk.get("status") not in ("unknown","matched")
            or walk.get("floor") != board["floor"] or walk.get("cell") != move["dst"]
            or walk.get("step") != step + 1 or walk["step"] >= old["step"]
            or walk.get("before", {}).get("ap") != board["ap"] or walk.get("expected_delta") != {"ap": -1}
            or walk.get("observed_delta", {}).get("ap", -1) != -1):
        return False
    for req in old, new:
        st = run(req)
        if (st.get("ap_stale") is not True or st.get("ap_seen_step") != walk["step"]
                or st.get("ap") != board["ap"] or (req["screen"].get("hud") or {}).get("ap") is not None):
            return False
    # Only the selected row may acquire this suffix. Never accept new choices or costs.
    expected = [dict(o, selected=False, effect=before) if o is opt else o
                for o in payload(new).get("options", [])]
    return ([_exit_row(o) for o in expected] == [_exit_row(o) for o in payload(old).get("options", [])]
            and all(not c.get("cost") and (c["kind"] == "event_confirm" or c in old["choices"])
                    for c in new["choices"]))


def _exit_row(row):
    # Only the unselected, unavailable black-pool row has this decorative
    # glyph. Do not erase text from the selected offer or any other effect.
    if (row.get("title") == "离开黑池" and row.get("selected") is False
            and row.get("effect") in ("灯 现在不宜探索它的奥秘", "天 现在不宜探索它的奥秘")):
        return dict(row, effect="现在不宜探索它的奥秘")
    return row


def event_match(old, action, new, opt):
    details = action.get("details", {})
    pending = new.get("pending") or {}
    target = action["target"]
    if (not opt or _title(opt.get("title")) != _title(target) or details.get("index") != opt.get("index")
            or details.get("selected") or _title(pending.get("target")) != _title(target)
            or pending.get("kind") != "event" or pending.get("data", {}).get("title") != payload(old).get("title")
            or pending.get("created_step") != old["step"] or not pending.get("data", {}).get("tapped")):
        return False
    before, after = details.get("effect"), opt.get("effect")
    if not before or "血孩子" in before or "血孩子" in (after or ""):
        return False
    if _title(before) == _title(after):
        return True
    # Selection can hide the exit caption or expand the reward's catalog text.
    title = payload(new).get("title")
    if title == "回滚文明" and target == "离开" and before == "多一事不如少一事" and after == "":
        return True
    if not after or not after.startswith(before + " "):
        return False
    extra = after[len(before)+1:]
    if (title, target, before) == ("险路尽头", "召集同伴", "使用留存的券招募干员"):
        tickets = run(old).get("stored_tickets")
        return (not action.get("cost") and isinstance(tickets, list) and bool(tickets)
                and tickets == run(new).get("stored_tickets")
                and all(isinstance(t, str) and t.endswith("招募券") for t in tickets)
                and extra == f"你有{len(tickets)}张招募券")
    if (title, target, before, extra) == ("沉寂之屋", "清理门上的人形藤蔓",
                                        "消耗2目标生命值，获得笼控器 ·笼控器", "在不期而遇中存在特殊作用"):
        return (old["screen"].get("hud") or {}).get("life", 0) > 2
    if (title == "回滚文明" and target in ("复原藏品", "继续赞助它")
            and re.fullmatch(r"你有[1-9]\d*个可供交换的收藏品", extra)):
        return True
    if title == "未涉足之树" and target == "尝试探索树的内部":
        return bool(re.fullmatch(r"你有[1-9]\d*名可以运送物资的干员", extra))
    if title == "险路尽头" and target == "说服同伴" and "消耗全部行动力" in before:
        return extra == "本区域剩余0点行动力" or _exit_remainder(old, action, new, opt, extra)
    if title == "溯源" and "消耗零件箱里的1件加工品" in before:
        parts = [p for p in old["state"].get("parts", []) if p.get("name")
                 and before.endswith("·" + p["name"]) and p.get("category") == "加工品"]
        return len(parts) == 1 and bool(parts[0].get("effect")) and (
            _description(parts[0]["effect"]) == _description(extra))
    # No open-ended prefix match: a changed price, reward or extra cost is a new decision.
    row = one([r for r in old["state"].get("offers", []) if r.get("index") == opt["index"]
               and r.get("name") == target and r.get("effect") == before])
    reward = (row or {}).get("reward") or {}
    if (reward.get("kind") == "relic" and reward.get("effect_source") == "blackflow.db"
            and reward.get("name") and reward["name"] in before and reward.get("effect")):
        if (title, target, reward["name"], before) == (
                "险路尽头", "帮助倒下的探险家同伴", "谒日之祈", "消耗10源石锭，获得收藏品 ·谒日之祈"):
            # Only the appended description uses a Roman numeral and line breaks
            # in place of catalog commas. Price and selected title remain exact.
            shown = _description(extra).replace("区域Ⅲ", "区域III")
            return shown in (_description(reward["effect"]), _description(reward["effect"]).replace("，", ""))
        return _description(extra) == _description(reward["effect"])
    return False


def recruit_match(old, action, new, confirm):
    p, q = payload(old), payload(new)
    target = action.get("target")
    pending = new.get("pending") or {}
    terms = pending.get("data", {})
    fee = action.get("terms", {}).get("hope")
    start = p.get("hope")
    if (not confirm or not target or p.get("detail_name") or q.get("detail_name") != target
            or pending.get("kind") != "recruit" or pending.get("created_step") != old["step"]
            or pending.get("target") != target or not terms.get("agent_pick") or not terms.get("picked")
            or type(fee) is not int or fee != terms.get("hope") or type(start) is not int
            or not 0 <= fee <= start or start != run(old).get("hope")
            or type(q.get("hope")) is not int or q["hope"] != run(new).get("hope")
            or p.get("hope_max") != q.get("hope_max") or not q.get("confirm_xy")
            or confirm.get("cost") != {"hope": fee}):
        return False
    # Selection previews the balance AFTER the deduction, even marking
    # the chosen card "缺希望". Check the exact delta and original affordability.
    if q["hope"] != start - fee:
        return False
    original = one([c for c in p.get("cards", []) if c.get("name") == target])
    selected = one([c for c in q.get("cards", []) if c.get("name") == target])
    if (not original or not selected or original.get("lacking_hope") or original.get("hope") != fee
            or any(c.get("suspect_ocr") or c.get("random_direct") for c in (original, selected))):
        return False
    return all(original.get(k) == selected.get(k) == action.get("details", {}).get(k)
               for k in ("hope", "promoted", "temp", "level"))


def linked(old, action, new):
    return (new.get("waiting") and not new.get("blocking") and not new.get("preview_only")
            and old["id"] != new["id"] and receipt_matches(old, action, new))


def receipt_matches(old, action, new):
    if not old.get("run_id") or old["run_id"] != new.get("run_id"):
        return False
    if not old["session"]["id"] or old["session"]["id"] != new.get("session", {}).get("id"):
        return False
    history = new.get("feedback", {}).get("recent") or []
    last = history[-1] if history else {}
    scripted = (old.get("automatic_result") is True and action["kind"] == "event_option"
                and not last.get("model") and last.get("target") == action["target"])
    if (type(old.get("opening_from")) is int and old["opening_from"] < old["step"]
            and action["kind"] in ("choose_card", "pick_card") and run(old)["floor"] is None):
        scripted = (not last.get("model") and last.get("script_from") == old["opening_from"]
                    and last.get("target") == action["target"])
    return (run(old)["floor"] == run(new)["floor"] and new["step"] > old["step"]
            and last.get("step") == old["step"] and last.get("action") == action["kind"]
            and (scripted or last.get("model", {}).get("choice") == action["id"])
            and last.get("verified_page") is True and last.get("status") in ("observed", "matched"))


CONFIRMATIONS = {"event_option": "event_confirm", "pick_card": "recruit_confirm",
                 "buy": "confirm_trade", "sell": "confirm_trade",
                 "keep_ticket": "keep_ticket", "plant": "plant", "choose_card": "card_confirm"}


def confirmation(old, action, new):
    """An immediately adjacent, freshly observed confirmation, never another strategy choice."""
    k = action["kind"]
    if (k not in CONFIRMATIONS or new["step"] != old["step"] + 1 or not receipt_matches(old, action, new)
            or old.get("blocking") or new.get("blocking") or old.get("preview_only") or new.get("preview_only")):
        return None
    if k == "pick_card" and action.get("details", {}).get("confirm_free_boost") is True:
        before, after = payload(old), payload(new)
        name = action["target"]
        pending = new.get("pending") or {}
        data = pending.get("data") or {}
        if (not name or action.get("cost") or old.get("pending") or before.get("viewing")
                or before.get("skills") or after.get("viewing") != name or not after.get("skills")
                or not before.get("voucher_count") or before["voucher_count"] != after.get("voucher_count")
                or pending.get("kind") != "squad" or pending.get("target") != name
                or pending.get("created_step") != old["step"] or data.get("from") != "boost_recruit"
                or data.get("agent_pick") is not True or data.get("temp") is not False
                or type(before.get("hope")) is not int or before["hope"] != after.get("hope")):
            return None
        for req, panel in ((old,before),(new,after)):
            card = one([c for c in panel.get("candidates",[]) if c.get("name") == name])
            if (req["screen"]["kind"] != "squad_pick" or panel.get("variant") != "boost_recruit"
                    or not panel.get("confirm_xy") or not panel.get("giveup_xy") or panel.get("scouting")
                    or not card or card.get("temp") is not False or panel.get("free_boost",[]).count(name) != 1
                    or panel.get("hope") != run(req).get("hope")):
                return None
        return one([a for a in new["choices"] if a["kind"] == "squad_confirm"
                    and a["target"] == "招募并增益" and not a.get("cost")])
    if k == "event_option":
        h, g = old["screen"].get("hud") or {}, new["screen"].get("hud") or {}
        if (not h or not g or not payload(new).get("confirm_xy")
                or any(h.get(x) != g.get(x) for x in ("floor", "life", "life_max", "shield", "hope",
                                                     "ingots", "ap", "relic_count", "box_count", "box_cap"))):
            return None
    if k in ("buy", "sell"):
        pending = new.get("pending") or {}
        if (pending.get("created_step") != old["step"] or pending.get("target") != action["target"]
                or pending.get("data", {}).get("price") != price(action) or "血孩子" in action["target"]
                or type(price(action)) is not int or price(action) < 0
                or type(run(old).get("ingots")) is not int
                or (k == "buy" and (run(old)["ingots"] < price(action) or not fits(old, [action])))):
            return None
    match = matching_choice(old, action, new)
    if match and match["kind"] == CONFIRMATIONS[k]:
        return match
    return None


def trade_receipt(old, action, new):
    """The pilot may have confirmed in-process. Require both linked, verified receipts."""
    if (action["kind"] not in ("buy", "sell") or not new.get("waiting")
            or new.get("preview_only") or new.get("blocking") or new.get("id") == old["id"]):
        return False
    rows = new.get("feedback", {}).get("recent", [])
    if len(rows) < 2 or not receipt_matches(old, action, dict(new, feedback={"recent": rows[:-1]})):
        return False
    last = rows[-1]
    delta = price(action) * (1 if action["kind"] == "sell" else -1)
    return (last.get("script_from") == old["step"] and last.get("step") == old["step"] + 1
            and last.get("action") == "confirm_trade" and last.get("target") == action["target"]
            and last.get("expected_delta", {}).get("ingots") == delta
            and last.get("status") == "matched" and last.get("verified_page") is True)


def follow(old, a, new):
    """Only a matching confirmation. No purchases from names outside the initial plan."""
    if not linked(old, a, new):
        return None
    if a["kind"] in CONFIRMATIONS:
        return confirmation(old, a, new)
    # Only the pilot knows if a new board, roster, hidden battle or event
    # produced a fresh choice. Never override its refusal to continue.
    if a["kind"] == "discard_select":
        return matching_choice(old, a, new)
    return None


def matching_choice(old, a, new):
    """Shared by the remote batch and the pilot's in-process, single-use continuation."""
    k, name, terms = a["kind"], a.get("target"), a.get("terms", {})
    p, q = payload(old), payload(new)
    kind = new["screen"]["kind"]
    if not name:
        return None
    if any(run(old).get(key) != run(new).get(key) for key in ("life", "shield", "ingots", "ap")):
        return None
    if k != "pick_card" and run(old).get("hope") != run(new).get("hope"):
        return None
    def find(action):
        return one([c for c in new["choices"] if c["kind"] == action and c.get("target") == name])
    if k in ("keep_ticket", "plant", "choose_card"):
        pen = new.get("pending") or {}
        data = pen.get("data") or {}
        chosen = one([c for c in new["choices"] if c["kind"] == CONFIRMATIONS[k]])
        if (not chosen or chosen.get("cost") or a.get("cost") or pen.get("created_step") != old["step"]):
            return None
        before = old["screen"]["kind"]
        if k == "keep_ticket" and (before,kind) == ("recruit","ticket_keep"):
            ticket = a.get("selected_target")
            held, cap = p.get("kept"), p.get("keep_cap")
            source = (old.get("pending") or {}).get("data", {}).get("ticket")
            if (pen.get("kind") == "ticket_keep" and data.get("from") == "recruit" and p.get("keep_xy")
                    and not p.get("detail_name") and q.get("ok_xy") and q.get("cancel_xy")
                    and ticket and ticket.endswith("招募券") and ticket != "招募券"
                    and source == ticket == q.get("ticket") == chosen.get("target") == pen.get("target")
                    and type(held) is int and type(cap) is int and 0 <= held < cap
                    and held == q.get("kept") == a.get("details", {}).get("kept")
                    and cap == q.get("cap") == a.get("details", {}).get("cap")):
                return chosen
        if k == "plant" and (before,kind) == ("shop","seed_plant"):
            # More than one seed introduces a quantity decision.
            if (pen.get("kind") == "plant" and name == "开始培育" and chosen.get("target") == "确认培育"
                    and p.get("tab") == "buy" and p.get("kind") == "secret" and p.get("seed_xy")
                    and q.get("stock") == q.get("count") == 1 and q.get("confirm_xy")
                    and q.get("cancel_xy") and type(p.get("ingots")) is int
                    and p["ingots"] == run(old).get("ingots") == (new["screen"].get("hud") or {}).get("ingots")):
                return chosen
        if k == "choose_card" and before == kind == "cards":
            step = p.get("step")
            original = one([o for o in p.get("options", []) if o.get("name") == name])
            current = one([o for o in q.get("options", []) if o.get("name") == name])
            desc = a.get("details",{}).get("desc")
            if (step in ("选择分队","选择支援","选择招募组合") and step == q.get("step") == data.get("step")
                    and pen.get("kind") == "card" and data.get("picked") and chosen.get("details",{}).get("opening")
                    and q.get("confirm_xy") and name == pen.get("target") == q.get("selected") == chosen.get("target")
                    and original and current and desc and original.get("desc") == data.get("desc") == desc
                    and (not current.get("desc") or desc.endswith(current["desc"]))):
                return chosen
        return None
    if k in ("buy", "sell") and kind == "shop_confirm":
        c = find("confirm_trade")
        amount = price(a)
        if (c and type(amount) is int and price(c) == amount and q.get("amount") == amount
                and q.get("name") == name and q.get("op") == k and c.get("details", {}).get("op") == k
                and (new["screen"].get("hud") or {}).get("ingots") == run(old)["ingots"]):
            return c
    if k == "discard_select" and kind == "part_detail" and name == "枯苔藓球":
        c = find("discard")
        if (c and p.get("must_discard") == 1 and q.get("name") == name and q.get("category") == "自然物"
                and q.get("value") == terms.get("agent_value") == c.get("terms", {}).get("agent_value") == 2
                and run(new).get("box_count") == p.get("count") and p["count"] > p["cap"]):
            return c
    if k == "pick_card" and kind == "recruit" and q.get("detail_name") == name:
        c = find("recruit_confirm")
        if recruit_match(old, a, new, c):
            return c
    if k == "event_option" and kind == "event" and p.get("title") and p["title"] == q.get("title"):
        opt = one([o for o in q.get("options", []) if o.get("selected")])
        if event_match(old, a, new, opt):
            return one([c for c in new["choices"] if c["kind"] == "event_confirm"
                        and _title(c.get("details", {}).get("selected")) == _title(name)])
    return None


def fits(req, rows):
    """A direct part purchase takes one slot. 多生苔藓 also gives three balls."""
    shelf = req["state"].get("offers", [])
    required = 0
    for item in rows:
        matches = [o for o in shelf if o.get("name") == item["target"] and o.get("price") == price(item)]
        if payload(req).get("kind") == "secret" or any(o.get("kind") == "part" for o in matches):
            required += 4 if item["target"] == "多生苔藓" else 1
        elif item["target"] == "林中小手":
            required += 3
    if not required:
        return True
    hud = req["screen"].get("hud") or {}
    count, cap = hud.get("box_count"), hud.get("box_cap")
    return (type(count) is int and type(cap) is int and count == run(req).get("box_count")
            and cap == run(req).get("box_cap") and 0 <= count <= cap - required)


def plan(req, ids, reserve):
    if (not req.get("waiting") or req.get("preview_only") or req.get("blocking")
            or not req.get("session", {}).get("id") or not req.get("run_id")):
        raise ValueError("需要本局可执行的实时请求。")
    if (not 1 <= len(ids) <= 12 or any(not isinstance(i, str) for i in ids)
            or len(set(ids)) != len(ids) or type(reserve) is not int or reserve < 0):
        raise ValueError("需要本页不重复的操作编号和非负预留。")
    rows = [one([r for r in req["choices"] if r["id"] == i]) for i in ids]
    if not all(rows):
        raise ValueError("目标不在本次请求中。")
    k = rows[0]["kind"]
    if k not in ("buy", "sell"):
        if len(rows) != 1 or k not in (*CONFIRMATIONS, "select_node", "discard_select") or reserve:
            raise ValueError("仅限一次选择及确认，或同页同方向交易。")
        return rows
    cash = run(req).get("ingots")
    if (req["screen"]["kind"] != "shop" or payload(req).get("tab") != k or not payload(req).get("name")
            or type(cash) is not int or payload(req).get("ingots") != cash
            or any(r["kind"] != k or not r.get("target") or "血孩子" in r["target"]
                   or type(price(r)) is not int or price(r) < 0 for r in rows)):
        raise ValueError("交易方向、目标、现金或价格未核准。")
    if k == "buy" and sum(map(price, rows)) + reserve > cash:
        raise ValueError("整单超过扣除预留后的可用锭数。")
    if k == "buy" and not fits(req, rows):
        raise ValueError("零件箱余量不够或未核实。先核价卖出低价值零件腾格，再重新提交。")
    return rows


def execute(token, ids, why, cite, reserve=0):
    req = game_tools.available(0)
    if req.get("id") != token:
        raise ValueError("本轮已经变化，未执行。")
    order = plan(req, ids, reserve)
    current = order.pop(0)
    shop = payload(req)
    sent = []
    deadline = monotonic() + 45
    while current and len(sent) < 24 and monotonic() < deadline:
        action_id = current["id"]
        tool = one([key for key, values in req["tools"].items() if action_id in values])
        if not tool:
            break
        result = game_tools.perform(req["id"], tool, action_id, why if not sent else
                                    "执行已选清单，复核本轮目标与费用：" + current["label"][:105],
                                    cite if not sent else 1, wait_seconds=10)
        sent.append({"step": req["step"], "choice": action_id, "label": current["label"]})
        nxt = result.get("next") or {"waiting": False}
        scripted = trade_receipt(req, current, nxt)
        if not scripted and not linked(req, current, nxt):
            req = nxt
            break
        if (current["kind"] == "confirm_trade" or scripted) and order:
            op = current["kind"] if scripted else current["details"]["op"]
            cash = run(req)["ingots"] + (1 if op == "sell" else -1) * price(current)
            req = nxt
            after = payload(req)
            if (req["screen"]["kind"] != "shop" or req["feedback"]["recent"][-1]["status"] != "matched"
                    or any(after.get(t) != shop.get(t) for t in ("name","kind","tab","keeper"))
                    or after.get("ingots") != cash or run(req).get("ingots") != cash
                    or (op == "buy" and (sum(map(price, order)) + reserve > cash
                                         or run(req).get("box_overload") or not fits(req, order)))):
                break
            matches = [c for c in req["choices"] if trade_key(c) == trade_key(order[0])]
            if not matches or (len(matches) > 1 and op != "sell"):
                break
            # Identical sale slots must all be explicitly included, including multiplicity.
            if len(matches) != sum(trade_key(c) == trade_key(order[0]) for c in order):
                break
            current = matches[0]
            order.pop(0)
        else:
            current = follow(req, current, nxt)
            req = nxt
    return {"submitted": sent, "next": req, "status": "check_feedback"}

"""Page through the same voucher using only verified scroll choices."""
from time import monotonic

from . import game_tools
from .action_batch import one, payload, run


def _ticket(req):
    pending = req.get("pending") or {}
    if (not req.get("waiting") or req.get("blocking") or req.get("preview_only")
            or req.get("screen", {}).get("kind") not in ("recruit","squad_pick")
            or pending.get("kind") not in (None, "recruit") or pending.get("target")):
        return None
    p = payload(req)
    data = pending.get("data") or {}
    if req["screen"]["kind"] == "squad_pick":
        if (p.get("variant") != "boost_recruit" or pending or p.get("viewing") or p.get("skills")
                or not p.get("candidates") or p.get("scouting") or not p.get("voucher_count")
                or not p.get("confirm_xy") or not p.get("giveup_xy") or type(p.get("hope")) is not int
                or p["hope"] != run(req).get("hope") or not req.get("run_id")
                or not req.get("session",{}).get("id")):
            return None
        return ("boost_recruit",req["run_id"],req["session"]["id"],run(req).get("floor"),
                p["hope"],p["voucher_count"])
    if (p.get("detail_name") or not p.get("cards") or type(p.get("hope")) is not int
            or p["hope"] != run(req).get("hope") or not req.get("run_id")
            or not req.get("session", {}).get("id")):
        return None
    return (req["run_id"],req["session"]["id"],run(req).get("floor"),
            p["hope"],p.get("hope_max"),p.get("kept"),p.get("keep_cap"),
            data.get("ticket"),data.get("cls"),data.get("initial"),data.get("source"),
            data.get("remaining"),run(req).get("stored_tickets"))


def _intermediate_pages(old, scroll, new):
    """Return only the names actually recorded by the pilot, or None on a gap."""
    pen = new.get("pending") or {}
    steps = new.get("state", {}).get("history", {}).get("decisions", [])
    kind = old["screen"]["kind"]
    turn = old["session"].get("turn")
    if (not new.get("id") or new["id"] == old["id"] or type(new.get("step")) is not int
            or (turn is not None and (type(turn) is not int or new["session"].get("turn") != turn + 1))):
        return None
    count = new["step"] - old["step"]
    if (not 1 <= count <= min(4, len(steps))
            or any(row.get("page") != kind or row.get("step") != i
                   or row.get("outcome") != "ok" or row.get("label") != scroll["label"]
                   for i, row in enumerate(steps[-count:], old["step"]))):
        return None
    if kind == "squad_pick":
        return [] if not pen and count == 1 else None
    if pen.get("kind") != "recruit" or pen.get("created_step") != new["step"] - 1:
        return None
    if count == 1:
        return []
    # empty_recruit_scroll may advance through otherwise unselectable pages.
    # These pages have no model requests. Require its full ordered trace as
    # well as the matching consecutive history, never infer a missing drag.
    if scroll["target"] != "recruit_more" or turn is None:
        return None
    prior = (old.get("pending") or {}).get("data", {}).get("empty_forward_pages", [])
    trace = pen.get("data", {}).get("empty_forward_pages", [])
    if (not isinstance(prior, list) or not isinstance(trace, list)
            or len(trace) != len(prior) + count or len(trace) > 4
            or trace[:len(prior)] != prior
            or trace[len(prior)] != [c.get("name") for c in payload(old)["cards"]]):
        return None
    skipped = trace[len(prior)+1:]
    for i, names in enumerate(skipped, len(prior)+1):
        if (not isinstance(names, list) or not names or names in trace[:i]
                or any(not isinstance(n, str) or not n.strip() or "?" in n for n in names)):
            return None
    return skipped


def find(token, names, why, cite, max_pages=4, direction="forward"):
    """Stop on a target (even unaffordable), temporary recruit, ambiguity or page change."""
    if (not isinstance(names, list) or not 1 <= len(names) <= 8
            or not all(isinstance(n,str) and 0 < len(n.strip()) <= 32 and n.strip() == n for n in names)
            or type(max_pages) is not int or not 1 <= max_pages <= 6
            or direction not in ("forward", "back")):
        raise ValueError("需要 1 到 8 个准确干员名，方向 forward 或 back，最多翻 1 到 6 页。")
    target = "recruit_back" if direction == "back" else "recruit_more"
    req = game_tools.available(0)
    key = _ticket(req)
    if key is None or req["id"] != token:
        raise ValueError("需要当前未选中干员的招募请求。")
    deadline = monotonic() + 35
    seen, pages, sent = set(), [], []
    prices = {}
    while True:
        boost = req["screen"]["kind"] == "squad_pick"
        cards = payload(req)["candidates" if boost else "cards"]
        page = [{k:c[k] for k in ("name","hope","temp","promoted","lacking_hope","suspect_ocr")
                 if k in c} for c in cards]
        signature = tuple(c.get("name") for c in page)
        pages.append(dict(step=req["step"], cards=page))
        if any(c.get("name") in names for c in page):
            reason = "visible"
            break
        if sent and any(c.get("temp") or c.get("random_direct") for c in cards):
            reason = "special"
            break
        if any(not c.get("name") or "?" in c["name"] or c.get("suspect_ocr") for c in cards):
            reason = "uncertain"
            break
        # Adjacent pages can overlap. The same visible offer must keep its
        # cost, even if available hope and the ticket count are unchanged.
        if not boost and any(type(c.get("hope")) is not int or c["hope"] < 0
                             or prices.setdefault((c["name"], c.get("promoted"), c.get("temp")),
                                                  c["hope"]) != c["hope"] for c in page):
            reason = "uncertain"
            break
        if signature in seen:
            reason = "repeated"
            break
        seen.add(signature)
        remaining = int(deadline - monotonic())
        if len(pages) > max_pages or remaining <= 0:
            reason = "limit"
            break
        scroll = one([a for a in req["choices"] if a.get("kind") == "scroll"
                      and a.get("target") == target and not a.get("cost")])
        if (not scroll or (direction == "forward" and not boost and not payload(req).get("more_drag"))
                or (direction == "back" and boost)
                or scroll["id"] not in req["tools"].get("game_scroll",[])):
            reason = "no_" + direction
            break
        reply = game_tools.perform(req["id"],"game_scroll",scroll["id"],
                                  why if not sent else "继续找指定干员，只翻页，不招募。",
                                  cite if not sent else 1,wait_seconds=min(12, remaining))
        sent.append(dict(step=req["step"],choice=scroll["id"]))
        prev, req = req, reply.get("next") or {"waiting":False}
        extra = _intermediate_pages(prev,scroll,req) if _ticket(req) == key else None
        if extra is None:
            reason = "check_feedback"
            break
        for step, skipped in enumerate(extra, prev["step"] + 1):
            pages.append(dict(step=step, cards=[dict(name=n) for n in skipped], automatic=True))
            seen.add(tuple(skipped))
        if any(name in names for skipped in extra for name in skipped):
            reason = "target_passed"
            break
    return dict(status=reason, submitted=sent, pages=pages, next=req)


def recruit_free_boost(token, name, why, cite, max_pages=4):
    """Commit one named free boost. The live pilot verifies the preview before confirming."""
    start = game_tools.available(0)
    key = _ticket(start)
    if not key or key[0] != "boost_recruit" or start["id"] != token:
        raise ValueError("只接受当前未选中干员的收藏品增益招募页。")
    result = find(token,[name],why,cite,max_pages)
    req = result["next"]
    if result["status"] != "visible" or _ticket(req) != key:
        return result
    p = payload(req)
    card = one([c for c in p["candidates"] if c.get("name") == name])
    pick = one([a for a in req["choices"] if a.get("kind") == "pick_card" and a.get("target") == name])
    if (not card or not pick or pick.get("cost") or pick.get("selected_target") != name
            or card.get("hope",0) != 0 or card.get("promoted") or card.get("lacking_hope")
            or card.get("temp") is not False or card.get("suspect_ocr") or card.get("random_direct")
            or p.get("free_boost",[]).count(name) != 1
            or pick.get("details",{}).get("confirm_free_boost") is not True
            or pick["id"] not in req["tools"].get("game_pick_card",[])
            or (result["submitted"] and any(c.get("temp") or c.get("random_direct") for c in p["candidates"]))):
        result["status"] = "check_offer"
        return result
    reply = game_tools.perform(req["id"],"game_pick_card",pick["id"],
                              why if not result["submitted"] else f"按原决定用本次增益招募{name}，仅限0希望。",
                              cite if not result["submitted"] else 1,wait_seconds=7)
    result["submitted"].append(dict(step=req["step"],choice=pick["id"]))
    result.update(status="submitted",next=reply.get("next") or {"waiting":False})
    return result

"""Facing from the user's own deploy swipe (stdlib only).

User rule (2026-11-13): the direction the user swiped when placing an operator is the FIRST facing source — before
the arrow under its feet, ark's sprite comparison, MAA's model or the route heat.  Only a facing the user confirmed
afterwards (`merge --dirs`) outranks it.

Two witnesses, both read-only:
  ark #51 lines in the recorded `see` / `cards` text (snapshot keys, see grammar.py):
      朝向(用户拖动): 3,5 斩业星熊 → 右 (dx=+168 dy=+15)              -> snap["ark_drag"]   (ark matched swipe -> tile)
      朝向待确认(…): 7,4 斩业星熊 现在的判断=上?(…) → 图 <jpg>        -> snap["ark_face_ask"] (a picture to ask with)
  the touch log ark's arktouch writes for every gesture (~/.arkfast/touch_log/YYYYMMDD.jsonl,
      {"n", "t0", "t1", "x0", "y0", "x1", "y1", "move"}, 1280x720 screen points, wall time); the recorder saves the
      battle's slice as <recording>/touches.jsonl so `summarize` / `merge` can re-read it offline.
A swipe = a card carried from the bar (y0 >= 580) onto the field, then a drag that starts near where it was let go
(<= 120 px, <= 25 s later): its main axis is the facing (>= 40 px, 1.4x longer than across; screen up = map up) —
the same rules as arktouch.drag_dir.

assign(units, snaps, swipes) -> {unit key: result} matches both to the recorded deploys:
  ark readings by tile inside the unit's time on the field (readings of the tile's previous occupant are dropped),
  touch swipes by the card that was lifted (the bar card under the finger) and by time (the recorder's card-left
  read comes 2-7 s after the swipe: run 25 送别仪式).  Agreeing witnesses -> sure; one witness -> sure unless ark
  flagged its own match a guess or the touch match was ambiguous; disagreeing witnesses -> unsure (asked).
"""
import datetime as _dt
import json
import math
import os

from battle_tiles import nearest_tile, tile_centers

TOUCH_DIR = os.environ.get("BATTLEREC_TOUCH_LOG") or os.path.join(os.path.expanduser("~"), ".arkfast", "touch_log")
TAP_MOVE = 25                     # = arktouch.TAP_MOVE: less movement than this is a tap
BAR_Y = 585                       # = arktouch.BAR_Y: the deploy bar
DRAG_MIN, DRAG_RATIO = 40, 1.4    # = arktouch: a direction swipe
DROP_NEAR, DROP_WAIT = 120, 25.0  # = arktouch: it starts this close to the drop, at most this long after
SHORT_MIN = 8                     # a tap-sized move right after a drop: only a hint ("太短")
CARD_DX = 60                      # bar cards are ~119 px apart
MATCH_BEFORE, MATCH_AFTER = 2.0, 12.0   # card-left read time - swipe end, allowed range
SLICE_BEFORE, SLICE_AFTER = 40.0, 3.0   # touches kept around the battle (the first unit is often placed early)
TC_DROP_PX, TC_DROP_S = 3, 3.0         # ark #68 drop point = the touch log's drop (same gesture): px, s (whole seconds)
TC_READ_S = 25.0                        # an ark 朝向(用户拖动) reading of the drop tile this long after the drop is its swipe
DIR_EN = {"右": "right", "下": "down", "左": "left", "上": "up"}
EN_DIR = {v: k for k, v in DIR_EN.items()}


def drag_dir(dx, dy, min_len=DRAG_MIN):
    """上 / 下 / 左 / 右, None when too short or too diagonal (arktouch.drag_dir)."""
    big, small = max(abs(dx), abs(dy)), min(abs(dx), abs(dy))
    if big < min_len or big < DRAG_RATIO * small:
        return None
    if abs(dx) > abs(dy):
        return "右" if dx > 0 else "左"
    return "下" if dy > 0 else "上"


# ------------------------------------------------------------------------------------------------ touch log files
def load_touch_log(t_from, t_to, log_dir=None):
    """gestures with t0 in [t_from, t_to] from the day files (local date) -> sorted list (dedup by n)."""
    log_dir = log_dir or TOUCH_DIR
    out, seen = [], set()
    day = _dt.date.fromtimestamp(t_from - 1)
    last = _dt.date.fromtimestamp(t_to + 1)
    while day <= last:
        p = os.path.join(log_dir, day.strftime("%Y%m%d") + ".jsonl")
        if os.path.isfile(p):
            out.extend(g for g in _read_jsonl(p) if t_from <= g["t0"] <= t_to)
        day += _dt.timedelta(days=1)
    res = []
    for g in sorted(out, key=lambda g: (g["t0"], g.get("n", 0))):
        if g.get("n") in seen:
            continue
        seen.add(g.get("n"))
        res.append(g)
    return res


def _read_jsonl(path):
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    g = json.loads(ln)
                except ValueError:
                    continue
                if all(k in g for k in ("t0", "t1", "x0", "y0", "x1", "y1")):
                    g.setdefault("move", round(math.hypot(g["x1"] - g["x0"], g["y1"] - g["y0"])))
                    out.append(g)
    except OSError:
        pass
    return out


def load_touches(path):
    """<recording>/touches.jsonl -> gestures, or None when the file is not there."""
    if not os.path.isfile(path):
        return None
    return sorted(_read_jsonl(path), key=lambda g: (g["t0"], g.get("n", 0)))


def save_touches(path, gestures):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for g in gestures:
            f.write(json.dumps(g, ensure_ascii=False) + "\n")


def battle_window(snaps, t_start=None, t_end=None):
    """(t_from, t_to) of the touches that belong to this battle: its start (else the first read) - 40 s .. its end
    (else the last read) + 3 s; None without any time."""
    ts = [s["t"] for s in snaps or () if s.get("t") is not None]
    lo = t_start if t_start is not None else (min(ts) if ts else None)
    hi = t_end if t_end is not None else (max(ts) if ts else None)
    if lo is None or hi is None:
        return None
    return lo - SLICE_BEFORE, hi + SLICE_AFTER


# ------------------------------------------------------------------------------------------------ swipes
def swipes(gestures):
    """gestures -> [{t_card, x_card, y_card, t_drop, x, y, t, dx, dy, dir, short, n}] (one per direction swipe after a
    card drop; dir None = too short / too diagonal, `short` = a tap-sized move, its direction only a hint)."""
    out, drop = [], None
    for g in sorted(gestures or [], key=lambda g: (g["t0"], g.get("n", 0))):
        dx, dy = g["x1"] - g["x0"], g["y1"] - g["y0"]
        is_drag = (g.get("move") or 0) >= TAP_MOVE
        if is_drag and g["y0"] >= BAR_Y - 5 and g["y1"] < BAR_Y - 30:
            drop = {"t_card": g["t0"], "x_card": g["x0"], "y_card": g["y0"], "t_drop": g["t1"], "x": g["x1"],
                    "y": g["y1"]}
            continue
        if not drop or not (0 <= g["t0"] - drop["t_drop"] <= DROP_WAIT) or \
                math.hypot(g["x0"] - drop["x"], g["y0"] - drop["y"]) > DROP_NEAR:
            continue
        if is_drag:
            d = drag_dir(dx, dy)
            out.append(dict(drop, t=g["t1"], dx=dx, dy=dy, dir=d, short=False, n=g.get("n")))
            if d:
                drop = None
        elif max(abs(dx), abs(dy)) >= SHORT_MIN:
            out.append(dict(drop, t=g["t1"], dx=dx, dy=dy, dir=None, short=True,
                            hint=drag_dir(dx, dy, min_len=SHORT_MIN), n=g.get("n")))
    return out


def card_at(snaps, sw):
    """the bar card the finger lifted: a raised card (y 647) at the drag's x during the drag (sure), else the card at
    that x in the last bar read before it (`stale`: the bar may not show an earlier card's departure yet)."""
    x, t0, t1 = sw["x_card"], sw["t_card"], sw["t_drop"]
    raised, before = None, None
    for s in snaps:
        if s.get("t") is None or s["t"] < t0 - 10 or s["t"] > t1 + 0.5 or not s.get("bar"):
            continue
        near = [c for c in s["bar"] if c.get("x") is not None and abs(c["x"] - x) <= CARD_DX]
        if not near:
            continue
        c = min(near, key=lambda c: abs(c["x"] - x))
        if c.get("raised") and t0 - 0.3 <= s["t"] <= t1 + 0.5:
            raised = c
        elif s["t"] <= t0:
            before = c
    c = raised or before
    if c is None:
        return None
    return {"name": c.get("name"), "role": c.get("role"), "sure": raised is not None}


# ------------------------------------------------------------------------------------------------ matching
def _ark_readings(units, snaps):
    """per unit key -> {"dir", "dx", "dy", "n", "guess", "first", "alts"} from ark's 朝向(用户拖动) line, and
    per unit key -> the last facing_ask picture of its tile."""
    by_tile = {}
    for u in units:
        by_tile.setdefault(tuple(u["tile"]), []).append(u)
    reads, asks, claimed = {}, {}, set()
    for tile, occ in by_tile.items():
        occ.sort(key=lambda u: u["t_card"])
        prev_keys = set()
        for i, u in enumerate(occ):
            lo = u["t_card"] - 15.0
            if i:
                p = occ[i - 1]
                lo = max(lo, p["t_end"] if p["t_end"] < 1e17 else p["t_card"] + 3.0)
            hi = u["t_end"]
            seen = {}
            for s in snaps:
                t = s.get("t")
                if t is None or t < lo or t >= hi:
                    continue
                for d in s.get("ark_drag") or ():
                    if (d["r"], d["c"]) != tile:
                        continue
                    k = (d["dir"], d["dx"], d["dy"])
                    claimed.add(tile + k)
                    e = seen.setdefault(k, {"n": 0, "first": t, "guess": True})
                    e["n"] += 1
                    e["guess"] = e["guess"] and bool(d.get("guess"))
                for a in s.get("ark_face_ask") or ():
                    if (a["r"], a["c"]) == tile:
                        asks[u["key"]] = a["path"]
            mine = {k: v for k, v in seen.items() if k not in prev_keys}
            prev_keys = set(seen)
            if mine:
                k = max(mine, key=lambda k: mine[k]["first"])        # ark's newest assignment for this tile
                e = mine[k]
                reads[u["key"]] = {"dir": k[0], "dx": k[1], "dy": k[2], "n": e["n"], "guess": e["guess"],
                                   "first": e["first"], "alts": ["%s(dx=%+d dy=%+d)" % x for x in mine if x != k]}
    other = {}                     # readings no recorded unit's time on the field covers (a deploy the tracker missed)
    for s in snaps:
        for d in s.get("ark_drag") or ():
            k = (d["r"], d["c"], d["dir"], d["dx"], d["dy"])
            if k not in claimed:
                other.setdefault(k, (s["t"], d.get("name")))
    return reads, asks, other


def _fit(card, u):
    """how well the lifted card fits a unit: 2 same name (or both summons), 1 same class, 0 unknown, -1 a sure
    mismatch (a stale bar read never excludes)."""
    if not card:
        return 0
    if card.get("role") == "召唤物" or u.get("summon"):
        same = (card.get("role") == "召唤物") == bool(u.get("summon"))
        return 2 if same else (-1 if card["sure"] else 0)
    if card.get("name") and u.get("name"):
        return 2 if card["name"] == u["name"] else (-1 if card["sure"] else 0)
    if card.get("role") and u.get("role"):
        return 1 if card["role"] == u["role"] else (-1 if card["sure"] else 0)
    return 0


def _in_window(sw, u):
    return sw["t"] - MATCH_BEFORE <= u["t_card"] <= sw["t"] + MATCH_AFTER


def _match_touch(units, snaps, sws, reads, other_reads):
    """swipe -> unit.  -> ({unit key: (swipe, sure)}, [unmatched swipes])
      0. a swipe whose dx/dy equal ark's 朝向(用户拖动) reading of a unit IS that unit's swipe (ark computed it from the
         same gesture); one equal to a reading of a tile without a recorded deploy is explained (not reused);
      1-4. the rest, never for units ark already has a reading for: same lifted card name (or summon card), then
         same class, then time only (sure only when nothing else competes), then the unclear swipes (hints)."""
    for sw in sws:
        sw["card"] = card_at(snaps, sw)
    used, taken, res = set(), set(), {}
    for u in units:
        r = reads.get(u["key"])
        if not r:
            continue
        for i, sw in enumerate(sws):
            if i not in used and sw["dx"] == r["dx"] and sw["dy"] == r["dy"] and abs(sw["t"] - u["t_card"]) <= 60:
                used.add(i)
                taken.add(u["key"])
                res[u["key"]] = (sw, True)
                break
    for (dx, dy), t, tile in other_reads:
        for i, sw in enumerate(sws):
            if i not in used and sw["dx"] == dx and sw["dy"] == dy and abs(sw["t"] - t) <= 60:
                used.add(i)
                sw["explained"] = tile
                break
    free = [u for u in units if u["key"] not in reads]
    order = sorted(range(len(sws)), key=lambda i: sws[i]["t"])
    # A drop while holding a card uses the oblique camera. Require an unambiguous
    # swipe and occupant in both directions, even for rapid redeployments on one tile.
    projected = {}
    sole_occupant = set()
    for i in order:
        sw = sws[i]
        if i in used or sw.get("drop_tile") is None:
            continue
        occupants = [u for u in units if u["tile"] == sw["drop_tile"] and _in_window(sw, u)]
        for occupant in occupants:
            projected.setdefault(occupant["key"], []).append(i)
        if len(occupants) == 1:
            sole_occupant.add(i)
    for u in free:
        candidates = projected.get(u["key"], [])
        if len(candidates) == 1 and candidates[0] in sole_occupant:
            i = candidates[0]
            sw = sws[i]
            if _fit(sw["card"], u) < 0:
                continue
            used.add(i)
            taken.add(u["key"])
            res[u["key"]] = (sw, True)
    for min_fit, need_dir in ((2, True), (1, True), (0, True), (0, False)):
        for i in order:
            sw = sws[i]
            if i in used or bool(sw["dir"]) != need_dir:
                continue
            cand = [(_fit(sw["card"], u), u) for u in free if u["key"] not in taken and _in_window(sw, u)]
            ok = [x for x in cand if x[0] >= min_fit]
            if not ok:
                continue
            best = max(f for f, _ in ok)
            u = min((u for f, u in ok if f == best), key=lambda u: abs(u["t_card"] - sw["t"] - 3.0))
            rivals = [j for j in order if j not in used and j != i and sws[j]["dir"] and _in_window(sws[j], u)]
            sure = best == 2 or (len([x for x in cand if x[0] >= 0]) == 1 and not rivals)
            used.add(i)
            taken.add(u["key"])
            res[u["key"]] = (sw, sure and bool(sw["dir"]))
    for i in order:
        # a swipe ark gave to another tile while the lifted card names a unit of this time that has nothing: a hint
        # for that unit's question, never a decision (run 25 败叶 19:39:31: card 斩业星熊, ark said 4,8)
        sw = sws[i]
        if sw.get("explained") and sw["dir"]:
            cand = [u for u in free if u["key"] not in taken and _in_window(sw, u) and _fit(sw["card"], u) == 2]
            if len(cand) == 1:
                taken.add(cand[0]["key"])
                res[cand[0]["key"]] = (sw, False)
    loose = [sws[i] for i in order if i not in used]
    return res, loose


def _tc_near(sw, tc):
    return abs(sw["x"] - tc["x"]) <= TC_DROP_PX and abs(sw["y"] - tc["y"]) <= TC_DROP_PX and \
        abs(sw["t_drop"] - tc["t"]) <= TC_DROP_S


def _token_card_swipes(token_cards, sws, snaps, other):
    """ark #68: each `召唤物卡部署` drop point -> the swipe made after it (touch log, else ark's own
    `朝向(用户拖动, 还没对上场上的单位): 拖卡落点 x,y …` reading of the same point) -> tc["swipe"].  Those swipes are a
    summon / device card's, not a deploy the tracker missed: they leave the pool (-> no `拖动朝向没对上部署` note), and
    an ark `朝向(用户拖动)` tile reading with no recorded deploy that is the same swipe (or the drop tile, same
    direction, around that time) is explained too.  -> (remaining swipes, explained `other` keys)"""
    used, explained = set(), set()
    for tc in token_cards:
        tc.pop("swipe", None)
        i = next((i for i, sw in enumerate(sws) if i not in used and _tc_near(sw, tc)), None)
        if i is not None:
            used.add(i)
            sw = sws[i]
            tc["swipe"] = {"dx": sw["dx"], "dy": sw["dy"], "dir": sw["dir"], "t": sw["t"], "via": "touch",
                           "card": (sw.get("card") or {}).get("name") if sw.get("card") else None}
        else:
            for s in snaps:
                d = next((d for d in s.get("ark_drag_loose") or () if (d["x"], d["y"]) == (tc["x"], tc["y"])), None)
                if d is not None:
                    tc["swipe"] = {"dx": d["dx"], "dy": d["dy"], "dir": d["dir"], "t": s["t"], "via": "ark_drag_loose",
                                   "card": None}
                    break
        sw = tc.get("swipe")
        for k, (t, _nm) in other.items():
            r_, c_, dr, dx, dy = k
            if sw is not None and (dx, dy) == (sw["dx"], sw["dy"]):
                explained.add(k)
            elif tc.get("tile") and abs(r_ - tc["tile"][0]) + abs(c_ - tc["tile"][1]) <= 1 and dr == tc.get("dir") \
                    and -5.0 <= t - tc["t"] <= TC_READ_S:
                explained.add(k)
    return [sw for i, sw in enumerate(sws) if i not in used], explained


def assign(units, snaps, gestures=None, token_cards=None, stage=None):
    """units: [{key, tile, t_card, t_end, name, role, summon}] -> ({key: result}, notes).
    result: {dir (上下左右|None), dir_en, dx, dy, sure, via (ark|touch|ark+touch), detail, conflict, ask, hint}
    token_cards (ark #68, optional): [{key, x, y, t, tile, dir}] the summon / device card drops; each gets
    tc["swipe"] = {dx, dy, dir, t, via, card} when a swipe follows its drop point, and its swipes make no notes."""
    units = [dict(u, tile=tuple(u["tile"]), t_end=u.get("t_end") if u.get("t_end") is not None else 1e18)
             for u in units if u.get("tile") and u.get("t_card") is not None]
    reads, asks, other = _ark_readings(units, snaps)
    sws = swipes(gestures) if gestures else []
    if token_cards:
        for sw in sws:
            sw["card"] = card_at(snaps, sw)
        sws, explained = _token_card_swipes(token_cards, sws, snaps, other)
        other = {k: v for k, v in other.items() if k not in explained}
    centers = tile_centers(stage, side=True) if sws else {}
    for sw in sws:
        if sw["dir"] and centers:
            sw["drop_tile"] = nearest_tile(sw["x"], sw["y"], centers)
    touch, loose = _match_touch(units, snaps, sws, reads,
                                [((k[3], k[4]), v[0], (k[0], k[1])) for k, v in other.items()])
    out, notes = {}, []
    for u in units:
        k = u["key"]
        a, tm = reads.get(k), touch.get(k)
        sw, t_sure = tm if tm else (None, False)
        r = {"dir": None, "dx": None, "dy": None, "sure": False, "via": None, "detail": None, "conflict": None,
             "ask": asks.get(k), "hint": None}
        if a and sw is not None and sw["dir"]:
            r.update(dir=a["dir"], dx=a["dx"], dy=a["dy"], via="ark+touch")
            if a["dir"] == sw["dir"]:
                r["sure"] = not a["guess"]
                if a["guess"]:
                    r["conflict"] = "落点旁边有两个单位, ark 按落点猜的是这一格"
            else:
                r["conflict"] = "ark 对上的拖动是 %s(dx=%+d dy=%+d), 触摸记录按时间对上的是 %s(dx=%+d dy=%+d)" % (
                    a["dir"], a["dx"], a["dy"], sw["dir"], sw["dx"], sw["dy"])
        elif a:
            r.update(dir=a["dir"], dx=a["dx"], dy=a["dy"], via="ark", sure=not a["guess"])
            if a["guess"]:
                r["conflict"] = "落点旁边有两个单位, ark 按落点猜的是这一格"
        elif sw is not None and sw["dir"]:
            r.update(dir=sw["dir"], dx=sw["dx"], dy=sw["dy"], via="touch", sure=t_sure)
            if sw.get("explained"):
                r["conflict"] = ("拿起的卡像是这一个, 但 ark 把这次拖动对到了 %d,%d 上的单位" % tuple(sw["explained"]))
            elif not t_sure:
                r["conflict"] = "触摸记录只能按时间对上 (同一时间还有别的部署), 不确定是这一个"
        elif sw is not None:
            r.update(dx=sw["dx"], dy=sw["dy"], via="touch", hint=sw.get("hint"))
            r["conflict"] = "拖动太短/太斜 (dx=%+d dy=%+d)%s" % (sw["dx"], sw["dy"],
                                                           (", 像是 %s" % sw["hint"]) if sw.get("hint") else "")
        else:
            if r["ask"]:
                out[k] = r
            continue
        if sw and sw.get("drop_tile") == u["tile"] and _in_window(sw, u):
            r["drop_tile"] = list(sw["drop_tile"])
            # A neighbouring unit can confuse ark's association. Require the
            # same swipe, a unique projected tile and a named occupant.
            if (a and a["dir"] == sw["dir"] and sw["dir"] and not a.get("alts")
                    and sum(v["tile"] == u["tile"] and _in_window(sw, v) for v in units) == 1
                    and sum(s.get("drop_tile") == u["tile"] and _in_window(s, u) for s in sws) == 1):
                if a["guess"] and u.get("name") and any(
                        s.get("t") is not None and sw["t"] <= s["t"] <= min(u["t_end"], sw["t"] + MATCH_AFTER)
                        and not (s.get("dragging") or s.get("panel") or s.get("side_view"))
                        and any((v["r"], v["c"]) == u["tile"] and v.get("name") == u["name"]
                                for v in s.get("field") or []) for s in snaps):
                    r.update(sure=True, conflict=None)
        if (sw and r["sure"] and sw["dir"] == r["dir"] and _in_window(sw, u)
                and (not sw.get("drop_tile") or sw["drop_tile"] == u["tile"])):
            r.update(swipe_start=sw["t_card"], swipe_end=sw["t"])
        if r["dir"]:
            r["dir_en"] = DIR_EN[r["dir"]]
            r["detail"] = "拖动 dx=%+d dy=%+d (%s)" % (r["dx"], r["dy"], {"ark": "ark 对上的", "touch": "触摸记录",
                                                                      "ark+touch": "ark+触摸记录"}[r["via"]])
            if a and a.get("alts"):
                r["detail"] += "; ark 也给这一格列过 " + " ".join(a["alts"])
        out[k] = r
    for sw in loose:
        if not sw["dir"]:
            continue                       # an unclear swipe that matched nothing: a cancelled drag, most likely
        c = sw.get("card") or {}
        notes.append({"t": sw["t"], "text": "拖卡落点 %d,%d%s → %s (dx=%+d dy=%+d)" % (
            sw["x"], sw["y"], (" (卡 %s)" % (c.get("name") or "?%s" % (c.get("role") or ""))) if c else "",
            sw["dir"], sw["dx"], sw["dy"])})
    for (r_, c_, dr, dx, dy), (t, nm) in sorted(other.items(), key=lambda kv: kv[1][0]):
        notes.append({"t": t, "text": "ark 拖动朝向 %d,%d %s → %s (dx=%+d dy=%+d), 但那时这一格没有记录到部署" % (
            r_, c_, nm or "?", dr, dx, dy)})
    return out, notes

"""Match recorded button taps to visual skill transitions. All coordinates refer to a 1280×720 battle view."""
import math
import re

from battle_tiles import nearest_tile, tile_centers
from snapshot import selected_panel


def _tap(g):
    keys = ("x0", "y0", "x1", "y1", "t0", "t1")
    return (isinstance(g, dict) and all(isinstance(g.get(k), (int, float)) and math.isfinite(g[k]) for k in keys)
            and 0 <= g["t1"] - g["t0"] <= .6 and (g.get("move") or 0) < 25
            and math.hypot(g["x1"] - g["x0"], g["y1"] - g["y0"]) < 25)


def _button(x, y):
    # Normalized skill-button rectangle calibrated in eval/touch_decode.py against run 7.
    return 740 <= x <= 900 and 320 <= y <= 450


def capture_estimate(snap):
    """OCR delivery can be several seconds later than the source frame."""
    total = re.search(r"(?m)^# total (\d+)ms\s*$", snap.get("raw") or "")
    delay = int(total[1]) if total else snap.get("ms")
    if not isinstance(delay, (float, int)) or not 0 <= delay <= 10000:
        return None
    return snap["t"] - delay / 1000


def review_presses(stage, gestures, snaps):
    """Keep candidates for review, never promote a button press alone to a cast."""
    cameras = [tile_centers(stage, side) for side in (False, True)]
    if not all(cameras):
        return []
    reads = sorted((when, i) for i, s in enumerate(snaps)
                   if (when := capture_estimate(s)) is not None)
    result = []
    for i, (first, key) in enumerate(zip(gestures, gestures[1:]), 1):
        if not (_tap(first) and _tap(key) and first["y1"] < 580
                and 0 <= key["t0"] - first["t1"] <= 4
                and _button(key["x0"], key["y0"]) and _button(key["x1"], key["y1"])
                and math.hypot(first["x1"] - key["x1"], first["y1"] - key["y1"]) >= 35):
            continue
        tiles = [nearest_tile(first["x1"], first["y1"], centers) for centers in cameras]
        if not any(tiles):
            continue
        item = dict(gestures=[i, i+1], normal=tiles[0], side=tiles[1], confirmed=False)
        if stage == "湖中魇" and tiles[0] == (3, 4):
            item.update(device="侦测器", skill="反隐")
        before = [n for t,n in reads if first["t1"] <= t < key["t0"]]
        after = [n for t,n in reads if key["t1"] < t <= key["t1"] + 4]
        item.update(panel_reads=before, after_reads=after)
        result.append(item)
    return result


def match(tr, gestures, centers):
    """Return (event, button gesture) pairs and separately witnessed READY-panel presses without a resolved cast."""
    reads = {s["t"]: s for s in tr.snaps}
    skills = [e for e in tr.events if e["type"] == "skill" and e.get("trigger_mode") not in ("auto", "passive")]
    units = tr.unit_intervals()
    candidates, counts, attempts = [], {}, []
    panels = [(s["t"], selected_panel(s)) for s in tr.snaps if s.get("panel") and s.get("selected")]
    blocked = [s["t"] for s in tr.snaps if s.get("dragging") or s.get("paused") or s.get("drag_card")
               or any(c.get("raised") for c in s.get("bar") or [])]
    for first, button in zip(gestures, gestures[1:]):
        if not (_tap(first) and _tap(button) and 0 <= button["t0"] - first["t1"] <= 1.5
                and first["y1"] < 580 and _button(button["x0"], button["y0"])
                and _button(button["x1"], button["y1"])
                and math.hypot(first["x1"] - button["x1"], first["y1"] - button["y1"]) >= 35):
            continue
        tile = nearest_tile(first["x1"], first["y1"], centers)
        owners = [u for u, pos, _, end, first_seen in units
                  if pos == tile and first_seen <= first["t0"] <= button["t1"] < end]
        if len(owners) != 1 or owners[0]["type"] != "deploy" or not owners[0].get("name"):
            continue
        owner = owners[0]
        t = button["t1"]
        if (tr.battle_end_t is not None and t > tr.battle_end_t) or any(first["t0"] <= b <= t for b in blocked):
            continue
        seen_panels = [p for stamp, p in panels if first["t1"] <= stamp <= button["t0"] and p]
        if any(p.get("kind") != "干员" or p.get("name") != owner["name"] or p.get("trigger_mode") in ("auto", "passive")
               for p in seen_panels):
            continue
        ready = next((p for p in reversed(seen_panels) if p.get("skill_ready") and p.get("trigger_mode") == "manual"), None)
        possible = []
        for e in skills:
            lo, hi = e.get("t_last_ready"), e.get("t_first_notready")
            if (e.get("unit_event") != owner["id"] or lo is None or hi is None
                    or (e.get("trigger_mode") != "manual" and not ready)):
                continue
            # Poll timestamps are at delivery. Only measured OCR latency widens the last-ready boundary.
            delay = min(2.5, max(0, (reads.get(lo, {}).get("ms") or 0) / 1000))
            if lo - delay <= t <= hi and max(t - lo, hi - t) <= 6:
                possible.append(e)
        for event in possible:
            counts[event["id"]] = counts.get(event["id"], 0) + 1
        if len(possible) == 1:
            candidates.append((possible[0], button))
        if ready:
            attempts.append({"operator": owner["name"], "skill": ready.get("skill"), "tile": list(tile),
                             "t": t, "elapsed_s": round(tr.elapsed_at(t), 1)})
    pairs = [(e, b) for e, b in candidates if counts[e["id"]] == 1]
    confirmed = {b["t1"] for _, b in pairs}
    return pairs, [a for a in attempts if a["t"] not in confirmed]


def mark_unwitnessed_casts(events, gestures):
    """A disappearing READY marker alone is not a player's manual skill press."""
    if not gestures:
        return
    button_times = [g["t1"] for g in gestures if _tap(g) and _button(g["x1"], g["y1"])]
    for e in events:
        if e.get("type") != "skill" or e.get("trigger_mode") != "manual":
            continue
        e.pop("unwitnessed_press", None)
        if e.get("manual") is True or e.get("touch_press"):
            continue
        start, end = e.get("t_last_ready"), e.get("t_first_notready")
        if start is None or end is None:
            continue
        if not any(start - 2.5 <= t <= end + 1 for t in button_times):
            e["unwitnessed_press"] = True


def apply(tr, gestures):
    if not gestures or not tr.stage:
        return
    mark_unwitnessed_casts(tr.events, gestures)
    centers = tile_centers(tr.stage)
    if not centers:
        return
    pairs, tr.unconfirmed_skill_presses = match(tr, gestures, centers)
    changed = False
    for event, button in pairs:
        press = {"down": button["t0"], "up": button["t1"], "xy": [button["x1"], button["y1"]]}
        if event.get("touch_press") == press:
            continue
        event.pop("unwitnessed_press", None)
        event.setdefault("visual_time", event["t"])
        event.update(manual=True, touch_press=press, t_prev=button["t0"])
        tr._retime(event, button["t1"])
        tr._fill_hud(event)
        changed = True
    if changed:
        tr._dp_clock()

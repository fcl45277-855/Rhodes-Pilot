"""Read individual part prices, preserving duplicate cards and distinguishing cash from valuation."""
from collections import Counter

from . import types as T


def number(value):
    return type(value) is int and value >= 0


def panel_uses(row):
    """Only the dedicated 剩余N次 label on a visible move row proves remaining uses."""
    name = (row.name or "").strip().strip("“”\"「」")
    spec = T.MOVE_ITEMS.get(name)
    uses = row.uses_left
    if spec and row.xy and row.xy[1] >= 185 and type(uses) is int and 0 < uses <= spec.uses:
        return uses
    return None


def panel_fragment(st, page, stamp, step):
    """Read one view of a split four-copy group in the 1280×720 mover list.

    At the page edge the remaining-use label and its name are 90 px apart.
    Require an exact box receipt plus independently positioned names and counts.
    A fragment alone never supplies a missing charge.
    """
    hud, panel = page.hud, page.payload.move_panel
    receipt = st.flags.get("part_receipt") or {}
    if (not panel or not panel.scrollable or not stamp or not hud or hud.floor != st.floor
            or st.flags.get("parts_partial") is not False or st.flags.get("inv_unsure")
            or any(p.seen_step != stamp for p in st.parts)
            or not receipt.get("verified") or receipt.get("step") != stamp
            or receipt.get("total") != hud.appraisal or not matches(st.parts, hud)
            or st.box_cap != hud.box_cap or st.box_count != hud.box_count
            or [(r["name"], r["value"]) for r in receipt.get("items", [])]
            != [(p.name, p.value) for p in st.parts]):
        return None
    rows = panel.options
    if (len(rows) not in (3, 4) or sum(bool(r.loaded) for r in rows) > 1
            or any(not r.xy or abs(r.xy[0] - 1060) > 5 for r in rows)):
        return None
    names = [T.MOVE_ITEM_ALIASES.get(r.name, r.name) for r in rows]
    walk = names[0] == "徒步跋涉"
    name = names[1] if walk else names[0]
    movers = [T.MOVE_ITEM_ALIASES.get(p.name, p.name) for p in st.parts]
    movers = sorted(n for n in movers if n in T.MOVE_ITEMS)
    if len(movers) != 7 or movers.count(name) != 4:
        return None
    ys = [r.xy[1] for r in rows]
    if any(abs(b - a - 140) > 4 for a, b in zip(ys, ys[1:])):
        return None
    readings = sorted((w.y, w.t, w.low_conf) for w in page.texts if 930 <= w.x <= 980 and w.t.startswith("剩余"))
    labels = sorted((w.y, T.MOVE_ITEM_ALIASES.get(w.t, w.t), w.low_conf)
                    for w in page.texts if 1150 <= w.x <= 1230 and
                    (w.t == "徒步跋涉" or T.MOVE_ITEM_ALIASES.get(w.t, w.t) in T.MOVE_ITEMS))
    if len(labels) != len(rows) or any(low or text != n or abs(y - top - 35) > 5
                                      for (y, text, low), n, top in zip(labels, names, ys)):
        return None
    if walk:
        if len(rows) == 3:
            if (not rows[0].loaded or abs(ys[0] - 275) > 6
                    or not any(w.t == "装载中" and not w.low_conf and 1170 <= w.x <= 1210
                               and abs(w.y - ys[0] - 13) <= 5 for w in page.texts)):
                return None
        elif abs(ys[0] - 149) > 6:
            return None
        names, ys, rows = names[1:], ys[1:], rows[1:]
    if len(rows) in (2, 3) and names == [name] * len(rows):
        layout = "walk" if len(rows) == 2 else "upper"
        if abs(ys[0] - (417 if layout == "walk" else 282)) > 10:
            return None
    elif len(rows) == 4 and rows[0].uses_left is None and not any(r.loaded for r in rows):
        if names[:2] == [name, name] and abs(ys[0] - 194) <= 6:
            layout = "middle"
        elif abs(ys[0] - 204) <= 6 and sorted([name] * 3 + names) == movers:
            layout = "bottom"
        else:
            return None
        rows = rows[1:]
    else:
        return None
    tail = None
    if layout != "bottom":
        if len(readings) != len(rows) + 1:
            return None
        y, text, low = readings.pop()
        if low or abs(y - ys[-1] - 85) > 5 or text not in ("剩余1次", "剩余2次", "剩余3次"):
            return None
        tail = int(text[2])
        if layout != "middle" and tail > T.MOVE_ITEMS[name].uses:
            return None
    uses = [panel_uses(r) for r in rows]
    if (None in uses or len(readings) != len(rows)
            or any(low or text != f"剩余{u}次" or abs(y - r.xy[1] + 55) > 5
                   for (y, text, low), r, u in zip(readings, rows, uses))):
        return None
    return dict(layout=layout, name=name, names=names, ys=ys, uses=uses, unassigned=tail, stamp=stamp, step=step,
                floor=st.floor, movers=movers, count=hud.box_count, cap=hud.box_cap, total=hud.appraisal)


def reconcile(items, count, total):
    """Only one blank on an otherwise complete scan has a unique residual."""
    rows = list(items)
    unknown = [i for i, (_, price) in enumerate(rows) if price is None]
    if (not rows or len(rows) != count or not number(total)
            or any(not n or n in ("?", "？", "未知零件") or (v is not None and not number(v))
                   for n, v in rows)):
        return rows, None, False
    delta = total - sum(v for _, v in rows if v is not None)
    if len(unknown) == 1 and 0 < delta <= total:
        idx = unknown[0]
        rows[idx] = (rows[idx][0], delta)
        return rows, idx, True
    return rows, None, not unknown and delta == 0


def box_receipt(st, items, hud):
    """Check a complete list against prices visible immediately before closing the box."""
    rows, inferred, verified = reconcile(items, hud.box_count, hud.appraisal)
    sources = ["总估价差额推算" if i == inferred else "零件箱" if v is not None else "未读到"
               for i, (_, v) in enumerate(rows)]
    missing = [i for i, (_, v) in enumerate(rows) if v is None]
    if verified or len(missing) < 2 or not number(hud.appraisal) or len(rows) != hud.box_count:
        return rows, sources, verified
    # A discard can separate two swipes. Require the same final inventory,
    # and never match a blank to one of several copies by its slot or order.
    names = Counter(n for n, _ in rows)
    if (st.floor is None or st.floor != hud.floor or st.flags.get("inv_unsure")
            or names != Counter(p.name for p in st.parts) or any(names[rows[i][0]] != 1 for i in missing)):
        return rows, sources, False
    old = {p.name: p for p in st.parts}
    history = {}
    for d in reversed(st.decisions):
        if (d.step != st.step - len(history) or d.outcome != "ok"
                or d.page_kind not in ("parts_box", "part_detail")):
            break
        history[d.step] = d
    if not history or history[st.step].label != "收起零件箱":
        return rows, sources, False
    candidate = rows.copy()
    for i in missing:
        name = rows[i][0]
        p = old[name]
        record = history.get(p.seen_step)
        if not record or record.page_kind != "parts_box" or not number(p.value):
            return rows, sources, False
        # A growing natural may have changed since a previous swipe. Accept it
        # only from the final visible box frame, with no action except Close.
        if p.seen_step != st.step and name not in T.MOVE_ITEMS and not name.startswith(("涂装", "白模")):
            return rows, sources, False
        candidate[i] = (name, p.value)
    if not reconcile(candidate, hud.box_count, hud.appraisal)[2]:
        return rows, sources, False
    for i in missing:
        sources[i] = f"第{old[rows[i][0]].seen_step}步零件箱，已核对总估价"
    return candidate, sources, True


def matches(parts, hud):
    return bool(hud and parts and len(parts) == hud.box_count and number(hud.appraisal)
                and all(number(p.value) for p in parts) and sum(p.value for p in parts) == hud.appraisal)


def scan_key(page, floor):
    hud = page.hud
    return [floor, hud.box_count, hud.appraisal, hud.box_cap] if hud else None


def shop_can_inspect(page):
    """Only a real shop with its unobscured bottom inventory control."""
    h = page.hud
    return bool(page.kind == T.PageKind.SHOP and isinstance(page.payload, T.ShopPage)
                and page.payload.tab in ("buy", "sell") and page.payload.keeper and page.payload.items
                and h and number(h.appraisal) and number(h.box_count) and number(h.box_cap)
                and 0 < h.box_count <= h.box_cap
                and len([w for w in page.texts if w.t == "零件箱" and not w.low_conf
                         and 400 <= w.x <= 840 and 640 < w.y < 700]) == 1)

"""Measure the existing crops across a single confirmed fight in a multitrade run."""
from collections import Counter
import re
from bfpilot import types as T

CITE = "学集裁判08 15:17–15:32 / 实测单战估价"
# Per-copy changes in one move, one victory, and its rewards. A None ceiling uses measured growth.
# Duplicate deterministic crops share the same triggers, while 浪花 rolls independently.
GROWTH = {"恋心草": (6, 6), "霜晶树": (4, 4), "血蕈": (2, 2), "回声玉米": (3, None),
          "生逝": (3, 3), "旅行绒": (1, None), "雾滚草": (1, None), "多生苔藓": (1, None)}
CROPS = (*GROWTH, "恋家果", "浪花")
KEY = "plank_appraisal"


def battle_count(st):
    return int(st.counters.get("battles_done", 0))


def on_page(st, page):
    # An excursion through a merchant, cave, or event cannot be attributed to the selected fight.
    if page.kind in (T.PageKind.SHOP, T.PageKind.EVENT, T.PageKind.SEED_PLANT, T.PageKind.INVESTMENT,
                     T.PageKind.FORWARD_STEP, T.PageKind.ROGUE_MAIN) or (
            page.kind == T.PageKind.TRIVIAL and getattr(page.payload, "kind", None) in
            (T.TrivialKind.FLOOR_TITLE, T.TrivialKind.RUN_SUMMARY)):
        st.flags.pop(KEY + "_before", None)
        st.flags.pop(KEY + "_attempt", None)


def request(page, ctx, dest=None):
    from bfpilot import policy_loot as loot
    st = ctx.state
    if st.floor not in (3, 4) or not loot.is_multitrade(ctx) or page.payload.selected or page.payload.move_panel:
        return None
    count = battle_count(st)
    mem = st.floors.get(str(st.floor))
    here = list(mem.player_cell) if mem and mem.player_cell is not None else None
    if here is None:
        return None
    before = st.flags.get(KEY + "_before") or {}
    if dest is None:
        if (not before.get("entered") or before.get("floor") != st.floor or count != before.get("battle", -2) + 1
                or before.get("dest") != here or not st.battles or st.battles[-1].get("success") is not True):
            return None
        dest, side = here, "after"
    else:
        if not any(p.name == "板藤" for p in st.parts) and not st.flags.get("parts_partial"):
            return None
        dest, side = list(dest), "before"
    tag = [st.floor, count, here, dest, side]
    if st.flags.get(KEY + "_attempt") == tag:
        return None
    action = next((a for a in page.actions if a.kind == T.ActKind.OPEN_BOX), None)
    if not action:
        labels = [t for t in page.texts if t.t == "零件箱" and t.y >= 600]
        if len(labels) != 1:
            return None
        t = labels[0]
        action = T.Action(T.ActKind.OPEN_BOX, "核对本场零件估价", target="零件箱", xy=(t.x, t.y),
                          script="tap 零件箱; wait 收起 4", guards=["零件箱"], meta={"ocr_xy": (t.x, t.y)})
    memo = {"flags." + KEY + "_attempt": tag}
    if side == "before":
        memo["flags." + KEY + "_before"] = None
    data = {"side": side, "floor": st.floor, "battle": count, "dest": dest, "pages": []}
    return loot.act(action, "读本场战斗前后的逐件估价，核算留下自然物的收益", [CITE], memo=memo,
                    pending=T.Pending("plank_box", data=data, ttl=8), expect=T.Expect(kinds=[T.PageKind.PARTS_BOX]))


BASE = {"恋心草": 4, "霜晶树": 6, "回声玉米": 4, "生逝": 1, "板藤": 8, "多生苔藓": 1,
        "雾滚草": 2, "枯苔藓球": 2, "旅行绒": 1, "恋家果": 32, "浪花": 3, "血蕈": 2}


def card_prices(slot, texts, total):
    # On a grown card OCR often joins the crossed-out base and green current price (4 + 46 -> 446).
    x, y = slot.xy
    prices = {slot.value} if isinstance(slot.value, int) and 0 <= slot.value <= total else set()
    if x + 250 < 1280:
        badges = sorted((t for t in texts if x + 245 <= t.x <= x + 328 and y-128 <= t.y <= y-90),
                        key=lambda t: t.x)
        for text in [t.t.strip() for t in badges[-1:]]:
            if not re.fullmatch(r"[0-9]+(?:\s+[0-9]+)?", text):
                continue
            word = text.split()[-1]
            if int(word) <= total:
                prices.add(int(word))
            base = str(BASE.get(slot.name, ""))
            suffix = word[len(base):]
            if base and word.startswith(base) and suffix and not suffix.startswith("0") and int(suffix) <= total:
                prices.add(int(suffix))
    return sorted(prices)


def columns(box, texts, total):
    """A swipe overlaps whole columns. Preserve each card, including differently priced copies."""
    out = []
    for slot in sorted(box.slots, key=lambda s: s.xy[0]):
        x, y = slot.xy
        if not slot.name or slot.name in ("?", "？", "未知零件") or x <= 0 or y <= 0:
            return []
        if not out or x - out[-1][0] > 90:
            out.append((x, []))
        out[-1][1].append((y, slot.name, card_prices(slot, texts, total)))
    return [[[name, val] for _, name, val in sorted(rows)] for _, rows in out]


def assemble(pages, size, total):
    """Require one reconstruction agreeing with BOTH HUD count and displayed total."""
    if not pages or not size or total is None or any(not p for p in pages):
        return None
    states = {()}
    for page in pages:
        cols = tuple(tuple((name, tuple(values)) for name, values in col) for col in page)
        joined = set()
        for prev in states:
            for overlap in range(min(len(prev), len(cols)) + 1):
                merged = list(prev[:len(prev)-overlap])
                for a, b in zip(prev[len(prev)-overlap:], cols):
                    if len(a) != len(b) or any(x[0] != y[0] for x, y in zip(a, b)):
                        break
                    col = tuple((name, tuple(sorted(set(av) & set(bv))) if av and bv else av or bv)
                                for (name, av), (_, bv) in zip(a, b))
                    if any(av and bv and not cv for (_, av), (_, bv), (_, cv) in zip(a, b, col)):
                        break
                    merged.append(col)
                else:
                    candidate = tuple(merged) + cols[overlap:]
                    if sum(map(len, candidate)) <= size and all(len(c) == 3 for c in candidate[:-1]):
                        joined.add(candidate)
        if len(joined) > 128:
            return None
        states = joined
    solutions = set()
    for seq in states:
        if sum(map(len, seq)) != size:
            continue
        partial = [(0, ())]
        for name, prices in (item for col in seq for item in col):
            partial = [(s+v, rows+((name, v),)) for s, rows in partial for v in prices if s+v <= total]
            if len(partial) > 1024:
                return None
        solutions.update(rows for s, rows in partial if s == total)
    return next(iter(solutions)) if len(solutions) == 1 else None


def displayed_total(page):
    labels = [t for t in page.texts if t.t == "总估价" and t.x < 320 and 420 < t.y < 610]
    if len(labels) != 1:
        return None
    label = labels[0]
    values = [int(t.t) for t in page.texts if t.t.isascii() and t.t.isdigit()
              and abs(t.x-label.x) < 95 and 8 < t.y-label.y < 80]
    return values[0] if len(values) == 1 else None


def box_decision(page, ctx, pending):
    from bfpilot import policy_loot as loot
    box = page.payload
    data = dict(pending.data)
    pages = list(data["pages"])
    total = displayed_total(page)
    col = columns(box, page.texts, total) if total is not None else []
    stable = (ctx.state.floor == data["floor"] and battle_count(ctx.state) == data["battle"]
              and box.count and box.cap and 0 < box.count <= box.cap and not box.must_discard and col
              and total is not None and data.get("total", total) == total and data.get("size", box.count) == box.count)
    items = None
    if stable:
        repeated = bool(pages and col == pages[-1])
        if not repeated:
            pages.append(col)
        items = assemble(pages, box.count, total)
        if items is None and box.more_right and not repeated and len(pages) < (box.count + 2) // 3 + 2:
            data.update(pages=pages, size=box.count, total=total)
            return loot.act(loot.swipe_action("box_next_column", "慢拖查看相邻一列"), "核对零件箱逐件估价", [CITE],
                            pending=T.Pending("plank_box", data=data, ttl=8))
    if box.must_discard or (box.count is not None and box.cap is not None and box.count > box.cap):
        return None   # ordinary overload policy takes over
    close = loot._close_box(page, box)
    if not close:
        return loot.stop("零件箱没有可核验的收起按钮", "无法收起零件箱", [CITE], clear_pending=True)
    memo = {}
    why = "本次零件读数不完整，跳过该样本"
    if items is not None:
        memo["plank_box_read"] = dict(floor=data["floor"], battle=data["battle"], dest=data["dest"],
                                      side=data["side"], items=list(items), total=total, cap=box.cap)
        why = f"逐件读到 {len(items)} 件，合计与面板 {total} 相符"
    return loot.act(close, why, [CITE], memo=memo, clear_pending=True, expect=T.Expect(gone=["收起"]))


def crop_values(items):
    return {name: sorted(v for n, v in items if n == name) for name in CROPS}


def measured(before, after):
    """Only existing battle/recruit/movement crops. Newly acquired parts and the plank never count."""
    a, b = crop_values(before), crop_values(after)
    if any(len(a[n]) != len(b[n]) for n in CROPS):
        return None
    gains = {}
    for name in CROPS:
        changes = [y-x for x, y in zip(a[name], b[name])]
        if name == "浪花":
            gains[name] = min(0, sum(changes))  # charge a loss; random upside cannot justify the next sale
            continue
        if name == "恋家果":
            if any(delta > 0 or delta < -2 for delta in changes):
                return None
            gains[name] = sum(changes)
            continue
        unit, ceiling = GROWTH[name]
        diffs = set(changes)
        if len(diffs) > 1:
            return None
        d = next(iter(diffs), 0)
        if d < 0 or d % unit or (ceiling is not None and d > ceiling):
            return None
        gains[name] = (d - (1 if d and name == "生逝" else 0)) * len(a[name])
    return gains


def remember(st, data):
    key = KEY + "_before"
    if data["floor"] != st.floor or data["battle"] != battle_count(st):
        return
    if data["side"] == "before":
        st.flags[key] = data
        return
    prev = st.flags.pop(key, None)
    if (not prev or not prev.get("entered") or prev["floor"] != data["floor"] or prev["dest"] != data["dest"]
            or prev["battle"] + 1 != data["battle"] or not st.battles or st.battles[-1].get("success") is not True):
        return
    old, new = prev["items"], data["items"]
    gains = measured(old, new)
    if gains is None or any(sum(n == "板藤" for n, _ in items) != 1 for items in (old, new)):
        return
    plank_delta = next(v for n,v in new if n == "板藤") - next(v for n,v in old if n == "板藤")
    if plank_delta < 0 or plank_delta % 4:
        return
    sample = {"plank_gain": plank_delta, "battle": data["battle"], "floor": st.floor, "stage": st.battles[-1].get("stage"),
              "gains": gains, "net": sum(gains.values()), "stock": {n: len(v) for n, v in crop_values(new).items()},
              "before": crop_values(old), "after": crop_values(new)}
    st.flags[KEY + "_samples"] = (list(st.flags.get(KEY + "_samples") or []) + [sample])[-2:]


def sale_reason(ctx, shop, floor, visit):
    from bfpilot import policy_loot as loot
    st = ctx.state
    if (not loot.is_multitrade(ctx) or floor != 4 or shop.kind != "strange" or st.flags.get("parts_partial")
            or st.box_count != len(st.parts) or (visit or {}).get("fund_mode") == "user"):
        return ""
    stock = Counter(p.name for p in st.parts)
    if stock["板藤"] != 1 or st.box_cap is None or not 0 <= st.box_cap - st.box_count <= 1:
        return ""
    samples = st.flags.get(KEY + "_samples") or []
    n = battle_count(st)
    if len(samples) != 2 or [s["battle"] for s in samples] != [n-1, n]:
        return ""
    if not all(s["floor"] in (3, 4) and s["net"] >= 39 and s["net"] > s.get("plank_gain", float("inf"))
               and s["stock"] == {k: stock[k] for k in CROPS}
               for s in samples):
        return ""
    return f"最近两场原有自然物净增 {samples[0]['net']}、{samples[1]['net']}，包余 {st.box_cap-st.box_count} 格；卖最后一株板藤给其他自然物腾位"

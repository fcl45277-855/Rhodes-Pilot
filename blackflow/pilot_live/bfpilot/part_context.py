"""Unranked facts for the host Agent. No planner, candidate pruning or execution.

Current actions are the authority for immediate travel. On a reward or shop
screen, a complete prior board may still describe the geometry, but clicking
a node (or opening its details) is not evidence of entering it.
"""
from collections import defaultdict

from . import route, types as T
from .inventory_context import _key

K = T.NodeKind
_HIDDEN = {K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS}
_NOT_NAMED = {K.UNREAD, K.UNSEEN, K.BOSS_UNSEEN, K.EXIT_UNSEEN, K.PLAYER, K.EMPTY, K.CLEARING}
_SHOPS = (K.STRANGE_SHOP, K.SECRET_SHOP)
# Conditions keyed by the existing rc_scrap descriptions. The complete
# effects and the observed per-copy fields are in state.parts/state.offers.
_LANDING = {
    "涂装佩洛": K.WISH.value, "涂装阿戈尔": K.LOSS_GAIN.value,
    "洛伦茨之眼": K.LOOKOUT.value, "涂装坎诺特": K.SAFE_CORNER.value,
    "白模狗":"非作战", "白模鱼":"任意", "白模鸟":"作战类", "涂装黎博利":"作战类",
}
_RELATED = {
    "种子": K.SECRET_SHOP.value, "血蕈":"作战类", "霜晶树":"作战类", "恋心草":"作战类",
    "笼控器": K.ENCOUNTER.value, "薄葬草": K.LOSS_GAIN.value,
    "血橙":"非作战", "无缘果":"行商", "白模坎诺特":"行商", "雾滚草":"待揭示",
}
_CONDITION = {
    "白模坎诺特":"单件自然物卖价至少50，估价需复核", "雾滚草":"实际揭开后",
    "霜晶树":"完美作战才涨价，漏怪会损坏", "种荚":"进入下一区域", "恋心草":"战后涨价，漏怪加扣生命",
    "恋家果":"移动贬值", "生逝":"每次移动扣锭", "旅行绒":"移动距离", "浪花":"移动随机变价",
    "回声玉米":"招募", "多生苔藓":"获得时另占三格，后续获得零件涨价",
    "板藤":"获得零件", "光彩松露":"出售", "枯苔藓球":"出售或交换",
}
_ONCE = {"白模狗", "白模鱼", "白模鸟", "洛伦茨之眼", "白模坎诺特"}
_PAGES = {T.PageKind.SHOP, T.PageKind.SHOP_CONFIRM, T.PageKind.LOOT, T.PageKind.LOOT_PICK,
          T.PageKind.PARTS_BOX, T.PageKind.PART_DETAIL}


def _entry(st, board, rows):
    """Require one logged GO plus its specific visited cell. No remembered AP."""
    m = st.floors.get(str(st.floor))
    hop = st.flags.get("_last_go") or {}
    origin = tuple(board.get("player") or ())
    c = tuple(hop.get("cell") or ())
    step = hop.get("step")
    if (not m or not board.get("template") or board["template"] != m.template
            or not board.get("run_id") or not isinstance(board.get("step"),int)
            or type(step) is not int or not board["step"] < step <= st.step
            or hop.get("floor") != st.floor or hop.get("purpose") != "visit"
            or hop.get("was_visited") or c == origin or c not in rows
            or tuple(m.player_cell or ()) not in (origin, c) or c not in m.visited_order):
        return None
    dest = m.nodes.get(T.cell_key(c))
    if (not dest or not dest.visited or dest.visited_step != step or dest.pending_downgrade
            or dest.kind.value != hop.get("kind") or rows[c]["kind"] != hop.get("kind")):
        return None
    moves = [d for d in st.decisions if d.page_kind=="map" and d.step>=board["step"]
             and d.label.startswith(("步行前往 ", "加工品前往 "))]
    mode = hop.get("mode")
    if (len(moves)!=1 or moves[0].step!=step or moves[0].outcome!="ok"
            or (mode!="walk" and mode not in T.MOVE_ITEMS)
            or moves[0].label.startswith("步行前往 ") != (mode=="walk")):
        return None
    name = moves[0].label.split(" ",1)[1].split(" (",1)[0]
    if not name or name not in {rows[c].get("label"), (rows[c].get("detail") or {}).get("name")}:
        return None
    return c


def _possible(forecast):
    """Possible types, not actions, AP or independent probabilities."""
    result = {}
    if forecast.get("status") not in ("estimate", "structural"):
        return result
    for row in forecast.get("cells", ()):
        if row.get("unknown"):
            continue
        names = [row["hint"]] if row.get("hint") else (row.get("weights") or row.get("possible") or ())
        result[tuple(row["cell"])] = {T.node_kind(name) for name in names if name}
    return result


def _group(kind, group):
    if group == "行商":
        return kind in _SHOPS
    if group in ("作战类", "非作战"):
        return T.KIND_INFO[kind].group == ("BATTLES" if group == "作战类" else "EVENTS")
    return kind.value == group


def _inventory(inventory, choices):
    held, offers, ids = defaultdict(list), defaultdict(list), defaultdict(list)
    for i, p in enumerate(inventory.get("parts", ()), 1):
        name = _key(p.get("canonical") or p.get("name"))
        if name:
            held[name].append(i)
    for i,p in enumerate(inventory.get("offers", ()), 1):
        if p.get("operation") == "sell" or p.get("kind") != "part":
            continue
        name = _key(p.get("canonical") or p.get("name"))
        if name:
            offers[name].append(i)
    for option in choices:
        if option.get("kind") in ("select_node", "go") or not isinstance(option.get("target"), str):
            continue
        name = _key(option["target"])
        if name in held or name in offers:
            ids[name].append(option.get("id"))
    return held, offers, ids


def facts(st, page, board, inventory, choices, *, live):
    """Match whole-floor opportunities with all copies in this decision."""
    if not live and page.kind == T.PageKind.MAP:
        # A confirmation panel for a selected node is not a new landing.
        return None
    if not live and page.kind not in _PAGES and not any(
            c.get("kind") in ("exchange_give","exchange_preview","discard","discard_select")
            or c.get("target") in T.MOVE_ITEMS for c in choices if isinstance(c.get("target"), str)):
        return None
    held, offers, ids = _inventory(inventory, choices)
    names = sorted(set(held) | set(offers))
    if not names:
        return None
    if (not board or board.get("floor") != st.floor or board.get("run_id") != st.run_id
            or getattr(page.hud,"floor",None) not in (None,st.floor)
            or not board.get("coverage",{}).get("complete") or board.get("issues")):
        return {"basis":"unknown", "note":"本局同层地图不完整，不能据此推算落点。"}
    rows = {tuple(n["cell"]):n for n in board.get("nodes",())}
    start = tuple(board.get("player") or ())
    if start not in rows or len(rows)!=len(board.get("nodes",())):
        return {"basis":"unknown","note":"地图坐标未核准。"}
    last = st.flags.get("_last_go") or {}
    if (not live and last.get("purpose") == "exit" and last.get("floor") == st.floor
            and type(last.get("step")) is int and type(board.get("step")) is int
            and board["step"] < last["step"] <= st.step):
        # Reward screens can precede the floor change in the HUD.
        return {"basis":"exit", "note":"已向本层出口移动，旧图的落点不能作为下一层收益。仅列加工品能否跨区，复核剩余次数。",
                "carry":{n:T.MOVE_ITEMS[n].carry for n in names if n in T.MOVE_ITEMS}}
    origin = start if live else _entry(st,board,rows)
    result = dict(basis="current" if live else "last_entry" if origin else "previous",
                  origin=list(origin) if origin else None, map_step=board.get("step"),
                  ap=board.get("ap") if live else getattr(page.hud,"ap",None))
    note = ("只按本轮可选移动核对落点。" if live else
            "按上次入场格和旧图试算单跳范围，未扣步、封路、预留和余次。须回图复核。" if origin else
            "入场格未核准，只列旧图的联动条件。")
    result["note"] = note + " held 和 offers 分别是库存、展示物品的序号，从1数。备选互斥，未清点、已触发或预测效果都不计入实得。"
    avoid = {c for c,n in rows.items() if n.get("visited") or n.get("forbidden") or n.get("impassable")
             or n.get("badge") == "兽头" or n.get("gated") or (n.get("shop") or {}).get("done")}
    avoid.update(tuple(c) for c in board["coverage"].get("missing_details",()))
    if not live:
        fm = st.floors.get(str(st.floor))
        if fm and board.get("template") == fm.template:
            avoid.update(tuple(c) for c in fm.visited_order)
    nodes = {c:T.node_kind(n["kind"]) for c,n in rows.items() if c not in avoid and c != origin}
    named = {c:k for c,k in nodes.items() if k not in _NOT_NAMED | _HIDDEN}
    masked = {c for c,k in nodes.items() if k in _HIDDEN}
    possible = _possible(board.get("forecast") or {})
    groups = {}
    items = {}
    for name in names:
        f = {}
        if name in held:
            f["held"] = held[name]
            if name in T.MOVE_ITEMS:
                f["remaining"] = [inventory["parts"][i-1].get("uses_left") for i in held[name]]
        if name in offers:
            f["offers"] = offers[name]
        if name in ids:
            f["actions"] = ids[name]
        if name in _CONDITION:
            f["when"] = _CONDITION[name]
        if name in _ONCE:
            f["once"] = True
        if name in _LANDING:
            f["by_item"] = _LANDING[name]
        elif name in _RELATED:
            f["related"] = _RELATED[name]
        group = f.get("by_item") or f.get("related")
        if group and group not in groups and group!="任意":
            known = [list(c) for c,k in sorted(named.items()) if _group(k,group)]
            hidden = [list(c) for c in sorted(masked) if group=="待揭示"
                      or any(_group(k,group) for k in possible.get(c,()))
                      or group in ("作战类","非作战") and _group(nodes[c],group)]
            groups[group] = {"seen": known}
            if hidden:
                groups[group]["if_revealed"] = hidden
        items[name] = f
    result["items"] = items
    if groups:
        result["links"] = groups
    if "白模坎诺特" in items:
        items["白模坎诺特"]["sale_quotes_50"] = [
            i for i,p in enumerate(inventory.get("parts",()),1)
            if p.get("category")=="自然物" and type(p.get("sale_quote")) is int and p["sale_quote"]>=50
        ]
    if origin is None:
        return result
    # Geometry for acquisitions/losses is intentionally separate from a
    # live menu. A range match alone never authorizes an operation.
    movers = {n:T.MOVE_ITEMS[n] for n in names if n in T.MOVE_ITEMS}
    for name, count in (("涂装阿戈尔",2),("涂装佩洛",1)):
        # Conditional yield only. Unchosen rewards and shelves are not owned.
        if name in items:
            items[name]["per_copy_on_item_entry"] = count
    if not movers:
        return result
    reaches = defaultdict(set)
    baseline = set()
    usable = set()
    if live:
        for c in choices:
            terms = c.get("terms") or {}
            if c.get("kind")!="select_node" or not terms.get("dst"):
                continue
            dest = tuple(terms["dst"])
            if dest not in named and dest not in masked:
                continue
            mode = terms.get("mode")
            reaches[mode].add(dest)
            usable.add(mode)
    else:
        for name,spec in movers.items():
            if spec.pattern == "random":
                continue
            if any(type(u:=inventory["parts"][i-1].get("uses_left")) is int and 0 < u <= spec.uses
                   for i in held.get(name,())):
                usable.add(name)
            for c,k in nodes.items():
                if (c in named or c in masked) and not rows[c].get("no_item_into") and (
                        route.in_item_range(spec,origin,c) and T.item_can_target(spec,k)):
                    reaches[name].add(c)
        if board.get("movement",{}).get("walk_allowed",True):
            for a,b in board.get("edges",()):
                if origin not in (tuple(a),tuple(b)):
                    continue
                c = tuple(b) if tuple(a)==origin else tuple(a)
                if (c in named or c in masked) and not rows[c].get("item_only_into"):
                    reaches["walk"].add(c)
                    usable.add("walk")
    for name in usable:
        baseline.update(reaches[name])
    item_cells = set().union(*(reaches[n] for n in usable if n != "walk"))
    for group,ref in groups.items():
        if group in _LANDING.values():
            ref["with_item"] = [c for c in ref["seen"] if tuple(c) in item_cells]
    counts = inventory.get("counts",{}).get("parts") or {}
    def unknown_uses(p):
        name = _key(p.get("canonical") or p.get("name"))
        spec = T.MOVE_ITEMS.get(name)
        if not (spec or p.get("initial_uses") or p.get("category")=="加工品"):
            return False
        u = p.get("uses_left")
        return not spec or type(u) is not int or not 0 <= u <= spec.uses
    uncertain = (counts.get("gap") != 0 or st.flags.get("parts_partial") or st.flags.get("inv_unsure")
                 or board.get("excluded_movers") or board.get("partial_movers")
                 or any(unknown_uses(p) for p in inventory.get("parts",())))
    # A walk to 失与得 earns no paint bonus, and a free jump may save
    # AP even where a paid jump could already reach the same destination.
    no_ap = set().union(*(reaches[n] for n in usable
                          if n in movers and movers[n].ap_cost == 0))
    linked = {c for c,k in named.items() if any(
        _group(k,_LANDING[n]) for n in ("涂装阿戈尔","涂装佩洛") if n in held)}
    for name,spec in movers.items():
        f = items[name]
        if name in offers:
            f["if_fresh"] = spec.uses
        if spec.pattern=="random":
            f["random"] = True
            f["carry"] = spec.carry
            f["unrevealed_secrets"] = sum(k == K.UNKNOWN_SECRET for k in nodes.values())
            f["risk"] = "未知诡秘数仅供评估重复拿取。落点随机，有提前离层风险，不能指定坐标或计为保底。"
            continue
        if not live:
            f["base_ap"] = spec.ap_cost
            f["carry"] = spec.carry
            f["range"] = [list(c) for c in sorted(reaches[name])]
        if name in usable and not uncertain:
            others = set().union(*(reaches[n] for n in usable if n != name))
            one = reaches[name]-others
            if one:
                f["only_mode"] = [list(c) for c in sorted(one)]
        if name in offers and not live and not uncertain:
            more = reaches[name] - baseline
            if more:
                f["extra_if_acquired"] = [list(c) for c in sorted(more)]
            if not spec.ap_cost and (saved := (reaches[name] & baseline) - no_ap):
                f["new_base_zero_ap"] = [list(c) for c in sorted(saved)]
            if first := (reaches[name] & linked) - item_cells:
                f["new_paint_entry"] = [list(c) for c in sorted(first)]
        if spec.converts:
            f["converts"] = "不期而遇转诡意行商"
        if "ALL" not in spec.targets:
            candidates = [list(c) for c in sorted(masked) if c not in reaches[name] and not rows[c].get("no_item_into")
                          and route.in_item_range(spec,origin,c) and not T.item_can_target(spec,nodes[c])
                          and any(T.item_can_target(spec,k) for k in possible.get(c,()))]
            if candidates:
                f["if_revealed"] = candidates
    result["note"] += (" with_item 是已有加工品的匹配格。only_mode 只比较通往未访内容的一跳方式，丢掉最后一件才失去该方式。"
                       "if_revealed 要揭示后才核实。")
    if any("new_base_zero_ap" in f or "new_paint_entry" in f for f in items.values()):
        result["note"] += (" new_base_zero_ap 是新增基础零费走法，另查修正。new_paint_entry 是已有涂装新增的加工品入口。"
                           "只在实际用加工品进入对应格后按每份计，步行为零。")
    if uncertain:
        result["stock_uncertain"] = True
    return result

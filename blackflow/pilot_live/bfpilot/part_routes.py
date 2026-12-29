"""Map evidence for inventory decisions. Never generates an executable move."""
from collections import Counter
from . import route, types as T


def compare(st, board, inventory, choices):
    if not board or board.get("run_id") != st.run_id or board.get("floor") != st.floor:
        return {"unknown": "没有本局同层地图"}
    plan = st.flags.get("plan_ahead") or {}
    legs = plan.get("legs") or []
    if (not board.get("coverage", {}).get("complete") or not legs
            or plan.get("floor") != st.floor or plan.get("step") != board.get("step")
            or plan.get("origin") != board.get("player")):
        return {"unknown": "地图尚未核全或路线已变，保留关键移动件"}
    rows = {tuple(n["cell"]): n for n in board["nodes"]}
    if any(tuple(l["cell"]) not in rows for l in legs):
        return {"unknown": "路线已偏离地图"}
    # Shop and event HUDs commonly hide AP. The cached map is from BEFORE
    # entering this node. A selected node alone does not prove movement.
    moves = [d for d in st.decisions if d.step >= plan["step"] and d.outcome == "ok"
             and d.page_kind == "map" and d.label.startswith(("加工品前往 ", "步行前往 "))]
    origin = tuple(legs[0]["cell"])
    if (len(moves) != 1 or moves[0].label.split(" ", 1)[1].split(" (")[0] != rows[origin]["label"]
            or rows[origin]["label"] in ("○", "★我") or not isinstance(board.get("ap"), int)):
        return {"unknown": "无法核准入场格，不沿用上一格的位置和行动力"}
    nodes = {c: T.GNode(c, T.node_kind(n["kind"]), n["label"], visited=n.get("visited",False),
                        passable=n.get("passable", False), badge=n.get("badge")) for c,n in rows.items()}
    adj = {c:set() for c in rows}
    for a,b in board["edges"]:
        a,b = tuple(a),tuple(b)
        adj[a].add(b)
        adj[b].add(a)
    graph = T.FloorGraph(nodes,adj,origin,T.Anchor(origin),
                         [(tuple(a),tuple(b)) for a,b in board.get("doors",[])])
    blocked = {c for c,n in rows.items() if n.get("forbidden") or n.get("impassable")}
    risk = {c for c,n in rows.items() if n.get("utopia") or n.get("badge") == "兽头"}
    suffix = legs[1:]
    need = Counter(l["via"] for l in suffix if l["via"] != "walk")
    copies = {}
    for i,p in enumerate(inventory["parts"],1):
        name = p.get("canonical") or p["name"]
        copies.setdefault(name,[]).append([i, p.get("uses_left")])
    offered = {}
    for choice in choices:
        name = (choice.get("selected_target") or choice.get("target") or "").strip()
        name = T.MOVE_ITEM_ALIASES.get(name,name)
        if name in T.MOVE_ITEMS:
            offered.setdefault(name,[]).append(choice["id"])
    specs = {k:v for k,v in T.MOVE_ITEMS.items() if k in copies or k in offered or k in need}
    items = {}
    for name,spec in specs.items():
        group = copies.get(name,[])
        known = sum(u for _,u in group if type(u) is int and 0 < u <= spec.uses)
        targets = set(route.item_targets(graph,origin,spec)) - blocked
        items[name] = dict(copies=group, choices=offered.get(name,[]), planned=need[name],
                           known_uses=known, base_ap=spec.ap_cost, random=spec.pattern=="random",
                           direct=[list(c) for c in sorted(targets) if not nodes[c].visited
                                   and nodes[c].kind != T.NodeKind.EMPTY],
                           short_if_removed=[i for i,u in group if need[name] and
                                             (u is None or known-u < need[name])])
    steps = []
    src = origin
    for leg in suffix:
        dst = tuple(leg["cell"])
        walk = route.walk_paths(graph,src,blocked,lookout_refund=board["movement"].get("lookout_refund",True)).get(dst)
        modes = {}
        if dst not in blocked:
            for name,spec in specs.items():
                if dst in route.item_targets(graph,src,spec):
                    modes[name] = spec.ap_cost
        steps.append(dict(src=list(src),dst=list(dst),label=rows[dst]["label"],via=leg["via"],
                          planned_ap=leg["ap"], walk_ap=walk[0] if walk else None,
                          walk_risk=[list(c) for c in walk[1] if c in risk] if walk else [],
                          item_base_ap=modes))
        src = dst
    ap = board["ap"] - legs[0]["ap"]
    comparison = _exit_options(graph, board, rows, items, ap, blocked | risk, plan.get("reserve_ap",0))
    return dict(origin=list(origin), ap_after_entry=ap, branch_check=comparison,
                planned_reserve=plan.get("reserve_ap"), risk=list(map(list,sorted(risk))),
                steps=steps,items=items,
                scope="旧图入场推算，当前HUD优先。仅比较几何和基础耗费，替代件按实际余次、被动、禁区、跨层预留复核。")


def _exit_options(graph, board, rows, items, ap, avoid, reserve):
    """Compare a detour then exit with one more/fewer copy. Geometry only."""
    exits = {tuple(c) for c in board.get("exits",[])} - avoid
    if not exits or ap <= 0:
        return None
    avoid = avoid | {c for c,n in rows.items() if n.get("gated")}
    targets = {c for c,n in graph.nodes.items() if not n.visited and c != graph.player
               and n.kind != T.NodeKind.EMPTY and c not in exits and c not in avoid}
    modes = {}
    for src in targets | {graph.player}:
        paths = route.walk_paths(graph,src,avoid,lookout_refund=False)
        for dst in exits | (targets if src == graph.player else set()):
            if dst in avoid:
                continue
            options = modes[src,dst] = []
            if (dst in paths and board["movement"].get("walk_allowed", True)
                    and not (rows[dst].get("exit_goal") or {}).get("require_item_entry")
                    and not set(paths[dst][1]) & avoid):
                options.append(("walk",paths[dst][0]))
            for name in items:
                spec = T.MOVE_ITEMS[name]
                if route.in_item_range(spec,src,dst) and T.item_can_target(spec,graph.nodes[dst].kind):
                    options.append((name,spec.ap_cost))

    def reachable(stock):
        result = set()
        for c in targets:
            for first, cost in modes[graph.player,c]:
                if (first != "walk" and not stock[first]) or ap-cost < 1:
                    continue
                for dst in exits:
                    if any(ap-cost-price >= (reserve or 0)
                           and (last=="walk" or stock[last] > int(first==last))
                           for last,price in modes.get((c,dst),())):
                        result.add(c)
                        break
                if c in result:
                    break
        return result

    stock = Counter({k:v["known_uses"] for k,v in items.items()})
    baseline = reachable(stock)
    for name,item in items.items():
        # A new copy is hypothetical. Never put its design capacity into state.
        if item["choices"]:
            other = stock.copy()
            other[name] += T.MOVE_ITEMS[name].uses
            item["gain_if_fresh"] = sorted(reachable(other)-baseline)
        lost = {}
        for i,u in item["copies"]:
            if type(u) is int and 0 < u <= T.MOVE_ITEMS[name].uses:
                other = stock.copy()
                other[name] -= u
                lost[str(i)] = sorted(baseline-reachable(other))
        item["loss_by_copy"] = lost
    return dict(reachable=sorted(baseline),
                scope="单个额外节点后直接出层，各分支互斥。避开已知实托邦和兽头，按基础费用不计返还，未扣跨层留件。新增按满次试算，未知次数不算。")

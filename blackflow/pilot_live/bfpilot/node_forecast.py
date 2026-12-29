"""Read-only estimates for the host agent. A prediction can never create a move.

All cells are (column, row). Only observation counts and verified cells enter
the model. Current AP, item reach and action ids belong to the execution graph.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from functools import lru_cache

from .node_observations import MAPS, OBSERVED, RANGES
from .types import NodeKind as K

HIDDEN = {K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS}
FIGHTS = {K.BATTLE, K.EMERGENCY, K.SETTLEMENT}
SHOPS = {K.STRANGE_SHOP, K.SECRET_SHOP}
NO_RESIDENT = SHOPS | {K.NARROW, K.DEAD_END, K.PATH_EXIT, K.SETTLEMENT}
HINT = "只作相对比较。按出生点生成距离和同层余量计权，非实测开出率。走路扣步仍看原连线，未揭不计入保底。"

# 凉笙づ BV1zVse6ZE4Z at 11:03 / 15:06 / 15:38. Relative to the entrance.
# (origin, green shops, danger ends, event/wish only, possible path exits).
FIRST = {
    "floor-1-vertical-fork": ((2, 1), {(-1, -1), (2, 0)}, {(-2, 1), (2, -1)},
                              {(1, 1)}, {(-2, 0), (-1, 1), (1, -1)}),
    "floor-1-horizontal-fork": ((0, 1), {(3, 0)}, {(4, -1), (4, 1)},
                                {(2, 0)}, {(1, -1), (1, 1), (3, -1), (3, 1)}),
    "floor-1-single-exit": ((1, 1), {(2, 0)}, {(3, 0)}, {(1, -1), (1, 1)}, set()),
}


def distances(graph, start):
    steps = {start: 0}
    queue = deque([start])
    while queue:
        cell = queue.popleft()
        for neighbor in graph[cell]:
            if neighbor not in steps:
                steps[neighbor] = steps[cell] + 1
                queue.append(neighbor)
    return steps


def generation_steps(graph, start, ends):
    """The distance table connects *neighbors* of the same 险路尽头.

    No boss, optional 小径, movement item or passage adds an edge here.
    Never mutate the original graph or use this distance for AP.
    """
    model = {c: set(links) for c, links in graph.items()}
    for end in ends:
        for neighbor in graph[end]:
            model[neighbor].update(graph[end] - {neighbor})
    return distances(model, start)


def _normalize(row):
    mass = sum(row.values())
    return {kind: n/mass for kind, n in row.items()}


def _marginals(weights, limits):
    """Sum compatible assignments, using one forward and one backward sweep.

    State is the remaining capacity per type in mixed radix. One transition
    consumes one slot. The branch weight accounts for the fraction of that
    type's slots still free. A capped state space bounds large-map latency.
    """
    counts = Counter(k for row in weights for k in row)
    places, size, approximate = {}, 1, False
    for k, n in sorted(limits.items(), key=lambda kv: (kv[1], -counts[kv[0]], kv[0])):
        if n < 1 or counts[k] < 2:
            continue
        if size*(n+1) > 512:
            approximate = True
            continue
        places[k] = (size, n+1)
        size *= n+1
    rows = [_normalize(row) for row in weights]
    if not places:
        return rows, approximate
    transitions = [[(kind,p,*places.get(kind,(0,0))) for kind,p in row.items()] for row in rows]

    def branches(i, state):
        for kind, prob, stride, radix in transitions[i]:
            if not stride:
                yield kind, prob, state
            elif free := (state // stride) % radix:
                yield kind, prob * free / (radix-1), state-stride

    @lru_cache(None)
    def tail(i, state):
        if i == len(rows):
            return 1.0
        return sum(p * tail(i+1, rest) for _,p,rest in branches(i, state))

    initial = size-1
    if not tail(0, initial):
        tail.cache_clear()
        return None, approximate
    result, frontier = [], {initial: 1.0}
    for i in range(len(rows)):
        following, mass = defaultdict(float), defaultdict(float)
        for state, prefix in frontier.items():
            for kind, p, rest in branches(i, state):
                suffix = tail(i+1, rest)
                if suffix:
                    following[rest] += prefix*p
                    mass[kind] += prefix*p*suffix
        result.append(_normalize(mass))
        frontier = following
    tail.cache_clear()
    return result, approximate


def _vision(nodes, graph, hidden, player, lookout_radius):
    """Reveal opportunities on *completion* at a landing, not promises of loot."""
    out = []
    for c, node in sorted(nodes.items()):
        if c == player or node.get("forbidden") or node.get("impassable"):
            continue
        near = graph[c] & hidden
        via = set()
        for neighbor in graph[c]:
            if nodes[neighbor]["kind"] in (K.CLEARING, K.EMPTY):
                via.update(graph[neighbor] & hidden)
        via -= near | {c}
        at_lookout = node["kind"] == K.LOOKOUT and not node.get("visited")
        wide = set()
        if at_lookout and lookout_radius and node.get("badge") != "兽头":
            wide = {p for p in hidden if abs(c[0]-p[0])+abs(c[1]-p[1]) <= lookout_radius} - near - via
        if near or via or wide:
            out.append({"cell": list(c), **{name: [list(d) for d in sorted(cells)]
                        for name, cells in (("adjacent", near), ("via_empty", via), ("lookout", wide)) if cells}})
    return out


@lru_cache(maxsize=6)
def _rates(cohort):
    return {k: sum(h)/MAPS[cohort] for k,h in OBSERVED[cohort].items()}


def _remaining(floor, cohort, limits, seen):
    # Ranges are soft observations, not generation guarantees. Reports from
    # two versions sometimes disagree. Never narrow them to the older tables.
    left, factors = {}, {}
    for kind, rate in _rates(cohort).items():
        bound = RANGES[kind][floor-1]
        other = limits.get(kind)
        if isinstance(other,int):
            bound = max(bound,other)
        if bound <= rate or seen[kind] > bound:
            continue
        left[kind] = bound - seen[kind]
        # A binomial slot model divides the observed per-distance counts by
        # mean vacant capacity. Without this correction, conditioning on "at
        # most one" would penalize e.g. a common, still unseen yellow shop.
        factors[kind] = left[kind] / (bound-rate)
    return left, factors


def _settlement_sites(nodes, graph, start, residents, recalled):
    """Opening positions only. Moving residents are *not* a radius constraint."""
    possible = set()
    for c, node in nodes.items():
        if node["kind"] != K.UNKNOWN_OMINOUS or c in residents:
            continue
        around = {p for p, d in distances(graph, c).items() if 0 < d <= 5}
        if not residents <= around:
            continue
        if len(residents) <= 2 and not recalled:
            empties = {p for p in around if p != start and nodes[p]["kind"] in (K.EMPTY, K.CLEARING)}
            if len(empties) != len(residents):
                continue
        possible.add(c)
    return possible


def _basis(board, nodes, start, terminals):
    floor = board.get("floor")
    if floor not in range(1, 6):
        return "该层没有对应距离样本"
    if (board.get("issues") or not board.get("coverage", {}).get("complete")
            or not board["coverage"].get("topology_verified")):
        return "本层尚未核对完整"
    anchor = board.get("anchor") or {}
    template = board.get("template") or ""
    if (board.get("template_fit") != "吻合" or anchor.get("method") != "template"
            or anchor.get("confidence") != 1 or not template.startswith(f"floor-{floor}-")):
        return "版型或坐标没有核准"
    if start not in nodes or start in terminals:
        return "出生点未知或矛盾"
    if len(terminals) not in {1:{1,2}, 2:{2}, 3:{1}, 4:{3}, 5:{1}}[floor] or not terminals <= nodes.keys():
        return "版型尽头或恶敌未核准"
    if floor == 1:
        layout = FIRST.get(template)
        if not layout or start != layout[0] or terminals != {(start[0]+x, start[1]+y) for x,y in layout[2]}:
            return "一层固定位置未核准"
    if nodes[start]["kind"] not in (K.PLAYER, K.EMPTY, K.CLEARING):
        return "出生点与当前图标冲突"
    return None

def _fixed_first(template, start, c):
    _, shops, _, event, paths = FIRST[template]
    rel = c[0]-start[0], c[1]-start[1]
    if rel in shops:
        return K.STRANGE_SHOP.value, None
    allowed = {K.ENCOUNTER, K.WISH}
    if rel not in event:
        allowed.add(K.SECRET_SHOP)
    if rel in paths:
        allowed.add(K.PATH_EXIT)
    return None, allowed


def _seen(nodes, skipped):
    result = Counter()
    for c, n in nodes.items():
        if c in skipped:
            continue
        name = n["kind"]
        if name in (K.PLAYER, K.EMPTY) and n.get("visited"):
            name = n.get("visited_as") or n.get("memory_label") or name
        if name not in HIDDEN and name not in (K.PLAYER,K.EMPTY,K.CLEARING):
            result[name] += 1
    return result


def _scouting_cases(overlay, nodes, seen, floor):
    """BV1VA8a6xE93 07:35 and 17:57. Separate opportunity from observation."""
    if floor not in (1, 2) or overlay.get("limit_conflict"):
        return
    candidates = {}
    for row in overlay["cells"]:
        c = tuple(row["cell"])
        if nodes[c]["kind"] != K.UNKNOWN_SECRET or row.get("hint"):
            continue
        if "weights" not in row:
            return  # An unaccounted question mark invalidates the comparison.
        candidates[c] = set(row["weights"])
    if not candidates:
        return
    if floor == 1:
        # The older guide assumes at most one of each. Newer observations
        # allow repeats. Keep both interpretations and never prune a move.
        from itertools import permutations
        classes = {K.WISH, K.ENCOUNTER, K.SECRET_SHOP, K.PATH_EXIT}
        if len(candidates) <= 4 and all(seen[k] <= 1 for k in classes):
            remaining = {k for k in classes if not seen[k]}
            options = [kinds for kinds in permutations(sorted(remaining), len(candidates))
                       if all(k in bucket for k, bucket in zip(kinds,candidates.values()))]
            if options:
                floor_min = min(sum(k in (K.SECRET_SHOP,K.PATH_EXIT) for k in kinds) for kinds in options)
                reduced = []
                for (cell, bucket), group in zip(candidates.items(), zip(*options)):
                    if set(group) != bucket:
                        reduced.append(dict(cell=list(cell), possible=sorted(set(group))))
                if reduced or floor_min:
                    overlay["if_one_each"] = {
                        "min_yellow_or_path":floor_min, "narrowed":reduced,
                        "note":"仅按旧版非固定诡秘四类各至多一个试算。新版上限有分歧，保留原候选，揭开后重算。"}
    if seen[K.SECRET_SHOP] or overlay.get("shops_visible"):
        return
    cells = {c for c,bucket in candidates.items() if K.SECRET_SHOP in bucket}
    if not cells:
        return
    # Compare the union of the reveals. Never promise a merchant.
    probes = []
    for view in overlay["reveal_on_completion"]:
        c = tuple(view["cell"])
        if nodes[c].get("visited") or nodes[c].get("gated"):
            continue
        covered = cells & {tuple(v) for kind in ("adjacent","via_empty","lookout")
                           for v in view.get(kind,())}
        if covered:
            probes.append({"cell":list(c),"reveals":[list(q) for q in sorted(covered)]})
    overlay["yellow_search"] = {
        "cells":[list(c) for c in sorted(cells)], "on_completion":probes,
        "note":"候选仅供比较。分步合并视野去重，落点本身另计。可能没有黄店。看清后再核对直达件与余次。",
    }


def forecast(board, *, start, terminals, limits, difficulty=None, recalled=False, trail=(),
             shops_revealed=False, lookout_radius=None, opening_sites=None):
    """Build a separate, JSON-ready overlay. Missing evidence never grants authority."""
    nodes = {tuple(n["cell"]): n for n in board["nodes"]}
    hidden = {c for c,n in nodes.items() if n["kind"] in HIDDEN and not n.get("visited")}
    if not hidden:
        return {}
    abstain = lambda reason: dict(status="unknown", reason=reason)
    start = tuple(start) if start else None
    terminals = {tuple(c) for c in terminals}
    reason = _basis(board, nodes, start, terminals)
    if reason:
        return abstain(reason)
    floor, name = board["floor"], board["template"]
    ends = terminals if floor in (1,2,4) else set()
    graph = {c: set() for c in nodes}
    for a, b in board["edges"]:
        a,b = tuple(a),tuple(b)
        if a not in graph or b not in graph or abs(a[0]-b[0])+abs(a[1]-b[1]) != 1:
            return abstain("连线未核准")
        graph[a].add(b)
        graph[b].add(a)
    dist = generation_steps(graph, start, ends)
    islands = {tuple(c) for area in board.get("islands", ()) for c in area}
    if set(dist) != nodes.keys() - islands or not terminals <= dist.keys():
        return abstain("主图与独立区域未核准")

    # Never merge a recollection with a regular floor, never carry a sample
    # to an island. Raw kinds and player-centered walks remain on board.
    recalled = floor == 4 and recalled
    population = "4R" if recalled else floor
    data = OBSERVED[population]
    seen = _seen(nodes, islands)
    available, factors = _remaining(floor, population, limits, seen)
    player = tuple(board["player"])
    residents = {tuple(c) for c in board.get("residents", ())}
    occupied = residents | {c for c in graph if f"{c[0]},{c[1]}" in trail}
    opening = player == start and not board.get("visited_order") and not any(
        n.get("visited") for c,n in nodes.items() if c != start)
    if opening and K.SETTLEMENT in data and not seen[K.SETTLEMENT]:
        opening_sites = _settlement_sites(nodes,graph,start,residents,recalled)
    elif opening_sites is not None:
        opening_sites = {tuple(c) for c in opening_sites}
    overlay = dict(status="estimate", note=HINT, start=list(start), cohort=population, maps=MAPS[population],
                   cells=[], reveal_on_completion=_vision(nodes,graph,hidden,player,lookout_radius))
    if opening_sites is not None:
        overlay["opening_settlement_sites"] = [list(c) for c in sorted(opening_sites)]
    if shops_revealed:
        overlay["shops_visible"] = "鸭力板"
    potential = defaultdict(list)
    utopia = board.get("utopia") or {}
    sources = {tuple(d) for d in utopia.get("source_cells", ())} if utopia.get("active") else set()
    for c in sorted(hidden):
        row = {"cell":list(c)}
        overlay["cells"].append(row)
        if c in islands:
            row["unknown"] = "独立区域"
            continue
        d = dist[c]
        row["d"] = d
        ominous = nodes[c]["kind"] == K.UNKNOWN_OMINOUS
        if c in terminals:
            if ominous != (floor in (3,5)) or c in occupied:
                row["unknown"] = "出口标记冲突"
            else:
                row.update(hint=K.BOSS.value if ominous else K.DEAD_END.value, basis="版型终点")
            continue
        if c in sources and "沃土" not in (utopia.get("kind") or ""):
            if ominous and utopia.get("kind"):
                row.update(hint=K.EMERGENCY.value, basis="理想源标记")
            else:
                row["unknown"] = "理想源待核实"
            continue
        allowed = None
        if floor == 1:
            fixed, allowed = _fixed_first(name, start, c)
            if fixed:
                if shops_revealed or c in occupied or ominous:
                    row["unknown"] = "绿店版型与已见信息冲突"
                else:
                    row.update(hint=fixed, basis="一层固定店位")
                continue
        if c in occupied:
            row["resident_trace"] = True
        weights = {}
        for kind, hist in data.items():
            if (kind in FIGHTS) != ominous:
                continue
            if not ominous and allowed is not None and kind not in allowed:
                continue
            if c in occupied and kind in NO_RESIDENT or shops_revealed and kind in SHOPS:
                continue
            if kind == K.SETTLEMENT and difficulty is not None and difficulty < 4:
                continue
            if d >= len(hist) or hist[d] == 0:
                continue
            weights[kind] = hist[d]
        if not weights:
            row["unknown"] = "该距离暂无相符样本"
            continue
        row["support"] = sum(weights.values())
        # This is a noisy field observation, not a rule about current walkers.
        if K.SETTLEMENT in weights and opening_sites is not None:
            weights[K.SETTLEMENT] *= (4 if c in opening_sites else 0.1)
            row["opening_match"] = c in opening_sites
        potential[ominous].append((row,weights))

    for group in potential.values():
        raw = [weights for row,weights in group]
        adjusted = [{k: n*factors.get(k,1) for k,n in weights.items() if available.get(k,1)}
                    for weights in raw]
        joint, approx = _marginals(adjusted, available) if all(adjusted) else (None,False)
        if joint is None:
            overlay["limit_conflict"] = "已见信息与历史上限不相容，退回单格距离参考"
            joint = [_normalize(row) for row in raw]
        elif approx:
            overlay["approximate"] = "候选较多，部分可重复类型只按已见余量计权"
        for (row,_), odds in zip(group, joint):
            row["weights"] = {kind: float(f"{v:.3g}") for kind,v in
                              sorted(odds.items(),key=lambda a: (-a[1],a[0]))}
    _scouting_cases(overlay, nodes, seen, floor)
    if available:
        overlay["remaining_limits"] = {k:n for k,n in sorted(available.items()) if k in data}
    return overlay


def structural(board, ending):
    """No frequency model for special locations. Never borrow a main-floor prior."""
    floor = board["floor"]
    if (board.get("issues") or not board.get("coverage", {}).get("complete")
            or not board["coverage"].get("topology_verified")):
        return {"status":"unknown","reason":"本层尚未核对完整"}
    nodes = {tuple(n["cell"]): n for n in board["nodes"]}
    graph = {c:set() for c in nodes}
    for a,b in board["edges"]:
        a,b = tuple(a),tuple(b)
        graph[a].add(b)
        graph[b].add(a)
    kind = (board.get("utopia") or {}).get("kind")
    fixed = floor == 6 and ending == "III"
    cave = floor == 7 and board.get("template_fit") == "吻合"
    if not (fixed or cave) or (cave and kind == "全知者盲区"):
        return {"status":"unknown","reason":"特殊区域没有可靠距离样本，移动后重新识别"}
    bosses = {c for c,n in nodes.items() if n["kind"] == K.BOSS}
    hidden = {c for c,n in nodes.items() if n["kind"] in HIDDEN and not n.get("visited")}
    rows = []
    for c in sorted(hidden):
        row = {"cell":list(c)}
        rows.append(row)
        fight = nodes[c]["kind"] == K.UNKNOWN_OMINOUS
        if fixed and len(bosses) == 1 and graph[c] & bosses:
            row.update(basis="三结局六层恶敌相邻", possible=["作战"] if fight else ["不期而遇","诡意行商","命运所指"])
        elif cave and fight and kind in ("迪斯科狂热","巨人摇篮","已知浩劫"):
            row.update(basis="战斗黑潭", possible=["作战","紧急作战"])
        elif cave and not fight and kind == "换心联结":
            row.update(basis="交换黑潭", possible=["失与得","得偿所愿"])
        elif cave and not fight and kind == "消耗螺旋":
            row.update(basis="狭路黑潭", possible=["狭路相逢","应急助力"])
        else:
            row["unknown"] = "缺少对应版型证据"
    return dict(status="structural",note="仅列攻略提到的可能类型，未排序、不穷尽，须重读。",
                cells=rows,reveal_on_completion=_vision(nodes,graph,hidden,tuple(board["player"]),None))


def live(board, ctx, mem, view, anchor):
    """Attach to verified snapshots only. A previous floor cannot supply map evidence."""
    from . import types as T, policy_nodes as policy, route

    st = ctx.state
    floor = st.floor
    if floor in (6,7):
        return structural(board,st.target_ending)
    start = view.template_start
    recorded = mem.start_cell if mem and mem.template == view.template else None
    if start and recorded and tuple(start) != tuple(recorded):
        return dict(status="unknown",reason="出生点记录与版型不符")
    start = start or recorded
    terminals = {route.cell_of(anchor, e.rel) for e in view.exits
                 if e.kind in (K.DEAD_END, K.BOSS)}
    recalled = st.flags.get("recollection_consumed")
    previous = st.flags.get("llm_last_map") or {}
    sites = None
    if (previous.get("run_id") == st.run_id and previous.get("floor") == floor
            and previous.get("template") == view.template and previous.get("step",0) < ctx.step
            and mem and previous.get("step",0) >= mem.entered_step):
        sites = previous.get("forecast",{}).get("opening_settlement_sites")
    limits = {}
    table = policy.pe.pd_get(ctx.pd, "node_steps.counts", {}) or {}
    for kind, info in T.KIND_INFO.items():
        entry = table.get(info.policy_key)
        span = entry.get(str(floor)) if isinstance(entry,dict) else None
        if isinstance(span,(list,tuple)) and len(span)==2:
            limits[kind.value] = span[1]
    radius = policy.lookout_radius(ctx)
    return forecast(board, start=start, terminals=terminals, limits=limits,
                    difficulty=st.difficulty, recalled=isinstance(recalled,dict) and recalled.get("floor")==4,
                    trail=st.flags.get(f"resident_trail_f{floor}") or (),
                    shops_revealed=policy.pe.holds(st,"鸭力板"),
                    lookout_radius=radius[1] if radius else None, opening_sites=sites)

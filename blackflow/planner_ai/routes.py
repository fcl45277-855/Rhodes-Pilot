"""planner_ai/routes.py - enemy route model (offline, read-only).  See ROUTES.md.

routes_for_stage(con, stage_row, blocked=()) -> list of route groups:
  {"id": "R1", "from": [r,c], "to": [r,c], "motion": "WALK"|"FLY", "path": [[r,c], ...], "turns": "6,1→3,1→…",
   "length": tiles, "enemies": [{"name","lvl","n","t_first","t_last","speed"}], "count": n,
   "first_spawn": s, "first_arrival_base": s, "eta": {"r,c": first arrival s}, "has_elite": bool, "has_boss": bool}
plus merges (tiles on 2+ routes) and chokes (tiles most enemies pass, nearest the blue base first).

Paths: game checkpoints (MOVE / APPEAR_AT_POS / WAIT_*), joined by the shortest walk on the stage's walkable tiles
(diagonal steps only where the route allows them and both side tiles are walkable, as in the game). Flying routes
go straight.  Arrival times are ESTIMATES: spawn time + waits + path length / (move_speed × TILES_PER_SPEED).
`blocked` tiles (boxes) are removed from the walk graph to recompute paths when a feature sits on the road.
"""
from __future__ import annotations

import heapq
import json
import math
from collections import defaultdict

TILES_PER_SPEED = 0.6       # tiles per second for move_speed 1.0 (approximate; calibrate from recordings)
SQ2 = math.sqrt(2)


def _grid(con, level_key: str) -> dict:
    g = {}
    for r in con.execute("SELECT row,col,tile_key,passable_mask,height_type FROM st_tiles WHERE level_key=?",
                         (level_key,)):
        g[(r["row"], r["col"])] = dict(r)
    return g


def _walkable(t: dict | None) -> bool:
    return bool(t) and t.get("passable_mask") == "ALL" and t.get("height_type") == "LOWLAND"


def shortest(grid: dict, a: tuple, b: tuple, diagonal: bool, blocked: set = frozenset()) -> list:
    """Dijkstra on walkable tiles; returns [a, ..., b] (a straight line if b is unreachable)."""
    if a == b:
        return [a]

    def ok(p):
        return p not in blocked and (_walkable(grid.get(p)) or p in (a, b))
    dist, prev = {a: 0.0}, {}
    pq = [(0.0, a)]
    steps = [(1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0)]
    if diagonal:
        steps += [(1, 1, SQ2), (1, -1, SQ2), (-1, 1, SQ2), (-1, -1, SQ2)]
    while pq:
        d, p = heapq.heappop(pq)
        if p == b:
            break
        if d > dist.get(p, 1e9):
            continue
        for dr, dc, w in steps:
            q = (p[0] + dr, p[1] + dc)
            if not ok(q):
                continue
            if dr and dc and not (ok((p[0] + dr, p[1])) and ok((p[0], p[1] + dc))):
                continue                                         # no corner cutting
            nd = d + w
            if nd < dist.get(q, 1e9):
                dist[q], prev[q] = nd, p
                heapq.heappush(pq, (nd, q))
    if b not in prev:
        return straight(a, b)
    out = [b]
    while out[-1] != a:
        out.append(prev[out[-1]])
    return out[::-1]


def straight(a: tuple, b: tuple) -> list:
    n = max(abs(b[0] - a[0]), abs(b[1] - a[1]), 1)
    out = []
    for i in range(n + 1):
        p = (round(a[0] + (b[0] - a[0]) * i / n), round(a[1] + (b[1] - a[1]) * i / n))
        if not out or out[-1] != p:
            out.append(p)
    return out


def _seg_len(path: list) -> float:
    return sum(SQ2 if (p[0] != q[0] and p[1] != q[1]) else 1.0 for p, q in zip(path, path[1:]))


def expand_route(grid: dict, route: dict, blocked: set = frozenset()) -> tuple[list, dict]:
    """-> (tile path, {tile: (distance from start, accumulated wait seconds)})."""
    start = (route["start_row"], route["start_col"])
    end = (route["end_row"], route["end_col"])
    fly = route["motion_mode"] == "FLY"
    diag = bool(route.get("allow_diagonal"))
    pts = [("move", start)]
    for cp in json.loads(route.get("checkpoints_json") or "[]"):
        t = cp.get("type")
        pos = cp.get("position") or {}
        if t == "MOVE":
            pts.append(("move", (pos.get("row"), pos.get("col"))))
        elif t == "APPEAR_AT_POS":
            pts.append(("jump", (pos.get("row"), pos.get("col"))))
        elif t in ("WAIT_FOR_SECONDS", "WAIT_CURRENT_FRAGMENT_TIME"):
            pts.append(("wait", float(cp.get("time") or 0)))
    pts.append(("move", end))
    path, meta = [start], {start: (0.0, 0.0)}
    cur, d, waited = start, 0.0, 0.0
    for kind, v in pts[1:]:
        if kind == "wait":
            waited += v
            continue
        if kind == "jump":
            cur = v
            path.append(v)
            meta.setdefault(v, (d, waited))
            continue
        seg = straight(cur, v) if fly else shortest(grid, cur, v, diag, blocked)
        for p, q in zip(seg, seg[1:]):
            d += SQ2 if (p[0] != q[0] and p[1] != q[1]) else 1.0
            path.append(q)
            meta.setdefault(q, (d, waited))
        cur = v
    return path, meta


def turns(path: list, max_len: int = 200) -> str:
    if not path:
        return ""
    keep = [path[0]]
    for i in range(1, len(path) - 1):
        a, b, c = path[i - 1], path[i], path[i + 1]
        if (b[0] - a[0], b[1] - a[1]) != (c[0] - b[0], c[1] - b[1]):
            keep.append(b)
    if len(path) > 1:
        keep.append(path[-1])
    txt = "→".join(f"{r},{c}" for r, c in keep)
    return txt if len(txt) <= max_len else txt[:max_len // 2] + " … " + txt[-max_len // 2:]


def routes_for_stage(con, st: dict, blocked=(), limit: int = 12) -> dict:
    sc = "four_star" if st.get("difficulty") == "FOUR_STAR" else "normal"
    lk = st["level_key"]
    grid = _grid(con, lk)
    blocked = {tuple(b) for b in blocked}
    speeds = {r["enemy_name"]: (r["move_speed"], r["enemy_level"]) for r in con.execute(
        "SELECT enemy_name,move_speed,enemy_level FROM v_stage_enemies WHERE stage_id=?", (st["stage_id"],))}
    rmap = {(r["route_set"], r["route_index"]): dict(r) for r in con.execute(
        "SELECT * FROM st_routes WHERE level_key=?", (lk,))}
    groups: dict = {}
    cache: dict = {}
    for s in con.execute(
            f"SELECT route_set,route_index,enemy_name,enemy_level,count,t_abs_{sc} AS t,t_last_{sc} AS tl,"
            f"pick_prob_{sc} AS p,hidden_group FROM st_spawns WHERE level_key=? AND action_type='SPAWN' "
            f"AND active_{sc}=1 AND source='wave' AND enemy_name IS NOT NULL", (lk,)):
        rt = rmap.get((s["route_set"], s["route_index"]))
        if not rt or rt.get("is_null"):
            continue
        prob = s["p"] if s["p"] is not None else 1.0
        if s["hidden_group"] or s["t"] is None:
            continue                                     # hidden groups: not counted on the route
        rk = (s["route_set"], s["route_index"])
        if rk not in cache:
            cache[rk] = expand_route(grid, rt, blocked)
        path, meta = cache[rk]
        # loops that visit the same tiles in another order are one route for planning
        key = (rt["motion_mode"], path[0], path[-1], frozenset(path))
        g = groups.get(key)
        if g is None:
            g = groups[key] = {"motion": "FLY" if rt["motion_mode"] == "FLY" else "WALK", "path": path,
                               "eta": {}, "enemies": {}}
        elif len(path) < len(g["path"]):
            g["path"] = path
        speed = (speeds.get(s["enemy_name"]) or (1.0, None))[0] or 0.0
        v = max(speed, 0.05) * TILES_PER_SPEED
        for tile, (d, w) in meta.items():
            a = round(s["t"] + w + d / v, 1)
            if tile not in g["eta"] or a < g["eta"][tile]:
                g["eta"][tile] = a
        e = g["enemies"].setdefault(s["enemy_name"], {"n": 0, "t_first": None, "t_last": None})
        e["n"] = round(e["n"] + (s["count"] or 0) * prob, 2)      # expected count (random groups weighted)
        if prob < 1:
            e["random"] = True
        e["lvl"], e["speed"] = s["enemy_level"], speed
        tl = s["tl"] if s["tl"] is not None else s["t"]
        e["t_first"] = s["t"] if e["t_first"] is None else min(e["t_first"], s["t"])
        e["t_last"] = tl if e["t_last"] is None else max(e["t_last"], tl)
    out = []
    for g in groups.values():
        ens = sorted([dict(name=k, **v) for k, v in g["enemies"].items() if v["n"] >= 0.05],
                     key=lambda e: -e["n"])[:12]
        if not ens:
            continue
        path, eta = g["path"], g["eta"]
        out.append({"motion": g["motion"], "from": list(path[0]), "to": list(path[-1]),
                    "path": [list(p) for p in path], "turns": turns(path), "length": round(_seg_len(path), 1),
                    "enemies": sorted(ens, key=lambda e: e["t_first"]),
                    "count": round(sum(e["n"] for e in ens), 1),
                    "first_spawn": min(e["t_first"] for e in ens),
                    "first_arrival_base": eta.get(path[-1]),
                    "has_elite": any(e.get("lvl") == "ELITE" for e in ens),
                    "has_boss": any(e.get("lvl") == "BOSS" for e in ens),
                    "eta": {f"{r},{c}": t for (r, c), t in eta.items()}})
    out.sort(key=lambda r: (-r["count"], r["first_spawn"]))
    out = out[:limit]
    for i, r in enumerate(out, 1):
        r["id"] = f"R{i}"
    # merges and chokes
    on = defaultdict(set)
    weight = defaultdict(float)
    for r in out:
        for p in r["path"]:
            on[tuple(p)].add(r["id"])
        for p in {tuple(p) for p in r["path"]}:
            weight[p] += r["count"]
    total = sum(r["count"] for r in out) or 1
    merges = sorted([[list(p), sorted(ids)] for p, ids in on.items() if len(ids) >= 2],
                    key=lambda x: -weight[tuple(x[0])])[:15]
    bases = [tuple(r["to"]) for r in out]

    def base_dist(p):
        return min((abs(p[0] - b[0]) + abs(p[1] - b[1]) for b in bases), default=0)
    chokes = []
    for p, w in sorted(weight.items(), key=lambda kv: (-kv[1], base_dist(kv[0]))):
        if w / total < 0.6 or p in bases:
            continue
        t = grid.get(p) or {}
        chokes.append({"tile": list(p), "share": f"{w:.0f}/{total:.0f}", "to_base": base_dist(p),
                       "routes": sorted(on[p]), "deployable": t.get("passable_mask") == "ALL" and
                       t.get("height_type") == "LOWLAND"})
    chokes.sort(key=lambda c: (c["to_base"]))
    return {"tiles_per_speed": TILES_PER_SPEED, "routes": out, "merges": merges, "chokes": chokes[:10],
            "blocked_tiles": [list(b) for b in sorted(blocked)]}


# ------------------------------------------------------------------------------------------------ coverage
def _rot(off, d):
    dx, dy = off
    return {"right": (dx, -dy), "left": (-dx, dy), "down": (dy, dx), "up": (-dy, -dx)}[d]


def range_tiles(tile, offsets, direction, H):
    """tiles [r,c] an operator on `tile` facing `direction` attacks (offsets: MAA, facing right, y down)."""
    x0, y0 = tile[1], H - 1 - tile[0]
    out = set()
    for off in offsets or [[0, 0], [1, 0]]:
        dx, dy = _rot(off, direction)
        out.add((H - 1 - (y0 + dy), x0 + dx))
    return out


def coverage(plan: dict, pack: dict) -> list:
    """For every route: who first covers it (blocks a path tile / has a path tile in range) and when, versus the
    first enemy's ETA at that tile.  -> [{route, covered_by, how, at_tile, t_cover, eta, ok, note}]"""
    rm = pack.get("routes") or {}
    routes = rm.get("routes") or []
    if not routes:
        return []
    H = pack["map"]["height"]
    ops = {o["name"]: o for o in pack.get("operators") or []}
    toks = {s["name"]: s for s in pack.get("summons") or []}
    units = []                                      # (t, name, tile, dir, block, range tiles)
    for s in plan.get("steps") or []:
        if s.get("type") not in ("deploy", "summon") or not s.get("tile") or s.get("direction") not in \
                ("up", "down", "left", "right"):
            continue
        tr = s.get("trigger") if isinstance(s.get("trigger"), dict) else {}
        t = tr.get("time")
        if t is None:
            continue
        o = ops.get(s["operator"]) or toks.get(s["operator"]) or {}
        offs = o.get("range_offsets_facing_right") or ([[0, 0]] if s["type"] == "summon" else None)
        units.append((float(t), s["operator"], tuple(s["tile"]), s["direction"], o.get("block") or 0,
                      range_tiles(s["tile"], offs, s["direction"], H), o.get("position")))
    units.sort()
    out = []
    for r in routes:
        path = [tuple(p) for p in r["path"]]
        eta = {tuple(int(x) for x in k.split(",")): v for k, v in r["eta"].items()}
        best = None
        for t, name, tile, d, blk, rng, pos in units:
            hits = []
            if r["motion"] == "WALK" and blk and pos == "MELEE" and tile in path:
                hits.append(("blocks", tile))
            hits += [("in range", p) for p in path if p in rng]
            for how, p in hits:
                margin = eta.get(p, 1e9) - t
                cand = (0 if margin >= 0 else 1, -margin if margin < 0 else 0, t)
                if best is None or cand < best[0]:
                    best = (cand, name, how, p, t, eta.get(p))
        if best is None:
            out.append({"route": r["id"], "covered_by": None, "ok": False,
                        "note": f"{r['id']} ({r['turns']}, {r['count']} 敌) 没人覆盖"})
            continue
        _, name, how, p, t, e = best
        ok = e is None or t <= e
        out.append({"route": r["id"], "covered_by": name, "how": how, "at_tile": list(p), "t_cover": t,
                    "eta": e, "ok": ok,
                    "note": None if ok else f"{r['id']}: {name} 在 {t:.0f}s 才覆盖 {p[0]},{p[1]}，"
                                            f"首个敌人约 {e:.0f}s 就到"})
    return out


def summary_lines(cov: list) -> list:
    return [f"{c['route']}: " + (f"{c['covered_by']} {c['how']} {c['at_tile'][0]},{c['at_tile'][1]} @ {c['t_cover']:.0f}s "
                                 f"(首敌≈{c['eta']}s) {'OK' if c['ok'] else 'LATE'}" if c.get("covered_by")
                                 else "NOT COVERED") for c in cov]

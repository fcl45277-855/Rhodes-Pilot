"""四节点「消耗螺旋」(橙雾狭路洞) 里的小八界 = 稳定的一步 (VOD-LS-XBJ-CAVE-01).

Source: 凉笙づ BV1VA8a6xE93 29:21–30:24 — 29:21 item card 「装载后随机移动至任意非作战节点(优先未点亮的未知的诡秘),
消耗0行动力 … ※不会因进入误入奇境节点的特殊层而损坏」; 29:42–30:18 「不推荐在本层关键节点尚未走完且步数较多时使用小八界 … 或者
拿取后考虑在误入奇境中选择使用 / 例如在有4节点的消耗螺旋中 / 小八界可以作为稳定的一步使用 / 帮你能吃满全部高收益节点」.
The video shows no cave map, so the topology / identity rules come from the local recordings:
  * live run 2026-12-03 (out/confirmed_20261203/cave_replay + cave_last_step, raw 0483 / 0523 / 0533): F4 orange cave,
    one row  ○ ★ 狭路相逢 诡秘 诡秘 ○ 诡秘, ap_start 3; walking revealed 狭路 / 狭路 / 应急助力, the last 诡秘 was never
    reached, 0533 「你耗尽了所有行动力，即将返回林间」.
  * ayu BV1ivg468Euq 0:11 「一排 4 个节点（狭路相逢 + 3 个未知的诡秘）, 初始行动力 3」; mechanics_summary R30
    「四节点 = 3 狭路 + 1 应急助力（可用加工品多打一个狭路）」.
The pilot's cave view re-centres on the player after every move (plan_and_hop builds the cave graph from the visible
view only), so this module keeps its own entry snapshot of the whole cave and localises the player against it.

Release (all must hold, otherwise nothing changes):
  1. CAVE_BAGUA_ON; 小八界 held; floor 7 「未萌生的摇篮」 identified as 消耗螺旋 (fog orange of the outer floor, or the
     消耗螺旋 title); outer floor not 3 and not the Ⅳ line floors 1–2 before 谒日之祈 (bagua_eval limits).
  2. a snapshot of THIS cave (entered_step) taken at AP start from a closed on-screen view: exactly CAVE_NODES (4)
     non-empty nodes, all connected, no neighbour slot outside the screen.
  3. GR-EIGHT-LAST-AP: AP == 1 (the last AP; AP 0 ends the cave at once).
  4. the current view localises the player uniquely at walking distance spent = ap_start - ap from the start.
  5. the landing is determined: exactly one unlit 未知的诡秘 left in the cave, out of walking reach, with a neighbour
     (the AP left after the 0-AP hop can still be walked → the cave returns to the outer floor).
  6. committed outer route uses come first (C01-57): the outer floor's recorded remaining moves do not use 小八界.
  7. hop value (landing + best walk after it) > the best walk-only value from here.  The landing counts as 狭路相逢 only
     when the other three nodes are all identified and the 4-node composition leaves exactly that kind.
"""
from __future__ import annotations

from typing import Any, Optional

from bfpilot import policy_events as pe
from bfpilot import types as T

K = T.NodeKind
CAVE_BAGUA_ON = True               # test switch
ITEM = "小八界"
FLAG = "cave_bagua"                # snapshot + kinds seen in this cave
CAVE_NODES = (4,)                  # verified 4-node 消耗螺旋 only (3 nodes = 3 AP walks them all)
COMPOSITION = {K.NARROW: 3, K.EMERGENCY_AID: 1}      # R30 「四节点 = 3 狭路 + 1 应急助力」
CAVE_FLOOR = 7
CAVE_NAME = "未萌生的摇篮"
CAVE_EFFECT = "消耗螺旋"
SCREEN_X = (40, 1240)              # a missing neighbour inside this box is really absent (1280×720 frame)
SCREEN_Y = (90, 630)
CITES = ["VOD-LS-XBJ-CAVE-01", "凉笙 BV1VA8a6xE93 29:21–30:24", "items.小八界 「4 节点消耗螺旋里可当保底一步」",
         "R30 狭路洞四节点 = 3 狭路 + 1 应急助力", "GR-EIGHT-LAST-AP", "C01-57"]
_EMPTY = {K.EMPTY, K.PLAYER}


def _key(c) -> str:
    return f"{int(c[0])},{int(c[1])}"


def _cell(k: str) -> tuple:
    a, b = k.split(",")
    return int(a), int(b)


def _kind(label: str):
    if not label or label.startswith("★"):
        return K.PLAYER
    return T.node_kind(label)


def _ap(ctx: T.Ctx) -> Optional[int]:
    ap = ctx.state.ap
    return ap if isinstance(ap, int) and not isinstance(ap, bool) else None


def _mem(ctx: T.Ctx):
    m = (ctx.state.floors or {}).get(str(CAVE_FLOOR))
    return m if m is not None and not isinstance(m, dict) else None


def cave_identity(ctx: T.Ctx, page: Any = None) -> tuple[bool, str]:
    """(True, why) = this floor is the 消耗螺旋 cave (orange 狭路洞)."""
    st = ctx.state
    title = getattr(getattr(page, "hud", None), "title", "") or ""
    if st.floor != CAVE_FLOOR:
        return False, "不在洞里"
    if CAVE_EFFECT in (title, st.floor_name):
        return True, "标题=消耗螺旋"
    if CAVE_NAME not in (title, st.floor_name):
        return False, f"洞名不是{CAVE_NAME}"
    fl = st.flags or {}
    if fl.get("wonderland_fog") != "orange":
        return False, f"雾色={fl.get('wonderland_fog')}(只有橙雾=消耗螺旋)"
    outer = fl.get("wonderland_fog_floor")
    known = [int(k) for k in (st.floors or {}) if str(k).isdigit() and int(k) < CAVE_FLOOR]
    if not isinstance(outer, int) or (known and outer != max(known)):
        return False, f"橙雾记录的楼层 {outer} 不是进洞前的楼层"
    return True, f"橙雾(第{outer}层溯源)=消耗螺旋"


def _view_cells(view) -> dict:
    cells = dict(view.grid.cells) if getattr(view, "grid", None) is not None else {}
    for n in getattr(view, "nodes", None) or []:
        if (n.source or "view") == "view" and n.rel is not None and n.label and tuple(n.rel) not in cells:
            cells[tuple(n.rel)] = n.label
    return {tuple(c): lab for c, lab in cells.items()}


def closed_view(view) -> tuple[bool, str]:
    """The whole cave is on this screen: not zoomed in, nothing covered, every absent neighbour slot is on screen."""
    if view is None or getattr(view, "grid", None) is None or not view.grid.cells:
        return False, "没有网格"
    if view.zoomed or view.zoom_incomplete or view.panel_covers_map or view.marker_missing:
        return False, "放大视图 / 面板遮挡 / 没有位置标记"
    if not view.player_xy or not view.spacing_px:
        return False, "没有位置或格距"
    cells = _view_cells(view)
    px, py = view.player_xy
    sp = view.spacing_px
    for (x, y) in cells:
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = (x + dx, y + dy)
            if nb in cells:
                continue
            sx, sy = px + nb[0] * sp, py + nb[1] * sp
            if not (SCREEN_X[0] <= sx <= SCREEN_X[1] and SCREEN_Y[0] <= sy <= SCREEN_Y[1]):
                return False, f"格 {nb} 在画面外(可能还有节点)"
    return True, ""


def _adj(edges) -> dict:
    a: dict = {}
    for p, q in edges:
        p, q = tuple(p), tuple(q)
        a.setdefault(p, set()).add(q)
        a.setdefault(q, set()).add(p)
    return a


def _dist(adj: dict, src) -> dict:
    d, frontier = {src: 0}, [src]
    while frontier:
        nxt = []
        for c in frontier:
            for nb in adj.get(c, ()):
                if nb not in d:
                    d[nb] = d[c] + 1
                    nxt.append(nb)
        frontier = nxt
    return d


def _path(adj: dict, src, dst) -> list:
    prev, frontier = {src: None}, [src]
    while frontier and dst not in prev:
        nxt = []
        for c in frontier:
            for nb in sorted(adj.get(c, ())):
                if nb not in prev:
                    prev[nb] = c
                    nxt.append(nb)
        frontier = nxt
    if dst not in prev:
        return []
    out, c = [], dst
    while c is not None:
        out.append(c)
        c = prev[c]
    return out[::-1]


def take_snapshot(view, ctx: T.Ctx) -> tuple[Optional[dict], str]:
    """The cave at AP start from a closed view; (snapshot, '') or (None, why)."""
    mem = _mem(ctx)
    ap = _ap(ctx)
    if mem is None or not isinstance(mem.ap_start, int) or ap != mem.ap_start:
        return None, "不是进洞时的满行动力画面"
    ok, why = closed_view(view)
    if not ok:
        return None, why
    cells = _view_cells(view)
    cells[(0, 0)] = "★我"
    edges = [[list(p), list(q)] for p, q in view.grid.edges]
    adj = _adj(view.grid.edges)
    nodes = [c for c, lab in cells.items() if _kind(lab) not in _EMPTY and c != (0, 0)]
    reach = _dist(adj, (0, 0))
    if any(c not in reach for c in nodes):
        return None, "有节点和起点不连通"
    if len(nodes) not in CAVE_NODES:
        return None, f"洞里 {len(nodes)} 个节点(只处理 {'/'.join(map(str, CAVE_NODES))} 节点洞)"
    return {"entered_step": mem.entered_step, "ap_start": mem.ap_start,
            "cells": {_key(c): ("★我" if c == (0, 0) else lab) for c, lab in cells.items()},
            "edges": edges, "seen": {}, "pos": [0, 0]}, ""


def locate(snap: dict, view, spent: int) -> tuple[Optional[tuple], str]:
    """The unique snapshot cell p at walking distance `spent` from the start that explains every visible cell
    (cells on the start→p path may show ○, a 诡秘 not on it may show its revealed kind)."""
    cells = {_cell(k): v for k, v in snap["cells"].items()}
    adj = _adj([(tuple(p), tuple(q)) for p, q in snap["edges"]])
    dist = _dist(adj, (0, 0))
    seen = {_cell(k): v for k, v in (snap.get("seen") or {}).items()}
    vis = _view_cells(view)
    if not vis:
        return None, "没有网格"
    hits = []
    for p, dp in dist.items():
        if dp != spent:
            continue
        walked = set(_path(adj, (0, 0), p))
        good, n = True, 0
        for rel, lab in vis.items():
            q = (p[0] + rel[0], p[1] + rel[1])
            lk = _kind(lab)
            if rel == (0, 0):
                continue
            if q not in cells:
                if lk not in _EMPTY:
                    good = False
                    break
                continue
            sk = _kind(cells[q])
            if q in walked:
                ok = lk in _EMPTY or lk == _kind(seen.get(q, cells[q]))
            elif lk in _EMPTY:
                ok = sk in _EMPTY
            elif lk == K.UNKNOWN_SECRET:
                ok = sk == K.UNKNOWN_SECRET and q not in seen
            else:
                ok = lk == sk or (sk == K.UNKNOWN_SECRET and seen.get(q) in (None, lab))
            if not ok:
                good = False
                break
            n += 1
        if good and n >= 2:
            hits.append(p)
    if len(hits) != 1:
        return None, f"画面和进洞时的洞图对不上唯一位置(候选 {len(hits)} 个, 已走 {spent} 步)"
    return hits[0], ""


def track(view, ctx: T.Ctx, floor: Optional[int], page: Any = None) -> dict:
    """Memo for this map view: take the snapshot at AP start, then record revealed kinds of the localised view."""
    if not CAVE_BAGUA_ON or floor != CAVE_FLOOR:
        return {}
    ok, _why = cave_identity(ctx, page)
    mem = _mem(ctx)
    if not ok or mem is None:
        return {}
    snap = (ctx.state.flags or {}).get(FLAG)
    if not isinstance(snap, dict) or snap.get("entered_step") != mem.entered_step:
        new, _w = take_snapshot(view, ctx)
        return {f"flags.{FLAG}": new} if new is not None else {}
    ap = _ap(ctx)
    if ap is None or not isinstance(snap.get("ap_start"), int):
        return {}
    pos, _w = locate(snap, view, snap["ap_start"] - ap)
    if pos is None:
        return {}
    cells = {_cell(k) for k in snap["cells"]}
    seen = dict(snap.get("seen") or {})
    for rel, lab in _view_cells(view).items():
        q = (pos[0] + rel[0], pos[1] + rel[1])
        if rel != (0, 0) and q in cells and _kind(lab) not in _EMPTY | {K.UNKNOWN_SECRET}:
            seen[_key(q)] = lab
    if seen == (snap.get("seen") or {}) and list(pos) == snap.get("pos"):
        return {}
    return {f"flags.{FLAG}": {**snap, "seen": seen, "pos": list(pos)}}


def _value(kind, cell, ctx: T.Ctx, vars: dict, label: str = "") -> float:
    from bfpilot import policy_nodes as PN
    gn = T.GNode(cell=cell, kind=kind, label=label or kind.value)
    v = dict(vars or {})
    v.setdefault("floor", CAVE_FLOOR)
    v.setdefault("ap", _ap(ctx))
    try:
        return float(PN.node_value(gn, ctx, vars=v) or 0.0)
    except Exception:                                     # noqa: BLE001 - unknown value = no gain claimed
        return 0.0


def _best_walk(adj: dict, src, ap: int, vals: dict, done: set) -> float:
    best = 0.0

    def go(c, left, got, taken):
        nonlocal best
        best = max(best, got)
        if left <= 0:
            return
        for nb in adj.get(c, ()):
            gain = vals.get(nb, 0.0) if nb not in done and nb not in taken else 0.0
            go(nb, left - 1, got + gain, taken | {nb})

    go(src, ap, 0.0, frozenset())
    return best


def evaluate(view, ctx: T.Ctx, floor: Optional[int], page: Any, vars: dict) -> dict:
    """{ok, why, landing, kind, hop, walk}: release the held 小八界 now as the cave's stable extra step?"""
    out = {"ok": False, "why": "", "cites": list(CITES)}
    st = ctx.state
    if not CAVE_BAGUA_ON or floor != CAVE_FLOOR or not pe.holds(st, ITEM):
        return out
    ok, why = cave_identity(ctx, page)
    if not ok:
        out["why"] = why
        return out
    fl = st.flags or {}
    outer = fl.get("wonderland_fog_floor")
    if outer == 3:
        out["why"] = "三层的洞: 三层 boss 前不用小八界(items.小八界 never_if)"
        return out
    if (getattr(st, "target_ending", None) == "IV" and isinstance(outer, int) and outer <= 2
            and not pe.holds(st, "谒日之祈")):
        out["why"] = "Ⅳ线一二层还没拿谒日之祈"
        return out
    om = fl.get("orange_outer_moves")
    uses = om.get("uses") if isinstance(om, dict) else None
    if fl.get("cave_bagua_reserved") or (isinstance(uses, dict) and int(uses.get(ITEM, 0) or 0) > 0):
        out["why"] = "洞外剩下的路线还要用小八界(C01-57: 已定路线先用)"
        return out
    ap = _ap(ctx)
    if ap != 1:
        out["why"] = f"行动力 {ap}: 只在最后 1 点行动力时用(GR-EIGHT-LAST-AP)"
        return out
    snap = fl.get(FLAG)
    mem = _mem(ctx)
    if not isinstance(snap, dict) or mem is None or snap.get("entered_step") != mem.entered_step:
        out["why"] = "没有本洞进洞时的完整洞图(要在满行动力时看到整洞)"
        return out
    if fl.get("bagua_used_cave_entry") == mem.entered_step:
        out["why"] = "这次进洞已使用小八界"
        return out
    from bfpilot import no_six_guard
    if not no_six_guard.six_status(ctx).ok:
        out["why"] = "狭路可能要作战，队内没有已核实的六星"
        return out
    pos, why = locate(snap, view, int(snap["ap_start"]) - ap)
    if pos is None:
        out["why"] = why
        return out
    cells = {_cell(k): v for k, v in snap["cells"].items()}
    adj = _adj([(tuple(p), tuple(q)) for p, q in snap["edges"]])
    walked = set(_path(adj, (0, 0), pos))
    seen = {_cell(k): v for k, v in (snap.get("seen") or {}).items()}
    for rel, lab in _view_cells(view).items():                     # this frame's reveals count as well
        q = (pos[0] + rel[0], pos[1] + rel[1])
        if rel != (0, 0) and q in cells and _kind(lab) not in _EMPTY | {K.UNKNOWN_SECRET}:
            seen[q] = lab
    nodes = [c for c, lab in cells.items() if _kind(lab) not in _EMPTY and c != (0, 0)]
    unlit = [c for c in nodes if _kind(cells[c]) == K.UNKNOWN_SECRET and c not in seen and c not in walked]
    if len(unlit) != 1:
        out["why"] = f"剩 {len(unlit)} 个没点亮的诡秘，连唯一候选也无法确定"
        return out
    land = unlit[0]
    dpos = _dist(adj, pos)
    if dpos.get(land, 99) <= ap:
        out["why"] = "落点走得到: 走过去, 不用小八界"
        return out
    if not adj.get(land):
        out["why"] = "落点没有连线: 落地后剩下的行动力走不出去"
        return out
    kinds = {c: _kind(seen.get(c, cells[c])) for c in nodes}
    land_kind = K.UNKNOWN_SECRET
    others = [kinds[c] for c in nodes if c != land]
    if K.UNKNOWN_SECRET not in others and len(nodes) == sum(COMPOSITION.values()):
        left = dict(COMPOSITION)
        for k_ in others:
            left[k_] = left.get(k_, 0) - 1
        rest = [k_ for k_, n in left.items() if n != 0]
        if len(rest) == 1 and left[rest[0]] == 1:
            land_kind = rest[0]
    vals = {c: _value(kinds[c], c, ctx, vars, seen.get(c, cells[c])) for c in nodes}
    vals[land] = _value(land_kind, land, ctx, vars)
    done = walked | {pos}
    walk = _best_walk(adj, pos, ap, vals, done)
    hop = vals[land] + _best_walk(adj, land, ap, vals, done | {land})
    out.update({"landing": land, "kind": land_kind.value, "hop": hop, "walk": walk, "pos": pos})
    ident = "(另外三个已认出 → 按四节点构成必是狭路相逢)" if land_kind != K.UNKNOWN_SECRET else "(身份未定, 按未知诡秘估)"
    if hop <= walk:
        out["why"] = f"小八界落 {land}{ident} 价值 {hop:.0f} ≤ 走路 {walk:.0f} → 不用"
        return out
    out["ok"] = True
    out["why"] = (f"消耗螺旋只剩 {land} 一个没点亮的诡秘{ident}。小八界免步，落点随机。"
                  f"若正好落在这里，剩 {ap} 点，估值 {hop:.0f}，走路 {walk:.0f}。还需考虑其他落点和回程。")
    return out

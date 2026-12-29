"""Read-only floor snapshot. A snapshot with issues is for inspection or rescanning only."""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from enum import Enum
from math import isfinite
import re

from bfpilot import policy_nodes as policy, route, types as T

K = T.NodeKind
HIDDEN = {K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS}
FIGHTS = {K.BATTLE, K.EMERGENCY, K.BOSS}


def _json(value):
    """Detach the payload from live state, including sets of cells and dataclass fields."""
    if is_dataclass(value):
        return _json(asdict(value))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, (set, frozenset)):
        value = sorted(value, key=repr) if len({type(v) for v in value}) > 1 else sorted(value)
    if isinstance(value, (tuple, list)):
        return [_json(v) for v in value]
    if isinstance(value, float) and not isfinite(value):
        return None
    return value


def _topology(g, view, mem, ctx, issues):
    pc, cells = g.player, set(g.nodes)
    grid = view.grid or T.GridMap()
    def absolute(rel):
        return route.cell_of(g.anchor, rel)
    visible = {absolute(r): label for r, label in grid.cells.items() if label != route.NO_NODE}
    on_screen = {T.sorted_edge(absolute(a), absolute(b)) for a, b in grid.edges}
    edges = {T.sorted_edge(a, b) for a, ns in g.adj.items() for b in ns}
    valid = (pc in cells and set(g.adj) == cells
             and all(a in g.adj.get(b, ()) and b in g.adj.get(a, ())
                     and abs(a[0]-b[0]) + abs(a[1]-b[1]) == 1 for a, b in edges)
             and all(a in cells and b in cells and a != b for a, b in g.doors))
    if not valid:
        issues.append("路线图中有缺失的格子、单向连线或异常端点。")
    positioned = (not view.marker_missing and view.player_xy is not None and pc in visible
                  and pc == g.anchor.player_cell and g.anchor.confidence > 0
                  and (view.template_me is None or tuple(view.template_me) == pc)
                  and (not mem or mem.player_cell is None or tuple(mem.player_cell) == pc))
    if not positioned:
        issues.append("当前位置缺失，或与整层坐标不一致。")
    if view.panel_covers_map or view.zoom_incomplete:
        issues.append("地图被面板遮挡或还在缩放。")
    links = ctx.state.flags.get(f"link_cov_f{ctx.state.floor}")
    scout = ctx.state.flags.get(f"scout_cov_f{ctx.state.floor}")
    if scout is False:
        issues.append("侦察报告仍有节点没读全。")
    full = route.full_visible_topology(view) and cells == visible.keys() and edges == on_screen
    checked = bool(mem and mem.verified_cells and not mem.topology_failures and links is not False
                   and mem.floor == ctx.state.floor and mem.player_cell == pc
                   and cells == set(mem.verified_cells) and edges == set(mem.verified_edges)
                   and (not mem.template or not view.template or mem.template == view.template))
    local_edges = {(a, b) for a, b in edges if a in visible and b in visible}
    # arkinfo reports the side block twice: as a separate area outside the
    # layout's node count, and as nodes with no walking path from the player.
    # Never infer an island from a missing link or from disconnection itself.
    islands = {absolute(r) for block in view.separate_blocks for r in block}
    main = cells - islands
    island_ok = bool(islands and islands <= cells and main
                     and view.template_fit == "吻合" and len(main) == view.floor_node_count
                     and not any((a in islands) != (b in islands) for a, b in edges))
    # Both directions matter. A new line and a previously verified line missing from
    # the current grid are equally unsafe. Ignore lines that leave the viewport.
    agrees = (visible.keys() <= cells and local_edges == on_screen and (not islands or island_ok)
              and all(absolute(n.rel) in cells and (n.linked or absolute(n.rel) in islands)
                      for n in view.nodes if n.source == "view")
              and all(e.reachable and absolute(e.rel) in cells for e in view.exits))
    if view.floor_grid and view.template_fit == "吻合":
        layout = {absolute(r) for r in view.floor_grid.cells}
        agrees &= (layout <= cells and {(absolute(a), absolute(b)) for a, b in view.floor_grid.edges}
                   == {(a, b) for a, b in edges if a in layout and b in layout})
    if view.floor_node_count is not None:
        agrees &= len(cells) >= view.floor_node_count
    if view.offscreen_count is not None:
        agrees &= len(main - visible.keys()) >= view.offscreen_count
    # A truncated pair of grids can agree on an empty edge list. The template's
    # main component must still be connected. 熄日余径 has its own island.
    if valid and main:
        agrees &= main <= route.unrestricted_steps(g, min(main)).keys()
    verified = (valid and positioned and agrees and (full or checked)
                and not (view.panel_covers_map or view.zoom_incomplete))
    if not verified:
        issues.append("整层节点和步行连线尚未核对，或当前画面与核对结果不符。")
    cov = dict(topology_verified=verified, topology_source="view" if full else "mapscan" if checked else None,
               visible=len(visible), total=len(cells), expected=view.floor_node_count,
               offscreen=len(cells - visible.keys()), edges=len(edges), visible_edges=len(on_screen),
               link_check=links, scout_check=scout, view_agrees=agrees, positioned=positioned,
               topology_failures=mem.topology_failures if mem else 0)
    return visible, edges, cov, valid


def _utopia(g, view, mem, ctx, issues):
    floor = ctx.state.floor
    flags = ctx.state.flags
    u = policy.utopia_info(ctx, floor, g, view)
    outline = mem.utopia_outline if mem else None
    current = view.utopia_outline or (view.grid.utopia_outline if view.grid else None)
    conflict = bool(view.grid and view.grid.utopia_outline_conflict)
    if current:
        x, y = route.cell_of(g.anchor, current[:2])
        current_abs = (x, y, current[2])
        conflict |= bool(outline and tuple(outline) != current_abs)
        outline = current_abs
    if outline:
        conflict |= tuple(outline[:2]) not in u.source_cells
    unread = flags.get(f"utopia_unread_f{floor}")
    active = not u.cleared and bool(u.present or u.source_cells or u.range_cells or outline or unread
                                    or view.selected_utopia or conflict)
    complete = True
    if (active and floor == 7 and view.template == "黑潭横排六格" and u.theme == "消耗螺旋"
            and flags.get("wonderland_theme") == u.theme and flags.get("wonderland_fog") == "orange"
            and u.effect == "每名干员仅可在一场狭路相逢中出战"
            and not (conflict or outline or u.source_cells or u.range_cells or view.selected_utopia
                     or u.policy or flags.get("utopia_policy_effect_f7"))):
        return dict(**asdict(u), kind=u.theme, active=True, outline=None, outline_conflict=False,
                    policy_effect=None, scope="黑潭全图", affected_nodes=sorted(g.nodes)), True
    if (active and floor == 7 and view.template == "黑潭十六格" and u.theme == "全知者盲区"
            and flags.get("wonderland_theme") == u.theme and "刷新其余未经过节点" in (u.effect or "")
            and not (conflict or outline or u.source_cells or u.range_cells or view.selected_utopia
                     or u.policy or flags.get("utopia_policy_effect_f7"))):
        targets = sorted(c for c, node in g.nodes.items() if not node.visited and c != g.player)
        return dict(**asdict(u), kind=u.theme, active=True, outline=None, outline_conflict=False,
                    policy_effect=None, scope="移动后刷新未经过节点", affected_nodes=targets), True
    if (active and floor == 7 and u.theme == "换心联结" and view.template == "黑潭三横道"
            and not (conflict or outline or u.source_cells or u.range_cells or view.selected_utopia)):
        targets = sorted(c for c, node in g.nodes.items() if node.kind == K.LOSS_GAIN and not node.visited)
        return dict(**asdict(u), kind=u.theme, active=True, outline=None, outline_conflict=False,
                    policy_effect=None, scope="黑潭全图", affected_nodes=targets, ingots_per_loss_gain=5), True
    if (active and floor == 7 and view.template in ("黑潭九宫格","黑潭三角形") and u.theme == "巨人摇篮"
            and flags.get("wonderland_fog") == "red" and "对较远的敌人造成的伤害降低" in (u.effect or "")
            and not (conflict or outline or u.source_cells or u.range_cells or view.selected_utopia
                     or u.policy or flags.get("utopia_policy_effect_f7"))):
        return dict(**asdict(u), kind=u.theme, active=True, outline=None, outline_conflict=False,
                    policy_effect=None, scope="黑潭全图", affected_nodes=sorted(g.nodes)), True
    if (active and floor == 7 and view.template == "黑潭三角形" and u.theme == "迪斯科狂热"
            and flags.get("wonderland_fog") == "red" and "技能结束后向周围随机移动" in (u.effect or "")
            and not (conflict or outline or u.source_cells or u.range_cells or view.selected_utopia
                     or u.policy or flags.get("utopia_policy_effect_f7"))):
        targets = sorted(c for c, node in g.nodes.items()
                         if node.kind in FIGHTS | {K.UNKNOWN_OMINOUS} and not node.visited)
        return dict(**asdict(u), kind=u.theme, active=True, outline=None, outline_conflict=False,
                    policy_effect=None, scope="黑潭作战", affected_nodes=targets), True
    if active:
        diff = policy._utopia_difficulty(ctx)
        if unread or u.present is False or not u.theme or not u.effect or (diff is not None and diff >= 6 and not u.policy):
            issues.append("本层实托邦的种类、效果或方针还没读清。")
            complete = False
        if conflict or not u.source_cells or u.source_why or not u.range_cells:
            issues.append("实托邦的理想源或影响范围还没核实。")
            complete = False
    return dict(**asdict(u), kind=u.theme, active=active, outline=outline, outline_conflict=conflict,
                policy_effect=flags.get(f"utopia_policy_effect_f{floor}")), complete


def _movement(g, ctx, req, valid, *, direct=False):
    # Ask the same planner that executes moves. Radius alone ignores gates, item
    # caps, free last charges, and the AP needed before a lookout refunds a step.
    if req is None:
        items = [T.CarriedItem(name, uses, T.MOVE_ITEMS[name]) for name, uses in policy.carried_items(ctx)]
        req = T.PlanRequest(ap=ctx.state.ap or 0, items=items)
        with_policy = False
    else:
        with_policy = True
    moves = dict(policy_applied=with_policy, walk_allowed=req.walk_allowed, reserve_ap=req.reserve_ap,
                 allow_no_exit=req.allow_no_exit, lookout_refund=req.lookout_refund,
                 revisit_penalty=getattr(req, "revisit_penalty", 0), items=[], first_legs=[])
    if not valid:
        return moves, {}, {}
    planner = route._Planner(g, req)
    start = planner.start_state()
    for i, item in enumerate(planner.items):
        moves["items"].append(dict(**asdict(item), next_cost=planner.item_cost(start, i),
                                   usable=planner.item_ok(start, i),
                                   in_range=route.item_targets(g, g.player, item.spec),
                                   avoid=planner.item_never.get(item.name, set())))
    if direct:
        return moves, {}, route.unrestricted_steps(g, g.player)
    if with_policy:
        moves["first_legs"] = [s.legs[0] for s in planner.expand(start)]
        moves["first_legs"].extend(s.legs[0] for s in planner.finishes(start) if s.legs)
    walks = planner.walks(g.player, start.seen, start.traversed) if req.walk_allowed else {}
    return moves, walks, route.unrestricted_steps(g, g.player)


def snapshot(g: T.FloorGraph, view: T.MapView, ctx: T.Ctx, req: T.PlanRequest | None = None, *, direct=False) -> dict:
    """Use absolute [column, row] throughout. Every entry in issues blocks live use."""
    st = ctx.state
    mem = policy.floor_mem(ctx, st.floor)
    issues = []
    if st.floor is None:
        issues.append("未识别当前楼层。")
    if (st.ap is None or st.ap < 0 or st.flags.get("ap_suspect") or st.ap_seen_step != ctx.step
            or (req and req.ap != st.ap)):
        issues.append("当前行动力缺失、过期或与规划值不符。")
    visible, edges, coverage, valid = _topology(g, view, mem, ctx, issues)
    utopia, coverage["utopia_complete"] = _utopia(g, view, mem, ctx, issues)
    exits = route.view_exit_cells(view, g.anchor)
    exit_cells = set(exits) | {c for c, gn in g.nodes.items() if T.KIND_INFO[gn.kind].exit}
    if mem:
        exit_cells.update(c for c in mem.exit_cells if c in g.nodes)
    if req:
        exit_cells.update(req.exits)
    if exit_cells - g.nodes.keys():
        issues.append("规划出口不在当前地图内。")
    if not exit_cells and not (req and req.allow_no_exit):
        issues.append("没找到本层出口。")
    moves, walks, steps = _movement(g, ctx, req, valid, direct=direct)
    residents = {c for c, n in g.nodes.items() if n.badge == "兽头"}
    settlements = {c for c, n in g.nodes.items() if n.kind == K.SETTLEMENT}
    roaming = residents or settlements or (mem and any(
        m.badge == "兽头" or m.kind == K.SETTLEMENT for m in mem.nodes.values()))
    coverage["residents_current"] = bool(not roaming or not coverage["offscreen"]
                                         or (mem and mem.resident_scan_cell == g.player))
    if not coverage["residents_current"]:
        issues.append("移动后还没重新确认屏外居民的位置。")
    guesses, why = policy.likely_settlement_cells(ctx, st.floor, g) if valid else (set(), "")
    unread = {c for c, lab in visible.items() if T.node_kind(lab) == K.UNREAD}
    unread.update(route.cell_of(g.anchor, n.rel) for n in view.nodes if n.source == "view" and n.kind == K.UNREAD)
    missing, unseen, hidden, nodes = [], [], [], []
    for c, n in sorted(g.nodes.items()):
        key = T.cell_key(c)
        memo = mem.nodes.get(key) if mem else None
        if n.kind == K.UNREAD or (memo and memo.pending_downgrade):
            unread.add(c)
        elif n.kind in HIDDEN:
            hidden.append(c)
        elif not n.known or n.kind in route.UNKNOWN_KINDS:
            unseen.append(c)
        if n.kind in FIGHTS and not n.visited and not (n.detail and (n.detail.name or "").strip()):
            missing.append(c)
        node = dict(cell=c, kind=n.kind, label=n.label, visible=c in visible, visited=n.visited,
                    passable=n.passable, steps=steps.get(c), forbidden=bool(req and c in req.forbidden),
                    impassable=bool(req and c in req.impassable), badge=n.badge, exit=c in exit_cells)
        if memo:
            if (not n.detail and not n.badge and not memo.badge and not memo.pending_downgrade
                    and memo.checked_label == n.label and n.label):
                node["label_verified"] = True
            node.update(last_seen_step=memo.last_seen_step, visited_step=memo.visited_step,
                        visited_as=memo.visited_as if memo.visited else None,
                        memory_label=memo.label if memo.label != n.label else None,
                        resident_seen_from=memo.resident_seen_from)
        if n.detail:
            # Historical panel coordinates, AP costs and reachability describe the old position.
            detail = asdict(n.detail)
            for field in ("xy", "rel", "steps", "reachable", "go_label", "go_cost"):
                detail.pop(field)
            detail["desc"] = re.sub(r"^位置[↑↓←→0-9]+(?:\s+路线[↑↓←→]+)?\s*\|\s*", "",
                                    detail.get("desc") or "")
            node["detail"] = {k: v for k, v in detail.items() if v is not None and v != ""}
            if n.kind in FIGHTS and not n.visited and c not in unread and n.detail.name:
                from .enemy_context import stage_threats
                threats = stage_threats(n.detail.name, emergency=n.kind == K.EMERGENCY)
                if threats:
                    node["stage_threats"] = {key: threats[key] for key in
                        ("source", "mode", "ambiguous", "reason", "conditions") if key in threats}
                    node["stage_threats"]["重点敌人"] = [e["name"] for e in threats.get("threats", [])[:3]]
        if mem and key in mem.shops:
            shop = mem.shops[key]
            node["shop"] = dict(visits=shop.visits, refreshes=shop.refreshes, done=shop.done)
        if c in walks:
            cost, path, need = walks[c]
            node["walk"] = dict(path=path, ap=cost, need=need, enough=st.ap is not None and st.ap >= need,
                                direct=route.direct_walk_ok(g, g.player, c, req.impassable | req.forbidden if req else ()))
        if req:
            if not direct:
                node.update(value=req.values.get(c), exit_goal=req.exits.get(c))
            elif c in req.exits and req.exits[c].require_item_entry:
                node["item_only_into"] = True
            for field in ("gated", "preferred_after", "visit_expels", "ap_bonus_cells", "arrive_ap_min", "walk_penalty"):
                if c in getattr(req, field, {}) and not (direct and field == "walk_penalty"):
                    node[field] = getattr(req, field)[c]
            for field in ("no_item_into", "item_only_into", "last_only", "traversed_cells", "region"):
                if c in getattr(req, field, ()):
                    node[field] = True
        if utopia["active"] and (c in utopia["source_cells"] or c in utopia["range_cells"]
                                  or c in utopia.get("affected_nodes", ())):
            node["utopia"] = "理想源" if c in utopia["source_cells"] else "范围内"
        nodes.append({k: v for k, v in node.items() if v is not None})
    # mapscan knows offscreen types and links, but scout can only read a stage
    # name on screen. Keep every missing cell for the first-leg execution guard.
    offscreen_missing = [c for c in missing if c not in visible]
    coverage.update(unread=unread, unseen=unseen, missing_details=missing, hidden=hidden,
                    offscreen_missing_details=offscreen_missing)
    warnings = []
    if offscreen_missing:
        warnings.append(f"屏外有 {len(offscreen_missing)} 个作战节点只认出了类型，进入前须核对关卡名。")
    if unread:
        issues.append("有节点识别失败或内容变化尚未复核。")
    if unseen:
        issues.append("还有未扫到的节点或出口。")
    if any(c in visible for c in missing):
        issues.append("画面内有未访问的作战节点没读到关卡名。")
    coverage["complete"] = not issues
    board = _json(dict(floor=st.floor, ap=st.ap, ap_seen_step=st.ap_seen_step,
                      player=g.player, anchor=g.anchor, template=view.template, template_fit=view.template_fit,
                      nodes=nodes, edges=edges, doors=g.doors, exits=exit_cells, movement=moves,
                      islands=[[route.cell_of(g.anchor, rel) for rel in block] for block in view.separate_blocks],
                      visited_order=mem.visited_order if mem else [], residents=residents, settlements=settlements,
                      suspected_settlements=guesses, settlement_inference=why, utopia=utopia,
                      coverage=coverage, issues=issues, warnings=warnings))
    if hidden:
        from . import node_forecast
        board["forecast"] = node_forecast.live(board, ctx, mem, view, g.anchor)
    return board

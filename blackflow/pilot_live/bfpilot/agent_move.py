"""Host agent plans on the full graph. No route search, scores or saved itinerary."""
import time
from copy import deepcopy

from . import types as T, route, policy_nodes as policy, map_context, llm_decision


def active(ctx):
    return (getattr(ctx, "llm_active", False)
            and (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent")


def request(g, ctx, req, facts):
    req = policy._model_items(req)
    forbidden = set(req.forbidden)
    for c, (why, _) in facts.get("_soft_fight", {}).items():
        node = g.nodes[c]
        stage = node.detail and node.detail.name
        if (why != "skip" or node.visited or not stage or c in req.impassable
                or c in facts.get("_utopia_cells", ())):
            continue
        local = policy._node_vars(node, facts)
        if not (policy.user_relic_gate(stage, ctx)
                or policy.small_team_skip(ctx.state.floor, stage, ctx, local)
                or policy.low_life_leak_skip(stage, ctx, local)
                or policy.fighter_skip_note(stage, ctx)
                or policy.cobble_block(ctx.state.floor, stage, ctx)):
            forbidden.discard(c)
    # Never turn a different ending into a regular visit.
    forbidden.update(c for c,n in g.nodes.items() if c not in req.exits and
                     (n.kind in policy.EXIT_KINDS or n.kind == T.NodeKind.FATE) and not n.visited)
    # A spare free jump can buy one extra visit before a verified full-map boss jump.
    items = req.items
    # A detour can leave F1 one AP away from a forced hunt while the
    # lineup gate still requires a normal exit. Spend only the spare hop.
    if (ctx.state.floor == 1 and ctx.state.target_ending == "II" and req.ap == 1
            and not req.allow_no_exit and not getattr(req, "black_pond", False)
            and ctx.state.squad_name == "文明开化分队"):
        name = "结构性原理"
        jumps = [i for i in items if i.name == name]
        blocked = forbidden | set(req.impassable) | set(getattr(req, "no_item_into", ()))
        blocked.update(getattr(req, "item_never", {}).get(name, ()))
        ends = {c for c in req.exits if c not in blocked and g.nodes[c].known
                and g.nodes[c].kind == T.NodeKind.DEAD_END and not g.nodes[c].visited}
        if (ends and not ends.intersection(g.adj.get(g.player, ()))
                and len(jumps) == 1 and jumps[0].uses_left == 3 and jumps[0].max_spend == 0
                and name not in policy.ambiguous_movers(ctx)):
            from dataclasses import replace
            never = dict(getattr(req, "item_never", {}) or {})
            never[name] = frozenset(g.nodes.keys() - ends)
            req = policy._set_req(req, item_never=never)
            items = [replace(i, max_spend=1, exit_only=True) if i is jumps[0] else i for i in items]
    # Ending II finishes here. A shop-only jump cannot substitute for
    # the separate full-map jump held for the highlighted fate node.
    if (ctx.state.floor == 5 and ctx.state.target_ending == "II" and req.ap >= 2
            and not getattr(req, "black_pond", False)
            and {"沙盘α", "沙盘β"} <= set(ctx.state.relics)):
        blocked = forbidden | set(req.impassable) | set(getattr(req, "no_item_into", ()))
        marked = {c for c in req.exits if c not in blocked and g.nodes[c].known
                  and g.nodes[c].kind == T.NodeKind.FATE and g.nodes[c].badge == "人形"
                  and not g.nodes[c].visited}
        if (len(marked) == 1 and any(
                i.name == "结构性原理" and i.uses_left and i.max_spend != 0
                and i.name not in policy.ambiguous_movers(ctx)
                and marked.isdisjoint(getattr(req, "item_never", {}).get(i.name, ()))
                and marked <= set(route.item_targets(g, g.player, i.spec)) for i in items)):
            from dataclasses import replace
            items = [replace(i, max_spend=1) if i.name == policy.TENTACLE and i.uses_left == 1
                     and i.max_spend == 0 and not i.exit_only else i for i in items]
    # The F1 carry preference can mask the ending-II seat exception. Offer
    # the exit alongside hunt; keep item exclusions and destination checks.
    if (ctx.state.floor in (1, 2, 3, 4) and ctx.state.target_ending == "II"
            and req.ap == 1 and req.exits and not getattr(req, "black_pond", False)):
        from dataclasses import replace
        items = [replace(i, max_spend=1) if i.name == "紧急逃生座椅" and i.exit_only
                 and i.max_spend == 0 and i.uses_left == 1 else i for i in items]
    if (ctx.state.floor == 5 and ctx.state.target_ending == "I" and req.ap >= 2
            and any(item.name == "结构性原理" and item.uses_left and item.max_spend != 0
                    and any(c in route.item_targets(g, g.player, item.spec)
                            and c not in getattr(req,"item_never",{}).get(item.name,())
                            for c in req.exits) for item in items)):
        from dataclasses import replace
        items = [replace(item,exit_only=False) if item.name == policy.JETPACK else item for item in items]
    # Carry one jump to the marked F5 exit. On F3 the spare can pay
    # for a known boss on the last AP, never for another detour.
    if (ctx.state.floor == 3 and ctx.state.target_ending == "II" and req.ap == 1
            and not getattr(req, "black_pond", False)
            and {"沙盘α", "沙盘β"} <= set(ctx.state.relics)):
        name = "结构性原理"
        jumps = [i for i in items if i.name == name]
        blocked = forbidden | set(req.impassable) | set(getattr(req, "no_item_into", ()))
        blocked.update(getattr(req, "item_never", {}).get(name, ()))
        bosses = {c for c in req.exits if c not in blocked and g.nodes[c].known
                  and g.nodes[c].kind == T.NodeKind.BOSS and not g.nodes[c].visited
                  and g.nodes[c].detail and g.nodes[c].detail.name}
        if (len(req.exits) == len(bosses) == len(jumps) == 1
                and jumps[0].uses_left >= 2 and jumps[0].max_spend == 0
                and name not in policy.ambiguous_movers(ctx)
                and bosses <= set(route.item_targets(g, g.player, jumps[0].spec))):
            from dataclasses import replace
            items = [replace(i, max_spend=1, exit_only=True) if i.name == name else i for i in items]
    req = policy._set_req(req, forbidden=forbidden, values={}, items=items)
    return _loss_gain_jump(g, ctx, req)


def _loss_gain_jump(g, ctx, req):
    """A confirmed local jump to the boss can replace the second full-map reserve."""
    from dataclasses import replace
    st = ctx.state
    if (st.floor != 3 or st.target_ending != "II" or req.ap != 2 or getattr(req, "black_pond", False)
            or not any(p.name == "涂装阿戈尔" for p in st.parts)):
        return req
    name = "结构性原理"
    jumps = [i for i in req.items if i.name == name]
    if (len(jumps) != 1 or jumps[0].uses_left != 2 or jumps[0].max_spend != 0
            or jumps[0].exit_only or jumps[0].spec.ap_cost != 1):
        return req
    never = dict(getattr(req, "item_never", {}))
    blocked = set(req.forbidden) | set(req.impassable) | set(getattr(req, "no_item_into", ()))
    bosses = {c for c in req.exits if c not in blocked and g.nodes[c].known
              and g.nodes[c].kind == T.NodeKind.BOSS and g.nodes[c].detail and g.nodes[c].detail.name}
    eligible = set()
    floor = st.floors.get(str(st.floor))
    for cell, node in g.nodes.items():
        memo = floor.nodes.get(T.cell_key(cell)) if floor else None
        verified = (node.detail.name == "失与得" if node.detail else
                    bool(memo and memo.checked_label == memo.label == "失与得"
                         and not memo.badge and not memo.pending_downgrade))
        if (cell in blocked or cell in never.get(name, ()) or node.kind != T.NodeKind.LOSS_GAIN
                or node.visited or not node.known or not verified):
            continue
        for leg in req.items:
            if (leg.name != "试作外骨骼" or not leg.uses_left or leg.max_spend == 0
                    or leg.spec.ap_cost != 1 or leg.name in policy.ambiguous_movers(ctx)):
                continue
            if (bosses - set(never.get(leg.name, ()))) & set(route.item_targets(g, cell, leg.spec)):
                eligible.add(cell)
    if not eligible:
        return req
    never[name] = frozenset(g.nodes.keys() - eligible)
    items = [replace(i, max_spend=1) if i is jumps[0] else i for i in req.items]
    return policy._set_req(req, items=items, item_never=never)


def _compare_hunt(ctx, req, board):
    """Describe the zero-AP branch only. No route, score or preference."""
    floor = ctx.state.floor
    if getattr(req, "black_pond", False):
        board["movement"]["black_pond"] = True
        return
    if not req.allow_no_exit or floor not in range(1, 6):
        return
    boss = ctx.state.flags.get(f"boss_f{floor}")
    board["hunt_review"] = {
        "allowed": True, "boss": boss,
        "tradeoff": policy.hunt_tradeoff(ctx, floor, boss),
        "check": "先比较正常出层与追猎。若末步只剩空地，列明可达出口和消耗，比较留件、额外战斗与下层少一步的净收益。分别数各方向的有效节点，扣下层损失、额外作战与零件机会成本。清源收益仅在出现、能去且能打赢时计入。",
    }


def options(g, req, board):
    """Only one edge or one verified item use. Any refund happens after payment."""
    planner = route._Planner(g, req)
    start = planner.start_state()
    excluded = set(board.get("excluded_movers", ()))
    missing = {tuple(c) for c in board["coverage"]["missing_details"]}
    choices, legs = [], {}
    def add(c, mode, cost, bonus=0):
        node = g.nodes[c]
        goal = req.exits.get(c)
        if c == g.player or c in missing or c in req.forbidden or req.ap < max(1, cost):
            return
        if c in planner.gated and not planner.gated[c].intersection(start.seen):
            return
        if mode == "walk":
            if (not req.walk_allowed or c in planner.blocked(g.player, start.seen)
                    or c in getattr(req,"item_only_into",()) or (goal and goal.require_item_entry)):
                return
        elif c in getattr(req,"no_item_into",()) or c in planner.item_never.get(mode, ()):
            return
        if req.lookout_refund and node.kind == T.NodeKind.LOOKOUT and not node.visited:
            bonus += 1
        left = req.ap - cost + bonus
        if not goal and left <= 0 and not req.allow_no_exit:
            return
        key = f"A{len(choices)+1}"
        label = (node.detail and node.detail.name) or node.label
        how = "步行" if mode == "walk" else mode
        choices.append(dict(id=key,kind="select_node",target=label,
                            label=f"{how} → {c} {label}",terms=dict(mode=mode,dst=list(c),
                                expect_cost=cost,ap_left=left,exit=bool(goal))))
        if bonus:
            choices[-1]["terms"]["ap_bonus"] = bonus
        if not goal and left == 0 and board.get("hunt_review"):
            choices[-1]["terms"]["zero_ap_without_exit"] = True
        legs[key] = T.Leg(mode,g.player,c,[c],cost-bonus,"exit" if goal else "visit")
    for c in sorted(g.adj.get(g.player, ())):
        add(c,"walk",1)
    for i in planner.distinct_items(start):
        item = planner.items[i]
        if item.name in excluded:
            continue
        for c in route.item_targets(g, g.player, item.spec):
            if item.exit_only and c not in req.exits:
                continue
            if item.name in planner.item_strict and c not in planner.region:
                continue
            add(c,item.name,planner.item_cost(start,i),item.spec.ap_bonus)
    return choices, legs


def _board_key(board):
    # Only the frame numbers and the recorded selection can change on a reload.
    snapshot = {k: v for k,v in board.items() if k not in ("chosen_move", "ap_seen_step", "step")}
    snapshot["nodes"] = [{k:v for k,v in row.items() if k != "last_seen_step"}
                         for row in board.get("nodes", [])]
    return snapshot


def _resources(hud):
    return {k:getattr(hud,k,None) for k in ("floor","ap","life","life_max","shield","hope","ingots",
                                           "relic_count","box_count","box_cap","appraisal")}


def load_order(ctx, page, board, decision):
    """Keep one explicit hop only across the verified movement panel, in memory."""
    choice = board.get("chosen_move") or {}
    mode = choice.get("mode")
    name = "徒步跋涉" if mode == "walk" else mode
    pending = decision.pending
    if (not active(ctx) or not name or not pending or pending.kind != "move_mode"
            or not ctx.llm_session.get("id") or type(ctx.llm_session.get("turns")) is not int
            or not choice.get("target") or not choice.get("dst")
            or type(choice.get("expect_cost")) is not int
            or pending.target != name or pending.data.get("want") != name
            or board.get("step") != ctx.step or board.get("run_id") != ctx.state.run_id
            or board.get("issues") or not board.get("coverage", {}).get("complete")
            or not page.hud or type(page.hud.ap) is not int or board.get("ap") != page.hud.ap):
        return None
    uses = None
    if mode != "walk":
        rows = [m for m in board["movement"]["items"] if m.get("name") == mode]
        if (len(rows) != 1 or not rows[0].get("usable")
                or type(rows[0].get("uses_left")) is not int or rows[0]["uses_left"] <= 0):
            return None
        uses = rows[0]["uses_left"]
    return dict(step=ctx.step, name=name, uses=uses, hud=_resources(page.hud),
                session=ctx.llm_session["id"], turns=ctx.llm_session["turns"],
                board=deepcopy(_board_key(board)), choice=deepcopy(choice))


def bind_order(env, ctx, page, verified):
    order = getattr(env,"move_order", None)
    env.move_order = None
    ctx.move_order = None
    p = ctx.state.pending
    if (not order or not active(ctx) or not verified or not p or p.kind != "move_mode"
            or ctx.state.run_id != order["board"]["run_id"] or page.kind != T.PageKind.MAP
            or ctx.llm_session.get("id") != order["session"] or ctx.llm_session.get("turns") != order["turns"]
            or not 1 <= ctx.step - order["step"] <= 8 or not page.hud
            or p.target != order["name"] or p.data.get("want") != order["name"]
            or any(value is not None and order["hud"].get(key) != value
                   for key,value in _resources(page.hud).items())):
        return
    ctx.move_order = order


def equipment(ctx, choices):
    order = getattr(ctx,"move_order", None)
    if not order or ctx.state.pending.data.get("stage") != "open" or ctx.state.pending.data.get("sets"):
        return None
    matches = [r for r in choices if r["kind"] == "set_move_mode" and r["target"] == order["name"]]
    if len(matches) == 1:
        c = matches[0]
        if (c.get("terms", {}).get("want") == order["name"] and not c.get("cost")
                and c.get("details", {}).get("loaded") is False
                and c.get("details", {}).get("uses_left") == order["uses"]):
            return c
    return None


def rebind(ctx, page, board, choices):
    order = getattr(ctx,"move_order", None)
    if not order:
        return None
    data = ctx.state.pending.data
    # An already-loaded item goes straight to closing without a SET_MOVE_MODE.
    already_loaded = ("sets" not in data and data.get("opens") == 1
                      and data.get("reverified") is False and order["uses"] is not None)
    if (data.get("stage") != "closing" or not (already_loaded or data.get("sets") == 1)
            or data.get("loaded_name") != order["name"] or data.get("loaded_uses") != order["uses"]
            or page.hud.move_mode != ("walk" if order["name"] == "徒步跋涉" else "item")
            or order["hud"] != _resources(page.hud) or order["board"] != _board_key(board)):
        return None
    matches = [r for r in choices if r["kind"] == "select_node"
               and dict(r["terms"],target=r["target"]) == order["choice"]]
    return matches[0] if len(matches)==1 else None


def select(g,view,ctx,req,page):
    from guide.decisions import decide
    from .inventory_context import build
    board = map_context.snapshot(g,view,ctx,req,direct=True)
    board.update(step=ctx.step,run_id=ctx.state.run_id,planning="agent")
    _compare_hunt(ctx, req, board)
    board["partial_movers"] = policy.partial_movers(ctx)
    board["excluded_movers"] = sorted(policy.ambiguous_movers(ctx)-board["partial_movers"].keys())
    ctx.llm_map = board
    inventory = build(ctx,page)
    gaps = llm_decision._map_gaps(ctx.state,board,inventory)
    if gaps:
        return None,gaps
    choices,legs = options(g,req,board)
    if not choices:
        raise ValueError("没有已核实的移动方式或落点。")
    match = rebind(ctx, page, board, choices)
    if match:
        leg = legs[match["id"]]
        board["chosen_move"] = dict(match["terms"], target=match["target"])
        ctx.llm_route = dict(why="装载后全图、落点、费用和余次未变，继续原选择。",
                             script_from=ctx.move_order["step"])
        return T.RoutePlan(legs=[leg],end="agent",ap_used=leg.ap,ap_left=req.ap-leg.ap),[]
    data = llm_decision.packet(ctx,page,"整层路线 行动力 出口。依据攻略自主比较各首步的后续可行路线。遍历全图节点、连线、门、居民、实托邦、预测和全部零件，逐次扣次数、费用和步数，核算被动联动、回程、首领战力、结局预留和追猎损失。未知收益单列，选净收益最高路线的第一步。",
                               choices,board,inventory=inventory)
    reply = decide(data,session=ctx.llm_session)
    ctx.reply_received = time.perf_counter()
    if reply["choice"]=="STOP":
        raise ValueError(reply["why"])
    leg = legs[reply["choice"]]
    selected = next(c for c in choices if c["id"] == reply["choice"])
    board["chosen_move"] = dict(selected["terms"], target=selected["target"])
    ctx.llm_route = ctx.llm_reply = reply
    return T.RoutePlan(legs=[leg],end="agent",ap_used=leg.ap,ap_left=req.ap-leg.ap),[]

"""文明开化 207 藏实录。只使用当前楼层已识别的节点与本局背包。"""
from bfpilot import civ_dlc1, route, types as T


def next_leg(ctx, floor, purpose="visit"):
    """Find the next physical leg from the current position. Reject stale shop/route records."""
    fm = ctx.state.floors.get(str(floor))
    plan = ctx.state.flags.get("plan_ahead") or {}
    if not fm or not fm.player_cell or plan.get("floor") != floor:
        return None
    here = fm.player_cell
    shop = ctx.state.flags.get("shop_here") or {}
    if shop.get("floor") == floor and shop.get("cell") and tuple(shop["cell"]) != here:
        return None
    origin = plan.get("origin")
    if not origin:
        return None
    src = tuple(origin)
    for leg in plan.get("legs") or []:
        dst = leg.get("cell")
        if not dst or len(dst) != 2:
            return None
        dst = tuple(dst)
        if src == here and dst != here:
            node = fm.nodes.get(T.cell_key(dst))
            if leg.get("purpose") == purpose and node and not node.visited:
                return here, node, leg.get("via")
            return None
        if dst != here and not getattr(fm.nodes.get(T.cell_key(dst)), "visited", False):
            return None
        src = dst
    return None


def whistle_saves_step(ctx, floor):
    from bfpilot import no_six_guard, policy_loot as loot
    if not civ_dlc1.applies(ctx) or not loot.holds(ctx, "果腹") or not no_six_guard.six_status(ctx).ok:
        return False
    step = next_leg(ctx, floor)
    if not step:
        return False
    here, node, via = step
    spec = T.MOVE_ITEMS["鸣笛"]
    return (via == "walk" and node.kind in (T.NodeKind.BATTLE, T.NodeKind.EMERGENCY)
            and route.in_item_range(spec, here, node.cell))


def keep_dog(ctx, floor):
    from bfpilot import policy_loot as loot
    if not civ_dlc1.applies(ctx):
        return False
    step = next_leg(ctx, floor)
    if not step:
        return False
    here, node, via = step
    if node.kind not in (T.NodeKind.SECRET_SHOP, T.NodeKind.STRANGE_SHOP):
        return False
    movers = loot._soon_movers(ctx)
    def reaches(spec, goal):
        return T.item_can_target(spec, goal.kind) and route.in_item_range(spec, here, goal.cell)
    if not any(name == via and reaches(spec, node) for name, spec in movers):
        return False
    fm = ctx.state.floors[str(floor)]
    return not any(m.kind == T.NodeKind.WISH and not m.visited and
                   any(reaches(spec, m) for _, spec in movers) for m in fm.nodes.values())


def free_concept_entry(ctx, floor, keys):
    """At zero AP, only accept an already planned, legal item hop with a proven last charge."""
    from bfpilot import policy_loot as loot
    if not civ_dlc1.applies(ctx) or not loot.holds(ctx, "果腹") or ctx.state.flags.get("parts_partial"):
        return False
    step = next_leg(ctx, floor)
    if not step:
        return False
    here, node, via = step
    spec = loot.move_spec(via or "")
    if not spec or not loot._soon_kind_ok(node.kind, keys) or not T.item_can_target(spec, node.kind):
        return False
    charges = [p.uses_left if p.uses_left is not None else spec.uses for p in ctx.state.parts
               if loot.same_name(p.name, via)]
    return bool(charges and all(n == 1 for n in charges) and route.in_item_range(spec, here, node.cell))


def bag_at_last_shop(ctx, floor):
    from bfpilot import policy_shop
    if not civ_dlc1.applies(ctx) or floor != policy_shop.run_last_floor(ctx):
        return False
    cap, count = ctx.state.box_cap, ctx.state.box_count
    if cap is None or count is None or count >= cap or not (ctx.state.flags.get("plan_ahead") or {}).get("confirmed_exit"):
        return False
    step = next_leg(ctx, floor, purpose="exit")
    return bool(step and step[1].kind == T.NodeKind.BOSS)


def spare_spring(ctx, floor):
    """Use the scarce free slot for reach when a regular last-charge move is already available."""
    from bfpilot import civ_inventory, policy_loot as loot
    st = ctx.state
    if (floor not in (3, 4, 5) or st.target_ending not in ("II", "IV") or not loot.holds(ctx, "果腹")
            or st.box_cap is None or st.box_count != len(st.parts) or st.box_cap - st.box_count > 2
            or st.flags.get("parts_partial") or civ_inventory.census(ctx)["fullmap"]):
        return False
    return any(p.uses_left == 1 and (sp := loot.move_spec(p.name)) and "ALL" in sp.targets
               and sp.pattern in ("line", "manhattan", "cross", "chebyshev") for p in st.parts)

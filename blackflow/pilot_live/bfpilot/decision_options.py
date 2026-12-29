"""Give the model complete, executable alternatives from the current screen.

The first decision stays intact. Replays use private state and never renumber
screen actions. The engine still vets each choice and rechecks the screen.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import logging

from bfpilot import types as T

_LOG = logging.getLogger(__name__)
_LIMIT = 5


def _sandbox(ctx):
    # Keep the read-only guides / SQLite handle. Recruit ranking writes to
    # state.flags, so even the baseline must run on a separate copy.
    return replace(ctx, state=deepcopy(ctx.state), config=deepcopy(ctx.config), vars=deepcopy(ctx.vars))


def _row(page, rows, decision, kind):
    a = decision.action
    if (decision.kind != T.DecisionKind.ACT or not a or a.kind != kind
            or not a.target or not a.script or not a.xy or min(a.xy) <= 0
            or a.safety not in (T.Safety.OK, T.Safety.COSTLY)):
        return None
    # Only accept a real on-screen action, with its original guards and price.
    matches = [x for x in page.actions if x.kind == kind and x.xy == a.xy]
    if matches != [a]:
        return None
    visible = [r for r in rows if r.xy == a.xy]
    if len(visible) != 1:
        return None
    row = visible[0]
    name = getattr(row, "name", None) or getattr(row, "label", None) or getattr(row, "title", None)
    return row if name == a.target and name != "?" else None


def _same_plan(replay, proposed):
    return all(getattr(replay, k) == getattr(proposed, k) for k in
               ("kind", "action", "pending", "clear_pending", "expect", "memo", "score", "cites"))


def _peers(page, ctx, first, rows, policy):
    """Break ties by iteration order only. Keep every competing card in view."""
    a = first.action
    for i, row in enumerate(rows):
        if row.xy == a.xy:
            continue
        test = deepcopy(page)
        items = test.payload.cards if a.kind == T.ActKind.PICK_CARD else test.payload.entries
        items.insert(0, items.pop(i))
        d = policy(test, _sandbox(ctx))
        if (_row(page, rows, d, a.kind) is row and d.cites == first.cites
                and d.score == first.score and d.expect == first.expect):
            yield row, d


def _loot(page, ctx, first, row):
    from bfpilot import policy_loot as loot
    if ctx.state.pending or page.payload.box_overloaded or row.verb != "收下":
        return
    for other, d in _peers(page, ctx, first, page.payload.entries, loot.decide_loot):
        if other.kind == row.kind and other.verb == row.verb and not d.action.cost:
            yield d


def _recruit(page, ctx, first, row):
    from bfpilot import recruit_eligibility as eligibility
    rp, pending = page.payload, ctx.state.pending
    if (rp.detail_name or rp.confirm_xy or not first.pending or first.pending.kind != "recruit"
            or first.pending.data.get("initial") or first.pending.data.get("promotion")
            or ctx.state.flags.get("pending_next_op_relic")
            or pending and (pending.kind != "recruit" or pending.target or pending.data.get("picked"))):
        return

    def tier(card):
        if (card.promoted or card.lacking_hope or card.random_direct or card.suspect_ocr
                or card.hope is None or card.level is None):
            return None
        stars = eligibility.card_rarity(ctx, card.name, getattr(card, "rarity", None))
        if stars and (card.temp or stars in (4, 6)):
            return stars, card.temp, card.hope, card.level
        return None

    group = tier(row)
    if not group:
        return
    for other, d in _peers(page, ctx, first, rp.cards, eligibility.decide_recruit):
        if (tier(other) == group and d.pending and d.pending.kind == "recruit"
                and d.pending.target == other.name and d.pending.data.get("picked")
                and not d.pending.data.get("initial") and not d.pending.data.get("promotion")
                and d.pending.data.get("cls") == first.pending.data.get("cls")):
            yield d


def _ranked(page, ctx, first, field, policy):
    """Ask the original policy what else it would buy or take at this price."""
    test = deepcopy(page)
    rows = getattr(test.payload, field)
    winner = first.action
    while len(rows) > 1:
        rows[:] = [r for r in rows if r.xy != winner.xy]
        d = policy(deepcopy(test), _sandbox(ctx))
        row = _row(page, rows, d, winner.kind)
        if row is None or d.clear_pending != first.clear_pending or d.expect != first.expect:
            break
        yield row, d
        winner = d.action


def _shop(page, ctx, first, row):
    from bfpilot import policy_loot as loot, policy_shop as shop
    sp = page.payload
    if ctx.state.pending or sp.tab != "buy" or sp.ingots is None:
        return
    ranked = {it.xy: score for it, score, *_ in shop.wants(sp, ctx, page)}
    must = loot.profile_must_buy(ctx)

    def ordinary(item, d):
        p = d.pending
        return (item.status == "ok" and not item.sell and item.affordable is not False
                and type(item.price) is int and 0 < item.price <= sp.ingots
                and d.action.cost == {"ingots": item.price} and "R-SH-04" in d.cites
                and not any(str(c).startswith("USER-") for c in d.cites)
                and loot.key(item.name) not in must and ranked.get(item.xy) == d.score
                and shop.BUY_MIN_SCORE <= d.score < shop.CRITICAL_SCORE
                and p and p.kind == "buy" and p.target == item.name and p.data.get("price") == item.price
                and p.data.get("stage") == "tapped"
                and p.data.keys() <= {"stage", "price", "name", "ingots_before", "keep_ingots", "capped"})

    if not ordinary(row, first):
        return
    for item, d in _ranked(page, ctx, first, "items", shop.decide_shop):
        if not ordinary(item, d) or d.memo != first.memo:
            break
        if d.pending.data.get("keep_ingots", 0) >= first.pending.data.get("keep_ingots", 0):
            yield d


def _pick(page, ctx, first, row):
    from bfpilot import policy_loot as loot
    pending, cards = ctx.state.pending, page.payload.cards
    # On entering from battle loot, target names the "抉择" tile, not a card.
    if (pending and (pending.kind != "loot_pick"
                     or pending.target and pending.data.get("from") != "loot")
            or page.payload.n != len(cards) or ctx.state.flags.get("orange_outer_spare")
            or (free := loot.box_free_of(ctx)) is not None and free <= 0):
        return
    # An override can already be first by score, in which case it has no cite.
    for rule in loot.pdget(ctx, "loot_pick_overrides", []) or []:
        if all(any(loot.same_name(c.name, rule.get(k, "")) for c in cards) for k in ("prefer", "over")):
            return
    must = loot.profile_must_buy(ctx)

    def ordinary(card, d):
        return (d.score is not None and 30 < d.score < 85 and not d.action.cost
                and loot.key(card.name) not in must and not card.name.endswith("新典训")
                and not any(str(c).startswith(("USER-", "C01-57", "loot_pick_overrides")) for c in d.cites))

    if not ordinary(row, first):
        return
    ranked = {a.label: a for a in first.alternatives}
    for card, d in _ranked(page, ctx, first, "cards", loot.decide_loot_pick):
        alt = ranked.get(card.name)
        if not ordinary(card, d) or not alt or alt.score != d.score:
            break
        # The filtered comparison would number cards differently. Describe the
        # item using the evaluation made on the full, original screen.
        d.reason = alt.why_not or f"可选「{card.name}」"
        yield d


def _event(page, ctx, first, row):
    from bfpilot import policy_events as events
    ev = page.payload
    # This scene's two free resource gains have been checked against the event table.
    rewards = {"唱一首摇篮曲": "获得10源石锭", "帮它梳理绒毛": "获得3希望"}
    if (ev.title != "桑尼的邀请" or ctx.state.pending or ctx.state.flags.get("event_battle_commit")
            or ev.confirm_xy or ev.maybe_more_below or any(o.selected for o in ev.options)
            or len(ev.options) != 2 or {o.title: events.norm(o.effect) for o in ev.options} != rewards
            or not first.pending or first.pending.kind != "event" or first.pending.data.get("memo")):
        return
    other = next(o for o in ev.options if o is not row)
    info = events.identify(ev, ctx)
    table = events.table_row(info, other.title)
    if (not table or table.kind not in ("conditional", "default") or table.battle
            or events.norm(other.title) in events.never_options(
                info["policy"], ctx, events.event_vars(info["policy"], ev, ctx), info["table"])
            or events.gate(other.title, ev, ctx) != T.Safety.OK):
        return
    # Reuse the normal event tap and confirmation state machine on the full page.
    d = events.option_decision(page, ev, ctx, other.title, f"「{other.title}」可{other.effect}", ["events_all"])
    if (_row(page, ev.options, d, first.action.kind) is other and d.pending
            and d.pending.target == other.title and d.expect == first.expect and not d.action.cost):
        d.memo.update(deepcopy(first.memo))
        yield d


def _alternatives(page, ctx, first):
    kind = page.kind
    if kind == T.PageKind.SHOP:
        from bfpilot.policy_shop import decide_shop as policy
        action, rows, expand = T.ActKind.BUY, page.payload.items, _shop
        if first.action.kind == T.ActKind.LEAVE:
            if (page.payload.tab != "buy" or ctx.state.pending and ctx.state.pending.kind != "hop"
                    or not _same_plan(policy(deepcopy(page), _sandbox(ctx)), first)):
                return
            d = policy(deepcopy(page), _sandbox(ctx), compare_training=True)
            item = _row(page, rows, d, action)
            if (item and item.status == "ok" and not item.sell and "F1-TRAINING-OPTION" in d.cites
                    and d.pending and d.pending.kind == "buy" and d.pending.target == item.name
                    and d.pending.data.get("gap", {}).get("fill") == "promote"
                    and d.action.cost == {"ingots": item.price}):
                yield d
            return
    elif kind == T.PageKind.RECRUIT:
        from bfpilot.recruit_eligibility import decide_recruit as policy
        action, rows, expand = T.ActKind.PICK_CARD, page.payload.cards, _recruit
    elif kind == T.PageKind.LOOT:
        from bfpilot.policy_loot import decide_loot as policy
        action, rows, expand = T.ActKind.TAKE, page.payload.entries, _loot
    elif kind == T.PageKind.LOOT_PICK:
        from bfpilot.policy_loot import decide_loot_pick as policy
        action, rows, expand = T.ActKind.PICK_ONE, page.payload.cards, _pick
    elif kind == T.PageKind.EVENT:
        from bfpilot.policy_events import decide_event as policy
        action, rows, expand = T.ActKind.EVENT_OPTION, page.payload.options, _event
    else:
        return
    row = _row(page, rows, first, action)
    if row is None or len(rows) < 2 or len({r.xy for r in rows}) != len(rows):
        return
    if not _same_plan(policy(deepcopy(page), _sandbox(ctx)), first):
        return
    yield from expand(page, ctx, first, row)


def options(page: T.Page, ctx: T.Ctx, proposed: T.Decision) -> list[T.Decision]:
    """Always keep the original proposal, including a STOP or a confirmation."""
    if proposed.kind != T.DecisionKind.ACT or not proposed.action:
        return [proposed]
    from . import agent_actions
    if agent_actions.active(ctx):
        if not hasattr(ctx, "agent_menu"):
            agent_actions.dispatch(page,ctx)
        return agent_actions.alternatives(page,ctx,proposed)
    choices = [proposed]
    try:
        for d in _alternatives(deepcopy(page), _sandbox(ctx), proposed):
            if any(d.action.target == p.action.target or d.action.script == p.action.script for p in choices):
                continue
            d.policy = d.policy or proposed.policy
            choices.append(d)
            if len(choices) >= _LIMIT:
                break
    except Exception:
        _LOG.debug("无法复核备选动作，保留原决定", exc_info=True)
        return [proposed]
    return choices

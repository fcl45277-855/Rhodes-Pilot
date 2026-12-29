"""Build choices from observed controls. No scores, policy ordering or model-supplied taps."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
import re

from . import types as T, safety
from .types import ActKind as A, PageKind as P, DecisionKind as D, Expect, Pending


def active(ctx):
    return (getattr(ctx, "llm_session", None) or {}).get("mode") in ("agent", "local", "responses")


def act(a, *, memo=None, pending=None, clear=False, expect=None, label=None):
    if label:
        a = replace(a, label=label)
    return T.Decision(
        D.ACT,
        action=a,
        reason=a.label,
        cites=["LLM"],
        policy="agent",
        pending=pending,
        clear_pending=clear,
        memo=memo or {},
        expect=expect,
    )


def actions(page, *kinds):
    for a in page.actions:
        if (
            a.kind in kinds
            and a.script
            and a.safety in (T.Safety.OK, T.Safety.COSTLY)
            and (a.kind == A.SCROLL or (a.xy and min(a.xy) > 0))
        ):
            yield a


def one(page, kind, row):
    hits = [a for a in actions(page, kind) if a.xy == row.xy]
    return hits[0] if len(hits) == 1 else None


def register(ctx, decisions):
    from .engine import stop

    items = []
    used = set()
    for d in decisions:
        if not d or d.kind != D.ACT or not d.action:
            continue
        key = (d.action.kind, d.action.script, d.pending.target if d.pending else d.action.target)
        if key in used:
            continue
        used.add(key)
        items.append(d)
    ctx.agent_menu = items
    if not items:
        return stop("没有能核实目标和消耗的操作，暂停交给玩家。", cites=["LLM"])
    # An envelope for engine.step. review must replace this with a fresh model reply.
    return items[0]


def compare_detour(ctx, proposed):
    """Keep the model's route selectable alongside a possible 小八界 jump."""
    alt = deepcopy(ctx.agent_detour)
    if not alt.action:
        return
    normal = deepcopy(proposed)
    normal.action = replace(normal.action, label="沿刚选的路线前进 · " + normal.action.label)
    alt.action = replace(alt.action, label="改用小八界 · " + alt.action.label)
    alt.memo.update({"flags.plan_ahead": None, "flags.floor_plan": None})
    ctx.agent_menu = [normal, alt]


def usable(name):
    return bool(name and name.strip() and "?" not in name and "？" not in name and name != "未知零件")


def cards(page, ctx):
    from . import policy_opening as opening

    p, pen = page.payload, ctx.state.pending
    prev = pen if pen and pen.kind == "card" and pen.data.get("step") == p.step else None
    if prev and prev.target and prev.data.get("picked"):
        row = next((r for r in p.options if r.name == prev.target), None)
        if not row or not opening.selected_is(p, row, prev.data):
            return
        a = opening._confirm_action(page, p, prev.target)
        if a:
            memo = {}
            if "分队" in p.step:
                ch = opening.squad_choice(p, ctx, opening._scan(ctx, p.step))
                ch.key = opening.PF.squad_key_of(prev.target, ch.facts.get("levels") or {})
                ch.report, ch.reason = {}, "模型选择" + prev.target
                memo = opening._squad_confirm_memo(ctx, ch)
            yield act(
                a,
                clear=True,
                memo={
                    **memo,
                    opening._memo_key(p.step): prev.target,
                    "flags._card_confirm": {
                        "step": p.step,
                        "target": prev.target,
                        "tries": 1,
                        "at": ctx.step,
                    },
                    "flags._card_scan": None,
                },
            )
    for r in p.options:
        a = one(page, A.CHOOSE_CARD, r)
        if (
            a
            and usable(r.name)
            and not (prev and r.name == prev.target)
            and not re.search("未解锁|尚未开放", r.desc or "")
        ):
            yield act(
                a,
                pending=Pending(
                    "card",
                    r.name,
                    {"step": p.step, "agent_card": True, "picked": True, "desc": r.desc, "xy": list(r.xy)},
                    ttl=3,
                ),
                expect=Expect(kinds=[P.CARDS]),
            )
    if "分队" in p.step:
        for gesture, label in (("squad_drag_left", "向右查看更多分队"), ("squad_drag_right", "向左查看分队")):
            if gesture in T.SWIPES:
                yield act(
                    opening._swipe(gesture, label, opening=True), clear=True, expect=Expect(kinds=[P.CARDS])
                )
        return
    swipes = list(actions(page, A.SCROLL))
    # Four complete cards fill the viewport even when the right-edge hint is missing.
    if ("招募组合" in p.step and len(p.options) >= 4 and "cards_left" in T.SWIPES
            and not any(a.target == "cards_left" for a in swipes)
            and not any(r.name == "随心所欲" for r in p.options)):
        swipes.append(opening._swipe("cards_left", "左滑查看其余招募组合", opening=True))
    for a in swipes:
        yield act(a, clear=True, memo={"flags.agent_card_page": p.step})
    if ctx.state.flags.get("agent_card_page") == p.step and "cards_right" in T.SWIPES:
        yield act(opening._swipe("cards_right", "往回看卡片", opening=True), clear=True)


def tickets(page, ctx):
    from . import policy_opening as opening, policy_ops as ops

    special = page.kind == P.SPECIAL_RECRUIT
    rows = [r for r in page.payload.tickets if not r.used and r.xy and usable(r.name)]
    chosen = ops.pending_of(ctx, "recruit") if special else None
    selected = None
    if chosen and chosen.data.get("special_selected"):
        # The highlighted card shifts its OCR centre by 1 px. Tapping it again
        # deselects the ticket. Require a unique nearby slot with the same name.
        slot = chosen.data.get("slot")
        matches = [
            r for r in rows
            if r.name == chosen.data.get("ticket")
            and isinstance(slot, (tuple, list)) and len(slot) == 2
            and all(isinstance(k, (int, float)) and abs(x-k) <= 6 for x, k in zip(r.xy, slot))
        ]
        if len(matches) == 1:
            selected = matches[0]
            d = ops.decide_special_recruit(page, ctx)
            if d.action and d.action.kind == A.USE_TICKET:
                yield d
    for t in rows:
        a = one(page, A.USE_TICKET, t)
        if not a:
            continue
        data = dict(ticket=t.name, cls=ops.ticket_class(t.name))
        if special:
            if t is selected:
                continue
            data.update(special_selected=True, source="special", slot=list(t.xy))
        else:
            data.update(initial=True, remaining=[ops.ticket_class(r.name) for r in rows if r is not t])
        yield act(
            a, pending=Pending("recruit", "", data, ttl=3), memo={} if special else opening.init_reset_memo()
        )
    for a in actions(page, A.LEAVE):
        yield act(a, clear=True)


def empty_recruit_scroll(page, ctx, eligible):
    """Continue a verified forward search through pages with no eligible pick."""
    p = page.payload
    if (not p.more_drag or p.detail_name or not eligible or len(eligible) > 2
            or any(d.action.kind != A.SCROLL or d.action.cost for d in eligible)):
        return None
    forward = [d for d in eligible if d.action.target == "recruit_more"]
    if len(forward) != 1:
        return None
    d = forward[0]
    if len(eligible) == 1 and not ctx.state.flags.get("agent_recruit_scrolled"):
        return d
    if not d.pending or any(x.action.target not in ("recruit_more","recruit_back") for x in eligible):
        return None
    previous = getattr(ctx.state, "pending", None)
    if not previous or previous.kind != "recruit" or previous.target:
        return None
    seen = previous.data.get("empty_forward_pages") or []
    names = [c.name for c in p.cards]
    if (not seen or len(seen) >= 4 or not names or names in seen or
            any(c.temp or c.random_direct or c.suspect_ocr or not c.name or "?" in c.name for c in p.cards)):
        return None
    return d


def recruits(page, ctx):
    from . import (
        policy_ops as ops,
        policy_opening as opening,
        recruit_eligibility as eligibility,
        recruit_systems,
    )

    p, st = page.payload, ctx.state
    pen = ops.pending_of(ctx, "recruit")
    base = dict(pen.data) if pen else {}
    if pen and pen.target:
        base = {
            k: v
            for k, v in base.items()
            if k in ("initial", "source", "cls", "ticket", "remaining", "special_selected")
        }
    initial = ops._is_initial(ctx)
    available = p.hope if p.hope is not None else st.hope
    reset = (
        opening.init_reset_memo()
        if initial
        else {"flags.recruit_scrolls": 0, "flags.recruit_back": 0, "flags.recruit_seen": {}}
    )
    reset["flags.agent_recruit_scrolled"] = None
    priority = recruit_systems.ending_ii_pick(p, ctx) or recruit_systems.vanguard_pick(p, ctx)
    gummy = None if priority else recruit_systems.gummy_pick(p, ctx)
    if gummy and gummy[0][0] == "recruit":
        priority = gummy
    elif gummy and not (pen and pen.target):
        seen = base.get("gummy_pages", [])
        names = [ops.base_name(c.name) for c in p.cards]
        forward = next(iter(actions(page, A.SCROLL)), None)
        if forward and names not in seen and len(seen) < 4:
            yield act(forward, label="翻页寻找古米", expect=Expect(kinds=[P.RECRUIT]),
                      pending=Pending("recruit", "", dict(base,gummy_pages=seen+[names]), ttl=5),
                      memo={"flags.agent_recruit_scrolled": True})
            return
    if priority:
        card = priority[0][1]
        if pen and pen.target and ops.same_op(card.name, pen.target):
            # The confirmation path has already checked the selected name and price.
            return
        if one(page, A.PICK_CARD, card):
            p = replace(p, cards=[card])
    if not (pen and pen.target) and recruit_systems.look_for_tocka(p,ctx):
        # Carry page fingerprints only within this ticket. Stop searching on a repeated page.
        seen = base.get("tocka_pages", [])
        names = [ops.base_name(c.name) for c in p.cards]
        forward = next(iter(actions(page, A.SCROLL)), None)
        if forward and names not in seen and len(seen) < 4 and not st.flags.get("recruit_back"):
            yield act(forward, label="翻页寻找冻河", expect=Expect(kinds=[P.RECRUIT]),
                      pending=Pending("recruit", "", dict(base,tocka_pages=seen+[names]), ttl=5),
                      memo={"flags.agent_recruit_scrolled": True})
            return
    cards = recruit_systems.medic_order(p.cards, ctx)
    if not initial and st.squad_name == "文明开化分队":
        cards = recruit_systems.civ_order(cards, ctx)
    for card in cards:
        a = one(page, A.PICK_CARD, card)
        if (
            not a
            or not usable(card.name)
            or card.lacking_hope
            or card.random_direct
            or card.suspect_ocr
            or type(card.hope) != int
            or card.hope < 0
            or (card.hope and (available is None or card.hope > available))
        ):
            continue
        name = ops.base_name(card.name)
        if pen and pen.target and ops.same_op(name, pen.target):
            continue
        promotion = bool(card.promoted and ops.in_squad(ctx, name))
        if (
            not recruit_systems.allows_name(ctx, name, temporary=card.temp)
            or eligibility._card_verdict(ctx, card, {}).blocked
            or (promotion and ops.is_e2(ctx, name))
        ):
            continue
        cls = base.get("cls") or ops.class_of(ctx, name)
        direct = bool(card.promoted and not promotion) or bool(
            initial and cls and opening.class_discount(ctx, cls) and ops.rarity(ctx, name) == 6
        )
        data = dict(
            base,
            picked=True,
            hope=card.hope,
            promotion=promotion,
            promoted=bool(card.promoted),
            direct=direct,
            temp=bool(card.temp),
            cls=cls,
            initial=initial,
            agent_pick=True,
            offer_level=card.level,
            offer_max=p.hope_max,
        )
        if initial:
            data["source"] = "initial"
        yield act(
            a,
            pending=Pending("recruit", name, data, ttl=3),
            memo=deepcopy(reset),
            expect=Expect(kinds=[P.RECRUIT]),
        )
        if priority and card is priority[0][1]:
            return
    if not initial and p.kept is not None and p.keep_cap is not None and p.kept < p.keep_cap:
        for a in actions(page, A.KEEP_TICKET):
            name = base.get("ticket") or (base.get("cls") or "") + "招募券"
            yield act(
                a,
                pending=Pending("ticket_keep", name, {"from": "recruit"}, ttl=3),
                memo={**reset, "flags." + ops.DOUBT_FLAG: {}},
                expect=Expect(kinds=[P.TICKET_KEEP]),
            )
    scroll_base = dict(base)
    seen = base.get("empty_forward_pages") or []
    if len(seen) < 4:
        scroll_base["empty_forward_pages"] = seen + [[c.name for c in p.cards]]
    for a in actions(page, A.SCROLL):
        yield act(
            a,
            expect=Expect(kinds=[P.RECRUIT]),
            pending=Pending("recruit", "", scroll_base, ttl=5),
            memo={"flags.agent_recruit_scrolled": True},
        )
    if st.flags.get("agent_recruit_scrolled") and "recruit_back" in T.SWIPES:
        yield act(
            ops.build_swipe("recruit_back", "招募列表往回翻"),
            pending=Pending("recruit", "", {k:v for k,v in base.items() if k != "empty_forward_pages"}, ttl=5),
            expect=Expect(kinds=[P.RECRUIT]),
        )


def rewards(page, ctx):
    from . import policy_loot as loot

    p = page.payload
    for e in getattr(p, "entries", []):
        a = one(page, A.TAKE, e)
        name = loot._entry_name(e.label)
        if not a or not usable(name) or loot.originite_like(e.label) or loot.forbidden_text_hit(name):
            continue
        if e.kind == "choice" or "抉择" in e.label:
            yield act(
                a,
                pending=Pending("loot_pick", name, {"from": "loot"}, ttl=3),
                expect=Expect(kinds=[P.LOOT_PICK]),
            )
        elif e.kind == "ticket" or "招募券" in e.label:
            cls = next((k for k in loot._OP_CLASSES if name.startswith(k + "招募券")), None)
            yield act(
                a,
                pending=Pending("recruit", "", dict(source="loot", cls=cls, ticket=name), ttl=4),
                expect=Expect(kinds=[P.RECRUIT, P.LOOT, P.TRIVIAL]),
            )
        elif e.verb == "收下":
            relic = e.kind == "relic" or (e.kind == "other" and loot._known_relic(name, ctx))
            yield act(a, memo={"relics_gain": name} if relic else {})
    for card in getattr(p, "cards", []):
        a = one(page, A.PICK_ONE, card)
        if (
            not a
            or not usable(card.name)
            or loot.originite_like(card.name)
            or loot.forbidden_text_hit(card.name)
        ):
            continue
        cat = loot.item_category(card.name, ctx, card.category)
        memo = {}
        if cat == "relic" or loot.key(card.name).endswith("-新典训"):
            memo["relics_gain"] = card.name
        for name in loot.pdget(ctx, "hope.next_op_relics.relics", []) or []:
            if name and name in card.name:
                memo["flags.pending_next_op_relic"] = name
        yield act(a, memo=memo, clear=True)
    for a in actions(page, A.LEAVE):
        yield act(a, clear=True)


def free_battle_reward(page, ctx, eligible):
    """One vetted button on the current loot row. Never choose a card or leave."""
    from . import policy_loot as loot

    row = page.payload
    if (page.kind != P.LOOT or not isinstance(row, T.LootPage)
            or row.leave_confirm_xy or row.leave_cancel_xy or row.box_overloaded
            or (page.hud and page.hud.box_overload)):
        return None
    takes = {d.action.xy: d for d in eligible if d.action.kind == A.TAKE
             and d.action.safety == T.Safety.OK and not d.action.cost}
    direct, picks, tickets = [], [], []
    for entry in row.entries:
        d = takes.get(entry.xy)
        if not d or d.action.target != entry.label:
            continue
        label = re.sub(r"\s+", "", entry.label)
        if (loot.forbidden_text_hit(label) or loot.originite_like(label)
                or any(x in label for x in loot._LOOT_REFUSE)
                or re.search(r"支付|消耗|花费|失去|扣除|代价|替换|交换|舍弃|放弃|诅咒|[-−－]\d", label)):
            continue
        if entry.verb == "选择" and d.pending and d.pending.kind == "loot_pick":
            if re.fullmatch(r'[“「"]?抉择[”」"]?(?:选择(?:一|1)(?:(?:个|件)(?:零件|收藏品|藏品)|张招募券))?', label):
                picks.append(d)
            continue
        if entry.verb != "收下":
            continue
        if re.fullmatch(r"(?:源石锭|目标生命(?:上限)?|护盾(?:值)?|希望|指挥经验)[×x+＋][1-9]\d*", label):
            direct.append((0, d))
        elif d.pending and d.pending.kind == "recruit":
            from .policy_shop import PROTOCOL_TICKETS
            cls = d.pending.data.get("cls")
            ticket = d.pending.data.get("ticket")
            roles = PROTOCOL_TICKETS.get(ticket)
            if ((cls and label.startswith(cls + "招募券"))
                    or (roles and d.pending.data.get("source") == "loot"
                        and re.fullmatch(ticket + "招募一个" + "或".join(roles)
                                         + r"干员(?:队伍中已有\d+名同类干员)?", label))
                    or label.startswith(("后方协调资深招募券", "前线作战资深招募券"))):
                tickets.append(d)
        elif name := d.memo.get("relics_gain"):
            # Require a real, beneficial effect. A positive tier alone can hide a drawback.
            canonical = loot.key(name)
            quoted = name in (f'“{canonical}”', f'「{canonical}」', f'"{canonical}"')
            ev = loot.relic_evals([canonical if quoted else name], page, ctx).get(canonical)
            if not ev or not ev.usage or ev.raw <= 0 or ev.risk:
                continue
            # The display name can include quotes. For these and for instant
            # bonuses require the complete screen description, including amounts.
            usage = "".join(ev.usage.split())
            if (quoted or ev.flags) and label != "".join(name.split()) + usage:
                continue
            if ev.flags and not (ev.flags == {"one_shot"} and all(
                    re.fullmatch(r"(?:希望|可携带干员|部署上限|目标生命上限|目标生命|护盾值|源石锭)\+[1-9]\d*", stat)
                    for stat in usage.split("，"))):
                continue
            if (not loot.forbidden_text_hit(canonical)
                    and all(value >= 0 for value, _ in ev.lines)
                    and not re.search(r"消耗|失去|扣除|代价|替换|交换|舍弃|[-−－]\d", ev.usage)
                    and loot.relic_values([name], page, ctx)[name][0] > 0):
                direct.append((1, d))
        elif page.hud and page.hud.box_count is not None and page.hud.box_cap is not None:
            part = loot._entry_name(entry.label)
            if (page.hud.box_count < page.hud.box_cap
                    and (part == "种子" or part in loot.NATURALS or loot.move_spec(part) is not None)):
                direct.append((2, d))
    if direct:
        chosen = min(direct, key=lambda item: item[0])[1]
    elif len(picks) == 1:
        chosen = picks[0]
    elif not picks and len(tickets) == 1:
        chosen = tickets[0]
    else:
        return None
    return replace(chosen, policy="free_battle_reward", cites=["R-L-04"],
                   reason="战利品快速领取 · " + chosen.action.label)


def event_choices(page, ctx, view, merged):
    from . import policy_events as events

    for opt in view.options:
        if not opt.title or opt.title in ("?", "？") or events.gate(opt.title, view, ctx) != T.Safety.OK:
            continue
        effect = events.norm(opt.effect or "")
        # The event database lists grey options too. 种子 is a 自然物,
        # not the similarly named 种荚 or a seed already planted in a shop.
        if view.title == "呼吸的红苔" and opt.title == "将种子埋在此处":
            count = page.hud.box_count if page.hud else None
            if count == 0 or not any(events.norm(p.name) == "种子" for p in ctx.state.parts):
                continue
        paid = re.search(r"(?:消耗|支付|花费|失去|付出)(\d+)(?:个)?源石锭", effect)
        if paid and (ctx.state.ingots is None or int(paid[1]) > ctx.state.ingots):
            continue
        memo = {}
        if view.title == "金色凝滞":
            memo["counters.safe_corner_picks"] = 1
        d = events.option_decision(
            page, view, ctx, opt.title, opt.effect or opt.title, ["LLM"], memo_on_confirm=memo, merged=merged
        )
        # A player can preselect the next round while the previous response is pending.
        # Offer only the verified preview transition. Giving still requires a fresh slot read.
        if (d.action and d.action.kind == A.EVENT_CONFIRM and view.title == "回滚文明"
                and opt.title == "继续赞助它" and opt.selected
                and re.search(r"你有[1-9][0-9]*个可供交换的收藏品", effect)
                and [o.title for o in page.payload.options if o.selected] == [opt.title]
                and d.action.meta.get("selected") == opt.title):
            d.action = replace(d.action, label="确认继续赞助它，查看可交换藏品")
            yield d
            continue
        if not d.action or not d.pending or d.pending.target != opt.title:
            continue
        if d.action.kind == A.SCROLL:
            # An off-screen choice must be relocated and verified before tapping.
            d.action = replace(d.action, label=f"翻页找「{opt.title}」 {opt.effect}", target=opt.title)
        elif d.action.kind != A.EVENT_OPTION:
            continue
        d.memo["flags.seen_event_" + view.title] = ctx.state.floor
        yield d


def shop_choices(page, ctx, visit, extra, clear, multi, node):
    from . import policy_shop as shop, policy_loot as loot
    from .appraisal import shop_can_inspect

    sp = page.payload
    cash = sp.ingots if sp.ingots is not None else page.hud.ingots
    floor = page.hud.floor or ctx.state.floor
    if shop_can_inspect(page) and not ctx.state.pending:
        yield act(T.Action(kind=A.OPEN_BOX, label="查看零件箱逐件估价并返回商店", target="parts",
                           script="parts", safety=T.Safety.OK), expect=Expect(kinds=[P.SHOP]))
    if sp.tab == "sell":
        visit.update(
            sell_checked_count=page.hud.box_count if page.hud else None,
            sell_checked=True,
            sold_since_seen=[],
            sell_seen=[
                [i.name, i.price] for i in sp.items if i.sell and i.status == "ok" and i.price is not None
            ],
        )
    # Refresh preserves the shelf offset. After a resume the upper-left
    # investment slot showing a priced item identifies the lower shelf.
    lower_shelf = (sp.kind == "strange" and not sp.next_row and
                   any(it.xy and 485 <= it.xy[0] <= 530 and 230 <= it.xy[1] <= 275
                       and it.price is not None for it in sp.items))
    if sp.tab == "buy" and (visit.get("rows_scrolled") or lower_shelf):
        from . import policy_ops
        back = policy_ops.build_swipe("shop_rows_down", "货架 下滑返回上排")
        memo = deepcopy(extra)
        memo["flags.shop_visit"] = dict(deepcopy(visit), rows_scrolled=False)
        yield act(back, memo=memo, clear=clear)
    for a in actions(page, A.BUY, A.SELL, A.LEAVE, A.SHOP_TAB, A.REFRESH, A.PLANT, A.SCROLL):
        if (a.kind == A.LEAVE and sp.tab == "buy" and sp.sell_tab_xy and page.hud
                and page.hud.box_count is not None and page.hud.box_cap is not None
                and page.hud.box_count > page.hud.box_cap
                and visit.get("sell_checked_count") != page.hud.box_count
                and any(t.kind == A.SHOP_TAB and t.meta.get("tab") == "sell" for t in page.actions)):
            continue
        memo = deepcopy(extra)
        current = deepcopy(visit)
        pend = expected = None
        if a.kind in (A.BUY, A.SELL):
            sell = a.kind == A.SELL
            matches = [it for it in sp.items if it.xy == a.xy and it.name == a.target and it.status == "ok"]
            if len(matches) != 1 or (sp.tab == "sell") != sell:
                continue
            it = matches[0]
            if not sell and sp.kind == "secret" and page.hud:
                used, limit = page.hud.box_count, page.hud.box_cap
                needed = 4 if it.name == "多生苔藓" else 1
                if used is not None and limit is not None and used + needed > limit:
                    # Stay in the shop and sell first. A later discard earns nothing.
                    continue
            if (
                not usable(it.name)
                or type(it.price) != int
                or it.price < 0
                or cash is None
                or loot.originite_like(it.name)
                or (
                    not sell
                    and (
                        it.price > cash
                        or it.affordable is False
                        or loot.forbidden_text_hit(it.name)
                        or ctx.state.flags.get("no_effect_" + loot.key(it.name))
                    )
                )
            ):
                continue
            data = dict(name=it.name, price=it.price, stage="tapped", ingots_before=cash)
            if sell and multi:
                data["sell3_before"] = shop.sell3_count(ctx, node)
            if not sell and floor == 1 and sp.kind == "strange":
                data["capped"] = True
            pend = Pending(a.kind.value, it.name, data, ttl=2)
            expected = Expect(kinds=[P.SHOP_CONFIRM])
        elif a.kind == A.SHOP_TAB:
            if a.meta.get("tab") == sp.tab:
                continue
        elif a.kind == A.REFRESH:
            if sp.refresh_cost is None or cash is None or not 0 <= sp.refresh_cost <= cash:
                continue
            current.update(
                refreshes=int(current.get("refreshes", 0)) + 1, redeem_refresh=False
            )
            memo[f"counters.shop_refresh_f{floor}_{sp.kind}"] = 1
        elif a.kind == A.PLANT:
            count = sum("种子" in name for name in shop._held_now(ctx, visit))
            if count <= (extra.get("inv_plant") or {}).get("count", 0) and (
                ctx.state.parts or "inv_plant" in extra
            ):
                continue
            pend = Pending("plant", data={}, ttl=8)
        elif a.kind == A.LEAVE:
            current = None
        elif a.kind == A.SCROLL:
            current["rows_scrolled"] = True
        memo["flags.shop_visit"] = current
        choice = act(a, memo=memo, pending=pend, clear=clear and pend is None, expect=expected)
        yield choice
        if a.kind == A.LEAVE:
            deposit = shop._jinwu_deposit_instead_of_leave(deepcopy(choice), page, ctx)
            bank = shop.BK.shop_hook(deposit, page, ctx)
            if bank.action and bank.action.kind in (A.BANK_RESERVE, A.INVEST_DEPOSIT):
                yield bank


def seeds(page, ctx):
    p, pen = page.payload, ctx.state.pending
    previous = pen.data if pen and pen.kind == "plant" else {}
    if previous.get("pressed") == "确认培育":
        return
    for a in actions(page, A.PLANT, A.CANCEL):
        if a.kind == A.CANCEL:
            yield act(a, clear=True)
            continue
        if p.stock is None or p.count is None or p.stock < 1 or not 1 <= p.count <= p.stock:
            continue
        if (p.count == 1 and a.target in ("最少", "减一")) or (
            p.count == p.stock and a.target in ("加一", "最多")
        ):
            continue
        data = dict(pressed=a.target, count_before=p.count, stock_before=p.stock, plant_step=ctx.step)
        yield act(a, pending=Pending("plant", data=data, ttl=8))


def forward(page, ctx):
    from . import policy_ops as ops

    fs = page.payload
    known = {int(i): n for i, n in (ctx.state.flags.get("forward_verified_names") or {}).items()}
    hints = {i: n for n, i in (getattr(fs, "avatar_names", None) or {}).items() if n != "?"}
    selected = getattr(fs, "selected_name", None)
    if selected and fs.selected_index:
        known[fs.selected_index] = selected
    for a in actions(page, A.AVATAR, A.CANCEL, A.CONFIRM):
        if a.kind == A.CANCEL:
            yield act(a, clear=True, memo={"flags.forward_step_avatar": None})
        elif a.kind == A.AVATAR:
            i = a.meta["index"]
            if fs.occupied_indices and i not in fs.occupied_indices or i == fs.selected_index:
                continue
            name = known.get(i) or hints.get(i)
            yield act(
                a,
                pending=Pending("forward_step", known.get(i, ""), {"idx": i, "inspect": True}, ttl=3),
                label=f"查看头像#{i} {name or '待识别'}",
                memo={"flags.forward_step_avatar": None},
            )
        elif (
            selected
            and fs.selected_index
            and fs.selected_elite in (0, 1)
            and any(
                not op.away and ops.same_op(op.name, selected) and not op.promoted for op in ctx.state.squad
            )
        ):
            previous = ops.pending_of(ctx, "forward_step")
            if previous and (
                previous.data.get("idx") != fs.selected_index
                or previous.target
                and not ops.same_op(previous.target, selected)
            ):
                continue
            yield act(
                a,
                label=f"确认派遣 {selected} 精{fs.selected_elite}",
                clear=True,
                memo={
                    "squad": ops._squad_update(ctx, selected, away=True),
                    "flags.forward_step_send": selected,
                    "flags.forward_step_floor": ctx.state.floor,
                    "flags.forward_step_avatar": None,
                },
            )


def hire(page, ctx):
    from . import policy_ops as ops, recruit_systems
    from .llm_decision import same_point

    hp = page.payload
    pending = ops.pending_of(ctx, "hire")
    cash = page.hud.ingots if page.hud.ingots is not None else ctx.state.ingots
    if pending and pending.target:
        rows = [r for r in hp.cards if r.name == pending.target]
        row = rows[0] if len(rows) == 1 else None
        if (row and row.price_state == "ok" and row.price is not None
                and row.price == pending.data.get("price")
                and (row.price == 0 or cash is not None and 0 < row.price <= cash)
                and hp.left != 0 and hp.left == pending.data.get("left", hp.left)
                and hp.keeper == pending.data.get("keeper", hp.keeper)
                and same_point(row.xy, pending.data.get("slot", row.xy))
                and recruit_systems.allows_name(ctx, row.name)):
            d = ops.decide_hire(page, ctx)
            if d.action and d.action.kind == A.HIRE_CONFIRM:
                d.action = replace(d.action, label=f"确认雇佣 {row.name} {row.price}锭")
                yield d
    for r in hp.cards:
        a = one(page, A.PICK_CARD, r)
        if (
            not a
            or not usable(r.name)
            or r.price_state != "ok"
            or r.price is None
            or r.price < 0
            or hp.left == 0
            or r.price
            and (cash is None or cash < r.price)
            or not recruit_systems.allows_name(ctx, r.name)
            or ops.in_squad(ctx, r.name, include_hired=True)
            or pending
            and pending.target == r.name
        ):
            continue
        offer = dict(price=r.price, slot=list(r.xy), left=hp.left, keeper=hp.keeper)
        yield act(a, pending=Pending("hire", r.name, offer, ttl=3), expect=Expect(kinds=[P.HIRE]))
    for a in actions(page, A.LEAVE, A.REFRESH, A.SCROLL):
        if a.kind == A.REFRESH and (hp.refresh_cost is None or cash is None or hp.refresh_cost > cash):
            continue
        yield act(a, clear=True, memo={"counters=hires_this_node": 0, "flags.hire_rows_scrolled": False}
                  if a.kind == A.LEAVE and getattr(hp, "leave_confirm", False) else {})
    # Existing policy saves a boolean here and clears it on return to the map.
    # Count our swipes so the model can retrace more than one page. A scroll
    # always invalidates the old selection, even if a card is still visible.
    depth = int(ctx.state.flags.get("hire_rows_scrolled") or 0)
    if hp.left != 0 and any(r.price_state in ("below", "hidden") for r in hp.cards):
        yield act(ops.build_swipe("shop_rows_up", "查看下方雇佣价格"), clear=True,
                  memo={"flags.hire_rows_scrolled": depth + 1}, expect=Expect(kinds=[P.HIRE]))
    if hp.left != 0 and depth > 0:
        yield act(ops.build_swipe("shop_rows_down", "返回上排查看雇佣价格"), clear=True,
                  memo={"flags.hire_rows_scrolled": depth - 1}, expect=Expect(kinds=[P.HIRE]))


def squad(page, ctx):
    from . import policy_ops as ops, recruit_eligibility as eligibility, recruit_systems, skillset

    sp = page.payload
    pen = ops.pending_of(ctx, "squad")
    # A player may leave a highlighted card on the boosted ticket. Tapping
    # again deselects it. Only offer confirmation after checking both panes,
    # the selected-card overlay, and the previewed hope deduction.
    purchase = ops.pending_of(ctx, "buy")
    ticket = purchase and purchase.data.get("stage") == "confirmed" and purchase.target.endswith("招募券")
    if (not pen and (ticket or ctx.state.pending is None) and sp.variant == "boost_recruit"
            and sp.viewing and sp.confirm_xy and sp.skills and type(ctx.state.hope) is int
            and recruit_systems.allows_name(ctx, sp.viewing) and not ops.in_squad(ctx, sp.viewing)):
        cards = [m for m in sp.candidates if m.name == sp.viewing and not m.temp]
        if len(cards) == 1 and any(t.t == sp.viewing and t.x < 300 and t.y < 160 for t in page.texts):
            x, y = cards[0].xy
            marked = [t for t in page.texts if "招募后激活收藏品" in t.t
                      and abs(t.x - x) < 120 and 25 < y - t.y < 65]
            prices = [int(t.t) for t in page.texts if t.t.isdigit() and not t.low_conf
                      and abs(t.x - x) < 60 and 12 <= y - t.y <= 36]
            balances = [int(t.t[2:]) for t in page.texts if re.fullmatch(r"希望[0-9]+",t.t)
                        and not t.low_conf and t.y < 65]
            if len(marked) == len(prices) == len(balances) == 1 and sum(prices+balances) == ctx.state.hope:
                pending = Pending("squad", sp.viewing, {"from":sp.variant, "agent_pick":True})
                preview = replace(ctx, state=replace(ctx.state, pending=pending))
                d = ops.decide_squad_pick(page, preview)
                if d.kind == D.ACT and d.action and d.action.kind == A.SQUAD_CONFIRM:
                    d.action = replace(d.action, label=f"确认招募并增益 {sp.viewing} 希望{prices[0]}")
                    yield d
    if (
        pen
        and pen.target
        and pen.data.get("from") == sp.variant
        and sp.viewing
        and ops.same_op(sp.viewing, pen.target)
    ):
        slots = skillset.skill_names(ops.base_name(sp.viewing))
        for a in actions(page, A.SKILL):
            if a.meta.get("current") or not usable(a.target):
                continue
            # On a scrolled panel the first visible skill may be S3.
            slot = slots.index(a.target)+1 if slots.count(a.target) == 1 else None
            a = replace(a, label=f"选技能{slot or ''} {a.target}", meta={**a.meta,"index":slot})
            new = deepcopy(pen)
            new.data["agent_skill"] = a.target
            yield act(a, pending=new, expect=Expect(kinds=[P.SQUAD_PICK]))
        selected = pen.data.get("agent_skill")
        if not selected or any(s.current and s.name == selected for s in sp.skills):
            d = ops.decide_squad_pick(page, ctx)
            if d.kind == D.ACT and d.action and d.action.kind in (A.SQUAD_CONFIRM, A.RECRUIT_CONFIRM):
                yield d
        elif (sp.variant == "boost_recruit" and sp.confirm_xy and not any(s.current for s in sp.skills)
              and any(s.name == selected for s in sp.skills) and ops.formal_member(ctx, pen.target)):
            # A boost preview may have no selectable skill. Re-selecting the
            # same card abandons the unverified request, never confirms it.
            cards = [m for m in sp.candidates if m.name == sp.viewing]
            again = one(page, A.PICK_CARD, cards[0]) if len(cards) == 1 else None
            if again:
                reselect = deepcopy(pen)
                reselect.data.pop("agent_skill", None)
                reselect.created_step = 0
                reselect.ttl = 6
                yield act(again, pending=reselect, expect=Expect(kinds=[P.SQUAD_PICK]),
                          label=f"取消勾选{sp.viewing}后重选，技能留到编队核对")
    for m in sp.candidates:
        a = one(page, A.PICK_CARD, m)
        # Tapping the highlighted operator again clears the left panel.
        unselected = sp.variant == "boost_recruit" and not sp.viewing and not sp.skills
        if not a or not usable(m.name) or (pen and pen.target == m.name and not unselected):
            continue
        if (sp.variant == "boost_recruit" and not ops.formal_member(ctx, m.name)
                and not recruit_systems.allows_name(ctx, ops.base_name(m.name), temporary=m.temp)):
            continue
        if sp.variant == "temp_recruit" and (
            not recruit_systems.allows_name(ctx, m.name, temporary=True)
            or eligibility.verdict(ctx, m.name, temporary_offer=True).blocked
        ):
            continue
        yield act(
            a,
            pending=Pending(
                "squad",
                ops.base_name(m.name),
                {"from": sp.variant, "temp": m.temp, "agent_pick": True},
                ttl=6,
            ),
        )
    if sp.third_skill_hidden:
        for a in actions(page, A.SCROLL):
            yield act(a, pending=deepcopy(pen))
    if (sp.variant == "boost_recruit" and not sp.viewing and not sp.skills and sp.candidates
            and sum(t.t == "招募" and t.x >= 400 and 90 <= t.y <= 605 for t in page.texts) >= 2):
        for key, label in (("recruit_more", "增益招募翻页"), ("recruit_back", "增益招募往回翻")):
            yield act(ops.build_swipe(key, label), expect=Expect(kinds=[P.SQUAD_PICK]))


def box(page, ctx, must, purple):
    from . import policy_loot as loot

    p, pen = page.payload, ctx.state.pending
    base = dict(pen.data) if pen and pen.kind == "discard" else {}
    page_key = [[s.name, s.value] for s in p.slots]
    for index, r in enumerate(p.slots):
        a = one(page, A.DISCARD_SELECT, r)
        if a and usable(r.name) and not safety.never_discard_hit(r.name, ctx):
            data = dict(base)
            if purple:
                if (
                    loot.same_name(r.name, base["offering"])
                    or loot.item_category(r.name, ctx) != "natural"
                    or not loot._purple_low_value(r)
                    or [page_key, index] in base.get("purple_rejected", [])
                ):
                    continue
                data["purple_selected"] = [page_key, index]
            data.update(name=r.name, stage="select", count_before=p.count, must=must, agent_value=r.value)
            yield act(
                a,
                label=f"查看 {r.name} 估价{r.value if r.value is not None else '未知'}",
                pending=Pending("discard", r.name, data, ttl=4),
                expect=Expect(kinds=[P.PART_DETAIL]),
            )
    for a in actions(page, A.SCROLL, A.CLOSE):
        if a.kind == A.SCROLL:
            if not p.more_right and "right" in a.target:
                continue
            yield act(a, pending=Pending("discard", data=dict(base, stage="browse"), ttl=4))
        elif not p.must_discard:
            yield act(a, clear=True)


def dispatch(page, ctx):
    """Return None only for navigation, observation, battle handoff and stateful continuations."""
    k, p, pen = page.kind, page.payload, ctx.state.pending
    if not active(ctx):
        return None
    if k == P.EXCHANGE:
        from .exchange import decisions
        return register(ctx, decisions(page, ctx))
    if k == P.CARDS and ("分队" not in p.step or not ctx.state.flags.get("squad_override")):
        return register(ctx, cards(page, ctx))
    if k in (P.TICKETS, P.SPECIAL_RECRUIT) and p.tickets and not getattr(p, "call_confirm_xy", None):
        return register(ctx, tickets(page, ctx))
    if k == P.RECRUIT:
        if pen and pen.kind == "recruit" and pen.target:
            if pen.data.get("agent_pick"):
                from . import policy_ops as ops

                matches = [c for c in p.cards if ops.same_op(c.name, pen.target)]
                card = matches[0] if len(matches) == 1 else None
                if (
                    not p.detail_name
                    or not ops.same_op(p.detail_name, pen.target)
                    or not card
                    or card.suspect_ocr
                    or card.hope != pen.data.get("hope")
                    or ("temp" in pen.data and bool(card.temp) != pen.data["temp"])
                    or (pen.data.get("offer_level") is not None and card.level != pen.data["offer_level"])
                    or (pen.data.get("offer_max") is not None and p.hope_max != pen.data["offer_max"])
                    or bool(card.promoted) != bool(pen.data.get("promoted"))
                ):
                    return register(ctx, [])
                confirmed = ops.decide_recruit(page, ctx)
                if not confirmed.action or confirmed.action.kind != A.RECRUIT_CONFIRM:
                    return register(ctx, [])
                return register(ctx, alternatives(page, ctx, confirmed))
            return None
        return register(ctx, recruits(page, ctx))
    if k in (P.LOOT, P.LOOT_PICK) and (
        getattr(p, "leave_confirm_xy", None) or getattr(p, "leave_cancel_xy", None)
    ):
        return register(ctx, (act(a, clear=True) for a in actions(page, A.CONFIRM, A.CANCEL)))
    if k in (P.LOOT, P.LOOT_PICK):
        if not getattr(p, "box_overloaded", False):
            return register(ctx, rewards(page, ctx))
    if k == P.SQUAD_PICK and p.variant in ("temp_recruit", "boost_recruit"):
        return register(ctx, squad(page, ctx))
    if k == P.HIRE:
        return register(ctx, hire(page, ctx))
    if k == P.SEED_PLANT:
        return register(ctx, seeds(page, ctx))
    if k == P.FORWARD_STEP:
        return register(ctx, forward(page, ctx))
    if k == P.PART_DETAIL and pen and pen.kind == "discard" and "agent_value" in pen.data:
        if pen.target != p.name or p.value is None or pen.data["agent_value"] not in (None, p.value):
            return register(ctx, [])
    return None


def alternatives(page, ctx, proposed):
    """Offer changes of target and cancellation only after checking the current selection."""
    if proposed.kind != D.ACT or not proposed.action:
        return [proposed]
    if hasattr(ctx, "agent_menu"):
        return ctx.agent_menu
    kind = proposed.action.kind
    ds = [proposed]
    if kind == A.RECRUIT_CONFIRM and page.kind == P.RECRUIT:
        ds.extend(recruits(page, ctx))
    if kind in (A.EVENT_OPTION, A.EVENT_CONFIRM) and page.kind == P.EVENT and ctx.state.pending:
        pending = ctx.state.pending
        fresh = replace(ctx, state=replace(ctx.state, pending=None))
        ds.extend(
            d
            for d in event_choices(page, fresh, page.payload, pending.data.get("merged") or [])
            if (d.pending.target if d.pending else d.action.meta.get("selected")) != pending.target
        )
    if kind in (A.CONFIRM_TRADE, A.KEEP_TICKET, A.BANK_RESERVE, A.INVEST_DEPOSIT, A.CONFIRM):
        for a in actions(page, A.CANCEL):
            if page.kind == P.RECRUIT:
                continue
            ds.append(act(a, clear=True))
    if kind == A.DISCARD:
        for a in actions(page, A.CLOSE):
            data = dict(ctx.state.pending.data, stage="browse") if ctx.state.pending else {}
            ds.append(act(a, pending=Pending("discard", data=data, ttl=4)))
    if kind in (A.GO, A.SET_MOVE_MODE, A.CLOSE_PANEL) and page.kind == P.MAP:
        p = page.payload
        reset = {"flags.plan_ahead": None, "flags.floor_plan": None}
        if p.move_panel and (kind == A.SET_MOVE_MODE or not ctx.state.pending):
            from . import appraisal, policy_nodes
            excluded = policy_nodes.ambiguous_movers(ctx) - policy_nodes.partial_movers(ctx).keys()
            for row in p.move_panel.options:
                a = one(page, A.SET_MOVE_MODE, row)
                if (
                    not a
                    or row.loaded
                    or not row.xy or row.xy[1] < 185
                    or policy_nodes.canon_item(row.name) in excluded
                    or (policy_nodes.canon_item(row.name) in T.MOVE_ITEMS and appraisal.panel_uses(row) is None)
                    or not usable(row.name)
                    or row.uses_left == 0
                    or a.script == proposed.action.script
                ):
                    continue
                data = {"want": row.name, "stage": "set", "sets": 1, "opens": 1, "scrolls": 0}
                ds.append(act(a, pending=Pending("move_mode", row.name, data, ttl=8), memo=dict(reset)))
            if p.move_panel.scrollable:
                for a in actions(page, A.SCROLL):
                    if a.target.startswith("move_panel_"):
                        ds.append(act(a, clear=True, expect=Expect(kinds=[P.MAP])))
        if kind == A.CLOSE_PANEL or (getattr(p, "selected", None) and p.selected.go_cost is None):
            return ds
        for a in actions(page, A.CLOSE_PANEL):
            ds.append(act(a, label="收起面板，重新选路", clear=True, memo=dict(reset)))
    return ds

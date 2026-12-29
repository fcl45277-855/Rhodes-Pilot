"""Opening tickets and later core recruitment for an explicitly selected team build."""
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class RecruitSystem:
    name: str
    combo: str
    # First entry is the core. Costs are for reserving opening hope.
    tickets: tuple[tuple[str, str, int], ...]

    @property
    def core(self):
        return self.tickets[0][1]

    def opening_trio(self):
        return [{"ticket": cls, "pick": name, "hope": cost} for cls, name, cost in self.tickets]


SYSTEMS = {
    "talulah": RecruitSystem("塔露拉火雨", "取长补短", (
        ("近卫", "塔露拉", 6), ("医疗", "褐果", 0), ("辅助", "深海色", 0))),
    "angelina": RecruitSystem("予愿安洁莉娜", "灵活部署", (
        ("特种", "予愿安洁莉娜", 6), ("辅助", "深海色", 0), ("先锋", "冬时", 0))),
    "wang": RecruitSystem("望", "灵活部署", (
        ("特种", "望", 6), ("辅助", "深海色", 0), ("先锋", "桃金娘", 0))),
    "mechanic": RecruitSystem("机械师", "坚不可摧", (
        ("重装", "机械师", 2), ("医疗", "褐果", 0), ("术师", "卡达", 0))),
}


def selected(ctx):
    return SYSTEMS.get(getattr(getattr(ctx, "config", None), "recruit_system", "auto"))


LATE_FLOOR = 3
TALULAH_FLOOR = 3
LATE_RECRUITS = ("塔露拉", "冻河", "诺威尔")
LATE_CITE = "USER-RECRUIT-MIDGAME"
FIRST_CASTER = "莫菲丝"

# The player's reference labels its second row T1.5, corrected explicitly to T0.5.
# Within a row there is no left-to-right priority. Restrictions still take precedence.
CIV_RECRUIT_TIERS = {
    "T0": ("予愿安洁莉娜", "塔露拉"),
    "T0.5": ("莫菲丝", "维什戴尔", "凯尔希·思衡托"),
    "T1": ("赤刃明霄陈", "酒神", "凛御银灰", "斩业星熊"),
    "T2": ("克莱门莎", "可露希尔"),
    "T3": ("余", "圣聆初雪"),
}


def civ_recruit_tiers(ctx):
    return {tier: [name for name in names if allows_name(ctx, name)]
            for tier, names in CIV_RECRUIT_TIERS.items()}


def civ_order(cards, ctx):
    """Rank named recruits without removing alternatives or moving temporary cards."""
    from bfpilot import policy_ops as ops
    ranks = {name: rank for rank, names in enumerate(civ_recruit_tiers(ctx).values())
             for name in names if name != "塔露拉" or (ctx.state.floor or 0) >= TALULAH_FLOOR}
    rows = list(cards)
    slots = [i for i,c in enumerate(rows) if not (c.temp or c.promoted or c.random_direct)]
    ordered = sorted((rows[i] for i in slots),
                     key=lambda c: ranks.get(ops.base_name(c.name), len(CIV_RECRUIT_TIERS)))
    for i, card in zip(slots, ordered):
        rows[i] = card
    return rows


FIVE_STAR_MEDICS = ("诺威尔", "乌啾")
FIRST_FIVE_STAR_MEDIC = FIVE_STAR_MEDICS[0]


def midgame_priority(ctx, name):
    target = TALULAH_FLOOR if name == "塔露拉" else LATE_FLOOR
    return name in LATE_RECRUITS and (ctx.state.floor or 0) >= target


def restriction(ctx, name, *, temporary=False):
    if name == "酒神":
        return "玩家指定不招酒神，安杰指特种予愿安洁莉娜"
    if name in ("星熊", "斩业星熊") and not temporary:
        return "重装补位优先零希望古米，留希望给其他强六星"
    if name in ("斯卡蒂", "浊心斯卡蒂") and not temporary:
        return f"玩家指定普通招募不招{name}，辅助券优先找冻河"
    return "" if name else "未识别干员姓名"


def allows_name(ctx, base_name, *, temporary=False):
    return not restriction(ctx, base_name, temporary=temporary)


def prefers_five_star_medic(ctx, name):
    return name in FIVE_STAR_MEDICS


def medic_order(cards, ctx):
    """Reorder only new regular five-star medics. Keep other slots and card identities."""
    from bfpilot import policy_ops as ops
    if not any(ops.base_name(c.name) in FIVE_STAR_MEDICS for c in cards):
        return cards
    rows = list(cards)
    slots = []
    for i, c in enumerate(rows):
        name = ops.base_name(c.name)
        if c.temp or c.promoted or not name:
            continue
        if name in FIVE_STAR_MEDICS or ((getattr(c, "rarity", None) or ops.rarity(ctx, name)) == 5
                                        and ops.class_of(ctx, name) == "医疗"):
            slots.append(i)
    ranks = {name:i for i,name in enumerate(FIVE_STAR_MEDICS)}
    ordered = sorted((rows[i] for i in slots), key=lambda c: ranks.get(ops.base_name(c.name), len(ranks)))
    for i, card in zip(slots, ordered):
        rows[i] = card
    return rows


def ticket_view(page, ctx):
    """Apply the same cost and recipient checks before the priority and last-resort paths."""
    from bfpilot import policy_ops as ops
    cards = medic_order([c for c in page.cards if allows_name(ctx, ops.base_name(c.name), temporary=c.temp)], ctx)
    if cards != page.cards:
        page = replace(page, cards=cards)
    if ops._is_initial(ctx):
        return page
    named = [c for c in page.cards if ops.base_name(c.name) in LATE_RECRUITS]
    if not named:
        return page
    hope = page.hope if page.hope is not None else ctx.state.hope
    scores = {id(c): score for c, score, _, _ in ops.rank_recruit_cards(page, ctx)}
    blocked = set()
    for c in named:
        n = ops.base_name(c.name)
        if (type(c.hope) is not int or c.hope < 0 or (c.hope and hope is None)
                or c.random_direct or c.suspect_ocr or c.lacking_hope
                or (hope is not None and c.hope > hope)
                or (ops.in_squad(ctx, n) and (not c.promoted or ops.is_e2(ctx, n)))
                or (c.temp and not c.promoted and not ops.free_temp_offer(c))
                or (not c.promoted and scores[id(c)] < 0)):
            blocked.add(id(c))
            # A greyed-out card supersedes a cheaper/uncertain reading on an earlier page.
            (ctx.state.flags.get("recruit_seen") or {}).pop(n, None)
    cards = [c for c in page.cards if id(c) not in blocked]
    return page if len(cards) == len(page.cards) else replace(page, cards=cards)


ENDING_II_CORE = (("凯尔希·思衡托", "医疗"), ("赤刃明霄陈", "近卫"))


def ending_ii_pick(page, ctx):
    """Use an existing ticket, including mixed tickets. Never buy or seek a ticket here."""
    from bfpilot import policy_ops as ops, recruit_eligibility
    if (ctx.state.target_ending != "II" or ops._is_initial(ctx)
            or type(page.hope) is not int or not page.cards):
        return None
    for target, ticket in ENDING_II_CORE:
        matches = [c for c in page.cards if ops.base_name(c.name) == target]
        if len(matches) != 1:
            continue
        card = matches[0]
        if (type(card.hope) is not int or not 0 <= card.hope <= page.hope
                or card.lacking_hope or card.random_direct or card.suspect_ocr
                or recruit_eligibility._card_verdict(ctx, card, {}).blocked):
            continue
        pick = preferred_pick(page, ctx, target, ticket, "二结局顺路补装置治疗和本体输出",
                              "USER-ENDING-II-CORE")
        if pick and pick[0][0] == "recruit":
            return pick
    return None


def vanguard_pick(page, ctx):
    """Prefer the player's named recruit over a cheap promotion, even before floor four."""
    from bfpilot import policy_ops as ops, recruit_eligibility
    target = "凛御银灰"
    if (ops._is_initial(ctx) or ops.formal_member(ctx, target)
            or type(page.hope) is not int or ops._infer_class(ctx, page.cards) != "先锋"):
        return None
    matches = [c for c in page.cards if ops.base_name(c.name) == target]
    if len(matches) != 1:
        return None
    card = matches[0]
    if (type(card.hope) is not int or not 0 <= card.hope <= page.hope
            or card.lacking_hope or card.random_direct or card.suspect_ocr
            or recruit_eligibility._card_verdict(ctx, card, {}).blocked):
        return None
    return preferred_pick(page, ctx, target, "先锋", "玩家指定先锋券先招凛御银灰，再考虑冬时进阶",
                          "USER-VANGUARD")


def gummy_pick(page, ctx):
    from bfpilot import policy_ops as ops, recruit_eligibility
    if (ops._is_initial(ctx) or not ops.is_e2(ctx, "机械师") or ops.in_squad(ctx, "古米")
            or ctx.state.flags.get("pending_next_op_relic")
            or ops._infer_class(ctx, page.cards) != "重装" or any(ops.free_temp_offer(c) for c in page.cards)):
        return None
    matches = [c for c in page.cards if ops.base_name(c.name) == "古米"]
    if len(matches) == 1:
        c = matches[0]
        if (c.hope == 0 and not (c.temp or c.promoted or c.lacking_hope or c.suspect_ocr or c.random_direct)
                and not recruit_eligibility._card_verdict(ctx, c, {}).blocked):
            return ("recruit", c), "重装券零希望招古米，给其他六星留希望", ["USER-GUMMY"]
    if (not matches and page.more_drag and not ctx.state.flags.get("recruit_back")
            and (ctx.state.flags.get("recruit_scrolls") or 0) < 4):
        return ("scroll", None), "翻页找零希望古米", ["USER-GUMMY"]
    return None


def angelina_pick(page, ctx):
    """Match the specialist in the player’s tier list by full name only."""
    from bfpilot import policy_ops as ops, recruit_eligibility
    matches = [c for c in page.cards if ops.base_name(c.name) == "予愿安洁莉娜"]
    if (ops._is_initial(ctx) or ops.formal_member(ctx, "予愿安洁莉娜")
            or len(matches) != 1 or matches[0].promoted
            or any(ops.free_temp_offer(c) and allows_name(ctx, ops.base_name(c.name), temporary=True)
                   for c in page.cards)):
        return None
    card = matches[0]
    if (type(card.hope) is not int or card.hope < 0 or card.random_direct
            or card.suspect_ocr or card.lacking_hope or recruit_eligibility._card_verdict(ctx, card, {}).blocked):
        return None
    return preferred_pick(page, ctx, "予愿安洁莉娜", "特种", "玩家指定特种优先予愿安洁莉娜", "USER-ANGELINA")


def look_for_tocka(page, ctx):
    from bfpilot import policy_ops as ops
    hope = page.hope if page.hope is not None else ctx.state.hope
    return (midgame_priority(ctx, "冻河") and not ops._is_initial(ctx)
            and not ops.in_squad(ctx, "冻河") and hope is not None and hope >= 6
            and page.more_drag and ops._infer_class(ctx, page.cards) == "辅助"
            and not any(ops.free_temp_offer(c) for c in page.cards)
            and not any(ops.base_name(c.name) == "冻河" for c in page.cards)
            and not ctx.state.flags.get("pending_next_op_relic"))


def named_pick(page, ctx):
    """Use only a verified ticket card. Remembered cards can trigger a bounded return, never a tap."""
    from bfpilot import policy_ops as ops
    if ops._is_initial(ctx):
        return None
    midgame = (ctx.state.floor or 0) >= LATE_FLOOR
    reason = "中后期优先补齐" if midgame else "前期没有更合适的人选，补招"
    for card in page.cards:
        name = ops.base_name(card.name)
        if name == "塔露拉" and not midgame_priority(ctx, name):
            continue
        if name not in LATE_RECRUITS or card.promoted or card.temp or ops.in_squad(ctx, name):
            continue
        return ("recruit", card), f"{reason}{name}（希望{card.hope}）", [LATE_CITE]
    flags = ctx.state.flags or {}
    seen = flags.get("recruit_seen") or {}
    hope = page.hope if page.hope is not None else ctx.state.hope
    for name in LATE_RECRUITS:
        if name == "塔露拉" and not midgame_priority(ctx, name):
            continue
        row = seen.get(name)
        if not isinstance(row, dict):
            continue
        cost = row.get("hope")
        score = row.get("score", 0)
        if (type(cost) is int and cost >= 0 and (cost == 0 or hope is not None and cost <= hope)
                and not row.get("temp") and not row.get("promoted") and isinstance(score, (int, float))
                and score >= 0 and not ops.in_squad(ctx, name)
                and not any(ops.same_op(c.name, name) for c in page.cards)
                and (flags.get("recruit_back") or 0) < 6):
            return ("scroll_back", None), f"{reason}{name}，回前页核对卡面", [LATE_CITE]
    return None


def core_pick(page, ctx):
    """On later tickets, recruit the selected core or promote it when affordable."""
    from bfpilot import policy_ops as ops
    plan = selected(ctx)
    if ops._is_initial(ctx):
        return None
    if plan is not None:
        pick = preferred_pick(page, ctx, plan.core, plan.tickets[0][0], f"已选{plan.name}体系", "USER-RECRUIT-SYSTEM")
        if pick:
            return pick
    if ops._infer_class(ctx, page.cards) == "术师":
        return preferred_pick(page, ctx, FIRST_CASTER, "术师", "术师一抓", "USER-CASTER-FIRST")
    return None


def preferred_pick(page, ctx, target, ticket, reason, cite):
    from bfpilot import policy_ops as ops
    from bfpilot.types import RecruitCard
    hope = page.hope if page.hope is not None else ctx.state.hope
    member = ops.formal_member(ctx, target)
    if member and ops.is_e2(ctx, target):
        return None
    # The recipient restriction follows the operator across pages.
    if (ctx.state.flags or {}).get("pending_next_op_relic") and ops.next_op_relic_block(
            ctx, RecruitCard(name=target), ops.build_vars(ctx)):
        return None
    on_page = False
    for card in page.cards:
        if not ops.same_op(ops.base_name(card.name), target):
            continue
        on_page = True
        if card.random_direct or card.suspect_ocr or card.lacking_hope or card.hope is None:
            continue
        if card.hope > 0 and (hope is None or card.hope > hope):
            continue
        if member and not card.promoted:
            continue
        return ("recruit", card), f"{reason}，优先{'进阶' if member else '招募'}{target}（希望{card.hope}）", [cite]
    # Keep the engine's existing bounded page counters. A visible, ineligible card should not trigger a search.
    if not on_page:
        flags = ctx.state.flags or {}
        seen = (flags.get("recruit_seen") or {}).get(target) or {}
        seen_cost = seen.get("hope")
        if (isinstance(seen_cost, int) and (seen_cost == 0 or hope is not None and seen_cost <= hope)
                and (not member or seen.get("promoted")) and int(flags.get("recruit_back", 0)) < 6):
            return ("scroll_back", None), f"前页有{target}，回看卡面（{reason}）", [cite]
        if (not seen and page.more_drag and hope is not None and hope > 0
                and ops._infer_class(ctx, page.cards) == ticket
                and int(flags.get("recruit_scrolls", 0)) < 4):
            return ("scroll", None), f"在{ticket}券上寻找{target}（{reason}）", [cite]
    return None

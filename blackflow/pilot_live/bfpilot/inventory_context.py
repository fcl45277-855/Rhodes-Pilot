"""Inventory facts for one decision. Menu choices never enter the run ledger here."""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
from functools import lru_cache
import re
import sqlite3

from bfpilot import policy_loot, policy_ops, profiles, types as T
from bfpilot.map_context import _json

_ALIASES = {"医疗电讯": "医者-新典训", "医疗典训": "医者-新典训", "医疗新典训": "医者-新典训",
            "诺维尔": "诺威尔", "诺为尔": "诺威尔", "墨菲斯": "莫菲丝"}


def _key(name):
    name = "".join((name or "").split()).strip("“”「」\"'")
    return _ALIASES.get(name, name)


@lru_cache(maxsize=1)
def _catalog(uri):
    """Cache the public game tables only. Never infer run state from the account roster."""
    parts, relics, tickets, ops, bands = {}, {}, {}, {}, {}
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        for row in db.execute("""SELECT name,type_name,rarity,sell_price,uses,ap_cost,carry_to_next_zone,
                                desc_plain FROM rc_scrap"""):
            parts[_key(row["name"])] = dict(kind="part", category=row["type_name"], rarity=row["rarity"],
                initial_sell_price=row["sell_price"], initial_uses=row["uses"], ap_cost=row["ap_cost"],
                carry=None if row["carry_to_next_zone"] is None else bool(row["carry_to_next_zone"]),
                effect=row["desc_plain"])
        for name, rarity, effect in db.execute("SELECT name,rarity,usage_plain FROM rc_relics ORDER BY id"):
            item = relics.setdefault(_key(name), dict(kind="relic", rarity=rarity, effect=effect))
            if effect and effect != item["effect"]:
                variants = item.setdefault("possible_effects", [item["effect"]] if item["effect"] else [])
                if effect not in variants:
                    variants.append(effect)
                item["effect"] = None
        for name, effect in db.execute("SELECT name,usage_plain FROM rc_items WHERE type='RECRUIT_TICKET'"):
            tickets[_key(name)] = dict(kind="ticket", effect=effect)
        for name, band, effect in db.execute("SELECT name,band_level,usage_plain FROM rc_squads"):
            bands.setdefault(name, {})[band] = effect
        for name, rarity, profession, branch, slot, skill in db.execute("""
            SELECT c.name,c.rarity,c.profession_cn,c.sub_profession_name,s.slot,s.name
            FROM op_chars c LEFT JOIN op_skills s USING(char_id)
            WHERE c.kind='char' AND c.profession_cn!='装置' ORDER BY c.name,s.slot"""):
            entry = ops.setdefault(_key(name), dict(rarity=rarity, profession=profession, branch=branch, skills=[]))
            if skill:
                entry["skills"].append(dict(slot=slot, name=skill))
    return parts, relics, tickets, ops, bands


def _operator(ctx, op, catalog, issues):
    name = _key(policy_ops.base_name(op.name))
    row = catalog[3].get(name, {})
    result = asdict(op)
    result.pop("xy", None)
    if isinstance(op, T.RecruitCard) and op.random_direct:
        return result
    profession = row.get("profession") or policy_ops.class_of(ctx, name)
    form = re.search(r"[（(](医疗|近卫|术师)[）)]", op.name)
    if form and name == "阿米娅" and form[1] != profession:
        profession, row = form[1], {}
    rarity = row.get("rarity") or policy_ops.rarity(ctx, name)
    skills = row.get("skills", [])
    if name == "莫菲丝" and not skills:  # same two observed slots as skillset.skill_names
        skills = [{"slot": 1, "name": "群星高高挂"}, {"slot": 2, "name": "闹钟静悄悄"}]
    if not profession or not rarity or getattr(op, "suspect_ocr", False):
        issues.append(f"「{op.name}」的姓名、职业或星级未完全核实。")
    result.update(canonical=name, profession=profession, rarity=rarity, branch=row.get("branch"), skills=skills)
    if isinstance(op, T.OperatorEntry):
        result.update(available=not op.away, one_battle=policy_loot.temporary_op(op))
        fixed = policy_ops.pdget(ctx, "skill_prefs.user_fixed", {}) or {}
        fixed_e2 = policy_ops.pdget(ctx, "skill_prefs.user_fixed_e2", {}) or {}
        result["skill_preference"] = (fixed_e2.get(name) if op.promoted else None) or fixed.get(name)
    return result


def _item(name, catalog, issues, kind=None, effect=None, **fields):
    key = _key(name)
    indexes = {"part": 0, "relic": 1, "ticket": 2}
    tables = (catalog[indexes[kind]],) if kind in indexes else catalog[:3]
    row = next((table[key] for table in tables if key in table), {})
    result = dict(row)
    result.update(name=name, canonical=key, kind=row.get("kind", kind or "unknown"), **fields)
    if effect:
        if row.get("effect") and _key(effect) != _key(row["effect"]):
            result["catalog_effect"] = row["effect"]
            result["effect_differs"] = True
        result.update(effect=effect, effect_source="screen")
    elif row.get("effect"):
        result["effect_source"] = "blackflow.db"
    elif kind not in ("ingots", "choice"):
        result.update(effect=None, effect_source="ambiguous" if row else "unknown")
        issues.append(f"无法确定「{name}」的具体效果。")
    return result


def _event_offer(option, catalog, issues):
    row = dict(kind="event", index=option.index, name=option.title,
               effect=option.effect, selected=option.selected)
    # The barrel and tree events show a name before selection. Keep the
    # event cost visible alongside the database description of that reward.
    match = re.search(r"获得\s*(?:1\s*件\s*)?收藏品\s*(.+)", option.effect or "")
    if not match:
        return row
    tail = match[1].strip()
    # The selected form adds the description after the name. Never match
    # substrings of another relic or infer a drop from the event's title.
    names = {name for name in catalog[1] if name and any(
        tail == prefix or tail.startswith(prefix + " ") or tail.startswith(prefix + "·")
        for prefix in (name, "·"+name, "“"+name+"”", "「"+name+"」", '"'+name+'"'))}
    if len(names) == 1:
        row["reward"] = _item(names.pop(), catalog, issues, kind="relic")
    return row


def _offers(ctx, page, catalog, issues):
    p = page.payload
    def item(name, **kw):
        return _item(name, catalog, issues, **kw)
    if isinstance(p, T.ShopPage):
        items = [item(i.name, effect=i.effect, price=i.price, status=i.status, affordable=i.affordable,
                      operation="sell" if i.sell else p.tab) for i in p.items]
        items.extend(item(n, status="next_row", operation=p.tab, price=None) for n in p.next_row)
        return items
    if isinstance(p, T.ShopConfirm):
        return [item(p.name, effect=p.desc, price=p.amount, operation=p.op, eligible=p.eligible)]
    if isinstance(p, T.LootPage):
        return [item(i.label, kind=i.kind, verb=i.verb, amount=i.amount) for i in p.entries]
    if isinstance(p, T.LootPickPage):
        return [item(i.name, effect=i.effect, panel_category=i.category, verb=i.verb) for i in p.cards]
    if isinstance(p, (T.RecruitPage, T.HirePage)):
        return [dict(kind="hire" if isinstance(p, T.HirePage) else "recruit",
                     **_operator(ctx, op, catalog, issues)) for op in p.cards]
    if isinstance(p, T.SquadPickPage):
        return [dict(kind=p.variant, **_operator(ctx, op, catalog, issues)) for op in p.candidates]
    if isinstance(p, (T.TicketsPage, T.SpecialRecruitPage)):
        return [item(t.name, kind="ticket", effect=t.desc, note=t.note, used=t.used) for t in p.tickets]
    if isinstance(p, T.EventPage):
        return [_event_offer(o, catalog, issues) for o in p.options]
    if isinstance(p, T.CardsPage):
        return [dict(kind="card", name=o.name, effect=o.desc) for o in p.options]
    return []


def _count(name, panel, remembered, known, issues):
    total = panel if panel is not None else remembered
    gap = total - known if total is not None else None
    if panel is not None and remembered is not None and panel != remembered:
        issues.append(f"{name}面板显示 {panel} 件，记录为 {remembered} 件。")
    if total is None:
        issues.append(f"没读到{name}总数，已识别 {known} 件。")
    elif gap:
        issues.append(f"{name}总数 {total} 件，已识别 {known} 件，差额 {gap:+d}。")
    return dict(total=total, current=panel is not None, identified=known, gap=gap,
                unidentified=max(gap, 0) if gap is not None else None)


def _run(ctx, page, bands, issues):
    s, hud, p = ctx.state, page.hud or T.Hud(), page.payload
    run = {k: getattr(s, k) for k in (
        "target_ending", "difficulty", "squad_name", "support_name", "recruit_combo", "floor_name",
        "step_title", "command_level", "stored_tickets", "loaded_item", "loaded_verified_step",
        "life_stale", "life_seen_step", "ap_seen_step", "ended")}
    run.update(step=ctx.step, page=page.kind, recruit_system=ctx.config.recruit_system,
               bank_mode=ctx.config.bank_mode, bank_cash_target=ctx.config.bank_cash_target,
               bank_keep_balance=ctx.config.bank_keep_balance, box_overload=hud.box_overload)
    current, missing, conflicts = [], [], {}
    for key in ("floor", "life", "life_max", "shield", "hope", "hope_max", "ingots", "ap", "cmd_exp",
                "cmd_exp_max", "box_count", "box_cap", "move_mode", "appraisal"):
        remembered = s.flags.get("appraisal_hud") if key == "appraisal" else getattr(s, key)
        observed = getattr(hud, key)
        other = getattr(p, key, None) if key in ("ingots", "hope", "hope_max") else None
        if isinstance(p, T.PartsBoxPage) and key in ("box_count", "box_cap"):
            other = p.count if key == "box_count" else p.cap
        if observed is None:
            observed = other
        if observed is not None:
            current.append(key)
            if any(x is not None and x != observed for x in (remembered, other)):
                conflicts[key] = dict(hud=getattr(hud, key), panel=other, memory=remembered)
        elif remembered is None:
            missing.append(key)
        run[key] = observed if observed is not None else remembered
    if conflicts:
        issues.append("面板和记录不一致的字段有 " + "、".join(conflicts) + "。")
    run.update(read_now=current, unknown=missing, conflicts=conflicts,
               ap_stale="ap" not in current and s.ap_seen_step != ctx.step,
               loaded_uses=hud.loaded_uses, loaded_effect=hud.loaded_effect)
    if run["ap_stale"] and s.ap is not None:
        issues.append("行动力沿用上次读数。")
    if s.life_stale and "life" not in current:
        issues.append("生命值需要重新确认。")
    if isinstance(p, (T.ShopPage, T.HirePage, T.RecruitPage, T.InvestmentPage)):
        run["panel"] = {k: getattr(p, k) for k in (
            "name", "tab", "investment_balance", "balance", "refresh_cost", "kept", "keep_cap",
            "detail_name", "more_drag", "left") if hasattr(p, k)}
    if isinstance(p, T.LootPickPage):
        run["panel"] = dict(expected_cards=p.n, observed_cards=len(p.cards))
        if p.n != len(p.cards):
            issues.append("奖励页的卡片数量与识别结果不符。")
    name = s.squad_name or ""
    options = bands.get(name) or bands.get(name + "分队") or {}
    band = s.flags.get("squad_band")
    if band is None:
        levels = profiles.LEVEL_NODES.get(name.removesuffix("分队"), {})
        band = next((i for i, node in levels.items() if node == s.flags.get("squad_level")), None)
    run.update(squad_band=band, squad_effect=options.get(band))
    if name and not run["squad_effect"]:
        issues.append("未确定分队等级或增益，不能默认按满级计算。")
    return run


def build(ctx: T.Ctx, page: T.Page) -> dict:
    """Null means unknown. HUD totals can exceed the number of individually identified items."""
    issues = []
    try:
        catalog = _catalog(T.DB_URI)
    except sqlite3.Error:
        catalog = ({}, {}, {}, {}, {})
        issues.append("本地图鉴不可用，缺失的名称或效果请以画面为准。")
    s, p, hud = ctx.state, page.payload, page.hud or T.Hud()
    run = _run(ctx, page, catalog[4], issues)
    squad = [_operator(ctx, op, catalog, issues) for op in s.squad]
    parts = []
    from . import appraisal
    balanced = appraisal.matches(s.parts, hud)
    receipt = s.flags.get("part_receipt") or {}
    rows = receipt.get("items", [])
    verified = bool(balanced and receipt.get("verified") and receipt.get("total") == hud.appraisal
                    and [(r["name"], r["value"]) for r in rows] == [(p.name, p.value) for p in s.parts])
    if hud.box_count and hud.appraisal is not None:
        run["part_price_check"] = dict(balanced=balanced, box_verified=verified, total=hud.appraisal)
        if verified:
            run["part_price_check"]["receipt_step"] = receipt["step"]
        if not balanced:
            issues.append("逐件估价尚未与本页总估价核平，请清点零件箱。总估价不能充当现有源石锭。")
    for position, entry in enumerate(s.parts):
        part = _item(entry.name, catalog, issues, kind="part", value=entry.value, uses_left=entry.uses_left,
                     seen_step=entry.seen_step, observed_category=entry.category,
                     stale=not verified and (not entry.seen_step or entry.seen_step != ctx.step))
        if verified:
            part["value_source"] = rows[position]["source"]
        elif entry.value is not None:
            part["value_source"] = "上次读数"
        if isinstance(p,T.ShopPage) and p.tab == "sell":
            matching = [i.price for i in p.items if i.sell and i.status == "ok" and i.name == entry.name]
            if len(matching)==1 and sum(i.name == entry.name for i in s.parts)==1:
                part["sale_quote"] = matching[0]
        if part.get("initial_uses") and entry.uses_left is None:
            issues.append(f"「{entry.name}」剩余次数未知，不能按满次数计算。")
        parts.append(part)
    if s.flags.get("parts_partial") or s.flags.get("inv_unsure") or any(x["stale"] for x in parts):
        issues.append("零件记录不完整或沿用旧读数，出售前请核对估价和库存。")
    relics = [_item(n, catalog, issues, kind="relic") for n in s.relics]
    offers = _offers(ctx, page, catalog, issues)
    # A partial view can contain multiple copies with different valuations. Never
    # patch an arbitrary same-name ledger entry from a single visible slot.
    if isinstance(p, T.PartsBoxPage):
        run["panel"] = dict(must_discard=p.must_discard, more_right=p.more_right,
                            slots=[_item(i.name, catalog, issues, kind="part", value=i.value, effect=i.effect)
                                   for i in p.slots])
    if isinstance(p, T.PartDetailPage):
        run["panel"] = _item(p.name, catalog, issues, kind="part", value=p.value,
                            uses_left=p.uses_left, effect=p.desc)
    if isinstance(p, T.CollectiblesPage):
        run["panel"] = dict(relics=[_item(n, catalog, issues, kind="relic") for n in p.relics])
    for item in relics:
        if item.get("canonical") == "追忆" and s.flags.get("recollection_consumed"):
            item.update(active=False, consumed_on=s.flags["recollection_consumed"]["floor"])
    for item in relics + offers + [o["reward"] for o in offers if o.get("reward")]:
        if item.get("canonical") == "医者-新典训":
            item["preferred_target"] = "诺威尔"
            target = next((o for o in squad if o["canonical"] == "诺威尔" and o["available"]
                           and not o["one_battle"] and o["promoted"] is not True), None)
            item["target_ready"] = None if target and target["promoted"] is None else bool(target)
    counts = dict(parts=_count("零件", run["box_count"] if "box_count" in run["read_now"] else None,
                              s.box_count, sum(bool(x["name"] and x["name"] != "未知零件") for x in parts), issues),
                  relics=_count("收藏品", hud.relic_count, s.flags.get("relic_count_hud"),
                                len({x["canonical"] for x in relics if x["canonical"]}), issues))
    flags = {k: v for k, v in s.flags.items() if k.startswith((
        "plank_appraisal", "ticket_", "skill_", "promote_ticket", "forward_step", "boss_f",
        "ending_", "lifegame_", "utopia_cleared_", "box_read_", "parts_recheck_", "has_", "ever_held_"))
        or k in {"squad_level", "squad_band", "parts_partial", "inv_unsure", "pending_next_op_relic",
                 "main_c", "fire_rain_system", "ap_suspect", "battle_stage", "battle_emergency"}}
    history = dict(decisions=[dict(step=d.step, page=d.page_kind, label=d.label, reason=d.reason[:220],
                                  outcome=d.outcome) for d in s.decisions[-8:]],
                   battles=[{k: b[k] for k in ("floor", "stage", "success", "step", "rewards") if k in b}
                            for b in s.battles[-6:]],
                   floors=[dict(floor=f.floor, battles=f.battles_done, events=f.events_done,
                                shops=[dict(kind=m.kind, visits=m.visits, bought=m.bought, sold=m.sold,
                                            done=m.done) for m in f.shops.values()]) for f in s.floors.values()])
    return _json(dict(run=run, squad=squad, parts=parts, relics=relics, offers=offers, counts=counts,
                      flags=flags, counters=s.counters, history=history, issues=list(dict.fromkeys(issues))))

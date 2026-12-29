"""Read-only objectives and trade-offs for one decision packet."""
from __future__ import annotations

import re
from types import SimpleNamespace

from bfpilot import bank, inventory, macroplan as MP, map_context, no_six_guard, types as T
from bfpilot import policy_nodes as nodes, policy_shop as shops

_ENDINGS = {"I": "Ⅰ", "II": "Ⅱ", "III": "Ⅲ", "IV": "Ⅳ"}


def _status(value):
    return "met" if value is True else "unmet" if value is False else "unknown"


def _relevant(text, ending):
    # Some squad notes include a clause for another ending. Leave that clause out.
    def matches(clause):
        markers = re.findall(r"([ⅠⅡⅢⅣ])\s*(?:线|结局)", clause)
        return not markers or _ENDINGS.get(ending) in markers
    if matches(text):
        return text
    return "，".join(x for x in re.split(r"[，；]| → ", text) if x and matches(x))


def _stage(ctx, floor, ending, v, incomplete):
    keys = []
    for item in (MP.cfg(ctx).get("ending_key_items") or {}).get(ending, []):
        check = item.get("have_if")
        met = MP.check(check, ctx, v) if check else None
        if incomplete and met is False:
            met = None
        hint = item.get("text", "").split("(", 1)[0]
        if "→" in hint:
            hint = hint.split("→", 1)[0].replace("还没有", "").replace("还没拿", "")
        keys.append(dict(id=item.get("id"), item=hint.strip(), floors=item.get("floors"),
                         status=_status(met), node=item.get("node") or item.get("exit")))

    # The same filtered rules as floor_brief, with ending-specific objectives
    # first and short rule IDs in place of long file citations.
    applicable = MP.rules(ctx, floor, v, ("goal", "order"))
    applicable.sort(key=lambda r: (r.get("ending", "any") == "any",
                                   not (r.get("effect") or {}).get("brief_first"),
                                   r.get("squad", "any") == "any"))
    guidance = []
    for rule in applicable:
        text = _relevant(rule.get("text", ""), ending)
        if "追猎" in text and any("不追猎" in item["advice"] for item in guidance):
            continue
        if len(text) > 150:
            text = re.split(r"[，；]| → ", text[:150])
            text = "，".join(text[:-1]) if len(text) > 1 else text[0] + "…"
        if text:
            guidance.append(dict(id=rule.get("id"), advice=text))
        if len(guidance) == 3:
            break
    checks = []
    for text, ok, tag in MP.checklist(ctx, floor, v):
        text = _relevant(text, ending)
        if not text:
            continue
        if (incomplete and re.search("腿|零件|藏品|沙盘|信标|谒日|玉米|移动件|全图飞", text)
                or not ctx.state.squad and re.search("精二|干员|主C|机械师", text)):
            ok = None
        checks.append(dict(id=tag.split()[0] if tag else None, task=text[:90], status=_status(ok)))
    checks.sort(key=lambda x: x["status"] == "unknown")
    reserve, _ = MP.reserve_ap(ctx, floor, v)
    return dict(ending_keys=keys, guidance=guidance, checklist=checks[:8], ap_reserve=reserve)


def _trade(ctx, page, floor, v):
    mode = bank.mode(ctx)
    targets = MP.cash_targets(ctx, floor, v)
    result = dict(bank_mode=mode, exit_min=targets.get("min"), exit_goal=targets.get("goal"))
    if mode == "reserve":
        result.update(leave_cash=bank.cash_target(ctx), bank_min=bank.keep_balance(ctx),
                      rule="离开诡意行商时再核对现金。一次进店只存或只取，逐笔确认。")
        plan = bank.plan_for_page(page, ctx)
        if plan:
            result["bank_check"] = dict(op=plan.op, amount=plan.amount, why=plan.why)
    elif mode == "guide":
        result["rule"] = "不取钱。仅按金乌六层策略考虑存 30 锭。"
    else:
        result["rule"] = "不存不取。"
    if floor and isinstance(page.payload, T.ShopPage):
        shop = page.payload
        result.update(shop=shop.kind, reserve=shops._reserve(shop, floor, ctx)[0],
                      necessary=shops.necessary_reserve(shop, floor, ctx)[0])
    mem = nodes.floor_mem(ctx, floor)
    if mem:
        result["visited_shops"] = [dict(cell=s.cell, kind=s.kind, visits=s.visits, done=s.done)
                                   for s in mem.shops.values() if s.visits or s.done]
    return result


def _map(ctx, page, board, avoid_fights):
    st = ctx.state
    cached = st.flags.get("llm_last_map")
    live = board is not None and page.kind == T.PageKind.MAP and board is not cached
    if board is None:
        board = cached
    if (not board or st.floor is None or board.get("floor") != st.floor
            or board.get("run_id", st.run_id if live else None) != st.run_id
            or not isinstance(board.get("step", ctx.step), int) or board.get("step", ctx.step) > ctx.step):
        return {"source": "unknown"}
    live = live and board.get("step", ctx.step) == ctx.step
    result = dict(source="current" if live else "previous", step=board.get("step"),
                  issues=board.get("issues") or [], opportunities=[])
    if not live:
        result["note"] = "上次地图只供回顾，位置、行动力和可达性需重新核对。"
        return result
    movement = board.get("movement") or {}
    if (result["issues"] or not movement.get("policy_applied")
            or board.get("coverage", {}).get("complete") is False):
        return result
    result["reserve_ap"] = movement.get("reserve_ap")
    result["usable_items"] = [i["name"] for i in movement.get("items", []) if i.get("usable")]
    first = {tuple(leg["dst"]) for leg in movement.get("first_legs", []) if leg.get("dst")}
    for node in board.get("nodes", []):
        shop = node.get("shop") or {}
        value = node.get("value")
        if (not isinstance(value, (int, float)) or value <= 0 or node.get("visited") or shop.get("visits")
                or shop.get("done") or node.get("forbidden") or node.get("impassable")
                or node.get("kind") in (T.NodeKind.CLEARING, T.NodeKind.EMPTY, T.NodeKind.PLAYER)
                or avoid_fights and no_six_guard.battle_cell(SimpleNamespace(**node))):
            continue
        result["opportunities"].append(dict(cell=node["cell"], kind=node.get("kind"), value=value,
                                            first_leg=tuple(node["cell"]) in first, utopia=node.get("utopia")))
    result["opportunities"] = sorted(result["opportunities"], key=lambda n: -n["value"])[:5]
    return result


def strategic_brief(ctx: T.Ctx, page: T.Page, board=None) -> dict:
    """Summarize the same run facts and policy tables used by the planner."""
    st, hud = ctx.state, page.hud or T.Hud()
    v = nodes.map_vars(ctx, page=page)
    floor, ending = v.get("floor"), st.target_ending or ctx.config.target_ending
    v["target_ending"] = ending
    parts = hud.box_count if hud.box_count is not None else st.box_count
    relics = hud.relic_count if hud.relic_count is not None else st.flags.get("relic_count_hud")
    incomplete = bool(st.flags.get("parts_partial") or st.flags.get(inventory.UNSURE)
                      or inventory.placeholders(st) or parts != len(st.parts))
    relic_gap = relics is None or relics != len(st.relics)
    six = no_six_guard.six_status(ctx)
    avoid_fights = not six.ok and no_six_guard.NO6_ON
    team = dict(active_six=six.active, excluded_six=six.excluded, squad_unknown=six.squad_unknown,
                avoid_fights=avoid_fights, boss_power_gap=v.get("boss_power_gap") if st.squad else None,
                promotion_targets=v.get("boss_promotion_targets", []))
    if ending == "II" and st.squad:
        warning = nodes.ending2_go_gate(ctx)
        if warning:
            team["boss_warning"] = warning.split("。")[0]
    ap_fresh = not (st.flags.get("ap_suspect") or st.flags.get("ap_stale")) and (
        hud.ap is not None or st.ap_seen_step == ctx.step)
    resources = dict(ingots=v.get("cash"), hope=hud.hope if hud.hope is not None else st.hope,
                     ap=v.get("ap") if ap_fresh else None, life=hud.life if hud.life is not None else
                     (None if st.life_stale else st.life), box_count=parts, box_free=v.get("box_free"),
                     parts_complete=not incomplete, relic_count=relics, relics_complete=not relic_gap)
    constraints = ["先保本局目标结局，遵守战斗交接、录制和消费权限。"]
    preferences = ["结合零件收益，少走空地和回头路，非必要不重复进店。",
                   "优先临时招募。常规五星优先攻略强推且适合当前阵容的干员。",
                   "狙击抓位靠后。队伍能处理当前关卡时，优先存券，把希望留给核心招募和进阶。遇到免费临时招募、能立刻精二或急缺对空时再比较。",
                   "先行一步优先派可精二的六星，先核对离队后能否安全出层。"]
    if st.floor in (3, 4, 5) and any(
            i.get("name") == "报废轮子" and i.get("usable") and i.get("uses_left") == 1
            for i in ((board or {}).get("movement") or {}).get("items", [])):
        preferences.append("攻略建议留一个报废轮子给六层行商。比较现在用它能多拿的收益、其他移动件和后续补货机会，收益相近时留轮子。")
    if avoid_fights:
        constraints.insert(0, "尚未确认有能上场的六星。用移动件绕开作战和会触发战斗的事件。")
    talulah = not avoid_fights and nodes.talulah_ready(ctx)
    team["talulah_e2_available"] = talulah
    if talulah:
        preferences.insert(0, "精二塔露拉可出战时，可考虑符合玩家限制的紧急关。核对敌人、实际阵容和通关风险，收益和消耗相近时优先紧急。")
    elif not avoid_fights:
        preferences.insert(0, "按当前阵容、实托邦和关卡机制判断战力。能稳定打过且代价相近时，优先紧急作战。")
    from . import recruit_systems, policy_ops as ops
    if (getattr(page.payload, "title", "") == "险路尽头" or page.kind == T.PageKind.SPECIAL_RECRUIT):
        preferences.insert(0, "险路尽头先核对目标结局必需选项。其余情况最终选说服同伴，拿加工品并把剩余步数转希望。"
                           "留存券有合适人选且希望够时，可先召集同伴，用完需要的券就离开招募，回到事件再说服同伴。"
                           "不要为用券耗光留存，也不要在说服后再计划招募。")
    if st.floor == 7:
        constraints.append("黑潭紧急「贫瘠行军」少于80藏或当前数量不清时不进，有精二塔露拉也不例外。")
    team["five_star_medic_order"] = list(recruit_systems.FIVE_STAR_MEDICS)
    preferences.append("重装保留机械师开局和进阶。补位优先翻页找零希望古米，普通招募不选星熊、斩业星熊，给其他强六星留希望。")
    if isinstance(page.payload, T.RecruitPage) and floor and not ops.is_e2(ctx, recruit_systems.FIRST_CASTER):
        preferences.append("开局后术师券首选莫菲丝。核对卡面和希望。玩家未要求留希望时，不为尚未出现的近卫券跳过她。")
    preferences.insert(0, "不招酒神。安杰指特种予愿安洁莉娜，辅助券三层起看冻河。普通招募不选斯卡蒂和浊心斯卡蒂，明确标记为临时招募时例外。各层五星医疗优先诺威尔，其次乌啾，再考虑其他五星医疗。核实卡面、翻页和希望，已有或无法招募时顺延。")
    if not ops.formal_member(ctx, "凛御银灰"):
        preferences.insert(0, "初始招募后，先锋券有凛御银灰且希望足够时先招他，再考虑冬时进阶。留存先锋券有使用机会时也要核对。")
    if not ops.in_squad(ctx, "塔露拉"):
        if (floor or 0) >= recruit_systems.TALULAH_FLOOR:
            advice = "三层起顺路拿到近卫券可以考虑塔露拉，无需已有精二主力。核对希望和精二机会。"
        else:
            advice = "前两层不招塔露拉，三层起可以顺路招。指定塔露拉开局时按指定开局。"
        preferences.insert(0, advice)
    if (floor or 0) >= recruit_systems.LATE_FLOOR:
        preferences.insert(1, "不用为了塔露拉专门调用留存券。先比较用券能补的战力、行动力能多走的节点、希望和其他奖励，有更高收益就选其他项。")
    if floor == 1:
        team["second_floor_six_gap"] = max(0, 2 - len(set(six.active)))
        if team["second_floor_six_gap"]:
            preferences.insert(0, "进二层前顺路争取两名可出战六星。有现成的券再比较召集同伴，不为凑数牺牲拿藏、行动力或刷店。")
    if getattr(page.payload, "title", "") == "沉重的契约":
        preferences.insert(0, "玩家指定沉重的契约直接推翻石磨，消耗一半目标生命换5行动力。核实选中项和费用，不能改拿免费2行动力。")
    if getattr(page.payload, "title", "") == "沉寂之屋":
        preferences.insert(0, "沉寂之屋优先选清理门上的人形藤蔓，花2目标生命换笼控器，省8锭。仅在核实目标生命大于2时付血，护盾不计。")
    status = ops.norwell_training_status(ctx)
    training = dict(item=ops.MEDICAL_TRAINING, target=ops.NORWELL, status=status)
    if status == "ready":
        training["priority"] = "high"
        training["reason"] = "商店和奖励中优先于一般通用藏品。给诺威尔免费进阶，治疗时让目标额外获得2点技力。"
        if isinstance(page.payload, T.SquadPickPage) and page.payload.variant == "boost_recruit":
            training["receipt"] = ops._received_training(ctx)
            if not training["receipt"]:
                training["inferred"] = ops.inferred_training(page.payload, ctx)
            training["target_visible"] = any(ops.same_op(m.name, ops.NORWELL) for m in page.payload.candidates)
            if ((training["receipt"] or training.get("inferred")) == ops.MEDICAL_TRAINING
                    and not training["target_visible"]):
                training["verify"] = "没读到诺威尔的卡，先复核候选，避免把典训给其他医疗。"
    elif status == "unverified":
        training["verify"] = "诺威尔的进阶状态未确认，先核实能否生效。"
    elif status == "blocked":
        training["reason"] = "购买确认页显示没有可生效的干员，先别买这件典训。"
    team["medical_training"] = training
    offers = []
    if isinstance(page.payload, T.ShopPage) and page.payload.tab == "buy":
        offers = [it.name for it in page.payload.items if not it.sell and it.status == "ok"]
    elif isinstance(page.payload, T.ShopConfirm) and page.payload.op == "buy":
        offers = [page.payload.name]
    elif isinstance(page.payload, T.SquadPickPage) and page.payload.variant == "boost_recruit":
        offers = [ops._received_training(ctx) or ops.inferred_training(page.payload, ctx)]
    for item in dict.fromkeys(offers):
        if item and item.endswith("-新典训"):
            targets = ops.preferred_training_targets(ctx, item)
            if isinstance(page.payload, T.ShopConfirm) and page.payload.eligible == 0:
                targets = []
            team.setdefault("training_targets", {})[item] = targets
            if targets:
                note = "优先给" + "、".join(targets) + "，先核对预算与候选"
            elif isinstance(page.payload, T.SquadPickPage):
                note = "已经获得，核对可进阶对象后再选，不能把强制选人当作值得购买的依据"
            else:
                note = "没有已核实的对应精一六星或指定特殊五星，默认不买，别为加一藏花锭"
            preferences.insert(0, item + "：" + note + "。")
    if ending == "II":
        from .recruit_systems import ENDING_II_CORE
        missing = [("进阶" if ops.formal_member(ctx, name) else "招募") + name
                   for name, _ in ENDING_II_CORE if not ops.is_e2(ctx, name)]
        if missing:
            team["ending_ii_targets"] = missing
            preferences.insert(0, "二结局指定开局后，顺路拿到的券优先" + "、".join(missing)
                               + "。先比较医疗、近卫及混合券，必要时翻页核实。优先于五星医疗、塔露拉和普通补位进阶。"
                               "三层起按缺口为两人留希望，够招就招，无需同时付得起进阶。不要为招人少拿藏品。")
    if st.squad_name == "文明开化分队":
        if floor and page.kind in (T.PageKind.RECRUIT, T.PageKind.SQUAD_PICK, T.PageKind.SPECIAL_RECRUIT):
            tiers = recruit_systems.civ_recruit_tiers(ctx)
            team["recruit_tiers"] = tiers
            order = "，".join(tier + " " + "、".join(names) for tier, names in tiers.items())
            preferences.insert(0, "以机械师为核心，顺路招募按玩家抓位：" + order
                               + "。同档看阵容和希望。遵守前两层不招塔露拉、二结局对策和禁招要求，不为招募牺牲藏品。")
        zone = (board or {}).get("utopia") or {}
        if (zone.get("active") and zone.get("theme") == "去温栏" and zone.get("phase") == "晚期"
                and len(six.active) <= 1 and len(st.squad or []) <= 3):
            preferences.insert(0, "三人队单核在晚期去温栏曾败于紧急木本玉米。部署冻结15秒，优先找安全补强或正常出口。"
                               "先核实解冻前如何守线，未解决前不把清源返步和藏品计入收益。")
        preferences.append("跨层比较净增。若 movement.allow_no_exit 为假，先按实际连线和可用次数留足到出口的行动力，不能按追猎规划。首层争取带20锭进二层，黄店比较移动件能省几格空地。")
        preferences.append("出层全图跳按可达回程核算，最后一次绿店前先比较能否先洞后店，离店后赚的锭不计作可购藏品。")
    return map_context._json(dict(
        goal=dict(floor=floor, squad=st.squad_name, ending=ending, difficulty=st.difficulty),
        priority="保住目标结局和通关能力，优先最大化终局持有藏品净增。以符合本局分队、难度、楼层和结局的攻略为先。用整条路线比较直接拿藏、清源返步、自然物变现、商店和概念体触发。招募只顺路，不专程找券、不为招人刷新或挤掉藏品预算。确定收益与随机机会分开。干员偏好只用于已有的招募机会。",
        preferences=preferences,
        stage=_stage(ctx, floor, ending, v, incomplete or relic_gap), resources=resources,
        team=team, constraints=constraints, trade=_trade(ctx, page, floor, v),
        map=_map(ctx, page, board, avoid_fights)))

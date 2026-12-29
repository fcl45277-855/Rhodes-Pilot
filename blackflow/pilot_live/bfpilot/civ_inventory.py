"""bfpilot.civ_inventory - 文明开化 shop / relic / backpack rules from the two DLC1 guides (pure; callers apply them).

Sources (full audio transcripts, 2026-12-03): 凉笙づ BV1zVse6ZE4Z (LS), 学集裁判09 BV1rMsa6WEhr (JD); data blackflow.db
(rl_relics / rc_scrap, read through policy_loot / relic_eval).  Coverage rows (../knowledge/sources/文明开化_DLC1_落地覆盖表.md):
  #8  双沙盘 — 沙盘α/β are the 结局Ⅱ keys (both: 揭示源阶方; deploy cost +2 / +3).  Planned only with a grounded double
      plan (异格失恒常量 / 同局Ⅱ+Ⅳ flags, or plan_blueprint with target Ⅱ/Ⅳ — JD 2:27「双盘蓝图二 + 追猎四」).  洁开: β in the
      floor-1 绿店, α (线人（手动操作偏好）) from floor 3 — earlier only while 微缩舞台模型 / 高卢银行支票 offset the cost
      (JD 3:06–3:29).  Default ending Ⅰ → no 沙盘 (the shop's R-SH-20 stays).
  #20 迷藏 vs 失落之钥 (LS 21:19–21:58): 迷藏 is diluted (旅行绒 / 无缘果) → bought when the cash allows, not 「必买」 when
      tight. 金乌 2:43–3:04 prefers 迷藏 on F1; on F2 the key ranks first (50 锭 at level 10).
  #28 涂装佩洛 (rc_scrap: 「装载加工品移动至得偿所愿节点时，获得1个随机收藏品」): LS 26:52 「文明队优先级极低」 early;
      JD 25:46 / 26:24 五六层还有得偿可走、可以买 → valued by 得偿所愿 the box's movers can really reach.
  #38 背包配比 (LS 34:44 「一般正常情况下使背包的配比在4比1比5，推荐至少留5个位置放加工品」; JD 19:26 三层无自然物时
      11–12 包留 3–4 格概念体): an approximate quota by box size, existing categories and the movers' real remaining
      uses → buy / reward pressure and the overload discard tie-break; never against never_discard / ending items.
  #39 铁锤 (LS 40:33「除了铁锤，则不再考虑再在黄商店刷新过多面数了，可以用剩余的资金去绿店买」): with 锈蚀的铁锤 no more
      speculative 黄店 refreshes (the 绿店 side: overlay 89t VOD-CIV-LS-09 + the existing hammer 绿店 refresh rule).
  #44 玉米 once shops can be cleared (LS 46:10–46:52): floors ≥4 with 铁锤 or cash ≥ the shop's clear-cash line.
  #46 余径 (矿) backpack part (JD 19:56「大部分时候都要交一次大飞去右边」; LS 47:06 空岛节点密集、移动耗零件少): on floors
      3–5 keep one full-map mover for the trip — not the last 大飞 to a discard / sale, a buy bonus when none is held.
Every function returns None / no-op for other squads.
"""
from __future__ import annotations

from typing import Any, Optional

SQUAD = "文明开化"
CITE_LS = "凉笙 BV1zVse6ZE4Z"
CITE_JD = "学集裁判09 BV1rMsa6WEhr"
CIV_INV_ON = True

SANDBOX_OFFSET = ("微缩舞台模型", "高卢银行支票")       # JD 3:17 「直接对冲了双盘带来的前期压力」
SANDBOX_ALPHA_FLOOR = 3                                # JD 3:06 「沙盘阿尔法可以等到三层再拿」
INFORMANT_EVENT = "线人"
INFORMANT_ALPHA = "我受雇于梅兰德"
MYSTERY, KEY = "迷藏", "失落之钥"
PELLO = "涂装佩洛"
CORN = "回声玉米"
HAMMER = "锈蚀的铁锤"
GOOD_NATURALS = ("板藤", "恋心草", "生逝", "回声玉米", "霜晶树")
RATIO = {"natural": 0.4, "concept": 0.1, "move": 0.5}  # LS 34:44 4:1:5 (约值)
MOVE_MIN = 5                                           # 「推荐至少留5个位置放加工品」
REMNANT_FLOORS = (3, 4, 5)                             # JD 20:07 通常三层和五层挖宝 (四层看是否「胡」)


def _L():
    from bfpilot import policy_loot as L
    return L


def applies(ctx: Any) -> bool:
    if not CIV_INV_ON:
        return False
    try:
        return _L().squad_profile(ctx) == SQUAD
    except Exception:                                  # noqa: BLE001
        return SQUAD in str(getattr(getattr(ctx, "state", None), "squad_name", "") or "")


def low_early_collection(ctx: Any) -> bool:
    from bfpilot import macroplan
    count = (ctx.state.flags or {}).get("relic_count_hud")
    return type(count) is int and 0 <= count <= 2 and applies(ctx) and bool(macroplan.collect_cfg(ctx))


def _floor(ctx: Any, floor: Optional[int] = None) -> int:
    return int(floor if floor is not None else (getattr(ctx.state, "floor", None) or 1))


def _flag(ctx: Any, name: str) -> Any:
    v = (ctx.state.flags or {}).get(name)
    if v is None:
        v = (getattr(ctx, "vars", None) or {}).get(name)
    return v


def _holds(ctx: Any, name: str) -> int:
    try:
        return int(_L().holds(ctx, name))
    except Exception:                                  # noqa: BLE001
        return 0


# ----------------------------------------------------------------------------------------------------------
# #8 双沙盘
# ----------------------------------------------------------------------------------------------------------
def sandbox_count(ctx: Any) -> int:
    return _holds(ctx, "沙盘α") + _holds(ctx, "沙盘β")


COMBO_ENDINGS = ("II", "IV")
COMBO_FLAGS = ("user_requests_24", "plan_ending_II_same_run")   # real flags the user / older configs may already set


def _target_ending(ctx: Any) -> str:
    e = getattr(getattr(ctx, "state", None), "target_ending", None) or \
        getattr(getattr(ctx, "config", None), "target_ending", None) or "I"
    return str(e)


def combo_supplies(ctx: Any) -> Optional[str]:
    """Why this run stocks for 蓝图Ⅱ＋Ⅳ连打 (None = it does not).  文明开化 with target Ⅱ / Ⅳ only, and only on an
    explicit user choice: PilotConfig.civ_combo_supplies (desktop 「为蓝图Ⅱ＋Ⅳ连打备货」, default off) or a real
    user_requests_24 / plan_ending_II_same_run flag.  It only means 备货 (two 沙盘, 大飞 …) — never a promise that the
    run switches to / reaches both endings.  Callers (route stocking, 双沙盘) read it; nothing here sends input."""
    if not applies(ctx):
        return None
    ending = _target_ending(ctx)
    if ending not in COMBO_ENDINGS:
        return None
    if getattr(getattr(ctx, "config", None), "civ_combo_supplies", False) is True:
        return f"为蓝图Ⅱ＋Ⅳ连打备货（用户开启；目标结局{ending}；只是备货）"
    flag = next((f for f in COMBO_FLAGS if _flag(ctx, f) is True), None)
    if flag:
        return f"为蓝图Ⅱ＋Ⅳ连打备货（{flag}；目标结局{ending}；只是备货）"
    return None


def double_sandbox_plan(ctx: Any) -> Optional[str]:
    """Why this 文明开化 run plans both 沙盘 (None = it does not).  Only grounded plans: 异格失恒常量 (flag), the
    蓝图Ⅱ＋Ⅳ连打备货 choice (combo_supplies: desktop option or user_requests_24 / plan_ending_II_same_run, target Ⅱ / Ⅳ),
    or plan_blueprint (profile var / flag; default False) with target Ⅱ / Ⅳ (JD 2:27)."""
    if not applies(ctx):
        return None
    ending = _target_ending(ctx)
    if _flag(ctx, "plan_lost_constant") is True:
        return "异格失恒常量"
    combo = combo_supplies(ctx)
    if combo:
        return combo
    if _flag(ctx, "plan_blueprint") is True and ending in COMBO_ENDINGS:
        return f"双盘蓝图（目标结局{ending}，{CITE_JD} 2:27）"
    return None


def sandbox_offset(ctx: Any) -> Optional[str]:
    return next((n for n in SANDBOX_OFFSET if _holds(ctx, n)), None)


def second_sandbox_ok(ctx: Any, floor: Optional[int] = None) -> tuple[bool, str]:
    """(ok, why) to take the second 沙盘 now (shop or 线人)."""
    plan = double_sandbox_plan(ctx)
    if plan is None:
        return False, "没有双沙盘计划（默认只拿一个 / 结局Ⅰ不拿）"
    n = sandbox_count(ctx)
    if n >= 2:
        return False, "两个沙盘都有了"
    f = _floor(ctx, floor)
    off = sandbox_offset(ctx)
    if n == 1 and f < SANDBOX_ALPHA_FLOOR and off is None:
        return False, (f"{plan}：第二个沙盘等到{SANDBOX_ALPHA_FLOOR}层（+2/+3 部署费压前期战力；手里没有微缩舞台模型 / "
                       f"高卢银行支票对冲；{CITE_JD} 3:06）")
    why = f"{plan}：拿第{n + 1}个沙盘"
    if n == 1 and f < SANDBOX_ALPHA_FLOOR:
        why += f"（持{off}对冲部署费，可以提前；{CITE_JD} 3:17）"
    return True, why


def informant_choice(ctx: Any, floor: Optional[int], options: list[str]) -> Optional[tuple[str, str, list[str]]]:
    """线人 under a double-sandbox plan: （手动操作偏好） (沙盘α) when the second 沙盘 is due; None = no opinion."""
    if not applies(ctx) or INFORMANT_ALPHA not in options:
        return None
    ok, why = second_sandbox_ok(ctx, floor)
    if double_sandbox_plan(ctx) is None:
        return None
    if _holds(ctx, "沙盘α"):
        ok, why = False, "已经有沙盘α，线人不能提供缺少的沙盘β"
    elif (_floor(ctx, floor) < SANDBOX_ALPHA_FLOOR and not sandbox_offset(ctx)
          and not _flag(ctx, "prefer_sandbox_alpha") and any(
              o.name == "予愿安洁莉娜" and o.source == "initial" for o in ctx.state.squad or [])):
        ok, why = False, "洁开先从绿店拿β，α留到三层线人（学集裁判09 3:06）"
    if ok:
        return INFORMANT_ALPHA, why, ["CIV-INV-08", f"{CITE_JD} 3:06–3:29"]
    alt = next((o for o in options if o != INFORMANT_ALPHA), None)
    return (alt, why, ["CIV-INV-08", f"{CITE_JD} 3:06"]) if alt else None


# ----------------------------------------------------------------------------------------------------------
# #38 背包配比 (approximate, dynamic)
# ----------------------------------------------------------------------------------------------------------
def census(ctx: Any) -> dict:
    """Counts by category in the box + the movers' real remaining uses (uses_left, else the item's full uses)."""
    L = _L()
    out = {"natural": 0, "concept": 0, "move": 0, "other": 0, "mover_uses": 0, "fullmap": 0, "names": []}
    for p in ctx.state.parts or []:
        cat = L._part_cat(p, ctx)
        c = cat if cat in ("natural", "concept", "move") else "other"
        out[c] += 1
        out["names"].append(p.name)
        if c == "move":
            sp = L.move_spec(p.name)
            uses = p.uses_left if p.uses_left is not None else (sp.uses if sp is not None else 1)
            out["mover_uses"] += int(uses or 0)
            if sp is not None and sp.pattern == "any" and "ALL" in sp.targets and uses > 0:
                out["fullmap"] += 1
    return out


def quota(ctx: Any, floor: Optional[int] = None) -> Optional[dict]:
    """{natural_max, concept_max, move_min, why} for the current box (文明开化 only; None without a box size)."""
    if not applies(ctx):
        return None
    cap = getattr(ctx.state, "box_cap", None)
    if not isinstance(cap, int) or cap <= 0:
        return None
    move_min = min(cap, max(min(MOVE_MIN, cap - 2), round(cap * RATIO["move"])))
    natural_max = min(cap - move_min, max(1, round(cap * RATIO["natural"])))
    concept_max = cap - move_min - natural_max
    why = f"{cap} 格包约 {natural_max}:{concept_max}:{move_min}（自然物:概念体:加工品，{CITE_LS} 34:44 4:1:5 约值）"
    c = census(ctx)
    if _floor(ctx, floor) == 3 and not any(_holds(ctx, n) for n in GOOD_NATURALS):
        concept_max = min(cap - move_min, max(concept_max, 3))
        natural_max = cap - move_min - concept_max
        why += f"；三层没有像样的自然物 → 概念体可放 {concept_max} 格（{CITE_JD} 19:26）"
    return {"natural_max": natural_max, "concept_max": concept_max, "move_min": move_min, "why": why,
            "census": c, "cap": cap}


def pressure(ctx: Any, name: str, cat: str, floor: Optional[int] = None) -> Optional[tuple[float, str]]:
    """(score delta, why) for adding one part of `cat` (shop buy / reward pick); None = no opinion.
    Movers: + when below the slot minimum or their real remaining uses are low.  Naturals / concepts: − when already at
    their quota AND the box is nearly full (≤2 free).  Never applied to never_discard / ending items."""
    q = quota(ctx, floor)
    if q is None or cat not in ("natural", "concept", "move"):
        return None
    L = _L()
    try:
        if L.never_discard(L.key(name), ctx):
            return None
    except Exception:                                  # noqa: BLE001
        pass
    c = q["census"]
    cap = q["cap"]
    free = cap - (ctx.state.box_count if isinstance(ctx.state.box_count, int) else len(ctx.state.parts or []))
    if cat == "move":
        count = ctx.state.box_count
        if not isinstance(count, int) and ctx.state.flags.get("parts_partial"):
            return None
        unread = max(0, count - len(ctx.state.parts or [])) if isinstance(count, int) else 0
        if c["move"] + unread < q["move_min"] or (not unread and c["mover_uses"] <= 3):
            return 8.0, (f"加工品 {c['move']} 格 / 剩余次数 {c['mover_uses']}，低于配比 {q['move_min']} 格或次数紧 → 补腿"
                         f"（{q['why']}）")
        return None
    mx = q["natural_max"] if cat == "natural" else q["concept_max"]
    if c[cat] >= mx and free <= 2:
        return -15.0, (f"{'自然物' if cat == 'natural' else '概念体'}已 {c[cat]} 格（配比上限 {mx}），包只剩 {free} 格"
                       f"（{q['why']}）")
    return None


# ----------------------------------------------------------------------------------------------------------
# #20 / #28 / #44 / #46 item adjustments
# ----------------------------------------------------------------------------------------------------------
def reachable_wish(ctx: Any, floor: Optional[int] = None) -> int:
    """Unvisited 得偿所愿 the pilot has seen on this floor (floor memory)."""
    fm = (ctx.state.floors or {}).get(str(_floor(ctx, floor)))
    nodes = getattr(fm, "nodes", None) or {}
    n = 0
    for m in nodes.values():
        lab = str(getattr(m, "label", "") or "")
        kind = getattr(getattr(m, "kind", None), "value", getattr(m, "kind", ""))
        if ("得偿所愿" in lab or kind == "得偿所愿") and not getattr(m, "visited", False):
            n += 1
    return n


def pello_score(ctx: Any, floor: Optional[int], base: float) -> Optional[tuple[float, str, list[str]]]:
    """涂装佩洛: 1 random 收藏品 per mover hop into a 得偿所愿 → triggers = min(reachable 得偿, mover uses)."""
    if not applies(ctx):
        return None
    f = _floor(ctx, floor)
    c = census(ctx)
    from bfpilot import route, types as T
    fm = (ctx.state.floors or {}).get(str(f))
    here = fm.player_cell if fm else None
    shop = (ctx.state.flags or {}).get("shop_here") or {}
    if shop.get("floor") == f and isinstance(shop.get("cell"), (list, tuple)) and len(shop["cell"]) == 2:
        here = tuple(shop["cell"])
    goals = {m.cell for m in fm.nodes.values() if m.kind == T.NodeKind.WISH and not m.visited} if fm else set()
    moves = []
    for part in ctx.state.parts or []:
        spec = _L().move_spec(part.name)
        if spec and T.item_can_target(spec, T.NodeKind.WISH):
            moves.extend([spec] * min(2, max(0, part.uses_left if part.uses_left is not None else spec.uses)))
    trig = 0
    if here is not None:
        for i, move in enumerate(moves):
            for dst in goals:
                if not route.in_item_range(move, here, dst):
                    continue
                trig = max(trig, 1)
                if any(j != i and route.in_item_range(second, dst, nxt) for j, second in enumerate(moves)
                       for nxt in goals - {dst}):
                    trig = 2
                    break
            if trig == 2:
                break
    cites = ["CIV-INV-28", f"{CITE_LS} 26:52", f"{CITE_JD} 25:46"]
    if trig <= 0:
        return min(base, 20.0), (f"涂装佩洛：本层没有加工品能进的得偿所愿（看到 {reachable_wish(ctx, f)} 个、加工品剩 "
                                 f"{c['mover_uses']} 次）→ 不值（{CITE_LS} 26:52「文明队优先级极低」）"), cites
    if f <= 4 and trig < 2:
        return min(max(base, 40.0), 45.0), f"涂装佩洛：{f} 层只够触发 {trig} 次 → 低优先（{CITE_LS} 26:52）", cites
    sc = min(75.0, 45.0 + 12.0 * trig)
    return max(base, sc), f"涂装佩洛：能用加工品进 {trig} 个得偿所愿（每次 1 个收藏品；{CITE_JD} 25:46 / 26:24）", cites


def relic_adjust(ctx: Any, name: str, floor: Optional[int], cash: Optional[int], price: Optional[int], s: float,
                 shelf: tuple = ()) -> Optional[tuple[float, str, list[str]]]:
    """#20 迷藏 / 失落之钥 on floors 1–2 (文明开化)."""
    if not applies(ctx):
        return None
    L = _L()
    f = _floor(ctx, floor)
    if f > 2 or cash is None or price is None:
        return None
    after = cash - int(price)
    if L.same_name(name, MYSTERY) and after < 20 and s > 60.0:
        return 60.0, (f"迷藏：买后只剩 {after} 锭（<20）→ 不算必买（迷藏混进旅行绒 / 无缘果，一层 12 锭到二层黄店难回本；"
                      f"{CITE_LS} 21:19–21:32）"), ["CIV-INV-20", f"{CITE_LS} 21:19"]
    if f == 2 and L.same_name(name, KEY) and after >= 20:
        top = 90.0 if any(L.same_name(x, MYSTERY) for x in shelf) else 0.0
        if top and s <= top:
            return top + 1.0, (f"失落之钥略高于迷藏（等效前期希望藏，四层中段 10 级拿 50 锭；{CITE_LS} 21:46–21:58），"
                               f"买后仍 {after} 锭"), ["CIV-INV-20", f"{CITE_LS} 21:46"]
    return None


def corn_clear_bonus(ctx: Any, floor: Optional[int], cash: Optional[int], clear_line: Optional[int],
                     s: float) -> Optional[tuple[float, str, list[str]]]:
    """#44 回声玉米 once shops can be cleared (铁锤 or cash ≥ clear line) on floors ≥4."""
    if not applies(ctx) or _floor(ctx, floor) < 4:
        return None
    hammer = _holds(ctx, HAMMER) > 0
    rich = cash is not None and clear_line is not None and cash >= clear_line
    if not (hammer or rich) or s >= 80.0:
        return None
    why = "持锈蚀的铁锤" if hammer else f"{cash} 锭 ≥ 清店线 {clear_line}"
    return 80.0, f"{why}：能开始搬商店 → 回声玉米优先于其他自然物（{CITE_LS} 46:10–46:52）", \
        ["CIV-INV-44", f"{CITE_LS} 46:22"]


def hammer_secret_refresh_block(ctx: Any) -> Optional[str]:
    """#39: with 锈蚀的铁锤 a 文明开化 run stops speculative 黄店 refreshes."""
    if not applies(ctx) or _holds(ctx, HAMMER) <= 0:
        return None
    return (f"持锈蚀的铁锤：黄店不再多刷，钱留给绿店半价买藏（{CITE_LS} 40:33「除了铁锤，则不再考虑再在黄商店刷新过多面数」）")


def remnant_mover_keep(ctx: Any, floor: Optional[int] = None) -> Optional[str]:
    """#46: on floors 3–5 the last full-map mover is the ticket to 余径 → name of the part to keep (None = no rule)."""
    if not applies(ctx) or _floor(ctx, floor) not in REMNANT_FLOORS:
        return None
    L = _L()
    full = [p.name for p in ctx.state.parts or []
            if (sp := L.move_spec(p.name)) is not None and sp.pattern == "any" and "ALL" in sp.targets
            and p.uses_left != 0]
    return full[0] if len(full) == 1 else None


def remnant_buy_bonus(ctx: Any, name: str, floor: Optional[int] = None) -> Optional[tuple[float, str]]:
    """#46: no full-map mover held on floors 3–5 → a 大飞 on the shelf / in a reward gets +8."""
    if not applies(ctx) or _floor(ctx, floor) not in REMNANT_FLOORS:
        return None
    L = _L()
    sp = L.move_spec(name)
    if sp is None or sp.pattern != "any" or "ALL" not in sp.targets or census(ctx)["fullmap"] > 0:
        return None
    return 8.0, f"手里没有大飞：去余径挖矿大多要交一次大飞（{CITE_JD} 19:56；{CITE_LS} 47:06）"


def shop_adjust(ctx: Any, it: Any, shop: Any, floor: Optional[int], cash: Optional[int], s: float, cat: str,
                clear_line: Optional[int] = None) -> Optional[tuple[float, str, list[str]]]:
    """One call from policy_shop.wants for a shelf item: the strongest applicable 文明开化 adjustment."""
    if not applies(ctx):
        return None
    L = _L()
    name = it.name
    shelf = tuple(x.name for x in getattr(shop, "items", None) or [] if not getattr(x, "sell", False))
    if L.same_name(name, "重弹簧"):
        from bfpilot import civ_207
        if civ_207.spare_spring(ctx, floor):
            return min(s, 50.0), "果腹已有能免费用的普通腿，包紧且缺大飞", ["BV1mQyuzeEAS 1:43:00"]
    if L.same_name(name, PELLO):
        if (floor == 2 and shop.kind == "secret" and low_early_collection(ctx)
                and not L.holds(ctx, PELLO) and (L.box_free_of(ctx) or 0) >= 2):
            from bfpilot import policy_shop as PS, types as T
            plan = PS.plan_ahead(ctx, floor) or {}
            legs, kinds = PS._shop_departure(ctx, floor)
            if plan.get("confirmed_exit") and legs and legs[-1].get("purpose") == "exit":
                usable = {name for name, spec in L._soon_movers(ctx) if T.item_can_target(spec, T.NodeKind.WISH)}
                for leg in legs:
                    if (leg.get("purpose") == "visit" and kinds.get(tuple(leg["cell"])) == T.NodeKind.WISH.value
                            and L.key(leg.get("via") or "") in usable):
                        return max(65.0, s), "离开本店的既定路线会用加工品进得偿再到出口，佩洛可额外触发一藏", ["R-N-21"]
        return pello_score(ctx, floor, s)
    if L.same_name(name, CORN):
        cb = corn_clear_bonus(ctx, floor, cash, clear_line, s)
        if cb is not None:
            return cb
    out_s, whys, cites = s, [], []
    rb = remnant_buy_bonus(ctx, name, floor)
    if rb is not None and s > 0:
        out_s += rb[0]
        whys.append(rb[1])
        cites.append("CIV-INV-46")
    pr = pressure(ctx, name, cat, floor)
    if pr is not None and s > 0:
        out_s += pr[0]
        whys.append(pr[1])
        cites.append("CIV-INV-38")
    if whys:
        return out_s, "；".join(whys), cites
    return None


def shelf_post(ctx: Any, out: list, floor: Optional[int], cash: Optional[int]) -> list:
    """#20 after every other shop rule (policy_shop.wants end): [(item, score, why, cites)] → adjusted, re-sorted.
    When both purchases leave 20 ingots, prefer 迷藏 on F1 (金乌) and 失落之钥 on F2 (凉笙)."""
    if not applies(ctx) or not out or _floor(ctx, floor) > 2 or cash is None:
        return out
    L = _L()
    res = [list(t) for t in out]
    mys = next((t for t in res if L.same_name(t[0].name, MYSTERY)), None)
    key = next((t for t in res if L.same_name(t[0].name, KEY)), None)
    if mys is not None and mys[0].price is not None and cash - int(mys[0].price) < 20 and mys[1] > 60.0:
        mys[1] = 60.0
        mys[2] += (f"；迷藏：买后只剩 {cash - int(mys[0].price)} 锭（<20）→ 不算必买（混进旅行绒 / 无缘果，一层 12 锭到二层"
                   f"黄店难回本；{CITE_LS} 21:19–21:32）")
        mys[3] = list(mys[3]) + ["CIV-INV-20"]
    both = (key is not None and mys is not None and key[1] > 0 and mys[1] > 0
            and key[0].price is not None and mys[0].price is not None)
    if both and _floor(ctx, floor) == 1 and cash - max(mys[0].price, key[0].price) >= 20:
        mys[1] = max(mys[1], key[1] + 0.5)
        mys[2] += "；金乌一层先买迷藏，钥匙的锭数要等指挥等级10（2:43–3:04）"
        mys[3] = list(mys[3]) + ["BV1xhHu6bEy3 2:43"]
    elif both and _floor(ctx, floor) == 2 and cash - int(key[0].price) >= 20 and key[1] <= mys[1]:
        key[1] = mys[1] + 0.5
        key[2] += f"；失落之钥略高于迷藏（等效前期希望藏，四层中段 10 级拿 50 锭；{CITE_LS} 21:46–21:58）"
        key[3] = list(key[3]) + ["CIV-INV-20"]
    res = [tuple(t) for t in res]
    res.sort(key=lambda t: (-t[1], t[0].price or 0))
    return res


def pick_adjust(ctx: Any, name: str, cat: str, v: float, floor: Optional[int] = None
                ) -> Optional[tuple[float, str, list[str]]]:
    """Battle reward / N选1 part pick: the same box pressure, the 大飞 for 余径 and 涂装佩洛 rules."""
    if not applies(ctx):
        return None
    L = _L()
    if L.same_name(name, "重弹簧"):
        from bfpilot import civ_207
        if civ_207.spare_spring(ctx, floor):
            return min(v, 50.0), "果腹已有能免费用的普通腿，包紧且缺大飞", ["BV1mQyuzeEAS 1:43:00"]
    if L.same_name(name, PELLO):
        offer = pello_score(ctx, floor, v)
        from bfpilot import types as T
        if (_floor(ctx, floor) == 1 and low_early_collection(ctx)
                and (L.box_free_of(ctx) or 0) >= 3 and not L.holds(ctx, PELLO)
                and offer and offer[0] < 12 and any(T.item_can_target(spec, T.NodeKind.WISH)
                        and mover != L.key("喷气背包") for mover, spec in L._soon_movers(ctx))):
            return 12.0, "免费抉择、包有余位，可留佩洛给下一层；须用加工品进得偿才会获得藏品", offer[2]
        return offer
    out_v, whys, cites = v, [], []
    rb = remnant_buy_bonus(ctx, name, floor)
    if rb is not None:
        out_v += rb[0]
        whys.append(rb[1])
        cites.append("CIV-INV-46")
    pr = pressure(ctx, name, cat, floor)
    if pr is not None:
        out_v += pr[0]
        whys.append(pr[1])
        cites.append("CIV-INV-38")
    return (out_v, "；".join(whys), cites) if whys else None

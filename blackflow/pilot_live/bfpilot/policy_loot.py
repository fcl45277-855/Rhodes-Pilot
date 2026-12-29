"""bfpilot.policy_loot - loot pages, N选1 picks, the parts box, discards (DESIGN §8.7).  Owner: D.

Every public decide_* returns a `Decision` whose (action, reason, cites) is the (choice, reason, citation)
triple.  Helper functions that rank things return explicit tuples: pick_value -> (value, why, cites),
discard_choice_explained -> (name | None, why, cites).

Rules implemented: R-L-01..04, R-L-20..22, R-L-30..33, H-11, R-SH-16 (concept values), R-F-57 (engines);
knowledge integration 2026-11-11 (policy_overlays/40_loot.json): discard_exceptions keep_if / drop_earlier_if /
果腹 move_later_if, 两次件合计保留1, discard_low_durability, box ratio tie-break, loot_pick_overrides, 筛藏 bonus.
Pure: reads only ctx.state / ctx.vars / ctx.pd / ctx.kb, never writes files, never calls ark.

This module also holds the small D-internal helpers (context readers, action builders, relic value model)
that policy_shop imports.  Nothing here ever builds an investment action (H-02).
"""
from __future__ import annotations

import dataclasses
import json
import re
import unicodedata
from typing import Any, Optional

from bfpilot import policy_ops as O           # profile helpers + the 3-valued condition evaluator (no cycle)
from bfpilot import policyload as _policyload
from bfpilot import types as T
from bfpilot.safety import forbidden_text_hit
from bfpilot.types import (Action, ActKind, Alternative, Ctx, Decision, DecisionKind, Expect, Page, PageKind,
                           PartEntry, Pending, PickCard, Safety)

# ==========================================================================================================
# shared helpers (D-internal; policy_shop imports these)
# ==========================================================================================================
_QUOTES = "“”\"「」『』'‘’"


def norm(s: str) -> str:
    """NFKC, spaces removed (same contract as parse.norm / policy_common.norm)."""
    return unicodedata.normalize("NFKC", s or "").replace(" ", "").replace("　", "")


def key(s: str) -> str:
    """Name key for comparisons: norm + quotes stripped."""
    k = norm(s)
    for q in _QUOTES:
        k = k.replace(q, "")
    return k


def same_name(a: str, b: str) -> bool:
    """Exact key match, or one is a prefix of the other (OCR may cut names; ≥2 chars)."""
    ka, kb = key(a), key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    short, long_ = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
    return len(short) >= 2 and long_.startswith(short)


_PD_CACHE: dict[str, Any] = {}


def pd_raw(ctx: Ctx) -> dict:
    """The policy_data dict, whatever ctx.pd is (PolicyData, dict, or None in bare unit tests)."""
    pd = ctx.pd
    if isinstance(pd, dict):
        return pd
    raw = getattr(pd, "raw", None)
    if isinstance(raw, dict):
        return raw
    if "raw" not in _PD_CACHE:                      # fallback only when no PolicyData was given
        _PD_CACHE["raw"] = _policyload.load_policy_raw()
    return _PD_CACHE["raw"]


def pdget(ctx: Ctx, dotted: str, default: Any = None) -> Any:
    cur: Any = pd_raw(ctx)
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def var(ctx: Ctx, name: str, default: Any = None) -> Any:
    v = (ctx.vars or {}).get(name) if ctx.vars is not None else None
    return default if v is None else v


def floor_of(page: Optional[Page], ctx: Ctx) -> Optional[int]:
    if page is not None and page.hud is not None and page.hud.floor is not None:
        return page.hud.floor
    v = var(ctx, "floor")
    return v if v is not None else ctx.state.floor


def cash_of(page: Optional[Page], ctx: Ctx, shop_ingots: Optional[int] = None) -> Optional[int]:
    if shop_ingots is not None:
        return shop_ingots
    if page is not None and page.hud is not None and page.hud.ingots is not None:
        return page.hud.ingots
    v = var(ctx, "cash")
    return v if v is not None else ctx.state.ingots


def ap_of(page: Optional[Page], ctx: Ctx) -> Optional[int]:
    if page is not None and page.hud is not None and page.hud.ap is not None:
        return page.hud.ap
    v = var(ctx, "ap")
    return v if v is not None else ctx.state.ap


def ending_of(ctx: Ctx) -> str:
    return str(var(ctx, "target_ending") or ctx.state.target_ending or ctx.config.target_ending or "I")


def life_of(ctx: Ctx) -> Optional[int]:
    """Life for rules: None when unknown or stale (a battle happened since it was read)."""
    if ctx.state.life_stale:
        return None
    return ctx.state.life


def box_free_of(ctx: Ctx) -> Optional[int]:
    v = var(ctx, "box_free")
    if v is not None:
        return int(v)
    st = ctx.state
    if st.box_cap is not None and st.box_count is not None:
        return st.box_cap - st.box_count
    return None


def held_parts(ctx: Ctx) -> list[str]:
    return [p.name for p in ctx.state.parts]


def holds(ctx: Ctx, name: str) -> int:
    """How many parts/relics with this name are held (relics count once)."""
    n = sum(1 for p in ctx.state.parts if same_name(p.name, name))
    n += sum(1 for r in ctx.state.relics if same_name(r, name))
    return n


def squad_names(ctx: Ctx) -> list[str]:
    return [o.name for o in ctx.state.squad if not o.hired]


def op_entry(ctx: Ctx, name: str) -> Optional[T.OperatorEntry]:
    for o in ctx.state.squad:
        if same_name(o.name, name):
            return o
    return None


def temporary_op(o: Optional[T.OperatorEntry]) -> bool:
    """A one-battle operator that is not a real member: an 应急干员 (hired: 应急雇佣 / the 「应急干员X将在本次战斗后
    离开」 dialog, emergency_ops.mark) or a temp entry that was never recruited (后备精通 临时机械师, 03§1 #7).  A (临时)
    recruit (source 'recruit') is a normal member.  User 2026-11-13 16:30 「现在的机械师是临时的，只能用一次」."""
    if o is None:
        return False
    return bool(o.hired) or (bool(o.temp) and (o.source or "") not in ("recruit", "hire"))


def member_entry(ctx: Ctx, name: str) -> Optional[T.OperatorEntry]:
    """op_entry without temporary operators (shop / 典训 targets: run 25 bought 铁卫-新典训 for the 应急 机械师)."""
    for o in ctx.state.squad:
        if same_name(o.name, name) and not temporary_op(o):
            return o
    return None


def main_c(ctx: Ctx) -> str:
    """The run's main carry.  BUG-HX-01 (幻术杯 青岛萌香 BV1aqWa66EUV S05 / S07, 55:46–1:04:50 予愿局): ctx.vars comes
    from policy_common.derive_vars, which never exports main_c → this used to fall back to 维什戴尔 in every run, so a
    予愿 / 洁开 shop scored 狙击 / 远程协议 tickets 85–91 (「主C 维什戴尔还没招到」) and could dip into the reserve.
    Fallback = policy_ops.main_carry (flags.main_c, else the first MAIN_CARRIES member in the squad, else 维什戴尔)."""
    mc = var(ctx, "main_c")
    if mc:
        return str(mc)
    try:
        return str(O.main_carry(ctx) or "维什戴尔")
    except Exception:                                   # noqa: BLE001 - a broken squad view keeps the old default
        return "维什戴尔"


def main_c_e2(ctx: Ctx) -> Optional[bool]:
    v = var(ctx, "main_c_e2")
    if v is not None:
        return bool(v)
    o = op_entry(ctx, main_c(ctx))
    return None if o is None else o.promoted


def mech_state(ctx: Ctx) -> tuple[bool, Optional[bool]]:
    """(mech_in_team, mech_e2)."""
    v_in, v_e2 = var(ctx, "mech_in_team"), var(ctx, "mech_e2")
    o = member_entry(ctx, "机械师")                 # a temporary / 应急 机械师 is not 'in the team' (user 11-13)
    in_team = bool(v_in) if v_in is not None else (o is not None and not o.hired)
    e2 = bool(v_e2) if v_e2 is not None else (None if o is None else o.promoted)
    return in_team, e2


# ---- squad profiles (T0 文明开化 / 多边贸易, else 通用) ----------------------------------------------------------
def squad_profile(ctx: Ctx) -> str:
    return O.squad_profile(ctx)


def is_multitrade(ctx: Ctx) -> bool:
    return O.is_multitrade(ctx)


def cond_true(ctx: Ctx, expr: Optional[str], page: Optional[Page] = None, extra: Optional[dict] = None
              ) -> Optional[bool]:
    """policy_data condition over policy_ops.build_vars (+ extra); None = unknown."""
    if expr is None:
        return None
    v = O.build_vars(ctx, page)
    if extra:
        v.update({k: x for k, x in extra.items() if x is not None})
    val, _ = O.cond(str(expr), v, O.cond_funcs(ctx))
    return val


def profile_relic_tiers(ctx: Ctx) -> dict[str, str]:
    """key(name) -> must | good | skip from the active T0 profile's items_relics (通用: empty = default tables)."""
    prof = squad_profile(ctx)
    if prof == O.GENERIC_PROFILE:
        return {}
    out: dict[str, str] = {}
    for sec, tier in (("situational_growth", "good"), ("situational_power", "good"), ("must", "must"),
                      ("avoid", "skip")):
        for n in O.profile_names(ctx, "items_relics", sec, prof):
            out[key(n)] = tier
    return out


_ROMAN_ENDINGS = {"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV"}


def sub_profile_relic_tiers(ctx: Ctx) -> dict[str, str]:
    """2026-11-11 wiring CC-FT-03: key(name) -> must | good | skip from the active SUB-profile's items_relics
    (堡垒战术 on 通用; PolicyData.sub_key).  Entries are 「a / b / c（Ⅲ …）」: every name before the qualifier counts,
    an ending numeral (Ⅰ–Ⅳ) in the qualifier limits the row to that target ending, 「只一个」 rows turn to skip once
    one is held.  Category words (「攻速 / 技力藏」) never match a relic key, so they are harmless.  Precedence in
    relic_values: below the T0 profile and below relic_tiers.conditional (same level as a conditional row)."""
    sub = O.squad_sub_profile(ctx)
    if not sub:
        return {}
    sec = O.profile_doc(ctx, sub).get("items_relics") or {}
    if not isinstance(sec, dict):
        return {}
    ending = ending_of(ctx)
    out: dict[str, str] = {}
    for part, tier in (("must", "must"), ("situational", "good"), ("situational_growth", "good"),
                       ("situational_power", "good"), ("avoid", "skip")):
        for entry in sec.get(part) or []:
            if not isinstance(entry, str):
                continue
            base, qual = _strip_qual(entry)
            ends = {e for r, e in _ROMAN_ENDINGS.items() if r in qual}
            if ends and ending not in ends:
                continue
            for n in re.split(r"\s*/\s*", base):
                k = key(n)
                if not k:
                    continue
                t = tier
                if t == "must" and "只一个" in qual and holds(ctx, n):
                    t = "skip"
                out.setdefault(k, t)
    return out


def profile_must_buy(ctx: Ctx) -> set[str]:
    """The T0 profile's must-buy relics (文明开化: 悲伤的红 / 迷藏) - exempt from the floor-1 spend cap (CC-11)."""
    prof = squad_profile(ctx)
    if prof == O.GENERIC_PROFILE:
        return set()
    return {key(n) for n in O.profile_names(ctx, "items_relics", "must", prof)}


def conditional_relic_tiers(ctx: Ctx, page: Optional[Page] = None) -> dict[str, str]:
    """relic_tiers.conditional entries whose `if` holds now (unknown = not)."""
    out: dict[str, str] = {}
    rows = [c for c in pdget(ctx, "relic_tiers.conditional", []) or []
            if isinstance(c, dict) and c.get("relic") and c.get("tier") and c.get("if")]
    if not rows:
        return out
    v, funcs = O.build_vars(ctx, page), O.cond_funcs(ctx)
    for c in rows:
        if O.cond(str(c["if"]), v, funcs)[0] is True:
            out[key(c["relic"])] = str(c["tier"])
    return out


# CC-12 (文明开化 CIV-52 / CIV-74): item use costs and keeps per profile.  policy_nodes owns ITEM_USE_COST and
# plan_items; it should call item_use_cost() / item_keep() so the profile numbers reach the route planner.
_CIV_USE_COST = {"老妈妈的融雪": 8.0, "坎诺特的触须": 6.0, "一次性喷气背包": 15.0}
_CIV_STRUCTURAL_COST_F1_4 = 40.0


def item_use_cost(name: str, ctx: Ctx, floor: Optional[int], default: float) -> float:
    """Cost (route value) of spending one use of `name` on `floor` under the active profile."""
    k = key(name)
    if squad_profile(ctx) == "文明开化":
        if k == "结构性原理" and (floor or 1) <= 4:
            return _CIV_STRUCTURAL_COST_F1_4
        if k in _CIV_USE_COST:
            return _CIV_USE_COST[k]
    return default


def item_keep(name: str, ctx: Ctx, floor: Optional[int]) -> int:
    """Uses / copies of `name` that must stay unused on `floor` (文明开化: 结构性原理 ≥1 use to floor 5,
    2 when the user asked for 二四连打; 触须 1 from floor 4)."""
    k = key(name)
    if squad_profile(ctx) != "文明开化":
        return 0
    f = floor or 1
    if k == "结构性原理" and f <= 4:
        return 2 if (ctx.state.flags or {}).get("user_requests_24") else 1
    if k == "坎诺特的触须" and f >= 4:
        return 1
    return 0


def guard_text(s: str) -> str:
    """DESIGN §3.5: first ≤8 chars of norm(s), cut at | @ # ; : / + , ; leading digits removed."""
    t = norm(s)
    m = re.search(r"[|@#;:/+,：]", t)
    if m:
        t = t[:m.start()]
    t = t.lstrip("0123456789")
    return t[:8]


def fmt_xy(xy: T.XY) -> str:
    return f"{int(xy[0])},{int(xy[1])}"


def find_action(page: Page, kind: ActKind, *, name: Optional[str] = None, xy: Optional[T.XY] = None,
                contains: Optional[str] = None) -> Optional[Action]:
    """First typed action of this kind that matches EVERY given filter.

    name: same_name(target) or name inside the label (an action without a target passes);
    xy: equal tap point (an action without xy passes); contains: substring of target or label.
    No filter → the first action of that kind.  An xy hit whose target names something else is rejected
    (the payload may have changed since parse built the actions)."""
    for a in page.actions:
        if a.kind != kind:
            continue
        if contains is not None and not (norm(contains) in norm(a.target) or norm(contains) in norm(a.label)):
            continue
        if name is not None and a.target and not (same_name(a.target, name) or key(name) in key(a.label)):
            continue
        if xy is not None and a.xy is not None and tuple(a.xy) != tuple(xy):
            continue
        return a
    return None


def mk_action(kind: ActKind, label: str, xy: T.XY, settle: str, *, target: str = "", guards: Optional[list] = None,
              cost: Optional[dict] = None, safety: Safety = Safety.OK, rule: str = "", meta: Optional[dict] = None,
              extra: str = "") -> Action:
    """Build an Action from a coordinate of THIS page's payload (DESIGN §8.2) with the §5.1 template."""
    script = f"tap {fmt_xy(xy)}"
    if extra:
        script += "; " + extra
    if settle:
        script += "; " + settle
    return Action(kind=kind, label=label, target=target or label, xy=(int(xy[0]), int(xy[1])), script=script,
                  guards=list(guards or []), cost=dict(cost or {}), safety=safety, rule=rule, meta=dict(meta or {}))


def swipe_action(name: str, label: str) -> Action:
    (x1, y1), (x2, y2), verb = T.SWIPES[name]
    return Action(kind=ActKind.SCROLL, label=label, target=name, xy=None,
                  script=f"{verb} {x1},{y1} {x2},{y2}; ready 2", meta={"swipe": name})


def scroll(page: Page, name: str, label: str) -> Action:
    for a in page.actions:
        if a.kind == ActKind.SCROLL and (a.target == name or a.meta.get("swipe") == name):
            return a
    return swipe_action(name, label)


def act(action: Action, reason: str, cites: list[str], **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.ACT, action=action, reason=reason, cites=_dedup(cites), **kw)


def stop(question: str, reason: str, cites: list[str], **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.STOP, question=question, reason=reason, cites=_dedup(cites), **kw)


def _dedup(xs: list[str]) -> list[str]:
    out: list[str] = []
    for x in xs:
        if x and x not in out:
            out.append(x)
    return out


def pending_of(ctx: Ctx, *kinds: str) -> Optional[Pending]:
    p = ctx.state.pending
    if p is not None and (not kinds or p.kind in kinds):
        return p
    return None


# H-02 / H-05 guard shared by every D decision ------------------------------------------------------------
_INVEST_RE = re.compile(r"余额提取|确认提取|投资入口|前瞻性投资|^余额\d+$|存入|投资")
_ORIGINITE_RE = re.compile(r"至纯源石|合成玉|提货券|源石(?![一-鿿])")   # run 24/25: 「源石技艺」 / 「源石侵染」 flavour and the collectible 「源石鸢尾花」 tripped the old 源石(?!锭|技艺|虫); bare 源石 is the currency only when no CJK char follows
_INVEST_ZONES = [((521, 253), 50), ((953, 313), 60), ((543, 313), 60)]


def investment_like(a: Action, page: Optional[Page] = None) -> bool:
    """True when the action could open / operate 前瞻性投资 (H-02).

    Text check always.  Coordinate check: within 50 px of the bank entry this shop page actually shows
    (`投资: … 余额N@x,y`), or within the investment page's button zones.  (A fixed 521,253 zone would also
    hit a real shelf slot at 506,253 after the rows scroll up — fixture shop_buy_3.)"""
    for s in (a.target, a.label):
        if s and _INVEST_RE.search(norm(s)):
            return True
    zones: list[tuple[T.XY, int]] = []
    if page is not None:
        pay = page.payload
        if isinstance(pay, T.ShopPage):
            if pay.investment_xy is not None:
                zones.append((pay.investment_xy, 50))
        elif page.kind in (PageKind.INVESTMENT, PageKind.INVESTMENT_CONFIRM):
            zones.extend(_INVEST_ZONES)
            zones.append(((984, 491), 40))          # 确认提取 / 确认投资
    else:
        zones.extend(_INVEST_ZONES)
    if a.kind != ActKind.CANCEL:
        for m in re.finditer(r"tap\s+(\d+),(\d+)", a.script or ""):
            xy = (int(m.group(1)), int(m.group(2)))
            if any(T.near(xy, c, r) for c, r in zones):
                return True
    return a.kind == ActKind.FORBIDDEN


def originite_like(text: str) -> bool:
    return bool(_ORIGINITE_RE.search(norm(text or "")))


def final_check(d: Decision, page: Page, ctx: Optional[Ctx] = None) -> Decision:
    """Last line of defence inside D: never an investment / originite / forbidden / battle action.
    user 2026-11-11 20:00 金乌 wins: the one exception is the 金乌 CIV-61 deposit step (ActKind.INVEST_DEPOSIT) that
    bfpilot.jinwu.deposit_step_ok accepts for THIS page and state (needs ``ctx``); withdraw never."""
    a = d.action
    if d.kind not in (DecisionKind.ACT, DecisionKind.WAIT) or a is None:
        return d
    if a.kind == ActKind.INVEST_DEPOSIT:
        from bfpilot import bank as _bk                # imports types / jinwu only
        if ctx is not None and _bk.step_ok(a, page, ctx):     # bank_mode guide only → jinwu.deposit_step_ok
            return d
        return stop(f"D 策略拒绝执行: {a.label} 不符合金乌六层存款规则（层 / 现金 / 页面 / 金额）。请在聊天里决定下一步。",
                    "INVEST_DEPOSIT 不符合 jinwu.deposit_step_ok", list(d.cites) + ["H-02"])
    if a.kind == ActKind.BANK_RESERVE:
        from bfpilot import bank as _bk
        if ctx is not None and _bk.step_ok(a, page, ctx):     # bank_mode reserve: the recomputed one-tap step
            return d
        return stop(f"D 策略拒绝执行: {a.label} 不是 bank_mode=reserve 这一页重算出来的存取步骤。请在聊天里决定下一步。",
                    "BANK_RESERVE 不符合 bank.step_ok", list(d.cites) + ["H-02"])
    bad = None
    if a.safety == Safety.FORBIDDEN or a.kind in (ActKind.FORBIDDEN, ActKind.BATTLE_START):
        bad = f"动作 {a.label} 被标记为禁止"
    elif a.kind != ActKind.CANCEL and investment_like(a, page):
        bad = f"动作 {a.label} 涉及前瞻性投资"
    elif page.kind in (PageKind.INVESTMENT, PageKind.INVESTMENT_CONFIRM) and (
            a.kind != ActKind.CANCEL or not re.search(r"算了|取消|cancel", a.target + a.script)
            or re.search(r"提取|投资|存入", norm(a.target))):     # parse labels it '算了 (不提取)': check target
        bad = f"投资页上只允许 算了/取消，{a.label} 不是"
    elif originite_like(a.target) or originite_like(a.label):
        bad = f"动作 {a.label} 涉及源石 / 合成玉 / 提货券"
    elif a.safety == Safety.NEEDS_USER or a.kind in (ActKind.POKE, ActKind.OTHER):
        bad = f"动作 {a.label} 需要用户选择"
    if bad is None:
        return d
    return stop(f"D 策略拒绝执行: {bad}。请在聊天里决定下一步。", bad, list(d.cites) + ["H-02", "H-05", "H-07"])


# ==========================================================================================================
# item categories and part values
# ==========================================================================================================
NATURALS = {"板藤", "回声玉米", "多生苔藓", "雾滚草", "浪花", "霜晶树", "恋心草", "恋家果", "光彩松露", "笼控器",
            "薄葬草", "血蕈", "枯苔藓球", "无缘果",
            "生逝", "血橙", "旅行绒",   # cross-area (shop chunk 4): DLC1 naturals; without kb 「生逝」 read as a relic
            "种荚"}   # BUG-MZ-01 (绵阳怪兽 BV1i8Wa6LE4k V5b): rc_scrap GOODS 自然物; was 'relic' → bought as 表外藏品 for 6 锭
CONCEPT_PREFIXES = ("白模", "涂装")
# concept parts whose names lack the 白模 / 涂装 prefix (DB rc_scrap P_07; loot_discard 2026-11-11)
EXTRA_CONCEPTS = {"洛伦茨之眼"}
TICKET_CLASSES = {"重装": ["重装"], "狙击": ["狙击"], "医疗": ["医疗"], "术师": ["术师"], "近卫": ["近卫"],
                  "先锋": ["先锋"], "辅助": ["辅助"], "特种": ["特种"], "精英远程": ["医疗", "狙击"],
                  "远程": ["医疗", "狙击", "术师"], "高级人事": ["*"], "资深": ["*"]}
CORE_CLASS = {"维什戴尔": "狙击", "圣聆初雪": "术师", "机械师": "重装", "酒神": "辅助", "凯尔希·思衡托": "医疗",
              "予愿安洁莉娜": "特种", "赤刃明霄陈": "近卫", "凛御银灰": "先锋", "结城理": "特种", "克莱门莎": "近卫"}


def move_spec(name: str) -> Optional[T.MoveItemSpec]:
    k = key(name)
    k = T.MOVE_ITEM_ALIASES.get(k, k)
    return T.MOVE_ITEMS.get(k)


WIN_SEED_CAT_ON = True                  # WIN-LT-SEEDCAT (2026-11-15 winners' adoption): a 种子 card hinted 自然物 is a seed


def item_category(name: str, ctx: Optional[Ctx] = None, hint: Optional[str] = None) -> str:
    """'move' | 'natural' | 'concept' | 'seed' | 'passive' | 'ticket' | 'dianxun' | 'relic'."""
    if hint:
        h = {"加工品": "move", "自然物": "natural", "概念体": "concept", "种子": "seed", "收藏品": "relic"}.get(hint)
        if WIN_SEED_CAT_ON and h == "natural" and key(name) == "种子":
            # WIN-LT-SEEDCAT (摩根和外公 BV1onWD6PE9e 09:34, frame 000574000: the 2选1 card header of 种子 reads 「自然物」, so
            # the hint made it 'natural' (25, 「不在 1 层自然物排序里」) and the F1–2 seed row (60) never ran → 涂装黎博利 45 won;
            # the card read itself was right: left 种子, right 涂装黎博利).  The unhinted path already says 'seed'.
            return "seed"
        if h == "move" and move_spec(name) is None and ctx is not None:
            row = _kb_item(ctx, name)
            if row and str(row.get("scrap_type", "")).upper() == "PASSIVE":
                return _kb_passive_cat(row)
        if h:
            return h
    k = key(name)
    if move_spec(k) is not None:
        return "move"
    if "种子" in k:
        return "seed"
    if k.startswith(CONCEPT_PREFIXES) or k in EXTRA_CONCEPTS:
        return "concept"
    if k in NATURALS:
        return "natural"
    if k.endswith("招募券"):
        return "ticket"
    if k.endswith("新典训"):
        return "dianxun"
    if ctx is not None:
        row = _kb_item(ctx, name)
        if row:
            st = str(row.get("scrap_type", "")).upper()
            if st == "PASSIVE":
                return _kb_passive_cat(row)
            return {"MOVE": "move", "GOODS": "natural"}.get(st, "relic")
    return "relic"


def _kb_passive_cat(row: dict) -> str:
    """BUG-MZ-02 (2026-11-13): blackflow.db rc_scrap PASSIVE rows are the 概念体 (type_name 概念体: 白模 / 涂装 / 洛伦茨之眼)
    → 'concept' like the static table; a PASSIVE row with another type_name stays 'passive' (未建模)."""
    return "concept" if str(row.get("type_name") or "") == "概念体" else "passive"


def is_part(cat: str) -> bool:
    return cat in ("move", "natural", "concept", "seed", "passive")


def _kb_item(ctx: Ctx, name: str) -> Optional[dict]:
    kb = ctx.kb
    if kb is None or not hasattr(kb, "item"):
        return None
    try:
        return kb.item(key(name)) or kb.item(name)
    except Exception:                               # read-only DB problems never become a tap
        return None


def _strip_qual(entry: str) -> tuple[str, str]:
    m = re.match(r"^([^(（]+)[(（]([^)）]*)[)）]\s*$", entry)
    return (m.group(1).strip(), m.group(2)) if m else (entry.strip(), "")


def never_discard(name: str, ctx: Ctx) -> bool:
    k = key(name)
    for n in pdget(ctx, "never_discard", []) or []:
        nk = key(n)
        if k == nk or (nk == "种子" and "种子" in k) or (len(nk) >= 2 and k.startswith(nk)):
            return True
    if k == "涂装坎诺特":
        # 2026-11-11 wiring AU-63 / C-21 (discard_exceptions 涂装坎诺特 keep_if floor<=3): kept on floors 1-3 only
        # (白樱「大杯 / 区之间」、伯爵「一~三层留一个」); from floor 4 it is an ordinary concept part
        row = next((x for x in pdget(ctx, "discard_exceptions", []) or []
                    if isinstance(x, dict) and key(str(x.get("item", ""))) == k and x.get("keep_if")), None)
        if row is not None:
            return cond_true(ctx, str(row["keep_if"])) is not False
    return k.startswith("涂装")


def floor_unexplored(page: Optional[Page], ctx: Ctx) -> bool:
    """R-L-01 'this floor still has unexplored nodes'.  ctx.vars may say so; else AP ≥2 is taken as yes."""
    v = var(ctx, "floor_has_unexplored")
    if v is not None:
        return bool(v)
    ap = ap_of(page, ctx)
    return ap is not None and ap >= 2


GR_F1_LEGS_ON = True            # 2026-11-15 GUIDE-RECHECK GR-F1-LEGS (C01-105)
GR_F1_LEGS_SCORE = 75.0
GR_F1_MOSS_ON = True            # 2026-11-15 GUIDE-RECHECK GR-F1-MOSS (C01-121; overlay 99g loot_pick_overrides rows)


def legs_held(ctx: Ctx) -> int:
    """R-F-58: 'legs' = regular move items with ≥2 uses."""
    n = 0
    for p in ctx.state.parts:
        sp = move_spec(p.name)
        if sp and sp.pattern in ("chebyshev", "manhattan", "cross", "line") and sp.uses >= 2:
            n += 1
    return n


def part_value(name: str, cat: str, page: Optional[Page], ctx: Ctx) -> tuple[float, str, list[str]]:
    """Long-run value of holding one part (0-100), same scale for picks and for discard comparisons."""
    floor = floor_of(page, ctx) or 1
    ending = ending_of(ctx)
    k = key(name)
    if cat == "move":
        sp = move_spec(k)
        if k == "鸣笛":
            from bfpilot import civ_207
            if civ_207.whistle_saves_step(ctx, floor):
                return 62.0, "持果腹，鸣笛可免费进入下一场已规划的战斗，省下步行行动力", ["BV1mQyuzeEAS 1:40:20"]
        imm = [key(x) for x in pdget(ctx, "part_value.immediate_items", [])]
        lng = [key(_strip_qual(x)[0]) for x in pdget(ctx, "part_value.longterm_items", [])]
        if k in ("标准引擎",) and holds(ctx, "标准引擎") >= 2:
            return 15.0, "已有 2 个标准引擎，别带 3 个过层", ["R-F-57"]
        if sp is not None and not sp.carry and not floor_unexplored(page, ctx):
            return 10.0, f"{k} 不能带到下一层，本层已无要走的节点", ["R-F-51", "R-L-01"]
        if GR_F1_LEGS_ON and floor == 1 and legs_held(ctx) == 0 and sp is not None and sp.carry \
                and sp.pattern in ("chebyshev", "manhattan", "cross", "line") and sp.uses >= 2 \
                and not (k in imm and floor_unexplored(page, ctx)):
            # GR-F1-LEGS (手册01§4.5 「一层缺腿时战斗掉落优先拿加工品」, part_value.floor1_loot / AU-67, C01-105):
            # above the 70 naturals; matches MP-CARRY-F1 (carry_legs 1)
            return GR_F1_LEGS_SCORE, f"一层还没有腿：{k}（常规加工品 ≥2 次）优先于自然物", \
                ["GR-F1-LEGS", "C01-105", "part_value.floor1_loot"]
        if k in imm and floor_unexplored(page, ctx):
            i = imm.index(k)
            return 80.0 - 4 * i, f"本层还有未探节点，{k} 在即时价值表第 {i + 1} 位", ["R-L-01", "C-09"]
        if k == "力反馈方向盘" and ending == "IV":
            return 72.0, "结局Ⅳ线：力反馈方向盘是余径车票", ["R-F-53", "R-L-21"]
        if k == "报废轮子" and floor >= 5 and holds(ctx, "报废轮子") == 0:
            return 60.0, "保留 1 个报废轮子进六层", ["R-F-53"]
        if k in lng:
            i = lng.index(k)
            if WIN_EXO_F5_ON and k == key("试作外骨骼") and floor >= 5 and key("标准引擎") in lng \
                    and lng.index(key("标准引擎")) < i:
                # WIN-LT-EXO (摩根和外公 BV1onWD6PE9e L14: 试作外骨骼 over 标准引擎 on F5, its 3-tile line move used on F6)
                i2 = lng.index(key("标准引擎"))
                return 70.0 - 3 * i2 + 1.0, f"{k}：五层起排在标准引擎前（WIN-LT-EXO 摩根 L14）", \
                    ["R-L-02", "part_value.longterm_items", "WIN-LT-EXO"]
            return 70.0 - 3 * i, f"{k} 在长线加工品表第 {i + 1} 位", ["R-L-02", "part_value.longterm_items"]
        return unknown_part_score(k, cat, ctx, (30.0, f"{k} 不在加工品价值表里", ["R-L-02"]))
    if cat == "natural":
        if k == "枯苔藓球":
            return 5.0, "枯苔藓球估价很低", ["R-L-30"]
        if k == "笼控器":
            return 50.0 if floor <= 4 else 35.0, "笼控器：二三层黄店卖 16，四层有事件用途", ["R-SH-11", "手册01§7.2"]
        if k == key("恋心草"):
            # VOD-NA-LIFE-01 (钠镓 BV1CgW86nE7x): one leak kills → 恋心草 (held or offered) is worth little; the
            # LP-02 hold cap only judges a NEW one (pick_value / the 黄店 buy score), never the held plants' value
            from bfpilot import policy_events as _pe
            kill = _pe.one_leak_kills(ctx, floor)
            if kill:
                return na_lovegrass_low_value(ctx), f"{kill}：恋心草让每次漏怪多扣 1，先不要", list(_pe.NA_LIFE01_CITES)
        ll = low_life_natural(k, ctx)                      # VOD-TN-LP-01 / BUG-TN-02: 恋家果 over 恋心草 at low life
        if ll is not None:
            return ll
        rank = _natural_rank(floor, ctx)
        if k in rank:
            i = rank.index(k)
            return 70.0 - 5 * i, f"{floor} 层自然物排序第 {i + 1} 位", ["R-SH-14", "R-L-02"]
        never = [key(_strip_qual(x)[0]) for x in pdget(ctx, "natural_rank_by_floor.never_buy_normally", [])]
        if k in never:
            return 15.0, f"{k} 平时不买", ["R-SH-14"]
        return unknown_part_score(k, cat, ctx, (25.0, f"{k} 不在 {floor} 层自然物排序里", ["R-SH-14"]))
    if cat == "seed":
        if floor <= 2:
            return 60.0, "一二层：种子优先（种出零件 / 襁褓）", ["R-L-02", "R-SH-12"]
        return 40.0, "种子可在黄店种掉", ["R-SH-12"]
    if cat == "concept":
        v, why, cites = concept_value(k, page, ctx)
        if k == "白模狗" and not holds(ctx, k):
            from bfpilot import civ_207
            if civ_207.keep_dog(ctx, floor):
                v = max(v, 72.0)
                why += "；下一步装载加工品进店能拿藏品，也没有能直达的得偿所愿"
                cites = list(cites) + ["BV1mQyuzeEAS 1:46:20 / 1:59:00"]
        if (floor == 2 and k in ("白模鸟", "白模狗") and squad_profile(ctx) == "文明开化"
                and ctx.state.flags.get("visited_secret_merchant_f2")
                and any(holds(ctx, p) for p in ("恋心草", "生逝", "回声玉米", "霜晶树"))
                and (free := box_free_of(ctx)) is not None and free <= 1):
            soon = concept_soon(k, page, ctx)
            if soon and soon[0]:
                return max(61.0, v), why + "；二层黄店后背包紧、已有成长自然物，白模本层能兑现", cites + ["凉笙 BV1zVse6ZE4Z 18:41"]
        if floor <= 2 and v > 55.0 and not (k == "白模鱼" and ending == "IV"):
            return 55.0, why + "；一二层「种子 / 白模」二选一 → 种子优先", cites + ["part_value.early_seed_vs_white"]
        return v, why, cites
    if cat == "passive":
        return unknown_part_score(k, cat, ctx, (30.0, f"{k} 是被动零件，未建模", ["R-L-22"]))
    return 20.0, f"{k} 类别 {cat} 未建模", ["R-L-22"]


# VOD-TN-LP-01 + BUG-TN-02 (幻术杯 特南辛罗 BV1f7WD6KEWG 29:01 命2/4 锭5 2选1 拿恋家果, 29:42 黄店卖 +25; 青云 BV1D9Wb6wEiY
# 16:31 恋家果拿到就卖 32; pilot L3 「左 恋心草 25 vs 右 恋家果 15 → 拿 恋心草」 without looking at life): 恋心草 makes every
# leak cost 1 more 目标生命, 恋家果 is cash at the next shop.  Low life = 目标生命 ≤ life_max or 目标生命 + 护盾 ≤
# life_shield_max (a stale life counts: battles only take life); unknown → the old values.  Data vod_tn.low_life_naturals.
TN_LOW_LIFE_KEY = "vod_tn.low_life_naturals"
TN_LOW_LIFE_ON = True                   # module switch (old exact tests patch it off)
TN_LOW_LIFE_CITES = ["VOD-TN-LP-01", "BUG-TN-02", "特南辛罗 BV1f7WD6KEWG 29:01"]


def low_life_now(ctx: Ctx) -> Optional[str]:
    """Why life counts as low for VOD-TN-LP-01, or None (rule off / not low / unknown)."""
    cfg = pdget(ctx, TN_LOW_LIFE_KEY, None)
    if not TN_LOW_LIFE_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    from bfpilot import policy_events as _pe
    if _pe.WIN_LIFE_OFF_ON:
        return None          # WIN-LIFE-01: 特南辛罗 lost; 皮丶蛋丶丶 (won) bought 恋心草 at life 2 (BV1BHWa6DEoq #25)
    life = ctx.state.life
    if life is None:
        return None
    sh = int(getattr(ctx.state, "shield", None) or 0)
    if int(life) <= int(cfg.get("life_max", 2)):
        return f"目标生命 {life} ≤{cfg.get('life_max', 2)}"
    lmax = getattr(ctx.state, "life_max", None)
    lost = isinstance(lmax, int) and int(life) < int(lmax)
    # 2026-11-14 (VOD session): only once life has actually been lost — a fresh N16 run (max life 4, no shield)
    # must not skip 恋心草 (the top 多边 natural, sold 70 / 76 / 112) for the whole run
    if lost and int(life) + sh <= int(cfg.get("life_shield_max", 4)):
        return f"目标生命 + 护盾 {int(life) + sh} ≤{cfg.get('life_shield_max', 4)}（已掉血 {life}/{lmax}）"
    return None


def _na_farm(ctx: Ctx, floor: Optional[int], buy: bool) -> Optional[str]:
    """89j VOD-PD-ECO-01 恋心草 farm (policy_shop.lovegrass_farm); None when it does not hold / is not loaded."""
    try:
        from bfpilot import policy_shop as _S          # lazy: policy_shop imports this module
        return _S.lovegrass_farm(ctx, floor, buy=buy)
    except Exception:                                  # noqa: BLE001 - no farm data → no farm
        return None


def na_lovegrass_block(ctx: Ctx, floor: Optional[int], *, buy: bool = False) -> Optional[tuple[str, list[str]]]:
    """VOD-NA-LIFE-01 / VOD-NA-LP-02: why one more 恋心草 must not be taken / bought now, else None.  LIFE-01 (one leak
    kills now, or would after taking it) outranks the 89j farm; the LP-02 hold cap yields while the farm holds."""
    from bfpilot import policy_events as _pe
    kill = _pe.one_leak_kills(ctx, floor)
    if kill:
        return f"{kill}：恋心草让每次漏怪多扣 1，不再要", list(_pe.NA_LIFE01_CITES)
    fl = _pe._na_floor(ctx, floor)
    if _pe.NA_LIFE01_ON and not _pe.WIN_LIFE_OFF_ON and fl is not None and fl >= _pe.NA_LIFE01_FLOOR:
        k1 = _pe.leaks_to_die(ctx.state, extra_lovegrass=1)
        if k1 is not None and k1 <= 1:
            return (f"再拿 1 件恋心草就一次漏怪就死（leaks_to_die → {k1}，VOD-NA-LIFE-01），不要",
                    list(_pe.NA_LIFE01_CITES))
    cap = _pe.lovegrass_cap(ctx, floor)
    held = _pe.lovegrass_held(ctx.state)
    if cap is not None and held + 1 > cap:
        farm = _na_farm(ctx, fl, buy)
        if farm:
            return None                                # 89j: the 多边 money engine keeps its own gates
        return (f"恋心草已有 {held} 件，三层起最多拿 max(1,(生命+护盾−1)//2) = {cap} 件（VOD-NA-LP-02），不要",
                list(_pe.NA_LP02_CITES))
    return None


def na_lovegrass_low_value(ctx: Ctx) -> float:
    """The low-life value of a 恋心草 (vod_tn.low_life_naturals.values, 10)."""
    v = ((pdget(ctx, TN_LOW_LIFE_KEY, {}) or {}).get("values") or {}).get("恋心草", 10)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 10.0


def na_lovegrass_sell_n(ctx: Ctx, floor: Optional[int]) -> tuple[int, str, list[str]]:
    """VOD-NA-LIFE-01 / VOD-NA-LP-02: how many held 恋心草 to sell at this shop (0 = none) + why + cites."""
    from bfpilot import policy_events as _pe
    held = _pe.lovegrass_held(ctx.state)
    if held <= 0:
        return 0, "", []
    kill = _pe.one_leak_kills(ctx, floor)
    if kill:
        return held, f"{kill}：恋心草全卖（每株让每次漏怪多扣 1）", list(_pe.NA_LIFE01_CITES)
    cap = _pe.lovegrass_cap(ctx, floor)
    if cap is None or held <= cap:
        return 0, "", []
    if _na_farm(ctx, _pe._na_floor(ctx, floor), False):
        return 0, "", []                               # 89j farm holds: its own sell rules decide
    return held - cap, (f"恋心草 {held} 件 > 上限 max(1,(生命+护盾−1)//2) = {cap}：多出的 {held - cap} 件卖掉"
                        f"（VOD-NA-LP-02）"), list(_pe.NA_LP02_CITES)


# VOD-PH-BOX-01 (幻术杯 pharmarcist BV1npW16tEHp 47:04–47:44: 三层黑潭 + 熄日余径 4 连战后零件箱 19/12, 「当前零件数量过多，
# 无法移动」, 丢 7 件才能走; 解说 47:27「12 包里最好是自然物在 5~6 个左右」, 57:14「包里留一到两个空缺的位置…容错」):
#   * every squad: never BUY a natural that leaves fewer than natural_buy_free_min (2) free slots;
#   * every squad: before a chain of fights (熄日余径 / 黑潭 / 洞: a 误入奇境 or 余径 cell still in this floor's plan, or
#     already inside the 洞) keep free_before_chain (2) slots — no natural / concept / seed bought or picked into them, and
#     the 黄店 sells the lowest-value naturals until the room is there;
#   * not 多边贸易, a box_cap (12) box: hold at most natural_max (6) naturals (buy / pick stop there; before a chain the
#     extras are sold).  多边 keeps its natural farm (89i / 89j, user rule): only the two free-slot parts apply to it.
# Nothing here ever discards a part: it only shapes buys / picks and adds 黄店 sales (user: 「箱满了卖掉, 不要丢」).
# Data vod_ph.box_room (overlay 89q).
PH_BOX_ON = True                        # test switch: VOD-PH-BOX-01 box room (2 free before chains, ≤6 naturals on 12)
PH_BOX_KEY = "vod_ph.box_room"
PH_BOX_CITES = ["VOD-PH-BOX-01", "pharmarcist BV1npW16tEHp 47:04–47:44", "解说(幻术杯) BV1npW16tEHp 47:27",
                "解说(幻术杯) BV1npW16tEHp 57:14"]
PH_CAVE_FLOOR = 7                       # ark: 「进入新层: 第7层 未萌生的摇篮」 = inside a 黑潭 / 洞


def ph_box_cfg(ctx: Ctx) -> Optional[dict]:
    cfg = pdget(ctx, PH_BOX_KEY, None)
    if not PH_BOX_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    return cfg


def in_cave(ctx: Ctx, floor: Optional[int] = None) -> bool:
    """Inside a 黑潭 / 洞 (未萌生的摇篮): ark's cave floor number, the floor name, or flags.in_wonderland."""
    st = ctx.state
    f = floor if floor is not None else st.floor
    name = st.floor_name or ""
    if (st.flags or {}).get("in_wonderland"):
        return True
    if not isinstance(f, int) or isinstance(f, bool):
        return "未萌生的摇篮" in name
    return f >= PH_CAVE_FLOOR and "盲目者所见" not in name    # back on the outer floor the HUD floor is 1–6 again


def chain_fight_ahead(ctx: Ctx, floor: Optional[int]) -> Optional[str]:
    """VOD-PH-BOX-01: why a chain of fights (熄日余径 / 黑潭 / 洞) is still ahead, else None.  flags / vars
    chain_fight_ahead win; inside the 洞; else a 误入奇境 / 余径 cell in this floor's committed plan (flags.plan_ahead)."""
    ov = O.flag_or_var(ctx, "chain_fight_ahead")
    if ov is not None:
        return "后面要连打（flags.chain_fight_ahead）" if ov else None
    if in_cave(ctx, floor):
        return "在黑潭 / 洞里（每场都掉零件）"
    pa = (ctx.state.flags or {}).get("plan_ahead")
    if not isinstance(pa, dict) or floor is None or pa.get("floor") != floor:
        return None
    try:
        rem = O._remnant_keys(ctx)
    except Exception:                                  # noqa: BLE001 - no remnant data → only the 误入奇境 test
        rem = set()
    for v in pa.get("visits") or []:
        if not isinstance(v, dict):
            continue
        if v.get("kind") == T.NodeKind.WONDERLAND.value:
            return "本层计划还要进误入奇境（黑潭 / 洞连战）"
        c = v.get("cell")
        if isinstance(c, (list, tuple)) and len(c) == 2:
            try:
                if T.cell_key((int(c[0]), int(c[1]))) in rem:
                    return "本层计划还要进熄日余径（连战）"
            except (TypeError, ValueError):
                continue
    return None


def naturals_held(ctx: Ctx) -> int:
    return sum(1 for p in ctx.state.parts or [] if _part_cat(p, ctx) == "natural")


def ph_natural_cap(ctx: Ctx) -> Optional[int]:
    """VOD-PH-BOX-01: the natural hold cap on a box_cap box (not 多边贸易: its farm is the user's money engine)."""
    cfg = ph_box_cfg(ctx)
    if cfg is None or is_multitrade(ctx) or squad_profile(ctx) == "多边贸易":
        return None
    cap = ctx.state.box_cap if ctx.state.box_cap is not None else var(ctx, "box_cap")
    if cap is None or int(cap) != int(cfg.get("box_cap", 12)):
        return None
    return int(cfg.get("natural_max", 6))


def ph_part_block(ctx: Ctx, floor: Optional[int], cat: str, *, buy: bool) -> Optional[str]:
    """VOD-PH-BOX-01: why one more part of category `cat` must not be bought (buy=True) / picked now, else None.
    Move parts are never blocked here (the floor plan's moves)."""
    cfg = ph_box_cfg(ctx)
    if cfg is None or cat not in ("natural", "concept", "seed", "passive"):
        return None
    free = box_free_of(ctx)
    if cat == "natural" and buy and free is not None and free - 1 < int(cfg.get("natural_buy_free_min", 2)):
        return f"零件箱只剩 {free} 格：买自然物要留 {cfg.get('natural_buy_free_min', 2)} 格空位（VOD-PH-BOX-01）"
    chain = chain_fight_ahead(ctx, floor)
    need = int(cfg.get("free_before_chain", 2))
    if chain and free is not None and free - 1 < need:
        return f"{chain}：零件箱只剩 {free} 格，连战前留 {need} 格空位（VOD-PH-BOX-01）"
    cap = ph_natural_cap(ctx) if cat == "natural" else None
    if cap is not None and naturals_held(ctx) >= cap:
        return f"自然物已有 {naturals_held(ctx)} 件：{ctx.state.box_cap} 格零件箱最多 {cap} 件（VOD-PH-BOX-01）"
    return None


def ph_box_sell_n(ctx: Ctx, floor: Optional[int]) -> tuple[int, int, str]:
    """VOD-PH-BOX-01 at a shop before a chain: (slots to free, naturals over the cap, why); (0, 0, '') otherwise."""
    cfg = ph_box_cfg(ctx)
    if cfg is None:
        return 0, 0, ""
    chain = chain_fight_ahead(ctx, floor)
    if not chain:
        return 0, 0, ""
    free = box_free_of(ctx)
    need = int(cfg.get("free_before_chain", 2))
    n_free = max(0, need - free) if free is not None else 0
    cap = ph_natural_cap(ctx)
    n_nat = max(0, naturals_held(ctx) - cap) if cap is not None else 0
    if n_free <= 0 and n_nat <= 0:
        return 0, 0, ""
    bits = []
    if n_free > 0:
        bits.append(f"零件箱只剩 {free} 格、要留 {need} 格")
    if n_nat > 0:
        bits.append(f"自然物 {naturals_held(ctx)} 件 > {cap}")
    return n_free, n_nat, f"{chain}：" + "，".join(bits)


def low_life_natural(k: str, ctx: Ctx) -> Optional[tuple[float, str, list[str]]]:
    """part_value override for 恋心草 / 恋家果 (vod_tn.low_life_naturals.values) at low life; None = no change."""
    why = low_life_now(ctx)
    if why is None:
        return None
    vals = (pdget(ctx, TN_LOW_LIFE_KEY, {}) or {}).get("values") or {}
    hit = next((v for n, v in vals.items() if key(n) == k), None)
    if not isinstance(hit, (int, float)) or isinstance(hit, bool):
        return None
    if k == key("恋心草"):
        txt = f"{why}：恋心草让每次漏怪多扣 1 目标生命，先不要（VOD-TN-LP-01）"
    else:
        txt = f"{why}：{k} 下一家店就卖成现金，比恋心草安全（VOD-TN-LP-01）"
    return float(hit), txt, list(TN_LOW_LIFE_CITES)


def _natural_rank(floor: int, ctx: Ctx) -> list[str]:
    tab = pdget(ctx, "natural_rank_by_floor", {}) or {}
    f = str(max(2, min(6, floor)))                  # floor 1 has no row: use floor 2 ordering [推断]
    return [key(_strip_qual(x)[0]) for x in tab.get(f, [])]


AGIR_UNKNOWN_ON = True              # module switch (old exact-value tests patch it off)


def agir_unknown_value(ctx: Ctx, floor: int) -> Optional[float]:
    """BUG-MG-01 (摩根和外公 BV1onWD6PE9e L3 40:12, 2选1 涂装坎诺特 vs 涂装阿戈尔): with no 失与得 seen yet the 涂装阿戈尔 got 25
    and lost to the 30-point 「不在结局Ⅳ概念体表里」 fallback (涂装坎诺特, useless).  失与得 shows up on almost every floor 3–5
    (that run: floor 4 three steps from the entry, floor 5 two), so up to floor 5 an unknown future counts as likely:
    vod_mg.agir_unknown (overlay 89g) {max_floor, value}; value ≤ 0 / enabled false = off (old 25)."""
    cfg = pdget(ctx, "vod_mg.agir_unknown", None)
    if not AGIR_UNKNOWN_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:   # data = overlay 89g
        return None
    try:
        mx, val = int(cfg.get("max_floor", 5)), float(cfg.get("value", 40.0))
    except (TypeError, ValueError):
        return None
    if val <= 0 or floor > mx:
        return None
    return val


# VOD-MG-LP-01 (user 2026-11-14 「Yes, only if used soon」; 摩根和外公 BV1onWD6PE9e, 皮丶蛋丶丶 BV1BHWa6DEoq VOD-PD-SH-02,
# 青云 BV1D9Wb6wEiY, 特南辛罗 BV1f7WD6KEWG): a concept part (白模 / 涂装 …) is bought / picked only when it can fire soon =
# the committed floor plan item-enters its trigger node within the next 1–2 legs, or this floor's map memory still has
# an unvisited trigger node a held 加工品 can enter (AP not 0).  The first 熄日 / boss speed concept stays an ending
# item; ending Ⅳ keeps at most one.  Data vod_mg.concept_soon (overlay 89n).  Shop: score capped; N选1: value scaled.
CONCEPT_SOON_KEY = "vod_mg.concept_soon"
CONCEPT_SOON_ON = True                  # module switch (old exact-value tests patch it off)
CONCEPT_SOON_CITES = ["VOD-MG-LP-01", "用户 2026-11-14 「Yes, only if used soon」"]
_UNREVEALED = (T.NodeKind.UNKNOWN_SECRET, T.NodeKind.UNKNOWN_OMINOUS, T.NodeKind.UNREAD, T.NodeKind.UNSEEN,
               T.NodeKind.EXIT_UNSEEN, T.NodeKind.BOSS_UNSEEN)


def _concept_soon_cfg(ctx: Ctx) -> Optional[dict]:
    cfg = pdget(ctx, CONCEPT_SOON_KEY, None)
    if not CONCEPT_SOON_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    return cfg


def _soon_spec(k: str, cfg: dict, ctx: Ctx) -> Optional[dict]:
    """Trigger data of concept `k`: overlay items first, else macro_plan.passive_parts (rc_scrap trigger node)."""
    spec = next((v for n, v in (cfg.get("items") or {}).items() if key(n) == k and isinstance(v, dict)), None)
    if spec is not None and (spec.get("trigger") or spec.get("special")):
        return spec
    pp = pdget(ctx, "macro_plan.passive_parts", {}) or {}
    row = next((v for n, v in pp.items() if key(n) == k and isinstance(v, dict)), None)
    if isinstance(row, dict) and row.get("trigger"):
        return {**(spec or {}), "trigger": row["trigger"]}
    if WIN_CONCEPT_TABLE_ON and k in WIN_CONCEPT_TRIGGERS:
        # VOD-JN-CONCEPT-01 (living小唯 BV1jnWz6vEpu; blackflow.db rc_items usage_plain): concepts missing from both tables
        return {**(spec or {}), **WIN_CONCEPT_TRIGGERS[k]}
    return None


# VOD-JN-CONCEPT-01: the trigger table checked against blackflow.db rc_items (2026-11-15): 白模狗 = 「装载加工品移动至非作战节点
# 时，获得1个随机收藏品」 (EVENTS, already right), 白模鸟 = 作战 (BATTLES), 白模鱼 = 任意 (ALL), 涂装佩洛 = 得偿所愿, 涂装阿戈尔 =
# 失与得, 涂装坎诺特 = 安全的角落, 洛伦茨之眼 = 羽瞰点, 白模坎诺特 = 卖 ≥50 自然物 — all already in overlay 89n / macro passive
# parts; only 涂装黎博利 (「装载加工品移动至作战节点时，本次战斗我方单位攻击速度+35」) had no trigger row, so concept_soon never
# judged it.
WIN_CONCEPT_TABLE_ON = True
WIN_CONCEPT_TRIGGERS = {"涂装黎博利": {"trigger": ["BATTLES"], "label": "作战节点"}}


def _soon_keys(spec: dict, floor: int) -> set:
    try:
        from bfpilot import macroplan as MP
        tk = MP.TRIGGER_KEYS
    except Exception:                                   # noqa: BLE001
        tk = {}
    trig = spec.get("trigger") or []
    out: set = set()
    for t in (trig if isinstance(trig, list) else [trig]):
        out |= set(tk.get(str(t), (str(t),)))
    for t in ((spec.get("also_by_floor") or {}).get(str(floor)) or []):
        out.add(str(t))
    return out


def _soon_kind_ok(kind: T.NodeKind, keys: set) -> bool:
    if kind == T.NodeKind.PLAYER:
        return False
    if "*" in keys:
        return True
    info = T.KIND_INFO.get(kind)
    if info is not None and info.policy_key and info.policy_key in keys:
        return True
    if kind == T.NodeKind.UNKNOWN_OMINOUS:              # an unrevealed battle-type node is a fight
        return "battle" in keys
    if kind == T.NodeKind.UNKNOWN_SECRET:               # an unrevealed non-battle node (EVENTS trigger only)
        return "encounter" in keys and "safe_corner" in keys
    return False


def _soon_movers(ctx: Ctx) -> list[tuple[str, T.MoveItemSpec]]:
    """Held 加工品 with uses left that can be loaded for a chosen target (小八界 lands at random: not counted)."""
    out = []
    for p in ctx.state.parts or []:
        sp = move_spec(p.name)
        if sp is None or sp.pattern == "random":
            continue
        if p.uses_left is not None and int(p.uses_left) <= 0:
            continue
        out.append((key(p.name), sp))
    return out


def _soon_plan_hit(ctx: Ctx, floor: int, keys: set, steps: int, fm: Optional[T.FloorMemory]
                   ) -> Optional[tuple[int, str, str]]:
    """(step no., item, label) when the committed floor plan (flags.floor_plan) item-enters a trigger node within the
    next `steps` legs still ahead (legs whose destination is already visited are behind us)."""
    rec = (ctx.state.flags or {}).get("floor_plan")
    if not isinstance(rec, dict) or rec.get("floor") != floor:
        return None
    left = []
    for lg in rec.get("legs") or []:
        if not isinstance(lg, dict):
            continue
        dst = lg.get("dst") or []
        m = (fm.nodes or {}).get(f"{dst[0]},{dst[1]}") if fm is not None and len(dst) == 2 else None
        if m is not None and m.visited:
            continue
        left.append(lg)
    for i, lg in enumerate(left[:max(1, steps)], 1):
        mode = str(lg.get("mode") or "walk")
        lab = str(lg.get("label") or "")
        if mode != "walk" and lab and _soon_kind_ok(T.node_kind(lab), keys):
            return i, mode, lab
    return None


# GAP-MJ-03 (丶明久 BV1uK4u6LEL1 L06 `007631000`: 六层最后一家诡意行商已抢（「坎诺特离开了」）之后的 2 选 1, the pilot took 白模坎诺特
# 30 over 鸣笛 — it fires only on selling a ≥50 natural, and no shop is left; the winner took 鸣笛): on the run's last floor
# (policy_shop.run_last_floor) a sale-triggered concept is worthless once the floor's shops are behind us — the 六层 rob
# hand-off was made (flags.final_rob_asked_f6), or a shop on this floor was already visited and neither the map memory nor
# the committed plan has another 诡意行商 / 秘境行商 ahead.  The 白模狗 / 白模鸟 rules (LP-01 「only if used soon」) are untouched.
MJ_GAP03_ON = True
MJ_GAP03_CITES = ["GAP-MJ-03", "丶明久 BV1uK4u6LEL1 2:06:4x（L06 鸣笛）"]
_SHOP_KINDS = (T.NodeKind.STRANGE_SHOP, T.NodeKind.SECRET_SHOP)


def mj_no_shop_left(page: Optional[Page], ctx: Ctx, floor: int, fm: Optional[T.FloorMemory]) -> str:
    """GAP-MJ-03: why no shop is left this run ('' = one may still come / unknown)."""
    if not MJ_GAP03_ON:
        return ""
    try:
        from bfpilot import policy_shop as _PS
        last = _PS.run_last_floor(ctx)
    except Exception:                                   # noqa: BLE001
        last = 6
    if floor < last:
        return ""
    flags = ctx.state.flags or {}
    if flags.get("final_rob_asked_f6"):
        return f"{floor}层最后一家诡意行商已经过了（抢店那一步已做）"
    if fm is not None and any(m.kind in _SHOP_KINDS and not m.visited for m in (fm.nodes or {}).values()):
        return ""
    sv = flags.get("shop_visit")
    shops_mem = list(getattr(fm, "shops", {}) or {}) if fm is not None else []
    visited_here = bool(shops_mem) or (isinstance(sv, dict) and str(sv.get("key") or "").startswith(f"{floor}|"))
    if not visited_here:
        return ""
    try:
        from bfpilot import policy_shop as _PS
        ahead = _PS._shop_ahead(ctx, None, floor)
    except Exception:                                   # noqa: BLE001
        ahead = None
    if ahead:
        return ""
    if fm is None and ahead is None:
        return ""                                       # no map and no plan: unknown
    return f"{floor}层（最后一层）的商店已经进过，地图 / 路线上后面没有商店"


def concept_soon(name: str, page: Optional[Page], ctx: Ctx) -> Optional[tuple[bool, str, list[str]]]:
    """VOD-MG-LP-01: can this concept part fire soon?  (soon, why, cites); None = no opinion (rule off, not a concept,
    no trigger data, exempt, the first 熄日 / boss speed concept, or this floor's map is unknown)."""
    cfg = _concept_soon_cfg(ctx)
    if cfg is None or item_category(name, ctx) != "concept":
        return None
    k = key(name)
    floor = floor_of(page, ctx) or 1
    ending = ending_of(ctx)
    cites = list(CONCEPT_SOON_CITES)
    bi = cfg.get("boss_items") or {}
    bnames = [key(x) for x in bi.get("items") or []]
    if k in bnames and ending in [str(e) for e in bi.get("endings") or []]:
        held = sum(holds(ctx, n) for n in bnames)
        # WIN-LT-CONCEPT4 (皮丶蛋丶丶 BV1BHWa6DEoq #7 鸣笛 over 涂装黎博利 on F1; 青云 #23; the rule's own 「四、五层买」):
        # on the IV line before floor 4 the first 熄日 piece takes the normal 「fires soon」 test below
        early = WIN_CONCEPT_F4_ON and ending == "IV" and floor < 4 and held <= 0
        if held <= 0 and not early:
            return None                                 # the boss / 熄日 one: an ending item (old values)
        if not early:
            spare = k in [key(x) for x in bi.get("spare_ok") or []]
            mk = (bi.get("max_keep") or {}).get(ending)
            if mk is not None and held >= int(mk) and not spare:
                return False, f"结局{ending}：熄日进场件（白模鸟 / 涂装黎博利）已有 {held} 件，一件就够，不再拿{k}", cites
            if not spare:
                return None
            if holds(ctx, "涂装黎博利") or (ending == "I" and floor == 5):
                # policy_nodes.concept_kept_for_boss → no_item_into: the route never item-enters an ordinary fight
                return False, (f"已有攻速概念体留给 boss / 熄日，路线不让加工品进普通作战：多的{k}触发不了，不拿"), cites
            cites.append("VOD-ECON-WB-01")              # a spare 白模鸟 item-entered into a fight = 1 藏
        else:
            cites.append("WIN-LT-CONCEPT4")
    spec = _soon_spec(k, cfg, ctx)
    if spec is None:
        return None
    if squad_profile(ctx) in (spec.get("exempt_profiles") or []):
        return None
    lab = str(spec.get("label") or "触发节点")
    fm = floor_memory(ctx)
    if fm is not None and fm.floor != floor:
        fm = None
    if spec.get("special") == "natural_sale":
        gone = mj_no_shop_left(page, ctx, floor, fm)
        if gone:
            return False, f"{gone}：{k} 要卖估价 ≥{spec.get('min_value', 50)} 的自然物才触发，之后没有商店了，不拿", \
                cites + list(MJ_GAP03_CITES)
        vals = [p.value for p in ctx.state.parts or [] if item_category(p.name, ctx) == "natural"]
        if not vals or all(v is None for v in vals):
            return (None if vals else (False, f"手上没有自然物：{k} 要在{lab}才触发，本层用不上", cites))
        best = max(int(v) for v in vals if v is not None)
        mn = int(spec.get("min_value", 50))
        if best < mn:
            return False, f"手上自然物最高估价 {best} <{mn}：{k} 现在触发不了，不拿", cites
        sh = page.payload if page is not None and page.kind == PageKind.SHOP else None
        if getattr(sh, "kind", None) == "secret":
            return True, f"手上有估价 {best} 的自然物，就在秘境行商：{k} 买下卖掉就触发", cites
        if fm is None:
            return None
        if any(m.kind == T.NodeKind.SECRET_SHOP and not m.visited for m in fm.nodes.values()):
            return True, f"手上有估价 {best} 的自然物，本层还有没进的秘境行商：{k} 本层就能触发", cites
        return False, f"本层没有还没进的秘境行商：{k} 本层触发不了，不拿", cites
    keys = _soon_keys(spec, floor)
    movers = _soon_movers(ctx) if spec.get("needs_move", True) else []
    if spec.get("needs_move", True) and not movers:
        return False, f"手上没有加工品：{k} 要装载加工品进{lab}才触发，本层用不上，不拿", cites
    ap = ap_of(page, ctx)
    if ap is not None and int(ap) <= 0 and not any(sp.ap_cost == 0 for _n, sp in movers):
        from bfpilot import civ_207
        if civ_207.free_concept_entry(ctx, floor, keys):
            return True, f"持果腹，规划的下一跳用最后一次加工品免费触发{k}", cites + ["BV1mQyuzeEAS 1:03 / 1:59"]
        return False, f"本层行动力 0：{k} 本层触发不了，不拿", cites
    hit = _soon_plan_hit(ctx, floor, keys, int(cfg.get("plan_steps", 2)), fm)
    if hit is not None:
        return True, f"本层规划第 {hit[0]} 步用「{hit[1]}」进{hit[2]}：{k} 马上触发", cites
    likely = spec.get("likely") == "agir_unknown" and agir_unknown_value(ctx, floor) is not None
    if fm is None or not fm.nodes:
        if likely:
            return True, (f"读不到本层地图，{floor}层及以前失与得几乎每层都有（BUG-MG-01）：{k} 按马上能用算"), \
                cites + ["BUG-MG-01"]
        return None                                     # map unknown → no opinion (old behaviour)
    for ck, m in sorted(fm.nodes.items()):
        if m.visited or not _soon_kind_ok(m.kind, keys):
            continue
        mv = next((n for n, sp in movers if T.item_can_target(sp, m.kind)), None) if movers else ""
        if mv is None:
            continue
        return True, (f"本层还有没走的{m.label}({ck})" + (f"，手上「{mv}」能装载进去" if mv else "") +
                      f"：{k} 本层就能触发"), cites
    if likely and any(m.kind in _UNREVEALED and not m.visited for m in fm.nodes.values()):
        return True, (f"本层还有没揭开的节点，{floor}层及以前失与得几乎每层都有（BUG-MG-01）：{k} 按马上能用算"), \
            cites + ["BUG-MG-01"]
    return False, f"本层地图上没有还没走、加工品能进的{lab}：{k} 本层触发不了，先不拿", cites


def concept_soon_gate(name: str, value: float, page: Optional[Page], ctx: Ctx, where: str
                      ) -> Optional[tuple[float, str, list[str]]]:
    """(new value, why, cites) for a concept part offered in a shop (where='shop': capped at shop_cap) or an N选1
    (where='pick': × pick_scale, so a non-concept card wins and two untriggerable concepts keep their order);
    soon → the value unchanged with the reason; None = no opinion."""
    r = concept_soon(name, page, ctx)
    if r is None:
        return None
    ok, why, cites = r
    if ok:
        if WIN_SPARE_BIRD_ON and key(name) == key("白模鸟") and ending_of(ctx) == "IV" \
                and holds(ctx, "白模鸟") + holds(ctx, "涂装黎博利") >= 1 and value > WIN_SPARE_BIRD_CAP:
            # WIN-LT-SPAREBIRD (摩根和外公 BV1onWD6PE9e L7: 小八界 over a second 白模鸟 in the 奇境, won): a spare bird is only
            # +1 藏 when it fires → capped at 30, so 小八界 (31) wins
            return WIN_SPARE_BIRD_CAP, why + f"；已有熄日进场件，多的白模鸟只值 +1 藏 → 封顶 {WIN_SPARE_BIRD_CAP:g}" \
                                             "（WIN-LT-SPAREBIRD）", list(cites) + ["WIN-LT-SPAREBIRD"]
        return value, why, cites
    cfg = _concept_soon_cfg(ctx) or {}
    if where == "shop":
        return min(value, float(cfg.get("shop_cap", 20))), why, cites
    return round(value * float(cfg.get("pick_scale", 0.3)), 1), why, cites


# VOD-HO-FISH-01 (VOD session 2026-11-14, on evidence; matches the user's 「only if used soon」 / no hoarding): 摩根和外公
# BV1onWD6PE9e took the collectible concept over 白模鱼 / the 熄日 entry 4×; 特南辛罗 BV1f7WD6KEWG took 报废轮子 over
# 白模鱼; 皮丶蛋丶丶 BV1BHWa6DEoq carried 4 fish into 熄日 unused (解说 2:46–3:18 「你的鱼怎么不丢」「少养一点鱼，多养一点
# 自然物」).  The ending-Ⅳ fish value (R-END-04, 熄日 shield stacking) is kept only for the FIRST fish and only from
# floor 4 on; any other fish is the 12 filler.  In an N选1 where a collectible-giving concept (涂装阿戈尔 +2 via 失与得,
# 白模狗 +1, 涂装佩洛 +1) and the fish both fire soon, the collectible one wins.  Data vod_handover.fish_first (89o).
FISH_FIRST_ON = True                    # module switch (old exact-value tests patch it off)
FISH_FIRST_KEY = "vod_handover.fish_first"
FISH_FIRST_CITES = ["VOD-HO-FISH-01", "摩根和外公 BV1onWD6PE9e", "皮丶蛋丶丶 BV1BHWa6DEoq 2:46"]


def _fish_cfg(ctx: Ctx) -> Optional[dict]:
    cfg = pdget(ctx, FISH_FIRST_KEY, None)
    if not FISH_FIRST_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    return cfg


def fish_first_value(floor: int, ctx: Ctx, offered: bool = False) -> Optional[tuple[float, str, list[str]]]:
    """VOD-HO-FISH-01 value of a 白模鱼 on the ending-Ⅳ (Ⅲ 生吃) line, or None (rule off → the old R-END-04 values).
    offered=True: a fish on a shelf / N选1 card (one held already → this would be the second); otherwise a held fish is
    valued (the first of them keeps the value, so a lone held fish is never the discard pick)."""
    cfg = _fish_cfg(ctx)
    if cfg is None:
        return None
    cites = ["R-SH-16", "R-L-02", "R-END-04"] + FISH_FIRST_CITES
    filler = float(cfg.get("filler", 12.0))
    held = holds(ctx, "白模鱼")
    if held >= (1 if offered else 2):
        return filler, f"已有 {held} 条白模鱼：熄日叠护盾一条就够，多的只当空格填充（VOD-HO-FISH-01 少养鱼）", cites
    f0 = int(cfg.get("from_floor", 4))
    if floor < f0:
        return filler, f"{floor}层：白模鱼要到{f0}层起才按熄日护盾件算，现在只当空格填充（VOD-HO-FISH-01）", cites
    return float(cfg.get("first_value", 75.0)), "结局Ⅳ生吃线：第一条白模鱼叠护盾（VOD-HO-FISH-01 只留一条）", cites


def offered_fish(name: str, v: float, why: str, cites: list, page: Optional[Page], ctx: Ctx
                 ) -> tuple[float, str, list]:
    """An offered 白模鱼 (shop shelf / N选1) while one is held: the filler value, not the 熄日 one."""
    if key(name) != "白模鱼":
        return v, why, cites
    ff = fish_first_value(floor_of(page, ctx) or 1, ctx, offered=True)
    if ff is None or ff[0] >= v:
        return v, why, cites
    return ff[0], why + "；" + ff[1], list(cites) + [c for c in ff[2] if c not in cites]


def fish_vs_collectible(card: PickCard, value: float, page: Optional[Page], ctx: Ctx
                        ) -> Optional[tuple[float, str, list[str]]]:
    """N选1: 白模鱼 vs a collectible-giving concept card that fires soon → the fish just below it.  None = no change."""
    cfg = _fish_cfg(ctx)
    if cfg is None or key(card.name) != "白模鱼" or page is None or page.kind != PageKind.LOOT_PICK:
        return None
    others = [c for c in getattr(page.payload, "cards", None) or [] if c is not card and key(c.name) != "白模鱼"]
    names = {key(x) for x in cfg.get("collectible_concepts") or ["涂装阿戈尔", "白模狗", "涂装佩洛"]}
    fs = concept_soon(card.name, page, ctx)
    if fs is not None and fs[0] is False:
        return None                                         # the fish itself cannot fire: the 89n gate handles it
    for c in others:
        if key(c.name) not in names:
            continue
        cs = concept_soon(c.name, page, ctx)
        if cs is None or cs[0] is not True:
            continue
        ov, _w, _c = part_value(c.name, "concept", page, ctx)
        if value < ov:
            return None
        nv = max(0.0, ov - float(cfg.get("margin", 1.0)))
        return nv, (f"另一张{c.name}也马上能触发、给收藏品（{cs[1]}）：收藏品概念体优先于白模鱼（VOD-HO-FISH-01 摩根 4 次）"), \
            list(FISH_FIRST_CITES)
    return None


def _secret_shop_visited(ctx: Ctx) -> bool:
    """A 秘境行商 visited on any floor of this run (floor memory)."""
    for fm in (ctx.state.floors or {}).values():
        for m in (getattr(fm, "nodes", None) or {}).values():
            if getattr(m, "kind", None) == T.NodeKind.SECRET_SHOP and getattr(m, "visited", False):
                return True
    return False


WIN_IV_EARLY_ON = True                  # WIN-LT-IVEARLY (2026-11-15 winners' adoption)
WIN_IV_EARLY_BY_FLOOR = {1: 45.0, 2: 45.0, 3: 50.0}
WIN_CONCEPT_F4_ON = True                # WIN-LT-CONCEPT4: the first-熄日-piece exemption of concept_soon only from floor 4
WIN_SPARE_BIRD_ON = True                # WIN-LT-SPAREBIRD: a spare 白模鸟 (one 熄日 piece held) is capped at 30
WIN_SPARE_BIRD_CAP = 30.0
WIN_EXO_F5_ON = True                    # WIN-LT-EXO: 试作外骨骼 above 标准引擎 from floor 5 (摩根 L14)
WIN_LORENZ_ON = True                    # WIN-LT-LORENZ: 洛伦茨之眼 over 坎诺特特快 on F2 (绵阳怪兽 L1, weak)


def concept_value(k: str, page: Optional[Page], ctx: Ctx) -> tuple[float, str, list[str]]:
    """R-SH-16 / R-L-02: 白模鸟 / 涂装黎博利 for ending I/III bosses, 白模鱼 only for ending IV, 涂装 by node."""
    floor = floor_of(page, ctx) or 1
    ending = ending_of(ctx)
    free = box_free_of(ctx)
    order = [key(x) for x in (pdget(ctx, "part_value.concepts_by_ending", {}) or {}).get(ending, [])]
    cites = ["R-SH-16", "R-L-02", "part_value.concepts_by_ending"]
    if WIN_LORENZ_ON and k == key("洛伦茨之眼") and floor == 2 and not _secret_shop_visited(ctx):
        cs = concept_soon(k, page, ctx)
        if cs is not None and cs[0] is True:
            # WIN-LT-LORENZ (绵阳怪兽 BV1i8Wa6LE4k L1: 洛伦茨之眼 over 坎诺特特快 on F2, won; weak, one observation): with no
            # 秘境行商 visited yet and a 羽瞰点 the movers can enter this floor, it beats the 特快 (64)
            return 65.0, f"二层还没进过秘境行商、{cs[1]}：洛伦茨之眼排在坎诺特特快前（WIN-LT-LORENZ 绵阳怪兽 L1）", \
                cites + list(cs[2]) + ["WIN-LT-LORENZ"]
    if k == "白模鱼":
        if ending == "IV" or (ending == "III" and (var(ctx, "raw_eat_plan") or (ctx.state.flags or {}).get("raw_eat_plan"))):   # cross-area: Ⅲ 生吃线 too
            fish = fish_first_value(floor, ctx)                     # VOD-HO-FISH-01: only the first fish, from F4
            if fish is not None:
                return fish
            return (75.0 if floor >= 4 else 60.0), "结局Ⅳ生吃线：白模鱼叠护盾", cites + ["R-END-04"]
        return 12.0, "非结局Ⅳ：白模鱼只当空格便宜填充", cites
    iv = pdget(ctx, "shops.secret_merchant.iv_speed_concept", None)
    if k in ("白模鸟", "涂装黎博利") and ending == "IV" and isinstance(iv, dict):
        # cross-area (shop chunk 1): ending IV keeps them for 熄日 (险路恶敌) like the shop does
        bf = iv.get("by_floor") or {}
        if WIN_IV_EARLY_ON and str(floor) not in bf and floor in WIN_IV_EARLY_BY_FLOOR:
            # WIN-LT-IVEARLY (摩根和外公 BV1onWD6PE9e L1: 种子 over 涂装黎博利 on F1; white bird only at F3, won): the first 熄日
            # piece on floors 1–3 is worth less, so a soon collectible concept (佩洛 60 / 阿戈尔 62) or a seed (60) wins
            val = WIN_IV_EARLY_BY_FLOOR[floor]
        else:
            val = float(bf.get(str(floor), 55))
        why = f"结局Ⅳ：{k} 留到六层熄日用加工品进场（{iv.get('rule') or 'iv_speed_concept'}）"
        return val, why, cites + ["shops.secret_merchant.iv_speed_concept"]
    if k in ("白模鸟", "涂装黎博利") and ending in ("I", "III"):
        if free is not None and free < 2:
            return 50.0, f"{k} 是结局Ⅰ/Ⅲ boss 攻速件，但背包紧，保底口径白模狗优先", cites
        v = 66.0 if k == "白模鸟" else 64.0
        return v, f"结局{ending}：{k} 留到 boss（加工品进 boss 触发攻速）", cites + ["R-F-23"]
    if k == "白模狗":
        return 58.0, "白模狗：保底口径最好的概念体（后面有非作战节点时触发）", cites
    if k == "涂装阿戈尔":
        sk = (pdget(ctx, "shops.secret_merchant.concept_skip_if_held", {}) or {}).get("涂装阿戈尔") or {}
        for nat, n in (sk.items() if isinstance(sk, dict) else ()):
            if isinstance(n, int) and sum(1 for p in ctx.state.parts or [] if key(nat) in key(p.name)) >= n:
                return 15.0, f"已有 {n}+ 个{nat}：不拿涂装阿戈尔（concept_skip_if_held）", cites + ["concept_skip_if_held"]
        if var(ctx, "loss_gain_ahead") or var(ctx, "purple_wonderland_ahead"):
            return 62.0, "后面还有失与得 / 紫雾树洞：涂装阿戈尔 +2 藏", cites + ["R-N-30"]
        if loss_gain_ahead(ctx):
            # BUG-XL2-04 / VOD-XL2-LOOT-01 (血狼 BV1y2xh6aEHY 44:19 选阿戈尔 → 52:21 进失与得 +2 藏): a 失与得 already
            # seen on this floor (map memory, not visited yet) counts, not only a 得偿所愿 ahead for 涂装佩洛
            return 62.0, "本层已看到失与得(还没进)：涂装阿戈尔 +2 藏(VOD-XL2-LOOT-01)", \
                cites + ["R-N-30", "VOD-XL2-LOOT-01"]
        mg = agir_unknown_value(ctx, floor)
        if mg is not None:
            return mg, (f"后面还没看到失与得，但{floor}层以后几乎每层都有(三~五层)：涂装阿戈尔按有望 +2 藏算"
                        f"(BUG-MG-01, 不再输给表外概念体的 30 分)"), cites + ["R-N-30", "BUG-MG-01"]
        return 25.0, "后面没有已知的失与得 / 紫雾树洞", cites + ["R-N-30"]
    if k == "涂装佩洛":
        if var(ctx, "wish_ahead"):
            return 60.0, "后面还有得偿所愿：涂装佩洛 +1 藏", cites + ["R-N-21"]
        return 25.0, "后面没有已知的得偿所愿", cites + ["R-N-21"]
    if k in order:
        i = order.index(k)
        return 60.0 - 5 * i, f"结局{ending}概念体排序第 {i + 1} 位", cites
    return 30.0, f"{k} 不在结局{ending}的概念体表里", cites


# relic value model ----------------------------------------------------------------------------------------
def relic_values(names: list[str], page: Optional[Page], ctx: Ctx, effects: Optional[dict] = None
                 ) -> dict[str, tuple[float, str, list[str]]]:
    """name -> (score 0-100, why, cites).  relic_tiers / relic_by_ending (R-L-20/21) on top of the DB model."""
    out: dict[str, tuple[float, str, list[str]]] = {}
    kbs = _kb_relic_scores(names, page, ctx)
    revs = relic_evals(names, page, ctx)                # 2026-12-03: every relic from its real effects + the squad
    tiers = pdget(ctx, "relic_tiers", {}) or {}
    must = {key(x) for x in tiers.get("must", [])}
    good = {key(x) for x in tiers.get("good", [])}
    skip = {key(x) for x in tiers.get("skip", [])}
    prof_tier = profile_relic_tiers(ctx)                # 文明开化 / 多边贸易 items_relics; 通用 → empty
    cond_tier = conditional_relic_tiers(ctx, page)      # relic_tiers.conditional (AU-70/71)
    for k_, t_ in sub_profile_relic_tiers(ctx).items():   # 2026-11-11 wiring CC-FT-03 (堡垒 items_relics)
        cond_tier.setdefault(k_, t_)
    ending = ending_of(ctx)
    by_end = (pdget(ctx, "relic_by_ending", {}) or {}).get(ending, {}) or {}
    want = {key(x) for x in by_end.get("want", [])}
    avoid = {key(_strip_qual(x)[0]) for x in by_end.get("avoid", [])}
    squad = (ctx.state.squad_name or "")
    for n in names:
        k = key(n)
        if k.endswith("-新典训"):
            from bfpilot import policy_shop
            out[n] = policy_shop._dianxun_score(n, ctx)
            continue
        base = kbs.get(k)
        why: list[str] = []
        cites = ["R-L-20", "relic_tiers"]
        rev = revs.get(n)
        if base is not None:
            why.append(f"DB 模型 {base:.0f}")
            cites.append("tools/relic_value")
        elif rev is not None and "unknown_name" not in rev.flags:
            base = min(rev.score, RELIC_EVAL_MAX)        # an effect estimate alone never reaches CRITICAL (reserve cash)
            why.append(rev.why() + (f"（单凭效果估计封顶 {RELIC_EVAL_MAX:.0f}）" if rev.score > RELIC_EVAL_MAX else ""))
            cites.append("relic_eval")
        score = base if base is not None else 30.0
        tier = None
        for mi in tiers.get("must_if", []) or []:
            if key(mi.get("relic", "")) != k:
                continue
            if not _win_row_on(mi):           # 2026-11-15 overlay 99e rows name their module switch
                continue
            if mi.get("if"):                  # cross-area fix: each row's own `if` (was: any row → 凛御银灰 test)
                if O.cond(str(mi["if"]), O.build_vars(ctx, page), O.cond_funcs(ctx))[0] is True:
                    tier = "must"
            elif holds(ctx, "凛御银灰") + (1 if op_entry(ctx, "凛御银灰") else 0) > 0:
                tier = "must"
        # precedence: profile must/skip (T0 own tables, USER_SQUAD_RULE) > default must / conditional must >
        # conditional good > default skip > default good / profile good.  文明开化 鸡尾酒针: profile says 「看情况」
        # (good) but the default conditional says must → must (the profile file: 「由默认表决定」).
        ptier, ctier = prof_tier.get(k), cond_tier.get(k)
        src = "评级表"
        if ptier in ("must", "skip"):
            tier, src = ptier, f"{squad_profile(ctx)}分队表"
            cites.append("items_relics")
        elif k in must or tier == "must" or ctier == "must":
            if k not in must and tier != "must":
                src = "条件评级"
                cites.append("relic_tiers.conditional")
            tier = "must"
        elif ctier == "good":
            tier, src = "good", "条件评级"
            cites.append("relic_tiers.conditional")
        elif ctier == "skip":                 # cross-area: a conditional row may also rate `skip`
            tier, src = "skip", "条件评级"
            cites.append("relic_tiers.conditional")
        elif k in skip:
            tier = "skip"
        elif k in good or ptier == "good":
            if k not in good:
                src = f"{squad_profile(ctx)}分队表"
                cites.append("items_relics")
            tier = "good"
        if tier == "must":
            score = max(score, 90.0)
        elif tier == "good":
            score = max(score, 60.0)
        elif tier == "skip":
            score = min(score, 8.0)
        if tier:
            why.append(f"{src}={tier}")
        if RELIC_FIT_CAP_ON and rev is not None and rev.fit == "none" and tier in ("must", "good"):
            cap = RELIC_FIT_CAP[tier]                    # a tiered combat relic nobody on hand can use
            if score > cap:
                score = cap
                why.append(f"手上没有吃得到这个战斗效果的干员 → ≤{cap:.0f}（relic_eval）")
                cites.append("relic_eval.fit")
        adj, awhy = _effect_tier_adjust(k, tier, score, ctx, page)    # cross-area: shop-side effect rules
        if awhy:
            score = adj
            why.append(awhy)
            cites.append("relic_tiers." + awhy.rsplit("relic_tiers.", 1)[-1].split(" ")[0].rstrip("）"))
        fb, fwhy = relic_filter_bonus(k, tier, ctx)
        if fb:
            score += fb
            why.append(fwhy)
            cites.append("special_nodes.loss_gain.filter_mode")
        if k in want:
            score += 15.0
            why.append(f"结局{ending}想要")
            cites.append("R-L-21")
        if k in avoid:
            score -= 40.0
            why.append(f"结局{ending}避开")
            cites.append("R-L-21")
        eff = (effects or {}).get(n, "")
        if tier is None and base is None and eff and "远程" in squad and "远程" in eff:
            score += 10.0
            why.append("远程战术 + 远程增益 [推断]")
        if tier is None and base is None:
            why.append("表外藏品")
            cites.append("R-L-22")
            es = unknown_relic_effect_score(n, eff, ctx) if k not in want and k not in avoid else None
            if es is not None and abs(es[0] - 30.0) > 1e-9:
                score += es[0] - 30.0                  # on top of the flat 30 (and the 远程 bonus above)
                why.append(es[1])
                cites.append("UNKNOWN-EFFECT-SCORE")
        if (rev is not None and rev.fit == "none" and rev.combat <= 0 and rev.economy <= 0
                and not rev.ending and k not in want and ctx.state.squad):
            score = min(score, 25.0)
            why.append("专属效果覆盖不到本局重点干员")
        if originite_like(n):
            score = -100.0
            why.append("要源石 / 提货券")
            cites.append("H-05")
        out[n] = (score, "，".join(why), cites)
    if WIN_RED_GOLD_ON:
        # WIN-LT-REDGOLD (摩根和外公 BV1onWD6PE9e L5: 赤金的远征 (希望+4 / 可携带+1 / 部署+1) over 黑夜披肩, won)
        rg = next((n for n in names if key(n) == key("赤金的远征")), None)
        cloak = next((n for n in names if key(n) == key("黑夜披肩")), None)
        if rg is not None and cloak is not None and out[rg][0] <= out[cloak][0]:
            s0, w0, c0 = out[rg]
            out[rg] = (out[cloak][0] + 1.0, w0 + "，赢家排在黑夜披肩前（WIN-LT-REDGOLD 摩根 L5）",
                       c0 + ["WIN-LT-REDGOLD"])
    return out


WIN_RED_GOLD_ON = True                  # WIN-LT-REDGOLD (2026-11-15 winners' adoption)
RELIC_EVAL_BASE_ON = True               # 2026-12-03 「每一件藏品都按实际效果与手上干员等权衡」: bfpilot.relic_eval base score
RELIC_FIT_CAP_ON = True
RELIC_EVAL_MAX = 80.0                   # < policy_shop.CRITICAL_SCORE 85: only tables / macro rules may dip into reserves
RELIC_FIT_CAP = {"must": 70.0, "good": 40.0}


def relic_evals(names: list[str], page: Optional[Page], ctx: Ctx, mode: str = "acquire") -> dict:
    """name -> relic_eval.RelicEval (real effects × the squad / floor / cash / held relics); {} when off or the DB
    cannot be read.  mode 'acquire' (drop / N选1 / shop) or 'keep' (residual value of a held relic: 失与得 / discard)."""
    if not RELIC_EVAL_BASE_ON or not names:
        return {}
    try:
        from bfpilot import relic_eval as RE
        return RE.for_ctx(list(names), ctx, page, mode=mode)
    except Exception:                                  # noqa: BLE001 - a broken DB never breaks a decision
        return {}


def relic_keep_values(names: list[str], page: Optional[Page], ctx: Ctx) -> dict[str, tuple[float, str, list[str]]]:
    """What giving away / discarding a HELD relic costs (失与得 换出, 丢弃): residual effect value — 「获得时立即」 rows and
    spent one-shot / next-recruit effects count 0.  name -> (score 0-100, why, cites)."""
    out = {}
    for n, ev in relic_evals(names, page, ctx, mode="keep").items():
        out[n] = (ev.score, ev.why(), ["relic_eval.keep", ev.relic_id or "?"])
    return out


def _win_row_on(row: dict) -> bool:
    """A policy row with {"switch": "<NAME>"} (overlay 99e) applies only while policy_events.<NAME> is True."""
    sw = row.get("switch") if isinstance(row, dict) else None
    if not sw:
        return True
    from bfpilot import policy_events as _pe
    return bool(getattr(_pe, str(sw), globals().get(str(sw), True)))


# audit 2026-11-14 #10: a collectible / part no table names used to get a flat default (藏品 30, 加工品 30, 自然物 25,
# 被动 30).  Score it from what it does — the card's effect text, else blackflow.db rc_relics.usage_plain / rc_scrap —
# modestly around the same default (藏品 15–45, parts below), never above a table 「good」 (60).  Known names unchanged.
UNKNOWN_EFFECT_SCORING = True                # module switch
_RARITY_BONUS = {"SUPER_RARE": 6.0, "RARE": 3.0}
_GOOD_EFFECTS = (
    (r"(?:获得|立刻获得|额外获得)\d+源石锭|源石锭\+\d", 4.0, "给源石锭"),
    (r"(?<!所需)希望(?:上限)?\+\d|获得\d+希望|希望降低", 4.0, "希望"),
    (r"目标生命(?:上限)?\+\d|回复\d*目标生命|护盾\+\d|获得\d+点?护盾", 4.0, "生命/护盾"),
    (r"(?:所有|我方|全体)[^，。；]{0,12}(?:攻击力|攻击速度|防御力|生命值|法术抗性|技力)\+", 5.0, "全队增益"),
    (r"(?:攻击力|攻击速度|防御力|最大生命|生命值|技力)\+", 2.0, "数值增益"),
    (r"所需源石锭-\d|价格-\d|折扣", 4.0, "省钱"),
    (r"部署费用-\d|费用回复", 3.0, "费用"),
    (r"行动力\+\d|获得\d+行动力", 4.0, "行动力"),
)
_BAD_EFFECTS = (
    (r"目标生命(?:上限)?-\d|失去\d*点?目标生命|(?<!所需)源石锭-\d|希望(?:上限)?-\d|"
     r"我方[^，。；]{0,10}(?:攻击力|防御力|生命值|攻击速度)-", -8.0, "有代价"),
)


def _kb_relic_text(ctx: Ctx, name: str) -> tuple[str, Optional[str]]:
    kb = getattr(ctx, "kb", None)
    if kb is None or not hasattr(kb, "relic"):
        return "", None
    try:
        row = kb.relic(name)
    except Exception:                               # noqa: BLE001
        row = None
    return (str(row.get("usage") or ""), row.get("rarity")) if row else ("", None)


def unknown_relic_effect_score(name: str, effect: str, ctx: Ctx) -> Optional[tuple[float, str]]:
    """(score on the 0-100 relic scale, why) for a 表外 collectible from its effect text; None = nothing to go on."""
    if not UNKNOWN_EFFECT_SCORING:
        return None
    text, rarity = (effect or ""), None
    db_text, rarity = _kb_relic_text(ctx, name)
    text = text or db_text
    if not text and rarity is None:
        return None
    score, hits = 30.0, []
    rb = _RARITY_BONUS.get(str(rarity or ""), 0.0)
    if rb:
        score += rb
        hits.append(f"稀有度{rarity}+{rb:.0f}")
    gain = 0.0
    for pat, v, lab in _GOOD_EFFECTS:
        if re.search(pat, text):
            gain += v
            hits.append(f"{lab}+{v:.0f}")
    score += min(gain, 10.0)
    for pat, v, lab in _BAD_EFFECTS:
        if re.search(pat, text):
            score += v
            hits.append(f"{lab}{v:.0f}")
    score = max(15.0, min(45.0, score))
    if not hits:
        return None
    return score, f"按效果估 {score:.0f}（{'、'.join(hits)}; 表外藏品, UNKNOWN-EFFECT-SCORE）"


def unknown_part_score(k: str, cat: str, ctx: Ctx, default: tuple[float, str, list[str]]
                       ) -> tuple[float, str, list[str]]:
    """A part no value table names: blackflow.db rc_scrap (uses / range / carry, 估价 / growth, passive trigger)
    around the old default.  No row → the default unchanged."""
    if not UNKNOWN_EFFECT_SCORING or ctx is None:
        return default
    row = _kb_item(ctx, k)
    if not row:
        return default
    v0, why0, cites0 = default
    st = str(row.get("scrap_type") or "").upper()
    v, notes = v0, []
    if cat == "move" and st == "MOVE":
        uses = int(row.get("uses") or 1)
        if uses > 1:
            v += 3.0 * (uses - 1)
            notes.append(f"{uses}次")
        if str(row.get("move_pattern") or "") == "full_map":
            v += 8.0
            notes.append("全图")
        elif int(row.get("max_distance") or 0) >= 2:
            v += 3.0
            notes.append(f"{row.get('move_pattern')}{row.get('max_distance')}格")
        if not row.get("carry_to_next_zone"):
            v -= 5.0
            notes.append("不能带到下一层")
        v = max(15.0, min(45.0, v))
    elif cat == "natural" and st == "GOODS":
        sp = int(row.get("sell_price") or 0)
        if sp:
            v += min(10.0, sp / 2.0)
            notes.append(f"估价{sp}")
        d = row.get("goods_growth_delta")
        if isinstance(d, (int, float)) and d:
            v += 3.0 if d > 0 else -5.0
            notes.append(f"成长{d:+g}")
        v = max(10.0, min(40.0, v))
    elif cat == "passive" and st == "PASSIVE":
        trig = str(row.get("passive_trigger_node") or "")
        if trig == "ALL":
            v += 5.0
        elif trig in ("BATTLES", "EVENTS"):
            v += 2.0
        notes.append(f"触发{trig or '?'}")
        v = max(15.0, min(40.0, v))
    if not notes or abs(v - v0) < 1e-9:
        return default
    return v, f"{why0}；按 rc_scrap 估 {v:.0f}（{'、'.join(notes)}; UNKNOWN-EFFECT-SCORE）", list(cites0) + ["UNKNOWN-EFFECT-SCORE"]


def _effect_tier_adjust(k: str, tier: Optional[str], score: float, ctx: Ctx, page: Optional[Page]
                        ) -> tuple[float, str]:
    """Cross-area (shop chunks 1/4, knowledge integration 2026-11-11): relic_tiers.effect_skip (起飞 / 浮空 / 弹药 with
    no system → ≤20), hoard_only (金酒之杯: cap 35 unless keep_if) and effect_good (结局Ⅲ + 酒神 攻速 / 技力 → ≥62)
    apply to loot / N选1 the same way policy_shop does.  (new score, why) — why '' = unchanged."""
    if tier == "must":
        return score, ""
    v, funcs = O.build_vars(ctx, page), O.cond_funcs(ctx)
    mc = v.get("main_c")
    for row in pdget(ctx, "relic_tiers.effect_skip", []) or []:
        if not isinstance(row, dict) or k not in {key(x) for x in row.get("names") or []}:
            continue
        if any(O.same_op(mc, x) for x in row.get("unless_main_c") or []):
            continue
        if any(funcs["has"](x) or funcs["holds"](x) for x in row.get("unless_any") or []):
            continue
        if score > 20.0:
            return 20.0, f"效果 {row.get('kw')} 没有体系 → ≤20（relic_tiers.effect_skip）"
    for row in pdget(ctx, "relic_tiers.hoard_only", []) or []:
        if isinstance(row, dict) and key(row.get("relic", "")) == k:
            vv = dict(v)
            vv.setdefault("cash_after", v.get("cash"))
            if O.cond(str(row.get("keep_if") or "False"), vv, funcs)[0] is not True and score > float(row.get("cap", 35)):
                return float(row.get("cap", 35)), f"{row.get('why') or '只在囤钱时强'}（relic_tiers.hoard_only 封顶）"
    for row in pdget(ctx, "relic_tiers.effect_good", []) or []:
        if isinstance(row, dict) and k in {key(x) for x in row.get("names") or []} \
                and O.cond(str(row.get("if") or "False"), v, funcs)[0] is True and score < float(row.get("score", 62)):
            return float(row.get("score", 62)), f"{row.get('why') or '攻速 / 技力藏'}（relic_tiers.effect_good）"
    return score, ""


def _kb_relic_scores(names: list[str], page: Optional[Page], ctx: Ctx) -> dict[str, float]:
    kb = ctx.kb
    if kb is None or not hasattr(kb, "relic_scores") or not names:
        return {}
    goal = {"I": 1, "II": 2, "III": 3, "IV": 4}.get(ending_of(ctx), 1)
    try:
        rows = kb.relic_scores([key(n) for n in names], squad=squad_names(ctx), floor=floor_of(page, ctx) or 1,
                               ingots=cash_of(page, ctx) or 0, goal=goal, parts=len(ctx.state.parts),
                               held=set(ctx.state.relics))
    except Exception:
        return {}
    out: dict[str, float] = {}
    for r in rows or []:
        try:
            out[key(str(r.get("name", "")))] = float(r.get("score"))
        except (TypeError, ValueError):
            continue
    return out


def pick_value(card: PickCard, ctx: Ctx, page: Optional[Page] = None, *,
               apply_box_limit: bool = True) -> tuple[float, str, list[str]]:
    """Value of one N选1 card: (value, why, cites).  Relics → relic model; parts → part_value."""
    cat = item_category(card.name, ctx, card.category)
    if cat in ("relic", "ticket", "dianxun"):
        v, why, cites = relic_values([card.name], page, ctx, {card.name: card.effect})[card.name]
        return v, f"{card.name}(藏品): {why}", cites
    v, why, cites = part_value(card.name, cat, page, ctx)
    if cat == "concept":
        v, why, cites = offered_fish(card.name, v, why, cites, page, ctx)   # VOD-HO-FISH-01: a second fish = filler
        cs = concept_soon_gate(card.name, v, page, ctx, "pick")      # VOD-MG-LP-01: only a concept that fires soon
        if cs is not None:
            v, why, cites = cs[0], why + "；" + cs[1], list(cites) + cs[2]
        fv = fish_vs_collectible(card, v, page, ctx)                  # VOD-HO-FISH-01
        if fv is not None:
            v, why, cites = fv[0], why + "；" + fv[1], list(cites) + fv[2]
    if key(card.name) == key("恋心草"):
        nb = na_lovegrass_block(ctx, floor_of(page, ctx))           # VOD-NA-LIFE-01 / VOD-NA-LP-02: one more?
        if nb is not None and v > na_lovegrass_low_value(ctx):
            v, why, cites = na_lovegrass_low_value(ctx), nb[0], nb[1]
    if CIV_INV_LOOT_ON and is_part(cat):
        try:                                           # 文明开化 DLC1: 配比 / 余径大飞 / 涂装佩洛 (civ_inventory)
            from bfpilot import civ_inventory as CI
            ca = CI.pick_adjust(ctx, card.name, cat, v, floor_of(page, ctx))
        except Exception:                              # noqa: BLE001
            ca = None
        if ca is not None:
            # The Pello adjustment explains its final value, including a free one carried into the next floor.
            why = ca[1] if same_name(card.name, CI.PELLO) else why + "；" + ca[1]
            v, cites = ca[0], list(cites) + list(ca[2])
    if apply_box_limit and is_part(cat) and cat != "move":
        pb = ph_part_block(ctx, floor_of(page, ctx), cat, buy=False)   # VOD-PH-BOX-01: room before a chain / ≤6 naturals
        cap_v = float((ph_box_cfg(ctx) or {}).get("pick_cap", 20))
        if pb is not None and v > cap_v:
            v, why, cites = cap_v, why + "；" + pb, list(cites) + list(PH_BOX_CITES)
    return v, f"{card.name}({cat}): {why}", cites


# ==========================================================================================================
# discard choice (R-L-30 / R-L-31 / H-11)
# ==========================================================================================================
# ---- loot_discard integration 2026-11-11 (pilot_specs_pending/integration/loot_discard.md) ----------------
_REGULAR_PATTERNS = ("chebyshev", "manhattan", "cross", "line")


def floor_memory(ctx: Ctx) -> Optional[T.FloorMemory]:
    f = floor_of(None, ctx)
    if f is None:
        return None
    return (ctx.state.floors or {}).get(str(f))


def loss_gain_ahead(ctx: Ctx) -> Optional[bool]:
    """A 失与得 is still ahead: ctx.vars / flags (loss_gain_ahead, plan_loss_gain) or an unvisited 失与得 node in this
    floor's map memory.  None = unknown."""
    for n in ("loss_gain_ahead", "plan_loss_gain"):
        v = O.flag_or_var(ctx, n)
        if v is not None:
            return bool(v)
    fm = floor_memory(ctx)
    if fm is None or not fm.nodes:
        return None
    return any(m.kind == T.NodeKind.LOSS_GAIN and not m.visited for m in fm.nodes.values())


def boss_now(ctx: Ctx) -> str:
    """This floor's boss name (flags boss_f<floor>, set by the route code; '' when unknown)."""
    f = floor_of(None, ctx)
    v = O.flag_or_var(ctx, "boss") or ((ctx.state.flags or {}).get(f"boss_f{f}") if f is not None else None)
    return str(v or "")


def secret_shop_seen(ctx: Ctx) -> bool:
    fm = floor_memory(ctx)
    if fm is None:
        return bool(O.flag_or_var(ctx, "secret_shop_seen"))
    if any(m.kind == T.NodeKind.SECRET_SHOP for m in fm.nodes.values()):
        return True
    return any(getattr(s, "kind", "") == "secret" for s in (fm.shops or {}).values()) or \
        bool(O.flag_or_var(ctx, "secret_shop_seen"))


def spring_reaches_unknown_secret(ctx: Ctx) -> Optional[bool]:
    """An unvisited 未知的诡秘 within 重弹簧 range (manhattan 2, T.MOVE_ITEMS) of the player cell.  None = no map memory.
    [推断] grid distance on the remembered cells; 凉笙 BV1VA8a6xE93 核心结论 #6."""
    v = O.flag_or_var(ctx, "spring_reaches_unknown_secret")
    if v is not None:
        return bool(v)
    fm = floor_memory(ctx)
    if fm is None or fm.player_cell is None or not fm.nodes:
        return None
    sp = T.MOVE_ITEMS.get("重弹簧")
    rad = (sp.radius if sp is not None and sp.radius else 2)
    pc = fm.player_cell
    return any(m.kind == T.NodeKind.UNKNOWN_SECRET and not m.visited
               and abs(m.cell[0] - pc[0]) + abs(m.cell[1] - pc[1]) <= rad for m in fm.nodes.values())


def _pool_key(s: str) -> str:
    return key(s).replace("《", "").replace("》", "")


GR_FILTER_IV_ON = True          # 2026-11-15 GUIDE-RECHECK GR-FILTER-IV (user 「On for ending IV」, C06-20 / AU-74)


def relic_filter_on(ctx: Ctx, fm: Optional[dict] = None) -> bool:
    """筛藏 mode: an explicit flags / vars relic_filter_mode wins; else GR-FILTER-IV derives it from the target ending
    (Ⅳ → on); else filter_mode.default (off).  The bonus never touches a must relic, and the WIN_* relic picks
    (WIN-LT-REDGOLD reorder, must_if rows) run on top of it."""
    on = O.flag_or_var(ctx, "relic_filter_mode")
    if on is not None:
        return bool(on)
    if GR_FILTER_IV_ON and ending_of(ctx) == "IV":
        return True
    if fm is None:
        fm = pdget(ctx, "special_nodes.loss_gain.filter_mode", {}) or {}
    return bool(fm.get("default")) if isinstance(fm, dict) else False


def relic_filter_bonus(k: str, tier: Optional[str], ctx: Ctx) -> tuple[float, str]:
    """筛藏 (awsdf9 BV1nHYc6XEFF 技巧 3): with filter mode on, a non-must relic from a limited pool (湖中仙女 > 无效验尸 >
    失与得) gets a small bonus so taking it shrinks the pool around 果腹 / 复得之轮 / 铁锤 / 薄行囊.  Default off."""
    fm = pdget(ctx, "special_nodes.loss_gain.filter_mode", {}) or {}
    if not isinstance(fm, dict) or tier == "must":
        return 0.0, ""
    if not relic_filter_on(ctx, fm):
        return 0.0, ""
    k = _pool_key(k)              # 复核 2026-11-11: 《大静谧》 / 大静谧 both match (DB names carry 《》)
    if k in {_pool_key(x) for x in fm.get("targets", []) or []}:
        return 0.0, ""
    fairy_done = O.flag_or_var(ctx, "fairy_done") or (ctx.state.flags or {}).get("seen_event_湖中仙女")
    bonus = fm.get("pool_bonus", {}) or {}
    for pool in fm.get("priority", []) or []:
        if pool == "湖中仙女" and fairy_done and fm.get("stop_if") == "fairy_done":
            continue
        if k in {_pool_key(x) for x in (fm.get("pools", {}) or {}).get(pool, []) or []}:
            return float(bonus.get(pool, 0)), f"筛藏：{pool}池 +{bonus.get(pool, 0)}"
    return 0.0, ""


def _part_cat(p: PartEntry, ctx: Ctx) -> str:
    hint = p.category if p.category in ("加工品", "自然物", "概念体", "种子") else None
    return item_category(p.name, ctx, hint)


def _is_leg(name: str) -> bool:
    """A 「腿」 of the box ratio: a regular-pattern move item with ≥2 uses (标准引擎 / 气垫底座 / 试作外骨骼 / 方向盘).
    Single-use items (报废假肢 / 报废轮子 / 重弹簧 / 鸣笛) are not legs - 某中二的鸽子 BV13ft264EbS「单次件不算在 4 格里」,
    重生之冰 BV1RaYW65EbW「多次使用的移动件约 4」 (复核 2026-11-11)."""
    sp = move_spec(name)
    return sp is not None and sp.pattern in _REGULAR_PATTERNS and (sp.uses or 0) >= 2


def _uses_left(p: PartEntry) -> Optional[int]:
    if p.uses_left is not None:
        return p.uses_left
    sp = move_spec(p.name)
    return sp.uses if sp is not None and sp.uses == 1 else None


CIV_INV_LOOT_ON = True                  # 2026-12-03 文明开化 DLC1 (civ_inventory): quota / pick pressure / 余径大飞


def _civ_remnant_keep(ctx: Ctx) -> Optional[str]:
    try:
        from bfpilot import civ_inventory as CI
        n = CI.remnant_mover_keep(ctx)
    except Exception:                                  # noqa: BLE001
        return None
    return key(n) if n else None


def box_quota(ctx: Ctx) -> Optional[dict]:
    """items.box_composition.ratio_by_slots[<box cap>] (data from the playbook / 阿泽40K / 某中二的鸽子 / 重生之冰)."""
    cap = ctx.state.box_cap if ctx.state.box_cap is not None else var(ctx, "box_cap")
    if cap is None:
        return None
    if CIV_INV_LOOT_ON:
        try:
            from bfpilot import civ_inventory as CI      # 文明开化: 凉笙 34:44 4:1:5 (约值, by box size / floor)
            cq = CI.quota(ctx)
        except Exception:                              # noqa: BLE001
            cq = None
        if cq is not None:
            return cq
    q = (pdget(ctx, "items.box_composition.ratio_by_slots", {}) or {}).get(str(int(cap)))
    return q if isinstance(q, dict) else None


def _exc_for(excs: list, k: str) -> list[dict]:
    out = []
    for x in excs:
        if isinstance(x, dict) and any(key(i) == k for i in str(x.get("item", "")).split("|")):
            out.append(x)
    return out


def discard_choice_explained(parts: list[PartEntry], ctx: Ctx, value_pick: bool = False, allowed: Optional[set] = None
                             ) -> tuple[Optional[str], str, list[str]]:
    """First holder of discard_order (with its exceptions) that is not never_discard -> (name, why, cites).

    On top of the plain order (loot_discard 2026-11-11): discard_exceptions keep_if /
    drop_earlier_if / 果腹 move_later_if (evaluated against the policy vars), the 试作外骨骼 + 气垫底座 combined keep,
    discard_low_durability (a worn regular leg goes earlier) and the box-ratio tie-break (items.box_composition).
    value_pick (GAP-PH-03, the forced 零件超载 discard page): among the same eligible parts, the lowest part_value goes
    (order position breaks ties); a move part the floor plan still needs and 结局道具 / 源私钥 are never picked."""
    cites = ["R-L-30", "R-L-31", "discard_order", "H-11"]
    names = [p.name for p in parts]
    counts: dict[str, int] = {}
    for n in names:
        counts[key(n)] = counts.get(key(n), 0) + 1
    vals = {key(p.name): p.value for p in parts if p.value is not None}
    ending = ending_of(ctx)
    order = list(pdget(ctx, "discard_order", []) or [])
    excs = [x for x in (pdget(ctx, "discard_exceptions", []) or []) if isinstance(x, dict)]
    cvars: dict[str, Any] = {}

    def ev(expr: Any) -> Optional[bool]:
        if not expr:
            return None
        if not cvars:
            cvars.update(O.build_vars(ctx))
            cvars.update({"floor": floor_of(None, ctx), "target_ending": ending, "boss": boss_now(ctx),
                          "loss_gain_ahead": loss_gain_ahead(ctx)})
            cvars["_funcs"] = dict(O.cond_funcs(ctx), count=lambda n: counts.get(key(n), 0))
        v = {a: b for a, b in cvars.items() if a != "_funcs"}
        return O.cond(str(expr), v, cvars["_funcs"])[0]
    # 雾滚草 with valuation ≥20 moves later (just before 标准引擎) — discard_exceptions
    late: list[str] = []
    for e in list(order):
        base, _ = _strip_qual(e)
        if key(base) == "雾滚草" and (vals.get("雾滚草") or 0) >= 20:
            order.remove(e)
            late.append(e)
    if late:
        idx = next((i for i, e in enumerate(order) if key(_strip_qual(e)[0]) == "标准引擎"), len(order))
        order[idx:idx] = late
    notes: list[str] = []
    # drop_earlier_if (重生之冰 BV1Z3b16YEjB: 三层 boss 光荣远征给 32 锭松露 → 别为失与得留鱼) → front of the order
    early = []
    for e in list(order):
        k = key(_strip_qual(e)[0])
        if counts.get(k) and any(ev(x.get("drop_earlier_if")) is True for x in _exc_for(excs, k)):
            order.remove(e)
            early.append(e)
            notes.append(f"{k} 提前丢（例外 drop_earlier_if）")
    order = early + order
    # 果腹: the last use of every 加工品 is free → copies at their last use move to the end (小黑指挥官 BV1zdKT6zE4g)
    for x in excs:
        if key(str(x.get("item", ""))) != "加工品" or x.get("uses_left") is None or ev(x.get("move_later_if")) is not True:
            continue
        last = []
        for e in list(order):
            k = key(_strip_qual(e)[0])
            held_p = [p for p in parts if key(p.name) == k]
            if held_p and move_spec(k) is not None and all(_uses_left(p) == x["uses_left"] for p in held_p):
                order.remove(e)
                last.append(e)
        if last:
            order += last
            notes.append("持果腹：只剩 1 次的加工品挪到最后（" + "、".join(key(_strip_qual(e)[0]) for e in last) + "）")
    skipped: list[str] = []
    eligible: list[tuple[float, str, str]] = []        # (order index, key, qualifier)
    for i, e in enumerate(order):
        base, qual = _strip_qual(e)
        k = key(base)
        held = counts.get(k, 0)
        if held == 0:
            continue
        if never_discard(k, ctx):
            skipped.append(f"{k}(永不丢)")
            continue
        if CIV_INV_LOOT_ON and k == _civ_remnant_keep(ctx):
            skipped.append(f"{k}(文明开化三到五层最后一个大飞，留着去余径；学集裁判09 19:56)")
            continue
        if "保留1" in qual and "合计" not in qual and held < 2:
            skipped.append(f"{k}(只剩 1 个要保留)")
            continue
        if "合计保留1" in qual:                       # AU-37: 试作外骨骼 + 气垫底座 together keep 1
            group = {key(i) for x in _exc_for(excs, k) if "|" in str(x.get("item", ""))
                     for i in str(x["item"]).split("|")} or {k}
            if sum(counts.get(g, 0) for g in group) < 2:
                skipped.append(f"{k}(两次件合计只剩 1 个要保留)")
                continue
        if "非结局Ⅳ" in qual and ending == "IV":
            skipped.append(f"{k}(结局Ⅳ线保留)")
            continue
        if k == "紧急逃生座椅" and ending == "IV" and var(ctx, "need_backup_exit", True):
            skipped.append(f"{k}(结局Ⅳ保底出口)")
            continue
        if "本层已无用" in qual and floor_unexplored(None, ctx):
            skipped.append(f"{k}(本层还用得上)")
            continue
        keep = [x for x in _exc_for(excs, k) if ev(x.get("keep_if")) is True]
        if keep:
            skipped.append(f"{k}(例外保留: {keep[0].get('why') or keep[0].get('keep_if')})")
            continue
        eligible.append((float(i), k, qual))
    # discard_low_durability (某中二的鸽子 BV13ft264EbS 核心结论 3): a regular leg worn to its last use, held once, goes
    # in front of `before` while ≥ min_other_legs other legs keep ≥2 uses.  Not while 果腹 makes that last use free.
    ld = pdget(ctx, "discard_low_durability", {}) or {}
    if isinstance(ld, dict) and ld.get("enabled") and ev(ld.get("skip_if")) is not True:
        ref = key(str(ld.get("before", "")))
        pos = next((i for i, e in enumerate(order) if key(_strip_qual(e)[0]) == ref), len(order)) - 0.5
        for p in parts:
            k = key(p.name)
            if counts.get(k) != 1 or not _is_leg(k) or (move_spec(k).uses < 2) or p.uses_left != 1 \
                    or never_discard(k, ctx) or any(ev(x.get("keep_if")) is True for x in _exc_for(excs, k)):
                continue
            others = sum(1 for q in parts if q is not p and _is_leg(q.name)
                         and ((_uses_left(q) or move_spec(q.name).uses) >= 2))
            if others < int(ld.get("min_other_legs", 2)):
                continue
            eligible = [t for t in eligible if t[1] != k]
            eligible.append((pos, k, "只剩 1 次的多余腿"))
            notes.append(f"{k} 只剩 1 次、还有 {others} 条 ≥2 次的腿 → 提前丢（discard_low_durability）")
            cites = cites + ["discard_low_durability"]
        eligible.sort(key=lambda t: t[0])
    if allowed is not None:
        eligible = [t for t in eligible if t[1] in allowed]
    if not eligible:
        left = sorted(set(key(n) for n in names))
        return None, "零件箱里只剩永不丢弃 / 丢弃表外的东西：" + "、".join(left), cites + ["H-07"]
    if value_pick and PH_DISCARD_VALUE_ON:
        vp = _ph_value_pick(eligible, parts, names, skipped, ctx)
        if vp is not None:
            return vp
    pick = eligible[0]
    # box ratio tie-break (items.box_composition.ratio_by_slots): don't cut a leg below the quota while naturals /
    # concepts are over theirs - discard the first eligible part of the over-quota category instead.
    q = box_quota(ctx)
    if q is not None and _is_leg(pick[1]):
        cats = [_part_cat(p, ctx) for p in parts]
        legs = sum(1 for p in parts if _is_leg(p.name))
        over = {c for c, mx in (("natural", q.get("natural_max")), ("concept", q.get("concept_max")))
                if mx is not None and cats.count(c) > int(mx)}
        if over and legs <= int(q.get("move_min", 4)):
            alt = next((t for t in eligible if item_category(t[1], ctx) in over), None)
            if alt is not None:
                notes.append(f"配比：腿 {legs} ≤ {q.get('move_min', 4)}，" + "/".join(sorted(over))
                             + f" 超额 → 丢 {alt[1]} 不丢 {pick[1]}")
                cites = cites + ["items.box_composition.ratio_by_slots"]
                pick = alt
    # cross-area (shop chunk 2): holding 树海贵宾套餐, don't let a discard drop the box valuation below its guard
    vg = pdget(ctx, "shops.secret_merchant.vip_valuation_guard", None)
    if isinstance(vg, dict) and holds(ctx, str(vg.get("relic") or "树海贵宾套餐")) and len(eligible) > 1:
        total = sum(p.value for p in parts if p.value is not None)
        mn = float(vg.get("min_valuation", 250))
        if total >= mn and total - float(vals.get(pick[1]) or 0) < mn:
            alt = next((t for t in eligible if total - float(vals.get(t[1]) or 0) >= mn), None)
            if alt is not None:
                notes.append(f"持{vg.get('relic') or '树海贵宾套餐'}：丢 {pick[1]} 会让估价低于 {mn:.0f} → 丢 {alt[1]}")
                cites = cites + ["vip_valuation_guard"]
                pick = alt
    _, k, qual = pick
    name = next(n for n in names if key(n) == k)
    why = f"丢弃顺序里第一个持有的是 {k}"
    if qual:
        why += f"（{qual}）"
    if skipped:
        why += "；跳过 " + "、".join(skipped)
    if notes:
        why += "；" + "；".join(notes)
    return name, why, cites


def discard_choice(parts: list[PartEntry], ctx: Ctx) -> Optional[str]:
    return discard_choice_explained(parts, ctx)[0]


# GAP-PH-03 (幻术杯 pharmarcist BV1npW16tEHp 47:04–47:44, frames 002824000 / 002826000: 「当前零件数量过多，无法移动，请选择
# 部分零件进行丢弃」 19/12 → 丢 7 件): ark reads the page as parts_box + 「⚠ 零件超载: 还要丢弃 7 件才能移动」 and
# decide_parts_box already drops one part per round (count check 19 → 18 …).  The VOD case differs in two places:
#   1. which part: after the 枯苔藓球 the plain discard_order took 霜晶树 (45) before cheaper eligible parts — on the
#      forced page the lowest part_value of the SAME eligible set goes (never_discard / keep rules unchanged; a move
#      part the floor plan still needs, 结局道具 and 源私钥 never);
#   2. ark read some of the later rounds as a 不期而遇 event (002828000 / 002840000 / 002864000) — parse.py
#      OVERLOAD_RECOVER_ON turns them back into the parts box (or UNKNOWN when the count is unreadable).
PH_DISCARD_VALUE_ON = True              # test switch: GAP-PH-03 forced overload discard = lowest part_value
PH_NEVER_DROP = ("源私钥", "谒日之祈", "沙盘α", "沙盘β")     # 结局道具 / 源私钥 (collectibles; defensive: never a discard)


def plan_needed_moves(ctx: Ctx, names: list[str]) -> set:
    """Move parts the committed floor plan (flags.plan_ahead.items) still hops with and holds no spare copy of."""
    pa = (ctx.state.flags or {}).get("plan_ahead")
    f = floor_of(None, ctx)
    if not isinstance(pa, dict) or f is None or pa.get("floor") != f:
        return set()
    hops = {key(k): int(v or 0) for k, v in (pa.get("items") or {}).items() if isinstance(v, (int, float))}
    out = set()
    for k, h in hops.items():
        if h <= 0:
            continue
        held = sum(1 for n in names if key(n) == k)
        if held <= max(1, h):
            out.add(k)
    return out


def _ph_value_pick(eligible: list, parts: list[PartEntry], names: list[str], skipped: list[str], ctx: Ctx
                   ) -> Optional[tuple[str, str, list[str]]]:
    need = plan_needed_moves(ctx, names)
    never = {key(x) for x in (pdget(ctx, "vod_ph.discard.never", None) or PH_NEVER_DROP)}
    cands = []
    for idx, k, qual in eligible:
        if k in never or any(k.startswith(n) for n in never if len(n) >= 2):
            skipped.append(f"{k}(结局道具 / 源私钥)")
            continue
        if k in need:
            skipped.append(f"{k}(本层规划还要用)")
            continue
        cat = item_category(k, ctx)
        v = part_value(k, cat, None, ctx)[0]
        cands.append((v, idx, k, qual))
    if not cands:
        return None
    cands.sort(key=lambda t: (t[0], t[1]))
    v, _, k, qual = cands[0]
    name = next(n for n in names if key(n) == k)
    why = f"零件超载必须丢：可丢的里估值最低的是 {k}（{v:.0f} 分）"
    if qual:
        why += f"（{qual}）"
    if len(cands) > 1:
        why += "；其次 " + "、".join(f"{c[2]} {c[0]:.0f}" for c in cands[1:4])
    if skipped:
        why += "；跳过 " + "、".join(skipped)
    return name, why, ["GAP-PH-03", "VOD-PH-BOX-01", "R-L-30", "R-L-31", "discard_order", "H-11",
                       "pharmarcist BV1npW16tEHp 47:04–47:44"]


def worst_discard_value(ctx: Ctx, page: Optional[Page] = None) -> Optional[tuple[str, float]]:
    """The part we would discard now and its keep-value (for R-L-03 comparisons)."""
    name, _, _ = discard_choice_explained(list(ctx.state.parts), ctx)
    if name is None:
        return None
    v, _, _ = part_value(name, item_category(name, ctx), page, ctx)
    return name, v


# ==========================================================================================================
# LOOT (战利品)
# ==========================================================================================================
_LOOT_OK_WORDS = ("希望", "指挥经验", "护盾", "目标生命", "源石锭", "招募券", "收藏品", "零件", "加工品", "自然物",
                  "种子", "典训")
_LOOT_REFUSE = ("他缚", "一串钱伥")             # 血衣之下 rule: 他缚、一串钱伥不拿 (R-E 表)


def _known_relic(name: str, ctx: Ctx) -> bool:
    """A relic named in POLICY's tables (relic_tiers / relic_by_ending) or known to the DB.  Battle loot prints
    relics as 'name effect…' without a category (rogue7/0624: 悬丝傀儡 敌人被晕眩、冻结、束缚时…), so parse leaves
    them 'other'; without this the pilot stopped on every relic drop (integration fix 2026-11-10)."""
    k = key(name)
    if not k:
        return False
    tiers = pdget(ctx, "relic_tiers", {}) or {}
    names = set()
    for t in ("must", "good", "skip"):
        names |= {key(x) for x in tiers.get(t, []) or []}
    names |= {key(m.get("relic", "")) for m in tiers.get("must_if", []) or [] if isinstance(m, dict)}
    for end in (pdget(ctx, "relic_by_ending", {}) or {}).values():
        if isinstance(end, dict):
            for lst in end.values():
                if isinstance(lst, list):
                    names |= {key(_strip_qual(x)[0]) for x in lst if isinstance(x, str)}
    if k in names:
        return True
    try:                                   # the DB's relic table (item_category defaults to 'relic': not usable)
        if k in _kb_relic_scores([name], None, ctx):
            return True
    except Exception:
        pass
    # integration v0.3 (IT3-9): ctx.kb is None in the pilot (policy_common has no Kb), so every relic outside the
    # POLICY tables stopped the run (live run 7: 演出用香水 0082, Scout的狙击镜 0214, both in rc_relics).  The
    # game-data relic list (blackflow.db rc_relics, read-only) identifies the entry; its value is then the
    # default relic score (R-L-20 「藏品免费拿」, R-L-22 表外 → recorded by name).
    return k in _db_relic_names()


_RELIC_NAMES: list = []


def _db_relic_names() -> frozenset:
    if _RELIC_NAMES:
        return _RELIC_NAMES[0]
    out: frozenset = frozenset()
    try:
        import sqlite3
        con = sqlite3.connect(T.DB_URI, uri=True)
        try:
            out = frozenset(key(r[0]) for r in con.execute("SELECT name FROM rc_relics") if r[0])
        finally:
            con.close()
    except Exception:                      # noqa: BLE001 - no DB: unknown relics still stop (H-07)
        out = frozenset()
    _RELIC_NAMES.append(out)
    return out


def _entry_name(label: str) -> str:
    s = re.sub(r"^战利品[:：]\s*", "", label).strip()
    return re.split(r"\s", s)[0] if s else s


def decide_loot(page: Page, ctx: Ctx) -> Decision:
    return final_check(leave_popup(page, _decide_loot(page, ctx)), page)


def leave_popup(page: Page, d: Decision) -> Decision:
    """ark #53 (live 11-13 run 25 F4): 「直接离开」 does not leave at once — a small 「确定离开？」 box opens under it and only
    its ✓ leaves (tapping 直接离开 again does nothing).  With the box on screen: a LEAVE decision becomes the ✓; any other
    action (the policy still wants an item) first closes the box with ✕ 「不走了」."""
    pl = page.payload
    ok, no = getattr(pl, "leave_confirm_xy", None), getattr(pl, "leave_cancel_xy", None)
    a = d.action
    if (ok is None and no is None) or d.kind != DecisionKind.ACT or a is None:
        return d
    if a.kind == ActKind.LEAVE:
        if ok is None:
            return stop("「确定离开？」已经弹出，但读不到它的 ✓", "no leave ✓", list(d.cites) + ["ark#53", "H-07"])
        c = find_action(page, ActKind.CONFIRM, xy=ok) or mk_action(ActKind.CONFIRM, "确认离开 ✓", ok, "ready 8",
                                                                    target="确认离开")
        return Decision(kind=DecisionKind.ACT, action=c, reason=d.reason + "；「确定离开？」已弹出 → 点 ✓ 才真的离开(ark #53)",
                        cites=_dedup(list(d.cites) + ["ark#53"]), alternatives=d.alternatives, memo=d.memo,
                        clear_pending=d.clear_pending, pending=d.pending)
    if no is not None:
        c = find_action(page, ActKind.CANCEL, xy=no) or mk_action(ActKind.CANCEL, "不走了 ✕", no, "ready 3",
                                                                   target="不走了")
        return Decision(kind=DecisionKind.ACT, action=c,
                        reason=f"「确定离开？」弹出了，但还要拿战利品（{d.reason}）→ 先点 ✕ 不走了(ark #53)",
                        cites=_dedup(list(d.cites) + ["ark#53"]), alternatives=d.alternatives)
    return d


def _decide_loot(page: Page, ctx: Ctx) -> Decision:
    lp: T.LootPage = page.payload                      # type: ignore[assignment]
    if lp is None:
        return stop("战利品页没有解析出内容", "payload 缺失", ["H-07"])
    free = box_free_of(ctx)
    overloaded = lp.box_overloaded or (page.hud is not None and page.hud.box_overload)
    cands: list[tuple[float, T.LootEntry, str, list[str]]] = []
    alts: list[Alternative] = []
    for e in lp.entries:
        name = _entry_name(e.label)
        kind = e.kind
        if kind == "other":
            if "抉择" in e.label or e.verb == "选择":
                kind = "choice"
            elif "招募券" in e.label:
                kind = "ticket"
            elif "源石锭" in e.label:
                kind = "ingots"
            elif _known_relic(name, ctx):
                kind = "relic"          # parse only tags choice/ingots/ticket; 'X <effect>' relics came as 'other'
            elif item_category(name, ctx) in ("move", "natural", "concept", "seed", "passive"):
                kind = "part"
        if originite_like(e.label):
            alts.append(Alternative(e.label, None, "涉及源石 / 提货券 (H-05)"))
            continue
        forbidden = forbidden_text_hit(name)
        if forbidden:
            alts.append(Alternative(e.label, None, f"按 {forbidden[1]} 跳过{name}"))
            continue
        if any(r in e.label for r in _LOOT_REFUSE):
            alts.append(Alternative(e.label, None, "他缚 / 一串钱伥 不拿"))
            continue
        if kind == "ingots":
            cands.append((100.0, e, "源石锭直接收", ["R-L-04"]))
        elif kind == "relic":
            v, why, c = relic_values([name], page, ctx)[name]
            if v < 0:
                alts.append(Alternative(e.label, v, why))
                continue
            cands.append((90.0, e, f"藏品免费拿: {why}", ["R-L-20"] + c))
        elif kind == "part":
            cat = item_category(name, ctx)
            v, why, c = part_value(name, cat, page, ctx)
            pri = 85.0 if key(name) == "回声玉米" else 75.0
            if (free is not None and free <= 0) or overloaded:
                w = worst_discard_value(ctx, page)
                if w is not None and v <= w[1]:
                    alts.append(Alternative(e.label, v, f"零件箱满，不如要丢的 {w[0]}({w[1]:.0f})"))
                    continue
                if w is None:
                    alts.append(Alternative(e.label, v, "零件箱满且没有可丢的零件"))
                    continue
            cands.append((pri, e, f"零件: {why}（玉米先于券）", ["R-L-04", "R-L-32"] + c))
        elif kind == "ticket":
            cands.append((80.0, e, "招募券先收下（招不招在招募页决定）", ["R-L-04", "R-R-02"]))
        elif kind == "choice":
            cands.append((70.0, e, "“抉择”打开 N选1 再按价值选", ["R-L-01", "R-L-02", "R-L-03"]))
        elif any(w in e.label for w in _LOOT_OK_WORDS):
            cands.append((60.0, e, "常规战利品", ["R-B-06"]))
        elif e.verb == "收下" and "抉择" not in e.label and not overloaded and (free is None or free > 0):
            # LIVE_RUN_GAPS #14 / #31: every free 「收下」 entry is taken, in order (no money, not an N选1).  Only a
            # full / overloaded parts box (it may be a part that needs a discard decision) or another verb STOPs.
            cands.append((50.0, e, "免费战利品一律收下（不花钱、不二选一）；表外战利品按顺序全收(#31)",
                          ["LIVE_RUN_GAPS#14", "#31", "R-L-20", "R-L-22"]))
        else:
            return stop(f"战利品里有认不出的东西：{e.label}。要收下吗？（我的猜测：收下）", "表外战利品",
                        ["H-07", "R-L-22"])
    if not cands:
        leave = find_action(page, ActKind.LEAVE) or (
            mk_action(ActKind.LEAVE, "都不要: 直接离开", lp.leave_xy, "ready 8", target="直接离开")
            if lp.leave_xy else None)
        if leave is None:
            return stop("战利品都不想要，但页面上没有“直接离开”。", "无可拿项且无离开按钮", ["H-07"],
                        alternatives=alts)
        banned = [name for e in lp.entries if forbidden_text_hit(name := _entry_name(e.label))]
        reason = ("剩余奖励均为禁拿项（" + "、".join(banned) + "），直接离开"
                  if banned and len(banned) == len(lp.entries) else "剩下的战利品都不值得拿，直接离开")
        return act(leave, reason, ["R-L-03", "R-L-30"], alternatives=alts,
                   clear_pending=pending_of(ctx, "loot_pick") is not None)
    cands.sort(key=lambda t: -t[0])
    score, e, why, cites = cands[0]
    for s2, e2, w2, _ in cands[1:4]:
        alts.append(Alternative(e2.label, s2, "顺序靠后，下一轮再拿"))
    a = find_action(page, ActKind.TAKE, name=_entry_name(e.label), xy=e.xy)
    if a is None:
        a = mk_action(ActKind.TAKE, f"{e.verb} {_entry_name(e.label)}", e.xy, "ready 5",
                      target=_entry_name(e.label))
    kw: dict[str, Any] = {}
    if e.kind == "choice" or "抉择" in e.label:
        kw["pending"] = Pending(kind="loot_pick", target=_entry_name(e.label), data={"from": "loot"}, ttl=3)
        kw["expect"] = Expect(kinds=[PageKind.LOOT_PICK])
    elif e.kind == "ticket" or ("招募券" in e.label and "抉择" not in e.label):
        # #31: a loot ticket leads to the recruit page, which then follows the #21 order for the ticket's class
        cls = next((c for c in _OP_CLASSES if c in e.label), None)
        kw["pending"] = Pending("recruit", "", {"source": "loot", "cls": cls, "ticket": _entry_name(e.label)}, ttl=4)
        kw["expect"] = Expect(kinds=[PageKind.RECRUIT, PageKind.LOOT, PageKind.TRIVIAL])
    elif RELIC_NAME_MEMO and (e.kind == "relic" or (e.kind == "other" and _known_relic(_entry_name(e.label), ctx))):
        kw["memo"] = {"relics_gain": _entry_name(e.label)}          # audit #2: the collectible's name (LRG #38)
    return act(a, why, cites, score=score, alternatives=alts, **kw)


RELIC_NAME_MEMO = True       # audit 2026-11-14 #2: taken / picked collectibles → st.relics (memo, executed taps only)


_OP_CLASSES = ("重装", "特种", "近卫", "狙击", "医疗", "辅助", "先锋", "术师")


# ==========================================================================================================
# N选1
# ==========================================================================================================
def decide_loot_pick(page: Page, ctx: Ctx) -> Decision:
    return final_check(leave_popup(page, _decide_loot_pick(page, ctx)), page)


def _apply_pick_overrides(scored: list, ctx: Ctx) -> list:
    """loot_pick_overrides: {"prefer", "over", "if"} - when both cards are offered and `if` holds, `prefer` goes
    first (凉笙 BV1VA8a6xE93 #6: 多边贸易 重弹簧 over 涂装阿戈尔 when the spring reaches an unknown 诡秘 that may be
    the 黄店 / 小径).  Unknown → the value order stands."""
    rows = [r for r in pdget(ctx, "loot_pick_overrides", []) or [] if isinstance(r, dict)]
    if not rows or len(scored) < 2:
        return scored
    v = None
    for r in rows:
        pi = next((i for i, t in enumerate(scored) if same_name(t[1].name, str(r.get("prefer", "")))), None)
        oi = next((i for i, t in enumerate(scored) if same_name(t[1].name, str(r.get("over", "")))), None)
        if pi is None or oi is None or pi < oi:
            continue
        if v is None:
            v = O.build_vars(ctx)
            v.update({"multitrade": is_multitrade(ctx), "spring_reaches_unknown_secret":
                      spring_reaches_unknown_secret(ctx), "secret_shop_seen": secret_shop_seen(ctx),
                      # 2026-11-15 GUIDE-RECHECK GR-F1-MOSS (overlay 99g row; C01-121 / AU-66)
                      "gr_f1_moss": GR_F1_MOSS_ON, "legs_held": legs_held(ctx)})
            v = {a: b for a, b in v.items() if b is not None}
        if O.cond(str(r.get("if") or "False"), v, O.cond_funcs(ctx))[0] is not True:
            continue
        pv, pc, pw, pcites = scored[pi]
        scored = [scored[pi]] + [t for i, t in enumerate(scored) if i != pi]
        scored[0] = (pv, pc, pw + f"；{r.get('why') or '覆盖规则'}，优先于 {r.get('over')}",
                     list(pcites) + ["loot_pick_overrides"] + ([r["cite"]] if r.get("cite") else []))
    return scored


def orange_reward_move_needed(ctx, name):
    """A cave move and a later outer-map move each spend one use of the same item."""
    item = key(name)
    held = [p for p in ctx.state.parts if key(p.name) == item]
    outer = ctx.state.flags.get("orange_outer_moves") or {}
    inner = ctx.state.flags.get("plan_ahead") or {}
    inner_uses = (inner.get("items") or {}).get(item, 0) if inner.get("floor") == ctx.state.floor else 0
    if isinstance(outer, dict) and isinstance(outer.get("step"), int):
        outer_uses = (outer.get("uses") or {}).get(item, 0)
        if type(inner_uses) is int and type(outer_uses) is int:
            # Count only copies observed after the offering. Unknown durability contributes no credit.
            available = sum(max(0, _uses_left(p) or 0) for p in held if p.seen_step > outer["step"])
            return available < inner_uses + outer_uses
    # Older saves have just the outer item names and no inventory timestamp.
    return item in outer or item in plan_needed_moves(ctx, [p.name for p in held] + [name])


def _decide_loot_pick(page: Page, ctx: Ctx) -> Decision:
    lp: T.LootPickPage = page.payload                  # type: ignore[assignment]
    if lp is None or not lp.cards:
        return stop("N选1 页面没有读到卡片", "payload 缺失", ["H-07"])
    scored = []
    for c in lp.cards:
        if forbidden_text_hit(c.name):
            continue
        v, why, cites = pick_value(c, ctx, page)
        scored.append((v, c, why, cites))
    if not scored:
        leave = find_action(page, ActKind.LEAVE)
        if leave is None and lp.leave_xy:
            leave = mk_action(ActKind.LEAVE, "直接离开", lp.leave_xy, "ready 8", target="直接离开")
        if leave is None:
            return stop("本页只有禁拿奖励，未找到离开按钮", "禁拿奖励", ["R-N-20", "H-07"])
        return act(leave, "本页只有禁拿奖励，直接离开", ["R-N-20"], clear_pending=True)
    scored.sort(key=lambda t: -t[0])
    scored = _apply_pick_overrides(scored, ctx)
    # 凉笙 BV1vJeW6jESY: a spare outer-floor move is already budgeted, so an ordinary
    # movement reward loses to a useful natural. Relics, planned legs and box limits still win.
    spare = ctx.state.flags.get("orange_outer_spare")
    orange = (ctx.state.floor_name == "消耗螺旋" or ctx.state.flags.get("wonderland_fog") == "orange")
    if (type(spare) is int and spare > 0 and ctx.state.flags.get("wonderland_fog_floor") == 5
            and orange and in_cave(ctx, floor_of(page, ctx))
            and ctx.state.floor_name not in ("换心联结", "全知者盲区", "未亡者遗怨", "源石之城")
            and "loot_pick_overrides" not in scored[0][3]
            and item_category(scored[0][1].name, ctx, scored[0][1].category) == "move"
            and not ph_part_block(ctx, floor_of(page, ctx), "natural", buy=False)):
        for i, (v, card, why, cites) in enumerate(scored):
            cat = item_category(card.name, ctx, card.category)
            if cat == "natural" and v > 20 and key(card.name) in NATURALS and part_value(card.name, cat, None, ctx)[0] > 15:
                scored.pop(i)
                scored.insert(0, (v, card, why + f"；五层橙洞外图余 {spare} 行动力，优先自然物", cites + ["C01-57"]))
                break
            if (cat != "move" or orange_reward_move_needed(ctx, card.name)
                    or (never_discard(card.name, ctx) and key(card.name) != "一次性喷气背包")):
                break
    best_v, best, why, cites = scored[0]
    alts = [Alternative(c.name, v, w) for v, c, w, _ in scored[1:]]
    compare = pick_compare_text(lp, scored)
    if len(scored) > 1 and abs(scored[0][0] - scored[1][0]) < 1e-9 and \
            item_category(best.name, ctx, best.category) == "relic" and best_v <= 30:
        return stop(f"{lp.n}选1 两张卡都是表外藏品且分数相同：{'、'.join(c.name for c in lp.cards)}。拿哪个？（{compare}）",
                    "表外藏品无法区分", ["R-L-22", "H-07"], alternatives=alts)
    if PICK_TIE_BREAK and len(scored) > 1 and abs(scored[0][0] - scored[1][0]) < 1e-9 \
            and not {"loot_pick_overrides", "C01-57"}.intersection(scored[0][3] or []):
        # user 2026-11-13 12:50 「为什么你永远选左边的东西，你选之前对比左右的东西哪个更好了吗」: an equal score no longer
        # silently keeps the left card → explicit second order (long-term value), a remaining tie is asked
        tied = [t for t in scored if abs(t[0] - scored[0][0]) < 1e-9]
        why_tie = None
        # All natural rewards use the same slot. When limited by box space, compare their
        # ordinary scores to choose between them while keeping the cap for take/discard decisions.
        if (all(item_category(t[1].name, ctx, t[1].category) == "natural" for t in tied)
                and ph_part_block(ctx, floor_of(page, ctx), "natural", buy=False)
                and best_v == float((ph_box_cfg(ctx) or {}).get("pick_cap", 20))):
            uncapped = [pick_value(t[1], ctx, page, apply_box_limit=False)[0] for t in tied]
            high = max(uncapped)
            tied = [t for t, value in zip(tied, uncapped) if value == high]
            if len(tied) == 1:
                why_tie = f"同占一格，按原选卡评分 {high:g} 优先"
        if NA_BUG03_ON and len(tied) > 1 and best.name and best.name != "?" and all(
                same_name(t[1].name, best.name)
                and item_category(t[1].name, ctx, t[1].category) == item_category(best.name, ctx, best.category)
                for t in tied):
            # BUG-NA-03 (钠镓 BV1CgW86nE7x 07:18, frame 000438000: 4选1 「抉择」 + 坎诺特的触须 ×2 + 报废假肢 → 「2选1 平分」
            # stop): the tied cards are one item twice (same name / category; the effect text differs only by OCR
            # spill-over from the next card) → either one is the same pick: take the first
            tied = tied[:1]
            why = why + f"；{len([t for t in scored if same_name(t[1].name, best.name)])} 张同名同类卡 = 同一件，拿第一张（BUG-NA-03）"
            cites = list(cites) + ["BUG-NA-03"]
        ranks = [(LONG_TERM_RANK.get(item_category(t[1].name, ctx, t[1].category), 9), i) for i, t in enumerate(tied)]
        ranks.sort()
        if len(ranks) > 1 and ranks[0][0] == ranks[1][0]:
            return stop(f"{lp.n}选1 分数相同、长期价值也分不出：{compare}。拿哪个？", "2选1 平分",
                        ["USER-2PICK-TRANSPARENT", "R-L-22", "H-07"], alternatives=alts)
        win = tied[ranks[0][1]]
        if win is not scored[0]:
            scored = [win] + [t for t in scored if t is not win]
            best_v, best, why, cites = scored[0]
            alts = [Alternative(c.name, v, w) for v, c, w, _ in scored[1:]]
        why += "；" + (why_tie or f"平分 → 长期价值({item_category(best.name, ctx, best.category)})优先")
        cites = list(cites) + ["USER-2PICK-TRANSPARENT"]
    cat = item_category(best.name, ctx, best.category)
    free = box_free_of(ctx)
    clear = pending_of(ctx, "loot_pick") is not None
    if is_part(cat) and free is not None and free <= 0:
        w = worst_discard_value(ctx, page)
        if w is None or best_v <= w[1]:
            leave = find_action(page, ActKind.LEAVE) or (
                mk_action(ActKind.LEAVE, "都不要: 直接离开", lp.leave_xy, "ready 8", target="直接离开")
                if lp.leave_xy else None)
            why_skip = (f"零件箱满，最好的 {best.name}({best_v:.0f}) 不如要丢的 {w[0]}({w[1]:.0f})" if w
                        else "零件箱满且没有可丢的零件")
            if leave is not None:
                return act(leave, why_skip + "，两个都不拿", ["R-L-03", "R-L-30"] + cites, alternatives=alts,
                           clear_pending=clear)
            why = why + f"；{why_skip}，但页面没有“都不要”，只能拿最好的再丢"
            cites = cites + ["R-L-03"]
    a = find_action(page, ActKind.PICK_ONE, name=best.name, xy=best.xy)
    if a is None:
        a = mk_action(ActKind.PICK_ONE, f"只拿 {best.name}", best.xy, "ready 5", target=best.name)
    memo = {}
    nxt = pdget(ctx, "hope.next_op_relics.relics", None) or ["零食盒", "发泡胶", "指中狼", "疗养礼品卡", "老妈的鼓励",
                                                               "静谧扩香石"]
    hit = next((r for r in nxt if isinstance(r, str) and r and r in (best.name or "")), None)
    if hit:                                   # cross-area X2 (R-R-04): the next recruit / promotion takes its effect
        memo["flags.pending_next_op_relic"] = hit
    if RELIC_NAME_MEMO and (cat == "relic" or key(best.name).endswith("-新典训")):
        memo["relics_gain"] = best.name       # audit #2: the picked collectible's name (LRG #38)
    return act(a, f"{lp.n}选1 拿 {best.name}: {why}" + (f"（{compare} → 拿 {best.name}）" if compare else ""), cites,
               score=best_v, alternatives=alts, clear_pending=clear, memo=memo)


PICK_TIE_BREAK = True          # module switch (old exact-tie tests patch it off)
NA_BUG03_ON = True             # test switch: BUG-NA-03 N选1 tie between same-name same-category cards → take the first
# long-term value of an N选1 card when the scores tie (lower = keeps longer): a collectible stays the whole run, a
# move part is one use
LONG_TERM_RANK = {"relic": 0, "dianxun": 0, "ticket": 1, "concept": 2, "passive": 2, "natural": 3, "seed": 3,
                  "move": 4}


def pick_compare_text(lp: T.LootPickPage, scored: list) -> str:
    """「左 A 30 vs 右 B 45」 (screen order; 3+ cards: 1/2/3) — every card's score is shown, not only the winner's."""
    if len(scored) < 2:
        return ""
    vals = {id(c): v for v, c, _w, _c in scored}
    cards = sorted((c for _v, c, _w, _c in scored), key=lambda c: (c.xy[0], c.xy[1]))
    sides = ["左", "右"] if len(cards) == 2 else [str(i) for i in range(1, len(cards) + 1)]
    return " vs ".join(f"{s} {c.name} {vals[id(c)]:.0f}" for s, c in zip(sides, cards))


# ==========================================================================================================
# parts box / discard flow
# ==========================================================================================================
def _box_parts(box: T.PartsBoxPage, ctx: Ctx) -> list[PartEntry]:
    vis = [PartEntry(name=s.name, value=s.value) for s in box.slots]
    if not box.more_right:
        return vis
    # hidden part of the box: what state remembers beyond the visible slots (by name multiplicity)
    rest = list(ctx.state.parts)
    for v in vis:
        for i, p in enumerate(rest):
            if same_name(p.name, v.name):
                rest.pop(i)
                break
    return vis + rest


def decide_parts_box(page: Page, ctx: Ctx) -> Decision:
    return final_check(_decide_parts_box(page, ctx), page)


def _close_box(page: Page, box: T.PartsBoxPage) -> Optional[Action]:
    a = find_action(page, ActKind.CLOSE)
    if a is None and box.close_xy:
        a = mk_action(ActKind.CLOSE, "收起零件箱", box.close_xy, "ready 5", target="收起")
    return a


def _purple_low_value(part):
    return (part.value <= 5 if part.value is not None else key(part.name) == "枯苔藓球")


def purple_junk(parts, ctx, offering, candidates=None):
    # Voluntary preparation only uses disposable low-value natural goods. Preserve cultigens,
    # concepts (especially 涂装阿戈尔), movement items and goods whose current sale value is high.
    eligible = set()
    for p in (parts if candidates is None else candidates):
        name = key(p.name)
        if (not same_name(name, offering) and item_category(name, ctx) == "natural"
                and part_value(name, "natural", None, ctx)[0] <= 15
                and _purple_low_value(p)):
            eligible.add(name)
    return discard_choice_explained(parts, ctx, value_pick=True, allowed=eligible)[0]


def purple_box_open(page, ctx, offering):
    free = box_free_of(ctx)
    # The offered movement part will itself free one slot. Use the existing pre-chain target.
    target = int((ph_box_cfg(ctx) or {}).get("free_before_chain", 2))
    token = [ctx.state.floor, (ctx.state.flags.get("_last_go") or {}).get("step")]
    if (free is None or free + 1 >= target or ctx.state.flags.get("purple_box_attempt") == token
            or (not ctx.state.flags.get("parts_partial") and len(ctx.state.parts) >= (ctx.state.box_count or 0)
                and not purple_junk(ctx.state.parts, ctx, offering))):
        return None
    a = find_action(page, ActKind.OPEN_BOX)
    if a is None:
        return None
    return act(a, f"紫洞前留 {target} 格，祭品可腾 1 格，先整理廉价自然物", ["C01-53", "H-11"],
               pending=Pending("discard", data={"stage": "purple", "offering": offering, "target_free": target - 1}, ttl=4),
               memo={"flags.purple_box_attempt": token}, expect=Expect(kinds=[PageKind.PARTS_BOX]))


def _decide_parts_box(page: Page, ctx: Ctx) -> Decision:
    measurement = pending_of(ctx, "plank_box")
    if measurement:
        from bfpilot import plank_appraisal
        decision = plank_appraisal.box_decision(page, ctx, measurement)
        if decision is not None:
            return decision
    box: T.PartsBoxPage = page.payload                 # type: ignore[assignment]
    if box is None:
        return stop("零件箱页没有解析出内容", "payload 缺失", ["H-07"])
    pend = pending_of(ctx, "discard")
    data = dict(pend.data) if pend else {}
    if pend and data.get("stage") == "discard":
        before = data.get("count_before")
        if box.count is not None and before is not None and box.count != before - 1:
            return stop(f"丢弃 {data.get('name')} 后零件数是 {box.count}，应为 {before - 1}。请检查零件箱。",
                        "丢弃后数量不对 (H-11)", ["H-11"])
    must = box.must_discard
    if must <= 0 and box.count is not None and box.cap is not None and box.count > box.cap:
        must = box.count - box.cap
    purple = bool(data.get("offering") and ctx.state.floor == 3 and isinstance(data.get("target_free"), int))
    if purple and box.count is not None and box.cap is not None:
        must = max(must, data["target_free"] - (box.cap - box.count))
    rd = pending_of(ctx, "box_read")
    if rd is not None and must <= 0:
        # LIVE_RUN_GAPS #77 (user 2026-11-13 「规划路径的时候一定要考虑到自己拥有的所有零件」): per-floor inventory read;
        # every view is absorbed into st.parts by state._absorb_box → page right while more, then close
        sw = int((rd.data or {}).get("swipes", 0))
        if box.more_right and sw < 3:
            return act(scroll(page, "box_right", "零件箱右滑"), f"读零件箱({sw + 1}/3): 右边还有零件, 右滑接着读",
                       ["R-F-91", "H-11"], pending=Pending(kind="box_read", data={"swipes": sw + 1}, ttl=6))
        a = _close_box(page, box)
        if a is None:
            return stop("读完零件箱了，但找不到“收起”。", "无关闭按钮", ["H-07"])
        names = "、".join(s.name for s in box.slots) or "?"
        return act(a, f"零件箱读完（{box.count}/{box.cap}，这页: {names}），收起后按全部零件规划路线", ["R-F-91"],
                   clear_pending=True, expect=Expect(gone=["收起"]))
    if must <= 0:
        a = _close_box(page, box)
        if a is None:
            return stop("零件箱不超载了，但找不到“收起”。", "无关闭按钮", ["H-07"])
        return act(a, "零件箱已在上限内，收起", ["R-L-33", "H-11"], clear_pending=pend is not None,
                   expect=Expect(gone=["收起"]))
    from . import agent_actions
    if agent_actions.active(ctx):
        return agent_actions.register(ctx, agent_actions.box(page,ctx,must,purple))
    parts = _box_parts(box, ctx)
    name, why, cites = discard_choice_explained(parts, ctx, value_pick=True)     # GAP-PH-03: lowest part_value
    if purple:
        # Detail OCR can reject a selected copy. Recheck other slots without selecting that copy again.
        page_key = [[s.name, s.value] for s in box.slots]
        rejected = data.get("purple_rejected", [])
        candidates = [s for i, s in enumerate(box.slots) if [page_key, i] not in rejected] if len(rejected) < 6 else []
        visible_parts = [PartEntry(name=s.name, value=s.value) for s in candidates]
        name = purple_junk(parts, ctx, data["offering"], candidates=visible_parts)
        if not name:
            # The box can show its right-scroll hint on the last page. Stop when a page repeats.
            seen_pages = data.get("purple_pages", [])
            if len(rejected) < 6 and box.more_right and page_key and page_key not in seen_pages and len(seen_pages) < 3:
                return act(scroll(page, "box_right", "零件箱右滑"), "紫洞前查看右侧有没有可丢的廉价自然物",
                           ["C01-53", "H-11"], pending=Pending("discard", data=dict(data, purple_pages=seen_pages + [page_key]), ttl=4))
            if box.must_discard > 0 or (box.count is not None and box.cap is not None and box.count > box.cap):
                return stop("零件箱仍超载，当前没有可确认的廉价自然物。要保留哪些零件？", "紫洞整理未找到可丢的格位", ["C01-53", "H-11"])
            a = _close_box(page, box)
            if a is None:
                return stop("紫洞前整理结束，未找到收起按钮", "没有可确认的廉价零件", ["H-07"])
            return act(a, "没有可确认的廉价自然物，收起零件箱", ["C01-53"], clear_pending=True)
        why, cites = "紫洞前腾格，只清理低价值自然物", ["C01-53", "H-11"]
    if name is None:
        return stop(f"零件超载还要丢 {must} 件，但只剩永不丢弃 / 表外的零件。要丢哪个？（{why}）", why, cites)
    visible = [s for s in box.slots if same_name(s.name, name)]
    if not visible:
        if box.more_right and not data.get("scrolled_right"):
            nd = dict(data, stage="scroll", scrolled_right=True, name=name, count_before=box.count)
            return act(scroll(page, "box_right", "零件箱右滑"), f"要丢的 {name} 不在画面上，先右滑再读",
                       cites, pending=Pending(kind="discard", target=name, data=nd, ttl=4))
        vis_parts = [PartEntry(name=s.name, value=s.value) for s in box.slots]
        name, why, cites = discard_choice_explained(vis_parts, ctx, value_pick=True)
        if name is None:
            return stop(f"零件超载还要丢 {must} 件，画面上没有可丢的零件。（{why}）", why, cites)
        visible = [s for s in box.slots if same_name(s.name, name)]
    if purple:
        # Same-name copies can have different appraisals; tap the cheapest readable slot first.
        visible = sorted((s for s in visible if s in candidates and _purple_low_value(s)),
                         key=lambda s: (s.value is None, s.value or 0))
    slot = visible[0]
    a = find_action(page, ActKind.DISCARD_SELECT, name=name, xy=slot.xy)
    if a is None:
        a = mk_action(ActKind.DISCARD_SELECT, f"选中 {slot.name}", slot.xy, "wait 丢弃 3", target=slot.name,
                      guards=[guard_text(slot.name)] if guard_text(slot.name) else [])
    nd = dict(data, name=slot.name, stage="select", count_before=box.count, must=must)
    if purple:
        nd["purple_selected"] = [page_key, box.slots.index(slot)]
    return act(a, f"还需腾出 {must} 格：{why}" if purple else f"零件超载还要丢 {must} 件：{why}", cites,
               pending=Pending(kind="discard", target=slot.name, data=nd, ttl=4),
               expect=Expect(kinds=[PageKind.PART_DETAIL]))


def decide_part_detail(page: Page, ctx: Ctx) -> Decision:
    return final_check(_decide_part_detail(page, ctx), page)


def _decide_part_detail(page: Page, ctx: Ctx) -> Decision:
    det: T.PartDetailPage = page.payload               # type: ignore[assignment]
    if det is None:
        return stop("零件详情页没有解析出内容", "payload 缺失", ["H-07"])
    pend = pending_of(ctx, "discard")
    close = find_action(page, ActKind.CLOSE)
    if close is None:
        close = mk_action(ActKind.CLOSE, "关闭零件详情", det.close_xy or T.FIXED_TAPS["part_detail_close"],
                          "ready 5", target="关闭")
    if pend is None or pend.data.get("stage") != "select":
        return act(close, "没有要丢的计划，关闭详情", ["H-11"])
    want = str(pend.data.get("name") or pend.target)
    if not same_name(det.name, want):
        return stop(f"要丢 {want}，但详情页显示的是 {det.name}。请确认。", "详情名字不符 (H-11)", ["H-11"])
    if pend.data.get("offering") and (det.value is None or det.value > 5):
        value = "未读到" if det.value is None else str(det.value)
        retry = dict(pend.data, stage="purple")
        selected = retry.pop("purple_selected", None)
        if selected is not None:
            retry["purple_rejected"] = list(retry.get("purple_rejected", [])) + [selected]
        return act(close, f"详情显示{det.name}估价 {value}，保留这件自然物", ["C01-53", "H-11"],
                   clear_pending=selected is None, pending=Pending("discard", data=retry, ttl=4) if selected else None)
    if never_discard(det.name, ctx):
        return stop(f"{det.name} 在永不丢弃名单里，不丢。要怎么处理超载？", "永不丢弃 (R-L-31)",
                    ["R-L-31", "H-11"])
    a = find_action(page, ActKind.DISCARD)
    if a is None:
        if det.discard_xy is None:
            return stop("详情页没有“丢弃”按钮", "无丢弃按钮", ["H-07"])
        a = mk_action(ActKind.DISCARD, f"丢弃 {det.name}", det.discard_xy, "ready 5", target=det.name,
                      guards=[guard_text(det.name)] if guard_text(det.name) else [], extra="tap? 确认")
    elif not same_name(a.target or det.name, det.name):
        return stop(f"丢弃动作目标 {a.target} 和详情名 {det.name} 不一致", "目标不符 (H-11)", ["H-11"])
    nd = dict(pend.data, stage="discard", name=det.name)
    # live 2026-11-11 (run 12, LIVE_RUN_GAPS #37): the discarded part stayed in state.parts → drop one copy now
    import dataclasses as _dc
    matching = [p for p in (ctx.state.parts or []) if same_name(p.name, det.name)]
    if pend.data.get("offering") or "agent_value" in pend.data:
        matching = [p for p in matching if p.value in (det.value, None)]
        matching.sort(key=lambda p: p.value is None)
    keep = list(ctx.state.parts or [])
    if matching:
        keep.remove(matching[0])
    return act(a, f"详情确认是 {det.name}，丢弃", ["H-11", "R-L-30", "R-L-33"],
               memo={"parts": [_dc.asdict(p) for p in keep]} if matching else {},
               pending=Pending(kind="discard", target=det.name, data=nd, ttl=4),
               expect=Expect(kinds=[PageKind.PARTS_BOX]))


def decide_box_full_popup(page: Page, ctx: Ctx) -> Decision:
    return final_check(_decide_box_full_popup(page, ctx), page)


def _decide_box_full_popup(page: Page, ctx: Ctx) -> Decision:
    pp: T.PopupPage = page.payload                     # type: ignore[assignment]
    if pp is None or pp.kind != T.PopupKind.BOX_FULL:
        return stop("这不是零件箱已满的弹窗", "弹窗种类不符", ["H-07"])
    if ctx.state.parts:
        name, why, cites = discard_choice_explained(list(ctx.state.parts), ctx)
        if name is None:
            return stop(f"零件箱满了，但记得的零件里没有可丢的（{why}）。要丢哪个？", why, cites)
    a = find_action(page, ActKind.CONFIRM)
    if a is None:
        if pp.ok_xy is None:
            return stop("零件箱已满弹窗没有“确认”", "无确认按钮", ["H-07"])
        a = mk_action(ActKind.CONFIRM, "确认: 打开零件箱整理", pp.ok_xy, "ready 5", target="确认",
                      guards=["零件箱已满"])
    return act(a, "零件箱已满：打开零件箱按丢弃顺序丢一件", ["R-L-30", "H-11"],
               pending=Pending(kind="discard", data={"stage": "open"}, ttl=4),
               expect=Expect(kinds=[PageKind.PARTS_BOX]))


def box_overload_action(page: Page, ctx: Ctx) -> Decision:
    return final_check(_box_overload_action(page, ctx), page)


def _box_overload_action(page: Page, ctx: Ctx) -> Decision:
    """MAP / TRIVIAL with hud.box_overload → OPEN_BOX (the bottom-bar 零件箱 read from THIS page)."""
    if page.kind == PageKind.TRIVIAL:
        cont = find_action(page, ActKind.CONTINUE)
        if cont is not None:
            return act(cont, "零件箱超载：先关掉当前提示页，回到地图再打开零件箱", ["R-L-30", "H-11"])
    a = find_action(page, ActKind.OPEN_BOX)
    if a is None:
        cands = [t for t in page.texts if norm(t.t) == "零件箱" and t.y >= 600]
        if len(cands) != 1:
            return stop("零件箱超载，但画面底栏没有唯一的“零件箱”按钮。请打开零件箱。", "找不到零件箱按钮",
                        ["H-08", "H-11"])
        t = cands[0]
        # DESIGN §5.1 template `tap 零件箱@bottom`: a TEXT tap (ark matches the exact word first, so the
        # bottom-bar 零件箱 wins over 零件箱已超载).  The OCR xy is kept for logs only; H-08 provenance has no
        # OCR-text source for a coordinate tap (see notes/ark_requests_D.md).
        a = Action(kind=ActKind.OPEN_BOX, label="打开零件箱", target="零件箱", xy=(t.x, t.y),
                   script="tap 零件箱; wait 收起 4", guards=["零件箱"], meta={"ocr_xy": (t.x, t.y)})
    return act(a, "零件箱超载（要先丢零件才能移动）：打开零件箱", ["R-L-30", "R-L-33", "H-11"],
               pending=Pending(kind="discard", data={"stage": "open"}, ttl=4),
               expect=Expect(kinds=[PageKind.PARTS_BOX]))

"""bfpilot.macroplan - whole-run (macro) route planning from the guides, read by the floor planner.

User 2026-11-12:
  「分队计划里 … 目标、先后顺序、出口选择、检查清单、行动力分配都只是给人看的文字，规划器不读」 → wire them in;
  「还需要根据零件进行路径规划，因为零件的作用非常大」 → part-aware node values and item-entry triggers;
  「结构性原理的收益很高，需要谨慎使用，确保能够把收益放到最大」 → its uses only go to high-value legs;
  「看看金乌和其他所有攻略者是怎么规划路线的 … 一定要宏观规划，总结所有信息」 → the rules come from every guide
  (pilot_specs_pending/macro_route/*), 金乌 first (user 2026-11-11 20:00 金乌胜).

Data: policy key `macro_plan` (policy_overlays/47_macro_plan.json):
  rules[]        {id, floor (int | [ints] | "any"), ending ("I".."IV" | "any" | [..]), squad (name / profile | "any" | [..]),
                  if (safe expression | null), type, node, part, effect{...}, text, cites, confidence}
                  type: goal | order | principle | checklist   → announced / logged only (checklist: effect.check expr)
                        must_visit | prefer_visit | avoid      → node value +bonus / −penalty (effect.never: value 0)
                        exit                                   → that exit kind +bonus (effect.exit: dead_end | path_exit | boss)
                        ap                                     → effect.reserve_ap added to the floor's AP reserve (max)
                        target                                 → effect.cash_min / cash_goal at this floor's exit (shops keep it)
                        part_use                               → effect.keep_uses / keep_until_floor (move parts) or an
                                                                 item-entry trigger (effect.item_entry_bonus, node, once)
                        part_value                             → per held copy: node +effect.bonus
  passive_parts {name: {trigger: [node keys], bonus, once, cites}}   item leg INTO such a node fires the part
  goods_parts   {name: {node: [node keys] | "move" | "parts", ingots_per, cites}}  估价 growth → node value
  item_policy   {name: {min_leg_value, use_cost, cites}}                            e.g. 结构性原理
  collectibles  {enabled, weight, yield_by_node {key: expected 收藏品 per visit}, yield_if {key: expr}, ending_weight}
                user 2026-11-12 「以收藏品的数量为优先，大于其他规则」 + 「在保证结局的前提下追收藏品数量」: every node is
                worth weight × expected collectibles (above every ordinary rule); ending prerequisites
                (rules with effect.ending_critical) rank above it; hard safety gates (H-06 …) stay untouched
  resources     {life: {...}, hope: {...}}  user 2026-11-12 「只考虑路线最大收益，要考虑血量和希望进去」 → resource_adjust()
  relic_route   {收藏品: {node: [keys], bonus, ap_bonus, new_kind_bonus, hunt_bonus, if, cites}}
                user 2026-11-12 「根据 … 所有拥有的收藏品 … 进行规划」: a held relic changes node values (锈蚀的铁锤 → 行商,
                四叶草化石 → 得偿所愿/作战), AP (瞭望塔行动力 → 羽瞰点 +1), new-node-type hunting (黑流树海笔记,
                可疑的集点卡, 地质调查) and the value of a hunt end (鸡尾酒针 +, 探测先锋 −)
  ingot_value   points per 锭 on the node-value scale (0–100)

Every helper returns neutral values (0 / {} / []) when the data is missing, so a policy_data without the overlay plans
exactly as before.  Pure functions over ctx + vars; no I/O.
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from bfpilot import policy_events as pe
from bfpilot import types as T

K = T.NodeKind
CITE = "用户 2026-11-12 宏观路线规划"

# node keys per NodeKind used by exits (KIND_INFO.policy_key covers the content nodes)
EXIT_KEY = {K.DEAD_END: "dead_end", K.PATH_EXIT: "path_exit", K.BOSS: "boss", K.BOSS_UNSEEN: "boss",
            K.EXIT_UNSEEN: "exit_unseen"}
# rc_scrap passive_trigger_node → node keys (game data)
TRIGGER_KEYS = {
    "BATTLES": ("battle", "emergency", "settlement", "wandering_resident", "boss", "invalid_autopsy", "remnant"),
    "EVENTS": ("encounter", "wish", "loss_gain", "forward_step", "wonderland", "narrow", "fate", "secret_merchant",
               "strange_merchant", "safe_corner", "lookout", "clearing", "emergency_aid", "passage"),
    "ALL": ("*",),
    "WISH": ("wish",), "SACRIFICE": ("loss_gain",), "LIGHT": ("lookout",), "REST": ("safe_corner",),
}
NON_BATTLE = frozenset(TRIGGER_KEYS["EVENTS"])
BATTLE = frozenset(TRIGGER_KEYS["BATTLES"])

DEFAULT_BONUS = {"must_visit": 40.0, "prefer_visit": 15.0, "avoid": 20.0, "exit": 25.0}

# 2026-11-15 GUIDE-RECHECK (pilot_specs_pending/duel_default_fight.md):
#   GR-LIFE-ALL (policy_events.USER_LIFE_ALL_OFF_ON): every rule `if` passes through pe.user_life_expr (MR-137 life ≤7
#     never 据点, MR-138..141, MR3-nodes-031, MR4-LOVE-02 → the ≥1 floor) and resource_adjust drops its life discount
#     on battle nodes (battle_mult / floor1_ratio_mult); the heal_nodes bonus and the hope part stay.
#   GR-MR028 (user 2026-11-15 「先行一步 order and +60 win」): 文明开化 MR-028 / MR-029 (先行一步 −30) apply only while
#     there is no formal 机械师 (not E2) and no E1 6★ to send (policy_ops.fs_sendable).
GR_MR028_ON = True
GR_MR028_IDS = ("MR-028", "MR-029")


def _gr_fs_sendable(ctx: T.Ctx) -> bool:
    try:
        from bfpilot import policy_ops as _O            # lazy: policy_ops imports this module's callers
        return bool(_O.fs_sendable(ctx))
    except Exception:                                    # noqa: BLE001 - unknown → the rule applies as before
        return False


# ----------------------------------------------------------------------------------------------------------
# data access
# ----------------------------------------------------------------------------------------------------------
def cfg(ctx: T.Ctx) -> dict:
    v = pe.pd_get(getattr(ctx, "pd", None), "macro_plan", None)
    return v if isinstance(v, dict) and v.get("enabled", True) else {}


def _as_list(x: Any) -> list:
    if x is None:
        return []
    return list(x) if isinstance(x, (list, tuple, set, frozenset)) else [x]


_HOLDS_ANY_LIST = re.compile(r"holds_any\(\s*\[([^\]]*)\]\s*\)")


def _expr(e: Any) -> Any:
    """holds_any(['a','b']) → holds_any('a','b') (policy_events.cond takes varargs)."""
    if isinstance(e, str):
        return _HOLDS_ANY_LIST.sub(lambda m: f"holds_any({m.group(1)})", e)
    return e


def check(expr: Any, ctx: T.Ctx, vars: Optional[dict]) -> Optional[bool]:
    if expr in (None, "", True):
        return True
    try:
        ok, _miss = pe.cond(_expr(expr), ctx, dict(vars or {}))
    except Exception:                                    # noqa: BLE001 - a broken rule never breaks the route
        return None
    return ok


def _match(want: Any, have: Iterable[Any]) -> bool:
    w = [str(x) for x in _as_list(want) if x not in (None, "")]
    if not w or "any" in w:
        return True
    hv = {str(h) for h in have if h not in (None, "")}
    return any(x in hv for x in w)


def _floor_ok(want: Any, floor: Optional[int]) -> bool:
    w = _as_list(want)
    if not w or "any" in [str(x) for x in w]:
        return True
    if floor is None:
        return False
    for x in w:
        if isinstance(x, str) and "-" in x:
            a, _, b = x.partition("-")
            if a.strip().isdigit() and b.strip().isdigit() and int(a) <= floor <= int(b):
                return True
        elif str(x).strip().isdigit() and int(x) == floor:
            return True
    return False


def squad_names(ctx: T.Ctx, vars: Optional[dict]) -> set:
    v = vars or {}
    out = {v.get("squad"), v.get("squad_profile"), getattr(ctx.state, "squad_name", None)}
    out = {pe.norm(x) for x in out if x}
    out |= {x[:-2] for x in out if x.endswith("分队")}        # 「多边贸易分队」 (card / HUD) = 「多边贸易」 (rules)
    return out | {"通用"} if not ({"多边贸易", "文明开化"} & out) else out


def rules(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict], types: Optional[Iterable[str]] = None,
          *, evaluate: bool = True) -> list[dict]:
    """The macro rules that apply here (floor, ending, squad, condition).  A rule whose condition is unknown (None)
    does not apply (conservative)."""
    c = cfg(ctx)
    if not c:
        return []
    want = set(types) if types else None
    v = dict(vars or {})
    ending = v.get("target_ending") or getattr(ctx.state, "target_ending", None)
    squads = squad_names(ctx, v)
    out = []
    ovr = c.get("rule_overrides") or {}                 # v10: later overlays patch generated rules by id
    for r in list(c.get("rules") or []) + key_item_rules(ctx, ending):
        if isinstance(r, dict) and r.get("id") in ovr and isinstance(ovr[r["id"]], dict):
            o = ovr[r["id"]]
            r = {**r, **o, "effect": {**(r.get("effect") or {}), **(o.get("effect") or {})}}
        if not isinstance(r, dict) or r.get("disabled"):
            continue
        if want is not None and r.get("type") not in want:
            continue
        if not _floor_ok(r.get("floor", "any"), floor):
            continue
        if not _match(r.get("ending", "any"), [ending]):
            continue
        if not _match(r.get("squad", "any"), squads):
            continue
        if evaluate and r.get("if") and check(pe.user_life_expr(r.get("if")), ctx, v) is not True:
            continue                                     # GR-LIFE-ALL: life thresholds → the ≥1 floor
        if evaluate and GR_MR028_ON and r.get("id") in GR_MR028_IDS and _gr_fs_sendable(ctx):
            continue                                     # GR-MR028: a 机械师 / E1 6★ can be sent → no −30
        out.append(r)
    return out


def _eff(r: dict, key: str, default: Any = None) -> Any:
    e = r.get("effect") or {}
    v = e.get(key, r.get(key, default))
    return default if v is None else v


def _num(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _tag(r: dict) -> str:
    cites = _as_list(r.get("cites"))
    return f"{r.get('id', '?')}" + (f" {cites[0]}" if cites else "")


# ----------------------------------------------------------------------------------------------------------
# node values
# ----------------------------------------------------------------------------------------------------------
def held_counts(ctx: T.Ctx) -> dict:
    out: dict = {}
    for p in getattr(ctx.state, "parts", None) or []:
        n = pe.norm(getattr(p, "name", "") or "")
        if n:
            out[n] = out.get(n, 0) + 1
    return out


def node_bonus(keys: Iterable[str], ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, list[str]]:
    """Macro rules (must/prefer/avoid/part_value) + goods-part 估价 growth for a content node with these policy keys.
    Returns (delta, notes); delta None-safe.  An `avoid` with effect.never → returns (-inf marker) handled by caller."""
    ks = {k for k in keys if k}
    if not ks:
        return 0.0, []
    floor = (vars or {}).get("floor")
    delta, notes = 0.0, []
    # v10 UT-22 (HANDOFF §3.1 「MR-078 误伤理想源」): a 理想源 carries the 'emergency' key too, but its value has its own
    # rules (M-17 / M-CIV / UT-21) → 'avoid' rules see it without 'emergency' unless they name 'utopia_source'
    avoid_ks = ks - {"emergency"} if "utopia_source" in ks else ks
    for r in rules(ctx, floor, vars, ("must_visit", "prefer_visit", "avoid", "part_value")):
        nodes = set(_as_list(r.get("node")))
        if not (nodes & (avoid_ks if r.get("type") == "avoid" else ks)):
            continue
        # VOD-XL-EM-01 (2026-11-13): effect.require_keys = every listed key must be on the node (the 紧急-type 理想源
        # keeps USER-EM-01's +20 on floors 3+ through a rule that needs both 'emergency' and 'utopia_source')
        rk = set(_as_list(_eff(r, "require_keys", None)))
        if rk and not rk <= ks:
            continue
        t = r.get("type")
        if t == "part_value":
            part = r.get("part")
            n = held_counts(ctx).get(pe.norm(part or ""), 0) if part else 1
            if n <= 0:
                continue
            b = _num(_eff(r, "bonus", 0)) * n
        elif t == "avoid":
            if _eff(r, "never", False):
                return float("-inf"), [f"宏观规划避开({_tag(r)}): {r.get('text', '')[:40]}"]
            b = -abs(_num(_eff(r, "penalty", DEFAULT_BONUS["avoid"])))
        else:
            b = _num(_eff(r, "bonus", DEFAULT_BONUS[t]))
            if _eff(r, "ending_critical", False):
                b = max(b, _num(collect_cfg(ctx).get("ending_weight"), 0.0))   # 结局前置 > 收藏品数量
        if b:
            delta += b
            notes.append(f"宏观{'+' if b > 0 else ''}{b:g}({_tag(r)})")
    gb, gn = goods_bonus(ks, ctx, vars)
    rb, rn = relic_bonus(ks, ctx, vars)
    cb, cn = collectible_bonus(ks, ctx, vars)
    sb, sn = shop_plan_bonus(ks, ctx, vars)
    return delta + gb + rb + cb + sb, notes + gn + rn + cn + sn


def goods_bonus(keys: set, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, list[str]]:
    """自然物估价成长 (rc_scrap goods_growth_*): entering this node raises the 估价 of held goods → value.
    goods_parts[name].node = node keys (or 'battle' / 'non_battle' / 'shop'); ingots_per = 估价 per entry."""
    c = cfg(ctx)
    gp = c.get("goods_parts") or {}
    if not gp:
        return 0.0, []
    iv = _num(c.get("ingot_value"), 1.0)
    held = held_counts(ctx)
    total, notes = 0.0, []
    for name, spec in gp.items():
        n = held.get(pe.norm(name), 0)
        if n <= 0 or not isinstance(spec, dict):
            continue
        want = set()
        for k in _as_list(spec.get("node")):
            want |= BATTLE if k == "battle_any" else NON_BATTLE if k == "non_battle" else \
                {"secret_merchant", "strange_merchant"} if k == "shop" else {k}
        if not (want & keys):
            continue
        if spec.get("if") and check(spec.get("if"), ctx, vars) is not True:
            continue
        add = _num(spec.get("ingots_per")) * n * iv * _num(spec.get("weight", 1.0), 1.0)
        if add:
            total += add
            notes.append(f"{name}×{n} 估价{'+' if add > 0 else ''}{add:g}")
    return total, notes


# ----------------------------------------------------------------------------------------------------------
# exits, AP, cash
# ----------------------------------------------------------------------------------------------------------
def exit_bonus(kind: T.NodeKind, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, list[str]]:
    key = EXIT_KEY.get(kind)
    if key is None:
        return 0.0, []
    floor = (vars or {}).get("floor")
    delta, notes = 0.0, []
    for r in rules(ctx, floor, vars, ("exit",)):
        ex = set(_as_list(_eff(r, "exit", r.get("node"))))
        if key not in ex and not (key == "exit_unseen" and ex & {"dead_end", "path_exit"}):
            continue
        b = _num(_eff(r, "bonus", DEFAULT_BONUS["exit"]))
        if key == "exit_unseen":
            b *= 0.5                               # an unseen exit may be either kind
        delta += b
        notes.append(f"出口{key}{'+' if b >= 0 else ''}{b:g}({_tag(r)})")
    return delta, notes


def reserve_ap(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> tuple[int, list[str]]:
    best, notes = 0, []
    for r in rules(ctx, floor, vars, ("ap",)):
        v = _eff(r, "reserve_ap", None)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) > best:
            best = int(v)
            notes = [f"宏观规划留{best}行动力({_tag(r)}): {str(r.get('text', ''))[:40]}"]
    return best, notes


def cash_targets(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> dict:
    """{'min': hard floor-exit cash, 'goal': soft target, 'why': text} from `target` rules of this floor."""
    lo, goal, why = None, None, []
    for r in rules(ctx, floor, vars, ("target",)):
        m, g = _eff(r, "cash_min", None), _eff(r, "cash_goal", None)
        if isinstance(m, (int, float)) and not isinstance(m, bool):
            lo = max(lo or 0, int(m))
            why.append(f"出层现金≥{int(m)}({_tag(r)})")
        if isinstance(g, (int, float)) and not isinstance(g, bool):
            goal = max(goal or 0, int(g))
            why.append(f"目标≥{int(g)}({_tag(r)})")
    return {"min": lo, "goal": goal, "why": "; ".join(why)}


# ----------------------------------------------------------------------------------------------------------
# parts → route (item-entry triggers, item policy)
# ----------------------------------------------------------------------------------------------------------
def passive_triggers(ctx: T.Ctx, vars: Optional[dict]) -> list[tuple[str, set, float, bool]]:
    """Held passive parts that fire when a MOVE part lands on a node: [(name, node keys, bonus, once)]."""
    c = cfg(ctx)
    pp = c.get("passive_parts") or {}
    held = held_counts(ctx)
    out = []
    for name, spec in pp.items():
        if not isinstance(spec, dict) or held.get(pe.norm(name), 0) <= 0:
            continue
        if spec.get("if") and check(spec.get("if"), ctx, vars) is not True:
            continue
        keys = set()
        for t in _as_list(spec.get("trigger")):
            keys |= set(TRIGGER_KEYS.get(str(t), (t,)))
        b = _num(spec.get("bonus"))
        if keys and b:
            out.append((name, keys, b * held[pe.norm(name)] if not spec.get("once") else b, bool(spec.get("once"))))
    # part_use rules with an item-entry bonus (guide-specific uses: e.g. 涂装阿戈尔 → 三层换心联结树洞)
    for r in rules(ctx, (vars or {}).get("floor"), vars, ("part_use",)):
        b = _num(_eff(r, "item_entry_bonus", 0))
        if b and r.get("node") and (not r.get("part") or held.get(pe.norm(r["part"]), 0) > 0):
            out.append((str(r.get("part") or r.get("id")), set(_as_list(r.get("node"))), b,
                        bool(_eff(r, "once", False))))
    return out


def item_entry_bonus(nodes: dict, keys_of, ctx: T.Ctx, vars: Optional[dict]) -> dict:
    """{cell: [(group, bonus, once)]} for unvisited cells an item leg may land on.  keys_of(gn) → policy keys."""
    trig = passive_triggers(ctx, vars)
    if not trig:
        return {}
    out: dict = {}
    for c, gn in nodes.items():
        if getattr(gn, "visited", False):
            continue
        ks = set(keys_of(gn))
        if gn.kind in EXIT_KEY:
            ks.add(EXIT_KEY[gn.kind])
        for name, want, b, once in trig:
            if "*" in want or (want & ks):
                out.setdefault(c, []).append((name, b, once))
    return out


def item_policy(ctx: T.Ctx, name: str) -> dict:
    v = (cfg(ctx).get("item_policy") or {}).get(name)
    return v if isinstance(v, dict) else {}


def keep_uses(ctx: T.Ctx, name: str, floor: Optional[int], vars: Optional[dict]) -> Optional[int]:
    """Uses of `name` the macro plan keeps unspent on this floor (part_use keep_uses / keep_until_floor)."""
    best = None
    for r in rules(ctx, floor, vars, ("part_use",)):
        if pe.norm(r.get("part") or "") != pe.norm(name):
            continue
        k = _eff(r, "keep_uses", None)
        until = _eff(r, "keep_until_floor", None)
        if isinstance(until, (int, float)) and floor is not None and floor >= int(until):
            continue
        if isinstance(k, (int, float)) and not isinstance(k, bool):
            best = max(best or 0, int(k))
    return best


# ----------------------------------------------------------------------------------------------------------
# announce / checklist
# ----------------------------------------------------------------------------------------------------------
def floor_brief(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict], limit: int = 6) -> list[str]:
    """Goal / order lines for the committed floor-plan announcement (R-F-91)."""
    out = []
    rows = rules(ctx, floor, vars, ("goal", "order"))
    rows.sort(key=lambda r: not (r.get("effect") or {}).get("brief_first", False))
    for r in rows:
        out.append(f"{'目标' if r.get('type') == 'goal' else '顺序'}: {r.get('text', '')} [{_tag(r)}]")
        if len(out) >= limit:
            break
    return out


_LIFE_ONLY_CHECK = re.compile(r"\s*life(?:_raw)?\s*(?:>=|>)\s*\d+\s*")
_LIFE_ONLY_TEXT = re.compile(r"生命\s*(?:≥|>=|>)\s*\d")
_LIFE_PART = re.compile(r"[、，,；]?\s*生命\s*(?:≥|>=|>)\s*\d+")


def _life_only_check(expr: Any, text: str) -> bool:
    """A checklist item that only asks for a plain life level (MR-142 / MB2-114 / MP-*-C02 「生命 ≥8」); 生命+护盾
    lines (熄日 raw-eat) are not plain life items."""
    if "护盾" in text:
        return False
    if isinstance(expr, str) and expr.strip():
        return bool(_LIFE_ONLY_CHECK.fullmatch(expr))
    return bool(_LIFE_ONLY_TEXT.search(text))


def checklist(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> list[tuple[str, Optional[bool], str]]:
    """[(text, ok, tag)] - ok None when the item has no machine check or a value is unknown."""
    out = []
    for r in rules(ctx, floor, vars, ("checklist",)):
        expr = _eff(r, "check", None)
        text = str(r.get("text", ""))
        if pe.USER_LIFE_PREFS_OFF_ON and _life_only_check(expr, text):
            # GR-LIFE-PREFS (user 「Drop them too」): a 「生命 ≥N」 item is dropped; a text-only item that also names
            # other requirements (「精二主 C、生命 ≥8」) keeps them without the life part
            rest = "" if expr else _LIFE_PART.sub("", text).strip(" ，、；:：")
            if not rest:
                continue
            text = rest
        ok = check(expr, ctx, vars) if expr else None
        out.append((text, ok, _tag(r)))
    return out


# ----------------------------------------------------------------------------------------------------------
# collectibles (收藏品) → route  (user 2026-11-12 「所有拥有的收藏品」)
# ----------------------------------------------------------------------------------------------------------
def held_relics(ctx: T.Ctx) -> set:
    return {pe.norm(r) for r in (getattr(ctx.state, "relics", None) or []) if r}


def _relic_rows(ctx: T.Ctx, vars: Optional[dict]) -> list[tuple[str, dict]]:
    rr = cfg(ctx).get("relic_route") or {}
    held = held_relics(ctx)
    if not rr or not held:
        return []
    out = []
    for name, spec in rr.items():
        if not isinstance(spec, dict):
            continue
        n = pe.norm(name)
        if not any(n == h or (n and n in h) for h in held):
            continue
        if spec.get("if") and check(spec.get("if"), ctx, vars) is not True:
            continue
        out.append((name, spec))
    return out


def visited_kinds(ctx: T.Ctx) -> set:
    """Policy keys of every node type visited this run (all floors' memory)."""
    out = set()
    for mem in (getattr(ctx.state, "floors", None) or {}).values():
        for nm in (getattr(mem, "nodes", None) or {}).values():
            if getattr(nm, "visited", False):
                try:
                    pk = T.KIND_INFO[nm.kind].policy_key
                except Exception:                        # noqa: BLE001
                    pk = None
                if pk:
                    out.add(pk)
    return out


def _expand_keys(keys: Iterable[str]) -> set:
    want = set()
    for k in _as_list(keys):
        want |= BATTLE if k == "battle_any" else NON_BATTLE if k == "non_battle" else             {"secret_merchant", "strange_merchant"} if k == "shop" else {k}
    return want


def relic_bonus(keys: set, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, list[str]]:
    rows = _relic_rows(ctx, vars)
    if not rows:
        return 0.0, []
    total, notes = 0.0, []
    seen_kinds = None
    for name, spec in rows:
        b = 0.0
        if spec.get("node") and (_expand_keys(spec.get("node")) & keys):
            b += _num(spec.get("bonus"))
        nk = _num(spec.get("new_kind_bonus"))
        if nk:
            if seen_kinds is None:
                seen_kinds = visited_kinds(ctx)
            scope = _expand_keys(spec.get("new_kind_scope") or ["*"]) if spec.get("new_kind_scope") else None
            fresh = [k for k in keys if k not in seen_kinds and (scope is None or k in scope)
                     and k not in ("unknown_secret", "unknown_ominous", "dead_end", "path_exit", "boss")]
            if fresh:
                b += nk
        if b:
            total += b
            notes.append(f"收藏品「{name}」{'+' if b > 0 else ''}{b:g}")
    return total, notes


def relic_ap_bonus(keys: set, ctx: T.Ctx, vars: Optional[dict]) -> int:
    """AP gained (or lost) after entering a node of these keys because of held relics (瞭望塔行动力 → 羽瞰点 +1)."""
    tot = 0
    for _name, spec in _relic_rows(ctx, vars):
        if spec.get("ap_bonus") and (_expand_keys(spec.get("node") or []) & keys):
            tot += int(_num(spec.get("ap_bonus")))
    return tot


def relic_hunt_bonus(ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, list[str]]:
    """Value added to a planned hunt end (only where hunting is already allowed): 鸡尾酒针 +, 探测先锋 −."""
    tot, notes = 0.0, []
    for name, spec in _relic_rows(ctx, vars):
        hb = _num(spec.get("hunt_bonus"))
        if hb:
            tot += hb
            notes.append(f"收藏品「{name}」追猎{'+' if hb > 0 else ''}{hb:g}")
    return tot, notes


# ----------------------------------------------------------------------------------------------------------
# 血量 / 希望 (user 2026-11-12 「只考虑路线最大收益，要考虑血量和希望进去」)
# ----------------------------------------------------------------------------------------------------------
def _life(ctx: T.Ctx, vars: Optional[dict]) -> Optional[int]:
    """Last read life (stale counts: a stale reading is still the best estimate); None = never read."""
    v = vars or {}
    for k in ("life_raw",):
        x = v.get(k)
        if isinstance(x, (int, float)) and not isinstance(x, bool):
            return int(x)
    x = getattr(ctx.state, "life", None)
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


# VOD-JW-XH-003 (金乌 BV1xhHu6bEy3 1:30 / 2:05 「主要思路还是多打架」; user-approved 2026-11-13): N16 starts at
# 目标生命 4/4 and 金乌 still fights 2–4 battles on floor 1.  The absolute margin (life − need 8) called full HP
# 「low」 (作战 ×0.5).  On floor 1, when even full HP would sit inside the battle_mult bands, judge by life/life_max
# instead: full HP is never low; a real loss (≤3/4, ≤1/2) keeps a discount.  resources.life.floor1_ratio_mult
# overrides these rows.  H-06 「生命 ≤7 不进居民据点」 is a separate rule (M-08 / settlement_min_life) and unchanged.
FLOOR1_RATIO_MULT = ({"ratio_le": 0.5, "mult": 0.5}, {"ratio_le": 0.75, "mult": 0.8})


def _life_max(ctx: T.Ctx, vars: Optional[dict]) -> Optional[int]:
    x = (vars or {}).get("life_max")
    if not (isinstance(x, (int, float)) and not isinstance(x, bool)):
        x = getattr(ctx.state, "life_max", None)
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0 else None


def floor1_life_ratio(lc: dict, life: int, need: int, floor: Optional[int], ctx: T.Ctx, vars: Optional[dict]
                      ) -> Optional[float]:
    """VOD-JW-XH-003: life/life_max when floor 1 judges low life by ratio (None = keep the absolute margin)."""
    if floor != 1:
        return None
    lmax = _life_max(ctx, vars)
    if lmax is None:
        return None
    top = max([int(r.get("margin_le", -99)) for r in lc.get("battle_mult") or []] or [-99])
    if lmax - need > top:
        return None                                  # full HP is already outside the bands (N≤15 life 12+)
    return min(1.0, life / lmax)


def _hope(ctx: T.Ctx, vars: Optional[dict]) -> Optional[int]:
    x = (vars or {}).get("hope")
    if not (isinstance(x, (int, float)) and not isinstance(x, bool)):
        x = getattr(ctx.state, "hope", None)
    return int(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def life_need(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> int:
    """Life the run should keep for what is ahead (resources.life.need_by_floor; ending-specific overrides)."""
    lc = (cfg(ctx).get("resources") or {}).get("life") or {}
    end = str((vars or {}).get("target_ending") or getattr(ctx.state, "target_ending", "") or "")
    tbl = (lc.get("need_by_ending") or {}).get(end) or lc.get("need_by_floor") or {}
    v = tbl.get(str(floor)) if floor is not None else None
    return int(v) if isinstance(v, (int, float)) else int(lc.get("need_default", 8))


def hope_deficit(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> Optional[int]:
    hc = (cfg(ctx).get("resources") or {}).get("hope") or {}
    h = _hope(ctx, vars)
    if h is None or not hc:
        return None
    tbl = hc.get("target_by_floor") or {}
    tgt = tbl.get(str(floor), hc.get("target", 0)) if floor is not None else hc.get("target", 0)
    return max(0, int(tgt) - h)


def resource_adjust(keys: Iterable[str], val: float, ctx: T.Ctx, vars: Optional[dict]
                    ) -> tuple[float, list[str]]:
    """Node value after weighing 血量 and 希望.  Battle-type nodes lose value as the life margin (life − what the
    coming boss / thresholds need) shrinks; nodes that restore life or give hope gain value while short.
    Neutral when the data or the reading is missing."""
    res = cfg(ctx).get("resources") or {}
    if not res:
        return val, []
    ks = set(keys)
    floor = (vars or {}).get("floor")
    notes = []
    lc = res.get("life") or {}
    life = _life(ctx, vars)
    if lc and life is not None:
        need = life_need(ctx, floor, vars)
        margin = life - need
        ratio = floor1_life_ratio(lc, life, need, floor, ctx, vars) if ks & BATTLE and val > 0 else None
        if pe.USER_LIFE_ALL_OFF_ON:
            pass                                       # GR-LIFE-ALL: no life discount on battle nodes (user 11-15)
        elif ratio is not None:
            # VOD-JW-XH-003: floor 1 with a short life_max (N16 4/4) → life/life_max, full HP is never low
            rows = lc.get("floor1_ratio_mult") or FLOOR1_RATIO_MULT
            for row in sorted(rows, key=lambda r: r.get("ratio_le", 0)):
                if ratio <= float(row.get("ratio_le", -1)):
                    m = float(row.get("mult", 1.0))
                    val *= m
                    notes.append(f"血量{life}/{_life_max(ctx, vars)}(一层按比例) 作战×{m:g}(VOD-JW-XH-003)")
                    break
        elif ks & BATTLE and val > 0:
            for row in sorted(lc.get("battle_mult") or [], key=lambda r: r.get("margin_le", 0)):
                if margin <= int(row.get("margin_le", -99)):
                    m = float(row.get("mult", 1.0))
                    val *= m
                    notes.append(f"血量{life}(余量{margin}) 作战×{m:g}")
                    break
        heal = lc.get("heal_nodes") or {}
        if margin <= int(lc.get("heal_margin_le", 3)) and val > 0 and not pe.USER_LIFE_PREFS_OFF_ON:
            # v10 M8-1: never revives a vetoed node; GR-LIFE-PREFS (user 「Drop them too」): no low-life heal bonus
            for k in ks:
                if k in heal:
                    val += float(heal[k])
                    notes.append(f"血量{life}偏低 {k}+{float(heal[k]):g}")
    bc = res.get("box") or {}
    bf = (vars or {}).get("box_free")
    if bc and isinstance(bf, (int, float)) and not isinstance(bf, bool) and bf <= int(bc.get("full_le", 0)):
        hit = ks & set(_as_list(bc.get("drop_nodes")))
        if hit and val > 0:
            pen = float(bc.get("penalty", 10.0))
            val = max(0.0, val - pen)
            notes.append(f"零件箱满({bf}空) {'/'.join(sorted(hit))} 掉的零件拿不下 −{pen:g}")
        shop = ks & {"secret_merchant", "strange_merchant"}
        if shop and val > 0 and bc.get("full_shop_bonus"):  # user 2026-11-12 10:55: full box → go sell junk in a shop
            sb = float(bc["full_shop_bonus"])
            val += sb
            notes.append(f"零件箱满({bf}空) 去行商卖掉废件腾格子 +{sb:g}")
    hc = res.get("hope") or {}
    d = hope_deficit(ctx, floor, vars)
    if hc and d and val > 0:                                          # v10 M8-1
        per = float(hc.get("per_point", 3.0))
        for k in ks:
            gain = (hc.get("nodes") or {}).get(k)
            if gain:
                add = per * min(float(gain), float(d))
                val += add
                notes.append(f"希望差{d} {k}+{add:g}")
    return val, notes


def hope_exit_ap_extra(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> float:
    """Extra value per leftover AP at an exit that converts AP → 希望 (尽头, 三层 boss) while hope is short."""
    hc = (cfg(ctx).get("resources") or {}).get("hope") or {}
    d = hope_deficit(ctx, floor, vars)
    return float(hc.get("exit_ap_extra", 0.0)) if d else 0.0


# ----------------------------------------------------------------------------------------------------------
# 收藏品数量 (user 2026-11-12 「以收藏品的数量为优先，大于其他规则」)
# ----------------------------------------------------------------------------------------------------------
def collect_cfg(ctx: T.Ctx) -> dict:
    c = cfg(ctx).get("collectibles")
    return c if isinstance(c, dict) and c.get("enabled", True) else {}


def collectible_yield(keys: Iterable[str], ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    """Expected 收藏品 from one visit of a node with these policy keys (max over the keys), conditions applied."""
    cc = collect_cfg(ctx)
    tbl = cc.get("yield_by_node") or {}
    cond = cc.get("yield_if") or {}
    best, bk = 0.0, ""
    for k in keys:
        y = tbl.get(k)
        if not isinstance(y, (int, float)) or isinstance(y, bool) or y <= best:
            continue
        if cond.get(k) and check(cond.get(k), ctx, vars) is not True:
            continue
        best, bk = float(y), k
    fog = (vars or {}).get("wonderland_fog")
    if bk == "wonderland" and fog:
        best = wonderland_fog_yield(str(fog), ctx, vars, best)
    if best and bk in ("secret_merchant", "strange_merchant"):
        cash = (vars or {}).get("cash")
        per = _num(cc.get("cash_per_collectible"), 10.0)
        if isinstance(cash, (int, float)) and per > 0:
            best = min(best, max(0.0, float(cash)) / per + _num(cc.get("shop_sell_bonus"), 0.0))
    return best, bk


def wonderland_fog_yield(fog: str, ctx: T.Ctx, vars: Optional[dict], default: float) -> float:
    """v10 M8-6 / LR3-WONDERLAND-FOG (宏观 §3 表 + §8.6; collectibles.wonderland_by_fog): 橙/金 3, 绿 2, 紫 = 2 ×
    涂装阿戈尔 × 3 个失与得 (the data's own formula), 蓝 = 刷新洞 (cash ≥60 or 回声玉米 → cash / 锭每藏, ≤5; else 0.5),
    红 0 (not entered, M-16)."""
    cc = collect_cfg(ctx)
    tbl = cc.get("wonderland_by_fog") or {}
    f = tbl.get(fog)
    if isinstance(f, (int, float)) and not isinstance(f, bool):
        return float(f)
    if fog == "purple":
        return 2.0 * held_counts(ctx).get(pe.norm("涂装阿戈尔"), 0) * 3.0
    if fog == "blue":
        cash = (vars or {}).get("cash")
        cash = cash if isinstance(cash, (int, float)) else getattr(ctx.state, "ingots", None)
        per = _num(cc.get("cash_per_collectible"), 10.0) or 10.0
        corn = pe.holds(ctx.state, "回声玉米")
        if (isinstance(cash, (int, float)) and cash >= 60) or corn:
            return min(5.0, max(0.0, float(cash or 0)) / per) if cash else 1.0
        return 0.5
    if fog == "red":
        return 0.0
    return default


def collectible_bonus(keys: set, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, list[str]]:
    cc = collect_cfg(ctx)
    if not cc:
        return 0.0, []
    y, k = collectible_yield(keys, ctx, vars)
    if y <= 0:
        return 0.0, []
    b = y * _num(cc.get("weight"), 60.0)
    return b, [f"收藏品≈{y:g}个 +{b:g}(收藏品优先, 用户 2026-11-12)"]


# ----------------------------------------------------------------------------------------------------------
# 为下一层预留零件 (user 2026-11-12 「什么时候需要为下一层预留零件，这个也要考虑」)
# ----------------------------------------------------------------------------------------------------------
FULLMAP_PARTS = ("结构性原理", "一次性喷气背包", "老妈妈的融雪", "力反馈方向盘")     # 「大飞 / 任意门」 (E-R-255)
CARRY_KEEP_ORDER = {
    # kept first → spent last.  重生之冰 / 金乌: 先用一次性大飞, 结构性原理留着
    "fullmap": ["结构性原理", "力反馈方向盘", "一次性喷气背包", "老妈妈的融雪"],
    # multi-use legs are the backbone (某中二的鸽子 背包公式: 常规腿 + 大飞)
    "legs": ["标准引擎", "气垫底座", "试作外骨骼", "报废假肢", "报废轮子", "鸣笛"],
}


def carry_group(name: str, spec: Any = None) -> Optional[str]:
    if name in FULLMAP_PARTS:
        return "fullmap"
    if name in CARRY_KEEP_ORDER["legs"]:
        return "legs"
    return None


def carry_targets(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> dict:
    """{'fullmap': n, 'legs': n, 'why': [...]}: move-part uses that must still be in the box when this floor ends,
    from part_use rules with effect.carry_fullmap / carry_legs (max over the matching rules).  vars default to
    policy_events.rule_vars(ctx) (plan_items has no map vars)."""
    v = dict(vars) if vars is not None else _rule_vars(ctx, floor)
    best = {"fullmap": 0, "legs": 0, "why": []}
    for r in rules(ctx, floor, v, ("part_use",)):
        for key, out in (("carry_fullmap", "fullmap"), ("carry_legs", "legs")):
            n = _eff(r, key, None)
            if isinstance(n, (int, float)) and not isinstance(n, bool) and int(n) > best[out]:
                best[out] = int(n)
                best["why"].append(f"{out}≥{int(n)}({_tag(r)})")
    return best


def _rule_vars(ctx: T.Ctx, floor: Optional[int]) -> dict:
    try:
        v = pe.rule_vars(ctx)
    except Exception:                                    # noqa: BLE001
        v = {}
    v["floor"] = floor
    return v


# ----------------------------------------------------------------------------------------------------------
# 结局关键道具 (user 2026-11-12 「如果去不同结局的话需要根据一些关键道具 … 根据所有信息宏观决定路线」)
# ----------------------------------------------------------------------------------------------------------
def key_item_rules(ctx: T.Ctx, ending: Optional[str]) -> list[dict]:
    """macro_plan.ending_key_items.<ending>: [{id, have_if, floors, type, node | exit, text, cites}] →
    ending-critical rules that apply only while the key item is NOT held (have_if false).  A held item (new
    information: 沙盘 bought, 信标 taken, 谒日之祈 paid) switches them off, so the committed floor plan re-plans
    (its node values change)."""
    if not ending:
        return []
    tbl = (cfg(ctx).get("ending_key_items") or {}).get(str(ending)) or []
    w = _num(collect_cfg(ctx).get("ending_weight"), 150.0) if collect_cfg(ctx) else 60.0
    out = []
    for k in tbl:
        if not isinstance(k, dict):
            continue
        have = k.get("have_if")
        r = {"id": k.get("id", "K-?"), "floor": k.get("floors", "any"), "ending": str(ending), "squad": "any",
             "if": f"not ({have})" if have else k.get("if"), "type": k.get("type", "must_visit"),
             "node": k.get("node"), "text": k.get("text", ""), "cites": k.get("cites") or [],
             "effect": {"ending_critical": True, "bonus": w}}
        if r["type"] == "exit":
            r["effect"] = {"exit": k.get("exit"), "bonus": _num(k.get("bonus"), w)}
        out.append(r)
    return out


# ----------------------------------------------------------------------------------------------------------
# shops & holdings across floors (user 2026-11-12 「把多边贸易的全部攻略内容都写到脚本里，路线规划要宏观规划，不能走一步看一步」)
#   shop_buy  {floor, shop: secret|strange|any, item (name or category), priority, if, max, min_cash_after, why}
#   shop_sell {floor, shop, item (name or category), when (expr), priority, why}
#   hold      {floor_exit, item (name or category), count, why}  — what must be in hand when floor_exit ends
# ----------------------------------------------------------------------------------------------------------
CATEGORY_NAMES = {
    "玉米": ("回声玉米",), "苔藓": ("多生苔藓",), "苔藓球": ("枯苔藓球",), "板藤": ("板藤",),
    "全图飞": FULLMAP_PARTS, "任意门": FULLMAP_PARTS,
    "加工品-腿": ("标准引擎", "气垫底座", "试作外骨骼", "报废假肢", "报废轮子"),
    # macro_route_v2 routing (DKLSOUL BV18Rui6yE5x): far movers = 外骨骼 / 气垫底座 + the full-map flyers
    "加工品-远距": ("试作外骨骼", "气垫底座") + FULLMAP_PARTS,
}
CATEGORY_KINDS = {"招募券": "ticket", "藏品": "relic", "藏品-数值": "relic", "自然物": "natural", "概念体": "concept",
                  "加工品": "move", "典训": "dianxun"}


def item_matches(name: str, cat: Optional[str], spec: str) -> bool:
    n, sp = pe.norm(name or ""), str(spec or "")
    if not sp:
        return False
    if sp in CATEGORY_NAMES:
        return any(pe.norm(x) == n or pe.norm(x) in n for x in CATEGORY_NAMES[sp])
    if sp in CATEGORY_KINDS:
        return (cat or "") == CATEGORY_KINDS[sp]
    return pe.norm(sp) == n or (len(pe.norm(sp)) >= 2 and pe.norm(sp) in n)


def owned_count(ctx: T.Ctx, spec: str) -> int:
    """W3 (MB_AUDIT): category specs (藏品/自然物/概念体/加工品/典训…) need each item's category to be counted."""
    try:
        from bfpilot import policy_loot as L
        catof = lambda x: L.item_category(x, ctx)              # noqa: E731
    except Exception:                                          # noqa: BLE001
        catof = lambda x: None                                 # noqa: E731
    n = 0
    for p in getattr(ctx.state, "parts", None) or []:
        if item_matches(p.name, catof(p.name) if spec in CATEGORY_KINDS else None, spec):
            n += 1
    for x in getattr(ctx.state, "relics", None) or []:
        if item_matches(x, "relic" if spec in CATEGORY_KINDS else None, spec):
            n += 1
    return n


def _shop_ok(r: dict, kind: Optional[str]) -> bool:
    sh = r.get("shop") or _eff(r, "shop", "any")
    return sh in (None, "any", "") or kind is None or sh == kind


def shop_buy_score(ctx: T.Ctx, name: str, cat: Optional[str], kind: Optional[str], floor: Optional[int],
                   cash: Optional[int], price: Optional[int], vars: Optional[dict] = None
                   ) -> Optional[tuple[float, str, list[str]]]:
    """Best matching shop_buy rule / unmet hold for this shelf item → (score, why, cites); None = no macro opinion."""
    v = dict(vars or {})
    v.setdefault("floor", floor)
    if cash is not None:
        v.setdefault("cash", cash)
    if floor == 2 and kind == "secret" and item_matches(name, cat, "涂装阿戈尔"):
        from bfpilot import shop_memory
        shop = shop_memory.here(ctx.state) or {}
        ahead = ctx.state.flags.get("plan_ahead") or {}
        visits = ahead.get("visits", []) if ahead.get("floor") == floor else []
        at = next((i for i, leg in enumerate(visits) if shop.get("cell")
                   and list(leg.get("cell") or []) == list(shop["cell"]) and leg.get("kind") == "秘境行商"), None)
        v["planned_loss_gain"] = at is not None and any(leg.get("kind") == "失与得" for leg in visits[at + 1:])
    best = None
    for r in rules(ctx, floor, v, ("shop_buy",)):
        spec = r.get("item") or _eff(r, "item", "")
        if not _shop_ok(r, kind) or not item_matches(name, cat, spec):
            continue
        mx = _eff(r, "max", None)
        if isinstance(mx, (int, float)) and owned_count(ctx, spec) >= int(mx):
            continue
        mca = _eff(r, "min_cash_after", None)
        if isinstance(mca, (int, float)) and cash is not None and price is not None and cash - price < int(mca):
            continue
        pri = int(_num(r.get("priority") or _eff(r, "priority", 5), 5.0))
        sc = max(55.0, 95.0 - 5.0 * pri)
        if best is None or sc > best[0]:
            best = (sc, f"多边攻略买单#{pri}: {r.get('text', '')[:40]} [{_tag(r)}]", ["macro_plan.shop_buy", str(r.get('id'))])
    for spec, need, r in hold_unmet(ctx, floor, v):
        if item_matches(name, cat, spec):
            fe = r.get("floor_exit") or _eff(r, "floor_exit", None)
            sc = 88.0 if fe == floor else 84.0      # W2: a next-floor hold must not dip into reserve cash (CRITICAL 85)
            if best is None or sc > best[0]:
                best = (sc, f"出{_eff(r, 'floor_exit', floor)}层要带 {spec}×{need}(还差) [{_tag(r)}]",
                        ["macro_plan.hold", str(r.get('id'))])
    return best


def hold_unmet(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict] = None) -> list[tuple[str, int, dict]]:
    """hold rules for THIS floor's exit (or the next floor's, which this floor's shops must already serve) not met."""
    c = cfg(ctx)
    if not c or floor is None:
        return []
    v = dict(vars or {})
    ending = v.get("target_ending") or getattr(ctx.state, "target_ending", None)
    squads = squad_names(ctx, v)
    out = []
    for r in c.get("rules") or []:
        if not isinstance(r, dict) or r.get("type") != "hold" or r.get("disabled"):
            continue
        fe = r.get("floor_exit") or _eff(r, "floor_exit", None)
        if not isinstance(fe, int) or fe not in (floor, floor + 1):
            continue
        if not _match(r.get("ending", "any"), [ending]) or not _match(r.get("squad", "any"), squads):
            continue
        if r.get("if") and check(r.get("if"), ctx, v) is not True:
            continue
        spec = r.get("item") or _eff(r, "item", "")
        need = int(_num(r.get("count") or _eff(r, "count", 1), 1.0)) - owned_count(ctx, spec)
        if need > 0:
            out.append((spec, need, r))
    return out


def shop_sell_wanted(ctx: T.Ctx, name: str, cat: Optional[str], kind: Optional[str], floor: Optional[int],
                     vars: Optional[dict] = None) -> Optional[tuple[int, str, list[str]]]:
    """A shop_sell rule wants this held item sold here now → (priority, why, cites)."""
    v = dict(vars or {})
    v.setdefault("floor", floor)
    for r in rules(ctx, floor, v, ("shop_sell",)):
        spec = r.get("item") or _eff(r, "item", "")
        if not _shop_ok(r, kind) or not item_matches(name, cat, spec):
            continue
        when = r.get("when") or _eff(r, "when", None)
        if when and check(when, ctx, v) is not True:
            continue
        # never sell what a hold rule still needs
        if any(item_matches(name, cat, s) for s, _n, _r in hold_unmet(ctx, floor, v)):
            continue
        return (int(_num(r.get("priority") or _eff(r, "priority", 5), 5.0)),
                f"多边攻略卖单: {r.get('text', '')[:40]} [{_tag(r)}]", ["macro_plan.shop_sell", str(r.get("id"))])
    return None


SHOP_NODE_KIND = {"secret_merchant": "secret", "strange_merchant": "strange"}


def shop_plan_bonus(keys: set, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, list[str]]:
    """Whole-run shopping plan pulls the route (user 2026-11-12 「路线规划要宏观规划，不能走一步看一步」):
    a shop node is worth more while this floor still has an unmet shop_buy (bought < max) or a hold that must be met
    by this floor's exit (full) / the next floor's exit (half).  Bonus per rule = max(8, 30 - 5*priority)."""
    kinds = {SHOP_NODE_KIND[k] for k in keys if k in SHOP_NODE_KIND}
    if not kinds:
        return 0.0, []
    v = dict(vars or {})
    floor = v.get("floor")
    total, notes = 0.0, []
    try:
        for r in rules(ctx, floor, v, ("shop_buy",)):
            if not any(_shop_ok(r, k) for k in kinds):
                continue
            if _eff(r, "route_pull", True) is False:
                continue                                 # VOD-CIV (2026-12-03): buy-if-seen rules never pull the route
            spec = r.get("item") or _eff(r, "item", "")
            mx = int(_num(r.get("max") or _eff(r, "max", 1), 1.0))
            if owned_count(ctx, spec) >= mx:
                continue
            b = max(8.0, 30.0 - 5.0 * _num(r.get("priority") or _eff(r, "priority", 3), 3.0))
            total += b
            notes.append(f"宏观购物+{b:g}({_tag(r)}: 买{spec})")
        for spec, need, r in hold_unmet(ctx, floor, v):
            fe = r.get("floor_exit") or _eff(r, "floor_exit", None)
            b = 25.0 * need * (1.0 if fe == floor else 0.5)
            total += b
            notes.append(f"宏观备货+{b:g}({_tag(r)}: 第{fe}层出口前要有{spec})")
    except Exception:                                  # noqa: BLE001 - a macro rule never breaks valuation
        return 0.0, []
    return min(total, 80.0), notes


def shop_revisit_value(kind_key: str, cell: Any, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    """W4 (MB_AUDIT): an already-visited shop is worth going back to when the whole-run plan says so; each shop is
    revisited at most once (ShopMemo.visits < 2), so the route can never loop on it.
      · an unmet hold for THIS floor's exit whose item was on that shop's shelf (or shelf unknown) → 15×need
      · 多边 F1 诡意行商 with exactly 1 AP left → +12 (MB2-027: 白拿1个苔藓球, 凑另一次卖3件+8)
      · 多边 F4/F5 黄店 second visit → +15 (MB2-116 / MB2-142 / MB-26: 增值后第二次进店提现)"""
    kind = SHOP_NODE_KIND.get(kind_key)
    if kind is None:
        return 0.0, "已访问"
    v = dict(vars or {})
    floor = v.get("floor")
    fm = (getattr(ctx.state, "floors", None) or {}).get(str(floor)) if floor is not None else None
    memo = None
    if fm is not None and cell is not None:
        memo = fm.shops.get(T.cell_key(cell))
    visits = int(getattr(memo, "visits", 1) or 1)
    if visits >= 2:
        return 0.0, "已访问(已回访过)"
    shelf = [x for sh in (getattr(memo, "shelves", None) or []) for x in sh]
    val, why = 0.0, []
    try:
        for spec, need, r in hold_unmet(ctx, floor, v):
            fe = r.get("floor_exit") or _eff(r, "floor_exit", None)
            if fe != floor:
                continue
            if not any(item_matches(x, None, spec) for x in shelf):
                continue
            val += 15.0 * need
            why.append(f"回访补货 {spec}×{need}({_tag(r)})")
        multi = any("多边" in s for s in squad_names(ctx, v))
        if multi and kind == "strange" and floor == 1 and v.get("ap") == 1:
            val += 12.0
            why.append("一层剩1行动力原地再进诡意行商白拿苔藓球(MB2-027)")
        appraised = ctx.state.flags.get("appraisal_hud")
        previous = getattr(memo, "appraisal_on_leave", None)
        if (multi and kind == "secret" and floor in (4, 5) and previous is not None
                and appraised is not None and appraised > previous
                and any(p.category == "自然物" for p in ctx.state.parts)):
            val += 15.0
            why.append("增值后第二次进黄店提现(MB2-116/142, MB-26)")
        if not multi and kind == "secret" and floor == 4 and memo is not None and fm.player_cell != cell:
            from bfpilot.policy_shop import restock_before_floor_five
            bonus, reason = restock_before_floor_five(ctx, cell, floor)
            if bonus:
                val += bonus
                why.append(reason)
        ap = v.get("ap")
        sold_here = (ctx.state.flags.get("sell3_nodes") or {}).get(f"{floor}|{T.cell_key(cell)}") if cell is not None else None
        moss = sum(p.name == "枯苔藓球" for p in ctx.state.parts)
        if multi and ap is not None and ap >= 2 and sold_here in (1, 2) and moss + 1 >= 3 - sold_here:
            # One moss on entry can finish a known, still-unpaid three-sale bonus.
            val += 8.0
            why.append(f"本店已卖{sold_here}件，可用苔藓球补足3件领尚未拿到的8锭")
        rv = revisit_cash_bonus(cell, ctx, v)          # VOD-YY-RT-01 (余余银 1:28:00 → 1:54:12)
        if rv[0] > 0:
            val += rv[0]
            why.append(rv[1])
        tb = tentacle_revisit_bonus(kind, cell, fm, ctx, v)   # GR-REVISIT-TENTACLE (C01-90)
        if tb[0] > 0:
            val += tb[0]
            why.append(tb[1])
    except Exception:                                  # noqa: BLE001
        return 0.0, "已访问"
    if val <= 0:
        return 0.0, "已访问"
    return min(val, 60.0), "已访问的店值得回访: " + "；".join(why)


# 2026-11-15 GUIDE-RECHECK GR-REVISIT-TENTACLE (手册01§4.4 / C01-90 「有失与得没上供 + 有触须：先出店上供，再触须回店
# 补货」): a visited 秘境行商 is worth one more visit (the W4 revisit, ShopMemo.visits < 2) once a 失与得 on the same floor
# was visited AFTER it, while 坎诺特的触须 is held, cash ≥ GR_TENTACLE_CASH and the box has a free slot.  The order half
# (黄店 → 失与得 while holding 触须) is the overlay 99g row GR-ORD-TENTACLE.
GR_REVISIT_TENTACLE_ON = True
GR_TENTACLE_BONUS = 20.0
GR_TENTACLE_CASH = 16


def tentacle_revisit_bonus(kind: str, cell: Any, fm: Any, ctx: T.Ctx, v: dict) -> tuple[float, str]:
    if not GR_REVISIT_TENTACLE_ON or kind != "secret" or fm is None or cell is None:
        return 0.0, ""
    if not pe.holds(ctx.state, "坎诺特的触须"):
        return 0.0, ""
    cash = v.get("cash") if v.get("cash") is not None else getattr(ctx.state, "ingots", None)
    bf = v.get("box_free")
    if not isinstance(cash, (int, float)) or isinstance(cash, bool) or cash < GR_TENTACLE_CASH:
        return 0.0, ""
    if isinstance(bf, (int, float)) and not isinstance(bf, bool) and bf < 1:
        return 0.0, ""
    nodes = getattr(fm, "nodes", None) or {}
    shop = nodes.get(T.cell_key(tuple(cell)))
    s0 = getattr(shop, "visited_step", None)
    if not isinstance(s0, int):
        return 0.0, ""
    lg_after = any(getattr(m, "kind", None) == K.LOSS_GAIN and getattr(m, "visited", False)
                   and isinstance(getattr(m, "visited_step", None), int) and m.visited_step > s0
                   for m in nodes.values())
    if not lg_after:
        return 0.0, ""
    return GR_TENTACLE_BONUS, (f"失与得上供后用坎诺特的触须回黄店补货 +{GR_TENTACLE_BONUS:g}"
                               f"(GR-REVISIT-TENTACLE 手册01§4.4 / C01-90)")


REVISIT_KEY = "shops.revisit_when_cash_grew"
REVISIT_FLAG = "shop_left_wanted"


def revisit_cash_bonus(cell: Any, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    """VOD-YY-RT-01 (余余银 BV1npW16tEU5 四层: 同一家秘境行商 1:28:00 → 1:54:12、同一家诡意行商 1:26:45 → 1:55:48; 解说 1:29:20
    「要把这一面商店留住 然后再回来一趟」): a shop left with wanted-but-unaffordable items (policy_shop writes
    flags.shop_left_wanted at the leave) is worth a revisit on the same floor once the cash grew by ≥ min_gain and covers
    the cheapest of them — the shelf and the refresh price stay.  (bonus, why); 0 = not this case."""
    c = pe.pd_get(getattr(ctx, "pd", None), REVISIT_KEY, None)
    if not isinstance(c, dict) or c.get("enabled") is False or cell is None:
        return 0.0, ""
    v = dict(vars or {})
    floor = v.get("floor")
    rec = ((getattr(ctx.state, "flags", None) or {}).get(REVISIT_FLAG) or {}).get(f"{floor}|{T.cell_key(tuple(cell))}")
    if not isinstance(rec, dict):
        return 0.0, ""
    cash = v.get("cash")
    if not isinstance(cash, (int, float)) or isinstance(cash, bool):
        cash = getattr(ctx.state, "ingots", None)
    if not isinstance(cash, (int, float)) or not isinstance(rec.get("cash"), (int, float)):
        return 0.0, ""
    gain = float(cash) - float(rec["cash"])
    # A shop with a confirmed relic for sale can pay off before the generic +30 revisit target.
    for name, needed in (rec.get("relic_return_costs") or {}).items():
        if isinstance(needed, int) and rec["cash"] < needed <= cash:
            return _num(c.get("bonus"), 60.0), (f"上次离店 {rec['cash']:g} 锭；现在 {cash:g} 锭，"
                                               f"够付 {name} 和购物预留（合计 {needed}），可回店买 (VOD-YY-RT-01)")
    if gain < _num(c.get("min_gain"), 30.0) or float(cash) < _num(rec.get("min_price"), 0.0):
        return 0.0, ""
    names = "、".join(str(x) for x in (rec.get("wanted") or [])[:3])
    return _num(c.get("bonus"), 60.0), (f"上次离店 {rec['cash']:g} 锭买不起 {names}，现在 {cash:g} 锭(+{gain:g}) → 回店买"
                                        f"(货架 / 刷新价保留, VOD-YY-RT-01 余余银 1:54:12)")


def rule_max(ctx: T.Ctx, rule_id: str) -> Optional[int]:
    """The `max` of a macro rule (shop_sell: how many copies one rule may sell in one visit); None = no cap."""
    for r in cfg(ctx).get("rules") or []:
        if isinstance(r, dict) and r.get("id") == rule_id:
            m = r.get("max") if r.get("max") is not None else _eff(r, "max", None)
            return int(m) if isinstance(m, (int, float)) and not isinstance(m, bool) else None
    return None


def order_gates(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> list[tuple[set, set, str]]:
    """Executable 'order' rules (user 2026-11-13 「把你学到的那内容全部融入到脚本里面」; _triage G2): an order rule with
    effect {"before": [node keys], "after": [node keys]} means: on this floor a cell of an `after` type is entered only
    after one of the `before` cells (route.MapPlanRequest.gated).  Returns [(after_keys, before_keys, tag)].  Soft: the
    caller drops these gates again when they leave no route to an exit."""
    out = []
    try:
        for r in rules(ctx, floor, vars, ("order",)):
            before = set(_as_list(_eff(r, "before", None) or []))
            after = set(_as_list(_eff(r, "after", None) or []))
            if before and after:
                out.append((after, before, _tag(r)))
    except Exception:                                  # noqa: BLE001 - a macro rule never breaks planning
        return []
    return out


def order_soft_ids(ctx: T.Ctx) -> set:
    """2026-11-15 GUIDE-RECHECK GR-ORDER: ids of the order rules marked effect.soft (overlay 99g).  build_request never
    lets such a rule weaken a cell another rule already gates (OR gates), and re-plans without it when it loses the
    cell it orders (like VOD-XL-TS-01)."""
    out = set()
    for r in cfg(ctx).get("rules") or []:
        if isinstance(r, dict) and r.get("type") == "order" and _eff(r, "soft", False):
            out.add(str(r.get("id")))
    return out


SHOP_MOVE_GAIN = {2: 2, 3: 1, 4: 2, 5: 2}       # [推断] from the 多边 黄店 buy lists (MB2-063..067, MB2-128/129)


def shop_move_gain(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> int:
    """_triage G3: expected extra moves after a 多边 黄店 visit (its movers), when there is cash to buy one (≥8 锭) and
    the plan still wants a mover / leg (an unmet hold or shop_buy for move parts on this floor).  0 otherwise."""
    v = dict(vars or {})
    if not any("多边" in s for s in squad_names(ctx, v)):
        return 0
    gain = SHOP_MOVE_GAIN.get(floor or 0, 0)
    cash = v.get("cash")
    if cash is None:
        cash = getattr(ctx.state, "ingots", None)
    if not gain or cash is None or cash < 8:
        return 0
    try:
        movers = {"加工品-腿", "加工品-远距", "全图飞", "任意门", "标准引擎", "试作外骨骼", "气垫底座", "报废假肢",
                  "报废轮子", "重弹簧", "小八界", "一次性喷气背包", "老妈妈的融雪"}
        want = any(str(spec) in movers for spec, _n, _r in hold_unmet(ctx, floor, v))
        if not want:
            for r in rules(ctx, floor, v, ("shop_buy",)):
                spec = str(r.get("item") or _eff(r, "item", ""))
                mx = int(_num(r.get("max") or _eff(r, "max", 1), 1.0))
                if spec in movers and owned_count(ctx, spec) < mx:
                    want = True
                    break
    except Exception:                                  # noqa: BLE001
        return 0
    return gain if want else 0

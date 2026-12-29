"""bfpilot.policy_ops - start cards, tickets, recruit, promotions, hire, 先行一步, formation, squad pick.

Owner: implementer E.  Contract: DESIGN.md §8.2 / §8.8.  Rules: POLICY.md R-S-*, R-R-*, R-N-01/02, R-SH-30,
R-B-*, H-04, H-07, H-12 and policy_data.json (start, operator_tiers, hope, skill_prefs, special_nodes,
formation_templates, shops.emergency_aid, six_star_tiers_dlc1, cross_class_order, battle_fight_skip).

Two layers:
  * choose_* / forward_step_option: pure choice functions.  Each returns (choice, reason, cites)
    (forward_step_option returns (option, operator, reason, cites), the DESIGN §8.8 signature).
  * decide_*: the engine entry points.  They wrap a choice into a T.Decision (action + reason + cites),
    run the multi-page flows of DESIGN §6 through RunState.pending, and STOP whenever unsure (H-07).

Invariants enforced here (safety.vet re-checks them):
  * H-04: never BATTLE_START.  FORMATION: HANDOVER with no input unless pick mode is effective
    (config.formation_mode == 'pick_squad_and_skills' AND the --formation-picks flag of this invocation,
    which the engine passes as ctx.vars['formation_picks'] = True).  Pick mode only taps members/skills/确认.
  * H-05: no originite, no 提货券: this module never builds such actions; FORBIDDEN / NEEDS_USER actions found
    on the page are never returned.
  * H-12: 维什戴尔 S3 爆裂黎明, 酒神 S2 群体性谵妄, 圣聆初雪 S2 霜涛覆岭, 机械师 S2 协防术式.  Other operators'
    skills are only suggested, never changed.
  * R-N-02: 先行一步 avatars carry no names → STOP naming whom to send, unless the user told us the avatar
    index (`pilot.py state set flags.forward_step_avatar=K`, 1-based).

Policies are pure: no I/O except reads through ctx.pd / ctx.kb (and, only when ctx.pd is None, a read of
policy_data.json).  State changes go through Decision.memo / pending.
"""
from __future__ import annotations

import ast
import copy as _copy
import json
import os
import re
import unicodedata
from functools import lru_cache
from typing import Any, Optional

from bfpilot import policyload as _policyload
from bfpilot import recruit_systems
from bfpilot import types as T
from bfpilot.types import (
    Action, ActKind, Alternative, Decision, DecisionKind, Expect, OperatorEntry, PageKind, Pending, Safety,
)

try:                                     # policy_common is written by E as well (M0.5); optional at import time
    from bfpilot import policy_common as _pc   # type: ignore
except Exception:                        # pragma: no cover - depends on the other file being present
    _pc = None

# ----------------------------------------------------------------------------------------------------------
# constants (fallbacks; policy_data.json is authoritative when it has the key)
# ----------------------------------------------------------------------------------------------------------
H12_FALLBACK = {"维什戴尔": "S3 爆裂黎明", "酒神": "S2 群体性谵妄", "圣聆初雪": "S2 霜涛覆岭", "机械师": "S2 协防术式"}
H12_E2_FALLBACK = {"机械师": "S3 工程学十字星"}   # user 2026-11-13: 机械师精二之后默认三技能
E1_STRONG = ("酒神", "新约能天使", "Mon3tr", "结城理")          # R-R-21: stay E1, wait for 典训
MAIN_CARRIES = ("维什戴尔", "圣聆初雪", "予愿安洁莉娜", "望")   # need E2 to count (R-R-02); 2026-11-12: 洁开 / 望开 main C (手册02 开法表, 伯爵「洁全程强」)
CIV_FS_MECH_KEY = "vod_hx.civ_forward_step_mech"   # user 2026-11-13 「Yes, 机械师 first」 (文明开化 先行一步)
WIN_CIV_FS_OTHER6_ON = True     # WIN-CIV-FS (2026-11-15 winners' adoption): 文明开化 先行一步 also uses the user's ②
FS_KEEP_CARRY_KEY = "special_nodes.forward_step.keep_only_carry"   # overlay 89m, user 2026-11-14 「Yes, keep the carry」
NOT_TO_FORWARD: tuple = ()          # LRG-27 / #29⑤ (user 11-10 22:15): 洁 is sent too (old note 「不送先行一步」 overridden)
# 丶明久 BV1uK4u6LEL1 (多边贸易 塔露拉开, 结局Ⅳ 旧日重燃, 30/30 won; user 2026-11-15 「如果最后赢了，就接纳他们的所有决策」):
#   VOD-MJ-RT-01  F1–2: an affordable 诺威尔 (guide-named 5★ medic) is recruited at once, the ticket is not stored
#                 (22:20 远程协议券 希望 7 → 诺威尔 3, not 维什戴尔 7; `001340000.jpg`)
#   VOD-MJ-RT-02  F4+: with 3–6 hope a formal E1 6★ squad member's (进阶) card is taken — no storing for a new 6★, and
#                 R-R-21 「精一就发力」 does not hold it back (1:45:41 新约能天使(进阶) 3, `006336000.jpg`)
#   GAP-MJ-02     the ④ 4★-promotion fallback returned 宴 with R-R-01's 「不花希望进阶」 text → its own reason
# Old VOD-MJ-RT-01 pending picks still need the account and hope check on resume.
MJ_RT01_OP = "诺威尔"
MJ_RT01_SCOPE_ON = True
MJ_RT01_SCOPE_CITES = ["USER-MB-NORWELL-20261127", "VOD-MJ-RT-01", "R-R-01", "R-R-12"]
MJ_RT02_ON = True
MJ_RT02_MIN_FLOOR = 4
MJ_RT02_HOPE = (3, 6)
MJ_RT02_CITES = ["VOD-MJ-RT-02", "丶明久 BV1uK4u6LEL1 1:45:41"]
MJ_GAP02_ON = True
TIER_SCORE = {"first": 100.0, "second": 70.0, "cond": 60.0, "low": 20.0}
CLASSES =("重装", "特种", "近卫", "狙击", "医疗", "辅助", "先锋", "术师")
DEFAULT_TICKET_ORDER = ("重装", "特种", "近卫", "狙击", "医疗", "辅助", "先锋", "术师")
PROMOTE_COST = {6: 3, 5: 1, 4: 0}                               # hope.prices_n7 (C-06: the page wins)
STRONG_PICK = 48.0       # a card must score this (before the hope tie-break) to be worth hope; else store the ticket
TEMP_PICK = 40.0         # user 2026-11-13: a 0-hope 临时 card always scores (below STRONG_PICK: 强力六星 > 临时)
FORMATION_PICK = "pick_squad_and_skills"

_PD_CACHE: dict[str, Any] = {}


# ----------------------------------------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------------------------------------
def norm(s: Optional[str]) -> str:
    """NFKC, spaces removed (same as parse.norm / policy_common.norm)."""
    if not s:
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s))


@lru_cache(maxsize=1024)
def base_name(s: Optional[str]) -> str:
    """Operator name without '(临时)', '(进阶)', '(医疗)', ' Lv90' etc."""
    s = norm(s)
    s = re.sub(r"Lv\d+$", "", s)
    s = re.sub(r"\([^)]*\)", "", s)
    return s


from bfpilot import jinwu as _JW                    # noqa: E402  user 2026-11-11 20:00 金乌 wins


def same_op(a: Optional[str], b: Optional[str]) -> bool:
    x, y = base_name(a), base_name(b)
    return bool(x) and x == y


def _raw_pd(ctx) -> dict:
    pd = getattr(ctx, "pd", None)
    if pd is not None:
        raw = getattr(pd, "raw", None)
        if isinstance(raw, dict):
            return raw
        if isinstance(pd, dict):
            return pd
    if "raw" not in _PD_CACHE:                # only when no PolicyData was handed in (tests / early integration)
        _PD_CACHE["raw"] = _policyload.load_policy_raw()
    return _PD_CACHE["raw"]


def pdget(ctx, dotted: str, default: Any = None) -> Any:
    pd = getattr(ctx, "pd", None)
    if pd is not None and hasattr(pd, "get") and not isinstance(pd, dict):
        try:
            v = pd.get(dotted, None)
            if v is not None:
                return v
        except Exception:
            pass
    cur: Any = _raw_pd(ctx)
    for part in dotted.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def cite_of(ctx, dotted: str) -> str:
    """Nearest 'cite' string at or above `dotted` in policy_data (policy_common.PolicyData.cite_of if present)."""
    pd = getattr(ctx, "pd", None)
    if pd is not None and hasattr(pd, "cite_of"):
        try:
            c = pd.cite_of(dotted)
            if c:
                return c
        except Exception:
            pass
    parts = dotted.split(".")
    while parts:
        node = pdget(ctx, ".".join(parts))
        if isinstance(node, dict) and isinstance(node.get("cite"), str):
            return node["cite"]
        parts.pop()
    return ""


def _cites(ctx, rules: list[str], *dotted: str) -> list[str]:
    out = list(rules)
    for d in dotted:
        c = cite_of(ctx, d)
        if c and c not in out:
            out.append(c)
    return out


# ---- condition evaluation ----------------------------------------------------------------------------------
class _Missing(Exception):
    pass


def _local_eval(expr: str, vars: dict, funcs: dict) -> tuple[Optional[bool], list[str]]:
    """Safe 3-valued evaluator (fallback when policy_common.eval_cond is unavailable)."""
    missing: list[str] = []

    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in ("True", "False", "None"):
                return {"True": True, "False": False, "None": None}[n.id]
            if n.id not in vars or vars[n.id] is None:
                missing.append(n.id)
                return None
            return vars[n.id]
        if isinstance(n, (ast.List, ast.Tuple)):
            return [ev(e) for e in n.elts]
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            if isinstance(n.op, ast.And):
                if any(v is False or (v is not None and not v) for v in vals):
                    return False
                return None if any(v is None for v in vals) else True
            if any(v is not None and bool(v) for v in vals):
                return True
            return None if any(v is None for v in vals) else False
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            if isinstance(n.op, ast.Not):
                return None if v is None else (not v)
            if isinstance(n.op, ast.USub):
                return None if v is None else -v
            raise ValueError("op")
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if a is None or b is None:
                return None
            ops = {ast.Add: lambda x, y: x + y, ast.Sub: lambda x, y: x - y, ast.Mult: lambda x, y: x * y,
                   ast.Div: lambda x, y: x / y, ast.FloorDiv: lambda x, y: x // y, ast.Mod: lambda x, y: x % y}
            return ops[type(n.op)](a, b)
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            result: Optional[bool] = True
            for op, comp in zip(n.ops, n.comparators):
                right = ev(comp)
                if left is None or right is None:
                    result = None if result is not False else False
                else:
                    ok = {ast.Eq: lambda x, y: x == y, ast.NotEq: lambda x, y: x != y,
                          ast.Lt: lambda x, y: x < y, ast.LtE: lambda x, y: x <= y,
                          ast.Gt: lambda x, y: x > y, ast.GtE: lambda x, y: x >= y,
                          ast.In: lambda x, y: x in y, ast.NotIn: lambda x, y: x not in y}[type(op)](left, right)
                    if not ok:
                        result = False
                left = right
            return result
        if isinstance(n, ast.IfExp):
            # squad profiles use `(0 if sell3_done_here else 8)` (多边贸易 conditional_overrides, CC-MB-05)
            t = ev(n.test)
            if t is None:
                return None
            return ev(n.body) if t else ev(n.orelse)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs and not n.keywords:
            args = [ev(a) for a in n.args]
            if any(a is None for a in args):
                return None
            return funcs[n.func.id](*args)
        raise ValueError(f"unsupported expression node {type(n).__name__}")

    try:
        tree = ast.parse(expr.strip(), mode="eval")
        v = ev(tree)
    except (SyntaxError, ValueError, KeyError, TypeError):
        return None, ["<free_text:" + expr + ">"]
    if v is None:
        return None, missing
    return bool(v), missing


def cond(expr: Optional[str], vars: dict, funcs: Optional[dict] = None) -> tuple[Optional[bool], list[str]]:
    """(value, missing names).  value None = unknown → the caller takes the conservative branch."""
    if expr is None or str(expr).strip() in ("", "default", "else"):
        return True, []
    funcs = funcs or {}
    if _pc is not None and hasattr(_pc, "eval_cond"):
        try:
            r = _pc.eval_cond(expr, vars, funcs)
            if getattr(r, "error", None) in (None, ""):
                return r.value, list(getattr(r, "missing", []) or [])
        except Exception:
            pass
    return _local_eval(expr, vars, funcs)


# ---- squad profiles (USER_SQUAD_RULE 11-10 19:45) ---------------------------------------------------------
# Only the T0 squads (文明开化, 多边贸易 with 鳍) get a dedicated profile; every other squad - and 多边贸易 with only
# 鳃 - uses the 通用 profile.  The overlay loader (CC-01) merges a profile's data into ctx.pd; the helpers below
# only answer "which profile is active" and read profile sections the overlay does not merge (items_relics).
T0_PROFILES = ("文明开化", "多边贸易")
GENERIC_PROFILE = "通用"
_PROFILE_DOCS: dict[str, dict] = {}


def flag_or_var(ctx, name: str) -> Any:
    """state.flags wins over ctx.vars (same precedence as build_vars)."""
    f = (ctx.state.flags or {}).get(name)
    if f is not None:
        return f
    return (getattr(ctx, "vars", None) or {}).get(name)


def lifegame_fin(ctx) -> Optional[bool]:
    """多边贸易 upgraded to 鳍 (or 鳔): the card says 每次进入行商节点时获得1个<枯苔藓球> (CC-MB-01).  None = unknown."""
    v = flag_or_var(ctx, "lifegame_fin")
    if v is not None:
        return bool(v)
    lvl = norm(str(flag_or_var(ctx, "squad_level") or ""))
    if lvl in ("鳍", "鳔"):
        return True
    if lvl == "鳃":
        return False
    return None


def squad_profile(ctx) -> str:
    """'文明开化' | '多边贸易' | '通用' (overlay.activate_if of the three profile files)."""
    sp = (ctx.state.flags or {}).get("squad_profile")
    if isinstance(sp, dict):
        sp = sp.get("squad") or sp.get("squad_key") or sp.get("name")
    if isinstance(sp, str) and sp:
        for p in T0_PROFILES + (GENERIC_PROFILE,):
            if p in sp:
                return p
    sq = norm(ctx.state.squad_name)
    if "文明开化" in sq:
        return "文明开化"
    if "多边贸易" in sq and lifegame_fin(ctx):
        return "多边贸易"
    return GENERIC_PROFILE


def squad_sub_profile(ctx) -> Optional[str]:
    """The squad-specific profile stacked on the family profile (PolicyData.sub_key, e.g. '堡垒战术'), else None.
    Plain policy data (tests, FallbackPD) has none: only a synced PolicyData carries the sub-profile's data."""
    return getattr(getattr(ctx, "pd", None), "sub_key", None)


SQUAD_PLAN_PATH = "squad_recruit_plan"


def squad_plan_entry(ctx, name: str, v: dict, card=None) -> Optional[dict]:
    """The active sub-profile's recruit plan row for `name` (policy_overrides squad_recruit_plan.ops.<name>, merged
    only while that profile is active) when its `if` holds; None otherwise (unknown = not).  Used by score_recruit /
    _score_promotion (user 2026-11-11 18:55 堡垒战术 profile FT-20..FT-24).  The plan never lifts a never-list name
    (R-R-10 黑键 / 异客 …) - only 金乌's recruit_allow does that (JW-RC-01)."""
    plan = pdget(ctx, SQUAD_PLAN_PATH, None)
    if not isinstance(plan, dict):
        return None
    prof = plan.get("profile")
    if prof and norm(str(prof)) not in norm(ctx.state.squad_name):
        return None
    ops = plan.get("ops") or {}
    if not isinstance(ops, dict):
        return None
    ent = next((e for k, e in ops.items() if same_op(name, k) and isinstance(e, dict)), None)
    if ent is None or any(same_op(name, n) for n in never_names(ctx)):
        return None
    if ent.get("if"):
        val, _ = cond(ent["if"], v, cond_funcs(ctx))
        if val is not True:
            return None
    if any(k in ent for k in TJ_NR01_KEYS):
        if not TJ_NR01_ON:
            return None                # VOD-NR-TJ-01 off: rows that need the new keys do not exist (old profile)
        if ent.get("account_min_elite") is not None and not plan_account_ok(name, ent, card):
            return None                # VOD-NR-TJ-01: the account cannot field this operator at that elite
    return ent


# VOD-NR-TJ-01 (幻术杯 x2048x BV1nRWz6GEpy 03:54 / 24:32 / 48:00 / 1:45:25): the 突击战术 second carry is not 塔露拉 —
# 可露希尔 (floor-1 先锋券 5 希望, promoted at the floor-2 险路尽头), 艾丽妮 (近卫 5) and 银灰 (精英突击招募券).  Plan-row keys
# (specs/squad_profile_突击战术.json squad_recruit_plan.ops); with the switch off a row carrying any of them is skipped:
#   account_min_elite  the blackflow.db op_roster elite must be ≥ n (no row = 无记录 → the row does not apply, as R-R-12)
#   lift               ["R-R-10"] → the 一到三层不招六星先锋 gate, ["R-R-02"] → the 存券到能精二 gate do not stop this name
#   direct_only        only a 直升 card (精英突击招募券 / 首招直升) takes the plan row
TJ_NR01_ON = True                # test switch: VOD-NR-TJ-01 突击战术 plan-row keys
TJ_NR01_CITES = ["VOD-NR-TJ-01", "x2048x BV1nRWz6GEpy"]
TJ_NR01_KEYS = ("account_min_elite", "lift", "direct_only")


def plan_account_ok(name: str, ent: dict, card=None) -> bool:
    """VOD-NR-TJ-01: blackflow.db op_roster (read-only) shows the account at elite ≥ ent.account_min_elite.
    GAP-FD-01 (E某人QAQ BV1FdWz6rEMd 04:29 R01, `000264000.jpg`: 先锋券 page, 可露希尔 Lv90): the card itself is live
    evidence — a card level above the rarity's 精一 cap (6★ 80 / 5★ 70 / 4★ 60) can only be an E2 account operator, so it
    satisfies account_min_elite 2 even when the 11-09 op_roster snapshot is older (the user's live runs show 可露希尔 Lv1
    → still blocked)."""
    need = int(ent.get("account_min_elite") or 0)
    try:
        from bfpilot import profiles as _PF
        el = _PF.roster().elite(base_name(name))
    except Exception:                                  # noqa: BLE001 - unknown account = the row does not apply
        el = None
    if el is not None and el >= need:
        return True
    if GAP_FD01_ON and card is not None and need <= 2 and card_shows_e2(card):
        return True
    return False


# GAP-FD-01 (幻术杯 E某人QAQ BV1FdWz6rEMd 04:29, `000264000.jpg`; the offline pilot stored the 先锋券 「希望不够」 while the
# player recruited 可露希尔 for 5): two causes.  (1) With a card selected (左侧详情) the 希望 bar shows the hope AFTER that
# card ('◂3' = 8 − 5) and ark marks every 5-hope card 「希望不足」 — the same at 精英破坏券 5205 → 5208 (11 → 4, 结城理 7).
# When page hope + the selected card's hope == the known hope, the page shows the preview: the known hope is used and
# 「希望不足」 is re-judged (fd01_hope_view; state.py does not store the preview).  (2) The 可露希尔 plan row needs an
# E2 account (account_min_elite 2) and op_roster says 精零 Lv1 — a card level above the 精一 cap is accepted as E2
# evidence (plan_account_ok).  The user's own account still shows 可露希尔 Lv1 (pilot_live logs) → unchanged there.
GAP_FD01_ON = True               # test switch: GAP-FD-01 recruit-page hope preview + card-level account evidence
# GAP-FD-04 (spec: 「联动六星 结城理 / 三角初华 不在抓位表」 — checked: 结城理 IS in operator_tiers 特种 second + T2, and
# 三角初华 is a 5★ (blackflow.db op_chars rarity 5, 辅助) → the user's 5★ rule keeps her out; the spec's R07 / R09 frames
# 5199 / 9327 were page 1 / a 2-hope preview).  On the real 精英破坏券 page 2 the pilot recruits a strong 6★ but
# 新约能天使 ties 结城理; ending IV → 结城理 +1 (his row's IV note).  Unknown names stay safe: no rarity → no score,
# never 放弃 (the user's order stores / takes a 0-hope card).
GAP_FD04_ON = True               # test switch: GAP-FD-04 ending-IV tie-break for 结城理 on the 精英 ticket page
GAP_FD04_IV_PICKS = ("结城理",)
GAP_FD04_IV_BONUS = 1.0
GAP_FD01_CITES = ["GAP-FD-01", "E某人QAQ BV1FdWz6rEMd 04:29"]
E1_LEVEL_CAP = {6: 80, 5: 70, 4: 60, 3: 55}


def card_shows_e2(card) -> bool:
    """GAP-FD-01: the card's level is above its rarity's 精一 cap → an E2 operator of the account.  Rarity = the card's
    own 星级 (ark #34), else op_roster; unknown rarity → False."""
    lv = getattr(card, "level", None)
    r = getattr(card, "rarity", None)
    if not isinstance(r, int):
        try:
            from bfpilot import profiles as _PF
            r = _PF.roster().rarity(base_name(getattr(card, "name", "") or ""))
        except Exception:                              # noqa: BLE001 - unknown rarity: no evidence
            r = None
    cap = E1_LEVEL_CAP.get(r) if isinstance(r, int) else None
    return isinstance(lv, int) and not isinstance(lv, bool) and cap is not None and lv > cap


def recruit_preview_hope(page_hope, known_hope, cards, detail_name) -> Optional[int]:
    """GAP-FD-01: the known hope when the page's hope is the post-selection preview (page + selected card == known),
    else None."""
    if not GAP_FD01_ON or not detail_name or not isinstance(page_hope, int) or not isinstance(known_hope, int):
        return None
    sel = next((c for c in cards or [] if c.name and same_op(base_name(c.name), base_name(detail_name))
                and isinstance(c.hope, int) and c.hope > 0), None)
    if sel is None or page_hope + sel.hope != known_hope:
        return None
    return known_hope


def fd01_hope_view(rp, ctx) -> tuple[Any, str]:
    """GAP-FD-01: (recruit page view, note) — the preview hope replaced by the known hope (see recruit_preview_hope)."""
    st = ctx.state
    if rp is None:
        return rp, ""
    hope = recruit_preview_hope(rp.hope, st.hope, rp.cards, getattr(rp, "detail_name", None))
    if hope is None:
        return rp, ""
    import dataclasses as _dc
    cards = [_dc.replace(c, lacking_hope=isinstance(c.hope, int) and c.hope > hope) for c in rp.cards]
    note = (f"招募页希望 {rp.hope} 是选中「{rp.detail_name}」后的预览（{rp.hope}+卡面希望 = 已知 {hope}）→ 按 {hope} 算，"
            f"「希望不足」重新判断（GAP-FD-01）")
    return _dc.replace(rp, hope=hope, cards=cards), note


def plan_lifts(plan: Optional[dict], rule: str) -> bool:
    """VOD-NR-TJ-01: the active plan row lifts gate `rule` for its operator."""
    return bool(TJ_NR01_ON and isinstance(plan, dict) and rule in (plan.get("lift") or []))


def is_multitrade(ctx) -> bool:
    """Any 多边贸易 level: 鳃 already has 同一行商节点卖 3 件 +8 锭 (only the free moss needs 鳍)."""
    return "多边贸易" in norm(ctx.state.squad_name) or "多边" in norm(ctx.state.squad_name)


def profile_doc(ctx, name: Optional[str] = None) -> dict:
    """The profile json (read-only).  ctx.pd['squad_profiles'][name] when the loader put it there, else the file
    specs/squad_profile_<name>.json next to policy_data.json (cached)."""
    name = name or squad_profile(ctx)
    raw = _raw_pd(ctx)
    held = raw.get("squad_profiles") if isinstance(raw, dict) else None
    if isinstance(held, dict) and isinstance(held.get(name), dict):
        return held[name]
    if name not in _PROFILE_DOCS:
        path = os.path.join(os.path.dirname(T.POLICY_DATA_PATH), "specs", f"squad_profile_{name}.json")
        try:
            with open(path, encoding="utf-8") as f:
                _PROFILE_DOCS[name] = json.load(f)
        except (OSError, ValueError):
            _PROFILE_DOCS[name] = {}
    return _PROFILE_DOCS[name]


def profile_names(ctx, section: str, key: str, name: Optional[str] = None) -> list[str]:
    """Names listed in profile[section][key], qualifiers like '迷藏（板藤来源…）' stripped."""
    sec = profile_doc(ctx, name).get(section) or {}
    out = []
    for x in (sec.get(key) or []) if isinstance(sec, dict) else []:
        if isinstance(x, str):
            out.append(base_name(re.split(r"[（(]", x, maxsplit=1)[0]))
    return [x for x in out if x]


def e2_count(ctx) -> int:
    return sum(1 for e in squad_entries(ctx, include_away=True, include_hired=False) if e.promoted)


def six_star_count(ctx) -> int:
    return sum(1 for e in squad_entries(ctx, include_away=True, include_hired=False)
               if six_star_tier(ctx, base_name(e.name)) or rarity(ctx, base_name(e.name)) == 6)


def power_short(ctx) -> bool:
    """CC-02: no E2 at all / 圆石邦 not handled / user flag.  Empty squad = no E2 = short (conservative: the
    shop then behaves as the default policy)."""
    v = flag_or_var(ctx, "power_short")
    if v is not None:
        return bool(v)
    if (ctx.state.flags or {}).get("utopia_ghost_pending"):
        return True
    return e2_count(ctx) == 0


# ---- run-state views ------------------------------------------------------------------------------------
def squad_entries(ctx, include_away: bool = False, include_hired: bool = True) -> list[OperatorEntry]:
    out = []
    for e in (ctx.state.squad or []):
        if e.away and not include_away:
            continue
        if e.hired and not include_hired:
            continue
        out.append(e)
    return out


def _temporary(e) -> bool:
    """An 应急 / support temporary operator is not a member (user 2026-11-13 「临时的不算正式招募」); a (临时) recruit is."""
    return bool(getattr(e, "hired", False)) or (getattr(e, "source", "") or "") in ("support_temp", "emergency")


def find_member(ctx, name: str) -> Optional[OperatorEntry]:
    for e in ctx.state.squad or []:
        if same_op(e.name, name) and not e.hired and not _temporary(e):
            return e
    return None


def in_squad(ctx, name: str, include_hired: bool = False) -> bool:
    return any(same_op(e.name, name) and (include_hired or (not e.hired and not _temporary(e)))
               for e in ctx.state.squad or [])


def _run_e2(e) -> bool:
    # OperatorEntry.level comes from the in-run formation, not the recruitment/account card.
    return bool(e and (e.promoted or (e.level is not None and 80 < e.level <= 90)))


def is_e2(ctx, name: str) -> bool:
    return _run_e2(find_member(ctx, name))


def six_star_tier(ctx, name: str) -> Optional[str]:
    tiers = pdget(ctx, "six_star_tiers_dlc1", {}) or {}
    for t in ("T0", "T1", "T2", "T3", "T4"):
        if any(same_op(n, name) for n in tiers.get(t, [])):
            return t
    return None


def rarity(ctx, name: str) -> Optional[int]:
    """6 when the name is in six_star_tiers_dlc1, else kb.op (column 'rarity' if any), else the operator_tiers entry's
    'rarity', else policy_data hope.rarity_overrides, else blackflow.db op_chars (read-only, LRG #17 / REC-1);
    None when nothing knows the name."""
    if six_star_tier(ctx, name):
        return 6
    row = _kb_op(ctx, name)
    if row and row.get("rarity") is not None:      # v_owned_ops.rarity = star count (6 = 6★)
        m = re.search(r"\d", str(row["rarity"]))
        if m:
            return int(m.group(0))
    _, ent = tier_entry(ctx, name)
    if ent and isinstance(ent.get("rarity"), int):
        return int(ent["rarity"])
    ov = pdget(ctx, "hope.rarity_overrides", {}) or {}
    for k, r in (ov.items() if isinstance(ov, dict) else []):
        if same_op(k, name) and isinstance(r, int):
            return r
    return db_rarity(name)


_DB_RARITY: dict = {}


def db_rarity(name: str) -> Optional[int]:
    """Star count from blackflow.db op_chars (kind 'char': 阿米娅 / 异客 also have 'trap' rows), cached; None when
    the DB or the name is missing."""
    n = base_name(name)
    if not n:
        return None
    if n in _DB_RARITY:
        return _DB_RARITY[n]
    r = None
    try:
        import sqlite3
        con = sqlite3.connect(T.DB_URI, uri=True)
        try:
            row = con.execute("SELECT max(rarity) FROM op_chars WHERE name=? AND kind='char' "
                              "AND profession_cn!='装置'", (n,)).fetchone()
        finally:
            con.close()
        r = int(row[0]) if row and row[0] is not None else None
    except Exception:
        r = None
    _DB_RARITY[n] = r
    return r


def recommended(ctx, name: str) -> bool:
    """LRG #21: named as a pick by the tables: a T0/T1 6★, an operator_tiers entry (first / second / low, or cond
    with a machine 'if' — score_recruit evaluates it), or hope.useful_5star."""
    if six_star_tier(ctx, name) in ("T0", "T1"):
        return True
    _, ent = tier_entry(ctx, name)
    if ent is not None:
        return not (ent.get("tier") == "cond" and not ent.get("if"))
    return useful_5star(ctx, name)


def useful_5star(ctx, name: str) -> bool:
    return any(same_op(name, x) for x in (pdget(ctx, "hope.useful_5star", []) or []) if isinstance(x, str))


def rank_as_6star(ctx, name: str) -> bool:
    _, ent = tier_entry(ctx, name)
    return bool(ent and ent.get("rank_as_6star"))


def _kb_op(ctx, name: str) -> Optional[dict]:
    kb = getattr(ctx, "kb", None)
    if kb is None or not hasattr(kb, "op"):
        return None
    try:
        row = kb.op(base_name(name))
        return dict(row) if row else None
    except Exception:
        return None


def tier_entry(ctx, name: str) -> tuple[Optional[str], Optional[dict]]:
    """(class, operator_tiers entry) for an operator name."""
    from bfpilot.recruit_systems import FIRST_CASTER
    if same_op(base_name(name), FIRST_CASTER):
        return "术师", {"op": FIRST_CASTER, "tier": "first"}
    tiers = pdget(ctx, "operator_tiers", {}) or {}
    for cls in CLASSES:
        for ent in tiers.get(cls, []) or []:
            if isinstance(ent, dict) and same_op(ent.get("op"), name):
                return cls, ent
    return None, None


def class_of(ctx, name: str) -> Optional[str]:
    cls, _ = tier_entry(ctx, name)
    if cls:
        return cls
    row = _kb_op(ctx, name)
    if row:
        for k in ("profession_cn", "profession", "class"):
            if row.get(k) in CLASSES:
                return row[k]
    return None


def never_names(ctx) -> set[str]:
    out = set()
    for s in pdget(ctx, "operator_tiers.never", []) or []:
        if s.startswith("精一") or s.startswith("六星"):
            continue                     # handled in code (main-carry E2 rule / 6★ vanguard rule)
        out.add(base_name(s))
    return out


def main_carry(ctx, v: Optional[dict] = None) -> str:
    v = v if v is not None else {}
    mc = v.get("main_c") or ctx.state.flags.get("main_c")
    if mc:
        return str(mc)
    for n in MAIN_CARRIES:
        if in_squad(ctx, n):
            return n
    return "维什戴尔"


# GAP-NR-01 (幻术杯 x2048x BV1nRWz6GEpy 56:36 / 1:48:39 / 2:42:30, 突击战术 赤刃明霄陈 结局Ⅳ 116 藏): policy_events._e2_carry
# only knew MAIN_CARRIES (+ 机械师 for 文明开化), so an E2 赤刃明霄陈 (the 突击战术 sub-profile's vars.main_c) was 「没有精二主C」
# → portal_default / event_battle_default false → 突击战术 never entered 溯源 and skipped event battles by default, while
# build_vars (T0/T1 rule, run 22 F3) said True.  One definition for every caller now (build_vars' has_e2_carry,
# policy_events._e2_carry → rule_vars / portal_default / event_battle_default / vod_mg_vars, policy_nodes.map_vars):
# a FORMAL member (not hired / 应急 / support_temp / (临时)) at in-run E2 (promoted True; None = not) that is a 6★ named
# as a carry by MAIN_CARRIES, by the squad profile / flags main_c (policy_ops.main_carry), or by the operator tables
# (six_star_tiers_dlc1 T0 / T1).  机械师 counts only for 文明开化 (CC-02) or when main_c names him.
E2_CARRY_WIDE_ON = True          # test switch: GAP-NR-01 shared E2-carry check (False = the two old checks)
# GAP-FD-05 (E某人QAQ BV1FdWz6rEMd: 突击战术 机械师开, 机械师 E2 on F1 07:07, 赤刃明霄陈 only E2 on F3 42:11; 40/40 won):
# the 突击战术 sub-profile's main C stays 赤刃明霄陈 (vars.main_c), but while she is not an E2 member the formal E2
# 机械师 is the run's E2 carry (portal / event-battle defaults, F3 boss gate) — before, a 机械师 start counted
# 「没有精二主C」 until 赤刃明霄陈 was E2.  Other squads keep CC-02 (机械师 only for 文明开化 or when main_c names him).
GAP_FD05_ON = True               # test switch: GAP-FD-05 突击战术 机械师开 interim E2 carry
GAP_FD05_SQUAD = "突击战术"
E2_CARRY_TIERS = ("T0", "T1")
E2_CARRY_CITES = ["GAP-NR-01", "VOD-NR-CAVE-01", "x2048x BV1nRWz6GEpy 56:36", "R-F-23", "CC-02"]


def _carry_formal(e) -> bool:
    """GAP-NR-01: temporary (临时 / support_temp / 应急) and hired operators never count as an E2 carry."""
    return not getattr(e, "hired", False) and not _temporary(e) and not getattr(e, "temp", False)


def _carry_names(ctx, v, *, promoted, available_only=False) -> list[str]:
    """Apply the same operator and squad rules to Boss-ready carries and potential promotions."""
    prof = squad_profile(ctx)
    mc = main_carry(ctx, v if v is not None else (ctx.vars or {}))
    out: list[str] = []
    for e in ctx.state.squad or []:
        if _run_e2(e) != promoted or not _carry_formal(e) or (available_only and e.away):
            continue
        n = base_name(e.name)
        if same_op(n, "机械师"):
            ok = prof == "文明开化" or same_op(n, mc)                  # CC-02
            if not ok and GAP_FD05_ON and GAP_FD05_SQUAD in norm(ctx.state.squad_name or "") \
                    and not any(same_op(base_name(x.name), mc) and x.promoted and _carry_formal(x)
                                for x in ctx.state.squad or []):
                ok = True              # GAP-FD-05: 突击战术 机械师开 — the E2 机械师 carries until the main C is E2
        else:
            ok = any(same_op(n, x) for x in MAIN_CARRIES) or (same_op(n, mc) and _is_six_star(ctx, n)) \
                or six_star_tier(ctx, n) in E2_CARRY_TIERS
        if ok and n not in out:
            out.append(n)
    return out


def e2_carries(ctx, v: Optional[dict] = None) -> list[str]:
    return _carry_names(ctx, v, promoted=True)


def promotion_carries(ctx, v: Optional[dict] = None) -> list[str]:
    return _carry_names(ctx, v, promoted=False, available_only=True)


def boss_power_gap(ctx, v: Optional[dict] = None) -> bool:
    """The F3 Boss needs a formal, present E2 carry. A recruited E2 support does not fill this slot."""
    facts = v if v is not None else ctx.vars or {}
    floor = facts.get("floor") or ctx.state.floor
    if floor not in (1, 2, 3):
        return False
    if not ctx.state.squad and facts.get("has_e2_carry") is not None:
        return not facts["has_e2_carry"]
    return not _carry_names(ctx, facts, promoted=True, available_only=True)


def has_e2_carry(ctx, v: Optional[dict] = None) -> bool:
    return bool(e2_carries(ctx, v))


def ticket_class(ticket_name: str) -> Optional[str]:
    t = norm(ticket_name)
    for c in CLASSES:
        if t.startswith(c):
            return c
    return None


def squad_key(ctx, table: dict) -> Optional[str]:
    """Key of `table` matching state.squad_name ('远程战术分队' → '远程战术')."""
    sq = norm(ctx.state.squad_name)
    if not sq:
        return None
    for k in table:
        if k and norm(k) in sq:
            return k
    return None


def pick_mode(ctx) -> bool:
    """H-04 / C-01: config says pick mode AND the --formation-picks flag of this invocation."""
    cfg_ok = getattr(ctx.config, "formation_mode", "handover_only") == FORMATION_PICK
    vs = ctx.vars or {}
    flag = vs.get("_formation_picks") is True or vs.get("formation_picks") is True   # engine.make_ctx sets the first
    return cfg_ok and flag


def _difficulty_of(st) -> Optional[int]:
    """st.difficulty, else the opening flags (run 13, 2026-11-11: N10 picked by hand → only flags._opening_difficulty
    was set, so 「difficulty>=10 → 洁开」 never fired and 多边 opened 望开)."""
    if st.difficulty is not None:
        return st.difficulty
    fl = st.flags or {}
    for k in ("_opening_difficulty", "difficulty_target"):
        try:
            if fl.get(k) is not None:
                return int(fl[k])
        except (TypeError, ValueError):
            pass
    return None


def build_vars(ctx, page=None) -> dict:
    """Variables for policy_data conditions: computed from state < ctx.vars (derive_vars) < state.flags."""
    st = ctx.state
    v: dict[str, Any] = {
        "floor": st.floor, "difficulty": _difficulty_of(st), "life": None if st.life_stale else st.life,
        "life_max": st.life_max, "shield": st.shield, "cash": st.ingots, "hope": st.hope, "ap": st.ap,
        "target_ending": st.target_ending or "I", "squad": st.squad_name, "command_level": st.command_level,
        "relic_count": len(st.relics or []),
    }
    _rc = (st.flags or {}).get("relic_count_hud")         # 2026-11-11 wiring LRG #38: the game's own count wins
    if isinstance(_rc, int) and not isinstance(_rc, bool):
        v["relic_count"] = _rc         # audit 2026-11-14 #2: st.relics now holds names; the COUNT is the HUD's
    hud = getattr(page, "hud", None) if page is not None else None
    if hud is not None:
        if hud.hope is not None:
            v["hope"] = hud.hope
        if hud.ingots is not None:
            v["cash"] = hud.ingots
        if hud.floor is not None:
            v["floor"] = hud.floor
    if st.box_cap is not None and st.box_count is not None:
        v["box_free"] = st.box_cap - st.box_count
    mc = main_carry(ctx, ctx.vars or {})
    v["main_c"] = mc
    v["main_c_e2"] = is_e2(ctx, mc)
    v["mech_in_team"] = in_squad(ctx, "机械师")
    v["mech_e2"] = is_e2(ctx, "机械师")
    prof = squad_profile(ctx)
    carries = MAIN_CARRIES + (("机械师",) if prof == "文明开化" else ())     # CC-02: 文明开化 carries on 机械师
    # run 22 F3: a T0/T1 6★ at 精二 (赤刃明霄陈 from 险路尽头) also carries the floor-3 boss gate (R-F-23)
    if E2_CARRY_WIDE_ON:
        v["has_e2_carry"] = has_e2_carry(ctx, ctx.vars or {})     # GAP-NR-01: the one shared definition
    else:
        v["has_e2_carry"] = any(is_e2(ctx, n) for n in carries) or any(
            e.promoted and not same_op(e.name, "机械师") and six_star_tier(ctx, base_name(e.name)) in ("T0", "T1")
            for e in st.squad or [])                     # 机械师 counts only for 文明开化 (CC-02, above)
    v["has_beacon"] = any("怦然信标" in r for r in st.relics or [])
    v["has_e1_6star"] = best_e1_six_star(ctx) is not None
    v["has_e1_useful_5star"] = v["has_forward_worthy_5star"] = None         # filled lazily below (needs v)
    v["squad_profile"] = prof
    v["e2_count"] = e2_count(ctx)
    v["six_star_count"] = six_star_count(ctx)
    v["power_short"] = power_short(ctx)
    v["lifegame_fin"] = lifegame_fin(ctx)
    v.update(cross_area_vars(ctx, v))
    for k, val in (ctx.vars or {}).items():
        if val is not None:
            v[k] = val
    for k, val in (st.flags or {}).items():
        if val is not None:
            v[k] = val
    return v


def _holds_named(ctx, name: str) -> bool:
    n = norm(name)
    return bool(n) and (any(n in norm(r) for r in ctx.state.relics or [])
                        or any(n in norm(p.name) for p in ctx.state.parts or []))


def cross_area_vars(ctx, v: dict) -> dict:
    """Knowledge integration 2026-11-11 (cross-area X11 / X11b / X1b / X13 / EV-f): variables the overlays name but no
    module derived.  ctx.vars and state.flags still win (build_vars copies them over afterwards)."""
    st = ctx.state
    out: dict[str, Any] = {}
    sets = pdget(ctx, "relic_sets", {}) or {}
    named = [x for x in (sets.get("skill_or_element_relics") or []) if x and x != "元素藏"]
    out["skill_or_element_relics"] = any(_holds_named(ctx, x) for x in named)
    out["silver_relics"] = any(_holds_named(ctx, x) for x in sets.get("silver_relics") or [])
    out["corn_count"] = sum(1 for r in st.relics or [] if "回声玉米" in norm(r)) + \
        sum(1 for p in st.parts or [] if "回声玉米" in norm(p.name))
    out["fire_rain_system"] = in_squad(ctx, "塔露拉") and in_squad(ctx, "诺威尔")
    out["manual_skill_carry"] = same_op(v.get("main_c"), "塔露拉")
    hope = v.get("hope")
    out["hope_surplus"] = None if hope is None else hope >= 12
    try:
        from bfpilot import policy_events as _pe       # lazy: policy_events imports helpers from here
        anti = bool(_pe.anti_stealth_from_squad(st, ctx.pd))
    except Exception:                                  # noqa: BLE001 - a broken table never stops a step
        anti = None
    if anti is not None:
        out["anti_stealth"] = anti      # need_anti_stealth stays a user flag (lacking ≠ needing; 伊内丝 cond)
    return out


def cond_funcs(ctx) -> dict:
    relics = set(norm(r) for r in ctx.state.relics or [])
    parts = set(norm(p.name) for p in ctx.state.parts or [])

    def holds(x):
        x = norm(x)
        return any(x in r for r in relics) or any(x in p for p in parts)

    return {
        "has": lambda n: in_squad(ctx, n, include_hired=False),
        "has_e2": lambda n: is_e2(ctx, n),
        "holds": holds,
        "holds_any": lambda xs: any(holds(x) for x in xs),
        # v10 UT-12: the battle being prepared is known to be outside the 实托邦 range → its effects do not apply
        "utopia": lambda x: bool(ctx.state.flags.get("utopia_" + norm(x)))
        and ctx.state.flags.get("battle_in_utopia_range") is not False,
    }


# ---- actions / decisions -----------------------------------------------------------------------------------
def _xy_eq(a, b) -> bool:
    return a is not None and b is not None and tuple(a) == tuple(b)


def find_action(page, kind: ActKind, target: Optional[str] = None, xy=None) -> Optional[Action]:
    """A typed action of THIS page by kind + (normalized target | xy).  Never FORBIDDEN / NEEDS_USER ones."""
    cands = [a for a in (page.actions or []) if a.kind == kind]
    if target is not None:
        t = norm(target)
        exact = [a for a in cands if norm(a.target) == t or same_op(a.target, target)]
        if xy is not None:
            exact = [a for a in exact if a.xy is None or _xy_eq(a.xy, xy)] or exact
        cands = exact
    elif xy is not None:
        cands = [a for a in cands if _xy_eq(a.xy, xy)]
    cands = [a for a in cands if a.safety in (Safety.OK, Safety.COSTLY)]
    return cands[0] if cands else None


def build_tap(kind: ActKind, label: str, target: str, xy, settle: str = "ready 3",
              guards: Optional[list[str]] = None, cost: Optional[dict] = None, rule: str = "",
              meta: Optional[dict] = None) -> Action:
    """Build an action from a payload coordinate of THIS page (or FIXED_TAPS)."""
    x, y = int(xy[0]), int(xy[1])
    cost = dict(cost or {})
    return Action(kind=kind, label=label, target=target, xy=(x, y),
                  script=f"tap {x},{y}; {settle}" if settle else f"tap {x},{y}",
                  guards=list(guards or []), cost=cost, safety=Safety.COSTLY if cost else Safety.OK,
                  rule=rule, meta=dict(meta or {}))


def build_swipe(name: str, label: str) -> Action:
    (x1, y1), (x2, y2), verb = T.SWIPES[name]
    return Action(kind=ActKind.SCROLL, label=label, target=name, xy=None,
                  script=f"{verb} {x1},{y1} {x2},{y2}; ready 2", safety=Safety.OK, meta={"swipe": name})


def pick_or_build(page, kind: ActKind, target: str, xy, label: str, **kw) -> Optional[Action]:
    a = find_action(page, kind, target=target, xy=xy)
    if a is None and xy is not None:
        a = find_action(page, kind, xy=xy)
    if a is not None:
        if kw.get("cost") and not a.cost:
            a = Action(**{**a.__dict__, "cost": dict(kw["cost"]), "safety": Safety.COSTLY})
        return a
    if xy is None:
        return None
    return build_tap(kind, label, target, xy, **kw)


def act(action: Action, reason: str, cites: list[str], **kw) -> Decision:
    return Decision(kind=DecisionKind.ACT, action=action, reason=reason, cites=list(cites), **kw)


def stop(question: str, reason: str, cites: list[str], **kw) -> Decision:
    return Decision(kind=DecisionKind.STOP, question=question, reason=reason, cites=list(cites), **kw)


def pending_of(ctx, kind: str) -> Optional[Pending]:
    p = ctx.state.pending
    return p if p is not None and p.kind == kind else None


def _squad_with(ctx, entry: OperatorEntry) -> list[dict]:
    """state.squad + entry (replacing a same-name non-hired entry; hired ops always appended), as JSON dicts:
    state.apply sets the 'squad' memo through T.from_jsonable(list[OperatorEntry], …)."""
    out = []
    replaced = False
    for e in ctx.state.squad or []:
        if not entry.hired and not e.hired and same_op(e.name, entry.name):
            out.append(entry)
            replaced = True
        else:
            out.append(e)
    if not replaced:
        out.append(entry)
    return T.to_jsonable(out)


def _squad_update(ctx, name: str, **changes) -> list[dict]:
    out = []
    for e in ctx.state.squad or []:
        if same_op(e.name, name) and not e.hired:
            e = OperatorEntry(**{**e.__dict__, **changes})
        out.append(e)
    return T.to_jsonable(out)


# ==========================================================================================================
# 1. start cards: 分队 / 支援 / 招募组合 (R-S-03..12)
# ==========================================================================================================
def _match_card(options, wanted: str):
    w = norm(wanted)
    if not w:
        return None
    exact = [o for o in options if norm(o.name) == w]
    if exact:
        return exact[0]
    sub = [o for o in options if w in norm(o.name) or norm(o.name) in w]
    return sub[0] if len(sub) == 1 else None


def _never_card(name: str, nevers: list[str]) -> bool:
    n = norm(name)
    for s in nevers:
        b = base_name(s)
        if b and (b in n):
            return True
    return False


def choose_card(cards, ctx) -> tuple[Optional[str], str, list[str]]:
    """(card name | None, reason, cites) for a CardsPage (step 选择分队 / 选择支援 / 选择招募组合)."""
    step = norm(cards.step)
    v = build_vars(ctx)
    ending = v.get("target_ending") or "I"
    names = [o.name for o in cards.options]
    if "分队" in step:
        prefs = (pdget(ctx, "start.squad_by_ending", {}) or {}).get(ending, [])
        nevers = list(pdget(ctx, "start.squad_never", []) or []) + ["指挥"]
        rule = {"I": "R-S-03", "II": "R-S-04", "III": "R-S-04", "IV": "R-S-05"}.get(ending, "R-S-03")
        for p in prefs:
            o = _match_card(cards.options, p)
            if o is not None and not _never_card(o.name, nevers):
                return o.name, f"结局{ending}的分队首选顺序 {prefs}，页面上有 {o.name}", _cites(ctx, [rule, "R-S-06"], "start")
        return None, f"页面分队 {names} 里没有结局{ending}的首选 {prefs}（不选 {nevers}）", _cites(ctx, [rule, "R-S-06", "H-07"], "start")
    if "支援" in step:
        rank = list(pdget(ctx, "start.support_rank", []) or [])
        for var in pdget(ctx, "start.support_rank_variants", []) or []:     # X7: a variant whose if holds wins
            if isinstance(var, dict) and isinstance(var.get("rank"), list) and var.get("rank"):
                val, _ = cond(var.get("if"), v, cond_funcs(ctx))
                if val is True:                                            # unknown vars → default rank
                    rank = list(var["rank"])
                    break
        nevers = list(pdget(ctx, "start.support_never", []) or [])
        prefer, extra_never = None, []
        for ex in pdget(ctx, "start.support_exceptions", []) or []:
            val, _ = cond(ex.get("if"), v, cond_funcs(ctx))
            if val:
                if ex.get("prefer"):
                    prefer = prefer or ex["prefer"]
                if ex.get("never"):
                    extra_never.append(ex["never"])
        order = ([prefer] if prefer else []) + [r for r in rank if r != prefer]
        for p in order:
            o = _match_card(cards.options, p)
            if o is not None and not _never_card(o.name, nevers + extra_never):
                if (o.name == "林间代步" and not prefer and ending == "I" and squad_profile(ctx) == "文明开化"
                        and isinstance(v.get("difficulty"), int) and 0 <= v["difficulty"] < 16):
                    from bfpilot import macroplan
                    reward = next((card for card in cards.options if card.name == "未编号物"), None)
                    if (macroplan.collect_cfg(ctx) and reward and not _never_card(reward.name, nevers + extra_never)
                            and norm(reward.desc) == norm("获得1件普通收藏品")):
                        return reward.name, "文明开化收集路线：未编号物免费给一件普通收藏品；林间代步给加工品", ["R-S-08", "BV1ybWQ6mE2d 0:03"]
                why = f"支援排序 {order}，页面上有 {o.name}" + (f"（例外: 优先 {prefer}）" if prefer else "")
                return o.name, why, _cites(ctx, ["R-S-08", "R-S-09", "R-S-10"], "start")
        return None, f"支援 {names} 都不在排序表 {rank} 里或在不选名单 {nevers}", _cites(ctx, ["R-S-08", "H-07"], "start")
    if "招募组合" in step or "组合" in step:
        table = pdget(ctx, "start.recruit_combo_by_squad", {}) or {}
        k = squad_key(ctx, table)
        want = table.get(k) if k else table.get("default_non_class")
        o = _match_card(cards.options, want or "")
        if o is not None:
            return o.name, f"分队 {ctx.state.squad_name or '?'} → 招募组合「{want}」", _cites(ctx, ["R-S-11", "R-S-12"], "start")
        return None, f"想要的招募组合「{want}」不在页面 {names} 里", _cites(ctx, ["R-S-11", "R-S-12", "H-07"], "start")
    return None, f"不认识的选卡步骤「{cards.step}」", ["H-07"]


def decide_cards(page, ctx) -> Decision:
    cards = page.payload
    name, reason, cites = choose_card(cards, ctx)
    step = norm(cards.step)
    if name is None:
        if cards.more_right and not pending_of(ctx, "card"):
            return act(build_swipe("cards_left", "卡片左滑看右侧"), reason + "；右侧还有卡片，先左滑再看", cites,
                       pending=Pending("card", "", {"scrolled": True}, ttl=2))
        return stop(f"选卡页（{cards.step}）: {reason}。可选: {[o.name for o in cards.options]}，选哪个？",
                    reason, cites)
    memo_key = "squad_name" if "分队" in step else "support_name" if "支援" in step else "recruit_combo"
    if cards.selected and norm(cards.selected) == norm(name):
        a = find_action(page, ActKind.CARD_CONFIRM)
        if a is None and cards.confirm_xy is not None:
            a = build_tap(ActKind.CARD_CONFIRM, f"确认 {name}", name, cards.confirm_xy, "ready 5")
        if a is None:
            a = Action(kind=ActKind.CARD_CONFIRM, label=f"确认 {name}", target=name, script="tap @肉鸽确认; ready 5")
        return act(a, reason + "；已选中，点确认", cites, clear_pending=True, memo={memo_key: name},
                   expect=Expect(gone=[name]))
    if cards.selected and pending_of(ctx, "card") and norm(pending_of(ctx, "card").target) == norm(name):
        return stop(f"点了 {name} 但页面显示选中的是 {cards.selected}", "选卡结果和意图不一致", cites + ["H-07"])
    o = _match_card(cards.options, name)
    a = pick_or_build(page, ActKind.CHOOSE_CARD, o.name, o.xy, f"选卡 {o.name}", settle="ready 3",
                      guards=[o.name[:8]])
    alts = [Alternative(label=x.name, why_not="排序更靠后或不选") for x in cards.options if x.name != o.name]
    return act(a, reason, cites, pending=Pending("card", o.name, {"step": cards.step}, ttl=2), alternatives=alts,
               expect=Expect(kinds=[PageKind.CARDS]))


# ==========================================================================================================
# 2. initial tickets (R-S-11..13)
# ==========================================================================================================
def ticket_order(ctx) -> list[str]:
    """Class order for the opening tickets: the squad's opening trio first (core first, R-S-13)."""
    trio = pdget(ctx, "start.opening_trio", {}) or {}
    k = squad_key(ctx, trio)
    order: list[str] = []
    if k:
        for ent in trio.get(k, []):
            for c in str(ent.get("ticket", "")).split("|"):
                if c in CLASSES and c not in order:
                    order.append(c)
    for c in DEFAULT_TICKET_ORDER:
        if c not in order:
            order.append(c)
    return order


def choose_ticket(tickets: list, ctx) -> tuple[Optional[Any], str, list[str]]:
    usable = [t for t in tickets if not t.used and t.xy is not None]
    if not usable:
        return None, "没有能用的招募券", ["H-07"]
    order = ticket_order(ctx)

    def key(t):
        c = ticket_class(t.name)
        return order.index(c) if c in order else len(order)
    best = sorted(usable, key=key)[0]
    return best, f"开局先点核心: 职业顺序 {order[:4]}… → {best.name}", _cites(ctx, ["R-S-13", "R-S-11"], "start")


def decide_tickets(page, ctx) -> Decision:
    tp = page.payload
    t, reason, cites = choose_ticket(tp.tickets, ctx)
    if t is None:
        return stop("招募券页没有可用的券（都已用完？）", reason, cites)
    a = pick_or_build(page, ActKind.USE_TICKET, t.name, t.xy, f"用 {t.name}", settle="ready 5")
    return act(a, reason, cites,
               pending=Pending("recruit", "", {"ticket": t.name, "cls": ticket_class(t.name), "initial": True}, ttl=3),
               expect=Expect(kinds=[PageKind.RECRUIT, PageKind.SQUAD_PICK]))


# ==========================================================================================================
# 3. recruit + promotions + save-ticket (R-R-01..22)
# ==========================================================================================================
def _is_initial(ctx) -> bool:
    p = ctx.state.pending
    if p is not None and p.kind == "recruit" and p.data.get("initial"):
        return True
    return norm(ctx.state.step_title) == "初始招募" and ctx.state.floor is None


def _class_discount(ctx, cls: Optional[str]) -> bool:
    sq = norm(ctx.state.squad_name)
    return ("远程" in sq and cls in ("狙击", "医疗")) or ("堡垒" in sq and cls in ("重装", "辅助")) or \
           ("破坏" in sq and cls in ("术师", "特种")) or ("突击" in sq and cls in ("先锋", "近卫"))   # X3


# VOD-FD-MECH-01 (E某人QAQ BV1FdWz6rEMd 07:07 `000427000.jpg` 「进阶 机械师 1」; the same 「机械师(进阶) 希望1」 card in
# 青云 / 绵阳怪兽 / living小唯 / x2048x / pharmarcist / 余余银 frames): the 机械师's promotion costs 1 hope, not the 6★ 3.
# The VOD-ZS-SH-01 shop rule (policy_shop.promote_ticket_target: floors 1–2, ≤4 锭 class ticket, formal non-E2 6★,
# 机械师 first) checks `hope ≥ promote_cost` → it now buys the 重装招募券 at hope 1–2 too.
WIN_FD_MECH_ON = True            # test switch: VOD-FD-MECH-01 机械师 promotion cost 1
MECH_PROMOTE_COST = 1


def promote_cost(ctx, name: str) -> int:
    if WIN_FD_MECH_ON and same_op(base_name(name or ""), "机械师"):
        return MECH_PROMOTE_COST
    r = rarity(ctx, name) or (6 if name in MAIN_CARRIES or six_star_tier(ctx, name) else 5)
    c = PROMOTE_COST.get(r, 1)
    return c


def _infer_class(ctx, cards) -> Optional[str]:
    p = ctx.state.pending
    if p is not None and p.kind == "recruit" and p.data.get("cls"):
        return p.data["cls"]
    votes: dict[str, int] = {}
    for c in cards:
        if c.random_direct or c.promoted:
            continue
        k = class_of(ctx, c.name)
        if k:
            votes[k] = votes.get(k, 0) + 1
    if not votes:
        return None
    best = max(votes.items(), key=lambda kv: kv[1])
    return best[0] if best[1] >= 1 and list(votes.values()).count(best[1]) == 1 else None


def is_promotion_card(ctx, card, initial: bool) -> bool:
    """A '(进阶)' card is the game's upgrade of a member already in the run (the card's label is 进阶, not 招募).
    The pilot's squad list can miss that member (the user recruited by hand while the pilot was stopped, run 7 #17;
    a resumed run): mid-run the card still counts as a promotion (LIVE_RUN_GAPS #15 「(进阶) 希望0 优先进阶」).
    The opening recruit keeps the old reading (squad empty, '(进阶)' = 直升); a name the pilot knows only as a hired
    (应急助力) operator is not treated as a member (hired operators leave after one battle)."""
    if not card.promoted:
        return False
    if in_squad(ctx, card.name):
        return True
    return not initial and not in_squad(ctx, card.name, include_hired=True)


GAP_JN03_ON = True       # GAP-JN-03 (2026-11-15): strong low-star (古米) on the current page before paging right
GAP_JN02_ON = True       # GAP-JN-02 (2026-11-15): a 6★ member's affordable (进阶) is a real pick (精二永远六星优先)


def _strong_low_pick(rp, ranked, ctx, promo) -> Optional[Any]:
    """①b: the first hope.user_strong_low card (古米) on this page that can be recruited now, else None."""
    strong_low = list(pdget(ctx, "hope.user_strong_low", None) or ["古米"])
    hope_now = rp.hope if rp.hope is not None else ctx.state.hope
    sl = [r for r in ranked if any(same_op(r[0].name, n) for n in strong_low) and not promo(r)
          and not getattr(r[0], "temp", False) and not in_squad(ctx, base_name(r[0].name)) and not r[0].lacking_hope
          and (hope_now is None or (r[0].hope or 0) <= hope_now)]
    return sl[0][0] if sl else None


def score_promotion(card, ctx, v: dict) -> tuple[Optional[float], str, list[str]]:
    """Value of promoting an operator already in the squad (a '(进阶)' card).  None = do not.
    LRG #15: a 0-hope promotion is a free E2 and ranks above storing the ticket (also for E1_STRONG names: R-R-21
    is about spending hope; this costs none)."""
    s, why, cites = _score_promotion(card, ctx, v)
    zs = _zs_promote_ticket(card, ctx, v)
    if zs is not None and (s is None or s < zs[0]):
        s, why, cites = zs                                  # VOD-ZS-SH-01: the ticket was bought for this promotion
    cr = _corn_rule(ctx, v)
    if s is not None and cr is not None and not _corn_core(ctx, base_name(card.name), cr, v):
        s += float(cr.get("noncore_promote_penalty", -20))   # X1 / R-R-03: corn → recruit more, promote less
        why += "；持回声玉米：非核心少进阶、多招人（R-R-03）"
        cites = cites + ["R-R-03"]
    if (card.hope or 0) == 0 and card.hope is not None and (s is None or s < STRONG_PICK + 2):
        name = base_name(card.name)
        return STRONG_PICK + 2.0, f"{name} (进阶) 希望0：免费精二，排在存券之前", ["R-R-01", "LIVE_RUN_GAPS#15"]
    return s, why, cites


ZS_PROMOTE_SCORE = 100.0   # VOD-ZS-SH-01: a (进阶) the shop bought the ticket for (≥ STRONG_PICK, below 文明 / 多边 / 主C)


def _zs_promote_ticket(card, ctx, v: dict) -> Optional[tuple[float, str, list[str]]]:
    """VOD-ZS-SH-01 (哲三 BV1iaW16HEoT 05:44 → 机械师一层精二): policy_shop bought a floor-1/2 class ticket to promote this
    formal 6★ (flags.promote_ticket_for, written on the buy confirm only while policy_shop.ZS_SH01_ON) → on this floor
    his (进阶) card is taken (机械师 alone scored 45 < STRONG_PICK while 主C 未精二 → the ticket would have been stored)."""
    fl = (ctx.state.flags or {}).get("promote_ticket_for")
    if not isinstance(fl, dict):
        return None
    name = base_name(card.name)
    floor = v.get("floor") if v.get("floor") is not None else ctx.state.floor
    if not same_op(name, str(fl.get("op") or "")) or (floor is not None and fl.get("floor") != floor) or is_e2(ctx, name) \
            or find_member(ctx, name) is None:
        return None
    return ZS_PROMOTE_SCORE, (f"{name} (进阶)：本层绿店买 {fl.get('ticket') or '同职业券'} 就是为了让他精二"
                              "（VOD-ZS-SH-01，哲三一层机械师精二）"), ["VOD-ZS-SH-01", "R-R-01"]


def mj_rt02_promote(card, ctx, v: dict) -> Optional[tuple[float, str, list[str]]]:
    """VOD-MJ-RT-02 (丶明久 BV1uK4u6LEL1 1:45:41, 五层奇境 特种券 希望 3: 进阶 新约能天使 3, not storing for 望 / 麒麟R夜刀):
    from floor MJ_RT02_MIN_FLOOR on, with MJ_RT02_HOPE hope, the (进阶) card of a formal E1 6★ squad member that the hope
    covers is a real pick (STRONG_PICK + 1) — also for the R-R-21 「精一就发力」 names.  None = rule silent."""
    if not MJ_RT02_ON or card.hope is None or getattr(card, "lacking_hope", False):
        return None
    name = base_name(card.name)
    floor = v.get("floor") if v.get("floor") is not None else ctx.state.floor
    hope = v.get("hope") if isinstance(v.get("hope"), int) else ctx.state.hope
    if floor is None or int(floor) < MJ_RT02_MIN_FLOOR or not isinstance(hope, int):
        return None
    lo, hi = MJ_RT02_HOPE
    if not (lo <= hope <= hi) or int(card.hope) > hope:
        return None
    if rarity(ctx, name) != 6 or not formal_member(ctx, name) or is_e2(ctx, name):
        return None
    return STRONG_PICK + 1.0, (f"{name} (进阶) 是队里精一的六星：{floor} 层手上 {hope} 希望（{lo}–{hi}）→ 直接精二，"
                               f"不存券等新六星（VOD-MJ-RT-02，丶明久 1:45:41 进阶新约能天使）"), \
        list(MJ_RT02_CITES) + ["USER-E2-SIX-FIRST", "R-R-01"]


def _score_promotion(card, ctx, v: dict) -> tuple[Optional[float], str, list[str]]:
    name = base_name(card.name)
    mc = v.get("main_c")
    if any(same_op(name, n) for n in E1_STRONG):
        # VOD-MJ-RT-02 (丶明久 1:45:41): F4+ with 3–6 hope the 精一就发力 6★ member is promoted after all (the other 6★
        # members already score STRONG_PICK + 1 through GAP-JN-02 / the tier rows below)
        rt2 = mj_rt02_promote(card, ctx, v)
        if rt2 is not None:
            return rt2
        return None, f"{name} 精一就发力，停在精一等典训，不花希望进阶", ["R-R-21"]
    prof = v.get("squad_profile") or squad_profile(ctx)
    if prof == "文明开化" and same_op(name, "机械师") and not v.get("mech_e2"):
        return 125.0, "文明开化：机械师精二最先（每层追猎靠他）", ["CIV-07", "R-R-22"]
    if prof == "多边贸易" and not is_e2(ctx, name) and (same_op(name, "望") or same_op(name, "机械师")):
        return 120.0, f"多边贸易：精二望（望开）与机械师并列第一优先（{name}）", ["MB-30", "R-R-01"]
    if same_op(name, mc) and not v.get("main_c_e2"):
        return 120.0, f"主C {name} 未精二：三层 boss 前精二主C是第二优先", ["R-R-01", "R-F-23"]
    if same_op(name, "机械师") and not v.get("mech_e2"):
        if v.get("main_c_e2"):
            return 110.0, "主C已精二 → 机械师精二", ["R-R-22", "R-R-01"]
        return 45.0, "机械师精二排在主C精二之后", ["R-R-22"]
    pe = squad_plan_entry(ctx, name, v, card)
    if pe is not None and pe.get("promote") is not None and not is_e2(ctx, name):
        # 堡垒战术 profile FT-22: the ending plan's E2 order (机械师 → 天猫 → 火陈 → 星熊 → 灵知 / 遥), after main C / 机械师
        return float(pe["promote"]), f"{squad_sub_profile(ctx) or '分队'}计划：{name} 精二（{pe.get('promote_why') or ''}）",             [str(pe.get("id") or "FT-22"), "R-R-01"]
    if TJ_NR01_ON and pe is not None and pe.get("direct_only") and pe.get("score") is not None \
            and find_member(ctx, name) is None:
        # VOD-NR-TJ-01: a 直升 card of a non-member (精英突击招募券 → 银灰) reads as '(进阶)' mid-run (LRG #15)
        return float(pe["score"]) + float(pe.get("bonus") or 0), \
            f"{squad_sub_profile(ctx) or '分队'}计划：直升卡 {name}（{pe.get('why') or ''}）", \
            [str(pe.get("id") or "VOD-NR-TJ-01")] + TJ_NR01_CITES
    tier = six_star_tier(ctx, name)
    if tier in ("T0", "T1"):
        return 60.0, f"{name} 是 {tier} 六星，进阶排在核心之后", ["R-R-01"]
    if GAP_JN02_ON and card.hope is not None and not card.lacking_hope and rarity(ctx, name) == 6 \
            and find_member(ctx, name) is not None and not is_e2(ctx, name):
        # GAP-JN-02 (living小唯 BV1jnWz6vEpu 1:00:16: 司霆惊蛰(进阶) 3 over 苏苏洛(进阶) 1; user 11-13 「精二的话永远六星
        # 优先」): a 6★ member's promotion the hope covers is a real pick, ahead of a lower-star promotion (R-R-21 精一就
        # 发力 names and the core rows above keep their own scores)
        return STRONG_PICK + 1.0, f"{name} (进阶) 是队里的六星：精二六星优先（用户 11-13，GAP-JN-02）", \
            ["USER-E2-SIX-FIRST", "GAP-JN-02", "R-R-01"]
    if (card.hope or 0) == 0:
        return 15.0, f"{name} 进阶不花希望", ["R-R-01"]
    return None, f"{name} 不是核心，不花希望进阶（随手五星不进阶）", ["R-R-01"]


def score_recruit(card, ctx, v: dict, page_hope: Optional[int], initial: bool) -> tuple[Optional[float], str, list[str]]:
    """Value of recruiting a new operator.  None = never / not now (reason says why)."""
    name = base_name(card.name)
    cls, ent = tier_entry(ctx, name)
    # user 2026-11-11 20:00 金乌 wins: 金乌's plan may need a never-list operator (C-BB-05 异客 in the 畸症 damage line,
    # C-OSR-20 望 on 黑流地脉 floors 2-3).  黑键 is never in user_rules.jinwu_wins.recruit_allow.
    jw = _JW.recruit_allowed(getattr(ctx, "pd", None), ctx.state, name)
    if any(same_op(name, n) for n in never_names(ctx)) and jw is None:
        if not (initial and same_op(name, "望")):
            return None, f"{name} 在默认不抓名单", _cites(ctx, ["R-R-10"], "operator_tiers")
    if jw is not None and jw.get("score") is not None:
        if in_squad(ctx, name):
            return None, f"{name} 已在队里", []
        if (same_op(name, "望") and in_squad(ctx, "予愿安洁莉娜")):
            return None, "一局不同时出望和洁", ["R-R-10"]
        return float(jw["score"]), f"{name}: {jw.get('why') or '金乌方案需要'}（{_JW.TAG}）", \
            [str(jw.get("id") or "JW-RC"), _JW.CITE]
    # user 2026-11-13 run 24 F4 (夕(临时) Lv80 希望0 on page 1, pilot took 卡达): 「有临时招募，招临时招募」 /
    # 「你为什么招卡达去了，刚刚有临时招募」 → a 0-hope 临时 card is always a candidate, whatever its tier / rarity.
    # Score stays below STRONG_PICK so the order 强力六星 > 临时 (user 11-12 09:55) still holds.
    if getattr(card, "temp", False) and (card.hope or 0) == 0 and not name.startswith("预备干员"):
        if in_squad(ctx, name):
            return None, f"{name} 已在队里", []
        if (same_op(name, "望") and in_squad(ctx, "予愿安洁莉娜")) or (same_op(name, "予愿安洁莉娜") and in_squad(ctx, "望")):
            return None, "一局不同时出望和洁", ["R-R-10"]
        return TEMP_PICK, f"{name}(临时) 0 希望 → 临时招募要招（用户 11-13「有临时招募，招临时招募」）", ["USER-RR-TEMP", "#21"]
    plan = squad_plan_entry(ctx, name, v, card)
    if TJ_NR01_ON and plan is not None and plan.get("direct_only") and not card.promoted:
        plan = None                    # VOD-NR-TJ-01: e.g. 银灰 only from the 精英突击招募券 (直升), not at 精一
    if cls == "先锋" and six_star_tier(ctx, name) and (v.get("floor") or 1) <= 3 and not plan_lifts(plan, "R-R-10"):
        return None, f"一到三层不在六星先锋上花希望（{name}）", ["R-R-10"]
    if (same_op(name, "望") and in_squad(ctx, "予愿安洁莉娜")) or (same_op(name, "予愿安洁莉娜") and in_squad(ctx, "望")):
        return None, "一局不同时出望和洁", ["R-R-10"]
    if in_squad(ctx, name):
        return None, f"{name} 已在队里", []
    if not initial and name in recruit_systems.LATE_RECRUITS:
        # The older tier rows require the very partners we are trying to recruit.
        # Leave the actual hope reserve and next-recruit relic checks to rank_recruit_cards.
        if name == MJ_RT01_OP and card.hope:
            blocked = mj_rt01_block(ctx, page_hope, card.hope)
            if blocked:
                return None, blocked, list(MJ_RT01_SCOPE_CITES)
        if recruit_systems.midgame_priority(ctx, name):
            return 115.0, f"三层起遇到合适的券可顺路招募{name}", [recruit_systems.LATE_CITE]
        if name == "塔露拉":
            return 0.0, "前两层先补核心或存券，三层起可招塔露拉", [recruit_systems.LATE_CITE]
        return 8.0, f"{name}留到中后期，前期只作备选", [recruit_systems.LATE_CITE]
    if ent is None and plan is not None and plan.get("score") is not None:
        # 堡垒战术 profile FT-20: an ending-plan operator the class tables do not list
        return float(plan["score"]), f"{name}: {squad_sub_profile(ctx) or '分队'}计划（{plan.get('why') or ''}）",             [str(plan.get("id") or "FT-20"), "R-R-10"]
    if ent is None:
        tier6 = six_star_tier(ctx, name)
        r = rarity(ctx, name)
        if r == 5 and not useful_5star(ctx, name):
            return None, (f"{name} 是非强势五星：五星只招手册/攻略点名有用的（不招非强势五星；非点名五星不招 "
                          f"(LRG#17b)）"), ["LIVE_RUN_GAPS#17", "LIVE_RUN_GAPS#17b", "USER 11-10 21:55"]
        if r == 4:
            if (card.hope or 0) == 0:
                return 12.0, f"{name} 是不在表里的四星，0 希望", ["LIVE_RUN_GAPS#21", "R-R-10"]
            return None, f"{name} 四星要花希望就不招", ["LIVE_RUN_GAPS#21"]
        if r == 6 and tier6 not in ("T0", "T1"):
            return None, f"{name} 六星只招抓位表推荐的（{tier6 or '不在评级里'}）", ["LIVE_RUN_GAPS#21"]
        base = {"T0": 80.0, "T1": 55.0, "T2": 35.0, "T3": 20.0, "T4": 10.0}.get(tier6 or "", 5.0)
        if (card.hope or 0) == 0 and not tier6:
            base = 12.0
        return base, f"{name} 不在抓位表；按六星评级 {tier6 or '无'} 估分", ["R-R-10"]
    tier = ent.get("tier", "low")
    score = TIER_SCORE.get(tier, 10.0)
    if tier == "cond" and not ent.get("if"):
        score = 30.0                      # condition only described in prose (体系 / 放大器): not a core pick
    why = f"{name} 是{cls}{ {'first': '一抓', 'second': '二抓', 'cond': '条件抓', 'low': '低星过渡'}.get(tier, tier)}"
    cites = ["R-R-10"]
    if ent.get("if"):
        # per-card variables
        hope_after = (page_hope - (card.hope or 0)) if page_hope is not None and card.hope is not None else None
        vv = dict(v)
        vv["can_e2_now"] = bool(card.promoted) or (hope_after is not None and hope_after >= promote_cost(ctx, name))
        row = _kb_op(ctx, name)
        if "can_e2" not in vv:
            vv["can_e2"] = (int(row.get("elite", 0) or 0) >= 2) if row else None
        val, missing = cond(ent["if"], vv, cond_funcs(ctx))
        if val is not True and plan is not None and plan.get("score") is not None:
            # 堡垒战术 profile FT-21 (e.g. 灵知 for ending II without 凛御银灰): the ending plan needs this operator
            score = float(plan["score"])
            why += f"（表条件「{ent['if']}」不成立，但{squad_sub_profile(ctx) or '分队'}计划要：{plan.get('why') or ''}）"
            cites = cites + [str(plan.get("id") or "FT-21")]
        elif val is not True:
            return None, f"{name} 的条件「{ent['if']}」不成立" + (f"（缺 {missing}，按不成立）" if missing else ""), cites
        else:
            why += f"（条件 {ent['if']} 成立）"
    acct = str(ent.get("account", ""))
    if TJ_NR01_ON and plan is not None and plan.get("account_min_elite") is not None:
        acct = ""                      # VOD-NR-TJ-01: the plan row already checked the account (op_roster elite)
    if acct and ("精零" in acct or "无记录" in acct):
        row = _kb_op(ctx, name)
        if not row or int(row.get("elite", 0) or 0) < 1:
            score -= 50.0
            why += f"；账号练度 {acct}，不作规划核心"
            cites.append("R-R-12")
    # main carries must reach E2 (R-R-02): only when 直升 / opening class-squad direct / hope covers recruit+promote
    store_for = [n for n in (pdget(ctx, "hope.store_ticket_for", None) or list(MAIN_CARRIES) + ["可露希尔"])
                 if not str(n).endswith("券")]
    if any(same_op(name, n) for n in store_for):
        direct = bool(card.promoted) or (initial and _class_discount(ctx, cls))
        hope_after = (page_hope - (card.hope or 0)) if page_hope is not None and card.hope is not None else None
        exc = None if direct else store_ticket_exception(ctx, name, v)
        if (not initial and not direct and name == "维什戴尔" and v.get("ticket_class") == "狙击"
                and squad_profile(ctx) == "文明开化" and hope_after is not None and hope_after >= 0):
            exc = (f"文明开化的狙击券可以先招维什戴尔，本次花 {card.hope} 希望，余 {hope_after}",
                   ["USER-CIV-WIS-20261204"])
        if exc is None and not direct and plan_lifts(plan, "R-R-02"):
            exc = (f"{squad_sub_profile(ctx) or '分队'}计划：{plan.get('why') or ''}",
                   [str(plan.get("id") or "VOD-NR-TJ-01")] + TJ_NR01_CITES)
        if exc is not None:
            why += f"；存券规则例外：{exc[0]}"
            cites = cites + exc[1]
        elif not direct and not (hope_after is not None and hope_after >= promote_cost(ctx, name)):
            return None, f"{name} 精一太弱，存券到能精二（直升/险路尽头/希望够进阶）再出", ["R-R-02", "R-R-20"]
        if direct:
            score += 30.0
            why += "；首招直升精二"
    if any(same_op(name, n) for n in (pdget(ctx, "cross_class_order", []) or [])):
        order = [base_name(x) for x in pdget(ctx, "cross_class_order", [])]
        score += max(0, 9 - order.index(base_name(name)))     # R-R-10 tie-break across classes
    if (not initial and ctx.state.floor == 1 and "文明开化" in (ctx.state.squad_name or "")
            and not any(e.source == "recruit" for e in ctx.state.squad or [])
            and cls in ("狙击", "近卫", "特种") and name in ("维什戴尔", "予愿安洁莉娜", "克莱门莎")):
        score += 3 if name == "维什戴尔" else 1
        why += "；文明开化首券同档优先输出（凉笙 4:27，学集裁判09 2:27）"
    if same_op(name, "凯尔希·思衡托") and not has_medic(ctx):
        # R-R-11 克莱门莎 vs 天猫: 队里有奶先克, 没奶先天猫.  cross_class_order alone always put 克莱门莎 first
        # (+7 vs +5); +3 flips it only when the squad has no 医疗 (review fix 2026-11-10, policy sample)
        score += 3.0
        why += "；队里没有医疗 → 天猫先于克莱门莎"
        cites = cites + ["R-R-11"]
    if plan is not None and plan.get("bonus"):
        # 堡垒战术 profile FT-20: ending-plan operators first among equals (a tie-break, never above the main rules)
        score += float(plan["bonus"])
        why += f"；{squad_sub_profile(ctx) or '分队'}计划 +{plan['bonus']}（{plan.get('why') or ''}）"
        cites = cites + [str(plan.get("id") or "FT-20")]
    if GAP_FD04_ON and str(v.get("target_ending") or getattr(ctx.state, "target_ending", "") or "") == "IV" \
            and any(same_op(name, n) for n in GAP_FD04_IV_PICKS):
        # GAP-FD-04 (E某人QAQ BV1FdWz6rEMd 1:27:01, 精英破坏券 page 2 `005205000.jpg`): 结城理 and 新约能天使 tie at
        # 特种 second (66.5); the winner took 结城理 — his tier row is the ending-IV pick (余径 / 灰坑 承伤位, AU-149)
        score += GAP_FD04_IV_BONUS
        why += f"；结局Ⅳ同档先招 {name}（GAP-FD-04，E某人QAQ 精英破坏券）"
        cites = cites + ["GAP-FD-04"]
    cr = _corn_rule(ctx, v)
    if cr is not None:                                   # X1 / R-R-03: every recruit grows each 回声玉米 by 3
        score += float(cr.get("recruit_bonus", 8))
        why += "；持回声玉米：每招一人玉米 +3（R-R-03）"
        cites = cites + ["R-R-03"]
    return score, why, cites


# ---- knowledge integration 2026-11-11: cross-area recruit rules (X1 / X1b / X2 / X9 / X10 / X15 / X16) ----------
SILVER_LOW_STAR_OK = ("苏苏洛", "罗比菈塔", "阿消", "Castle-3", "Lancet-2", "THRM-EX", "小车", "机器人")


def _corn_rule(ctx, v: dict) -> Optional[dict]:
    """hope.corn_rule when its condition holds (持回声玉米), else None."""
    cr = pdget(ctx, "hope.corn_rule", None)
    if not isinstance(cr, dict):
        return None
    val, _ = cond(cr.get("if") or "holds('回声玉米')", v, cond_funcs(ctx))
    return cr if val is True else None


def _corn_core(ctx, name: str, cr: dict, v: dict) -> bool:
    for ex in cr.get("core_exempt") or ["main_c", "机械师"]:
        if (ex == "main_c" and same_op(name, v.get("main_c"))) or same_op(name, ex):
            return True
    return False


def silver_whitelist_block(ctx, name: str) -> Optional[str]:
    """X10 / R-R-16: with 凛御银灰 in the squad a 4★ is recruited only from the whitelist (others steal his S2 cost cut)."""
    if not in_squad(ctx, "凛御银灰") or rarity(ctx, name) != 4:
        return None
    if any(same_op(name, w) for w in SILVER_LOW_STAR_OK):
        return None
    return f"{base_name(name)}：队里有凛御银灰，四星只招白名单（苏苏洛 / 罗比菈塔 / 阿消 / 小车）（R-R-16）"


def next_op_relic_block(ctx, card, v: dict) -> Optional[str]:
    """X2 / R-R-04: a 「下一名招募 / 进阶的干员」 relic is pending (flags.pending_next_op_relic).  Reason when THIS card
    must not take it (指中狼 never to 维什戴尔 / 机械师 / main C …; 零食盒 on the silver line only to 凛御银灰;
    default: only main C / T0-T1 6★ or their promotions), else None."""
    rel = (ctx.state.flags or {}).get("pending_next_op_relic")
    if not rel:
        return None
    from bfpilot.recruit_systems import FIRST_CASTER
    # 莫菲丝是用户指定的术师一抓，也适合吃首次部署加攻。
    if rel == "老妈的鼓励" and same_op(base_name(card.name), FIRST_CASTER):
        return None
    tbl = pdget(ctx, "hope.next_op_relics.by_relic", {}) or {}
    ent = tbl.get(str(rel)) if isinstance(tbl, dict) else None
    name = base_name(card.name)
    mc = v.get("main_c")

    def is_in(lst) -> bool:
        return any((x == "main_c" and same_op(name, mc)) or same_op(name, x) for x in lst or [])
    if isinstance(ent, dict) and ent.get("never_to"):
        if is_in(ent["never_to"]):
            return f"持{rel}（{ent.get('effect') or '下一名干员受影响'}）：不能给 {name}（R-R-04）"
        return None
    if isinstance(ent, dict) and ent.get("if_silver_line"):
        val, _ = cond(ent["if_silver_line"], v, cond_funcs(ctx))
        if val is True:
            return None if same_op(name, "凛御银灰") else f"持{rel}且走凛御银灰线：下一名留给凛御银灰（R-R-04）"
    core = same_op(name, mc) or six_star_tier(ctx, name) in ("T0", "T1")
    return None if core else f"持{rel}：下一名招募 / 进阶留给主 C / T0-T1 六星，不给 {name}（R-R-04）"


def store_ticket_exception(ctx, name: str, v: dict) -> Optional[tuple[str, list[str]]]:
    """CC-13: hope.store_ticket_exceptions (文明开化 CIV-08: floor<=2 and mech_e2 → 精一维什戴尔 now, 二层先行一步
    送精二).  (why, cites) when an entry for this operator holds; None otherwise (unknown = not)."""
    for ent in pdget(ctx, "hope.store_ticket_exceptions", []) or []:
        if not isinstance(ent, dict) or not same_op(ent.get("op"), name):
            continue
        val, _ = cond(ent.get("if"), v, cond_funcs(ctx))
        if val is True:
            return (f"{ent.get('if')} → {ent.get('do') or '可以先招精一'}" + ("（未验证）" if ent.get("verified") is False
                                                                          else ""),
                    ["CIV-08", "CC-13"] + ([ent["cite"]] if ent.get("cite") else []))
    return None


def has_medic(ctx) -> bool:
    """A formal (not hired) 医疗 in the squad (operator_tiers / kb class)."""
    return any(class_of(ctx, e.name) == "医疗" for e in squad_entries(ctx, include_hired=False))


LATE_RECRUIT_RELICS = {
    "酒神": ("河谷祭祈",),
    "真言": ("河谷祭祈", "黄金平原", "第一法则", "皇家利口酒"),
    "妮芙": ("皇家利口酒",),
    "冬时": ("钝爪-先机",),
    "迷途": ("钝爪-先机",),
    "安比尔": ("剿袭之手",),
    "天空盒": ("窜天源石虫", "贴地炸", "翱翼"),
    "云迹": ("窜天源石虫", "贴地炸", "翱翼"),
    "菲亚梅塔": ("零食盒", "发泡胶"),
}


def late_relic_match(ctx, name: str, card=None) -> str:
    """手册03 §1/§2: break ties among eligible recruits with a matching relic and known training."""
    name = base_name(name)
    if (ctx.state.floor or 0) < 4 or name not in LATE_RECRUIT_RELICS:
        return ""
    owned = {norm(r) for r in ctx.state.relics or []}
    pending = ctx.state.flags.get("pending_next_op_relic")
    matches = [r for r in LATE_RECRUIT_RELICS[name] if norm(r) in owned and
               (r not in ("零食盒", "发泡胶") or pending == r)]
    if not matches or not plan_account_ok(name, {"account_min_elite": 1}, card):
        return ""
    return "、".join(matches)


def rank_recruit_cards(rp, ctx) -> list[tuple[Any, float, str, list[str]]]:
    """[(card, score, why, cites)] for every selectable card, best first; rejected cards get score -1."""
    v = build_vars(ctx)
    v["ticket_class"] = _infer_class(ctx, rp.cards)
    initial = _is_initial(ctx)
    hope = rp.hope if rp.hope is not None else v.get("hope")
    out = []
    for c in rp.cards:
        if c.random_direct or c.suspect_ocr:
            out.append((c, -1.0, "随机直升/OCR 可疑卡，不点", ["H-07"]))
            continue
        if c.lacking_hope or type(c.hope) is not int or c.hope < 0 or (hope is not None and c.hope > hope):
            out.append((c, -1.0, f"希望不足（要 {c.hope}，有 {hope}）", ["R-R-01"]))
            continue
        if is_promotion_card(ctx, c, initial):
            s, why, cites = score_promotion(c, ctx, v)
        elif not initial and rarity(ctx, c.name) == 4 and (c.hope or 0) > 0:
            out.append((c, -1.0, f"{base_name(c.name)} 是四星却要 {c.hope} 希望 → 不招(#21)", ["#21", "R-R-01"]))
            continue
        else:
            s, why, cites = score_recruit(c, ctx, v, hope, initial)
        if s is None:
            out.append((c, -1.0, why, cites))
            continue
        # R-R-01 ②: keep hope for the main carry's E2 before the floor-3 boss
        mc = v.get("main_c")
        # user 2026-11-12 「强力六星精二=强力六星招募」 / run 22 F2 「明明你可以招六星近卫的」: a strong (tiered) 6★
        # recruit ranks equal with the main C's 精二, so this reserve never blocks it
        strong6 = rarity(ctx, base_name(c.name)) == 6 and six_star_tier(ctx, base_name(c.name)) in ("T0", "T1", "T2")
        if not initial and not strong6 and not v.get("main_c_e2") and (v.get("floor") or 1) <= 3 and in_squad(ctx, mc) \
                and not same_op(c.name, mc) and (c.hope or 0) > 0 and hope is not None:
            reserve = promote_cost(ctx, mc)
            if hope - c.hope < reserve:
                out.append((c, -1.0, f"花 {c.hope} 希望后不够主C {mc} 精二（留 {reserve}）", ["R-R-01", "R-R-22"]))
                continue
        blk = silver_whitelist_block(ctx, c.name) or next_op_relic_block(ctx, c, v)
        if blk:                                            # X10 (R-R-16) / X2 (R-R-04)
            out.append((c, -1.0, blk, ["R-R-16" if "R-R-16" in blk else "R-R-04"]))
            continue
        # X15 (金乌 精一鹿开): keep hope for 机械师 E2 first while the opening is 精一鹿开 — never for a main-C / strong
        # 6★ that is already in the squad or comes in at 精二 (user 2026-11-12 「有精二杰哥招杰哥」)
        strong_e2 = (base_name(c.name) in MAIN_CARRIES or bool(six_star_tier(ctx, base_name(c.name)))) and \
            (bool(c.promoted) or in_squad(ctx, c.name))
        if not initial and not strong_e2 and (c.hope or 0) > 0 and hope is not None and in_squad(ctx, "机械师") \
                and not v.get("mech_e2") and not same_op(c.name, "机械师") and _opening_is_lukai(ctx) \
                and pdget(ctx, "hope.spend_order_by_opening.精一鹿开", None):
            reserve = promote_cost(ctx, "机械师")
            if hope - c.hope < reserve:
                out.append((c, -1.0, f"精一鹿开：花 {c.hope} 希望后不够机械师精二（留 {reserve}）",
                            ["R-R-01", "hope.spend_order_by_opening"]))
                continue
        # X16 (端口化思维 tie-break): same tier, also on the target ending's counter list → +bonus
        if str(v.get("target_ending")) == "III":
            tb = pdget(ctx, "operator_tiers.port_tiebreak", {}) or {}
            ops = pdget(ctx, "operator_tiers.ending_III_counters.ops", []) or []
            if any(same_op(c.name, o) for o in ops):
                s += float(tb.get("bonus", 2) if isinstance(tb, dict) else 2)
                why += "；也是结局Ⅲ对策名单（端口化 tie-break）"
        s -= 0.5 * (c.hope or 0)          # cheaper wins ties
        if not initial and not is_promotion_card(ctx, c, initial) and "R-R-12" not in cites:
            match = late_relic_match(ctx, c.name, c)
            if match:
                why += f"；{match}适配，同分时优先（手册03）"
                cites = [*cites, "C03-03/15"]
        out.append((c, s, why, cites))
    out.sort(key=lambda t: (-t[1], "C03-03/15" not in t[3]))
    return out


def _opening_is_lukai(ctx) -> bool:
    if (ctx.state.flags or {}).get("opening") == "精一鹿开":
        return True
    try:
        from bfpilot import policy_opening as _pop      # lazy: policy_opening imports this module
        uo = _pop._user_opening(ctx)                     # user 2026-11-12 冬时开 (overlay 92) is not 鹿开
        if uo and str(uo.get("opening")) != "精一鹿开":
            return False
        return _pop.opening_variant(ctx)[0] == "精一鹿开"
    except Exception:                                  # noqa: BLE001
        return False


def _opening_pick(rp, ctx, cls: Optional[str]) -> Optional[tuple[Any, str, list[str]]]:
    trio = pdget(ctx, "start.opening_trio", {}) or {}
    k = squad_key(ctx, trio)
    if not k:
        return None
    hope = rp.hope
    for ent in trio.get(k, []):
        tclasses = str(ent.get("ticket", "")).split("|") if ent.get("ticket") else []
        if cls and tclasses and cls not in tclasses:
            continue
        picks = ent.get("pick")
        picks = picks if isinstance(picks, list) else [picks]
        for p in picks:
            for c in rp.cards:
                if same_op(c.name, p) and not c.random_direct and not c.lacking_hope and c.hope is not None \
                        and (hope is None or c.hope <= hope) and not in_squad(ctx, c.name):
                    return c, f"开局三人（{k}）: {cls or '?'}券 → {c.name}" + (f"（{ent['note']}）" if ent.get("note") else ""), \
                        _cites(ctx, ["R-S-11", "R-S-12", "R-S-13"], "start")
    return None


def free_4star_fallback(rp, ctx) -> Optional[Any]:
    """LRG #21 ④ (user 11-10 22:05 「都没有就存券，或者选一个 0 希望的四星招了」): when the ticket can be neither used
    on a pick nor stored, any selectable 0-hope 4★ (DB rarity 4) beats giving the ticket up — also one whose
    operator_tiers condition failed (阿消 on ending IV, 暗索 without 谒日之祈).  Never-list names, members already
    in the squad, OCR-suspect / random-direct / hope-lacking cards are excluded.  None = there is none."""
    nevers = never_names(ctx)
    for c in rp.cards:
        if c.random_direct or c.suspect_ocr or c.lacking_hope or c.hope != 0:
            continue
        n = base_name(c.name)
        if rarity(ctx, n) != 4 or in_squad(ctx, n) or any(same_op(n, x) for x in nevers):
            continue
        if silver_whitelist_block(ctx, n) or next_op_relic_block(ctx, c, build_vars(ctx)):   # X10 / X2
            continue
        return c
    return None


# BUG-NA-02 (幻术杯 钠镓 BV1CgW86nE7x 24:2x, frame 001463000: 重装券 page read 「希望=2/6」 while the HUD showed 3/26; ark marks
# 「✗希望不足」 from its own hope read (cost > hope), so 机械师 Lv80 希望3 and every other card came out 希望不足 and the pilot
# said 「这一页没有 机械师 → 先往右翻找」).  The 希望上限 never drops, so a page 希望上限 below the known one is a misread:
# the state's hope is used and 希望不足 is re-derived from it (state.py keeps the known hope too).  And a class-first
# operator that IS on the page but short of hope is named as such, never 「这一页没有」.
NA_BUG02_ON = True              # test switch: BUG-NA-02 recruit page hope misread (上限 below the known one) → state hope


def na_hope_view(rp, ctx) -> tuple[Any, str]:
    """BUG-NA-02: (recruit page view, note) — the page's hope replaced by the state's when the page 希望上限 reads below
    the known 希望上限; (rp, '') otherwise."""
    st = ctx.state
    if not NA_BUG02_ON or rp is None or getattr(rp, "hope_max", None) is None or st.hope is None \
            or st.hope_max is None or rp.hope_max >= st.hope_max:
        return rp, ""
    import dataclasses as _dc
    hope = int(st.hope)
    cards = [_dc.replace(c, lacking_hope=isinstance(c.hope, int) and c.hope > hope) for c in rp.cards]
    note = (f"招募页希望读成 {rp.hope}/{rp.hope_max}，但希望上限已知 {st.hope_max}（上限不会变小）→ 按 {hope}/{st.hope_max} 算，"
            f"「希望不足」按 {hope} 重新判断（BUG-NA-02）")
    return _dc.replace(rp, hope=hope, hope_max=st.hope_max, cards=cards), note


def free_temp_offer(card):
    return bool(card.name and card.temp and card.hope == 0 and not card.lacking_hope
                and not card.random_direct and not card.suspect_ocr and not card.promoted
                and not base_name(card.name).startswith("预备干员"))


def preferred_temporary(rp, ctx):
    if _is_initial(ctx):
        return None
    offers = [c for c in rp.cards if free_temp_offer(c) and not in_squad(ctx, base_name(c.name))]
    if offers:
        best = max(offers, key=lambda c: (recruit_systems.midgame_priority(ctx, base_name(c.name)),
                                          getattr(c, "rarity", None) or rarity(ctx, c.name) or 0, c.level or 0))
        return ("recruit", best), f"优先招募 {best.name}（临时招募，0 希望）", ["USER-RR-TEMP"]
    flags = ctx.state.flags or {}
    visible = {base_name(c.name) for c in rp.cards}
    for name, saved in (flags.get("recruit_seen") or {}).items():
        if (isinstance(saved, dict) and saved.get("temp") and saved.get("hope") == 0
                and not saved.get("promoted") and name not in visible and not name.startswith("预备干员")
                and not in_squad(ctx, name) and (flags.get("recruit_back") or 0) < 6):
            return ("scroll_back", None), f"回前页优先招募 {name}（临时招募，0 希望）", ["USER-RR-TEMP"]
    return None


def choose_recruit(rp, ctx) -> tuple[tuple[str, Any], str, list[str]]:
    """(('recruit', card) | ('keep', None) | ('none', None), reason, cites).  Cross-area BB-1.2 (R-S-16): a 重装券
    while the 后备精通 临时机械师 is unused gets a reminder (text only)."""
    rp, hnote = na_hope_view(rp, ctx)                 # BUG-NA-02
    rp, pnote = fd01_hope_view(rp, ctx)               # GAP-FD-01: selected-card hope preview
    rp, f6note = mj2_rt01_view(rp, ctx)               # VOD-MJ2-RT-01: F6 never stores a ticket
    search_tocka = recruit_systems.look_for_tocka(rp, ctx)
    rp = recruit_systems.ticket_view(rp, ctx)
    choice, why, cites = (recruit_systems.ending_ii_pick(rp, ctx)
                          or recruit_systems.vanguard_pick(rp, ctx)
                          or recruit_systems.angelina_pick(rp, ctx)
                          or recruit_systems.gummy_pick(rp, ctx)
                          or (search_tocka and recruit_systems.preferred_pick(
                              rp, ctx, "冻河", "辅助", "玩家指定辅助券优先找冻河", "USER-TOCKA"))
                          or preferred_temporary(rp, ctx)
                          or ((ctx.state.floor or 0) >= recruit_systems.LATE_FLOOR and recruit_systems.named_pick(rp, ctx))
                          or recruit_systems.core_pick(rp, ctx) or _choose_recruit(rp, ctx))
    if f6note:
        why, cites = f"{why}；{f6note}", list(cites) + list(MJ2_RT01_CITES)
    if hnote:
        why, cites = f"{why}；{hnote}", list(cites) + ["BUG-NA-02"]
    if pnote:
        why, cites = f"{why}；{pnote}", list(cites) + ["GAP-FD-01"]
    fl = ctx.state.flags or {}
    temp_mech = (bool(fl.get("temp_mechanic")) or any(
        same_op(e.name, "机械师") and e.temp and not e.hired and (e.source or "") not in ("recruit", "hire")
        for e in ctx.state.squad or [])) and not fl.get("temp_mechanic_used")
    if temp_mech and _infer_class(ctx, rp.cards) == "重装":
        why += "；提醒：临时机械师没用掉前，重装券招不到正式机械师（R-S-16）"
        cites = list(cites) + ["R-S-16"]
    rel = fl.get("pending_next_op_relic")
    if rel:
        why += f"；持{rel}：下一名招募 / 进阶按 hope.next_op_relics 给人（R-R-04）"
    return choice, why, cites


# VOD-MJ2-RT-01 / GAP-MJ2-04 (丶明久 BV1wFxs66EYs R13 `009612000`: 六层 狙击券 希望 15 → 提丰 7; 2:32:05 / 2:36:19 先锋券 → 寻澜 /
# CONFESS-47; the pilot said 「没有值得花希望的人 → 存券不出人」): a ticket stored on the run's last floor is never used (tickets do
# not carry over), so on floor 6 the page is decided as if it could not be stored (every store branch — R-R-02, ③ strong
# 6★, class-first / PH-RT-01 keeps — is off) and the never-give-up fallback (user 11-11 「永远不要放弃机会」) takes an
# affordable 6★ first (the hope has no later use either), else the user's cheapest-first order.  5★ stay guide-only.
MJ2_RT01_ON = True
MJ2_RT01_FLOOR = 6
MJ2_RT01_CITES = ["VOD-MJ2-RT-01", "GAP-MJ2-04", "丶明久 BV1wFxs66EYs 2:40:13"]


def mj2_rt01_view(rp, ctx):
    """(page view, note): on the last floor the store button is ignored (keep_xy None in the view)."""
    if not MJ2_RT01_ON or _is_initial(ctx) or ctx.state.floor != MJ2_RT01_FLOOR or getattr(rp, "keep_xy", None) is None:
        return rp, ""
    view = _copy.copy(rp)
    view.keep_xy = None
    view.mj2_f6 = True                                   # type: ignore[attr-defined]  read by the never-give-up fallback
    return view, f"{MJ2_RT01_FLOOR}层是最后一层：券存了也用不上 → 不存券（VOD-MJ2-RT-01 丶明久 六层狙击券招提丰）"


def _ocr_tail_match(detail: str, card: str) -> bool:
    """「焰尾」 vs card 「尾」: the card name is a ≥1-glyph tail of the detail name and at most 2 glyphs shorter."""
    d, c = base_name(detail or ""), base_name(card or "")
    return bool(d and c and d != c and d.endswith(c) and 0 < len(d) - len(c) <= 2)


# ----------------------------------------------------------------------------------------------------------
# ark #54 「招募卡名字存疑」: a card name ark corrected against the roster that is the tail of a longer operator name
# (血狼 录播 001456000: a bullet comment over 「予愿」 → 安洁莉娜).  Rule (ark #54): never decide on the short name — tap the
# card (select only), read the full name from 左侧详情, then decide.  Each doubtful card is tapped at most once per page
# visit; when the detail does not settle it the pilot stops and asks.  Memory: flags.recruit_doubt =
# {"step", "tapped": [[short, x, y, longs]], "resolved": [[short, x, y, full]], "last": [short, x, y, longs] | None}.
# ----------------------------------------------------------------------------------------------------------
DOUBT_FLAG = "recruit_doubt"
DOUBT_XY_TOL = 40          # px: the same card on two frames (tapping a card does not move the list)
DOUBT_TTL = 12             # steps: an older inspect memory belongs to another recruit page visit
DOUBT_CITES = ["ARK-54", "H-07"]


def _near(a, b, tol: int = DOUBT_XY_TOL) -> bool:
    try:
        return a is not None and b is not None and abs(int(a[0]) - int(b[0])) <= tol and abs(int(a[1]) - int(b[1])) <= tol
    except (TypeError, ValueError, IndexError):
        return False


def doubt_memory(ctx) -> dict:
    fl = (ctx.state.flags or {}).get(DOUBT_FLAG)
    if not isinstance(fl, dict) or not fl:
        return {}
    try:
        if int(ctx.step or 0) - int(fl.get("step", ctx.step) or 0) > DOUBT_TTL:
            return {}
    except (TypeError, ValueError):
        return {}
    return fl


def _doubt_mem_hit(lst, short: str, xy) -> Optional[list]:
    for e in lst or []:
        if isinstance(e, (list, tuple)) and len(e) >= 3 and base_name(e[0]) == base_name(short) and _near((e[1], e[2]), xy):
            return list(e)
    return None


def _renamed_card(card, name: str, short: Optional[str] = None):
    c2 = _copy.copy(card)
    if base_name(name) != base_name(card.name):
        c2.name = name
        if "rarity" in c2.__dict__:
            del c2.__dict__["rarity"]       # ark's 星级 line was made from the corrected (short) name
    if short:
        c2.doubt_short = short              # type: ignore[attr-defined]  the text on the card (tap guard)
    return c2


def recruit_doubt_view(rp, ctx) -> tuple[Any, list, Optional[Decision]]:
    """(page view with resolved full names, unresolved [(card_idx, short, xy, longs)], stop-or-None).  Reads the
    「左侧详情」 after the inspect tap of the previous step; a detail that names neither the short nor a longer
    candidate is a STOP (never guess)."""
    doubts = list(getattr(rp, "doubtful", None) or [])
    mem0 = doubt_memory(ctx)
    if not doubts and not mem0.get("last"):
        return rp, [], None
    mem = {"step": ctx.step, "tapped": list(mem0.get("tapped") or []), "resolved": list(mem0.get("resolved") or []),
           "last": mem0.get("last")}
    last = mem.get("last")
    if last:
        short, lx, ly = last[0], last[1], last[2]
        longs = list(last[3] or []) if len(last) > 3 else []
        det = base_name(getattr(rp, "detail_name", None) or "")
        hit = next((n for n in [short] + longs if det and det == base_name(n)), None)
        if hit is None:
            seen = f"是「{rp.detail_name}」，和卡上的名字对不上" if det else "没读到名字"
            return rp, [], stop(f"招募卡「{short}」名字存疑（也可能是 {' / '.join(longs)}）。点了这张卡后左侧详情{seen}。"
                                f"这张卡是谁？要招谁？", "招募卡名字存疑: 点卡后左侧详情没能确认全名",
                                DOUBT_CITES + ["H-08"], memo={f"flags.{DOUBT_FLAG}": {**mem, "last": None}})
        mem["resolved"].append([short, lx, ly, base_name(hit)])
        mem["last"] = None
    if ctx.state.flags is not None:
        ctx.state.flags[DOUBT_FLAG] = mem       # an observation (the detail panel), like recruit_seen
    cards = list(rp.cards or [])
    unresolved = []
    for short, xy, longs in doubts:
        i = next((k for k, c in enumerate(cards) if c.name and base_name(c.name) == base_name(short) and _near(c.xy, xy)),
                 None)
        if i is None:
            continue
        r = _doubt_mem_hit(mem["resolved"], short, xy)
        if r is not None and len(r) > 3:
            cards[i] = _renamed_card(cards[i], r[3], short)
            continue
        unresolved.append((i, short, xy, list(longs)))
    view = _copy.copy(rp)
    view.cards = cards
    return view, unresolved, None


def _choice_key(choice, cards) -> tuple:
    kind, card = choice if isinstance(choice, tuple) and len(choice) == 2 else (choice, None)
    return kind, next((i for i, c in enumerate(cards) if c is card), None) if card is not None else None


def doubt_affecting(view, unresolved: list, chooser, base=None) -> list:
    """The unresolved doubtful cards that matter: the card the pilot would pick, or one whose longer name would change
    the choice (counterfactual: rename it to each candidate and choose again)."""
    if not unresolved:
        return []
    try:
        key0 = _choice_key(base if base is not None else chooser(view), view.cards)
    except Exception:                                  # noqa: BLE001 - unknown → treat every doubtful card as relevant
        return list(unresolved)
    out = []
    for ent in unresolved:
        i, short, _xy, longs = ent
        if key0[1] == i:
            out.append(ent)
            continue
        for alt in longs:
            v2 = _copy.copy(view)
            v2.cards = list(view.cards)
            v2.cards[i] = _renamed_card(view.cards[i], alt)
            try:
                k2 = _choice_key(chooser(v2), v2.cards)
            except Exception:                          # noqa: BLE001
                k2 = None
            if k2 != key0:
                out.append(ent)
                break
    return out


def recruit_doubt_gate(page, view, unresolved: list, ctx, chooser, pend=None, base=None,
                       force: bool = False) -> Optional[Decision]:
    """Inspect tap (PICK_CARD, select only — never 确认招募) on the first relevant doubtful card not tapped yet on this
    visit; STOP when every relevant one was tapped and is still unresolved.  None = the doubt does not matter."""
    aff = list(unresolved) if force else doubt_affecting(view, unresolved, chooser, base)
    if not aff:
        return None
    mem = doubt_memory(ctx)
    mem = {"step": ctx.step, "tapped": list(mem.get("tapped") or []), "resolved": list(mem.get("resolved") or []),
           "last": None}
    for i, short, xy, longs in aff:
        if _doubt_mem_hit(mem["tapped"], short, xy) is not None:
            continue
        card = view.cards[i]
        x, y = int(card.xy[0]), int(card.xy[1])
        alt = " / ".join(longs)
        a = build_tap(ActKind.PICK_CARD, f"点 {short} 看左侧详情（名字存疑，也可能是 {alt}；只选中、不确认）", short,
                      (x, y), "ready 3", guards=[base_name(short)[:8]], meta={"inspect": True, "doubt": alt})
        entry = [short, x, y, list(longs)]
        new = {**mem, "tapped": mem["tapped"] + [entry], "last": entry}
        data = {k: v for k, v in (dict(pend.data) if pend is not None else {}).items() if k not in ("picked", "retap")}
        return act(a, f"招募卡「{short}」名字存疑（也可能是 {alt}，ark #54）→ 先点这张卡看左侧详情里的全名再决定",
                   DOUBT_CITES, memo={f"flags.{DOUBT_FLAG}": new}, pending=Pending("recruit", "", data, ttl=3),
                   expect=Expect(kinds=[PageKind.RECRUIT]))
    names = "、".join(f"{s}（也可能是 {' / '.join(lg)}）" for _i, s, _xy, lg in aff)
    return stop(f"招募卡名字存疑: {names}，这张卡已经点过一次，左侧详情还是没能确认全名。是谁？要招谁？",
                "招募卡名字存疑: 点过一次仍未确认", DOUBT_CITES + ["H-08"])


def doubt_guard(card) -> list[str]:
    """The tap guard for a card: the text actually on the card (the short name when the full name came from 左侧详情)."""
    return [base_name(getattr(card, "doubt_short", None) or card.name)[:8]]


GOOD_FREE4 = 40.0          # ②b: a free 4★ ranked at least this (豆苗 先锋二抓 70 on 多边; unlisted 4★ 12) beats storing


# BUG-PD-01 (幻术杯 皮丶蛋丶丶 BV1BHWa6DEoq R3 41:47, frame 002507000: 重装券 page 「机械师 Lv80 希望3✗希望不足」 with 希望 2):
# the class-first lookup (recruit.user_class_first, 重装 → 机械师) skipped the unaffordable card and said 「这一页没有
# 机械师 → 先往右翻找」.  The wanted operator IS on the page; only the hope is short → the user's 「这个职业有强力六星还没招
# （希望不够）就存券」 (USER-RR-STORE6) for the class-first operator: store the ticket when storing is possible (把券存下来
# shown, 已留存 < cap).  When it cannot be stored the old flow goes on (「没希望才是其他」, never give the ticket up).
# Data vod_pd.class_first_store (overlay 89j).
CLASS_FIRST_STORE_KEY = "vod_pd.class_first_store"
CLASS_FIRST_STORE_ON = True             # module switch (old exact tests patch it off)


def class_first_keep(rp, ctx, cls: Optional[str], want: str, hope_now: Optional[int]
                     ) -> Optional[tuple[tuple[str, Any], str, list[str]]]:
    if not CLASS_FIRST_STORE_ON or _is_initial(ctx):
        return None
    cfg = pdget(ctx, CLASS_FIRST_STORE_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    if rp.keep_xy is None or (rp.kept is not None and rp.keep_cap is not None and rp.kept >= rp.keep_cap):
        return None
    for c in rp.cards:
        if not c.name or not same_op(base_name(c.name), want) or getattr(c, "random_direct", False) \
                or getattr(c, "suspect_ocr", False):
            continue
        short = bool(c.lacking_hope) or (hope_now is not None and isinstance(c.hope, int) and c.hope > hope_now)
        if not short:
            continue
        wanted = (not is_e2(ctx, want)) if c.promoted else (not in_squad(ctx, want))
        if not wanted:
            continue
        what = "精二" if c.promoted and in_squad(ctx, want) else "招募"
        return ("keep", None), (f"{cls}券: {base_name(c.name)} 就在这一页（{what}要希望{c.hope}，现在 "
                                f"{hope_now if hope_now is not None else '?'}，希望不足）→ 先存券，希望够了再用"
                                f"（用户 11-13「机械师在重装里优先级最高」+「这个职业有强力六星还没招、希望不够就存券」; BUG-PD-01）"), \
            ["BUG-PD-01", "USER-RR-CLASS-FIRST", "USER-RR-STORE6", "R-R-02"]
    return None


# VOD-PH-RT-01 / Q-PH-02 (幻术杯 pharmarcist BV1npW16tEHp 10:12 二层重装券页 蛇屠箱 / 坚雷 / 古米 / 露托 … 没有机械师 → 把券
# 存下来, 15:41 险路尽头「召集同伴」刷出 机械师(进阶) 1 希望; user 2026-11-14 「Store, reroll later」): floors 1–2, a 重装
# ticket, every page looked at and no 机械师 on any of them (not on this page, none remembered from an earlier one), no
# formal 机械师 in the squad (应急 / support_temp / 后备精通 temporary ones do not count), this floor's committed plan still
# has its 险路尽头 ahead, and the ticket can be stored → store it (not 古米: the stored ticket is used at 召集同伴).  Same
# direction as class_first_keep (11-14 「机械师希望不足 → 存券」).
PH_RT01_ON = True               # test switch: VOD-PH-RT-01 F1–2 重装券 without any 机械师 → store for the 险路尽头 reroll
PH_RT01_CITES = ["VOD-PH-RT-01", "Q-PH-02", "user 2026-11-14 「Store, reroll later」", "pharmarcist BV1npW16tEHp 10:12",
                 "pharmarcist BV1npW16tEHp 15:41", "USER-RR-CLASS-FIRST", "R-R-02"]


def formal_member(ctx, name: str) -> bool:
    """A real squad member: not hired / 应急 / support_temp, and not a never-recruited temp entry (后备精通 临时机械师)."""
    for e in ctx.state.squad or []:
        if not same_op(e.name, name) or getattr(e, "hired", False) or _temporary(e):
            continue
        if getattr(e, "temp", False) and (getattr(e, "source", "") or "") not in ("recruit", "hire"):
            continue
        return True
    return False


def dead_end_ahead(ctx, floor: Optional[int]) -> Optional[bool]:
    """This floor's committed plan (flags.plan_ahead) still visits / exits through a 险路尽头; None = no plan."""
    pa = (ctx.state.flags or {}).get("plan_ahead")
    if not isinstance(pa, dict) or floor is None or pa.get("floor") != floor:
        return None
    return any(isinstance(v, dict) and v.get("kind") == T.NodeKind.DEAD_END.value for v in pa.get("visits") or [])


def ph_rt01_keep(rp, ctx, cls: Optional[str], want: str, seen: Any
                 ) -> Optional[tuple[tuple[str, Any], str, list[str]]]:
    if not PH_RT01_ON or _is_initial(ctx) or cls != "重装" or not same_op(want, "机械师"):
        return None
    floor = ctx.state.floor
    if floor not in (1, 2):
        return None
    p = ctx.state.pending
    if p is not None and p.kind == "recruit" and isinstance(p.data, dict) and p.data.get("source") == "special":
        return None                                   # this IS the 召集同伴 reroll: the normal rules (never give up)
    if any(c.name and same_op(base_name(c.name), want) for c in rp.cards) or isinstance(seen, dict):
        return None                                   # he is (or was) on the list: the class-first rules decide
    if formal_member(ctx, want):
        return None
    if rp.keep_xy is None or (rp.kept is not None and rp.keep_cap is not None and rp.kept >= rp.keep_cap):
        return None
    if dead_end_ahead(ctx, floor) is not True:
        return None
    kept = rp.kept if rp.kept is not None else "?"
    return ("keep", None), (f"{floor}层重装券: 所有页都没有机械师、队里没有正式机械师（临时 / 应急的不算），本层后面还有险路尽头"
                            f" → 存券（已存 {kept}），到险路尽头「召集同伴」再刷一页找机械师，不招古米"
                            f"（VOD-PH-RT-01 / 用户 11-14「Store, reroll later」）"), list(PH_RT01_CITES)


def mj_rt01_block(ctx, hope_now, cost) -> Optional[str]:
    """USER-MB-NORWELL-20261127: why VOD-MJ-RT-01 does not fit this squad / account / hope (None = it may speak)."""
    if not MJ_RT01_SCOPE_ON:
        return None
    el = (_kb_op(ctx, MJ_RT01_OP) or {}).get("elite")
    if el is None:
        try:
            from bfpilot import profiles as _PF
            el = _PF.roster().elite(MJ_RT01_OP)
        except Exception:                              # no roster: a visible ticket is the source of truth
            el = None
    if isinstance(el, int) and el < 1:
        return f"账号{MJ_RT01_OP}精零（op_roster），攻略「精零不当点名五星」（R-R-12 / can_e2）"
    if isinstance(cost, int) and cost > 0 and isinstance(hope_now, int):
        v = build_vars(ctx)
        mc = v.get("main_c")
        if mc and not v.get("main_c_e2") and (v.get("floor") or 1) <= 3 and in_squad(ctx, mc) \
                and not same_op(mc, MJ_RT01_OP):
            reserve = promote_cost(ctx, mc)
            if hope_now - cost < reserve:
                return f"花 {cost} 希望后不够主C {mc} 精二（留 {reserve}，R-R-01）"
    return None


def _choose_recruit(rp, ctx) -> tuple[tuple[str, Any], str, list[str]]:
    cls = _infer_class(ctx, rp.cards)
    # user 2026-11-13 「机械师在重装里的优先级最高，高于任何其他干员」: the class-first pick (重装 → 机械师, recruit or 精二)
    # comes before EVERYTHING, the opening plan included
    ucf0 = pdget(ctx, "recruit.user_class_first", None)
    if not isinstance(ucf0, dict):
        ucf0 = {"重装": ["机械师"]}
    hope0 = rp.hope if rp.hope is not None else ctx.state.hope
    for w in (ucf0.get(cls) or []) if cls else []:
        hit0 = next((c for c in rp.cards if c.name and same_op(base_name(c.name), w) and not c.lacking_hope
                     and not getattr(c, "random_direct", False) and not getattr(c, "suspect_ocr", False)
                     and (hope0 is None or (c.hope or 0) <= hope0)), None)
        if hit0 is not None:
            return ("recruit", hit0), (f"{cls}券 → {base_name(hit0.name)} 优先级最高（希望{hit0.hope}；用户 11-13"
                                       f"「机械师在重装里的优先级最高，高于任何其他干员」）"), ["USER-RR-CLASS-FIRST"]
    # v10 P66(a) (user 11-13 「同时精二也是机械师优先精二」, L66/L67 latest): a 机械师(进阶) card on ANY page (mixed /
    # 进阶-only, an E2 already in the squad) comes before the main-carry E2 loop
    if in_squad(ctx, "机械师") and not is_e2(ctx, "机械师"):
        mech = next((c for c in rp.cards if c.name and c.promoted and same_op(base_name(c.name), "机械师")
                     and not c.lacking_hope and not getattr(c, "random_direct", False)
                     and (hope0 is None or (c.hope or 0) <= hope0)), None)
        if mech is not None:
            return ("recruit", mech), (f"机械师精二（希望{mech.hope}）优先于其他精二（用户 11-13「精二也是机械师优先」）"), \
                ["USER-RR-MECH-E2-FIRST", "USER-RR-ORDER", "R-R-22"]
    if _is_initial(ctx):
        op = _opening_pick(rp, ctx, cls)
        if op is not None:
            return ("recruit", op[0]), op[1], op[2]
        # run 14 (2026-11-11): the planned opening pick (start.opening_trio) is not on this page → look right first
        # instead of spending the hope a later planned pick needs (圣聆初雪 for 6 hope took 凯尔希·思衡托's hope)
        trio = pdget(ctx, "start.opening_trio", {}) or {}
        k = squad_key(ctx, trio)
        want = []
        for ent in (trio.get(k, []) if k else []):
            tcl = str(ent.get("ticket", "")).split("|") if ent.get("ticket") else []
            if cls and tcl and cls not in tcl:
                continue
            pk = ent.get("pick")
            want += pk if isinstance(pk, list) else [pk]
        want = [w for w in want if w and not in_squad(ctx, w)]
        hope_now = rp.hope if rp.hope is not None else ctx.state.hope
        hit = next((c for w in want for c in rp.cards if same_op(c.name, w) and not c.lacking_hope
                    and (hope_now is None or (c.hope or 0) <= hope_now)), None)
        if hit is not None:                          # the planned opening pick is on THIS page: take it (R-S-11)
            return ("recruit", hit), f"开局计划要 {base_name(hit.name)}，就在这一页 → 招",                 _cites(ctx, ["R-S-11", "R-S-13"], "start")
        if want and getattr(rp, "more_drag", False) and int((ctx.state.flags or {}).get("recruit_scrolls", 0) or 0) < 4:
            return ("scroll", None), f"开局计划要 {'/'.join(want)}，这一页没有 → 往右翻找（别花希望招计划外的人）",                 _cites(ctx, ["R-S-11", "R-S-13"], "start")
    # user 2026-11-12 23:00 「如果有重装券优先招鹿」: recruit.user_class_first {class: [ops]} — that op (recruit or 精二)
    # comes before every other rule for this ticket class, as long as the hope is there
    ucf = pdget(ctx, "recruit.user_class_first", None)
    if not isinstance(ucf, dict):
        ucf = {"重装": ["机械师"]}
    hope_now = rp.hope if rp.hope is not None else ctx.state.hope
    for w in (ucf.get(cls) or []) if cls else []:
        hit = next((c for c in rp.cards if c.name and same_op(base_name(c.name), w) and not c.lacking_hope
                    and not getattr(c, "random_direct", False)
                    and (hope_now is None or (c.hope or 0) <= hope_now)), None)
        if hit is None:
            ka = class_first_keep(rp, ctx, cls, w, hope_now)     # BUG-PD-01: on the page but 希望不足 → 存券
            if ka is not None:
                return ka
        if hit is None and getattr(rp, "more_drag", False) and int((ctx.state.flags or {}).get("recruit_scrolls", 0) or 0) < 4                 and not (in_squad(ctx, w) and is_e2(ctx, w)):
            # run 25 F4 (user 「就是你刚刚招星熊那次，本来应该招机械师的」): 斩业星熊 on page 1 won before page 2 was ever looked at
            # → for the class-first op, look through every page first (a temporary 机械师 never counts as having him)
            short = next((c for c in rp.cards if c.name and same_op(base_name(c.name), w)
                          and not getattr(c, "random_direct", False)), None) if NA_BUG02_ON else None
            if short is not None:
                # BUG-NA-02: he IS here, only the hope is short and the ticket cannot be stored → say so
                return ("scroll", None), (f"{cls}券: {w} 就在这一页但希望不足（要{short.hope}，现在"
                                          f"{hope_now if hope_now is not None else '?'}），存不了券 → 先往右翻看别的"
                                          f"（用户 11-13「机械师在重装里优先级最高」; BUG-NA-02）"), \
                    ["USER-RR-CLASS-FIRST", "USER-RR-NEVER-GIVEUP", "BUG-NA-02"]
            return ("scroll", None), f"{cls}券: 这一页没有 {w} → 先往右翻找（用户 11-13「机械师在重装里优先级最高」）",                 ["USER-RR-CLASS-FIRST", "USER-RR-NEVER-GIVEUP"]
        if hit is not None:
            return ("recruit", hit), f"{cls}券 → 优先招 {base_name(hit.name)}（希望{hit.hope}；用户 2026-11-12「如果有重装券优先招鹿」）",                 ["USER-RR-CLASS-FIRST"]
        # user 2026-11-13 「重装要优先招募机械师，没希望才是其他」: seen on an earlier page of this list → go back for him
        sv = ((ctx.state.flags or {}).get("recruit_seen") or {}).get(w)
        if isinstance(sv, dict) and isinstance(sv.get("hope"), int) and (hope_now is None or sv["hope"] <= hope_now)                 and int((ctx.state.flags or {}).get("recruit_back", 0) or 0) < 6                 and not any(c.name and same_op(base_name(c.name), w) for c in rp.cards):
            return ("scroll_back", None), f"{cls}券: 前面那页有 {w}（希望{sv['hope']}）→ 往回翻去招（用户 11-13「重装要优先招募机械师」）",                 ["USER-RR-CLASS-FIRST", "#21"]
        rt = ph_rt01_keep(rp, ctx, cls, w, sv)               # VOD-PH-RT-01: no 机械师 anywhere → store for 召集同伴
        if rt is not None:
            return rt
    # user 2026-11-12 （手动操作偏好）: a main C already in the squad (精二) or offered at 精二 comes
    # before every other rule when the hope is there
    for mc in MAIN_CARRIES:
        if any(same_op(e.name, mc) and e.promoted for e in ctx.state.squad or []):
            continue                                     # already 精二: nothing to promote
        hit = next((c for c in rp.cards if c.name and same_op(base_name(c.name), mc) and not c.lacking_hope
                    and not getattr(c, "random_direct", False) and (bool(c.promoted) or in_squad(ctx, mc))
                    and (hope_now is None or (c.hope or 0) <= hope_now)), None)
        if hit is not None:
            return ("recruit", hit), f"主C {mc} 精二（希望{hit.hope}）→ 先招（用户 2026-11-12「有精二杰哥招杰哥」）", \
                ["USER-RR-MAINC-E2", "R-R-01"]
    ranked = rank_recruit_cards(rp, ctx)
    good = [r for r in ranked if r[1] > 0]
    keep_ok = rp.keep_xy is not None and (rp.kept is None or rp.keep_cap is None or rp.kept < rp.keep_cap)
    blocked_core = [r for r in ranked if r[1] <= 0 and "R-R-02" in r[3]]

    initial = _is_initial(ctx)

    def promo(r) -> bool:
        return is_promotion_card(ctx, r[0], initial)

    def rar(r) -> Optional[int]:
        # ark #34: the card's own 星级 (name or colour band) when ark gives it, else the operator tables
        cr = getattr(r[0], "rarity", None)
        return cr if isinstance(cr, int) else rarity(ctx, r[0].name)

    # LRG #21 order (user 11-10 22:05, replaces #17/#17b): promotions worth it (main C / 机械师 / T0-T1 / #15 0-hope)
    # and ① recommended 6★ (rank_as_6star counts; unknown rarity = the old rule) when they are a real pick
    strong = [r for r in good if r[1] + 0.5 * (r[0].hope or 0) >= STRONG_PICK
              and (promo(r) or rar(r) in (6, None) or rank_as_6star(ctx, r[0].name))]
    norwell = next((r for r in good if base_name(r[0].name) == recruit_systems.FIRST_FIVE_STAR_MEDIC
                    and not r[0].temp and not promo(r) and not initial), None)
    wujiu = next((r for r in strong if base_name(r[0].name) == "乌啾" and not promo(r)), None)
    if norwell and norwell in strong:
        strong.remove(norwell)
    if wujiu:
        strong.remove(wujiu)
    if strong:
        c, s, why, cites = strong[0]
        return ("recruit", c), f"{why}（分 {s:.0f}）", cites + ["LIVE_RUN_GAPS#21"]
    # user 2026-11-12 09:55 (the order, verbatim): 「强力六星精二=强力六星招募>临时招募的优先级>职业里有强力六星干员但是
    # 还没有招募，可以选择存券优先级更高 > 强力五星，四星精二>免费四星 > 免费三星」.  ① was `strong` above.
    _ban = ("黑键", "异客")
    if GAP_JN03_ON:
        # GAP-JN-03 (living小唯 BV1jnWz6vEpu 1:29:51 重装券 page: 古米 0 first, the pilot scrolled right first and then
        # took 泡泡 from a page without 古米): a strong low-star (①b) on THIS page is taken before paging on
        _sl0 = _strong_low_pick(rp, ranked, ctx, promo)
        if _sl0 is not None:
            return ("recruit", _sl0), f"{base_name(_sl0.name)} 是强力低星（用户 11-12 10:10）→ 和强力六星同级，先于临时", \
                ["USER-RR-ORDER", "USER-RR-STRONG-LOW", "#21", "GAP-JN-03"]
    # see every page before deciding below ① (run 13: the 0-hope 4★ sat further right)
    returning = (ctx.state.flags or {}).get("recruit_back", 0) or 0
    revisiting_medic = returning and any(base_name(c.name) in ("乌啾", "诺威尔") for c in rp.cards)
    if getattr(rp, "more_drag", False) and not revisiting_medic and int((ctx.state.flags or {}).get("recruit_scrolls", 0) or 0) < 4:
        return ("scroll", None), "这一页没有高优先级的人 → 先往右翻看完所有干员（找临时 / 强力六星 / 0 希望的）",             ["USER-RR-NEVER-GIVEUP", "#21"]
    seen = (ctx.state.flags or {}).get("recruit_seen") or {}
    previous_wu = seen.get("乌啾") or {}
    back_for_wu = (not any(base_name(c.name) == "乌啾" for c in rp.cards) and not in_squad(ctx, "乌啾")
                   and isinstance(previous_wu.get("score"), (int, float)) and isinstance(previous_wu.get("hope"), int)
                   and previous_wu["score"] + .5 * previous_wu["hope"] >= STRONG_PICK
                   and isinstance(hope_now, int) and hope_now >= previous_wu["hope"] and returning < 6)
    if norwell and wujiu:
        return ("recruit", norwell[0]), "五星医疗优先诺威尔，其次乌啾", ["USER-MEDIC-ORDER"]
    if wujiu:
        return ("recruit", wujiu[0]), "能招的强六星已看过，选攻略推荐的五星医疗乌啾", ["USER-MEDIC-ORDER", "R-R-10"]
    if back_for_wu:
        return ("scroll_back", None), "回前页招攻略推荐的五星医疗乌啾", ["USER-MEDIC-ORDER"]
    # ①b user 2026-11-12 10:10 「为啥这次又招三星了，明明古米非常好的」: low-star operators the user / guides rate as
    # strong (hope.user_strong_low) rank WITH a strong 6★ — above a temporary (古米: Benren 重装新典训留给古米, 三结局一人卡检查点)
    strong_low = list(pdget(ctx, "hope.user_strong_low", None) or ["古米"])
    hope_now = rp.hope if rp.hope is not None else ctx.state.hope
    sl = [r for r in ranked if any(same_op(r[0].name, n) for n in strong_low) and not promo(r)
          and not getattr(r[0], "temp", False) and not in_squad(ctx, base_name(r[0].name)) and not r[0].lacking_hope
          and (hope_now is None or (r[0].hope or 0) <= hope_now)]
    if sl:
        c = sl[0][0]
        return ("recruit", c), f"{base_name(c.name)} 是强力低星（用户 11-12 10:10）→ 和强力六星同级，先于临时",             ["USER-RR-ORDER", "USER-RR-STRONG-LOW", "#21"]
    # v10 P42 (user 11-12 09:15, overlay 92 start.opening_user_override.opening_followups): the opening's follow-up
    # (深海色 on the first 辅助 ticket when the combo had no 辅助) ranks above a temporary, until recruited
    try:
        from bfpilot import policy_opening as _pop
        ovf = _pop._user_opening(ctx)
    except Exception:                                   # noqa: BLE001
        ovf = None
    fups = ((ovf or {}).get("opening_followups") or (pdget(ctx, "start.opening_followups", None) if ovf else None)
            or {})
    for fname, ent in fups.items():
        if not isinstance(ent, dict) or ent.get("priority") != "above_temp" or in_squad(ctx, fname):
            continue
        if cls and ent.get("ticket") and cls != ent.get("ticket"):
            continue
        hitf = next((c for c in rp.cards if c.name and same_op(base_name(c.name), fname) and not c.lacking_hope
                     and not getattr(c, "temp", False)
                     and (hope_now is None or (c.hope or 0) <= hope_now)), None)
        if hitf is not None:
            return ("recruit", hitf), (f"开局后续: {fname}（{ent.get('ticket')}券，先于临时；{ent.get('cite') or '用户 11-12'}）"), \
                ["USER-OPENING-FOLLOWUP", "USER-OPENING-20261112"]
        svf = ((ctx.state.flags or {}).get("recruit_seen") or {}).get(fname)
        if isinstance(svf, dict) and isinstance(svf.get("hope"), int) \
                and (hope_now is None or svf["hope"] <= hope_now) \
                and int((ctx.state.flags or {}).get("recruit_back", 0) or 0) < 6:
            return ("scroll_back", None), f"开局后续 {fname} 在前面那页（希望{svf['hope']}）→ 往回翻去招", \
                ["USER-OPENING-FOLLOWUP", "#21"]
    # ② a temporary (0 希望).  user 2026-11-12 10:12/10:14: 「临时招募通常出现在第一个位置，后面的那些都不是」 /
    # 「免费四星比任何一个三星都强」 — the real 临时招募 is the special first-slot offer (淬羽赫默(临时) Lv80 …); the
    # 预备干员-X(临时) further down are 3★ reserve operators and fall to the ⑥ 3★ tier
    temps = [r for r in ranked if getattr(r[0], "temp", False) and (r[0].hope or 0) == 0 and not promo(r)
             and not base_name(r[0].name).startswith("预备干员")
             and not in_squad(ctx, base_name(r[0].name))
             and not any(same_op(r[0].name, x) for x in _ban) and not getattr(r[0], "random_direct", False)]
    if not temps:
        # user 2026-11-13 run 24 F4: the 临时 card sat on page 1, the pick was made on page 4 → go back for it
        seen_t = (ctx.state.flags or {}).get("recruit_seen") or {}
        here_t = {base_name(x.name) for x in rp.cards if x.name}
        bt = [n for n, sv in seen_t.items() if isinstance(sv, dict) and sv.get("temp") and sv.get("hope") == 0
              and n not in here_t and not n.startswith("预备干员") and not in_squad(ctx, n)
              and not any(same_op(n, x) for x in _ban)]
        if bt and int((ctx.state.flags or {}).get("recruit_back", 0) or 0) < 6:
            return ("scroll_back", None), f"前面那页有临时招募 {bt[0]}（0 希望）→ 往回翻去招（用户 11-13「有临时招募，招临时招募」）",                 ["USER-RR-TEMP", "USER-RR-ORDER", "#21"]
    if temps:
        c = temps[0][0]
        return ("recruit", c), f"没有强力六星 → 招临时干员 {c.name}（0 希望，用户 11-12 09:55 顺序②）",             ["USER-RR-ORDER", "USER-RR-TEMP", "#21"]
    # ②b user 2026-11-13 (run 24 F1 先锋券 stored although 冬时(进阶) 1 希望 and 豆苗 0 希望 were on the list):
    #   「可以精二冬时也可以选桃金娘，你这次为什么存券了」 + 「你进三层之前最好要有精二」 → before storing:
    #   - no E2 yet: promote an operator already in the squad (cheapest hope);
    #   - a guide-rated free 4★ (on the pick lists, or ranked ≥ GOOD_FREE4 like 豆苗 先锋二抓 on 多边).
    #   Both compared over every page of this list; go back for one seen on an earlier page.
    seen_b = (ctx.state.flags or {}).get("recruit_seen") or {}
    here_b = {base_name(x.name) for x in rp.cards if x.name}
    back_n = int((ctx.state.flags or {}).get("recruit_back", 0) or 0)

    def _afford(h) -> bool:
        return isinstance(h, int) and (h == 0 if hope_now is None else h <= hope_now)

    if e2_count(ctx) == 0:
        # user 2026-11-13 「同时精二也是机械师优先精二」: 机械师 first among the promotions, then the cheapest
        pro = sorted((r for r in ranked if r[0].promoted and in_squad(ctx, base_name(r[0].name))
                      and not r[0].lacking_hope and _afford(r[0].hope)),
                     key=lambda r: (not same_op(base_name(r[0].name), "机械师"), r[0].hope or 0))
        if pro:
            c = pro[0][0]
            return ("recruit", c), (f"队里还没有精二（用户 11-13「进三层之前最好要有精二」）→ 精二队里的 {base_name(c.name)}"
                                    f"（希望{c.hope}），不存券"), ["USER-RR-E2-FIRST", "USER-RR-ORDER", "#21"]
        bp = [n for n, v in seen_b.items() if isinstance(v, dict) and v.get("promoted") and n not in here_b
              and in_squad(ctx, n) and _afford(v.get("hope"))]
        if bp and back_n < 6:
            return ("scroll_back", None), f"前面那页有 {bp[0]}(进阶)（希望{seen_b[bp[0]].get('hope')}）：队里还没有精二 → 往回翻去精二它",                 ["USER-RR-E2-FIRST", "#21"]

    def _good4(name: str, score) -> bool:
        return bool(recommended(ctx, name)) or (isinstance(score, (int, float)) and score >= GOOD_FREE4)

    dp_vanguards = ("桃金娘", "冬时")
    needs_dp = (ctx.state.floor in (1, 2, 3) and cls == "先锋"
                and not any(in_squad(ctx, name) for name in dp_vanguards))

    def free4_key(name, score, level, synergy):
        # BV1iZknzGEVJ 先锋段：同等练度、藏品适配时，优先补回费。
        return (_good4(name, score) or synergy, level if isinstance(level, int) else -1,
                synergy, needs_dp and name in dp_vanguards)

    def visible_key(row):
        card, score, _, cites = row
        lvl = card.level
        if not isinstance(lvl, int):
            # USER-MB-NORWELL-20261127 (session step 1540): the left detail panel hid 清流 / 褐果's Lv60 → read it from the
            # earlier page instead of ranking the card as level-unknown (it went back for 清流 Lv60, then took 苏苏洛 Lv1)
            prev = seen_b.get(base_name(card.name))
            same = isinstance(prev, dict) and bool(prev.get("promoted")) == bool(card.promoted)
            lvl = prev.get("level") if same else None
        return free4_key(base_name(card.name), score, lvl, "C03-03/15" in cites)

    def seen_key(entry):
        name, seen = entry
        return free4_key(name, seen.get("score"), seen.get("level"), bool(seen.get("relic_match")))

    # user 2026-11-13 (later the same morning): 「不招五星六星的前提下，有免费四星先招免费四星，攻略里提到的四星优先」
    #   → ANY free 4★ beats storing (not only guide-rated); guide-rated first, then the higher level, then score
    g4 = [r for r in ranked if r[0].hope == 0 and rar(r) == 4 and not promo(r) and not getattr(r[0], "temp", False)
          and not in_squad(ctx, base_name(r[0].name)) and not any(same_op(r[0].name, x) for x in _ban)]
    g4.sort(key=visible_key, reverse=True)
    b4 = [(n, v) for n, v in seen_b.items() if isinstance(v, dict) and v.get("hope") == 0 and n not in here_b
          and not v.get("temp") and not v.get("promoted") and not n.startswith("预备干员")
          and (v.get("rarity") if isinstance(v.get("rarity"), int) else rarity(ctx, n)) == 4
          and not in_squad(ctx, n) and not any(same_op(n, x) for x in _ban)]
    if g4:
        best_here_g = visible_key(g4[0])
        b4 = [entry for entry in b4 if seen_key(entry) > best_here_g]
    b4.sort(key=seen_key, reverse=True)
    if b4 and back_n < 6:
        n, v = b4[0]
        return ("scroll_back", None), (f"前面那页有更好的免费四星 {n}（{'攻略推荐' if _good4(n, v.get('score')) else '免费'}、"
                                       f"Lv{v.get('level') or '?'}）→ 往回翻去招，不存券"), ["USER-RR-GOOD4", "#21"]
    if g4:
        c = g4[0][0]
        tag = "攻略推荐的免费四星" if _good4(base_name(c.name), g4[0][1]) else "免费四星"
        return ("recruit", c), (f"{tag} {base_name(c.name)}（{g4[0][2]}）→ 招，不存券"
                                f"（用户 11-13「有免费四星先招免费四星，攻略里提到的四星优先」）"), ["USER-RR-GOOD4", "USER-RR-ORDER", "#21"]
    # ③ store the ticket: a strong 6★ of this class is on the list (this page / pages seen) but the hope is short,
    #   or the main carry's E2 needs the hope (R-R-02)
    if keep_ok:
        seen = (ctx.state.flags or {}).get("recruit_seen") or {}
        hope_now = rp.hope
        cand = [(c.name, c.hope) for c in rp.cards] + [(n, (d or {}).get("hope")) for n, d in seen.items()]
        want6 = sorted({base_name(n) for n, h in cand
                        if n and "(临时)" not in n and "(进阶)" not in n
                        and rarity(ctx, base_name(n)) == 6 and not in_squad(ctx, base_name(n))
                        and (recommended(ctx, base_name(n)) or rank_as_6star(ctx, base_name(n)))
                        and isinstance(h, int) and hope_now is not None and h > hope_now})
        if blocked_core:                             # R-R-02: store the ticket for a main carry's E2
            return ("keep", None), f"{blocked_core[0][2]} → 存券不出人", ["R-R-02"] + blocked_core[0][3]
    # ④ a strong 5★ (named by the manual / guides) or a 4★ E2 promotion
    rec5 = [r for r in good if not promo(r) and rar(r) == 5 and recommended(ctx, r[0].name)
            and "R-R-12" not in r[3] and recruit_systems.LATE_CITE not in r[3]]
    pro4 = [r for r in good if promo(r) and rar(r) == 4]
    if not pro4 and keep_ok:
        # v10 P65 (user 11-12 09:55 order 「强力五星、四星精二 > 免费四星」 + 11-13 「就不要存券了」): a 4★ squad member's
        # 精二 the hope pays for comes before storing the ticket, even when R-R-01 scored it 0
        pro4 = [r for r in ranked if promo(r) and rar(r) == 4 and in_squad(ctx, base_name(r[0].name))
                and not r[0].lacking_hope and isinstance(r[0].hope, int)
                and (hope_now is None or r[0].hope <= hope_now)]
    if rec5 or pro4:
        c, s, why, cites = (rec5 or pro4)[0]
        if MJ_GAP02_ON and not rec5 and s <= 0:
            # GAP-MJ-02 (丶明久 BV1uK4u6LEL1 R09 / R10 `006577000` / `007353000`): this 4★ member's 精二 comes from the
            # P65 fallback (user order ④ 「四星精二 > 免费四星」 + 11-13 「就不要存券了」), not from R-R-01 — R-R-01's own
            # 「不花希望进阶」 text contradicted the pick
            nm = base_name(c.name)
            return ("recruit", c), (f"顺序④ 四星精二：队里的四星 {nm}（进阶，希望{c.hope}）→ 精二它，不存券"
                                    f"（用户 11-12 09:55 顺序④「四星精二 > 免费四星」+ 11-13「就不要存券了」；"
                                    f"R-R-01 不加分：{why}）"), \
                ["USER-RR-ORDER", "USER-RR-PRO4", "GAP-MJ-02", "LIVE_RUN_GAPS#17b", "#21"]
        return ("recruit", c), f"顺序④ 强力五星 / 四星精二 {why}（分 {s:.0f}）",             cites + ["USER-RR-ORDER", "LIVE_RUN_GAPS#17b", "#21"]
    # v10 P65 (user 11-13 「…就不要存券了」 overrides 11-12 ③): an unaffordable strong 6★ seen somewhere is a reason to
    # store only after ④ (a guide 5★ / a 4★ 精二) — R-R-02 (blocked_core) stays above
    if keep_ok:
        seen = (ctx.state.flags or {}).get("recruit_seen") or {}
        hope_k = rp.hope
        cand = [(c.name, c.hope) for c in rp.cards] + [(n, (d or {}).get("hope")) for n, d in seen.items()]
        want6 = sorted({base_name(n) for n, h in cand
                        if n and "(临时)" not in n and "(进阶)" not in n
                        and rarity(ctx, base_name(n)) == 6 and not in_squad(ctx, base_name(n))
                        and (recommended(ctx, base_name(n)) or rank_as_6star(ctx, base_name(n)))
                        and isinstance(h, int) and hope_k is not None and h > hope_k})
        second_vanguard = (not initial and cls == "先锋" and "文明开化" in (ctx.state.squad_name or "")
                           and any(ticket_class(str(t)) == "先锋" for t in ctx.state.stored_tickets or [])
                           and any(r[0].hope == 0 and rar(r) == 3 and not promo(r) for r in good))
        if want6 and not second_vanguard:
            return ("keep", None), (f"这个职业有强力六星 {'/'.join(want6[:3])} 还没招、希望不够 → 先存券"
                                    f"（用户 11-12 09:55 顺序③，排在④之后: 用户 11-13）"), \
                ["USER-RR-ORDER", "USER-RR-STORE6", "R-R-02"]
    # Early on, keep the normal core, promotion, free four-star and reserve priorities.
    if (ctx.state.floor or 0) < recruit_systems.LATE_FLOOR:
        fallback = recruit_systems.named_pick(rp, ctx)
        if fallback:
            return fallback
    # ⑤ a free 4★ (recommended first), ⑥ a free 3★
    for star, tag in ((4, "⑤ 免费四星"), (3, "⑥ 免费三星")):
        reserve = lambda r: base_name(r[0].name).startswith("预备干员")       # noqa: E731 - 3★ reserve (临时)
        free = [r for r in ranked if (r[0].hope or 0) == 0 and r[0].hope is not None
                and (rar(r) == star or (star == 3 and reserve(r)))
                and not promo(r) and (not getattr(r[0], "temp", False) or reserve(r))
                and not in_squad(ctx, base_name(r[0].name))
                and not any(same_op(r[0].name, x) for x in _ban) and "R-R-12" not in r[3]]
        # user 2026-11-13 (run 23 F2 杜宾): 「优先招募四星里等级最高的」 → highest level first (an unread level last),
        # then guide-recommended, then score; a higher-level free one seen on an earlier page → go back for it
        # user 2026-11-13 (run 23 F1 炎熔 / F2 杜宾): 「有免费四星招募四星，比如卡达…四星里面招募等级最高的或者攻略推荐的，
        # 比如古米」 → guide-recommended first, then the highest level (unread level last), then score — compared over
        # every page seen on this list, not only the current one (炎熔 3★ was taken on the last page while 卡达 Lv60
        # was two pages back)
        lv = lambda lvl: lvl if isinstance(lvl, int) else -1                   # noqa: E731
        fkey = lambda name, lvl: (bool(recommended(ctx, name)), lv(lvl))       # noqa: E731
        free.sort(key=lambda r: (not recommended(ctx, r[0].name), -lv(r[0].level), -r[1]))
        seen = (ctx.state.flags or {}).get("recruit_seen") or {}
        here = {base_name(x.name) for x in rp.cards if x.name}
        best_here = fkey(free[0][0].name, free[0][0].level) if free else None
        back = sorted(((n, v) for n, v in seen.items() if isinstance(v, dict) and v.get("hope") == 0
                       and n not in here and not v.get("temp") and not n.startswith("预备干员")
                       and (v.get("rarity") if isinstance(v.get("rarity"), int) else rarity(ctx, n)) == star
                       and not in_squad(ctx, n)
                       and not any(same_op(n, x) for x in _ban)
                       and (best_here is None or fkey(n, v.get("level")) > best_here)),
                      key=lambda kv: tuple(-x for x in fkey(kv[0], kv[1].get("level"))))
        if back and int((ctx.state.flags or {}).get("recruit_back", 0) or 0) < 6:
            n, v = back[0]
            tag2 = "攻略推荐、" if recommended(ctx, n) else ""
            return ("scroll_back", None), (f"前面那页有更好的免费{'四' if star == 4 else '三'}星 {n}（{tag2}Lv{v.get('level') or '?'}）"
                                           f"→ 往回翻去招（用户 11-13「四星里招等级最高的或攻略推荐的」）"), \
                ["USER-RR-FREE4-LV", "USER-RR-ORDER", "#21"]
        if free:
            c = free[0][0]
            return ("recruit", c), f"顺序{tag} {c.name}（0 希望，用户 11-12 09:55）",                 ["USER-RR-ORDER", "USER-RR-FREE4", "#21"]
    kz = pdget(ctx, "hope.corn_rule.keep_vs_zero_4star", None)
    if keep_ok and isinstance(kz, dict):             # X1b: ≥2 回声玉米 → a 0-hope 4★ beats storing (inside ④ only)
        val, _ = cond(kz.get("if") or "corn_count>=2", build_vars(ctx), cond_funcs(ctx))
        zero4 = [r for r in good if r[0].hope == 0 and not promo(r) and rar(r) == 4]
        if val is True and zero4:
            c = zero4[0][0]
            return ("recruit", c), f"持 ≥2 根回声玉米 → 招 0 希望四星 {c.name}（每招一人每根玉米 +3），不存券", \
                ["R-R-03", "#21", "hope.corn_rule"]
    if keep_ok:                                      # ④ keep the ticket
        why = ("页面上只有低价值的人（最好 " + f"{good[0][0].name} {good[0][1]:.0f}）" if good else "没有值得花希望的人")
        return ("keep", None), f"{why} → 存券不出人", ["R-R-02", "R-R-01", "#21"]
    zero = [r for r in good if r[0].hope == 0 and not promo(r) and rar(r) in (4, None)]
    if zero:                                         # ④ … or a 0-hope 4★
        c = zero[0][0]
        return ("recruit", c), f"没有想要的人也不能存券 → 拿 0 希望的 {c.name}（0 希望四星，不浪费券）", \
            ["R-R-02", "R-R-01", "#21"]
    free4 = free_4star_fallback(rp, ctx)
    if free4 is not None:                            # ④ a 0-hope 4★ whose table condition failed is still free
        return ("recruit", free4), (f"没有想要的人也不能存券 → 拿 0 希望的四星 {free4.name}（表里的条件不成立，"
                                    f"但 0 希望不花资源，比放弃这张券好）"), ["R-R-02", "R-R-01", "#21", "LIVE_RUN_GAPS#21"]
    # user 2026-11-11 (run 13): 「永远不要放弃机会，宁可招四星三星」→ never give the ticket up: 0-hope anyone (3★ too),
    # else the cheapest card the current hope can pay for
    hope_now = ctx.state.hope
    # user 2026-11-12 23:30 「五星除非攻略里需要的，其他都不要招募」(run 22 崖心 for 2 hope): a 5★ is only ever recruited
    # when the guides rank it (score > 0); the never-give-up fallback never takes one
    ok_cards = [r for r in ranked if not promo(r) and not any(same_op(r[0].name, x) for x in _ban)
                and rarity(ctx, base_name(r[0].name)) != 5        # guide-named 5★ are taken earlier (order ④)
                and not in_squad(ctx, base_name(r[0].name))
                and not getattr(r[0], "random_direct", False) and r[0].hope is not None
                and (hope_now is None and r[0].hope == 0 or hope_now is not None and r[0].hope <= hope_now)]
    if not ok_cards:
        # run 16 (2026-11-11): the 0-hope cards were on an earlier page (梓兰 / U-Official / PhonoR-0) → go back
        seen = (ctx.state.flags or {}).get("recruit_seen") or {}
        back = [n for n, v in seen.items() if isinstance(v, dict) and v.get("hope") is not None
                and (hope_now is None and v["hope"] == 0 or hope_now is not None and v["hope"] <= hope_now)
                and not any(same_op(n, x) for x in _ban) and not in_squad(ctx, n)
                and rarity(ctx, n) != 5]                          # 五星只招攻略点名的 (user 2026-11-12 23:30)
        if back and int((ctx.state.flags or {}).get("recruit_back", 0) or 0) < 6:
            back.sort(key=lambda n: (not seen[n].get("temp"), seen[n]["hope"] > 0,
                                     {4: 0, 3: 1}.get(rarity(ctx, n), 2), seen[n]["hope"]))
            return ("scroll_back", None), f"前面那页有 {back[0]}（希望{seen[back[0]]['hope']}）→ 往回翻去招",                 ["USER-RR-NEVER-GIVEUP", "#21"]
    if ok_cards:
        # user 2026-11-11 run 16: 「优先招募四星，四星如果要花希望才招募三星」 → 0-hope 4★, then 0-hope 3★, then the rest
        def _rk(r):
            rr = rarity(ctx, base_name(r[0].name))
            star = 0 if rr == 4 else 1 if rr == 3 else 2
            return (r[0].hope > 0, star, r[0].hope, -(r[1] if r[1] is not None else -99))
        ok_cards.sort(key=_rk)
        if getattr(rp, "mj2_f6", False):
            # VOD-MJ2-RT-01: last floor — an affordable 6★ (the dearest one) before the cheap ones
            six = [r for r in ok_cards if rarity(ctx, base_name(r[0].name)) == 6 and not getattr(r[0], "temp", False)]
            if six:
                c = max(six, key=lambda r: (r[0].hope, r[1] if r[1] is not None else -99))[0]
                return ("recruit", c), (f"{MJ2_RT01_FLOOR}层最后一层：希望留着也没用 → 招买得起的六星 {base_name(c.name)}"
                                        f"（希望{c.hope}）"), ["USER-RR-NEVER-GIVEUP", "#21"]   # + MJ2 cites (choose_recruit)
        c = ok_cards[0][0]
        return ("recruit", c), f"不放弃招募机会（用户 11-11「宁可招四星三星」）→ {c.name}（希望{c.hope}）",             ["USER-RR-NEVER-GIVEUP", "R-R-02", "#21"]
    why = "没有推荐的人、不能存券、四星要花希望 → 不招 (LRG#21)"
    if rp.giveup_xy and pdget(ctx, "hope.giveup_ticket_when_nothing", True) is not False:
        return ("skip", None), why, ["LIVE_RUN_GAPS#17", "LIVE_RUN_GAPS#21", "LRG-21", "#21"]
    return ("none", None), (f"按规则(#17/#21)这张券应放弃：没有推荐干员、不能存券、没有0希望四星。确认放弃请点「放弃」"
                            + (f"（最好的是 {good[0][0].name}）" if good else "")), ["#21", "H-07", "R-R-01"]


_PICK_KEYS = ("picked", "hope", "promotion", "promoted", "direct", "temp", "why", "cites", "initial", "retap")


def mj_rt01_drop_pick(rp, ctx, pend) -> str:
    """Recheck old VOD-MJ-RT-01 picks against account level and hope, independent of the chosen opening."""
    if not MJ_RT01_SCOPE_ON or pend is None or not pend.target or not same_op(base_name(pend.target), MJ_RT01_OP):
        return ""
    if "VOD-MJ-RT-01" not in (pend.data.get("cites") or []) or pend.data.get("promotion"):
        return ""
    view, _n = fd01_hope_view(rp, ctx)                 # the page hope may be the post-selection preview
    hope = view.hope if view is not None and view.hope is not None else ctx.state.hope
    blk = mj_rt01_block(ctx, hope, pend.data.get("hope"))
    if blk is None:
        return ""
    tgt = pend.target
    pend.target = ""
    pend.data = {k: v for k, v in pend.data.items() if k not in _PICK_KEYS}
    return (f"已选中的 {tgt} 是 VOD-MJ-RT-01 的选择，现在不适用（{blk}）→ 不确认招募，按当前页面重新选"
            f"（点别的卡会换掉选中，不另点取消）")


def decide_recruit(page, ctx) -> Decision:
    previous = pending_of(ctx, "recruit")
    timing_note = ""
    verified_temp = bool(previous and previous.data.get("temp") and any(
        c.temp and not c.suspect_ocr and same_op(c.name, previous.target) for c in page.payload.cards))
    if previous and previous.target and not recruit_systems.allows_name(
            ctx, base_name(previous.target), temporary=verified_temp):
        timing_note = recruit_systems.restriction(ctx, base_name(previous.target)) + "，不确认招募"
        previous.target = ""
        previous.data = {k: v for k, v in previous.data.items() if k in ("initial", "source", "cls", "ticket")}
    # ark #54: rp is a view with the full names read from 左侧详情 after an inspect tap; `doubt` = cards still unresolved
    rp, doubt, dz = recruit_doubt_view(page.payload, ctx)
    if dz is not None:
        return dz
    doubt_idx = {u[0] for u in doubt}
    pend = pending_of(ctx, "recruit")
    dropped = mj_rt01_drop_pick(rp, ctx, pend)
    if pend is not None and pend.target:
        tgt = pend.target
        card = next((c for c in rp.cards if same_op(c.name, tgt) and bool(c.promoted) == bool(pend.data.get("promoted"))), None) \
            or next((c for c in rp.cards if same_op(c.name, tgt)), None)
        if rp.detail_name and same_op(rp.detail_name, tgt):
            ci = next((i for i, c in enumerate(rp.cards) if c is card), None)
            if ci in doubt_idx:
                # ark #54: never 确认招募 while this card's name is doubtful → inspect it first (bounded, else STOP)
                return recruit_doubt_gate(page, rp, [u for u in doubt if u[0] == ci], ctx, None, pend, force=True)
            hope_cost = card.hope if card is not None and card.hope is not None else pend.data.get("hope")
            if hope_cost is None:
                return stop(f"已选中 {tgt}，但读不到希望花费，确认招募吗？", "希望花费未知", ["H-07", "R-R-01"])
            a = pick_or_build(page, ActKind.RECRUIT_CONFIRM, "确认招募", rp.confirm_xy, f"确认招募 {tgt}",
                              settle="ready 8", guards=["确认招募"], cost={"hope": int(hope_cost)})
            if a is None:
                return stop(f"已选中 {tgt}，但页面上没有「确认招募」按钮", "找不到确认按钮", ["H-07"])
            if a.cost.get("hope") != int(hope_cost):
                a = Action(**{**a.__dict__, "cost": {"hope": int(hope_cost)}, "safety": Safety.COSTLY})
            promoted_now = bool(pend.data.get("promoted")) or bool(pend.data.get("direct"))
            if pend.data.get("promotion"):
                memo = {"squad": _squad_update(ctx, tgt, promoted=True)}
            else:
                memo = {"squad": _squad_with(ctx, OperatorEntry(
                    name=base_name(tgt), promoted=True if promoted_now else (False if card and not card.suspect_ocr else None),
                    temp=bool(pend.data.get("temp")),
                    source="initial" if pend.data.get("initial") else pend.data.get("source", "recruit"),
                    skill=H12_FALLBACK.get(base_name(tgt)), joined_step=ctx.step))}
            if (ctx.state.flags or {}).get("pending_next_op_relic"):
                memo["flags.pending_next_op_relic"] = None       # X2: this recruit / promotion took the relic effect
            memo[f"flags.{DOUBT_FLAG}"] = {}                    # ark #54: this recruit page visit is over
            return act(a, pend.data.get("why", f"确认招募 {tgt}"), list(pend.data.get("cites", ["R-R-01"])),
                       clear_pending=True, memo=memo, expect=Expect(gone=["确认招募"]))
        if rp.detail_name and not same_op(rp.detail_name, tgt) and _ocr_tail_match(rp.detail_name, tgt):
            # live 2026-11-12 run 20 F3: card 「尾(临时)」, detail 「焰尾」 — the card OCR dropped the first glyph;
            # the detail panel is the truth → recruit by the detail name
            tgt = base_name(rp.detail_name)
            pend.target = tgt
        if rp.detail_name and not same_op(rp.detail_name, tgt):
            return stop(f"想招 {tgt}，但左侧详情是 {rp.detail_name}。要改招谁？", "选中的干员和意图不一致", ["H-07", "H-08"])
        if not rp.detail_name and pend.data.get("picked"):
            # LIVE_RUN_GAPS #54 (run 21 F1 Stormeye): a tap on the card's name line did not select it; the card's
            # 「招募」 label (≈48 px above the name) does.  Retry once there, then hand over.
            card = next((c for c in rp.cards if c.name and same_op(base_name(c.name), tgt) and c.xy), None)
            if card is not None and not pend.data.get("retap"):
                x, y = card.xy
                a = build_tap(ActKind.PICK_CARD, "招募", f"再点 {tgt} 卡片上的「招募」", (int(x), max(0, int(y) - 48)),
                              "ready 3")
                return act(a, f"点了 {tgt} 后没看到左侧详情 → 点卡片上的「招募」再试一次 (#54)", ["H-07"],
                           pending=Pending("recruit", tgt, {**pend.data, "retap": True}, ttl=3),
                           expect=Expect(kinds=[PageKind.RECRUIT]))
            return stop(f"点了 {tgt} 后没看到「左侧详情」，无法核对选中的是谁", "选中状态无法核对", ["H-07"])
    seen = dict((ctx.state.flags or {}).get("recruit_seen") or {})
    try:
        scores = {id(c): (s, "C03-03/15" in ct) for c, s, _w, ct in rank_recruit_cards(rp, ctx)}
    except Exception:                                 # noqa: BLE001 - scores only help the cross-page compare
        scores = {}
    for ci, c in enumerate(rp.cards):
        if ci in doubt_idx:
            continue                             # ark #54: never remember a card under a doubtful (short) name
        if c.name and c.hope is not None and not c.random_direct and not getattr(c, "suspect_ocr", False):
            prev = seen.get(base_name(c.name)) or {}
            if prev.get("promoted") and not c.promoted:
                continue                         # keep the (进阶) entry of an operator listed twice
            score, relic_match = scores.get(id(c), (None, False))
            lvl = c.level
            if lvl is None and bool(prev.get("promoted")) == bool(c.promoted):
                lvl = prev.get("level")          # USER-MB-NORWELL-20261127: a level hidden by the detail panel keeps the read one
            seen[base_name(c.name)] = {"hope": c.hope, "temp": bool(c.temp), "level": lvl,
                                       "rarity": getattr(c, "rarity", None), "promoted": bool(c.promoted),
                                       "score": score, "relic_match": relic_match}
    ctx.state.flags["recruit_seen"] = seen
    choice, reason, cites = choose_recruit(rp, ctx)
    if timing_note:
        reason, cites = f"{timing_note}；{reason}", ["USER-RECRUIT-STAGE", *cites]
    if dropped:
        reason, cites = f"{dropped}；{reason}", list(MJ_RT01_SCOPE_CITES) + [c for c in cites if c not in MJ_RT01_SCOPE_CITES]
    if doubt:
        g = recruit_doubt_gate(page, rp, doubt, ctx, lambda r: choose_recruit(r, ctx)[0], pend, base=choice)
        if g is not None:
            return g
    kind, card = choice
    alts = [Alternative(label=f"{c.name}(希望{c.hope})", score=s if s > 0 else None, why_not=w)
            for c, s, w, _ in rank_recruit_cards(rp, ctx)[:6] if card is None or c is not card]
    base_data = dict(pend.data) if pend is not None else {}
    if kind == "recruit":
        promotion = bool(card.promoted) and in_squad(ctx, card.name)
        a = pick_or_build(page, ActKind.PICK_CARD, card.name, card.xy, f"选 {card.name}(希望{card.hope})",
                          settle="ready 3", guards=doubt_guard(card))
        cls = base_data.get("cls") or _infer_class(ctx, rp.cards)
        direct = bool(card.promoted and not promotion) or (_is_initial(ctx) and _class_discount(ctx, class_of(ctx, card.name))
                                                          and rarity(ctx, card.name) == 6)
        data = {**base_data, "picked": True, "hope": card.hope, "promotion": promotion, "promoted": bool(card.promoted),
                # run 22 F4 (user): 险路尽头 recruits are NOT 精二 (赤刃明霄陈 showed Lv80 = 精一 cap) → computed value only
                "direct": direct, "temp": bool(card.temp), "cls": cls, "why": reason,
                "cites": cites,
                "initial": _is_initial(ctx)}
        return act(a, reason, cites, pending=Pending("recruit", base_name(card.name), data, ttl=3), alternatives=alts,
                   memo={"flags.recruit_scrolls": 0, "flags.recruit_back": 0, "flags.recruit_seen": {}},
                   expect=Expect(kinds=[PageKind.RECRUIT]))
    if kind == "scroll_back":
        b = int((ctx.state.flags or {}).get("recruit_back", 0) or 0)
        a = build_swipe("recruit_back", f"招募列表 往回翻 ({b + 1})")
        return act(a, reason, cites, memo={"flags.recruit_back": b + 1, "flags.recruit_seen": seen},
                   alternatives=alts, expect=Expect(kinds=[PageKind.RECRUIT]),
                   pending=Pending("recruit", pend.target if pend is not None else "", base_data, ttl=3))
    if kind == "scroll":
        n = int((ctx.state.flags or {}).get("recruit_scrolls", 0) or 0)
        return act(build_swipe("recruit_more", f"招募列表 往右翻 ({n + 1}/4)"), reason, cites,
                   memo={"flags.recruit_scrolls": n + 1, "flags.recruit_seen": seen}, alternatives=alts,
                   expect=Expect(kinds=[PageKind.RECRUIT]),
                   pending=Pending("recruit", pend.target if pend is not None else "", base_data, ttl=3))   # keep the ticket's pending alive while scrolling
    if kind == "keep":
        a = pick_or_build(page, ActKind.KEEP_TICKET, "把券存下来", rp.keep_xy, "把券存下来", settle="ready 3")
        if a is None:
            return stop("想存券但找不到「把券存下来」", reason, cites + ["H-07"])
        ticket = base_data.get("ticket") or (f"{base_data['cls']}招募券" if base_data.get("cls") else "")
        # LIVE_RUN_GAPS #74 (run 23 F1): the next recruit list (险路尽头 召集同伴) inherited this list's seen cards and
        # 4/4 forward scrolls → it never paged forward, scrolled back for a card that was not on it, then gave up
        return act(a, reason, cites, pending=Pending("ticket_keep", ticket, {"from": "recruit"}, ttl=3),
                   alternatives=alts, expect=Expect(kinds=[PageKind.TICKET_KEEP]),
                   memo={"flags.recruit_scrolls": 0, "flags.recruit_back": 0, "flags.recruit_seen": {},
                         f"flags.{DOUBT_FLAG}": {}})
    if kind == "skip" and rp.giveup_xy:
        # LRG #17 / #21: nobody recommended, the ticket cannot be stored, no 0-hope 4★ → do not recruit
        x, y = rp.giveup_xy
        a = Action(kind=ActKind.CANCEL, label="放弃这张券（没有推荐的人，不招）", target="放弃", xy=(x, y),
                   script=f"tap {x},{y}; ready 5", guards=["放弃"], safety=Safety.OK, rule="LIVE_RUN_GAPS#17")
        return act(a, reason, cites, pending=Pending("recruit_giveup", "", {"from": "recruit"}, ttl=2),
                   alternatives=alts, expect=Expect(gone=["确认招募"]), clear_pending=False,
                   memo={"flags.recruit_scrolls": 0, "flags.recruit_back": 0, "flags.recruit_seen": {},
                         f"flags.{DOUBT_FLAG}": {}})
    names = [f"{c.name}(希望{c.hope})" for c in rp.cards if not c.random_direct]
    return stop(f"招募页: {reason}。可招 {names}；放弃会丢掉这张券。怎么处理？", reason, cites, alternatives=alts)


def decide_recruit_done(page, ctx) -> Decision:
    rd = page.payload
    squad = list(ctx.state.squad or [])
    for n in rd.team or []:
        if not any(same_op(e.name, n) for e in squad):
            squad.append(OperatorEntry(name=base_name(n), temp="临时" in n, source="initial", joined_step=ctx.step,
                                       skill=H12_FALLBACK.get(base_name(n))))
    a = find_action(page, ActKind.ENTER_RUN)
    if a is None:
        xy = rd.enter_xy or T.FIXED_TAPS["recruit_done_enter"]
        a = build_tap(ActKind.ENTER_RUN, "进入探索", "进入探索", xy, "ready 15")
    return act(a, f"开局招募完成（队伍: {' '.join(rd.team) or '?'}），进入探索", ["R-S-11", "R-S-13"],
               memo={"squad": T.to_jsonable(squad)}, clear_pending=pending_of(ctx, "recruit") is not None)


def decide_ticket_keep(page, ctx) -> Decision:
    tk = page.payload
    pend = pending_of(ctx, "ticket_keep")
    if pend is not None:
        a = pick_or_build(page, ActKind.KEEP_TICKET, "确认留存", tk.ok_xy, "确认留存", settle="ready 5",
                          guards=["确认留存"])
        if a is None:
            return stop("存券弹窗没有「确认留存」按钮", "找不到确认", ["H-07"])
        if tk.kept is not None and tk.cap is not None and tk.kept >= tk.cap:
            return stop(f"已留存 {tk.kept}/{tk.cap}，存不下了。放弃这张券还是招人？", "存券已满", ["R-R-02", "H-07"])
        name = tk.ticket.split("(")[0] if tk.ticket else pend.target
        return act(a, f"存券 {name}（R-R-02: 留到险路尽头召集同伴一次招 + 精二）", ["R-R-02", "R-R-20"],
                   clear_pending=True, memo={"stored_tickets": list(ctx.state.stored_tickets or []) + [name]})
    if tk.cancel_xy is not None:
        a = pick_or_build(page, ActKind.CANCEL, "取消", tk.cancel_xy, "取消存券", settle="ready 3")
        return act(a, "没有存券意图却弹出存券弹窗 → 取消（DESIGN §6: 意外弹窗先取消）", ["H-07"])
    return stop("意外的存券弹窗，且没有取消按钮", "unexpected dialog", ["H-07"])


# ---- 险路尽头 干员特别招募 (R-F-21 ②, R-R-02/20) ----------------------------------------------------------
def choose_special_ticket(sp, ctx) -> tuple[Optional[Any], str, list[str]]:
    usable = [t for t in sp.tickets if t.xy is not None and not t.used]
    if not usable:
        return None, "没有留存的招募券", ["R-R-02"]
    v = build_vars(ctx)
    mc = v.get("main_c") or "维什戴尔"
    want = []
    mcls = class_of(ctx, mc)
    if mcls and not v.get("main_c_e2") and not in_squad(ctx, mc):
        want.append(mcls)
    want += [c for c in ticket_order(ctx) if c not in want]
    best = sorted(usable, key=lambda t: want.index(ticket_class(t.name)) if ticket_class(t.name) in want else 99)[0]
    return best, f"用存的 {best.name}（险路尽头招人直接精二；主C {mc} 的职业优先）", ["R-R-02", "R-R-20", "R-F-21"]


def decide_special_recruit(page, ctx) -> Decision:
    sp = page.payload
    pend = pending_of(ctx, "recruit")
    if pend is not None and pend.data.get("special_selected"):
        a = pick_or_build(page, ActKind.USE_TICKET, "去招募", sp.go_xy, "去招募", settle="ready 5", guards=["去招募"])
        if a is None:
            return stop("选了券但找不到「去招募」", "no go button", ["H-07"])
        data = {k: v for k, v in pend.data.items() if k != "special_selected"}
        data.update({"source": "special", "direct": True})
        stored = list(ctx.state.stored_tickets or [])
        tname = norm(pend.data.get("ticket"))
        for i, s in enumerate(stored):
            if norm(s) == tname or (tname and tname in norm(s)):
                del stored[i]
                break
        else:
            # VOD-QY-EV-01: a ticket synced from a page count has no class name (state.TICKET_PLACEHOLDER)
            from bfpilot import state as _S
            if _S.TICKET_PLACEHOLDER in stored:
                stored.remove(_S.TICKET_PLACEHOLDER)
        return act(a, f"用 {pend.data.get('ticket', '?')} 去招募", ["R-R-02", "R-R-20"],
                   pending=Pending("recruit", "", data, ttl=3), expect=Expect(kinds=[PageKind.RECRUIT]),
                   memo={"stored_tickets": stored})
    if sp.none_left or not sp.tickets:
        if sp.leave_xy is not None:
            a = pick_or_build(page, ActKind.LEAVE, "离开", sp.leave_xy, "离开特别招募", settle="ready 8")
            return act(a, "没有留存的招募券 → 离开", ["R-R-02"], clear_pending=pend is not None)
        return stop("干员特别招募: 没有留存的券，页面只剩「去招募」。怎么离开？", "no tickets, no leave button", ["H-07"])
    t, reason, cites = choose_special_ticket(sp, ctx)
    if t is None:
        return stop(f"干员特别招募: {reason}", reason, cites)
    a = pick_or_build(page, ActKind.USE_TICKET, t.name, t.xy, f"选 {t.name}", settle="ready 3")
    return act(a, reason, cites,
               pending=Pending("recruit", "", {"ticket": t.name, "cls": ticket_class(t.name), "special_selected": True,
                                               "source": "special"}, ttl=3))


# ==========================================================================================================
# 4. 先行一步 (R-N-01 / R-N-02)
# ==========================================================================================================
FS_NO_TEMP_ON = True        # test switch: run 30 F2 — 先行一步 never sends the temporary 机械师


def best_e1_six_star(ctx, exclude: tuple = ()) -> Optional[str]:
    """Best in-run E1 six-star in the squad (not hired, not away, not 予愿安洁莉娜), by DLC1 tier."""
    order = {"T0": 0, "T1": 1, "T2": 2, "T3": 3, "T4": 4}
    never = tuple(pdget(ctx, "special_nodes.forward_step.never_send", None) or ()) + NOT_TO_FORWARD
    mc = main_carry(ctx)
    cands = []
    for e in squad_entries(ctx, include_hired=False):
        n = base_name(e.name)
        t = six_star_tier(ctx, n)
        if (not t and rarity(ctx, n) != 6) or _run_e2(e) or e.away or any(same_op(n, x) for x in never + tuple(exclude)):
            continue
        if FS_NO_TEMP_ON and (_temporary(e) or getattr(e, "temp", False) and same_op(n, "机械师")):
            # run 30 F2 (2026-11-14): the support_temp 机械师 was picked as 「其他精一六星」 to send; the temporary /
            # 应急 机械师 is never a member (user 11-13 「临时的不算正式招募」)
            continue
        # LRG #27: main carries first; #29⑤: 洁 next; then the DLC tier (E1-strong ones a little later)
        key = -2.0 if same_op(n, mc) else (-1.0 if same_op(n, "予愿安洁莉娜") else
                                           order.get(t, 5) + (0.5 if any(same_op(n, s) for s in E1_STRONG) else 0))
        cands.append((e.promoted is not False, key, n))
    cands.sort()
    return cands[0][2] if cands else None


def fs_sendable(ctx) -> bool:
    """2026-11-15 GUIDE-RECHECK GR-MR028 (macroplan.GR_MR028_ON): a formal 机械师 that is not E2 yet, or any formal E1
    6★ (best_e1_six_star: never hired / temporary / away / 予愿安洁莉娜), could be sent by the user's 先行一步 order — then
    the 文明开化 MR-028 / MR-029 (先行一步 −30) no longer apply."""
    for e in squad_entries(ctx, include_hired=False):
        if same_op(base_name(e.name), "机械师") and not _run_e2(e) and not getattr(e, "temp", False) \
                and not _temporary(e):
            return True
    return best_e1_six_star(ctx) is not None


def best_e1_useful_5star(ctx) -> Optional[str]:
    """LRG #27 / #29⑤: when no E1 6★ is left, a formal non-E2 5★ that the tables name as useful (operator_tiers
    first/second, cond with a true 'if', or hope.useful_5star without a table entry); 'low' 5★ are not worth it."""
    v = build_vars(ctx)
    cands = []
    for e in squad_entries(ctx, include_hired=False):
        n = base_name(e.name)
        if e.promoted or e.away or e.temp or rarity(ctx, n) != 5:
            continue
        _, ent = tier_entry(ctx, n)
        if ent is not None:
            tier = ent.get("tier")
            if tier == "cond":
                val, _ = cond(ent.get("if"), v, cond_funcs(ctx)) if ent.get("if") else (False, None)
                if val is not True:
                    continue
            elif tier not in ("first", "second"):
                continue
            cands.append((-TIER_SCORE.get(tier, 10.0), n))
        elif useful_5star(ctx, n):
            cands.append((0.0, n))
    cands.sort()
    return cands[0][1] if cands else None


def _low_star_member(ctx) -> Optional[str]:
    cands = []
    for e in squad_entries(ctx, include_hired=False):
        n = base_name(e.name)
        if any(same_op(n, x) for x in MAIN_CARRIES + ("机械师",)):
            continue
        r = rarity(ctx, n)
        if e.away or r == 6 or rank_as_6star(ctx, n):
            # LRG #27 (verify 2026-11-11): an E1 6★ (or a 6★-ranked 乌啾) goes to 树的内部 for its E2, never to the
            # 源头 errand as the 'low-star' member (结局Ⅲ: 赤刃明霄陈 was sent to 源头 when no low star was left)
            continue
        cands.append((0 if e.temp else 1, 0 if r is None or r < 6 else 1, n))
    cands.sort()
    return cands[0][2] if cands else None


FS_BATTLE_WORDS = ("作战", "据点", "狭路", "恶敌", "追猎", "凶戾", "紧急", "奇境", "理想源")
# USER-NO6-20261127: 「未知的凶戾」 was missing → step 1658 read the plan (…→ 未知的凶戾 → 险路尽头) as battle-free and sent the
# only 6★ 予愿安洁莉娜; forward_step_option now also asks no_six_guard.forward_send_block for every rule's pick


def rest_floor_no_battle(ctx) -> Optional[bool]:
    """user 2026-11-13: the committed floor plan's legs not done yet contain no battle node (the operator sent to
    先行一步 is away until the next floor starts).  None when there is no plan for this floor."""
    fp = (ctx.state.flags or {}).get("floor_plan")
    if not isinstance(fp, dict) or fp.get("floor") != ctx.state.floor:
        return None
    mem = (ctx.state.floors or {}).get(str(ctx.state.floor))
    nodes = getattr(mem, "nodes", None) or (mem.get("nodes") if isinstance(mem, dict) else None) or {}

    def done(cell) -> bool:
        n = nodes.get(f"{cell[0]},{cell[1]}") if cell else None
        return bool(getattr(n, "visited", None) if not isinstance(n, dict) else n.get("visited"))
    left = [lg for lg in fp.get("legs") or [] if not done(lg.get("dst"))]
    if not any(any(w in str(lg.get("label") or "") for w in FS_BATTLE_WORDS) for lg in left):
        return True
    # USER-NO6-20261127 「能在送走最后六星后用现有零件走完安全路线的情况允许派人」: the committed plan fights, but the
    # floor still has a battle-free way out (memory + carried movers, reserves released) — the no-6★ guard re-plans onto it
    try:
        from bfpilot import no_six_guard as _NG
        ok, _why = _NG.battle_free_exit(ctx)
    except Exception:                                  # noqa: BLE001 - cannot tell → as before (a fight is left)
        ok = None
    return ok is True


def best_e1_four_star(ctx) -> Optional[str]:
    cands = []
    for e in squad_entries(ctx, include_hired=False):
        n = base_name(e.name)
        if e.promoted or e.away or e.temp or rarity(ctx, n) != 4:
            continue
        cands.append((not recommended(ctx, n), n))
    cands.sort()
    return cands[0][1] if cands else None


def _is_six_star(ctx, name: str) -> bool:
    n = base_name(name)
    return rarity(ctx, n) == 6 or six_star_tier(ctx, n) is not None


def keep_only_e2_carry(ctx, op: Optional[str]) -> Optional[str]:
    """User 2026-11-14 「Yes, keep the carry」 (VOD-TN-DS-01 / Q-TN-01, overlay 89m): 先行一步 never sends the team's
    ONLY formal E2 carry.  Returns the reason to keep `op` (→ the next rule in the usual order), else None.
    `op` counts when it is a formal member (policy_ops._temporary: 应急 / support_temp / hired are never formal), in-run
    E2 (promoted True; None = unknown = not E2, as is_e2) and carry-grade (6★, the main C, 机械师); it is kept when no
    OTHER formal, present (not away) E2 6★ is in the squad.  Temporaries never count as that second E2 either.
    An E1 机械师 is not an E2 carry: 「机械师优先」 (USER-FS-MECH) still sends him to come back E2."""
    cfg = pdget(ctx, FS_KEEP_CARRY_KEY, None)
    if not op or not isinstance(cfg, dict) or not cfg.get("enabled", True):
        return None
    e = find_member(ctx, op)                      # formal entries only
    if not _run_e2(e):
        return None
    n = base_name(e.name)
    mc = main_carry(ctx, ctx.vars or {})
    if not (_is_six_star(ctx, n) or same_op(n, mc) or same_op(n, "机械师")
            or any(same_op(n, x) for x in MAIN_CARRIES)):
        return None
    others = [base_name(x.name) for x in ctx.state.squad or []
              if x is not e and not x.away and not _temporary(x) and _run_e2(x) and _is_six_star(ctx, x.name)
              and not same_op(x.name, n)]
    if others:
        return None
    role = "主C" if same_op(n, mc) else ("机械师" if same_op(n, "机械师") else "精二六星")
    return (f"{n}（{role}）是队里唯一的正式精二主力（没有第二个正式精二六星；临时 / 应急 / 助战不算）→ 不派，"
            f"按顺序派下一个（用户 2026-11-14 Yes, keep the carry）")


def forward_step_option(ctx) -> tuple[str, Optional[str], str, list[str]]:
    """(option text, operator to send | None, reason, cites) for 未涉足之树 / 先行一步 (R-N-01)."""
    v = build_vars(ctx)
    # user 2026-11-13 「先行一步一定是机械师优先，其次是看在有主c的情况下放其他六星，如果只有主c六星，放了就没有六星的话，
    # 要提前看放了之后能不能尽量避免走战斗节点，能的话可以放六星，这些都不满足的话才看五星四星」
    mc_ = v.get("main_c")
    other6 = best_e1_six_star(ctx, exclude=tuple(MAIN_CARRIES) + ((mc_,) if mc_ else ()))
    v["fs_other_6star"] = other6
    v["has_other_e1_6star"] = other6 is not None and bool(mc_) and in_squad(ctx, mc_ or "")
    six = [base_name(e.name) for e in squad_entries(ctx, include_hired=False)
           if not e.away and not e.temp and (rarity(ctx, base_name(e.name)) == 6 or six_star_tier(ctx, base_name(e.name)))]
    v["only_6star_is_main_c"] = bool(mc_) and len(six) == 1 and same_op(six[0], mc_)
    v["main_c_e1"] = bool(mc_) and in_squad(ctx, mc_) and not is_e2(ctx, mc_)
    v["rest_floor_no_battle"] = rest_floor_no_battle(ctx)
    v["has_e1_4star"] = best_e1_four_star(ctx) is not None
    if v.get("has_e1_useful_5star") is None:
        v["has_e1_useful_5star"] = v["has_forward_worthy_5star"] = best_e1_useful_5star(ctx) is not None
    rules = pdget(ctx, "special_nodes.forward_step.decision", None) or [
        {"if": "mech_in_team and not mech_e2", "option": "尝试探索树的内部", "send": "机械师", "box_free_needed": 4},
        {"if": "not main_c_e2", "option": "尝试探索树的内部", "send": "main_c", "box_free_needed": 3},
        {"if": "has_e1_6star", "option": "尝试探索树的内部", "send": "精一六星", "box_free_needed": 3},
        {"if": "not has_e1_6star and has_e1_useful_5star", "option": "尝试探索树的内部", "send": "精一有用五星",
         "box_free_needed": 3},
        {"else": "休息", "gives": "+2希望"}]
    cites_base = _cites(ctx, ["R-N-01"], "special_nodes.forward_step")
    civ_mech = pdget(ctx, CIV_FS_MECH_KEY, None)
    if v.get("squad_profile") == "文明开化" and isinstance(civ_mech, dict) and civ_mech.get("enabled", True) \
            and isinstance(civ_mech.get("rule"), dict) \
            and not any(base_name(str(r.get("send", ""))) == "机械师" for r in rules[:1]):
        # user 2026-11-13 「Yes, 机械师 first」 (asked: 文明开化 先行一步 still 机械师 first?): the user's ① (overlay 92
        # USER-FS-MECH) goes ahead of the 文明开化 profile's 金乌 table; a temporary / 应急 机械师 is never a member
        # (in_squad) so then the profile table decides as before.  forward_step_useful (VOD-XL2-FS-01) asks this function.
        rules = [dict(civ_mech["rule"])] + list(rules)
        cites_base = cites_base + ["USER-FS-MECH", "用户 2026-11-13 Yes, 机械师 first"]
    if WIN_CIV_FS_OTHER6_ON and v.get("squad_profile") == "文明开化" \
            and not any(str(r.get("send", "")).startswith("其他精一六星") for r in rules):
        # WIN-CIV-FS (血狼破军 BV1y2xh6aEHY E16 F4 sent E1 斩业星熊, won; user 11-13 20:35 「分队配置(金乌表)不能盖过用户
        # 规则」): the user's ② 「有主C时派其他精一六星」 goes right after the 机械师 row, ahead of the 金乌 table
        rules = list(rules)
        at = 1 if rules and base_name(str(rules[0].get("send", ""))) == "机械师" else 0
        # 「有主C」 = the profile's main C in the squad, or any formal E2 carry (血狼's 塔露拉; has_e2_carry)
        v["win_fs_other6"] = bool(other6) and (bool(v.get("has_other_e1_6star")) or has_e2_carry(ctx, v))
        rules.insert(at, {"if": "win_fs_other6", "option": "尝试探索树的内部", "send": "其他精一六星",
                          "box_free_needed": 3, "cite": "USER-FS-6A ②（WIN-CIV-FS）"})
        cites_base = cites_base + ["USER-FS-6A", "WIN-CIV-FS"]
    if v.get("squad_profile") == "多边贸易" and not any(base_name(str(r.get("send", ""))) == "望" for r in rules):
        # MB-30 / 二层 notes: 望开且望没精二 → 先行一步送望精二 (after the formal 机械师 rule, before main_c)
        rules = list(rules)
        at = 1 if rules and "机械师" in str(rules[0].get("send", "")) else 0
        mb30_if = "has('望') and not has_e2('望')"
        # verify 2026-11-13: the user's 11-13 order (机械师 > 有主C时其他精一六星 > 主C …, L68) outranks MB-30 (八云月 /
        # 凉笙 / 昀屿, not 金乌).  With that order in the rules, 望 goes AFTER 「其他精一六星」 and under the same main-C
        # gate (派走后还有别的六星，或本层后面不打仗) — before the fix a 多边 run sent 望 ahead of an E1 赤刃明霄陈
        other_i = next((j for j, r in enumerate(rules) if str(r.get("send", "")).startswith("其他精一六星")), None)
        if other_i is not None:
            at = other_i + 1
            mb30_if = "has('望') and not has_e2('望') and (not only_6star_is_main_c or rest_floor_no_battle)"
        rules.insert(at, {"if": mb30_if, "option": "尝试探索树的内部", "send": "望", "box_free_needed": 3})
        cites_base = cites_base + ["MB-30"]
    # Preserve ending-specific source/beacon choices. For an interior exploration, give
    # a verified promotion priority over an operator whose elite status is unknown.
    priority_six = best_e1_six_star(ctx)
    if other6 and find_member(ctx, other6).promoted is False and has_e2_carry(ctx, v):
        priority_six = other6
    candidate = find_member(ctx, priority_six) if priority_six else None
    if candidate and candidate.promoted is False:
        rules = list(rules)
        at = next((i for i, row in enumerate(rules) if row.get("option") == "尝试探索树的内部"), None)
        if at is not None:
            v["confirmed_e1_six"] = True
            rules.insert(at, {"if": "confirmed_e1_six", "option": "尝试探索树的内部",
                              "send": priority_six, "box_free_needed": 3})
    skipped = []
    for i, r in enumerate(rules, 1):
        if "else" in r:
            why = "；".join(skipped + [f"其余条件都不满足 → {r['else']}（{r.get('gives', '')}）"])
            return r["else"], None, why, cites_base
        gate = pdget(ctx, "special_nodes.forward_step.beacon_floor2_gate", None)
        if r.get("option") == "尝试探索树的源头" and v.get("floor") == 2 and isinstance(gate, dict) and gate.get("if"):
            # 2026-11-11 wiring CC-FT-05 / FT-12 / FT-R4: on floor 2 the beacon rule is decided by the 战力富余 gate
            # (机械师 + a second carry at E2, not power_short) instead of 「main_c_e2 and mech_e2」 — a 堡垒 squad's
            # second carry is 火陈 / 初雪, not 维什戴尔; the one sent is 卡达 (send_pref) when he is in the squad
            gv, gmiss = cond(gate["if"], v, cond_funcs(ctx))
            if gv is not True:
                skipped.append(f"第{i}条二层信标：战力富余门槛「{gate['if']}」"
                               + ("不成立" if gv is False else f"缺 {gmiss}") + " → 信标留到三层（FT-R4）")
                continue
            val = True
        else:
            val, missing = cond(r.get("if"), v, cond_funcs(ctx))
            if not val:
                if missing:
                    skipped.append(f"第{i}条「{r.get('if')}」缺 {missing}，按不满足处理")
                continue
        send = r.get("send", "")
        if r.get("option") == "尝试探索树的源头" and isinstance(gate, dict):
            pref = next((n for n in gate.get("send_pref") or [] if in_squad(ctx, n)), None)
            if pref:
                send = pref
        if send == "机械师":
            op = "机械师" if in_squad(ctx, "机械师") else None
        elif send == "main_c":
            op = v.get("main_c") if in_squad(ctx, v.get("main_c") or "") else None
            if op is None:
                skipped.append(f"主C {v.get('main_c')} 不在队里")
                continue
        elif send.startswith("低星"):
            op = _low_star_member(ctx)
        elif send.startswith("精一六星"):
            op = best_e1_six_star(ctx)
        elif send.startswith("精一有用五星") or send.startswith("推荐五星"):
            op = best_e1_useful_5star(ctx)
        elif send.startswith("其他精一六星"):
            op = v.get("fs_other_6star")
        elif send.startswith("精一四星"):
            op = best_e1_four_star(ctx)
        else:
            op = base_name(send) or None
        if op is None:
            # 源头 also sends one (「派一名同伴探索」): nobody fits → the next rule (#27: an E1 6★ → 树的内部)
            skipped.append(f"第{i}条要派的人不在队里")
            continue
        if same_op(op, "机械师") and is_e2(ctx, op):
            skipped.append("机械师已精二，本次不派")
            continue
        kept = keep_only_e2_carry(ctx, op)
        if kept:
            # user 2026-11-14 「Yes, keep the carry」 (overlay 89m): the only formal E2 carry stays → next rule in order
            skipped.append(f"第{i}条要派 {kept}")
            if "USER-FS-KEEP-CARRY" not in cites_base:
                cites_base = cites_base + ["USER-FS-KEEP-CARRY", "用户 2026-11-14 Yes, keep the carry"]
            continue
        try:
            from bfpilot import no_six_guard as _NG
            last6 = _NG.forward_send_block(ctx, op)
        except Exception as e:                    # noqa: BLE001 - cannot tell → keep the core
            last6 = f"判断派走 {op} 后能不能不打仗时出错（{type(e).__name__}）→ 不派"
        if last6:
            # USER-NO6-20261127: never send the last deployable 6★ unless a battle-free exit is proven → next rule
            skipped.append(f"第{i}条：{last6}")
            if "USER-NO6-20261127" not in cites_base:
                cites_base = cites_base + ["USER-NO6-20261127"]
            continue
        criterion = "优先让未精二六星进阶" if r.get("if") == "confirmed_e1_six" else r.get("if")
        why = f"第{i}条: {criterion} → {r.get('option')}，派 {op}"
        need = r.get("box_free_needed")
        if need and v.get("box_free") is not None and v["box_free"] < need:
            why += f"；注意零件箱要留 {need} 格（当前空 {v['box_free']}）"
        elif need and v.get("box_free") is None:
            why += f"；零件箱要留 {need} 格（空格数未知）"
        return r.get("option"), op, "；".join(skipped + [why]), cites_base + (["R-L-32"] if need else [])
    return "休息", None, "；".join(skipped + ["没有规则命中 → 休息 +2 希望"]), cites_base


def decide_forward_step(page, ctx) -> Decision:
    fs = page.payload
    if fs.selected_index is not None:
        inspected = list(ctx.state.flags.get("forward_inspected") or [])
        remaining = [i for i in fs.occupied_indices if 1 <= i <= len(fs.avatars) and i not in inspected
                     and not (i == fs.selected_index and fs.selected_elite is not None)]
        if remaining:
            # Prioritize potential promotions. Portrait names are hints until the left card confirms them.
            names = {i: n for n, i in (getattr(fs, "avatar_names", None) or {}).items()}
            names.update({int(i): n for i, n in (ctx.state.flags.get("forward_verified_names") or {}).items()})
            def inspection_order(i):
                name = names.get(i)
                stars = rarity(ctx, name) if name and name != "?" else None
                if stars == 6:
                    return (2 if is_e2(ctx, name) else 0, i)
                return (1 if stars is None else 3, i)
            idx = min(remaining, key=inspection_order)
            low_priority_only = inspection_order(idx)[0] == 3
            verified_target = None
            if low_priority_only:
                _, target, _, _ = forward_step_option(ctx)
                if target and _is_six_star(ctx, target):
                    verified_target = next((n for n in (ctx.state.flags.get("forward_verified_names") or {}).values()
                                            if same_op(n, target) and not is_e2(ctx, n)), None)
            if not verified_target:
                if fs.selected_index and fs.selected_elite is not None and fs.selected_index not in inspected:
                    inspected.append(fs.selected_index)
                a = pick_or_build(page, ActKind.AVATAR, f"avatar#{idx}", fs.avatars[idx - 1],
                                  f"查看头像 #{idx} 的名字和当前精英阶段", settle="ready 3")
                return act(a, "逐个选中干员，读取左卡名字和精英标记", ["R-N-02"],
                           clear_pending=True, memo={"flags.forward_inspected": inspected + [idx]})
    option, op, reason, cites = forward_step_option(ctx)
    cites = cites + ["R-N-02"]
    pend = pending_of(ctx, "forward_step")
    # ark #53: 「已选中 X(页面左下那句话里写的): 确认派出@x,y」 (older ark 「已选: X(头像#1) | 派出: …@x,y」) names the
    # operator the page will send.  Run 25 F2 step 0105: the page said 已选 冬时 while the pilot believed it was sending
    # 机械师 (avatar #1 given by hand) and confirmed → never confirm another operator than the pilot's choice.
    sel_name = getattr(fs, "selected_name", None)
    send_xy = getattr(fs, "send_xy", None) or fs.confirm_xy
    # A resumed choice can predate the current route and roster. Confirm only the
    # operator this decision still wants. A different portrait can be tapped directly.
    stale_avatar = pend is not None and bool(pend.data.get("avatar_tapped")) and (
        not op or not pend.target or not same_op(base_name(pend.target), base_name(op)))
    if pend is not None and pend.data.get("avatar_tapped"):
        if send_xy is None:
            return stop("点了头像但右下没出现确认按钮", "no confirm", ["H-07", "R-N-02"])
        if sel_name and pend.target and not same_op(base_name(sel_name), base_name(pend.target)):
            return stop(f"先行一步: 页面写的是「已选中 {sel_name}」，但我要派的是 {pend.target}（头像 #{pend.data.get('idx')}）。"
                        f"不按确认派出；请点对的头像（或告诉我派谁）", "selected operator differs", cites + ["ark#53", "H-07"],
                        clear_pending=True, memo={"flags.forward_step_avatar": None})
    if pend is not None and pend.data.get("avatar_tapped") and not stale_avatar:
        if not sel_name or (fs.selected_index is not None and fs.selected_elite is None):
            return stop("派出前未能从左卡核实干员名字或当前精英阶段", "forward card unverified", ["R-N-02", "H-07"])
        a = pick_or_build(page, ActKind.CONFIRM, "确认", send_xy, f"确认派 {pend.target}", settle="ready 8")
        memo = {"squad": _squad_update(ctx, pend.target, away=True)} if pend.target else {}
        if pend.target:                       # 2026-11-11 wiring LRG #39 (state._forward_step_return)
            memo.update({"flags.forward_step_send": base_name(pend.target), "flags.forward_step_floor": ctx.state.floor})
        return act(a, f"派 {pend.target} 去先行一步（头像 #{pend.data.get('idx')} 由用户指认）", cites,
                   clear_pending=True, memo=memo)
    if op is None:
        if fs.back_xy is not None:
            back = pick_or_build(page, ActKind.CANCEL, "上一步", fs.back_xy, "上一步", settle="ready 3")
            return act(back, f"本次选择「{option}」，返回事件选项；{reason}", cites,
                       clear_pending=True, memo={"flags.forward_step_avatar": None})
        return stop(f"到了先行一步派人页，但策略选的是「{option}」（{reason}）。要回上一步吗？", reason, cites)
    if sel_name and same_op(base_name(sel_name), base_name(op)) and fs.selected_index is not None and fs.selected_elite is None:
        return stop("已读到目标干员，左卡精英阶段暂未核准", "forward elite unreadable", ["R-N-02", "H-07"])
    if sel_name and send_xy is not None and same_op(base_name(sel_name), base_name(op)):
        # ark #53: the pilot's choice is already selected (e.g. the pilot was restarted after the avatar tap) → 确认派出
        a = pick_or_build(page, ActKind.CONFIRM, "确认", send_xy, f"确认派 {op}", settle="ready 8")
        memo = {"squad": _squad_update(ctx, op, away=True), "flags.forward_step_send": base_name(op),
                "flags.forward_step_floor": ctx.state.floor, "flags.forward_step_avatar": None}
        return act(a, f"{reason}；页面写着已选中 {sel_name} = 要派的人 → 确认派出(ark #53)", cites + ["ark#53"],
                   clear_pending=True, memo=memo)
    idx = None if stale_avatar else (ctx.state.flags or {}).get("forward_step_avatar")
    try:
        idx = int(idx) if idx is not None else None
    except (TypeError, ValueError):
        idx = None
    by_name = False
    if idx is None:                       # ark #27/#28 names the portraits (formation art) → no need to ask the user
        names = getattr(fs, "avatar_names", None) or {}
        verified = ctx.state.flags.get("forward_verified_names") or {}
        candidates = {i: nm for nm, i in names.items() if nm != "?"}
        candidates.update({int(i): nm for i, nm in verified.items()})
        hits = [i for i, nm in candidates.items() if same_op(base_name(nm), base_name(op))]
        hit = hits[0] if len(hits) == 1 else None
        if hit is not None:
            idx, by_name = hit, True
    if idx is not None and 1 <= idx <= len(fs.avatars):
        xy = fs.avatars[idx - 1]
        a = pick_or_build(page, ActKind.AVATAR, f"avatar#{idx}", xy, f"点头像 #{idx}（{op}）", settle="ready 3")
        return act(a, f"{reason}；{'ark 按立绘认出' if by_name else '用户指认'} {op} 是第 {idx} 个头像", cites,
                   pending=Pending("forward_step", op, {"avatar_tapped": True, "idx": idx}, ttl=3),
                   memo={"flags.forward_step_avatar": None})
    q = (f"先行一步派人页的头像没有名字（ark gap 8）。按策略应派 {op}（{reason}）。"
         f"请告诉我 {op} 是第几个头像（从左到右、从上到下，1..{len(fs.avatars)}），"
         f"或用 `pilot.py state set flags.forward_step_avatar=K` 后再跑；也可以你自己点。")
    return stop(q, reason, cites)


# ==========================================================================================================
# 5. 应急助力 hire (R-SH-30)
# ==========================================================================================================
def planned_formal(ctx) -> set[str]:
    """Operators this run plans to recruit formally: cross_class_order + unconditional first-tier picks."""
    out = {base_name(x) for x in pdget(ctx, "cross_class_order", []) or []}
    tiers = pdget(ctx, "operator_tiers", {}) or {}
    for cls in CLASSES:
        for ent in tiers.get(cls, []) or []:
            if isinstance(ent, dict) and ent.get("tier") == "first" and not ent.get("if"):
                out.add(base_name(ent.get("op")))
    return out


def hire_reserve(ctx, v: dict) -> int:
    """Cash that must remain after hiring a 6★ ('本层预留', inferred; overridable by flags/vars floor_reserve)."""
    if v.get("floor_reserve") is not None:
        return int(v["floor_reserve"])
    floor = v.get("floor") or 1
    th = pdget(ctx, "thresholds", {}) or {}
    multi = is_multitrade(ctx)
    if floor <= 1:
        if multi:                                   # MB-09: 多边出一层的硬线是 5（#75），不是 20
            return int(th.get("floor1_exit_cash_multitrade", 5))
        return int(th.get("floor1_exit_cash", 20))
    if floor == 2:
        base = int(th.get("first_secret_shop_min_cash", 20))
        if multi and not (ctx.state.flags or {}).get("visited_secret_merchant_f2"):
            # MB-07 conditional: cash + 8 (卖 3 件，下一家黄店还没卖过) + 2 × 可卖苔藓 ≥ 20
            moss = sum(1 for p in ctx.state.parts or [] if same_op(p.name, "枯苔藓球"))
            return max(0, base - 8 - 2 * moss)
        return base
    return int(th.get("encounter_min_cash", 4))


def choose_hire(hp, ctx, page=None) -> tuple[Optional[Any], str, list[str]]:
    v = build_vars(ctx, page)
    cites = _cites(ctx, ["R-SH-30"], "shops.emergency_aid")
    if hp.left is not None and hp.left <= 0:
        return None, "剩余雇佣次数 0", cites
    max_h = int(pdget(ctx, "shops.emergency_aid.max_hires", 3) or 3)
    hired_here = int((ctx.state.counters or {}).get("hires_this_node", 0))
    if hired_here >= max_h:
        return None, f"本节点已雇 {hired_here} 人（上限 {max_h}）", cites
    cash = v.get("cash")
    planned = planned_formal(ctx)
    reserve = hire_reserve(ctx, v)
    six, five = [], []
    notes = []
    for c in hp.cards:
        n = base_name(c.name)
        if not recruit_systems.allows_name(ctx, n):
            continue
        if c.price is None or c.price_state != "ok":
            continue
        if hp.affordable and not any(same_op(n, a) for a in hp.affordable):
            notes.append(f"{n} 不在买得起列表")
            continue
        if in_squad(ctx, n, include_hired=True):
            notes.append(f"{n} 已在队")
            continue
        # v10 P22 (user 11-10 22:35): the deny list is checked BEFORE the 0-锭 filler branch (a free 黑键 / 异客 was hired
        # as 「0 锭五星 补满」); the 金乌 overlay owns the list
        if any(same_op(n, x) for x in (pdget(ctx, "shops.emergency_aid.deny", None) or ("黑键", "异客"))):
            notes.append(f"{n}: 用户说很弱不雇(#33)")
            continue
        t0 = six_star_tier(ctx, n)
        if c.price == 0 and t0 not in ("T0", "T1") and not any(
                same_op(n, x) for x in (pdget(ctx, "shops.emergency_aid.allow_6star", None) or ("能天使",))):
            # #33b: free ones may be hired (filler / decoy).  MR3-nodes-001 (昀屿 BV1uVnb6SE6u, DLC1 打折栏位): a 0-锭
            # T0/T1 六星 is NOT filler — it falls through to the six-star branch below and outranks a paid one.
            # v10 P22 (user 「应急助力只雇推荐的强势六星，没有就不雇」): only with shops.emergency_aid.free_filler
            if pdget(ctx, "shops.emergency_aid.free_filler", True) is False:
                notes.append(f"{n}: 0 锭但不是推荐强势六星，不雇(用户 11-10 22:35)")
                continue
            five.append(c)
            continue
        t = six_star_tier(ctx, n)
        if t is None and any(same_op(n, x) for x in (pdget(ctx, "shops.emergency_aid.allow_6star", None)
                                                      or ("能天使",))):
            t = "T1"                           # #33: 能天使 can be hired (user 11-10 22:35)
        if t not in ("T0", "T1"):
            continue
        if n in planned:
            notes.append(f"{n} 是本局打算正式招的人（临时在队时同名招不到）")
            continue
        if (same_op(n, "望") and in_squad(ctx, "予愿安洁莉娜")) or (same_op(n, "予愿安洁莉娜") and in_squad(ctx, "望")):
            notes.append("一局不同时出望和洁")
            continue
        if c.price > 0 and cash is None:
            notes.append(f"{n}: 现金未知")
            continue
        if c.price > 0 and cash - c.price < reserve:
            notes.append(f"{n}: 雇后现金 {cash - c.price} < 本层预留 {reserve}")
            continue
        six.append((0 if t == "T0" else 1, c.price, c))
    if six:
        six.sort(key=lambda x: (x[0], x[1]))
        c = six[0][2]
        tier_label = six_star_tier(ctx, c.name) or "指定六星"
        budget = "免费栏位" if c.price == 0 else f"雇后 {cash - c.price} ≥ 预留 {reserve}[推断]"
        use = _JW.hire_use_now(getattr(ctx, "pd", None), ctx.state, base_name(c.name))
        if use is not None:                    # user 2026-11-11 20:00 金乌 wins (C-SH-50 / Q-SH-04)
            return c, (f"雇临时六星 {c.name}（{tier_label}，{c.price}锭；{budget}；"
                       f"{use.get('why') or '金乌：黑流地脉普通节点就用掉'}（{_JW.TAG}））"), \
                cites + ["Q-09", str(use.get("id") or "JW-HI"), _JW.CITE]
        return c, (f"雇临时六星 {c.name}（{tier_label}，{c.price}锭；{budget}；"
                   f"只打一场 → 留到 boss）"), cites + ["Q-09"]
    if five:
        c = five[0]
        return c, f"0 锭五星 {c.name} 补满（只打一场）", cites
    return None, "没有合适的人可雇，不雇" + (f"（{'; '.join(notes[:4])}）" if notes else ""), cites


def decide_hire(page, ctx) -> Decision:
    from bfpilot import recruit_systems
    hp = page.payload
    pend = pending_of(ctx, "hire")
    if pend and not recruit_systems.allows_name(ctx, base_name(pend.target)):
        pend = ctx.state.pending = None
    card = next((c for c in hp.cards if same_op(c.name, pend.target)), None) if pend and pend.target else None
    if pend and pend.target and card is None:
        return stop(f"选了 {pend.target}，但雇佣页上找不到他了", "selection lost", ["H-07", "R-SH-30"])
    previous_price = pend.data.get("price") if pend else None
    # A price change goes through the same ranking and budget check as a fresh shelf.
    if card is not None and (card.price is None or previous_price is None or previous_price == card.price):
        price = card.price if card.price is not None else previous_price
        if price is None:
            return stop(f"{pend.target} 的价格读不到，雇吗？", "price unknown", ["H-07"])
        a = pick_or_build(page, ActKind.HIRE_CONFIRM, "雇佣", hp.hire_xy, f"雇佣 {pend.target}({price}锭)",
                          settle="ready 8", guards=["雇佣"], cost={"ingots": int(price)})   # 0 锭 is a real cost (live 11-11 16:40)
        if a is None:
            return stop("找不到「雇佣」按钮", "no hire button", ["H-07"])
        if price is not None and (a.cost or {}).get("ingots") != int(price):
            a = Action(**{**a.__dict__, "cost": {"ingots": int(price)}, "safety": Safety.COSTLY})
        entry = OperatorEntry(name=base_name(pend.target), hired=True, temp=True, source="hire", joined_step=ctx.step)
        return act(a, pend.data.get("why", f"雇 {pend.target}"), ["R-SH-30"], clear_pending=True,
                   memo={"squad": _squad_with(ctx, entry),          # 'counters.x' memos are INCREMENTS (state.py)
                         "flags.hire_attempt": {"step": ctx.step, "name": entry.name,
                                                "left": hp.left, "keeper": hp.keeper},
                         "counters.hires_this_node": 1, "counters.hires": 1},
                   expect=Expect(kinds=[PageKind.TRIVIAL, PageKind.HIRE]))
    card, reason, cites = choose_hire(hp, ctx, page)
    if card is None:
        # R-SH-30 「0 锭五星补满」: the 5★ (0 锭) cards are usually in the lower rows whose price ark reports as
        # 价格被遮住/价格在下方(上滑).  Look once per node before leaving (integration fix; rogue8/0018 → the real
        # run hired Sharp + Stormeye for 0 锭 there).  Same whitelisted gesture as the shop rows [待验证 here].
        hidden = [c for c in hp.cards if c.price_state in ("hidden", "below")
                  and not in_squad(ctx, base_name(c.name), include_hired=True)]
        hired_here = int((ctx.state.counters or {}).get("hires_this_node", 0))
        max_h = int(pdget(ctx, "shops.emergency_aid.max_hires", 3) or 3)
        if hidden and (hp.left is None or hp.left > 0) and hired_here < max_h \
                and not ctx.state.flags.get("hire_rows_scrolled"):
            names = "/".join(base_name(c.name) for c in hidden[:4])
            return act(build_swipe("shop_rows_up", "雇佣列表 上滑看被遮住的价格"),
                       f"{reason}；{names} 的价格被遮住，先上滑看有没有 0 锭五星可补（R-SH-30）", cites,
                       memo={"flags.hire_rows_scrolled": True}, clear_pending=pending_of(ctx, "hire") is not None,
                       expect=Expect(kinds=[PageKind.HIRE]))
        confirm = bool(getattr(hp, "leave_confirm", False))
        word = "确认离开" if confirm else "离开"
        a = pick_or_build(page, ActKind.LEAVE, word, hp.leave_xy, f"{word}应急雇佣", settle="ready 8")
        if a is None:
            return stop(f"应急雇佣: {reason}，但找不到「离开」", reason, cites + ["H-07"])
        # live 2026-11-11: the first 离开 only arms 确认离开 → keep hire_rows_scrolled until we really leave
        memo = {"counters=hires_this_node": 0, "flags.hire_rows_scrolled": False} if confirm else {}
        return act(a, reason + f" → {word}", cites, memo=memo, clear_pending=pending_of(ctx, "hire") is not None)
    a = pick_or_build(page, ActKind.PICK_CARD, card.name, card.xy, f"选 {card.name}({card.price}锭)", settle="ready 3",
                      guards=[base_name(card.name)[:8]])
    return act(a, reason, cites, pending=Pending("hire", base_name(card.name), {"price": card.price, "why": reason}, ttl=3),
               expect=Expect(kinds=[PageKind.HIRE]))


# ==========================================================================================================
# 6. skills (H-12) and squad pick
# ==========================================================================================================
def fixed_skill(ctx, name: str) -> Optional[tuple[int, str]]:
    """(slot, skill name) when H-12 fixes this operator's skill."""
    if is_e2(ctx, name):              # user 2026-11-13: 机械师精二之后默认三技能
        e2 = pdget(ctx, "skill_prefs.user_fixed_e2", None) or H12_E2_FALLBACK
        for k, val in e2.items():
            if not k.startswith("_") and same_op(k, name):
                m = re.match(r"\s*S(\d)\s*(.*)$", str(val))
                if m:
                    return int(m.group(1)), m.group(2).strip()
    table = pdget(ctx, "skill_prefs.user_fixed", None) or H12_FALLBACK
    for k, val in table.items():
        if same_op(k, name):
            m = re.match(r"\s*S(\d)\s*(.*)$", str(val))
            if m:
                return int(m.group(1)), m.group(2).strip()
    return None


def _lcs_len(a: str, b: str) -> int:
    best = 0
    for i in range(len(a)):
        for j in range(len(b)):
            k = 0
            while i + k < len(a) and j + k < len(b) and a[i + k] == b[j + k]:
                k += 1
            best = max(best, k)
    return best


def choose_skill(op_name: str, skills: list, third_hidden: bool, ctx) -> tuple[Any, str, list[str]]:
    """(SkillOption | 'scroll' | 'keep' | None, reason, cites).  'keep' = no H-12 rule: leave as is."""
    fx = fixed_skill(ctx, op_name)
    if fx is None:
        return "keep", f"{op_name} 的技能不由 H-12 固定，只建议不改", ["H-12"]
    slot, sname = fx
    want = norm(sname)
    scored = [(_lcs_len(want, norm(s.name)), s) for s in skills]
    named = [s for k, s in scored if k >= 2 and k == max(x for x, _ in scored)]
    if len(named) == 1:
        s = named[0]
        return s, f"H-12: {op_name} 用 S{slot}「{sname}」（按名字匹配到「{s.name}」）", ["H-12"]
    # positional fallback only when the list is complete and ordered
    if len(skills) == 3 or (len(skills) == 2 and third_hidden and slot <= 2):
        ordered = sorted(skills, key=lambda s: s.xy[1])
        if slot <= len(ordered):
            s = ordered[slot - 1]
            return s, f"H-12: {op_name} 用 S{slot}「{sname}」（名字没认出，按从上到下第 {slot} 个「{s.name}」）", ["H-12"]
    if slot == 3 and third_hidden:
        return "scroll", f"H-12: {op_name} 要 S3「{sname}」，第 3 个技能在下面，先下滑", ["H-12"]
    return None, f"H-12: {op_name} 要 S{slot}「{sname}」，但页面技能 {[s.name for s in skills]} 对不上", ["H-12", "H-07"]


def _skill_step(page, ctx, sp, op_name: str, pend: Pending, flow_cites: list[str]) -> Optional[Decision]:
    """SKILL / SCROLL decision for op_name, or None when the right skill is already current (or not fixed)."""
    res, reason, cites = choose_skill(op_name, sp.skills, sp.third_skill_hidden, ctx)
    if res == "keep":
        return None
    if res is None:
        return stop(f"{reason}。请手动选技能或告诉我选哪个。", reason, cites + flow_cites)
    if res == "scroll":
        if pend.data.get("scrolled"):
            return stop(f"{reason}，但下滑后仍看不到", reason, cites + ["H-07"])
        return act(build_swipe("skills_down", "技能列表下滑"), reason, cites,
                   pending=Pending(pend.kind, pend.target, {**pend.data, "scrolled": True}, ttl=pend.ttl))
    if res.current:
        return None
    if pend.data.get("skill_tapped"):
        return stop(f"点了 {res.name} 但它还不是当前选用", "技能切换没生效", cites + ["H-07"])
    a = pick_or_build(page, ActKind.SKILL, res.name, res.xy, f"选技能 {res.name}", settle="ready 3")
    return act(a, reason, cites, pending=Pending(pend.kind, pend.target, {**pend.data, "skill_tapped": True}, ttl=pend.ttl))


def _confirm_squad(page, sp, label: str) -> Optional[Action]:
    a = find_action(page, ActKind.SQUAD_CONFIRM)
    if a is None and sp.confirm_xy is not None:
        g = "招募并增益" if sp.variant == "boost_recruit" else "确认"
        a = build_tap(ActKind.SQUAD_CONFIRM, label, g, sp.confirm_xy, "ready 5", guards=[g])
    return a


TRAINING_CLASS = {"医者": "医疗", "铁卫": "重装", "折戟": "近卫", "断杖": "术师",
                  "支柱": "辅助", "钝爪": "先锋", "残弩": "狙击", "锈刃": "特种"}
MEDICAL_TRAINING = "医者-新典训"
NORWELL = "诺威尔"
NORWELL_TRAINING_SCORE = 140
NORWELL_TRAINING_CITE = "USER-NORWELL-TRAINING"


def norwell_training_status(ctx):
    """A recruitment ticket counts as a permanent recruit. A one-battle hire does not."""
    member = find_member(ctx, NORWELL)
    if not member or not formal_member(ctx, NORWELL) or member.away or _run_e2(member):
        return "unavailable"
    if (ctx.state.flags or {}).get("no_effect_" + MEDICAL_TRAINING):
        return "blocked"
    return "ready" if member.promoted is False else "unverified"


def preferred_training_targets(ctx, item):
    """Which promotions justify spending ingots, before any purchase or forced picker."""
    from bfpilot.policy_shop import _db_class
    cls = TRAINING_CLASS.get(item.removesuffix("-新典训")) if item.endswith("-新典训") else None
    if not cls or ctx.state.flags.get("no_effect_" + item):
        return []
    result = [NORWELL] if item == MEDICAL_TRAINING and norwell_training_status(ctx) == "ready" else []
    for entry in ctx.state.squad or []:
        name = base_name(entry.name)
        if (entry.promoted is False and not _run_e2(entry) and not entry.away
                and not _temporary(entry) and formal_member(ctx, name)
                and rarity(ctx, name) == 6 and (class_of(ctx, name) or _db_class(name)) == cls
                and name not in result):
            result.append(name)
    return result


def training_priority(ctx, item: str, visible=None):
    """Rank eligible formal members by who can use this training. The shop and recipient screen share this order."""
    cls = TRAINING_CLASS.get(item.split("-")[0]) if item.endswith("-新典训") else None
    if cls is None:
        return []
    system = recruit_systems.selected(ctx)
    rows = []
    targets = (pdget(ctx, "dianxun_targets", {}) or {}).get(item, [])
    if isinstance(targets, dict):
        targets = [n for group in targets.values() for n in group]
    boss_targets = set(promotion_carries(ctx)) if boss_power_gap(ctx) else set()
    for entry in ctx.state.squad or []:
        n = base_name(entry.name)
        if entry.away or _run_e2(entry) or entry.hired or _temporary(entry) or not formal_member(ctx, n):
            continue
        if visible is not None and n not in visible:
            continue
        if item == MEDICAL_TRAINING and n == NORWELL:
            status = norwell_training_status(ctx)
            if status == "ready":
                rows.append((NORWELL_TRAINING_SCORE, n, "诺威尔免费进阶后，每次治疗都能给目标回复2点技力"))
            elif status == "unverified":
                rows.append((112, n, "先在增益候选中核实诺威尔可以进阶"))
            continue
        if class_of(ctx, n) != cls or (rarity(ctx, n) or 0) <= 4:
            continue
        if n in boss_targets:
            rows.append((111 if n == "机械师" else 110, n, "进阶在队主力，补三层 Boss 战力"))
        elif (system and n == system.core) or n == main_carry(ctx):
            rows.append((93, n, "当前体系核心优先进阶"))
        elif n in targets:
            rows.append((88 - min(targets.index(n), 7), n, "攻略推荐的典训对象"))
        elif six_star_tier(ctx, n) in ("T0", "T1"):
            rows.append((80, n, "已在队的高优先级干员"))
    preferred = preferred_training_targets(ctx, item)
    for n in preferred:
        if (visible is None or n in visible) and not any(row[1] == n for row in rows):
            rows.append((79, n, "对应职业的在队精一六星"))
    return sorted(rows, key=lambda row: (row[1] not in preferred, -row[0], row[1]))


def _received_training(ctx) -> Optional[str]:
    """The recipient page may show no title. Use only a completed purchase or a recent gain."""
    buy = pending_of(ctx, "buy")
    if buy and buy.data.get("stage") == "confirmed" and (buy.target or "").endswith("-新典训"):
        return buy.target
    receipt = ctx.state.flags.get("training_receipt") or {}
    if receipt.get("floor") == ctx.state.floor and 0 <= ctx.step - receipt.get("step", -999) <= 6:
        return receipt.get("item")
    return None


def inferred_training(sp, ctx) -> Optional[str]:
    """Infer the class only when the visible recipients all point to the same training."""
    classes = {cls for m in sp.candidates if (cls := class_of(ctx, base_name(m.name)))}
    if len(classes) == 1:
        return next((key + "-新典训" for key, cls in TRAINING_CLASS.items() if cls in classes), None)
    return None


def choose_squad_candidate(sp, ctx) -> tuple[Optional[Any], str, list[str]]:
    """Best candidate on a recruit-variant squad-pick page (temp / boost), by the recruit tiers."""
    v = build_vars(ctx)
    if getattr(sp, "variant", None) == "boost_recruit":
        candidates = {base_name(m.name): m for m in sp.candidates}
        received = _received_training(ctx)
        item = received or inferred_training(sp, ctx)
        if item:
            # A missing card must not silently divert a purchased promotion to a weaker operator.
            protect_norwell = item == MEDICAL_TRAINING and norwell_training_status(ctx) == "ready"
            ranked_training = training_priority(ctx, item, None if received or protect_norwell else candidates)
            if ranked_training:
                _, name, why = ranked_training[0]
                if name not in candidates:
                    return None, f"{item}准备给{name}，但候选中没读到这名干员，请核对画面", ["USER-DIANXUN-FIT", "H-07"]
                priority = NORWELL_TRAINING_CITE if name == NORWELL else "USER-E2-SIX-FIRST"
                return candidates[name], f"{item}给{name}。{why}", ["USER-DIANXUN-FIT", priority]
        # user 2026-11-13 「精二的话永远六星优先啊」 (promotions) + 21:10 「如果没有强力六星或者都被招完了，不要招那些没用的六星了，
        # 可以看看有没有攻略推荐的5星，没有就去招四星去」 (run 25 F5: 荒芜拉普兰德 T4 taken as the first card of 8 unrated 6★):
        #   5 a 6★ already in the squad (promote what we field) > 4 a strong new 6★ (score_recruit accepts it) >
        #   3 a lower-star promotion / a guide-recommended 5★ > 2 a 4★ > 1 a 3★; unrecommended 6★ are never taken
        ranked = []
        for m in sp.candidates:
            entry = find_member(ctx, m.name)
            if entry and (entry.away or _run_e2(entry)):
                continue
            if item == MEDICAL_TRAINING and same_op(m.name, NORWELL) and norwell_training_status(ctx) in (
                    "unavailable", "blocked"):
                continue
            r = rarity(ctx, m.name) or 0
            sq = in_squad(ctx, m.name)
            if not sq and not recruit_systems.allows_name(ctx, base_name(m.name)):
                continue
            s, why, cites = score_recruit(T.RecruitCard(name=m.name, temp=m.temp, hope=0, xy=m.xy), ctx, v, None, False)
            if sq and r == 6:
                tier = 5
            elif sq:
                tier = 3
            elif s is None:
                tier = 0
            elif r == 6:
                tier = 4
            elif r == 5:
                tier = 3
            elif r == 4:
                tier = 2
            else:
                tier = 1
            lv = getattr(m, "level", None)
            ranked.append((tier, s if s is not None else -1e9, lv if isinstance(lv, int) else -1, r, sq, m, why))
        ranked.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        if ranked and ranked[0][0] > 0:
            tier, s, _lv, r, sq, m, why = ranked[0]
            label = {5: "队里的六星精二", 4: "强力六星", 3: "进阶 / 攻略推荐五星", 2: "四星", 1: "三星"}[tier]
            return m, (f"增益/进阶选人: {label} → {m.name}({r}★)（用户 2026-11-13: 精二六星优先；"
                       f"没有强力六星就看推荐五星，再没有就四星，不招没用的六星）"), ["USER-E2-SIX-FIRST", "USER-RR-NO-WEAK6", "R-R-13"]
        if not ranked and sp.candidates:
            return None, "显示的干员当前均不可进阶", ["USER-DIANXUN-FIT"]
        if ranked:
            return None, (f"这一页只看到不推荐的六星 {[x[5].name for x in ranked][:8]}（用户 21:10: 不要招没用的六星）"
                          f" → 往下翻看有没有攻略推荐的五星 / 四星，或者告诉我招谁"), ["USER-RR-NO-WEAK6", "H-07"]
    choices = []
    for m in sp.candidates:
        if in_squad(ctx, m.name) or not recruit_systems.allows_name(
                ctx, base_name(m.name), temporary=sp.variant == "temp_recruit"):
            continue
        card = T.RecruitCard(name=m.name, temp=m.temp, hope=0, xy=m.xy)
        s, why, cites = score_recruit(card, ctx, v, None, False)
        if s is None:
            continue
        choices.append((m, s, why, cites))
    if not choices:
        if len(sp.candidates) == 1 and recruit_systems.allows_name(
                ctx, base_name(sp.candidates[0].name), temporary=sp.variant == "temp_recruit"):
            m = sp.candidates[0]
            return m, f"只有一个候选 {m.name}", ["R-R-13"]
        return None, f"候选 {[m.name for m in sp.candidates]} 都不想要", ["H-07"]
    best = max(choices, key=lambda row: (recruit_systems.midgame_priority(ctx, base_name(row[0].name)), row[1]))
    if base_name(best[0].name) == "乌啾":
        six = [row for row in choices if rarity(ctx, row[0].name) == 6
               and (six_star_tier(ctx, row[0].name) in ("T0", "T1") or row[1] >= STRONG_PICK)]
        if six:
            best = max(six, key=lambda row: row[1])
    return best[0], best[2], best[3] + ["R-R-13"]


def decide_squad_pick(page, ctx) -> Decision:
    sp = page.payload
    pend = pending_of(ctx, "squad")
    # recruit variants (always)
    if sp.variant in ("temp_recruit", "boost_recruit"):
        if pend is None or not pend.target or (sp.variant == "boost_recruit" and pend.data.get("from") != sp.variant):
            m, reason, cites = choose_squad_candidate(sp, ctx)
            if m is None:
                return stop(f"{'临时招募' if sp.variant == 'temp_recruit' else '收藏品增益招募'}页: {reason}。招谁？",
                            reason, cites)
            a = pick_or_build(page, ActKind.PICK_CARD, m.name, m.xy, f"选 {m.name}", settle="ready 3",
                              guards=[base_name(m.name)[:8]])
            return act(a, reason, cites, pending=Pending("squad", base_name(m.name), {"from": sp.variant, "temp": m.temp,
                                                                                         "why": reason}, ttl=6))
        if sp.viewing and not same_op(sp.viewing, pend.target):
            return stop(f"想选 {pend.target}，页面查看中的是 {sp.viewing}", "selection mismatch", ["H-07"])
        if sp.variant == "boost_recruit":
            if not sp.viewing or not sp.confirm_xy:
                return stop("增益招募页未读到选中的干员或确认按钮", "boost recipient unverified", ["H-07"])
            item = _received_training(ctx)
            if not item and inferred_training(sp, ctx) == MEDICAL_TRAINING:
                item = MEDICAL_TRAINING
            if (item == MEDICAL_TRAINING and same_op(pend.target, NORWELL)
                    and norwell_training_status(ctx) in ("unavailable", "blocked")):
                return stop("当前无法确认医者-新典训能给诺威尔生效，请核对候选与干员状态",
                            "training recipient unavailable", [NORWELL_TRAINING_CITE, "H-07"])
            target = training_priority(ctx, item) if item and not pend.data.get("agent_pick") else []
            if target and not same_op(target[0][1], pend.target):
                return stop(f"{item}准备给{target[0][1]}，当前选中的是{sp.viewing}，暂不确认",
                            "training recipient mismatch", ["USER-DIANXUN-FIT", "H-07"])
        elif not pend.data.get("agent_pick"):
            d = _skill_step(page, ctx, sp, pend.target, pend, ["R-S-14"])
            if d is not None:
                return d
        a = _confirm_squad(page, sp, f"确认招募 {pend.target}")
        if a is None:
            return stop("找不到确认按钮", "no confirm", ["H-07"])
        if sp.variant == "boost_recruit" and formal_member(ctx, pend.target):
            changes = {"promoted": True}
            requested = pend.data.get("agent_skill")
            current = [s.name for s in sp.skills if s.current]
            if requested and current == [requested]:
                changes["skill"] = requested
            return act(a, pend.data.get("why", "确认进阶"), ["USER-DIANXUN-FIT", "R-S-14"], clear_pending=True,
                       memo={"squad": _squad_update(ctx, pend.target, **changes), "flags.training_receipt": None})
        entry = OperatorEntry(name=base_name(pend.target), temp=bool(pend.data.get("temp")), source="recruit",
                              skill=pend.data.get("agent_skill") or H12_FALLBACK.get(base_name(pend.target)), joined_step=ctx.step)
        return act(a, pend.data.get("why", "确认"), ["R-R-13", "R-S-14", "H-12"], clear_pending=True,
                   memo={"squad": _squad_with(ctx, entry)})
    # formation variants: only inside the pick-mode flow started by decide_formation
    if pend is None or pend.data.get("from") != "formation":
        return stop("选人/选技能页但没有对应的流程（可能是点到了底栏「编队」）。请返回或告诉我要做什么。",
                    "squad pick without a flow", ["H-07", "H-10"])
    if not pick_mode(ctx):
        return stop("选人页: 当前不是选人模式（handover_only），不发输入。", "H-04 handover_only", ["H-04", "R-B-01", "C-01"])
    if pend.data.get("mode") == "add":
        return _squad_pick_add(page, ctx, sp, pend)
    if not pend.target:
        return stop("选人流程没有目标干员", "no target", ["H-07"])
    if not sp.viewing or not same_op(sp.viewing, pend.target):
        return stop(f"想给 {pend.target} 选技能，但页面查看中的是 {sp.viewing or '无'}", "viewing mismatch", ["H-07"])
    d = _skill_step(page, ctx, sp, pend.target, pend, ["R-B-02"])
    if d is not None:
        return d
    a = _confirm_squad(page, sp, f"确认 {pend.target} 技能")
    if a is None:
        return stop("找不到确认按钮", "no confirm", ["H-07"])
    done = list(pend.data.get("done", [])) + [base_name(pend.target)]
    return act(a, f"{pend.target} 技能已按 H-12 设好，确认", ["H-12", "R-B-02"],
               pending=Pending("squad", "", {"from": "formation", "done": done,
                                             "added_done": bool(pend.data.get("added_done"))}, ttl=6),
               memo={"squad": _squad_update(ctx, pend.target, skill=H12_FALLBACK.get(base_name(pend.target)))})


def _squad_pick_add(page, ctx, sp, pend: Pending) -> Decision:
    """Pick mode, opened from an empty formation slot: tap the wanted members (multi-select), set H-12 skills of
    the one being viewed, then 确认.  Never anything else (R-S-14: tapping a member card replaces that slot)."""
    want = list(pend.data.get("want", []))
    added = list(pend.data.get("added", []))
    done = list(pend.data.get("done", []))
    cites = ["R-B-02", "R-S-14", "H-12"]
    cur = base_name(sp.viewing) if sp.viewing else None
    if cur and cur in added and cur not in done:
        d = _skill_step(page, ctx, sp, cur, pend, ["R-B-02"])
        if d is not None:
            return d
        if fixed_skill(ctx, cur) is not None:
            done.append(cur)
    present = {base_name(m.name): m for m in sp.candidates}
    nxt = next((w for w in want if w not in added and w in present), None)
    if nxt is not None:
        m = present[nxt]
        a = pick_or_build(page, ActKind.PICK_CARD, m.name, m.xy, f"加入 {nxt}", settle="ready 3",
                          guards=[nxt[:8]])
        data = {k: v for k, v in pend.data.items() if k not in ("skill_tapped", "scrolled")}
        data.update({"added": added + [nxt], "done": done})
        return act(a, f"选人模式: 把 {nxt} 加进编队（建议名单）", cites, pending=Pending("squad", nxt, data, ttl=6))
    a = _confirm_squad(page, sp, "确认编队选人")
    if a is None:
        return stop("选人页找不到确认按钮", "no confirm", ["H-07"])
    missing = [w for w in want if w not in added]
    why = f"已加入 {added or '无'}" + (f"；候选里没看到 {missing}" if missing else "") + " → 确认"
    return act(a, why, cites, pending=Pending("squad", "", {"from": "formation", "done": done, "added_done": True},
                                              ttl=6))


# ==========================================================================================================
# 7. formation: lineup suggestion + HANDOVER (H-04, R-B-01..06)
# ==========================================================================================================
def _battle_context(ctx) -> tuple[Optional[str], bool, bool]:
    """(stage name, emergency, boss) of the battle about to start, best effort from state."""
    st = ctx.state
    v = ctx.vars or {}
    stage = v.get("stage") or (st.flags or {}).get("battle_stage")
    emergency = bool(v.get("emergency") or (st.flags or {}).get("battle_emergency"))
    boss = bool(v.get("boss") or (st.flags or {}).get("battle_boss"))
    p = st.pending
    fm = (st.floors or {}).get(str(st.floor)) if st.floor is not None else None
    if not stage and p is not None and p.kind == "hop" and isinstance(p.data, dict) and fm is not None:
        # the hop's TARGET cell memo (scout / panel detail).  Never p.data['stage']: that is the hop phase
        # ('select' / 'go'), and p.data['name'] of other flows is an item / part name (v0.2 integration fix)
        cell = p.data.get("cell")
        tm = fm.nodes.get(T.cell_key((int(cell[0]), int(cell[1])))) \
            if isinstance(cell, (list, tuple)) and len(cell) == 2 else None
        if tm is not None and tm.detail is not None and tm.detail.name and (
                re.search(r"作战|恶敌|据点|凶戾|追猎", tm.detail.kind_text or "")
                or getattr(tm.kind, "value", tm.kind) in ("作战", "紧急作战", "险路恶敌", "“居民”据点", "狭路相逢",
                                                         "未知的凶戾", "BOSS?")):
            stage = tm.detail.name
    if fm is not None and fm.visited_order:
        memo = fm.nodes.get(T.cell_key(fm.visited_order[-1]))
        if memo is not None:
            # #26: only a FIGHT node's name is a stage (run 7 sent the visited 秘境行商 for the boss 狂热敬虔)
            fight = getattr(memo.kind, "value", memo.kind) in ("作战", "紧急作战", "险路恶敌", "“居民”据点", "狭路相逢",
                                                               "未知的凶戾", "BOSS?")                 or (memo.detail is not None and re.search(r"作战|恶敌|据点|凶戾|追猎", memo.detail.kind_text or ""))
            if fight and not stage and memo.detail is not None and memo.detail.name:
                stage = memo.detail.name
            emergency = emergency or memo.kind == T.NodeKind.EMERGENCY
            boss = boss or memo.kind in (T.NodeKind.BOSS, T.NodeKind.BOSS_UNSEEN)
    return stage, emergency, boss


def _fight_verdict(ctx, stage: Optional[str], v: dict) -> str:
    if not stage:
        return "未知（关卡名没读到）"
    table = pdget(ctx, f"battle_fight_skip.{v.get('floor')}", {}) or {}
    for k, val in table.items():
        names = [re.sub(r"\(.*?\)", "", x) for x in k.split("|")]
        if any(n and (n in stage or stage in n) for n in names):
            if isinstance(val, dict):
                ok, missing = cond(val.get("cond"), v, cond_funcs(ctx))
                return f"条件打（{val.get('cond')} → {'成立' if ok else '不成立' if ok is False else '未知'}）"
            return str(val)
    return "表里没有（估不准就跳 R-F-02）"


def _jinwu_skill_text(ctx, e, stage: Optional[str]) -> str:
    """skill_text, except where skill_prefs.jinwu_exceptions gives 金乌's skill for this stage (user 2026-11-11 20:00
    金乌 wins: 急不可耐 倾斜沙丘版 机械师 S1, 咩的朋友 / 辟路行进 / 预算否决 / 狭路 / 一视同仁 精二机械师 S3)."""
    jw = _JW.skill_exception(base_name(e.name), 2 if getattr(e, "promoted", False) else 1, getattr(ctx, "pd", None),
                             stage, ctx.state.flags)
    if jw is not None and not jw.get("conditional"):
        return f"{jw['skill']}（{_JW.TAG}）"
    txt = skill_text(ctx, e.name)
    if jw is not None:
        txt += f"｜金乌：{'/'.join(jw.get('utopia_any') or [])}版改 {jw['skill']}"
    return txt


def skill_text(ctx, name: str) -> str:
    fx = fixed_skill(ctx, name)
    if fx:
        return f"S{fx[0]} {fx[1]}（固定 H-12）"
    other = (pdget(ctx, "skill_prefs.default_others", {}) or {})
    for k, val in other.items():
        if same_op(k, name):
            return f"{val}（建议）"
    return "按你习惯"


ENDING_STAGES = {"永无安宁": "I", "混沌源阶理论": "II", "失恒常量": "II", "畸症": "III", "熄日": "IV", "灰坑": "IV"}


def _stage_keyed(table: Any, stage: str) -> list[tuple[str, Any]]:
    """(key, value) of a {『名|名』: value} table whose key names the stage (cite / doc keys skipped)."""
    if not isinstance(table, dict) or not stage:
        return []
    return [(k, v) for k, v in table.items() if k not in ("cite", "doc", "remnant")
            and any(n and n in stage for n in str(k).split("|"))]


def _has_any(ctx, name: str) -> bool:
    """Operator in the squad (hired included) or a 加工品 / part of that name held (relics are not searched:
    one-character operator names like 砾 would match relic names)."""
    if in_squad(ctx, name, include_hired=True):
        return True
    return any(same_op(p.name, name) for p in ctx.state.parts or [])


def _remnant_keys(ctx) -> set:
    fl = ctx.state.flags or {}
    raw = fl.get(f"remnant_cells_f{ctx.state.floor}")
    items = raw if isinstance(raw, (list, tuple, set)) else ([raw] if raw is not None else [])
    out = set()
    for it in items:
        try:
            out.add(T.cell_key((int(it[0]), int(it[1]))) if isinstance(it, (list, tuple)) else str(it).replace(" ", ""))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def battle_in_remnant(ctx) -> bool:
    """battle_briefing chunk 2 (int008 / int009): is the battle at hand a 熄日余径 fight?  flags.battle_remnant when
    set; else the pending hop target / last visited cell is in flags.remnant_cells_f<floor> or its memo says 余径."""
    st = ctx.state
    fl = st.flags or {}
    if fl.get("battle_remnant") is not None:
        return bool(fl.get("battle_remnant"))
    fm = (st.floors or {}).get(str(st.floor)) if st.floor is not None else None
    cand = []
    p = st.pending
    if p is not None and p.kind == "hop" and isinstance(p.data, dict) and isinstance(p.data.get("cell"), (list, tuple)):
        cand.append(tuple(p.data["cell"]))
    if fm is not None and fm.visited_order:
        cand.append(tuple(fm.visited_order[-1]))
    keys = _remnant_keys(ctx)
    for c in cand:
        try:
            k = T.cell_key((int(c[0]), int(c[1])))
        except (TypeError, ValueError, IndexError):
            continue
        if k in keys:
            return True
        memo = fm.nodes.get(k) if fm is not None else None
        d = memo.detail if memo is not None else None
        text = " ".join(x for x in (memo.label if memo else "", (memo.badge or "") if memo else "",
                                    d.label if d else "", d.kind_text if d else "", d.desc if d else "") if x)
        if "余径" in text:
            return True
    return False


def _battle_haystack(ctx, stage: str) -> str:
    """Text the mechanic_tips patterns are matched against: the stage name, the battle panel's enemies / elites
    (flags.battle_brief), the manual 04/05 section and the fighter knowledge entry (both read-only)."""
    parts = [stage]
    fl = ctx.state.flags or {}
    brief = fl.get("battle_brief")
    if isinstance(brief, dict) and fl.get("battle_stage") and fl.get("battle_stage") in stage:
        parts += [str(brief.get("elites") or ""), str(brief.get("enemies") or ""), str(brief.get("names") or "")]
    try:
        from bfpilot import battleflow as _bf          # lazy: battleflow imports this module lazily too
        mech = _bf._load_mechanics()
        for nm in dict.fromkeys(x for x in re.split(r"[（）]", stage) if x):
            for _, body, _c in _bf.manual_sections(nm):
                parts.append("\n".join(body))
            e = mech.get(nm) if isinstance(mech, dict) else None
            if isinstance(e, dict):
                parts.append(json.dumps(e, ensure_ascii=False))
    except Exception:
        pass
    return "\n".join(parts)


def utopia_battle_lines(ctx, stage: Optional[str]) -> list[str]:
    """v10 UT-20 (ark rogue_weather.json; blackflow.md §4.4): the floor's 实托邦 kind effect for this fight — only when
    the fight is inside the range (flags.battle_in_utopia_range is not False) and the floor is not cleared.  The
    stage-specific number (utopia.battle_hints.by_stage) or the HUD's own effect text comes first.  Text only (H-04)."""
    st = ctx.state
    fl = st.flags or {}
    n = st.floor
    if n is None or fl.get(f"utopia_cleared_f{n}") or fl.get("battle_in_utopia_range") is False:
        return []
    kind = fl.get(f"utopia_type_f{n}")
    if kind == "减回费":
        kind = "停止点"
    hints = pdget(ctx, "utopia.battle_hints", {}) or {}
    hint = hints.get(kind) if isinstance(kind, str) else None
    if not isinstance(hint, str) or not hint:
        return []
    phase = fl.get(f"utopia_phase_f{n}") or ""
    phase = "初期" if phase == "早期" else phase
    by = ((hints.get("by_stage") or {}).get(kind) or {}).get(phase) if phase else None
    eff = fl.get(f"utopia_effect_f{n}")
    head = f"实托邦({kind}{phase})"
    lines = [f"{head}: {hint}"]
    if isinstance(eff, str) and eff:
        lines.append(f"{head}画面效果: {eff}")
    elif by:
        lines.append(f"{head}本阶段: {by}")
    return lines


def squad_general_tips(ctx, ft: dict) -> list[str]:
    """LR6-BATTLE: general tips keyed on squad members (formation_templates.squad_general_tips [{id, ops, text}])."""
    out = []
    for t in ft.get("squad_general_tips") or []:
        if isinstance(t, dict) and t.get("text") and all(in_squad(ctx, o, include_hired=True) for o in t.get("ops") or []):
            out.append(f"通用要点: {t['text']}（{t.get('id', '')}）")
    return out


def template_extras(ctx, ft: dict, stage: Optional[str]) -> list[str]:
    """Extra handover lines from formation_templates (C06-30; AU-120..126 / AU-136..163): hunt_notes, stage_tips,
    endings + endings_extra by stage name, the 精二机械师单核 boss variant, and the 黑流地脉 dog-map reminder.
    battle_briefing (int002–int007) adds: endings_by_stage (a stage-name plan beats the ending letter, e.g.
    失恒常量), squad_rows (opening / alt-carry rows when those operators are in the squad), boss_floor3_yeri (持谒日之祈),
    utopia_hidden_proto (黑流地脉 一至三层末尾猎犬proto), difficulty_tips (N14+ 猎犬proto), system_tips (火雨),
    mechanics_glossary (酒神本能的召唤 / 快速复活 / 结构性原理).  Suggestion text only (H-04): nothing here becomes an input."""
    out: list[str] = []
    if not stage:
        return out
    # chunk 2 (int008): 掠夺成性 = 共斗, 原始娱乐 = 搏杀 (05§5.1): match the tips of both names
    try:
        from bfpilot import battleflow as _bf
        alias = _bf.stage_alias(stage, ctx.pd, ctx.state.floor)
    except Exception:
        alias = stage
    if alias and alias != stage:
        stage = f"{stage}（{alias}）"
    for key, label in (("hunt_notes", "追猎要点"), ("stage_tips", "关卡要点"), ("video_stage_tips", "实录打法")):
        for k, val in (ft.get(key) or {}).items():
            if k in ("cite", "remnant") or not isinstance(val, str):
                continue
            if any(n and n in stage for n in k.split("|")):
                out.append(f"{label}: {val}")
    # chunk 8 (stg067): the chosen battle-event option's handover text (events_all option.handover, e.g. 狭路相逢
    # 预备档位 / 安保措施 三车路线) once the events area stores it in flags.battle_handover.  Text only (H-04).
    ho = (ctx.state.flags or {}).get("battle_handover")
    if isinstance(ho, str) and ho.strip():
        out.append(f"事件交接: {ho.strip()[:300]}")
    for _, rows in _stage_keyed(ft.get("squad_rows"), stage):
        for r in rows if isinstance(rows, list) else []:
            ops = r.get("ops") if isinstance(r, dict) else None
            # chunk 5 (src044 南城-栀北): a row may also need held relics / parts (「holds」, e.g. 黑夜披肩)
            # battle_briefing chunk 12 (金乌 BV1L3hG6GEkA P3/P4): 「e2」 = these operators must be in-run E2 (精二望单核)
            if ops and r.get("text") and all(in_squad(ctx, o, include_hired=True) for o in ops) \
                    and all(cond_funcs(ctx)["holds"](h) for h in r.get("holds") or []) \
                    and all(is_e2(ctx, o) for o in r.get("e2") or [] if o):
                out.append(f"按队伍站位: {r['text']}")
    # battle_briefing chunk 10 (金乌 BV1S8Jd6ZEyq P65/P66/P69): a stage that needs a kind of card (易燃隐患 庞贝: 天猫, or
    # >=3 cheap door-rotation cards) warns when the squad lacks it.  Text only (H-04): the user builds the formation.
    for _, chk in _stage_keyed(ft.get("squad_checks"), stage):
        if not isinstance(chk, dict) or not chk.get("text"):
            continue
        if any(_has_any(ctx, n) for n in chk.get("unless_any") or [] if n):
            continue
        cheap = [c for c in chk.get("cheap_ops") or [] if c]
        n_cheap = sum(1 for e in squad_entries(ctx, include_hired=True)
                      if any(same_op(e.name, c) or (len(c) >= 3 and c in (e.name or "")) for c in cheap))
        if n_cheap < int(chk.get("min_cheap") or 0):
            out.append(f"阵容警告: {chk['text']}（现在可轮换低费卡 {n_cheap} 张）")
    end = next((e for s, e in ENDING_STAGES.items() if s in stage), None)
    extra = ft.get("endings_extra") or {}
    by_stage = _stage_keyed(ft.get("endings_by_stage"), stage)
    replace = any(isinstance(v, dict) and v.get("replace_ending") for _, v in by_stage)
    if end and not replace:
        for src in ((ft.get("endings") or {}).get(end), extra.get(end)):
            if isinstance(src, str) and src:
                out.append(f"结局{end}要点: {src}")
    for k, v in by_stage:
        txt = v.get("text") if isinstance(v, dict) else v
        if isinstance(txt, str) and txt:
            out.append(f"{k.split('|')[0]}要点: {txt}")
    if end:                                            # chunk 5 (src039 昀屿): rules for every ending boss
        for t in ft.get("ending_general") or []:
            if isinstance(t, str) and t:
                out.append(f"决战通用: {t}")
    # chunk 3 (doc020): a squad profile's boss toolkit (e.g. 文明开化 policy_overrides endings.IV.civ_boss_toolkit,
    # 伯爵) is only present while that profile is active; text only, skills stay H-12
    if end:
        ep = pdget(ctx, f"endings.{end}", {}) or {}
        for k, val in (ep.items() if isinstance(ep, dict) else []):
            if str(k).endswith("boss_toolkit") and isinstance(val, str) and val:
                out.append(f"boss 工具箱（队伍方案）: {val}")
    # chunk 2 (int010 / doc013): ending-boss tactics from manual 06 (timings, kill orders, traps), one line each
    for k, v in _stage_keyed(ft.get("ending_notes"), stage):
        for t in (v if isinstance(v, list) else [v]):
            if isinstance(t, str) and t:
                out.append(f"决战要点（{k.split('|')[0]}）: {t}")
    solo = extra.get("boss_floor3_mechanist_solo")
    if isinstance(solo, str) and any(b in stage for b in (ft.get("boss_floor3") or {})) and is_e2(ctx, "机械师") \
            and any(same_op(p.name, "结构性原理") or "结构性原理" in (p.name or "") for p in ctx.state.parts or []):
        out.append(f"备选（精二机械师 + 结构性原理）: {solo}")
    yeri = ft.get("boss_floor3_yeri") or {}
    if yeri and cond_funcs(ctx)["holds"]("谒日之祈"):
        for k, val in _stage_keyed(yeri, stage) + [(k, v) for k, v in yeri.items() if k == "全部"]:
            if isinstance(val, str) and val:
                out.append(f"谒日版{'（通用）' if k == '全部' else ''}: {val}")
    flags = ctx.state.flags or {}
    # v10 UT-12: 黑流地脉 hounds only in the affected nodes → no hound lines for a fight known outside the range
    tide = bool(flags.get("utopia_黑流地脉")) and flags.get("battle_in_utopia_range") is not False
    dog = ft.get("utopia_dog_maps") or {}
    if tide and any(m and m in stage for m in dog.get("maps") or []):
        out.append(f"实托邦: {dog.get('text') or '黑流地脉：开局场上有猎犬 → 先暂停摆阻挡'}")
    # battle_briefing chunk 9 (金乌 BV1xc8y6LELm): a stage's own 黑流地脉 plan (暴力押运 守蓝门), only on a 地脉 floor
    if tide:
        for _, t in _stage_keyed(ft.get("utopia_dog_stage"), stage):
            if isinstance(t, str) and t:
                out.append(f"实托邦（本关）: {t}")
    gen_dog = ft.get("utopia_dog_generic") or {}
    if tide and isinstance(gen_dog, dict) and gen_dog.get("text") \
            and not (gen_dog.get("skip_when_settlement") and flags.get("battle_settlement")):
        # chunk 5 (src034 金乌 BV1L3hG6GEkA): the hound plan for ANY battle on a 黑流地脉 floor, not only the
        # on-field-dog maps; 据点 / 居民关 do not spawn dogs
        out.append(f"黑流地脉猎犬: {gen_dog['text']}")
    # battle_briefing chunk 12 (金乌 BV1L3hG6GEkA P14–P25 核心结论 1/2/4/5): the floor-4+ 黑流地脉 skeleton (抱团守门,
    # 机械师 离门 2–3 格, 近门狗先放诱饵不放主 C).  Text only (H-04); 据点 / 居民关 do not spawn dogs.
    f4 = ft.get("utopia_dog_floor4plus") or {}
    if tide and isinstance(f4, dict) and f4.get("text") \
            and (ctx.state.floor or 0) >= int(f4.get("min_floor") or 4) \
            and not (f4.get("skip_when_settlement") and flags.get("battle_settlement")):
        out.append(f"黑流地脉四层起: {f4['text']}")
    hp = ft.get("utopia_hidden_proto") or {}
    if tide:
        for k, t in _stage_keyed(hp.get("maps"), stage):
            out.append(f"实托邦: 黑流地脉下本关末尾多一波猎犬proto ×5（约 {t}）"
                       + (f"；{hp['text']}" if hp.get("text") else ""))
    out += utopia_battle_lines(ctx, stage)
    out += squad_general_tips(ctx, ft)
    dmin = int(pdget(ctx, "thresholds.deploy_minus_from_difficulty", 10) or 10)
    if isinstance(ctx.state.difficulty, int) and ctx.state.difficulty >= dmin:
        out.append(f"难度N≥{dmin}：可部署人数 −1（按 N 档，学习记录 §1）")
    diff = ctx.state.difficulty
    hay: Optional[str] = None
    for tip in ft.get("difficulty_tips") or []:
        if not isinstance(tip, dict) or diff is None or diff < int(tip.get("min_difficulty") or 0):
            continue
        hit = any(s and s in stage for s in tip.get("stages") or [])
        if any(s and s in stage for s in tip.get("skip_stages") or []):
            continue
        if not hit and tip.get("match_text"):          # chunk 2: any stage whose enemies / manual name these
            hay = hay if hay is not None else _battle_haystack(ctx, stage)
            hit = any(s and s in hay for s in tip.get("match_text") or [])
        if hit and tip.get("text"):
            out.append(f"N{diff}: {tip['text']}")
    for name, sysd in (ft.get("system_tips") or {}).items():
        if isinstance(sysd, dict) and sysd.get("text") and sysd.get("needs_all") \
                and all(_has_any(ctx, n) for n in sysd["needs_all"]):
            out.append(f"体系要点（{sysd.get('label') or name}）: {sysd['text']}")
    gl = ft.get("mechanics_glossary") or {}
    for k, val in gl.items():
        if isinstance(val, dict):                      # chunk 5 (src037 鹿开节奏): {"text", "max_floor"}
            mf = val.get("max_floor")
            if mf is not None and (ctx.state.floor or 1) > int(mf):
                continue
            val = val.get("text")
        if k in ("cite", "doc") or not isinstance(val, str):
            continue
        if any(n and _has_any(ctx, n) for n in k.split("|")):
            out.append(f"机制: {val}")
    # ---- battle_briefing chunk 2 (int008–doc014): all suggestion text (H-04) ----
    mt = ft.get("mechanic_tips") or {}
    if mt:
        hay = hay if hay is not None else _battle_haystack(ctx, stage)
        n = 0
        for k, val in mt.items():
            if k in ("cite", "doc") or not isinstance(val, str):
                continue
            if any(p and p in hay for p in k.split("|")):
                out.append(f"机制要点: {val}")
                n += 1
                if n >= 4:
                    break
    # battle_briefing chunk 6 (src044 小歪络合物): a mechanic tip that only matters with these operators in the squad
    # (e.g. 望's auto 「跟棋」 eats 刺箱 reflect); same haystack as mechanic_tips, no 4-line cap.  Text only (H-04).
    for k, val in (ft.get("op_mechanic_tips") or {}).items():
        if k in ("cite", "doc") or not isinstance(val, dict) or not val.get("text"):
            continue
        ops = [o for o in val.get("ops") or [] if o]
        if not ops or not all(_has_any(ctx, o) for o in ops):
            continue
        hay = hay if hay is not None else _battle_haystack(ctx, stage)
        if any(p and p in hay for p in k.split("|")):
            out.append(f"机制要点（{'、'.join(ops)}）: {val['text']}")
    for name, val in (ft.get("held_item_warnings") or {}).items():
        if name not in ("cite", "doc") and isinstance(val, str) and cond_funcs(ctx)["holds"](name):
            out.append(f"持有{name}: {val}")
    tl = ft.get("talulah") or {}
    if tl and _has_any(ctx, "塔露拉"):
        nd = next((n for n in tl.get("no_deploy") or [] if n and n in stage), None)
        if nd:
            out.append(f"塔露拉: 这关别下（{(tl.get('no_deploy_why') or {}).get(nd) or '千早不下'}）")
        else:
            face = _stage_keyed(tl.get("facing"), stage)
            if face:
                out.append(f"塔露拉朝向: {face[0][1]}（{tl.get('rule') or '火从背后来'}）")
            for _, t in _stage_keyed(tl.get("hold_fire"), stage):
                out.append(f"塔露拉: {t}")
            if any(s in stage for s in ENDING_STAGES) and tl.get("ending_note"):
                out.append(f"塔露拉: {tl['ending_note']}")
    if battle_in_remnant(ctx) and ctx.state.target_ending == "IV" and not (ctx.state.flags or {}).get("explorer_dead"):
        # chunk 4 (src025, w咸瑜 评论): rules for every remnant fight, printed after the per-stage tips / cells
        gen = ft.get("remnant_general")
        tips = [str(v) for _, v in _stage_keyed(ft.get("remnant_tips"), stage) if v]
        cells = [str(v) for _, v in _stage_keyed(ft.get("remnant_explorer"), stage) if v]
        if tips or cells:
            out.append("余径（保探险家）: " + "；".join(tips + [f"探险家站位 {c}（复活前 → 复活后，里雪 Lng6 ±1 格）"
                                                           for c in cells]))
        else:
            out.append("余径（保探险家）: " + str((ft.get("hunt_notes") or {}).get("remnant")
                                             or "进图先找探险家的格子，别把怪引到他旁边"))
        if isinstance(gen, str) and gen:
            out.append(f"余径（通用）: {gen}")
    return out


def temp_mechanic_line(ctx, stage: Optional[str], emergency: bool = False) -> Optional[str]:
    """battle_briefing int002 (R-S-16, 手册02§5.3 #76, 02§2.4 地质): when the squad holds the one-battle 临时机械师
    (生命游戏「后备精通一」; flags.temp_mechanic, or a 机械师 entry marked temp that was not recruited — never an
    应急助力 hire, and the inferred case says so in the line),
    say whether to spend it in THIS battle or keep it, with the floor deadline.  Text only: the user deploys."""
    st = ctx.state
    fl = st.flags or {}
    if fl.get("temp_mechanic_used"):
        return None
    # 复核 (03§1 #7「临时干员三种别混」): an 应急助力 hire (e.hired: state.py JOINED「应急雇佣」 / policy hire) is NOT the
    # 后备精通 mechanic — suggest_lineup already says 「不要上…留到 boss」 for it, and 「本战用掉」 would contradict that
    flagged = bool(fl.get("temp_mechanic"))
    inferred = not flagged and any(
        same_op(e.name, "机械师") and e.temp and not e.hired and (e.source or "") not in ("recruit", "hire")
        and not e.away for e in st.squad or [])
    if not (flagged or inferred):
        return None
    brief = pdget(ctx, "formation_templates.temp_mechanic_brief", {}) or {}
    rules = brief.get("rules") or pdget(ctx, "start.temp_mechanic", []) or []
    # 2026-11-11 wiring: brief.pre_rules (evaluated first) carry the data_only start.temp_mechanic row
    # 「target_ending=='I' and low_relic_speedrun → ending_boss」 (猫柳; low_relic_speedrun is a user flag)
    rules = [r for r in brief.get("pre_rules") or [] if isinstance(r, dict)] + list(rules)
    v = build_vars(ctx)
    try:
        from bfpilot import policy_opening as _pop      # lazy: policy_opening imports this module
        v.setdefault("opening", _pop.opening_variant(ctx)[0])
    except Exception:
        pass
    funcs = cond_funcs(ctx)
    use, deadline = None, None
    for r in rules:
        if not isinstance(r, dict):
            continue
        ok, _ = cond(r.get("if"), v, funcs)
        if ok:
            use, deadline = r.get("use"), r.get("deadline_floor")
            break
    if use is None:
        use, deadline = "floor1_first_battle", 1
    floor = st.floor or v.get("floor") or 1
    texts = brief.get("uses") or {}
    keep_text = texts.get(use) or use
    hard = bool(emergency) or any(s and stage and s in stage for s in brief.get("floor2_targets") or [])
    if use == "floor1_first_battle":
        verdict = "本战用掉"
    elif use == "floor2_hard_battle":
        deadline = deadline or 2
        if floor > deadline or (floor == deadline and hard):
            verdict = "本战用掉" + ("（已过二层期限）" if floor > deadline else "")
        else:
            verdict = f"留着（第{deadline}层截止，别带过二层）"
    elif use == "floor5_boss":
        verdict = "本战用掉" if (floor >= 5 and (ctx.state.flags or {}).get("battle_boss")) else "留到五层 boss"
    elif use == "ending_boss":
        verdict = "本战用掉" if any(s and stage and s in stage for s in ENDING_STAGES) else "留到结局 boss"
    else:
        verdict = "留给难图" if not hard else "本战可以用掉（难图）"
    # v10 LR5-TEMP-MECH / P66(c) (学习记录 §5, 攻略03§6.1, R-S-16): with a 重装 ticket held, the temp 机械师 in the
    # support slot blocks the formal one → spend it in this (first hard) fight
    heavy = any("重装" in str(t) for t in (st.stored_tickets or []))
    if heavy and not verdict.startswith("本战"):
        verdict = (f"本战用掉（持重装券：临时机械师在支援位时重装券招不到正式机械师 → 先用掉它（学习记录 §5, 攻略03§6.1）；"
                   f"原计划「{verdict}」）")
    tight = life_tight_note(ctx, v)            # 2026-11-11 wiring: 第 13 局 ③ the one-battle 机械师 died unused
    if tight and not verdict.startswith("本战"):
        verdict = f"本战用掉（{tight}；原计划「{verdict}」）"
    caveat = "（按「临时」标记推断；若它是券里 0 希望的临时招募，是正式队员，忽略这行）" if inferred else ""
    return f"临时机械师: {verdict} — {keep_text}{caveat}"


def life_tight_note(ctx, v: Optional[dict] = None) -> str:
    """2026-11-11 wiring (第 13 局复盘 ③): life ≤ formation_templates.temp_mechanic_brief.life_tight.life_max (N10
    starts with 4–6) → a one-battle 机械师 (后备精通 / 灵活部署 应急 / 应急雇佣) is spent in the FIRST hard fight
    instead of being kept (it left with the run in run 13).  Last known life (stale allowed).  '' = not tight."""
    cfg = pdget(ctx, "formation_templates.temp_mechanic_brief.life_tight", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return ""
    life = (v or {}).get("life")
    if life is None:
        life = ctx.state.life
    if not isinstance(life, (int, float)) or isinstance(life, bool):
        return ""
    lmax = int(cfg.get("life_max", 6) or 6)
    return f"生命 {life} ≤{lmax} 紧，第一场硬仗就用（第 13 局教训）" if life <= lmax else ""


def raw_eat_text(ctx, stage: Optional[str], life: Any = None, shield: Any = None) -> str:
    """battle_briefing chunk 7 (round2_结局boss §一 1 / §九 4, 克头 BV1azgm67Emx; R-END-02): the raw-eat threshold
    differs per ending boss (永无安宁 basically none, 混沌 ≥55, 畸症 zero-deploy ≥60, 熄日 ≥31): endings.<X>.raw_eat_min /
    raw_eat_note via ENDING_STAGES; any other stage keeps the general 「≥ 31 + 漏怪数」.  Text only: the user fights."""
    general = "生吃门槛 生命+护盾 ≥ 31 + 漏怪数，R-END-02"
    end = next((e for s, e in ENDING_STAGES.items() if stage and s in stage), None)
    ep = pdget(ctx, f"endings.{end}", {}) if end else None
    if not isinstance(ep, dict) or not ("raw_eat_min" in ep or ep.get("raw_eat_note")):
        return general
    only = ep.get("raw_eat_stages")                   # e.g. IV: 熄日 only (灰坑 is no boss)
    if only and not any(n and n in stage for n in only):
        return general
    mn, note = ep.get("raw_eat_min"), ep.get("raw_eat_note") or ""
    txt = f"本 boss 生吃门槛: {note or ('生命+护盾 ≥ ' + str(mn))}；R-END-02"
    if isinstance(mn, (int, float)) and isinstance(life, (int, float)):
        tot = life + (shield if isinstance(shield, (int, float)) else 0)
        txt += f"；当前 生命+护盾 = {tot}，{'够' if tot >= mn else '不够'} {mn}"
    elif mn is None:
        txt += "；别打生吃的主意"
    # chunk 8 (msc068, endings_squads EC-10): an ending may set a higher ENTRY target (Ⅳ 熄日: 强杀 and 生吃 prepared
    # together → 生命+护盾 ≥41 when entering), shown next to the bare threshold
    tgt = ep.get("raw_eat_entry_target")
    if isinstance(tgt, (int, float)):
        txt += f"；进场目标 生命+护盾 ≥{tgt}（{ep.get('raw_eat_entry_note') or '强杀和生吃一起准备'}）"
        if isinstance(life, (int, float)):
            tot = life + (shield if isinstance(shield, (int, float)) else 0)
            txt += f"，{'已达到' if tot >= tgt else '还差 ' + str(tgt - tot)}"
    return txt


def suggest_lineup(ctx, stage: Optional[str], emergency: bool = False) -> str:
    """Handover suggestion text (R-B-01..06).  Text only: never an action."""
    v = build_vars(ctx)
    _, _, boss = _battle_context(ctx)
    ft = pdget(ctx, "formation_templates", {}) or {}
    lines = []
    lines.append(f"关卡: {stage or '?'}{'（紧急）' if emergency else ''}{'（boss）' if boss else ''} | 第{v.get('floor') or '?'}层")
    kb = getattr(ctx, "kb", None)
    if kb is not None and stage and hasattr(kb, "stage"):
        try:
            s = kb.stage(stage, emergency)
        except Exception:
            s = None
        if s:
            s = dict(s)
            parts = [f"{k}={s[k]}" for k in ("character_limit", "initial_cost", "total_enemies", "elite_count",
                                              "boss_names", "flying_count", "ranged_count") if s.get(k) not in (None, "")]
            lines.append("威胁: " + ", ".join(parts))
    lines.append(f"打/跳: {_fight_verdict(ctx, stage, v)}")
    # user 2026-11-11 20:00 金乌 wins: 金乌's version of this stage first, as the default (the others follow)
    lines += _JW.briefing_lines(getattr(ctx, "pd", None), stage,
                                [base_name(e.name) for e in squad_entries(ctx, include_hired=True)])
    tmpl = None
    for k, val in (ft.get("ranged_vish_openers") or {}).items():
        if stage and re.sub(r"\(.*?\)", "", k) in stage:
            tmpl = val
    lk = ft.get("luekai_floor1") or {}
    if stage and isinstance(lk, dict) and (v.get("floor") or 1) == 1 \
            and any(in_squad(ctx, n, include_hired=True) for n in lk.get("needs_any") or ()) \
            and not any(in_squad(ctx, n, include_hired=True) for n in lk.get("unless_any") or ()):
        # battle_briefing chunk 9 (金乌 BV1S8Jd6ZEyq P1-P10): a floor-1 鹿开 squad (布丁 / 褐果 / 苏苏洛, no 六星主 C)
        # gets the 鹿开 seats, not the 维什戴尔 opener rows above.  Text only (H-04).
        for k, val in _stage_keyed({k: x for k, x in lk.items() if k not in ("needs_any", "unless_any", "note")}, stage):
            if isinstance(val, str) and val:
                tmpl = val + (f"（{lk['note']}）" if lk.get("note") else "")
    for k, val in (ft.get("boss_floor3") or {}).items():
        if stage and k in stage:
            tmpl = val
    if stage and "哀悼铁腕" in stage:
        tmpl = ft.get("hunt_floor3_哀悼铁腕")
    if stage and "败叶" in stage:
        tmpl = ft.get("settlement_败叶")
    if tmpl is None and (v.get("floor") or 1) <= 2 \
            and not any(s and stage and s in stage for s in ft.get("skeleton_skip") or []):
        # battle_briefing chunk 3 (stages P53/P58): resident / special stages (枯枝 50 费前不攻击, 安保措施 三路鼠车)
        # have their own plan; the generic 「机械师贴蓝门第一格」 skeleton would contradict it
        tmpl = ft.get("floor1_2_skeleton")
    if tmpl:
        lines.append(f"站位参考: {tmpl}")
    lines += template_extras(ctx, ft, stage)
    tm = temp_mechanic_line(ctx, stage, emergency)
    if tm:
        lines.append(tm)
    rem = [str(x) for x in (ft.get("general_reminders") or []) if x]
    if rem:
        lines.append("开战提醒: " + "；".join(rem))
    active = squad_entries(ctx, include_hired=True)
    # user 2026-11-11 20:00 金乌 wins (C-SH-50): 金乌 BV1L3hG6GEkA P8 / P12 spends the hired 机械师 on an ordinary
    # 黑流地脉 node instead of keeping it for the boss
    use_now = {base_name(e.name) for e in active
               if e.hired and not boss and _JW.hire_use_now(getattr(ctx, "pd", None), ctx.state, base_name(e.name))}
    # 2026-11-11 wiring (第 13 局 ③, reconciles R-SH-30 「只打一场 → 留到 boss」 with 金乌 C-SH-50): life tight →
    # the one-battle hired 机械师 is used in this fight (same as C-SH-50: only when no formal 机械师 is in the squad);
    # other hires keep R-SH-30
    tight = life_tight_note(ctx, v) if not boss else ""
    tight_use = {base_name(e.name) for e in active
                 if tight and e.hired and same_op(e.name, "机械师") and base_name(e.name) not in use_now
                 and not any(same_op(o.name, "机械师") and not o.hired for o in active)}
    fielded = [e for e in active if not e.hired or boss or base_name(e.name) in use_now | tight_use]
    if fielded:
        lines.append("建议上场: " + "；".join(f"{base_name(e.name)} {_jinwu_skill_text(ctx, e, stage)}" for e in fielded))
    if use_now:
        lines.append(f"应急雇佣: {'、'.join(sorted(use_now))} 这一战就用掉（金乌 P8 / P12：黑流地脉普通节点用掉雇来的机械师；"
                     f"{_JW.TAG}）")
    if tight_use:
        lines.append(f"应急雇佣: {'、'.join(sorted(tight_use))} 这一战就用掉（{tight}；只打一场的机械师别带到局终浪费，"
                     f"同金乌 C-SH-50）")
        use_now = use_now | tight_use
    hired = [base_name(e.name) for e in active if e.hired and base_name(e.name) not in use_now]
    if hired and not boss:
        lines.append(f"不要上: {'、'.join(hired)}（应急助力临时干员只打一场，留到 boss）")
    elif hired and boss:
        lines.append(f"boss 战: 应急临时干员 {'、'.join(hired)} 全带上（R-B-04）")
    away = [base_name(e.name) for e in (ctx.state.squad or []) if e.away]
    if away:
        lines.append(f"不在队: {'、'.join(away)}（先行一步，下一层回来）")
    life, shield = v.get("life"), v.get("shield")
    lines.append(f"目标生命 {life if life is not None else '?'} 护盾 {shield if shield is not None else '?'}"
                 f"（{raw_eat_text(ctx, stage, life, shield)}）")
    lines.append("「开始行动」由你来点；pilot 在编队页不发任何输入（H-04）。打完结算后再跑 pilot。")
    return "\n".join(lines)


def decide_formation(page, ctx) -> Decision:
    fp = page.payload
    stage, emergency, boss = _battle_context(ctx)
    text = suggest_lineup(ctx, stage, emergency)
    cites = _cites(ctx, ["H-04", "R-B-01", "R-B-03", "R-B-04", "H-12", "C-01"], "formation_templates")
    if not pick_mode(ctx):
        return Decision(kind=DecisionKind.HANDOVER, reason="作战编队页: handover_only，交给用户（不发任何输入）",
                        cites=cites, handover_text=text, clear_pending=ctx.state.pending is not None)
    # pick mode: set H-12 skills of members on the formation, then hand over.  Never BATTLE_START.
    pend = pending_of(ctx, "squad")
    flow = pend is not None and pend.data.get("from") == "formation"
    done = set(pend.data.get("done", [])) if flow else set()
    on_form = {base_name(m.name) for m in fp.members}
    if fp.empty_slots and not (flow and pend.data.get("added_done")):
        free = (fp.cap - fp.count) if fp.cap is not None and fp.count is not None else len(fp.empty_slots)
        want = [base_name(e.name) for e in squad_entries(ctx, include_hired=True)
                if base_name(e.name) not in on_form and (not e.hired or boss)][:max(0, free)]
        if want:
            xy = fp.empty_slots[0]
            if fp.start_xy is not None and T.near(xy, fp.start_xy, 70):
                return stop("编队空位离开始行动太近，停", "H-04 guard", ["H-04"])
            a = find_action(page, ActKind.MEMBER, xy=xy) or build_tap(ActKind.MEMBER, "点空位(+)", "空位", xy,
                                                                     "ready 3", rule="R-B-02")
            return act(a, f"选人模式: 编队有空位，加入建议名单 {want}（之后仍交给用户点开始行动）", cites,
                       pending=Pending("squad", "", {"from": "formation", "mode": "add", "want": want,
                                                     "done": sorted(done)}, ttl=8),
                       expect=Expect(kinds=[PageKind.SQUAD_PICK]))
    for m in fp.members:
        n = base_name(m.name)
        if fixed_skill(ctx, n) is None or n in done:
            continue
        a = find_action(page, ActKind.MEMBER, target=m.name, xy=m.xy)
        if a is None:
            a = build_tap(ActKind.MEMBER, f"点成员 {n}（设技能）", n, m.xy, "ready 3", rule="R-B-02")
        if a.kind != ActKind.MEMBER or (a.xy is not None and fp.start_xy is not None and _xy_eq(a.xy, fp.start_xy)):
            return stop("编队页成员按钮和开始行动重合，停", "H-04 guard", ["H-04"])
        return act(a, f"选人模式: 给 {n} 设 H-12 技能（之后仍交给用户点开始行动）", cites,
                   pending=Pending("squad", n, {"from": "formation", "done": sorted(done),
                                                "added_done": bool(flow and pend.data.get("added_done"))
                                                or not fp.empty_slots}, ttl=6),
                   expect=Expect(kinds=[PageKind.SQUAD_PICK]))
    return Decision(kind=DecisionKind.HANDOVER, reason="选人模式: H-12 技能都已设好，交给用户（不点开始行动）",
                    cites=cites, handover_text=text, clear_pending=pend is not None)


# ==========================================================================================================
# 8. difficulty (only with --new-run; still the user's choice: every action there is NEEDS_USER)
# ==========================================================================================================
def choose_difficulty(ctx) -> tuple[Optional[int], str, list[str]]:
    ending = ctx.state.target_ending or "I"
    d = (pdget(ctx, "start.ending_default_difficulty", {}) or {}).get(ending)
    return d, f"结局{ending} 的默认难度 N{d}", _cites(ctx, ["R-S-01", "R-S-02"], "start")


def decide_difficulty(page, ctx) -> Decision:
    d, reason, cites = choose_difficulty(ctx)
    if not getattr(ctx.config, "allow_new_run", False):
        return stop(f"难度选择页: 没有 --new-run，不开新局。（建议 {reason}）", "no --new-run", cites + ["H-07"])
    return stop(f"难度选择页: 建议 N{d}（{reason}）。难度选择需要你确认后用 `pilot.py do \"{d}\"`。",
                reason, cites)

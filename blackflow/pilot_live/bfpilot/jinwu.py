"""bfpilot.jinwu - user rule 2026-11-11 20:00 （手动操作偏好） (user 2026-11-11 20:00 金乌 wins).

Wherever a 金乌___ guide conflicts with a user rule, another guide or the default script, 金乌's version is the default.
Conflicts between OTHER authors and user rules are unchanged.  Data: policy_overlays/97_user_jinwu_wins.json
(user_rules.jinwu_wins + skill_prefs.jinwu_exceptions); the record of every flipped conflict is
user_rules.jinwu_wins.flipped and pilot_specs_pending/integration2/JINWU_WINS.md.

This module only reads policy data and the run state; it imports nothing but types, so battleflow, policy_ops,
policy_shop, policy_loot and safety can all use it.  Every helper returns None / False / [] when its data is absent
(a bare policy_data.json without the overlay keeps the old behaviour).
"""
from __future__ import annotations

import re
from typing import Any, Optional

from bfpilot import types as T

CITE = "用户 2026-11-11 20:00 金乌胜"
TAG = "金乌胜（用户 11-11 20:00）"


# ----------------------------------------------------------------------------------------------------------
# data access (ctx.pd may be a PolicyData, engine.FallbackPD or a raw dict)
# ----------------------------------------------------------------------------------------------------------
def pdget(pd: Any, dotted: str, default: Any = None) -> Any:
    if pd is None:
        return default
    if hasattr(pd, "get") and not isinstance(pd, dict):
        try:
            v = pd.get(dotted, None)
            if v is not None:
                return v
        except Exception:                              # noqa: BLE001
            pass
    cur: Any = getattr(pd, "raw", pd)
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def rules(pd: Any) -> dict:
    r = pdget(pd, "user_rules.jinwu_wins", None)
    return r if isinstance(r, dict) else {}


def _norm(s: Optional[str]) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def _base(s: Optional[str]) -> str:
    s = re.sub(r"Lv\d+$", "", _norm(s))
    return re.sub(r"[(（][^)）]*[)）]", "", s)


def _stage_hit(stage: Optional[str], keys: Any) -> bool:
    st = _norm(stage)
    return bool(st) and any(k and _norm(k) in st for k in (keys or []))


def _members(state: Any, include_hired: bool = True) -> list:
    return [e for e in (getattr(state, "squad", None) or [])
            if not getattr(e, "away", False) and (include_hired or not getattr(e, "hired", False))]


def _has(state: Any, name: str, include_hired: bool = True) -> bool:
    n = _base(name)
    return any(_base(e.name) == n for e in _members(state, include_hired))


# ----------------------------------------------------------------------------------------------------------
# 1. skills (C-BB-02 / C-BB-44 / C-BB-52, part of C-BB-29): skill_prefs.jinwu_exceptions
#    user_fixed / never_change_without_user stay untouched (protected); this table is consulted first
# ----------------------------------------------------------------------------------------------------------
def skill_exception(name: str, elite: int, pd: Any, stage: Optional[str],
                    flags: Optional[dict] = None) -> Optional[dict]:
    """The skill_prefs.jinwu_exceptions row for this operator / stage / elite, or None.  A row with ``utopia_any``
    applies only when one of those 实托邦 flags is set (flags.utopia_<name>); when the flags are unknown (None) the
    row is returned with ``"conditional": True`` so the briefing can say 「倾斜沙丘版改 Sx」 without switching."""
    if not stage:
        return None
    table = pdget(pd, "skill_prefs.jinwu_exceptions", None) or {}
    if not isinstance(table, dict):
        return None
    rows = next((v for k, v in table.items() if _base(k) == _base(name)), None)
    for row in (rows if isinstance(rows, list) else [rows] if isinstance(rows, dict) else []):
        if not isinstance(row, dict) or not row.get("skill"):
            continue
        if elite < int(row.get("min_elite") or 0):
            continue
        if not _stage_hit(stage, row.get("stages")):
            continue
        ut = row.get("utopia_any") or []
        if ut:
            fl = flags or {}
            if not any(fl.get(f"utopia_{u}") is True for u in ut):
                return dict(row, conditional=True)
        return dict(row, conditional=False)
    return None


def skill_slot(row: dict) -> Optional[int]:
    m = re.match(r"\s*S(\d)", str(row.get("skill") or ""))
    return int(m.group(1)) if m else None


# ----------------------------------------------------------------------------------------------------------
# 2. briefing: 金乌's version FIRST, labelled as the default (C-BB-22/35/36/37/38/39/41/42/45/46/47/48/49/50/51/
#    56/63/67, Q-BB-04/07/09)
# ----------------------------------------------------------------------------------------------------------
BRIEF_PREFIX = "金乌版（默认，用户 11-11 20:00 金乌胜）"


def briefing_lines(pd: Any, stage: Optional[str], squad: Optional[list] = None, *, emergency: bool = False) -> list[str]:
    """One line per user_rules.jinwu_wins.briefing_first entry whose stage key matches (``a|b`` alternatives) and
    whose ``ops_all`` are all in the squad, plus briefing_ops lines for operators in the squad.  Text only (H-04)."""
    r = rules(pd)
    out: list[str] = []
    names = {_base(n) for n in (squad or [])}
    for key, ent in (r.get("briefing_first") or {}).items():
        if key.startswith("_") or not stage:
            continue
        if not _stage_hit(stage, str(key).split("|")):
            continue
        ent = ent if isinstance(ent, dict) else {"text": ent}
        if ent.get("emergency_only") and not emergency:
            continue
        need = [_base(o) for o in ent.get("ops_all") or [] if o]
        if need and (squad is None or not all(n in names for n in need)):
            continue
        if ent.get("text"):
            out.append(f"{BRIEF_PREFIX}: {ent['text']}")
    if stage and squad:
        for op, txt in (r.get("briefing_ops") or {}).items():
            if not op.startswith("_") and _base(op) in names and txt:
                out.append(f"{BRIEF_PREFIX}（{op}）: {txt}")
    return out


# ----------------------------------------------------------------------------------------------------------
# 3. recruit (C-BB-05 异客 in 金乌's 畸症 damage line; C-OSR-20 望 on 黑流地脉 floors 2-3)
# ----------------------------------------------------------------------------------------------------------
def recruit_allowed(pd: Any, state: Any, name: str) -> Optional[dict]:
    """user_rules.jinwu_wins.recruit_allow.<name> when its condition holds now, else None.  黑键 is never in this
    table (金乌 never asks for 黑键), so the user's 「黑键不招」 stays."""
    table = rules(pd).get("recruit_allow") or {}
    ent = next((v for k, v in table.items() if _base(k) == _base(name)), None)
    if not isinstance(ent, dict):
        return None
    ending = getattr(state, "target_ending", None)
    if ent.get("endings") and str(ending) not in [str(x) for x in ent["endings"]]:
        return None
    if ent.get("with_any") and not any(_has(state, o) for o in ent["with_any"]):
        return None
    if ent.get("utopia"):
        if (getattr(state, "flags", None) or {}).get(f"utopia_{ent['utopia']}") is not True:
            return None
    floors = ent.get("floors")
    if floors and getattr(state, "floor", None) not in floors:
        return None
    return ent


# ----------------------------------------------------------------------------------------------------------
# 4. 应急雇佣 (C-SH-50 / Q-SH-04): 金乌 BV1L3hG6GEkA P8 / P12 spends the hired 机械师 on an ordinary 黑流地脉 node
# ----------------------------------------------------------------------------------------------------------
def hire_use_now(pd: Any, state: Any, name: str) -> Optional[dict]:
    ent = rules(pd).get("hire_use")
    if not isinstance(ent, dict):
        return None
    if not any(_base(name) == _base(o) for o in ent.get("ops") or []):
        return None
    fl = getattr(state, "flags", None) or {}
    if ent.get("utopia") and fl.get(f"utopia_{ent['utopia']}") is not True:
        return None
    if ent.get("unless_formal") and any(_base(e.name) == _base(name) and not getattr(e, "hired", False)
                                        for e in _members(state)):
        return None
    return ent


# ----------------------------------------------------------------------------------------------------------
# 5. 前瞻性投资 deposit (C-SH-09, 金乌 CIV-61 「六层存 30 锭」) - the ONE exception to H-02, deposit only
# ----------------------------------------------------------------------------------------------------------
def investment_rule(pd: Any) -> Optional[dict]:
    inv = rules(pd).get("investment")
    if not isinstance(inv, dict) or inv.get("enabled") is False:
        return None
    try:
        if int(inv.get("amount") or 0) <= 0 or int(inv.get("floor") or 0) <= 0:
            return None
    except (TypeError, ValueError):
        return None
    return inv


def _floor_now(state: Any, page: Any = None) -> Optional[int]:
    hud = getattr(page, "hud", None)
    f = getattr(hud, "floor", None) if hud is not None else None
    return f if isinstance(f, int) else getattr(state, "floor", None)


def _cash_now(state: Any, page: Any = None) -> Optional[int]:
    for v in (getattr(getattr(page, "hud", None), "ingots", None), getattr(getattr(page, "payload", None), "ingots", None),
              getattr(state, "ingots", None)):
        if isinstance(v, int):
            return v
    return None


def deposit_flag(inv: dict) -> str:
    return f"jinwu_deposit_f{int(inv['floor'])}"


def deposit_state(state: Any, inv: dict) -> dict:
    v = (getattr(state, "flags", None) or {}).get(deposit_flag(inv))
    return v if isinstance(v, dict) else {}


def deposit_due(pd: Any, state: Any, page: Any = None) -> Optional[str]:
    """Why the 金乌 deposit should start now (open the bank from this shop page), or None.  Only on the rule's
    floor, once per run, while the cash covers the whole amount (+ keep_after)."""
    inv = investment_rule(pd)
    if inv is None:
        return None
    if _floor_now(state, page) != int(inv["floor"]):
        return None
    ds = deposit_state(state, inv)
    if ds.get("done") or ds.get("gave_up"):
        return None
    cash = _cash_now(state, page)
    need = int(inv["amount"]) + int(inv.get("keep_after") or 0)
    if cash is None or cash < need:
        return None
    return (f"金乌 CIV-61「{inv['floor']}层存 {inv['amount']} 锭」（{TAG}）：现金 {cash} ≥ {need} → 买完后存 "
            f"{inv['amount']} 锭进前瞻性投资（只存不取）")


def _tap_points(script: str) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in re.findall(r"(?:^|;|\n)\s*tap\??\s+(\d+),(\d+)\s*(?=;|\n|$)", script or "")]


def deposit_step_ok(action: Any, page: Any, state: Any, pd: Any) -> bool:
    """The narrowest H-02 exception (user 2026-11-11 20:00 金乌 wins): True only for an INVEST_DEPOSIT action that
    is exactly one coordinate tap on the deposit path of THIS page —
      SHOP               → the bank entry the page shows (余额N@x,y), on the rule's floor, cash ≥ amount;
      INVESTMENT         → 投资入口 (deposit_xy), never 余额提取 (withdraw_xy);
      INVESTMENT_CONFIRM → the 投资 (deposit) dialog's confirm, op == 'deposit', the dialog's amount known and
                           ≤ what is still to deposit, never a 提取 dialog.
    Everything else (withdraw, other pages, other kinds, scripts with more taps) stays forbidden."""
    if action is None or getattr(action, "kind", None) != T.ActKind.INVEST_DEPOSIT:
        return False
    inv = investment_rule(pd)
    if inv is None or state is None or page is None:
        return False
    if _floor_now(state, page) != int(inv["floor"]):
        return False
    ds = deposit_state(state, inv)
    if ds.get("done") or ds.get("gave_up"):
        return False
    xy = tuple(action.xy) if getattr(action, "xy", None) else None
    taps = _tap_points(getattr(action, "script", "") or "")
    if xy is None or taps != [xy]:
        return False
    if re.search(r"提取|withdraw", _norm(getattr(action, "label", "")) + _norm(getattr(action, "target", ""))):
        return False
    pl = page.payload
    if page.kind == T.PageKind.SHOP:
        if not isinstance(pl, T.ShopPage) or pl.investment_xy is None or tuple(pl.investment_xy) != xy:
            return False
        cash = _cash_now(state, page)
        return cash is not None and cash >= int(inv["amount"]) + int(inv.get("keep_after") or 0)
    if page.kind == T.PageKind.INVESTMENT:
        if not isinstance(pl, T.InvestmentPage) or pl.deposit_xy is None or tuple(pl.deposit_xy) != xy:
            return False
        if pl.withdraw_xy is not None and T.near(xy, tuple(pl.withdraw_xy), 60):
            return False
        if any(name == "余额提取" and T.near(xy, c, r) for name, c, r, _rule, _scope in T.FORBIDDEN_ZONES):
            return False                               # the fixed 余额提取 spot, even when withdraw_xy was not read
        return True
    if page.kind == T.PageKind.INVESTMENT_CONFIRM:
        if not isinstance(pl, T.InvestmentConfirm) or pl.op != "deposit" or "提取" in _norm(pl.text):
            return False
        cxy = getattr(pl, "confirm_xy", None)
        amt = getattr(pl, "amount", None)
        if cxy is None or tuple(cxy) != xy or not isinstance(amt, int) or amt <= 0:
            return False
        return amt <= remaining_deposit(state, inv)
    return False


def remaining_deposit(state: Any, inv: dict) -> int:
    ds = deposit_state(state, inv)
    return max(0, int(inv["amount"]) - int(ds.get("deposited") or 0))

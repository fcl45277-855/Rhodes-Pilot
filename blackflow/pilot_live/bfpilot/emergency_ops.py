"""bfpilot.emergency_ops - one-battle 应急干员 stay out of a battle unless that battle needs them.

User, 2026-11-13 16:30 (run 25 F1 急不可耐; the opening's 应急干员 机械师 was put into the formation by the game, and
开始行动 brought up 「应急干员机械师将在本次战斗后离开，是否要继续？」; the user pressed 取消 and removed him):
  「不要带机械师」「只有需要的时候才带机械师，现在的机械师是临时的，只能用一次」

Rule data: policy_overlays/93b_user_emergency_ops.json (user_rules.emergency_ops).

An 应急干员 is a squad entry with `hired` set (OperatorEntry.hired: leaves after one battle).  Besides the existing
应急雇佣 sources (state.py JOINED「应急雇佣」, policy_ops hire), `mark()` sets it for every name the game calls
「应急干员X」 (the leave dialog, or that dialog text folded into another page while it fades in).

"Needed" in a battle (needed()):
  - the stage's approved auto-replay plan uses him (overlay 93 require_ops, or the operators of the plan's steps);
  - the user's stage skill rules name him for that stage (skill_prefs.user_stage_skills, overlay 92:
    毛绒游戏 / 铁腕迷思 机械师 S3);
  - flags.use_emergency_ops names him (true = every 应急干员; a name; a list of names).
Anything else: he is not taken into the battle.  Text helpers only; the taps live in autoreplay (auto-replay) and
the hand-off text in battleflow (user mode: no taps, H-04).
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Optional

from bfpilot import types as T

OVERLAY_KEY = "user_rules.emergency_ops"
CITE = "用户 2026-11-13 16:30「只有需要的时候才带机械师，现在的机械师是临时的，只能用一次」"
DEFAULT_LINE = "应急干员{name}在编队里：只能用一次，这关不需要他 → 移出再开始（用户 11-13）"
_LEAVES_RE = re.compile(r"应急干员\s*([^\s，,。.?？!！@|:：]+?)\s*将在本次战斗后离开")


def base(s: Any) -> str:
    s = re.sub(r"\s+", "", str(s or ""))
    s = re.sub(r"Lv\d+$", "", s)
    return re.sub(r"[(（][^)）]*[)）]", "", s)


def same(a: Any, b: Any) -> bool:
    """Same operator; a formation OCR tail of ≥3 glyphs counts (「安洁莉娜」 for 予愿安洁莉娜, autoreplay.match)."""
    x, y = base(a), base(b)
    if not x or not y:
        return False
    return x == y or (len(y) >= 3 and x.endswith(y)) or (len(x) >= 3 and y.endswith(x))


def leaving_names(lines: Iterable[Any]) -> list[str]:
    """Names in 「应急干员X将在本次战斗后离开」 (dialog text / info lines), in order, no duplicates."""
    out: list[str] = []
    for ln in lines or []:
        for m in _LEAVES_RE.finditer(str(ln or "")):
            n = base(m.group(1))
            if n and n not in out:
                out.append(n)
    return out


def _pdget(pd: Any, key: str, default: Any = None) -> Any:
    if pd is None:
        return default
    try:
        v = pd.get(key, None)
    except Exception:
        return default
    return default if v is None else v


def rule(pd: Any) -> dict:
    r = _pdget(pd, OVERLAY_KEY, {})
    return r if isinstance(r, dict) else {}


SINGLE_USE_SOURCES = ("support_temp", "emergency")
FORMATION_FLAG = "_battle_formation"          # {"names": [...] | None, "step": n, "spent": bool}
SPENT_FLAG = "single_use_spent"               # names of one-battle operators already used up this run


def is_emergency(o: Any) -> bool:
    """A one-battle operator: hired (应急雇佣 / the leave dialog) or the run's temporary support 机械师 (source
    support_temp / emergency — user 2026-11-13 「现在的机械师是临时的，只能用一次」)."""
    return bool(getattr(o, "hired", False)) or (getattr(o, "source", "") or "") in SINGLE_USE_SOURCES


def spent_names(st: Any) -> list[str]:
    return [base(x) for x in ((getattr(st, "flags", None) or {}).get(SPENT_FLAG) or []) if x]


def note_formation(st: Any, page: Any, step: int = 0) -> bool:
    """Remember who stands in the battle formation (the last formation page before the battle wins).  Returns True
    when a formation was recorded."""
    fp = getattr(page, "payload", None) if page is not None else None
    if st is None or not isinstance(fp, T.FormationPage):
        return False
    names = [base(m.name) for m in (fp.members or []) if base(getattr(m, "name", ""))]
    st.flags[FORMATION_FLAG] = {"names": names, "step": step, "spent": False}
    return True


def spend_after_battle(st: Any, step: int = 0, *, require_formation: bool = False) -> list[str]:
    """After a battle: every one-battle operator who stood in that battle's formation is used up → removed from the
    squad and listed in flags.single_use_spent (never brought or counted again).  One not in the formation (the
    user took him out) stays.  Formation unknown: the old rule — hired ones leave (R-SH-30), the temporary support
    机械师 stays.  Idempotent per battle (the formation record is marked spent).  Returns the names removed."""
    if st is None:
        return []
    rec = st.flags.get(FORMATION_FLAG)
    if isinstance(rec, dict) and rec.get("spent"):
        return []
    names = rec.get("names") if isinstance(rec, dict) else None
    if names is None and require_formation:
        return []                       # (battleflow: the result page's own bookkeeping keeps the old rule)
    gone, keep = [], []
    for o in st.squad or []:
        if not is_emergency(o) or getattr(o, "away", False):
            keep.append(o)
        elif names is None:
            (gone if getattr(o, "hired", False) else keep).append(o)
        elif base(o.name) in names:
            gone.append(o)
        else:
            keep.append(o)
    st.squad = keep
    st.flags[FORMATION_FLAG] = {"names": names, "step": step, "spent": True}
    if gone:
        spent = list(st.flags.get(SPENT_FLAG) or [])
        for o in gone:
            if base(o.name) not in spent:
                spent.append(base(o.name))
        st.flags[SPENT_FLAG] = spent
    return [o.name for o in gone]


def mark(st: Any, name: str, step: int = 0) -> bool:
    """Record that `name` is a one-battle 应急干员 (hired + temp).  Returns True when the state changed."""
    n = base(name)
    if not n or st is None:
        return False
    spent = list((getattr(st, "flags", None) or {}).get(SPENT_FLAG) or [])
    if n in spent and hasattr(st, "flags"):
        # the dialog names him again: he IS on this formation (a new one-battle hire of the same name) → usable again
        st.flags[SPENT_FLAG] = [x for x in spent if x != n]
    for o in st.squad or []:
        if base(o.name) == n:                         # exact: 安洁莉娜 is not 予愿安洁莉娜
            changed = not (o.hired and o.temp)
            o.hired, o.temp = True, True
            if (o.source or "") in ("", "formation", "support_temp"):
                o.source, changed = "emergency", True
            return changed
    st.squad.append(T.OperatorEntry(name=n, temp=True, hired=True, source="emergency", joined_step=step))
    return True


def mark_from_lines(st: Any, lines: Iterable[Any], step: int = 0) -> list[str]:
    """mark() every 「应急干员X将在本次战斗后离开」 name in the lines -> the names newly marked."""
    return [n for n in leaving_names(lines) if mark(st, n, step)]


def _flag_names(flags: Optional[dict]) -> tuple[bool, list[str]]:
    v = (flags or {}).get("use_emergency_ops")
    if v is True:
        return True, []
    if isinstance(v, str) and v.strip():
        return False, [x for x in re.split(r"[,，、\s]+", v) if x]
    if isinstance(v, (list, tuple)):
        return False, [str(x) for x in v if x]
    return False, []


def plan_ops(pd: Any, stage: Optional[str], plans_dir: Optional[str] = None) -> list[str]:
    """Operators the stage's approved auto-replay plan(s) use (overlay 93 require_ops + the plan's step operators).
    An entry the user switched off (enabled: false) is still the user's play for that stage, so it counts."""
    if not stage:
        return []
    from bfpilot import autoreplay as AR             # lazy: autoreplay imports this module
    out: list[str] = []
    for e in AR.entries(pd):
        if e.get("stage") != stage or "用户" not in str(e.get("approved") or ""):
            continue
        out += [str(x) for x in e.get("require_ops") or []]
        try:
            rp, _ = AR.build_replay(e, plans_dir)
        except Exception:
            rp = None
        if rp is not None:
            out += [str(x) for x in rp.required]
            out += [s.operator for s in rp.steps if s.operator]
    return list(dict.fromkeys(x for x in out if x))


def stage_skill_ops(pd: Any, stage: Optional[str]) -> list[str]:
    """Operators the user's stage skill rules name for this stage (skill_prefs.user_stage_skills, overlay 92)."""
    uss = _pdget(pd, "skill_prefs.user_stage_skills", {}) or {}
    row = uss.get(stage) if isinstance(uss, dict) and stage else None
    if not isinstance(row, dict):
        return []
    return [k for k in row if k not in ("cite", "note", "why")]


def needed(name: str, stage: Optional[str], pd: Any, flags: Optional[dict] = None,
           extra: Iterable[str] = (), plans_dir: Optional[str] = None) -> tuple[bool, str]:
    """(needed, why).  extra: operators the caller's own plan uses (the matched auto-replay)."""
    if any(same(name, x) for x in extra or ()):
        return True, "自动重放打法用到他"
    if any(same(name, x) for x in plan_ops(pd, stage, plans_dir)):
        return True, "这关的用户打法（overlay 93）用到他"
    if any(same(name, x) for x in stage_skill_ops(pd, stage)):
        return True, "用户给这关定了他的技能（user_stage_skills）"
    every, names = _flag_names(flags)
    if every or any(same(name, x) for x in names):
        return True, "flags.use_emergency_ops"
    return False, ""


def emergency_entries(st: Any) -> list:
    return [o for o in (getattr(st, "squad", None) or []) if is_emergency(o) and not getattr(o, "away", False)]


def unneeded_members(st: Any, fp: Any, pd: Any, stage: Optional[str], extra: Iterable[str] = (),
                     plans_dir: Optional[str] = None) -> list:
    """Formation members (T.Member) that are 应急干员 this battle does not need.  A non-hired entry (a real recruit
    of the same operator) is never listed."""
    ems = emergency_entries(st)
    if not ems or fp is None:
        return []
    real = [o for o in st.squad or [] if not is_emergency(o)]
    out = []
    for m in getattr(fp, "members", None) or []:
        # exact name only (a tail match would take 安洁莉娜 for 予愿安洁莉娜): removing the wrong card is worse
        # than leaving him in
        if not any(base(m.name) == base(o.name) for o in ems):
            continue
        if any(base(m.name) == base(o.name) for o in real):
            continue                                  # the real recruit of the same name: never touched
        if needed(m.name, stage, pd, getattr(st, "flags", None), extra, plans_dir)[0]:
            continue
        out.append(m)
    return out


def handover_lines(st: Any, page: Any, pd: Any, stage: Optional[str]) -> list[str]:
    """User mode (H-04: the pilot does not pick operators): one warning line per unneeded 应急干员 on the formation."""
    fp = getattr(page, "payload", None) if page is not None else None
    if not isinstance(fp, T.FormationPage):
        return []
    tmpl = str(rule(pd).get("handover_line") or DEFAULT_LINE)
    out = []
    for m in unneeded_members(st, fp, pd, stage):
        try:
            out.append(tmpl.format(name=base(m.name)))
        except (KeyError, IndexError, ValueError):
            out.append(DEFAULT_LINE.format(name=base(m.name)))
    return out

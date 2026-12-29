"""bfpilot.profiles - squad profiles and squad selection (pilot v0.3).  Owner: implementer A (core).

Specs (read at run time, never written):
  specs/squad_profile_文明开化.json / squad_profile_多边贸易.json / squad_profile_通用.json   (CC-01, CC-MB-05)
  specs/squad_profile_堡垒战术.json (sub-profile on 通用, CC-FT-01)
  specs/squad_profile_踏足遍历.json (sub-profile on 通用, VOD-PM-SP-01; minimal: support + documented gaps)
  specs/squad_profile_突击战术.json (sub-profile on 通用, GAP-PH-01; minimal: main C, trio medic, recruits, 协议券)
  specs/squad_selection.json                                                             (SEL-01..12, CC-14)
  specs/USER_SQUAD_RULE.md: choose the easiest / most likely to high-roll squad for the target ending; no
  variety rotation; only the two T0 squads (文明开化, 多边贸易) get dedicated profiles, every other squad uses 通用.

What lives here (pure functions + two read-only data sources):
  * the overlay: `build_overlay(base_raw, key, vars, funcs)` deep-merges one profile into a COPY of policy_data
    (opening → start.*, floors.<n>.node_value_overrides → node_value.<n>, floors.<n>.hunt_policy → hunt_policy.<n>,
    node_value_modifiers+ → node_value.modifiers, policy_overrides.<dotted.path>, conditional_overrides).  Merge
    rules (every profile's overlay.merge_rules): dict → recursive; list / scalar → replace; key ending '+' → append;
    value null → delete.  The file on disk is never changed.  Protected keys (user rules: no investment, never
    直接耗尽行动力, no originite, battles are the user's, life ≤7 → no 居民据点 / 守卫和平, never-discard parts,
    the user-fixed skills, the squad tables) are restored / clamped after the merge, and override paths that touch
    them are refused (`OverlayResult.blocked`).  Profile `vars` never shadow page readings, user-only switches or
    engine flags (`var_reserved`).  Safety review v0.3 (TEST_REPORT §14); safety.py re-checks the H-06 / H-11 data
    itself and does not rely on this clamp.
  * which profile applies: `profile_for(squad, lifegame_fin)` — 文明开化 → its profile; 多边贸易 only when 「鳍」 is
    known to be lit (else it is an ordinary squad); every other known squad → 通用; no squad yet → none.
    `sub_profile_for(squad, key)` adds a squad-specific profile stacked on the family one (SUB_PROFILES: 堡垒战术 on
    通用, user 2026-11-11 18:55; specs/squad_profile_堡垒战术.json) - the family key stays the active profile key.
  * account facts: `Roster` (blackflow.db op_roster, read-only), `card_level` (选分队 card text → upgrade band, from
    rc_squads), `lifegame_facts` (生命游戏 nodes the state recorded).
  * squad selection: `choose_squad(...)` implements squad_selection.json (fallback_order, prerequisites, switches,
    IV_civ_first, high-roll); it never invents a squad outside the table (→ STOP and ask).

Conditions use the existing safe evaluator (policy_events._fallback_eval, 3-valued: unknown → None).
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from bfpilot import types as T

SPECS_DIR = os.path.join(T.PILOT_DIR, "specs")
PROFILE_KEYS = ("文明开化", "多边贸易", "通用", "堡垒战术", "踏足遍历", "突击战术")
T0_SQUADS = ("文明开化", "多边贸易")
# user 2026-11-11 18:55 「让堡垒分队能够应用到所有的攻略和学到的视频内容」「全部写到脚本里面」: a squad-specific
# profile stacked ON TOP of its family profile (base → 通用 → 堡垒战术).  The family key stays the active profile
# key (policy_ops.squad_profile / PolicyData.profile_key are still '通用', so every 通用 code path is unchanged);
# the sub-profile only adds its own data (opening, modifiers, policy_overrides, recruit plan, briefing rows).
SUB_PROFILES = {"堡垒战术": "通用", "踏足遍历": "通用", "突击战术": "通用"}
# GAP-PH-01 (幻术杯 pharmarcist BV1npW16tEHp, 突击战术 赤刃明霄陈开): the minimal 突击战术 sub-profile
# (specs/squad_profile_突击战术.json: main C 赤刃明霄陈, opening medic 阿米娅, discounted 塔露拉 / 凛御银灰, 突击协议 tickets
# on every floor).  Module switch: off = the old 通用-only 突击 (main C fallback 维什戴尔, 褐果 trio).
TUJI_SUB_ON = True                      # test switch: GAP-PH-01 突击战术 sub-profile
# VOD-PM-SP-01 (幻术杯 飘渺 BV1f7WD6KEwu 00:45 + 天离 BV1k3W86SEo8: 2/2 踏足选手开局拿空间租赁): the minimal 踏足遍历
# sub-profile (specs/squad_profile_踏足遍历.json).  Module switch: old exact tests that expect the 通用-only 踏足 data
# (林间代步) patch it off.
TAZU_SUB_ON = True
ENDINGS = ("I", "II", "III", "IV")
TIER_RANK = {"T0": 0, "第二档": 1, "第三档": 2, "有分歧": 3, "弱": 4, "最弱": 5}

# ----------------------------------------------------------------------------------------------------------
# text helpers
# ----------------------------------------------------------------------------------------------------------
def norm(s: Optional[str]) -> str:
    """NFKC, whitespace removed (same contract as parse.norm / policy_ops.norm)."""
    if not s:
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s)))


def textkey(s: Optional[str]) -> str:
    """For containment tests on card texts: NFKC, only word characters and '+' kept (OCR drops <> 【】 ，)."""
    return re.sub(r"[^\w+]", "", unicodedata.normalize("NFKC", str(s or "")))


def squad_key_of(name: Optional[str], keys) -> Optional[str]:
    """'远程战术分队' → '远程战术' (first key contained in the normalized card name)."""
    n = norm(name)
    if not n:
        return None
    best = None
    for k in keys:
        kk = norm(re.sub(r"\(.*?\)|（.*?）", "", str(k)))
        if kk and kk in n and (best is None or len(kk) > len(norm(best))):
            best = k
    return best


# ----------------------------------------------------------------------------------------------------------
# spec files
# ----------------------------------------------------------------------------------------------------------
_SPEC_CACHE: dict[str, tuple[float, Any]] = {}
_specs_dir = [SPECS_DIR]


def set_specs_dir(path: Optional[str]) -> None:
    """Tests: read specs from another folder (None → the default)."""
    _specs_dir[0] = path or SPECS_DIR
    _SPEC_CACHE.clear()


def spec_path(name: str) -> str:
    return os.path.join(_specs_dir[0], name if name.endswith(".json") else name + ".json")


def _no_constant(name: str) -> Any:
    """json.load parse_constant: NaN / Infinity are not JSON and slip past every `v < 8` clamp (NaN compares False;
    int(±inf) raises OverflowError inside safety checks).  Safety review v0.3: a spec carrying one is refused."""
    raise ValueError(f"non-finite number {name} in a spec file")


def load_spec(name: str) -> Optional[dict]:
    """A spec json by file stem ('squad_selection', 'squad_profile_通用'); cached by mtime; None when missing,
    unreadable, not a JSON object, or carrying NaN / Infinity (a broken profile = no profile: plain policy_data)."""
    p = spec_path(name)
    try:
        mt = os.path.getmtime(p)
    except OSError:
        return None
    hit = _SPEC_CACHE.get(p)
    if hit is not None and hit[0] == mt:
        return hit[1]
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f, parse_constant=_no_constant)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    _SPEC_CACHE[p] = (mt, data)
    return data


def load_profile(key: str) -> Optional[dict]:
    return load_spec(f"squad_profile_{key}") if key in PROFILE_KEYS else None


# ----------------------------------------------------------------------------------------------------------
# conditions (the existing safe evaluator)
# ----------------------------------------------------------------------------------------------------------
def evaluate(expr: Any, vars: dict, funcs: Optional[dict] = None) -> Optional[bool]:
    """3-valued: True / False / None (unknown or not understood).  Python-literal booleans pass through."""
    if expr is None or expr is True:
        return True
    if expr is False:
        return False
    s = str(expr).strip()
    if s in ("True", "true"):
        return True
    if s in ("False", "false"):
        return False
    from bfpilot import policy_events as _pe        # lazy: policy_events imports policy_common
    val, _missing, err = _pe._fallback_eval(s, dict(vars or {}), dict(funcs or {}))
    if err:
        return None
    return val


# ----------------------------------------------------------------------------------------------------------
# merge rules (overlay.merge_rules of every profile)
# ----------------------------------------------------------------------------------------------------------
def _clean(v: Any) -> Any:
    """A fresh copy with merge markers resolved: keys 'x+' → 'x', None values dropped (nothing to delete)."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if x is None:
                continue
            out[k[:-1] if isinstance(k, str) and k.endswith("+") else k] = _clean(x)
        return out
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return copy.deepcopy(v)


def merge_key(dst: dict, key: str, val: Any) -> None:
    """Merge one key into dst: 'k+' appends; None deletes; dict into dict recurses; anything else replaces."""
    if isinstance(key, str) and key.endswith("+"):
        k = key[:-1]
        items = _clean(val) if isinstance(val, list) else [_clean(val)]
        cur = dst.get(k)
        dst[k] = (list(cur) if isinstance(cur, list) else ([] if cur is None else [cur])) + items
        return
    if val is None:
        dst.pop(key, None)
        return
    if isinstance(val, dict) and isinstance(dst.get(key), dict):
        for k2, v2 in val.items():
            merge_key(dst[key], k2, v2)
        return
    dst[key] = _clean(val)


_SEG = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def split_path(path: str) -> list:
    """'exits.dead_end_options_order[0].if' → ['exits', 'dead_end_options_order', 0, 'if']."""
    out: list = []
    for m in _SEG.finditer(path):
        out.append(m.group(1) if m.group(1) is not None else int(m.group(2)))
    return out


def get_path(root: Any, path: str, default: Any = None) -> Any:
    cur = root
    for s in split_path(path):
        if isinstance(s, int):
            if not isinstance(cur, list) or s >= len(cur):
                return default
            cur = cur[s]
        else:
            if not isinstance(cur, dict) or s not in cur:
                return default
            cur = cur[s]
    return cur


def apply_path(root: dict, path: str, val: Any, *, replace: bool = False) -> bool:
    """Write val at a dotted path (with [n] list indexes and an optional trailing '+') by the merge rules.
    replace=True: the target is replaced whole (targets marked 整体替换).  False when the path cannot be reached."""
    append = path.endswith("+")
    segs = split_path(path[:-1] if append else path)
    if not segs:
        return False
    cur: Any = root
    for i, s in enumerate(segs[:-1]):
        nxt = segs[i + 1]
        if isinstance(s, int):
            if not isinstance(cur, list) or s >= len(cur):
                return False
            cur = cur[s]
            continue
        if not isinstance(cur, dict):
            return False
        if s not in cur or cur[s] is None:
            if isinstance(nxt, int):
                return False
            cur[s] = {}
        cur = cur[s]
    last = segs[-1]
    if isinstance(last, int):
        if not isinstance(cur, list) or last >= len(cur) or append:
            return False
        if val is None:
            return False
        if isinstance(val, dict) and isinstance(cur[last], dict) and not replace:
            for k2, v2 in val.items():
                merge_key(cur[last], k2, v2)
        else:
            cur[last] = _clean(val)
        return True
    if not isinstance(cur, dict):
        return False
    if replace and not append:
        if val is None:
            cur.pop(last, None)
        else:
            cur[last] = _clean(val)
        return True
    merge_key(cur, last + ("+" if append else ""), val)
    return True


# ----------------------------------------------------------------------------------------------------------
# protected keys (user rules; enforced after every overlay)
# ----------------------------------------------------------------------------------------------------------
_FORBIDDEN_PATH = re.compile(r"invest|投资|withdraw|deposit|提取|取钱|存钱|originite|源石(?!锭)|至纯|直接耗尽|"
                             r"exhaust|press_exhaust|formation_mode|battle_mode|start_battle|开始行动", re.I)
_PROTECTED_ROOTS = ("config_defaults", "safety", "data_only_keys")
# Safety review v0.3: + the squad-choice tables of the v0.2 fallback (the squad is chosen by squad_selection.json
# before any profile applies; a stale profile must not reorder it) and the user-fixed skills (H-12: the pilot sets
# them on the 「招募并增益」 recruit page and quotes them in every hand-off note).
_PROTECTED_PATHS = ("thresholds.investment_withdraw", "shops.strange_merchant.investment", "hunt_policy.trigger_method",
                    "start.squad_by_ending", "start.squad_never", "skill_prefs.user_fixed",
                    "skill_prefs.never_change_without_user", "config_defaults.battle_mode")
SETTLEMENT_MIN_LIFE = 8          # user rule: life ≤7 → never 居民据点 (thresholds.settlement_min_life)
# Life floors a profile may raise but never lower (H-06: 居民据点 and 「守卫和平！」; R-F-23: the floor-3 boss gate)
LIFE_FLOOR_KEYS = {"settlement_min_life": SETTLEMENT_MIN_LIFE, "peace_guard_defend_min_life": 8,
                   "floor3_boss_min_life": 8}
# list keys a profile may only extend (H-11 never_discard; 「离开黑池」 R-F-21)
_KEEP_ITEMS = ("never_discard", "exits.dead_end_never")


def path_blocked(path: str) -> Optional[str]:
    p = path.rstrip("+")
    if _FORBIDDEN_PATH.search(p):
        return "touches a user-rule key (investment / 直接耗尽 / originite / battle start)"
    root = split_path(p)[0] if split_path(p) else ""
    if root in _PROTECTED_ROOTS:
        return f"'{root}' is protected"
    for q in _PROTECTED_PATHS:
        if p == q or p.startswith(q + ".") or q.startswith(p + "."):
            return f"'{q}' is protected"
    return None


def finite_number(v: Any) -> bool:
    """int / float, not bool, not NaN / ±inf."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def enforce_protected(raw: dict, base: dict) -> list[str]:
    """Restore protected keys from base, clamp the life floors, keep the never-lists and the floors where 居民据点
    spawn.  Returns notes."""
    notes: list[str] = []
    # a top-level section the base has as a dict / list must stay one (a 'null' override would delete e.g. all
    # thresholds and every reader would fall back to its own default)
    for k, bv in base.items():
        if isinstance(bv, (dict, list)) and not isinstance(raw.get(k), type(bv)):
            raw[k] = copy.deepcopy(bv)
            notes.append(f"restored {k} (wrong type)")
    for root in _PROTECTED_ROOTS:
        if root in base and raw.get(root) != base[root]:
            raw[root] = copy.deepcopy(base[root])
            notes.append(f"restored {root}")
    for q in _PROTECTED_PATHS:
        b = get_path(base, q, None)
        if b is not None and get_path(raw, q, None) != b:
            apply_path(raw, q, b, replace=True)
            notes.append(f"restored {q}")
    th = raw.get("thresholds")
    if isinstance(th, dict):
        for k, floor_v in LIFE_FLOOR_KEYS.items():
            v = th.get(k)
            if not finite_number(v) or v < floor_v:
                b = get_path(base, f"thresholds.{k}", floor_v)
                th[k] = max(floor_v, int(b) if finite_number(b) else floor_v)
                notes.append(f"clamped thresholds.{k} ≥ {floor_v}")
    for q in _KEEP_ITEMS:
        never = get_path(base, q, None)
        cur = get_path(raw, q, None)
        if not isinstance(never, list):
            continue
        if not isinstance(cur, list):
            apply_path(raw, q, never, replace=True)
            notes.append(f"restored {q} (not a list)")
            continue
        missing = [x for x in never if x not in cur]
        if missing:
            cur.extend(copy.deepcopy(missing))
            notes.append(f"kept {q} {missing}")
    # H-06 / R-F-67: where 居民据点 spawn is a game fact.  A profile may change the score (0 = never a goal), but a
    # floor whose base score is a number keeps a number: 'null' (「本层不出」) or text there would switch off the
    # 「未知的凶戾 may be the 据点」 gate of policy_nodes / safety on that floor.
    nv_base, nv = base.get("node_value"), raw.get("node_value")
    if isinstance(nv_base, dict) and isinstance(nv, dict):
        for fl, tbl in nv_base.items():
            if not isinstance(tbl, dict) or not finite_number(tbl.get("settlement")):
                continue
            cur = nv.get(fl)
            if not isinstance(cur, dict):
                nv[fl] = copy.deepcopy(tbl)
                notes.append(f"restored node_value.{fl}")
            elif not finite_number(cur.get("settlement")):
                cur["settlement"] = tbl["settlement"]
                notes.append(f"restored node_value.{fl}.settlement (居民据点 spawn on floor {fl})")
    return notes


# ----------------------------------------------------------------------------------------------------------
# which profile
# ----------------------------------------------------------------------------------------------------------
def profile_for(squad: Optional[str], lifegame_fin: Optional[bool] = None) -> Optional[str]:
    """Which profile applies (user rule 11-10 19:45, specs/USER_SQUAD_RULE.md): 文明开化 → its own; 多边贸易 with
    「鳍」 lit → its own; every other squad → 通用.  lifegame_fin unknown counts as False (多边 profile: 「null = 未知
    → overlay 不激活」 → 通用).  Safety review v0.3: the rule is code, not data — a profile's overlay.activate_if
    can only narrow its own activation (a T0 profile whose condition fails falls back to 通用); it can never claim
    another squad (an activate_if of 'True' in squad_profile_文明开化.json used to apply it to every squad)."""
    sq = norm(squad)
    if not sq:
        return None
    fin = bool(lifegame_fin)
    if "文明开化" in sq:
        key = "文明开化"
    elif "多边贸易" in sq and fin:
        key = "多边贸易"
    else:
        return "通用"
    cond = ((load_profile(key) or {}).get("overlay") or {}).get("activate_if")
    if cond and not evaluate(cond, {"squad": sq, "lifegame_fin": fin}):
        return "通用"
    return key


def sub_profile_for(squad: Optional[str], key: Optional[str]) -> Optional[str]:
    """The squad-specific profile stacked on the family profile `key` (SUB_PROFILES), or None.  Like profile_for the
    rule is code: the sub-profile file's overlay.activate_if can only narrow it, and a missing / broken file = None."""
    sq = norm(squad)
    if not sq or not key:
        return None
    for sub, parent in SUB_PROFILES.items():
        if parent != key or norm(sub) not in sq:
            continue
        if sub == "踏足遍历" and not TAZU_SUB_ON:
            continue
        if sub == "突击战术" and not TUJI_SUB_ON:
            continue
        prof = load_profile(sub)
        if prof is None:
            return None
        cond = (prof.get("overlay") or {}).get("activate_if")
        if cond and not evaluate(cond, {"squad": sq}):
            return None
        return sub
    return None


# ----------------------------------------------------------------------------------------------------------
# overlay
# ----------------------------------------------------------------------------------------------------------
@dataclass
class OverlayResult:
    key: Optional[str]
    raw: dict
    version: str = ""
    applied: list[str] = field(default_factory=list)       # paths written
    blocked: list[str] = field(default_factory=list)       # 'path: why'
    conditional: dict[str, Any] = field(default_factory=dict)   # key → True / False / None (applies_if)
    deferred: dict[str, str] = field(default_factory=dict)      # expression-valued overrides kept aside
    notes: list[str] = field(default_factory=list)
    sub: Optional[str] = None                              # sub-profile stacked on the family profile (堡垒战术)
    sub_version: str = ""


def _target_of(spec: str) -> tuple[str, bool]:
    """'start.support_rank (新键, data_only)' → ('start.support_rank', False); 「整体替换」 → replace=True."""
    s = str(spec)
    replace = "整体替换" in s
    s = re.split(r"\s*[（(]", s, maxsplit=1)[0].strip()
    return s, replace


def _write(raw: dict, res: OverlayResult, path: str, val: Any, replace: bool = False) -> None:
    why = path_blocked(path)
    if why:
        res.blocked.append(f"{path}: {why}")
        return
    if apply_path(raw, path, val, replace=replace):
        res.applied.append(path)
    else:
        res.blocked.append(f"{path}: path not reachable in policy_data")


def _apply_profile(raw: dict, res: OverlayResult, prof: dict, vars: dict, funcs: dict) -> None:
    """Steps 1-5 of one profile file onto raw (in place).  Shared by a family profile and its sub-profile."""
    targets = ((prof.get("overlay") or {}).get("targets") or {})
    # 1. opening.* → start.* (only the targets the profile lists)
    opening = prof.get("opening") or {}
    for src, dst in targets.items():
        if not src.startswith("opening."):
            continue
        name = src.split(".", 1)[1]
        if name not in opening:
            continue
        path, replace = _target_of(dst)
        _write(raw, res, path, opening[name], replace=replace)
    # 2. floors.<n>.node_value_overrides / hunt_policy
    for n, fl in (prof.get("floors") or {}).items():
        if not isinstance(fl, dict) or not str(n).isdigit():
            continue
        nvo = fl.get("node_value_overrides")
        if isinstance(nvo, dict) and nvo:
            _write(raw, res, f"node_value.{n}", nvo)
        hp = fl.get("hunt_policy")
        if isinstance(hp, dict) and hp:                   # null = 不动
            _write(raw, res, f"hunt_policy.{n}", hp)
    # 3. node_value_modifiers+ (appended after the default M-01..; conditions name the squad)
    mods = prof.get("node_value_modifiers+")
    if isinstance(mods, list) and mods:
        _write(raw, res, "node_value.modifiers+", mods)
    # 4. policy_overrides (unconditional)
    for path, val in (prof.get("policy_overrides") or {}).items():
        _write(raw, res, path, val)
    # 5. conditional_overrides (CC-MB-05): applies_if → value / else; unknown → no override (default stays)
    for co in prof.get("conditional_overrides") or []:
        if not isinstance(co, dict) or not co.get("key"):
            continue
        path = str(co["key"])
        val = evaluate(co.get("applies_if"), vars, funcs) if "applies_if" in co else True
        res.conditional[path] = val
        if val is None:
            continue
        if val:
            new = co.get("value")
        elif "else" in co and not (isinstance(co["else"], str) and co["else"].startswith("default")):
            new = co["else"]
        else:
            continue
        cur = get_path(raw, path, None)
        if isinstance(new, str) and cur is not None and not isinstance(cur, str):
            # an expression where policy_data has a number / bool: consumers would crash on it → kept aside
            # under _profile_conditions until the consumer evaluates it (needs code, see the profile's status)
            res.deferred[path] = new
            continue
        _write(raw, res, path, new)


def build_overlay(base: dict, key: Optional[str], vars: Optional[dict] = None,
                  funcs: Optional[dict] = None, sub: Optional[str] = None) -> OverlayResult:
    """policy_data (base, not modified) + profile `key` → OverlayResult with the merged copy in .raw.
    A sub-profile (SUB_PROFILES, e.g. 堡垒战术 on 通用) is stacked on its family profile: `build_overlay(base, '堡垒战术')`
    and `build_overlay(base, '通用', sub='堡垒战术')` are the same merge; .key is then the family key ('通用') and
    .sub the sub-profile.  A missing / broken sub-profile file leaves the family overlay alone (note only)."""
    if key in SUB_PROFILES:
        key, sub = SUB_PROFILES[key], key
    raw = copy.deepcopy(base)
    res = OverlayResult(key=key, raw=raw)
    prof = load_profile(key) if key else None
    if prof is None:
        if key:
            res.notes.append(f"profile {key} not found")
            res.key = None
        return res
    res.version = str(prof.get("version") or prof.get("date") or "")
    vars = dict(vars or {})
    funcs = dict(funcs or {})
    _apply_profile(raw, res, prof, vars, funcs)
    sprof = None
    if sub and SUB_PROFILES.get(sub) == key:
        sprof = load_profile(sub)
        if sprof is None:
            res.notes.append(f"sub-profile {sub} not found")
        else:
            res.sub = sub
            res.sub_version = str(sprof.get("version") or sprof.get("date") or "")
            _apply_profile(raw, res, sprof, vars, funcs)
    if res.deferred:
        raw["_profile_conditions"] = dict(res.deferred)
    # 6. protected keys (once, after the whole stack)
    res.notes += enforce_protected(raw, base)
    raw["_profile"] = {"key": key, "version": res.version, "squad_key": prof.get("squad_key"),
                       "applied": len(res.applied), "blocked": list(res.blocked)}
    if res.sub:
        raw["_profile"].update({"sub": res.sub, "sub_version": res.sub_version,
                                "sub_squad_key": (sprof or {}).get("squad_key")})
    return res


# Safety review v0.3: names a profile's `vars` may not define.  derive_vars puts profile vars into ctx.vars, and
# policy_ops.build_vars / policy_events.rule_vars / policy_nodes map vars let ctx.vars WIN over what they read from
# the page and the run state.  A profile default must never stand in for a reading (life, AP, cash …), for a
# switch only the user sets (Q-10 battle options, civ_ready, 「胡」, user judgements, hunt answers) or for an engine
# flag ('_formation_picks', '_difficulty' …).  Hard checks (safety.vet) read the state directly anyway.
RESERVED_VARS = frozenset({
    # readings of the page / the run state
    "floor", "difficulty", "life", "life_raw", "life_max", "shield", "cash", "ingots", "hope", "ap", "target_ending",
    "squad", "squad_name", "squad_profile", "squad_sub_profile", "command_level", "relic_count", "box_free", "box_cap",
    "box_count",
    "mode", "step",
    # derived by policy_ops / policy_nodes (policy_common._OWNED_ELSEWHERE)
    "e2_count", "six_star_count", "team_size", "power_short", "lifegame_fin",
    # switches only the user sets (state.flags, CLI, config.json)
    "user_ok_event_battle", "allow_battle_event_options", "formation_picks", "formation_mode", "civ_ready",
    "goal_high_roll", "t0_fit_threshold", "difficulty_target", "target_ending_fixed", "squad_override",
    "floor3_boss_ack", "new_run", "allow_new_run", "strong_team", "has_arts_dps", "stable_dps", "has_heavy_blocker",
})
RESERVED_VAR_PREFIXES = ("_", "hunt_ack_f", "hunt_asked_f", "hunt_fallback_f")


def var_reserved(name: Any) -> Optional[str]:
    """Why a profile var name is refused (None = allowed)."""
    if not isinstance(name, str) or not name.strip():
        return "not a name"
    if name.startswith(RESERVED_VAR_PREFIXES):
        return "engine / user-answer prefix"
    if name in RESERVED_VARS:
        return "a page / state reading or a user-only switch"
    if _FORBIDDEN_PATH.search(name):
        return "names a user-rule action (investment / 直接耗尽 / originite / battle start)"
    return None


def profile_vars(key: Optional[str], flags: Optional[dict] = None) -> dict:
    """The profile's `vars` defaults; state.flags win (「state.flags 和页面读数优先」).  Reserved names
    (`var_reserved`) are dropped: a profile only adds variables of its own."""
    prof = load_profile(key) if key else None
    out: dict = {}
    for k, v in ((prof or {}).get("vars") or {}).items():
        if var_reserved(k):
            continue
        fv = (flags or {}).get(k)
        out[k] = fv if fv is not None else v
    return out


# ----------------------------------------------------------------------------------------------------------
# account facts: roster (blackflow.db, read-only)
# ----------------------------------------------------------------------------------------------------------
class Roster:
    """op_roster of blackflow.db (2026-11-09 OperBox scan).  owns(): True / False (no record) / None (DB not
    readable).  「无记录 ≠ 没有」 (AGENTS.md): callers say 「无记录」 in reports, and the squad selection treats a
    missing core operator as a prerequisite that is not met (it asks instead of guessing)."""

    def __init__(self, uri: str = T.DB_URI, rows: Optional[dict] = None) -> None:
        self.uri = uri
        self._rows: Optional[dict] = None if rows is None else {norm(k): dict(v) for k, v in rows.items()}
        self.error: Optional[str] = None

    def rows(self) -> Optional[dict]:
        if self._rows is not None or self.error:
            return self._rows
        try:
            con = sqlite3.connect(self.uri, uri=True)
            try:
                con.row_factory = sqlite3.Row
                cur = con.execute("SELECT name, own, elite, level, rarity, profession FROM op_roster")
                self._rows = {norm(r["name"]): dict(r) for r in cur.fetchall()}
            finally:
                con.close()
        except Exception as e:          # noqa: BLE001 - a missing DB only makes facts unknown
            self.error = f"{type(e).__name__}: {e}"
            self._rows = None
        return self._rows

    def row(self, name: str) -> Optional[dict]:
        rows = self.rows()
        if rows is None:
            return None
        return rows.get(norm(re.sub(r"\(.*?\)|（.*?）", "", name or "")))

    def owns(self, name: str) -> Optional[bool]:
        rows = self.rows()
        if rows is None:
            return None
        r = self.row(name)
        return bool(r and int(r.get("own") or 0) > 0)

    def elite(self, name: str) -> Optional[int]:
        r = self.row(name)
        return None if not r or r.get("elite") is None else int(r["elite"])

    def rarity(self, name: str) -> Optional[int]:
        r = self.row(name)
        return None if not r or r.get("rarity") is None else int(r["rarity"])


_ROSTER: list = [None]


def roster() -> Roster:
    if _ROSTER[0] is None:
        _ROSTER[0] = Roster()
    return _ROSTER[0]


def set_roster(r: Optional[Roster]) -> None:
    """Tests: inject a roster (None → the DB one again)."""
    _ROSTER[0] = r


# ----------------------------------------------------------------------------------------------------------
# account facts: squad card level (rc_squads) and 生命游戏 nodes
# ----------------------------------------------------------------------------------------------------------
# Fallback when blackflow.db is not readable: (level, distinctive text) high → low.  From rc_squads usage.
_LEVEL_FALLBACK = {
    "多边贸易": [(2, "初始携带3个枯苔藓球"), (1, "每次进入行商节点时获得1个枯苔藓球"), (0, "零件箱容量+2")],
    "文明开化": [(2, "4个随机收藏品"), (1, "2个随机收藏品"), (0, "1个随机收藏品")],
    "开拓者": [(2, "稀有的加工品"), (1, "初始携带1个加工品"), (0, "每进入一个新区域")],
    "指挥": [(1, "额外获得1点护盾"), (0, "目标生命上限+2")],
    "特勤": [(1, "初始招募机械师"), (0, "五名罗德岛预备干员")],
    "后勤": [(1, "多生苔藓"), (0, "初始源石锭+20")],
    "矛头": [(1, "时光之末"), (0, "初始目标生命值变为1")],
}
# 生命游戏 node that each upgrade band needs (rc_squads.unlock_cond_desc)
LEVEL_NODES = {"多边贸易": {0: "鳃", 1: "鳍", 2: "鳔"}, "文明开化": {0: "羽毛", 1: "顶冠", 2: "鸣管"},
               "开拓者": {0: "蹄", 1: "角", 2: "睑板"}, "指挥": {1: "分裂"}, "后勤": {1: "卵生"}, "矛头": {1: "胎生"}}
_LEVELS_CACHE: dict[str, Any] = {}


def _db_levels() -> Optional[dict]:
    if "db" in _LEVELS_CACHE:
        return _LEVELS_CACHE["db"]
    out: Optional[dict] = None
    try:
        con = sqlite3.connect(T.DB_URI, uri=True)
        try:
            out = {}
            for name, lvl, usage in con.execute("SELECT name, band_level, usage_plain FROM rc_squads"):
                k = norm(name).replace("分队", "")
                out.setdefault(k, []).append((int(lvl or 0), textkey(usage)))
        finally:
            con.close()
    except Exception:                    # noqa: BLE001
        out = None
    _LEVELS_CACHE["db"] = out
    return out


def _common_prefix(a: str, b: str) -> int:
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def card_level(squad: str, desc: Optional[str]) -> Optional[int]:
    """Upgrade band of a 选分队 card from its 卡片说明 (0 = base).  None when the text does not tell (a selected
    card shows a truncated text; OCR noise) → callers treat the upgrade as NOT confirmed (SEL-02)."""
    d = textkey(desc)
    if len(d) < 6:
        return None
    k = norm(squad).replace("分队", "")
    k = re.sub(r"\(.*?\)|（.*?）", "", k)
    levels = (_db_levels() or {}).get(k)
    if levels:
        levels = sorted(set(levels), key=lambda t: -t[0])
        for i, (lvl, usage) in enumerate(levels):
            lower = levels[i + 1][1] if i + 1 < len(levels) else ""
            cut = _common_prefix(usage, lower) if lower else 0
            distinct = usage[cut:cut + 12] if lower else usage[:10]
            if distinct and distinct in d:
                return lvl
        return None
    for lvl, txt in _LEVEL_FALLBACK.get(k, []):
        if textkey(txt) in d:
            return lvl
    return None


def lifegame_has(flags: Optional[dict], node: str) -> Optional[bool]:
    """flags.lifegame_nodes (state.observe records lit / not lit from the 生命游戏 panel; squad cards add more)."""
    nodes = (flags or {}).get("lifegame_nodes") or {}
    v = nodes.get(node) if isinstance(nodes, dict) else None
    return None if v is None else bool(v)


# ----------------------------------------------------------------------------------------------------------
# squad selection (squad_selection.json)
# ----------------------------------------------------------------------------------------------------------
_MB_DETECT = "每次进入行商节点时获得1个枯苔藓球"
_CIV_DETECT = ("4个随机收藏品", "通过追猎进入下一区域时触发实托邦概率增加")

# The 选择分队 page lists the unlocked squads in game order (rc_squads base bands: band_1 指挥 … band_24 踏足遍历;
# runs 6 / 7 showed exactly this order with 开拓者 locked).  Integration v0.3 (IT3-1): one cards_left `swipe` flings
# the list ~1662 px (run 7, 指挥@170 → 远程@215), so 突击 / 堡垒 were never on screen and endings II / III fell
# through to 多边贸易.  A card the scan did not see is therefore only 「not on the page」 when the canonical order
# proves it: it sits between two cards that were neighbours on ONE screen, or beyond a list end that was reached.
SQUAD_LIST_ORDER_FALLBACK = ("指挥", "特勤", "后勤", "矛头", "突击战术", "堡垒战术", "远程战术", "破坏战术", "高台突破",
                             "地面突破", "本源研修", "文明开化", "开拓者", "多边贸易", "地质调查", "团结阵线", "踏足遍历")
ADJ_MAX_GAP = 400          # px: two cards closer than this on one screen are list neighbours (pitch 284.5 at 1280)
_ORDER_CACHE: list = []


def squad_list_order() -> tuple:
    """Canonical order of the squad cards (rc_squads base bands by number; fallback: the static list above)."""
    if _ORDER_CACHE:
        return _ORDER_CACHE[0]
    out: tuple = SQUAD_LIST_ORDER_FALLBACK
    try:
        con = sqlite3.connect(T.DB_URI, uri=True)
        try:
            rows = con.execute("SELECT id, name FROM rc_squads WHERE id = normal_band_id").fetchall()
        finally:
            con.close()
        num = []
        for rid, name in rows:
            m = re.search(r"(\d+)$", str(rid or ""))
            if m:
                num.append((int(m.group(1)), norm(name).replace("分队", "")))
        names = tuple(dict.fromkeys(n for _, n in sorted(num)))
        if len(names) >= 10 and all(k in names for k in ("堡垒战术", "远程战术", "多边贸易")):
            out = names
    except Exception:                    # noqa: BLE001 - the static order is the same data
        pass
    _ORDER_CACHE.append(out)
    return out


def list_index(key: Optional[str]) -> Optional[int]:
    k = norm(key).replace("分队", "")
    order = squad_list_order()
    return order.index(k) if k in order else None


def screen_pairs(visible) -> list[list[str]]:
    """Neighbouring cards on THIS screen ([left key, right key]) in canonical order.  visible: [(name, desc[, x])]."""
    order = squad_list_order()
    keys = []
    for v in visible:
        k = squad_key_of(v[0], order)
        x = v[2] if len(v) > 2 else None
        if k:
            keys.append((k, x))
    if keys and all(x is not None for _, x in keys):
        keys.sort(key=lambda t: t[1])
    out = []
    for (a, xa), (b, xb) in zip(keys, keys[1:]):
        if xa is not None and xb is not None and abs(xb - xa) > ADJ_MAX_GAP:
            continue
        ia, ib = list_index(a), list_index(b)
        if ia is not None and ib is not None and ia < ib:
            out.append([a, b])
    return out


def known_absent(key: str, adj, first: Optional[str], last: Optional[str]) -> Optional[bool]:
    """True: the page provably has no such card (bracketed by neighbours seen on one screen, or beyond a reached
    list end).  False: it may have been skipped.  None: not a squad of the canonical list (old behaviour)."""
    i = list_index(key)
    if i is None:
        return None
    for a, b in adj or []:
        ia, ib = list_index(a), list_index(b)
        if ia is not None and ib is not None and ia < i < ib:
            return True
    il = list_index(last) if last else None
    if il is not None and i > il:
        return True
    i0 = list_index(first) if first else None
    if i0 is not None and i < i0:
        return True
    return False


@dataclass
class SquadFacts:
    target_ending: str = "I"
    difficulty: Optional[int] = None
    flags: dict = field(default_factory=dict)
    roster: Optional[Roster] = None
    override: Optional[str] = None            # the user named a squad (SEL-01)


@dataclass
class SquadChoice:
    action: str                               # pick | scroll_left | scroll_right | stop
    name: Optional[str] = None                # card name on the page
    key: Optional[str] = None                 # squad key ('远程战术')
    reason: str = ""
    cites: list[str] = field(default_factory=list)
    report: dict = field(default_factory=dict)
    facts: dict = field(default_factory=dict) # flags to remember (lifegame_nodes, squad_level, …)


def _strip_star(x: str) -> str:
    return str(x).rstrip("*").strip()


def selection_spec() -> dict:
    return load_spec("squad_selection") or {}


def _switch(spec: dict, flags: dict, name: str, default: Any) -> Any:
    if flags.get(name) is not None:
        return flags[name]
    sw = (spec.get("switches") or {}).get(name)
    if isinstance(sw, dict) and "value" in sw:
        return sw["value"]
    return default


def rating(spec: dict, key: str, ending: str) -> Optional[int]:
    r = ((spec.get("ending_ratings") or {}).get(key) or {}).get(ending)
    return r if isinstance(r, int) else None


def tier(spec: dict, key: str) -> Optional[str]:
    for t, names in (spec.get("tiers_dlc1") or {}).items():
        if t == "cite":
            continue
        if any(norm(n) == norm(key) for n in names or []):
            return t
    return None


def card_facts(seen: dict) -> dict:
    """Facts readable from the 选分队 cards seen so far: levels per squad, lit 生命游戏 nodes."""
    levels: dict[str, int] = {}
    nodes: dict[str, bool] = {}
    for name, info in (seen or {}).items():
        desc = (info or {}).get("desc") or ""
        key = norm(name).replace("分队", "")
        lvl = card_level(key, desc)
        d = textkey(desc)
        if key == "多边贸易" and _MB_DETECT in d:
            lvl = max(lvl or 0, 1)
        if key == "文明开化" and any(textkey(x) in d for x in _CIV_DETECT):
            lvl = max(lvl or 0, 2)
        if lvl is None:
            continue
        levels[key] = lvl
        for l2, node in (LEVEL_NODES.get(key) or {}).items():
            if l2 <= lvl:
                nodes[node] = True
    return {"levels": levels, "nodes": nodes}


def civ_gate(facts: SquadFacts, spec: dict, levels: dict) -> tuple[bool, list[str]]:
    """CIV-01 / SEL-06: target IV and civ_unlocked and civ_mingguan and mech_e2_unlocked and civ_ready (+ N≥2).
    Returns (ok, missing parts)."""
    fl = facts.flags or {}
    lvl = levels.get("文明开化")
    unlocked = fl.get("civ_unlocked")
    if unlocked is None:
        unlocked = True if lvl is not None else lifegame_has(fl, "羽毛")
    ming = fl.get("civ_mingguan")
    if ming is None:
        ming = True if (lvl is not None and lvl >= 2) else lifegame_has(fl, "鸣管")
    mech = mech_e2_unlocked(fl, facts.difficulty)
    ready = bool(_switch(spec, fl, "civ_ready", False))
    missing = []
    if facts.target_ending != "IV":
        missing.append("目标不是结局Ⅳ")
    if not unlocked:
        missing.append("没确认已解锁（羽毛）")
    if not ming:
        missing.append("没确认点了鸣管")
    if not mech:
        missing.append("机械师精二未确认")
    if not ready:
        missing.append("civ_ready=false（用户还没确认熟悉追猎图 / 圆石技艺）")
    if facts.difficulty is not None and facts.difficulty < 2:
        missing.append("N<2 不生成实托邦")
    return not missing, missing


def mech_e2_unlocked(flags: dict, difficulty: Optional[int]) -> Optional[bool]:
    """机械师能精二（保密等级 ≥1 + 通关任意结局）: user flag > endings_cleared > playing N≥2 (N≥2 is only reachable
    after passing N1 = finishing a run there) [推断]."""
    v = (flags or {}).get("mech_e2_unlocked")
    if v is not None:
        return bool(v)
    ec = (flags or {}).get("endings_cleared")
    if isinstance(ec, (list, tuple)) and ec and (difficulty or 0) >= 1:
        return True
    if difficulty is not None and difficulty >= 2:
        return True
    return None


def prerequisite(key: str, facts: SquadFacts, spec: dict, levels: dict) -> tuple[Optional[bool], str]:
    """(ok, why) of the hard prerequisites (squad_selection.prerequisites).  None = unknown (treated as not met)."""
    fl = facts.flags or {}
    ro = facts.roster or roster()

    def owns(n: str) -> tuple[Optional[bool], str]:
        v = ro.owns(n)
        if v is None:
            return None, f"roster 读不到（{ro.error or 'blackflow.db'}），不知道有没有{n}"
        return (True, f"有{n}") if v else (False, f"roster 没有{n}的记录")
    if key == "多边贸易":
        lvl = levels.get("多边贸易")
        fin = fl.get("lifegame_fin")                  # the user's word first
        if fin is None and lvl is not None:
            fin = lvl >= 1                            # then this page's card
        if fin is None and lifegame_has(fl, "鳍"):
            fin = True                                # a lit record; a 「not lit」 record may be stale → read the card
        if fin:
            return True, "已点「鳍」"
        if fin is False:
            return False, ("卡片说明只有鳃档" if lvl == 0 else "记录里没点「鳍」") + "（不按 T0，SEL-03）"
        return None, "没读到「鳍」的卡片说明（SEL-02：按未满足）"
    if key == "文明开化":
        ok, missing = civ_gate(facts, spec, levels)
        return (True, "CIV-01 四项都成立") if ok else (False, "CIV-01 不成立: " + "、".join(missing))
    if key == "远程战术":
        return owns("维什戴尔")
    if key == "堡垒战术":
        return owns("机械师")
    if key == "本源研修":
        return owns("真言")
    return True, ""


def _never(spec: dict, key: str, levels: dict) -> bool:
    for n in ((spec.get("never_default") or {}).get("list") or []):
        base = re.sub(r"\(.*?\)|（.*?）", "", n)
        if norm(base) != norm(key):
            continue
        if "未升级" in n:
            return not levels.get(key)          # 特勤(未升级): never unless the card shows the upgrade
        return True
    return False


def selection_order(facts: SquadFacts, spec: dict, levels: dict) -> tuple[list[str], list[str]]:
    """(ordered squad keys, notes) for the target ending: fallback_order[ending] + IV_civ_first / high-roll /
    t0_fit_threshold switches."""
    ending = facts.target_ending if facts.target_ending in ENDINGS else "I"
    fo = spec.get("fallback_order") or {}
    order = [_strip_star(x) for x in (fo.get(ending) or [])]
    notes: list[str] = []
    fl = facts.flags or {}
    if ending == "IV":
        ok, missing = civ_gate(facts, spec, levels)
        civ = fo.get("IV_civ_first") or {}
        if ok and civ.get("order"):
            order = [_strip_star(x) for x in civ["order"]]
            notes.append("CIV-01 四项成立 → 文明开化排第一 (SEL-06)")
            if facts.difficulty is not None and facts.difficulty < 9:
                notes.append(f"提醒: N{facts.difficulty}<9，二层更常不刷紧急，实托邦链容易断（只提醒，不挡）")
    if bool(_switch(spec, fl, "goal_high_roll", False)) and ending in ("I", "II", "III") and "多边贸易" in order:
        order = ["多边贸易"] + [x for x in order if x != "多边贸易"]
        notes.append("用户要「胡」→ 多边贸易排第一 (SEL-08)")
    if _switch(spec, fl, "t0_fit_threshold", "best_rating") == "at_least_two_stars":
        t0 = [x for x in order if x in T0_SQUADS and (rating(spec, x, ending) or 0) >= 2]
        if t0:
            order = t0 + [x for x in order if x not in t0]
            notes.append("t0_fit_threshold=at_least_two_stars → T0 ★★ 也优先 (SEL-C01)")
    return order, notes


def ending_prereq_note(flags: dict, ending: str, prereq: Optional[list] = None) -> tuple[list[str], str]:
    """2026-11-11 wiring (endings.<E>.prereq_meta had no reader; 结局Ⅲ: 生命游戏「眼睛」+ 至少通关一次结局Ⅰ — the Ⅲ
    options / relics only appear then, 自在道爷 verified:false).  Report text only (the squad choice is unchanged):
    (definitely missing items, text).  Facts: flags.lifegame_nodes.<node>, flags.endings_cleared (list)."""
    if prereq is None:
        try:
            from bfpilot import policyload as _pl
            prereq = ((_pl.load_policy_raw().get("endings") or {}).get(ending) or {}).get("prereq_meta")
        except Exception:                               # noqa: BLE001 - a report line never stops the choice
            prereq = None
    if not isinstance(prereq, list) or not prereq:
        return [], ""
    missing, unknown = [], []
    cleared = (flags or {}).get("endings_cleared")
    for item in prereq:
        it = str(item)
        if it.startswith("生命游戏"):
            node = it.replace("生命游戏", "").strip()
            have = lifegame_has(flags, node)
        elif it.startswith("cleared "):
            want = it.split(" ", 1)[1].strip()
            if want in ("any", "any ending"):              # v10 LR1-ENDING-ORDER: 「cleared any ending」 = any one
                have = (len(cleared) > 0) if isinstance(cleared, (list, tuple)) else None
            else:
                have = (want in [str(x) for x in cleared]) if isinstance(cleared, (list, tuple)) else None
        else:
            have = None
        if have is False:
            missing.append(it)
        elif have is None:
            unknown.append(it)
    if missing:
        return missing, (f"结局{ending}前置未满足: {'、'.join(missing)}（选项 / 藏品不会出现，考虑改目标结局；"
                         f"endings.{ending}.prereq_meta）")
    if unknown:
        return [], f"结局{ending}前置未确认: {'、'.join(unknown)}（endings.{ending}.prereq_meta）"
    return [], ""


def ending_exclusive_note(flags: dict, ending: Optional[str], relics: Optional[list] = None) -> str:
    """v10 LR1-ENDING-ORDER (学习记录 §1: Ⅲ和Ⅳ一局二选一; start.ending_exclusive): report only, never switches."""
    fl = flags or {}
    rel = [str(r) for r in (relics or [])]
    if ending == "III" and (fl.get("sun_pact_done") or any("谒日之祈" in r for r in rel)):
        return "结局Ⅲ/Ⅳ互斥：已拿谒日之祈（Ⅳ线），Ⅲ 走不了了（只提醒，不自动改目标）"
    if ending == "IV" and (fl.get("has_beacon") or any("怦然信标" in r for r in rel)):
        return "结局Ⅲ/Ⅳ互斥：已拿怦然信标（Ⅲ线），Ⅳ 走不了了（只提醒，不自动改目标）"
    return ""


def ending_plan_summary(spec: dict, ending: str, squad: Optional[str] = None) -> tuple[Optional[dict], str]:
    """SEL-13 / CC-ES-01: the reviewed per-ending plan (squad_selection.json ending_plans.<ending>) quoted in the
    opening report.  Report text only - it never changes the squad choice.  (summary dict | None, text | '')."""
    plan = (spec.get("ending_plans") or {}).get(ending)
    if not isinstance(plan, dict):
        return None, ""
    ops = plan.get("key_operators_required") or {}
    ops_txt = "、".join(f"{n} 精{e}" for n, e in ops.items()) if isinstance(ops, dict) else ""
    boss = str(plan.get("boss_plan") or "")
    if len(boss) > 90:
        boss = boss[:90] + "…"
    summary = {"ending": ending, "squad": plan.get("squad"), "effective_now": plan.get("effective_now"),
               "confidence": plan.get("confidence"), "key_operators_required": dict(ops) if isinstance(ops, dict)
               else {}, "boss_plan": boss, "spec": plan.get("spec")}
    text = (f"打法 ending_plans.{ending}：分队 {plan.get('squad') or '?'}（现可用 {plan.get('effective_now') or '?'}，"
            f"信心 {plan.get('confidence') or '?'}）")
    if squad and squad not in (plan.get("squad"), plan.get("effective_now")):
        text += f"；注意本局分队 {squad} 不是打法里的分队"
        summary["mismatch"] = True
    if ops_txt:
        text += f"；关键干员 {ops_txt}"
    if boss:
        text += f"；boss {boss}"
    return summary, text


def choose_squad(visible: list[tuple[str, str]], scan: dict, facts: SquadFacts,
                 spec: Optional[dict] = None) -> SquadChoice:
    """One decision on the 选择分队 page.

    visible: [(card name, 卡片说明)] on THIS screen; scan: {'seen': {name: {'desc', 'pos'}}, 'pos': int, 'end': bool}
    (the caller keeps it across swipes).  Walks the order; a candidate decides only when everything before it is
    settled (seen and rejected, or the list end was reached without it).  Never picks outside the table except
    a squad the user named."""
    spec = spec if spec is not None else selection_spec()
    seen = dict((scan or {}).get("seen") or {})
    for v in visible:
        n, d = v[0], v[1]
        old = (seen.get(n) or {}).get("desc") or ""
        seen[n] = {"desc": d if len(textkey(d)) >= len(textkey(old)) else old,
                   "pos": int((scan or {}).get("pos", 0) or 0)}
    end = bool((scan or {}).get("end"))
    pos = int((scan or {}).get("pos", 0) or 0)
    cf = card_facts(seen)
    levels = cf["levels"]
    # coverage of the list (IT3-1): neighbours seen on one screen, the first card at a confirmed list start, the
    # last card at the reached list end
    order_all = squad_list_order()
    vis_keys = [k for k in (squad_key_of(v[0], order_all) for v in sorted(
        visible, key=lambda v: v[2] if len(v) > 2 and v[2] is not None else 0)) if k]
    adj = [list(p) for p in ((scan or {}).get("adj") or [])]
    for p in screen_pairs(visible):
        if p not in adj:
            adj.append(p)
    # at_start: this screen is the list start (the first card of the game order is the leftmost one, or a swipe
    # back to the left did not move the list)
    at_start = bool(vis_keys) and (vis_keys[0] == order_all[0] or bool((scan or {}).get("at_start")))
    first = (scan or {}).get("start_first")
    if at_start and first is None:
        first = vis_keys[0]
    last = (scan or {}).get("end_last")
    if end and last is None and vis_keys:
        last = vis_keys[-1]
    facts_out = {"levels": levels, "nodes": cf["nodes"], "seen": seen, "adj": adj, "start_first": first,
                 "end_last": last}
    ending = facts.target_ending if facts.target_ending in ENDINGS else "I"
    cites = ["SEL-01", "SEL-04" if ending != "IV" else "SEL-05", "USER_SQUAD_RULE"]
    vis_names = [v[0] for v in visible]

    def find(key: str, names) -> Optional[str]:
        for n in names:
            if squad_key_of(n, [key]) is not None:
                return n
        return None

    def go_to(key: str, card: str, why: str) -> SquadChoice:
        if card in vis_names:
            return SquadChoice("pick", name=card, key=key, reason=why, cites=cites, facts=facts_out)
        p = int((seen.get(card) or {}).get("pos", 0))
        act = "scroll_right" if p < pos else "scroll_left"
        return SquadChoice(act, name=card, key=key, reason=why + f"（{card} 在{'左' if p < pos else '右'}边，先滑回去）",
                           cites=cites, facts=facts_out)

    # SEL-01: the user named a squad
    if facts.override:
        ov = norm(facts.override).replace("分队", "")
        card = next((n for n in seen if ov and ov in norm(n)), None)
        if card is not None:
            return go_to(ov, card, f"用户点名分队「{facts.override}」(SEL-01)")
        if end:
            return SquadChoice("stop", reason=f"用户点名的分队「{facts.override}」不在选分队页上（看过: {list(seen)}）",
                               cites=cites, facts=facts_out)
        return SquadChoice("scroll_left", reason=f"用户点名「{facts.override}」，这一屏没有，往右看",
                           cites=cites, facts=facts_out)
    order, notes = selection_order(facts, spec, levels)
    skipped: list[str] = []
    report = {"ending": ending, "difficulty": facts.difficulty, "order": order, "notes": notes}
    for key in order:
        if _never(spec, key, levels):
            skipped.append(f"{key}: 默认不选")
            continue
        r = rating(spec, key, ending)
        if (((spec.get("ending_ratings") or {}).get(key) or {}).get(ending)) == "✗":
            skipped.append(f"{key}: 结局{ending}不可选(✗)")
            continue
        card = find(key, seen)
        if card is None:
            ok_pre, why_pre = prerequisite(key, facts, spec, levels)
            if ok_pre is False:                       # settled without seeing the card (roster / flags)
                skipped.append(f"{key}: {why_pre}")
                continue
            if end:
                gone = known_absent(key, adj, first, last)
                if gone is None or gone:
                    skipped.append(f"{key}: 选分队页上没有（未解锁？）")
                    continue
                # IT3-1: the list end was reached but 「key」 may have been flung past (never seen, not proven
                # absent): look back to the left; at the list start it is still unknown → ask, never fall through
                report["skipped"] = skipped
                if at_start:
                    return SquadChoice("stop", key=key,
                                       reason=f"结局{ending}的分队顺序 {order}：「{key}」从列表头到尾都没看清（可能被快速"
                                              f"滑动跳过），不能当成没解锁往下选。看过: {list(seen)}",
                                       cites=cites + ["SEL-12"], report=report, facts=facts_out)
                return SquadChoice("scroll_right", key=key,
                                   reason=f"结局{ending}的分队顺序 {order}：滑到列表尾也没看到「{key}」，它可能被快速"
                                          f"滑动跳过了，往回（左侧）看" + (f"（已跳过: {'；'.join(skipped)}）" if skipped else ""),
                                   cites=cites, report=report, facts=facts_out)
            report["skipped"] = skipped
            return SquadChoice("scroll_left", key=key,
                               reason=f"结局{ending}的分队顺序 {order}：先往右看有没有「{key}」"
                                      + (f"（已跳过: {'；'.join(skipped)}）" if skipped else ""),
                               cites=cites, report=report, facts=facts_out)
        ok, why = prerequisite(key, facts, spec, levels)
        if not ok:
            skipped.append(f"{key}: {why}")
            continue
        tr = tier(spec, key)
        report.update({"squad": key, "rating": r, "tier": tr, "skipped": skipped, "why": why})
        stars = "★" * r if r else "未评"
        text = (f"目标结局{ending} / 保密等级 {facts.difficulty if facts.difficulty is not None else '?'} → {key}"
                f"（{ending}{stars}，{tr or '?'}{'，' + why if why else ''}）；顺序 {order}"
                + (f"；跳过: {'；'.join(skipped)}" if skipped else "") + (f"；{'；'.join(notes)}" if notes else ""))
        plan, plan_txt = ending_plan_summary(spec, ending, key)          # SEL-13 / CC-ES-01 (report text only)
        if plan is not None:
            report["plan"] = plan
            text += "；" + plan_txt
        pre_missing, pre_txt = ending_prereq_note(facts.flags or {}, ending)   # 2026-11-11 wiring prereq_meta
        if pre_txt:
            report["prereq"] = {"missing": pre_missing, "text": pre_txt}
            text += "；" + pre_txt
        report["text"] = text
        ch = go_to(key, card, text + " (SEL-12)")
        ch.report = report
        ch.cites = cites + ["SEL-12"] + (["SEL-06"] if key == "文明开化" else []) + \
            (["SEL-03"] if any(s.startswith("多边贸易") for s in skipped) else [])
        return ch
    report["skipped"] = skipped
    tail = "（结局Ⅳ不用职业队，#87）" if ending == "IV" else ""
    return SquadChoice("stop", reason=f"结局{ending}的分队顺序 {order} 都不能自动选{tail}: {'；'.join(skipped) or '无'}。"
                                      f"页面上看到: {list(seen)}", cites=cites + ["SEL-12"], report=report,
                       facts=facts_out)


__all__ = ["load_spec", "load_profile", "build_overlay", "profile_for", "profile_vars", "Roster", "roster",
           "set_roster", "card_level", "choose_squad", "SquadFacts", "SquadChoice", "selection_order",
           "prerequisite", "civ_gate", "merge_key", "apply_path", "get_path", "path_blocked", "evaluate",
           "OverlayResult", "lifegame_has", "card_facts", "mech_e2_unlocked", "set_specs_dir", "squad_list_order",
           "list_index", "screen_pairs", "known_absent", "var_reserved", "RESERVED_VARS", "finite_number",
           "LIFE_FLOOR_KEYS"]

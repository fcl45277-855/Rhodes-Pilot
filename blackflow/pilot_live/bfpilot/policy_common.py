"""bfpilot.policy_common - the policy data object the engine hands to every policy (ctx.pd) and the derived
variables (ctx.vars).  Owner: implementer A (pilot v0.3 core).

engine.load_pd() builds `PolicyData()`; engine.make_ctx() calls `derive_vars(state, page, pd)` before every
decision.  derive_vars keeps the squad-profile overlay in step with the run (CC-01):

  * no squad yet (a fresh run)            → plain policy_data.json (the overlay of the previous run is gone);
  * squad known (选择分队 confirmed)      → policy_data + specs/squad_profile_<key>.json, key from
                                             profiles.profile_for (文明开化 / 多边贸易 with 「鳍」 / 通用);
                                             + the squad's sub-profile on top (profiles.sub_profile_for:
                                             堡垒战术 → squad_profile_堡垒战术.json on 通用; PolicyData.sub_key);
  * conditional_overrides (CC-MB-05)      → re-evaluated every step; the merged copy is rebuilt only when the
                                             profile, its version or a condition result changes.

Every module reads policy data through ctx.pd.get / ctx.pd.raw, so swapping `raw` is enough.  The file on disk
is never written.

Deliberately NOT defined here: norm / eval_cond / life_for_rules / match_option / Kb.  policy_events, policy_ops
and engine switch to those names with hasattr(); adding them would silently change other modules' behaviour.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from bfpilot import profiles as PF
from bfpilot import policyload as _policyload
from bfpilot import types as T

# parts that count as 「珍贵」 / 「便宜」 for 愈创之心 (文明开化 CC-10)
PRECIOUS_ITEMS = ("结构性原理", "遥控器", "喷气", "方向盘", "坎诺特特快")
CHEAP_ITEMS = ("轮子", "假肢", "引擎", "鸣笛", "座椅")
MOSS = "枯苔藓球"
E2_CARRIES_ANY = ("维什戴尔", "圣聆初雪", "机械师", "克莱门莎", "予愿安洁莉娜", "凯尔希·思衡托", "赤刃明霄陈",
                  "斩业星熊", "酒神", "灵知", "凛御银灰", "望")


class PolicyData:
    """policy_data.json + the active squad-profile overlay.  Same interface as engine.FallbackPD (.raw / .get /
    .cite_of) plus the overlay bookkeeping."""

    def __init__(self, path: str = T.POLICY_DATA_PATH) -> None:
        self.path = path
        self.base = _policyload.load_policy_raw(path)
        self._active: Optional[dict] = None
        self.profile_key: Optional[str] = None
        self.sub_key: Optional[str] = None                 # squad-specific profile stacked on profile_key (堡垒战术)
        self.overlay: Optional[PF.OverlayResult] = None
        self._sig: Optional[tuple] = None

    # ---- FallbackPD interface ---------------------------------------------------------------------------
    @property
    def raw(self) -> dict:
        return self._active if self._active is not None else self.base

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.raw
        for k in dotted.split("."):
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    def cite_of(self, dotted: str) -> str:
        parts = dotted.split(".")
        while parts:
            v = self.get(".".join(parts))
            if isinstance(v, dict) and "cite" in v:
                return str(v["cite"])
            parts.pop()
        return ""

    # ---- overlay ----------------------------------------------------------------------------------------
    def clear_profile(self) -> None:
        self._active, self.profile_key, self.overlay, self._sig = None, None, None, None
        self.sub_key = None

    def sync(self, st: Optional[T.RunState]) -> Optional[str]:
        """Bring the overlay in line with the run state.  Returns the active profile key (None = plain)."""
        if st is None:
            self.clear_profile()
            return None
        key = PF.profile_for(st.squad_name, lifegame_fin_of(st))
        if key is None:
            self.clear_profile()
            return None
        prof = PF.load_profile(key) or {}
        # user 2026-11-11 18:55: a squad-specific profile (堡垒战术) stacked on the family profile (通用); profile_key
        # stays the family key, sub_key names the stacked one (None when the squad has none / its file is broken)
        sub = PF.sub_profile_for(st.squad_name, key)
        sprof = (PF.load_profile(sub) or {}) if sub else None
        vars_ = overlay_vars(st)
        funcs = overlay_funcs(st)
        conds = tuple((str(co.get("key")), PF.evaluate(co.get("applies_if"), vars_, funcs))
                      for p in (prof, sprof or {}) for co in p.get("conditional_overrides") or [] if isinstance(co, dict))
        ssig = (sub, str(sprof.get("version") or ""), id(sprof)) if sprof is not None else None
        sig = (key, str(prof.get("version") or ""), id(prof), ssig, conds)
        if sig != self._sig:
            self.overlay = PF.build_overlay(self.base, key, vars_, funcs, sub=sub)
            self._active = self.overlay.raw
            # safety review v0.3: a profile file that is missing / refused (NaN, not an object) leaves plain data, so
            # no module may believe the profile is active (overlay.key is None then)
            self.profile_key = self.overlay.key
            self.sub_key = self.overlay.sub if self.overlay.key else None
            self._sig = sig
        return self.profile_key

    def info(self) -> dict:
        ov = self.overlay
        if ov is None:
            return {"key": None}
        return {"key": ov.key, "sub": ov.sub, "version": ov.version, "applied": len(ov.applied),
                "blocked": list(ov.blocked),
                "conditional": dict(ov.conditional), "deferred": dict(ov.deferred), "notes": list(ov.notes)}


# ----------------------------------------------------------------------------------------------------------
# state views
# ----------------------------------------------------------------------------------------------------------
def _members(st: T.RunState, *, include_temp: bool = True) -> list:
    return [o for o in st.squad or [] if not o.hired and not o.away and (include_temp or not o.temp)]


def lifegame_fin_of(st: T.RunState) -> Optional[bool]:
    """「鳍」 lit: user flag > the 选分队 card read at this run's opening (flags.squad_level for 多边) > 生命游戏
    record (flags.lifegame_nodes)."""
    fl = st.flags or {}
    if fl.get("lifegame_fin") is not None:
        return bool(fl["lifegame_fin"])
    sq = PF.norm(st.squad_name)
    lvl = fl.get("squad_level")
    if "多边贸易" in sq and lvl is not None:
        if PF.norm(str(lvl)) in ("鳍", "鳔"):          # policy_ops.lifegame_fin reads the same flag
            return True
        if PF.norm(str(lvl)) == "鳃":
            return False
    return PF.lifegame_has(fl, "鳍")


def _count(st: T.RunState, name: str) -> int:
    n = PF.norm(name)
    return sum(1 for p in st.parts or [] if n and n in PF.norm(p.name))


def _holds(st: T.RunState, name: str) -> bool:
    n = PF.norm(name)
    return bool(n) and (any(n in PF.norm(p.name) for p in st.parts or []) or any(n in PF.norm(r) for r in st.relics or []))


def _temp_mech(o) -> bool:
    """BUG-XL2-03 (血狼 BV1y2xh6aEHY 29:00): the temporary / 应急 机械师 never counts as owned (用户 2026-11-13 16:30).
    Same test as policy_events.temp_mechanic_entry (imported lazily: policy_events imports this module)."""
    try:
        from bfpilot import policy_events as _pe
        return _pe.temp_mechanic_entry(o)
    except Exception:                          # noqa: BLE001
        return False


def _has(st: T.RunState, name: str) -> bool:
    n = PF.norm(name)
    return any(PF.norm(o.name).split("(")[0] == n and not _temp_mech(o) for o in _members(st))


def _has_e2(st: T.RunState, name: str) -> bool:
    n = PF.norm(name)
    return any(PF.norm(o.name).split("(")[0] == n and o.promoted and not _temp_mech(o) for o in _members(st))


def overlay_funcs(st: T.RunState) -> dict:
    ro = PF.roster()
    return {"count": lambda x: _count(st, x), "holds": lambda x: _holds(st, x),
            "holds_any": lambda *xs: any(_holds(st, x) for x in (xs[0] if len(xs) == 1 and isinstance(xs[0], list)
                                                                  else xs)),
            "has": lambda x: _has(st, x), "has_e2": lambda x: _has_e2(st, x),
            "owns": lambda x: bool(ro.owns(x)), "lifegame_has": lambda x: bool(PF.lifegame_has(st.flags, x)),
            "utopia": lambda x: bool((st.flags or {}).get(f"utopia_{x}"))}


def overlay_vars(st: T.RunState) -> dict:
    """The variables profile conditions (activate_if / conditional_overrides) are evaluated with."""
    fl = st.flags or {}
    life = None if (st.life is None or st.life_stale) else st.life
    v = {"squad": st.squad_name, "floor": st.floor, "cash": st.ingots, "hope": st.hope, "ap": st.ap, "life": life,
         "difficulty": st.difficulty, "target_ending": st.target_ending, "lifegame_fin": lifegame_fin_of(st)}
    v.update(new_vars(st))
    for k, val in fl.items():
        if isinstance(k, str) and not k.startswith("_") and val is not None and k not in v:
            v[k] = val
    return v


def _rarity(name: str) -> Optional[int]:
    return PF.roster().rarity(name)


def squad_key_name(squad_name: Optional[str]) -> Optional[str]:
    """'踏足遍历分队' → '踏足遍历' (the key policy conditions use); None stays None."""
    n = PF.norm(squad_name)
    if not n:
        return None
    return n[:-2] if n.endswith("分队") else n


def new_vars(st: T.RunState) -> dict:
    """Variables the v0.3 specs added (CC-02, CC-GN, CC-MB).  Only names no other module computes, so ctx.vars
    never shadows an existing derivation (policy_ops.build_vars lets ctx.vars win)."""
    fl = st.flags or {}
    mem = _members(st)
    core = _members(st, include_temp=False)
    e2 = [o for o in mem if o.promoted]
    six = [o for o in mem if _rarity(o.name) == 6]
    out: dict[str, Any] = {
        # integration v0.3 (IT3-5): conditions name squads by key (「squad in ['踏足遍历']」, 「squad=='多边贸易'」,
        # 「squad!='文明开化'」) but state.squad_name is the card name 「踏足遍历分队」, so equality / list tests never
        # matched (踏足 never preferred 林间代步, R-S-09).  The bare key keeps every 「'X' in squad」 test working.
        "squad": squad_key_name(st.squad_name),
        "e2_count": len(e2),
        "six_star_count": len(six),
        "team_size": len(core),
        "squad_level": fl.get("squad_level"),
        "lifegame_fin": lifegame_fin_of(st),
        "starts_with_moss": fl.get("starts_with_moss"),
        "sellable_moss": _count(st, MOSS),
        "civ_ready": fl.get("civ_ready"),
        "goal_high_roll": fl.get("goal_high_roll"),
        "mech_e2_unlocked": PF.mech_e2_unlocked(fl, st.difficulty),
        "has_precious_items": any(_holds(st, x) for x in PRECIOUS_ITEMS),
        "only_cheap_items": bool(st.parts) and all(any(PF.norm(c) in PF.norm(p.name) for c in CHEAP_ITEMS)
                                                   for p in st.parts if p.category in ("加工品", "?")),
        "seen_heavy_contract": bool(fl.get("seen_event_沉重的契约")),
        "seen_lake_fairy": bool(fl.get("seen_event_湖中仙女")),
    }
    ps = fl.get("power_short")
    out["power_short"] = bool(ps) if ps is not None else (len(e2) == 0 if st.squad_name and st.floor else None)
    civ = "文明开化" in PF.norm(st.squad_name)
    band = fl.get("squad_band") if civ else None              # int band read from the card (0 羽毛 / 1 顶冠 / 2 鸣管)
    out["civ_unlocked"] = fl.get("civ_unlocked") if fl.get("civ_unlocked") is not None else \
        (True if (civ or band is not None) else PF.lifegame_has(fl, "羽毛"))
    out["civ_mingguan"] = fl.get("civ_mingguan") if fl.get("civ_mingguan") is not None else \
        (True if (isinstance(band, int) and band >= 2) else PF.lifegame_has(fl, "鸣管"))
    out["direct_target_done"] = direct_target_done(st)
    return out


def direct_target_done(st: T.RunState) -> Optional[bool]:
    """职业队: the first 本家 4★+ recruit (the 直升) has happened.  None when the squad has no 直升."""
    fl = st.flags or {}
    if fl.get("direct_target_done") is not None:
        return bool(fl["direct_target_done"])
    eff = squad_effects(st.squad_name)
    du = (eff or {}).get("direct_upgrade") if eff else None
    if not isinstance(du, dict):
        return None
    classes = set(du.get("classes") or [])
    ro = PF.roster()
    for o in _members(st, include_temp=False):
        r = ro.row(o.name) or {}
        if r.get("profession") in classes and int(r.get("rarity") or 0) >= 4:
            return True
    return False


def squad_effects(squad_name: Optional[str]) -> Optional[dict]:
    """通用 profile squad_effects.<squad> (None for 文明开化 / 多边贸易 / unknown)."""
    gen = PF.load_profile("通用") or {}
    eff = gen.get("squad_effects") or {}
    k = PF.squad_key_of(squad_name, eff.keys())
    return eff.get(k) if k else None


# computed by policy_ops.build_vars / policy_nodes map vars already (ctx.vars would shadow them there)
_OWNED_ELSEWHERE = ("e2_count", "six_star_count", "team_size", "power_short", "lifegame_fin")


def derive_vars(st: T.RunState, page: Any = None, pd: Any = None) -> dict:
    """ctx.vars for one step (engine.make_ctx).  Side effect: pd.sync(st) keeps the profile overlay current.
    Profile `vars` are defaults; state.flags win; None values are left out (unknown = absent).  Variables that
    policy_ops / policy_nodes derive themselves are not exported (policy_ops.build_vars lets ctx.vars win)."""
    key = None
    if pd is not None and hasattr(pd, "sync"):
        try:
            key = pd.sync(st)
        except Exception as e:           # noqa: BLE001 - a broken spec must not stop the step; plain data then
            if hasattr(pd, "clear_profile"):
                pd.clear_profile()
            return {"_profile_error": f"{type(e).__name__}: {e}"}
    out: dict[str, Any] = {}
    if key:
        out["squad_profile"] = key
        out.update({k: v for k, v in PF.profile_vars(key, st.flags).items() if v is not None})
        sub = getattr(pd, "sub_key", None)
        if sub:
            out["squad_sub_profile"] = sub
            out.update({k: v for k, v in PF.profile_vars(sub, st.flags).items() if v is not None})
    for k, v in new_vars(st).items():
        if v is not None and k not in _OWNED_ELSEWHERE:
            out[k] = v
    return out


__all__ = ["PolicyData", "derive_vars", "new_vars", "overlay_vars", "overlay_funcs", "lifegame_fin_of", "squad_key_name",
           "squad_effects", "direct_target_done"]

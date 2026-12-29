"""bfpilot.context_json - a `planner_ai-context/1` snapshot (context.json) in every battle recording dir.

User rule 2026-11-13: （手动操作偏好）.  The format is fixed by the planner_ai session
(blackflow/planner_ai/CONTEXT_SCHEMA.md): exactly its keys (extra keys allowed), unknown values stay null (never
guessed), `features: []` = checked and none / `null` = not checked, and `provenance` marks every top-level field
recorded / reconstructed / unknown.

How the file reaches the right dir.  battlerec creates `<out>/<stamp>_<stage|pending>/` itself, so at the hand-off
the pilot does not know the subdir yet:
  1. start()   (hand-off, right after the recorder started): build the snapshot from what the pilot knows now
     (state, formation page, HUD flags, skill check) and write `<out>/pending_context_<stamp>.json`.  The pending
     path + the recorder's log file + its start time go into state.flags._battle_context (survives a pilot restart;
     `wait-battle` finishes it).
  2. restart() (「关卡更正: X → Y」, the recorder is restarted with the real stage): the stopped recorder's dir gets
     a context.json with the final stage and `superseded: true`; the pending entry follows the new recorder.
  3. finish()  (after the recorder exited): find the recording dir from the recorder's own output in its log file
     (the last 「文件 recording: …」 or 「recording to …」 line; a `_pending` dir renamed at close is followed), else
     the earliest `<stamp>_*` dir under <out> created after the recorder started that has no context.json yet.
     The final stage name (result page / 加载页 memo), the outcome and what the recording itself shows (deploys,
     deploy limit, start cost, result) are merged in; context.json is written there and the pending file removed.
     No dir found: the pending file stays (complete, with the outcome) and the console says so.

Every public function may raise: battleflow calls them through `_ctx_hook`, which only prints the error, so a
context problem never touches the battle flow.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import sqlite3
import time
from typing import Any, Optional

from bfpilot import types as T
from bfpilot.types import PageKind, TrivialKind

FORMAT = "planner_ai-context/1"
CAPTURED_BY = "pilot/handover"
FLAG = "_battle_context"
CONTEXT_NAME = "context.json"
PENDING_PREFIX = "pending_context_"
BLACKFLOW_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PROVENANCE = ("recorded", "reconstructed", "unknown")
VARIANTS = ("normal", "emergency", "boss", "hunt", "event_battle", "duel")
FEATURE_DETECTORS = ("ark_field", "recorder", "user", "stage_data")
PROV_KEYS = ("stage", "run", "formation", "collectibles", "utopia", "features", "duel", "outcome")
DUEL_KINDS = ("搏杀", "共斗")
STAMP_SLACK_S = 15.0                 # a recording dir's second-resolution stamp vs the session start time

_REC_TO_RE = re.compile(r"recording to (\S.*?)(?:\s{2,}\(|\s*$)")
_REC_FILE_RE = re.compile(r"^\s*文件 recording:\s*(\S.*?)\s*$")
_DIR_STAMP_RE = re.compile(r"^(\d{8}-\d{6})_(.+)$")
_SKILL_LINE_RE = re.compile(r"^(?!UNREADABLE|SKILL\?)(?P<op>[^:：\s][^:：]*): (?:.*?→ )?S(?P<slot>[123?]) "
                            r"(?P<name>[^\s(✓]+)")


# ----------------------------------------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------------------------------------
def _now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _int(v: Any) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _same(a: Any, b: Any) -> bool:
    from bfpilot import emergency_ops as EM
    return EM.same(a, b)


def _base(s: Any) -> str:
    from bfpilot import emergency_ops as EM
    return EM.base(s)


def _rel(path: Optional[str]) -> Optional[str]:
    """A path relative to blackflow/ (forward slashes) when it is inside it, else the absolute path."""
    if not path:
        return None
    ap = os.path.abspath(path)
    try:
        rp = os.path.relpath(ap, BLACKFLOW_DIR)
    except ValueError:                                # another drive
        return ap.replace("\\", "/")
    if rp.startswith(".."):
        return ap.replace("\\", "/")
    return rp.replace("\\", "/")


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_json(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _stamp_time(stamp: str) -> Optional[float]:
    try:
        return time.mktime(time.strptime(stamp, "%Y%m%d-%H%M%S"))
    except (ValueError, OverflowError):
        return None


def _emit(env: Any, line: str) -> None:
    from bfpilot import battleflow as BF
    BF._emit(env, line)


# ----------------------------------------------------------------------------------------------------------
# the snapshot
# ----------------------------------------------------------------------------------------------------------
def stage_id_for(name: Optional[str], emergency: bool, floor: Optional[int], db_uri: str = T.DB_URI
                 ) -> tuple[Optional[str], list[str]]:
    """(st_stages.stage_id, candidates).  Only a single match is used: the dlc1 / non-dlc1 twins of one stage stay
    null (candidates listed), never guessed."""
    if not name:
        return None, []
    try:
        con = sqlite3.connect(db_uri, uri=True)
        try:
            rows = con.execute("select stage_id, category, floor from st_stages where name = ?", (name,)).fetchall()
        finally:
            con.close()
    except Exception:
        return None, []
    rows = [r for r in rows if (r[1] == "emergency") == bool(emergency)]
    if floor is not None and any(r[2] == floor for r in rows):
        rows = [r for r in rows if r[2] == floor]
    ids = sorted({r[0] for r in rows if r[0]})
    return (ids[0] if len(ids) == 1 else None), ids


def _variant(bc: dict, alias: Optional[str], st: Any, kind_text: Optional[str]) -> str:
    if alias in DUEL_KINDS:
        return "duel"
    if bc.get("boss"):
        return "boss"
    if bc.get("emergency"):
        return "emergency"
    ebc = (st.flags or {}).get("event_battle_commit")
    if isinstance(ebc, dict) and ebc.get("event"):
        return "event_battle"
    if "追猎" in (bc.get("stage") or "") or "追猎" in (kind_text or ""):
        return "hunt"
    return "normal"


def _node_kind(st: Any) -> Optional[str]:
    fl = st.flags or {}
    kt = fl.get("battle_kind_text")
    if isinstance(kt, str) and kt:
        return kt
    fm = (st.floors or {}).get(str(st.floor)) if st.floor is not None else None
    if fm is not None and fm.visited_order:
        memo = fm.nodes.get(T.cell_key(fm.visited_order[-1]))
        if memo is not None:
            if memo.detail is not None and memo.detail.kind_text:
                return memo.detail.kind_text
            return memo.label or None
    return None


def stage_block(st: Any, page: Any, pd: Any, name_override: Optional[str] = None) -> tuple[dict, str]:
    from bfpilot import battleflow as BF
    bc = BF.battle_context(st, page)
    if name_override:
        bc = dict(bc, stage=name_override, source=bc.get("source") or "加载页")
    name = bc.get("stage")
    alias = BF.stage_alias(name, pd, st.floor) if name else None
    kind_text = _node_kind(st)
    variant = _variant(bc, alias, st, kind_text)
    sid, cands = stage_id_for(name, bool(bc.get("emergency")), st.floor)
    out = {"name": name, "variant": variant, "stage_id": sid, "floor": st.floor, "node_kind": kind_text,
           "emergency": bool(bc.get("emergency")), "boss": bool(bc.get("boss")), "source": bc.get("source") or None}
    if alias and alias != name:
        out["alias"] = alias
    if not sid and cands:
        out["stage_id_candidates"] = cands
    if not name:
        prov = "unknown"
    elif bc.get("source") in ("作战画面", "加载页", "选中节点面板"):
        prov = "recorded"
    else:
        prov = "reconstructed"
    return out, prov


def run_block(st: Any) -> tuple[dict, str]:
    stale = bool(getattr(st, "life_stale", True))
    out = {"difficulty": st.difficulty, "squad_type": st.squad_name,
           "life": None if stale else st.life, "life_max": st.life_max,
           "shield": None if stale else st.shield, "target_ending": st.target_ending}
    if stale and st.life is not None:
        out["life_last_known"] = st.life          # before the previous battle: not this fight's start value
    known = any(out[k] is not None for k in ("difficulty", "squad_type", "life", "life_max", "shield"))
    return out, ("reconstructed" if known else "unknown")


def parse_skill_lines(lines: Any) -> dict:
    """skillset.check_formation lines → {operator: (slot or None, skill name)} (only lines that read the ✓)."""
    out: dict = {}
    for ln in lines or []:
        m = _SKILL_LINE_RE.match(str(ln or ""))
        if not m or ("✓" not in ln and "没有规则" not in ln):
            continue
        slot = int(m.group("slot")) if m.group("slot") in "123" else None
        out[m.group("op").strip()] = (slot, m.group("name"))
    return out


def _skill_slot(op: str, skill_name: Optional[str]) -> Optional[int]:
    if not skill_name:
        return None
    try:
        from bfpilot import skillset as SK
        names = SK.skill_names(op)
    except Exception:
        return None
    return names.index(skill_name) + 1 if skill_name in names else None


FULL_NAME_ON = True         # test switch: run 30 — formation card 「安洁莉娜」 → 予愿安洁莉娜 in context.json


def formation_block(st: Any, page: Any, skill_lines: Any = None) -> tuple[Optional[list], str]:
    """Every member of the formation page.  elite: 2 only when certain (Lv > 80, or promoted in this run), else
    null.  temporary: 应急 (hired, one battle) or (临时).  deployed: null until the recording shows it."""
    if page is None or page.kind != PageKind.FORMATION or not isinstance(page.payload, T.FormationPage):
        return None, "unknown"
    skills = parse_skill_lines(skill_lines)
    out = []
    for m in page.payload.members or []:
        e = next((o for o in (st.squad or []) if _base(o.name) == _base(m.name)), None) \
            or next((o for o in (st.squad or []) if _same(o.name, m.name)), None)
        if FULL_NAME_ON and (e is None or (getattr(e, "source", "") or "") == "formation"):
            # run 30 (battle-plan session, context 20261114-211101): the card read 「安洁莉娜」 for 予愿安洁莉娜 → use the
            # squad member whose name ends with the card's name when that member is not on the page in full
            page_names = {_base(x.name) for x in page.payload.members or []}
            full = next((o for o in (st.squad or []) if len(_base(o.name)) > len(_base(m.name))
                         and _base(o.name).endswith(_base(m.name)) and _base(o.name) not in page_names), None)
            if full is not None:
                e = full
        name = e.name if e is not None else m.name
        level = m.level if isinstance(m.level, int) else None
        elite = 2 if ((level is not None and level > 80) or (e is not None and e.promoted is True)) else None
        sk = next((v for k, v in skills.items() if _same(k, m.name) or _same(k, name)), None)
        hired = bool(e is not None and e.hired)
        out.append({"name": name, "elite": elite, "level": level,
                    "skill": sk[0] if sk else None, "skill_name": sk[1] if sk else None,
                    "temporary": bool(m.temp or hired or (e is not None and e.temp)),
                    "emergency": hired, "deployed": None})
    return out, "recorded"


def collectibles_block(st: Any) -> tuple[Optional[list], str, Optional[int]]:
    relics = [str(r) for r in (st.relics or []) if r]
    hud = _int((st.flags or {}).get("relic_count_hud"))
    if not relics and hud is None:
        return [], "unknown", None
    return relics, "reconstructed", hud


def utopia_block(st: Any, pd: Any = None, config: Any = None) -> tuple[Optional[dict], str]:
    """From the per-floor flags (HUD / `ark utopia`: utopia_type_f<n>, utopia_phase_f<n>, utopia_effect_f<n>) and
    policy_nodes.utopia_info.  The phase is never the difficulty fallback (that is a guess)."""
    floor = st.floor
    if floor is None:
        return None, "unknown"
    fl = st.flags or {}
    present = fl.get(f"utopia_present_f{floor}")
    kind = fl.get(f"utopia_type_f{floor}")
    kind = kind if isinstance(kind, str) and kind in T.UTOPIA_KINDS else None
    info = None
    try:
        from bfpilot import policy_nodes as PN
        info = PN.utopia_info(T.Ctx(state=st, config=config or T.PilotConfig(), pd=pd, kb=None), floor)
    except Exception:
        info = None
    if kind is None and info is not None and getattr(info, "theme", None) in T.UTOPIA_KINDS:
        kind = info.theme
    # Pond modifiers are independent of ordinary floor policies.
    if (kind is None and floor == 7 and st.floor_name == "未萌生的摇篮"
            and info is not None and info.present and not info.cleared
            and info.theme in ("巨人摇篮", "迪斯科狂热", "换心联结")
            and fl.get("wonderland_theme") in (None, info.theme) and info.effect):
        kind = info.theme
    if present is None and info is not None and isinstance(getattr(info, "present", None), bool):
        present = info.present
    if present is False and kind is None:
        return None, "recorded"                      # read: no 实托邦 on this floor
    phase = fl.get(f"utopia_phase_f{floor}")
    phase = T.norm_utopia_stage(phase) if isinstance(phase, str) and phase else None
    effect = fl.get(f"utopia_effect_f{floor}") or None
    if kind is None and not present:
        return None, "unknown"
    out = {"name": kind, "phase": phase, "effect": effect,
           "policy": fl.get(f"utopia_policy_f{floor}") or None,
           "policy_effect": fl.get(f"utopia_policy_effect_f{floor}") or None,
           "cleared": bool(fl.get(f"utopia_cleared_f{floor}") or (info is not None and info.cleared))}
    return out, ("recorded" if fl.get(f"utopia_type_f{floor}") == kind and kind else "reconstructed")


def features_block(st: Any, stage: Optional[str], pd: Any, feature_handover: bool) -> tuple[Optional[list], str]:
    """Only an actual check of THIS battle counts: the auto-replay probe that just handed the battle over
    (flags.auto_replay_last / stage_feature_last).  Anything else: null (not checked)."""
    if not feature_handover or not stage:
        return None, "unknown"
    fl = st.flags or {}
    rec = fl.get("auto_replay_last")
    if not (isinstance(rec, dict) and rec.get("stage") == stage and isinstance(rec.get("features"), list)):
        return None, "unknown"
    if "认不准" in str(rec.get("why") or ""):
        return None, "unknown"                       # the probe could not tell: not checked
    checks = {}
    try:
        from bfpilot import autoreplay as AR
        checks = {str(c.get("name")): c for c in AR.stage_feature_checks(pd, stage)}
    except Exception:
        checks = {}
    out = []
    for f in rec["features"]:
        c = checks.get(str(f)) or {}
        tile = c.get("tile")
        tile = list(tile) if isinstance(tile, (list, tuple)) and len(tile) == 2 else None
        out.append({"kind": str(f), "tile": tile, "detected_by": "ark_field",
                    "note": str(c.get("where") or "") or None, "probe": "autoreplay.tile_probe"})
    return out, "recorded"


def duel_block(stage: dict) -> tuple[Optional[dict], str]:
    if stage.get("variant") != "duel":
        return None, ("unknown" if not stage.get("name") else "reconstructed")
    return {"allowed_ops": None, "max_ops": None, "kind": stage.get("alias") or stage.get("name")}, "unknown"


def battle_numbers(page: Any) -> tuple[Optional[int], Optional[int]]:
    """(deploy_limit, initial_cost) when the hand-off page is the battle at its start (feature hand-over)."""
    if page is not None and isinstance(getattr(page, "payload", None), T.BattleInfo):
        return _int(page.payload.deploy_left), _int(page.payload.cost)
    return None, None


def build_context(env: Any, page: Any = None, *, feature_handover: bool = False,
                  stage_name: Optional[str] = None) -> dict:
    st = env.state
    pd = getattr(env, "pd", None)
    stage, p_stage = stage_block(st, page, pd, stage_name)
    run, p_run = run_block(st)
    formation, p_form = formation_block(st, page, getattr(env, "ctx_skill_lines", None))
    coll, p_coll, hud_count = collectibles_block(st)
    utopia, p_ut = utopia_block(st, pd, getattr(env, "config", None))
    feats, p_feat = features_block(st, stage.get("name"), pd, feature_handover)
    duel, p_duel = duel_block(stage)
    dl, cost = battle_numbers(page)
    return {
        "format": FORMAT, "captured_at": _now_iso(), "captured_by": CAPTURED_BY, "recording": None,
        "run_id": st.run_id or None,
        "stage": stage, "run": run, "formation": formation,
        "deploy_limit": dl, "initial_cost": cost,
        "collectibles": coll, "collectibles_hud_count": hud_count,
        "utopia": utopia, "features": feats, "duel": duel, "outcome": None,
        "provenance": {"stage": p_stage, "run": p_run, "formation": p_form, "collectibles": p_coll,
                       "utopia": p_ut, "features": p_feat, "duel": p_duel, "outcome": "unknown",
                       "deploy_limit": "recorded" if dl is not None else "unknown",
                       "initial_cost": "recorded" if cost is not None else "unknown"},
        "pilot": {"mode": getattr(env, "mode", None), "page": page.kind.value if page is not None else None},
    }


# ----------------------------------------------------------------------------------------------------------
# validation (the planner_ai-context/1 keys; extra keys are fine)
# ----------------------------------------------------------------------------------------------------------
def validate(d: Any) -> list[str]:
    bad: list[str] = []
    if not isinstance(d, dict):
        return ["not an object"]
    for k in ("format", "captured_at", "captured_by", "recording", "run_id", "stage", "run", "formation",
              "deploy_limit", "initial_cost", "collectibles", "utopia", "features", "duel", "outcome", "provenance"):
        if k not in d:
            bad.append(f"missing {k}")
    if d.get("format") != FORMAT:
        bad.append("format")
    s = d.get("stage")
    if not isinstance(s, dict) or any(k not in s for k in ("name", "variant", "stage_id", "floor", "node_kind")):
        bad.append("stage keys")
    elif s.get("variant") not in VARIANTS:
        bad.append(f"stage.variant {s.get('variant')!r}")
    r = d.get("run")
    if not isinstance(r, dict) or any(k not in r for k in ("difficulty", "squad_type", "life", "life_max", "shield",
                                                          "target_ending")):
        bad.append("run keys")
    f = d.get("formation")
    if f is not None:
        if not isinstance(f, list):
            bad.append("formation type")
        else:
            for o in f:
                if not isinstance(o, dict) or any(k not in o for k in ("name", "elite", "level", "skill",
                                                                       "skill_name", "temporary", "deployed")):
                    bad.append(f"formation entry {o!r}")
                elif o.get("skill") is not None and o["skill"] not in (1, 2, 3):
                    bad.append(f"formation skill {o['skill']!r}")
    for k in ("deploy_limit", "initial_cost"):
        if d.get(k) is not None and _int(d.get(k)) is None:
            bad.append(f"{k} type")
    c = d.get("collectibles")
    if c is not None and not (isinstance(c, list) and all(isinstance(x, str) for x in c)):
        bad.append("collectibles type")
    u = d.get("utopia")
    if u is not None and (not isinstance(u, dict) or any(k not in u for k in ("name", "phase", "effect"))):
        bad.append("utopia keys")
    fe = d.get("features")
    if fe is not None:
        if not isinstance(fe, list):
            bad.append("features type")
        else:
            for x in fe:
                if not isinstance(x, dict) or any(k not in x for k in ("kind", "tile", "detected_by", "note")) \
                        or x.get("detected_by") not in FEATURE_DETECTORS:
                    bad.append(f"feature {x!r}")
    du = d.get("duel")
    if du is not None and (not isinstance(du, dict) or any(k not in du for k in ("allowed_ops", "max_ops"))):
        bad.append("duel keys")
    o = d.get("outcome")
    if o is not None:
        if not isinstance(o, dict) or any(k not in o for k in ("result", "kills", "total", "leaks", "life_start",
                                                               "life_end")):
            bad.append("outcome keys")
        elif o.get("result") not in ("win", "loss", None):
            bad.append(f"outcome.result {o.get('result')!r}")
    p = d.get("provenance")
    if not isinstance(p, dict):
        bad.append("provenance type")
    else:
        for k in PROV_KEYS:
            if p.get(k) not in PROVENANCE:
                bad.append(f"provenance.{k} {p.get(k)!r}")
    return bad


# ----------------------------------------------------------------------------------------------------------
# where the recording went
# ----------------------------------------------------------------------------------------------------------
def recording_from_log(log_path: Optional[str]) -> Optional[str]:
    """The last recording path the recorder printed into its log (「文件 recording: …」 at the end, 「recording to
    …」 at the start)."""
    if not log_path or not os.path.isfile(log_path):
        return None
    try:
        with open(log_path, "rb") as f:
            raw = f.read()
    except OSError:
        return None
    try:
        text = raw.decode("utf-8")                   # battlerec runs with -X utf8
    except UnicodeDecodeError:
        import locale
        text = raw.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")
    last = None
    for ln in text.splitlines():
        m = _REC_FILE_RE.match(ln) or _REC_TO_RE.search(ln)
        if m:
            last = m.group(1).strip()
    return last


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.normcase(os.path.abspath(path)).startswith(os.path.normcase(os.path.abspath(root)) + os.sep)
    except Exception:
        return False


def _fresh(name: str, started: Optional[float]) -> bool:
    m = _DIR_STAMP_RE.match(name)
    if not m:
        return False
    if not started:
        return True
    t = _stamp_time(m.group(1))
    return t is not None and t >= started - STAMP_SLACK_S


def find_recording_dir(out_root: Optional[str], log_path: Optional[str], started: Optional[float]
                       ) -> tuple[Optional[str], str]:
    """(dir, how) for the recorder session that started at `started` and logged into `log_path`."""
    p = recording_from_log(log_path)
    if p and out_root and _inside(p, out_root) and _fresh(os.path.basename(p), started):
        if os.path.isdir(p):
            return p, "recorder log"
        if p.endswith("_pending"):
            stamp = os.path.basename(p)[:-len("_pending")]
            try:
                sib = [n for n in os.listdir(os.path.dirname(p)) if n.startswith(stamp + "_")
                       and os.path.isdir(os.path.join(os.path.dirname(p), n))]
            except OSError:
                sib = []
            if len(sib) == 1:
                return os.path.join(os.path.dirname(p), sib[0]), "recorder log (_pending renamed)"
    if not out_root or not os.path.isdir(out_root):
        return None, ""
    cands = []
    for n in os.listdir(out_root):
        full = os.path.join(out_root, n)
        if os.path.isdir(full) and _fresh(n, started) and not os.path.exists(os.path.join(full, CONTEXT_NAME)):
            cands.append(n)
    if cands:
        return os.path.join(out_root, sorted(cands)[0]), "newest dirs under the recording root"
    return None, ""


# ----------------------------------------------------------------------------------------------------------
# what the recording itself shows
# ----------------------------------------------------------------------------------------------------------
def _recording_facts(rec_dir: str) -> dict:
    out: dict = {}
    sj = _read_json(os.path.join(rec_dir, "state.json"))
    if isinstance(sj, dict):
        out["state"] = sj
    deployed: list[str] = []
    started = False
    try:
        with open(os.path.join(rec_dir, "events.jsonl"), encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    e = json.loads(ln)
                except ValueError:
                    continue
                if not isinstance(e, dict):
                    continue
                if e.get("type") == "battle_start":
                    started = True
                elif e.get("type") == "deploy" and e.get("name") and not str(e["name"]).startswith("?"):
                    deployed.append(str(e["name"]))
    except OSError:
        pass
    if started:
        out["deployed"] = deployed
    duel = _duel_from_snapshots(os.path.join(rec_dir, "snapshots.jsonl"))
    if duel is not None:
        out["duel"] = duel
    return out


# ark #48 (ARK_UPDATE 第十轮 §48): after the duel's 预备环节 every battle `see` has
# 「对决关: 这一场只能用预备环节选的2名干员(凯尔希·思衡托 予愿安洁莉娜) | 其余6张卡(…)是关卡收走的, …」
# (the recorder keeps it in snapshots.jsonl `raw`; battlestate's duel.chosen when a state.json carries it).
_DUEL_LINE_RE = re.compile(r"对决关: 这一场只能用预备环节选的(\d+)名干员\(([^)]*)\)")
DUEL_FROM_RECORDING = True                   # module switch (audit 2026-11-14 #9)


def parse_duel_line(text: str) -> Optional[dict]:
    """The LAST ark #48 duel line in `text` → {'allowed_ops': [names], 'max_ops': N}; None when absent."""
    last = None
    for m in _DUEL_LINE_RE.finditer(text or ""):
        last = m
    if last is None:
        return None
    names = [n for n in re.split(r"\s+", last.group(2).strip()) if n]
    return {"allowed_ops": names, "max_ops": int(last.group(1))}


def _duel_from_snapshots(path: str) -> Optional[dict]:
    if not DUEL_FROM_RECORDING:
        return None
    found = None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                if "对决关: 这一场只能用" not in ln:
                    continue
                try:
                    raw = json.loads(ln).get("raw")
                except (ValueError, AttributeError):
                    raw = ln
                d = parse_duel_line(raw if isinstance(raw, str) else ln)
                if d is not None:
                    found = d
    except OSError:
        return None
    return found


def merge_duel(ctx: dict, facts: dict) -> None:
    """audit #9: context.json duel.allowed_ops / max_ops were always null → fill them from the recording (ark #48
    line in snapshots.jsonl, or state.json duel.chosen) for a duel stage."""
    du = ctx.get("duel")
    if not DUEL_FROM_RECORDING or not isinstance(du, dict):
        return
    got = facts.get("duel")
    sj = facts.get("state") or {}
    sd = sj.get("duel") if isinstance(sj.get("duel"), dict) else {}
    if got is None and isinstance(sd.get("chosen"), list) and sd["chosen"]:
        got = {"allowed_ops": [str(x) for x in sd["chosen"]], "max_ops": len(sd["chosen"])}
    if not got:
        return
    du["allowed_ops"], du["max_ops"] = got["allowed_ops"], got["max_ops"]
    du["source"] = "ark#48 对决关 line (the operators chosen in the 预备环节)"
    ctx.setdefault("provenance", {})["duel"] = "recorded"


def merge_recording(ctx: dict, facts: dict) -> None:
    sj = facts.get("state") or {}
    prov = ctx.setdefault("provenance", {})
    deployed = facts.get("deployed")
    if ctx.get("formation") is None and isinstance(sj.get("squad"), list) and sj["squad"]:
        skills = sj.get("skills") if isinstance(sj.get("skills"), dict) else {}
        form = []
        for n in sj["squad"]:
            sk = skills.get(n) if isinstance(skills.get(n), dict) else {}
            name = sk.get("name") or None
            form.append({"name": str(n), "elite": None, "level": None, "skill": _skill_slot(str(n), name),
                         "skill_name": name, "temporary": None, "deployed": None})
        ctx["formation"] = form
        ctx["formation_source"] = "recording state.json squad (deploy bar)"
        prov["formation"] = "recorded"
    if isinstance(ctx.get("formation"), list):
        skills = sj.get("skills") if isinstance(sj.get("skills"), dict) else {}
        for o in ctx["formation"]:
            if deployed is not None:
                o["deployed"] = any(_same(d, o["name"]) for d in deployed)
            if o.get("skill_name") is None:
                sk = next((v for k, v in skills.items() if isinstance(v, dict) and _same(k, o["name"])), None)
                if sk and sk.get("name"):
                    o["skill_name"] = sk["name"]
                    o["skill"] = o.get("skill") or _skill_slot(o["name"], sk["name"])
    if ctx.get("deploy_limit") is None and _int(sj.get("deploy_limit_start")) is not None:
        ctx["deploy_limit"] = sj["deploy_limit_start"]
        prov["deploy_limit"] = "recorded"
    dp = sj.get("dp_clock") if isinstance(sj.get("dp_clock"), dict) else {}
    if ctx.get("initial_cost") is None and dp.get("ok") and _int(dp.get("dp0")) is not None:
        ctx["initial_cost"] = dp["dp0"]
        prov["initial_cost"] = "recorded"


def outcome_block(ctx: dict, res: Any, facts: dict) -> tuple[Optional[dict], str]:
    sj = facts.get("state") or {}
    hud = sj.get("hud_last") if isinstance(sj.get("hud_last"), dict) else {}
    result, prov = None, "unknown"
    if sj.get("outcome") in ("win", "loss"):
        result, prov = sj["outcome"], "recorded"
    page = getattr(res, "page", None) if res is not None else None
    pl = getattr(page, "payload", None)
    if result is None and isinstance(pl, T.TrivialPage) and pl.kind == TrivialKind.BATTLE_RESULT \
            and pl.success is not None:
        result, prov = ("win" if pl.success else "loss"), "recorded"
    if result is None and res is not None and getattr(res, "kind", None) == "ended" and getattr(res, "failed", False):
        result, prov = "loss", "reconstructed"
    o = {"result": result, "kills": _int(hud.get("kills")), "total": _int(hud.get("target")),
         "leaks": _int(sj.get("leak_badge")), "life_start": _int(sj.get("life_start")),
         "life_end": _int(hud.get("life"))}
    if o["life_start"] is None:
        o["life_start"] = (ctx.get("run") or {}).get("life")
    if res is not None:
        o["pilot_wait"] = {"kind": getattr(res, "kind", None), "battle_seen": bool(getattr(res, "battle_seen", False)),
                           "failed": bool(getattr(res, "failed", False))}
    if all(o[k] is None for k in ("result", "kills", "total", "leaks", "life_start", "life_end")):
        return None, "unknown"
    if prov == "unknown":
        prov = "recorded" if any(o[k] is not None for k in ("kills", "total", "life_end")) else "reconstructed"
    return o, prov


# ----------------------------------------------------------------------------------------------------------
# the three hooks (battleflow → _ctx_hook)
# ----------------------------------------------------------------------------------------------------------
def start(env: Any, sess: Any, page: Any = None, *, feature: bool = False) -> Optional[str]:
    """Hand-off: write <out>/pending_context_<stamp>.json for the recorder session `sess`.  No recorder: nothing
    (there is no recording dir to describe)."""
    if sess is None or not getattr(sess, "out", None):
        return None
    st = env.state
    old = (st.flags or {}).get(FLAG)
    ctx = build_context(env, page, feature_handover=feature)
    if isinstance(old, dict) and old.get("pid") == sess.pid and old.get("pending"):
        path = old["pending"]                        # the same recorder (a second hand-off): refresh the snapshot
    else:
        path = os.path.join(sess.out, f"{PENDING_PREFIX}{time.strftime('%Y%m%d-%H%M%S')}_{sess.pid}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _write_json(path, ctx)
    st.flags[FLAG] = {"pending": path, "out": sess.out, "log": getattr(sess, "log_path", "") or "",
                      "started": float(getattr(sess, "started", 0) or 0), "pid": sess.pid,
                      "feature": bool(feature)}
    return path


def _final_stage_name(st: Any, res: Any, ctx: dict) -> Optional[str]:
    page = getattr(res, "page", None) if res is not None else None
    pl = getattr(page, "payload", None)
    if isinstance(pl, T.TrivialPage) and pl.kind == TrivialKind.BATTLE_RESULT and pl.stage:
        return pl.stage
    fl = st.flags or {}
    if fl.get("battle_stage") and fl.get("battle_stage_source") == "加载页":
        return fl["battle_stage"]
    return (ctx.get("stage") or {}).get("name")


def _rename_stage(env: Any, ctx: dict, new: Optional[str]) -> None:
    s = ctx.get("stage") or {}
    old = s.get("name")
    if not new or new == old:
        return
    st = env.state
    from bfpilot import battleflow as BF
    alias = BF.stage_alias(new, getattr(env, "pd", None), s.get("floor"))
    sid, cands = stage_id_for(new, bool(s.get("emergency")), s.get("floor"))
    s.update(name=new, stage_id=sid, renamed_from=old, source="加载页")
    s.pop("stage_id_candidates", None)
    s.pop("alias", None)
    if not sid and cands:
        s["stage_id_candidates"] = cands
    if alias and alias != new:
        s["alias"] = alias
    s["variant"] = _variant({"stage": new, "emergency": s.get("emergency"), "boss": s.get("boss")}, alias, st,
                            s.get("node_kind"))
    ctx["stage"] = s
    ctx.setdefault("provenance", {})["stage"] = "recorded"
    d, pd_ = duel_block(s)
    ctx["duel"], ctx["provenance"]["duel"] = d, pd_


def _load_pending(env: Any) -> tuple[Optional[dict], Optional[dict]]:
    info = (env.state.flags or {}).get(FLAG)
    if not isinstance(info, dict) or not info.get("pending"):
        return None, None
    ctx = _read_json(info["pending"])
    return info, (ctx if isinstance(ctx, dict) else None)


def opening_collectibles(ctx: dict) -> Optional[dict]:
    """Only the snapshot taken before combat can describe that battle."""
    stage = ctx.get("stage") or {}
    floor = _int(stage.get("floor"))
    if floor is None or floor < 2 or ctx.get("superseded"):
        return None
    names = [n.strip() for n in (ctx.get("collectibles") or []) if isinstance(n,str)
             and n.strip() and not n.strip().startswith(("?", "？", "未知"))]
    count = _int(ctx.get("collectibles_hud_count"))
    source = (ctx.get("provenance") or {}).get("collectibles", "unknown")
    return dict(collectibles=names, collectibles_hud_count=count,
                collectibles_complete=source != "unknown" and count == len(names),
                collectibles_source=source, collectibles_at="battle_start")


def attach_opening_collectibles(rec_dir: str, ctx: dict) -> None:
    snapshot = opening_collectibles(ctx)
    if snapshot is None:
        return
    _write_json(os.path.join(rec_dir, "opening_collectibles.json"), snapshot)
    plan_path = os.path.join(rec_dir, "plan.json")
    plan = _read_json(plan_path)
    stage = ctx["stage"]
    if (not isinstance(plan,dict) or not stage.get("name") or plan.get("stage_name") != stage["name"]
            or plan.get("floor") not in (None,stage["floor"])
            or plan.get("variant") not in (None,stage.get("variant"))):
        return
    if plan.get("floor") is None:
        plan.update(floor=stage["floor"], floor_source="context.json/stage/floor")
    plan["opening_collectibles"] = snapshot
    _write_json(plan_path,plan)


def _write_into(rec_dir: str, ctx: dict) -> str:
    ctx["recording"] = _rel(rec_dir)
    path = os.path.join(rec_dir, CONTEXT_NAME)
    _write_json(path, ctx)
    try:
        attach_opening_collectibles(rec_dir,ctx)
    except OSError as exc:
        print(f"[context] 开战藏品附件写入失败，仍可查 context.json {exc}")
    return path


def restart(env: Any, old_sess: Any, new_sess: Any, stage: str) -> Optional[str]:
    """「关卡更正」: the recorder was restarted with the real stage.  The stopped recorder's dir gets its context.json
    (final stage, superseded) and the pending snapshot follows the new recorder."""
    info, ctx = _load_pending(env)
    if info is None or ctx is None or new_sess is None:
        return None                                  # no new recorder: finish() still describes the old one
    _rename_stage(env, ctx, stage)
    written = None
    rec_dir, how = find_recording_dir(info.get("out"), info.get("log"), info.get("started"))
    if rec_dir:
        old = dict(ctx, superseded=True, superseded_reason=f"关卡更正 → {stage}，记录器已用正确关卡重启",
                   recording_found_by=how)
        written = _write_into(rec_dir, old)
        _emit(env, f"[context] {written}（关卡更正前的录像）")
    ctx["captured_at"] = _now_iso()
    _write_json(info["pending"], ctx)
    info.update(out=new_sess.out, log=getattr(new_sess, "log_path", "") or "",
                started=float(getattr(new_sess, "started", 0) or 0), pid=new_sess.pid)
    env.state.flags[FLAG] = info
    return written


def finish(env: Any, sess: Any = None, res: Any = None) -> Optional[str]:
    """After the recorder exited: context.json into its recording dir (with the outcome)."""
    info, ctx = _load_pending(env)
    if info is None:
        return None
    if ctx is None:
        env.state.flags.pop(FLAG, None)
        return None
    _rename_stage(env, ctx, _final_stage_name(env.state, res, ctx))
    out_root = info.get("out") or getattr(sess, "out", None)
    rec_dir, how = find_recording_dir(out_root, info.get("log") or getattr(sess, "log_path", None),
                                      info.get("started") or getattr(sess, "started", None))
    facts = _recording_facts(rec_dir) if rec_dir else {}
    merge_recording(ctx, facts)
    merge_duel(ctx, facts)
    ctx["outcome"], ctx["provenance"]["outcome"] = outcome_block(ctx, res, facts)
    try:                                               # VOD-PD-ECO-01: the recorder's 漏怪 count → state (perfect flag)
        from bfpilot import state as _S
        _S.note_recorder_leaks(env.state, (ctx["outcome"] or {}).get("leaks"), (ctx.get("stage") or {}).get("name"))
    except Exception:                                  # noqa: BLE001 - bookkeeping never breaks the hand-off
        pass
    ctx["finished_at"] = _now_iso()
    if rec_dir:
        ctx["recording_found_by"] = how
        path = _write_into(rec_dir, ctx)
        try:
            os.remove(info["pending"])
        except OSError:
            pass
        env.state.flags.pop(FLAG, None)
        _emit(env, f"[context] {path}")
        on_finish = getattr(getattr(env, "client", None), "recording_finished", None)
        if on_finish is not None:
            from bfpilot.battleflow import session_alive
            if not session_alive(sess):
                on_finish(path)
        return path
    _write_json(info["pending"], ctx)
    env.state.flags.pop(FLAG, None)
    _emit(env, f"[context] 没找到这场的录像目录，context 留在 {info['pending']}")
    return None

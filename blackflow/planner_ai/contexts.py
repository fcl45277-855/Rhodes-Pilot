"""planner_ai/contexts.py - rebuild a CONTEXT_SCHEMA snapshot for every past battle recording (offline, read-only).

    python contexts.py            # writes planner_ai/contexts/<run>/<stamp>_<stage>.json + contexts/INDEX.md

Recordings:  pilot_live/logs/<run>/battles/<stamp>_<stage>/   (meta.json, state.json, plan.json, summary.txt)
             battlerec/recordings/<stamp>_<stage>/, battlerec_v*/recordings/…  (run = "battlerec")
Per field (provenance in the output):
  stage / formation / outcome      recorded       state.json + plan.json of the recording
  floor, life, shield, utopia      reconstructed  last HUD before the handover in <run>/decisions.jsonl
  collectibles                     reconstructed  HUD 收藏品N + the run's archived run_state relics (first N)
  squad_type, difficulty, ending   reconstructed  the run's archived run_state (pilot_live/state*, state_bak_run*)
  elite                            reconstructed  run_state promoted flags / a 精二-only skill shown on the formation
  features                         a recording that names 刺箱 etc. in its summary -> reconstructed, else unknown
Nothing is written outside planner_ai/contexts/.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as C  # noqa: E402

OUT = os.path.join(C.HERE, "contexts")
LIVE = os.path.join(C.BLACKFLOW, "pilot_live")
FEATURE_WORDS = {"刺箱子": ("刺箱", "反伤宝箱", "反伤箱"), "宝箱怪": ("宝箱怪",), "箱子": ("箱子", "木箱")}


def recording_dirs() -> list:
    out = []
    for p in glob.glob(os.path.join(LIVE, "logs", "*", "battles", "*_*")):
        out.append((os.path.basename(os.path.dirname(os.path.dirname(p))), p))
    for p in glob.glob(os.path.join(LIVE, "logs", "run25_battles", "*")):
        out.append(("run25_battles", p))
    for p in glob.glob(os.path.join(C.BLACKFLOW, "battlerec", "recordings", "*_*")) + \
            glob.glob(os.path.join(C.BLACKFLOW, "battlerec_v*", "recordings", "*_*")):
        out.append(("battlerec", p))
    return [(r, p) for r, p in out if os.path.isdir(p) and os.path.exists(os.path.join(p, "state.json"))]


def excluded_reason(path: str) -> str | None:
    b = path.replace("\\", "/")
    if "_discarded" in b or "不要记录" in b or "excluded" in b:
        return "user said not to record this one (discarded)"
    if b.endswith("_pending"):
        return "stage never identified (pending)"
    return None


def _load(p):
    try:
        return C.load_json(p)
    except (OSError, ValueError):
        return None


def _naive(s: str | None):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s).replace(tzinfo=None)
    except ValueError:
        return None


_RUN_STATES = None


def run_states() -> dict:
    """run_id -> the latest archived run_state of that run."""
    global _RUN_STATES
    if _RUN_STATES is None:
        _RUN_STATES = {}
        files = glob.glob(os.path.join(LIVE, "state", "run_state*.json")) + \
            glob.glob(os.path.join(LIVE, "state_bak_run*", "run_state*.json"))
        for f in files:
            d = _load(f)
            if not isinstance(d, dict) or not d.get("run_id"):
                continue
            prev = _RUN_STATES.get(d["run_id"])
            if prev is None or (d.get("updated_at") or "") > (prev[0].get("updated_at") or ""):
                _RUN_STATES[d["run_id"]] = (d, os.path.relpath(f, C.BLACKFLOW))
    return _RUN_STATES


_DECISIONS: dict = {}


def decisions(run: str) -> list:
    if run not in _DECISIONS:
        p = os.path.join(LIVE, "logs", run, "decisions.jsonl")
        rows = []
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                for ln in f:
                    try:
                        rows.append(json.loads(ln))
                    except ValueError:
                        pass
        _DECISIONS[run] = rows
    return _DECISIONS[run]


def hud_before(run: str, when) -> tuple[dict | None, dict | None]:
    """(last HUD before `when`, the handover decision just before it)."""
    hud, hand = None, None
    for d in decisions(run):
        t = _naive(d.get("t"))
        if when and t and t > when:
            break
        h = (d.get("page") or {}).get("hud")
        if h:
            hud = h
        if (d.get("decision") or {}).get("kind") == "handover":
            hand = d
    return hud, hand


# Fights the pilot played (auto-replay / fight scripts), named by the coordinating session 2026-11-13:
# "run 21/25 急不可耐 replays and run 24 铁腕迷思 attempts".  run ids from the archived run states.
KNOWN_PILOT_FIGHTS = {("20261112-220710", "急不可耐"): "run 21 auto-replay (coordinator 2026-11-13)",
                      ("20261113-161426", "急不可耐"): "run 25 auto-replay (coordinator 2026-11-13)",
                      ("20261113-100934", "铁腕迷思"): "run 24 attempts played by the pilot (coordinator 2026-11-13)",
                      ("20261114-152349", "急不可耐"): "run 27 Claude replay, leaked (coordinator 2026-11-14)",
                      ("20261114-155949", "猎犬病原"): "run 28 Claude replay, leaked (coordinator 2026-11-14)",
                      ("20261114-191107", "急不可耐"): "run 30 Claude replay at 20:2x, leaked 8→5 at 2:19 (coordinator)"}

OVERRIDES = os.path.join(C.HERE, "context_overrides.json")


def overrides() -> dict:
    try:
        return {k: v for k, v in C.load_json(OVERRIDES).items() if not k.startswith("_")}
    except (OSError, ValueError):
        return {}


def apply_recorded_context(ctx: dict, path: str) -> dict:
    """The pilot writes context.json (CONTEXT_SCHEMA) into new recordings at the hand-off: its non-null fields
    are what the game showed, so they replace the reconstructed ones."""
    rec = _load(os.path.join(path, "context.json"))
    if not isinstance(rec, dict):
        return ctx
    rprov = rec.get("provenance") or {}
    for k in ("stage", "run", "formation", "deploy_limit", "initial_cost", "collectibles", "utopia", "features",
              "duel"):
        v = rec.get(k)
        if v in (None, [], {}) and k != "features":
            continue
        if k == "features" and v is None:
            continue
        if isinstance(v, dict) and isinstance(ctx.get(k), dict):
            ctx[k] = {**ctx[k], **{kk: vv for kk, vv in v.items() if vv is not None}}
        else:
            ctx[k] = v
        ctx["provenance"][k] = rprov.get(k, "recorded") if rprov.get(k) != "unknown" else "recorded (pilot)"
    if rec.get("formation"):
        ctx["provenance"]["formation.elite"] = "recorded (pilot context.json)"
    ctx["sources"]["context_json"] = True
    return ctx


def apply_overrides(ctx: dict) -> dict:
    """Merge context_overrides.json facts (from the coordinator's messages) over a reconstructed context."""
    ov = overrides().get((ctx.get("recording") or "").rstrip("/"))
    if not ov:
        return ctx
    src = ov.get("source", "override")
    for k in ("stage", "run"):
        if ov.get(k):
            ctx[k] = {**(ctx.get(k) or {}), **{kk: vv for kk, vv in ov[k].items() if vv is not None}}
            ctx["provenance"][k] = f"recorded ({src})"
    if ov.get("formation"):
        deployed = {f["name"]: f.get("deployed") for f in ctx.get("formation") or []}
        ctx["formation"] = [{**f, "deployed": f.get("deployed", deployed.get(f["name"], False))}
                            for f in ov["formation"]]
        ctx["provenance"]["formation"] = ctx["provenance"]["formation.elite"] = f"recorded ({src})"
    for k in ("collectibles", "utopia", "features", "duel"):
        if k in ov:
            ctx[k] = ov[k]
            ctx["provenance"][k] = f"recorded ({src})" if ov[k] is not None else "unknown"
    for k in ("facing_pending", "facing_confirmed_by", "deaths", "pending_exits", "unknown_summons", "known_summons",
              "drop_token_steps", "notes",
              "collectibles_note"):
        if k in ov:
            ctx[k] = ov[k]
    return ctx


def _uc_first_deploys() -> dict:
    out = {}
    for f in glob.glob(os.path.join(C.UC_DIR, "*.json")):
        uc = _load(f) or {}
        for st in uc.get("steps") or []:
            if st.get("type") == "deploy" and st.get("tile"):
                out[(st.get("operator"), tuple(st["tile"]))] = uc.get("stage")
    return out


def autoreplay_stages(run: str) -> set:
    """stages the pilot played in this run: auto-replay `deployat` lines in its console matched to the
    user_confirmed step they replay, plus KNOWN_PILOT_FIGHTS."""
    out = {stg for (r, stg) in KNOWN_PILOT_FIGHTS if r == run}
    try:
        with open(os.path.join(LIVE, "logs", run, "console.log"), encoding="utf-8", errors="replace") as f:
            txt = f.read()
    except OSError:
        return out
    first = _uc_first_deploys()
    for m in re.finditer(r"\[auto-replay\] → deployat \S+ (\S+) (\d+),(\d+) ", txt):
        stg = first.get((m.group(1), (int(m.group(2)), int(m.group(3)))))
        if stg:
            out.add(stg)
    return out


def build_context(run: str, path: str) -> dict:
    st = _load(os.path.join(path, "state.json")) or {}
    meta = _load(os.path.join(path, "meta.json")) or {}
    plan = _load(os.path.join(path, "plan.json")) or {}
    stage = st.get("stage") or plan.get("stage_name")
    started = _naive(meta.get("started"))
    prov = {}
    con = C.db()

    variant = plan.get("variant")
    srow = con.execute("SELECT stage_id,category,floor FROM st_stages WHERE name=? ORDER BY "
                       "(category=?) DESC, stage_id", (stage, variant or "normal")).fetchone()
    stage_obj = {"name": stage, "variant": variant or (srow["category"] if srow else None),
                 "stage_id": plan.get("stage_id") or (srow["stage_id"] if srow else None),
                 "floor": plan.get("floor") or (srow["floor"] if srow else None), "node_kind": st.get("stage_kind")}
    prov["stage"] = "recorded"

    # formation (recorded), elite (reconstructed)
    rs, rs_src = run_states().get(run, (None, None)) if run not in ("battlerec", "run25_battles") else (None, None)
    promoted = {s["name"]: s for s in (rs or {}).get("squad") or []}
    psq = {s.get("name"): s for s in plan.get("squad") or []}
    form = []
    for name in C.drop_tail_ghosts(st.get("squad") or [s.get("name") for s in plan.get("squad") or []]):
        if not name or name == "空":
            continue
        ps = psq.get(name) or {}
        sk = (st.get("skills") or {}).get(name) or {}
        skill_name = sk.get("name") or ps.get("skill_name")
        slot = None
        if skill_name:
            r = con.execute("SELECT s.slot,s.unlock_phase FROM op_skills s JOIN op_chars c ON c.char_id=s.char_id "
                            "WHERE c.name=? AND s.name=?", (name, skill_name)).fetchone()
            slot = r["slot"] if r else None
        elite = None
        if skill_name and slot == 3:
            elite = 2
        elif (promoted.get(name) or {}).get("promoted"):
            elite = 2
        deployed = any(a.get("operator") == name and a.get("type") == "deploy" for a in plan.get("actions") or [])
        form.append({"name": name, "elite": elite, "level": (promoted.get(name) or {}).get("level"),
                     "skill": slot, "skill_name": skill_name,
                     "temporary": bool(ps.get("temporary") or (promoted.get(name) or {}).get("temp")),
                     "deployed": deployed})
    prov["formation"] = "recorded" if form else "unknown"
    prov["formation.elite"] = "reconstructed" if any(f["elite"] for f in form) else "unknown"

    # HUD before the handover (reconstructed)
    hud, hand = hud_before(run, started) if run not in ("battlerec", "run25_battles") else (None, None)
    run_obj = {"difficulty": (rs or {}).get("difficulty"), "squad_type": (rs or {}).get("squad_name"),
               "life": (hud or {}).get("life"), "life_max": (hud or {}).get("life_max"),
               "shield": (hud or {}).get("shield"), "target_ending": (rs or {}).get("target_ending")}
    if run_obj["life"] is None and st.get("life_start") is not None:
        run_obj["life"] = st.get("life_start")
    prov["run"] = "reconstructed" if (hud or rs) else ("recorded" if st.get("life_start") is not None else "unknown")
    if hud and hud.get("floor"):
        stage_obj["floor"] = stage_obj["floor"] or hud.get("floor")

    n_rel = (hud or {}).get("relic_count")
    relics = None
    if rs and n_rel is not None:
        relics = list((rs.get("relics") or [])[:n_rel])
        prov["collectibles"] = "reconstructed" if len(relics) == n_rel else "reconstructed (partial)"
    else:
        prov["collectibles"] = "unknown"

    utopia = None
    if hud and (hud.get("utopia_effect") or hud.get("utopia_kind")):
        utopia = {"name": hud.get("utopia_kind"), "phase": hud.get("utopia_stage"), "effect": hud.get("utopia_effect")}
        prov["utopia"] = "reconstructed"
    elif rs and stage_obj["floor"] and (rs.get("flags") or {}).get(f"utopia_effect_f{stage_obj['floor']}"):
        utopia = {"name": None, "phase": None, "effect": rs["flags"][f"utopia_effect_f{stage_obj['floor']}"]}
        prov["utopia"] = "reconstructed"
    elif hud and hud.get("utopia_present") is False:
        prov["utopia"] = "reconstructed (none)"
    else:
        prov["utopia"] = "unknown"

    # features: only when the recording itself names one
    feats = None
    try:
        with open(os.path.join(path, "summary.txt"), encoding="utf-8") as f:
            summ = f.read()
    except OSError:
        summ = ""
    found = [k for k, words in FEATURE_WORDS.items() if any(w in summ for w in words)]
    if found:
        feats = [{"kind": k, "tile": None, "detected_by": "recorder", "note": "named in summary.txt"} for k in found]
        prov["features"] = "reconstructed"
    else:
        prov["features"] = "unknown"

    res = plan.get("result") or {}
    hl = st.get("hud_last") or {}
    outcome = {"result": res.get("outcome") or st.get("outcome"), "kills": res.get("kills", hl.get("kills")),
               "total": res.get("total", hl.get("target")), "leaks": res.get("leaks"),
               "life_start": res.get("life_start", st.get("life_start")),
               "life_end": res.get("life_end", hl.get("life"))}
    prov["outcome"] = "recorded"
    duel = None
    if C.is_duel(stage or "", variant or ""):
        used = [f["name"] for f in form if f["deployed"]]
        duel = {"allowed_ops": used or None, "max_ops": C.DUEL_MAX_OPS}
        prov["duel"] = "recorded" if used else "unknown"
    dc = (plan.get("run") or {}).get("dp_clock") or {}
    ctx = {"format": "planner_ai-context/1", "captured_at": meta.get("started"), "captured_by": "planner_ai/contexts.py",
           "recording": os.path.relpath(path, C.BLACKFLOW).replace("\\", "/"), "run_id": run,
           "stage": stage_obj, "run": run_obj, "formation": form,
           "deploy_limit": st.get("deploy_limit_start") or plan.get("deploy_limit_start"),
           "initial_cost": dc.get("dp0"), "collectibles": relics, "utopia": utopia, "features": feats,
           "duel": duel, "outcome": outcome, "provenance": prov,
           "sources": {"run_state": rs_src, "handover_step": (hand or {}).get("step")}}
    return ctx


def main():
    rows = []
    for run, path in sorted(recording_dirs()):
        ex = excluded_reason(path)
        name = os.path.basename(path)
        if ex:
            rows.append((run, name, None, ex))
            continue
        try:
            ctx = build_context(run, path)
        except Exception as e:                       # one bad recording must not stop the rest
            rows.append((run, name, None, f"error {type(e).__name__}: {e}"))
            continue
        ctx = apply_recorded_context(ctx, path)
        ctx = apply_overrides(ctx)
        out = os.path.join(OUT, run, name + ".json")
        C.dump_json(out, ctx)
        rows.append((run, name, ctx, None))
    L = ["# Reconstructed battle contexts", "", "One file per recording: `contexts/<run>/<stamp>_<stage>.json` "
         "(CONTEXT_SCHEMA.md). Columns show each field's provenance: rec = recorded, recon = reconstructed, "
         "? = unknown.", "",
         "| run | recording | outcome | formation | elite | floor/life | collectibles | 实托邦 | features | note |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    ab = {"recorded": "rec", "reconstructed": "recon", "unknown": "?", "reconstructed (none)": "recon(none)",
          "reconstructed (partial)": "recon(part)"}
    missing = {}
    for run, name, ctx, ex in rows:
        if ctx is None:
            L.append(f"| {run} | {name} | – | – | – | – | – | – | – | {ex} |")
            continue
        p = ctx["provenance"]
        for k in ("formation.elite", "run", "collectibles", "utopia", "features"):
            if p.get(k) == "unknown":
                missing.setdefault(k, []).append(f"{run}/{name}")
        o = ctx["outcome"]
        L.append(f"| {run} | {name} | {o['result']} {o['kills']}/{o['total']} leaks {o['leaks']} | "
                 f"{ab.get(p['formation'], p['formation'])} | {ab.get(p['formation.elite'])} | "
                 f"{ab.get(p['run'], p['run'])} | {ab.get(p['collectibles'], p['collectibles'])} | "
                 f"{ab.get(p['utopia'], p['utopia'])} | {ab.get(p['features'])} | |")
    L += ["", "## Fields that could not be recovered", ""]
    why = {"formation.elite": "the run state only marks promoted operators and no 精二-only skill was shown",
           "run": "no decisions.jsonl HUD and no archived run_state for that run",
           "collectibles": "only the HUD count 收藏品N is logged; names need the run's archived run_state "
                           "(kept for few runs)",
           "utopia": "the HUD started logging 实托邦 on 2026-11-13; older runs have no record",
           "features": "the recorder did not check for boxes / mimics"}
    for k, lst in missing.items():
        L.append(f"- **{k}**: unknown for {len(lst)} of {sum(1 for r in rows if r[2])} recordings ({why.get(k, '')}).")
    C.dump_json(os.path.join(OUT, "_index.json"),
                [{"run": r, "recording": n, "excluded": ex, "provenance": (c or {}).get("provenance")}
                 for r, n, c, ex in rows])
    with open(os.path.join(OUT, "INDEX.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    print(f"{sum(1 for r in rows if r[2])} contexts written, {sum(1 for r in rows if not r[2])} skipped -> {OUT}")


if __name__ == "__main__":
    main()

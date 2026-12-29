"""planner_ai/manifest.py - the planner's training / few-shot data: every recorded fight of the user (offline).

    python manifest.py        # (re)writes planner_ai/train_manifest.json; run contexts.py first

User 2026-11-13: （手动操作偏好）.  An example = full context (CONTEXT_SCHEMA, with
features) + the user's actions with cost-clock timing + outcome.  Included as positive examples:
  - battle_plans/user_confirmed/*.json            (strongest; steps confirmed by the user)
  - battle_plans/<stage>.<stamp>.json             recorder plans of a user fight with a confirmed win
Excluded (kept in the manifest with the reason): battle_plans/_discarded, excluded_by_user, losses / unconfirmed
results, fights the pilot played (auto-replay in that run's console) -> diagnostic only.
Facing marked 待确认 / unknown is kept but flagged (facing_confirmed=false) and never counted as ground truth.
Reference-only rows: battlerec/testdata/facing_gt/*.json (user-confirmed facing) and knowledge/学习记录_*.md.
"""
from __future__ import annotations

import datetime as dt
import glob
import os
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as C          # noqa: E402
import contexts as CX       # noqa: E402
import zero_leak as ZL      # noqa: E402
from collections import Counter  # noqa: E402

MANIFEST = os.path.join(C.HERE, "train_manifest.json")


def _rel(p: str) -> str:
    return os.path.relpath(p, C.BLACKFLOW).replace("\\", "/")


def context_index() -> dict:
    """recording path (relative, '/') -> context file path."""
    out = {}
    for f in glob.glob(os.path.join(CX.OUT, "*", "*.json")):
        try:
            c = C.load_json(f)
        except ValueError:
            continue
        if isinstance(c, dict) and c.get("recording"):
            out[c["recording"].rstrip("/")] = f
    # The desktop worker saves the final context beside the recording. A fresh
    # unverified win has no global plan and must still be available for later review.
    app_dir = os.path.join(C.BLACKFLOW, "desktop_app", "userdata", "sessions")
    for f in glob.glob(os.path.join(app_dir, "*", "pilot", "battles", "*_*", "context.json")):
        rec = os.path.dirname(f)
        if os.path.basename(rec).startswith(".discard-"):
            continue
        out[_rel(rec)] = f
    return out


def _rec_rel(p: str) -> str:
    p = p.replace("\\", "/")
    i = p.find("blackflow/")
    return p[i + len("blackflow/"):].rstrip("/") if i >= 0 else p


def summon_step(tc: dict) -> dict:
    """A recorder token_card / known summon -> a summon step (stage devices have no owner)."""
    tile = tc.get("tile") or ([tc.get("r"), tc.get("c")] if tc.get("r") is not None else None)
    t = tc.get("dp_time", tc.get("time"))
    s = {"type": "summon", "operator": tc.get("name"), "owner": tc.get("owner"), "tile": tile,
         "direction": {"右": "right", "左": "left", "上": "up", "下": "down"}.get(tc.get("dir"), tc.get("dir"))
         or tc.get("direction"), "trigger": {"time": t} if t is not None else {}}
    if tc.get("stage_device"):
        s["stage_device"] = True
    # dp_time_source "wall" / "mixed": the DP clock did not fully fix it (and DP spent on token cards is not
    # counted yet), so the time is approximate
    if tc.get("time_approx") or tc.get("dp_time_source") in ("wall", "mixed"):
        s["time_approx"] = True
    return s


def compact_steps_from_actions(plan: dict) -> tuple[list, dict]:
    steps, unconfirmed = [], 0
    for a in plan.get("actions") or []:
        tr = a.get("trigger") or {}
        t = tr.get("dp_time")
        if t is None:
            t = tr.get("elapsed_s")
        s = {"n": a.get("seq"), "type": a.get("type"), "operator": a.get("operator"), "tile": a.get("tile")}
        if a.get("type") in ("deploy", "summon"):
            s["direction"] = a.get("direction")
            ok = a.get("direction_source") in ("drag", "user", "observed", "sprite", "no_marker+model")  # drag first (user rule)
            if not ok:
                s["facing_confirmed"] = False
                unconfirmed += 1
        if a.get("type") == "skill":
            mode = a.get("trigger_mode")
            if mode in ("auto", "passive"):
                s["cast_evidence"] = mode
            elif a.get("touch_press"):
                s["cast_evidence"] = "touch"
            elif a.get("manual") is True:
                s["cast_evidence"] = "confirmed"
            else:
                s["cast_evidence"] = "visual"
            if a.get("skill"):
                s["skill"] = a["skill"]
        if t is not None and (tr.get("dp_time") is None or tr.get("dp_time_source") != "dp"):
            s["time_approx"] = True
        s["trigger"] = {"time": t} if t is not None else {}
        steps.append(s)
    # recorder (ark #68, 2026-11-15): summon cards / stage devices dragged onto the field
    for tc in plan.get("token_cards") or []:
        steps.append(summon_step(tc))
    return steps, {"facing_unconfirmed": unconfirmed,
                   "timing": "cost clock" if (plan.get("run") or {}).get("dp_clock", {}).get("ok") else "wall clock"}


WEIGHTS = {"user_confirmed": 1.0, "recorder": 0.8, "recording": 0.7, "vod": 0.4}
VOD_MIN_CONF = 0.6
# vodscan facing sources a VOD facing may come from, and how much each counts in the facing habits.
# no_marker+model = ark's "no arrowhead and nothing that could hide it → up" verdict (ark #76): checked by eye on a
# few units only, so slightly weaker than an observed arrowhead. Any other source (e.g. "unknown") is not used.
# vodscan name sources that are a guess from who was still available in the squad, not a read of the unit
# (vodscan 2026-11-16: 凛御银灰 [4,4] @8718 in E某人QAQ 丛林法则 is one): the deploy still counts for the general
# habits (order, timing, position), but not for that operator's own habits.
VOD_NAME_GUESS = {"squad_availability"}
VOD_FACING_WEIGHT = {"observed": 1.0, "sprite": 1.0, "drag": 1.0, "user": 1.0, "no_marker+model": 0.7}
VOD_EXCLUSIONS = os.path.join(C.HERE, "vod_exclusions.json")


def _rec_plan(rec: str):
    p = os.path.join(C.BLACKFLOW, rec, "plan.json")
    try:
        d = C.load_json(p)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("format") == "blackflow-battle-plan/1" else None


INFERRED_SCALE = 0.6      # weight factor for a win inferred from "the run went on" (no result page)
RUN_GOES_ON = {"loot", "loot_pick", "map", "shop", "shop_confirm", "recruit", "event", "parts_box", "hire",
               "special_recruit", "tickets", "ticket_keep", "cards", "lifegame", "forward_step", "seed_plant"}
RUN_ENDED = {"rogue_main", "difficulty", "squad_pick"}


def user_inferred_win(e: dict) -> str | None:
    """A user battle without a confirmed result: won if every enemy died, or if the pilot's next pages after the
    recording started are the battle reward / map / shop … before any new-run page (a lost battle ends the run)."""
    o = e.get("outcome") or {}
    if o.get("kills") and o.get("total") and o["kills"] >= o["total"]:
        return f"win inferred (all {o['total']} enemies killed)"
    rec = e.get("recording") or ""
    if "/logs/" not in rec:
        return None
    run = rec.split("/logs/")[1].split("/")[0]
    meta = {}
    try:
        meta = C.load_json(os.path.join(C.BLACKFLOW, rec, "meta.json"))
    except (OSError, ValueError):
        pass
    start = CX._naive(meta.get("started"))
    if start is None:
        return None
    for d in CX.decisions(run):
        t = CX._naive(d.get("t"))
        if not t or t <= start:
            continue
        kind = (d.get("page") or {}).get("kind")
        if kind in RUN_ENDED:
            return None
        if kind in RUN_GOES_ON:
            return f"win inferred (the run went on: next page {kind} at {d.get('t', '')[11:19]})"
    return None
_VOD_META: dict = {}


def vod_inferred_win(vid_dir: str, fname: str) -> str | None:
    """A VOD battle without a result: won if a later battle of the same run exists, or if it is the last battle
    of a run that reached a real ending (not 「失败」).  -> reason text, or None (probable loss / unknown)."""
    if vid_dir not in _VOD_META:
        try:
            _VOD_META[vid_dir] = C.load_json(os.path.join(vid_dir, "index.json"))
        except (OSError, ValueError):
            _VOD_META[vid_dir] = None
    ix = _VOD_META[vid_dir]
    if not ix:
        return None
    bat = [b for b in ix.get("battles") or [] if b.get("file")]
    me = next((b for b in bat if os.path.basename(b["file"]) == fname), None)
    if me is None:
        return None
    run = str(me.get("run_index"))
    later = [b for b in bat if str(b.get("run_index")) == run and (b.get("t") or 0) > (me.get("t") or 0)]
    if later:
        return "win inferred (the run went on to later battles)"
    end = ((ix.get("runs") or {}).get(run) or {}).get("ending") or ""
    if end and "失败" not in end:
        return f"win inferred (last battle of a run that reached {end})"
    return None


_VOD_INDEX: dict = {}


def _vod_index(vid_dir: str):
    """Battle file names listed in vodscan/analysis/<vid>/index.json (the authoritative list), or None."""
    if vid_dir not in _VOD_INDEX:
        try:
            d = C.load_json(os.path.join(vid_dir, "index.json"))
            _VOD_INDEX[vid_dir] = {os.path.basename(str(b.get("file") or "")) for b in d.get("battles") or []}
        except (OSError, ValueError, AttributeError):
            _VOD_INDEX[vid_dir] = None
    return _VOD_INDEX[vid_dir]


def drop_vod_actions(d: dict, drops: list, fname: str) -> tuple[dict, int]:
    """Remove single vodscan actions the vodscan session reported as misreads (vod_exclusions.json drop_actions).
    An entry matches by battle file name (substring), type, tile and video wall time (+-3 s of the action's window),
    so it survives a rebuild that renumbers actions; once vodscan fixes it at the source nothing matches."""
    def hit(a, r):
        if r.get("battle") and r["battle"] not in fname:
            return False
        if r.get("type") and a.get("type") != r["type"]:
            return False
        if r.get("tile") is not None and list(a.get("tile") or []) != list(r["tile"]):
            return False
        w = (a.get("window") or {}).get("wall") or []
        if r.get("wall") is not None:
            if not w:
                return False
            lo, hi = min(w) - 3, max(w) + 3
            if not lo <= float(r["wall"]) <= hi:
                return False
        return True
    keep = [a for a in d.get("actions") or [] if not any(hit(a, r) for r in drops)]
    n = len(d.get("actions") or []) - len(keep)
    return ({**d, "actions": keep} if n else d), n


def drop_side_view_tiles(d: dict) -> tuple[dict, int]:
    """Wide-screen video: ark's side-view projection is not calibrated there (a column off on the left /
    middle, recognition 2026-11-16); top-view tiles are fine. Clear tiles read from side-view frames."""
    acts, n = [], 0
    for a in d.get("actions") or []:
        if a.get("tile_source") == "side_view" and a.get("tile"):
            a = {**a, "tile": None}
            n += 1
        acts.append(a)
    return ({**d, "actions": acts} if n else d), n


def vod_steps(d: dict) -> tuple[list, dict]:
    """Recorder-format actions from a vodscan battle plan; fields below VOD_MIN_CONF confidence are dropped."""
    steps, dropped = [], 0

    def ok(cf: dict, key: str, missing: float) -> bool:
        v = cf.get(key, missing)                  # key absent -> `missing`; explicit null -> not confident
        try:
            return v is not None and float(v) >= VOD_MIN_CONF
        except (TypeError, ValueError):
            return False
    for a in d.get("actions") or []:
        cf = a.get("confidence") or {}
        if not ok(cf, "operator", 1.0) or a.get("operator") in (None, "?", ""):
            dropped += 1
            continue
        tr = a.get("trigger") or {}
        t = tr.get("dp_time", tr.get("time", tr.get("elapsed_s")))
        s = {"n": a.get("seq"), "type": a.get("type"), "operator": a.get("operator"),
             "tile": a.get("tile") if ok(cf, "tile", 1.0) else None,
             "trigger": {"time": t} if t is not None and ok(cf, "time", 1.0) else {}}
        if a.get("type") == "summon":                # token card (棋子, 结构性原理 …): kept as a summon, not an operator
            s["owner"] = a.get("owner")
        if a.get("name_source") in VOD_NAME_GUESS:
            s["name_guess"] = a["name_source"]       # name only guessed: not used for per-operator habits
        if a.get("type") in ("deploy", "summon"):
            dr, src = a.get("direction"), a.get("direction_source")
            # "unknown" direction, or a direction whose source is unknown (a guess), → none
            good = ok(cf, "direction", 1.0) and dr in C.DIRS and (src is None or src in VOD_FACING_WEIGHT)
            s["direction"] = dr if good else None
            if good and src:
                s["direction_source"] = src
                if VOD_FACING_WEIGHT[src] < 1.0:
                    s["facing_weight"] = VOD_FACING_WEIGHT[src]
        steps.append(s)
    return steps, {"dropped_low_confidence": dropped, "time_basis": d.get("time_basis")}


def build() -> dict:
    cx = context_index()
    examples = []
    pilot_runs = {}

    def pilot_played(rec: str | None, stage: str) -> bool:
        if not rec or "/logs/" not in rec:
            return False
        run = rec.split("/logs/")[1].split("/")[0]
        if run not in pilot_runs:
            pilot_runs[run] = CX.autoreplay_stages(run)
        return stage in pilot_runs[run]

    # recorder plans
    rec_by_dir = {}
    for f in sorted(glob.glob(os.path.join(C.PLANS_DIR, "*.json"))):
        b = os.path.basename(f)
        if b.endswith(".copilot.json") or b == "index.json":
            continue
        try:
            d = C.load_json(f)
        except ValueError:
            continue
        if d.get("format") != "blackflow-battle-plan/1":
            continue
        stage = d.get("stage_name")
        res = d.get("result") or {}
        recs = [_rec_rel(r) for r in (d.get("recording") or {}).get("rec_dirs") or []]
        rec = recs[0] if recs else None
        if rec and rec.endswith("_pending") and rec not in cx:
            # The recorder names a pending folder after the stage once the result is read.
            named = rec.removesuffix("pending") + stage
            if named in cx:
                rec = named
        steps, conf = compact_steps_from_actions(d)
        ex = {"id": f"rec:{b[:-5]}", "kind": "recorder", "stage": stage, "variant": d.get("variant"),
              "source": _rel(f), "recording": rec, "context": _rel(cx[rec]) if rec in cx else None,
              "played_by": "user", "outcome": {k: res.get(k) for k in ("outcome", "win_confirmed", "kills",
                                                                      "total", "leaks", "leaks_note", "life_start",
                                                                      "life_end")},
              "confirmed": conf, "steps": steps}
        why = None
        if "." not in b[:-5]:
            why = "latest-merge copy of a stamped plan (duplicate)"
        elif pilot_played(rec, stage):
            ex["played_by"] = "pilot (auto-replay)"
            why = "played by the pilot's auto-replay, not the user (diagnostic only)"
        elif res.get("outcome") != "win":
            why = f"not a win ({res.get('outcome')})"
        elif not res.get("win_confirmed"):
            why = "win not confirmed (no result page / kills)"
        ex["included"], ex["why"] = why is None, why or "user win, confirmed"
        examples.append(ex)
        if rec:
            rec_by_dir.setdefault(rec, []).append(ex)

    # A dated _2/_3 file re-analyses the same win. Keep old evidence browsable but train on one revision.
    for versions in rec_by_dir.values():
        latest = {}
        for row in versions:
            if not row["included"]:
                continue
            base, sep, suffix = row["id"].rpartition("_")
            key, revision = (base, int(suffix)) if sep and suffix.isdecimal() else (row["id"], 1)
            previous = latest.get(key)
            if previous:
                older = previous[1] if revision > previous[0] else row
                older.update(included=False, why="superseded recorder revision of the same win")
            if not previous or revision > previous[0]:
                latest[key] = revision, row

    # user_confirmed (strongest)
    for f in sorted(glob.glob(os.path.join(C.UC_DIR, "*.json"))):
        uc = C.load_json(f)
        stage = uc.get("stage")
        # The same operators can play a stage many times. Attribute a recording
        # only when the confirmed playbook identifies that particular battle.
        rec = uc_recording(uc)
        steps = [{k: s[k] for k in ("n", "type", "operator", "owner", "tile", "direction", "trigger") if k in s}
                 for s in uc.get("steps") or []]
        unconf = sum(1 for s in steps if s.get("direction") in (None, "?"))
        examples.append({"id": f"uc:{os.path.basename(f)[:-5]}", "kind": "user_confirmed", "stage": stage,
                         "variant": uc.get("variant"), "source": _rel(f), "recording": rec,
                         "context": _rel(cx[rec]) if rec in cx else None, "played_by": "user",
                         "outcome": {"outcome": uc.get("result_outcome")},
                         "confirmed": {"facing_unconfirmed": unconf, "timing": "cost clock",
                                       "skills": uc.get("skills")},
                         "features": uc.get("features"), "steps": steps, "skills": uc.get("skills"),
                         "by": uc.get("by"), "uc_recording": rec,
                         "included": uc.get("result_outcome") == "win",
                         "why": "user-confirmed win" if uc.get("result_outcome") == "win" else "not a win"})

    # discarded / excluded (listed so they are visibly excluded)
    for f in glob.glob(os.path.join(C.PLANS_DIR, "_discarded", "*.json")) + \
            glob.glob(os.path.join(C.PLANS_DIR, "excluded_by_user", "*")):
        examples.append({"id": f"discarded:{os.path.basename(f)}", "kind": "discarded", "source": _rel(f),
                         "included": False, "why": "user said not to record it (「不要记录这次的」)"})
    # recordings that have a context but no recorder plan
    # recordings the recorder has not merged into battle_plans yet: use the recording's own plan.json
    for rec, cf in cx.items():
        if rec in rec_by_dir:
            continue
        c = C.load_json(cf)
        o = c.get("outcome") or {}
        stage = (c.get("stage") or {}).get("name")
        rp = _rec_plan(rec)
        ex = {"id": f"recording:{rec.split('/')[-1]}", "kind": "recording", "stage": stage, "recording": rec,
              "context": _rel(cf), "source": rec + "/plan.json" if rp else None,
              "played_by": "pilot (auto-replay)" if pilot_played(rec, stage) else "user", "outcome": o}
        res = (rp or {}).get("result") or {}
        if rp:
            ex["result"] = {k: res.get(k) for k in ("outcome", "win_confirmed", "kills", "total", "leaks",
                                                    "leaks_note", "life_start", "life_end")}
            ex["steps"], ex["confirmed"] = compact_steps_from_actions(rp)
            ex["variant"] = rp.get("variant")
        why = None
        if not rp or not ex.get("steps"):
            why = "recording has no plan.json actions"
            if rp is not None and not rp.get("actions") and not (rp.get("result") or {}).get("kills"):
                # the recorder never saw a battle scene (formation / map snapshots only): not a win, not a loss
                why = "no battle in this recording (only formation / map snapshots; not a win, not a loss)"
                ex["no_battle"] = True
        elif "pilot" in ex["played_by"]:
            why = "played by the pilot, not the user (diagnostic only)"
        elif res.get("outcome") != "win":
            why = f"not a win ({res.get('outcome')})"
        elif not res.get("win_confirmed"):
            why = "win not confirmed (no result page / kills)"
        ex["included"], ex["why"] = why is None, why or "user win, confirmed (recording plan.json, not yet merged)"
        examples.append(ex)

    # VOD battles extracted by the vodscan session (streamers' runs): extra data, lower weight, never back-test truth.
    # vod_exclusions.json lists analysis folders known to be bad (e.g. the 2026-11-13 stale-frame capture bug).
    try:
        vod_excl = {k: v for k, v in C.load_json(VOD_EXCLUSIONS).items() if not k.startswith("_")}
    except (OSError, ValueError):
        vod_excl = {}
    for f in sorted(glob.glob(os.path.join(C.BLACKFLOW, "vodscan", "analysis", "*", "battle_plans", "*.vod_*.json"))):
        vid = os.path.basename(os.path.dirname(os.path.dirname(f)))
        try:
            d = C.load_json(f)
        except ValueError:
            continue
        rule0 = vod_excl.get(vid)
        n_cut = 0
        if isinstance(rule0, dict) and rule0.get("drop_actions"):
            d, n_cut = drop_vod_actions(d, rule0["drop_actions"], os.path.basename(f))
        n_sv = 0
        if isinstance(rule0, dict) and rule0.get("drop_side_view_tiles"):
            d, n_sv = drop_side_view_tiles(d)
        steps, conf = vod_steps(d)
        if n_cut:
            conf = {**conf, "dropped_by_correction": n_cut}
        if n_sv:
            conf = {**conf, "side_view_tiles_dropped": n_sv}
        res = d.get("result") or (d.get("context") or {}).get("outcome") or {}
        win = (res.get("outcome") or res.get("result")) == "win"
        why = None
        listed = _vod_index(os.path.dirname(os.path.dirname(f)))
        rule = vod_excl.get(vid)
        if isinstance(rule, dict) and rule.get("drop_tiles"):
            # squeezed wide game window: field tiles unreliable -> keep operator / order / time / facing only
            for st in steps:
                st["tile"] = None
            conf = {**conf, "tiles_dropped": True}
        if listed is not None and os.path.basename(f) not in listed:
            rule = "battle file not listed in index.json (stale build)"
        if isinstance(rule, dict) and rule.get("hold"):   # whole folder on hold (bad build); other keys kept for later
            why = f"vod folder on hold: {rule['hold']}"
        elif isinstance(rule, dict) and rule.get("only_window_s"):   # {"only_window_s": [lo, hi]}: one run only
            lo, hi = rule.get("only_window_s")
            t = ((d.get("context") or {}).get("vod") or {}).get("t")
            if t is None or (lo is not None and t < lo) or (hi is not None and t > hi):
                why = f"vod battle outside the usable run: {rule.get('why', '')}"
        elif isinstance(rule, str):                  # plain string: whole folder excluded
            why = f"vod folder excluded: {rule}"
        inferred, negative = None, False
        if not why and not win and (res.get("outcome") or res.get("result")) != "loss":
            # user 2026-11-15「把所有的battle都交给那个ai agent去学习」+「如果最后赢了，就接纳他们的所有决策」:
            # a battle the run went on after was won (a lost battle ends the run); so was the last battle of a
            # run that reached a real ending
            inferred = vod_inferred_win(os.path.dirname(os.path.dirname(f)), os.path.basename(f))
            if inferred:
                win = True
            else:
                negative = True
        if why:
            pass
        elif not win:
            why = f"vod: result {res.get('outcome') or res.get('result')}" + \
                  (" — last battle of a lost run, kept as a negative example" if negative else "")
        elif not d.get("actions"):
            why = "vod: win but no actions extracted"
        elif not steps:
            why = f"vod: win but all {len(d['actions'])} actions below confidence {VOD_MIN_CONF}"
        examples.append({"id": f"vod:{os.path.basename(f)[:-5]}", "kind": "vod", "vid": vid,
                         "stage": d.get("stage_name") or ((d.get("context") or {}).get("stage") or {}).get("name"),
                         "variant": d.get("variant"), "source": _rel(f),
                         "played_by": f"vod:{d.get('player') or d.get('source_video') or vid}",
                         "context_inline": d.get("context"), "outcome": res, "confirmed": conf, "steps": steps,
                         "included": why is None,
                         "why": why or ("vod: " + inferred + " (lower weight, not back-test truth)" if inferred
                                        else "vod win (lower weight, not back-test truth)"),
                         "inferred_win": bool(inferred) if why is None else False, "negative": negative,
                         "weight_scale": (float(rule.get("weight_scale", 1.0)) if isinstance(rule, dict) else 1.0)
                         * (INFERRED_SCALE if inferred else 1.0)})

    # fights reported by the coordinator but never recorded: outcome / squad only, never a placement sample
    for key, ov in CX.overrides().items():
        if not key.startswith("manual:"):
            continue
        examples.append({"id": key, "kind": "user_report", "stage": (ov.get("stage") or {}).get("name"),
                         "variant": (ov.get("stage") or {}).get("variant"), "played_by": "user",
                         "source": "planner_ai/context_overrides.json", "context_inline": ov,
                         "outcome": ov.get("outcome"), "steps": [], "included": False,
                         "why": "not recorded (no tiles / times): outcome and squad sample only"})

    # user battles without a confirmed result (user 2026-11-15「把所有的battle都交给那个ai agent去学习」):
    # inferred wins are used at lower weight; losses / probable losses are kept as negative examples
    for e in examples:
        if e.get("kind") not in ("recorder", "recording") or e.get("played_by") != "user" or e.get("included"):
            continue
        w = str(e.get("why", ""))
        if not (w.startswith("not a win") or w.startswith("win not confirmed")) or not e.get("steps"):
            continue
        if "(loss)" in w:
            e["negative"] = True
            e["why"] = w + " — kept as a negative example"
            continue
        inf = user_inferred_win(e)
        if inf:
            e.update(included=True, inferred_win=True, why=inf, weight_scale=INFERRED_SCALE)
        else:
            e["negative"] = True
            e["why"] = w + " — no sign the run went on: probable loss, kept as a negative example"

    # facings the user has not confirmed yet (context facing_pending): never facing ground truth
    for e in examples:
        ctx = None
        if e.get("context"):
            try:
                ctx = C.load_json(os.path.join(C.BLACKFLOW, e["context"]))
            except (OSError, ValueError):
                ctx = None
        if (ctx or {}).get("facing_pending"):
            for s in e.get("steps") or []:
                if s.get("type") in ("deploy", "summon"):
                    s["facing_confirmed"] = False
            e["confirmed"] = {**(e.get("confirmed") or {}), "facing_pending_user": True}
        elif (ctx or {}).get("facing_confirmed_by"):
            for s in e.get("steps") or []:
                if s.get("type") in ("deploy", "summon"):
                    s.pop("facing_confirmed", None)          # user-confirmed facing outranks the recorder source
            e["confirmed"] = {**(e.get("confirmed") or {}), "facing_unconfirmed": 0,
                              "facing_confirmed_by": ctx["facing_confirmed_by"]}
        # misread token steps the recorder later corrected, and summon placements read since (ark #68)
        for bad in (ctx or {}).get("drop_token_steps") or []:
            e["steps"] = [s for s in e.get("steps") or []
                          if not (s.get("operator") == bad.get("name") and s.get("tile") == bad.get("tile"))]
        if (ctx or {}).get("known_summons") and e.get("steps") is not None:
            have = {(s.get("operator"), tuple(s.get("tile") or ())) for s in e["steps"] if s.get("type") == "summon"}
            for ks in ctx["known_summons"]:
                if (ks.get("name"), tuple(ks.get("tile") or ())) not in have:
                    e["steps"].append(summon_step(ks))
            e["steps"].sort(key=lambda s: ((s.get("trigger") or {}).get("time") is None,
                                           (s.get("trigger") or {}).get("time") or 0))
        # summon-card drags the recorder saw but could not place: kept visibly, never invented as steps
        if (ctx or {}).get("unknown_summons"):
            e["unknown_summons"] = ctx["unknown_summons"]
            e["confirmed"] = {**(e.get("confirmed") or {}), "summons_unplaced": len(ctx["unknown_summons"])}
        # a left_field the user has not explained yet: keep the step, mark its cause unconfirmed
        for pe in (ctx or {}).get("pending_exits") or []:
            for s in e.get("steps") or []:
                t = (s.get("trigger") or {}).get("time") if isinstance(s.get("trigger"), dict) else None
                if s.get("type") == "retreat" and s.get("operator") == pe.get("operator") and t is not None \
                        and abs(t - float(pe.get("t") or 0)) <= 5:
                    s["cause_unconfirmed"] = True
        # a recorded retreat / left_field that the user says was a death is not a user action
        deaths = (ctx or {}).get("deaths") or []
        if deaths and e.get("steps"):
            kept = []
            for s in e["steps"]:
                t = (s.get("trigger") or {}).get("time") if isinstance(s.get("trigger"), dict) else None
                if s.get("type") == "retreat" and any(d.get("operator") == s.get("operator") and t is not None
                                                     and abs(t - float(d.get("t") or 0)) <= 5 for d in deaths):
                    continue
                kept.append(s)
            if len(kept) != len(e["steps"]):
                e["steps"] = kept
                e["deaths"] = deaths

    annotate_zero_leak(examples)

    for e in examples:
        e["weight"] =round(WEIGHTS.get(e.get("kind"), 0.0) * e.get("weight_scale", 1.0), 3) if e.get("included")             else 0.0

    refs = [{"kind": "facing_ground_truth", "source": _rel(f)} for f in
            sorted(glob.glob(os.path.join(C.BATTLEREC, "testdata", "facing_gt", "*.json")))]
    refs += [{"kind": "user_confirmations", "source": os.path.relpath(f, C.MAA_AGENT).replace("\\", "/")}
             for f in sorted(glob.glob(os.path.join(C.KNOWLEDGE, "学习记录*.md")))]
    inc = [e for e in examples if e.get("included")]
    user_rows = [e for e in examples if e.get("kind") in ZL.USER_KINDS]
    return {"format": "planner_ai-train-manifest/1", "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
            "counts": {"examples": len(examples), "included": len(inc),
                       "user_learn_ok": sum(1 for e in user_rows if e.get("learn_ok")),
                       "user_zero_leak_reasons": dict(sorted(Counter(ZL.bucket(e["zero_leak"]) for e in user_rows
                                                                     if e.get("zero_leak")).items())),
                       "user_confirmed": sum(1 for e in inc if e["kind"] == "user_confirmed"),
                       "recorder": sum(1 for e in inc if e["kind"] == "recorder"),
                       "recording": sum(1 for e in inc if e["kind"] == "recording"),
                       "vod": sum(1 for e in inc if e["kind"] == "vod"),
                       "inferred_wins": sum(1 for e in inc if e.get("inferred_win")),
                       "negatives": sum(1 for e in examples if e.get("negative")),
                       "with_context": sum(1 for e in inc if e.get("context")),
                       "stages": sorted({e["stage"] for e in inc})},
            "examples": examples, "references": refs}


def annotate_zero_leak(examples: list, registry: list | None = None) -> None:
    """User 2026-11-27 （手动操作偏好）: every user row gets zero_leak (zero_leak.assess) and
    learn_ok.  `included` keeps meaning "a confirmed user win" (back-test truth / diagnostics); learners read
    learnable().  A run console showing auto-replay input marks the row as the pilot's (desktop_app sessions too,
    which pilot_played() above does not see)."""
    reg = ZL.load_registry() if registry is None else registry
    by_rec: dict = {}
    for e in examples:
        if e.get("kind") in ("recorder", "recording") and e.get("recording"):
            by_rec.setdefault(e["recording"], []).append(e)
    for e in examples:
        if e.get("kind") not in ZL.USER_KINDS:
            continue
        linked = None
        if e["kind"] == "user_confirmed" and e.get("uc_recording"):
            linked = next(iter(by_rec.get(e["uc_recording"]) or []), None)
        v = ZL.assess(e, reg, linked=linked)
        if v["manual"] == "script" and e["kind"] in ("recorder", "recording") and e.get("played_by") == "user":
            e["played_by"] = "pilot (auto-replay)"
            if e.get("included"):
                e.update(included=False, why="played by the pilot, not the user (run console: %s)" % v["manual_why"])
        e["zero_leak"] = v
        e["learn_ok"] = bool(v["learn_ok"] and e.get("included"))


_UC_REC = re.compile(r"((?:pilot_live|pilot|desktop_app)/[^\s，,；;）)]*?/battles/[^\s，,；;）)/]+)")


def uc_recording(uc: dict):
    """The recording a user_confirmed plan names in its own text (timing / by / note), relative to blackflow/;
    None when it names none (then no recording is attributed to it: no guessing across fights)."""
    for k in ("timing", "by", "note", "skill_note"):
        m = _UC_REC.search(str(uc.get(k) or "").replace("\\", "/"))
        if m:
            return m.group(1).rstrip("/")
    return None


def learnable(e: dict) -> bool:
    """May a learner (priors, few-shot examples, the user's play summary) use this row?  User rows: only a verified
    0-leak fight the user played by hand (learn_ok).  VOD rows (other players' videos) keep their own rules."""
    if e.get("kind") == "vod":
        return bool(e.get("included"))
    return bool(e.get("included") and e.get("learn_ok"))


def load() -> dict:
    try:
        return C.load_json(MANIFEST)
    except (OSError, ValueError):
        return build()


def main():
    m = build()
    C.dump_json(MANIFEST, m)
    c = m["counts"]
    print(f"wrote {MANIFEST}: {c['examples']} rows, {c['included']} included ({c['user_confirmed']} user_confirmed, "
          f"{c['recorder']} recorder, {c['with_context']} with context), stages {', '.join(c['stages'])}")


if __name__ == "__main__":
    main()

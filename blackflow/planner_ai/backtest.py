"""planner_ai/backtest.py - test the planner on every stage the user has won (offline).

    python backtest.py [--transport heuristic|file|api] [--responses DIR] [--only STAGE] [--prepare]

For every battle_plans/user_confirmed/<case>.json:
  1. build the stage pack with --holdout (the user's plan, the recorder's plans of that stage and user-derived stage
     notes are hidden).  Squad = the formation of the recorded win (battle_plans/<stage>.*.json whose squad holds every
     operator the user deployed), so the planner gets the same operators the user had.
  2. generate a plan: heuristic baseline always; plus the LLM plan (--transport api, or --transport file reading
     <responses>/<case>.txt - answers produced elsewhere from backtest/prompts/<case>.txt).
  3. compare with the user's plan: same operators?  same / adjacent tiles?  facing?  timing difference?  skill choice?
  4. write planner_ai/BACKTEST.md and planner_ai/backtest/results.json.

--prepare only writes packs + prompts (no generation).
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import sys
from collections import Counter

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as C        # noqa: E402
import plan as P          # noqa: E402
import stage_pack as SP   # noqa: E402

BT_DIR = os.path.join(C.HERE, "backtest")
WEIGHTS = {"operators": 0.25, "tiles": 0.30, "facing": 0.15, "timing": 0.15, "skills": 0.15}
TIMING_SCALE_S = 30.0        # |dt| >= 30 s scores 0


# ------------------------------------------------------------------------------------------------ cases
def user_ops(uc: dict) -> list:
    out = []
    for s in uc.get("steps") or []:
        if s.get("type") == "deploy" and s.get("operator") and s["operator"] not in out:
            out.append(s["operator"])
    return out


def find_squad(stage: str, ops: list) -> tuple[list, str]:
    """The recorder's formation of a USER win of this stage that contains every operator the user deployed
    (fights the pilot played are skipped, see manifest.py)."""
    import manifest as MF
    con = C.db()
    best = None
    ok_src = {e["source"] for e in MF.load()["examples"] if e.get("kind") == "recorder" and e.get("included")}
    for f in glob.glob(os.path.join(C.PLANS_DIR, f"{stage}.*.json")) + glob.glob(os.path.join(C.PLANS_DIR,
                                                                                               f"{stage}.json")):
        if f.endswith(".copilot.json"):
            continue
        try:
            d = C.load_json(f)
        except ValueError:
            continue
        if (d.get("result") or {}).get("outcome") != "win" or                 os.path.relpath(f, C.BLACKFLOW).replace("\\", "/") not in ok_src:
            continue
        names = {s.get("name") for s in d.get("squad") or []}
        if not set(ops) <= names:
            continue
        stamp = (d.get("recording") or {}).get("recorded_at") or os.path.basename(f)
        if best is None or stamp > best[0]:
            best = (stamp, d, f)
    if best:
        return SP.squad_from_recorder_squad(con, best[1].get("squad")), \
            f"recorded formation {os.path.relpath(best[2], C.BLACKFLOW)}"
    return [{"name": o} for o in ops], "user plan's operators (no recorded formation found - leaks which were used)"


def cases(only: str | None = None) -> list:
    out = []
    for f in sorted(glob.glob(os.path.join(C.UC_DIR, "*.json"))):
        uc = C.load_json(f)
        case = os.path.splitext(os.path.basename(f))[0]
        if only and only not in (case, uc.get("stage")):
            continue
        out.append({"case": case, "stage": uc["stage"], "uc": uc, "path": f})
    return out


def case_context(c: dict) -> tuple[dict | None, str | None]:
    """The reconstructed context (CONTEXT_SCHEMA) of the recording of this user win, via train_manifest.json."""
    import manifest as MF
    for e in MF.load()["examples"]:
        if e.get("id") == f"uc:{c['case']}" and e.get("context"):
            try:
                return C.load_json(os.path.join(C.BLACKFLOW, e["context"])), e["context"]
            except (OSError, ValueError):
                return None, None
    return None, None


def feature_key(features) -> str:
    if features is None:
        return "features not recorded"
    if not features:
        return "no features"
    return "+".join(sorted({f.get("kind") for f in features}))


def build_case_pack(c: dict) -> dict:
    """Full stage information as it was at that fight (user 2026-11-13（手动操作偏好）):
    the reconstructed context when the recording is known, else the recorded formation."""
    uc = c["uc"]
    v = uc.get("variant") if uc.get("variant") in ("normal", "emergency") else ""
    squad, src = find_squad(c["stage"], user_ops(uc))
    ctx, ctx_src = case_context(c)
    if ctx:
        kw = SP.apply_context(ctx)
        kw.pop("stage", None)
        kw["variant"] = v
        if not kw.get("squad"):
            kw["squad"] = squad
        if kw.get("relics") is None:
            kw["relics"] = []
        pack = SP.build_pack(c["stage"], holdout=True, **kw)
        src = f"context {ctx_src}"
    else:
        pack = SP.build_pack(c["stage"], v, squad=squad, holdout=True, relics=[], utopia=None,
                             features=uc.get("features"))
    pack["stage"]["variant"] = uc.get("variant") or pack["stage"]["variant"]
    pack["sources"]["squad"] = src
    pack["sources"]["context"] = ctx_src
    return pack


# ------------------------------------------------------------------------------------------------ compare
def deploys(plan: dict) -> dict:
    """operator -> its first deploy step (summons excluded)."""
    out = {}
    for s in plan.get("steps") or []:
        if s.get("type") == "deploy" and s.get("operator") and s["operator"] not in out:
            out[s["operator"]] = s
    return out


def _time(s: dict):
    tr = s.get("trigger")
    return float(tr["time"]) if isinstance(tr, dict) and tr.get("time") is not None else None


def route_compare(gen: dict, user: dict, pack: dict | None) -> dict | None:
    """Which routes the user's deploys covered (in time) versus the planner's."""
    if not pack or not (pack.get("routes") or {}).get("routes"):
        return None
    import routes as RT
    cu = {c["route"]: c for c in RT.coverage(P.normalize(user, pack), pack)}
    cg = {c["route"]: c for c in RT.coverage(gen, pack)}
    ids = sorted(cu, key=lambda x: int(x[1:]))
    u_cov = {r for r in ids if cu[r].get("covered_by")}
    g_cov = {r for r in ids if cg.get(r, {}).get("covered_by")}
    return {"routes": len(ids), "user_covered": sorted(u_cov), "gen_covered": sorted(g_cov),
            "user_in_time": sorted(r for r in ids if cu[r].get("ok")),
            "gen_in_time": sorted(r for r in ids if cg.get(r, {}).get("ok")),
            "agree": round(sum(1 for r in ids if (r in u_cov) == (r in g_cov)) / len(ids), 3),
            "gen_missed_user_routes": sorted(u_cov - g_cov)}


def compare(gen: dict, user: dict, pack: dict | None = None) -> dict:
    gd, ud = deploys(gen), deploys(user)
    gops, uops = set(gd), set(ud)
    union = gops | uops
    jacc = len(gops & uops) / len(union) if union else 1.0
    rows, tile_sc, face_sc, time_sc, dts = [], [], [], [], []
    for op, us in ud.items():
        gs = gd.get(op)
        row = {"operator": op, "user_tile": us.get("tile"), "user_dir": us.get("direction"), "user_t": _time(us)}
        if gs is None:
            row["missing"] = True
            tile_sc.append(0.0)
            face_sc.append(0.0)
            if row["user_t"] is not None:
                time_sc.append(0.0)
            rows.append(row)
            continue
        ut, gt = us.get("tile"), gs.get("tile")
        dist = max(abs(ut[0] - gt[0]), abs(ut[1] - gt[1])) if ut and gt else None
        row.update(gen_tile=gt, gen_dir=gs.get("direction"), gen_t=_time(gs), tile_dist=dist)
        tile_sc.append(1.0 if dist == 0 else 0.5 if dist == 1 else 0.0)
        face_sc.append(1.0 if gs.get("direction") == us.get("direction") else 0.0)
        if row["user_t"] is not None and row["gen_t"] is not None:
            d = row["gen_t"] - row["user_t"]
            row["dt"] = round(d, 1)
            dts.append(d)
            time_sc.append(max(0.0, 1.0 - abs(d) / TIMING_SCALE_S))
        rows.append(row)
    usk, gsk = user.get("skills") or {}, gen.get("skills") or {}
    sk_rows = [(op, usk[op], gsk.get(op)) for op in usk if op in uops]
    skill_sc = [1.0 if g == u else 0.0 for _, u, g in sk_rows]

    def mean(xs):
        return sum(xs) / len(xs) if xs else None
    parts = {"operators": jacc, "tiles": mean(tile_sc), "facing": mean(face_sc), "timing": mean(time_sc),
             "skills": mean(skill_sc)}
    wsum = sum(WEIGHTS[k] for k, v in parts.items() if v is not None)
    score = sum(WEIGHTS[k] * v for k, v in parts.items() if v is not None) / wsum if wsum else 0.0
    first_u = next(iter(ud), None)
    first_g = next(iter(gd), None)
    return {
        "same_operators": gops == uops, "user_ops": sorted(uops), "gen_ops": sorted(gops),
        "missing_ops": sorted(uops - gops), "extra_ops": sorted(gops - uops), "op_jaccard": round(jacc, 3),
        "tiles_same": sum(1 for r in rows if r.get("tile_dist") == 0),
        "tiles_adjacent": sum(1 for r in rows if r.get("tile_dist") == 1),
        "tiles_total": len(rows),
        "facing_match": sum(1 for r in rows if not r.get("missing") and r.get("gen_dir") == r.get("user_dir")),
        "timing_mean_abs_dt": round(mean([abs(d) for d in dts]), 1) if dts else None,
        "timing_mean_dt": round(mean(dts), 1) if dts else None,
        "skills_match": sum(1 for s in skill_sc if s == 1.0), "skills_total": len(skill_sc),
        "skill_rows": sk_rows,
        "first_deploy_match": first_u == first_g,
        "parts": {k: (round(v, 3) if v is not None else None) for k, v in parts.items()},
        "score": round(score, 3), "rows": rows, "routes": route_compare(gen, user, pack),
    }


def error_kinds(cmp: dict, valid: bool) -> list:
    k = []
    if not valid:
        k.append("plan failed validation")
    if cmp["missing_ops"]:
        k.append("left out an operator the user used")
    if cmp["extra_ops"]:
        k.append("deployed an operator the user did not need")
    if not cmp["first_deploy_match"]:
        k.append("different first deploy")
    for r in cmp["rows"]:
        if r.get("missing"):
            continue
        if r.get("tile_dist") is not None and r["tile_dist"] > 1:
            k.append("tile 2+ tiles away from the user's")
        if r.get("gen_dir") != r.get("user_dir"):
            k.append("different facing")
        if r.get("dt") is not None and r["dt"] > 10:
            k.append("deploy >10 s later than the user")
        if r.get("dt") is not None and r["dt"] < -10:
            k.append("deploy >10 s earlier than the user")
    for _, u, g in cmp["skill_rows"]:
        if g != u:
            k.append("different skill")
    return k


# ------------------------------------------------------------------------------------------------ run
def generate(pack: dict, transport: str, case: str, responses: str | None) -> tuple[dict | None, list, list, str]:
    if transport == "heuristic":
        plan = P.heuristic_plan(pack)
        e, w = P.validate(plan, pack)
        return plan, e, w, "heuristic"
    if transport == "learned":
        import priors as PR
        plan = PR.learned_plan(pack, PR.learn_cached([pack["stage"]["name"]]))     # leave-one-stage-out
        e, w = P.validate(plan, pack)
        return plan, e, w, "learned priors (LOSO)"
    if transport == "file":
        path = os.path.join(responses or os.path.join(BT_DIR, "responses"), f"{case}.txt")
        if not os.path.exists(path):
            return None, ["no response file"], [], "missing"
        with open(path, encoding="utf-8") as f:
            plan, e, w = P.plan_from_text(pack, f.read())
        return plan, e, w, os.path.relpath(path, C.HERE)
    plan, e, w, log = P.plan_with_api(pack, draft=case_draft(pack) if DRAFT else None)
    C.dump_json(os.path.join(BT_DIR, "api_logs", f"{case}.json"), log)
    return plan, e, w, f"api {P.MODEL}"


DRAFT = False                  # --draft: LLM edits the learned-priors draft (prompts in prompts_draft/)


def case_draft(pack: dict) -> dict:
    import priors as PR
    return PR.learned_plan(pack, PR.learn_cached([pack["stage"]["name"]]))       # leave-one-stage-out


def run(transport: str = "heuristic", responses: str | None = None, only: str | None = None,
        prepare: bool = False, extra: dict | None = None) -> list:
    results = []
    for c in cases(only):
        pack = build_case_pack(c)
        C.dump_json(os.path.join(BT_DIR, "packs", f"{c['case']}.json"), pack)
        os.makedirs(os.path.join(BT_DIR, "prompts"), exist_ok=True)
        with open(os.path.join(BT_DIR, "prompts", f"{c['case']}.txt"), "w", encoding="utf-8") as f:
            f.write("=== SYSTEM ===\n" + P.SYSTEM + "\n\n=== USER ===\n" + P.build_prompt(pack, pretty=True) + "\n")
        if DRAFT:
            os.makedirs(os.path.join(BT_DIR, "prompts_draft"), exist_ok=True)
            with open(os.path.join(BT_DIR, "prompts_draft", f"{c['case']}.txt"), "w", encoding="utf-8") as f:
                f.write("=== SYSTEM ===\n" + P.SYSTEM + "\n\n=== USER ===\n" +
                        P.build_prompt(pack, pretty=True, draft=case_draft(pack)) + "\n")
        if prepare:
            print(f"prepared {c['case']}")
            continue
        res = {"case": c["case"], "stage": c["stage"], "variant": c["uc"].get("variant"),
               "features": feature_key((pack.get("features") or {}).get("present")),
               "context": pack["sources"].get("context"),
               "squad": [o["name"] for o in pack["operators"]], "squad_source": pack["sources"].get("squad"),
               "planners": {}}
        planners = [("heuristic", "heuristic", None), ("learned", "learned", None)] + \
            ([("llm", transport, responses)] if transport not in ("heuristic", "learned") else []) + \
            [(f"llm_{k}", "file", d) for k, d in (extra or {}).items()]
        for key, tp, rdir in planners:
            plan, e, w, src = generate(pack, tp, c["case"], rdir)
            if plan is None:
                res["planners"][key] = {"source": src, "valid": False, "errors": e, "missing": True}
                continue
            plan_out = P.finalize(plan, pack, e, w, tp, None)
            C.dump_json(os.path.join(BT_DIR, "plans", key, f"{c['case']}.json"), plan_out)
            cmp = compare(plan, c["uc"], pack)
            if DRAFT and key.startswith("llm"):
                cmp["draft_diff"] = P.edit_diff(case_draft(pack), plan)
            res["planners"][key] = {"source": src, "valid": not e, "errors": e, "warnings": w, "compare": cmp,
                                    "error_kinds": error_kinds(cmp, not e)}
        results.append(res)
        msg = "  ".join(f"{k}: score {v['compare']['score'] if 'compare' in v else '-'} valid={v['valid']}"
                        for k, v in res["planners"].items())
        print(f"{c['case']:<12} {msg}")
    if not prepare:
        C.dump_json(os.path.join(BT_DIR, "results.json"), results)
        leaks = leak_analysis()
        C.dump_json(os.path.join(BT_DIR, "leaks.json"), leaks)
        write_report(results, os.path.join(C.HERE, "BACKTEST.md"), leaks)
    return results


# ------------------------------------------------------------------------------------------------ report
def _fmt_ops(cmp):
    s = "=" if cmp["same_operators"] else ""
    if cmp["missing_ops"]:
        s += " −" + ",".join(cmp["missing_ops"])
    if cmp["extra_ops"]:
        s += " +" + ",".join(cmp["extra_ops"])
    return s.strip() or "="


def summary(results: list, key: str) -> dict | None:
    rs = [r["planners"][key] for r in results if key in r["planners"] and "compare" in r["planners"][key]]
    if not rs:
        return None
    n = len(rs)
    cm = [r["compare"] for r in rs]
    tiles_total = sum(c["tiles_total"] for c in cm)
    dts = [abs(row["dt"]) for c in cm for row in c["rows"] if row.get("dt") is not None]
    sk_total = sum(c["skills_total"] for c in cm)
    kinds = Counter(k for r in rs for k in set(r["error_kinds"]))
    return {
        "cases": n, "valid": sum(1 for r in rs if r["valid"]),
        "score": round(sum(c["score"] for c in cm) / n, 3),
        "same_ops": sum(1 for c in cm if c["same_operators"]),
        "op_jaccard": round(sum(c["op_jaccard"] for c in cm) / n, 3),
        "first_deploy": sum(1 for c in cm if c["first_deploy_match"]),
        "tiles_same": sum(c["tiles_same"] for c in cm), "tiles_adj": sum(c["tiles_adjacent"] for c in cm),
        "tiles_total": tiles_total, "facing": sum(c["facing_match"] for c in cm),
        "timing_mean_abs": round(sum(dts) / len(dts), 1) if dts else None, "timing_n": len(dts),
        "skills": sum(c["skills_match"] for c in cm), "skills_total": sk_total,
        "route_agree": round(sum(c["routes"]["agree"] for c in cm if c.get("routes")) /
                             max(1, sum(1 for c in cm if c.get("routes"))), 3),
        "routes_user_covered": sum(len(c["routes"]["user_covered"]) for c in cm if c.get("routes")),
        "routes_gen_missed": sum(len(c["routes"]["gen_missed_user_routes"]) for c in cm if c.get("routes")),
        "routes_gen_in_time": sum(len(c["routes"]["gen_in_time"]) for c in cm if c.get("routes")),
        "routes_user_in_time": sum(len(c["routes"]["user_in_time"]) for c in cm if c.get("routes")),
        "routes_total": sum(c["routes"]["routes"] for c in cm if c.get("routes")),
        "kinds": kinds.most_common(),
    }


def leak_analysis() -> list:
    """User fights that leaked: which routes the user's own deploys left uncovered or covered late."""
    import manifest as MF
    import routes as RT
    out = []
    for e in MF.load()["examples"]:
        o = e.get("outcome") or {}
        if not e.get("included") or not o.get("leaks") or (o.get("leaks") or 0) <= 0 or not e.get("steps"):
            continue
        ctx = None
        if e.get("context"):
            try:
                ctx = C.load_json(os.path.join(C.BLACKFLOW, e["context"]))
            except (OSError, ValueError):
                ctx = None
        ops = list(dict.fromkeys(s.get("operator") for s in e["steps"] if s.get("type") == "deploy"))
        squad = [{"name": f["name"], "elite": f.get("elite")} for f in (ctx or {}).get("formation") or []] or             [{"name": o} for o in ops if o]
        v = e.get("variant") if e.get("variant") in ("normal", "emergency") else ""
        try:
            pack = SP.build_pack(e["stage"], v, squad=squad, relics=[], utopia=None, examples=False)
        except SystemExit:
            continue
        plan = P.normalize({"steps": e["steps"]}, pack)
        cov = RT.coverage(plan, pack)
        bad = [c for c in cov if not c.get("ok")]
        out.append({"example": e["id"], "stage": e["stage"], "variant": e.get("variant"), "leaks": o.get("leaks"),
                    "routes": len(cov), "uncovered": [c["route"] for c in bad if not c.get("covered_by")],
                    "late": [c["route"] for c in bad if c.get("covered_by")],
                    "detail": [c["note"] for c in bad][:6],
                    "route_turns": {r["id"]: r["turns"][:80] for r in pack["routes"]["routes"]
                                    if r["id"] in {c["route"] for c in bad}}})
    return out


CONTAMINATED: set = set()      # cases whose stand-in saw the user's answer via another pack (--contaminated)


def write_report(results: list, path: str, leaks: list | None = None) -> None:
    L = ["# planner_ai back-test", "",
         f"Generated {dt.datetime.now().isoformat(timespec='minutes')} by `planner_ai/backtest.py`. "
         "Every stage the user has won (`battle_plans/user_confirmed/*.json`) is planned again with the user's plan, "
         "the recorder's plans of that stage and user-derived stage notes hidden (`stage_pack.py --holdout`). The "
         "squad is the formation of the user's recorded win, so the planner had the same operators. Collectibles "
         "and 实托邦 are not recorded for those battles and are left empty.", "",
         "Score per stage = 0.25 operator overlap (Jaccard) + 0.30 tiles (1 same, 0.5 adjacent) + 0.15 facing + "
         "0.15 timing (1 − |Δt|/30 s) + 0.15 skill choice, over the operators the user deployed. Parts with no "
         "data (e.g. no user times) are left out and the weights renormalised.", ""]
    labels = {"llm": "LLM planner", "heuristic": "heuristic baseline (no LLM)",
              "learned": "learned-priors baseline (no LLM, leave-one-stage-out)"}
    keys = ["llm"] + sorted({k for r in results for k in r["planners"] if k.startswith("llm_")}) + \
        ["learned", "heuristic"]
    keys = [k for k in keys if any(k in r["planners"] for r in results)]
    for k in keys:
        if k.startswith("llm_"):
            labels[k] = f"LLM planner ({k[4:]})"
    L += ["## Overall", "", "| planner | cases | valid | score | same operator set | first deploy same | "
          "tiles same / adjacent / total | facing | mean abs Δt (n) | skills | routes covered in time "
          "(planner / user / all) | route agreement | user-covered routes the planner missed |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for key in keys:
        s = summary(results, key)
        if not s:
            continue
        src = next((r["planners"][key]["source"] for r in results if key in r["planners"]), "")
        L.append(f"| {labels[key]} ({os.path.basename(os.path.dirname(src.replace(chr(92), '/'))) if key.startswith('llm') else 'no LLM'}) | {s['cases']} | "
                 f"{s['valid']} | **{s['score']:.2f}** | {s['same_ops']} | {s['first_deploy']} | "
                 f"{s['tiles_same']} / {s['tiles_adj']} / {s['tiles_total']} | {s['facing']}/{s['tiles_total']} | "
                 f"{s['timing_mean_abs']} s ({s['timing_n']}) | {s['skills']}/{s['skills_total']} | "
                 f"{s['routes_gen_in_time']} / {s['routes_user_in_time']} / {s['routes_total']} | "
                 f"{s['route_agree']:.2f} | {s['routes_gen_missed']} |")
    if CONTAMINATED:
        clean = [r for r in results if r["case"] not in CONTAMINATED]
        sc = summary(clean, "llm")
        if sc:
            L.append(f"| LLM planner without possibly contaminated cases ({', '.join(sorted(CONTAMINATED))}) | "
                     f"{sc['cases']} | {sc['valid']} | **{sc['score']:.2f}** | {sc['same_ops']} | "
                     f"{sc['first_deploy']} | {sc['tiles_same']} / {sc['tiles_adj']} / {sc['tiles_total']} | "
                     f"{sc['facing']}/{sc['tiles_total']} | {sc['timing_mean_abs']} s ({sc['timing_n']}) | "
                     f"{sc['skills']}/{sc['skills_total']} | – | – | – |")
        for key in ("learned", "heuristic"):
            sk = summary(clean, key)
            if sk:
                L.append(f"| {key} on the same {sk['cases']} cases | {sk['cases']} | {sk['valid']} | "
                         f"**{sk['score']:.2f}** | | | | | | | | | |")
    arch = os.path.join(BT_DIR, "results_v1.json")
    if os.path.exists(arch):
        try:
            s1 = summary(C.load_json(arch), "llm")
        except (ValueError, KeyError):
            s1 = None
        if s1:
            L.append(f"| LLM planner v1 (first prompt: no routes / features / few-shot / context; archived "
                     f"`backtest/BACKTEST_v1.md`) | {s1['cases']} | {s1['valid']} | **{s1['score']:.2f}** | "
                     f"{s1['same_ops']} | {s1['first_deploy']} | {s1['tiles_same']} / {s1['tiles_adj']} / "
                     f"{s1['tiles_total']} | {s1['facing']}/{s1['tiles_total']} | {s1['timing_mean_abs']} s "
                     f"({s1['timing_n']}) | {s1['skills']}/{s1['skills_total']} | – | – | – |")
    L.append("")
    for key in keys:
        if not summary(results, key):
            continue
        L += [f"## Per stage: {labels[key]}", "",
              "| case | valid | operators (= same, −missing, +extra) | tiles same/adj/n | facing | Δt per operator "
              "(gen − user) | skills | score |", "|---|---|---|---|---|---|---|---|"]
        for r in results:
            p = r["planners"].get(key)
            if not p or "compare" not in p:
                L.append(f"| {r['case']} | – | (no plan: {'; '.join(p['errors']) if p else 'not run'}) |||||| ")
                continue
            c = p["compare"]
            dts = ", ".join(f"{row['operator']} {row['dt']:+.0f}" for row in c["rows"] if row.get("dt") is not None)
            L.append(f"| {r['case']} | {'yes' if p['valid'] else 'NO'} | {_fmt_ops(c)} | {c['tiles_same']}/"
                     f"{c['tiles_adjacent']}/{c['tiles_total']} | {c['facing_match']}/{c['tiles_total']} | "
                     f"{dts or '–'} | {c['skills_match']}/{c['skills_total']} | {c['score']:.2f} |")
        L.append("")
    L += ["## Per stage variant and features", "",
          "Examples are keyed by stage + variant + features (刺箱子 / 箱子 / 宝箱怪). A plan for one key is never "
          "reused for another.", "", "| variant | features | cases | LLM score | heuristic score |", "|---|---|---|---|---|"]
    groups = {}
    for r in results:
        groups.setdefault((r.get("variant"), r.get("features")), []).append(r)
    for (v, f), rs in sorted(groups.items(), key=str):
        def avg(key):
            xs = [x["planners"][key]["compare"]["score"] for x in rs if "compare" in x["planners"].get(key, {})]
            return f"{sum(xs) / len(xs):.2f}" if xs else "–"
        L.append(f"| {v} | {f} | {len(rs)} | {avg('llm')} | {avg('heuristic')} |")
    with_feat = [r for r in results if r.get("features") not in ("features not recorded", "no features")]
    L += ["", f"User examples with a 刺箱子 / 箱子 / 宝箱怪 present: **{len(with_feat)}**. "
          + ("None of the user's recorded wins says whether a box or mimic was on the map (the recorder did not "
             "check), so there is no back-test for the feature versions yet. The planner still receives the "
             "possible box tiles and the feature rules (`feature_rules.md`)." if not with_feat else ""), ""]
    if leaks:
        L += ["## User fights that leaked: routes left open", "",
              "Recorded user wins with leaks, and the routes the user's own deploys did not cover, or covered after "
              "the estimated first arrival (`routes.coverage`). This shows where to look when a leak happened; "
              "arrival times are estimates.", "",
              "| example | leaks | routes | not covered | covered late | detail |", "|---|---|---|---|---|---|"]
        for x in leaks:
            L.append(f"| {x['example']} | {x['leaks']} | {x['routes']} | {', '.join(x['uncovered']) or '–'} | "
                     f"{', '.join(x['late']) or '–'} | {'; '.join(x['detail'][:3])} |")
        L.append("")
    L += ["## How the LLM plans were produced (read before trusting the numbers)", "",
          "- **No API key in this environment.** `ANTHROPIC_API_KEY` is unset and the `anthropic` package is not "
          "installed, so `plan.py --transport api` was not run. Instead, fresh Claude subagents (same model "
          "family) each got only `backtest/prompts/<case>.txt`: the exact system prompt plus the pack, with "
          "line breaks added. They wrote the answer the model would give, and `--transport file` validated and "
          "scored it. Plans that failed validation got the validator's repair message once, as `plan_with_api` "
          "would send. `LLM planner (pass0)` is the first answer, `LLM planner` the answer after repair. Re-run "
          "`python -B backtest.py --transport api` with a key for the real API numbers.",
          "- **Draft-edit runs (`--draft`).** Each case had its own isolated subagent that read only that case's "
          "prompt, so those runs have no cross-case contamination.",
          "- **Small contamination (v2 / v3 only).** One subagent planned 3–4 cases in a row. The few-shot examples of a later "
          "case can include the user's win of an earlier case that subagent had already planned. Two subagents "
          "said so, for 急不可耐 / 无主地_冬时开 and 猎犬病原. Independent API calls do not have this problem.",
          "- **Rule change.** 予愿安洁莉娜 精二 → S3 is a user rule from 2026-11-13, newer than the recorded wins. "
          "Where the context says she was 精二, the planner follows the rule (S3) while the user's older plan used "
          "S2, so those count as skill mismatches.",
          "- **Elite information.** Elite is reconstructed (run state `promoted`, or a 精二-only skill shown). Where "
          "it is unknown, 精一 is assumed, which decides the 机械师 / 予愿安洁莉娜 skill rule.",
          "- **Small sample.** There are 11 cases, two of them the same stage (无主地), and every case has one user "
          "plan as truth. A different plan can also win, so a low similarity score does not mean a plan would "
          "lose.", ""]
    L += ["## Most frequent differences from the user", ""]
    for key in keys:
        s = summary(results, key)
        if not s:
            continue
        L.append(f"**{labels[key]}** (cases out of {s['cases']}): " +
                 "; ".join(f"{k} ×{n}" for k, n in s["kinds"]) + ".")
        L.append("")
    L += ["## Details", ""]
    for r in results:
        L.append(f"### {r['case']} ({r['variant']})")
        L.append(f"Squad given: {', '.join(r['squad'])} — from {r['squad_source']}.")
        for key in keys:
            p = r["planners"].get(key)
            if not p or "compare" not in p:
                continue
            c = p["compare"]
            L.append(f"- {labels[key]}: " + "; ".join(
                f"{row['operator']} user {row['user_tile']}{row['user_dir'] or ''}@{row['user_t']} → "
                + ("not deployed" if row.get("missing") else
                   f"gen {row['gen_tile']}{row['gen_dir']}@{row['gen_t']}") for row in c["rows"]) +
                (f"; skills user/gen {[(o, u, g) for o, u, g in c['skill_rows']]}" if c["skill_rows"] else "") +
                (f"; extra {c['extra_ops']}" if c["extra_ops"] else ""))
            if p["errors"]:
                L.append(f"  - validation errors: {'; '.join(p['errors'])}")
        L.append("")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L))


def main(argv=None):
    ap = argparse.ArgumentParser(description="back-test the planner against the user's wins")
    ap.add_argument("--transport", choices=("heuristic", "file", "api"), default="heuristic")
    ap.add_argument("--responses", help="dir with <case>.txt answers (transport file)")
    ap.add_argument("--only")
    ap.add_argument("--prepare", action="store_true", help="only write packs and prompts")
    ap.add_argument("--extra", action="append", default=[], help="label=DIR: also score answers in DIR (file)")
    ap.add_argument("--contaminated", default="", help="comma-separated cases to also report without")
    ap.add_argument("--draft", action="store_true", help="LLM edits the learned-priors draft (prompts_draft/)")
    a = ap.parse_args(argv)
    CONTAMINATED.update(x for x in a.contaminated.split(",") if x)
    global DRAFT
    DRAFT = a.draft
    run(a.transport, a.responses, a.only, a.prepare, dict(x.split("=", 1) for x in a.extra))


if __name__ == "__main__":
    main()

"""planner_ai/priors.py - learn the user's placement / timing / facing habits as stage-INDEPENDENT features.

User 2026-11-13: 「我每个关卡的具体摆放都要作为ai的train data，争取用最少的train data让ai根据关卡信息对相应关卡
学会放干员和开技能」.  A deploy is not memorised as "stage X tile r,c" but described relative to that stage's own
geometry (routes.py), so it transfers to a stage never seen:

  per deploy:  order (1st, 2nd …), class / position, distance from the nearest enemy path (0 = on it), steps from
               there to the blue base, on a choke or not, lead = first enemy ETA at that path tile − deploy time,
               facing relative to the route: toward the incoming enemies / toward the base / sideways, and
               absolute facing (the user often just faces up)
  per fight:   number of operators, skills fired "when ready" vs at a set time

learn(exclude_stages) aggregates these over the training examples (train_manifest.json, weighted: user_confirmed
1.0, recorder 0.8, recording 0.7, vod 0.4), never over a held-out stage.  style_text() is what the prompt gets;
learned_plan() is a no-LLM baseline that uses only these priors + the stage geometry.
"""
from __future__ import annotations

import os
import statistics
import sys
from collections import Counter, defaultdict

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as C   # noqa: E402

_GEOM: dict = {}
USER_MIN = 3          # own deploys of an operator needed before its priors use the user's fights only


def geometry(stage: str, variant: str = "") -> dict | None:
    """Static stage geometry: deployable tiles, routes, chokes, blue bases (cached)."""
    key = (stage, variant if variant in ("normal", "emergency") else "")
    if key in _GEOM:
        return _GEOM[key]
    import routes as RT
    import stage_pack as SP
    con = C.db()
    try:
        st = SP.find_stage(con, stage, key[1])
    except SystemExit:
        _GEOM[key] = None
        return None
    mp = SP.build_map(con, st)
    mp.pop("_level", None)
    rm = RT.routes_for_stage(con, st)
    g = {"stage": st["name"], "H": mp["height"], "W": mp["width"], "deployable": mp["deployable"],
         "routes": rm["routes"], "chokes": [tuple(c["tile"]) for c in rm["chokes"]],
         "blue": [tuple(b) for b in mp["blue_bases"]]}
    _GEOM[key] = g
    return g


def _dir_of(dr: float, dc: float) -> str | None:
    if dr == 0 and dc == 0:
        return None
    if abs(dr) >= abs(dc):
        return "up" if dr > 0 else "down"
    return "right" if dc > 0 else "left"


def place_features(g: dict, tile, t: float | None = None) -> dict:
    """Describe a tile relative to the stage's routes."""
    tile = tuple(tile)
    best = None
    for r in g["routes"]:
        path = [tuple(p) for p in r["path"]]
        for i, p in enumerate(path):
            d = abs(p[0] - tile[0]) + abs(p[1] - tile[1])
            key = (d, -r["count"])
            if best is None or key < best[0]:
                best = (key, r, i, path)
    if best is None:
        return {}
    (d, _), r, i, path = best
    eta = r["eta"].get(f"{path[i][0]},{path[i][1]}")
    up = path[max(0, i - 3):i] or path[:1]
    down = path[i + 1:i + 4] or path[-1:]
    cu = (sum(p[0] for p in up) / len(up) - tile[0], sum(p[1] for p in up) / len(up) - tile[1])
    cd = (sum(p[0] for p in down) / len(down) - tile[0], sum(p[1] for p in down) / len(down) - tile[1])
    return {"dist_path": d, "to_base": len(path) - 1 - i, "on_choke": tile in g["chokes"], "route": r["id"],
            "route_share": r["count"] / max(1e-6, sum(x["count"] for x in g["routes"])),
            "eta": eta, "lead": (eta - t) if (eta is not None and t is not None) else None,
            "dir_incoming": _dir_of(*cu), "dir_base": _dir_of(*cd)}


def rel_facing(f: dict, direction: str | None) -> str | None:
    if not direction or not f:
        return None
    if direction == f.get("dir_incoming"):
        return "toward_incoming"
    if direction == f.get("dir_base"):
        return "toward_base"
    return "other"


def _ops_info() -> dict:
    con = C.db()
    out = {}
    for r in con.execute("SELECT name,position,profession_cn FROM op_chars WHERE kind='char'"):
        out.setdefault(r["name"], (r["position"], r["profession_cn"]))
    return out


def example_deploys(e: dict, opinfo: dict) -> list:
    g = geometry(e["stage"], e.get("variant") or "")
    if not g:
        return []
    out, seen = [], []
    for s in e.get("steps") or []:
        if s.get("type") != "deploy" or not s.get("tile") or not s.get("operator"):
            continue
        op = s["operator"]
        if op in seen:
            continue
        seen.append(op)
        t = (s.get("trigger") or {}).get("time") if isinstance(s.get("trigger"), dict) else None
        f = place_features(g, s["tile"], t)
        pos, cls = opinfo.get(op, (None, None))
        out.append({"stage": e["stage"], "op": op, "order": len(seen), "position": pos, "class": cls, "t": t,
                    "dir": s.get("direction") if s.get("facing_confirmed", True) is not False else None,
                    "rel": rel_facing(f, s.get("direction")) if s.get("facing_confirmed", True) is not False
                    else None, "w": e.get("weight", 1.0), "src": e.get("kind"),
                    "fw": e.get("weight", 1.0) * s.get("facing_weight", 1.0),
                    "name_guess": bool(s.get("name_guess")), **f})
    return out


def _wmedian(vals):
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def _wm(xs: list, key: str):
    """Weighted median of x[key] with weight x['w'] (user fights 1.0 … vod 0.4)."""
    pts = sorted((x[key], x.get("w", 1.0)) for x in xs if x.get(key) is not None)
    if not pts:
        return None
    half, acc = sum(w for _, w in pts) / 2, 0.0
    for v, w in pts:
        acc += w
        if acc >= half:
            return v
    return pts[-1][0]


def _wrate(xs: list, pred) -> float:
    tot = sum(x.get("w", 1.0) for x in xs) or 1.0
    return round(sum(x.get("w", 1.0) for x in xs if pred(x)) / tot, 2)


def learn(exclude_stages=(), manifest: dict | None = None) -> dict:
    import manifest as MF
    man = manifest or MF.load()
    excl = set(exclude_stages)
    opinfo = _ops_info()
    # user rows: only verified 0-leak fights the user played (user 2026-11-27, manifest.learnable)
    exs = [e for e in man["examples"] if MF.learnable(e) and e.get("steps") and e.get("stage") not in excl]
    # one example per stage+variant counts most: dedupe recorder copies of the same fight by (stage, ops, tiles)
    seen, uniq = set(), []
    for e in sorted(exs, key=lambda e: -e.get("weight", 0)):
        sig = (e["stage"], tuple((s.get("operator"), tuple(s.get("tile") or ())) for s in e["steps"]
                                 if s.get("type") == "deploy"))
        if sig in seen:
            continue
        seen.add(sig)
        uniq.append(e)
    deps = [d for e in uniq for d in example_deploys(e, opinfo)]
    n_ops = [{"v": len({s["operator"] for s in e["steps"] if s.get("type") == "deploy"}), "w": e.get("weight", 1.0),
              "own": e.get("kind") != "vod"} for e in uniq]
    # how many operators to field is the user's own habit (small squads); video players field ~10, so with
    # >= USER_MIN own fights the count comes from those only (same rule as the per-operator priors)
    n_src = "user"
    if sum(x["own"] for x in n_ops) >= USER_MIN:
        n_ops = [x for x in n_ops if x["own"]]
    else:
        n_src = "all"
    gaps = []
    for e in uniq:
        ts = [d["t"] for d in example_deploys(e, opinfo) if d.get("t") is not None]
        gaps += [{"v": b - a, "w": e.get("weight", 1.0)} for a, b in zip(ts, ts[1:]) if b >= a]
    first = [d for d in deps if d["order"] == 1]
    later = [d for d in deps if d["order"] > 1]
    per_op = defaultdict(list)
    for d in deps:
        if not d.get("name_guess"):        # a guessed name (squad availability) says nothing about that operator
            per_op[d["op"]].append(d)
    skill_ready = sum(1 for e in uniq for s in e["steps"] if C.is_player_cast(s) and
                      isinstance(s.get("trigger"), dict) and s["trigger"].get("ready"))
    skill_total = sum(1 for e in uniq for s in e["steps"] if C.is_player_cast(s))

    def dist(xs, key):
        c = Counter()
        for x in xs:
            if x.get(key) is not None:
                # facing counts with the facing weight (a no_marker+model "up" counts 0.7 of an observed arrow)
                c[x[key]] += x.get("fw", x.get("w", 1.0)) if key in ("dir", "rel") else x.get("w", 1.0)
        tot = sum(c.values()) or 1
        return {k: round(v / tot, 2) for k, v in c.most_common()}

    ops = {}
    for op, ds in per_op.items():
        # the user's own habit wins: with >= USER_MIN own deploys of this operator, ignore other players' (vod)
        own = [d for d in ds if d.get("src") != "vod"]
        if len(own) >= USER_MIN:
            ds = own
        mine = [d for d in per_op[op] if d.get("src") != "vod"]
        ops[op] = {"n": len(ds), "wn": round(sum(d.get("w", 1.0) for d in ds), 2),
                   "own_wn": round(sum(d.get("w", 1.0) for d in mine), 2),
                   "own_first_rate": _wrate(mine, lambda d: d["order"] == 1) if mine else 0.0,
                   "stages": len({d["stage"] for d in ds}),
                   "first_rate": _wrate(ds, lambda d: d["order"] == 1),
                   "facing_abs": dist(ds, "dir"), "facing_rel": dist(ds, "rel"),
                   "dist_path": _wm(ds, "dist_path"),
                   "to_base": _wm(ds, "to_base"),
                   "lead": _wm(ds, "lead"),
                   "position": ds[0]["position"]}
    return {
        "trained_on": {"examples": len(uniq), "stages": sorted({e["stage"] for e in uniq}),
                       "excluded_stages": sorted(excl)},
        "n_ops": {"median": _wm(n_ops, "v"), "dist": dict(Counter(x["v"] for x in n_ops).most_common()),
                  "source": n_src},
        "first": {"position": dist(first, "position"), "class": dist(first, "class"),
                  "on_path_rate": _wrate(first, lambda d: d.get("dist_path") == 0),
                  "dist_path": _wm(first, "dist_path"),
                  "to_base": _wm(first, "to_base"),
                  "on_choke_rate": _wrate(first, lambda d: bool(d.get("on_choke"))),
                  "lead": _wm(first, "lead"), "t": _wm(first, "t"),
                  "facing_rel": dist(first, "rel"), "facing_abs": dist(first, "dir")},
        "later": {"lead": _wm(later, "lead"),
                  "dist_path": _wm(later, "dist_path"),
                  "facing_rel": dist(later, "rel"), "facing_abs": dist(later, "dir"),
                  "gap_after_prev": _wm(gaps, "v")},
        "skills": {"ready_rate": round(skill_ready / max(1, skill_total), 2), "n": skill_total},
        "operators": dict(sorted(ops.items(), key=lambda kv: -kv[1]["n"])),
    }


def _lead_txt(v) -> str:
    if v is None:
        return "时间不详"
    return f"比该格首个敌人早约 {v:.0f}s 到位" if v >= 0 else f"该格首个敌人到达后约 {-v:.0f}s 才下（按需补位，不是一有费就下）"


_PRIOR_CACHE: dict = {}


def learn_cached(exclude_stages=()) -> dict:
    key = tuple(sorted(exclude_stages))
    if key not in _PRIOR_CACHE:
        _PRIOR_CACHE[key] = learn(key)
    return _PRIOR_CACHE[key]


def style_text(pr: dict, squad: list) -> list:
    """Short lines for the prompt: the habits that transfer between stages."""
    f, l, n = pr["first"], pr["later"], pr["n_ops"]
    L = [f"从 {pr['trained_on']['examples']} 场用户胜利（{len(pr['trained_on']['stages'])} 个关卡，不含本关）学到的习惯：",
         f"- 用的干员数：中位 {n['median']}（分布 {n['dist']}）——宁少勿多。",
         f"- 第一个部署：{f['position']}；{int(f['on_path_rate'] * 100)}% 直接放在敌人路线上，离路线中位 "
         f"{f['dist_path']} 格、沿路线离蓝门中位 {f['to_base']} 步，{int(f['on_choke_rate'] * 100)}% 在必经格；"
         f"时间中位 {f['t']}s，{_lead_txt(f['lead'])}；朝向（相对路线）{f['facing_rel']}，绝对 {f['facing_abs']}。",
         f"- 后续部署：上一个部署后中位 {l['gap_after_prev']}s 才下下一个，{_lead_txt(l['lead'])}（中位）；离路线中位 {l['dist_path']} 格；"
         f"朝向（相对）{l['facing_rel']}，绝对 {l['facing_abs']}。",
         f"- 技能：{int(pr['skills']['ready_rate'] * 100)}% 是“好了就开”(ready)。"]
    for op in squad:
        o = pr["operators"].get(op)
        if o and o["n"] >= 2:
            L.append(f"- {op}（{o['n']} 次 / {o['stages']} 关）：先手率 {o['first_rate']}，朝向 {o['facing_abs']}"
                     f"（相对 {o['facing_rel']}），离路线中位 {o['dist_path']} 格，离蓝门 {o['to_base']} 步，"
                     f"{_lead_txt(o['lead'])}。")
    return L


# ------------------------------------------------------------------------------------------------ learned baseline
def _resolve_facing(op_prior: dict | None, group: dict, f: dict) -> str:
    """Pick the facing from the operator's prior (absolute 'up' habit or relative), else the group's."""
    for pri in ([op_prior] if op_prior else []) + [group]:
        abs_d, rel_d = pri.get("facing_abs") or {}, pri.get("facing_rel") or {}
        a = max(abs_d.items(), key=lambda kv: kv[1]) if abs_d else (None, 0)
        r = max(rel_d.items(), key=lambda kv: kv[1]) if rel_d else (None, 0)
        if r[0] and r[1] >= a[1]:
            d = f.get("dir_incoming") if r[0] == "toward_incoming" else f.get("dir_base") \
                if r[0] == "toward_base" else None
            if d:
                return d
        if a[0]:
            return a[0]
    return f.get("dir_incoming") or "up"


def learned_plan(pack: dict, pr: dict) -> dict:
    """No-LLM baseline from the priors: pick ops by how often the user used them, place each on the deployable tile
    whose route features are closest to the user's medians, face as the user does, deploy `lead` s before the
    first enemy reaches that tile (but not before the cost allows)."""
    import plan as P
    g = {"H": pack["map"]["height"], "W": pack["map"]["width"], "routes": pack["routes"]["routes"],
         "chokes": [tuple(c["tile"]) for c in pack["routes"]["chokes"]],
         "blue": [tuple(b) for b in pack["map"]["blue_bases"]]}
    ops = [o for o in pack.get("operators") or [] if not o.get("unknown") and not o.get("temporary")]
    po = pr["operators"]
    # rank by the user's own use first (own_wn, own_first_rate: their fights only), then by weighted use over all
    # data (wn: a video deploy 0.4 or less). Video players field some operators so often that even weighted they
    # pushed out one the user relies on (铁腕迷思 2026-11-16: 81 video deploys of 赤刃明霄陈 over 机械师), so
    # video data only orders operators the user has not fielded, or breaks ties.
    def _p(o, k):
        p = po.get(o["name"], {})
        return p.get(k, p.get("n", 0) if k == "wn" else 0)
    ops.sort(key=lambda o: (-(_p(o, "own_first_rate") * _p(o, "own_wn")), -_p(o, "own_wn"),
                            -(_p(o, "first_rate") * _p(o, "wn")), -_p(o, "wn"), -(o.get("rarity") or 0)))
    n = int(round(pr["n_ops"]["median"] or 2))
    if pack["stage"].get("is_duel"):
        n = 1
    dep = pack["map"]["deployable"]
    tiles = [("MELEE", t) for t in dep.get("ground", [])] + [("RANGED", t) for t in dep.get("high", [])] + \
            [("ANY", t) for t in dep.get("any", [])]
    b = pack["battle"]
    rate = b.get("cost_per_second") or 1.0
    used, steps, skills, spent, t_prev = set(), [], {}, 0.0, 0.0
    for k, o in enumerate(ops[:n]):
        tgt = pr["first"] if k == 0 else pr["later"]
        op_p = po.get(o["name"])
        want_path = (op_p or {}).get("dist_path", tgt.get("dist_path")) or 0
        want_base = (op_p or {}).get("to_base", pr["first"].get("to_base")) or 3
        best = None
        for kind, t in tiles:
            if tuple(t) in used or not P.fits(o.get("position"), kind):
                continue
            f = place_features(g, t)
            if not f:
                continue
            cost = abs(f["dist_path"] - want_path) * 2 + abs(f["to_base"] - want_base) * 0.5 - \
                f["route_share"] * 3 - (1 if f["on_choke"] and k == 0 else 0)
            if best is None or cost < best[0]:
                best = (cost, t, f)
        if best is None:
            continue
        _, t, f = best
        used.add(tuple(t))
        afford = (o.get("cost", 10) + spent - b["initial_cost"]) / rate
        if k == 0:
            # the user's first deploy goes down as soon as it is affordable (back-test: median error ≈ −3 s)
            when = max(afford, 0.0) + 1.0
        else:
            gap = pr["later"].get("gap_after_prev") or 20.0
            when = max(afford, t_prev + gap)
        spent += o.get("cost", 10)
        t_prev = when
        d = _resolve_facing(op_p, tgt, f)
        steps.append({"type": "deploy", "operator": o["name"], "tile": list(t), "direction": d,
                      "trigger": {"time": round(when, 1)}, "covers": [f["route"]],
                      "why": f"learned: route {f['route']} dist {f['dist_path']} base {f['to_base']}"})
        want, _ = P.expected_skill(o)
        usable = [x["slot"] for x in o.get("skills") or [] if x.get("usable")]
        skills[o["name"]] = want if want in usable else (2 if 2 in usable else (usable[-1] if usable else 1))
        steps.append({"type": "skill", "operator": o["name"], "tile": list(t), "trigger": {"ready": True}})
    return P.normalize({"stage": pack["stage"]["name"], "variant": pack["stage"].get("variant"), "skills": skills,
                        "steps": steps, "rationale": "learned-priors baseline (no LLM)"}, pack)


# ------------------------------------------------------------------------------------------------ retrieval
def stage_vector(g: dict) -> dict:
    rs = g["routes"]
    main = rs[0] if rs else {}
    tot = sum(r["count"] for r in rs) or 1e-6
    return {"n_routes": len(rs), "W": g["W"], "H": g["H"], "main_len": len(main.get("path") or []),
            "main_share": (main.get("count") or 0) / tot,
            "first_arrival": min(((r["first_arrival_base"] or 999) for r in rs), default=999),
            "fly": any(r["motion"] == "FLY" for r in rs), "elite": any(r.get("has_elite") for r in rs),
            "boss": any(r.get("has_boss") for r in rs), "n_spawns": len({tuple(r["from"]) for r in rs})}


def stage_similarity(a: dict, b: dict) -> float:
    """0..1 from map shape and route structure (not the stage name)."""
    def close(x, y, scale):
        return max(0.0, 1.0 - abs(x - y) / scale)
    s = (close(a["n_spawns"], b["n_spawns"], 3) + close(a["main_len"], b["main_len"], 20)
         + close(a["main_share"], b["main_share"], 1)
         + close(min(a["first_arrival"], 200), min(b["first_arrival"], 200), 80)
         + close(a["W"] * a["H"], b["W"] * b["H"], 60)
         + (a["fly"] == b["fly"]) + (a["elite"] == b["elite"]) + (a["boss"] == b["boss"]))
    return round(s / 8, 3)

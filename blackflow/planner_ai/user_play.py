"""planner_ai/user_play.py - the user's own play, per stage, from their recorded fights (offline, read-only).

    python user_play.py      # writes knowledge/用户每关打法_汇总.md and planner_ai/user_play_summary.json

User 2026-11-14: （手动操作偏好）; 2026-11-27: （手动操作偏好）.  Sources: only
train_manifest.json user rows that manifest.learnable() accepts = fights the user played by hand with TRUSTED
evidence of 0 leaks (zero_leak.py / zero_leak_evidence.json; an unchanged life / HUD, 「完美的战术」 or the recorder's
life-derived leaks=0 are not evidence).  Leaked / unknown / only-passed / empty / script-replayed fights are listed
by reason only and never learned from; their files stay untouched.  The user's words come only from those samples'
own battle_plans md (「用户原话」/「用户口述」 lines) and user_confirmed "by" fields.
The JSON also lists the sample files (zero_leak_samples) — the pilot's hand-off briefing shows only those.

Per stage: newest fight first — squad / skills / collectibles, every deploy (tile row,col; facing with
confirmed / pending; cost-clock time), skills, retreats, deaths, which enemy routes each deploy covers
(routes.py), outcome (kills, leaks, life), and what differed between attempts and versions.
Top: habits across stages, each with the counts behind it (only what the recordings show).
"""
from __future__ import annotations

import glob
import os
import re
import statistics
import sys
from collections import Counter, defaultdict

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as C        # noqa: E402

OUT_MD = os.path.join(C.KNOWLEDGE, "用户每关打法_汇总.md")
OUT_JSON = os.path.join(C.HERE, "user_play_summary.json")
USER_KINDS = ("user_confirmed", "recorder", "recording", "user_report")
NOTE_SKIP = ("用户填", "用户自己打时不能执行", "用户站位", "交给用户", "用户确认后补")


def _stamp(e: dict) -> str:
    m = re.search(r"(\d{8}(?:-\d{4,6})?)", e.get("id", "") + " " + str(e.get("recording") or ""))
    return m.group(1) if m else ""


def _fmt_t(t) -> str:
    if t is None:
        return "?"
    t = float(t)
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _ctx(e: dict):
    if e.get("context_inline"):
        return e["context_inline"]
    if e.get("context"):
        try:
            return C.load_json(os.path.join(C.BLACKFLOW, e["context"]))
        except (OSError, ValueError):
            return None
    return None


def user_notes(stage: str, allowed_md=None, uc_ok: bool = True) -> list:
    """The user's words about this stage's fights.  allowed_md: md basenames of the learning samples (None = all);
    uc_ok: the user_confirmed plan of the stage is a learning sample."""
    out = []
    for f in sorted(glob.glob(os.path.join(C.PLANS_DIR, f"{stage}*.md"))):
        if allowed_md is not None and os.path.basename(f) not in allowed_md:
            continue
        try:
            with open(f, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            continue
        for ln in lines:
            t = ln.strip().lstrip("-# ").strip()
            if ("用户原话" in t or "用户口述" in t or ("用户" in t and "「" in t)) and \
                    not any(w in t for w in NOTE_SKIP):
                out.append((os.path.basename(f), t[:220]))
    try:
        uc = C.load_json(os.path.join(C.UC_DIR, f"{stage}.json")) if uc_ok else {}
        if uc.get("by"):
            out.append(("user_confirmed", str(uc["by"])[:300]))
    except (OSError, ValueError):
        pass
    seen, uniq = set(), []
    for src, t in out:
        if t not in seen:
            seen.add(t)
            uniq.append((src, t))
    return uniq[:8]


_PACKS: dict = {}


def _pack(stage: str, variant: str, squad: list):
    import stage_pack as SP
    v = variant if variant in ("normal", "emergency") else ""
    squad = [n for n in squad if n]
    key = (stage, v, tuple(sorted(squad)))
    if key not in _PACKS:
        try:
            _PACKS[key] = SP.build_pack(stage, v, squad=[{"name": n} for n in squad], relics=[], utopia=None,
                                        examples=False)
        except SystemExit:
            _PACKS[key] = None
    return _PACKS[key]


def deploy_routes(pack: dict, step: dict) -> list:
    """Route ids a deploy touches: blocks a path tile (melee) or has a path tile in range."""
    import routes as RT
    if not pack or not step.get("tile"):
        return []
    H = pack["map"]["height"]
    ops = {o["name"]: o for o in pack["operators"]}
    o = ops.get(step["operator"]) or {}
    rng = set()
    if step.get("direction") in C.DIRS and step.get("facing_confirmed") is not False:
        rng = RT.range_tiles(step["tile"], o.get("range_offsets_facing_right"), step["direction"], H)
    t = tuple(step["tile"])
    out = []
    for r in pack["routes"]["routes"]:
        path = {tuple(p) for p in r["path"]}
        if (t in path and o.get("position") == "MELEE") or (rng & path):
            out.append(f"{r['id']}({r['count']:.0f}敌)")
    if len(out) > 4:
        out = out[:3] + [f"…共 {len(out)} 条路线"]
    return out


def guide_position(step, pack):
    tile = step.get("tile")
    if not isinstance(tile, (list, tuple)) or len(tile) != 2 or not all(type(n) is int for n in tile):
        return "位置待核"
    height = ((pack or {}).get("map") or {}).get("height")
    if not isinstance(height, int):
        return f"录像行{tile[0]}列{tile[1]}（从下数）"
    x, y = C.tile_to_maa(*tile, height)
    return f"[{x},{y}]"


def fight_block(e: dict) -> dict:
    ctx = _ctx(e) or {}
    form = C.drop_tail_ghosts(ctx.get("formation") or [])
    steps = e.get("steps") or []
    squad = [f["name"] for f in form if f.get("name")] or list(dict.fromkeys(
        s.get("operator") for s in steps if s.get("type") == "deploy" and s.get("operator")))
    pack = _pack(e["stage"], e.get("variant") or "", [n for n in squad if n])
    o = e.get("outcome") or ctx.get("outcome") or {}
    lines = []
    for s in steps:
        tr = s.get("trigger") if isinstance(s.get("trigger"), dict) else {}
        when = "就绪即开" if tr.get("ready") else _fmt_t(tr.get("time"))
        if s.get("time_approx") and tr.get("time") is not None:
            when = "≈" + when
        if s.get("type") in ("deploy", "summon"):
            fc = "" if s.get("facing_confirmed", True) is not False else "（朝向待确认）"
            rts = deploy_routes(pack, s)
            kind = "部署"
            if s.get("type") == "summon":
                kind = "放关卡装置" if s.get("stage_device") else f"放召唤物（{s.get('owner') or '?'}的）"
            lines.append(f"{when} {kind} {s.get('operator')} {guide_position(s, pack)} "
                         f"朝{C.DIR_CN.get(s.get('direction'), '?')}{fc}"
                         + (f" → 覆盖 {', '.join(rts)}" if rts else ""))
        elif s.get("type") == "skill":
            note = {"touch": "（触摸已核对）", "confirmed": "（手动开技已确认）", "visual": "（就绪标记消失，按键待核）",
                    "auto": "（自动触发）", "passive": "（被动技能）"}.get(s.get("cast_evidence"), "")
            slot = f" S{s['skill']}" if s.get("skill") else ""
            lines.append(f"{when} 技能 {s.get('operator')}{slot}{note}")
        elif s.get("type") in ("retreat", "clear_tile"):
            lines.append(f"{when} {'离场（撤退或阵亡，待用户确认）' if s.get('cause_unconfirmed') else '撤退'} "
                         f"{s.get('operator')} {guide_position(s, pack)}")
    for d in e.get("deaths") or []:
        lines.append(f"{_fmt_t(d.get('t'))} 阵亡 {d.get('operator')}（{d.get('by', '')}）")
    us = e.get("unknown_summons") or []
    if us:
        where = "；".join((f"格 {u['tile_raw']}（行列未确认）" if u.get("tile_raw") else
                          f"屏幕 {u['screen_xy'][0]},{u['screen_xy'][1]}" if u.get("screen_xy") else "?")
                         + f" 朝{C.DIR_CN.get(u.get('direction'), '?')}" for u in us)
        lines.append(f"另有 {len(us)} 次召唤物部署（多半是{us[0].get('owner_guess') or '?'}的召唤物），"
                     f"格子没识别到、时间不详：{where}")
    life = ""
    if o.get("life_start") is not None or o.get("life_end") is not None:
        life = f"生命 {o.get('life_start')}→{o.get('life_end')}"
    return {"id": e["id"], "kind": e["kind"], "stamp": _stamp(e), "variant": e.get("variant"),
            "features": ctx.get("features"),
            "outcome": "win" if e.get("inferred_win") else (o.get("outcome") or o.get("result")),
            "inferred": e.get("why") if e.get("inferred_win") else None, "negative": bool(e.get("negative")),
            "kills": f"{o.get('kills')}/{o.get('total')}" if o.get("kills") is not None else None,
            "leaks": o.get("leaks"), "life": life,
            "squad": [f"{f['name']}" + (lambda tag: f"({tag})" if tag else "")(
                " ".join(x for x in ((f"精{f['elite']}" if f.get("elite") is not None else ""),
                                     (f"S{f['skill']}" if f.get("skill") else "")) if x))
                      for f in form if f.get("name")] or squad,
            "collectibles": ctx.get("collectibles"), "utopia": (ctx.get("utopia") or {}).get("name")
            if isinstance(ctx.get("utopia"), dict) else None,
            "deployed": list(dict.fromkeys(s.get("operator") for s in steps
                                           if s.get("type") == "deploy" and s.get("operator"))),
            "first": next((s for s in steps if s.get("type") == "deploy"), None),
            "lines": lines, "included": e.get("included"), "why": e.get("why"),
            "source": e.get("source"), "recording": e.get("recording")}


def _tokens() -> set:
    return {r["name"] for r in C.db().execute("SELECT name FROM op_chars WHERE kind!='char'")}


def dedupe(fights: list) -> list:
    """One row per real fight: the same recording can be a user_confirmed plan, a recorder plan and its _2/_3
    re-merges.  Keep user_confirmed > recorder (latest id) > recording; rows without a recording dedupe on
    (stage, deploy signature)."""
    rank = {"user_confirmed": 0, "recorder": 1, "recording": 2, "user_report": 3}
    def priority(f):
        revision = re.search(r"_(\d+)$", f["id"]) if f["kind"] == "recorder" else None
        stamp = int(re.sub(r"\D", "", f["stamp"] or "0") or 0)
        return rank[f["kind"]], -stamp, -int(revision.group(1) if revision else 1)

    best = {}
    for f in fights:
        sig = [(s.get("operator"), tuple(s.get("tile") or ())) for s in f["_steps"] if s.get("type") == "deploy"]
        key = f.get("recording") or (f["stage"], tuple(sig)) if f["kind"] != "user_report" else f["id"]
        cur = best.get(key)
        if cur is None or priority(f) < priority(cur):
            if cur is not None and f["kind"] == "user_confirmed" and not f.get("recording"):
                f["recording"] = cur.get("recording")
            best[key] = f
    # a user_confirmed plan without a recording: drop recorder rows of the same stage with the same deploys
    out = list(best.values())
    ucs = [(f["stage"], tuple((s.get("operator"), tuple(s.get("tile") or ())) for s in f["_steps"]
                              if s.get("type") == "deploy")) for f in out if f["kind"] == "user_confirmed"]
    return [f for f in out if f["kind"] == "user_confirmed" or
            (f["stage"], tuple((s.get("operator"), tuple(s.get("tile") or ())) for s in f["_steps"]
                               if s.get("type") == "deploy")) not in ucs]


def habits(fights: list) -> list:
    """Cross-stage habits, each with its counts; only wins with steps."""
    wins = [f for f in fights if f["outcome"] == "win" and f["deployed"]]
    if not wins:
        return []
    n = len(wins)
    stages = {f["stage"] for f in wins}
    L = [f"依据：{n} 场用户胜利（有部署记录），{len(stages)} 个关卡。"]
    nops = [len(f["deployed"]) for f in wins]
    L.append(f"- 一场用几个干员：中位 {statistics.median(nops)}（分布 {dict(sorted(Counter(nops).items()))}）。")
    firsts = Counter(f["deployed"][0] for f in wins)
    top = ", ".join(f"{k} {v}/{n}" for k, v in firsts.most_common(4))
    L.append(f"- 第一个部署的干员：{top}。")
    in_form = defaultdict(int)
    used = defaultdict(int)
    order = defaultdict(list)
    times = defaultdict(list)
    tokens = _tokens()
    for f in wins:
        names = {s.split("(")[0] for s in f["squad"]} | set(f["deployed"])
        for nm in names - tokens:
            in_form[nm] += 1
        for i, op in enumerate([o for o in f["deployed"] if o not in tokens]):
            used[op] += 1
            order[op].append(i + 1)
        for s in f["_steps"]:
            if s.get("type") == "deploy" and isinstance(s.get("trigger"), dict) and s["trigger"].get("time") is not None:
                times[s["operator"]].append(float(s["trigger"]["time"]))
    for op in sorted(used, key=lambda k: -used[k])[:8]:
        rate = f"{used[op]}/{in_form[op]} 场在编队里时用了" if in_form.get(op) else f"用了 {used[op]} 场"
        L.append(f"- {op}：{rate}；部署顺序中位第 {statistics.median(order[op]):g} 个；"
                 f"部署时间中位 {_fmt_t(statistics.median(times[op])) if times[op] else '?'}。")
    for op in sorted(in_form, key=lambda k: -in_form[k]):
        if in_form[op] >= 3 and used.get(op, 0) / in_form[op] <= 0.4:
            L.append(f"- 很少上场：{op}（在编队 {in_form[op]} 场，只用了 {used.get(op, 0)} 场）。")
    main = 0
    for f in wins:
        rt = (f["_first_routes"] or [""])[0]
        if rt.startswith("R1("):
            main += 1
    L.append(f"- 第一个部署覆盖人数最多的那条路线（R1）：{main}/{n} 场。")
    ready = sum(1 for f in wins for s in f["_steps"] if C.is_player_cast(s) and
                isinstance(s.get("trigger"), dict) and s["trigger"].get("ready"))
    sk = sum(1 for f in wins for s in f["_steps"] if C.is_player_cast(s))
    visual = sum(s.get("cast_evidence") == "visual" for f in wins for s in f["_steps"])
    L.append(f"- 手动开技记录 {sk} 次，其中 {ready} 次记为「好了就开」。另有 {visual} 次只观测到就绪标记消失。")
    return L


def _md_of(e: dict):
    src = str(e.get("source") or "")
    return os.path.basename(src)[:-5] + ".md" if src.startswith("battle_plans/") and src.endswith(".json") else None


def select(man: dict) -> tuple[list, list]:
    """-> (learning samples, excluded user rows).  An older manifest without zero_leak verdicts is judged here
    (in memory, read-only)."""
    import manifest as MF
    exs = man["examples"]
    if any(e.get("kind") in USER_KINDS and "zero_leak" not in e for e in exs):
        MF.annotate_zero_leak(exs)
    users = [e for e in exs if e.get("kind") in USER_KINDS
             and not str(e.get("why", "")).startswith("latest-merge copy")]
    rows = [e for e in users if MF.learnable(e) and e.get("played_by") == "user" and not e.get("no_battle")]
    keep = {id(e) for e in rows}
    return rows, [e for e in users if id(e) not in keep]


BUCKET_CN = {"leaked": "漏怪>0", "life_only": "只有生命没降", "unknown_leaks": "漏怪未知", "script": "脚本 / 代打",
             "empty": "空或中断录像", "no_recording": "没有录像", "not_win": "没确认胜利", "inferred": "推断胜利",
             "partial_kills": "仅通过", "manual_unproven": "不能证明本人手动", "other": "其他"}


def excluded_lines(excl: list) -> tuple[list, dict]:
    import zero_leak as ZL
    counts = Counter(ZL.bucket(e.get("zero_leak") or {}) for e in excl)
    L = [f"共 {len(excl)} 条用户记录没作样本（原始录像 / 计划文件都保留，只是不学）："
         + "，".join(f"{BUCKET_CN.get(k, k)} {v}" for k, v in counts.most_common()) + "。", ""]
    for e in sorted(excl, key=lambda e: (str(e.get("stage")), e["id"])):
        v = e.get("zero_leak") or {}
        L.append(f"- {e.get('stage') or '?'} `{e['id']}`：{v.get('reason') or e.get('why')}")
    return L, dict(counts)


def build() -> tuple[str, dict]:
    import manifest as MF
    import zero_leak as ZL
    man = MF.load()
    rows, excl = select(man)
    by_stage = defaultdict(list)
    for e in rows:
        if not e.get("stage"):
            continue
        fb = fight_block(e)
        fb["stage"] = e["stage"]
        fb["_steps"] = e.get("steps") or []
        fb["_evidence"] = (e.get("zero_leak") or {}).get("evidence")
        first = fb["first"]
        fb["_first_routes"] = deploy_routes(_pack(e["stage"], e.get("variant") or "", fb["deployed"]), first) \
            if first else []
        by_stage[e["stage"]].append(fb)
    for st in list(by_stage):
        by_stage[st] = dedupe(by_stage[st])
    allf = [f for fs in by_stage.values() for f in fs]
    L = ["# 用户每关打法汇总（自动生成）", "",
         "由 `planner_ai/user_play.py` 生成。只收用户本人手动、并且有可信证据 0 漏怪的场次（用户原话，见 "
         "`planner_ai/zero_leak_evidence.json`）；生命 / HUD 没降、「完美的战术」、录像器按生命算的漏 0 都不算证据"
         "（护盾先扣、有的敌人漏了不扣生命、局内可能回血）。漏怪、未知、仅通过、缺数据、空录像、脚本回放都不学，"
         "只在文末按原因列出。不含 Claude 重放、VOD、丢弃的录像。"
         "方括号内是从左上数的 [列,行]。≈ 表示估时。朝向待确认时，只统计近战所在格的阻挡。"
         "重新生成：`python -B planner_ai/user_play.py`。", "", "## 跨关卡习惯（只列录像能证明的）", ""]
    L += habits(allf) or ["（还没有可学习的 0 漏场次）"]
    L += ["", "## 各关卡", ""]
    if not by_stage:
        L += ["（没有可学习的场次）", ""]
    summary = {}
    for stage in sorted(by_stage, key=lambda s: max((f["stamp"] for f in by_stage[s]), default=""), reverse=True):
        fs = sorted(by_stage[stage], key=lambda f: (f["kind"] != "user_confirmed", f["stamp"]), reverse=False)
        fs = [f for f in fs if f["kind"] == "user_confirmed"] + \
            sorted([f for f in fs if f["kind"] != "user_confirmed"], key=lambda f: f["stamp"], reverse=True)
        wins = [f for f in fs if f["outcome"] == "win" and f["deployed"]]
        L.append(f"### {stage}（{len(wins)} 场有记录的胜利，共 {len(fs)} 条）")
        vers = Counter(f"{f['variant'] or '?'}" + (f" + {'/'.join(x.get('kind') for x in f['features'])}"
                                                    if f.get("features") else "") for f in fs)
        L.append("版本：" + "，".join(f"{k} ×{v}" for k, v in vers.items()))
        if len({tuple(f['deployed']) for f in wins}) > 1:
            L.append("几次胜利用的人不一样：" + "；".join(f"{f['stamp'] or f['kind']}: {'+'.join(f['deployed'])}"
                                              for f in wins[:5]))
        mds = {m for m in (_md_of(f) for f in fs) if m}
        uc_ok = any(f["kind"] == "user_confirmed" for f in fs)
        for src, note in user_notes(stage, mds, uc_ok):
            L.append(f"- 用户说（{src}）：{note}")
        for f in fs[:8]:
            head = (f"- **{f['stamp'] or f['kind']}** {f['kind']}，{f['variant'] or ''}，结果 {f['outcome']}"
                    + (f" {f['kills']}" if f['kills'] else "") + (f"，漏 {f['leaks']}" if f['leaks'] else "")
                    + (f"，{f['life']}" if f['life'] else ""))
            if f.get("inferred"):
                why_cn = "敌人全部击杀" if "enemies killed" in f["inferred"] else "之后这局还在继续"
                head += f"（没有结算页，按「{why_cn}」判为胜利）"
            if f.get("negative"):
                head += "（**负例 / 教训**：这场没赢或很可能没赢，只当反面参考）"
            elif not f["included"]:
                head += f"（不作摆放样本：{f['why']}）"
            L.append(head)
            L.append(f"  - 编队：{', '.join(f['squad'])}" + (f"；藏品：{', '.join(f['collectibles'])}"
                                                           if f.get("collectibles") else "")
                     + (f"；实托邦：{f['utopia']}" if f.get("utopia") else ""))
            for ln in f["lines"]:
                L.append(f"  - {ln}")
        lost = [f for f in fs if (f["leaks"] or 0) > 0]
        if lost:
            L.append("- 掉过血：" + "；".join(f"{f['stamp']} 漏 {f['leaks']}（{f['life']}）" for f in lost))
        L.append("")
        best = wins[0] if wins else None
        summary[stage] = {
            "fights": len(fs), "wins_with_steps": len(wins), "zero_leak_verified": bool(fs),
            "latest_win": None if not best else {
                "id": best["id"], "stamp": best["stamp"], "squad": best["squad"], "lines": best["lines"][:8],
                "leaks": 0, "variant": best["variant"], "source": best.get("source"),
                "zero_leak_verified": True, "evidence": best.get("_evidence")},
            "notes": [n for _, n in user_notes(stage, mds, uc_ok)][:4]}
    ex_lines, ex_counts = excluded_lines(excl)
    L += ["## 没作样本的对战（只列原因，不学）", ""] + ex_lines
    samples = {"rule": ZL.RULE,
               "plans": sorted({os.path.basename(e["source"]) for e in rows
                                if e.get("kind") == "recorder" and e.get("source")}),
               "recordings": sorted({os.path.basename(e["recording"]) for e in rows if e.get("recording")}),
               "uc": sorted({os.path.basename(e["source"]) for e in rows
                             if e.get("kind") == "user_confirmed" and e.get("source")})}
    return "\n".join(L) + "\n", {"format": "planner_ai-user-play/2", "rule": ZL.RULE, "habits": habits(allf),
                                  "stages": summary, "zero_leak_samples": samples,
                                  "excluded": {"total": len(excl), "by_reason": ex_counts}}


def main():
    md, js = build()
    os.makedirs(os.path.dirname(OUT_MD), exist_ok=True)
    with open(OUT_MD, "w", encoding="utf-8") as f:
        f.write(md)
    C.dump_json(OUT_JSON, js)
    n = sum(len(v) for k, v in js["zero_leak_samples"].items() if k != "rule")
    print(f"wrote {OUT_MD} ({len(js['stages'])} stages, {n} sample files, "
          f"{js['excluded']['total']} user rows excluded) and {OUT_JSON}")


if __name__ == "__main__":
    main()

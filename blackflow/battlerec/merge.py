"""Write a won battle plan into the stage's MAA autopilot (the "script battle strategy") — user rule 11-10:
（手动操作偏好）.

merge_plan(plan) does, in order (nothing is written unless every check before it passed):
  1. gate: planner.confirmed_win(plan) (result page 成功通过 for this stage, a non-failure run summary, or the
     user's --confirm-win), the stage has an ro6 tile file, every recorded deploy tile is deployable and fits
  2. both copies (blackflow/autopilot and maa-cli config) must exist and be byte-identical, or both be absent
     (else stop, unless --force-diverged)
  3. new deploy_plan: the user's placements first (deploy order, location, direction, the operator's group +
     the old groups of that tile), then the old entries on other tiles as fallbacks; retreat_plan from real
     retreats; replacement_home / blacklist kept (blacklist minus tiles the user used); plan_source_Doc
  4. validate_autopilot.py (timeout 120 s) on a temp copy; any ERROR -> abort, nothing written
  5. under an inter-process lock: backup the old file -> autopilot/backup/<stage>.<YYYYMMDD-HHMMSS>[_n].json
     (+ .config.json if it differed); the backup must hash like its source, else stop
  6. write both destinations (temp file + os.replace each), validate the installed file again, check both hash
     like the new text; ANY failure or exception -> restore each file from its backup (hash re-checked) or
     remove a file that did not exist before, and report
"""
import datetime as _dt
import hashlib
import json
import os
import pprint
import re
import shutil
import subprocess
import sys
import tempfile

import gamedata as gd
import planner
from facing import TRUSTED
from locks import FileLock, LockBusy

CONFIG_DIR = os.path.expanduser("~/maa-cli/config/resource/roguelike/BlackFlow/autopilot")
VALIDATOR = planner.AUTOPILOT_DIR + "/validate_autopilot.py"
MERGE_LOCK = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".merge.lock")


def sha(p):
    with open(p, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def dumps(doc):
    return json.dumps(doc, ensure_ascii=False, indent=4) + "\n"          # same as gen.py


def run_validator(path, roster, validator=VALIDATOR, timeout=120):
    cmd = [sys.executable, "-I", "-X", "utf8", validator, path, "--map"]
    if roster:
        cmd += ["--roster", ",".join(roster)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError) as ex:
        return {"ok": False, "errors": -1, "output": "validator did not run: %s" % ex,
                "error_lines": ["ERROR validator did not run: %s" % type(ex).__name__]}
    out = p.stdout + p.stderr
    m = re.search(r"TOTAL errors: (\d+)", out)
    n = int(m.group(1)) if m else -1
    return {"ok": p.returncode == 0 and n == 0, "errors": n, "output": out,
            "error_lines": [ln.strip() for ln in out.splitlines() if ln.strip().startswith("ERROR")]}


def simulate_picks(doc, roster, smap):
    """MAA-like: each entry takes the first roster operator (group order) that fits the tile and is not used yet."""
    by, _ = gd.battle_data()
    G = gd.groups()[0]
    used, picks = set(), []
    for p in doc.get("deploy_plan", []):
        kind = gd.tile_kind(gd.tile_at(smap, p["location"]))
        pick = None
        for g in p.get("groups", []):
            for o in G.get(g, []):
                if o in roster and o not in used and gd.fits((by.get(o) or {}).get("position"), kind):
                    pick = o
                    break
            if pick:
                break
        if pick:
            used.add(pick)
        picks.append(pick)
    return picks


def build_doc(plan, old, smap):
    """-> (new autopilot dict, part-A info list, warnings)"""
    stage = plan["stage_name"]
    roster = [s["name"] for s in plan["squad"]]
    warns, part_a, used_ops, seen, held = [], [], [], set(), []
    for a in plan["actions"]:
        if a["type"] != "deploy" or a.get("summon") or not a.get("maa"):
            continue
        loc = list(a["maa"])
        op = a.get("operator")
        kind = gd.tile_kind(gd.tile_at(smap, loc))
        if kind is None:
            warns.append("#%d %s %s: tile not deployable, skipped" % (a["seq"], op, loc))
            continue
        if (op, tuple(loc)) in seen or (op is None and any(tuple(loc) == s[1] for s in seen)):
            continue                                            # redeploy to the same tile
        od = planner.old_entry_at(old, loc)
        groups = []
        best = None
        if op:
            ranked = gd.groups_for(op, kind, roster=roster, used=used_ops)
            if ranked:
                best = ranked[0]
                groups.append(best[0])
                if best[3]:
                    warns.append("#%d %s: group %s lists %s before her/him; MAA may pick them instead"
                                 % (a["seq"], op, best[0], ",".join(best[3])))
            else:
                warns.append("#%d %s: no MAA group contains this operator; the entry uses role groups only"
                             % (a["seq"], op))
        role = a.get("role") or ((gd.op_info(op) or {}).get("class") if op else None)
        more = list(od["groups"]) if od else gd.role_fallback(role, kind, op)
        for g in more:
            if g not in groups and g in gd.groups()[0] and gd.group_fits(g, kind):
                groups.append(g)
        if not groups:
            warns.append("#%d %s %s: no usable group, skipped" % (a["seq"], op, loc))
            continue
        dsrc = a.get("direction_source")
        if dsrc in TRUSTED and a.get("direction") in gd.DIRS:
            d = a["direction"]
        else:
            # v2: a direction nobody saw is never written as fact: this tile keeps its old entry (if any) and the
            # plan asks the user (`merge --dirs "n=上"`)
            held.append(a)
            warns.append("#%d %s %s: 朝向未确认 (%s), %s; 确认后 `recorder.py merge <plan.json> --dirs \"%d=上|下|左|右\"`"
                         % (a["seq"], op or "?", loc, a.get("direction_detail") or dsrc,
                            "保留这一格的旧条目" if od else "这一格不写", a["seq"]))
            continue
        entry = {"groups": groups, "location": loc, "direction": d}
        part_a.append({"entry": entry, "operator": op, "seq": a["seq"], "direction_source": dsrc,
                       "best_group": best[0] if best else None})
        seen.add((op, tuple(loc)))
        if op:
            used_ops.append(op)
    locs_a = {tuple(p["entry"]["location"]) for p in part_a}
    part_b = [e for e in (old or {}).get("deploy_plan", []) if tuple(e.get("location", [])) not in locs_a]
    retreats = []
    for a in plan["actions"]:
        if a["type"] == "retreat" and a.get("cause") == "retreat" and a.get("maa"):
            w = (a.get("window") or {}).get("kills") or [None, None]
            k0 = w[0] if w[0] is not None else (a.get("trigger") or {}).get("kills")
            k1 = w[1] if w[1] is not None else k0
            if k0 is None:
                continue
            retreats.append({"location": list(a["maa"]), "condition": [k0, (k1 or k0) + 2]})
    old_r = [r for r in (old or {}).get("retreat_plan", []) if all(r["location"] != n["location"] for n in retreats)]
    used_tiles = [list(p["entry"]["location"]) for p in part_a]
    rh = (old or {}).get("replacement_home")
    if not rh:
        first_melee = next((p for p in part_a if gd.tile_kind(gd.tile_at(smap, p["entry"]["location"])) == "MELEE"), None)
        rh = [{"location": first_melee["entry"]["location"], "direction": first_melee["entry"]["direction"]}] \
            if first_melee else []
    bl = [l for l in (old or {}).get("blacklist_location", []) if list(l) not in used_tiles]
    rec = plan["recording"]
    dirs = ",".join("%s=%s" % (p["operator"] or "?", p["direction_source"]) for p in part_a)
    doc = {"stage_name": stage,
           "plan_source_Doc": "recorded win %s %s 难度%s; 前%d条=用户实战站位(按部署顺序), 之后是旧脚本后备; "
                              "battle_plans/%s.json; 朝向来源 %s%s" % (
                                  (rec.get("recorded_at") or "")[:16].replace("T", " "),
                                  plan.get("stage_id") or plan.get("stage_id_guess") or "?",
                                  (plan.get("run") or {}).get("difficulty") or "?", len(part_a), stage, dirs,
                                  "; 普通/紧急共用此文件" if plan.get("variant") in ("normal", "emergency") else ""),
           "recorded_squad_Doc": ", ".join("%s%s" % (s["name"], "(S%s)" % s["skill"] if s.get("skill") else "")
                                           for s in plan["squad"]),
           "replacement_home": rh,
           "blacklist_location": bl,
           "deploy_plan": [p["entry"] for p in part_a] + part_b}
    if retreats or old_r:
        doc["retreat_plan"] = retreats + old_r
    for k, v in (old or {}).items():
        if k not in doc and not k.endswith("_Doc"):
            doc[k] = v
    return doc, part_a, warns


def gen_snippet(doc):
    body = {k: v for k, v in doc.items() if k != "stage_name"}
    return "S[%r] = %s\n" % (doc["stage_name"], pprint.pformat(body, width=110, sort_dicts=False))


def _atomic_write(path, data):
    tmp = path + ".battlerec.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _unique(path):
    if not os.path.exists(path):
        return path
    base, ext = os.path.splitext(path)
    n = 2
    while os.path.exists("%s_%d%s" % (base, n, ext)):
        n += 1
    return "%s_%d%s" % (base, n, ext)



JOURNAL = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".merge_journal.json")


def _restore(journal, rep):
    """put every file of a journal back to its backup (hash re-checked) or remove one that did not exist."""
    restored = []
    for f in journal["files"]:
        d = f["path"]
        try:
            if f["existed"] and f["backup"]:
                with open(f["backup"][0], "rb") as fh:
                    _atomic_write(d, fh.read())
                restored.append(sha(d) == f["backup"][1])
            elif not f["existed"]:
                if os.path.exists(d):
                    os.remove(d)
                restored.append(not os.path.exists(d))
            else:
                restored.append(False)
        except OSError as ex:
            restored.append(False)
            rep["warnings"].append("恢复 %s 失败: %s; 备份 %s" % (d, ex, (f.get("backup") or ["?"])[0]))
    return restored


def _drop_journal():
    try:
        os.remove(JOURNAL)
    except OSError:
        pass


def recover(lock_wait=15.0):
    """repair an interrupted merge (process killed between backup and the final hash check): if both files
    already hash like the new text the merge had finished -> keep it; otherwise restore the backups.
    -> message or None.  Called by `record` and `merge` before they do anything else."""
    if not os.path.exists(JOURNAL):
        return None
    try:
        with FileLock(MERGE_LOCK, wait=lock_wait):
            with open(JOURNAL, encoding="utf-8") as f:
                j = json.load(f)
            paths = [f["path"] for f in j["files"]]
            if all(os.path.exists(p) and sha(p) == j["want"] for p in paths):
                _drop_journal()
                return "上次合并 %s 已完整写入 (日志已清)" % j["stage"]
            rep = {"warnings": []}
            ok = _restore(j, rep)
            if all(ok):
                _drop_journal()
                return "上次合并 %s 被中断: 已从备份恢复两份文件" % j["stage"]
            return "!! 上次合并 %s 被中断且恢复失败: %s; 备份在 %s" % (j["stage"], rep["warnings"], j["backup_dir"])
    except (LockBusy, OSError, ValueError, KeyError) as ex:
        return "!! 合并日志 %s 无法处理: %s" % (JOURNAL, ex)


def merge_plan(plan, autopilot_dir=planner.AUTOPILOT_DIR, config_dir=CONFIG_DIR, backup_dir=None,
               validator=VALIDATOR, force_diverged=False, dry=False, lock_wait=15.0):
    stage = plan.get("stage_name")
    rep = {"stage": stage, "written": False, "summary": "", "warnings": []}
    if not planner.confirmed_win(plan):
        res = plan.get("result") or {}
        rep["summary"] = "未合并: 不是经确认的胜利 (outcome=%s, 确认=%s)" % (res.get("outcome"), res.get("win_confirmed"))
        return rep
    if dry:
        return _merge(plan, rep, autopilot_dir, config_dir, backup_dir, validator, force_diverged, True)
    try:
        with FileLock(MERGE_LOCK, wait=lock_wait):
            return _merge(plan, rep, autopilot_dir, config_dir, backup_dir, validator, force_diverged, False)
    except LockBusy as ex:
        rep["summary"] = "未合并: 另一个 battlerec 正在写 autopilot (%s)" % ex
        return rep


def _merge(plan, rep, autopilot_dir, config_dir, backup_dir, validator, force_diverged, dry):
    stage = plan.get("stage_name")
    smap = gd.stage_map(stage, plan.get("variant")) if stage else None
    if not smap:
        rep["summary"] = "未合并: %s 没有 ro6 瓦片文件" % stage
        return rep
    old_p = os.path.join(autopilot_dir, stage + ".json")
    cfg_p = os.path.join(config_dir, stage + ".json") if config_dir else None
    old = None
    if os.path.exists(old_p):
        with open(old_p, encoding="utf-8") as f:
            old = json.load(f)
    cfg_exists = bool(cfg_p and os.path.exists(cfg_p))
    diverged = (old is not None and cfg_exists and sha(old_p) != sha(cfg_p)) or \
               (old is None and cfg_exists) or (old is not None and cfg_p and not cfg_exists)
    if diverged and not force_diverged:
        rep["summary"] = ("未合并: %s 和 %s 不一致 (内容不同或只有一份存在; README 要求逐字节一致); 先对齐两份再跑 "
                          "`recorder.py merge <plan> --force-diverged`" % (old_p, cfg_p))
        return rep
    doc, part_a, warns = build_doc(plan, old, smap)
    rep["warnings"] += warns
    if not part_a:
        held = [w for w in warns if "朝向未确认" in w]
        rep["summary"] = ("未合并: 所有部署的朝向都没看清 (%d 条), 旧脚本没动; 确认朝向后 `recorder.py merge <plan.json> "
                          "--dirs ...`" % len(held)) if held else "未合并: 没有可写入的部署 (名字/格子都没认出)"
        return rep
    roster = [s["name"] for s in plan["squad"]]
    picks = simulate_picks(doc, roster, smap)
    seen_ops = set()
    for i, p in enumerate(part_a):
        first = p["operator"] not in seen_ops
        seen_ops.add(p["operator"])
        if p["operator"] and first and p.get("best_group") and picks[i] != p["operator"]:
            rep["warnings"].append("entry %d at %s would pick %s, recorded %s" % (i + 1, p["entry"]["location"],
                                                                                 picks[i], p["operator"]))
    rep["picks"] = picks[:len(part_a)]
    rep["doc"] = doc
    rep["gen_snippet"] = gen_snippet(doc)
    text = dumps(doc)
    tmpd = tempfile.mkdtemp(prefix="battlerec_merge_")
    try:
        tmp = os.path.join(tmpd, stage + ".json")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        v = run_validator(tmp, roster, validator)
        rep["validate_tmp"] = {"ok": v["ok"], "errors": v["errors"], "error_lines": v["error_lines"]}
        rep["validator_output"] = v["output"]
        if not v["ok"]:
            rep["summary"] = "未合并: 校验失败 %s; 旧文件没动" % "; ".join(v["error_lines"][:5])
            return rep
    finally:
        shutil.rmtree(tmpd, ignore_errors=True)
    if dry:
        rep["summary"] = "dry run: 校验通过, 没写文件 (%d 条用户站位 + %d 条旧后备)" % (
            len(part_a), len(doc["deploy_plan"]) - len(part_a))
        return rep
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = backup_dir or os.path.join(autopilot_dir, "backup")
    os.makedirs(backup_dir, exist_ok=True)
    backups = {}
    # 1) back up first; a backup that does not hash like its source stops the merge before anything is written
    if old is not None:
        b = _unique(os.path.join(backup_dir, "%s.%s.json" % (stage, stamp)))
        shutil.copy2(old_p, b)
        backups["blackflow"] = (b, sha(b))
        if backups["blackflow"][1] != sha(old_p):
            rep["summary"] = "未合并: 备份 %s 与原文件哈希不同; 什么都没写" % b
            return rep
    cfg_existed = bool(cfg_p and os.path.exists(cfg_p))
    if cfg_existed:
        if old is None or sha(cfg_p) != sha(old_p):
            b = _unique(os.path.join(backup_dir, "%s.%s.config.json" % (stage, stamp)))
            shutil.copy2(cfg_p, b)
            backups["config"] = (b, sha(b))
            if backups["config"][1] != sha(cfg_p):
                rep["summary"] = "未合并: 备份 %s 与原文件哈希不同; 什么都没写" % b
                return rep
        else:
            backups["config"] = backups["blackflow"]
    rep["backups"] = backups
    dests = [old_p] + ([cfg_p] if cfg_p else [])
    data = text.encode("utf-8")
    want = hashlib.sha256(data).hexdigest()
    v, err, hashes = {"ok": False, "error_lines": []}, None, {}
    # 2) journal (so a hard kill between the two writes is repaired on the next start), then write both (atomic
    #    replace each), validate the installed file, compare hashes; any failure -> restore
    journal = {"stage": stage, "want": want, "backup_dir": backup_dir,
               "files": [{"path": d, "key": k, "existed": e, "backup": list(backups[k]) if k in backups else None}
                         for d, k, e in ((old_p, "blackflow", old is not None), (cfg_p, "config", cfg_existed)) if d]}
    _atomic_write(JOURNAL, json.dumps(journal, ensure_ascii=False, indent=1).encode("utf-8"))
    try:
        for d in dests:
            os.makedirs(os.path.dirname(d), exist_ok=True)
            _atomic_write(d, data)
        v = run_validator(old_p, roster, validator)
        hashes = {d: sha(d) for d in dests}
    except Exception as ex:  # noqa: BLE001 - anything at all: put the old files back
        err = "%s: %s" % (type(ex).__name__, ex)
    if err or not v["ok"] or set(hashes.values()) != {want}:
        restored = _restore(journal, rep)
        why = ("异常 " + err) if err else ("校验失败 " + "; ".join(v["error_lines"][:5]) if not v["ok"]
                                         else "写入后哈希不符")
        rep["restored_ok"] = all(restored)
        rep["summary"] = "已回滚: 写入后%s; %s" % (why, "旧文件已从备份恢复 (哈希已核对)" if all(restored)
                                                 else "!! 恢复不完整, 请手动从 %s 恢复" % backup_dir)
        if all(restored):
            _drop_journal()
        return rep
    _drop_journal()
    rep["written"] = True
    rep["dests"] = hashes
    rep["validate_installed"] = {"ok": True, "errors": 0}
    rep["summary"] = ("已合并到 autopilot/%s.json 和 maa-cli config 副本 (%d 条用户站位在前, %d 条旧后备; %s; 校验 OK)" % (
        stage, len(part_a), len(doc["deploy_plan"]) - len(part_a),
        "备份 " + os.path.basename(backups["blackflow"][0]) if "blackflow" in backups else "新建文件"))
    return rep

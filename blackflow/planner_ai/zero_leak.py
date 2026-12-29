"""planner_ai/zero_leak.py - which of the user's fights may be learned from (offline, read-only, stdlib only).

User 2026-11-27: （手动操作偏好）.  A fight is a learning sample only if ALL hold:
  1. the user played it by hand: the pilot console of its run shows the hand-off (「到作战了，交给你打」)
     and no auto-replay input (`[auto-replay] → …`, 「按用户打法自动打」); not a Claude / pilot replay
     (contexts.KNOWN_PILOT_FIGHTS).  A recording without a run console counts only through a user statement (4).
  2. the recording is complete: a confirmed win (result page / run summary / user), deploy steps, all enemies
     killed when the counts are known; not an inferred win, not an empty or interrupted recording.
  3. no sign of a leak anywhere: recorder leaks > 0, the red ×-N badge, life lower at the end, or the user / the
     coordinator writing 漏 N (N > 0).  Any one of them rejects the fight.
  4. TRUSTED evidence of 0 leaks: an entry in zero_leak_evidence.json with the user's own words (「…」 containing
     没漏 / 0 漏 / 零漏 …), by == "user", leaks == 0.
NOT evidence of 0 leaks (knowledge/blackflow.md 「护盾先扣」; DESIGN ark #57 「本次作战生命变化0」): an unchanged
life / HUD number (the shield absorbs leaks first, some enemies leak without costing life, life / shield can be
regained in battle), the recorder's life-derived `leaks: 0`, 「完美的战术」 (seen with 2 leaks: 哀悼铁腕, 生命 11→9),
the coordinator's 「漏 0」 notes.  Nothing is guessed across fights: every check reads this fight's own files.
Raw recordings and plans are never modified; this only decides what the learners read.
"""
from __future__ import annotations

import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
BLACKFLOW = os.path.dirname(HERE)
REGISTRY = os.path.join(HERE, "zero_leak_evidence.json")
RULE = "zero-leak/1"

USER_KINDS = ("user_confirmed", "recorder", "recording", "user_report")
CONFIRMED_WIN = ("result_page", "run_summary", "user")
ZERO_WORDS = re.compile(r"没漏|没有漏|一个(都)?没漏|0\s*漏|零漏|漏\s*0(?!\d)|漏怪\s*0(?!\d)|无漏")
_LEAK_N = re.compile(r"漏\s*(\d+)")
HANDOFF = "到作战了，交给你打"            # 「[handover] …」 or the older 「RESULT {\"outcome\": \"handover\" …」
SCRIPT_MARKS = ("[auto-replay] →", "[auto-replay] ← ok", "按用户打法自动打")

REASON_CN = {
    "verified_zero": "用户本人确认 0 漏",
    "leaked": "漏怪 > 0",
    "life_unchanged_only": "只有生命 / HUD 没降（护盾先扣、部分敌人漏了不扣生命、局内可能回血），不算可信 0 漏",
    "unknown": "漏怪数未知（缺生命读数或读数中断）",
}


# ------------------------------------------------------------------------------------------------ registry
def load_registry(path: str | None = None) -> list:
    """zero_leak_evidence.json entries (list).  Missing / broken file -> [] (nothing is verified)."""
    try:
        with open(path or REGISTRY, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    rows = d.get("entries") if isinstance(d, dict) else None
    return [r for r in rows or [] if isinstance(r, dict)]


def entry_problem(r: dict) -> str | None:
    """Why a registry entry is not usable evidence (None = usable).  leaks > 0 entries are usable (as leaks)."""
    if r.get("by") != "user":
        return "by 不是 user"
    lk = r.get("leaks")
    if type(lk) is not int or lk < 0:
        return "leaks 不是非负整数"
    q = str(r.get("quote") or "")
    if "「" not in q or "」" not in q:
        return "没有用户原话（「…」）"
    if lk == 0 and not ZERO_WORDS.search(q):
        return "原话里没有说 0 漏"
    if not any(r.get(k) for k in ("plan", "recording", "uc")):
        return "没有指明是哪一场（plan / recording / uc）"
    return None


def registry_for(keys: dict, registry: list | None = None) -> list:
    """Entries naming this fight: keys = {"plan": <dated plan name>, "recording": <rec dir name>, "uc": <uc name>}."""
    reg = load_registry() if registry is None else registry
    out = []
    for r in reg:
        for k in ("plan", "recording", "uc"):
            if r.get(k) and keys.get(k) and _norm(r[k]) == _norm(keys[k]):
                out.append(r)
                break
    return out


def _norm(s: str) -> str:
    s = str(s).replace("\\", "/").rstrip("/").split("/")[-1]
    return s[:-5] if s.endswith(".json") else s


# ------------------------------------------------------------------------------------------------ who played
def run_console(rec: str | None) -> str | None:
    """<run>/console.log of a recording <run>/battles/<name> (pilot_live/logs/… or desktop_app sessions …/pilot)."""
    if not rec:
        return None
    p = rec if os.path.isabs(rec) else os.path.join(BLACKFLOW, rec)
    p = os.path.normpath(p)
    if os.path.basename(os.path.dirname(p)) != "battles":
        return None
    c = os.path.join(os.path.dirname(os.path.dirname(p)), "console.log")
    return c if os.path.exists(c) else None


def _naive(ts) -> str:
    """'2026-11-13T10:12:12-06:00' -> '2026-11-13T10:12:12' (the pilot writes local naive times)."""
    return str(ts or "")[:19]


def _handover_step(run_root: str, started: str) -> int | None:
    """The step of the last hand-off decision at or before the recording started (decisions.jsonl of the run)."""
    best = None
    try:
        with open(os.path.join(run_root, "decisions.jsonl"), encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    d = json.loads(ln)
                except ValueError:
                    continue
                if (d.get("decision") or {}).get("kind") == "handover" and d.get("t") and \
                        _naive(d["t"]) <= started and type(d.get("step")) is int:
                    best = d["step"]
    except OSError:
        return None
    return best


def console_play(rec: str | None, text: str | None = None, stage: str | None = None,
                 handover_step: int | None = None) -> tuple[str, str]:
    """-> ("user" | "script" | "unknown", why) from the run console segment of this one fight: from its hand-off
    (HANDOVER) to the next HANDOVER.  The segment is found by the recording's own name (newer consoles print it), else
    by the run's decisions.jsonl: the last hand-off at or before the recording's meta.json start (same fight only;
    the segment must name the stage)."""
    name = _norm(rec or "")
    root = None
    if text is None:
        c = run_console(rec)
        if not c:
            return "unknown", "没有对应的 pilot 控制台记录（独立录像器 / 文件已不在）"
        root = os.path.dirname(c)
        try:
            with open(c, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            return "unknown", "控制台读不了"
    lines = text.splitlines()
    at = next((i for i, ln in enumerate(lines) if name and name in ln), None)
    if at is None:
        if handover_step is None and root:
            try:
                with open(os.path.join(os.path.dirname(c), "battles", name, "meta.json"), encoding="utf-8") as f:
                    started = _naive(json.load(f).get("started"))
            except (OSError, ValueError, AttributeError):
                started = ""
            handover_step = _handover_step(root, started) if started else None
        if handover_step is None:
            return "unknown", "控制台里找不到这份录像"
        tag = "[%04d " % handover_step
        at = next((i for i, ln in enumerate(lines) if ln.startswith(tag) and "HANDOVER →" in ln), None)
        if at is None:
            return "unknown", "控制台里找不到这一场的交接"
    start = max((i for i in range(at + 1) if "HANDOVER →" in lines[i]), default=0)
    end = next((i for i in range(at + 1, len(lines)) if "HANDOVER →" in lines[i]), len(lines))
    seg = lines[start:end]
    if stage and not any(f"关卡: {stage}" in ln or f"--stage {stage})" in ln for ln in seg):
        return "unknown", "控制台这一段不是这一关"
    hit = next((ln for ln in seg if any(m in ln for m in SCRIPT_MARKS)), None)
    if hit:
        return "script", "这一场有自动重放的输入（%s）" % hit.strip()[:60]
    if any(HANDOFF in ln for ln in seg):
        return "user", "控制台：交给用户打，战斗中 pilot 不发输入"
    return "unknown", "控制台这一段没有交接给用户的记录"


def _known_pilot(rec: str | None, stage: str | None) -> str | None:
    if not rec or not stage:
        return None
    try:
        import contexts as CX                          # lazy: contexts needs the DB / common
        known = CX.KNOWN_PILOT_FIGHTS
    except Exception:                                  # noqa: BLE001
        return None
    parts = str(rec).replace("\\", "/").split("/")
    for run, stg in known:
        if stg == stage and run in parts:
            return known[(run, stg)]
    return None


# ------------------------------------------------------------------------------------------------ leaks
def leak_signal(outcome: dict | None, texts=()) -> tuple[str, str]:
    """-> ("leaked" | "life_unchanged_only" | "unknown", detail) from one fight's own outcome + notes."""
    o = outcome or {}
    lk, note = o.get("leaks"), str(o.get("leaks_note") or "")
    ls, le = o.get("life_start"), o.get("life_end")
    if type(lk) in (int, float) and lk > 0:
        return "leaked", f"录像记的漏怪 {lk:g}"
    if "掉血标记" in note or "至少漏过" in note:
        return "leaked", "录像里出现过红色掉血标记"
    if type(ls) in (int, float) and type(le) in (int, float) and le < ls:
        return "leaked", f"生命 {ls:g}→{le:g}"
    for t in texts:
        for m in _LEAK_N.finditer(str(t or "")):
            if int(m.group(1)) > 0:
                return "leaked", f"记录里写着「漏 {m.group(1)}」"
    if type(ls) in (int, float) and type(le) in (int, float) and le == ls:
        return "life_unchanged_only", f"生命 {ls:g}→{le:g}"
    if lk == 0:
        return "life_unchanged_only", "录像的 leaks=0 只是生命差"
    return "unknown", note or "没有生命读数"


# ------------------------------------------------------------------------------------------------ verdict
def assess(row: dict, registry: list | None = None, console_text: str | None = None,
           linked: dict | None = None) -> dict:
    """One manifest row (kind user_confirmed / recorder / recording / user_report) -> verdict dict:
    {rule, learn_ok, manual, manual_why, leak, leak_why, reason, evidence}.  ``linked``: the recorder row of the
    same recording (for a user_confirmed plan) — its leak signals count too."""
    kind = row.get("kind")
    out = {"rule": RULE, "learn_ok": False, "manual": "unknown", "manual_why": "", "leak": "unknown",
           "leak_why": "", "reason": "", "evidence": None}
    if kind not in USER_KINDS:
        out["reason"] = "不是用户自己的对战记录"
        return out
    # a user_confirmed plan counts only the recording its own text names (uc_recording), never a guessed one
    rec = row.get("uc_recording") if kind == "user_confirmed" else row.get("recording")
    keys = {"plan": (row.get("source") or "") if kind == "recorder" else None,
            "recording": rec, "uc": (row.get("source") or "") if kind == "user_confirmed" else None}
    ents = registry_for(keys, registry)
    good = [e for e in ents if entry_problem(e) is None]
    user_zero = next((e for e in good if e["leaks"] == 0), None)
    user_leak = next((e for e in good if e["leaks"] > 0), None)

    # 1. who played
    known = _known_pilot(rec, row.get("stage"))
    if known:
        manual, mwhy = "script", f"Claude / pilot 代打（{known}）"
    elif "pilot" in str(row.get("played_by") or ""):
        manual, mwhy = "script", "清单标记为 pilot 自动重放"
    elif rec:
        manual, mwhy = console_play(rec, console_text, stage=row.get("stage"))
    elif kind == "user_confirmed":
        manual, mwhy = "unknown", "确认打法没有对应录像"
    else:
        manual, mwhy = "unknown", "没有录像"
    if manual == "unknown" and user_zero:
        manual, mwhy = "user", "用户本人说明这场是自己打的（%s）" % user_zero.get("quote", "")[:40]
    out["manual"], out["manual_why"] = manual, mwhy

    # 3. leaks (this fight's own data only)
    o = dict(row.get("result") or row.get("outcome") or {})
    texts = []
    if kind == "user_confirmed":
        texts.append(row.get("by") or "")
    sig, why = leak_signal(o, texts)
    if sig != "leaked" and linked:                    # the recording this plan itself names (same fight)
        s2, w2 = leak_signal(linked.get("result") or linked.get("outcome"))
        if s2 == "leaked" or (sig == "unknown" and s2 != "unknown"):
            sig, why = s2, "同一录像：" + w2
    if user_leak:
        sig, why = "leaked", "用户说漏了 %d（%s）" % (user_leak["leaks"], user_leak.get("quote", "")[:40])
    if sig != "leaked" and user_zero:
        sig, why = "verified_zero", "%s %s" % (user_zero.get("said_at") or "", user_zero.get("quote"))
        out["evidence"] = {k: user_zero.get(k) for k in ("quote", "said_at", "source", "by")}
    out["leak"], out["leak_why"] = sig, why

    # 2. completeness, then the verdict (first failing reason wins)
    steps = row.get("steps") or []
    deploys = [s for s in steps if s.get("type") in ("deploy", "summon")]
    oc = o.get("outcome") or o.get("result")
    kills, total = o.get("kills"), o.get("total")
    if row.get("no_battle") or (kind in ("recorder", "recording") and not deploys):
        reason = "空录像 / 中断录像（没有部署记录）"
    elif kind == "user_report" or not steps:
        reason = "没有录像（只有口述结果，缺数据）"
    elif manual == "script":
        reason = "不是本人手动：" + mwhy
    elif row.get("inferred_win"):
        reason = "胜利是推断的（没有结算页）"
    elif kind != "user_confirmed" and (oc != "win" or o.get("win_confirmed") not in CONFIRMED_WIN):
        reason = "没有确认的胜利（%s）" % (oc or "?")
    elif kind == "user_confirmed" and row.get("included") is False:
        reason = "确认打法不是胜利"
    elif type(kills) is int and type(total) is int and kills < total:
        reason = f"只击杀 {kills}/{total}（仅通过）"
    elif sig != "verified_zero":
        reason = REASON_CN[sig] + ("：" + why if why else "")
    elif manual != "user":
        reason = "不能证明是本人手动：" + mwhy
    else:
        reason = "可学习：" + REASON_CN["verified_zero"]
        out["learn_ok"] = True
    out["reason"] = reason
    return out


def bucket(verdict: dict) -> str:
    """Short reason key for counting."""
    r = verdict.get("reason") or ""
    for key, word in (("ok", "可学习"), ("empty", "空录像"), ("no_recording", "没有录像"), ("script", "不是本人"),
                      ("inferred", "推断"), ("not_win", "没有确认的胜利"), ("not_win", "不是胜利"),
                      ("partial_kills", "仅通过"), ("leaked", REASON_CN["leaked"]),
                      ("life_only", "只有生命"), ("unknown_leaks", "漏怪数未知"), ("manual_unproven", "不能证明")):
        if word in r:
            return key
    return "other"

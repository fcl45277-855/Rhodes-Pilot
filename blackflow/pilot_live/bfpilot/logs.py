"""bfpilot.logs - decisions.jsonl, raw dumps, console lines, the RESULT line and the review draft (DESIGN §11).

Owner: F.  Writes only under pilot/logs/ (or --log-dir).  Never writes knowledge/ (H-13: the user merges the
review draft into blackflow_decisions.md §5).
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any, Optional

from bfpilot import types as T
from bfpilot.types import Decision, Page, RunState


def decision_triplet(decision: Optional[Decision]) -> tuple[str, str, list[str]]:
    """(choice, reason, citations) of a decision: what was chosen, why, and which rules say so."""
    if decision is None:
        return ("", "", [])
    if decision.action is not None:
        choice = decision.action.label or decision.action.target or decision.action.kind.value
    elif decision.question:
        choice = "STOP: " + decision.question
    elif decision.handover_text:
        choice = "HANDOVER"
    else:
        choice = decision.kind.value
    return (choice, decision.reason or "", list(decision.cites or []))


def _short(s: Any, n: int = 300) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def decision_dict(decision: Optional[Decision]) -> Optional[dict]:
    if decision is None:
        return None
    a = decision.action
    return {
        "kind": decision.kind.value,
        "policy": decision.policy,
        "action": None if a is None else {
            "kind": a.kind.value, "label": a.label, "target": a.target,
            "xy": list(a.xy) if a.xy else None, "script": a.script, "guards": list(a.guards),
            "cost": dict(a.cost), "safety": a.safety.value, "rule": a.rule},
        "reason": decision.reason, "cites": list(decision.cites), "score": decision.score,
        "alternatives": [T.to_jsonable(x) for x in decision.alternatives],
        "question": decision.question, "handover_text": decision.handover_text,
        "pending": T.to_jsonable(decision.pending), "clear_pending": decision.clear_pending,
        "memo": T.to_jsonable(decision.memo), "expect": T.to_jsonable(decision.expect),
    }


def page_dict(page: Optional[Page]) -> Optional[dict]:
    if page is None:
        return None
    return {"kind": page.kind.value, "scene": page.scene, "sig": page.signature,
            "hud": T.to_jsonable(page.hud) if page.hud is not None else None,
            "unknown_reason": page.unknown_reason or None}


def console_prefix(step: int, page: Optional[Page], st: Optional[RunState]) -> str:
    kind = page.kind.value if page is not None else "?"
    if st is None:
        return f"[{step:04d} {kind}]"
    fl = f"F{st.floor}" if st.floor is not None else "F?"
    ap = f"AP{st.ap}" if st.ap is not None else "AP?"
    ing = f"锭{st.ingots}" if st.ingots is not None else "锭?"
    hope = f"希望{st.hope if st.hope is not None else '?'}/{st.hope_max if st.hope_max is not None else '?'}"
    life = "命?" if (st.life is None or st.life_stale) else f"命{st.life}"
    return f"[{step:04d} {kind} {fl} {ap} {ing} {hope} {life}]"


def console_line(step: int, page: Optional[Page], st: Optional[RunState], decision: Optional[Decision],
                 status: str, secs: Optional[float] = None) -> str:
    choice, _, cites = decision_triplet(decision)
    t = f" {secs:.1f}s" if secs is not None else ""
    c = f"  ({' '.join(cites)})" if cites else ""
    return f"{console_prefix(step, page, st)} {_short(choice, 120)} → {status}{t}{c}"


class RunLog:
    """One log directory per run (live) or per invocation (offline / fixture)."""

    def __init__(self, base_dir: str, *, echo: bool = True, stream: Any = None) -> None:
        self.dir = base_dir
        self.echo = echo
        self.stream = stream if stream is not None else sys.stdout
        os.makedirs(os.path.join(self.dir, "raw"), exist_ok=True)

    # ---------- construction helpers
    @classmethod
    def for_mode(cls, mode: str, run_id: str, *, log_root: str = T.LOG_DIR, log_dir: Optional[str] = None,
                 echo: bool = True, stream: Any = None) -> "RunLog":
        if log_dir:
            d = log_dir
        elif mode == "live":
            d = os.path.join(log_root, run_id or time.strftime("%Y%m%d-%H%M%S"))
        else:
            d = os.path.join(log_root, "offline", time.strftime("%Y%m%d-%H%M%S"))
            if os.path.exists(d):
                d += f"-{os.getpid()}"
        log = cls(d, echo=echo, stream=stream)
        if log_dir:
            return log          # explicit --log-dir (tests, replays): leave logs/latest.txt alone
        try:
            os.makedirs(log_root, exist_ok=True)
            with open(os.path.join(log_root, "latest.txt"), "w", encoding="utf-8") as f:
                f.write(os.path.abspath(d) + "\n")
        except OSError:
            pass
        return log

    # ---------- writers
    def raw(self, step: int, kind: str, text: str, suffix: str = "") -> str:
        name = f"{step:04d}_{kind}{suffix}.txt"
        rel = os.path.join("raw", name)
        with open(os.path.join(self.dir, rel), "a", encoding="utf-8") as f:
            f.write(text or "")
            if text and not text.endswith("\n"):
                f.write("\n")
        return rel.replace("\\", "/")

    def record(self, entry: dict) -> None:
        entry.setdefault("t", time.strftime("%Y-%m-%dT%H:%M:%S"))
        with open(os.path.join(self.dir, "decisions.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")

    def console(self, line: str) -> None:
        with open(os.path.join(self.dir, "console.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
        if self.echo:
            try:
                print(line, file=self.stream, flush=True)
            except UnicodeEncodeError:
                print(line.encode("utf-8", "replace").decode("ascii", "replace"), file=self.stream, flush=True)

    def result(self, outcome: str, step: int, message: str, st: Optional[RunState], **extra: Any) -> str:
        line = result_line(outcome, step, message, st, log_dir=self.dir, **extra)
        with open(os.path.join(self.dir, "console.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
        return line

    def write_review(self, st: RunState) -> str:
        path = os.path.join(self.dir, "review_draft.md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(review_draft(st))
        return path


def result_line(outcome: str, step: int, message: str, st: Optional[RunState], *, log_dir: str = "",
                **extra: Any) -> str:
    """`RESULT {json}`: the last stdout line of every CLI invocation (DESIGN §11)."""
    d = {"outcome": outcome, "step": step, "message": message or "",
         "floor": getattr(st, "floor", None), "ap": getattr(st, "ap", None),
         "life": getattr(st, "life", None), "life_stale": getattr(st, "life_stale", None),
         "ingots": getattr(st, "ingots", None), "hope": getattr(st, "hope", None),
         "log_dir": log_dir}
    d.update(extra)
    return "RESULT " + json.dumps(d, ensure_ascii=False, default=str)


def step_entry(step: int, mode: str, dry_run: bool, page: Optional[Page], decision: Optional[Decision],
               verdict: Any, exec_info: Optional[dict], verify_prev: Optional[dict], notes: list[str],
               raw_rel: str) -> dict:
    return {
        "step": step, "mode": mode, "dry_run": dry_run,
        "page": page_dict(page),
        "decision": decision_dict(decision),
        "triplet": list(decision_triplet(decision)),
        "safety": None if verdict is None else {"ok": verdict.ok, "rule": verdict.rule, "reason": verdict.reason},
        "exec": exec_info,
        "verify_prev": verify_prev,
        "state_notes": notes,
        "raw": raw_rel,
    }


# ----------------------------------------------------------------------------------------------------------
# review draft (H-13)
# ----------------------------------------------------------------------------------------------------------
def ending_text(st: RunState) -> str:
    """「，结局 I（强制重启，目标结局达成）」 / 「，结局 信息丢失（本局失败）」 / '' (state.ENDING_NAME_TO_ID: 强制重启 = 结局 I)."""
    fl = st.flags or {}
    eid, name = fl.get("ending_reached"), fl.get("ending_reached_name")
    if not eid:
        return ""
    s = f"，结局 {eid}"
    if name and name != eid:
        s += f"（{name}"
        if fl.get("run_failed"):
            s += "，本局失败）"
        elif st.target_ending and eid == st.target_ending:
            s += "，目标结局达成）"
        else:
            s += "）"
    elif fl.get("run_failed"):
        s += "（本局失败）"
    return s


def review_draft(st: RunState) -> str:
    L: list[str] = []
    L.append(f"# 复盘草稿 run {st.run_id}")
    L.append("")
    L.append(f"- 模式: {st.mode}；目标结局: {st.target_ending}；难度: {st.difficulty if st.difficulty is not None else '?'}")
    L.append(f"- 分队: {st.squad_name or '?'}；支援: {st.support_name or '?'}；招募组合: {st.recruit_combo or '?'}")
    L.append(f"- 结束: {'是' if st.ended else '否'}{ending_text(st)}；"
             f"最后: 第{st.floor if st.floor is not None else '?'}层，生命 {st.life if st.life is not None else '?'}"
             f"{'(过期)' if st.life_stale else ''}，源石锭 {st.ingots if st.ingots is not None else '?'}，"
             f"希望 {st.hope if st.hope is not None else '?'}/{st.hope_max if st.hope_max is not None else '?'}")
    L.append("- 此文件由 pilot 自动生成，pilot 不写 knowledge/；请人工合并到 blackflow_decisions.md §5。")
    L.append("")
    L.append("## 队伍")
    if st.squad:
        for o in st.squad:
            tags = [t for t, on in (("临时", o.temp), ("雇佣", o.hired), ("精二", o.promoted), ("外出", o.away)) if on]
            L.append(f"- {o.name}{' [' + ','.join(tags) + ']' if tags else ''}"
                     f"{' 技能:' + o.skill if o.skill else ''}{' 来源:' + o.source if o.source else ''}")
    else:
        L.append("- (没有记录)")
    L.append("")
    for key in sorted(st.floors, key=lambda k: int(k) if k.lstrip("-").isdigit() else 99):
        fm = st.floors[key]
        L.append(f"## 第{fm.floor}层 {fm.name}")
        L.append(f"- 开局行动力: {fm.ap_start if fm.ap_start is not None else '?'}；模板: {fm.template or '?'}；"
                 f"战斗: {fm.battles_done}")
        if fm.visited_order:
            route = []
            for c in fm.visited_order:
                nm = fm.nodes.get(T.cell_key(c))
                nm_name = (nm.detail.name if (nm and nm.detail and nm.detail.name) else (nm.label if nm else "?"))
                route.append(f"{nm_name}({c[0]},{c[1]})")
            L.append("- 路线: " + " → ".join(route))
        else:
            L.append("- 路线: (没有记录)")
        if fm.events_done:
            L.append("- 事件: " + "，".join(fm.events_done))
        for sk, sm in fm.shops.items():
            L.append(f"- 商店 {sm.kind}@{sk}: 来访{sm.visits} 刷新{sm.refreshes} 买{sm.bought or '-'} 卖{sm.sold or '-'}")
        bt = [b for b in st.battles if b.get("floor") == fm.floor]
        for b in bt:
            L.append(f"- 作战 {b.get('stage') or '?'}: {'成功' if b.get('success') else ('失败' if b.get('success') is False else '?')}"
                     f" {b.get('rewards') or ''}")
        if fm.checklist:
            L.append("- 过层清单: " + "，".join(f"{k}={'✓' if v else ('✗' if v is False else '?')}" for k, v in fm.checklist.items()))
        L.append("")
    L.append("## 停下来问 / 交接")
    stops = [d for d in st.decisions if d.kind in ("stop", "handover") or d.outcome in ("blocked", "fail")]
    if stops:
        for d in stops[-40:]:
            L.append(f"- [{d.step}] {d.kind}/{d.outcome}: {_short(d.reason or d.label, 160)}")
    else:
        L.append("- (没有)")
    L.append("")
    L.append("## 要改什么")
    L.append("- ")
    L.append("- ")
    L.append("- ")
    L.append("")
    return "\n".join(L)

"""Read the current exploration's receipts. Never contact the game or return raw model text."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import re
import time


def _dict(value):
    return value if isinstance(value, dict) else {}


def _read(path):
    try:
        return _dict(json.loads(path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        return {}


def _safe(value, pattern=r"[a-z][a-z0-9_]{0,63}"):
    if isinstance(value, str) and re.fullmatch(pattern, value):
        return value
    return None


def _logs(root, run_id, steps):
    # Do not follow an arbitrary absolute path from a copied, stale last.json.
    last = _read(root / ".runtime/last.json")
    result = defaultdict(list)
    folder = last.get("session")
    if not isinstance(folder, str) or last.get("run_id") not in (None, run_id):
        return result
    try:
        base = (root / "blackflow/desktop_app/userdata/sessions").resolve()
        log = (Path(folder) / "pilot/decisions.jsonl").resolve()
        if log.parents[2] != base:
            return result
        with log.open(encoding="utf-8-sig") as stream:
            for line in stream:
                try:
                    rec = _dict(json.loads(line))
                except ValueError:
                    continue  # A writer may still be appending the last line.
                if rec.get("mode") != "live" or rec.get("dry_run") or rec.get("run_id", run_id) != run_id:
                    continue
                if type(rec.get("step")) is int and rec["step"] in steps:
                    # Route comparisons and map snapshots can be large. Only keep
                    # the receipt and the following observation for selected turns.
                    decision = _dict(rec.get("decision"))
                    rec["decision"] = {k: decision.get(k) for k in ("kind", "reason", "action", "expect")}
                    result[rec["step"]].append(rec)
    except (OSError, RuntimeError, ValueError, IndexError):
        pass
    return result


def _observe(book, observations):
    """The saved ledger is bounded. Later requests retain older ledger snapshots."""
    recent = book.get("recent")
    if isinstance(recent, list):
        for sample in recent:
            if isinstance(sample, dict) and type(sample.get("step")) is int:
                observations[sample["step"]] = sample


def _result(row, logs, observations):
    """A model choice, a successful device command and a matched resource change differ."""
    step, choice = row["step"], row["choice"]
    if choice == "STOP":
        row.update(status="stopped", executed=False)
        return
    matches = [x for x in logs[step] if _dict(x.get("page")).get("kind") == row["page"]]
    if len(matches) != 1:
        return
    rec = matches[0]
    decision = _dict(rec.get("decision"))
    if decision.get("kind") == "stop" or _dict(rec.get("safety")).get("ok") is False:
        row.update(status="blocked", executed=False)
        return
    # More than one turn can share an engine step (route, then item). Credit only
    # the decision actually attributed to this choice by llm_decision.review.
    why = decision.get("reason")
    if not choice or not isinstance(why, str) or not why.startswith(f"模型 {choice} · "):
        return
    row["action"] = _safe(_dict(decision.get("action")).get("kind"))
    ok = _dict(rec.get("exec")).get("ok")
    if ok is False:
        row["status"] = "command_failed"  # A multi-command script might have already tapped.
        return
    if ok is not True:
        return
    row.update(status="sent", executed=True)
    sample = observations.get(step, {})
    if (_dict(sample.get("model")).get("choice") == choice
            and sample.get("page") == row["page"] and sample.get("action") == row["action"]):
        result = sample.get("status")
        if result in ("matched", "mismatch", "unknown", "uncertain", "interrupted", "floor_changed", "observed"):
            row["verification"] = result
        if result == "matched":
            row["status"] = "verified"
        elif result == "mismatch" or sample.get("verified_page") is False:
            row["status"] = "verification_failed"
        elif result == "observed" and sample.get("verified_page") is True:
            row["status"] = "observed"
        return
    # check_prev defaults to ok when no expectation exists. Never treat that as proof.
    check = _dict(decision.get("expect"))
    if len(logs[step + 1]) == 1 and any(check.get(k) for k in ("kinds", "gone", "present")):
        page_ok = _dict(logs[step + 1][0].get("verify_prev")).get("ok")
        if page_ok is False:
            row.update(status="verification_failed", verification="page_mismatch")
        elif page_ok is True:
            row["verification"] = "page_only"
            if not check.get("hud"):
                row["status"] = "observed"


def audit(root: Path) -> dict:
    """Audit accepted turns and unsuccessful attempts in a read-only snapshot.

    same_host is null unless host signatures can actually be checked. The host
    client's chosen model is not visible to the runner and is always null.
    """
    root = Path(root)
    state = _read(root / "blackflow/pilot_live/state/run_state.json")
    flags = _dict(state.get("flags"))
    session = _dict(flags.get("_model_session"))
    run_id = _safe(state.get("run_id"), r"[a-zA-Z0-9_-]{1,64}")
    sid = _safe(session.get("id"), r"[a-f0-9]{32}")
    mode, turns = session.get("mode"), session.get("turns")
    if not run_id or not sid or mode not in ("agent", "local", "responses") or type(turns) is not int or turns < 0:
        return dict(available=False, message="暂时没有可核对的模型会话。")
    model = session.get("model") if mode != "agent" else None
    if not isinstance(model, str) or model.startswith(("sk-", "Bearer ")) or "://" in model or not model.isprintable():
        model = None
    issues, rows, observations = set(), [], {}
    stamps, missing_stamp = set(), False
    if session.get("host"):
        stamps.add(str(session["host"]))
    if session.get("run_id") != run_id:
        issues.add("run_mismatch")
    if mode != "agent" and not model:
        issues.add("missing_model")
    requests = root / ".runtime/decisions"
    for path in requests.glob("*/request.json"):
        request = _read(path)
        if request.get("preview_only") is not False or request.get("run_id") != run_id:
            continue
        meta = _dict(request.get("session"))
        if meta.get("id") != sid or meta.get("run_id") != run_id:
            issues.add("session_mismatch")
            continue
        if request.get("mode") != mode or any(meta.get(k) != session.get(k) for k in ("mode", "model", "port")):
            issues.add("model_mismatch")
        turn, step = meta.get("turn"), request.get("step")
        if type(turn) is not int or turn < 1 or type(step) is not int or step < 0:
            issues.add("invalid_turn")
            continue
        if meta.get("turns") != turn - 1 or request.get("id") != path.parent.name:
            issues.add("request_mismatch")
        _observe(_dict(request.get("feedback")), observations)
        closed = _read(path.parent / "closed.json")
        reply = _read(path.parent / "reply.json")
        choice = _safe(reply.get("choice"), r"(?:STOP|[AR]\d{1,6})")
        accepted = closed.get("received") is True
        row = dict(turn=turn, step=step, page=_safe(_dict(request.get("screen")).get("kind")),
                   choice=choice, accepted=accepted, action=None, executed=None,
                   verification=None, status="unconfirmed")
        rows.append(row)
        if not accepted:
            expires = request.get("expires")
            if closed:
                row.update(status="rejected", executed=False)
            elif isinstance(expires, (float, int)) and time.time() >= expires:
                row.update(status="expired", executed=False)
            else:
                row["status"] = "waiting"
            continue
        if not choice:
            issues.add("missing_reply")
        if _dict(request.get("ballot")).get("final") is False and choice != "STOP":
            row.update(status="shortlisted", executed=False)
        elif request.get("route_review") and choice == "A1":
            row.update(status="replan", executed=False)
        if mode == "agent":
            try:
                claim = (path.parent / "claimed").read_text(encoding="utf-8")
            except (ValueError, OSError):
                claim = ""
            if request.get("_host"):
                stamps.add(str(request["_host"]))
            if re.fullmatch("[a-f0-9]{64}", claim):
                stamps.add(claim)
            else:
                missing_stamp = True

    book = _dict(flags.get("_decision_feedback_v1"))
    if book.get("run_id") == run_id:
        _observe(book, observations)
    rows.sort(key=lambda x: (x["turn"], x["step"], x["accepted"]))
    accepted = [r for r in rows if r["accepted"]]
    logs = _logs(root, run_id, {r["step"] + offset for r in accepted for offset in (0, 1)})
    counts = Counter(r["turn"] for r in accepted)
    if len(counts) != turns or any(t > turns for t in counts):
        issues.add("turn_gap")
    if any(n > 1 for n in counts.values()):
        issues.add("duplicate_turn")
    if any(a["step"] > b["step"] for a, b in zip(accepted, accepted[1:])):
        issues.add("step_order")
    pending = [r for r in rows if r["status"] == "waiting"]
    if len(pending) > 1 or any(r["turn"] != turns + 1 for r in pending):
        issues.add("waiting_order")
    for row in accepted:
        if counts[row["turn"]] == 1 and row["status"] not in ("shortlisted","replan"):
            _result(row, logs, observations)
    same_host = None
    if mode == "agent" and accepted:
        if len(stamps) > 1:
            same_host = False
            issues.add("host_mismatch")
        elif not missing_stamp and stamps and not (issues & {"turn_gap", "session_mismatch"}):
            same_host = True

    def numbers(*statuses):
        return sorted({r["turn"] for r in rows if r["status"] in statuses})

    return dict(available=True, run_id=run_id, session_id=sid, mode=mode, model=model,
                turns=turns, continuous=not issues, same_host=same_host, issues=sorted(issues),
                waiting=numbers("waiting"), failed=numbers("expired", "rejected", "blocked",
                                                           "command_failed", "verification_failed"),
                unconfirmed=numbers("sent", "unconfirmed", "command_failed"), rows=rows)

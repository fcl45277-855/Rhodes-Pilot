"""Read the active pilot log locally. No OCR, device commands, prompts or credentials."""
from collections import Counter, defaultdict
from datetime import datetime
from math import ceil, isfinite
from pathlib import Path
from statistics import median
import json
from .audit import _logs, _read


def _stats(samples):
    numbers = sorted(x for x in samples if type(x) in (float, int) and isfinite(x) and x >= 0)
    if not numbers:
        return None
    return dict(n=len(numbers), median=round(median(numbers), 1),
                p95=round(numbers[ceil(.95 * len(numbers)) - 1], 1), total=round(sum(numbers), 1))


def _recruitments(rows):
    """Bound each episode by a successful voucher pickup and visible exit.

    Timestamps are end-of-step, rounded to seconds. Do not infer missing
    boundaries or treat time after a stop as model latency.
    """
    out = []
    def action(row):
        return (row.get("decision") or {}).get("action") or {}
    def kind(row):
        return (row.get("page") or {}).get("kind")
    def elapsed(start,end):
        try:
            dt = datetime.fromisoformat(end["t"]) - datetime.fromisoformat(start["t"])
        except (ValueError,TypeError,KeyError):
            return None
        return dt.total_seconds() if dt.total_seconds() >= 0 else None
    voucher = confirmed = last = None
    steps = []
    for row in rows:
        n = row.get("step")
        if type(n) is not int or last is None or n != last+1:
            voucher = confirmed = None
            steps = []
        last = n if type(n) is int else None
        a = action(row)
        ok = (row.get("exec") or {}).get("ok")
        if voucher and confirmed and kind(row) == "trivial" and a.get("label") == "继续 (animation)" and ok:
            # SKIP and dismiss can be consecutive. Keep the final animation
            # only when the next page has actually been observed.
            steps.append(row)
            continue
        if voucher and confirmed and steps and action(steps[-1]).get("label") == "继续 (animation)":
            if (kind(row) not in (None,"unknown","trivial")
                    or (kind(row) == "trivial" and a.get("label") == "继续 (loot_done)")):
                inputs = [s["timing_ms"] for s in steps if (s.get("timing_ms") or {}).get("capture_to_request") is not None]
                episode = dict(first_step=steps[0]["step"],confirm_step=confirmed["step"],last_step=steps[-1]["step"],
                               kind=kind(confirmed),requests=len(inputs),
                               stops=sum((s.get("decision") or {}).get("kind") == "stop" for s in steps),
                               elapsed_s=elapsed(voucher,steps[-1]),after_confirm_s=elapsed(confirmed,steps[-1]))
                for k in ("capture_to_request","request_wait","answer_to_input"):
                    vals = _stats([t.get(k) for t in inputs])
                    if vals and vals["n"] == len(inputs):
                        episode[k+"_ms"] = vals["total"]
                out.append(episode)
                voucher = confirmed = None
                steps = []
        if ok and kind(row) in ("loot","loot_pick") and a.get("kind") in ("pick_one","take") and "招募券" in (a.get("label") or ""):
            voucher, confirmed, steps = row, None, []
        elif voucher and not confirmed and kind(row) in ("recruit","squad_pick"):
            steps.append(row)
            if ok and (a.get("kind") == "recruit_confirm" or
                       (a.get("kind") == "squad_confirm" and a.get("label") == "招募并增益")):
                confirmed = row
        elif voucher and confirmed and kind(row) == "unknown" and (row.get("decision") or {}).get("kind") in ("wait","stop"):
            steps.append(row)
        else:
            voucher = confirmed = None
            steps = []
    return out[-5:]


def report(rows):
    rows = list(rows)
    phases = defaultdict(lambda: defaultdict(list))
    actions = defaultdict(list)
    counts = Counter()
    for row in rows:
        t = row.get("timing_ms") or {}
        p = (row.get("page") or {}).get("kind") or "unknown"
        decision = row.get("decision") or {}
        a = decision.get("action") or {}
        e = row.get("exec") or {}
        counts["steps"] += 1
        if "script_from" in t:
            counts["scripted_confirmations"] += 1
        if "capture_to_request" in t:
            counts["timed_requests"] += 1
        if e.get("ok") is False:
            counts["execution_errors"] += 1
        for key in ("capture_to_request", "observed_to_request", "guide", "request_wait",
                    "reply_to_input", "answer_to_input", "step_to_input"):
            if key == "step_to_input" and "capture_to_request" in t:
                continue
            name = "script_to_input" if key == "step_to_input" else key
            phases[p][name].append(t.get(key))
        for read in t.get("reads") or []:
            phases[p]["read"].append(read.get("capture_ocr_settle_ms"))
            phases[p]["parse"].append(read.get("parse_ms"))
            phases[p]["poll_sleep"].append(read.get("poll_sleep_ms"))
            for key in ("grab","ocr","info","widgets","scene","atlas"):
                phases[p][key].append(read.get(key+"_ms"))
            if type(read.get("captures")) is int and read["captures"] >= 1:
                counts["observations"] += read["captures"]
                counts["overlay_rechecks"] += read["captures"] - 1
        if e.get("ok") and e.get("ms") is not None:
            actions[p + "/" + str(a.get("label") if a.get("kind") == "continue"
                                  else a.get("kind") or "other")].append(e["ms"])
    by_page = {p: {k: stats for k, values in group.items() if (stats := _stats(values))}
               for p, group in sorted(phases.items())}
    totals = {name: v for name, values in actions.items() if (v := _stats(values))}
    return dict(counts=dict(counts), ms=by_page, recent_recruits=_recruitments(rows),
                slow_actions_ms=dict(sorted(totals.items(), key=lambda pair: -pair[1]["total"])[:12]),
                note="read 含截屏、等待遮挡消失和 OCR，poll_sleep 是其中的轮询休眠，overlay_rechecks 统计内部复读次数。request_wait 含宿主取件与决策。"
                     "grab、ocr、info、widgets、scene、atlas 分别统计取帧、文字、局面、图标额外用时、分类和记录样本。"
                     "answer_to_input 从助手读到答复计到首个输入。动作总耗时含过场，不能和其他列相加。"
                     "recent_recruits 从战利品领券到最后一张展示页关闭，按秒估计，含暂停恢复。"
                     "仅统计有计时的样本，缺失不补零。")


def current(root, steps=200):
    if type(steps) is not int or not 1 <= steps <= 5000:
        raise ValueError("步数须在 1 到 5000 之间。")
    root = Path(root)
    state = _read(root / "blackflow/pilot_live/state/run_state.json")
    end, run = state.get("step"), state.get("run_id")
    if not run or type(end) is not int:
        return dict(available=False)
    rows = _logs(root, run, range(max(1, end-steps+1), end+1))
    result = report([v[0] for v in rows.values() if len(v) == 1])
    return dict(available=bool(result["counts"].get("steps")), last_step=end, **result)


if __name__ == "__main__":
    import argparse
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--steps", type=int, default=200)
    print(json.dumps(current(Path(__file__).resolve().parents[1], cli.parse_args().steps),
                     ensure_ascii=False, indent=2))

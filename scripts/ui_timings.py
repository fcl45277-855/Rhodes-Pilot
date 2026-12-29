"""Summarize pilot UI measurements without connecting to the game.

python -B -X utf8 scripts/ui_timings.py SESSION_DIR --from-step 1681 --page map
python -B -X utf8 scripts/ui_timings.py pilot/decisions.jsonl --to-step 1680 --json
"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path


METRICS = ("capture", "parse", "step_read", "exec", "guide", "route_search", "rereads",
           "proposal_save", "reply_to_dispatch", "dispatch_to_input", "reply_to_input",
           "poll_sleep", "overlay_rechecks", "capture_to_request", "answer_to_input",
           "grab", "ocr", "info", "widgets", "scene", "atlas")


def _valid(value):
    return type(value) in (int, float) and 0 <= value < math.inf


def _stats(values):
    data = sorted(v for v in values if _valid(v))

    def percentile(q):
        if not data:
            return None
        position = q * (len(data) - 1)
        lo, hi = math.floor(position), math.ceil(position)
        return round(data[lo] + (position - lo) * (data[hi] - data[lo]), 2)

    return dict(n=len(data), missing=len(values)-len(data), p50=percentile(.5), p95=percentile(.95))


class Samples:
    def __init__(self):
        self.steps = self.untimed = self.no_reads = self.reads = self.rereads = 0
        self.values = defaultdict(list)

    def add(self, row):
        self.steps += 1
        # exec.ms may include in-script waits. It is separate from model time
        # and from the capture/parse of each new screen.
        if isinstance(row.get("exec"), dict):
            self.values["exec"].append(row["exec"].get("ms"))
            if row["exec"].get("dispatch_to_input_ms") is not None:
                self.values["dispatch_to_input"].append(row["exec"]["dispatch_to_input_ms"])
        timing = row.get("timing_ms")
        if not isinstance(timing, dict):
            self.untimed += 1
            timing = {}
        for name in ("guide", "route_search", "proposal_save", "reply_to_dispatch", "reply_to_input",
                     "capture_to_request", "answer_to_input"):
            if timing.get(name) is not None:
                self.values[name].append(timing[name])
        reads = timing.get("reads")
        if not isinstance(reads, list) or not reads:
            self.no_reads += 1
            return
        self.reads += len(reads)
        self.rereads += len(reads)-1
        self.values["rereads"].append(len(reads)-1)
        components = []
        for read in reads:
            read = read if isinstance(read, dict) else {}
            if type(read.get("captures")) is int and read["captures"] >= 1:
                self.values["overlay_rechecks"].append(read["captures"] - 1)
            if read.get("poll_sleep_ms") is not None:
                self.values["poll_sleep"].append(read["poll_sleep_ms"])
            for name in ("grab","ocr","info","widgets","scene","atlas"):
                if read.get(name+"_ms") is not None:
                    self.values[name].append(read[name+"_ms"])
            for name, field in (("capture","capture_ocr_settle_ms"), ("parse","parse_ms")):
                self.values[name].append(read.get(field))
                components.append(read.get(field))
        self.values["step_read"].append(sum(components) if all(map(_valid, components)) else None)

    def summary(self):
        return dict(steps=self.steps, untimed=self.untimed, no_reads=self.no_reads,
                    reads=self.reads, rereads=self.rereads,
                    metrics={key:_stats(self.values[key]) for key in METRICS})


def summarize(path, *, from_step=0, to_step=None, pages=()):
    """Filter by inclusive step numbers. Never derive elapsed times from log timestamps."""
    path = Path(path)
    if path.is_dir():
        if (path/"pilot"/"decisions.jsonl").is_file():
            path = path/"pilot"
        path = path/"decisions.jsonl"
    all_steps, groups = Samples(), defaultdict(Samples)
    first = last = None
    invalid = 0
    with path.open("rb") as source:
        for line in source:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                # The pilot may still be appending the final line.
                invalid += 1
                continue
            if not isinstance(row,dict) or type(row.get("step")) is not int:
                invalid += 1
                continue
            step = row["step"]
            if step < from_step or (to_step is not None and step > to_step):
                continue
            info = row.get("page")
            page = info.get("kind") if isinstance(info,dict) else None
            if not isinstance(page,str) or not page:
                page = "unknown"
            if pages and page not in pages:
                continue
            first = step if first is None else min(first,step)
            last = step if last is None else max(last,step)
            all_steps.add(row)
            groups[page].add(row)
    return dict(first_step=first, last_step=last, invalid_lines=invalid,
                total=all_steps.summary(), pages={p:v.summary() for p,v in sorted(groups.items())})


def report(data):
    if not data["total"]["steps"]:
        print("没有匹配的步骤。全文件跳过无效行", data["invalid_lines"])
        return
    print("每格为 p50/p95(样本数)，耗时单位为毫秒。分位数使用线性插值。")
    print("同一步的读图均按该步最终识别的页面归类。")
    print("capture 含取帧、OCR 和画面稳定等待，parse 按次统计。step_read 为每步全部读图与解析之和。")
    print("exec 含脚本内等待。统计未计模型等待。no_reads 为没有读图记录的步数，缺测不记零。")
    print("reads 为读图总次数，extra 为首读后的重读总次数。rereads 按每步重读次数统计。")
    print("overlay_rechecks 为每次读图内部的复读次数。poll_sleep 已包含在 capture 中。")
    print("grab、ocr、info、widgets、scene、atlas 为 capture 中的取帧、文字、局面、额外图标耗时、分类和样本记录。")
    print("reply_to_dispatch 从收到选择计到调用客户端，含复核和存档 proposal_save。")
    print("dispatch_to_input 计至首次请求按下或滑动。reply_to_input 合计这两段，未含游戏响应。")
    print("记录范围",data["first_step"],"至",data["last_step"],"全文件跳过无效行",data["invalid_lines"])
    print(f"{'page':<18} steps no_reads reads extra", *(f"{k:>17}" for k in METRICS))
    for page, row in [("ALL", data["total"]), *data["pages"].items()]:
        fields = []
        for name in METRICS:
            m = row["metrics"][name]
            cell = f"{m['p50']:g}/{m['p95']:g}({m['n']})" if m["n"] else "-"
            fields.append(f"{cell:>17}")
        print(f"{page:<18} {row['steps']:5} {row['no_reads']:8} {row['reads']:5} {row['rereads']:5}", *fields)


def main(argv=None):
    parser = argparse.ArgumentParser(description="离线查看黑流助手按页面统计的耗时")
    parser.add_argument("path", type=Path, help="会话目录、pilot 目录或 decisions.jsonl")
    parser.add_argument("--from-step",type=int,default=0,help="起始步号，包含该步")
    parser.add_argument("--to-step",type=int,help="结束步号，包含该步")
    parser.add_argument("--page",action="append",default=[],help="只统计指定页面，可重复使用")
    parser.add_argument("--json",action="store_true",help="输出机器可读的统计结果和缺测项")
    args = parser.parse_args(argv)
    if args.from_step < 0 or (args.to_step is not None and args.to_step < args.from_step):
        parser.error("请按先后顺序指定非负步号")
    try:
        data = summarize(args.path,from_step=args.from_step,to_step=args.to_step,pages=args.page)
    except OSError as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(data,ensure_ascii=False,indent=2,allow_nan=False))
    else:
        report(data)


if __name__ == "__main__":
    main()

"""Replay local 1280×720 UI images without connecting to a device.

Run in the installed recognition interpreter. The report contains only
aggregate UI counters and timings. No images, OCR text, choices or paths.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def measure(args):
    home = ROOT / ".runtime" / "benchmark-ui"
    home.mkdir(exist_ok=True, parents=True)
    # Set before importing arkd. Neither a device address nor a live user
    # directory is ever passed to the offline engine.
    if "arkd" in sys.modules:
        raise RuntimeError("use a fresh Python process")
    os.environ.update(ARKFAST_OFFLINE="1", ARKFAST_HOME=str(home), ARKFAST_PORT="17378",
                      ARKFAST_MAA_LOG="0", ARKFAST_TOUCH="0")
    if args.native:
        os.environ["ARKFAST_FAST_OCR"] = "0"
    os.environ.pop("ARKFAST_ROSTER_DIR", None)
    os.environ.pop("ARKFAST_ICON_DIR", None)
    if args.icons:
        os.environ["ARKFAST_ICON_DIR"] = str(args.icons.resolve())
    if args.roster:
        os.environ["ARKFAST_ROSTER_DIR"] = str(args.roster.resolve())
    sys.path[:0] = [str(ROOT/"recognition/scripts"), str(ROOT/"blackflow/pilot_live")]
    import cv2
    import numpy as np
    import arkd
    from bfpilot import parse, postrun, types as T

    if arkd.HOME.resolve() != home.resolve():
        raise RuntimeError("offline directory mismatch")
    # Enforce the no-device property independently of normal configuration.
    class OfflineEngine(arkd.Engine):
        def connect(self):
            self._bind(arkd._offline_controller())

    config = json.loads(args.config.read_text("utf-8-sig"))
    cfg = dict(adb=None, address=None, maa_resource=config["maa_resource"],
               ocr_device=config.get("ocr_device", "auto"), min_score=config.get("min_score", .6),
               settle_max=1.5, find_timeout=4.)
    images = sorted(p for p in args.screens.iterdir() if p.is_file() and p.suffix.lower() in
                    (".jpg", ".jpeg", ".png", ".bmp"))
    if args.seed is not None:
        random.Random(args.seed).shuffle(images)
    if args.limit:
        images = images[:args.limit]
    if not images:
        raise ValueError("指定目录里没有截图")
    engine = OfflineEngine(cfg)
    backend = getattr(engine.fast_ocr, "device", None)
    groups = defaultdict(list)
    counts = Counter()

    def read(frame):
        engine.frame = frame
        # The offline stub serves both modes. Comparing two copies uses the
        # geometry checks of the regular UI. Nothing is sent to a device.
        engine.frozen = None if args.recheck else frame
        engine.dry, engine.dirty, engine.words = not args.recheck, False, None
        run = arkd.Runner(engine)
        run.atlas = lambda *a: None
        start = time.perf_counter()
        run.dump()
        parsed = time.perf_counter()
        raw = "\n".join(run.out)
        if any(marker in raw for marker in ("(arkinfo unavailable:", "(info parser error:",
                                            "(整层地图出错:", "(实托邦范围出错:")):
            counts["info_errors"] += 1
        page = parse.classify(parse.parse_see(raw))
        end = time.perf_counter()
        phases = engine.last_timing
        return page, ((parsed-start)*1000, phases["ocr"]*1000, phases["info"]*1000,
                      (end-parsed)*1000, phases["widgets"]*1000, phases["scene"]*1000,
                      (end-start)*1000)

    def observed(page):
        from bfpilot import llm_decision
        return (page.kind, llm_decision.clean(page.hud), llm_decision.screen_payload(page),
                [(a.kind, a.target, a.cost, a.xy, a.script) for a in page.actions])

    for path in images:
        try:
            frame = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        except cv2.error:
            frame = None
        if frame is None or frame.shape != (720, 1280, 3):
            counts["invalid"] += 1
            continue
        page, sample = read(frame)
        kind = page.kind.value
        if page.kind == T.PageKind.UNKNOWN:
            sub = postrun.post_kind(page)
            if sub in ("theme", "end_page", "story", "unlocks", "data_log", "summary"):
                kind = "postrun." + sub
        groups[kind].append(sample)
        groups["ALL"].append(sample)
        counts["images"] += 1
        if args.recheck:
            # Controls and amounts must still match, even if a one-time
            # recognition tip has changed. Never print the screen contents.
            again, repeat_sample = read(frame.copy())
            groups["repeat." + kind].append(repeat_sample)
            groups["repeat.ALL"].append(repeat_sample)
            changed = observed(page) != observed(again)
            counts["rechecked"] += 1
            counts["differences"] += int(changed)
            if changed:
                counts["different." + kind] += 1
        if page.hud is not None:
            for key in ("life", "shield", "hope", "ingots", "ap"):
                counts[key] += int(getattr(page.hud, key, None) is not None)
        if isinstance(page.payload, T.MapView):
            counts["nodes"] += len(page.payload.nodes)
            if page.payload.grid:
                counts["edges"] += len(page.payload.grid.edges)
    if not counts["images"]:
        raise ValueError("没有有效的 1280×720 截图")

    def summary(samples):
        values = np.percentile(samples, [50, 95], axis=0).round(2)
        return dict(n=len(samples), p50=values[0].tolist(), p95=values[1].tolist())

    return dict(ms=["dump", "ocr", "info", "parse", "widgets", "scene", "read_and_parse"], backend=engine.ocr_device,
                fast_adapter=backend, fast_still_active=engine.fast_ocr is not None,
                fast_ocr_calls=engine.stats.get("ocr_fast", 0),
                fast_digits=engine.stats.get("fast_digits", 0), counts=counts,
                pages={kind:summary(points) for kind,points in sorted(groups.items())})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    default = Path(os.environ.get("ARKFAST_HOME", Path.home()/".arkfast"))
    p.add_argument("--config", type=Path, default=default/"config.json", help="本机识别配置")
    p.add_argument("--screens", type=Path, default=default/"atlas", help="本机截图目录")
    p.add_argument("--roster", type=Path, help="可选的本地头像样本目录，只读")
    p.add_argument("--icons", type=Path, help="可选的本地藏品和零件图标样本目录，只读")
    p.add_argument("--limit", type=int, default=0, help="最多读多少张，0 为全部")
    p.add_argument("--seed", type=int, help="用相同随机种子复现顺序")
    p.add_argument("--native", action="store_true", help="仅本次进程关闭可选的固定尺寸 OCR")
    p.add_argument("--recheck", action="store_true", help="模拟连续收到相同画面，另报第二次读图耗时及局面差异")
    p.add_argument("--strict", action="store_true", help="同时复读，遇到无效图片、解析异常或局面差异时返回非零状态")
    args = p.parse_args()
    args.recheck = args.recheck or args.strict
    if args.limit < 0:
        p.error("截图数量不能为负数")
    if (not args.config.is_file() or not args.screens.is_dir() or (args.roster and not args.roster.is_dir())
            or (args.icons and not args.icons.is_dir())):
        p.error("请核对识别配置、截图、图标和头像目录")
    data = measure(args)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    counts = data["counts"]
    if counts["info_errors"] or (args.strict and (counts["invalid"] or counts["differences"])):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

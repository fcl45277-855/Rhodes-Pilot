"""One-command restart of a 黑流树海 run (user 2026-11-14 「脚本加一个一键重开的功能」).

    python -I -X utf8 tools/restart.py --confirm [--wait-battle] [--no-new-run] [--ending auto] [--dry]

From wherever the current run is:
  1. a battle in progress → stop (nothing sent), or with --wait-battle wait read-only until it ends
     (the user may still be fighting: battles are the user's);
  2. battle result → tap 640,600; loot page → 直接离开 + ✓ (nothing taken); a recruit list → 把券存下来 + 确认留存;
     the 应急干员 leave dialog → 取消;
  3. the run map → the top-left back icon → the theme main page;
  4. 放弃本次探索 → its confirm dialog → ✓  (ONLY with --confirm: abandoning a run is the user's decision);
  5. pilot.py postrun (result pages, 源流堆栈, 生命游戏), then pilot.py run --new-run --until battle (opening →
     the first battle's formation page, handed to the user; unless --no-new-run).
Every tap is a coordinate read from THIS frame's info line / widgets (the map's back icon and the result page's
blank-continue are fixed points, checked against the scene).  Unknown page → stop and say what is on screen.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
import urllib.request

ARKD = "http://127.0.0.1:17317/run"
HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
WAIT_BATTLE = os.path.join(os.path.dirname(PILOT), "tools", "wait_battle.sh")
MAP_BACK = (44, 32)
RESULT_CONTINUE = (640, 600)
MAX_STEPS = 40
# the only 放弃 this tool may ever press is the run-abandon dialog's ✓ (with --confirm); everything else is refused
NEVER = re.compile(r"投资|源石|合成玉|寻访|提货券|确认招募")

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _xy(m) -> tuple[int, int]:
    return int(m.group(1)), int(m.group(2))


def lines(out: str) -> tuple[str, str, str]:
    """(scene, widgets, info text) of an ark `see` output."""
    scene = ""
    widgets = ""
    m = re.search(r"^# scene=(\S+)(.*)$", out, re.M)
    if m:
        scene, widgets = m.group(1), m.group(2)
    info = "\n".join(l[len("# info: "):] for l in out.splitlines() if l.startswith("# info: "))
    return scene, widgets, info


def decide(out: str, *, confirm: bool) -> tuple[str, object, str]:
    """-> (kind, payload, why).  kind: tap (payload xy) | battle | abandoned | main_free | need_confirm | unknown."""
    scene, widgets, info = lines(out)
    if scene in ("battle", "battle_paused", "in_battle") or "剩余可放置" in info and "击杀=" in info:
        return "battle", None, "战斗还在进行"
    if "放弃本次探索的确认弹窗" in info:
        m = re.search(r"confirm@(\d+),(\d+)", widgets)
        if not m:
            return "unknown", None, "放弃确认弹窗没读到 ✓ 的位置"
        if not confirm:
            return "need_confirm", None, "要放弃这局：加 --confirm（放弃是你的决定）"
        return "tap", _xy(m), "确认放弃本次探索"
    if scene == "rogue_summary" or "本次探索结算页" in info:
        return "abandoned", None, "已到结算页"
    if "信息丢失" in out:
        # run 29 (2026-11-14): the run-failed page (「信息丢失」 + tips), no info line → blank-continue
        return "tap", RESULT_CONTINUE, "探索失败页「信息丢失」: 点空白继续"
    if scene == "unknown" and not info and re.search(r"texts=([0-3])\b", out):
        return "wait", None, "过场 / 读取画面（几乎没有文字）: 等一下"
    if scene == "rogue_main":
        m = re.search(r"放弃本次探索@(\d+),(\d+)", info)
        if "有未完成的探索" in info and m:
            if not confirm:
                return "need_confirm", None, "主页有未完成的探索：加 --confirm 才会点「放弃本次探索」"
            return "tap", _xy(m), "主页: 放弃本次探索"
        if "没有进行中的探索" in info:
            return "main_free", None, "主页没有进行中的探索"
        return "unknown", None, "主页没读到探索状态"
    m = re.search(r"应急干员\S*将在本次战斗后离开.*?取消@(\d+),(\d+)", info)
    if m:
        return "tap", _xy(m), "应急干员离队弹窗: 取消"
    m = re.search(r"留存招募券弹窗.*?确认留存@(\d+),(\d+)", info)
    if m:
        return "tap", _xy(m), "确认留存招募券"
    if scene == "rogue_recruit":
        m = re.search(r"把券存下来@(\d+),(\d+)", info)
        if m:
            return "tap", _xy(m), "招募页: 把券存下来（不招人）"
        return "unknown", None, "招募页没读到「把券存下来」"
    if "战利品:" in info:
        m = re.search(r"确定离开？”已经弹出[^✓]*✓@(\d+),(\d+)", info)
        if m:
            return "tap", _xy(m), "战利品: 确认离开"
        m = re.search(r"直接离开@(\d+),(\d+)", info)
        if m:
            return "tap", _xy(m), "战利品: 都不要, 直接离开"
        return "unknown", None, "战利品页没读到「直接离开」"
    if "作战结算" in info and "点空白继续" in info:
        return "tap", RESULT_CONTINUE, "作战结算: 点空白继续"
    if scene == "rogue_run" and ("当前位置@" in info or "地图网格" in info):
        return "tap", MAP_BACK, "地图: 左上角返回主页"
    return "unknown", None, f"不认识的页面 (scene={scene or '?'})"


def ark(script: str, timeout: float = 120) -> str:
    for st in script.split(";"):
        if st.strip().startswith("tap") and NEVER.search(st):
            raise SystemExit(f"refused: `{st.strip()}`")
    req = urllib.request.Request(ARKD, data=script.encode("utf-8"), method="POST",
                                 headers={"Content-Type": "text/plain; charset=utf-8"})
    with _opener.open(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def log(msg: str) -> None:
    print(f"[restart {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def stop_recorders() -> None:
    """The run is over: a recorder left from this run's hand-off would keep reading the screen."""
    if os.name != "nt":
        return
    cmd = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | Where-Object { $_.CommandLine -match "
           "'battlerec.recorder\\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Confirm:$false }")
    subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, timeout=60)


def pilot(args: list[str], timeout: float) -> int:
    cmd = [sys.executable, "-I", "-X", "utf8", os.path.join(PILOT, "pilot.py"), "--live", "-v"] + args
    log("→ " + " ".join(args))
    return subprocess.run(cmd, cwd=PILOT, timeout=timeout).returncode


def main(argv: list) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--confirm", action="store_true", help="really press 放弃本次探索 (the user's decision)")
    ap.add_argument("--wait-battle", action="store_true", help="a battle in progress: wait read-only for its end")
    ap.add_argument("--no-new-run", action="store_true")
    ap.add_argument("--ending", default="auto")
    ap.add_argument("--dry", action="store_true", help="print the first decision only, send nothing")
    a = ap.parse_args(argv)
    abandoned = False
    for _ in range(MAX_STEPS):
        out = ark("see")
        kind, xy, why = decide(out, confirm=a.confirm)
        log(f"{kind}: {why}")
        if a.dry:
            return 0
        if kind == "tap":
            ark(f"tap {xy[0]},{xy[1]}; ready 3")
            continue
        if kind == "wait":
            ark("ready 5")
            continue
        if kind == "battle":
            if not a.wait_battle:
                log("战斗还在进行：什么都没点。打完再跑，或加 --wait-battle 等它结束")
                return 10
            subprocess.run(["bash", WAIT_BATTLE, "7200"], timeout=7300)
            continue
        if kind == "need_confirm":
            return 2
        if kind == "abandoned":
            abandoned = True
            break
        if kind == "main_free":
            break
        log("停下: " + why)
        return 3
    else:
        log(f"{MAX_STEPS} 步还没到主页 / 结算页，停下")
        return 3
    stop_recorders()
    if abandoned:
        pilot(["postrun"], timeout=1200)
    if a.no_new_run:
        return 0
    return pilot(["--battle-mode", "user", "run", "--new-run", "--ending", a.ending, "--until", "battle"],
                 timeout=3600)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

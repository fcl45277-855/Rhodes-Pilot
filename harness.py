"""Bounded Agent workflows. No shell interpolation and no automatic repeat after uncertain input."""
from contextlib import nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time
from uuid import uuid4

from maa_agent.runner import device_lock


def validate(spec):
    if not isinstance(spec, dict) or set(spec) != {"steps"}:
        raise ValueError("Expected a steps object")
    steps = spec.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 100:
        raise ValueError("Expected 1–100 steps")
    for step in steps:
        if not isinstance(step, dict) or set(step) - {"action", "before", "expect", "timeout"}:
            raise ValueError("Invalid step fields")
        action = step.get("action", "")
        if not isinstance(action, str) or not action.strip() or any(c in action for c in ";\r\n"):
            raise ValueError("One command per step")
        if action.split()[0] not in {"see", "goto", "next", "tap", "back", "menu", "swipe",
                                     "drag", "ready", "wait", "scout", "mapscan", "open", "module",
                                     "craft", "relics", "skip", "confirm", "cancel", "close"}:
            raise ValueError("Unsupported action")
        if type(step.get("timeout", 15)) is not int or not 1 <= step.get("timeout", 15) <= 180:
            raise ValueError("Invalid timeout")
        for name in ("before", "expect"):
            if not isinstance(step.get(name), str) or not step[name].strip():
                raise ValueError("Missing page condition")
            re.compile(step[name])
    return steps


def run(spec, *, api, save, folder, address, resume=None):
    steps = validate(spec)
    digest = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()
    key = resume or uuid4().hex
    if not re.fullmatch("[0-9a-f]{32}", key):
        raise ValueError("Invalid job id")
    path = Path(folder) / key / "status.json"
    readonly = all(s["action"] == "see" for s in steps)
    with nullcontext() if readonly else device_lock():
        if resume:
            job = json.loads(path.read_text(encoding="utf8"))
            if job["digest"] != digest or job["address"] != address:
                raise ValueError("Task or device changed")
        else:
            job = dict(id=key, digest=digest, address=address, next_step=0, status="ready")
        print("job", key, flush=True)

        def checkpoint(status, message):
            job.update(status=status, message=message, updated=datetime.now(timezone.utc).isoformat())
            save(path, job)
            print(json.dumps(job, ensure_ascii=False), flush=True)

        while job["next_step"] < len(steps):
            i = job["next_step"]
            step = steps[i]
            observed = api("see")
            if not readonly and not re.search(r"(?m)^# scene=(?!unknown)\w+", observed):
                checkpoint("uncertain" if job["status"] in ("executing","uncertain") else "blocked",
                           "未识别当前页面，暂停操作")
                return 2
            if job["status"] in ("executing", "uncertain"):
                if not re.search(step["expect"], observed):
                    checkpoint("uncertain", "上次动作结果未核实，已暂停，禁止自动重发")
                    return 2
            else:
                if not re.search(step["before"], observed):
                    checkpoint("blocked", "前置页面不匹配，未发送动作")
                    return 2
                checkpoint("executing", step["action"].split()[0])
                reply = api(step["action"])
                if re.search(r"^(FAIL|ERROR)", reply, re.M):
                    checkpoint("uncertain", "识别服务返回失败，需核对当前画面")
                    return 2
                end = time.monotonic() + step.get("timeout", 15)
                while True:
                    observed = api("see")
                    if re.search(step["expect"], observed):
                        break
                    if time.monotonic() >= end:
                        checkpoint("uncertain", "未观察到预期结果")
                        return 2
                    time.sleep(0.5)
            save(path.parent / f"{i:03}.json", {"observed": observed})
            job["next_step"] += 1
            checkpoint("verified", "已核对")
        checkpoint("completed", "全部步骤已核对")
    return 0


GAME_PACKAGES = ("com.hypergryph.arknights", "com.hypergryph.arknights.bilibili")


def _android(adb, address, *args):
    return subprocess.check_output([adb, "-s", address, "shell", *args], timeout=15).decode("utf-8", "replace")


def foreground(adb, address):
    """Query Android's activity manager. Ignore historical and background entries."""
    output = _android(adb, address, "dumpsys", "activity", "activities")
    for tag in ("topResumedActivity", "mResumedActivity", "ResumedActivity"):
        hits = re.findall(r"(?mi)^\s*" + tag + r"\s*[:=][^\r\n]*?\bu\d+\s+([\w.]+)/", output)
        if hits:
            return hits[0] if len(set(hits)) == 1 else None
    return None


def _open_game(adb, address, package):
    if package not in GAME_PACKAGES:
        raise ValueError("Unsupported package")
    found = _android(adb, address, "pm", "path", package)
    if not found.startswith("package:"):
        raise ValueError("在所选实例中未找到游戏")
    _android(adb, address, "am", "start", "-a", "android.intent.action.MAIN",
             "-c", "android.intent.category.LAUNCHER", "-p", package)
    for _ in range(30):
        if foreground(adb, address) == package:
            return package
        time.sleep(1)
    raise RuntimeError("未能确认游戏已经打开，没有重复启动")


def ensure_game(adb, address, log):
    """Called under the session's device lock. Never restart an open client."""
    active = foreground(adb, address)
    if active in GAME_PACKAGES:
        return active
    home = _android(adb, address, "cmd", "package", "resolve-activity", "--brief",
                    "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME")
    if not active or not any(line.strip().startswith(active + "/") for line in home.splitlines()):
        raise RuntimeError("未确认前台是游戏或模拟器桌面，未发送输入。请先切回明日方舟。")
    packages = _android(adb, address, "pm", "list", "packages", "com.hypergryph.arknights")
    installed = [p for p in GAME_PACKAGES if "package:" + p in packages.splitlines()]
    if len(installed) != 1:
        raise RuntimeError("没有唯一的明日方舟客户端。请用 rhodes.py launch --package 指定官服或 B 服。")
    if foreground(adb, address) != active:
        raise RuntimeError("模拟器前台已变化，未重复启动游戏。")
    log("检测到模拟器桌面，正在打开明日方舟。")
    return _open_game(adb, address, installed[0])


def launch(adb, address, package):
    if package not in GAME_PACKAGES:
        raise ValueError("Unsupported package")
    with device_lock():
        if foreground(adb, address) != package:
            _open_game(adb, address, package)
        print("foreground", package)
        return 0


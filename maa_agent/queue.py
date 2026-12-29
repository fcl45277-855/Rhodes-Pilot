"""Compile JSON into ordered MaaCore jobs. Never accept shell commands or profile overrides."""
from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import tempfile

from .config import ROOT, RUNTIME, write_json
from .daily_plan import DAILY_PARTS, DRONES

TYPES = {
    "StartUp": "打开客户端，进入首页", "CloseDown": "关闭客户端，放在最后",
    "Fight": "代理作战，指定 stage 和 times", "Recruit": "公开招募，指定 select、confirm 和 times",
    "Infrast": "基建换班，指定 facility，可用 filename 提供本地排班",
    "Mall": "访友、信用购物、信用作战", "Award": "任务、邮件、活动与免费寻访",
    "Roguelike": "MAA 集成战略，指定 theme 和 starts_count",
    "Depot": "识别仓库", "OperBox": "识别干员", "Reclamation": "生息演算",
    "SSSCopilot": "保全派驻本地作业 filename", "ParadoxCopilot": "悖论模拟本地作业 filename",
    "VideoRecognition": "本地视频识别 filename", "Custom": "执行本机 MAA 资源节点 task_names",
}
OPERATIONS = {"Copilot": "maa_operation(action='run-copilot', stage=..., plan=...)",
              "SingleStep": "maa_operation(action='resume', run_id=..., plan=...)"}


def nodes(resource):
    root = Path(resource)
    names = set()
    for path in [root / "tasks.json", *(root / "tasks").rglob("*.json")]:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                names.update(k for k, v in data.items() if isinstance(v, dict) and not k.startswith("$"))
    return sorted(names)


def catalog(resource=None, query="", offset=0, limit=40):
    if not (0 <= offset and 1 <= limit <= 200):
        raise ValueError("offset 必须非负，limit 取 1 到 200")
    result = dict(daily_parts=DAILY_PARTS, drones=DRONES, queue=TYPES, operations=OPERATIONS,
                  protocol="https://docs.maa.plus/zh-cn/protocol/integration.html",
                  examples=[{"type":"Fight","params":{"stage":"1-7","times":3}},
                            {"type":"Award","params":{"award":True}}])
    if resource:
        matches = [n for n in nodes(resource) if query.casefold() in n.casefold()]
        result.update(node_count=len(matches), task_names=matches[offset:offset+limit],
                      next_offset=offset+limit if offset+limit < len(matches) else None)
    else:
        result["setup"] = "先绑定设备和 MAA 资源，才能检索本机 Custom 节点"
    return result


def _file(value, video=False):
    if not isinstance(value, str) or not value or ":" in value or value.startswith(("/", "\\")):
        raise ValueError("请使用项目内相对路径")
    path = (ROOT / value).resolve()
    allowed = {".mp4",".mkv",".avi",".mov"} if video else {".json"}
    if not path.is_relative_to(ROOT) or not path.is_file() or path.suffix.lower() not in allowed:
        raise ValueError("本地作业或视频文件不存在、越界或格式不符")
    return str(path)


def _positive(params, name, default=1):
    number = params.setdefault(name, default)
    if type(number) is not int or not 1 <= number <= 2147483647:
        raise ValueError(f"{name} 必须是正整数")


def compile_queue(spec, resource=None):
    if not isinstance(spec, dict) or set(spec) != {"tasks"} or not isinstance(spec["tasks"], list) or not spec["tasks"]:
        raise ValueError("请提供仅含非空 tasks 数组的 JSON")
    tasks = deepcopy(spec["tasks"])
    available = None
    for i, task in enumerate(tasks):
        if not isinstance(task, dict) or set(task) - {"name", "type", "params"}:
            raise ValueError("每项只接受 name、type、params")
        kind = task.get("type")
        if not isinstance(kind, str) or kind not in TYPES:
            raise ValueError(OPERATIONS.get(str(kind), "未知任务，请查看 maa_catalog"))
        name = task.setdefault("name", f"{i+1:02d} {kind}")
        if not isinstance(name, str) or not name.strip() or not name.isprintable() or "]" in name:
            raise ValueError("任务名必须可识别")
        p = task.setdefault("params", {})
        if not isinstance(p, dict) or p.get("enable", True) is not True:
            raise ValueError("params 必须为对象，未启用的任务请直接移除")
        # A queue controls game tasks only. File inputs are localized below.
        if {"account_name", "adb_path", "command", "shell", "script", "list"} & p.keys():
            raise ValueError("请使用当前账号、单份本地作业和游戏参数")
        for key in ("stone", "medicine", "expiring_medicine", "use_sanity_potion",
                    "report_to_penguin", "report_to_yituliu", "expedite", "invest_with_more_score"):
            if key in p and p[key] is not False and not (type(p[key]) is int and p[key] == 0):
                raise ValueError(f"队列不自动补充、加急或上报，请移除 {key}")
        if kind in ("Fight", "Recruit", "Infrast", "Mall", "Award", "StartUp"):
            if kind in ("Fight","Recruit"):
                _positive(p,"times")
                p.update(report_to_penguin=False, report_to_yituliu=False)
            if kind == "Fight":
                if not isinstance(p.get("stage"),str) or not p["stage"].strip():
                    raise ValueError("请填写代理关卡 stage")
                p.update(stone=0, medicine=0, expiring_medicine=0)
                p.setdefault("series",1)
            if kind == "Recruit":
                if not all(isinstance(p.get(k),list) and all(type(v) is int and 1 <= v <= 6 for v in p[k])
                           for k in ("select","confirm")):
                    raise ValueError("公招需明确 select 和 confirm 星级数组")
                p["expedite"] = False
            if kind == "Infrast" and not (isinstance(p.get("facility"),list) and p["facility"]):
                raise ValueError("基建请提供 facility 列表")
            if kind == "StartUp":
                p.setdefault("client_type","Official")
                p.setdefault("start_game_enabled",True)
            if kind == "Mall":
                p.setdefault("credit_fight",False)
                p.setdefault("shopping",False)
        if kind == "CloseDown":
            if i != len(tasks)-1:
                raise ValueError("关闭客户端应放在最后")
            p.setdefault("client_type","Official")
        if kind == "Roguelike":
            if not isinstance(p.get("theme"),str) or not p["theme"].strip():
                raise ValueError("请指定 MAA 集成战略主题 theme")
            _positive(p,"starts_count")
        if kind == "Custom":
            names = p.get("task_names")
            if not isinstance(names,list) or not names or not all(isinstance(n,str) and n for n in names):
                raise ValueError("请提供本地 MAA task_names 列表")
            if available is None:
                available = set(nodes(resource)) if resource else set()
            if set(names) - available:
                raise ValueError("未在本机资源中确认节点，请通过 maa_catalog 搜索")
        if kind in ("SSSCopilot","ParadoxCopilot","VideoRecognition") or (
                kind == "Infrast" and ("filename" in p or p.get("mode")==10000)):
            p["filename"] = _file(p.get("filename"),kind=="VideoRecognition")
            if kind == "SSSCopilot":
                _positive(p,"loop_times")
        elif "filename" in p:
            raise ValueError("此类任务不需要 filename")
    json.dumps(tasks,allow_nan=False)
    return {"tasks":tasks}


def dry_run(settings, compiled):
    RUNTIME.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=RUNTIME) as tmp:
        path = Path(tmp) / "queue.json"
        write_json(path, compiled)
        result = subprocess.run([str(settings.cli), "run", str(path), "--batch", "-p", settings.profile,
                                 "-a", settings.device, "--dry-run"], env=settings.cli_environment(),
                                capture_output=True, encoding="utf-8", errors="replace", timeout=90,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise ValueError("maa-cli 预检失败 " + (result.stderr or result.stdout)[-1200:])
    return {"preview_only":True, "maa_cli_parsed":True, **compiled}


def summary(log):
    """Capture each CLI task's own summary, including partial failures."""
    blocks = re.split(r"(?m)^Summary[ \t]*\r?$", log)
    if len(blocks) == 1:
        return []
    text = blocks[-1]
    return [{"name":name, "status":status.strip()} for name,status in
            re.findall(r"^\[([^\]\r\n]+)\][ \t]+([^\r\n]+)", text, re.MULTILINE)
            if not re.match(r"\d{4}-\d\d-\d\d ",name)]

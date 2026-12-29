"""Agent entry point for MuMu, MAA and BlackFlow. Python 3.11+."""
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import venv

ROOT = Path(__file__).resolve().parent
HOME = Path.home()
ARK = HOME / ".arkfast"
BUNDLED = ROOT / "runtime/python.exe"
PY = BUNDLED if BUNDLED.is_file() else ARK / "venv/Scripts/python.exe"
BF = ROOT / "blackflow"
LIVE = BF / "pilot_live/state/run_state.json"
LOCAL = ROOT / ".runtime"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
URL = "http://127.0.0.1:17317"
os.environ["PYTHONIOENCODING"] = "utf-8"
os.environ.update(ARKFAST_HOME=str(ARK), ARKFAST_PORT="17317", MAA_AGENT_RUNTIME_DIR=str(LOCAL),
                  MAA_STATE_DIR=str(LOCAL / "maa-state"))
os.environ.pop("ARKFAST_OFFLINE", None)
sys.dont_write_bytecode = True


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    Path(f.name).replace(path)


if PY == BUNDLED:
    os.environ.update(PYTHONNOUSERSITE="1", PYTHONUTF8="1")
    for key in ("PYTHONPATH", "PYTHONHOME"):
        os.environ.pop(key, None)
    try:
        options = read(LOCAL / "installed.json")
        for key in ("MAA_AGENT_CLI", "MAA_AGENT_DATA_DIR", "MAA_DATA_DIR", "MUMU_MANAGER"):
            if isinstance(options.get(key), str) and Path(options[key]).exists():
                os.environ.setdefault(key, options[key])
    except (AttributeError, OSError, ValueError):
        pass  # The setup shortcut can rebuild a damaged configuration.


def record_default():
    """Share only the local desktop's explicit manual-battle opt-in."""
    try:
        prefs = read(BF / "desktop_app/userdata/app_settings.json")
        return prefs.get("settings", {}).get("record") is True
    except (AttributeError, OSError, ValueError):
        return False


def first_file(*paths):
    return next((Path(p).resolve() for p in paths if p and Path(p).is_file()), None)


def maa_cli():
    return first_file(os.getenv("MAA_AGENT_CLI"), shutil.which("maa"),
                      HOME / "AppData/Local/Programs/maa-cli/maa.exe")


def manager():
    paths = [os.getenv("MUMU_MANAGER"), shutil.which("MuMuManager.exe")]
    for drive in "CDEFG":
        for folder in ("Program Files/Netease/MuMu/nx_main", "Program Files/Netease/MuMuPlayer-12.0/shell"):
            paths.append(Path(f"{drive}:/") / folder / "MuMuManager.exe")
    return first_file(*paths)


def devices(exe):
    raw = subprocess.check_output([exe, "info", "-v", "all"], timeout=20,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    data = json.loads(raw.decode("utf-8-sig", errors="replace"))
    return [data] if "index" in data else [v for v in data.values() if isinstance(v, dict) and "index" in v]


def setup(args):
    if os.name != "nt":
        raise SystemExit("MuMu 自动配置需要 Windows。离线 plan 和 consult 可直接运行。")
    exe = manager()
    config = read(ARK / "config.json")
    cli = maa_cli()
    data = Path(os.getenv("MAA_AGENT_DATA_DIR") or os.getenv("MAA_DATA_DIR") or HOME / "maa-cli/data")
    if not (data / "resource").exists() and cli:
        data = Path(subprocess.check_output([cli, "dir", "data"], text=True).strip())
    if args.install_core and not (data / "resource").exists():
        if not cli:
            raise ValueError("请先安装 maa-cli 或设置 MAA_AGENT_CLI")
        subprocess.run([cli, "install"], env=dict(os.environ, MAA_DATA_DIR=str(data)), check=True)
    roots = config.get("maa_resource") or []
    if isinstance(roots, str):
        roots = [roots]
    if args.resource:
        roots = [args.resource]
    else:
        roots = [*roots, data / "resource", "D:/maa/resource", "C:/maa/resource"]
    resource = next((Path(p).resolve() for p in roots if all((Path(p) / "PaddleOCR" / f).is_file()
                     for f in ("rec/keys.txt", "rec/inference.onnx", "det/inference.onnx"))), None)
    if not resource:
        raise SystemExit("缺少 MAA 识别资源，请安装 MaaCore 后指定 setup --resource 资源目录。")
    adb = first_file(args.adb, config.get("adb"), exe and exe.with_name("adb.exe"), shutil.which("adb"))
    if not adb:
        raise SystemExit("请指定 setup --adb 路径。")
    address = args.address or config.get("address")
    if args.index is not None and (not exe or args.address):
        raise ValueError("--index 需要 MuMuManager，不能与 --address 合用")
    if exe and not args.address and (args.index is not None or not address or args.launch):
        items = devices(exe)
        if args.index is not None:
            items = [v for v in items if str(v["index"]) == args.index]
        if len(items) != 1:
            raise SystemExit("请指定唯一的 --index，运行 MuMuManager.exe info -v all 查看实例。")
        index = str(items[0]["index"])
        if args.launch and not items[0].get("is_process_started"):
            subprocess.run([exe, "control", "-v", index, "launch"], check=True)
        for _ in range(60):
            item = next(v for v in devices(exe) if str(v["index"]) == index)
            if item.get("is_android_started") and item.get("adb_port"):
                address = "127.0.0.1:" + str(item["adb_port"])
                break
            if not args.launch:
                raise SystemExit("请先启动 MuMu，或用 setup --launch。")
            time.sleep(2)
        else:
            raise SystemExit("MuMu 启动超时")
    if not address:
        raise SystemExit("请指定 setup --address 127.0.0.1:端口")
    subprocess.run([adb, "connect", address], check=True, timeout=20)
    if subprocess.check_output([adb, "-s", address, "get-state"], timeout=10).strip() != b"device":
        raise SystemExit("ADB 尚未就绪")
    if not PY.exists():
        venv.EnvBuilder(with_pip=True).create(ARK / "venv")
    probe = [PY, "-c", "import maa, cv2, numpy, PIL, tkinter; from maa.controller import AdbController; "
             "from importlib.metadata import version; assert version('maafw').lower().removeprefix('v') == '5.14.3'"]
    if subprocess.run(probe, stderr=subprocess.DEVNULL).returncode:
        if PY == BUNDLED:
            raise SystemExit("安装目录里的运行环境不完整，请重新运行安装包。")
        subprocess.run([PY, "-m", "pip", "install", "-r", ROOT / "requirements.txt"], check=True)
        subprocess.run(probe, check=True)
    config.update(adb=str(adb), address=address, maa_resource=list(dict.fromkeys(
        [str(resource), *[str(p) for p in roots if Path(p).is_dir()]])))
    save(ARK / "config.json", config)
    save(LOCAL / "maa/profiles/default.json", {
        "connection": {"preset": "ADB", "adb_path": str(adb), "address": address, "config": "General"},
        "instance_options": {"touch_mode": "MaaTouch"}})
    save(LOCAL / "device.json", {"address": address, "data": str(data), "resource": str(resource)})
    print("MuMu", address, "MAA", cli or "未安装 maa-cli，日常和作业功能需要另装")
    print("识别资源", resource)


def api(command=None):
    body = command.encode() if command is not None else None
    with HTTP.open(URL + ("/run" if body else "/ping"), data=body, timeout=180 if body else 2) as r:
        return r.read().decode().strip()


def check_service():
    with HTTP.open(URL + "/identity", timeout=3) as response:
        try:
            info = json.loads(response.read())
        except ValueError:
            raise ValueError("端口被旧版识别服务占用，请确认其空闲后停止旧服务")
    if (info.get("offline") or info.get("address") != read(LOCAL / "device.json").get("address")
            or Path(info.get("root", "")).resolve() != ROOT):
        raise ValueError("识别服务来自其他目录或设备，已拒绝发送操作")


def service():
    try:
        status = api()
    except OSError:
        subprocess.run([PY, ROOT / "recognition/scripts/arkd.py", "spawn"], check=True)
        status = "starting"
    for _ in range(60):
        if status == "ready":
            return check_service()
        if status.startswith("error"):
            raise SystemExit(status)
        time.sleep(1)
        try:
            status = api()
        except OSError:
            continue
    raise SystemExit("请检查 ~/.arkfast/arkd.log 和 MuMu ADB 地址")


def plan(args):
    sys.path.insert(0, str(BF / "pilot_live"))
    from bfpilot import engine, parse, state, policy_nodes, policy_common, types as T
    if args.file:
        raw = sys.stdin.read() if str(args.file)=="-" else args.file.read_text(encoding="utf-8-sig")
    else:
        service()
        raw = api("see")
    page = parse.classify(parse.parse_see(raw))
    if page.kind != T.PageKind.MAP:
        raise SystemExit(f"当前页为 {page.kind.value}，请打开黑流路线图。")
    st = T.from_jsonable(T.RunState, read(LIVE)) if args.saved else T.RunState()
    if args.saved and (not LIVE.exists() or st.ended or st.run_id != read(LIVE).get("run_id")):
        raise SystemExit("没有可继续的本地存档")
    st.squad_name = args.squad or st.squad_name or "多边贸易分队"
    st.target_ending = args.ending or st.target_ending or "I"
    if args.operator:
        st.squad = [T.OperatorEntry(name=x.removesuffix(":2"), promoted=True if x.endswith(":2") else None)
                    for x in args.operator]
    if args.part:
        st.parts = [T.PartEntry(**item) for item in json.loads(args.part)]
    if args.relic:
        st.relics = args.relic
    state.observe(st, page, st.step + 1)
    pd = engine.load_pd()
    ctx = T.Ctx(st, T.PilotConfig(), pd, engine.load_kb(), step=st.step + 1, dry_run=True,
                vars=policy_common.derive_vars(st, page, pd))
    ctx.require_known_uses = True
    graph = {} if args.json else None
    packet = {} if args.command == "context" else None
    ctx.llm_active = packet is not None
    route, lines = policy_nodes.plan_for_display(page, ctx, graph_sink=graph, context_sink=packet)
    if packet is not None:
        from guide.decisions import decide, SYSTEM
        if not packet:
            raise ValueError("无法定位玩家，未生成可用的地图。")
        if args.llm in ("agent","local","responses"):
            from bfpilot.route_ballot import choose
            reply = choose(packet,lambda batch: decide(batch,args.llm,args.model,args.model_port))
            print(json.dumps(dict(preview_only=True,reply=reply),ensure_ascii=False))
        else:
            print(json.dumps(dict(packet,instructions=SYSTEM),ensure_ascii=False))
        return 0
    if args.json:
        from dataclasses import asdict
        print(json.dumps({"squad": st.squad_name, "ending": st.target_ending, "floor": st.floor,
                          "ap": st.ap, "roster_provided": bool(st.squad),
                          "route": asdict(route) if route else None, "explanation": lines, "graph":graph},
                         ensure_ascii=False))
        return 0 if route and route.end != "none" else 2
    print(st.squad_name, "结局", st.target_ending, "楼层", st.floor, "行动力", st.ap)
    if not st.squad:
        print("未提供阵容，按当前可见信息估算；可用 --operator 或 --saved 补充。")
    print("\n".join(lines))
    if not route or route.end == "none":
        raise SystemExit(2)


def review():
    """Never load the emulator or write back to the pilot when reviewing."""
    if not LIVE.exists() or not read(LIVE).get("run_id"):
        return {"available":False,"message":"没有本机探索记录。"}
    sys.path.insert(0,str(BF/"pilot_live"))
    from bfpilot import run_memory, types as T
    from guide.session_state import KEY,public
    st = T.from_jsonable(T.RunState,read(LIVE))
    return dict(available=True,run_id=st.run_id,floor=st.floor,step=st.step,squad=st.squad_name,
                ending=st.target_ending,ended=st.ended,model_session=public(st.flags.get(KEY)),
                feedback=run_memory.summary(st))


def daily_subset(spec):
    """Only select unmodified, ordered tasks from the bundled daily profile."""
    items = spec.get("tasks") if isinstance(spec, dict) else None
    if not isinstance(items, list) or not items or set(spec) != {"tasks"}:
        raise ValueError("请选择非空的日常任务子集")
    def canonical(task):
        return json.dumps(task, sort_keys=True)
    remaining = iter(read(ROOT / "tasks/daily.json")["tasks"])
    for task in items:
        if not any(canonical(task) == canonical(known) for known in remaining):
            raise ValueError("仅能按原顺序保留日常预设中的任务，不可添加、修改或重复")
    return spec


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    from guide.advice import register, run_cli
    register(sub)
    init = sub.add_parser("setup")
    for key in ("address", "index", "adb", "resource"):
        init.add_argument("--" + key)
    init.add_argument("--launch", action="store_true")
    init.add_argument("--install-core", action="store_true")
    init.add_argument("--doctor", action="store_true", help="配置后立即核验 MaaCore、资源和设备")
    for key in ("doctor", "see", "ui", "desktop", "verify", "navigate", "pause", "stop", "session"):
        sub.add_parser(key)
    resume_options = sub.add_parser("resume").add_mutually_exclusive_group()
    resume_options.add_argument("--skip-sent-charge", action="store_true",help="仅限普通急不可耐第 5 步已点击、未核实的暂停点，不重发。")
    resume_options.add_argument("--confirmed-skill-step",type=int,
        help="仅限玩家已确认上次技能实际放出的暂停战斗。填已确认的技能步骤编号。")
    daily = sub.add_parser("daily")
    daily.add_argument("--dry-run", action="store_true")
    daily.add_argument("--parts", nargs="+", help="startup base recruit friends shopping mail free_pull events awards")
    daily.add_argument("--stage", default="")
    daily.add_argument("--count", type=int, default=1)
    daily.add_argument("--recruit-times", type=int, default=4)
    daily.add_argument("--drones", default="Money")
    daily.add_argument("--buy-first", nargs="*")
    daily.add_argument("--blacklist", nargs="*")
    daily.add_argument("--reserve-max-credit", action="store_true")
    daily.add_argument("--only-buy-discount", action="store_true")
    daily.add_argument("--plan", action="store_true", help="仅生成 JSON，不需要安装 MAA")
    catalog = sub.add_parser("maa-catalog", help="列出 MAA 任务，检索当前资源的节点名")
    catalog.add_argument("query",nargs="?",default="")
    catalog.add_argument("--offset", type=int, default=0)
    catalog.add_argument("--limit", type=int, default=40)
    chores = sub.add_parser("chores")
    chores.add_argument("file", type=Path)
    chores.add_argument("--dry-run", action="store_true")
    sub.add_parser("ark").add_argument("script")
    sub.add_parser("consult").add_argument("terms", nargs="+")
    sub.add_parser("maa").add_argument("args", nargs=argparse.REMAINDER)
    fight = sub.add_parser("farm")
    fight.add_argument("stage")
    fight.add_argument("count", type=int)
    fight.add_argument("--dry-run", action="store_true")
    models=sub.add_parser("models",help="列出本机服务提供的模型 ID")
    models.add_argument("--port",type=int,default=11434)
    models.add_argument("--json",action="store_true")
    sub.add_parser("review",help="回看最近一局的决策、资源变化与未核实结果")
    sub.add_parser("audit",help="核对本局模型会话、宿主一致性及逐轮执行记录")
    query=sub.add_parser("decision",help="查看正在等待 Agent 答复的局面")
    query.add_argument("--wait",type=int,default=0)
    query.add_argument("--focus",action="store_true",help="精简事件和招募的历史信息")
    latency=sub.add_parser("latency",help="按页面核对识别、模型等待和执行时间")
    latency.add_argument("--steps",type=int,default=200)
    batch=sub.add_parser("choose-batch",help="本轮选择并核对确认，或执行同页买卖清单")
    batch.add_argument("id")
    batch.add_argument("choices",nargs="+")
    batch.add_argument("--reserve",type=int,default=0)
    search=sub.add_parser("find-recruits",help="在当前招募券内翻页查找干员，不招募")
    search.add_argument("id")
    search.add_argument("names",nargs="+")
    search.add_argument("--max-pages",type=int,default=4)
    search.add_argument("--direction", choices=("forward","back"), default="forward",
                        help="forward 继续往后找，back 往回找高星干员")
    boost=sub.add_parser("recruit-free-boost",help="查找并招募指定的零希望干员，消耗本次收藏品增益")
    boost.add_argument("id")
    boost.add_argument("name")
    boost.add_argument("--max-pages",type=int,default=4)
    choose=sub.add_parser("choose",help="只答复本轮候选编号")
    choose.add_argument("id")
    choose.add_argument("choice")
    choose.add_argument("--tool",help="使用 decision 本轮 tools 列出的工具")
    choose.add_argument("--wait",type=int,default=0)
    for action in (choose,batch,search,boost):
        action.add_argument("--why",required=True)
        action.add_argument("--cite",required=True,type=int)
        action.add_argument("--focus",action="store_true",help="精简下一轮事件和招募的历史信息")
    for cmd in ("plan", "start", "context"):
        p = sub.add_parser(cmd)
        p.add_argument("--squad")
        p.add_argument("--ending", choices=["I", "II", "III", "IV"])
        if cmd in ("start","context"):
            p.add_argument("--llm",choices=("agent","local","responses","rules"))
            p.add_argument("--model")
            p.add_argument("--model-port",type=int)
        if cmd in ("plan","context"):
            p.add_argument("--json", action="store_true")
            p.add_argument("--file", type=Path)
            p.add_argument("--saved", action="store_true")
            p.add_argument("--operator", action="append")
            p.add_argument("--part")
            p.add_argument("--relic", action="append")
        else:
            p.add_argument("--settings", type=Path)
    launch = sub.add_parser("launch")
    launch.add_argument("--package", default="com.hypergryph.arknights")
    flow = sub.add_parser("run")
    flow.add_argument("task", type=Path)
    flow.add_argument("--resume")
    flow.add_argument("--execute", action="store_true")
    sub.add_parser("status").add_argument("job")
    args = parser.parse_args()
    cmd = args.command
    if cmd == "maa-catalog":
        from maa_agent.queue import catalog
        print(json.dumps(catalog(read(LOCAL/"device.json").get("resource"),args.query,args.offset,args.limit),
                         ensure_ascii=False,indent=2))
        return
    if cmd == "daily":
        from maa_agent.daily_plan import build_daily
        daily_plan = build_daily(parts=args.parts,stage=args.stage,count=args.count,recruit_times=args.recruit_times,
                                 drones=args.drones,buy_first=args.buy_first,blacklist=args.blacklist,
                                 reserve_max_credit=args.reserve_max_credit,only_buy_discount=args.only_buy_discount)
        if args.plan:
            print(json.dumps(daily_plan,ensure_ascii=False,indent=2))
            return
    if cmd=="audit":
        from guide.audit import audit
        print(json.dumps(audit(ROOT),ensure_ascii=False))
        return
    if cmd=="models":
        from guide.model import list_models
        names=list_models(args.port)
        print(json.dumps(names,ensure_ascii=False) if args.json else ("\n".join(names) or "服务没有列出模型。"))
        return
    if cmd in ("start","context"):
        if args.model is not None:
            from guide.model import check_model
            args.model = check_model(args.model)
            if args.llm in ("agent","rules"):
                raise ValueError("要指定服务模型，请选 --llm local 或 --llm responses。宿主 Agent 在客户端里选模型。")
            if args.llm is None and not getattr(args,"settings",None):
                args.llm="local"
        if args.model_port is not None and not 1<=args.model_port<=65535:
            raise ValueError("端口必须在 1 到 65535 之间。")
        if args.llm in ("local","responses") and not args.model and not getattr(args,"settings",None):
            raise ValueError("请用 --model 指定模型 ID。可先运行 rhodes.py models 查询。")
    if cmd == "latency":
        from guide.latency import current
        print(json.dumps(current(ROOT,args.steps),ensure_ascii=False))
        return
    if cmd in ("decision","choose","choose-batch","find-recruits","recruit-free-boost"):
        from guide.decisions import turn
        from guide.game_tools import available, perform
        from guide.turn_view import focus
        if cmd=="decision":
            data = available(args.wait)
        elif cmd=="choose-batch":
            from guide.action_batch import execute
            data = execute(args.id,args.choices,args.why,args.cite,args.reserve)
        elif cmd=="find-recruits":
            from guide.recruit_scan import find
            data = find(args.id,args.names,args.why,args.cite,args.max_pages,direction=args.direction)
        elif cmd=="recruit-free-boost":
            from guide.recruit_scan import recruit_free_boost
            data = recruit_free_boost(args.id,args.name,args.why,args.cite,args.max_pages)
        elif args.tool:
            data = perform(args.id,args.tool,args.choice,args.why,args.cite,args.wait)
        else:
            data = turn(args.id,args.choice,args.why,args.cite,args.wait)
        if args.focus and cmd == "decision":
            data = focus(data)
        elif args.focus and "next" in data:
            data["next"] = focus(data["next"])
        print(json.dumps(data,ensure_ascii=False))
        return
    if cmd=="review":
        print(json.dumps(review(),ensure_ascii=False))
        return
    if cmd in ("ask","index","library","videos"):
        return run_cli(args)
    if cmd == "setup":
        setup(args)
        if not args.doctor:
            return
        cmd = "doctor"
    if cmd in ("verify", "consult"):
        return subprocess.call([sys.executable, "-B", "-X", "utf8", ROOT / (cmd + ".py"), *getattr(args, "terms", [])])
    if cmd in ("plan","context") and args.file:
        return plan(args)
    if cmd in ("pause", "session", "resume"):
        last = read(LOCAL / "last.json")
        folder = Path(last.get("session", "")).resolve()
        if folder.parent != BF / "desktop_app/userdata/sessions" or not folder.is_dir():
            raise ValueError("没有本项目的活动会话")
        live = read(LIVE)
        if cmd == "session":
            from guide.session_state import KEY,public
            print(json.dumps(dict(last,model_session=public(live.get("flags",{}).get(KEY)),state={k: live.get(k) for k in (
                "run_id","step","squad_name","target_ending","floor","ap","life","ingots","ended")}),
                ensure_ascii=False))
            return
        if cmd == "pause":
            (folder / "stop").touch()
            print("已请求暂停，等待当前动作结束后核对画面")
            return
        if not last.get("run_id") or live.get("run_id") != last["run_id"] or live.get("ended"):
            raise ValueError("探索已变化、结束或未完成交接，请先核对 session 与 see")
    if cmd == "status":
        from uuid import UUID
        job = read(LOCAL / "jobs" / UUID(args.job).hex / "status.json")
        print(json.dumps(job, ensure_ascii=False))
        return 0 if job else 2
    if cmd == "run":
        import harness
        spec = read(args.task)
        harness.validate(spec)
        if not args.execute:
            print(json.dumps(spec, ensure_ascii=False, indent=2))
            return 0
    device = read(LOCAL / "device.json")
    if not device or not PY.exists():
        raise SystemExit("请先运行 python rhodes.py setup --launch")
    if read(ARK / "config.json").get("address") != device["address"]:
        raise SystemExit("设备配置已变，请重新 setup 并重启识别服务")
    os.environ.update(MAA_CONFIG_DIR=str(LOCAL / "maa"), MAA_DATA_DIR=device["data"],
                      MAA_AGENT_CONFIG_DIR=str(LOCAL / "maa"), MAA_AGENT_DATA_DIR=device["data"],
                      MAA_AGENT_PROFILE="default", MAA_AGENT_USE_SANITY_POTION="0",
                      MAA_CACHE_DIR=str(LOCAL / "cache"), BLACKFLOW_MAA_RESOURCE=device["resource"])
    if cmd == "launch":
        import harness
        return harness.launch(read(ARK / "config.json")["adb"], device["address"], args.package)
    if cmd == "run":
        service()
        return harness.run(spec, api=api, save=save, folder=LOCAL / "jobs",
                           address=device["address"], resume=args.resume)
    if cmd in ("plan","context"):
        return plan(args)
    if cmd == "ui":
        service()
        sys.path.insert(0, str(BF / "desktop_app"))
        import home_nav
        from bfpilot import arkclient as client_api
        from recognition.scripts import arkd, ui_report
        page = home_nav.observe_page(client_api.ArkClient("live", client_api.T.LIVE_PORT, live_flag=True))
        resources = read(ARK / "config.json").get("maa_resource") or [device["resource"]]
        nodes = arkd.Nodes(resources if isinstance(resources, list) else [resources])
        print(json.dumps(ui_report.describe(page, home_nav, nodes), ensure_ascii=False))
        return 0
    if cmd in ("ark", "see", "stop"):
        from maa_agent.runner import device_lock
        from contextlib import nullcontext
        with device_lock() if cmd == "ark" else nullcontext():
            if cmd != "stop":
                service()
            else:
                check_service()
            out = api(getattr(args, "script", cmd))
        print(out)
        return int(out.startswith(("FAIL", "ERROR")) or "\nFAIL " in out)
    if cmd == "desktop":
        return subprocess.call([PY, "-B", "-X", "utf8", BF / "desktop_app/app.py"])
    if cmd in ("start", "navigate", "resume"):
        service()
        folder = BF / "desktop_app/userdata/sessions" / time.strftime("%Y%m%d-%H%M%S")
        extra = []
        if cmd == "resume":
            folder = Path(last["session"])
            extra = ["--expected-run-id", last["run_id"]]
            if args.confirmed_skill_step is not None:
                extra += ["--confirmed-skill-step",str(args.confirmed_skill_step)]
            if args.skip_sent_charge:
                extra.append("--skip-sent-charge")
        else:
            folder.mkdir(parents=True, exist_ok=False)
            if cmd == "start":
                if args.settings and not args.settings.is_file():
                    raise ValueError("找不到指定配置")
                settings = read(args.settings) if args.settings else {}
                if not isinstance(settings, dict):
                    raise ValueError("配置须为 JSON 对象")
                settings.setdefault("record", record_default())
                for key,value in (("llm_mode",args.llm),("llm_model",args.model),("llm_port",args.model_port)):
                    if value is not None:
                        settings[key] = value
                if args.model and settings.get("llm_mode") not in ("local","responses"):
                    settings["llm_mode"]="local"
                settings.setdefault("llm_mode","local" if settings.get("llm_model") else "agent")
                if args.squad:
                    settings["squad"] = args.squad
                if args.ending:
                    settings["ending"] = args.ending
                save(folder / "request.json", settings)
        return subprocess.call([PY, "-B", "-X", "utf8", BF / "desktop_app/session.py", cmd, folder, *extra])
    cli = maa_cli()
    if not cli:
        raise SystemExit("请安装 maa-cli 或设置 MAA_AGENT_CLI")
    if cmd in ("doctor", "maa"):
        return subprocess.call([PY, "-B", "-X", "utf8", "-m", "maa_agent",
                                *(args.args if cmd == "maa" else ["doctor"])], cwd=ROOT)
    if cmd == "daily":
        from uuid import uuid4
        task = LOCAL / "tasks" / f"{uuid4().hex}.json"
        save(task, daily_plan)
    if cmd == "chores":
        from uuid import uuid4
        task = LOCAL / "tasks" / f"{uuid4().hex}.json"
        save(task, daily_subset(read(args.file)))
    if cmd == "farm":
        if args.count < 1 or not re.fullmatch(r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)+",args.stage):
            parser.error("请指定关卡及正整数次数")
        task = LOCAL / "tasks" / f"{args.stage}-{args.count}.json"
        save(task, {"tasks": [{"type": "Fight", "params": {
            "stage": args.stage, "times": args.count, "series": 1, "medicine": 0, "expiring_medicine": 0,
            "stone": 0, "report_to_penguin": False, "report_to_yituliu": False}}]})
    from maa_agent.runner import device_lock
    command = [cli, "run", task, "--batch", "-v", "-p", "default", "-a", device["address"]]
    if args.dry_run:
        return subprocess.call([*command, "--dry-run"])
    with device_lock():
        return subprocess.call(command)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError, subprocess.SubprocessError, re.error) as exc:
        print(json.dumps({"error": str(exc), "next": "inspect_before_retry"}, ensure_ascii=False), file=sys.stderr)
        sys.exit(2)


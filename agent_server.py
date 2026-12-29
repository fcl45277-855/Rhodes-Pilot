"""Optional local MCP stdio server. All game actions go through rhodes.py."""
from pathlib import Path
from functools import wraps
import json
import os
import re
import subprocess
import sys
import time
from typing import Literal
from uuid import uuid4

from mcp.server.fastmcp import FastMCP, Image
from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_json

from rhodes import ROOT, LOCAL, LIVE, read, save

server = FastMCP("Rhodes Pilot", instructions=(
    "日常先用 connect_maa 和 maa_catalog 了解本机能力，整套或自选用 maa_daily，其他 MAA 任务用 maa_queue。"
    "先预览，执行时传 execute=true。等 job_status 返回 run_id 后用 maa_operation 的 poll 检查子任务与画面。"
    "接管前用 decision_status 检查会话绑定。黑流默认由你决策。优先复用返回的 next，缺少本轮请求时用 game_actions 等待。"
    "同页购买或匹配确认用 call_game_batch，其余用 call_game_action 提交本轮工具名和编号并传 wait_seconds=15。"
    "用 audit_run 或 job_status 核对执行结果，没收到请求时不能猜选项。"
    "查攻略先用 ask_guide。结合返回的资料和当前局面回答，用 [编号] 注明出处。"
    "问打法不代表授权操作。执行任务前先看画面，核对游戏结算后才能报告通关。"
    "页面看不清、玩家接管或资源不足时暂停。不自动放弃、付费或重发结果不明的动作。"))
Ending = Literal["I", "II", "III", "IV"]
JOBS = LOCAL / "mcp"


def _turn_tool(fn):
    """Keep dictionary results for Python. Send the same JSON without MCP's nested indentation."""
    @wraps(fn)
    def wire(*args, **kwargs):
        return to_json(fn(*args, **kwargs), fallback=str).decode("utf8")
    server.tool(structured_output=False)(wire)
    return fn


def _first_turn(process, old_id):
    """A pilot may be blocked on its first request before the launch grace period ends."""
    from guide import game_tools, session_state, turn_view
    deadline = time.monotonic() + 4
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            process.wait(min(.05, remaining))
            return None
        except subprocess.TimeoutExpired:
            pass
        try:
            request = game_tools.available()
            if (not request.get("waiting") or request["id"] == old_id or request.get("preview_only")):
                continue
            state = read(LIVE)
            active = state.get("flags", {}).get(session_state.KEY) or {}
            session = request.get("session") or {}
            session_state.check(active, state.get("run_id"))
            if (active["mode"] == "agent" and active["host"] == session_state.host_stamp(active["id"])
                    and not state.get("ended") and request.get("run_id")
                    and request["run_id"] == state.get("run_id") == session.get("run_id")
                    and session.get("id") and session["id"] == active.get("id")):
                return turn_view.compact(request)
            # The first step may not have been checkpointed yet. Do not
            # attribute a different game's turn to this job.
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            # Preserve the job receipt even on an unreadable or foreign turn.
            return None
    return None


def invoke(*args):
    """Start a traceable CLI process. Long tasks keep running independently of the stdio loop."""
    key = uuid4().hex
    folder = JOBS / key
    folder.mkdir(parents=True)
    save(folder / "request.json", list(args))
    launch = args[0] in ("start", "resume")
    if launch:
        from guide.decisions import folder as mailbox
        try:
            old_id = read(mailbox() / "current.json").get("id")
        except (ValueError, OSError, AttributeError):
            old_id = None
    with (folder / "output.log").open("wb") as log:
        p = subprocess.Popen([sys.executable, "-u", "-B", "-X", "utf8", str(ROOT / "agent_worker.py"), key],
                             cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if launch:
        first = _first_turn(p, old_id)
        result = job_status(key)
        if first and result["exit_code"] is None:
            result["next"] = first
        return result
    try:
        p.wait(4)
    except subprocess.TimeoutExpired:
        pass
    return job_status(key)


@server.tool()
def job_status(job_id: str) -> dict:
    """Read one MCP process trace. If the worker was interrupted, inspect the screen before acting again."""
    if not re.fullmatch("[a-f0-9]{32}", job_id):
        raise ValueError("Invalid job id")
    folder = JOBS / job_id
    if not (folder / "request.json").is_file():
        raise ValueError("Unknown job")
    with (folder / "output.log").open("rb") as f:
        if read(folder / "request.json")[0] not in ("context","plan"):
            f.seek(max(0, os.fstat(f.fileno()).st_size - 32000))
        output = f.read().decode("utf-8", "replace")
    info = read(folder / "result.json")
    result = {"job_id": job_id, "executor": info.get("executor", "pending_or_interrupted"),
              "exit_code": info.get("exit_code"), "output": output}
    if info and read(folder / "request.json")[0] == "maa":
        try:
            report = json.loads(output)
            if isinstance(report,dict):
                result["maa"] = report
                if report.get("run_id"):
                    result["run_id"] = report["run_id"]
        except ValueError:
            pass  # Keep the original CLI diagnostics.
    return result


@server.tool()
def game_frame() -> Image:
    """Read one current MuMu frame through the project's bound recognition service. No input."""
    from rhodes import api,check_service
    check_service()
    raw = api("shot")
    found = re.search(r"shot\s+(.+?\.(?:jpg|png))(?=\s|$)",raw)
    if not found:
        raise ValueError("识别服务没有返回画面。")
    path = Path(found[1]).resolve(strict=True)
    if path.parent != (Path.home()/".arkfast"/"shots").resolve() or path.stat().st_size > 8000000:
        raise ValueError("截图位置或大小异常。")
    return Image(data=path.read_bytes(),format="jpeg" if path.suffix==".jpg" else "png")


@server.tool()
def inspect_game(mode: Literal["see","ui","doctor","session","verify"]="see") -> dict:
    """Read the scene, diagnostics, run or release status. Use ui to identify a screen, see OCR,
    MAA hints and the next navigation step. Hints are observations only. Use blackflow(navigate)
    to reach the theme hub. Wait for the player on protected screens."""
    return invoke(mode)


@server.tool()
def connect_mumu(index: int | None = None, launch_game: bool = False) -> dict:
    """Configure and launch MuMu, installing missing Python dependencies. launch_game only after setup."""
    if launch_game:
        if index is not None:
            raise ValueError("Run setup separately to select an instance")
        return invoke("launch")
    return invoke("setup", "--launch", *(["--index", str(index)] if index is not None else []))


@server.tool()
def consult_guide(keyword: str) -> dict:
    """Search the offline BlackFlow handbook and source notes for a Chinese term."""
    return invoke("consult", "--", keyword)


@server.tool()
def ask_guide(question: str, squad: str | None=None, ending: Ending | None=None, floor: int | None=None,
              operators: list[str] | None=None, parts: list[str] | None=None, relics: list[str] | None=None,
              cash: int | None=None, price: int | None=None, moves: int | None=None, saved: bool=False) -> dict:
    """Read-only. Return evidence and a grounded prompt directly. Cite sources by number. Only use saved for a verified local run."""
    from guide.advice import ask, saved_options
    options=dict(squad=squad, ending=ending, floor=floor, operators=operators, parts=parts,
                 relics=relics, cash=cash, price=price, moves=moves)
    context=saved_options() if saved else {}
    return ask(question, **(context | {k:v for k,v in options.items() if v is not None}))


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    uses_left: int | None = Field(default=None, ge=0)
    value: int | None = None


@server.tool()
def plan_route(source: Literal["live","saved","map1","map6"]="live", squad: str | None=None,
               ending: Ending | None=None, operators: list[str] | None=None,
               parts: list[Part] | None=None, relics: list[str] | None=None,
               full_context: bool=False) -> dict:
    """Read-only. Set full_context for the entire map, effects, routes and citations. saved uses live view + run. 塔露拉:2 means elite 2."""
    args = ["context" if full_context else "plan", "--json"]
    if source in ("map1","map6"):
        args.extend(["--file", f"examples/{source}.txt"])
    if source == "saved":
        args.append("--saved")
    if squad:
        args.append("--squad=" + squad)
    if ending:
        args.extend(["--ending", ending])
    for op in operators or []:
        args.append("--operator=" + op)
    for relic in relics or []:
        args.append("--relic=" + relic)
    if parts is not None:
        args.extend(["--part", json.dumps([p.model_dump() for p in parts], ensure_ascii=False)])
    return invoke(*args)


@server.tool()
def list_decision_models(port: int=11434) -> dict:
    """List exact IDs offered by the local model endpoint. No prompt is sent."""
    from guide.model import list_models
    return {"port":port,"models":list_models(port)}


@_turn_tool
def blackflow(action: Literal["navigate","start","pause","resume"], squad: str="文明开化分队",
              ending: Ending="I", difficulty: str="auto", bank: Literal["guide","reserve","off"]="guide",
              auto_replay: bool=True, record: bool | None=None,
              llm_mode: Literal["agent","local","responses","rules"] | None=None,llm_model: str="",llm_port: int=11434) -> dict:
    """navigate opens the BlackFlow hub from the MuMu launcher or an in-game screen, without starting a run.
    Use inspect_game(mode='ui') to preview. start navigates then binds one model per exploration.
    Use responses for server-side continuity, local for chat, or agent for the current host."""
    if action != "start":
        if llm_mode is not None or llm_model:
            raise ValueError("请在开局时选择模型，恢复时自动沿用原会话。")
        return invoke(action)
    llm_mode = llm_mode or ("local" if llm_model else "agent")
    if llm_mode in ("local","responses"):
        from guide.model import check_model
        llm_model = check_model(llm_model)
        if not 1<=llm_port<=65535:
            raise ValueError("请检查模型端口。")
    elif llm_model:
        raise ValueError("指定服务模型时请用 local 或 responses。")
    spec = LOCAL / "requests" / (uuid4().hex + ".json")
    save(spec, dict(squad=squad, ending=ending, difficulty=difficulty, bank_mode=bank,
                    angelina_f1_auto=auto_replay, llm_mode=llm_mode,llm_model=llm_model,llm_port=llm_port,
                    **({} if record is None else {"record": record})))
    return invoke("start", "--settings", str(spec))


@server.tool()
def resume_sent_charge() -> dict:
    """Resume only the paused, authorized ordinary 急不可耐 replay after the first 褐果 tap was sent.
    Verify the screen first. Rechecks battle, tiles, facing and clock. Never repeats the tap or reports it confirmed."""
    return invoke("resume","--skip-sent-charge")


@server.tool()
def decision_status() -> dict:
    """Inspect the saved controller and this MCP client's binding without touching MuMu or claiming a turn."""
    from guide import session_state as sessions
    state = read(LIVE)
    session = state.get("flags", {}).get(sessions.KEY)
    if not session:
        return {"binding":"no_session"}
    sessions.check(session,state.get("run_id"))
    stamp = sessions.host_stamp(session["id"])
    if session["mode"] != "agent":
        binding = "provider"
    elif not session.get("host"):
        binding = "unbound"
    elif not stamp:
        binding = "missing_thread"
    elif stamp != session["host"]:
        binding = "different_thread"
    else:
        binding = "matched"
    return dict(binding=binding, session=sessions.public(session), ended=bool(state.get("ended")),
                floor=state.get("floor"), ending=state.get("target_ending"), page=state.get("last_page_kind"),
                running=bool(read(LOCAL / "last.json").get("running")),
                model_source="host" if session["mode"]=="agent" else "configured")


@server.tool()
def game_latency(steps: int=200) -> dict:
    """Read pilot latency by screen (milliseconds, median/p95, 1–5000 steps). Separates device, request and host wait. No game input."""
    from guide.latency import current
    return current(ROOT, steps)


@_turn_tool
def game_actions(wait_seconds: int=0, focus: bool=False) -> dict:
    """Read this turn, costs, choices and evidence. focus shortens history for events and recruitment only. Apply view.defaults. pending_decision returns the full copy. Wait 0–30s."""
    from guide.game_tools import available
    from guide import turn_view
    return (turn_view.focus if focus else turn_view.compact)(available(wait_seconds))


@_turn_tool
def call_game_action(id: str, tool: str, choice: str, why: str, cite: int, wait_seconds: int=0, focus: bool=False) -> dict:
    """Choose once. The pilot verifies matching event, recruitment and trade confirmations. Check next or audit_run. focus shortens event or recruitment results."""
    from guide.game_tools import perform
    from guide import turn_view
    accepted = perform(id,tool,choice,why,cite,wait_seconds)
    if "next" in accepted:
        accepted["next"] = (turn_view.focus if focus else turn_view.compact)(accepted["next"])
    return accepted


@_turn_tool
def find_recruits(id: str, names: list[str], why: str, cite: int, max_pages: int=4, focus: bool=True, direction: str="forward") -> dict:
    """Scan up to 6 pages of the current recruit list. Use direction='back' to return toward higher rarities. Stops on named or temporary cards, ambiguity, repeated page or change. No recruitment or hope spent. Choose from next."""
    from guide.recruit_scan import find
    from guide import turn_view
    result = find(id,names,why,cite,max_pages,direction=direction)
    result["next"] = (turn_view.focus if focus else turn_view.compact)(result["next"])
    return result


@_turn_tool
def recruit_free_boost(id: str, name: str, why: str, cite: int, max_pages: int=4, focus: bool=True) -> dict:
    """Search and commit the named operator on a collectible boost voucher only. Consumes this boost, never spends hope. Stops on unexpected feedback. Verify the result in next."""
    from guide import recruit_scan, turn_view
    result = recruit_scan.recruit_free_boost(id,name,why,cite,max_pages)
    result["next"] = (turn_view.focus if focus else turn_view.compact)(result["next"])
    return result


@_turn_tool
def call_game_batch(id: str, choices: list[str], why: str, cite: int, reserve: int=0, focus: bool=False) -> dict:
    """Submit same-page buy or sell IDs together with an ingot reserve, or one event, node or recruit ID and its matching confirmation. Check feedback. Never retry uncertain actions."""
    from guide.action_batch import execute
    from guide import turn_view
    result = execute(id, choices, why, cite, reserve)
    result["next"] = (turn_view.focus if focus else turn_view.compact)(result["next"])
    return result


@_turn_tool
def pending_decision(wait_seconds: int=0) -> dict:
    """Read one current request including map, inventory, alternatives and numbered evidence."""
    from guide.decisions import pending
    return pending(wait_seconds)


@_turn_tool
def answer_decision(id: str, choice: str, why: str, cite: int, wait_seconds: int=0) -> dict:
    """Choose exactly one listed option or STOP. Give a short reason and a 1-based reference number."""
    from guide.decisions import turn
    return turn(id,choice,why,cite,wait_seconds)


@server.tool()
def audit_run() -> dict:
    """Check conversation continuity and execution evidence for this exploration without contacting MuMu."""
    from guide.audit import audit
    return audit(ROOT)


@server.tool()
def review_run() -> dict:
    """Review recent observations and costs without launching or interacting with the game."""
    from rhodes import review
    return review()


@server.tool()
def connect_maa(index: int | None=None, launch: bool=False, install_core: bool=False) -> dict:
    """Check configured maa-cli, MaaCore, resources, ADB and OCR. No game tasks.
    Set index to bind a specific running MuMu, launch to start it, install_core to install a missing core.
    These options run local setup before the checks. Poll job_status when pending."""
    if index is None and not launch and not install_core:
        return invoke("doctor")
    if index is not None and index < 0:
        raise ValueError("MuMu index must be nonnegative")
    args = ["setup","--doctor"]
    if index is not None:
        args.extend(["--index",str(index)])
    if launch:
        args.append("--launch")
    if install_core:
        args.append("--install-core")
    return invoke(*args)


@server.tool()
def maa_catalog(query: str="", offset: int=0, limit: int=40) -> dict:
    """List daily parts, supported tasks, advanced operations and searchable local Custom task_names.
    Use the next_offset page with the same query. Read-only, works without a running device."""
    from maa_agent.queue import catalog
    return catalog(read(LOCAL/"device.json").get("resource"), query, offset, limit)


def _queue(spec, execute, check_cli, timeout):
    from maa_agent.queue import compile_queue
    if not 1 <= timeout <= 86400:
        raise ValueError("timeout 应为 1 到 86400 秒")
    compiled = compile_queue(spec,read(LOCAL/"device.json").get("resource"))
    if not execute and not check_cli:
        return {"preview_only":True,"maa_cli_parsed":False,**compiled}
    path = LOCAL / "requests" / (uuid4().hex + ".json")
    save(path,spec)
    args = ["maa","queue",str(path),"--timeout",str(timeout)]
    if execute:
        args.append("--execute")
    return invoke(*args)


@server.tool()
def maa_daily(parts: list[str] | None=None, stage: str="", count: int=1, recruit_times: int=4,
              drones: str="Money", buy_first: list[str] | None=None, blacklist: list[str] | None=None,
              reserve_max_credit: bool=False, only_buy_discount: bool=False, execute: bool=False,
              check_cli: bool=False, timeout: int=3600) -> dict:
    """Preview or perform all daily chores in one ordered queue. Select only the parts requested:
    startup, base, recruit, friends, shopping, mail, free_pull (free limited pull), events, awards.
    Default all, no fights unless stage specified. No refills. Set check_cli for a real dry run.
    Set execute only when authorized. Poll job_status for run_id, then maa_operation(action='poll')."""
    from maa_agent.daily_plan import build_daily
    spec = build_daily(parts=parts,stage=stage,count=count,recruit_times=recruit_times,drones=drones,
                       buy_first=buy_first,blacklist=blacklist,reserve_max_credit=reserve_max_credit,
                       only_buy_discount=only_buy_discount)
    return _queue(spec,execute,check_cli,timeout)


@server.tool()
def maa_queue(tasks: list[dict], execute: bool=False, check_cli: bool=False, timeout: int=3600) -> dict:
    """Compose native MAA tasks in order. Each item has type, optional name and params object.
    Example [{"type":"Fight","params":{"stage":"1-7","times":3}},{"type":"Award"}].
    Call maa_catalog for types and local Custom nodes. File inputs must be project-relative.
    Preview by default. check_cli tests the local MAA parser. execute submits an authorized queue.
    Poll job_status for run_id then maa_operation(action='poll',run_id=...). Never blindly resubmit."""
    return _queue({"tasks":tasks},execute,check_cli,timeout)


@server.tool()
def maa_task(task: Literal["daily","farm"], stage: str="", count: int=1, execute: bool=False) -> dict:
    """Preview or explicitly launch standard CN daily chores or repeat a cleared stage without refills."""
    if task == "farm" and not re.fullmatch("[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)+",stage):
        raise ValueError("Specify a stage code")
    args = [task] if task == "daily" else [task, stage, str(count)]
    if task == "daily" and (stage or count != 1):
        return maa_daily(stage=stage,count=count,execute=execute,check_cli=True)
    if not execute:
        args.append("--dry-run")
    return invoke(*args)


@server.tool()
def maa_operation(action: Literal["observe","home","stage","annihilation","run-copilot",
                                "poll","verify","cancel","resume","exit-battle"],
                  stage: str="", run_id: str="", plan: str="", expected_kills: int=400,
                  execute: bool=False, observe: bool=False, confirm_abandon: bool=False) -> dict:
    """Observe/verify, navigate or use a local JSON plan with MAA. For poll/cancel/resume use MAA run_id.
    Changes require execute=true. For run-copilot give the expected stage, for resume a JSON action list.
    Plan files must be under the project root. poll accepts observe=true for a current screenshot analysis.
    Cancel stops the executor only. exit-battle requires a player request and confirm_abandon=true.
    Confirm game results separately."""
    if not 1 <= expected_kills <= 9999:
        raise ValueError("请核对目标击杀数。")
    if action in ("stage","annihilation","run-copilot") and not re.fullmatch(
            r"[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff ·-]{0,79}",stage):
        raise ValueError("缺少有效关卡名。")
    if (action in ("poll","cancel","resume") or run_id) and not re.fullmatch("[a-f0-9]{32}",run_id):
        raise ValueError("请提供 MAA 的 run_id。")
    args = ["maa",action]
    if action in ("run-copilot","resume"):
        file = (ROOT/plan).resolve()
        if not file.is_relative_to(ROOT) or file.suffix.lower() != ".json" or not file.is_file():
            raise ValueError("请指定项目内的 JSON 作业。")
        args += [str(file)] if action=="run-copilot" else ["--parent",run_id,"--actions",str(file)]
    if action=="stage":
        args.append(stage)
    if action in ("annihilation","run-copilot"):
        args += ["--expected-stage",stage]
    if action in ("verify","run-copilot"):
        args += ["--expected-kills",str(expected_kills)]
    if action in ("poll","cancel"):
        args.append(run_id)
    if action == "poll" and observe:
        args.append("--observe")
    if action == "exit-battle":
        if execute and not confirm_abandon:
            raise ValueError("退出会放弃作战，需要玩家明确要求")
        if run_id:
            args += ["--run-id",run_id]
        if stage:
            if not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+",stage):
                raise ValueError("请提供关卡编号")
            args += ["--expected-stage",stage]
    if action not in ("observe","verify","poll") and not execute:
        return {"preview_only":True,"operation":args}
    return invoke(*args)


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    before: str
    expect: str
    timeout: int = Field(default=15, ge=1, le=180)


@server.tool()
def workflow(steps: list[Step], execute: bool=False, resume: str | None=None) -> dict:
    """Validate or execute bounded UI steps. Resume with inner harness id and identical steps, NOT MCP job_id."""
    import harness
    spec = {"steps": [s.model_dump() for s in steps]}
    harness.validate(spec)
    path = LOCAL / "requests" / (uuid4().hex + ".json")
    save(path, spec)
    args = ["run", str(path)]
    if execute:
        args.append("--execute")
    if resume:
        args.append("--resume=" + resume)
    return invoke(*args)


if __name__ == "__main__":
    server.run(transport="stdio")

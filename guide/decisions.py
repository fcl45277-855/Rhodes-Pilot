"""One outstanding choice per game. A reply can never supply a tap or a script."""
from pathlib import Path
from contextvars import ContextVar
import json
import os
import re
import time
from uuid import uuid4

from .model import complete, respond
from ._handoff import publication_wait
from . import session_state as sessions
from .search import ROOT

SYSTEM = (Path(__file__).parent/"prompts/decision.md").read_text(encoding="utf-8-sig")

# Monotonic times scoped to this pilot step. Never include timing in the
# signed choice, the model prompt or the persisted game state.
step_times = ContextVar("pilot_step_times", default=None)
_accepted_turn = ContextVar("pilot_accepted_turn", default=None)


def folder():
    return Path(os.environ.get("RHODES_LLM_DIR") or ROOT/".runtime/decisions")


def write(path, data):
    temp = path.with_name(uuid4().hex+".tmp")
    temp.write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    # A concurrent UI read can momentarily deny replacement on Windows.
    # Retry only publication of this pointer, never a submitted choice.
    for attempt in range(5):
        try:
            temp.replace(path)
            return
        except PermissionError:
            if path.name != "current.json" or attempt == 4:
                raise
            time.sleep(0.015 * (attempt + 1))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def stopped():
    signal = os.environ.get("RHODES_LLM_STOP")
    return bool(signal and Path(signal).exists())


def validate(packet, reply):
    if not isinstance(reply,dict) or set(reply)!={"choice","why","cite"}:
        raise ValueError("答复只接受 choice、why 和 cite。")
    if reply["choice"] not in ["STOP",*(x["id"] for x in packet["choices"])]:
        raise ValueError("这个编号不在本轮候选里。")
    why = reply["why"]
    if not isinstance(why,str) or not 1 <= len(why.strip()) <= 400 or not why.isprintable():
        raise ValueError("请用一行文字说明理由，最多 400 字。")
    if type(reply["cite"]) is not int or not 1 <= reply["cite"] <= len(packet["evidence"]):
        raise ValueError("引用编号超出本轮资料范围。")
    return reply


def current(*, unanswered=False):
    root = folder()
    index = root/"current.json"
    # Windows can briefly deny opening the index during handoff. Re-read
    # the pointer only, never resubmit the previous decision.
    for attempt in range(4):
        try:
            token = load(index)["id"]
            break
        except FileNotFoundError:
            return None
        except PermissionError:
            if attempt == 3:
                raise
            time.sleep(0.025)
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("会话编号无效。")
    p = root/token
    if (p/"closed.json").exists() or (unanswered and (p/"reply.json").exists()):
        return None
    request = load(p/"request.json")
    if time.time() >= request["expires"] or request["id"]!=token:
        return None
    return request


def finish_wait(reason):
    """Wake just the submitting client when this pilot will not ask for a while.

    A notification is never a reply, a completion receipt or a stop signal.
    The read-only battle watcher can run on and publish another turn later.
    """
    path = _accepted_turn.get()
    if path is None or reason not in ("player_battle", "session_returned"):
        return
    _accepted_turn.set(None)
    try:
        write(path/"idle.json", {"id": path.name, "reason": reason})
    except OSError:
        pass  # The client still has its normal bounded timeout.


def _idle_result(path):
    try:
        if path is None or not path.is_file():
            return None
        data = load(path)
        if (isinstance(data, dict) and data.get("id") == path.parent.name
                and data.get("reason") in ("player_battle", "session_returned")):
            return {"waiting": False, "reason": data["reason"]}
    except (ValueError, OSError):
        pass
    return None


def pending(wait_seconds=0, *, after=None):
    """Wait in one local call. An accepted or expired response never gets replayed."""
    if type(wait_seconds) is not int or not 0<=wait_seconds<=30:
        raise ValueError("等待时间为 0 到 30 秒。")
    start = time.monotonic()
    deadline = start+wait_seconds
    idle = folder()/after/"idle.json" if (wait_seconds and isinstance(after, str)
                                         and re.fullmatch("[0-9a-f]{32}", after)) else None
    with publication_wait(folder() if wait_seconds else None) as pause:
        while True:
            request = current(unanswered=True)
            if request and request["mode"]=="agent" and not (folder()/request["id"]/"reply.json").exists():
                owner = request.pop("_host",None)
                stamp = sessions.host_stamp(request["session"]["id"]) if owner else None
                if owner and not stamp:
                    raise ValueError("MCP 未收到当前对话标识。请在原对话启动继承 CODEX_THREAD_ID 的项目客户端。")
                if owner and stamp!=owner:
                    raise ValueError("这局已由另一个 Codex 对话接管。请回到原对话继续。")
                return dict(request,waiting=True)
            if idle is not None and (notice := _idle_result(idle)):
                return notice
            left = deadline-time.monotonic()
            if left<=0 or stopped():
                return {"waiting":False}
            pause(min(.06, left), .018 if time.monotonic()-start < 4 else .06)


def turn(token, choice, why, cite, wait_seconds=0):
    if type(wait_seconds) is not int or not 0<=wait_seconds<=30:
        raise ValueError("等待时间为 0 到 30 秒。")
    accepted = answer(token,choice,why,cite)
    if not wait_seconds or choice=="STOP" or accepted["preview_only"]:
        return accepted
    return dict(accepted, next=pending(wait_seconds, after=token))


def answer(token, choice, why, cite, *, tool=None):
    req = pending()
    if not req["waiting"] or req["id"]!=token or stopped():
        raise ValueError("这一轮已经结束、已答复或编号不匹配。请重新读 decision。")
    if tool is not None:
        from .game_tools import catalog
        if not isinstance(tool,str) or choice not in catalog(req).get(tool, ()):
            raise ValueError("工具与本轮操作编号不匹配。")
    reply = validate(req,dict(choice=choice,why=why,cite=cite))
    path = folder()/token
    try:
        with (path/"claimed").open("x",encoding="utf-8") as claim:
            if req.get("session"):
                claim.write(sessions.host_stamp(req["session"]["id"]) or "")
        write(path/"reply.json",reply)
    except FileExistsError as exc:
        raise ValueError("本轮已收到答复。") from exc
    return {"accepted":True,"id":token,"choice":choice,"preview_only":req["preview_only"]}


def decide(packet, mode=None, model=None, port=None, timeout=300, *, session=None):
    if session is not None:
        if packet["preview_only"]:
            raise ValueError("离线推演不能续用实机模型会话。")
        sessions.check(session,packet.get("run_id"))
        mode,model,port = session["mode"],session["model"],session["port"]
        packet = dict(packet,session=dict(sessions.public(session),turn=session["turns"]+1))
        if mode=="agent":
            packet["session"]["recent_messages"] = session["history"]
    else:
        mode = mode or os.environ.get("RHODES_LLM_MODE")
        model = model or os.environ.get("RHODES_LLM_MODEL")
        port = port if port is not None else os.environ.get("RHODES_LLM_PORT",11434)
    if mode not in sessions.MODES or not packet["evidence"] or not packet["choices"]:
        raise ValueError("缺少模型、可选方案或攻略依据，未操作。")
    if not packet["preview_only"] and packet.get("blocking"):
        raise ValueError("需要补读："+"、".join(packet["blocking"]))
    instructions = SYSTEM
    if mode in sessions.MODES:
        from . import agent_view
        packet = agent_view.prepare(packet)
        instructions += agent_view.PROMPT
    root = folder()
    if current():
        raise ValueError("还有一轮在等答复。请先查看 decision。")
    token = uuid4().hex
    path = root/token
    path.mkdir(parents=True)
    request = dict(packet,id=token,mode=mode,expires=time.time()+timeout,instructions=instructions)
    if session:
        if session.get("host"):
            request["_host"] = session["host"]
        print(f"模型会话 {session['id']} · {mode} · {model or '宿主 Agent'} · 第 {session['turns']+1} 轮",flush=True)
    write(path/"request.json",request)
    write(root/"current.json",{"id":token})
    times = step_times.get()
    published = time.perf_counter()
    if times is not None:
        times.setdefault("published", published)
    result = response_id = owner = None
    tool_state = {"call_id":(session or {}).get("pending_call_id")}
    try:
        def check():
            if stopped() or time.time()>=request["expires"] or load(root/"current.json")["id"]!=token:
                raise ValueError("等待已取消、超时或页面请求已更新。")
        check()
        print(f"等待模型决策 {token} · {packet['task']}",flush=True)
        if mode=="agent":
            inbox = path/"reply.json"
            next_check = time.monotonic() + .1
            with publication_wait(path) as pause:
                while not inbox.exists():
                    # Stop, timeout and ownership may change outside this directory.
                    if time.monotonic() >= next_check:
                        check()
                        next_check = time.monotonic() + .1
                    pause(max(0., next_check - time.monotonic()), .012)
            reply = load(inbox)
            if session:
                owner = (path/"claimed").read_text(encoding="utf-8") or None
                if session.get("host") and session["host"]!=owner:
                    raise ValueError("答复来自其他对话，未执行。")
        else:
            if mode=="responses":
                reply,response_id = respond(model,port,instructions,packet,timeout=min(90,timeout),
                                             previous_id=session.get("previous_id") if session else None,
                                             tool_state=tool_state)
            else:
                reply = complete(model,port,instructions,packet,timeout=min(90,timeout),
                                 history=session["history"] if session else None)
            write(path/"reply.json",reply)
        received = time.perf_counter()
        if times is not None:
            times["waiting"] = times.get("waiting", 0.) + received - published
            times["received"] = received
        check()
        validate(request,reply)
        if session:
            sessions.advance(session,packet,reply,response_id,owner)
            if mode=="responses":
                session["pending_call_id"] = tool_state.get("call_id")
        result = reply
        if mode == "agent" and not packet["preview_only"]:
            _accepted_turn.set(path)
        print(f"模型已选择 {reply['choice']} · {reply['why']} [{reply['cite']}]",flush=True)
        return result
    finally:
        write(path/"closed.json",{"received":result is not None,"time":time.time()})

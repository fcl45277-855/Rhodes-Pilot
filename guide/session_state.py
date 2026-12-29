"""A game owns its model thread. One decision request is a single-use turn within it."""
import hashlib
import json
import os
import re
from uuid import uuid4

from .model import check_model

KEY = "_model_session"
MODES = ("local","responses","agent")
WINDOW = 6


def host_stamp(session_id):
    # A desktop-launched game may have no host. Bind on the first identified reply.
    thread = os.environ.get("CODEX_THREAD_ID")
    if thread:
        return hashlib.sha256((session_id+"|"+thread).encode()).hexdigest()
    return None


def create(run_id,mode,model=None,port=None):
    if mode not in MODES:
        raise ValueError("模型模式无效。")
    sid = uuid4().hex
    if mode=="agent":
        model = port = None
    else:
        model = check_model(model)
        port = int(port or 0)
        if not 1<=port<=65535:
            raise ValueError("模型端口超出范围。")
    return dict(id=sid,run_id=run_id,mode=mode,model=model,port=port,turns=0,
                previous_id=None,history=[],host=host_stamp(sid) if mode=="agent" else None)


def check(session, run_id):
    if (not isinstance(session,dict) or session.get("run_id")!=run_id or session.get("mode") not in MODES
            or not re.fullmatch("[a-f0-9]{32}",str(session.get("id","")))
            or type(session.get("turns")) is not int or session["turns"]<0):
        raise ValueError("保存的模型会话与当前探索不符，已暂停。")
    mode = session["mode"]
    if mode!="agent":
        check_model(session.get("model"))
        if type(session.get("port")) is not int or not 1<=session["port"]<=65535:
            raise ValueError("本局的模型端口没有保存完整。")
    if mode=="agent" and ("host" not in session or session.get("model") is not None or session.get("port") is not None
                         or session["host"] is not None and not re.fullmatch("[a-f0-9]{64}",str(session["host"]))):
        raise ValueError("原宿主会话信息不完整，已暂停。")
    rid = session.get("previous_id")
    call_id = session.get("pending_call_id")
    if call_id is not None and (mode!="responses" or not rid or not isinstance(call_id,str)
                                or not call_id.strip() or len(call_id)>512):
        raise ValueError("上次工具调用没有有效的会话编号。")
    if mode=="responses" and session["turns"]:
        if not isinstance(rid,str) or not rid.strip():
            raise ValueError("原响应编号缺失，无法接着本局对话。")
    elif rid is not None:
        raise ValueError("保存的响应编号与会话轮次不符，已暂停。")
    messages = session.get("history")
    if (not isinstance(messages,list) or len(messages)!=min(session["turns"],WINDOW)*2
            or any(not isinstance(m,dict) or m.get("role")!=("user","assistant")[i%2]
                   or not isinstance(m.get("content"),str) for i,m in enumerate(messages))):
        raise ValueError("本局对话记录不完整，已暂停。")


def bind(st):
    """Only the live engine calls this. A new RunState deliberately drops the private flag."""
    if KEY not in st.flags:
        mode = os.environ.get("RHODES_LLM_MODE","rules")
        if mode=="rules":
            return None
        st.flags[KEY] = create(st.run_id,mode,os.environ.get("RHODES_LLM_MODEL"),
                               os.environ.get("RHODES_LLM_PORT","11434"))
    session = st.flags[KEY]
    check(session,st.run_id)
    return session


def public(session):
    if not session:
        return None
    return {key:session[key] for key in ("id","run_id","mode","model","port","turns")}


def advance(session,packet,reply,response_id=None,host=None):
    """Keep the model's proposal distinct from the execution feedback on the next observation."""
    choice = next((x for x in packet["choices"] if x["id"]==reply["choice"]),{})
    run = (packet.get("state") or {}).get("run",{})
    plan = [leg.get("label") for leg in choice.get("legs",[])]
    if choice.get("via"):
        segments = packet["comparison"]["segments"]
        plan = [segments[str(key)]["label"] for key in choice["via"]]
    ref = packet["evidence"][reply["cite"]-1]
    record = dict(turn=session["turns"]+1, step=packet.get("step"), task=packet.get("task"),
                  floor=run.get("floor"), ap=run.get("ap"), ingots=run.get("ingots"),
                  proposal=plan or choice.get("label"), reference=str(ref.get("title",""))[:100])
    if packet.get("ballot"):
        record["ballot"] = packet["ballot"]
    pair = [{"role":"user","content":json.dumps(record,ensure_ascii=False)},
            {"role":"assistant","content":json.dumps(reply,ensure_ascii=False)}]
    session.update(turns=session["turns"]+1, history=(session["history"]+pair)[-WINDOW*2:],
                   previous_id=response_id, host=session.get("host") or host)

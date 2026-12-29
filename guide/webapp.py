"""Loopback-only browser view. No game inputs or access to account state."""
import json
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import re
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from .advice import ask, squads, context_for
from .search import prepare, ROOT

ASSETS = Path(__file__).parent/"web"
MIME = {"/":("index.html","text/html"),"/app.js":("app.js","text/javascript"),
        "/style.css":("style.css","text/css"),"/mark.svg":("mark.svg","image/svg+xml")}
INSTANCE = hashlib.sha256(str(ROOT).encode()).hexdigest()[:20]
PLANNER = threading.Lock()


def read_part(token):
    match = re.fullmatch(r"([^:@：＠]+)(?:[:：]([0-9]{1,2}))?(?:[@＠]([0-9]{1,5}))?",token)
    if not match:
        raise ValueError("零件可填名称、剩余次数和估价，例如 标准引擎:2@8 或 生逝@13。")
    name,uses,value = match.groups()
    return dict(name=name.strip(),uses_left=int(uses) if uses is not None else None,
                value=int(value) if value is not None else None)


def simulate(form, command="plan"):
    choice=form.get("map")
    if choice not in ("map1","map6","paste"):
        raise ValueError("请选择示例地图或粘贴地图观测结果。")
    ctx=context_for("",form)
    args=[sys.executable,"-B","-X","utf8",str(ROOT/"rhodes.py"),command,"--json","--file"]
    raw=None
    if choice=="paste":
        raw=form.get("observation","")
        if not isinstance(raw,str) or len(raw)>48000 or "# scene=rogue_run" not in raw:
            raise ValueError("请粘贴地图页的 see 输出，保留以 # scene=rogue_run 开头的那一行。")
        args.append("-")
    else:
        args.append(str(ROOT/"examples"/(choice+".txt")))
    for key in ("squad","ending"):
        if key in ctx:
            args.extend(["--"+key,ctx[key]])
    for item in ctx.get("operators",[]):
        args.append("--operator="+item)
    for item in ctx.get("relics",[]):
        args.append("--relic="+item)
    if ctx.get("parts"):
        args.extend(["--part",json.dumps([read_part(n) for n in ctx["parts"]],ensure_ascii=False)])
    if not PLANNER.acquire(blocking=False):
        raise ValueError("上一条路线还在算，请等几秒再试。")
    try:
        proc=subprocess.run(args,cwd=ROOT,input=raw,encoding="utf-8",capture_output=True,
                            timeout=100 if command=="context" else 22,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if not proc.stdout.startswith("{"):
            raise ValueError("这段文字没能还原成地图。请检查人物位置、连线和行动力是否都在。")
        return json.loads(proc.stdout)
    finally:
        PLANNER.release()


class LocalServer(ThreadingHTTPServer):
    allow_reuse_address = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,data,status=200,mime="application/json"):
        if not isinstance(data,bytes):
            data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        host="127.0.0.1:"+str(self.server.server_port)
        return self.headers.get("Host")==host and self.headers.get("Origin") in (None,"http://"+host)

    def do_GET(self):
        if not self.local():
            return self.send({},403)
        self.server.last=time.monotonic()
        if self.path in MIME:
            name,mime=MIME[self.path]
            return self.send((ASSETS/name).read_bytes(),mime=mime)
        if self.path=="/identity":
            return self.send(self.server.identity)
        if self.path=="/api/info":
            try:
                return self.send(dict(prepare(),squads=squads()))
            except Exception:
                return self.send({"error":"索引打不开。请在终端运行 rhodes.py index --rebuild 查看原因。"},500)
        self.send({},404)

    def do_POST(self):
        if not self.local() or self.headers.get_content_type()!="application/json":
            return self.send({},403)
        self.server.last=time.monotonic()
        try:
            size=int(self.headers.get("Content-Length","0"))
            if not 0<size<=200000:
                return self.send({},413)
            payload=json.loads(self.rfile.read(size))
            if not isinstance(payload,dict):
                raise ValueError("没有收到问题，请重试。")
            if self.path=="/api/videos":
                from .advice import videos
                return self.send({"videos":videos(str(payload.get("query",""))[:180],max(1,min(50,int(payload.get("limit",20)))))})
            if self.path=="/api/ask":
                from .model import explain
                question=payload.pop("question",None)
                return self.send(explain(ask(question,**payload),*self.server.model))
            if self.path=="/api/route":
                return self.send(simulate(payload))
            if self.path=="/api/context":
                return self.send(simulate(payload,"context"))
            self.send({},404)
        except (ValueError,TypeError) as exc:
            self.send({"error":str(exc)[:175]},400)
        except subprocess.TimeoutExpired:
            self.send({"error":"路线计算超时，请缩短输入或换张地图。"},408)
        except Exception:
            self.send({"error":"读取资料失败。请检查项目文件是否完整。"},500)


def serve(port=0,open_browser=True,model=None,model_port=11434):
    identity={"rhodes":INSTANCE,"model":model,"port":model_port}
    if not 0<=port<=65535:
        raise ValueError("端口超出可用范围")
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for p in ([port] if port else range(17863,17874)):
        url=f"http://127.0.0.1:{p}/"
        try:
            server=LocalServer(("127.0.0.1",p),Handler)
            break
        except OSError:
            try:
                with opener.open(url+"identity",timeout=.45) as reply:
                    if json.loads(reply.read(512))==identity:
                        print(url,flush=True)
                        if open_browser:
                            webbrowser.open(url)
                        return
            except (OSError,ValueError):
                continue
    else:
        raise ValueError("本机端口已占用，试试 library --port 17888")
    server.model=(model,model_port)
    server.identity=identity
    server.last=time.monotonic()
    server.timeout=2
    with server:
        print(url,flush=True)
        if open_browser:
            webbrowser.open(url)
        try:
            while time.monotonic()-server.last<14400:
                server.handle_request()
        except KeyboardInterrupt:
            pass

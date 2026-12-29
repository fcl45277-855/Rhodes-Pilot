"""Use the project MCP from a Codex terminal that has the original thread environment."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

async def stream(call, status, lines, emit):
    """One MCP connection per bound exploration. No automatic choices or retries."""
    bound = (status.get("session") or {}).get("id")
    if not bound or status.get("binding") != "matched" or status.get("ended"):
        raise ValueError("没有可续用的原会话。")
    emit(status)
    for line in lines:
        try:
            msg = json.loads(line)
            if not isinstance(msg, dict):
                raise ValueError("请每行提供一条 JSON 请求。")
            action = msg.pop("action", None)
            if action == "close":
                return
            wait = msg.pop("wait", 0)
            if type(wait) is not int or not 0 <= wait <= 30:
                raise ValueError("等待时间须为 0 到 30 秒。")
            focus = msg.pop("focus", action in ("find","boost"))
            if type(focus) is not bool:
                raise ValueError("focus 只能是布尔值。")
            if action == "read" and not msg:
                result = await call("game_actions", wait_seconds=wait, focus=focus)
            elif action in ("choose", "find", "boost", "batch"):
                required = {"id", "why", "cite"} | {
                    "choose":{"tool", "choice"}, "find":{"names"}, "boost":{"name"}, "batch":{"choices"},
                }[action]
                allowed = required | {"choose":set(), "find":{"max_pages"}, "boost":{"max_pages"}, "batch":{"reserve"}}[action]
                if not required <= msg.keys() <= allowed or (action != "choose" and wait):
                    raise ValueError("字段不匹配。只有 read 和 choose 接受 wait。")
                if action == "choose":
                    msg["wait_seconds"] = wait
                # Even on the reused connection bind every command to this exploration.
                req = await call("game_actions", wait_seconds=0, focus=True)
                if (not req.get("waiting") or req.get("id") != msg["id"]
                        or (req.get("session") or {}).get("id") != bound):
                    raise ValueError("本轮已变化或会话已切换，未执行。")
                method = {"choose":"call_game_action", "find":"find_recruits",
                          "boost":"recruit_free_boost", "batch":"call_game_batch"}[action]
                result = await call(method, **msg, focus=focus)
            else:
                raise ValueError("只支持 read、choose、find、boost、batch 和 close。")
            pending = result.get("next") or result
            if pending.get("waiting") and (pending.get("session") or {}).get("id") != bound:
                emit({"error":"已切换探索，结束旧连接。"})
                return
            emit(result)
        except (ValueError, TypeError) as exc:
            emit({"error": str(exc)})


async def run(args):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    thread = os.environ.get("CODEX_THREAD_ID")
    if not thread:
        raise ValueError("当前终端没有对话标识，请回到原 Codex 对话。")
    server = Path(__file__).resolve().parents[1] / "agent_server.py"
    params = StdioServerParameters(command=sys.executable, args=["-B", "-X", "utf8", str(server)],
                                   env={"CODEX_THREAD_ID": thread})
    async with stdio_client(params) as streams, ClientSession(*streams) as client:
        await client.initialize()

        async def call(method, **kwargs):
            result = await client.call_tool(method, kwargs)
            if result.isError:
                raise ValueError(result.content[0].text)
            return result.structuredContent or json.loads(result.content[0].text)

        status = await call("decision_status")
        if args.action == "stream":
            return await stream(call, status, sys.stdin, lambda r: print(json.dumps(r,ensure_ascii=False),flush=True))
        if args.action == "status":
            return status
        if status["binding"] != "matched" or status["ended"]:
            raise ValueError("当前对话未匹配进行中的存档，未提交动作。")
        if args.action == "read":
            return await call("game_actions", wait_seconds=args.wait, focus=args.focus)
        return await call("call_game_action", id=args.id, tool=args.tool, choice=args.choice,
                          why=args.why, cite=args.cite, wait_seconds=args.wait, focus=args.focus)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("status")
    commands.add_parser("stream", help="复用当前 MCP 连接，每行读写一个 JSON 对象")
    read = commands.add_parser("read")
    read.add_argument("--wait", type=int, default=0)
    read.add_argument("--focus", action="store_true")
    choose = commands.add_parser("choose")
    for name in ("id", "tool", "choice"):
        choose.add_argument(name)
    choose.add_argument("--why", required=True)
    choose.add_argument("--cite", type=int, required=True)
    choose.add_argument("--wait", type=int, default=0)
    choose.add_argument("--focus", action="store_true")
    response = asyncio.run(run(parser.parse_args()))
    if response is not None:
        print(json.dumps(response,ensure_ascii=False))

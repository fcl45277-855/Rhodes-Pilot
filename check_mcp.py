"""Exercise an actual stdio handshake. Default test is offline. --live adds observation only."""
import asyncio
from pathlib import Path
import sys
import json

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main():
    server = StdioServerParameters(command=sys.executable,
        args=["-B","-X","utf8",str(Path(__file__).resolve().with_name("agent_server.py"))])
    async with stdio_client(server) as channels, ClientSession(*channels) as client:
        await client.initialize()
        names = {tool.name for tool in (await client.list_tools()).tools}
        print("Tools:", sorted(names))
        assert {"connect_maa","maa_daily","maa_queue","maa_catalog"} <= names
        async def preview_tool(name, **args):
            response = await client.call_tool(name,args)
            assert not response.isError, str(response.content)[:300]
            return response.structuredContent or json.loads(response.content[0].text)

        catalog = await preview_tool("maa_catalog",query="Award",limit=2)
        assert {"Fight","Depot","Custom","Infrast","Roguelike"} <= catalog["queue"].keys()
        daily = await preview_tool("maa_daily",parts=["friends","mail","awards"],stage="1-7",count=3)
        assert daily["preview_only"] and [t["type"] for t in daily["tasks"]] == ["Fight","Mall","Award"]
        assert not daily["tasks"][1]["params"]["shopping"]
        queue = await preview_tool("maa_queue",tasks=[{"type":"Depot"},{"type":"OperBox"}])
        assert queue["preview_only"] and len(queue["tasks"])==2
        assert (await client.call_tool("maa_queue", {"tasks":[{"type":"Fight","params":{"stage":"1-7","stone":1}}]})).isError
        assert (await client.call_tool("maa_operation", {"action":"exit-battle","execute":True})).isError
        if "--maa-dry-run" in sys.argv:
            result = await preview_tool("maa_daily",stage="1-7",count=3,check_cli=True)
            for _ in range(45):
                if result["exit_code"] is not None:
                    break
                await asyncio.sleep(1)
                result = await preview_tool("job_status", job_id=result["job_id"])
            assert result["exit_code"] == 0 and result["maa"]["maa_cli_parsed"]
            assert result["maa"]["preview_only"] and len(result["maa"]["tasks"])==6
        assert {"inspect_game","workflow","blackflow","plan_route","maa_task","ask_guide",
                "pending_decision","answer_decision","review_run","audit_run","list_decision_models"} <= names
        assert {"decision_status","game_actions","call_game_action","call_game_batch","game_frame","maa_operation","game_latency","find_recruits","recruit_free_boost"} <= names
        assert (await client.call_tool("recruit_free_boost",dict(
            id="expired",name="古米",why="离线核对过期请求",cite=1))).isError
        assert not (await client.call_tool("decision_status",{})).isError
        preview = await client.call_tool("maa_operation",dict(action="stage",stage="1-7"))
        assert not preview.isError and (preview.structuredContent or json.loads(preview.content[0].text))["preview_only"]
        assert not (await client.call_tool("pending_decision",{})).isError
        assert not (await client.call_tool("game_actions",{})).isError
        assert not (await client.call_tool("game_actions",{"focus":True})).isError
        assert not (await client.call_tool("game_latency",{"steps":5})).isError
        assert (await client.call_tool("call_game_batch",dict(
            id="expired",choices=["A1"],why="离线过期请求检查",cite=1,reserve=0,focus=True))).isError
        assert (await client.call_tool("find_recruits",dict(
            id="expired",names=["古米"],why="离线过期请求检查",cite=1,focus=True))).isError
        assert (await client.call_tool("call_game_action",dict(
            id="expired",tool="game_buy",choice="A1",why="离线过期请求检查",cite=1))).isError
        answer = await client.call_tool("ask_guide", {"question":"生逝移动3次", "cash":2})
        assert not answer.isError, str(answer.content)[:500]
        report = answer.structuredContent or json.loads(answer.content[0].text)
        assert report["status"]=="advice" and "合计加 6" in report["reason"] and report["sources"]

        async def run(name, args):
            for _ in range(45):
                result = await client.call_tool(name, args)
                assert not result.isError, str(result.content)[:500]
                data = json.loads(result.content[0].text)
                if data["exit_code"] is not None:
                    assert data["exit_code"] == 0, data["output"][-500:]
                    return data["output"]
                name, args = "job_status", {"job_id": data["job_id"]}
                await asyncio.sleep(1)
            raise TimeoutError("MCP worker did not finish")

        data = json.loads(await run("plan_route", {"source":"map1","operators":["塔露拉:2"],"squad":"文明开化分队"}))
        assert data["route"]["end"] == "exit"
        print("Route:", data["floor"], data["ap"], data["route"]["ap_left"])
        preview = json.loads(await run("plan_route", {"source":"map1","operators":["塔露拉:2"],"full_context":True,
                                             "parts":[{"name":"生逝","value":13}],"relics":["医者-新典训"]}))
        assert preview["preview_only"] and len(preview["map"]["nodes"])==34 and preview["evidence"]
        assert preview["state"]["parts"][0]["value"]==13 and preview["choices"][0]["legs"][0]["growth"]
        assert preview["mission"]["stage"] and preview["feedback"]["recent"]==[] and preview["comparison"]["routes"]
        assert preview["state"]["relics"][0]["preferred_target"]=="诺威尔"
        assert "steps" in await run("workflow", {"steps":[{"before":"home","action":"goto 终端","expect":"terminal"}]})
        if "--live" in sys.argv:
            frame = await client.call_tool("game_frame",{})
            assert not frame.isError and frame.content[0].type=="image",str(frame.content[0])[:100]
            scene = await run("inspect_game", {"mode":"see"})
            assert "# scene=" in scene
            print(scene.splitlines()[0])
            ui = json.loads(await run("inspect_game", {"mode":"ui"}))
            assert ui["read_only"] and ui["navigation"]["next"] and "maa_ocr" in ui
            print("UI:", ui["scene"], ui["surface"], ui["navigation"]["next"])


if __name__ == "__main__":
    asyncio.run(main())

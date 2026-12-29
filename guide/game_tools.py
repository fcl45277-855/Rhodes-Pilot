"""One catalog for MCP, Chat Completions and Responses. Only the pilot sends inputs."""
import json
import re


def catalog(packet):
    groups = {}
    for row in packet["choices"]:
        kind = row.get("kind")
        if "legs" in row or "via" in row or row["id"].startswith("R"):
            kind = "route"
        if not isinstance(kind, str) or not re.fullmatch("[a-z][a-z0-9_]{0,49}",kind):
            kind = "select"
        groups.setdefault("game_"+kind, []).append(row["id"])
    groups["game_stop"] = ["STOP"]
    return groups


def schemas(packet):
    result = []
    for name, ids in catalog(packet).items():
        fields = dict(choice={"type":"string","enum":ids},
                      why={"type":"string","description":"本轮选择的简短理由"},
                      cite={"type":"integer","minimum":1,"maximum":len(packet["evidence"])})
        desc = {"game_route_branch":"选择下一段路线，查看该分支的后续选择。此调用不移动。",
                "game_route_back":"返回上一级路线比较，保留当前观测。此调用不移动。",
                "game_open_box":"按界面提示清点零件，核对单件估价和总估价。商店内清点完成后会返回原页。",
                "game_replan":"放弃上次路线，重新比较当前可行的全部分支。此调用不移动。",
                "game_route":"从本轮路线选一条。分组时只提名，最终轮才选路。",
                "game_stop":"暂停当前决策，不发送游戏输入。"}.get(name,
                "按 choices 中的编号执行本页对应操作。核对目标和花费，一次只选一项。")
        result.append(dict(name=name,description=desc,strict=True,parameters={
            "type":"object","properties":fields,"required":list(fields),"additionalProperties":False}))
    return result


def decode(packet, name, arguments):
    from .decisions import validate
    if not isinstance(name,str) or not isinstance(arguments,str):
        raise ValueError("工具调用缺少名称或参数。")
    args = validate(packet, json.loads(arguments))
    if args["choice"] not in catalog(packet).get(name,()):
        raise ValueError("工具与本轮操作编号不匹配。")
    return args


def available(wait_seconds=0, *, after=None):
    from .decisions import pending
    request = pending(wait_seconds, after=after)
    if request["waiting"]:
        request["tools"] = catalog(request)
    return request


def perform(id, tool, choice, why, cite, wait_seconds=0):
    from .decisions import answer
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 30:
        raise ValueError("等待时间为 0 到 30 秒。")
    if not isinstance(tool,str):
        raise ValueError("工具名无效。")
    # Validate the catalog and the reply against the same bound request.
    # Keep the exclusive claim in decisions.answer for all transports.
    accepted = answer(id,choice,why,cite,tool=tool)
    accepted.update(tool=tool, status="submitted")
    if wait_seconds and choice!="STOP" and not accepted["preview_only"]:
        accepted["next"] = available(wait_seconds, after=id)
    return accepted

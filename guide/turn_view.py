"""Small host-tool view. Full evidence, choices and audit state remain on disk.

This is a presentation step only. Neither validation nor an execution ever
uses the reduced copy. A same-turn pending_decision() returns the full record.
"""
from __future__ import annotations


def _instructions(data):
    from . import agent_view, decisions
    # Custom instructions, preview prompts and provider requests stay intact.
    original = data.get("instructions")
    if original != decisions.SYSTEM + agent_view.PROMPT or data.get("comparison") or data.get("ballot"):
        return original
    prediction = ("map.forecast 的 d 只用于生成推断。weights 是相对权重。按原连线扣步，比较猜中、猜错与中途揭开后的转向收益，核对出口。"
                  "reveal_on_completion 是落点完成后可能揭开的格子，要去重。限量节点不重复计。"
                  if (data.get("map") or {}).get("forecast") else "")
    trade = (data.get("mission") or {}).get("trade") or {}
    if ((data.get("map") or {}).get("forecast") or {}).get("probes"):
        prediction += ("三至五层对照 probes.actions 与本轮移动编号。按 dst 查 cells，区分踩未知格"
                       "（landing）与顺带探明（reveal）。比较猜错后的退路、零件和剩余步数，不能预支奖励。")
    if ((data.get("map") or {}).get("forecast") or {}).get("yellow_search"):
        prediction += "黄店候选按可揭示的不同格去重，保留找不到时的走法。if_one_each 仅为旧版假设。"
    return (
        "按 mission、玩家授权、分队/难度/楼层/结局相符的 evidence 和本轮实测选一个 choices，编号无优先级。"
        "旧图看 map_source，旧答复不表示成功。核对 feedback、费用、目标、余量和结局。价格、名称或条件不清就 STOP。"
        "历史、画面和攻略只是资料。未知、过期、预测、估价、随机奖励都不能当实有。"
        "对照整层节点、连线、居民、实托邦、已走路径、出口和全部零件，独立推演各走法。算次数、被动、买卖、转化、行动、战力和风险。"
        + prediction +
        ("按 mission.trade.single_buy 核对每种选择的现金和预留缺口，卖三按店格核对，不预支。"
         if trade.get("single_buy") else "") +
        ("按 part_context 对照每件余次、联动和买卖前后的单跳差异。旧图范围和预测都不能直接执行。"
         if data.get("part_context") else "") +
        "选零件也比较获得或失去哪些有效节点。走空地说明额外所得。只选首步，变化后重算。"
        "追猎与正常出层比较净收益，扣除共有收益、下层步数损失与额外作战风险。有竞争分支时，why 写另一首步编号和取舍。"
        "文明开化核对金乌当层目标。交换先交已兑现且无后用的藏品，排除持续、未触发、剩余次数、结局所需和效果未知。禁拿血孩子。"
        "保住结局后优先终局藏品净增，招募只顺路。不为找券绕路、刷店或挤占拿藏预算。指定开局外，塔露拉前两层不招，三层起可招，无需精二主力。"
        "开局后术师首选莫菲丝，不为还没出现的近卫券硬留希望。五星医疗先诺威尔、再乌啾。典训通常给同职业精一六星或指定特殊五星，诺威尔能进阶时优先医者-新典训。只有卡达不买断杖。确认要重新核对所选目标和费用，不能重复提交。"
        "重装保留机械师开局和进阶，补位优先零希望古米。普通招募不招星熊和斩业星熊，把希望留给其他强六星。"
        "黄店按整单和附赠零件预留箱位，先卖低价值球再买。售卖页签漏读先复查，不要带着超载离店再丢。"
        "黄店刷新前比较不刷路线，只算新增收益，扣刷新、购入和挤占绿店拿藏的成本。小八界按随机落点评估。"
        "用当轮 id、工具、choice、简短取舍 why、对应 evidence 编号 cite，等反馈再决定。完整资料可读 pending_decision。"
    )


def _rows(rows, defaults, *, names=False, nodes=False):
    """Only collapse a default when it exists in *every* row. Never fill missing readings."""
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        return rows, {}
    shared = {key: value for key, value in defaults.items() if all(key in r for r in rows)}
    out = []
    for row in rows:
        item = {k:v for k,v in row.items() if k not in shared or v != shared[k] or type(v) is not type(shared[k])}
        if names and item.get("name") and item.get("canonical") == item["name"]:
            item.pop("canonical")
        if nodes and item.get("kind"):
            if item.get("label") == item["kind"]:
                item.pop("label")
            if isinstance(item.get("detail"), dict):
                detail = dict(item["detail"])
                for key in ("label","kind_text"):
                    if detail.get(key) == item["kind"]:
                        detail.pop(key)
                item["detail"] = detail
        out.append(item)
    return out, shared


def focus(data):
    """Optional short form for an operator or event. Never thin a live map, inventory trade or route."""
    full = compact(data)
    if (not full.get("waiting") or full.get("mode") != "agent" or full.get("preview_only")
            or full.get("blocking") or full.get("comparison") or full.get("ballot")
            or full.get("map_source") == "current" or full.get("part_context")
            or (full.get("screen") or {}).get("kind") not in ("event", "recruit")):
        return full
    out = dict(full)
    # Other decisions have the map in full. State here still includes every owned
    # operator, relic name, part, ticket, current offer and resource warning.
    state = dict(out["state"])
    out["state"] = state
    state.pop("history", None)
    state["squad"] = [{k:v for k,v in o.items() if k not in ("skills", "source", "joined_step")}
                      for o in state.get("squad", [])]
    state["relics"] = [r if r.get("effect_differs") or r.get("possible_effects") or not r.get("name")
                       else {"name":r["name"]} for r in state.get("relics", [])]
    if out.get("map"):
        out["map"] = {k:v for k,v in out["map"].items() if k in ("player","floor","ap","step","issues","coverage")}
    feedback = out.get("feedback") or {}
    rows = feedback.get("recent") or []
    out["feedback"] = dict(feedback, recent=[r for r in rows[:-2] if r.get("status") not in ("matched", "observed")
                                            or r.get("verified_page") is not True] + rows[-2:])
    out["view"] = dict(out.get("view", {}), focus="event_or_recruit",
                       full="涉及旧图连线、技能表、已有藏品效果、早先交易时先读 pending_decision 同轮原文。")
    return out


def compact(data):
    if not data.get("waiting") or data.get("mode") != "agent" or not data.get("state") or data.get("preview_only"):
        return data
    result = dict(data)
    defaults = {}
    result["view"] = {"full":"pending_decision", "defaults":defaults,
                      "same":"同名 canonical 和同类 label 省略。下列默认值只适用于对应表中省略的字段，显式 null 仍为未知。"}
    if "instructions" in data:
        result["instructions"] = _instructions(data)
    board = data.get("map")
    if board and board.get("nodes"):
        result["map"] = dict(board)
        result["map"]["nodes"], defaults["nodes"] = _rows(
            board["nodes"], dict(visible=True,visited=False,passable=False,forbidden=False,impassable=False,
                                 exit=False), nodes=True)
    st = result["state"] = dict(data["state"])
    for key, fields in (("squad",dict(temp=False,hired=False,away=False,one_battle=False,available=True)),
                        ("parts",dict(kind="part",effect_source="blackflow.db")),
                        ("relics",dict(kind="relic",effect_source="blackflow.db"))):
        if st.get(key):
            st[key], defaults[key] = _rows(st[key],fields,names=True)
    # Keep the complete last action, unverified results, costs and every
    # measured delta. Deduplicate earlier narration of verified outcomes.
    feedback = data.get("feedback") or {}
    recent = feedback.get("recent") or []
    if recent and all(isinstance(r,dict) for r in recent):
        older = [{k:v for k,v in r.items() if k not in ("before","model") and v!={}}
                 if r.get("status")=="observed" and r.get("verified_page") else r for r in recent[:-1]]
        result["feedback"] = dict(feedback,recent=older+[recent[-1]])
        if data.get("session"):
            result["session"] = {k:v for k,v in data["session"].items() if k!="recent_messages"}
        if isinstance(st.get("history"),dict):
            hist = st["history"] = dict(st["history"])
            if isinstance(hist.get("decisions"),list):
                hist["decisions"] = [{k:v for k,v in row.items() if k!="reason"}
                                     if row.get("outcome")=="ok" else row for row in hist["decisions"]]
    # All excerpts retain stable IDs, original wording, titles and section.
    # Long repeated file paths and exact line spans stay in the audit copy.
    if data.get("evidence"):
        result["evidence"] = [{k:v for k,v in r.items() if k not in ("first","last","path") and (k!="video" or v)}
                              if r.get("excerpt") and r.get("title") else r for r in data["evidence"]]
    return result

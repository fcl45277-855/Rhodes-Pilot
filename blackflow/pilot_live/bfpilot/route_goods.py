"""Natural goods held at the start of a route. No speculative drops or sales."""
from collections import Counter

from .types import NodeKind as K


def _goods(p):
    return (p.get("category") or p.get("observed_category")) in ("自然物", "natural")


def overview(inventory):
    parts = inventory.get("parts", [])
    rows = [p for p in parts if _goods(p)]
    if not rows:
        return {}
    run = inventory.get("run") or {}
    check = run.get("part_price_check") or {}
    counts = (inventory.get("counts") or {}).get("parts") or {}
    flags = inventory.get("flags") or {}
    verified = (check.get("box_verified") and check.get("balanced")
                and counts.get("current") and counts.get("total") == counts.get("identified") == len(parts)
                and not counts.get("gap") and not counts.get("unidentified")
                and not flags.get("parts_partial") and not flags.get("inv_unsure")
                and all(not p.get("stale") and type(p.get("value")) is int and p["value"] >= 0
                        and (p.get("category") or p.get("observed_category")) not in ("?", None, "")
                        for p in parts)
                and sum(p["value"] for p in parts) == check.get("total") == run.get("appraisal"))
    stock = Counter(p["name"] for p in rows)
    effects = {
        "招募一名干员": 3 * stock["回声玉米"],
        "收下一件零件": 4 * stock["板藤"] + stock["多生苔藓"],
        "揭示一个节点": stock["雾滚草"],
        "完成一战": 2 * stock["血蕈"] + 6 * stock["恋心草"],
        "完美作战另加": 4 * stock["霜晶树"],
        "进入非战斗节点": 2 * stock["血橙"],
        "进入行商另加": 10 * stock["无缘果"],
    }
    notes = []
    if stock["霜晶树"]:
        notes.append("非完美作战会损坏霜晶树，比较先卖还是多打一战。")
    if stock["旅行绒"] or stock["浪花"]:
        notes.append("旅行绒看移动距离，浪花估价随机，到店重读。")
    if stock["种荚"]:
        notes.append(f"过区预计获得{stock['种荚']}个种子，留意空位。")
    if stock["生逝"]:
        notes.append("生逝每次移动每件扣1锭、估价加3，按各段实际可付金额核算。")
    if stock["恋家果"]:
        notes.append(f"每次移动恋家果合计估价最多减{2 * stock['恋家果']}。")
    result = dict(count=len(rows), per_trigger={k:v for k,v in effects.items() if v},
                  scope="只计现有自然物。每次触发的增量已合并同名件，按实际发生次数核算，不与路线增量重复相加。未卖出不计现金。")
    if notes:
        result["check"] = notes
    if verified:
        result["quoted"] = sum(p["value"] for p in rows)
    else:
        result["recheck"] = "报价未核齐，逐件看零件箱。"
    return result


def landing(notes, kind, stock, visit, shop, converted, passage_count, event):
    if visit and kind == K.LOSS_GAIN and stock["薄葬草"]:
        notes.append("失与得先看薄葬草能换什么，再决定是否出售。")
    if visit and kind == K.ENCOUNTER and not converted and stock["笼控器"]:
        notes.append("检查笼控器的事件选项。")
    if visit and kind == K.LOOKOUT and stock["雾滚草"]:
        notes.append("羽瞰后按新揭示的节点数核对雾滚草。")
    if not shop:
        return
    if kind == K.SECRET_SHOP and stock["种子"]:
        notes.append("先看秘境行商的种子培育收益。")
    if (kind == K.STRANGE_SHOP or converted) and stock["无缘果"]:
        notes.append("先看现有好货及刷新次数，再卖无缘果，避免刷掉目标。")
    if event and stock["血橙"] and not passage_count:
        notes.append(f"本次进店血橙合计估价+{2 * stock['血橙']}。")

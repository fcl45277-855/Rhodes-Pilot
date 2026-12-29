"""Compose one maa-cli task file without opening the game or changing the preset."""
import json
from pathlib import Path
import re


DAILY_PARTS = ("startup", "base", "recruit", "friends", "shopping", "mail", "free_pull", "events", "awards")
DRONES = ("_NotUse", "Money", "SyntheticJade", "CombatRecord", "PureGold", "OriginStone", "Chip")
_PRESET = Path(__file__).resolve().parents[1] / "tasks" / "daily.json"
_AWARDS = {
    "mail": ("mail",),
    "free_pull": ("recruit",),  # Award.recruit is the free limited-banner pull, not public recruitment.
    "events": ("orundum", "mining", "specialaccess", "signinevent"),
    "awards": ("award",),
}


def _names(items, label):
    if not isinstance(items, (list, tuple)) or not all(
            isinstance(item, str) and item.strip() and item.isprintable() for item in items):
        raise ValueError(f"{label} 必须是非空名称组成的列表")
    result = [item.strip() for item in items]
    if len(set(result)) != len(result):
        raise ValueError(f"{label} 不可重复")
    return result


def build_daily(*, parts=None, stage="", count=1, recruit_times=4, drones="Money",
                buy_first=None, blacklist=None, reserve_max_credit=False, only_buy_discount=False) -> dict:
    """Select daily tasks by name. An explicit stage adds a bounded fight before rewards.

    StartUp is only included when selected. A partial run assumes the game is already open.
    The default includes the free limited-banner pull and event rewards, as in daily.json.
    """
    selected = set(DAILY_PARTS if parts is None else _names(parts, "parts"))
    if not selected or selected.difference(DAILY_PARTS):
        raise ValueError("请选择日常项目，可选 " + ", ".join(DAILY_PARTS))
    if not isinstance(stage, str) or (stage and not re.fullmatch(r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)+", stage)):
        raise ValueError("请指定明确的代理关卡编号，例如 1-7")
    if type(count) is not int or not 1 <= count <= 2**31 - 1 or (not stage and count != 1):
        raise ValueError("刷图需要明确关卡和正整数次数")
    if type(recruit_times) is not int or not 1 <= recruit_times <= 4:
        raise ValueError("不使用加急许可时公招次数应为 1 到 4")
    if drones not in DRONES:
        raise ValueError("无人机用途可选 " + ", ".join(DRONES))
    if type(reserve_max_credit) is not bool or type(only_buy_discount) is not bool:
        raise ValueError("信用购物开关必须为布尔值")
    shopping_options = (buy_first is not None or blacklist is not None
                        or reserve_max_credit or only_buy_discount)
    if shopping_options and "shopping" not in selected:
        raise ValueError("指定购物选项时请同时选择 shopping")
    if recruit_times != 4 and "recruit" not in selected:
        raise ValueError("指定公招次数时请同时选择 recruit")
    if drones != "Money" and "base" not in selected:
        raise ValueError("指定无人机用途时请同时选择 base")

    preset = json.loads(_PRESET.read_text(encoding="utf-8"))
    templates = {task["type"]: task for task in preset["tasks"]}
    tasks = []
    if "startup" in selected:
        tasks.append(templates["StartUp"])
    if "base" in selected:
        base = templates["Infrast"]
        base["params"]["drones"] = drones
        tasks.append(base)
    if "recruit" in selected:
        recruit = templates["Recruit"]
        recruit["params"].update(times=recruit_times, expedite=False)
        tasks.append(recruit)
    if stage:
        tasks.append({"name": f"代理 {stage} × {count}", "type": "Fight", "params": {
            "stage": stage, "times": count, "series": 1, "medicine": 0, "expiring_medicine": 0,
            "stone": 0, "report_to_penguin": False, "report_to_yituliu": False,
        }})
    if selected.intersection(("friends", "shopping")):
        mall = templates["Mall"]
        params = mall["params"]
        params.update(visit_friends="friends" in selected, shopping="shopping" in selected, credit_fight=False)
        if "shopping" not in selected:
            mall["name"] = "访友收取信用"
            params["force_shopping_if_credit_full"] = False
        elif "friends" not in selected:
            mall["name"] = "信用购物"
        if shopping_options:
            # MAA's priority and overflow passes bypass its normal purchase filters.
            params.update(force_shopping_if_credit_full=False, reserve_max_credit=reserve_max_credit,
                          only_buy_discount=only_buy_discount)
            if blacklist is not None:
                params["blacklist"] = _names(blacklist, "blacklist")
            if buy_first is not None:
                params["buy_first"] = _names(buy_first, "buy_first")
                if any(block in name for block in params["blacklist"] for name in params["buy_first"]):
                    raise ValueError("优先购买商品与黑名单冲突")
            else:
                params["buy_first"] = [name for name in params["buy_first"]
                                       if not (reserve_max_credit or only_buy_discount
                                               or any(block in name for block in params["blacklist"]))]
        tasks.append(mall)
    if selected.intersection(_AWARDS):
        award = templates["Award"]
        award["params"] = {"enable": True, **{
            key: part in selected for part, keys in _AWARDS.items() for key in keys
        }}
        tasks.append(award)
    return {"tasks": tasks}

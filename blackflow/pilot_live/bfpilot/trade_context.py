"""Local facts used by the host at 购买 / 售卖 / 失与得. No transaction or recommendation.

See 凉笙 BV1VA8a6xE93, 08:33, 10:06, 13:04 and 35:26. Figures in
the video never substitute for a visible price, balance or shop identity.
"""
from collections import Counter
from contextlib import closing
from functools import lru_cache
import re
import sqlite3

from . import shop_memory, types as T


@lru_cache(maxsize=1)
def _instant(uri):
    """Filter by actual game effects, excluding ongoing triggers, training
    tickets, ambiguous names and anything the game marks nonsacrificable."""
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            # The buff key alone is misleading for 追忆 and 源私钥.
            # Require a whole immediate-effect description as well.
            issued = re.compile(r"(?:希望|护盾值|目标生命上限|零件箱容量)\+\d+|"
                                r"立刻获得\d+个随机的普通(?:自然物|加工品)")
            rows = db.execute("""SELECT name, min(usage_plain) FROM rc_relics GROUP BY name
                              HAVING count(*)=1 AND min(can_sacrifice)=1
                              AND min(buff_keys)='immediate_reward'""")
            return frozenset(n for n,desc in rows if issued.fullmatch(desc or ""))
    except sqlite3.Error:
        return frozenset()


def _exchange(page, inventory):
    p = page.payload
    if p.what != "收藏品":
        return {}
    owned = Counter(r.get("name") for r in inventory.get("relics", ()))
    if (inventory.get("counts", {}).get("relics", {}).get("gap") != 0
            or any(n != 1 for n in owned.values())):
        return {"exchange_check": "藏品未核平，先核对持有和选中内容。"}
    visible = {name for name, _, sure in p.items if sure and name in owned}
    instant = sorted((visible & _instant(T.DB_URI)) - {"血孩子"})
    row = {"note":"只列本页持有且已辨认的图标。获得时即发的一次性效果，先复核已兑现，交出前核对预览、名称、描述与后续用途。"}
    if instant:
        row["instant_effect"] = instant
    if "失落之钥" in visible:
        row["key_check"] = "核对指挥等级、十级奖励是否到账及剩余经验收益，不能仅凭持有当作已用。"
    return {"exchange":row}


def _shop(st, page, run):
    """Only this cell's cumulative sale counter can qualify the +8.
    A return to the same shop is a new visit, not a new sale threshold.
    """
    here = shop_memory.here(st)
    sp = page.payload
    if (not here or not isinstance(here.get("cell"),(list,tuple)) or len(here["cell"])!=2
            or here.get("kind")!=sp.kind or run.get("floor") != st.floor):
        return {}
    key = shop_memory.node_key(st, st.floor)
    memo = shop_memory.memo_here(st)
    if (not key or not memo or memo.kind != sp.kind
            or tuple(memo.cell or ()) != tuple(here["cell"])):
        return {}
    data = dict(cell=list(memo.cell), visits=memo.visits, recorded_refreshes=memo.refreshes)
    if (run.get("squad_name") or "").removesuffix("分队") != "多边贸易":
        return data
    if not run.get("squad_effect") or "卖出3个零件" not in run["squad_effect"]:
        data["check"] = "核实分队等级和商店增益，不能预支。"
        return data
    sales = (st.flags.get("sell3_nodes") or {}).get(key)
    # The sale counter can jump straight to three when a bonus was read.
    # Count only settled trades, never the sell confirmation itself.
    if sales is None and memo.visits == 1 and not memo.sold:
        sales = 0
    if (type(sales) is not int or sales < 0 or sales < len(memo.sold)
            or st.pending and st.pending.kind=="sell"):
        data["check"] = "卖出笔数待核实，不能预支。"
        return data
    data["recorded_sale_progress"] = min(sales, 3)
    if sales < 3:
        data.update(sales_needed=3-sales, conditional_bonus=8,
                    check="同一行商累计卖满三件只触发一次，未到账不计现金，核对交出的移动件和概念体。")
    else:
        data["check"] = "本格卖三奖励不再计入，重进也不重置。"
    return data


def facts(st, page, inventory, budget, choices):
    if isinstance(page.payload,T.ExchangePage):
        return _exchange(page,inventory)
    if not isinstance(page.payload,T.ShopPage):
        return {}
    run = inventory.get("run") or {}
    out = {}
    if shop := _shop(st,page,run):
        out["current_shop"] = shop
    if page.payload.tab != "buy":
        return out
    cash = run.get("ingots")
    conflicts = run.get("conflicts") or {}
    if ("ingots" not in run.get("read_now",()) or "ingots" in conflicts
            or type(cash) is not int or cash < 0):
        return dict(out,price_check="当前余额未核准，未试算。不能用估价、赠品或卖三奖励代替现金。")
    parts = inventory.get("counts",{}).get("parts",{})
    cap, used = run.get("box_cap"),run.get("box_count")
    certain = (parts.get("gap")==0 and parts.get("current") and not st.flags.get("parts_partial")
               and not st.flags.get("inv_unsure") and {"box_cap","box_count"}.isdisjoint(conflicts)
               and "box_cap" in run.get("read_now",()) and type(cap) is int and type(used) is int
               and 0 <= used <= cap and len(inventory.get("parts",())) == used)
    # After scrolling, the edge of a row can still have a readable name
    # and price without a safe tap. Use the actual, post-vet menu and bind
    # by both label and price. Ambiguous duplicates get no action pointer.
    offers = inventory.get("offers", ())
    seen = Counter((o.get("name"),o.get("price")) for o in offers
                   if o.get("operation")=="buy" and o.get("status")=="ok")
    allowed = {}
    for action in choices:
        price = (action.get("terms") or {}).get("price")
        if action.get("kind")=="buy" and type(price) is int and action.get("id"):
            key = (action.get("target"),price)
            allowed[key] = action["id"] if key not in allowed else None
    costs = []
    for i, offer in enumerate(offers,1):
        price = offer.get("price")
        if (offer.get("operation") != "buy" or offer.get("status") != "ok" or
                offer.get("name") == "血孩子" or type(price) is not int or not 0 <= price <= cash or
                offer.get("affordable") is False):
            continue
        tag = (offer.get("name"),price)
        if not allowed.get(tag) or seen[tag]!=1 or offer.get("canonical")=="血孩子":
            continue
        row = dict(offer=i, choice=allowed[tag], cash_left=cash-price)
        for key in ("necessary","reserve"):
            minimum = budget.get(key)
            if type(minimum) is int and cash-price < minimum:
                row[key+"_short"] = minimum - (cash-price)
        if certain and offer.get("kind")=="part":
            need = 4 if offer.get("canonical")=="多生苔藓" else 1
            if cap-used < need:
                row["space_short"] = need - (cap-used)
        costs.append(row)
    if costs:
        out["single_buy"] = costs
        out["note"] = ("offer 对应 state.offers 的序号（从1起），choice 对应本轮可买操作。每行只算单独购买这一件。necessary_short 是必要预留缺口，"
                       "reserve_short 是计划预留缺口，space_short 含多生苔藓附赠的三格。核对本轮可选操作和首领战力。")
    if certain:
        names = Counter(p.get("canonical") for p in inventory.get("parts",()))
        delta = 4*names["板藤"] + names["多生苔藓"]
        if delta:
            out["appraisal_per_receipt"] = dict(
                increase=delta, note="按当前持有量每实际获得一件零件的条件增估。买种子和培育出零件分别核实，未卖出不计现金。")
    return out

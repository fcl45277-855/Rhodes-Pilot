"""bfpilot.shop_memory - which shop node the player is in, entry / leave persistence, revisit gate.  Owner: F (state).

A shop is identified by the OFFICIAL floor number and its MAP CELL (the floor frame of FloorMemory), never by its name:
two 秘境行商 on one floor are two shops, and a 诡意行商 next to a visited 秘境行商 is a new shop.  Live 2026-11-27
(session 20261127-101220, floor 2 甜美的伤口, template floor-2-08): step 1624 walked into 未知的诡秘(2,1), revealed as
秘境行商·机械师的园圃; step 1665 walked into 秘境行商(2,1) again - the same node (same cell, same shelf with the five
items it had sold out).  The old bookkeeping keyed the shop by the player cell of the last MAP frame (the cell the walk
STARTED from: (3,1) then (2,0)) and the shop policy keyed its visit memo by the name 「2|秘境行商」, reset on leaving:
the re-entry was counted as a new shop, the seed-animation frames counted a phantom second visit, and the node's
「卖 3 件 +8」 counter started again at (2,0).

  * entry (first SHOP page while flags.shop_here is empty): the cell is the executed hop's target (flags._last_go,
    written by state._mark_go when the GO was executed, not older than the last map frame); FloorMemory.shops[cell]
    .visits += 1; the node memo becomes the shop kind (the map shows ★ on it while the player stands there).
  * every page until the next MAP page belongs to this visit (shop / confirm / seed planting / its animation /
    investment / waits) - a restarted pilot reads flags.shop_here from the saved state and continues the same visit;
  * leave is CONFIRMED by the first map page (the player stands on the shop cell); ShopMemo.done = True and the trip
    [entered, left] goes to flags.shop_trips.  A floor change also ends it.
  * rebase (state._rebase_start_frame): every cell-keyed shop flag moves with the floor memory.

Re-entering a visited shop opens the same page (step 1666: shelf unchanged, sold-out slots still sold out, 离开 works
and costs no AP).  The route keeps such a cell a STOP (route.STAY_STOP_KINDS; also when the player stands on it), so
walking through it is planned as a re-entry, not as a free step.
"""
from __future__ import annotations

from typing import Any, Optional

from bfpilot import types as T
from bfpilot.types import NodeKind, RunState, ShopMemo

SHOP_HERE = "shop_here"          # flags: {"floor", "cell", "key", "kind", "name", "entered_step", "visit_no", "src", ...}
TRIPS = "shop_trips"             # flags: {"<floor>|<c,r>": [[entered_step, left_step | None], ...]}
MAP_SEEN = "_map_seen"           # flags: {"step", "box"} of the last absorbed map frame
# flags keyed "<floor>|<c,r>" that name a shop node (moved by rebase_flags)
CELL_KEYED_FLAGS = ("sell3_nodes", "shop_left_wanted", "floor4_move_stock", "secret_no_legs", TRIPS)
KIND_LABEL = {"strange": NodeKind.STRANGE_SHOP, "secret": NodeKind.SECRET_SHOP}
SHOP_MEMORY_ON = True            # test switch
AP_RESTOCK = {"重弹簧", "一次性喷气背包"}
LATE_MOVERS = {"结构性原理", "力反馈方向盘", "报废轮子", "试作外骨骼"}


def observe_family(memo, shop):
    """A generic shop name or a single readable item does not identify a specialist shop."""
    if shop.kind != "secret" or shop.tab != "buy":
        return
    from bfpilot.policy_loot import item_category
    names = {i.name for i in shop.items if not i.sell} | set(shop.next_row or [])
    groups = {}
    for name in names:
        category = item_category(name)
        if category in ("move", "concept", "natural"):
            groups.setdefault(category, set()).add(name)
    if len(groups) > 1:
        memo.stock_family = "mixed"
    elif len(groups) == 1:
        family, stock = next(iter(groups.items()))
        if memo.stock_family and memo.stock_family != family:
            memo.stock_family = "mixed"
        elif len(stock) >= 2:
            memo.stock_family = family


def _floor_mem(st: RunState, floor: Optional[int] = None):
    f = st.floor if floor is None else floor
    return (st.floors or {}).get(str(f)) if f is not None else None


def here(st: RunState) -> Optional[dict]:
    """The shop visit in progress on the current floor (None outside a shop)."""
    h = (st.flags or {}).get(SHOP_HERE)
    if isinstance(h, dict) and h.get("floor") == st.floor:
        return h
    return None


def node_key(st: RunState, floor: Optional[int]) -> Optional[str]:
    """'<floor>|<c,r>' of the shop being visited (None when not in a shop or the cell is unknown)."""
    h = here(st)
    if h is None or h.get("cell") is None or (floor is not None and h.get("floor") != floor):
        return None
    return f"{h['floor']}|{T.cell_key(tuple(h['cell']))}"


def memo_here(st: RunState) -> Optional[ShopMemo]:
    h = here(st)
    fm = _floor_mem(st)
    if h is None or fm is None:
        return None
    return fm.shops.get(h.get("key"))


def resolve_cell(st: RunState) -> tuple[Optional[T.Cell], str]:
    """Cell of the shop just entered: the executed hop's target when that hop is newer than the last map frame."""
    lg = (st.flags or {}).get("_last_go")
    ms = (st.flags or {}).get(MAP_SEEN) or {}
    if isinstance(lg, dict) and lg.get("floor") == st.floor and isinstance(lg.get("cell"), (list, tuple)) \
            and len(lg["cell"]) == 2 and int(lg.get("step") or 0) >= int(ms.get("step") or -1):
        return (int(lg["cell"][0]), int(lg["cell"][1])), f"本次移动的目标格(step {lg.get('step')})"
    return None, "店格未知(没有对应的已执行移动)"


def plan_purpose(st: RunState, cell: Optional[T.Cell]) -> str:
    """What the floor plan entered this cell for: 'visit' (valued stop), 'reposition' (a corridor the plan had to
    cross), 'exit', or '' (not in the plan / unknown)."""
    if cell is None:
        return ""
    lg = (st.flags or {}).get("_last_go") or {}
    if lg.get("purpose"):
        return str(lg["purpose"])
    fp = (st.flags or {}).get("floor_plan") or {}
    for leg in fp.get("legs") or []:
        if tuple(leg.get("dst") or ()) == tuple(cell):
            return str(leg.get("purpose") or "")
    return ""


def enter(st: RunState, shop: Any, step: int) -> list[str]:
    """First page of a shop visit.  Returns log notes (why this is a first / repeated entry and where the cell came from)."""
    fm = _floor_mem(st)
    if fm is None or not SHOP_MEMORY_ON:
        return []
    cell, src = resolve_cell(st)
    kind = getattr(shop, "kind", "other")
    key = T.cell_key(cell) if cell is not None else f"step{step}"
    memo = fm.shops.get(key)
    if memo is not None and memo.kind != kind and memo.visits:
        # one map node holds one shop: a different kind on the same cell means the cell mapping is off - never merge
        key = f"{key}#{kind}"
        memo = fm.shops.get(key)
        src += f"; 同格已记的是 {fm.shops[T.cell_key(cell)].kind} 店, 分开记(店型不符)"
    if memo is None:
        memo = ShopMemo(kind=kind, cell=cell)
        fm.shops[key] = memo
    memo.visits += 1
    memo.done = False
    trips = dict(st.flags.get(TRIPS) or {})
    tk = f"{st.floor}|{key}"
    prev = list(trips.get(tk) or [])
    trips[tk] = prev + [[step, None]]
    st.flags[TRIPS] = trips
    if cell is not None:
        nm = fm.nodes.get(key)
        want = KIND_LABEL.get(kind)
        if nm is not None and want is not None and nm.kind != want:
            nm.label, nm.kind = want.value, want
        if nm is not None:
            nm.visited = True
    purpose = plan_purpose(st, cell)
    st.flags[SHOP_HERE] = {"floor": st.floor, "cell": list(cell) if cell is not None else None, "key": key,
                           "kind": kind, "name": getattr(shop, "name", ""), "entered_step": step,
                           "visit_no": memo.visits, "src": src, "purpose": purpose,
                           "box_before": ((st.flags.get(MAP_SEEN) or {}).get("box"))}
    where = f"({cell[0]},{cell[1]})" if cell is not None else "(格未知)"
    if memo.visits == 1:
        return [f"shop {getattr(shop, 'name', '')} @{where} 首次进入 [{src}]"]
    last = prev[-1] if prev else None
    left = f"上次 step {last[0]} 进、step {last[1]} 确认离开" if last and last[1] else "上次离开未确认"
    why = {"visit": "路线为回访收益进店", "reposition": "路线必须途经(走进去就会打开商店)"}.get(purpose, "路线目的未记录")
    return [f"shop {getattr(shop, 'name', '')} @{where} 第{memo.visits}次进入 = 已访店({left}; {why}) "
            f"[{src}]: 不按新店算, 只做有净收益的操作"]


def leave(st: RunState, step: int, *, player_cell: Optional[T.Cell] = None, reason: str = "地图页") -> list[str]:
    """The visit ended (first map page after the shop, or a floor change)."""
    h = (st.flags or {}).get(SHOP_HERE)
    if not isinstance(h, dict):
        return []
    st.flags.pop(SHOP_HERE, None)
    fm = _floor_mem(st, h.get("floor"))
    notes = []
    key = h.get("key")
    if fm is not None and key in fm.shops:
        memo = fm.shops[key]
        memo.done = True
        memo.appraisal_on_leave = st.flags.get("appraisal_hud")
        memo.restock_prices = dict(h.get("restock_prices") or {})
        memo.free_on_leave = h.get("shop_free")
        if isinstance(h.get("stock"), list):
            # the shelf as it was LEFT (no restock is assumed): macroplan.shop_revisit_value reads these names
            memo.shelves = [list(h["stock"])]
        if h.get("cell") is None and player_cell is not None and h.get("floor") == st.floor:
            # the entry cell was unknown: after leaving, the player stands on the shop (official map frame)
            nk = T.cell_key(player_cell)
            if nk not in fm.shops:
                memo.cell = tuple(player_cell)
                fm.shops[nk] = fm.shops.pop(key)
                trips = dict(st.flags.get(TRIPS) or {})
                old = trips.pop(f"{h['floor']}|{key}", None)
                if old is not None:
                    trips[f"{h['floor']}|{nk}"] = old
                st.flags[TRIPS] = trips
                notes.append(f"店格按离店后地图上的我所在格补上: {nk}")
                key = nk
    trips = dict(st.flags.get(TRIPS) or {})
    tk = f"{h.get('floor')}|{key}"
    lst = [list(x) for x in trips.get(tk) or []]
    if lst and lst[-1][1] is None:
        lst[-1][1] = step
        trips[tk] = lst
        st.flags[TRIPS] = trips
    where = f"({h['cell'][0]},{h['cell'][1]})" if h.get("cell") is not None else key
    msg = f"离开商店 {h.get('name', '')} @{where} 已确认({reason} step {step})"
    if player_cell is not None and h.get("cell") is not None and tuple(player_cell) != tuple(h["cell"]) \
            and h.get("floor") == st.floor:
        msg += f"; 注意: 离店后地图定位在 {tuple(player_cell)}，与进店格 {tuple(h['cell'])} 不同(保留进店格)"
    return notes + [msg]


def note_map(st: RunState, step: int, box: Optional[int]) -> None:
    st.flags[MAP_SEEN] = {"step": step, "box": box}


def rebase_flags(st: RunState, floor: int, dx: int, dy: int) -> None:
    """state._rebase_start_frame moved the floor memory by (dx, dy): move the cell-keyed shop flags with it."""
    pre = f"{floor}|"

    def mv(k: str) -> str:
        if not k.startswith(pre):
            return k
        rest = k[len(pre):]
        cell, sep, tail = rest.partition("#")
        try:
            c = T.key_cell(cell)
        except Exception:                               # noqa: BLE001 - 'step<N>' keys stay
            return k
        return pre + T.cell_key((c[0] + dx, c[1] + dy)) + sep + tail

    for name in CELL_KEYED_FLAGS:
        d = st.flags.get(name)
        if isinstance(d, dict) and d:
            st.flags[name] = {mv(k): v for k, v in d.items()}
    h = st.flags.get(SHOP_HERE)
    if isinstance(h, dict) and h.get("floor") == floor and h.get("cell") is not None:
        c = (h["cell"][0] + dx, h["cell"][1] + dy)
        h["cell"] = [c[0], c[1]]
        cell, sep, tail = str(h.get("key") or "").partition("#")
        h["key"] = T.cell_key(c) + sep + tail


def trips_of(st: RunState, floor: Optional[int], cell: Optional[T.Cell]) -> list:
    if floor is None or cell is None:
        return []
    return list(((st.flags or {}).get(TRIPS) or {}).get(f"{floor}|{T.cell_key(tuple(cell))}") or [])


# ---- revisit value (policy_nodes.node_value_why → visited shop) ------------------------------------------------
def revisit_value(gn: Any, ctx: Any, vars: Optional[dict], base: tuple[float, str]) -> tuple[float, str]:
    """A visited shop is never priced as a new shop (node_value_why already routes visited shops here).
    `base` = macroplan.shop_revisit_value(...) (the whole-run plan's explicit purposes: 回访补货 for an unmet hold, 增值后
    第二次进黄店提现, 钱多了回店买上次买不起的 VOD-YY-RT-01, 触须补货 …).  This gate only uses the shop's own record:
      · a third planned entry needs a verified floor-five 文明开化 restock; otherwise it stays a corridor stop if forced;
      · the 「再卖 3 件 +8」 part of the 多边 +8 is gone once this cell's 3-sale bonus was paid → only the entry moss.
    The route still enters a 0-value visited shop as a corridor when the floor's exit lies behind it (route.py)."""
    rv, why = base
    if not SHOP_MEMORY_ON:
        return rv, why
    st = ctx.state
    floor = (vars or {}).get("floor")
    fm = _floor_mem(st, floor)
    cell = getattr(gn, "cell", None)
    memo = fm.shops.get(T.cell_key(tuple(cell))) if fm is not None and cell is not None else None
    if memo is None:
        return rv, why
    tag = f"已访店({cell[0]},{cell[1]}) 进过{memo.visits}次"
    if floor == 1 and "文明开化" in (st.squad_name or "") and memo.kind == "strange" and fm.battles_done >= 3:
        from bfpilot import bank
        last = bank.session(st)
        ap = (vars or {}).get("ap")
        target = bank.cash_target(ctx) if bank.mode(ctx) == "reserve" else 0
        if (bank.mode(ctx) == "reserve" and isinstance(st.ingots, int) and target - st.ingots >= 6
                and isinstance(ap, int) and ap >= 3 and fm.player_cell
                and sum(abs(a-b) for a, b in zip(fm.player_cell, cell)) == 1
                and last.get("visit") == f"1|{T.cell_key(cell)}#{memo.visits}"
                and last.get("closed") and last.get("dir") == "withdraw" and last.get("moved", 0) > 0
                and last.get("cash") == target and isinstance(last.get("balance"), int)
                and last["balance"] - bank.keep_balance(ctx) >= 6
                and ctx.step - (last.get("seen_step") or 0) > bank.SESSION_TTL):
            return max(rv, 45.0), tag + "，一层三战后可顺路回绿店补玩家设定的现金储备（凉笙 12:34）"
    if (floor == 5 and "文明开化" in (st.squad_name or "") and memo.kind == "secret"
            and memo.stock_family in ("concept", "natural") and memo.visits):
        return 0.0, tag + "，五层概念体／自然物黄店不为补货再走一趟（学集裁判09 25:26）"
    if ("文明开化" in (st.squad_name or "") and floor in (2, 4, 5) and memo.kind == "secret"
            and memo.visits in (1, 2) and (memo.visits == 1 or floor == 5)
            and memo.free_on_leave is not None and memo.free_on_leave <= 1
            and st.box_count is not None and st.box_cap is not None and st.box_cap - st.box_count >= 2
            and st.ingots is not None and (vars or {}).get("ap") is not None and vars["ap"] >= 3):
        affordable = [n for n, price in memo.restock_prices.items()
                      if n in AP_RESTOCK and n in (memo.shelves[-1] if memo.shelves else [])
                      and 0 < price <= st.ingots]
        player = fm.player_cell
        adjacent = player is not None and sum(abs(a - b) for a, b in zip(player, cell)) == 1
        can_buy_both = len(affordable) >= 2 and sum(memo.restock_prices[n] for n in affordable) <= st.ingots
        # One detour for one free hop is not a gain. Adding a return to the route needs two affordable
        # free hops and room for both after retaining a spare slot. The route solver checks actual connectivity.
        enough_space = st.box_cap - st.box_count >= 3
        if affordable and (rv > 0 or (adjacent and enough_space and can_buy_both)):
            return max(rv, 35.0), f"{tag}，上次包紧、现在已腾格，可回购仍在架的{'、'.join(affordable)}（凉笙 51:29；学集裁判09 21:40）"
    if memo.visits >= 2:
        return 0.0, tag + ": 不再回访(只在必须途经时当通道)"
    if (floor == 5 and "文明开化" in (st.squad_name or "") and memo.stock_family == "move"
            and memo.visits == 1 and st.target_ending in ("II", "III", "IV") and fm.player_cell
            and sum(abs(a-b) for a, b in zip(fm.player_cell, cell)) == 1 and (vars or {}).get("ap", 0)
            and vars["ap"] >= 3 and st.box_count is not None and st.box_cap is not None
            and st.box_cap - st.box_count >= 2 and isinstance(st.ingots, int)):
        left = set(memo.shelves[-1]) if memo.shelves else set()
        held = {p.name for p in st.parts}
        buys = [n for n in LATE_MOVERS & left - held if 0 < memo.restock_prices.get(n, 0) <= st.ingots]
        if "结构性原理" in buys or len(buys) >= 2 and sum(sorted(memo.restock_prices[n] for n in buys)[:2]) <= st.ingots:
            return max(rv, 35.0), f"{tag}，隔壁加工品黄店有买得起的大飞或两种直线件可留给后续楼层（学集裁判09 25:26）"
    if rv <= 0:
        return 0.0, tag + ": 没有明确的回访收益(只在必须途经时当通道)"
    return rv, tag + "; " + why

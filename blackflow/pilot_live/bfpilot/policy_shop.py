"""bfpilot.policy_shop - shops, seeds, and the investment pages (never used) (DESIGN §8.6).  Owner: D.

Every public decide_* returns a `Decision` whose (action, reason, cites) is the (choice, reason, citation)
triple.  wants() / sell_list() return ranked tuples that carry their own why + cites.

H-02 (never withdraw / deposit 前瞻性投资) has NO code path here:
  * decide_investment / decide_investment_confirm only ever return a CANCEL (算了 / 取消) or a STOP;
  * no function in this module builds or picks an action whose target is the bank (余额N / 投资入口 /
    余额提取 / 确认提取), and policy_loot.final_check turns any such action into a STOP as a last resort;
  * PilotConfig.allow_withdraw_investment is deliberately never read.

Rules: R-SH-01..07, R-SH-10..17 (secret merchant 黄店), R-SH-20..26 (strange merchant 绿店), R-SH-12 / C-08
(seeds), R-SH-13 (refresh caps), R-SH-16 (白模 / 涂装), R-F-13, R-L-32, H-02, H-05.

Knowledge integration 2026-11-11 (policy_overlays/30_shop.json, report pilot_specs_pending/integration/
shop_parts_relics.md): 文明开化一层保姆券 / 典训, 双沙盘例外, 起飞 / 浮空 / 弹药藏品跳过, Ⅳ高估价清店, Ⅳ热水壶典训格,
板藤涨估价买卖, 五层起黄店只买移动件, N9+ 过层税, 黄店临时背包, 重弹簧 / 小八界不叠, 果腹 1 次件, Ⅳ白模鸟, 文明开化圆石
白模鸟, 白模坎诺特（买入 + 刷新后卖 ≥50 自然物）, 霜晶树 / 恋心草 / 光彩松露卖出条件, 树海贵宾套餐估价 ≥250, N16 刷新价,
三层少刷, 六层活木抢店条件（只写进离开理由，从不抢）。
Chunk 2: 锈蚀的铁锤清店门槛 200 / 140, 精锐X招募券（只出 5★）, 一层竞技场贵宾券例外 + 16 锭档豁免（集点卡）, 板藤 / 苔藓先买,
二层霜晶树（行动力溢出 + ≥3 仗）例外与回卖, 涂装阿戈尔手上高价值自然物多时不买, 白模藏品池提示, 黄店刷完无腿标记,
笼控器卖出层数读数据, 结局Ⅱ「优先沙盘α」开关（默认关）。
Chunk 3: 结局Ⅳ二层谒日之祈留 10 锭, 一层 ≥3 诡秘绿店留 30 / 计划不期留 10, 文明开化白模坎诺特一二层就买, 自然物型黄店买种子
不刷, 悲伤的红六层叠零件, 涂装阿戈尔囤 5 条 / 文明开化箱容门槛 / 多边五层养涂装门槛, 结局Ⅲ生吃白模鱼, 金酒之杯 / 塔露拉攻速藏降权,
后期刷新找金酒之杯 / 薄行囊, 过藏 12 锭档, 典训池推进 + 第 7 种刷新, 玉米招募后再卖, 多边一层只买 4 类 / 双板藤卖玉米 /
五层卖非玉米自然物 / 额外刷新只在三层, 刷新洞热水壶 + 玉米, 卖自然物凑钱一次算好（最小溢出）, 文明开化一层高卢插序。
"""
from __future__ import annotations

import dataclasses
import re
from typing import Any, Optional

from bfpilot import types as T
from bfpilot.types import (Action, ActKind, Alternative, Ctx, Decision, DecisionKind, Expect, Page, PageKind,
                           Pending, Safety, ShopItem, ShopPage)
from bfpilot import bank as BK                # PilotConfig.bank_mode: guide (old) / off / reserve (threshold bank)
from bfpilot import inventory as INV          # parts ledger: verified trades / planting -> state.parts (live 2026-11-27)
from bfpilot import shop_memory as SM         # the shop NODE (floor + map cell) being visited (live 2026-11-27)
from bfpilot import jinwu as JW               # user 2026-11-11 20:00 金乌 wins (CIV-61 deposit only)
from bfpilot import policy_loot as L          # D-internal helpers (same owner): context readers, value model
from bfpilot import civ_inventory as CI       # 文明开化 DLC1 shop / backpack rules (2026-12-03)
from bfpilot import policy_ops as O           # squad profile helpers (文明开化 / 多边贸易 / 通用)

BUY_MIN_SCORE = 50.0           # [推断] below this a shelf item is not worth cash
CRITICAL_SCORE = 85.0          # [推断] items this good may dip into the cash reserve (never below 0)
_FULLMAP = ("结构性原理", "老妈妈的融雪", "坎诺特的触须", "一次性喷气背包")


# ==========================================================================================================
# per-visit memory (RunState.flags['shop_visit'], written through Decision.memo)
# ==========================================================================================================
BUY_TAB_DEFAULT = (1159, 135)   # LRG #89: buy tab seen at 1159,135 (F4) / 1152,134 (F3) on 诡意行商 / 秘境行商


_SHOP_KIND_NAME = {"strange": "诡意行商", "secret": "秘境行商"}


def shop_base_name(name: str, kind: Optional[str] = None) -> str:
    """BUG-YY-01 (余余银 BV1npW16tEU5 1:28:00–1:30:03): ark reads the same 黄店 as 「秘境行商·机械师的园圃」 on the buy tab
    and 「秘境行商」 (or just 「行商」) on the sell tab → the visit key changed and the visit memo reset (sell tab ↔ buy tab
    loop, 60+ switches offline).  The base name drops the 「·…」 suffix; a known kind names the shop by its kind."""
    k = L.key(name or "")
    for sep in ("·", "・", "•", "‧"):
        k = k.split(sep)[0]
    return _SHOP_KIND_NAME.get(str(kind or ""), k)


def _visit_key(shop: ShopPage, floor: Optional[int], ctx: Optional[Ctx] = None) -> str:
    """The visit memo's key: the shop NODE 「floor|c,r」 (shop_memory, official floor + map cell) when known - two
    shops of the same name on one floor are two visits (live 2026-11-27: 秘境行商(2,1) / 诡意行商(1,1) on floor 2);
    else the old name key 「floor|秘境行商」 (BUG-YY-01: the same shop is read with / without its 「·…」 suffix)."""
    nk = SM.node_key(ctx.state, floor) if ctx is not None else None
    if nk is not None:
        return nk
    return f"{floor}|{shop_base_name(shop.name, shop.kind)}"


def _same_visit_key(stored: Any, key: str) -> bool:
    """A stored visit key (also an old-format 「floor|秘境行商·机械师的园圃」 one) names the same visit as `key`."""
    if not isinstance(stored, str):
        return False
    if stored == key:
        return True
    fl, _, nm = stored.partition("|")
    kind = next((k for k, v in _SHOP_KIND_NAME.items() if shop_base_name(nm) == v), None)
    return f"{fl}|{shop_base_name(nm, kind)}" == key


def _visit(ctx: Ctx, shop: ShopPage, floor: Optional[int]) -> dict:
    v = ctx.state.flags.get("shop_visit") if isinstance(ctx.state.flags, dict) else None
    key = _visit_key(shop, floor, ctx)
    if isinstance(v, dict) and _same_visit_key(v.get("key"), key) and _same_entry(ctx, v):
        out = dict(v)
        for k in ("bought", "sold", "fodder_bought", "plank_bought", "trades"):
            if k in out or k != "trades":
                out[k] = list(out.get(k) or [])
        return out
    out = {"key": key, "sell_checked": False, "seeds_done": False, "rows_scrolled": False,
           "refreshes": 0, "bought": [], "sold": [], "fodder_bought": [], "filler": None, "fodder_resold": False,
           "plank_bought": [], "refresh_done": False, "kannote_sold": False, "legs_seen": False, "trades": []}
    h = SM.here(ctx.state)
    if h is not None:
        out["entered_step"] = h.get("entered_step")
        if int(h.get("visit_no") or 1) >= 2:
            out.update(_revisit_start(ctx, shop, floor, h))
    return out


def _same_entry(ctx: Ctx, v: dict) -> bool:
    """A stored visit memo belongs to the current entry (a re-entry of the same node starts a new memo)."""
    h = SM.here(ctx.state)
    if h is None or "entered_step" not in v:
        return True
    return v.get("entered_step") == h.get("entered_step")


def _revisit_start(ctx: Ctx, shop: ShopPage, floor: Optional[int], h: dict) -> dict:
    """Live 2026-11-27 (step 1666, 秘境行商(2,1) entered again): an already-visited shop is not shopped again from scratch.
    The shelf stays (sold-out slots stay sold out; no restock is assumed), the node's 3-sale +8 stays paid (sell3 per
    cell), its refresh cycle stays finished unless the reason to come back is 「钱多了回店买上次买不起的」 (VOD-YY-RT-01:
    the shelf and the refresh price stay).  Selling what is held now (the entry moss) and buying a still-wanted
    affordable item remain normal decisions on fresh holdings."""
    nk = SM.node_key(ctx.state, floor)
    rec = ((ctx.state.flags or {}).get(REVISIT_FLAG) or {}).get(nk) if nk else None
    cash = ctx.state.ingots
    grown = (isinstance(rec, dict) and isinstance(cash, int)
             and cash >= int(rec.get("need_cash") or rec.get("min_price") or 0)     # GREEN-BUDGET-1204
             and cash > int(rec.get("cash") or 0))
    memo = SM.memo_here(ctx.state)
    legs = any(L.item_category(n, ctx) == "move" and L.key(n) not in _FULLMAP
               for sh in (memo.shelves if memo is not None else []) for n in sh)
    saved = ((ctx.state.flags or {}).get("shop_refresh_saved") or {}).get(nk) or {}
    redeem = bool(floor == 4 and shop.kind == "secret" and h.get("purpose") == "visit"
                  and saved.get("visit") == h.get("visit_no") and saved.get("refreshes") == _refreshes_this_floor(ctx, shop, floor)
                  and not ctx.state.flags.get("parts_partial") and ctx.state.box_count == len(ctx.state.parts)
                  and _directed_move_uses(ctx) <= 1)
    return {"redeem_refresh": redeem, "revisit": int(h.get("visit_no") or 2), "purpose": h.get("purpose") or "",
            "refresh_done": not (grown or redeem), "refreshes": int(getattr(memo, "refreshes", 0) or 0),
            "legs_seen": legs, "revisit_cash_grew": bool(grown)}


# ---- 多边贸易「同一行商节点卖 3 件 +8 锭」(CC-MB-02, MB-07 / MB-31) ----------------------------------------------
# Counted per shop NODE (the floor memory's player cell, else floor|shop name) in flags.sell3_nodes; the game
# pays the +8 once per node (shop_recycle_reward limit=1).  Every confirmed sale at the node counts.
SELL3_BONUS = 8
CASH_RECHECK_ON = True      # test switch: run 29 F3 — unchanged 锭 right after a buy / sell → look once more
BUYTAB_WAIT_ON = True       # test switch: run 29 F3 — no buy tab on the sell page → look again before the fallback
BUYTAB_WAIT_MAX = 3         # run 30 F3: one look was not enough


def node_key(ctx: Ctx, shop: ShopPage, floor: Optional[int]) -> str:
    nk = SM.node_key(ctx.state, floor)       # live 2026-11-27: the shop's own cell, not where the walk started
    if nk is not None:
        return nk
    fm = ctx.state.floors.get(str(floor)) if floor is not None else None
    if fm is not None and fm.player_cell is not None:
        return f"{floor}|{T.cell_key(tuple(fm.player_cell))}"
    return f"{floor}|{L.key(shop.name)}"


def sell3_count(ctx: Ctx, node: str) -> int:
    d = (ctx.state.flags or {}).get("sell3_nodes")
    return int(d.get(node, 0) or 0) if isinstance(d, dict) else 0


def sell3_done_here(ctx: Ctx, shop: ShopPage, floor: Optional[int]) -> bool:
    return sell3_count(ctx, node_key(ctx, shop, floor)) >= 3


def node_visits(ctx: Ctx, floor: Optional[int]) -> int:
    """How many times this shop node was entered (state._absorb_shop counts it; 1 when unknown)."""
    memo = SM.memo_here(ctx.state)
    if memo is not None:
        return max(1, int(memo.visits))
    fm = ctx.state.floors.get(str(floor)) if floor is not None else None
    if fm is None or fm.player_cell is None:
        return 1
    memo = fm.shops.get(T.cell_key(tuple(fm.player_cell)))
    return max(1, int(memo.visits)) if memo is not None else 1


def starts_with_moss(ctx: Ctx) -> Optional[bool]:
    v = O.flag_or_var(ctx, "starts_with_moss")
    return None if v is None else bool(v)


def keep_tutorial_moss(ctx: Ctx) -> bool:
    """MB-08 (conditional override): 鳔 (starts_with_moss) → sell the moss on floor 1; else keep it for floor 2."""
    if starts_with_moss(ctx) is True:
        return False
    return bool(L.pdget(ctx, "shops.strange_merchant.floor1_keep_tutorial_moss", True))


def _held_now(ctx: Ctx, visit: Optional[dict]) -> list[str]:
    """Held part names during a visit.  With the parts ledger (visit['trades']): state.parts already holds every trade
    state applied (inventory.apply_trade) -> only the trades verified on THIS frame (memo not applied yet) are
    added / removed.  Old visit memos (no 'trades'): state.parts − sold + bought as before."""
    names = list(L.held_parts(ctx))
    if INV.INVENTORY_LEDGER_ON and isinstance(visit, dict) and "trades" in visit:
        done = set((ctx.state.flags or {}).get(INV.LEDGER_IDS) or [])
        for t in visit.get("trades") or []:
            if t.get("id") in done:
                continue
            if t.get("op") == "sell":
                i = next((j for j, n in enumerate(names) if L.same_name(n, str(t.get("name") or ""))), None)
                if i is not None:
                    names.pop(i)
            elif L.is_part(L.item_category(str(t.get("name") or ""), ctx)):
                names.append(str(t.get("name")))
        return names
    for s in (visit or {}).get("sold") or []:
        for i, n in enumerate(names):
            if L.same_name(n, s):
                names.pop(i)
                break
    for b in (visit or {}).get("bought") or []:
        if L.is_part(L.item_category(b, ctx)):
            names.append(b)
    return names


def _fodder_rank(name: str, ctx: Ctx, floor: int, visit: Optional[dict], held: list[str]
                 ) -> Optional[tuple[int, str]]:
    """Which own part may be sold to fill the 3 sales of this node, and in what order (MB-07 / MB-08 / MB-17)."""
    k = L.key(name)
    if any(L.same_name(k, b) for b in (visit or {}).get("fodder_bought") or []):
        return 0, "刚买来凑数的零件"
    cnt = lambda n: sum(1 for h in held if L.same_name(h, n))      # noqa: E731
    if k == "枯苔藓球":
        if floor <= 1 and keep_tutorial_moss(ctx):
            return None
        return 1, "免费枯苔藓球"
    if k == "多生苔藓":
        if cnt("板藤") >= 1 or cnt("多生苔藓") >= 2:
            return None                            # 有板藤 / 多苔藓配合：留着在黄店涨价（R-SH-15）
        return 2, "多生苔藓没有板藤 / 多苔藓配合"
    if k in ("浪花", "种荚"):
        return 3, f"{k} 是要砍的自然物"
    if k in ("血蕈", "雾滚草", "血橙") and floor >= 3 and not (k == "雾滚草" and "踏足" in (ctx.state.squad_name or "")):
        return 4, f"{k} 是三层的启动资金，可以卖"
    if L.item_category(name, ctx) == "move" and not L.never_discard(name, ctx):
        moves = [h for h in held if L.item_category(h, ctx) == "move"]
        if len(moves) > 6 and not (k == "标准引擎" and cnt("标准引擎") <= 1):
            return 5, "加工品超过 6 件，多余的卖 1 锭"
    return None


def _sell3_fodder(shop: ShopPage, ctx: Ctx, floor: int, visit: Optional[dict], already: list[ShopItem]
                  ) -> tuple[list[tuple[ShopItem, str, list[str]]], str]:
    """Extra own parts to sell so that this node reaches 3 sales; empty when it cannot be completed this visit."""
    node = node_key(ctx, shop, floor)
    need = 3 - sell3_count(ctx, node)
    if need <= 0:
        return [], f"本节点已经卖满 3 件（+{SELL3_BONUS} 已触发），不再为它卖东西"
    held = [it.name for it in shop.items if it.sell and it.status == "ok"] or _held_now(ctx, visit)
    cands = []
    for it in shop.items:
        if not it.sell or it.status != "ok" or any(it is a for a in already):
            continue
        r = _fodder_rank(it.name, ctx, floor, visit, held)
        if r is not None:
            cands.append((r[0], it, r[1]))
    # M8: for the same expendable category, sell the cheapest piece to complete the three-sale bonus.
    cands.sort(key=lambda t: (t[0], t[1].price if t[1].price is not None else float("inf")))
    filler = 1 if (visit or {}).get("filler") else 0
    if len(already) + len(cands) + filler < need:
        return [], f"本节点还差 {need} 件，可卖的不够（{len(already) + len(cands)} 件{'，没有 2 锭零件可买' if not filler else ''}）"
    take = max(0, need - len(already))
    cites = ["MB-07", "R-SH-10", "shops.secret_merchant.multitrade"]
    return [(it, f"多边贸易：同一行商卖满 3 件 +{SELL3_BONUS} 锭（{why}）", cites) for _, it, why in cands[:take]], ""


def _filler_candidate(shop: ShopPage, ctx: Ctx, cash: Optional[int]) -> Optional[ShopItem]:
    """A ≤2 锭 part on the buy shelf to buy and sell at once when the node is 1 sale short (MB-07)."""
    best = None
    for it in shop.items:
        if it.sell or it.status != "ok" or it.price is None or it.price > 2:
            continue
        cat = L.item_category(it.name, ctx)
        if not L.is_part(cat) or cat == "seed" or L.never_discard(it.name, ctx):
            continue
        if cash is not None and it.price > cash:
            continue
        if best is None or it.price < best.price:
            best = it
    return best


def secret_shop_cash_check(ctx: Ctx, floor: int, cash: Optional[int], node_done: bool = False
                           ) -> tuple[Optional[bool], str, list[str]]:
    """Is there enough cash to make a 黄店 visit worth it?  For route / node scoring (policy_nodes).

    多边贸易 (conditional_overrides MB-07 / MB-21): the visit itself pays +2 (free moss, 鳍) and +8 (卖 3 件, when the
    node has not paid yet), so floor 3 needs cash + 2 + 8 ≥ 25 (≈15 before entering, 八云月 1:29, MB-C16) and the
    first 黄店 needs cash + 8 + 2 × sellable moss ≥ 20.  Other squads: first 黄店 cash ≥ 20, floor 3 no gate."""
    if cash is None:
        return None, "源石锭未知", ["H-07"]
    multi = L.is_multitrade(ctx)
    fin = O.lifegame_fin(ctx) is True
    bonus = (0 if node_done else SELL3_BONUS) if multi else 0
    first = not (ctx.state.flags or {}).get("visited_secret_merchant_f%d" % floor) and floor <= 2
    if multi and floor == 3:
        need = 25
        have = cash + bonus + (2 if fin else 0)
        return have >= need, f"三层进黄店：现金 {cash} + 苔藓 {2 if fin else 0} + 卖 3 件 {bonus} = {have}（要 ≥{need}）", \
            ["MB-21", "MB-C16"]
    if first:
        base = int(L.pdget(ctx, "thresholds.first_secret_shop_min_cash", 20))
        moss = sum(1 for n in L.held_parts(ctx) if L.same_name(n, "枯苔藓球")) if multi else 0
        have = cash + bonus + 2 * moss
        return have >= base, f"第一家黄店：现金 {cash}" + (f" + 卖 3 件 {bonus} + 苔藓 {2 * moss}" if multi else "") + \
            f" = {have}（要 ≥{base}）", ["MB-07" if multi else "R-SH-04", "thresholds.first_secret_shop_min_cash"]
    return True, "没有进店现金门槛", ["R-SH-04"]


def _refreshes_this_floor(ctx: Ctx, shop: ShopPage, floor: Optional[int]) -> int:
    n = int(ctx.state.counters.get(f"shop_refresh_f{floor}_{shop.kind}", 0) or 0)
    fm = ctx.state.floors.get(str(floor)) if floor is not None else None
    if fm is not None:
        for memo in fm.shops.values():
            if memo.kind == shop.kind:
                n = max(n, memo.refreshes)
    return n


# ==========================================================================================================
# reserves and scores
# ==========================================================================================================
def _reserve(shop: ShopPage, floor: int, ctx: Ctx) -> tuple[int, str]:
    """R-SH-04 cash that must remain after a purchase, raised to the macro plan's floor-exit cash (用户 2026-11-12
    宏观路线规划: 每层出层要带的钱, 如 四层末 ≥51 给五层不期 / 传奇团伙; 一层只用硬线 cash_min)."""
    v, why = _reserve_base(shop, floor, ctx)
    if floor >= 6:
        return v, why
    try:
        from bfpilot import macroplan as MP
        from bfpilot import policy_events as PE
        tv = PE.rule_vars(ctx)
        tv["floor"] = floor
        ct = MP.cash_targets(ctx, floor, tv)
    except Exception:                                    # noqa: BLE001 - a macro rule never breaks the shop
        return v, why
    want = ct.get("min")                     # only the hard line binds; cash_goal stays a checklist / announce target
    if want and int(want) > v:
        return int(want), f"宏观规划: {ct.get('why')}"
    return v, why


def _macro_reserve_exempt(it, shop: ShopPage, ctx: Ctx, floor: int, res: int) -> Optional[int]:
    """2026-11-14 (VOD session on BUG-QY-04): run 25-style 「锈刃-新典训 8 买不起」 with 57 锭 — the macro plan's
    floor-exit cash_min (MR3-mb_long-019, 白袜 「四五层进不期前要 ≥50」, medium confidence, not a user rule) was the
    reserve.  Every VOD treats the 新典训 (精二 promotion) as the main power spike and spends at the 诡意行商 before
    leaving the floor (M1; floor-exit 10% tax).  So a 新典训, or a collectible at a 诡意行商, only keeps the pre-macro
    reserve (_reserve_base).  None = no change.  shops.macro_reserve_exempt.enabled false switches it off."""
    if L.pdget(ctx, "shops.macro_reserve_exempt.enabled", True) is False:
        return None
    k = L.key(it.name)
    promo = k.endswith(L.key("新典训"))
    relic = shop.kind == "strange" and L.item_category(it.name, ctx) == "relic"
    if not (promo or relic):
        return None
    base, _w = _reserve_base(shop, floor, ctx)
    return int(base) if int(base) < int(res) else None


# VOD-TN-OP-01 + BUG-TN-01 (幻术杯 特南辛罗 BV1f7WD6KEWG 10:37–10:41: 一层诡意行商 10 锭先买 铁卫-新典训 8 → 机械师精二,
# 19:44 二层险路尽头再买谒日之祈; pilot S1x 「铁卫-新典训 买不起（10 锭，要留 10）」).  On floor 1 a 新典训 that promotes a
# member the pilot has (_dianxun_score > 0: main C / any present non-E2 target, temporary / hired never) outranks the F1
# 谒日之祈 reserve (prayer_reserve floors [1, 2]): only the floor's hard line stays — vod_tn.f1_dianxun_over_prayer
# .keep_by_profile (多边贸易 2: the profile's F1 lines 10 / 20 are MB-09 「打算一层拿谒日之祈时再加 10」-inclusive), else the
# squad's prayer-free hard line (文明开化 CIV-14 20; others 0).  Floor 2 keeps prayer_reserve unchanged.
TN_DIANXUN_KEY = "vod_tn.f1_dianxun_over_prayer"
TN_DIANXUN_ON = True                    # module switch (old exact tests patch it off)
TN_DIANXUN_CITES = ["VOD-TN-OP-01", "BUG-TN-01", "特南辛罗 BV1f7WD6KEWG 10:37"]


def _hard_line_no_prayer(floor: int, ctx: Ctx) -> int:
    """_reserve_hard without the 谒日之祈 part (floor 1)."""
    if floor > 1:
        return 0
    if L.squad_profile(ctx) == "文明开化":
        return int(L.pdget(ctx, "thresholds.floor1_exit_cash", 20))
    if L.is_multitrade(ctx):
        return int(L.pdget(ctx, "thresholds.floor1_exit_cash_multitrade", 5))
    return 0


def boss_risk_shop(ctx: Ctx, floor: Optional[int]) -> tuple[bool, str, dict]:
    """VOD-TN-RISK-01 (policy_nodes.boss_power_risk) seen from a shop: (on, why, cfg)."""
    try:
        from bfpilot import policy_nodes as PN          # lazy: policy_nodes imports policy_shop lazily too
        on, why = PN.boss_power_risk(ctx, floor)
        return bool(on), why, (PN.boss_risk_cfg(ctx) if on else {})
    except Exception:                                   # noqa: BLE001 - an extra rule never breaks the shop
        return False, "", {}


def risk_growth_sells(shop: ShopPage, ctx: Ctx, floor: int) -> list[tuple[float, ShopItem, str, list[str]]]:
    """VOD-TN-RISK-01 / VOD-TN-SH-01 (特南辛罗 BV1f7WD6KEWG 29:44 / 30:47: 霜晶树 ×2 / 玉米 / 生逝 / 苔藓 约 72 锭没卖就打
    boss 败北): at a 秘境行商 while the floor-3 boss risk is on, every growth natural on the sell tab is sold now (the
    floor-3 诡意行商 does not buy naturals) — 回声玉米 too (vod_tn.f3_boss_power_risk.sell_corn), the moss pump hold
    and the one-corn keep (VOD-QY-ECO-01) yield to it."""
    if shop.kind != "secret" or GR_F3_STRANGE_BUYS_NAT_ON:
        return []          # GR-F3-NAT (user 2026-11-15 「It buys them」): the floor-3 诡意行商 buys 自然物 → sold there
    on, why, cfg = boss_risk_shop(ctx, floor)
    if not on:
        return []
    names = [L.key(x) for x in cfg.get("sell_growth") or []]
    corn = L.key("回声玉米")
    out = []
    for it in shop.items:
        if not it.sell or it.status != "ok":
            continue
        k = L.key(it.name)
        if k not in names or (k == corn and cfg.get("sell_corn", True) is False):
            continue
        out.append((13.5 + (0.1 if k == corn else 0.0), it,
                    f"三层 boss 前要补战力：成长自然物 {k} 现在卖掉换钱进绿店（{why}）",
                    ["R-SH-11"] + TN_RISK_SELL_CITES))
    return out


TN_RISK_SELL_CITES = ["VOD-TN-RISK-01", "VOD-TN-SH-01", "特南辛罗 BV1f7WD6KEWG 29:44"]
# 2026-11-15 GUIDE-RECHECK GR-F3-NAT (user 「It buys them」; M-BH-02 / 手册01§4.7 「三层自然物 >60 去绿店卖」 kept): the VOD-TN
# claim 「三层诡意行商不收自然物」 is off — risk_growth_sells no longer dumps the growth naturals at the 黄店,
# policy_nodes.strange_goal_money counts naturals as 诡意行商 income from floor 3, and boss_risk_plan no longer gates the
# 诡意行商 behind a 秘境行商 to sell them first.
GR_F3_STRANGE_BUYS_NAT_ON = True
GR_F3_STRANGE_NAT_FLOOR = 3


# ---- 幻术杯 皮丶蛋丶丶 BV1BHWa6DEoq (多边贸易 望开 结局Ⅳ 194 藏; overlay 89j_vod_pd.json) ---------------------------------
# VOD-PD-ECO-01: 恋心草农场 — 8 锭买、每战 +6 估价、在下一家大绿店前卖（约 12 株 → 约 900 锭，本局的主要钱源）.  R-SH-11
# 「生命 ≤7 卖恋心草」 (w咸瑜, an author rule) yields while the farm holds: main C 精二 + the last battle perfect (0 漏怪,
# state.note_battle_outcome) + 目标生命 > sell_life_max (3).  Off again → sold at the next shop: 生命 ≤3 / main C not
# 精二 (R-SH-11 as before), any leak (sell_after_leak, every life), the risky floor-3 boss (89i risk_growth_sells) and the
# floor ≥5 / leaky-map rule (R-END-02) unchanged.  Buying: farm + perfect_streak ≥ buy_min_streak, price ≤ buy_max_price.
PD_FARM_KEY = "vod_pd.lovegrass_farm"
PD_FARM_ON = True                       # module switch (old exact tests patch it off)
PD_FARM_CITES = ["VOD-PD-ECO-01", "皮丶蛋丶丶 BV1BHWa6DEoq 43:07"]
# VOD-PD-SH-01: the next shop of the committed floor plan (flags.plan_ahead, VOD-ECON-GS-01 goal) is a 诡意行商 and cash +
# the naturals on this 黄店's sell tab ≥ min_total (150) → sell every natural here (板藤 only when the rest stays short of
# cash_goal — VOD-XL2-PV-01 板藤 last; one 回声玉米 stays — corn_keep_filter) and keep cash_goal (200) for the 绿店.
PD_PRESELL_KEY = "vod_pd.presell_before_strange"
PD_PRESELL_ON = True                    # module switch (old exact tests patch it off)
PD_PRESELL_CITES = ["VOD-PD-SH-01", "皮丶蛋丶丶 BV1BHWa6DEoq 2:00:12"]


def _pd_scope(ctx: Ctx, cfg: dict, floor: Optional[int]) -> bool:
    if not cfg or cfg.get("enabled") is False:
        return False
    profs = cfg.get("profiles")
    if isinstance(profs, list) and profs and L.squad_profile(ctx) not in profs:
        return False
    fl = cfg.get("floors")
    if isinstance(fl, list) and fl and (floor is None or int(floor) not in {int(x) for x in fl}):
        return False
    return True


def lovegrass_farm(ctx: Ctx, floor: Optional[int], buy: bool = False) -> Optional[str]:
    """VOD-PD-ECO-01: why the 恋心草 farm holds now (keep growing; buy=True: also buy more), else None."""
    if not PD_FARM_ON:
        return None
    cfg = _cfg(ctx, PD_FARM_KEY)
    if not _pd_scope(ctx, cfg, floor):
        return None
    fl = ctx.state.flags or {}
    if fl.get("last_battle_perfect") is not True:
        return None
    streak = int(fl.get("perfect_streak", 0) or 0)
    if streak < int(cfg.get("buy_min_streak", 2) if buy else cfg.get("keep_min_streak", 1)):
        return None
    if cfg.get("need_main_c_e2", True) and L.main_c_e2(ctx) is not True:
        return None
    life = ctx.state.life
    lmax = int(cfg.get("sell_life_max", 3))
    from bfpilot import policy_events as _pe
    win = _pe.WIN_LIFE_OFF_ON          # WIN-LIFE-01: 皮丶蛋丶丶 (won) farmed / bought 恋心草 at life 1–2 (#13 / #25)
    if win:
        lmax = 0
    if not isinstance(life, int) or isinstance(life, bool) or life <= lmax:
        return None
    if buy and not win and life < int(cfg.get("buy_life_min", 4)) \
            and streak < int(cfg.get("buy_low_life_streak", 3)):
        return None
    return f"主C {L.main_c(ctx)} 精二、最近 {streak} 场完美（0 漏怪）、目标生命 {life} >{lmax}"


def farm_macro_skips(ctx: Ctx) -> set:
    """macro_plan shop_sell rule ids that yield to the farm (vod_pd.lovegrass_farm.override_macro_rules: the life-only
    「生命≤10 卖恋心草」 MR4-LOVE-02 from 学习记录 §4; the ending ones MR4-LOVE-01 / MB2-162 stay)."""
    return {str(x) for x in _cfg(ctx, PD_FARM_KEY).get("override_macro_rules") or []}


def lovegrass_leak_sell(ctx: Ctx, floor: Optional[int]) -> Optional[str]:
    """VOD-PD-ECO-01: the last battle leaked (or failed) → why 恋心草 goes at this shop, else None."""
    if not PD_FARM_ON:
        return None
    cfg = _cfg(ctx, PD_FARM_KEY)
    if not _pd_scope(ctx, cfg, floor) or cfg.get("sell_after_leak", True) is False:
        return None
    fl = ctx.state.flags or {}
    if fl.get("last_battle_perfect") is not False:
        return None
    lk = fl.get("last_battle_leaks")
    return "上一场漏怪了" + (f"（目标生命 / 护盾掉 {lk}）" if isinstance(lk, int) and lk > 0 else "（作战失败）")


def _lovegrass_farm_buy(k: str, it: ShopItem, score: float, page: Page, ctx: Ctx
                        ) -> Optional[tuple[float, str, list[str]]]:
    """VOD-PD-ECO-01 buy side: a 恋心草 the 黄店 would buy at all (score > 0: under the hold cap, not the VOD-TN-LP-01 low
    life block, on the floor's buy ranking) costs ≤ buy_max_price and the farm holds with perfect_streak ≥ buy_min_streak
    → at least buy_score.  None = no change."""
    if k != L.key("恋心草") or score <= 0 or it.price is None:
        return None
    floor = L.floor_of(page, ctx) or 1
    why = lovegrass_farm(ctx, floor, buy=True)
    if why is None:
        return None
    cfg = _cfg(ctx, PD_FARM_KEY)
    if int(it.price) > int(cfg.get("buy_max_price", 8)):
        return None
    bs = float(cfg.get("buy_score", 62))
    if score >= bs:
        return None
    return bs, (f"恋心草农场：{why} → {it.price} 锭买，带着打仗（每战 +6 估价），下一家大绿店前卖"
                f"（VOD-PD-ECO-01 皮丶蛋丶丶 约 12 株 → 约 900 锭）"), list(PD_FARM_CITES)


def _current_shop_cell(ctx: Ctx, floor: int):
    visit = SM.here(ctx.state)
    if visit and visit.get("floor") == floor and visit.get("cell") is not None:
        return list(visit["cell"])
    fm = ctx.state.floors.get(str(floor))
    return list(fm.player_cell) if fm is not None and fm.player_cell is not None else None


def _next_plan_shop(ctx: Ctx, shop: ShopPage, floor: int) -> Optional[dict]:
    """The first shop after this one in the committed floor plan (flags.plan_ahead; visited cells skipped)."""
    pa = plan_ahead(ctx, floor)
    if pa is None:
        return None
    fm = ctx.state.floors.get(str(floor))
    here = _current_shop_cell(ctx, floor)
    shops = [s for s in pa.get("shops") or [] if isinstance(s, dict)]
    if here is None and shops and _kind_of(str(shops[0].get("kind") or "")) == shop.kind:
        shops = shops[1:]                              # the plan's first shop is the one we are standing in
    for s in shops:
        cell = list(s.get("cell") or [])
        if here is not None and cell == here:
            continue
        nm = fm.nodes.get(T.cell_key(tuple(cell))) if fm is not None and len(cell) == 2 else None
        if nm is not None and getattr(nm, "visited", False):
            continue
        return s
    return None


WIN_PRESELL_WL_ON = True                # WIN-SH-PRESELL-WL (2026-11-15 winners' adoption)


def _next_plan_wonderland(ctx: Ctx, floor: int) -> Optional[dict]:
    """WIN-SH-PRESELL-WL (皮丶蛋丶丶 BV1BHWa6DEoq #30: F5 黄店 sold 恋心草 for 292 锭 and carried it into the 误入奇境, whose
    two 诡意行商 took it, VOD-PD-WL-01): the committed plan's next stop after this 黄店 is a 误入奇境 with no other shop
    in between → that visit (treated like the big 诡意行商 of VOD-PD-SH-01), else None."""
    pa = plan_ahead(ctx, floor)
    if pa is None:
        return None
    fm = ctx.state.floors.get(str(floor))
    here = list(fm.player_cell) if fm is not None and fm.player_cell is not None else None
    visits = [v for v in pa.get("visits") or [] if isinstance(v, dict)]
    if here is not None:
        cells = [list(v.get("cell") or []) for v in visits]
        if here in cells:
            visits = visits[cells.index(here) + 1:]
    elif visits and _kind_of(str(visits[0].get("kind") or "")) == "secret":
        visits = visits[1:]                            # the plan's first stop is the 黄店 we stand in
    for v in visits:
        kind = str(v.get("kind") or "")
        if kind == T.NodeKind.WONDERLAND.value:
            return v
        if _kind_of(kind) in ("strange", "secret"):
            return None
    return None


def presell_before_strange(shop: ShopPage, ctx: Ctx, floor: int, cash: Optional[int],
                           sellable: Optional[int] = None) -> Optional[tuple[str, dict]]:
    """VOD-PD-SH-01: (why, cfg) when this 黄店 is the last stop before a big 诡意行商 of the floor plan, else None.
    sellable = the naturals' sell value (the sell tab when given, else the held naturals' 估价)."""
    if not PD_PRESELL_ON or shop.kind != "secret":
        return None
    cfg = _cfg(ctx, PD_PRESELL_KEY)
    if not _pd_scope(ctx, cfg, floor):
        return None
    nxt = _next_plan_shop(ctx, shop, floor)
    if nxt is None or _kind_of(str(nxt.get("kind") or "")) != "strange":
        nxt = _next_plan_wonderland(ctx, floor) if WIN_PRESELL_WL_ON and int(floor) == 5 else None
        if nxt is None:
            return None
    if sellable is None:
        sellable = _valuation(ctx)
    total = int(cash or 0) + int(sellable or 0)
    if total < int(cfg.get("min_total", 150)):
        return None
    pa = plan_ahead(ctx, floor) or {}
    goal = pa.get("strange_cash_goal")
    gtxt = f"，本层规划的进店目标 {goal}" if isinstance(goal, int) and not isinstance(goal, bool) else ""
    return (f"本层规划下一家是诡意行商{tuple(nxt.get('cell') or [])}（现金 {int(cash or 0)} + 自然物 {int(sellable or 0)}"
            f" = {total} ≥{cfg.get('min_total', 150)}{gtxt}）：自然物在黄店全卖了，带 ≥{cfg.get('cash_goal', 200)} 锭进绿店"
            f"买空（VOD-PD-SH-01 皮丶蛋丶丶 218 / 318 / 494 锭 → +16 / +33 / +28 藏）"), cfg


def presell_picks(shop: ShopPage, ctx: Ctx, floor: int, cash: Optional[int]) -> list[tuple[float, ShopItem, str, list[str]]]:
    """VOD-PD-SH-01 sell picks on this 黄店's sell tab (every natural; 板藤 last and only when the rest is short)."""
    nat = [it for it in shop.items if it.sell and it.status == "ok" and it.price is not None
           and L.item_category(it.name, ctx) == "natural"]
    if not nat:
        return []
    hit = presell_before_strange(shop, ctx, floor, cash, sum(int(it.price or 0) for it in nat))
    if hit is None:
        return []
    why, cfg = hit
    last = sell_last_keys(ctx) | {L.key(str(x)) for x in cfg.get("sell_last") or []}
    first = [it for it in nat if L.key(it.name) not in last]
    rest = int(cash or 0) + sum(int(it.price or 0) for it in first)
    out = [(17.0 + 0.01 * i, it, why, ["R-SH-10"] + PD_PRESELL_CITES) for i, it in enumerate(first)]
    if rest < int(cfg.get("cash_goal", 200)):
        out += [(19.0 + 0.01 * i, it, why + f"；其他自然物卖完只有 {rest} 锭 < {cfg.get('cash_goal', 200)}：板藤也卖（最后卖）",
                 ["R-SH-10", "VOD-XL2-PV-01"] + PD_PRESELL_CITES)
                for i, it in enumerate(x for x in nat if L.key(x.name) in last)]
    return out


def _f1_dianxun_over_prayer(it, shop: ShopPage, ctx: Ctx, floor: int, res: int) -> Optional[tuple[int, str]]:
    """(lower reserve, why) for a promoting 新典训 on floor 1 while the 谒日之祈 reserve is on; None = no change."""
    if not TN_DIANXUN_ON:
        return None
    cfg = _cfg(ctx, TN_DIANXUN_KEY)
    if not cfg or cfg.get("enabled") is False:
        return None
    floors = [int(x) for x in cfg.get("floors") or [1]]
    if floor not in floors or not L.key(it.name).endswith(L.key("新典训")):
        return None
    if prayer_reserve(ctx, floor) is None:
        return None                                      # no 谒日之祈 reserve to outrank
    sc, swhy, _c = _dianxun_score(it.name, ctx)
    if sc <= 0:
        return None
    kb = cfg.get("keep_by_profile") if isinstance(cfg.get("keep_by_profile"), dict) else {}
    prof = L.squad_profile(ctx)
    keep = int(kb[prof]) if prof in kb else _hard_line_no_prayer(floor, ctx)
    if keep >= int(res):
        return None
    return keep, (f"一层新典训能让队里的人精二（{swhy}）：先买典训，谒日之祈放到二层险路尽头（二层仍留 "
                  f"{prayer_reserve(ctx, 2) or 10} 锭），一层只守 {keep} 锭（VOD-TN-OP-01）")


def _reserve_base(shop: ShopPage, floor: int, ctx: Ctx) -> tuple[int, str]:
    """R-SH-04 defaults (before the macro plan)."""
    multi = L.is_multitrade(ctx)
    if floor <= 1:
        if multi:
            hard = int(L.pdget(ctx, "thresholds.floor1_exit_cash_multitrade", 5))
            soft = int(L.pdget(ctx, "thresholds.floor1_exit_cash_multitrade_target", hard))
            pr1 = prayer_reserve(ctx, floor)
            if pr1 is not None and pr1 > max(soft, hard):
                return pr1, f"结局Ⅳ线还没拿谒日之祈：留 {pr1} 锭给险路尽头（VOD-HX-END-01）"
            if soft > hard:                          # MB-09: 硬线 5、目标 10（多边贸易 profile）
                return soft, f"多边贸易一层出店目标 ≥{soft} 锭（硬线 {hard}）"
            return hard, f"一层出店要 ≥{hard} 锭"
        v = L.pdget(ctx, "thresholds.floor1_exit_cash", 20)
        hi = L.pdget(ctx, "thresholds.floor1_cash_if_3_secrets", None)
        cs = _count_secrets(ctx, 1)
        if hi is not None and int(hi) > int(v) and shop.kind == "strange" and cs is not None and cs >= 3 and \
                not (ctx.state.flags or {}).get("visited_secret_merchant_f1"):
            # 里雪りあ BV1fL8d6eEx8 核心结论 4：一层 ≥3 个诡秘 → 绿店少买，给一层秘境行商留启动资金
            return int(hi), f"一层还有 {cs} 个未知的诡秘、还没进过黄店：绿店少买，出店留 {hi} 锭给黄店"
        return int(v), f"一层出店要 ≥{v} 锭"
    if floor >= 6:
        return 0, "六层不留现金"
    v = int(L.pdget(ctx, "thresholds.encounter_min_cash", 4))
    why = f"留 {v} 锭给后面的不期 / 得偿"
    pv = L.pdget(ctx, "thresholds.encounter_plan_cash", None)
    if pv is not None and int(pv) > v and O.flag_or_var(ctx, "plan_encounter_this_floor"):
        v, why = int(pv), f"本层计划走不期：留 {pv} 锭（里雪）"
    pr = prayer_reserve(ctx, floor)
    if pr is not None and pr > v:
        v, why = pr, f"结局Ⅳ二层还没拿谒日之祈：留 {pr} 锭给险路尽头"
    mt = _cfg(ctx, "shops.strange_merchant.multitrade_f4_cheap_relics")
    if mt and shop.kind == "strange" and floor == int(mt.get("floor", 4)) and \
            L.squad_profile(ctx) == str(mt.get("profile") or "多边贸易") and \
            O.flag_or_var(ctx, str(mt.get("reserve_var") or "emergency_aid_ahead")) and \
            int(mt.get("exit_reserve", 16)) > v:
        # 有精二就能杀攻略组 BV1vt3M6jEqE：四层出诡意行商留 ≥16 锭给前面的应急助力（雇谁仍按用户规则：只雇推荐强力六星）
        v, why = int(mt.get("exit_reserve", 16)), f"多边四层：前面有应急助力，出店留 {mt.get('exit_reserve', 16)} 锭"
    return v, why


def _reserve_hard(floor: int, ctx: Ctx) -> Optional[int]:
    """Cash even a CRITICAL item may not dip below (None = it may spend down to 0, the default policy).

    文明开化 CIV-14: 一层必买藏品（悲伤的红 / 迷藏）只在买完仍 ≥20 锭时买 —— 金乌「买了藏品要多取钱」在 H-02
    （不取前瞻性投资）下做不到。多边贸易 MB-09: 一层出店硬线 5。结局Ⅳ二层没拿谒日之祈：10（shops.prayer_reserve）。"""
    pr = prayer_reserve(floor=floor, ctx=ctx)
    if pr is not None and floor > 1:
        return pr
    if floor > 1:
        return None
    hard = None
    if L.squad_profile(ctx) == "文明开化":
        hard = int(L.pdget(ctx, "thresholds.floor1_exit_cash", 20))
    elif L.is_multitrade(ctx):
        hard = int(L.pdget(ctx, "thresholds.floor1_exit_cash_multitrade", 5))
    if pr is not None:
        # VOD-HX-END-01 (幻术杯 BV1aqWa66EUV 10:25–10:30: 一层出黄店 2 锭, 尽头买不起谒日之祈): floor 1 keeps ≥10 too —
        # the higher of the two lines (文明开化 20 stays 20)
        hard = pr if hard is None else max(hard, pr)
    return hard


def power_short(ctx: Ctx) -> bool:
    return O.power_short(ctx)


def _strange_skip_reason(floor: int, ctx: Ctx) -> Optional[str]:
    """CC-11 / CIV-70: 文明开化 二～四层 不进诡意行商; passed through / entered by mistake and power is not short →
    leave without buying.  Reads shops.strange_merchant.visit_by_floor (profile overlay).

    GREEN-BUDGET-1204: while the run still owes the floor-3 boss its E2 main C (policy_ops.boss_power_gap, floors 1–3)
    the power IS short → no skip (the shop then only buys what helps that boss, see gap_only_shop).  policy_nodes reads
    this same answer, so routing and the shop agree."""
    base = _strange_skip_base(floor, ctx)
    if base is not None and boss_gap(ctx):
        return None
    return base


def _strange_skip_base(floor: int, ctx: Ctx, ignore_power: bool = False) -> Optional[str]:
    """_strange_skip_reason without the boss-power-gap exception (ignore_power: the floor rule alone, power_short
    not asked — gap_only_shop)."""
    vbf = L.pdget(ctx, "shops.strange_merchant.visit_by_floor", None)
    if not isinstance(vbf, dict) or not 2 <= floor <= 4:
        return None
    txt = str(vbf.get(str(floor)) or "")
    if "不进" not in txt or (not ignore_power and power_short(ctx)):
        return None
    if "文明开化" in (ctx.state.squad_name or ""):
        if floor >= 3 and L.holds(ctx, "锈蚀的铁锤"):
            return None
        if floor == 4 and ctx.state.ingots is not None and ctx.state.ingots >= 70:
            return None
    return f"{floor} 层不进诡意行商（{txt}；战力不缺）"


# ==========================================================================================================
# GREEN-BUDGET-1204 (user 2026-12-04, live session 20261204-094952 civ-mechanic-I): 实用版诡意行商
#   step 0868 (一层, 22 锭): left with 「货架上还有想要但买不起的（特级馥郁咖啡豆、彩虹瓮 12 锭）」 although 22 ≥ 12 —
#     the blockers were the 8-锭 一层花费上限 and the 20-锭 出店硬线, not the cash.
#   step 1075 (三层, 14 锭, no E2 main C, R-F-23 open): 「3 层不进诡意行商（…；战力不缺）」 → left without looking.
# What to buy is judged on the real cash, the shelf price and the NECESSARY reserve (hard line / ending / 金乌 deposit,
# _reserve_hard); planned savings (macro cash target, next-shop money, 3-诡秘 extra) still guide ordinary items but
# never block what closes the boss gap, and every 「not bought」 says which of cash / reserve / cap / plan it was.
# Buying a collectible never counts as having the E2 main C (the gap stays open in the reason text).
# ==========================================================================================================
GREEN_BUDGET_ON = True             # test switch
GAP_CITES = ["R-F-23", "GREEN-BUDGET-1204", "policy_ops.boss_power_gap"]
GAP_REFRESH_MIN_BUY = 8            # a 新典训 is 8 锭: a gap refresh must leave this much above the necessary reserve
GAP_REFRESH_MAX = 1                # targeted refreshes per visit while the gap is open


def boss_gap(ctx: Ctx) -> bool:
    return GREEN_BUDGET_ON and O.boss_power_gap(ctx)


def gap_fill(name: str, ctx: Ctx) -> Optional[tuple[str, str, str]]:
    """(kind, operator, why) when buying `name` really closes the E2-main-C gap, else None:
    'promote' = an X-新典训 whose class has a formal not-E2 member that becomes an E2 carry (立即进阶, 不耗希望);
    'ticket'  = a class ticket that promotes such a member with the hope on hand (VOD-ZS-SH-01 进阶 via 招募券).
    A collectible is never a fill — it may help the fight, it is not the E2 main C."""
    if _no_effect(name, ctx):
        return None
    k = L.key(name)
    training = k.endswith(L.key("新典训"))
    if k == O.MEDICAL_TRAINING and O.norwell_training_status(ctx) == "ready":
        # The book is earmarked for 诺威尔, so another medic cannot also fill the carry gap.
        return None
    if training:
        classes = [O.TRAINING_CLASS.get(k.split("-")[0])]
    elif L.item_category(name, ctx) == "ticket":
        classes = _ticket_classes(name)
    else:
        return None
    targets = sorted(O.promotion_carries(ctx), key=lambda n: (n != "机械师", n))
    for n in targets:
        cls = L.CORE_CLASS.get(n) or O.class_of(ctx, n)
        if not cls or ("*" not in classes and cls not in classes):
            continue
        if training:
            return "promote", n, f"{name} 可让 {n} 立即进阶（不耗希望），可补上三层 Boss 要的精二主C"
        cost = O.promote_cost(ctx, n)
        if ctx.state.hope is not None and ctx.state.hope >= cost:
            return "ticket", n, f"{name} 可进阶 {n}，需 {cost} 希望，当前 {ctx.state.hope} 希望"
    return None


def necessary_reserve(shop: ShopPage, floor: int, ctx: Ctx, fs_keep: int = 0) -> tuple[int, str]:
    """Cash that must stay even for a gap fill: the hard line (_reserve_hard: 文明开化一层 20 / 多边 5 / 结局Ⅳ谒日之祈) and
    the 金乌 final deposit; planned savings (macro target, next shop, 3-诡秘 extra) are not necessary."""
    hard = int(_reserve_hard(floor, ctx) or 0)
    if fs_keep > hard:
        return int(fs_keep), f"结局存款要留 {fs_keep} 锭"
    if hard:
        pr = prayer_reserve(ctx, floor)
        if pr is not None and pr >= hard:
            return hard, f"结局Ⅳ谒日之祈要留 {hard} 锭"
        return hard, f"{floor} 层出店硬线 {hard} 锭"
    return 0, "没有必须留的钱"


def budget_text(cash: Optional[int], price: Optional[int], res: int, rwhy: str) -> str:
    """Why an item was not bought, cash-wise: really unaffordable vs affordable-but-reserved."""
    if cash is None:
        return "源石锭未知"
    if price is None:
        return "价格未知"
    if price > cash:
        return f"买不起（{cash} 锭 < 价格 {price}）"
    return f"{cash} 锭付得起，但买后剩 {cash - price}，要留 {res}（{rwhy}）：是预留不是买不起"


def gap_only_shop(shop: ShopPage, floor: int, ctx: Ctx) -> bool:
    """The floor's rule is 「不进诡意行商（战力不足时进去补）」 and the boss gap is open → the visit is for that boss only:
    fills and fight-helping collectibles, nothing else (CIV-70 「进去补」)."""
    return shop.kind == "strange" and _strange_skip_base(floor, ctx, ignore_power=True) is not None and boss_gap(ctx)
# (gap_only also keeps the profile's must-buy collectibles — explicit config, e.g. 文明开化 悲伤的红 / 迷藏)


def gap_order(ranked: list, ctx: Ctx, page: Optional[Page] = None) -> tuple[list, dict, set]:
    """Fills first (典训 before tickets), each raised to CRITICAL_SCORE; everything else keeps its order.  Returns
    (ranked, {key: (kind, operator, why)}, combat) — combat = names of the collectibles with a real fight effect for
    this squad (relic_eval combat > 0 and a beneficiary); exploration / economy collectibles (迷藏 …) are not in it.
    A combat collectible only gets the 「不算精二主C」 note: it helps the boss fight, it is not the E2 main C."""
    fills: dict[str, tuple[str, str, str]] = {}
    out_fill, rest = [], []
    rel = [w[0].name for w in ranked if L.item_category(w[0].name, ctx) == "relic"]
    ev = L.relic_evals(rel, page, ctx) if rel else {}
    combat = {n for n in rel if ev.get(n) is not None and float(getattr(ev[n], "combat", 0) or 0) > 0
              and getattr(ev[n], "fit", "") != "none"}
    for w in ranked:
        it, s, why, cites = w
        g = gap_fill(it.name, ctx)
        if g is not None:
            fills[L.key(it.name)] = g
            out_fill.append((it, max(float(s), CRITICAL_SCORE), f"{g[2]}；{why}" if why else g[2],
                             list(cites) + GAP_CITES))
        elif it.name in combat and s >= BUY_MIN_SCORE:
            rest.append((it, s, why + "；战力藏品只帮打 Boss，不算精二主C，缺口仍在", list(cites) + GAP_CITES))
        else:
            rest.append(w)
    out_fill.sort(key=lambda w: (fills[L.key(w[0].name)][0] != "promote", -w[1], w[0].price or 0))
    return out_fill + rest, fills, combat


_TICKET_DEFAULT_ZERO = "这张券不服务于精二主C"


def gap_shelf_tickets(shop: ShopPage, page: Page, ctx: Ctx, cash: Optional[int], ranked: list, visit: dict) -> list:
    """Ticket fills that wants() dropped ONLY through the generic 「不服务于精二主C」 zero (_plain_ticket_score's default:
    it checks recruiting the main C, not promoting a member — VOD-ZS-SH-01 covers floors 1–2 only).  Every other zero
    (0 名可生效 / 禁买 / an explicit rule) stays.  Score = CRITICAL_SCORE (gap_order)."""
    have = {L.key(w[0].name) for w in ranked} | {L.key(b) for b in visit.get("bought") or []}
    out = []
    for it in shop.items:
        if it.sell or it.status != "ok" or it.price is None or L.key(it.name) in have:
            continue
        g = gap_fill(it.name, ctx)
        if g is None or g[0] != "ticket":
            continue
        s, why, cites = _score_item(it, shop, page, ctx, cash, {})
        if s == 0 and why.startswith(_TICKET_DEFAULT_ZERO):
            out.append((it, 0.0, f"通用券规则只看招主C（{why}）；这张券是给现有成员进阶", list(cites)))
    return out


def gap_next_row(shop: ShopPage, ctx: Ctx) -> list[str]:
    """Next-row names (price not visible yet) that would close the gap."""
    return [n for n in shop.next_row or [] if gap_fill(n, ctx) is not None]


# 2026-11-11 wiring CC-FT-04 / GN-F-06 / GN-12: a class squad's 诡意行商 second ticket slot sells a 协议（双职业）
# 招募券 (通用 profile squad_effects.<squad>.shop_slot_change).  Default classes = the squad's discount pair; the
# policy key shops.protocol_tickets (overlay 46) may override.
PROTOCOL_TICKETS = {"堡垒协议招募券": ["重装", "辅助"], "远程协议招募券": ["狙击", "医疗"],
                    "破坏协议招募券": ["术师", "特种"], "突击协议招募券": ["先锋", "近卫"]}


def _protocol_classes(k: str) -> Optional[list[str]]:
    for pk, classes in PROTOCOL_TICKETS.items():
        if k == L.key(pk) or (k.startswith(L.key(pk)[:2]) and "协议" in k):
            return list(classes)
    return None


def _ticket_classes(name: str) -> list[str]:
    k = L.key(name)
    pc = _protocol_classes(k)                 # 2026-11-11 wiring: 协议券 before the 「远程」 prefix row
    if pc is not None:
        return pc
    # 精锐X招募券 = X 职业的普通券（rarityList 全星级）+ 必出 1 个 5★ 临时招募（blackflow.db rc_tickets *_vip）
    k = re.sub(r"^精锐(?=..招募券$)", "", k)
    for prefix, classes in L.TICKET_CLASSES.items():
        if k.startswith(prefix):
            return classes
    return []


def _no_effect(name: str, ctx: Ctx) -> bool:
    """LRG #23 / #29⑨: the buy popup said 0 operators can use it (memo flags.no_effect_<key>)."""
    return bool((ctx.state.flags or {}).get("no_effect_" + L.key(name)))


# ---- knowledge integration 2026-11-11 (area shop_parts_relics, policy_overlays/30_shop.json) ------------------------
def _cfg(ctx: Ctx, dotted: str) -> dict:
    v = L.pdget(ctx, dotted, None)
    return v if isinstance(v, dict) else {}


def _civ_nanny_cfg(ctx: Ctx) -> Optional[dict]:
    """shops.strange_merchant.civ_floor1_nanny when it applies now (文明开化, floor ≤1), else None."""
    cfg = _cfg(ctx, "shops.strange_merchant.civ_floor1_nanny")
    if not cfg or L.squad_profile(ctx) != str(cfg.get("profile") or "文明开化"):
        return None
    if (L.floor_of(None, ctx) or 1) > 1:
        return None
    return cfg


def _civ_nannies_held(ctx: Ctx, cfg: dict) -> list[str]:
    out = []
    for n in cfg.get("nannies") or {}:
        o = L.op_entry(ctx, n)
        if o is not None and not o.hired:
            out.append(n)
    return out


CIV_INV_SHOP_ON = True                  # 2026-12-03 文明开化 DLC1 (civ_inventory): shelf adjustments + 双沙盘计划


def _double_sandbox_ok(ctx: Ctx) -> bool:
    """relic_by_ending.II.avoid_except: 异格失恒常量 / 同局连打Ⅱ+Ⅳ → a second 沙盘 is allowed (flags only).
    文明开化 also: plan_blueprint with target Ⅱ/Ⅳ (学集裁判09 2:27 「双盘蓝图二 + 追猎四」; civ_inventory)."""
    exc = _cfg(ctx, "relic_by_ending.II.avoid_except")
    if bool(exc.get("if")) and L.cond_true(ctx, str(exc["if"])) is True:
        return True
    return bool(CIV_INV_SHOP_ON and CI.double_sandbox_plan(ctx))


def _effect_skip(name: str, effect: str, ctx: Ctx) -> str:
    """relic_tiers.effect_skip: 起飞 / 浮空 / 弹药 relics without their system → reason text ('' = keep).
    Matches the effect text (kw) or, when the shelf has no effect text, the row's `names` (PRTS 跳过行，chunk 4)."""
    mc = L.main_c(ctx)
    for row in L.pdget(ctx, "relic_tiers.effect_skip", []) or []:
        if not isinstance(row, dict) or not row.get("kw"):
            continue
        by_kw = bool(effect) and bool(re.search(str(row["kw"]), effect))
        if not by_kw and not any(L.same_name(name, x) for x in row.get("names") or []):
            continue
        if any(L.same_name(mc, x) for x in row.get("unless_main_c") or []):
            continue
        if any(L.holds(ctx, x) or L.op_entry(ctx, x) is not None for x in row.get("unless_any") or []):
            continue
        return f"{name} 是{row['kw']}系藏品，没有对应体系，跳过"
    return ""


def _hot_kettle_on(ctx: Ctx, floor: int) -> Optional[dict]:
    cfg = _cfg(ctx, "shops.strange_merchant.hot_kettle")
    if not cfg or L.ending_of(ctx) != str(cfg.get("ending") or "IV") or floor < int(cfg.get("from_floor", 4)):
        return None
    return cfg if O.flag_or_var(ctx, str(cfg.get("flag") or "raw_eat_plan")) else None


WIN_N9_F5_ON = True                     # WIN-SH-N9F5 (2026-11-15 winners' adoption)


def n9_tax(ctx: Ctx, page: Optional[Page], floor: int) -> Optional[dict]:
    """N9+ floor-change tax (−10% cash): {'keep': cash to keep for boosted buys, 'float': [lo, hi], 'loss': int}
    on the last shop of floors ≤ max_floor, else None.  'Last shop' = var last_shop_this_floor, else AP ≤1 [推断]."""
    cfg = _cfg(ctx, "shops.secret_merchant.n9_tax")
    diff = ctx.state.difficulty
    mxf = int(cfg.get("max_floor", 4)) if cfg else 4
    if WIN_N9_F5_ON and L.squad_profile(ctx) == "多边贸易":
        # WIN-SH-N9F5 (青岛萌香 BV1aqWa66EUV S09 / S10: F5 绿店 121 / 78 锭 spent down, 「去下一层还要被偷1/10」, won):
        # 多边 also converts the floor-5 cash at the floor's last shop (C-SH-11 kept it for F6; the winner did not)
        mxf = max(mxf, 5)
    if not cfg or diff is None or diff < int(cfg.get("from_difficulty", 9)) or floor > mxf:
        return None
    last = O.flag_or_var(ctx, str(cfg.get("last_shop_var") or "last_shop_this_floor"))
    if last is None:
        ap = L.ap_of(page, ctx)
        last = ap is not None and ap <= int(cfg.get("ap_proxy_max", 1))
    if not last:
        return None
    flo = L.pdget(ctx, str(cfg.get("float_keep_key") or "thresholds.n9_cash_float_keep"), [30, 40]) or [30, 40]
    keep = int(L.pdget(ctx, str(cfg.get("floor4_keep_key")), 51) or 51) if floor == 4 else 0
    cash = L.cash_of(page, ctx)
    return {"keep": keep, "float": list(flo)[:2], "loss": (cash or 0) // 10, "boost": float(cfg.get("boost", 55))}


def _tax_target(k: str, cat: str, floor: int, ctx: Ctx) -> bool:
    if k == "回声玉米":
        return True
    if cat == "natural":
        return k in L._natural_rank(floor + 1, ctx)
    return cat == "move" and k in ("标准引擎", "试作外骨骼", "气垫底座")


def robbery_note(ctx: Ctx, shop: ShopPage, floor: int) -> str:
    """Floor-6 诡意行商 with the poke button: the 活木 robbery preconditions (text only; the pilot never robs)."""
    if shop.kind != "strange" or floor < 6 or shop.poke_xy is None:
        return ""
    txt = L.pdget(ctx, "shops.shop_robbery.活木_prereq", "")
    return f"抢店（活木）条件：{txt}" if txt else ""


FINAL_ROB_KEY = "shops.final_shop_rob"
REVISIT_KEY = "shops.revisit_when_cash_grew"
REVISIT_FLAG = "shop_left_wanted"
RESTOCK_FLAG = "floor4_move_stock"


def _directed_move_uses(ctx):
    from bfpilot.policy_nodes import carried_items
    return sum(u for name, u in carried_items(ctx) if T.MOVE_ITEMS[name].pattern != "random")


def restock_before_floor_five(ctx, cell, floor):
    """Four-floor yellow shop used as a second box (鸽子 BV13ft264EbS, 手册 01 §4.4)."""
    if floor != 4 or cell is None:
        return 0.0, ""
    rec = ctx.state.flags.get(RESTOCK_FLAG, {}).get(f"4|{T.cell_key(tuple(cell))}")
    if not rec or ctx.state.flags.get("parts_partial") or ctx.state.box_count != len(ctx.state.parts):
        return 0.0, ""
    free = L.box_free_of(ctx)
    # After a purchase keep the ordinary shop's departure slot.
    if free is None or free <= int(L.pdget(ctx, "thresholds.box_free_leave_floor2_secret_shop", 1)):
        return 0.0, ""
    cash = ctx.state.ingots
    if cash is None:
        return 0.0, ""
    uses = _directed_move_uses(ctx)
    if uses > 1 or (uses >= rec["uses"] and free <= rec["free"] and cash <= rec["cash"]):
        return 0.0, ""
    shop = ShopPage(name="秘境行商", kind="secret", ingots=cash,
                    items=[ShopItem(name=n, price=p) for n, p in rec["stock"]])
    reserve = max(rec["reserve"], _reserve(shop, floor, ctx)[0])
    for it, score, _, _ in wants(shop, ctx):
        if score >= BUY_MIN_SCORE and cash >= reserve + it.price:
            return 15.0, f"四层离层前补货：只余 {uses} 次定向移动，黄店还有{it.name}（{it.price}锭，手册01 §4.4）"
    return 0.0, ""


def _final_rob(shop: ShopPage, page: Page, ctx: Ctx, floor: int, cash: Optional[int], visit: dict
               ) -> Optional[Decision]:
    """VOD-YY-END-01 (余余银 BV1npW16tEU5 3:11:13 六层最后一家诡意行商: 卖恋心草 88 / 霜晶树 42 → 存约 25 锭进前瞻性投资 →
    抢店（活木）→ 全店 0 锭全拿, 279 锭留给金酒之杯; 解说 3:13:20 「刚刚好吃满那个金杯的加攻速」).  The run's final shop on
    floor 6 only (no other 诡意行商 later in the committed plan), with the 试探性碰碰商品 button on the page:
      1. naturals are sold first (the sell tab was checked; 六层卖完自然物 rule);
      2. the existing 金乌 CIV-61 deposit (JW-INV-01, deposit only — 前瞻性投资 is NEVER withdrawn) runs before anything
         is bought;
      3. then the pilot STOPS and hands the robbery to the user: 「试探性碰碰商品」 stays a NEEDS_USER action (R-SH-31,
         final_check) and the 活木 battle is the user's, as every battle.  Asked once per run
         (flags.final_rob_asked_f6); afterwards the shop continues normally (0-锭 shelf after a rob → 免费的都拿).
    None = not this case."""
    cfg = _cfg(ctx, FINAL_ROB_KEY)
    if not cfg or cfg.get("enabled") is False or shop.kind != "strange" or shop.poke_xy is None:
        return None
    if floor not in [int(x) for x in cfg.get("floors") or [6]]:
        return None
    flag = str(cfg.get("flag") or "final_rob_asked_f6")
    if (ctx.state.flags or {}).get(flag):
        return None
    if _strange_ahead(ctx, shop, floor) is True:
        return None                                    # not the run's last 诡意行商
    if shop.sell_tab_xy is not None and not visit.get("sell_checked"):
        return None                                    # sell first (step 1 goes to the sell tab)
    if JW.deposit_due(ctx.pd, ctx.state, page):
        la = _leave_action(page, shop)
        if la is not None:
            d = _jinwu_deposit_instead_of_leave(L.act(la, "（抢店前先存款）", ["VOD-YY-END-01"]), page, ctx)
            if d.action is not None and d.action.kind != ActKind.LEAVE:
                d.reason = "六层最后一家店抢店前：" + d.reason + "（VOD-YY-END-01）"
                d.cites = list(d.cites) + ["VOD-YY-END-01", FINAL_ROB_KEY]
                return d
    gold = L.holds(ctx, str(cfg.get("hoard_relic") or "金酒之杯")) > 0
    keep = f"持金酒之杯：手上 {cash if cash is not None else '?'} 锭留着给熄日加攻速，别存" if gold else \
        "没有金酒之杯：抢完店现金没用，可以你手动多存一点进前瞻性投资（只存不取）"
    inc = final_income_after(shop, ctx, floor) if PM_EC01_ON else None
    later = ""
    if inc is not None and inc[0] > 0:
        later = (f"店后还会拿约 {inc[0]} 锭（{'、'.join(inc[1])}），熄日前没有店能花（VOD-PM-EC-01：飘渺 302 锭没花掉）"
                 f"{'' if gold else '，所以现金在这家店花光（金乌 30 锭照存）'}。")
    q = (f"六层最后一家诡意行商（VOD-YY-END-01，余余银 3:11:13）：自然物已卖、金乌存款已处理。建议抢店：点「试探性碰碰商品」"
         f"→ 打活木（你来打）→ 赢了全店 0 锭全拿。{keep}。{later}不想抢就直接说继续，我照常买完再离开（这一问本局只问一次）。")
    mj = ""
    if MJ_F6_ROB_ON:
        # VOD-MJ-F6-01 (丶明久 BV1uK4u6LEL1 2:02:46–2:08:00, the 4th winner to rob: `007462000` 二选一页 →
        # 「“请”坎诺特“降价”」 → 活木 完美 +55 锭 → 「坎诺特离开了」 0-锭 shelf, 6 more collectibles 132→139): the
        # recommendation names which side of the 二选一 page robs; the poke (NEEDS_USER) and the page stay the user's
        mj = ("二选一页选右边「“请”坎诺特“降价”」= 抢店（左边「听坎诺特的。」不抢）；第 4 位赢家 丶明久 2:04:22 也这样："
              "活木 +55 锭，之后「坎诺特离开了」的 0 锭货架再拿 6 件（VOD-MJ-F6-01）。")
        q = q.replace("不想抢就直接说继续", mj + "不想抢就直接说继续")
    return L.stop(q, "六层最后一家店：抢店（试探性碰碰商品 = 需要用户 R-SH-31）交给用户",
                  ["VOD-YY-END-01", FINAL_ROB_KEY, "R-SH-31", "shops.shop_robbery.活木_prereq", "余余银 BV1npW16tEU5 3:11:13"]
                  + (list(PM_EC01_CITES) if later else []) + (list(MJ_F6_CITES) if mj else []),
                  memo={f"flags.{flag}": True})


MJ_F6_ROB_ON = True                     # VOD-MJ-F6-01: the rob hand-off names the robbing side + the 4th winner
MJ_F6_CITES = ["VOD-MJ-F6-01", "丶明久 BV1uK4u6LEL1 2:04:22"]


# VOD-PM-EC-01 (幻术杯 飘渺 BV1f7WD6KEwu 2:38:43–2:51:09: 六层诡意行商 185 锭进店 → 存约 25 → 之后 活木抢店 +55 +20、紧急 / 险路恶敌
# 贫瘠行军 ×2 +16 +16 → 302 锭进熄日没花掉).  The run's last 诡意行商 (the run's last floor, no other 诡意行商 later in the
# committed plan; no plan → AP ≤1) is the last cash sink: every ingot that arrives after it (the 活木 robbery, the battles
# the plan still visits) is wasted.  So at that shop: collectibles the scores left below BUY_MIN_SCORE (the 16-锭 tier
# capped at 40 「钱 ≥340 才买」, ordinary relics) are lifted just above it, cheap first, until the cash is gone — keeping
# only the not-yet-deposited 金乌 CIV-61 amount (deposit only; 前瞻性投资 is NEVER withdrawn).  Holding 金酒之杯 (cash =
# 熄日 attack speed, VOD-YY-END-01) → rule off.  评级表 skip / 负面藏品 are never lifted.  Data vod_pm.final_shop_spend (89p).
PM_EC01_ON = True                       # module switch (old exact tests patch it off)
PM_EC01_KEY = "vod_pm.final_shop_spend"
PM_EC01_CITES = ["VOD-PM-EC-01", "飘渺 BV1f7WD6KEwu 2:38:43"]
_BATTLE_KIND_VALUES = {"作战", "紧急作战", "险路恶敌", "“居民”据点"}


def _pm_ec01_cfg(ctx: Ctx) -> dict:
    if not PM_EC01_ON:
        return {}
    c = _cfg(ctx, PM_EC01_KEY)
    return c if c and c.get("enabled") is not False else {}


def final_income_after(shop: ShopPage, ctx: Ctx, floor: int) -> Optional[tuple[int, list[str]]]:
    """(ingots expected after this shop, parts) for VOD-PM-EC-01: the 活木 robbery (the page offers 试探性碰碰商品) +
    battle_ingots per battle the committed plan visits after this cell (flags.plan_ahead.visits; 作战 / 紧急 /
    险路恶敌 / 据点).  None = no plan and no robbery button (nothing known)."""
    cfg = _pm_ec01_cfg(ctx) or {}
    parts: list[str] = []
    total = 0
    if shop.poke_xy is not None:                       # the button is only there while the shop was not robbed
        r = int(cfg.get("rob_ingots", 55))
        total += r
        parts.append(f"抢店活木约 {r}")
    pa = plan_ahead(ctx, floor)
    visits = [x for x in (pa or {}).get("visits") or [] if isinstance(x, dict)]
    if not visits:
        return (total, parts) if parts else None
    fm = ctx.state.floors.get(str(floor))
    here = list(fm.player_cell) if fm is not None and fm.player_cell is not None else None
    start = 0
    if here is not None:
        idx = [i for i, x in enumerate(visits) if list(x.get("cell") or []) == here]
        start = idx[0] + 1 if idx else 0
    n = sum(1 for x in visits[start:] if str(x.get("kind") or "") in _BATTLE_KIND_VALUES)
    if n:
        b = int(cfg.get("battle_ingots", 16))
        total += n * b
        parts.append(f"后面 {n} 场战斗 ×{b}")
    return total, parts


def final_shop_spend(shop: ShopPage, ctx: Ctx, floor: int, page: Optional[Page] = None) -> Optional[dict]:
    """VOD-PM-EC-01 → {'keep': ingots to keep (the 金乌 deposit still to make), 'income': (int, parts) | None} when this
    is the run's last 诡意行商 and its cash has no later use; None otherwise."""
    cfg = _pm_ec01_cfg(ctx)
    if not cfg or shop.kind != "strange" or floor is None:
        return None
    if int(floor) != run_last_floor(ctx):
        return None
    ahead = _strange_ahead(ctx, shop, floor)
    if ahead is True:
        return None
    if ahead is None:
        ap = L.ap_of(page, ctx) if page is not None else None
        if not (ap is not None and ap <= int(cfg.get("ap_proxy_max", 1))):
            return None
    if L.holds(ctx, str(cfg.get("hoard_relic") or "金酒之杯")) > 0:
        return None
    keep = 0
    inv = JW.investment_rule(ctx.pd)
    if inv is not None and int(inv.get("floor") or 0) == int(floor):
        ds = JW.deposit_state(ctx.state, inv)
        if not (ds.get("done") or ds.get("gave_up")):
            keep = JW.remaining_deposit(ctx.state, inv) + int(inv.get("keep_after") or 0)
    return {"keep": keep, "income": final_income_after(shop, ctx, floor)}


def _final_spend_lift(price: Optional[int], score: float, why: str, shop: ShopPage, floor: int, ctx: Ctx,
                      page: Optional[Page]) -> Optional[tuple[float, str]]:
    """(lifted score, reason) for a collectible at the run's last 诡意行商 (VOD-PM-EC-01); None = rule silent."""
    cfg = _pm_ec01_cfg(ctx)
    if not cfg or price is None:
        return None
    lift = float(cfg.get("lift_score", 51))
    if score <= float(cfg.get("min_score", 10)) or any(t in why for t in ("=skip", "跳过", "负面")):
        return None
    if score >= lift and price < 16:
        return None                                    # already bought, and no 16-锭 cap follows
    fs = final_shop_spend(shop, ctx, floor, page)
    if fs is None:
        return None
    s = max(score, lift + max(0.0, float(cfg.get("cheap_ref_price", 20)) - float(price))
            * float(cfg.get("cheap_step", 0.25)))      # a high score keeps its own rank (8 > 12 > 16 already)
    inc = fs.get("income")
    txt = (f"本局最后一家诡意行商：现金之后没地方花" + (f"（店后还会拿约 {inc[0]} 锭：{'、'.join(inc[1])}）" if inc and inc[0]
                                                    else "") + "，藏品便宜的先买、钱花光（VOD-PM-EC-01）")
    return s, txt


# ---- chunk 2 (shop_parts_relics) ----------------------------------------------------------------------------------
def clear_cash(ctx: Ctx) -> tuple[int, int, str]:
    """(clear_all_cash, only_8_12_cash, note): 绿店清店门槛；持锈蚀的铁锤（半价）时 200 / 140（糯米没有球）。"""
    all_ = int(L.pdget(ctx, "thresholds.green_shop_clear_all_cash", 500))
    only = int(L.pdget(ctx, "thresholds.green_shop_8_12_only_cash", 340))
    h = _cfg(ctx, "shops.strange_merchant.clear_thresholds_hammer")
    if h and L.holds(ctx, str(h.get("relic") or "锈蚀的铁锤")):
        return int(h.get("clear_all_cash", 200)), int(h.get("only_8_12_cash", 140)), "持锈蚀的铁锤（商店半价）"
    return all_, only, ""


_DB_CLASS: dict = {}


def _db_class(name: str) -> Optional[str]:
    """profession_cn from blackflow.db op_chars (read-only, cached); None when unknown."""
    if name in _DB_CLASS:
        return _DB_CLASS[name]
    r = None
    try:
        import sqlite3
        con = sqlite3.connect(T.DB_URI, uri=True)
        try:
            row = con.execute("SELECT profession_cn FROM op_chars WHERE name=? AND kind='char' LIMIT 1",
                              (name,)).fetchone()
        finally:
            con.close()
        r = str(row[0]) if row and row[0] else None
    except Exception:                                   # noqa: BLE001 - DB optional
        r = None
    _DB_CLASS[name] = r
    return r


def useful_5stars_for(ctx: Ctx, cls: str) -> list[str]:
    """Explicitly useful 5★ of a class: operator_tiers[cls] first / second (or cond with a true 'if') at 5★, plus
    hope.useful_5star of that class (user recruit order step 3)."""
    out: list[str] = []
    v, funcs = O.build_vars(ctx), O.cond_funcs(ctx)
    for ent in (L.pdget(ctx, "operator_tiers", {}) or {}).get(cls, []) or []:
        if not isinstance(ent, dict) or not ent.get("op") or O.rarity(ctx, ent["op"]) != 5:
            continue
        tier = ent.get("tier")
        if tier == "cond":
            if not ent.get("if") or O.cond(str(ent["if"]), v, funcs)[0] is not True:
                continue
        elif tier not in ("first", "second"):
            continue
        out.append(str(ent["op"]))
    for n in L.pdget(ctx, "hope.useful_5star", []) or []:
        if isinstance(n, str) and n not in out and (O.class_of(ctx, n) or _db_class(n)) == cls \
                and O.rarity(ctx, n) == 5:
            out.append(n)
    return out


def _elite_ticket_score(name: str, ctx: Ctx, cfg: dict) -> tuple[float, str, list[str]]:
    """精锐X招募券（一层绿店 4 锭）必出一个 5★ 临时招募：这部分只在该职业有明确有用的 5★（且还没招到）时才值钱，可存到
    险路尽头再用。券本身的卡池和普通券一样，由 _ticket_score 取两者较高分。"""
    k = L.key(name)
    cls = re.sub(r"招募券$", "", re.sub(r"^精锐", "", k))
    cites = ["shops.strange_merchant.elite_ticket", "重生之冰 BV1Fqtd6YE21", "R-R-02"]
    useful = [n for n in useful_5stars_for(ctx, cls) if L.op_entry(ctx, n) is None]
    if useful:
        return float(cfg.get("score", 62)), \
            f"精锐券：{k} 必出 5★ 临时招募，{cls}有明确有用的 5★（{'、'.join(useful[:3])}）→ 买下可存到险路尽头再用", cites
    return 0.0, f"精锐券：{k} 的 5★ 临时招募里{cls}没有明确有用的 5★（或已招到），普通券部分也不服务主C / 缺口，不买", cites


def _floor1_vip_ok(k: str, ctx: Ctx, cash: Optional[int]) -> str:
    """shops.strange_merchant.floor1_vip_exception: 一层绿店的竞技场贵宾券例外（远程 / 卖了笼控器有余钱）→ reason or ''."""
    cfg = _cfg(ctx, "shops.strange_merchant.floor1_vip_exception")
    if not cfg or not L.same_name(k, str(cfg.get("relic") or "竞技场贵宾券")):
        return ""
    squad = ctx.state.squad_name or ""
    if any(s and s in squad for s in cfg.get("squads") or []):
        return f"{squad}打仗多：一层就买{k}（战斗锭 +40%）"
    keep = int(L.pdget(ctx, str(cfg.get("cash_after_min_key") or "thresholds.floor1_exit_cash"), 20) or 20)
    price = int(cfg.get("price", 16))
    if cash is not None and cash - price >= keep and (ctx.state.flags or {}).get("sold_cage_f1"):
        return f"一层卖了笼控器、买完仍有 {cash - price} ≥{keep} 锭：买{k}（战斗锭 +40%）"
    return ""


def _sixteen_cap_exempt(k: str, ctx: Ctx, page: Optional[Page]) -> str:
    for row in L.pdget(ctx, "shops.strange_merchant.sixteen_cap_exempt", []) or []:
        if isinstance(row, dict) and L.same_name(k, str(row.get("relic") or "")) and \
                L.cond_true(ctx, str(row.get("if") or "False"), page) is True:
            return str(row.get("note") or f"{k} 不受 16 锭档限制")
    return ""


# ---- chunk 3 (shop_parts_relics, src040–src050) ---------------------------------------------------------------------
def _shop_type(shop: ShopPage, ctx: Ctx) -> Optional[str]:
    """shops.secret_merchant.shop_type_rules: 黄店店型 = the buy-shelf category with ≥ min_same items (自然物 + 种子 count
    together).  '自然物型' | '加工品型' | '概念体型' | None (里雪りあ BV1fL8d6eEx8)."""
    cfg = _cfg(ctx, "shops.secret_merchant.shop_type_rules")
    if not cfg or shop.kind != "secret":
        return None
    need = int(cfg.get("min_same", 3))
    cnt: dict[str, int] = {}
    for it in shop.items:
        if it.sell:
            continue
        c = L.item_category(it.name, ctx)
        c = "natural" if c == "seed" else c
        cnt[c] = cnt.get(c, 0) + 1
    for c, label in (("natural", "自然物型"), ("move", "加工品型"), ("concept", "概念体型")):
        if cnt.get(c, 0) >= need:
            return label
    return None


def _count_secrets(ctx: Ctx, floor: int) -> Optional[int]:
    """未知的诡秘 on this floor: var count_secrets (route planner) else the floor memory's nodes; None = unknown."""
    v = O.flag_or_var(ctx, "count_secrets")
    if v is not None:
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    fm = ctx.state.floors.get(str(floor))
    if fm is None or not fm.nodes:
        return None
    return sum(1 for n in fm.nodes.values() if n.kind == T.NodeKind.UNKNOWN_SECRET and not n.visited)


def _shop_departure(ctx: Ctx, floor: int) -> tuple[list, dict]:
    """Remaining route legs and visit kinds, only for a plan whose first landing is this shop."""
    plan = plan_ahead(ctx, floor) or {}
    fm = ctx.state.floors.get(str(floor))
    legs = plan.get("legs") or []
    if not legs or fm is None or fm.player_cell is None or not all(
            isinstance(l, dict) and isinstance(l.get("cell"), (list, tuple)) and len(l["cell"]) == 2
            for l in legs):
        return [], {}
    here = tuple(legs[0]["cell"])
    last = (ctx.state.flags or {}).get("_last_go") or {}
    # A successful hop can open the shop before another map frame updates player_cell.
    confirmed_arrival = (plan.get("origin") == list(fm.player_cell) and isinstance(last, dict)
                         and last.get("floor") == floor and last.get("cell") == list(here)
                         and isinstance(plan.get("step"), int) and isinstance(last.get("step"), int)
                         and last["step"] >= plan["step"])
    if legs[0].get("purpose") != "visit" or (tuple(fm.player_cell) != here and not confirmed_arrival):
        return [], {}
    kinds = {tuple(v["cell"]): v.get("kind") for v in plan.get("visits") or []
             if isinstance(v, dict) and isinstance(v.get("cell"), (list, tuple))}
    if kinds.get(here) not in (T.NodeKind.SECRET_SHOP.value, T.NodeKind.STRANGE_SHOP.value):
        return [], {}
    return legs[1:], kinds


def _prayer_travel_cost(ctx: Ctx, floor: int, growth_copies: int) -> int:
    # 生逝 charges once per move, including a 0-AP jump. A visit to a shop does not guarantee sale income.
    legs, kinds = _shop_departure(ctx, floor)
    cost = 0
    for leg in legs:
        toll = leg.get("policy_ingots")
        cost += growth_copies + (toll if type(toll) is int and toll > 0 else 0)
        if leg.get("purpose") not in ("visit", "exit"):
            continue
        kind = kinds.get(tuple(leg["cell"]))
        if kind == T.NodeKind.DEAD_END.value:
            return cost
        if leg.get("purpose") == "exit":
            return 0
    return 0


def prayer_reserve(ctx: Ctx, floor: int, *, buying_growth: bool = False) -> Optional[int]:
    """shops.prayer_reserve: 结局Ⅳ线二层还没拿谒日之祈 → 店里至少留 10 锭给险路尽头（阿泽40K BV1cd4A62EGv）."""
    cfg = _cfg(ctx, "shops.prayer_reserve")
    # VOD-HX-END-01 (幻术杯 BV1aqWa66EUV 10:25 / 30:51): data `floors` (overlay 89d: [1, 2]) widens the old floor-2 line
    floors = [int(x) for x in cfg.get("floors") or []] if cfg else []
    if not cfg or (floor not in floors if floors else floor != int(cfg.get("floor", 2))) \
            or L.ending_of(ctx) != str(cfg.get("ending") or "IV"):
        return None
    fl = ctx.state.flags or {}
    if L.holds(ctx, "谒日之祈") or fl.get("prayer_taken") or fl.get("dead_end_helped") is not None:
        return None
    price = int(L.pdget(ctx, str(cfg.get("key") or "thresholds.prayer_reserve_floor2"), 10) or 10)
    visit = fl.get("shop_visit")
    current_visit = isinstance(visit, dict) and str(visit.get("key")).partition("|")[0] == str(floor)
    held = _held_now(ctx, visit if current_visit else None)
    count = held.count("生逝") + int(buying_growth)
    return price + _prayer_travel_cost(ctx, floor, count)


def _kannote_civ(k: str, page: Optional[Page], ctx: Ctx, cash: Optional[int]) -> Optional[tuple[float, str, list[str]]]:
    """shops.secret_merchant.white_kannote_civ: 文明开化一、二层见到白模坎诺特（4 锭）就买（Zackrein / 萧然Q）."""
    cfg = _cfg(ctx, "shops.secret_merchant.white_kannote_civ")
    if not cfg or k != "白模坎诺特" or L.squad_profile(ctx) != str(cfg.get("profile") or "文明开化"):
        return None
    if L.cond_true(ctx, str(cfg.get("if") or "False"), page, {"cash": cash}) is not True:
        return None
    return float(cfg.get("score", 62)), "文明开化：白模坎诺特见到就买 → 二层种恋心草养到估价 ≥50，在黄店卖出触发 2 件珍贵藏", \
        ["shops.secret_merchant.white_kannote_civ", "Zackrein BV1aGng6qEio", "AU-60"]


def _speed_skip(k: str, effect: str, ctx: Ctx, page: Optional[Page], concept: bool = False
                ) -> Optional[tuple[float, str, str]]:
    """relic_tiers.speed_skip: 持金酒之杯 / 主 C 塔露拉 → 攻速类藏品（按效果文字）/ 攻速概念体 capped.  (cap, why, cite)."""
    for row in L.pdget(ctx, "relic_tiers.speed_skip", []) or []:
        if not isinstance(row, dict) or L.cond_true(ctx, str(row.get("if") or "False"), page) is not True:
            continue
        if concept:
            hit = any(L.same_name(k, c) for c in row.get("concepts") or [])
        else:
            hit = bool(effect) and bool(re.search(str(row.get("kw") or "$^"), effect)) and not L.same_name(k, "金酒之杯")
        if hit:
            return float(row.get("cap", 30)), str(row.get("why") or "攻速类不买"), str(row.get("cite") or "")
    return None


def _effect_good(k: str, effect: str, ctx: Ctx, page: Optional[Page]) -> Optional[tuple[float, str, str]]:
    """relic_tiers.effect_good: e.g. 结局Ⅲ + 酒神 S1（专 0）→ 攻速 / 技力类藏品至少 good.  (floor score, why, cite)."""
    for row in L.pdget(ctx, "relic_tiers.effect_good", []) or []:
        if not isinstance(row, dict) or L.cond_true(ctx, str(row.get("if") or "False"), page) is not True:
            continue
        hit = (bool(effect) and bool(re.search(str(row.get("kw") or "$^"), effect))) or \
            any(L.same_name(k, x) for x in row.get("names") or [])
        if hit:
            return float(row.get("score", 60)), str(row.get("why") or ""), str(row.get("cite") or "")
    return None


def _hoard_cap(k: str, ctx: Ctx, page: Optional[Page], cash: Optional[int], price: Optional[int]
               ) -> Optional[tuple[float, str, str]]:
    """relic_tiers.hoard_only: 金酒之杯 只在囤钱时强 → keep_if 明确为假时封顶.  (cap, why, cite); unknown cash = no cap."""
    for row in L.pdget(ctx, "relic_tiers.hoard_only", []) or []:
        if not isinstance(row, dict) or not L.same_name(k, str(row.get("relic") or "")):
            continue
        after = None if cash is None else cash - (price or 0)
        if after is None:
            return None
        if L.cond_true(ctx, str(row.get("keep_if") or "True"), page, {"cash": cash, "cash_after": after}) is False:
            return float(row.get("cap", 35)), str(row.get("why") or ""), str(row.get("cite") or "")
    return None


def _mt_f4_cheap(k: str, price: Optional[int], score: float, why: str, ctx: Ctx, floor: int, cash: Optional[int],
                 reserve: int) -> Optional[dict]:
    """shops.strange_merchant.multitrade_f4_cheap_relics: 多边四层诡意行商 6 / 8 锭有正面效果的藏品全买（筛藏品池）."""
    cfg = _cfg(ctx, "shops.strange_merchant.multitrade_f4_cheap_relics")
    if not cfg or L.squad_profile(ctx) != str(cfg.get("profile") or "多边贸易") or floor != int(cfg.get("floor", 4)):
        return None
    if price is None or not int(cfg.get("min_price", 6)) <= price <= int(cfg.get("max_price", 8)):
        return None
    if "=skip" in why or "跳过" in why or score <= float(cfg.get("min_base", 15)) or score >= float(cfg.get("score", 52)):
        return None
    if cash is None or cash - price < reserve:
        return None
    return cfg


def _buy_natural_rank(floor: int, ctx: Ctx) -> list[str]:
    """Secret-shop buy ranking: natural_rank_by_floor, then shops.secret_merchant.multitrade_lovegrass for 多边贸易
    (不下雪呦 cv53539910：二三层恋心草插在玉米后、二层不买生逝)."""
    rank = list(L._natural_rank(floor, ctx))
    cfg = _cfg(ctx, "shops.secret_merchant.multitrade_lovegrass")
    if not cfg or L.squad_profile(ctx) != str(cfg.get("profile") or "多边贸易"):
        return rank
    f = str(max(2, min(6, floor)))
    drop = [L.key(x) for x in (cfg.get("drop") or {}).get(f) or []]
    rank = [x for x in rank if x not in drop]
    ins = (cfg.get("insert_after") or {}).get(f)
    if isinstance(ins, dict) and ins.get("item"):
        item, after = L.key(str(ins["item"])), L.key(str(ins.get("after") or ""))
        if item not in rank:
            rank.insert(rank.index(after) + 1 if after in rank else len(rank), item)
    return rank


def _late_refresh(shop: ShopPage, page: Optional[Page], ctx: Ctx, cash: Optional[int]) -> Optional[dict]:
    """shops.strange_merchant.late_refresh_targets when it applies (五层起 ≥200 锭，金酒之杯 / 薄行囊还没有)."""
    cfg = _cfg(ctx, "shops.strange_merchant.late_refresh_targets")
    if not cfg or shop.kind != "strange":
        return None
    if L.cond_true(ctx, str(cfg.get("if") or "False"), page, {"cash": cash}) is not True:
        return None
    left = [t for t in cfg.get("targets") or [] if not L.holds(ctx, t)]
    from bfpilot import civ_207
    if "薄行囊" in left and civ_207.bag_at_last_shop(ctx, L.floor_of(page, ctx)):
        left.remove("薄行囊")
    return dict(cfg, left=left) if left else None


def _floor1_only_listed(k: str, cat: str, score: float, ctx: Ctx) -> str:
    """shops.strange_merchant.floor1_only_listed[profile]: reason when the item is NOT on the profile's short list."""
    tab = _cfg(ctx, "shops.strange_merchant.floor1_only_listed").get(L.squad_profile(ctx))
    if not isinstance(tab, dict):
        return ""
    if any(L.same_name(k, n) for n in tab.get("names") or []) or cat in (tab.get("cats") or []):
        return ""
    if cat in ("ticket", "dianxun") and score >= float(tab.get("ticket_min_score", 70)):
        return ""
    return f"{L.squad_profile(ctx)}一层绿店只买券（为精二主C）/ 加工品 / 迷藏 / 悲伤的红：{k} 不买（一层少花 12 锭 ≈ 三层多 30 锭）"


def _dianxun_bought(ctx: Ctx) -> list[str]:
    return [L.key(x) for x in (ctx.state.flags or {}).get("dianxun_bought") or [] if isinstance(x, str)]


def _dianxun_wanted(ctx: Ctx, exclude: str = "") -> list[str]:
    """典训 still wanted this run: its target is in the team and not E2 (score ≥ BUY_MIN) and it was not bought."""
    bought = _dianxun_bought(ctx)
    out = []
    for dk in (L.pdget(ctx, "dianxun_targets", {}) or {}):
        kk = L.key(str(dk))
        if not kk.endswith("新典训") or kk in bought or kk == exclude:
            continue
        if _dianxun_score(kk, ctx)[0] >= BUY_MIN_SCORE:
            out.append(kk)
    return out


def _dianxun_push(k: str, ctx: Ctx, floor: int, cash: Optional[int], price: Optional[int], reserve: int) -> str:
    """shops.strange_merchant.dianxun_slot.push: 买掉没用的典训推进 8 本的池子（五十块芝士卷 BV1gJgG65Es2）."""
    cfg = (_cfg(ctx, "shops.strange_merchant.dianxun_slot").get("push") or {})
    if not isinstance(cfg, dict) or not cfg or floor < int(cfg.get("from_floor", 3)) or cash is None or price is None:
        return ""
    tw = _cfg(ctx, "shops.strange_merchant.dianxun_targeting_wired")
    if tw and len(set(_dianxun_bought(ctx))) == int(tw.get("refresh_at", 6)):
        return ""                                     # 第 7 种不要：刷新比买便宜（dianxun_targeting_wired）
    want = _dianxun_wanted(ctx, exclude=k)
    if not want or cash - price < reserve + int(cfg.get("cash_margin", 20)):
        return ""
    return f"典训池推进：想要的 {'、'.join(want[:2])} 还没出现，买掉这本没用的 {k}（池子共 8 本）"


def _dianxun_refresh(shop: ShopPage, ctx: Ctx) -> str:
    """shops.strange_merchant.dianxun_targeting_wired: 已买 6 种、这页的第 7 种不要 → 刷新（下一页必是第 8 种）."""
    cfg = _cfg(ctx, "shops.strange_merchant.dianxun_targeting_wired")
    if not cfg or shop.kind != "strange":
        return ""
    bought = set(_dianxun_bought(ctx))
    if len(bought) != int(cfg.get("refresh_at", 6)):
        return ""
    shelf = [it for it in shop.items if not it.sell and it.status == "ok"
             and L.item_category(it.name, ctx) == "dianxun" and L.key(it.name) not in bought]
    if not shelf or any(_dianxun_score(it.name, ctx)[0] >= BUY_MIN_SCORE for it in shelf):
        return ""
    want = _dianxun_wanted(ctx, exclude=L.key(shelf[0].name))
    if not want:
        return ""
    return f"已买 {len(bought)} 种典训，这页的 {shelf[0].name} 不要：刷新，下一页必是第 8 种（想要 {want[0]}）"


def _utopia_ghost_pending(ctx: Ctx, floor: int) -> bool:
    """CC-07 utopia_ghost_pending (文明开化三层理想源是圆石技艺、还没打、精二六星不到门槛).  policy_nodes derives it only
    into its MAP vars, so on a shop page neither state.flags nor ctx.vars carries it (复核 2026-11-11: civ_ghost_buy
    never fired live).  Fallback = the same definition over the flags utopia_memo stores (utopia_stage_f<n> /
    utopia_cleared_f<n>); any error → False (the rule stays silent, as before)."""
    v = O.flag_or_var(ctx, "utopia_ghost_pending")
    if v is not None:
        return bool(v)
    if L.squad_profile(ctx) != "文明开化" or floor != 3:
        return False
    try:
        from bfpilot import policy_nodes as PN        # lazy: policy_nodes never imports policy_shop
        u = PN.utopia_info(ctx, floor)
        if u.stage != "圆石技艺" or u.cleared:
            return False
        gate = int(L.pdget(ctx, "thresholds.civ.utopia_ghost_gate_e2_six", 4) or 4)
        e2_six = sum(1 for o in PN.team_members(ctx) if o.promoted and PN._is_six_star(ctx, o.name))
        return e2_six < gate
    except Exception:                                   # noqa: BLE001 - extra rule; never break the shop
        return False


def _blue_hole(ctx: Ctx) -> dict:
    """wonderland_fog.blue.shop_rule when this shop is inside 全知者盲区（刷新洞）: flags.in_wonderland + fog blue."""
    cfg = _cfg(ctx, "wonderland_fog.blue.shop_rule")
    if not cfg or not O.flag_or_var(ctx, str(cfg.get("flag") or "in_wonderland")):
        return {}
    return cfg if str(O.flag_or_var(ctx, "wonderland_fog") or "") == "blue" else {}


def plan_sell_subset(items: list[ShopItem], need: int, floor: int, ctx: Ctx) -> list[ShopItem]:
    """shops.sell_planning: the subset of `items` whose prices cover `need` with the least overflow, then the least
    long-term loss (rank in the next floor's natural ordering), then the fewest items.  [] when nothing covers it."""
    cands = [it for it in items if it.price is not None][:12]
    rank = L._natural_rank(floor + 1, ctx)
    last = sell_last_keys(ctx)                   # VOD-XL2-PV-01: 板藤 only when the others cannot cover it

    def loss(it: ShopItem) -> int:
        k = L.key(it.name)
        return len(rank) - rank.index(k) if k in rank else 0

    best: Optional[tuple[tuple[int, int, int], list[ShopItem]]] = None
    for mask in range(1, 1 << len(cands)):
        chosen = [it for i, it in enumerate(cands) if mask >> i & 1]
        tot = sum(int(it.price or 0) for it in chosen)
        if tot < need:
            continue
        key_ = (sum(1 for it in chosen if L.key(it.name) in last), tot - need, sum(loss(it) for it in chosen),
                len(chosen))
        if best is None or key_ < best[0]:
            best = (key_, chosen)
    return best[1] if best else []


SELL_LAST_KEY = "shops.sell_last"


def sell_last_keys(ctx: Ctx) -> set:
    """VOD-XL2-PV-01 (血狼 BV1y2xh6aEHY 2:14:20 板藤「每掉一个零件涨价比别的快」, 2:31:40 （手动操作偏好）): items
    sold only after every other natural (data shops.sell_last.items, default 板藤)."""
    cfg = _cfg(ctx, SELL_LAST_KEY)
    if not cfg or cfg.get("enabled") is False:
        return set()
    return {L.key(str(x)) for x in (cfg.get("items") or ["板藤"])}


def _fund_sellable(items: list[ShopItem], floor: int, ctx: Ctx) -> list[ShopItem]:
    cfg = _cfg(ctx, "shops.sell_planning")
    excl = [L.key(x) for x in cfg.get("exclude_before_floor6") or []] if floor < 6 else []
    return [it for it in items if it.sell and it.status == "ok" and it.price is not None
            and L.item_category(it.name, ctx) == "natural" and L.key(it.name) not in excl]


# ---- user 2026-11-11 17:20 (R-SH-32 / R-SH-33, policy_overlays/35_user_shop_funding.json) --------------------------
# 「进了商店什么也不买 … 进商店时最好有足够多的源石锭，或者可以卖哪些和移动无关的之前的零件」
def _funding_cfg(ctx: Ctx) -> dict:
    cfg = _cfg(ctx, "shops.shop_funding")
    return cfg if cfg and cfg.get("enabled", True) else {}


def plan_ahead(ctx: Ctx, floor: Optional[int]) -> Optional[dict]:
    """flags.plan_ahead written by policy_nodes at the last route plan (user 2026-11-11 17:20): {'floor', 'shops':
    [{'kind', 'cell'}], 'items': {move item: planned hops}}.  None when it is missing or from another floor."""
    pa = (ctx.state.flags or {}).get("plan_ahead")
    if not isinstance(pa, dict) or floor is None or pa.get("floor") != floor:
        return None
    return pa


def _mover_surplus(ctx: Ctx, floor: int, names: list[str]) -> dict[str, int]:
    """user 2026-11-11 17:20: how many of each held move item may be sold — only what the floor plan does not need,
    keeping at least keep_min_per_name of each (so a multi-use mover always stays); never_discard movers never."""
    mc = _funding_cfg(ctx).get("movers") or {}
    pa = plan_ahead(ctx, floor)
    if pa is None and mc.get("needs_plan", True):
        return {}                                     # route unknown → no mover is surplus
    hops = {L.key(k): int(v or 0) for k, v in ((pa or {}).get("items") or {}).items()}
    keep_min = int(mc.get("keep_min_per_name", 1))
    out: dict[str, int] = {}
    for n in names:
        k = L.key(n)
        if k in out or L.item_category(n, ctx) != "move" or L.never_discard(n, ctx):
            continue
        held = sum(1 for x in names if L.same_name(x, n))
        out[k] = max(0, held - max(hops.get(k, 0), keep_min))
    return {k: v for k, v in out.items() if v > 0}


def _corn_ok(ctx: Ctx, cat: str, score: float, why: str) -> bool:
    """回声玉米「最后卖」(R-SH-11): only to buy a tiered (good / must) relic or one scored ≥ corn.min_score."""
    cc = _funding_cfg(ctx).get("corn") or {}
    if cat not in (cc.get("only_for_cats") or ["relic"]):
        return False
    return any(t in (why or "") for t in cc.get("tier_tags") or ["=must", "=good"]) or \
        score >= float(cc.get("min_score", 70))


def plan_funding_sale(items: list[ShopItem], need: int, floor: int, ctx: Ctx, corn_ok: bool = False,
                      allowed: Optional[list[str]] = None) -> list[ShopItem]:
    """R-SH-32 (user 2026-11-11 17:20): the fewest / cheapest own parts whose sell prices cover `need`.
    Tiers: 1 = non-move parts that are not never_discard / concept / seed; 2 = move items beyond the floor plan
    (_mover_surplus); 3 = 回声玉米 (only when corn_ok).  Subset key: (#tier3, #tier2, overflow, sell_order_when_tight
    loss, #items) → corn only when nothing else covers it, lowest value first.  [] when nothing covers `need`."""
    cfg = _funding_cfg(ctx)
    if not cfg or need <= 0:
        return []
    never_cats = set(cfg.get("never_sell_cats") or ["concept", "seed"])
    corn = L.key(str((cfg.get("corn") or {}).get("name") or "回声玉米"))
    tight = [L.key(x) for x in L.pdget(ctx, "sell_order_when_tight", []) or []]
    names = [it.name for it in items]
    surplus = dict(_mover_surplus(ctx, floor, names))
    left = list(allowed) if allowed is not None else None
    vg = _cfg(ctx, "shops.secret_merchant.vip_valuation_guard")
    vip_lo = int(vg.get("min_valuation", 250)) if vg and L.holds(ctx, str(vg.get("relic") or "树海贵宾套餐")) else None
    cands: list[tuple[int, ShopItem]] = []
    ck, _cw = corn_keep_n(ctx, floor)            # VOD-QY-ECO-01: one corn stays until the run's last shop
    corn_left = max(0, max(sum(1 for it in items if L.key(it.name) == corn), L.holds(ctx, "回声玉米")) - ck) \
        if ck else None
    for it in items:
        if it.price is None or it.status != "ok":
            continue
        k = L.key(it.name)
        if left is not None:
            hit = next((i for i, n in enumerate(left) if L.same_name(n, it.name)), None)
            if hit is None:
                continue
            left.pop(hit)
        cat = L.item_category(it.name, ctx)
        if vip_lo is not None and cat == "natural" and _valuation(ctx) - it.price < vip_lo:
            continue                                  # 树海贵宾套餐估价下限（vip_valuation_guard）
        if k == corn:
            if corn_ok:
                cands.append((3, it))
            continue
        if cat == "move":
            if surplus.get(k, 0) > 0:
                surplus[k] -= 1
                cands.append((2, it))
            continue
        if cat in never_cats or L.never_discard(it.name, ctx) or not L.is_part(cat):
            continue
        cands.append((1, it))
    if corn_left is not None:
        # VOD-QY-ECO-01: only the cheapest (held − keep) corns may fund a buy; the dearest one stays growing
        corns = sorted((c for c in cands if c[0] == 3), key=lambda t: t[1].price or 0)[:corn_left]
        cands = [c for c in cands if c[0] != 3] + corns
    cands.sort(key=lambda t: (t[0], t[1].price or 0))
    cands = cands[:14]

    def loss(it: ShopItem) -> int:
        k = L.key(it.name)
        return (len(tight) - tight.index(k)) if k in tight else 0

    last = sell_last_keys(ctx)                   # VOD-XL2-PV-01: 板藤 sold last
    best = None
    for mask in range(1, 1 << len(cands)):
        chosen = [c for i, c in enumerate(cands) if mask >> i & 1]
        tot = sum(int(c[1].price or 0) for c in chosen)
        if tot < need:
            continue
        key_ = (sum(1 for c in chosen if c[0] == 3), sum(1 for c in chosen if c[0] == 2),
                sum(1 for c in chosen if L.key(c[1].name) in last), tot - need,
                sum(loss(c[1]) for c in chosen), len(chosen))
        if best is None or key_ < best[0]:
            best = (key_, [c[1] for c in chosen])
    return best[1] if best else []


def _funding_items(ctx: Ctx, visit: dict) -> list[ShopItem]:
    """Own parts with a known sell price: the last 售卖页 seen this visit (visit.sell_seen) minus what was sold since;
    else state.parts with a known 估价."""
    seen = visit.get("sell_seen")
    if seen:
        out = [ShopItem(name=str(n), price=p, sell=True) for n, p in seen]
        for s in visit.get("sold_since_seen") or []:
            i = next((j for j, x in enumerate(out) if L.same_name(x.name, s)), None)
            if i is not None:
                out.pop(i)
        return out
    return [ShopItem(name=p.name, price=p.value, sell=True) for p in ctx.state.parts
            if p.value is not None and p.name not in (visit.get("sold") or [])]


def _user_fund_trip(shop: ShopPage, page: Page, ctx: Ctx, cash: Optional[int], res: int, it: ShopItem,
                    score: float, why: str, floor: int, visit: dict) -> Optional[Decision]:
    """R-SH-32 (user 2026-11-11 17:20): a worthwhile item (score ≥ min_score: tiered relic / useful ticket / 典训) is
    short of cash → go to the 售卖页 once and sell the planned parts (plan_funding_sale), then buy it."""
    cfg = _funding_cfg(ctx)
    if not cfg or visit.get("fund_done") or cash is None or it.price is None or shop.sell_tab_xy is None:
        return None
    cat = L.item_category(it.name, ctx)
    if floor < int(cfg.get("from_floor", 2)) or score < float(cfg.get("min_score", BUY_MIN_SCORE)) or \
            cat not in (cfg.get("buy_cats") or ["relic", "ticket", "dianxun"]):
        return None
    need = it.price + res - cash
    if need <= 0:
        return None
    tab = _tab_action(page, shop, "sell")
    if tab is None:
        return None
    cites = ["R-SH-32", "user 2026-11-11 17:20", "shops.shop_funding", "R-SH-04"]
    if not visit.get("sell_seen") and not visit.get("fund_looked"):
        # 卖价还没看过（state.parts 的估价不全）：先去售卖页看一眼，回来再算
        visit.update({"fund_looked": True, "sell_checked": True})
        return L.act(tab, f"{it.name}（{it.price} 锭，分 {score:.0f}）还差 {need} 锭：先去售卖页看能卖哪些和移动无关的零件"
                          f"（用户 2026-11-11 17:20）", cites)
    last_trade = (shop.kind == "strange" and L.is_multitrade(ctx) and cat == "relic"
                  and score >= BUY_MIN_SCORE and floor == run_last_floor(ctx)
                  and SM.node_key(ctx.state, floor) is not None and _shop_ahead(ctx, shop, floor) is False)
    corn_ok = _corn_ok(ctx, cat, score, why) or last_trade
    plan = plan_funding_sale(_funding_items(ctx, visit), need, floor, ctx, corn_ok=corn_ok)
    if not plan:
        return None
    corn = L.key(str((cfg.get("corn") or {}).get("name") or "回声玉米"))
    note = ""
    if any(L.key(x.name) == corn for x in plan):
        note = ("；本局规划的最后一家绿店，兑现玉米买当前藏品" if last_trade else
                "；回声玉米「最后卖」：别的零件凑不够、买的是评级表藏品（R-SH-11）")
    visit.update({"fund_done": True, "fund_cash": cash + need, "fund_for": it.name, "fund_mode": "user",
                  "fund_names": [x.name for x in plan], "fund_corn_ok": corn_ok, "sell_checked": True})
    return L.act(tab, f"{it.name}（{it.price} 锭，分 {score:.0f}）还差 {need} 锭：卖 "
                      f"{'、'.join(f'{x.name}+{x.price}' for x in plan)} 凑钱再买（和移动无关 / 本层用不上的零件，"
                      f"用户 2026-11-11 17:20）{note}", cites + (["R-SH-11"] if note else []))


def _next_shop_reserve(ctx: Ctx, shop: ShopPage, floor: int) -> Optional[tuple[int, str]]:
    """R-SH-33 (user 2026-11-11 17:20): the floor plan still visits another 秘境行商 / 诡意行商 after this one →
    low-value buys (score < essential_score) and refreshes keep next_shop_reserve[kind] 锭 for it."""
    cfg = _funding_cfg(ctx).get("next_shop_reserve") or {}
    pa = plan_ahead(ctx, floor)
    if not cfg or pa is None:
        return None
    fm = ctx.state.floors.get(str(floor))
    here = list(fm.player_cell) if fm is not None and fm.player_cell is not None else None
    shops = [s for s in pa.get("shops") or [] if isinstance(s, dict)]
    if here is None and shops and _kind_of(str(shops[0].get("kind") or "")) == shop.kind:
        shops = shops[1:]                              # the plan's first shop is the one we are standing in
    ahead = [s for s in shops if here is None or list(s.get("cell") or []) != here]
    if not ahead:
        return None
    amt = max(int(cfg.get(_kind_of(str(s.get("kind") or "")) or "", 0) or 0) for s in ahead)
    goal = pa.get("strange_cash_goal")
    pdh = presell_before_strange(shop, ctx, floor, L.cash_of(None, ctx, shop.ingots))
    if pdh is not None:
        # VOD-PD-SH-01 (皮丶蛋丶丶 BV1BHWa6DEoq 2:00:12–2:04:20 卖空恋心草 218 锭进绿店 +16): a big 绿店 next → keep cash_goal
        g2 = int(pdh[1].get("cash_goal", 200))
        if g2 > max(amt, goal if isinstance(goal, int) and not isinstance(goal, bool) else 0):
            return g2, (f"本层规划下一家是大绿店：低价值的东西 / 刷新先不花，带 ≥{g2} 锭进诡意行商买空"
                        f"（VOD-PD-SH-01 皮丶蛋丶丶 218 / 318 / 494 锭进绿店）")
    if isinstance(goal, int) and not isinstance(goal, bool) and goal > amt and shop.kind == "secret" and             any(_kind_of(str(s.get("kind") or "")) == "strange" for s in ahead):
        # VOD-ECON-GS-01 (收藏品方法_VOD综合 M1): the floor plan's goal 诡意行商 comes after this 黄店 → keep its cash
        # target (≥50, 多边 ≥80) for low-value buys / refreshes; the essential buys (score ≥ essential_score) stay
        return goal, (f"本层路线后面是目标诡意行商：卖完货低价值的东西 / 刷新先不花，带 ≥{goal} 锭进绿店"
                      f"（VOD-ECON-GS-01 青岛萌香每层带 50–153 锭进诡意行商）")
    if amt <= 0:
        return None
    names = "、".join(str(s.get("kind")) for s in ahead)
    return amt, f"本层路线后面还要进{names}：低价值的东西 / 刷新先不花，留 {amt} 锭（用户 2026-11-11 17:20）"


SPEND_DOWN_KEY = "shops.strange_merchant.spend_down_last_shop"


def _strange_ahead(ctx: Ctx, shop: ShopPage, floor: int) -> Optional[bool]:
    """The committed floor plan (flags.plan_ahead) still visits another 诡意行商 after the one we stand in; None when
    there is no plan memo for this floor."""
    pa = plan_ahead(ctx, floor)
    if pa is None:
        return None
    fm = ctx.state.floors.get(str(floor))
    here = list(fm.player_cell) if fm is not None and fm.player_cell is not None else None
    shops = [s for s in pa.get("shops") or [] if isinstance(s, dict)]
    if here is None and shops and _kind_of(str(shops[0].get("kind") or "")) == shop.kind:
        shops = shops[1:]                              # the plan's first shop is the one we are standing in
    return any(_kind_of(str(s.get("kind") or "")) == "strange" for s in shops
               if here is None or list(s.get("cell") or []) != here)


def _spend_down_16(k: str, price: Optional[int], score: float, why: str, shop: ShopPage, floor: int, ctx: Ctx,
                   page: Optional[Page]) -> str:
    """VOD-ECON-BUY-01 (收藏品方法_VOD综合 M1 「先卖 → 8 → 12 → 16 → 券」, 解说 BV1aqWa66EUV 1:00:49 「得把钱花完」):
    the last 诡意行商 of floors 3–5 buys the 16-锭 tier too (ranked after 8 / 12 by the collectible-count score) instead
    of the R-SH-21 「钱 ≥340 才买」 cap.  Returns the reason ('' = rule silent)."""
    cfg = _cfg(ctx, SPEND_DOWN_KEY)
    if not cfg or cfg.get("enabled") is False or shop.kind != "strange":
        return ""
    if int(floor) not in {int(x) for x in cfg.get("floors") or [3, 4, 5]}:
        return ""
    if price is None or price > int(cfg.get("max_price", 16)):
        return ""
    if score <= float(cfg.get("min_score", 10)) or any(t in why for t in ("=skip", "跳过", "负面")):
        return ""
    ahead = _strange_ahead(ctx, shop, floor)
    if ahead is None:
        ap = L.ap_of(page, ctx) if page is not None else None
        ahead = not (ap is not None and ap <= int(cfg.get("ap_proxy_max", 1)))
    if ahead:
        return ""
    return (f"本层最后一家诡意行商：{price} 锭档也买（8 → 12 → 16 便宜的先买，钱花完再走；N9+ 过层扣 10%）"
            f"（VOD-ECON-BUY-01 解说 BV1aqWa66EUV 1:00:49「得把钱花完」）")


def _kind_of(label: str) -> Optional[str]:
    return "strange" if "诡意" in label else "secret" if "秘境" in label else None


def funding_capacity(ctx: Ctx, floor: Optional[int], kind: str, exclude_cats: tuple = (), partial: bool = False
                     ) -> Optional[int]:
    """R-SH-33 node value (user 2026-11-11 17:20): sell value of the held parts the funding rule could sell
    (non-move parts + 回声玉米 for a 诡意行商's relics; movers are not counted).  None when one of them has no known
    估价 (then the route does not discount the shop).  exclude_cats (VOD-ECON-GS-01): categories this shop does not
    buy (三层诡意行商不收自然物 → ("natural",); 回声玉米 still counts for a 诡意行商)."""
    cfg = _funding_cfg(ctx)
    if not cfg:
        return None
    never_cats = set(cfg.get("never_sell_cats") or ["concept", "seed"]) | set(exclude_cats or ())
    corn = L.key(str((cfg.get("corn") or {}).get("name") or "回声玉米"))
    tot = 0
    corn_vals: list[int] = []
    for p in ctx.state.parts:
        k = L.key(p.name)
        cat = L.item_category(p.name, ctx)
        if k == corn:
            if kind != "strange":
                continue
        elif cat == "move" or cat in never_cats or L.never_discard(p.name, ctx) or not L.is_part(cat):
            continue
        if p.value is None:
            if partial:                                 # VOD-MZ-RT-01: the known part of the expected sale income
                continue
            return None
        tot += int(p.value)
        if k == corn:
            corn_vals.append(int(p.value))
    if corn_vals and CORN_KEEP_IN_FUNDING:
        # VOD-QY-ECO-01 gap (2026-11-14): the kept 回声玉米 is never sold before the run's last shop, so it is not
        # money for this shop; the sell paths sell the highest first, so the lowest ones are the kept ones
        try:
            keep, _w = corn_keep_n(ctx, floor)
        except Exception:                               # noqa: BLE001 - an estimate never breaks the route
            keep = 0
        for v in sorted(corn_vals)[:max(0, int(keep))]:
            tot -= v
    return tot


CORN_KEEP_IN_FUNDING = True     # test switch: the kept 回声玉米 is left out of funding_capacity


_GAP_SCORE_DEFAULT = {"medic": 84.0, "blocker": 82.0, "discount_bonus": 3.0}


def squad_gaps(ctx: Ctx) -> dict:
    """LRG #34: {'medic': no strong formal medic, 'blocker': no formal 重装/近卫}.  A strong medic = operator_tiers
    医疗 first/second or rank_as_6star (low-star medics do not count)."""
    from bfpilot import policy_ops as PO
    formal = [e for e in (ctx.state.squad or []) if not e.hired and not e.away]
    medic = blocker = False
    for e in formal:
        cls, ent = PO.tier_entry(ctx, e.name)
        cls = cls or PO.class_of(ctx, e.name)
        if cls == "医疗" and ent is not None and (ent.get("tier") in ("first", "second") or ent.get("rank_as_6star")):
            medic = True
        if cls in ("重装", "近卫"):
            blocker = True
    return {"medic": not medic, "blocker": not blocker}


def _ticket_score(name: str, ctx: Ctx) -> tuple[float, str, list[str]]:
    if _no_effect(name, ctx):
        return 0.0, f"{name}：购买弹窗说 0 名可以生效的干员(#23/#29⑨)", ["LRG-23", "R-SH-23"]
    et = _cfg(ctx, "shops.strange_merchant.elite_ticket")
    if et and re.match(str(et.get("match") or "^精锐"), L.key(name)):
        # 复核 2026-11-11：精锐券的卡池和同职业普通券一样（rc_tickets rarityList TIER_1–6），只是多一个必出的 5★ 临时招募
        # → 取「普通券分」和「5★ 临时招募分」中高的那个（只按 5★ 打分会漏掉能招主C / 保姆的精锐券）
        plain = _plain_ticket_score(name, ctx)
        elite = _elite_ticket_score(name, ctx, et)
        return plain if plain[0] > elite[0] else elite
    return _plain_ticket_score(name, ctx)


TICKET_GATE_KEY = "shops.ticket_bonus_gate"
SANDBOX_IV_KEY = "shops.strange_merchant.sandbox_beta_iv"

# VOD-ZS-SH-01 / BUG-ZS-02 (幻术杯 哲三 BV1iaW16HEoT 05:44 后勤: 一层绿店 4 锭重装招募券 → 机械师一层精二; 解说 08:16): MB-30 /
# MB2-038 gave this only to 多边 (望开).  Now on floors 1–2, any squad: a ≤4 锭 class ticket whose class matches an owned
# FORMAL (not 应急 / 临时 — policy_ops._temporary + policy_loot.temporary_op), not-E2 6★ and the hope covers the
# promotion → buy score.  Order (user 11-13, policy_ops.forward_step_option L2293): 机械师 > 其他精一六星 (主C在队) >
# 主C > other 6★.  Scores stay below CRITICAL_SCORE, so the normal reserve applies; the floor-1 spend cap is unchanged.
ZS_SH01_ON = True               # test switch: VOD-ZS-SH-01 class ticket that promotes a formal non-E2 6★ (floors 1–2)
ZS_SH01_FLOORS = (1, 2)
ZS_SH01_MAX_PRICE = 4
ZS_SH01_SCORES = {"mech": 82.0, "other_with_c": 80.0, "main_c": 78.0, "other": 76.0}
ZS_SH01_CITES = ["VOD-ZS-SH-01", "BUG-ZS-02", "哲三 BV1iaW16HEoT 05:44"]
ZS_SH01_FLAG = "promote_ticket_for"


def promote_ticket_target(name: str, ctx: Ctx) -> Optional[tuple[str, float, str]]:
    """VOD-ZS-SH-01: (operator, score, label) of the best owned formal non-E2 6★ this class ticket would promote, or None.
    The temporary 机械师 (support_temp / 应急 / hired) never counts; E1_STRONG (R-R-21, stays E1) and away members are
    skipped; the hope must cover the promotion (policy_ops.promote_cost)."""
    classes = _ticket_classes(name)
    if not classes:
        return None
    hope = ctx.state.hope
    mc = L.main_c(ctx)
    c_in = bool(mc) and O.in_squad(ctx, mc)
    best: Optional[tuple[str, float, str]] = None
    for e in ctx.state.squad or []:
        n = O.base_name(e.name)
        if e.away or e.promoted is True or O._temporary(e) or L.temporary_op(e):
            continue
        if any(O.same_op(n, s) for s in O.E1_STRONG) or O.rarity(ctx, n) != 6:
            continue
        cls = L.CORE_CLASS.get(n) or O.class_of(ctx, n)
        if not cls or not ("*" in classes or cls in classes):
            continue
        if hope is None or hope < O.promote_cost(ctx, n):
            continue
        if O.same_op(n, "机械师"):
            sc, lab = ZS_SH01_SCORES["mech"], "机械师优先"
        elif mc and O.same_op(n, mc):
            sc, lab = ZS_SH01_SCORES["main_c"], "主C"
        elif c_in:
            sc, lab = ZS_SH01_SCORES["other_with_c"], "主C在队时其他精一六星"
        else:
            sc, lab = ZS_SH01_SCORES["other"], "精一六星"
        if best is None or sc > best[1]:
            best = (n, sc, lab)
    return best


def _promote_ticket_score(it: ShopItem, shop: ShopPage, floor: int, ctx: Ctx) -> Optional[tuple[float, str, list[str]]]:
    """VOD-ZS-SH-01 buy score for a class ticket on a floor-1/2 诡意行商 (see promote_ticket_target); None = rule silent."""
    if not ZS_SH01_ON or shop.kind != "strange" or floor not in ZS_SH01_FLOORS:
        return None
    if it.price is None or int(it.price) > ZS_SH01_MAX_PRICE or _no_effect(it.name, ctx):
        return None
    tg = promote_ticket_target(it.name, ctx)
    if tg is None:
        return None
    n, sc, lab = tg
    return sc, (f"一二层绿店：{it.name} {it.price} 锭能让正式六星 {n}（{lab}，未精二）进阶，希望 {ctx.state.hope} 够 → 买券精二"
                f"（VOD-ZS-SH-01，哲三一层买重装券精二机械师）"), list(ZS_SH01_CITES)


# VOD-FD-TJ-02 (幻术杯 E某人QAQ BV1FdWz6rEMd 41:21–42:16, `002483000.jpg` 突击协议招募券 5 锭 确认 → `002488000.jpg`
# 赤刃明霄陈 5 希望 → `002527000.jpg` 折戟-新典训 8 锭 确认; 解说 0:41:45「火神子刚去精二啊」; 40/40 won): on floor 3 the
# 突击战术 run (sub-profile main C 赤刃明霄陈) buys the 突击协议招募券 for her and then the 折戟-新典训 (立即进阶一个近卫,
# 不耗希望) — 13 锭 for a second E2 carry before the floor-3 boss.  Scores TJ02_SCORE (above the 85 「主C 还没招到」 ticket
# and the 80 典训) only when the money allows: cash − price (− the 新典训's 8 when it is on this shelf / next row) still
# covers the shop's normal reserve (R-SH-04), so the 13 锭 never come out of the reserve; otherwise the old scores apply.
# A ticket bought for her needs hope ≥ TJ02_HOPE (her card: 6+1−2 = 5 at N16) — below that the ticket is not bought on F3
# (it could only recruit someone else; before, the 85 主C row bought it at any hope).
WIN_FD_TJ02_ON = True            # test switch: VOD-FD-TJ-02 突击协议招募券 + 折戟-新典训 → 赤刃明霄陈 E2 on F3
TJ02_FLOORS = (3,)
TJ02_CARRY = "赤刃明霄陈"
TJ02_TICKET = "突击协议招募券"
TJ02_DIANXUN = "折戟-新典训"
TJ02_DIANXUN_PRICE = 8
TJ02_HOPE = 5
TJ02_SCORE = 86.0
TJ02_CITES = ["VOD-FD-TJ-02", "E某人QAQ BV1FdWz6rEMd 41:28 / 42:11"]


# VOD-MJ-TJ-01 (丶明久 BV1uK4u6LEL1 1:49:36–1:50:02, 五层余径岛诡意行商: `006576000` 突击协议招募券 5 锭 → `006588000` 赤刃明霄陈
# 希望 10→3 → `006600000` 折戟-新典训 8 锭「进阶 赤刃明霄陈」; she opened 灰坑 / 痛苦将息 / 不解之缘 / 熄日 with S3; won) generalises
# VOD-FD-TJ-02 to ANY squad on floors 3–6: both on the 诡意行商 shelf (or the next row), hope ≥ MJ_TJ01_HOPE (her 7-hope card),
# cash − (5 + 8) still covers the shop reserve, she is not an E2 member, and the account owns her (op_roster; never 黑键 /
# 异客 — not her).  Then the 折戟-新典训 for her once she is in the squad (not E2).  TJ02 (突击战术 F3, 5 hope) keeps its own row.
MJ_TJ01_ON = True
MJ_TJ01_FLOORS = (3, 4, 5, 6)
MJ_TJ01_HOPE = 7
MJ_TJ01_CITES = ["VOD-MJ-TJ-01", "丶明久 BV1uK4u6LEL1 1:49:36", "VOD-FD-TJ-02"]


def _mj_tj01_owned() -> bool:
    try:
        from bfpilot import profiles as _PF
        return _PF.roster().owns(TJ02_CARRY) is True
    except Exception:                                    # noqa: BLE001 - unknown account → no buy
        return False


def _mj_tj01_score(it: ShopItem, shop: ShopPage, page: Optional[Page], floor: int, ctx: Ctx, cash: Optional[int]
                   ) -> Optional[tuple[float, str, list[str]]]:
    """VOD-MJ-TJ-01 score for the 突击协议招募券 / 折戟-新典训 on floors 3–6, any squad (None = rule silent)."""
    if not MJ_TJ01_ON or shop.kind != "strange" or floor not in MJ_TJ01_FLOORS or cash is None:
        return None
    k = L.key(it.name)
    is_ticket, is_dx = k == L.key(TJ02_TICKET), k == L.key(TJ02_DIANXUN)
    if not (is_ticket or is_dx):
        return None
    member = L.member_entry(ctx, TJ02_CARRY)
    if member is not None and member.promoted is True:
        return None                                      # she is E2 already
    if not _mj_tj01_owned():
        return None
    price = int(it.price or 0)
    reserve = _reserve(shop, floor, ctx)[0]

    def _on_shelf(name: str) -> tuple[bool, Optional[int]]:
        sh = [x for x in shop.items if not x.sell and x.status == "ok" and L.same_name(x.name, name)]
        if sh:
            return True, (int(sh[0].price) if sh[0].price is not None else None)
        return any(L.same_name(n, name) for n in shop.next_row or []), None

    if is_ticket:
        if member is not None:
            return None                                  # she is here already: an ordinary ticket
        hope = ctx.state.hope
        if hope is None or hope < MJ_TJ01_HOPE:
            return None
        dx_here, dx_price = _on_shelf(TJ02_DIANXUN)
        if not dx_here:
            return None                                  # the pair is the point: the 新典训 makes her E2 at once
        need = price + (dx_price if dx_price is not None else TJ02_DIANXUN_PRICE)
        if cash - need < reserve:
            return None
        return TJ02_SCORE, (f"{floor}层诡意行商：{TJ02_TICKET} {price} 锭招{TJ02_CARRY}（希望 {hope} ≥{MJ_TJ01_HOPE}），"
                            f"再买{TJ02_DIANXUN}直接精二；现金 {cash} − {need} 仍守 {reserve}"
                            f"（VOD-MJ-TJ-01，丶明久 1:49:36 五层 13 锭出精二赤刃明霄陈）"), list(MJ_TJ01_CITES)
    if member is None or member.promoted is not False or getattr(member, "hired", False):
        return None
    if cash - price < reserve:
        return None
    return TJ02_SCORE, (f"{floor}层诡意行商：{TJ02_DIANXUN} {price} 锭让队里的{TJ02_CARRY}立即精二（不耗希望）；现金 {cash} − "
                        f"{price} 仍守 {reserve}（VOD-MJ-TJ-01，丶明久 1:50:02）"), list(MJ_TJ01_CITES)


def _tj02_score(it: ShopItem, shop: ShopPage, page: Optional[Page], floor: int, ctx: Ctx, cash: Optional[int]
                ) -> Optional[tuple[float, str, list[str]]]:
    """VOD-FD-TJ-02 score for the 突击协议招募券 / 折戟-新典训 (None = rule silent, old score stays).
    VOD-MJ-TJ-01: when TJ-02 is silent (another squad / floor), the any-squad F3–6 row decides."""
    tj = _tj02_score_fd(it, shop, page, floor, ctx, cash)
    if tj is None:
        tj = _mj_tj01_score(it, shop, page, floor, ctx, cash)
    return tj


def _tj02_score_fd(it: ShopItem, shop: ShopPage, page: Optional[Page], floor: int, ctx: Ctx, cash: Optional[int]
                   ) -> Optional[tuple[float, str, list[str]]]:
    if not WIN_FD_TJ02_ON or shop.kind != "strange" or floor not in TJ02_FLOORS:
        return None
    k = L.key(it.name)
    is_ticket, is_dx = k == L.key(TJ02_TICKET), k == L.key(TJ02_DIANXUN)
    if not (is_ticket or is_dx):
        return None
    if "突击战术" not in L.norm(ctx.state.squad_name or "") or not L.same_name(L.main_c(ctx), TJ02_CARRY):
        return None
    if cash is None:
        return None
    price = int(it.price or 0)
    reserve = _reserve(shop, floor, ctx)[0]
    member = L.member_entry(ctx, TJ02_CARRY)
    if is_ticket:
        if member is not None:
            return None                                  # she is here already: the ticket is an ordinary one
        hope = ctx.state.hope
        if hope is None:
            return None
        if hope < TJ02_HOPE:
            return 0.0, (f"三层{TJ02_TICKET}只为招{TJ02_CARRY}（要 {TJ02_HOPE} 希望），现在希望 {hope} 不够 → 不买"
                         f"（VOD-FD-TJ-02）"), list(TJ02_CITES)
        shelf = [x for x in shop.items if not x.sell and x.status == "ok" and L.same_name(x.name, TJ02_DIANXUN)]
        dx_here = bool(shelf) or any(L.same_name(n, TJ02_DIANXUN) for n in shop.next_row or [])
        dx_price = int(shelf[0].price) if shelf and shelf[0].price is not None else TJ02_DIANXUN_PRICE
        need = price + (dx_price if dx_here else 0)
        if cash - need < reserve:
            return None
        return TJ02_SCORE, (f"突击战术三层：{TJ02_TICKET} {price} 锭招{TJ02_CARRY}（希望 {hope} ≥{TJ02_HOPE}）"
                            + (f"，再买{TJ02_DIANXUN} {dx_price} 锭直接精二" if dx_here else "")
                            + f"；现金 {cash} − {need} 仍守 {reserve}（VOD-FD-TJ-02，E某人QAQ 41:28）"), list(TJ02_CITES)
    if member is None or member.promoted is not False or getattr(member, "hired", False):
        return None
    if cash - price < reserve:
        return None
    return TJ02_SCORE, (f"突击战术三层：{TJ02_DIANXUN} {price} 锭让队里的{TJ02_CARRY}立即精二（不耗希望）；现金 {cash} − {price}"
                        f" 仍守 {reserve}（VOD-FD-TJ-02，E某人QAQ 42:11）"), list(TJ02_CITES)


def _ticket_bonus_gated(mb: tuple, it: ShopItem, ctx: Ctx) -> bool:
    """BUG-YY-03 (余余银 BV1npW16tEU5 S00 11:37; 绵阳怪兽 BV1i8Wa6LE4k S1): the 多边 buy-list bonus MB2-038 「一层绿店：送主C
    精二 / 补战力的招募券（特种券给望、重装券给机械师）」 was added to EVERY ticket — a 4 锭 狙击券 scored 75 and was bought
    while its own reason said 「这张券不服务于精二主C，也补不了阵容缺口，不买」.  The listed rules (overlay
    shops.ticket_bonus_gate.rules) now apply only when the ticket itself serves: the plain ticket score ≥ min_score
    (主C 未招到 / 未精二同职业, 阵容缺口), or a formal (not temporary) 机械师 / 望 in the team, not E2 yet, matches the
    ticket's class (重装 / 特种).  True = drop the bonus."""
    cfg = _cfg(ctx, TICKET_GATE_KEY)
    if not cfg or cfg.get("enabled") is False:
        return False
    ids = {str(x) for x in cfg.get("rules") or []}
    if not ids or not any(str(c) in ids for c in (mb[2] if len(mb) > 2 else []) or []):
        return False
    if _ticket_score(it.name, ctx)[0] >= float(cfg.get("min_score", BUY_MIN_SCORE)):
        return False
    classes = _ticket_classes(it.name)
    for op_name, cls in (cfg.get("member_classes") or {"机械师": "重装", "望": "特种"}).items():
        e = L.op_entry(ctx, op_name)
        if e is not None and not O._temporary(e) and not L.temporary_op(e) and e.promoted is not True and \
                ("*" in classes or cls in classes):
            return False
    return True


KANNOTE_FB_KEY = "shops.secret_merchant.white_kannote_keeper_fallback"


def _secret_ahead(ctx: Ctx, shop: ShopPage, floor: int) -> Optional[bool]:
    """Like _strange_ahead for 秘境行商: the committed floor plan still visits another 黄店; None = no plan memo."""
    pa = plan_ahead(ctx, floor)
    if pa is None:
        return None
    fm = ctx.state.floors.get(str(floor))
    here = list(fm.player_cell) if fm is not None and fm.player_cell is not None else None
    shops = [s for s in pa.get("shops") or [] if isinstance(s, dict)]
    if here is None and shops and _kind_of(str(shops[0].get("kind") or "")) == shop.kind:
        shops = shops[1:]
    return any(_kind_of(str(s.get("kind") or "")) == "secret" for s in shops
               if here is None or list(s.get("cell") or []) != here)


def _kannote_keeper_fallback(ctx: Ctx, shop: ShopPage, floor: int) -> bool:
    """VOD-MZ-SH-01 (推断): the 板藤 / 玉米 keep (keep_until_floor6) yields to the 白模坎诺特 trigger only in the floor's
    last 黄店 (no other 秘境行商 later in the committed plan; no plan memo → allowed)."""
    cfg = _cfg(ctx, KANNOTE_FB_KEY)
    if not cfg or cfg.get("enabled") is False:
        return False
    if cfg.get("last_shop_only", True) and _secret_ahead(ctx, shop, floor) is True:
        return False
    return True


MOSS_PUMP_KEY = "shops.secret_merchant.moss_pump"


def moss_pump_cfg(ctx: Ctx, cash: Optional[int]) -> Optional[dict]:
    """VOD-MZ-EC-01 (scoped, medium-low confidence; 绵阳怪兽 BV1i8Wa6LE4k 2:22:42–2:25:45: 5 株多生苔藓、没有板藤 → 先买
    2–4 锭零件让每株「获得零件时估价 +1」, 85 → 98 再一次卖出, 82 → 307 锭; 解说 2:25:26 「用四个五个苔藓组成一个板凳」):
    squad 多边贸易, ≥min_moss 多生苔藓, no 板藤, ≥box_free_min free slots, cash ≥ min_cash and fewer than max_buys pump
    parts bought this visit.  Otherwise MB2-135 (没板藤先卖苔藓) stays.  None = not this case."""
    cfg = _cfg(ctx, MOSS_PUMP_KEY)
    if not cfg or cfg.get("enabled") is False:
        return None
    if L.squad_profile(ctx) != str(cfg.get("profile") or "多边贸易"):
        return None
    min_moss = int(cfg.get("min_moss", 4))
    if GR_N9_MOSS_ON and min_moss > 1:
        try:
            fl = L.floor_of(None, ctx)
            if fl is not None and n9_tax(ctx, None, int(fl)) is not None:
                # GR-N9-MOSS (R-SH-27 / MB-18 「存钱进苔藓」, user 2026-11-15 「fine: not a refresh」): at the floor's last
                # shop under the N9+ tax any 多生苔藓 turns small change into 估价 (buy + resell 2-锭 parts ≤ moss held)
                min_moss = 1
        except Exception:                               # noqa: BLE001 - an extra rule never breaks the shop
            pass
    if L.holds(ctx, str(cfg.get("moss") or "多生苔藓")) < min_moss or L.holds(ctx, "板藤") > 0:
        return None
    free = L.box_free_of(ctx)
    if free is None or free < int(cfg.get("box_free_min", 2)):
        return None
    if cash is None or cash < int(cfg.get("min_cash", 8)):
        return None
    v = (ctx.state.flags or {}).get("shop_visit")
    done = len((v or {}).get("plank_bought") or []) if isinstance(v, dict) else 0
    mx = int(cfg.get("max_buys", 4))
    if WIN_MOSS_PUMP_ON:
        mx = max(mx, WIN_MOSS_PUMP_MAX_BUYS)
    if done >= mx:
        return None
    return cfg


# WIN-SH-MOSS (绵阳怪兽 BV1i8Wa6LE4k S5 / V5: about 14 parts incl. 浪花6 ×2 and a new 多生苔藓 12 pumped 5 moss 82 → 307
# 锭, won): up to 10 pump buys a visit, a part counts while its price ≤ the moss held (浪花 6 with ≥6 moss), and a new
# 多生苔藓 (≤12 锭) is bought with ≥4 held.  The refreshes he made for the pump stay off (user 2026-11-15: 血狼 no
# mid-game 黄店 refresh, _no_midgame_refresh unchanged).
WIN_MOSS_PUMP_ON = True
WIN_MOSS_PUMP_MAX_BUYS = 10
GR_N9_MOSS_ON = True            # 2026-11-15 GUIDE-RECHECK GR-N9-MOSS (R-SH-27 moss tax shelter, any moss count)
GR_FROST_BUY_ON = True          # 2026-11-15 GUIDE-RECHECK GR-FROST-BUY (多边 F1–F3 黄店 buys 霜晶树; user 「Buy it」)
GR_FROST_BUY_SCORE = 60.0       # = WIN-LOGI-ECO 霜晶树; ≥ BUY_MIN_SCORE, < CRITICAL (reserve kept), < 板藤 / 玉米 ranks
WIN_MOSS_NEW_MAX_PRICE = 12
# WIN-SH-MOSS2 (绵阳怪兽 BV1i8Wa6LE4k V2: F2 黄店 bought 多生苔藓 12 ×2 instead of 雾滚草 4, won): 多边, floor 2, no 板藤,
# cash ≥ 24 + reserve, ≥3 free slots → 多生苔藓 scores above MB2-071 / MB2-072 (雾滚草 / 血橙 / 血蕈 65; guide rule)
WIN_MOSS_F2_ON = True
WIN_MOSS_F2_SCORE = 72.0


def _win_moss_f2(it: ShopItem, shop: ShopPage, ctx: Ctx, floor: int, cash: Optional[int]
                 ) -> Optional[tuple[float, str, list[str]]]:
    if not WIN_MOSS_F2_ON or shop.kind != "secret" or int(floor or 0) != 2 or L.squad_profile(ctx) != "多边贸易":
        return None
    if not L.same_name(it.name, "多生苔藓") or L.holds(ctx, "板藤") > 0 or cash is None:
        return None
    free = L.box_free_of(ctx)
    if free is None or free < 3 or cash < 24 + _reserve(shop, floor, ctx)[0]:
        return None
    return WIN_MOSS_F2_SCORE, ("多边二层黄店：没有板藤、现金够买两株 → 多生苔藓排在雾滚草 / 血橙前（WIN-SH-MOSS2 绵阳怪兽 V2）"), \
        ["WIN-SH-MOSS2", "绵阳怪兽 BV1i8Wa6LE4k"]


def moss_pump_hold(ctx: Ctx, visit: Optional[dict], cash: Optional[int], shop: Optional[ShopPage] = None) -> bool:
    """VOD-MZ-EC-01: while the pump can still buy at a 黄店 (refreshes not finished) the 多生苔藓 are not sold yet; the
    last sell-tab trip (step 5b) sells them in one go."""
    if (visit or {}).get("refresh_done") or (shop is not None and shop.kind != "secret"):
        return False
    return bool((visit or {}).get("moss_pump")) or moss_pump_cfg(ctx, cash) is not None


LOW_LIFE_KEY = "shops.strange_merchant.low_life_survival"


def _low_life_survival(k: str, ctx: Ctx) -> Optional[tuple[float, str, list[str]]]:
    """VOD-YY-SH-02 (余余银 BV1npW16tEU5 1:27:03 生命 1: 绿店先买 染血辞典 12 / 药枚 12; 解说 1:27:00 「先买个盾吧 现在没有
    容错了」): life ≤ max_life → the survival relics (overlay list: 屏障 / 护盾 / 回复目标生命) score above the reserve line
    (CRITICAL), so the shop buys them first instead of leaving with the 30–50 锭 liquid cash.  None = not this case."""
    cfg = _cfg(ctx, LOW_LIFE_KEY)
    if not cfg or cfg.get("enabled") is False:
        return None
    life = L.life_of(ctx)
    if life is None or life > int(cfg.get("max_life", 3)):
        return None
    if not any(L.same_name(k, x) for x in cfg.get("relics") or []):
        return None
    return float(cfg.get("score", 90)), f"生命只剩 {life}（≤{cfg.get('max_life', 3)}）：先买保命藏品 {k}（VOD-YY-SH-02）", \
        ["VOD-YY-SH-02", LOW_LIFE_KEY, "余余银 BV1npW16tEU5 1:27:03"]


CORN_TICKET_KEY = "shops.corn_tickets"


def _corn_ticket_score(it: ShopItem, score: float, floor: int, ctx: Ctx) -> Optional[tuple[float, str, list[str]]]:
    """VOD-XL2-SH-01 (血狼 BV1y2xh6aEHY 2:17:40 「买券是赚的钱 买一点」（手动操作偏好）; 2:55 / 2:58 / 3:13 卖玉米
    +118 / +100 / +54 / +72; 用户 2026-11-13 （手动操作偏好）).
    Holding 回声玉米 (each recruit = +3 估价 per corn), a cheap 招募券 (price_min..price_max, 2–4 锭) is worth
    max(normal ticket score, base_score) + 3 × corns when the corn gain beats the price.  Only the BUY changes: the recruit
    choice on the ticket page stays the user's order (policy_ops; 不放弃, 存券上限 3, 四星花希望不招 / 五星不招 unchanged),
    and the usual cash rules apply afterwards (一层出店 ≥20, 本层后面要进的店 / overlay 35 的留钱, 绝不取前瞻性投资).
    None = rule off / no corn / price outside the band."""
    cfg = _cfg(ctx, CORN_TICKET_KEY)
    if not cfg or cfg.get("enabled") is False:
        return None
    corn = str(cfg.get("corn") or "回声玉米")
    n = L.holds(ctx, corn)
    if n <= 0 or it.price is None:
        return None
    if floor < int(cfg.get("from_floor", 2) or 2):
        return None
    lo, hi = int(cfg.get("price_min", 2)), int(cfg.get("price_max", 4))
    if not lo <= int(it.price) <= hi:
        return None
    per = float(cfg.get("gain_per_corn", 3))
    gain = per * n
    if gain <= int(it.price):
        return None
    base = float(cfg.get("base_score", BUY_MIN_SCORE))
    return max(score, base) + gain, (f"持 {n} 根{corn}：每招一次估价 +{per:g}×{n}={gain:g} > 券价 {it.price} 锭 → 买券养玉米"
                                     f"（招谁照用户招募顺序；VOD-XL2-SH-01 血狼 2:17:40）"), \
        ["VOD-XL2-SH-01", "血狼破军 BV1y2xh6aEHY 2:17:40", CORN_TICKET_KEY]


def _plain_ticket_score(name: str, ctx: Ctx) -> tuple[float, str, list[str]]:
    mc = L.main_c(ctx)
    cls = L.CORE_CLASS.get(mc)
    e2 = L.main_c_e2(ctx)
    classes = _ticket_classes(name)
    if e2 is not True and cls and ("*" in classes or cls in classes) and L.op_entry(ctx, mc) is None:
        return 85.0, f"主C {mc}（{cls}）还没招到 / 未精二，这张券能招他", ["R-SH-20", "R-SH-21", "R-R-01"]
    if e2 is False and cls and ("*" in classes or cls in classes):
        return 70.0, f"主C {mc} 未精二，同职业券可存到尽头招精二 [推断]", ["R-SH-21", "R-R-02"]
    pt = _protocol_ticket_score(name, ctx)     # 2026-11-11 wiring CC-FT-04 / GN-F-06
    if pt is not None:
        return pt
    et2 = _squad_elite_ticket_score(name, ctx)  # VOD-NR-TJ-01: 精英突击招募券 (直升) for a planned 6★
    if et2 is not None:
        return et2
    cfg = _civ_nanny_cfg(ctx)
    if cfg is not None:
        # 文明开化一层诡意行商（伯爵 BV1iVxw6aEgX）：有希望但还没保姆 → 买保姆职业的券
        nannies = cfg.get("nannies") or {}
        hope = ctx.state.hope
        if not _civ_nannies_held(ctx, cfg) and hope is not None and hope >= int(cfg.get("hope_min", 6) or 6):
            ncls = [c for c in nannies.values() if c]
            hit = next((c for c in classes if c in ncls), None) or (ncls[0] if "*" in classes and ncls else None)
            if hit:
                return float(cfg.get("ticket_score", 84)), \
                    f"文明开化一层：希望 {hope} 够、还没有保姆 → 买保姆职业（{hit}）券", \
                    ["CIV-14", "shops.strange_merchant.civ_floor1_nanny", "伯爵 BV1iVxw6aEgX"]
    # LRG #34: squad gaps (no strong medic / no blocker) → the matching class ticket ranks above relics and 典训
    try:
        from bfpilot import policy_ops as PO
        gaps = squad_gaps(ctx) if any(not e.hired for e in (ctx.state.squad or [])) else {}   # unknown squad: no gaps
        sc = dict(_GAP_SCORE_DEFAULT)
        sc.update({k: float(v) for k, v in (L.pdget(ctx, "shops.ticket_gap_scores", {}) or {}).items()
                   if isinstance(v, (int, float)) and not isinstance(v, bool)})
        hit = None
        if gaps.get("medic") and ("医疗" in classes or "*" in classes):
            hit = ("医疗", sc["medic"], "没有强力奶")
        elif gaps.get("blocker") and ("*" in classes or {"重装", "近卫"} & set(classes)):
            hit = (next((c for c in ("重装", "近卫") if c in classes), "重装"), sc["blocker"], "没有阻挡")
        if hit is not None:
            score = hit[1] + (sc["discount_bonus"] if PO._class_discount(ctx, hit[0]) else 0.0)
            return score, f"阵容缺口：{hit[2]}(#34) → {name}", ["R-SH-21", "#34", "LIVE_RUN_GAPS#34"]
    except Exception:                       # noqa: BLE001 - gaps are an extra rule; never break the shop
        pass
    return 0.0, "这张券不服务于精二主C，也补不了阵容缺口，不买", ["R-SH-21"]


def _protocol_ticket_score(name: str, ctx: Ctx) -> Optional[tuple[float, str, list[str]]]:
    """2026-11-11 wiring CC-FT-04 / GN-F-06 / GN-12 (通用 + 堡垒战术 profile): the class squad's 协议招募券 on the
    floor-1 诡意行商 counts as the squad's own ticket — buy it when the hope covers one of the squad's 6★
    (shops.protocol_tickets: hope_min, floors, score).  None = not a 协议券 of THIS squad (normal rules apply)."""
    k = L.key(name)
    cfg = _cfg(ctx, "shops.protocol_tickets")
    if cfg.get("enabled") is False:
        return None
    table = cfg.get("tickets") if isinstance(cfg.get("tickets"), dict) else PROTOCOL_TICKETS
    hit = next((tk for tk in table if L.key(tk) == k), None)
    if hit is None:
        return None
    squad = L.norm(ctx.state.squad_name or "")
    sq_key = L.key(hit)[:2]                                   # 堡垒 / 远程 / 破坏 / 突击
    if sq_key not in squad:
        return 0.0, f"{name} 不是本分队的协议券", ["GN-F-06"]
    floor = L.floor_of(None, ctx) or 1
    floors = cfg.get("floors") or [1]
    if floor not in floors:
        return None
    hope = ctx.state.hope
    need = int(cfg.get("hope_min", 4) or 4)
    cites = ["GN-F-06", "GN-12", "CC-FT-04", "squad_effects.shop_slot_change"]
    if hope is None:
        return 0.0, f"{name}：希望未知，不按本家券买（要能招本家六星，希望 ≥{need}）", cites
    if hope < need:
        return 0.0, f"{name}：希望 {hope} < {need}，招不起本家六星，不买", cites
    sc = float(cfg.get("score", 72) or 72)
    return sc, f"{name} = 本家券（{'/'.join(table[hit])}）：希望 {hope} ≥{need} 够招本家六星 → 买（价格单源约 5 锭）", cites


# VOD-NR-TJ-01 (幻术杯 x2048x BV1nRWz6GEpy 1:44:30「要补个直升买谁呢…抓银灰吗」→ 1:45:25 银灰): the 诡意行商 also sells a
# 「精英突击招募券」 (8 锭; blackflow.db rc_tickets rogue_6_recruit_ticket_double_1_vip: 先锋 / 近卫, 所有干员直升).  Data only
# from the 突击战术 sub-profile (shops.squad_elite_tickets.<ticket>: squad, hope_min, score, want, account_min_elite):
# bought when the hope covers a recruit and one of `want` is not in the squad and the account (op_roster) has them at
# elite ≥ account_min_elite.  Who is recruited stays the user's order (policy_ops.choose_recruit).
TJ_ELITE_TICKET_ON = True        # test switch: VOD-NR-TJ-01 精英突击招募券 shop weight
TJ_ELITE_TICKET_KEY = "shops.squad_elite_tickets"


def _squad_elite_ticket_score(name: str, ctx: Ctx) -> Optional[tuple[float, str, list[str]]]:
    """None = not a configured 精英 squad ticket (normal rules apply)."""
    if not TJ_ELITE_TICKET_ON:
        return None
    table = _cfg(ctx, TJ_ELITE_TICKET_KEY)
    k = L.key(name)
    hit = next((tk for tk in table if not str(tk).startswith("doc") and L.key(tk) == k
                and isinstance(table[tk], dict)), None)
    if hit is None:
        return None
    cfg = table[hit]
    cites = ["VOD-NR-TJ-01", "x2048x BV1nRWz6GEpy 1:45:25", "rc_tickets rogue_6_recruit_ticket_double_1_vip"]
    if L.norm(str(cfg.get("squad") or "")) not in L.norm(ctx.state.squad_name or ""):
        return 0.0, f"{name} 不是本分队的精英券", cites
    hope, need = ctx.state.hope, int(cfg.get("hope_min", 5) or 5)
    store = mj2_tj01_store(ctx, hope, need)              # VOD-MJ2-TJ-01: F1–2 buy it to store for the 二层尽头
    if (hope is None or hope < need) and store is None:
        return 0.0, f"{name}：希望 {hope if hope is not None else '未知'} < {need}，招不起直升六星，不买", cites
    from bfpilot import profiles as _PF
    floor_el = int(cfg.get("account_min_elite", 2) or 0)
    want = []
    for n in cfg.get("want") or []:
        if O.in_squad(ctx, str(n), include_hired=False):
            continue
        el = _PF.roster().elite(str(n))
        if el is not None and el >= floor_el:
            want.append(str(n))
    if not want:
        return 0.0, f"{name}：计划里的六星（{'、'.join(map(str, cfg.get('want') or []))}）都已在队里或账号练度不够，不买", cites
    sc = float(cfg.get("score", 75) or 75)
    if hope is None or hope < need:
        return sc, (f"{name}（直升）：希望 {hope if hope is not None else '未知'} < {need}，{store}，计划里还没招的 "
                    f"{'、'.join(want[:3])}（招谁仍按招募顺序）"), cites + list(MJ2_TJ01_CITES)
    return sc, f"{name}（直升）：希望 {hope} ≥{need}，计划里还没招的 {'、'.join(want[:3])} → 买（招谁仍按招募顺序）", cites


# VOD-MJ2-TJ-01 (丶明久 BV1wFxs66EYs 04:32 `000270000`: 一层诡意行商 希望 5→0 after 凛御银灰 — 精英突击招募券 8 锭 bought anyway and
# stored with the 重装券; 07:11 一层尽头 AP0 锭 4 only 说服同伴; 15:11–15:56 二层尽头 谒日之祈 → 召集同伴: 重装券 → 机械师 3,
# 精英突击券 → 可露希尔 5 直升 = 精二 → 说服同伴).  Third 突击战术 winner (x2048x / E某人QAQ the same direction; TJ-07 /
# PH_RT01_ON store-and-reroll).  On floors 1–2 the hope gate (hope_min) no longer blocks the buy: the ticket is stored
# (stored tickets < 3, the game's cap) and used at the 险路尽头 召集同伴 once the hope is there.  The `want` / roster check,
# the squad check and every cash reserve stay; who is recruited stays the user's order.
MJ2_TJ01_ON = True
MJ2_TJ01_FLOORS = (1, 2)
MJ2_TJ01_STORE_CAP = 3
MJ2_TJ01_CITES = ["VOD-MJ2-TJ-01", "丶明久 BV1wFxs66EYs 04:32", "丶明久 BV1wFxs66EYs 15:11"]


# VOD-MJ2-TJ-01 (2nd part, coordinator 2026-11-17; 丶明久 03:36 `000205000`: 一层诡意行商 希望 0 → 重装招募券 4 锭 bought and stored,
# 二层尽头 召集同伴 → 机械师 3 希望): 突击战术, floors 1–2, a ≤4 锭 重装招募券 at the 诡意行商 while the hope cannot recruit now
# (< MJ2_HEAVY_HOPE) and no formal 机械师 in the squad, fewer than 3 stored tickets → bought to store.  The user's 「Keep 10」
# holds: while the 谒日之祈 is still to buy (shops.prayer_reserve, F1–2 ending IV) the cash after the buy stays ≥ that
# reserve (10).  On the recruit page the store rules decide (PH_RT01 / class-first / user order).
MJ2_TJ01_HEAVY_ON = True
MJ2_HEAVY_TICKET = "重装招募券"
MJ2_HEAVY_MAX_PRICE = 4
MJ2_HEAVY_HOPE = 3
MJ2_HEAVY_SCORE = 72.0
MJ2_HEAVY_CITES = ["VOD-MJ2-TJ-01", "丶明久 BV1wFxs66EYs 03:36", "user 「Keep 10」 (shops.prayer_reserve)"]


def mj2_heavy_store_score(it: ShopItem, shop: ShopPage, floor: int, ctx: Ctx, cash: Optional[int]
                          ) -> Optional[tuple[float, str, list[str]]]:
    if not MJ2_TJ01_HEAVY_ON or shop.kind != "strange" or floor not in MJ2_TJ01_FLOORS:
        return None
    if L.key(it.name) != L.key(MJ2_HEAVY_TICKET) or "突击战术" not in L.norm(ctx.state.squad_name or ""):
        return None
    if it.price is None or int(it.price) > MJ2_HEAVY_MAX_PRICE or cash is None:
        return None
    hope = ctx.state.hope
    if hope is None or hope >= MJ2_HEAVY_HOPE:
        return None                                       # the hope can recruit now: the normal rules decide
    if O.formal_member(ctx, "机械师"):
        return None
    stored = len(getattr(ctx.state, "stored_tickets", None) or [])
    if stored >= MJ2_TJ01_STORE_CAP:
        return None
    pr = prayer_reserve(ctx, floor)
    if pr is not None and cash - int(it.price) < pr:
        return 0.0, (f"{it.name} {it.price} 锭：买了只剩 {cash - int(it.price)} < {pr}（谒日之祈预留，用户「Keep 10」）→ 不买"
                     f"（VOD-MJ2-TJ-01）"), list(MJ2_HEAVY_CITES)
    return MJ2_HEAVY_SCORE, (f"{floor}层：{it.name} {it.price} 锭，希望 {hope} 现在招不了、队里没有正式机械师 → 买下存着"
                             f"（已存 {stored}），二层险路尽头「召集同伴」再招机械师"
                             + (f"；买完仍守谒日之祈 {pr} 锭" if pr is not None else "")
                             + "（VOD-MJ2-TJ-01 丶明久 一层希望 0 买重装券）"), list(MJ2_HEAVY_CITES)


def mj2_tj01_store(ctx: Ctx, hope: Optional[int], need: int) -> Optional[str]:
    """VOD-MJ2-TJ-01: the why-text when a 精英 squad ticket the hope cannot use now is bought to store; None = no."""
    if not MJ2_TJ01_ON or hope is None:                  # unknown hope: the old 「希望未知 → 不买」
        return None
    floor = ctx.state.floor
    if floor not in MJ2_TJ01_FLOORS:
        return None
    stored = len(getattr(ctx.state, "stored_tickets", None) or [])
    if stored >= MJ2_TJ01_STORE_CAP:
        return None
    return (f"{floor}层先买下存着（已存 {stored} 张 <{MJ2_TJ01_STORE_CAP}），到二层险路尽头「召集同伴」再用"
            f"（VOD-MJ2-TJ-01 丶明久：一层希望 0 照买精英突击券，二层尽头 可露希尔直升精二）")


def _low_diff_ticket_floor(shop: ShopPage, ctx: Ctx, score: float) -> Optional[tuple[float, str]]:
    """2026-11-11 wiring AU-40 (shops.strange_merchant.floor1_low_difficulty, 里雪 BV1fL8d6eEx8): a floor-1 诡意行商
    whose shelf has NO relic slot (low N) → a 招募券 is the thing to buy (raise it to ticket_min_score); the cash goal
    stays the floor-1 exit reserve.  relic_slots = relic items on this shelf (sell rows excluded)."""
    cfg = _cfg(ctx, "shops.strange_merchant.floor1_low_difficulty")
    if not cfg or cfg.get("enabled") is not True or shop.kind != "strange" or (L.floor_of(None, ctx) or 1) > 1:
        return None
    diff = O._difficulty_of(ctx.state)
    if diff is None or diff > int(cfg.get("max_difficulty", 9) or 9):
        return None                                           # 「低难」 must be known (AU-40 is about N7)
    shelf = [it for it in shop.items if not it.sell]
    if len(shelf) < 2:
        return None                                           # a real shelf, not a half-read page
    slots = sum(1 for it in shelf if L.item_category(it.name, ctx) == "relic")
    if slots != 0:
        return None
    mn = float(cfg.get("ticket_min_score", 52) or 52)
    if score >= mn:
        return None
    return mn, f"一层绿店货架 0 格藏品（低难）→ 买招募券（{mn:g} 分，AU-40）"


def _dianxun_score(name: str, ctx: Ctx) -> tuple[float, str, list[str]]:
    k = L.key(name)
    if _no_effect(name, ctx):
        return 0.0, f"{k}：购买弹窗说 0 名可以生效的干员(#23/#29⑨)", ["LRG-23", "R-SH-23"]
    if k == O.MEDICAL_TRAINING and O.norwell_training_status(ctx) == "ready":
        # Used by both the shop and reward comparisons. Keep ordinary relics below this upgrade.
        return float(O.NORWELL_TRAINING_SCORE), "医者-新典训优先拿给诺威尔。她能免费进阶，治疗时还会给目标回复2点技力。", \
            ["R-SH-23", "USER-DIANXUN-FIT", O.NORWELL_TRAINING_CITE]
    targets = L.pdget(ctx, "dianxun_targets", {}) or {}
    tg = None
    for dk, v in targets.items():
        if L.key(dk) == k:
            tg = v
    if tg is None:
        return 0.0, f"{k} 不在典训对象表里（X-突破 / X-侵掠不是进阶）", ["R-SH-23"]
    priority = O.training_priority(ctx, k)
    if k == O.MEDICAL_TRAINING:
        # A recipient page can confirm a previously unknown promotion. A shelf cannot.
        priority = [row for row in priority if row[1] != O.NORWELL]
    if priority and priority[0][0] >= 90:
        score, recipient, reason = priority[0]
        return 88.0, f"{k}优先给{recipient}。{reason}", ["R-SH-23", "USER-DIANXUN-FIT"]
    names = tg if isinstance(tg, list) else [n for lst in tg.values() for n in lst]
    if k == O.MEDICAL_TRAINING:
        names = [n for n in names if n != O.NORWELL]
    # user 2026-11-13 16:30 (run 25 F1: 铁卫-新典训 bought for the 应急 机械师 → 「0 名可以生效」): temporary / 应急
    # operators are not 典训 targets
    team = [n for n in names if L.member_entry(ctx, n) is not None and not L.member_entry(ctx, n).away
            and (O.rarity(ctx, n) or 0) >= 5]
    if priority:
        team = list(dict.fromkeys([row[1] for row in priority] + team))
    in_team, mech_e2 = L.mech_state(ctx)
    if k.startswith("铁卫") and in_team and mech_e2 is False:
        # LRG #23: only when 机械师 is KNOWN not E2 (run 7: he was E2 via 招募精通直升, state unknown → 8 锭 wasted)
        return 90.0, "铁卫-新典训 = 机械师精二门票，见到就买", ["R-SH-23", "shops.strange_merchant.always_buy"]
    if team:
        # LRG #23: any present member (not hired) who is not E2 can use it; 0 when all present members are E2
        cands = [n for n in team if (lambda o: o is not None and not o.promoted and not o.hired)(L.member_entry(ctx, n))]
        if not cands:
            return 0.0, f"{'、'.join(team)} 已精二", ["R-SH-23", "LRG-23"]
        cfg = _civ_nanny_cfg(ctx)
        if cfg is not None:
            nannies = cfg.get("nannies") or {}
            cands = [n for n in cands if any(L.same_name(n, m) for m in nannies)]
            if not cands:
                return 0.0, f"文明开化一层：{k} 的对象不是已招到的保姆，不买（典训只给保姆）", \
                    ["CIV-14", "shops.strange_merchant.civ_floor1_nanny", "伯爵 BV1iVxw6aEgX"]
        return 80.0, f"{k} 的对象 {cands[0]} 在队里，买下立即进阶（购买弹窗再核对可生效人数）", \
            ["R-SH-23", "dianxun_targets", "LRG-23"]
    return 0.0, f"{k} 的对象（{'、'.join(names)}）都不在队里，先有人再买", ["R-SH-23"]


def _strange_floor1_rank(k: str, cat: str, ctx: Ctx) -> Optional[tuple[float, str]]:
    lst = list(L.pdget(ctx, "shops.strange_merchant.floor1_priority", []) or [])
    ins = _cfg(ctx, "shops.strange_merchant.floor1_priority_insert").get(L.squad_profile(ctx))
    for row in ins if isinstance(ins, list) else []:
        # profile 整表替换 floor1_priority 时补上的条目（文明开化：高卢银行支票排在猎犬咖啡后，白哲pure BV1e8xg6XEqz）
        if not isinstance(row, dict) or not row.get("item") or \
                any(L.same_name(L._strip_qual(e)[0], str(row["item"])) for e in lst):
            continue
        at = next((i + 1 for i, e in enumerate(lst) if L.same_name(L._strip_qual(e)[0], str(row.get("after") or "-"))),
                  len(lst))
        lst.insert(at, str(row["item"]))
    for i, entry in enumerate(lst):
        base, qual = L._strip_qual(entry)
        bk = L.key(base)
        hit = (bk == k) or (bk.startswith("招募券/新典训") and cat in ("ticket", "dianxun")) or \
              (bk == "移动件" and cat == "move")
        if hit and "没腿" in qual and L.legs_held(ctx) > 0:
            continue                                 # 文明开化「移动件(没腿时)」
        if hit:
            return 95.0 - 3 * i, f"一层绿店买入优先级第 {i + 1} 位（{entry}）"
    return None


def _civ_f1_power_relic(k: str, price: Optional[int], shop: ShopPage, floor: int, ctx: Ctx, cash: Optional[int]
                        ) -> Optional[tuple[float, str, list[str]]]:
    """VOD-JW-XH-004 / MR-022 (金乌 BV1xhHu6bEy3 2:39-2:58; user-approved 2026-11-13): 文明开化 floor-1 诡意行商 with
    猎犬咖啡 / 鸡尾酒针 on the shelf and cash − price ≥ cash_left_min (20) → buy it ahead of the 8-锭 N-tier relics and
    the plain ticket, outside the floor-1 spend cap.  Cash on hand only: the 前瞻性投资 is never withdrawn (H-02).
    Data: shops.strange_merchant.floor1_power_relic (文明开化 profile policy_overrides).  None = rule silent."""
    cfg = _cfg(ctx, "shops.strange_merchant.floor1_power_relic")
    if not cfg or shop.kind != "strange" or floor > 1 or L.squad_profile(ctx) != "文明开化":
        return None
    if not any(L.same_name(k, n) for n in cfg.get("items") or []):
        return None
    if cash is None or not isinstance(price, int) or isinstance(price, bool):
        return None
    left = int(cfg.get("cash_left_min", 20) or 20)
    if cash - price < left:
        return None
    return float(cfg.get("score", 87)), (f"一层绿店战力藏 {k}（{price} 锭）：买完还剩 {cash - price} ≥{left} 锭（不取投资）"
                                          f"→ 排在 8 锭藏 / 招募券之前（VOD-JW-XH-004）"), \
        ["VOD-JW-XH-004", "MR-022", "shops.strange_merchant.floor1_power_relic", "H-02"]


def _collect_count_score(it: ShopItem, score: float, why: str, ctx: Ctx, yield_n: float = 1.0
                         ) -> Optional[tuple[float, str]]:
    """用户 2026-11-12 「以收藏品的数量为优先 … 零件卖原始锭，原始锭去商店买收藏品」: with macro_plan.collectibles on,
    every relic that is not tiered skip / harmful is worth at least collectibles.shop_min_score (cheaper = higher, more
    collectibles per 锭), so the funding rules (R-SH-32/33) sell non-move parts to buy it.  Ending rules (沙盘 only for
    Ⅱ, 削弱 …) are decided before this and are not touched."""
    try:
        from bfpilot import macroplan as MP
        cc = MP.collect_cfg(ctx)
    except Exception:                                    # noqa: BLE001
        return None
    if not cc or "=skip" in why or "跳过" in why or "负面" in why:
        return None
    lo = float(cc.get("shop_min_score", 60.0))
    per = float(cc.get("cash_per_collectible", 10.0) or 10.0)
    yn = max(0.1, float(yield_n or 1.0))
    cheap = max(0.0, 15.0 - 0.5 * float(it.price) / yn) if isinstance(it.price, (int, float)) else 0.0
    new = max(score, lo + cheap)
    if new <= score:
        return None
    if yn != 1.0 or yield_n is None:
        return new, f"收藏品数量优先: 约 {yn:g} 藏 / {it.price} 锭 → 至少 {new:g} 分(collectibles.yield_by_part, v10 M8-6)"
    return new, f"收藏品数量优先: 藏品至少 {new:g} 分(约 {per:g} 锭/个, 便宜的优先)"


def _part_yield_score(k: str, it: ShopItem, score: float, why: str, ctx: Ctx) -> Optional[tuple[float, str]]:
    """v10 M8-6 (宏观 §8.6): a part that yields collectibles (涂装阿戈尔 2, 佩洛 / 白模狗 / 白模鸟 1, 白模坎诺特 2) ranks
    like that many 藏品 for its price (黄店 4 锭白模 = 1 藏).  涂装黎博利 is not in the table (kept for the boss, M8-3)."""
    try:
        from bfpilot import macroplan as MP
        tbl = MP.collect_cfg(ctx).get("yield_by_part") or {}
    except Exception:                                    # noqa: BLE001
        return None
    yp = next((v for n, v in tbl.items() if L.key(n) == L.key(k)), None)
    if not isinstance(yp, (int, float)) or isinstance(yp, bool) or yp <= 0:
        return None
    return _collect_count_score(it, score, why, ctx, yield_n=float(yp))


def _score_item(it: ShopItem, shop: ShopPage, page: Page, ctx: Ctx, cash: Optional[int], rv: dict
                ) -> tuple[float, str, list[str]]:
    floor = L.floor_of(page, ctx) or 1
    ending = L.ending_of(ctx)
    k = L.key(it.name)
    cat = L.item_category(it.name, ctx)
    if L.originite_like(it.name):                      # shelf prices are always 锭; the name is the risk
        return -1.0, "要源石 / 合成玉 / 提货券", ["H-05"]
    if re.match(r"^余额\d+$", k) or "投资" in k:
        return -1.0, "前瞻性投资入口", ["H-02"]
    # 沙盘: ending II only, one is enough (R-SH-20, R-END-01)
    if k.startswith("沙盘"):
        held_sb = L.holds(ctx, "沙盘α") + L.holds(ctx, "沙盘β")
        if CIV_INV_SHOP_ON and CI.applies(ctx) and L.holds(ctx, k):
            return 0.0, "已经持有同款沙盘，重复购买不能补齐另一款", ["CIV-INV-08"]
        dbl = _double_sandbox_ok(ctx)
        if ending == "II" and held_sb == 0 and floor <= 3:
            sp = _cfg(ctx, "relic_by_ending.II.sandbox_pref")
            if sp and L.same_name(k, "沙盘β") and O.flag_or_var(ctx, str(sp.get("flag") or "prefer_sandbox_alpha")) \
                    and floor <= int(sp.get("wait_until_floor", 2)):
                # C-SH-13 / Q-SH-01: 卡比 / 白樱评论「β +3 费太狠，拿 α（+2）」—— 只有用户打开开关才等线人
                return float(sp.get("beta_score", 40)), \
                    f"用户选了优先沙盘α（+2 费，线人「我受雇于梅兰德」）：{floor} 层先不买沙盘β（+3 费）", \
                    ["relic_by_ending.II.sandbox_pref", "C-SH-13", "小鬼卡比 BV16HKn6gEN1"]
            return 88.0, "结局Ⅱ：沙盘β 一个就够，第一页见到就买", ["R-SH-20", "R-END-01", "relic_by_ending"]
        if dbl and held_sb < 2 and floor <= 3 and ending in ("II", "IV"):
            if CIV_INV_SHOP_ON and held_sb == 1 and CI.applies(ctx):
                ok, cwhy = CI.second_sandbox_ok(ctx, floor)   # 学集裁判09 3:06: 第二个沙盘三层再拿（有对冲藏品可提前）
                if not ok:
                    return 0.0, cwhy, ["R-SH-20", "CIV-INV-08", "学集裁判09 BV1rMsa6WEhr 3:06"]
            # playbook L655 / L710 / R2 #67: 异格失恒常量（或同局连打Ⅱ+Ⅳ）几乎必须双沙盘
            return 86.0, f"异格失恒常量 / 同局Ⅱ+Ⅳ：要双沙盘（已有 {held_sb} 个）", \
                ["R-SH-20", "relic_by_ending.II.avoid_except", "R2 #67"]
        sb = _cfg(ctx, SANDBOX_IV_KEY)
        if sb and sb.get("enabled") is not False and shop.kind == "strange" and L.same_name(k, "沙盘β") and \
                held_sb == 0 and ending in [str(x) for x in sb.get("endings") or ["IV"]] and \
                floor in [int(x) for x in sb.get("floors") or [1, 2]] and it.price is not None and \
                int(it.price) <= int(sb.get("max_price", 1)):
            # BUG-YY-02 (partial, 余余银 BV1npW16tEU5 11:39): a 1 锭 沙盘β keeps the 双沙盘 Ⅳ route (窥视箱中 → 失恒常量,
            # 89c needs sandbox_count ≥2) possible; the 线人 choice and the route itself stay unchanged (YY-EV-01: user)
            return float(sb.get("score", 80)), \
                f"结局Ⅳ：绿店 {it.price} 锭沙盘β 见到就买（留住双沙盘 → 失恒常量进六层的可能；线人选项不变，待用户 YY-EV-01）", \
                ["BUG-YY-02", SANDBOX_IV_KEY, "余余银 BV1npW16tEU5 11:39"]
        return 0.0, f"沙盘只在结局Ⅱ买、只要一个（当前目标结局{ending}）", ["R-SH-20", "R-L-21"]
    kc = _kannote_civ(k, page, ctx, cash)
    if kc is not None:
        return kc
    score, why, cites = 0.0, "", []
    wang_open = L.squad_profile(ctx) == "多边贸易" and L.op_entry(ctx, "望") is not None and \
        L.op_entry(ctx, "望").promoted is not True
    if wang_open and ((cat == "ticket" and k.startswith("特种")) or (cat == "dianxun" and k.startswith("锈刃"))):
        # MB-30 / 一层绿店：望开且望未精二 → 特种券（进阶 3 希望）/ 锈刃-新典训
        return 86.0, f"多边贸易望开：望未精二，{k} 送望精二", ["MB-30", "R-SH-20", "shops.buy_priority_by_floor"]
    if cat == "ticket":
        score, why, cites = _ticket_score(it.name, ctx)
        lo = _low_diff_ticket_floor(shop, ctx, score)          # 2026-11-11 wiring AU-40
        if lo is not None:
            score, why, cites = lo[0], why + "；" + lo[1], cites + ["AU-40", "shops.strange_merchant.floor1_low_difficulty"]
        ct = _corn_ticket_score(it, score, floor, ctx)          # VOD-XL2-SH-01 (用户 2026-11-13 批准)
        if ct is not None:
            score, why, cites = ct[0], (why + "；" if why and score > 0 else "") + ct[1], cites + ct[2]
        zs = _promote_ticket_score(it, shop, floor, ctx)        # VOD-ZS-SH-01 / BUG-ZS-02 (哲三 BV1iaW16HEoT 05:44)
        if zs is not None and zs[0] > score:
            score, why, cites = zs[0], zs[1] + ("；" + why if why and score > 0 else ""), cites + zs[2]
        hs = mj2_heavy_store_score(it, shop, floor, ctx, cash)  # VOD-MJ2-TJ-01 (丶明久 03:36: 重装券 4 存到二层尽头)
        if hs is not None and hs[0] > score:
            score, why, cites = hs[0], hs[1] + ("；" + why if why and score > 0 else ""), cites + hs[2]
        tj = _tj02_score(it, shop, page, floor, ctx, cash)       # VOD-FD-TJ-02 (E某人QAQ 41:28 / 42:11)
        if tj is not None and (tj[0] > score or tj[0] <= 0):
            score, why, cites = tj[0], tj[1] + ("；" + why if why and score > 0 else ""), cites + tj[2]
    elif cat == "dianxun":
        score, why, cites = _dianxun_score(it.name, ctx)
        tj = _tj02_score(it, shop, page, floor, ctx, cash)       # VOD-FD-TJ-02: 折戟-新典训 → 赤刃明霄陈 精二
        if tj is not None and tj[0] > score:
            score, why, cites = tj[0], tj[1] + ("；" + why if why and score > 0 else ""), cites + tj[2]
    elif cat == "relic":
        score, why, cites = rv.get(it.name, (30.0, "表外藏品", ["R-L-22"]))
        if not any(t in why for t in ("=must", "=good", "=skip")):
            skip = _effect_skip(k, it.effect or "", ctx)
            if skip:
                score, why, cites = min(score, 20.0), why + "；" + skip, cites + ["relic_tiers.effect_skip"]
        eg = _effect_good(k, it.effect or "", ctx, page)
        if eg is not None and "=skip" not in why and "跳过" not in why and score < eg[0]:
            score, why, cites = eg[0], why + "；" + eg[1], cites + ["relic_tiers.effect_good", eg[2]]
        hc = _hoard_cap(k, ctx, page, cash, it.price)
        if hc is not None and "=must" not in why and score > hc[0]:
            score, why, cites = hc[0], why + "；" + hc[1], cites + ["relic_tiers.hoard_only", hc[2]]
        sk = _speed_skip(k, it.effect or "", ctx, page)
        if sk is not None and "=must" not in why and score > sk[0]:
            score, why, cites = sk[0], why + "；" + sk[1], cites + ["relic_tiers.speed_skip", sk[2]]
        cs = _collect_count_score(it, score, why, ctx)       # 用户 2026-11-12 收藏品数量优先
        if cs is not None:
            score, why, cites = cs[0], why + "；" + cs[1], cites + ["macro_plan.collectibles"]
        sv = _low_life_survival(k, ctx)                       # VOD-YY-SH-02 (余余银 1:27:03)
        if sv is not None and score < sv[0] and "=skip" not in why:
            score, why, cites = sv[0], sv[1] + ("；" + why if why else ""), cites + sv[2]
    elif shop.kind == "secret":
        score, why, cites = _secret_part_score(k, cat, page, ctx)
        fb = _lovegrass_farm_buy(k, it, score, page, ctx)        # VOD-PD-ECO-01: 恋心草农场 8 锭买
        if fb is not None:
            score, why, cites = fb[0], why + "；" + fb[1], cites + fb[2]
        pys = _part_yield_score(k, it, score, why, ctx)
        if pys is not None:
            score, why, cites = pys[0], why + "；" + pys[1], cites + ["macro_plan.collectibles.yield_by_part"]
        if cat == "concept":
            sk = _speed_skip(k, "", ctx, page, concept=True)
            if sk is not None and score > sk[0]:
                score, why, cites = sk[0], why + "；" + sk[1], cites + ["relic_tiers.speed_skip", sk[2]]
        if cat == "seed":
            nt = _cfg(ctx, "shops.secret_merchant.shop_type_rules").get("natural_type") or {}
            free0 = L.box_free_of(ctx)
            if nt and _shop_type(shop, ctx) == "自然物型" and it.price is not None and cash is not None and \
                    free0 is not None and free0 >= int(nt.get("box_free_min", 1)) and \
                    cash - it.price >= _reserve(shop, floor, ctx)[0] + int(nt.get("cash_margin", 8)):
                # 里雪りあ BV1fL8d6eEx8：自然物型黄店买种子（店里拿板藤 / 结构性原理 / 遥控器只能靠种子），不刷（C-SH-29）
                score, why = float(nt.get("seed_score", 55)), "自然物型黄店：买种子（板藤 / 结构性原理 / 遥控器只能靠种子），这家不刷新"
                cites = ["shops.secret_merchant.shop_type_rules", "里雪りあ BV1fL8d6eEx8", "C-SH-29"]
        wp = _cfg(ctx, "relic_pools.white_model_pool")
        if cat == "concept" and wp and L.relic_filter_on(ctx) and \
                any(L.same_name(k, x) for x in wp.get("sources") or []):
            # 北城 BV1Dd4V6xEwV：白模 / 涂装的藏品池没有果腹 / 复得之轮 / 铁锤 → 过藏找四大天王要走仙女 / 紧急 / 失与得
            why += f"；{k} 的藏品池没有{'、'.join(wp.get('excludes') or [])}，过藏别指望它"
            cites = cites + ["relic_pools.white_model_pool", "北城 BV1Dd4V6xEwV"]
        if floor >= 5 and score < CRITICAL_SCORE:
            lf = _cfg(ctx, "shops.secret_merchant.late_floor5_plus_rule")
            keep = [L.key(x) for x in (L.pdget(ctx, "part_value.concepts_by_ending", {}) or {}).get(ending, [])]
            keep += [L.key(x) for x in lf.get("keep_concepts") or []]
            if lf and floor >= int(lf.get("from_floor", 5)) and L.squad_profile(ctx) not in (
                    lf.get("except_profiles") or []) and cat != "move" and not (cat == "concept" and k in keep):
                cap = float(lf.get("cap", 40))
                if score > cap:
                    score, why = cap, why + "；五层起黄店只买行动力和移动件，现金留给诡意行商清店"
                    cites = cites + ["AU-45", "CIV-54", "shops.secret_merchant.late_floor5_plus_rule"]
        pb = _cfg(ctx, "shops.secret_merchant.plank_buy")
        n_plank = L.holds(ctx, "板藤")
        free = L.box_free_of(ctx)
        mj_pump = mj_plank_pump(shop, ctx, floor)
        box_min = int(pb.get("box_free_min", 1)) if pb else 1
        if mj_pump:
            box_min = min(box_min, -MJ_PLANK_OVERLOAD)    # VOD-MJ-ECO-01: 超载照买 (箱 11→20/14), resold before leaving
        if pb and n_plank >= 1 and L.is_part(cat) and cat != "seed" and it.price is not None \
                and free is not None and free >= box_min:
            moss = L.holds(ctx, str(pb.get("plus_moss") or "多生苔藓")) if pb.get("plus_moss") else 0
            lim = int(pb.get("per_plank", 4)) * n_plank + moss
            if it.price <= lim and score < float(pb.get("score", 55)):
                score = float(pb.get("score", 55))
                why = f"板藤涨估价：{n_plank} 株，{it.price} 锭零件 ≤{lim} → 估价 +{4 * n_plank}（买完卖回）" + \
                    ("；" + why if why else "")
                cites = cites + ["06§10.2", "shops.secret_merchant.plank_buy"]
        if mj_pump and pb and L.is_part(cat) and cat != "seed" and it.price is not None \
                and int(it.price) <= MJ_PLANK_MAX_PRICE and score >= float(pb.get("score", 55)):
            why += (f"；多边贸易持板藤：园圃 ≤{MJ_PLANK_MAX_PRICE} 锭的件全买（每件 +{4 * n_plank} 估价 ≥ 价钱，"
                    f"钱留在板藤里带去诡意行商卖，不占后面商店的预留；VOD-MJ-ECO-01 丶明久 板藤 28→200）")
            cites = cites + list(MJ_ECO01_CITES)
        mp_ = moss_pump_cfg(ctx, cash)
        _mmax = int(mp_.get("max_price", 4)) if mp_ is not None else 4
        if mp_ is not None and WIN_MOSS_PUMP_ON:
            _mmax = max(_mmax, L.holds(ctx, str(mp_.get("moss") or "多生苔藓")))      # WIN-SH-MOSS: price ≤ moss held
        if mp_ is not None and WIN_MOSS_PUMP_ON and k == L.key(str(mp_.get("moss") or "多生苔藓")) \
                and it.price is not None and int(it.price) <= WIN_MOSS_NEW_MAX_PRICE \
                and score < float(mp_.get("score", 56)):
            n_moss = L.holds(ctx, str(mp_.get("moss") or "多生苔藓"))
            score = float(mp_.get("score", 56))
            why = (f"苔藓泵：已有 {n_moss} 株多生苔藓，再买一株（{it.price} 锭）一起涨估价、最后批量卖"
                   f"（WIN-SH-MOSS 绵阳怪兽 S5）") + ("；" + why if why else "")
            cites = cites + ["WIN-SH-MOSS", "VOD-MZ-EC-01", MOSS_PUMP_KEY]
        elif mp_ is not None and L.is_part(cat) and cat != "concept" and it.price is not None and \
                int(mp_.get("min_price", 2)) <= int(it.price) <= _mmax and \
                score < float(mp_.get("score", 56)) and k != L.key(str(mp_.get("moss") or "多生苔藓")):
            n_moss = L.holds(ctx, str(mp_.get("moss") or "多生苔藓"))
            score = float(mp_.get("score", 56))
            why = (f"苔藓涨估价：{n_moss} 株多生苔藓、没有板藤，{it.price} 锭零件 → 每株估价 +1（共 +{n_moss}），"
                   f"买完卖回、苔藓最后批量卖（VOD-MZ-EC-01 绵阳怪兽 2:22:42 苔藓 85→98）") + ("；" + why if why else "")
            cites = cites + ["VOD-MZ-EC-01", MOSS_PUMP_KEY, "绵阳怪兽 BV1i8Wa6LE4k 2:22:42"]
        sr = _cfg(ctx, "shops.secret_merchant.sad_red_stack")
        if sr and floor >= int(sr.get("from_floor", 6)) and L.holds(ctx, str(sr.get("relic") or "悲伤的红")) and \
                cat in (sr.get("cats") or []) and it.price is not None and it.price <= int(sr.get("max_price", 4)) and \
                free is not None and free >= int(sr.get("box_free_min", 1)) and score < float(sr.get("score", 55)):
            # 阿泽40K BV1cd4A62EGv 本源队六层：持悲伤的红，每个零件全体 +8% → 便宜零件全部买下叠层（MB-27 推广）
            score = float(sr.get("score", 55))
            why = f"六层持悲伤的红：{k} {it.price} 锭，每个零件全体 +8%，买下叠层" + ("；" + why if why else "")
            cites = cites + ["shops.secret_merchant.sad_red_stack", "MB-27", "阿泽40K BV1cd4A62EGv"]
    else:
        score, why, cites = L.part_value(it.name, cat, page, ctx)
        if cat == "natural" and k != "回声玉米":
            score -= 10.0
            why += "；绿店现金优先买藏品"
            cites = cites + ["R-SH-01"]
    if shop.kind == "strange":
        never = [L.key(L._strip_qual(x)[0]) for x in L.pdget(ctx, "shops.strange_merchant.floor1_never", []) or []]
        if k in never and floor <= 1:
            vip = _floor1_vip_ok(k, ctx, cash)
            if not vip:
                return 0.0, f"一层绿店不买 {k}", ["R-SH-20"]
            vcfg = _cfg(ctx, "shops.strange_merchant.floor1_vip_exception")
            # floor1_never 「(例外: 远程/打仗多且有余钱)」接线（重生之冰 BV1Z3b16YEjB；C-24）
            return max(score, float(vcfg.get("score", 60))), vip, \
                cites + ["shops.strange_merchant.floor1_vip_exception", "C-24", "重生之冰 BV1Z3b16YEjB"]
        always = {L.key(L._strip_qual(x)[0]) for x in L.pdget(ctx, "shops.strange_merchant.always_buy", []) or []}
        if k in always and k == "基础物联终端":
            score, why, cites = max(score, 65.0), "基础物联终端（4 锭）见到就买", cites + ["R-SH-20"]
        if floor <= 1:
            ol = _floor1_only_listed(k, cat, score, ctx)
            if ol and score > 0:
                # awsdf9 BV1nHYc6XEFF P2 第 3 条：多边一层绿店只买 4 类（C-SH-36）
                return 0.0, ol, cites + ["shops.strange_merchant.floor1_only_listed", "awsdf9 BV1nHYc6XEFF", "C-SH-36"]
            r = _strange_floor1_rank(k, cat, ctx)
            if r is not None and score > 0:
                if cat in ("ticket", "dianxun", "move") and score < BUY_MIN_SCORE:
                    pass                                    # 券/典训/移动件 only when they serve something
                elif why.startswith("精锐券"):
                    pass                                    # 只因 5★ 临时招募而买的精锐券：不是「为精二主C」的券，不抬优先级
                elif "AU-40" in why or "= 本家券" in why:
                    pass                                    # 2026-11-11 wiring: low-N floor / 协议券 keep their own score
                else:
                    score, why = max(score, r[0]), r[1] + ("；" + why if why else "")
                    cites = cites + ["R-SH-20", "shops.strange_merchant.floor1_priority"]
                    if ZS_SH01_ON and cat == "ticket" and "VOD-ZS-SH-01" in cites:
                        # VOD-ZS-SH-01: every 精二 ticket shares this rank → keep the user order inside it
                        # (机械师 > 其他精一六星(主C在队) > 主C > 其他六星) with a tie-break below 1 point
                        _zt = promote_ticket_target(it.name, ctx)
                        if _zt is not None:
                            score += max(0.0, _zt[1] - ZS_SH01_SCORES["other"]) / 20.0
            pr = _civ_f1_power_relic(k, it.price, shop, floor, ctx, cash) if cat == "relic" and score > 0 else None
            if pr is not None and score < pr[0]:                       # VOD-JW-XH-004 / MR-022
                score, why, cites = pr[0], pr[1] + ("；" + why if why else ""), cites + pr[2]
        elif cat == "dianxun" and score < BUY_MIN_SCORE and _hot_kettle_on(ctx, floor):
            hk = _hot_kettle_on(ctx, floor) or {}
            score, why = float(hk.get("dianxun_score", 52)), "结局Ⅳ生吃：买空典训格，该格刷成热水壶（+2 生命上限）[单源]"
            cites = cites + ["shops.strange_merchant.hot_kettle", "八云月 BV1rTJd6yE4U"]
        elif cat == "dianxun" and score < BUY_MIN_SCORE and \
                _dianxun_push(k, ctx, floor, cash, it.price, _reserve(shop, floor, ctx)[0]):
            push = _cfg(ctx, "shops.strange_merchant.dianxun_slot").get("push") or {}
            score, why = float(push.get("score", 51)), _dianxun_push(k, ctx, floor, cash, it.price,
                                                                     _reserve(shop, floor, ctx)[0])
            cites = cites + ["shops.strange_merchant.dianxun_slot", "五十块芝士卷 BV1gJgG65Es2", "C-SH-31"]
        elif cat == "relic":
            price = it.price or 0
            tier_must = "=must" in why or "VOD-YY-SH-02" in why   # 评级表 / 条件评级 / 分队表 = must; 低血保命藏
            hr = _cfg(ctx, "shops.strange_merchant.clear_timing_highroll")
            late = _late_refresh(shop, page, ctx, cash)
            pc = _cfg(ctx, "shops.strange_merchant.pool_cycle")
            if late and any(L.same_name(k, t) for t in late["left"]):
                # Zackrein / 萧然Q BV1aGng6qEio：后期钱多专门刷新找金酒之杯 / 薄行囊
                score, why = max(score, float(late.get("target_score", 72))), why + "；后期刷新目标（金酒之杯 / 薄行囊）"
                cites = cites + ["shops.strange_merchant.late_refresh_targets", "Zackrein BV1aGng6qEio"]
            elif hr and ending == str(hr.get("ending") or "IV") and floor >= int(hr.get("from_floor", 5)) and \
                    _valuation(ctx) >= int(hr.get("min_valuation", 700)) and score > 10:
                score, why = max(score, float(hr.get("score", 55))), why + f"；Ⅳ线估价 {_valuation(ctx)} ≥700：五层清店"
                cites = cites + ["shops.strange_merchant.clear_timing_highroll", "伯爵 BV1iVxw6aEgX"]
            elif cash is not None and cash >= clear_cash(ctx)[0]:
                c_all, _, hn = clear_cash(ctx)
                if score > 10:
                    score, why = max(score, 55.0), why + f"；可用钱 ≥{c_all} 清店" + (f"（{hn}）" if hn else "")
                    cites = cites + ["R-SH-22"] + (["shops.strange_merchant.clear_thresholds_hammer",
                                                    "糯米没有球 BV1EWxd6sEVn"] if hn else [])
            elif _mt_f4_cheap(k, it.price, score, why, ctx, floor, cash, _reserve(shop, floor, ctx)[0]):
                # 有精二就能杀攻略组 BV1vt3M6jEqE 核心结论 4：多边四层诡意行商 6 / 8 锭有正面效果的藏品全买（筛藏品池）
                mt = _mt_f4_cheap(k, it.price, score, why, ctx, floor, cash, _reserve(shop, floor, ctx)[0]) or {}
                score, why = float(mt.get("score", 52)), why + f"；多边四层：{price} 锭有正面效果的藏品全买（筛藏品池）"
                cites = cites + ["shops.strange_merchant.multitrade_f4_cheap_relics", "有精二就能杀 BV1vt3M6jEqE"]
            elif pc and price == int(pc.get("price", 12)) and 10 < score < float(pc.get("score", 52)) and \
                    cash is not None and cash - price >= _reserve(shop, floor, ctx)[0] + int(pc.get("cash_margin", 12)) \
                    and L.cond_true(ctx, str(pc.get("if") or "False"), page) is True:
                # 重生之冰 BV1Z3b16YEjB 核心结论 10：过藏 —— 12 锭档早买掉，池子才轮到目标藏品
                score, why = float(pc.get("score", 52)), why + "；过藏：12 锭档早买掉推进藏品池 [单源]"
                cites = cites + ["shops.strange_merchant.pool_cycle", "重生之冰 BV1Z3b16YEjB"]
            elif not tier_must and _final_spend_lift(it.price, score, why, shop, floor, ctx, page) is not None:
                fsl = _final_spend_lift(it.price, score, why, shop, floor, ctx, page) or (score, "")
                score, why = max(score, fsl[0]), why + "；" + fsl[1]
                cites = cites + list(PM_EC01_CITES) + [PM_EC01_KEY]
            elif price >= 16 and not tier_must and _spend_down_16(k, it.price, score, why, shop, floor, ctx, page):
                why += "；" + _spend_down_16(k, it.price, score, why, shop, floor, ctx, page)
                cites = cites + ["VOD-ECON-BUY-01", SPEND_DOWN_KEY]
            elif price >= 16 and not tier_must and _sixteen_cap_exempt(k, ctx, page):
                why += "；" + _sixteen_cap_exempt(k, ctx, page)
                cites = cites + ["shops.strange_merchant.sixteen_cap_exempt", "凉笙づ BV1KgJ862EUj"]
            elif price >= 16 and not tier_must and (cash is None or cash < clear_cash(ctx)[1]):
                score, why = min(score, 40.0), why + f"；16 锭档钱很多（≥{clear_cash(ctx)[1]}）才买"
                cites = cites + ["R-SH-21", "R-SH-22"]
    hole = _blue_hole(ctx)
    if hole and score >= 0:
        # awsdf9 BV1nHYc6XEFF P3 技巧 14：全知者盲区（刷新洞）里的商店放开买，买断热水壶，叠玉米
        hv = float(hole.get("kettle_score", 80)) if L.same_name(k, "热水壶") else \
            float(hole.get("corn_score", 70)) if k == "回声玉米" else None
        if hv is not None and score < hv:
            score, why = hv, f"刷新洞商店：{'买断热水壶' if hv >= 80 else '叠玉米'}" + ("；" + why if why else "")
            cites = cites + ["wonderland_fog.blue.shop_rule", "awsdf9 BV1nHYc6XEFF"]
    return score, why, cites


WIN_LOGI_ON = True                      # WIN-LOGI-ECO (2026-11-15 winners' adoption; 后勤分队 only)


def _secret_part_score(k: str, cat: str, page: Page, ctx: Ctx) -> tuple[float, str, list[str]]:
    """R-SH-10 visit order mapped to scores: free items → legs → fullmap → naturals → concepts."""
    floor = L.floor_of(page, ctx) or 1
    ending = L.ending_of(ctx)
    c10 = ["R-SH-10"]
    prof = L.squad_profile(ctx)
    if cat == "move":
        if prof == "文明开化" and k == "老妈妈的融雪":
            lo, hi = (L.pdget(ctx, "thresholds.civ.melt_snow_carry", [1, 2]) or [1, 2])[:2]
            n = L.holds(ctx, k)
            if n < int(lo):
                return 68.0, f"文明开化：融雪常带 {lo}–{hi} 个（长跳先用融雪）", c10 + ["CIV-74", "CC-12"]
            if n < int(hi):
                return 50.0, f"文明开化：融雪带到 {hi} 个", c10 + ["CIV-74", "CC-12"]
            return 20.0, f"融雪已有 {n} 个", c10 + ["CIV-74"]
        if prof == "文明开化" and k == "坎诺特的触须" and floor >= 4 and L.holds(ctx, k) == 0:
            return 66.0, "文明开化：四层起触须常备 1 个", c10 + ["CIV-74", "CC-12"]
        if prof == "多边贸易" and floor >= 6 and k in ("报废轮子", "报废假肢") and L.holds(ctx, "悲伤的红"):
            return 55.0, f"六层买{k}叠悲伤的红（每个零件全体 +8%）", c10 + ["MB-27"]
        if prof == "多边贸易" and k not in _FULLMAP and \
                sum(1 for n in L.held_parts(ctx) if L.item_category(n, ctx) == "move") >= 6:
            return 25.0, "多边贸易：加工品已有 6 件（零件箱 4:5:3）", c10 + ["MB-17"]
        if k in ("重弹簧", "小八界"):
            ap = L.ap_of(page, ctx)
            if k == "小八界" and floor == 3:
                return 0.0, "三层 boss 前不用小八界", c10 + ["R-F-52"]
            sb = _cfg(ctx, "shops.secret_merchant.spring_bagua_no_stack")
            if sb:
                low = float(sb.get("score", 10))
                cite_sb = c10 + ["shops.secret_merchant.spring_bagua_no_stack", "某中二的鸽子 BV13ft264EbS"]
                if L.holds(ctx, k) >= 1:
                    return low, f"已持有 {k}，本层用不完，不再买（爆背包会被迫卖涂装 / 引擎）", cite_sb
                free = L.box_free_of(ctx)
                if free is not None and free < int(sb.get("box_free_min", 2)):
                    return low, f"零件箱只剩 {free} 格，不为 {k} 占格", cite_sb
            if ap is not None and ap >= 1 and L.floor_unexplored(page, ctx):
                return 58.0, f"{k} 不耗行动力且本层还有要走的节点", c10 + ["R-F-51"]
            return 0.0, f"{k} 只能本层用，本层已没有要走的（或行动力未知）", c10 + ["R-F-13", "R-F-51"]
        if k == "标准引擎":
            if L.holds(ctx, "标准引擎") >= 2:
                return 0.0, "已有 2 个标准引擎（别带 3 个过层）", c10 + ["R-F-57"]
            return 75.0, "标准引擎见到就买（常规腿）", c10 + ["R-SH-10", "items.标准引擎"]
        if k in ("试作外骨骼", "气垫底座"):
            legs = L.legs_held(ctx)
            if legs < 2:
                return 65.0, f"常规腿只有 {legs} 件（目标 ≥2）", c10 + ["R-F-58", "shops.secret_merchant.floor2_targets"]
            return 25.0, "常规腿已够", c10 + ["R-F-57"]
        gf = _cfg(ctx, "shops.secret_merchant.holding_guofu")
        sp = L.move_spec(k)
        if gf and k not in _FULLMAP and sp is not None and sp.uses == int(gf.get("uses", 1)) and sp.ap_cost >= 1 \
                and L.holds(ctx, str(gf.get("relic") or "果腹")):
            return float(gf.get("score", 60)), f"持果腹：{k} 只有 1 次耐久，最后一次移动不耗行动力", \
                c10 + ["shops.secret_merchant.holding_guofu", "自在道爷 BV1Uc3J6YESY"]
        if k in _FULLMAP:
            if k == "一次性喷气背包" and floor >= 3 and L.holds(ctx, "一次性喷气背包") == 0 and ending != "II":
                # LRG #29⑧: the floor-5 boss needs a 0-AP entry item; above 结构性原理 (70) / legs, below CRITICAL
                return 78.0, "boss 前要有 0 行动力进 boss 的件：喷气背包优先(#29⑧)", c10 + ["R-F-54", "#29⑧"]
            has_full = any(L.holds(ctx, n) for n in _FULLMAP)
            if k == "坎诺特的触须" and L.holds(ctx, k) == 0:
                return 62.0, "坎诺特的触须常备 1 个（飞行商 +4 锭）", c10 + ["R-F-55"]
            if not has_full:
                return (70.0 if k == "结构性原理" else 62.0), "还没有全图飞，补 1 个", c10 + ["R-F-54"]
            return 30.0, "已有全图飞", c10 + ["R-F-54", "R-F-57"]
        v, why, cites = L.part_value(k, cat, page, ctx)
        return min(v, 45.0), why, c10 + cites
    if cat == "natural":
        if WIN_LOGI_ON and "后勤" in str(ctx.state.squad_name or "") and floor in (2, 3):
            # WIN-LOGI-ECO (哲三 BV1iaW16HEoT 后勤 结局Ⅳ, won: F2 秘境 回声玉米 8 first, F3 霜晶树 12; VOD-ZS-HB-01)
            if k == "回声玉米" and floor == 2:
                return 72.0, "后勤二层黄店：回声玉米先买（每招一人 +3，WIN-LOGI-ECO 哲三）", ["WIN-LOGI-ECO", "VOD-ZS-HB-01"]
            if k == "霜晶树":
                return 60.0, "后勤二三层也买霜晶树（每战涨估价，WIN-LOGI-ECO 哲三 F3）", ["WIN-LOGI-ECO", "VOD-ZS-HB-01"]
        if GR_FROST_BUY_ON and k == "霜晶树" and prof == "多边贸易" and 1 <= int(floor or 0) <= 3:
            # GR-FROST-BUY (user 2026-11-15 「Buy it (winners)」: HX BV1aqWa66EUV 12→50, 摩根 sold at 42, 青岛萌香 at 50):
            # 多边 F1–F3 buys 霜晶树 when the cash allows — the score stays below CRITICAL, so the reserve holds (wants);
            # supersedes MB-20 / the 二层不买 row / 89e frost_tree_f1_3.  Selling unchanged (WIN_FROST_RIPE_ON 40 / 30)
            return GR_FROST_BUY_SCORE, f"多边 {floor} 层黄店：霜晶树也买（每战涨估价，熟了卖；GR-FROST-BUY 赢家 12→50）", \
                ["GR-FROST-BUY", "HX BV1aqWa66EUV", "摩根和外公 BV1onWD6PE9e", "青岛萌香"]
        if floor == 2 and k == "霜晶树" and prof != "文明开化":
            # 文明开化 CIV-75 keeps 霜晶树 in its floor-2 ranking (after 玉米); everyone else: R-SH-14 / MB-20
            for ex in L.pdget(ctx, "shops.secret_merchant.floor2_targets.no_buy_exceptions", []) or []:
                if not isinstance(ex, dict) or not L.same_name(k, str(ex.get("item") or "")):
                    continue
                if ex.get("unless_flag") and O.flag_or_var(ctx, str(ex["unless_flag"])):
                    continue
                if prof in (ex.get("except_profiles") or []):
                    continue
                if L.cond_true(ctx, str(ex.get("if") or "False"), page) is True:
                    # 重生之冰 BV1Z3b16YEjB：行动力溢出、本层还有 ≥3 仗 → 二层也买，打完回黄店卖（flags.frost_tree_temp）
                    return float(ex.get("score", 55)), "二层霜晶树例外：行动力溢出且本层还有 ≥3 仗，买来每战加钱，打完回黄店卖", \
                        ["shops.secret_merchant.floor2_targets.no_buy_exceptions", "重生之冰 BV1Z3b16YEjB"]
            return 0.0, "二层不买霜晶树", ["R-SH-14", "shops.secret_merchant.floor2_targets"]
        if k == "霜晶树" and prof == "多边贸易" and (floor <= 3 or not L.holds(ctx, "恋心草")
                                                    or ctx.state.flags.get("unstable_battles")):
            return 0.0, "多边贸易：霜晶树二三层不买；四层起只在有恋心草、作战稳时买", ["MB-20"]
        if k == "恋心草":
            nb = L.na_lovegrass_block(ctx, floor, buy=True)       # VOD-NA-LIFE-01 / VOD-NA-LP-02 (钠镓 25:11 第 2 件)
            if nb is not None:
                return 0.0, nb[0], nb[1]
        if k == "恋心草" and L.low_life_now(ctx) is not None and \
                L.key(k) in [L.key(x) for x in (_cfg(ctx, L.TN_LOW_LIFE_KEY).get("shop_no_buy") or [])]:
            return 0.0, f"{L.low_life_now(ctx)}：恋心草让每次漏怪多扣 1 目标生命，不买（VOD-TN-LP-01）", \
                list(L.TN_LOW_LIFE_CITES)
        if k == "恋心草":
            cap = 2 if ctx.state.flags.get("unstable_battles") else 4
            if L.holds(ctx, k) >= cap:
                return 0.0, f"恋心草已有 {L.holds(ctx, k)} 个（上限 {cap}，每株让漏怪多扣 1）", \
                    ["R-SH-14", "natural_rank_by_floor.dlc1_notes"]
        if k == "雾滚草" and "踏足" in (ctx.state.squad_name or ""):
            return 70.0, "踏足遍历：雾滚草必拿（每揭示一个节点 +1）", ["GN-14", "GN-H-02"]
        rank = _buy_natural_rank(floor, ctx)
        if k in rank:
            i = rank.index(k)
            score = 70.0 - 5 * i
            why = f"{floor} 层自然物买入排序第 {i + 1} 位"
            if k == "生逝" and prof == "文明开化" and ending == "IV" and not L.holds(ctx, "谒日之祈") and floor <= 2:
                score, why = score - 25.0, why + "；谒日之祈还没付，生逝每步 −1 锭，先别拿"
            return score, why, ["R-SH-14", "natural_rank_by_floor"] + (["CIV-75"] if prof == "文明开化" else [])
        if k == "浪花":
            return 20.0, "浪花：除非没别的", ["R-SH-14"]
        return 0.0, f"{k} 不在 {floor} 层的买入排序里", ["R-SH-14"]
    if cat == "concept":
        v, why, cites = L.concept_value(k, page, ctx)
        v, why, cites = L.offered_fish(k, v, why, cites, page, ctx)     # VOD-HO-FISH-01: a second fish = filler
        for cname, need in (_cfg(ctx, "shops.secret_merchant.concept_skip_if_held")).items():
            if not isinstance(need, dict) or not L.same_name(k, cname):
                continue
            hit = [f"{n}×{L.holds(ctx, n)}" for n, c in need.items()
                   if isinstance(c, int) and not isinstance(c, bool) and L.holds(ctx, n) >= c]
            if hit:
                # 重生之冰 BV1Fqtd6YE21 47:30：手上已有 2–3 棵霜晶树 / 4–5 株玉米时不买涂装阿戈尔
                return 20.0, f"{k}：手上已有 {'、'.join(hit)}（高价值自然物够多），不买", \
                    cites + ["shops.secret_merchant.concept_skip_if_held", "重生之冰 BV1Fqtd6YE21"]
        gate = _cfg(ctx, "part_value.concept_notes.box_cap_gate")
        cap_now = L.var(ctx, "box_cap", ctx.state.box_cap)
        if gate and prof in (gate.get("profiles") or []) and isinstance(gate.get(k), int) and cap_now is not None \
                and int(cap_now) < int(gate[k]):
            # 白哲pure BV1e8xg6XEqz 核心结论 7：零件箱 ≥14 才养涂装阿戈尔，≥16 再养涂装佩洛
            return float(gate.get("low_score", 25)), f"文明开化：零件箱 {cap_now} 格 <{gate[k]}，先不养{k} [单源]", \
                cites + ["part_value.concept_notes.box_cap_gate", "白哲pure BV1e8xg6XEqz"]
        co = _cfg(ctx, "shops.secret_merchant.concept_after_overflow")
        if co and prof == str(co.get("profile") or "多边贸易") and floor == int(co.get("floor", 5)) and \
                k in ("涂装阿戈尔", "涂装佩洛"):
            vn = co.get("vars") or {}
            low = float(co.get("low_score", 30))
            cites_co = cites + ["shops.secret_merchant.concept_after_overflow", "awsdf9 BV1nHYc6XEFF"]
            rs, cash_now = O.flag_or_var(ctx, str(vn.get("remaining_shops") or "remaining_shops")), L.cash_of(page, ctx)
            if rs is not None and cash_now is not None and cash_now < int(rs) * int(co.get("per_shop_cash", 340)):
                return low, f"多边五层：现金 {cash_now} 还不够后面 {rs} 个诡意行商的 8/12 锭档（每店约 340），先不养涂装", cites_co
            lg = O.flag_or_var(ctx, str(vn.get("loss_gain_count") or "loss_gain_count_floor"))
            if k == "涂装阿戈尔" and lg is not None and int(lg) < int(co.get("fish_min_loss_gain", 2)):
                return low, f"多边五层：本层失与得只有 {lg} 个，不养涂装阿戈尔", cites_co
            wc = O.flag_or_var(ctx, str(vn.get("wish_count") or "wish_count_floor"))
            aps = O.flag_or_var(ctx, str(vn.get("ap_surplus") or "ap_surplus"))
            if k == "涂装佩洛" and ((wc is not None and int(wc) < int(co.get("dog_min_wish", 2)))
                                   or (aps is not None and int(aps) < 1)):
                return low, "多边五层：得偿所愿少或行动力不富余，不养涂装佩洛", cites_co
        fs = _cfg(ctx, "shops.secret_merchant.fish_stack")
        if fs and L.same_name(k, str(fs.get("item") or "涂装阿戈尔")):
            n_fish, tgt = L.holds(ctx, k), int(fs.get("target_count", 5))
            if n_fish >= tgt:
                return float(fs.get("full_score", 20)), f"{k} 已囤 {n_fish} 条（目标 {tgt}），不再买", \
                    cites + ["shops.secret_merchant.fish_stack", "有精二就能杀攻略组 BV1hAhV6qE6s"]
            if v < float(fs.get("score", 62)) and L.cond_true(ctx, str(fs.get("if") or "False"), page) is True:
                v, why = float(fs.get("score", 62)), f"附近有失与得：{k} 囤到 {tgt} 条再用加工品进（每条 +2 藏，已有 {n_fish}）"
                cites = cites + ["shops.secret_merchant.fish_stack", "有精二就能杀攻略组 BV1hAhV6qE6s"]
        rf = _cfg(ctx, "shops.secret_merchant.iii_raw_eat_fish")
        if rf and L.same_name(k, str(rf.get("item") or "白模鱼")) and \
                L.cond_true(ctx, str(rf.get("if") or "False"), page) is True:
            # 泥萌都是托 BV1jqKi6jEKg / 妹抖鸦 BV1my3k6aExk：结局Ⅲ生吃线白模鱼叠盾
            return float((rf.get("by_floor") or {}).get(str(floor), 60)), \
                f"结局Ⅲ生吃线：{k} 每次移动零件 +3 护盾，是主力叠盾件", \
                cites + ["shops.secret_merchant.iii_raw_eat_fish", "泥萌都是托 BV1jqKi6jEKg"]
        cg = _cfg(ctx, "shops.secret_merchant.civ_ghost_buy")
        if cg and prof == "文明开化" and floor == int(cg.get("floor", 3)) and \
                any(L.same_name(k, x) for x in cg.get("items") or []) and \
                _utopia_ghost_pending(ctx, floor) and L.holds(ctx, k) == 0:
            return float(cg.get("score", 70)), f"文明开化三层理想源是圆石技艺：先在黄店买 {k} 再去打", \
                cites + ["CIV-31", "shops.secret_merchant.civ_ghost_buy"]
        if k == "白模坎诺特":
            wk = _cfg(ctx, "shops.secret_merchant.white_kannote")
            if wk.get("buy_if"):
                best = max([p.value or 0 for p in ctx.state.parts if L.item_category(p.name, ctx) == "natural"] or [0])
                ok = L.cond_true(ctx, str(wk["buy_if"]), page, {"valuation_of_one_natural": best})
                if ok:
                    sc = float(_cfg(ctx, "shops.secret_merchant.white_kannote_wired").get("buy_score", 60))
                    return sc, f"白模坎诺特：卖一个估价 ≥50 的自然物得 2 件珍贵藏（手上最高 {best}）", \
                        cites + ["AU-60", "shops.secret_merchant.white_kannote"]
        if k in ("白模鸟", "涂装黎博利") and ending == "IV":
            iv = _cfg(ctx, "shops.secret_merchant.iv_speed_concept")
            if iv:
                if L.holds(ctx, "白模鸟") + L.holds(ctx, "涂装黎博利") >= 1:
                    return 25.0, "已有一个攻速概念体留给六层熄日", cites + ["endings.IV.white_bird"]
                fv = float((iv.get("by_floor") or {}).get(str(floor), 30))
                return fv, f"结局Ⅳ：{k} 在{floor}层买，留到六层熄日（险路恶敌）用加工品进场；不打紧急", \
                    cites + ["endings.IV.white_bird", "shops.secret_merchant.iv_speed_concept", "维云斯 BV12Txg6BEJU"]
        if k in ("白模鸟", "涂装黎博利") and ending in ("I", "III"):
            if L.holds(ctx, "白模鸟") + L.holds(ctx, "涂装黎博利") >= 1:
                return 25.0, "已有一个攻速概念体留给 boss", cites
            fv = {3: 80.0, 4: 70.0, 5: 86.0}.get(floor, 30.0)
            return fv, f"结局{ending}：{k} 在{floor}层买，留给 boss（五层 boss 前必须有）", cites + ["R-F-23", "R-END-03"]
        if k == "白模狗":
            free = L.box_free_of(ctx)
            if free is not None and free >= 2:
                return 52.0, "白模狗：有空格且后面还有非作战节点", cites
            return 20.0, "白模狗：空格不足 2（或未知）", cites
        return v, why, cites
    if cat == "seed":
        return 0.0, "不买种子", ["R-SH-12"]
    v, why, cites = L.part_value(k, cat, page, ctx)
    return min(v, 30.0), why, cites


WIN_ARENA_CASH_ON = True                # WIN-SH-ARENA (2026-11-15 winners' adoption)
WIN_ARENA_MIN_CASH = 70
WIN_ARENA_SCORE = 70.0
WIN_ARENA_CITES = ["WIN-SH-ARENA", "青云 BV1D9Wb6wEiY 41:03 / 2:13:45", "飘渺 BV1f7WD6KEwu 41:41",
                   "皮丶蛋丶丶 BV1BHWa6DEoq 3:02:50", "青岛萌香 BV1aqWa66EUV 2:24:47", "living小唯 BV1jnWz6vEpu 2:50:41"]


def _win_arena(it: ShopItem, ctx: Ctx, cash: Optional[int]) -> Optional[tuple[float, str, list[str]]]:
    """WIN-SH-ARENA: the winners split on the 16-锭 竞技场贵宾券 and cash in hand explains every case — bought at 70 (living小唯
    F6), 72 (皮丶蛋丶丶 F5), 76 (飘渺 F3, first buy), 79 (青岛萌香 F5), 144 (哲三 F6), 血狼 F5 rich; declined by 青云 at
    69 / 63 / 63 (F3, popup opened and cancelled) and 58 (F5, frame 008036000 still on the shelf); 余余银 bought it at 48 on
    F1 and called that a mistake.  → cash < 70 when it would be bought: skip; ≥ 70: take it before the 65–69 relics.
    The 可疑的集点卡 combo and the 远程战术 F1 guide exception keep their own scores (no winner evidence against them).
    Returns (0, why, cites) to skip, (score, why, cites) to lift, None = no opinion."""
    if not WIN_ARENA_CASH_ON or not L.same_name(it.name, "竞技场贵宾券") or not it.price:
        return None
    if L.holds(ctx, "可疑的集点卡") or "远程战术" in str(ctx.state.squad_name or ""):
        return None
    if cash is None:
        return None
    if cash < WIN_ARENA_MIN_CASH:
        return 0.0, f"竞技场贵宾券：现金{cash}<{WIN_ARENA_MIN_CASH} 不买（WIN-SH-ARENA 青云 58–69 都没买）", WIN_ARENA_CITES
    return WIN_ARENA_SCORE, f"竞技场贵宾券：现金{cash}≥{WIN_ARENA_MIN_CASH} → 先买（WIN-SH-ARENA 6 位赢家）", WIN_ARENA_CITES


def wants(shop: ShopPage, ctx: Ctx, page: Optional[Page] = None) -> list[tuple[ShopItem, float, str, list[str]]]:
    """Buyable shelf items ranked by score: (item, score, why, cites).  Price shown on screen only."""
    page = page or Page(kind=PageKind.SHOP, payload=shop)
    cash = L.cash_of(page, ctx, shop.ingots)
    relics = [it.name for it in shop.items if not it.sell and L.item_category(it.name, ctx) == "relic"]
    rv = L.relic_values(relics, page, ctx, {it.name: it.effect for it in shop.items})
    effect_values = L.relic_evals(relics, page, ctx)
    free = L.box_free_of(ctx)
    floor = L.floor_of(page, ctx) or 1
    # user 2026-11-12 10:55 「为什么零件满了，不卖掉呢」 + 多边 visit_order 「出店前…零件箱留 ≥1 空格」: every shop from
    # floor 2 on keeps ≥1 slot (was: floor-2 黄店 only)
    min_free = int(L.pdget(ctx, "thresholds.box_free_leave_floor2_secret_shop", 1)) if floor >= 2 else 0
    tax = n9_tax(ctx, page, floor)
    rb = _cfg(ctx, "shops.secret_merchant.revisit_backpack")
    revisit = bool(rb) and shop.kind == "secret" and bool(O.flag_or_var(ctx, str(rb.get("var") or ""))) and \
        free is not None and free <= int(rb.get("box_free_max", 2))
    imm = [L.key(x) for x in L.pdget(ctx, "part_value.immediate_items", []) or []]
    out = []
    for it in shop.items:
        if it.sell or it.status != "ok" or it.price is None:
            continue
        if L.forbidden_text_hit(it.name):
            continue                                   # 禁买: the safety layer refuses it anyway (e.g. 血孩子 R-N-20)
        s, why, cites = _score_item(it, shop, page, ctx, cash, rv)
        cat = L.item_category(it.name, ctx)
        try:                                           # user 2026-11-12: 多边攻略 shop_buy / hold (whole-run plan)
            from bfpilot import macroplan as MP
            from bfpilot import policy_events as _pe
            mb = MP.shop_buy_score(ctx, it.name, cat, shop.kind, floor, cash, it.price,
                                   {**_pe.rule_vars(ctx), "floor": floor, "cash": cash,
                                    "natural_value_total": _valuation(ctx)})          # W1
        except Exception:                              # noqa: BLE001
            mb = None
        if mb is not None and L.key(it.name).endswith("新典训") and _dianxun_score(L.key(it.name), ctx)[0] < BUY_MIN_SCORE:
            mb = None                                  # USER-E2-02 典训 boost only for a 典训 whose target is in the team, not E2
        if mb is not None and cat == "ticket" and _ticket_bonus_gated(mb, it, ctx):
            mb = None                                  # BUG-YY-03: MB2-038 only for a ticket that serves the 主C / a gap
        if mb is not None and mb[0] > s and not why.startswith(("要源石", "前瞻性投资")):
            s, why, cites = mb[0], why + "；" + mb[1], cites + mb[2]
        wm = _win_moss_f2(it, shop, ctx, floor, cash)
        if wm is not None and wm[0] > s:
            s, why, cites = wm[0], why + "；" + wm[1], cites + wm[2]
        if s > 0 and (L.same_name(it.name, "重弹簧") or L.same_name(it.name, "小八界")):
            try:
                from bfpilot import policy_events as _pe2
                ap_now = _pe2.rule_vars(ctx).get("ap")
            except Exception:                          # noqa: BLE001
                ap_now = None
            if ap_now == 0:                            # MB2-189: 带不出本层的件, 本层没行动力就白买
                s, why, cites = 0, why + "；本层行动力 0, 重弹簧/小八界带不出本层 (MB2-189)", cites + ["MB2-189"]
        if CIV_INV_SHOP_ON and not why.startswith(("要源石", "前瞻性投资")):
            # 文明开化 DLC1 guides (bfpilot/civ_inventory.py): 迷藏 / 失落之钥, 涂装佩洛, 玉米清店, 配比, 余径大飞
            try:
                ci = CI.shop_adjust(ctx, it, shop, floor, cash, s, cat, clear_cash(ctx)[1])
            except Exception:                          # noqa: BLE001 - a guide rule never breaks a shop decision
                ci = None
            if ci is not None:
                s, why, cites = ci[0], why + "；" + ci[1], list(cites) + list(ci[2])
        if s <= 0:
            continue
        wa = _win_arena(it, ctx, cash)
        if wa is not None:
            if wa[0] <= 0:
                continue
            if wa[0] > s:
                s, why, cites = wa[0], why + "；" + wa[1], cites + wa[2]
        k = L.key(it.name)
        count = getattr(page.hud, "relic_count", None)
        if k == "薄行囊" and it.price > 0:
            from bfpilot import civ_207
            if civ_207.bag_at_last_shop(ctx, floor):
                continue    # 有空格、离店直接打最终首领；这里再扩容已用不上（207藏实录 2:46:40）
        if (floor in (2, 3) and isinstance(count, int) and count < 6 and shop.kind == "secret"
                and k == "白模鸟" and L.holds(ctx, k) and free is not None and free <= 2):
            fm = ctx.state.floors.get(str(floor))
            if not L._soon_plan_hit(ctx, floor, {"battle", "emergency", "boss", "settlement"}, 2, fm):
                continue  # The first bird already covers the boss. A spare must have a planned item-assisted fight.
        if tax is not None and s < tax["boost"] and _tax_target(k, cat, floor, ctx) and \
                (cash is None or it.price <= cash - tax["keep"]):
            s = tax["boost"]
            why += f"；N{ctx.state.difficulty} 过层扣 10%（约 {tax['loss']} 锭）：本层最后一家店把现金换成会涨的"
            cites = cites + ["shops.secret_merchant.n9_tax", "R-SH-05", "#66"]
        if revisit and (cat == "natural" or (cat == "move" and k not in imm)) and s < CRITICAL_SCORE:
            s -= float(rb.get("penalty", 15))
            why += "；本层还会再进这家黄店、背包紧：非急用件先放店里"
            cites = cites + ["shops.secret_merchant.revisit_backpack", "某中二的鸽子 BV13ft264EbS"]
        if cat == "concept":
            # VOD-MG-LP-01 (user 2026-11-14 「Yes, only if used soon」): after every boost (多边攻略买单 / 收藏品数量 / 过层税),
            # a concept part that cannot fire soon is capped below the buy line; a 0 锭 one is still taken (next rule)
            cs = L.concept_soon_gate(it.name, s, page, ctx, "shop")
            if cs is not None:
                s, why, cites = cs[0], why + "；" + cs[1], cites + cs[2]
        effect = effect_values.get(it.name)
        if effect is not None and cat == "relic" and s > 0 and it.price > 0 and not k.startswith("沙盘"):
            if effect.usage and effect.usage not in why:
                why += f"；词条：{effect.usage}"
            if effect.fit == "none" and effect.economy <= 0 and effect.ending <= 0 and ctx.state.squad:
                # The price / count bonus must not fund a combat-only relic without a beneficiary.
                s = min(s, BUY_MIN_SCORE - 1)
                why += "；此阵容不能触发，保留购物资金"
            elif "no_numeric" not in effect.flags and "unknown_name" not in effect.flags and s >= BUY_MIN_SCORE:
                # Count and shelf rules frequently give two relics the same floor.
                # Use the actual marginal return to resolve those ties within the same purchase tier.
                fit = max(-4.0, min(4.0, (effect.combat + effect.economy) / 10))
                if s < CRITICAL_SCORE:
                    s = min(CRITICAL_SCORE - 0.1, max(BUY_MIN_SCORE, s + fit))
                else:
                    s = max(CRITICAL_SCORE, s + fit)
            if "效果评估" not in why:
                why += "；" + effect.why()
            cites = list(cites) + ["relic_eval.shop"]
        if it.price == 0 and s < BUY_MIN_SCORE + 10:       # user 2026-11-12 11:00 「0费的都可以买」
            s, why = BUY_MIN_SCORE + 10, why + "；0 锭：免费的都拿（用户 11-12）"
            cites = cites + ["USER-SH-FREE"]
        # VOD-MJ-ECO-01: a 板藤-pump part (resold before leaving: plank_buy resell trip) may go into a full box — 超载照买
        mj_eco = MJ_ECO01_CITES[0] in cites and why.startswith("板藤涨估价") and free is not None \
            and free - 1 >= -MJ_PLANK_OVERLOAD
        if L.is_part(cat) and free is not None and free - 1 < min_free and not mj_eco:
            s, why = 0.0, why + f"；零件箱只剩 {free} 格（要留 {min_free}）"
            cites = cites + ["R-L-32"]
            continue
        if L.is_part(cat) and s < CRITICAL_SCORE and not mj_eco and L.ph_part_block(ctx, floor, cat, buy=True):
            continue                                   # VOD-PH-BOX-01: 2 free slots / ≤6 naturals on a 12 box
        out.append((it, float(s), why, list(cites)))
    out.sort(key=lambda t: (-t[1], t[0].price or 0))
    bo = _cfg(ctx, "shops.secret_merchant.buy_order_first")
    if bo and shop.kind == "secret" and out and out[0][1] >= BUY_MIN_SCORE:
        # 幻天冥 BV1D9Wb6wEiY：板藤 / 多生苔藓先买，后买的每件都给它们涨价（R-SH-15）—— 两件都买得起时才调序
        firsts = [L.key(x) for x in bo.get("items") or []]
        top = out[0]
        res = _reserve(shop, floor, ctx)[0]
        if L.key(top[0].name) not in firsts:
            for i, w in enumerate(out[1:], 1):
                if L.key(w[0].name) in firsts and w[1] >= BUY_MIN_SCORE and \
                        cash is not None and cash - res >= (w[0].price or 0) + (top[0].price or 0):
                    out.pop(i)
                    out.insert(0, (w[0], w[1], w[2] + "；先买板藤 / 多生苔藓：后买的每件都给它们涨价",
                                   w[3] + ["shops.secret_merchant.buy_order_first", "R-SH-15", "幻天冥 BV1D9Wb6wEiY"]))
                    break
    if CIV_INV_SHOP_ON:
        try:                                           # 文明开化 #20 迷藏 / 失落之钥 after every other rule (civ_inventory)
            out = CI.shelf_post(ctx, out, floor, cash)
        except Exception:                              # noqa: BLE001
            pass
    return corn_first(relics_first(out, shop, ctx, floor, cash), shop, ctx)


WIN_CORN_FIRST_ON = True                # WIN-SH-CORN (2026-11-15 winners' adoption)


def corn_first(out: list, shop: ShopPage, ctx: Ctx) -> list:
    """WIN-SH-CORN (青岛萌香 BV1aqWa66EUV S10p / S11p: 回声玉米 bought before the 2–4-锭 tickets, won): a wanted 回声玉米
    (≤8 锭) goes right before the first wanted cheap ticket — each recruit after it adds +3 to the corn."""
    if not WIN_CORN_FIRST_ON or not out:
        return out
    corn = next((w for w in out if L.same_name(w[0].name, "回声玉米") and (w[0].price or 0) <= 8
                 and w[1] >= BUY_MIN_SCORE), None)
    if corn is None:
        return out
    tix = [i for i, w in enumerate(out) if L.item_category(w[0].name, ctx) == "ticket"
           and 2 <= int(w[0].price or 0) <= 4 and w[1] >= BUY_MIN_SCORE]
    if not tix or out.index(corn) < tix[0]:
        return out
    out = [w for w in out if w is not corn]
    out.insert(tix[0], (corn[0], corn[1], corn[2] + "；先买回声玉米再买便宜的券（每招一人玉米 +3，WIN-SH-CORN 青岛萌香）",
                        list(corn[3]) + ["WIN-SH-CORN"]))
    return out


# VOD-XL2-SHOP-03 (血狼破军 BV1y2xh6aEHY 3:11:40 「打架就不会掉 商店里才会掉东西」): in a 诡意行商 on floors 4–6, rich
# (cash ≥ cash_min 100) or holding 锈蚀的铁锤 (half-price green shops, VOD-YY-SH-01 refreshes) → every collectible worth
# buying first, the tickets after (a squad-gap ticket / one ≥ ticket_keep_score and 新典训 keep their place).  Only
# the buying ORDER changes; which tickets / whom to recruit is unchanged (user 11-13: （手动操作偏好）).
XL2_SHOP03_KEY = "vod_handover.relics_first"
XL2_SHOP03_ON = True                    # module switch (old exact tests patch it off)
XL2_SHOP03_CITES = ["VOD-XL2-SHOP-03", "血狼破军 BV1y2xh6aEHY 3:11:40"]


def relics_first_why(shop: ShopPage, ctx: Ctx, floor: int, cash: Optional[int]) -> Optional[str]:
    cfg = _cfg(ctx, XL2_SHOP03_KEY)
    if not XL2_SHOP03_ON or not cfg or cfg.get("enabled") is False or shop.kind != "strange":
        return None
    if floor not in [int(x) for x in cfg.get("floors") or [4, 5, 6]]:
        return None
    relic = str(cfg.get("relic") or "锈蚀的铁锤")
    if L.holds(ctx, relic):
        return f"有{relic}（本层绿店半价）"
    cmin = int(cfg.get("cash_min", 100))
    if cash is not None and cash >= cmin:
        return f"现金 {cash} ≥{cmin}"
    return None


def relics_first(out: list, shop: ShopPage, ctx: Ctx, floor: int, cash: Optional[int]) -> list:
    why = relics_first_why(shop, ctx, floor, cash)
    if why is None or not out:
        return out
    rel = [w for w in out if L.item_category(w[0].name, ctx) == "relic" and w[1] >= BUY_MIN_SCORE]
    # a squad-gap ticket keeps its place (user 2026-11-10 22:45 「缺奶时在商店买医疗券」, squad_gaps 84 / 82)
    keep = float(_cfg(ctx, XL2_SHOP03_KEY).get("ticket_keep_score", 80))
    tix = [w for w in out if L.item_category(w[0].name, ctx) == "ticket" and w[1] < keep and "阵容缺口" not in w[2]]
    if not rel or not tix:
        return out
    first_ticket = min(out.index(w) for w in tix)
    if not any(out.index(w) > first_ticket for w in rel):
        return out                                         # every collectible already ranks before the tickets
    note = f"；{why}：诡意行商先买满藏品，再买便宜的券（VOD-XL2-SHOP-03 血狼 3:11:40）"
    rel_ids = {id(w) for w in rel}
    tix_ids = {id(w) for w in tix}
    head = [w for w in out[:first_ticket]]
    tail = [w for w in out[first_ticket:] if id(w) not in tix_ids]
    moved = [(w[0], w[1], w[2] + note, w[3] + XL2_SHOP03_CITES) if id(w) in rel_ids else w for w in tail]
    return head + moved + tix


def _name_only_interest(name: str, shop: ShopPage, page: Page, ctx: Ctx) -> float:
    """Score of a next-row item whose price is not visible yet (to decide whether to scroll)."""
    it = ShopItem(name=name, price=0)
    cat = L.item_category(name, ctx)
    rv = L.relic_values([name], page, ctx) if cat == "relic" else {}
    s, _, _ = _score_item(it, shop, page, ctx, L.cash_of(page, ctx, shop.ingots), rv)
    if cat == "concept" and s > 0:                     # VOD-MG-LP-01: no scrolling for a concept that cannot fire soon
        cs = L.concept_soon_gate(name, s, page, ctx, "shop")
        if cs is not None:
            s = cs[0]
    return s


# ==========================================================================================================
# selling
# ==========================================================================================================
def _valuation(ctx: Ctx) -> int:
    v = L.var(ctx, "valuation")
    if v is not None:
        return int(v)
    return sum(p.value or 0 for p in ctx.state.parts if L.item_category(p.name, ctx) == "natural")


def _short_natural_sell(k: str, it: ShopItem, floor: int, ctx: Ctx) -> str:
    """R-SH-28 (C01-115): 短期自然物（雾滚草 / 血蕈 / 浪花）涨到二三十锭就卖（手册01§4.7 表、06§10.2）——
    floors ≤ max_floor (五、六层已有分批 / 清仓规则)；踏足遍历的雾滚草是核心自然物，不卖。'' = rule silent."""
    cfg = L.pdget(ctx, "thresholds.short_natural_sell", None)
    if not isinstance(cfg, dict):
        return ""
    names = [L.key(x) for x in cfg.get("names") or []]
    if k not in names or it.price is None:
        return ""
    if floor > int(cfg.get("max_floor", 4) or 4):
        return ""
    squad = ctx.state.squad_name or ""
    if any(s and s in squad for s in cfg.get("except_squads") or []):
        return ""
    if floor == 3 and cfg.get("keep_on_floor3_with") and L.holds(ctx, cfg["keep_on_floor3_with"]):
        return ""            # 悲伤的红: every part is +8% for the floor-3 boss → 「零件别急着卖」 (手册04§4.3)
    at = int(cfg.get("at", 20) or 20)
    if it.price < at:
        return ""
    return f"{k} 卖价 {it.price} ≥{at}：短期自然物到二三十锭就卖（R-SH-28）"


# cross-area BB-2.1 (battle_briefing chunk 2, 05§0.1; knowledge integration 2026-11-11): from floor 4 on, a high-pressure
# map still ahead on this floor (黑流地脉 dog maps, 送别仪式, 贫瘠行军) → sell 恋心草 first (each one adds 1 to every leak).
LEAKY_STAGES = ("送别仪式", "贫瘠行军")
UTOPIA_DOG_STAGES = ("暴力押运", "未来见闻", "命运共享", "同域共存", "不解之缘", "安魂节起义", "选边站", "长刀寒夜")


def leaky_map_ahead(ctx, floor) -> bool:
    if not floor or floor < 4:
        return False
    st = ctx.state
    fm = (st.floors or {}).get(str(floor))
    if fm is None:
        return False
    dog = any(k.startswith("utopia_") and "黑流地脉" in k and v for k, v in (st.flags or {}).items())
    for nm in fm.nodes.values():
        if nm.visited or nm.detail is None or not nm.detail.name:
            continue
        name = nm.detail.name
        if any(s in name for s in LEAKY_STAGES) or (dog and any(s in name for s in UTOPIA_DOG_STAGES)):
            return True
    return False

# VOD-HX-EC-01 / EC-02 / BUG-HX-02 (幻术杯 青岛萌香 BV1aqWa66EUV, 多边贸易予愿): seedlings bought for 4–12 锭 (恋心草 8,
# 霜晶树 12, 多生苔藓 12, 回声玉米 4–8) grow and are sold once ripe (实测 恋心草 8→70→112, 霜晶树 12→50, 苔藓 12→36,
# 玉米 8→37…175); the corn: sell the highest, keep 1–2 low ones growing on cheap tickets (解说 2:08:55 / 2:51:06).
# Rebuying seedlings stays with the existing buy ranking (natural_rank_by_floor + multitrade_lovegrass), no new buy rule.
NATURAL_TRADE_KEY = "shops.multitrade_natural_trade"


def _natural_trade_cfg(ctx: Ctx, floor: int) -> dict:
    cfg = _cfg(ctx, NATURAL_TRADE_KEY)
    if not cfg or cfg.get("enabled") is False:
        return {}
    if L.squad_profile(ctx) != str(cfg.get("profile") or "多边贸易"):
        return {}
    if int(floor) not in {int(x) for x in (cfg.get("floors") or [3, 4, 5])}:
        return {}
    return cfg


def _ripe_min(cfg: dict, row: dict) -> int:
    """Spec VOD-HX-EC-01 「卖价 ≥30 锭或 ≥ 买价×4」 → the lower of the two lines."""
    lo = int(row.get("ripe_min", cfg.get("ripe_min", 30)) or 30)
    buy, mult = row.get("buy"), cfg.get("ripe_mult")
    if isinstance(buy, (int, float)) and isinstance(mult, (int, float)) and buy > 0 and mult > 0:
        lo = min(lo, int(buy * mult))
    return lo


def _win_life_off() -> bool:
    """WIN-LIFE-01 (policy_events.WIN_LIFE_OFF_ON): the life-only sell rules (R-SH-11 「生命 ≤7 卖恋心草 / 霜晶树」,
    MR4-LOVE-02 「生命≤10 卖恋心草」) are off — user 2026-11-15 「以他们为准，不要在意生命值」."""
    from bfpilot import policy_events as _pe
    return bool(_pe.WIN_LIFE_OFF_ON)


WIN_FROST_RIPE_ON = True                # WIN-SH-FROST (2026-11-15 winners' adoption): 霜晶树 ripe line 40
WIN_FROST_RIPE_MIN = 40
WIN_LG_HOLD_ON = True                   # WIN-SH-LGHOLD: floors ≤4, the 恋心草 farm holds → no ripe sale of 恋心草
WIN_LG_F5_FARM_ON = True                # WIN-SH-LGF5: 多边 farm holds → R-END-02's floor-5 恋心草 sale yields (皮丶蛋丶丶 #30)


def ripe_natural_sales(shop: ShopPage, ctx: Ctx, floor: int, visit: Optional[dict] = None
                       ) -> list[tuple[float, ShopItem, str, list[str]]]:
    """多边贸易 sell-page picks for ripe naturals (data shops.multitrade_natural_trade): per kind in cfg.items the
    highest-priced one when its price ≥ ripe line (30), one per kind per visit (max_per_kind_per_visit), never below
    keep_min of that kind (回声玉米 keep 1).  Higher price first.  [] when the profile / floor does not apply."""
    cfg = _natural_trade_cfg(ctx, floor)
    if not cfg:
        return []
    rows = {L.key(k): (v if isinstance(v, dict) else {}) for k, v in (cfg.get("items") or {}).items()}
    sold = [L.key(x) for x in (visit or {}).get("sold") or []]
    per_visit = int(cfg.get("max_per_kind_per_visit", 1) or 1)
    out: list[tuple[float, ShopItem, str, list[str]]] = []
    for k, row in rows.items():
        on_page = [it for it in shop.items if it.sell and it.status == "ok" and L.key(it.name) == k]
        cands = [it for it in on_page if it.price is not None]
        if not cands or sold.count(k) >= per_visit:
            continue
        held = max(len(on_page), L.holds(ctx, k))
        keep = int(row.get("keep_min", 0) or 0)
        if held - 1 < keep:
            continue
        best = max(cands, key=lambda i: i.price)
        line = _ripe_min(cfg, row)
        if WIN_FROST_RIPE_ON and k == L.key("霜晶树"):
            # WIN-SH-FROST (摩根 BV1onWD6PE9e S2 kept it at 30 → sold 42; 青岛萌香 sold 50): ripe at 40; a shop that
            # needs the cash for a planned buy still sells it through the funding picks (shop_funding / sell_planning)
            line = max(line, WIN_FROST_RIPE_MIN)
        if best.price < line:
            continue
        if WIN_LG_HOLD_ON and k == L.key("恋心草") and int(floor) <= 4 and lovegrass_farm(ctx, floor):
            continue          # WIN-SH-LGHOLD (VOD-YY-ECO-01 余余银 BV1npW16tEU5 S01 / S06): the farm keeps growing it
        rid = str(row.get("id") or cfg.get("id") or "VOD-HX-EC-01")
        why = (f"多边贸易：{k} 卖价 {best.price} ≥{line} 锭（买时 {row.get('buy', '?')} 锭），成熟了就卖、换新幼苗"
               + (f"；卖最高的那根，留 {held - 1} 根继续叠券" if keep else "") + f"（{rid} 幻术杯 青岛萌香）")
        cites = [rid, "VOD-HX-EC-01", "BUG-HX-02", NATURAL_TRADE_KEY, "R-SH-11"] + list(row.get("cites") or cfg.get("cites") or [])
        out.append((21.0 - min(int(best.price), 999) / 1000.0, best, why, list(dict.fromkeys(cites))))
    return out


def ripe_natural_held(ctx: Ctx, floor: int) -> bool:
    """_should_check_sell helper: a 多边 inventory that may hold a ripe natural (value ≥ ripe line or unknown) with more
    than keep_min of its kind → look at the sell tab (the probe there only knows names, not prices)."""
    cfg = _natural_trade_cfg(ctx, floor)
    if not cfg:
        return False
    for k, row in (cfg.get("items") or {}).items():
        row = row if isinstance(row, dict) else {}
        mine = [p for p in ctx.state.parts if L.same_name(p.name, k)]
        if len(mine) - 1 < int(row.get("keep_min", 0) or 0):
            continue
        line = _ripe_min(cfg, row)
        if any(p.value is None or p.value >= line for p in mine):
            return True
    return False


PH_BOX_SELL_PRI = 17                    # VOD-PH-BOX-01 sales: after the safety sells (13 / 14), before the plain ones


def ph_box_sells(shop: ShopPage, ctx: Ctx, floor: int, picks: list) -> list[tuple[float, ShopItem, str, list[str]]]:
    """VOD-PH-BOX-01: before a chain of fights (熄日余径 / 黑潭 / 洞) sell the lowest-value naturals (part_value, then the
    cheapest) until 2 slots are free and — not 多边 — at most 6 naturals stay on a 12 box.  Sales already picked count.
    Only naturals: move parts / concepts / seeds keep the old sell rules; never-discard parts are never sold here."""
    n_free, n_nat, why = L.ph_box_sell_n(ctx, floor)
    if n_free <= 0 and n_nat <= 0:
        return []
    have = {id(t[1]) for t in picks}
    picked_nat = sum(1 for t in picks if L.item_category(t[1].name, ctx) == "natural")
    n = max(n_free - len(picks), n_nat - picked_nat, 0)
    if n <= 0:
        return []
    cands = []
    for it in shop.items:
        if not it.sell or it.status != "ok" or id(it) in have or L.item_category(it.name, ctx) != "natural" \
                or L.never_discard(it.name, ctx):
            continue
        v = L.part_value(it.name, "natural", None, ctx)[0]
        cands.append((v, it.price if it.price is not None else 0, it))
    cands.sort(key=lambda t: (t[0], t[1]))
    return [(PH_BOX_SELL_PRI, it, f"{why} → 先卖估值最低的自然物 {it.name}（{v:.0f} 分, +{p} 锭；VOD-PH-BOX-01）",
             ["R-SH-11"] + list(L.PH_BOX_CITES)) for v, p, it in cands[:n]]


def sell_list(shop: ShopPage, ctx: Ctx, page: Optional[Page] = None, visit: Optional[dict] = None
              ) -> list[tuple[ShopItem, str, list[str]]]:
    """Own items to sell now, in order: (item, why, cites).  R-SH-11 / R-SH-25 / multi-trade R-SH-10①."""
    page = page or Page(kind=PageKind.SHOP, payload=shop)
    floor = L.floor_of(page, ctx) or 1
    ending = L.ending_of(ctx)
    life = L.life_of(ctx)
    sold_n = len((visit or {}).get("sold") or [])
    val = _valuation(ctx)
    tight = [L.key(x) for x in L.pdget(ctx, "sell_order_when_tight", []) or []]
    prof = L.squad_profile(ctx)
    # 多边贸易 五层 (MB-26): 黄店至少进 2 次 —— 第一次让板藤 / 多生苔藓在买东西时再涨一轮，第二次再提现
    mb_f5_first = prof == "多边贸易" and floor == 5 and shop.kind == "secret" and node_visits(ctx, floor) <= 1
    mb_f5_cash_out = prof == "多边贸易" and floor == 5 and shop.kind == "secret" and node_visits(ctx, floor) >= 2
    picks: list[tuple[float, ShopItem, str, list[str]]] = []
    batch_used = False
    flags = ctx.state.flags or {}
    if shop.kind == "secret" and floor in (2, 3) and not any(L.ph_box_sell_n(ctx, floor)[:2]):
        free = L.box_free_of(ctx)
        spare = int(L.pdget(ctx, "thresholds.box_free_leave_floor2_secret_shop", 1))
        moss = [it for it in shop.items if it.sell and it.status == "ok"
                and L.same_name(it.name, "枯苔藓球") and it.price is not None and it.price > 0]
        if free is not None and free <= spare and len(moss) >= 2:
            # Keep one for exchanges. Recheck the live box after each confirmed sale.
            item = max(moss, key=lambda it: it.price)
            picks.append((7, item, "黄店腾格：卖多余的枯苔藓球，留一格买货和一格出店",
                          ["R-L-32", "R-SH-11"]))
    # 白模坎诺特 (AU-60, 伯爵): refresh first, then sell ONE natural ≥50 so every held 白模坎诺特 triggers together
    wkw = _cfg(ctx, "shops.secret_merchant.white_kannote_wired")
    kann = bool(wkw) and shop.kind == "secret" and L.holds(ctx, "白模坎诺特") > 0 and not (visit or {}).get("kannote_sold")
    kmin = int(wkw.get("sell_min_value", 50)) if wkw else 50
    kkeep = [L.key(x) for x in wkw.get("keep_until_floor6") or []] if wkw else []
    kann_pick = None
    if kann and (visit or {}).get("refresh_done"):
        cands = [it for it in shop.items if it.sell and it.status == "ok" and it.price is not None
                 and it.price >= kmin and L.item_category(it.name, ctx) == "natural"
                 and (floor >= 6 or L.key(it.name) not in kkeep)]
        kfb = ""
        if not cands and floor < 6 and kkeep and _kannote_keeper_fallback(ctx, shop, floor):
            # VOD-MZ-SH-01 (绵阳怪兽 BV1i8Wa6LE4k 1:45:27 卖板藤 80 触发 +2 藏): only 板藤 / 玉米 are ≥50 and this is the
            # floor's last 黄店 → sell ONE (the cheapest) of them so the 4 锭 白模坎诺特 does not ride to the next floor unfired
            cands = [it for it in shop.items if it.sell and it.status == "ok" and it.price is not None
                     and it.price >= kmin and L.item_category(it.name, ctx) == "natural"]
            kfb = "；只有板藤 / 玉米 ≥50、本层最后一家黄店 → 卖最便宜的一株触发（VOD-MZ-SH-01）"
        if cands:
            kann_pick = min(cands, key=lambda i: i.price)
            picks.append((5, kann_pick, f"持白模坎诺特：刷新已用完，卖 {kann_pick.name}（{kann_pick.price} ≥{kmin}）"
                                        f"让所有白模坎诺特一起触发（各 2 件珍贵藏）" + kfb,
                          ["AU-60", "R-SH-11", "shops.secret_merchant.white_kannote"]
                          + (["VOD-MZ-SH-01", KANNOTE_FB_KEY] if kfb else [])))
    plank = [L.key(x) for x in (visit or {}).get("plank_bought") or []]
    sold_keys = [L.key(x) for x in (visit or {}).get("sold") or []]
    # shops.sell_planning (awsdf9 BV1nHYc6XEFF P3 技巧 6)：缺多少钱先算好，一次决定卖哪几件（最小溢出 → 最小长线损失）
    fund_pick: list[ShopItem] = []
    spl = _cfg(ctx, "shops.sell_planning")
    cash_now = L.cash_of(page, ctx, shop.ingots)
    target = (visit or {}).get("fund_cash")
    pbt = O.flag_or_var(ctx, "planned_buy_total")
    if target is None and pbt is not None:
        try:
            target = int(pbt)
        except (TypeError, ValueError):
            target = None
    if (visit or {}).get("fund_mode") == "user" and target is not None and cash_now is not None \
            and int(target) > cash_now:
        # user 2026-11-11 17:20 (R-SH-32): sell only the parts planned on the buy tab, re-covered on real prices
        need = int(target) - cash_now
        fund_pick = plan_funding_sale([it for it in shop.items if it.sell], need, floor, ctx,
                                      corn_ok=bool(visit.get("fund_corn_ok")), allowed=visit.get("fund_names") or [])
        for it in fund_pick:
            picks.append((6, it, f"凑钱买 {visit.get('fund_for')}（还差 {need} 锭）：卖和移动无关 / 本层用不上的零件——"
                                 f"{'、'.join(f'{x.name}+{x.price}' for x in fund_pick)}（用户 2026-11-11 17:20）",
                          ["R-SH-32", "user 2026-11-11 17:20", "shops.shop_funding", "R-SH-11"]))
    elif spl and target is not None and cash_now is not None and int(target) > cash_now:
        need = int(target) - cash_now
        fund_pick = plan_sell_subset(_fund_sellable(shop.items, floor, ctx), need, floor, ctx)
        for it in fund_pick:
            picks.append((6, it, f"凑钱（还差 {need} 锭）：一次算好卖哪几件——"
                                 f"{'、'.join(f'{x.name}{x.price}' for x in fund_pick)}（溢出最少、长线损失最小）",
                          ["shops.sell_planning", "awsdf9 BV1nHYc6XEFF", "R-SH-11"]))
    corn_hold = shop.kind == "strange" and bool((visit or {}).get("corn_wait")) and not (visit or {}).get("refresh_done")
    pf = _cfg(ctx, "shops.secret_merchant.multitrade_plank_feed")
    mf = _cfg(ctx, "shops.secret_merchant.multitrade_f5_sell")
    ripe = ripe_natural_sales(shop, ctx, floor, visit)            # VOD-HX-EC-01 / EC-02 (BUG-HX-02)
    hold_moss = moss_pump_hold(ctx, visit, cash_now, shop)        # VOD-MZ-EC-01: 先买零件涨苔藓，最后批量卖
    moss_k = L.key("多生苔藓")
    rk_sells = risk_growth_sells(shop, ctx, floor)               # VOD-TN-RISK-01: 三层 boss 前卖成长自然物
    rk_ids = {id(t[1]): t for t in rk_sells}
    pd_ids = {id(t[1]): t for t in presell_picks(shop, ctx, floor, cash_now)}   # VOD-PD-SH-01: 大绿店前卖空自然物
    farm = lovegrass_farm(ctx, floor)                            # VOD-PD-ECO-01: 恋心草农场（R-SH-11 让路）
    leak_sell = lovegrass_leak_sell(ctx, floor)
    # VOD-NA-LIFE-01 (one leak kills → sell every 恋心草) / VOD-NA-LP-02 (sell the plants over the F3+ hold cap; the
    # dearest first = the most cash now, every plant grows the same)
    na_n, na_why, na_cites = L.na_lovegrass_sell_n(ctx, floor)
    na_ids: set = set()
    if na_n > 0:
        lg = [it for it in shop.items if it.sell and it.status == "ok" and L.key(it.name) == L.key("恋心草")]
        lg.sort(key=lambda i: -(i.price or 0))
        na_ids = {id(it) for it in lg[:na_n]}
    for it in shop.items:
        if not it.sell or it.status != "ok" or it is kann_pick or any(it is f for f in fund_pick):
            continue
        k = L.key(it.name)
        cat = L.item_category(it.name, ctx)
        if k in plank and plank.count(k) > sold_keys.count(k):
            picks.append((8, it, f"{k} 是为板藤 / 苔藓涨估价买的，卖回（估价已加上）",
                          ["06§10.2", "shops.secret_merchant.plank_buy"]))
            continue
        if id(it) in rk_ids:
            picks.append(rk_ids[id(it)])
            continue
        if hold_moss and k == moss_k:
            continue                                        # VOD-MZ-EC-01: 苔藓先留着涨价（最后一趟再卖）
        if id(it) in pd_ids:
            picks.append(pd_ids[id(it)])
            continue
        if cat in ("move", "concept", "seed", "passive"):
            continue                                        # 卖 1 锭 / 永不丢的件：不卖
        c11 = ["R-SH-11"]
        if k == "笼控器":
            cage_floors = (1, 2, 3) if prof == "文明开化" else (2, 3)      # CIV-72: 一二层拿了卖 16
            cf = L.pdget(ctx, "shops.secret_merchant.sell.cage_floors", None)
            if isinstance(cf, dict) and isinstance(cf.get(prof, cf.get("default")), list):
                # 数据化（裁定 #69 默认 二三层；文明开化 一至三层）；重生之冰「一层就卖」/ 有精二「不卖」见 C-SH-24
                cage_floors = tuple(int(x) for x in cf.get(prof, cf.get("default")))
            if floor in cage_floors and it.price is not None and it.price >= 16:
                picks.append((10, it, f"笼控器在{floor}层这家店可卖 {it.price} 锭", c11 + ["shops.secret_merchant.sell"]
                              + (["CIV-72"] if prof == "文明开化" else [])))
            continue
        if mb_f5_first and k in ("板藤", "多生苔藓"):
            continue
        if mb_f5_cash_out and k in ("板藤", "多生苔藓"):
            picks.append((35, it, f"多边贸易五层第 {node_visits(ctx, floor)} 次进黄店：{k} 增值完，提现", c11 + ["MB-26"]))
            continue
        if k == "恋家果":
            picks.append((11, it, "恋家果尽早卖", c11))
            continue
        if k == "霜晶树" and flags.get("frost_tree_temp") and floor >= 3:
            picks.append((16, it, "二层为多打仗临时买的霜晶树：仗打完了，回黄店卖掉",
                          c11 + ["shops.secret_merchant.floor2_targets.no_buy_exceptions", "重生之冰 BV1Z3b16YEjB"]))
            continue
        if k == "无缘果" and shop.kind == "strange":
            picks.append((12, it, "无缘果在绿店卖 = 免费刷新", ["R-SH-25"]))
            continue
        if k == "霜晶树" and ((life is not None and life <= 7 and not _win_life_off())
                             or ctx.state.flags.get("unstable_battles")):
            picks.append((13, it, "生命少 / 作战不稳：卖霜晶树", c11))
            continue
        if k == "霜晶树" and (O.flag_or_var(ctx, "next_node_settlement") or (
                O.flag_or_var(ctx, "next_node_narrow_duel") and not O.flag_or_var(ctx, "duel_sure"))):
            picks.append((13, it, "下一个节点是居民据点 / 没把握的狭路搏杀：霜晶树会碎，先卖",
                          c11 + ["AU-62", "06§2.1", "shops.secret_merchant.sell.conditional"]))
            continue
        if id(it) in na_ids:
            picks.append((14, it, na_why, c11 + na_cites))
            continue
        if k == "恋心草" and ((floor >= 5 and not (WIN_LG_F5_FARM_ON and farm and floor < 6))
                             or ctx.state.flags.get("leaky_map_ahead") or leaky_map_ahead(ctx, floor)):
            # WIN-SH-LGF5 (皮丶蛋丶丶 BV1BHWa6DEoq #30: kept farming 恋心草 into F6): floor 5 yields while the farm holds
            picks.append((14, it, "要打结局 / 会漏怪的图前卖恋心草", c11 + ["R-END-02", "R-SH-14"]))
            continue
        if k == "恋心草" and leak_sell:
            picks.append((14, it, f"{leak_sell}：恋心草让每只漏怪多扣 1 目标生命，下一家店就卖（VOD-PD-ECO-01）",
                          c11 + PD_FARM_CITES))
            continue
        if k == "恋心草" and ((life is not None and life <= 7 and not farm and not _win_life_off())
                             or ctx.state.flags.get("unstable_battles")):
            # VOD-PD-ECO-01: the life part of R-SH-11 (an author rule) yields while the 恋心草 farm holds
            picks.append((14, it, "生命 ≤7 / 作战不稳：卖恋心草（每株让漏怪多扣 1）",
                          c11 + ["shops.secret_merchant.sell.conditional", "w咸瑜 BV11onB6gEh3"]))
            continue
        if k == "光彩松露" and ctx.state.difficulty is not None and ctx.state.difficulty < 9:
            picks.append((15, it, "光彩松露不涨价，下一家店就卖", c11 + ["shops.secret_merchant.sell.conditional",
                                                                  "金乌 blackflow.md §5.2"]))
            continue
        if kann and not (visit or {}).get("refresh_done") and cat == "natural" and it.price is not None \
                and it.price >= kmin:
            continue                                        # 白模坎诺特：先用完刷新再卖 ≥50 的自然物
        short = _short_natural_sell(k, it, floor, ctx)
        if short:
            picks.append((45, it, short, c11 + ["R-SH-28", "thresholds.short_natural_sell"]))
            continue
        if k == "板藤" and it.price is not None and it.price > 0:
            from bfpilot import plank_appraisal
            harvest = plank_appraisal.sale_reason(ctx, shop, floor, visit)
            if harvest:
                picks.append((22, it, harvest + f"，本店实价 {it.price} 锭", [plank_appraisal.CITE]))
                continue
        if MJ_PLANK_SELL_ON and k == "板藤" and shop.kind == "strange" and floor in MJ_PLANK_SELL_FLOORS \
                and it.price is not None and int(it.price) >= MJ_PLANK_SELL_MIN \
                and ("多边贸易" in str(ctx.state.squad_name or "") or prof == "多边贸易"):
            # VOD-MJ-ECO-01 (丶明久 57:06 四层诡意行商卖板藤 200 `003427000`, 1:46:09 五层余径岛 168 `006369000`): the pumped
            # 板藤 is the money of this shop's collectibles (藏 26→41 / 86→109)
            picks.append((22, it, f"板藤泵到 {it.price} 锭（≥{MJ_PLANK_SELL_MIN}）：在诡意行商卖掉换藏品"
                                  f"（VOD-MJ-ECO-01，丶明久 四层卖 200 / 五层卖 168）", c11 + list(MJ_ECO01_CITES)))
            continue
        if cat != "natural" or k in ("板藤",) and floor < 6:
            continue
        if k == "回声玉米" and corn_hold:
            continue                                        # 先买券招募让玉米叠层，玉米最后一趟再卖（C-SH-32）
        if k == "回声玉米" and pf and prof == str(pf.get("profile") or "多边贸易") and shop.kind == "secret" and \
                floor >= int(pf.get("from_floor", 4)) and L.holds(ctx, "板藤") >= int(pf.get("min_planks", 2)) \
                and floor < 6:
            # 暴力澄闪 BV1iy8o6eEKa：多边持 ≥2 株板藤 → 卖玉米喂板藤（买全卖全）
            picks.append((20, it, f"多边贸易持 {L.holds(ctx, '板藤')} 株板藤：先卖玉米换现金喂板藤（每买一件 +4）",
                          c11 + ["shops.secret_merchant.multitrade_plank_feed", "暴力澄闪 BV1iy8o6eEKa"]))
            continue
        if any(it is r[1] for r in ripe):
            picks.append(next(r for r in ripe if r[1] is it))   # VOD-HX-EC-01 / EC-02 / BUG-HX-02 (幻术杯 多边)
            continue
        if floor >= 6:
            pri = 90 if k == "回声玉米" else 30 + (tight.index(k) if k in tight else 0)
            if k in sell_last_keys(ctx) and k != "回声玉米":
                pri = 85                             # VOD-XL2-PV-01: 板藤 after every other natural (玉米 still last)
            picks.append((pri, it, "六层卖完自然物（玉米最后）", c11))
            continue
        if k == "回声玉米":
            continue
        if mf and prof == str(mf.get("profile") or "多边贸易") and floor == int(mf.get("floor", 5)) and \
                shop.kind == "secret" and k not in [L.key(x) for x in mf.get("keep") or []] \
                and not (WIN_LG_F5_FARM_ON and farm and k == "恋心草"):     # WIN-SH-LGF5: the farm keeps growing
            # awsdf9 BV1nHYc6XEFF P3 技巧 14：多边五层除玉米外的自然物过了增值期，进树洞商店前卖
            picks.append((40 + (tight.index(k) if k in tight else 9), it,
                          "多边五层：除玉米外的自然物过了增值期，进树洞商店前卖",
                          c11 + ["shops.secret_merchant.multitrade_f5_sell", "awsdf9 BV1nHYc6XEFF"]))
            continue
        if floor == 5 and val > int(L.pdget(ctx, "thresholds.valuation_sell_part_on_floor5", 300)):
            picks.append((40 + (tight.index(k) if k in tight else 9), it, f"五层估价 {val}>300，卖一部分（留玉米）",
                          c11 + ["R-SH-22"]))
            continue
        if floor == 4 and sold_n == 0 and not batch_used and k in tight:
            picks.append((50 + tight.index(k), it, "四层开始分批卖自然物（每次进店一件）[推断]", c11))
            batch_used = True
            continue
        if floor == 3 and shop.kind == "strange" and val > int(
                L.pdget(ctx, "thresholds.naturals_sell_to_green_on_floor3_if_total_gt", 60)):
            picks.append((60, it, f"三层自然物总价 {val}>60，可在绿店兑现", c11 + ["R-SH-01"]))
            continue
    picks.sort(key=lambda t: t[0])
    vg = _cfg(ctx, "shops.secret_merchant.vip_valuation_guard")
    if vg and L.holds(ctx, str(vg.get("relic") or "树海贵宾套餐")):
        # 树海贵宾套餐: +3% 生命上限 / 5 估价（最多 150%）→ 卖自然物不让估价低于 250（安全卖出 13/14 除外）
        lo, run, kept = int(vg.get("min_valuation", 250)), val, []
        for pri, it, why, cites in picks:
            if pri not in (13, 14) and L.item_category(it.name, ctx) == "natural" and it.price is not None:
                if run - it.price < lo:
                    continue
                run -= it.price
            kept.append((pri, it, why, cites))
        picks = kept
    try:                                           # user 2026-11-12: 多边攻略 shop_sell rules
        from bfpilot import macroplan as MP
        from bfpilot import policy_events as _pe
        have = {id(it) for _, it, _, _ in picks}
        per_rule: dict = {}
        for it in shop.items:
            if not it.sell or it.status != "ok" or id(it) in have:
                continue
            if hold_moss and L.key(it.name) == moss_k:
                continue                               # VOD-MZ-EC-01 before MB2-135 (没板藤先卖苔藓)
            w = MP.shop_sell_wanted(ctx, it.name, L.item_category(it.name, ctx), shop.kind, floor,
                                    {**_pe.rule_vars(ctx), "floor": floor,
                                     "natural_value_total": _valuation(ctx)})          # W1
            if w is not None:
                rid = w[2][-1] if w[2] else ""
                if L.key(it.name) == L.key("恋心草") and (((farm or _win_life_off()) and rid in farm_macro_skips(ctx))
                                                          or (WIN_LG_F5_FARM_ON and farm and floor == 5
                                                              and rid == "MB2-162")):
                    # WIN-SH-LGF5: MB2-162 「打熄日前卖恋心草」 waits for floor 6 while the farm holds (皮丶蛋丶丶 #30)
                    continue                           # VOD-PD-ECO-01: 「生命≤10 卖恋心草」(MR4-LOVE-02) yields too
                cap = MP.rule_max(ctx, rid)
                if cap is not None and per_rule.get(rid, 0) >= cap:
                    continue                           # e.g. MB-X-F4-RICH sells ONE of two 板藤
                per_rule[rid] = per_rule.get(rid, 0) + 1
                picks.append((w[0], it, w[1], w[2]))
        picks.sort(key=lambda t: t[0])
    except Exception:                              # noqa: BLE001 - a macro rule never breaks the shop
        pass
    picks += ph_box_sells(shop, ctx, floor, picks)  # VOD-PH-BOX-01: room before a chain of fights
    picks.sort(key=lambda t: t[0])
    out = [(it, why, cites) for _, it, why, cites in picks]
    if L.is_multitrade(ctx):                       # CC-MB-02: fill this node's 3 sales (+8) when it can complete
        extra, _ = _sell3_fodder(shop, ctx, floor, visit, [it for it, _, _ in out])
        out += extra
    # run 22 F4 (user 「你的收藏品太少了…看看自己问题出在哪里」): 种荚 was bought as a collectible (6 锭) and sold back as
    # 3-件 filler (+3) in the same visit → never sell what this visit bought
    # (filler bought on purpose for the 3-件 +8 — visit.fodder_bought / plank_bought — may still be resold: CC-MB-02)
    resell_ok = {L.key(b) for k in ("fodder_bought", "plank_bought") for b in (visit or {}).get(k) or []}
    bought_now = {L.key(b) for b in (visit or {}).get("bought") or []} - resell_ok
    if bought_now:
        out = [t for t in out if L.key(t[0].name) not in bought_now]
    if any(L.key(t[1].name) == L.key("回声玉米") for t in rk_sells):
        return out                                 # VOD-TN-RISK-01: the risky boss outranks the one-corn keep
    return corn_keep_filter(out, shop, ctx, floor)


# VOD-QY-ECO-01 (幻术杯 青云 BV1D9Wb6wEiY 1:34:18 五层黄店卖一根 49, 2:34:09 六层最后一家绿店卖一根 124; 54 次招募) + R-SH-11
# 「玉米最后卖」 + 余余银 VOD-YY-ECO-01: ONE 回声玉米 stays in the box until the run's last shop — every sell path (ripe
# sales keep_min 1 already, 板藤喂料 / 凑钱 / 宏观卖单 / 六层清自然物) leaves one; the run's last floor (no_wasted_nodes
# final_floor.by_ending, else 6) sells it at the shop that has no other shop after it in the committed floor plan.
CORN_KEEP_KEY = "vod_qy.corn_keep_last"
CORN_KEEP_ON = True                     # module switch (old exact tests patch it off)


def _corn_keep_cfg(ctx: Ctx) -> dict:
    if not CORN_KEEP_ON:
        return {}
    c = _cfg(ctx, CORN_KEEP_KEY)
    return c if c and c.get("enabled") is not False else {}


def run_last_floor(ctx: Ctx) -> int:
    """The run's last floor: no_wasted_nodes.final_floor.by_ending[ending] (结局Ⅰ → 5), else vod_qy.corn_keep_last
    .default_last_floor (6)."""
    cfg = _corn_keep_cfg(ctx)
    by = L.pdget(ctx, "no_wasted_nodes.final_floor.by_ending", {}) or {}
    v = by.get(L.ending_of(ctx)) if isinstance(by, dict) else None
    try:
        return int(v) if v is not None else int(cfg.get("default_last_floor", 6) or 6)
    except (TypeError, ValueError):
        return 6


def _shop_ahead(ctx: Ctx, shop: Optional[ShopPage], floor: int) -> Optional[bool]:
    """Any 诡意行商 / 秘境行商 after this one in the committed floor plan (flags.plan_ahead); None = no plan."""
    pa = plan_ahead(ctx, floor)
    if pa is None:
        return None
    here = _current_shop_cell(ctx, floor)
    shops = [s for s in pa.get("shops") or [] if isinstance(s, dict)]
    if here is None and shops and shop is not None and _kind_of(str(shops[0].get("kind") or "")) == shop.kind:
        shops = shops[1:]
    return any(_kind_of(str(s.get("kind") or "")) in ("strange", "secret") for s in shops
               if here is None or list(s.get("cell") or []) != here)


def corn_keep_n(ctx: Ctx, floor: Optional[int], shop: Optional[ShopPage] = None) -> tuple[int, str]:
    """(how many 回声玉米 must stay, why).  1 before the run's last floor, and on it while another shop follows in the
    committed plan; 0 at the run's last shop (or with no plan on the last floor — the old 六层卖完 rule)."""
    cfg = _corn_keep_cfg(ctx)
    if not cfg or floor is None:
        return 0, ""
    profs = cfg.get("profiles")
    if isinstance(profs, list) and profs and L.squad_profile(ctx) not in profs:
        return 0, ""
    keep = int(cfg.get("keep", 1) or 0)
    last = run_last_floor(ctx)
    if int(floor) < last:
        return keep, f"留 {keep} 根回声玉米到本局最后一家店（第{last}层；VOD-QY-ECO-01 青云 六层卖 124）"
    if shop is not None and _shop_ahead(ctx, shop, int(floor)) is True:
        return keep, f"本层规划后面还有商店：留 {keep} 根回声玉米到最后一家店卖（VOD-QY-ECO-01）"
    return 0, ""


def corn_keep_filter(out: list, shop: ShopPage, ctx: Ctx, floor: Optional[int]) -> list:
    """Drop 回声玉米 sales that would leave fewer than corn_keep_n in the box (VOD-QY-ECO-01)."""
    keep, _why = corn_keep_n(ctx, floor, shop)
    if keep <= 0:
        return out
    corn = L.key("回声玉米")
    held = max(sum(1 for it in shop.items if it.sell and it.status == "ok" and L.key(it.name) == corn),
               L.holds(ctx, "回声玉米"))
    allow = max(0, held - keep)
    res, n = [], 0
    for t in out:
        if L.key(t[0].name) == corn:
            if n >= allow:
                continue
            n += 1
        res.append(t)
    return res


# ==========================================================================================================
# decide_shop
# ==========================================================================================================
def decide_shop(page: Page, ctx: Ctx, *, compare_training: bool = False, focus_xy=None, save_cash=False) -> Decision:
    # bank_mode (bfpilot.bank): guide → the 金乌 deposit hook as before; reserve → BK.shop_hook; off → neither
    plan = _decide_shop(page, ctx, compare_training=compare_training, focus_xy=focus_xy, save_cash=save_cash)
    if hasattr(ctx,"agent_menu"):
        return plan
    plan = _jinwu_deposit_instead_of_leave(plan, page, ctx)
    return L.final_check(_no_leave_wait(BK.shop_hook(plan, page, ctx), ctx), page, ctx)


SHOP_NO_LEAVE_WAITS = 2              # BUG-MG-03: looks again before the 「无离开按钮」 stop
SHOP_NO_LEAVE_RETRY = True           # module switch (old exact tests patch it off)
NO_LEAVE_FLAG = "shop_no_leave_waits"


def _no_leave_wait(d: Decision, ctx: Ctx) -> Decision:
    """BUG-MG-03 (摩根和外公 BV1onWD6PE9e S1 3:09 / S5 1:20:54): the first frame of a 诡意行商 (the investment panel sliding
    over it, or a 小八界 landing) has no readable 离开 → the pilot stopped on 「无离开按钮」.  Wait and look again (bounded:
    SHOP_NO_LEAVE_WAITS, data vod_mg.shop_no_leave_waits) before that stop; any other decision resets the count."""
    n = int((ctx.state.flags or {}).get(NO_LEAVE_FLAG, 0) or 0)
    if not SHOP_NO_LEAVE_RETRY:
        return d
    if d.kind == DecisionKind.STOP and d.reason == "无离开按钮":
        cap = L.pdget(ctx, "vod_mg.shop_no_leave_waits", SHOP_NO_LEAVE_WAITS)
        cap = int(cap) if isinstance(cap, int) and not isinstance(cap, bool) else SHOP_NO_LEAVE_WAITS
        if n < cap:
            a = Action(kind=ActKind.WAIT, label="等待 2s", script="ready 2", safety=Safety.OK)
            return Decision(kind=DecisionKind.WAIT, action=a,
                            reason=f"商店页还读不到“离开”(进店第一帧常被投资面板 / 落店动画盖住)：等一下再看({n + 1}/{cap}, BUG-MG-03)",
                            cites=list(d.cites) + ["BUG-MG-03"], memo={f"flags.{NO_LEAVE_FLAG}": n + 1})
        d.memo = {**(d.memo or {}), f"flags.{NO_LEAVE_FLAG}": 0}
        d.question = (d.question or "") + f"（已经等了 {n} 次再看，还是没有“离开”）"
        return d
    if n:
        d.memo = {**(d.memo or {}), f"flags.{NO_LEAVE_FLAG}": 0}
    return d


def _jinwu_deposit_instead_of_leave(d: Decision, page: Page, ctx: Ctx) -> Decision:
    """user 2026-11-11 20:00 金乌 wins (C-SH-09): 金乌 CIV-61 「六层存 30 锭」.  When the shop is done (the decision is
    to LEAVE) on the rule's floor and the cash covers the amount, open the bank (the page's 余额N@x,y entry) first.
    Deposit only: the investment pages never withdraw (decide_investment).  bank_mode 'guide' only."""
    if not BK.guide_mode(ctx):
        return d
    a = d.action
    if d.kind != DecisionKind.ACT or a is None or a.kind != ActKind.LEAVE:
        return d
    shop = page.payload
    if not isinstance(shop, ShopPage) or shop.investment_xy is None:
        return d
    why = JW.deposit_due(ctx.pd, ctx.state, page)
    if not why:
        return d
    inv = JW.investment_rule(ctx.pd) or {}
    ds = dict(JW.deposit_state(ctx.state, inv))
    if ds.get("opened", 0) >= 2:                        # opened twice without finishing → the user does it
        return d
    ds.setdefault("base", shop.investment_balance)
    ds["opened"] = int(ds.get("opened", 0)) + 1
    xa = L.mk_action(ActKind.INVEST_DEPOSIT, f"金乌CIV-61 {inv.get('floor')}层存{inv.get('amount')}锭: 打开银行",
                     shop.investment_xy, "ready 5", target="存款(银行)", rule="JW-INV-01")
    return L.act(xa, why + "（离店前）", ["JW-INV-01", "C-SH-09", JW.CITE],
                 memo={f"flags.{JW.deposit_flag(inv)}": ds}, expect=Expect(kinds=[PageKind.INVESTMENT]))


def _with(d: Decision, memo: dict, clear: bool) -> Decision:
    d.memo.update(memo)
    if clear and d.pending is None:
        d.clear_pending = True
    return d


STORAGE_SELL_EXEMPT = ("超载", "零件箱满", "装不下", "第 3 件", "第3件", "三件")


def storage_affected(ctx: Ctx, floor: Optional[int]) -> str:
    """v10 UT-16 / UT-26: this shop is inside an uncleared 储藏室 实托邦's range (unknown range → assumed affected
    while the kind is active).  Returns the shop cell key ('c,r', '?' when unknown) or '' when not affected."""
    if floor is None:
        return ""
    fl = ctx.state.flags or {}
    if fl.get(f"utopia_type_f{floor}") != "储藏室" or fl.get(f"utopia_cleared_f{floor}"):
        return ""
    fm = (ctx.state.floors or {}).get(str(floor))
    h = SM.here(ctx.state)
    pc = (tuple(h["cell"]) if h is not None and h.get("cell") is not None else
          (getattr(fm, "player_cell", None) if fm is not None else None))   # live 2026-11-27: the shop's own cell
    key = T.cell_key(tuple(pc)).replace(",", "_") if pc is not None else "?"
    rng = fl.get(f"utopia_range_f{floor}")
    if not rng:
        return key
    if pc is not None and T.cell_key(tuple(pc)) in {str(x) for x in rng}:
        return key
    return ""


F1_CAP_COUNT_PENDING = True     # test switch: XH-004 floor-1 spend cap counts this call's confirmed buy


def _decide_shop(page: Page, ctx: Ctx, *, compare_training: bool = False, focus_xy=None, save_cash=False) -> Decision:
    shop: ShopPage = page.payload                       # type: ignore[assignment]
    if shop is None:
        return L.stop("商店页没有解析出内容", "payload 缺失", ["H-07"])
    if shop.kind not in ("strange", "secret"):
        return L.stop(f"不认识的商店：{shop.name}（{shop.keeper}）。要怎么处理？", "店型未知", ["H-07"])
    floor = L.floor_of(page, ctx) or 1
    cash = L.cash_of(page, ctx, shop.ingots)
    visit = _visit(ctx, shop, floor)
    clear = False
    multi = L.is_multitrade(ctx)
    node = node_key(ctx, shop, floor)
    extra: dict[str, Any] = {}                          # memos added to every decision of this call
    if shop.kind == "secret":
        extra[f"flags.visited_secret_merchant_f{floor}"] = True      # MB-07 first-黄店 reserve (policy_ops.hire)
    storage_hit = storage_affected(ctx, floor)
    if storage_hit:
        # v10 UT-26 (blackflow.md §4.4): slots lost in an affected shop stay lost even after the 理想源 is cleared
        extra[f"flags.shop_storage_hit_{storage_hit}_f{floor}"] = True

    def W(d: Decision, memo: dict) -> Decision:
        return _with(d, {**extra, **memo}, clear)

    # ---- pending flows (buy / sell / plant / abort) --------------------------------------------------------
    p = ctx.state.pending
    if p is not None and p.kind == "shop_abort" and p.data.get("no_effect"):
        # 「0 名可以生效」 → 算了 (LRG #23 / #29⑨): nothing was bought; the item now scores 0 → continue with the next
        # one (2026-11-13, run 25 F1 step 0039 stopped here).  The cash must not have moved.
        before = p.data.get("ingots_before")
        if before is not None and cash is not None and int(cash) != int(before):
            return L.stop(f"{p.data.get('name')} 弹窗点了算了，源石锭却从 {before} 变成 {cash}。请检查。",
                          "算了之后源石锭变化", ["H-07", "R-SH-03"], clear_pending=True)
        extra["flags.no_effect_" + L.key(str(p.data.get("name") or ""))] = True
        clear = True
    elif p is not None and p.kind == "shop_abort":
        return L.stop(f"商店操作中止：{p.data.get('why', '弹窗不符')}。请确认商店状态后告诉我怎么继续。",
                      "上一个购买 / 出售弹窗和计划不符，已点了算了", ["H-07", "R-SH-03"], clear_pending=True)
    if p is not None and p.kind in ("buy", "sell"):
        if p.data.get("stage") != "confirmed":
            return L.stop(f"点了 {p.data.get('name')} 但没看到确认弹窗，现在又回到了商店页。请确认是否已买 / 卖。",
                          "购买 / 出售流程没走完", ["H-07"], clear_pending=True)
        before, amt = p.data.get("ingots_before"), p.data.get("price")
        delta = -amt if p.kind == "buy" else amt
        bonus_seen = False
        screen_cash = getattr(getattr(page, "hud", None), "ingots", None)
        if screen_cash is None:
            screen_cash = getattr(shop, "ingots", None)
        if CASH_RECHECK_ON and screen_cash is None and before is not None and amt is not None:
            # run 29 F3 (2026-11-14, 白模鸟): the top bar showed no 锭 at all after the buy → cash_of fell back to the
            # stored count (unchanged by definition) → 「应为 1」 STOP although 白模鸟 was 售罄.  Nothing on screen
            # to compare: take the confirmed trade's arithmetic (the next frame with a count re-syncs the state)
            cash = before + delta
            extra["ingots"] = cash
        if before is not None and amt is not None and cash is not None and cash != before + delta:
            # 多边贸易: the node's 3rd sale pays +8 on top of the price (shop_recycle_reward, CC-MB-02)
            if (p.kind == "sell" and not ctx.state.squad_name and screen_cash == before + delta + SELL3_BONUS
                    and visit.get("key") == node and len(visit.get("sold") or []) == 2
                    and len({t["id"] for t in visit.get("trades") or [] if t.get("op") == "sell" and t.get("id")}) == 2):
                multi = True
                extra["squad_name"] = "多边贸易分队"
                extra["flags.squad_identity_evidence"] = f"{node} 同店第三笔确认出售额外到账 {SELL3_BONUS} 锭"
            if p.kind == "sell" and multi and cash == before + delta + SELL3_BONUS:
                bonus_seen = True
            elif CASH_RECHECK_ON and int(cash) == int(before) and not p.data.get("cash_rechecked"):
                # run 29 F3 (2026-11-14, twice: 迷藏 19 → 「应为 7」, 枯苔藓球 5 → 「应为 7」): the frame right after the
                # confirm still showed the old count (the buy had gone through: 迷藏 售罄).  Look once more first.
                a = Action(kind=ActKind.WAIT, label="等待 2s", script="ready 2", safety=Safety.OK)
                return Decision(kind=DecisionKind.WAIT, action=a,
                                reason=f"{'买' if p.kind == 'buy' else '卖'} {p.data.get('name')} 后源石锭还显示 {cash}"
                                       "（顶栏常慢一帧）：等一下再看一次", cites=["H-07", "run29-F3"],
                                pending=Pending(p.kind, p.target, {**p.data, "cash_rechecked": True}, ttl=3))
            else:
                return L.stop(f"{'买' if p.kind == 'buy' else '卖'} {p.data.get('name')} 后源石锭是 {cash}，"
                              f"应为 {before + delta}。请检查。", "源石锭变化不符", ["H-07"], clear_pending=True)
        visit["bought" if p.kind == "buy" else "sold"].append(str(p.data.get("name")))
        tname = str(p.data.get("name") or "")
        trade = {"id": str(p.data.get("trade_id") or f"{node}|{p.kind}|{tname}|{before}"), "op": p.kind, "name": tname,
                 "category": L.item_category(tname, ctx), "price": amt, "shop": node,
                 "verified": "cash" if screen_cash is not None else "arith"}
        if "trades" in visit:
            visit["trades"] = list(visit.get("trades") or []) + [{"id": trade["id"], "op": p.kind, "name": tname}]
        extra["inv_trade"] = trade                      # state -> inventory.apply_trade (live 2026-11-27)
        if L.same_name(str(p.data.get("name") or ""), "生逝") and not getattr(ctx,"llm_active",False):
            # Price the next action using the trade just confirmed on this frame.
            ctx = dataclasses.replace(ctx, state=dataclasses.replace(
                ctx.state, flags={**ctx.state.flags, "shop_visit": visit}))
        if p.kind == "sell" and visit.get("sell_seen"):
            visit["sold_since_seen"] = list(visit.get("sold_since_seen") or []) + [str(p.data.get("name"))]
        if p.kind == "sell" and p.data.get("kannote"):
            visit["kannote_sold"] = True
        if p.kind == "buy" and p.data.get("plank"):
            visit["plank_bought"].append(str(p.data.get("name")))
        bcat = L.item_category(str(p.data.get("name") or ""), ctx) if p.kind == "buy" else ""
        if bcat == "dianxun":
            # 本局已买的典训种类（dianxun_targeting_wired 第 7 / 8 种、dianxun_slot.push）
            extra["flags.dianxun_bought"] = list((ctx.state.flags or {}).get("dianxun_bought") or []) + \
                [str(p.data.get("name"))]
        if bcat == "seed":
            visit["seeds_done"] = False                 # 自然物型店买的种子当场种（R-SH-12 种子越早种越好）
        if p.kind == "buy" and visit.get("fund_for") and L.same_name(str(p.data.get("name") or ""), visit["fund_for"]):
            visit["fund_cash"] = None                   # 凑钱的目标已买到，售卖页不再为它卖东西
        if p.kind == "buy" and p.data.get("frost_temp"):
            extra["flags.frost_tree_temp"] = True        # 二层霜晶树例外：打完仗回黄店卖
        if p.kind == "buy" and p.data.get("promote_for") and ZS_SH01_ON:
            # VOD-ZS-SH-01: the ticket was bought to promote this formal 6★ → policy_ops.score_promotion takes his (进阶)
            extra[f"flags.{ZS_SH01_FLAG}"] = {"op": str(p.data["promote_for"]), "floor": floor,
                                               "ticket": str(p.data.get("name") or "")}
        if p.kind == "sell" and L.same_name(str(p.data.get("name") or ""), "霜晶树") and \
                (ctx.state.flags or {}).get("frost_tree_temp"):
            extra["flags.frost_tree_temp"] = False
        if p.kind == "sell" and L.same_name(str(p.data.get("name") or ""), "笼控器"):
            extra[f"flags.sold_cage_f{floor}"] = True     # 一层竞技场贵宾券例外（floor1_vip_exception）
        if p.kind == "sell" and multi:
            nodes = dict((ctx.state.flags or {}).get("sell3_nodes") or {})
            nodes[node] = max(int(nodes.get(node, 0) or 0) + 1, 3 if bonus_seen else 0)
            extra["flags.sell3_nodes"] = nodes
        if p.kind == "buy" and p.data.get("fodder"):
            visit["fodder_bought"].append(str(p.data.get("name")))
            visit["filler"] = None
        if p.kind == "buy" and p.data.get("capped") and amt:
            extra["counters.strange_spent_f1"] = int(amt)                  # increment (CC-11 spend cap)
        clear = True
    elif p is not None and p.kind == "plant":
        clear = True
        if p.data.get("pressed") == "确认培育" and p.data.get("count_before"):
            # the planting went through (the shop page came back after 确认培育): the seeds left the box
            extra["inv_plant"] = {"id": f"{node}|plant|{p.data.get('plant_step') or p.created_step}",
                                  "count": int(p.data.get("count_before") or 0)}
    from . import agent_actions
    if agent_actions.active(ctx):
        return agent_actions.register(ctx, agent_actions.shop_choices(page,ctx,visit,extra,clear,multi,node))
    # ---- sell tab --------------------------------------------------------------------------------------------
    if shop.tab == "sell":
        visit["sell_checked"] = True
        # user 2026-11-11 17:20 (R-SH-32): remember the sell prices so the buy tab can plan a sell-to-buy trip
        visit["sell_seen"] = [[it.name, it.price] for it in shop.items if it.sell and it.status == "ok"
                              and it.price is not None]
        visit["sold_since_seen"] = []
        if visit.get("fodder_bought"):
            visit["fodder_resold"] = True
        lst = sell_list(shop, ctx, page, visit)
        if moss_pump_hold(ctx, visit, cash, shop) and any(it.sell and L.same_name(it.name, "多生苔藓") for it in shop.items):
            visit["moss_held"] = True                   # VOD-MZ-EC-01: sold on the last sell-tab trip (5b)
        if storage_hit and lst and L.pdget(ctx, "utopia.storage_sell_block", True) is not False:
            # v10 UT-16 (blackflow.md §4.4 / L626 「储藏室实托邦下别卖」): sell prices −10/30/50% in an affected shop
            lst = [x for x in lst if any(w in x[1] for w in STORAGE_SELL_EXEMPT)]
        if lst:
            it, why, cites = lst[0]
            a = L.find_action(page, ActKind.SELL, name=it.name, xy=it.xy)
            if a is None:
                a = L.mk_action(ActKind.SELL, f"卖 {it.name} +{it.price}锭", it.xy, "wait 确认出售 3",
                                target=it.name, guards=[L.guard_text(it.name)], meta={"gain": it.price})
            data = {"name": it.name, "price": it.price, "ingots_before": cash, "stage": "tapped"}
            if multi:
                data["sell3_before"] = sell3_count(ctx, node)
            if "白模坎诺特" in why:
                data["kannote"] = True
            pend = Pending(kind="sell", target=it.name, ttl=2, data=data)
            alts = [Alternative(i2.name, None, "下一件再卖") for i2, _, _ in lst[1:4]]
            return W(L.act(a, f"卖 {it.name}: {why}", cites, alternatives=alts, pending=pend,
                           expect=Expect(kinds=[PageKind.SHOP_CONFIRM])),
                     {"flags.shop_visit": visit})
        if (shop.kind == "secret" and floor in (2, 3) and not visit.get("cage_sell_scrolled")
                and any(L.same_name(n, "笼控器") for n in shop.next_row or [])
                and not any(L.same_name(it.name, "笼控器") and it.price is not None for it in shop.items)):
            return W(L.act(L.scroll(page, "shop_rows_up", "上滑核对笼控器卖价"),
                           "笼控器在下一行，先核对卖价再按本店的出售规则决定",
                           ["R-SH-11", "学集裁判09 7:39"]), {"flags.shop_visit": dict(visit, cage_sell_scrolled=True)})
        tab = _tab_action(page, shop, "buy")
        nwait = int(visit.get("buytab_wait") or 0)
        if tab is None and BUYTAB_WAIT_ON and nwait < BUYTAB_WAIT_MAX:
            # run 29 F3 (2026-11-14, twice): the frame right after 确认出售 had no 页签; the next one listed
            # 购买页签@1153,134.  run 30 F3: one wait was not enough (the tab came a frame later still).  The fixed-spot
            # fallback below is refused by safety (H-08) → look again (up to BUYTAB_WAIT_MAX) first.
            a = Action(kind=ActKind.WAIT, label="等待 2s", script="ready 2", safety=Safety.OK)
            return W(Decision(kind=DecisionKind.WAIT, action=a,
                              reason=f"售卖页这一帧没读到购买页签（卖完后常慢一帧）：等一下再看({nwait + 1}/{BUYTAB_WAIT_MAX})",
                              cites=["R-SH-10", "run29-F3"]),
                     {"flags.shop_visit": {**visit, "buytab_wait": nwait + 1}})
        if tab is None and not visit.get("buytab_fb"):
            # LIVE_RUN_GAPS #89 (run 24 F3 + F4 step 0498): right after 确认出售 ark's 按钮 segment had no 页签 at all;
            # the buy tab was at 1159,135 / 1152,134 every time → tap the fixed spot once per visit, then stop as before
            a = L.mk_action(ActKind.SHOP_TAB, "购买页签(固定位置)", BUY_TAB_DEFAULT, "ready 5", target="购买页签",
                            guards=[])
            return W(L.act(a, "售卖页没有要卖的东西；ark 没给购买页签坐标 → 点固定位置的购买页签一次 (LRG#89)",
                           ["R-SH-10", "LIVE_RUN_GAPS#89"]), {"flags.shop_visit": {**visit, "buytab_fb": True}})
        if tab is None:
            return L.stop("售卖页没什么要卖的，但找不到购买页签", "无购买页签", ["H-07"])
        return W(L.act(tab, "售卖页没有要卖的东西，回购买页", ["R-SH-10", "R-SH-11"]), {"flags.shop_visit": visit})
    # ---- buy tab: 0) 文明开化 二～四层 诡意行商：战力不缺就直接离开 (CC-11 / CIV-70) -------------------------
    norwell_only = False
    if shop.kind == "strange":
        skip = _strange_skip_reason(floor, ctx)
        if (skip and O.norwell_training_status(ctx) == "ready"
                and any(not it.sell and it.status == "ok" and L.key(it.name) == O.MEDICAL_TRAINING
                        and it.price is not None and cash is not None and 0 <= it.price <= cash
                        for it in shop.items)):
            norwell_only = True
            skip = None
        if skip is not None:
            a = _leave_action(page, shop)
            if a is None:
                return L.stop(f"{skip}，但找不到“离开”", "无离开按钮", ["H-07", "CIV-70"])
            return W(L.act(a, skip + "，直接离开", ["CIV-70", "CC-11", "shops.strange_merchant.visit_by_floor"]),
                     {"flags.shop_visit": None})
    if multi and visit.get("filler") is None and not sell3_done_here(ctx, shop, floor):
        f = _filler_candidate(shop, ctx, cash)
        visit["filler"] = f.name if f is not None else None
    if shop.kind == "strange" and "corn_wait" not in visit and \
            _cfg(ctx, "shops.strange_merchant.corn_sell_after_recruit") and L.holds(ctx, "回声玉米"):
        # 流流vov / 有精二 / R-SH-24：有要买的招募券时，玉米放在本店所有招募之后再卖（C-SH-32）
        visit["corn_wait"] = any(not i.sell and i.status == "ok" and L.item_category(i.name, ctx) == "ticket"
                                 and _ticket_score(i.name, ctx)[0] >= BUY_MIN_SCORE for i in shop.items)
    # ---- buy tab: 1) sell first ------------------------------------------------------------------------------
    if not visit["sell_checked"] and shop.sell_tab_xy is not None and _should_check_sell(shop, page, ctx, visit):
        tab = _tab_action(page, shop, "sell")
        if tab is not None:
            visit["sell_checked"] = True
            return W(L.act(tab, "进店先看售卖页（要卖的先卖）", ["R-SH-10", "R-SH-11"]), {"flags.shop_visit": visit})
    # 1b) 多边贸易: the 2-锭 part bought to complete the 3 sales goes straight back to the sell tab
    if multi and visit.get("fodder_bought") and not visit.get("fodder_resold") and shop.sell_tab_xy is not None \
            and not sell3_done_here(ctx, shop, floor):
        tab = _tab_action(page, shop, "sell")
        if tab is not None:
            visit["fodder_resold"] = True
            return W(L.act(tab, f"刚买的 {visit['fodder_bought'][-1]} 当场卖掉，凑满本节点 3 件 +{SELL3_BONUS} 锭",
                           ["MB-07", "R-SH-10"]), {"flags.shop_visit": visit})
    # ---- 2) seeds ---------------------------------------------------------------------------------------------
    if shop.seed_xy is not None and not visit["seeds_done"]:
        n_seeds = sum(1 for nm in _held_now(ctx, visit) if "种子" in nm)
        if n_seeds > 0 or (not ctx.state.parts and not visit.get("revisit")):
            keep = _keep_one_seed(page, ctx)
            if not (keep and n_seeds == 1):
                a = L.find_action(page, ActKind.PLANT, contains="开始培育") or L.mk_action(
                    ActKind.PLANT, "开始培育", shop.seed_xy, "ready 3", target="开始培育")
                visit["seeds_done"] = True
                why = "种子越早种越好（68.5% 零件 / 31.5% 襁褓）"
                if keep:
                    why += "；留 1 颗备呼吸的红苔"
                return W(L.act(a, why, ["R-SH-10", "R-SH-12", "C-08"],
                               pending=Pending(kind="plant", data={"keep_one": keep}, ttl=8),
                               expect=Expect(kinds=[PageKind.SEED_PLANT])),
                         {"flags.shop_visit": visit})
            visit["seeds_done"] = True
    reserve, rwhy = _reserve(shop, floor, ctx)
    # ---- 2b) 多边贸易: one sale short of 3 at this node → buy a ≤2 锭 part to sell at once (MB-07) -------------
    if multi and shop.sell_tab_xy is not None and not sell3_done_here(ctx, shop, floor):
        fd = _filler_buy(shop, page, ctx, cash, floor, visit)
        if fd is not None:
            return W(fd, {"flags.shop_visit": visit})
    # ---- 2c) 六层最后一家诡意行商：卖完 → 存款(金乌 CIV-61) → 抢店交给用户 (VOD-YY-END-01) ----------------------
    fr = _final_rob(shop, page, ctx, floor, cash, visit)
    if fr is not None:
        return W(fr, {"flags.shop_visit": visit})
    # ---- 3) buy -----------------------------------------------------------------------------------------------
    ranked = [w for w in wants(shop, ctx, page) if L.key(w[0].name) not in {L.key(b) for b in visit["bought"]}]
    if norwell_only:
        ranked = [w for w in ranked if O.NORWELL_TRAINING_CITE in w[3]]
    if shop.kind == "secret" and not visit.get("legs_seen"):
        shelf = [it.name for it in shop.items if not it.sell] + list(shop.next_row or [])
        visit["legs_seen"] = any(L.item_category(n, ctx) == "move" and L.key(n) not in _FULLMAP for n in shelf)
    hard = _reserve_hard(floor, ctx)
    cap = L.pdget(ctx, "shops.strange_merchant.floor1_spend_max", None) if (
        shop.kind == "strange" and floor <= 1) else None
    spent = int((ctx.state.counters or {}).get("strange_spent_f1", 0) or 0)
    if F1_CAP_COUNT_PENDING:
        # XH-004 off-by-one (user 2026-11-14 「Yes, fix it」): the buy confirmed earlier in THIS call is only an
        # increment memo (extra), not yet in state.counters — count it, or the floor-1 cap lags one purchase
        spent += int(extra.get("counters.strange_spent_f1", 0) or 0)
    exempt = L.profile_must_buy(ctx)
    alts: list[Alternative] = []
    relic_return_costs = {}
    nxt = _next_shop_reserve(ctx, shop, floor)          # user 2026-11-11 17:20 (R-SH-33): money for the next shop
    ess = float((_funding_cfg(ctx).get("next_shop_reserve") or {}).get("essential_score", 60))
    legs, kinds = _shop_departure(ctx, floor) if shop.kind == "secret" else ([], {})
    next_visit = next((kinds.get(tuple(l["cell"])) for l in legs if l.get("purpose") in ("visit", "exit")), None)
    rk_on, rk_why, rk_cfg = boss_risk_shop(ctx, floor)
    _fs = final_shop_spend(shop, ctx, floor, page) if PM_EC01_ON else None
    fs_keep = int(_fs["keep"]) if _fs else 0
    if rk_on and shop.kind == "secret" and nxt is not None and _strange_ahead(ctx, shop, floor):
        # VOD-TN-RISK-01 (特南辛罗 BV1f7WD6KEWG 29:48–30:19 三层黄店把钱花在移动件上, 绿店没钱): only critical buys here
        ess = max(ess, float(rk_cfg.get("secret_essential_score", CRITICAL_SCORE)))
        nxt = (nxt[0], f"{nxt[1]}；{rk_why}：黄店的钱留给绿店")
    # GREEN-BUDGET-1204: boss gap → fills first on the necessary reserve only; every unbought wanted item is classified
    gap = shop.kind == "strange" and boss_gap(ctx)
    gap_only = gap and gap_only_shop(shop, floor, ctx)
    fills: dict[str, tuple[str, str, str]] = {}
    combat: set = set()
    if gap:
        ranked, fills, combat = gap_order(ranked + gap_shelf_tickets(shop, page, ctx, cash, ranked, visit), ctx, page)
    nres, nrwhy = necessary_reserve(shop, floor, ctx, fs_keep)
    blocked: dict[str, dict] = {}

    def _block(it_: ShopItem, kind_: str, res_: int = 0) -> None:
        blocked.setdefault(L.key(it_.name), {"name": it_.name, "price": it_.price, "kind": kind_,
                                             "need": (it_.price or 0) + int(res_ or 0)})

    if focus_xy is not None:
        # Keep the entire shelf and all price, reserve, bank, and confirmation checks.
        ranked = sorted(ranked, key=lambda row: row[0].xy != focus_xy)
    for it, score, why, cites in ([] if save_cash else ranked):
        gf = fills.get(L.key(it.name))
        if gap and gf is None and not visit["rows_scrolled"] and score >= BUY_MIN_SCORE:
            nr_fill = gap_next_row(shop, ctx)
            if nr_fill:
                # the next row may hold the 典训 / ticket that closes the gap: see its price before spending elsewhere
                visit["rows_scrolled"] = True
                return W(L.act(L.scroll(page, "shop_rows_up", "上滑看能补精二主C的货"),
                               f"缺三层 Boss 要的精二主C，下一行有 {'、'.join(nr_fill)}：先看价格再决定花钱",
                               ["R-SH-10", "R-SH-21"] + GAP_CITES), {"flags.shop_visit": visit})
        if (gap_only and gf is None and score >= BUY_MIN_SCORE and O.NORWELL_TRAINING_CITE not in cites
                and it.name not in combat and L.key(it.name) not in exempt):
            # 本层本来不进诡意行商（CIV-70）：只为三层 Boss 补战力 → 别的货不买
            alts.append(Alternative(f"{it.name} {it.price}锭", score,
                                    "本层本不进诡意行商，只为三层 Boss 补战力（精二主C / 有战斗效果的藏品）"))
            continue
        if next_visit == T.NodeKind.WONDERLAND.value and it.price and BUY_MIN_SCORE <= score < ess and \
                L.item_category(it.name, ctx) in ("natural", "seed", "concept") and L.key(it.name) not in exempt:
            alts.append(Alternative(f"{it.name} {it.price}锭", score, "下一站树洞，黄店把钱留给上供加工品和行动力（C01-56）"))
            _block(it, "plan")
            continue
        if score < BUY_MIN_SCORE:
            alts.append(Alternative(f"{it.name} {it.price}锭", score, why or "分数不够"))
            continue
        res = (hard or 0) if score >= CRITICAL_SCORE else reserve
        mx = _macro_reserve_exempt(it, shop, ctx, floor, res)        # 2026-11-14: 新典训 / 绿店藏品 not blocked by
        if mx is not None:                                           # the macro floor-exit cash target
            res = mx
        if floor == 1 and shop.kind == "strange" and L.squad_profile(ctx) == "文明开化" and L.key(it.name) == "悲伤的红":
            res = prayer_reserve(ctx, floor) or 0
            why += "；文明开化一层优先拿悲伤的红，保留本结局所需现金"
            cites = [*cites, "凉笙 BV1zVse6ZE4Z 20:15", "学集裁判09 16:55"]
        tn = _f1_dianxun_over_prayer(it, shop, ctx, floor, res)      # VOD-TN-OP-01: F1 典训 before 谒日之祈
        if tn is not None:
            res = tn[0]
        relic_count = getattr(page.hud, "relic_count", None)
        target = L.pdget(ctx, f"vod_economy.collect_checkpoints.targets.{floor}", None)
        behind = (L.is_multitrade(ctx) and isinstance(relic_count, int)
                  and isinstance(target, (int, float)) and relic_count < target)
        cheap_move = it.name in ("标准引擎", "小八界") and it.price <= 4
        # One purchase produces three moss. Keep room for all three and the departure slot.
        grow_moss = (floor == 4 and it.name == "多生苔藓" and it.price <= WIN_MOSS_NEW_MAX_PRICE
                     and not L.holds(ctx, "板藤") and (L.box_free_of(ctx) or 0) >= 4
                     and next_visit != T.NodeKind.ENCOUNTER.value)
        if (behind and floor in (4, 5) and shop.kind == "secret" and (cheap_move or grow_moss)
                and it.price > 0 and not L.holds(ctx, it.name)
                and not any(L.same_name(n, it.name) for n in visit["bought"])):
            base, _ = _reserve_base(shop, floor, ctx)
            protected = max(base, hard or 0, nxt[0] if nxt else 0)
            if res > protected:
                res = protected
                purpose = "培育多生苔藓" if grow_moss else "补缺少的移动件"
                why += f"；藏品进度 {relic_count}/{target}，{purpose}，保留后续已知开销 {protected} 锭"
        if (floor == 1 and shop.kind == "strange" and relic_count in (0, 1)
                and 0 < res <= 20 and L.item_category(it.name, ctx) == "relic"
                and it.price is not None and 0 < it.price <= 8 and score >= 60 and L.holds(ctx, "笼控器")):
            # Use only this known F2 sale. Count neither future drops nor withdrawals towards the cash reserve.
            protected = prayer_reserve(ctx, floor) or 0
            remaining = cash - it.price if cash is not None else -1
            net = remaining * 9 // 10 if ctx.state.difficulty is None or ctx.state.difficulty >= 9 else remaining
            if remaining >= protected and net + 16 >= res:
                res = protected
                why += "；当前至多一藏，一层买有效藏品，携带的笼控器到二层黄店可卖16锭"
                cites = [*cites, "用户12月3日低藏复盘", "学集裁判09 7:39"]
        if PM_EC01_KEY in cites and fs_keep and fs_keep > res:      # VOD-PM-EC-01: the 金乌 deposit is still to make
            res = fs_keep
        mj_eco = MJ_ECO01_CITES[0] in cites                          # VOD-MJ-ECO-01: the money stays in the 板藤
        if mj_eco:
            res = min(res, hard or 0)
        if L.same_name(it.name, "生逝"):
            # Include the copy on the shelf before checking affordability (手册02 / 逐晓).
            res = max(res, prayer_reserve(ctx, floor, buying_growth=True) or 0)
        if gf is not None:
            res = nres                    # GREEN-BUDGET-1204: closing the boss gap keeps only what is necessary
            # A separate model option only. Keep enough cash for another 8-ingot item
            # after the floor change. Never assume future drops, sales or withdrawals.
            if (compare_training and gf[0] == "promote" and floor == ctx.state.floor == page.hud.floor == 1
                    and ctx.state.target_ending == "I" and L.squad_profile(ctx) == "文明开化"
                    and BK.mode(ctx) == "guide" and res == 20 and not fs_keep and not spent
                    and relic_count in (0, 1) and 0 < it.price <= 8 and it.affordable is True
                    and cash is not None and cash == shop.ingots == page.hud.ingots == ctx.state.ingots
                    and 10 <= cash - it.price < res and O.rarity(ctx, gf[1]) == 6):
                res = 10
                why += f"；可放宽一层攒到20锭的目标，给{gf[1]}精二。预留10锭供下层购物，不取款"
                cites = [*cites, "F1-TRAINING-OPTION"]
        res_why = rwhy if res == reserve else (nrwhy if res == nres else f"本件要留 {res} 锭")
        if nxt is not None and score < ess and nxt[0] > res and cash is not None and it.price is not None \
                and it.price > cash - nxt[0] and not mj_eco and gf is None:
            alts.append(Alternative(f"{it.name} {it.price}锭", score,
                                    nxt[1] + ("" if it.price > cash else
                                              f"（{cash} 锭付得起，买后剩 {cash - it.price}，留给后面的 {nxt[0]}）")))
            _block(it, "plan", nxt[0])
            continue
        capped = cap is not None and L.key(it.name) not in exempt
        if capped and (_cfg(ctx, "shops.strange_merchant.floor1_power_relic").get("spend_cap_exempt", True)) and \
                _civ_f1_power_relic(L.key(it.name), it.price, shop, floor, ctx, cash) is not None:
            capped = False                          # VOD-JW-XH-004: like the must-buy relics, outside the cap (≥20 kept)
        if capped and it.price is not None and spent + it.price > int(cap) and gf is None:
            # CC-11 / CIV-14: 一层诡意行商通常只花 4–8 锭（一张券或一个典训）；必买藏品不计
            # GREEN-BUDGET-1204: a boss-gap fill still counts towards the cap but is not blocked by it
            note = "" if cash is None else (f"；{cash} 锭付得起，是花费上限不是买不起" if it.price <= cash
                                             else f"；{cash} 锭也不够")
            if cash is not None and it.price <= cash and it.price > cash - res:
                note += f"，且买后剩 {cash - it.price}，要留 {res}（{res_why}）"
            alts.append(Alternative(f"{it.name} {it.price}锭", score,
                                    f"一层诡意行商最多花 {cap} 锭（已花 {spent}）{note}"))
            _block(it, "cap", res)
            continue
        if cash is None:
            if ((shop.kind == "strange" and res > 0) or not (
                    score >= CRITICAL_SCORE and not hard and any(L.same_name(n, it.name) for n in shop.affordable))):
                alts.append(Alternative(f"{it.name} {it.price}锭", score, "源石锭未知"))
                _block(it, "unknown", res)
                continue
        elif it.price > cash - res:
            ft = _fund_trip(shop, page, ctx, cash, res, it, score, floor, visit) or \
                _user_fund_trip(shop, page, ctx, cash, res, it, score, why, floor, visit)   # user 2026-11-11 17:20
            if ft is not None:
                return W(ft, {"flags.shop_visit": visit})
            if behind and shop.kind == "strange" and L.item_category(it.name, ctx) == "relic":
                relic_return_costs[it.name] = it.price + res
            if it.price > cash:
                txt = f"买不起（{cash} 锭 < 价格 {it.price}）"
            elif res:
                txt = budget_text(cash, it.price, res, res_why)
            else:
                txt = f"买不起（{cash} 锭）"
            alts.append(Alternative(f"{it.name} {it.price}锭", score, txt))
            _block(it, "cash" if it.price > cash else "reserve", res)
            continue
        a = L.find_action(page, ActKind.BUY, name=it.name, xy=it.xy)
        if a is None:
            a = L.mk_action(ActKind.BUY, f"买 {it.name} {it.price}锭", it.xy, "wait 确认购买 3", target=it.name,
                            guards=[L.guard_text(it.name)], cost={"ingots": it.price}, safety=Safety.COSTLY,
                            meta={"price": it.price})
        elif not a.cost:
            a = dataclasses.replace(a, cost={"ingots": it.price}, safety=Safety.COSTLY)
        if (behind and shop.kind == "strange" and it.price >= 16 and score < 75
                and it.xy and it.xy[1] >= 380 and shop.next_row and not visit["rows_scrolled"]
                and L.item_category(it.name, ctx) == "relic"
                and any(L.item_category(n, ctx) == "relic" and
                        _name_only_interest(n, shop, page, ctx) >= BUY_MIN_SCORE for n in shop.next_row)):
            # The middle shelf stays visible after the swipe. Compare actual prices and effects before paying.
            visit["rows_scrolled"] = True
            return W(L.act(L.scroll(page, "shop_rows_up", "先比较下排藏品"),
                           f"{it.name}要 {it.price} 锭，先看下排藏品的价格和适配再买", ["R-SH-10", "R-SH-21"]),
                     {"flags.shop_visit": visit})
        data = {"name": it.name, "price": it.price, "ingots_before": cash, "stage": "tapped"}
        if capped:
            data["capped"] = True
        if why.startswith(("板藤涨估价", "苔藓涨估价")):
            data["plank"] = True                    # resold before leaving (shops.secret_merchant.plank_buy / moss_pump)
        if why.startswith("苔藓涨估价"):
            visit["moss_pump"] = True               # VOD-MZ-EC-01: the 多生苔藓 are sold last, in one batch
        if "热水壶" in why or why.startswith("典训池推进"):
            data["kettle"] = True                   # the 0-eligible popup is expected: the slot is the point
        if why.startswith("二层霜晶树例外"):
            data["frost_temp"] = True               # sold back after the battles (sell_list)
        if ZS_SH01_ON and "VOD-ZS-SH-01" in cites:
            _zt = promote_ticket_target(it.name, ctx)
            if _zt is not None:
                data["promote_for"] = _zt[0]        # VOD-ZS-SH-01: the recruit page promotes him (policy_ops)
        if gf is not None and gf[0] == "ticket":
            data["promote_for"] = gf[1]             # GREEN-BUDGET-1204: the ticket was bought to promote this member
        if shop.kind == "strange":
            data["keep_ingots"] = int(res)
        if gap:
            # GREEN-BUDGET-1204: the confirm dialog re-checks the necessary reserve; a collectible never closes the gap
            data["gap"] = {"fill": gf[0] if gf else None, "op": gf[1] if gf else None, "keep": int(res)}
        pend = Pending(kind="buy", target=it.name, ttl=2, data=data)
        reason = f"买 {it.name}（{it.price} 锭，分 {score:.0f}）：{why}"
        if gf is not None:
            reason += (f"；补精二主C：计划里的攒钱不挡，只守 {res} 锭（{res_why}），买后剩 {cash - it.price}"
                       if cash is not None else "")
            reason += f"；买到后还要在进阶页确认 {gf[1]} 精二才算补上"
        elif gap and L.item_category(it.name, ctx) == "relic":
            reason += "；（三层 Boss 仍欠精二主C：藏品不能代替）"
        if gf is None and res < reserve and "用户12月3日低藏复盘" in cites:
            reason += f"；本次购买后还有 {cash - it.price} 锭，16 锭卖价要到二层成交才到账"
        elif gf is None and res < reserve:
            reason += "；关键件，可以动用预留现金" + (f"（仍守 {res} 锭）" if res else "")
        elif gf is None and hard and score >= CRITICAL_SCORE:
            reason += f"；关键件也守住 {res} 锭（{rwhy}）"
        if capped:
            reason += f"；一层诡意行商花费上限 {cap}（已花 {spent}）" +                 ("：补精二主C不受上限限制（照样计入）" if gf is not None and spent + it.price > int(cap) else "")
        if tn is not None:
            reason += "；" + tn[1]
        return W(L.act(a, reason, cites + ["R-SH-04"] + (["CC-11", "CIV-14"] if capped else [])
                       + (TN_DIANXUN_CITES if tn is not None else []), score=score,
                       alternatives=alts[:5], pending=pend, expect=Expect(kinds=[PageKind.SHOP_CONFIRM])),
                 {"flags.shop_visit": visit})
    # ---- 4) next row (prices need a swipe) -------------------------------------------------------------------
    if shop.next_row and not visit["rows_scrolled"]:
        interesting = [n for n in shop.next_row if _name_only_interest(n, shop, page, ctx) >= BUY_MIN_SCORE
                       or (gap and gap_fill(n, ctx) is not None)]
        if interesting:
            visit["rows_scrolled"] = True
            return W(L.act(L.scroll(page, "shop_rows_up", "上滑看下一行价格"),
                           f"下一行还有想要的：{'、'.join(interesting)}，上滑看价格", ["R-SH-10", "R-SH-21"]),
                     {"flags.shop_visit": visit})
    # ---- 5) refresh -------------------------------------------------------------------------------------------
    gr = None
    if gap and not visit.get("refresh_done"):
        gr = _gap_refresh(shop, page, ctx, cash, floor, nres, nrwhy, visit, fills)
    if gr is not None and (gr[4] or gap_only):
        # binding: a gap refresh / a fill still on the shelf / an only-for-the-boss visit (no speculative refresh)
        ra, rwhy2, rcites, rcost = gr[:4]
        if ra is not None:
            visit["gap_refreshes"] = int(visit.get("gap_refreshes") or 0) + 1
    elif visit.get("refresh_done"):
        ra, rwhy2, rcites, rcost = None, "本次进店刷新已结束", ["R-SH-13"], None
    else:
        # user 2026-11-11 17:20 (R-SH-33): a shop later on this floor → the refresh also keeps its money
        ra, rwhy2, rcites, rcost = _refresh_choice(shop, page, ctx, cash, floor,
                                                   max(reserve, nxt[0]) if nxt is not None else reserve, visit)
        if ra is None and nxt is not None and nxt[0] > reserve and rcost is not None and cash is not None and \
                "不够留" in rwhy2 and cash - rcost >= reserve + 8:
            rwhy2, rcites = nxt[1] + "，不刷新", rcites + ["R-SH-33", "user 2026-11-11 17:20"]
    if "萧然Q BV1aGng6qEio 1:14:01" in rcites and ra is None:
        visit["save_for_return"] = True
    if ra is not None:
        visit["redeem_refresh"] = False
        n = _refreshes_this_floor(ctx, shop, floor) + 1
        visit["refreshes"] = int(visit.get("refreshes") or 0) + 1
        visit["rows_scrolled"] = False
        # +1: 'counters.x' memos are INCREMENTS (state.apply_memo); adding n double-counted the 2nd+ refresh
        return W(L.act(ra, rwhy2, rcites, alternatives=alts[:5], expect=Expect(kinds=[PageKind.SHOP])),
                 {"flags.shop_visit": visit, f"counters.shop_refresh_f{floor}_{shop.kind}": 1})
    # ---- 5b) last trips to the sell tab: 白模坎诺特 (after the refreshes) / parts bought for 板藤 ------------------
    visit["refresh_done"] = True
    if shop.sell_tab_xy is not None and not visit.get("last_sell_trip"):
        trip = ""
        if _cfg(ctx, "shops.secret_merchant.white_kannote_wired") and shop.kind == "secret" and \
                L.holds(ctx, "白模坎诺特") > 0 and not visit.get("kannote_sold"):
            vals = [p.value for p in ctx.state.parts if L.item_category(p.name, ctx) == "natural"]
            kmin = int(_cfg(ctx, "shops.secret_merchant.white_kannote_wired").get("sell_min_value", 50))
            if any(v is None or v >= kmin for v in vals) or not vals:
                trip = "刷新已用完：持白模坎诺特，去售卖页卖一个估价 ≥50 的自然物"
        unsold = [b for b in visit.get("plank_bought") or []
                  if visit["plank_bought"].count(b) > (visit.get("sold") or []).count(b)]
        if not trip and unsold and _cfg(ctx, "shops.secret_merchant.plank_buy").get("resell", True):
            trip = f"板藤 / 苔藓涨估价的零件（{'、'.join(unsold)}）卖回" + \
                ("，多生苔藓涨完价一起卖（VOD-MZ-EC-01）" if visit.get("moss_held") else "")
        if not trip and visit.get("moss_held") and L.holds(ctx, "多生苔藓"):
            trip = "刷新已用完：多生苔藓涨完价，回售卖页一次卖掉（VOD-MZ-EC-01 绵阳怪兽 2:25:45）"
        if not trip and shop.kind == "strange" and visit.get("corn_wait") and L.holds(ctx, "回声玉米") and \
                sell_list(ShopPage(name=shop.name, kind=shop.kind, tab="sell",
                                   items=[ShopItem(name="回声玉米", price=1, sell=True)]), ctx, page, visit):
            trip = "招募已完成（玉米已叠层）：去售卖页卖回声玉米"
        tab = _tab_action(page, shop, "sell") if trip else None
        if tab is not None:
            visit["last_sell_trip"] = True
            return W(L.act(tab, trip, ["R-SH-11", "AU-60", "shops.secret_merchant.plank_buy"]),
                     {"flags.shop_visit": visit})
    # ---- 6) leave ---------------------------------------------------------------------------------------------
    a = _leave_action(page, shop)
    if a is None:
        return L.stop("商店里没什么要买的，但找不到“离开”", "无离开按钮", ["H-07"], alternatives=alts[:5])
    why = _leave_head(cash, reserve, rwhy, blocked) + (f"（{rwhy2}）" if rwhy2 else "")
    cites6 = ["R-SH-10", "R-SH-21", "R-SH-04"] + rcites
    if gap:
        bought_rel = [b for b in visit.get("bought") or [] if L.item_category(b, ctx) == "relic"]
        why += "；三层 Boss 仍欠精二主C"
        if bought_rel:
            why += f"（买的{'、'.join(bought_rel)}是藏品，不能代替精二）"
        cites6 = cites6 + GAP_CITES
    if visit.get("revisit"):
        # live 2026-11-27: say which visit this was and why it was entered (route corridor / planned revisit)
        pur = {"reposition": "路线必须途经", "visit": "路线计划的回访"}.get(str(visit.get("purpose") or ""), "回访")
        why = (f"已访店第{visit['revisit']}次进入（{pur}；货架不补货，刷新"
               f"{'可再考虑' if visit.get('revisit_cash_grew') or visit.get('redeem_refresh') else '不再开始'}）：" + why)
        cites6 = cites6 + ["shop_memory 店格同店判定"]
    tax = n9_tax(ctx, page, floor)
    if tax is not None and cash is not None:
        why += f"；N{ctx.state.difficulty} 过层扣 10%：现金 {cash} 预计少 {cash // 10} 锭" + \
            (f"（没有值得换的，留 {tax['float'][0]}–{tax['float'][-1]} 流动）" if cash > tax["float"][-1] else "")
        cites6 = cites6 + ["shops.secret_merchant.n9_tax", "R-SH-05"]
    rob = robbery_note(ctx, shop, floor)
    if rob:
        why += "；" + rob
        alts = alts + [Alternative("抢店（试探性碰碰商品）", None, rob)]
        cites6 = cites6 + ["R-SH-31", "shops.shop_robbery.活木_prereq"]
    leave_memo: dict[str, Any] = {"flags.shop_visit": None}
    if visit.get("save_for_return") and SM.node_key(ctx.state, floor):
        saved = dict(ctx.state.flags.get("shop_refresh_saved") or {})
        saved[SM.node_key(ctx.state, floor)] = {"visit": int(SM.here(ctx.state).get("visit_no") or 1) + 1,
                                                "refreshes": _refreshes_this_floor(ctx, shop, floor)}
        leave_memo["flags.shop_refresh_saved"] = saved
    if floor == 4 and shop.kind == "secret" and shop.tab == "buy":
        marks = dict(ctx.state.flags.get(RESTOCK_FLAG) or {})
        marks.pop(node, None)
        free = L.box_free_of(ctx)
        stock = [(it.name, it.price) for it, _, _, _ in ranked if L.key(it.name) in T.MOVE_ITEMS
                 and T.MOVE_ITEMS[L.key(it.name)].pattern != "random"]
        if (stock and free is not None and cash is not None and not ctx.state.flags.get("parts_partial")
                and ctx.state.box_count == len(ctx.state.parts)):
            marks[node] = {"stock": stock, "free": free, "cash": cash, "uses": _directed_move_uses(ctx),
                           "reserve": max(reserve, nxt[0] if nxt else 0)}
        leave_memo[f"flags.{RESTOCK_FLAG}"] = marks
    rvc = _cfg(ctx, REVISIT_KEY)
    if rvc and rvc.get("enabled") is not False and cash is not None:
        # VOD-YY-RT-01 (余余银 BV1npW16tEU5 1:28:00 → 1:54:12 同一家秘境行商、1:26:45 → 1:55:48 同一家诡意行商): the shelf
        # and the refresh price stay → remember what was wanted but not affordable; the route values a revisit once
        # the cash has grown (macroplan.shop_revisit_value)
        bought_k = {L.key(b) for b in visit.get("bought") or []}
        # GREEN-BUDGET-1204: only what more cash would unlock (cash / reserve / plan) — not the floor-1 spend cap,
        # not the goods an only-for-the-boss visit skips; need_cash = price + the reserve that blocked it
        left = [(it.name, it.price) for it, sc, _w, _c in ranked
                if sc >= BUY_MIN_SCORE and L.key(it.name) not in bought_k and it.price is not None and it.price > 0
                and (blocked.get(L.key(it.name)) or {}).get("kind") in ("cash", "reserve", "plan", "unknown")]
        marks = dict((ctx.state.flags or {}).get(REVISIT_FLAG) or {})
        if left:
            need = min(int(blocked[L.key(n)]["need"]) for n, _p in left)
            marks[node] = {"cash": int(cash), "wanted": [n for n, _p in left][:8],
                           "min_price": min(p for _n, p in left), "need_cash": need, "kind": shop.kind}
            if relic_return_costs:
                marks[node]["relic_return_costs"] = relic_return_costs
            why += f"；{'、'.join(n for n, _p in left[:3])} 要现金 ≥{need} 才买得下（含预留）：本层钱多了可以回来（VOD-YY-RT-01）"
        else:
            marks.pop(node, None)
        leave_memo[f"flags.{REVISIT_FLAG}"] = marks
    nl = _cfg(ctx, "shops.secret_merchant.no_legs_mark")
    if nl and shop.kind == "secret" and not visit.get("legs_seen") and \
            (int(visit.get("refreshes") or 0) > 0 or "上限" in (rwhy2 or "")):
        # 重生之冰 BV1RaYW65EbW：刷到上限仍没有移动件 → 这家黄店不再规划回访（路线器读 flags.secret_no_legs）
        marks = dict((ctx.state.flags or {}).get("secret_no_legs") or {})
        marks[node] = True
        leave_memo["flags.secret_no_legs"] = marks
        why += "；刷到上限也没有移动件：这家黄店不再回访"
        cites6 = cites6 + ["shops.secret_merchant.no_legs_mark", "重生之冰 BV1RaYW65EbW"]
    return W(L.act(a, why, cites6, alternatives=alts[:6]), leave_memo)


_BLOCK_WORD = {"cash": "现金不够", "reserve": "付得起但要守预留", "cap": "一层花费上限", "plan": "钱留给后面的店 / 树洞",
               "unknown": "源石锭未知"}


def _leave_head(cash: Optional[int], reserve: int, rwhy: str, blocked: dict) -> str:
    """GREEN-BUDGET-1204: the leave reason names what really kept each wanted item on the shelf (cash vs reserve vs
    cap vs plan) instead of calling everything 「买不起」."""
    if not blocked or all(b["kind"] == "cash" for b in blocked.values()):
        head = "没有值得买且买得起的东西了，离开"
    else:
        head = (f"预算内没有值得买的了（{cash} 锭，一般预留 {reserve}：{rwhy}），离开" if cash is not None
                else "没有能确认买得起的东西了，离开")
    parts = [f"{b['name']} {b['price']}锭={_BLOCK_WORD.get(b['kind'], b['kind'])}" for b in list(blocked.values())[:4]]
    return head + (f"［{'；'.join(parts)}］" if parts else "")


def _leave_action(page: Page, shop: ShopPage) -> Optional[Action]:
    a = L.find_action(page, ActKind.LEAVE)
    if a is None and shop.leave_xy is not None:
        a = L.mk_action(ActKind.LEAVE, "离开商店", shop.leave_xy, "ready 8", target="离开", guards=["离开"],
                        extra="ready 3; tap? @肉鸽离开确认")
    return a


def _fund_trip(shop: ShopPage, page: Page, ctx: Ctx, cash: Optional[int], res: int, it: ShopItem, score: float,
               floor: int, visit: dict) -> Optional[Decision]:
    """shops.sell_planning: a key item (score ≥ min_score) is short of cash → go to the sell tab once with the target
    cash; sell_list then picks the subset (least overflow, least long-term loss).  None when it cannot be covered."""
    cfg = _cfg(ctx, "shops.sell_planning")
    if not cfg or visit.get("fund_done") or cash is None or it.price is None or shop.sell_tab_xy is None:
        return None
    if floor < int(cfg.get("from_floor", 3)) or score < float(cfg.get("min_score", CRITICAL_SCORE)):
        return None
    need = it.price + res - cash
    held = [ShopItem(name=p.name, price=p.value, sell=True) for p in ctx.state.parts
            if p.value is not None and p.name not in (visit.get("sold") or [])]
    plan = plan_sell_subset(_fund_sellable(held, floor, ctx), need, floor, ctx)
    if need <= 0 or not plan:
        return None
    tab = _tab_action(page, shop, "sell")
    if tab is None:
        return None
    visit.update({"fund_done": True, "fund_cash": cash + need, "fund_for": it.name, "sell_checked": True})
    return L.act(tab, f"{it.name}（{it.price} 锭，分 {score:.0f}）还差 {need} 锭：先算好卖 "
                      f"{'、'.join(f'{x.name}{x.price}' for x in plan)}（溢出最少、长线损失最小），去售卖页",
                 ["shops.sell_planning", "awsdf9 BV1nHYc6XEFF", "R-SH-11", "R-SH-04"])


def _filler_buy(shop: ShopPage, page: Page, ctx: Ctx, cash: Optional[int], floor: int, visit: dict
                ) -> Optional[Decision]:
    """MB-07: 可卖的不足 3 件 → 买一个 2 锭零件当场卖掉凑 +8 (only when exactly that one part completes it)."""
    if visit.get("fodder_bought"):
        return None                                    # one filler per visit
    need = 3 - sell3_count(ctx, node_key(ctx, shop, floor))
    held = _held_now(ctx, visit)
    probe = ShopPage(name=shop.name, kind=shop.kind, tab="sell",
                     items=[ShopItem(name=n, price=1, sell=True) for n in held])
    have = len(sell_list(probe, ctx, page, dict(visit, filler="?")))
    if need <= 0 or have >= need or have + 1 < need:
        return None
    it = _filler_candidate(shop, ctx, cash)
    if it is None:
        return None
    free = L.box_free_of(ctx)
    if free is not None:
        free += len(visit.get("sold") or []) - sum(1 for b in visit.get("bought") or []
                                                    if L.is_part(L.item_category(b, ctx)))
    if free is None or free < 1:
        return None                                    # a full box would turn the filler into a discard
    a = L.find_action(page, ActKind.BUY, name=it.name, xy=it.xy)
    if a is None:
        a = L.mk_action(ActKind.BUY, f"买 {it.name} {it.price}锭", it.xy, "wait 确认购买 3", target=it.name,
                        guards=[L.guard_text(it.name)], cost={"ingots": it.price}, safety=Safety.COSTLY,
                        meta={"price": it.price})
    elif not a.cost:
        a = dataclasses.replace(a, cost={"ingots": it.price}, safety=Safety.COSTLY)
    pend = Pending(kind="buy", target=it.name, ttl=2,
                   data={"name": it.name, "price": it.price, "ingots_before": cash, "stage": "tapped",
                         "fodder": True})
    return L.act(a, f"本节点还差 {need} 件卖满 3 件，可卖的只有 {have} 件 → 买 {it.name}（{it.price} 锭）当场卖掉凑 "
                    f"+{SELL3_BONUS} 锭", ["MB-07", "R-SH-10", "shops.secret_merchant.multitrade"],
                 pending=pend, expect=Expect(kinds=[PageKind.SHOP_CONFIRM]))


def _tab_action(page: Page, shop: ShopPage, which: str) -> Optional[Action]:
    word = "售卖" if which == "sell" else "购买"
    a = L.find_action(page, ActKind.SHOP_TAB, contains=word)
    if a is not None:
        return a
    xy = shop.sell_tab_xy if which == "sell" else shop.buy_tab_xy
    if xy is None:
        return None
    return L.mk_action(ActKind.SHOP_TAB, f"{word}页签", xy, "ready 5", target=f"{word}页签", guards=[f"{word}页签"])


def _should_check_sell(shop: ShopPage, page: Page, ctx: Ctx, visit: Optional[dict] = None) -> bool:
    floor = L.floor_of(page, ctx) or 1
    names = [L.key(n) for n in L.held_parts(ctx)]
    st = ctx.state
    partial = bool(st.flags.get("parts_partial")) or (st.box_count is not None and len(st.parts or []) < st.box_count)
    if floor <= 3 and L.key("笼控器") in names:
        return True  # read the actual offer; a probe with a made-up price cannot verify a 16-ingot sale
    if not st.parts or partial:
        # unknown or partly known inventory (the box showed only its first 6 slots): look once.  Run 5 floor 4
        # sold 雾滚草 (slot 7+) here; with a partial list the probe below would skip the sell tab.
        return shop.kind == "secret" or floor >= 3
    probe = ShopPage(name=shop.name, kind=shop.kind, tab="sell",
                     items=[ShopItem(name=n, price=1, sell=True) for n in names])
    if ripe_natural_held(ctx, floor):
        return True                                  # VOD-HX-EC-01 / BUG-HX-02: a ripe natural may be on the sell tab
    return bool(sell_list(probe, ctx, page, visit))


def _keep_one_seed(page: Optional[Page], ctx: Ctx) -> bool:
    """R-SH-12 / C-08: ever held 笼控器, not now, floor ≤4 → keep one seed for 呼吸的红苔."""
    floor = L.floor_of(page, ctx) or 1
    ever = bool(ctx.state.flags.get("ever_held_cage") or L.var(ctx, "ever_held_cage", False))
    now = L.var(ctx, "holds_cage")
    now = bool(now) if now is not None else L.holds(ctx, "笼控器") > 0
    expr = L.pdget(ctx, "shops.secret_merchant.seed_keep_one_if", None)
    if isinstance(expr, str) and expr.strip():
        # profile overlay: 文明开化 sets "False" (不要沃土 → 种子全种, CIV-72); the default is the same rule as code
        val = L.cond_true(ctx, expr, page, {"ever_held_cage": ever, "holds_cage": now, "floor": floor})
        if val is not None:
            return bool(val)
    return ever and not now and floor <= 4


def _multitrade_extra_refresh(ctx: Ctx, floor: int) -> tuple[bool, str]:
    """MB-14 (conditional override, 推断): 多边贸易持板藤或 ≥2 多生苔藓 → 二、三层黄店各可多刷 1 次."""
    floors = L.pdget(ctx, "shops.secret_merchant.multitrade_extra_refresh_floors", [2, 3]) or [2, 3]
    # C-SH-35：awsdf9「二层黄店只刷 1 次」胜 MB-14（推断）→ 额外刷新只在 multitrade_extra_refresh_floors（overlay：三层）
    if L.squad_profile(ctx) != "多边贸易" or floor not in [int(x) for x in floors]:
        return False, ""
    if L.holds(ctx, "板藤") >= 1 or L.holds(ctx, "多生苔藓") >= 2:
        return True, "持板藤 / ≥2 多生苔藓，每买一件都给它们涨价"
    return False, ""


def refresh_price_table(ctx: Ctx, diff: Optional[int]) -> list[int]:
    """Fallback refresh prices when the screen shows none: N16+ is +4 per step (手册06§7.2)."""
    prices = L.pdget(ctx, "shops.secret_merchant.refresh_prices", [4, 8, 12, 16]) or [4, 8, 12, 16]
    if diff is None:
        return list(prices)
    tab = _cfg(ctx, "shops.secret_merchant.refresh_prices_by_difficulty")
    keys = sorted(int(x) for x in tab if str(x).isdigit() and int(x) <= diff)
    if keys and isinstance(tab.get(str(keys[-1])), list):
        return [int(x) for x in tab[str(keys[-1])]]
    return list(prices)


NO_REFRESH_KEY = "shops.no_midgame_refresh"

# VOD-MJ-ECO-01 (丶明久 BV1uK4u6LEL1, 多边贸易 塔露拉开, 结局Ⅳ 旧日重燃, 30/30 won): holding 板藤 (每获得 1 个零件估价 +4) the
# 机械师的园圃 (= the pilot's 秘境行商 kind 'secret') shelf's ≤4-锭 parts are all bought (box overload allowed, the plank-buy
# resell trip clears it) — 三层 板藤 28→76 (43:01–44:35), 四层 108→200 (53:31–56:08, `003218000` / `003426000`), 五层 44→140
# (1:26:49–1:30:40); the 板藤 is then sold at the 诡意行商 (四层 200 `003427000` 出售确认, 五层余径岛 168 `006369000`) = the
# money of the two big collectible shops (藏 26→41, 86→109).  Parts:
#   MJ_PLANK_PUMP_ON     buys: ≤ MJ_PLANK_MAX_PRICE parts ignore the later-shop reserve (the value stays in the 板藤) and
#                        may overload the box by MJ_PLANK_OVERLOAD (sold back before leaving, as plank_buy always did)
#   MJ_PLANK_SELL_ON     the 板藤 is sold at a 诡意行商 on floors 4–5 once its sell price is ≥ MJ_PLANK_SELL_MIN
#   MJ_PLANK_REFRESH_ON  园圃 refreshes while each costs ≤ MJ_PLANK_REFRESH_MAX_COST (12→16→20; ≤ MJ_PLANK_REFRESH_MAX per
#                        visit).  ON by the user's word 2026-11-16 「Yes, with 板藤 only」: the one exception to
#                        「血狼: no refresh」 (2026-11-15) — only the 板藤 pump refreshes; every other 黄店 refresh stays off.
MJ_PLANK_PUMP_ON = True
MJ_PLANK_SELL_ON = True
MJ_PLANK_REFRESH_ON = True
MJ_PLANK_FLOORS = (3, 4, 5)
MJ_PLANK_MAX_PRICE = 4
MJ_PLANK_OVERLOAD = 6
MJ_PLANK_SELL_FLOORS = (4, 5)
MJ_PLANK_SELL_MIN = 160
MJ_PLANK_REFRESH_MAX_COST = 20
MJ_PLANK_REFRESH_MAX = 4
MJ_ECO01_CITES = ["VOD-MJ-ECO-01", "丶明久 BV1uK4u6LEL1 53:31–57:06"]


def mj_plank_pump(shop: ShopPage, ctx: Ctx, floor: Optional[int]) -> bool:
    """VOD-MJ-ECO-01: a 机械师的园圃 (秘境行商) visit on floors 3–5 of a 多边贸易 run that holds 板藤."""
    if not MJ_PLANK_PUMP_ON or shop.kind != "secret" or floor is None or int(floor) not in MJ_PLANK_FLOORS:
        return False
    if "多边贸易" not in str(ctx.state.squad_name or "") and L.squad_profile(ctx) != "多边贸易":
        return False
    return L.holds(ctx, "板藤") >= 1


def _no_midgame_refresh(shop: ShopPage, ctx: Ctx, floor: int, page: Optional[Page] = None,
                        cash: Optional[int] = None) -> str:
    """VOD-XL2-SHOP-02 (血狼 BV1y2xh6aEHY 1:40:20–1:41:00 「再刷实在是没收益 … 刷16和20钱会很亏」, 2:33:20 「刷新没用
    刷新肯定留着之后发财」): no speculative shop refresh on the mid-game floors (data floors, 3–5) — neither 黄店 nor
    绿店 (incl. the 「钱很多刷 1 次」 / 持铁锤 / 黄店 refresh_max_by_floor ones).  Targeted refreshes stay (data keep_*):
    ≥3 板藤 at the 黄店 (plank3_refresh: every refresh restocks goods that feed the 板藤), 典训第 7 种 → 第 8 种
    (dianxun_targeting_wired: the next page is known), 五层 ≥200 锭找金酒之杯 / 薄行囊 (late_refresh_targets).
    '' = refresh rules as before."""
    cfg = _cfg(ctx, NO_REFRESH_KEY)
    if not cfg or cfg.get("enabled") is False:
        return ""
    if int(floor) not in {int(x) for x in (cfg.get("floors") or []) if isinstance(x, (int, float))}:
        return ""
    if shop.kind == "secret":
        p3 = _cfg(ctx, "shops.secret_merchant.plank3_refresh")
        if cfg.get("keep_plank3", True) and p3 and L.holds(ctx, "板藤") >= int(p3.get("min_planks", 3)):
            return ""
        if MJ_PLANK_REFRESH_ON and mj_plank_pump(shop, ctx, floor):
            return ""                                # VOD-MJ-ECO-01 (user 2026-11-16: 板藤 pump only)
    else:
        if hammer_refresh_cfg(shop, ctx, floor) is not None:
            return ""                                # BUG-YY-04 / VOD-YY-SH-01: 锈蚀的铁锤 (半价) shops are cleared
        if _multitrade_strange_refresh(shop, ctx, floor, cash) is not None:
            return ""                                # VOD-HX-EC-04 scoped: squad 多边贸易 with ≥100 锭 (coordinator)
        if cfg.get("keep_dianxun_target", True) and _dianxun_refresh(shop, ctx):
            return ""
        if cfg.get("keep_late_targets", True) and page is not None and _late_refresh(shop, page, ctx, cash) is not None:
            return ""
    return f"{floor} 层不刷新商店（中期刷新 16 / 20 锭很亏，刷新留到后面；VOD-XL2-SHOP-02 血狼 1:40:20）"


MT_STRANGE_REFRESH_KEY = "shops.multitrade_strange_refresh"
HAMMER_REFRESH_KEY = "shops.strange_merchant.hammer_refresh"


def hammer_refresh_cfg(shop: ShopPage, ctx: Ctx, floor: Optional[int]) -> Optional[dict]:
    """BUG-YY-04 / VOD-YY-SH-01 (余余银 BV1npW16tEU5 2:29:57 / 2:45:45 / 3:02:37: three 锈蚀的铁锤 诡意行商, each refreshed
    8/12/16/20 = 4 times and bought empty, 118 → 46 锭; 解说 2:32:40 「直接搬空 有铁锤就是爽」): holding the hammer
    (shop −50%) a 诡意行商 on the data floors refreshes up to max_refresh times PER VISIT — the 「后期找金酒之杯 / 薄行囊
    上限 3」 cap and the floor-level count no longer stop it (the pilot left 276–337 锭 per shop).  None = not this case."""
    cfg = _cfg(ctx, HAMMER_REFRESH_KEY)
    if not cfg or cfg.get("enabled") is False or shop.kind != "strange" or floor is None:
        return None
    if int(floor) not in {int(x) for x in (cfg.get("floors") or [4, 5, 6])}:
        return None
    if not L.holds(ctx, str(cfg.get("relic") or "锈蚀的铁锤")):
        return None
    return cfg


def _multitrade_strange_refresh(shop: ShopPage, ctx: Ctx, floor: int, cash: Optional[int]) -> Optional[dict]:
    """VOD-HX-EC-04, scoped by the coordinator 2026-11-13 20:30 (幻术杯 青岛萌香 BV1aqWa66EUV 1:01:13–1:04:50 / 2:07:28 /
    2:40:02: 三层起每个诡意行商刷新 3–4 次、钱花到个位数; 解说 1:00:49 「得把钱花完」): squad 多边贸易 (the 多边 natural
    income), 诡意行商 on floors 3–5, cash on hand ≥ cash_min (100; never 前瞻性投资) → up to max_refresh refreshes when
    nothing on the shelf is worth buying.  Every other squad keeps 血狼 VOD-XL2-SHOP-02 (no speculative refresh F3–5,
    _no_midgame_refresh).  None = not this case."""
    cfg = _cfg(ctx, MT_STRANGE_REFRESH_KEY)
    if not cfg or cfg.get("enabled") is False or shop.kind != "strange":
        return None
    squad = str(cfg.get("squad") or "多边贸易")
    if squad not in str(ctx.state.squad_name or ""):
        return None
    if int(floor) not in {int(x) for x in (cfg.get("floors") or [3, 4, 5])}:
        return None
    if cash is None:
        return None
    if cash < int(cfg.get("cash_min", 100)):
        # WIN-SH-REFRESH2 (余余银 BV1npW16tEU5 S05: refreshed ×2, the second below 100): cash_min gates only the FIRST
        # refresh of this shop; later ones go on while cash − cost ≥ reserve + 8 (the common check in _refresh_choice)
        if not (WIN_REFRESH_RECHECK_ON and _refreshes_this_floor(ctx, shop, floor) >= 1):
            return None
    return cfg


WIN_REFRESH_RECHECK_ON = True           # WIN-SH-REFRESH2 (2026-11-15 winners' adoption)


def _save_refresh_for_return(ctx, floor):
    """萧然Q 1:14:01 — leave one refresh for a planned return for movement parts."""
    if floor != 4 or "文明开化" not in (ctx.state.squad_name or ""):
        return False
    st = ctx.state
    here = SM.here(st) or {}
    plan = st.flags.get("plan_ahead") or {}
    cell = here.get("cell")
    if (not cell or here.get("kind") != "secret" or plan.get("floor") != floor or st.flags.get("parts_partial")
            or st.box_count != len(st.parts) or not isinstance(plan.get("step"), int)
            or not isinstance(here.get("entered_step"), int) or plan["step"] > here["entered_step"]):
        return False
    legs = plan.get("legs") or []
    if not legs or legs[0].get("cell") != cell or legs[0].get("purpose") != "visit":
        return False
    away, uses = False, 0
    for leg in legs[1:]:
        if not leg.get("cell"):
            return False
        via = leg.get("via")
        if via in T.MOVE_ITEMS and T.MOVE_ITEMS[via].pattern != "random":
            uses += 1
        if leg["cell"] != cell:
            away = True
        elif away and leg.get("purpose") == "visit":
            return _directed_move_uses(ctx) <= uses + 1
    return False


def _gap_refresh(shop: ShopPage, page: Page, ctx: Ctx, cash: Optional[int], floor: int, nres: int, nrwhy: str,
                 visit: dict, fills: dict) -> Optional[tuple[Optional[Action], str, list[str], Optional[int], bool]]:
    """GREEN-BUDGET-1204: refresh at a 诡意行商 while the floor-3 boss still lacks the E2 main C.
    (action | None, why, cites, cost, binding); None = rule silent.  binding = the regular refresh rules are not asked:
    a fill still on the shelf (cash short) is never refreshed away; one targeted refresh when no fill is in sight and
    the cash after it still covers the necessary reserve + one 8-锭 新典训 (the mid-game 「刷新很亏」 rule is about
    speculative refreshes; the explicit floor-1 refresh cap stays)."""
    if shop.kind != "strange":
        return None
    c = ["R-SH-13"] + GAP_CITES
    if fills:
        names = "、".join(v[1] for v in fills.values())
        return None, f"能补精二主C（{names}）的货还在货架上但钱不够，不刷新（会刷掉）", c, None, True
    if not O.promotion_carries(ctx):
        return None, "缺精二主C，但队里没有能靠典训 / 券精二的正式成员：刷新补不了", c, None, False
    n_gap = int(visit.get("gap_refreshes") or 0)
    if n_gap >= GAP_REFRESH_MAX:
        return None, f"补精二主C的定向刷新本次已刷 {n_gap} 次", c, None, False
    a = L.find_action(page, ActKind.REFRESH)
    if a is None and shop.refresh_xy is not None:
        a = L.mk_action(ActKind.REFRESH, "刷新", shop.refresh_xy, "ready 3; tap? 确定@800,430,440,110; ready 5",
                        target="刷新", guards=["刷新"], safety=Safety.COSTLY)
    if a is None:
        return None
    if floor <= 1:
        cap = int(L.pdget(ctx, "shops.strange_merchant.floor1_refresh_max", 1))
        if _refreshes_this_floor(ctx, shop, floor) >= cap:
            return None, f"一层绿店最多刷新 {cap} 次", ["R-SH-20"] + GAP_CITES, None, False
    cost = shop.refresh_cost if shop.refresh_cost is not None else (a.cost.get("ingots") if a.cost else None)
    if cost is None or cash is None:
        return None, "刷新价格 / 源石锭未知，不刷", c, None, False
    left = cash - int(cost)
    if left < nres + GAP_REFRESH_MIN_BUY:
        return None, (f"缺精二主C，但刷新 {cost} 锭后剩 {left}，不够必要预留 {nres} + 一件典训 "
                      f"{GAP_REFRESH_MIN_BUY}：不刷"), c + ["R-SH-04"], int(cost), False
    a = dataclasses.replace(a, cost={"ingots": int(cost)}, safety=Safety.COSTLY)
    return a, (f"缺三层 Boss 要的精二主C，货架上没有能补的典训 / 券：定向刷新一次（{cost} 锭，刷后剩 {left} ≥ 必要预留 "
               f"{nres}（{nrwhy}）+ 典训 {GAP_REFRESH_MIN_BUY}）"), c + ["R-SH-10"], int(cost), True


def _refresh_choice(shop: ShopPage, page: Page, ctx: Ctx, cash: Optional[int], floor: int, reserve: int,
                    visit: Optional[dict] = None) -> tuple[Optional[Action], str, list[str], Optional[int]]:
    a = L.find_action(page, ActKind.REFRESH)
    if a is None and shop.refresh_xy is not None:
        a = L.mk_action(ActKind.REFRESH, "刷新", shop.refresh_xy, "ready 3; tap? 确定@800,430,440,110; ready 5", target="刷新", guards=["刷新"],
                        safety=Safety.COSTLY)
    if a is None:
        return None, "", [], None
    nr = _no_midgame_refresh(shop, ctx, floor, page, cash)       # VOD-XL2-SHOP-02
    using_saved = bool((visit or {}).get("redeem_refresh") and floor == 4 and shop.kind == "secret"
                       and _directed_move_uses(ctx) <= 1)
    if nr and not using_saved:
        return None, nr, ["VOD-XL2-SHOP-02", "血狼破军 BV1y2xh6aEHY 1:40:20", NO_REFRESH_KEY, "R-SH-13"], None
    n = _refreshes_this_floor(ctx, shop, floor)
    diff = ctx.state.difficulty
    prices = refresh_price_table(ctx, diff)
    cost = shop.refresh_cost if shop.refresh_cost is not None else (a.cost.get("ingots") if a.cost else None)
    if cost is None and shop.kind == "secret":
        cost = prices[min(n, len(prices) - 1)]
    if cost is None or cash is None:
        return None, "刷新价格 / 源石锭未知，不刷", ["R-SH-13"], None
    c13 = ["R-SH-13"]
    if MJ_PLANK_REFRESH_ON and shop.kind == "secret" and mj_plank_pump(shop, ctx, floor):
        # VOD-MJ-ECO-01 (丶明久 刷 12/16 三层、12/16/16/20 四层、12/16/20/20 五层): refresh while a refresh costs ≤20 —
        # every ≤4-锭 part the new shelf brings is +4 on the 板藤; only the hard reserve + one 8-锭 buy is kept
        mc13 = c13 + list(MJ_ECO01_CITES)
        nv = int((visit or {}).get("refreshes") or 0)
        if nv >= MJ_PLANK_REFRESH_MAX:
            return None, f"板藤泵：这家园圃已刷 {nv} 次（上限 {MJ_PLANK_REFRESH_MAX}，VOD-MJ-ECO-01）", mc13, cost
        if int(cost) > MJ_PLANK_REFRESH_MAX_COST:
            return None, f"板藤泵：刷新要 {cost} 锭 >{MJ_PLANK_REFRESH_MAX_COST}，不刷（VOD-MJ-ECO-01）", mc13, cost
        hard = _reserve_hard(floor, ctx) or 0
        if cash - int(cost) < hard + 8:
            return None, f"板藤泵：刷新 {cost} 锭后只剩 {cash - int(cost)}，不够留 {hard} + 买一件（VOD-MJ-ECO-01）", \
                mc13 + ["R-SH-04"], cost
        a = dataclasses.replace(a, cost={"ingots": int(cost)}, safety=Safety.COSTLY)
        return a, (f"货架上 ≤{MJ_PLANK_MAX_PRICE} 锭的件买完了，持 {L.holds(ctx, '板藤')} 株板藤 → 刷新（这家第 {nv + 1} 次，"
                   f"{cost} 锭 ≤{MJ_PLANK_REFRESH_MAX_COST}）再买便宜件涨板藤（VOD-MJ-ECO-01 丶明久 四层园圃刷 12/16/16/20，"
                   f"板藤 108→200）"), mc13 + ["R-SH-10"], cost
    if diff is not None and diff >= 16 and cash < 40:
        return None, f"N{diff}：没 40 锭不刷新", c13 + ["shops.secret_merchant.refresh_rules"], cost
    if shop.kind == "secret":
        hb = CI.hammer_secret_refresh_block(ctx) if CIV_INV_SHOP_ON else None
        if hb:                                         # 凉笙 40:33: 有铁锤后黄店不多刷，钱去绿店
            return None, hb, c13 + ["CIV-INV-39", "凉笙 BV1zVse6ZE4Z 40:33"], cost
        cap = int((L.pdget(ctx, "shops.secret_merchant.refresh_max_by_floor", {}) or {}).get(str(floor), 1))
        extra_ok, xwhy = _multitrade_extra_refresh(ctx, floor)
        if extra_ok:
            cap += 1
            c13 = c13 + ["MB-14"]
        light = _cfg(ctx, "shops.secret_merchant.refresh_floor3_light")
        rhv = O.flag_or_var(ctx, str(light.get("var") or "remaining_high_value_nodes")) if light else None
        if floor == 3 and rhv is not None and int(rhv) <= int(light.get("max_nodes", 2)):
            cap = min(cap, int(light.get("max_refresh", 1)))
            c13 = c13 + ["shops.secret_merchant.refresh_floor3_light", "重生之冰"]
        p3 = _cfg(ctx, "shops.secret_merchant.plank3_refresh")
        if p3 and floor < 6 and L.holds(ctx, "板藤") >= int(p3.get("min_planks", 3)):
            # 有精二就能杀攻略组 BV1vt3M6jEqE 核心结论 3：3 株板藤 → 全买并持续刷新（4→8→12）；钱少刷 1 次就停
            if n >= 1 and cash < int(p3.get("poor_cash", 30)):
                return None, f"持 {L.holds(ctx, '板藤')} 株板藤，但只有 {cash} 锭（<{p3.get('poor_cash', 30)}）：刷 1 次就停", \
                    c13 + ["shops.secret_merchant.plank3_refresh", "有精二就能杀 BV1vt3M6jEqE"], cost
            cap = max(cap, int(p3.get("max_refresh", 3)))
            c13 = c13 + ["shops.secret_merchant.plank3_refresh", "有精二就能杀 BV1vt3M6jEqE"]
        if not using_saved and n + 1 == cap and _save_refresh_for_return(ctx, floor):
            return None, "本层计划会回这家黄店补腿，留一次刷新到回店时用", c13 + ["萧然Q BV1aGng6qEio 1:14:01"], cost
        if n >= cap:
            return None, f"{floor} 层已刷新 {n} 次（上限 {cap}）", c13, cost
        concepts = sum(1 for it in shop.items if L.item_category(it.name, ctx) == "concept")
        if shop.items and concepts * 2 >= len(shop.items):
            return None, "概念体型店不硬刷", c13, cost
        nt = _cfg(ctx, "shops.secret_merchant.shop_type_rules").get("natural_type") or {}
        if nt.get("no_refresh") and _shop_type(shop, ctx) == "自然物型":
            return None, "自然物型黄店不刷新（买种子 + 苔藓，里雪）", c13 + ["shops.secret_merchant.shop_type_rules",
                                                                 "里雪りあ BV1fL8d6eEx8"], cost
    else:
        late = _late_refresh(shop, page, ctx, cash) if floor >= 2 else None
        dx = _dianxun_refresh(shop, ctx) if floor >= 2 else ""
        mt_cfg = _multitrade_strange_refresh(shop, ctx, floor, cash)        # VOD-HX-EC-04 (scoped)
        hm_cfg = hammer_refresh_cfg(shop, ctx, floor)                     # BUG-YY-04 / VOD-YY-SH-01
        if floor <= 1:
            cap = int(L.pdget(ctx, "shops.strange_merchant.floor1_refresh_max", 1))
            if n >= cap:
                return None, f"一层绿店最多刷新 {cap} 次", ["R-SH-20"], cost
        elif hm_cfg is not None:
            nv = int((visit or {}).get("refreshes") or 0)
            mx = int(hm_cfg.get("max_refresh", 4))
            if nv >= mx:
                return None, f"持锈蚀的铁锤：这家诡意行商已刷 {nv} 次（上限 {mx}，VOD-YY-SH-01）", \
                    c13 + ["VOD-YY-SH-01", HAMMER_REFRESH_KEY], cost
            after = int(hm_cfg.get("min_cash_after", 8))
            if cash - cost < reserve + after:
                # the reserve still binds (R-SH-33 user 2026-11-11 17:20: money for a shop later on this floor)
                return None, (f"持锈蚀的铁锤：刷新 {cost} 锭后只剩 {cash - cost}（要留 {reserve} + 买半价货 {after}）"), \
                    c13 + ["VOD-YY-SH-01", HAMMER_REFRESH_KEY, "R-SH-04"], cost
            a = dataclasses.replace(a, cost={"ingots": int(cost)}, safety=Safety.COSTLY)
            return a, (f"货架上没有想买的，刷新（这家第 {nv + 1} 次，{cost} 锭）；持锈蚀的铁锤（半价）：每家诡意行商刷到 "
                       f"{mx} 次、钱花完（余余银 BV1npW16tEU5 2:29:57 刷 8/12/16/20 买空；BUG-YY-04 不再受「找金酒之杯 "
                       f"上限 3」限制）"), c13 + ["VOD-YY-SH-01", "BUG-YY-04", HAMMER_REFRESH_KEY,
                                              "余余银 BV1npW16tEU5 2:29:57", "R-SH-10"], cost
        elif late is not None and not any(L.same_name(it.name, t) for it in shop.items if not it.sell
                                          for t in late["left"]):
            # Zackrein / 萧然Q BV1aGng6qEio：后期钱多专门刷新找金酒之杯 / 薄行囊
            mx = int(late.get("max_refresh", 3))
            if n >= mx:
                return None, f"后期找{'、'.join(late['left'])}已刷 {n} 次（上限 {mx}）", \
                    c13 + ["shops.strange_merchant.late_refresh_targets"], cost
            c13 = c13 + ["shops.strange_merchant.late_refresh_targets", "Zackrein BV1aGng6qEio"]
        elif dx and n < 1:
            c13 = c13 + ["shops.strange_merchant.dianxun_targeting_wired", "里雪りあ BV1fL8d6eEx8"]
        elif mt_cfg is not None:
            mx = int(mt_cfg.get("max_refresh", 4))
            if n >= mx:
                return None, f"多边贸易{floor}层诡意行商已刷 {n} 次（上限 {mx}，VOD-HX-EC-04）", \
                    c13 + ["VOD-HX-EC-04", MT_STRANGE_REFRESH_KEY], cost
            c13 = c13 + ["VOD-HX-EC-04", MT_STRANGE_REFRESH_KEY, "青岛萌香 BV1aqWa66EUV 1:01:13",
                         "VOD-XL2-SHOP-02(其他分队仍不刷)"]
        elif cash < clear_cash(ctx)[1] or n >= 1:
            return None, f"绿店二层起只在钱很多（≥{clear_cash(ctx)[1]}）时刷 1 次 [推断]", ["R-SH-21", "R-SH-22"], cost
    if cash - cost < reserve + 8:
        return None, f"刷新 {cost} 锭后剩 {cash - cost}，不够留 {reserve} 锭再买一件 8 锭档", c13 + ["R-SH-04"], cost
    if cash < 30 and "MB-14" not in c13 and "shops.secret_merchant.plank3_refresh" not in c13 \
            and "shops.strange_merchant.late_refresh_targets" not in c13:
        # run 22 F3 (26 → 22 → 14 锭 on two refreshes that bought nothing): below 30 锭 a refresh leaves too little to
        # buy what it finds (guides: 没钱不刷; N16 already 40) — only the 板藤 / late-target rules may refresh poorer
        return None, f"只有 {cash} 锭（<30），刷新后买不起找到的东西 → 不刷", c13 + ["R-SH-04"], cost
    a = dataclasses.replace(a, cost={"ingots": int(cost)}, safety=Safety.COSTLY)
    note = ""
    if shop.kind == "strange" and "shops.strange_merchant.dianxun_targeting_wired" in c13:
        note = "；" + _dianxun_refresh(shop, ctx)
    elif shop.kind == "strange" and "shops.strange_merchant.late_refresh_targets" in c13:
        note = "；后期钱多，刷新找金酒之杯 / 薄行囊"
    elif shop.kind == "strange" and "VOD-HX-EC-04" in c13:
        note = (f"；多边贸易 {cash} 锭 ≥{mt_cfg.get('cash_min', 100)}：三到五层诡意行商清货可刷到 "
                f"{mt_cfg.get('max_refresh', 4)} 次（VOD-HX-EC-04 青岛萌香 1:01:13；其他分队按血狼不刷）")
    return a, f"货架上没有想买的，刷新（第 {n + 1} 次，{cost} 锭）{note}", c13 + ["R-SH-10"], cost


# ==========================================================================================================
# confirm dialogs
# ==========================================================================================================
def _core_name(s: str) -> str:
    return re.split(r"[(（]", s or "", maxsplit=1)[0].strip()


def _gap_confirm_short(data: dict, amount: Optional[int], current: Optional[int] = None) -> str:
    """GREEN-BUDGET-1204: '' when the confirmed amount still leaves the reserve the buy was planned with.  The balance
    on the dialog's top bar wins over the shelf-time count (ingots_before)."""
    before = current if current is not None else data.get("ingots_before")
    keep = int(data.get("keep_ingots", (data.get("gap") or {}).get("keep", 0)))
    if before is None or amount is None:
        return "无法核对买后是否足够预留" if keep else ""
    if int(before) - int(amount) < keep:
        return f"弹窗 {amount} 锭买后剩 {int(before) - int(amount)}，低于必要预留 {keep}"
    return ""


def decide_shop_confirm(page: Page, ctx: Ctx) -> Decision:
    return L.final_check(_decide_shop_confirm(page, ctx), page)


def _cancel_action(page: Page, xy: Optional[T.XY]) -> Optional[Action]:
    for a in page.actions:
        if a.kind == ActKind.CANCEL and re.search(r"算了|取消|cancel", a.label + a.target + a.script):
            return a
    if xy is not None:
        return L.mk_action(ActKind.CANCEL, "算了", xy, "ready 3", target="算了")
    if "cancel" in page.widgets:
        return Action(kind=ActKind.CANCEL, label="取消(cancel)", target="cancel", xy=page.widgets["cancel"],
                      script="cancel; ready 3")
    return None


def _decide_shop_confirm(page: Page, ctx: Ctx) -> Decision:
    sc: T.ShopConfirm = page.payload                    # type: ignore[assignment]
    if sc is None:
        return L.stop("确认弹窗没有解析出内容", "payload 缺失", ["H-07"])
    cancel = _cancel_action(page, sc.cancel_xy)
    p = L.pending_of(ctx, "buy", "sell")
    name = _core_name(sc.name)
    problem = None
    if p is None or p.kind != sc.op:
        problem = f"没有计划中的{'购买' if sc.op == 'buy' else '出售'}，却弹出了 {name} 的确认框"
    elif p.data.get("stage") == "confirmed":
        problem = f"已经点过{'确认购买' if sc.op == 'buy' else '确认出售'}，弹窗还在（不重复点）"
    elif not L.same_name(name, str(p.data.get("name") or p.target)):
        problem = f"弹窗商品 {name} 和计划的 {p.data.get('name')} 不一致"
    elif sc.amount is None or p.data.get("price") is None or int(sc.amount) != int(p.data["price"]):
        problem = f"弹窗金额 {sc.amount} 和货架价格 {p.data.get('price')} 不一致"
    elif sc.op == "buy" and L.forbidden_text_hit(name):
        problem = f"{name} 为禁拿项，取消购买"
    elif L.originite_like(name) or (sc.amount is None and (L.originite_like(sc.name) or L.originite_like(sc.desc))):
        # run 25 F3 (2026-11-13): 白模鱼 flavour 「源石侵染前的尾鳍搅动海洋」 tripped this; the cost was 「花费4锭」. With a
        # parsed 锭 cost only the item name counts; flavour / effect text is checked only when no 锭 cost was read
        problem = "弹窗内容涉及源石 / 合成玉 / 提货券"
    elif sc.op == "buy" and ("keep_ingots" in p.data or isinstance(p.data.get("gap"), dict)) and (
            short := _gap_confirm_short(p.data, sc.amount, getattr(page.hud, "ingots", None))):
        problem = short
    elif sc.op == "buy" and getattr(sc, "eligible", None) == 0 and not p.data.get("kettle") and (
            "新典训" in name or "招募券" in name or L.item_category(name, ctx) in ("dianxun", "ticket")):
        # LRG #23 / #29⑨: 「你有0名可以生效的干员」 → do not buy (run 7: 铁卫-新典训 with 机械师 already E2)
        problem = f"{name}：购买弹窗显示 0 名可以生效的干员，不买(#23/#29⑨)"
        if cancel is None:
            return L.stop(problem + "；也找不到“算了”。", problem, ["LRG-23", "R-SH-23", "H-07"], clear_pending=True)
        # 2026-11-13 (run 25 F1 step 0039): 「0 名可以生效」 is an expected answer, not a broken flow → the shop page
        # after 算了 goes on with the next item (flags.no_effect_<key> scores this one 0) instead of STOP
        return L.act(cancel, problem + "，点算了", ["LRG-23", "R-SH-23", "#29⑨"],
                     pending=Pending(kind="shop_abort", data={"why": problem, "no_effect": True, "name": name,
                                                              "ingots_before": p.data.get("ingots_before")}, ttl=2),
                     memo={"flags.no_effect_" + L.key(name): True}, expect=Expect(kinds=[PageKind.SHOP]))
    if problem is not None:
        if cancel is None:
            return L.stop(problem + "；也找不到“算了”。", problem, ["H-07", "R-SH-03"], clear_pending=True)
        return L.act(cancel, problem + "，点算了", ["H-07", "R-SH-03", "§6 buy/sell"],
                     pending=Pending(kind="shop_abort", data={"why": problem}, ttl=2),
                     expect=Expect(kinds=[PageKind.SHOP]))
    word = "确认购买" if sc.op == "buy" else "确认出售"
    a = L.find_action(page, ActKind.CONFIRM_TRADE)
    if a is None:
        if sc.ok_xy is None:
            return L.stop(f"弹窗里没有“{word}”", "无确认按钮", ["H-07"], clear_pending=True)
        a = L.mk_action(ActKind.CONFIRM_TRADE, word, sc.ok_xy, "ready 8", target=word, guards=[word])
    if sc.op == "buy":
        a = dataclasses.replace(a, cost={"ingots": int(sc.amount)}, safety=Safety.COSTLY)
    nd = dict(p.data, stage="confirmed")
    nd.setdefault("trade_id", f"{ctx.state.floor}|{ctx.step}|{sc.op}|{name}|{sc.amount}")
    delta = -int(sc.amount) if sc.op == "buy" else int(sc.amount)
    if sc.op == "sell" and p.data.get("sell3_before") == 2:
        delta += SELL3_BONUS                       # 多边贸易: this sale completes the node's 3 → +8 (CC-MB-02)
    memo = {}
    if RELIC_NAME_MEMO:
        # audit 2026-11-14 #2 (LRG #38): a bought collectible's NAME into st.relics (a sold one out); applied only when
        # the confirm tap is executed (state._apply_one 'relics_gain' / 'relics_loss')
        if sc.op == "buy" and L.item_category(name, ctx) in ("relic", "dianxun"):
            memo["relics_gain"] = name
        elif sc.op == "sell":
            memo["relics_loss"] = name
    gnote, gcites = "", []
    g = p.data.get("gap") if sc.op == "buy" else None
    if isinstance(g, dict):
        gcites = list(GAP_CITES)
        cur = getattr(page.hud, "ingots", None)
        cur = cur if cur is not None else p.data.get("ingots_before")
        if g.get("fill"):
            gnote = f"；补精二主C（{g.get('op')}）" + \
                (f"，买后剩 {int(cur) - int(sc.amount)} ≥ 必要预留 {g.get('keep', 0)}" if cur is not None else "")
        else:
            gnote = "；三层 Boss 仍欠精二主C（这件不能代替）"
    follow = [PageKind.SHOP]
    if sc.op == "buy" and name.endswith("-新典训"):
        follow.append(PageKind.SQUAD_PICK)
    return L.act(a, f"弹窗是 {name} {sc.amount} 锭，和计划一致，{word}{gnote}", ["R-SH-03", "§6 buy/sell"] + gcites,
                 pending=Pending(kind=p.kind, target=p.target, data=nd, ttl=2), memo=memo,
                 expect=Expect(kinds=follow, hud={"ingots": delta}))


RELIC_NAME_MEMO = True                       # module switch (audit 2026-11-14 #2)


# ==========================================================================================================
# investment (H-02): ONLY 算了 / 取消
# ==========================================================================================================
def decide_investment(page: Page, ctx: Ctx) -> Decision:
    return L.final_check(_decide_investment(page, ctx), page, ctx)


def _jinwu_active(ctx: Ctx, page: Page) -> Optional[dict]:
    """The 金乌 CIV-61 deposit in progress on this floor (opened from the shop, not done), else None.  bank_mode
    'guide' only (off / reserve never run the 金乌 deposit)."""
    if not BK.guide_mode(ctx):
        return None
    inv = JW.investment_rule(ctx.pd)
    if inv is None or JW._floor_now(ctx.state, page) != int(inv["floor"]):
        return None
    ds = JW.deposit_state(ctx.state, inv)
    if not ds.get("opened") or ds.get("done") or ds.get("gave_up"):
        return None
    return inv


def _decide_investment(page: Page, ctx: Ctx) -> Decision:
    inv = page.payload
    xy = getattr(inv, "leave_xy", None)
    a = _cancel_action(page, xy)
    cites = ["H-02", "R-SH-02", "R-SH-26", "C-02"]
    # bank_mode='reserve' (bfpilot.bank): the threshold session's step, or 算了 with the session closed
    if BK.mode(ctx) == "reserve":
        r = BK.decide_investment(page, ctx, a)
        if r is not None:
            return r
    # user 2026-11-11 20:00 金乌 wins (C-SH-09): 金乌 CIV-61 「六层存 30 锭」 — deposit only, 余额提取 never
    rule = _jinwu_active(ctx, page)
    if rule is not None:
        ds = dict(JW.deposit_state(ctx.state, rule))
        flag = f"flags.{JW.deposit_flag(rule)}"
        base, bal = ds.get("base"), getattr(inv, "balance", None)
        jc = ["JW-INV-01", "C-SH-09", JW.CITE]
        if isinstance(base, int) and isinstance(bal, int) and bal - base >= int(rule["amount"]):
            ds.update(done=True, deposited=bal - base)
            if a is None:
                return L.stop(f"金乌六层存款已完成（余额 {base} → {bal}），但找不到“算了”。请手动回商店（不要提取）。",
                              "存款完成，找不到算了", cites + jc, memo={flag: ds})
            return L.act(a, f"金乌 CIV-61 存款完成（余额 {base} → {bal}），点算了回商店；永不提取", cites + jc,
                         memo={flag: ds}, expect=Expect(kinds=[PageKind.SHOP]))
        taps = int(ds.get("deposit_taps") or 0)
        dxy = getattr(inv, "deposit_xy", None)
        if dxy is not None and taps < 2:
            ds["deposit_taps"] = taps + 1
            if isinstance(bal, int) and not isinstance(base, int):
                ds["base"] = bal
            xa = L.mk_action(ActKind.INVEST_DEPOSIT, f"金乌CIV-61 存{rule['amount']}锭: 点存款按钮", dxy, "ready 5",
                             target="存款按钮", rule="JW-INV-01")
            return L.act(xa, f"金乌 CIV-61「{rule['floor']}层存 {rule['amount']} 锭」（{JW.TAG}）：点存款，只存不取",
                         cites + jc, memo={flag: ds})
        ds["gave_up"] = True
        return L.stop(f"金乌 CIV-61：{rule['floor']}层要存 {JW.remaining_deposit(ctx.state, rule)} 锭进前瞻性投资（用户 "
                      f"11-11 20:00 金乌胜），但存款按钮读不到 / 已点两次没生效。请你手动存，**不要提取**，存完点算了回商店再继续。",
                      "金乌存款需要用户手动完成", cites + jc, memo={flag: ds})
    if a is None:
        return L.stop("误进了前瞻性投资页，但找不到“算了”。请手动返回商店（不要提取 / 投资）。",
                      "投资页只允许算了", cites)
    if not BK.guide_mode(ctx):
        return L.act(a, f"前瞻性投资：bank_mode={BK.mode(ctx)}，这里没有进行中的存取，点算了回商店", cites + ["BANK-RESERVE"],
                     expect=Expect(kinds=[PageKind.SHOP]))
    return L.act(a, "前瞻性投资：永不提取；只在金乌六层存款规则下存入（用户 11-11 20:00 金乌胜），现在不存，点算了回商店",
                 cites, expect=Expect(kinds=[PageKind.SHOP]))


def decide_investment_confirm(page: Page, ctx: Ctx) -> Decision:
    return L.final_check(_decide_investment_confirm(page, ctx), page, ctx)


def _decide_investment_confirm(page: Page, ctx: Ctx) -> Decision:
    ic = page.payload
    xy = getattr(ic, "cancel_xy", None)
    a = _cancel_action(page, xy)
    cites = ["H-02", "R-SH-02", "R-SH-26"]
    # bank_mode='reserve' (bfpilot.bank): confirm only what the dialog's own numbers allow, else 取消
    if BK.mode(ctx) == "reserve":
        r = BK.decide_investment(page, ctx, a)
        if r is not None:
            return r
    # user 2026-11-11 20:00 金乌 wins (C-SH-09): confirm a 投资 (deposit) dialog only for the 金乌 CIV-61 amount; a
    # 提取 dialog is always cancelled
    rule = _jinwu_active(ctx, page)
    if rule is not None and getattr(ic, "op", None) == "deposit":
        ds = dict(JW.deposit_state(ctx.state, rule))
        flag = f"flags.{JW.deposit_flag(rule)}"
        jc = ["JW-INV-01", "C-SH-09", JW.CITE]
        rem = JW.remaining_deposit(ctx.state, rule)
        amt, cxy = getattr(ic, "amount", None), getattr(ic, "confirm_xy", None)
        if isinstance(amt, int) and 0 < amt <= rem and cxy is not None:
            ds["deposited"] = int(ds.get("deposited") or 0) + amt
            xa = L.mk_action(ActKind.INVEST_DEPOSIT, f"金乌CIV-61 存{amt}锭: 确认", cxy, "ready 5", target="确认存款",
                             cost={"ingots": amt}, safety=Safety.COSTLY, rule="JW-INV-01")
            return L.act(xa, f"金乌 CIV-61 存 {amt} 锭（还差 {rem} 锭；{JW.TAG}）", cites + jc, memo={flag: ds},
                         expect=Expect(hud={"ingots": -amt}))
        ds["gave_up"] = True
        return L.stop(f"金乌 CIV-61：要存 {rem} 锭（用户 11-11 20:00 金乌胜），但这个存款框的金额 / 确认按钮读不清"
                      f"（{getattr(ic, 'text', '')[:40]}；存款框没录过）。请你手动存到 {rem} 锭，**不要提取**，然后回商店继续。",
                      "金乌存款框需要用户手动完成", cites + jc, memo={flag: ds})
    if a is None:
        return L.stop("出现了前瞻性投资的提取 / 投资确认框，但找不到“算了 / 取消”。请手动取消（不要确认）。",
                      "投资确认框只允许取消", cites)
    return L.act(a, "前瞻性投资确认框：永不确认提取 / 投资，点算了", cites)


# ==========================================================================================================
# seed planting
# ==========================================================================================================
def decide_seed_plant(page: Page, ctx: Ctx) -> Decision:
    return L.final_check(_decide_seed_plant(page, ctx), page)


def _plant_btn(page: Page, word: str, xy: Optional[T.XY], settle: str = "ready 3") -> Optional[Action]:
    a = L.find_action(page, ActKind.PLANT, contains=word)
    if a is None and xy is not None:
        a = L.mk_action(ActKind.PLANT, word, xy, settle, target=word)
    return a


def _decide_seed_plant(page: Page, ctx: Ctx) -> Decision:
    sp: T.SeedPlantPage = page.payload                 # type: ignore[assignment]
    if sp is None:
        return L.stop("种子培育页没有解析出内容", "payload 缺失", ["H-07"])
    cites = ["R-SH-12", "C-08"]
    p = L.pending_of(ctx, "plant")
    keep = bool(p.data.get("keep_one")) if p is not None and "keep_one" in p.data else _keep_one_seed(page, ctx)
    if sp.count is None:
        return L.stop("种子培育页读不到数量", "数量未知", ["H-07"])
    # 数量=n (库存k): k = the seeds held (integration v0.3, IT3-2; was read as 「left after planting」).  Evidence:
    # run 7 F2 shop 「持有种子2」 → 数量=2 (库存2), and pressing 最多 changed nothing (3× → loop block); run 7 F3 shop
    # 「当前持有 0」 → 数量=1 (库存0), 确认培育 changed nothing (3× → loop block); rogue7/0348 数量=1 (库存0) → the
    # user pressed 算了.  ark prints no 库存 when it cannot read it → the shown 数量 is all we know.
    total = sp.stock if sp.stock is not None else sp.count
    want = max(0, total - 1) if keep else total
    pend = Pending(kind="plant", data={"keep_one": keep, "want": want}, ttl=8)
    tried = dict(p.data) if p is not None else {}
    if tried.get("pressed") and tried.get("count_before") == sp.count and tried.get("pressed") != "确认培育":
        # the last 最多 / 加一 / 减一 did not move the number: never press it again (live run 7 F2)
        if 0 < sp.count <= total:
            want = sp.count
        else:
            return L.stop(f"种子培育页: 按了「{tried.get('pressed')}」数量还是 {sp.count}（库存 {sp.stock}），请看一下画面",
                          "seed count does not move", cites + ["H-07"])
    if want == 0:
        a = _cancel_action(page, sp.cancel_xy)
        if a is None:
            return L.stop("不种种子，但找不到“算了”", "无取消按钮", ["H-07"])
        why = f"没有种子可种（库存 {sp.stock}）" if total == 0 else "只有 1 颗种子，留着备呼吸的红苔"
        return L.act(a, why, cites, clear_pending=p is not None)
    if tried.get("pressed") == "确认培育" and tried.get("count_before") == sp.count \
            and tried.get("stock_before") == sp.stock:
        # 确认培育 changed nothing (live run 7 F3): leave instead of pressing it again.  Also when ark printed no
        # 库存 either time (verify 2026-11-11, LRG #24: 数量=1 with an unreadable 库存 pressed 确认培育 forever)
        a = _cancel_action(page, sp.cancel_xy)
        if a is None:
            return L.stop("确认培育后页面没变，也找不到“算了”", "seed confirm did not advance", cites + ["H-07"])
        return L.act(a, "确认培育后页面没有变化，不再重按：点算了离开", cites, clear_pending=True)
    if sp.count == want:
        a = _plant_btn(page, "确认培育", sp.confirm_xy, "ready 8")
        if a is None:
            return L.stop("找不到“确认培育”", "无确认按钮", ["H-07"])
        pend.data.update({"pressed": "确认培育", "count_before": sp.count, "stock_before": sp.stock})
        return L.act(a, f"种 {want} 颗种子" + ("（留 1 颗备呼吸的红苔）" if keep else "（全部种掉）"), cites,
                     pending=pend, expect=Expect(kinds=[PageKind.TRIVIAL, PageKind.SHOP]))
    if want == total:
        a, why, btn = _plant_btn(page, "最多", sp.max_xy), "数量调到最多", "最多"
    elif sp.count > want:
        a, why, btn = _plant_btn(page, "减一", sp.minus_xy), f"数量 {sp.count} → {want}（留 1 颗）", "减一"
    else:
        a, why, btn = _plant_btn(page, "加一", sp.plus_xy), f"数量 {sp.count} → {want}", "加一"
    if a is None:
        return L.stop("种子培育页找不到调数量的按钮", "无按钮", ["H-07"])
    pend.data.update({"pressed": btn, "count_before": sp.count, "stock_before": sp.stock})
    return L.act(a, why, cites, pending=pend, expect=Expect(kinds=[PageKind.SEED_PLANT]))

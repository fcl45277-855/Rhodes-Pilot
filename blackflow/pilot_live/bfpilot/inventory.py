"""bfpilot.inventory - the parts ledger: RunState.parts after shop trades, seed planting and shop entry.  Owner: F (state).

Live 2026-11-27 (session 20261127-101220, floor 2): five 枯苔藓球 sold (1627..1635), 涂装阿戈尔 / 标准引擎 / 小八界 / 血橙 /
坎诺特的触须 bought (1643..1651), two 种子 planted (1638), yet RunState.parts stayed the step-1595/1598 box read up to 1671
(two 报废假肢, the sold moss, the planted seeds).  The route therefore never saw the bought movers and the second shop
visit pressed 开始培育 for seeds that no longer existed (库存0 → 算了).

Sources, strongest first:
  1. a complete 零件箱 read (state._absorb_box / engine `ark parts`)            -> replaces the list (not here);
  2. a complete 售卖页 (every box item is listed with its sell price, the page shows at most 7: complete only when the
     number of listed items equals the HUD 零件箱N of the same frame, e.g. step 1636: 5 listed, 零件箱5/12)
                                                                                  -> replace_from_sell_tab();
  3. the seed page 「数量=n (库存k)」: k = the 种子 held                         -> seeds_held();
  4. a trade the shop policy has VERIFIED (cash moved by the price, +8 for the node's third sale) -> apply_trade(),
     idempotent per trade id (a WAIT re-check, a repeated frame or a re-applied memo never counts twice);
  5. a confirmed planting (确认培育 pressed, the shop page came back)            -> apply_plant(): the seeds leave, the
     results are unknown (每颗种子均有可能长成一个随机零件或襁褓生灵: 2 seeds → 1 part at step 1642, 零件箱 5→4);
  6. the HUD 零件箱N: never adds names by itself; a mismatch / an unknown result marks the ledger unsure, and the next
     map page reads the box once before planning (policy_nodes.parts_scan via flags.box_read_f<floor> = None).
A partial 售卖页 only raises per-name counts (filling unknown placeholders first); it never deletes.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Optional

from bfpilot import types as T
from bfpilot.types import PartEntry, RunState

UNKNOWN_PART = "未知零件"                 # placeholder: a box slot whose name is not known yet (seed result, entry gift)
LEDGER_IDS = "inv_applied"                # flags: ids of trades / plantings already in st.parts (bounded)
UNSURE = "inv_unsure"                     # flags: {"step", "why", "known", "box"} until a complete read
LEDGER_LOG = "inv_log"                    # flags: last ledger lines (evidence for the decisions log)
MAX_IDS = 60
MAX_LOG = 30
BOX_CATS = {"move": "加工品", "natural": "自然物", "concept": "概念体", "seed": "种子", "passive": "?"}
NOT_BOX_CATS = ("relic", "ticket", "dianxun")
INVENTORY_LEDGER_ON = True                # test switch


def _key(s: str) -> str:
    k = str(s or "").strip()
    for q in ("“", "”", "\"", "'", "「", "」", " "):
        k = k.replace(q, "")
    return k


def same_name(a: str, b: str) -> bool:
    """Exact, or one is a prefix of the other (OCR cuts names: 「若特的触须」 at step 1652 was 坎诺特的触须 ← not a prefix,
    so it stays unmatched and the ledger asks for a read instead of guessing)."""
    ka, kb = _key(a), _key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    short, long_ = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
    return len(short) >= 2 and long_.startswith(short)


def _find(parts: list, name: str) -> Optional[int]:
    for i, p in enumerate(parts):
        if _key(p.name) == _key(name):
            return i
    for i, p in enumerate(parts):
        if same_name(p.name, name):
            return i
    return None


def _log(st: RunState, line: str) -> str:
    lg = list(st.flags.get(LEDGER_LOG) or [])
    lg.append(f"{st.step}: {line}")
    st.flags[LEDGER_LOG] = lg[-MAX_LOG:]
    return line


def _seen_id(st: RunState, tid: str) -> bool:
    return tid in (st.flags.get(LEDGER_IDS) or [])


def _mark_id(st: RunState, tid: str) -> None:
    ids = list(st.flags.get(LEDGER_IDS) or [])
    ids.append(tid)
    st.flags[LEDGER_IDS] = ids[-MAX_IDS:]


def mark_unsure(st: RunState, why: str, step: int) -> list[str]:
    """The ledger can no longer be trusted as the whole box: policies see parts_partial, and the next map page reads the
    零件箱 once (box_read_f<floor> cleared; with `ark parts` the recheck flag)."""
    first = not st.flags.get(UNSURE)
    st.flags[UNSURE] = {"step": step, "why": why, "known": len(st.parts or []), "box": st.box_count}
    st.flags["parts_partial"] = True
    if first and isinstance(st.floor, int):
        st.flags.pop(f"box_read_f{st.floor}", None)
        st.flags[f"parts_recheck_f{st.floor}"] = True
        return [_log(st, f"零件清单不确定({why}): 已知 {len(st.parts or [])} 件 / 零件箱 {st.box_count} → 回地图先清点零件箱"
                         f"再规划路线")]
    return []


def clear_unsure(st: RunState, source: str) -> list[str]:
    if not st.flags.pop(UNSURE, None):
        return []
    return [_log(st, f"零件清单已由{source}校准")]


def placeholders(st: RunState) -> int:
    return sum(1 for p in st.parts or [] if p.name == UNKNOWN_PART)


def check_count(st: RunState, step: int, why: str) -> list[str]:
    """After a ledger event: unknown placeholders or a HUD 零件箱 count that disagrees → unsure."""
    n, box = len(st.parts or []), st.box_count
    if placeholders(st):
        return mark_unsure(st, f"{why}: {placeholders(st)} 件名字未知", step)
    if isinstance(box, int) and box != n:
        return mark_unsure(st, f"{why}: 记录 {n} 件 ≠ 零件箱 {box}", step)
    return []


def resolve_mover_overlap(st, items, hud):
    """A single duplicated card may straddle box pages. Require independent evidence of every copy."""
    from . import appraisal
    gain = st.flags.get("_mover_gain") or {}
    before = gain.get("names", [])
    if (not gain or st.flags.get(UNSURE) or st.flags.get("parts_partial")
            or not 0 <= st.step - gain["step"] < 6
            or any(d.page_kind != "trivial" for d in st.decisions if d.step > gain["step"])
            or before != [p.name for p in st.parts] or gain["count"] != len(before)
            or hud.box_cap != gain["cap"] or hud.box_count != len(before) + 1
            or len(items) != hud.box_count + 1 or not appraisal.number(gain["total"])
            or not appraisal.number(hud.appraisal)):
        return None
    expected = Counter(before + [gain["name"]])
    actual = Counter(n for n, _ in items)
    if expected - actual:
        return None
    extra = next(iter(actual - expected))
    prices = {value for n, value in items if n == extra}
    if extra not in T.MOVE_ITEMS or not expected[extra] or len(prices) != 1 or None in prices:
        return None
    rows = list(items)
    rows.remove((extra, prices.pop()))
    if ({v for n, v in rows if n == gain["name"]} != {hud.appraisal - gain["total"]}
            or not appraisal.reconcile(rows, hud.box_count, hud.appraisal)[2]):
        return None
    return rows


def same_box_crop(st, items, hud):
    """While inspecting one map, a shorter read must not erase a verified receipt."""
    from . import appraisal
    receipt = st.flags.get("part_receipt") or {}
    stamp = receipt.get("step")
    if (not items or not receipt.get("verified") or not stamp or st.flags.get(UNSURE) or st.flags.get("parts_partial")
            or not 0 <= st.step - stamp < 24 or receipt.get("total") != hud.appraisal
            or not appraisal.matches(st.parts, hud) or len(items) >= hud.box_count
            or any(p.seen_step != stamp for p in st.parts)
            or any(d.page_kind != "map" for d in st.decisions if d.step > stamp)
            or (st.flags.get("_last_go") or {}).get("step", 0) > stamp):
        return False
    previous = [(p.name, p.value) for p in st.parts]
    return (previous == [(p["name"], p["value"]) for p in receipt.get("items", [])]
            and Counter(n for n, _ in items) <= Counter(n for n, _ in previous)
            and Counter((n, v) for n, v in items if v is not None) <= Counter(previous))


def replace_unidentified_parts(st: RunState, parts: list[PartEntry]) -> None:
    """Box and sales identify names, not which copy of a mover was lost.

    Keep the multiset of panel readings when all copies remain. If a group
    shrinks, a survivor is identifiable only if every copy had the same count.
    A confirmed move has stronger evidence and is handled by state._item_used.
    """
    old: dict[str, list[Optional[int]]] = {}
    current: dict[str, list[PartEntry]] = {}
    for p in st.parts or []:
        name = _key(p.name)
        if name in T.MOVE_ITEMS:
            old.setdefault(name, []).append(p.uses_left)
    for p in parts:
        name = _key(p.name)
        if name in T.MOVE_ITEMS:
            current.setdefault(name, []).append(p)
    for name, uses in old.items():
        copies = current.get(name, [])
        if len(copies) < len(uses):
            if _key(st.loaded_item) == name:
                st.loaded_verified_step = None
                st.flags.pop("_loaded_mover", None)
            if copies and (None in uses or len(set(uses)) != 1):
                uses = [None] * len(copies)
                # A sale may leave a mix of seen_step values, without a new
                # box scan key. Invalidate the old panel scan only on loss.
                if st.floor is not None:
                    st.flags[f"parts_scan_f{st.floor}"] = False
        for p, left in zip(copies, uses):
            p.uses_left = left
    st.parts = parts


def apply_trade(st: RunState, ev: dict, step: int) -> list[str]:
    """ev = {"id", "op": 'buy'|'sell', "name", "category", "price", "shop": shop key, "verified": 'cash'|'arith'}."""
    if not INVENTORY_LEDGER_ON or not isinstance(ev, dict):
        return []
    tid = str(ev.get("id") or f"{ev.get('op')}|{ev.get('name')}|{ev.get('price')}|{ev.get('ingots_before')}")
    if _seen_id(st, tid):
        return []
    _mark_id(st, tid)
    op, name, cat = ev.get("op"), str(ev.get("name") or ""), str(ev.get("category") or "")
    parts = list(st.parts or [])
    notes: list[str] = []
    if op == "buy":
        if cat in NOT_BOX_CATS:
            return [_log(st, f"买 {name}: {cat} 不进零件箱，零件不变")]
        parts.append(PartEntry(name=name, category=BOX_CATS.get(cat, "?"), seen_step=step))
        st.parts = parts
        notes.append(_log(st, f"买 {name}({BOX_CATS.get(cat, '?')}) 成交({ev.get('verified', '?')}) → 零件 +1 = {len(parts)} 件"))
    elif op == "sell":
        i = _find(parts, name)
        if i is None and placeholders(st):
            i = _find(parts, UNKNOWN_PART)            # the sold item was one of the unnamed slots
        if i is None:
            notes.append(_log(st, f"卖 {name} 成交，但它不在已知零件里"))
            notes += mark_unsure(st, f"卖出的 {name} 不在记录里", step)
            return notes
        del parts[i]
        replace_unidentified_parts(st, parts)
        notes.append(_log(st, f"卖 {name} 成交({ev.get('verified', '?')}) → 零件 -1 = {len(parts)} 件"))
    else:
        return []
    notes += check_count(st, step, f"{'买' if op == 'buy' else '卖'} {name} 后")
    return notes


def apply_plant(st: RunState, ev: dict, step: int) -> list[str]:
    """ev = {"id", "count": seeds planted}.  The seeds leave; each may grow into a random part or a 襁褓生灵 (not a box
    item), so the results are UNKNOWN_PART placeholders sized by the HUD 零件箱 count when it is known."""
    if not INVENTORY_LEDGER_ON or not isinstance(ev, dict):
        return []
    tid = str(ev.get("id") or f"plant|{step}")
    if _seen_id(st, tid):
        return []
    _mark_id(st, tid)
    n = int(ev.get("count") or 0)
    parts = list(st.parts or [])
    gone = 0
    for _ in range(n):
        i = next((j for j, p in enumerate(parts) if "种子" in p.name), None)
        if i is None:
            break
        del parts[i]
        gone += 1
    grown = 0
    if isinstance(st.box_count, int) and st.box_count > len(parts):
        grown = min(n, st.box_count - len(parts))
        parts += [PartEntry(name=UNKNOWN_PART, seen_step=step) for _ in range(grown)]
    st.parts = parts
    notes = [_log(st, f"种下 {n} 颗种子: 种子 -{gone}, 长出 {grown} 件(名字未知) → {len(parts)} 件 / 零件箱 {st.box_count}")]
    if gone < n:
        notes += mark_unsure(st, f"种了 {n} 颗但只记得 {gone} 颗种子", step)
    notes += check_count(st, step, "种子培育后")
    return notes


def seeds_held(st: RunState, k: Optional[int], step: int) -> list[str]:
    """The seed page 「(库存k)」 is the number of 种子 held: make the ledger agree (removes stale seeds, adds missing)."""
    if not INVENTORY_LEDGER_ON or k is None or k < 0:
        return []
    parts = list(st.parts or [])
    have = [i for i, p in enumerate(parts) if "种子" in p.name]
    if len(have) == k:
        return []
    if len(have) > k:
        for i in sorted(have[k:], reverse=True):
            del parts[i]
    else:
        parts += [PartEntry(name="种子", category="种子", seen_step=step) for _ in range(k - len(have))]
    st.parts = parts
    return [_log(st, f"种子培育页 库存{k}: 记录的种子 {len(have)} → {k}")]


def entry_gift(st: RunState, box_before: Optional[int], step: int, *, multitrade: bool) -> list[str]:
    """Shop entry: the 零件箱 count rose (多边贸易 rc_squads node_into_reward scrap_G_08 = 枯苔藓球 on BATTLE_SHOP /
    SCRAP_SHOP nodes; seen live on both entries of the same 秘境行商: 9→10 at 1624→1625 and 1664→1666)."""
    if not INVENTORY_LEDGER_ON or not isinstance(box_before, int) or not isinstance(st.box_count, int):
        return []
    d = st.box_count - box_before
    if d <= 0:
        return []
    parts = list(st.parts or [])
    if multitrade and d == 1:
        parts.append(PartEntry(name="枯苔藓球", category="?", value=2, seen_step=step))
        st.parts = parts
        return [_log(st, f"进店 零件箱 {box_before}→{st.box_count}: 多边贸易进店送 枯苔藓球 +1 (node_into_reward scrap_G_08)")] \
            + check_count(st, step, "进店后")
    parts += [PartEntry(name=UNKNOWN_PART, seen_step=step) for _ in range(d)]
    st.parts = parts
    return [_log(st, f"进店 零件箱 {box_before}→{st.box_count}: +{d} 件名字未知")] + check_count(st, step, "进店后")


def _sell_names(shop: Any) -> list[str]:
    return [it.name for it in getattr(shop, "items", None) or [] if getattr(it, "sell", False) and it.name]


def replace_from_sell_tab(st: RunState, shop: Any, step: int) -> list[str]:
    """A 售卖页 frame: complete (listed == HUD 零件箱) → the exact list; partial → only raise per-name counts."""
    if not INVENTORY_LEDGER_ON or getattr(shop, "tab", "") != "sell":
        return []
    names = _sell_names(shop)
    box = st.box_count
    old = list(st.parts or [])
    if isinstance(box, int) and names and len(names) == box:
        pool = list(old)
        new = []
        for n in names:
            i = _find(pool, n)
            src = pool.pop(i) if i is not None else None
            new.append(PartEntry(name=n, category=src.category if src else "?", value=src.value if src else None,
                                 seen_step=step))
        if [p.name for p in new] == [p.name for p in old] and not st.flags.get(UNSURE):
            for p, q in zip(old, new):
                p.seen_step = step
            return []
        replace_unidentified_parts(st, new)
        st.flags["parts_partial"] = False
        gone = [p.name for p in pool]
        notes = [_log(st, f"售卖页完整({len(names)}/{box})校准零件: {len(old)} → {len(new)} 件"
                          + (f"，不在了: {'、'.join(gone)}" if gone else ""))]
        return notes + clear_unsure(st, "完整售卖页")
    counts: dict[str, int] = {}
    for n in names:
        counts[n] = counts.get(n, 0) + 1
    added = []
    parts = list(old)
    for n, c in counts.items():
        have = sum(1 for p in parts if same_name(p.name, n))
        for _ in range(c - have):
            j = _find(parts, UNKNOWN_PART)
            if j is not None:
                parts[j] = PartEntry(name=n, seen_step=step)
            else:
                parts.append(PartEntry(name=n, seen_step=step))
            added.append(n)
    if not added:
        return []
    st.parts = parts
    notes = [_log(st, f"售卖页(部分 {len(names)} 件)看到记录里没有的: {'、'.join(added)}")]
    return notes + check_count(st, step, "售卖页后")


def box_read_done(st: RunState, complete: bool) -> list[str]:
    """state._absorb_box / engine `ark parts`: a complete read is the whole box."""
    return clear_unsure(st, "零件箱清点") if complete else []

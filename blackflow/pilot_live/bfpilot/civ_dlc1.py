"""bfpilot.civ_dlc1 - 文明开化 DLC1 guide facts that need the floor planner (pure; no I/O, no policy imports).

Sources (full audio transcripts, 2026-12-03): 凉笙づ BV1zVse6ZE4Z (LS), 学集裁判09 BV1rMsa6WEhr (JD); notes
../knowledge/sources/文明开化_DLC1_凉笙与学集裁判09.md, coverage ../knowledge/sources/文明开化_DLC1_落地覆盖表.md.
The data-only parts of these guides are in policy_overlays/89t_vod_civ_dlc1.json (macro rules) and the 文明开化 profile.

What lives here: where a node kind CAN spawn, counted in steps from the floor's start cell, so an unknown cell
(未知的诡秘) outside every window of a wanted kind is not worth a blind step for it.
  F3: 狭路相逢 2–4, 先行一步 2–4 (LS 37:08「狭路和先行一步只会刷新在三层初始位置 2 到 4 步的距离内」; JD 17:47),
      秘境行商 3–6, 误入奇境 5–6 (JD 17:47; LS 38:46 confirms 5 / 6 steps for a 树洞)
  F4: 秘境行商 2–6, 误入奇境 5–8, 失与得 2–4 (JD 22:04)
  F1: unknown secrets are only 不期而遇 / 得偿所愿 / 秘境行商 / 险路小径; with ≥3 of them a 秘境行商 or a 险路小径 is
      very likely (LS 7:50–8:02; JD 9:04–9:20) — a likelihood, never «already found».
The route planner uses excluded_kinds for unknown-node valuation and merchant search.
Kinds without a documented window remain eligible. Confirmed nodes retain their observed identity.
"""
from __future__ import annotations

from typing import Any, Optional
from bfpilot.types import NodeKind as K

SQUAD = "文明开化"
CITES = {
    3: ["凉笙 BV1zVse6ZE4Z 37:08–37:20, 38:46–39:00", "学集裁判09 BV1rMsa6WEhr 17:47–17:57"],
    4: ["学集裁判09 BV1rMsa6WEhr 22:04–22:19"],
    1: ["凉笙 BV1zVse6ZE4Z 7:50–8:02", "学集裁判09 BV1rMsa6WEhr 9:04–9:20"],
}
# node policy keys (types.KIND_INFO policy_key) → inclusive step window from the floor's start cell
SPAWN_WINDOWS: dict[int, dict[str, tuple[int, int]]] = {
    3: {"narrow": (2, 4), "forward_step": (2, 4), "secret_merchant": (3, 6), "wonderland": (5, 6)},
    4: {"secret_merchant": (2, 6), "wonderland": (5, 8), "loss_gain": (2, 4)},
}
FLOOR1_UNKNOWN_KINDS = ("encounter", "wish", "secret_merchant", "path_exit")
FLOOR1_LIKELY_AT = 3


def _squad_names(ctx: Any) -> set:
    st = getattr(ctx, "state", None)
    v = getattr(ctx, "vars", None) or {}
    out = {str(x) for x in (getattr(st, "squad_name", None), v.get("squad"), v.get("squad_profile")) if x}
    return out | {x[:-2] for x in out if x.endswith("分队")}


def applies(ctx: Any) -> bool:
    return SQUAD in _squad_names(ctx)


def window(floor: Optional[int], key: str) -> Optional[tuple[int, int]]:
    return (SPAWN_WINDOWS.get(floor or 0) or {}).get(key)


def can_spawn(floor: Optional[int], key: str, steps: Optional[int]) -> Optional[bool]:
    """True / False when the guides give a window for this kind on this floor; None = no opinion."""
    w = window(floor, key)
    if w is None or not isinstance(steps, int) or isinstance(steps, bool):
        return None
    return w[0] <= steps <= w[1]


def possible_kinds(ctx: Any, floor: Optional[int], steps: Optional[int]) -> Optional[set]:
    """Windowed kinds that can still be at an unknown cell `steps` from the start (文明开化 only; None = no opinion).
    Kinds without a window on this floor are not listed and keep their usual value."""
    if not applies(ctx) or floor not in SPAWN_WINDOWS or not isinstance(steps, int) or isinstance(steps, bool):
        return None
    return {k for k, (lo, hi) in SPAWN_WINDOWS[floor].items() if lo <= steps <= hi}


def excluded_kinds(ctx: Any, floor: Optional[int], steps: Optional[int]) -> Optional[set]:
    """The windowed kinds that can NOT be at that distance (the complement of possible_kinds); None = no opinion."""
    ok = possible_kinds(ctx, floor, steps)
    if ok is None:
        return None
    return set(SPAWN_WINDOWS[floor]) - ok


def floor1_hint(ctx: Any, unknown_secrets: Optional[int]) -> Optional[str]:
    """Announcement for floor 1 (文明开化): with ≥3 未知的诡秘 a 秘境行商 or 险路小径 is very likely."""
    if not applies(ctx) or not isinstance(unknown_secrets, int) or unknown_secrets < FLOOR1_LIKELY_AT:
        return None
    return (f"一层有 {unknown_secrets} 个未知的诡秘：攻略认为出现黄店或险路小径的机会较高，"
            f"规划时留意，但没探明前不当已知（{'；'.join(CITES[1])}）")


def resident_moves(graph, visible, memory):
    """Possible next cells over observed links, before the player's next landing (LS 23:01)."""
    excluded = {K.SECRET_SHOP, K.STRANGE_SHOP, K.NARROW, K.PATH_EXIT, K.DEAD_END, K.SETTLEMENT,
                K.PASSAGE, K.FATE, K.BOSS, K.BOSS_UNSEEN, K.EXIT_UNSEEN}
    visited = set(memory.visited_order)
    return {r: {c for c in graph.adj.get(r, ()) if c in graph.nodes and c not in visible and c != graph.player
                and graph.nodes[c].kind not in excluded and c not in visited
                and (not graph.nodes[c].visited or c == memory.start_cell)}
            for r in visible}


def resident_first_step(graph, moves):
    """Favor an otherwise productive first stop that leaves a resident one valuable destination."""
    bonus = {}
    for cells in moves.values():
        good = {c for c in cells if graph.nodes[c].kind == K.LOOKOUT or graph.nodes[c].badge == "橡果"}
        if len(cells) == 2 and len(good) == 1:
            other = next(iter(cells - good))
            destination = next(iter(good))
            bonus[other] = bonus.get(other, 0) + 8
            bonus[destination] = bonus.get(destination, 0) - 8
    return bonus


def early_events(memory):
    """How many ordinary encounters have already been taken before developing on the main F4 map."""
    count = 0
    for c in memory.visited_order:
        node = memory.nodes.get(f"{c[0]},{c[1]}")
        if node is None:
            continue
        if node.kind in (K.SETTLEMENT, K.WONDERLAND, K.NARROW, K.SECRET_SHOP, K.STRANGE_SHOP):
            return None
        if node.kind == K.ENCOUNTER and (not node.detail or node.detail.name in ("", "不期而遇", "未知", "?")):
            count += 1
    return count

"""bfpilot.route - floor anchor, floor graph, item ranges, route planner, next hop, explain (DESIGN §7).

Owner: implementer B.  Pure and deterministic: no I/O, no ark calls, no policy imports.  Everything a
policy needs from the planner is in the DESIGN §7.8 API below, plus three helpers that return the
(choice, reason, citations) triple every pilot decision carries:

    choose_anchor(view, mem)            -> (Anchor | None, reason, cites)
    choose_plan(g, req)                 -> (RoutePlan, reason, cites)
    choose_hop(g, plan, view, ...)      -> (Hop | None, reason, cites)

Coordinates (see types.py): Rel = (dx, dy) from the player, dy down-positive; Cell = (c, r) on the floor,
cell = anchor.player_cell + rel.

Movement model (DESIGN §7.3):
  * walking costs 1 AP per cell entered (an unvisited 羽瞰点 costs 0 net when req.lookout_refund, R-F-60);
    every intermediate cell must be passable (EMPTY / CLEARING / LOOKOUT / visited non-shop) and not
    impassable (兽头 badge, req.impassable);
  * any move needs at least 1 AP at the moment it starts (0 AP = forced hunt, R-F-12; 喷气背包 can't be
    used at 0 AP either, R-F-51);
  * an item jump ignores edges, costs spec.ap_cost, adds spec.ap_bonus, consumes one use and carries
    req.item_use_cost[name].

Planner details beyond §7.4 (documented in notes/ark_requests_B.md):
  * req.values[c] > 0 makes c a goal.  A content cell with value <= 0 (or missing) is not a goal, but it
    is NOT forbidden either: the plan may enter it as a corridor when that is the only way on ("transit",
    Leg.purpose='reposition'), adding its value, so a negative value works as a penalty.  To keep the
    planner out of a cell (skip-battles, H-06 settlements …) it must be in req.forbidden;
  * forbidden cells are never entered and never walked through;
  * stops visited earlier in the plan become passable for later walk legs (except shops, doors, exits);
  * 曲折密道 without config.doors_teleport: a valued door is a stop that ends the plan prefix (the teleport
    lands somewhere the plan can't follow), so only a hunt end can follow it; with doors_teleport the door
    pair is a free passage inside walking (walk into one door, continue from the other);
  * walk legs may also end on an empty cell next to a target that only a short-range item can reach from
    there (walk next to the boss, then 标准引擎 in: R-F-23);
  * passable cells with value > 0 that a walk leg crosses (e.g. a 羽瞰点) are collected on the way;
  * item "reposition" jumps to empty/passable cells, only for range-limited items (chebyshev / manhattan /
    cross / line); an 'any' item can always jump straight to the useful cell instead;
  * the exit leg does not count towards req.max_legs (max_legs bounds the visits).

v0.3 extensions (squad profiles 文明开化 / 多边贸易 / 通用; all optional, read with getattr so a plain PlanRequest
plans exactly as before).  `MapPlanRequest` below carries them:
  * hunt_zero_ap      — a hunt end (追猎) only after the AP is spent to exactly 0 on node visits (the hunt is what
                        happens when the AP runs out; the 「直接耗尽行动力」 button is never planned, H-03 / R-F-33);
  * hunt_last_kinds   — with hunt_zero_ap: the leg that spends the last AP must VISIT one of these kinds
                        (CIV-82 「最后一火进作战」); shops are never the last stop (R-F-13);
  * hunt_requires     — cells that must be visited before a hunt end (CIV-26: Ⅳ 线二层先拿谒日之祈);
  * ap_bonus_cells    — AP gained after entering a cell (实托邦 理想源: walk −1, win +2 → CC-07 / CIV-83);
  * visit_exits       — exit-kind cells that are ordinary stops (险路尽头 visited only for 谒日之祈, CC-05);
  * last_only         — cells that may only be the very last visit, at AP 0, before a hunt (大红按钮, CIV-53);
  * region / region_entry_min_ap — a fly-only region (熄日余径, CC-08): a leg from outside into it needs at
                        least that much AP in hand when it starts (「留 3–4 火给右边」), and once inside no visit
                        leg leaves it again (「先左后右」).  Integration v0.3 (IT3-8): 「只能飞进」 is enforced —
                        a walk from outside never enters or crosses a region cell (only an item leg flies in);
  * gated             — {cell: gate cells}: the cell is entered (visited or walked through) only after one of
                        its gate cells was visited (储藏室 实托邦, M-22: shops after the 理想源).  IT3-8: the
                        shops used to be forbidden outright, so a floor whose exit lay behind a shop had no route.
  * no_item_into      — cells an item leg may not land on (route_nodes 2026-11-11, 金乌 BV1AfKw6AEft: holding
                        白模鸟 / 涂装黎博利, an item hop into an ordinary fight triggers and wastes the concept; walking
                        in is fine, the boss / exits are finishes and never listed);
  * last_use_free     — item names whose LAST remaining use costs 0 AP (藏品「果腹」, 糯米没有球 BV1EWxd6sEVn).
  * item_only_into    — cells entered ONLY by an item leg: never a walk destination, never crossed by a walk
                        (route_nodes chunk 5: 丛林法则 with an 攻速概念体 and the user's opt-in, 道爷 P32 /
                        不想上班456 — walking in would fight it without the +140% attack speed).
  * walk_penalty      — {cell: score} charged each time a leg enters the cell (every cell of a walk path, the landing
                        cell of an item leg); walks prefer the equal-AP path that enters fewer of them (route_nodes
                        chunk 6, 金乌 BV1L3hG6GEkA P11: 黑流地脉 晚期 「途经受实托邦影响的节点时护盾 −1」).  Once a
                        cell of walk_penalty_clear (the 理想源) was visited earlier in the plan the charge stops
                        (「破坏区域内理想源节点后，将消除此实托邦的影响」); walk_penalty_note names the cost (护盾).
  * negative ap_bonus_cells — an expected AP loss after the cell (chunk 6: 漏猎犬 from N14, 金乌 P20/P25); such a
                        leg is only taken when at least 1 AP is left after it (0 AP = forced hunt, R-F-12).
  * safe_exits        — R-F-90 / LRG #43 (user 2026-11-11 20:20 「没说就要避免 … 通过计算找到不触发追猎且收益最高的路线」):
                        the SCREEN-CONFIRMED exits (险路尽头 / 险路小径 / boss shown as such).  When set and no hunt is
                        allowed (allow_no_exit False), every state of a plan — after every leg, including a leg into
                        an exit the floor template only names under an unrevealed label — must still reach one of
                        them with the AP left (walking costs 1 AP per cell entered, no AP from unknown nodes, plus
                        the carried move items).  A template exit is thus an optional upside, never the only way
                        out.  When even the start cannot reach one, the constraint is dropped (plan.notes says so;
                        safe_start() tells the policy).
  * visit_expels      — LRG #96 (run 25 F5): {cell: cells} visiting the cell removes those cells from the floor (打据点
                        驱逐全部流窜居民, R-F-80①): they are no visit target afterwards.  A gate of the same cell made only of
                        the cells it removes is an ORDER (「先打流窜居民再打据点」 when both fit), not a prerequisite — the
                        cell may be entered first, the removed cells are then gone (before: a 据点 next to the start was
                        unplannable whenever the resident was out of reach).
  * start_landing     — LRG #96: the start cell is a reposition landing like any passable cell (walk into a dead-end
                        据点 next to the start, walk back onto the start cell, then an item from there).  The policy sets
                        it False when the player stands on a cell that stays a stop (visited shop / 应急助力 / door).
"""
from __future__ import annotations

import heapq
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Optional

from bfpilot import types as T
from bfpilot.types import (Anchor, Cell, CarriedItem, ExitGoal, ExitInfo, FloorGraph, FloorMemory, GNode,
                           GridMap, Hop, Leg, MapView, MoveItemSpec, NodeKind, PlanRequest, RoutePlan, XY)

K = NodeKind

__all__ = [
    "anchor_view", "build_graph", "walk_paths", "direct_walk_ok", "in_item_range", "item_targets", "plan",
    "next_hop", "cell_xy", "locate_player", "explain",
    "choose_anchor", "choose_plan", "choose_hop",
    "memory_shift", "view_exit_cells", "rel_of", "cell_of", "walk_need", "unrestricted_steps",
    "MapPlanRequest", "visit_count", "unrevealed_cells", "penalty_hits", "safe_start", "replay",
]


@dataclass(frozen=True)
class GrowthBudget:
    """生逝 forecast in ingots and appraisal units. A leg is one move, regardless of distance or AP."""
    copies: int
    cash: int
    reserve: int
    ingot_value: float
    sale_factor: float

    def move(self, cash, mode):
        paid = min(self.copies, cash)
        spec = T.MOVE_ITEMS.get(mode)
        # Count only guaranteed receipts. Charge before an item payout when ordering is unknown.
        after = cash - paid + (spec.ingot_bonus if spec else 0)
        return after, paid

    def score(self, before, after, paid, productive, prayer_pending=True):
        # Account for all moves, but do not award profit for an otherwise pointless reposition.
        appraisal = 3 * paid * self.sale_factor
        net = appraisal - paid
        reserve_loss = max(0, self.reserve - after) - max(0, self.reserve - before) if prayer_pending else 0
        return ((net if productive else min(0, net)) - reserve_loss) * self.ingot_value

    @staticmethod
    def policy_toll(req, seen, path, cash=None):
        """改良 taxes each affected cell crossed. Empty-cell route penalties are only planning weights."""
        if getattr(req, "walk_penalty_note", None) != "源石锭" or cash == 0 or not req.walk_penalty_clear.isdisjoint(seen):
            return 0
        taxed = req.walk_penalty_clearable if req.walk_penalty_clearable is not None else req.walk_penalty
        amount = req.walk_penalty_amount * sum(cell in taxed for cell in path)
        return amount if cash is None else min(cash, amount)


@dataclass
class MapPlanRequest(PlanRequest):
    """PlanRequest + the v0.3 options (module docstring).  dataclasses.replace() keeps them."""
    hunt_zero_ap: bool = False
    black_pond: bool = False
    hunt_last_kinds: Optional[frozenset] = None
    hunt_requires: frozenset = field(default_factory=frozenset)
    ap_bonus_cells: dict = field(default_factory=dict)
    visit_exits: frozenset = field(default_factory=frozenset)
    last_only: frozenset = field(default_factory=frozenset)
    walk_after: frozenset = field(default_factory=frozenset)   # WIN-EV-BUTTON: after a visit here only walk legs
    region: frozenset = field(default_factory=frozenset)
    region_entry_min_ap: int = 0
    gated: dict = field(default_factory=dict)
    no_item_into: frozenset = field(default_factory=frozenset)
    last_use_free: frozenset = field(default_factory=frozenset)
    item_only_into: frozenset = field(default_factory=frozenset)
    revisit_penalty: float = 0.0
    traversed_cells: frozenset = field(default_factory=frozenset)
    permanent_walk_penalty: dict = field(default_factory=dict)
    walk_penalty: dict = field(default_factory=dict)
    walk_penalty_clear: frozenset = field(default_factory=frozenset)
    walk_penalty_clearable: Optional[frozenset] = None   # cells a cleared 理想源 frees (None = all; 2026-11-13)
    walk_penalty_note: str = ""
    walk_penalty_amount: int = 1                        # v10 UT-09: units lost per affected node (改良 2 锭)
    arrive_ap_min: dict = field(default_factory=dict)   # v10 R3-2: {cell: AP that should be left on arrival} (else ×0.5)
    safe_exits: Optional[frozenset] = None              # R-F-90 / LRG #43 (None = no constraint)
    optional_legs: tuple = ()  # F2 carry preference before/after pairs for model comparison
    item_entry: dict = field(default_factory=dict)      # macroplan: {cell: [(part, bonus, once)]} item leg INTO cell fires a passive part
    item_min_value: dict = field(default_factory=dict)  # macroplan: {item name: min gross value of a non-exit leg} (结构性原理)
    reserve_leg_names: frozenset = field(default_factory=frozenset)
    last_leg_value: float = 0.0
    item_gain_value: dict = field(default_factory=dict) # macroplan: {item name: value gained per use} (触须 +4锭 …)
    convert_value: dict = field(default_factory=dict)   # macroplan: {item name: {cell: extra value}} (坎诺特特快: 不期 → 诡意行商)
    item_never: dict = field(default_factory=dict)      # macroplan: {item name: cells a non-exit leg of it never lands on}
    item_strict_region: frozenset = field(default_factory=frozenset)  # GAP-MJ2-03: items whose min value / never_into also hold in the 余径 region
    visit_expels: dict = field(default_factory=dict)    # LRG #96: {cell: cells} visiting cell removes them (据点 → 居民)
    start_landing: bool = True                          # LRG #96: walk back onto the start cell, then an item
    growth: Optional[GrowthBudget] = None
    visit_before: tuple = ()    # (earlier node kind, later node kind), used only on otherwise equal routes
    resident_first_step: dict = field(default_factory=dict)
    early_encounters: Optional[int] = None
    ordinary_encounters: frozenset = field(default_factory=frozenset)
    development_cells: frozenset = field(default_factory=frozenset)
    mining_entry_adjustment: dict = field(default_factory=dict)
    preferred_after: dict = field(default_factory=dict)  # soft guide order, no overlap with prerequisites
    verified_flights: frozenset = field(default_factory=frozenset)  # spare jumps, with one final hop protected
    blind_flights: frozenset = field(default_factory=frozenset)
    shared_boss_reserve: frozenset = field(default_factory=frozenset)  # retain one use across these item indices


SHOP_KINDS_R = frozenset({K.STRANGE_SHOP, K.SECRET_SHOP})


def _ext(req: PlanRequest, name: str, default):
    v = getattr(req, name, default)
    return default if v is None and default is not None else v


def visit_count(rp: RoutePlan) -> int:
    """Valued visits of a plan (CC-MB-06 hunt_extra_nodes = hunt plan visits − exit plan visits)."""
    return sum(1 for lg in rp.legs if lg.purpose == "visit" and lg.value > 0)


def unrevealed_cells(g: FloorGraph) -> list[Cell]:
    """Cells whose content is still hidden (未知的诡秘 / 未知的凶戾 / 未知节点 / ？), not visited (CC-GN-08)."""
    return [c for c, gn in sorted(g.nodes.items())
            if not gn.visited and gn.kind in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS, K.UNREAD, K.UNSEEN)]

# ----------------------------------------------------------------------------------------------------------
# constants
# ----------------------------------------------------------------------------------------------------------
FIT_CONFIDENCE = {"吻合": 1.0, "基本吻合": 0.7}
REANCHOR_RANGE = 8                       # shifts tried in [-8, 8]^2 (§7.1)
ANCHOR_FIT_MEMORY_ON = True              # test switch: run 29 F3 — floor size at least covers the remembered nodes
ANCHOR_TEMPLATE_ME_ON = True             # test switch: ark #64 （手动操作偏好） → template anchor directly
NO_NODE = "·"
UNKNOWN_KINDS = frozenset({K.UNSEEN, K.EXIT_UNSEEN, K.BOSS_UNSEEN})
VAGUE_KINDS = frozenset({K.UNSEEN, K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS, K.UNREAD})   # may turn into anything
WALK_THROUGH_KINDS = frozenset({K.EMPTY, K.CLEARING, K.PLAYER, K.LOOKOUT})
# visited cells of these kinds stay stops (entering them again opens a page / teleports)
STAY_STOP_KINDS = frozenset({K.STRANGE_SHOP, K.SECRET_SHOP, K.EMERGENCY_AID, K.PASSAGE})
# live 2026-11-27 (floor 2, steps 1653/1654): standing on the visited 秘境行商(2,1) made it a ★ cell (PLAYER: passable),
# so the plan 「先行一步(2,0) → (2,1)→(2,2)」 walked back THROUGH the shop as a plain step; the game re-opens a shop on
# every entry (step 1666).  The start cell of these kinds stays a stop for later legs (a corridor when its value is 0).
# Doors are excluded: their teleport is modelled by the door pair (doors_teleport).
START_STOP_KINDS = frozenset({K.STRANGE_SHOP, K.SECRET_SHOP, K.EMERGENCY_AID})
START_STOP_ON = True                     # test switch
BLOCK_BADGES = frozenset({"兽头"})       # roaming 居民: blocks walking and forces a fight (§7.2)
# VOD handover 2026-11-14 (benchmark run 25 F5, user 11-13 21:30 「63 锭…却不进诡意行商」): R-F-90's guaranteed-exit
# check (safe_from) refused every paired 曲折密道 while the plan's own walks teleport through it (config.doors_teleport,
# G13; run 25 F5 went 曲折密道(2,1) → (8,2) live).  So a 诡意行商 next to the start whose only way back to the boss was the
# door pair could never be planned.  On: a paired door counts as the teleport in safe_from too.  Old tests patch it off.
SAFE_THROUGH_DOORS = True
COMPUTED_XY_KINDS = frozenset({K.EMPTY, K.CLEARING})
REPOSITION_PATTERNS = frozenset({"chebyshev", "manhattan", "cross", "line"})

# label priority when several sources name the same cell (§7.2): node list > visible grid > memory > floor
_P_FLOOR, _P_MEMORY, _P_MAPSCAN, _P_GRID, _P_LIST = 1, 2, 3, 4, 5

_EPS = 1e-9
_GONE = "#gone"          # LRG #96: seen-marker (_GONE, cell) = the cell left the floor (visit_expels)


# ----------------------------------------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------------------------------------
def cell_of(anchor: Anchor, rel: tuple[int, int]) -> Cell:
    """Rel (from the player) -> absolute cell."""
    return (anchor.player_cell[0] + rel[0], anchor.player_cell[1] + rel[1])


def rel_of(anchor: Anchor, cell: Cell) -> tuple[int, int]:
    """Absolute cell -> Rel from the player."""
    return (cell[0] - anchor.player_cell[0], cell[1] - anchor.player_cell[1])


def _kind(label: str) -> NodeKind:
    return T.node_kind(label)


def _is_exit_kind(kind: NodeKind) -> bool:
    return T.KIND_INFO[kind].exit


def _item_spec(name: str) -> Optional[MoveItemSpec]:
    return T.MOVE_ITEMS.get(T.MOVE_ITEM_ALIASES.get(name, name))


def _label_of(g: FloorGraph, cell: Cell) -> str:
    gn = g.nodes.get(cell)
    if gn is None:
        return "?"
    if gn.kind == K.PLAYER:
        return gn.label if start_is_stop(g) else "我"
    return gn.label


def start_is_stop(g: FloorGraph) -> bool:
    """The player stands on a visited shop / 应急助力 (START_STOP_KINDS): walking back onto it opens it again."""
    gn = g.nodes.get(g.player)
    return bool(START_STOP_ON and gn is not None and gn.kind == K.PLAYER and _kind(gn.label) in START_STOP_KINDS)


def _fmt_cell(g: FloorGraph, cell: Cell) -> str:
    return f"{_label_of(g, cell)}({cell[0]},{cell[1]})"


def _panel_open(view: MapView) -> bool:
    return view.selected is not None or view.panel_covers_map or view.move_panel is not None


# ----------------------------------------------------------------------------------------------------------
# 7.1 anchor
# ----------------------------------------------------------------------------------------------------------
def _template_anchor(view: MapView) -> tuple[Optional[Anchor], str]:
    me = getattr(view, "template_me", None)
    if ANCHOR_TEMPLATE_ME_ON and me is not None and view.template_fit in FIT_CONFIDENCE \
            and view.floor_rows is not None and view.floor_cols is not None:
        # ark #64: the player's layout cell (col, row) is given → no shift-matching.  On the 熄日余径 side block the
        # column is outside the layout (≥ cols): the frame widens so the block's cells stay addressable.
        cx, cy = int(me[0]), int(me[1])
        a = Anchor(player_cell=(cx, cy), rows=max(view.floor_rows, cy + 1), cols=max(view.floor_cols, cx + 1),
                   method="template", confidence=FIT_CONFIDENCE[view.template_fit])
        return a, f"版型 {view.template or '?'} {view.template_fit}: ark 给了我的版型格子 {a.player_cell}"
    fg = view.floor_grid
    if fg is None or not fg.cells:
        return None, "没有整层地图"
    if view.template_fit not in FIT_CONFIDENCE:
        return None, f"版型对不上({view.template_fit or '还对不出'})"
    width = fg.cols[1] - fg.cols[0] + 1
    height = fg.rows[1] - fg.rows[0] + 1
    if view.floor_cols is not None and width != view.floor_cols:
        return None, f"整层地图宽 {width} ≠ 本层 {view.floor_cols} 列"
    if view.floor_rows is not None and height != view.floor_rows:
        return None, f"整层地图高 {height} ≠ 本层 {view.floor_rows} 行"
    pc = (-fg.cols[0], -fg.rows[0])
    a = Anchor(player_cell=pc, rows=view.floor_rows if view.floor_rows is not None else height,
               cols=view.floor_cols if view.floor_cols is not None else width,
               method="template", confidence=FIT_CONFIDENCE[view.template_fit])
    return a, f"版型 {view.template or '?'} {view.template_fit}: 我在 {pc}"


def _compatible(view_kind: NodeKind, mem_kind: NodeKind) -> Optional[bool]:
    """True = match, False = contradiction, None = neutral (one side may have changed / been revealed)."""
    if view_kind == mem_kind:
        return True
    if view_kind in VAGUE_KINDS or mem_kind in VAGUE_KINDS:
        return None
    if view_kind == K.EMPTY or mem_kind == K.EMPTY or K.PLAYER in (view_kind, mem_kind):
        return None          # a visited node may be drawn as ○; the player's own cell is ★
    if _is_exit_kind(view_kind) and _is_exit_kind(mem_kind):
        return None
    return False


def _match_shift(view_cells: dict[tuple[int, int], str], mem_cells: dict[Cell, NodeKind],
                 rows: Optional[int], cols: Optional[int], prefer: Optional[Cell]
                 ) -> tuple[Optional[Cell], int, int, int]:
    """Best player cell for the labelled view cells against memory: (cell, matches, labelled, runner_up)."""
    labelled = [(rel, _kind(lab)) for rel, lab in sorted(view_cells.items())
                if lab and lab != NO_NODE and _kind(lab) not in (K.EMPTY, K.PLAYER)]
    occupied = [rel for rel, lab in sorted(view_cells.items()) if lab and lab != NO_NODE]
    if not labelled:
        return None, 0, 0, 0
    best = None
    scored = []
    for sx in range(-REANCHOR_RANGE, REANCHOR_RANGE + 1):
        for sy in range(-REANCHOR_RANGE, REANCHOR_RANGE + 1):
            if cols is not None and rows is not None:
                if any(not (0 <= sx + dx < cols and 0 <= sy + dy < rows) for dx, dy in occupied):
                    continue
            matches = mismatches = 0
            for (dx, dy), vk in labelled:
                mk = mem_cells.get((sx + dx, sy + dy))
                if mk is None:
                    continue
                c = _compatible(vk, mk)
                if c is True:
                    matches += 1
                elif c is False:
                    mismatches += 1
            occ = sum(1 for dx, dy in occupied if (sx + dx, sy + dy) in mem_cells)
            dist = abs(sx - prefer[0]) + abs(sy - prefer[1]) if prefer is not None else 0
            scored.append(((matches - 2 * mismatches, occ, -dist, -sx, -sy), (sx, sy), matches))
    if not scored:
        return None, 0, len(labelled), 0
    scored.sort(reverse=True)
    best = scored[0]
    runner = scored[1][0][0] if len(scored) > 1 else -99
    return best[1], best[2], len(labelled), runner


REANCHOR_NODE_LIST = True                    # module switch (LRG #93)


def _reanchor_cells(view: MapView) -> dict:
    """The visible grid plus the node list's cells of THIS view (LRG #93, run 25 F3 raw 0296: the grid held one row,
    the node list four more labelled cells with exact offsets; matching the grid alone put the player on a look-alike
    row three cells away → 「没有可行路线」 with the boss two steps off)."""
    cells = dict(view.grid.cells) if view.grid is not None else {}
    if not REANCHOR_NODE_LIST:
        return cells
    for n in view.nodes or []:
        if (n.source or "view") == "view" and n.rel is not None and n.label and tuple(n.rel) not in cells:
            cells[tuple(n.rel)] = n.label
    return cells


def anchor_view(view: MapView, mem: Optional[FloorMemory]) -> Optional[Anchor]:
    """Where the player is on the floor (§7.1): template > re-anchor against memory > start frame."""
    return _anchor(view, mem)[0]


def _anchor(view: MapView, mem: Optional[FloorMemory]) -> tuple[Optional[Anchor], str]:
    if view.marker_missing or (view.player_xy is None and view.grid is None):
        return None, "没找到当前位置标记(地图节点只有名字和坐标)"
    a, why = _template_anchor(view)
    if a is not None:
        return a, why
    if view.grid is None or not view.grid.cells:
        return None, f"{why}; 也没有可见网格"
    if mem is not None and mem.nodes:
        mem_cells = {T.key_cell(k): m.kind for k, m in mem.nodes.items()}
        rows, cols = mem.rows, mem.cols
        if ANCHOR_FIT_MEMORY_ON and mem_cells:
            # run 29 F3 (2026-11-14): the mapscan memory spans 11 columns (x 0..10) but floor_cols said 7 → every
            # shift put the view outside 5×7 → 「和记忆对不上(匹配 0/24)」 although shift (1,3) matched every cell.
            # The floor is at least as big as the nodes it remembers.
            if cols is not None:
                cols = max(cols, max(c[0] for c in mem_cells) + 1)
            if rows is not None:
                rows = max(rows, max(c[1] for c in mem_cells) + 1)
        cell, matches, n, runner = _match_shift(_reanchor_cells(view), mem_cells, rows, cols, mem.player_cell)
        need = min(3, n)
        if cell is None or n == 0 or matches < need:
            return None, f"{why}; 和记忆对不上(匹配 {matches}/{n})"
        conf = matches / n
        return (Anchor(player_cell=cell, rows=rows, cols=cols, method="reanchor", confidence=conf),
                f"{why}; 按记忆对齐: 我在 {cell}(匹配 {matches}/{n})")
    return (Anchor(player_cell=(0, 0), rows=None, cols=None, method="start", confidence=1.0),
            f"{why}; 本层第一次看图, 以当前位置为原点")


def locate_player(view: MapView, mem: Optional[FloorMemory]) -> Optional[Cell]:
    a = anchor_view(view, mem)
    return a.player_cell if a is not None else None


def memory_shift(view: MapView, mem: Optional[FloorMemory], anchor: Anchor) -> Optional[Cell]:
    """Offset d with  cell_in_anchor_frame = cell_in_memory_frame + d  (for state.py to rebase a FloorMemory
    stored in a 'start' frame once a template anchor appears).  (0, 0) = same frame; None = can't tell."""
    if mem is None or not mem.nodes or view.grid is None:
        return (0, 0)
    mem_cells = {T.key_cell(k): m.kind for k, m in mem.nodes.items()}
    cell, matches, n, _ = _match_shift(view.grid.cells, mem_cells, None, None, mem.player_cell)
    if cell is None or matches < min(3, n):
        return None
    # memory frame: player at `cell`; anchor frame: player at anchor.player_cell
    return (anchor.player_cell[0] - cell[0], anchor.player_cell[1] - cell[1])


# ----------------------------------------------------------------------------------------------------------
# 7.2 graph
# ----------------------------------------------------------------------------------------------------------
def _passable(gn: GNode) -> bool:
    if gn.badge in BLOCK_BADGES:
        return False
    if not gn.known:
        return False
    if gn.kind in WALK_THROUGH_KINDS:
        return True
    if gn.visited and gn.kind not in STAY_STOP_KINDS and not _is_exit_kind(gn.kind):
        return True
    return False


def full_visible_topology(view: MapView) -> bool:
    seen, layout = view.grid, view.floor_grid
    return bool(seen and layout and view.template_fit == "吻合" and view.offscreen_count == 0
                and len(seen.cells) == view.floor_node_count and seen.cells.keys() == layout.cells.keys()
                and seen.edges == layout.edges and (0, 0) in seen.cells
                and not view.marker_missing and not view.panel_covers_map)


def build_graph(view: MapView, mem: Optional[FloorMemory], anchor: Anchor, *,
                doors_teleport: bool = False) -> FloorGraph:   # callers pass config.doors_teleport (default True, G13)
    """Union of the floor grid, the visible grid, memory and the node list, in absolute cells (§7.2)."""
    labels: dict[Cell, tuple[int, str]] = {}
    xys: dict[Cell, XY] = {}

    def put(cell: Cell, label: str, prio: int) -> None:
        if not label or label == NO_NODE:
            return
        old = labels.get(cell)
        if old is not None and label == K.UNREAD.value and old[1] != K.UNREAD.value:
            return        # run 25 F5 22:10: an unreadable 「未知节点」 read never overwrites a known label (未知的诡秘 / ○ …):
            #               the flicker re-planned every scan and the pilot looped 鸣笛 ↔ 徒步 with AP stuck at 4
        if old is None or prio >= old[0]:
            labels[cell] = (prio, label)

    if view.floor_grid is not None:
        for rel, lab in view.floor_grid.cells.items():
            put(cell_of(anchor, rel), lab, _P_FLOOR)
    mem_nodes = {}
    if mem is not None:
        for key, m in mem.nodes.items():
            c = T.key_cell(key)
            mem_nodes[c] = m
            put(c, m.label, _P_MEMORY)
    if view.grid is not None:
        for rel, lab in view.grid.cells.items():
            put(cell_of(anchor, rel), lab, _P_GRID)
    view_badges: dict[Cell, Optional[str]] = {}
    in_view: set[Cell] = set()
    if view.grid is not None:
        in_view.update(cell_of(anchor, r) for r, lab in view.grid.cells.items() if lab != NO_NODE)
    for n in view.nodes:
        src = n.source or "view"
        if src == "nomarker":                 # '地图节点(没找到当前位置标记…)': no rel, only screen xy
            continue
        c = cell_of(anchor, n.rel)
        prio = {"floor": _P_FLOOR, "memory": _P_MEMORY, "mapscan": _P_MAPSCAN}.get(src, _P_LIST)
        if src == "view" and n.xy is None:
            prio = _P_GRID            # a badge-only / label-only entry: as good as the grid, not better
        put(c, n.label, prio)
        if src == "view":
            in_view.add(c)
            if n.xy is not None:
                xys[c] = n.xy
            if n.badge:
                view_badges[c] = n.badge
    details = {}
    for d in view.details:
        if d.rel is not None:
            details[cell_of(anchor, d.rel)] = d

    # LIVE_RUN_GAPS #92: state memory holds a content node read as ○ only once (pending_downgrade) → the graph keeps the
    # content label until the second read agrees (state.hold_content_downgrade); never walked through on one frame
    for c, m in mem_nodes.items():
        pend_lab = getattr(m, "pending_downgrade", None)
        cur = labels.get(c)
        if pend_lab and cur is not None and cur[1] == pend_lab and m.label and m.label != pend_lab and c != anchor.player_cell:
            labels[c] = (cur[0], m.label)
    pc = anchor.player_cell
    if pc not in labels:
        labels[pc] = (_P_LIST, "★我")
    nodes: dict[Cell, GNode] = {}
    for c in sorted(labels):
        lab = labels[c][1]
        kind = K.PLAYER if c == pc else _kind(lab)
        m = mem_nodes.get(c)
        badge = view_badges.get(c)
        if badge is None and m and m.badge == "兽头" and tuple(m.resident_seen_from or ()) == tuple(pc):
            badge = m.badge
        if badge is None and c not in in_view and m is not None:
            badge = m.badge            # off-screen: last known (a roaming 兽头 may have moved)
        detail = details.get(c) or (m.detail if m is not None else None)
        # Keep the old stage in memory for the floor history. A resolved cell
        # now shown as a junction is no longer a battle or a settlement.
        if (m and m.visited and kind in (K.EMPTY, K.CLEARING) and c not in details
                and detail and (detail.is_settlement() or "作战" in (detail.kind_text or ""))):
            detail = None
        # An old blind encounter is not evidence for a revealed stage name.
        # Keep the old panel in memory, but never route with mismatched details.
        hidden = (K.UNKNOWN_OMINOUS, K.UNKNOWN_SECRET)
        if (detail and kind not in hidden and not detail.is_settlement()
                and (_kind(detail.name or "") in hidden or "盲遇" in (detail.kind_text or ""))):
            detail = None
        if c != pc and detail and detail.is_settlement():
            lab, kind = K.SETTLEMENT.value, K.SETTLEMENT
        gn = GNode(cell=c, kind=kind, label=lab, xy=xys.get(c),
                   visited=(c == pc) or bool(m is not None and m.visited),
                   badge=badge, detail=detail, known=kind not in UNKNOWN_KINDS)
        gn.passable = _passable(gn)
        if START_STOP_ON and c == pc and m is not None and _kind(m.label) in START_STOP_KINDS:
            gn.label = m.label               # the shop under ★ (kind stays PLAYER); not a walk-through cell
            gn.passable = False
        nodes[c] = gn

    adj: dict[Cell, set[Cell]] = {c: set() for c in nodes}

    def link(a: Cell, b: Cell) -> None:
        if a in nodes and b in nodes and a != b:
            adj[a].add(b)
            adj[b].add(a)

    for gm in (view.floor_grid, view.grid):
        if gm is None:
            continue
        for ra, rb in gm.edges:
            link(cell_of(anchor, ra), cell_of(anchor, rb))
    if mem is not None:
        for a, b in mem.edges:
            link(tuple(a), tuple(b))

    # A previous uncertain frame may have contributed a spurious shortcut or shifted cells.
    # Once the floor has been checked, only its walking graph is used. Doors are added below.
    if full_visible_topology(view):
        cells = {cell_of(anchor, c) for c in view.grid.cells}
        walking = [(cell_of(anchor, a), cell_of(anchor, b)) for a, b in view.grid.edges]
    elif mem and mem.verified_cells and pc in mem.verified_cells:
        cells, walking = set(mem.verified_cells), mem.verified_edges
    else:
        cells, walking = None, ()
    if cells is not None:
        nodes = {c: node for c, node in nodes.items() if c in cells}
        adj = {c: set() for c in nodes}
        for a, b in walking:
            link(a, b)

    doors: list = []
    if doors_teleport:
        ps = sorted(c for c, gn in nodes.items() if gn.kind == K.PASSAGE)
        if len(ps) == 2:                    # 「曲折密道两两一组出现」: exactly one pair → pair them
            doors = [T.sorted_edge(ps[0], ps[1])]
        # TODO G13 follow-up: 4+ passages on a floor need pairing by proximity / map memory (not seen live yet)
    return FloorGraph(nodes=nodes, adj=adj, player=pc, anchor=anchor, doors=doors)


def view_exit_cells(view: MapView, anchor: Anchor) -> dict[Cell, ExitInfo]:
    """Exit cells this view names: the 整层地图 exit list, plus 险路小径 / 险路尽头 / BOSS labels of the node
    list and grids.  For policy_nodes.exit_goals (the template may put an exit under an unrevealed label)."""
    out: dict[Cell, ExitInfo] = {}
    for e in view.exits:
        out[cell_of(anchor, e.rel)] = e
    grids = [g for g in (view.grid, view.floor_grid) if g is not None]
    for gm in grids:
        for rel, lab in sorted(gm.cells.items()):
            k = _kind(lab)
            c = cell_of(anchor, rel)
            if k != K.PLAYER and _is_exit_kind(k) and c not in out:
                out[c] = ExitInfo(kind=k, rel=rel)
    for n in view.nodes:
        c = cell_of(anchor, n.rel)
        if _is_exit_kind(n.kind) and c not in out:
            out[c] = ExitInfo(kind=n.kind, rel=n.rel, steps=n.steps, route=n.route, xy=n.xy)
    return out


# ----------------------------------------------------------------------------------------------------------
# walking
# ----------------------------------------------------------------------------------------------------------
def _door_partner(g: FloorGraph) -> dict[Cell, Cell]:
    out = {}
    for a, b in g.doors:
        out[a] = b
        out[b] = a
    return out


def _step_cost(g: FloorGraph, cell: Cell, lookout_refund: bool, used_lookouts: frozenset) -> int:
    gn = g.nodes[cell]
    if lookout_refund and gn.kind == K.LOOKOUT and not gn.visited and cell not in used_lookouts:
        return 0
    return 1


def _path_costs(g: FloorGraph, src: Cell, path: list[Cell], lookout_refund: bool,
                used_lookouts: frozenset = frozenset()) -> list[int]:
    """Net AP per step of a walk path; the landing after walking into a door (teleport) is free."""
    partner = _door_partner(g)
    out, prev = [], src
    for c in path:
        if prev in partner and partner[prev] == c and prev != src:
            out.append(0)
        else:
            out.append(_step_cost(g, c, lookout_refund, used_lookouts))
        prev = c
    return out


def walk_need(costs: list[int]) -> int:
    """AP that must be in hand before a walk with these per-step net costs: every step starts with >= 1."""
    need, spent = 0, 0
    for c in costs:
        need = max(need, spent + 1)
        spent += c
    return max(need, spent)


def _walk(g: FloorGraph, src: Cell, impassable: frozenset, lookout_refund: bool,
          extra_passable: frozenset = frozenset(), used_lookouts: frozenset = frozenset(),
          avoid: frozenset = frozenset()) -> dict[Cell, tuple[int, list[Cell]]]:
    """Restricted Dijkstra: only `src`, passable cells and `extra_passable` may be walked THROUGH.
    Among paths of equal AP the one entering fewer `avoid` cells wins (walk_penalty, chunk 6); `avoid` may be a
    {cell: weight} dict (v10: the lower summed penalty wins).

    Door pairs (g.doors, config.doors_teleport — default on since 2026-11-13, official loading tip G13): walking INTO a door lands you on its
    partner at no extra cost, and you walk on from the partner; you never stand on the door you entered."""
    partner = _door_partner(g)
    wt = (lambda c: float(avoid.get(c, 0.0))) if isinstance(avoid, dict) else (lambda c: 1 if c in avoid else 0)
    best: dict[Cell, tuple[int, list[Cell]]] = {}
    done: set = set()
    heap: list = [(0, 0, 0, (), src, True)]        # (cost, avoided cells entered, steps, path, cell, standing_here)
    while heap:
        cost, pen, steps, path, cell, standing = heapq.heappop(heap)
        if (cell, standing) in done:
            continue
        done.add((cell, standing))
        if cell not in best:
            best[cell] = (cost, list(path))
        if cell != src and cell in impassable:
            continue
        if cell in partner and not standing:       # walked into a door: teleported to the partner
            p = partner[cell]
            if (p, True) not in done and p not in impassable:
                heapq.heappush(heap, (cost, pen + wt(p), steps, path + (p,), p, True))
            continue
        if cell != src and cell not in partner:
            gn = g.nodes[cell]
            if not (gn.passable or cell in extra_passable):
                continue
        for nb in sorted(g.adj.get(cell, ())):
            if nb == src and nb not in partner:
                continue
            nb_standing = nb not in partner
            if (nb, nb_standing) not in done:
                heapq.heappush(heap, (cost + _step_cost(g, nb, lookout_refund, used_lookouts), pen + wt(nb),
                                      steps + 1, path + (nb,), nb, nb_standing))
    best.pop(src, None)
    return best


def walk_paths(g: FloorGraph, src: Cell, impassable: Iterable[Cell] = frozenset(), *,
               lookout_refund: bool = True) -> dict[Cell, tuple[int, list[Cell]]]:
    """Restricted walking distances (§7.4 `walk[s]`): {target: (net AP, path after src up to target)}."""
    return _walk(g, src, frozenset(impassable), lookout_refund)


def unrestricted_steps(g: FloorGraph, src: Cell) -> dict[Cell, int]:
    """Plain BFS step counts through ANY cell (ark's 'k步'; §7.4 `walk_any`)."""
    dist = {src: 0}
    q = deque([src])
    while q:
        c = q.popleft()
        for nb in sorted(g.adj.get(c, ())):
            if nb not in dist:
                dist[nb] = dist[c] + 1
                q.append(nb)
    return dist


def direct_walk_ok(g: FloorGraph, src: Cell, dst: Cell, impassable: Iterable[Cell] = frozenset()) -> bool:
    """True when EVERY shortest path src→dst (through any cells, as the game walks it) has only passable,
    non-impassable intermediates, so selecting dst directly opens no page on the way (§7.6)."""
    imp = frozenset(impassable)
    d_from = unrestricted_steps(g, src)
    if dst not in d_from:
        return False
    total = d_from[dst]
    if total <= 1:
        return True
    d_to = unrestricted_steps(g, dst)
    for v, gn in g.nodes.items():
        if v in (src, dst):
            continue
        if v in d_from and v in d_to and d_from[v] + d_to[v] == total:
            if v in imp or not gn.passable:
                return False
    return True


# ----------------------------------------------------------------------------------------------------------
# items
# ----------------------------------------------------------------------------------------------------------
def in_item_range(spec: MoveItemSpec, src: Cell, dst: Cell) -> bool:
    """Geometry only (§7.3)."""
    if src == dst:
        return False
    dc, dr = abs(dst[0] - src[0]), abs(dst[1] - src[1])
    p, r = spec.pattern, spec.radius
    if p == "chebyshev":
        return r is not None and max(dc, dr) <= r
    if p == "manhattan":
        return r is not None and dc + dr <= r
    if p == "cross":
        return r is not None and (dc == 0 or dr == 0) and max(dc, dr) <= r
    if p == "line":
        return dc == 0 or dr == 0
    if p == "any":
        return True
    return False                       # 'random' (小八界) is never planned


def _cleared_fight(node: GNode) -> bool:
    """Older graphs can retain the original kind on a resolved, walkable battle."""
    return (node.visited and node.passable and node.badge not in BLOCK_BADGES
            and node.kind in (K.BATTLE, K.EMERGENCY, K.SETTLEMENT))


def _item_target(spec, node):
    return T.item_can_target(spec, K.EMPTY if _cleared_fight(node) else node.kind)


def item_targets(g: FloorGraph, src: Cell, spec: MoveItemSpec) -> list[Cell]:
    """Cells the item can jump to from src: geometry and target-type filter."""
    return [c for c in sorted(g.nodes) if c != src and in_item_range(spec, src, c)
            and _item_target(spec, g.nodes[c])]


# ----------------------------------------------------------------------------------------------------------
# 7.4 search
# ----------------------------------------------------------------------------------------------------------
class _State:
    __slots__ = ("pos", "ap", "uses", "seen", "value", "legs", "cash", "traversed")

    def __init__(self, pos, ap, uses, seen, value, legs, cash=None, traversed=frozenset()):
        self.traversed = traversed
        self.pos = pos
        self.ap = ap
        self.uses = uses
        self.seen = seen
        self.value = value
        self.legs = legs
        self.cash = cash


class _Done:
    __slots__ = ("score", "legs", "end", "exit", "ap_left", "ap_used", "n_uses", "cells", "cash", "reward_stops")

    def __init__(self, score, legs, end, exit_cell, ap_left, ap_used, cash=None):
        self.cash = cash
        self.score = score
        self.legs = legs
        self.end = end
        self.exit = exit_cell
        self.ap_left = ap_left
        self.ap_used = ap_used
        self.reward_stops = len({lg.dst for lg in legs if lg.purpose == "visit" and lg.value > 0})
        self.n_uses = sum(1 for lg in legs if lg.mode != "walk")
        self.cells = tuple((lg.mode != "walk", lg.dst) for lg in legs)

    def key(self):
        # LRG #96: at equal score / AP / item uses the plan with fewer legs (fewer hops) wins — the start cell is a
        # landing now, and 「go out, walk back onto ★, then the item」 must not beat 「the item from ★ first」 on a tie
        return (-round(self.score, 6), -self.reward_stops, self.ap_used, self.n_uses, len(self.legs), self.cells, self.end)


class _Planner:
    def __init__(self, g: FloorGraph, req: PlanRequest):
        self.g = g
        self.req = req
        self.growth = _ext(req, "growth", None)
        self.visit_before = _ext(req, "visit_before", ())
        self.forbidden = frozenset(req.forbidden)
        self.impassable = frozenset(req.impassable)
        self.no_walk = self.impassable | self.forbidden          # "never enter" also means never walk through
        nodes = g.nodes
        self.exits: dict[Cell, ExitGoal] = {c: e for c, e in sorted(req.exits.items())
                                             if c in nodes and c not in self.forbidden and c != g.player}
        cleared = {c for c, node in nodes.items() if _cleared_fight(node)}
        self.values = {c: float(v) for c, v in req.values.items() if c not in cleared}
        # v0.3 options (getattr: a plain PlanRequest behaves exactly as before)
        self.hunt_zero_ap = bool(_ext(req, "hunt_zero_ap", False))
        lk = _ext(req, "hunt_last_kinds", None)
        self.hunt_last_kinds = frozenset(lk) if lk else None
        self.hunt_requires = frozenset(c for c in (_ext(req, "hunt_requires", frozenset()) or ()) if c in nodes)
        self.ap_bonus = {c: int(b) for c, b in (_ext(req, "ap_bonus_cells", {}) or {}).items() if c in nodes}
        self.visit_exits = frozenset(c for c in (_ext(req, "visit_exits", frozenset()) or ())
                                     if c in nodes and c not in self.forbidden)
        self.last_only = frozenset(_ext(req, "last_only", frozenset()) or ())
        self.walk_after = frozenset(_ext(req, "walk_after", frozenset()) or ())
        self.region = frozenset(_ext(req, "region", frozenset()) or ())
        self.region_min_ap = int(_ext(req, "region_entry_min_ap", 0) or 0)
        self.gated = {c: frozenset(gs) for c, gs in (_ext(req, "gated", {}) or {}).items()
                      if c in nodes and c not in self.forbidden and gs}
        # LRG #96 (module docstring): visiting a cell removes others (打据点驱逐全部流窜居民); a gate made only of the
        # removed cells is an order, not a prerequisite
        self.expels = {c: frozenset(x for x in xs if x in nodes and x != c)
                       for c, xs in (_ext(req, "visit_expels", {}) or {}).items() if c in nodes and xs}
        for c, xs in self.expels.items():
            if c in self.gated and self.gated[c] <= xs:
                del self.gated[c]
        self.no_item_into = frozenset(_ext(req, "no_item_into", frozenset()) or ())
        self.last_free = frozenset(_ext(req, "last_use_free", frozenset()) or ())
        self.item_only = frozenset(_ext(req, "item_only_into", frozenset()) or ())
        self.pen = {c: float(v) for c, v in (_ext(req, "walk_penalty", {}) or {}).items() if c in nodes and v}
        self.revisit = float(_ext(req, "revisit_penalty", 0.0))
        self.permanent_pen = _ext(req, "permanent_walk_penalty", {})
        self.history = (frozenset(_ext(req, "traversed_cells", ())) | {g.player}
                        | {c for c, n in nodes.items() if n.visited}) if self.revisit else frozenset()
        self.pen_clear = frozenset(_ext(req, "walk_penalty_clear", frozenset()) or ())
        self.arrive_min = {c: int(v) for c, v in (_ext(req, "arrive_ap_min", {}) or {}).items() if c in nodes}
        # 2026-11-13 audit: only the 实托邦 (护盾) cells stop costing once the 理想源 is cleared; the empty-node walk
        # penalty stays (None = every penalty cell is clearable, the old behaviour)
        wpc = _ext(req, "walk_penalty_clearable", None)
        self.pen_clearable = frozenset(wpc) if wpc is not None else None
        self.item_entry = {c: list(v) for c, v in (_ext(req, "item_entry", {}) or {}).items()
                           if c in nodes and c not in cleared and v}
        self.item_min = {str(k): float(v) for k, v in (_ext(req, "item_min_value", {}) or {}).items()}
        self.item_gain = {str(k): float(v) for k, v in (_ext(req, "item_gain_value", {}) or {}).items()}
        self.convert = {str(k): dict(v) for k, v in (_ext(req, "convert_value", {}) or {}).items() if v}
        self.item_never = {str(k): frozenset(v) for k, v in (_ext(req, "item_never", {}) or {}).items() if v}
        self.item_strict = frozenset(str(x) for x in (_ext(req, "item_strict_region", frozenset()) or ()))
        self.verified_flights = _ext(req, "verified_flights", frozenset())
        self.blind_flights = _ext(req, "blind_flights", frozenset())
        self.boss_reserve = _ext(req, "shared_boss_reserve", frozenset())
        door_cells = {c for e in g.doors for c in e}
        # v1 (no teleport model): entering a 曲折密道 teleports somewhere the plan can't follow, so a door
        # is never a transit and a valued door ends the plan prefix (only a hunt end may follow).
        self.terminal: set[Cell] = set()
        self.start_stop = start_is_stop(g)
        stops = []
        for c in sorted(nodes):
            gn = nodes[c]
            if c in self.visit_exits and c != g.player and c not in req.exits and self.values.get(c, 0.0) > 0:
                stops.append(c)                     # 险路尽头 as a 谒日之祈 stop (CC-05), not an exit
                continue
            if c == g.player and self.start_stop and c not in self.forbidden:
                stops.append(c)                     # the visited shop under ★: entered again only as a stop
                continue
            if c == g.player or c in self.forbidden or c in req.exits or _is_exit_kind(gn.kind):
                continue
            v = self.values.get(c, 0.0)
            if gn.kind == K.PASSAGE:
                if c in door_cells or v <= 0:
                    continue                        # teleport mode: just a passage (walked through by _walk)
                self.terminal.add(c)
                stops.append(c)
                continue
            # value > 0: a goal.  value <= 0 on a content cell: not a goal, but it may be entered as a corridor
            # (adding its value, so a negative value is a penalty).  "Never enter" is req.forbidden.
            if v > 0 or (T.KIND_INFO[gn.kind].content and not gn.passable):
                stops.append(c)
        self.stops = stops
        self.stop_set = frozenset(stops)
        self.pos_values = sorted(((self.values.get(c, 0.0), c) for c in stops if self.values.get(c, 0.0) > 0),
                                 key=lambda t: (-t[0], t[1]))
        # passable cells a reposition jump may land on
        # LRG #96: the start cell too (walk back onto it, then an item jump), unless req.start_landing is False
        start_ok = bool(_ext(req, "start_landing", True))
        self.landing = [c for c in sorted(nodes) if (c != g.player or start_ok) and c not in self.forbidden
                        and nodes[c].passable and c not in self.impassable and c not in self.stop_set
                        and c not in req.exits]
        self.landing_set = frozenset(self.landing)
        self.items: list[CarriedItem] = list(req.items)
        self.specs: list[MoveItemSpec] = [it.spec for it in self.items]
        self.caps = [it.max_spend if it.max_spend is not None else it.uses_left for it in self.items]
        reserve_names = _ext(req, "reserve_leg_names", ())
        self.reserve_legs = tuple(i for i, it in enumerate(self.items) if it.name in reserve_names)
        self.walk_cache: dict = {}
        # R-F-90 / LRG #43: a confirmed exit must stay reachable after every leg (module docstring, safe_exits)
        se = _ext(req, "safe_exits", None)
        self.safe_exits = (frozenset(c for c in se if c in self.exits and not self.exits[c].require_item_entry)
                           if se is not None else None)
        self.safe_on = self.safe_exits is not None and not req.allow_no_exit
        self.safe_relaxed = False
        self._safe_cache: dict = {}
        self._safe_rel = frozenset(set().union(*self.gated.values()) if self.gated else set()) | frozenset(
            c for c, gn in nodes.items() if gn.kind == K.LOOKOUT) | frozenset(
            c for c, b in self.ap_bonus.items() if b < 0)
        self._door_cells = frozenset(door_cells)
        self._door_map = _door_partner(g)

    # -- walking with plan-local passability -------------------------------------------------------------
    def blocked(self, pos: Cell, seen: frozenset) -> frozenset:
        """Cells a walk from `pos` may not enter now: gated cells whose gate was not visited yet (M-22), and the
        fly-only 余径 while standing outside it (IT3-8)."""
        out = {c for c, gs in self.gated.items() if not (gs & seen)}
        if self.region and pos not in self.region:
            out |= self.region
        return frozenset(out)

    def walks(self, pos: Cell, seen: frozenset, traversed: frozenset = frozenset()) -> dict[Cell, tuple[int, list[Cell], int]]:
        key = (pos, seen, traversed)
        got = self.walk_cache.get(key)
        if got is not None:
            return got
        nodes = self.g.nodes
        extra = frozenset(c for c in seen if c in nodes and nodes[c].kind not in STAY_STOP_KINDS
                          and not _is_exit_kind(nodes[c].kind) and not (self.start_stop and c == self.g.player))
        used_lookouts = frozenset(c for c in seen if c in nodes and nodes[c].kind == K.LOOKOUT)
        blocked = self.blocked(pos, seen)
        # v10 UT-09: equal-AP paths are told apart by the summed penalty (改良 6 vs a plain ○ 15), not the count
        avoid = {c: self._entry_cost(seen, c) for c in self.pen}
        for c in traversed:
            avoid[c] = avoid.get(c, 0.0) + self.revisit
        raw = _walk(self.g, pos, self.no_walk | blocked, self.req.lookout_refund, extra - blocked, used_lookouts,
                    avoid)
        out = {}
        for t, (cost, path) in raw.items():
            if t in self.forbidden or t in blocked:
                continue
            costs = _path_costs(self.g, pos, path, self.req.lookout_refund, used_lookouts)
            out[t] = (cost, path, walk_need(costs))
        self.walk_cache[key] = out
        return out

    def item_cost(self, s: _State, i: int) -> int:
        """AP of the next use of item i: spec.ap_cost, 0 for the last use under 果腹 (last_use_free)."""
        if s.uses[i] == 1 and self.items[i].name in self.last_free:
            return 0
        return self.specs[i].ap_cost

    def _last_boss_jump(self, uses, i):
        return i in self.boss_reserve and sum(uses[j] for j in self.boss_reserve) <= 1

    def item_ok(self, s: _State, i: int) -> bool:
        spec = self.specs[i]
        if spec.pattern == "random" or s.uses[i] <= 0:
            return False
        spent = self.items[i].uses_left - s.uses[i]
        if spent >= self.caps[i] or self._last_boss_jump(s.uses, i):
            return False
        return s.ap >= max(1, self.item_cost(s, i))

    def distinct_items(self, s: _State) -> list[int]:
        seen_sig = set()
        out = []
        for i in range(len(self.items)):
            if not self.item_ok(s, i):
                continue
            sig = (self.items[i].name, s.uses[i], self.items[i].uses_left - s.uses[i], self.caps[i])
            if sig in seen_sig:
                continue
            seen_sig.add(sig)
            out.append(i)
        return out

    def use_cost(self, s: _State, i: int) -> float:
        cost = float(self.req.item_use_cost.get(self.items[i].name, 0.0))
        if i in self.reserve_legs and sum(s.uses[j] for j in self.reserve_legs) == 1:
            cost += self.req.last_leg_value
        return cost

    def _trigger(self, seen: frozenset, cell: Cell) -> tuple[float, set]:
        """macroplan item-entry triggers (涂装阿戈尔 → 失与得 …): value of an item leg landing on `cell` and the
        once-markers it consumes (a once-only part fires on the first item landing only)."""
        got, marks = 0.0, set()
        for name, bonus, once in self.item_entry.get(cell, ()):
            mk = "#once:" + str(name)
            if once and mk in seen:
                continue
            got += float(bonus)
            if once:
                marks.add(mk)
        return got, marks

    # -- expansion ---------------------------------------------------------------------------------------
    def _pen(self, seen: frozenset, cells, traversed: frozenset = frozenset()) -> float:
        """walk_penalty charged for entering `cells` (chunk 6: 护盾 −1 per affected node); 0 once the 理想源
        (walk_penalty_clear) was visited earlier in the plan."""
        total = sum(self._entry_cost(seen, c) for c in cells)
        if self.revisit:
            # Intermediate walking tiles count too. Item paths contain only their landing.
            entered = set()
            for c in cells:
                if c in traversed or c in entered:
                    total += self.revisit
                entered.add(c)
        return total

    def _entry_cost(self, seen, cell):
        if self._pen_live(seen, cell):
            return self.pen.get(cell, 0.0)
        return self.permanent_pen.get(cell, 0.0)

    def _pen_live(self, seen: frozenset, c) -> bool:
        if not (self.pen_clear & seen):
            return True
        return self.pen_clearable is not None and c not in self.pen_clearable

    def _crossed(self, s: _State, path: list[Cell]) -> tuple[float, set]:
        """Value of valued passable cells crossed by a walk (lookouts …) and the cells to mark seen."""
        gained, mark = 0.0, set()
        for c in path[:-1]:
            if c in self.stop_set and c not in s.seen:
                gained += self.values.get(c, 0.0)
                mark.add(c)
            elif self.g.nodes[c].kind == K.LOOKOUT:
                mark.add(c)
        if path and self.g.nodes[path[-1]].kind == K.LOOKOUT:
            mark.add(path[-1])
        return gained, mark

    def _open(self, seen: frozenset, t: Cell) -> bool:
        """t is still a visit target: not visited earlier in the plan and not removed by a visit (LRG #96)."""
        return t not in seen and (_GONE, t) not in seen

    def _landed(self, s: _State) -> bool:
        """The last leg walked onto a landing cell (not a stop) for an item jump: only an item leg follows — a walk on
        would just be the direct walk split in two (LRG #96: the start cell became a landing)."""
        if not s.legs:
            return False
        lg = s.legs[-1]
        return lg.mode == "walk" and lg.purpose == "reposition" and lg.dst in self.landing_set

    def _expel(self, new_seen: set, t: Cell) -> None:
        for x in self.expels.get(t, ()):
            new_seen.add((_GONE, x))

    def _useful_landing(self, s: _State, land: Cell, ap_after: int) -> bool:
        """Walking to `land` only makes sense if a carried item reaches a target from there that it can't
        reach from here (e.g. walk next to the boss, then 标准引擎 in: R-F-23)."""
        targets = [t for t in self.stops if self._open(s.seen, t)] + list(self.exits)
        for i in range(len(self.items)):
            spec = self.specs[i]
            if spec.pattern in ("any", "random") or s.uses[i] <= 0:
                continue
            if self.items[i].uses_left - s.uses[i] >= self.caps[i] or ap_after < max(1, spec.ap_cost):
                continue
            for t in targets:
                if t != land and in_item_range(spec, land, t) and not in_item_range(spec, s.pos, t) \
                        and _item_target(spec, self.g.nodes[t]):
                    return True
        return False

    # -- v0.3 constraints -----------------------------------------------------------------------------------
    def _region_ok(self, s: _State, dst: Cell) -> bool:
        """熄日余径 (CC-08): entering from outside needs region_entry_min_ap AP in hand; no visit leaves it."""
        if not self.region:
            return True
        inside, into = s.pos in self.region, dst in self.region
        if inside and not into:
            return False
        if into and not inside and s.ap < self.region_min_ap:
            return False
        return True

    def _after_last_only(self, s: _State) -> bool:
        return bool(s.legs) and s.legs[-1].dst in self.last_only and s.legs[-1].purpose == "visit"

    def _last_only_ok(self, t: Cell, ap_after: int, visit: bool) -> bool:
        """大红按钮 (CIV-53): only as the visit that spends the last AP, and only when a hunt may follow."""
        if t not in self.last_only:
            return True
        return visit and ap_after == 0 and self.req.allow_no_exit

    def hunt_ok(self, s: _State) -> bool:
        if self.hunt_requires and not self.hunt_requires <= s.seen:
            return False
        if not self.hunt_zero_ap:
            return True
        if s.ap != 0:
            return False                          # the AP is spent on nodes; never the 耗尽 button (H-03)
        if not s.legs:
            return True                           # already at 0 AP: the hunt is next anyway
        last = s.legs[-1]
        kind = self.g.nodes[last.dst].kind
        if self.start_stop and last.dst == self.g.player:
            kind = _kind(self.g.nodes[last.dst].label)   # the visited shop under ★ is still a shop
        if kind in SHOP_KINDS_R:
            return False                          # R-F-13: the last AP never goes into a shop
        if last.dst in self.last_only:
            return True
        if self.hunt_last_kinds is not None and (last.purpose != "visit" or kind not in self.hunt_last_kinds):
            return False
        return True

    # -- R-F-90 / LRG #43: a screen-confirmed exit stays reachable ---------------------------------------------
    def safe_from(self, pos: Cell, ap: int, uses: tuple, seen: frozenset) -> bool:
        """Can a SCREEN-CONFIRMED exit (self.safe_exits) still be reached from `pos` with `ap` AP and the item
        uses `uses`?  Guaranteed AP only: walking costs 1 per cell entered (an unvisited 羽瞰点 0 with
        lookout_refund), an expected loss (negative ap_bonus) is charged, no gain from any node is counted (an
        unknown node may or may not be 安全的角落).  Unvisited content cells may be entered on the way (each is a
        stop that costs the same 1 AP); forbidden / impassable cells, other exits, doors and still-gated cells are
        not.  Carried move items may jump (range, target type, AP cost, uses, max_spend)."""
        safe = self.safe_exits
        if not safe:
            return False
        if pos in safe:
            return True
        key = (pos, ap, uses, seen & self._safe_rel)
        got = self._safe_cache.get(key)
        if got is not None:
            return got
        g, reserve = self.g, self.req.reserve_ap
        gated = frozenset(c for c, gs in self.gated.items() if not (gs & seen))
        used_lookouts = frozenset(c for c in seen if c in g.nodes and g.nodes[c].kind == K.LOOKOUT)
        best: dict = {(pos, uses): ap}
        stack = [(pos, ap, uses)]
        ok = False
        while stack and not ok:
            cur, a, us = stack.pop()
            if best.get((cur, us), -1) > a:
                continue
            nxt = []
            if self.req.walk_allowed and a >= 1:
                for nb0 in sorted(g.adj.get(cur, ())):
                    nb = nb0
                    if nb0 in self._door_cells:
                        # SAFE_THROUGH_DOORS: walking into a paired door lands on its partner (same cost as _walk)
                        nb = self._door_map.get(nb0) if SAFE_THROUGH_DOORS else None
                        if nb is None or nb == cur:
                            continue
                    if nb0 in self.no_walk or nb0 in gated or nb0 in self.terminal or \
                            nb in self.no_walk or nb in gated or nb in self.terminal:
                        continue
                    if self.region and nb in self.region and cur not in self.region:
                        continue                                  # 余径 is fly-only
                    cost = _step_cost(g, nb0, self.req.lookout_refund, used_lookouts)
                    b = self.ap_bonus.get(nb0, 0)
                    if b < 0 and nb0 not in seen:
                        cost -= b
                    na = a - cost
                    if nb in safe:
                        if na >= reserve:
                            ok = True
                            break
                        continue
                    if nb in self.exits or _is_exit_kind(g.nodes[nb].kind):
                        continue                                  # another exit ends the floor (or is unknown)
                    if na >= 0:
                        nxt.append((nb, na, us))
            if ok:
                break
            for i, spec in enumerate(self.specs):
                if (spec.pattern == "random" or us[i] <= 0 or self.items[i].uses_left - us[i] >= self.caps[i]
                        or self._last_boss_jump(us, i)):
                    continue
                cost = 0 if (us[i] == 1 and self.items[i].name in self.last_free) else spec.ap_cost
                if a < max(1, cost):
                    continue
                na = a - cost + spec.ap_bonus
                nus = us[:i] + (us[i] - 1,) + us[i + 1:]
                verified = self.items[i].name in self.verified_flights
                if na >= reserve and any((not verified or t not in self.blind_flights)
                                         and in_item_range(spec, cur, t) and _item_target(spec, g.nodes[t])
                                         for t in safe):
                    ok = True
                    break
                if getattr(self.items[i], "exit_only", False) or na < 0:
                    continue
                for t in sorted(g.nodes):
                    if verified and t in self.blind_flights:
                        continue
                    if t == cur or t in self.forbidden or t in self.no_item_into or t in gated \
                            or t in self.exits or _is_exit_kind(g.nodes[t].kind):
                        continue
                    if in_item_range(spec, cur, t) and _item_target(spec, g.nodes[t]):
                        nxt.append((t, na, nus))
            if ok:
                break
            for c, na, nus in nxt:
                if na > best.get((c, nus), -1):
                    best[(c, nus)] = na
                    stack.append((c, na, nus))
        self._safe_cache[key] = ok
        return ok

    def safe_state(self, s: _State) -> bool:
        return self.safe_from(s.pos, s.ap, s.uses, s.seen)

    def _exit_safe(self, e: Cell, ap_after: int, uses: tuple, seen: frozenset) -> bool:
        """A leg into exit `e`: always fine for a confirmed exit; a template-only exit (unrevealed label) only when
        a confirmed exit is still reachable from it if it turns out not to be one (R-F-90)."""
        if not self.safe_on or e in self.safe_exits:
            return True
        return self.safe_from(e, ap_after, uses, seen | {e})

    def _arrive(self, t: Cell, ap_left: int, val: float) -> float:
        """v10 R3-2 (宏观 第三轮 要点2): a shop reached with less AP than it needs afterwards (二层黄店: the 重弹簧 /
        小八界 bought there need ≥2 AP) is worth half."""
        need = self.arrive_min.get(t)
        return val * 0.5 if need is not None and val > 0 and ap_left < need else val

    def growth_move(self, s, mode, purpose, dst, path=None):
        if self.growth is None:
            return None, 0.0
        toll = self.growth.policy_toll(self.req, s.seen, path or (dst,), s.cash)
        # At very low cash, budget the known map toll before growth and before a movement item's payout.
        after, paid = self.growth.move(s.cash - toll, mode)
        productive = purpose != "reposition" or (dst != self.g.player and dst not in s.seen
                                                 and not self.g.nodes[dst].visited)
        prayer_stops = self.visit_exits
        taken = self.growth.reserve > 0 and bool(prayer_stops) and any(
            lg.purpose == "visit" and lg.dst in prayer_stops for lg in s.legs)
        score = self.growth.score(s.cash, after, paid, productive, prayer_pending=not taken)
        if self.growth.reserve and purpose == "visit" and dst in prayer_stops:
            # This stop's visit value is exclusively for buying the prayer before returning to the map.
            if taken or after < self.growth.reserve:
                return None, 0.0
            after -= self.growth.reserve
        return after, score

    def guide_adjustment(self, s, dst, purpose, first_move):
        req = self.req
        if purpose != "visit":
            return 0
        value = _ext(req, "resident_first_step", {}).get(dst, 0) if first_move and not s.legs else 0
        mining = _ext(req, "mining_entry_adjustment", {})
        if dst in mining and s.pos not in req.region:
            value += mining[dst]
        count = _ext(req, "early_encounters", None)
        if count is not None and dst in req.ordinary_encounters and req.development_cells.isdisjoint(s.seen):
            if count + len(req.ordinary_encounters.intersection(s.seen)) >= 2:
                value -= 32
        return value

    def expand(self, s: _State) -> list[_State]:
        out = []
        req, g = self.req, self.g
        if s.pos in self.terminal or self._after_last_only(s):
            return out
        if req.walk_allowed and not self._landed(s):
            walks = self.walks(s.pos, s.seen, s.traversed)
            for t, (cost, path, need) in sorted(walks.items()):
                if not self._open(s.seen, t) or need > s.ap:
                    continue
                if not self._region_ok(s, t):
                    continue
                if self.item_only and (t in self.item_only or any(c in self.item_only for c in path[:-1])):
                    continue                        # chunk 5: only an item leg enters it (攻速概念体)
                bonus = 0
                if t in self.stop_set:
                    purpose = "visit" if self.values.get(t, 0.0) > 0 else "reposition"
                    bonus = self.ap_bonus.get(t, 0)
                    gained = self._arrive(t, s.ap - cost + bonus, self.values.get(t, 0.0))
                elif self.items and t in self.landing_set and t != s.pos \
                        and self._useful_landing(s, t, s.ap - cost):
                    purpose, gained = "reposition", 0.0
                else:
                    continue
                if not self._last_only_ok(t, s.ap - cost + bonus, purpose == "visit"):
                    continue
                if bonus < 0 and s.ap - cost + bonus < 1:
                    continue                        # chunk 6: an expected AP loss may not zero the AP (R-F-12)
                extra, mark = self._crossed(s, path)
                gained += extra - self._pen(s.seen, path, s.traversed)
                gained += self.guide_adjustment(s, t, purpose, len(path) == 1)
                new_seen = set(s.seen) | mark
                if t in self.stop_set:
                    new_seen.add(t)
                    if purpose == "visit":
                        self._expel(new_seen, t)
                cash, change = self.growth_move(s, "walk", purpose, t, path)
                if self.growth is not None and cash is None:
                    continue
                gained += change
                leg = Leg(mode="walk", src=s.pos, dst=t, path=list(path), ap=cost - bonus, purpose=purpose,
                          value=gained)
                out.append(_State(t, s.ap - cost + bonus, s.uses, frozenset(new_seen), s.value + gained,
                                  s.legs + (leg,), cash, s.traversed.union(path) if self.revisit else s.traversed))
        walked_after = bool(self.walk_after) and any(lg.dst in self.walk_after and lg.purpose == "visit"
                                                     for lg in s.legs)
        for i in (() if walked_after else self.distinct_items(s)):     # WIN-EV-BUTTON: 祭日之契 breaks parts
            spec = self.specs[i]
            name = self.items[i].name
            new_uses = s.uses[:i] + (s.uses[i] - 1,) + s.uses[i + 1:]
            cost = self.item_cost(s, i)
            ap_after = s.ap - cost + spec.ap_bonus
            targets = [t for t in self.stops if self._open(s.seen, t)]
            if spec.pattern in REPOSITION_PATTERNS:
                targets = targets + [c for c in self.landing if c != s.pos]
            for t in targets:
                if t == s.pos:
                    continue                        # (the start cell can be a stop: START_STOP_KINDS)
                if not in_item_range(spec, s.pos, t) or not _item_target(spec, g.nodes[t]):
                    continue
                if t in self.no_item_into:
                    continue                        # 白模鸟 / 涂装黎博利: never item-enter an ordinary fight
                if name in self.verified_flights and (t in self.blind_flights or self.items[i].exit_only):
                    continue                        # a protected boss jump cannot bypass the reserve via 余径
                if getattr(self.items[i], "exit_only", False) and t not in self.region:
                    continue                        # LRG #32a: only the final leg (finishes) or the fly-only 余径
                if not self._region_ok(s, t):
                    continue
                if t in self.gated and not (self.gated[t] & s.seen):
                    continue                        # M-22: not before the gate cell (IT3-8)
                is_stop = t in self.stop_set
                bonus = self.ap_bonus.get(t, 0) if is_stop else 0
                # 01 §1.2, 实战3: a paid engine hop onto a fresh lookout
                # refunds one after landing, just as a walk does. Do not
                # finance a jump with its refund or grant it on a revisit.
                if (cost > 0 and self.req.lookout_refund and g.nodes[t].kind == K.LOOKOUT
                        and not g.nodes[t].visited and t not in s.seen and t not in s.traversed):
                    bonus += 1
                visit = is_stop and self.values.get(t, 0.0) > 0
                if not self._last_only_ok(t, ap_after + bonus, visit):
                    continue
                if bonus < 0 and ap_after + bonus < 1:
                    continue                        # chunk 6: an expected AP loss may not zero the AP (R-F-12)
                if t in self.item_never.get(name, ()) and (t not in self.region or name in self.item_strict):
                    continue                        # macroplan item_policy.never_into (结构性原理: 不赌不期 …)
                trig, tmarks = self._trigger(s.seen, t)
                # verify 2026-11-13: 「徒步到不了的地方才用零件」 — with the AP short (walking there would spend the last AP at
                # a non-exit node = a forced hunt the plan does not allow) the cell is NOT walk-reachable, so the item may
                # take it (before: AP 1, 重弹簧, @-作战-出口 → the 作战 was skipped and the spring flew to the exit)
                wleft = s.ap - _step_cost(g, t, self.req.lookout_refund, frozenset())
                walk_ok = wleft >= 1 or (wleft >= 0 and (t in self.req.exits or self.req.allow_no_exit))
                if t in g.adj.get(s.pos, ()) and self.req.walk_allowed and walk_ok and (
                        ap_after <= wleft and not self.growth and not trig and not self.item_gain.get(name)
                        and not any(p[0] == "涂装黎博利" for p in self.item_entry.get(t, ()))
                        and not spec.ingot_bonus and t not in self.item_only and not self.convert.get(name, {}).get(t)):
                    # user 2026-11-13 「如果能徒步到的地方…两个节点中间有路，就不要用零件，不要造成零件浪费；在徒步到不了的
                    # 地方用零件」: a target one linked walking step away is walked to, unless the item move itself pays
                    # (涂装 / 白模 trigger, 触须 +4 锭, item-only cell)
                    continue
                gross = (self._arrive(t, ap_after + bonus, self.values.get(t, 0.0)) if is_stop else 0.0) + trig \
                    + self.item_gain.get(name, 0.0)                     + float(self.convert.get(name, {}).get(t, 0.0))
                if name in self.item_min and gross < self.item_min[name] \
                        and (t not in self.region or name in self.item_strict):
                    continue                        # macroplan: a precious item only flies to a leg worth it (结构性原理)
                gained = gross - self.use_cost(s, i) - self._pen(s.seen, [t], s.traversed)
                new_seen = set(s.seen) | tmarks
                new_seen.add(t)
                if visit:
                    self._expel(new_seen, t)
                purpose = "visit" if visit else "reposition"
                gained += self.guide_adjustment(s, t, purpose, True)
                cash, change = self.growth_move(s, name, purpose, t)
                if self.growth is not None and cash is None:
                    continue
                gained += change
                leg = Leg(mode=name, src=s.pos, dst=t, path=[t], ap=cost - spec.ap_bonus - bonus,
                          purpose=purpose, value=gained)
                out.append(_State(t, ap_after + bonus, new_uses, frozenset(new_seen), s.value + gained,
                                  s.legs + (leg,), cash, s.traversed | {t} if self.revisit else s.traversed))
        return out

    def finishes(self, s: _State) -> list[_Done]:
        out = []
        req, g = self.req, self.g
        if self.exits and s.pos not in self.terminal and not self._after_last_only(s):
            walks = self.walks(s.pos, s.seen, s.traversed) if req.walk_allowed and not self._landed(s) else {}
            for e, goal in self.exits.items():
                if e == s.pos:
                    continue
                if req.walk_allowed and not goal.require_item_entry and e in walks:
                    cost, path, need = walks[e]
                    ap_after = s.ap - cost
                    if need <= s.ap and ap_after >= req.reserve_ap \
                            and not any(c in self.item_only for c in path[:-1]) \
                            and self._exit_safe(e, ap_after, s.uses, s.seen):
                        gained = goal.value + self._crossed(s, path)[0] - self._pen(s.seen, path, s.traversed)
                        cash, change = self.growth_move(s, "walk", "exit", e, path)
                        gained += change
                        leg = Leg(mode="walk", src=s.pos, dst=e, path=list(path), ap=cost, purpose="exit",
                                  value=gained)
                        score = s.value + gained + goal.leftover_ap_value * ap_after
                        legs = s.legs + (leg,)
                        out.append(_Done(score, legs, "exit", e, ap_after, sum(lg.ap for lg in legs), cash))
                # WIN-EV-BUTTON / VOD-JN-RB-02: after the 大红按钮 one item leg INTO the exit / boss is still fine (祭日之契
                # breaks a part after one move; living小唯 2:44:22 「加工品前往 −1」 → boss) — only visits must walk
                for i in self.distinct_items(s):
                    spec = self.specs[i]
                    if self.items[i].name in self.verified_flights and e in self.blind_flights:
                        continue
                    if not in_item_range(spec, s.pos, e) or not _item_target(spec, g.nodes[e]):
                        continue
                    cost = self.item_cost(s, i)
                    ap_after = s.ap - cost + spec.ap_bonus
                    if ap_after < req.reserve_ap:
                        continue
                    if not self._exit_safe(e, ap_after, s.uses[:i] + (s.uses[i] - 1,) + s.uses[i + 1:], s.seen):
                        continue
                    gained = goal.value + self._trigger(s.seen, e)[0] + self.item_gain.get(self.items[i].name, 0.0) \
                        - self.use_cost(s, i) - self._pen(s.seen, [e], s.traversed)
                    cash, change = self.growth_move(s, self.items[i].name, "exit", e)
                    gained += change
                    leg = Leg(mode=self.items[i].name, src=s.pos, dst=e, path=[e], ap=cost - spec.ap_bonus,
                              purpose="exit", value=gained)
                    score = s.value + gained + goal.leftover_ap_value * ap_after
                    legs = s.legs + (leg,)
                    out.append(_Done(score, legs, "exit", e, ap_after, sum(lg.ap for lg in legs), cash))
        if _ext(req, "black_pond", False) and s.legs:
            out.append(_Done(s.value, s.legs, "black_pond", None, s.ap, sum(lg.ap for lg in s.legs)))
        elif req.allow_no_exit and not _ext(req, "black_pond", False) and self.hunt_ok(s):
            out.append(_Done(s.value + req.hunt_value, s.legs, "hunt", None, s.ap,
                             sum(lg.ap for lg in s.legs)))
        return out

    # -- beam ranking --------------------------------------------------------------------------------------
    def bound(self, s: _State) -> float:
        k = s.ap
        for i, it in enumerate(self.items):
            left = min(s.uses[i], self.caps[i] - (it.uses_left - s.uses[i]))
            if left > 0 and self.specs[i].pattern != "random":
                if self.specs[i].ap_cost == 0:
                    k += left
                elif it.name in self.last_free:
                    k += 1                          # 果腹: the last use is free
                k += self.specs[i].ap_bonus * left
        total, n = 0.0, 0
        for v, c in self.pos_values:
            if n >= k:
                break
            if not self._open(s.seen, c):
                continue
            total += v
            n += 1
        ex = [goal.value + max(0.0, goal.leftover_ap_value) * s.ap for goal in self.exits.values()]
        if self.req.allow_no_exit:
            ex.append(self.req.hunt_value)
        return total + (max(ex) if ex else 0.0)

    def start_state(self) -> _State:
        return _State(self.g.player, self.req.ap, tuple(it.uses_left for it in self.items), frozenset(), 0.0, (),
                      self.growth.cash if self.growth else None, self.history)

    def run(self, *, keep_orders=False) -> tuple[list[_Done], int]:
        # A model can value different visit orders even if the heuristic state is identical.
        # Retain them while they fit the frontier, and report any pruning to the caller.
        self.pruned = 0
        req = self.req
        start = self.start_state()
        if self.safe_on and not self.safe_state(start):
            self.safe_on = False                  # R-F-90: no confirmed exit reachable even now → plain search
            self.safe_relaxed = True
        done: list[_Done] = list(self.finishes(start))
        frontier = [start]
        expanded = 0
        for _depth in range(max(0, req.max_legs)):
            pool: dict = {}
            orders = []
            continuations = 0
            for s in frontier:
                for ns in self.expand(s):
                    if self.safe_on and not self.safe_state(ns):
                        continue                  # R-F-90: this leg would cut the way to every confirmed exit
                    expanded += 1
                    if keep_orders:
                        done.extend(self.finishes(ns))
                        if ns.ap <= 0:
                            continue
                        continuations += 1
                        if len(orders) <= req.beam:
                            orders.append(ns)
                    key = (ns.pos, ns.seen, ns.uses, ns.cash, ns.traversed)
                    if self.visit_before:
                        key += (self.order_conflicts(ns.legs),)
                    lst = pool.setdefault(key, [])
                    if any(o.value >= ns.value - _EPS and o.ap >= ns.ap for o in lst):
                        continue
                    lst[:] = [o for o in lst if not (ns.value >= o.value - _EPS and ns.ap >= o.ap)]
                    lst.append(ns)
            cands = [s for lst in pool.values() for s in lst]
            if keep_orders:
                # Retain all complete paths, even if their continuation is pruned.
                if len(orders) <= req.beam:
                    cands = orders
                if _depth + 1 < req.max_legs:
                    self.pruned += continuations - min(len(cands),max(1,req.beam))
            if not cands:
                break
            if not keep_orders:
                for s in cands:
                    done.extend(self.finishes(s))
            cands.sort(key=lambda s: (-(s.value + self.bound(s)), -s.value, -s.ap,
                                      tuple((lg.mode != "walk", lg.dst) for lg in s.legs)))
            frontier = cands[:max(1, req.beam)]
        if self.growth and self.growth.reserve:
            # At the same prayer exit, a profitable detour must not spend the last of the ten ingots.
            funded = {d.exit for d in done if d.end == "exit" and self.g.nodes[d.exit].kind == K.DEAD_END
                      and d.cash >= self.growth.reserve}
            done = [d for d in done if d.exit not in funded or d.cash >= self.growth.reserve]
        if self.visit_before:
            done.sort(key=lambda d: (d.key()[:5], self.order_conflicts(d.legs), d.key()[5:]))
        else:
            done.sort(key=_Done.key)
        return done, expanded

    def order_conflicts(self, legs):
        first = {}
        for index, leg in enumerate(legs):
            if leg.purpose == "visit":
                first.setdefault(self.g.nodes[leg.dst].kind, index)
        return sum(first[a] > first[b] for a, b in self.visit_before if a in first and b in first)


def _uses_by_name(legs) -> dict[str, int]:
    out: dict[str, int] = {}
    for lg in legs:
        if lg.mode != "walk":
            out[lg.mode] = out.get(lg.mode, 0) + 1
    return out


def _short(g: FloorGraph, d: _Done) -> str:
    parts = []
    for lg in d.legs:
        how = f"走{len(lg.path)}步" if lg.mode == "walk" else f"「{lg.mode}」"
        parts.append(f"{how}→{_fmt_cell(g, lg.dst)}")
    end = {"exit": "出层", "hunt": "追猎", "black_pond": "探索黑潭", "none": "无"}[d.end]
    return f"{' '.join(parts) or '(原地)'} [{end}] 得分{d.score:.1f} 用{d.ap_used} 剩{d.ap_left}"


def _diagnose(g: FloorGraph, req: PlanRequest, p: _Planner) -> list[str]:
    notes = []
    if not req.exits:
        notes.append("请求里没有出口")
    else:
        missing = [c for c in req.exits if c not in g.nodes]
        forb = [c for c in req.exits if c in req.forbidden]
        if missing:
            notes.append(f"出口不在图上: {missing}")
        if forb and len(forb) == len(req.exits):
            notes.append("所有出口都被禁止")
        for e, goal in p.exits.items():
            walk = p.walks(g.player, frozenset()).get(e)
            steps = unrestricted_steps(g, g.player).get(e)
            if goal.require_item_entry:
                usable = [it.name for i, it in enumerate(p.items)
                          if it.spec.pattern != "random" and it.uses_left > 0 and p.caps[i] > 0]
                notes.append(f"{_fmt_cell(g, e)} 只能用加工品进(R-F-23); 可用加工品: {usable or '无'}")
            elif walk is None:
                notes.append(f"{_fmt_cell(g, e)} 走不过去(路上有非空节点/兽头/禁止格; 不限制时 {steps} 步)")
            else:
                notes.append(f"{_fmt_cell(g, e)} 要 {walk[2]} 行动力(留 {req.reserve_ap}), 现有 {req.ap}")
    if p.safe_relaxed:
        notes.append("画面上确认的出口(险路尽头/险路小径/boss)已经走不到(只算确定的行动力, 未知节点不算回行动力)")
    elif p.safe_on:
        notes.append("每一步之后都要还能走到画面上确认的出口(R-F-90)")
    if not req.allow_no_exit:
        notes.append("不允许追猎(hunt_policy)")
    else:
        if p.hunt_zero_ap:
            kinds = "/".join(sorted(k.value for k in p.hunt_last_kinds)) if p.hunt_last_kinds else "非商店节点"
            notes.append(f"追猎要把行动力正好用到 0, 最后一点进{kinds}(不按直接耗尽, H-03)")
        if p.hunt_requires:
            notes.append("追猎前必须先去: " + ", ".join(_fmt_cell(g, c) for c in sorted(p.hunt_requires)))
    if p.region:
        notes.append(f"余径区域 {len(p.region)} 格: 飞进去时手里至少 {p.region_min_ap} 行动力, 进去后不再出来")
    return notes


def penalty_hits(req: PlanRequest, legs) -> int:
    """Cells of walk_penalty a plan enters before the 理想源 (walk_penalty_clear) is visited (chunk 6: 护盾 −1
    each, 金乌 BV1L3hG6GEkA P11)."""
    pen = _ext(req, "walk_penalty", {}) or {}
    clear = frozenset(_ext(req, "walk_penalty_clear", frozenset()) or ())
    wpc = _ext(req, "walk_penalty_clearable", None)
    if wpc is not None:                               # count the 实托邦 (护盾) cells only, not the empty-node penalty
        pen = {c: v for c, v in pen.items() if c in frozenset(wpc)}
    if not pen:
        return 0
    n = 0
    for lg in legs:
        cells = list(lg.path) if lg.mode == "walk" else [lg.dst]
        for c in cells:
            if c in pen:
                n += 1
        if lg.dst in clear and lg.purpose == "visit":
            break
    return n


def plan(g: FloorGraph, req: PlanRequest) -> RoutePlan:
    """Best route: visits then an exit (or a hunt end when allowed).  Deterministic (§7.4)."""
    p = _Planner(g, req)
    done, expanded = p.run()
    if not done:
        notes = ["没有可行路线"] + _diagnose(g, req, p)
        return RoutePlan(legs=[], exit=None, end="none", value=0.0, ap_used=0, ap_left=req.ap,
                         item_uses={}, notes=notes, alternatives=[])
    best = done[0]
    legs = [Leg(mode=lg.mode, src=lg.src, dst=lg.dst, path=list(lg.path), ap=lg.ap, purpose=lg.purpose,
                value=lg.value) for lg in best.legs]
    alts, firsts = [], set()
    first = (best.legs[0].mode, best.legs[0].dst) if best.legs else None
    firsts.add(first)
    for d in done[1:]:
        f = (d.legs[0].mode, d.legs[0].dst) if d.legs else None
        if f in firsts:
            continue
        firsts.add(f)
        alts.append(_short(g, d))
        if len(alts) >= 3:
            break
    notes = [f"搜索: {len(p.stops)} 个可去节点, {len(p.exits)} 个出口, 展开 {expanded} 个状态, "
             f"{len(done)} 条完整路线"]
    if p.safe_relaxed:
        notes.append("画面上确认的出口已经走不到: 只剩模板出口/未知节点可赌(R-F-90)")
    elif p.safe_on and best.exit is not None and best.exit not in p.safe_exits:
        notes.append("目标是模板出口(格子还没揭开), 每一步后仍能走到画面上确认的出口(R-F-90)")
    if best.end == "hunt":
        notes.append("计划以追猎结束(R-F-30 允许, 不按直接耗尽行动力 R-F-33)")
    hits = penalty_hits(req, legs)
    if hits:
        what = _ext(req, "walk_penalty_note", "") or "代价"
        amt = int(_ext(req, "walk_penalty_amount", 1) or 1)
        notes.append(f"途经受实托邦影响的节点 {hits} 次: {what} −{hits * amt}(金乌 BV1L3hG6GEkA P11)")
    return RoutePlan(legs=legs, exit=best.exit, end=best.end, value=best.score, ap_used=best.ap_used,
                     ap_left=best.ap_left, item_uses=_uses_by_name(best.legs), notes=notes, alternatives=alts)


def safe_start(g: FloorGraph, req: PlanRequest) -> Optional[bool]:
    """R-F-90: can a screen-confirmed exit be reached from where I stand now (None = no safe_exits constraint,
    i.e. a hunt is allowed or the policy did not ask)."""
    p = _Planner(g, req)
    if not p.safe_on:
        return None
    return p.safe_state(p.start_state())


def replay(g: FloorGraph, req: PlanRequest, legs: list) -> Optional[RoutePlan]:
    """Re-validate a committed floor plan (user 2026-11-11 20:25 「每进入新的一层 … 规划出最优路线, 而不是走一步看
    一步」): `legs` = [(mode, dst, purpose), …] from where I stand now.  Returns the plan re-scored under `req` (the
    same moves, constraints and R-F-90 safety as plan()), or None when any leg is no longer possible."""
    p = _Planner(g, req)
    s = p.start_state()
    if p.safe_on and not p.safe_state(s):
        p.safe_on, p.safe_relaxed = False, True
    legs = [(m, tuple(d), pu) for m, d, pu in legs]
    if not legs:
        return None
    for k, (mode, dst, purpose) in enumerate(legs):
        if k == len(legs) - 1 and purpose == "exit":
            fin = [d for d in p.finishes(s) if d.end == "exit" and d.exit == dst and d.legs
                   and d.legs[-1].mode == mode]
            if not fin:
                return None
            best = sorted(fin, key=_Done.key)[0]
            break
        nxt = [ns for ns in p.expand(s) if ns.legs[-1].dst == dst and ns.legs[-1].mode == mode
               and (not p.safe_on or p.safe_state(ns))]
        if not nxt:
            return None
        s = max(nxt, key=lambda x: (x.value, x.ap))
    else:
        fin = [d for d in p.finishes(s) if d.end in ("hunt", "black_pond")]
        if not fin:
            return None
        best = fin[0]
    out = [Leg(mode=lg.mode, src=lg.src, dst=lg.dst, path=list(lg.path), ap=lg.ap, purpose=lg.purpose,
               value=lg.value) for lg in best.legs]
    notes = ["按已定的本层规划继续(只在新信息改变路线时重新规划)"]
    if p.safe_relaxed:
        notes.append("画面上确认的出口已经走不到: 只剩模板出口/未知节点可赌(R-F-90)")
    return RoutePlan(legs=out, exit=best.exit, end=best.end, value=best.score, ap_used=best.ap_used,
                     ap_left=best.ap_left, item_uses=_uses_by_name(best.legs), notes=notes, alternatives=[])


# ----------------------------------------------------------------------------------------------------------
# 7.6 hop execution
# ----------------------------------------------------------------------------------------------------------
def _list_node(view: MapView, rel: tuple[int, int]):
    for n in view.nodes:
        if n.rel == rel and n.xy is not None and (n.source or "view") == "view":
            return n
    return None


def cell_xy(view: MapView, anchor: Anchor, cell: Cell, *, g: Optional[FloorGraph] = None
            ) -> Optional[tuple[XY, str]]:
    """Tap point of a cell on THIS view: node list > exit list > computed (EMPTY / CLEARING / visited only).
    Every point must lie in T.MAP_SAFE_RECT (T.MAP_SAFE_RECT_PANEL_OPEN while a panel is open) (H-08)."""
    if view.marker_missing:
        return None
    rel = rel_of(anchor, cell)
    rect = T.MAP_SAFE_RECT_PANEL_OPEN if _panel_open(view) else T.MAP_SAFE_RECT
    n = _list_node(view, rel)
    if n is not None:
        return (tuple(n.xy), "node_list") if T.in_rect(n.xy, rect) else None
    for e in view.exits:
        if e.rel == rel and e.xy is not None:
            return (tuple(e.xy), "exit_list") if T.in_rect(e.xy, rect) else None
    if view.player_xy is None or not view.spacing_px:
        return None
    if g is not None and cell in g.nodes:
        gn = g.nodes[cell]
        ok = gn.kind in COMPUTED_XY_KINDS or (gn.visited and cell != g.player)
    else:
        lab = view.grid.cells.get(rel) if view.grid is not None else None
        ok = lab is not None and _kind(lab) in COMPUTED_XY_KINDS
    if not ok:
        return None
    xy = (view.player_xy[0] + rel[0] * view.spacing_px, view.player_xy[1] + rel[1] * view.spacing_px)
    return (xy, "computed") if T.in_rect(xy, rect) else None


def _hop(g: FloorGraph, rplan: RoutePlan, view: MapView, direct_multi_step_walk: bool
         ) -> tuple[Optional[Hop], str]:
    if not rplan.legs:
        return None, "计划里没有要走的一步" + ("(追猎结束)" if rplan.end == "hunt" else "")
    leg = rplan.legs[0]
    if leg.src != g.player:
        return None, f"计划起点 {leg.src} 不是我现在的位置 {g.player}: 要重新规划"
    anchor = g.anchor
    if leg.mode == "walk":
        path = leg.path
        if not path:
            return None, "步行路径为空"
        if direct_multi_step_walk and len(path) > 1:
            got = cell_xy(view, anchor, leg.dst, g=g)
            n = _list_node(view, rel_of(anchor, leg.dst))
            lookouts = [c for c in path[:-1] if g.nodes[c].kind == K.LOOKOUT]
            steps_ok = n is None or n.steps is None or n.steps == len(path)
            if (got is not None and got[1] in ("node_list", "exit_list") and not lookouts and steps_ok
                    and direct_walk_ok(g, g.player, leg.dst)):
                return (Hop(mode="walk", target=leg.dst, xy=got[0], xy_source=got[1], expect_go="步行前往",
                            expect_cost=len(path), final=True, leg=leg),
                        f"直接选 {_fmt_cell(g, leg.dst)}: 所有最短路只经过空节点, 应显示 步行前往(行动力-{len(path)})")
        first = path[0]
        got = cell_xy(view, anchor, first, g=g)
        if got is None:
            return None, f"{_fmt_cell(g, first)} 在画面上没有安全的点击坐标: 先缩小/定位/关面板再规划"
        # the GO panel shows the walk cost of this step: 「步行前往(行动力-1)」 also for an unvisited 羽瞰点, whose
        # refund comes after arrival (integration v0.3 IT3-11: live run 7 step 193 stopped 「前往要行动力 1, 计划是 0」).
        # The planner keeps the net model (lookout_refund); only the panel check uses the gross cost.
        return (Hop(mode="walk", target=first, xy=got[0], xy_source=got[1], expect_go="步行前往",
                    expect_cost=1, final=first == leg.dst, leg=leg),
                f"走一步到 {_fmt_cell(g, first)}" + (f"(去 {_fmt_cell(g, leg.dst)})" if first != leg.dst else ""))
    spec = _item_spec(leg.mode)
    got = cell_xy(view, anchor, leg.dst, g=g)
    if got is None:
        return None, f"加工品目标 {_fmt_cell(g, leg.dst)} 在画面上没有安全的点击坐标"
    return (Hop(mode=leg.mode, target=leg.dst, xy=got[0], xy_source=got[1], expect_go="加工品前往",
                expect_cost=spec.ap_cost if spec is not None else None, final=True, leg=leg),
            f"用「{leg.mode}」跳到 {_fmt_cell(g, leg.dst)}(先核对装载, H-09)")


def next_hop(g: FloorGraph, plan: RoutePlan, view: MapView, *, direct_multi_step_walk: bool = True
             ) -> Optional[Hop]:
    """The node to SELECT now for the plan's first leg (§7.6), or None (policy: zoom out / close panel /
    locate, then replan)."""
    return _hop(g, plan, view, direct_multi_step_walk)[0]


# ----------------------------------------------------------------------------------------------------------
# explain + (choice, reason, cites) wrappers
# ----------------------------------------------------------------------------------------------------------
def ap_outcome(g: FloorGraph, plan: RoutePlan) -> str:
    """What happens to the AP left at the end of this floor (user AP rule 2026-11-11: spend it, or carry it
    through a 险路小径)."""
    left = plan.ap_left
    if plan.end == "black_pond":
        return f"黑潭专用行动力剩 {plan.ap_left}，用完后返回原层"
    if plan.end == "hunt":
        return "本层剩余行动力 0：已耗尽 → 追猎"
    if plan.end != "exit" or plan.exit is None:
        return f"本层剩余行动力 {left}：没有出口路线"
    gn = g.nodes.get(plan.exit)
    kind = gn.kind if gn is not None else None
    if left <= 0:
        return "本层剩余行动力 0：已耗尽"
    if kind == K.PATH_EXIT:
        return f"本层剩余行动力 {left}：存入下层（险路小径）"
    if kind == K.DEAD_END:
        return f"本层剩余行动力 {left}：换希望（险路尽头）"
    if kind in (K.BOSS, K.BOSS_UNSEEN):
        return f"本层剩余行动力 {left}：boss 后结算"
    return f"本层剩余行动力 {left}：进出口"


def explain(g: FloorGraph, plan: RoutePlan) -> list[str]:
    """Human lines (Chinese labels) for logs and `pilot.py plan`."""
    end = {"exit": "出层", "hunt": "追猎", "black_pond": "探索黑潭", "none": "没有可行路线", "reveal": "先揭开未知节点"}.get(plan.end, plan.end)
    a = g.anchor
    lines = [f"位置 {_fmt_cell(g, g.player)} (定位: {a.method} {a.confidence:.2f}"
             + (f", 本层 {a.rows}行×{a.cols}列" if a.rows and a.cols else "") + ")",
             f"路线: {end} | 得分 {plan.value:.1f} | 行动力 用 {plan.ap_used} 剩 {plan.ap_left}"
             + (f" | 加工品 {plan.item_uses}" if plan.item_uses else ""),
             ap_outcome(g, plan)]
    for i, lg in enumerate(plan.legs, 1):
        if lg.mode == "walk":
            via = "→".join(f"({c[0]},{c[1]})" for c in lg.path)
            how = f"步行 {len(lg.path)} 步 {via}"
        else:
            how = f"加工品「{lg.mode}」 ({lg.src[0]},{lg.src[1]})⇒({lg.dst[0]},{lg.dst[1]})"
        tag = {"visit": "进", "exit": "出口", "reposition": "过渡"}.get(lg.purpose, lg.purpose)
        ap_txt = f"行动力-{lg.ap}" if lg.ap >= 0 else f"行动力+{-lg.ap}"
        lines.append(f" {i}. {how} {tag} {_fmt_cell(g, lg.dst)} {ap_txt} 价值{lg.value:+.1f}")
    for n in plan.notes:
        lines.append(f" 备注: {n}")
    for alt in plan.alternatives:
        lines.append(f" 备选: {alt}")
    return lines


def choose_anchor(view: MapView, mem: Optional[FloorMemory]) -> tuple[Optional[Anchor], str, list[str]]:
    a, why = _anchor(view, mem)
    return a, why, ["DESIGN§7.1"]


def _plan_cites(g: FloorGraph, req: PlanRequest, rp: RoutePlan) -> list[str]:
    cites = ["DESIGN§7.4"]
    if rp.end == "exit":
        cites.append("R-F-10")
    if any(lg.mode != "walk" for lg in rp.legs):
        cites.append("R-F-50")
        cites.append("H-09")
    if any(g.nodes[c].kind == K.LOOKOUT for lg in rp.legs for c in lg.path if c in g.nodes):
        cites.append("R-F-60")
    if rp.exit is not None:
        goal = req.exits.get(rp.exit)
        if goal is not None and goal.require_item_entry:
            cites.append("R-F-23")
        if goal is not None and goal.leftover_ap_value:
            cites.append("R-F-14")
    if req.reserve_ap:
        cites.append("R-F-15")
    if rp.end == "hunt" or (rp.end == "none" and not req.allow_no_exit):
        cites.append("R-F-30")
    if rp.end == "none":
        cites.append("R-F-69")
    if req.impassable:
        cites.append("ARK_REQUESTS#3")
    return cites


def choose_plan(g: FloorGraph, req: PlanRequest) -> tuple[RoutePlan, str, list[str]]:
    rp = plan(g, req)
    if rp.end == "none":
        reason = "没有可行路线: " + "; ".join(rp.notes[1:]) if len(rp.notes) > 1 else "没有可行路线"
    else:
        steps = " → ".join((f"走{len(lg.path)}步" if lg.mode == "walk" else f"「{lg.mode}」") + _fmt_cell(g, lg.dst)
                           for lg in rp.legs) or "原地"
        end = "出层" if rp.end == "exit" else "追猎"
        hits = penalty_hits(req, rp.legs)
        what = _ext(req, "walk_penalty_note", "") or "代价"
        reason = (f"{steps}, {end}; 得分 {rp.value:.1f}, 用 {rp.ap_used} 行动力, 剩 {rp.ap_left}"
                  + (f"(留 {req.reserve_ap})" if req.reserve_ap else "")
                  + (f"; 途经实托邦影响节点 {hits} 次({what} −{hits * int(_ext(req, 'walk_penalty_amount', 1) or 1)})"
                     if hits else ""))
    return rp, reason, _plan_cites(g, req, rp)


def choose_hop(g: FloorGraph, rplan: RoutePlan, view: MapView, *, direct_multi_step_walk: bool = True
               ) -> tuple[Optional[Hop], str, list[str]]:
    hop, why = _hop(g, rplan, view, direct_multi_step_walk)
    cites = ["DESIGN§7.6", "H-08"]
    if hop is not None and hop.mode != "walk":
        cites.append("H-09")
    return hop, why, cites

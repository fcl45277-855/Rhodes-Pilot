"""USER-NO6-20261127 — no fight without a 6★ that can actually deploy now.

Live session desktop_app/userdata/sessions/20261127-101220-start-b1d9182e (多边贸易, 难度 10, floor 2): steps 1658–1661
sent the only formal 6★ 予愿安洁莉娜 to 先行一步 (policy_ops.rest_floor_no_battle missed the plan's 「未知的凶戾」 leg:
FS_BATTLE_WORDS had no 凶戾), then step 1680/1681 walked into 未知的凶戾(2,3) → 作战 with 冬时 / 深海色 / 罗小黑 only
(机械师 = support_temp, not in that formation).  The user backed out; F2, 2 AP, life 2.  User (fatal, immediate):
「没有实际当前能上场的六星干员不要走战斗节点，可提前用零件规避，还要预判先行一步，不能先派走最后的核心再进战」.

What this module decides (pure; the callers apply it):
  * six_status(ctx)       — the 6★ that count: rarity 6 known (policy_ops.rarity), not away (先行一步), not hired
                            (借来的 / 一场), not support_temp / 应急, not a temp entry that was never recruited, not the
                            used one-shot 机械师.  flags.no6_confirmed = names the user / a formation read confirmed
                            (counted unless away).  Unknown rarity never counts.  An empty squad = unknown → guarded.
  * battle_cell(gn)       — 作战 / 紧急作战 (理想源) / 险路恶敌 / 狭路相逢 / 未知的凶戾 / “居民”据点 / 误入奇境 / 兽头, by the
                            node's CURRENT kind (a won fight turns into ○; a fight the user backed out of keeps its
                            label even when memory says visited).
  * GuardedRoute          — route module proxy used by policy_nodes._route() while a guard is active: every plan
                            request gets the battle cells forbidden and 追猎 (allow_no_exit) off; with no plan, once
                            more with the move items' keep / carry / boss reserves released (survival first).
  * go_block(...)         — final check before 前往 / 出发前往.
  * safe_route_after(...) — 先行一步 pre-check: with `send` away, is there a battle-free way to an exit from floor
                            memory + carried movers?  (True / False / None = cannot tell.)
  * event_veto(...)       — an event option that leads to a battle is replaced by a non-battle one (leave first).
Nothing here sends input.  No safe route → the caller STOPs with the reason (the user decides); never a fight.
"""
from __future__ import annotations

import contextvars
import dataclasses
from dataclasses import dataclass, field
from typing import Any, Optional

from bfpilot import types as T

K = T.NodeKind

NO6_ON = True                                   # test / emergency switch
CITES = ["USER-NO6-20261127"]
BATTLE_KINDS = frozenset({K.BATTLE, K.EMERGENCY, K.BOSS, K.BOSS_UNSEEN, K.NARROW, K.UNKNOWN_OMINOUS,
                          K.SETTLEMENT, K.WONDERLAND})
VAGUE_KINDS = frozenset({K.UNREAD, K.UNSEEN})
BATTLE_WORDS = ("作战", "凶戾", "据点", "恶敌", "狭路", "追猎", "奇境", "理想源", "紧急")
TEMP_SOURCES = ("support_temp", "emergency")
SAFE_EXIT_KINDS = frozenset({K.DEAD_END, K.PATH_EXIT})   # an exit SEEN as one (a template guess proves nothing)
CONFIRM_FLAG = "no6_confirmed"


# ----------------------------------------------------------------------------------------------------------
# who can fight
# ----------------------------------------------------------------------------------------------------------
@dataclass
class SixStatus:
    active: list = field(default_factory=list)            # names that count as deployable 6★
    excluded: list = field(default_factory=list)          # (name, why) — 6★ (or unknown) entries that do not count
    squad_unknown: bool = False                           # no squad in state (map misread / fresh state)

    @property
    def ok(self) -> bool:
        return bool(self.active)

    def summary(self) -> str:
        if self.active:
            return "能上场的六星: " + "、".join(self.active)
        if self.squad_unknown:
            return "队伍读不到（状态里没有干员）→ 按没有能上场的六星处理"
        if self.excluded:
            return "没有能上场的六星（" + "；".join(f"{n} {w}" for n, w in self.excluded) + "）"
        return "没有能上场的六星（队里没有已知的六星）"


def _P():
    from bfpilot import policy_ops as P             # lazy: policy_ops imports a lot
    return P


def _base(name: str) -> str:
    try:
        return _P().base_name(name)
    except Exception:                                # noqa: BLE001
        return str(name or "").split("(")[0].strip()


def _rarity(ctx, name: str) -> Optional[int]:
    try:
        return _P().rarity(ctx, name)
    except Exception:                                # noqa: BLE001 - unknown stays unknown
        return None


def six_status(ctx, without: tuple = ()) -> SixStatus:
    from bfpilot.state import FORMAL_SOURCES
    st = ctx.state
    squad = list(st.squad or [])
    fl = st.flags or {}
    confirmed = {_base(n) for n in (fl.get(CONFIRM_FLAG) or []) if isinstance(n, str)}
    out = SixStatus(squad_unknown=not squad)
    gone = {_base(n) for n in without if n}
    for e in squad:
        n = _base(e.name)
        r = _rarity(ctx, n)
        if r is None:
            if n in confirmed:
                out.excluded.append((n, "星级未知"))
            continue
        if r != 6:
            continue
        if getattr(e, "away", False):
            out.excluded.append((n, "不在队（先行一步，下一层才回来）"))
        elif n in gone:
            out.excluded.append((n, "要派去先行一步"))
        elif n == "机械师" and fl.get("temp_mechanic_used") and (
                e.source in TEMP_SOURCES or (e.temp and not e.source)):
            out.excluded.append((n, "一次性机械师已用掉"))
        elif n in confirmed:
            out.active.append(n)
        elif getattr(e, "hired", False):
            out.excluded.append((n, "雇佣的（借来的，未确认能上场）"))
        elif (getattr(e, "source", "") or "") in TEMP_SOURCES:
            out.excluded.append((n, "临时支援 / 应急（未确认在这次出战队里）"))
        elif getattr(e, "temp", False) and e.source not in (*FORMAL_SOURCES, "loot"):
            out.excluded.append((n, "临时的（不是正式招募）"))
        else:
            out.active.append(n)
    return out


def blocked(ctx) -> Optional[SixStatus]:
    """The status when the guard applies (no deployable 6★), else None."""
    if not NO6_ON or getattr(ctx, "state", None) is None:
        return None
    s = six_status(ctx)
    return None if s.ok else s


# ----------------------------------------------------------------------------------------------------------
# what is a fight
# ----------------------------------------------------------------------------------------------------------
def battle_cell(gn) -> bool:
    if gn is None:
        return False
    if getattr(gn, "badge", None) == "兽头":
        return True
    kind = getattr(gn, "kind", None)
    if kind in BATTLE_KINDS:
        return True
    if kind in VAGUE_KINDS:
        d = getattr(gn, "detail", None)
        labels = (getattr(d, "kind_text", ""), getattr(d, "label", ""), getattr(gn, "label", ""))
        return not identified_safe_node(*labels)
    return False


def battle_text(*parts: Any) -> bool:
    txt = "".join(str(p or "") for p in parts)
    return any(w in txt for w in BATTLE_WORDS)


def identified_safe_node(*labels) -> bool:
    if battle_text(*labels):
        return False
    return any(T.node_kind(str(label)) not in BATTLE_KINDS | VAGUE_KINDS for label in labels if label)


def battle_cells(g) -> set:
    return {c for c, gn in (getattr(g, "nodes", None) or {}).items() if c != g.player and battle_cell(gn)}


# ----------------------------------------------------------------------------------------------------------
# the guarded planner
# ----------------------------------------------------------------------------------------------------------
@dataclass
class Guard:
    status: SixStatus
    floor: Optional[int] = None
    cells: set = field(default_factory=set)
    lifted: bool = False
    planned: int = 0
    found: int = 0


_CUR: contextvars.ContextVar = contextvars.ContextVar("no6_guard", default=None)


def enter(ctx, floor: Optional[int] = None):
    s = blocked(ctx)
    if s is None:
        return None
    return _CUR.set(Guard(status=s, floor=floor))


def leave(token) -> None:
    if token is not None:
        _CUR.reset(token)


def current() -> Optional[Guard]:
    return _CUR.get()


def guard_request(g, req, cells: Optional[set] = None):
    cells = battle_cells(g) if cells is None else cells
    kw: dict = {"forbidden": set(getattr(req, "forbidden", ()) or ()) | set(cells), "allow_no_exit": False}
    nodes = getattr(g, "nodes", None) or {}
    kw["exits"] = {c: e for c, e in (getattr(req, "exits", None) or {}).items()
                   if c in nodes and nodes[c].kind in SAFE_EXIT_KINDS and c not in cells}
    if hasattr(req, "hunt_zero_ap"):
        kw["hunt_zero_ap"] = False
    if hasattr(req, "hunt_requires"):
        kw["hunt_requires"] = frozenset()
    if hasattr(req, "hunt_last_kinds"):
        kw["hunt_last_kinds"] = None
    return dataclasses.replace(req, **kw)


def release_items(req):
    """Move items with every keep / carry / boss reserve released (max_spend None, exit_only False)."""
    items = []
    changed = False
    for it in getattr(req, "items", None) or []:
        if it.max_spend is not None or it.exit_only:
            changed = True
            it = dataclasses.replace(it, max_spend=None, exit_only=False)
        items.append(it)
    return (dataclasses.replace(req, items=items), True) if changed else (req, False)


def _found(p) -> bool:
    return p is not None and getattr(p, "end", "none") != "none" and bool(getattr(p, "legs", None))


class GuardedRoute:
    """bfpilot.route with the no-6★ constraint on every plan request (delegates everything else)."""

    def __init__(self, base, guard: Guard):
        self._base = base
        self._guard = guard

    def __getattr__(self, name):
        return getattr(self._base, name)

    def _run(self, fn, g, req, *rest):
        gd = self._guard
        cells = battle_cells(g)
        gd.cells |= cells
        rq = guard_request(g, req, cells)
        gd.planned += 1
        out = fn(g, rq, *rest)
        p = out[0] if isinstance(out, tuple) else out
        if not _found(p):
            rq2, changed = release_items(rq)
            if changed:
                out2 = fn(g, rq2, *rest)
                p2 = out2[0] if isinstance(out2, tuple) else out2
                if _found(p2):
                    gd.lifted = True
                    out, p = out2, p2
        if _found(p):
            gd.found += 1
        return out

    def plan(self, g, req):
        return self._run(self._base.plan, g, req)

    def choose_plan(self, g, req):
        return self._run(self._base.choose_plan, g, req)

    def replay(self, g, req, legs):
        return self._base.replay(g, guard_request(g, req), legs)

    def safe_start(self, g, req):
        return self._base.safe_start(g, guard_request(g, req))


def wrap(route_mod):
    gd = current()
    if gd is None or route_mod is None or isinstance(route_mod, GuardedRoute):
        return route_mod
    return GuardedRoute(route_mod, gd)


# ----------------------------------------------------------------------------------------------------------
# messages / final checks
# ----------------------------------------------------------------------------------------------------------
def _cell_names(g, cells) -> str:
    out = []
    for c in sorted(cells or ()):
        gn = (getattr(g, "nodes", None) or {}).get(c) if g is not None else None
        out.append(f"{getattr(gn, 'label', '?')}{tuple(c)}")
    return "、".join(out)


def no_route_text(gd: Guard, ctx, g=None) -> str:
    items = []
    try:
        from bfpilot import policy_nodes as PN
        items = [f"{n}×{u}" for n, u in PN.carried_items(ctx)]
    except Exception:                                # noqa: BLE001
        pass
    back = [n for n, w in gd.status.excluded if "先行一步" in w]
    txt = (f"{gd.status.summary()} → 战斗类节点一律不走（{_cell_names(g, gd.cells) or '本层的作战类节点'}），"
           f"也不追猎；已试过放开零件预留，持有移动件 {('、'.join(items)) or '无（状态里没有）'}，"
           f"没有不经过战斗的出口路线")
    if back:
        txt += f"；{'、'.join(back)} 下一层开始才归队，本层等不到"
    return txt + "。不自动进战：请你决定（用别的零件 / 小八界随机传送 / 自己打 / 重开）"


def go_block(sel, data: dict, ctx) -> Optional[tuple[str, list]]:
    """(reason, cites) when the selected node would start a fight and no deployable 6★ is on hand."""
    s = blocked(ctx)
    if s is None:
        return None
    kind = (data or {}).get("kind")
    if kind in VAGUE_KINDS and not identified_safe_node(getattr(sel, "kind_text", ""), getattr(sel, "name", "")):
        return (f"{s.summary()}，这个节点仍未辨明，先查明类型或换路", list(CITES) + ["H-04"])
    kinds = {k.value for k in BATTLE_KINDS}
    hit = kind in kinds or bool((data or {}).get("forced_battle")) or battle_text(
        getattr(sel, "kind_text", ""), getattr(sel, "name", ""), (data or {}).get("label"))
    if not hit:
        return None
    return (f"{s.summary()}：这一步会进战斗，不前往（用户 2026-11-27 硬规则：没有能上场的六星不走战斗节点）",
            list(CITES) + ["H-04"])


# ----------------------------------------------------------------------------------------------------------
# 先行一步 pre-check (floor memory only: no map page on the event screen)
# ----------------------------------------------------------------------------------------------------------
def _mem_get(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def memory_graph(ctx):
    """FloorGraph of the current floor from state.floors (nodes, edges, player); None when memory is missing."""
    from bfpilot import route as R
    st = ctx.state
    mem = (st.floors or {}).get(str(st.floor))
    if mem is None:
        return None
    player = _mem_get(mem, "player_cell")
    if not player:
        return None
    player = tuple(player)
    nodes = {}
    for key, n in (_mem_get(mem, "nodes") or {}).items():
        cell = tuple(_mem_get(n, "cell") or [int(x) for x in str(key).split(",")])
        label = _mem_get(n, "label") or K.UNREAD.value
        kind = _mem_get(n, "kind")
        try:
            kind = K(kind) if kind is not None else T.node_kind(label)
        except Exception:                            # noqa: BLE001
            kind = T.node_kind(label)
        gn = T.GNode(cell=cell, kind=kind, label=label, visited=bool(_mem_get(n, "visited")),
                     badge=_mem_get(n, "badge"), detail=_mem_get(n, "detail") if not isinstance(
                         _mem_get(n, "detail"), dict) else None,
                     known=kind not in (K.UNSEEN, K.EXIT_UNSEEN, K.BOSS_UNSEEN))
        gn.passable = R._passable(gn)
        nodes[cell] = gn
    if player not in nodes:
        nodes[player] = T.GNode(cell=player, kind=K.EMPTY, label="○", visited=True, passable=True)
    adj: dict = {c: set() for c in nodes}
    for e in _mem_get(mem, "edges") or []:
        a, b = tuple(e[0]), tuple(e[1])
        if a in adj and b in adj:
            adj[a].add(b)
            adj[b].add(a)
    return T.FloorGraph(nodes=nodes, adj=adj, player=player, anchor=T.Anchor(player_cell=player))


def memory_request(ctx, g):
    from bfpilot import policy_nodes as PN
    st = ctx.state
    exits = {}
    for c, gn in g.nodes.items():                      # only exits SEEN as 险路尽头 / 险路小径 prove a way out
        if gn.kind in SAFE_EXIT_KINDS and c != g.player:
            exits[c] = T.ExitGoal(kind=gn.kind, value=1.0)
    items = []
    for n, u in PN.carried_items(ctx):
        spec = T.MOVE_ITEMS[n]
        if spec.pattern != "random":
            items.append(T.CarriedItem(name=n, uses_left=u, spec=spec))
    return T.PlanRequest(ap=int(st.ap or 0), items=items, exits=exits)


def safe_route_after(ctx, send: Optional[str] = None) -> tuple[Optional[bool], str]:
    """(True / False / None, why): after sending `send` (None = as is), a deployable 6★ is left or a battle-free
    route to an exit exists."""
    s = six_status(ctx, without=(send,) if send else ())
    if s.ok:
        return True, s.summary()
    ok, why = battle_free_exit(ctx)
    return ok, f"{s.summary()}{'，但' if ok else '，'}{why}"


def battle_free_exit(ctx) -> tuple[Optional[bool], str]:
    """(True / False / None, why): from floor memory, the current AP and the carried movers (reserves released), an
    exit is reachable without entering any battle-type node (None = memory / exits unknown)."""
    try:
        from bfpilot import route as R
        g = memory_graph(ctx)
        if g is None:
            return None, "本层地图记忆不全，判断不了派走后能不能不打仗"
        req = memory_request(ctx, g)
        if not req.exits:
            return None, "本层还不知道出口在哪，判断不了派走后能不能不打仗"
        p = R.plan(g, guard_request(g, req))
        if not _found(p):
            p = R.plan(g, release_items(guard_request(g, req))[0])
    except Exception as e:                           # noqa: BLE001 - cannot tell → the caller keeps the core
        return None, f"安全路线推演出错（{type(e).__name__}）"
    if _found(p):
        legs = " → ".join(f"{'步行' if lg.mode == 'walk' else lg.mode}→{tuple(lg.dst)}" for lg in p.legs)
        return True, f"不经过战斗也能走到出口（{legs}）"
    return False, f"本层没有不经过战斗的出口路线（行动力 {ctx.state.ap}、按持有的移动件算）"


def forward_send_block(ctx, op: Optional[str]) -> Optional[str]:
    """Reason to NOT send `op` to 先行一步: it is the last deployable 6★ and no battle-free route to an exit is proven
    with the movers on hand (False or unknown).  None = sending is fine (not the last 6★, or a safe route exists)."""
    if not NO6_ON or not op:
        return None
    n = _base(op)
    now = six_status(ctx)
    if n not in now.active:
        return None
    if six_status(ctx, without=(n,)).ok:
        return None
    ok, why = safe_route_after(ctx, n)
    if ok is True:
        return None
    return (f"{n} 是最后一个能上场的六星，派走后{why if ok is False else '：' + why} → 不派他，保核心 / 换派"
            f"（用户 2026-11-27：不能先派走最后的核心再进战）")


# ----------------------------------------------------------------------------------------------------------
# events
# ----------------------------------------------------------------------------------------------------------
def event_veto(ev, ctx, title, reason, cites):
    """(title, reason, cites): a battle-leading option is swapped for a non-battle one while no 6★ can deploy."""
    if title is None or blocked(ctx) is None:
        return title, reason, cites
    from bfpilot import policy_events as PE
    try:
        rows = PE.identify(ev, ctx).get("rows") or []
    except Exception:                                # noqa: BLE001
        rows = []
    opt = next((o for o in ev.options if PE.norm(o.title) == PE.norm(title)), None)
    if opt is None or not PE.leads_to_battle(opt, rows):
        return title, reason, cites
    s = blocked(ctx)
    safe = [o for o in ev.options if not PE.leads_to_battle(o, rows)]
    leave = PE.leave_option(safe) if safe else None
    alt = leave or (safe[0] if safe else None)
    why = f"{s.summary()}：「{title}」会进战斗"
    if alt is None:
        return None, f"{why}，这个事件没有不打仗的选项 → 不选，交给你（原理由：{reason}）", list(cites) + CITES
    return alt.title, f"{why} → 改选「{alt.title}」（原理由：{reason}）", list(cites) + CITES

"""bfpilot.safety - the last line of defence before any ark script is sent (DESIGN §10).  Owner: F.

Every ACT / WAIT decision goes through `vet()` before the engine compiles and executes it.  Policies are
expected to pick safe actions already; this module re-checks the invariants of DESIGN §0 independently, so
one buggy policy can never tap a forbidden button.

Pure functions only (no I/O, no network).  Depends on bfpilot.types; policy_common is optional (used for
life_for_rules / thresholds when it is importable, with a local conservative fallback).

Each check returns a Verdict(ok, rule, reason).  `rule` is the invariant id (H-xx / R-xx / DESIGN §) so the
log shows *why* something was blocked.
"""
from __future__ import annotations

import dataclasses
import math
import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from bfpilot import bank as BK
from bfpilot import jinwu as JW
from bfpilot import types as T
from bfpilot.types import (ActKind, Action, Ctx, Decision, DecisionKind, Page, PageKind, PopupKind, Safety, XY)


class SafetyError(Exception):
    """Raised by check_client: the requested mode/port combination would endanger the live game (H-01)."""


@dataclass
class Verdict:
    ok: bool
    rule: str = ""
    reason: str = ""

    def __bool__(self) -> bool:  # convenience: `if not vet(...)`
        return self.ok


OK = Verdict(True)


def _no(rule: str, reason: str) -> Verdict:
    return Verdict(False, rule, reason)


# ----------------------------------------------------------------------------------------------------------
# H-01: client / port rules
# ----------------------------------------------------------------------------------------------------------
def check_client(mode: str, port: Optional[int], live_flag: bool) -> None:
    """Raise SafetyError unless the combination is allowed.

    - port 17317 (the user's live daemon) only with mode 'live' AND the explicit --live flag;
    - mode 'live' only with --live;
    - offline mode never on 17317; fixture mode needs no port at all (None) and never 17317.
    """
    if mode not in ("live", "offline", "fixture"):
        raise SafetyError(f"unknown mode {mode!r}")
    if mode == "live":
        if not live_flag:
            raise SafetyError("live mode requires the explicit --live flag (H-01)")
        if port is not None and port != T.LIVE_PORT:
            raise SafetyError(f"live mode must use port {T.LIVE_PORT}, got {port}")
        return
    if port == T.LIVE_PORT:
        raise SafetyError(f"{mode} mode may never talk to the live daemon port {T.LIVE_PORT} (H-01)")
    if live_flag:
        raise SafetyError("--live given together with a non-live mode")


# ----------------------------------------------------------------------------------------------------------
# script parsing helpers
# ----------------------------------------------------------------------------------------------------------
_COORD = re.compile(r"^(\d{1,4}),(\d{1,4})$")

# commands always allowed inside a compiled script
_ALWAYS = {"tap", "tap?", "expect", "wait", "gone", "ready", "swipe", "drag", "skip", "cancel", "close",
           "scout", "mapscan", "parts", "utopia", "quiet", "dry"}   # parts: ark #34 零件清点; utopia: v10 UT-04
# commands allowed only on some pages
_CONDITIONAL = {"back", "confirm", "load"}
# explicitly rejected (documentation; anything not in the allowed sets is rejected anyway)
REJECTED = {"move", "choose", "rogue", "goto", "key", "open", "module", "craft", "deploy", "pausedeploy", "skill",
            "retreat", "battlemap", "cards", "waitcost", "waitkill", "stage", "mark", "stop", "reconnect", "text", "next",
            "until", "while", "if", "ifnot", "sleep", "seek", "json", "input", "adb", "shell"}

# statements whose arguments are tap/text targets
_TEXT_TARGET_CMDS = {"tap", "tap?", "expect", "gone", "wait"}
_WIDGET_CMDS = {"skip", "cancel", "close", "back", "confirm"}     # argument-less taps on an icon widget
_INPUT_CMDS = {"tap", "tap?", "swipe", "drag", "skip", "cancel", "close", "back", "confirm", "scout", "mapscan",
               "parts", "utopia"}


def statements(script: str) -> list[str]:
    """Split an ark script on ';' AND newlines (arkd.split_script splits on both), stripped, empties dropped.
    Splitting on ';' only let a newline inside an argument hide a second command from the whitelist
    (review fix 2026-11-10).  Quotes are not honoured here, which only makes the split stricter than ark's."""
    return [s.strip() for s in re.split(r"[;\n\r]", script or "") if s.strip()]


def _cmd(stmt: str) -> tuple[str, str]:
    parts = stmt.split(None, 1)
    return parts[0], (parts[1].strip() if len(parts) > 1 else "")


def _coord(s: str) -> Optional[XY]:
    m = _COORD.match(s.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def tap_points(script: str) -> list[XY]:
    """Every coordinate the script would touch: `tap x,y`, `tap? x,y`, and swipe/drag endpoints."""
    out: list[XY] = []
    for st in statements(script):
        cmd, arg = _cmd(st)
        if cmd in ("tap", "tap?"):
            xy = _coord(arg)
            if xy:
                out.append(xy)
        elif cmd in ("swipe", "drag"):
            for tok in arg.split()[:2]:
                xy = _coord(tok)
                if xy:
                    out.append(xy)
    return out


def _tap_coords_only(script: str) -> list[XY]:
    out = []
    for st in statements(script):
        cmd, arg = _cmd(st)
        if cmd in ("tap", "tap?"):
            xy = _coord(arg)
            if xy:
                out.append(xy)
    return out


def text_targets(script: str) -> list[str]:
    """Text targets inside the script (tap/tap?/expect/gone/wait), e.g. '确认购买', '@肉鸽确认'."""
    out = []
    for st in statements(script):
        cmd, arg = _cmd(st)
        if cmd not in _TEXT_TARGET_CMDS or not arg:
            continue
        if cmd == "wait":
            toks = arg.rsplit(None, 1)
            if len(toks) == 2 and re.fullmatch(r"\d+(\.\d+)?", toks[1]):
                arg = toks[0]
            elif re.fullmatch(r"\d+(\.\d+)?", arg):
                continue
        if _coord(arg):
            continue
        out.append(arg.lstrip("@").strip())
    return out


def has_input(script: str) -> bool:
    return any(_cmd(st)[0] in _INPUT_CMDS for st in statements(script))


# Additions to T.FORBIDDEN_TEXT (types.py is DESIGN Appendix T verbatim).  Safety review v0.2, 2026-11-10: ark's
# ALIASES resolve `tap @编队开始` to the MAA template StartButton2 (= 开始行动), `@肉鸽放弃` / `@肉鸽放弃确认` to the
# give-up buttons, `@快捷编队` / `@编队清空` / `@编队确认` / `@代理指挥开` to formation edits and auto-deploy; none
# of these names contains the words of T.FORBIDDEN_TEXT.  The raw MAA node names are listed too.
EXTRA_FORBIDDEN_TEXT: list[tuple[str, str]] = [
    (r"(?i)编队开始|startbutton", "H-04"),
    (r"(?i)快捷编队|编队清空|编队确认|quickformation|代理指挥|useprts|notuseprts", "H-04"),
    (r"放弃行动", "H-04"),                 # ark #57 battle_menu 「放弃行动@747,412」 = give up this battle: never
    (r"(?i)肉鸽放弃|abandon", "R-F-69"),
]


def forbidden_text_hit(s: str) -> Optional[tuple[str, str]]:
    """(pattern, rule) of the first FORBIDDEN_TEXT regex that matches s (spaces ignored), else None."""
    if not s:
        return None
    s2 = s.replace(" ", "")
    for pat, rule in list(T.FORBIDDEN_TEXT) + EXTRA_FORBIDDEN_TEXT:
        if re.search(pat, s) or re.search(pat, s2):
            return pat, rule
    return None


# ----------------------------------------------------------------------------------------------------------
# Q-RN-09 (用户 2026-11-13 「Yes, allow it」; 幻术杯 BV1aqWa66EUV 10:24): the ONE exception to FORBIDDEN_TEXT R-F-21
# 「离开黑池」.  types.py (DESIGN Appendix T verbatim) keeps the pattern; the exception lives here and in
# policy_events.gate_why, both asking policy_nodes.dead_end_leave_allowed (hunt floor, never 小八界误入 EV-17).
# It covers only an EVENT_OPTION / EVENT_CONFIRM on an EVENT page titled 险路尽头 that offers 「离开黑池」, with no cost and
# no other forbidden word in the text; script text targets (`tap 离开黑池`) stay forbidden everywhere.
# ----------------------------------------------------------------------------------------------------------
BLACK_POOL_RULE = "R-F-21"
BLACK_POOL_WORD = "离开黑池"
BLACK_POOL_EVENT = "险路尽头"
_BLACK_POOL_KINDS = (ActKind.EVENT_OPTION, ActKind.EVENT_CONFIRM)


def forbidden_rules_all(s: str) -> list[str]:
    """Every FORBIDDEN_TEXT rule whose regex matches s (spaces ignored)."""
    if not s:
        return []
    s2 = s.replace(" ", "")
    return [rule for pat, rule in list(T.FORBIDDEN_TEXT) + EXTRA_FORBIDDEN_TEXT
            if re.search(pat, s) or re.search(pat, s2)]


def only_black_pool(s: str) -> bool:
    """s hits FORBIDDEN_TEXT, and only through R-F-21 「离开黑池」 (no other forbidden word in it)."""
    rules = forbidden_rules_all(s)
    return bool(rules) and set(rules) == {BLACK_POOL_RULE} and BLACK_POOL_WORD in _norm(s)


def black_pool_leave_ok(ev: Any, ctx: Optional[Ctx]) -> bool:
    """Q-RN-09: `ev` is the 险路尽头 EventPage offering 「离开黑池」 and policy_nodes.dead_end_leave_allowed(ctx) holds
    (this floor's plan ends in 追猎; not 小八界误入).  Any doubt (no ctx, other event, import error) → False."""
    if ctx is None or not isinstance(ev, T.EventPage) or (ev.title or "").strip() != BLACK_POOL_EVENT:
        return False
    if not any(BLACK_POOL_WORD in _norm(o.title) for o in (ev.options or [])):
        return False
    try:
        from bfpilot import policy_nodes as _PN     # lazy: policy_nodes imports this module
        ok, _why = _PN.dead_end_leave_allowed(ctx)
        return bool(ok)
    except Exception:                                  # noqa: BLE001 - any doubt = no exception
        return False


def black_pool_action_ok(a: Optional[Action], page: Page, ctx: Optional[Ctx]) -> bool:
    """The action may carry 「离开黑池」 in its target / guards: an EVENT_OPTION / EVENT_CONFIRM without any cost on the
    险路尽头 event page, and black_pool_leave_ok()."""
    if a is None or a.kind not in _BLACK_POOL_KINDS or page.kind != PageKind.EVENT:
        return False
    if a.cost:
        return False
    return black_pool_leave_ok(page.payload, ctx)


def black_pool_xys(page: Page) -> set[XY]:
    """Tap points of the page's 「离开黑池」 actions that parse marked FORBIDDEN only for R-F-21 (and of no other
    forbidden element)."""
    drop: set[XY] = set()
    keep: set[XY] = set()
    for a in page.actions:
        if not (a.safety == Safety.FORBIDDEN or a.kind in (ActKind.FORBIDDEN, ActKind.BATTLE_START)):
            continue
        pts = set(_tap_coords_only(a.script)) | ({tuple(a.xy)} if a.xy else set())
        if a.rule == BLACK_POOL_RULE and a.kind != ActKind.BATTLE_START and only_black_pool(a.target):
            drop |= pts
        else:
            keep |= pts
    return drop - keep


# ark tap-target forms the pilot never writes and the checks below could not see through: `/regex/` (matches any
# on-screen word, e.g. /开.*动/), `:point` (a named point), `a|b` alternatives, `text+dx,dy` offsets.
_UNSAFE_TAP_FORM = re.compile(r"^/.*/$|^:|\||^.*\S\s*[+-]\d+,[+-]?\d+$")


# ----------------------------------------------------------------------------------------------------------
# page scopes, fixed taps, provenance
# ----------------------------------------------------------------------------------------------------------
def move_panel_open(page: Page) -> bool:
    if page.kind == PageKind.MAP and isinstance(page.payload, T.MapView) and page.payload.move_panel is not None:
        return True
    # LRG #44 (2026-11-12): the panel was open but the parse missed it (title covered by 「已切换移动方式」) and the
    # pilot re-tapped 1235,162 — now the 「直接耗尽」 button.  Any sign of the open panel counts (ark #23 markers,
    # the 直接耗尽 button, the 徒步跋涉 row): never tap 1235,162 then.
    blob = " ".join(list(getattr(page, "info", []) or []) +
                    [str(getattr(t, "text", t)) for t in (getattr(page, "texts", []) or [])])
    return any(k in blob for k in ("移动方式面板开着", "选择移动方式面板", "直接耗尽"))


def page_scopes(page: Page) -> set[str]:
    scopes = {"any"}
    if page.kind == PageKind.MAP:
        scopes.add("map")
        if move_panel_open(page):
            scopes.add("move_panel")
    elif page.kind == PageKind.FORMATION:
        scopes.add("formation")
    elif page.kind in (PageKind.INVESTMENT, PageKind.INVESTMENT_CONFIRM):
        scopes.add("investment")
    elif page.kind == PageKind.SHOP:
        scopes.add("shop")
    return scopes


# Safety-local zones on top of T.FORBIDDEN_ZONES (types.py is DESIGN Appendix T verbatim, so additions live here).
# 确认提取 / 确认投资 of the investment confirm dialog sit at 984,491 (investment_withdraw_confirm_1); the investment
# scope had zones only for 余额提取 / 投资入口 of the first page (review fix 2026-11-10, belt and braces for H-02).
EXTRA_ZONES: list[tuple[str, XY, int, str, str]] = [
    ("确认提取/确认投资", (984, 491), 40, "H-02", "investment"),
]


def zone_hit(xy: XY, page: Page, *, deposit_xy: Optional[XY] = None, withdraw_ok: bool = False
             ) -> Optional[tuple[str, str]]:
    """``deposit_xy``: the one tap point of an action bank_step_ok() allowed (the 金乌 CIV-61 deposit, user
    2026-11-11 20:00 金乌 wins; or a bank_mode='reserve' step, bfpilot.bank): only THAT point may sit in an H-02 zone,
    and only in the shop / investment scopes.  The 余额提取 zone is exempt only with ``withdraw_ok`` (a recomputed
    reserve withdraw step).  Every other rule and every other point are checked as before."""
    scopes = page_scopes(page)
    for name, centre, radius, rule, scope in list(T.FORBIDDEN_ZONES) + EXTRA_ZONES:
        if scope in scopes and T.near(xy, centre, radius):
            if rule == "H-02" and deposit_xy is not None and tuple(xy) == tuple(deposit_xy)                     and scope in ("shop", "investment") and (name != "余额提取" or withdraw_ok):    # withdraw spot: reserve only
                continue
            return name, rule
    return None


def jinwu_deposit_ok(a: Optional[Action], page: Page, ctx: Optional[Ctx]) -> bool:
    """user 2026-11-11 20:00 金乌 wins — the narrowest exception to H-02: 金乌 CIV-61 「六层存 30 锭」.
    True only for an ActKind.INVEST_DEPOSIT action that bfpilot.jinwu.deposit_step_ok accepts (one coordinate tap on
    the deposit path of this page: the shop's bank entry / 投资入口 / the 投资 dialog's confirm, on the rule's floor,
    with the cash and the amount checked).  Only in bank_mode 'guide' (the default); 'off' / 'reserve' turn it off."""
    if a is None or ctx is None or a.kind != ActKind.INVEST_DEPOSIT:
        return False
    return BK.step_ok(a, page, ctx)


def bank_step_ok(a: Optional[Action], page: Page, ctx: Optional[Ctx]) -> bool:
    """Every bank tap the pilot may make (bfpilot.bank.step_ok): guide → the 金乌 CIV-61 deposit step; reserve → the
    one tap bank.plan_for_page() recomputes for this page and state (BANK_RESERVE); off → none."""
    try:
        return BK.step_ok(a, page, ctx)
    except Exception:                                  # noqa: BLE001 - any doubt = no exception
        return False


_FIXED_FOR: dict[str, set[PageKind]] = {
    "blank_continue": {PageKind.TRIVIAL},
    "loot_done_ok": {PageKind.TRIVIAL},
    "harvest_ok": {PageKind.TRIVIAL},
    "map_blank": {PageKind.MAP},
    "map_zoom_out": {PageKind.MAP},
    "map_locate": {PageKind.MAP},
    "move_panel_open": {PageKind.MAP},
    "recruit_done_enter": {PageKind.RECRUIT_DONE},
    "commission_close": {PageKind.COMMISSION},
    "part_detail_close": {PageKind.PART_DETAIL},
}


def fixed_taps_for(page: Page) -> set[XY]:
    out = set()
    for name, xy in T.FIXED_TAPS.items():
        if page.kind not in _FIXED_FOR.get(name, set()):
            continue
        if name == "move_panel_open" and move_panel_open(page):
            continue          # 1235,162 only while the panel is CLOSED (H-09)
        out.add(tuple(xy))
    return out


def _payload_xys(obj: Any, out: set, depth: int = 0) -> None:
    """Collect every XY-looking value under fields named '*xy*', 'avatars', 'empty_slots' of the payload."""
    if obj is None or depth > 6:
        return
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        for f in dataclasses.fields(obj):
            v = getattr(obj, f.name)
            if f.name.endswith("xy") or f.name in ("avatars", "empty_slots"):
                _add_xy(v, out)
            if isinstance(v, (list, tuple, dict)) or dataclasses.is_dataclass(v):
                _payload_xys(v, out, depth + 1)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            if dataclasses.is_dataclass(v):
                _payload_xys(v, out, depth + 1)
    elif isinstance(obj, dict):
        for v in obj.values():
            if dataclasses.is_dataclass(v):
                _payload_xys(v, out, depth + 1)


def _add_xy(v: Any, out: set) -> None:
    if isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(i, int) for i in v):
        if v != (0, 0) and list(v) != [0, 0]:
            out.add((int(v[0]), int(v[1])))
    elif isinstance(v, (list, tuple)):
        for i in v:
            _add_xy(i, out)


def page_xys(page: Page, *, include_forbidden: bool = False) -> set[XY]:
    """Coordinates parsed from THIS observation: action xys / action script points, payload xys, widgets."""
    out: set[XY] = set()
    for a in page.actions:
        if not include_forbidden and (a.safety == Safety.FORBIDDEN or a.kind in (ActKind.FORBIDDEN, ActKind.BATTLE_START)):
            continue
        if a.xy:
            out.add(tuple(a.xy))
        for xy in tap_points(a.script):
            out.add(xy)
    _payload_xys(page.payload, out)
    for xy in (page.widgets or {}).values():
        _add_xy(tuple(xy), out)
    return out


def forbidden_xys(page: Page) -> set[XY]:
    out: set[XY] = set()
    for a in page.actions:
        if a.safety == Safety.FORBIDDEN or a.kind in (ActKind.FORBIDDEN, ActKind.BATTLE_START):
            if a.xy:
                out.add(tuple(a.xy))
            for xy in _tap_coords_only(a.script):
                out.add(xy)
    if page.kind == PageKind.MAP and isinstance(page.payload, T.MapView) and page.payload.move_panel:
        if page.payload.move_panel.exhaust_xy:
            out.add(tuple(page.payload.move_panel.exhaust_xy))
    for attr in ("investment_xy", "withdraw_xy", "deposit_xy", "start_xy", "giveup_xy"):
        v = getattr(page.payload, attr, None)
        if v and page.kind in (PageKind.SHOP, PageKind.INVESTMENT, PageKind.FORMATION, PageKind.ROGUE_MAIN):
            if attr == "giveup_xy" and page.kind != PageKind.ROGUE_MAIN:
                continue
            if attr == "start_xy" and page.kind != PageKind.FORMATION:
                continue
            out.add(tuple(v))
    return out


def _safe_rect(page: Page) -> tuple[int, int, int, int]:
    mv = page.payload if isinstance(page.payload, T.MapView) else None
    if mv is not None and (mv.selected is not None or mv.panel_covers_map):
        return T.MAP_SAFE_RECT_PANEL_OPEN
    return T.MAP_SAFE_RECT


def provenance_ok(xy: XY, action: Action, page: Page) -> bool:
    """H-08: the tap point comes from this page, a FIXED_TAPS entry valid here, or (SELECT_NODE only) a
    computed node coordinate inside the safe map rectangle."""
    xy = (int(xy[0]), int(xy[1]))
    if xy in page_xys(page) or xy in fixed_taps_for(page):
        return True
    if action.kind == ActKind.SELECT_NODE and page.kind == PageKind.MAP:
        return T.in_rect(xy, _safe_rect(page))
    return False


def _swipe_ok(stmt_arg: str, verb: str) -> bool:
    toks = stmt_arg.split()
    if len(toks) < 2:
        return False
    a, b = _coord(toks[0]), _coord(toks[1])
    if not a or not b:
        return False
    for frm, to, v in T.SWIPES.values():
        if v == verb and tuple(frm) == a and tuple(to) == b:
            return True
    return False


# ----------------------------------------------------------------------------------------------------------
# scan_script: command whitelist + text + zones (no provenance)
# ----------------------------------------------------------------------------------------------------------
def _mode_of(ctx: Optional[Ctx]) -> str:
    try:
        return ctx.state.mode if ctx is not None else "live"
    except AttributeError:
        return "live"


def scan_script(script: str, page: Page, ctx: Optional[Ctx], *, deposit_xy: Optional[XY] = None,
                withdraw_ok: bool = False) -> Verdict:
    """Command whitelist (§5.1), FORBIDDEN_TEXT on text targets, FORBIDDEN_ZONES on every tap point,
    whitelisted swipes only.  `load` only offline; `back` only on ENEMY_INTEL / COMMISSION / COLLECTIBLES;
    `confirm` only on POPUP BOX_FULL / NO_ESCAPE; `scout` / `mapscan` only on the map with the move panel closed."""
    starts = battle_start_points(page)
    for st in statements(script):
        cmd, arg = _cmd(st)
        if cmd in REJECTED or (cmd not in _ALWAYS and cmd not in _CONDITIONAL):
            return _no("§5.1", f"ark command '{cmd}' is not whitelisted")
        if cmd == "utopia" and page.kind == PageKind.MAP and getattr(page.payload, "selected", None) is not None:
            # v10 UT-04: the 详情框 icon sits next to the floor title; a node panel open shifts the map
            return _no("§5.1", "'utopia' only on the map with no node panel open")
        if cmd == "parts" and page.kind == PageKind.SHOP:
            from .appraisal import shop_can_inspect
            if not shop_can_inspect(page) or script.strip() != "parts":
                return _no("§5.1", "商店清点需要已核实的零件箱入口及独立读取命令")
            continue
        if cmd in ("scout", "mapscan", "parts", "utopia") and (page.kind != PageKind.MAP or move_panel_open(page)):
            # both are ark macros that tap map nodes / drag the map: anywhere else their taps land on whatever
            # that page has there (safety review v0.2, 2026-11-10)
            return _no("§5.1", f"'{cmd}' taps map nodes: only on the map with the move panel closed "
                               f"(page {page.kind.value})")
        if cmd == "load" and _mode_of(ctx) == "live":
            return _no("H-01", "'load' is for offline mode only")
        if cmd == "back" and page.kind not in (PageKind.ENEMY_INTEL, PageKind.COMMISSION, PageKind.COLLECTIBLES):
            return _no("§5.1", f"'back' is not allowed on page {page.kind.value}")
        if cmd == "confirm":
            pk = getattr(page.payload, "kind", None)
            if not (page.kind == PageKind.POPUP and pk in (PopupKind.BOX_FULL, PopupKind.NO_ESCAPE)):
                return _no("§5.1", "'confirm' only on BOX_FULL / NO_ESCAPE popups")
        if cmd in ("swipe", "drag") and not _swipe_ok(arg, cmd):
            return _no("§5.2", f"gesture '{st}' is not in SWIPES")
        if cmd in ("tap", "tap?") and not arg:
            return _no("§5.1", "tap without a target")
        if cmd in ("tap", "tap?") and not _coord(arg) and _UNSAFE_TAP_FORM.search(arg.strip()):
            return _no("H-08", f"tap target form '{arg}' (regex / :point / a|b / offset) is never used by the pilot")
        if cmd in _WIDGET_CMDS:
            # widget commands tap wherever ark finds the icon at execution time: the widget must have been seen on
            # THIS page (H-08) and must not sit on the 直接耗尽行动力 / 开始行动 spots in any page scope (review
            # 2026-11-10: a template false positive was the one tap that no coordinate check covered)
            wxy = (page.widgets or {}).get(cmd)
            if wxy is None:
                return _no("H-08", f"widget command '{cmd}' but no '{cmd}' widget was seen on this page")
            for name, centre, radius, rule, _scope in list(T.FORBIDDEN_ZONES) + EXTRA_ZONES:
                if rule in ("H-03", "H-04") and T.near(tuple(wxy), centre, radius):
                    return _no(rule, f"'{cmd}' widget at {wxy[0]},{wxy[1]} is on the forbidden spot '{name}'")
            for sp in starts:
                if T.near(tuple(wxy), sp, START_BUTTON_RADIUS):
                    return _no("H-04", f"'{cmd}' widget at {wxy[0]},{wxy[1]} is next to 开始行动 ({sp[0]},{sp[1]})")
    for t in text_targets(script):
        hit = forbidden_text_hit(t)
        if hit:
            return _no(hit[1], f"script text target '{t}' matches forbidden /{hit[0]}/")
    for xy in tap_points(script):
        z = zone_hit(xy, page, deposit_xy=deposit_xy, withdraw_ok=withdraw_ok)
        if z:
            return _no(z[1], f"tap {xy[0]},{xy[1]} is inside the forbidden zone '{z[0]}'")
        for sp in starts:
            if T.near(xy, sp, START_BUTTON_RADIUS):
                return _no("H-04", f"tap {xy[0]},{xy[1]} is next to 开始行动 ({sp[0]},{sp[1]}) on a "
                                   f"{page.kind.value} page")
    return OK


# H-04 on EVERY page kind (safety review v0.2, 2026-11-10): the formation zone of T.FORBIDDEN_ZONES only applies
# when the page was classified as FORMATION.  If ark / parse ever call the formation something else, the button
# is still visible: every 开始行动 / 开始突袭 seen on this observation (BATTLE_START actions, OCR words, `X@x,y` in
# the info lines, the formation payload) is a no-go spot for every tap, swipe endpoint and widget.  The button is
# ~280 px wide, so the radius is larger than the formation zone's 70 px.
START_BUTTON_RADIUS = 120
_START_WORDS = re.compile(r"开始行动|开始突袭")


def battle_start_points(page: Page) -> list[XY]:
    pts: list[XY] = []
    for a in page.actions or []:
        if a.kind == ActKind.BATTLE_START and a.xy:
            pts.append((int(a.xy[0]), int(a.xy[1])))
    for t in page.texts or []:
        if _START_WORDS.search((t.t or "").replace(" ", "")):
            pts.append((int(t.x), int(t.y)))
    for ln in page.info or []:
        for m in re.finditer(r"(?:开始行动|开始突袭)[^@\s|]{0,6}@(\d{1,4}),(\d{1,4})", ln):
            pts.append((int(m.group(1)), int(m.group(2))))
    sxy = getattr(page.payload, "start_xy", None) if page.kind == PageKind.FORMATION else None
    if sxy:
        pts.append((int(sxy[0]), int(sxy[1])))
    return list(dict.fromkeys(pts))


# ----------------------------------------------------------------------------------------------------------
# helpers for vet
# ----------------------------------------------------------------------------------------------------------
_DEFAULT_NEVER_DISCARD = ["结构性原理", "简易遥控器", "坎诺特特快", "力反馈方向盘", "板藤", "回声玉米", "种子",
                          "白模鸟", "白模狗", "涂装黎博利", "涂装佩洛", "涂装阿戈尔", "涂装坎诺特", "笼控器",
                          "一次性喷气背包", "老妈妈的融雪", "坎诺特的触须"]


def _pd_get(ctx: Optional[Ctx], dotted: str, default: Any) -> Any:
    pd = getattr(ctx, "pd", None) if ctx is not None else None
    if pd is None:
        return default
    try:
        if hasattr(pd, "get"):
            v = pd.get(dotted, None) if not isinstance(pd, dict) else _dict_get(pd, dotted)
            return default if v is None else v
    except Exception:
        return default
    return default


def _dict_get(d: dict, dotted: str) -> Any:
    cur: Any = d
    for k in dotted.split("."):
        if not isinstance(cur, dict) or k not in cur:
            return None
        cur = cur[k]
    return cur


# ----------------------------------------------------------------------------------------------------------
# hard floors that policy data (policy_data.json or a squad-profile overlay) may tighten but never loosen
# (safety review v0.3, 2026-11-10).  The overlay loader clamps / restores the same keys (profiles.enforce_protected);
# these checks do not rely on it: README §5 「硬规则写在代码里，不能通过改 json 或 config 放宽」.
# ----------------------------------------------------------------------------------------------------------
SETTLEMENT_MIN_LIFE = 8              # H-06: life ≤7 → never a 居民据点 (user rule)
PEACE_GUARD_MIN_LIFE = 8             # H-06: life ≤7 → never 「守卫和平！」 (it teleports into the 据点)
SETTLEMENT_FLOORS = frozenset({2, 4, 5})   # floors where 居民据点 spawn (policy_data node_value.<n>.settlement)
# WIN-LIFE-H06 (user 2026-11-15 「以他们为准，不要在意生命值」, after 「如果最后赢了，就接纳他们的所有决策」; 飘渺 BV1f7WD6KEwu
# F4 和平守卫者 at life 2 → 据点, won): the ≤7 floor of H-06 drops to 1 — an unknown / stale life still reads 0 (blocked)
WIN_LIFE_H06_ON = True


def _finite(v: Any) -> Optional[float]:
    """A finite number from policy data (int / float / numeric text), else None.  bool, NaN, ±inf → None."""
    if isinstance(v, bool) or v is None:
        return None
    if not isinstance(v, (int, float)):
        try:
            v = float(str(v).strip())
        except (TypeError, ValueError):
            return None
    return float(v) if math.isfinite(v) else None


def life_floor(ctx: Optional[Ctx], dotted: str, floor: int) -> int:
    """thresholds.<key> as an int, never below `floor`; missing / garbled / non-finite → `floor`.  int() of a
    profile's Infinity used to raise OverflowError in the middle of vet()."""
    v = _finite(_pd_get(ctx, dotted, None))
    return max(int(floor), int(v)) if v is not None else int(floor)


def _pd_values(ctx: Optional[Ctx], dotted: str) -> list:
    """The value at `dotted` in the active policy data and, when a squad profile is merged in, in the plain file
    too (policy_common.PolicyData.base).  [] when there is no policy data at all."""
    pd = getattr(ctx, "pd", None) if ctx is not None else None
    if pd is None:
        return []
    out = [_pd_get(ctx, dotted, None)]
    base = getattr(pd, "base", None)
    if isinstance(base, dict) and base is not getattr(pd, "raw", None):
        out.append(_dict_get(base, dotted))
    return out


def settlement_floor(ctx: Optional[Ctx], floor: Optional[int]) -> bool:
    """居民据点 can spawn on this floor.  True for an unknown floor, a floor of SETTLEMENT_FLOORS, a floor whose
    node_value table is missing / not a table, or whose 'settlement' score is a number in the active data OR in the
    plain policy_data (a profile cannot declare 「本层不出据点」 to switch the H-06 / R-F-67 gate off)."""
    if floor is None:
        return True
    try:
        fl = int(floor)
    except (TypeError, ValueError):
        return True
    if fl in SETTLEMENT_FLOORS:
        return True
    vals = _pd_values(ctx, f"node_value.{fl}")
    if not vals:
        return True
    for tbl in vals:
        if not isinstance(tbl, dict) or _finite(tbl.get("settlement")) is not None:
            return True
    return False


def life_for_rules(state: Any) -> int:
    """Life for H-06-type rules: unknown or stale -> 0 (treated as <=7).  Uses policy_common when present."""
    try:
        from bfpilot import policy_common  # type: ignore
        fn = getattr(policy_common, "life_for_rules", None)
        if fn is not None:
            v = fn(state)
            if isinstance(v, int):
                return v
    except Exception:
        pass
    life = getattr(state, "life", None)
    if life is None or getattr(state, "life_stale", True):
        return 0
    return int(life)


def _norm(s: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKC", s or "").replace(" ", "")


def never_discard_hit(name: str, ctx: Optional[Ctx]) -> Optional[str]:
    """H-11.  The code list ∪ policy_data.never_discard ∪ the plain file's list (safety review v0.3: a profile
    overlay that replaced the list could otherwise drop 结构性原理 & co.)."""
    lst: list = list(_DEFAULT_NEVER_DISCARD)
    for v in _pd_values(ctx, "never_discard"):
        if isinstance(v, (list, tuple)):
            lst += [x for x in v if isinstance(x, str)]
    n = _norm(name).strip("“”\"「」")
    for item in lst:
        i = _norm(str(item)).strip("“”\"「」")
        if i and (i == n or i in n):
            return str(item)
    return None


def _floor_of(page: Page, st: Any) -> Optional[int]:
    if page.hud is not None and page.hud.floor is not None:
        return page.hud.floor
    return getattr(st, "floor", None)


def _settlement_floor(ctx: Optional[Ctx], floor: Optional[int]) -> bool:
    """Kept for callers of v0.2; see settlement_floor (unknown floor or no policy data → True)."""
    return settlement_floor(ctx, floor)


def _is_settlement_text(s: str) -> bool:
    s = s or ""
    return ("居民" in s and "据点" in s) or s.strip() in ("“居民”据点", '"居民"据点', "居民据点")


def _known(*vals: Optional[int]) -> Optional[int]:
    for v in vals:
        if v is not None:
            return v
    return None


def _cost_ok(action: Action, page: Page, ctx: Optional[Ctx]) -> Verdict:
    if not action.cost:
        return _no("§10.7", "COSTLY action without a filled cost")
    st = ctx.state if ctx is not None else None
    hud = page.hud
    pl = page.payload
    for key, amount in action.cost.items():
        if key in ("relic", "part") and action.kind == ActKind.EXCHANGE_GIVE:
            expected = "收藏品" if key == "relic" else "零件"
            owned = (st.relics if key=="relic" else [p.name for p in st.parts]) if st else []
            if (page.kind != PageKind.EXCHANGE or not isinstance(pl,T.ExchangePage)
                    or pl.what != expected or amount != 1 or action.target != pl.selected
                    or pl.selected not in owned or not pl.effect or not pl.selected_slot
                    or pl.selected_slot != action.meta.get("slot") or pl.confirm_xy != action.xy):
                return _no("§10.7", "交换物品、数量或选中位置无法核对")
        if key in ("originite", "orundum", "源石", "至纯源石", "合成玉"):
            return _no("H-05", f"cost in {key} is never allowed")
        if amount is None:
            return _no("§10.7", f"cost {key} is unknown")
        if amount <= 0:
            continue
        if key == "ingots":
            have = _known(getattr(hud, "ingots", None), getattr(pl, "ingots", None), getattr(st, "ingots", None))
            if have is None:
                aff = list(getattr(pl, "affordable", None) or []) if isinstance(getattr(pl, "affordable", None), list) else []
                marked = action.meta.get("affordable") is True or (action.target and action.target in aff)
                if not marked:
                    for it in getattr(pl, "items", []) or []:
                        if getattr(it, "name", None) == action.target and getattr(it, "affordable", None) is True:
                            marked = True
                if not marked:
                    return _no("§10.7", f"ingots unknown; cannot verify the cost {amount}")
            elif amount > have:
                return _no("§10.7", f"needs {amount} ingots, have {have}")
        elif key == "hope":
            have = _known(getattr(pl, "hope", None) if page.kind == PageKind.RECRUIT else None,
                          getattr(hud, "hope", None), getattr(st, "hope", None))
            if have is None:
                return _no("§10.7", f"hope unknown; cannot verify the cost {amount}")
            if page.kind == PageKind.RECRUIT and action.kind == ActKind.RECRUIT_CONFIRM \
                    and getattr(pl, "detail_name", None) and getattr(pl, "hope", None) is not None:
                # A selected card (左侧详情) is previewed: the page already shows hope − cost and marks every card
                # ✗希望不足 (rogue7 0531→0532: 维什戴尔 4 → 希望=2/6; 0540→0541: 机械师 2 → 希望=0/6).  The confirm is
                # affordable iff that preview is not negative.  Integration fix 2026-11-10.
                if pl.hope < 0:
                    return _no("§10.7", f"needs {amount} hope, preview after it is {pl.hope}")
                continue
            if amount > have:
                return _no("§10.7", f"needs {amount} hope, have {have}")
        elif key == "ap":
            have = _known(getattr(hud, "ap", None), getattr(st, "ap", None))
            if have is None:
                return _no("§10.7", f"AP unknown; cannot verify the cost {amount}")
            if amount > have:
                return _no("§10.7", f"needs {amount} AP, have {have}")
    return OK


def _guard_text(g: str) -> str:
    return (g or "").replace(" ", "")


def _item_go_verified(action: Action, page: Page, ctx: Optional[Ctx]) -> Verdict:
    st = ctx.state if ctx is not None else None
    if st is None or st.loaded_verified_step is None or not st.loaded_item:
        return _no("H-09", "item GO without a verified loaded item (open the move panel and check (装载中) first)")
    # the verification must be newer than the last executed GO
    for rec in reversed(st.decisions):
        if rec.step <= st.loaded_verified_step:
            break
        if rec.label and rec.outcome in ("ok", "acted") and rec.script and "加工品前往" in rec.script:
            return _no("H-09", "an item GO already happened since the loaded item was verified; re-verify")
    pend = st.pending
    want = (pend.data.get("mode") if pend is not None and isinstance(pend.data, dict) else None)
    if want and want not in ("walk", st.loaded_item):
        return _no("H-09", f"planned item {want} but verified loaded item is {st.loaded_item}")
    if page.hud is not None and page.hud.move_mode == "walk":
        return _no("H-09", "HUD says 徒步 but the GO is an item move")
    return OK


# ----------------------------------------------------------------------------------------------------------
# vet
# ----------------------------------------------------------------------------------------------------------
_FORMATION_SIDE_VARIANTS = ("viewing", "none_selected")
# squad-pick variants that are a RECRUIT (a collectible's free operator, a temporary recruit), not the battle
# squad.  Any other variant - including one parse does not know yet - is the battle side: no input.
RECRUIT_SQUAD_VARIANTS = ("temp_recruit", "boost_recruit")
_PICK_MODE_KINDS = {ActKind.MEMBER, ActKind.SKILL, ActKind.PICK_CARD, ActKind.SQUAD_CONFIRM, ActKind.SCROLL,
                    ActKind.WAIT}


def pick_mode_effective(ctx: Optional[Ctx], formation_picks: bool) -> bool:
    """Always False.  User rule 11-10 18:20 (（手动操作偏好）): the pilot never picks operators or skills for a
    battle and never presses 开始行动, in any mode.  `pilot.py --formation-picks` is a usage error and the engine
    hands the formation over, but until the safety review of v0.2 this gate still let member/skill taps through
    when config.formation_mode == 'pick_squad_and_skills' AND formation_picks was passed by a caller.  Closed:
    config.formation_mode and the flag are ignored here (kept as parameters for the callers' signatures)."""
    return False


def vet(decision: Decision, page: Page, ctx: Optional[Ctx], *, user_choice: bool = False,
        formation_picks: bool = False, new_run: bool = False, actions_taken: Optional[int] = None) -> Verdict:
    """DESIGN §10, in order.  STOP / HANDOVER / DONE pass; ACT / WAIT are checked."""
    # 1. kind
    if decision.kind in (DecisionKind.STOP, DecisionKind.HANDOVER, DecisionKind.DONE):
        return OK
    a = decision.action
    if a is None:
        return _no("§10.1", f"{decision.kind.value} decision without an action")
    script = a.script or ""
    if decision.kind == DecisionKind.WAIT:
        if has_input(script):
            return _no("§10.1", "a WAIT decision may not contain input")
        return scan_script(script, page, ctx)

    # user 2026-11-11 20:00 金乌 wins: the 金乌 CIV-61 deposit step (INVEST_DEPOSIT) is the only action that may
    # touch an H-02 spot; any other INVEST_DEPOSIT is refused outright
    if a.kind == ActKind.INVEST_DEPOSIT and not jinwu_deposit_ok(a, page, ctx):
        return _no("H-02", "INVEST_DEPOSIT outside the 金乌 CIV-61 deposit rule (floor / cash / page / amount)")
    # bank_mode='reserve' (bfpilot.bank): a BANK_RESERVE step passes only when it is the recomputed plan's one tap
    if a.kind == ActKind.BANK_RESERVE and not bank_step_ok(a, page, ctx):
        return _no("H-02", "BANK_RESERVE outside bank_mode=reserve's recomputed step (mode / page / numbers / tap)")
    dep_xy = tuple(a.xy) if a.kind in (ActKind.INVEST_DEPOSIT, ActKind.BANK_RESERVE) and a.xy else None
    wd_ok = dep_xy is not None and BK.withdraw_step(a)

    # 2. action safety tag
    if a.kind in (ActKind.FORBIDDEN, ActKind.BATTLE_START):
        return _no(a.rule or "H-04" if a.kind == ActKind.BATTLE_START else (a.rule or "§10.2"),
                   f"action kind {a.kind.value} is never executed")
    if a.safety == Safety.FORBIDDEN:
        return _no(a.rule or "§10.2", f"action '{a.label}' is FORBIDDEN")
    if a.safety == Safety.NEEDS_USER:
        allowed = user_choice or (new_run and page.kind in (PageKind.ROGUE_MAIN, PageKind.DIFFICULTY))
        if not allowed:
            return _no(a.rule or "§5.3", f"action '{a.label}' needs the user's choice (pilot.py do …)")

    # 3. forbidden text on target and script text targets
    # (Q-RN-09: 「离开黑池」 alone passes only on the 险路尽头 page of a hunting floor, black_pool_action_ok)
    bp_ok: Optional[bool] = None

    def _bp() -> bool:
        nonlocal bp_ok
        if bp_ok is None:
            bp_ok = black_pool_action_ok(a, page, ctx)
        return bp_ok
    if a.kind not in (ActKind.CANCEL, ActKind.CLOSE, ActKind.WAIT):
        hit = forbidden_text_hit(a.target)
        if hit and not (only_black_pool(a.target) and _bp()):
            return _no(hit[1], f"target '{a.target}' matches forbidden /{hit[0]}/")
    hit = forbidden_text_hit(a.label) if a.kind not in (ActKind.CANCEL, ActKind.CLOSE, ActKind.WAIT) else None
    if hit and hit[1] in ("H-02", "H-03", "H-04", "H-05"):
        return _no(hit[1], f"label '{a.label}' matches forbidden /{hit[0]}/")
    for g in a.guards:
        h = forbidden_text_hit(g)
        if h and not (only_black_pool(g) and _bp()):
            return _no(h[1], f"guard '{g}' matches forbidden /{h[0]}/")

    # 4 + 5. zones and command whitelist (scan_script)
    pts = tap_points(script)
    if a.xy and tuple(a.xy) not in pts and a.kind != ActKind.SCROLL:
        pts_all = pts + [tuple(a.xy)]
    else:
        pts_all = pts
    starts = battle_start_points(page)
    for xy in pts_all:
        z = zone_hit(xy, page, deposit_xy=dep_xy, withdraw_ok=wd_ok)
        if z:
            return _no(z[1], f"tap {xy[0]},{xy[1]} is inside the forbidden zone '{z[0]}'")
        for sp in starts:
            if T.near(tuple(xy), sp, START_BUTTON_RADIUS):
                return _no("H-04", f"tap {xy[0]},{xy[1]} is next to 开始行动 ({sp[0]},{sp[1]})")
    v = scan_script(script, page, ctx, deposit_xy=dep_xy, withdraw_ok=wd_ok)
    if not v.ok:
        return v

    # 6. provenance (H-08) + never reuse a forbidden element's coordinate
    bad = forbidden_xys(page)
    if dep_xy is not None:                             # the bank step bank_step_ok allowed (金乌 CIV-61 / reserve)
        bad.discard(dep_xy)
    if a.kind in _BLACK_POOL_KINDS and _bp():          # Q-RN-09: the 「离开黑池」 option parse marked R-F-21
        bad -= black_pool_xys(page)
    for xy in _tap_coords_only(script):
        if xy in bad:
            return _no("H-08", f"tap {xy[0]},{xy[1]} is the coordinate of a forbidden element on this page")
        if not provenance_ok(xy, a, page) and not (
                a.kind == ActKind.BANK_RESERVE and xy == dep_xy and xy in page_xys(page, include_forbidden=True)):
            # (reserve: the approved 确认提取 point exists on this page only as a parse-FORBIDDEN action)
            return _no("H-08", f"tap {xy[0]},{xy[1]} does not come from this page / FIXED_TAPS")

    # 7. costs
    if a.safety == Safety.COSTLY:
        v = _cost_ok(a, page, ctx)
        if not v.ok:
            return v
    for key in (a.cost or {}):
        if key in ("originite", "orundum", "源石", "至纯源石", "合成玉"):
            return _no("H-05", f"cost in {key} is never allowed")

    # 8. page-specific invariants
    v = _page_invariants(a, script, page, ctx, formation_picks=formation_picks, new_run=new_run)
    if not v.ok:
        return v

    # 9. limits + loop detector
    cfg = getattr(ctx, "config", None)
    st = getattr(ctx, "state", None)
    if actions_taken is None and st is not None:
        actions_taken = st.counters.get("actions_this_run", 0)
    max_actions = getattr(cfg, "max_actions_per_run", 200)
    if actions_taken is not None and actions_taken >= max_actions:
        return _no("§10.9", f"action limit reached ({actions_taken} >= {max_actions})")
    if st is not None and page.signature and a.kind != ActKind.WAIT:
        if st.last_page_sig == page.signature and st.last_label == a.label and st.repeat_count >= 2:
            return _no("§10.9", f"loop: '{a.label}' on the same page 3 times")
    return OK


ITEM_POPUP_RADIUS = 30
_CARD_BUTTON_RE = re.compile(r"(丢弃|装载零件)[^@\s|]{0,6}@(\d{1,4}),(\d{1,4})")


def _item_popup_ok(a: Action, script: str, page: Page) -> Verdict:
    """ark #57-5 (gap 4) item card over the page: one CLOSE tap at the card's ✕ (± ITEM_POPUP_RADIUS px), nothing
    else; never on / next to a card button 丢弃 / 装载零件 (seen in the info lines or the OCR of this page)."""
    close = getattr(page.payload, "close_xy", None)
    pts = _tap_coords_only(script)
    if a.kind != ActKind.CLOSE or close is None or len(pts) != 1:
        return _no("H-07", "item card popup: only one tap on its ✕")
    x, y = pts[0]
    if abs(x - close[0]) > ITEM_POPUP_RADIUS or abs(y - close[1]) > ITEM_POPUP_RADIUS:
        return _no("H-07", f"item card popup: tap {x},{y} is not its ✕ ({close[0]},{close[1]})")
    buttons = [(int(m.group(2)), int(m.group(3))) for ln in page.info or [] for m in _CARD_BUTTON_RE.finditer(ln)]
    buttons += [(int(t.x), int(t.y)) for t in page.texts or [] if re.search(r"丢弃|装载零件", t.t or "")]
    for bx, by in buttons:
        if abs(x - bx) <= ITEM_POPUP_RADIUS and abs(y - by) <= ITEM_POPUP_RADIUS:
            return _no("H-11", f"item card popup: tap {x},{y} is on a card button ({bx},{by}: 丢弃 / 装载零件)")
    return OK


def _page_invariants(a: Action, script: str, page: Page, ctx: Optional[Ctx], *, formation_picks: bool,
                     new_run: bool) -> Verdict:
    st = getattr(ctx, "state", None)
    inp = has_input(script)
    pk = page.kind

    # H-07: unknown page -> no input at all
    if pk == PageKind.UNKNOWN and inp:
        return _no("H-07", "no input on an unknown page (stop and ask)")
    # H-04: battle pages -> nothing
    if pk == PageKind.BATTLE and inp:
        return _no("H-04", "no input during a battle: the user plays")
    # H-04: formation - no input in ANY mode (user rule 11-10 18:20; pick mode removed, C-01)
    if pk == PageKind.FORMATION and inp:
        return _no("H-04", "formation page: the battle is the user's - no operator/skill taps, never 开始行动 "
                           "(no input in any mode)")
    if pk == PageKind.SQUAD_PICK and inp:
        variant = getattr(page.payload, "variant", "viewing")
        if variant not in RECRUIT_SQUAD_VARIANTS:
            return _no("H-04", f"battle-side squad pick (variant {variant!r}): the user picks operators and skills, "
                               f"no input in any mode")
    # popups on the battle side
    if pk == PageKind.POPUP and inp:
        popk = getattr(page.payload, "kind", None)
        if popk in (PopupKind.HIRED_LEAVES, PopupKind.PREPARE):
            return _no("H-04", "battle-side popup: hand over, no input")
        if popk == PopupKind.GIVE_UP and a.kind != ActKind.CANCEL:
            return _no("R-F-69", "give-up popup: only cancel")
        if popk == PopupKind.ITEM_DETAIL:
            v = _item_popup_ok(a, script, page)
            if not v.ok:
                return v
        ptext = re.sub(r"\s+", "", getattr(page.payload, "text", "") or "")
        if popk == PopupKind.OTHER_CONFIRM and "耗尽" in ptext and a.kind != ActKind.CANCEL:
            # 「确认直接耗尽剩余行动力?」: its 确认 is the exhaust button.  Never, not even via `do` (H-03).  Any
            # confirm mentioning 耗尽 counts, so an OCR slip in 行动力 can't make it pressable (review 2026-11-10).
            return _no("H-03", "直接耗尽行动力 confirm dialog: only 取消")
        if popk == PopupKind.OTHER_CONFIRM and a.kind not in (ActKind.CANCEL,) and a.safety != Safety.NEEDS_USER:
            return _no("H-07", "unexpected confirm dialog: only cancel")
    # H-02: investment pages -> only CANCEL, except the bank step bank_step_ok allows (guide: the 金乌 CIV-61
    # deposit, never 余额提取 / 确认提取; reserve: the recomputed threshold step; off: nothing)
    if pk in (PageKind.INVESTMENT, PageKind.INVESTMENT_CONFIRM) and inp and a.kind != ActKind.CANCEL             and not bank_step_ok(a, page, ctx):
        return _no("H-02", "on investment pages only 算了 / cancel is allowed")
    # ROGUE_MAIN: never give up
    if pk == PageKind.ROGUE_MAIN and inp and a.kind not in (ActKind.ENTER_RUN, ActKind.CLOSE, ActKind.CANCEL):
        if not new_run:
            return _no("R-F-69", "on the rogue main page only 继续探索 (start needs --new-run)")
    if pk == PageKind.DIFFICULTY and inp and not new_run:
        return _no("§8.9", "difficulty page needs --new-run")
    if pk == PageKind.LIFEGAME and inp:
        return _no("§0", "the life game is out of scope")

    # H-06: settlements and 守卫和平 (thresholds may raise the floor of 8, never lower it: safety review v0.3)
    min_life = life_floor(ctx, "thresholds.settlement_min_life", SETTLEMENT_MIN_LIFE)
    if WIN_LIFE_H06_ON:
        min_life = 1          # WIN-LIFE-H06: user 2026-11-15 「以他们为准，不要在意生命值」; unknown / stale life is still 0
    if a.kind == ActKind.GO:
        mv = page.payload if isinstance(page.payload, T.MapView) else None
        sel = mv.selected if mv is not None else None
        texts = [a.target, a.label]
        if sel is not None:
            texts += [sel.kind_text, sel.name]
        meta_kind = a.meta.get("kind") if isinstance(a.meta, dict) else None
        is_settlement = any(_is_settlement_text(t) for t in texts if t) or meta_kind in (
            T.NodeKind.SETTLEMENT, T.NodeKind.SETTLEMENT.value)
        if is_settlement and life_for_rules(st) < min_life:
            return _no("H-06", f"life is ≤7, unknown or stale: never enter a 居民据点 (life={getattr(st, 'life', None)}, "
                               f"stale={getattr(st, 'life_stale', None)})")
        # an unrevealed 「未知的凶戾」 may BE the 据点 (R-F-67) on floors where 据点 spawn; only a cell the plan enters
        # as a template-named exit (boss) is exempt (review fix 2026-11-10)
        is_ominous = meta_kind in (T.NodeKind.UNKNOWN_OMINOUS, T.NodeKind.UNKNOWN_OMINOUS.value) or \
            any("凶戾" in (t or "") for t in texts)
        purpose = a.meta.get("purpose") if isinstance(a.meta, dict) else None
        if is_ominous and purpose != "exit" and life_for_rules(st) < min_life \
                and _settlement_floor(ctx, _floor_of(page, st)):
            return _no("H-06", "life is ≤7, unknown or stale: an unrevealed 未知的凶戾 may be a 居民据点 on this floor")
    if pk == PageKind.EVENT and a.kind in (ActKind.EVENT_OPTION, ActKind.EVENT_CONFIRM):
        ev = page.payload if isinstance(page.payload, T.EventPage) else None
        texts = [a.target, a.label]
        if a.kind == ActKind.EVENT_CONFIRM and ev is not None:
            texts += [o.title for o in ev.options if o.selected]
        if any("守卫和平" in (t or "") for t in texts) and life_for_rules(st) < (1 if WIN_LIFE_H06_ON else life_floor(
                ctx, "thresholds.peace_guard_defend_min_life", PEACE_GUARD_MIN_LIFE)):
            return _no("H-06", "life is ≤7, unknown or stale: never pick 守卫和平！")
        # R-F-21 / Q-RN-09: a ✓ that would confirm a selected 「离开黑池」 only where the exception holds
        if a.kind == ActKind.EVENT_CONFIRM and ev is not None:
            sel = [o.title for o in ev.options if o.selected and BLACK_POOL_RULE in forbidden_rules_all(o.title)]
            if sel and not (all(only_black_pool(t) for t in sel) and black_pool_action_ok(a, page, ctx)):
                return _no(BLACK_POOL_RULE, f"✓ would confirm the forbidden option '{sel[0]}'")

    # H-09: GO guards, item verification, closing the panel
    if a.kind == ActKind.GO:
        guards = [_guard_text(g) for g in a.guards]
        mv = page.payload if isinstance(page.payload, T.MapView) else None
        sel_go = mv.selected.go_label if (mv is not None and mv.selected is not None) else None
        if "加工品前往" in guards:
            if sel_go and sel_go != "加工品前往":
                return _no("H-09", f"item GO guard but the panel shows {sel_go}")
            v = _item_go_verified(a, page, ctx)
            if not v.ok:
                return v
        elif "步行前往" in guards:
            if sel_go and sel_go != "步行前往":
                return _no("H-09", f"walk GO guard but the panel shows {sel_go}")
        elif "出发前往" in guards:
            # LRG #94 / ark #46: the event battle pending on THIS node; only when ark's line is on the page and the tap
            # is that 出发前往 point (no move, no AP).  ark #53: also the forced hunt fight 「追猎(行动力耗尽, 被追上了):
            # 必须打一场特殊战斗 — X | 出发前往@x,y」 (pending_event_battle reads both lines)
            from bfpilot import policy_nodes as _PN
            dep = _PN.pending_event_battle(page) or _PN.fullscreen_panel_go(page)   # ark #59 整屏节点面板
            pts = _tap_coords_only(script)
            if dep is None or len(pts) != 1 or abs(pts[0][0] - dep[1][0]) > 30 or abs(pts[0][1] - dep[1][1]) > 30:
                return _no("H-09", "出发前往 only for ark's 「当前节点有一场事件带出来的战斗还没打」 / 「追猎(行动力耗尽, 被追上了)」 "
                                   "line, at its own point")
        else:
            return _no("H-09", "every GO must carry `expect 步行前往` or `expect 加工品前往` (or the LRG#94 出发前往)")
    if a.kind == ActKind.CLOSE_PANEL:
        pts = _tap_coords_only(script)
        if pts != [tuple(T.FIXED_TAPS["map_blank"])]:
            return _no("H-09", "panels are closed only with tap 40,420")
    if move_panel_open(page) and inp:
        for xy in tap_points(script):
            if T.near(xy, (900, 620), 40) or T.near(xy, (1235, 162), 45):
                return _no("H-09", f"tap {xy} while the move panel is open")
        # v0.2: with the panel open only its own rows, the 40,420 close and the list swipes are input (H-09)
        if a.kind in (ActKind.SELECT_NODE, ActKind.GO, ActKind.OPEN_MOVE_PANEL, ActKind.ZOOM_OUT, ActKind.LOCATE):
            return _no("H-09", f"{a.kind.value} while the move panel is open: close it at 40,420 first")
        if a.kind == ActKind.SET_MOVE_MODE:
            rows = [tuple(o.xy) for o in page.payload.move_panel.options if o.xy]
            for xy in _tap_coords_only(script):
                if not any(T.near(xy, r, 25) for r in rows):
                    return _no("H-09", f"SET_MOVE_MODE tap {xy} is not a move-panel row of this page")
    if a.kind == ActKind.SET_MOVE_MODE and inp and not move_panel_open(page):
        return _no("H-09", "SET_MOVE_MODE without the move panel open (the tap would hit the map)")
    if a.kind == ActKind.GO and pk == PageKind.MAP and isinstance(page.payload, T.MapView) \
            and page.payload.selected is not None and page.payload.selected.go_cost is not None:
        # the GO's AP cost must be what the panel shows, or its LIVE_RUN_GAPS #8 reading (-12 → planned -1)
        shown = page.payload.selected.go_cost
        want_ap = (a.cost or {}).get("ap")
        if want_ap is not None and want_ap != shown:
            from bfpilot import parse as _P
            if _P.go_cost_reading(shown, want_ap)[0] != want_ap:
                return _no("H-09", f"GO cost {want_ap} AP but the panel shows 行动力-{shown}")
    # H-03 (belt and braces besides zones/text)
    if page.kind == PageKind.MAP and isinstance(page.payload, T.MapView) and page.payload.move_panel is not None:
        ex = page.payload.move_panel.exhaust_xy
        if ex and any(T.near(xy, ex, 30) for xy in tap_points(script)):
            return _no("H-03", "never press 直接耗尽行动力")

    # H-10: event taps under the 编队 bar
    if pk == PageKind.EVENT and a.kind in (ActKind.EVENT_CONFIRM, ActKind.EVENT_OPTION):
        for xy in _tap_coords_only(script) + ([tuple(a.xy)] if a.xy else []):
            if xy[1] > 620:
                return _no("H-10", f"event tap at y={xy[1]} > 620 may hit the 编队 bar: scroll with event_up first")

    # H-11: discard
    if a.kind == ActKind.DISCARD:
        if pk != PageKind.PART_DETAIL:
            return _no("H-11", "discard only from the part-detail page")
        name = getattr(page.payload, "name", "") or ""
        if not a.target or _norm(a.target) != _norm(name):
            return _no("H-11", f"discard target '{a.target}' != detail page name '{name}'")
        nd = never_discard_hit(name, ctx)
        if nd:
            return _no("H-11", f"'{name}' is on the never_discard list ({nd})")
    return OK


__all__ = ["Verdict", "SafetyError", "check_client", "vet", "scan_script", "tap_points", "provenance_ok",
           "text_targets", "statements", "forbidden_text_hit", "zone_hit", "page_xys", "fixed_taps_for",
           "black_pool_leave_ok", "black_pool_action_ok", "only_black_pool", "forbidden_rules_all",
           "life_for_rules", "never_discard_hit", "pick_mode_effective", "has_input", "battle_start_points",
           "START_BUTTON_RADIUS", "RECRUIT_SQUAD_VARIANTS", "life_floor", "settlement_floor", "SETTLEMENT_MIN_LIFE",
           "PEACE_GUARD_MIN_LIFE", "SETTLEMENT_FLOORS"]

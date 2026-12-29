"""bfpilot.policy_opening - the run opening: rogue_main → 保密等级 → 开始探索 → 收获培育成果 → 选择分队 / 支援 /
招募组合 → 初始招募 → 进入探索.  Owner: implementer "opening" (pilot v0.2).

Rules: POLICY.md R-S-01..13, R-R-01/02/10, H-05, H-07, H-08; policy_data.json `start`, `operator_tiers`,
`six_star_tiers_dlc1`, `cross_class_order`.  Live-run gaps (LIVE_RUN_GAPS.md) fixed here:

  #1  --new-run no longer STOPs on rogue_main: open 保密等级, put the target tier in the middle, 选择, then
      开始探索 with ark's retry (`ready 3; tap x,y; ready 5; tap? 开始探索`, gap #3).
  #4  收获培育成果 (new ark line `收获培育成果: … | 收下: ✓@640,592`, and the old arkd that only prints
      `步骤/位置=收获培育成果`): `harvest_page` turns the UNKNOWN page into a TRIVIAL page that taps ✓ 640,592.
  #5  选卡: select, then confirm with ark's `确认 tap x,y` of THIS observation.  A selected card shown by its
      subtitle (old arkd: 「获得8源石锭」 instead of 「调查预付款」) counts as the card we tapped.  If the same
      step is still on screen after a confirm, confirm once more, then STOP.
  #6  招募组合: the squad's combo (start.recruit_combo_by_squad); when it is not on the page, the card whose
      卡片说明 names the squad's core class (堡垒→重装, 远程→狙击, 破坏→术师); tie → R-S-12 order
      稳扎稳打 > 坚不可摧.  Squad unknown → the non-class default, then the R-S-12 order.  STOP only when no card
      fits after one left swipe.
  #7  initial recruits: initial tickets can never be stored (no 把券存下来), so the R-R-02 「精一太弱，存券」
      block of policy_ops.score_recruit does not apply.  维什戴尔 is 狙击 一抓 (first tier) also at E1 / 6 hope.
      Root cause of the live STOP (run 6, step 8): tier_entry() DID find 维什戴尔 = 狙击/first (100), but
      score_recruit's store_ticket_for block then returned None because `direct` was False (state.squad_name was
      None — the squad had been picked by hand before the pilot started — and 堡垒 gives no 狙击 discount anyway)
      and hope after recruiting (7-6=1) was below her promote cost (3).  _opening_pick() could not rescue it:
      opening_trio had no 堡垒战术 key and squad_key(None) matches nothing.  keep_ok was False (initial page), so
      choose_recruit fell to 「只有低价值的人（最好 蕾缪安）」 → STOP.

v0.3 (implementer A, specs/squad_selection.json + squad_profile_*.json):
  #13 difficulty and ending are separate: the level is the user's (--difficulty) or the highest unlocked tier; the
      ending is the user's (--ending) or follows the level.  The difficulty list gestures difficulty_up / _down
      (swipe 530,300 530,450 / reverse) and cards_right are registered in types.SWIPES (register_swipes).
  选择分队: profiles.choose_squad (SEL-01..12: user's squad → fallback_order of the target ending with the
      prerequisites, IV_civ_first, high-roll, t0 switch; never a squad outside the table; no rotation) over the
      whole card list (flags._card_scan remembers the cards seen across swipes).  The confirm remembers the card
      facts (squad_level / squad_band, lifegame_fin, lifegame_nodes) and the SEL-12 report.
  招募组合 / 初始招募 with a profile: the profile's combo order over the whole list (CC-GN-02, MB combo_alt), the
      trio of the chosen combo or opening variant (CC-GN-02, CC-MB-04), and the 直升 guard (CC-GN-01).
      Without a profile (plain policy data) everything behaves as in v0.2.

Pure functions only (DESIGN §8.2): no I/O except ctx.pd / ctx.kb (and the read-only specs / roster through
profiles); state changes via memo / pending.  The engine does the one stateful step (resetting a finished run's
state on rogue_main, engine._opening_reset).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any, Optional

from bfpilot import policy_common as PC
from bfpilot import profiles as PF
from bfpilot import types as T
from bfpilot import policy_ops as P
from bfpilot import recruit_systems
from bfpilot.types import (Action, ActKind, Alternative, Decision, DecisionKind, Expect, Page, PageKind, Pending,
                           Safety, TrivialKind)

XY = tuple[int, int]

# ----------------------------------------------------------------------------------------------------------
# constants (policy_data.json wins when it has the key)
# ----------------------------------------------------------------------------------------------------------
DEFAULT_ENDING_DIFFICULTY = {"I": 7, "II": 8, "III": 9, "IV": 10}         # start.ending_default_difficulty
MAX_DIFFICULTY_SWIPES = 6          # minimum swipe budget; with a known target: |target - middle| + 3 (cap 16)
DIFFICULTY_SWIPE_CAP = 16
# user 2026-12-04: a new run defaults to the highest tier the account has unlocked — no longer capped at the Ⅳ
# level (N10).  start.max_difficulty overrides the game's top tier (blackflow.db rc_difficulties NORMAL 0–16);
# start.max_auto_difficulty is only an explicit data cap (absent by default).
GAME_MAX_DIFFICULTY = 16
DIFFICULTY_RELOOKS = 2             # `ready 2` re-looks when the middle tier cannot be read (list still moving)
DIFFICULTY_MIDDLE_Y = 374                                                 # middle tier (选择 applies to it)
DIFFICULTY_MIDDLE_TOL = 45
# finger moves DOWN → the tier above (higher number) comes to the middle.  The user's live-verified manual method
# (HANDOFF 2026-11-11 §3: 「swipe 530,330 530,420（往高）直到中间是 9, tap 1219,380 选择」) moves ~1 tier per swipe;
# ark's hint 530,300 530,450 is longer.  The direction is still checked at run time (_difficulty_swipe flips it).
DIFFICULTY_RAISE = ((530, 330), (530, 420))
DIFFICULTY_LOWER = ((530, 420), (530, 330))
HARVEST_OK_XY: XY = (640, 592)                       # ark arkrogue TRIVIAL `^收获培育成果 → tap 640,592` (11-10 fix)
CARD_SCROLL_MAX = 3                                  # cards_left swipes when the wanted card is not on screen
START_LOOK_AGAIN = 2                                 # `ready 3` looks when rogue_main shows no 开始探索 line
CARD_CONFIRM_TRIES = 2
COMBO_RS12_ORDER = ("稳扎稳打", "坚不可摧")             # R-S-12 tie order
COMBO_CORE_CLASS_DEFAULT = {"堡垒战术": "重装", "远程战术": "狙击", "破坏战术": "术师"}   # start.combo_core_class
COMBO_BY_SQUAD_DEFAULT = {"远程战术": "稳扎稳打", "堡垒战术": "稳扎稳打"}                # gap #6 (W4 data mirrors)
SQUAD_DISCOUNT = {"远程": ("狙击", "医疗"), "堡垒": ("重装", "辅助"), "破坏": ("术师", "特种"),
                  "突击": ("先锋", "近卫")}      # 突击战术: rc_squads rogue_6_band_8 (03 §4.2 分队折扣表, int004)
# 堡垒战术 opening trio when policy_data has none yet [推断: mirrors 远程 R-S-11 + 堡垒 discount; live run 6 got
# 机械师 for 0 hope (直升) and 维什戴尔 for 6 hope (精一)]
OPENING_TRIO_DEFAULT = {
    "堡垒战术": [
        {"ticket": "狙击", "pick": "维什戴尔", "hope": 6, "note": "堡垒无狙击减免: 精一 6 希望, 之后先行一步/典训精二", "inferred": True},
        {"ticket": "重装", "pick": "机械师", "hope": 0, "note": "堡垒减免: 首招直升", "inferred": True},
        # USER 2026-11-11 「用阿米娅」: 阿米娅 before 卡达 (the user's 远程 rule; this trio mirrors 远程, doc015)
        {"ticket": "术师|医疗", "pick": ["阿米娅", "卡达"], "hope": 0, "inferred": True},
    ],
}
INITIAL_STRONG = 48.0           # below this the best card is junk: take a 0-hope card instead (R-R-01)
MAIN_CARRY_BONUS = 15.0         # 首招主C: worth an initial ticket even at E1 (no store possible on initial tickets)
SQUAD_SCROLL_MAX = 12           # 选择分队: drags (both directions) before asking — ~17 cards, a drag moves ~2.5
                                # (start → end ≈ 5 drags; a look back after a skipped card ≈ 5 more; IT3-1)
COMBO_SCROLL_MAX = 3
CARD_SCAN_FLAG = "_card_scan"   # flags: what the card list showed so far (per step; '_' flags end with the run)

# v0.3 gestures (LIVE_RUN_GAPS #13: difficulty list; squad list back-scroll).  types.SWIPES is the whitelist
# safety.vet checks; these entries belong there and are registered here (setdefault) until types.py has them.
# Endpoints are ark's hint 「上下滑动切换档位: swipe 530,300 530,450 或反向」 and the cards_left row reversed.
V03_SWIPES = {
    "difficulty_up": (DIFFICULTY_RAISE[0], DIFFICULTY_RAISE[1], "swipe"),
    "difficulty_down": (DIFFICULTY_LOWER[0], DIFFICULTY_LOWER[1], "swipe"),
    "cards_right": ((300, 467), (1000, 467), "swipe"),
    # integration v0.3 (IT3-1): the squad list is scanned with ark's `drag` (slow, no fling: the list moves by the
    # finger distance, ~2.5 cards, so consecutive screens overlap).  A `swipe` of the same 700 px flung the list
    # 1662 px in run 7 and jumped over 突击 / 堡垒.  Same endpoints as cards_left / cards_right.
    "squad_drag_left": ((1000, 467), (300, 467), "drag"),
    "squad_drag_right": ((300, 467), (1000, 467), "drag"),
    "squad_inner_left": ((900, 467), (200, 467), "drag"),
    "squad_inner_right": ((400, 467), (1100, 467), "drag"),
}
SQUAD_GESTURE = {"scroll_left": "squad_drag_left", "scroll_right": "squad_drag_right"}


def register_swipes() -> None:
    for name, g in V03_SWIPES.items():
        if not any((tuple(a), tuple(b), v) == (tuple(g[0]), tuple(g[1]), g[2]) for a, b, v in T.SWIPES.values()):
            T.SWIPES.setdefault(name, g)


register_swipes()


# ----------------------------------------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------------------------------------
norm = P.norm
pdget = P.pdget


def _act(a: Action, reason: str, cites: list[str], **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.ACT, action=a, reason=reason, cites=list(dict.fromkeys(cites)), **kw)


def _stop(question: str, reason: str, cites: list[str], **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.STOP, question=question, reason=reason,
                    cites=list(dict.fromkeys(list(cites) + ["H-07"])), **kw)


def _tap(kind: ActKind, label: str, target: str, xy: XY, settle: str = "ready 3", guards: Optional[list[str]] = None,
         meta: Optional[dict] = None, cost: Optional[dict] = None) -> Action:
    x, y = int(xy[0]), int(xy[1])
    return Action(kind=kind, label=label, target=target, xy=(x, y), script=f"tap {x},{y}; {settle}",
                  guards=list(guards or []), cost=dict(cost or {}), safety=Safety.COSTLY if cost else Safety.OK,
                  meta=dict(meta or {}))


def _kind(name: str, fallback: ActKind) -> ActKind:
    """ActKind added by W2 in v0.2 (OPEN_ENTRY, DIFFICULTY_SELECT …) or the closest existing kind."""
    return getattr(ActKind, name, fallback)


def _gesture(frm_to: tuple[XY, XY]) -> Optional[str]:
    """Name of the whitelisted swipe with exactly these endpoints (T.SWIPES), else None."""
    for name, (frm, to, verb) in T.SWIPES.items():
        if verb == "swipe" and tuple(frm) == tuple(frm_to[0]) and tuple(to) == tuple(frm_to[1]):
            return name
    return None


def _swipe(name: str, label: str, **meta: Any) -> Action:
    (x1, y1), (x2, y2), verb = T.SWIPES[name]
    # Squad emblems loop continuously. After one second re-read the list,
    # and still compare the target against a fresh frame before tapping.
    wait = 1 if name.startswith(("squad_drag_", "squad_inner_")) else 2
    return Action(kind=ActKind.SCROLL, label=label, target=name, xy=None,
                  script=f"{verb} {x1},{y1} {x2},{y2}; ready {wait}", safety=Safety.OK, meta={"swipe": name, **meta})


def _flag(ctx, key: str, default: Any = None) -> Any:
    return (ctx.state.flags or {}).get(key, default)


def _squad_key(ctx, table: dict) -> Optional[str]:
    return P.squad_key(ctx, table) if table else None


def class_discount(ctx, cls: Optional[str]) -> bool:
    sq = norm(ctx.state.squad_name)
    return any(k in sq and cls in v for k, v in SQUAD_DISCOUNT.items())


def find_page_action(page: Page, target: str, kinds: Optional[tuple] = None) -> Optional[Action]:
    """An action of THIS page whose target is `target` (any safety except FORBIDDEN)."""
    for a in page.actions or []:
        if kinds is not None and a.kind not in kinds:
            continue
        if a.safety == Safety.FORBIDDEN or a.kind in (ActKind.FORBIDDEN, ActKind.BATTLE_START):
            continue
        if norm(a.target) == norm(target) and a.xy is not None:
            return a
    return None


def info_xy(page: Page, label: str) -> Optional[XY]:
    """`label@x,y` from an info line of THIS observation."""
    rx = re.compile(re.escape(label) + r"@(\d+),(\d+)")
    for ln in page.info or []:
        m = rx.search(ln)
        if m:
            return int(m.group(1)), int(m.group(2))
    return None


# ==========================================================================================================
# 0. 收获培育成果 (gap #4): reclassify the UNKNOWN page
# ==========================================================================================================
_HARVEST_NEW = re.compile(r"^收获培育成果: ([^|]*)")
_HARVEST_OK = re.compile(r"收下: ✓@(\d+),(\d+)")
_HARVEST_OLD = re.compile(r"^步骤/位置=收获培育成果(?:\s|\||$)")


def harvest_page(page: Page) -> Optional[Page]:
    """UNKNOWN 收获培育成果 page → TRIVIAL page tapping the ✓ (one card per tap).  None when not that page.
    New arkd: `收获培育成果: <got> | 收下: ✓@640,592` (the ✓ xy of this observation).  Old arkd: only
    `步骤/位置=收获培育成果 | …` → the ark-documented fixed ✓ 640,592 (FIXED_TAPS['harvest_start_ok'] once W2 has it).
    Pages parse already classified are left alone."""
    if page.kind != PageKind.UNKNOWN:
        return None
    xy: Optional[XY] = None
    got, line = "", ""
    for ln in page.info or []:
        m = _HARVEST_NEW.match(ln)
        if m:
            got, line = (m.group(1) or "").strip(), ln
            if (k := _HARVEST_OK.search(ln)):
                xy = (int(k.group(1)), int(k.group(2)))
            break
    if not line:
        for ln in page.info or []:
            if _HARVEST_OLD.match(ln):
                line = ln
                break
    if not line:
        return None
    src = "this page"
    if xy is None:
        xy = tuple(T.FIXED_TAPS.get("harvest_start_ok", HARVEST_OK_XY))
        src = "fixed (ark 11-10: ✓ 640,592)"
    kind = getattr(TrivialKind, "HARVEST_START", TrivialKind.HARVEST)
    script = f"tap {xy[0]},{xy[1]}; ready 8"
    tp = T.TrivialPage(kind=kind, text=line[:80], script=script, obtained=got)
    a = Action(kind=ActKind.CONTINUE, label=f"收下培育成果 ✓ ({got or '?'})", target="收获培育成果", xy=xy,
               script=script, safety=Safety.OK, rule="LIVE_RUN_GAPS#4", meta={"xy_source": src, "opening": True})
    return replace(page, kind=PageKind.TRIVIAL, payload=tp, actions=[a],
                   signature=f"trivial|harvest_start|{got}|{line[:60]}", unknown_reason="")


# ==========================================================================================================
# 1. rogue_main (gap #1 / #3)
# ==========================================================================================================
def start_xy(page: Page) -> Optional[XY]:
    """开始探索@x,y of THIS page (parse falls back to 常规行动 for start_xy: never use that)."""
    return info_xy(page, "开始探索")


def decide_rogue_main(page: Page, ctx) -> Decision:
    """--new-run on rogue_main without an unfinished run (the engine handled 继续探索 / ended runs before).
    1. difficulty not yet set this run → open 保密等级 (xy of this page); 2. else 开始探索 with ark's retry."""
    pl = page.payload
    if getattr(pl, "unfinished_at", None) or getattr(pl, "continue_xy", None):
        return _stop("有未完成的探索，开局流程不处理（应先继续探索）", "unfinished run", ["R-F-69"])
    cites = ["R-S-01", "LIVE_RUN_GAPS#1"]
    if _flag(ctx, "_opening_difficulty") is None:
        a0 = find_page_action(page, "保密等级")
        if a0 is None:
            return _stop("开新局要先确认保密等级(难度)，但主页上找不到「保密等级」入口", "no 保密等级 entry", cites)
        a = _tap(_kind("OPEN_ENTRY", ActKind.OTHER), "打开 保密等级 (选难度)", "保密等级", a0.xy, "ready 3",
                 meta={"entry": "保密等级", "opening": True, "new_run": True})
        # NEEDS_USER on purpose: safety.vet lets it through only with --new-run on ROGUE_MAIN (defence in depth)
        a.safety, a.rule = Safety.NEEDS_USER, "R-S-01"
        return _act(a, "开新局: 先打开保密等级确认难度 (R-S-01)", cites,
                    pending=Pending("difficulty", "", {"opened": True, "swipes": 0}, ttl=8),
                    expect=Expect(kinds=[PageKind.DIFFICULTY]))
    xy = start_xy(page)
    if xy is None:
        # rec/rogue/004 (back from the difficulty page): a toast covered the button and OCR read 「开始床索」, so ark
        # printed no 开始探索 line.  Look again before asking (v0.2 integration); the tap still needs this page's xy.
        waits = int(_flag(ctx, "_opening_start_waits", 0) or 0)
        if waits < START_LOOK_AGAIN:
            a = Action(kind=ActKind.WAIT, label="等待 ready 3", script="ready 3", safety=Safety.OK)
            return Decision(kind=DecisionKind.WAIT, action=a,
                            reason=f"难度已选好，但这一帧没读到「开始探索」(提示条/过场?)：等一下再看 ({waits + 1}/"
                                   f"{START_LOOK_AGAIN})", cites=cites + ["H-07"],
                            memo={"flags._opening_start_waits": waits + 1})
        return _stop("难度已选好，但主页上没有「开始探索」按钮", "no 开始探索", cites)
    x, y = xy
    tries = int(_flag(ctx, "_opening_start_taps", 0) or 0)
    a = Action(kind=ActKind.ENTER_RUN, label="开始探索 (新的一局)", target="开始探索", xy=xy,
               script=f"ready 3; tap {x},{y}; ready 5; tap? 开始探索", safety=Safety.NEEDS_USER, rule="R-S-01",
               meta={"new_run": True, "opening": True})
    diff = _flag(ctx, "_opening_difficulty")
    return _act(a, f"开新局: 保密等级 {diff} / 目标结局 {ctx.state.target_ending}，点开始探索 "
                   f"(入场动画会吞点击: ready 3 → tap → ready 5 → tap? 开始探索)", cites + ["LIVE_RUN_GAPS#3"],
                clear_pending=True, memo={"flags._opening_started": True, "flags._opening_start_taps": tries + 1,
                                          "flags._opening_start_waits": 0})


# ==========================================================================================================
# 2. difficulty (R-S-01)
# ==========================================================================================================
@dataclass
class DifficultyView:
    levels: list[tuple[int, XY]] = field(default_factory=list)   # visible tiers, top → bottom
    middle: Optional[int] = None                                  # direct reading, else the inferred one
    select_xy: Optional[XY] = None
    locked: set = field(default_factory=set)                      # tiers that show 「通过<保密等级·K>」 (= K+1)
    middle_direct: bool = False                                   # the middle row's own digit was read
    support: int = 0                                              # rows behind an inferred middle
    conflict: bool = False                                        # rows disagree / list still moving


_REQ = re.compile(r"通过<?保密等级[·・.\s]?(\d{1,2})>?")
_SELECT_OCR = ((1219, 380), 40)


def parse_difficulty(page: Page) -> DifficultyView:
    """From W2's DifficultyPage payload when it exists, else from the ark info line + OCR of THIS page.

    v0.5 (live 2026-11-11, low tiers): the tier digits are re-read from the OCR column too (pagefix.read_tiers): a
    lock glyph read as an extra digit (「39」 = 🔒9) is undone, and when the middle digit is not read the middle tier
    is inferred from the other rows (~146 px per tier, higher tiers above).  `middle_direct` says which one it is:
    选择 is only pressed on a direct reading or a strong inference (decide_difficulty)."""
    from bfpilot import pagefix as PFX
    v = DifficultyView()
    pl = page.payload
    lv = getattr(pl, "levels", None)
    info_levels: list = []
    if lv:
        info_levels = [(int(n), (int(xy[0]), int(xy[1]))) for n, xy in lv]
        v.select_xy = getattr(pl, "select_xy", None)
    else:
        for ln in page.info or []:
            if ln.startswith("保密等级(难度)列表"):
                body = ln.split(":", 1)[1].split("|")[0]
                info_levels = [(int(m.group(1)), (int(m.group(2)), int(m.group(3))))
                               for m in re.finditer(r"(\d{1,3})@(\d+),(\d+)", body)]
                if (m := re.search(r"选择@(\d+),(\d+)", ln)):
                    v.select_xy = (int(m.group(1)), int(m.group(2)))
    if v.select_xy is None:
        (sx, sy), tol = _SELECT_OCR
        for t in page.texts or []:
            if (t.t or "").strip() == "选择" and abs(t.x - sx) <= tol and abs(t.y - sy) <= tol:
                v.select_xy = (int(t.x), int(t.y))
                break
    for s in [t.t for t in page.texts or []] + list(page.info or []):
        for m in _REQ.finditer(s or ""):
            v.locked.add(int(m.group(1)) + 1)
    my = v.select_xy[1] if v.select_xy else DIFFICULTY_MIDDLE_Y
    tr = PFX.read_tiers(page, middle_y=my, extra=[(n, xy[0], xy[1]) for n, xy in info_levels])
    v.levels = sorted(tr.levels, key=lambda t: t[1][1])
    v.support, v.conflict = tr.support, tr.conflict
    mid = getattr(pl, "middle", None)
    if isinstance(mid, int):
        v.middle, v.middle_direct = int(mid), True
    elif tr.middle_direct is not None:
        v.middle, v.middle_direct = tr.middle_direct, True
        if tr.middle_inferred is not None and tr.middle_inferred != tr.middle_direct:
            v.conflict = True
    else:
        v.middle = tr.middle_inferred
    return v


def ending_of_level(level: int, dd: dict) -> str:
    inv = {int(n): e for e, n in dd.items()}
    if level in inv:
        return inv[level]
    lo, hi = min(inv), max(inv)
    return inv[lo] if level < lo else inv[hi]


def _int_or_none(x) -> Optional[int]:
    try:
        return None if x is None or isinstance(x, bool) else int(x)
    except (TypeError, ValueError):
        return None


def choose_difficulty(view: DifficultyView, ctx, seen: Optional[dict] = None
                      ) -> tuple[Optional[int], Optional[str], str, list[str], Optional[str]]:
    """(target level | None, target ending, reason, cites, need) — need='raise' when the unlock frontier is not
    visible yet (look at higher tiers first).

    Difficulty and ending are separate (LIVE_RUN_GAPS #13): the level is the user's (flags.difficulty_target,
    `--difficulty N`, the app's 「N 级」) or else — 「自动」/ `--difficulty auto` — the highest UNLOCKED tier
    (user 2026-12-04; no Ⅳ-level N10 cap any more, start.max_auto_difficulty only when the data sets it).  The
    frontier is the lowest tier showing 「通过<保密等级·K>」 (any frame of this opening, `seen` = the pending data:
    locked_min / max_seen / top); with no locked tier the list is fully unlocked once the game's top tier
    (GAME_MAX_DIFFICULTY / start.max_difficulty) is visible or the list stopped at its top end.  The ending is the
    user's (flags.target_ending_fixed, `--ending`) or else follows the level (R-S-01: N7 Ⅰ → N8 Ⅱ → N9 Ⅲ → N10+ Ⅳ).
    `--ending I` therefore means 「当前最高难度 + 打结局Ⅰ」, not N7."""
    dd = dict(pdget(ctx, "start.ending_default_difficulty", None) or DEFAULT_ENDING_DIFFICULTY)
    top_tier = _int_or_none(pdget(ctx, "start.max_difficulty", None)) or GAME_MAX_DIFFICULTY
    cap = _int_or_none(pdget(ctx, "start.max_auto_difficulty", None))
    seen = seen or {}
    locked = set(view.locked)
    if _int_or_none(seen.get("locked_min")) is not None:
        locked.add(int(seen["locked_min"]))
    cites = P._cites(ctx, ["R-S-01"], "start")
    vs = ctx.vars or {}
    explicit = _flag(ctx, "difficulty_target")
    if explicit is None:
        explicit = getattr(ctx.config, "difficulty", None)
    if explicit is None:
        explicit = vs.get("_difficulty")
    fixed_end = _flag(ctx, "target_ending_fixed")
    if fixed_end in dd:
        cites += ["R-S-02", "LIVE_RUN_GAPS#13"]
    if explicit is not None:
        t = int(explicit)
        why = f"用户指定保密等级 {t} (R-S-02)"
        cites.append("R-S-02")
    else:
        if not view.levels:
            return None, None, "难度页没有读到任何档位", cites, None
        visible = [n for n, _ in view.levels]
        top_seen = max(visible + [x for x in [_int_or_none(seen.get("max_seen"))] if x is not None])
        if locked:
            highest = min(locked) - 1
            why = f"自动: 最高已解锁 {highest}（{min(locked)} 需要通过 {min(locked) - 1}）"
        elif top_seen >= top_tier:
            highest = top_tier
            why = f"自动: 最高档 {top_tier} 已出现且没有未解锁的档位 = 全部解锁"
        elif seen.get("top"):
            highest = top_seen
            why = f"自动: 列表已翻到最上面（{top_seen}），没有未解锁的档位 = 全部解锁"
        else:
            return None, None, f"可见档位 {visible} 都已解锁，还没看到未解锁的档位：先往上翻", cites, "raise"
        t = highest if cap is None else min(highest, cap)
        if t != highest:
            why += f"，数据上限 start.max_auto_difficulty={cap}"
    if locked and t >= min(locked):
        return None, None, f"目标保密等级 {t} 还没解锁（{min(locked)} 起需通关前一档）", cites, None
    ending = fixed_end if fixed_end in dd else ending_of_level(t, dd)
    src = "（用户指定结局，难度不跟结局走）" if fixed_end in dd else "（结局跟难度走，R-S-01）"
    return t, ending, why + f" → 保密等级 {t}，目标结局 {ending}{src}", cites, None


def _difficulty_swipe(view: DifficultyView, want: str, pend_data: dict) -> tuple[Optional[str], dict, str]:
    """(swipe name | None, new pending data, note).  Learns the direction: if the previous swipe moved the middle
    tier the wrong way, the mapping flips."""
    data = dict(pend_data or {})
    flip = bool(data.get("flip"))
    note = ""
    prev_mid, prev_dir = data.get("prev_middle"), data.get("dir")
    if prev_mid is not None and prev_dir and view.middle is not None:
        moved = view.middle - int(prev_mid)
        expect = 1 if prev_dir == "raise" else -1
        if moved == 0:
            data["stuck"] = int(data.get("stuck", 0)) + 1
        elif moved * expect < 0:
            flip = not flip
            note = "（上一次滑动方向反了，已反向）"
            data["stuck"] = 0
        else:
            data["stuck"] = 0
    gest = DIFFICULTY_RAISE if (want == "raise") != flip else DIFFICULTY_LOWER
    data.update({"flip": flip, "prev_middle": view.middle, "dir": want, "swipes": int(data.get("swipes", 0)) + 1,
                 "relooks": 0})
    return _gesture(gest), data, note


def _seen(pdata: dict, middle: Optional[int]) -> list[int]:
    seen = [int(x) for x in pdata.get("seen") or []]
    if middle is not None and middle not in seen:
        seen.append(int(middle))
    return seen


def _select(view: DifficultyView, level: int, ending: Optional[str], why: str, cites: list[str],
            asked: Optional[int] = None) -> Decision:
    a = _tap(_kind("DIFFICULTY_SELECT", ActKind.CONFIRM), f"选择 保密等级 {level}", "选择", view.select_xy,
             "ready 5", meta={"target_level": level, "middle": view.middle, "opening": True})
    memo = {"difficulty": level, "target_ending": ending, "flags._opening_difficulty": level}
    if asked is not None and asked != level:
        memo["flags._opening_difficulty_note"] = f"想要保密等级 {asked}，列表停不到这一档，选了最近的低一档 {level}"
    return _act(a, why, cites, clear_pending=True, memo=memo, expect=Expect(kinds=[PageKind.ROGUE_MAIN]))


def _remember_frontier(view: DifficultyView, pdata: dict) -> dict:
    """Keep what this opening already saw on the 保密等级 list (user 2026-12-04): the lowest locked tier, the highest
    tier read, and whether the list stopped at its top end — a raise swipe that left the middle unchanged with no tier
    read above the middle (the visible page is the last one)."""
    data = dict(pdata or {})
    if view.locked:
        old = _int_or_none(data.get("locked_min"))
        data["locked_min"] = min(view.locked) if old is None else min(old, min(view.locked))
    if view.levels:
        old = _int_or_none(data.get("max_seen"))
        mx = max(n for n, _ in view.levels)
        data["max_seen"] = mx if old is None else max(old, mx)
    if (data.get("dir") == "raise" and view.middle_direct and view.middle is not None
            and _int_or_none(data.get("prev_middle")) == view.middle and not view.locked):
        my = view.select_xy[1] if view.select_xy else DIFFICULTY_MIDDLE_Y
        above = [n for n, xy in view.levels if xy[1] < my - DIFFICULTY_MIDDLE_TOL]
        if not above:
            data["top"] = True
    return data


def decide_difficulty(page: Page, ctx) -> Decision:
    """R-S-01 / v0.5 (LIVE_RUN_GAPS #37): put the target tier N in the middle, press 选择 (memo
    flags._opening_difficulty=N, which makes rogue_main go straight to 开始探索).

    swipe 530,330 530,420 = one tier higher (the user's manual method; the direction is re-learned when the middle
    moves the other way), the reverse = lower; both directions, up to |N - first middle| + 3 swipes (min 6, cap 16).
    选择 on a DIRECT reading of N in the middle; an inferred middle (the middle digit unread) drives the swipes and
    gets two `ready 2` re-looks first, then 选择 only on a strong inference (>= 2 agreeing rows, no conflict).
    When the list never stops on N (a tier above and one below N were both in the middle), the nearest tier <= N is
    taken and noted (flags._opening_difficulty_note)."""
    view = parse_difficulty(page)
    pend = P.pending_of(ctx, "difficulty")
    pdata = dict(pend.data) if pend is not None else {"swipes": 0}
    pdata = _remember_frontier(view, pdata)
    target, ending, why, cites, need = choose_difficulty(view, ctx, pdata)
    cites = list(cites) + ["LIVE_RUN_GAPS#37"]
    if target is None and need is None:
        return _stop(f"难度页: {why}。可见 {[n for n, _ in view.levels]}，选哪一档？", why, cites)
    relooks = int(pdata.get("relooks", 0) or 0)

    def relook(msg: str) -> Optional[Decision]:
        if relooks >= DIFFICULTY_RELOOKS:
            return None
        a = Action(kind=ActKind.WAIT, label="等待 ready 2", script="ready 2", safety=Safety.OK)
        data = dict(pdata, relooks=relooks + 1)
        return Decision(kind=DecisionKind.WAIT, action=a,
                        reason=f"难度页: {msg}，等列表停稳再看 ({relooks + 1}/{DIFFICULTY_RELOOKS})", cites=cites,
                        pending=Pending("difficulty", str(target or ""), data, ttl=8))

    if view.middle is None or (view.conflict and not view.middle_direct):
        d = relook("读不到中间那一档" if view.middle is None else "各档位置对不上（列表还在动?）")
        if d is not None:
            return d
        if view.middle is None:
            return _stop(f"难度页: 读不到中间那一档（选择只对中间档生效）。可见 {[n for n, _ in view.levels]}",
                         "no middle tier", cites)
    seen = _seen(pdata, view.middle)
    pdata["seen"] = seen
    if target is not None and view.middle == target:
        if view.select_xy is None:
            return _stop(f"难度页: 中间已是 {target}，但找不到「选择」按钮", "no 选择", cites)
        if target in view.locked:
            return _stop(f"难度页: {target} 还没解锁", "locked", cites)
        if not view.middle_direct:
            d = relook(f"中间应该是 {target}（由上下档推断），但中间的数字没读到")
            if d is not None:
                return d
            if view.support < 2 or view.conflict:
                return _stop(f"难度页: 中间推断是 {target} 但证据不足（{view.support} 行），不点选择", "weak middle", cites)
        return _select(view, target, ending, f"难度: {why}；中间档已是 {target}"
                                             f"{'' if view.middle_direct else '（推断）'}，点选择", cites)
    if target is not None and view.middle < target and any(x > target for x in seen) \
            and view.middle == max([x for x in seen if x <= target] or [-1]):
        # the list jumps over the target (a tier above and one below it were both in the middle): take the nearest
        # reachable tier <= target (W1 spec ③(3)) and note it
        if view.select_xy is not None and view.middle_direct and view.middle not in view.locked:
            if getattr(ctx.config, "exact_difficulty", False) and _flag(ctx, "difficulty_target") is not None:
                return _stop(f"难度列表跳过了指定的 {target} 档。请手动将 {target} 档移到中间后继续。", "exact difficulty unavailable", cites)
            return _select(view, view.middle, ending, f"难度: {why}；列表停不到 {target}（中间出现过 {sorted(seen)}），"
                                                      f"选最近的低一档 {view.middle}", cites, asked=target)
    want = need or ("raise" if target > view.middle else "lower")
    first = pdata.get("first_middle", view.middle)
    pdata["first_middle"] = first
    goal = target if target is not None else \
        (_int_or_none(pdget(ctx, "start.max_difficulty", None)) or GAME_MAX_DIFFICULTY)   # frontier unknown: up to top
    budget = MAX_DIFFICULTY_SWIPES if first is None else \
        min(DIFFICULTY_SWIPE_CAP, max(MAX_DIFFICULTY_SWIPES, abs(int(goal) - int(first)) + 3))
    if int(pdata.get("swipes", 0)) >= budget or int(pdata.get("stuck", 0)) >= 2:
        return _stop(f"难度页: 滑了 {pdata.get('swipes')} 次还没把 {target or '更高档'} 放到中间（现在中间 {view.middle}，"
                     f"中间出现过 {sorted(seen)}）", "difficulty swipe limit", cites)
    name, data, note = _difficulty_swipe(view, want, pdata)
    if int(data.get("stuck", 0)) >= 2:
        return _stop(f"难度页: 滑动后中间档一直是 {view.middle}，没有变化", "difficulty list does not move", cites)
    if name is None:
        return _stop(f"难度页: 需要把 {target or '更高档'} 滑到中间（现在 {view.middle}），但 SWIPES 里没有难度列表手势 "
                     f"(W2: difficulty_up/down)", "difficulty gesture not whitelisted", cites)
    label = f"难度列表 {'往高' if want == 'raise' else '往低'}翻一档（中间 {view.middle} → 目标 {target or '?'}）"
    return _act(_swipe(name, label, opening=True), f"难度: {why}{note}", cites,
                pending=Pending("difficulty", str(target or ""), data, ttl=8),
                expect=Expect(kinds=[PageKind.DIFFICULTY]))


# ==========================================================================================================
# 3. option cards: 分队 / 支援 / 招募组合 (R-S-03..12, gaps #5 #6)
# ==========================================================================================================
def combo_core_class(ctx) -> Optional[str]:
    table = dict(COMBO_CORE_CLASS_DEFAULT)
    table.update(pdget(ctx, "start.combo_core_class", {}) or {})
    k = _squad_key(ctx, table)
    return table.get(k) if k else None


def _civ_dual_opening(ctx):
    st = ctx.state
    if profile_key(ctx) != "文明开化" or recruit_systems.selected(ctx) or _user_opening(ctx):
        return False
    if "襁褓" not in (st.support_name or "") and not any("襁褓" in str(n) for n in st.relics or []):
        return False
    spent = sum(cost for name, cost in (("机械师", 2), ("维什戴尔", 6)) if P.in_squad(ctx, name))
    return isinstance(st.hope, int) and st.hope >= 8 - spent


def choose_combo(cards, ctx, profile_order: bool = True) -> tuple[Optional[Any], str, list[str]]:
    """(CardOption | None, reason, cites) for 选择招募组合 on THIS screen (v0.2 rules: the squad's combo, else the
    core class, else R-S-12).  With a squad profile active, decide_cards walks the profile's combo order over the
    whole list first (decide_combo_profile) and uses this only as the last fallback (profile_order=False).
    Non-class squads under the 通用 profile want the combo whose tickets cover the opening variant's classes."""
    plan = recruit_systems.selected(ctx)
    if plan:
        core_cls = plan.tickets[0][0]
        best = P._match_card(cards.options, plan.combo)
        if best is None:
            best = next((o for o in cards.options if core_cls in (o.desc or "")), None)
        if best:
            return best, f"{plan.name}体系优先含{core_cls}券的组合 {best.name}", ["USER-RECRUIT-SYSTEM"]
    if _civ_dual_opening(ctx):
        combo = P._match_card(cards.options, "稳扎稳打")
        if combo:
            return combo, "襁褓凑够八希望，重装和狙击券可开机械师、维什戴尔", ["凉笙 7:00"]
    ov = _user_opening(ctx)
    if ov:
        # user 2026-11-12: the combo that covers ALL the opening's tickets (灵活部署 = 先锋+辅助+特种 → 冬时+深海色+洁),
        # then combo_prefer (灵活部署 > 先手必胜), then the one with the first ticket (先锋 → 冬时)
        _, trio, _ = opening_trio(ctx)
        tickets = [str(e.get("ticket")) for e in trio if e.get("ticket") and e.get("ticket") != "*"]
        prefer = list(ov.get("combo_prefer") or [])
        if tickets and cards.options:
            def cover(o):
                return sum(1 for t in tickets if t in (o.desc or ""))
            best = sorted(cards.options, key=lambda o: (-cover(o), prefer.index(o.name) if o.name in prefer else 99))[0]
            if cover(best) > 0:
                return best, (f"用户开法 {ov['opening']}：要 {'/'.join(tickets)} 券 → 「{best.name}」"
                              f"（覆盖 {cover(best)}/{len(tickets)}）"), ["USER-OPENING-20261112", "R-S-11"]
    if profile_order and profile_key(ctx) == "通用" and not _class_squad(ctx):
        _, trio, _ = opening_trio(ctx)
        cls = _trio_classes(trio)
        if cls:
            best = max(cards.options, key=lambda x: sum(1 for c in cls if c in (x.desc or "")), default=None)
            if best is not None and sum(1 for c in cls if c in (best.desc or "")) >= min(3, len(cls)):
                return best, f"分队 {ctx.state.squad_name} 按开法 {opening_variant(ctx)[0]} 要 {cls} 券 → 「{best.name}」",                     P._cites(ctx, ["R-S-11", "R-S-12"], "start") + ["CC-GN-02", "GN-09"]
    table = dict(COMBO_BY_SQUAD_DEFAULT)
    table.update(pdget(ctx, "start.recruit_combo_by_squad", {}) or {})
    k = _squad_key(ctx, {kk: vv for kk, vv in table.items() if kk != "default_non_class"})
    want = table.get(k) if k else table.get("default_non_class", "坚不可摧")
    cites = P._cites(ctx, ["R-S-11", "R-S-12"], "start")
    opts = [o for o in cards.options if o.desc or not any(o is not p and abs(o.xy[0] - p.xy[0]) <= 40 and o.xy[1] > p.xy[1]
                                                           for p in cards.options)]
    o = P._match_card(opts, want or "")
    sq = ctx.state.squad_name or "?"
    if o is not None:
        return o, f"分队 {sq} → 招募组合「{want}」", cites
    core = combo_core_class(ctx)
    if core:
        cands = [x for x in opts if core in (x.desc or "")]
        cands.sort(key=lambda x: (COMBO_RS12_ORDER.index(x.name) if x.name in COMBO_RS12_ORDER else 9,
                                  opts.index(x)))
        if cands:
            c = cands[0]
            return c, (f"想要的「{want}」不在页面上；分队 {sq} 的核心职业是 {core}，选卡片说明含 {core} 的「{c.name}」"
                       + (f"（同样含 {core}: {[x.name for x in cands[1:]]}，按 R-S-12 顺序）" if len(cands) > 1 else "")), \
                cites + ["LIVE_RUN_GAPS#6"]
        return None, f"想要的「{want}」不在页面上，也没有卡片说明含核心职业 {core} 的组合", cites + ["LIVE_RUN_GAPS#6"]
    if not ctx.state.squad_name:
        for name in COMBO_RS12_ORDER:
            c = P._match_card(opts, name)
            if c is not None:
                return c, f"分队未知（开局前已选好），按非职业队默认 R-S-12 顺序 {list(COMBO_RS12_ORDER)} → 「{c.name}」", \
                    cites + ["LIVE_RUN_GAPS#6"]
    return None, f"想要的招募组合「{want}」不在页面 {[x.name for x in cards.options]} 里", cites


def choose_option(cards, ctx) -> tuple[Optional[Any], str, list[str]]:
    step = norm(cards.step)
    if "招募组合" in step or "组合" in step:
        return choose_combo(cards, ctx)
    if "分队" in step:
        sc = _scan(ctx, cards.step)
        ch = squad_choice(cards, ctx, sc)
        o = next((x for x in cards.options if x.name == ch.name), None) if ch.action == "pick" else None
        return o, ch.reason, ch.cites
    name, reason, cites = P.choose_card(cards, ctx)
    if name is None:
        return None, reason, cites
    o = next((x for x in cards.options if x.name == name), None) or P._match_card(cards.options, name)
    return o, reason, cites


# ----------------------------------------------------------------------------------------------------------
# v0.3: squad profiles (CC-01 consumers) and the 选择分队 rules (SEL-01..12)
# ----------------------------------------------------------------------------------------------------------
def profile_key(ctx) -> Optional[str]:
    """Active squad profile of ctx.pd (policy_common.PolicyData); None with plain policy data (tests, FallbackPD)."""
    return getattr(getattr(ctx, "pd", None), "profile_key", None)


def _scan(ctx, step: str) -> dict:
    """What the card list showed so far on this step (flags._card_scan, kept across swipes)."""
    sc = _flag(ctx, CARD_SCAN_FLAG)
    s = norm(step)
    if not isinstance(sc, dict) or sc.get("step") != s or ctx.step - int(sc.get("at", -99) or -99) > 8:
        return {"step": s, "pos": 0, "seen": {}, "end": False, "start": True, "last": None, "dir": None,
                "swipes": 0, "at": ctx.step, "adj": [], "start_first": None, "end_last": None, "at_start": False}
    return json.loads(json.dumps(sc, ensure_ascii=False))


def _scan_observe(sc: dict, names: list[str]) -> None:
    """Learn from the previous swipe: the same cards again = the list did not move (end / start reached)."""
    d = sc.get("dir")
    if d and sc.get("last") is not None and sorted(names) == sorted(sc["last"]):
        if d == "left":
            sc["pos"] = int(sc.get("pos", 0)) - 1
            sc["end"] = True
        else:
            sc["pos"] = int(sc.get("pos", 0)) + 1
            sc["start"] = True
            sc["at_start"] = True
    elif d == "right":
        sc["start"] = False
        sc["at_start"] = False
    elif d == "left":
        sc["at_start"] = False
    sc["dir"] = None


def _pending_scrolls(pend, step: str) -> int:
    """Swipes counted by the card pending of THIS step only (IT3-4: a pending left by the squad step must not
    count against the support / combo step that follows a manual pick)."""
    if pend is None or not pend.data.get("scrolls"):
        return 0
    ps = pend.data.get("step")
    if ps is not None and norm(ps) != norm(step):
        return 0
    return int(pend.data.get("scrolls", 0) or 0)


def _scan_swipe(sc: dict, direction: str, names: list[str], ctx) -> dict:
    out = dict(sc)
    out["pos"] = int(sc.get("pos", 0)) + (1 if direction == "left" else -1)
    out.update({"dir": direction, "last": list(names), "swipes": int(sc.get("swipes", 0)) + 1, "at": ctx.step})
    return out


def squad_facts(ctx) -> PF.SquadFacts:
    st = ctx.state
    return PF.SquadFacts(target_ending=st.target_ending or getattr(ctx.config, "target_ending", "I") or "I",
                         difficulty=st.difficulty, flags=dict(st.flags or {}), roster=PF.roster(),
                         override=_flag(ctx, "squad_override"))


def _squad_drag(cards, action):
    # A 16px gap between two cards can swallow an entire drag. Keep its
    # length and speed, but start on a visible card instead of the gutter.
    start = 1000 if action == "scroll_left" else 300
    inner = 900 if action == "scroll_left" else 400
    centres = [o.xy[0] for o in cards.options if o.xy and 437 <= o.xy[1] <= 497]
    if centres and min(abs(start-x) for x in centres) > 105 and min(abs(inner-x) for x in centres) <= 95:
        return "squad_inner_left" if action == "scroll_left" else "squad_inner_right"
    return SQUAD_GESTURE[action]


def squad_choice(cards, ctx, sc: dict) -> PF.SquadChoice:
    names = [o.name for o in cards.options]
    _scan_observe(sc, names)
    opts = sorted(cards.options, key=lambda o: int(o.xy[0]) if o.xy else 0)
    # The carousel may swallow a drag as the previous page snaps to its
    # detent. A known later target warrants one extra look at this boundary.
    if sc.get("end") and opts and _flag(ctx, "squad_override"):
        order = PF.squad_list_order()
        wanted = PF.squad_key_of(_flag(ctx, "squad_override"), order)
        edge = PF.squad_key_of(opts[-1].name, order)
        mark = f"{edge}:{_squad_drag(cards, 'scroll_left')}"
        if (wanted and edge and order.index(wanted) > order.index(edge)
                and mark not in sc.get("retried_edges", [])
                and not any(PF.squad_key_of(n, order) == wanted for n in names)):
            sc["end"] = False
            sc["end_last"] = None
            sc.setdefault("retried_edges", []).append(mark)
    ch = PF.choose_squad([(o.name, o.desc or "", int(o.xy[0]) if o.xy else None) for o in opts], sc,
                         squad_facts(ctx))
    sc["seen"] = ch.facts.get("seen", sc.get("seen", {}))
    for k in ("adj", "start_first", "end_last"):             # list coverage (IT3-1)
        if k in ch.facts:
            sc[k] = ch.facts[k]
    return ch


def _squad_confirm_memo(ctx, ch: PF.SquadChoice) -> dict:
    """Facts learnt on the 选择分队 page (SEL-02, CC-MB-01, CC-GN-06, 文明 CC-02) + the SEL-12 report."""
    key = ch.key or ""
    levels = ch.facts.get("levels") or {}
    lvl = levels.get(key)
    memo: dict[str, Any] = {"flags.squad_band": lvl, "flags.squad_pick_report": (ch.report or {}).get("text") or ch.reason}
    if lvl is not None:
        node = (PF.LEVEL_NODES.get(key) or {}).get(lvl)
        memo["flags.squad_level"] = node or ("base" if lvl == 0 else "upgraded")
        if key == "多边贸易" and _flag(ctx, "lifegame_fin") is None:
            memo["flags.lifegame_fin"] = lvl >= 1
    nodes = dict(_flag(ctx, "lifegame_nodes", {}) or {})
    new = {k: True for k, v in (ch.facts.get("nodes") or {}).items() if v and not nodes.get(k)}
    if new:
        nodes.update(new)
        memo["flags.lifegame_nodes"] = nodes
    return memo


def decide_squad(page: Page, ctx) -> tuple[Optional[Decision], Optional[Any], str, list[str], dict]:
    """(decision for a swipe / STOP | None, option to pick, reason, cites, memo for the pick / confirm)."""
    cards = page.payload
    if not PF.selection_spec():
        # specs/squad_selection.json missing (a deploy without specs/): the v0.2 table start.squad_by_ending
        name, reason, cites = P.choose_card(cards, ctx)
        o = next((x for x in cards.options if x.name == name), None) if name else None
        return None, o, reason + "（specs/squad_selection.json 读不到：按 policy_data start.squad_by_ending）", \
            cites, {}
    sc = _scan(ctx, cards.step)
    pend = P.pending_of(ctx, "card")
    sc["swipes"] = max(int(sc.get("swipes", 0)), _pending_scrolls(pend, cards.step))
    ch = squad_choice(cards, ctx, sc)
    names = [o.name for o in cards.options]
    scan_memo = {"flags." + CARD_SCAN_FLAG: dict(sc, at=ctx.step)}
    if ch.action in ("scroll_left", "scroll_right"):
        gesture = _squad_drag(cards, ch.action)
        if int(sc.get("swipes", 0)) >= SQUAD_SCROLL_MAX or gesture not in T.SWIPES:
            why = f"选分队页滑了 {sc.get('swipes')} 次还没定下来: {ch.reason}"
            return _stop(f"{why}。看过的分队: {list((sc.get('seen') or {}).keys())}，选哪个？", why, ch.cites,
                         memo=scan_memo), None, ch.reason, ch.cites, {}
        nsc = _scan_swipe(sc, "left" if ch.action == "scroll_left" else "right", names, ctx)
        label = "卡片左滑看右侧的分队" if ch.action == "scroll_left" else "卡片右滑回到左侧的分队"
        d = _act(_swipe(gesture, label, opening=True), ch.reason, ch.cites,
                 pending=Pending("card", "", {"scrolls": int(nsc["swipes"]), "step": cards.step}, ttl=3),
                 memo={"flags." + CARD_SCAN_FLAG: nsc}, expect=Expect(kinds=[PageKind.CARDS]))
        return d, None, ch.reason, ch.cites, {}
    if ch.action == "stop" or ch.name is None:
        return _stop(f"选分队: {ch.reason}", ch.reason, ch.cites, memo=scan_memo), None, ch.reason, ch.cites, {}
    o = next((x for x in cards.options if x.name == ch.name), None)
    if o is None:
        return _stop(f"选分队: 要选的「{ch.name}」不在这一屏", "squad card not on screen", ch.cites,
                     memo=scan_memo), None, ch.reason, ch.cites, {}
    return None, o, ch.reason, ch.cites, {"scan": scan_memo, "confirm": _squad_confirm_memo(ctx, ch)}


# ---- 招募组合 with a profile (CC-GN-02, MB-05, SEL-09) -------------------------------------------------------
def _trio_classes(trio: list[dict]) -> list[str]:
    out: list[str] = []
    for ent in trio or []:
        for c in str(ent.get("ticket", "")).split("|"):
            if c in P.CLASSES and c not in out:
                out.append(c)
    return out


def combo_preferences(ctx) -> tuple[list[str], str]:
    """Combo names in preference order for the active profile (empty = no profile → v0.2 behaviour)."""
    plan = recruit_systems.selected(ctx)
    if plan:
        return [plan.combo], f"已选{plan.name}体系"
    if _civ_dual_opening(ctx):
        return ["稳扎稳打"], "文明开化八希望双六星开局（凉笙 7:00）"
    key = profile_key(ctx)
    if not key:
        return [], ""
    table = dict(COMBO_BY_SQUAD_DEFAULT)
    table.update(pdget(ctx, "start.recruit_combo_by_squad", {}) or {})
    k = _squad_key(ctx, {kk: vv for kk, vv in table.items() if kk != "default_non_class"})
    want = table.get(k) if k else None
    order: list[str] = [want] if want else []
    src = f"{key} 策略"
    if key == "通用":
        eff = PC.squad_effects(ctx.state.squad_name) or {}
        co = eff.get("combo_order")
        if isinstance(co, list):
            order += [c for c in co if c not in order]
            src = f"通用策略 squad_effects.{_squad_key(ctx, {x: 1 for x in [eff.get('page_name', '')]}) or ''}combo_order"
    elif key == "多边贸易":
        prof = PF.load_profile("多边贸易") or {}
        for alt in (prof.get("opening") or {}).get("combo_alt") or []:
            c = alt.get("combo") if isinstance(alt, dict) else None
            if c and c not in order:
                order.append(c)
    if WIN_LOGI_COMBO_ON and "后勤" in str(ctx.state.squad_name or ""):
        # WIN-LOGI-COMBO (哲三 BV1iaW16HEoT S1: 后勤 稳扎稳打 over 坚不可摧, 结局Ⅳ won; Q-ZS-01 never answered)
        order = [WIN_LOGI_COMBO] + [c for c in order if c != WIN_LOGI_COMBO]
        src += " + WIN-LOGI-COMBO"
    return [c for c in order if c], src


# WIN-LOGI-COMBO (2026-11-15 winners' adoption): 后勤 opens 稳扎稳打 (DB recruit_group_2 = 重装 / 术师 / 狙击 券各一张):
# 机械师 (2 希望) + 维什戴尔 (6) + 深靛 (0) — 哲三 BV1iaW16HEoT S1 / S3; 后勤 starts with 8 希望
WIN_LOGI_COMBO_ON = True
WIN_LOGI_COMBO = "稳扎稳打"
WIN_LOGI_TRIO = [{"ticket": "重装", "pick": "机械师", "hope": 2}, {"ticket": "狙击", "pick": "维什戴尔", "hope": 6},
                 {"ticket": "术师", "pick": "深靛", "hope": 0}]


def decide_combo_profile(page: Page, ctx) -> tuple[Optional[Decision], Optional[Any], str, list[str], dict]:
    """Walk the profile's combo order over the whole card list: a later combo only once every earlier one is
    known to be absent (the list end was seen).  Nothing from the order → the v0.2 fallback (core class, R-S-12)."""
    cards = page.payload
    order, src = combo_preferences(ctx)
    sc = _scan(ctx, cards.step)
    pend = P.pending_of(ctx, "card")
    sc["swipes"] = max(int(sc.get("swipes", 0)), _pending_scrolls(pend, cards.step))
    names = [o.name for o in cards.options]
    _scan_observe(sc, names)
    seen = dict(sc.get("seen") or {})
    for o in cards.options:
        seen[o.name] = {"desc": o.desc or "", "pos": int(sc.get("pos", 0))}
    sc["seen"] = seen
    scan_memo = {"flags." + CARD_SCAN_FLAG: dict(sc, at=ctx.step)}
    cites = P._cites(ctx, ["R-S-11", "R-S-12", "SEL-09"], "start") + ["CC-GN-02"]
    sq = ctx.state.squad_name or "?"
    skipped: list[str] = []
    for i, want in enumerate(order):
        vis = P._match_card(cards.options, want)
        if vis is not None:
            why = f"分队 {sq} → 招募组合「{vis.name}」（{src} 顺序 {order}" + \
                  (f"，前面的 {skipped} 页面上没有" if skipped else "") + "）"
            return None, vis, why, cites, {"scan": scan_memo}
        hit = next((n for n in seen if norm(n) == norm(want)), None)
        if hit is not None:
            p = int(seen[hit].get("pos", 0))
            direction = "right" if p < int(sc.get("pos", 0)) else "left"
            return _combo_swipe(sc, direction, names, ctx, f"「{want}」在{'左' if direction == 'right' else '右'}边，滑回去",
                                cites, cards)
        if not sc.get("end"):
            return _combo_swipe(sc, "left", names, ctx, f"想要「{want}」（{src} 顺序 {order}），先往右看", cites, cards)
        skipped.append(want)
    o, reason, c2 = choose_combo(cards, ctx, profile_order=False)
    if o is not None:
        return None, o, f"{src} 顺序 {order} 都不在页面上 → {reason}", c2 + ["CC-GN-02"], {"scan": scan_memo}
    return _stop(f"选卡页（{cards.step}）: {src} 顺序 {order} 都不在，{reason}。看过: {list(seen)}，选哪个？", reason,
                 cites, memo=scan_memo), None, reason, cites, {}


def _combo_swipe(sc, direction, names, ctx, why, cites, cards):
    gesture = "cards_left" if direction == "left" else "cards_right"
    if int(sc.get("swipes", 0)) >= COMBO_SCROLL_MAX or gesture not in T.SWIPES:
        return _stop(f"招募组合页滑了 {sc.get('swipes')} 次还没找到: {why}。看过: {list((sc.get('seen') or {}).keys())}",
                     "combo scan limit", cites, memo={"flags." + CARD_SCAN_FLAG: dict(sc, at=ctx.step)}), \
            None, why, cites, {}
    nsc = _scan_swipe(sc, direction, names, ctx)
    d = _act(_swipe(gesture, "卡片左滑看右侧的组合" if direction == "left" else "卡片右滑回到左侧的组合", opening=True),
             why, cites, pending=Pending("card", "", {"scrolls": int(nsc["swipes"]), "step": cards.step}, ttl=3),
             memo={"flags." + CARD_SCAN_FLAG: nsc}, expect=Expect(kinds=[PageKind.CARDS]))
    return d, None, why, cites, {}


def _memo_key(step: str) -> str:
    s = norm(step)
    return "squad_name" if "分队" in s else "support_name" if "支援" in s else "recruit_combo"


def selected_is(cards, want, pend_data: Optional[dict]) -> bool:
    """Is the page's 已选中 X our card?  Old arkd shows the selected card by its subtitle (「获得8源石锭」 for
    「调查预付款」): accept X == the card's 卡片说明 text (from this page or remembered when we tapped it), or an
    'option' X sitting right under the raised card (same column)."""
    sel = norm(cards.selected)
    if not sel or want is None:
        return False
    if sel == norm(want.name):
        return True
    descs = [norm(want.desc)] + [norm((pend_data or {}).get("desc"))]
    for d in descs:
        if d and len(sel) >= 3 and (sel in d or d.startswith(sel) or (len(d) >= 3 and d in sel)):
            return True
    sel_opt = next((o for o in cards.options if norm(o.name) == sel), None)
    if sel_opt is not None and sel_opt is not want and abs(sel_opt.xy[0] - want.xy[0]) <= 40 \
            and 10 <= sel_opt.xy[1] - want.xy[1] <= 80:
        return True
    pxy = (pend_data or {}).get("xy")
    if pxy and sel_opt is not None and abs(sel_opt.xy[0] - int(pxy[0])) <= 40 and norm((pend_data or {}).get("target")) == norm(want.name):
        return True
    return False


def _confirm_action(page: Page, cards, name: str) -> Optional[Action]:
    """The ✓ of THIS observation (ark `已选中 X: 确认 tap x,y`), else parse's @肉鸽确认 template action, else
    FIXED_TAPS['card_confirm'] when W2 added it.  Never a coordinate computed here (gap #5 follow-up)."""
    guards = ["确定要这么做"] if page.has_text("确定要这么做") else []
    if cards.confirm_xy is not None:
        return _tap(ActKind.CARD_CONFIRM, f"确认 {name}", name, cards.confirm_xy, "ready 5", guards=guards,
                    meta={"xy_source": "ark 确认 tap", "opening": True})
    for a in page.actions or []:
        if a.kind == ActKind.CARD_CONFIRM and a.safety in (Safety.OK, Safety.COSTLY):
            return Action(**{**a.__dict__, "label": f"确认 {name}", "target": name})
    fx = T.FIXED_TAPS.get("card_confirm")
    if fx is not None:
        return _tap(ActKind.CARD_CONFIRM, f"确认 {name} (固定 ✓)", name, fx, "ready 5", guards=guards,
                    meta={"xy_source": "FIXED_TAPS.card_confirm", "opening": True})
    return None


def decide_cards(page: Page, ctx) -> Decision:
    cards = page.payload
    step = cards.step or ""
    pend = P.pending_of(ctx, "card")
    pdata = dict(pend.data) if pend is not None else {}
    cc = _flag(ctx, "_card_confirm") or {}
    # a confirm was sent on this same step and the step is still here → once more, then STOP (gap #5)
    recent = isinstance(cc, dict) and cc.get("step") == step and ctx.step - int(cc.get("at", -99)) <= 3
    extra: dict = {}
    nstep = norm(step)
    if "分队" in nstep or (("招募组合" in nstep or "组合" in nstep) and combo_preferences(ctx)[0]):
        early, o, reason, cites, extra = (decide_squad(page, ctx) if "分队" in nstep else
                                          decide_combo_profile(page, ctx))
        if early is not None and not (recent and int(cc.get("tries", 1)) >= CARD_CONFIRM_TRIES):
            return early
    else:
        o, reason, cites = choose_option(cards, ctx)
    if recent and int(cc.get("tries", 1)) >= CARD_CONFIRM_TRIES:
        return _stop(f"选卡页「{step}」点了 {cc.get('tries')} 次确认后还在这一步（选中: {cards.selected or '无'}）。请看一下画面",
                     "card confirm did not advance", cites + ["LIVE_RUN_GAPS#5"])
    if o is None:
        n = _pending_scrolls(pend, step)
        if n < CARD_SCROLL_MAX and "cards_left" in T.SWIPES and (cards.more_right or len(cards.options) >= 4):
            return _act(_swipe("cards_left", "卡片左滑看右侧的卡", opening=True),
                        reason + "；左滑看右侧还有没有", cites,
                        pending=Pending("card", "", {"scrolls": n + 1, "step": step}, ttl=3),
                        expect=Expect(kinds=[PageKind.CARDS]))
        return _stop(f"选卡页（{step}）: {reason}。可选: {[x.name for x in cards.options]}，选哪个？", reason, cites)
    name = o.name
    if cards.selected and (selected_is(cards, o, pdata) or (recent and norm(cc.get("target")) == norm(name))):
        a = _confirm_action(page, cards, name)
        if a is None:
            return _stop(f"已选中 {name}，但这次画面上没有确认 ✓ 的坐标", "no confirm xy", cites + ["H-08"])
        tries = int(cc.get("tries", 0)) + 1 if recent else 1
        sub = "" if norm(cards.selected) == norm(name) else f"（页面把选中卡显示成「{cards.selected}」= 它的说明）"
        return _act(a, f"{reason}；已选中{sub}，点确认" + (f"（第 {tries} 次）" if tries > 1 else ""),
                    cites + ["LIVE_RUN_GAPS#5"], clear_pending=True,
                    memo={_memo_key(step): name,
                          "flags._card_confirm": {"step": step, "target": name, "tries": tries, "at": ctx.step},
                          **(extra.get("scan") or {}), **(extra.get("confirm") or {})},
                    expect=Expect(gone=[name]))
    if cards.selected and pend is not None and norm(pend.target) == norm(name) and pdata.get("picked"):
        return _stop(f"点了 {name}，但页面显示选中的是 {cards.selected}（也不是它的说明）", "选卡结果和意图不一致", cites)
    a = P.find_action(page, ActKind.CHOOSE_CARD, target=name, xy=o.xy) or \
        _tap(ActKind.CHOOSE_CARD, f"选卡 {name}", name, o.xy, "ready 3", guards=[name[:8]])
    alts = [Alternative(label=x.name, why_not="排序更靠后或不选") for x in cards.options if x is not o]
    return _act(a, reason, cites, alternatives=alts,
                pending=Pending("card", name, {"step": step, "desc": o.desc, "xy": list(o.xy), "picked": True,
                                               "scrolls": _pending_scrolls(pend, step)}, ttl=3),
                memo=dict(extra.get("scan") or {}), expect=Expect(kinds=[PageKind.CARDS]))


# ==========================================================================================================
# 4. initial tickets (R-S-11..13)
# ==========================================================================================================
def _effects(ctx) -> dict:
    """通用 squad_effects.<squad> while the 通用 profile is active (else {})."""
    return (PC.squad_effects(ctx.state.squad_name) or {}) if profile_key(ctx) == "通用" else {}


def _class_squad(ctx) -> bool:
    """Squads whose 通用 effects give one trio per combo (职业队 / 突破 / 本源 / 后勤)."""
    return isinstance(_effects(ctx).get("opening_trio"), dict)


def opening_variant(ctx) -> tuple[Optional[str], str]:
    """start.opening_choice.rules (the profile overlay replaces them) → 望开 / 洁开 / 鹿开 …  (variant, rule)."""
    rules = pdget(ctx, "start.opening_choice.rules", []) or []
    v = P.build_vars(ctx)
    v.setdefault("sandbox", _flag(ctx, "sandbox"))
    funcs = P.cond_funcs(ctx)
    for r in rules:
        if not isinstance(r, dict):
            continue
        if "if" not in r and "else" in r:
            return str(r["else"]), "else"
        if PF.evaluate(r.get("if"), v, funcs):
            return str(r.get("opening") or ""), str(r.get("if"))
    return None, ""


def _variant_trio(table: Any, variant: Optional[str]) -> Optional[list[dict]]:
    if not isinstance(table, dict) or not variant:
        return None
    base = re.split(r"[（(]", variant, maxsplit=1)[0]
    for k, t in table.items():
        kb = re.split(r"[（(]", str(k), maxsplit=1)[0]
        if isinstance(t, list) and (k == variant or kb == base or (base.endswith("鹿开") and kb.endswith("鹿开"))):
            return [e for e in t if isinstance(e, dict)]
    return None


def _user_opening(ctx) -> Optional[dict]:
    """start.opening_user_override (overlay 92, user 2026-11-12 冬时开 / 灵活部署) for the squads it names."""
    ov = pdget(ctx, "start.opening_user_override", None)
    if not isinstance(ov, dict) or not ov.get("opening"):
        return None
    sq = norm(ctx.state.squad_name or "")
    names = ov.get("squads") or []
    if names and not any(norm(n) in sq for n in names):
        return None
    return ov


# Q-MJ2-02 / VOD-MJ2-OPEN-01 (丶明久 BV1wFxs66EYs 00:52 `000012000` / `000015000`: 突击战术 取长补短 近卫券 page with 赤刃明霄陈 4 and
# 塔露拉 4 → 塔露拉 (the squad's first recruit is 直升 = E2 at once), 塔露拉 S3 carried the run; both 丶明久 runs won with her;
# user 2026-11-17 「Yes, 塔露拉 allowed」): in the 突击战术 + 取长补短 opening the 近卫 entry's pick becomes [塔露拉, 赤刃明霄陈] —
# 塔露拉 when she is on the page (the question was 「页上同时有时选塔露拉？」), else 赤刃明霄陈 as before.  The profile's main_c
# (赤刃明霄陈, later via 突击协议券 / TJ-08) is unchanged.
MJ2_TALULAH_ON = True
MJ2_TALULAH = "塔露拉"
MJ2_TALULAH_REPLACES = "赤刃明霄陈"
MJ2_TALULAH_COMBO = "取长补短"
MJ2_TALULAH_SQUAD = "突击战术"
MJ2_TALULAH_CITES = ["Q-MJ2-02", "VOD-MJ2-OPEN-01", "user 2026-11-17 「Yes, 塔露拉 allowed」", "丶明久 BV1wFxs66EYs 00:52"]


def mj2_talulah_ok(ctx) -> bool:
    """Q-MJ2-02 scope: switch on, 突击战术, combo 取长补短 (chosen, else the preferred one)."""
    if not MJ2_TALULAH_ON or MJ2_TALULAH_SQUAD not in str(ctx.state.squad_name or ""):
        return False
    if (recruit_systems.selected(ctx) != recruit_systems.SYSTEMS["talulah"]
            and not recruit_systems.midgame_priority(ctx, MJ2_TALULAH)):
        return False
    combo = ctx.state.recruit_combo or next(iter(combo_preferences(ctx)[0]), None)
    return bool(combo) and norm(combo) == norm(MJ2_TALULAH_COMBO)


def opening_trio(ctx) -> tuple[Optional[str], list[dict], bool]:
    plan = recruit_systems.selected(ctx)
    if plan:
        return plan.name, plan.opening_trio(), False
    if ctx.state.recruit_combo == "稳扎稳打" and _civ_dual_opening(ctx):
        return "文明开化双六星", [{"ticket": "重装", "pick": "机械师", "hope": 2},
                                  {"ticket": "狙击", "pick": "维什戴尔", "hope": 6},
                                  {"ticket": "术师", "pick": "布丁", "hope": 0}], False
    k, trio, inferred = _opening_trio_raw(ctx)
    if not mj2_talulah_ok(ctx):
        return k, trio, inferred
    out = []
    for e in trio:
        picks = e.get("pick")
        picks = picks if isinstance(picks, list) else [picks]
        if any(P.same_op(p, MJ2_TALULAH_REPLACES) for p in picks if p) \
                and not any(P.same_op(p, MJ2_TALULAH) for p in picks if p):
            e = {**e, "pick": [MJ2_TALULAH] + list(picks),
                 "note": (str(e.get("note") or "") + "；Q-MJ2-02：同页有塔露拉时选塔露拉（直升精二，用户 11-17）").lstrip("；")}
        out.append(e)
    return k, out, inferred


def _opening_trio_raw(ctx) -> tuple[Optional[str], list[dict], bool]:
    """(squad key, trio entries, inferred).  With a squad profile: 通用 → squad_effects.<squad>.opening_trio[the
    chosen combo] (CC-GN-02) or, for squads without 直升, the opening_choice variant (GN-09); 多边贸易 → its
    opening_trio_variants by opening_choice (CC-MB-04; 坚不可摧 fallback = 鹿开).  Otherwise policy_data
    start.opening_trio (the overlay put 文明开化's trio there), else the code default."""
    # user 2026-11-12 （手动操作偏好） / 「杰哥，冬时，深蓝色开局」: start.opening_user_override (overlay 92) wins
    ov = _user_opening(ctx)
    if ov:
        t = (pdget(ctx, "start.opening_trio", {}) or {}).get(ov["opening"])
        if isinstance(t, list) and t:
            return str(ov["opening"]), [e for e in t if isinstance(e, dict) and e.get("ticket") != "*"], False
    key = profile_key(ctx)
    if key == "通用":
        eff = _effects(ctx)
        sk = PF.squad_key_of(ctx.state.squad_name, (PF.load_profile("通用") or {}).get("squad_effects", {}).keys())
        trios = eff.get("opening_trio")
        sub_t = pdget(ctx, "start.sub_opening_trio", None)   # GAP-PH-01: a sub-profile's own trio (突击战术 阿米娅)
        if isinstance(trios, dict) and isinstance(sub_t, dict) and sub_t:
            trios = sub_t
        if isinstance(trios, dict):
            combo = ctx.state.recruit_combo or next(iter(combo_preferences(ctx)[0]), None)
            c = next((k for k in trios if combo and norm(k) == norm(combo)), None)
            if c and isinstance(trios[c], list):
                return sk, [e for e in trios[c] if isinstance(e, dict)], False
            if c is None and WIN_LOGI_COMBO_ON and combo and norm(combo) == norm(WIN_LOGI_COMBO) \
                    and "后勤" in str(ctx.state.squad_name or ""):
                return sk, [dict(e) for e in WIN_LOGI_TRIO], False      # WIN-LOGI-COMBO (哲三 S1 / S3)
        elif eff:
            var, _ = opening_variant(ctx)
            gen = (((PF.load_profile("通用") or {}).get("opening") or {}).get("opening_choice") or {}).get("trios")
            t = _variant_trio(gen, var) or _variant_trio(pdget(ctx, "start.opening_trio", {}), var)
            if t:
                return sk, t, False
    elif key == "多边贸易":
        prof = PF.load_profile("多边贸易") or {}
        variants = (prof.get("opening") or {}).get("opening_trio_variants")
        var = "鹿开" if norm(ctx.state.recruit_combo) == "坚不可摧" else opening_variant(ctx)[0]
        t = _variant_trio(variants, var)
        if t:
            return "多边贸易", t, False
    pdt = pdget(ctx, "start.opening_trio", {}) or {}
    k = _squad_key(ctx, {kk: vv for kk, vv in pdt.items() if isinstance(vv, list)})
    if k:
        return k, [e for e in pdt[k] if isinstance(e, dict)], False
    k = _squad_key(ctx, OPENING_TRIO_DEFAULT)
    if k:
        return k, OPENING_TRIO_DEFAULT[k], True
    return None, [], False


def ticket_order(ctx) -> list[str]:
    _, trio, _ = opening_trio(ctx)
    order: list[str] = []
    for ent in trio:
        for c in str(ent.get("ticket", "")).split("|"):
            if c in P.CLASSES and c not in order:
                order.append(c)
    for c in P.DEFAULT_TICKET_ORDER:
        if c not in order:
            order.append(c)
    return order


def decide_tickets(page: Page, ctx) -> Decision:
    tp = page.payload
    usable = [t for t in tp.tickets if not t.used and t.xy is not None]
    xy = getattr(tp, "call_confirm_xy", None)
    pend = ctx.state.pending
    called = ctx.state.flags.get("dead_end_called")
    if not usable and xy and ((called is not None and called == ctx.state.floor)
                              or (pend is not None and pend.kind == "event" and "召集同伴" in (pend.target or ""))):
        # LRG #16: 险路尽头「召集同伴」 selected but not confirmed (the page still shows 「你有1张招募券」 and ✓)
        a = Action(kind=ActKind.EVENT_CONFIRM, label="确认 召集同伴 (✓)", target="确定这么做", xy=tuple(xy),
                   script=f"tap {xy[0]},{xy[1]}; ready 5", guards=["确定这么做"], safety=Safety.OK)
        return Decision(kind=DecisionKind.ACT, action=a, reason="险路尽头「召集同伴」已选中待确认 → 点 ✓ 进特别招募",
                        cites=["LIVE_RUN_GAPS#16", "R-F-21"], clear_pending=pend is not None,
                        expect=Expect(kinds=[PageKind.SPECIAL_RECRUIT]),
                        memo={"flags._tickets_empty_waits": 0} if _flag(ctx, "_tickets_empty_waits") else {})
    if not usable:
        # integration v0.3 (IT3-10): live run 7 step 90 — right after 险路尽头「召集同伴」 a transition frame showed
        # 「招募券: 你有1张招募券: 已用」 and the pilot stopped; the next frame was the 特别招募 page.  Look once more.
        waits = int(_flag(ctx, "_tickets_empty_waits", 0) or 0)
        if waits < 1:
            a = Action(kind=ActKind.WAIT, label="等待 ready 3", script="ready 3", safety=Safety.OK)
            return Decision(kind=DecisionKind.WAIT, action=a, reason="招募券页没有可用的券（过场？）：等一下再看",
                            cites=["R-S-13", "H-07"], memo={"flags._tickets_empty_waits": waits + 1})
        return _stop("招募券页没有可用的券（都已用完？）", "no ticket", ["R-S-13"],
                     memo={"flags._tickets_empty_waits": 0})
    order = ticket_order(ctx)
    usable.sort(key=lambda t: order.index(P.ticket_class(t.name)) if P.ticket_class(t.name) in order else 99)
    t = usable[0]
    k, _, inferred = opening_trio(ctx)
    cites = P._cites(ctx, ["R-S-13", "R-S-11"], "start")
    a = P.find_action(page, ActKind.USE_TICKET, target=t.name, xy=t.xy) or \
        _tap(ActKind.USE_TICKET, f"用 {t.name} 招募", t.name, t.xy, "ready 5", guards=[t.name])
    remaining = [P.ticket_class(x.name) for x in usable[1:] if P.ticket_class(x.name)]
    why = f"开局先点核心: 职业顺序 {order[:4]}…（分队 {k or '未知'}{'，推断的开局三人' if inferred else ''}）→ {t.name}"
    return _act(a, why, cites,
                pending=Pending("recruit", "", {"ticket": t.name, "cls": P.ticket_class(t.name), "initial": True,
                                                "remaining": remaining}, ttl=3),
                memo={**({"flags._tickets_empty_waits": 0} if _flag(ctx, "_tickets_empty_waits") else {}),
                      **(init_reset_memo() if INIT_PAGE_ON else {})},
                expect=Expect(kinds=[PageKind.RECRUIT, PageKind.SQUAD_PICK]))


# ==========================================================================================================
# 5. initial recruit (gap #7)
# ==========================================================================================================
def is_initial_recruit(page: Page, ctx) -> bool:
    p = ctx.state.pending
    if p is not None and p.kind == "recruit" and p.data.get("initial"):
        return True
    return norm(ctx.state.step_title) == "初始招募" and ctx.state.floor is None


def _infer_class(ctx, cards) -> Optional[str]:
    p = ctx.state.pending
    if p is not None and p.kind == "recruit" and p.data.get("cls"):
        return p.data["cls"]
    votes: dict[str, int] = {}
    for c in cards:
        if c.random_direct or c.promoted:
            continue
        k = P.class_of(ctx, c.name)
        if k:
            votes[k] = votes.get(k, 0) + 1
    if not votes:
        return None
    best = max(votes.items(), key=lambda kv: kv[1])
    return best[0] if list(votes.values()).count(best[1]) == 1 else None


def _trio_pick(ctx, cls: Optional[str], name: str) -> Optional[tuple[int, dict]]:
    _, trio, _ = opening_trio(ctx)
    for i, ent in enumerate(trio):
        tcls = str(ent.get("ticket", "")).split("|") if ent.get("ticket") else []
        if cls and tcls and cls not in tcls:
            continue
        picks = ent.get("pick")
        picks = picks if isinstance(picks, list) else [picks]
        for j, p in enumerate(picks):
            if P.same_op(name, p):
                return i * 10 + j, ent
    return None


def _reserve(ctx, remaining: list[str]) -> int:
    """Hope the squad's trio still needs for the other unused initial tickets."""
    _, trio, _ = opening_trio(ctx)
    need = 0
    for cls in remaining or []:
        for ent in trio:
            if cls in str(ent.get("ticket", "")).split("|"):
                need += int(ent.get("hope", 0) or 0)
                break
    return need


# ---------------------------------------------------------------------------------------------------- run 26 fixes
# run 26 (2026-11-14) opening: the 辅助 page's first screen had no 深海色 → the pilot took 灵知 (6 hope of 7) and the
# 特种 ticket got 阿消 instead of 予愿安洁莉娜.  Two causes: (1) the initial recruit never paged the list; (2) the
# pending that carried the unused tickets ('remaining') was gone on that page (pending None) → hope reserve 0.
INIT_RESERVE_FALLBACK_ON = True   # test switch: no 'remaining' → reserve = trio entries (other classes) not yet in squad
INIT_RESERVE_HARD_ON = True       # test switch: a non-plan card that breaks the plan's hope reserve is never taken
INIT_PAGE_ON = True               # test switch: page the whole initial list for the plan pick; go back to the best
INIT_MAX_SCROLLS = 8
INIT_FLAGS = ("init_scrolls", "init_pos", "init_ended", "init_seen", "init_last", "init_cls")
RUN26_CITES = ["run26-opening", "用户 2026-11-14「修复脚本」"]


def _reserve_fallback(ctx, cls: Optional[str]) -> int:
    """Hope the plan still needs on OTHER tickets: trio entries of another class whose picks are not in the squad."""
    _, trio, _ = opening_trio(ctx)
    need = 0
    for ent in trio:
        tcls = [t for t in str(ent.get("ticket", "")).split("|") if t]
        if not tcls or "*" in tcls or (cls and cls in tcls):
            continue
        picks = ent.get("pick")
        picks = picks if isinstance(picks, list) else [picks]
        if any(p and P.in_squad(ctx, p) for p in picks):
            continue
        need += int(ent.get("hope", 0) or 0)
    return need


def _plan_wants(ctx, cls: Optional[str]) -> list[str]:
    """Opening-plan picks for THIS ticket's class that are not in the squad yet (empty: nothing to page for)."""
    if not cls:
        return []
    _, trio, _ = opening_trio(ctx)
    out: list[str] = []
    for ent in trio:
        tcls = [t for t in str(ent.get("ticket", "")).split("|") if t]
        if cls not in tcls:
            continue
        picks = ent.get("pick")
        picks = [p for p in (picks if isinstance(picks, list) else [picks]) if p and p != "临时"]
        if picks and not any(P.in_squad(ctx, p) for p in picks):
            out += picks
    return out


def init_reset_memo() -> dict:
    return {f"flags.{k}": None for k in INIT_FLAGS}


def _init_page_step(page: Page, rp, ctx, ranked, pend) -> Optional[Decision]:
    """INIT_PAGE_ON: None = choose on this page; else a scroll (forward until the plan pick shows up or the list
    ends, then back to the page of the best card seen)."""
    if not INIT_PAGE_ON:
        return None
    fl = ctx.state.flags or {}
    cls = fl.get("init_cls") or _infer_class(ctx, rp.cards)   # later screens may not vote a class: keep the first
    hope = rp.hope if rp.hope is not None else ctx.state.hope
    seek_caster = (cls == "术师" and hope is not None and hope > _reserve_fallback(ctx, cls)
                   and not P.in_squad(ctx, recruit_systems.FIRST_CASTER)
                   and not direct_guard(ctx, recruit_systems.FIRST_CASTER, cls))
    if seek_caster and any(P.same_op(c.name, recruit_systems.FIRST_CASTER) for c in rp.cards):
        seek_caster = False
    if not seek_caster and any(s >= 200.0 for _c, s, _w, _ct in ranked):
        return None
    if not seek_caster and not _plan_wants(ctx, cls):
        return None
    scrolls = int(fl.get("init_scrolls") or 0)                # forward swipes made (bounded by INIT_MAX_SCROLLS)
    pos = int(fl.get("init_pos") or 0)                        # page index we believe is on screen
    ended = bool(fl.get("init_ended"))
    names = [P.base_name(c.name) for c in rp.cards if c.name]
    last = fl.get("init_last")
    if not ended and scrolls > 0 and last == names:
        ended, pos = True, pos - 1                             # the last forward swipe did not move: list end
    if not ended and scrolls >= INIT_MAX_SCROLLS:
        ended = True
    seen = {n: data for n, data in (fl.get("init_seen") or {}).items() if recruit_systems.allows_name(ctx, n)}
    for c, s, w, _ct in ranked:
        if c.name and s > 0:
            n = P.base_name(c.name)
            if n not in seen or s > float(seen[n].get("score") or 0):
                seen[n] = {"score": s, "page": pos, "hope": c.hope, "why": w}
    keep = Pending(pend.kind, pend.target, dict(pend.data), ttl=3) if pend is not None else None
    if not ended:
        a = P.build_swipe("recruit_more", f"初始招募列表 往右翻 ({scrolls + 1}/{INIT_MAX_SCROLLS})")
        return _act(a, "这一屏没有开局计划里的人 → 往右翻完整个列表再决定（run 26 修复）", RUN26_CITES,
                    pending=keep, expect=Expect(kinds=[PageKind.RECRUIT]),
                    memo={"flags.init_scrolls": scrolls + 1, "flags.init_pos": pos + 1, "flags.init_seen": seen,
                          "flags.init_last": names, "flags.init_ended": False, "flags.init_cls": cls})
    best = max(seen.items(), key=lambda kv: float(kv[1].get("score") or 0), default=None)
    if best is None or best[0] in names or int(best[1].get("page") or 0) >= pos or pos <= 0:
        return None                                            # best card is here (or nothing better seen): choose
    a = P.build_swipe("recruit_back", f"初始招募列表 往回翻（去招 {best[0]}）")
    return _act(a, f"整个列表看完了，最好的是前面那页的 {best[0]}（{best[1].get('why')}）→ 往回翻",
                RUN26_CITES, pending=keep, expect=Expect(kinds=[PageKind.RECRUIT]),
                memo={"flags.init_pos": pos - 1, "flags.init_seen": seen, "flags.init_last": names,
                      "flags.init_ended": True, "flags.init_scrolls": scrolls, "flags.init_cls": cls})


def direct_guard(ctx, name: str, cls: Optional[str]) -> Optional[str]:
    """CC-GN-01 / GN-06 (通用 profile, squads with 直升): until the 直升 target is recruited, no other 本家 4★+
    (0-hope 4★ included) — the first 本家 4★+ recruit takes the 直升.  Returns the reason to skip, else None."""
    du = _effects(ctx).get("direct_upgrade")
    if not isinstance(du, dict) or PC.direct_target_done(ctx.state):
        return None
    ro = PF.roster()
    kcls = P.class_of(ctx, name) or (ro.row(name) or {}).get("profession") or cls
    if kcls not in (du.get("classes") or []):
        return None
    rar = P.rarity(ctx, name) or ro.rarity(name)
    if rar is not None and rar < 4:
        return None
    targets = list(du.get("target_order") or [])
    plan = recruit_systems.selected(ctx)
    if plan and P.same_op(name, plan.core):
        return None
    if any(P.same_op(t, MJ2_TALULAH_REPLACES) for t in targets) and mj2_talulah_ok(ctx):
        targets = [MJ2_TALULAH] + targets              # Q-MJ2-02: 塔露拉 may take the 直升 (user 11-17)
    if any(P.same_op(name, t) for t in targets):
        return None
    return f"直升保护:{kcls} 是本家职业，第一个本家 4★+ 要留给直升目标 {targets}（{name} 不招）"


def opening_block(ctx, name, cls, card):
    from bfpilot import recruit_eligibility as eligibility
    if not recruit_systems.allows_name(ctx, name, temporary=getattr(card, "temp", False)):
        return recruit_systems.restriction(ctx, name)
    verdict = eligibility.verdict(ctx, name, card=card, rarity_hint=getattr(card, "rarity", None), initial=True)
    if verdict.blocked and _trio_pick(ctx, cls, name) is None:
        return verdict.why
    return None


def score_initial(card, ctx, v: dict, cls: Optional[str], hope: Optional[int], reserve: int
                  ) -> tuple[float, str, list[str]]:
    """Score of one card on an INITIAL recruit page.  -1 = never.  No R-R-02 store block: an initial ticket can
    not be stored, so a first-tier carry is taken at E1 (gap #7)."""
    name = P.base_name(card.name)
    if card.random_direct or card.suspect_ocr:
        return -1.0, "随机直升/OCR 可疑卡，不点", ["H-07"]
    if card.lacking_hope or card.hope is None or (hope is not None and card.hope > hope):
        return -1.0, f"希望不足（要 {card.hope}，有 {hope}）", ["R-R-01"]
    if P.in_squad(ctx, name):
        return -1.0, f"{name} 已在队里", []
    blocked = opening_block(ctx, name, cls, card)
    if blocked:
        return -1.0, blocked, ["USER-RR-5STAR-GATE"]
    if any(P.same_op(name, n) for n in P.never_names(ctx)) and not P.same_op(name, "望"):
        return -1.0, f"{name} 在默认不抓名单", P._cites(ctx, ["R-R-10"], "operator_tiers")
    if (P.same_op(name, "望") and P.in_squad(ctx, "予愿安洁莉娜")) or (P.same_op(name, "予愿安洁莉娜") and P.in_squad(ctx, "望")):
        return -1.0, "一局不同时出望和洁", ["R-R-10"]
    dg = direct_guard(ctx, name, cls)
    if dg:
        return -1.0, dg, ["CC-GN-01", "GN-06"]
    tp = _trio_pick(ctx, cls, name)
    if (cls == "术师" and name == recruit_systems.FIRST_CASTER and hope is not None
            and hope - card.hope >= reserve):
        return 310.0, "术师一抓莫菲丝，余下希望足够完成开局招募", ["USER-CASTER-FIRST"]
    if tp is not None:
        idx, ent = tp
        s = 300.0 - idx
        why = f"开局三人: {cls or '?'}券 → {name}" + (f"（{ent['note']}）" if ent.get("note") else "")
        cites = P._cites(ctx, ["R-S-11", "R-S-12", "R-S-13"], "start")
        if ent.get("inferred"):
            why += " [推断]"
    else:
        tcls, ent = P.tier_entry(ctx, name)
        cites = ["R-R-10"]
        if ent is None:
            t6 = P.six_star_tier(ctx, name)
            s = {"T0": 80.0, "T1": 55.0, "T2": 35.0, "T3": 20.0, "T4": 10.0}.get(t6 or "", 12.0 if card.hope == 0 else 5.0)
            why = f"{name} 不在抓位表；六星评级 {t6 or '无'}"
        else:
            tier = ent.get("tier", "low")
            s = P.TIER_SCORE.get(tier, 10.0)
            why = f"{name} 是{tcls}" + {"first": "一抓", "second": "二抓", "cond": "条件抓", "low": "低星过渡"}.get(tier, tier)
            if tier == "cond":
                if ent.get("if"):
                    vv = dict(v)
                    after = (hope - card.hope) if hope is not None and card.hope is not None else None
                    vv["can_e2_now"] = bool(card.promoted) or (after is not None and after >= P.promote_cost(ctx, name))
                    row = P._kb_op(ctx, name)
                    vv.setdefault("can_e2", (int(row.get("elite", 0) or 0) >= 2) if row else None)
                    val, missing = P.cond(ent["if"], vv, P.cond_funcs(ctx))
                    s = 60.0 if val is True else 25.0
                    why += f"（条件 {ent['if']} {'成立' if val is True else '不成立/未知'}）"
                else:
                    s = 30.0
            acct = str(ent.get("account", ""))
            if acct and ("精零" in acct or "无记录" in acct):
                row = P._kb_op(ctx, name)
                if not row or int(row.get("elite", 0) or 0) < 1:
                    s -= 50.0
                    why += f"；账号练度 {acct}"
                    cites.append("R-R-12")
        if any(P.same_op(name, n) for n in P.MAIN_CARRIES):
            s += MAIN_CARRY_BONUS
            direct = bool(card.promoted) or (class_discount(ctx, tcls or cls) and P.rarity(ctx, name) == 6)
            why += "；首招主C" + ("直升精二" if direct else "（精一先用，之后先行一步/典训/希望精二；初始券不能存，R-R-02 存券规则不适用）")
            cites += ["R-R-02", "LIVE_RUN_GAPS#7"]
        order = [P.base_name(x) for x in (pdget(ctx, "cross_class_order", []) or [])]
        if name in order:
            s += max(0, 9 - order.index(name))
    if tp is None:
        # the hope tie-break is for free choices only: inside a trio pick list the list order is the preference
        # (复核 2026-11-11: 机械师 2 希望 = 290-1 tied 古米 0 希望 = 289 and the card order decided → 古米)
        s -= 0.5 * (card.hope or 0)
    if hope is not None and reserve and tp is None and (card.hope or 0) > 0 and hope - card.hope < reserve:
        if INIT_RESERVE_HARD_ON and _user_opening(ctx):          # the user's own opening plan is binding
            return -1.0, (f"{name}: 花 {card.hope} 后只剩 {hope - card.hope}，开局计划后面的券还要 {reserve} 希望"
                          "（run 26：灵知 吃掉了 予愿安洁莉娜 的希望）"), ["R-R-01"] + RUN26_CITES
        s -= 60.0
        why += f"；花 {card.hope} 后不够后面开局核心要的 {reserve} 希望"
        cites = cites + ["R-R-01"]
    return s, why, cites


def rank_initial(rp, ctx) -> list[tuple[Any, float, str, list[str]]]:
    v = P.build_vars(ctx)
    cls = _infer_class(ctx, rp.cards)
    hope = rp.hope if rp.hope is not None else v.get("hope")
    p = ctx.state.pending
    remaining = list(p.data.get("remaining") or []) if p is not None and p.kind == "recruit" else []
    reserve = _reserve(ctx, remaining)
    if INIT_RESERVE_FALLBACK_ON:
        reserve = max(reserve, _reserve_fallback(ctx, cls))       # run 26: 'remaining' was lost with the pending
    out = [(c, *score_initial(c, ctx, v, cls, hope, reserve)) for c in rp.cards]
    out.sort(key=lambda t: -t[1])
    return out


def choose_initial(rp, ctx) -> tuple[Optional[Any], str, list[str]]:
    ranked = rank_initial(rp, ctx)
    good = [r for r in ranked if r[1] > 0]
    if not good:
        return None, "初始招募页没有能招的人", ["H-07"]
    c, s, why, cites = good[0]
    if s + 0.5 * (c.hope or 0) < INITIAL_STRONG and (c.hope or 0) > 0:
        zero = [r for r in good if r[0].hope == 0]
        if zero:
            z = zero[0]
            return z[0], (f"没有值得花希望的人（最好 {c.name} {s:.0f}）→ 拿 0 希望的 {z[0].name}（{z[2]}；初始券不能存）"), \
                z[3] + ["R-R-01", "R-R-02"]
    return c, f"{why}（分 {s:.0f}）", cites


def decide_initial_recruit(page: Page, ctx) -> Decision:
    rp = page.payload
    pend = P.pending_of(ctx, "recruit")
    if pend is not None and pend.target:
        name = P.base_name(pend.target)
        card = next((c for c in rp.cards if P.same_op(P.base_name(c.name), name)), None)
        if not opening_block(ctx, name, pend.data.get("cls"), card):
            return P.decide_recruit(page, ctx)
        # Re-decide a selection saved by an older build, keeping the ticket class and opening context.
        data = {k: v for k, v in pend.data.items() if k in ("initial", "source", "cls", "ticket")}
        pend = replace(pend, target="", data=data)
        ctx.state.pending = pend
    # ark #54 招募卡名字存疑: decide on the full names (左侧详情 after an inspect tap), never on a doubtful short name
    rp, doubt, dz = P.recruit_doubt_view(rp, ctx)
    if dz is not None:
        return dz
    if not doubt:
        ps = _init_page_step(page, rp, ctx, rank_initial(rp, ctx), pend)
        if ps is not None:
            return ps
    card, reason, cites = choose_initial(rp, ctx)
    if doubt:
        g = P.recruit_doubt_gate(page, rp, doubt, ctx,
                                 lambda r: (lambda c: ("recruit", c) if c is not None else ("none", None))(choose_initial(r, ctx)[0]),
                                 pend, base=("recruit", card) if card is not None else ("none", None))
        if g is not None:
            return g
    if card is None:
        names = [f"{c.name}(希望{c.hope})" for c in rp.cards if not c.random_direct]
        return _stop(f"初始招募: {reason}。页面上 {names}；放弃会丢掉这张券。怎么处理？", reason, cites)
    base = dict(pend.data) if pend is not None else {"initial": True}
    cls = base.get("cls") or _infer_class(ctx, rp.cards)
    a = P.pick_or_build(page, ActKind.PICK_CARD, card.name, card.xy, f"选 {card.name}(希望{card.hope})",
                        settle="ready 3", guards=P.doubt_guard(card))
    kcls = P.class_of(ctx, card.name) or cls
    direct = bool(card.promoted) or (class_discount(ctx, kcls) and P.rarity(ctx, card.name) == 6)
    data = {**base, "picked": True, "hope": card.hope, "promotion": False, "promoted": bool(card.promoted),
            "direct": direct, "temp": bool(card.temp), "cls": cls, "why": reason, "cites": cites, "initial": True,
            "source": "initial"}
    alts = [Alternative(label=f"{c.name}(希望{c.hope})", score=s if s > 0 else None, why_not=w)
            for c, s, w, _ in rank_initial(rp, ctx)[:6] if c is not card]
    return _act(a, reason, cites, pending=Pending("recruit", P.base_name(card.name), data, ttl=3), alternatives=alts,
                expect=Expect(kinds=[PageKind.RECRUIT]), memo=init_reset_memo() if INIT_PAGE_ON else {})


__all__ = ["harvest_page", "decide_rogue_main", "decide_difficulty", "parse_difficulty", "choose_difficulty",
           "decide_cards", "choose_option", "choose_combo", "selected_is", "decide_tickets", "ticket_order",
           "is_initial_recruit", "decide_initial_recruit", "choose_initial", "rank_initial", "score_initial",
           "opening_trio", "ending_of_level", "start_xy"]

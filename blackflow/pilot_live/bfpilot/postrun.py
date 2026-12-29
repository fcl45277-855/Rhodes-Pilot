"""bfpilot.postrun - the out-of-run loop (pilot v0.2, implementer "postrun").

After a run ends the pilot is on pages the in-run engine does not own: the ending cutscene, the run summary pages,
the 本月委托 card, the 新解锁收藏品 card, then the theme main page (rogue_main).  drive() takes them:

  1. results   剧情动画 → 跳过 (and its confirm), 本次探索结算页 / 肉鸽结算 / 特勤经验转化 / 新解锁收藏品 → 点空白继续,
               本月委托 → 关闭, blank transition frames → wait;
  2. theme     rogue_main: open 源流堆栈 (theme-level rewards); 可领取≥1 → 一键领取 (the only button pressed there);
               可领取0 → back;
  3. lifegame  rogue_main: open 生命游戏; spend 演化算子 strictly by the manual's priority list (手册02§7.1).  The
               nodes are icons without text, so each node is tapped (select only) to read its name / cost on the
               bottom panel; 确认升级 only for the next wanted node when its panel shows 可升级 with cost <= 演化算子
               (i.e. its prerequisite is lit); when the next wanted node is too expensive or still locked, the
               points are saved; back;
  4. opening   with --new-run: the RunState is reset in place and rogue_main is handed to the engine, whose
               opening flow (policy_opening: 保密等级 → 开始探索 → 收获培育成果 → 分队/支援/组合 → 初始招募) starts the
               next run.  `pilot.py postrun --new-run` runs that opening until the run is on the map;
               `pilot.py run --forever --new-run` alternates drive() with the in-run loop (battles stay the user's).

Safety (own gate `vet_post`, on top of safety.py's helpers):
- every input carries a postrun sub-kind (Action.meta['postrun']); the gate re-derives the one allowed point for
  that sub-kind from THIS observation (源流堆栈 / 生命游戏 entry, 一键领取, 确认升级, node list, 跳过 …) and refuses
  anything else (H-08);
- never any input on battle / formation / squad-pick / in-run / unknown pages (unknown: one wait, then STOP);
- never 放弃本次探索 / 前瞻性投资系统 / 直接耗尽行动力 / 开始行动 / originite / 合成玉 / 提货券: those words are refused in
  labels and their on-screen positions are no-go zones;
- 确认升级 (FORBIDDEN_TEXT H-07 elsewhere) only as `lg_buy`: panel name == the action target, the name is in the
  priority list and not skipped, panel shows 可升级 with a known cost <= 演化算子, no ✗算子不足; a buy after which
  演化算子 did not drop by exactly the cost is a verify failure (STOP, never re-tapped);
- the theme page must follow the 源流堆栈 tap within one wait, else STOP (no blind back); after 一键领取 an unknown
  page (the reward popup was never recorded) gets one wait, then STOP for the user.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field, fields as dc_fields
from typing import Any, Callable, Optional

from bfpilot import engine as E
from bfpilot import safety
from bfpilot import state as S
from bfpilot import types as T
from bfpilot.types import (ActKind, Action, Decision, DecisionKind, Page, PageKind, PopupKind, RunState, StepOutcome,
                           TrivialKind, XY)

# ----------------------------------------------------------------------------------------------------------
# constants
# ----------------------------------------------------------------------------------------------------------
BLANK_CONTINUE: XY = (640, 600)        # summary / unlocks pages: 点空白继续
PANEL_CLOSE: XY = (640, 690)           # 本月委托 关闭 / 生命游戏 关面板 (下方空白)
HARVEST_OK: XY = (640, 592)            # 收获培育成果 ✓ (only to recognise the page; the opening flow taps it)
LG_PREV: XY = (48, 372)                # 生命游戏 ‹
LG_NEXT: XY = (1230, 372)              # 生命游戏 ›
NODE_TOL = 30                          # px: the same lifegame node across observations
BOTTOM_ROW_Y = 560                     # nodes below this are covered by an open bottom panel

# words that must never be tapped (their OCR position is a no-go zone on postrun pages)
DENY_WORDS = re.compile(r"放弃|投资|余额|提取|耗尽|开始行动|开始突袭|至纯源石|合成玉|提货券|购买|兑换|蚀刻章|实践者|"
                        r"特勤干员培训|快速参考|黑流数据库|常规行动")
DENY_RADIUS = 40

# 手册02§7.1 「我方建议顺序」 (brief §6).  repeat = how many nodes / levels of that name to buy.
DEFAULT_LIFEGAME_PRIORITY: list[dict] = [
    {"name": "眼睛", "cost": 1}, {"name": "育儿袋", "cost": 1}, {"name": "脊髓", "cost": 2},
    {"name": "额叶", "cost": 2}, {"name": "声带", "cost": 1}, {"name": "鳃", "cost": 2}, {"name": "鳍", "cost": 5},
    {"name": "信息素", "cost": 5}, {"name": "翅膀", "cost": 4}, {"name": "颊囊", "cost": 3, "repeat": 2},
    {"name": "羽毛", "cost": 2}, {"name": "顶冠", "cost": 5}, {"name": "鸣管", "cost": 3}, {"name": "喙", "cost": 3},
    {"name": "牙齿", "cost": 4}, {"name": "瘤胃", "cost": 3, "repeat": 5}, {"name": "鳔", "cost": 3},
    {"name": "手掌", "cost": 3}, {"name": "舌", "cost": 3}, {"name": "血管", "cost": 3},
    # numeric nodes (manual: after the list above)
    {"name": "心脏", "cost": 1, "repeat": 5}, {"name": "前肢", "cost": 3}, {"name": "血液", "cost": 3},
    {"name": "爪", "cost": 3}, {"name": "利爪", "cost": None}, {"name": "皮", "cost": 3}, {"name": "毛皮", "cost": None},
    {"name": "骨架", "cost": None, "repeat": 2}, {"name": "脑", "cost": None}, {"name": "甲壳", "cost": 3},
    {"name": "壳", "cost": None}, {"name": "食道", "cost": None},
]
# 「打Ⅱ/Ⅲ前补加生命节点」 (position inferred, brief §6)
DEFAULT_PROMOTE_IF = [{"if_endings": ["II", "III"], "names": ["心脏"], "after": "声带"}]
DEFAULT_SKIP_NAMES = ["眼睛", "信息素"]          # brief §6: already bought by the user
LIFEGAME_CITE = "手册02§7.1"
# user rule 2026-11-11「可以买鳍」: policy_data.lifegame.priority is user-owned (overlays cannot touch it); extra nodes
# from lifegame.priority_extra (BWiki 生命游戏全节点) are only ever inserted AFTER this node, never before it
LIFEGAME_USER_FIRST = "鳍"

# pages after which `run --forever` hands control to drive()
POSTRUN_ENTRY = {"story", "summary", "unlocks", "commission", "theme", "lifegame", "data_log", "end_page"}
# ark #60 (2026-11-14): the result screen's 「数据回溯」 scroll = the game's own full run log (every floor, node, buy / sell,
# recruit, part use).  User decision 2026-11-14 「Press SKIP」: the pilot presses its SKIP (the position read from THIS
# observation).  config.json postrun.data_log_skip = false → wait while it scrolls instead (frames for runlog_stitch.py).
DATA_LOG_ON = True                      # module switch: recognise the 数据回溯 page (False → old unknown-page path)
_DATA_LOG_RE = r"^数据回溯·事件记录"
_DATA_LOG_SKIP_RE = re.compile(r"SKIP[@＠](\d+),(\d+)")
RUN_START_KINDS = {"cards", "tickets", "recruit", "recruit_done", "map", "ticket_keep"}
BATTLE_KINDS = {"battle", "formation", "squad_pick", "enemy_intel"}
_KEEP_FLAGS_DEFAULT = ("difficulty_target", "target_ending_fixed")


# ----------------------------------------------------------------------------------------------------------
# options
# ----------------------------------------------------------------------------------------------------------
@dataclass
class PostrunOptions:
    new_run: bool = False                   # hand rogue_main to the opening flow (`--new-run`)
    lifegame: bool = True                   # spend 演化算子 by the priority list
    lifegame_on_missing: str = "stop"       # a wanted node never found: 'stop' (brief) | 'skip' (next one)
    lifegame_skip_names: list[str] = field(default_factory=lambda: list(DEFAULT_SKIP_NAMES))
    lifegame_max_taps_per_page: int = 12
    lifegame_max_pages: int = 4
    lifegame_max_actions: int = 80
    claim_theme_rewards: bool = True
    max_steps: int = 200
    max_blank_waits: int = 4
    max_story_skips: int = 6
    data_log_skip: bool = True              # ark #60 数据回溯: press its SKIP (user 2026-11-14 「Press SKIP」)
    max_data_log_waits: int = 90            # 2 s each → ~3 min of scrolling, then stop and ask
    max_credit_waits: int = 64


def load_options(path: Optional[str] = None, *, cli: Optional[dict] = None) -> PostrunOptions:
    """Defaults < config.json["postrun"] (+ flat 'claim_theme_rewards' / 'lifegame_auto') < CLI."""
    o = PostrunOptions()
    names = {f.name for f in dc_fields(PostrunOptions)}
    src: dict = {}
    p = path or T.CONFIG_PATH
    if p and os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                src = dict(raw.get("postrun") or {})
                if "claim_theme_rewards" in raw:
                    src.setdefault("claim_theme_rewards", raw["claim_theme_rewards"])
                if "lifegame_auto" in raw:
                    src.setdefault("lifegame", raw["lifegame_auto"])
        except (OSError, ValueError):
            src = {}
    for d in (src, cli or {}):
        for k, v in d.items():
            if k in names and v is not None:
                setattr(o, k, v)
    if o.lifegame_on_missing not in ("stop", "skip"):
        o.lifegame_on_missing = "stop"
    o.lifegame_skip_names = [str(x) for x in (o.lifegame_skip_names or [])]
    return o


# ----------------------------------------------------------------------------------------------------------
# small parsers (pure; tested on recorded frames)
# ----------------------------------------------------------------------------------------------------------
_XY_AT = re.compile(r"@(\d{1,4}),(\d{1,4})")
_XY_TAP = re.compile(r"tap (\d{1,4}),(\d{1,4})")


def _xy(a: str, b: str) -> XY:
    return (int(a), int(b))


def xy_of(word: str, line: str) -> Optional[XY]:
    m = re.search(re.escape(word) + r"@(\d{1,4}),(\d{1,4})", line or "")
    return _xy(m.group(1), m.group(2)) if m else None


def _near(a: Optional[XY], b: Optional[XY], r: int = NODE_TOL) -> bool:
    return a is not None and b is not None and abs(a[0] - b[0]) <= r and abs(a[1] - b[1]) <= r


def _line(page: Page, pattern: str) -> Optional[str]:
    rx = re.compile(pattern)
    return next((ln for ln in page.info if rx.search(ln)), None)


@dataclass
class MainInfo:
    points: Optional[int] = None            # 生命游戏=N (演化算子 left)
    balance: Optional[int] = None           # read only (H-02)
    unfinished: bool = False
    continue_xy: Optional[XY] = None
    start_xy: Optional[XY] = None           # 开始探索@ (never 常规行动)
    entries: dict[str, XY] = field(default_factory=dict)
    theme_xy: Optional[XY] = None           # raw OCR '69 源流堆栈@1129,48' (x>1000, y<90)
    difficulty_now: Optional[int] = None    # raw OCR digit left of 保密等级 (often missing)


def parse_main(page: Page) -> MainInfo:
    mi = MainInfo()
    for ln in page.info:
        if ln.startswith("主题="):
            if (m := re.search(r"生命游戏=(\d+)", ln)):
                mi.points = int(m.group(1))
            if (m := re.search(r"前瞻性投资系统余额=(\d+)", ln)):
                mi.balance = int(m.group(1))
            mi.unfinished = "有未完成的探索" in ln
            mi.continue_xy = xy_of("继续探索", ln)
            if "没有进行中的探索" in ln:
                mi.start_xy = xy_of("开始探索", ln)
        elif ln.startswith("入口: "):
            for m in re.finditer(r"(\S+?)@(\d{1,4}),(\d{1,4})", ln[len("入口: "):]):
                mi.entries[m.group(1)] = _xy(m.group(2), m.group(3))
    for t in page.texts:
        if "源流堆栈" in t.t and t.x > 1000 and t.y < 90:
            mi.theme_xy = (t.x, t.y)
            break
    ent = mi.entries.get("保密等级")
    if ent is not None:
        for t in page.texts:
            if re.fullmatch(r"\d{1,2}", t.t) and 1020 <= t.x < ent[0] and abs(t.y - ent[1]) <= 20:
                mi.difficulty_now = int(t.t)
                break
    return mi


@dataclass
class ThemeInfo:
    lv: Optional[int] = None
    xp: str = ""
    claimable: Optional[int] = None
    claim_xy: Optional[XY] = None


_THEME_OCR_MARKS = ("如何提升等级", "距离解码进展")


def is_theme_ocr(page: Page) -> bool:
    """源流堆栈 page recognised from raw OCR (arkd builds without the 肉鸽主题等级奖励页 info line, live 11-10)."""
    words = [t.t for t in page.texts]
    return all(any(m in w for w in words) for m in _THEME_OCR_MARKS)


def parse_theme(page: Page) -> Optional[ThemeInfo]:
    ln = _line(page, r"^肉鸽主题等级奖励页")
    if ln is None:
        if not is_theme_ocr(page):
            return None
        ti = ThemeInfo()
        claim = next((t for t in page.texts if "一键领取" in t.t), None)
        if claim is not None:
            ti.claimable, ti.claim_xy = 1, (claim.x, claim.y)
        else:
            ti.claimable = 0
        lv = next((t for t in page.texts if re.fullmatch(r"\d{1,3}", t.t) and t.y < 60 and 850 < t.x < 950), None)
        if lv is not None:
            ti.lv = int(lv.t)
        return ti
    ti = ThemeInfo()
    if (m := re.search(r"LV(\d+)", ln)):
        ti.lv = int(m.group(1))
    if (m := re.search(r"经验(\S+)", ln)):
        ti.xp = m.group(1)
    if (m := re.search(r"可领取(\d+)档", ln)):
        ti.claimable = int(m.group(1))
    ti.claim_xy = xy_of("一键领取", ln)
    return ti


@dataclass
class LgPanel:
    name: Optional[str] = None
    effect: str = ""
    state: str = "none"                     # buy | locked | done | none
    cost: Optional[int] = None
    upgrade_xy: Optional[XY] = None
    insufficient: bool = False


@dataclass
class LgPage:
    points: Optional[int] = None
    collected: str = ""
    panel: Optional[LgPanel] = None
    nodes: list[tuple[XY, str]] = field(default_factory=list)   # (xy, ark group), sorted by x, y
    prev_xy: XY = LG_PREV
    next_xy: XY = LG_NEXT
    close_xy: XY = PANEL_CLOSE

    def coords(self) -> list[XY]:
        return [xy for xy, _ in self.nodes]


def lg_blank(lp: "LgPage") -> XY:
    """An empty spot of the tree to close the node panel (live 11-10: tapping the arkd hint 640,690 does NOT
    close it, tapping empty tree area does).  Deterministic: the grid point farthest from every node."""
    nodes = lp.coords()
    best, best_d = None, -1.0
    for x in range(330, 991, 30):
        for y in range(160, 521, 30):
            d = min((((x - a) ** 2 + (y - b) ** 2) ** 0.5 for a, b in nodes), default=999.0)
            if d > best_d:
                best, best_d = (x, y), d
    if best is None or best_d < 70:
        return lp.close_xy
    return best


_NODE_GROUP = re.compile(r"(已点亮|前置已亮,可买|前置未亮): ((?:\d{1,4},\d{1,4}\s*)+)")


def parse_lifegame(page: Page) -> LgPage:
    """ark info_rogue_lifegame lines: header (演化算子), optional 已选节点 panel, 本页节点 groups, page hint."""
    lp = LgPage()
    for ln in page.info:
        if (m := re.match(r"^生命游戏\(局外科技树\) 演化算子=(\d+|\?)(?: 已采集=(\S+))?", ln)):
            lp.points = int(m.group(1)) if m.group(1).isdigit() else None
            lp.collected = m.group(2) or ""
        elif ln.startswith("已选节点: "):
            segs = [s.strip() for s in ln[len("已选节点: "):].split(" | ")]
            name, _, eff = segs[0].partition(" — ")
            name = name.strip()
            pn = LgPanel(name=None if name in ("", "?") else name, effect=eff.strip())
            for s in segs[1:]:
                if s.startswith("可升级"):
                    pn.state = "buy"
                    pn.upgrade_xy = xy_of("确认升级", s)
                    if (m2 := re.search(r"花费(\d+)演化算子", s)):
                        pn.cost = int(m2.group(1))
                    pn.insufficient = "算子不足" in s
                elif s.startswith("未解锁"):
                    pn.state = "locked"
                elif re.match(r"^(已升级|已激活|已点亮|已拥有)", s):
                    pn.state = "done"
                elif s.startswith("关面板") and (m2 := _XY_TAP.search(s)):
                    lp.close_xy = _xy(m2.group(1), m2.group(2))
            lp.panel = pn
        elif ln.startswith("本页节点"):
            for m in _NODE_GROUP.finditer(ln):
                for tok in m.group(2).split():
                    a, b = tok.split(",")
                    lp.nodes.append(((int(a), int(b)), m.group(1)))
        elif ln.startswith("节点是无字图标"):
            if (m := re.search(r"‹ tap (\d+),(\d+)", ln)):
                lp.prev_xy = _xy(m.group(1), m.group(2))
            if (m := re.search(r"› tap (\d+),(\d+)", ln)):
                lp.next_xy = _xy(m.group(1), m.group(2))
    lp.nodes.sort(key=lambda n: (n[0][0], n[0][1]))
    return lp


def parse_data_log_skip(page: Page) -> Optional[XY]:
    """ark #60: the SKIP point of the 数据回溯 page, from its 「数据回溯·事件记录… | 跳过: SKIP@x,y」 line."""
    m = _DATA_LOG_SKIP_RE.search(_line(page, _DATA_LOG_RE) or "")
    return _xy(m.group(1), m.group(2)) if m else None


def parse_story_skip(page: Page) -> Optional[XY]:
    ln = _line(page, r"^剧情动画")
    return xy_of("跳过", ln) if ln else None


# ark #8 (2026-11-11 20:10): the pages after an ending, each with its one button read from THIS observation
_END_PAGES = (
    (r"^跳过剧情确认框: 确认✓[@＠](\d+),(\d+)", "确认跳过剧情 ✓"),
    (r"^结局片尾\(实践者名单\): SKIP[@＠](\d+),(\d+)", "片尾 SKIP"),
    (r"^片尾结束页: 继续✓[@＠](\d+),(\d+)", "片尾结束 ✓"),
    (r"^获得物资:.*?✓[@＠](\d+),(\d+)", "获得物资 ✓"),
)


def parse_end_page(page: Page) -> Optional[tuple]:
    """(label, xy) for 跳过剧情确认框 / 结局片尾 / 片尾结束页 / 获得物资, else None."""
    for pat, label in _END_PAGES:
        for ln in (page.info or []):
            if (m := re.match(pat, ln)):
                return label, (int(m.group(1)), int(m.group(2)))
    return None


def is_harvest(page: Page) -> bool:
    """收获培育成果 (new ark line, the old arkd's HUD title, or the opening's TRIVIAL re-classification)."""
    return bool(_line(page, r"^收获培育成果") or _line(page, r"^步骤/位置=收获培育成果"))


# ----------------------------------------------------------------------------------------------------------
# page classification for this module
# ----------------------------------------------------------------------------------------------------------
def post_kind(page: Page) -> str:
    """story | summary | unlocks | commission | rogue_main | theme | lifegame | difficulty | harvest | popup |
    blank | unknown | battle | run_start | in_run"""
    k = page.kind.value
    pl = page.payload
    if k in BATTLE_KINDS:
        return "battle"
    if DATA_LOG_ON and _line(page, _DATA_LOG_RE):
        return "data_log"
    if parse_end_page(page) is not None:
        return "end_page"
    if _line(page, r"^剧情动画"):
        return "story"
    if k == "theme_reward" or _line(page, r"^肉鸽主题等级奖励页") or is_theme_ocr(page):
        return "theme"
    if _line(page, r"^本次探索新解锁收藏品"):
        return "unlocks"
    if is_harvest(page):
        return "harvest"
    if k == "trivial" and getattr(pl, "kind", None) == TrivialKind.RUN_SUMMARY:
        return "summary"
    if _line(page, r"^(本次探索结算页|肉鸽结算|特勤经验转化)"):
        return "summary"
    if k == "commission" or _line(page, r"^本月委托"):
        return "commission"
    if k == "rogue_main" or page.scene == "rogue_main":
        return "rogue_main"
    if k == "lifegame" or page.scene == "rogue_lifegame":
        return "lifegame"
    if k == "difficulty" or page.scene == "rogue_difficulty":
        return "difficulty"
    if k == "popup":
        return "popup"
    if k == "unknown":
        if not [ln for ln in page.info if ln.strip()] and len(page.texts) <= 2:
            return "blank"
        return "unknown"
    if k in RUN_START_KINDS:
        return "run_start"
    return "in_run"


def is_postrun_page(page: Optional[Page], st: Optional[RunState] = None) -> bool:
    """True when the post-run flow should take this page (`run --forever` after the in-run loop stops).
    rogue_main only counts after a finished run (st.ended): a STOP of the opening flow stays a STOP."""
    if page is None:
        return False
    pk = post_kind(page)
    if pk in POSTRUN_ENTRY:
        return True
    if pk == "rogue_main":
        return (not parse_main(page).unfinished) and (st is None or bool(st.ended))
    return False


# ----------------------------------------------------------------------------------------------------------
# session memory (one drive() call; nothing here is persisted)
# ----------------------------------------------------------------------------------------------------------
@dataclass
class LgNode:
    page: int
    xy: XY
    name: Optional[str] = None
    state: str = "unknown"                  # buy | locked | done | unknown
    cost: Optional[int] = None
    effect: str = ""
    stale: bool = False                     # must be re-read (after a buy: levels / newly unlocked nodes)
    tries: int = 0                          # identification taps that gave no name


@dataclass
class LgMemo:
    page: int = 0                           # relative to the leftmost page
    rewinding: bool = True
    rewind_moves: int = 0
    page_nodes: dict[int, list[XY]] = field(default_factory=dict)
    page_taps: dict[int, int] = field(default_factory=dict)
    max_page: Optional[int] = None
    nodes: list[LgNode] = field(default_factory=list)
    last: Optional[dict] = None             # the last lifegame action: {'op': 'select'|'buy'|'page'|'close', …}
    selected: Optional[int] = None          # index into nodes of the node whose panel is open
    bought: list[str] = field(default_factory=list)
    actions: int = 0
    finished: Optional[str] = None

    def node_at(self, page: int, xy: XY) -> Optional[int]:
        for i, n in enumerate(self.nodes):
            if n.page == page and _near(n.xy, xy):
                return i
        return None


@dataclass
class Session:
    pending: Optional[str] = None           # theme_open | theme_claim | lifegame_open | back_main | story_skip
    open_waits: int = 0
    unknown_waits: int = 0
    blank_waits: int = 0
    theme_done: bool = False
    lifegame_done: bool = False
    story_skips: int = 0
    data_log_waits: int = 0
    review_written: bool = False
    lg: LgMemo = field(default_factory=LgMemo)
    notes: list[str] = field(default_factory=list)
    last_sig: Optional[str] = None
    last_label: Optional[str] = None
    repeats: int = 0
    acted: int = 0
    reset_run: Optional[str] = None         # run_id of the fresh RunState made for the next run
    credits_expected: bool = False
    credit_waits: int = 0

    def note(self, s: str) -> None:
        if s and s not in self.notes:
            self.notes.append(s)


def post_signature(page: Page) -> str:
    """Finer than parse.page_signature (whose LIFEGAME signature is only the header line)."""
    return page.kind.value + "|" + page.scene + "|" + "\n".join(page.info)[:600] + f"|t{len(page.texts)}"


# ----------------------------------------------------------------------------------------------------------
# priority list
# ----------------------------------------------------------------------------------------------------------
def _pd_get(pd: Any, dotted: str, default: Any = None) -> Any:
    if pd is None:
        return default
    try:
        if isinstance(pd, dict):
            cur: Any = pd
            for k in dotted.split("."):
                if not isinstance(cur, dict) or k not in cur:
                    return default
                cur = cur[k]
            return cur
        v = pd.get(dotted, None)
        return default if v is None else v
    except Exception:
        return default


def lifegame_priority(pd: Any, target_ending: Optional[str]) -> list[dict]:
    """policy_data.lifegame.priority (W4 data) or the built-in copy of 手册02§7.1, with promote_if applied.
    Each entry: {name, cost, repeat}.  '颊囊 #1' / '颊囊 #2' collapse into one entry with repeat 2."""
    raw = _pd_get(pd, "lifegame.priority", None)
    prio: list[dict] = []
    for e in (raw if isinstance(raw, list) and raw else DEFAULT_LIFEGAME_PRIORITY):
        if isinstance(e, str):
            e = {"name": e}
        if not isinstance(e, dict) or not e.get("name"):
            continue
        name = re.sub(r"\s*(#\d+|×\d+|x\d+)\s*$", "", str(e["name"])).strip()
        rep = e.get("repeat")
        rep = int(rep) if isinstance(rep, int) and not isinstance(rep, bool) and rep > 0 else 1
        if prio and prio[-1]["name"] == name:
            prio[-1]["repeat"] += rep
            continue
        prio.append({"name": name, "cost": e.get("cost"), "repeat": rep})
    prio = _apply_priority_extra(prio, _pd_get(pd, "lifegame.priority_extra", None))
    promote = _pd_get(pd, "lifegame.promote_if", None)
    rules: list[dict] = []
    if isinstance(promote, list) and promote:
        for r in promote:
            if not isinstance(r, dict):
                continue
            ends = r.get("if_endings")
            if ends is None and isinstance(r.get("if"), str):
                ends = re.findall(r"'(IV|III|II|I)'", r["if"])
            rules.append({"if_endings": list(ends or []), "names": list(r.get("names") or []), "after": r.get("after")})
    else:
        rules = DEFAULT_PROMOTE_IF
    for r in rules:
        if target_ending not in r["if_endings"]:
            continue
        moved = [e for e in prio if e["name"] in r["names"]]
        rest = [e for e in prio if e["name"] not in r["names"]]
        idx = next((i for i, e in enumerate(rest) if e["name"] == r.get("after")), None)
        if moved and idx is not None:
            prio = rest[:idx + 1] + moved + rest[idx + 1:]
    return prio


def _apply_priority_extra(prio: list[dict], extra: Any) -> list[dict]:
    """lifegame.priority_extra (overlay data, BWiki 生命游戏全节点): nodes the user-owned list does not name.
    - a name already in the list only raises that entry's repeat (never moves it);
    - a new name goes right after its 'after' anchor, or at the end; never before LIFEGAME_USER_FIRST (鳍 first is
      the user's rule), so an anchor in front of 鳍 / a missing 鳍 sends the node to the end;
    - 'optional': a node ark cannot find or that is still locked is skipped instead of stopping / saving points.
    The relative order of the user's entries never changes."""
    if not isinstance(extra, list) or not extra:
        return prio
    out = [dict(e) for e in prio]
    for x in extra:
        if isinstance(x, str):
            x = {"name": x}
        if not isinstance(x, dict) or not x.get("name"):
            continue
        name = re.sub(r"\s*(#\d+|×\d+|x\d+)\s*$", "", str(x["name"])).strip()
        rep = x.get("repeat")
        rep = int(rep) if isinstance(rep, int) and not isinstance(rep, bool) and rep > 0 else 1
        cur = next((e for e in out if e["name"] == name), None)
        if cur is not None:
            cur["repeat"] = max(int(cur.get("repeat") or 1), rep)
            continue
        ent = {"name": name, "cost": x.get("cost"), "repeat": rep, "optional": bool(x.get("optional", True)),
               "extra": True}
        first = next((i for i, e in enumerate(out) if e["name"] == LIFEGAME_USER_FIRST), None)
        anchor = next((i for i, e in enumerate(out) if e["name"] == x.get("after")), None)
        if anchor is None or first is None or anchor < first:
            out.append(ent)
            continue
        while anchor + 1 < len(out) and out[anchor + 1].get("extra") and out[anchor + 1].get("_after") == x.get("after"):
            anchor += 1                       # several extras after the same anchor keep their own order
        ent["_after"] = x.get("after")
        out.insert(anchor + 1, ent)
    return out


# ----------------------------------------------------------------------------------------------------------
# review draft: per-operator table (blackflow_decisions §3.1「每局记录每个干员的实际表现…用数据修正抓位」)
# ----------------------------------------------------------------------------------------------------------
def _floor_at_step(st: RunState, step: Optional[int]) -> Optional[int]:
    if not step:
        return None
    best: Optional[tuple[int, int]] = None
    for fm in (st.floors or {}).values():
        es = int(getattr(fm, "entered_step", 0) or 0)
        if es <= step and (best is None or es >= best[0]):
            best = (es, fm.floor)
    return best[1] if best else None


def _op_base(name: str) -> str:
    return re.sub(r"\([^)]*\)|（[^）]*）|Lv\d+$", "", str(name or "")).strip()


def operator_performance_lines(st: RunState) -> list[str]:
    """Markdown table: 干员 | 来源 | 招募层 | 精二 | 精二层 | 出场 | 阵亡 | 备注.  招募层 = the floor entered last before
    joined_step; 精二层 = the floor of a later 确认招募 of the same operator (in-run promotion), else its 招募层 when it
    joined already promoted (直升).  出场 / 阵亡 come from battle records' 'deployed' / 'lost' lists when the
    battle hand-over recorded what the user reported; otherwise the column is left for the user to fill."""
    L = ["## 干员表现（用来修正抓位：招到没有、第几层进阶、是不是主力、谁阵亡）", ""]
    if not st.squad:
        return L + ["- (没有记录)", ""]
    has_dep = any(isinstance(b, dict) and isinstance(b.get("deployed"), list) for b in (st.battles or []))
    has_lost = any(isinstance(b, dict) and isinstance(b.get("lost"), list) for b in (st.battles or []))
    L.append("| 干员 | 来源 | 招募层 | 精二 | 精二层 | 出场场数 | 阵亡 | 备注 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for o in st.squad:
        nm = _op_base(o.name)
        f_join = _floor_at_step(st, o.joined_step)
        if o.source == "initial" and f_join is None:
            f_join = 1
        f_e2: Optional[int] = None
        if o.promoted:
            later = [d for d in (st.decisions or []) if d.step > (o.joined_step or 0) and "确认招募" in (d.label or "")
                     and nm and nm in d.label and d.outcome in ("ok", "dry", "")]
            f_e2 = _floor_at_step(st, later[0].step) if later else f_join
        dep = sum(1 for b in st.battles if isinstance(b, dict) and any(_op_base(x) == nm for x in (b.get("deployed") or [])))
        lost = [b.get("floor") for b in st.battles if isinstance(b, dict) and any(_op_base(x) == nm for x in (b.get("lost") or []))]
        tags = [t for t, on in (("临时", o.temp), ("雇佣", o.hired), ("外出", o.away)) if on]
        L.append(f"| {nm} | {o.source or '?'} | {f_join if f_join is not None else '?'} | "
                 f"{'是' if o.promoted else ('否' if o.promoted is False else '?')} | "
                 f"{f_e2 if f_e2 is not None else ('-' if not o.promoted else '?')} | "
                 f"{dep if has_dep else '(用户填)'} | "
                 f"{('第' + '、'.join(str(x) for x in lost) + '层') if lost else ('-' if has_lost else '(用户填)')} | "
                 f"{','.join(tags)} |")
    L.append("")
    L.append("- 主力 = 出场最多 / 用户标注；本表由 postrun 在结算页生成（blackflow_decisions §3.1）")
    L.append("")
    return L


def append_operator_table(path: str, st: RunState) -> None:
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n" + "\n".join(operator_performance_lines(st)))


# ----------------------------------------------------------------------------------------------------------
# decision helpers
# ----------------------------------------------------------------------------------------------------------
def _act(kind: ActKind, sub: str, label: str, script: str, *, target: str = "", xy: Optional[XY] = None,
         reason: str = "", cites: Optional[list[str]] = None, cost: Optional[dict] = None, **meta: Any) -> Decision:
    a = Action(kind=kind, label=label, target=target or label, xy=xy, script=script, cost=dict(cost or {}),
               meta={"postrun": sub, **meta})
    return Decision(kind=DecisionKind.ACT, action=a, reason=reason or label, cites=cites or ["postrun"],
                    policy="postrun")


def _tap(kind: ActKind, sub: str, label: str, xy: XY, settle: int = 3, **kw: Any) -> Decision:
    return _act(kind, sub, label, f"tap {xy[0]},{xy[1]}; ready {settle}", xy=xy, **kw)


def _wait(n: int, reason: str) -> Decision:
    d = E.wait_decision(n, reason, ["postrun", "H-07"])
    d.action.meta = {"postrun": "wait"}
    d.policy = "postrun"
    return d


def _stop(q: str, cites: Optional[list[str]] = None) -> Decision:
    d = E.stop(q, cites=cites or ["postrun", "H-07"])
    d.policy = "postrun"
    return d


def _done(msg: str) -> Decision:
    return Decision(kind=DecisionKind.DONE, reason=msg, cites=["postrun"], policy="postrun")


def _back(label: str, reason: str) -> Decision:
    return _act(ActKind.CLOSE, "back", label, "back; ready 5", target="back", reason=reason)


# ----------------------------------------------------------------------------------------------------------
# deciders: (page, post kind, session, ctx) -> (Decision, status)
#   status: None (keep going) | 'not_postrun' (the engine's page) | 'opening' (hand rogue_main to the opening flow)
#           | 'done' (nothing left; no new run wanted)
# ----------------------------------------------------------------------------------------------------------
@dataclass
class PostCtx:
    opts: PostrunOptions
    pd: Any = None
    ending: str = "I"
    new_run: bool = False
    step: int = 0
    dry_run: bool = False


def _rolling_credits(page: Page, sess: Session) -> bool:
    """Only extend the read-only wait after the ending's title appears below the doctor's name."""
    if not sess.credits_expected or page.scene != "unknown" or page.widgets or page.info or page.actions:
        return False
    lines = sorted(page.texts, key=lambda t: t.y)
    if any(re.search(r"[一-鿿]", t.t) for t in lines):
        return False
    if sess.credit_waits:
        # Between verses there can be blank frames and isolated OCR noise.
        return all(len(t.t) <= 2 or (abs(t.x - 640) <= 180 and re.search("[a-zA-Z]{2}", t.t))
                   for t in lines)
    centered = [t for t in lines if abs(t.x - 640) <= 50 and 400 <= t.y <= 560]
    if len(centered) < 3:
        return False
    doctor, title, subtitle = centered[:3]
    return bool(re.match(r"Dr[.．]", doctor.t, re.I)
                and re.match(r"The\s+Bl[ao]ck\b", title.t, re.I)
                and re.search("[a-zA-Z]{3}", subtitle.t)
                and 20 <= title.y - doctor.y <= 65 and 20 <= subtitle.y - title.y <= 65)


def decide_post(page: Page, pk: str, sess: Session, pc: PostCtx) -> tuple[Decision, Optional[str]]:
    opts = pc.opts
    if pk not in ("unknown", "blank"):
        sess.unknown_waits = 0
    if pk != "blank":
        sess.blank_waits = 0
    if pk != "data_log":
        sess.data_log_waits = 0
    if pk in ("blank", "unknown") and _rolling_credits(page, sess):
        if sess.credit_waits >= opts.max_credit_waits:
            return _stop(f"片尾已等待 {sess.credit_waits} 次，仍未看到继续按钮，请看一下画面"), None
        sess.credit_waits += 1
        return _wait(3, "片尾字幕还在滚动，等继续按钮出现"), None
    if pk not in ("blank", "unknown") or sess.credit_waits:
        sess.credits_expected = False
        sess.credit_waits = 0
    if pk == "data_log":
        if opts.data_log_skip:
            sxy = parse_data_log_skip(page)
            if sxy is None:
                return _stop("数据回溯页：设置了自动跳过，但没读到 SKIP 的位置"), None
            return _tap(ActKind.CONTINUE, "data_log_skip", "跳过数据回溯", sxy, 4,
                        target="SKIP", reason="数据回溯（整局日志）：按设置 postrun.data_log_skip 点 SKIP",
                        cites=["postrun", "ark #60"]), None
        if sess.data_log_waits >= opts.max_data_log_waits:
            return _stop(f"数据回溯页滚了 {sess.data_log_waits} 次还没结束，请看一下（我没点 SKIP）"), None
        sess.data_log_waits += 1
        sess.note("数据回溯整局日志已录帧：复盘时用 runlog_stitch.py 拼成整局日志 (ark #60)")
        return _wait(2, "数据回溯（游戏自己的整局日志）在滚动：不点 SKIP，让录像器存帧 (ark #60)"), None
    if pk == "battle":
        return _done(f"{page.kind.value} 页面：战斗是你的，postrun 不碰 (H-04)"), "not_postrun"
    if pk in ("run_start", "in_run", "harvest"):
        return _done(f"{page.kind.value} 不是局外页面 (交给 engine)"), "not_postrun"
    if pk == "difficulty":
        if pc.new_run:
            return _done("难度页属于开局流程 (交给 engine / policy_opening)"), "not_postrun"
        if "back" in page.widgets:
            return _back("返回主页", "难度页只在开新局 (--new-run) 时处理"), None
        return _stop("难度页：没有 --new-run，也没有返回按钮"), None
    if pk == "end_page":
        label, xy = parse_end_page(page)
        return _tap(ActKind.CONTINUE, "end_page", label, xy, 6, target=label,
                    reason="结局后的页面（ark #8）：点它给的唯一按钮", cites=["postrun", "ark #8"]), None
    if pk == "story":
        xy = parse_story_skip(page)
        if xy is None:
            return _stop("剧情动画页没有读到「跳过」的位置"), None
        if sess.story_skips >= opts.max_story_skips:
            return _stop(f"已经跳过 {sess.story_skips} 次剧情还在剧情页，请看一下画面"), None
        return _tap(ActKind.CONTINUE, "story_skip", "跳过剧情动画", xy, 5, target="跳过",
                    reason="结局/过场动画：点右上「跳过」(之后若弹确认框就点确认)", cites=["postrun", "ark 剧情动画"]), None
    if pk == "popup":
        return decide_popup(page, sess, pc), None
    if pk == "summary":
        a = next((x for x in page.actions if x.kind == ActKind.CONTINUE), None)
        xy = (tuple(a.xy) if a is not None and a.xy else None) or BLANK_CONTINUE
        if xy != BLANK_CONTINUE:
            return _stop(f"结算页的继续位置不是 640,600 ({xy})，请看一下画面"), None
        return _tap(ActKind.CONTINUE, "continue", "继续(结算页)", xy, 8, target="结算继续",
                    reason="本局结算页：点空白继续 (复盘草稿已写, H-13)", cites=["postrun", "T.TRIVIAL_RULES", "H-13"]), None
    if pk == "unlocks":
        ln = _line(page, r"^本次探索新解锁收藏品") or ""
        m = _XY_TAP.search(ln)
        xy = _xy(m.group(1), m.group(2)) if m else BLANK_CONTINUE
        if xy != BLANK_CONTINUE:
            return _stop(f"新解锁收藏品页的继续位置不是 640,600 ({xy})"), None
        return _tap(ActKind.CONTINUE, "continue", "继续(新解锁收藏品)", xy, 8, target="新解锁继续",
                    reason="本次探索新解锁收藏品：点空白继续"), None
    if pk == "commission":
        return _tap(ActKind.CLOSE, "commission_close", "关闭本月委托", PANEL_CLOSE, 5, target="关闭",
                    reason="本月委托卡片：点下方空白关闭"), None
    if pk == "blank":
        if sess.blank_waits >= opts.max_blank_waits:
            return _stop(f"画面一直是空白/过场 (等了 {sess.blank_waits} 次)，请看一下"), None
        sess.blank_waits += 1
        return _wait(3, "空白/过场画面：等一下"), None
    if pk == "unknown":
        if sess.unknown_waits >= 1:
            extra = ""
            if sess.pending == "theme_claim":
                extra = "（刚点了「一键领取」，奖励弹窗没认出来：请手动关掉弹窗后再运行 postrun）"
            rows = [f"{t.t}@{t.x},{t.y}" for t in page.texts[:10]]
            return _stop(f"局外流程遇到不认识的页面，停下来问 (H-07){extra}。scene={page.scene} "
                         f"info={page.info[:3]} OCR={rows}"), None
        sess.unknown_waits += 1
        return _wait(3, f"不认识的页面 ({page.scene})：等一下再看一次"), None
    if pk == "rogue_main":
        return decide_main(page, sess, pc)
    if pk in ("theme", "lifegame") and sess.pending == "back_main":
        if sess.open_waits < 1:                       # pressed back and still here
            sess.open_waits += 1
            return _wait(3, f"点了「返回」还在 {pk} 页：等一下"), None
        return _stop(f"点了「返回」但一直停在 {pk} 页，请看一下画面"), None
    if pk == "theme":
        sess.open_waits = 0
        return decide_theme(page, sess, pc), None
    if pk == "lifegame":
        sess.open_waits = 0
        return decide_lifegame(page, sess, pc), None
    return _stop(f"postrun 没有处理 {pk} 的规则"), None


def decide_popup(page: Page, sess: Session, pc: PostCtx) -> Decision:
    pl = page.payload
    kind = getattr(pl, "kind", None)
    text = re.sub(r"\s+", "", getattr(pl, "text", "") or "")
    if kind == PopupKind.GIVE_UP:
        a = next((x for x in page.actions if x.kind == ActKind.CANCEL and x.xy), None)
        if a is None:
            return _stop("放弃本次探索的确认弹窗，找不到取消 (R-F-69)", ["R-F-69", "H-07"])
        # the label must not contain a DENY_WORDS word ("放弃"): vet_post checks labels too, and the old label
        # 「取消(放弃探索弹窗)」 blocked this very cancel (safety review v0.2: fixtures/popup_giveup_1 → blocked)
        d = _tap(ActKind.CANCEL, "cancel_giveup", "取消(结束探索的确认弹窗)", tuple(a.xy), 3, target="取消",
                 reason="放弃本次探索弹窗：永远取消，然后停下来问 (R-F-69)", cites=["R-F-69"])
        d.memo = {"flags._stop_next": "出现了「放弃本次探索」弹窗 (已取消)。请看一下画面。"}
        return d
    if sess.pending == "story_skip" and kind == PopupKind.OTHER_CONFIRM and "跳过" in text \
            and not DENY_WORDS.search(text):
        ok = getattr(pl, "ok_xy", None)
        if ok is None:
            return _stop(f"跳过剧情的确认框没有确认按钮: {text[:60]}")
        return _tap(ActKind.CONFIRM, "story_confirm", "确认跳过剧情", tuple(ok), 5, target="确认",
                    reason="刚点了剧情「跳过」，确认框里点确认", cites=["postrun", "ark 剧情动画"])
    return _stop(f"局外流程遇到没预期的弹窗 (pending={sess.pending}): {text[:80]}", ["DESIGN §6", "H-07"])


def decide_main(page: Page, sess: Session, pc: PostCtx) -> tuple[Decision, Optional[str]]:
    opts = pc.opts
    mi = parse_main(page)
    if mi.unfinished:
        return _done("有未完成的探索：交回给 engine (继续探索)"), "not_postrun"
    if sess.pending in ("theme_open", "lifegame_open"):
        what = "源流堆栈(主题等级奖励)" if sess.pending == "theme_open" else "生命游戏"
        if sess.open_waits < 1:
            sess.open_waits += 1
            return _wait(3, f"点了「{what}」但还在主页：等一下"), None
        return _stop(f"点了「{what}」但一直停在主页 (没进到下一页)，请看一下画面"), None
    if sess.pending in ("back_main", "theme_claim"):
        sess.pending = None
    sess.open_waits = 0
    # 1 theme rewards (free)
    if opts.claim_theme_rewards and not sess.theme_done:
        if mi.theme_xy is None:
            sess.theme_done = True
            sess.note("主页没读到「源流堆栈」入口，跳过主题等级奖励")
        else:
            return _tap(ActKind.OTHER, "open_theme", "打开源流堆栈(主题等级奖励)", mi.theme_xy, 5, target="源流堆栈",
                        reason="局外：先看主题等级奖励有没有可领取的 (只领奖励，不花任何东西)",
                        cites=["postrun", "brief §5"]), None
    # 2 life game (spends 演化算子 only)
    if opts.lifegame and not sess.lifegame_done:
        prio = lifegame_priority(pc.pd, pc.ending)
        want = [e for e in prio if e["name"] not in opts.lifegame_skip_names]
        # free (cost 0) priority_extra nodes never open the page on their own: they wait behind 鳍 anyway
        costs = [int(e["cost"]) for e in want if isinstance(e.get("cost"), int) and not isinstance(e["cost"], bool)
                 and int(e["cost"]) > 0]
        min_cost = min(costs or [1])
        xy = mi.entries.get("生命游戏")
        if mi.points is None:
            sess.lifegame_done = True
            sess.note("主页没读到生命游戏(演化算子)数字，跳过生命游戏")
        elif mi.points < min_cost:
            sess.lifegame_done = True
            sess.note(f"演化算子 {mi.points} < 最便宜的想点节点 {min_cost}，存着")
        elif xy is None:
            sess.lifegame_done = True
            sess.note("主页没读到「生命游戏」入口")
        else:
            return _tap(ActKind.OTHER, "open_lifegame", f"打开生命游戏 (演化算子={mi.points})", xy, 5, target="生命游戏",
                        reason=f"局外：按手册顺序点生命游戏 ({LIFEGAME_CITE})", cites=["postrun", LIFEGAME_CITE]), None
    # 3 the next run: the engine's opening flow (保密等级 → 开始探索 …)
    if pc.new_run:
        msg = "局外流程完成，交给开局流程 (保密等级 → 开始探索)" + (("：" + "；".join(sess.notes)) if sess.notes else "")
        return _done(msg), "opening"
    msg = "局外流程完成" + (("：" + "；".join(sess.notes)) if sess.notes else "") + "。要开下一局请加 --new-run。"
    return _done(msg), "done"


def decide_theme(page: Page, sess: Session, pc: PostCtx) -> Decision:
    ti = parse_theme(page) or ThemeInfo()
    if "back" not in page.widgets:
        return _stop("主题等级奖励页没有返回按钮 (back)")
    if sess.pending == "theme_claim":
        if ti.claimable:
            return _stop(f"点了「一键领取」后还显示可领取{ti.claimable}档，请看一下画面")
        sess.theme_done = True
        sess.note("主题等级奖励已领取")
        return _back("返回主页(奖励已领)", "主题等级奖励已领取，返回")
    if sess.pending != "theme_open" and not pc.opts.claim_theme_rewards:
        sess.theme_done = True
        return _back("返回主页", "不领主题等级奖励 (配置关闭)")
    if ti.claimable and ti.claimable > 0 and pc.opts.claim_theme_rewards:
        if ti.claim_xy is None:
            return _stop(f"可领取{ti.claimable}档，但没读到「一键领取」的位置")
        return _tap(ActKind.OTHER, "theme_claim", f"一键领取 (可领取{ti.claimable}档)", ti.claim_xy, 5, target="一键领取",
                    reason="主题等级奖励：只点「一键领取」(免费奖励)", cites=["postrun", "brief §5"])
    sess.theme_done = True
    sess.note(f"主题等级 LV{ti.lv or '?'} 没有可领取的奖励" if ti.claimable == 0 else "主题等级奖励页没读到可领取数")
    return _back("返回主页", "没有可领取的主题等级奖励")


# ---------------------------------------------------------------------------------------------- life game
def layout_shift(known: list[XY], now: list[XY], tol: int = 18) -> Optional[XY]:
    """The (dx, dy) that maps a remembered panel-closed layout onto the current one, or None.
    Live 11-10: selecting a node pans the tree (both axes), so the same page comes back shifted."""
    if not known or not now:
        return None
    best, best_hit = None, 0
    for a in known:
        for b in now:
            dx, dy = b[0] - a[0], b[1] - a[1]
            hit = sum(1 for p in known if any(abs(p[0] + dx - q[0]) <= tol and abs(p[1] + dy - q[1]) <= tol for q in now))
            if hit > best_hit:
                best, best_hit = (dx, dy), hit
    need = max(3, int(0.6 * min(len(known), len(now)) + 0.999))
    return best if best_hit >= need else None


def lg_realign(lg: "LgMemo", page: int, now: list[XY]) -> bool:
    """Shift every remembered node of `page` onto the current (panel-closed) layout.  False = no consistent shift."""
    known = lg.page_nodes.get(page)
    if known is None or _same_layout(now, known):
        return True
    sh = layout_shift(known, now)
    if sh is None:
        return False
    dx, dy = sh
    lg.page_nodes[page] = [(x + dx, y + dy) for x, y in known]
    for n in lg.nodes:
        if n.page == page:
            n.xy = (n.xy[0] + dx, n.xy[1] + dy)
    return True


def _same_layout(a: list[XY], b: list[XY]) -> bool:
    if not a and not b:
        return True
    if not a or not b:
        return False
    hit = sum(1 for p in a if any(_near(p, q, 25) for q in b))
    return hit >= 0.6 * max(len(a), len(b))


def lg_absorb(lp: LgPage, lg: LgMemo, pc: PostCtx) -> Optional[Decision]:
    """Fold the result of the last lifegame action into the memo.  Returns a STOP on a verify failure."""
    last, lg.last = lg.last, None
    coords = lp.coords()
    if last is None:
        return None
    op = last["op"]
    if op == "page":
        moved = not _same_layout(coords, last["before"])
        if lg.rewinding:
            if not moved or lg.rewind_moves >= pc.opts.lifegame_max_pages:
                lg.rewinding, lg.page = False, 0
            return None
        if not moved:
            if last["dir"] > 0:
                lg.max_page = lg.page                   # › did nothing: this is the last page
            return None
        lg.page += last["dir"]
        lg.selected = None
        if lp.panel is None and not lg_realign(lg, lg.page, coords):
            return _stop(f"生命游戏翻到第{lg.page}页，节点位置和之前记下的对不上 (也不是整体平移)，停下来 (不乱点)")
        if lg.page >= pc.opts.lifegame_max_pages - 1 and lg.max_page is None:
            lg.max_page = lg.page
        return None
    if op == "close":
        lg.selected = None
        return None
    if op == "select":
        n = lg.nodes[last["node"]]
        pn = lp.panel
        if pn is None or pn.name is None:
            n.tries += 1
            n.stale = False
            n.state = "unknown"
            lg.selected = None
            if last.get("expect"):
                return _stop(f"生命游戏：点了应该是「{last['expect']}」的节点，却没读到面板，停下来")
            return None
        if last.get("expect") and pn.name != last["expect"]:
            return _stop(f"生命游戏：点了应该是「{last['expect']}」的节点，面板却是「{pn.name}」，停下来 (名字不符)")
        n.name, n.effect, n.cost, n.stale = pn.name, pn.effect, pn.cost, False
        # a named node without 确认升级 / 未解锁 cannot be bought: bought or maxed
        n.state = pn.state if pn.state != "none" else "done"
        lg.selected = last["node"]
        return None
    if op == "buy":
        before, cost, name = last["points"], last["cost"], last["name"]
        if lp.points is None or before is None or lp.points != before - cost:
            if pc.dry_run:
                return None
            return _stop(f"生命游戏：点了「确认升级」{name} (花费{cost})，演化算子 {before}→{lp.points} 不对，"
                         f"停下来确认 (不会再点)", ["postrun", "verify_fail"])
        lg.bought.append(name)
        lg.nodes[last["node"]].stale = True
        for m in lg.nodes:                   # buying may unlock the next nodes: re-read every locked one
            if m.state == "locked":
                m.stale = True
        return None
    return None


def _unscanned(lg: LgMemo, p: int, opts: PostrunOptions) -> list[int]:
    if lg.page_taps.get(p, 0) >= opts.lifegame_max_taps_per_page:
        return []
    return [i for i, n in enumerate(lg.nodes) if n.page == p and n.name is None and n.tries < 1]


def _scan_complete(lg: LgMemo, opts: PostrunOptions) -> bool:
    if lg.max_page is None:
        return False
    return all(p in lg.page_nodes and not _unscanned(lg, p, opts) for p in range(0, lg.max_page + 1))


def _select_node(lp: LgPage, lg: LgMemo, i: int, purpose: str, expect: Optional[str] = None) -> Decision:
    n = lg.nodes[i]
    cur = next((xy for xy in lp.coords() if _near(xy, n.xy)), None)
    if cur is None and lp.panel is not None:
        # live 11-10 23:40: an open bottom panel scrolls the tree up ~42px, so remembered (panel-closed)
        # coordinates no longer match -> close the panel and look again instead of stopping
        lg.last = {"op": "close"}
        return _tap(ActKind.OTHER, "lg_close", "关生命游戏底部面板 (面板打开时节点位置会上移)", lg_blank(lp), 2,
                    target="关面板", reason="面板打开时整页上移，先关面板再按记下的位置找节点")
    if cur is None:
        return _stop(f"生命游戏第{n.page}页上找不到之前记下的节点 {n.name or '?'}@{n.xy[0]},{n.xy[1]}")
    if lp.panel is not None and cur[1] >= BOTTOM_ROW_Y:
        lg.last = {"op": "close"}
        return _tap(ActKind.OTHER, "lg_close", "关生命游戏底部面板 (下面一排被挡住)", lg_blank(lp), 2, target="关面板",
                    reason="下面一排节点被底部面板挡住：先关面板")
    lg.last = {"op": "select", "node": i, "expect": expect}
    if purpose == "identify":
        lg.page_taps[n.page] = lg.page_taps.get(n.page, 0) + 1
    what = {"identify": "认节点", "refresh": "重读节点", "buy": "选中要点的节点"}[purpose]
    lab = f"生命游戏 {what} {expect or n.name or ''}@{cur[0]},{cur[1]}"
    return _tap(ActKind.OTHER, "lg_select", lab, cur, 2, target=f"节点@{cur[0]},{cur[1]}",
                reason="节点是无字图标：点一下只会选中，读底部面板的名字/花费", cites=["postrun", LIFEGAME_CITE])


def _goto_page(lp: LgPage, lg: LgMemo, p: int) -> Decision:
    d = 1 if p > lg.page else -1
    lg.last = {"op": "page", "dir": d, "before": lp.coords()}
    xy = lp.next_xy if d > 0 else lp.prev_xy
    return _tap(ActKind.OTHER, "lg_page", f"生命游戏翻页 {'›' if d > 0 else '‹'} (第{lg.page}页→{lg.page + d})", xy, 2,
                target="翻页", reason="去找下一个想点的节点")


def _scan_next(lp: LgPage, lg: LgMemo, opts: PostrunOptions) -> Optional[Decision]:
    here = _unscanned(lg, lg.page, opts)
    if here:
        return _select_node(lp, lg, here[0], "identify")
    if lg.max_page is None or lg.page < lg.max_page:      # right until the boundary
        return _goto_page(lp, lg, lg.page + 1)
    for p in sorted(lg.page_nodes):                       # then any earlier page with unread nodes
        if p != lg.page and _unscanned(lg, p, opts):
            return _goto_page(lp, lg, p)
    return None


def lg_finish(lg: LgMemo, sess: Session, page: Page, reason: str) -> Decision:
    lg.finished = reason
    sess.lifegame_done = True
    msg = "生命游戏: " + reason + (f" (这次点了: {'、'.join(lg.bought)})" if lg.bought else "")
    sess.note(msg)
    if "back" not in page.widgets:
        return _stop(msg + "；但页面上没有返回按钮")
    return _back("返回主页(生命游戏结束)", msg)


def _missing(sess: Session, name: str, opts: PostrunOptions) -> Optional[Decision]:
    if opts.lifegame_on_missing == "skip":
        sess.note(f"生命游戏: 没找到「{name}」，跳过")
        return None
    return _stop(f"生命游戏：所有页都看过了也没找到想点的「{name}」(ark 可能漏认了节点)。"
                 f"请手动点，或在 config.json 的 postrun.lifegame_skip_names 里加上它")


def decide_lifegame(page: Page, sess: Session, pc: PostCtx) -> Decision:
    opts = pc.opts
    lg = sess.lg
    lp = parse_lifegame(page)
    if sess.pending == "lifegame_open":
        sess.pending = None
    if not opts.lifegame or sess.lifegame_done:
        sess.lifegame_done = True
        return _back("返回主页", "生命游戏不在这次的计划里") if "back" in page.widgets else _stop("生命游戏页没有返回按钮")
    stop = lg_absorb(lp, lg, pc)
    if stop is not None:
        return stop
    if lg.actions >= opts.lifegame_max_actions:
        return lg_finish(lg, sess, page, f"本次生命游戏操作已达上限 {opts.lifegame_max_actions} 步，先停")
    lg.actions += 1
    if not lp.nodes and lp.panel is None:
        return lg_finish(lg, sess, page, "这一页没读到任何节点，没法点")
    # rewind to the leftmost page first (page indices are relative to it)
    if lg.rewinding:
        if lg.rewind_moves >= opts.lifegame_max_pages:
            lg.rewinding, lg.page = False, 0
        else:
            lg.rewind_moves += 1
            lg.last = {"op": "page", "dir": -1, "before": lp.coords()}
            return _tap(ActKind.OTHER, "lg_page", "生命游戏翻页 ‹ (先回到最左页)", lp.prev_xy, 2, target="翻页",
                        reason="先翻到最左边，之后按页记节点")
    if lp.panel is None:                       # only panel-closed layouts are remembered (panel shifts the tree)
        if not lg_realign(lg, lg.page, lp.coords()):
            return _stop(f"生命游戏第{lg.page}页的节点位置和之前记下的对不上 (也不是整体平移)，停下来")
        if lg.page not in lg.page_nodes:
            lg.page_nodes[lg.page] = lp.coords()
        for xy in lp.coords():
            if lg.node_at(lg.page, xy) is None:
                lg.nodes.append(LgNode(page=lg.page, xy=xy))
    elif lg.page not in lg.page_nodes:
        lg.last = {"op": "close"}
        return _tap(ActKind.OTHER, "lg_close", "关生命游戏底部面板 (先记下不带面板的节点位置)", lg_blank(lp), 2,
                    target="关面板", reason="面板打开时整页上移：先关面板再记节点位置")
    points = lp.points
    complete = _scan_complete(lg, opts)
    for e in lifegame_priority(pc.pd, pc.ending):
        name = e["name"]
        if name in opts.lifegame_skip_names:
            continue
        idx = [i for i, n in enumerate(lg.nodes) if n.name == name]
        stale = [i for i in idx if lg.nodes[i].stale]
        if stale:
            i = stale[0]
            if lg.nodes[i].page != lg.page:
                return _goto_page(lp, lg, lg.nodes[i].page)
            return _select_node(lp, lg, i, "refresh", expect=name)
        buy = [i for i in idx if lg.nodes[i].state == "buy"]
        if buy:
            i = buy[0]
            n = lg.nodes[i]
            if e.get("optional"):
                # 复核 2026-11-11: a priority_extra node (overlay data, BWiki) must never stop the run's life game or
                # hold the user's own nodes behind it: unreadable cost (ark prints 花费?), dearer than the overlay
                # said (分裂 / 卵生 / 胎生 sit right after 鳍 because they are free) or not affordable now → skip it
                want_cost = e.get("cost")
                why = None
                if n.cost is None:
                    why = "没读到花费"
                elif isinstance(want_cost, int) and not isinstance(want_cost, bool) and n.cost > want_cost:
                    why = f"面板花费 {n.cost} 比资料写的 {want_cost} 高"
                elif points is not None and n.cost > points:
                    why = f"要 {n.cost}，只有 {points}"
                if why is not None:
                    sess.note(f"生命游戏: 可选节点「{name}」{why}，跳过 (不存算子、不挡后面的节点)")
                    continue
            if n.cost is None:
                return lg_finish(lg, sess, page, f"下一个想点的「{name}」没读到花费，先不点")
            if points is None:
                return lg_finish(lg, sess, page, "没读到演化算子数量，先不点")
            if n.cost > points:
                return lg_finish(lg, sess, page, f"下一个想点的「{name}」要 {n.cost}，只有 {points}：存着")
            if n.page != lg.page:
                return _goto_page(lp, lg, n.page)
            pn = lp.panel
            if lg.selected == i and pn is not None and pn.name == name and pn.state == "buy" \
                    and pn.upgrade_xy is not None and pn.cost is not None and pn.cost <= points and not pn.insufficient:
                lg.last = {"op": "buy", "node": i, "points": points, "cost": pn.cost, "name": name}
                return _act(ActKind.OTHER, "lg_buy", f"生命游戏 确认升级 {name} (花费{pn.cost}演化算子, 剩{points})",
                            f"tap {pn.upgrade_xy[0]},{pn.upgrade_xy[1]}; ready 3", target=name, xy=pn.upgrade_xy,
                            reason=f"按手册顺序点「{name}」：前置已亮、花费 {pn.cost} ≤ 演化算子 {points}",
                            cites=["postrun", LIFEGAME_CITE], cost={"lifegame_points": pn.cost})
            return _select_node(lp, lg, i, "buy", expect=name)
        if any(lg.nodes[i].state == "locked" for i in idx):
            if e.get("optional"):                 # priority_extra node (BWiki): locked → skip, do not save points
                continue
            return lg_finish(lg, sess, page, f"下一个想点的「{name}」前置节点还没点亮 (未解锁)：存着")
        done = sum(1 for i in idx if lg.nodes[i].state == "done")
        if idx and (done >= e.get("repeat", 1) or complete):
            continue
        if not idx and complete and e.get("optional"):
            sess.note(f"生命游戏: 没找到可选节点「{name}」，跳过")
            continue
        if not idx and complete:
            d = _missing(sess, name, opts)
            if d is not None:
                return d
            continue
        d = _scan_next(lp, lg, opts)                       # read more nodes
        if d is not None:
            return d
        complete = True
        if not idx and e.get("optional"):
            sess.note(f"生命游戏: 没找到可选节点「{name}」，跳过")
            continue
        if not idx:
            d = _missing(sess, name, opts)
            if d is not None:
                return d
    return lg_finish(lg, sess, page, "优先列表里能点的都点完了")


# ----------------------------------------------------------------------------------------------------------
# the gate
# ----------------------------------------------------------------------------------------------------------
_ALLOWED_CMDS = {"tap", "ready", "back"}


def _obs_points(page: Page) -> set[XY]:
    out = set(safety.page_xys(page))
    for ln in page.info:
        for m in _XY_AT.finditer(ln):
            out.add(_xy(m.group(1), m.group(2)))
        for m in _XY_TAP.finditer(ln):
            out.add(_xy(m.group(1), m.group(2)))
        if ln.startswith("本页节点"):                    # lifegame node coordinates (no '@', no 'tap')
            for m in _NODE_GROUP.finditer(ln):
                for tok in m.group(2).split():
                    a, b = tok.split(",")
                    out.add((int(a), int(b)))
    for t in page.texts:
        out.add((t.x, t.y))
    return out


def _deny_points(page: Page) -> list[tuple[XY, str]]:
    out = []
    for t in page.texts:
        if DENY_WORDS.search(t.t) or safety.forbidden_text_hit(t.t):
            out.append(((t.x, t.y), t.t))
    for ln in page.info:
        for m in re.finditer(r"([^\s:|@]+)@(\d{1,4}),(\d{1,4})", ln):
            if DENY_WORDS.search(m.group(1)) or safety.forbidden_text_hit(m.group(1)):
                out.append((_xy(m.group(2), m.group(3)), m.group(1)))
    return out


def _no(rule: str, reason: str) -> safety.Verdict:
    return safety.Verdict(False, rule, reason)


def vet_post(decision: Decision, page: Page, pk: str, sess: Session, pc: PostCtx,
             actions_taken: int = 0, max_actions: int = 200) -> safety.Verdict:
    """The postrun gate (see the module doc).  STOP / DONE pass; ACT / WAIT are checked."""
    if decision.kind in (DecisionKind.STOP, DecisionKind.HANDOVER, DecisionKind.DONE):
        return safety.OK
    a = decision.action
    if a is None:
        return _no("§10.1", "decision without an action")
    script = a.script or ""
    stmts = safety.statements(script)
    if decision.kind == DecisionKind.WAIT:
        if safety.has_input(script) or any(s.split()[0] != "ready" for s in stmts):
            return _no("§10.1", "a WAIT is `ready N` only")
        return safety.OK
    sub = (a.meta or {}).get("postrun")
    opts = pc.opts
    if pk in ("battle", "unknown", "blank", "in_run", "run_start", "harvest", "difficulty") and sub != "back":
        return _no("H-04" if pk == "battle" else "H-07", f"postrun never taps on a {pk} page")
    if page.kind in (PageKind.BATTLE, PageKind.FORMATION, PageKind.SQUAD_PICK):
        return _no("H-04", "battle side: no input")
    if actions_taken >= max_actions:
        return _no("§10.9", f"action limit reached ({actions_taken} >= {max_actions})")
    sig = post_signature(page)
    if sess.last_sig == sig and sess.last_label == a.label and sess.repeats >= 2:
        return _no("§10.9", f"loop: '{a.label}' on the same page 3 times")
    # words
    for s in (a.target, a.label):
        hit = safety.forbidden_text_hit(s or "")
        if hit and not (sub == "lg_buy" and hit[1] == "H-07" and "确认升级" in (s or "")):
            return _no(hit[1], f"'{s}' matches forbidden /{hit[0]}/")
        if s and DENY_WORDS.search(s):
            return _no("postrun", f"'{s}' names something postrun never touches")
    for key in (a.cost or {}):
        if key != "lifegame_points" or sub != "lg_buy":
            return _no("H-05", f"postrun spends only 演化算子 on 确认升级, not {key}")
    lgc = a.cost.get("lifegame_points") if sub == "lg_buy" else None
    if sub == "lg_buy" and (not isinstance(lgc, int) or isinstance(lgc, bool) or lgc < 0):
        # a known cost; 0 is real for 分裂 / 卵生 / 胎生 (BWiki) — _vet_lg_buy still demands action cost == panel cost
        # (复核: bool / negative are not a cost)
        return _no("§10.7", "确认升级 without its cost")
    # statements: coordinate taps, `ready`, and `back` (widget) only
    taps: list[XY] = []
    for st in stmts:
        cmd, arg = safety._cmd(st)
        if cmd not in _ALLOWED_CMDS:
            return _no("§5.1", f"command '{cmd}' is not allowed in postrun")
        if cmd == "tap":
            xy = safety._coord(arg)
            if xy is None:
                return _no("H-08", f"postrun taps coordinates only ('{st}')")
            taps.append(xy)
        elif cmd == "back":
            if sub != "back" or pk not in ("theme", "lifegame", "difficulty") or "back" not in page.widgets:
                return _no("§5.1", f"'back' only on theme/lifegame/difficulty pages with the widget seen ({pk})")
    if sub == "back":
        if taps:
            return _no("§5.1", "back is the widget only")
        return safety.OK
    if len(taps) != 1:
        return _no("§10.1", "one tap per postrun action")
    tap = taps[0]
    if a.xy is not None and tuple(a.xy) != tap:
        return _no("H-08", "action xy differs from the script tap")
    z = safety.zone_hit(tap, page)
    if z:
        return _no(z[1], f"tap {tap} inside forbidden zone '{z[0]}'")
    for dxy, word in _deny_points(page):
        if _near(tap, dxy, DENY_RADIUS) and not (sub == "lg_buy" and word.startswith("确认升级")):
            return _no("postrun", f"tap {tap} is next to '{word}' ({dxy[0]},{dxy[1]})")
    # per sub-kind: the gate re-derives the one allowed point from THIS observation
    want: Optional[XY] = None
    fixed = False                             # the point may be a fixed blank-area tap
    if sub == "continue":
        if pk not in ("summary", "unlocks"):
            return _no("postrun", f"continue on {pk}")
        want, fixed = BLANK_CONTINUE, True
    elif sub == "end_page":
        if pk != "end_page":
            return _no("postrun", "end_page tap off the end pages")
        ep = parse_end_page(page)
        want = ep[1] if ep else None
    elif sub == "story_skip":
        if pk != "story":
            return _no("postrun", "story skip off the story page")
        want = parse_story_skip(page)
    elif sub == "data_log_skip":
        if pk != "data_log" or not opts.data_log_skip:
            return _no("postrun", "数据回溯 SKIP only on the 数据回溯 page with postrun.data_log_skip on")
        want, fixed = parse_data_log_skip(page), True      # read from THIS observation's ark #60 info line
    elif sub == "story_confirm":
        pl = page.payload
        text = getattr(pl, "text", "") or ""
        if pk != "popup" or sess.pending != "story_skip" or "跳过" not in text \
                or getattr(pl, "kind", None) != PopupKind.OTHER_CONFIRM:
            return _no("H-07", "a confirm popup is pressed only right after 跳过 (story)")
        want = tuple(pl.ok_xy) if getattr(pl, "ok_xy", None) else None
    elif sub == "cancel_giveup":
        if pk != "popup" or getattr(page.payload, "kind", None) != PopupKind.GIVE_UP:
            return _no("R-F-69", "cancel_giveup off the give-up popup")
        cands = [tuple(x.xy) for x in page.actions if x.kind == ActKind.CANCEL and x.xy]
        want = tap if tap in cands else None
    elif sub == "commission_close":
        if pk != "commission":
            return _no("postrun", "commission close off the commission page")
        want, fixed = PANEL_CLOSE, True
    elif sub in ("open_theme", "open_lifegame"):
        if pk != "rogue_main":
            return _no("postrun", f"{sub} off the main page")
        mi = parse_main(page)
        if mi.unfinished:
            return _no("R-F-69", "the main page has an unfinished run: only 继续探索 (engine)")
        if sub == "open_theme":
            if not opts.claim_theme_rewards:
                return _no("postrun", "theme rewards are switched off")
            want = mi.theme_xy
        else:
            if not opts.lifegame:
                return _no("postrun", "life game is switched off")
            want = mi.entries.get("生命游戏")
    elif sub == "theme_claim":
        ti = parse_theme(page)
        if pk != "theme" or ti is None or not ti.claimable or not opts.claim_theme_rewards:
            return _no("postrun", "一键领取 only on the theme reward page with 可领取>=1")
        want = ti.claim_xy
    elif sub in ("lg_select", "lg_close", "lg_page", "lg_buy"):
        if pk != "lifegame":
            return _no("postrun", f"{sub} off the life game page")
        if not opts.lifegame:
            return _no("postrun", "life game is switched off")
        lp = parse_lifegame(page)
        if sub == "lg_select":
            want = tap if tap in lp.coords() else None
        elif sub == "lg_close":
            if lp.panel is None:
                return _no("postrun", "关面板 without an open panel")
            want, fixed = lg_blank(lp), True
        elif sub == "lg_page":
            want, fixed = (tap if tap in (lp.prev_xy, lp.next_xy) else None), True
        else:
            v = _vet_lg_buy(a, lp, pc)
            if not v.ok:
                return v
            want = lp.panel.upgrade_xy
    else:
        return _no("postrun", f"unknown postrun action '{sub}'")
    if want is None or tuple(want) != tap:
        return _no("H-08", f"{sub}: tap {tap} is not the point read from this page ({want})")
    if not fixed and tap not in _obs_points(page):
        return _no("H-08", f"{sub}: {tap} does not come from this observation")
    return safety.OK


def _vet_lg_buy(a: Action, lp: LgPage, pc: PostCtx) -> safety.Verdict:
    pn = lp.panel
    if pn is None or pn.name is None:
        return _no("H-07", "确认升级 without a node panel")
    if a.target != pn.name:
        return _no("H-07", f"确认升级 target '{a.target}' != panel '{pn.name}'")
    names = [e["name"] for e in lifegame_priority(pc.pd, pc.ending)]
    if pn.name not in names:
        return _no("H-07", f"'{pn.name}' is not in the life game priority list")
    if pn.name in pc.opts.lifegame_skip_names:
        return _no("H-07", f"'{pn.name}' is on lifegame_skip_names")
    if pn.state != "buy" or pn.upgrade_xy is None:
        return _no("H-07", "the panel shows no 确认升级 (locked / done)")
    if pn.cost is None or lp.points is None:
        return _no("§10.7", "cost or 演化算子 unknown")
    if pn.cost > lp.points or pn.insufficient:
        return _no("§10.7", f"needs {pn.cost} 演化算子, have {lp.points}")
    if a.cost.get("lifegame_points") != pn.cost:
        return _no("§10.7", "action cost != panel cost")
    return safety.OK


# ----------------------------------------------------------------------------------------------------------
# the loop
# ----------------------------------------------------------------------------------------------------------
@dataclass
class PostrunOutcome:
    status: str                             # opening | done | not_postrun | stop | blocked | error | verify_fail |
                                            # until | limit
    outcome: StepOutcome
    session: Session
    steps: int = 0


def _after_exec(sess: Session, d: Decision) -> None:
    sub = (d.action.meta or {}).get("postrun") if d.action is not None else None
    sess.acted += 1
    sess.credits_expected = sub in ("story_skip", "story_confirm") or (
        sub == "end_page" and d.action.label in ("确认跳过剧情 ✓", "片尾 SKIP"))
    if sub == "open_theme":
        sess.pending = "theme_open"
    elif sub == "theme_claim":
        sess.pending = "theme_claim"
    elif sub == "open_lifegame":
        sess.pending = "lifegame_open"
        sess.lg = LgMemo()
    elif sub == "back":
        sess.pending = "back_main"
    elif sub == "story_skip":
        sess.pending = "story_skip"
        sess.story_skips += 1
    elif sub in ("story_confirm", "continue", "commission_close"):
        sess.pending = None


def reset_for_next_run(env: E.Env, pc: PostCtx) -> str:
    """A fresh RunState IN PLACE (env.state stays the same object, like the engine's opening reset) before the
    opening flow starts the next run.  Keeps the step counter, user judgement flags and the opening's next-run
    choices; marks the state fresh so the engine does not reset it again."""
    st = env.state
    old = st.run_id
    keep_names = tuple(getattr(E, "_OPENING_KEEP_FLAGS", _KEEP_FLAGS_DEFAULT))
    keep = {k: st.flags[k] for k in keep_names if k in st.flags}
    fresh = S.new_run(st, target_ending=st.target_ending or pc.ending, mode=st.mode)
    step_no = st.step
    for f in dc_fields(RunState):
        setattr(st, f.name, getattr(fresh, f.name))
    st.step = step_no
    st.flags.update(keep)
    st.flags["_opening_fresh"] = st.run_id
    st.flags["_postrun_from"] = old
    return f"new run: state reset ({old} → {st.run_id}) by postrun"


def post_step(env: E.Env, sess: Session, pc: PostCtx) -> tuple[StepOutcome, Optional[str], Optional[Page]]:
    st = env.state
    n = st.step + 1
    try:
        obs, page = E.observe_and_classify(env)
    except Exception as e:
        msg = f"observe failed: {type(e).__name__}: {e}"
        out = StepOutcome(step=n, kind="error", message=msg)
        E._log(env, n, None, None, None, None, {"ok": False, "fail": msg}, None, [], "", out)
        return out, "error", None
    pk = post_kind(page)
    pc.step = n
    if st.flags.get("_stop_next"):
        decision, status = _stop(str(st.flags.pop("_stop_next")), ["DESIGN §6"]), None
    else:
        try:
            decision, status = decide_post(page, pk, sess, pc)
        except Exception as e:  # a crash is a STOP, never a tap
            decision, status = _stop(f"postrun 出错: {type(e).__name__}: {e}", ["DESIGN §8.2"]), None
    if status == "not_postrun":
        # not ours: nothing is recorded; the engine observes and decides this page itself
        return StepOutcome(step=st.step, kind="done", page_kind=page.kind.value, message=decision.reason,
                           decision=decision), status, page
    raw_rel = env.log.raw(n, "post_" + pk, obs.see.raw or "\n".join(obs.see.info)) if env.log else ""
    notes = S.observe(st, page, n)
    if pk == "summary" and not sess.review_written and env.log is not None:
        try:
            rpath = env.log.write_review(st)
            notes.append("review draft: " + rpath)
            try:                                  # 复核: a table bug never ends the post-run flow (draft only)
                append_operator_table(rpath, st)
            except Exception as e:  # noqa: BLE001
                notes.append(f"干员表现表 failed: {type(e).__name__}: {e}")
        except OSError as e:
            notes.append(f"review draft failed: {e}")
        sess.review_written = True
    ctx = E.make_ctx(env, page, n)
    verdict = vet_post(decision, page, pk, sess, pc, env.invocation_actions, env.config.max_actions_per_run)
    exec_info = None
    if not verdict.ok:
        out = StepOutcome(step=n, kind="blocked", page_kind=page.kind.value,
                          message=f"safety blocked ({verdict.rule}): {verdict.reason}", decision=decision)
        status = "blocked"
    elif decision.kind in (DecisionKind.STOP, DecisionKind.HANDOVER, DecisionKind.DONE):
        kind = {DecisionKind.STOP: "stop", DecisionKind.HANDOVER: "handover", DecisionKind.DONE: "done"}[decision.kind]
        if kind == "stop" and "verify_fail" in (decision.cites or []):
            kind = "verify_fail"
        out = StepOutcome(step=n, kind=kind, page_kind=page.kind.value,
                          message=decision.question or decision.handover_text or decision.reason or "",
                          decision=decision)
        if status is None:
            status = kind
    else:
        k, res, msg, exec_info = E.execute(env, decision)
        if decision.kind == DecisionKind.WAIT and k in ("acted", "dry"):
            k = "wait" if k == "acted" else "dry"
        if k == "guard_fail":
            k = "verify_fail"
        out = StepOutcome(step=n, kind=k, page_kind=page.kind.value, message=msg, decision=decision, result=res)
        if k in ("acted", "dry") and decision.kind == DecisionKind.ACT:
            _after_exec(sess, decision)
        elif k not in ("wait",):
            status = k
    label = decision.action.label if decision.action is not None else decision.kind.value
    sig = post_signature(page)
    sess.repeats = sess.repeats + 1 if (sess.last_sig == sig and sess.last_label == label) else 0
    sess.last_sig, sess.last_label = sig, label
    S.apply(st, decision, out, n, page=page)
    if status == "opening":
        notes.append(reset_for_next_run(env, pc))
        sess.reset_run = env.state.run_id
    E._save(env)
    E._log(env, n, page, decision, verdict, exec_info, None, ctx, notes, raw_rel, out)
    return out, status, page


def drive(env: E.Env, opts: Optional[PostrunOptions] = None, *, sess: Optional[Session] = None) -> PostrunOutcome:
    """Run the post-run flow until rogue_main is ready for the next run ('opening', with new_run), nothing is left
    ('done'), the page is not a post-run page ('not_postrun') or something needs the user."""
    opts = opts or PostrunOptions()
    sess = sess or Session()
    pc = PostCtx(opts=opts, pd=env.pd, ending=env.state.target_ending or "I", new_run=bool(opts.new_run),
                 dry_run=env.dry_run)
    last = StepOutcome(step=env.state.step, kind="done", message="nothing to do")
    prev_sig = None
    for i in range(opts.max_steps):
        if env.dry_run and prev_sig is not None:
            # a dry-run never changes the screen: stop before deciding again on the same page
            try:
                _, peek = E.observe_and_classify(env)
            except Exception:
                peek = None
            if peek is not None and post_signature(peek) == prev_sig:
                return PostrunOutcome(status="until", session=sess, steps=i, outcome=StepOutcome(
                    step=last.step, kind="until", page_kind=last.page_kind,
                    message="dry-run: the page does not change without input", decision=last.decision))
        out, status, page = post_step(env, sess, pc)
        last = out
        if status is not None:
            return PostrunOutcome(status=status, outcome=out, session=sess, steps=i + 1)
        prev_sig = post_signature(page) if page is not None else None
    return PostrunOutcome(status="limit", session=sess, steps=opts.max_steps, outcome=StepOutcome(
        step=last.step, kind="limit", page_kind=last.page_kind, message=f"postrun: {opts.max_steps} steps"))


def summary_message(po: PostrunOutcome) -> str:
    msg = po.outcome.message or ""
    extra = [n for n in po.session.notes if n not in msg]
    if extra:
        msg += " | " + "；".join(extra)
    return msg


def run_opening(env: E.Env, *, max_steps: int = 120) -> StepOutcome:
    """`pilot.py postrun --new-run`: let the engine's opening flow start the run, and stop once it is on the map
    (after 进入探索).  Any engine STOP / HANDOVER / error ends it as usual."""
    out = StepOutcome(step=env.state.step, kind="done", message="nothing to do")
    prev_sig = None
    for _ in range(max_steps):
        out = E.step(env)
        if out.kind in E._TERMINAL:
            return out
        if out.page_kind == PageKind.MAP.value or (out.page_kind == PageKind.RECRUIT_DONE.value
                                                    and out.kind in ("acted", "dry")):
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message="新的一局已开始 (开局流程走完，进入探索)", decision=out.decision)
        sig = env.last_page.signature if env.last_page is not None else None
        if env.dry_run and sig is not None and sig == prev_sig:
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message="dry-run: the page does not change without input", decision=out.decision)
        prev_sig = sig
    return StepOutcome(step=out.step, kind="limit", page_kind=out.page_kind, message=f"opening: {max_steps} steps")


# ----------------------------------------------------------------------------------------------------------
# run --forever
# ----------------------------------------------------------------------------------------------------------
def forever(env: E.Env, opts: PostrunOptions, runner: Callable[[E.Env], StepOutcome], *,
            max_runs: Optional[int] = None, max_segments: int = 400,
            emit: Optional[Callable[[str], None]] = None) -> tuple[StepOutcome, list[str]]:
    """Alternate drive() (out of run) and runner(env) (one run: the engine, through battles when the runner does
    that).  max_runs: how many NEW runs this invocation may start (None = no limit).  Returns the runner's
    outcome at anything it stops on that is not a post-run page (handover of a battle it does not wait for, STOP,
    error, limit), or drive()'s outcome when it stops / is done."""
    notes: list[str] = []
    started = 0
    out = StepOutcome(step=env.state.step, kind="done", message="nothing to do")
    want_new = bool(env.new_run)
    for _ in range(max_segments):
        opts.new_run = want_new and (max_runs is None or started < max_runs)
        po = drive(env, opts)
        notes += [n for n in po.session.notes if n not in notes]
        if po.status == "opening":
            started += 1
            msg = f"[forever] 局外流程完成，开始第 {started} 个新局"
            notes.append(msg)
            if emit:
                emit(msg)
        elif po.status != "not_postrun":
            return po.outcome, notes
        env.new_run = opts.new_run or (po.status == "not_postrun" and want_new)
        env.invocation_actions = 0
        out = runner(env)
        page = env.last_page
        if out.kind in ("done", "stop", "until") and is_postrun_page(page, env.state):
            if out.kind == "until" and env.dry_run:
                return out, notes
            continue
        return out, notes
    return StepOutcome(step=out.step, kind="limit", page_kind=out.page_kind,
                       message=f"run --forever: {max_segments} segments"), notes


__all__ = ["PostrunOptions", "load_options", "drive", "forever", "run_opening", "post_kind", "is_postrun_page",
           "vet_post", "decide_post", "parse_main", "parse_theme", "parse_lifegame", "lifegame_priority",
           "reset_for_next_run", "Session", "PostCtx", "PostrunOutcome", "summary_message",
           "operator_performance_lines", "append_operator_table"]

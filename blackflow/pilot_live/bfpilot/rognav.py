"""bfpilot.rognav - get to the 黑流树海 theme main page (rogue_main) from any out-of-run screen (LIVE_RUN_GAPS #36).

Live 2026-11-11 02:45: the pilot was started on module_detail and STOPped; 终端 → 集成战略 opens the LAST VIEWED theme
(水月与深蓝之树), not the one being played.  The user's manual route, now automated with an OCR check at every step:

  any non-rogue page (home / module_detail / oper_list / stage_ready / base … : parse = UNKNOWN, scene not rogue_*)
      → `goto terminal`                       (ark's own navigation; the only `goto` the transport lets through)
  terminal (scene=terminal; terminal main 集成战略@1074,230 or its 集成战略 tab 集成战略@215,497)
      → tap 集成战略 at its OCR position of THIS frame
  rogue_main of another theme (info 主题=水月与深蓝之树)
      → `back` (the back widget of this frame)
  theme list (>= 2 「进入主题」 in the bottom row; rec rogue5/210-211)
      黑流树海 card visible (title 沉沦者的黑流树海 / OCR 沉沦者的黑流海 / 沉仑者的黑流渊海, its 进入主题 ~174 px right)
          → the same entry position on two consecutive frames (the list has stopped) → tap that 进入主题
      not visible → `drag 1200,500 200,500` (up to 3; the user needs 2), then the other way (up to 6)
  rogue_main with 主题=沉沦者的黑流树海 → done (the engine / postrun take over)
  black / loading frames in between → `ready 3` (at most 5 in a row)

The navigation gate accepts a visible label or a verified MAA tab icon, at least 60 px
away from 放弃 / 投资 / 开始 / 继续探索 / 开始行动. The icon is matched again at execution.
Never anything on a page that parse classified (map, event, formation, battle, difficulty, …: those are in-run or the
engine's), never on an unknown page with a run HUD.  Every kind of step has a budget; the whole walk is <= 24 steps.
Anything unexpected → a clear 'failed' result and no more input.  `pilot.py` calls ensure_blackflow() before
step / run / postrun in --live (`--no-nav` turns it off) and as the `nav` command.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from bfpilot import pagefix as PF
from bfpilot.types import Page, PageKind

# pilot.py and the desktop launcher also run with their own directory as cwd.
_ROOT = str(Path(__file__).resolve().parents[3])
if _ROOT not in sys.path:
    sys.path.append(_ROOT)
from recognition.scripts import arknav as UI

XY = tuple[int, int]

GOTO_TERMINAL = "goto terminal"
THEME_DRAG_LEFT = "drag 1200,500 200,500"          # list moves left: later themes (黑流树海) come in from the right
THEME_DRAG_RIGHT = "drag 200,500 1200,500"
MAX_STEPS = 24
BUDGET = {"goto": 2, "terminal_tab": 1, "terminal_tap": 3, "back": 2, "drag_left": 3, "drag_right": 6, "enter": 2, "settle": 3,
          "wait": 5}
STABLE_PX = 12                                     # 进入主题 moved less than this between two frames = list stopped

# scenes where nothing is ever sent (in-run / battle / transitions); anything rogue_* is the engine's
_BLOCK_SCENES = {"", "unknown", "loading", "in_battle", "battle_paused", "battle_menu", "battle", "stage_loading",
                 "battle_result"}                 # ark #57 battle_menu = the in-battle gear menu (继续 / 放弃行动)
# words of a running run's HUD / the theme page's run buttons: never `goto` from a page showing them
_IN_RUN = re.compile(r"目标生命|指挥等级|行动力|继续探索|放弃本次探索|步骤/位置")
# no tap within DENY_RADIUS px of these words (H-02 / H-04 / R-F-69 / H-05)
_DENY = re.compile(r"放弃|投资|开始探索|继续探索|开始行动|开始突袭|常规行动|深入探索|余额|至纯源石|合成玉|购买|兑换|寻访")
DENY_RADIUS = 60


@dataclass
class NavResult:
    kind: str                       # already | not_needed | arrived | failed | dry
    message: str = ""
    steps: int = 0
    trail: list = field(default_factory=list)
    page: Optional[Page] = None

    @property
    def ok(self) -> bool:
        return self.kind in ("already", "not_needed", "arrived", "dry")


# ----------------------------------------------------------------------------------------------------------
# page kinds for navigation
# ----------------------------------------------------------------------------------------------------------
def nav_kind(page: Page) -> str:
    """blackflow_main | other_main | main_unknown | theme_list | terminal | outside | transition | rogue | unknown."""
    scene = page.scene or ""
    words = [t.t or "" for t in page.texts or []]
    if UI.guard(scene, words) and page.kind not in (PageKind.BATTLE, PageKind.FORMATION):
        return "unknown"
    if scene in {"terminal", "home"} and UI.OVERLAYS.intersection(page.widgets):
        return "unknown"
    if page.kind == PageKind.ROGUE_MAIN:
        th = PF.theme_of(page)
        return {"blackflow": "blackflow_main", "other": "other_main"}.get(th or "", "main_unknown")
    if page.kind != PageKind.UNKNOWN:
        return "rogue"                              # classified pages are the engine's (in-run, summary, difficulty…)
    if PF.is_theme_list(page):
        return "theme_list"
    if scene.startswith("rogue"):
        return "rogue"
    if scene == "terminal":
        return "terminal"
    if scene in ("loading",) or (scene in ("", "unknown") and len(words) <= 3):
        return "transition"
    if scene in _BLOCK_SCENES or any(_IN_RUN.search(w) for w in words) \
            or any(_IN_RUN.search(l or "") for l in page.info or []):
        return "unknown"
    return "outside"


def _ocr_word(page: Page, rx: re.Pattern) -> list[XY]:
    return [(int(t.x), int(t.y)) for t in page.texts or [] if rx.search((t.t or "").strip())]


def terminal_target(page: Page):
    if page.scene != "terminal" or page.kind != PageKind.UNKNOWN:
        return None
    return UI.terminal_target([(t.t or "", int(t.x), int(t.y), not t.low_conf)
                               for t in page.texts or []], page.widgets)


def probe_terminal(client: Any, page: Page) -> None:
    """Compatibility for a running recognition daemon predating explore_tab."""
    if (nav_kind(page) != "terminal" or terminal_target(page) or not hasattr(client, "post")
            or getattr(client, "mode", "live") != "live"):
        return
    raw = client.post(f"find @{UI.TAB_NODE}", timeout=10)
    hit = re.fullmatch(r"@" + re.escape(UI.TAB_NODE) + r": (\d+),(\d+)", str(raw).strip())
    if hit and UI.in_tab_area(int(hit[1]), int(hit[2])):
        page.widgets["explore_tab"] = (int(hit[1]), int(hit[2]))


def terminal_entry(page: Page) -> Optional[XY]:
    target = terminal_target(page)
    return target[1] if target and target[0] == "card" else None


def terminal_command(page: Page) -> tuple[str, str]:
    target = terminal_target(page)
    if target is None:
        raise ValueError("终端未找到可核实的集成战略卡片或长期探索页签")
    kind, (x, y) = target
    if kind == "icon":
        return UI.TAB_SCRIPT, "terminal_tab"
    if kind == "tab":
        return f"tap {x},{y}; ready 3", "terminal_tab"
    return f"tap {x},{y}; ready 5", "terminal_tap"


def deny_points(page: Page) -> list[XY]:
    out = _ocr_word(page, _DENY)
    for ln in page.info or []:
        for m in re.finditer(r"([^\s|:：@]{1,12})@(\d{1,4}),(\d{1,4})", ln):
            if _DENY.search(m.group(1)):
                out.append((int(m.group(2)), int(m.group(3))))
    return out


def _tap_xy(script: str) -> Optional[XY]:
    m = re.fullmatch(r"tap (\d{1,4}),(\d{1,4})", script.split(";")[0].strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def vet_nav(script: str, page: Page, nk: str) -> Optional[str]:
    """None when this script may be sent on this page, else why not.  Exactly one input statement (+ ready N)."""
    stmts = [s.strip() for s in script.split(";") if s.strip()]
    if not stmts or any(not re.fullmatch(r"ready \d{1,2}", s) for s in stmts[1:]):
        return f"script shape: {script!r}"
    head = stmts[0]
    if re.fullmatch(r"ready \d{1,2}", head):
        return None if len(stmts) == 1 else "ready + more"
    if head == GOTO_TERMINAL:
        return None if nk == "outside" else f"goto terminal only from an out-of-rogue page (this is {nk})"
    if head == "back":
        if nk != "other_main":
            return f"back only on another theme's main page (this is {nk})"
        return None if "back" in (page.widgets or {}) else "no back widget on this frame"
    if head in (THEME_DRAG_LEFT, THEME_DRAG_RIGHT):
        return None if nk == "theme_list" else f"theme drag only on the theme list (this is {nk})"
    if nk == "terminal":
        target = terminal_target(page)
        if target is None or head != terminal_command(page)[0].split(";")[0]:
            return "终端入口必须匹配本帧文字或重新匹配长期探索图标"
        xy = target[1]
    elif nk == "theme_list":
        xy = _tap_xy(head)
        card = PF.blackflow_card(page)
        if card is None or xy != card[0]:
            return f"tap {xy} is not the 黑流树海 进入主题 of this frame"
    else:
        return f"no taps on a {nk} page"
    for d in deny_points(page):
        if abs(d[0] - xy[0]) <= DENY_RADIUS and abs(d[1] - xy[1]) <= DENY_RADIUS:
            return f"tap {xy} is next to a no-go word at {d}"
    return None


# ----------------------------------------------------------------------------------------------------------
# the walk
# ----------------------------------------------------------------------------------------------------------
def _emit(env: Any, line: str, emit: Optional[Callable[[str], None]]) -> None:
    if emit is not None:
        emit(line)
        return
    log = getattr(env, "log", None)
    if log is not None and hasattr(log, "console"):
        try:
            log.console(line)
            return
        except Exception:
            pass
    pr = getattr(env, "printer", None)
    if pr is not None:
        pr(line)


def _observe(env: Any) -> Page:
    from bfpilot import engine as E
    _, page = E.observe_and_classify(env)
    return page


def _list_sig(page: Page) -> tuple:
    return tuple(sorted(PF.theme_entries(page))) + tuple(sorted((t.t or "") for t in page.texts or [] if t.y >= 450))


STARTABLE = ("other_main", "theme_list", "terminal", "outside")


def ensure_blackflow(env: Any, *, max_steps: int = MAX_STEPS, emit: Optional[Callable[[str], None]] = None,
                     page: Optional[Page] = None) -> NavResult:
    """Walk to the 黑流树海 rogue_main when the current page is out of the rogue mode (or another theme).  Returns
    already (on it) / not_needed (an in-run or other rogue page, a transition: the engine's job) / arrived /
    failed (clear message, no more input sent) / dry (dry-run: what the first input would be)."""
    used: dict[str, int] = {}
    trail: list[str] = []
    prev: Optional[Page] = None
    prev_card: Optional[XY] = None
    stuck_left = False
    page = page if page is not None else _observe(env)
    nk = nav_kind(page)
    if nk == "blackflow_main":
        return NavResult("already", "已在黑流树海主页", 0, trail, page)
    # ark #16 (2026-11-11): one ark command walks login / loading / popups / home / terminal / theme list → 黑流 main
    # (user: 「下次可以用脚本从登录界面直接一路到肉鸽」).  It refuses in-run pages itself; ours is the fallback.
    if not getattr(env, "dry_run", False) and (nk in STARTABLE or (page.scene or "") == "login"):
        try:
            out = env.client.post("goto rogue", timeout=300) or ""
        except Exception as ex:                       # noqa: BLE001 - fall back to our own route
            out = f"FAIL {type(ex).__name__}: {ex}"
        if "ok goto rogue" in out:
            page = _observe(env)
            if nav_kind(page) == "blackflow_main":
                _emit(env, "[nav] ark goto rogue: 已到黑流树海主页", emit)
                return NavResult("arrived", "ark goto rogue 已到黑流树海主页", 1, ["goto rogue"], page)
        last = [ln for ln in out.strip().splitlines() if ln.strip()][-1:] or [""]
        _emit(env, "[nav] ark goto rogue 没到主页，改走 pilot 自己的路线: " + last[0][:160], emit)
        page = _observe(env)
        nk = nav_kind(page)
        if nk == "blackflow_main":
            return NavResult("already", "已在黑流树海主页", 0, trail, page)
    if nk not in STARTABLE:
        return NavResult("not_needed", f"当前页面 {page.kind.value}/{page.scene}（{nk}）不需要导航", 0, trail, page)

    def fail(msg: str) -> NavResult:
        text = f"导航到黑流树海失败: {msg}。走过: {' → '.join(trail) or '无'}。请手动进入（终端 → 集成战略 → 返回 → " \
               f"主题列表往左拖两次 → 沉沦者的黑流树海下的「进入主题」）后再运行 pilot"
        _emit(env, "[nav] " + text, emit)
        return NavResult("failed", text, len(trail), trail, page)

    for n in range(max_steps):
        nk = nav_kind(page)
        script, what = None, ""
        if nk == "blackflow_main":
            msg = f"已进入黑流树海主页（{len(trail)} 步）"
            _emit(env, "[nav] " + msg, emit)
            return NavResult("arrived", msg, len(trail), trail, page)
        if nk == "rogue":
            return fail(f"导航中到了一个肉鸽页面 {page.kind.value}/{page.scene}，不是主题主页（不再点任何东西）")
        if nk == "other_main":
            script, what = "back; ready 3", "back"
        elif nk == "theme_list":
            card = PF.blackflow_card(page)
            if card is not None:
                entry = card[0]
                if prev_card is not None and abs(entry[0] - prev_card[0]) <= STABLE_PX \
                        and abs(entry[1] - prev_card[1]) <= STABLE_PX:
                    script, what = f"tap {entry[0]},{entry[1]}; ready 5", "enter"
                else:
                    script, what = "ready 1", "settle"         # look again: the list may still be gliding
                prev_card = entry
            else:
                prev_card = None
                if prev is not None and used.get("drag_left") and trail and trail[-1].startswith("drag_left") \
                        and _list_sig(prev) == _list_sig(page):
                    stuck_left = True                          # the list did not move: that end is reached
                if not stuck_left and used.get("drag_left", 0) < BUDGET["drag_left"]:
                    script, what = THEME_DRAG_LEFT + "; ready 2", "drag_left"
                else:
                    script, what = THEME_DRAG_RIGHT + "; ready 2", "drag_right"
        elif nk == "terminal":
            try:
                if not getattr(env, "dry_run", False):
                    probe_terminal(env.client, page)
                script, what = terminal_command(page)
            except (ValueError, RuntimeError) as exc:
                return fail(str(exc))
        elif nk == "outside":
            script, what = GOTO_TERMINAL, "goto"
        else:                                            # transition / main_unknown / unknown: look again
            script, what = "ready 3", "wait"
        for k in ("wait", "settle"):                      # these two budgets count consecutive looks only
            if what != k:
                used[k] = 0
        used[what] = used.get(what, 0) + 1
        if used[what] > BUDGET[what]:
            return fail(f"「{what}」已经做了 {BUDGET[what]} 次还没到（现在 {nk}: {page.scene}）")
        why = vet_nav(script, page, nk)
        if why:
            return fail(f"安全检查拒绝 `{script}`: {why}")
        trail.append(f"{what}({nk})")
        if getattr(env, "dry_run", False):
            msg = f"dry-run: 现在是 {nk}，下一步会发 `{script}`"
            _emit(env, "[nav] " + msg, emit)
            return NavResult("dry", msg, 0, trail, page)
        _emit(env, f"[nav] {nk} ({page.scene}) → {script}", emit)
        try:
            res = env.client.run(script)
        except Exception as e:
            return fail(f"`{script}` 发送失败: {type(e).__name__}: {e}")
        if res is not None and not getattr(res, "ok", True):
            trail[-1] += "[FAIL]"                       # ark reported a failure: the next frame decides
        prev = page
        try:
            page = _observe(env)
        except Exception as e:
            return fail(f"看画面失败: {type(e).__name__}: {e}")
    return fail(f"{max_steps} 步还没到黑流树海主页")


__all__ = ["ensure_blackflow", "nav_kind", "vet_nav", "terminal_entry", "NavResult", "GOTO_TERMINAL",
           "THEME_DRAG_LEFT", "THEME_DRAG_RIGHT", "STARTABLE"]

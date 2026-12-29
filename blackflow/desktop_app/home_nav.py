"""Screen-driven navigation to the BlackFlow theme on the existing emulator connection.

The standalone navigation action returns at the named theme hub. It can leave an
unfinished run via the map's return control and waits during combat or account
verification. The exploration worker can instead take over an ongoing BlackFlow
run. Navigation never selects a new run or confirms abandoning one.

Use archived OCR fixtures in test_home_nav.py to exercise navigation without
sending any input to an emulator.
"""
from __future__ import annotations

import os
import re
import sys
import time
from types import SimpleNamespace
from typing import Any, Callable, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_PILOT = os.path.join(os.path.dirname(_HERE), "pilot_live")
if _PILOT not in sys.path:
    sys.path.insert(0, _PILOT)

from bfpilot import engine as E                     # noqa: E402
from bfpilot import pagefix as PF                   # noqa: E402
from bfpilot import postrun
from bfpilot import rognav as RN                    # noqa: E402
from bfpilot.types import ActKind, Page, PageKind, TrivialKind

MAX_STEPS = 100
# per-kind input budgets; wait/settle count consecutive looks only (reset by any other step)
BUDGET = {"start_title": 3, "goto": 2, "terminal_tab": 1, "terminal_tap": 3, "back": 2, "drag_left": 3, "drag_right": 6, "enter": 2,
          "settle": 3, "wait": 6, "loading": 75, "return_page": 20, "resync": 1, "unchanged": 4}
STABLE_PX = RN.STABLE_PX

_BATTLE_SCENES = {"in_battle", "battle_paused", "battle_menu", "battle", "stage_loading", "battle_result"}
# theme names only (not 水月 / 萨卡兹 alone: those are also operators / a race and appear in rosters)
_OTHER_THEME_NAMES = re.compile(r"深蓝之树|傀影与猩红孤钻|猩红孤钻|探索者的银凇止境|银凇止境|萨卡兹的无终奇语|无终奇语|岁的界园")
_LOGIN = re.compile(r"开始唤醒|^START$|账号管理|清除缓存|神经连接")
_TITLE_ACTION = re.compile(r"^(START|开始唤醒|点击唤醒|点击开始唤醒)$", re.I)


def title_start(page: Page) -> Optional[tuple[int, int]]:
    words = _words(page)
    title = {"网络检测", "清除缓存"}.issubset(words)
    wake = "ARKNIGHTS" in words and "账号管理" in words and "开始唤醒" in words
    if page.scene != "login" or not (title or wake):
        return None
    hits = [(int(t.x), int(t.y)) for t in page.texts if _TITLE_ACTION.fullmatch((t.t or "").strip())
            and 410 <= t.x <= 870 and 400 <= t.y <= 710]
    return hits[0] if len(hits) == 1 else None

MANUAL_ROUTE = "首页 → 终端 → 集成战略 →（若打开的是别的主题，点左上返回到主题列表）→ 左右拖动找到「沉沦者的黑流树海」→ 点它下方的「进入主题」"


def observe_page(client: Any) -> Page:
    """One `see` through the pilot's own classifier (parse.classify + the v0.2/v0.5 re-classifications)."""
    env = SimpleNamespace(client=client, classifier=None, last_obs=None, last_page=None)
    _, page = E.observe_and_classify(env)
    RN.probe_terminal(client, page)
    if page.kind == PageKind.UNKNOWN and page.scene == "unknown" and not page.info:
        from bfpilot import state, types as T
        if os.path.isfile(T.LIVE_STATE_PATH):
            saved = state.load_state(T.LIVE_STATE_PATH, mode="live")
            if not saved.ended:
                page = E._recent_hire_intro(page, saved)
    return page


def _words(page: Page) -> list[str]:
    return [(t.t or "").strip() for t in page.texts or []]


def navigation_guard(page: Page):
    """On the logged-in title screen, QR login is an optional footer button."""
    words = _words(page)
    if (page.scene == "login" and not page.widgets and title_start(page)
            and words.count("扫码登录") == 1
            and all(any(t.t == name and not t.low_conf and abs(t.x-x) <= 28 and abs(t.y-y) <= 18
                        for t in page.texts)
                    for name,x,y in (("明日方舟",630,306), ("ARKNIGHTS",636,418),
                                     ("开始唤醒",640,510), ("扫码登录",620,680), ("账号管理",767,680)))
            and not any(re.search(r"二维码|扫码验证|验证码|密码|手机号|请扫码|验证身份", w) for w in words)):
        words.remove("扫码登录")
    return RN.UI.guard(page.scene, words)


def _other_theme_run(page: Page) -> Optional[str]:
    """The other theme named on a run page (info 主题= first, then theme titles in the info / OCR), else None."""
    for th in PF.theme_texts(page):
        if not PF.BLACKFLOW.search(th):
            return th
    hay = list(page.info or []) + _words(page)
    if any(PF.BLACKFLOW.search(s) for s in hay):
        return None
    hit = next((s for s in hay if _OTHER_THEME_NAMES.search(s)), None)
    return _OTHER_THEME_NAMES.search(hit).group(0) if hit else None


_RESYNC = "tap 640,491; ready 5"


def _resync(page: Page) -> bool:
    if page.scene != "unknown" or page.widgets or len(page.texts or []) != 1:
        return False
    word = page.texts[0]
    return (not word.low_conf and abs(word.x-640) <= 20 and abs(word.y-330) <= 14
            and re.fullmatch(r"当前信号不稳定[，,]连接超时[，,]请重新同步|数据已更新[，,]即将进行同步",
                             word.t.strip()) is not None)


def _run_ingot_prompt(page: Page) -> bool:
    """Recognise the in-run shop for handover only. Navigation sends no input."""
    if (page.kind != PageKind.SHOP_CONFIRM or page.scene != "rogue_run" or page.widgets
            or not page.hud or page.hud.box_count is None or page.hud.ingots is None):
        return False
    p = page.payload
    if (p.op != "buy" or not p.name or type(p.amount) is not int or not 0 < p.amount <= page.hud.ingots
            or not p.ok_xy or not p.cancel_xy or not any(
                line.startswith("购买确认弹窗: " + p.name + "(") and f"花费{p.amount}锭 | 确认购买@" in line
                for line in page.info)):
        return False
    words = _words(page)
    expected = {f"是否消耗{p.amount}购买{p.name}？", "确认购买", "算了", "零件箱", "总估价"}
    # An ingot icon can split the price into a separate OCR fragment.
    # Only reconstruct the exact same line. Navigation never confirms it.
    split = ["是否消耗", f"▲{p.amount}购买{p.name}？"]
    line = [t.t for t in page.texts if not t.low_conf and 600 <= t.x <= 1000 and 425 <= t.y <= 450]
    if line == split and p.name in words and all(words.count(w) == 1 for w in split):
        expected = (expected - {f"是否消耗{p.amount}购买{p.name}？"}) | set(split)
    return (expected.issubset(words) and words.count("确认购买") == 1
            and RN.UI.guard(page.scene, [s for s in words if s not in expected]) is None
            and not re.search(r"支付|充值|人民币|至纯源石|订单|[¥￥]", "".join(words)))


def classify(page: Page) -> str:
    """blackflow_main | takeover | other_main | main_unknown | theme_list | terminal | outside | login |
    transition | unknown."""
    if _resync(page):
        return "resync"
    nk = RN.nav_kind(page)
    scene = page.scene or ""
    guarded = navigation_guard(page)
    if guarded == "battle":
        return "takeover"
    if guarded in {"account", "protected"}:
        return "protected"
    if scene == "loading" or "loading" in page.widgets:
        return "loading"
    if scene in {"unknown", "loading", "login"} and any(
            re.search(r"取得神经连接|正在尝试与|正在加载|正在登录|正在释放资源", w) for w in _words(page)):
        return "loading"
    if scene == "leave_base_confirm" and RN.UI.base_exit(_words(page)):
        return "dismiss"
    if (scene == "formation" and any(s.startswith("当前编队") for s in page.info)
            and "快捷编队" in _words(page) and "编队上限" not in _words(page)
            and "back" in page.widgets and not any(RN._IN_RUN.search(w) for w in _words(page))):
        return "dismiss"
    if (scene in {"rogue_lifegame", "rogue_training", "theme_progress", "enemy_intel"}
            or postrun.is_theme_ocr(page)) and "back" in page.widgets:
        return "dismiss"
    if (scene != "login" and not active_battle(page) and (nk != "rogue" or scene == "rogue_main")
            and RN.UI.OVERLAYS.intersection(page.widgets)):
        return "dismiss"
    if nk == "rogue":
        return "takeover"
    if nk == "unknown" and (scene in _BATTLE_SCENES or page.kind == PageKind.BATTLE):
        return "takeover"
    if nk in ("outside", "unknown", "transition") and (scene == "login" or any(
            _LOGIN.search(w) or re.search(r"输入手机号|短信验证码|密码登录|扫码验证|身份验证", w) for w in _words(page))):
        return "login"
    if (nk in {"unknown", "transition"} and page.kind == PageKind.UNKNOWN and scene in ("", "unknown")
            and "menu" in page.widgets and not any(RN._IN_RUN.search(w) for w in _words(page) + page.info)):
        return "outside"
    if nk == "outside" and scene in ("", "unknown") and not (page.widgets or {}).get("back") \
            and not (page.widgets or {}).get("menu"):
        return "unknown"                  # an unrecognised page without the top bar: look, never `goto` from it
    return nk




def active_battle(page: Page) -> bool:
    return page.kind == PageKind.BATTLE or RN.UI.guard(page.scene, _words(page)) == "battle"


def return_target(page: Page) -> Optional[tuple[int, int]]:
    """A visible dismissal or a documented return point. Never selects a node, reward or battle."""
    if page.kind == PageKind.BATTLE or page.scene == "login" or RN.UI.guard(page.scene, _words(page)):
        return None
    widgets = page.widgets or {}
    if "loading" in widgets:
        return None
    if page.scene == "leave_base_confirm" and RN.UI.base_exit(_words(page)) and widgets.get("confirm"):
        return tuple(widgets["confirm"])
    for key in ("close", "cancel"):
        if key in widgets:
            return tuple(widgets[key])
    if widgets.get("confirm"):
        if any(w in {"签到", "每日奖励", "今日配给", "领取成功"} for w in _words(page)) and not any(
                RN.UI.DENY.search(w) or re.search(r"支付|退出|花费", w) for w in _words(page)):
            return tuple(widgets["confirm"])
        return None
    end_card = postrun.parse_end_page(page)
    if end_card:
        return end_card[1]
    if page.kind == PageKind.MAP and any("当前位置@" in s or "地图网格" in s for s in page.info):
        return (89, 38)
    if page.kind == PageKind.TRIVIAL and getattr(page.payload, "kind", None) in {
        TrivialKind.BATTLE_RESULT, TrivialKind.RUN_SUMMARY, TrivialKind.LOOT_DONE,
        TrivialKind.JOINED, TrivialKind.OBTAINED, TrivialKind.EVENT_RESULT, TrivialKind.FLOOR_TITLE}:
        return next((a.xy for a in page.actions if a.kind == ActKind.CONTINUE and a.xy), None) or (640, 600)
    if "back" in widgets:
        return tuple(widgets["back"])
    labels = {"关闭", "取消", "返回首页", "返回终端", "返回主题", "暂时离开", "返回",
              "点击空白处继续", "点击空白区域继续"}
    for t in page.texts:
        if not t.low_conf and (t.t or "").strip() in labels:
            return t.x, t.y
    if page.scene == "got_items" or "获得物资" in _words(page):
        return (640, 650)
    # The daily supply animation can hide the confirmation icon from template matching.
    if page.scene == "unknown" and not widgets and len(page.texts) == 3:
        rows = sorted(page.texts, key=lambda t: t.y)
        if (all(abs(t.x-640) <= 50 and not t.low_conf for t in rows)
                and rows[0].t == "今日配给" and 135 <= rows[0].y <= 175
                and re.fullmatch(r"\d{3,6}",rows[1].t) and 365 <= rows[1].y <= 415
                and rows[2].t == "龙门币" and 425 <= rows[2].y <= 465):
            return (640,640)
    return None


def _vet(script: str, page: Page, nk: str) -> Optional[str]:
    """Verify the specific visible control before sending the next step."""
    if re.fullmatch(r"ready \d{1,2}", script):
        return None
    if navigation_guard(page):
        return "当前页面需要玩家处理"
    if nk == "resync":
        return None if _resync(page) and script == _RESYNC else "只允许确认单按钮重新同步提示"
    if nk == "return_page":
        xy = return_target(page)
        if xy is None or script != f"tap {xy[0]},{xy[1]}; ready 3":
            return "当前帧没有对应的返回或关闭入口"
        if any(abs(x-xy[0]) <= 45 and abs(y-xy[1]) <= 45 for x,y in RN.deny_points(page)):
            return "返回入口与放弃或交易按钮过近"
        return None
    if nk == "login" and (xy := title_start(page)) is not None:
        return None if script == f"tap {xy[0]},{xy[1]}; ready 5" else "此页仅可点击本帧的游戏开始按钮"
    return RN.vet_nav(script, page, nk)


def _list_sig(page: Page) -> tuple:
    return RN._list_sig(page)


def ensure_blackflow(client: Any, log: Callable[[str], None], cancelled: Callable[[], bool], *,
                     max_steps: int = MAX_STEPS, hub_only: bool = False, route_external: bool = False) -> str:
    """Bring the game to the 沉沦者的黑流树海 main page, or confirm the pilot can take over where it is.

    Returns 'already' (on the 黑流树海 main page; nothing sent), 'takeover' (inside a run / battle / settlement the
    pilot handles; nothing sent) or 'arrived' (walked there).  Raises RuntimeError (Chinese, actionable) on any
    failure or on cancel; after a failure nothing more is sent."""
    trail: list[str] = []
    used: dict[str, int] = {}
    prev: Optional[Page] = None
    prev_card: Optional[tuple[int, int]] = None
    stuck_left = False
    last_input = None

    def say(line: str) -> None:
        try:
            log("[入口导航] " + line)
        except Exception:                                 # noqa: BLE001 - a broken UI logger must not move the game
            pass

    def check_cancel(when: str) -> None:
        if cancelled():
            say(f"已取消（{when}），不再发送任何输入")
            raise RuntimeError(f"入口导航已取消（{when}）。已走过: {' → '.join(trail) or '无'}。"
                               "游戏停在当前画面；需要时请手动进入黑流树海主页后再启动。")

    def fail(msg: str, page: Optional[Page] = None) -> RuntimeError:
        where = f"（当前画面 scene={page.scene or '?'}，类型 {page.kind.value}）" if page is not None else ""
        text = (f"导航到「沉沦者的黑流树海」失败: {msg}{where}。已走过: {' → '.join(trail) or '无'}。"
                f"已停止发送输入。请手动操作: {MANUAL_ROUTE}；到达主题主页（看到 开始探索 / 继续探索）后再点启动。")
        say(text)
        return RuntimeError(text)

    def look() -> Page:
        check_cancel("观察画面前")
        try:
            return observe_page(client)
        except Exception as e:                            # noqa: BLE001
            raise fail(f"读取画面失败（{type(e).__name__}: {e}）。请确认 arkd 正在运行、模拟器已连接") from e

    def wait_for_player(reason, waiting):
        log("[等待操作] " + reason + "，画面切换后将自动继续。")
        while True:
            for _ in range(4):
                check_cancel("等待画面切换")
                time.sleep(.25)
            updated = look()
            if not waiting(updated):
                return updated

    page = look()
    for _ in range(max_steps):
        nk = classify(page)
        if nk == "protected" and not hub_only and not trail and _run_ingot_prompt(page):
            nk = "takeover"
        say(f"当前: {nk}（scene={page.scene or '?'}）")
        if nk == "blackflow_main":
            if trail:
                say(f"已进入黑流树海主页（{len(trail)} 步）")
                return "arrived"
            say("已在黑流树海主页，不需要导航")
            return "already"
        if nk != "theme_list":
            prev_card = None
        if nk == "protected":
            if hub_only or route_external:
                page = wait_for_player("请处理账号验证、交易或可能丢失进度的提示",
                                       lambda p: classify(p) == "protected")
                last_input = None
                continue
            raise fail("该页面需要玩家确认，未操作", page)
        if hub_only and active_battle(page):
            page = wait_for_player("请完成当前战斗", active_battle)
            continue
        if nk == "takeover" and not hub_only:
            other = _other_theme_run(page)
            # A battle HUD alone cannot identify this theme. Return via the observed result/map before starting
            # an exploration from a potentially unrelated mission or another theme's unfinished run.
            if route_external and (other or active_battle(page) or page.scene in {"battle_result", "settlement", "battle_report"}):
                return ensure_blackflow(client, log, cancelled, max_steps=max_steps, hub_only=True)
            if other:
                raise fail(f"当前像是在别的主题（{other}）的一局或战斗里；这里不会点任何东西，也不会放弃那局探索", page)
            if trail and not route_external:
                raise fail("导航途中到了一个局内 / 结算页面，不是主题主页（不再点任何东西）", page)
            say("已在局内 / 战斗 / 结算画面：不发送输入，交给 pilot 接管"
                + ("（战斗画面看不出主题，若不是黑流树海的战斗请取消）" if (page.scene or "") in _BATTLE_SCENES
                   or page.kind == PageKind.BATTLE else ""))
            return "takeover"
        script, what = None, ""
        return_xy = return_target(page) if nk in ("takeover", "unknown", "transition", "dismiss") else None
        if nk == "outside" and ("close" in page.widgets or "cancel" in page.widgets
                                or "confirm" in page.widgets or page.scene == "got_items"):
            return_xy = return_target(page)
        if nk == "resync":
            script, what = _RESYNC, "resync"
        elif return_xy:
            nk = what = "return_page"
            script = f"tap {return_xy[0]},{return_xy[1]}; ready 3"
        elif nk == "takeover" and hub_only:
            page = wait_for_player("本页需要游戏内操作，请完成当前选择或返回地图",
                lambda p: classify(p) == "takeover" and not active_battle(p) and return_target(p) is None)
            continue
        elif nk == "loading":
            script, what = "ready 2", "loading"
        elif nk == "login":
            xy = title_start(page)
            if xy is not None:
                script, what = f"tap {xy[0]},{xy[1]}; ready 5", "start_title"
            elif {"网络检测", "清除缓存"}.issubset(_words(page)):
                script, what = "ready 1", "wait"
            elif hub_only or route_external:
                page = wait_for_player("请完成账号登录", lambda p: classify(p) == "login" and title_start(p) is None)
                continue
            else:
                raise fail("登录或账号页面没有可核实的游戏开始按钮；请完成登录后继续", page)
        elif nk == "other_main":
            script, what = "back; ready 3", "back"
        elif nk == "theme_list":
            card = PF.blackflow_card(page)
            if card is not None:
                entry = card[0]
                if prev_card is not None and abs(entry[0] - prev_card[0]) <= STABLE_PX \
                        and abs(entry[1] - prev_card[1]) <= STABLE_PX:
                    script, what = f"tap {entry[0]},{entry[1]}; ready 5", "enter"
                else:
                    script, what = "ready 1", "settle"    # the list may still be gliding: look again
                prev_card = entry
            else:
                prev_card = None
                if prev is not None and trail and trail[-1].startswith("drag_left") and _list_sig(prev) == _list_sig(page):
                    stuck_left = True                     # the list did not move: that end is reached
                if not stuck_left and used.get("drag_left", 0) < BUDGET["drag_left"]:
                    script, what = RN.THEME_DRAG_LEFT + "; ready 2", "drag_left"
                else:
                    script, what = RN.THEME_DRAG_RIGHT + "; ready 2", "drag_right"
        elif nk == "terminal":
            try:
                script, what = RN.terminal_command(page)
            except ValueError:
                # The terminal shell can arrive a frame before its controls.
                script, what = "ready 1", "wait"
        elif nk == "outside":
            script, what = RN.GOTO_TERMINAL, "goto"
        else:                                             # transition / main_unknown / unknown: look again
            script, what = "ready 3", "wait"

        if not script.startswith("ready ") and what not in {"drag_left", "drag_right"}:
            stamp = (page.scene, page.kind, tuple(sorted(page.widgets)), tuple(_words(page)[:12]), script)
            if last_input == stamp:
                script, what = "ready 1", "unchanged"
            else:
                last_input = stamp
        for k in ("wait", "settle", "unchanged"):
            if what != k:
                used[k] = 0
        used[what] = used.get(what, 0) + 1
        if used[what] > BUDGET[what]:
            if (hub_only or route_external) and what in ("wait", "unchanged", "return_page", "goto"):
                old = (page.scene, page.kind, tuple(sorted(page.widgets)), tuple(_words(page)[:8]))
                page = wait_for_player("当前页面没有可确认的前进操作，请关闭遮挡或返回上一层",
                    lambda p: (p.scene, p.kind, tuple(sorted(p.widgets)), tuple(_words(p)[:8])) == old)
                used[what] = 0
                last_input = None
                continue
            hint = "画面一直认不出" if what == "wait" else f"「{what}」已经做了 {BUDGET[what]} 次还没到"
            raise fail(hint, page)
        why = _vet(script, page, nk)
        if why:
            raise fail(f"安全检查拒绝 `{script}`: {why}", page)
        check_cancel(f"发送 `{script}` 前")
        trail.append(f"{what}({nk})")
        say(f"{nk} → `{script}`")
        try:
            res = client.run(script)
        except Exception as e:                            # noqa: BLE001
            raise fail(f"`{script}` 发送失败（{type(e).__name__}: {e}）。请确认 arkd 正在运行", page) from e
        if res is not None and not getattr(res, "ok", True):
            reason = getattr(getattr(res, "fail", None), "reason", "") or ""
            trail[-1] += "[FAIL]"
            say(f"ark 报告失败: {str(reason)[:120]}；看下一帧再决定")
        prev = page
        page = look()
    raise fail(f"{max_steps} 步还没到黑流树海主页", page)


__all__ = ["ensure_blackflow", "observe_page", "classify", "MAX_STEPS", "BUDGET", "MANUAL_ROUTE"]

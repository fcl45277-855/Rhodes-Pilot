"""Out-of-run navigation: from the login screen (or wherever the game is) to the 黑流树海 theme main page.

`plan(scene, words, info, widgets)` looks at ONE screen and says what the next step is; arkd's `goto rogue` carries
the steps out (and `goto rogue plan` only prints the step: read-only).  The route:

  login title (START) → 开始唤醒 → loading / "正在尝试与RhodesIsland™取得神经连接" (wait) → announcement / sign-in /
  reward popups (close, tap blank) → home → `goto terminal` → 集成战略 → [another theme's main page → back → theme
  list → 沉沦者的黑流树海 → 进入主题] → rogue_main with 主题=沉沦者的黑流树海

Rules it keeps: it never acts inside a run or a battle; every tap is on a word / widget of the frame it is looking at
(or a fixed "tap blank" point on a reward page); nothing within 60 px of 放弃 / 投资 / 开始探索 / 继续探索 / 开始行动 /
购买 / 兑换 / 寻访 is tapped; no account or password field is ever touched (开始唤醒 uses the session already logged in).
The theme-list part follows the Maa-Agent pilot's rognav (live 11-11): 集成战略 opens the theme viewed last.
"""
import re

IN_RUN_SCENES = {"rogue_run", "rogue_recruit", "in_battle", "battle_paused", "battle_menu", "stage_loading", "battle_failed", "formation"}
IN_RUN_WORDS = re.compile(r"目标生命|指挥等级|行动力|步骤/位置")
DENY = re.compile(r"放弃|投资|开始探索|继续探索|开始行动|开始突袭|购买|兑换|寻访|至纯源石|合成玉|充值")
LOADING = re.compile(r"神经连接|正在尝试|正在加载|加载中|Loading|LOADING|正在更新|获取更新|更新资源|资源下载|正在释放|登录中|正在登录|提交反馈")
BLACKFLOW = re.compile(r"黑流|沉沦者|沉仑者")
CARD_TITLE = re.compile(r"黑流树海|沉[沦仑伦论]者的?黑流")
BLANK = (640, 650)
TAB_NODE = "Roguelike@IntegratedStrategies"
TAB_SCRIPT = f"tap @{TAB_NODE}; ready 3"
OVERLAYS = {"close", "confirm", "cancel", "loading"}
ACTIVE = {"in_battle", "battle", "battle_menu", "battle_paused", "stage_loading"}
ACCOUNT = re.compile(r"短信验证|输入验证码|密码登录|扫码登录|身份验证|实名认证|请输入手机号|切换账号|账号密码|滑块验证|安全验证|账号注销")
PROTECTED = re.compile(r"确认支付|确认购买|是否购买|订单支付|确认充值|确认兑换|确认消耗|是否消耗|确认花费|是否花费|"
                       r"放弃.{0,5}(?:行动|探索|作战|任务|编辑|修改|更改)[？?吗]|未保存|尚未保存|将不会保存|不保存|"
                       r"退出游戏|是否退出|登出账号|用户协议|隐私政策|同意并继续|下载资源包|立即更新")


def guard(scene, texts):
    """What needs a human even when controls behind a dialog still match."""
    joined = "".join(t.strip().replace(" ", "") for t in texts)
    if scene in ACTIVE or re.search(r"剩余可放置角色|暂停中|放弃行动|放弃作战|继续战斗", joined):
        return "battle"
    if ACCOUNT.search(joined):
        return "account"
    if PROTECTED.search(joined):
        return "protected"
    return None


def base_exit(texts):
    return any(re.fullmatch(r"(?:是否)?(?:确认|确定)?(?:要)?离开罗德岛基建(?:吗)?[?？]?", t.replace(" ", ""))
               for t in [*texts, "".join(texts)])


def in_tab_area(x, y):
    # MAA's IntegratedStrategies search region at 1280 x 720.
    return 760 <= x < 1030 and 606 <= y < 720


def terminal_target(anchors, widgets):
    """Choose one terminal control shared by arkd, the CLI pilot and the desktop.

    Anchors are (text, centre_x, centre_y, reliable). A template hit is valid
    only on this frame. An absent tab never implies a default coordinate.
    """
    if OVERLAYS.intersection(widgets) or guard("terminal", [a[0] for a in anchors]):
        return None
    good = [(t.strip(), x, y) for t, x, y, ok in anchors if ok and 0 < x < 1280]
    for label, candidates in (
        ("card", [(x, y) for t, x, y in good if t == "集成战略" and 400 <= y < 600]),
        ("card", [(x, y) for t, x, y in good if t == "集成战略" and 80 <= y < 400]),
        ("card", [(x, y) for t, x, y in good if t in ("沉沦者的黑流树海", "黑流树海")
                  and 125 <= y <= 350 and (x >= 850 or x < 440)]),
        ("tab", [(x, y) for t, x, y in good if t == "长期探索" and in_tab_area(x, y)]),
    ):
        if candidates:
            return (label, candidates[0]) if len(set(candidates)) == 1 else None
    icon = widgets.get("explore_tab")
    if icon and in_tab_area(*icon):
        return "icon", tuple(icon)
    return None


def anchors(words):
    return [(w["t"], *_c(w), w.get("s", 1.) >= .8) for w in words]


def matched_icon(engine, frame, name):
    """An optional icon must really be a visual match. Ignore unconditional MAA actions."""
    try:
        node = engine.nodes.get(name)
        if isinstance(node, dict) and (node.get("algorithm", "MatchTemplate") != "MatchTemplate"
                                       or node.get("action") == "ClickRect" or node.get("rectMove")):
            return None
        hit = engine.node_hit(name, frame)
        return tuple(hit[:2]) if hit else None
    except Exception:  # templates vary between MAA releases
        return None


def home_terminal(engine, frame, words):
    """On a verified home page, prefer the terminal title. Some themes hide it."""
    if guard("home", [w["t"] for w in words]):
        return None
    hits = {(x, y) for t, x, y, ok in anchors(words)
            if ok and t.strip() == "终端" and 700 <= x < 1160 and 55 <= y < 320}
    if len(hits) > 1:
        return None
    if hits:
        xy = hits.pop()
    else:
        xy = matched_icon(engine, frame, "TerminalDefault")
        if not xy or not (844 <= xy[0] < 1112 and 58 <= xy[1] < 330):
            return None
    return None if _near_deny(words, *xy) else xy


def scene_from_icons(engine, frame, words):
    """Use two independent MAA clues when OCR cannot name the page."""
    text = [w["t"] for w in words]
    if (not text or guard("unknown", text) or IN_RUN_WORDS.search("".join(text))
            or any(re.search("招募券|编队上限|开始行动|开始探索|零件箱|进入主题|继续探索|账号管理", s) for s in text)):
        return None
    if matched_icon(engine, frame, "StartAtHome") and home_terminal(engine, frame, words):
        return "home"
    stage = matched_icon(engine, frame, "GoTerminalStopflag")
    if stage and 400 <= stage[0] < 602 and stage[1] >= 600:
        if tab_icon(engine, frame, words, {}) or terminal_target(anchors(words), {}):
            return "terminal"
    return None


def tab_icon(engine, frame, words, widgets):
    """Only inspect the small MAA ROI when no unambiguous text was available."""
    points = anchors(words)
    if (OVERLAYS.intersection(widgets) or guard("terminal", [a[0] for a in points])
            or terminal_target(points, widgets)):
        return None
    hit = matched_icon(engine, frame, TAB_NODE)
    if hit and in_tab_area(*hit) and not _near_deny(words, *hit):
        return hit
    return None


def _c(d):
    return int(d["x"] + d["w"] / 2), int(d["y"] + d["h"] / 2)


def _near_deny(words, x, y, r=60):
    return any(DENY.search(d["t"]) and abs(_c(d)[0] - x) <= r + d["w"] / 2 and abs(_c(d)[1] - y) <= r for d in words)


def theme_of(info):
    for ln in info or []:
        m = re.search(r"主题=([^|]+)", ln)
        if m:
            return m.group(1).strip()
    return None


def plan(scene, words, info=None, widgets=None):
    """-> (action, arg, why).  action: done | fail | tap (x, y) | wait seconds | goto <dest> | back | drag "x1,y1 x2,y2"."""
    widgets = widgets or {}
    scene = scene or "unknown"
    texts = [d["t"] for d in words]
    joined = " ".join(texts)
    has = lambda pat: next((d for d in words if re.search(pat, d["t"])), None)
    block = guard(scene, texts)
    if block:
        return "fail", None, f"需玩家处理 ({block})，不点击背景按钮"
    if scene == "loading" or "loading" in widgets:
        return "wait", 1.5, "等待加载完成"
    if scene == "leave_base_confirm" and base_exit(texts) and widgets.get("confirm"):
        return "tap", widgets["confirm"], "确认离开基建，回到主导航"
    if scene not in IN_RUN_SCENES and scene != "login" and (not scene.startswith("rogue") or scene == "rogue_main"):
        for key in ("close", "cancel"):
            if widgets.get(key) and not _near_deny(words, *widgets[key]):
                return "tap", widgets[key], "收起遮挡当前页面的弹窗"
        if widgets.get("confirm"):
            if has(r"^(今日配给|签到|已领取|领取成功|每日奖励)$") and not DENY.search(joined):
                return "tap", widgets["confirm"], "收起签到奖励"
            return "fail", None, "未能确认弹窗用途，请玩家处理"

    # ---- there already / in a run
    if scene == "rogue_main":
        th = theme_of(info)
        if th and BLACKFLOW.search(th):
            return "done", None, f"已在黑流树海主页(主题={th})"
        if th:
            if widgets.get("back"):
                return "back", widgets["back"], f"现在是别的主题({th}): 返回到主题列表"
            return "fail", None, f"在别的主题({th})的主页, 没找到返回键"
        return "wait", 1.5, "肉鸽主页还没读出主题名"
    if scene == "enemy_intel" and widgets.get("back") and not OVERLAYS.intersection(widgets):
        return "back", widgets["back"], "收起敌方情报，核对下层页面"
    if (scene == "formation" and any(line.startswith("当前编队") for line in info or ())
            and "编队上限" not in joined and "快捷编队" in joined and widgets.get("back")
            and not OVERLAYS.intersection(widgets) and not IN_RUN_WORDS.search(joined)):
        return "back", widgets["back"], "离开普通关编队，不开始行动"
    if scene in IN_RUN_SCENES or (IN_RUN_WORDS.search(joined) and scene != "home"):
        return "fail", None, f"现在在一局探索 / 战斗里(scene={scene}): goto rogue 只在局外用, 没有动任何东西"

    # ---- the theme list of 集成战略: one card per theme, 进入主题 at the right of each title
    enters = [d for d in words if "进入主题" in d["t"] and d.get("s", 1) >= .8
              and 600 <= _c(d)[1] <= 690]
    if len(enters) >= 1 and scene not in ("home", "terminal"):
        # The top description can name the highlighted theme even while a
        # different card is visible below. Pair only title and button rows.
        title = next((d for d in words if CARD_TITLE.search(d["t"]) and "进入" not in d["t"]
                      and _c(d)[1] >= 450 and d.get("s", 1) >= .8), None)
        if title is not None:
            tx, ty = _c(title)
            # the button sits under the card, about 174 px right of and 70 px below the title (rec rogue5/210-211)
            btn = min((d for d in enters if 84 <= _c(d)[0] - tx <= 264 and 35 <= _c(d)[1] - ty <= 120),
                      key=lambda d: abs(_c(d)[0] - tx - 174), default=None)
            if btn is not None and not _near_deny(words, *_c(btn)):
                return "tap", _c(btn), f"主题列表: 进入 {title['t']}"
            return "wait", 1.0, "主题列表: 看到了黑流树海的标题, 它的“进入主题”还没读到(列表在动?)"
        return "drag", "1200,500 200,500", "主题列表: 这一屏没有黑流树海, 向左拖"

    # ---- terminal: 集成战略 (the TO-DO card on the first tab, or the card of the 长期探索 tab)
    if scene == "terminal":
        target = terminal_target(anchors(words), widgets)
        if not target or _near_deny(words, *target[1]):
            return "fail", None, "终端未找到可核实的集成战略卡片或长期探索页签"
        kind, xy = target
        return "tap", xy, {"card": "进入集成战略", "tab": "切换到长期探索", "icon": "按 MAA 图标切换到长期探索"}[kind]
    if scene in ("home", "quick_menu"):
        return "goto", "terminal", "首页 → 终端"

    # ---- start-up: title page, 开始唤醒, loading
    wake = has(r"开始唤醒")
    if (scene == "login" and wake is not None and wake.get("s", 1.) >= .8 and "账号管理" in texts
            and 410 <= _c(wake)[0] <= 870 and 400 <= _c(wake)[1] <= 710 and not _near_deny(words, *_c(wake))):
        return "tap", _c(wake), "登录页: 开始唤醒(用已登录的账号, 不碰账号管理)"
    start = next((d for d in words if d["t"].upper().replace(" ", "") == "START" and _c(d)[1] > 560), None)
    if (scene == "login" and start is not None and start.get("s", 1.) >= .8
            and 410 <= _c(start)[0] <= 870 and {"网络检测", "清除缓存"}.issubset(texts)):
        return "tap", _c(start), "标题页: START"
    if scene in ("loading",) or LOADING.search(joined) or not words:
        return "wait", 2.0, "加载中" + (f"({next((t for t in texts if LOADING.search(t)), '')[:24]})" if words else "(黑屏 / 过场)")

    # ---- popups on the way to the home screen
    if scene in ("got_items", "settlement", "battle_report") or has(r"^获得物资$"):
        return "tap", BLANK, "获得物资 / 结算: 点空白继续"
    blank = has(r"点击(空白|任意)|点击屏幕|轻触(屏幕|任意)")
    if blank is not None:
        return "tap", BLANK, f"{blank['t'][:16]}: 点空白继续"
    if scene == "login":
        return "wait", 2.0, "登录页还没出现 开始唤醒 / START"
    if widgets.get("back") or widgets.get("menu"):
        return "goto", "terminal", f"别的页面(scene={scene}) → 终端"
    return "wait", 1.5, f"没认出这一页(scene={scene}, {len(words)}个词): 等一下再看"

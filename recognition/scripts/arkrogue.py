"""`rogue` — one call per decision for an AI playing Integrated Strategies (黑流树海).

    ark rogue          look at the screen; click through pages that need no decision (story / result pages,
                       animations, SKIP, floor title cards, "obtained X" cards, loading); stop at the first page that
                       needs a decision and print STATE + a numbered ACTIONS menu
    ark 'rogue 3'      run action 3 of the last menu (every action is a complete click sequence, confirms and
                       animation skips included), then continue as `ark rogue` until the next decision

Same idea as MAA's roguelike engine (recognise page -> page handler -> act), except the handler only
*describes* the page and lists the legal moves; the AI decides.  Battles are never touched: on the squad page the
menu ends at 开始行动, and in battle it only reports (the user plays battles).

Offline (`load <img>; rogue`) or with `dry` nothing is clicked: the trivial-page step is only reported.
"""
import re
import time

import arkinfo

# pages that need no decision: (pattern on any info line, ark script that moves past it)
TRIVIAL = [
    (r"^事件引子/结果页", "tap 640,600"),
    (r"^进入新层", "wait 行动力 15"),
    (r"^(干员登场动画|招募动画|动画中|培育动画)", "skip|tap 640,600"),
    (r"加入了队伍", "skip|tap 640,600"),
    (r"^获得(加工品|收藏品|种子)", "tap 640,600"),
    (r"^培育收获", "tap 640,642"),
    (r"^收获培育成果", "tap 640,592"),                       # run start (开局希望+1 / 源石锭+5 cards): ✓ under the card
    (r"^战利品已全部领取", "tap 640,518"),
    (r"^作战结算", "tap 640,600"),
    (r"^(特勤经验转化|肉鸽结算)", "tap 640,600"),
    (r"^本次探索结算页", "tap 640,600"),
    (r"^(关卡加载中|加载中)", "ready 15|sleep 1.5"),         # (sleep: an arkd started before `ready` existed)
    (r"^地图画面没读出节点", "ready 4|sleep 1"),
    (r"^物品说明卡", "tap 646,549"),
    (r"^获得物资", "tap 640,640|sleep 0.8"),
    (r"^干员招募展示页", "tap 640,650|sleep 0.8"),
    (r"^片尾结束页", "tap 638,624|sleep 1"),
]
BATTLE_SCENES = ("in_battle", "battle_paused")
XY = re.compile(r"([^\s|:：@]{1,24}?)@(\d{2,4}),(\d{2,4})")


def _slot(e, name):
    """Engine attribute for rogue state.  arkd is shared by several sessions: offline `load` tests keep their own
    menu/cache so they can never replace the live session's menu (whose `rogue N` would then click a test frame)."""
    return name + ("_offline" if (e.frozen is not None or e.dry) else "")


def _run(r, script):
    """Run 'a; b; c' through the runner; 'x|y' tries x and falls back to y."""
    for step in [s.strip() for s in script.split(";") if s.strip()]:
        alts = step.split("|")
        for k, alt in enumerate(alts):
            try:
                r.step(alt)
                break
            except Exception:
                if k == len(alts) - 1:
                    raise


def _ready(r, max_s=8.0, fresh=False):
    """Wait for the page the last tap opened (arkd `ready`): no fixed sleeps anywhere in `rogue`."""
    if fresh:
        r.e.pre_tap = None                               # nothing was tapped: just wait for a still, non-transition frame
    wait = getattr(r, "wait_ready", None)
    if wait is None:                                     # an arkd started before `ready` existed: old behaviour
        r.e.settle()
        return 0.0, "settle(旧arkd)"
    return wait(max_s)


def _look(r):
    e = r.e
    frame, words = e.screen(fresh=True)
    scene = e.scene(frame, words)
    return frame, words, scene, arkinfo.info(e, frame, words, scene)


def _trivial(info):
    for line in info:
        for pat, script in TRIVIAL:
            if re.search(pat, line):
                return line.split("|")[0].strip()[:40], script
    return None


def _actions(scene, info):
    """Numbered moves for a decision page, built from the `# info:` lines (they carry every tap target)."""
    acts, seen, taken = [], set(), set()

    def add(label, script, key=None):
        k = key or script
        if k not in seen:
            seen.add(k)
            acts.append((label, script))

    text = "\n".join(info)
    for line in info:
        if line.startswith("不期而遇事件="):
            for m in re.finditer(r"选项(\d+) ([^|@]+?)@(\d+,\d+)", line):
                add(f"选 {m.group(2).strip()[:60]}", f"choose {m.group(1)}")
                taken.add(m.group(3))
        elif line.startswith("已选中一个选项"):
            m = re.search(r"tap (\d+),(\d+)", line)
            if m:
                add("确认已选中的选项", f"tap {m.group(1)},{m.group(2)}")
        elif line.startswith("节点(名字"):
            for m in re.finditer(r"(\S+?)@(\d+),(\d+)\[([^\]]*)\]\((\d+)步:([^)]*)\)", line):
                if int(m.group(5)) <= 6:
                    add(f"走到 {m.group(1)} [{m.group(4)}] {m.group(5)}步", f"move {m.group(2)},{m.group(3)}", key=f"node{m.group(2)},{m.group(3)}")
        elif line.startswith("去最近的"):
            m = re.search(r"去最近的(\S+?)\((\d+)步\): (?:先 )?move (\d+),(\d+)", line)
            if m:
                add(f"朝{m.group(1)}走(全程{m.group(2)}步)", f"move {m.group(3)},{m.group(4)}")
        elif line.startswith("已选节点"):
            m = re.search(r"\| ([^|]*?前往)\(行动力([^)]*)\)@(\d+),(\d+)", line)
            if m:
                add(f"{m.group(1)}(行动力{m.group(2)}) 进入所选节点", f"tap {m.group(3)},{m.group(4)}")
        elif line.startswith("收藏品列表"):              # a read-only sheet over the map: the only thing to do is close it
            m = re.search(r"收起@(\d+),(\d+)", line)
            add("收起收藏品列表(回到下面的页面)", f"tap {m.group(1)},{m.group(2)}" if m else "tap 178,680")
            if "多于9个" in line:
                add("列表往下翻一屏(收藏品多于 9 个时)", "drag 640,540 640,300")
        elif line.startswith("应急雇佣"):                # hire cards: `名字 4锭@x,y(已有1名同类干员)` — name the operator
            for m in re.finditer(r"([^|:]+?) (\d+锭|价格[^@|]*)@(\d+),(\d+)(\([^)|]*\))?", line.split(": ", 1)[-1]):
                add(f"选 {m.group(1).strip()} ({m.group(2)}){m.group(5) or ''} → 之后点 雇佣", f"tap {m.group(3)},{m.group(4)}")
        elif line.startswith("商店="):
            sell = "售卖页" in line
            for m in re.finditer(r"([^|:]+?) (卖出\+)?(\d+)锭@(\d+),(\d+)", line):
                name = m.group(1).strip()
                if sell:
                    add(f"卖 {name} +{m.group(3)}锭", f"tap {m.group(4)},{m.group(5)}; wait 确认出售 3; tap 确认出售")
                else:
                    add(f"买 {name} {m.group(3)}锭", f"tap {m.group(4)},{m.group(5)}; wait 确认购买 3; tap 确认购买")
        elif line.startswith(("购买确认弹窗", "出售确认弹窗", "刷新商品确认弹窗", "跳过剧情确认框", "结局片尾")):
            for m in XY.finditer(line):
                add(m.group(1), f"tap {m.group(2)},{m.group(3)}")
        elif line.startswith("可招募") or "| 可招募:" in line:
            for m in re.finditer(r"([^|:]+?) 希望(\d+|\?)(✗希望不足)?@(\d+),(\d+)", line):
                if not m.group(3):
                    add(f"招募 {m.group(1).strip()} (希望{m.group(2)})",
                        f"tap {m.group(4)},{m.group(5)}; tap 确认招募; wait SKIP 8; skip|tap 640,600; tap? 640,600")
        elif line.startswith("战利品:"):
            for m in re.finditer(r"([^|]+?) → (收下|选择)@(\d+),(\d+)", line):
                add(f"{m.group(2)} {m.group(1).strip()[:40]}", f"tap {m.group(3)},{m.group(4)}")
        elif re.match(r"^\d选1", line):                    # "A 或是 B": exactly one can be taken
            body = line.split(": ", 1)[1].split(" | ")[0]
            for m in re.finditer(r"(?:^| 或 )(.+?) → (收下|获得|选择)@(\d+),(\d+)", body):
                add(f"只拿 {m.group(1).strip()[:50]} (另一个就没了)", f"tap {m.group(3)},{m.group(4)}")
        elif line.startswith("选项:"):
            for m in re.finditer(r"([^\s|:]+)@(\d+),(\d+)", line.split("|")[0]):
                # the ✓ sits under "你确定要这么做？" (centre ~638,596 on 选择支援); the template alone missed it live (11-10)
                add(f"选卡 {m.group(1)}", f"tap {m.group(2)},{m.group(3)}; wait 确定要这么做 3; tap @肉鸽确认|tap 638,596")
        elif line.startswith("零件箱") and "@" in line:
            body = line.split(": ", 1)[1] if ": " in line else line     # drop the "零件箱 11/10" header
            for m in re.finditer(r"(?:^|\| )([^|:]+?)(?:\(估价(\d+)\))?(?:: [^@|]*)?@(\d+),(\d+)", body):
                name = m.group(1).strip()
                if name and name not in ("排序", "关闭") and "收起" not in name and int(m.group(4)) > 150:
                    add(f"丢弃 {name}", f"tap {m.group(3)},{m.group(4)}; wait 丢弃 3; tap 丢弃; tap? 确认", key=f"drop{m.group(3)},{m.group(4)}")
        elif line.startswith("本页节点"):                 # 生命游戏: the tree's nodes carry no text, only places
            for grp in line.split(": ", 1)[1].split(" | ")[0].split("; ") if ": " in line else []:
                pass
            for m in re.finditer(r"(已点亮|可买|前置已亮可买|前置已亮|前置未亮)[^:：]*[:：]((?: ?\d+,\d+)+)", line):
                if m.group(1) == "已点亮":
                    continue
                for xy in re.findall(r"\d+,\d+", m.group(2))[:10]:
                    add(f"看节点 {xy} ({m.group(1)}) → 面板写名字/效果/花费", f"tap {xy}; ready 2", key=f"lg{xy}")
        elif line.startswith("肉鸽编队"):
            for m in re.finditer(r"([^|:]+?)@(\d+),(\d+)", line):
                add(f"点成员 {m.group(1).strip()} (换技能/移出)", f"tap {m.group(2)},{m.group(3)}")
    # whatever else carries a tap target (buttons, tabs, popups): generic taps, battle start last and flagged;
    # a point already used by an action above (an item, an option, a node) is not offered again
    used = {m.group(0) for _, s in acts for m in re.finditer(r"\d+,\d+", s)} | taken
    t = _trivial(info)
    if t:                                                # a page that only needs "continue" (shown when offline/stuck)
        add(f"继续({t[0]})", t[1].split("|")[-1] if "|" in t[1] else t[1])
    for m in XY.finditer(text):
        label, x, y = m.group(1).strip(), m.group(2), m.group(3)
        if label in ("当前位置",) or label.startswith(("当前位置", "地图节点")) or f"{x},{y}" in used:
            continue
        if "开始行动" in label:
            add("开始行动 → 进战斗(之后交给用户打)", f"tap {x},{y}", key="start")
            continue
        if label in ("开始探索", "继续探索"):           # the theme page swallows a tap during its entrance animation
            add(f"点 {label}", f"ready 3; tap {x},{y}; ready 5; tap? {label}", key=f"xy{x},{y}")
            continue
        add(f"点 {label}", f"tap {x},{y}", key=f"xy{x},{y}")
    # an event's fight is waiting on the node we stand on: that is the thing to do — first in the list, and no
    # "walk to …" offers next to it (the 出发前往 button would otherwise sit at number 7 behind six moves)
    ev = next((ln for ln in info if ln.startswith("⚠当前节点有一场事件带出来的战斗")), None)
    if ev:
        m = re.search(r"出发前往@(\d+),(\d+)", ev)
        what = ev.split(": ", 1)[1].split(" | ")[0] if ": " in ev else "事件战斗"
        acts = [(l, sc) for l, sc in acts if not sc.startswith("move ") and "前往" not in l]
        if m:
            acts.insert(0, (f"打这场事件战斗({what}): 点 出发前往 → 进编队", f"tap {m.group(1)},{m.group(2)}"))
    return acts


# ---------------------------------------------------------------------------------------------------------------
# Map: read every node's detail panel once per floor (tap = select only, no movement) and keep it, keyed by the
# node's lattice offset from the player.  After any move the cache is re-anchored by matching node labels, so walking
# or flying with a 加工品 keeps it valid; nodes not read yet are scouted on the next look.
# ---------------------------------------------------------------------------------------------------------------
def _floor(info):
    m = re.search(r"步骤/位置=([^|(]+)\((第\d层)\)", " ".join(info))
    return m.group(2) + m.group(1).strip() if m else None


def _reanchor(cache, model):
    """Shift cached (i, j) keys so they line up with the current model's labels; returns False if no shift fits."""
    now = {n["ij"]: n["label"] for n in model["nodes"] if n["label"] not in ("空节点", "未知节点") and not n["label"].startswith("当前位置")}
    old = {k: v["label"] for k, v in cache["nodes"].items()}
    if not old or not now:
        return True
    best, best_n = None, 0
    for di in range(-8, 9):
        for dj in range(-8, 9):
            n = sum(1 for (i, j), lab in old.items() if now.get((i - di, j - dj)) == lab)
            if n > best_n:
                best, best_n = (di, dj), n
    if best is None or best_n < min(3, len(old)):
        return False
    di, dj = best
    if best != (0, 0):
        cache["nodes"] = {(i - di, j - dj): v for (i, j), v in cache["nodes"].items()}
    return True


def map_details(r, info, scout=True, limit=12):
    """Detail of every labelled node in view: {(i, j): {...}} (cached per floor; unread nodes are scouted)."""
    import arkflow
    e = r.e
    floor = _floor(info)
    cache = getattr(e, _slot(e, "rogue_map_cache"), None)
    if not cache or cache.get("floor") != floor:
        cache = {"floor": floor, "nodes": {}}
        setattr(e, _slot(e, "rogue_map_cache"), cache)
    frame, words, model = arkflow.rogue_on_map(r)
    if model is None:
        return cache, None
    if not _reanchor(cache, model):
        cache["nodes"] = {}                            # could not line the old reads up: start over on this floor
    todo = [n for n in model["nodes"] if n["label"] not in ("空节点",) and not n["label"].startswith("当前位置")
            and n["ij"] not in cache["nodes"]][:limit]
    pending_fight = any("出发前往" in d["t"] and d["x"] > 1000 for d in words)   # an event's fight waits on this node
    if scout and todo and e.frozen is None and not e.dry and not pending_fight:
        # the shared reader: finds each node again after the map slides (a panel open = ~150 px left), accepts a
        # panel only when it is that node's, and closes the last panel so the menu's coordinates stay valid
        for n, info_p, _why, _at in arkflow.scout_collect(r, todo, close=True):
            if info_p and (info_p["name"] or info_p["kind"]):
                cache["nodes"][n["ij"]] = {"label": n["label"], "kind": info_p["kind"] or "", "name": info_p["name"] or "",
                                           "desc": info_p["desc"] or "", "reach": bool(info_p["go"])}
        e.dirty = True
    return cache, model


def _map_lines(cache, model):
    out = []
    if model is None:
        return out
    byij = {n["ij"]: n for n in model["nodes"]}
    rows = []
    for ij, d in sorted(cache["nodes"].items(), key=lambda kv: (byij.get(kv[0], {}).get("steps") or 99)):
        n = byij.get(ij)
        if n is None:
            continue
        name = arkinfo.fix_node(d["name"]) if d["name"] else ""
        title = "·".join(x for x in (d["kind"], name) if x) or d["label"]
        brief = ""
        if d["name"] in arkinfo._battle_data()["stages"]:
            b = arkinfo.stage_brief(d["name"], d["kind"])
            m = re.search(r"敌人约(\d+)(?: \| 精英/BOSS: ([^|]+))?", b)
            if m:
                brief = f" [敌{m.group(1)}" + (f", {m.group(2).strip()}" if m.group(2) else "") + "]"
        steps = f"{n['steps']}步" if n.get("steps") else "到不了"
        rows.append(f"{title}@{n['x']},{n['y']}[{n['rel']}]({steps}){brief}" + (f": {d['desc'][:36]}" if d["desc"] else ""))
    if rows:
        out.append(f"节点详情({cache['floor']}, 已读{len(cache['nodes'])}个): " + " | ".join(rows))
    return out


def _state(r, scene, info, skipped):
    e = r.e
    hud = next((l for l in info if l.startswith("步骤/位置")), "")
    body = [l for l in info if l is not hud and not l.startswith(("走法:", "节点是无字图标", "选择: `choose"))]
    r.say(f"STATE scene={scene}" + (f" | {hud}" if hud else "") + (f" | 已自动跳过: {' → '.join(skipped)}" if skipped else ""))
    for l in body:
        r.say("  " + (l if len(l) <= 420 else l[:420] + " …"))
    if scene in BATTLE_SCENES:
        setattr(e, _slot(e, "rogue_actions"), [])
        r.say("ACTIONS: (战斗中由用户操作; 结束后再 `ark rogue`; 等结束: ark 'wait 成功通过|行动失败|作战结算 3600')")
        return
    acts = _actions(scene, info)
    setattr(e, _slot(e, "rogue_actions"), acts)
    if not acts:
        r.say("ACTIONS: (没认出可做的事: 用 `ark see` 看原始文字)")
        return
    r.say("ACTIONS (`ark 'rogue N'` 执行):")
    for i, (label, script) in enumerate(acts, 1):
        r.say(f"  {i}. {label}    [{script}]")


def rogue_flow(r, args):
    e = r.e
    offline = e.frozen is not None or e.dry
    if args and args[0].isdigit():
        acts = getattr(e, _slot(e, "rogue_actions"), None) or []
        n = int(args[0])
        if not 1 <= n <= len(acts):
            from arkflow import FlowFail
            raise FlowFail(f"no action {n}: run `ark rogue` first ({len(acts)} actions known)")
        label, script = acts[n - 1]
        if offline:
            r.say(f"(离线/预演: 会执行 {label}: {script})")
        else:
            r.say(f"do {n}: {label}")
            _run(r, script)
            if "开始行动" not in label:                  # a battle never stands still: don't wait for it
                ms, why = _ready(r)
                r.say(f"  (页面就绪: {why} {ms:.0f}ms)")
    skipped, last = [], None
    scene, info = None, []
    retried = False
    for _ in range(12):
        frame, words, scene, info = _look(r)
        if scene in BATTLE_SCENES:
            break
        if not offline and not retried and scene == "unknown" and not info:
            retried = True                               # a transition frame: give the page one more wait
            _ready(r, 5.0, fresh=True)
            continue
        t = _trivial(info)
        if t is None:
            break
        if offline:
            skipped.append(f"{t[0]}(离线不点: {t[1]})")
            break
        key = (scene, tuple(info))
        if key == last:                                  # the click did not move the page: stop and show it
            skipped.append(f"{t[0]}(点了没变化)")
            break
        last = key
        skipped.append(t[0])
        _run(r, t[1])
        if not t[1].startswith(("ready", "wait")):      # those already waited for the next page
            _ready(r)
    extra = []
    if scene == "rogue_run" and any(l.startswith("当前位置@") for l in info):
        cache, model = map_details(r, info, scout=True)
        if cache["nodes"] and not offline:
            frame, words, scene, info = _look(r)             # the last scouted node is selected: show that state
        extra = _map_lines(cache, model)
        if model is not None and not any(n["label"] in ("险路尽头", "险路恶敌", "险路小径") for n in model["nodes"]):
            extra.append("出口(险路尽头/恶敌)不在当前画面: 动作里的 mapscan 能扫整层")
    _state(r, scene, info + extra, skipped)
    acts = getattr(r.e, _slot(r.e, "rogue_actions"), None)
    if extra and acts is not None and "出口" in extra[-1]:
        acts.append(("mapscan 扫整层地图(拖动四个方向再拖回, 约8秒)", "mapscan"))
        r.say(f"  {len(acts)}. mapscan 扫整层地图(拖动四个方向再拖回, 约8秒)    [mapscan]")

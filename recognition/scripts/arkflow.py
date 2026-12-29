"""Whole flows that run locally inside arkd, with no model round trips in between.

  open <干员>                          jump to an operator's detail page from anywhere
  module <干员>                        list that operator's modules and their state
  module <干员> <模组代号或名字> [to=3] [equip] [check]
                                       unlock (if conditions are met), upgrade up to stage N, equip

These flows only OCR the small regions they need (names strip, right-hand module column, one
confirm line) instead of the whole screen, and wait on specific texts instead of settling.
"""
import difflib
import json
import re
import time
from collections import Counter
from pathlib import Path

import arkinfo

PROF_ALIAS = {"PIONEER": "BattleQuickFormationRole-Pioneer", "WARRIOR": "BattleQuickFormationRole-Warrior",
              "TANK": "BattleQuickFormationRole-Tank", "SNIPER": "BattleQuickFormationRole-Sniper",
              "CASTER": "BattleQuickFormationRole-Caster", "MEDIC": "BattleQuickFormationRole-Medic",
              "SUPPORT": "BattleQuickFormationRole-Support", "SPECIAL": "BattleQuickFormationRole-Special"}
PROF_CN = {"PIONEER": "先锋", "WARRIOR": "近卫", "TANK": "重装", "SNIPER": "狙击", "CASTER": "术师",
           "MEDIC": "医疗", "SUPPORT": "辅助", "SPECIAL": "特种"}
NAME_ROWS = ((0, 346, 1165, 36), (0, 664, 1165, 36))      # operator names in the operator list
MODULE_COL = (800, 0, 480, 720)                            # module cards on the module page
CONFIRM_XY = (1120, 660)                                   # ✓ on unlock / upgrade confirm pages
BLANK_XY = (640, 690)                                      # dismisses the "module upgraded" animation


class FlowFail(Exception):
    pass


def norm(s):
    import unicodedata
    return unicodedata.normalize("NFKC", s).replace(" ", "").lower()


def load_chars(e):
    if getattr(e, "_chars", None) is None:
        chars = {}
        for root in e.cfg["maa_resource"]:
            f = Path(root) / "battle_data.json"
            if not f.exists():
                continue
            try:
                data = json.loads(f.read_text(encoding="utf-8")).get("chars", {})
            except (OSError, ValueError):
                continue
            for key, v in data.items():
                if key.startswith("char_") and v.get("name") and v.get("profession") in PROF_ALIAS:
                    chars.setdefault(norm(v["name"]), v["profession"])
        e._chars = chars
    return e._chars


def code_key(s):
    """Normalise a module code so that 'ISW-α', 'ISWα', 'isw a', 'PUM-γ' and OCR's 'PUMY' compare equal."""
    s = norm(s).upper().replace("-", "").replace("_", "")
    for a, b in (("Α", "A"), ("Β", "B"), ("Γ", "Y"), ("Δ", "D"), ("△", "D"), ("Χ", "X"), ("Υ", "Y")):
        s = s.replace(a, b)
    return s


def match_name(words, name):
    """Best word matching an operator name: exact first, then a unique close OCR variant."""
    want = norm(name)
    exact = [d for d in words if d["n"] == want]
    if exact:
        return exact[0]
    if len(want) < 3:
        return None
    scored = sorted(((difflib.SequenceMatcher(None, want, d["n"]).ratio(), d) for d in words), key=lambda t: -t[0])
    if scored and scored[0][0] >= 0.78 and (len(scored) == 1 or scored[1][0] < scored[0][0] - 0.08):
        return scored[0][1]
    return None


def centre(d):
    return d["x"] + d["w"] // 2, d["y"] + d["h"] // 2


def wait_text(r, roi, pattern, timeout=5.0, gone=False):
    """Poll one small region until a text matching pattern appears (or disappears)."""
    e = r.e
    rx = re.compile(pattern)
    t_end = time.perf_counter() + timeout
    while True:
        e.cap()
        hit = next((d for d in e.ocr(e.frame, roi) if rx.search(d["t"])), None)
        if bool(hit) != gone:
            return hit or True
        if time.perf_counter() >= t_end:
            return None
        time.sleep(0.06)


def current_oper(e, words):
    names = [d for d in arkinfo.words_in(words, (0, 500, 480, 70)) if arkinfo.CJK.search(d["t"]) or re.search(r"[A-Za-z0-9]{3,}", d["t"])]
    return max(names, key=lambda d: d["h"])["t"] if names else None


# --------------------------------------------------------------------------------------------
def open_oper(r, name):
    """Go to <name>'s operator page. Returns a short description of how it got there."""
    e = r.e
    t0 = time.perf_counter()
    frame, words = e.screen(fresh=True)
    sc = e.scene(frame, words)
    if sc == "oper_detail":
        cur = current_oper(e, words)
        if cur and norm(cur) == norm(name):
            return f"{name} already open"
    for _ in range(3):                                   # leave module / detail pages towards the list
        if sc not in ("oper_detail", "module_detail", "module_upgrade", "module_unlock"):
            break
        back = e.widget("back", e.frame)
        if not back:
            break
        e.tap(back[0], back[1])
        e.settle(1.0, min_quiet=0.15)
        frame, words = e.screen(fresh=True)
        sc = e.scene(frame, words)
        if sc == "oper_detail":
            cur = current_oper(e, words)
            if cur and norm(cur) == norm(name):
                return f"{name} already open"
    if sc != "oper_list":
        r.do_goto(["operator"])
        e.cap()
    prof = load_chars(e).get(norm(name))
    how = []
    if prof:                                             # narrow the list to the operator's class
        hit = e.node_hit(PROF_ALIAS[prof], e.frame)
        if hit is None:
            ex = e.node_hit("BattleQuickFormationExpandRole", e.frame)
            if ex:
                e.tap(ex[0], ex[1])
                e.settle(0.8, min_quiet=0.12)
                hit = e.node_hit(PROF_ALIAS[prof], e.frame)
        if hit:
            e.tap(hit[0], hit[1])
            e.settle(0.9, min_quiet=0.12)
            how.append(f"筛选{PROF_CN[prof]}")
    drags = 0
    for direction in ("fwd", "back"):
        prev = None
        for _ in range(16):
            e.cap()
            words = [d for roi in NAME_ROWS for d in e.ocr(e.frame, roi)]
            d = match_name(words, name)
            if d is not None:
                x, y = centre(d)
                # make sure the list has come to rest before tapping the card
                e.settle(0.5, min_quiet=0.1)
                words = [w for roi in NAME_ROWS for w in e.ocr(e.frame, roi)]
                d = match_name(words, name) or d
                x, y = centre(d)
                e.tap(x, y)
                if not wait_text(r, (940, 235, 150, 60), "精英化", 5.0):
                    raise FlowFail(f"tapped {name} but the operator page did not open")
                how.append(f"{drags}次翻页")
                return f"{name} opened ({', '.join(how)}) {(time.perf_counter() - t0) * 1000:.0f}ms"
            cur = tuple(w["n"] for w in words)
            if prev is not None and cur == prev:
                break                                     # reached the end of the list
            prev = cur
            if direction == "fwd":
                e.drag(1000, 520, 360, 520)
            else:
                e.drag(360, 520, 1000, 520)
            drags += 1
            e.settle(0.6, min_quiet=0.1)
    raise FlowFail(f"{name} not found in the operator list" + (f" (class filter {PROF_CN[prof]})" if prof else " (unknown operator name: check spelling)"))


# --------------------------------------------------------------------------------------------
def module_list(words):
    """Module cards visible on the module page: [{name, code, state, btn, card}]."""
    mods = []
    for d in words:
        cx, cy = centre(d)
        if not (830 <= cx <= 970) or not re.fullmatch(r"[A-Z]{2,4}[- ]?[A-Za-zα-δΔ]?", d["t"]):
            continue
        if d["t"] in ("ORIGINAL", "MAX", "STAGE", "AGE", "NEW"):
            continue
        name = [w for w in words if arkinfo.CJK.search(w["t"]) and w["x"] > 950 and cy - 65 <= w["y"] + w["h"] / 2 <= cy - 8]
        below = [w["t"] for w in words if abs(w["x"] + w["w"] / 2 - cx) < 70 and cy + 18 <= w["y"] + w["h"] / 2 <= cy + 70]
        if any("解锁" in t for t in below):
            state, btn = "locked", (cx, cy + 45)
        elif any("MAX" in t.upper() for t in below):
            state, btn = "max", None
        else:
            state, btn = "unlocked", (cx, cy + 47)
        mods.append({"name": name[0]["t"] if name else "?", "code": d["t"], "state": state, "btn": btn,
                     "card": centre(name[0]) if name else (cx + 150, cy - 35), "y": cy})
    return mods


def find_module(mods, spec):
    key, nk = code_key(spec), norm(spec)
    for m in mods:
        if code_key(m["code"]) == key or nk in norm(m["name"]):
            return m
    if len(key) == 1:                                      # just the type letter: "X" -> PRP-X / LPS-X (not ISW/SO/SPC)
        hits = [m for m in mods if code_key(m["code"]).endswith(key)
                and not code_key(m["code"]).startswith(("ISW", "SO", "SPC"))]
        if len(hits) == 1:
            return hits[0]
    return None


def read_modules(r):
    e = r.e
    e.cap()
    return module_list(e.ocr(e.frame, MODULE_COL))


unlock_page = arkinfo.unlock_page


def fmt_rows(rows):
    return " ".join(f"{name or '(等级/信赖)'} {txt}{'' if ok else '✗'}" for name, txt, ok, _, _ in rows) or "无"


def confirm_and_return(r, what):
    """Press ✓ on an unlock/upgrade confirm page and get back to the module list."""
    e = r.e
    e.tap(*CONFIRM_XY)
    t_end = time.perf_counter() + 12
    taps = 0
    time.sleep(0.35)
    while time.perf_counter() < t_end:
        e.cap()
        words = e.ocr(e.frame)
        blob = "".join(d["t"] for d in words)
        on_list = any(d["t"] == "特性" and d["x"] < 150 for d in words) and any("基础数值" in d["t"] and d["x"] < 200 for d in words)
        if on_list and "是否解锁" not in blob and "升至" not in blob:
            return
        if ("是否解锁" in blob or "升至" in blob) and time.perf_counter() > t_end - 9.5 and taps == 0:
            # still on the confirm page well after the tap: the ✓ did not register
            raise FlowFail(f"{what}: confirm did not register (still on the confirm page)")
        if "是否解锁" not in blob and "升至" not in blob:
            e.tap(*BLANK_XY)                              # unlock / upgrade animation: tap to continue
            taps += 1
        time.sleep(0.35)
    raise FlowFail(f"{what}: did not return to the module list")


def module_flow(r, args):
    e = r.e
    t0 = time.perf_counter()
    to, equip, check, rest = 3, False, False, []
    for a in args:
        m = re.fullmatch(r"to=(\d)", a)
        if m:
            to = int(m[1])
        elif a == "equip":
            equip = True
        elif a == "check":
            check = True
        else:
            rest.append(a)
    if not rest:
        raise FlowFail("usage: module <干员> [<模组代号或名字>] [to=3] [equip] [check]")
    oper, spec = rest[0], (" ".join(rest[1:]) or None)
    log = []

    # 1) get to the module page
    frame, words = e.screen(fresh=True)
    sc = e.scene(frame, words)
    # the ORIGINAL card at the top of the module page carries the operator's name ("<干员>证章")
    on_module_page = sc == "module_detail" and any(norm(oper) + "证章" in d["n"] or norm(oper) + "的基础证章" in d["n"] for d in words)
    if not on_module_page:
        log.append(open_oper(r, oper))
        e.cap()
        hit = next((d for d in e.ocr(e.frame, (1100, 540, 180, 80)) if "管理" in d["t"]), None)
        e.tap(*(centre(hit) if hit else (1198, 575)))
        if not wait_text(r, (20, 85, 200, 50), "基础数值", 5.0):
            raise FlowFail("module page did not open (this operator may have no module yet)")
        e.settle(0.6, min_quiet=0.1)

    # 2) read the module list (scrolling to see everything / find the requested one)
    seen, target = {}, None
    for i in range(4):
        mods = read_modules(r)
        for m in mods:
            seen[code_key(m["code"])] = m
        target = find_module(mods, spec) if spec else None
        if target or (not spec and i >= 1):
            break
        before = tuple(code_key(m["code"]) for m in mods)
        e.drag(900, 600, 900, 250)
        e.settle(0.6, min_quiet=0.1)
        if tuple(code_key(m["code"]) for m in read_modules(r)) == before and i >= 1:
            break
    cn = {"locked": "未解锁", "unlocked": "已解锁", "max": "已满级"}
    listing = " | ".join(f"{m['name']}({m['code']}) {cn[m['state']]}" for m in seen.values())
    if not spec:
        r.say(f"module {oper}: " + (listing or "没有模组") + f" [{(time.perf_counter() - t0) * 1000:.0f}ms]")
        return
    if target is None:
        raise FlowFail(f"module {spec} not found for {oper}; available: {listing or 'none'}")
    label = f"{target['name']}({target['code']})"

    # 3) unlock
    if target["state"] == "locked":
        e.tap(*target["btn"])
        if not wait_text(r, (800, 560, 480, 60), "是否解锁", 5.0):
            raise FlowFail(f"{label}: unlock page did not open")
        e.settle(0.4, min_quiet=0.1)
        frame, words = e.screen(fresh=True)
        info = unlock_page(e, frame, words)
        missions = "; ".join(f"任务{i + 1}{'✓' if m['done'] else '✗'} {m['text']}" + (f" 前往@{m['goto'][0]},{m['goto'][1]}" if m["goto"] and not m["done"] else "")
                             for i, m in enumerate(info["missions"])) or "无任务"
        need = f"任务: {missions} | 条件/材料: {fmt_rows(info['rows'])}"
        if not info["ok"] or check:
            r.say(f"module {oper} {label}: 未解锁, {'条件未满足' if not info['ok'] else '条件已满足(check 模式未解锁)'} | {need}"
                  f" [{(time.perf_counter() - t0) * 1000:.0f}ms]")
            r.say("# 当前停在解锁确认页: `back` 回模组列表; 任务的 前往 按钮可直达关卡")
            return
        confirm_and_return(r, f"unlock {label}")
        log.append("解锁✓")
        target = find_module(read_modules(r), spec) or target

    # 4) upgrade up to `to`
    stage = None
    for _ in range(3):
        if target["state"] == "max":
            stage = 3
            break
        if target["state"] != "unlocked":
            break
        e.tap(*target["btn"])
        hit = wait_text(r, (800, 560, 480, 60), r"升至(\d)级", 5.0)
        if not hit:
            raise FlowFail(f"{label}: upgrade page did not open")
        nxt = int(re.search(r"升至(\d)级", hit["t"]).group(1))
        stage = nxt - 1
        e.settle(0.4, min_quiet=0.1)
        frame, words = e.screen(fresh=True)
        rows = arkinfo.material_row(e, frame, words, (0, 662, 900, 42), dy=-57)
        lmd = next((d["t"] for d in arkinfo.words_in(words, (0, 662, 900, 42)) if re.fullmatch(r"\d{4,}", d["t"])), None)
        need = fmt_rows(rows) + (f" 龙门币{lmd}" if lmd else "")
        enough = all(ok for _, _, ok, _, _ in rows)
        if nxt > to or check or not enough:
            why = f"已达到目标{to}级" if nxt > to else ("check 模式未升级" if enough else "材料不足")
            log.append(f"当前{stage}级, 升{nxt}级需要: {need} ({why})")
            back = e.widget("back", e.frame)
            if back:
                e.tap(back[0], back[1])
                wait_text(r, (20, 85, 200, 50), "基础数值", 4.0)
            break
        confirm_and_return(r, f"upgrade {label} to {nxt}")
        log.append(f"{stage}→{nxt}级✓")
        stage = nxt
        target = find_module(read_modules(r), spec) or target
        if stage >= to:
            break

    # 5) equip
    if equip and not check:
        e.tap(*target["card"])
        e.settle(0.6, min_quiet=0.1)
        log.append("已点选装备")
    r.say(f"module {oper} {label}: " + ", ".join(log) + (f" | 现为{stage}级" if stage is not None else "")
          + f" [{(time.perf_counter() - t0) * 1000:.0f}ms]")


# ============================================================================================
# Workshop (加工站): operator survey and one-command crafting
# ============================================================================================
PICK_ROWS = ((400, 316, 880, 38), (400, 596, 880, 38))     # operator names in the base operator picker
RECIPE_LIST = (380, 80, 860, 620)                           # material names in the recipe list
CRAFT_FLAG = ((1040, 405, 150, 45), "加工份数")              # anchor of the craft panel
CATEGORIES = ("精英材料", "技巧概要", "基建材料", "芯片", "家具")


def on_craft_panel(r, timeout=5.0):
    return wait_text(r, CRAFT_FLAG[0], CRAFT_FLAG[1], timeout)


def scan_rows(e, rows):
    return [d for roi in rows for d in e.ocr(e.frame, roi)]


def find_by_paging(r, rows, name, drag_fwd, drag_back, max_pages=10):
    """Find a name in a paged list (ROI OCR + slow drags). Returns the word or None."""
    e = r.e
    for move in (drag_fwd, drag_back):
        prev = None
        for _ in range(max_pages):
            e.cap()
            words = scan_rows(e, rows)
            d = match_name(words, name)
            if d is not None:
                e.settle(0.4, min_quiet=0.1)
                return match_name(scan_rows(e, rows), name) or d
            cur = tuple(w["n"] for w in words)
            if prev is not None and cur == prev:
                break
            prev = cur
            e.drag(*move)
            e.settle(0.6, min_quiet=0.1)
    return None


def enter_workshop(r):
    """From anywhere to the workshop craft panel."""
    e = r.e
    frame, words = e.screen(fresh=True)
    sc = e.scene(frame, words)
    if sc == "workshop":
        return "已在合成页"
    if sc == "workshop_recipes":
        return "在配方列表"
    if sc == "base_oper_select" and any("加工站" in d["t"] for d in words):
        back = e.widget("back", frame)
        if back:
            e.tap(back[0], back[1])
            if on_craft_panel(r, 4.0):
                return "从选人页返回合成页"
    in_room = sc == "base_room" and any("加工站" in d["t"] for d in words)
    if not in_room:
        r.do_goto(["base"])
        frame, words = e.screen(fresh=True)
        room = next((d for d in words if d["t"].startswith("加工站")), None)
        if room is None:
            raise FlowFail("加工站 is not visible on the base overview (pan the base or check that it is built)")
        e.tap(*centre(room))
        if not wait_text(r, (0, 170, 220, 180), "设施信息", 6.0):
            raise FlowFail("the workshop room did not open")
    hit = wait_text(r, (0, 665, 300, 55), "点击进行加工", 4.0)
    if not hit:
        raise FlowFail("no 点击进行加工 button in the workshop room")
    e.tap(*centre(hit))
    if not on_craft_panel(r, 6.0):
        raise FlowFail("the craft panel did not open")
    return "进入加工站"


def panel_state(r):
    """Structured read of the craft panel (one full OCR)."""
    e = r.e
    frame, words = e.screen(fresh=True)
    oper = [d["t"] for d in arkinfo.words_in(words, (40, 525, 200, 45)) if arkinfo.CJK.search(d["t"])]
    prod = [d["t"] for d in arkinfo.words_in(words, (500, 535, 240, 45)) if arkinfo.CJK.search(d["t"]) or re.search(r"[A-Z0-9]{3,}", d["t"])]
    count = arkinfo.first(words, (1060, 345, 100, 50), r"^\d+$")
    return {"oper": oper[0] if oper else None, "product": prod[0] if prod else None,
            "count": int(count) if count else None,
            "mood": arkinfo.first(words, (110, 478, 150, 44), r"\d+/24"),
            "warn": [w for w in ("注意力涣散", "超负荷加工", "材料不足") if any(w in d["t"] for d in words)],
            "info": arkinfo.info_workshop(e, frame, words)[0], "words": words}


def category_of(material):
    if material.startswith("技巧概要"):
        return "技巧概要"
    if "芯片" in material:
        return "芯片"
    if "加固建材" in material or material.startswith("碳"):
        return "基建材料"
    if "家具" in material:
        return "家具"
    return "精英材料"


def pick_operator(r, oper):
    e = r.e
    e.tap(125, 350)                                         # operator slot of the craft panel
    if not wait_text(r, (1090, 650, 180, 55), "确认", 6.0):
        raise FlowFail("the operator picker did not open")
    e.settle(0.5, min_quiet=0.1)
    d = find_by_paging(r, PICK_ROWS, oper, (1000, 470, 420, 470), (420, 470, 1000, 470))
    if d is None:
        raise FlowFail(f"{oper} not found in the workshop operator picker")
    e.tap(*centre(d))
    time.sleep(0.25)
    e.cap()
    hit = next((w for w in e.ocr(e.frame, (1090, 650, 180, 55)) if "确认" in w["t"]), None)
    e.tap(*(centre(hit) if hit else (1178, 676)))
    for _ in range(3):                                      # a conflict confirm may appear if stationed elsewhere
        if on_craft_panel(r, 2.0):
            return
        e.cap()
        conf = e.widget("confirm", e.frame)
        if conf:
            e.tap(conf[0], conf[1])
    raise FlowFail(f"selected {oper} but did not return to the craft panel")


def pick_recipe(r, material):
    e = r.e
    e.tap(605, 478)                                         # product slot opens the recipe list
    if not wait_text(r, (90, 95, 170, 440), "精英材料|技巧概要", 5.0):
        raise FlowFail("the recipe list did not open")
    first = category_of(material)
    for cat in (first,) + tuple(c for c in CATEGORIES if c != first):
        e.cap()
        tab = next((d for d in e.ocr(e.frame, (90, 95, 170, 440)) if cat in d["t"]), None)
        if tab is None:
            continue
        e.tap(*centre(tab))
        e.settle(0.6, min_quiet=0.1)
        d = find_by_paging(r, (RECIPE_LIST,), material, (760, 600, 760, 250), (760, 250, 760, 600), max_pages=12)
        if d is not None:
            e.tap(*centre(d))
            if not on_craft_panel(r, 5.0):
                raise FlowFail(f"tapped {material} but the craft panel did not come back")
            return cat
    raise FlowFail(f"recipe {material} not found in the workshop (not unlocked, or check the name)")


def craft_flow(r, args):
    """craft <材料> [n=1] [oper=<干员>] [check] [overload]"""
    e = r.e
    t0 = time.perf_counter()
    n, oper, check, overload, rest = 1, None, False, False, []
    for a in args:
        m = re.fullmatch(r"n=(\d+)", a) or re.fullmatch(r"[x×*](\d+)", a)
        if m:
            n = int(m[1])
        elif a.startswith("oper="):
            oper = a[5:]
        elif a == "check":
            check = True
        elif a == "overload":
            overload = True
        else:
            rest.append(a)
    if not rest:
        raise FlowFail("usage: craft <材料名> [n=数量] [oper=干员] [check] [overload]")
    material = " ".join(rest)
    log = [enter_workshop(r)]
    frame, words = e.screen(fresh=True)
    if e.scene(frame, words) == "workshop_recipes":         # came in on the recipe list: go back to the panel
        back = e.widget("back", frame)
        if back:
            e.tap(back[0], back[1])
            on_craft_panel(r, 4.0)
    st = panel_state(r)
    if oper and (st["oper"] is None or norm(st["oper"]) != norm(oper)):
        pick_operator(r, oper)
        log.append(f"换干员→{oper}")
        st = panel_state(r)
    if st["product"] is None or norm(st["product"]) != norm(material):
        cat = pick_recipe(r, material)
        log.append(f"选配方({cat})")
    # quantity: minimum, then + (n-1) times
    e.tap(1210, 475)
    time.sleep(0.15)
    e.cap()
    plus = e.match(e.frame, ["ProcessingIncrease.png"], [0.75], (1008, 224, 133, 127))
    px, py = (plus[1][0] + plus[1][2] // 2, plus[1][1] + plus[1][3] // 2) if plus else (1073, 288)
    for _ in range(n - 1):
        e.tap(px, py)
        time.sleep(0.09)
    e.settle(0.5, min_quiet=0.12)
    st = panel_state(r)
    if st["product"] is None or norm(st["product"]) != norm(material):
        raise FlowFail(f"the craft panel shows {st['product']} instead of {material}")
    got = st["count"] or 0
    problems = []
    if got < n:
        problems.append(f"只能设到{got}份(材料或心情不足)")
    if "超负荷加工" in st["warn"] and not overload:
        problems.append("会超负荷加工(超出部分不吃副产品加成), 需要的话加 overload 或换干员/减少数量")
    if "注意力涣散" in st["warn"]:
        problems.append("当前干员心情为0, 副产品概率0%")
    head = f"craft {material} x{n}: " + ", ".join(log) + " | " + st["info"]
    if check or problems or got < 1:
        r.say(head + " | " + ("未开始: " + "; ".join(problems) if problems else "check 模式未开始加工")
              + f" [{(time.perf_counter() - t0) * 1000:.0f}ms]")
        r.say("# 原料不足时: 先 craft 那个原料(需要量 = 每份用量 x 份数 - 持有), 再回来 craft 本材料")
        return
    start = next((d for d in st["words"] if "开始加工" in d["t"]), None)
    e.tap(*(centre(start) if start else (1108, 636)))
    if not wait_text(r, (520, 125, 240, 60), "获得物资", 10.0):
        raise FlowFail("pressed 开始加工 but no 获得物资 popup appeared")
    e.settle(0.5, min_quiet=0.12)
    frame, words = e.screen(fresh=True)
    extra = [d["t"] for d in words if "副产" in d["t"]]
    e.tap(640, 150)
    on_craft_panel(r, 4.0)
    after = panel_state(r)
    r.say(head + f" | 已加工{got}份" + (f", {'; '.join(extra)}" if extra else ", 无副产物")
          + f" | 干员剩余心情{after['mood'] or '?'} [{(time.perf_counter() - t0) * 1000:.0f}ms]")


def survey_flow(r, args):
    """survey [n=8]: in a base operator picker, tap the first n operators and read mood + base skills."""
    e = r.e
    t0 = time.perf_counter()
    limit = next((int(m[1]) for a in args for m in [re.fullmatch(r"n=(\d+)", a)] if m), 8)
    frame, words = e.screen(fresh=True)
    if e.scene(frame, words) != "base_oper_select":
        raise FlowFail("survey works in a base operator picker (e.g. after `tap @加工换人`)")
    cards = [d for d in scan_rows(e, PICK_ROWS) if arkinfo.CJK.search(d["t"]) or re.search(r"[A-Za-z0-9]{3,}", d["t"])]
    cards.sort(key=lambda d: (d["y"] > 450, d["x"]))
    cards = cards[:limit]
    out = []
    for d in cards:
        e.tap(*centre(d))
        want = d["n"]
        t_end = time.perf_counter() + 1.5
        while time.perf_counter() < t_end:                  # wait for the left panel to show this operator
            e.cap()
            head = e.ocr(e.frame, (20, 140, 300, 60))
            if any(w["n"] == want or difflib.SequenceMatcher(None, w["n"], want).ratio() > 0.75 for w in head):
                break
            time.sleep(0.05)
        panel = e.ocr(e.frame, (0, 140, 395, 300))
        mood = next((re.search(r"\d+/24", w["t"]).group(0) for w in panel if re.search(r"\d+/24", w["t"])), "?")
        lines = sorted((w for w in panel if w["y"] > 215 and arkinfo.CJK.search(w["t"])), key=lambda w: (w["y"], w["x"]))
        out.append(f"{d['t']} 心情{mood}: " + "".join(w["t"] for w in lines))
    last = cards[-1]["t"] if cards else "-"
    r.say(f"survey {len(out)}人 [{(time.perf_counter() - t0) * 1000:.0f}ms]  (最后点的 {last} 处于选中状态; 选定后 tap 名字 再 tap 确认@br)")
    for line in out:
        r.say("  " + line)


# ============================================================================================
# Roguelike (黑流树海) map: scout node names, walk a route
# ============================================================================================
ROGUE_PANEL = (810, 100, 470, 480)


def rogue_on_map(r, *, scout_position=False):
    """Read the current map, optionally just its live marker for a scout panel lookup."""
    e = r.e
    frame, words = e.screen(fresh=True)
    return _map_view(e, frame, words, scout_position=scout_position)


def _map_view(e, frame, words, *, scout_position=False, scout_marker=None):
    """Build a model from one capture and its own OCR."""
    if e.scene(frame, words) != "rogue_run" or not arkinfo.rogue_on_map_screen(words):
        return frame, words, None
    go = any("前往" in d["t"] and d["x"] > 1000 for d in words) or any("敌方情报" in d["t"] for d in words)
    limit = 820 if go else arkinfo.MAP_RIGHT
    if scout_marker is None:
        model = arkinfo.rogue_map(e, frame, words, limit, scout_position=scout_position)
    else:
        # A restore probe expands the *same* frame. Never carry its marker
        # over to a subsequent capture or use it to infer hidden cells.
        if (scout_marker[0] is not frame or scout_marker[1] is not words
                or not _same_scout_frame(e, scout_marker) or not scout_marker[2].get("position_only")
                or scout_marker[2]["zoom"] != 1.0):
            return frame, words, None
        model = arkinfo.rogue_map(e, frame, words, limit, anchor=(*scout_marker[2]["here"], 1.0))
    if model is not None and not model.get("position_only"):
        try:                                              # dim nodes / links the floor's layout settles (see floor_fill)
            arkinfo.floor_fill(e, model, arkinfo.rogue_floor_no(words), limit, frame)
        except Exception:
            pass
    return frame, words, model


def rogue_ap(e, frame, words):
    ap = arkinfo.first(words, (1100, 100, 90, 75), r"^\d{1,2}$")
    if not ap:
        raw = re.sub(r"\D", "", e.ocr_line(frame, (1106, 102, 78, 75)).replace("O", "0").replace("o", "0"))
        ap = raw if raw and len(raw) <= 2 else None
    try:                                                 # the digit's shape outranks the OCR (7 read as 1)
        shp = arkinfo.ap_read(frame)
    except Exception:
        shp = None
    if shp is not None:
        if shp[1]:
            ap = shp[0]
        elif ap != shp[0]:
            ap = None
    return int(ap) if ap else None


def rogue_panel(r):
    """Read the node detail panel on the right (after tapping a node)."""
    e = r.e
    e.cap()
    words = e.ocr(e.frame, ROGUE_PANEL)
    r._last_node_panel = (e.frame, words, None)
    kind = [d["t"] for d in arkinfo.words_in(words, (900, 105, 200, 35)) if arkinfo.CJK.search(d["t"])]
    name = [d["t"] for d in arkinfo.words_in(words, (900, 135, 330, 45)) if arkinfo.CJK.search(d["t"])]
    desc = "".join(d["t"] for d in sorted((d for d in words if 205 <= d["y"] <= 300 and d["x"] > 815 and arkinfo.CJK.search(d["t"])
                                              and d["t"] not in ("敌方情报", "地图")), key=lambda d: (d["y"], d["x"])))
    go = next((d for d in words if "前往" in d["t"] and d["y"] > 500), None)
    cost = arkinfo.first(words, (1060, 530, 110, 45), r"-?\d+")
    # the 实托邦 box in the panel: this node lies inside the range of the floor's 理想源
    mark = next((d for d in words if "实托邦影响" in d["t"] and "本节点" in d["t"]), None)
    utopia = None
    if mark is not None:
        head_t = "".join(d["t"] for d in sorted((d for d in words if mark["y"] - 62 <= d["y"] < mark["y"] - 12), key=lambda d: d["x"]))
        data = arkinfo.rogue_weather_data()
        utopia = {"name": arkinfo._weather_name(head_t), "stage": next((k for k in data["stage"] if k in head_t), None),
                  "policy": next((k for k in data["sub"] if k in head_t), None)}
        desc = "".join(d["t"] for d in sorted((d for d in words if 205 <= d["y"] <= min(300, mark["y"] - 70) and d["x"] > 815
                                                  and arkinfo.CJK.search(d["t"]) and d["t"] not in ("敌方情报", "地图")),
                                                 key=lambda d: (d["y"], d["x"])))
    blocked = any("无法抵达" in d["t"] for d in words)
    return {"kind": kind[0] if kind else None, "name": name[0] if name else None, "desc": desc, "go": go, "cost": cost,
            "utopia": utopia, "blocked": blocked}


def rogue_relics(r, args):
    """relics: open the 收藏品 list from the run's bottom bar, read every item (name + effect), close it again.
    Nothing else is touched: it taps the 收藏品 box (bottom left), drags the list when it holds more than a
    screenful, and taps 收起 (the same box).  Fails without further taps when the list does not open."""
    e = r.e
    t0 = time.perf_counter()

    def look():
        frame, words = e.screen(fresh=True)
        fold = next((d for d in words if d["t"] == "收起" and d["x"] < 260 and arkinfo._cy(d) > 660), None)
        return frame, words, fold

    frame, words, fold = look()
    bar = arkinfo.rogue_bottom_bar(e, frame, words)
    count = next((int(x[3:]) for x in bar if x.startswith("收藏品")), None)
    was_open = fold is not None
    if not was_open:
        lab = next((d for d in words if d["t"] == "收藏品" and d["x"] < 260 and arkinfo._cy(d) > 675), None)
        if lab is None:
            raise FlowFail("relics: 画面上没有底栏的“收藏品”(不在肉鸽的地图 / 商店这类带底栏的页面, 或被弹窗盖住)")
        if count == 0:
            r.say(f"relics 0个 (底栏写 收藏品0) [{(time.perf_counter() - t0) * 1000:.0f}ms]")
            return
        bx, by = int(arkinfo._cx(lab)), int(arkinfo._cy(lab))
        for pt in ((bx, by - 20), (bx, by)):              # the box's middle, then the label itself
            e.tap(*pt)
            t_end = time.perf_counter() + 1.6
            while time.perf_counter() < t_end and fold is None:
                r.breathe(0.2)
                frame, words, fold = look()
            if fold is not None or getattr(e, "dry", False):
                break
        if fold is None:
            raise FlowFail("relics: 点了底栏的 收藏品 两次, 列表没有打开(没有出现“收起”) — 没有再点别的; "
                           "可能有弹窗 / 零件箱超载提示盖着, 先处理它再试")
    items, order = {}, []
    for page in range(6):
        line = arkinfo.rogue_collectibles(e, frame, words, fold)[0]
        body = line.split("): ", 1)[1].split(" | 多于9个", 1)[0] if "): " in line else ""
        new = 0
        for seg in body.split(" | "):
            m = re.match(r"^(.*)@(\d+),(\d+)$", seg.strip())
            if not m or m.group(1) == "?":
                continue
            name, _, eff = m.group(1).partition(": ")
            if name not in items:
                order.append(name)
                new += 1
            if eff and len(eff) >= len(items.get(name, "")):
                items[name] = eff
            items.setdefault(name, "")
        if getattr(e, "dry", False) or (count is not None and len(order) >= count) or (page and not new) \
                or (count is None and len(order) < 9):
            break
        e.drag(640, 540, 640, 300)                        # more than a screenful: pull the list up
        r.breathe(0.5)
        frame, words, fold2 = look()
        fold = fold2 or fold
    closed = was_open
    if not was_open and fold is not None and not getattr(e, "dry", False):
        e.tap(int(arkinfo._cx(fold)), int(arkinfo._cy(fold)) - 12)
        r.breathe(0.5)
        closed = look()[2] is None
    r.say(f"relics {len(order)}个" + (f" (底栏写 收藏品{count}" + ("" if count == len(order) else ", 数目对不上: 再 `ark relics` 一次或 see 核对") + ")"
                                    if count is not None else "") + f" [{(time.perf_counter() - t0) * 1000:.0f}ms]: "
          + " | ".join(f"{n}: {items[n]}" if items[n] else n for n in order))
    for ln in arkinfo.relic_flag_lines(order):           # one-shot / ending items, from the game data
        r.say("  " + ln)
    r.say("  " + ("列表本来就开着, 没有关" if was_open else ("已收起, 回到原页面" if closed else "⚠ 列表可能还开着: tap 收起@178,680")))


def rogue_utopia(r, args):
    """utopia: open the detail box of this floor's 实托邦 (tap the icon in front of the floor name), read kind / stage /
    policy / effect, log it (实托邦记录.md), close the box again.  User 11-13: 「每次这个改变，要点开看一下效果，记录下这个效果」.
    Taps: the icon, then one bare spot of the map.  Nothing else."""
    e = r.e
    t0 = time.perf_counter()
    frame, words, model = rogue_on_map(r)
    box = arkinfo.utopia_box(words)
    was_open = box is not None
    top = arkinfo.words_in(words, (500, 5, 340, 40))
    floor = next((n for n in list(arkinfo.ROGUE_FLOORS) + ["盲目者所见"] if any(n in d["t"] for d in top)), None)
    blank = (640, 620)
    if not was_open:
        title = next((d for d in top if floor and floor in d["t"]), None)
        ic = arkinfo.utopia_icon(frame)
        if title is None:
            raise FlowFail("utopia: 画面顶上没读到层名(不在肉鸽地图页?)")
        if arkinfo._cx(title) < 655 and not (ic and ic[0] != "?"):
            r.say(f"utopia: 这一层没有实托邦(层名前面没有图标) [{(time.perf_counter() - t0) * 1000:.0f}ms]")
            return
        if model is not None:
            blank = _map_blank(model)
        e.tap(*arkinfo.UTOPIA_ICON_XY)
        t_end = time.perf_counter() + 2.0
        while time.perf_counter() < t_end and box is None and not getattr(e, "dry", False):
            r.breathe(0.2)
            frame, words = e.screen(fresh=True)
            box = arkinfo.utopia_box(words)
        if box is None:
            raise FlowFail(f"utopia: 点了层名前的图标 {arkinfo.UTOPIA_ICON_XY[0]},{arkinfo.UTOPIA_ICON_XY[1]}, 详情框没有出现(没有“将产生效果”) — 没有再点别的; "
                           "可能有面板 / 弹窗盖着, 先处理再试")
    lines = arkinfo.utopia_box_lines(e, frame, words, floor)
    closed = was_open
    if not was_open and not getattr(e, "dry", False):
        e.tap(*blank)
        r.breathe(0.5)
        _, words2 = e.screen(fresh=True)
        closed = arkinfo.utopia_box(words2) is None
    r.say(f"utopia [{(time.perf_counter() - t0) * 1000:.0f}ms]: " + (lines[0] if lines else "详情框开着但没读出内容"))
    r.say("  " + ("详情框本来就开着, 没有关" if was_open else ("已关闭, 回到地图" if closed else "⚠ 详情框可能还开着: 点地图空白处关掉")))


def _map_box_count(words):
    """Use the bottom-bar label and its own counter, never a nearby operator count."""
    labels = [d for d in words if d["t"] == "零件箱" and arkinfo._cy(d) > 640]
    counts = {(int(m[1]), int(m[2])) for lab in labels for d in words
              if abs(arkinfo._cx(d) - arkinfo._cx(lab)) < 46
              and 8 < arkinfo._cy(d) - arkinfo._cy(lab) < 52
              and (m := re.fullmatch(r"(\d{1,2})\s*/\s*(\d{1,2})", d["t"]))
              and 0 <= int(m[1]) <= int(m[2]) <= 40 and int(m[2]) > 0}
    return counts.pop() if len(counts) == 1 else (None, None)


def _sale_box_names(words, have):
    """An independent count per name only when every sale card title is visible in its grid slot."""
    if (not have or not any(d["t"] == "批量出售" for d in words)
            or not any(d["t"] == "售卖" for d in words)):
        return None
    titles = {}
    for d in words:
        if d.get("s", 1) < .8 or d["h"] < 16 or not arkinfo.part_info(d["t"]):
            continue
        col, row = round((d["x"]-422)/206), round((arkinfo._cy(d)-191)/211)
        if (not 0 <= col < 4 or not 0 <= row < 3 or abs(d["x"]-422-col*206) > 12
                or abs(arkinfo._cy(d)-191-row*211) > 10):
            continue
        index = row*4+col
        if index in titles:
            return None
        titles[index] = d["t"]
    start = int(any("投资系统" in d["t"] for d in words))
    return Counter(titles.values()) if sorted(titles) == list(range(start, start+have)) else None


def _joined_box_rows(rows, have, sale_names, totals):
    """Resolve a single double-counted mover only with independent evidence for the whole box."""
    if sale_names and len(rows) == have+1:
        actual = Counter(n for n, _, _ in rows)
        extra = list((actual-sale_names).elements())
        if len(extra) == 1 and sale_names[extra[0]] and not (sale_names-actual):
            indices = [i for i, (n, _, _) in enumerate(rows) if n == extra[0]]
            if ((arkinfo.part_info(extra[0]) or {}).get("kind") == "加工品"
                    and len({rows[i][1] for i in indices if rows[i][1]}) <= 1):
                redundant = min(indices, key=lambda i: (bool(rows[i][1]), bool(rows[i][2])))
                rows = rows[:redundant] + rows[redundant+1:]
    if (len(rows) == have and len(totals) == 1 and any(not v for _, v, _ in rows)
            and all(arkinfo.part_info(n) for n, _, _ in rows)):
        choices = [{v} if v else badges for _, v, badges in rows]
        solution = arkinfo._unique_prices(choices, next(iter(totals)))
        if solution:
            return [(n, v) for (n, _, _), v in zip(rows, solution)]
    return [(n, v) for n, v, _ in rows]


def _box_concept(e, frame, item):
    """Check the title against the effect printed on this card, never the neighbouring icon."""
    name, raw = item["name"], item.get("raw", item["name"])
    catalog = arkinfo.parts_data()["parts"]
    concept = catalog.get(name, {}).get("kind") == "概念体"
    if not concept and (name in catalog or len(raw) < 2 or not any(
            k.startswith(raw) and v["kind"] == "概念体" for k, v in catalog.items())):
        return item
    effect = arkinfo.part_by_desc(item.get("desc"), strict=True)
    if effect == name:
        return item
    # A clipped card on the right is visible again after the swipe. Do not
    # let its partial title satisfy the HUD count and terminate the scan.
    if item.get("cut"):
        return None
    title = None
    if frame is not None and hasattr(e, "ocr_line") and "x" in item and "y" in item:
        x, y = item["x"]-63, item["y"]-15
        if 0 <= x and x+126 <= frame.shape[1] and 0 <= y and y+32 <= frame.shape[0]:
            title = (e.ocr_line(frame, (x, y, 126, 32)) or "").strip()
            if (catalog.get(title) or {}).get("kind") != "概念体":
                title = None
    if effect:
        # A catalogue title can itself be the OCR error. A conflicting effect
        # needs a separate local title reading before we replace that name.
        if effect != title:
            return None
        return dict(item, name=title, known=True, kind="概念体")
    if title and title != name:
        return None
    return item if concept and (raw == name or title == name) else None


def _box_read(e, frame, words):
    page = arkinfo.rogue_parts_page(e, frame, words)
    items = [verified for it in page["items"] if (verified := _box_concept(e, frame, it)) is not None]
    return dict(page, items=items, unresolved=len(page["items"])-len(items))


def _box_gap(cols, have):
    """A count alone does not confirm a stitched inventory. Columns fill from the top."""
    if have is None or sum(map(len, cols)) != have:
        return None
    for i, column in enumerate(cols):
        if [row for row, _ in column] != list(range(min(3, have-3*i))):
            return i
    return None


def _box_origin(e, frame, words):
    """Bare map only. A shop, panel or ambiguous count keeps the normal close wait."""
    if (not getattr(e, "dry", True) and getattr(e, "dp_clock", None) is None
            and getattr(e, "frozen", None) is None and _map_box_count(words)[0] is not None
            and {"零件箱", "指挥等级", "行动力"} <= {w["t"] for w in words if w.get("s",0) >= .84}
            and arkinfo.map_controls(frame) == "map"):
        ap = arkinfo.ap_read(frame)
        if ap and ap[1]:
            return ap[0], frame[646:715,743:1256].copy()


def _box_returned(frame, origin):
    """Require the map toolbar, AP and the original capacity/roster bar."""
    import cv2
    if arkinfo.map_controls(frame) != "map":
        return False
    ap = arkinfo.ap_read(frame)
    return bool(ap and ap[1] and ap[0] == origin[0]
                and cv2.minMaxLoc(cv2.absdiff(origin[1],frame[646:715,743:1256]).reshape(-1))[1] <= 5)


def _box_pause(r, before, limit, *, origin=None):
    """Return the second of two identical post-transition samples, or require a new capture."""
    if before is None or not hasattr(r.e, "cap"):
        r.breathe(limit)
        return
    import cv2
    import numpy as np
    # The animated counter at left keeps changing even when the cards stop.
    # Both samples cover all the names and price badges at native resolution.
    original = before[140:615, 335:1260].copy()
    end = time.perf_counter() + limit
    previous = None
    returned = False
    started = None
    while (remaining := end - time.perf_counter()) > 0:
        delay = .18 if started is None else max(.015, .09 - (time.perf_counter() - started))
        r.breathe(min(delay, remaining))
        if remaining <= delay:
            break
        started = time.perf_counter()
        frame = r.e.cap()
        if origin is not None:
            # The live map keeps animating after the drawer is closed.
            # Two matches merely advance to a fresh, full-screen check.
            matches = _box_returned(frame, origin)
            if returned and matches:
                return frame
            returned = matches
        current = frame[140:615, 335:1260]
        if previous is not None and np.array_equal(previous, current):
            delta = cv2.absdiff(original, current)
            if cv2.countNonZero(cv2.inRange(delta, (0, 0, 0), (14, 14, 14))) < .98*current.shape[0]*current.shape[1]:
                return frame
        previous = current.copy()


def _box_charges_line(cols, readings, names, complete):
    """Preserve slot order and duplicates. Never resolve a disputed swipe by name."""
    slots = [(slot[1], readings[id(col)].get(slot)) for col in cols for slot in col]
    valid = complete and [name for name, _ in slots] == names
    by_name = {}
    for column in readings.values():
        for (_, name), value in column.items():
            by_name.setdefault(name, []).append(value)
    counts = Counter(names)
    output = []
    for index, name in enumerate(names):
        if (arkinfo.part_info(name) or {}).get("kind") != "加工品":
            continue
        seen = by_name.get(name, [])
        overlap = len(seen) > counts[name] and len(set(seen)) != 1
        value = slots[index][1] if valid and not overlap else None
        output.append(f"{name}={value or '?'}")
    return "移动件余次: " + " | ".join(output) if output else None


def _read_after_box_motion(e, stable):
    # No OCR or slot data from before the gesture may be carried forward.
    # Only the capture taken at the end of the wait is eligible.
    if (stable is not None and stable is getattr(e, "frame", None)
            and not e.dirty and not e.dry and e.frozen is None and e.words is None
            and getattr(e, "dp_clock", None) is None
            and 0 <= time.time() - getattr(e, "frame_t", 0) <= .10):
        return e.screen()
    return e.screen(fresh=True)


def rogue_parts(r, args):
    """parts: open the 零件箱 from the run's bottom bar, read every part on every page (the cards scroll sideways,
    6 to a screen), close it again.  For route planning: which parts can be loaded to move, and how far each
    reaches.  It taps the 零件箱 box, swipes the cards left while parts are missing, and taps 收起; nothing else.
    User 11-13: 「要能准确识别自己拥有的全部零件，用来做路径规划」."""
    e = r.e
    t0 = time.perf_counter()

    def look(stable=None):
        frame, words = _read_after_box_motion(e, stable)
        box = next((d for d in words if d["t"].startswith("零件箱容量") and d["x"] < 260 and 370 <= arkinfo._cy(d) <= 425), None)
        return frame, words, box

    frame, words, box = look()
    was_open = box is not None
    hud_have, hud_cap = _map_box_count(words)
    origin = _box_origin(e, frame, words) if not was_open else None
    sale_names = _sale_box_names(words, hud_have) if not was_open else None
    totals = arkinfo._part_totals(words)
    counts_match = True
    if not was_open:
        lab = next((d for d in words if d["t"] == "零件箱" and arkinfo._cy(d) > 640), None)
        if lab is None:
            raise FlowFail("parts: 画面上没有底栏的“零件箱”(不在肉鸽的地图 / 商店这类带底栏的页面, 或被弹窗盖住)")
        bx, by = int(arkinfo._cx(lab)), int(arkinfo._cy(lab))
        for pt in ((bx, by + 18), (bx, by)):              # the count under the label, then the label itself
            e.tap(*pt)
            t_end = time.perf_counter() + 1.6
            while time.perf_counter() < t_end and box is None:
                r.breathe(0.2)
                frame, words, box = look()
            if box is not None or getattr(e, "dry", False):
                break
        if box is None:
            raise FlowFail("parts: 点了底栏的 零件箱 两次, 没有打开(没有出现“零件箱容量”) — 没有再点别的; 可能有弹窗盖着, 先处理它再试")
    cols, pages, have, cap, info = [], [], hud_have, hud_cap, {}
    prices, charges = {}, {}
    for page in range(6):
        pg = _box_read(e, frame, words)
        # The capacity label can arrive before the last card finishes sliding in.
        # Do one read without a swipe to avoid stitching a partial column twice.
        expected = have if have is not None else pg["have"]
        incomplete = not page and (pg["have"] is None or len(pg["items"]) < min(6, expected))
        gap = _box_gap(arkinfo.parts_join(pages + [arkinfo.parts_columns(pg)], expected), expected) is not None
        if not getattr(e, "dry", False) and (gap or pg["unresolved"] or incomplete):
            r.breathe(0.18)
            frame2, words2, box2 = look()
            if box2 is not None:
                again = _box_read(e, frame2, words2)
                if (gap and again["items"]) or len(again["items"]) >= len(pg["items"]):
                    frame, words, pg = frame2, words2, again
        if have is None and pg["have"] is not None:
            have, cap = pg["have"], pg["cap"]
        if pg["have"] is not None and (pg["have"], pg["cap"]) != (have, cap):
            counts_match = False
        totals.update(arkinfo._part_totals(words))
        if "trace" in (args or []):
            r.say(f"  零件页{page+1} 底栏{hud_have}/{hud_cap} 箱内{pg['have']}/{pg['cap']} "
                  + " ".join(f"{it['name']}@{it['x']},{it['row']}={it['value']}" for it in pg["items"]))
        for it in pg["items"]:
            old = info.get(it["name"])
            if old is None or (it["desc"] and len(it["desc"]) > len(old.get("desc") or "")) or (it["value"] and not old.get("value")):
                info[it["name"]] = dict(old or {}, **{k: it[k] for k in ("name", "known", "desc", "value") if it[k] or k in ("name", "known")})
        before = sum(len(c) for c in cols)
        pages.append(arkinfo.parts_columns(pg))
        # parts_join keeps the actual column objects. Preserve each slot's price
        # even when two copies with the same name have grown by different amounts.
        for column, col in zip(pages[-1], sorted({it["col"] for it in pg["items"]})):
            prices[id(column)] = {(it["row"],it["name"]): (it["value"], it.get("badge_prices", ()))
                                  for it in pg["items"] if it["col"]==col}
            charges[id(column)] = {(it["row"],it["name"]): it.get("remaining")
                                   for it in pg["items"] if it["col"]==col}
        cols = arkinfo.parts_join(pages, have)             # (all pages again: a later page can settle an earlier overlap)
        gap_at = _box_gap(cols, have)
        if gap_at is not None:
            # For example a residual third-row card cannot be the seventh
            # item. Report only complete columns, leaving the box partial.
            cols = cols[:gap_at]
            break
        total = sum(len(c) for c in cols)
        if getattr(e, "dry", False) or (have is not None and total >= have) or (page and total == before) or (have is None and total < 6):
            break
        e.drag(1000, 400, 450, 400)                       # more to the right: pull the cards left
        frame, words, box2 = look(_box_pause(r, frame, .6))
    rows = [(slot[1], *prices[id(column)][slot]) for column in cols for slot in column]
    rows = _joined_box_rows(rows, have, sale_names if counts_match else None, totals if counts_match else set())
    names = [n for n, _ in rows]
    closed = was_open
    if not was_open and not getattr(e, "dry", False):
        fold = next((d for d in words if d["t"] == "收起" and arkinfo._cy(d) > 660), None)
        if fold is not None:
            e.tap(int(arkinfo._cx(fold)), int(arkinfo._cy(fold)) - 12)
            stable = _box_pause(r, frame, .5, origin=origin)
            final, labels, remaining_box = look(stable)
            closed = (remaining_box is None and arkinfo._box_word(labels) is None
                      and not any(w["t"] == "收起" and arkinfo._cy(w) > 660 for w in labels))
            if (closed and origin is not None and final is stable and _box_returned(final, origin)
                    and _map_box_count(labels) == (hud_have, hud_cap)
                    and any(w["t"] == "行动力" and w["x"] > 1070 for w in labels)
                    and not any(re.search("提交|反馈|加载", w["t"]) for w in labels)):
                r._box_return = final
    cnt = Counter((name, value or None) for name, value in rows)
    okn = have is None or len(names) == have
    r.say(f"parts {len(names)}件" + (f" (零件箱写 {have}/{cap}" + (" ✓" if okn else ", 数目对不上: 再 `ark parts` 一次或打开零件箱 see 核对") + ")" if have is not None else "")
          + f" [{(time.perf_counter() - t0) * 1000:.0f}ms]: "
          + " | ".join(nm + (f"×{k}" if k > 1 else "") + (f"(估价{v})" if v is not None else "") for (nm,v), k in cnt.items()))
    for ln in arkinfo.parts_summary_lines([dict(info.get(nm) or {"name": nm, "known": False, "desc": ""}, name=nm) for nm in names], have):
        r.say("  " + ln)
    remaining = _box_charges_line(cols, charges, names, counts_match and len(names) == have)
    if remaining:
        r.say("  " + remaining)
    r.say("  " + ("零件箱本来就开着, 没有关" if was_open else ("已收起, 回到原页面" if closed else "⚠ 零件箱可能还开着: tap 收起@640,695")))


def rogue_forwardscan(r, args):
    """forwardscan [all]: 先行一步 page — name every avatar.  Avatars the squad portraits already name are not
    touched; each other one is tapped once and the page's own sentence (干员X将会在本区域探索结束后归来) gives the
    name.  Nothing is sent: the send button (另辟蹊径) is never tapped; the last tapped avatar stays chosen."""
    import arkbattle
    e = r.e
    t0 = time.perf_counter()
    frame, words = e.screen(fresh=True)
    if not any("从右侧选择一名干员前往探索" in d["t"] or "可被调遣" in d["t"] or "将会在本区域" in d["t"] for d in words):
        raise FlowFail("forwardscan: 不在先行一步的派人页(要有“干员列表 / 以上干员可被调遣”)")
    tiles = arkbattle.forward_tiles(e, frame)
    if not tiles:
        raise FlowFail("forwardscan: 没找到干员头像")
    todo = tiles if "all" in args else [t for t in tiles if not t["name"]]
    taps = 0
    for t in todo:
        e.tap(t["x"], t["y"])
        taps += 1
        name, t_end = None, time.perf_counter() + 1.8
        while time.perf_counter() < t_end and name is None:
            r.breathe(0.2)
            frame, words = e.screen(fresh=True)
            now = [x for x in arkbattle.forward_tiles(e, frame, selection_only=True) if x["selected"]]
            if len(now) != 1 or now[0]["i"] != t["i"]:       # the glow has not moved to this avatar yet
                continue
            said = arkinfo.forward_selected_name(e, words, frame)
            if said:
                name = said
                t["elite"] = arkbattle.forward_elite(frame)
                arkbattle.remember_forward(e, frame, now[0], name)
        t["name"] = name or t["name"]
        if getattr(e, "dry", False):
            break                                        # offline image: nothing changes after a tap
    frame, words = e.screen(fresh=True)
    final = arkbattle.forward_tiles(e, frame)
    chosen = [x for x in final if x["selected"]]
    for x in final:                                      # names read in this scan win over an unsure match
        got = next((t["name"] for t in tiles if t["i"] == x["i"] and t["name"]), None)
        x["name"] = got or x["name"]
    go = next((d for d in words if re.search(r"另辟|蹊径", d["t"]) and d["x"] > 900), None)
    r.say(f"forwardscan {len(final)}个头像 (点了{taps}个) [{(time.perf_counter() - t0) * 1000:.0f}ms]: "
          + " ".join(f"头像#{x['i']}={x['name'] or '?'}@{x['x']},{x['y']}" for x in final))
    r.say("  当前精英阶段(左卡): " + " ".join(f"头像#{t['i']}={t['name'] or '?'}:{t.get('elite') or '?'}" for t in tiles))
    r.say("  " + (f"现在选中: {chosen[0]['name'] or '?'}(头像#{chosen[0]['i']})" if len(chosen) == 1 else "现在没有选中任何头像")
          + " | 没有派出 | 派出=先点要派的头像, 再点 另辟蹊径@" + (f"{arkinfo._c(go)}" if go else "1044,587")
          + (" | ?=点了也没读到名字(再 `ark see` 看一次)" if any(not x["name"] for x in final) else ""))


def _map_blank(model, words=None):
    """A point of bare map (no node within 75 px) to tap a node panel away; low on the screen, above the bottom bar.
    Without a model (the player is out of view) the node labels on screen stand in for the nodes."""
    pts = [(n["x"], n["y"]) for n in (model or {}).get("nodes", [])] + ([tuple(model["here"])] if model else [])
    if not model and words:
        pts += [(int(d["x"] + d["w"] / 2), int(d["y"] - 20)) for d in words if 100 < d["y"] < 640 and d["x"] < 1000]
    cands = [(300, 590), (180, 560), (640, 595), (460, 600), (120, 300)]
    return max(cands, key=lambda c: min([abs(c[0] - px) + abs(c[1] - py) for px, py in pts] or [999]))


def _panel_open(words):
    return any(("前往" in d["t"] and d["x"] > 1000) or "敌方情报" in d["t"]
               or ("无法抵达" in d["t"] and d["x"] > 900) for d in words)


def _fresh_scout_frame(e, view):
    """One handoff between adjacent checks, never across an input or a new capture."""
    return (view is not None and view[0] is not None and view[0] is getattr(e, "frame", None)
            and not getattr(e, "dirty", True) and not getattr(e, "dry", False)
            and getattr(e, "frozen", None) is None and 0 <= time.time()-getattr(e, "frame_t", 0) <= .8)


def _same_scout_frame(e, view):
    return _fresh_scout_frame(e, view) and view[2] is not None


def _scout_panel_frame(e, view):
    # A distant selection can pan the player out of view. The full OCR from
    # where() is still usable for closing the panel, never for locating a node.
    if not _fresh_scout_frame(e, view) or view[2] is not None:
        return False
    frame, words, _ = view
    return (words is getattr(e, "words", None) and _panel_open(words)
            and e.scene(frame, words) == "rogue_run" and arkinfo.rogue_on_map_screen(words))


def _scout_camera_near(model, origin):
    x, y = model["here"]
    return (model.get("zoom") == 1.0 and abs(x - origin["here"][0]) <= 2
            and abs(y - origin["here"][1]) <= 8)


def _scout_restore_probe(r, origin, stats):
    """Reject a still-sliding camera before reading every cell twice.

    Always capture a new full screen and its OCR, including the battle
    button. A marker alone can veto this probe, never authorize a tap.
    """
    view = rogue_on_map(r, scout_position=True)
    frame, words, model = view
    if not model or not model.get("position_only"):
        return view
    if (not _same_scout_frame(r.e, view) or _panel_open(words)
            or not _scout_camera_near(model, origin)):
        stats["restore_moving"] += 1
        return view
    return _map_view(r.e, frame, words, scout_marker=view)


def _scout_restored(e, view, origin):
    """Early handoff only when the marker and the uncovered map are back in place."""
    if not _same_scout_frame(e, view) or _panel_open(view[1]):
        return False
    model = view[2]
    if model.get("position_only") or not _scout_camera_near(model, origin):
        return False
    if abs(model["here"][1] - origin["here"][1]) > 3:
        # The player marker bobs. Accept a small vertical shift only if
        # the whole directly observed lattice moves with it. No fill cells.
        def observed(m):
            return [(tuple(n["ij"]), n["label"], n["x"]-m["here"][0], n["y"]-m["here"][1])
                    for n in m["nodes"] if not n.get("inferred") and n.get("label")]
        old, new = observed(origin), observed(model)
        if (len(old) < 6 or len(old) != len(new) or len(set(n[0] for n in old)) != len(old)
                or len({n[0][0] for n in old}) < 3 or len({n[0][1] for n in old}) < 2
                or sorted(old) != sorted(new)):
            return False
    # If the original map extended behind the panel, insist on a live
    # node there too. A template fill cannot prove that the panel is gone.
    def exposed(m):
        return {tuple(n["ij"]) for n in m["nodes"] if n["x"] > 835 and not n.get("inferred")}
    right = exposed(origin)
    return not right or bool(right & exposed(model))


def _same_visible_lattice(origin, model):
    """An exact return to visible labelled cells can finish the camera wait early."""
    def visible(m):
        return [(tuple(n["ij"]), n["label"], n["x"], n["y"]) for n in m["nodes"]
                if not n.get("inferred") and n.get("label") not in (None, "", "空节点", "未知节点")]
    old, new = visible(origin), visible(model)
    return (len(old) >= 6 and len(old) == len(new) and len({k for k, *_ in old}) == len(old)
            and len({k[0] for k, *_ in old}) >= 3 and len({k[1] for k, *_ in old}) >= 2
            and any(x > 835 for _, _, x, _ in old) and sorted(old) == sorted(new))


def _close_node_panel(r, tries=2, *, current=None, verified=None, scout_origin=None, scout_stats=None):
    """Tap bare map until the node panel is gone (the map slides back to where it was).  -> closed?"""
    e = r.e
    for attempt in range(tries+1):
        if attempt == 0 and scout_stats is not None and _scout_panel_frame(e, current):
            frame, w2, m2 = current
            scout_stats["close_shared"] += 1
        elif attempt == 0 and _same_scout_frame(e, current):
            frame, w2, m2 = current
            if m2.get("position_only"):
                # Choosing a bare point requires the full map, not just the marker.
                frame, w2, m2 = _map_view(e, frame, w2)
        else:
            frame, w2, m2 = rogue_on_map(r)
        if any("出发前往" in d["t"] and d["x"] > 1000 for d in w2):
            return False
        if not _panel_open(w2):
            if verified is not None and m2 is not None:
                verified.append((frame, w2, m2))
            return True
        if attempt == tries or getattr(e, "dry", False):
            return False
        e.tap(*_map_blank(m2, w2))
        if (attempt == 0 and scout_origin and verified is not None and scout_stats is not None
                and not scout_stats["restore_retry"] and getattr(e, "frozen", None) is None):
            # Count capture and OCR toward the old 600 ms camera wait. On
            # any mismatch, finish the wait, recapture, and disable this
            # shortcut for the remainder of this scan.
            deadline = time.perf_counter() + .6
            time.sleep(.34)
            check = _scout_restore_probe(r, scout_origin, scout_stats)
            if any("出发前往" in d["t"] and d["x"] > 1000 for d in check[1]):
                raise FlowFail("侦察时出现待打的战斗，保留出发面板。")
            delay = deadline - time.perf_counter()
            if (delay > 0 and _scout_restored(e, check, scout_origin)
                    and _same_visible_lattice(scout_origin, check[2])):
                scout_stats["restore_exact"] += 1
                verified.append(check)
                return True
            if delay > 0:
                time.sleep(delay)
            if _scout_restored(e, check, scout_origin):
                scout_stats["restore_early"] += 1
                verified.append(check)
                return True
            scout_stats["restore_retry"] += 1
        else:
            time.sleep(.6)
    return False


def _node_content(label):
    return bool(label) and label not in ("空节点", "未知节点") and not label.startswith("当前位置")


def cover_update(e, floor_no, best, labels, read=()):
    """Remember what has been looked at on this floor.  best: an accepted, SURE placement (arkinfo.floor_best*);
    labels: {ij: label} seen now at standard zoom (one view, or a mapscan merge); read: the ijs whose panel a scout
    read.  Kept in the layout's own (row, col) cells, so it survives walking.  -> the store, or None (nothing kept).

    Thrown away when the floor / layout changes, after 3 h, when a cell that had content now shows other content or
    a visited / empty cell shows content again (a new run on the same layout), and by Engine.scene() on any page
    that only shows between runs (theme page, difficulty, squad pick, summary, home)."""
    pend = getattr(e, "rogue_cover_pending", None)
    if best is None or not best.get("sure"):
        if read:                                           # no layout to file them under yet: keep them by ij for
            e.rogue_cover_pending = {"floor": floor_no, "t": time.time(),      # a mapscan that follows at once
                                     "read": {tuple(ij): labels.get(ij) for ij in read}}
        return None
    r0, c0 = best["origin"]
    cell = lambda ij: (ij[1] + r0, ij[0] + c0)
    key = (floor_no, best["tpl"]["id"])
    now = time.time()
    st = getattr(e, "rogue_cover", None)
    fresh = st is None or st["key"] != key or now - st["t"] > 3 * 3600
    if not fresh:
        for ij, lab in labels.items():
            old = st["cells"].get(cell(ij))
            if old and _node_content(lab) and ((_node_content(old["label"]) and old["label"] != lab)
                                               or old["how"] == "empty"):
                fresh = True                               # other content, or content on a node that was empty
                break
    if fresh:
        st = {"key": key, "cells": {}, "t": now}
    read = {tuple(ij) for ij in read}
    if pend and pend["floor"] == floor_no and now - pend["t"] < 300 and pend["read"] \
            and all(labels.get(ij) == lab for ij, lab in pend["read"].items()):
        read |= set(pend["read"])                          # the scout just before, from the same spot
    e.rogue_cover_pending = None
    for ij, lab in labels.items():
        ij = tuple(ij)
        if ij not in best["tn"]:
            continue
        old = st["cells"].get(cell(ij))
        if ij == (0, 0) or lab.startswith("当前位置"):
            how = "here"
        elif lab == "空节点":
            if old and old["how"] in ("read", "seen"):
                continue                                   # visited since, or the selected node (it draws differently)
            how = "empty"
        elif lab == "未知节点":
            if old and old["how"] in ("read", "seen"):
                continue                                   # a weaker look at a node already known
            how = "unknown"
        else:
            how = "read" if ij in read or (old and old["how"] == "read" and old["label"] == lab) else "seen"
        st["cells"][cell(ij)] = {"label": lab, "how": how}
    st["cells"][(r0, c0)] = {"label": "当前位置", "how": "here"}
    st["t"] = now
    e.rogue_cover = st
    return st


def cover_report(e, best):
    """-> (whole, text): is every node of the floor's layout looked at (panel read / type seen / empty)?"""
    st = getattr(e, "rogue_cover", None) or {"cells": {}}
    r0, c0 = best["origin"]
    t = best["tpl"]
    n_read = n_empty = 0
    seen, missing = [], []
    for (i, j) in sorted(best["tn"], key=lambda v: (v[0], v[1])):
        if (i, j) == (0, 0):
            continue
        c = st["cells"].get((j + r0, i + c0))
        how = c["how"] if c else None
        if how == "read":
            n_read += 1
        elif how in ("empty", "here"):
            n_empty += 1
        elif how == "seen":
            seen.append(f"{c['label']}[{arkinfo._rel(i, j)}]")
        else:
            missing.append(f"[{arkinfo._rel(i, j)}]")
    text = (f"整层{len(best['tn'])}个节点(版型 {t['id']}, {t['rows']}行×{t['cols']}列, 含自己); 点开读过{n_read}个"
            + (f", 空节点{n_empty}个" if n_empty else "")
            + (f", 只看到类型没点开{len(seen)}个: {' '.join(seen)}" if seen else "")
            + (f", 还没看到{len(missing)}个: {' '.join(missing)}" if missing else ""))
    return (not missing), text, len(seen)


# nodes whose panel only repeats the map label (no stage name, no shop list, no cost): type known = looked at
SCOUT_PLAIN = ("曲折密道", "安全的角落", "未知的诡秘", "未知的凶戾")


def _scout_measure(stats, key, fn, *args, **kwargs):
    before = time.perf_counter()
    result = fn(*args, **kwargs)
    stats[key] += (time.perf_counter()-before)*1000
    stats[key+"_count"] += 1
    return result


def _scout_marker_frame(e, initial, panel):
    """Relocate a node on a *new* capture, without OCR of every label on the floor.

    Only available within one scout after a successful panel read. Validate
    both images against the original map HUD and re-read the live action area.
    Missing markers, a moving camera or changed controls require a full pass.
    """
    if not initial or not _fresh_scout_frame(e, panel):
        return None
    import cv2
    import numpy as np
    ref, old = initial[0], panel[0]
    if getattr(ref, "shape", None) != (720, 1280, 3) or getattr(old, "shape", None) != ref.shape:
        return None
    if any("出发前往" in d["t"] for d in panel[1]):
        raise FlowFail("侦察时出现待打的战斗，保留出发面板。")
    def same_text(a, b, y, h, x, w):
        # Check the bright strokes, not the swaying background behind them.
        a = a[y:y+h, x:x+w, 1]
        b = b[y:y+h, x:x+w, 1]
        mask = (a > 175) | (b > 175)
        return np.count_nonzero(mask) >= 60 and np.count_nonzero((cv2.absdiff(a, b) > 32) & mask) <= 8
    new = e.cap()
    if (new is old or getattr(new, "shape", None) != ref.shape
            or not same_text(ref, new, 9, 47, 153, 258)
            or not same_text(ref, new, 8, 51, 1100, 152)
            or not same_text(old, new, 106, 75, 918, 175)):
        return None
    markers = [arkinfo.rogue_map(e, img, [], 820, scout_position=True) for img in (old, new)]
    if not all(m and m.get("position_only") and m["zoom"] == 1.0 for m in markers):
        return None
    (x, y), (xx, yy) = (m["here"] for m in markers)
    if abs(x-xx) > 1 or abs(y-yy) > 3:
        return None
    buttons = e.ocr(new, (880, 495, 400, 109))
    if any("出发前往" in d["t"] for d in buttons):
        raise FlowFail("侦察时出现待打的战斗，保留出发面板。")
    if not _fresh_scout_frame(e, (new, buttons, None)):
        return None
    model = dict(markers[1], panel_crop=True)
    return new, buttons, model


def scout_collect(r, todo, close=True, *, initial=None, stats=None, overview=False, flexible=False):
    """Tap each node of `todo` (nodes of a map model read with NO panel open) and read its panel.
    -> [(node, panel info | None, why it failed, last tap point)].  Shared by `scout` and `ark rogue`'s map read.

    The whole map slides ~150 px to the left while a node panel is open (live 11-12, 084635 → 084637: the player
    539 → 390), so a point read before the first tap is wrong for every later one: each node is found again by its
    lattice cell (columns / rows from the player) on a fresh read.  A panel counts only when its title carries the
    node's map label and it differs from the previous node's panel; the previous text is never reused."""
    e = r.e
    stats = stats if stats is not None else Counter()
    current, ready = None, [initial] if initial is not None else []
    panel_expected = False
    origin = (initial[2] if initial and initial[2] and initial[2].get("zoom") == 1.0
              and not initial[2].get("position_only") and not _panel_open(initial[1]) else None)

    def close_panel():
        nonlocal current, panel_expected
        ready.clear()
        if current and (current[2] or {}).get("panel_crop"):
            current = None  # closing needs the complete screen and its safe blank spot
        if panel_expected and current and not _panel_open(current[1]):
            current = None   # a missing panel label after a tap deserves an independent read
        closed = _scout_measure(stats, "close", _close_node_panel, r, current=current, verified=ready,
                                scout_origin=origin, scout_stats=stats)
        panel_expected = not closed
        current = None
        return closed

    def where(n):
        nonlocal current
        checked = ready.pop() if ready else None
        if _same_scout_frame(e, checked):
            current = checked
            stats["shared"] += 1
        else:
            current = None
            if origin and panel_expected and getattr(r, "_last_node_panel", None):
                current = _scout_measure(stats, "marker", _scout_marker_frame, e, initial, r._last_node_panel)
            if current is None:
                current = _scout_measure(stats, "locate", rogue_on_map, r, scout_position=True)
            else:
                stats["marker_ok"] += 1
        _, w2, m2 = current
        if any("出发前往" in d["t"] and d["x"] > 1000 for d in w2):
            raise FlowFail("侦察时出现待打的战斗，保留出发面板。")
        if m2 is None:
            return None
        return point(n, m2, panel_expected or _panel_open(w2))

    def point(n, m2, opened):
        hx, hy = m2["here"]
        step = arkinfo.ROGUE_STEP * (m2.get("zoom") or 1.0)
        i, j = n["ij"]
        hit = next((x for x in m2["nodes"] if tuple(x["ij"]) == (i, j)), None)
        x, y = (hit["x"], hit["y"]) if hit else (int(round(hx + i * step)), int(round(hy + j * step)))
        return x, y, opened

    def obstructed(x, y, opened):
        return (y > 612 or y < 100 or x < 55 or x > (815 if opened else 1255)
                or arkinfo._map_blocked(x, y, 820 if opened else arkinfo.MAP_RIGHT))

    def fits(n, info):
        lab = n["label"]
        txt = (info.get("kind") or "") + "|" + (info.get("name") or "")
        occupied = re.search(r"居民[”」\"]?占领了([^，。|]+?)节点", info.get("desc") or "")
        if occupied and occupied.group(1) == lab:
            return True
        if "居民" in lab and "据点" in lab and re.search(r"清除[“「\"]?居民[”」\"]?据点后", info.get("desc") or ""):
            return True
        if lab in ("作战", "紧急作战", "险路恶敌"):
            # Substring matching made 紧急作战 count as 作战 on the next tile.
            return info.get("kind") == lab
        if lab in ("未知节点", "空节点") and "空白" in txt:
            return True                                  # an empty node the map could not name: its panel says 空白
        return lab in txt or any(part and part in lab for part in ((info.get("kind") or ""), (info.get("name") or "")) if len(part) >= 2)

    def sig(info):
        return (info.get("kind"), info.get("name"), (info.get("desc") or "")[:24], info.get("cost"))

    def where_back(n):
        # A node panel moves the camera to the chosen node: after a far one the player can be out of view, and
        # every node after it was given up on without a tap (live 11-13 F4 floor-4-11: after 险路尽头[←4↓2] the
        # five nodes that followed, three scouts in a row).  Close the panel so the map goes back; still no
        # player -> the locate button (55,515) once.
        pos = where(n)
        if pos is not None or getattr(e, "dry", False):
            return pos
        close_panel()
        pos = where(n)
        if pos is None:
            _scout_measure(stats, "tap", e.tap, 55, 515)
            _scout_measure(stats, "wait", time.sleep, 0.9)
            pos = where(n)
        return pos

    out, prev_sig, prev_label = [], None, None
    queue = list(todo) if flexible else todo
    for index, n in enumerate(queue):
        info, why, at = None, "", None
        # Consecutive battles can be read without an extra close + recenter.
        # A generic event title or a changed cost is never evidence of a new battle.
        switch = (overview and prev_label == n["label"] and prev_label in ("作战", "紧急作战")
                  and not n.get("badge") and out and out[-1][1] and not out[-1][0].get("badge")
                  and prev_sig[0] == prev_label and prev_sig[1] != prev_label)
        if prev_label == n["label"] and not switch and not close_panel():
            out.append((n, None, "上一个同名节点面板没有关闭，未复用详情", None))
            continue
        for attempt in range(3):
            pos = where_back(n)
            if pos is None:
                why = "地图读不出自己的位置(关了面板、点了定位键 55,515 还是找不到小人)"
                _scout_measure(stats, "wait", time.sleep, 0.4)
                continue
            x, y, was_open = pos
            # In an unsigned survey, an open panel can hide the planned
            # node. Read another visible target on this very same capture
            # before closing. Never reuse a stale panel, skip a node or
            # change a signed request's order. Each panel still needs its
            # own matching, different title.
            if (flexible and was_open and not attempt and not switch and out and out[-1][1]
                    and obstructed(x, y, True) and _same_scout_frame(e, current)
                    and current[2].get("zoom") == 1.0):
                for alt in range(index+1, len(queue)):
                    other = queue[alt]
                    if other.get("inferred") or other["label"] == prev_label:
                        continue
                    pos = point(other, current[2], True)
                    if obstructed(*pos):
                        continue
                    queue.insert(index, queue.pop(alt))
                    n, (x, y, was_open) = other, pos
                    stats["visible_first"] += 1
                    break
            if x > 815 and was_open:                      # under the open panel: close it (tap bare map) and look again
                close_panel()
                why = "节点在面板下面, 先关了面板"
                continue
            # With a panel open the camera also follows the chosen node: a node at the bottom of the map can end up
            # under the bottom bar (live 11-13 F3: 未知的凶戾 at 538,544 was tapped at 457,660 — on the bar, three
            # scouts in a row).  Never tap outside the map area: close the panel so the map goes back, look again.
            off_map = obstructed(x, y, was_open)
            if off_map and was_open:
                close_panel()
                why = "开着面板时镜头把这个节点移到了底栏 / 顶栏那边, 先关了面板"
                continue
            if off_map:
                at, why = None, f"节点在 {x},{y}: 不在能点的地图范围里(底栏 / 顶栏 / 行动力框挡着), 没有点 — 拖一下地图或 mapscan"
                break
            if attempt == 2 and y <= 604 and not arkinfo._map_blocked(x, y+8, 820 if was_open else arkinfo.MAP_RIGHT):
                y += 8
            at = (x, y)
            current = None
            _scout_measure(stats, "tap", e.tap, *at)
            panel_expected = True
            got = None
            r._last_node_panel = None
            last = time.perf_counter()
            verify_switch = switch and was_open
            candidate = None
            t_end = last + (.78 if verify_switch else 1.6)
            matched = False
            while last + .12 <= t_end and time.perf_counter() < t_end:
                # Keep the first animation wait. For retries count capture and
                # OCR toward the poll interval instead of sleeping on top of them.
                delay = last + .12 - time.perf_counter()
                if delay > 0:
                    _scout_measure(stats, "wait", time.sleep, delay)
                last = time.perf_counter()
                got = _scout_measure(stats, "panel", rogue_panel, r)
                # The title can appear a frame before the type. A "?·失与得"
                # would invalidate the entire incremental check downstream.
                matched = bool(got.get("name") and got.get("kind") and fits(n, got)
                               and (sig(got) != prev_sig or n["label"] == prev_label))
                if verify_switch:
                    # Two separate captures must agree on a different stage.
                    new_name = (got["name"] if matched and got["kind"] == prev_label
                                and got["name"] not in (prev_sig[1], prev_label) else None)
                    matched = bool(new_name and candidate == new_name)
                    candidate = new_name
                if matched:
                    break
            if matched:
                info = got
                break
            # A stale or mismatched panel must not be the basis for a fast
            # marker lookup on either a retry or the next node.
            r._last_node_panel = None
            why = ("面板没有出现" if not got or not (got.get("name") or got.get("kind")) else
                   "面板标题或类型没有读全" if not (got.get("name") and got.get("kind")) else
                   f"面板显示的是别的节点({got.get('kind') or '?'}·{got.get('name') or '?'})" if not fits(n, got) else "面板和上一个节点一样没变")
            if getattr(e, "dry", False):
                break
            if verify_switch:
                if not close_panel():
                    why = "同类关卡切换未核实且面板未关闭，未复用详情"
                    break
                switch = False
        if info:
            prev_sig, prev_label = sig(info), n["label"]
        out.append((n, info, why, at))
    if close:
        close_panel()
    return _scout_restore(todo, out) if flexible else out


def _survey_zone(e, words, model, args):
    """Corroborate an already verified source, never promote a weak fit on its own."""
    values = [s[5:] for s in args if s.startswith("zone=")]
    if (len(values) != 1 or not re.fullmatch(r"-?\d{1,2}:-?\d{1,2}:[23]", values[0])
            or getattr(e, "frame", None) is None):
        return None
    x, y, radius = map(int, values[0].split(":"))
    if not any(arkinfo._cx(w) >= 655 and w["t"] in arkinfo.ROGUE_FLOOR_NO
               for w in arkinfo.words_in(words, (500, 5, 340, 40))):
        return None
    fit = arkinfo.utopia_cover(e.frame, model)
    if (not fit or tuple(fit["src"]) != (x, y) or fit["reach"] != radius
            or fit["score"] - fit["second"] < arkinfo.UTOPIA_FIT_LEAD):
        return None
    return [x, y, radius]


def _scout_focus(e, words, model, args, limit):
    """Bind a panel-only request to the full graph, current marker and all visible badges."""
    import hashlib
    requested = [s[6:] for s in args if s.startswith("focus=")]
    proofs = [s[6:] for s in args if s.startswith("proof=")]
    overview = "overview" in args
    if overview and any(re.search("切换移动|加工品已损毁", w.get("t", "")) for w in words):
        return None  # the top-right banner can cover a label even with a legible HUD
    zone_requested = any(s.startswith("zone=") for s in args)
    zone = _survey_zone(e, words, model, args) if overview and zone_requested else None
    if (len(requested) != 1 or len(proofs) != 1 or model.get("zoom") != 1.0 or _panel_open(words)
            or model.get("weak") or model.get("inferred") or any(n.get("inferred") for n in model["nodes"])
            or (zone_requested and not zone)
            or (not zone and any("实托邦" in w.get("t", "") for w in words))
            or arkinfo.rogue_move_panel_open(words)):
        return None
    if requested[0] == "screen" and overview:
        cells = []
    elif re.fullmatch(r"-?\d{1,2}:-?\d{1,2}(?:,-?\d{1,2}:-?\d{1,2})*", requested[0]):
        cells = [tuple(map(int, part.split(":"))) for part in requested[0].split(",")]
    else:
        return None
    floor = arkinfo.rogue_floor_no(words)
    best = arkinfo.floor_best(e, model, floor) if floor else None
    nodes = {tuple(n["ij"]): n for n in model["nodes"]}
    if (not best or not best.get("sure") or best.get("island") or len(nodes) != len(model["nodes"])
            or (0, 0) not in nodes or nodes.keys() != set(best["tn"])
            or {frozenset(edge) for edge in model["edges"]} != set(best["te"])
            or len(cells) > limit or len(set(cells)) != len(cells)
            or any(c not in nodes or c == (0, 0) or nodes[c].get("inferred")
                   or not _node_content(nodes[c]["label"]) for c in cells)):
        return None
    # Empty junctions can carry a beast badge, but have no panel. Every
    # occupied content node and base must be in the ordered panel request.
    for ij, n in nodes.items():
        if ij == (0, 0):
            continue
        if n.get("badge") and n.get("badge") not in arkinfo.BADGE_SHORT:
            return None
        if n.get("badge") == "other":
            return None
        if n.get("badge") == "beast" or "据点" in n["label"]:
            if n.get("inferred") or (n["label"] != "空节点" and ij not in cells):
                return None
    rows = [[*ij, "○" if n["label"] == "空节点" else n["label"],
             arkinfo.BADGE_SHORT.get(n.get("badge"), "")] for ij, n in sorted(nodes.items()) if ij != (0, 0)]
    row, col = best["origin"]
    proof = [floor, best["tpl"]["id"], [col, row], rows, sorted(sorted(edge) for edge in model["edges"]), cells]
    if overview:
        proof.append(["overview", zone])
    token = hashlib.sha256(json.dumps(proof, separators=(",", ":")).encode()).hexdigest()
    if token != proofs[0]:
        return None
    return [nodes[c] for c in cells], token


def _scout_order(todo):
    """Keep the first tap. Separate identical labels to avoid closing and reopening the panel."""
    order, rest = list(todo[:1]), list(todo[1:])
    counts = Counter(n["label"] for n in rest)
    while rest:
        prev = order[-1]
        # If one name occupies over half the remaining slots, take it now
        # whenever possible. Otherwise we can run out of separators at the end.
        majority = next((name for name, count in counts.items() if 2 * count > len(rest)), None)

        def priority(i):
            n = rest[i]
            return (n["label"] == prev["label"], majority is not None and n["label"] != majority,
                    abs(n["x"] - prev["x"]) + abs(n["y"] - prev["y"]), i)

        node = rest.pop(min(range(len(rest)), key=priority))
        order.append(node)
        counts[node["label"]] -= 1
    return order


def _scout_restore(todo, rows):
    """The collector returns the original node object even when its panel failed."""
    by_node = {id(row[0]): row for row in rows}
    if len(rows) != len(todo) or len(by_node) != len(todo) or set(by_node) != set(map(id, todo)):
        raise FlowFail("scout: 侦察结果与目标节点无法逐一对应，请重新侦察")
    return [by_node[id(n)] for n in todo]


def rogue_scout(r, args):
    """scout [n=12]: tap each labelled node on the map and read its type, name and description (no movement)."""
    e = r.e
    t0 = time.perf_counter()
    limit = next((int(m[1]) for a in args for m in [re.fullmatch(r"n=(\d+)", a)] if m), 12)
    frame, words, model = rogue_on_map(r)
    if model is None:
        raise FlowFail("scout: 没在地图上找到自己的小人(移动动画中? 等 1 秒; 不在画面里? tap 55,515 定位; 放大视图? tap 55,573 缩小), 然后再试")
    if any("出发前往" in d["t"] and d["x"] > 1000 for d in words):
        raise FlowFail("scout: 当前节点有一场事件带出来的战斗还没打(右下是“出发前往”): 先 tap 出发前往 打这一场; scout 会把这个面板关掉, 所以没动")
    focus = None
    if any(a.startswith(("focus=", "proof=")) for a in args):
        focus = _scout_focus(e, words, model, args, limit)
        if (not focus and "overview" in args and not getattr(e, "dry", False)
                and not _panel_open(words) and not arkinfo.rogue_move_panel_open(words)
                and any(re.fullmatch(r"proof=[0-9a-f]{64}", a) for a in args)):
            # A movement toast may obscure a single label. Re-read once
            # before falling back, without merging frames or touching the UI.
            frame, words, model = rogue_on_map(r)
            if model and not any("出发前往" in w["t"] and w["x"] > 1000 for w in words):
                focus = _scout_focus(e, words, model, args, limit)
        if not focus:
            r.say("scout 0个节点 (补读前地图核对未通过，未点开节点)")
            return
        if not focus[0]:
            r.say("scout 0个节点 (已复核全图节点、徽标和连线，无需打开详情)")
            r.say(f"  节点补读回执 {focus[1]}")
            return
    if _panel_open(words) and not getattr(e, "dry", False):
        # a panel left open: the map is slid ~150 px left and the selected node does not read as what it is
        verified = []
        _close_node_panel(r, current=(frame, words, model), verified=verified)
        f2, w2, m2 = verified[-1] if verified and _same_scout_frame(e, verified[-1]) else rogue_on_map(r)
        if m2 is not None:
            frame, words, model = f2, w2, m2
    panel_at_start = _panel_open(words)
    zoomed_out = False
    if model.get("zoom", 1.0) > 1.3 and not getattr(e, "dry", False):
        # live 11-12 09:15: the default view of a new floor (173 px between nodes) showed 5 of the floor's 10 nodes
        # and the line below still said "all seen".  Same as mapscan: read the floor at the standard zoom.
        e.tap(55, 573)
        time.sleep(0.9)
        f2, w2, m2 = rogue_on_map(r)
        if m2 is not None:
            frame, words, model, zoomed_out = f2, w2, m2, True
    todo = focus[0] if focus else [n for n in model["nodes"] if n["label"] != "空节点"
                                   and not n["label"].startswith("当前位置")][:limit]
    lines = []
    read_ij = []
    inside, weather = [], None
    empty_ij = []
    stats = Counter(setup=(time.perf_counter()-t0)*1000)
    targets = todo if focus else _scout_order(todo)
    rows = scout_collect(r, targets, close=False, initial=(frame, words, model), stats=stats,
                         overview=bool(focus and "overview" in args), flexible=not focus)
    # The last panel needs the same camera check as an intermediate one.
    # Count full-frame recognition toward the camera wait here as well.
    origin = model if not panel_at_start and model.get("zoom") == 1.0 and not model.get("position_only") else None
    closed = _scout_measure(stats, "close", _close_node_panel, r, verified=[],
                            scout_origin=origin, scout_stats=stats)
    for n, info, why, at in (rows if focus else _scout_restore(todo, rows)):
        steps = f"{n['steps']}步" if n["steps"] is not None else "无路线"
        if info and n["label"] == "未知节点" and "空白" in ((info.get("kind") or "") + (info.get("name") or "")):
            # live 11-13 11:49 (F3 [→1↑1]): an empty dot the map could not name; its panel reads 「空白·林间空地」
            empty_ij.append(tuple(n["ij"]))
            lines.append(f"{n['label']}@{n['x']},{n['y']}({steps}): {info['kind'] or '?'}·{info['name'] or '?'}"
                         + (" | ⚠实托邦范围内" if info.get("utopia") is not None else "")
                         + f" | 位置{n.get('rel') or '?'}" + (f" 路线{n['route']}" if n.get("route") else "")
                         + " | 这是空节点(面板写的是“空白”: 没有内容, 路过不触发事件; 已按空节点计入本层覆盖)")
            continue
        if info:
            read_ij.append(tuple(n["ij"]))
            if info.get("utopia") is not None:
                inside.append(n)
                weather = weather or (info["utopia"] if info["utopia"].get("name") else None)
            lines.append(f"{n['label']}@{n['x']},{n['y']}({steps}): {info['kind'] or '?'}·{info['name'] or '?'}"
                         + (" | ⚠实托邦范围内" if info.get("utopia") is not None else "")
                         + (f" | 位置{n.get('rel') or '?'}" + (f" 路线{n['route']}" if n.get("route") else ""))
                         + (f" | {info['desc'][:90]}" if info["desc"] else "")
                         + (f" | {info['go']['t']}(行动力{info['cost'] or '?'})" if info["go"] else " | 当前不能直接前往"))
        else:
            # never the previous node's text: say what happened instead
            lines.append(f"{n['label']}@{n['x']},{n['y']}({steps}): 点了没有出现详情 ({why or '没点成'}"
                         + (f"; 最后点的是 {at[0]},{at[1]}" if at else "") + ")")
    r.say(f"scout {len(lines)}个节点 [{(time.perf_counter() - t0) * 1000:.0f}ms] (没有移动; "
          + ("面板已关, 下面的节点坐标可以直接用" if closed else
             "⚠面板还开着: 面板开着时整张地图会左移约150px, 下面的坐标是面板关着时的 — 先点地图空白处关面板") + ")")
    if zoomed_out:
        r.say("  (先把刚进新一层的放大视图缩小了: tap 55,573 — 下面的坐标是缩小后的)")
    for line in lines:
        r.say("  " + line)
    r.say(f"  侦察分段(ms): 准备 {stats['setup']:.0f} | 定位 {stats['locate']:.0f}({stats['locate_count']}次)"
          f" | 点击 {stats['tap']:.0f}({stats['tap_count']}次) | 等待 {stats['wait']:.0f}"
          f" | 详情识别 {stats['panel']:.0f}({stats['panel_count']}次) | 关面板及复核 {stats['close']:.0f}"
          f"({stats['close_count']}次) | 直接使用刚核对的地图 {stats['shared']}次"
          f" | 关闭前复用整帧 {stats['close_shared']}次 | 镜头提前归位 {stats['restore_early']}次"
          f" | 等待归位重读 {stats['restore_retry']}次 | 归位前跳过重复建图 {stats['restore_moving']}次"
          f" | 先读可见节点 {stats['visible_first']}次"
          f" | 双帧定位 {stats['marker']:.0f}({stats['marker_ok']}/{stats['marker_count']}次)")
    if focus:
        # The pilot also knows which entries require labels only. Do not
        # claim a full scout based on the daemon's independent coverage cache.
        if closed and len(read_ij) == len(todo) and (not inside or any(s.startswith("zone=") for s in args)):
            r.say(f"  节点补读回执 {focus[1]}")
        return
    # Was that every node of the floor?  (user, 11-12: 「在每层做路线决策之前都要看所有的节点，根据所有节点以及其他信息，综合决定路线」)
    # The ✓ needs all of: the standard zoom, a layout that fits what is on screen without a single conflict, and
    # every node of that layout looked at (panel read here or earlier on this floor / type seen by a mapscan / an
    # empty node).  Anything less is ⚠ with the reason.  (live 11-12 09:15: a ✓ on 5 of 10 nodes.)
    try:
        failed = sum(1 for ln in lines if "点了没有出现详情" in ln)
        # ... of those, the ones whose panel says nothing the map label does not (no stage name, no price): knowing
        # the type is all there is to know, so they do not hold the ✓ back (ARK_REQUESTS 11-13 13:00 (b))
        plain = [ln.split("@")[0].strip() for ln in lines if "点了没有出现详情" in ln and ln.split("@")[0].strip() in SCOUT_PLAIN]
        skipped = len([n for n in model["nodes"] if n["label"] != "空节点" and not n["label"].startswith("当前位置")]) - len(todo)
        got = f"这次读了{len(lines) - failed}个有内容的节点" + (f", {failed}个没读到" if failed else "") \
              + (f", 还有{skipped}个超出 n={limit} 没点" if skipped > 0 else "")
        floor_no = arkinfo.rogue_floor_no(words)
        labels = {tuple(n["ij"]): n["label"] for n in model["nodes"]}
        for ij in empty_ij:
            labels[ij] = "空节点"
        if panel_at_start:
            r.say("  本层节点覆盖: " + got + "; 开始时有节点面板开着没关掉(被选中的那个节点认不出类型, 不能拿这张图数节点)"
                  " → ⚠ 还没看全: 先点地图空白处关掉面板, 再 `scout`")
        elif model.get("zoom", 1.0) > 1.3:
            cover_update(e, floor_no, None, labels, read_ij)
            r.say("  本层节点覆盖: " + got + "; 现在是放大视图(刚进新一层的默认视图), 这个视图看不全一层, 也对不准版型"
                  " → ⚠ 还没看全: 先 `tap 55,573` 缩小(或直接 `mapscan`, 它会自己缩小), 再 `scout`, 看全了再定路线")
        else:
            best = arkinfo.floor_best(e, model, floor_no)
            if best is None or not best["sure"]:
                cover_update(e, floor_no, None, labels, read_ij)
                r.say("  本层节点覆盖: " + got + "; "
                      + ("画面上这部分还对不出整层是哪种版型, 不知道这一层一共有几个节点" if best is None else
                         f"版型 {best['tpl']['id']} 只是基本吻合({best['bad']}处对不上), 不能拿它来数节点")
                      + " → ⚠ 还没看全: 先 `mapscan`(四个方向各拖一屏, 把整层扫进来; 它会接着核对), 看全了再定路线")
            else:
                cover_update(e, floor_no, best, labels, read_ij)
                whole, text, n_seen = cover_report(e, best)
                if whole and failed == len(plain) and skipped <= 0:
                    tail = " → ✓ 这一层的节点都看过了" + (f" (其中{n_seen}个只知道类型, 没点开详情)" if n_seen else "") + ", 可以定路线" \
                           + (f" (没点开的 {' '.join(sorted(set(plain)))} 面板里没有比名字更多的信息, 不影响)" if plain else "")
                elif whole:
                    tail = " → ⚠ 还没看全: 有节点点了没读到 / 没点, 再 `scout` 一次"
                else:
                    tail = " → ⚠ 还没看全: 先 `mapscan`(把画面外的节点扫进来) / 移动镜头后再 `scout`, 看全了再定路线"
                r.say("  本层节点覆盖: " + got + "; " + text + tail)
            if best is not None and best.get("island"):
                r.say("  " + arkinfo.island_note(best["island"], best.get("main"), floor_no))
    except Exception as ex:
        r.say(f"  本层节点覆盖: 没算出来({type(ex).__name__}) → ⚠ 还没看全: 先 `mapscan` 再定路线")
    if inside:
        # the 理想源 is the emergency fight in the middle of the affected nodes (they all lie within 2-3 tiles of it)
        cand = [n for n in inside if any(k in n["label"] for k in ("紧急", "凶戾"))]
        r.say("  实托邦: " + (arkinfo.weather_text(weather) or "种类没读清") + " | 范围内的节点: "
              + " ".join(f"{n['label']}@{n['x']},{n['y']}[{n.get('rel', '')}]" for n in inside)
              + (" | 理想源多半是: " + " ".join(f"{n['label']}@{n['x']},{n['y']}" for n in cand) if cand else
                 " | 理想源不在这些有名字的节点里(看地图上带触手/波纹的红色紧急节点, 或 mapscan 后再 scout)"))


def wait_go(r, timeout=4.0):
    """After tapping a map node: the panel's 前往 button.  -> the word (tap its centre), "blocked" (无法抵达), or None.
    Looks at the whole screen (the read `see` / `wait` use) and at the button's own box: live 11-12 the box-only read
    missed a button that a plain `wait 步行前往` found a moment later."""
    e = r.e
    t_start = time.perf_counter()
    t_end = t_start + timeout
    while True:
        frame, words = e.screen(fresh=True)
        go = next((d for d in words if "前往" in d["t"] and d["x"] > 1000 and d["y"] > 480), None)
        if go is None:
            try:
                go = next((d for d in e.ocr(frame, (1000, 500, 280, 110)) if "前往" in d["t"]), None)
            except Exception:
                go = None
        if go is not None:
            return go
        if any("无法抵达" in d["t"] and d["x"] > 900 for d in words) and time.perf_counter() - t_start >= 0.9:
            return "blocked"                             # (not at once: the panel may still be turning over)
        if time.perf_counter() >= t_end:
            return None
        time.sleep(0.12)


def rogue_move(r, args):
    """move <节点名|x,y>: walk along the connected path, one node at a time, until something opens."""
    e = r.e
    t0 = time.perf_counter()
    if not args:
        raise FlowFail("usage: move <节点名|x,y>   (on the roguelike map)")
    spec = " ".join(args)
    frame, words, model = rogue_on_map(r)
    if model is None:
        raise FlowFail("move: 没在地图上找到自己的小人(移动动画中? 等 1 秒; 不在画面里? tap 55,515 定位; 放大视图? tap 55,573 缩小), "
                       "然后再试; 或手动: tap 目标相邻节点 → tap 步行前往")
    m = re.fullmatch(r"(\d+)\s*,\s*(\d+)", spec)
    cands = [n for n in model["nodes"] if not n["label"].startswith("当前位置")]
    if m:
        x, y = int(m[1]), int(m[2])
        cands = sorted((n for n in cands if abs(n["x"] - x) <= 45 and abs(n["y"] - y) <= 45), key=lambda n: abs(n["x"] - x) + abs(n["y"] - y))
    else:
        cands = [n for n in cands if norm(spec) in norm(n["label"])]
        cands.sort(key=lambda n: (n["steps"] is None, n["steps"] or 0))
    if not cands:
        raise FlowFail(f"no node matching {spec} on the map")
    target = cands[0]
    if target["steps"] is None:
        raise FlowFail(f"{target['label']}@{target['x']},{target['y']} has no connected route from the current position")
    tx, ty, label = target["x"], target["y"], target["label"]
    walked = []
    for _ in range(10):
        frame, words, model = rogue_on_map(r)
        if model is None:
            break
        if any("出发前往" in d["t"] and d["x"] > 1000 for d in words):
            raise FlowFail("move: 当前节点有一场事件带出来的战斗还没打(右下是“出发前往”): 先 tap 出发前往 打这一场; "
                           "move 不会替你把它关掉" + (f" | 已经走了 {' → '.join(walked)}" if walked else ""))
        if any(("前往" in d["t"] and d["x"] > 1000) or ("无法抵达" in d["t"] and d["x"] > 900) for d in words) and not getattr(e, "dry", False):
            # a node panel is open (left by a tap / `scout`): its 前往 belongs to ANOTHER node and the map is slid
            # ~150 px left.  Close it first, so the button read after the tap below can only be this hop's.
            shift = model["here"][0]
            _close_node_panel(r)
            frame, words, model = rogue_on_map(r)
            if model is None:
                break
            tx += model["here"][0] - shift               # the target's point slides back with the map
        node = min(model["nodes"], key=lambda n: abs(n["x"] - tx) + abs(n["y"] - ty))
        if abs(node["x"] - tx) + abs(node["y"] - ty) > 60 or node["label"].startswith("当前位置") or not node["path"]:
            break                                          # arrived (or the target is no longer distinguishable)
        here0, ap0 = model["here"], rogue_ap(e, frame, words)
        nx, ny = node["path"][0]
        step_ij = None
        for cand in model["nodes"]:
            if abs(cand["x"] - nx) + abs(cand["y"] - ny) <= 12:
                step_ij = tuple(cand["ij"])
        go, taps = None, []
        for attempt in range(3):
            px, py = nx, ny
            if attempt:                                   # the panel may be open now: the map has slid ~150 px left
                _, _, m3 = rogue_on_map(r)
                if m3 is not None:
                    if step_ij is not None:
                        hx, hy = m3["here"]
                        st = 101.0 * (m3.get("zoom") or 1.0)
                        hit = next((c for c in m3["nodes"] if tuple(c["ij"]) == step_ij), None)
                        px, py = (hit["x"], hit["y"]) if hit else (int(round(hx + step_ij[0] * st)), int(round(hy + step_ij[1] * st)))
                    else:
                        px, py = nx + (m3["here"][0] - here0[0]), ny + (m3["here"][1] - here0[1])
            e.tap(px, py)
            taps.append(f"{px},{py}")
            go = wait_go(r, 3.0 if attempt == 0 else 2.0)
            if go is not None:
                break
        if go == "blocked":
            raise FlowFail(f"点了 {' → '.join(taps)}: 面板写“无法抵达”(不相邻 / 行动力不够 / 要加工品) — 没有移动")
        if not go:
            info = rogue_panel(r)
            raise FlowFail(f"点了节点 {' → '.join(taps)} 之后没有出现“前往”按钮"
                           + (f" (面板上是 {info.get('kind') or '?'}·{info.get('name') or '?'})" if info.get("name") or info.get("kind") else " (面板没开)")
                           + " — 没有移动; 手动: tap 该节点 → wait 步行前往 → tap 它")
        e.tap(*centre(go))
        moved, t_end = False, time.perf_counter() + 12
        while time.perf_counter() < t_end:
            time.sleep(0.4)
            frame, words, model2 = rogue_on_map(r)
            if model2 is None:
                if r.is_loading() or not words:
                    continue
                moved = True                               # a page opened (battle prep, event, shop ...)
                break
            if any("前往" in d["t"] and d["x"] > 1000 for d in words):
                continue                                   # still showing the move preview
            ap1 = rogue_ap(e, frame, words)
            h1 = model2["here"]
            if abs(h1[0] - nx) + abs(h1[1] - ny) < 40:     # the camera stayed: the marker is now on that node
                moved = True
            elif ap0 is not None and ap1 is not None and ap1 < ap0:   # the camera re-centred on the player
                tx, ty = tx - (nx - here0[0]), ty - (ny - here0[1])
                moved = True
            if moved:
                break
        if not moved:
            raise FlowFail(f"pressed 前往 towards {nx},{ny} but the position did not change")
        walked.append(f"{nx},{ny}")
        e.rogue_cover_pending = None
        if model2 is None:
            break
    frame, words = e.screen(fresh=True)
    sc = e.scene(frame, words)
    r.say(f"move {label}: 走了{len(walked)}步 ({' → '.join(walked) or '未移动'}) | 现在 scene={sc} [{(time.perf_counter() - t0) * 1000:.0f}ms]")
    r.dumped = False


# ============================================================================================
# Roguelike: scan the whole floor by panning the map; choose an encounter option
# ============================================================================================
def _dir(a, b):
    return {(1, 0): "→", (-1, 0): "←", (0, 1): "↓", (0, -1): "↑"}.get((b[0] - a[0], b[1] - a[1]), "?")


def _mapscan_shift(known, nodes):
    """Resolve a markerless frame from two different landmarks with one common translation."""
    votes = {}
    for node in nodes:
        name = node["label"]
        if node.get("inferred") or name in ("未知节点", "空节点", "当前位置", "★我"):
            continue
        x, y = node["ij"]
        for (i, j), label in known.items():
            if label == name:
                votes.setdefault((i - x, j - y), set()).add(name)
    best = max((len(names) for names in votes.values()), default=0)
    winners = [shift for shift, names in votes.items() if len(names) == best]
    return winners[0] if best >= 2 and len(winners) == 1 else None


def _early_map_spill(e, floor, labels, links, badges):
    """Reject a detached cluster of blank dots only if the entire early layout
    was seen, including every edge. Later floors really can have a side area."""
    if floor not in (1, 2) or (0, 0) not in labels:
        return set()
    best = arkinfo.floor_best_of(e, labels, links, floor)
    if not best or not best["sure"] or not best.get("island"):
        return set()
    extra = set(best["island"])
    main = set(labels) - extra
    if ((0, 0) not in main or main != set(best["tn"]) or len(best["te"]) < 8
            or any(labels[ij] != "空节点" or set(badges.get(ij, ())) - {"无"} for ij in extra)
            or any((a in main) != (b in main) for a, b in links)
            or {frozenset((a, b)) for a, b in links if a in main} != set(best["te"])):
        return set()
    return extra


def _small_complete_map(e, words, model, *, marked=False):
    """Only the two early floors have no possible off-template ending island.
    Require every cell and edge to be observed without any inferred fill."""
    floor = arkinfo.rogue_floor_no(words)
    if (floor not in (1, 2) or not model or model.get("zoom") != 1.0 or model.get("weak")
            or model.get("inferred") or _panel_open(words) or arkinfo.rogue_move_panel_open(words)
            or any("实托邦" in w["t"] or "切换移动" in w["t"] for w in words)):
        return None
    cells = {}
    for n in model["nodes"]:
        x, y, ij = n["x"], n["y"], tuple(n["ij"])
        if (n.get("inferred") or (n.get("badge") and (not marked or n["badge"] not in ("acorn", "beast", "informant")))
                or "据点" in n["label"]
                or n["label"] in ("未知节点", "") or ij in cells
                or not (65 < x < arkinfo.MAP_RIGHT-40 and 115 < y < 585)
                or arkinfo._map_blocked(x+22, y-18, arkinfo.MAP_RIGHT)):
            return None
        cells[ij] = n["label"]
    graph = arkinfo.floor_best_of(e, cells, model["edges"], floor)
    edges = {frozenset(pair) for pair in model["edges"]}
    if (not graph or not graph["sure"] or graph.get("island") or (0, 0) not in cells
            or cells.keys() != set(graph["tn"]) or edges != set(graph["te"])):
        return None
    return floor, graph["tpl"]["id"], graph["origin"], cells, edges


def _pan_map(e, dx, dy):
    if callable(getattr(type(e), "pan_map", None)):
        e.pan_map(dx, dy)
        return
    e.drag(640, 380, 640 + dx, 380 + dy)
    e.settle(0.8, min_quiet=0.12)


def rogue_mapscan(r, args):
    """mapscan: pan the map in four directions, merge everything seen, and plan routes over the whole floor."""
    e = r.e
    t0 = time.perf_counter()
    frame, words, model = rogue_on_map(r)
    if model is not None and model.get("zoom", 1.0) > 1.3:
        # a new floor opens zoomed in; panning that view and stitching it gives a messy grid -> zoom out first
        e.tap(55, 573)
        time.sleep(0.9)
        frame, words, model = rogue_on_map(r)
        r.say("mapscan: 先把放大视图缩小(tap 55,573)")
    if model is not None and not getattr(e, "dry", False) and any(
            ("前往" in d["t"] and d["x"] > 1000 and "出发前往" not in d["t"]) or ("无法抵达" in d["t"] and d["x"] > 900) for d in words):
        _close_node_panel(r)                               # a node panel left open (not an event's fight: that one stays)
        frame, words, model = rogue_on_map(r)
    if model is None:
        raise FlowFail("mapscan needs the roguelike map (close the node panel / popups first)")
    if any("出发前往" in d["t"] and d["x"] > 1000 for d in words):
        raise FlowFail("mapscan: 当前事件有待打的战斗，保留出发面板")
    panel_at_start = any(("前往" in d["t"] and d["x"] > 1000) or "敌方情报" in d["t"] or ("无法抵达" in d["t"] and d["x"] > 900) for d in words)
    if arkinfo.rogue_move_panel_open(words):
        raise FlowFail("mapscan: 请先关闭移动方式面板")
    zoom = model.get("zoom", 1.0)
    floor_at_start = arkinfo.rogue_floor_no(words)
    here = model["here"]
    labels, edges = {}, set()
    blank_positions = {}
    badge_reads, outlines = {}, set()
    weather_seen = False

    def merge(m, anchored):
        nonlocal weather_seen
        shift = (0, 0) if anchored else _mapscan_shift(labels, m["nodes"])
        if shift is None:
            return False

        def cell(ij):
            return ij[0] + shift[0], ij[1] + shift[1]

        for n in m["nodes"]:
            ij = cell(n["ij"])
            old = labels.get(ij)
            if old is None or (old in ("空节点", "未知节点") and n["label"] not in ("空节点", "未知节点")):
                labels[ij] = n["label"]
            x, y = n["x"], n["y"]
            if (not panel_at_start and not n.get("inferred") and
                    60 < x < arkinfo.MAP_RIGHT - 38 and 112 < y < 590 and not arkinfo._map_blocked(x+22, y-18, arkinfo.MAP_RIGHT)):
                mark = arkinfo.BADGE_SHORT.get(n.get("badge"), "其他" if n.get("badge") else "无")
                badge_reads.setdefault(ij, set()).add(mark)
                if anchored and n["label"] == "空节点" and labels[ij] == "未知节点":
                    # An unread label is not evidence of an empty node. Require
                    # two positive dot reads from distinct anchored positions.
                    seen = blank_positions.setdefault(ij, [])
                    if any(max(abs(px-x), abs(py-y)) > 60 for px, py in seen):
                        labels[ij] = "空节点"
                    seen.append((x, y))
        edges.update((cell(a), cell(b)) for a, b in m["edges"])
        title = arkinfo.words_in(words, (500, 5, 340, 40))
        if anchored and not panel_at_start and any(arkinfo._cx(d) >= 655 and d["t"] in arkinfo.ROGUE_FLOORS
                                                   for d in title):
            weather_seen = True
            fit = arkinfo.utopia_cover(frame, m)
            if fit and fit["score"] >= arkinfo.UTOPIA_FIT_MIN and fit["score"] - fit["second"] >= arkinfo.UTOPIA_FIT_LEAD:
                outlines.add((fit["src"], fit["reach"]))
        return True

    merge(model, True)
    views = 1
    pans = ((-260, 0), (520, 0), (-260, 0), (0, -170), (0, 340), (0, -170))   # ends where it started
    paired = False
    if not (panel_at_start or weather_seen or getattr(e, "dry", False) or getattr(e, "frozen", None) is not None):
        signature = _small_complete_map(e, words, model)
        if signature is not None:
            f2, w2, m2 = rogue_on_map(r)
            if m2 is None or _panel_open(w2) or arkinfo.rogue_move_panel_open(w2):
                raise FlowFail("mapscan: 第二帧不再是可核对的地图，未拖动")
            if _small_complete_map(e, w2, m2) == signature:
                frame, words, here = f2, w2, m2["here"]
                merge(m2, True)
                paired, views = True, 2
            elif arkinfo.rogue_floor_no(w2) == signature[0] and m2.get("zoom") == 1.0:
                # A less clear second capture needs the full scan. Never
                # blend labels from the discarded position into its result.
                labels.clear()
                edges.clear()
                badge_reads.clear()
                blank_positions.clear()
                outlines.clear()
                frame, words, here = f2, w2, m2["here"]
                merge(m2, True)
            else:
                raise FlowFail("mapscan: 楼层或缩放已变化，未拖动")
    # If residents are present we still need an independently shifted view.
    # Only omit the vertical sweep after the full graph is visible and matches
    # at two different camera positions and again on return.
    sweep = None
    if not (paired or weather_seen or panel_at_start or getattr(e, "dry", False)
            or getattr(e, "frozen", None) is not None):
        sweep = _small_complete_map(e, words, model, marked=True)
    shifted, early_return = False, False
    for index, (dx, dy) in enumerate(() if paired else pans, 1):
        _pan_map(e, dx, dy)
        frame, words = e.screen(fresh=not _fresh_scout_frame(e, (getattr(e, "frame", None), None, None)))
        now_floor = arkinfo.rogue_floor_no(words)
        if ((floor_at_start and now_floor and floor_at_start != now_floor)
                or arkinfo.rogue_move_panel_open(words) or (not panel_at_start and _panel_open(words))):
            raise FlowFail("mapscan: 扫描时楼层变化或面板遮挡，未继续拖动")
        m2 = arkinfo.rogue_map(e, frame, words, arkinfo.MAP_RIGHT, connect=False)
        anchored = m2 is not None
        if m2 is None:                                     # the player marker scrolled out of view: carry the anchor
            here = (here[0] + dx, here[1] + dy)
            m2 = arkinfo.rogue_map(e, frame, words, arkinfo.MAP_RIGHT, anchor=(here[0], here[1], zoom), connect=False)
        else:
            here = m2["here"]
        if m2 is not None and merge(m2, anchored):
            views += 1
            if (sweep and index <= 3 and anchored and not weather_seen and labels == sweep[3]
                    and {frozenset(p) for p in edges} == sweep[4]
                    and _small_complete_map(e, words, m2, marked=True) == sweep
                    and all(len(badge_reads.get(ij, ())) == 1 for ij in labels)):
                distance = max(abs(x-y) for x, y in zip(model["here"], m2["here"]))
                if index < 3 and distance > 80:
                    shifted = True
                if index == 3 and shifted and distance < 8:
                    early_return = True
                    break
    if not panel_at_start:
        spill = _early_map_spill(e, arkinfo.rogue_floor_no(words), labels, edges, badge_reads)
        if spill:
            for ij in spill:
                labels.pop(ij)
                badge_reads.pop(ij, None)
            edges = {(a, b) for a, b in edges if a not in spill and b not in spill}
            r.say(f"mapscan: 整层主图逐格核对完整，排除图外未连通的 {len(spill)} 个空点")

    # A mist outline can be ambiguous with the source off screen. Inspect each unresolved
    # cell from a fresh anchored viewport, keeping "couldn't read" distinct from an empty slot.
    panel_inside, panel_checked = set(), set()
    need_range = weather_seen and len(outlines) != 1
    unresolved = {ij for ij in labels if ij != (0, 0) and
                  (need_range or len(badge_reads.get(ij, ())) != 1 or "其他" in badge_reads.get(ij, ()))}
    if unresolved and not panel_at_start and not getattr(e, "dry", False):
        attempts = {}
        for index, delta in enumerate(((0, 0), *pans)):
            # Stop at home, never mid-sweep. A second pass is useful only
            # for cells which can still be inspected from a different angle.
            pending = {ij for ij in unresolved if len(attempts.get(ij, ())) < 2}
            if index in (1, 4) and not pending:
                break
            if delta != (0, 0):
                dx, dy = delta
                _pan_map(e, dx, dy)
            if not pending:
                continue
            initial = rogue_on_map(r)
            _, current_words, current = initial
            if _panel_open(current_words) or arkinfo.rogue_move_panel_open(current_words):
                raise FlowFail("mapscan: 补读时仍有面板遮挡，未继续拖动")
            if not current or current.get("zoom", 1.0) != zoom:
                continue
            if floor_at_start and arkinfo.rogue_floor_no(current_words) != floor_at_start:
                raise FlowFail("mapscan: 补读时未能核对原楼层")
            targets = []
            for n in current["nodes"]:
                ij, x, y = n["ij"], n["x"], n["y"]
                if (ij not in pending or n.get("inferred") or not (60 < x < 1250 and 110 < y < 600)
                        or arkinfo._map_blocked(x, y, arkinfo.MAP_RIGHT)
                        or any(max(abs(px-x), abs(py-y)) <= 55 for px, py in attempts.get(ij, ()))):
                    continue
                targets.append(n)
            if not targets:
                continue
            rows = scout_collect(r, _scout_order(targets), initial=initial, flexible=True)
            for n, info, _, _ in _scout_restore(targets, rows):
                attempts.setdefault(n["ij"], []).append((n["x"], n["y"]))
                if not info:
                    continue
                ij, desc = n["ij"], info.get("desc") or ""
                unresolved.discard(ij)
                panel_checked.add(ij)
                if info.get("utopia") is not None:
                    panel_inside.add(ij)
                if re.search(r"居民[”「」\"]?占领了[^，。|]+?节点", desc):
                    badge_reads[ij] = {"兽头"}
                if "据点" in (info.get("kind") or "") or re.search(r"清除[“「\"]?居民[”」\"]?据点后", desc):
                    if "居民" in (info.get("kind") or "") + desc:
                        labels[ij] = "“居民”据点"
    dropped = []
    try:                                                  # a link the floor's layout rules out (glow read as a line)
        edges, dropped, drop_tpl = arkinfo.floor_prune(e, labels, edges, arkinfo.rogue_floor_no(words))
    except Exception:
        dropped = []
    added, island, best0 = [], {}, None
    try:                                                  # the layout, when what was merged settles it: its links
        if not panel_at_start:                            # between two merged nodes that no view showed are there too
            best0 = arkinfo.floor_best_of(e, labels, edges, arkinfo.rogue_floor_no(words))
        if best0 is not None:
            island = best0.get("island") or {}
            if best0["sure"]:
                have = {frozenset(p) for p in edges}
                for pair in sorted(best0["te"], key=lambda p: sorted(p)):
                    a, b = sorted(pair)
                    if pair not in have and a in labels and b in labels:
                        edges.add((a, b))
                        added.append((a, b))
    except Exception:
        added, island, best0 = [], {}, None
    adj = {}
    for a, b in edges:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    dist, prev, queue = {(0, 0): 0}, {}, [(0, 0)]
    while queue:
        u = queue.pop(0)
        for v in adj.get(u, []):
            if v not in dist:
                dist[v], prev[v] = dist[u] + 1, u
                queue.append(v)
    lines = []
    if dropped:
        r.say(f"mapscan: 画面上像有连线、但整层版型({drop_tpl})里没有、已去掉 {len(dropped)} 条(图标之间的光晕 / 特效): "
              + " ".join(f"[{arkinfo._rel(*a)}]—[{arkinfo._rel(*b)}]" for a, b in dropped))
    if added:
        r.say(f"mapscan: 画面上没看清、按整层版型({best0['tpl']['id']})补上的连线 {len(added)} 条(下面的网格和步数已经算进去): "
              + " ".join(f"[{arkinfo._rel(*a)}]—[{arkinfo._rel(*b)}]" for a, b in added))
    for ij, label in sorted(labels.items(), key=lambda kv: (dist.get(kv[0], 99), kv[0][1], kv[0][0])):
        if ij == (0, 0) or label == "空节点":
            continue
        path, u = [], ij
        while u in prev:
            path.append(u)
            u = prev[u]
        path = [(0, 0)] + list(reversed(path))
        route = "".join(_dir(path[i], path[i + 1]) for i in range(len(path) - 1))
        steps = f"{dist[ij]}步:{route}" if ij in dist else ("不和本层地图相连, 走不到" if ij in island else "连线没看清")
        lines.append(f"{label}[{arkinfo._rel(*ij)}]({steps})")
    if early_return:
        r.say("mapscan: 横向移动前后与复位后节点、连线和徽记一致，省略纵向拖动")
    if paired:
        r.say("mapscan: 全层节点、连线和位置经两帧核对一致，未拖动地图")
    r.say(f"mapscan: 合并了{views}个视野, 共{len([l for l in labels.values() if l != '空节点'])}个有内容的节点 "
          f"[{(time.perf_counter() - t0) * 1000:.0f}ms] (★=我 ○=空节点 ·=此格无节点, ─ │=连通, 每格一步; 地图已拖回原位)")
    if (0, 0) not in labels:
        labels[(0, 0)] = "当前位置"
    try:
        arrow_ = {(1, 0): "→", (-1, 0): "←", (0, 1): "↓", (0, -1): "↑"}

        def route_of(ij):
            path, u = [], ij
            while u in prev:
                path.append(u)
                u = prev[u]
            chain = [(0, 0)] + path[::-1]
            return "".join(arrow_.get((chain[k + 1][0] - chain[k][0], chain[k + 1][1] - chain[k][1]), "?") for k in range(len(chain) - 1))
        graph_extra = arkinfo.graph_lines({ij: {"label": lab, "steps": dist.get(ij), "route": route_of(ij) if ij in dist else ""}
                                           for ij, lab in labels.items()}, edges)
    except Exception:
        graph_extra = []
    for row in arkinfo.rogue_grid(labels, edges):
        r.say("  " + row)
    r.say("  节点[相对位置](步数:路线): " + " ".join(lines))
    marks = {ij: next(iter(v)) for ij, v in badge_reads.items() if len(v) == 1}
    r.say("  全层徽记逐格: " + " ".join(f"[{arkinfo._rel(*ij)}]={mark}" for ij, mark in sorted(marks.items())))
    if panel_inside:
        r.say("  面板确认实托邦影响: " + " ".join(f"[{arkinfo._rel(*ij)}]" for ij in sorted(panel_inside)))
    residents = [arkinfo._rel(*ij) for ij, mark in marks.items() if mark == "兽头"]
    settlements = [arkinfo._rel(*ij) for ij, label in labels.items() if "居民" in label and "据点" in label]
    r.say(f"  流窜居民: {' '.join(residents) or '未见'} | 居民据点: {' '.join(settlements) or '未见'}"
          f" | 徽记已核对 {len(marks)}/{len(labels)} 格")
    if len(outlines) == 1:
        src, reach = next(iter(outlines))
        inside = [arkinfo._rel(*ij) for ij in sorted(labels) if abs(ij[0]-src[0])+abs(ij[1]-src[1]) <= reach]
        r.say(f"  全层实托邦: 理想源[{arkinfo._rel(*src)}] 半径{reach} | 覆盖(含理想源): {' '.join(inside)}")
    elif weather_seen:
        reason = "多视野冲突" if len(outlines) > 1 else "雾边未确认"
        r.say(f"  全层实托邦: {reason}，已读取 {len(panel_checked)} 个节点面板，"
              f"其中 {len(panel_inside)} 个明确写有实托邦影响")
    for ln in graph_extra:                                # every empty node with its links, and every link
        r.say("  " + ln)
    try:
        floor_no = arkinfo.rogue_floor_no(words)
        n_content = len([l for ij, l in labels.items() if _node_content(l)])
        best = arkinfo.floor_best_of(e, labels, edges, floor_no)
        if panel_at_start:
            r.say("  本层节点覆盖: 开始时有节点面板开着(被选中的节点认不出类型, 地图也被挡住一块), 这次不核对"
                  " → △ 没法核对: 关掉面板 / 打完这场事件战斗后再 `mapscan`")
        elif best is None or not best["sure"]:
            r.say("  本层节点覆盖: " + ("合并出来的图对不出整层是哪种版型" if best is None else
                                  f"合并出来的图和版型 {best['tpl']['id']} 只是基本吻合({best['bad']}处对不上)")
                  + f", 没法核对有没有漏; 四个方向各拖了一屏, 扫到的{n_content}个有内容的节点是目前能看到的全部"
                  + " → △ 没法核对: 按这些节点定路线, 走到新位置后再 `scout` / `mapscan` 补看")
        else:
            cover_update(e, floor_no, best, labels)
            whole, text, n_seen = cover_report(e, best)
            r.say("  本层节点覆盖: " + text
                  + ((" → ✓ 这一层的节点都看过了" + (f" (其中{n_seen}个只知道类型, 没点开详情; 在画面内的可以 `scout` 看详情)" if n_seen else "")
                      + ", 可以定路线") if whole else
                     " → ⚠ 还没看全: 上面“还没看到”的格子没扫到(被挡住 / 太远), 走近后再 `mapscan` / `scout`"))
            # nodes and links of the layout against what was merged; nodes no link reaches
            main = best.get("main", labels)
            got_e = {frozenset(p) for p in edges if p[0] in main and p[1] in main}
            miss_e = sorted((tuple(sorted(p)) for p in best["te"] if p not in got_e), key=lambda p: (p[0][1], p[0][0]))
            extra_e = sorted((tuple(sorted(p)) for p in got_e if p not in best["te"]), key=lambda p: (p[0][1], p[0][0]))
            miss_n = sorted(best["tn"] - set(main), key=lambda v: (v[1], v[0]))
            linked = {x for p in edges for x in p}
            lone = sorted((ij for ij in main if ij not in linked and ij != (0, 0)), key=lambda v: (v[1], v[0]))
            unreach = sorted((ij for ij in main if ij in linked and ij not in dist), key=lambda v: (v[1], v[0]))
            fmt = lambda ps: " ".join(f"[{arkinfo._rel(*a)}]—[{arkinfo._rel(*b)}]" for a, b in ps)
            cells = lambda vs: " ".join(f"[{arkinfo._rel(*v)}]" for v in vs)
            ok_all = not (miss_e or extra_e or miss_n or lone or unreach)
            r.say(f"  本层连线核对(版型 {best['tpl']['id']}): 节点 {len(set(main) & best['tn'])}/{len(best['tn'])}, "
                  f"连线 {len(got_e & best['te'])}/{len(best['te'])}"
                  + (f"(其中 {len(added)} 条是按版型补的)" if added else "")
                  + (f" | 版型里有、合并图里缺的节点 {len(miss_n)} 个: {cells(miss_n)}" if miss_n else "")
                  + (f" | 版型里有、合并图里缺的连线 {len(miss_e)} 条(一端的节点没扫到): {fmt(miss_e)}" if miss_e else "")
                  + (f" | 合并图里有、版型里没有的连线 {len(extra_e)} 条: {fmt(extra_e)}" if extra_e else "")
                  + (f" | 一条连线都没有的节点 {len(lone)} 个(读错 / 连线没看清): {cells(lone)}" if lone else "")
                  + (f" | 有连线但从当前位置走不到的节点 {len(unreach)} 个: {cells(unreach)}" if unreach else "")
                  + (" → ✓ 每个节点都有连线, 连线和版型一条不差, 可以在整层上规划路线" if ok_all else " → ⚠ 见上"))
        if best is not None and best.get("sure"):
            r.say(f"  版型 {best['tpl']['id']}({best['tpl']['rows']}行×{best['tpl']['cols']}列): " + arkinfo.layout_cell_note(best))
        if best is not None and best.get("island"):
            r.say("  " + arkinfo.island_note(best["island"], best.get("main"), floor_no))
    except Exception as ex:
        r.say(f"  本层节点覆盖: 没算出来({type(ex).__name__}) → △ 没法核对")
    r.say("# 走过去: `move 节点名`(目标在当前画面内时), 或按路线一格一格 `move x,y`")


def rogue_choose(r, args):
    """choose <n|选项文字>: pick an encounter option and confirm it.  An option that is not on screen is looked for
    by dragging the list both ways; one that sits at the very edge of the list is pulled into view first."""
    e = r.e
    if not args:
        raise FlowFail("usage: choose <序号|选项文字>   (on a roguelike encounter page)")
    spec = " ".join(args)
    dry = getattr(e, "dry", False)

    def read():
        frame, words = e.screen(fresh=True)
        if arkinfo._item_close(words):
            raise FlowFail("物品说明盖住事件页，未点击选项")
        right = sorted((d for d in words if d["x"] >= 780 and 58 <= d["y"] <= 610 and arkinfo.CJK.search(d["t"])), key=lambda d: d["y"])
        found = arkinfo.rogue_event_options(e, frame, words)   # option titles = dark text on the white banners
        if found:
            groups = [[o["title"]] for o in found[0]]
        else:
            groups, cur = [], []
            for d in right:
                if cur and d["y"] - (cur[-1]["y"] + cur[-1]["h"]) > 45:
                    groups.append(cur)
                    cur = []
                cur.append(d)
            if cur:
                groups.append(cur)
        return frame, words, right, groups

    def scroll(up):
        # up = show what is above (drag the list down); the list of four options is ~60 px taller than its window
        if up:
            e.drag(1040, 220, 1040, 560)
        else:
            e.drag(1040, 540, 1040, 240)
        e.settle(0.7, min_quiet=0.12)

    pick = lambda groups, text: next((g for g in groups if norm(text) in norm(g[0]["t"])), None)
    frame, words, right, groups = read()
    if not groups:
        raise FlowFail("no encounter options on this screen")
    notes = []
    if spec.isdigit():
        if not 1 <= int(spec) <= len(groups):
            raise FlowFail(f"there are only {len(groups)} options")
        g = groups[int(spec) - 1]
    else:
        g = pick(groups, spec)
        if g is None and not dry:
            # not on screen: the list can open scrolled (live 11-12 09:54, 险路尽头: 说服同伴 was above the window and
            # `swipe 1040,500 1040,250` only went further away from it) -> look above first, then below
            seen = [x[0]["t"] for x in groups]
            for up in (True, True, False, False, False):
                scroll(up)
                frame, words, right, groups = read()
                seen += [x[0]["t"] for x in groups if x[0]["t"] not in seen]
                g = pick(groups, spec)
                if g is not None:
                    notes.append("选项不在画面里, 把列表往" + ("下拖(看上面)" if up else "上滑(看下面)") + "后找到")
                    break
            if g is None:
                raise FlowFail(f"没有叫“{spec}”的选项 (列表上下都滑过了); 见到的选项: " + " / ".join(seen))
        if g is None:
            raise FlowFail(f"no option matching {spec}; options: " + " / ".join(x[0]["t"] for x in groups))
    x, y = centre(g[0])
    if (y < 100 or y > 600) and not dry:
        # at the very edge of the list (y~72 = right under the top bar): bring it well inside before tapping
        name = g[0]["t"]
        scroll(y < 100)
        frame, words, right, groups = read()
        g2 = next((q for q in groups if norm(q[0]["t"]) == norm(name)), None) or pick(groups, name)
        if g2 is None:
            raise FlowFail(f"选项“{name}”在列表边上(y={y}), 把列表拖了一下之后找不到它了 — 没有点; 先 see")
        g = g2
        notes.append(f"选项贴着列表边(y={y}), 先把列表拖了一下")
        x, y = centre(g[0])
    titles0 = [norm(q[0]["t"]) for q in groups]
    before = {d["t"] for d in right}
    want = norm(g[0]["t"])
    e.tap(x, y)
    # The ✓ must be THIS option's.  When another option was selected before, its "确定这么做？" stays where it was
    # for about half a second while the list rearranges, and the old code tapped that one (live 11-13 回滚文明:
    # `choose 复原藏品` confirmed 复原零件, which had been selected, and opened the parts page).  So: wait until the
    # tapped option reads as the chosen one, with its "确定这么做？" 40-95 px under its title, the same on two reads.
    sure, last, t_sel = None, None, time.perf_counter() + 3.0
    while not dry:
        time.sleep(0.25)
        frame, words = e.screen(fresh=True)
        if arkinfo._item_close(words):
            raise FlowFail("物品说明盖住事件页，未确认选项")
        s = next((d for d in words if "确定这么做" in d["t"]), None)
        f2 = arkinfo.rogue_event_options(e, frame, words)
        mine = next((o for o in (f2[0] if f2 else []) if norm(o["title"]["t"]) == want), None)
        good = (s is not None and mine is not None and mine.get("chosen")
                and 40 <= (s["y"] + s["h"] / 2) - (mine["title"]["y"] + mine["title"]["h"] / 2) <= 95)
        pos = (s["x"], s["y"]) if good else None
        if good and last is not None and abs(pos[0] - last[0]) <= 3 and abs(pos[1] - last[1]) <= 3:
            sure = s
            break
        last = pos
        if time.perf_counter() > t_sel:
            if f2:                                        # a page with option banners: never confirm blindly
                raise FlowFail(f"点了选项“{g[0]['t']}”, 3 秒内它没有变成选中状态(“确定这么做？”不在它下面): 没有点确认 — 先 see; "
                               "手动: 点它的标题, 等它展开, 再点它右边“确定这么做？”下方的 ✓")
            sure = s                                      # no banners readable (older layout): as before
            break
    if dry:
        frame, words = e.screen(fresh=True)
        sure = next((d for d in words if "确定这么做" in d["t"]), None)
    if sure:                                               # the ✓ sits 51 px under "确定这么做？"
        e.tap(sure["x"] + sure["w"] // 2, sure["y"] + sure["h"] // 2 + 51)
    else:
        e.tap(1225, y + 43)                                # older layout: confirm at the right end of the option row
    # Did it take?  "确定这么做？" gone AND the page is another one: other option titles (a result page keeps the
    # layout and often some of the words — live 11-12 the old "half of the words are gone" test said FAIL on a choice
    # that had worked), or no option banners at all, or another scene.
    t_end = time.perf_counter() + 8
    sure_now, titles1, sc = bool(sure), titles0, None
    while time.perf_counter() < t_end:
        time.sleep(0.3)
        frame, words = e.screen(fresh=True)
        sure_now = any("确定这么做" in d["t"] for d in words)
        f2 = arkinfo.rogue_event_options(e, frame, words)
        titles1 = [norm(o["title"]["t"]) for o in f2[0]] if f2 else []
        sc = e.scene(frame, words)
        now = {d["t"] for d in words if d["x"] >= 780 and 58 <= d["y"] <= 610 and arkinfo.CJK.search(d["t"])}
        if not sure_now and (titles1 != titles0 or sc not in ("rogue_run", "unknown") or len(now & before) < max(1, len(before) // 2)):
            break
        if dry:
            break
    else:
        if sure_now:
            raise FlowFail(f"点了选项“{g[0]['t']}”, 但“确定这么做？”还在: 确认没点上 — 再 see, 然后点它下方的 ✓ (或 tap {x},{y} 再 tap 1225,{y + 43})")
        raise FlowFail(f"点了选项“{g[0]['t']}”和确认, 8 秒后画面上还是同样的选项({' / '.join(q[0]['t'] for q in groups)}): 多半没选上 — 先 see 再决定, 不要直接重发")
    r.say(f"choose {g[0]['t']}: 已确认" + (" (" + "; ".join(notes) + ")" if notes else ""))

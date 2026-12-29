"""Scene-specific structured facts for arkd's screen dump (`# info:` lines).

Everything here reads the current frame only. Regions are 1280x720 and come from MAA's
own task definitions (OperProgress@*, MiniGame@MaterialSynthesis@*, StageDrops-*, UsePrts)
or from screens recorded on the real device.
"""
import json
import os
import re
from functools import lru_cache

STAGE_RE = re.compile(r"^(?=[A-Z0-9])[A-Z]{0,3}\d{0,2}-(?:[A-Z]{1,2}-)?\d{1,2}$")
CJK = re.compile(r"[一-鿿]")


def fix_code(t):
    return t.replace("—", "-").replace("–", "-").replace("_", "-").replace(" ", "").upper()


def inside(d, roi):
    x, y, w, h = roi
    cx, cy = d["x"] + d["w"] / 2, d["y"] + d["h"] / 2
    return x <= cx <= x + w and y <= cy <= y + h


def words_in(words, roi, pat=None):
    out = [d for d in words if inside(d, roi)]
    if pat is not None:
        out = [d for d in out if re.search(pat, d["t"])]
    return out


def first(words, roi, pat=None, group=0):
    for d in words_in(words, roi, pat):
        if pat is None:
            return d["t"]
        return re.search(pat, d["t"]).group(group)
    return None


def scores(e, frame, files, roi, method="ccoeff"):
    """Best score per template inside roi. ccoeff: higher is better; sqdiff: lower is better."""
    import cv2
    import numpy as np
    x, y, w, h = roi
    region = frame[max(0, y):y + h, max(0, x):x + w]
    out = []
    for f in files:
        tpl = e.nodes.image(f)
        if tpl is None or tpl.shape[0] > region.shape[0] or tpl.shape[1] > region.shape[1]:
            out.append(None)
            continue
        if method == "sqdiff":
            res = cv2.matchTemplate(region, tpl, cv2.TM_SQDIFF_NORMED)
            res[~np.isfinite(res)] = 1
            out.append(float(res.min()))
        else:
            res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
            res[~np.isfinite(res)] = 0
            out.append(float(res.max()))
    return out


def best_index(vals, lower_is_better=False, limit=None):
    cand = [(v, i) for i, v in enumerate(vals) if v is not None]
    if not cand:
        return None
    v, i = min(cand) if lower_is_better else max(cand)
    if limit is not None and ((v > limit) if lower_is_better else (v < limit)):
        return None
    return i


def stage_codes(words, roi=(0, 0, 1280, 720)):
    out = []
    for d in words_in(words, roi):
        t = fix_code(d["t"])
        if STAGE_RE.match(t):
            out.append((t, d["x"] + d["w"] // 2, d["y"] + d["h"] // 2))
    return out


# ---------------------------------------------------------------------------
def info_oper_detail(e, frame, words):
    """Operator page (干员详情 / OperFiles): elite, level, skill rank, mastery per skill."""
    parts = []
    names = [d for d in words_in(words, (0, 500, 480, 70)) if CJK.search(d["t"])]
    if names:
        parts.append("干员=" + max(names, key=lambda d: d["h"])["t"])
    el = best_index(scores(e, frame, ["OperFilesElite0.png", "OperFilesElite1.png", "OperFilesElite2.png"], (856, 225, 139, 108)), limit=0.8)
    if el is not None:
        parts.append(f"精英{el}")
    lv = first(words, (870, 95, 110, 90), r"^\d{1,2}$")
    if lv:
        parts.append(f"Lv{lv}")
    if words_in(words, (1150, 110, 120, 70), r"MAX"):
        parts.append("等级已满")
    rank = None
    for d in words:
        m = re.search(r"RANK\s*(\d+)", d["t"], re.I)
        if m:
            rank = m.group(1)
    if rank:
        parts.append(f"技能等级RANK{rank}")
    tpls = [f"OperFilesSkillMaster{i}.png" for i in range(4)]
    mastery = []
    for k, roi in enumerate(((874, 327, 40, 36), (962, 326, 40, 37), (1051, 326, 40, 37)), 1):
        i = best_index(scores(e, frame, tpls, roi, "sqdiff"), lower_is_better=True, limit=0.12)
        if i is not None:
            mastery.append(f"S{k}=专{i}")
    if mastery:
        parts.append("专精 " + " ".join(mastery))
    trust = first(words, (250, 385, 260, 50), r"\d+%")
    if trust:
        parts.append(f"信赖{trust}")
    mod = [d["t"] for d in words_in(words, (1040, 540, 240, 60)) if not re.search(r"管理|STAGE", d["t"])]
    stage = first(words, (1100, 520, 180, 50), r"STAGE\s*(\d*)")
    if mod:
        parts.append("模组=" + "/".join(mod) + (f"({stage})" if stage and re.search(r"\d", stage) else ""))
    btn = []
    for label, node, roi in (("升级", "OperFilesEnterLevelUpButton.png", (1137, 99, 123, 90)),
                             ("精英化", "OperFilesEnterEliteUpButton.png", (918, 191, 195, 179)),
                             ("技能升级", "OperFilesEnterSkillUpButton.png", (1140, 339, 107, 111)),
                             ("专精", "OperFilesEnterTrainingButton.png", (1140, 339, 107, 111))):
        m = e.match(frame, [node], [0.85], roi)
        if m:
            btn.append(f"{label}@{m[1][0] + m[1][2] // 2},{m[1][1] + m[1][3] // 2}")
    out = [" ".join(parts)] if parts else []
    if btn:
        out.append("可点: " + " ".join(btn))
    return out


def info_workshop(e, frame, words):
    """Workshop craft panel (加工站合成页)."""
    parts = []
    oper = [d["t"] for d in words_in(words, (40, 525, 200, 45)) if CJK.search(d["t"])]
    mood = first(words, (110, 478, 150, 44), r"\d+/24")
    parts.append("干员=" + (oper[0] if oper else "无") + (f" 心情{mood}" if mood else ""))
    prod = [d["t"] for d in words_in(words, (500, 535, 240, 45)) if CJK.search(d["t"])]
    count = first(words, (1060, 345, 100, 50), r"^\d+$")
    if prod:
        parts.append(f"产物={prod[0]}" + (f" x{count}" if count else ""))
    rate = first(words, (790, 232, 200, 48), r"[\d.+% ]*%")
    if rate:
        parts.append("副产品概率=" + rate.replace(" ", ""))
    lmd, mcost = first(words, (990, 205, 100, 40), r"^\d+$"), first(words, (1130, 205, 90, 40), r"^\d+$")
    if lmd or mcost:
        parts.append(f"消耗 龙门币{lmd or '?'} 心情{mcost or '?'}")
    need = []
    for name_roi, num_roi in (((500, 188, 230, 42), (540, 286, 220, 40)),
                              ((330, 628, 200, 42), (370, 598, 220, 40)),
                              ((690, 628, 200, 42), (730, 598, 220, 40))):
        nm = [d["t"] for d in words_in(words, name_roi) if CJK.search(d["t"]) and "产出" not in d["t"]]
        if not nm:
            continue
        num = first(words, num_roi, r"\d+/\d+")
        craft = bool(words_in(words, num_roi, r"可加工"))
        need.append(nm[0] + (f" {num}" if num else "") + (" 不足(可加工)" if craft else ""))
    if need:
        parts.append("材料(持有/需要): " + "; ".join(need))
    warn = [w for w in ("注意力涣散", "超负荷加工", "材料不足") if any(w in d["t"] for d in words)]
    if warn:
        parts.append("警告=" + ",".join(warn))
    ctl = []
    for label, tpl, roi in (("+", "ProcessingIncrease.png", (1008, 224, 133, 127)), ("-", "ProcessingDecrease.png", (1007, 417, 133, 126))):
        m = e.match(frame, [tpl], [0.75], roi)
        if m:
            ctl.append(f"{label}@{m[1][0] + m[1][2] // 2},{m[1][1] + m[1][3] // 2}")
    ctl.append("换干员@125,350")
    ctl.append("选配方@605,478(打开配方列表, 再点分类和材料名)")
    return [" | ".join(parts), "可点: " + " ".join(ctl) + " 最多 最少 开始加工；点原料名可跳到该原料的配方"]


def info_stage_ready(e, frame, words):
    parts = []
    codes = stage_codes(words, (750, 60, 530, 90)) or stage_codes(words)
    if codes:
        parts.append("关卡=" + codes[0][0])
    sanity = first(words, (1000, 10, 280, 60), r"\d+/\d+")
    if sanity:
        parts.append("理智=" + sanity)
    cost = first(words, (1100, 660, 180, 60), r"-(\d+)", 1)
    if cost:
        parts.append("消耗=" + cost)
    prts = scores(e, frame, ["UsePrts.png", "NotUsePrts.png"], (980, 530, 300, 130))
    if prts[0] is not None and prts[0] >= 0.85:
        parts.append("代理指挥=未勾选")
    elif prts[1] is not None and prts[1] >= 0.85:
        parts.append("代理指挥=已勾选")
    elif any("代理指挥" in d["t"] for d in words):
        parts.append("代理指挥=状态未知")
    else:
        parts.append("代理指挥=不可用")
    diff = scores(e, frame, ["RaidDifficulty.png", "RaidDifficulty-Chapter15.png", "NormalDifficulty.png", "NormalDifficulty-Chapter15.png"], (560, 590, 230, 130))
    raid_btn = max([v for v in diff[:2] if v is not None] or [0])
    norm_btn = max([v for v in diff[2:] if v is not None] or [0])
    start = next((d["t"] for d in words_in(words, (980, 600, 300, 120)) if d["t"].startswith("开始")), None)
    if start and start != "开始行动":
        parts.append(f"开始按钮={start}")
    if start == "开始突袭":
        parts.append("难度=突袭(切回普通: tap @切普通)")
    elif raid_btn >= 0.8 and raid_btn >= norm_btn:
        parts.append("难度=普通(可切突袭: tap @切突袭)")
    elif norm_btn >= 0.8:
        parts.append("难度=突袭(切回普通: tap @切普通)")
    return [" ".join(parts)]


def info_settlement(e, frame, words):
    parts = []
    codes = stage_codes(words, (0, 50, 500, 80))
    if codes:
        parts.append("关卡=" + codes[0][0])
    st = scores(e, frame, ["StageDrops-Stars-3.png", "StageDrops-Stars-2.png"], (40, 260, 280, 130))
    i = best_index(st, limit=0.85)
    parts.append("评价=" + ("3星" if i == 0 else "2星" if i == 1 else "未识别(shot 40,260,300,130)"))
    for flag in ("可以使用代理指挥了", "首次掉落", "全员信赖提升"):
        if any(flag in d["t"] for d in words):
            parts.append(flag)
    parts.append("点空白处继续: tap 640,150")
    return [" ".join(parts)]


_BADGE = {}


def node_badge(frame, left, cy):
    """Clear badge left of a stage label: 'blue' (cleared), 'white' (raid cleared) or None."""
    import os
    import cv2
    import numpy as np
    if "white" not in _BADGE:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tpl", "stage_badge_white.png")
        _BADGE["white"] = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR) if os.path.exists(path) else None
    # the OCR box sometimes starts at the badge itself, sometimes at the first letter
    x0, x1, y0, y1 = max(0, left - 72), min(1280, left + 44), max(0, cy - 24), min(720, cy + 24)
    region = frame[y0:y1, x0:x1]
    if region.shape[0] < 30 or region.shape[1] < 30:
        return None
    hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
    blue = ((hsv[:, :, 0] >= 92) & (hsv[:, :, 0] <= 112) & (hsv[:, :, 1] > 110) & (hsv[:, :, 2] > 50)).astype(np.float32)
    if cv2.blur(blue, (22, 22)).max() > 0.75:        # a solid blue blob about the size of the hexagon
        return "blue"
    tpl = _BADGE["white"]
    if tpl is not None:
        res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
        res[~np.isfinite(res)] = 0
        if float(res.max()) >= 0.8:
            return "white"
    return None


def info_stage_map(e, frame, words):
    nodes = []
    for d in words:
        t = fix_code(d["t"])
        if STAGE_RE.match(t):
            nodes.append((t, d["x"] + d["w"] // 2, d["y"] + d["h"] // 2, node_badge(frame, d["x"], d["y"] + d["h"] // 2)))
    if not nodes:
        return []
    mark = {"blue": "[已通关]", "white": "[突袭已通关]", None: "[无通关标记]"}
    styled = any(b for _, _, _, b in nodes)
    line = "地图上的关卡: " + " ".join(f"{c}{mark[b] if styled else ''}@{x},{y}" for c, x, y, b in nodes)
    return [line + "（点关卡号进入详情；左右 swipe 翻地图" + ("；蓝色六边形=已通关, 白色六边形=突袭已通关" if styled else "") + "）"]


_TPL_CACHE = {}


def _tpl(name):
    """Grey template from data/tpl/ (cached); None if missing."""
    if name not in _TPL_CACHE:
        import cv2
        import numpy as np
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tpl", name)
        try:
            _TPL_CACHE[name] = cv2.imdecode(np.fromfile(p, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        except (OSError, ValueError):
            _TPL_CACHE[name] = None
    return _TPL_CACHE[name]


def squad_plus_slots(frame):
    """Centres of the "+" (open slots you can fill) on the roguelike squad page, top-left first.  Over 39 recorded
    squad frames the count always equals 上限 - 已上阵 (only + under the cap are drawn); a full squad gives none."""
    import cv2
    t = _tpl("rogue_squad_plus.png")
    if t is None:
        return []
    g = cv2.cvtColor(frame[60:660], cv2.COLOR_BGR2GRAY)
    m = cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED)
    pts = []
    for _ in range(12):
        _, mx, _, loc = cv2.minMaxLoc(m)
        if mx < 0.8:
            break
        pts.append((loc[0] + t.shape[1] // 2, 60 + loc[1] + t.shape[0] // 2))
        m[max(0, loc[1] - 30):loc[1] + 30, max(0, loc[0] - 30):loc[0] + 30] = -1
    return sorted(pts, key=lambda p: (p[0] // 200, p[1]))


def _missing_formation_name(e, frame, words, seen):
    """Re-read one name only when its level uniquely locates an unpaired card."""
    slots = []
    for w in words:
        if not re.fullmatch(r"[1-9]\d?", w["t"]) or int(w["t"]) > 90:
            continue
        x, y = w["x"] + w["w"] // 2, w["y"] + w["h"] // 2
        if not (any(abs(x - col) <= 10 for col in (96, 497, 925)) and 90 <= y <= 644):
            continue
        if not any(140 <= cx - x <= 230 and abs(cy - y) < 14 for _, cx, cy in seen):
            slots.append((x, y))
    if len(slots) != 1:
        return None
    x, y = slots[0]
    hits = e.ocr(frame, (x + 115, y - 19, 195, 43))
    if len(hits) != 1:
        return None
    d = hits[0]
    name = d["t"]
    if (d.get("s", 0) >= .97 and len(name) >= 2 and name in oper_names_real(e)
            and not any(old == name for old, _, _ in seen)
            and 140 <= d["x"] + d["w"] // 2 - x <= 230
            and abs(d["y"] + d["h"] // 2 - y) < 14):
        return d


def info_formation(e, frame, words, *, _retry=True):
    cap = next((d for d in words if "编队上限" in d["t"]), None)
    if cap is not None:                                   # roguelike squad page: a list of member cards
        size = first(words, (150, 665, 110, 40), r"\d+/\d+")
        members, seen = [], []
        # Four cards on either side, five in the middle. Only the middle
        # extends to y=644. The right footer is the battle start button.
        for d in sorted(words, key=lambda d: (d["x"] // 440, d["y"])):
            cx, cy = d["x"] + d["w"] // 2, d["y"] + d["h"] // 2
            in_card = ((200 <= cx <= 430 or 1030 <= cx <= 1230) and 90 <= cy <= 610
                       or 600 <= cx <= 830 and 90 <= cy <= 658)
            if (not in_card or d["t"] in ("临时招募", "SKILLS")
                    or not (CJK.search(d["t"]) or re.fullmatch(r"[A-Za-z0-9²\-]{3,}", d["t"]))):
                continue
            lv = next((re.sub(r"\D", "", w["t"])[-2:] for w in words if re.search(r"\d", w["t"]) and -230 <= (w["x"] + w["w"] / 2) - cx <= -140
                       and abs((w["y"] + w["h"] / 2) - cy) < 14), None)
            temp = any("临时招募" in w["t"] and abs((w["x"] + w["w"] / 2) - cx) < 110 and -115 <= (w["y"] + w["h"] / 2) - cy <= -70 for w in words)
            raw = d["t"]
            nm = raw if not CJK.search(raw) else intro_name(e, raw)
            # Formation cards can lose the first glyph. Before stripping a
            # prefix as an icon (聆初雪 -> 初雪), keep the exact longer suffix.
            if nm != raw and raw.endswith(nm) and re.fullmatch(r"[一-鿿]{3,}", raw):
                longer = [n for n in oper_names_real(e) if len(n) == len(raw) + 1 and n.endswith(raw)]
                if longer:
                    nm = longer[0] if len(longer) == 1 else raw
            members.append(f"{nm}{'(临时)' if temp else ''}{' Lv' + lv if lv else ''}@{cx},{cy}")
            seen.append((nm, cx, cy))
        try:                                              # a stray character between the cards is not a member
            table = oper_names(e)
            have = int(size.split("/")[0]) if size else None
            real = [nm in table for nm, _, _ in seen]
            drop = {i for i, (nm, _, _) in enumerate(seen) if not real[i] and len(nm) <= 1}
            if have is not None and len(seen) - len(drop) > have:
                extra = [i for i in range(len(seen)) if not real[i] and i not in drop]
                # (the ones without a level beside them first: a real card always shows its level)
                extra.sort(key=lambda i: " Lv" in members[i])
                drop |= set(extra[:len(seen) - len(drop) - have])
            if drop:
                members = [m for i, m in enumerate(members) if i not in drop]
                seen = [x for i, x in enumerate(seen) if i not in drop]
        except Exception:
            pass
        if _retry and size and int(size.split("/")[0]) == len(seen) + 1:
            try:
                missing = _missing_formation_name(e, frame, words, seen)
            except Exception:
                missing = None
            if missing:
                return info_formation(e, frame, [*words, missing], _retry=False)
        try:                                              # portraits -> names of the battle deploy cards later
            import arkbattle
            arkbattle.remember_roster(e, frame, seen)
        except Exception:
            pass
        start = next((d for d in words if "开始行动" in d["t"]), None)
        plus = squad_plus_slots(frame)
        add = ("加人: 空位(+)@" + " ".join(f"{x},{y}" for x, y in plus) + " (点哪个都打开选人列表)") if plus else "没有空位(+): 满员或已到编队上限"
        return [f"肉鸽编队 {size or ''}: " + " | ".join(members),
                (f"开始行动@{_c(start)}" if start else "开始行动: tap @编队开始") + f" | {add} | 快捷编队@1003,35 | 点成员卡可换技能/移出"]
    names = [d["t"] for d in words if CJK.search(d["t"]) and d["x"] < 1000 and (322 <= d["y"] + d["h"] / 2 <= 352 or 612 <= d["y"] + d["h"] / 2 <= 642)]
    return [f"当前编队{len(names)}人: " + " ".join(names) + " | 开始行动: tap @StartButton2 | 点干员格换人, 快捷编队批量选人"]

def selected_cards(frame):
    """Cards with the bright-blue selection border, as (row, x_left, x_right)."""
    import numpy as np
    b, g, r = (frame[:, :, i].astype(np.int16) for i in range(3))
    mask = (b > 175) & (g > 120) & (g < 205) & (r < 95)
    out = []
    for row, (y0, y1) in enumerate(((70, 352), (352, 640))):
        col = mask[y0:y1, 370:1215].sum(axis=0)
        xs = np.where(col > 0.55 * (y1 - y0))[0]
        edges, start, prev = [], None, None
        for x in xs:
            if start is None:
                start = prev = x
            elif x - prev <= 3:
                prev = x
            else:
                edges.append((start + prev) // 2 + 370)
                start = prev = x
        if start is not None:
            edges.append((start + prev) // 2 + 370)
        i = 0
        while i < len(edges) - 1:
            if 105 <= edges[i + 1] - edges[i] <= 175:
                out.append((row, int(edges[i]), int(edges[i + 1])))
                i += 2
            else:
                i += 1
    return out


def info_oper_select(e, frame, words):
    """Operator picker (战斗前选人 / 基建进驻选人): names on this page and which are selected."""
    rows = ((300, 352), (575, 640))
    names = [(d, ri) for d in words for ri, (y0, y1) in enumerate(rows)
             if y0 <= d["y"] + d["h"] / 2 <= y1 and d["x"] > 395 and d["h"] >= 15
             and (re.search(r"[一-鿿A-Za-z]{2,}", d["t"]) or (re.fullmatch(r"[一-鿿]", d["t"]) and d["s"] >= 0.9 and d["h"] >= 19))
             and not re.search(r"SKILL|ISLAND|清空|确认", d["t"])]
    cards = selected_cards(frame)
    chosen = [d["t"] for d, ri in names if any(r == ri and xl - 8 <= d["x"] + d["w"] / 2 <= xr + 8 for r, xl, xr in cards)]
    line = f"本页{len(names)}人(名字可直接 tap, 再点一次取消; 翻页 swipe left) | 本页已选{len(cards)}人"
    if chosen:
        line += ": " + " ".join(chosen)
    line += " | 完成: tap 确认@br"
    if getattr(e, "fast_layout", None) == "oper_select":
        line += " | 左侧技能/模组详情为省时未识别, 需要时: see 0,200,390,520"
    return [line]


def info_module_upgrade(e, frame, words):
    """Module upgrade confirm page (模组升级): target stage and material sufficiency."""
    parts = []
    for d in words:
        m = re.search(r"确认将(.+?)升至(\d)级", d["t"])
        if m:
            parts.append(f"模组={m.group(1)} 目标={m.group(2)}级 (确认文字@{d['x'] + d['w'] // 2},{d['y'] + d['h'] // 2})")
    mats, lack = [], []
    for d in sorted(words_in(words, (0, 662, 900, 42)), key=lambda d: d["x"]):
        m = re.fullmatch(r"(\d+)(\+?)/(\d+)", d["t"].replace(" ", ""))
        cx, cy = d["x"] + d["w"] // 2, d["y"] + d["h"] // 2
        if m:
            ok = bool(m.group(2)) or int(m.group(1)) >= int(m.group(3))
            mats.append(d["t"] + ("" if ok else "✗"))
            if not ok:
                lack.append(f"{cx},{cy - 55}")
        elif re.fullmatch(r"\d{4,}", d["t"]):
            mats.append("龙门币" + d["t"])
    named = material_row(e, frame, words, (0, 662, 900, 42), dy=-57)
    if named:
        mats = [f"{name or '(信赖值/未识别)'} {txt}{'' if ok else '✗'}" for name, txt, ok, _, _ in named] + [m for m in mats if m.startswith("龙门币")]
    if mats:
        parts.append("材料(持有/需要): " + " ".join(mats))
    if lack:
        parts.append("不足的材料图标@" + " @".join(lack) + " (点开看名称与获得方式)")
    elif parts:
        parts.append("确认升级: tap 1120,660, 再 tap? 640,690 关掉升级动画")
    return [" | ".join(parts)] if parts else []


def unlock_page(e, frame, words):
    """Parse the unlock confirm page: missions (text, done, 前往 button) and the requirement row."""
    out = {"name": None, "missions": [], "rows": [], "ok": True}
    for d in words:
        m = re.search(r"是否解锁(.+?)[?？]", d["t"])
        if m:
            out["name"] = m.group(1)
    heads = sorted((d for d in words if d["x"] < 360 and re.fullmatch(r"任务(已完成)?", d["t"])), key=lambda d: d["y"])
    for i, h in enumerate(heads):
        y0 = h["y"] + h["h"]
        y1 = heads[i + 1]["y"] - 4 if i + 1 < len(heads) else 560
        lines = sorted((d for d in words if 180 <= d["x"] <= 660 and y0 <= d["y"] + d["h"] / 2 <= y1), key=lambda d: (d["y"], d["x"]))
        text = "".join(d["t"] for d in lines)
        go = next((d for d in words if "前往" in d["t"] and abs(d["y"] - h["y"]) < 30), None)
        done = "已完成" in h["t"]
        out["missions"].append({"done": done, "text": text, "goto": (go['x'] + go['w'] // 2, go['y'] + go['h'] // 2) if go else None})
        out["ok"] = out["ok"] and done
    out["rows"] = material_row(e, frame, words, (0, 662, 900, 42), dy=-57)
    out["ok"] = out["ok"] and all(ok for _, _, ok, _, _ in out["rows"])
    return out


def info_module_unlock(e, frame, words):
    """Module unlock confirm page (是否解锁XXX?): missions, requirements, what to do next."""
    u = unlock_page(e, frame, words)
    parts = [f"解锁模组={u['name'] or '?'}"]
    if u["missions"]:
        parts.append("任务: " + "; ".join(
            f"任务{i + 1}{'✓' if m['done'] else '✗'} {m['text']}" + (f" 前往@{m['goto'][0]},{m['goto'][1]}" if m["goto"] and not m["done"] else "")
            for i, m in enumerate(u["missions"])))
    if u["rows"]:
        parts.append("条件/材料(持有/需要): " + " ".join(f"{name or '(等级/信赖)'} {txt}{'' if ok else '✗'}" for name, txt, ok, _, _ in u["rows"]))
    parts.append("确认解锁: tap 1120,660, 再 tap? 640,690 关掉动画" if u["ok"] else "条件未满足, 不能解锁")
    return [" | ".join(parts)]

def material_row(e, frame, words, band=(0, 655, 900, 50), dy=-66):
    """Item icons with a `have/need` number underneath: [(name|None, text, ok, x, y_icon)]."""
    out = []
    for d in sorted(words_in(words, band), key=lambda d: d["x"]):
        m = re.fullmatch(r"(\d+)(\+?)/(\d+)", d["t"].replace(" ", ""))
        if not m:
            continue
        cx, cy = d["x"] + d["w"] // 2, d["y"] + d["h"] // 2
        name, _ = item_at(e, frame, cx, cy + dy, reach=40)
        ok = bool(m.group(2)) or int(m.group(1)) >= int(m.group(3))
        out.append((name, d["t"], ok, cx, cy + dy))
    return out


def fmt_materials(rows):
    return " ".join(f"{name or '(非材料)'} {txt}{'' if ok else '✗'}" for name, txt, ok, _, _ in rows)


def info_training_select(e, frame, words):
    """Training room skill list (专精选技能页): current mastery of each skill + buttons."""
    tpls = [f"TrainingCurrentLevel{i}.png" for i in range(4)]
    parts = []
    for k, (y_roi, y_name) in enumerate(((98, 238), (308, 449), (518, 660)), 1):
        name = [d["t"] for d in words_in(words, (470, y_name - 22, 160, 44)) if CJK.search(d["t"])]
        if not name:
            continue
        lvl = best_index(scores(e, frame, tpls, (363, y_roi, 92, 72), "sqdiff"), lower_is_better=True, limit=0.25)
        up = e.match(frame, ["InfrastTrainingContinue.png"], [0.75], (310, y_roi + 47, 195, 185))
        full = e.match(frame, ["InfrastTrainingMaxAlready.png"], [0.75], (310, y_roi + 47, 195, 185))
        btn = f"升级按钮@{up[1][0] + up[1][2] // 2},{up[1][1] + up[1][3] // 2}" if up else ("已专三" if full else "不可升")
        parts.append(f"S{k} {name[0]} 专{lvl if lvl is not None else '?'} {btn}")
    mood = first(words, (150, 560, 120, 50), r"\d+/24")
    out = [" | ".join(parts)] if parts else []
    if mood or any("协助者" in d["t"] for d in words):
        out.append(f"协助者心情={mood or '未知/未设置'} (换协助者: 点左下协助者卡 ≈213,525; 换受训干员: 点左上干员卡 ≈215,225)")
    return out


def info_training_confirm(e, frame, words):
    """Mastery confirm panel (是否专精该技能?): duration, materials, sufficiency."""
    parts = []
    dur = first(words, (40, 655, 140, 50), r"\d{1,2}:\d{2}:\d{2}")
    if dur:
        target = {"08": "专1", "8:": "专1", "16": "专2", "24": "专3"}.get(dur[:2], "")
        parts.append(f"训练时长={dur}" + (f" (目标{target})" if target else ""))
    rows = material_row(e, frame, words, (180, 655, 620, 50), dy=-76)
    if rows:
        parts.append("材料(持有/需要): " + fmt_materials(rows))
        if any(not ok for _, _, ok, _, _ in rows):
            parts.append("材料不足, 无法开始")
    m = e.match(frame, ["InfrastTrainingConfirm.png"], [0.75], (1000, 550, 280, 150))
    parts.append(f"确认: tap @专精确认{'' if m else ' (未识别到按钮)'} 取消: tap 952,621")
    return [" | ".join(parts)]


def _cx(d):
    return d["x"] + d["w"] / 2


def _cy(d):
    return d["y"] + d["h"] / 2


_LIFEGAME = None


def lifegame_data():
    """The 生命游戏 tree from the game files (data/rogue_lifegame.json): 67 nodes in 29 columns."""
    global _LIFEGAME
    if _LIFEGAME is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_lifegame.json"), encoding="utf-8") as f:
                _LIFEGAME = json.load(f)
        except (OSError, ValueError):
            _LIFEGAME = {"nodes": [], "cols": 0}
        by = {n["id"]: n for n in _LIFEGAME["nodes"]}
        for n in _LIFEGAME["nodes"]:
            n["front_names"] = [f"{by[i]['name']}(第{by[i]['col']}列第{by[i]['ord']}个)" for i in n["front"] if i in by]
            n["next_names"] = [f"{by[i]['name']}(第{by[i]['col']}列第{by[i]['ord']}个)" for i in n["next"] if i in by]
    return _LIFEGAME


LIFE_TYPE = {"NORMAL": "普通", "KEY": "关键", "DIFFICULTY": "难度解锁"}


def lifegame_node_text(n, short=False):
    s = f"{n['name']}: 第{n['col']}列第{n['ord']}个 花费{n['cost']}算子 {LIFE_TYPE.get(n['type'], n['type'])}"
    if not short:
        s += (f" | 前置: {' '.join(n['front_names'])}" if n.get("front_names") else " | 没有前置(起点)") \
            + (f" | 后续: {' '.join(n['next_names'])}" if n.get("next_names") else "") + (f" | 效果: {n['desc']}" if n["desc"] else "")
    return s


def lifegame_lines(query=()):
    """Text for `ark lifegame [名字 ...]`: the whole tree by column, or every node with one of the names."""
    data = lifegame_data()
    nodes = data["nodes"]
    if not nodes:
        return ["lifegame: 没有 data/rogue_lifegame.json"]
    if query:
        out = []
        for q in query:
            hit = [n for n in nodes if q in n["name"]]
            out.append(f"lifegame “{q}”: " + (f"{len(hit)}个" if hit else "数据里没有这个名字的节点(全部名字: " + " ".join(sorted({n['name'] for n in nodes})) + ")"))
            out += ["  " + lifegame_node_text(n) for n in hit]
        return out
    out = [f"lifegame {len(nodes)}个节点 {data['cols']}列 (游戏数据; 列=树从左到右第几列, 第1列在最左一页; 同名节点是不同档位)"]
    for c in range(1, data["cols"] + 1):
        out.append(f"  第{c}列: " + " | ".join(f"{n['name']}[{n['cost']}算子{' 关键' if n['type'] == 'KEY' else (' 难度' if n['type'] == 'DIFFICULTY' else '')}]"
                                              + (f" {n['desc'][:40]}" if n["desc"] else "") for n in nodes if n["col"] == c))
    out.append("  查某个节点: `ark 'lifegame 育儿袋'` (给出第几列第几个、花费、前置、后续、效果) | 翻页: ‹ tap 48,372  › tap 1230,372")
    return out


def info_got_items(e, frame, words):
    """获得物资: a row of item icons, each with its count at the icon's lower right and its name in a box under it;
    a round ✓ at the bottom (or tap anywhere) goes on."""
    names = sorted((d for d in words if 420 <= _cy(d) <= 480 and CJK.search(d["t"])), key=lambda d: d["x"])
    items = []
    for n in names:
        cnt = next((d["t"] for d in words if abs(_cx(d) - (_cx(n) + 22)) < 45 and 25 <= _cy(n) - _cy(d) <= 75
                    and re.search(r"\d", d["t"])), None)
        cm = re.search(r"\d+(?:\.\d+)?万?", cnt or "")
        items.append(n["t"] + (f"×{cm.group(0)}" if cm else ""))
    return ["获得物资: " + (" ".join(items) if items else "?") + " | 继续: ✓@640,640 (点空白处也行: tap 640,600)"
            + (" | 数量没读到的 = 图标右下角的数字被背景盖住" if any("×" not in i for i in items) else "")]


def _is_box_label(d):
    """The 零件箱容量 label in the left panel of the parts box page (x < 260, y 370-425).  Dimmed behind a detail card
    it reads 零件植容量 / 零件箱客锁 …; item texts such as “零件箱容量+4” stand elsewhere."""
    if d["x"] < 260 and 370 <= _cy(d) <= 425 and d["t"].endswith("零件箱容量") and len(d["t"]) <= 9:
        return True                                      # (run together with map text behind the dimmed panel)
    return d["x"] < 260 and 370 <= _cy(d) <= 425 and d["t"].startswith("零件") and (
        3 <= len(d["t"]) <= 6 or re.fullmatch(r"零件.{0,3}\s*\d{1,2}\s*/\s*\d{1,2}", d["t"]) is not None)


def _box_count_on_row(words, lab):
    """"have/cap" standing right of the 零件箱容量 label on its row — one word or split in two (「12」「/12」)."""
    row = "".join(d["t"] for d in sorted((d for d in words if abs(_cy(d) - _cy(lab)) < 14 and 0 <= d["x"] - lab["x"] <= 190
                                          and d is not lab), key=lambda d: d["x"]))
    return re.search(r"\d{1,2}\s*/\s*\d{1,2}", row) is not None


def _box_word(words):
    """The word that marks the 零件箱 page's left panel: its label, or — label unread — the "have/cap" count that
    stands right of it (x 150-270, y 380-410) with 总估价 below it in the same panel."""
    lab = next((d for d in words if _is_box_label(d)), None)
    if lab is not None:
        return lab
    cnt = next((d for d in words if 150 <= _cx(d) <= 270 and 380 <= _cy(d) <= 410 and re.fullmatch(r"\d{1,2}/\d{1,2}", d["t"])), None)
    if cnt is not None and any(d["t"] == "总估价" and d["x"] < 260 and 505 <= _cy(d) <= 570 for d in words):
        return cnt
    return None


def event_title_words(words):
    """The event's name at the bottom left of an encounter page: large, short, x < 480, at y 440-525 on the device.
    Recordings drawn at another scale / cropped differently carry it lower (y up to 565, smaller letters): those
    count only when a long description line starts right under the name."""
    under = lambda t: any(len(w["t"]) >= 14 and CJK.search(w["t"]) and 0 <= w["y"] - (t["y"] + t["h"]) <= 60
                          and w["x"] < t["x"] + 160 for w in words)
    std = [d for d in words if d["x"] < 480 and 440 <= _cy(d) <= 525 and d["h"] >= 22 and CJK.search(d["t"]) and len(d["t"]) <= 10]
    low = [d for d in words if d["x"] < 480 and 525 < _cy(d) <= 565 and d["h"] >= 16 and CJK.search(d["t"]) and 2 <= len(d["t"]) <= 10
           and not re.search(r"[，。！？,;；]", d["t"]) and under(d)]
    return std + low


def _event_next_panel(words, frame):
    """A bright NEXT above a dimmed story. No decisions behind it are actionable."""
    if frame is None or getattr(frame,"shape",())[:2] != (720,1280) or len(words) > 22:
        return False
    ctl = [w for w in words if w["t"] == "NEXT" and 610 <= _cx(w) <= 675 and 535 <= _cy(w) <= 558]
    if len(ctl) != 1:
        return False
    import cv2
    def peak(d):
        x,y,w,h = (d[k] for k in ("x","y","w","h"))
        if not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720):
            return None
        tile = frame[y:y+h,x:x+w]
        return int((cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY) if tile.ndim == 3 else tile).max())
    bright = peak(ctl[0])
    return bright is not None and bright > 170 and all(
        (900 <= _cx(w) <= 1010 and 486 <= _cy(w) <= 600 and len(w["t"]) <= 5
         and (dim := peak(w)) is not None and dim < 135)
        for w in words if _cx(w)>900 and 140 <= _cy(w) <= 640 and CJK.search(w["t"]))


def _event_relic_overlay(words, event, *, next_panel=False):
    """A concept can award a relic over the first story page, before any choices appear."""
    if len(words) > (22 if next_panel else 16) or not 275 <= event["x"] <= 375 or len(event["t"]) < 2:
        return None
    # A details card has much the same layout. Only accept an intro with
    # the known story still visible in fragments to the left of the card.
    if any((not next_panel and 900 < _cx(d) and 140 <= _cy(d) <= 640 and CJK.search(d["t"]))
           or d["t"] in ("X", "x", "×", "✕", "╳", "收下", "确定", "取消", "选择", "收起", "价格")
           or re.search(r"详情|查看|选项|确认|放弃|直接离开|购买|出售|零件箱|指挥等级|目标生命值|收藏品列表", d["t"])
           for d in words):
        return None
    titles = [d["t"] for d in words if 535 <= d["x"] <= 580 and 255 <= _cy(d) <= 285]
    if len(titles) != 1 or not item_effect(titles[0]):
        return None
    name = titles[0]
    events = [data for title, data in rogue_event_db().items() if title.startswith(event["t"])]
    fragments = [d["t"] for d in words if abs(d["x"]-event["x"]) <= 30
                 and 18 <= _cy(d)-_cy(event) <= 53 and 3 <= len(d["t"]) <= 8]
    if len(events) != 1 or not any(story.startswith(f) for story in events[0].get("scenes", []) for f in fragments):
        return None
    # The general item table also contains vouchers, resources and parts.
    # Query the bundled, read-only catalogue only for this rare overlay.
    import sqlite3
    from contextlib import closing
    from pathlib import Path
    db = Path(__file__).resolve().parents[2] / "blackflow" / "blackflow.db"
    try:
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro&immutable=1", uri=True)) as conn:
            relics = conn.execute("SELECT usage, description FROM rl_relics WHERE item_type='RELIC' AND name=?",
                                  (name,)).fetchall()
    except (OSError, sqlite3.Error):
        return None
    if len(relics) != 1:
        return None
    usage, description = relics[0]
    strip = lambda text: re.sub(r"\s+", "", text or "").replace("，", ",")
    lines = sorted((d for d in words if 535 <= d["x"] <= 580 and 300 <= _cy(d) <= 413),
                   key=lambda d: (_cy(d), d["x"]))
    if len(lines) < 2 or not 305 <= _cy(lines[0]) <= 331 or not 382 <= _cy(lines[-1]) <= 412:
        return None
    # The italic flavour line starts below the full effect. Don't attribute
    # an incomplete effect or silently discard a trailing number or sign.
    # The 60% on 绿叶菜罐头 wraps as "6" / "0%" and the story below
    # takes two lines. Split only on a line boundary after the full effect.
    expected = strip(usage)
    if not expected or expected != strip(item_effect(name)):
        return None
    effect = ""
    for i, line in enumerate(lines[:-1], 1):
        effect += strip(line["t"])
        if effect == expected:
            flavor = strip("".join(d["t"] for d in lines[i:]))
            # The italic flavour text is not a price/effect. Only this
            # verified NEXT layout can tolerate one misread ideograph.
            exact = strip(description)
            fuzzy = (next_panel and len(flavor) == len(exact) >= 14 and
                     sum(a != b for a,b in zip(flavor,exact)) == 1 and
                     all(CJK.search(a) and CJK.search(b) for a,b in zip(flavor,exact) if a != b))
            if len(flavor) >= 6 and (exact.startswith(flavor) or fuzzy):
                return f"获得收藏品: {name} — {usage} | 点空白继续: tap 640,600"
            break
    return None


def info_generic_materials(e, frame, words):
    """Fallback for unknown pages: loading card, roguelike popups, or a row of item icons with have/need numbers."""
    has = lambda t: next((d for d in words if t in d["t"]), None)
    kind = next((d for d in words if d["t"] in ("加工品", "收藏品", "种子") and 380 <= d["x"] <= 560 and 215 <= d["y"] <= 275), None)
    if kind is not None:                                  # "obtained item" card in a roguelike run
        name = [d["t"] for d in words_in(words, (520, 250, 420, 45)) if CJK.search(d["t"])]
        desc = "".join(d["t"] for d in sorted(words_in(words, (520, 295, 480, 120)), key=lambda d: (d["y"], d["x"])) if CJK.search(d["t"]))
        return [f"获得{kind['t']}: {fix_item(name[0]) if name else '?'}" + (f" — {desc}" if desc else "") + " | 点空白继续: tap 640,600"]
    rogue = info_rogue_transition(e, frame, words) or rogue_popups(e, frame, words)
    if rogue:
        return rogue
    ok_btn = next((d for d in words if d["t"] == "确认"), None)
    no_btn = next((d for d in words if d["t"] == "取消"), None)
    ask = next((d for d in words if ("是否" in d["t"] or d["t"].endswith(("？", "?"))) and len(d["t"]) >= 6), None)
    if ok_btn and no_btn and ask:                         # generic confirm popup (e.g. 应急干员将在本次战斗后离开)
        tick = next((d for d in words if "不再提示" in d["t"]), None)
        return [f"确认弹窗: {ask['t']} | 确认@{_c(ok_btn)} 取消@{_c(no_btn)}" + (f" | 勾选“{tick['t'].lstrip('☐□ ')}”@{_c(tick)}" if tick else "")]
    if len(words) <= 2 and any(d["t"].upper() == "SKIP" and d["x"] > 1100 and d["y"] < 110 for d in words):
        return ["动画中(右上角 SKIP): skip"]
    # ---- after tapping 跳过 on a story scene: a dark band "⊗ 是否跳过剧情? ✓" — the two buttons are icons without
    # text, 160 px left / 156 px right of the question (live 11-11 17:29, 172900_108).  The dimmed 跳过 behind it is
    # dead: say so instead of offering it again.
    ask = next((d for d in words if "是否跳过" in d["t"] and 300 <= _cy(d) <= 420), None)
    if ask is not None:
        ax, ay = int(_cx(ask)), int(_cy(ask))
        return [f"跳过剧情确认框: 确认✓@{ax + 156},{ay} | 取消✗@{ax - 160},{ay} | 点 ✓ 才真的跳过(后面那个变暗的“跳过”现在点了没用)"]
    # ---- ending credits: 实践者名单 + this run's operators along the bottom, SKIP ▸▸ at the top right (an icon
    # the text pass often misses), Dr.<name> in the middle (172922_386)
    roll = next((d for d in words if "实践者名单" in d["t"] and _cy(d) > 600), None)
    if roll is not None:
        skip_w = next((d for d in words if d["t"].upper().startswith("SKIP") and d["x"] > 1100 and d["y"] < 110), None)
        team = " ".join(d["t"] for d in sorted(words, key=lambda d: d["x"]) if _cy(d) > _cy(roll) + 15 and CJK.search(d["t"]))
        return ["结局片尾(实践者名单): SKIP@" + (_c(skip_w) if skip_w else "1205,50") + " (或 `skip`)"
                + (f" | 名单: {team[:80]}" if team else "")]
    # ---- the page after the credits: 回到顶部 at the top left, a round ✓ at the bottom middle (172934_967)
    top = next((d for d in words if "回到顶部" in d["t"] and d["x"] < 260 and d["y"] < 100), None)
    if top is not None and len(words) <= 8:
        return [f"片尾结束页: 继续✓@638,624 | 回到顶部@{_c(top)} (往回看片尾, 一般不用)"]
    story = next((d for d in words if "跳过" in d["t"] and d["x"] + d["w"] > 1100 and _cy(d) < 90), None)
    if story is not None and len(words) <= 6:            # story / ending cutscene: 自动 OFF | 跳过 at the top right
        line = next((d["t"] for d in words if d is not story and CJK.search(d["t"]) and _cy(d) > 500), "")
        return [f"剧情动画(结局/过场): 跳过@{story['x'] + story['w'] - 22},{int(_cy(story))} (之后弹出“是否跳过剧情?”横幅: 点右边的 ✓)"
                + " | 想看剧情: tap 640,600 一句句推进" + (f" | 当前台词: {line}" if line else "")]
    if has("如何提升等级") and (has("一键领取") or has("距离解码进展") or has("报酬已领取")):   # theme level (源流堆栈) rewards
        lv = first(words, (840, 30, 100, 30), r"^\d+$") or first(words, (840, 0, 120, 60), r"\d{2,3}")
        xp = first(words, (950, 10, 160, 45), r"\d+/\d+")
        claim = has("一键领取")
        n = sum(d["t"] == "可领取" for d in words)
        # with nothing to claim the 一键领取 button is gone (live 23:4x: only 如何提升等级 / 距离解码进展 / 报酬已领取)
        return [f"肉鸽主题等级奖励页: LV{lv or '?'} 经验{xp or '?'} | 可领取{n}档 | "
                + (f"一键领取@{_c(claim)}" if claim else "没有可领的(一键领取按钮不在)") + " | 返回: back"]
    toast =[d["t"] for d in words if "加工品已损毁" in d["t"] or "徒步跋涉" in d["t"]]
    # event intro / result page: event name bottom-left, its description to the right of / under it.  A long
    # description pushes the name up (无人商店 sits at y~466), and shop signage adds words, so instead of a word-count
    # limit accept the name when a long description line starts right under it.
    if has("更新列表") and (has("挚友优先") or has("助战")):      # ---- 助战 list (borrow someone's operator)
        names = sorted((d for d in words if 555 <= _cy(d) <= 600 and CJK.search(d["t"]) and len(d["t"]) <= 10), key=lambda d: d["x"])
        owner = lambda n: next((d["t"] for d in words if 220 <= _cy(d) <= 250 and abs(_cx(d) - _cx(n)) < 60), "")
        return ["选择助战干员页(借一名别人的干员): " + " | ".join(f"{intro_name(e, n['t'])}@{_c(n)}" + (f"(来自 {owner(n)})" if owner(n) else "")
                                                       for n in names)
                + f" | 更新列表@{_c(has('更新列表'))} | 列表可以左右拖: drag 1000,400 400,400"]
    for ev_intro in event_title_words(words):
        desc = any(len(w["t"]) >= 14 and CJK.search(w["t"]) and 0 <= w["y"] - (ev_intro["y"] + ev_intro["h"]) <= 60
                   and w["x"] < ev_intro["x"] + 160 for w in words)
        next_panel = _event_next_panel(words, frame)
        if (len(words) <= 16 or desc or next_panel) and not any("目标生命值" in d["t"] for d in words):
            reward = _event_relic_overlay(words, ev_intro, next_panel=next_panel)
            if reward:
                return [reward]
            if next_panel:
                continue
            story = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"])) if d is not ev_intro and CJK.search(d["t"])
                            and _cy(d) >= ev_intro["y"] - 10 and _cy(d) <= 640 and len(d["t"]) >= 2 and d["x"] > 120
                            and not (d["h"] < 22 and len(d["t"]) <= 5 and _cy(d) < ev_intro["y"]))
            return [f"事件引子/结果页: {ev_intro['t']}" + (f" ({'; '.join(toast)})" if toast else "") + " | 点空白继续: tap 640,600"] \
                + ([f"事件描述: {story}"] if story else [])
    if any("种子生长中" in d["t"] for d in words):
        return ["培育动画: skip"]
    tale = [d for d in sorted(words, key=lambda d: d["y"]) if 505 <= _cy(d) <= 625 and len(d["t"]) >= 22 and CJK.search(d["t"])]
    if len(tale) >= 2 and sum(1 for d in words if CJK.search(d["t"]) and _cy(d) > 90 and d not in tale and len(d["t"]) >= 4) <= 1:
        return ["剧情文字页(没有标题, 只有下方几行叙述; 多半是事件的后续 / 进奇境的过场) | 点空白继续: tap 640,600",
                "事件描述: " + "".join(d["t"] for d in tale)]
    if sum(1 for d in words if len(d["t"]) >= 4 and CJK.search(d["t"])) <= 3 and any(
            d["x"] < 260 and d["h"] >= 36 and re.fullmatch(r"\d{1,3}", d["t"]) for d in words):
        grid = summary_items_line(e, frame, words)       # the run summary's item list with its header unread
        if grid:
            return ["本次探索结算页(标题没读到, 按物品清单的版式认的) | 点空白/右下继续翻页: tap 640,600, 直到回到主题主界面", grid]
    join = next((d for d in words if "加入了队" in d["t"]), None)
    if join is not None:                                  # hired / recruited: "X加入了队伍，将在协助一场作战后离开队伍"
        who = intro_name(e, join["t"].split("加入")[0])
        temp = any("协助一场作战" in d["t"] for d in words)
        return [f"{who} 加入了队伍" + ("(应急雇佣: 协助一场作战后离开)" if temp else "") + " | 跳过动画: skip"]
    # name card of the entrance animation: the big name sits anywhere from x~450 to ~1000 depending on the art
    intros = [d for d in words if 300 <= _cx(d) <= 1100 and 505 <= _cy(d) <= 555 and d["h"] >= 26 and CJK.search(d["t"])]
    known = [d for d in intros if intro_name(e, d["t"], strict=True) in oper_names(e)]
    intro = (known or sorted(intros, key=lambda d: -len(d["t"])) or [None])[0]
    latin = r"[A-ZÀ-ÞĀ-Ž][A-Za-zÀ-ÿĀ-ž'’· .\-]{2,}"
    if intro is not None and len(words) <= 14 and any(re.fullmatch(latin, d["t"]) and d["y"] > 560 for d in words):
        return [f"干员登场动画: {intro_name(e, intro['t'])} | 跳过: skip (没有 SKIP 就 tap 640,600)"]
    if intros and len(words) <= 5:
        names = oper_names(e) or set()
        txt = max(intros, key=lambda d: d["h"])["t"]
        hit = intro_name(e, txt)
        if hit not in names:                              # the class icon in front of the name is read as 1-2 characters
            hit = next((txt[i:] for i in range(1, min(4, len(txt))) if txt[i:] in names), None) \
                or next((n for n in sorted(names, key=len, reverse=True) if len(n) >= 2 and n in txt), None)
        if hit:
            return [f"干员招募展示页(大立绘 + 名字 + 星级): {hit} | 点空白继续: tap 640,650"]
    if has("SKIP") and sum(bool(re.search(r"FPS|ISO|REC|F2\.8|^AF$|^HD$", d["t"])) for d in words) >= 2:
        return ["招募动画(取景器画面): skip"]
    op = next((d for d in words if d["t"].upper().startswith("OPERATION") and 540 <= d["x"] + d["w"] / 2 <= 740 and 260 <= d["y"] <= 340), None)
    if op is not None:
        name = [d["t"] for d in words_in(words, (340, 440, 600, 80)) if CJK.search(d["t"])]
        code = [d["t"] for d in words_in(words, (440, 350, 400, 60))]
        if name:
            remember_stage(e, name[0])
        return ["关卡加载中" + (f": 关卡={name[0]}" if name else "") + (f" 代号={code[0]}" if code else "") + " | 用 wait/gone 等它结束, 不要点击"]
    if any("源流堆栈" in d["t"] for d in words) and len(words) <= 6:
        xp = first(words, (640, 300, 280, 60), r"\d+/\d+")
        return ["肉鸽结算: 主题经验(源流堆栈)" + (f" {xp}" if xp else "") + " | 点空白继续: tap 640,600"]
    close = next((d for d in words if "关闭" in d["t"] and d["y"] < 160 and d["x"] < 300), None)
    if close is not None:
        title = next((d["t"] for d in words if CJK.search(d["t"]) and 140 <= _cy(d) <= 200 and d["x"] < 640 and "关闭" not in d["t"]), "")
        return [f"教程/说明弹窗{'(' + title + ')' if title else ''}: 关闭@{_c(close)}"]
    rows = [r for r in material_row(e, frame, words, (0, 640, 900, 70)) if r[0]]
    if len(rows) < 1:
        rows = [r for r in material_row(e, frame, words, (0, 640, 900, 70), dy=-76) if r[0]]
    if not rows:
        return []
    return ["材料(持有/需要): " + fmt_materials(rows) + ("  ✗=不足" if any(not r[2] for r in rows) else "")]


def info_module_detail(e, frame, words):
    """Module list on the operator's module page: each module's state and where to tap."""
    mods = []
    for d in words:
        cx, cy = d["x"] + d["w"] // 2, d["y"] + d["h"] // 2
        if not (830 <= cx <= 970) or not re.fullmatch(r"[A-Z]{2,4}[- ]?[A-Za-zα-δΔ]?", d["t"]):
            continue
        if d["t"] in ("ORIGINAL", "MAX", "STAGE", "AGE", "NEW"):
            continue
        name = [w for w in words if CJK.search(w["t"]) and w["x"] > 950 and cy - 65 <= w["y"] + w["h"] / 2 <= cy - 8]
        below = [w["t"] for w in words if abs(w["x"] + w["w"] / 2 - cx) < 70 and cy + 18 <= w["y"] + w["h"] / 2 <= cy + 70]
        label = f"{name[0]['t'] if name else '?'}({d['t']})"
        if any("解锁" in t for t in below):
            state = f"未解锁, 解锁按钮@{cx},{cy + 45}"
        elif any("MAX" in t.upper() for t in below):
            state = "已满级(3级)"
        else:
            state = f"已解锁, 升级入口(图标下方的︽)≈{cx},{cy + 47}"
        tap_at = f"{name[0]['x'] + name[0]['w'] // 2},{name[0]['y'] + name[0]['h'] // 2}" if name else f"{cx + 150},{cy - 35}"
        mods.append(f"{label} {state}, 选中/装备: tap {tap_at}")
    if not mods:
        return []
    return ["模组: " + " | ".join(mods) + " | 最上面的 ORIGINAL 是无模组; 模组多于两个时列表可上下滑动(swipe 900,600 900,200)"]


def info_base_overview(e, frame, words):
    rooms = ("贸易站", "制造站", "发电站", "宿舍", "加工站", "训练室", "会客室", "办公室", "控制中枢")
    if sum(any(r in d["t"] for d in words) for r in rooms) >= 3:
        return []
    return ["基建视图被放大或正在转场, 看不到房间名: 用 `goto base` 复位(它会退出基建再进来); 不要点右下角的眼睛图标(那是隐藏界面)"]


ROGUE_THEMES = ("傀影与猩红孤钻", "水月与深蓝之树", "探索者的银凇止境", "萨卡兹的无终奇语", "岁的界园志异", "沉沦者的黑流树海")


def info_rogue_main(e, frame, words):
    """Integrated Strategies theme page (集成战略主界面)."""
    parts = []
    theme = next((t for t in ROGUE_THEMES for d in words if t in d["t"] or (len(d["t"]) >= 5 and d["t"] in t)), None)
    if theme is None:
        theme = next((d["t"] for d in words_in(words, (60, 150, 320, 50)) if CJK.search(d["t"])), None)
    if theme:
        parts.append("主题=" + theme)
    lv = first(words, (1040, 20, 90, 50), r"^\d{1,3}$")
    if lv:
        parts.append(f"主题等级(右上)=LV{lv}")
    bank = first(words, (340, 550, 110, 45), r"^\d+$")
    if bank:
        parts.append(f"前瞻性投资系统余额={bank}")
    life = first(words, (180, 535, 80, 35), r"^\d+$")
    if life:
        parts.append(f"生命游戏={life}")
    has = lambda t: next((d for d in words if t in d["t"]), None)
    cont, giveup, start = has("继续探索"), has("放弃本次探索"), has("开始探索")
    if has("已获增益"):
        parts.append(has("已获增益")["t"])
    if cont:
        where = [d["t"] for d in words_in(words, (1090, 420, 180, 40)) if CJK.search(d["t"])]
        parts.append("有未完成的探索" + (f"(停在 {where[0]})" if where else "") + f": 继续探索@{cont['x'] + cont['w'] // 2},{cont['y'] + cont['h'] // 2}"
                     + (f" 放弃本次探索@{giveup['x'] + giveup['w'] // 2},{giveup['y'] + giveup['h'] // 2}" if giveup else ""))
    elif start:
        parts.append(f"没有进行中的探索: 开始探索@{start['x'] + start['w'] // 2},{start['y'] + start['h'] // 2}")
    entries = [f"{d['t']}@{d['x'] + d['w'] // 2},{d['y'] + d['h'] // 2}" for d in words
               if d["t"] in ("常规行动", "实践者列表", "特勤干员培训", "快速参考", "黑流数据库", "生命游戏", "前瞻性投资系统", "蚀刻章套组", "本月委托", "保密等级",
                             "深入探索", "追忆映射", "导览信息端口", "深蓝记录仪", "认知塑造", "月度小队")]
    out = [" | ".join(parts)] if parts else []
    if entries:
        out.append("入口: " + " ".join(entries))
    return out


def info_rogue_training(e, frame, words):
    """特勤干员培训 > 干员详情 (per-theme operator training page)."""
    tabs = [f"{d['t']}@{d['x'] + d['w'] // 2},{d['y'] + d['h'] // 2}" for d in words
            if d["x"] < 180 and d["t"] in ("总览", "训练", "精英化", "技能", "天赋", "模组", "精通")]
    lv = first(words, (820, 190, 180, 90), r"^\d{1,2}$")
    name = [d["t"] for d in words_in(words, (130, 520, 350, 70)) if CJK.search(d["t"]) and d["h"] >= 24]
    parts = []
    if name:
        parts.append("干员=" + name[0])
    if lv:
        parts.append(f"当前LV{lv}")
    return [" ".join(parts) + (" | " if parts else "") + "左侧页签: " + " ".join(tabs)] if tabs else []


def intro_name(e, t, strict=False):
    """Operator name on the recruit / entrance animation.  The class word or class icon in front of the name is read
    as part of it ("先锋芬", "狂维什戴尔", "近丰川祥子", "特△伊桑"): drop leading characters until a real name is left."""
    names = oper_names(e)
    t2 = re.sub(r"[^\w·\-]", "", t)
    if t2 in names:
        return t2
    for k in (1, 2, 3):
        if len(t2) > k and t2[k:] in names:
            return t2[k:]
    if strict:                                            # deciding whether this is a name at all
        return _fix_oper_basic(e, t2)
    for k in (0, 1, 2):                                   # the class word in front + a misread character
        if len(t2) - k >= 3:
            got = fix_oper(e, t2[k:])
            if got in names:
                return got
    return fix_oper(e, t2)


def info_rogue_transition(e, frame, words):
    """Roguelike pages without the run HUD: floor title card, 培育收获, 本月委托, 特勤经验转化, give-up confirm."""
    has = lambda t: next((d for d in words if t in d["t"]), None)
    fl = next((d for d in words if 480 <= _cx(d) <= 800 and 545 <= _cy(d) <= 625
               and any(f in d["t"] and len(d["t"]) <= len(f) + 2 for f in ROGUE_FLOORS)), None)
    body = [d for d in words if 90 <= _cy(d) <= 680]        # (a video player's bar / a stream logo do not count)
    if fl is not None and len(body) <= 8:                   # floor title card (layer name + a line of flavour text)
        name = next(f for f in ROGUE_FLOORS if f in fl["t"])
        mods = [d["t"] for d in words if "触发了" in d["t"] and _cy(d) < _cy(fl)]
        wn = next((_weather_name(t) for t in mods if _weather_name(t)), None)
        if name == _CAVE_FLOOR:
            # All caves share the same floor title. A new card invalidates
            # the last cave's name, scope and evidence of an opened panel.
            _weather_mem(e).pop(name, None)
            if len(mods) == 1 and re.fullmatch(r'进入黑潭[，,]触发了[“「"]?迪斯科狂热[”」"]?[。！]?',
                                                re.sub(r"\s", "", mods[0])):
                wn = _CAVE_DISCO
        if wn:
            remember_weather(e, name, name=wn, src="进层过场")
        elif not mods:
            _weather_mem(e).pop(name, None)                  # a new visit to this floor without one
        unknown_mod = ""
        if mods and not wn:                                 # named on the card, but the game data has no entry for it
            q = next((m.group(1) for t in mods for m in [re.search(r"[“\"]([^”\"]{2,10})[”\"]?", t)] if m), None)
            unknown_mod = (f" | “{q}”的效果游戏数据里没有(进图后看标题旁的图标 / `utopia`)" if q else "")
        return [f"进入新层: 第{ROGUE_FLOORS.index(name) + 1}层 {name}" + (f" ({'; '.join(mods)})" if mods else "")
                + (f" | 实托邦 {weather_text({'name': wn})}" if wn else "") + unknown_mod
                + " | 过场动画, 会自己进地图: wait 行动力 15"]
    if has("培育收获"):                                      # harvest from the 园圃 at the start of a run
        cards = []
        for k in sorted((d for d in words if d["t"] in ("自然物", "加工品", "概念体", "收藏品", "种子") and 100 <= _cy(d) <= 190), key=_cx):
            cx = _cx(k) + 58                                 # the kind label is the card's top-left corner
            name = next((d["t"] for d in words if CJK.search(d["t"]) and 330 <= _cy(d) <= 385 and abs(_cx(d) - cx) < 110
                         and d["h"] >= 16 and d["t"] != k["t"]), "?")
            desc = "".join(d["t"] for d in sorted((d for d in words if 380 <= _cy(d) <= 470 and abs(_cx(d) - cx) < 120), key=lambda d: (d["y"], d["x"])))
            cards.append(f"{k['t']}·{fix_item(name)}" + (f"({desc})" if desc else ""))
        if not cards:
            # A single garden result can omit the category ribbon entirely.
            # Only take a known name whose description is visible below it.
            for d in sorted(words, key=_cx):
                name = d["t"]
                if not (330 <= _cy(d) <= 380 and name in _rogue_names()[0]):
                    continue
                lines = sorted((w for w in words if 380 < _cy(w) <= 470
                                and abs(_cx(w) - _cx(d)) < 120), key=lambda w: (w["y"], w["x"]))
                desc = "".join(w["t"] for w in lines)
                compact = lambda s: re.sub(r"[^\w]", "", s or "")
                if len(compact(desc)) >= 6 and compact(desc) in compact(item_effect(name)):
                    cards.append(f"{name}({desc})")
        return ["培育收获: " + (" | ".join(cards) if cards else "?") + " | 收下: tap 640,642 (卡片下方的 ✓)"]
    if has("进行中的本月委托"):                              # monthly commissions popup on the theme page
        items = []
        for n in sorted((d for d in words if 275 <= _cy(d) <= 315 and CJK.search(d["t"]) and len(d["t"]) <= 6), key=_cx):
            cx = _cx(n)
            prog = next((d["t"] for d in words if re.fullmatch(r"\d+/\d+", d["t"]) and abs(_cx(d) - cx) < 60 and 15 <= _cy(d) - _cy(n) <= 45), "?")
            cond = "".join(d["t"] for d in sorted((d for d in words if 355 <= _cy(d) <= 410 and abs(_cx(d) - cx) < 115 and CJK.search(d["t"])),
                                                  key=lambda d: (d["y"], d["x"])))
            rew = next((d["t"] for d in words if re.fullmatch(r"[+＋]\d+", d["t"]) and abs(_cx(d) - cx) < 115 and 440 <= _cy(d) <= 480), "")
            items.append(f"{n['t']} {prog}" + (f"({cond})" if cond else "") + (f" 奖励{rew}源流样本" if rew else ""))
        return ["本月委托(进行中): " + " | ".join(items) + " | 关闭: back 或 tap 640,690(下方空白)"]
    if has("特勤经验转化"):                                  # special operator EXP after a run
        xp = first(words, (840, 300, 280, 90), r"^\d+$")
        return [f"特勤经验转化: EXP+{xp or '?'}" + (" (特勤干员升级了)" if has("特勤干员升级") else "") + " | 点空白继续: tap 640,600"]
    if has("是否确认放弃本次探索"):
        return ["放弃本次探索的确认弹窗: 确认放弃 confirm(✓) / 不放弃 cancel(✗)"]
    return []


def lifegame_nodes(frame):
    """Nodes of the 生命游戏 tree on screen: circles (Hough) kept only if they hold the node art's colours —
    purple/teal = already bought (点亮), beige = not yet.  Links = the light double lines between nodes (peak ~140
    on a 25-60 background).  On the recorded page all 12 nodes and all 11 visible links are found, nothing extra.
    Returns (nodes [{"x","y","r","on"}], links [(i, j)])."""
    import cv2
    import numpy as np
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    cs = cv2.HoughCircles(cv2.medianBlur(gray, 5), cv2.HOUGH_GRADIENT, dp=1.2, minDist=60, param1=80, param2=26, minRadius=38, maxRadius=72)
    # a node is a crisp disc: around its rim the brightness gradient points along the radius.  The animated
    # orange/yellow smoke band on pages 1-2 makes Hough circles too, but with soft edges.  Live 23:42 frames:
    # real nodes (bought or not) 0.54-0.99 of the rim, smoke circles 0.24-0.54 (13 of 14 below 0.5).
    g = cv2.GaussianBlur(gray, (3, 3), 0).astype(np.float32)
    gx, gy = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3), cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    mag = cv2.magnitude(gx, gy)
    ang = np.linspace(0, 2 * np.pi, 72, endpoint=False)
    ca, sa = np.cos(ang), np.sin(ang)

    def rim(x, y, r):
        best = 0.0
        for rr in range(int(r * 0.8), int(r * 1.2) + 1, 2):
            px, py = np.round(x + rr * ca).astype(int), np.round(y + rr * sa).astype(int)
            ok = (px >= 1) & (px < gray.shape[1] - 1) & (py >= 1) & (py < gray.shape[0] - 1)
            px, py = px[ok], py[ok]
            if not len(px):
                continue
            m_ = mag[py, px]
            radial = np.abs(gx[py, px] * ca[ok] + gy[py, px] * sa[ok]) / (m_ + 1e-6)
            best = max(best, float(((m_ >= 40) & (radial > 0.8)).sum()) / len(ang))
        return best

    cand = []
    for x, y, r in (cs[0] if cs is not None else []):
        x, y, r = int(x), int(y), int(r)
        if y < 85 or y > 690 or x < 90 or x > 1195 or (x < 200 and y > 540) or (x > 1100 and y < 130):
            continue                                   # header, page arrows, 已采集 / 演化算子 widgets
        if rim(x, y, r) < 0.5:
            continue                                   # no crisp round frame: smoke / background art
        m = np.zeros(gray.shape, np.uint8)
        cv2.circle(m, (x, y), int(r * 0.8), 255, -1)
        h, s, v = hsv[..., 0][m > 0], hsv[..., 1][m > 0], hsv[..., 2][m > 0]
        lit = (s > 80) & (v > 90)
        colour = float((lit & (((h >= 125) & (h <= 165)) | ((h >= 75) & (h <= 100)))).mean())
        beige = float((lit & (h >= 8) & (h <= 25)).mean())
        if colour >= 0.15 or beige >= 0.02:
            cand.append({"x": x, "y": y, "r": r, "on": colour >= 0.15, "score": max(colour, beige * 3)})
    nodes = []
    for c in sorted(cand, key=lambda c: -c["score"]):
        if all((c["x"] - n["x"]) ** 2 + (c["y"] - n["y"]) ** 2 > 70 ** 2 for n in nodes):
            nodes.append(c)
    nodes.sort(key=lambda n: (n["x"], n["y"]))
    links = []
    for i, a in enumerate(nodes):
        for j in range(i + 1, len(nodes)):
            b = nodes[j]
            dx, dy = b["x"] - a["x"], b["y"] - a["y"]
            dist = (dx * dx + dy * dy) ** 0.5
            if dx <= 20 or dist > 480:
                continue
            ts = np.linspace((a["r"] + 6) / dist, 1 - (b["r"] + 6) / dist, 40)
            on = sum(1 for x, y in zip((a["x"] + dx * ts).astype(int), (a["y"] + dy * ts).astype(int))
                     if gray[max(0, y - 4):y + 5, max(0, x - 4):x + 5].max() >= 110)
            if on / len(ts) >= 0.8:
                links.append((i, j))
    return nodes, links


def info_rogue_lifegame(e, frame, words):
    """生命游戏 (BlackFlow's out-of-run tech tree).  The nodes are icons without text: tapping one opens a bottom
    panel with its name, effect and either 确认升级 + cost or 未解锁 (its prerequisite is not bought yet)."""
    pts = first(words, (1110, 8, 110, 50), r"^\d+$")
    if not pts and frame is not None:                    # big serif digit above "演化算子" (read as "X?" once)
        raw = re.sub(r"\D", "", _cached_ocr(e, frame, (1132, 8, 72, 46)).translate(_DIGIT_LOOKALIKE))
        pts = raw if raw and len(raw) <= 3 else None
    got = first(words, (20, 480, 170, 200), r"\d+/\d+")
    head = f"生命游戏(局外科技树) 演化算子={pts or '?'}" + (f" 已采集={got}" if got else "")
    up = next((d for d in words if "确认升级" in d["t"]), None)
    locked = next((d for d in words if "未解锁" in d["t"] and d["y"] > 620), None)
    done = next((d for d in words if re.search(r"已升级|已激活|已点亮|已拥有", d["t"]) and d["y"] > 620), None)
    name = next((d for d in words if CJK.search(d["t"]) and 630 <= _cy(d) <= 672 and d["x"] < 420 and len(d["t"]) <= 6
                 and d["t"] not in ("已采集", "演化算子")), None)
    out = [head]
    if name or up or locked or done:
        eff = "".join(d["t"] for d in sorted((d for d in words if 672 <= _cy(d) <= 708 and d["x"] < 900 and d is not up and d is not locked
                                              and (CJK.search(d["t"]) or "%" in d["t"] or "+" in d["t"])), key=lambda d: d["x"]))
        line = f"已选节点: {name['t'] if name else '?'}" + (f" — {eff}" if eff else "")
        if up:
            cost = first(words, (up["x"] + up["w"], up["y"] - 15, 140, up["h"] + 30), r"\d+")
            line += f" | 可升级: 确认升级@{_c(up)} 花费{cost or '?'}演化算子" + (" ✗算子不足" if cost and pts and int(cost) > int(pts) else "")
        elif locked:
            line += " | 未解锁(前置节点还没点)"
        elif done:
            line += f" | {done['t']}"
        out.append(line)
    try:
        nodes, links = lifegame_nodes(frame)
    except Exception:
        nodes, links = [], []
    if name or up or locked or done:
        # the bottom panel does not close from its own area (live 23:4x: tap 640,690 did nothing); an empty spot of
        # the tree does: the grid point farthest from every node and link, above the panel
        def seg_d(px, py, a, b):
            ax, ay, bx, by = a["x"], a["y"], b["x"], b["y"]
            vx, vy = bx - ax, by - ay
            t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / max(1.0, vx * vx + vy * vy)))
            return ((px - ax - t * vx) ** 2 + (py - ay - t * vy) ** 2) ** 0.5
        best = None
        for gx_ in range(220, 1080, 40):
            for gy_ in range(240, 481, 30):           # between the top and bottom node rows (the bottom row hides under the panel)
                d = min([((gx_ - n["x"]) ** 2 + (gy_ - n["y"]) ** 2) ** 0.5 - n["r"] for n in nodes]
                        + [seg_d(gx_, gy_, nodes[a], nodes[b]) for a, b in links] + [200])
                if best is None or d > best[0]:
                    best = (d, gx_, gy_)
        out[-1] += f" | 关面板: 点树上空白处 tap {best[1]},{best[2]}" + (" (或直接点别的节点)" if nodes else "")
        out[-1] += " | 注意: 选节点后整棵树会平移(例 +75,-40), 节点坐标以选完后再 see 的为准"
    if nodes:
        def state(i):
            n = nodes[i]
            if n["on"]:
                return "已点亮"
            pre = [a if b == i else b for a, b in links if i in (a, b)]
            return "前置已亮,可买" if any(nodes[k]["on"] and nodes[k]["x"] < n["x"] for k in pre) else "前置未亮"
        groups = {}
        for i, n in enumerate(nodes):
            groups.setdefault(state(i), []).append(f"{n['x']},{n['y']}")
        out.append("本页节点(无字, 坐标=点击位置): " + " | ".join(f"{k}: {' '.join(v)}" for k, v in groups.items())
                   + f" | 连线{len(links)}条" + (" | 底部面板挡住了下面一排" if up or locked or done or name else ""))
    try:                                                 # what the game data says about the selected node's name
        sel = next((ln for ln in out if ln.startswith("已选节点: ")), None)
        if sel:
            nm = re.split(r"[ —|(]", sel[len("已选节点: "):].strip(), 1)[0]
            hit = [n for n in lifegame_data()["nodes"] if n["name"] == nm]
            eff = sel.split("—", 1)[1].split("|", 1)[0].strip() if "—" in sel else ""
            same = [n for n in hit if eff and (n["desc"].replace(" ", "")[:12] == eff.replace(" ", "")[:12])] or hit
            if hit:
                out.append("这个节点在树里的位置(游戏数据): " + " ; ".join(lifegame_node_text(n) for n in same[:3])
                           + (f" (同名节点共{len(hit)}个, 按效果文字对上的是这{len(same)}个)" if len(hit) > len(same) else ""))
    except Exception:
        pass
    out.append("整棵树(67个节点 29列, 名字/花费/前置/效果)不用逐个点: `ark lifegame` 或 `ark 'lifegame 名字'` 直接查游戏数据")
    out.append("节点是无字图标: 点节点读底部面板(名字/效果/花费); 翻页 ‹ tap 48,372  › tap 1230,372; 右上数字=剩余演化算子")
    return out


def _squad_cards(e, words):
    """Only the name strip of each 1280×720 card is a valid target."""
    names = oper_names(e)
    rows = (183, 320, 458, 595)
    banners = []
    for d in words:
        text = re.sub(r"\s+", "", d["t"]).upper()
        if text in {"探查中", "调遣中", "INSCOUTING", "SCOUTING", "临时招募"}:
            banners.append((d, text == "临时招募"))
    available, away = [], []
    for d in sorted(words, key=lambda w:(round(_cx(w)/300),w["y"])):
        text, x, y = d["t"].strip(), _cx(d), _cy(d)
        if (not 560 <= x <= 1200 or min(abs(y-a) for a in rows) > 12
                or not 13 <= d["h"] <= 35 or not text or text in ("职业", "确认", "招募", "进阶", "增益")
                or any(t in text for t in ("零件箱", "总估价", "收藏品", "临时招募", "清空选择", "招募后激活", "探查中", "调遣中"))):
            continue
        # A skill icon, class emblem, or an empty slot can look just like
        # a short name. Do not discard actual single-character operators.
        if text in names:
            name = text
        elif len(text) >= 2 and CJK.search(text):
            name = intro_name(e, text)
        elif len(text) >= 2 and re.fullmatch(r"[A-Za-z][A-Za-z'\- ]+", text):
            name = fix_latin_oper(e, text)
        else:
            continue
        if not name or name not in names or (len(name) == 1 and name != text):
            continue
        if any(not temp and abs(_cx(b)-x) <= 110 and 14 <= y-_cy(b) <= 75 for b,temp in banners):
            away.append(name)
            continue
        temporary = any(temp and abs(_cx(b)-x) < 120 and 20 <= y-_cy(b) <= 110 for b,temp in banners)
        available.append((name, temporary, d))
    return available, away


def info_rogue_squad_pick(e, frame, words):
    """Roguelike squad: the page after tapping a squad slot.  Left: the focused operator with its skills (the
    chosen skill has a blue border at x=349..354); right: candidate operator cards; bottom-right 确认."""
    import numpy as np
    name = next((d["t"] for d in words if CJK.search(d["t"]) and d["x"] < 200 and 85 <= _cy(d) <= 115), None)
    parts = [f"肉鸽选人/选技能: 查看中={name}" if name else "肉鸽选人: 还没选中干员(点右侧干员卡选中, 可多选)"]
    cards, away = _squad_cards(e, words)
    if cards:
        parts.append("右侧干员: " + " ".join(f"{n}{'(临时)' if temp else ''}@{_c(d)}" for n,temp,d in cards))
    if away:
        parts.append("探查中不可选: " + "、".join(away))
    ok = next((d for d in words if d["t"] == "确认" and d["x"] > 1000), None)
    clear = next((d for d in words if "清空选择" in d["t"]), None)
    boost = next((d for d in words if d["t"] == "招募并增益"), None)    # a collectible offers this operator (free)
    give = next((d for d in words if d["t"] == "放弃" and d["x"] > 800 and _cy(d) > 640), None)
    if boost:
        note = next((d["t"] for d in words if "招募后激活" in d["t"]), "招募后激活收藏品增益")
        parts[0] = "收藏品增益招募(" + re.sub(r"[价介]$", "", note) + "): " + (f"干员={name}" if name else "?")
    out = [" | ".join(parts)]
    out.extend(left_panel_skills(frame, words, name))
    if boost:
        out.append(f"完成: 招募并增益@{_c(boost)}" + (f" | 放弃@{_c(give)}" if give else "") + " | 换技能: tap 技能名 (第3个技能: swipe 180,600 180,420)")
        return out
    out.append("换技能: tap 技能名(选中的会出现蓝框); 第3个技能在下面: swipe 180,600 180,420 后再 see | 换人/加人: tap 右侧名字"
               + (f" | 清空选择@{_c(clear)}" if clear else "") + f" | 完成: tap {'确认@' + _c(ok) if ok else '确认'}")
    return out


def _verified_skill_label(name, seen, description):
    """A one-character title error needs an exact operator and matching effect text."""
    if not name or len(seen) < 4 or len(description) < 12:
        return seen
    try:
        import arkbattle
        rows = arkbattle.op_skill_table().get(name, [])
    except ImportError:
        return seen
    if any(r["n"] == seen for r in rows):
        return seen
    clean = lambda s: "".join(CJK.findall(s))
    sample = clean(description)[:12]
    if len(sample) != 12:
        return seen
    matches = [r["n"] for r in rows if len(r["n"]) == len(seen)
               and sum(a != b for a, b in zip(r["n"], seen)) == 1
               and clean(r.get("desc", "")).startswith(sample)]
    return matches[0] if len(matches) == 1 else seen


def left_panel_skills(frame, words, operator=None):
    """Skills of the operator shown in the left panel (squad pick / recruit pages): name, trigger, full text, and
    which one is in use (blue border at x=349..354)."""
    import numpy as np
    skip = ("技能", "分支+", "攻击范围", "当前", "最高上限", "进阶前上限")
    # (the 🔍范围 button under a skill reads as "Q 范围" / "范围": it is not a skill — live 11-12 it even carried the ✓)
    skills = sorted((d for d in words if _cx(d) < 110 and 380 <= _cy(d) <= 650 and d["h"] >= 14 and CJK.search(d["t"])
                     and len(d["t"]) >= 2 and d["t"] not in skip and not re.search(r"范围$", d["t"])), key=lambda d: d["y"])
    if not skills:
        return []
    b, g, r = (frame[340:660, 349:355, i] for i in range(3))
    blue = ((b > 180) & (g > 110) & (g < 220) & (r < 120)).sum(axis=1) >= 3
    items, titles = [], []
    for k, s in enumerate(skills):
        ny = int(_cy(s))
        top = ny - 95                                     # the row starts ~95 px above the name (trigger tags first)
        bottom = int(_cy(skills[k + 1])) - 95 if k + 1 < len(skills) else 650
        rows = blue[max(0, ny - 110 - 340):max(0, ny + 15 - 340)]
        chosen = rows.size and rows.mean() > 0.5
        trig = next((d["t"] for d in words if 140 <= _cx(d) <= 300 and -90 <= _cy(d) - ny <= -55 and re.search(r"回复|触发", d["t"])), "")
        trig = trig.replace("自动触发", "/自动触发").replace("手动触发", "/手动触发").lstrip("/")
        text = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"])) if 115 <= _cx(d) <= 360
                       and top <= _cy(d) < bottom and d["t"] != trig and not re.search(r"^(自动|攻击)回复", d["t"]))
        title = _verified_skill_label(operator, s["t"], text)
        titles.append(title)
        items.append(f"{title}{'(✓当前选用)' if chosen else ''}" + (f"[{trig}]" if trig else "") + f"@{_c(s)}" + (f": {text}" if text else ""))
    # the thing to tap is the square skill ICON over the name (x 17-88, centre ~57 px above the name's centre): live
    # 11-12 three taps on the NAME of 予愿安洁莉娜's 重力自定义 did not select it, the icon did
    icons = " | ".join(f"{title}@{int(_cx(s))},{int(_cy(s)) - 57}" for title, s in zip(titles, skills))
    return ["技能(从上到下): " + " | ".join(items),
            "技能图标(选技能点这里; 点名字不一定生效): " + icons]


def info_enemy_intel(e, frame, words):
    """敌方情报 (enemy handbook opened from a stage / node panel): the selected enemy's grades and abilities."""
    lab = next((d for d in words if "法术抗性" in d["t"]), None)
    name = next((d for d in words if CJK.search(d["t"]) and 700 <= _cx(d) <= 1000 and 130 <= _cy(d) <= 170 and d["h"] >= 18), None)
    kind = next((d["t"] for d in words if 680 <= _cx(d) <= 900 and 175 <= _cy(d) <= 205 and CJK.search(d["t"])), "")
    grades = []
    for key in ("生命值", "攻击力", "防御力", "法术抗性", "攻击速度", "移动速度", "元素抗性", "损伤抵抗"):
        d = next((w for w in words if key in w["t"]), None)
        if d is None:
            continue
        g = next((w["t"] for w in words if re.fullmatch(r"S{0,2}[A-E]\+?", w["t"]) and 0 < _cx(w) - (d["x"] + d["w"]) < 130
                  and abs(_cy(w) - _cy(d)) < 14), None)
        if g is None and frame is not None:              # single letter missed by the detector: read its fixed slot
            gx = 1019 if _cx(d) < 1000 else 1222          # grade columns of the left / right attribute lists
            raw = _cached_ocr(e, frame, (gx - 20, int(_cy(d)) - 15, 40, 30)).strip().upper()
            g = raw if re.fullmatch(r"S{0,2}[A-E]\+?", raw) else "?"
        g = g or "?"
        grades.append(f"{key}{g}")
    weight = next((m.group(0) for w in words if "重量" in w["t"] for x in words
                   if abs(_cy(x) - _cy(w)) < 12 and 0 < x["x"] - (w["x"] + w["w"]) < 90 for m in [re.fullmatch(r"\d", x["t"])] if m), None)
    ab = next((d for d in words if d["t"] == "能力"), None)
    abil = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"], d["x"])) if ab and d["y"] > ab["y"] + 10 and d["x"] > 650)
    tabs = " ".join(f"{d['t']}@{_c(d)}" for d in words if d["t"] in ("全部", "精英", "领袖") and d["y"] < 90)
    nm = name["t"] if name else "?"
    out = [f"敌方情报: 选中={nm}" + (f"({kind})" if kind else "") + " | " + " ".join(grades) + (f" 重量{weight}" if weight else "")
           + (f" | 能力: {abil.replace('·', ' ·').strip()}" if abil else "")]
    if nm in _battle_data()["enemies"]:
        out.append("数据: " + _fmt_enemy(nm))
    out.append("左侧列表点别的敌人; 页签: " + (tabs or "全部/精英/领袖") + " | 返回: back")
    return out


def info_loading(e, frame, words):
    tip = next((d["t"] for d in words if CJK.search(d["t"]) and len(d["t"]) >= 8), None)
    return ["加载中" + (f"(提示: {tip})" if tip else "") + " | 用 wait/gone 等它结束, 不要点击"]


ROGUE_FLOORS =("玻利瓦尔肤层", "甜美的伤口", "血色空脉", "受害者腐殖", "卡德霍之颅", "源流交汇处", "未萌生的摇篮")
# floor name -> number.  The sixth floor has two names: 源流交汇处 and 盲目者所见 (the title line reads "(VI)" on both)
ROGUE_FLOOR_NO = {**{n: i + 1 for i, n in enumerate(ROGUE_FLOORS[:6])}, "盲目者所见": 6}
ROGUE_NODES = {"battle_normal": "作战", "battle_elite": "紧急作战", "battle_savage": "凶险作战", "savage": "凶险", "duel": "对决",
               "battle_boss_cadejo": "BOSS", "battle_mid_boss_shsgzd": "险路恶敌", "battle_mid_boss_shwksc": "险路恶敌",
               "hide_battle": "隐藏作战", "hide_invisible": "未探明", "incident": "不期而遇", "wish": "许愿", "rest": "休整",
               "sacrifice": "献祭", "evacuate": "撤离", "portal": "传送", "door": "门", "light": "光点", "employ": "招募",
               "shop": "行商", "scrap_shop": "秘境行商", "informant": "线人", "expedition": "远征", "final": "终点",
               "current_marker": "当前位置"}


def _c(d):
    return f"{d['x'] + d['w'] // 2},{d['y'] + d['h'] // 2}"


ROGUE_STEP = 101.0          # node spacing at the standard (zoomed-out) map scale
ROGUE_NOT_NODE = re.compile(r"[\d()（）?？]|剩余|可移动|行动力|价格|收下|离开|装载|前往|移动方式|耗尽")


def rogue_linked(sc, strict=False):
    """sc = (brightness above background along the line, longest coherent thin-ridge run in samples).

    Tuned on 490 hand-labelled node pairs (two floors, walking and vehicle modes), zero errors: real lines
    have brightness >= 9.5 and a run >= 6 (run can be shorter only on the highlighted lines next to the
    player, brightness >= 80); glow and tendrils around icons reach brightness 22 but their run stays <= 4.
    strict = evidence needed to assume a node nobody labelled at the far end.
    """
    bright, run = sc
    if strict:
        return bright >= 8 and run >= 8
    return bright >= 40 or (bright >= 7.5 and run >= 5) or bright >= 12 or (run >= 9 and bright >= 2)


def _rel(i, j):
    """Grid offset from the player as arrows: (2, -1) -> '→2↑1'."""
    s = (f"→{i}" if i > 0 else f"←{-i}" if i < 0 else "") + (f"↓{j}" if j > 0 else f"↑{-j}" if j < 0 else "")
    return s or "0"


def _dw(s):
    return sum(2 if ord(c) > 0x2E7F else 1 for c in s)


def rogue_grid(labels, edges):
    """Text picture of the map lattice. labels: {(i, j): label}, (0, 0) = player; edges: pairs of (i, j)."""
    es = {frozenset(x) for x in edges}
    i0, i1 = min(i for i, _ in labels), max(i for i, _ in labels)
    j0, j1 = min(j for _, j in labels), max(j for _, j in labels)

    def cell(i, j):
        lab = labels.get((i, j))
        if lab is None:
            return "·"
        if (i, j) == (0, 0):
            m = re.match(r"当前位置\((.+)\)", lab)
            return "★" + (m[1] if m else "我")
        return "○" if lab == "空节点" else lab

    width = max(_dw(cell(i, j)) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)) + 2
    pad = lambda s, ch=" ": s + ch * max(0, width - _dw(s))
    rows = ["列    " + "".join(pad(_rel(i, 0) if i else "0") for i in range(i0, i1 + 1))]
    for j in range(j0, j1 + 1):
        line = ""
        for i in range(i0, i1 + 1):
            link = frozenset(((i, j), (i + 1, j))) in es
            line += pad(cell(i, j) + (" " if link else ""), "─" if link else " ")
        rows.append(f"行{(_rel(0, j) if j else '0'):<3} " + line.rstrip())
        if j < j1:
            v = "".join(pad("│" if frozenset(((i, j), (i, j + 1))) in es else "") for i in range(i0, i1 + 1))
            rows.append("      " + v.rstrip())
    return rows


def _crosshair_arms(gray, hx, hy, s):
    """How many of the 4 diagonal arms of the X crosshair around the player's node (15..36 px from the centre per
    axis at standard zoom, 1 px wide) are visible as a bright thin line.  The centre may be off by up to 3 px."""
    import numpy as np
    g = gray.astype(np.int16)
    h, w = g.shape
    ds = np.arange(int(16 * s), int(36 * s))
    n = 0
    for sx, sy in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
        best = 0.0
        for ox in range(-3, 4):
            for oy in range(-3, 4):
                xs, ys = hx + ox + sx * ds, hy + oy + sy * ds
                ok = (xs >= 6) & (xs < w - 6) & (ys >= 6) & (ys < h - 6)
                if not ok.any():
                    continue
                xs, ys = xs[ok], ys[ok]
                v = g[ys, xs]
                side = np.maximum(g[ys + sy * 4, xs - sx * 4], g[ys - sy * 4, xs + sx * 4])   # 4 px either side
                best = max(best, float(((v >= 110) & (v - side >= 30)).mean()))
        n += best >= 0.6
    return n


@lru_cache(maxsize=48)
def _disk_kernel(z, r0, r1):
    import numpy as np
    k = int(round(r1 * z)) + 1
    yy, xx = np.mgrid[-k:k + 1, -k:k + 1]
    rr = np.sqrt(xx ** 2 + yy ** 2)
    ker = ((rr >= r0 * z) & (rr <= r1 * z)).astype(np.float32)
    return ker / ker.sum()


class _MapFeat:
    """Evaluate the same disc/ring filters only where the grid can contain a marker."""

    def __init__(self, gf, sat, z):
        self.gf, self.sat, self.z = gf, sat, z
        self._dots = {}

    def _ring(self, plane, r0, r1, box):
        import cv2
        ker = _disk_kernel(self.z, r0, r1)
        k = ker.shape[0] // 2
        x0, y0, x1, y1 = box
        x, y = max(0, x0-k), max(0, y0-k)
        # Include the complete kernel halo. Replication can therefore occur
        # only at an actual screen boundary, never on an interior crop edge.
        tile = plane[y:y1+k, x:x1+k]
        out = cv2.filter2D(tile, cv2.CV_32F, ker, borderType=cv2.BORDER_REPLICATE)
        return out[y0-y:y1-y, x0-x:x1-x]

    def dot(self, x, y):
        """Search the original ±4 scaled pixels for the grey disc with a sharp rim."""
        # Several neighbours and growth passes can test the same unlabelled
        # cell. The filters use integer centres, and this object owns one frame.
        key = int(x), int(y)
        if key not in self._dots:
            self._dots[key] = self._dot(*key)
        return self._dots[key]

    def _dot(self, x, y):
        import numpy as np
        s = int(round(4 * self.z))
        y0, x0 = max(0, int(y) - s), max(0, int(x) - s)
        x1 = min(self.gf.shape[1],int(x)+s+1)
        y1 = min(self.gf.shape[0],int(y)+s+1)
        if x1 <= x0 or y1 <= y0:
            return False
        box = x0,y0,x1,y1
        gd = self._ring(self.gf, 0, 5, box)
        gr = self._ring(self.gf, 6, 8, box)
        go = self._ring(self.gf, 11, 16, box)
        edge = np.abs(gr - go) + np.abs(gd - gr)
        win = edge + 0.5 * (self._ring(self.sat, 11, 16, box) - self._ring(self.sat, 0, 5, box))
        iy, ix = np.unravel_index(int(win.argmax()), win.shape)
        # dots are dark grey discs (centre ~43, edge 44-51); a white UI icon on the lattice point (the cube on the
        # 当前装载 card) has edge ~177 and a centre ~214
        e_, centre = float(edge[iy, ix]), float(gd[iy, ix])
        sc_ = float(win[iy, ix])
        if sc_ >= 120 and 110 < e_ <= 200 and centre <= 100:
            return True                                  # on a bright ground: dark disc, white ring, strong edge
        return sc_ >= 45 and 30 <= e_ <= 110 and centre <= 120

    def badge_at(self, x, y):
        """Centre of a small white disc at the node's top right, or None (ring brighter than around it by >= 85)."""
        import numpy as np
        z = self.z
        y0, y1, x0, x1 = int(y - 30 * z), int(y - 4 * z) + 1, int(x + 12 * z), int(x + 32 * z) + 1
        if y0 < 0 or x0 < 0 or x1 > self.gf.shape[1] or y0 >= self.gf.shape[0]:
            return None
        box = x0, y0, x1, min(y1, self.gf.shape[0])
        r, o = self._ring(self.gf, 10, 13, box), self._ring(self.gf, 17, 21, box)
        d = np.where(r >= 115, r - o, -1e9)
        iy, ix = np.unravel_index(int(d.argmax()), d.shape)
        if d[iy, ix] < 85:
            return None
        cx, cy = x0 + ix, y0 + iy
        # a badge is a white/grey disc with a dark picture in it; a glowing node icon (秘境行商's gold sphere) is
        # bright too but coloured and without dark pixels (badges: ring sat <= 20, dark >= 0.48; glow: 91, 0.05)
        k = int(round(14 * z))
        yy, xx = np.mgrid[-k:k + 1, -k:k + 1]
        rr = np.sqrt(xx ** 2 + yy ** 2)
        pg = self.gf[cy - k:cy + k + 1, cx - k:cx + k + 1]
        ps = self.sat[cy - k:cy + k + 1, cx - k:cx + k + 1]
        if pg.shape != rr.shape:
            return None
        ring_sat = float(ps[(rr >= 10 * z) & (rr <= 13 * z)].mean())
        dark = float((pg[rr <= 8 * z] < 90).mean())
        if ring_sat > 50 or dark < 0.25:
            return None
        # a closed disc: in every one of 8 directions the rim is brighter than just outside it (darkest rim sector
        # minus brightest outside sector: badges 29..54, a glowing goat-shaped boss icon -24)
        k2 = int(round(22 * z))
        yy, xx = np.mgrid[-k2:k2 + 1, -k2:k2 + 1]
        rr2 = np.sqrt(xx ** 2 + yy ** 2)
        sec = ((np.arctan2(yy, xx) + np.pi) / (2 * np.pi) * 8).astype(int) % 8
        p2 = self.gf[cy - k2:cy + k2 + 1, cx - k2:cx + k2 + 1]
        if p2.shape != rr2.shape:
            return None
        rim = (rr2 >= 11 * z) & (rr2 <= 13.5 * z)
        far = (rr2 >= 17 * z) & (rr2 <= 21 * z)
        rim_min = min(float(p2[rim & (sec == s)].mean()) for s in range(8))
        out_max = max(float(p2[far & (sec == s)].mean()) for s in range(8))
        return (cx, cy) if rim_min - out_max >= 10 else None


def _grey_dot(feat, x, y):
    return feat.dot(x, y)


# Right edge of the readable map.  It used to be 1100 to keep clear of the 行动力 box, which also threw away the whole
# visible column at x~1145 below that box (floor 5: 3 named nodes + a dot).  The box itself is excluded by _map_blocked.
MAP_RIGHT = 1250


def _map_blocked(x, y, limit_x):
    """Lattice points covered by UI: the 行动力 box (top right) and, with a node panel open, the panel's header (its
    badge icon once passed for an empty dot).  Nodes there are not read; the floor template fills them in."""
    # the node panel (limit 820) puts its type badge at ~(778,167); other panels (移动方式 870, 930) leave the map alone
    return (x > 1085 and y < 195) or (limit_x == 820 and limit_x - 75 <= x <= limit_x and 125 <= y <= 205)


_BADGE_TPL = {}
BADGE_SHORT = {"acorn": "橡果", "beast": "兽头", "informant": "人形", "other": "其他"}
BADGE_NAMES = {"acorn": "可能是藏果地(给恋家果/光彩松露/板藤)",
               "beast": "可能是流窜「居民」(每走一步它沿路走1格, 占住的节点要打一场且挡徒步; 第4层有“居民”据点时出现)",
               "informant": "可能是线人与线索(不期而遇「线人」, 可得沙盘α; 二到四层没进会重复出现)",
               "other": "没见过的标记(结局削弱节点: 狐狸头=光明之末 鸟头=神明之殇 羊头=文明之烬; 不确定就 scout 看节点面板)"}


def _node_badge(feat, gray, x, y, z):
    """Small white disc at a node's top right (+19..21, -13..-19 at zoom 1): a node marker (流窜「居民」, 藏果地, the
    ending markers …).  Ring brighter than its surroundings by >= 85 (4 badges: 105-111; plain nodes <= 67)."""
    import cv2
    import numpy as np
    at = feat.badge_at(x, y)
    if not _BADGE_TPL:
        for name in (k for k in BADGE_NAMES if k != "other"):
            t = cv2.imdecode(np.fromfile(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tpl",
                                                      f"rogue_badge_{name}.png"), dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
            if t is not None:
                _BADGE_TPL[name] = t
    if at is None:
        # A luminous 先行一步 icon can drown out the lower rim. Only
        # accept a strong full beast template in its narrow badge slot.
        t = _BADGE_TPL.get("beast")
        if t is None or z != 1.0 or y < 43 or x < 0:
            return None
        slot = gray[int(y)-42:int(y)+9, int(x)+1:int(x)+42]
        if slot.shape == (51, 41) and cv2.matchTemplate(slot,t,cv2.TM_CCOEFF_NORMED).max() >= .75:
            return "beast"
        return None
    cx, cy = at
    h = int(round(13 * z))
    crop = gray[cy - h - 3:cy + h + 4, cx - h - 3:cx + h + 4]
    kind, top = None, 0.0
    for name, t in _BADGE_TPL.items():
        tt = t if z == 1.0 else cv2.resize(t, None, fx=z, fy=z, interpolation=cv2.INTER_LINEAR)
        if crop.shape[0] < tt.shape[0] or crop.shape[1] < tt.shape[1]:
            continue
        s = float(cv2.matchTemplate(crop, tt, cv2.TM_CCOEFF_NORMED).max())
        if s > top:
            kind, top = name, s
    return kind if top >= 0.6 else "other"


def _fit_pitch(vals, nominal):
    """The lattice spacing along one axis that puts most of `vals` (px offsets of node candidates from the player) on
    multiples of itself, searched within 8 % of `nominal`; `nominal` when the points do not say otherwise (fewer
    than five on the lattice, none three cells out, or no gain over the nominal spacing)."""
    vals = [v for v in vals if abs(v) > 0.5 * nominal]
    if len(vals) < 5:
        return nominal

    def fit(st):
        res = [abs(v - round(v / st) * st) for v in vals]
        inl = [r for r in res if r <= 5.0]
        return len(inl), -sum(inl)

    best, bs = fit(nominal), nominal
    k = -40
    while k <= 40:
        st = nominal * (1 + k * 0.002)
        f = fit(st)
        if f > best:
            best, bs = f, st
        k += 1
    n0 = fit(nominal)
    far = any(abs(round(v / bs)) >= 3 and abs(v - round(v / bs) * bs) <= 5.0 for v in vals)
    if bs == nominal or best[0] < 5 or not far or best[0] < n0[0] + 3 or abs(bs - nominal) < 0.025 * nominal:
        return nominal
    return bs


def _channel_bounds(frame):
    """Exact per-pixel extremes on BGR frames, including strided counter crops."""
    import cv2
    import numpy as np
    if frame.size and frame.ndim == 3 and frame.shape[2] == 3 and frame.dtype in (np.uint8, np.int16):
        b, g, r = cv2.split(frame)
        return cv2.min(cv2.min(b, g), r), cv2.max(cv2.max(b, g), r)
    return frame.min(axis=2), frame.max(axis=2)


def _line_planes(frame):
    """Bright strokes on dark ground, and dark strokes on bright ground."""
    import numpy as np
    lo, hi = _channel_bounds(frame)
    return lo.astype(np.float32), np.subtract(255.0, hi, dtype=np.float32)


def _link_scores(mn, dk, starts, zoom):
    """Score the same 23 by 37 samples on each candidate horizontal or vertical edge.
    A batch is local to one frame. Keep each ridge scan independent.
    """
    import numpy as np
    if not starts:
        return []
    dist = np.arange(28, 74, 2, dtype=np.float32) * zoom
    offs = np.arange(-18, 19, dtype=np.float32) * zoom
    # Cells are ordered by (column, row). Only +x and +y occur. Preserve
    # the original rounding order for subpixel lattices and zoomed footage.
    xs = np.empty((len(starts), 23, 37), dtype=np.int32)
    ys = np.empty_like(xs)
    for i, ((x, y), horizontal) in enumerate(starts):
        if horizontal:
            xs[i] = np.rint(x + dist)[:, None]
            ys[i] = np.rint(y + offs)
        else:
            xs[i] = np.rint(x - offs)
            ys[i] = np.rint(y + dist)[:, None]
    xs.clip(0, 1279, out=xs)
    ys.clip(0, 719, out=ys)

    def sides(q):
        return np.concatenate((q[:, :, :6], q[:, :, 31:]), axis=2)

    def measure(q):
        peak = q[:, :, 9:28].max(axis=2)
        bg = np.median(sides(q), axis=2)
        # The 25th percentile of 21 samples is the sixth order statistic.
        bright = np.partition((peak - bg)[:, 1:22], 5, axis=1)[:, 5]
        sm = (q[:, :, :-4] + q[:, :, 1:-3] + q[:, :, 2:-2] + q[:, :, 3:-1] + q[:, :, 4:]) / 5.0
        k = 9 + sm[:, :, 7:24].argmax(axis=2)
        rows = np.arange(len(q))[:, None], np.arange(len(dist))
        def side(a):
            return (q[(*rows, k + 6*a)] + q[(*rows, k + 7*a)] +
                    q[(*rows, k + 8*a)] + q[(*rows, k + 9*a)]) / 4.0
        ridge = sm[(*rows, k-2)] - np.maximum(side(-1), side(1))
        result = []
        for light, levels, centers in zip(bright.tolist(), ridge.tolist(), k.tolist()):
            best = cur = gap = 0
            last = None
            for level, center in zip(levels, centers):
                if level >= 5 and (last is None or abs(center-last) <= 2):
                    cur, last, gap = cur+1, center, 0
                elif cur and gap == 0 and level >= 2:
                    gap = 1
                else:
                    cur, last, gap = 0, None, 0
                best = max(best, cur)
            result.append((light, best))
        return result

    result = measure(mn[ys, xs])
    dark = dk[ys, xs]
    ix = np.flatnonzero(np.median(sides(dark), axis=(1,2)) <= 150)
    if len(ix):
        for i, alt in zip(ix, measure(dark[ix])):
            if rogue_linked(alt) and not rogue_linked(result[i]):
                result[i] = alt
    return result


def _punctuated_node(e, frame, words, x, y, zoom, limit_x):
    """Particles beside a zoomed-in caption can look like a trailing colon.

    Only called at an actual line endpoint. Require one centred, complete
    catalogue name and a second, tighter crop reading the exact same name.
    """
    cy = int(y) + round(23 * zoom)
    near = [d for d in words if abs(_cx(d)-x) <= 7*zoom and abs(_cy(d)-cy) <= 5*zoom
            and CJK.search(d["t"])]
    if len(near) != 1 or near[0].get("s", 0) < .84:
        return None
    m = re.fullmatch(r"([一-鿿]{2,7})[：:。·.]", near[0]["t"])
    if not m or m[1] not in _rogue_names()[1]:
        return None
    name = m[1]
    dx, dy = round(6 * zoom * len(name) + 4), round(8 * zoom)
    if int(x)-dx < 0 or int(x)+dx > limit_x or cy-dy < 95 or cy+dy > 626:
        return None
    roi = (int(x)-dx, cy-dy, 2*dx, 2*dy)
    return name if _cached_ocr(e, frame, roi).strip() == name else None


def _recover_dot_label(e, frame, gray, n, limit_x):
    """A dim caption (e.g. 先行一步) can sit below a false empty-dot hit."""
    import cv2
    import numpy as np
    x, y = n["x"], n["y"]
    if x < 44 or x + 44 > limit_x or y + 31 > min(gray.shape[0], 625):
        return
    # Only text-like runs justify line OCR. A path through a dot generally
    # gives < 5 such columns. The two crops must agree on an entire label.
    strip = gray[y+11:y+30, x-38:x+38]
    detail = cv2.absdiff(strip, cv2.GaussianBlur(strip, (5, 5), 1.25))
    if np.count_nonzero((detail > 13).sum(axis=0) > 2) < 24:
        return
    t = _cached_ocr(e, frame, (x-44, y+9, 88, 22)).strip()
    names = _rogue_names()[1]
    if t in names and t == _cached_ocr(e, frame, (x-38, y+10, 76, 20)).strip():
        n["label"] = t
    elif t and any(name.startswith(t) for name in names):
        n["label"] = "未知节点"


@lru_cache(maxsize=1)
def _map_worker():
    # OpenCV releases the GIL. Keep one worker across frames, with no access
    # to the engine, OCR, template store, simulator or other mutable UI state.
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="map-dots")


def _empty_features(gray, tpl, zoom, limit_x):
    """One score image for dot peaks, recording calibration and dim-line recovery."""
    import cv2
    import numpy as np
    if tpl is None:
        return None, (0, 0), ()
    tg = cv2.cvtColor(tpl, cv2.COLOR_BGR2GRAY)
    if zoom != 1.0:
        tg = cv2.resize(tg, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_LINEAR)
    scores = cv2.matchTemplate(gray[95:615, 79:limit_x], tg, cv2.TM_CCOEFF_NORMED)
    scores[~np.isfinite(scores)] = 0
    peaks = []
    work = scores.copy()
    for _ in range(40):
        _, mx, _, loc = cv2.minMaxLoc(work)
        if mx < 0.62:
            break
        peaks.append(loc)
        cv2.rectangle(work, (max(0, loc[0]-25), max(0, loc[1]-25)), (loc[0]+25, loc[1]+25), 0, -1)
    return scores, (tg.shape[1], tg.shape[0]), peaks


def _marker_image(e, scale):
    import cv2
    key = ("marker", scale)
    if key not in e._gray_tpl:
        t = e.nodes.image("BlackFlow@Roguelike@current_marker.png")
        tg0 = None if t is None else cv2.cvtColor(t, cv2.COLOR_BGR2GRAY)
        e._gray_tpl[key] = tg0 if tg0 is None or scale == 1.0 else cv2.resize(
            tg0, None, fx=scale, fy=scale, interpolation=cv2.INTER_LINEAR)
    return e._gray_tpl[key]


def _marker_scores(gray, mt, right):
    import cv2
    import numpy as np
    scores = cv2.matchTemplate(gray[95:599, 79:right], mt, cv2.TM_CCOEFF_NORMED)
    scores[~np.isfinite(scores)] = 0
    return scores


def _matching_pass(gray, right, markers, empty):
    """OpenCV only. No engine access, controlled inputs, or node decisions."""
    import cv2
    scores = {}
    for scale, mt in markers:
        scores[scale] = raw = _marker_scores(gray, mt, right)
        if cv2.minMaxLoc(raw)[1] >= .72:
            return scores, scale, _empty_features(gray, empty, scale, right)
    # Weak candidates still go through the crosshair test on the caller.
    return scores, None, None


def map_controls(frame):
    """Visible toolbar or node drawer on an unobstructed map, for timing only."""
    import cv2
    if frame is None or frame.shape != (720, 1280, 3):
        return None
    def ink(x, y, right, bottom):
        return cv2.countNonZero(cv2.inRange(frame[y:bottom, x:right], (169,)*3, (255,)*3))
    if ink(880,643,1134,714) < 535:
        return None  # the operator and team buttons are hidden
    center, zoom = ink(35,495,75,534), ink(35,554,75,594)
    go = ink(1117,539,1258,574)
    if 153 <= center <= 220 and 144 <= zoom <= 220 and go < 40:
        return "map"
    if center < 35 and zoom < 35 and 570 <= go <= 980:
        return "node"
    return None


def map_wait_key(e, frame, target, anchor=None):
    """The camera, AP and drawer must agree across captures. Never infer a node."""
    import cv2
    if map_controls(frame) != target:
        return None
    ap = ap_read(frame)
    if not ap or not ap[1]:
        return None
    mt = _marker_image(e, 1.)
    if mt is None:
        return None
    right = 820 if target == "node" else MAP_RIGHT
    if anchor is not None:
        # An equally strong peak at a different pixel means the camera is
        # still moving. Require a new complete match on the next read.
        x, y = anchor[1:]
        h, w = mt.shape
        patch = frame[y-2:y+h+2,x-2:x+w+2]
        scores = cv2.matchTemplate(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY), mt, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(scores)
        if loc == (2,2) and score >= .72 and ap[0] == anchor[0]:
            return anchor
        return None
    scores = _marker_scores(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), mt, right)
    _, score, _, (x,y) = cv2.minMaxLoc(scores)
    if score >= .72:
        return ap[0], x+79, y+95


def prepare_map_pass(e, frame):
    """Start pixel searches during text recognition on an apparent map.

    The AP glyph and white count only choose what work to start. The OCR
    result independently selects the actual scene and panel boundary.
    """
    import cv2
    if (getattr(e, "frame", None) is not frame or getattr(e, "dirty", True)
            or getattr(e, "dry", False) or getattr(e, "frozen", None) is not None
            or getattr(e, "dp_clock", None) is not None or frame.shape != (720,1280,3)):
        return None
    ap = ap_read(frame)
    if not ap or not ap[1]:
        return None
    last = getattr(e, "_map_readout", None)
    if last is not None:
        import numpy as np
        if np.array_equal(frame, last[3]):
            return None
    white = cv2.inRange(frame[525:587,1050:1267], (146,146,146), (255,255,255))
    right = 820 if cv2.countNonZero(white) >= 500 else MAP_RIGHT
    markers = [(s, _marker_image(e,s)) for s in (1.0,1.713)]
    empty = e.nodes.image("BlackFlow@Roguelike@empty.png")
    if any(t is None for s,t in markers) or empty is None:
        return None
    gray = e.gray(frame)
    future = _map_worker().submit(_matching_pass, gray, right, markers, empty)
    return frame, gray, right, future


def _take_map_pass(e, frame, gray, limit_x):
    job = getattr(e, "_prepared_map", None)
    if not job:
        return {}, None, None
    e._prepared_map = None
    if (frame is job[0] and gray is job[1] and limit_x == job[2] and frame is e.frame
            and not e.dirty and not e.dry and e.frozen is None and getattr(e,"dp_clock",None) is None):
        try:
            return job[3].result()
        except Exception:
            pass  # independent foreground retry
    job[3].cancel()
    return {}, None, None


def rogue_map(e, frame, words, limit_x=None, anchor=None, connect=True, floor_no=None, *, scout_position=False):
    """Model of the roguelike map, or None if the player marker is not found.

    Nodes sit on a square lattice (one cell = one move). Returns
    {"here": (x, y), "zoom", "nodes": [{"label", "x", "y", "ij", "rel", "steps", "path", "route"}],
     "edges": {((i, j), (i2, j2))}, "labels": {(i, j): label}, "scores", "hidden": bool}.
    (i, j) = columns right / rows down from the player. The map is always one connected graph, so
    pieces that look separate are joined through their strongest (faint) line.
    scout_position is for relocating a previously identified cell while inspecting panels.
    Only on a live standard-zoom map it may return just the verified marker and zoom.
    """
    import cv2
    import numpy as np
    limit_x = MAP_RIGHT if limit_x is None else limit_x
    gray = e.gray(frame)
    step = label_dy = here = None
    if anchor is not None:                                 # (x, y, zoom): player position known from a previous view
        here, zoom = (int(anchor[0]), int(anchor[1])), anchor[2]
        step, label_dy = ROGUE_STEP * zoom, (25 if zoom == 1.0 else 35)
    pending = None
    prepared, pre_scale, pre_empty = ({}, None, None)
    if anchor is None and not scout_position:
        prepared, pre_scale, pre_empty = _take_map_pass(e,frame,gray,limit_x)
    weak = []                                              # (score, here, scale, dy) below the strong threshold
    for scale, dy in (() if anchor is not None else ((1.0, 25), (1.713, 35))):   # standard zoom, then zoomed-in
        mt = _marker_image(e, scale)
        if mt is None:
            return None
        if scale == 1.0 and not scout_position and not prepared:
            # Overlap independent full-size searches. Other zooms always
            # compute their own scores. Position-only scouts skip this work.
            tpl = e.nodes.image("BlackFlow@Roguelike@empty.png")
            if tpl is not None:
                pending = _map_worker().submit(_empty_features, gray, tpl, scale, limit_x)
        res = prepared[scale] if scale in prepared else _marker_scores(gray, mt, limit_x)
        _, mx, _, loc = cv2.minMaxLoc(res)
        if mx >= 0.72:
            here = (int(79 + loc[0] + mt.shape[1] / 2 + 24 * scale), int(95 + loc[1] + mt.shape[0] / 2 + 2 * scale))
            step, label_dy, zoom = ROGUE_STEP * scale, dy, scale
            break
        for _ in range(4):                                 # keep the next best peaks for the second-stage check
            if mx < 0.6:
                break
            weak.append((mx, (int(79 + loc[0] + mt.shape[1] / 2 + 24 * scale), int(95 + loc[1] + mt.shape[0] / 2 + 2 * scale)), scale, dy))
            res[max(0, loc[1] - 20):loc[1] + 20, max(0, loc[0] - 20):loc[0] + 20] = -1
            _, mx, _, loc = cv2.minMaxLoc(res)
    if here is None and weak:
        # The MAA template includes the dark background around the figure, so standing ON a node icon (a shop just
        # visited) drops the score to 0.66-0.71.  Accept such a peak only when the X-shaped crosshair drawn around
        # the player's node is there too: >= 3 of its 4 arms on all 4 true weak markers in the recordings, 0 arms on
        # every look-alike peak (dark uniform areas, node art).
        for mx, pos, scale, dy in sorted(weak, reverse=True):
            if _crosshair_arms(gray, pos[0], pos[1], scale) >= 3:
                here, step, label_dy, zoom = pos, ROGUE_STEP * scale, dy, scale
                break
    if here is None:
        return None
    if (scout_position and anchor is None and zoom == 1.0
            and getattr(e, "frozen", None) is None and not getattr(e, "dry", False)):
        # All centres are exactly here + (i,j)*101 in this mode. Never reuse
        # a previous marker: opening a panel moves the map under the cursor.
        return {"here": here, "zoom": zoom, "nodes": [], "position_only": True}
    nodes = {}
    top, bottom, left = 105, 610, 60
    ex0, ey0 = 79, 95
    if pre_scale == zoom and pre_empty is not None:
        empty_res, dims, peaks = pre_empty
    elif pending is not None and zoom == 1.0:
        empty_res, dims, peaks = pending.result()
    else:
        tpl = e.nodes.image("BlackFlow@Roguelike@empty.png")
        empty_res, dims, peaks = _empty_features(gray, tpl, zoom, limit_x)
    eh = dims[0] // 2, dims[1] // 2

    sx = sy = step
    if getattr(e, "frozen", None) is not None:
        # a recording: its picture may be scaled / stretched — fit the spacing to what is on the frame
        try:
            pts = [(d["x"] + d["w"] / 2.0, d["y"] + d["h"] / 2.0 - label_dy) for d in words
                   if d["x"] + d["w"] <= limit_x and 150 <= d["y"] <= 620 and CJK.search(d["t"]) and 2 <= len(d["t"]) <= 7
                   and not ROGUE_NOT_NODE.search(d["t"]) and _is_node_name(d["t"])]
            pts.extend((ex0 + x + dims[0] / 2.0, ey0 + y + dims[1] / 2.0) for x, y in peaks)
            sx = _fit_pitch([x - here[0] for x, _ in pts], step)
            sy = _fit_pitch([y - here[1] for _, y in pts], step)
        except Exception:
            sx = sy = step

    def at(i, j):
        return here[0] + i * sx, here[1] + j * sy

    def add(label, x, y, tol=34):
        i, j = round((x - here[0]) / sx), round((y - here[1]) / sy)
        gx, gy = at(i, j)
        if abs(x - gx) > tol or abs(y - gy) > tol:
            return
        old = nodes.get((i, j))
        if old is not None and old["label"] == "当前位置" and label not in ("空节点", "未知节点"):
            old["label"] = f"当前位置({label})"           # standing on a node (a shop just visited): keep its name
            return
        if old is None or (old["label"] in ("空节点", "未知节点") and label not in ("空节点", "未知节点")):
            nodes[(i, j)] = {"label": label, "x": int(gx), "y": int(gy), "ij": (i, j)}

    if left <= here[0] <= limit_x and 95 <= here[1] <= bottom:
        nodes[(0, 0)] = {"label": "当前位置", "x": here[0], "y": here[1], "ij": (0, 0)}
    for d in words:
        if (79 <= d["x"] or d["x"] + d["w"] / 2 >= 52) and d["x"] + d["w"] <= limit_x and 150 <= d["y"] <= 620 and CJK.search(d["t"]) and 2 <= len(d["t"]) <= 7 \
                and not ROGUE_NOT_NODE.search(d["t"]) and _is_node_name(d["t"]):
            add(fix_node(d["t"]), d["x"] + d["w"] // 2, d["y"] + d["h"] // 2 - label_dy, tol=34 * zoom)
        elif d["x"] < 150 and 480 <= d["y"] <= 620 and 3 <= len(d["t"]) <= 5 and re.fullmatch(r"[一-鿿]+", d["t"]):
            # under the zoom buttons at the bottom left only the tail of a name shows (「路相逢」 of 狭路相逢)
            full = [n for n in (_rogue_names()[1] or ()) if len(n) > len(d["t"]) and n.endswith(d["t"])]
            if len(full) == 1:
                right = d["x"] + d["w"]                    # the name is centred under its node: place it by its right end
                add(full[0], right - d["w"] * len(full[0]) / len(d["t"]) / 2.0, d["y"] + d["h"] // 2 - label_dy, tol=40 * zoom)
    for x, y in peaks:                                    # weak matches are fine: they must sit on the lattice
        x, y = ex0 + x + eh[0], ey0 + y + eh[1]
        if not _map_blocked(x, y, limit_x):
            add("空节点", x, y, tol=12 * zoom)
    if (0, 0) in nodes and not nodes[(0, 0)]["label"].startswith("当前位置"):
        nodes[(0, 0)]["label"] = "当前位置(" + nodes[(0, 0)]["label"] + ")"

    # ---- lines: a thin grey hand-drawn stroke between two lattice points (it may wobble and have gaps).
    # The min colour channel removes the coloured background. Two measures: how bright the path is over
    # its darker quarter, and how long a thin ridge runs along it without jumping sideways (icon glow is
    # bright but broad; icon details are thin but short).
    mn, dk = _line_planes(frame)
    scores, sampled, hidden = {}, {}, False
    feat = _MapFeat(gray.astype(np.float32), cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)[..., 1].astype(np.float32), zoom)

    def sample(keys):
        todo = sorted(set(keys) - sampled.keys())
        if not todo:
            return
        starts = [(at(*a) if a != (0, 0) else here, a[1] == b[1]) for a,b in todo]
        sampled.update(zip(todo, _link_scores(mn, dk, starts, zoom)))

    def score(p, q):
        key = (p, q) if p <= q else (q, p)
        if key not in sampled:
            sample([key])
        # Report only the original pairs that actually participated in the scan.
        scores[key] = sampled[key]
        return scores[key]

    sample((a, b) if a < b else (b, a)
           for a in nodes for i,j in ((1,0),(-1,0),(0,1),(0,-1))
           for b in [(a[0]+i, a[1]+j)])

    # ---- nodes the labels / dot template missed: a strong line always ends at a node
    for _ in range(6):
        grew = False
        for (i, j) in list(nodes):
            for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                p = (i + di, j + dj)
                if p in nodes:
                    continue
                x, y = at(*p)
                if not (top <= y <= bottom and left <= x):
                    continue
                if x > limit_x or _map_blocked(x, y, limit_x):
                    hidden = hidden or (x < 1180 and rogue_linked(score((i, j), p), strict=True))
                    continue
                if not rogue_linked(score((i, j), p), strict=True):
                    # a dim empty dot (on a coloured background the MAA dot template scores ~0.38) whose line is
                    # hidden behind the neighbour's big icon: a grey disc with a crisp edge on the lattice point
                    if not (x + 20 * zoom <= limit_x and _grey_dot(feat, x, y)):
                        continue
                    nodes[p] = {"label": "空节点", "x": int(x), "y": int(y), "ij": p}
                    grew = True
                    continue
                label = "未知节点"
                if empty_res is not None:
                    cx, cy = int(x - ex0 - eh[0]), int(y - ey0 - eh[1])
                    r = int(10 * zoom)
                    win = empty_res[max(0, cy - r):cy + r + 1, max(0, cx - r):cx + r + 1]
                    if win.size and float(win.max()) >= 0.42:
                        label = "空节点"
                if label == "未知节点":                    # dim label the detector skipped: read its fixed box
                    w = int(120 * zoom)
                    t = _punctuated_node(e, frame, words, x, y, zoom, limit_x)
                    if not t:
                        t = _cached_ocr(e, frame, (int(x - w / 2), int(y + label_dy - 13), w, 26)).strip()
                    if 2 <= len(t) <= 7 and re.fullmatch(r"[一-鿿]+", t):
                        label = t
                    elif x + 20 * zoom <= limit_x and _grey_dot(feat, x, y):
                        label = "空节点"                    # no name under it and a grey dot on the point
                nodes[p] = {"label": label, "x": int(x), "y": int(y), "ij": p}
                grew = True
        if not grew:
            break

    if zoom == 1.0 and not scout_position and callable(getattr(e, "ocr_line", None)):
        for n in nodes.values():
            if n["label"] in ("空节点", "未知节点"):
                _recover_dot_label(e, frame, gray, n, limit_x)

    edges = set()
    for (i, j) in nodes:
        for di, dj in ((1, 0), (0, 1)):
            p = (i + di, j + dj)
            if p in nodes and rogue_linked(score((i, j), p)):
                edges.add(((i, j), p))

    # ---- nodes that only "lines" vouch for and the floor's layout has no place for
    ghosts = []
    try:
        fno = floor_no or rogue_floor_no(words)
        if fno:
            ghosts = floor_ghosts(e, {k: v["label"] for k, v in nodes.items()}, edges, fno,
                                  ("未知节点", "空节点") if getattr(e, "frozen", None) is not None else ("未知节点",))
            for g in ghosts:
                nodes.pop(g, None)
            edges = {pq for pq in edges if pq[0] not in ghosts and pq[1] not in ghosts}
    except Exception:
        ghosts = []

    # ---- the map is one connected graph: join separate pieces through their strongest candidate line
    comp = {k: k for k in nodes}

    def find(k):
        while comp[k] != k:
            comp[k] = comp[comp[k]]
            k = comp[k]
        return k

    for a, b in edges:
        comp[find(a)] = find(b)
    weak = set()
    while connect:
        best = None
        for (i, j) in nodes:
            for di, dj in ((1, 0), (0, 1)):
                p = (i + di, j + dj)
                if p in nodes and find((i, j)) != find(p):
                    sc = score((i, j), p)
                    if (sc[0] >= 5 or sc[1] >= 5) and (best is None or sc[0] + sc[1] > best[0]):
                        best = (sc[0] + sc[1], (i, j), p)
        if best is None:
            break
        edges.add((best[1], best[2]))
        weak.add((best[1], best[2]))
        comp[find(best[1])] = find(best[2])

    adj = {}
    for a, b in edges:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    steps, prev, queue = {(0, 0): 0}, {}, [(0, 0)]
    while queue:
        u = queue.pop(0)
        for v in sorted(adj.get(u, [])):
            if v not in steps:
                steps[v], prev[v] = steps[u] + 1, u
                queue.append(v)
    arrow = {(1, 0): "→", (-1, 0): "←", (0, 1): "↓", (0, -1): "↑"}
    out = []
    for ij, n in nodes.items():
        path, u = [], ij
        while u in prev:
            path.append(u)
            u = prev[u]
        path.reverse()
        chain = [(0, 0)] + path
        n["steps"] = steps.get(ij)
        n["path"] = [(nodes[q]["x"], nodes[q]["y"]) for q in path]
        n["route"] = "".join(arrow[(chain[k + 1][0] - chain[k][0], chain[k + 1][1] - chain[k][1])] for k in range(len(chain) - 1))
        n["rel"] = _rel(*ij)
        badge = _node_badge(feat, gray, n["x"], n["y"], zoom)
        if badge:
            n["badge"] = badge
        out.append(n)
    out.sort(key=lambda n: (n["steps"] is None, n["steps"] or 0, n["y"], n["x"]))
    return {"here": here, "nodes": out, "edges": edges, "zoom": zoom, "scores": scores, "weak": weak, "hidden": hidden,
            "labels": {ij: n["label"] for ij, n in nodes.items()}}


_FLOOR_TPL = None
EXIT_LABELS = ("险路尽头", "险路恶敌", "险路小径")


def floor_templates(e):
    """MAA's BlackFlow floor layouts (roguelike/BlackFlow/map_templates.json): 43 templates, [row, col] cells."""
    global _FLOOR_TPL
    if _FLOOR_TPL is None:
        _FLOOR_TPL = []
        for root in e.cfg.get("maa_resource") or []:
            p = os.path.join(root, "roguelike", "BlackFlow", "map_templates.json")
            try:
                with open(p, encoding="utf-8") as f:
                    raw = json.load(f)["templates"]
            except (OSError, ValueError, KeyError):
                continue
            for t in raw:
                nodes = {tuple(c) for ed in t["edges"] for c in ed} | {tuple(t["start"])} | {tuple(c) for c in t["terminals"]}
                _FLOOR_TPL.append({"id": t["id"], "floor": t["floor"], "rows": t["rows"], "cols": t["columns"],
                                   "start": tuple(t["start"]), "exits": [tuple(c) for c in t["terminals"]],
                                   "exit_type": t.get("terminal_type", ""), "nodes": nodes,
                                   "edges": [(tuple(a), tuple(b)) for a, b in t["edges"]]})
            break
    return _FLOOR_TPL


FLOOR_COLS = 7                                           # floor 3's width; the default when a floor has no layout


def floor_cols(e, floor_no):
    """How many columns this floor's map has: the widest of its layouts (floors 1-2: 5, 3: 7, 4: 8, 5: 10)."""
    ws = [t["cols"] for t in floor_templates(e) if t["floor"] == floor_no]
    return max(ws) if ws else FLOOR_COLS


def split_island(nodes, edges, width=FLOOR_COLS):
    """A floor can show a second block of nodes beside its map that no link joins to it (live 11-14 run 29 floor 3:
    eight nodes with 命运所指, one empty column to the right of the 7-column map).  When what was seen is wider than
    a layout can be, an empty column that no link crosses divides it: the side with fewer nodes is the island.
    nodes: {(i, j): label}.  -> (floor nodes, floor edges, island nodes) — everything and {} when nothing divides."""
    if not nodes:
        return nodes, edges, {}
    cols = sorted({ij[0] for ij in nodes})
    if cols[-1] - cols[0] + 1 <= width:
        return nodes, edges, {}
    for g in range(cols[0] + 1, cols[-1]):
        if g in cols or any((a[0] < g) != (b[0] < g) for a, b in edges):
            continue
        left = {ij for ij in nodes if ij[0] < g}
        right = set(nodes) - left
        main = left if len(left) >= len(right) else right
        mc = sorted({ij[0] for ij in main})
        if mc[-1] - mc[0] + 1 > width:
            continue
        return ({ij: lab for ij, lab in nodes.items() if ij in main},
                {(a, b) for a, b in edges if a in main and b in main},
                {ij: lab for ij, lab in nodes.items() if ij not in main})
    return nodes, edges, {}


def island_splits(nodes, edges):
    """Every way to take a small block off the side of what was seen: an empty column that no link crosses, with at
    most three columns and fewer nodes on one side.  -> [(main nodes, main edges, island nodes)]."""
    out = []
    cols = sorted({ij[0] for ij in nodes})
    seen = set()
    for g in range(cols[0] + 1, cols[-1] + 1) if cols else ():
        # the line between column g - 1 and column g (the column between the two sides need not be empty: a stray
        # node read off a notice box may stand there)
        if any((a[0] < g) != (b[0] < g) for a, b in edges):
            continue
        left = {ij for ij in nodes if ij[0] < g}
        right = set(nodes) - left
        if not left or not right:
            continue
        main, isl = (left, right) if len(left) >= len(right) else (right, left)
        ic = sorted({ij[0] for ij in isl})
        if ic[-1] - ic[0] + 1 > 4 or len(isl) > 10 or len(main) < 6 or frozenset(isl) in seen:
            continue
        seen.add(frozenset(isl))
        out.append(({ij: lab for ij, lab in nodes.items() if ij in main},
                    {(a, b) for a, b in edges if a in main and b in main},
                    {ij: lab for ij, lab in nodes.items() if ij in isl}))
    return out


def floor_second(sc):
    """The best placement that is not sc[0]'s own (same layout at the same place with the side block taken off
    another way does not count as a rival)."""
    key = (sc[0]["tpl"]["id"], sc[0]["origin"])
    return next((x for x in sc[1:] if (x["tpl"]["id"], x["origin"]) != key), None)


def floor_match(e, nodes, edges, floor_no, flip=False):
    """floor_match_one over what was seen as it is (after split_island) and, when that divided nothing, over every
    island_splits division too (one point off each: a division has to earn its place).  Best first."""
    edges = {(tuple(a), tuple(b)) for a, b in edges}
    scored = floor_match_one(e, nodes, edges, floor_no, flip)
    if scored and not scored[0]["island"]:
        for main, me, isl in island_splits(nodes, edges):
            for x in floor_match_one(e, main, me, floor_no, flip):
                x["island"], x["score"] = isl, x["score"] - 1
                scored.append(x)
        scored.sort(key=lambda x: -x["score"])
    return scored


@lru_cache(maxsize=48)
def _floor_offsets(cells, links, exits, anchor, flip):
    """Immutable geometry only. Label, exit and link observations are scored afresh."""
    result = []
    for ra, ca in cells:
        r0, c0 = ((ra + anchor[1]) if flip else (ra - anchor[1])), ca - anchor[0]
        to = (lambda r, c, r0=r0, c0=c0: (c-c0,r0-r)) if flip else (lambda r, c, r0=r0, c0=c0: (c-c0,r-r0))
        tn = frozenset(to(*x) for x in cells)
        te = frozenset(frozenset((to(*a),to(*b))) for a,b in links)
        tx = frozenset(to(*x) for x in exits)
        result.append(((r0,c0),to,tn,te,tx))
    return tuple(result)


@lru_cache(maxsize=96)
def _floor_scores(layout, seen, obs_e, exits_seen, non_exits):
    """One frame may ask for ghost removal, pruning, fill and reporting.
    Key all evidence, including missing labels and the complete observed graph.
    """
    score_rows = []
    for origin, to, tn, te, tx in _floor_offsets(*layout):
        bad_nodes = len(seen-tn)
        ok_e = len(obs_e & te)
        bad_e = len(obs_e)-ok_e
        missed = sum(p <= seen for p in te-obs_e)
        exit_ok = len(exits_seen & tx)
        exit_bad = len(exits_seen)-exit_ok + len(tx & non_exits)
        score = 2*ok_e + 4*exit_ok - 5*bad_nodes - 4*bad_e - missed - 4*exit_bad
        score_rows.append((score,origin,to,bad_nodes+bad_e,missed,ok_e,te,tn,tx))
    return tuple(score_rows)


def floor_match_one(e, nodes, edges, floor_no, flip=False):
    """Place the seen part of the floor on each of MAA's layouts for this floor.  nodes: {(i, j): label} relative
    to the player (i right, j down), edges: {((i, j), (i2, j2))}.  Returns the scored placements, best first.
    Template row r / column c map to j = r - r0 (or r0 - r with flip), i = c - c0, the player at cell (r0, c0).
    A separate block beside the map (split_island) is left out of the fit and handed back as "island"; "origin"
    stays the player's cell in the layout's own rows / columns even when the player stands on that block."""
    nodes, edges, island = split_island(nodes, {(tuple(a), tuple(b)) for a, b in edges}, floor_cols(e, floor_no))
    obs_e = frozenset(frozenset(p) for p in edges)
    seen = frozenset(nodes)
    exits_seen = frozenset(ij for ij, lab in nodes.items() if lab in EXIT_LABELS)
    non_exits = frozenset(ij for ij, lab in nodes.items() if lab not in EXIT_LABELS + ("未知节点",))
    anchor = (0, 0) if (0, 0) in nodes or not nodes else min(nodes)
    scored = []
    for t in floor_templates(e):
        if t["floor"] != floor_no:
            continue
        layout = (tuple(t["nodes"]), tuple(t["edges"]), tuple(t["exits"]), anchor, flip)
        for score, origin, to, bad, missed, ok_e, te, tn, tx in _floor_scores(
                layout, seen, obs_e, exits_seen, non_exits):
            scored.append({"score": score, "tpl": t, "origin": origin, "to": to, "bad": bad,
                           "missed": missed, "ok": ok_e, "te": te, "tn": tn, "tx": tx, "island": island, "main": nodes,
                           "obs": obs_e})
    scored.sort(key=lambda s: -s["score"])
    return scored


def layout_cell_note(best):
    """Where the player stands in the layout's own rows and columns (floor_match's origin)."""
    r0, c0 = best["origin"]
    t = best["tpl"]
    inside = 0 <= r0 < t["rows"] and 0 <= c0 < t["cols"]
    return (f"我在版型里的格子: 行{r0} 列{c0}(行、列都从 0 数, 行0在最上, 列0在最左; 任何节点的版型格子 = 行{r0}+往下的格数, 列{c0}+往右的格数"
            + ("" if inside else f"; 我现在不在本层地图的 {t['cols']} 列之内, 是在旁边那块不相连的区域上") + ")")


def island_note(island, main=None, floor_no=None):
    """One sentence about a block of nodes beside the map that no link joins to it ('' when there is none)."""
    if not island:
        return ""
    names = [lab for ij, lab in sorted(island.items(), key=lambda kv: (kv[0][1], kv[0][0])) if lab not in ("空节点", "未知节点")]
    cells = " ".join(f"[{_rel(*ij)}]" for ij in sorted(island, key=lambda v: (v[1], v[0])))
    cols = sorted({ij[0] for ij in island})
    head = (f"另有一块和本层地图不相连的区域({len(island)}个节点" + (": " + " ".join(names) if names else "") + f"; 位置 {cells}): "
            "不在本层版型里, 画面上没有任何连线通到它(按连线走不到), 步数和路线都不算它们")
    if floor_no in (3, 4, 5) and main and cols[-1] - cols[0] + 1 <= 3 and cols[0] > max(ij[0] for ij in main):
        # (the user's knowledge base, 06_结局与机制 §6.1 / 01_总纲与运营: 三 / 四 / 五层地图右侧的九宫格空岛)
        return (head + "; 这是「熄日余径」(结局Ⅳ线; 三 / 四 / 五层地图右侧的九宫格空岛): 没有路, 只能装载加工品飞进去"
                "(结构性原理 / 喷气背包 / 坎诺特的触须 / 力反馈方向盘 这类能去任意节点或跨格的); "
                "里面的「命运所指」是事件“大红按钮”→ 灰坑(特殊作战)→ 祭日之契, 要持有【谒日之祈】才出现; 去不去由用户定")
    return head + "; 它是什么、怎么进去不确定 — 要去的话先问用户"


def floor_best_of(e, nodes, edges, floor_no):
    """The accepted placement of what was seen ({(i, j): label}, edges) on one of this floor's layouts, or None when
    the seen part does not settle which layout it is (the same test as floor_lines).  -> the floor_match dict plus
    "sure" (not a single node / edge disagrees) and "margin" (lead over the second best)."""
    if not floor_no or not nodes:
        return None
    sc = floor_match(e, nodes, edges, floor_no)
    if not sc:
        return None
    best, second = sc[0], floor_second(sc)
    margin = best["score"] - (second["score"] if second else -99)
    if best["bad"] > 2 or margin < 6 or best["ok"] < 4:
        return None
    return dict(best, sure=best["bad"] == 0, margin=margin)


def floor_best(e, model, floor_no):
    if model is None:
        return None
    return floor_best_of(e, {n["ij"]: n["label"] for n in model["nodes"]}, model["edges"], floor_no)


def floor_ghosts(e, nodes, edges, floor_no, kinds=("未知节点",)):
    """Unnamed nodes (未知节点: put there because a strong line seemed to end on the lattice point; no name read,
    no dot) that are not on the nearest layout, when they and their links are all that disagrees with it and what
    is left fits it cleanly (eight links or more agreeing, no disagreement, clear of the next layout).  One or two
    at most.  -> [(i, j)] to take out, [] otherwise."""
    sc = floor_match(e, nodes, edges, floor_no)
    if not sc:
        return []
    best = sc[0]
    main = best.get("main", nodes)
    bn = [ij for ij in main if ij not in best["tn"]]
    if not 1 <= len(bn) <= 2 or any(nodes.get(ij) not in kinds for ij in bn) or best["ok"] < 8:
        return []
    be = [pq for pq in edges if pq[0] in main and pq[1] in main and frozenset(pq) not in best["te"]]
    if any(pq[0] not in bn and pq[1] not in bn for pq in be):
        return []
    n2 = {ij: lab for ij, lab in nodes.items() if ij not in bn}
    e2 = {pq for pq in edges if pq[0] not in bn and pq[1] not in bn}
    sc2 = floor_match(e, n2, e2, floor_no)
    if not sc2:
        return []
    b2, s2 = sc2[0], floor_second(sc2)
    if len(kinds) > 1 and b2["ok"] < 12:
        return []                                        # (empty dots are trusted more: a larger part must agree)
    if b2["tpl"]["id"] != best["tpl"]["id"] or b2["bad"] or b2["score"] - (s2["score"] if s2 else -99) < 6:
        return []
    return bn


def floor_prune(e, nodes, edges, floor_no):
    """Links that look like lines on the picture but cannot be there: when one layout fits what was seen overwhelmingly
    (every node on it, at least 10 links agreeing, far ahead of the next layout) and only one or two seen links
    are not in it, those are glow / effects between two icons read as a line (live 11-13 F2 mapscan: 不期而遇—失与得,
    "基本吻合(1处对不上)").  -> (edges without them, the dropped ones, template id) — or (edges, [], None)."""
    if not floor_no or not nodes:
        return edges, [], None
    sc = floor_match(e, nodes, edges, floor_no)
    if not sc:
        return edges, [], None
    best, second = sc[0], floor_second(sc)
    margin = best["score"] - (second["score"] if second else -99)
    main = best.get("main", nodes)                       # (links of a separate block beside the map are not judged)
    in_main = lambda p: p[0] in main and p[1] in main
    bad_nodes = [ij for ij in main if ij not in best["tn"]]
    bad_edges = [p for p in edges if in_main(p) and frozenset(p) not in best["te"]]
    if bad_nodes or not (1 <= len(bad_edges) <= 2) or margin < 20 or best["ok"] < 10:
        return edges, [], None
    return {p for p in edges if not in_main(p) or frozenset(p) in best["te"]}, bad_edges, best["tpl"]["id"]


def _node_texture(frame, x, y, zoom):
    """How much is drawn in the ring where a node's icon would be (mean |Laplacian|, radius 13-27 px): an icon gives
    18.7 (median, 318 nodes; 96% above 6), an empty node's dot with only its lines passing 2.8 (125 nodes; 82% under 6)."""
    import cv2
    import numpy as np
    r1 = int(27 * zoom) + 2
    x0, y0, x1, y1 = int(x) - r1, int(y) - r1, int(x) + r1 + 1, int(y) + r1 + 1
    if x0 < 0 or y0 < 0 or x1 > frame.shape[1] or y1 > frame.shape[0]:
        return None
    lap = np.abs(cv2.Laplacian(cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY).astype(np.float32), cv2.CV_32F))
    yy, xx = np.mgrid[y0:y1, x0:x1]
    d = np.hypot(xx - x, yy - y)
    ring = (d >= 13 * zoom) & (d <= 27 * zoom)
    return float(lap[ring].mean()) if ring.any() else None


def floor_fill(e, model, floor_no, limit_x=None, frame=None):
    """Nodes and links that are there but hard to see (user 11-13: 「node 与 node 之间的路径有时候在地图里不是那么
    明显，你也要识别出那些不明显的 node，和不明显的路径」): dim nodes far from the player, links drawn dark, links
    behind an icon's glow.  A floor's layout is one of MAA's templates; once what IS seen settles which one — every
    seen node and link agrees with it, none contradicts — the template says where the rest are.  Those inside the
    visible map area are added to the model (marked inferred), and steps / routes are worked out again over all of
    them.  Nothing is added while the layout is not settled.  -> {"edges": [...], "nodes": [...]} or None."""
    kept, dropped, _ = floor_prune(e, {n["ij"]: n["label"] for n in model["nodes"]}, model["edges"], floor_no)
    if dropped:
        model["edges"] = set(kept)
    best = floor_best(e, model, floor_no)
    if best is None or not best.get("sure"):
        return None
    model["tpl_edges"], model["tpl_id"] = best["te"], best["tpl"]["id"]   # the whole floor's links (also off screen)
    step = ROGUE_STEP * model["zoom"]
    hx, hy = model["here"]
    limit_x = MAP_RIGHT if limit_x is None else limit_x
    top, bottom, left = 105, 610, 60

    def at(ij):
        return hx + ij[0] * step, hy + ij[1] * step

    def visible(ij):
        x, y = at(ij)
        return left <= x <= limit_x and top <= y <= bottom and not _map_blocked(x, y, limit_x)

    by_ij = {n["ij"]: n for n in model["nodes"]}
    new_nodes, new_edges = [], []
    for ij in sorted(best["tn"]):
        if ij not in by_ij and visible(ij):
            x, y = at(ij)
            label = "出口?" if ij in best["tx"] else "未知节点"
            if frame is not None:
                # what stands there: the name under it if one can be read; no name and nothing drawn = an empty node
                zoom = model["zoom"]
                w, dy = int(120 * zoom), (25 if zoom == 1.0 else 35)
                try:
                    t = _cached_ocr(e, frame, (int(x - w / 2), int(y + dy - 13), w, 26)).strip()
                except Exception:
                    t = ""
                tex = _node_texture(frame, x, y, zoom)
                if 2 <= len(t) <= 7 and re.fullmatch(r"[一-鿿“”]+", t) and _is_node_name(t):
                    label = fix_node(t)
                elif label == "未知节点" and not CJK.search(t) and tex is not None and tex < 6.0:
                    label = "空节点"
            n = {"label": label, "x": int(x), "y": int(y), "ij": ij, "inferred": True,
                 "steps": None, "route": "", "path": [], "rel": _rel(*ij)}
            by_ij[ij] = n
            model["nodes"].append(n)
            model["labels"][ij] = n["label"]
            new_nodes.append(ij)
    have = {frozenset(p) for p in model["edges"]}
    for pair in best["te"]:
        a, b = sorted(pair)
        if pair not in have and a in by_ij and b in by_ij:
            model["edges"].add((a, b))
            new_edges.append((a, b))
    if not new_nodes and not new_edges and not dropped:
        return None
    adj = {}
    for a, b in model["edges"]:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    steps, prev, queue = {(0, 0): 0}, {}, [(0, 0)]
    while queue:
        u = queue.pop(0)
        for v in sorted(adj.get(u, [])):
            if v not in steps:
                steps[v], prev[v] = steps[u] + 1, u
                queue.append(v)
    arrow = {(1, 0): "→", (-1, 0): "←", (0, 1): "↓", (0, -1): "↑"}
    inf = {frozenset(p) for p in new_edges}
    for ij, n in by_ij.items():
        if ij == (0, 0):
            continue
        if ij not in steps:
            if dropped:                                   # its only way in was a link that is not there
                n["steps"], n["route"], n["path"] = None, "", []
            continue
        if not dropped and n.get("steps") is not None and n["steps"] <= steps[ij]:
            continue                                      # the seen route is as short: keep it
        path, u = [], ij
        while u in prev:
            path.append(u)
            u = prev[u]
        path.reverse()
        chain = [(0, 0)] + path
        if any((chain[k + 1][0] - chain[k][0], chain[k + 1][1] - chain[k][1]) not in arrow for k in range(len(chain) - 1)):
            continue
        n["steps"] = steps[ij]
        n["path"] = [(by_ij[q]["x"], by_ij[q]["y"]) for q in path]
        n["route"] = "".join(arrow[(chain[k + 1][0] - chain[k][0], chain[k + 1][1] - chain[k][1])] for k in range(len(chain) - 1))
        n["via_inferred"] = any(frozenset((chain[k], chain[k + 1])) in inf for k in range(len(chain) - 1))
    model["nodes"].sort(key=lambda n: (n["steps"] is None, n["steps"] or 0, n["y"], n["x"]))
    model["inferred"] = {"edges": new_edges, "nodes": new_nodes, "tpl": best["tpl"]["id"], "dropped": dropped}
    return model["inferred"]


def rogue_floor_no(words):
    """Floor number (1-6) from the floor name at the top of the run HUD, or None."""
    title = [d["t"] for d in words_in(words, (500, 5, 340, 40)) if CJK.search(d["t"])]
    return next((k for n, k in ROGUE_FLOOR_NO.items() if title and n in title[0]), None)


def floor_why(sc, n_nodes, n_edges):
    """' | 原因: …' for the "cannot tell the layout" line: what was seen, why it does not settle, the nearest layouts."""
    best, second = sc[0], floor_second(sc)
    margin = best["score"] - (second["score"] if second else -99)
    why = []
    if best["ok"] < 4:
        why.append(f"和版型吻合的连线只有{best['ok']}条(要4条)")
    if best["bad"] > 2:
        why.append(f"最接近的版型也有{best['bad']}处对不上(节点不在版型的格子上 / 连线版型里没有)")
    if margin < 6 and best["bad"] <= 2 and best["ok"] >= 4:
        why.append("有几种版型都放得上, 分不出")
    tops, seen = [], set()
    for x in sc:
        if x["tpl"]["id"] in seen:
            continue
        seen.add(x["tpl"]["id"])
        if x["score"] < best["score"] - 5 or len(tops) >= 4:
            break
        tops.append(f"{x['tpl']['id']}(吻合{x['ok']}条, 对不上{x['bad']}处, 该有没看到{x['missed']}条)")
    off = ""
    if best["bad"]:
        main = best.get("main") or {}
        bn = [ij for ij in sorted(main) if ij not in best["tn"]]
        be = sorted(tuple(sorted(p)) for p in ({frozenset(q) for q in best.get("obs", ())} - best["te"]))
        off = (f" | 和 {best['tpl']['id']} 对不上的: " + " ".join([f"节点[{_rel(*ij) or '我'}]" for ij in bn][:8]
               + [f"连线[{_rel(*a) or '我'}]—[{_rel(*b) or '我'}]" for a, b in be][:8]))
    return (f" | 原因: 看到{n_nodes}个节点{n_edges}条连线; " + "; ".join(why or ["领先第二名不够"])
            + " | 最接近的版型: " + " / ".join(tops) + off)


def floor_lines(e, model, floor_no, ap=None, words=None):
    """Whole floor from MAA's layouts: which template the seen part matches, every node of the floor (unseen ones as
    ？), and the walking route to each exit (险路尽头 / BOSS 险路恶敌) even when it is off screen.
    On 10 recorded maps over floors 1-3 the full views match their template with no conflict at all, by a wide
    margin, and frames of the same run agree; small views are only reported as "基本吻合" or not at all."""
    from collections import deque
    if not floor_no or model is None:
        return []
    nodes = {n["ij"]: n["label"] for n in model["nodes"]}
    sc = floor_match(e, nodes, model["edges"], floor_no)
    if not sc:
        return []
    best, second = sc[0], floor_second(sc)
    margin = best["score"] - (second["score"] if second else -99)
    if best["bad"] > 2 or margin < 6 or best["ok"] < 4:
        return ["整层地图: 看到的部分还对不出是哪种版型(太少或被挡住), 缩小视图或 mapscan 后再 see" + floor_why(sc, len(nodes), len(model["edges"]))]
    t = best["tpl"]
    adj = {}
    for p in best["te"]:
        a, b = tuple(p)
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    dist, prev = {(0, 0): 0}, {}
    q = deque([(0, 0)])
    while q:
        u = q.popleft()
        for v in adj.get(u, ()):
            if v not in dist:
                dist[v], prev[v] = dist[u] + 1, u
                q.append(v)

    def route(v):
        steps = []
        while v in prev:
            u = prev[v]
            steps.append({(1, 0): "→", (-1, 0): "←", (0, 1): "↓", (0, -1): "↑"}[(v[0] - u[0], v[1] - u[1])])
            v = u
        return "".join(reversed(steps))

    boss = t["exit_type"] == "battle_boss"
    exit_name = "险路恶敌(BOSS)" if boss else "险路尽头"
    step = ROGUE_STEP * model["zoom"]
    hx, hy = model["here"]
    ex = []
    for x in sorted(best["tx"], key=lambda v: dist.get(v, 99)):
        d = dist.get(x)
        sx, sy = int(hx + x[0] * step), int(hy + x[1] * step)
        on = 79 <= sx <= MAP_RIGHT and 95 <= sy <= 600 and not _map_blocked(sx, sy, MAP_RIGHT)
        ex.append(f"{exit_name}[{_rel(*x)}]" + (f"({d}步:{route(x)})" if d is not None else "(连不上?)")
                  + (f" 在画面上@{sx},{sy}" if on else " 在画面外") + (" ⚠行动力不够" if ap and ap.isdigit() and d and d > int(ap) else ""))
    unseen = best["tn"] - set(nodes)
    sure = best["bad"] == 0
    isl = best.get("island") or {}
    isl_note = island_note(isl, best.get("main"), floor_no)
    out = [f"整层地图(MAA楼层版型 {t['id']}, {'吻合' if sure else '基本吻合'}: 看到的{best['ok']}条连线"
           + ("全部对上" if sure else f"对上, {best['bad']}处对不上") + f"): 本层{t['rows']}行×{t['cols']}列 {len(best['tn'])}个节点, "
           + f"画面外还有{len(unseen)}个(？=没看到, 类型要走近或 mapscan 才知道) | 出口: " + " | ".join(ex)
           + " | " + layout_cell_note(best)
           + (f" | 版型起点: 行{t['start'][0]} 列{t['start'][1]}" if sure and t.get("start") else "")
           + (" | " + isl_note if isl_note else "")]
    # nearest exit off screen: the farthest on-screen node along its route is where `move` can take you now
    near = min(best["tx"], key=lambda v: dist.get(v, 99))
    if dist.get(near):
        path, v = [], near
        while v in prev:
            path.append(v)
            v = prev[v]
        seen_xy = {n["ij"]: (n["x"], n["y"]) for n in model["nodes"]}
        hop = next((p for p in path if p in seen_xy), None)          # path runs exit -> player: first seen = farthest
        if hop and hop != near:
            out.append(f"去最近的{exit_name}({dist[near]}步): 先 move {seen_xy[hop][0]},{seen_xy[hop][1]} (路线上画面内最远的点[{_rel(*hop)}], "
                       f"{dist[hop]}步), 到了再 see 继续")
        elif hop == near:
            out.append(f"去最近的{exit_name}({dist[near]}步): move {seen_xy[near][0]},{seen_xy[near][1]}")
    labels = dict(model["labels"])
    peek = []
    names = _rogue_names()[1]
    for ij in unseen:
        labels[ij] = ("BOSS?" if boss else "出口?") if ij in best["tx"] else "？"
        # a node hidden under the top bar still shows its name just under the bar (label sits ~22 px * zoom lower)
        sx, sy = hx + ij[0] * step, hy + ij[1] * step
        ly = sy + 22.5 * model["zoom"]
        if words and sy < 95 and 50 <= ly <= 125 and 60 <= sx <= MAP_RIGHT:
            w = next((d for d in words if abs(_cx(d) - sx) < 0.35 * step and abs(_cy(d) - ly) < 18
                      and CJK.search(d["t"]) and fix_node(d["t"]) in names), None)
            if w is not None:
                labels[ij] = fix_node(w["t"])
                peek.append(f"{labels[ij]}[{_rel(*ij)}]@{int(_cx(w))},{int(_cy(w))}")
    if peek:
        out.append("顶栏下面露出名字的节点(节点本身被顶栏挡住, 点名字也能选中; 先往下拖地图更稳): " + " ".join(peek))
    out.extend("  " + r for r in rogue_grid(labels, best["te"]))
    return out


def graph_lines(nodes, edges, tpl=None):
    """The map as a graph, in two lines: every empty node (no content, but a step on the way) with where it is, how
    far, and which neighbours it is linked to; and every link as a pair of relative positions.  nodes: {(i, j): node
    dict with label / x / y / steps / route (x, y, steps may be missing)}.  tpl: the settled layout's links
    (frozensets of relative cells): links that run to a node off screen / under a panel are named too."""
    arrow = {(1, 0): "→", (-1, 0): "←", (0, 1): "↓", (0, -1): "↑"}
    adj = {}
    for a, b in edges:
        adj.setdefault(tuple(a), set()).add(tuple(b))
        adj.setdefault(tuple(b), set()).add(tuple(a))
    out = []
    empty = sorted((ij for ij, n in nodes.items() if n["label"] == "空节点"), key=lambda ij: (ij[1], ij[0]))
    if empty:
        def one(ij):
            n = nodes[ij]
            dirs = "".join(a for d, a in arrow.items() if (ij[0] + d[0], ij[1] + d[1]) in adj.get(ij, ()))
            off = "".join(a for d, a in arrow.items() if tpl and (ij[0] + d[0], ij[1] + d[1]) not in nodes
                          and frozenset((ij, (ij[0] + d[0], ij[1] + d[1]))) in tpl)
            at = f"@{n['x']},{n['y']}" if n.get("x") is not None else ""
            st = f"{n['steps']}步:{n['route']}" if n.get("steps") else (
                ("无路线(要经过画面外 / 被挡住的节点)" if off else "无路线") if n.get("steps") is None else "")
            links = (dirs or "") + (f"{'+' if dirs else ''}{off}(通到画面外 / 被面板挡住的节点)" if off else "")
            return f"○{at}[{_rel(*ij)}]({st + '; ' if st else ''}连着{links or '?(没看到连线)'})"
        out.append(f"空节点(没有内容, 路过不触发事件; {len(empty)}个; 连着 = 和哪几个方向的相邻节点有连线): " + " ".join(one(ij) for ij in empty))
    es = sorted({tuple(sorted((tuple(a), tuple(b)))) for a, b in edges}, key=lambda p: (p[0][1], p[0][0], p[1][1], p[1][0]))
    if es:
        out.append(f"全部连线({len(es)}条, 每条 = 两端的相对位置): " + " ".join(f"[{_rel(*a)}]—[{_rel(*b)}]" for a, b in es))
    if tpl:
        away = sorted((tuple(sorted(p)) for p in tpl if sum(1 for x in p if x in nodes) == 1), key=lambda p: (p[0][1], p[0][0], p[1][1], p[1][0]))
        if away:
            out.append(f"通到画面外 / 被面板挡住的节点的连线({len(away)}条, 按整层版型): " + " ".join(f"[{_rel(*a)}]—[{_rel(*b)}]" for a, b in away))
    return out


def rogue_map_lines(model, panel=False):
    """Text for a map model: lattice picture + node list with relative position, steps and route."""
    out = [f"当前位置@{model['here'][0]},{model['here'][1]} | 地图网格: ★=我 ○=空节点 ·=此格无节点, ─ │ = 两格连通(走一格耗1行动力); "
           f"行/列标 = 相对我的格数(→右 ←左 ↑上 ↓下), 相邻两格相距{int(round(ROGUE_STEP * model['zoom']))}px"]
    out.extend(rogue_grid(model["labels"], model["edges"]))
    inf = model.get("inferred")
    if inf:
        # what the picture does not show clearly, taken from the floor's layout (only when the layout is settled)
        seg = []
        if inf["edges"]:
            seg.append(f"连线{len(inf['edges'])}条: " + " ".join(f"[{_rel(*a)}]—[{_rel(*b)}]" for a, b in inf["edges"][:14])
                       + (" …" if len(inf["edges"]) > 14 else ""))
        if inf["nodes"]:
            seg.append(f"节点{len(inf['nodes'])}个: " + " ".join(f"[{_rel(*ij)}]" for ij in inf["nodes"][:14]))
        if seg:
            out.append(f"画面上不明显、按整层版型({inf['tpl']})补上的(上面的网格和步数已经算进去): " + " | ".join(seg))
        if inf.get("dropped"):
            out.append(f"画面上像有连线、但整层版型({inf['tpl']})里没有、已去掉的(图标之间的光晕 / 特效): "
                       + " ".join(f"[{_rel(*a)}]—[{_rel(*b)}]" for a, b in inf["dropped"]))
    fmt = lambda n: f"{n['label']}@{n['x']},{n['y']}[{n['rel']}]({n['steps']}步:{n['route']})"
    reach = [n for n in model["nodes"] if n["steps"] and n["label"] != "空节点"]
    out.append("节点(名字@点击坐标[相对位置](步数:路线)): " + " ".join(fmt(n) for n in reach))
    out.extend(graph_lines({n["ij"]: n for n in model["nodes"]}, model["edges"], model.get("tpl_edges")))
    far = [n for n in model["nodes"] if n["steps"] is None and n["label"] != "空节点"]
    if far:
        out.append("连线没看清(可能被遮住, 地图本身一定连通): " + " ".join(f"{n['label']}@{n['x']},{n['y']}[{n['rel']}]" for n in far))
    marked = [n for n in model["nodes"] if n.get("badge")]
    if marked:                                           # small white disc at a node's top right
        kinds = sorted({n["badge"] for n in marked})
        out.append("节点徽记(节点右上的白色小圆标): " + " ".join(
            f"{'○' if n['label'] == '空节点' else n['label']}[{n['rel']}]" + (f"({n['steps']}步)" if n.get("steps") else "")
            + "=" + BADGE_SHORT.get(n["badge"], "其他") for n in marked)
            + " | " + " ".join(f"{BADGE_SHORT.get(k, '其他')}: {BADGE_NAMES.get(k, BADGE_NAMES['other'])}" for k in kinds))
    if panel:
        out.append("右侧面板遮住了一部分地图: 点地图空白处关掉面板再 see, 或用 `mapscan` 看整层")
    elif model.get("hidden"):
        out.append("右边/右上角行动力框下面还有节点没看到: 整层地图里标 ？ 的就是, `mapscan` 能看全")
    unknown = sum(1 for n in model["nodes"] if n["label"] == "未知节点")
    if model["zoom"] > 1.3 and (unknown >= 2 or len(model["nodes"]) <= 2):
        # the zoomed-in view mostly shows up during the floor-entry animation, while node icons are still fading in
        out.append("⚠ 放大视图且有节点没显示完: 多半是进层动画, 等 1-2 秒再 see (或 tap 55,573 缩小)")
    elif model["zoom"] > 1.3:
        out.append("这是放大视图(新层默认), 只看得到附近几格: tap 55,573 缩小后再 see 看更多; mapscan 会自动先缩小")
    out.append("走法: `move 节点名` 或 `move x,y` 自动按路线逐格走; 看每个节点详情 `scout`; 整层(含屏幕外) `mapscan`")
    return out


SHOP_SKIP = ("价格", "售卖", "购买", "批量出售", "刷新", "离开", "当前持有", "目前持有", "当前余额", "开始培育", "售罄")


def _trade_amount(question, verb, white):
    """Ignore digits in a title and a detached question mark read as '2?'."""
    prefix, _, tail = question.partition(verb)
    price = re.sub(r"\D", "", prefix)
    if white and price and white != price:
        suffix = re.sub(r"\D", "", tail)
        if suffix and white == price + suffix:
            return price
    return white or price


def _trade_teal_amount(e, frame, question, verb, x, y, w, h):
    """Check the small coloured price separately from the title and the triangular currency sign.

    None requests the general text reader. A clear conflicting price leaves the
    amount unknown so the pilot cannot confirm a transaction.
    """
    if (getattr(e, "_ui_digits", False) is not True or getattr(frame, "shape", ()) != (720,1280,3)
            or not (0 <= x < x+w <= 1280 and 0 <= y < y+h <= 720 and 26 <= h <= 47 and w >= 120)):
        return None
    import cv2
    import numpy as np
    prefix = question.partition(verb)[0]
    pattern = r"是否消耗(0|[1-9][0-9]{0,2})" if verb == "购买" else r"是否以(0|[1-9][0-9]{0,2})的价格"
    match = re.fullmatch(pattern, prefix)
    if not match:
        return None
    b, g, r = cv2.split(frame[y:y+h, x:x+w].astype(np.int16))
    ink = ((g >= 90) & (b >= 76) & (g-r >= 44) & (b-r >= 37)).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
    marks = sorted((int(l), int(t), int(a), int(d), i) for i,(l,t,a,d,n) in enumerate(stats[1:],1) if n>=10)
    if not 2 <= len(marks) <= 4:
        return None
    left, top, iw, ih, _ = marks[0]
    if not (abs(left - (90 if verb == "购买" else 69)) <= 6 and 23 <= iw <= 29
            and 22 <= ih <= 27 and 0 < top < h-ih):
        return None
    end = left + iw
    for l, t, a, d, idx in marks[1:]:
        if (not 6 <= a <= 13 or not 14 <= d <= 18 or not 0 <= l-end <= 8 or l+a >= w
                or not 5 <= t-top <= 10 or t+d >= h or stats[idx,4] < 2*d):
            return None
        end = l + a
    if len(marks)-1 != len(match[1]):
        return ""
    digits = _glyph_mask(labels, len(stats), [m[-1] for m in marks[1:]])
    l, t, a, d = cv2.boundingRect(digits)
    canvas = np.full((d+12, a+16, 3), 255, np.uint8)
    canvas[6:6+d, 8:8+a][digits[t:t+d, l:l+a] != 0] = 0
    local = _cached_ocr(e, canvas, (0,0,a+16,d+12)).strip()
    if re.fullmatch(r"[0-9]{1,3}", local):
        return local if local == match[1] else ""
    return None


def _glyph_mask(labels, count, glyphs):
    """Connected components have contiguous IDs from 0 through count - 1."""
    import numpy as np
    selected = np.zeros(count, dtype=np.uint8)
    selected[glyphs] = 1
    return selected[labels]


def _white_digits(e, frame, x, y, w, h, lo=150):
    """Digits drawn in white inside a box; coloured icons next to them (the teal 源石锭 triangle) are erased first."""
    import cv2
    import numpy as np
    x, y = max(0, int(x)), max(0, int(y))
    crop = frame[y:y + h, x:x + w]
    if crop.size == 0:
        return ""
    low, high = _channel_bounds(crop)
    white = (low >= lo) & (high.astype(np.int16) - low <= 45)
    canvas = np.full((h + 24, w + 24, 3), 255, np.uint8)
    canvas[12:12 + crop.shape[0], 12:12 + crop.shape[1]][white] = 0
    return re.sub(r"\D", "", _cached_ocr(e, canvas, (0, 0, w + 24, h + 24)).replace("O", "0").replace("o", "0"))


_ITEM_USAGE = None


def item_usage():
    """{item name: effect} for 黑流树海 items (data/rogue_item_usage.json, from roguelike_topic_table)."""
    global _ITEM_USAGE
    if _ITEM_USAGE is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_item_usage.json"), encoding="utf-8") as f:
                _ITEM_USAGE = json.load(f)
        except (OSError, ValueError):
            _ITEM_USAGE = {}
    return _ITEM_USAGE


def _item_close(words):
    return next((d for d in words if d["t"].strip() in ("X", "x", "×", "✕", "╳", "✖")
                 and 625 <= _cx(d) <= 668 and 532 <= _cy(d) <= 566), None)


def _detail_card(words):
    """A card may still have legible event options behind it. Never report
    the card as another acquisition or provide a guessed close button."""
    name = next((d for d in sorted(words, key=lambda d: d["y"]) if 540 <= d["x"] <= 760 and 245 <= _cy(d) <= 300
                 and d["h"] >= 20 and CJK.search(d["t"]) and len(d["t"]) <= 12), None)
    if name is None:
        return None
    body = [d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"])) if 540 <= d["x"] <= 900
            and name["y"] + 25 <= d["y"] <= name["y"] + 150 and CJK.search(d["t"])]
    if not body:
        return None
    btn = _item_close(words)
    return (f"物品说明卡: {fix_item(name['t']) or name['t']} — {body[0]}"
            + (f" ({''.join(body[1:])[:80]})" if body[1:] else "")
            + (f" | 关闭: ✕@{_c(btn)}" if btn else " | 未读到关闭按钮"))


def item_popup(words, loose=False):
    """An item-detail card lying over the page (a collectible just received: live 11-13, “鸡尾酒针” over the shop; a
    part's card over the squad page): its ✕ sits at ~645,548 under the card, the name at the top of the card.
    -> (name, effect, (x, y) of the ✕) or None."""
    x_btn = _item_close(words)
    if x_btn is None:
        if not loose:
            return None
        # the ✕ was not read (something lies on it): a card all the same when the line under a known item's name is
        # that item's effect as the game data has it
        known = _rogue_names()[0]
        squeeze = lambda t: re.sub(r"[^0-9A-Za-z\u4e00-\u9fff+%]", "", t)
        for nm in sorted(words, key=lambda d: d["y"]):
            if not (440 <= _cx(nm) <= 840 and 235 <= _cy(nm) <= 300 and CJK.search(nm["t"]) and fix_item(nm["t"]) in known):
                continue
            eff = squeeze(item_effect(fix_item(nm["t"])))
            line = next((d for d in words if 25 <= _cy(d) - _cy(nm) <= 70 and d["x"] >= nm["x"] - 40 and len(squeeze(d["t"])) >= 6
                         and squeeze(d["t"])[:12] in eff), None)
            if eff and line is not None:
                return fix_item(nm["t"]), item_effect(fix_item(nm["t"])), None
        return None
    known = _rogue_names()[0]
    nm = next((d for d in sorted(words, key=lambda d: d["y"]) if 440 <= _cx(d) <= 840 and 235 <= _cy(d) <= 300 and CJK.search(d["t"])
               and fix_item(d["t"]) in known), None)
    if nm is None:
        return None
    name = fix_item(nm["t"])
    eff = item_effect(name) or "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"], d["x"]))
                                       if 440 <= _cx(d) <= 900 and 300 <= _cy(d) <= 360 and CJK.search(d["t"]))
    return name, eff, (int(_cx(x_btn)), int(_cy(x_btn)))


def _sale_badge(frame, left, y):
    """Verify the turquoise plus and triangular ingot immediately before the first white digit."""
    import cv2
    import numpy as np
    if left < 64:
        return False
    b, g, r = cv2.split(frame[y:y+45, left-64:left].astype(np.int16))
    ink = ((g > 140) & (b > 115) & (g-r > 85) & (b-r > 60)).astype(np.uint8)
    stats = cv2.connectedComponentsWithStats(ink)[2][1:]
    plus = [(x, t) for x, t, w, h, a in stats if 12 <= w <= 18 and 12 <= h <= 18 and 65 <= a <= 160]
    coins = [(x, t) for x, t, w, h, a in stats if 29 <= w <= 36 and 26 <= h <= 33
             and 160 <= a <= 510 and 5 <= 64-x-w <= 12 and 6 <= t <= 14]
    return len(plus) == len(coins) == 1 and 5 <= coins[0][0] - plus[0][0] <= 11 and abs(coins[0][1]-plus[0][1]) <= 3


def _shop_quote(e, frame, words, anchor, *, refresh=False, sell=False):
    """Read the digits above 刷新 or below 价格. Unaffordable offers have dim grey digits and a grey ingot."""
    import cv2
    import numpy as np
    if frame is None:
        return ""
    cx, cy = int(_cx(anchor)), int(_cy(anchor))
    # The grid scrolls. Both the crop and the check against full-screen OCR follow the label.
    if refresh:
        x, y, w, h = cx - 35, cy - 46, 63, 28
        hmin, hmax, wmin, wmax = 10, 18, 4, 14
    else:
        x, y, w, h = cx - 78, cy + 6, 105, 45
        hmin, hmax, wmin, wmax = 24, 35, 9, 29 if sell else 27
    if x < 0 or y < 0 or y+h > frame.shape[0] or x+w > frame.shape[1]:
        return ""
    crop = frame[y:y+h, x:x+w]
    low, high = _channel_bounds(crop)
    mask = ((low >= 86) & (high - low <= 62)).astype(np.uint8)
    _, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    # The triangle is wider than a digit, the minus sign shorter. Keep the actual glyph count:
    # if OCR drops the leading 1 of 16, a one-digit reading is not a valid price.
    glyphs = []
    for i, (left, top, gw, gh, area) in enumerate(stats[1:], 1):
        if not (wmin <= gw <= wmax and hmin <= gh <= hmax and area >= gh * 2):
            continue
        if left == 0 or top == 0 or left + gw == w or top + gh == h:
            return ""
        glyphs.append(i)
    if not 1 <= len(glyphs) <= 3:
        return ""
    digits = _glyph_mask(labels, len(stats), glyphs)
    gx, gy, gw, gh = cv2.boundingRect(digits)
    if not 0 <= x + gx + gw - cx <= 23 or abs(gy + gh/2 - h/2) > 5:
        return ""
    # A partly obscured leading digit may be too short to qualify as a glyph.
    for left, top, bw, bh, area in stats[1:]:
        if 0 <= gx - left - bw <= 10 and bw <= wmax and bh >= hmin//2 and area >= bh * 2:
            return ""
    px, py = round(gh * .45), round(gh * .25)
    canvas = np.full((gh + 2*py, gw + 2*px, 3), 255, np.uint8)
    canvas[py:py+gh, px:px+gw][digits[gy:gy+gh, gx:gx+gw] != 0] = 0
    local = _cached_ocr(e, canvas, (0, 0, canvas.shape[1], canvas.shape[0])).strip()
    if len(local) != len(glyphs) or not re.fullmatch(r"0|[1-9][0-9]{0,2}", local):
        return ""
    for d in words:
        if cx - (50 if sell else 34) <= _cx(d) <= x + gx + gw + 5 and y + gy <= _cy(d) <= y + gy + gh:
            tokens = re.findall(r"[0-9]+", d["t"])
            if tokens and tokens != [local]:
                # The detector sometimes reads +△7 as +47 or 47. The number
                # itself must be independently visible and match the local OCR.
                if (sell and not refresh and d.get("s", 1) < .8 and d["t"] in ("+4"+local, "4"+local)
                        and _cx(d) < x+gx+gw//4 and _sale_badge(frame, x+gx, y)):
                    continue
                return ""
    return local


def rogue_shop(e, frame, words):
    """Shop inside a run (诡意行商 / 秘境行商·机械师的园圃): every card with its price, tabs, refresh, leave."""
    has = lambda t: next((d for d in words if t in d["t"]), None)
    sell = has("批量出售") is not None
    labels = [d for d in words if d["t"] == "价格"]
    sold = [d for d in words if "售罄" in d["t"]]
    ingot = first(words, (1136, 12, 130, 46), r"^\d+$")
    npc = next((d["t"] for d in words if d["x"] < 330 and 425 <= d["y"] <= 470 and CJK.search(d["t"]) and len(d["t"]) <= 8), None)
    if npc is None:                                      # the name plate a few px higher (古怪商人 坎诺特@107,432)
        npc = next((d["t"] for d in words if d["x"] < 330 and 405 <= d["y"] <= 470 and CJK.search(d["t"]) and len(d["t"]) <= 8
                    and re.search(r"商人|坎诺特|机械师", d["t"])), None)
    goods, extra, below, kind = [], [], [], None
    scrolled = False
    for d in sorted(words, key=lambda d: (d["y"] // 30, d["x"])):
        cy = d["y"] + d["h"] // 2
        if d["x"] < 400 or not 150 <= cy <= 640 or d["h"] < 16 or not CJK.search(d["t"]) or len(d["t"]) > 10 \
                or any(k in d["t"] for k in SHOP_SKIP):
            continue
        x0 = d["x"] - 12                                    # card left edge (titles are left-aligned)
        if not (170 <= cy <= 215 or 385 <= cy <= 425 or cy > 570):
            # card titles sit on two fixed rows (+ a peeking third) — unless the grid is scrolled: then a title is
            # a word with its card's 价格 label / 售罄 stamp below it at the usual offset; anything else is card art
            if not (any(120 <= l["x"] + l["w"] / 2 - x0 <= 210 and 95 <= l["y"] + l["h"] / 2 - cy <= 155 for l in labels)
                    or any(x0 - 10 <= s["x"] + s["w"] / 2 <= x0 + 216 and 30 <= s["y"] + s["h"] / 2 - cy <= 130 for s in sold)):
                continue
            scrolled = True
        tap = f"{x0 + 100},{min(cy + 60, 620)}"
        if "投资系统" in d["t"]:
            kind = "诡意行商"
            bal = first(words, (x0, cy + 100, 206, 80), r"^\d+$")
            extra.append(f"{d['t']} 余额{bal or '?'}@{tap}")
            continue
        if "园圃" in d["t"]:
            kind = "秘境行商·" + d["t"]
            continue
        if any(x0 - 10 <= s["x"] + s["w"] / 2 <= x0 + 216 and 30 <= s["y"] + s["h"] / 2 - cy <= 130 for s in sold):
            goods.append((d["t"], None, "售罄", tap))      # the stamp sits over the art; the price may still be printed
            continue
        lab = next((l for l in labels if 120 <= l["x"] + l["w"] / 2 - x0 <= 210 and 95 <= l["y"] + l["h"] / 2 - cy <= 155), None)
        if lab is None:
            if cy > 570:
                below.append(d["t"])
            else:
                goods.append((d["t"], None, "价格被遮住", tap))
            continue
        price = _shop_quote(e, frame, words, lab, sell=sell)
        goods.append((d["t"], int(price) if price else None, None, tap))
    gone = next((d["t"] for d in words if d["x"] < 420 and "离开了" in d["t"]), None)      # 「坎诺特离开了」
    if gone and npc is None:
        npc = gone
    if kind is None:
        # the title is not always read; the keeper tells the two shops apart: 坎诺特 keeps the 诡意行商 (collectibles for
        # ingots), 机械师 the 秘境行商 (parts, seeds, a 售卖 tab) — live 11-13 run 24: "商店=行商(机械师)"
        who = (npc or "").replace(" ", "")
        kind = "诡意行商" if "坎诺特" in who else ("秘境行商" if "机械师" in who or has("开始培育") else "行商")
    parts = [f"商店={kind}" + (f"({npc})" if npc else "") + (" 售卖页(卖出自己的东西)" if sell else " 购买页") + (f" | 持有源石锭{ingot}" if ingot else "")]
    if gone:
        parts.append(f"⚠店主不在(画面上写着“{gone}”): 价格以每张卡上的数字为准(这一页上多半都是 0)")
    unit = "卖出+" if sell else ""
    goods = [(fix_item(n), p, note, tap) for n, p, note, tap in goods]
    below = [fix_item(n) for n in below]
    items = [f"{n} {note or (unit + str(p) + '锭' if p is not None else '价格未读到')}@{tap}" for n, p, note, tap in goods]
    parts.append(("可卖: " if sell else "商品: ") + (" | ".join(items) if items else
                                                 "没有" + ("可卖的东西(或还在动画中, 再 see 一次)" if sell else "读到商品(可能在动画中, 再 see 一次)")))
    out = [" | ".join(parts)]
    line2 = []
    if not sell and ingot and goods:
        ok = [n for n, p, note, _ in goods if p is not None and p <= int(ingot)]
        line2.append("买得起: " + (" ".join(ok) if ok else "无"))
    if below:
        line2.append("下一行还有: " + " ".join(below) + " (上滑看价格: swipe 800,520 800,300)")
    if scrolled:
        line2.append("⚠商品列表滚动过(标题不在平常的两行上): 上面/下面可能还有没露出名字的商品, 下滑回顶 swipe 800,300 800,520 再 see")
    if extra:
        line2.append("投资: " + " ".join(extra))
    held = has("当前持有") or has("目前持有")
    grow = has("开始培育")
    if grow:
        n = first(words, (grow["x"] - 60, grow["y"] - 110, 200, 100), r"^\d+$") if held else None
        line2.append(f"种子培育: 开始培育@{_c(grow)}" + (f"(持有种子{n})" if n else ""))
    ctl = []
    rf = next((d for d in words if d["t"] == "刷新"), None)
    if rf:
        cost = _shop_quote(e, frame, words, rf, refresh=True)
        ctl.append(f"刷新{'(花费' + cost + '锭)' if cost else ''}@{_c(rf)}")
    for t, name in (("批量出售", "批量出售"), ("售卖", "售卖页签"), ("购买", "购买页签"), ("离开", "离开")):
        d = next((d for d in words if d["t"].endswith(t) and len(d["t"]) <= len(t) + 1 and d["x"] > 700), None)
        if d:
            ctl.append(f"{name}@{_c(d)}")
    if not any(c.startswith("离开@") for c in ctl):
        # the button is always at the lower right; on the first frame after entering it is still fading in and its
        # word is not read (vodscan BV1onWD6PE9e 000189000 / 004854000: the pilot stopped with 「无离开按钮」)
        ctl.append("离开@1225,562(字没读到: 进店头一帧按钮还在淡入 / 被挡住, 这是它的固定位置)")
    poke = next((d for d in words if "碰碰商品" in d["t"] or "试探" in d["t"]), None)
    if poke:                                             # 诡意行商's extra button bottom-left
        ctl.append(f"{poke['t']}@{_c(poke)}")
    line2.append("按钮: " + " ".join(ctl))
    out.append(" | ".join(line2))
    use = item_usage()                                   # the grid shows no effects: add them from the game table
    effects = [f"{n}: {use[n][:70]}" for n in dict.fromkeys([g[0] for g in goods] + below) if n in use]
    if effects:
        out.append("商品效果(游戏数据): " + " | ".join(effects))
    out.append("买: `tap 商品坐标; wait 确认购买 3; tap 确认购买`(售罄的点了没反应); 卖: 先 tap 售卖页签, 点物品后 tap 确认出售; 走: tap 离开 → tap @肉鸽离开确认"
               "; 刷新: tap 刷新 → 弹出确认(想刷新点 确定, 不想刷新点 取消)")
    return out


def rogue_batch_sell(e, frame, words, ok):
    """批量出售 (机械师的园圃 → 售卖 → 批量出售): the left grid lists what can be sold (tap = pick / unpick, a picked
    card gets a blue frame), the right column lists the picked ones with their price, the total stands on the
    确认出售 button.  Cards are the shop's cards: title top left, 价格 + number bottom right."""
    labels = [d for d in words if d["t"] == "价格"]
    items = []
    for d in sorted(words, key=lambda d: (d["y"] // 30, d["x"])):
        cy = d["y"] + d["h"] // 2
        if d["x"] > 780 or not 90 <= cy <= 640 or d["h"] < 16 or not CJK.search(d["t"]) or len(d["t"]) > 10 or d["t"] in ("价格", "重置"):
            continue
        x0 = d["x"] - 12
        lab = next((l for l in labels if 120 <= l["x"] + l["w"] / 2 - x0 <= 210 and 95 <= l["y"] + l["h"] / 2 - cy <= 155), None)
        if lab is None:
            continue
        lx, ly = lab["x"] + lab["w"] // 2, lab["y"] + lab["h"] // 2
        price = _white_digits(e, frame, lx - 62, ly + 9, 88, 40) if ly + 30 < 640 else ""
        picked = False
        try:                                             # a picked card has a light-blue frame: look along its top edge
            band = frame[max(0, cy - 20):cy - 8, max(0, x0 + 15):x0 + 150].astype("int16")
            blue = (band[..., 0] > 150) & (band[..., 0] - band[..., 2] > 50)
            picked = bool(blue.mean(axis=1).max() >= 0.5)
        except Exception:
            pass
        items.append(f"{fix_item(d['t'])} " + (f"+{int(price)}锭" if price else "价格没露出来(在底栏后面, 上滑看)")
                     + ("(已选)" if picked else "") + f"@{x0 + 100},{min(cy + 60, 620)}")
    chosen = []
    known = _rogue_names()[0]
    for d in sorted((d for d in words if d["x"] > 900 and 90 <= _cy(d) <= 560 and CJK.search(d["t"]) and 2 <= len(d["t"]) <= 10
                     and d["t"] not in ("取消", "确认出售", "重置") and fix_item(d["t"]) in known), key=lambda d: d["y"]):
        # the price pill sits under the item's icon, left of the text column and 60-85 px below the name
        v = first(words, (d["x"] - 135, int(_cy(d)) + 50, 125, 50), r"^\d{1,3}$") \
            or _white_digits(e, frame, d["x"] - 75, int(_cy(d)) + 60, 60, 34)
        chosen.append(fix_item(d["t"]) + (f"+{int(v)}" if v else ""))
    total = first(words, (ok["x"] - 130, ok["y"] - 8, 120, ok["h"] + 16), r"^\+?\d{1,4}$")         or _white_digits(e, frame, ok["x"] - 105, ok["y"] - 6, 95, ok["h"] + 12)       # ("+4" behind the teal icon)
    own = re.match(r"\+?\s*(\d{1,4})\s*确认出售$", ok["t"])
    if own:
        total = own.group(1)                             # (the total read together with the button: 「131 确认出售」)
    cancel = next((d for d in words if d["t"] == "取消" and d["y"] > 570), None)
    reset = next((d for d in words if d["t"] == "重置" and d["y"] > 570), None)
    return ["批量出售页(秘境行商·机械师的园圃): 左边点一下选中、再点一下取消 | 可卖: " + (" | ".join(items) if items else "没读到(再 see 一次)")
            + " | 已选" + (f"{len(chosen)}件: " + " ".join(chosen) if chosen else "0件")
            + (f" → 合计+{total.lstrip('+')}锭" if total else "")
            + f" | 确认出售@{_c(ok)}" + (f" | 取消@{_c(cancel)}(不卖, 回售卖页)" if cancel else "")
            + (f" | 重置@{_c(reset)}(清空已选)" if reset else "") + " | 左边列表能上下滑: swipe 400,500 400,250"]


def rogue_move_modes(e, frame, words):
    """The 选择移动方式 panel (walking / 加工品 vehicles) that slides over the right side of the map."""
    # the list runs from under the warning (y~180) down to the bottom bar (y~670); a scrolled list shows a card there
    names = sorted((d for d in words if d["x"] > 1100 and 180 <= _cy(d) <= 668 and CJK.search(d["t"]) and d["t"] != "装载中"
                    and not ROGUE_NOT_NODE.search(d["t"]) and d["t"] not in ("编队", "干员")), key=lambda d: d["y"])
    loaded = next((d for d in words if d["t"] == "装载中"), None)
    items = []
    for n in names:
        ny = n["y"] + n["h"] // 2
        left = sorted((d for d in words if 880 <= d["x"] < 1100 and -125 <= d["y"] + d["h"] / 2 - ny <= 5
                       and not re.search(r"行动力耗尽|强制触发|追猎|直接耗尽|险路尽头", d["t"])), key=lambda d: d["y"])
        uses = next((re.search(r"剩余(\d+)次", d["t"]) for d in left if "剩余" in d["t"]), None)
        desc = "".join(d["t"] for d in left if "剩余" not in d["t"])
        cur = loaded is not None and 0 <= ny - (loaded["y"] + loaded["h"] / 2) <= 40
        items.append(f"{fix_item(n['t'])}{'(装载中)' if cur else ''}{' 剩余' + uses[1] + '次' if uses else ''}: {desc} → tap 1060,{ny - 35}")
    burn = next((d for d in words if "直接耗尽" in d["t"]), None)
    warn = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"], d["x"])) if 880 <= d["x"] < 1150 and d["y"] < 200
                   and re.search(r"行动力耗尽|未击败|强制触发|追猎", d["t"]))
    return ["选择移动方式面板: " + " | ".join(items) + (f" | 直接耗尽行动力@{_c(burn)}(会触发追猎, 慎点)" if burn else "")
            + (f" | 面板提示: {warn}" if warn else "")
            + " | 列表能上下滑: 只列出了画面里的几项, 加工品多时 swipe 1060,550 1060,300 (或反向) 后再 see"
            + " | ⚠面板已经开着: 不要再点 1235,162 (打开面板的那个图标的位置现在是“直接耗尽”按钮); 换移动方式点上面某一行的 tap 点, 不换就点左边地图空白处关掉"
            + ("" if items else " | (这次没读出列表里的行: 再 see 一次)")]


AP_BOX = (1100, 100, 92, 78)                            # the big serif action-point number under 行动力


def ap_glyphs(frame):
    """The white digit glyphs of the action-point number, left to right, each as a tight uint8 mask (255 = ink), or
    [] when the box holds no clean digit (a panel / toast over it).  Ink = bright and unsaturated; a glyph is a
    connected blob 26-60 px tall — the footprint icon on the right and the 行动力 label above are outside the box."""
    import cv2
    import numpy as np
    x, y, w, h = AP_BOX
    crop = frame[y:y + h, x:x + w]
    if crop.shape[:2] != (h, w):
        return []
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    ink = ((hsv[..., 2] >= 195) & (hsv[..., 1] <= 70)).astype(np.uint8)
    n, lab, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    out = []
    for i in range(1, n):
        bx, by, bw, bh, a = (int(v) for v in st[i])
        if 26 <= bh <= 62 and 5 <= bw <= 44 and a >= 60 and bx > 1 and bx + bw < w - 1:
            out.append((bx, ((lab[by:by + bh, bx:bx + bw] == i) * 255).astype(np.uint8)))
    out.sort(key=lambda g: g[0])
    if not out or len(out) > 2:
        return []
    return [g for _, g in out]


_AP_TPL = None


def ap_read(frame):
    """The action-point number from the SHAPE of its digits (templates data/tpl_ap, cut from 124 recorded maps and
    checked by eye): -> (text, sure, [(digit, score, runner-up score)]) or None when no clean digit is in the box.
    OCR reads this serif 7 as 1 again and again (live 11-12 23:41: three reads of four said 行动力1 on a 7, the pilot
    planned with 1 and stopped; one recorded frame had the same error)."""
    global _AP_TPL
    import cv2
    import numpy as np
    if _AP_TPL is None:
        _AP_TPL = []
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tpl_ap")
        try:
            for f in sorted(os.listdir(d)):
                m = re.match(r"ap_(\d)_", f)
                img = cv2.imdecode(np.fromfile(os.path.join(d, f), np.uint8), cv2.IMREAD_GRAYSCALE) if m else None
                if img is not None and img.shape == (36, 24):
                    _AP_TPL.append((m.group(1), (img > 127).astype(np.float32)))
        except OSError:
            pass
    gl = ap_glyphs(frame)
    if not gl or not _AP_TPL:
        return None
    out = []
    for g in gl:
        h, w = g.shape
        k = min(24.0 / w, 36.0 / h)
        r = cv2.resize(g, (max(1, int(round(w * k))), max(1, int(round(h * k)))), interpolation=cv2.INTER_AREA)
        cv = np.zeros((36, 24), np.float32)
        y0, x0 = (36 - r.shape[0]) // 2, (24 - r.shape[1]) // 2
        cv[y0:y0 + r.shape[0], x0:x0 + r.shape[1]] = (r > 127)
        best = {}
        for dgt, t in _AP_TPL:
            inter = float((cv * t).sum())
            sc = inter / max(1.0, float(cv.sum() + t.sum() - inter))      # overlap of the two shapes (IoU)
            if sc > best.get(dgt, 0.0):
                best[dgt] = sc
        order = sorted(best.items(), key=lambda kv: -kv[1])
        out.append((order[0][0], round(order[0][1], 2), round(order[1][1], 2) if len(order) > 1 else 0.0))
    text = "".join(o[0] for o in out)
    sure = all(o[1] >= 0.62 and o[1] - o[2] >= 0.08 for o in out) and not (len(text) == 2 and text[0] not in "12")
    return text, sure, out


def rogue_move_panel_open(words):
    """Is the 选择移动方式 panel showing?  Its header (also half read: 选择移动亡), or its 直接耗尽 button, or the
    徒步跋涉 row's name on the right — any one of them."""
    for d in words:
        t = d["t"]
        if "已切换" in t:
            continue
        if d["x"] > 850 and d["y"] < 95 and ("选择移动" in t or ("移动方式" in t and "切换" not in t)):
            return d
        if "直接耗尽" in t and d["x"] > 1080 and d["y"] < 190:
            return d
        if "徒步跋涉" in t and d["x"] > 1100 and 200 <= d["y"] <= 660 and "模式" not in t:
            return d
    return None


def rogue_on_map_screen(words):
    """Is the roguelike map showing?  The 行动力 HUD is the usual anchor, but toasts in the top-right corner
    (零件已丢弃 / 当前装载的加工品已损毁 …) cover it, so a node panel's 前往 button or several node labels also count."""
    if any("行动力" in d["t"] for d in words_in(words, (1080, 70, 160, 50))):
        return True
    if any("前往" in d["t"] and d["x"] > 1000 and 520 <= _cy(d) <= 590 for d in words):
        return True
    names = _rogue_names()[1]
    labels = sum(1 for d in words if 79 <= d["x"] and 150 <= d["y"] <= 620 and len(d["t"]) <= 7 and fix_node(d["t"]) in names)
    return labels >= 3 and not any(k in d["t"] for d in words for k in ("价格", "确认招募", "零件箱容量", "选择移动方式"))


def _clipped_event_effect(event, title, effects):
    """The inventory bar can cut the bottom of a single outcome's last line.
    Replace only a unique static non-numeric effect under exact game-data titles.
    The unmodified OCR is still available in the text section of the dump.
    """
    if len(effects) != 1 or not effects[0] or re.search(r"\d|[+-]|消耗|失去|支付|扣除", effects[0]):
        return effects
    rows = rogue_event_db().get(event, {}).get("choices", [])
    options = {row["desc"] for row in rows if row["title"] == title}
    if len(options) != 1:
        return effects
    text = next(iter(options))
    if (text == "使用留存的招募券" and re.search(r"用留|留存|招募券", effects[0])
            and title == "尝试发出求援信号"):
        return [text]
    return effects


def _event_effect_words(words, option, rows):
    """A single pronoun at the end of a long story line can land inside the
    selected option. Require both a geometric continuation of that line and
    an exact, unpriced NEXT caption in game data. Never trim a cost or digit.
    """
    if len(rows) != 2 or rows[1]["t"] not in ("我", "你", "他", "它", "她"):
        return rows
    main, end = rows
    if not (515 <= _cy(end) <= 610 and 700 <= _cx(end) <= 860
            and _cy(end) - _cy(main) >= 45):
        return rows
    story = [w for w in words if w["x"] < 400 and len(w["t"]) >= 14
             and CJK.search(w["t"]) and abs(_cy(w)-_cy(end)) <= 5
             and -4 <= end["x"]-w["x"]-w["w"] <= 32]
    names = event_title_words(words)
    if len(story) == len(names) == 1:
        candidates = [row for row in rogue_event_db().get(names[0]["t"], {}).get("choices", [])
                      if row.get("title") == option["t"]]
        if (len(candidates) == 1 and candidates[0].get("type") == "NEXT"
                and candidates[0].get("desc") == main["t"] and not candidates[0].get("locked")):
            return [main]
    return rows


def rogue_event_options(e, frame, words):
    """Encounter (不期而遇) options on the right: each title is dark text on a white banner, its effect lines sit
    under it in light text.  The chosen option's banner stretches left and a "确定这么做？" + ✓ shows at the right.
    Returns ([{"title": word, "effects": [str], "chosen": bool}], confirm_xy or None), or None if no banner."""
    gray = e.gray(frame)
    titles = []
    for d in words:
        if d["x"] + d["w"] < 700 or not 58 <= _cy(d) <= 620 or not CJK.search(d["t"]) or "确定这么做" in d["t"] or d["h"] < 16:
            continue
        x0, y0 = max(0, d["x"]), max(0, d["y"])
        patch = gray[y0:y0 + d["h"], x0:x0 + d["w"]]
        if patch.size and (patch > 170).mean() > 0.45:      # white banner behind dark text
            titles.append(d)
    if not titles:
        return None
    titles.sort(key=lambda d: d["y"])
    sure = next((d for d in words if "确定这么做" in d["t"]), None)
    opts = []
    for i, t in enumerate(titles):
        y_end = titles[i + 1]["y"] if i + 1 < len(titles) else 640
        lines = [w for w in sorted(words, key=lambda w: (w["y"] // 10, w["x"]))
               if w is not t and w not in titles and w["x"] >= 640 and t["y"] + t["h"] <= _cy(w) < y_end   # not the story text on the left
               and CJK.search(w["t"]) and "确定这么做" not in w["t"] and not (sure and abs(_cy(w) - _cy(sure)) < 15 and w["x"] > 1100)]
        if sure and t["y"] <= _cy(sure) < y_end:
            lines = _event_effect_words(words, t, lines)
        eff = [w["t"] for w in lines]
        if _cy(t) >= 555 and y_end == 640:
            names = event_title_words(words)
            if len(names) == 1:
                eff = _clipped_event_effect(names[0]["t"], t["t"], eff)
        chosen = sure is not None and t["y"] <= _cy(sure) < y_end
        opts.append({"title": t, "effects": eff, "chosen": chosen})
    confirm = (sure["x"] + sure["w"] // 2, sure["y"] + sure["h"] // 2 + 51) if sure else None   # the ✓ under the question
    return opts, confirm


def _no_toasts(words):
    """The words without the notices at the top right (加工品已损毁 / 已切换移动方式 …): they lie over the first option."""
    return [d for d in words if not (d["y"] < 170 and d["x"] > 850 and re.search(TOAST_RE, d["t"]))]


def event_cut_hint(words, ol, ev_name=None):
    """The option list of an event is taller than its window when there are four options, and it can open scrolled
    (live 11-11 1029 and 11-12 09:54, 险路尽头: titles at y 72 / 237 / 402 / 567 — the first one right under the top
    bar, or pushed out of the window with only the end of its effect text left).  -> a line saying what is cut and
    which way to drag, or None."""
    if not ol:
        return None
    first, last = ol[0]["title"], ol[-1]["title"]
    titles = [o["title"] for o in ol]
    orphan = [d for d in sorted(words, key=lambda d: (d["y"], d["x"])) if d["x"] >= 780 and 58 <= _cy(d) < first["y"] - 4
              and d not in titles and CJK.search(d["t"]) and len(d["t"]) >= 4 and "确定这么做" not in d["t"]]
    parts = []
    if orphan:
        frag = "".join(d["t"] for d in orphan)
        who = None
        try:
            clean = lambda t: re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", t or "")
            shown = {re.sub(r"[ ·]", "", o["title"]["t"]) for o in ol}
            fr = clean(frag)
            for c in (rogue_event_db().get(ev_name) or {}).get("choices", []):
                desc = clean(c.get("desc"))
                if c["title"] and c["title"] not in shown and desc and len(fr) >= 5 and (fr[-8:] in desc or fr[:8] in desc):
                    who = c["title"]
                    break
        except Exception:
            who = None
        parts.append("上面还有一个被卷上去的选项" + (f"「{who}」" if who else "") + f"(标题在画面外, 只露出说明的后半截: “…{frag[-26:]}”)"
                     + " → 把列表往下拖回来: drag 1040,220 1040,560 再 see"
                     + (f"; 或直接 `choose {who}`(它会自己上下找)" if who else ""))
    elif _cy(first) < 100:
        parts.append(f"选项1「{first['t']}」贴着列表上沿(y={int(_cy(first))}, 紧挨顶栏): 手动点之前先把列表往下拖一点: drag 1040,220 1040,560 再 see;"
                     " `choose` 会自己先拖")
    if last["y"] + last["h"] > 596 and not ol[-1]["effects"]:
        parts.append(f"最下面的选项「{last['t']}」说明没露出来, 下面可能还有: swipe 1040,540 1040,240 再 see")
    return ("选项列表没有完全显示: " + " | ".join(parts)) if parts else None


TOAST_RE = r"零件已丢弃|已损毁|已切换|已卸下|徒步跋涉模式|归队|获得了|已到期|已离队|未击败|强制触发|追猎|触发了|已解锁|已激活|失效|提取成功|投资成功|已留存"


def rogue_popups(e, frame, words):
    """Full-screen roguelike popups that blur the HUD (so the page is often classified `unknown`)."""
    has = lambda t: next((d for d in words if t in d["t"]), None)
    trap = has("无路可逃")
    if trap and (has("耗尽") or has("追上") or has("直面恐惧")):   # out of 行动力 before reaching 险路尽头
        why = "".join(d["t"] for d in sorted(words, key=lambda d: d["y"]) if d is not trap and CJK.search(d["t"]) and len(d["t"]) >= 6)
        return [f"无路可逃(行动力耗尽, 被追猎): {why} | 只能进这场特殊战斗: 无路可逃@{_c(trap)} → 编队/开始行动 → 交给用户打"]
    keep = has("留存这张招募券")
    if keep:                                              # 收下 a recruit ticket you don't use now -> keep it for 险路尽头
        kind = next((d["t"] for d in words if d["t"].endswith("招募券") and d is not keep), "?")
        what = next((d["t"] for d in words if d["t"].startswith("招募一个")), "")
        cnt = "".join(d["t"] for d in sorted(words, key=lambda d: d["x"]) if 455 <= _cy(d) <= 500 and d["x"] > 640)
        m = re.search(r"(\d*)\s*/\s*(\d+)", cnt)
        lab = next((d for d in words if d["t"] == "已留存"), None)
        slash = next((d for d in words if d["t"].startswith("/") and lab and abs(_cy(d) - _cy(lab)) < 12), None)
        if m and not m.group(1) and lab and slash:        # the big stylised count digit is often missed: read it alone
            raw = re.sub(r"\D", "", _cached_ocr(e, frame, (lab["x"] + lab["w"], lab["y"] - 8, max(20, slash["x"] - lab["x"] - lab["w"] + 4),
                                                          lab["h"] + 16)).translate(_DIGIT_LOOKALIKE))
            if raw:
                m = re.search(r"(\d*)\s*/\s*(\d+)", raw[:1] + "/" + m.group(2))
        btn = lambda t: next((f"{t}@{_c(d)}" for d in words if d["t"] == t), "")
        return [f"留存招募券弹窗: {kind}" + (f"({what})" if what else "")
                + (f" | 已留存{m.group(1) or '?'}/{m.group(2)}" if m else "")
                + " | 留存后可在【险路尽头】节点(干员特别招募)使用 | " + " ".join(x for x in (btn("确认留存"), btn("取消")) if x)]
    return []


def _teal_text(frame, d):
    """Is this word written in the teal of the 收藏品 list's item names?  (A map label that happens to be an item
    name — 未知的诡秘 read as 未知仪器, rogue8/0211 — is white.)  Unknown (no frame) counts as yes."""
    try:
        import numpy as np
        crop = frame[max(0, d["y"]):d["y"] + d["h"], max(0, d["x"]):d["x"] + d["w"]].astype(np.int16)
        if crop.size == 0:
            return True
        b, g, r = crop[..., 0], crop[..., 1], crop[..., 2]
        lit = crop.max(axis=2) >= 150
        if int(lit.sum()) < 12:
            return False
        return float((g - r)[lit].mean()) >= 35
    except Exception:
        return True


_RELIC_FLAGS = None


def relic_flag_lines(names):
    """Lines about the collectibles in `names` from the game data (data/rogue_relic_flags.json, built from the
    Maa-Agent session's blackflow.db rl_relics): which are one-shot (is_consumable_or_one_shot: their gain was
    taken when they were obtained — user 11-12: 「那些只在获得时获得一次性收益的藏品可以用来交换」) and which are
    ending items.  [] when none / no data."""
    global _RELIC_FLAGS
    if _RELIC_FLAGS is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_relic_flags.json"), encoding="utf-8") as fh:
                raw = json.load(fh)
        except Exception:
            raw = {}
        key = lambda t: re.sub(r"[^0-9A-Za-z一-鿿α-ω]", "", t or "")
        _RELIC_FLAGS = {"key": key, "one": {key(n) for n in raw.get("one_shot", [])}, "end": {key(n) for n in raw.get("ending", [])}}
    key = _RELIC_FLAGS["key"]
    one = [n for n in names if key(n) in _RELIC_FLAGS["one"]]
    end = [n for n in names if key(n) in _RELIC_FLAGS["end"]]
    out = []
    if one:
        out.append("一次性藏品(游戏数据 is_consumable_or_one_shot=1; 一次性: 已生效): " + " | ".join(one))
    if end:
        out.append("结局道具(游戏数据 is_ending_item=1): " + " | ".join(end))
    return out


def rogue_collectibles(e, frame, words, fold):
    """The 收藏品 list (tap 收藏品 in the bottom bar): 3 columns of teal names, each with its effect text under it.
    It lies over the map, so node labels peek through; names are snapped to the item table and the description is
    rebuilt line by line from words that start at the name's left edge (or continue a line directly)."""
    known = _rogue_names()[0]
    # At ten relics the list shifts up two rows (centres y=55 and 181).
    # Only accept actual teal titles there, never map/HUD text without pixels.
    names = [d for d in words if (200 <= _cy(d) <= 610 or (frame is not None and 20 <= _cy(d) < 200
             and 125 <= d["x"] < 1150 and d["t"] in known)) and d["h"] >= 14 and CJK.search(d["t"]) and fix_item(d["t"]) in known
             and _teal_text(frame, d)]
    names.sort(key=lambda d: (round(_cy(d) / 60), d["x"]))
    taken = {id(d) for d in names}
    items = []
    for n in names:
        nx0, ny = n["x"], _cy(n)
        below = [_cy(m) for m in names if m is not n and abs(m["x"] - nx0) < 120 and _cy(m) > ny + 20]
        y_end = min(below, default=ny + 130) - 10
        pool = sorted((d for d in words if id(d) not in taken and ny + 10 <= _cy(d) <= y_end and not _is_node_name(d["t"])),
                      key=lambda d: (d["y"], d["x"]))
        lines = [[d] for d in pool if abs(d["x"] - nx0) <= 25]       # a line starts at the name's left edge
        for d in sorted((d for d in pool if abs(d["x"] - nx0) > 25), key=lambda d: d["x"]):
            host = next((ln for ln in lines if any(abs(_cy(d) - _cy(w)) < 8 and 0 <= d["x"] - (w["x"] + w["w"]) <= 20 for w in ln)), None)
            if host is not None:                          # OCR split the line: the piece right after it
                host.append(d)
        desc = "".join(w["t"] for line in lines for w in sorted(line, key=lambda w: w["x"]))
        items.append(f"{fix_item(n['t'])}" + (f": {desc}" if desc else "") + f"@{_c(n)}")
    _learn_icons(e, frame, [(fix_item(n["t"]), "relic", n["x"] - 58, _cy(n) + 24) for n in names])   # icon left of the name
    return ["收藏品列表(" + str(len(items)) + "个在画面上): " + (" | ".join(items) if items else "?")
            + f" | 多于9个时上下滑: swipe 640,520 640,260 再 see | 关闭: 收起@{_c(fold)}"] + relic_flag_lines([fix_item(n["t"]) for n in names])


def rogue_invest(e, frame, words):
    """前瞻性投资系统 inside a run (古怪商人坎诺特): the menu (投资入口 / 余额提取 / 算了) or its confirm dialog.
    The balance carries over between runs; each 提取 takes 1 源石锭 and costs a little more balance than the last."""
    btn = lambda t: next((f"{t}@{_c(d)}" for d in words if d["t"] == t), "")
    lab = next((d for d in words if d["t"] == "当前余额"), None)
    nums = sorted((d for d in words if lab and re.fullmatch(r"\d{1,4}", d["t"]) and -10 <= _cy(d) - _cy(lab) <= 55
                   and d["x"] > lab["x"]), key=lambda d: d["x"])
    ask = next((d for d in words if d["t"].startswith("是否") and 380 <= _cy(d) <= 470), None)
    done = next((d["t"] for d in words if re.search(r"(提取|投资)成功", d["t"])), "")
    npc = next((d["t"] for d in words if d["x"] < 300 and 425 <= _cy(d) <= 460 and CJK.search(d["t"])), "")
    oks = [d for d in words if d["t"].startswith("确认") and 440 <= _cy(d) <= 540]
    if ask or oks:                                       # ---- confirm dialog (余额提取 / 投资)
        what = "余额提取" if has_t(words, "余额提取") or any("提取" in d["t"] for d in oks) else "投资"
        bal = f"余额 {nums[0]['t']} → {nums[1]['t']}" if len(nums) >= 2 else (f"余额 {nums[0]['t']}" if nums else "")
        line = f"前瞻性投资系统·{what}确认: " + (ask["t"] if ask else "") + (f" ({bal})" if bal else "")
        line += " | " + " ".join([f"{d['t']}@{_c(d)}" for d in oks] + [x for x in (btn("算了"),) if x])
        if what == "余额提取":
            line += " | 每次提取1个源石锭, 每次花的余额比上次多(余额跨局保留, 越取越贵)"
        return [line + (f" | 刚才: {done}" if done else "")]
    menu = []
    for key, note in (("投资入口", "把本局源石锭存进去"), ("余额提取", "从余额换源石锭")):
        d = next((d for d in words if d["t"] == key), None)
        if d:
            menu.append(f"{key}@{_c(d)}({note})")
    view = next((d for d in words if "查看投资奖赏" in d["t"]), None)
    return [f"前瞻性投资系统{'(' + npc + ')' if npc else ''}: 当前余额{nums[0]['t'] if nums else '?'}(跨局继承) | " + " | ".join(menu)
            + (f" | 离开: {btn('算了')}" if btn("算了") else "") + (f" | 查看投资奖赏@{_c(view)}" if view else "")
            + (f" | 刚才: {done}" if done else "")]


def has_t(words, t):
    return any(t in d["t"] for d in words)


_WEATHER = None


def rogue_weather_data():
    """实托邦 (理想域) kinds x stages and the 4 方针, from the topic table (data/rogue_weather.json)."""
    global _WEATHER
    if _WEATHER is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_weather.json"), encoding="utf-8") as fh:
                _WEATHER = json.load(fh)
        except Exception:
            _WEATHER = {"main": {}, "sub": {}, "stage": {}}
    return _WEATHER


def _weather_name(t):
    """The 实托邦 kind an OCR string names (quotes / a 方针 prefix around it, one character off allowed)."""
    t = re.sub(r"[“”\"'‘’「」 ]", "", t or "")
    names = list(rogue_weather_data()["main"])
    hit = next((n for n in names if n in t), None)
    if hit:
        return hit
    for n in names:                                       # one wrong character
        for i in range(max(0, len(t) - len(n) + 1)):
            if sum(a != b for a, b in zip(t[i:i + len(n)], n)) <= 1 and len(t[i:i + len(n)]) == len(n) >= 3:
                return n
    return None


UTOPIA_BOX = (532, 10, 52, 52)      # the round icon in front of the floor name (x, y, w, h at 1280x720)
_UTOPIA_TPL = None
_UTOPIA_DIR = os.path.join(os.path.expanduser("~"), ".arkfast", "cache", "utopia_icons")


def _utopia_templates():
    """{kind: grey 52x52 icon}: data/tpl_utopia (built from recordings: 弥散虚雾 / 储藏室 / 去温栏) plus the ones this
    machine learned (~/.arkfast/cache/utopia_icons: saved the first time a kind's name was read while its icon showed)."""
    global _UTOPIA_TPL
    if _UTOPIA_TPL is None:
        import cv2
        import numpy as np
        out = {}
        for d in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tpl_utopia"), _UTOPIA_DIR):
            if os.path.isdir(d):
                for f in os.listdir(d):
                    if f.endswith(".png"):
                        img = cv2.imdecode(np.fromfile(os.path.join(d, f), np.uint8), cv2.IMREAD_GRAYSCALE)
                        if img is not None and img.shape == (UTOPIA_BOX[3], UTOPIA_BOX[2]):
                            out.setdefault(f[:-4], img)
        _UTOPIA_TPL = out
    return _UTOPIA_TPL


def utopia_icon(frame):
    """Which 实托邦 the icon in front of the floor name is (user 11-13: 「要能识别所有的实托邦，顶上旁边有标识」)
    -> (kind, score) | ("?", best score) when an icon is there but none of the known ones | None (no frame)."""
    import cv2
    x, y, w, h = UTOPIA_BOX
    if frame is None or frame.shape[0] < y + h or frame.shape[1] < x + w:
        return None
    crop = cv2.cvtColor(frame[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
    sc = sorted(((float(cv2.matchTemplate(crop, t[4:-4, 4:-4], cv2.TM_CCOEFF_NORMED).max()), k) for k, t in _utopia_templates().items()), reverse=True)
    if sc and sc[0][0] >= 0.8 and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 0.08):
        return sc[0][1], sc[0][0]
    return "?", (sc[0][0] if sc else 0.0)


def utopia_icon_learn(e, frame, name):
    """The kind is known from text and its icon is on screen: keep the icon, so the next floor with this kind is
    recognised at first sight.  Live frames only; a kind that already has a template is left alone."""
    global _UTOPIA_TPL
    if not name or getattr(e, "frozen", None) is not None or os.environ.get("ARKFAST_OFFLINE") or name in _utopia_templates():
        return False
    try:
        import cv2
        x, y, w, h = UTOPIA_BOX
        crop = cv2.cvtColor(frame[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
        if float(crop.std()) < 12:                        # nothing drawn there
            return False
        os.makedirs(_UTOPIA_DIR, exist_ok=True)
        cv2.imencode(".png", crop)[1].tofile(os.path.join(_UTOPIA_DIR, name + ".png"))
        _UTOPIA_TPL = None
        return True
    except Exception:
        return False


UTOPIA_ICON_XY = (558, 36)          # tap here: the detail box of the floor's 实托邦 opens
UTOPIA_LOG = os.path.join(os.path.expanduser("~"), ".arkfast", "utopia_log.jsonl")
UTOPIA_MD = os.path.expanduser("~/.arkfast/实托邦记录.md")


_CAVE_FLOOR = "未萌生的摇篮"
_CAVE_DISCO = "迪斯科狂热"


def utopia_box(words, floor=None):
    """The detail box that opens when the 实托邦 icon in front of the floor name is tapped (user 11-13: 「每次这个改变，
    要点开看一下效果，记录下这个效果」):   改良“易碎同盟”  [中期] / 受实托邦影响的节点，将产生效果： / <effect> /
    改良：途经受实托邦影响的节点时源石锭-2 / <flavour> / 破坏区域内理想源节点后，将消除此实托邦的影响.
    -> {"name", "policy", "stage", "effect", "policy_text"} or None."""
    head = next((d for d in words if "将产生效果" in d["t"]), None)
    if head is None:
        return None
    # The cave panel has no stage, policy or removable source. Require
    # the floor, its distinct scope line and a matching title + effect.
    titles = {n for d in words_in(words, (500, 5, 340, 40))
              for n in (*ROGUE_FLOORS, "盲目者所见") if n in d["t"]}
    if floor:
        titles.add(floor)
    cave = titles == {_CAVE_FLOOR}
    whole = (cave and re.search(r"区域内所有节点均受[乌实]托邦影响", re.sub(r"\s", "", head["t"]))
             and not any("理想源" in d["t"] for d in words if abs(_cx(d) - _cx(head)) < 230))
    data = rogue_weather_data()
    pols = list(data["sub"])
    top = [d for d in words if _cy(d) < _cy(head) - 8 and _cy(d) > _cy(head) - 130]
    name = policy = stage = None
    for d in sorted(top, key=lambda d: -d["y"]):
        n = _weather_name(d["t"])
        if n and name is None:
            name = n
            policy = next((p_ for p_ in pols if p_ in d["t"]), None)
        if stage is None:
            stage = next((st for st in data["stage"] if st in d["t"]), None)
    if policy is None:
        policy = next((p_ for d in top for p_ in pols if d["t"].strip().startswith(p_)), None)
    below = sorted((d for d in words if _cy(d) > _cy(head) + 8 and abs(d["x"] - head["x"]) < 60 and CJK.search(d["t"])), key=lambda d: (d["y"], d["x"]))
    pol_line = next((d for d in below if re.match(r"\s*(%s)\s*[:：]" % "|".join(pols), d["t"])), None)
    end = next((d for d in below if "消除此实托邦" in d["t"] or "理想源节点" in d["t"]), None)
    y1 = _cy(pol_line) if pol_line is not None else (_cy(end) - 60 if end is not None else _cy(head) + 120)
    effect = "".join(d["t"] for d in below if _cy(d) < y1 - 6)
    if whole:
        # In the original panel the following line is flavour text. OCR
        # may merge it into the last word of the effect.
        named = any(re.sub(r'[“”「」"\s]', "", d["t"]) == _CAVE_DISCO
                    for d in top if 20 <= _cy(head) - _cy(d) <= 95 and abs(_cx(d) - _cx(head)) < 160)
        text = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"], d["x"]))
                       if 8 < _cy(d) - _cy(head) < 95 and abs(_cx(d) - _cx(head)) < 200)
        skill = re.match(r"我方干员技力需求降低[，,]技能结束后向周围随机移动", re.sub(r"\s", "", text))
        if named and skill and not (policy or pol_line or stage or name):
            return dict(name=_CAVE_DISCO, effect=skill[0], policy=None, policy_text="", stage=None, scope="黑潭全图")
    if cave:
        effect = effect.partition("肢体将死去的语言")[0]
    pol_text = ""
    if pol_line is not None:
        policy = policy or next(p_ for p_ in pols if p_ in pol_line["t"])
        pol_text = re.sub(r"^\s*\S{2}\s*[:：]\s*", "", pol_line["t"])
        nxt = next((d for d in below if 6 < _cy(d) - _cy(pol_line) < 34 and "消除" not in d["t"] and d is not pol_line and len(d["t"]) <= 12), None)
        if nxt is not None and not pol_text.endswith(tuple("0123456789")):
            pol_text += nxt["t"]
    if not name and not effect:
        return None
    box = {"name": name, "policy": policy, "stage": stage, "effect": effect, "policy_text": pol_text}
    if whole:
        box["scope"] = "黑潭全图"
    return box


def utopia_record(e, floor, box):
    """Append what the detail box said to the log (~/.arkfast/utopia_log.jsonl and 实托邦记录.md), once per
    floor / kind / stage / policy in two hours.  Live frames only.  -> True when a line was written."""
    import time
    if getattr(e, "frozen", None) is not None or os.environ.get("ARKFAST_OFFLINE") or not box.get("name"):
        return False
    key = (floor, box["name"], box.get("stage"), box.get("policy"))
    seen = getattr(e, "utopia_logged", None)
    if seen is None:
        seen = e.utopia_logged = {}
    if time.time() - seen.get(key, 0) < 7200:
        return False
    seen[key] = time.time()
    row = dict(box, floor=floor, t=time.strftime("%Y-%m-%d %H:%M:%S"),
               data_effect=(rogue_weather_data()["main"].get(box["name"], {}).get(rogue_weather_data()["stage"].get(box.get("stage") or "", ""), "")))
    try:
        with open(UTOPIA_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        new = not os.path.exists(UTOPIA_MD)
        with open(UTOPIA_MD, "a", encoding="utf-8") as fh:
            if new:
                fh.write("# 实托邦记录（每次点开标题旁的图标读到的效果）\n\n| 时间 | 层 | 方针 | 实托邦 | 阶段 | 画面上写的效果 | 方针效果 |\n|---|---|---|---|---|---|---|\n")
            fh.write(f"| {row['t']} | {floor or '?'} | {box.get('policy') or '?'} | {box['name']} | {box.get('stage') or '?'} | {box.get('effect') or ''} | {box.get('policy_text') or ''} |\n")
        return True
    except OSError:
        return False


def utopia_box_lines(e, frame, words, floor):
    """`see` with the detail box open: one line, and the kind / stage / policy are remembered, the icon learnt, the
    effect logged."""
    box = utopia_box(words, floor)
    if box is None:
        return []
    if floor == _CAVE_FLOOR:
        _weather_mem(e).pop(floor, None)
    if box.get("name"):
        remember_weather(e, floor, name=box["name"], stage=box.get("stage"), policy=box.get("policy"), src="实托邦详情框")
        if floor == _CAVE_FLOOR:
            _weather_mem(e)[floor].update(scope=box.get("scope"), effect=box.get("effect"))
        elif not box.get("scope"):
            try:
                utopia_icon_learn(e, frame, box["name"])
            except Exception:
                pass
    logged = utopia_record(e, floor, box)
    data = rogue_weather_data()
    scope = (" | 区域内所有节点均受乌托邦影响" if box.get("scope") == "黑潭全图" else
             "" if floor == _CAVE_FLOOR else " | 破坏范围内的理想源节点后消除")
    return ["实托邦详情框(点标题旁的图标打开的): " + (box.get("policy") or "") + (f"“{box['name']}”" if box.get("name") else "“?(名字没认出)”")
            + (box.get("stage") or "") + (f" | 效果(画面上写的): {box['effect']}" if box.get("effect") else "")
            + (f" | 方针 {box['policy']}: {box.get('policy_text') or data['sub'].get(box['policy'], '')}" if box.get("policy") else "")
            + scope + (" | 已记进 实托邦记录.md" if logged else "")
            + " | 关闭: 点地图空白处"]


def _weather_mem(e):
    key = "rogue_weather" if getattr(e, "frozen", None) is None else "rogue_weather_offline"
    mem = getattr(e, key, None)
    if mem is None:
        mem = {}
        setattr(e, key, mem)
    return mem


def remember_weather(e, floor, name=None, stage=None, policy=None, src=""):
    """What is known about this floor's 实托邦 (from the floor intro card / a node panel inside its range)."""
    import time
    if not floor:
        return
    mem = _weather_mem(e)
    old = mem.get(floor) if time.time() - (mem.get(floor) or {}).get("t", 0) < 3600 else None
    cur = dict(old or {})
    for k, v in (("name", name), ("stage", stage), ("policy", policy)):
        if v:
            cur[k] = v
    cur["t"], cur["src"] = time.time(), src or cur.get("src", "")
    mem[floor] = cur


def weather_text(info, short=False):
    """'“储藏室”中期: 零件售出价值-30%… | 方针 激进: …' from a remembered / parsed 实托邦."""
    if not info or not info.get("name"):
        return None
    data = rogue_weather_data()
    name, stage, pol = info["name"], info.get("stage"), info.get("policy")
    lv = data["stage"].get(stage or "")
    eff = data["main"].get(name, {}).get(lv) if lv else None
    if eff is None and data["main"].get(name):            # stage unknown: show every stage
        eff = " / ".join(f"{k}:{data['main'][name].get(v, '?')}" for k, v in data["stage"].items())
    out = f"“{name}”{stage or ''}" + (f": {eff}" if eff and not short else "")
    if pol:
        out += f" | 方针 {pol}" + (f": {data['sub'].get(pol, '')}" if not short else "")
    return out


_EVENTS = None


def rogue_event_db():
    """Every 黑流树海 event by title: its possible options (title, effect, kind) — data/rogue_events.json, built from
    the topic table (40 events, 204 options)."""
    global _EVENTS
    if _EVENTS is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_events.json"), encoding="utf-8") as fh:
                _EVENTS = json.load(fh)
        except Exception:
            _EVENTS = {}
    return _EVENTS


def _close(a, b):
    """Similarity 0..1 of two short strings (shared characters in order)."""
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio() if a and b else 0.0


def event_lookup(title, shown):
    """(canonical event title or None, [lines]) for an event page: the options on screen matched to the game data
    (full effect text even when the screen cuts it, what kind of option it is) and the options the event has but
    the screen does not show (locked behind a condition, further down, or a later step of the same event)."""
    db = rogue_event_db()
    t = re.sub(r"[“”\"' ]", "", title or "")
    name = t if t in db else max(db, key=lambda k: _close(k, t), default=None)
    if name is None or (name != t and _close(name, t) < 0.6):
        return None, []
    kinds = {"NEXT": "", "LEAVE": "离开", "TRADE": "", "TRADE_PROB": "有概率", "TRADE_PROB_SHOW": "有概率", "NEXT_PROB": "有概率",
             "SACRIFICE": "要交出东西", "SCRAP_PAY_SHOW": "消耗零件", "TELEPORT": "传送", "EXPEDITION": "派干员", "BATTLE": "战斗"}
    left = list(db[name]["choices"])
    lines = []
    for i, st in enumerate(shown):
        st2 = re.sub(r"[ ·]", "", st or "")
        best = max(left, key=lambda c: _close(c["title"], st2), default=None)
        if best is None or _close(best["title"], st2) < 0.6:
            pre = {c["title"] for c in left if len(st2) >= 2 and c["title"].startswith(st2) and len(c["title"]) > len(st2)}
            if len(pre) != 1:                             # (a title cut short: the only option that starts with it)
                continue
            best = next(c for c in left if c["title"] in pre)
            lines.append(f"选项{i + 1}={best['title']}(画面上的标题被挡住, 只读到“{st2}”)"
                         + (": " + " / ".join(dict.fromkeys(c["desc"] for c in left if c["title"] == best["title"] and c["desc"])) or ""))
            left = [c for c in left if c["title"] != best["title"]]
            continue
        same = [c for c in left if c["title"] == best["title"]]
        effs = []
        for c in same:                                    # one title can stand for several outcomes
            if c["desc"] and c["desc"] not in effs:
                effs.append(c["desc"])
        tag = kinds.get(best["type"], "")
        lines.append(f"选项{i + 1}={best['title']}" + (f"[{tag}]" if tag else "") + (": " + " / ".join(effs[:3]) if effs else ""))
        left = [c for c in left if c["title"] != best["title"]]
    rest = []
    for c in left:
        if c["title"] and c["title"] not in rest and c["title"] != "离开":
            rest.append(c["title"])
    out = []
    if lines:
        out.append("事件库(游戏数据里的完整效果): " + " | ".join(lines))
    if rest:
        out.append("这个事件在数据里还有的选项(要条件 / 在后面的步骤 / 要下滑): " + " ".join(rest[:14])
                   + " | (也可能被卷到列表上面: 画面上没有的选项用 `choose 选项文字`, 它会上下两个方向找)")
    return name, out


def _teal_digits(e, frame, x, y, w, h):
    """Digits drawn in the bright teal of the parts-box value (R low, G high): everything else is erased first."""
    import numpy as np
    x, y = max(0, int(x)), max(0, int(y))
    crop = frame[y:y + h, x:x + w].astype(np.int16)
    if crop.size == 0:
        return ""
    b, g, r = crop[..., 0], crop[..., 1], crop[..., 2]
    teal = (g >= 170) & (b >= 120) & (g - r >= 90)
    if int(teal.sum()) < 25:
        return ""
    canvas = np.full((crop.shape[0] + 24, crop.shape[1] + 24, 3), 255, np.uint8)
    canvas[12:12 + crop.shape[0], 12:12 + crop.shape[1]][teal] = 0
    raw = re.sub(r"\D", "", _cached_ocr(e, canvas, (0, 0, canvas.shape[1], canvas.shape[0])).translate(_DIGIT_LOOKALIKE))
    return raw if 1 <= len(raw) <= 3 else ""


def _relic_counter(e, frame, cx, cy, text):
    """Count the glyphs over 收藏品 before trusting a partial full-screen read."""
    if getattr(frame, "shape", ()) != (720,1280,3) or not (145 <= cx <= 211 and 684 <= cy <= 710):
        return text
    import cv2
    import numpy as np
    tile = frame[cy-43:cy-12, cx-40:cx+40]
    lo, hi = _channel_bounds(tile)
    white = (lo >= 159) & (hi - lo <= 45)
    components = cv2.connectedComponentsWithStats(white.astype(np.uint8))[2][1:]
    digits = sorted((int(x), int(y), int(w), int(h)) for x,y,w,h,area in components if area >= 15)
    if (not 1 <= len(digits) <= 3
            or any(not (0 < x < x+w < 80 and 0 < y < y+h < 31 and 5 <= w <= 18 and 16 <= h <= 21)
                   for x,y,w,h in digits)
            or any(abs(a[1]-b[1]) > 2 or not 10 <= b[0]-a[0] <= 20 for a,b in zip(digits,digits[1:]))):
        return text
    count = len(digits)
    if len(text) == count:
        return text
    # The full reader sometimes loses the trailing 7 in 47. Require two
    # independent crops of this frame. No prior inventory or guessed suffix.
    raw = _cached_ocr(e, frame, (cx-30, cy-42, 60, 30)).strip()
    isolated = _white_digits(e, frame, cx-30, cy-42, 60, 30, lo=159)
    if raw == isolated and len(raw) == count and re.fullmatch(r"0|[1-9][0-9]{0,2}", raw):
        return raw
    return None


def rogue_bottom_bar(e, frame, words):
    """The run's bottom bar: how many 收藏品 are held (the small number over the label), the parts box's total value
    (总估价) and how full it is (零件箱 a/b).  -> ["收藏品2", "总估价25", "零件箱5/10"] (only what could be read)."""
    lab = next((d for d in words if d["t"] == "收藏品" and _cy(d) > 675 and d["x"] < 260), None)
    if lab is None:
        return []
    out = []
    cx, cy = int(_cx(lab)), int(_cy(lab))
    n = first(words, (cx - 34, cy - 46, 68, 36), r"^\d{1,3}$")       # (three digits late in a long run: 201)
    if not n:                                             # the grey digit on the icon is usually not detected as text
        try:
            raw = re.sub(r"\D", "", _cached_ocr(e, frame, (cx - 30, cy - 42, 60, 30)).translate(_DIGIT_LOOKALIKE))
            n = raw if raw and len(raw) <= 3 else None
        except Exception:
            n = None
    if n:
        n = _relic_counter(e, frame, cx, cy, n)
        if n:
            out.append(f"收藏品{int(n)}")
    val = next((d for d in words if d["t"] == "总估价" and _cy(d) > 640), None)
    if val is not None:
        vx, vy = int(_cx(val)), int(_cy(val))
        # the bright teal number only: the full-screen pass drops the first digit of 33 / 28 and reads the grey
        # "△?" icon in front of it as a 4 (rogue8 0040 / 0190 / 0256)
        try:
            v = _teal_digits(e, frame, vx - 38, vy + 6, 130, 44)
        except Exception:
            v = None
        if not v:
            v = first(words, (vx - 45, vy + 8, 120, 40), r"^\d{1,3}$")
        if v:
            out.append(f"总估价{int(v)}")
    box = next((d for d in words if d["t"] == "零件箱" and _cy(d) > 640), None)
    if box is not None:
        b = first(words, (int(_cx(box)) - 55, int(_cy(box)) + 12, 110, 36), r"\d{1,2}/\d{1,2}")
        if b:
            out.append(f"零件箱{b}")
    return out


# ---- which nodes the floor's 实托邦 covers -------------------------------------------------------------------------
# The covered area is drawn on the map as a dark patch with a thin bright mist edge: one blob (radius 38-52 px at the
# standard zoom) around every covered node, blobs of neighbouring nodes merged.  Checked node by node on
# rogue7/0266 (去温栏, 理想源 = 紧急作战): the covered nodes are exactly the nodes within 2 lattice cells
# (|columns| + |rows|, not steps along the links) of the 理想源, a node 2 columns away with no node between included
# (its blob stands alone).  So: for every node as a possible 理想源 and reach 2 / 3 (difficulty 12+), predict the
# outline of the merged blobs and count how much of it lies on a mist edge; the best fit names the 理想源.
# 理想源 is an emergency fight: on 5 recorded floors with a clear fit it was 紧急作战 (3) or 未知的凶戾 (4, the same
# node before its kind is known); every other label that came out best was a misfit of a partly hidden area
UTOPIA_SRC = ("紧急作战", "未知的凶戾")


def utopia_cover(frame, model, limit_x=None, detail=False):
    """-> None, or {"src": (i, j), "reach": 2|3, "nodes": [(i, j)...], "score": 0-1, "second": 0-1, "n": samples}
    (with detail=True also "cands": [(score, n, (i, j), reach)...] and "ring": {(i, j): share of its own ring seen})."""
    import cv2
    import numpy as np
    # The same rays and neighbour tests for all visible cells. Keep the
    # scores and the detailed overlay on the very same samples.
    pos = {n["ij"]: (n["x"], n["y"]) for n in model["nodes"]}
    label = {n["ij"]: n["label"] for n in model["nodes"]}
    cells = list(pos)
    sources = [i for i, c in enumerate(cells) if any(k in label[c] for k in UTOPIA_SRC)]
    if not sources:
        return None
    zoom = model["zoom"]
    step = ROGUE_STEP * zoom
    limit_x = MAP_RIGHT if limit_x is None else limit_x
    named = np.array([label[c] not in ("空节点", "未知节点") for c in cells])
    points = np.asarray(list(pos.values()), dtype=np.float64)
    angs = np.array([a for a in range(0, 360, 6) if min(a % 90, 90 - a % 90) > 12])
    ca, sa = np.cos(np.deg2rad(angs)), np.sin(np.deg2rad(angs))
    mx = points[:, 0:1] + 0.45 * step * ca
    my = points[:, 1:2] + 0.45 * step * sa
    # Omit text, links and the action-point box. Empty nodes have no text.
    valid = ((mx >= 20) & (mx < limit_x-5) & (my >= 88) & (my <= 612)
             & ~((mx > 930) & (my < 185)) & ~(named[:, None] & ((angs >= 35) & (angs <= 145))))
    idx, ray = np.nonzero(valid)
    if len(idx) < 40:
        return None
    g = cv2.GaussianBlur(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32), (0, 0), 1.5)
    ridge = g - cv2.GaussianBlur(g, (0, 0), 14 * zoom)
    H, W = ridge.shape
    radii = np.arange(.31*step, .56*step+.1, 1.)
    px = points[idx, 0:1] + ca[ray, None] * radii
    py = points[idx, 1:2] + sa[ray, None] * radii
    prof = ridge[np.rint(py).clip(0, H-1).astype(np.intp), np.rint(px).clip(0, W-1).astype(np.intp)]
    k = prof.argmax(axis=1)
    rows = np.arange(len(idx))
    peak = prof[rows, k].astype(np.float64)
    hit = ((peak >= 4.5) & (k > 0) & (k < len(radii)-1)
           & (peak - np.minimum(prof[:, 0], prof[:, -1]) >= 3.0))
    # Distances from each ray at .45 step to nearby cells. Exclude its
    # own centre and all cells outside the original two-square window.
    grid = np.asarray(cells, dtype=np.int32)
    delta = np.abs(grid[:, None, :] - grid)
    near = (delta.max(axis=2) <= 2) & ~np.eye(len(grid), dtype=bool)
    distance = (((mx[idx, ray, None] - points[:, 0])**2 +
                 (my[idx, ray, None] - points[:, 1])**2)**.5) / step
    distance[~near[idx, :]] = np.inf
    steps = delta.sum(axis=2)

    def classify(i, reach):
        inside = steps[i] <= reach
        dist = distance[:, inside].min(axis=1)
        local = inside[idx]
        return local & (dist >= 1.05), np.where(local, dist < .5, dist > 1.)

    cands = []
    for i in sources:
        for reach in (2, 3):
            edge, noise = classify(i, reach)
            e_n, n_n = int(edge.sum()), int(noise.sum())
            if e_n >= 20 and n_n >= 20:
                a, b = int(hit[edge].sum())/e_n, int(hit[noise].sum())/n_n
                cands.append((a-b, e_n, cells[i], reach, a, b))
    if not cands:
        return None
    cands.sort(reverse=True)
    best = cands[0]
    second = next((cd[0] for cd in cands[1:] if cd[2] != best[2]), 0.0)
    S = sorted(ij for ij in pos if abs(ij[0] - best[2][0]) + abs(ij[1] - best[2][1]) <= best[3])
    out = {"src": best[2], "reach": best[3], "nodes": S, "score": best[0], "second": second, "n": best[1],
           "edge": best[4], "noise": best[5]}
    if detail:
        edge, noise = classify(cells.index(best[2]), best[3])
        hits, cls = {ij:{} for ij in cells}, []
        for j, (i, a) in enumerate(zip(idx, ray)):
            value = (bool(hit[j]), px[j, k[j]], py[j, k[j]])
            hits[cells[i]][int(angs[a])] = value
            cls.append((value[1], value[2], "E" if edge[j] else "N" if noise[j] else "-", value[0]))
        ring = {ij: (sum(v[0] for v in row.values())/len(row) if len(row) >= 8 else None)
                for ij, row in hits.items()}
        out.update(cands=cands[:8], ring=ring, hits=hits, cls=cls)
    return out


UTOPIA_FIT_MIN, UTOPIA_FIT_LEAD = 0.55, 0.12     # see utopia_cover_lines


def utopia_cover_lines(frame, model, limit_x=None):
    """The map-page line that names the nodes inside the floor's 实托邦 (user 11-13: 「要能识别所有实托邦覆盖的节点，
    在地图里影响的节点」).  Said only when the fit is clear: outline score >= UTOPIA_FIT_MIN and UTOPIA_FIT_LEAD ahead
    of the next best 理想源; otherwise the line says it could not tell (no guess)."""
    r = utopia_cover(frame, model, limit_x)
    by = {n["ij"]: n for n in model["nodes"]}

    def nm(ij):
        n = by[ij]
        lab = "★我" if n["label"].startswith("当前位置") else ("○" if n["label"] == "空节点" else n["label"])
        return f"{lab}@{n['x']},{n['y']}[{n['rel'] or '脚下'}]"

    if r is None or r["score"] < UTOPIA_FIT_MIN or r["score"] - r["second"] < UTOPIA_FIT_LEAD:
        why = "" if r is None else f" (最像 理想源={nm(r['src'])}, 轮廓只对上{int(r['edge'] * 100)}%, 不够确定)"
        return ["实托邦覆盖的节点: 这一屏没认准" + why + " — 雾边不清楚 / 理想源不在画面里 / 面板或放大视图挡着; "
                "关面板、缩小(tap 55,573)后再 see, 或 `scout` 逐个看面板里的“本节点受到实托邦影响”"]
    step = ROGUE_STEP * model["zoom"]
    sx, sy = by[r["src"]]["x"], by[r["src"]]["y"]
    lim = MAP_RIGHT if limit_x is None else limit_x
    cut = sx - r["reach"] * step < 79 or sx + r["reach"] * step > lim or sy - r["reach"] * step < 95 or sy + r["reach"] * step > 600
    cov = [ij for ij in r["nodes"] if ij != r["src"]]
    rest = len(by) - len(r["nodes"])
    return [f"实托邦覆盖的节点(按地图上的雾边认的; 理想源={nm(r['src'])}, 打赢它就消除; 离它{r['reach']}格内"
            f"[横+竖的格数, 不是沿连线的步数]连理想源共{len(r['nodes'])}个, 进这些节点会受实托邦影响): " + " ".join(nm(ij) for ij in cov)
            + f" | 画面上其余{rest}个节点不在范围内 | 轮廓对上{int(r['edge'] * 100)}%"
            + (" | ⚠范围伸到画面外/被挡住的那一侧可能还有节点没列出(`mapscan` 看全)" if cut else "")]


HUD_LEVEL_XY = (389, 18)                                 # centre of the 指挥等级 label on the device (258 live pages: ±1 px)


def _single_life_glyph(img):
    """Check the blue '1' separately from the OCR slash and cap on the 720p HUD."""
    import cv2
    if img is None or img.shape != (720, 1280, 3):
        return False
    b,g,r = cv2.split(img[31:58,158:222].astype("float32"))
    mask = ((b-r>80) & (g-r>48) & (b>130)).astype("uint8")
    stats = [s for s in cv2.connectedComponentsWithStats(mask,8)[2][1:] if s[4]>=4]
    if len(stats) != 1:
        return False
    x,y,w,h,area = stats[0]
    if not (20<=x<=24 and 2<=y<=4 and 6<=w<=8 and 17<=h<=19 and 53<=area<=82):
        return False
    glyph = mask[y:y+h,x:x+w]
    return bool(glyph[:7,:2].sum()>=3 and glyph[8:,:2].sum()<=1
                and glyph[7:,3:].any(axis=1).all())


def _recover_run_life(e, frame, *, joined=None):
    """Full-screen OCR missed the HP fraction. Verify the blue numerator
    independently and require agreement between two different HUD crops."""
    if frame is None or not hasattr(e, "ocr_line"):
        return None
    blue = _blue_digits(e, frame, 157, 31, 55, 28)
    if not blue and joined:
        # Dimmed HUD. A complete initial read (including the icon between
        # cap and shield) must agree with two independent fraction crops.
        blue = joined.split("/")[0]
    if not re.fullmatch(r"[1-9]\d?", blue or ""):
        return None
    reads = []
    for box in ((158, 30, 80, 28), (160, 29, 75, 28), (171, 30, 64, 27)):
        text = re.sub(r"\s+", "", _cached_ocr(e, frame, box) or "")
        m = re.fullmatch(r"([1-9]\d?)/([1-9]\d?)", text)
        if not m:
            continue
        if m[1] != blue or int(blue) > int(m[2]) or (joined and text != joined):
            return None
        reads.append(text)
    return reads[0] if len(reads) >= 2 and len(set(reads)) == 1 else None


def _shield_word(words, hx, hy):
    # Treat a weak or split shield amount as missing. On the live HUD the
    # two independent crops below can still recover it from the same frame.
    hits = words_in(words, (245 + hx, 22 + hy, 50, 40), r"^\d{1,3}$")
    if len(hits) == 1 and hits[0].get("s", 1.0) >= .8:
        return hits[0]["t"]
    return None


def _recover_run_shield(e, frame, *, joined=None):
    """Read the shield separately when the detector missed it or joined it to HP.
    Count complete, aligned glyphs first so a crop cannot discard a leading 1.
    """
    import cv2
    import numpy as np
    if frame is None or getattr(frame, "shape", None) != (720, 1280, 3) or not hasattr(e, "ocr_line"):
        return None
    gray = cv2.cvtColor(frame[31:57, 244:297], cv2.COLOR_BGR2GRAY)
    bg = int(np.median(gray))
    peak = int(gray.max())
    # A dim return popup still exposes the complete icon, HP and shield.
    # For low contrast require the full-screen joined suffix independently.
    dim = (joined is not None and 10 <= bg <= 32 and 34 <= peak - bg and 48 <= peak < 90)
    if not dim and not (12 <= bg <= 65 and 90 <= peak <= 190):
        return None
    mask = gray > ((int(gray.max()) + bg) // 2)
    if mask[14:23, 8:23].sum() < 8 or mask[:, 24:26].sum() > 3:
        return None
    stats = cv2.connectedComponentsWithStats(mask[:, 25:].astype(np.uint8))[2][1:]
    digits = sorted(r.tolist() for r in stats if r[4] > 8)
    if (len(digits) not in (1, 2) or not 2 <= digits[0][0] <= 6
            or any(not (4 <= y <= 8 and 5 <= w <= 13 and 13 <= h <= 17 and 27 <= a <= 128)
                   for x, y, w, h, a in digits)
            or (len(digits) == 2 and not 8 <= digits[1][0] - digits[0][0] <= 14)):
        return None
    reads = [(_cached_ocr(e, frame, box) or "").strip() for box in ((268, 30, 29, 28), (269, 32, 27, 25))]
    if dim and reads[0] != joined:
        return None
    return reads[0] if (reads[0] == reads[1] and len(reads[0]) == len(digits)
                        and re.fullmatch(r"0|[1-9]\d?", reads[0])) else None


def _recover_map_ingots(e, frame):
    """Read only the right-aligned balance on an unobstructed live HUD."""
    import cv2
    import numpy as np
    if frame is None or frame.shape != (720, 1280, 3):
        return None
    b, g, r = cv2.split(frame[7:48, 1087:1136])
    if np.count_nonzero((g > 120) & (b > 90) & (r < 85) & (g >= b)) < 330:
        return None
    tile = frame[20:49, 1160:1254]
    lo, hi = _channel_bounds(tile)
    white = (lo > 145) & (hi - lo < 45)
    stats = cv2.connectedComponentsWithStats(white.astype(np.uint8), 8)[2][1:]
    boxes = sorted(row.tolist() for row in stats if row[4] >= 8)
    if not 1 <= len(boxes) <= 4 or not 75 <= boxes[-1][0] + boxes[-1][2] <= 79:
        return None
    if any(not (5 <= y <= 8 and 16 <= h <= 20 and 6 <= w <= 14 and 35 <= a <= 150)
           for x, y, w, h, a in boxes):
        return None
    if any(not 11 <= right[0] - left[0] <= 18 for left, right in zip(boxes, boxes[1:])):
        return None
    # A lone 7 often vanishes from both text passes. Its top bar spans the
    # glyph. The thin stroke below travels from the right towards the left.
    x, y, w, h, _ = boxes[0]
    if len(boxes) == 1 and w >= 10:
        glyph = white[y:y+h, x:x+w]
        rows = glyph[3:]
        if (glyph[:3].sum(axis=1).max() >= w - 1 and rows.any(axis=1).all()
                and rows.sum(axis=1).max() <= 4):
            centers = rows @ np.arange(w) / rows.sum(axis=1)
            if (centers[0] >= .78*w and .12*w <= centers[-1] <= .5*w
                    and centers[0] - centers[-1] >= .45*w and np.diff(centers).max() <= 1):
                return "7"
    if not hasattr(e, "ocr_line"):
        return None
    a = (_cached_ocr(e, frame, (1158, 17, 97, 34)) or "").strip()
    if not re.fullmatch(r"0|[1-9][0-9]{0,3}", a) or len(a) != len(boxes):
        return None
    b, _ = _mask_digits(e, frame, white, 1160, 20)
    return a if a == b else None


def _weak_life_cap(words):
    # The slash and final digit can be merged into a spurious "19" (0902, 0903).
    return any(196 <= _cx(w) <= 213 and 36 <= _cy(w) <= 51
               and re.fullmatch(r"1?\d", w["t"]) for w in words)


def _life_current_only(words):
    # 1118–20 read just "3" at (185,41). It is the blue numerator;
    # reusing that word as its own denominator turned 3/8 into 3/3.
    row = [w for w in words_in(words, (150, 22, 95, 40)) if re.search(r"[/\d]", w["t"])]
    return (len(row) == 1 and 168 <= _cx(row[0]) < 196 and 34 <= _cy(row[0]) <= 52
            and bool(re.fullmatch(r"\d{1,2}", row[0]["t"])))


def _hire_class_note(words, right, cy):
    # The badge sits at the left of the same card. The neighbouring card's
    # badge can be closer to a short name such as 黑 or 令 than its own.
    notes = [d["t"] for d in words if "同类干员" in d["t"]
             and -60 <= _cy(d) - cy <= -25 and 175 <= right - _cx(d) <= 308]
    return notes[0] if len(notes) == 1 else ""


def _overlapping_life(e, frame, words):
    """The last blue digit may occur in both OCR boxes (11 and 1/12)."""
    if frame is None or len(words) != 2:
        return None
    left, right = words
    now = left["t"]
    if not re.fullmatch(r"[1-9]\d", now):
        return None
    suffix = re.fullmatch(r"(\d{1,2})/([1-9]\d)", right["t"])
    if (not suffix or not now.endswith(suffix[1]) or int(now) > int(suffix[2])
            or not 169 <= _cx(left) <= 196 or not 196 <= _cx(right) <= 221
            or abs(_cy(left) - _cy(right)) > 5):
        return None
    try:
        if _blue_digits(e, frame, 157, 31, 55, 28) == now:
            return now + "/" + suffix[2]
    except (ValueError, TypeError, RuntimeError, AttributeError):
        pass
    return None


def hud_life_checked(e, frame, hp_txt, hx=0, hy=0):
    """The run HUD's "now/cap" as the text pass read it, checked against the colour of the current value (blue
    digits at x 150-210, y 32-58).  -> "now/cap", or None when no two reads of the current value agree."""
    if frame is None:
        return hp_txt
    now, cap = hp_txt.split("/")
    blue = _blue_digits(e, frame, 157 + hx, 31 + hy, 55, 28)   # (x 150-154 is the box's blue edge: reads as a 1)
    if blue == now and now != "0":
        return hp_txt
    if not blue and now != "0":
        return hp_txt                                    # (no blue found — a page that dims the bar: the text stands)
    third = ""
    try:
        import cv2
        x0, y0 = max(0, 146 + hx), max(0, 28 + hy)
        big = cv2.resize(frame[y0:y0 + 32, x0:x0 + 110], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        m3 = re.search(r"(\d{1,2})\s*/\s*" + cap, _cached_ocr(e, big, (0, 0, big.shape[1], big.shape[0])).replace("O", "0"))
        third = m3.group(1) if m3 else ""
    except Exception:
        third = ""
    ok = lambda v: v and v != "0" and int(v) <= int(cap)
    if ok(blue) and third == blue:
        return f"{blue}/{cap}"
    if ok(third) and third == now:
        return hp_txt
    if ok(blue) and now == "0" and not third:
        return f"{blue}/{cap}"                           # the text read 0 (impossible while playing), the colour read stands
    return None


def hud_offset(e, words):
    """(dx, dy) of the run HUD against the device, for a loaded frame whose 指挥等级 label is more than 6 px off;
    None on the live game and when the bar sits where it should."""
    if getattr(e, "frozen", None) is None:
        return None
    lab = next((d for d in words if _cy(d) < 80 and _cx(d) < 520 and len(d["t"]) == 4
                and sum(a == b for a, b in zip(d["t"], "指挥等级")) >= 3), None)
    if lab is None:
        return None
    dx, dy = int(round(_cx(lab) - HUD_LEVEL_XY[0])), int(round(_cy(lab) - HUD_LEVEL_XY[1]))
    return (dx, dy) if abs(dx) > 6 or abs(dy) > 6 else None


def hope_words(words):
    """Hope (current, cap) as the text pass read it on the run HUD's gauge: two clean numbers side by side or one
    token "a-b"; (None, None) for anything else.  The ◂ marker in front of a number is sometimes read as 1 or 4."""
    toks = sorted((d for d in words if 925 <= _cx(d) <= 1095 and _cy(d) <= 72), key=lambda d: d["x"])   # (right of the icon: it reads as "6")
    for d in toks:
        m = re.fullmatch(r"[◂<‹«]?(\d{1,3})[-—–~](\d{1,3})", d["t"].strip())
        if m:
            return m.group(1), m.group(2)
    nums = [m.group(1) for d in toks for m in [re.fullmatch(r"[◂<‹«]?(\d{1,3})", d["t"].strip())] if m]
    return (nums[0], nums[1]) if len(nums) == 2 else (None, None)


def hope_reconcile(pix, txt):
    """One value from the pixel read and the text read of the same number (strings / None) -> string or None.
    equal -> it; text = "1"/"4" + pixel -> pixel (the marker was read as a digit); text starts with pixel and is
    longer -> text (the pixel read lost its last digits); only one read -> that one; anything else -> None."""
    if not pix or not txt:
        return pix or txt or None
    if pix == txt:
        return pix
    if txt in ("1" + pix, "4" + pix):
        return pix
    if txt.startswith(pix) and len(txt) > len(pix):
        return txt
    return None


def hope_band_covered(strip):
    """Something coloured lies on the hope gauge of this (device-position) top strip?  The band right of the icon is
    gold and grey only."""
    import cv2
    import numpy as np
    band = strip[21:48, 925:1085]
    if band.size == 0:
        return False
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    hh, ss, vv = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    gold = (hh >= 10) & (hh <= 40)
    other = (ss >= 90) & (vv >= 120) & ~gold
    return float(other.mean()) > 0.05


HOPE_ICON_BOX = (879, 9, 911, 43)                        # the gold hope icon left of the gauge on the device (x0, y0, x1, y1)


def hope_strip_norm(frame):
    """The top strip of a frame, scaled and moved so that the gold hope icon lies where the device draws it — the
    gauge reader works by fixed rows and columns, and recordings (another crop, a PC window with its own UI scale)
    draw the bar elsewhere.  -> an 80-row image, or None when no icon is found / the scale is not believable."""
    import cv2
    import numpy as np
    x_lo, x_hi = 820, 1130
    reg = frame[0:84, x_lo:x_hi].astype(np.int16)
    bb, gg, rr = reg[:, :, 0], reg[:, :, 1], reg[:, :, 2]
    gold = ((rr >= 190) & (gg >= 140) & (gg <= 235) & (bb <= 90) & (rr - bb >= 120)).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(cv2.morphologyEx(gold, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)), 8)
    blobs = [(int(st[i][0]), int(st[i][1]), int(st[i][2]), int(st[i][3])) for i in range(1, n) if st[i][4] >= 60]
    # the icon's lower block: 32 x 22 on the device, the leftmost wide blob (the fill right of it is taller than wide
    # or much longer)
    low = sorted((b for b in blobs if 18 <= b[2] <= 46 and 12 <= b[3] <= 30 and b[2] >= b[3]), key=lambda b: b[0])
    if not low:
        return None
    x, y, w, h = low[0]
    top = next((b for b in blobs if b is not low[0] and b[1] <= y - 5 and b[1] + b[3] <= y + 10 and x <= b[0] <= x + w and b[3] >= 8), None)
    if top is None:
        return None
    x0, y0, x1, y1 = x, top[1], x + w, y + h
    dx0, dy0, dx1, dy1 = HOPE_ICON_BOX
    sx, sy = (x1 - x0) / float(dx1 - dx0), (y1 - y0) / float(dy1 - dy0)
    if not (0.6 <= sx <= 1.4 and 0.6 <= sy <= 1.4):
        return None
    m = np.float32([[1 / sx, 0, dx0 - (x0 + x_lo) / sx], [0, 1 / sy, dy0 - y0 / sy]])
    return cv2.warpAffine(frame, m, (1280, 80), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _map_readout(e, frame, words, limit_x, floor_no, ap, panel, cover):
    """Map geometry for one dump. Match every pixel on a new capture.

    Only the rendered map lines may be reused. The HUD, the observed panel,
    an intervening toast and a proposed input are never read out of this
    cache. In particular a partial view or failed parse must remain retryable.
    """
    cache = (hasattr(e, "_map_readout") and getattr(e, "frame", None) is frame
             and getattr(e, "frozen", None) is None and not getattr(e, "dry", False)
             and getattr(e, "dp_clock", None) is None and floor_no and not e.dirty)
    if cache:
        params = (floor_no, ap, panel, cover, limit_x, frame.shape, frame.dtype,
                  getattr(e, "_ui_digits", False), id(e.nodes))
        last = e._map_readout
        if last and params == last[0] and last[1] is _FLOOR_TPL and words == last[2]:
            import numpy as np
            if np.array_equal(frame, last[3]):
                return last[4]
        e._map_readout = None
    model = rogue_map(e, frame, words, limit_x, floor_no=floor_no)
    if model is None:
        return None
    try:
        floor_fill(e, model, floor_no, limit_x, frame)
    except Exception:
        cache = False
    lines = list(rogue_map_lines(model, panel))
    try:
        lines.extend(floor_lines(e, model, floor_no, ap, words))
    except Exception as ex:
        lines.append(f"(整层地图出错: {type(ex).__name__}: {ex})")
        cache = False
    if cover:
        try:
            lines.extend(utopia_cover_lines(frame, model, limit_x))
        except Exception as ex:
            lines.append(f"(实托邦范围出错: {type(ex).__name__}: {ex})")
            cache = False
    result = tuple(lines)
    if (cache and any(", 吻合:" in s for s in result)
            and not any("未知节点@" in s for s in result)):
        e._map_readout = params, _FLOOR_TPL, [w.copy() for w in words], frame.copy(), result
    return result


def info_rogue_run(e, frame, words):
    """Inside an Integrated Strategies run (黑流树海): HUD, then whatever page is showing."""
    has = lambda t: next((d for d in words if t in d["t"]), None)
    parts = []
    title = [d["t"] for d in words_in(words, (500, 5, 340, 40)) if CJK.search(d["t"])]
    # the top HUD's own labels are missing: something lies over it (a stream recording's bullet comments, a
    # watermark).  The page is still read (scene by the bottom bar), but the words up there are not the game's.
    hud_covered = not (has("目标生命值") and has("指挥等级")) and bool(has("总估价") and has("零件箱"))
    if hud_covered and title:
        fl = next((n for n in list(ROGUE_FLOORS) + ["盲目者所见"] if any(n in t for t in title)), None)
        if fl is None:                                   # one end of the name under the overlay ("色空脉")
            near = [n for n in list(ROGUE_FLOORS) + ["盲目者所见"] if any(n[1:] in t or n[:-1] in t for t in title)]
            fl = near[0] if len(near) == 1 else None
        title = [fl] if fl else []
    if not hud_covered and title and getattr(e, "frozen", None) is not None and len(title[0]) > 6:
        fl = next((n for n in list(ROGUE_FLOORS) + ["盲目者所见"] if n in title[0] or n[1:] in title[0]), None)
        if fl:                                           # a recording: the stream's title ran into the floor name
            title = [fl]
    if hud_covered and not title and getattr(e, "frozen", None) is not None:
        # the name is unreadable: the roman numeral under it still says which floor ("(III) Yeca")
        rom = next((m.group(1) for d in words if 40 <= _cy(d) <= 62 and 540 <= _cx(d) <= 760
                    for m in [re.match(r"^\((I{1,3}|IV|V)\)", d["t"].replace(" ", ""))] if m), None)
        if rom:
            k = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5}[rom]
            title = [next(n for n, i in ROGUE_FLOOR_NO.items() if i == k)]
    floor_name = None
    utopia_hint = None
    if title and (title[0].startswith("选择") or title[0] in ("初始招募", "收获培育成果")):
        _weather_mem(e).clear()                              # opening steps of a new run
    if title:
        floor = next((f"第{k}层" for n, k in ROGUE_FLOOR_NO.items() if n in title[0]), None)
        parts.append(f"步骤/位置={title[0]}" + (f"({floor})" if floor else ""))
        floor_name = next((n for n in list(ROGUE_FLOORS) + ["盲目者所见"] if n in title[0]), None)
        tw = next((d for d in words_in(words, (500, 5, 340, 40)) if d["t"] == title[0]), None)
        if floor_name == _CAVE_FLOOR and tw is not None and _cx(tw) >= 655:
            box_lines = utopia_box_lines(e, frame, words, floor_name)
            wi = _weather_mem(e).get(floor_name) or {}
            utopia_hint = "实托邦: " + (wi.get("name") or "黑潭详情待核对")
            note = "⚠本层有实托邦=" + (weather_text(wi) or "黑潭详情待核对")
            # The pilot reads the text up to the first separator as the effect.
            # A scope label or prompt here would overwrite the confirmed skill.
            if wi.get("scope") == "黑潭全图":
                note += (f": {wi['effect']}" if wi.get("effect") else "") + " | 区域内所有节点均受乌托邦影响"
            elif not box_lines:
                note += " | 还没点开看过效果: `utopia`"
            parts.append(note)
        elif floor_name and tw is not None and _cx(tw) >= 655:
            # the floor name moves ~27 px right when a 实托邦 icon stands in front of it (no 实托邦: x = 640)
            wi = _weather_mem(e).get(floor_name) or {}
            icon_note = ""
            try:
                ic = utopia_icon(frame)
                if wi.get("name") and ic and ic[0] != "?" and _weather_name(wi["name"]) not in (None, ic[0]):
                    # what was remembered for a floor of this name is another kind than the icon on screen now shows
                    # (a new run): the icon wins; stage and policy have to be read again
                    _weather_mem(e).pop(floor_name, None)
                    remember_weather(e, floor_name, name=ic[0], src="标题旁的图标")
                    icon_note = "(种类是按标题旁的图标认的; 阶段和方针要点一个范围内的节点, 面板会写)"
                elif wi.get("name"):
                    if utopia_icon_learn(e, frame, _weather_name(wi["name"])):
                        icon_note = "(这种实托邦的图标记下了, 以后看图标就能认)"
                elif ic and ic[0] != "?":
                    remember_weather(e, floor_name, name=ic[0], src="标题旁的图标")
                    icon_note = "(种类是按标题旁的图标认的; 阶段和方针要点一个范围内的节点, 面板会写)"
                elif ic:
                    icon_note = "(这种图标还没学过: 认出一次名字后以后直接看图标)"
            except Exception:
                pass
            known = weather_text(_weather_mem(e).get(floor_name))
            wi = _weather_mem(e).get(floor_name) or {}
            utopia_hint = "实托邦: " + (wi["name"] + (f" {wi['stage']}" if wi.get("stage") else "") if wi.get("name") else "种类未知")
            if wi.get("policy"):
                utopia_hint += f" 方针{wi['policy']}" + ("(路过扣锭)" if wi["policy"] == "改良" else "")
            try:
                box_lines = utopia_box_lines(e, frame, words, floor_name)
                if box_lines:
                    known = weather_text(_weather_mem(e).get(floor_name))
            except Exception:
                box_lines = []
            wi2 = _weather_mem(e).get(floor_name) or {}
            if not box_lines and not (wi2.get("stage") and wi2.get("policy")):
                icon_note += f"; 还没点开看过效果: `utopia`(点图标 {UTOPIA_ICON_XY[0]},{UTOPIA_ICON_XY[1]} 读详情框并记录)"
            parts.append("⚠本层有实托邦" + (f"={known}" if known else "(种类还不知道: 点一个范围内的节点, 面板会写; 进层过场也写了“触发了…”)") + icon_note
                         + " (理想源=带触手/波纹的红色紧急节点, 打赢即消除; 离它 2 格内受影响(难度12起 3 格), 用 `scout` 看哪些节点在范围内)")
    hoff = hud_offset(e, words) or (0, 0)                # a recording with the bar elsewhere: look where it is
    hx, hy = hoff
    hp_words = sorted(words_in(words, (150 + hx, 22 + hy, 95, 40)), key=lambda d: d["x"])
    hp_join = "".join(d["t"] for d in hp_words)
    hp = re.search(r"\d+/\d+", hp_join)
    shield = _shield_word(words, hx, hy)
    exp = first(words, (345 + hx, 25 + hy, 80, 40), r"\d+/\d+")
    hp_txt = hp.group(0) if hp else None
    joined_shield = None
    life_plain = hoff == (0, 0) and bool(has("目标生命值"))   # the box where the device draws it, nothing over its label
    if life_plain and hp_txt and len(hp_txt.split("/")[0]) > 2:
        hp_txt = _overlapping_life(e, frame, hp_words)
        if not hp_txt:
            try:
                hp_txt = _recover_run_life(e, frame)
            except (ValueError, TypeError, RuntimeError, AttributeError):
                hp_txt = None
    # OCR may return two low-confidence letters ("A A" for 4/4). A nonempty
    # string with no digits needs the same independent crops as a blank read.
    weak_cap = hp_txt is None and life_plain and (_weak_life_cap(words) or _life_current_only(words))
    if hp_txt is None and frame is not None and life_plain and (weak_cap or not re.search(r"\d", hp_join)):
        try:
            hp_txt = _recover_run_life(e, frame)
        except (ValueError, TypeError, RuntimeError, AttributeError):
            hp_txt = None
    if hp_txt is None and frame is not None and hp_join.strip() and life_plain and not weak_cap:
        # only the cap was read ("/10", "10", "18" for "/8"): the current value by its colour
        try:
            blue_now = _blue_digits(e, frame, 157 + hx, 31 + hy, 55, 28)   # (x 150-154 is the box's blue edge: reads as a 1)
        except Exception:
            blue_now = ""
        if (not blue_now and re.fullmatch(r"/[1-9]\d?", hp_join)
                and len(hp_words) == 1 and 190 <= _cx(hp_words[0]) < 210
                and 40 <= _cy(hp_words[0]) < 50 and _single_life_glyph(frame)):
            blue_now = "1"
        rest = re.sub(r"[^0-9/]", "", hp_join)
        if blue_now and rest.startswith(blue_now) and len(rest) > len(blue_now):
            rest = rest[len(blue_now):]                  # the current value was read as text too, without its slash
        capm = re.fullmatch(r"/?(\d{1,2})", rest)
        cap_txt = capm.group(1) if capm else None
        if cap_txt and blue_now and not rest.startswith("/") and len(cap_txt) == 2 and cap_txt[0] == "1" and cap_txt != "10":
            hp_ws = sorted(words_in(words, (150 + hx, 22 + hy, 95, 40)), key=lambda d: d["x"])
            cx_cap = _cx(hp_ws[-1]) - hx if hp_ws else 999
            if cx_cap <= (203 if len(blue_now) == 1 else 215):
                cap_txt = cap_txt[1]                     # "18" standing where "/8" stands: the slash read as a 1
        if cap_txt and blue_now and blue_now != "0" and int(cap_txt) >= 1 and int(blue_now) <= int(cap_txt):
            hp_txt = f"{blue_now}/{cap_txt}"
    if hp_txt:
        now, cap = hp_txt.split("/")
        if len(cap) >= 3 or int(now) > int(cap):         # "4/402": the shield (its icon reads as 0) glued to the cap
            cuts = [(cap[:k], cap[k + 1:]) for k in (1, 2) if len(cap) > k + 1 and cap[k] == "0" and 1 <= len(cap[k + 1:]) <= 2
                    and int(now) <= int(cap[:k])]
            if len(cuts) == 1:
                hp_txt = f"{now}/{cuts[0][0]}"
                shield = shield or cuts[0][1]
            else:
                hp_txt = None
            # A long box may contain both a legitimate two-digit cap and the
            # shield without the usual "0" between them, e.g. 10/10 + 8.
            if life_plain and any(w["x"] + w["w"] >= 268 for w in hp_words):
                try:
                    hp_txt = _recover_run_life(e, frame, joined=hp_txt)
                except (ValueError, TypeError, RuntimeError, AttributeError):
                    hp_txt = None
                if hp_txt and len(cuts) == 1:
                    joined_shield = cuts[0][1]
                shield = _shield_word(words, 0, 0)
    ingot = first(words, (1136, 12, 130, 46), r"^\d+$")
    hud = []
    if hp_txt and (has("目标生命值") or not hud_covered):   # (label hidden under a logo: the digits there are not the life)
        try:
            if life_plain:
                hp_txt = hud_life_checked(e, frame, hp_txt, hx, hy)
            elif hp_txt.split("/")[0] == "0":
                hp_txt = None                            # (0 is not shown while a run goes on: a misread)
        except Exception:
            pass
    if hp_txt and (has("目标生命值") or not hud_covered):
        hud.append(f"目标生命{hp_txt}")
        if life_plain and not shield:
            try:
                shield = _recover_run_shield(e, frame, joined=joined_shield)
            except (ValueError, TypeError, RuntimeError, AttributeError):
                shield = None
    if shield:
        hud.append(f"护盾{int(shield)}")
    if exp:
        hud.append(f"指挥经验{exp}")
    if hp or exp or hoff != (0, 0):                      # top-right gold gauge: hope (current / cap)
        try:
            hc, hm = rogue_hope(e, frame, HOPE_RUN)
        except Exception:
            hc = hm = None
        off = hud_offset(e, words)
        if not off and hc and getattr(e, "frozen", None) is not None:
            try:                                         # a recording with the bar in place: still no banner on it?
                if hope_band_covered(frame[0:80]):
                    hc = hm = None
                    hud.append("(希望条被横幅 / 弹幕盖住: 不给)")
            except Exception:
                pass
        if off:                                          # a recording with the bar drawn elsewhere: find the gauge first
            hc = hm = None
            strip, covered = None, False
            try:
                strip = hope_strip_norm(frame)
                covered = strip is not None and hope_band_covered(strip)
                if strip is not None and not covered:
                    hc, hm = rogue_hope(e, strip, HOPE_RUN)
            except Exception:
                hc = hm = None
            wc, wm = hope_words(words) if not covered else (None, None)
            if not hc and not hm and wc and wm:          # the text pass alone: only when the digits allow one reading
                alt = lambda t: [t] + ([t[1:]] if len(t) >= 2 and t[0] in "14" and t[1] != "0" else [])
                ways = [(a, b) for a in alt(wc) for b in alt(wm) if int(a) <= int(b)]
                hc, hm = ways[0] if len(ways) == 1 else (None, None)
            elif wc or wm:                               # the text pass saw numbers there too: both must tell one story
                hc, hm = hope_reconcile(hc, wc), hope_reconcile(hm, wm)
                if not (hc and hm):
                    hc = hm = None
            if hc and hm and (int(hc) > int(hm) or int(hm) > 250):
                hc = hm = None
        if hc:
            hud.append(f"希望{hc}" + (f"/{hm}" if hm else ""))
        if off:
            hud.append(f"(顶栏比实机偏{off[0]:+d},{off[1]:+d}px: 希望条按金色图标重新定位后读" + ("" if hc else ", 希望条被横幅 / 弹幕盖住, 所以不给" if strip is not None and covered else ", 没读出来或两种读法对不上, 所以不给") + ")")
    modes = rogue_move_panel_open(words)
    _bw = _box_word(words)                               # the 零件箱 page lies over everything
    box_open = _bw is not None and (bool(has("收起")) or _box_count_on_row(words, _bw) or any(
        re.fullmatch(r"\d{1,2}/\d{1,2}", d["t"]) and abs(_cy(d) - _cy(_bw)) < 14 and 0 <= d["x"] - _bw["x"] <= 170 for d in words))
    on_map = (rogue_on_map_screen(words) or bool(modes) or bool(has("已切换移动方式"))) and not box_open
    if not ingot and (on_map or (life_plain and exp and not box_open)) and not modes and hoff == (0, 0):
        ingot = _recover_map_ingots(e, frame)
    if ingot and not modes:
        hud.append(f"源石锭{ingot}")
    if on_map and not modes:                             # an event panel with the map dimmed behind it is not the map
        try:
            evw = event_title_words(words)
            panel_up = bool(has("敌方情报")) or any(re.search(r"前[往行住]$", d["t"]) and d["x"] > 1000 and d["y"] > 480 for d in words)
            # (a node label such as 险路尽头 is an event's title too: only an event page has its description — a long
            # line — starting right under the title)
            told = evw and any(len(w["t"]) >= 14 and CJK.search(w["t"]) and 0 <= w["y"] - (evw[0]["y"] + evw[0]["h"]) <= 60
                               and w["x"] < evw[0]["x"] + 160 for w in words)
            if evw and told and not panel_up and re.sub(r"[“”\"' ]", "", evw[0]["t"]) in rogue_event_db() and any(
                    d["x"] >= 780 and 58 <= d["y"] <= 610 and CJK.search(d["t"]) and len(d["t"]) >= 6 for d in _no_toasts(words)):
                on_map = False
        except Exception:
            pass
    # (the panel's own warning 「行动力耗尽未抵达险路尽头将强制触发追猎」 is not a toast: it is reported with the panel)
    toasts = [d for d in words if d["y"] < 160 and d["x"] > 850 and re.search(TOAST_RE, d["t"]) and d["t"] != "行动力"
              and not (modes and re.search(r"行动力耗尽|未抵达|强制触发|追猎", d["t"]))]
    if toasts:                                           # top-right notices (several lines join into one sentence)
        hud.append("(右上提示: " + "".join(d["t"] for d in sorted(toasts, key=lambda d: (d["y"], d["x"]))) + ")")
    if any(d["t"] == "超载" and d["y"] > 660 and 560 < _cx(d) < 720 for d in words):
        hud.append("零件箱超载(要先丢零件才能移动)")
    card = [d for d in words if d["x"] >= 880 and _cy(d) >= 625 and CJK.search(d["t"]) and d["t"] not in ("干员", "编队")]
    uses = next((re.search(r"剩余(\d+)次", d["t"]) for d in card if "剩余" in d["t"]), None)
    if uses and not modes:                               # a panel's last visible row need not be equipped
        desc = "".join(d["t"] for d in sorted(card, key=lambda d: (d["y"], d["x"])) if "剩余" not in d["t"])
        hud.append(f"已装载加工品(剩余{uses.group(1)}次): {desc}")
    ap = None
    floor_no = next((k for n, k in ROGUE_FLOOR_NO.items() if title and n in title[0]), None)
    if modes:
        hud.append("移动方式面板开着")
    # A clipped movement notice can expose a convincing '1' from its
    # information icon while hiding both AP and the equipped item.
    move_notice = any(re.search(r"已切换|已卸下|徒步跋涉模式|已损毁", d["t"]) for d in toasts)
    if on_map and not modes and not move_notice and not has("已切换移动方式"):
        ap = first(words, (1100, 100, 90, 75), r"^\d{1,2}$")
        if not ap:                                         # big stylised digit: recognise the fixed box directly
            raw = re.sub(r"\D", "", _cached_ocr(e, frame, (1106, 102, 78, 75)).replace("O", "0").replace("o", "0"))
            ap = raw if raw and len(raw) <= 2 else None
        ap_note = ""
        try:
            shp = ap_read(frame)
        except Exception:
            shp = None
        if shp is not None:
            # the digit's shape decides when it is clear; when it is not and the OCR says something else, the
            # number is not stated at all (a wrong 1 for a 7 stops the whole route plan)
            if shp[1]:
                if ap and ap != shp[0]:
                    ap_note = f"(按数字形状认的; 文字识别读成{ap}, 不采用)"
                ap = shp[0]
            elif ap != shp[0]:
                ap_note = f"(数字没认清: 文字识别 {ap or '读不出'} / 形状像 {shp[0]}; 再 see 一次)"
                ap = None
        hud.append(f"行动力{ap or '?'}" + ap_note + ("(被节点面板挡住了)" if not ap and not ap_note and any(
            CJK.search(d["t"]) and d["x"] > 900 and 100 <= _cy(d) <= 175 and d["t"] != "行动力" for d in words) else ""))
        # icon next to the action points: white feet = walking, a coloured item icon = a 加工品 is loaded
        # (mean saturation of the bright pixels: walking <= 9, loaded >= 72 over 134 recorded map frames)
        try:
            import cv2
            hsv = cv2.cvtColor(frame[98:150, 1178:1222], cv2.COLOR_BGR2HSV)
            lit = hsv[..., 2] > 120
            sat = float(hsv[..., 1][lit].mean()) if lit.any() else 0.0
            hud.append("移动方式=徒步" if sat < 40 else "移动方式=已装载加工品(看是哪个/换: tap 1235,162 打开面板)")
        except Exception:
            pass
    if hud:
        parts.append(" ".join(hud))
    parts.extend(rogue_bottom_bar(e, frame, words))
    if hud_covered:
        parts.insert(0, "⚠顶栏被遮住(弹幕 / 水印 / 截掉了): 步骤名没读到, 顶栏的数值可能不准, 页面按底栏和主体认")
    out = [" | ".join(parts)] if parts else []
    out.extend(locals().get("box_lines") or [])           # the 实托邦 detail box, when it is open

    close = next((d for d in words if "关闭" in d["t"] and d["y"] < 160 and d["x"] < 300), None)
    if close:
        out.append(f"教程/说明弹窗: tap {_c(close)} 关闭")
        return out

    pop = rogue_popups(e, frame, words)
    if pop:
        return out + pop

    fold = next((d for d in words if (d["t"] == "收起" or re.fullmatch(r"收|收起.?|收[A-Za-z?？]{1,2}", d["t"])) and _cx(d) < 260 and _cy(d) > 660), None)
    parts_box = _box_word(words) is not None
    if fold and (not parts_box or any(d["t"] == "收起" and 300 <= _cx(d) <= 700 and _cy(d) > 660 for d in words)):
        # ---- 收藏品 list opened from the bottom bar (lies over the map — or over the 零件箱 page, whose own 收起
        # then stands further right)
        # (an item text like 薄行囊 "零件箱容量+4" must not look like the 零件箱 panel's own header)
        return out + rogue_collectibles(e, frame, words, fold)

    if has("干员特别招募"):                              # ---- 险路尽头 召集同伴: recruit with a stored ticket
        go = next((d for d in words if d["t"] == "去招募"), None)
        leave = next((d for d in words if d["t"] == "离开" and d["x"] > 1100), None)
        btns = (f"去招募@{_c(go)}" if go else "") + (f" | 离开@{_c(leave)}" if leave else "")
        if has("暂无可用的招募券"):
            out.append("干员特别招募: 没有留存的招募券 | " + btns)
            return out
        tickets = []
        for t in sorted((d for d in words if d["t"].endswith("招募券") and d["x"] > 330 and d["y"] < 520), key=lambda d: (d["y"] // 60, d["x"])):
            desc = next((w["t"] for w in words if "招募一个" in w["t"] and abs(_cx(w) - _cx(t)) < 120 and 10 <= _cy(w) - _cy(t) <= 50), "")
            same = next((w["t"] for w in words if "同类干员" in w["t"] and -60 <= _cy(w) - _cy(t) <= 0 and abs(_cx(w) - _cx(t)) < 200), "")
            tickets.append(f"{t['t']}@{_c(t)}" + (f"({same})" if same else ""))
        out.append("干员特别招募(用留存的券): " + (" | ".join(tickets) or "?") + " | 先点一张券, 再点 " + btns + " → 进招募页")
        return out

    if has("从右侧选择一名干员前往探索") or (has("干员列表") and (has("可被调遣") or has("以上干员")
                                                       or (has("先行一步") and has("上一步")))):   # ---- 先行一步: send someone ahead
        grid = " ".join(f"{730 + int(c * 111.5)},{224 + r * 110}" for r in range(2) for c in range(5))
        prev = next((d for d in words if d["t"] == "上一步"), None)
        ok = next((d for d in words if (d["t"] in ("请选择", "确认", "确定") or re.search(r"另辟|蹊径", d["t"]))
                   and d["x"] > 900 and _cy(d) > 540), None)
        line = ("先行一步: 派一名干员前往探索(下一层带着收获回来) | 干员头像(没有名字, 从左到右从上到下): " + grid
                + " (空格子点了没反应) | 点头像后右下按钮变成确认: " + (f"@{_c(ok)}" if ok else "1050,587")
                + (f" | 上一步@{_c(prev)}" if prev else ""))
        sent = next((re.search(r"干员(.{1,12}?)将会在本区域", d["t"]) for d in words if "将会在本区域" in d["t"]), None)
        if sent:                                         # one is picked: the page says who
            line += f" | 已选中 {sent.group(1)}(页面左下那句话里写的): 确认派出" + (f"@{_c(ok)}" if ok else "@1050,587")
        out.append(line + forward_extra(e, frame, words, ok))
        return out

    # ---- 「是否消耗4源石锭，刷新商品？ (剩余27) 本商店还可以刷新4次  取消 / 确定」 — the band over a shop / hire page after
    # tapping 刷新 (live 11-11 16:25).  The page under it is dimmed and half covered: do not describe it as the shop.
    ask = next((d for d in words if re.search(r"是否消耗\s*\d+\s*源石锭", d["t"]) and 200 <= _cy(d) <= 330), None)
    yes = next((d for d in words if d["t"] in ("确定", "确认") and 420 <= _cy(d) <= 560 and d["x"] > 640), None)
    no = next((d for d in words if d["t"] == "取消" and 420 <= _cy(d) <= 560 and d["x"] < 640), None)
    if ask is not None and (yes or no):
        cost = int(re.search(r"消耗\s*(\d+)", ask["t"]).group(1))
        left = next((int(m.group(1)) for d in words for m in [re.search(r"剩余\s*(\d+)", d["t"])] if m and 340 <= _cy(d) <= 420), None)
        more = next((int(m.group(1)) for d in words for m in [re.search(r"还可以刷新\s*(\d+)\s*次", d["t"])] if m), None)
        what = "刷新商品" if "商品" in ask["t"] else re.sub(r"^.*源石锭[，, ]*", "", ask["t"]).rstrip("？?") or "刷新"
        out.append(f"刷新商品确认弹窗: 花费{cost}源石锭{what}"
                   + (f" (现有{left}锭, 确定后剩{left - cost}锭)" if left is not None else "")
                   + (f" | 本商店还可以刷新{more}次" if more is not None else "")
                   + f" | 确定@{_c(yes) if yes else '1017,484'} | 取消@{_c(no) if no else '364,484'}"
                   + " | 想刷新点 确定(扣锭并换一批商品, 不能撤销); 不想刷新点 取消(回到商店页)")
        return out

    ok_btn = next((d for d in words if d["t"] == "确认" and 280 <= _cy(d) <= 560), None)
    no_btn = next((d for d in words if d["t"] == "取消" and 280 <= _cy(d) <= 560), None)
    if ok_btn and no_btn:                                # ---- confirm popup over the map (e.g. 零件箱已满，无法进入下个节点)
        q = [d["t"] for d in sorted(words, key=lambda d: d["y"]) if CJK.search(d["t"]) and 250 <= _cy(d) <= 420 and 330 <= _cx(d) <= 950
             and d["t"] not in ("确认", "取消")]
        line = "确认弹窗: " + " ".join(q) + f" | 确认@{_c(ok_btn)} 取消@{_c(no_btn)}"
        if any("零件箱" in t and ("满" in t or "整理" in t) for t in q):
            line += " | 零件箱满了: 确认=打开零件箱丢弃零件(点物品→丢弃); 取消=先不走"
        out.append(line)
        return out

    pop = None if (has("确定要这么做") or box_open or any(d["t"] in ("丢弃", "装载零件", "卸下零件") for d in words)) \
        else item_popup(words, loose=True)
    if pop and pop[2] is None:                           # ---- an item card over the page, its ✕ hidden
        out.append(f"⚠ 物品详情弹窗盖在页面上(刚获得的东西): {pop[0]}: {pop[1]} | 先关掉它: tap 645,548(✕; 这次没读到 ✕ 字样, "
                   "按固定位置) — 它挡住了下面的页面, 关掉再 see")
        return out
    if on_map:                                           # ---- map: node labels are text under each icon
        if modes:
            out.extend(rogue_move_modes(e, frame, words))
        go = next((d for d in words if "前往" in d["t"] and d["x"] > 1000), None)
        panel = bool(go or has("敌方情报") or any("无法抵达" in d["t"] and d["x"] > 900 for d in words))
        # A clipped notification covers AP but leaves the right-hand
        # columns visible. Don't cut away the rest of those columns.
        limit_x = 870 if modes else (820 if panel else (930 if has("已切换移动方式") else MAP_RIGHT))
        if panel and any("实托邦影响" in d["t"] and d["x"] > 780 for d in words):
            # the 实托邦 box in the node panel has a white glow reaching left to x~775: the lines under it cannot
            # be told from the glow (rogue5/088: the whole x=777 column read as unconnected)
            limit_x = 760
        nodes = [d for d in words if 79 <= d["x"] and d["x"] + d["w"] <= limit_x and 180 <= d["y"] <= 600
                 and CJK.search(d["t"]) and len(d["t"]) <= 7 and not ROGUE_NOT_NODE.search(d["t"]) and _is_node_name(d["t"])]
        notes = [d for d in words if 180 <= _cy(d) <= 610 and _cx(d) < 760 and d["x"] + d["w"] < 880   # left of the node panel
                 and CJK.search(d["t"]) and not _is_node_name(d["t"])
                 and (len(d["t"]) >= 10 or re.search(r"归队|获得|带回|离队|到期|损毁|触发", d["t"]))]
        notes += [d for d in words if d not in notes and CJK.search(d["t"]) and len(d["t"]) >= 3 and _cx(d) < 880
                  and not _is_node_name(d["t"])                 # the short last line of a notice (“1老妈妈的融雪”)
                  and any(re.search(r"带回|获得", n["t"]) and n["t"].endswith(("，", ",", "、")) and 12 <= _cy(d) - _cy(n) <= 34
                          and (abs(d["x"] - n["x"]) <= 60 or abs(_cx(d) - _cx(n)) <= 60) for n in notes)]
        if notes or utopia_hint:                         # sentences over the map (e.g. 干员机械师打破了认知边界，带回了…)
            out.append("画面提示: " + " ".join(([utopia_hint] if utopia_hint else [])
                                              + [d["t"] for d in sorted(notes, key=lambda d: (d["y"] // 14, d["x"]))]))
        geometry = _map_readout(e, frame, words, limit_x, floor_no, ap, panel or bool(modes),
                                bool(utopia_hint and not modes and floor_name != _CAVE_FLOOR))
        if geometry is not None:
            out.extend(geometry)
        elif nodes:
            out.append("地图节点(没找到当前位置标记, 只有名字和坐标): "
                       + " ".join(f"{fix_node(d['t'])}@{d['x'] + d['w'] // 2},{d['y'] + d['h'] // 2 - 30}" for d in sorted(nodes, key=lambda d: (d["y"] // 40, d["x"])))
                       + " | 小人在移动动画中(半透明)时也会这样: 等 1 秒再 see; 小人不在画面里: tap 55,515 (定位按钮) 再 see")
        if geometry is None and not nodes and not modes and not panel:
            out.append("地图画面没读出节点(过场 / 小人移动动画 / 提示条盖着): 等 1 秒再 see")
        blocked = next((d for d in words if "无法抵达" in d["t"] and d["x"] > 900), None)
        if go or has("敌方情报") or blocked:
            is_toast = lambda t: re.search(TOAST_RE + "|已满", t)
            kind = [d["t"] for d in words_in(words, (900, 105, 200, 35)) if CJK.search(d["t"]) and not is_toast(d["t"])]
            name = [d["t"] for d in words_in(words, (900, 135, 300, 45)) if CJK.search(d["t"]) and not is_toast(d["t"])]
            cost = first(words, (1080, 535, 80, 40), r"-?\d+")
            if go and not cost:                            # "-2 步行前往": the cost is glued to the button text
                m = re.match(r"\s*(-?\d+)", go["t"])
                cost = m.group(1) if m else None
            if name:
                remember_stage(e, name[0], kind[0] if kind else "")
            skip = {d["t"] for d in words_in(words, (900, 105, 300, 75))}
            node_names = _rogue_names()[1]
            # the 实托邦 box inside the panel: 「激进“储藏室” 中期 / 本节点受到实托邦影响 / effect / 方针 / 破坏…理想源…」
            utopia = None
            mark = next((d for d in words if "实托邦影响" in d["t"] and d["x"] > 780 and "本节点" in d["t"]), None)
            if mark is not None:
                box = [d for d in words if d["x"] > 780 and mark["y"] - 62 <= d["y"] <= mark["y"] + 150]
                head = sorted((d for d in box if mark["y"] - 62 <= d["y"] < mark["y"] - 12), key=lambda d: d["x"])
                head_t = "".join(d["t"] for d in head)
                data = rogue_weather_data()
                utopia = {"name": _weather_name(head_t), "stage": next((k for k in data["stage"] if k in head_t), None),
                          "policy": next((k for k in data["sub"] if k in head_t), None)}
                if utopia["name"]:
                    remember_weather(e, floor_name, src="节点面板", **utopia)
                skip |= {d["t"] for d in box}
            desc_bottom = (mark["y"] - 70) if mark is not None else 510
            # only the button ends with 前往 (descriptions like “前往后，将传送至…” keep it); map labels cut off by the
            # panel's left edge ("未知的") are prefixes of node names
            desc = "".join(d["t"] for d in sorted(words_in(words, (860, 180, 420, 330)), key=lambda d: (d["y"] // 12, d["x"]))
                           if CJK.search(d["t"]) and not d["t"].endswith("前往") and d["t"] not in skip and d["y"] < desc_bottom
                           and d["t"] not in ("敌方情报", "无法抵达", "行动力", "地图")
                           and not any(n.startswith(d["t"]) for n in node_names))
            if name[:1] == ["搏杀"]:
                desc = re.sub(r"选择对手[讲进]行战斗[，,][牛失]败不会扣除目标生命值",
                              "选择对手进行战斗，失败不会扣除目标生命值", desc)
            line = "已选节点: " + "·".join(kind[:1] + [fix_node(n) for n in name[:1]]) + (f" — {desc[:150]}" if desc else "")
            if go:
                label = re.sub(r"^\s*-?\d+\s*", "", go["t"])
                line += f" | {label}(行动力{cost or '?'})@{_c(go)}"
            elif blocked:
                line += " | 无法抵达(没有连通的路, 或需要加工品)"
            intel = has("敌方情报")
            if intel:
                line += f" | 敌方情报@{_c(intel)}"
            if go and "出发" in go["t"]:
                # not a move: the fight an event option led to (思乡心切 → 赶跑它 → 强行驱赶 → 作战·陌生旅伴, live 11-12
                # 09:04), waiting on the node you are standing on.  Say it first, in plain words.
                out.append("⚠当前节点有一场事件带出来的战斗还没打: " + "·".join(kind[:1] + [fix_node(n) for n in name[:1]])
                           + f" | 出发前往@{_c(go)} (点它进编队 / 战斗; 不是移动, 不耗行动力)"
                           + (f" | 敌方情报@{_c(intel)}" if intel else ""))
            out.append(line + " | 点别的节点可改选")
            if utopia is not None:
                note = "" if floor_name == _CAVE_FLOOR else " | 破坏区域内的理想源节点后消除 (理想源=周围有触手/波纹的红色紧急节点)"
                out.append("⚠这个节点在实托邦范围内: " + (weather_text(utopia) or "种类没读清") + note)
            if name and name[0] in _battle_data()["stages"]:
                out.append(stage_brief(name[0], kind[0] if kind else ""))
        return out

    head = next((d for d in words if d["t"].startswith("是否") and 400 <= _cy(d) <= 470 and d["x"] > 440), None)
    row = sorted((d for d in words if head and abs(_cy(d) - _cy(head)) < 14 and d["x"] > 440), key=lambda d: d["x"])
    ask_t = "".join(d["t"] for d in row)                 # the question is sometimes split around the 源石锭 icon
    if head and re.match(r"^是否(消耗|以)", ask_t) and ("购买" in ask_t or "出售" in ask_t):   # ---- buy / sell confirm dialog
        verb = "购买" if "购买" in ask_t else "出售"
        ok = next((d for d in words if d["t"] == "确认" + verb), None)
        no = next((d for d in words if d["t"] == "算了"), None)
        # the title is the LEFT word of the top line; the note at its right (队伍中已有0名同类干员 / …可以生效) is not
        # the item (live 11-11: a 医疗招募券 came out as “队伍中已有0名同类干员” and the pilot backed out of the buy)
        titles = sorted((d for d in words if d["x"] >= 440 and 160 <= _cy(d) <= 195 and CJK.search(d["t"])
                         and not re.search(r"可以生效|同类干员|已有\d", d["t"])), key=lambda d: d["x"])
        asked = re.search(r"(?:购买|出售)(.{2,14}?)[？?]?$", ask_t)
        asked = asked.group(1) if asked else ""
        item = fix_item(titles[0]["t"]) if titles else (fix_item(asked) if asked else "?")
        if asked and titles and fix_item(asked) != item and len(asked) >= 2 and asked in "".join(d["t"] for d in titles):
            item = fix_item(asked)
        desc = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"])) if d["x"] >= 600 and 225 <= _cy(d) <= 330
                       and CJK.search(d["t"]))
        note = next((d["t"] for d in words if re.search(r"可以生效|同类干员", d["t"]) and d["x"] > 800 and _cy(d) < 200), "")
        # the price follows a teal 源石锭 icon that OCR may read as a digit: read only the white glyphs
        x0, x1 = row[0]["x"], row[-1]["x"] + row[-1]["w"]
        roi = (x0, head["y"] - 4, x1 - x0, head["h"] + 8)
        price = _trade_teal_amount(e, frame, ask_t, verb, *roi)
        if price is None:
            price = _trade_amount(ask_t, verb, _white_digits(e, frame, *roi))
        out.append(f"{verb}确认弹窗: {item}" + (f"({desc})" if desc else "") + (f" [{note}]" if note else "")
                   + (f" {'花费' if verb == '购买' else '卖得'}{price}锭" if price else "")
                   + (f" | 确认{verb}@{_c(ok)}" if ok else "") + (f" | 算了@{_c(no)}" if no else ""))
        return out

    if has("前瞻性投资系统") and not has("价格") and any(has(k) for k in ("投资入口", "余额提取", "确认提取", "确认投资")):
        out.extend(rogue_invest(e, frame, words))         # ---- 前瞻性投资系统 (古怪商人坎诺特 event)
        return out

    grow_ok = next((d for d in words if d["t"] == "确认培育"), None)
    if grow_ok:                                          # ---- 机械师的园圃: how many seeds to plant
        hint = "".join(d["t"] for d in words if "种子" in d["t"] and "可能" in d["t"])
        stock = next((m.group(1) for d in words for m in [re.search(r"库存[：:]?\s*(\d+)", d["t"])] if m), None)
        btn = lambda t: next((f"{t}@{_c(d)}" for d in words if d["t"] == t), "")
        qty = first(words, (780, 388, 80, 42), r"^\d+$")    # dark digit in the white box between − and +
        if not qty:
            raw = re.sub(r"\D", "", _cached_ocr(e, frame, (790, 390, 60, 36)).translate(_DIGIT_LOOKALIKE))
            qty = raw or "?"
        no = next((d for d in words if d["t"] == "算了"), None)
        out.append(f"种子培育: {hint} | 数量={qty}" + (f" (库存{stock})" if stock else "") + " | " + " ".join(x for x in (btn("最少"), btn("最多")) if x)
                   + " | 减一 tap 738,408 / 加一 tap 886,408" + f" | 确认培育@{_c(grow_ok)}" + (f" | 算了@{_c(no)}" if no else ""))
        return out

    # the capacity label sits in the left panel; the same words also appear in card texts (e.g. the 空间租赁 support card)
    box = _box_word(words)
    drop = next((d for d in words if d["t"] == "丢弃" and 440 <= _cy(d) <= 560), None)
    load_btn = next((d for d in words if re.fullmatch(r"(装载|卸下)零件", d["t"]) and drop and abs(_cy(d) - _cy(drop)) <= 25), None)
    if drop and not box and not load_btn and any(d["t"] in ("自然物", "加工品", "概念体", "种子") and 150 <= _cy(d) <= 230 and 330 <= d["x"] <= 520
                                                  for d in words) and has("收起"):
        box = drop                                       # (a 自然物's card: 丢弃 is its only button; the page label unread)
    card_kind = next((d for d in words if d["t"] in ("自然物", "加工品", "概念体", "种子") and 160 <= _cy(d) <= 220 and 330 <= d["x"] <= 520), None)
    card_name = next((d for d in words if CJK.search(d["t"]) and 240 <= _cy(d) <= 290 and 450 <= _cx(d) <= 800 and d["h"] >= 18), None)
    if box and not drop and card_kind and card_name:     # ---- the detail card is fading in: its buttons are not drawn yet
        desc = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"], d["x"])) if 300 <= _cy(d) <= 370 and 450 <= _cx(d) <= 800 and CJK.search(d["t"]))
        out.append(f"零件详情: {fix_item(card_name['t'])}({card_kind['t']})" + (f": {desc}" if desc else "")
                   + " | 丢弃 / 装载零件 按钮还没出现(卡片在淡入): 等 0.5 秒再 see"
                   + next((" | " + m.group(0) for d in words if 230 <= _cy(d) <= 290 and d["x"] > 760 for m in [re.search(r"剩余\d+次", d["t"])] if m), "")
                   + (" | ⚠零件箱超载: 要丢到上限以内才能移动" if has("无法移动") or has("进行丢弃") else ""))
        return out
    if (box or load_btn) and drop:                       # ---- one part opened from the 零件箱: detail card with 丢弃
        kind = next((d["t"] for d in words if d["t"] in ("自然物", "加工品", "概念体", "种子") and 160 <= _cy(d) <= 220), "")
        name = next((d for d in words if CJK.search(d["t"]) and 240 <= _cy(d) <= 290 and 450 <= _cx(d) <= 800 and d["h"] >= 18), None)
        desc = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"], d["x"])) if 300 <= _cy(d) <= 370 and 450 <= _cx(d) <= 800 and CJK.search(d["t"]))
        val = _part_digits(e, frame, 415, 392, 60, 34)
        out.append(f"零件详情: {fix_item(name['t']) if name else '?'}" + (f"({kind}{' 估价' + val if val else ''})" if kind or val else "")
                   + (f": {desc}" if desc else "") + f" | 丢弃@{_c(drop)}(丢掉这一件) | 换一件: tap 205,564 / tap 1060,564 | 关闭: tap 640,640(空白)"
                   + (f" | {load_btn['t']}@{_c(load_btn)}" if load_btn else "")
                   + parts_over_note(words)
                   + next((" | " + m.group(0) for d in words if 230 <= _cy(d) <= 290 and d["x"] > 760 for m in [re.search(r"剩余\d+次", d["t"])] if m), ""))
        return out
    if box:                                              # ---- 零件箱 (parts inventory, opened from the bottom bar)
        pg = rogue_parts_page(e, frame, words)
        items = [f"{it['name']}" + (f"(估价{it['value']})" if it["value"] else "") + (f": {it['desc']}" if it["desc"] else "") + f"@{it['x']},{it['y']}"
                 for it in pg["items"]]
        sort = " ".join(f"{d['t']}@{_c(d)}" for d in words if d["t"] in ("类型", "估价") and d["y"] < 130)
        fold = has("收起")
        have, cap = pg["have"], pg["cap"]
        out.append(f"零件箱{' ' + str(have) + '/' + str(cap) if have is not None else ''}: " + (" | ".join(items) if items else "空")
                   + (f" | 空格{pg['empty']}" if pg["empty"] else "") + (f" | 排序: {sort}" if sort else "")
                   + (f" | 关闭: 收起@{_c(fold)}" if fold else "") + " | 多于6件在右边: swipe 1000,400 450,400 再 see"
                   + "".join(f" | 装载中: {it['name']}" for it in pg["items"] if it.get("loaded"))
                   + (" | 装载中的那件名字没露出来(卡片被卷到画面外, 只看到“装载中”角标): 把列表拖回去再 see" if pg.get("badge_lost") else ""))
        gone_n = sum(1 for d in words if "零件已丢弃" in d["t"] and d["x"] > 850 and d["y"] < 330)
        if gone_n:
            out.append(f"右上提示: 零件已丢弃×{gone_n}(刚丢掉的)")
        if has("零件数量过多") or (have is not None and have > cap):
            extra = have - cap if have is not None and have > cap else 1
            out.append(f"⚠ 零件超载: 还要丢弃 {extra} 件才能移动 | 丢弃: tap 物品坐标 → tap 丢弃 → (有确认就 tap 确认)")
        out.extend(parts_summary_lines(pg["items"], have, page=True))
        return out

    hire = next((d for d in words if d["t"] == "雇佣"), None)
    if hire and (has("应急雇佣") or has("剩余")):          # ---- 应急雇佣 (佩德洛): hire a temporary operator for one battle
        left = next((d["t"] for d in words if "剩余" in d["t"] and abs(_cy(d) - _cy(hire)) < 15), "")
        npc = next((d["t"] for d in words if d["x"] < 300 and 470 <= _cy(d) <= 510 and CJK.search(d["t"])), "")
        cards, cheap = [], []
        for n in words:
            cx, cy = _cx(n), _cy(n)
            if not (700 <= cx <= 1250 and 150 <= cy <= 650) or n["h"] < 16 or n is hire or "同类干员" in n["t"] or "剩余" in n["t"] \
                    or n["t"] in ("离开", "刷新") or "离开" in n["t"] \
                    or not (CJK.search(n["t"]) or re.fullmatch(r"[A-Z][A-Za-z'\- ]*", n["t"])):
                continue
            right = n["x"] + n["w"]                       # names are right-aligned at the top of each card
            have = _hire_class_note(words, right, cy)
            if not any(re.fullmatch(r"\d{1,2}", d["t"]) and -60 <= _cx(d) - right <= 10 and 40 <= _cy(d) - cy <= 80 for d in words) \
                    and not any(re.fullmatch(r"\d{2}", d["t"]) and -340 <= _cx(d) - right <= -250 and 40 <= _cy(d) - cy <= 80 for d in words) \
                    and cy < 600 and not (cy >= 440 and have and n["t"] in oper_names(e)):
                continue                                  # no price / level under it: not a card title
            price = _white_digits(e, frame, right - 34, int(cy) + 47, 44, 38) if cy < 600 else ""
            cards.append((cy // 60, cx, f"{intro_name(e, n['t']) if CJK.search(n['t']) else fix_latin_oper(e, n['t'])} "
                          + (f"{price}锭" if price else ("价格在下方(上滑)" if cy >= 600 else ("价格被遮住(上滑)" if cy >= 440 else "价格?")))
                          + f"@{_c(n)}" + (f"({have})" if have else "")))
            if price and ingot and int(price) <= int(ingot):
                cheap.append(n["t"])
        rf = next((d for d in words if d["t"] == "刷新"), None)
        rcost = first(words, (rf["x"] - 40, rf["y"] - 50, 120, 45), r"\d+") if rf else None
        lv = next((d for d in words if d["t"] == "离开"), None)
        lv2 = next((d for d in words if "确认离开" in d["t"] and d["x"] > 1000), None)
        out.append(f"应急雇佣{'(' + npc + ')' if npc else ''}{' ' + left if left else ''}: " + " | ".join(c[2] for c in sorted(cards)))
        out.append((f"买得起: {' '.join(cheap)} | " if ingot else "") + f"先点干员卡, 再点 雇佣@{_c(hire)}"
                   + (f" | 刷新{'(花费' + rcost + '锭)' if rcost else ''}@{_c(rf)}" if rf else "") + (f" | 离开@{_c(lv)}" if lv else "")
                   + " | 雇来的干员只协助一场作战"
                   + (f" | 确认离开@{_c(lv2)} (已经点过一次 离开: 再点这个才真的离开; 不想走就点别的地方, 比如一张干员卡)" if lv2 else ""))
        return out

    bsell = next((d for d in words if d["t"].endswith("确认出售") and len(d["t"]) <= 10 and _cy(d) > 570), None)
    if bsell and has("重置") and has("价格"):             # ---- 批量出售: pick several, sell them in one go
        try:
            out.extend(rogue_batch_sell(e, frame, words, bsell))
            return out
        except Exception as ex:
            out.append(f"(批量出售页出错: {type(ex).__name__}: {ex})")
    # (离开 can be hidden under a top-right toast's icon: 刷新 / 试探性碰碰商品 also mark the shop)
    if (has("价格") or has("批量出售") or has("园圃") or has("投资系统")) \
            and (has("离开") or has("售卖") or has("购买") or has("刷新") or has("试探性碰碰商品") or has("开始培育")
                 or any(re.fullmatch(r"离.", d["t"]) and d["x"] > 1150 and 515 <= _cy(d) <= 580 for d in words)):
        # ---- shop (诡意行商 / 秘境行商·机械师的园圃); a sell page with nothing left has no 价格 label at all
        pop = item_popup(words)
        if pop:
            out.append(f"⚠ 物品详情弹窗盖在页面上(刚获得的东西): {pop[0]}: {pop[1]} | 先关掉它: tap {pop[2][0]},{pop[2][1]}(✕) — "
                       "它挡住了下面的一部分内容, 关掉再 see")
        out.extend(rogue_shop(e, frame, words))
        return out

    over = has("零件箱已超载")
    either = next((d for d in words if d["t"] == "或是" and 560 <= _cx(d) <= 720 and 280 <= _cy(d) <= 370), None)
    if either:                                           # ---- "A 或是 B": pick ONE reward (boss / event / 抉择)
        btns = sorted((d for d in words if d["t"] in ("收下", "获得", "选择") and 480 <= _cy(d) <= 560), key=lambda d: d["x"])
        rows_b = []                                       # the card's buttons: one row, centred on 或是
        for b in sorted(btns, key=lambda d: d["y"]):
            if rows_b and _cy(b) - _cy(rows_b[-1][-1]) <= 14:
                rows_b[-1].append(b)
            else:
                rows_b.append([b])
        centred = [r for r in rows_b if len(r) >= 2 and abs(sum(_cx(b) for b in r) / len(r) - _cx(either)) <= 60]
        if centred and len(rows_b) > 1:
            btns = sorted(centred[0], key=lambda d: d["x"])
        cards = []
        for b in btns:
            col = [d for d in words if abs(_cx(d) - _cx(b)) < 150 and d is not b and d is not either]
            kind = next((d["t"] for d in col if d["t"] in ("加工品", "自然物", "概念体", "种子", "收藏品") and _cy(d) < 140), "")
            name = next((d for d in col if 300 <= _cy(d) <= 340 and CJK.search(d["t"])), None)
            desc = "".join(d["t"] for d in sorted(col, key=lambda d: (d["y"] // 12, d["x"])) if 345 <= _cy(d) <= 470
                           and (CJK.search(d["t"]) or re.search(r"\d", d["t"])))
            cards.append(f"{fix_item(name['t']) if name else '?'}" + (f"({kind})" if kind else "") + (f": {desc}" if desc else "")
                         + f" → {b['t']}@{_c(b)}")
        leave = has("直接离开")
        out.append(f"{len(cards)}选1(只能拿一个): " + " 或 ".join(cards) + _leave_note(words, leave)
                   + " | 点想要那张卡下面的按钮")
        if over:
            out.append("⚠ 零件箱已超载: 拿完后点底栏零件箱, 点一件物品 → 丢弃, 降到上限内才能移动")
        return out
    takes = sorted((d for d in words if d["t"] in ("收下", "选择") and 500 <= _cy(d) <= 580), key=lambda d: d["x"])
    if takes:                                            # ---- drops after a battle / event ("抉择" cards have 选择)
        items = []
        for t in takes:
            tx = t["x"] + t["w"] // 2
            col = [d for d in words if abs(d["x"] + d["w"] / 2 - tx) < 110 and 330 <= d["y"] + d["h"] / 2 <= 510]
            label = " ".join(fix_item(d["t"]) for d in sorted(col, key=lambda d: d["y"]))
            items.append(f"{label} → {t['t']}@{_c(t)}" + (" (打开N选1的零件页)" if t["t"] == "选择" else ""))
        leave = has("直接离开")
        out.append("战利品: " + " | ".join(items) + _leave_note(words, leave)
                   + " | 每领一个列表会左移, 用 `while 收下 tap 收下` 一次收完")
        if over:
            out.append("⚠ 零件箱已超载: 领完后点底栏零件箱, 点一件物品 → 丢弃, 降到上限内才能移动")
        return out
    if has("已领取所有奖励"):
        out.append("战利品已全部领取 | 继续: tap 640,518 (✓)"
                   + (" | ⚠ 零件箱已超载: 点底栏零件箱, 点一件物品 → 丢弃, 降到上限内才能移动" if over else ""))
        return out

    if has("成功通过") or has("本次作战"):                 # ---- battle result
        gains = [d["t"] for d in words if re.search(r"希望上限|目标生命|护盾", d["t"]) and re.search(r"[+＋]\d", d["t"])]
        okw = has("成功通过")                              # the stage name stands right over 成功通过 (any layout scale)
        stage = [d["t"] for d in sorted(words, key=lambda d: -d["y"]) if okw and d["x"] < 330 and 45 <= _cy(okw) - _cy(d) <= 110
                 and CJK.search(d["t"]) and d["t"] != "作战"] \
            or [d["t"] for d in words_in(words, (40, 440, 320, 60)) if CJK.search(d["t"]) and d["t"] != "作战"]
        if stage:
            remember_stage(e, stage[0])
        detail = " ".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 14, d["x"])) if d["x"] >= 780 and 200 <= _cy(d) <= 430
                          and ((d.get("s", 1.) >= .70 and CJK.search(d["t"])) or re.search(r"[+＋-]?\d", d["t"]))
                          and d["t"] != "本次作战")
        out.append("作战结算" + (f" 关卡={stage[0]}" if stage else "") + ("(成功通过)" if has("成功通过") else "")
                   + (": " + " ".join(gains) if gains else "") + (f" | 本次作战: {detail}" if detail else "") + " | 点空白继续: tap 640,600")
        vals = result_values(e, frame, words)
        if vals:
            out.append(vals)
        card = item_popup(words)
        if card:                                         # (探测先锋 handed out right on the result page)
            out.append(f"⚠ 物品详情弹窗盖在结算页上(刚获得的东西): {card[0]}: {card[1]} | 先关掉它: tap {card[2][0]},{card[2][1]}(✕)")
        notes = [d for d in words if 160 <= d["y"] < 400 and d["x"] > 850 and re.search(TOAST_RE, d["t"]) and len(d["t"]) <= 20]
        if notes:                                        # top-right notices on the result page (加工品 broke, 雇佣 ended …)
            out.append("结算页右上提示: " + " | ".join(d["t"] for d in sorted(notes, key=lambda d: (d["y"], d["x"]))))
        return out

    # a voucher card's title is just its name ("狙击招募券"); "你有1张招募券" is an event option's note (险路尽头)
    vouchers = sorted((d for d in words if d["t"].endswith("招募券") and d["y"] < 400 and len(d["t"]) <= 7
                       and not any(k in d["t"] for k in ("你有", "留存", "张"))), key=lambda d: d["x"])
    if vouchers:                                         # ---- initial recruit vouchers
        btns = [d for d in words if d["t"] == "招募" and 480 <= d["y"] + d["h"] / 2 <= 560]
        done = [d["t"] for d in words if 470 <= d["y"] + d["h"] / 2 <= 510 and CJK.search(d["t"]) and d["t"] != "招募"]
        items = []
        for v in vouchers:
            vx = v["x"] + v["w"] // 2
            b = next((b for b in btns if abs(b["x"] + b["w"] / 2 - vx) < 80), None)
            what = next((d["t"] for d in words if "招募一个" in d["t"] and abs(_cx(d) - vx) < 130), "")
            same = next((d["t"] for d in words if "同类干员" in d["t"] and abs(_cx(d) - vx) < 200 and _cy(d) < _cy(v) + 10), "")
            items.append(f"{v['t']}" + (f"({what})" if what else "") + (f"[{same}]" if same else "") + ": " + (f"招募@{_c(b)}" if b else "已用"))
        out.append("招募券: " + " | ".join(items) + (f" | 已招募: {' '.join(done)}" if done else ""))
        return out
    enter = has("沉沦于树海")
    if enter:                                            # the recruited team stands in a row (names at y~495)
        team = [intro_name(e, d["t"]) for d in sorted(words, key=lambda d: d["x"]) if 470 <= _cy(d) <= 520 and d["x"] < 1000
                and CJK.search(d["t"]) and d["h"] >= 14]
        out.append("招募完成" + (f"(队伍: {' '.join(team)})" if team else "") + f", 进入探索: tap {_c(enter)}"
                   + f" | 进入探索: 沉沦于树海@{_c(enter)}")
        return out

    chase = next((d for d in words if d["t"] == "追猎" and d["x"] < 480 and 440 <= _cy(d) <= 530), None)
    go_w = next((d for d in words if re.fullmatch(r"出发前[往行住]?", d["t"]) and d["x"] > 1000 and d["y"] > 480), None)
    if chase and (go_w or has("敌方情报")) and (has("耗尽") or has("追上")):
        # ---- 追猎: out of 行动力, the hunters caught up -> one forced fight (its panel on the right, 出发前往 below)
        kind_w = next((d for d in words if d["x"] > 900 and 100 <= _cy(d) <= 140 and CJK.search(d["t"]) and len(d["t"]) <= 8), None)
        name_w = next((d for d in words if d["x"] > 900 and 132 <= _cy(d) <= 172 and CJK.search(d["t"]) and len(d["t"]) <= 10
                       and d is not kind_w), None)
        intel = next((d for d in words if d["t"] == "敌方情报"), None)
        mapb = next((d for d in words if d["t"] == "地图" and d["x"] > 900), None)
        out.append("追猎(行动力耗尽, 被追上了): 必须打一场特殊战斗 — " + (kind_w["t"] if kind_w else "?") + "·" + (name_w["t"] if name_w else "?")
                   + (f" | 出发前往@{_c(go_w)}(进编队 / 战斗; 没有别的选项)" if go_w else " | “出发前往”还没出现(页面在淡入): 等 1 秒再 see")
                   + (f" | 敌方情报@{_c(intel)}" if intel else "") + (f" | 地图@{_c(mapb)}" if mapb else ""))
        return out
    caught = next((d for d in words if "耗尽了所有行动力" in d["t"] and 300 <= _cx(d) <= 980), None)
    flee = next((d for d in words if re.fullmatch(r"无?.?可逃|无路可.?", d["t"]) and 520 <= _cx(d) <= 780 and _cy(d) > _cy(caught) + 40), None) if caught else None
    if caught and not has("敌方情报") and not has("出发前"):   # ---- the 追猎 notice in the middle of the screen: one button
        more = next((d["t"] for d in words if 8 <= _cy(d) - _cy(caught) <= 40 and abs(_cx(d) - _cx(caught)) < 200 and CJK.search(d["t"])), "")
        out.append("追猎提示(行动力耗尽, 被追上了): " + caught["t"] + (" / " + more if more else "")
                   + (f" | 无路可逃@{_c(flee)}(只有这一个按钮; 点了之后是追猎战斗的节点面板)" if flee
                      else " | 按钮“无路可逃”没读到(在提示下方正中, 约 640,640): 等 0.5 秒再 see"))
        return out
    choice = next((d for d in words if d["t"].upper().startswith("CHOICE")), None)
    if choice is not None:                               # ---- two options left / right over a full-screen picture
        row = [d for d in words if 340 <= _cy(d) <= 425 and CJK.search(d["t"]) and len(d["t"]) >= 3]
        lw = sorted((d for d in row if _cx(d) < 520), key=lambda d: d["x"])
        rw = sorted((d for d in row if _cx(d) > 760), key=lambda d: d["x"])
        who = next((d for d in words if 530 <= _cy(d) <= 565 and 440 <= _cx(d) <= 840 and CJK.search(d["t"])), None)
        say = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"], d["x"])) if 566 <= _cy(d) <= 625 and 440 <= _cx(d) <= 840 and CJK.search(d["t"]))
        if lw or rw:
            lt, rt = "".join(d["t"] for d in lw), "".join(d["t"] for d in rw)
            cut = bool(rw) and rw[-1]["x"] + rw[-1]["w"] >= 1225
            out.append("二选一页(CHOICE; 左右各一个选项, 点哪边选哪边): "
                       + (f"左=「{lt}」@{int(_cx(lw[0])) - 60},{int(_cy(lw[0]))}" if lw else "左=(没读到)")
                       + " | " + (f"右=「{rt}」" + ("(字被画面边缘截断)" if cut else "") + f"@{int(_cx(rw[0]))},{int(_cy(rw[0]))}" if rw else "右=(没读到)")
                       + (f" | 说话的是 {who['t']}" if who else "") + (f": {say}" if say else "")
                       + " | 这是决策页(如六层商店的坎诺特: 听他的 / “请”他降价=抢店), 选之前想清楚")
            return out
    if not on_map and not rogue_on_map_screen(words):    # ---- a node's panel over a full-screen picture (no map behind it)
        kind_w = next((d for d in words if d["x"] > 880 and 105 <= _cy(d) <= 140 and re.fullmatch(r"(紧急)?作战|险路恶敌|险路尽头|狭路相逢", d["t"])), None)
        name_w = next((d for d in words if kind_w and d is not kind_w and d["x"] > 880 and 8 <= _cy(d) - _cy(kind_w) <= 45
                       and CJK.search(d["t"]) and len(d["t"]) <= 10), None)
        go_w2 = next((d for d in words if re.fullmatch(r"(出发|步行)前[往行住]?", d["t"]) and d["x"] > 1000 and d["y"] > 480), None)
        intel2 = next((d for d in words if d["t"] == "敌方情报"), None)
        if kind_w and name_w and (go_w2 or intel2) and not has("耗尽") and not has("追上"):
            desc = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"])) if d["x"] > 820 and 200 <= _cy(d) <= 300 and CJK.search(d["t"])
                           and d["t"] not in ("敌方情报", "地图"))
            mapb2 = next((d for d in words if d["t"] == "地图" and d["x"] > 900), None)
            st_name = snap_stage(name_w["t"])
            remember_stage(e, st_name)
            out.append(f"节点面板(整屏立绘, 后面没有地图): {kind_w['t']}·{st_name}"
                       + (f"(读成“{name_w['t']}”, 按关卡表改的)" if st_name != name_w["t"] else "") + (f" — {desc}" if desc else "")
                       + (f" | {'步行前往' if go_w2['t'].startswith('步行') else '出发前往'}@{_c(go_w2)}" if go_w2
                          else " | “出发前往”还没出现: 等 1 秒再 see")
                       + (f" | 敌方情报@{_c(intel2)}" if intel2 else "") + (f" | 地图@{_c(mapb2)}" if mapb2 else ""))
            return out
    if has("失与得") and has("可供交换"):
        try:
            out.extend(rogue_exchange_page(e, frame, words))
            return out
        except Exception as ex:
            out.append(f"(失与得·交换页出错: {type(ex).__name__}: {ex})")
    ev = event_title_words(words)
    if ev and _item_close(words):
        # Bright X over a dimmed event. If reading the text failed, the
        # underlying option list is still not safe to return or click.
        return out + [_detail_card(words) or "事件页被弹窗遮挡，等待读清物品说明"]
    right = sorted((d for d in words if d["x"] >= 780 and 58 <= d["y"] <= 610 and CJK.search(d["t"])
                    and not (d["y"] < 170 and d["x"] > 850 and re.search(TOAST_RE, d["t"]))), key=lambda d: d["y"])
    if ev and right and not has("确定要这么做") and not (title and title[0].startswith("选择")):   # ---- encounter (不期而遇)
        found = rogue_event_options(e, frame, _no_toasts(words))
        if found:
            ol, confirm = found
            opts = [f"选项{i + 1} {o['title']['t']}" + (f"({' '.join(o['effects'])})" if o["effects"] else "")
                    + ("(已选中)" if o["chosen"] else "") + f"@{_c(o['title'])}" for i, o in enumerate(ol)]
            shown_titles = [o["title"]["t"] for o in ol]
            if confirm:
                who = next((f"选项{i + 1} {o['title']['t']}" for i, o in enumerate(ol) if o["chosen"]), None)
                opts.append(f"已选中一个选项, 确认: tap {confirm[0]},{confirm[1]} (“确定这么做？”下方的 ✓"
                            + (f"; 这个 ✓ 确认的是 {who}" if who else "")
                            + "; 要选别的先点它的标题再重新 see: 选项会上下挪, ✓ 的坐标跟着变, 旧坐标不能用)")
        else:
            groups, cur_g = [], []
            for d in right:
                if cur_g and d["y"] - (cur_g[-1]["y"] + cur_g[-1]["h"]) > 45:
                    groups.append(cur_g)
                    cur_g = []
                cur_g.append(d)
            if cur_g:
                groups.append(cur_g)
            opts = [f"选项{i + 1} {g[0]['t']}" + (f"({' '.join(x['t'] for x in g[1:])})" if len(g) > 1 else "") + f"@{_c(g[0])}" for i, g in enumerate(groups)]
            shown_titles = [g[0]["t"] for g in groups]
        try:
            ev_name, ev_lines = event_lookup(ev[0]["t"], shown_titles)
        except Exception:
            ev_name, ev_lines = None, []
        out.append(f"不期而遇事件={ev_name or ev[0]['t']} | " + " | ".join(opts))
        try:
            cut = event_cut_hint(_no_toasts(words), ol, ev_name) if found else None
        except Exception:
            cut = None
        if cut:
            out.append(cut)
        out.extend(ev_lines)
        story = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"])) if d is not ev[0] and CJK.search(d["t"])
                        and d["y"] > ev[0]["y"] + 10 and d["x"] < 640 and d["x"] + d["w"] < 900 and d["y"] < 630)
        if story:
            out.append(f"事件描述: {story}")
        out.append("选择: `choose 2` 或 `choose 选项文字`(点选项→点确认→返回结果画面); 手动: 点选项标题, 右侧出现“确定这么做？”后点它下方的 ✓; "
                   "选项多于一屏时 swipe 1040,500 1040,250; 结果/获得物品页点空白继续"
                   + (" | 四个选项时列表比窗口高一点: 看上面 drag 1040,220 1040,560, 看下面 swipe 1040,540 1040,240; `choose 文字` 会两个方向都找"
                      if len(opts) - (1 if found and found[1] else 0) >= 4 else
                      " | 这一页的选项都在画面里, 不用滚动(三个以内时别拖列表: 实机 11-13 那样拖会把底栏的收藏品面板拉出来)"))
        return out

    if title and title[0].startswith("收获培育成果"):     # ---- run start: one harvested reward card at a time
        got = [d["t"] for d in sorted(words, key=lambda d: d["y"]) if 420 <= _cx(d) <= 860 and 320 <= _cy(d) <= 450]
        return out + [f"收获培育成果: {' '.join(got) or '?'} | 收下: ✓@640,592 (一张张点, 收完进入下一步)"]

    sure = has("确定要这么做")
    if sure or (title and title[0].startswith("选择")):  # ---- option cards (分队 / 招募组合 / 支援 ...)
        cards = [d for d in words if 395 <= d["y"] + d["h"] / 2 <= 480 and d["h"] >= 20 and CJK.search(d["t"]) and len(d["t"]) <= 8
                 and 70 <= _cx(d) <= 1215]                 # cards cut by the screen edge show half a name ("术分队")
        if sure and len(cards) == 1:
            # one title only, and it is the selected (raised) card's: the others may sit below the band (three large
            # cards on the 选择支援 page of the PC client: selected 464, the rest 514)
            low = [d for d in words if 480 < d["y"] + d["h"] / 2 <= 540 and d["h"] >= 20 and CJK.search(d["t"]) and len(d["t"]) <= 8
                   and 70 <= _cx(d) <= 1215 and abs(_cx(d) - _cx(cards[0])) >= 150
                   and not re.search(r"获得|容量|确定", d["t"])]
            if low and len({round(_cy(d) / 12) for d in low}) == 1:
                cards = cards + low
        # the selected card moves up, so its subtitle ("获得8源石锭") also falls in this band: keep the top word per card
        cards = [d for d in cards if not any(o is not d and abs(_cx(o) - _cx(d)) < 80 and 15 <= _cy(d) - _cy(o) <= 70 for o in cards)]
        if cards:
            line = "选项: " + " ".join(f"{d['t']}@{_c(d)}" for d in sorted(cards, key=lambda d: d["x"]))
            if sure:
                sx = sure["x"] + sure["w"] // 2
                chosen = min(cards, key=lambda d: abs(d["x"] + d["w"] / 2 - sx))
                mm = e.match(frame, ["BlackFlow@Roguelike@LastRewardConfirm.png"], [0.75], (max(0, sx - 160), sure["y"], 320, 130))
                cx, cy = (mm[1][0] + mm[1][2] // 2, mm[1][1] + mm[1][3] // 2) if mm else (sx, sure["y"] + sure["h"] // 2 + 48)
                line += f" | 已选中 {chosen['t']}: 确认 tap {cx},{cy} (点别的卡片可改选; 右侧还有卡片时 swipe left)"
            else:
                line += " | 先点一张卡片, 下方出现“你确定要这么做？”后再点 ✓"
            sub = "".join(d["t"] for d in words if 70 <= _cy(d) <= 125 and CJK.search(d["t"]) and len(d["t"]) >= 8)
            if sub:                                       # e.g. 你的上一次探索突破了至少两层困难，这一次可以获得更多支援
                out.append(f"页面说明: {sub}")
            descs = []
            for c in sorted(cards, key=lambda d: d["x"]):        # each card's effect text sits under its title
                txt = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"])) if 488 <= _cy(d) <= 615
                              and abs(_cx(d) - _cx(c)) < 140 and "确定要这么做" not in d["t"] and CJK.search(d["t"]))
                if txt:
                    descs.append(f"{c['t']}: {txt}")
            if descs:
                out.append(line)
                line = "卡片说明: " + " | ".join(descs)
            out.append(line)
    if len(out) <= 1:
        detail = _detail_card(words)
        if detail:
            out.append(detail)
    if len(out) <= 1:
        # still nothing: a page never recorded (11-12: the "which collectible / part do you hand over" list after
        # 失与得 / 回滚文明 → 复原藏品 / 复原零件).  Its layout is unknown, so nothing is guessed: only the words that are
        # item names in the game's table, where they are, and any button-like words.  Read-only.
        try:
            known = _rogue_names()[0]
            hits = [d for d in sorted(words, key=lambda d: (round(_cy(d) / 40), d["x"])) if 100 <= _cy(d) <= 650 and d["h"] >= 14
                    and CJK.search(d["t"]) and fix_item(d["t"]) in known]
            if hits:
                btns = [d for d in words if re.fullmatch(r"(确认|确定|取消|放弃|返回|交出|选择|确认交出|确定这么做？?|你确定要这么做？?)", d["t"])]
                nums = [d for d in words if re.fullmatch(r"\d{1,3}", d["t"]) and 100 <= _cy(d) <= 650]
                def near_num(n):                         # a small number right next to / under a name (估价?) — as read
                    c = [d for d in nums if abs(_cx(d) - _cx(n)) <= 90 and 0 <= _cy(d) - _cy(n) <= 60 and d is not n]
                    return f"(旁边的数字 {c[0]['t']})" if len(c) == 1 else ""
                out.append("没录过的页面: 画面上认得出的藏品 / 加工品名字(只按名字库列出, 布局没见过, 哪个被选中也认不出): "
                           + " | ".join(f"{fix_item(d['t'])}@{_c(d)}{near_num(d)}" for d in hits[:16])
                           + (" | 按钮字样: " + " ".join(f"{d['t']}@{_c(d)}" for d in btns) if btns else " | 没读到 确认 / 取消 字样")
                           + " | 这是不是“选要交出的藏品 / 零件”? 请在点任何东西之前 `shot` 存一张, 点选一个之后、结果页各存一张, 发给识图会话")
        except Exception:
            pass
    return out

def _learn_icons(e, frame, items):
    """items: [(name, kind, icon centre x, y)] read on this frame.  Live frames only; never raises."""
    if (getattr(e, "frozen", None) is not None or getattr(e, "dry", False)
            or os.environ.get("ARKFAST_OFFLINE") or not items):
        return
    try:
        import arkicons
        for name, kind, cx, cy in items[:12]:
            x0, y0 = int(cx) - 64, int(cy) - 64
            if x0 < 0 or y0 < 0 or x0 + 128 > frame.shape[1] or y0 + 128 > frame.shape[0]:
                continue
            arkicons.learn(name, kind, frame[y0:y0 + 128, x0:x0 + 128].copy())
    except Exception:
        pass


def _leave_note(words, leave):
    """The 直接离开 segment of a loot page.  The button does not leave at once: a small 确定离开？ box opens under it
    (✕ left, ✓ right) and only its ✓ leaves — tapping 直接离开 again does nothing (live 11-13 run 25 F4)."""
    if not leave:
        return ""
    s = f" | 都不要: 直接离开@{_c(leave)}(点了不会马上走: 它下面弹出“确定离开？”, 再点 ✓ 才离开; 重复点“直接离开”没有用)"
    q = next((d for d in words if "确定离开" in d["t"]), None)
    if q:
        s += (f" | ⚠“确定离开？”已经弹出: 确认离开(剩下的战利品不要了) ✓@{int(_cx(q) + 60)},{int(_cy(q) + 37)}"
              f" | 不走了 ✕@{int(_cx(q) - 50)},{int(_cy(q) + 37)}")
    return s


EX_X0, EX_Y0, EX_PX, EX_PY, EX_TILE = 737, 227, 109.3, 107, 104     # the tile grid of the 失与得 exchange page (live 11-13)


def _exchange_tile(frame, cx, cy):
    """Is there a tile of the exchange list centred here?  -> None or {"sel": bool, "crop"}.
    A tile is a black rounded square: its corners are black, or lit by the icon's own halo (strongly saturated);
    the fog behind an empty cell is pale and grey.  The selected tile is filled teal."""
    import numpy as np
    h = EX_TILE // 2
    cx, cy = int(round(cx)), int(round(cy))
    if cx - h < 0 or cy - h < 0:
        return None
    t = frame[cy - h:cy + h, cx - h:cx + h]
    if t.shape[:2] != (EX_TILE, EX_TILE):
        return None
    mn, mx = _channel_bounds(t)
    mn, mx = mn.astype(np.int16), mx.astype(np.int16)
    gr = t[..., 1].astype(np.int16) - t[..., 2].astype(np.int16)
    corners = [(slice(7, 17), slice(7, 17)), (slice(7, 17), slice(-17, -7)), (slice(-17, -7), slice(7, 17)), (slice(-17, -7), slice(-17, -7))]
    own = (mx < 60) | ((mx - mn) * 100 > 45 * np.maximum(mx, 1)) | (gr > 35)      # black, a halo, or the teal of the selected tile
    tile = float(np.concatenate([own[c].ravel() for c in corners]).mean())
    if tile < 0.6 or float((mx[22:-22, 22:-22] > 80).mean()) < 0.06:
        return None
    dark = float(np.concatenate([(mx[c] < 45).ravel() for c in corners[2:]]).mean())
    teal = float(np.concatenate([(gr[c] > 35).ravel() for c in corners[2:]]).mean())
    return {"sel": teal >= 0.5 and dark < 0.6, "crop": t.copy(), "q": tile}


EX_TOP, EX_BOTTOM = 168, 528          # the list's window: a row counts when its tiles lie inside it completely


def _exchange_probe(frame):
    """Reuse exact corner and centre counts across overlapping grid trials.

    Only the winning grid needs the full selected-state read and copied crops.
    The left margin includes every candidate x origin and the entire tile.
    """
    import cv2
    import numpy as np

    left, h = EX_X0 - EX_TILE, EX_TILE // 2
    section = frame[EX_TOP:EX_BOTTOM, left:]
    if min(section.shape[:2]) < EX_TILE:
        return lambda x, y: None
    b, g, r = cv2.split(section[:, :, :3])
    mx = cv2.max(cv2.max(b, g), r).astype(np.int16)
    mn = cv2.min(cv2.min(b, g), r)
    own = (mx < 60) | ((mx - mn)*100 > 45*np.maximum(mx, 1)) | (g.astype(np.int16) - r > 35)

    def counts(mask, size):
        return cv2.boxFilter(mask.astype("uint8"), cv2.CV_16U, (size, size), normalize=False, anchor=(0, 0))

    corner = counts(own, 10)
    bright = counts(mx > 80, EX_TILE - 44)
    height, width = mx.shape

    def quality(cx, cy):
        x, y = round(cx) - h - left, round(cy) - h - EX_TOP
        if x < 0 or y < 0 or x + EX_TILE > width or y + EX_TILE > height:
            return None
        inner = EX_TILE - 44
        if bright[y+22, x+22] < .06 * inner * inner:
            return None
        xa, xb, ya, yb = x + 7, x + EX_TILE - 17, y + 7, y + EX_TILE - 17
        q = int(corner[ya, xa] + corner[ya, xb] + corner[yb, xa] + corner[yb, xb]) / 400
        return q if q >= .6 else None

    return quality


def exchange_cells(frame, fit=False):
    """The tiles of the 失与得 exchange list, row by row: [{"r", "k", "x", "y", "sel", "crop"}].
    Five columns; with more than three rows the list scrolls, so the rows can sit at any height: the row offset
    is searched (the one under which most cells hold a tile; the live offset 227 wins ties).  fit=True (offline
    frames: a recording's crop can shift and scale the page) also searches the pitch and the x origin.
    Tiles fill the list row by row: in the first visible row all five, then until the first empty cell."""
    h = EX_TILE // 2
    best = None
    quality = _exchange_probe(frame)
    pitches = (EX_PX,) if not fit else (EX_PX, 104.0, 105.0, 106.0, 107.0, 108.0, 110.0)
    x0s = (EX_X0,) if not fit else (EX_X0, EX_X0 - 8, EX_X0 - 4, EX_X0 + 4, EX_X0 + 8)
    for px in pitches:
        py = EX_PY * px / EX_PX
        for x0 in x0s:
            for dy in [0] + [d for k in range(1, 19) for d in (3 * k, -3 * k)]:
                y0 = EX_Y0 + dy
                while y0 - h - py >= EX_TOP:              # the first row that lies inside the window completely
                    y0 -= py
                while y0 - h < EX_TOP:
                    y0 += py
                # how well the lattice sits on tiles: the sum of the cells' corner scores (a lattice a few px off
                # still "finds" tiles, with part of each corner patch in the gap).  A lattice other than the
                # measured live one must sit squarely (>= 0.85 per cell) to count at all.
                live = px == EX_PX and x0 == EX_X0
                n, soft = 0.0, 0
                for r in range(4):
                    cy = y0 + py * r
                    if cy + h > EX_BOTTOM:
                        break
                    for k in range(5):
                        q = quality(x0 + px * k, cy)
                        if q is not None and not live and q < 0.85:
                            soft += 1                     # one cell may be softer: the selected tile's fill is lighter
                            if soft > 1:
                                q = None
                        if q is None:
                            break
                        n += q
                    else:
                        continue
                    break
                if best is None or n > best[0] + 0.5:     # (the measured grid and offset come first: they win near-ties)
                    best = (n, px, py, x0, y0)
                if not fit and dy == 0 and n >= 4.5:
                    break                                 # live, unscrolled: the measured grid fits, no search needed
            if best and best[0] >= 14.5:
                break
        if best and best[0] >= 14.5:
            break
    cells = []
    if not best or not best[0]:
        return cells
    _, px, py, x0, y0 = best
    for r in range(4):
        cy = y0 + py * r
        if cy + h > EX_BOTTOM:
            break
        for k in range(5):
            t = _exchange_tile(frame, x0 + px * k, cy)
            if t is None:
                return cells
            cells.append({"r": r, "k": k, "x": int(round(x0 + px * k)), "y": int(round(cy)), "sel": t["sel"], "crop": t["crop"]})
    return cells


def _same_exchange_art(old, current):
    """Match central edges through the teal selection tint, never by slot alone."""
    import cv2
    if old.shape != current.shape or old.shape != (EX_TILE, EX_TILE, 3):
        return False
    def edges(crop):
        g = cv2.cvtColor(crop[24:-24,24:-24],cv2.COLOR_BGR2GRAY).astype("float32")
        return g - cv2.GaussianBlur(g, (9,9), 1.6)
    a, b = edges(old), edges(current)
    return (a.std() > 4 and b.std() > 4
            and float(cv2.matchTemplate(a,b,cv2.TM_CCOEFF_NORMED)[0,0]) >= .93)


def _remember_exchange(e, kind, cells, selected_name):
    """Learn only from the immediately preceding grid and a verified selection."""
    import arkicons
    old = getattr(e, "_exchange_seen", None)
    e._exchange_seen = None
    if (os.environ.get("ARKFAST_OFFLINE") or getattr(e, "frozen", None) is not None
            or getattr(e,"dry",False) or not cells or sum(bool(c["sel"]) for c in cells) > 1):
        return
    key = kind, tuple((c["r"],c["k"],c["x"],c["y"]) for c in cells)
    # exchange_cells already owns its cropped pixels. Replace the entire
    # reference even if reading this selection failed or a slot disappeared.
    e._exchange_seen = (key, cells)
    if not selected_name or not old or old[0] != key:
        return
    previous = old[1]
    index = next((i for i,c in enumerate(cells) if c["sel"]), None)
    if index is None or previous[index]["sel"]:
        return
    if all(_same_exchange_art(a["crop"],b["crop"]) for a,b in zip(previous,cells)):
        arkicons.learn(selected_name,kind,previous[index]["crop"])


def rogue_exchange_page(e, frame, words):
    """失与得: hand over one of your collectibles / parts for a random one.  The list shows icons only, so every
    tile is named by its picture (arkicons); the item that is selected is also written at the lower left
    (已选择 <名字> + its effect) and that text outranks the picture."""
    import arkicons
    has = lambda t: next((d for d in words if t in d["t"]), None)
    parts = has("零件列表") is not None or has("零件可供交换") is not None or has("一个零件") is not None
    what = "零件" if parts else "收藏品"
    cells = exchange_cells(frame, fit=getattr(e, "frozen", None) is not None)
    grid = bool(cells)
    if not cells:                                        # another layout (a zoomed / PC recording): the black tiles as found
        try:
            cells = [{"r": 0, "k": i, "x": x, "y": y, "sel": False,
                      "crop": frame[max(0, y - 52):y + 52, max(0, x - 52):x + 52].copy()} for i, (x, y) in enumerate(_dark_tiles(frame, (660, 150, 610, 470)))]
        except Exception:
            cells = []
    sel_w = has("已选择")
    sel_name = sel_desc = verified_name = None
    if sel_w:
        nm = next((d for d in sorted(words, key=lambda d: d["x"]) if d is not sel_w and d["x"] > sel_w["x"] + sel_w["w"] - 5
                   and abs(_cy(d) - _cy(sel_w)) < 14 and CJK.search(d["t"])), None)
        if nm:
            sel_name = (fix_part(nm["t"], "") if parts else fix_item(nm["t"])) or nm["t"]
            if (nm.get("s",0) >= .94 and sel_name == nm["t"]
                    and sel_name in (parts_data()["parts"] if parts else _rogue_names()[0])):
                verified_name = sel_name
            sel_desc = "".join(d["t"] for d in sorted(words, key=lambda d: (round(d["y"] / 14), d["x"]))
                               if 25 <= _cy(d) - _cy(nm) <= 95 and d["x"] < 620 and CJK.search(d["t"]))
    kinds = ("part",) if parts else ("relic", "ticket")
    items, unsure = [], 0
    try:
        matches = arkicons.identify_many([c["crop"] for c in cells], kinds=kinds)
    except Exception:
        matches = [None] * len(cells)
    for c, res in zip(cells, matches):
        tag = None
        if c["sel"] and sel_name:
            tag = sel_name + "(已选中)"
        else:
            if res and res["name"]:
                tag = res["name"] + ("(或 " + " / ".join(res["or"]) + ": 图标几乎一样)" if res["or"] else "")
            elif res and res["score"] >= 0.70:
                tag = f"?(最像 {res['best']}, 没认准)"
                unsure += 1
            else:
                tag = "?"
                unsure += 1
            if c["sel"]:
                tag += "(已选中)"
        items.append(f"{tag}@{c['x']},{c['y']}")
    # learn: the tile that is selected now was seen unselected a moment ago -> its picture, with the name the game
    # itself prints.  Live frames only.
    try:
        _remember_exchange(e,"part" if parts else "relic",cells if grid else [],verified_name)
    except Exception:
        pass
    ok = next((d for d in words if d["y"] > 560 and d["x"] > 850 and re.search(r"失去", d["t"])), None)
    wait = next((d for d in words if d["y"] > 560 and d["x"] > 850 and d["t"] == "请选择"), None)
    back = next((d for d in words if d["y"] > 560 and d["t"] == "上一步"), None)
    line = (f"失与得·交换页({what}): 从右侧的{what}列表里选一个交出去, 换来一个随机{what} | "
            + (f"可交换{len(cells)}个(名字是按图标认的): " + " | ".join(items) if cells else f"列表里的{what}图标没数出来"))
    if sel_name:
        line += f" | 已选中 {sel_name}" + (f": {sel_desc}" if sel_desc else "") + (f" | 确认交出: 失去, 并等待@{_c(ok)}" if ok else " | 确认键没读到")
    else:
        line += " | 还没选: 点一个图标, 左下角会写出它的名字和效果" + (f" | 请选择@{_c(wait)}(灰的, 选了才变成“失去, 并等待”)" if wait else "")
    if back:
        line += f" | 上一步@{_c(back)}(回到事件选项)"
    if unsure:
        line += f" | 带 ? 的{unsure}个图标没认准(图标库里没有 / 太像别的): 点它一下, 左下角会写名字, 再 see"
    if len(cells) >= 15:
        line += " | 列表满三行: 下面可能还有, 往上滑看 swipe 950,470 950,260 再 see(格子会跟着挪, 用新坐标)"
    if not grid and cells:
        line += " | ⚠格子不在实机的位置上(录播 / 放大的画面): 坐标是按黑色方块找的"
    return [line]


def _dark_tiles(frame, roi):
    """Centres of the near-black square tiles (about 100 px) inside roi = (x, y, w, h): icon slots of a list that
    shows no names.  A tile shows as long runs of black along its top and bottom edge."""
    import numpy as np
    x0, y0, w, h = roi
    tile = frame[y0:y0 + h, x0:x0 + w]
    if tile.size and tile.shape[2] == 3 and tile.dtype == np.uint8:
        import cv2
        dark = cv2.inRange(tile, (0, 0, 0), (25, 25, 25)) != 0
    else:
        dark = tile.max(axis=2) < 26
    sizes = []
    runs = {}                                            # run start -> rows where a black run of tile width starts there
    for yy in range(dark.shape[0]):
        row = np.concatenate(([False], dark[yy], [False]))
        d = np.diff(row.astype(np.int8))
        for a, b in zip(np.flatnonzero(d == 1), np.flatnonzero(d == -1)):
            if 85 <= b - a <= 118:
                key = next((k for k in runs if abs(k - a) <= 8), int(a))
                runs.setdefault(key, []).append((yy, int(a), int(b)))
    out = []
    for rows in runs.values():
        ys = sorted(r[0] for r in rows)
        grp = [[ys[0]]]
        for v in ys[1:]:                                 # rows of one tile lie within its height
            if v - grp[-1][0] <= 118:
                grp[-1].append(v)
            else:
                grp.append([v])
        for g in grp:
            if 60 <= g[-1] - g[0] <= 118 and len(g) >= 6:
                a = int(sum(r[1] for r in rows if g[0] <= r[0] <= g[-1]) / len(g))
                b = int(sum(r[2] for r in rows if g[0] <= r[0] <= g[-1]) / len(g))
                c = (x0 + (a + b) // 2, y0 + (g[0] + g[-1]) // 2)
                if not any(abs(c[0] - o[0]) < 60 and abs(c[1] - o[1]) < 60 for o in out):
                    out.append(c)
                    sizes.append((b - a, g[-1] - g[0]))
    if out:
        # neighbours on the grid whose icon reaches the tile's edges (the runs break there): a cell one pitch away
        # counts when most of its outer ring is black
        tw = int(sum(s[0] for s in sizes) / len(sizes))
        pitch = tw + 4

        def ring_dark(cx, cy):
            xa, ya = cx - x0 - tw // 2, cy - y0 - tw // 2
            if xa < 0 or ya < 0 or xa + tw > dark.shape[1] or ya + tw > dark.shape[0]:
                return 0.0
            cell = dark[ya:ya + tw, xa:xa + tw]
            ring = np.concatenate((cell[:5].ravel(), cell[-5:].ravel(), cell[:, :5].ravel(), cell[:, -5:].ravel()))
            return float(ring.mean())

        todo = list(out)
        while todo:
            cx, cy = todo.pop()
            for dx, dy in ((pitch, 0), (-pitch, 0), (0, pitch), (0, -pitch)):
                c = (cx + dx, cy + dy)
                if not any(abs(c[0] - o[0]) < 60 and abs(c[1] - o[1]) < 60 for o in out) and ring_dark(*c) >= 0.6:
                    out.append(c)
                    todo.append(c)
    return sorted(out, key=lambda c: (round(c[1] / 60), c[0]))


def forward_selected_name(e, words, frame=None):
    """Resolve the selected operator from the left card or the explicit dispatch sentence."""
    names = oper_names(e)
    cards, sentences, icon_candidates = set(), set(), set()
    for word in words:
        text = word["t"].strip()
        match = re.search(r"干员(.{1,16}?)将会在本区域", text)
        if match:
            name = fix_oper(e, match[1])
            if name in names:
                sentences.add(name)
        if 75 <= _cx(word) <= 250 and 423 <= _cy(word) <= 465:
            if text in names:
                cards.add(text)
            elif len(text) >= 4 and text[1:] in names:
                icon_candidates.add(text[1:])
    # A broken first glyph may produce 林斯卡蒂. Removing a presumed class icon
    # leaves the real name 斯卡蒂, a suffix of the explicitly named 浊心斯卡蒂.
    for suffix in icon_candidates:
        if not (len(sentences) == 1 and next(iter(sentences)).endswith(suffix)):
            cards.add(suffix)
    if not cards and not sentences and frame is not None and hasattr(e, "ocr"):
        # The stylised name below the left portrait often merges with the stars in full-frame OCR.
        focused = e.ocr(frame, (80, 412, 193, 65))
        return forward_selected_name(e, focused)
    combined = cards | sentences
    return next(iter(combined)) if len(combined) == 1 else None


def forward_extra(e, frame, words, ok=None):
    """先行一步: who is on each avatar, who is chosen, and the button that sends them (appended to the page line)."""
    try:
        import arkbattle
        tiles = arkbattle.forward_tiles(e, frame)
    except Exception as ex:
        return f" | (头像名字识别出错: {ex})"
    chosen = [t for t in tiles if t["selected"]]
    said = forward_selected_name(e, words, frame if chosen or not tiles else None)
    if not tiles and not said:
        return ""
    if said and len(chosen) == 1:                         # the page itself names the chosen one
        if chosen[0]["name"] != said:
            chosen[0]["name"] = said
        arkbattle.remember_forward(e, frame, chosen[0], said)
    unknown = [t for t in tiles if not t["name"]]
    seg = (f" | 头像名字({len(tiles)}个, 按编队页立绘认): "
           + " ".join(f"#{t['i']}={t['name'] or '?'}@{t['x']},{t['y']}" for t in tiles))
    elite = arkbattle.forward_elite(frame) if said else None
    selected_index = chosen[0]["i"] if len(chosen) == 1 else 0
    seg += f" | 左卡核验: 姓名={said or '?'} 当前精英={elite or '?'} 头像序号={selected_index}"
    if unknown:
        seg += (f" (?={len(unknown)}个没认出: 编队页没见过这个人/换过皮肤 → `ark forwardscan` 会逐个点开读名字, 不派出)")
    if said or chosen:
        k = chosen[0]["i"] if len(chosen) == 1 else next((t["i"] for t in tiles if t["name"] == said), None)
        seg += f" | 已选: {said or (chosen[0]['name'] if chosen else None) or '?'}" + (f"(头像#{k})" if k else "")
        go = ok if ok is not None and ok["t"] != "请选择" else None
        if go is not None:
            seg += " | 派出: 另辟蹊径@" + _c(go) + " (点了就派出去, 之后是事件结果页; 换人=直接点别的头像)"
    return seg


# The 6.22.0 archive predates these three verified CN operator records.
# Only fill missing metadata. No recruitment, roster or promotion is inferred.
_CARD_SUPPLEMENT = {"莫菲丝": 6, "罗兰": 5, "初旬": 5}


@lru_cache(maxsize=4)
def _card_index(roots):
    """Read each resource once for aliases, playable operators and star counts."""
    names, playable, stars = set(), set(), {}
    classes = {"PIONEER", "WARRIOR", "TANK", "SNIPER", "CASTER", "MEDIC", "SUPPORT", "SPECIAL"}
    for root in roots:
        try:
            with open(os.path.join(root, "battle_data.json"), encoding="utf-8") as f:
                records = json.load(f).get("chars", {})
        except (OSError, ValueError):
            continue
        for row in records.values():
            name = row.get("name")
            if not name:
                continue
            names.add(name)
            if row.get("profession") in classes:
                playable.add(name)
            if row.get("rarity"):
                try:
                    stars.setdefault(name, int(row["rarity"]))
                except (ValueError, TypeError):
                    pass
    if playable:
        for name, count in _CARD_SUPPLEMENT.items():
            if name not in names:
                names.add(name)
                playable.add(name)
                stars[name] = count
    return names, playable or names.copy(), stars


def _operator_tables(e):
    return _card_index(tuple(e.cfg.get("maa_resource") or ()))


def oper_names(e):
    """All names, including deployables."""
    return _operator_tables(e)[0]


def fix_latin_oper(e, t):
    """A Latin operator name with one letter misread ("Stormeve": the bottom of the y is cut off by the list's edge)
    -> the one real name of the same length that differs in one letter.  Anything else is returned unchanged."""
    names = oper_names(e)
    if not names or t in names:
        return t
    got = fix_oper(e, t)
    if got in names:
        return got
    near = [n for n in names if len(n) == len(t) >= 4 and n.isascii() and sum(a != b for a, b in zip(n.lower(), t.lower())) <= 1]
    return near[0] if len(near) == 1 else t


def fix_oper(e, t):
    """An operator's name as OCR read it, on any page that shows one (user 11-13: 「你要能识别所有干员的名字，在任何界面」)
    -> the operator.  Resolved against the whole operator list the way the recruit cards are (recruit_name): exact;
    case / spaces / dots aside for Latin names; a stray leading mark; one character wrong, missing or extra; a name
    whose end was cut, when only one operator starts so — each only when exactly one operator fits.  Anything that
    cannot be pinned down is returned unchanged, never guessed.  For "is this word an operator's name at all?" use
    _fix_oper_basic (it snaps less)."""
    t = (t or "").strip()
    if not t:
        return t
    try:
        name, how = recruit_name(e, [t])
    except Exception:
        name, how = None, "没认出"
    if name and how in ("ok", "纠正", "补全"):
        return name
    return t                                              # (no second, looser try: 歌蒂娅 is 歌蕾蒂娅 as much as 哈蒂娅)


def oper_name_how(e, t, cut_left=False, cut_right=False):
    """(name, how) for a reading of an operator's name: how = ok / 纠正 / 补全 / 名单外 / 没认出 (see recruit_name)."""
    return recruit_name(e, [t], cut_left, cut_right)


def _fix_oper_basic(e, t):
    """Snap an OCR'd operator name to a real one: drop a stray leading mark ("二梅" -> 梅, the tiny CODE-NAME
    caption is read as 二), or fix one wrong character ("司霆惊垫" -> 司霆惊蛰). Unknown names are returned as is."""
    names = oper_names(e)
    if not names or t in names:
        return t
    if len(t) >= 2 and t[0] in "二一三丨|-_=" and t[1:] in names:
        return t[1:]
    if len(t) >= 3:                                      # first character cut off by the card edge: "角初华" -> 三角初华
        near = [n for n in names if len(n) == len(t) + 1 and n.endswith(t)]
        if len(near) == 1:
            return near[0]
    if len(t) >= 3:
        near = [n for n in names if len(n) == len(t) and sum(a != b for a, b in zip(n, t)) == 1]
        if len(near) == 1:
            return near[0]
    return t


_ROGUE_NAMES = None


def _rogue_names():
    """(item names, map node labels) from data/rogue_items.json (built from roguelike_topic_table)."""
    global _ROGUE_NAMES
    if _ROGUE_NAMES is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_items.json"), encoding="utf-8") as f:
                d = json.load(f)
            _ROGUE_NAMES = (frozenset(n for k, v in d.items() if not k.startswith("_") for n in v),
                            frozenset(d.get("_nodes", [])))
        except (OSError, ValueError):
            _ROGUE_NAMES = (frozenset(), frozenset())
    return _ROGUE_NAMES


def _snap(t, names, extra=2):
    """t itself if known; else the unique known name that t is a prefix/suffix of (a dropped character, a label cut
    off by a stamp), else the unique known name one character away; else t unchanged."""
    if not names or t in names or len(t) < 2:
        return t
    near = [n for n in names if 1 <= len(n) - len(t) <= extra and (n.endswith(t) or n.startswith(t))]
    if len(near) == 1:
        return near[0]
    if len(t) >= 3:
        near = [n for n in names if len(n) == len(t) and sum(a != b for a, b in zip(n, t)) == 1]
        if len(near) == 1:
            return near[0]
    return t


def item_effect(name):
    """What a roguelike item does, from the game data (the table item_usage() loads), '' when unknown.
    (Named item_effect: a second `item_usage(name)` defined here on 11-13 shadowed the shop page's item_usage() and
    broke the shop reading — caught live by the pilot.)"""
    return item_usage().get(name) or ""


_PARTS = None
NODE_KIND_CN = {"ALL": "任意节点", "EVENTS": "事件类节点", "EMPTY": "空节点", "BATTLES": "作战节点", "BATTLE_SHOP": "诡意行商", "SCRAP_SHOP": "秘境行商",
                "FINAL": "险路尽头", "BATTLE_BOSS": "险路恶敌", "EVACUATE": "险路小径", "INCIDENT": "不期而遇"}
RANGE_CN = {"r-1": "相邻4格内", "r-2": "相邻8格内", "r-3": "周围12格内", "r-4": "周围20格内", "r-5": "周围24格内", "r-6": "直线2格内", "r-7": "直线3格内"}


def parts_data():
    """data/rogue_parts.json (dev/tools/build_parts.py): all 44 零件 of 黑流树海 — 19 自然物, 16 加工品, 9 概念体 — with
    kind, rarity, base 估价, effect and, for 加工品, uses / action-point cost / reach shape / which nodes."""
    global _PARTS
    if _PARTS is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_parts.json"), encoding="utf-8") as f:
                _PARTS = json.load(f)
        except (OSError, ValueError):
            _PARTS = {"parts": {}, "ranges": {}}
    return _PARTS


def part_info(name):
    return parts_data()["parts"].get(name)


def _lcs_len(a, b):
    """Length of the longest run of characters two strings share."""
    # For each start offset only prefixes longer than the current best can
    # improve it. A failed prefix rules out every longer run at that offset.
    if len(a) > len(b):
        a, b = b, a
    best = 0
    for i in range(len(a)):
        if i + best >= len(a):
            break
        while i + best < len(a) and a[i:i + best + 1] in b:
            best += 1
    return best


@lru_cache(maxsize=128)
def _part_fragments(usage, width):
    text = re.sub(r"[\s，,。（）()]", "", usage)
    return text, frozenset(text[i:i+width] for i in range(len(text) - width + 1))


def part_by_desc(desc, near=None, strict=False):
    """The part whose effect text is what a card says (the name on it was unreadable or fits several parts):
    at least 6 characters in a row in common and clearly more than any other part.  near: names to choose among."""
    parts = parts_data()["parts"]
    d = re.sub(r"[\s，,。（）()]", "", desc or "")
    minimum = 8 if strict else 6
    if len(d) < minimum:
        return None
    # A runner-up one character short of the minimum can still veto a match.
    # All weaker entries are guaranteed to be outside the ambiguity margin.
    width = minimum - 1
    fragments = {d[i:i+width] for i in range(len(d) - width + 1)}
    sc = []
    for n, pi in parts.items():
        if near is not None and n not in near:
            continue
        usage, lookup = _part_fragments(pi["usage"], width)
        if not fragments.isdisjoint(lookup):
            sc.append((_lcs_len(d, usage), n))
    sc.sort(reverse=True)
    if sc and sc[0][0] >= minimum and (len(sc) == 1 or sc[0][0] - sc[1][0] >= 2):
        return sc[0][1]
    return None


def fix_part(t, desc=""):
    """A part's name as OCR read it -> the part (user 11-13: 「你要能识别所有零件」).  Looked up among the 44 parts
    first: exact; quotes / spaces aside; one character wrong, missing or extra; cut at either end — each only when
    exactly one part fits.  Not a part: the general item fix (fix_item)."""
    parts = parts_data()["parts"]
    if not parts or t in parts:
        return t
    if desc:
        # the card's own text settles what the name alone cannot (血蕈 / 血橙, 白模鸟 / 狗 / 鱼 differ by one character)
        k0 = re.sub(r"[\s“”\"'‘’·.．]", "", t)
        near = [n for n in parts if abs(len(n) - len(k0)) <= 1 and any(c in n for c in k0)]
        hit = part_by_desc(desc, near) if near else None
        if hit is None:
            hit = part_by_desc(desc, None, strict=True)   # the name is no help at all: the text must be unmistakable
        if hit:
            return hit
    norm = lambda x: re.sub(r"[\s“”\"'‘’·.．]", "", x)
    k = norm(t)
    by = {norm(n): n for n in parts}
    if k in by:
        return by[k]
    if len(k) >= 2:
        hit = [n for kk, n in by.items() if (len(kk) == len(k) and sum(x != y for x, y in zip(kk, k)) == 1)
               or (abs(len(kk) - len(k)) == 1 and _edit1(kk, k))]
        if len(hit) == 1:
            return hit[0]
        hit = [n for kk, n in by.items() if len(k) >= 2 and len(kk) > len(k) and (kk.startswith(k) or kk.endswith(k))]
        if len(hit) == 1:
            return hit[0]
    if len(k) >= 4:
        hit = [n for kk, n in by.items() if len(kk) == len(k) and sum(x != y for x, y in zip(kk, k)) == 2]
        if len(hit) == 1:
            return hit[0]
    return fix_item(t)


def part_move(name, desc=""):
    """A part that is loaded to move with (加工品): (where it can go, how many moves) or None — from the catalogue
    (so 小八界 / 紧急逃生座椅 / 坎诺特特快, worded differently, count too); an unknown name: from its text."""
    pi = part_info(name)
    if pi is not None:
        if pi["kind"] != "加工品":
            return None
        if pi.get("range_type") == "RANGE":
            where = RANGE_CN.get(pi.get("range"), pi.get("range") or "?") + "的"
        elif pi.get("range_type") == "FULL_ROW_COL":
            where = "同行或同列的"
        else:
            where = "全图的"
        where += " / ".join(NODE_KIND_CN.get(x, x) for x in (pi.get("nodes") or ["ALL"]))
        if pi.get("random"):
            where = "随机传送到" + where
        if pi.get("ap") == 0:
            where += ", 不耗行动力"
        if "无法被携带至下一区域" in pi.get("usage", ""):
            where += ", 带不到下一层"
        extra = re.search(r"且(?:每次)?移动后([^（(，]+)", pi.get("usage", ""))
        if extra:
            where += f", 移动后{extra.group(1)}"
        if pi.get("change") and pi["change"] != "NONE":
            where += f", 并把它变成{NODE_KIND_CN.get(pi['change'], pi['change'])}"
        return where, pi.get("count")
    for text in (desc or "", item_effect(name)):
        m = re.search(r"装载后能够移动至(.+?)(?:[（(]可移动(\d+)次[）)]?)?$", text.strip().rstrip("。"))
        if m:
            n = m.group(2) or (re.search(r"可移动(\d+)次", item_effect(name)) or [None, None])[1]
            return m.group(1).rstrip("，, "), int(n) if n else None
    return None


_LOADED_BADGE = re.compile(r"装.中|.载中|装载.")           # 装载中, also when one character is misread (装数中 / 监载中)


def _part_digits(e, frame, x, y, w, h):
    """A grown part shows green digits next to its struck-through white price."""
    import numpy as np
    crop = frame[y:y+h, x:x+w].astype(np.int16)
    b, g, r = crop[..., 0], crop[..., 1], crop[..., 2]
    green = (g >= 155) & (g-r >= 60) & (g-b >= -10)
    if green.sum() < 25 or green.any(axis=1).sum() < 10:
        return _white_digits(e, frame, x, y, w, h)
    # A green price is present. Never fall back to the old white digits
    # when OCR cannot read the new ones.
    if green[:, (0, -1)].any() or green[(0, -1), :].any():
        return ""  # a clipped leading digit would make a plausible but incorrect quote
    canvas = np.full((h+24, w+24, 3), 255, np.uint8)
    canvas[12:12+crop.shape[0], 12:12+crop.shape[1]][green] = 0
    raw = _cached_ocr(e, canvas, (0, 0, w+24, h+24)).strip().replace("O", "0").replace("o", "0")
    return raw if re.fullmatch(r"0|[1-9][0-9]{0,2}", raw) else ""


def _part_badge_prices(item, words, sc):
    """Full-frame OCR may join crossed-out base and current price (4 and 25 → 425).
    Return alternatives for checking against the box total. Never choose a suffix on its own."""
    x, y = item["x"], item["y"]
    labels = [d for d in words if 245*sc <= _cx(d)-x <= 340*sc and 86*sc <= y-_cy(d) <= 128*sc
              and re.fullmatch(r"[0-9]{1,5}(?:\s+[0-9]{1,3})?", d["t"])]
    if not labels:
        return set()
    text = max(labels, key=_cx)["t"].split()[-1]
    info = part_info(item["name"]) or {}
    base = str(info.get("price", ""))
    values = {text}
    if info.get("kind") == "自然物" and base and text.startswith(base):
        values.add(text[len(base):])
    return {v for v in values if re.fullmatch(r"0|[1-9][0-9]{0,2}", v)}


def _part_totals(words):
    """The same appraisal may appear on the side and bottom. Keep conflicts."""
    totals = set()
    for label in words:
        if label["t"] != "总估价":
            continue
        if _cx(label) < 310 and 420 < _cy(label) < 610:
            dx, dy = 95, 80
        elif 500 < _cx(label) < 600 and _cy(label) > 640:
            dx, dy = 55, 50
        else:
            continue
        # On the bottom bar the ingot is to the left of the text. A weak
        # standalone "4" there is not a second appraisal.
        totals.update(int(d["t"]) for d in words if abs(_cx(d)-_cx(label)) < dx
                      and not (_cy(label) > 640 and _cx(d) < _cx(label)-15 and d.get("s", 1) < .8)
                      and 8 < _cy(d)-_cy(label) < dy and re.fullmatch(r"[0-9]{1,3}", d["t"]))
    return totals


def _unique_prices(choices, total):
    """No filling from catalog prices or guessing which repeated slot got a higher price."""
    paths = [(0, ())]
    for prices in choices:
        paths = [(n+int(v), row+(v,)) for n, row in paths for v in prices if n+int(v) <= total]
        if not paths or len(paths) > 128:
            return None
    solutions = [row for n, row in paths if n == total]
    return solutions[0] if len(solutions) == 1 else None


def _check_part_prices(items, words, have, cap, sc):
    """Only fill missing readings from actual badge digits and a unique, whole-box sum."""
    if (not have or len(items) != have or all(it["value"] for it in items)
            or any(it["cut"] or not part_info(it["name"]) for it in items)
            or len({(it["col"], it["row"]) for it in items}) != have):
        return
    counts = {(int(m[1]), int(m[2])) for d in words if 710 <= _cx(d) <= 830 and _cy(d) >= 670
              and (m := re.fullmatch(r"(\d{1,2})/(\d{1,2})", d["t"]))}
    if counts and counts != {(have, cap)}:
        return
    totals = _part_totals(words)
    if len(totals) != 1:
        return
    choices = [{it["value"]} if it["value"] else _part_badge_prices(it, words, sc) for it in items]
    solution = _unique_prices(choices, totals.pop())
    if solution:
        for item, value in zip(items, solution):
            if not item["value"]:
                item["value"] = value


def _box_background_label(text):
    """Reject the shop and map visible through empty spaces in the box."""
    text = re.sub(r"[\s:：]", "", text)
    if part_info(text):
        return False
    return (text in SHOP_SKIP or text in _rogue_names()[1] or text in item_usage()
            or bool(re.fullmatch(r"(?:(?:当前|目前)?余额\d*|(?:前瞻性)?投资系统)", text)))


def _part_charges(frame, x, y, maximum):
    """Read the arc above a mover icon. The catalogue sets its length, not the answer."""
    if maximum not in (1, 2, 3) or getattr(frame, "shape", ()) != (720, 1280, 3):
        return None
    import cv2
    import numpy as np
    # The first star is always lit on a usable item. Align its centre to
    # the title before sampling the two rotated stars further down the arc.
    crop = frame[y-119:y-92, x+22:x+49]
    if crop.shape != (27, 27, 3):
        return None
    _, _, stats, centres = cv2.connectedComponentsWithStats(
        (crop.min(axis=2) > 180).astype(np.uint8))
    anchors = [(round(cx), round(cy)) for (_, _, w, h, area), (cx, cy) in zip(stats[1:], centres[1:])
               if 6 <= w <= 13 and 8 <= h <= 15 and 24 <= area <= 65
               and abs(cx-13) <= 5 and abs(cy-13) <= 4]
    if len(anchors) != 1:
        return None
    ax, ay = anchors[0]
    remaining = 0
    for i, (dx, dy) in enumerate(((0, 0), (11, 8), (15, 24))):
        u, v = x + 22 + ax + dx, y - 119 + ay + dy
        tile = frame[v-6:v+7, u-6:u+7].astype(np.int16)
        if tile.shape != (13, 13, 3):
            return None
        red = (tile[:, :, 2] > 90) & (tile[:, :, 2] - tile[:, :, 1] > 18)
        white = tile.min(axis=2) > 180
        # A dark background is not a consumed charge. Require the black
        # centre and its coloured rim, or a white core with a bright glow.
        lit = (24 <= white.sum() <= 65 and white[5:8, 5:8].sum() >= 6 and red.sum() >= 58)
        spent = (not white.any() and (tile[4:9, 4:9].max(axis=2) < 43).sum() >= 9
                 and red[2:11, 2:11].sum() >= 9)
        if i >= maximum:
            if lit or spent:
                return None
        elif lit and i == remaining:
            remaining += 1
        elif not spent:
            return None
    return remaining or None


def rogue_parts_page(e, frame, words):
    """The 零件箱 page as data: {"have", "cap", "empty", "items": [{name, raw, known, value, desc, x, y, col, cut}]}.
    Cards sit in 3 rows (names at y~268 / 430 / 591, under the icons) and scroll sideways in columns; everything is
    read relative to the name.  `known`: the name is an item of the game data; `col`: column index on this page."""
    box = _box_word(words)
    have = cap = None
    if box:
        near = "".join(d["t"] for d in sorted((d for d in words if abs(_cy(d) - _cy(box)) < 14 and box["x"] <= d["x"] <= 300),
                                             key=lambda d: d["x"]))
        m = re.search(r"(\d+)\s*/\s*(\d+)", near)
        if m:
            have, cap = int(m.group(1)), int(m.group(2))
    known = _rogue_names()[0]
    items = []
    rows, sc = (268, 430, 591), 1.0
    # Filter before fixing names. Even a shop's 售罄 label can be "corrected"
    # to a real part by borrowing a nearby card's description.
    cand = [d for d in words if 330 <= _cx(d) <= 1225 and 200 <= _cy(d) <= 640 and CJK.search(d["t"]) and 2 <= len(d["t"]) <= 8
            and d["h"] >= 16 and d["t"] not in ("零件箱容量", "总估价", "待收集零件") and not _LOADED_BADGE.fullmatch(d["t"])
            and not _box_background_label(d["t"])]
    if cand and not any(abs(_cy(d) - ry) <= 14 for d in cand for ry in rows):
        # nothing on the usual rows: another layout scale (the PC client draws this page ~0.9x: names at 242 / 387 /
        # 532).  The rows are where the known part names are; every offset below scales with the row pitch.
        ys = sorted(_cy(d) for d in cand if fix_part(d["t"], "") in known)
        cl = []
        for y in ys:
            if cl and y - cl[-1][-1] <= 14:
                cl[-1].append(y)
            else:
                cl.append([y])
        ys = [sum(c) / len(c) for c in cl]
        if 2 <= len(ys) <= 3 and all(120 <= b - a <= 175 for a, b in zip(ys, ys[1:])):
            pitch = (ys[-1] - ys[0]) / (len(ys) - 1)
            sc = pitch / 161.5
            rows = tuple(ys) if len(ys) == 3 else (ys[0], ys[1], ys[1] + pitch)
    for n in sorted((d for d in cand if any(abs(_cy(d) - ry) <= 14 for ry in rows)), key=lambda d: (round(_cx(d) / 200), d["y"])):
        nx, ny = _cx(n), _cy(n)
        desc = "".join(d["t"] for d in sorted((d for d in words if 60 * sc <= _cx(d) - nx <= 360 * sc
                                               and -85 * sc <= _cy(d) - ny <= (-30 if sc == 1.0 else -10)
                                               and CJK.search(d["t"])), key=lambda d: (d["y"], d["x"])))
        cut = nx + 343 * sc > 1280                        # the card runs off the right edge: its 估价 box is not on screen
        val = _part_digits(e, frame, int(nx + 288 * sc), int(ny - 117 * sc), 55, 36) if not cut else ""
        name = fix_part(n["t"], desc)
        items.append({"name": name, "raw": n["t"], "known": name in known, "value": val, "desc": desc, "x": int(nx), "y": int(ny),
                      "kind": (part_info(name) or {}).get("kind"),
                      "row": min(range(3), key=lambda k: abs(rows[k] - ny)), "cut": cut})
        if (box and sc == 1.0 and not cut and items[-1]["kind"] == "加工品"
                and n["t"] == name and n.get("s", 1.) >= .8):
            maximum = part_info(name).get("count")
            if all(int(s) == maximum for s in re.findall(r"可移动(\d+)次", desc)):
                items[-1]["remaining"] = _part_charges(frame, int(nx), int(ny), maximum)
    badge = next((d for d in words if _LOADED_BADGE.fullmatch(d["t"]) and 200 <= _cy(d) <= 640), None)
    if badge is not None:                                 # the badge sits at the lower right of the loaded part's card
        own = [it for it in items if 0 <= _cx(badge) - it["x"] <= 380 * sc and abs(_cy(badge) - it["y"]) <= 30]
        if own:
            max(own, key=lambda it: it["x"])["loaded"] = True
    badge_lost = badge is not None and not any(it.get("loaded") for it in items)
    cols = []
    for it in sorted(items, key=lambda it: it["x"]):
        if not cols or it["x"] - cols[-1] > 150:
            cols.append(it["x"])
        it["col"] = len(cols) - 1
    _check_part_prices(items, words, have, cap, sc)
    # A single page is often only six of eleven slots. The full swipe sequence
    # can resolve joined base+current labels when this page alone cannot.
    for it in items:
        if not it["value"] and not it["cut"] and part_info(it["name"]):
            it["badge_prices"] = sorted(_part_badge_prices(it, words, sc))
    if sc == 1.0:                                         # the icon sits right above its name: a labelled picture
        _learn_icons(e, frame, [(it["name"], "part", it["x"], it["y"] - 56) for it in items if it["known"] and not it["cut"]])
    return {"have": have, "cap": cap, "empty": sum(1 for d in words if "待收集零件" in d["t"]), "items": items, "badge_lost": badge_lost}


def parts_columns(pg):
    """The page's cards as columns, left to right: [((row, name), ...), ...] — what two pages are lined up by."""
    cols = {}
    for it in pg["items"]:
        cols.setdefault(it["col"], []).append((it["row"], it["name"]))
    return [tuple(sorted(cols[c])) for c in sorted(cols)]


def _col_fits(a, b):
    """Two readings of one column: the same cards, or one of them half off the screen (fewer cards)."""
    return a == b or set(a) <= set(b) or set(b) <= set(a)


def parts_join(pages, have=None):
    """Join the column lists of the pages of one 零件箱 (each read after a swipe to the left).  Neighbouring pages
    overlap by whole columns, and a column can repeat (three 种子 under each other, twice), so several overlaps may
    fit: taken is the combination whose total equals what the box says it holds (`have`); failing that — or without
    `have` — the largest overlaps (never counting a card twice)."""
    pages = [list(pg) for pg in pages if pg]
    if not pages:
        return []
    best = [None, None]                                   # [exact total, fallback]

    def walk(i, acc):
        if best[0] is not None:
            return
        if i == len(pages):
            total = sum(len(c) for c in acc)
            if have is not None and total == have:
                best[0] = acc
            elif best[1] is None and (have is None or total <= have):
                best[1] = acc
            return
        cols = pages[i]
        for k in range(min(len(acc), len(cols)), -1, -1):
            if all(_col_fits(x, y) for x, y in zip(acc[len(acc) - k:], cols[:k])):
                walk(i + 1, acc[:len(acc) - k] + [max(x, y, key=len) for x, y in zip(acc[len(acc) - k:], cols[:k])] + cols[k:])

    walk(1, pages[0])
    if best[0] is not None:
        return best[0]
    if best[1] is not None:
        return best[1]
    acc = pages[0]
    for cols in pages[1:]:                                # everything fits nothing: keep the first reading of each column
        acc = acc + [c for c in cols if c not in acc]
    return acc


def parts_merge(acc, cols, have=None):
    """parts_join for two pages."""
    return parts_join([acc, cols], have)


def parts_summary_lines(items, have=None, page=False):
    """Lines for route planning from a list of parts ([{name, known, desc, ...}] or names): how many of each, which
    ones are loaded to move and how far each reaches, which pay out on arriving somewhere, names not in the data."""
    its = [it if isinstance(it, dict) else {"name": it, "known": it in _rogue_names()[0], "desc": ""} for it in items]
    out = []
    n = len(its)
    if page:
        if have is not None and n < have:
            out.append(f"零件清点: 这一页读到 {n} 件, 零件箱里共 {have} 件 → 还有 {have - n} 件没显示(在右边): 用 `parts` 一次读全(自动翻页)")
        elif have is not None:
            out.append(f"零件清点: 这一页读到 {n} 件 = 零件箱里的 {have} 件 ✓")
    cnt = {}
    for it in its:
        cnt[it["name"]] = cnt.get(it["name"], 0) + 1
    kinds = {}
    for name, k in cnt.items():
        kinds.setdefault((part_info(name) or {}).get("kind") or "不在零件表里", []).append((name, k))
    if cnt and not page:
        out.append("零件种类: " + " | ".join(f"{kind}{sum(k for _, k in v)}件(" + " ".join(n + (f"×{k}" if k > 1 else "") for n, k in v) + ")"
                                         for kind, v in sorted(kinds.items())))
    move, bonus = [], []
    for name, k in cnt.items():
        desc = next((it["desc"] for it in its if it["name"] == name and it.get("desc")), "")
        mv = part_move(name, desc)
        pi = part_info(name)
        text = (pi or {}).get("usage") or item_effect(name) or desc
        if mv:
            move.append(f"{name}{'×' + str(k) if k > 1 else ''}(可去: {mv[0]}" + (f", 每件{mv[1]}次" if mv[1] else "") + ")")
        elif (pi or {}).get("kind") == "概念体" or (pi is None and ("装载" in text or "移动至" in text)):
            bonus.append(f"{name}{'×' + str(k) if k > 1 else ''}({text})")
    if move:
        out.append("能装载来移动的加工品(规划路线用): " + " | ".join(move))
    if bonus:
        out.append("装载着移动时有额外效果的: " + " | ".join(bonus))
    goods = [(name, k) for name, k in cnt.items() if (part_info(name) or {}).get("kind") == "自然物"]
    if goods and not page:
        out.append("自然物(卖钱 / 事件里用; 估价会变的写了规则): " + " | ".join(
            f"{n}{'×' + str(k) if k > 1 else ''}({part_info(n)['usage']})" for n, k in goods))
    bad = sorted({it["name"] for it in its if part_info(it["name"]) is None})
    if bad:
        out.append("⚠ 名字不在零件表里(44 种零件之外: 读错了, 或不是零件): " + " ".join(bad))
    return out


@lru_cache(maxsize=2048)
def _catalogue_snap(t, names, extra):
    """Cache only the text lookup, tied to an immutable catalogue, never a screen or a tap."""
    return _snap(t, names, extra)


def _fix_label(t, names, extra):
    if not names or t in names or len(t) < 2:
        return t
    if not isinstance(names, frozenset) or len(t) > 48:
        return _snap(t, names, extra)
    return _catalogue_snap(t, names, extra)


def fix_item(t):
    """Roguelike item name (加工品/自然物/收藏品/券 ...): "次性喷气背包" -> 一次性喷气背包, "妈妈的融雪" (half under a
    售罄 stamp) -> 老妈妈的融雪, "标准引警" -> 标准引擎."""
    # Category headers sit above the actual name. Fuzzy matching 加工品
    # produced the internal grant effect 发放加工品 on the 报废轮子 card.
    if t in ("加工品", "自然物", "概念体", "收藏品"):
        return t
    return _fix_label(t, _rogue_names()[0], 2)


def _is_node_name(t):
    """Text that is (or snaps to) a map node type — keeps notices like 机械师归队了 out of the map."""
    names = _rogue_names()[1]
    return not names or fix_node(t) in names


def fix_node(t):
    """Map node label: "先行" -> 先行一步, "未知的凶房" -> 未知的凶戾."""
    return _fix_label(t, _rogue_names()[1], 3)


_OCR_CACHE = {}


def _cached_ocr(e, img, roi):
    """e.ocr_line with a small cache keyed on the exact pixels: HUD numbers (希望, prices, 估价 …) rarely change
    between two `see` calls, so the repeat costs nothing instead of another 20-60 ms OCR pass."""
    import hashlib
    x, y, w, h = (int(v) for v in roi)
    crop = img[y:y + h, x:x + w]
    key = (getattr(e, "_ui_digits", False) is True, crop.shape,
           hashlib.blake2b(crop.tobytes(), digest_size=12).digest())
    hit = _OCR_CACHE.get(key)
    if hit is None:
        hit = e.ocr_line(img, roi)
        if not hit:
            return hit  # permit a retry after a failed OCR call, including on a stationary badge
        if len(_OCR_CACHE) > 512:
            _OCR_CACHE.clear()
        _OCR_CACHE[key] = hit
    return hit


def _mask_digits(e, frame, mask, x0, y0):
    """OCR the glyphs selected by a boolean mask (black on white, 2x) and return only the digits."""
    import cv2
    import numpy as np
    n, lab, st, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    keep = [i for i in range(1, n) if st[i, cv2.CC_STAT_HEIGHT] >= 10 and st[i, cv2.CC_STAT_AREA] >= 12]
    if not keep:
        return "", None
    xs = [st[i, cv2.CC_STAT_LEFT] for i in keep]
    xe = [st[i, cv2.CC_STAT_LEFT] + st[i, cv2.CC_STAT_WIDTH] for i in keep]
    ys = [st[i, cv2.CC_STAT_TOP] for i in keep]
    ye = [st[i, cv2.CC_STAT_TOP] + st[i, cv2.CC_STAT_HEIGHT] for i in keep]
    sel = np.isin(lab, keep)[min(ys):max(ye), min(xs):max(xe)]   # tight box: OCR reads lone glyphs far better
    h, w = sel.shape
    k = 3
    canvas = np.full((h * k + 40, w * k + 40, 3), 255, np.uint8)
    big = cv2.resize(sel.astype(np.uint8), (w * k, h * k), interpolation=cv2.INTER_NEAREST).astype(bool)
    canvas[20:20 + h * k, 20:20 + w * k][big] = 0
    raw = _cached_ocr(e, canvas, (0, 0, canvas.shape[1], canvas.shape[0]))
    txt = re.sub(r"\D", "", raw.translate(_DIGIT_LOOKALIKE))
    if not txt and len(keep) == 1:
        # this font draws zero slashed (Ø), which OCR returns as nothing: one glyph with a hole and no other
        # strokes outside it is a zero (6/8/9 also have holes but OCR reads those fine)
        cnts, hier = cv2.findContours(sel.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if hier is not None and any(hc[3] >= 0 for hc in hier[0]) and h >= 1.3 * w:
            txt = "0"
    dbg = os.path.expanduser("~/.arkfast/dev/eval/digits")
    if not os.environ.get("ARKFAST_OFFLINE") and os.path.isdir(dbg):  # opt-in glyph diagnostics
        cv2.imencode(".png", canvas)[1].tofile(os.path.join(dbg, f"{x0 + min(xs)}_{len(os.listdir(dbg))}_{re.sub(r'[^0-9A-Za-z]', '_', raw)}.png"))
    return txt, (x0 + min(xs), x0 + max(xe))


_DIGIT_LOOKALIKE = str.maketrans("OoDQbGSZBgqAlI|T", "0000665289941117")


HOPE_RECRUIT = (540, 180, 120)   # band origin x, band width, leftmost x (band-relative) the cap can start at
HOPE_RUN = (912, 140, 60)        # same gauge, shorter, in the run HUD's top-right corner (fill starts at x=922)


def rogue_hope(e, frame, gauge=HOPE_RECRUIT, overlay=False):
    """A 希望 gauge: (current, cap) as strings, None when unreadable.

    Recruit page: the bar runs x=550..696, y=21..47; run HUD: x=922..~1050, same rows.  A yellow fill grows from
    the left; the current value is drawn in yellow right after the fill end ("◂3"), the cap in grey at the right
    end ("◂10").  When the bar is full both sit together at the end ("◂6◂6").  Reading them by colour avoids the
    ◂ markers being OCR'd as 1/4."""
    import cv2
    import numpy as np
    x0, width, cap_lo = gauge
    y0, y1 = 21, 48
    band = frame[y0:y1, x0:x0 + width + 22]
    if band.size == 0:
        return None, None
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    hh, ss, vv = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    yellow = (hh >= 14) & (hh <= 36) & (ss >= 100) & (vv >= 110)   # V~150 while the map fades in; background ~50
    # the cap is dim grey on a background that brightens towards the right (60 -> 115): compare each pixel with
    # its own column just above/below the digits instead of using a fixed threshold
    bg = (vv[1].astype(np.int16) + vv[24].astype(np.int16)) // 2
    grey = (ss <= 60) & (vv.astype(np.int16) - bg[None, :] >= 20)
    grey[:3] = grey[-3:] = False
    row = yellow[44 - y0, 10:width - 20]               # bottom row of the bar: only the fill, no digits
    gaps = np.where(~row)[0]
    fill_end = 10 + (int(gaps[0]) if gaps.size else row.size)   # band x of the first non-fill column
    if gaps.size and overlay:
        # (overlay: the caller saw writing lying on the gauge — a recording's bullet comments.)  Yellow again
        # further right, fourteen columns or more in a row: the fill goes on under the writing and ends where the
        # last such run ends.  (Never on a clean gauge: the feet of the yellow digits stand on this row too.)
        run, last = 0, None
        for i in range(int(gaps[0]), row.size):
            run = run + 1 if row[i] else 0
            if run >= 14:
                last = i + 1
        if last is not None:
            while last < row.size and row[last]:
                last += 1
            fill_end = 10 + last
    cur_m = np.zeros_like(yellow)
    a = min(fill_end + 1, yellow.shape[1])
    cur_m[:, a:min(a + 46, yellow.shape[1])] = yellow[:, a:min(a + 46, yellow.shape[1])]
    cur, cur_span = _mask_digits(e, band, cur_m, x0, y0)
    cap_m = np.zeros_like(grey)
    lo = max(a, cap_lo)
    if cur_span:
        lo = max(lo, cur_span[1] - x0)
    cap_m[:, lo:width] = grey[:, lo:width]             # the bar fades out right after the cap
    cap, _ = _mask_digits(e, band, cap_m, x0, y0)
    return (cur or None), (cap or None)


def gauge_coloured(frame, x0, x1, y0=21, y1=48):
    """Something coloured that is not gold lies on a hope gauge band (a stream's gift banner)?  The gauge is gold,
    grey and dark only."""
    if frame is None:
        return False
    import cv2
    band = frame[y0:y1, x0:x1]
    if band.size == 0:
        return False
    hsv = cv2.cvtColor(band, cv2.COLOR_BGR2HSV)
    hh, ss, vv = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    other = (ss >= 90) & (vv >= 120) & ~((hh >= 10) & (hh <= 40))
    return float(other.mean()) > 0.03


def gauge_overlaid(frame, x0, x1, y0=21, y1=48):
    """White text lies on a hope gauge band?  The gauge itself is gold, grey and dark; pure white is not part of it."""
    if frame is None:
        return False
    band = frame[y0:y1, x0:x1]
    return band.size > 0 and float((band.min(axis=2) >= 215).mean()) > 0.03


def parts_over_note(words):
    """' | 零件箱 16/12: 超载, 还要丢 4 件才能移动' for the parts box pages ('' when not over / the count is unread),
    plus the 零件已丢弃 notices on screen."""
    cnt = next((m for d in words if 150 <= _cx(d) <= 270 and 380 <= _cy(d) <= 410 for m in [re.fullmatch(r"(\d{1,2})/(\d{1,2})", d["t"])] if m), None)
    gone = sum(1 for d in words if "零件已丢弃" in d["t"] and d["x"] > 850 and d["y"] < 330)
    out = ""
    if cnt and int(cnt.group(1)) > int(cnt.group(2)):
        out += f" | 零件箱 {cnt.group(0)}: 超载, 还要丢 {int(cnt.group(1)) - int(cnt.group(2))} 件才能移动"
    elif cnt and any("零件数量过多" in d["t"] or "进行丢弃" in d["t"] for d in words):
        out += f" | 零件箱 {cnt.group(0)}: 已经不超载了(顶上的提示条还没消失)"
    if gone:
        out += f" | 右上提示: 零件已丢弃×{gone}(刚丢掉的)"
    return out


def _gauge_words_over(words, xa=552, xb=700):
    """Other writing lies on the digit row of the recruit page's hope gauge between xa and xb (bullet comments of
    a recording)?"""
    for d in words:
        t = d["t"].strip()
        if not CJK.search(t) or t.startswith("希望"):
            continue
        if d["x"] < xb and d["x"] + d["w"] > xa and 24 <= _cy(d) <= 46:
            return True
    return False


def info_rogue_recruit(e, frame, words):
    """Roguelike recruit list (招募券选人): hope, each operator's level and hope cost."""
    try:
        hope, cap = rogue_hope(e, frame, overlay=getattr(e, "frozen", None) is not None and _gauge_words_over(words, 552, 700))
    except Exception:                                   # fall back to the OCR tokens below
        hope = cap = None
    if hope and cap and str(hope).isdigit() and str(cap).isdigit() and int(hope) > int(cap):
        hope = None                                      # (44/19: something lies on the gauge)
    if getattr(e, "frozen", None) is not None and cap and _gauge_words_over(words, 640, 690):
        cap = None                                       # (a bullet comment lies where the cap stands: not trusted)
    if getattr(e, "frozen", None) is not None and (gauge_overlaid(frame, 552, 700) or gauge_coloured(frame, 552, 700)):
        # a recording with something written across the gauge (the stream's title): the current value cannot be
        # trusted; the cap stands at the right end and is kept when it reads cleanly there
        capw = next((re.sub(r"\D", "", d["t"]) for d in words_in(words, (640, 8, 90, 44))
                     if re.fullmatch(r"[◂<‹«]?\d{1,3}", d["t"].strip()) and _cx(d) >= 668), None)
        out = _rogue_recruit_cards(e, frame, words, None, capw)
        if out:
            out[0] = re.sub(r"希望=\?", "希望=?(希望条上盖着直播标题的字, 当前值读不到, 所以不判断“希望不足”)", out[0], count=1)
        return out
    if hope is not None and cap is None:                 # no cap found on the gauge: do the words say "13 … 52"?
        nums = [re.sub(r"\D", "", d["t"]) for d in sorted(words_in(words, (500, 8, 230, 40)), key=lambda d: d["x"])
                if re.fullmatch(r"[◂<‹«]?\d{1,3}", d["t"].strip())]
        if len(nums) == 2 and int(nums[0]) <= int(nums[1]):
            hope, cap = nums
    if hope is not None:
        return _rogue_recruit_cards(e, frame, words, hope, cap)
    # "希望" gauge: the current value sits at the pointer (moves along the bar), the cap at the right end (~675)
    toks = [(d["x"] + d["w"] // 2, re.sub(r"\D", "", d["t"]), d["w"]) for d in sorted(words_in(words, (500, 12, 230, 40)), key=lambda d: d["x"])
            if re.search(r"\d", d["t"])]
    widths = {x: w for x, t, w in toks if t}
    toks = [(x, t) for x, t, w in toks if t]
    hope = cap = None

    def split(t):                                         # "56" -> 5/6, "66" -> 6/6, "910" -> 9/10, "1010" -> 10/10
        if len(t) >= 3 and int(t[-2:]) <= 30 and int(t[:-2]) <= int(t[-2:]):
            return t[:-2], t[-2:]
        if len(t) == 2 and int(t[0]) <= int(t[1]) and int(t) > 20:
            return t[0], t[1]
        return None

    if len(toks) >= 2:
        hope, cap = toks[0][1], toks[-1][1]
        if len(cap) > len(hope) and cap.startswith(hope):  # the cap token swallowed the current value too
            cap = cap[len(hope):]
        elif split(cap):
            cap = split(cap)[1]
    elif len(toks) == 1:
        x, t = toks[0]
        sp = split(t)
        lone_cap = len(t) == 2 and x >= 655 and widths.get(x, 99) <= 40   # two digits at the right end: the cap alone
        if sp and not lone_cap:
            hope, cap = sp
        elif x >= 655:
            cap = t                                      # only the cap was read: the current value equals it when the
            try:                                         # gold fill runs to the end of the bar, else it is unknown
                import cv2
                row = cv2.cvtColor(frame[42:46, 560:640], cv2.COLOR_BGR2HSV)
                full = float(((row[..., 0] >= 14) & (row[..., 0] <= 36) & (row[..., 1] >= 100) & (row[..., 2] >= 110)).mean()) >= 0.7
            except Exception:
                full = False
            hope = t if full else None
        else:
            hope = t
    return _rogue_recruit_cards(e, frame, words, hope, cap)


_CIRCLED = {c: i + 1 for i, c in enumerate("①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳")}
_CIRCLED.update({c: i + 1 for i, c in enumerate("⑴⑵⑶⑷⑸⑹⑺⑻⑼")})
RECRUIT_PANEL_X = 356        # the detail panel on the left covers everything left of this
RECRUIT_LV_OFF = (-188, 44)  # the level circle (LV + number) from the middle of a card's 招募 label
RECRUIT_STAR = {6: "红", 5: "金", 4: "紫", 3: "蓝"}




def oper_names_real(e):
    """Operators proper (the eight classes): what a name on a card / panel / list can be.  oper_names() also holds
    every summon, trap and device of the game ("“斩”", "12面骰子" ...), which must not attract a misread name."""
    return _operator_tables(e)[1]


def oper_rarity(e):
    """{operator name: stars 1-6} from MAA's battle_data.json (cached)."""
    return _operator_tables(e)[2]


def recruit_level(text):
    """The number in a recruit card's level circle from what OCR made of it: '60', 'Lv80', 'v56', and the lone 1
    of an unraised operator, which comes out as ①, 1?, l, I ... -> int 1-90 or None."""
    t = (text or "").strip()
    if not t:
        return None
    if t[0] in _CIRCLED and len(t) <= 2:
        return _CIRCLED[t[0]]
    t = re.sub(r"^[LlIi1][Vv]", "", t)                   # "Lv80", "1v80", "LV80"
    t = re.sub(r"^[Vv]", "", t)                          # "v80"
    t = t.replace("?", "").replace("？", "")
    if t in ("l", "I", "|", "]", "[", "i", "!", "丨"):
        return 1
    d = re.sub(r"\D", "", t.translate(_DIGIT_LOOKALIKE))
    if not d or len(d) > 2:
        d = d[-2:] if d else ""
    if d and 1 <= int(d) <= 90:
        return int(d)
    return None


def recruit_band(frame, ax, ay):
    """Stars of a recruit card from the colour of the band behind its star row (red 6, gold 5, purple 4, blue 3),
    None when the band is not readable; 'sel' when the whole card carries the teal tint of the selected card."""
    import cv2
    import numpy as np
    H, W = frame.shape[:2]
    x0, x1, y0, y1 = int(ax - 40), int(ax + 80), int(ay - 38), int(ay - 24)
    if x0 < 0 or x1 > W or y0 < 0 or y1 > H:
        return None
    body = frame[int(ay + 10):int(ay + 30), int(ax - 75):int(ax - 35)]   # left of the cost: black on a normal card
    if body.size:                                         # (V 26 there; the selected card: H 99, S 219, V 85)
        hb = cv2.cvtColor(body, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(int)
        if np.median(hb[:, 2]) > 55 and np.median(hb[:, 1]) > 120 and 85 <= np.median(hb[:, 0]) <= 112:
            return "sel"
    hsv = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(int)
    h, sat, val = (int(np.median(hsv[:, k])) for k in range(3))
    if val < 35 or sat < 40:
        return None
    if h <= 8 or h >= 170:
        return 6
    if 14 <= h <= 32:
        return 5
    if 125 <= h <= 168:
        return 4
    if 85 <= h <= 112:
        return 3
    return None


def recruit_ring(frame, cx, cy):
    """Is the yellow level circle there (centre cx, cy)?  It is drawn on every card, also when OCR reads nothing in it."""
    import numpy as np
    seg = frame[max(0, int(cy - 16)):int(cy + 16), max(0, int(cx - 16)):int(cx + 16)].astype(int)
    if seg.size == 0:
        return False
    b, g, r = seg[..., 0], seg[..., 1], seg[..., 2]
    return int(((r >= 170) & (g >= 140) & (b <= 130) & (r - b >= 70)).sum()) >= 25


def _recruit_level_one(frame, lx, ly):
    """Recognize the narrow stem and base of a lone 1 inside a level ring.
    Never used for costs or hope. A clipped ring or extra stroke falls back to OCR.
    """
    import cv2
    import numpy as np
    x, y = int(lx), int(ly)
    if (getattr(frame, "shape", ()) != (720, 1280, 3)
            or not (16 <= x <= 1264 and 16 <= y <= 704) or not recruit_ring(frame, x, y)):
        return False
    tile = frame[y-8:y+11, x-8:x+11]
    low, high = _channel_bounds(tile)
    white = ((low > 137) & (high - low < 85)).astype(np.uint8)
    # The tiny yellow ring sometimes includes a pixel or two of the
    # adjacent "Lv". Only ignore an isolated fragment touching the left
    # boundary at its baseline. Keep any other ink, including a second digit.
    if (0 < white[:,0].sum() <= 2 and not white[:,1:4].any()
            and not white[:7,0].any() and not white[12:,0].any()):
        white[:,0] = 0
    left, top, w, h = cv2.boundingRect(white)
    if not (4 <= w <= 7 and 10 <= h <= 12 and abs(2*left+w-19) <= 5 and abs(2*top+h-19) <= 7):
        return False
    ink = white[top:top+h, left:left+w]
    shaft = ink[2:-2]
    rows, cols, foot = shaft.sum(1), shaft.sum(0), ink[-2:].sum(1)
    return bool(rows.min() >= 1 and rows.max() <= 3 and cols.max() >= len(shaft)-1
                and np.count_nonzero(cols) <= 3 and foot.min() >= w-2 and foot.max() >= w-1
                and ink[:2].sum(1).max() >= 2)


def _recruit_cards_by_name(e, frame, words, hope):
    cards, seen_cards, stars = [], [], []
    for d in words:
        cx, cy = d["x"] + d["w"] // 2, d["y"] + d["h"] // 2
        if not (395 <= cx <= 1260 and 160 <= cy <= 620) or d["t"] in ("招募", "临时招募", "进阶", "技能", "分支") or not (CJK.search(d["t"]) or re.search(r"[A-Za-z]{2,}", d["t"])):
            continue
        if d["s"] < 0.85 and not (d["s"] >= 0.5 and _fix_oper_basic(e, d["t"]) in oper_names(e)):
            continue                                      # low confidence: keep it only if it snaps to a real operator ("一芬")
        if re.fullmatch(r"[LlIi1]?[Vv]?\d{1,2}[?？]?", d["t"].strip()):
            continue                                      # a level ("LV80") is not a name (live 11-13: "LV80 希望?")
        if any(w["t"] == "招募" and abs(_cx(w) - cx) < 60 and 8 <= cy - _cy(w) <= 32 for w in words):
            continue                                      # the hope icon + cost under a 招募 label read as one word ("品2")
        cost = next((re.sub(r"\D", "", w["t"]) for w in words if re.search(r"\d", w["t"]) and abs((w["x"] + w["w"] / 2) - cx) < 70
                     and -36 <= (w["y"] + w["h"] / 2) - cy <= -18), None)
        # The card's own "招募" label fixes where its level circle and star band are (the name is centred, its x
        # moves with its length).  Without the label: from the name.
        anc = next(((_cx(w), _cy(w)) for w in words if w["t"] == "招募" and abs(_cx(w) - cx) < 110 and 34 <= cy - _cy(w) <= 62), None)
        lx, ly = (anc[0] + RECRUIT_LV_OFF[0], anc[1] + RECRUIT_LV_OFF[1]) if anc else (cx - 180, cy - 4)
        lv, lv_note = None, ""
        if lx < RECRUIT_PANEL_X + 14:
            lv_note = "(等级被左侧面板挡住: 把列表往右拖一点再读)"
        else:
            tok = next((w for w in words if abs(_cx(w) - lx) <= 24 and abs(_cy(w) - ly) <= 14 and w is not d), None)
            n = recruit_level(tok["t"]) if tok else None
            if n is None and _recruit_level_one(frame,lx,ly):
                n = 1
            elif n is None and hasattr(e, "ocr_line"):
                try:
                    n = recruit_level(e.ocr_line(frame, (lx - 15, ly - 14, 34, 28)) or "")
                except Exception:
                    n = None
            if n is None and recruit_ring(frame, lx, ly):
                # the circle is there and OCR finds no text in it: the lone thin "1" of an operator nobody raised
                # (the detector skips it; every two-digit level in 136 recorded pages was read)
                n, lv_note = 1, ""
            lv = str(n) if n is not None else None
        band = recruit_band(frame, anc[0], anc[1]) if anc else None
        name_fixed = fix_oper(e, d["t"])
        star = band if isinstance(band, int) else oper_rarity(e).get(name_fixed)
        star_src = "色带" if isinstance(band, int) else ("名字查表" if star else "")
        stars.append((name_fixed, star, star_src, lv, band == "sel", "ok", False))
        temp = any("临时招募" in w["t"] and abs((w["x"] + w["w"] / 2) - cx) < 90 and -110 <= (w["y"] + w["h"] / 2) - cy <= -80 for w in words)
        if cost and str(cost).isdigit() and int(cost) > 12:
            cost = None                                   # (no card costs that much: digits of something lying on it)
        ok = "" if cost is None or hope is None or not cost or int(cost) <= int(hope or 0) else "✗希望不足"
        up = any(w["t"] == "进阶" and abs((w["x"] + w["w"] / 2) - cx) < 70 and -60 <= (w["y"] + w["h"] / 2) - cy <= -35 for w in words)
        cards.append(f"{fix_oper(e, d['t'])}{'(临时)' if temp else ''}{'(进阶)' if up else ''}{' Lv' + lv if lv else ' Lv?' + lv_note} 希望{cost if cost not in (None, '') else '?'}{ok}@{cx},{cy}")
        seen_cards.append((fix_oper(e, d["t"]), cx, cy))
    return cards, seen_cards, stars


RECRUIT_LABELS = ("招募", "进阶")                       # the label in the middle of every card (进阶 = you own them: promote)
RECRUIT_TAGS = ("招募", "临时招募", "进阶", "技能", "分支", "随机直升", "临时", "直升")
_NAME_NORM = None


def _norm_name(t):
    return re.sub(r"[\s·.．\-—_'’:：]", "", t).lower()


def _edit1(a, b):
    """Are a and b one edit apart (one character wrong, missing or extra)?"""
    if a == b:
        return False
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la == lb:
        return sum(x != y for x, y in zip(a, b)) == 1
    if la > lb:
        a, b, la, lb = b, a, lb, la
    return any(a == b[:i] + b[i + 1:] for i in range(lb))


_ONE_CHAR_NAMES = {"子": "孑", "铜": "锏", "牛": "吽", "今": "令", "タ": "夕"}   # one-character names OCR reads as a commoner character


_NAME_MISREAD = {"青积": "青枳"}                          # misreadings seen live that two operators' names could explain


def recruit_name(e, cands, cut_left=False, cut_right=False, box=False):
    """The operator a recruit card shows, from what was read in its name box (several readings of the same box).
    box: the readings come from a card's own name box (nothing but a name can stand there): two-character names one
    character off and the one-character look-alikes (子 -> 孑) are resolved too.
    -> (name or None, how): how = 'ok' (a reading is an operator's name), '纠正' (one character off / a stray mark),
    '补全' (the name runs off the screen or under the left panel: the only operator it can be), '名单外' (read
    clearly, but no operator is called that), '没认出'."""
    global _NAME_NORM
    names = oper_names(e)
    if _NAME_NORM is None:
        _NAME_NORM = {}
        for n in sorted(oper_names_real(e)):
            _NAME_NORM.setdefault(_norm_name(n), n)
    cl = []
    for t in cands:
        t = re.sub(r"\s+", "", t or "")
        t0 = t
        t = re.sub(r"^[二一三丨|\-_=:：.·]+", "", t) if t not in names else t   # the tiny CODE-NAME caption left of the name
        t = re.sub(r"^(?:CODE|NAME|CODENAME)+[:：\-]?", "", t, flags=re.I) if not _norm_name(t) in _NAME_NORM else t
        for x in (t, t0):
            if x and x not in cl:
                cl.append(x)
    for t in cl:
        if t in names:
            return t, "ok"
        if _norm_name(t) in _NAME_NORM:
            return _NAME_NORM[_norm_name(t)], "ok"
    for t in cl:
        if t in _NAME_MISREAD and _NAME_MISREAD[t] in names:
            return _NAME_MISREAD[t], "纠正"
        if box and t in _ONE_CHAR_NAMES and _ONE_CHAR_NAMES[t] in names:
            return _ONE_CHAR_NAMES[t], "纠正"
    for t in cl:
        k = _norm_name(t)
        if len(k) < 2:
            continue
        if len(k) >= 3:
            # one character wrong, missing or extra — counted together: two operators that close leave it open
            hit = [n for kk, n in _NAME_NORM.items() if _edit1(kk, k)]
            if len(hit) == 1:
                return hit[0], "纠正"
            if len(hit) > 1:
                continue
        if len(k) >= 4:                                   # OCR stopped early ("预备干员-近"): the only name that starts so
            hit = [n for kk, n in _NAME_NORM.items() if kk.startswith(k) and kk != k]
            if len(hit) == 1:
                return hit[0], "补全"
        if box and len(k) == 2 and not cut_left and not cut_right:
            hit = [n for kk, n in _NAME_NORM.items() if len(kk) == 2 and (kk[0] == k[0]) != (kk[1] == k[1])]
            if len(hit) == 1:                             # one of two characters misread ("青积" -> 青枳), only one candidate
                return hit[0], "纠正"
        if cut_right:
            hit = [n for kk, n in _NAME_NORM.items() if kk.startswith(k) and kk != k]
            if len(hit) == 1:
                return hit[0], "补全"
        if cut_left:
            hit = [n for kk, n in _NAME_NORM.items() if kk.endswith(k) and kk != k]
            if len(hit) == 1:
                return hit[0], "补全"
            if len(k) >= 3:                               # the first visible character is half covered and misread
                hit = [n for kk, n in _NAME_NORM.items() if kk.endswith(k[1:]) and len(kk) >= len(k)]
                if len(hit) == 1:
                    return hit[0], "补全"
    best = max(cl, key=len, default=None)
    if best and not cut_left and not cut_right and len(best) >= 2 and (CJK.search(best) or len(best) >= 3):
        return best, "名单外"
    return best, "没认出"


def _recruit_cost_word(words, ax, ay):
    """The gold icon can be OCR'd as a separate '60', or merged with the price."""
    prices = set()
    for w in words:
        dx = _cx(w) - ax
        if not (-12 <= dx <= 38 and 8 <= _cy(w) - ay <= 32):
            continue
        m = re.fullmatch(r"\D*(1[0-2]|\d)\D*", w["t"])
        if m:
            prices.add(m[1])
    return next(iter(prices)) if len(prices) == 1 else None


def _recover_short_name(e, frame, ax, ay):
    """Isolate the bright name glyphs to the right of CODE-NAME. Avoid
    completing a clipped name or fuzzy-matching text on the adjacent card.
    """
    import cv2
    if getattr(frame, "shape", ()) != (720, 1280, 3) or not 425 <= ax <= 1110 or not 104 <= ay <= 600:
        return None
    x, y = int(ax)-24, int(ay)+34
    ink = cv2.inRange(frame[y:y+27,x:x+109], (150,150,150), (255,255,255))
    left, top, width, height = cv2.boundingRect(ink)
    if not (0 < left <= 14 and 9 <= width <= 65 and 12 <= height <= 24 and 0 < top < 10):
        return None
    readings = []
    for pad in (3,6):
        try:
            readings.append((e.ocr_line(frame, (x+left-pad, y+1-pad//2, width+2*pad, 26+pad)) or "").strip())
        except Exception:
            return None
    a,b = readings
    return a if a and a == b and a in oper_names_real(e) else None


def _recruit_cards(e, frame, words, hope, labels):
    """One entry per card, found by its 招募 / 进阶 label (they sit on a fixed grid); everything else is read at a
    fixed place from the label: cost under it, name below (left edge at -37), level circle at RECRUIT_LV_OFF, star
    band above.  User 11-13: 「要能准确识别每张卡的名字」— the name is read from its own box and matched against
    the operator list; a name that cannot be pinned down is said so, never guessed."""
    cards, seen_cards, stars, plain = [], [], [], []
    for lab in sorted(labels, key=lambda w: (round(_cy(w) / 60), _cx(w))):
        ax, ay = _cx(lab), _cy(lab)
        nx0 = ax - 40                                     # where the name starts
        cut_left = nx0 < RECRUIT_PANEL_X + 4
        row = sorted((w for w in words if 32 <= _cy(w) - ay <= 62 and ax - 62 <= _cx(w) <= ax + 180 and w["t"] not in RECRUIT_TAGS
                      and (CJK.search(w["t"]) or re.search(r"[A-Za-z]{2,}", w["t"]))
                      and not re.fullmatch(r"[LlIi1]?[Vv]?\d{1,2}[?？]?", w["t"].strip())), key=lambda w: w["x"])
        cut_right = (ax + 150 > 1279) or any(w["x"] + w["w"] >= 1270 for w in row)
        cands = []
        if row:
            cands.append("".join(w["t"] for w in row))
            cands += [w["t"] for w in row if w["s"] >= 0.5]
        name, how = recruit_name(e, cands, cut_left, cut_right, box=True)
        if how != "ok" and hasattr(e, "ocr_line"):
            # the detector's reading is no operator name: read the name box by itself (recognition only)
            x0 = max(int(nx0) - 4, RECRUIT_PANEL_X + 2)
            for wd in dict.fromkeys((min(215, 1280 - x0), min(120, 1280 - x0))):
                # Two crops at the right edge can be identical. A second
                # exact read of the *same visible prefix* supplies no new
                # spelling. It cannot by itself complete or select a card.
                if (cut_right and wd <= 120 and len(row) == 1 and row[0].get("s",0) >= .95
                        and getattr(e, "_ui_digits", False) and getattr(e,"fast_ocr",None) is not None):
                    y0 = int(ay)+33
                    try:
                        if e.fast_ocr.label_hint(frame[y0:y0+30,x0:x0+wd], (row[0]["t"],)) == row[0]["t"]:
                            continue
                    except Exception:
                        pass
                try:
                    cands.append(e.ocr_line(frame, (x0, int(ay) + 33, wd, 30)) or "")
                except Exception:
                    pass
            name2, how2 = recruit_name(e, cands, cut_left, cut_right, box=True)
            rank = {"ok": 0, "纠正": 1, "补全": 2, "名单外": 3, "没认出": 4}
            if rank[how2] < rank[how]:
                name, how = name2, how2
            if not row and how == "没认出" and not cut_left and not cut_right and not lab.get("syn"):
                short = _recover_short_name(e, frame, ax, ay)
                if short:
                    name, how = short, "ok"
        if row:
            cx, cy = int((row[0]["x"] + row[-1]["x"] + row[-1]["w"]) / 2), int(_cy(row[0]))
        else:
            cx, cy = int(min(max(ax + 5, RECRUIT_PANEL_X + 20), 1268)), int(ay + 47)
        cost = _recruit_cost_word(words, ax, ay)
        if not cost and frame is not None:
            try:
                cost = _recruit_cost_box(e, frame, ax, ay)
            except Exception:
                cost = None
        lx, ly = ax + RECRUIT_LV_OFF[0], ay + RECRUIT_LV_OFF[1]
        lv, lv_note = None, ""
        if lx < RECRUIT_PANEL_X + 14:
            lv_note = "(等级被左侧面板挡住: 把列表往右拖一点再读)"
        else:
            tok = next((w for w in words if abs(_cx(w) - lx) <= 24 and abs(_cy(w) - ly) <= 14), None)
            n = recruit_level(tok["t"]) if tok else None
            if n in (None, 1) and _recruit_level_one(frame, lx, ly):
                n = 1
            elif (n is None or n < 10) and hasattr(e, "ocr_line"):
                # nothing, or one digit: a second reading of the circle alone (塑心 Lv80 came out as 8)
                try:
                    n2 = recruit_level(e.ocr_line(frame, (lx - 15, ly - 14, 34, 28)) or "")
                except Exception:
                    n2 = None
                if n is None or (n2 is not None and n2 >= 10 and str(n2).startswith(str(n))):
                    n = n2
            if n is None and recruit_ring(frame, lx, ly):
                n = 1                                     # the circle is there, OCR finds nothing: the lone thin "1"
            lv = str(n) if n is not None else None
        band = recruit_band(frame, ax, ay)
        sure = how in ("ok", "纠正", "补全")
        tab = oper_rarity(e).get(name) if sure else None
        star = tab or (band if isinstance(band, int) else None)
        temp = any("临时招募" in w["t"] and abs(_cx(w) - ax) < 110 and -68 <= _cy(w) - ay <= -28 for w in words)
        boost = any("直升" in w["t"] and abs(_cx(w) - ax) < 110 and -68 <= _cy(w) - ay <= -28 for w in words)
        up = lab["t"] == "进阶"
        if cost and str(cost).isdigit() and int(cost) > 12:
            cost = None                                   # (no card costs that much: digits of something lying on it)
        ok = "" if cost is None or hope is None or not cost or int(cost) <= int(hope or 0) else "✗希望不足"
        shown = name if (name and how != "没认出") else "?(名字没认出" + (": " + name if name else "") + ")"
        why = {"纠正": "", "补全": "", "ok": ""}.get(how)
        note = ("(名字被左侧面板挡住一部分)" if cut_left and how in ("没认出", "名单外") else
                "(名字在屏幕右边被截断: 把列表往左拖一点再读)" if cut_right and how in ("没认出", "名单外") else "")
        if lab.get("syn"):
            note += "(这张卡的“招募/进阶”标签被挡住, 按卡片网格的位置补的)"
        cards.append(f"{shown}{'(临时)' if temp else ''}{'(进阶)' if up else ''}{' Lv' + lv if lv else ' Lv?' + lv_note}"
                     f" 希望{cost if cost not in (None, '') else '?'}{ok}{note}@{cx},{cy}")
        plain.append((cost if cost not in (None, "") else None, star, not (temp or boost or up or lab.get("syn"))))
        stars.append((shown, star, "名字查表" if tab else ("色带" if star else ""), lv, band == "sel", how, boost))
        if sure and row and not cut_left and not (how == "纠正" and any(x != name and x.endswith(name) for x in oper_names_real(e))):
            seen_cards.append((name, cx, cy))
    for i, (cost, star, reg) in enumerate(plain):
        # an unread cost: what the other 招募 cards of the same rarity on this page cost (a note — not the value)
        if cost is not None or not star or not reg or " 希望?" not in cards[i]:
            continue
        same = [c for j, (c, st, rg) in enumerate(plain) if j != i and st == star and rg and c is not None]
        if len(same) >= 2 and len(set(same)) == 1:
            cards[i] = cards[i].replace(" 希望?", f" 希望?(没读到; 这一页其它{star}★的招募卡都是希望{same[0]})", 1)
    return cards, seen_cards, stars


def _recruit_missing_labels(e, words, labels):
    """Cards whose 招募 / 进阶 label was not read (a bullet comment lies on it) while their name was: the cards sit
    on a grid, so a column and a row that other labels give say where the label is.  -> synthetic label words
    ("syn": the card is marked as placed by the grid; 招募 or 进阶 cannot be told)."""
    cols, rows = [], []
    for w in labels:
        for arr, v in ((cols, _cx(w)), (rows, _cy(w))):
            if not any(abs(v - u) <= 14 for u in arr):
                arr.append(v)
    real = oper_names_real(e)
    out = []
    for ay in rows:
        for ax in cols:
            if any(abs(_cx(w) - ax) <= 30 and abs(_cy(w) - ay) <= 14 for w in labels):
                continue
            if any(32 <= _cy(w) - ay <= 62 and ax - 62 <= _cx(w) <= ax + 180 and w["t"] in real for w in words):
                out.append({"t": "招募", "x": int(ax) - 20, "y": int(ay) - 10, "w": 40, "h": 20, "s": 0.0, "syn": True})
    return out


def _recruit_cost_box(e, frame, ax, ay):
    """The hope cost of a card read from its own box (right of the gold hope icon, under the label) when the page
    words gave none: a selected card is washed out in blue, a bullet comment runs into the digit.  The bright
    pixels are cut into glyphs at their empty columns; glyphs touching the box's sides (a comment's character)
    are dropped, and what is left must look like one or two digits.  None when nothing clean is left."""
    import cv2
    import numpy as np
    x0, y0 = int(ax) + 6, int(ay) + 12
    if x0 < 0 or x0 + 32 > frame.shape[1] or y0 < 0 or y0 + 22 > frame.shape[0]:
        return None
    g = cv2.cvtColor(frame[y0:y0 + 22, x0:x0 + 32], cv2.COLOR_BGR2GRAY)
    if int(g.max()) - int(g.min()) < 60:
        return None
    thr, _ = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    mask = g > max(thr, int(g.min()) + 50)
    cols = mask.sum(axis=0) >= 2
    segs, st = [], None
    for x in range(mask.shape[1] + 1):
        on = x < mask.shape[1] and bool(cols[x])
        if on and st is None:
            st = x
        elif not on and st is not None:
            segs.append((st, x))
            st = None
    keep, k = np.zeros(mask.shape, bool), 0
    out_segs = [(xa, xb) for xa, xb in segs if xa == 0 or xb >= mask.shape[1]]
    for xa, xb in segs:
        if xa == 0 or xb >= mask.shape[1]:
            continue                                     # runs out of the box: not the cost
        if any(0 <= xa - ob < 4 or 0 <= oa - xb < 4 for oa, ob in out_segs):
            return None                                  # right next to a comment's character: its outline eats the digit
        rows = np.where(mask[:, xa:xb].any(axis=1))[0]
        h, w = int(rows[-1] - rows[0] + 1), xb - xa
        if rows[0] == 0 or rows[-1] == mask.shape[0] - 1 or not (10 <= h <= 20 and 3 <= w <= 13):
            return None                                  # a stroke that is no digit stands where the cost is
        keep[:, xa:xb] = mask[:, xa:xb]
        k += 1
    if not 1 <= k <= 2:
        return None
    txt, _ = _mask_digits(e, frame, keep, x0, y0)
    return txt if txt and len(txt) <= 2 and int(txt) <= 12 else None


def _rogue_recruit_cards(e, frame, words, hope, cap):
    if hope and cap and str(hope).isdigit() and str(cap).isdigit() and int(hope) > int(cap):
        hope = None                                      # (44/19: something lies on the gauge — the current value is not known)
    parts = ["希望=" + (hope if hope else "?") + (f"/{cap}" if cap else "")]
    cards, seen_cards, stars = [], [], []
    labels = [w for w in words if w["t"] in RECRUIT_LABELS and 395 <= _cx(w) <= 1262 and 105 <= _cy(w) <= 600]
    if labels:
        try:
            labels = labels + _recruit_missing_labels(e, words, labels)
        except Exception:
            pass
        cards, seen_cards, stars = _recruit_cards(e, frame, words, hope, labels)
    else:
        cards, seen_cards, stars = _recruit_cards_by_name(e, frame, words, hope)
    try:                                                  # portraits of everyone on offer -> names on the deploy bar later
        import arkbattle
        arkbattle.remember_portraits(e, frame, seen_cards)
    except Exception:
        pass
    if cards:
        parts.append("可招募: " + " | ".join(cards))
    btn = next((d for d in words if "确认招募" in d["t"]), None)
    star_line = None
    if stars:
        # stars per card, in the same order: the colour of the card's band (红 6★ 金 5★ 紫 4★ 蓝 3★), else the name
        tag = {"纠正": "[名字按干员名单纠正过]", "补全": "[名字被截断, 按干员名单补全]", "名单外": "[干员名单里没有这个名字]", "没认出": ""}
        star_line = ("招募卡星级(名字认准的按干员表; 认不准的看卡片色带: 红6★ 金5★ 紫4★ 蓝3★): " + " | ".join(
            f"{n}={'%d★' % st if st else '?★'}{'(色带)' if src == '色带' else ''} Lv{lv if lv else '?'}{' [已选中]' if sel else ''}"
            f"{' [随机直升]' if boost else ''}{tag.get(how, '')}" for n, st, src, lv, sel, how, boost in stars))
    give = next((d for d in words if d["t"] == "放弃"), None)
    keep = next((d for d in words if "把券存下来" in d["t"]), None)
    kept = next((d["t"] for d in words if "已留存" in d["t"]), None)
    keep_fuzzy = None
    if keep is None or len(keep["t"]) > 6:               # read with a character missing / run into other text
        keep_fuzzy = next((d for d in words if re.search(r"把券存.?来|券存下来|把券存下|^把券存", d["t"]) and d["y"] < 60 and d["x"] > 900), None)
        if keep_fuzzy is not None:
            keep = None
    tail = (f"把券存下来@{_c(keep)}({kept or ''}) | " if keep else
            f"把券存下来@1096,20({kept or ''}; 按钮的字和别的字连在一起读成了“{keep_fuzzy['t']}”, 按固定位置) | " if keep_fuzzy else "")         + "点干员卡选中(左侧出现详情)后 "
    tail += f"确认招募@{btn['x'] + btn['w'] // 2},{btn['y'] + btn['h'] // 2}" if btn else "确认招募"
    if give:
        tail += f" | 放弃@{give['x'] + give['w'] // 2},{give['y'] + give['h'] // 2}"
    tail += " | 更多干员: drag 1100,380 500,380 | 招募动画右上角 SKIP: skip"
    if btn and keep and getattr(e, "frozen", None) is not None:
        vx, vy = btn["x"] + btn["w"] / 2 - _cx(keep), btn["y"] + btn["h"] / 2 - _cy(keep)
        # (phones with a notch inset the top and bottom rows by ~16 px in all — 摩根's recording — and read fine:
        # the horizontal distance is what tells a real change of scale)
        if abs(vx - 84) > 6 or abs(vy - 656) > 28:       # a recording drawn at another scale than the device
            tail += (f" | ⚠这一帧的比例和实机不一样(把券存下来→确认招募 相距{vx:.0f},{vy:.0f}px, 实机 84,656): "
                     "卡片上的等级和希望花费是按固定位置读的, 可能不准; 名字可信")
    parts.append(tail)
    out = [" | ".join(parts[:1] + parts[1:2]), parts[-1]] if len(parts) > 2 else [" | ".join(parts)]
    if star_line:
        out.append(star_line)
    try:
        # A corrected name that is the tail of a longer operator name: the front of the name on the card may be
        # hidden or misread (血狼 录播 001456000: a bullet comment over 「予愿」 left 「…洁安洁莉娜」 -> 安洁莉娜).
        real = oper_names_real(e)
        doubt = []
        import arkbattle
        cls_of = lambda x: {r for r in arkbattle.roles_of(x) if r != "Drone"}
        cls_cn = {"Special": "特种", "Support": "辅助", "Caster": "术师", "Medic": "医疗", "Pioneer": "先锋", "Sniper": "狙击",
                  "Tank": "重装", "Warrior": "近卫"}
        fixed = []
        for i, (card, (n, _st, _src, _lv, _sel, how, _b)) in enumerate(zip(cards, stars)):
            if how != "纠正" or not n or n.startswith("?"):
                continue
            longer = sorted(x for x in real if x != n and x.endswith(n))
            mm = re.search(r"@(\d+),(\d+)$", card)
            if not (longer and mm):
                continue
            # the ticket's class: what every card read without correction has in common (three of them at least)
            others = [cls_of(st[0]) for j, st in enumerate(stars) if j != i and st[5] == "ok" and cls_of(st[0])]
            page = set.intersection(*others) if len(others) >= 3 else set()
            fit = [x for x in longer if cls_of(x) & page]
            if len(page) == 1 and not (cls_of(n) & page) and len(fit) == 1 and card.startswith(n):
                full = fit[0]
                cards[i] = full + card[len(n):]
                tab = oper_rarity(e).get(full)
                stars[i] = (full, tab or _st, "名字查表" if tab else _src, _lv, _sel, "职业", _b)
                fixed.append(f"{full}@{mm.group(1)},{mm.group(2)} (卡上只读到“…{n}”; 这一页别的卡都是{cls_cn.get(next(iter(page)), '?')}, "
                             f"{n}不是, {full}是)")
                continue
            doubt.append(f"{n}@{mm.group(1)},{mm.group(2)} 也可能是 {' / '.join(longer)}")
        if fixed:
            # the two lines printed above carry the names: rebuild them with the settled name
            for k, ln in enumerate(out):
                if "可招募: " in ln:
                    out[k] = ln[:ln.index("可招募: ")] + "可招募: " + " | ".join(cards)
                elif ln.startswith("招募卡星级("):
                    tag = {"纠正": "[名字按干员名单纠正过]", "补全": "[名字被截断, 按干员名单补全]", "名单外": "[干员名单里没有这个名字]",
                           "没认出": "", "职业": "[名字前半被挡住, 按这一页的职业补全]"}
                    out[k] = ln[:ln.index("): ") + 3] + " | ".join(
                        f"{n}={'%d★' % st if st else '?★'}{'(色带)' if src == '色带' else ''} Lv{lv if lv else '?'}{' [已选中]' if sel else ''}"
                        f"{' [随机直升]' if boost else ''}{tag.get(how, '')}" for n, st, src, lv, sel, how, boost in stars)
            out.append("招募卡名字按职业补全: " + " | ".join(fixed))
        if doubt:
            out.append("招募卡名字存疑(名字是按干员名单纠正出来的, 而名单里有名字更长、以它结尾的干员: 卡上名字的前半可能被挡住 / 没读全): "
                       + " | ".join(doubt) + " | 按这张卡做决定之前点一下它, 左侧详情里的名字是完整的")
    except Exception:
        pass
    sel = next((d["t"] for d in words if CJK.search(d["t"]) and d["x"] < 200 and 85 <= _cy(d) <= 115), None)
    if sel:                                              # an operator card is selected: its details are on the left
        out.append(f"左侧详情: {intro_name(e, sel)}")
        out.extend(left_panel_skills(frame, words))
    return out


def summary_cells(frame):
    """Icon cells of the run summary's item list (collectibles with a teal ring, parts with a purple halo, in a grid
    of 7 columns; the grid scrolls, and recordings draw it at slightly different scales, so the pitch and the origin
    are measured from the icons themselves).  -> [{"x", "y", "r", "k", "crop"}] row by row, [] when there is no grid."""
    import cv2
    import numpy as np
    if frame is None:
        return []
    # Keep the original full-sized morphology and its border handling.
    # Pixels outside the item list were always cleared before that pass.
    raw = np.zeros(frame.shape[:2], dtype=np.uint8)
    roi = frame[190:665, 255:1165]
    if not roi.size:
        return []
    mn, mx = _channel_bounds(roi)
    mn, mx = mn.astype(np.int16), mx.astype(np.int16)
    raw[190:665, 255:1165] = (mx > 120) & ((mx - mn > 60) | (mn > 150))
    mask = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    n, _, st, cen = cv2.connectedComponentsWithStats(mask, 8)
    blobs = [(float(cen[i][0]), float(cen[i][1])) for i in range(1, n)
             if st[i][4] >= 1800 and 55 <= st[i][2] <= 135 and 55 <= st[i][3] <= 135]
    if len(blobs) < 4:
        return []
    dxs = [abs(a[0] - b[0]) for a in blobs for b in blobs if a < b and abs(a[1] - b[1]) <= 14 and 95 <= abs(a[0] - b[0]) <= 140]
    dys = [abs(a[1] - b[1]) for a in blobs for b in blobs if a < b and abs(a[0] - b[0]) <= 14 and 92 <= abs(a[1] - b[1]) <= 128]
    if len(dxs) < 2:
        return []
    px = float(np.median(dxs))
    py = float(np.median(dys)) if dys else px * 0.886
    bx, by = blobs[0]
    x0 = float(np.median([x - round((x - bx) / px) * px for x, _ in blobs]))
    y0 = float(np.median([y - round((y - by) / py) * py for _, y in blobs]))
    while x0 - px >= 290:
        x0 -= px
    while y0 - py >= 215:
        y0 -= py
    half = int(px * 0.47)
    cells = []
    for r in range(6):
        cy = int(round(y0 + r * py))
        if cy > 650:
            break
        for k in range(7):
            cx = int(round(x0 + k * px))
            if cx > 1150:
                break
            q = int(px * 0.3)
            if raw[max(0, cy - q):cy + q, cx - q:cx + q].mean() < 0.15:      # an empty place of the grid
                continue
            cells.append({"x": cx, "y": cy, "r": r, "k": k,
                          "crop": frame[max(0, cy - half):cy + half, max(0, cx - half):cx + half].copy()})
    return cells if len(cells) >= 4 else []


def summary_items_line(e, frame, words):
    """The item list page of the run summary -> one line, or None when the frame shows no icon grid."""
    cells = summary_cells(frame)
    if not cells:
        return None
    big = next((d for d in sorted(words, key=lambda d: -d["h"]) if d["x"] < 260 and d["h"] >= 36 and re.fullmatch(r"\d{1,3}", d["t"])
                and 150 <= _cy(d) <= 520), None)
    try:
        import arkicons
    except Exception:
        arkicons = None
    items = []
    matches = arkicons.identify_many([c["crop"] for c in cells]) if arkicons else [None] * len(cells)
    for c, res in zip(cells, matches):
        cnt = next((d["t"] for d in sorted(words, key=lambda d: abs(_cx(d) - c["x"] - 42) + abs(_cy(d) - c["y"] - 35))
                    if re.fullmatch(r"\d{1,2}", d["t"]) and 22 <= _cx(d) - c["x"] <= 62 and 18 <= _cy(d) - c["y"] <= 52), "")
        if not cnt:
            try:
                cnt = _white_digits(e, frame, c["x"] + 26, c["y"] + 20, 36, 32)
                cnt = cnt if cnt and len(cnt) <= 2 and cnt != "0" else ""
            except Exception:
                cnt = ""
        if res and res["name"]:
            nm = res["name"] + (f"(或 {' / '.join(res['or'])}: 图标几乎一样)" if res["or"] else "")
        else:
            nm = f"?(最像 {res['best']}, 没认准)" if res else "?"
        items.append(nm + (f"×{cnt}" if cnt else "") + f"@{c['x']},{c['y']}")
    return ("结算·带出的物品清单" + (f": 共{big['t']}件(左边的大数字, 叠放的算多件)" if big else "(左边的总数没读到)")
            + f" | 这一屏{len(cells)}格(从左到右从上到下; 名字是按图标认的, ?=没认准, ×N=右下角的叠放数): " + " | ".join(items)
            + " | 清单比一屏长时: swipe 700,560 700,260 往下看")


RUNLOG_RE = re.compile(r"^(您|获得|失去了|招募干员|进阶了干员|消耗了|使用了|触发了|以\d+源石锭|进入|在.{2,12}进行了|干员.{1,10}(离队|归队))")


def runlog_fix(e, t):
    """A sentence of the 数据回溯 log with its names snapped to the game's (items, operators); unknown forms unchanged."""
    t = t.strip().replace("获得丁", "获得了").replace("失去丁", "失去了").replace("触发丁", "触发了")
    it = lambda n: fix_item(n.strip("“”\"' "))
    op = lambda n: intro_name(e, n)
    for pat, fn in ((r"^(获得收藏品)(.+)$", lambda m: m.group(1) + it(m.group(2))),
                    (r"^(获得了零件|失去了零件|失去收藏品|失去了收藏品)(.+)$", lambda m: m.group(1) + it(m.group(2))),
                    (r"^(触发了零件)(.+?)(的效果)$", lambda m: m.group(1) + it(m.group(2)) + m.group(3)),
                    (r"^(消耗了\d+源石锭购买了)(.+)$", lambda m: m.group(1) + it(m.group(2))),
                    (r"^(以\d+源石锭在商店卖掉了(?:零件|收藏品))(.+)$", lambda m: m.group(1) + it(m.group(2))),
                    (r"^(使用了加工品)(.+?)(前往了节点)(.+)$", lambda m: m.group(1) + it(m.group(2)) + m.group(3) + m.group(4)),
                    (r"^(招募干员|进阶了干员|临时招募干员)(.+)$", lambda m: m.group(1) + op(m.group(2))),
                    (r"^(您选择)(.+?)(进行探索)$", lambda m: m.group(1) + op(m.group(2)) + m.group(3)),
                    (r"^(干员)(.+?)(远行归来)$", lambda m: m.group(1) + op(m.group(2)) + m.group(3))):
        m = re.match(pat, t)
        if m:
            try:
                return fn(m)
            except Exception:
                return t
    return t


def runlog_lines(e, words):
    """The 数据回溯 playback -> info lines, or None when this is not it.  Lines stand centred at x~639, one node's
    lines 34 px apart, nodes ~150 px apart; a line cut by the top / bottom edge is left out (it is whole in the
    neighbouring frame)."""
    skip = next((d for d in words if d["t"].upper().startswith("SKIP") and d["x"] > 1100 and d["y"] < 110), None)
    rows = [d for d in sorted(words, key=lambda d: d["y"]) if 540 <= _cx(d) <= 740 and CJK.search(d["t"]) and 4 <= len(d["t"]) <= 36 and d["h"] <= 34
            and not re.search(r"实践者名单|历时\d|见证了\d|^[“\"]", d["t"])]
    log = [d for d in rows if RUNLOG_RE.match(d["t"])]
    if skip is None or len(log) < 2 or len(log) * 2 < len(rows):
        return None
    blocks = []                                           # lines 34 px apart belong together; a block needs a log sentence
    for d in rows:
        if blocks and _cy(d) - _cy(blocks[-1][-1]) <= 55:
            blocks[-1].append(d)
        else:
            blocks.append([d])
    rows = [d for b in blocks if any(RUNLOG_RE.match(x["t"]) for x in b) for d in b]
    whole = [d for d in rows if 22 <= _cy(d) <= 700]
    cut = len(rows) - len(whole)
    if not whole:
        return None
    parts, prev = [], None
    for d in whole:
        sep = "" if prev is None else (" ‖ " if _cy(d) - _cy(prev) > 55 else " | ")
        parts.append(sep + f"{runlog_fix(e, d['t'])}@{int(_cy(d))}")
        prev = d
    return [f"数据回溯·事件记录(结算后自动向上滚的整局日志, 游戏自己记的; 约每秒滚 87px): 这一屏 {len(whole)} 条完整的"
            + (f" + {cut} 条被上下边缘截断的(没列, 在相邻帧里是完整的)" if cut else "")
            + f" | 跳过: SKIP@{_c(skip)}(要读完整日志就别点: 每秒 see 一次, 用每条后面的 @y 对齐相邻两帧)",
            "事件记录(从上到下; ‖=换了一个节点 / 一段; @后是这一行的y): " + "".join(parts)]


def info_rogue_summary(e, frame, words):
    """End-of-run report: ending title (信息丢失 = the run failed), who/when/where, team and collectible counts,
    then the score table (count on the left of each label, points on the right) and any 蚀刻章 earned."""
    runlog = runlog_lines(e, words)
    if runlog:                                            # ---- 数据回溯: the run's own log, scrolling
        return runlog
    unlock = next((d for d in words if re.search(r"新解锁\d+个收藏品", d["t"])), None)
    if unlock is not None:                                # page "本次探索新解锁N个收藏品": names with their unlock rule
        known = _rogue_names()[0]
        got = [fix_item(d["t"]) for d in sorted(words, key=lambda d: (round(_cy(d) / 40), d["x"]))
               if _cy(d) > _cy(unlock) + 30 and fix_item(d["t"]) in known]
        sample = next((re.sub(r"\D", "", d["t"]) for d in words if d["t"].startswith("+") and re.search(r"\d", d["t"])), "")
        return [f"本次探索新解锁收藏品: {unlock['t']}: " + " ".join(got)
                + (f" | 获得源流样本+{sample}" if sample else "") + " | 点空白继续: tap 640,600"]
    parts = []
    grid = summary_items_line(e, frame, words)
    end = next((d["t"] for d in words if 560 <= _cx(d) <= 740 and 112 <= _cy(d) <= 150 and CJK.search(d["t"])), "")         or next((d["t"] for d in words if any("见证了" in w["t"] for w in words) and 560 <= _cx(d) <= 740 and 95 <= _cy(d) < 112
                 and CJK.search(d["t"]) and 3 <= len(d["t"]) <= 8), "")
    if end:
        parts.append("结局=" + ("信息丢失(本局失败)" if re.search(r"息.?失", end) else end))
    parts += [d["t"] for d in sorted(words, key=lambda d: d["y"]) if re.search(r"驻足在|历时|抵达|见证了", d["t"])]
    quote = next((d["t"] for d in words if 265 <= _cy(d) <= 310 and len(d["t"]) >= 8 and CJK.search(d["t"]) and d["x"] > 250), "")
    if quote:
        parts.append(f"“{quote}”")
    ops, col = first(words, (140, 460, 90, 60), r"^\d+$"), first(words, (140, 645, 90, 60), r"^\d+$")
    if ops or col:
        parts.append((f"干员{ops}名 " if ops else "") + (f"收藏品{col}个" if col else ""))
    rows = []
    for lab in sorted((d for d in words if 230 <= _cx(d) <= 380 and 150 <= _cy(d) <= 640 and re.search(r"[一-鿿]{3,}", d["t"])
                       and not re.search(r"驻足|历时|只知", d["t"])), key=lambda d: d["y"]):
        same = [d for d in words if abs(_cy(d) - _cy(lab)) < 12 and re.search(r"\d", d["t"])]
        cnt = next((re.sub(r"\D", "", d["t"]) for d in same if d["x"] + d["w"] <= lab["x"] + 5), "")
        pts = next((re.sub(r"\D", "", d["t"]) for d in same if d["x"] >= lab["x"] + lab["w"]), "")
        rows.append(f"{lab['t']}{cnt or ''}" + (f"({pts}分)" if pts else ""))
    if rows:
        parts.append("计分: " + " ".join(rows))
    badge = next((d for d in words if "蚀刻章" in d["t"]), None)
    if badge:
        nm = next((d["t"] for d in words if 0 < _cy(d) - _cy(badge) <= 40 and abs(_cx(d) - _cx(badge)) < 120), "")
        parts.append(f"获得蚀刻章{nm}")
    return ["本次探索结算页" + (": " + " | ".join(parts) if parts else "") + " | 点空白/右下继续翻页: tap 640,600, 直到回到主题主界面"] \
        + ([grid] if grid else [])


DIFF_STEP = 152                                           # px between two levels of the 保密等级 list


def info_rogue_difficulty(e, frame, words):
    """保密等级 (difficulty) list: big numbers one under the other, one level apart, the chosen one in the green band
    with 选择 at its right.  The big digits are read badly (a red dot and a ▶ next to the chosen one, green ornaments
    over others: 10 came out as 7, 9 was missed — live 11-11 18:12), so every row votes for the middle level
    (row k below the middle = middle − k) and the list is rebuilt from the vote."""
    pick = next((d for d in words if d["t"] == "选择" and d["x"] > 1100), None)
    req = next((d["t"] for d in words if "通过" in d["t"] and "保密等级" in d["t"]), None)
    y_mid = int(_cy(pick)) if pick else 379
    rows = [k for k in range(-2, 3) if 150 <= y_mid + k * DIFF_STEP <= 690]
    reads, votes = {}, {}
    for k in rows:
        yk = y_mid + k * DIFF_STEP
        w = next((d for d in words if 430 <= _cx(d) <= 640 and abs(_cy(d) - yk) <= 45 and re.fullmatch(r"\d{1,2}", d["t"])), None)
        val = int(w["t"]) if w else None
        if val is None and frame is not None:
            try:
                raw = re.sub(r"\D", "", _cached_ocr(e, frame, (430, max(0, yk - 72), 215, 144)).translate(_DIGIT_LOOKALIKE))
                val = int(raw) if raw and len(raw) <= 2 else None
            except Exception:
                val = None
        if val is not None and 0 <= val <= 18:
            reads[k] = val
            votes[val + k] = votes.get(val + k, 0) + 1
    mid, agree = None, 0
    if votes:
        mid = max(votes, key=lambda v: (votes[v], v == reads.get(0)))
        agree = votes[mid]
    locked = {}
    if frame is not None:
        import numpy as np
        for k in rows:
            yk = y_mid + k * DIFF_STEP
            crop = frame[max(0, yk - 60):yk + 60, 440:640].astype(np.int16)
            b, g, r = crop[..., 0], crop[..., 1], crop[..., 2]
            green = int(((g >= 120) & (g - r >= 25) & (g - b >= 60)).sum())
            low, high = _channel_bounds(crop)
            grey = int(((low >= 110) & (high - low <= 25)).sum())
            locked[k] = green < 150 and grey >= 300
    if mid is None:                                       # nothing readable: the old raw list
        levels = sorted((d for d in words_in(words, (480, 180, 100, 540)) if re.fullmatch(r"\d{1,2}", d["t"])), key=lambda d: d["y"])
        line = "保密等级(难度)列表: " + " ".join(f"{d['t']}@{_c(d)}" for d in levels)
    else:
        line = "保密等级(难度)列表: " + " ".join(f"{mid - k}@521,{y_mid + k * DIFF_STEP}" for k in rows if mid - k >= 0)
    if pick:
        line += f" | 选择@{_c(pick)} (选中间那一档)"
    if req:
        line += f" | 解锁条件: {req}"
    line += " | 上下滑动切换档位: swipe 530,300 530,450 或反向"
    if mid is not None:
        sure = agree >= 2 or (agree == 1 and len(reads) == 1)
        fixed = [f"第{'上' if k < 0 else '下'}{abs(k)}档读成{v}" if k else f"中间读成{v}" for k, v in sorted(reads.items()) if v + k != mid]
        line += (f" | 当前选中(中间那一档)={mid}{'' if sure and agree >= 2 else '?'}"
                 + (f" (相邻档互相校验: {agree}/{len(reads)} 档一致" + (", 已纠正 " + " ".join(fixed) if fixed else "") + ")")
                 + ("" if agree >= 2 else " — 只有一档读得出, 没法校验: 滑一下再 see"))
        eff = []
        for k in rows:
            lv = mid - k
            if lv < 0:
                continue
            yk = y_mid + k * DIFF_STEP
            txt = "".join(d["t"].lstrip("◆ ") for d in sorted(words, key=lambda d: (d["y"], d["x"]))
                          if 680 <= d["x"] <= 1040 and abs(_cy(d) - yk) <= 62 and CJK.search(d["t"]))
            need = re.search(r"通过.?保密等级.{0,3}?(\d+).?", txt)
            if need:
                txt = txt.replace(need.group(0), "")
            eff.append(f"{lv}{'🔒未解锁' if locked.get(k) or need else ''}" + (f"(要先通过保密等级{need.group(1)})" if need else "")
                       + (f": {txt[:60]}" if txt else ""))
        line += " | 各档: " + " ; ".join(eff)
    return [line]


_BATTLE = None


_STAGE_OBJ = None


def stage_objects_line(level):
    """What the level itself puts on the field (data/rogue_stage_objects.json): the "chests" (恶笼草 / 畸变恶笼草 /
    箱型恶笼草 / 丰饶树冢 — one of each random group shows up) and fixed things (源石祭坛 …), with their tiles."""
    global _STAGE_OBJ
    if _STAGE_OBJ is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_stage_objects.json"), encoding="utf-8") as f:
                _STAGE_OBJ = json.load(f)
        except (OSError, ValueError):
            _STAGE_OBJ = {}
    items = [o for o in _STAGE_OBJ.get(level or "", []) if o.get("spawns") and o.get("row") is not None]
    if not items:
        return ""
    groups, fixed = {}, []
    for o in items:
        if o.get("group"):
            groups.setdefault(o["group"], []).append(o)
        else:
            fixed.append(o)
    parts = []
    for gk in sorted(groups):
        tot = sum((o.get("weight") or 0) for o in groups[gk]) or 1
        parts.append("宝箱位(随机出其中一个): " + " / ".join(
            f"{o['name']}@{o['row']},{o['col']}({round(100 * (o.get('weight') or 0) / tot)}%)" for o in sorted(groups[gk], key=lambda o: -(o.get("weight") or 0))))
    if fixed:
        parts.append("固定: " + " ".join(f"{o['name']}@{o['row']},{o['col']}" for o in fixed))
    return "关卡物件(游戏数据, 行,列 行0在最下; 画面上有没有/血量以画面为准): " + " | ".join(parts)


def _battle_data():
    """data/rogue_stages.json: per-stage spawn groups + per-enemy stats (built by dev/tools/build_battle_data.py)."""
    global _BATTLE
    if _BATTLE is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_stages.json"), encoding="utf-8") as f:
                _BATTLE = json.load(f)
        except (OSError, ValueError):
            _BATTLE = {"stages": {}, "enemies": {}}
    return _BATTLE


def snap_stage(name):
    """A stage name read with ONE wrong character -> the stage of the game data it can only be; else unchanged."""
    name = (name or "").strip()
    try:
        stages = _battle_data()["stages"]
    except Exception:
        return name
    if not name or name in stages:
        return name
    near = [k for k in stages if len(k) == len(name) and sum(a != b for a, b in zip(k, name)) == 1]
    return near[0] if len(near) == 1 else name


def remember_stage(e, name, kind=""):
    """Remember the stage we are about to fight (loading card / node panel / result page) for the battle info.
    Offline `load` frames never touch it: arkd is shared with a live session."""
    if not name:
        return
    name = name.strip()
    if name not in _battle_data()["stages"]:
        return
    attr = "last_stage" if getattr(e, "frozen", None) is None else "frozen_stage"   # offline frames keep their own
    prev = getattr(e, attr, None)
    if prev and prev[0] == name and not kind:
        kind = prev[1]                                  # the loading card has no kind; keep the node panel's
    setattr(e, attr, (name, kind))
    setattr(e, attr + "_seq", getattr(e, attr + "_seq", 0) + 1)   # a new battle: arkbattle restarts its field tracking
    # Offline test controllers may supply screenshots without using "load".
    # Keep that session's stage in memory only, even when frozen is None.
    if attr == "last_stage" and not os.environ.get("ARKFAST_OFFLINE"):
        try:
            import json
            import time
            p = os.path.expanduser("~/.arkfast/cache/last_stage.json")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"name": name, "kind": kind, "t": time.time()}, f, ensure_ascii=False)
        except OSError:
            pass


_LV = {"BOSS": "BOSS", "ELITE": "精英", "NORMAL": ""}


def _fmt_enemy(name, n=None):
    s = _battle_data()["enemies"].get(name, {})
    lv = _LV.get(s.get("lv", ""), "")
    stats = " ".join(f"{k}{v}" for k, v in (("生命", s.get("hp")), ("攻", s.get("atk")), ("防", s.get("def")), ("抗", s.get("res"))) if v is not None)
    extra = (" 飞行" if s.get("fly") else "") + (f" 重量{s['weight']}" if s.get("weight") else "")
    return f"{name}{'×' + str(n) if n else ''}[{lv + ' ' if lv else ''}{stats}{extra}]"


_STAGE_RAND = None


def _stage_rand():
    """data/rogue_stage_rand.json: {stage: {random group key: [{"w": weight, "e": {enemy: count}}, ...]}} — one
    option per key is drawn by weight (built by dev/tools/build_stage_rand.py)."""
    global _STAGE_RAND
    if _STAGE_RAND is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_stage_rand.json"), encoding="utf-8") as f:
                _STAGE_RAND = json.load(f)
        except (OSError, ValueError):
            _STAGE_RAND = {}
    return _STAGE_RAND


def kill_target_ways(name, groups, base, target):
    """How a kill target above the fixed spawns can come about: [(text, odds or None)], most likely first.
    extra = target - base is looked for in: the random groups (each key draws one option; the odds of every total
    are worked out), the hounds 追猎 sends (groups shsdgo*: none, one, or several of them), or both together."""
    extra = target - base
    if extra <= 0:
        return []
    dist = {0: 1.0}                                      # enemies added by the random groups -> probability
    names = {}                                           # total added -> enemy names that can be in it
    for key, opts in (_stage_rand().get(name) or {}).items():
        wsum = float(sum(o["w"] for o in opts)) or 1.0
        nd, nn = {}, {}
        for o in opts:
            k = sum(o["e"].values())
            for tot, p in dist.items():
                nd[tot + k] = nd.get(tot + k, 0.0) + p * o["w"] / wsum
                nn.setdefault(tot + k, set()).update(names.get(tot, ()), o["e"])
        dist, names = nd, nn
    chase = sorted((k, sum(v.values()), "/".join(v)) for k, v in groups.items() if k.startswith("shsdgo"))
    sets = {0: ""}                                       # hounds added -> which groups
    for k, n, nm in chase:
        for tot, txt in list(sets.items()):
            sets.setdefault(tot + n, (txt + "+" if txt else "") + k)
    hound = next((nm for _, _, nm in chase), "猎犬proto")
    ways = []
    for h, txt in sorted(sets.items()):
        r = extra - h
        if r < 0 or r not in dist or (h == 0 and r == 0):
            continue
        parts = []
        if h:
            parts.append(f"追猎来的{hound}×{h}")
        if r:
            parts.append(f"随机出怪组多出{r}只({'/'.join(sorted(names.get(r, ()))) or '?'}; 抽到这么多的概率约{dist[r] * 100:.1f}%)")
        ways.append((" + ".join(parts), dist[r] if r else 1.0, h))
    ways.sort(key=lambda w: (-(w[1] if not w[2] else w[1] * 0.999), w[2]))
    return [(w[0], w[1]) for w in ways[:4]]


def battle_enemies(e, kills, target):
    """Info lines about the enemies of the remembered stage, using the HUD kill target to pick the spawn groups."""
    st = getattr(e, "last_stage" if getattr(e, "frozen", None) is None else "frozen_stage", None)
    if not st:
        return []
    name, kind = st
    stage = _battle_data()["stages"].get(name)
    if not stage:
        return []
    g = stage["groups"]
    if g and all(k.startswith("rand:") for k in g) and not target:
        # a duel stage (搏杀 / 共斗): every spawn is a random group — the opponents are drawn in the prep phase
        return [f"关卡={name}{'(' + kind + ')' if kind else ''} 敌人(对决关: 对手是预备环节里随机抽的, 点“刷新敌人”可以换; "
                "关卡数据里没有固定出怪, 也没有击杀目标 — 看画面上是谁, 用 `选中敌人` 的面板读它的数值)"]
    opt = [k for k in ("normal", "raid", "hard") if k in g]
    combos = [("",)] + [("", k) for k in opt] + [("", a, b) for i, a in enumerate(opt) for b in opt[i + 1:]]
    total = lambda c: sum(sum(g.get(k, {}).values()) for k in c)
    pick = next((c for c in combos if target and total(c) == target), None)
    note = ""
    ways = []
    if pick is None:
        pick = ("", "raid") if "紧急" in (kind or "") and "raid" in g else (("", "normal") if "normal" in g else ("",))
        if target:
            try:                                         # the difference may be random groups / the hounds of 追猎
                ways = kill_target_ways(name, g, total(pick), target)
                if not ways:
                    alt = next((c for c in combos if c != pick and kill_target_ways(name, g, total(c), target)), None)
                    if alt is not None:
                        pick, ways = alt, kill_target_ways(name, g, total(alt), target)
            except Exception:
                ways = []
        note = (f"(固定出的{total(pick)}只; 击杀目标{target}比它多{target - total(pick)}只, 来源见“击杀目标怎么来的”一行)" if ways
                else f"(数据合计{total(pick)}, 与击杀目标{target or '?'}不一致, 仅供参考)")
    roster = defaultdict_int()
    for k in pick:
        for nm, n in g.get(k, {}).items():
            roster[nm] += n
    order_key = {nm: i for i, nm in enumerate(x[1] for x in stage["order"])}
    lvrank = lambda nm: {"BOSS": 0, "ELITE": 1}.get(_battle_data()["enemies"].get(nm, {}).get("lv"), 2)
    items = sorted(roster.items(), key=lambda kv: (lvrank(kv[0]), order_key.get(kv[0], 99)))
    out = [f"关卡={name}{'(' + kind + ')' if kind else ''} 敌人{note}: " + " | ".join(_fmt_enemy(nm, n) for nm, n in items)]
    if ways:
        out.append(f"击杀目标怎么来的(按关卡数据推, 不是看出来的): 固定{total(pick)} + " + " | 或 固定{0} + ".format(total(pick)).join(w[0] for w in ways)
                   + f" = {target} | 具体是哪一种要看场上出了什么")
    obj = stage_objects_line(stage.get("level"))
    if obj:
        out.append(obj)
    chase = sorted({nm for k, v in g.items() if k.startswith("shsdgo") for nm in v})
    rnd = sorted({nm for k, v in g.items() if k.startswith("rand:") for nm in v})
    tail = []
    if chase:
        tail.append("追猎时会来: " + " ".join(chase))
    if rnd:
        tail.append("可能随机出1只: " + "/".join(rnd))
    abil = [f"{nm}: {_battle_data()['enemies'][nm]['ability']}" for nm, _ in items
            if lvrank(nm) < 2 and _battle_data()["enemies"].get(nm, {}).get("ability")]
    if abil:
        tail.append("精英/BOSS能力: " + "；".join(abil))
    if tail:
        out.append(" | ".join(tail))
    # spawn order of the picked groups, consecutive identical entries merged, with the kill progress marked
    seq, cum, marked = [], 0, False
    for t, nm, n, grp, pos in stage["order"]:
        if grp not in pick:
            continue
        if seq and seq[-1][1] == nm and abs(seq[-1][0] - t) <= 3:
            seq[-1][2] += n
            continue
        seq.append([t, nm, n, pos])
    parts = []
    for t, nm, n, pos in seq:
        cum += n
        parts.append(f"{int(t)}s {nm}×{n}" + (f"({pos})" if pos else ""))
        if kills is not None and not marked and cum > kills:
            parts[-1] += " ←击杀进度"
            marked = True
    if parts:
        out.append("出怪顺序(秒,起点行,列): " + " → ".join(parts[:18]) + (" …" if len(parts) > 18 else ""))
    return out


def stage_brief(name, kind=""):
    """One line about a stage before entering it (map node panel): enemy count, elites/boss, chase/random extras."""
    stage = _battle_data()["stages"].get(name)
    if not stage:
        return ""
    g = stage["groups"]
    pick = ("", "raid") if "紧急" in (kind or "") and "raid" in g else (("", "normal") if "normal" in g else ("",))
    roster = defaultdict_int()
    for k in pick:
        for nm, n in g.get(k, {}).items():
            roster[nm] += n
    en = _battle_data()["enemies"]
    if not roster:                                       # e.g. 搏杀: a duel where you pick the opponent, no fixed waves
        return f"关卡数据({name}): 关卡文件里没有固定出怪(选对手的对决关等), 敌人看面板说明或点 敌方情报"
    strong = [f"{_LV.get(en.get(nm, {}).get('lv'), '')}{nm}×{n}" for nm, n in roster.items() if en.get(nm, {}).get("lv") in ("BOSS", "ELITE")]
    rest = [f"{nm}×{n}" for nm, n in sorted(roster.items(), key=lambda kv: -kv[1]) if en.get(nm, {}).get("lv") not in ("BOSS", "ELITE")]
    fly = [nm for nm in roster if en.get(nm, {}).get("fly")]
    line = f"关卡数据({name}{'·紧急' if '紧急' in (kind or '') else ''}): 敌人约{sum(roster.values())}"
    if strong:
        line += " | 精英/BOSS: " + " ".join(strong)
    if rest:
        line += " | 其余: " + " ".join(rest[:6])
    if fly:
        line += " | 飞行: " + " ".join(fly)
    abil = [f"{nm}: {en[nm]['ability']}" for nm in roster if en.get(nm, {}).get("lv") in ("BOSS", "ELITE") and en.get(nm, {}).get("ability")]
    if abil:
        line += " | 能力: " + "；".join(abil)[:220]
    return line + " | 进战斗后 info 会列出完整名单和出怪顺序"


def defaultdict_int():
    from collections import defaultdict
    return defaultdict(int)


def selected_unit(words):
    """The unit panel on the left after tapping an operator (or an enemy) in battle."""
    stats = {}
    for d in words:
        if d["x"] > 420 or not 200 <= _cy(d) <= 340:
            continue
        for lab, key in (("攻击", "攻"), ("防御", "防"), ("法抗", "抗"), ("阻挡", "阻挡")):
            m = re.search(lab + r"\s*(\d+)", d["t"])
            if m and key not in stats:
                stats[key] = m.group(1)
    if len(stats) < 2:
        return None
    name = next((d["t"] for d in sorted(words, key=lambda d: d["y"]) if d["x"] < 260 and 170 <= _cy(d) <= 215
                 and (CJK.search(d["t"]) or re.fullmatch(r"[A-Za-z][A-Za-z\- ]+", d["t"])) and d["h"] >= 18
                 and not re.search(r"攻击|防御|法抗|阻挡|生命|ENEMY|点击|拖回", d["t"])), None)
    hp = next((m.group(0) for d in words if d["x"] < 480 and 300 <= _cy(d) <= 360 for m in [re.search(r"\d{2,6}/\d{2,6}", d["t"])] if m), None)
    return name, stats, hp


def _blue_digits(e, frame, x, y, w, h):
    """Digits drawn in the HUD's light blue (the current 目标生命 on the result page) inside a box."""
    import numpy as np
    x, y = max(0, int(x)), max(0, int(y))
    crop = frame[y:y + h, x:x + w]
    if crop.size == 0:
        return ""
    b, g, r = (crop[:, :, i].astype(np.int16) for i in range(3))
    blue = (b >= 150) & (b - r >= 70) & (g - r >= 25)
    if blue.sum() < 60:
        return ""
    try:
        got, _ = _mask_digits(e, crop, blue, x, y)       # (tight box, enlarged: lone glyphs read far better)
    except Exception:
        got = ""
    if got:
        return got
    canvas = np.full((h + 24, w + 24, 3), 255, np.uint8)
    canvas[12:12 + crop.shape[0], 12:12 + crop.shape[1]][blue] = 0
    return re.sub(r"\D", "", _cached_ocr(e, canvas, (0, 0, w + 24, h + 24)).replace("O", "0").replace("o", "0"))


def result_values(e, frame, words):
    """The three boxes of the battle result page: 目标生命值 (now/cap), 护盾值, 本次作战 (life change of this battle),
    each number standing 25-75 px under its label.  A number the OCR missed is read again as white digits; one that
    still cannot be read is printed as ? (never guessed).  -> one line or None."""
    lab = {}
    for d in sorted(words, key=lambda d: d["y"]):
        for k in ("目标生命值", "护盾值", "本次作战"):
            if k not in lab and d["t"].replace(" ", "") == k:
                lab[k] = d
    if "目标生命值" not in lab and "护盾值" not in lab:
        return None
    under = lambda L, pat: next((m for d in sorted(words, key=lambda d: abs(_cx(d) - _cx(L))) if abs(_cx(d) - _cx(L)) <= 75
                                 and 25 <= _cy(d) - _cy(L) <= 75
                                 for m in [re.fullmatch(pat, d["t"].replace(" ", "").replace("O", "0").replace("o", "0"))] if m), None)
    again = lambda L: _white_digits(e, frame, _cx(L) - 55, _cy(L) + 22, 110, 58) if frame is not None else ""
    parts = []
    L = lab.get("目标生命值")
    if L:
        m = under(L, r"(\d{1,2})/(\d{1,2})")
        life = f"{m.group(1)}/{m.group(2)}" if m else None
        if life is None:                                 # "616" = 6/6, "718" = 7/8: the thin slash read as a 1
            m = under(L, r"\d{3,5}")
            s = m.group(0) if m else ""
            cuts = [(s[:i], s[i + 1:]) for i in range(1, len(s) - 1) if s[i] == "1" and len(s[:i]) <= 2 and len(s[i + 1:]) <= 2
                    and s[i + 1] != "0" and s[0] != "0" and int(s[:i]) <= int(s[i + 1:])]
            if len(cuts) == 1:
                life = f"{cuts[0][0]}/{cuts[0][1]}"
        if life and frame is not None:                   # second read of the current value, by its blue colour
            now, cap = life.split("/")
            blue = _blue_digits(e, frame, _cx(L) - 62, _cy(L) + 22, 70, 60)
            if (blue and blue != now and int(blue) <= int(cap)) or (now == "0" and blue != "0"):
                third = ""
                try:                                     # the number box alone, twice as large
                    import cv2
                    x0, y0 = max(0, int(_cx(L) - 62)), max(0, int(_cy(L) + 22))
                    big = cv2.resize(frame[y0:y0 + 60, x0:x0 + 140], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
                    m3 = re.search(r"(\d{1,2})\s*/\s*" + cap, _cached_ocr(e, big, (0, 0, big.shape[1], big.shape[0])).replace("O", "0"))
                    third = m3.group(1) if m3 else ""
                except Exception:
                    third = ""
                if third and third == blue and int(third) <= int(cap):
                    life = f"{blue}/{cap}"
                elif third and third == now and now != "0":
                    life = f"{now}/{cap}"
                else:
                    life = f"?/{cap}(当前值没读准: 文字 {now}" + (f", 按蓝色数字 {blue}" if blue else "") + (f", 放大再读 {third}" if third else "") + ")"
        parts.append("目标生命" + (life or "?"))
    L = lab.get("护盾值")
    if L:
        m = under(L, r"\d{1,2}")
        v = m.group(0) if m else again(L)
        parts.append("护盾" + (str(int(v)) if v and len(v) <= 2 else "?"))
    L = lab.get("本次作战")
    if L and (lab.get("护盾值") is None or abs(_cy(L) - _cy(lab["护盾值"])) <= 20):   # (a second 本次作战 lower down = 指挥经验)
        m = under(L, r"([-－—–+＋]?)(\d{1,2})")
        zero = next((d for d in words if abs(_cx(d) - _cx(L)) <= 75 and 25 <= _cy(d) - _cy(L) <= 75
                     and d["t"].strip() in ("C", "c", "O", "o", "Q", "D", "U")), None)
        if m is None and zero is not None:               # the dim grey 0 of "no life lost"
            v = "0"
        elif m:
            v = ("-" if m.group(1) in ("-", "－", "—", "–") else "+" if m.group(1) and int(m.group(2)) else "") + str(int(m.group(2)))
        else:
            v = again(L) or _white_digits(e, frame, _cx(L) - 55, _cy(L) + 22, 110, 58, lo=95)
            v = "0" if v == "0" else (f"?(读到数字{v}, 正负号没读到)" if v and len(v) <= 2 else "?")
        parts.append("本次作战生命变化" + v)
    perfect = next((d for d in words if "完美的战术" in d["t"]), None)
    return "结算数值: " + " ".join(parts) + (" | 完美的战术" if perfect else "")


def info_battle_menu(e, frame, words):
    go = next((d for d in words if d["t"] == "继续"), None)
    quit_ = next((d for d in words if "放弃行动" in d["t"]), None)
    return ["战斗内菜单(已暂停): " + (f"继续@{_c(go)}" if go else "继续(字没读到)") + (f" | 放弃行动@{_c(quit_)}" if quit_ else "")
            + " | ⚠放弃行动=放弃这一场(肉鸽里按战斗失败算), 只想接着打就点 继续"]


def info_battle_paused(e, frame, words):
    return ["战斗暂停中(PAUSE)"] + info_battle(e, frame, words)


def _hud_box(e, frame, roi, pat, red=False):
    """A HUD number the full-screen text detector skipped: read its own box (recognition only).  red=True also
    tries the box with only the red / white strokes kept — the life count turns red after a leak and then reads
    as nothing (哀悼铁腕 rogue7/0216-0235)."""
    if not hasattr(e, "ocr_line") or frame is None:
        return None
    x, y, w, h = roi
    tries = [(frame, roi)]
    if red:
        import numpy as np
        crop = frame[y:y + h, x:x + w].astype(np.int16)
        b, g, r_ = crop[..., 0], crop[..., 1], crop[..., 2]
        keep = ((r_ >= 150) & (r_ - np.maximum(g, b) >= 50)) | (crop.min(axis=2) >= 170)
        canvas = np.full((h + 20, w + 20, 3), 255, np.uint8)
        canvas[10:10 + h, 10:10 + w][keep] = 0
        tries.append((canvas, (0, 0, w + 20, h + 20)))
    for img, box in tries:
        try:
            raw = (e.ocr_line(img, box) or "").translate(_DIGIT_LOOKALIKE)
        except Exception:
            continue
        mm = re.search(pat, raw)
        if mm:
            return mm.group(0)
    return None


def info_battle(e, frame, words):
    kills = first(words, (500, 5, 160, 50), r"\d+/\d+")
    if not kills:                                        # "O/38": the zero of the kill counter read as a letter
        raw = first(words, (500, 5, 160, 50), r"[0-9OoD]+/\d+")
        kills = re.sub(r"[OoD]", "0", raw) if raw else None
    if kills:
        try:                                             # "12/365250": the target ran into the life icon
            import arkclock as _ack
            kills = _ack.kills_fix(e, kills)
        except Exception:
            pass
    left = first(words, (1040, 540, 240, 45), r"剩余可放置角色[：:]\s*(\d+)", 1)
    life = first(words, (720, 10, 80, 40), r"^\d+$")
    cost = first(words, (1190, 495, 90, 40), r"^\d+$")
    if not cost and hasattr(e, "ocr_line"):
        # the text detector skips the cost number now and then (a busy background behind the HUD): when the cost
        # bar under it is there, read the number's own box
        try:
            import arkclock
            frac, why = arkclock.cost_bar(frame)
            if frac is not None or why in ("max", "locked"):
                mm = re.fullmatch(r"\s*(\d{1,2})\s*", re.sub(r"[OoD]", "0", e.ocr_line(frame, (1190, 495, 90, 40)) or ""))
                cost = mm.group(1) if mm else None
        except Exception:
            pass
    speed = first(words, (1060, 30, 80, 40), r"[12]X")
    pc_note = False
    if not cost and getattr(e, "frozen", None) is not None and hasattr(e, "ocr_line"):
        # offline frame of the PC client: its cost / 剩余可放置角色 block is drawn smaller (see arkbattle.pc_view)
        try:
            import arkbattle as _abp
            found = _abp.pc_find(frame)
            vf = found[0] if found is not None else _abp.pc_view(frame)
            mm = re.fullmatch(r"\s*(\d{1,2})\s*", re.sub(r"[OoD]", "0", e.ocr_line(vf, (1190, 495, 90, 40)) or ""))
            if mm and found is not None:
                cost, pc_note = mm.group(1), True
                if not left:
                    ml = re.search(r"[：:]\s*(\d+)", e.ocr_line(vf, (1040, 540, 240, 45)) or "")
                    left = ml.group(1) if ml else left
        except Exception:
            pass
    hud_ok = False
    try:
        import arkclock as _ac
        _f, _w = _ac.cost_bar(frame)
        hud_ok = _f is not None or _w in ("max", "locked")            # the battle HUD is really there (not some other page)
    except Exception:
        pass
    if hud_ok:                                           # numbers the detector skipped: read their own boxes
        if not kills:
            kills = _hud_box(e, frame, (540, 10, 110, 40), r"\d{1,3}/\d{1,3}")
        if not life:
            life = _hud_box(e, frame, (730, 12, 70, 38), r"\d{1,2}", red=True)
        if not speed:
            raw = _hud_box(e, frame, (1066, 22, 66, 44), r"[12]\s*[Xx×]")
            speed = raw[0] + "X" if raw else None
    bar = [re.sub(r"\D", "", d["t"]) for d in sorted(words_in(words, (300, 590, 900, 40)), key=lambda d: d["x"]) if re.search(r"\d", d["t"])]
    duel_left = None
    try:                                                 # duel stages (搏杀 / 共斗): a countdown instead of kills, no life
        import arkbattle as _ab
        if _ab.is_duel(e):
            life = None
            if not re.fullmatch(r"\d{1,3}/\d{1,3}", kills or ""):
                kills = None
            duel_left = _ab.duel_timer(e, frame) if hud_ok else None
    except Exception:
        pass
    parts = []
    if kills:
        parts.append("击杀=" + kills)
    if life:
        parts.append("生命=" + life)
    if cost:
        parts.append("费用=" + cost)
    if left:
        parts.append("剩余可放置=" + left)
    if speed:
        parts.append("倍速=" + speed)
    if duel_left:
        parts.append(f"倒计时={duel_left[0]}(对决关没有击杀数和生命值, 顶上是剩余时间)")
    if pc_note:
        parts.append("(PC 端录像: 右下角的费用 / 部署栏画得小一号, 按缩放后的画面读的; 费用计时不可用)")
    out = [" ".join(parts)] if parts else []
    cancel = next((d for d in words if "点击取消" in d["t"]), None)
    if cancel is not None:                               # dropped on a tile, direction not chosen yet (white diamond)
        out.append(f"部署中·选朝向: 干员已放到格子上, 屏幕上是白色菱形 — 从该格向 上/下/左/右 拖出菱形确定朝向 | 取消=点红色✕(“点击取消”@{_c(cancel)}) "
                   "| 这一步游戏是慢动作, 场上单位/朝向读数这时不准")
    elif any("拖回中心" in d["t"] for d in words):       # a card is being dragged over the field (side view)
        out.append("部署中·拖卡: 正拖着一张卡(侧视镜头), 松手落到格子上后进入选朝向 | 取消=拖回中心区域 | 这一步场上读数不准")
    prep = next((d for d in words if "预备环节" in d["t"]), None)
    if prep is not None:                                  # duel stages (搏杀/共斗): place first, then start the fight
        refresh = next((d for d in words if "刷新敌人" in d["t"]), None)
        go = next((d for d in words if "开始战斗" in d["t"]), None)
        out.append("对决关预备环节(敌人还没动): 先把干员部署到敌人前" + (f" | 刷新敌人@{_c(refresh)}(换一批对手)" if refresh else "")
                   + (f" | 开始战斗@{_c(go)}" if go else ""))
    sel = selected_unit(words)
    try:
        import arkbattle
        blines = arkbattle.battle_lines(e, frame, int(cost) if cost else None,
                                        panel=bool(sel) or any("攻击范围" in d["t"] and d["x"] < 300 for d in words), words=words,
                                        hud={"kills": kills, "speed": speed, "life": life,
                                             "paused": any("暂停" in d["t"] or d["t"].upper() == "PAUSE" for d in words)})
    except Exception as ex:                               # never lose the HUD line over the extra reading
        blines = [f"(部署栏/场上识别出错: {type(ex).__name__}: {ex})"]
    if blines:
        out.extend(blines)
    elif bar:
        out.append("待部署干员费用(从左到右): " + " ".join(b for b in bar if b))
    if sel:
        nm, st, hp = sel
        foe = nm in _battle_data()["enemies"] if nm else False
        line = ("选中敌人: " if foe else "选中干员: ") + (nm or "?") + " " + " ".join(f"{k}{v}" for k, v in st.items()) + (f" 生命{hp}" if hp else "")
        if foe:
            ab = _battle_data()["enemies"][nm].get("ability")
            line += (" | " + _fmt_enemy(nm)) + (f" | 能力: {ab}" if ab else "")
        else:
            raised = getattr(e, "bar_raised", None)
            if raised:                                   # a card picked up in the bar: not on the field yet
                line = line.replace("选中干员: ", f"选中部署栏卡片(还没放, 拖到格子上部署): ", 1)
            lv = next((re.sub(r"\D", "", d["t"]) for d in words if d["x"] < 120 and 215 <= _cy(d) <= 242 and re.search(r"\d{2}", d["t"])), "")
            if lv:
                line = line.replace(f"{nm} ", f"{nm} Lv{lv[-2:]} ", 1) if nm else line
            import arkbattle as _abk
            titles = [d["t"] for d in words if d["x"] < 200 and 380 <= _cy(d) <= 440 and CJK.search(d["t"])]
            skill = _abk.panel_skill_title(nm, titles)
            if not skill and nm in _abk.op_skill_table() and hasattr(e, "ocr_line"):
                # The full-screen detector can miss a short title over a translucent panel.
                # Read the title strip alone and require a match to this operator's own skills.
                title = e.ocr_line(frame, (86, 410, 220, 32))
                skill = _abk.panel_skill_title(nm, [title])
            ready = any(d["t"].upper() == "READY" for d in words)
            if skill:
                line += f" | 技能 {skill}" + (" READY(可开)" if ready else "")
                # "自动回复手动触发30秒": how SP charges, how it fires, how long it lasts
                kind = next((d["t"] for d in words if d["x"] < 330 and 438 <= _cy(d) <= 468 and "触发" in d["t"]), "")
                mk = re.search(r"(自动回复|攻击回复|受击回复)?\s*(手动触发|自动触发)?\s*(\d+秒)?", kind)
                if kind and mk:
                    line += " (" + " ".join(x for x in mk.groups() if x) + ")"
                try:                                     # remember which skill this operator carries (and its numbers)
                    import arkbattle as _abk
                    spn = None
                    if not raised and hasattr(e, "ocr_line"):
                        # the unit panel's SP counter under the skill icon: "12/30" while charging (READY when full)
                        mm2 = re.search(r"(\d{1,3})\s*/\s*(\d{1,3})", (e.ocr_line(frame, (815, 466, 135, 40)) or "").replace("O", "0"))
                        if mm2 and 0 < int(mm2.group(2)) <= 200 and int(mm2.group(1)) <= int(mm2.group(2)):
                            spn = (int(mm2.group(1)), int(mm2.group(2)))
                    durn = int(mk.group(3)[:-1]) if (kind and mk and mk.group(3)) else None
                    got = _abk.note_skill(e, nm, skill, mk.group(1) if kind and mk else None, mk.group(2) if kind and mk else None, durn,
                                          spn[1] if spn else None)
                    if spn:
                        line += f" 技力{spn[0]}/{spn[1]}"
                    si = _abk.skill_info(e, nm) if got else None
                    if si and si.get("known"):
                        line += (" [游戏数据: " + (f"S{si['i']} " if si.get("i") else "") + (si.get("kind") or "")
                                 + (f" 技力{si['cost'][0]}" + ("" if si['cost'][0] == si['cost'][1] else f"~{si['cost'][1]}") if si.get("cost") else "")
                                 + (f" 初始{si['init'][0]}" + ("" if si['init'][0] == si['init'][1] else f"~{si['init'][1]}") if si.get("init") else "")
                                 + "]")
                except Exception:
                    pass
                desc = "".join(d["t"] for d in sorted(words, key=lambda d: (d["y"] // 12, d["x"]))
                               if d["x"] < 560 and 462 <= _cy(d) <= 600 and CJK.search(d["t"]))
                if desc:
                    line += f" | 技能说明: {desc[:160]}"
        out.append(line + " | 面板关闭: 点空白处")
    m = re.match(r"(\d+)/(\d+)", kills or "")
    out.extend(battle_enemies(e, int(m.group(1)) if m else None, int(m.group(2)) if m else None))
    return out

def info_home(e, frame, words):
    cur = first(words, (740, 150, 120, 50), r"^\d+$")
    cap = first(words, (760, 225, 140, 45), r"理智/(\d+)", 1)
    return [f"理智={cur}/{cap}"] if cur and cap else []


def info_battle_failed(e, frame, words):
    """任务失败 / MISSION FAILED after a battle (in a roguelike run: the run ends or life is lost, then the summary)."""
    stage = getattr(e, "last_stage" if getattr(e, "frozen", None) is None else "frozen_stage", None)
    return ["作战失败(任务失败 / MISSION FAILED)" + (f" 关卡={stage[0]}" if stage else "")
            + " | 战斗结束信号: 失败 | 点空白继续: tap 640,600 (肉鸽里之后是结算页 / 信息丢失页, 一路点空白)"]


HANDLERS = {
    "battle_failed": info_battle_failed, "got_items": info_got_items,
    "oper_detail": info_oper_detail, "workshop": info_workshop, "stage_ready": info_stage_ready,
    "settlement": info_settlement, "stage_map": info_stage_map, "formation": info_formation,
    "oper_select": info_oper_select, "base_oper_select": info_oper_select, "in_battle": info_battle,
    "battle_paused": info_battle_paused, "battle_menu": info_battle_menu,
    "home": info_home, "rogue_main": info_rogue_main, "rogue_training": info_rogue_training,
    "rogue_run": info_rogue_run, "rogue_difficulty": info_rogue_difficulty, "rogue_recruit": info_rogue_recruit, "rogue_summary": info_rogue_summary,
    "rogue_lifegame": info_rogue_lifegame, "stage_loading": info_generic_materials, "loading": info_loading,
    "rogue_squad_pick": info_rogue_squad_pick, "enemy_intel": info_enemy_intel,
    "base_overview": info_base_overview, "module_upgrade": info_module_upgrade, "module_detail": info_module_detail, "module_unlock": info_module_unlock,
    "training_select": info_training_select, "training_confirm": info_training_confirm,
    "unknown": info_generic_materials,
    "theme_progress": info_generic_materials,
}


def stream_chat_words(frame, words):
    """The words of a live stream's chat box drawn over the top right corner of a recording: messages are dark text
    in white bubbles in one column (x ~1150), each under its user's name; donations are a name on a blue badge with
    "CN¥1.20" under it.  At least two bubbles, or a donation, must be there — one white pill alone is the shop's
    active tab.  -> the list of chat words (the same objects as in `words`)."""
    if frame is None:
        return []
    zone = [d for d in words if d["x"] >= 1095 and d["y"] + d["h"] <= 345]
    if len(zone) < 2:
        return []

    def bubble(d):
        x0, y0 = max(0, d["x"] - 4), max(0, d["y"] - 4)
        crop = frame[y0:d["y"] + d["h"] + 4, x0:d["x"] + d["w"] + 4]
        return crop.size > 0 and float((crop.min(axis=2) >= 185).mean()) >= 0.45

    pay = [d for d in zone if re.search(r"CN.?\d|^[¥￥]\d", d["t"])]
    bub = [d for d in zone if d not in pay and d["h"] <= 26 and bubble(d)]
    if len(bub) < 2 and not pay:
        return []
    chat = bub + pay
    for d in zone:                                        # names: the small line over a bubble / over the CN¥ line
        if d in chat or d["h"] > 22:
            continue
        over_bubble = any(6 <= b["y"] - d["y"] <= 36 and abs(d["x"] - b["x"]) <= 45 for b in bub)
        over_pay = any(4 <= q["y"] - d["y"] <= 26 and abs(_cx(d) - _cx(q)) <= 60 for q in pay)
        if over_bubble or over_pay:
            chat.append(d)
    # the box is one column: whatever else stands in it down to its last line is chat too (names whose bubble was
    # not read, emoji); the game's own top-right notices (已切换移动方式 …) stay
    left = min(d["x"] for d in chat)
    bottom = max(d["y"] + d["h"] for d in chat) + 6
    for d in zone:
        if d not in chat and d["x"] >= left - 30 and d["y"] + d["h"] <= bottom and not re.search(TOAST_RE, d["t"])                 and not re.fullmatch(r"\d{1,4}", d["t"]):       # (the 源石锭 count shows through the box)
            chat.append(d)
    return chat


def info(e, frame, words, scene):
    if getattr(e, "_exchange_seen", None) and not (
            any("失与得" in d["t"] for d in words) and any("可供交换" in d["t"] for d in words)):
        e._exchange_seen = None
    if scene == "rogue_team_transition":
        return ["编队和选人页仍有重叠，等待切换完成"]
    if scene in ("formation", "stage_loading", "settlement", "battle_failed"):
        import arkbattle
        arkbattle._skill_mem(e).clear()
    fn = HANDLERS.get(scene)
    if fn is None:
        return []
    note = None
    if getattr(e, "frozen", None) is not None:           # a recording: a stream chat box is not part of the page
        try:
            chat = stream_chat_words(frame, words)
        except Exception:
            chat = []
        if chat:
            ids = {id(d) for d in chat}
            words = [d for d in words if id(d) not in ids]
            note = (f"(录像右上角有直播间弹幕框: 剔除了 {len(chat)} 段弹幕字再读的页面: "
                    + " / ".join(d["t"] for d in sorted(chat, key=lambda d: d["y"])[:6]) + (" …" if len(chat) > 6 else "") + ")")
    try:
        return [s for s in fn(e, frame, words) if s] + ([note] if note else [])
    except Exception as ex:   # never let a parser break the dump
        return [f"(info parser error: {type(ex).__name__}: {ex})"]


# ---------------------------------------------------------------------------
# Item icon recognition (materials, skill summaries, chips ...) with MAA's item templates
# ---------------------------------------------------------------------------
def _load_items(e):
    import json as _json
    from pathlib import Path
    import cv2
    import numpy as np
    if getattr(e, "_items", None) is not None:
        return e._items
    items = {}
    for root in e.cfg["maa_resource"]:
        f = Path(root) / "item_index.json"
        if not f.exists():
            continue
        try:
            index = _json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for key, meta in index.items():
            p = Path(root) / "template/items" / meta.get("icon", key + ".png")
            if not p.exists():
                continue
            im = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
            if im is None or min(im.shape[:2]) < 90:
                continue
            items[key] = (meta.get("name", key), im)
    e._items, e._item_cache, e._item_memo = items, {}, {}
    return items


def _item_tpl(e, key, scale):
    import cv2
    ck = (key, scale)
    if ck not in e._item_cache:
        im = e._items[key][1]
        if scale != 1.0:
            im = cv2.resize(im, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        h, w = im.shape[:2]
        core = im[int(h * 0.15):int(h * 0.85), int(w * 0.15):int(w * 0.85)]
        e._item_cache[ck] = (core, cv2.resize(core, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA))
    return e._item_cache[ck]


def item_at(e, frame, cx, cy, scales=(1.0,), reach=28):
    """Name the item icon centred near (cx, cy). Returns (name, score) or (None, best_score)."""
    import cv2
    import numpy as np
    items = _load_items(e)
    best = (None, 0.0)
    memo_key = None
    if 40 <= cx <= 1240 and 40 <= cy <= 680:
        memo_key = (frame[cy - 32:cy + 32:2, cx - 32:cx + 32:2].tobytes(), tuple(scales))
        if memo_key in e._item_memo:
            return e._item_memo[memo_key]
    for scale in scales:
        half_w = int(105 * scale * 0.35) + reach
        x0, y0 = max(0, cx - half_w), max(0, cy - half_w)
        region = frame[y0:cy + half_w, x0:cx + half_w]
        small = cv2.resize(region, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
        coarse = []
        for key in items:
            core, core_s = _item_tpl(e, key, scale)
            if core_s.shape[0] > small.shape[0] or core_s.shape[1] > small.shape[1]:
                continue
            res = cv2.matchTemplate(small, core_s, cv2.TM_CCOEFF_NORMED)
            coarse.append((float(np.nanmax(res)), key))
        coarse.sort(reverse=True)
        for _, key in coarse[:6]:
            core, _ = _item_tpl(e, key, scale)
            if core.shape[0] > region.shape[0] or core.shape[1] > region.shape[1]:
                continue
            res = cv2.matchTemplate(region, core, cv2.TM_CCOEFF_NORMED)
            sc = float(np.nanmax(res))
            if sc > best[1]:
                best = (items[key][0], sc)
    result = best if best[1] >= 0.8 else (None, best[1])
    if memo_key is not None:
        if len(e._item_memo) > 400:
            e._item_memo.clear()
        e._item_memo[memo_key] = result
    return result

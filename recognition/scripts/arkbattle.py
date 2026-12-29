"""Roguelike battlefield: the stage grid, enemy paths and tile -> screen coordinates (1280x720).

Framework only (the same idea as MAA's Arknights-Tile-Pos): the tile grid and camera of every 黑流树海 stage come
from data/rogue_maps.json (built by dev/tools/build_battle_maps.py from the game's level files + Tile-Pos).
How to fight — who goes where, when to use a skill — is decided by the AI from its own guides, never here.

Coordinates are the game's (row, col): row 0 is the BOTTOM row, col 0 the left column (same as the level files'
enemy routes and Maa-Agent knowledge/levels maps).
"""
import json
import math
import os
import re

W_SCREEN, H_SCREEN = 1280, 720
_MAPS = None


def maps():
    global _MAPS
    if _MAPS is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_maps.json"), encoding="utf-8") as f:
                _MAPS = json.load(f)
        except (OSError, ValueError):
            _MAPS = {}
    return _MAPS


def _mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _camera(view, side):
    """Perspective camera of the battle scene (normal view, or the side view while an operator is selected)."""
    x, y, z = view[1] if side else view[0]
    yaw, pitch = (math.radians(10), math.radians(30)) if side else (0.0, math.radians(30))
    cy, sy, cx, sx = math.cos(yaw), math.sin(yaw), math.cos(pitch), math.sin(pitch)
    tan_f, far, near = math.tan(math.radians(20)), 1000.0, 0.3
    ratio = H_SCREEN / W_SCREEN
    T = [[1, 0, 0, -x], [0, 1, 0, -y], [0, 0, 1, -z], [0, 0, 0, 1]]
    MY = [[cy, 0, sy, 0], [0, 1, 0, 0], [-sy, 0, cy, 0], [0, 0, 0, 1]]
    MX = [[1, 0, 0, 0], [0, cx, -sx, 0], [0, -sx, -cx, 0], [0, 0, 0, 1]]
    P = [[ratio / tan_f, 0, 0, 0], [0, 1 / tan_f, 0, 0],
         [0, 0, -(far + near) / (far - near), -(2 * far * near) / (far - near)], [0, 0, -1, 0]]
    return _mat_mul(P, _mat_mul(MX, _mat_mul(MY, T)))


def tile_xy(m, row, col, side=False):
    """Screen point of the centre of tile (row from the bottom, col) on top of its height."""
    H, W = m["h"], m["w"]
    i = H - 1 - row                                        # stored grids are top row first
    hi = int(m["high"][i][col]) if 0 <= i < H and 0 <= col < W else 0
    p = (col - (W - 1) / 2.0, (H - 1) / 2.0 - i, -0.4 * hi, 1.0)
    M = _camera(m["view"], side)
    v = [sum(M[r][k] * p[k] for k in range(4)) for r in range(4)]
    return round((v[0] / v[3] + 1) / 2 * W_SCREEN), round((1 - v[1] / v[3]) / 2 * H_SCREEN)


def find_stage(name):
    return maps().get(name)


# ---------------------------------------------------------------------------------------------------------------
# Deploy bar: cards are found by the class icon at each card's top left (MAA's OperRole templates); the avatar
# sits under it (MAA BattleOperAvatar: +7,+32, 60x60).  OCR of the cost labels is too noisy to place cards.
# ---------------------------------------------------------------------------------------------------------------
ROLE_CN = {"Caster": "术师", "Drone": "召唤物", "Medic": "医疗", "Pioneer": "先锋", "Sniper": "狙击", "Special": "特种",
           "Support": "辅助", "Tank": "重装", "Warrior": "近卫"}
PROF_ROLE = {"CASTER": "Caster", "MEDIC": "Medic", "PIONEER": "Pioneer", "SNIPER": "Sniper", "SPECIAL": "Special",
             "SUPPORT": "Support", "TANK": "Tank", "WARRIOR": "Warrior", "TOKEN": "Drone", "TRAP": "Drone"}
_ROLE_TPL = None


def _role_templates():
    global _ROLE_TPL
    if _ROLE_TPL is None:
        import glob
        import cv2
        import numpy as np
        roots = [os.path.join(os.path.expanduser(os.environ.get("BLACKFLOW_MAA_RESOURCE", "~/maa-cli/data/resource")),"template/Battle/OperRole"),
                 os.path.expanduser("~/maa-cli/data/MaaResource/resource/template/Battle/OperRole")]
        _ROLE_TPL = {}
        for root in roots:
            for f in glob.glob(os.path.join(root, "BattleOperRole*.png")):
                role = os.path.basename(f)[len("BattleOperRole"):-4]
                img = cv2.imdecode(np.fromfile(f, dtype=np.uint8), cv2.IMREAD_COLOR)
                if img is not None and role not in _ROLE_TPL:
                    _ROLE_TPL[role] = img
    return _ROLE_TPL


def _timer_words(words):
    """Cooldown countdowns on the deploy bar ("52.4") from a full-screen OCR: [(centre x, text)]."""
    out = []
    for d in words or []:
        t = d.get("t", d.get("text", ""))
        x, y, w, h = (d["x"], d["y"], d["w"], d["h"]) if "x" in d else d["box"]
        if re.fullmatch(r"\d{1,3}\.\d", t) and y + h / 2 > 620:
            out.append((x + w / 2, t))
    return out


def bar_cards(frame, threshold=0.65, words=None, junk=None):
    """Cards in the deploy bar, left to right: [{"role", "x", "y" (tap point = avatar centre), "avatar": BGR crop}].
    words (full-screen OCR, optional): countdowns there mark cooldown cards, also ones whose red-tinted class icon
    the template misses."""
    import cv2
    import numpy as np
    y0, y1 = 570, 650
    strip = frame[y0:y1]
    hits = []
    for role, tpl in _role_templates().items():
        res = cv2.matchTemplate(strip, tpl, cv2.TM_CCOEFF_NORMED)
        ys, xs = np.where(res >= threshold)
        for y, x in zip(ys, xs):
            hits.append((float(res[y, x]), int(x), int(y) + y0, role))
    hits.sort(reverse=True)
    cards = []
    # real cards sit in 118.6 px slots counted from the right edge (icon x = 1191.5 - 118.6k, 611/633 within 1 px)
    # with the icon at y 598 (585 when the card is raised); icons on other screens (result/loading) do not
    slot_ok = lambda x, y: 580 <= y <= 612 and abs(1191.5 - 118.6 * round((1191.5 - x) / 118.6) - x) <= 24
    for s, x, y, role in hits:                           # one icon per card: keep the best within 60 px
        if not slot_ok(x, y):
            continue
        if all(abs(x - c["ix"]) > 60 for c in cards):
            ax, ay = x + 7, y + 32
            cards.append({"role": role, "ix": x, "iy": y, "score": round(s, 2), "x": ax + 30, "y": min(ay + 30, 700),
                          "avatar": frame[ay:ay + 60, ax:ax + 60].copy()})
    # a red cooldown card tints its class icon and the template misses it: cards fill the bar from the right in
    # 118.6 px slots, so look at every empty slot left of the rightmost card for a countdown / the red timer tile
    timers = _timer_words(words)
    if len(cards) == 1 and not (abs(cards[0]["iy"] - 598) <= 4 or abs(cards[0]["iy"] - 585) <= 3) and not timers:
        cards = []                                       # a lone icon off the card row (map HUD, popups)
    if cards and max(c["ix"] for c in cards) < 1165:
        # the bar is right-aligned: without a card in the rightmost slot it is not a deploy bar (icons on result /
        # loading screens), unless that slot holds a cooldown card whose red-tinted icon the template missed
        body0 = frame[630:690, 1198:1258]
        if not (any(tx > 1190 for tx, _ in timers) or (body0.shape[:2] == (60, 60) and _cooling(body0))):
            cards = []
        else:
            cards.append({"role": "?", "ix": 1191, "iy": 598, "score": 0.0, "x": 1228, "y": 660,
                          "avatar": frame[630:690, 1198:1258].copy()})
    if cards:
        right = max(c["ix"] for c in cards)
        for k in range(1, 11):
            x = int(round(right - 118.6 * k))
            if x < 0:
                break
            if any(abs(x - c["ix"]) <= 40 for c in cards):
                continue
            body = frame[598 + 32:598 + 92, x + 7:x + 67]
            if body.shape[:2] == (60, 60) and (any(abs(tx - (x + 37)) < 50 for tx, _ in timers) or _cooling(body)):
                ax, ay = x + 7, 630
                best = max(((float(cv2.matchTemplate(cv2.cvtColor(frame[588:640, max(0, x - 10):x + 40], cv2.COLOR_BGR2GRAY),
                                                       cv2.cvtColor(t, cv2.COLOR_BGR2GRAY), cv2.TM_CCOEFF_NORMED).max()), r)
                             for r, t in _role_templates().items()), default=(0, "?"))
                cards.append({"role": best[1] if best[0] >= 0.45 else "?", "ix": x, "iy": 598, "score": round(best[0], 2),
                              "x": ax + 30, "y": 660, "avatar": frame[ay:ay + 60, ax:ax + 60].copy()})
    if cards:
        # the bar is one right-aligned run, icons at y 598 (585 raised).  Icons off that row, or left of two empty
        # slots in a row, are the selected unit's panel (rogue7/0606: 重装 icons at 508,666 / 613,670, iy 604/608)
        # -> `junk`.  A single empty slot is a card the template missed (othershots2/202950), not the end of the bar.
        row = 598
        ys = [c["iy"] for c in cards if c["score"] > 0]
        if ys and not any(abs(y - 598) <= 4 or abs(y - 585) <= 3 for y in ys):
            # (a recording drawn a little smaller / shifted: the cards' own row, when three or more agree on it)
            y0 = max(set(ys), key=lambda v: sum(1 for y in ys if abs(y - v) <= 1))
            if sum(1 for y in ys if abs(y - y0) <= 1) >= 3 and 588 <= y0 <= 608:
                row = y0
        on_row = [c for c in cards if abs(c["iy"] - row) <= 4 or abs(c["iy"] - (row - 13)) <= 3]
        if junk is not None:
            junk.extend(c for c in cards if c not in on_row)
        cards = on_row
        right = max((c["ix"] for c in cards), default=0)
        keep, empty = [], 0
        for k in range(0, 11):
            x = right - 118.6 * k
            c = next((c for c in cards if abs(c["ix"] - x) <= 40), None)
            if c is None:
                empty += 1
                if empty >= 2:
                    break
                continue
            empty = 0
            keep.append(c)
        if junk is not None:
            junk.extend(c for c in cards if c not in keep)
        cards = keep
    return sorted(cards, key=lambda c: c["ix"])


_CHARS = None
_POS = {}
_TOKENS = {}


_TOKDATA = None


def token_data():
    """data/tokens.json (dev/tools/build_tokens.py, from the game's character_table): every summon / trap / device
    by operator: name, where it can stand (MELEE = 近, RANGED = 高, ALL), cost, block count."""
    global _TOKDATA
    if _TOKDATA is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tokens.json"), encoding="utf-8") as f:
                _TOKDATA = json.load(f)
        except (OSError, ValueError):
            _TOKDATA = {"ops": {}, "by_token": {}}
    return _TOKDATA


STAGE_OWNER = "关卡"           # "owner" of a card the level itself hands out (障碍物, 罗德岛临时雇员 …)
_STAGE_CARDS = None


def stage_card_data():
    """data/rogue_stage_cards.json (dev/tools/build_stage_cards.py, from the level files' predefines.tokenCards):
    {"levels": {level id: [{key, name, count, cost, respawn, pos, desc}]}, "by_name": {name: {...}}}."""
    global _STAGE_CARDS
    if _STAGE_CARDS is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_stage_cards.json"), encoding="utf-8") as f:
                _STAGE_CARDS = json.load(f)
        except (OSError, ValueError):
            _STAGE_CARDS = {"levels": {}, "by_name": {}}
    return _STAGE_CARDS


def stage_cards(e):
    """The deploy cards this battle's level hands out (user 11-13: 「你要能识别这个关卡的箱子，要会部署箱子」):
    [{name, count, cost, pos, ...}], [] when the level gives none or the stage is not known."""
    try:
        _, m = _stage_map(e)
    except Exception:
        return []
    return list(stage_card_data()["levels"].get((m or {}).get("level"), []))


def token_info(token, owner=None):
    """{name, pos, cost, block, desc, owner} of a summon by its name (the owner picks between namesakes), or None.
    Cards a level hands out count as summons owned by STAGE_OWNER."""
    d = token_data()
    owners = [owner] if owner and owner in d["ops"] else d["by_token"].get(token, [])
    for o in owners:
        for t in d["ops"].get(o, []):
            if t["name"] == token:
                return dict(t, owner=o)
    sc = stage_card_data()["by_name"].get(token)
    if sc is not None:
        return dict(sc, owner=STAGE_OWNER)
    return None


def squad_ops(e):
    """Operator names that can be in this battle: the squad page's list, plus whoever was named in the bar / on the field."""
    names = list(getattr(e, "squad_names", None) or [])
    tr = track(e) or {}
    for n in list((tr.get("tiles") or {}).values()) + list(tr.get("bar") or []) + [nm for _, nm in getattr(e, "card_names", [])]:
        if n and n not in names:
            names.append(n)
    return names


def guess_token(e, cost=None, extra=()):
    """Which summon is a 召唤物 card?  The summons of the operators in this battle; several -> the one whose cost
    in the game data is nearest to the cost printed on the card.  -> (token name, owner) or (None, None)."""
    d = token_data()
    cands = [(t, o) for o in list(squad_ops(e)) + [n for n in extra if n] for t in d["ops"].get(o, [])]
    cands += [(t, STAGE_OWNER) for t in stage_cards(e)]  # what the level itself hands out
    seen, uniq = set(), []
    for t, o in cands:
        if (t["name"], o) not in seen:
            seen.add((t["name"], o))
            uniq.append((t, o))
    if not uniq:
        return None, None
    if len(uniq) == 1:
        return uniq[0][0]["name"], uniq[0][1]
    if cost is None:
        return None, None
    uniq.sort(key=lambda to: abs((to[0].get("cost") or 99) - cost))
    if abs((uniq[0][0].get("cost") or 99) - cost) <= 2 and (len(uniq) == 1 or abs((uniq[1][0].get("cost") or 99) - cost)
                                                             > abs((uniq[0][0].get("cost") or 99) - cost)):
        return uniq[0][0]["name"], uniq[0][1]
    return None, None


def tokens_of(name):
    """Summons an operator brings (MAA battle_data `tokens`, e.g. 维什戴尔 -> ['魂灵之影'])."""
    roles_of(name)
    return _TOKENS.get(name, [])


def positions_of(name):
    """MELEE / RANGED / ALL for an operator name (MAA battle_data.json), empty when unknown."""
    roles_of(name)
    return {p for p in _POS.get(name, set()) if p}


def roles_of(name):
    """Possible card roles for an operator name (阿米娅 has several forms), from MAA battle_data.json."""
    global _CHARS
    if _CHARS is None:
        _CHARS = {}
        for root in (os.environ.get("BLACKFLOW_MAA_RESOURCE", "~/maa-cli/data/resource"), "~/maa-cli/data/MaaResource/resource"):
            try:
                with open(os.path.join(os.path.expanduser(root), "battle_data.json"), encoding="utf-8") as f:
                    for v in json.load(f)["chars"].values():
                        _CHARS.setdefault(v.get("name"), set()).add(PROF_ROLE.get(v.get("profession"), ""))
                        _POS.setdefault(v.get("name"), set()).add(v.get("position") or "")
                        if v.get("tokens"):
                            _TOKENS[v.get("name")] = list(v["tokens"])
                break
            except (OSError, ValueError, KeyError):
                continue
    return {r for r in _CHARS.get(name, set()) if r}


def _thumb(img):
    import cv2
    import numpy as np
    return cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (20, 20), interpolation=cv2.INTER_AREA).astype(np.float32)


def _known(e, card):
    """Name of a card seen before (matched by its avatar; greyed-out cooldown avatars still match loosely)."""
    best, name = 1e9, None
    t = _thumb(card["avatar"])
    for th, nm in getattr(e, "card_names", []):
        d = float(abs(th - t).mean())
        if d < best:
            best, name = d, nm
    return name if best < 22 else None


class BattleFail(Exception):
    pass


def arkinfo_fix(e, name):
    import arkinfo
    return arkinfo.fix_oper(e, name) or name


def _stage_map(e):
    if (getattr(e, "frozen", None) is None and getattr(e, "last_stage", None) is None
            and not os.environ.get("ARKFAST_OFFLINE")):
        # arkd restarted mid-run: the stage remembered from the node panel / loading card (< 30 min old) still counts
        try:
            import time
            with open(os.path.expanduser("~/.arkfast/cache/last_stage.json"), encoding="utf-8") as f:
                saved = json.load(f)
            if time.time() - saved.get("t", 0) < 1800 and find_stage(saved.get("name")):
                e.last_stage = (saved["name"], saved.get("kind", ""))
        except (OSError, ValueError):
            pass
    cur = getattr(e, "last_stage" if e.frozen is None else "frozen_stage", None)
    m = find_stage(cur[0]) if cur else None
    if m is None:
        raise BattleFail("不知道是哪一关(或不是黑流树海关卡): 先 `ark 'stage 关卡名'`")
    if getattr(e, "card_stage", None) != cur[0]:     # a new battle: forget the card names of the last one
        e.card_stage, e.card_names = cur[0], []
        e.token_thumbs = []
    return cur[0], m


def _target_cls():
    """arkd's Target class from the running daemon (arkd runs as __main__; importing arkd again would load a copy)."""
    import sys
    t = getattr(sys.modules.get("__main__"), "Target", None) or getattr(sys.modules.get("arkd"), "Target", None)
    if t is None:
        from arkd import Target as t
    return t


def _learn(r, card):
    """Tap a card, read the operator name from the left panel, tap the card again to put it back."""
    import arkinfo
    e = r.e
    e.tap(card["x"], card["y"])
    r.breathe(0.35)
    frame, words = e.screen(fresh=True)
    sel = arkinfo.selected_unit(words)
    e.tap(card["x"], card["y"])
    r.breathe(0.25)
    name = arkinfo.fix_oper(e, sel[0]) if sel and sel[0] else None
    if name:
        e.card_names = getattr(e, "card_names", []) + [(_thumb(card["avatar"]), name)]
    return name


SUMMON_WORDS = ("召唤物", "召唤物卡", "陷阱", "装置", "Drone", "drone")


def find_card(r, name):
    import arkinfo
    import re
    e = r.e
    cards = bar_cards(e.cap())
    if not cards:
        raise BattleFail("部署栏里没有卡片(不在战斗中, 或都已部署)")
    listing = " ".join((_known(e, c) or ROLE_CN.get(c["role"], "?")) + "@" + str(c["x"]) for c in cards)
    at = re.fullmatch(r"[@＠](\d{2,4})(?:,\d+)?", name.strip())
    if at:                                               # `deploy @1110 …`: the card at that x of the bar
        c = min(cards, key=lambda c: abs(c["x"] - int(at.group(1))))
        if abs(c["x"] - int(at.group(1))) > 45:
            raise BattleFail(f"部署栏 x={at.group(1)} 附近没有卡 (在栏里的: {listing})")
        return c
    all_tokens = ({t for ts in _TOKENS.values() for t in ts} if _TOKENS else set()) | set(stage_card_data()["by_name"])
    if name in SUMMON_WORDS or name in all_tokens or (not roles_of(name) and any(name in (tokens_of(n) or []) for n in (getattr(e, "squad_names", None) or []))):
        # the summon / trap card (望's 棋子, 机械师's 结构性原理 …): it has no operator name, only the 召唤物 class icon
        drones = [c for c in cards if c["role"] == "Drone"]
        if len(drones) > 1 and name not in SUMMON_WORDS:  # several summon cards: the one this name's cost fits
            ti = token_info(name)
            info = {b["x"]: b for b in bar_info(e, e.cap(), ocr=(lambda img, roi: e.ocr_line(img, roi)) if hasattr(e, "ocr_line") else None)}
            hit = [c for c in drones if (info.get(c["x"]) or {}).get("token") == name]
            if not hit and ti and ti.get("cost") is not None:
                hit = [c for c in drones if (info.get(c["x"]) or {}).get("cost") == ti["cost"]]
            if len(hit) == 1:
                return hit[0]
        if len(drones) == 1:
            return drones[0]
        if not drones:
            raise BattleFail(f"部署栏里没有召唤物卡 (在栏里的: {listing})")
        raise BattleFail(f"部署栏里有 {len(drones)} 张召唤物卡: 用 `deploy @x 行,列 朝向` 指定 (x = {' '.join(str(c['x']) for c in drones)})")
    name = arkinfo.fix_oper(e, name)
    roles = roles_of(name)
    cand = [c for c in cards if not roles or c["role"] in roles] or cards
    frame = e.cap()
    for c in cand:
        if _known(e, c) == name or card_name(e, frame, c)[0] == name:
            return c
    if len(cand) == 1 and roles and len(roles) == 1 and not _known(e, cand[0]):
        return cand[0]                                   # the only card of that class
    for c in cand:
        if _known(e, c) is None and _learn(r, c) == name:
            return c
    raise BattleFail(f"部署栏里找不到 {name} (职业{'/'.join(ROLE_CN.get(x, x) for x in roles) or '?'}; "
                     f"在栏里的: {' '.join((_known(e, c) or ROLE_CN.get(c['role'], '?')) + '@' + str(c['x']) for c in cards)})")


# ---------------------------------------------------------------------------------------------------------------
# Who is who.  Card names: the squad page (肉鸽编队) shows every member's portrait in the skin they wear, and the
# deploy card shows a crop of the same art -> match the card face inside the remembered portraits.  MAA's default
# avatars (template/avatar) miss skins, so they are not used.  Field: MAA's operators_det (YOLOv8, one box per
# deployed unit around its HP/SP bars) -> tile; MAA's skill_ready_cls on the 64x64 box 140 px above the tile.
# ---------------------------------------------------------------------------------------------------------------
_ROSTER_DIR = os.path.expanduser("~/.arkfast/cache/roster")
_NETS = {}


def remember_roster(e, frame, members):
    """members: [(name, cx, cy)] of the 肉鸽编队 name labels -> keep each portrait (on disk too when live)."""
    import cv2
    import numpy as np
    roster = roster_of(e)
    live = getattr(e, "frozen", None) is None
    members = [mb for mb in members if roles_of(mb[0])]  # operator names only
    e.squad_names = [mb[0] for mb in members]
    for name, cx, cy in members:
        # 50 px wider on the left than the portrait itself: the label's centre moves with the name's length and with
        # how much of it the text pass caught (予愿安洁莉娜 11-12: her face ended up half outside a 135 px crop)
        crop = frame[max(0, cy - 105):cy + 12, max(0, cx - 215):cx - 30]
        if crop.size == 0:
            continue
        _keep_portrait(e, name, crop)
    return roster


def _alias_of(a, b):
    """Two operator names where one is the other with something in front / behind (安洁莉娜 / 予愿安洁莉娜,
    凯尔希 / 凯尔希·思衡托): a long name whose label is read cut short turns into the other operator."""
    return a != b and len(a) >= 2 and len(b) >= 2 and (a.endswith(b) or b.endswith(a) or a.startswith(b) or b.startswith(a))


def _same_art(p, q):
    """Do two stored portraits show the same picture?  (the middle of one found in the other)"""
    import cv2
    h, w = q.shape[:2]
    c = q[h // 4:h - h // 4, w // 4:w - w // 4]
    if c.shape[0] > p.shape[0] or c.shape[1] > p.shape[1] or c.size == 0:
        return False
    return float(cv2.matchTemplate(p, c, cv2.TM_CCOEFF_NORMED).max()) >= 0.8


def _alias_pick(e, scores):
    """scores: [(score, name)] best first.  When the two best are such a pair and both match (the same art was once
    saved under the cut-short name too), it is ONE operator: the one in this squad, else the longer name (a name is
    only ever cut short, never lengthened).  -> scores with the loser removed."""
    if len(scores) < 2 or not _alias_of(scores[0][1], scores[1][1]) or scores[0][0] - scores[1][0] >= 0.1 or scores[1][0] < 0.75:
        return scores
    a, b = scores[0][1], scores[1][1]
    squad = getattr(e, "squad_names", None) or []
    keep = a if (a in squad and b not in squad) else (b if (b in squad and a not in squad) else max((a, b), key=len))
    return [(max(scores[0][0], scores[1][0]), keep)] + scores[2:]


def _keep_portrait(e, name, crop):
    import cv2
    roster = roster_of(e)
    for other, port in list(roster.items()):             # the same picture already under the longer name: this label
        if _alias_of(name, other) and len(other) > len(name) and _same_art(port, crop):   # was read cut short
            return
    roster[name] = crop.copy()
    for other, port in list(roster.items()):             # ... or saved earlier under the cut-short name: drop that one
        if _alias_of(name, other) and len(other) < len(name) and _same_art(crop, port):
            roster.pop(other, None)
            if getattr(e, "frozen", None) is None and not os.environ.get("ARKFAST_OFFLINE"):
                try:
                    os.replace(os.path.join(_ROSTER_DIR, other + ".png"), os.path.join(_ROSTER_DIR, other + ".png.mislabel"))
                except OSError:
                    pass
    if getattr(e, "frozen", None) is None and not os.environ.get("ARKFAST_OFFLINE"):
        try:
            os.makedirs(_ROSTER_DIR, exist_ok=True)
            cv2.imencode(".png", crop)[1].tofile(os.path.join(_ROSTER_DIR, name + ".png"))
        except (OSError, cv2.error):
            pass


def remember_portraits(e, frame, cards):
    """cards: [(name, cx, cy)] of the name labels on the recruit page (招募 / 临时招募 / 进阶 cards: the same card as on
    the squad page, portrait left of the name).  Keeps the portrait of every real operator name, so someone recruited
    in this run is known on the deploy bar and on the 先行一步 page before the squad page is ever opened.
    The squad list (`e.squad_names`) is not touched: these are candidates, not members."""
    n = 0
    for name, cx, cy in cards:
        if not roles_of(name) or cx - 215 < 380 or cy - 105 < 60 or cy + 12 > 640:
            continue                                     # not an operator / the card is cut by the list's edge
        crop = frame[cy - 105:cy + 12, cx - 215:cx - 30]
        if crop.shape[:2] != (117, 185) or float(crop.std()) < 25:
            continue
        _keep_portrait(e, name, crop)
        n += 1
    return n


def roster_of(e):
    """Portraits by name: this daemon's memory; a live daemon starts from the ones saved on disk."""
    r = getattr(e, "roster", None)
    if r is None:
        r = {}
        # offline tests: ARKFAST_ROSTER_DIR = a folder of saved portraits to start from (never the live cache)
        src = _ROSTER_DIR if getattr(e, "frozen", None) is None and not os.environ.get("ARKFAST_OFFLINE") \
            else os.environ.get("ARKFAST_ROSTER_DIR")
        if src and os.path.isdir(src):
            import cv2
            import numpy as np
            for f in os.listdir(src):
                if f.endswith(".png"):
                    img = cv2.imdecode(np.fromfile(os.path.join(src, f), dtype=np.uint8), cv2.IMREAD_COLOR)
                    if img is not None:
                        r[f[:-4]] = img
        e.roster = r
    return r


def card_name(e, frame, card):
    """(name, score) of a deploy card from the remembered squad portraits, or (None, best score)."""
    import cv2
    ix, iy = card["ix"], card["iy"]
    patch = frame[iy + 34:iy + 80, ix + 10:ix + 66]
    if patch.shape[:2] != (46, 56):
        return None, 0.0
    scores = []
    for name, port in roster_of(e).items():
        roles = roles_of(name)
        if not roles or card["role"] not in roles:    # only real operator names (OCR scraps never compete)
            continue
        best = -1.0
        for s in (0.85, 0.95, 1.05):
            q = cv2.resize(patch, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            if q.shape[0] <= port.shape[0] and q.shape[1] <= port.shape[1]:
                best = max(best, float(cv2.matchTemplate(port, q, cv2.TM_CCOEFF_NORMED).max()))
        scores.append((best, name))
    scores.sort(reverse=True)
    scores = _alias_pick(e, scores)
    if scores and scores[0][0] >= 0.8 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= 0.08):
        return scores[0][1], scores[0][0]
    return None, (scores[0][0] if scores else 0.0)


FORWARD_GRID = [(730 + int(c * 111.5), 224 + r * 110) for r in range(2) for c in range(5)]


def forward_elite(frame):
    """Read the current (left) card. The right preview locates the emblem even for an E1 operator."""
    import cv2
    import numpy as np
    from pathlib import Path
    if frame is None or frame.shape[:2] != (720, 1280):
        return None
    path = Path(__file__).resolve().parents[1] / "data/tpl/forward_e2_chevrons.png"
    if not path.is_file():
        return None
    mark = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if mark is None:
        return None
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    def score(region, pattern):
        return cv2.minMaxLoc(cv2.matchTemplate(region, pattern, cv2.TM_CCOEFF_NORMED))
    _, preview_score, _, (dx, dy) = score(gray[320:426, 405:550], mark)
    if preview_score < 0.80:
        return None
    x, y = 405 + dx - 309, 320 + dy
    patch = gray[y-5:y+35, x-9:x+38]
    current = score(patch, mark)[1]
    if current >= 0.80:
        return 2
    # Absence is meaningful only on a readable pair of character cards. Reject obscured or transitory panels.
    face = gray[y-74:y-30, x-33:x+60]
    preview = gray[y-80:y-24, x+267:x+378]
    pair = score(preview, face)[1]
    if current < 0.42 and patch.std() >= 15 and face.std() >= 18 and pair >= 0.72:
        return 1
    # 赤刃明霄陈's diagonal shoulder trim correlates weakly with the emblem.
    # For marginal matches require nearly identical portraits and verify that
    # the bright strokes present on the right are absent from the left card.
    if (current < 0.48 and preview_score >= 0.90 and pair >= 0.95
            and patch.std() >= 15 and face.std() >= 18):
        h,w = mark.shape
        strokes = mark > 220
        right = gray[y:y+h, x+309:x+309+w][strokes]
        left = gray[y:y+h, x:x+w][strokes]
        if len(right) >= 120 and right.mean() >= 220 and right.mean() - left.mean() >= 50:
            return 1
    return None


def _portrait_score(port, sizes):
    import cv2
    return max((float(cv2.matchTemplate(port, q, cv2.TM_CCOEFF_NORMED).max()) for q in sizes
                if q.shape[0] <= port.shape[0] and q.shape[1] <= port.shape[1]), default=-1.)


def _forward_scores(e, tiles, *, shortlist=False):
    """Match at all three scales. Full rankings by default, or all candidates
    able to affect the winner and the 0.10 acceptance margin on the scout UI.
    """
    import cv2
    import numpy as np
    from concurrent.futures import ThreadPoolExecutor

    roster = {name: port for name, port in roster_of(e).items() if roles_of(name)}
    attr = "_forward_decision_cache" if shortlist else "_forward_scores_cache"
    prior, memo = getattr(e, attr, ({}, {}))
    # A newly selected card can name an unknown portrait on this very
    # page. Adding candidates can only raise the best score, so all old
    # contenders within the acceptance margin are still covered. A changed
    # image or a removed name can lower it and must invalidate the shortlist.
    added = roster.keys() - prior.keys()
    stable = prior.keys() <= roster.keys() and all(
        port.dtype == roster[name].dtype and np.array_equal(port, roster[name])
        for name, port in prior.items())
    if not stable or len(added) > 2:
        prior = {name: port.copy() for name, port in roster.items()}
        memo, added = {}, set()
    elif added:
        prior = {**prior, **{name: roster[name].copy() for name in added}}

    # Retain only this page. Do not mutate the previous memo in case an
    # interrupted comparison has to be retried.
    keys = [(tile.shape, tile.dtype.str, tile.tobytes()) for tile in tiles]
    fresh, needles = {}, {}
    for key, tile in zip(keys, tiles):
        if key in fresh or key in needles:
            continue
        if key in memo and not added:
            fresh[key] = memo[key]
            continue
        sizes = [tile if scale == 1.0 else cv2.resize(
            tile, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA) for scale in (0.95, 1.0, 1.05)]
        if key in memo:
            new_scores = [(_portrait_score(prior[name], sizes), name) for name in added]
            fresh[key] = sorted(memo[key] + new_scores, reverse=True)
        else:
            needles[key] = sizes
    if needles:
        entries = list(prior.items())
        allowed, first = None, {}
        backend = getattr(e, "fast_ocr", None)
        if shortlist and backend is not None and len(entries) >= 32:
            try:
                bounds = backend.portrait_bounds(entries, list(needles.values()))
                if bounds is not None and bounds.shape == (len(entries), len(needles)):
                    allowed = []
                    for j, sizes in enumerate(needles.values()):
                        i = int(bounds[:, j].argmax())
                        lead = _portrait_score(entries[i][1], sizes)
                        first[j, i] = lead
                        # The true maximum cannot be below an exact comparison.
                        # Keep every possible competitor, plus .01 numerical slack.
                        column = bounds[:, j]
                        if lead > column[i] + .01 or not np.isfinite(column).all():
                            allowed = None
                            break
                        allowed.append(set(np.flatnonzero(column >= lead - .11).tolist()))
            except Exception:
                allowed = None

        def score(batch):
            rows = [[] for _ in needles]
            for i in batch:
                name, port = entries[i]
                for j, sizes in enumerate(needles.values()):
                    if allowed is not None and i not in allowed[j]:
                        continue
                    value = first[j, i] if (j, i) in first else _portrait_score(port, sizes)
                    rows[j].append((value, name))
            return rows

        # A partly learned squad can have nine unknown avatars. Even 30
        # references then mean 810 exact matches. Balance by the work left
        # after the bound check, not by the nominal roster size.
        comparisons = (len(entries)*len(needles) if allowed is None else sum(map(len, allowed)))
        workers = min(6, max(1, (os.cpu_count() or 2)//2), max(1, len(entries)),
                      max(1, (comparisons+11)//12))
        if workers == 1:
            batches = [score(range(len(entries)))]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="portraits") as pool:
                batches = list(pool.map(score, [range(i, len(entries), workers) for i in range(workers)]))
        for key, groups in zip(needles, zip(*batches)):
            fresh[key] = sorted((row for group in groups for row in group), reverse=True)
    setattr(e, attr, (prior, fresh))
    return [_alias_pick(e, fresh[key]) for key in keys]


def forward_tiles(e, frame, *, selection_only=False):
    """先行一步 (send someone ahead): the 2x5 grid of operator avatars on the right.
    -> [{"i": 1..10, "x", "y", "name" | None, "score", "selected"}] for the places that hold an avatar.
    Names: the tile shows the same art as the squad page portrait at the same scale (measured 11-11: the right
    name 0.89-0.96, the next one <= 0.71), else a tile learned earlier on this page (`remember_forward`).
    An avatar is there when the tile's right and bottom outline are (>= 41 / 35 on 5 frames; empty <= 17 / 10);
    the chosen one has a teal glow (0.145 of the tile; others 0.000)."""
    import cv2
    import numpy as np
    g = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.float32)
    out = []
    occupied = []
    for i, (cx, cy) in enumerate(FORWARD_GRID, 1):
        right = max(float(np.abs(g[cy - 35:cy + 35, x + 2] - g[cy - 35:cy + 35, x - 2]).mean()) for x in range(cx + 44, cx + 58))
        bottom = max(float(np.abs(g[y + 2, cx - 35:cx + 35] - g[y - 2, cx - 35:cx + 35]).mean()) for y in range(cy + 46, cy + 60))
        if right < 25 or bottom < 20:
            continue
        reg = frame[cy - 52:cy + 56, cx - 56:cx + 52].astype(np.int16)
        b, gg, rr = reg[..., 0], reg[..., 1], reg[..., 2]
        teal = float(((gg >= 140) & (b >= 120) & (gg - rr >= 50) & (b - rr >= 30)).mean())
        tile = frame[cy - 36:cy + 36, cx - 36:cx + 36]
        occupied.append((i, cx, cy, tile, teal))
    if not occupied:
        return []
    if selection_only:
        # The glow selects the card to cross-check with the name written on
        # the left. A roster search cannot contribute evidence for this step.
        return [dict(i=i, x=x, y=y, selected=teal >= .05) for i, x, y, _, teal in occupied]
    rankings = _forward_scores(e, [row[3] for row in occupied], shortlist=True)
    for (i, cx, cy, tile, teal), scores in zip(occupied, rankings):
        name, score = None, (scores[0][0] if scores else 0.0)
        if scores and scores[0][0] >= 0.8 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= 0.1):
            name = scores[0][1]
        if name is None:                                  # a tile named on this page before (forwardscan / a tap)
            inner = tile[4:68, 4:68]
            seen = [(float(cv2.matchTemplate(tile, t, cv2.TM_CCOEFF_NORMED).max()), nm) for t, nm in getattr(e, "forward_seen", [])
                    if t.shape == inner.shape]
            seen.sort(reverse=True)
            if seen and seen[0][0] >= 0.85 and (len(seen) == 1 or seen[0][0] - seen[1][0] >= 0.08):
                name, score = seen[0][1], seen[0][0]
        out.append({"i": i, "x": cx, "y": cy, "name": name, "score": round(score, 2), "selected": teal >= 0.05})
    return out


def remember_forward(e, frame, tile, name):
    """The chosen tile's name was read from the page's own sentence: keep the tile's look for later reads."""
    seen = [x for x in getattr(e, "forward_seen", []) if x[1] != name]
    cx, cy = tile["x"], tile["y"]
    seen.append((frame[cy - 32:cy + 32, cx - 32:cx + 32].copy(), name))
    e.forward_seen = seen[-24:]
    if roles_of(name) and name not in roster_of(e):
        # nobody has this operator's portrait yet: the avatar tile is the same art at the same scale as the squad
        # portrait and the deploy card (card patch inside a 92 px tile: 0.85-0.94, others <= 0.66, rogue6 11-11),
        # so it can stand in for the portrait — the deploy bar and later 先行一步 pages will know the name
        _keep_portrait(e, name, frame[cy - 46:cy + 46, cx - 46:cx + 46])


def card_state(frame, card):
    """'冷却' when the card is the red cooldown tile, else None (cost vs. the HUD decides 可放/费用不够)."""
    import cv2
    import numpy as np
    ix, iy = card["ix"], card["iy"]
    body = frame[iy + 32:iy + 92, ix + 7:ix + 67]
    if body.size == 0:
        return None
    hsv = cv2.cvtColor(body, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    return "冷却" if _cooling(body) else None


def _cooling(body):
    """Red cooldown tile with the white timer ring.  Measured: cooldown red 0.30-0.75 + white 0.05-0.14 (darker red on
    dark maps); red-haired art (予愿安洁莉娜) red 0.44-0.53 white 0; light hair (三角初华) white 0.11 red 0.05."""
    import cv2
    hsv = cv2.cvtColor(body, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    red = ((h <= 8) | (h >= 172)) & (s >= 100) & (v >= 40)
    white = (s < 40) & (v > 200)
    return float(red.mean()) >= 0.6 and float(white.mean()) >= 0.03   # strict: the countdown OCR is the main signal


PC_VIEW = (147, 83, 1133, 637)        # x, y, w, h: this part of a PC-client frame, scaled to 1280x720, has the
                                      # deploy bar / cost / 剩余可放置角色 where the mobile layout has them


PC_X0 = (147, 122, 97, 135, 110)      # x origins tried for the window: re-cropped recordings sit further left


def pc_view(frame, box=None):
    """The bottom-right HUD block of a PC-client battle frame in the usual geometry (see PC_VIEW)."""
    import cv2
    x, y, w, h = box or PC_VIEW
    return cv2.resize(frame[y:y + h, x:x + w], (frame.shape[1], frame.shape[0]), interpolation=cv2.INTER_LINEAR)


def pc_back(x, y, box=None):
    """A point of pc_view() in the coordinates of the real frame."""
    b = box or PC_VIEW
    return int(round(b[0] + x * b[2] / 1280.0)), int(round(b[1] + y * b[3] / 720.0))


def pc_find(frame):
    """The PC window that shows the most deploy cards: (view, box, cards, junk), or None when none shows two."""
    best = None
    for x0 in PC_X0:
        box = (x0,) + PC_VIEW[1:]
        vf = pc_view(frame, box)
        j = []
        c = bar_cards(vf, junk=j)
        if len(c) >= 2 and (best is None or len(c) > len(best[2])):
            best = (vf, box, c, j)
    return best


def _note_tokens(e, cards):
    """Remember which summon cards are in the bar now (and before): the tracker names a summon placed by hand."""
    cur = [(k.get("token"), k.get("owner")) for k in cards if k.get("role") == "Drone"]
    old = getattr(e, "bar_tokens", None)
    if old and old != cur:
        e.bar_tokens_prev = old
    e.bar_tokens = cur


_TOKEN_ART = None


def token_art():
    """[(patch, token name, owner)] from data/token_cards.npz (dev/tools/build_token_cards.py)."""
    global _TOKEN_ART
    if _TOKEN_ART is None:
        _TOKEN_ART = []
        try:
            import numpy as np
            with np.load(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "token_cards.npz")) as z:
                for k in z.files:
                    name, owner, _ = k.rsplit("|", 2)
                    _TOKEN_ART.append((z[k].astype("float32"), name, owner))
        except (OSError, ValueError):
            pass
    return _TOKEN_ART


def drone_art(frame, x, y=660):
    """The icon of a 召唤物 card (the white drawing under its cost label) as a 32x50 grey patch, None off-screen.
    (x, y) = the card's tap point; a card lifted by a tap sits 13 px higher."""
    import cv2
    import numpy as np
    dy = int(y) - 660
    x0, y0 = int(x) - 50, 626 + dy
    if x0 < 0 or x0 + 100 > frame.shape[1] or y0 < 0 or y0 + 64 > frame.shape[0]:
        return None
    g = cv2.GaussianBlur(cv2.cvtColor(frame[y0:y0 + 64, x0:x0 + 100], cv2.COLOR_BGR2GRAY).astype(np.float32), (3, 3), 0)
    return cv2.resize(g, (50, 32), interpolation=cv2.INTER_AREA)


def _art_ncc(p, q):
    """Normalised correlation of two icon patches: the card is see-through and dims when the cost is short, so
    brightness says nothing — the drawing does."""
    import numpy as np
    p, q = p - p.mean(), q - q.mean()
    return float((p * q).sum() / (np.sqrt(float((p * p).sum()) * float((q * q).sum())) + 1e-6))


ART_SAME, ART_OTHER = 0.80, 0.50      # the same card reads 0.89-0.99, another card 0.32 at most (无主地 / 焦土之家 frames)


def _name_drones(e, cards, frame=None):
    """Which summon / device each 召唤物 card of one bar read is (pilot 11-14, 无主地: the level's 罗德岛临时雇员 ×5 and
    深海色's 触手 both cost 5 — the card was called 触手 while 深海色 herself was still in the bar).
     - by its icon first: the icons in data/token_cards.npz and those named for sure earlier in this battle;
     - an operator's summon card is in the bar only while the operator stands on the field: owners whose own card
       is in the bar are out;
     - a candidate whose icon is known and is not the one on the card is out for that card;
     - the rest by cost: exactly one candidate fits the card, and no other unnamed card competes for it.
    A card nothing settles stays unnamed (召唤物)."""
    drones = [k for k in cards if k.get("role") == "Drone"]
    if not drones:
        return
    in_bar = {k["name"] for k in cards if k.get("name") and k.get("role") != "Drone"}
    d = token_data()
    cands, seen = [], set()
    for t, o in ([(t, o) for o in squad_ops(e) if o not in in_bar for t in d["ops"].get(o, [])]
                 + [(t, STAGE_OWNER) for t in stage_cards(e)]):
        if (t["name"], o) not in seen:
            seen.add((t["name"], o))
            cands.append((t, o))
    ruled_out = any(d["ops"].get(o) for o in squad_ops(e) if o in in_bar)
    learned = getattr(e, "token_thumbs", None)
    if learned is None:
        learned = e.token_thumbs = []
    known = token_art() + learned
    pc = bool(getattr(e, "bar_pc", False))                # (a PC-client bar is drawn at another scale: no icon read)
    arts = {}
    for k in drones:
        arts[id(k)] = (drone_art(frame, k["x"], k["y"]) if frame is not None and not pc and k.get("state") != "冷却" else None)
        k.update(token=None, owner=None)
    left, todo = list(cands), []
    for k in drones:                                      # 1. the icon
        th, hit = arts[id(k)], None
        if th is not None and known:
            sc, nm, ow = max(((_art_ncc(th, q), nm, ow) for q, nm, ow in known), key=lambda v: v[0])
            if sc >= ART_SAME and ow not in in_bar:
                hit = (nm, ow)
        if hit is not None:
            k.update(token=hit[0], owner=hit[1])
            left = [c for c in left if (c[0]["name"], c[1]) != hit]
        else:
            todo.append(k)

    def other_icon(k, c):                                 # the card shows an icon, the candidate's is known: not it
        th = arts[id(k)]
        mine = [q for q, nm, ow in known if (nm, ow) == (c[0]["name"], c[1])]
        return th is not None and bool(mine) and max(_art_ncc(th, q) for q in mine) < ART_OTHER

    def options(k):
        cost = k.get("cost")
        fit = [c for c in left if not other_icon(k, c)]
        if len(cands) == 1 and not ruled_out and len(drones) == 1:
            return fit                                    # the only kind there can be in this battle
        if cost is None or not fit:
            return []
        gap = lambda c: abs((c[0].get("cost") if c[0].get("cost") is not None else 99) - cost)
        near = min(gap(c) for c in fit)
        return [c for c in fit if gap(c) == near] if near <= 2 else []

    opts = {id(k): options(k) for k in todo}              # 2. the cost
    for k in todo:
        mine = opts[id(k)]
        if len(mine) != 1 or any(mine[0] in opts[id(o)] for o in todo if o is not k):
            continue
        k.update(token=mine[0][0]["name"], owner=mine[0][1])
        th = arts[id(k)]
        if th is not None and not any((nm, ow) == (k["token"], k["owner"]) and _art_ncc(th, q) >= ART_SAME for q, nm, ow in known):
            learned.append((th, k["token"], k["owner"]))
            del learned[:-24]


def _bar_hist(e):
    attr = "bar_hist" if getattr(e, "frozen", None) is None else "bar_hist_offline"
    h = getattr(e, attr, None)
    if h is None:
        h = []
        setattr(e, attr, h)
    return h


def _bar_note(e, cards):
    """Keep the last bar reads (time, cards): which card a finger lifted is looked up here (card_drop_lines)."""
    if not cards:
        return
    h = _bar_hist(e)
    h.append((_now(e), [{"x": k["x"], "role": k["role"], "name": k.get("name"), "token": k.get("token"),
                         "owner": k.get("owner"), "uses": k.get("uses")} for k in cards]))
    del h[:-120]


def _hms(t):
    import time
    if t > 1e6:
        return time.strftime("%H:%M:%S", time.localtime(t))
    return f"{int(t // 3600):02d}:{int(t % 3600 // 60):02d}:{int(t % 60):02d}"


def _resolve_drops(e, tr):
    """Fill in tr["card_drop"]: which card the finger lifted (the last bar read before it came down) and, for a
    召唤物 card, whether the count on it went down afterwards.  The count changes a read or two after the swipe:
    the reads of the next 10 s count (up to the next time a 召唤物 card is lifted)."""
    h = _bar_hist(e)
    drops = tr.get("card_drop") or []
    for i, cd in enumerate(drops):
        if "card" not in cd:
            before = [x for x in h if x[0] <= cd["t0"] + 0.15 and cd["t0"] - x[0] <= 60]
            if not before:
                continue
            t_b, cs = before[-1]
            k = min(cs, key=lambda c: abs(c["x"] - cd["x0"]))
            cd["card"] = dict(k, age=cd["t0"] - t_b) if abs(k["x"] - cd["x0"]) <= 62 else None
        k = cd["card"]
        if not k or k["role"] != "Drone":
            continue
        if not k["token"]:
            # unnamed when the finger came down: a later read of the card on the same spot may have named it
            nm = next((c for x in h if 0 < x[0] - cd["t0"] <= 60 for c in x[1] if c["role"] == "Drone" and c["token"]
                       and abs(c["x"] - k["x"]) <= 12), None)
            if nm is not None:
                k.update(token=nm["token"], owner=nm["owner"])
        if cd.get("placed") is not None:
            continue
        nxt = min((d2["t0"] for d2 in drops[i + 1:] if (d2.get("card") or {}).get("role", "Drone") == "Drone"), default=1e18)
        end = min(cd["t"] + 10.0, nxt + 0.15)
        seen_same = False
        for t_r, cs in h:
            if not cd["t"] + 0.4 <= t_r <= end:
                continue
            same = [c for c in cs if c["role"] == "Drone"
                    and ((k["token"] and c["token"] == k["token"]) or abs(c["x"] - k["x"]) <= 12)]
            if not same:
                cd["placed"], cd["cnt"] = True, f"卡上次数{k['uses'] if k['uses'] is not None else '?'}→卡离开了部署栏"
                break
            if k["uses"] is not None and same[0]["uses"] is not None:
                if same[0]["uses"] < k["uses"]:
                    cd["placed"], cd["cnt"] = True, f"卡上次数{k['uses']}→{same[0]['uses']}"
                    break
                seen_same = True
        else:
            if h and h[-1][0] > end and seen_same:
                cd["placed"], cd["cnt"] = False, f"卡上次数{k['uses']}没变"


def drop_token(tr, t, born):
    """(token, owner) of the 召唤物 card the user let go on / next to tile t around the time its unit showed up."""
    best = None
    for cd in tr.get("card_drop") or []:
        k = cd.get("card")
        if not k or k["role"] != "Drone" or not k["token"] or not cd["tile"] or cd.get("placed") is False:
            continue
        dist = abs(cd["tile"][0] - t[0]) + abs(cd["tile"][1] - t[1])
        if dist <= 1 and -3.0 <= born - cd["t"] <= 20.0 and (best is None or dist < best[0]):
            best = (dist, k["token"], k["owner"])
    return best[1:] if best else None


def card_drop_lines(e, tr):
    """The 召唤物 / device cards the user carried out of the bar in this battle (touch record): which card, the tile
    under the point where it was let go (side view), the direction swipe that followed, and the count on the card
    before / after.  Such units may never show among the field units (罗德岛临时雇员 leaves after a few seconds) —
    this line is their only trace."""
    res = []
    for cd in tr.get("card_drop") or []:
        k = cd.get("card")
        if not k or k["role"] != "Drone":
            continue
        placed = cd.get("placed")
        if placed is False and not cd["dir"]:
            continue                                     # carried out and put back: nothing was placed
        who = k["token"] or "召唤物(没认出是哪种)"
        own = ("(本关给的装置)" if k["owner"] == STAGE_OWNER else f"({k['owner']}的)") if k.get("owner") else ""
        res.append(f"{who}{own} → " + (f"{cd['tile'][0]},{cd['tile'][1]}" if cd["tile"] else "格子看不出")
                   + (f" 朝{cd['dir']}" if cd["dir"] else " 没有方向拖动")
                   + f" [{_hms(cd['t'])} 落点{cd['x']},{cd['y']} " + (cd.get("cnt") or "卡上次数还没变(刚放下, 等下一次读部署栏)")
                   + ("; 可能没放成" if placed is False else "")
                   + (f"; 部署栏是{k['age']:.0f}秒前读的" if k.get("age", 0) > 10 else "") + "]")
    if not res:
        return []
    return ["召唤物卡部署(用户拖卡, 触摸记录): " + " | ".join(res[-6:])
            + " | 格子按松手时的侧视落点换算(可能差一格); 这类单位不一定出现在“场上单位”里"]


def bar_info(e, frame, cost_now=None, ocr=None, words=None):
    """Every deploy card: name (squad portrait match / learned), class, cost, state and its tap point."""
    out = []
    key = None
    if words is None and ocr is not None:
        # the bar strip unchanged since an earlier read: reuse it (only 可放 / 费用不够 depends on the cost now)
        key = (frame[566:720:2, 280:1280:2] >> 2).tobytes()
        memo = getattr(e, "_bar_memo", None)
        if memo is None:
            memo = e._bar_memo = {}
        hit = memo.get(key)
        if hit is not None:
            e.bar_junk, e.bar_raised = hit[1], hit[2]
            res = []
            for k in hit[0]:
                k = dict(k)
                if k["state"] is None and k["cost"] is not None and cost_now is not None:
                    k["state"] = "可放" if k["cost"] <= cost_now else "费用不够"
                if k.get("role") == "Drone" and not k.get("token"):
                    tok, owner = guess_token(e, k.get("cost"), [b["name"] for b in hit[0] if b.get("name")])
                    k.update(token=tok, owner=owner)
                res.append(k)
            _name_drones(e, res, frame)
            _note_tokens(e, res)
            return res
    timers = _timer_words(words)
    junk = []
    cards = bar_cards(frame, words=words, junk=junk)
    e.bar_pc = False
    if len(cards) <= 1 and getattr(e, "frozen", None) is not None:
        # an offline frame with no card where the bar should be (or one lone cooldown tile): a recording of the PC
        # client?  Its bar is drawn smaller; look again through the scaled view (never done on live frames)
        found = pc_find(frame)
        if found is not None and len(found[2]) > len(cards):
            frame, e.pc_box, cards, junk = found
            timers, words = [], None
            e.bar_pc = True
    e.bar_junk = junk                                       # icons of an open unit panel, not cards
    e.bar_raised = [c for c in cards if c["iy"] <= 590]     # a picked-up card sits 13 px higher (icon y 585)
    base = []
    for c in cards:
        nm, sc = card_name(e, frame, c)
        if nm is None:
            nm = _known(e, c)
        cost = None
        if ocr is not None:
            raw = ocr(frame, (c["ix"] + 26, c["iy"] + 3, 44, 27))   # below the cost icon's stem (it turns 6 into 8)
            mm = re.search(r"\d{1,2}", (raw or "").replace("O", "0").replace("o", "0"))
            cost = int(mm.group(0)) if mm else None
        tw = next((t for tx, t in timers if abs(tx - c["x"]) < 50), None)
        st = "冷却" if tw else card_state(frame, c)
        timer = tw
        if st == "冷却" and timer is None and ocr is not None:
            mm = re.search(r"\d{1,3}(?:\.\d)?", ocr(frame, (c["ix"] + 10, c["iy"] + 45, 80, 40)) or "")
            timer = mm.group(0) if mm else None
        base.append({"name": nm, "role": c["role"], "cost": cost, "state": st, "timer": timer, "x": c["x"], "y": c["y"],
                     "score": round(sc, 2), "card": c})
        if c["role"] == "Drone":                         # which summon, whose, how many left (the "X6" on the card)
            others = [b["name"] for b in base if b.get("name")]
            tok, owner = guess_token(e, cost, others)
            uses = None
            if ocr is not None:
                mm = re.search(r"[Xx×]\s*(\d{1,2})", (ocr(frame, (c["x"] + 6, 692, 62, 28)) or "").replace("O", "0"))
                uses = int(mm.group(1)) if mm else None
            base[-1].update(token=tok, owner=owner, uses=uses)
        if st is None and cost is not None and cost_now is not None:
            st = "可放" if cost <= cost_now else "费用不够"
        out.append(dict(base[-1], state=st))
    if key is not None and all(k["name"] or k["role"] == "Drone" or k["state"] == "冷却" for k in base):
        # (a card whose face was not recognised yet is looked at again next time: the roster may have been learned)
        if len(e._bar_memo) > 60:
            e._bar_memo.clear()
        e._bar_memo[key] = (base, e.bar_junk, e.bar_raised)
    _name_drones(e, out, frame)
    _note_tokens(e, out)
    try:
        _name_by_cost(e, out)
    except Exception:
        pass
    if getattr(e, "bar_pc", False):                         # tap points back in the real frame's coordinates
        for k in out:
            k["x"], k["y"] = pc_back(k["x"], k["y"], getattr(e, "pc_box", None))
    return out


def _net(name):
    if name not in _NETS:
        import cv2
        _NETS[name] = None
        for root in (os.path.join(os.environ.get("BLACKFLOW_MAA_RESOURCE", "~/maa-cli/data/resource"), "onnx"), "~/maa-cli/data/MaaResource/resource/onnx"):
            p = os.path.join(os.path.expanduser(root), name + ".onnx")
            if os.path.exists(p):
                try:
                    _NETS[name] = cv2.dnn.readNetFromONNX(p)
                except cv2.error:
                    pass
                break
    return _NETS[name]


def field_boxes(frame, thr=0.3, low=None):
    """Deployed allied units (and summons): [(cx, cy, w, h, score)] of MAA operators_det boxes, score >= 0.3 as MAA
    (BattlefieldDetector Threshold; 0.35 missed a unit just placed and some in shield bubbles; they sit on the
    unit's HP/SP bars, about half a tile below the tile centre).
    low=0.2: returns (boxes, weak) where weak are the boxes scoring low..thr — the tracker keeps a unit it already
    knows on such a box (a 魂灵之影 hovers around 0.25-0.3 and used to blink in and out)."""
    import cv2
    import numpy as np
    net = _net("operators_det")
    if net is None:
        return None
    # the whole screen stretched to 640x640 (a letterboxed input misses units on dim / paused frames)
    sx, sy = frame.shape[1] / 640.0, frame.shape[0] / 640.0
    net.setInput(cv2.dnn.blobFromImage(cv2.resize(frame, (640, 640), interpolation=cv2.INTER_AREA), 1 / 255.0, (640, 640), swapRB=True))
    out = net.forward()[0].T
    floor = thr if low is None else min(low, thr)
    keep = out[out[:, 4] >= floor]
    if not len(keep):
        return [] if low is None else ([], [])
    rects = [[float((cx - w / 2) * sx), float((cy - h / 2) * sy), float(w * sx), float(h * sy)] for cx, cy, w, h, _ in keep]
    idx = np.array(cv2.dnn.NMSBoxes(rects, keep[:, 4].tolist(), floor, 0.5)).flatten()
    res = []
    for i in idx:
        x, y, w, h = rects[i]
        cx, cy = x + w / 2, y + h / 2
        # never the deploy bar / HUD (cards start at y~598).  A unit on the lowest tile row has its bars at
        # y 570-600: kept when the box is a sure one (铁腕迷思 11-11: 机械师 on 1,5, box (640,588) 0.82 on every
        # frame, was thrown away by a flat `cy < 565`; over 569 recorded battle frames the only other sure boxes
        # down there are 3 real units and 4 that map to no tile).  The tile check that follows drops the rest.
        if cy < 565 or (cy < 604 and float(keep[i, 4]) >= 0.5 and w >= 80):
            res.append((round(cx), round(cy), round(w), round(h), round(float(keep[i, 4]), 2)))
    res.sort(key=lambda b: (b[1], b[0]))
    if low is None:
        return res
    return [b for b in res if b[4] >= thr], [b for b in res if b[4] < thr]


_TILE_CACHE = {}


def _tiles(m, side=False):
    key = m["level"] + str(m["view"]) + ("side" if side else "")
    if key not in _TILE_CACHE:
        H, W = m["h"], m["w"]
        _TILE_CACHE[key] = {(r, c): tile_xy(m, r, c, side) for r in range(H) for c in range(W)}
    return _TILE_CACHE[key]


def box_tile(m, box, side=False):
    """The tile a field box belongs to: the deployable tile nearest to the point ~0.43 box widths above the box
    centre (the box hugs the HP/SP bars under the unit and is about one tile wide; measured over 11 stages:
    tile centre = box centre - 40..44 px for 92..112 px wide boxes)."""
    H, W = m["h"], m["w"]
    pos = _tiles(m, side)
    cx, cy, bw = box[0], box[1], max(box[2], 60)
    ty = cy - 0.43 * bw
    best = None
    for (r, c), (x, y) in pos.items():
        if m["grid"][H - 1 - r][c] not in "近高":
            continue
        d = math.hypot(x - cx, y - ty)
        if d <= 0.32 * bw and (best is None or d < best[0]):
            best = (d, r, c)
    return (best[1], best[2]) if best else None


def skill_ready(frame, x, y):
    """Probability that the unit standing on the tile at screen (x, y) has its skill ready (MAA skill_ready_cls)."""
    import cv2
    import numpy as np
    net = _net("skill_ready_cls")
    if net is None:
        return None
    crop = frame[y - 140:y - 76, x - 28:x + 36]
    if crop.shape[:2] != (64, 64):
        return None
    blob = cv2.dnn.blobFromImage(crop, 1 / 255.0, (64, 64), swapRB=True)
    blob = ((blob - np.array([0.485, 0.456, 0.406], np.float32).reshape(1, 3, 1, 1))
            / np.array([0.229, 0.224, 0.225], np.float32).reshape(1, 3, 1, 1)).astype(np.float32)
    net.setInput(blob)
    o = net.forward()[0]
    p = np.exp(o - o.max())
    return float(p[2] / p.sum())


DIR4 = ("右", "下", "左", "上")                         # MAA deploy_direction_cls class order
# usual tile of a card class whose operator is not known by name (snipers/casters/medics/supporters stand on high
# ground, vanguards/guards/defenders on the ground; specialists and summons go either way)
ROLE_TILE = {"Sniper": "高", "Caster": "高", "Medic": "高", "Support": "高", "Pioneer": "近", "Warrior": "近", "Tank": "近"}


def facing_cls(frame, x, y):
    """MAA deploy_direction_cls on the 96x96 crop centred on the tile (normal view), RGB/255 without mean/std as in
    MAA's BattlefieldClassifier -> probabilities in DIR4 order, or None.  Matches the chevron on 330/375 recorded
    units (right/left nearly always); it is what reads 'up', whose chevron hides behind the sprite."""
    import cv2
    import numpy as np
    net = _net("deploy_direction_cls")
    if net is None:
        return None
    crop = frame[y - 48:y + 48, x - 48:x + 48]
    if crop.shape[:2] != (96, 96):
        return None
    net.setInput(cv2.dnn.blobFromImage(crop, 1 / 255.0, (96, 96), swapRB=True))
    o = net.forward().flatten()
    p = np.exp(o - o.max())
    return p / p.sum()


# ---------------------------------------------------------------------------------------------------------------
# Facing from the sprite itself.  An operator facing left is the mirror image of the same operator facing right
# (down / up are other drawings).  Heads of operators whose facing is known (their own arrow, or the user said so)
# are kept by name; a unit with no arrow is compared with them and with their mirror images.
# Leave-one-battle-out over 21 recorded battles (sprite_loo.py, 11-11): 21 of 22 right; with |margin| >= 0.06
# required, 16 decided and all 16 right.  Needed for units that show no arrow at all: 凯尔希·思衡托 floats while her
# skill runs and has no marker under her then (user, 11-11: 「她是特殊干员，浮空时不显示箭头，她小人的图像就是朝右的」).
# ---------------------------------------------------------------------------------------------------------------
_SPRITE_DIR = os.path.expanduser("~/.arkfast/cache/sprites")
SPRITE_MIN = 0.06


def _edges(img):
    import cv2
    g = cv2.GaussianBlur(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (3, 3), 0)
    return cv2.Laplacian(g, cv2.CV_32F, ksize=3)


def sprite_lib(e):
    """{name: {dir: [edge maps of 56x60 head crops]}}; a live daemon starts from the files on disk."""
    lib = getattr(e, "sprite_refs", None)
    if lib is None:
        lib = {}
        src = _SPRITE_DIR if getattr(e, "frozen", None) is None and not os.environ.get("ARKFAST_OFFLINE") \
            else os.environ.get("ARKFAST_SPRITE_DIR")
        if src and os.path.isdir(src):
            import cv2
            import numpy as np
            for f in sorted(os.listdir(src)):
                parts = f[:-4].split("__")
                if f.endswith(".png") and len(parts) >= 2 and parts[1] in DIR4:
                    img = cv2.imdecode(np.fromfile(os.path.join(src, f), dtype=np.uint8), cv2.IMREAD_COLOR)
                    if img is not None and img.shape[:2] == (56, 60):
                        lib.setdefault(parts[0], {}).setdefault(parts[1], []).append(_edges(img))
        e.sprite_refs = lib
    return lib


def sprite_learn(e, frame, x, y, name, d, now):
    """Keep this unit's head as a reference for (name, facing): its facing is known from its own arrow."""
    if not name or d not in DIR4:
        return
    head = frame[y - 100:y - 44, x - 30:x + 30]
    if head.shape[:2] != (56, 60):
        return
    lib = sprite_lib(e)
    have = lib.setdefault(name, {}).setdefault(d, [])
    last = getattr(e, "sprite_last", {})
    if len(have) >= 8 or now - last.get((name, d), -99) < 4:
        return
    last[(name, d)] = now
    e.sprite_last = last
    have.append(_edges(head))
    if getattr(e, "frozen", None) is None and not os.environ.get("ARKFAST_OFFLINE"):
        try:
            import cv2
            os.makedirs(_SPRITE_DIR, exist_ok=True)
            cv2.imencode(".png", head)[1].tofile(os.path.join(_SPRITE_DIR, f"{name}__{d}__{len(have)}.png"))
        except (OSError, cv2.error):
            pass


def sprite_facing(e, frame, x, y, name):
    """(scores {右, 左, 下, 上}) of this unit's sprite against the remembered heads of the same operator, or None when
    nothing is remembered for it.  右 = best of (right references, mirrored left references), 左 likewise."""
    import cv2
    refs = sprite_lib(e).get(name) if name else None
    if not refs:
        return None
    area = frame[max(0, y - 116):y - 30, x - 46:x + 46]
    if area.shape[0] < 60 or area.shape[1] < 64:
        return None
    area = _edges(area)

    def best(ts, flip=False):
        return max((float(cv2.matchTemplate(area, cv2.flip(t, 1) if flip else t, cv2.TM_CCOEFF_NORMED).max()) for t in ts), default=-1.0)

    r, l = refs.get("右", []), refs.get("左", [])
    out = {}
    if r or l:
        out["右"] = max(best(r), best(l, True))
        out["左"] = max(best(l), best(r, True))
    for d in ("下", "上"):
        if refs.get(d):
            out[d] = best(refs[d])
    return out or None


def _chev_point(blob):
    """Which way an arrowhead blob points, from its own shape: the two arms end far apart on the open side and meet
    at the tip.  blob = bool array of one connected component.  -> 右 | 左 | 下 | 上 | None (cannot tell).
    Used to throw out a neighbour's arrow: the `<` of the unit on my right lies on MY right side, where only a `>`
    can be mine (永无安宁 11-11: 凯尔希 6,7 read 右 off 乌啾's left arrow)."""
    import numpy as np
    ys, xs = np.nonzero(blob)
    if ys.size < 20:
        return None
    h, w = blob.shape
    if h >= w:                                           # upright: > or <
        k = max(2, w // 3)
        a, b = ys[xs < k], ys[xs >= w - k]
        if a.size < 3 or b.size < 3:
            return None
        sa, sb = int(a.max() - a.min()), int(b.max() - b.min())
        return "右" if sa >= sb + 4 and sa >= 1.5 * max(sb, 1) else ("左" if sb >= sa + 4 and sb >= 1.5 * max(sa, 1) else None)
    k = max(2, h // 3)                                   # flat: v or ^
    a, b = xs[ys < k], xs[ys >= h - k]
    if a.size < 3 or b.size < 3:
        return None
    sa, sb = int(a.max() - a.min()), int(b.max() - b.min())
    return "下" if sa >= sb + 4 and sa >= 1.5 * max(sb, 1) else ("上" if sb >= sa + 4 and sb >= 1.5 * max(sa, 1) else None)


# soft pass of chevron(): masks tried in order, and how much bright yellow next to the blob drops it
SOFT_MASKS = (((12, 105, 140), (24, 255, 255)), ((10, 140, 80), (24, 255, 255)))
SOFT_YELLOW = 0.15


def chevron(frame, x, y, limit=50, soft=False):
    """The orange chevron on the white ring at a deployed operator's feet points the way it faces (> < V ^).
    limit: half the distance to the next unit on the same row (its arrow sits between the two tiles).
    -> (dir, area px) or (None, 0).  Orange H 15-22 S>=190 V>=190 as one blob at the ring's side: right/left
    blobs are upright (12-50 px beside the centre), down/up blobs are flat (8-36 px below / 10-38 above).
    Look-alikes dropped: SP bars (<= 7 px tall), the yellow skill-ready diamond (H 23-27, square), orange hair
    (H <= 14).  An 'up' chevron is mostly hidden behind the operator."""
    import cv2
    import numpy as np
    x0, y0 = max(0, x - 62), max(0, y - 52)
    crop = frame[y0:y + 46, x0:x + 62]
    if crop.size == 0:
        return None, 0
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    # second, looser pass for arrows dimmed by a shield bubble / effects (哀悼铁腕 4,9: S163 V186): with the user's
    # "no arrow = up" rule a missed arrow turns into a wrong 上, so a dim one is worth finding
    for lo, min_a in (((15, 190, 190), 50), ((15, 140, 165), 80)):
        m = cv2.inRange(hsv, lo, (22, 255, 255))
        n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        best = (None, 0)
        for i in range(1, n):
            bx, by, bw, bh, a = (int(v) for v in st[i])
            if a < min_a or bh <= 7:
                continue
            cx, cy = bx + bw / 2 + x0 - x, by + bh / 2 + y0 - y
            if 12 <= abs(cx) <= 50 and abs(cy) <= 18 and bh >= bw:
                d = "右" if cx > 0 else "左"
            elif 14 <= abs(cx) <= 56 and abs(cy) <= 18 and bh < bw <= 2.6 * bh and bh >= 14 and bw >= 22:
                # `><`: my arrow and my neighbour's, tip to tip, in one blob (远北猎场 11-11 凯尔希 4,6 → / 维什戴尔 4,7 ←;
                # 永无安宁 凯尔希 6,7 → / 乌啾 6,8 ←).  The half next to me is mine when it opens towards me.
                half = (lab[by:by + bh, bx:bx + bw] == i)
                half = half[:, :bw // 2] if cx > 0 else half[:, bw - bw // 2:]
                cols = np.nonzero(half.any(axis=0))[0]
                if cols.size < 5 or int(half.sum()) < 0.6 * min_a:
                    continue
                half = half[:, cols.min():cols.max() + 1]
                rows = np.nonzero(half.any(axis=1))[0]
                half = half[rows.min():rows.max() + 1]
                if half.shape[0] < half.shape[1] or _chev_point(half) != ("右" if cx > 0 else "左"):
                    continue
                d, a = ("右" if cx > 0 else "左"), int(half.sum()) + 30   # (half an area: still a clear arrow)
            elif abs(cx) <= 16 and 8 <= cy <= 36 and bw >= 1.4 * bh:
                d = "下"
            elif abs(cx) <= 16 and -38 <= cy <= -10 and bw >= 1.4 * bh and min_a == 50:
                d = "上"                                 # (not from the loose pass: up arrows hide, dim ^ = noise)
            else:
                continue
            pt = _chev_point(lab[by:by + bh, bx:bx + bw] == i)
            if pt and pt != d and {pt, d} in ({"左", "右"}, {"上", "下"}):
                continue                                 # it points the other way: the neighbour's arrow, not mine
            if a > best[1]:
                best = (d, a)
        if best[0]:
            return best
    # third look, sideways arrows only: half covered or tinted by the operator's own skill effects (维什戴尔 S3's red
    # streaks pull the hue down to 11-14 and cut the blob: 狂热敬虔 220543 read 3,7 and 2,8 as 上).  Fire / explosion
    # effects are orange too but shade into bright yellow next to the blob; an arrow has none.
    # chev_eval.py over 1332 unit reads: +9 arrows, all agreeing with the unit's settled facing, no new false one.
    best = (None, 0)
    for lo, hi, min_a in (((15, 140, 165), (22, 255, 255), 68), ((11, 140, 165), (24, 255, 255), 85)):
        m = cv2.inRange(hsv, lo, hi)
        n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        for i in range(1, n):
            bx, by, bw, bh, a = (int(v) for v in st[i])
            if a < min_a or a > 500 or bh < 12 or bw < 8 or bh < 0.9 * bw or bw > 30 or bh > 34 or a <= best[1]:
                continue
            cx, cy = bx + bw / 2 + x0 - x, by + bh / 2 + y0 - y
            if not (20 <= abs(cx) <= min(48, limit) and abs(cy) <= 15):
                continue
            pt = _chev_point(lab[by:by + bh, bx:bx + bw] == i)
            if pt in ("左", "右") and pt != ("右" if cx > 0 else "左"):
                continue
            ex = hsv[max(0, by - 5):by + bh + 5, max(0, bx - 5):bx + bw + 5]
            yellow = int(((ex[:, :, 0] >= 23) & (ex[:, :, 0] <= 34) & (ex[:, :, 1] >= 110) & (ex[:, :, 2] >= 200)).sum())
            if yellow > 0.15 * a:
                continue
            best = ("右" if cx > 0 else "左", a)
        if best[0]:
            return best
    if soft:
        # a recording: the arrow's orange is washed out and the arrow smaller; on frames the game has darkened (the
        # slow motion while a card is carried) it keeps its saturation but drops to V 90-108.  Only a blob shaped
        # like an arrowhead pointing away from the unit on that side counts.
        for lo_, hi_ in SOFT_MASKS:
            m = cv2.inRange(hsv, lo_, hi_)
            n, lab, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
            for i in range(1, n):
                bx, by, bw, bh, a = (int(v) for v in st[i])
                if a < 36 or a > 500 or a <= best[1]:
                    continue
                cx, cy = bx + bw / 2 + x0 - x, by + bh / 2 + y0 - y
                if 16 <= abs(cx) <= min(50, limit) and abs(cy) <= 17 and bh >= 10 and 6 <= bw <= 30 and bh >= 0.9 * bw and bh <= 34:
                    d = "右" if cx > 0 else "左"
                elif abs(cx) <= 16 and 8 <= cy <= 36 and bw >= 1.4 * bh and bh >= 6 and bw >= 14:
                    d = "下"
                else:
                    continue
                if _chev_point(lab[by:by + bh, bx:bx + bw] == i) != d:
                    continue
                ex = hsv[max(0, by - 5):by + bh + 5, max(0, bx - 5):bx + bw + 5]
                yellow = int(((ex[:, :, 0] >= 25) & (ex[:, :, 0] <= 34) & (ex[:, :, 1] >= 110) & (ex[:, :, 2] >= 200)).sum())
                if yellow > SOFT_YELLOW * a:
                    continue
                best = (d, a)
            if best[0]:
                return best
    return None, 0


def _track_attr(e):
    # offline `load` frames get their own tracker: arkd is shared with a live session (ARK_REQUESTS #15)
    return "field_track" if getattr(e, "frozen", None) is None else "field_track_offline"


def _now(e):
    """Wall time of the frame being read: an offline `load` of a recording carries its own time (arkd sets
    e.frozen_t from the file name), so replays age the tracking exactly like the live battle did."""
    import time
    if getattr(e, "frozen", None) is not None and getattr(e, "frozen_t", None) is not None:
        return e.frozen_t
    return time.time()


def track(e):
    """This battle's field tracking: tiles -> name, facing votes, summons, cards owed a tile."""
    return getattr(e, _track_attr(e), None)


def _stage_seq(e):
    return getattr(e, ("last_stage" if getattr(e, "frozen", None) is None else "frozen_stage") + "_seq", 0)


def _sprite_vote(v, sc):
    """One read of sprite_facing: the best direction and by how much it beats the next one."""
    if not sc or len(sc) < 2:
        return
    order = sorted(sc, key=sc.get, reverse=True)
    sp = v.setdefault("sp", {"n": 0, "win": [0] * 4, "margin": [0.0] * 4})
    sp["n"] += 1
    i = DIR4.index(order[0])
    sp["win"][i] += 1
    sp["margin"][i] += sc[order[0]] - sc[order[1]]


def _face_vote(tr, t, d=None, area=0, p=None):
    v = tr["face"].setdefault(t, {"v": [0.0] * 4, "chev": [0] * 4, "mv": [0.0] * 4, "m": 0, "n": 0, "fixed": None})
    v.setdefault("mv", [0.0] * 4)
    v.setdefault("m", 0)
    if d:
        v["v"][DIR4.index(d)] += 2.0 * min(1.0, area / 120.0)   # a seen chevron outweighs one model read
        v["chev"][DIR4.index(d)] += 1
        v.setdefault("chev_at", []).append((v["n"], DIR4.index(d)))   # (which read of this unit it was: see facing_of)
    if p is not None:
        for i in range(4):
            v["v"][i] += float(p[i])
            v["mv"][i] += float(p[i])
        v["m"] += 1
    v["n"] += 1
    return v


def side_tile_at(m, x, y, reach=90.0):
    """The deployable tile whose centre in the side view (the camera while a card is carried) is nearest to a
    screen point, within `reach` px -> (row, col) or None."""
    if m is None:
        return None
    H = m["h"]
    best = None
    for (r, c), (tx, ty) in _tiles(m, True).items():
        if m["grid"][H - 1 - r][c] not in "近高":
            continue
        d = math.hypot(tx - x, ty - y)
        if d <= reach and (best is None or d < best[0]):
            best = (d, r, c)
    return (best[1], best[2]) if best else None


def drag_faces(tr, now):
    """Give the user's direction swipes (tr["drag_face"], from arktouch) to the units they placed.
    A swipe goes to the unit on the tile the card was dropped on; when that tile holds nothing (the side-view
    point can be a tile off), to the unit that showed up next to it around that moment, or to the only unit that
    showed up then.  Unmatched swipes wait 40 s (the unit may be found a few reads late)."""
    known = tr.get("tiles") or {}
    born = tr.get("born") or {}
    for d in tr.get("drag_face") or []:
        if d["used"] is not None or d["dir"] is None:
            continue
        if now - d["t"] > 40:
            d["used"] = "过期"
            continue
        faces, summ = tr.get("face") or {}, tr.get("summon") or {}
        fresh = [t for t in known if -3.0 <= born.get(t, -1e9) - d["t_drop"] <= 20.0
                 and not ((faces.get(t) or {}).get("drag") or {}).get("t", -1) >= d["t_drop"]]
        est = tuple(d["tile"]) if d["tile"] is not None else None
        dist = lambda c: abs(c[0] - est[0]) + abs(c[1] - est[1]) if est else 0
        cand = [c for c in fresh if dist(c) <= 1]
        if not cand:
            continue
        k = DIR4.index(d["dir"])

        def rank(c):
            ch = (faces.get(c) or {}).get("chev") or [0] * 4
            agrees = ch[k] >= 1 and ch[k] == max(ch)       # its own arrow points the way of the swipe
            return (c in summ, not agrees, dist(c))        # an operator before a summon, an agreeing arrow first

        cand.sort(key=rank)
        guess = False
        if len(cand) > 1 and rank(cand[0])[:2] == rank(cand[1])[:2]:
            # only the distance to the dropped tile tells them apart, and that point can be a tile off: wait for an
            # arrow or for the summon tag; after 6 s take the one on the dropped tile itself, as a guess
            if now - d["t"] < 6.0 or rank(cand[0])[2] == rank(cand[1])[2]:
                continue
            guess = True
        t = cand[0]
        v = tr.setdefault("face", {}).setdefault(t, {"v": [0.0] * 4, "chev": [0] * 4, "mv": [0.0] * 4, "m": 0, "n": 0, "fixed": None})
        v["drag"] = {"dir": d["dir"], "dx": d["dx"], "dy": d["dy"], "t": d["t"], "guess": guess}
        d["used"] = list(t)
        (tr.get("ask") or {}).pop(t, None)                # no need to ask the user about this one any more


ASK_DIR = os.path.expanduser("~/.arkfast/facing_ask")


def _guess_now(tr, t):
    f = facing_of((tr.get("face") or {}).get(t))
    return (f"{f[0]}?({f[1]})" if f else "看不出")


def facing_ask(e, tr, frame, xy, now):
    """An operator whose facing is still unsure (no swipe on record, no clear arrow / sprite): keep one picture of
    it — the tile and about a tile and a half around — so the user can be asked (user 11-13: 「不确定的把图发给我问
    我」).  tr["ask"][tile] = {"path", "t", "guess"}; taken once per unit, 1.5 s after it showed up at the earliest.
    Live frames go to ~/.arkfast/facing_ask; offline frames only when ARKFAST_ASK_DIR is set (tests)."""
    out_dir = os.environ.get("ARKFAST_ASK_DIR") or (ASK_DIR if getattr(e, "frozen", None) is None else None)
    if not out_dir:
        return
    import cv2
    import time
    ask = tr.setdefault("ask", {})
    known = tr.get("tiles") or {}
    for t in list(ask):
        if t not in known:
            ask.pop(t)
    for t, name in known.items():
        if t in tr.get("summon", {}) or t in ask or t not in xy or t in (tr.get("moved") or {}):
            continue
        if now - (tr.get("born") or {}).get(t, now) < 1.5:
            continue
        v = (tr.get("face") or {}).get(t)
        f = facing_of(v)
        if f is not None and f[2]:
            continue                                     # sure (a swipe, a clear arrow, ark's own deploy)
        if v is None or v.get("n", 0) + v.get("m", 0) < 2:
            continue                                     # not looked at enough yet to call it unsure
        x, y = xy[t]
        x0, x1, y0, y1 = max(0, x - 170), min(frame.shape[1], x + 170), max(0, y - 210), min(frame.shape[0], y + 120)
        crop = frame[y0:y1, x0:x1].copy()
        px, py = x - x0, y - y0                          # yellow corners around the unit's tile: which one is meant
        for sx in (-1, 1):
            for sy, yy in ((-1, py - 95), (1, py + 45)):
                cx_ = px + sx * 62
                cv2.line(crop, (cx_, yy), (cx_ - sx * 18, yy), (0, 255, 255), 2)
                cv2.line(crop, (cx_, yy), (cx_, yy - sy * 18), (0, 255, 255), 2)
        os.makedirs(out_dir, exist_ok=True)
        cur = getattr(e, "last_stage" if getattr(e, "frozen", None) is None else "frozen_stage", None)
        stage = re.sub(r'[\\/:*?"<>|]', "_", str((cur[0] if cur else None) or tr.get("stage") or "stage"))
        stamp = (time.strftime("%H%M%S", time.localtime(now)) if now > 1e6
                 else f"{int(now // 3600):02d}{int(now % 3600 // 60):02d}{int(now % 60):02d}")
        path = os.path.join(out_dir, f"{stage}_{t[0]}_{t[1]}_{stamp}.jpg").replace("\\", "/")
        if cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tofile(path) is None:
            ask[t] = {"path": path, "t": now, "guess": (f[0] + "?" if f else "看不出"), "why": f[1] if f else ""}
    try:                                                 # keep the folder small
        fs = sorted(os.listdir(out_dir))
        for old in fs[:-300]:
            os.remove(os.path.join(out_dir, old))
    except OSError:
        pass


def facing_of(v):
    """(dir, source, sure) from a tile's accumulated reads, or None.
    User rule (11-10, confirmed twice): an operator with no arrow under it faces UP — the up arrow is behind its
    body.  So: arrows seen -> the arrows (+ MAA's model as a tie-break); never an arrow -> 上 ("没看到箭头"), flagged
    unsure when MAA's model is sure of another side (an arrow the detector may have missed: a bubble, effects)."""
    if not v:
        return None
    if v.get("fixed"):
        return v["fixed"], "部署时指定", True
    if v.get("drag"):
        # the direction the user swiped when placing it (touch device): what the game was told, not what is seen
        # (unsure only when which of two neighbouring units the swipe belongs to had to be guessed)
        return v["drag"]["dir"], "用户拖动" + (":这次拖动是不是这一格的不太确定" if v["drag"].get("guess") else ""), not v["drag"].get("guess")
    arrows = sum(v["chev"])
    # one or two "arrows" in dozens of reads are effects / a neighbour's arrow, not this unit's (铁腕迷思 11-11 机械师
    # 1,5 in his bubble: 右 1, 左 1 in 66 reads): they do not make it an "arrow seen" unit
    if arrows == 0 or (arrows < 3 and arrows < 0.08 * max(v["n"], v.get("r", 0))):
        air = v.get("air", 0)
        if v["n"] == 0 and not air:
            return None
        early = [k for n_, k in v.get("chev_at") or () if n_ <= 5]
        if len(early) >= 2 and len(set(early)) == 1:
            # arrows that agree on the unit's first reads: seen when it was placed; what was read on the tile
            # later (it left, something else stood there, effects) does not undo that
            return DIR4[early[0]], "箭头(刚部署时看到)", True
        mv, m = v.get("mv", [0.0] * 4), max(1, v.get("m", 0))
        j = max(range(4), key=lambda k: mv[k])
        if v.get("rec") and v.get("open", 0) >= 4 and arrows == 0 and not v.get("prev_arrow") and not (air and air >= v["n"]):
            # a recording: nothing stood where an arrow would be, four reads or more — the model's reading of a
            # soft video picture does not outweigh that
            return "上", f"没看到箭头,左右下都没有单位挡着×{v['open']}", True
        if v.get("rec") and v.get("open2", 0) >= 8 and arrows == 0 and not v.get("prev_arrow") and not (air and air >= v["n"]):
            return "上", f"没看到箭头,下方没有单位挡着×{v['open2']}", True
        # the sprite compared with the same operator's remembered heads (left = mirror image of right)
        sp = v.get("sp")
        if sp and sp["n"] >= 4:
            k = max(range(4), key=lambda q: sp["win"][q])
            mean = sp["margin"][k] / max(1, sp["win"][k])
            if sp["win"][k] >= 0.65 * sp["n"] and mean >= SPRITE_MIN and not (DIR4[k] != "上" and mv[3] / m >= 0.6 and v.get("m", 0) >= 3):
                return DIR4[k], "小人图像:和记住的同名干员对比", sp["n"] >= 6 and mean >= 2 * SPRITE_MIN and sp["win"][k] >= 0.8 * sp["n"]
        # the sprite itself: facing up shows the operator's BACK, the other three a front view.  MAA's model reads
        # that well — mean P(上) over the reads: 0.31-0.85 on the 6 labelled units that do face up, <= 0.18 on the
        # 35 that do not (ring_probe.py, 11-11).  So: no arrow seen in 4+ model reads and the model sure it is not a
        # back view -> the arrow is covered (a neighbour's sprite, effects, a bubble), not behind the body.  Which of
        # the three sides is the model's guess (right on 31 of 35) and stays marked unsure.
        if v.get("prev_arrow") and arrows == 0 and not (air and air >= v["n"]):
            # an arrow was read on this very tile a moment ago: the same unit after a gap, or something taken for it
            return v["prev_arrow"][0], f"这一格{v['prev_arrow'][1]}秒前读到过这个方向的箭头,之后没再看到", False
        if air and air >= v["n"]:
            # read (mostly) while hovering and no arrow on its ring either: "no arrow = up" says nothing here — the
            # sprite decides.  Never stated as sure: a gliding sprite is drawn side-on whichever way the unit faces
            # (急不可耐 11-12: 予愿安洁莉娜 faced 上 — the ^ on her ring — and the model said 右 on 18 of 20 frames)
            if not v.get("am"):
                return None
            amv = v["amv"]
            return DIR4[max(range(4), key=lambda k: amv[k])], "浮空没有箭头:模型看小人", False
        if v.get("m", 0) >= 4 and DIR4[j] != "上" and mv[3] / m <= 0.35 and mv[j] / m >= 0.5:
            return DIR4[j], "模型:小人是正面不是背面,箭头被挡住", False
        doubt = DIR4[j] != "上" and mv[j] / m >= 0.85
        # in between (3+ model reads, P(上) under 0.5 but not low enough to call it a front view): still 上 by the
        # rule, but not stated as sure (永无安宁 11-11 凯尔希 6,7: her arrow sat behind 维什戴尔, P(上) 0.33)
        vague = v.get("m", 0) >= 3 and mv[3] / m < 0.5 and not doubt
        if v.get("open", 0) >= 4 and not doubt and arrows == 0:
            # nothing stood where an arrow would be, four reads or more: no arrow is no arrow
            return "上", f"没看到箭头,左右下都没有单位挡着×{v['open']}", True
        return ("上", "没看到箭头" + (f",模型说{DIR4[j]}" if doubt else (",模型不确定是不是背面" if vague else "")),
                v["n"] >= 2 and not doubt and not vague)
    s = sum(v["v"])
    i = max(range(4), key=lambda k: v["v"][k])
    share = v["v"][i] / s
    seen = v["chev"][i] > 0
    sure = share >= 0.6 and (seen or v["n"] >= 2 or share >= 0.8)
    return DIR4[i], ("箭头" if seen else "模型"), sure


def _settled(v):
    if v.get("fixed"):
        return True
    s = sum(v["v"])
    i = max(range(4), key=lambda k: v["v"][k])
    # the same chevron twice, or 8 reads whatever they say (the rest is noise)
    return (v["chev"][i] >= 2 and s > 0 and v["v"][i] >= 0.75 * s) or (v["n"] >= 8 and (sum(v["chev"]) > 0 or v.get("m", 0) >= 6))


def _tile_bars(frame, x, y):
    """The HP / skill bars of a unit standing on the tile whose screen point is (x, y), found by their own pixels —
    for when the detector gives no box (bars half covered by the blue box or another sprite: 灌水贤者 11-12, 冬时 on
    3,7 was never boxed and her deployment went to a phantom tile).  Calibrated on 588 detected units (bars_calib.py):
    the blue HP run starts 43-45 px left of the tile point, 32 (ground) / 37 (high ground) px under it, 3-4 rows
    thick, with the skill strip (green / orange) or its dark track right under it.
    -> {"left", "top", "hp": px, "sp": ("充能"|"技能中", px) | None, "box": (cx, cy, w, h, conf)} or None."""
    import cv2
    import numpy as np
    x, y = int(round(x)), int(round(y))
    x0, y0 = x - 58, y + 22
    crop = frame[y0:y0 + 34, x0:x0 + 112]
    if crop.shape[:2] != (34, 112):
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV).astype(np.int16)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    blue = (H >= 90) & (H <= 110) & (S > 90) & (V > 170)
    green = (H >= 28) & (H <= 46) & (S > 90) & (V > 120)
    org = (H >= 12) & (H <= 25) & (S > 140) & (V > 150)
    dark = (V < 95) & (S < 120)

    def run(row, c0, c1):                                # (start, length) of the run that starts in c0..c1;
        st = next((c for c in range(c0, c1 + 1) if row[c]), None)    # holes up to 5 px do not end it (the bars
        if st is None:                                               #  carry dark tick marks 2-3 px wide)
            return None
        end, c = st, st + 1
        while c < row.size and c - end <= 6:
            if row[c]:
                end = c
            c += 1
        return st, end - st + 1

    lo, hi = 4, 22                                       # left edge at x-54 .. x-36
    best = None
    r = 0
    while r < 24:
        got = run(blue[r], lo, hi)
        if got is None or got[1] < 8:
            r += 1
            continue
        k = r
        while k + 1 < 28 and (lambda g: g is not None and g[1] >= 8 and abs(g[0] - got[0]) <= 2)(run(blue[k + 1], lo, hi)):
            k += 1
        thick = k - r + 1
        if 2 <= thick <= 6:
            left = got[0]
            hp = max(run(blue[j], lo, hi)[1] for j in range(r, k + 1))
            # the rest of the HP row up to the bar's end is the dark track (HP lost) — or the bar is full
            seg = slice(left, min(112, left + 88))
            barlike = float((blue[r:k + 1, seg] | dark[r:k + 1, seg]).mean())
            sp = None
            for j in range(k + 1, min(34, k + 5)):
                for kind, mask in (("充能", green), ("技能中", org)):
                    g = run(mask[j], max(0, left - 3), left + 3)
                    if g is not None and g[1] >= 5 and (sp is None or g[1] > sp[1]):
                        sp = (kind, g[1])
            track = max((float(dark[j, seg].mean()) for j in range(k + 1, min(34, k + 6))), default=0.0)
            if barlike >= 0.6 and (sp is not None or track >= 0.5):
                sc = hp + (sp[1] if sp else 0) + 40 * barlike
                if best is None or sc > best[0]:
                    best = (sc, left, r, hp, sp)
        r = k + 1
    if best is None:
        return None
    _, left, top, hp, sp = best
    cx, cy = x0 + left + 44, y0 + top + 8
    return {"left": x0 + left, "top": y0 + top, "hp": int(hp), "sp": sp, "box": (int(cx), int(cy), 100, 35, 0.26)}


def _bar_boxes(e, frame, m, boxes, tr, bar):
    """Units the detector gave no box for, found by their bars (see _tile_bars).  Normal view only.
      A. a unit we already follow whose tile has no box this read: its bars at that very spot keep it there;
      B. an operator card has left the bar and the detector shows no new tile for it: the one free tile of the
         stage that shows fresh bars (HP + a skill strip; HP alone needs three reads in a row) is where it went.
    -> boxes in the detector's form (conf 0.26)."""
    from collections import Counter
    pos = _tiles(m)
    seen = {box_tile(m, b) for b in boxes}
    out, got_a = [], set()
    air = tr.get("air", {})
    for t in list(tr.get("tiles", {})):
        if t in seen or t in air or t not in pos:
            continue
        g = _tile_bars(frame, *pos[t])
        if g is not None:
            out.append(g["box"])
            got_a.add(t)
    roles = Counter(b[1] for b in (bar or []))
    owed = any(p["role"] != "Drone" for p in tr.get("pending", [])) or (
        tr.get("roles") is not None and any(k > 0 and role != "Drone" for role, k in (tr["roles"] - roles).items()))
    new_det = [t for t in seen if t is not None and t not in tr.get("tiles", {}) and t not in (tr.get("air_alias") or {})]
    cand_prev, cand = tr.get("bar_cand") or {}, {}
    if owed and not new_det:
        H = m["h"]
        near = [(b[0], b[1]) for b in boxes]
        hits = []
        for t, (x, y) in pos.items():
            if m["grid"][H - 1 - t[0]][t[1]] not in "近高" or t in seen or t in tr.get("tiles", {}) or t in tr.get("summon", {}):
                continue
            if any(abs(bx - x) < 60 and abs(by - (y + 40)) < 34 for bx, by in near):
                continue                                 # a detected unit's own bars reach into this tile's spot
            g = _tile_bars(frame, x, y)
            if g is not None and (g["sp"] is not None or g["hp"] >= 75):
                hits.append((t, g))
        for t, g in hits:
            cand[t] = cand_prev.get(t, 0) + 1
            need = 1 if (g["sp"] is not None and len(hits) == 1) else (2 if g["sp"] is not None else 3)
            if cand[t] >= need:
                out.append(g["box"])
    tr["bar_cand"] = cand
    tr["bar_found"] = {"kept": sorted(got_a), "new": sorted(t for t in cand if any(box_tile(m, b) == t for b in out))}
    return out


def _hover_bars(frame, ox, oy, w):
    """The HP + skill bars of a unit hovering over the tile whose usual box centre is (ox, oy): an orange skill bar
    (5-6 rows, starting 44 px left of the box centre) right under a blue HP run that starts at the same x.
    -> a box (cx, cy, w, h, 0.25) like the detector's, or None.  Only the orange (skill running) bar is looked for."""
    import cv2
    import numpy as np
    x0, x1 = int(ox - 82), int(ox + 70)
    y0, y1 = int(oy - 76), int(oy - 14)
    if x0 < 0 or y0 < 0 or x1 > frame.shape[1] or y1 > frame.shape[0]:
        return None
    hsv = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2HSV).astype(np.int16)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    org = (H >= 12) & (H <= 25) & (S > 140) & (V > 150)
    blue = (H >= 90) & (H <= 110) & (S > 90) & (V > 170)

    def run(row, lo, hi):                                # (start, length) of the first run >= 10 px starting in lo..hi
        xs = np.nonzero(row)[0]
        if xs.size < 10:
            return None
        st = None
        for a, b in zip(xs, list(xs[1:]) + [-9]):
            st = a if st is None else st
            if b != a + 1 and b != a + 2:                # a 1 px hole (the ring's arrow / effects) does not end it
                if lo <= st <= hi and a - st + 1 >= 10:
                    return int(st), int(a - st + 1)
                st = None
        return None

    lo, hi = 0, 60                                       # bar left edge = box centre - 44, hover dx -25..+15
    rows = [(yy, run(org[yy], lo, hi)) for yy in range(org.shape[0])]
    best = None
    yy = 0
    while yy < len(rows):
        if rows[yy][1] is None:
            yy += 1
            continue
        k = yy
        while k + 1 < len(rows) and rows[k + 1][1] is not None and abs(rows[k + 1][1][0] - rows[yy][1][0]) <= 3:
            k += 1
        if 3 <= k - yy + 1 <= 8:
            left = rows[yy][1][0]
            length = max(r[1][1] for r in rows[yy:k + 1])
            hp = any(blue[j, max(0, left - 4):left + 12].sum() >= 4 for j in range(max(0, yy - 9), yy))
            if hp and (best is None or length > best[2]):
                best = (left, (yy + k) / 2.0, length)
        yy = k + 1
    if best is None:
        return None
    left, ymid, _ = best
    return (int(x0 + left + 44), int(round(y0 + ymid)), int(w or 100), 35, 0.25)


def _airborne(frame, m, boxes, tiles, tr, now):
    """Operators lifted off their tile by their own skill (予愿安洁莉娜 S2 重力自定义: she hovers ~37 px above her
    tile for the whole skill, so her bars sit on no tile and she "left" the field — recordings 11-12 急不可耐 1,2 and
    陌生旅伴 1,6: the box 35-37 px higher and -21..+11 px sideways, 30 frames; the bar under it orange = skill on).
    -> {home tile: box}.  Only for a tracked operator whose tile reads empty; taken the first time on an orange bar
    (or a skill that was ready / on a moment ago), then followed while it stays there."""
    pos = _tiles(m)
    stray, alias = [], {}
    for b in boxes:
        if float(b[4]) < 0.35:
            continue
        t2 = box_tile(m, b)
        if t2 is None:
            if float(b[4]) >= 0.4:
                stray.append(b)
        elif t2 not in tr["tiles"] and t2 not in tr["summon"] and t2 not in tr["gone"]:
            if math.hypot(b[0] - pos[t2][0], b[1] - 0.43 * max(b[2], 60) - pos[t2][1]) >= 14:
                stray.append(b)
                alias[id(b)] = t2
    sk = tr.get("skill", {})
    tr["air_alias"] = {}
    cands = [t for t in tr["tiles"] if t not in tiles and t not in tr["summon"]]
    cands += [t for t, g in tr["gone"].items() if t not in tiles and t not in cands and not g["summon"] and not g.get("back")]
    out = {}
    for t in cands:
        # measured from the tile, not from the last box: the last box on the tile can be one caught half-way up
        # (陌生旅伴 0030: 28 px high already, still read as on its tile)
        old = tr.get("box", {}).get(t)
        ow = old[2] if old is not None else None
        ox, oy = pos[t][0], pos[t][1] + 0.42 * min(ow or 100, 104)
        best = None
        for b in stray:
            if any(b is o for o in out.values()):
                continue
            if ow is not None and abs(b[2] - ow) > 0.32 * ow:
                continue
            dx, dy = b[0] - ox, b[1] - oy
            if abs(dx) > 42 or not -66 <= dy <= -20:
                continue
            if best is None or abs(dx) < best[0]:
                best = (abs(dx), b)
        last = (sk.get(t) or (tr["gone"].get(t) or {}).get("skill") or {}).get("state")
        if best is None:
            # no box from the detector: its bars themselves, for a unit that was in the air a moment ago or had its
            # skill ready / on when its tile went empty
            if now - tr.get("air", {}).get(t, -99) < 4 or last in ("就绪", "技能中"):
                try:
                    hb = _hover_bars(frame, ox, oy, ow)
                except Exception:
                    hb = None
                if hb is not None:
                    out[t] = hb
            continue
        b = best[1]
        try:
            sp = sp_state(frame, b)
        except Exception:
            sp = None
        if (sp is not None and sp[0] == "技能中") or now - tr.get("air", {}).get(t, -99) < 4 or last in ("就绪", "技能中"):
            out[t] = b
            if id(b) in alias:
                tr["air_alias"][alias[id(b)]] = t        # that tile's "unit" is this one in the air
    return out


def _without_bars(frame, b):
    """A copy of the frame with the orange skill bar of the unit in box b painted out, except where the ring arrow
    runs through it.  A hovering unit's bars hang right over the ring of its own tile and the orange bar joins the
    orange arrow into one shapeless blob (陌生旅伴 11-12: `<` read on 1 of 12 hovering frames)."""
    import cv2
    import numpy as np
    cx, cy, w, h = (int(round(float(v))) for v in b[:4])
    x0, x1 = max(0, cx - w // 2 - 6), min(frame.shape[1], cx + w // 2 + 6)
    y0, y1 = max(0, cy - h // 2 - 4), min(frame.shape[0], cy + h // 2 + 6)
    if x1 - x0 < 50 or y1 - y0 < 8:
        return frame
    hsv = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    org = cv2.inRange(hsv, (11, 140, 150), (26, 255, 255)) > 0
    long_run = cv2.morphologyEx(org.astype(np.uint8), cv2.MORPH_OPEN, np.ones((1, 40), np.uint8)) > 0
    rows = np.nonzero(long_run.any(axis=1))[0]
    if rows.size == 0:
        return frame
    r0, r1 = int(rows.min()), int(rows.max())
    if r1 - r0 > 9:                                      # not a thin bar
        return frame
    above = org[max(0, r0 - 3):r0].any(axis=0) if r0 > 0 else np.zeros(org.shape[1], bool)
    below = org[r1 + 1:r1 + 4].any(axis=0)
    keep = above | below                                 # columns where the arrow goes on above / below the bar
    out = frame.copy()
    sub = out[y0 + r0:y0 + r1 + 1, x0:x1]
    kill = org[r0:r1 + 1] & ~keep[None, :]
    sub[kill] = 0
    return out


AIR_TAG = "·浮空"                                        # sprite references of a hovering pose: "<name>·浮空"


def _air_face(e, frame, tr, t, b, nm, now, arrow=False):
    """Facing of a unit hovering over its tile.  No arrow is drawn under a unit in the air (user 11-12: 「对于浮空单位，
    它脚下是没有箭头的，但你还需要识别它的朝向」), so "no arrow = up" must not be applied to these reads:
      - the facing read from its own arrow while it stood on the ground (or given at deployment) stays — a unit does
        not turn in the air — and its hovering sprite is remembered as a reference for that facing;
      - never seen with an arrow (it took off at once, or was first seen in the air): its sprite against the
        remembered hovering sprites of the same operator, and MAA's direction model on the sprite."""
    ax, ay = int(round(b[0])), int(round(b[1] - 0.43 * min(b[2], 104)))   # the point "under" the floating sprite
    v = tr["face"].get(t)
    d = None
    if v is not None and v.get("fixed"):
        d = v["fixed"]
    elif v is not None:
        arrows = sum(v["chev"])
        i = max(range(4), key=lambda k: v["chev"][k])
        if v["chev"][i] >= 3 and v["chev"][i] >= 0.8 * arrows:
            d = DIR4[i]
    if d or arrow:                                       # known (or being read right now) from an arrow
        if d and nm:
            try:
                sprite_learn(e, frame, ax, ay, nm + AIR_TAG, d, now)
            except Exception:
                pass
        return
    v = tr["face"].setdefault(t, {"v": [0.0] * 4, "chev": [0] * 4, "mv": [0.0] * 4, "m": 0, "n": 0, "fixed": None})
    v["air"] = v.get("air", 0) + 1                       # (not counted in "n":永无安宁 11-11 予愿安洁莉娜 4,7 — four
    if v.get("am", 0) < 6:                               #  hovering reads pushed her one ground arrow under the 8 % line)
        try:
            p = facing_cls(frame, ax, ay)
        except Exception:
            p = None
        if p is not None:
            amv = v.setdefault("amv", [0.0] * 4)
            for i in range(4):
                amv[i] += float(p[i])
            v["am"] = v.get("am", 0) + 1
    if nm and (v.get("sp") or {}).get("n", 0) < 12:
        try:
            lib = sprite_lib(e)
            _sprite_vote(v, sprite_facing(e, frame, ax, ay, nm + AIR_TAG if lib.get(nm + AIR_TAG) else nm))
        except Exception:
            pass


DUEL_STAGES = ("搏杀", "共斗")
MOVERS = ("予愿安洁莉娜",)      # operators whose skill moves them to another tile (the bars go with them)


def duel_prep(e, frame):
    """A duel stage's prep phase (预备环节 / 选择干员部署到敌人前 (0/1)) on screen now?  Every squad card is on show
    there at cost 0, one is picked, and when the fight starts the others just go away.  Remembers when it was last
    seen (e.duel_prep_t) so the field tracking can ignore those cards."""
    cur = getattr(e, "last_stage" if getattr(e, "frozen", None) is None else "frozen_stage", None)
    if cur is None or cur[0] not in DUEL_STAGES or not hasattr(e, "ocr_line"):
        return False
    try:
        t = (e.ocr_line(frame, (500, 40, 290, 36)) or "") + (e.ocr_line(frame, (560, 18, 160, 26)) or "")
    except Exception:
        return False
    seen = any(k in t for k in ("敌人前", "部署到", "选择干员", "预备"))
    if seen:
        setattr(e, "duel_prep_t" + ("" if getattr(e, "frozen", None) is None else "_off"), _now(e))
    return seen


def is_duel(e):
    cur = getattr(e, "last_stage" if getattr(e, "frozen", None) is None else "frozen_stage", None)
    return cur is not None and cur[0] in DUEL_STAGES


def duel_timer(e, frame):
    """The countdown at the top of a duel fight (a clock icon and 02:42 where other stages have the kill counter).
    -> ("2:42", 162) or None (not a duel stage / the prep phase / not readable)."""
    if not is_duel(e) or not hasattr(e, "ocr_line"):
        return None
    try:
        raw = e.ocr_line(frame, (606, 22, 120, 38)) or ""
    except Exception:
        return None
    mm = re.search(r"(?<!\d)(\d{1,2})\s*[:：;.·]\s*(\d{2})(?!\d)", raw.replace("O", "0").replace("o", "0"))
    if not mm or int(mm.group(2)) > 59 or int(mm.group(1)) > 9:
        return None
    return f"{int(mm.group(1))}:{mm.group(2)}", int(mm.group(1)) * 60 + int(mm.group(2))


def _duel_store(e):
    key = "duel_info" + ("" if getattr(e, "frozen", None) is None else "_off")
    d = getattr(e, key, None)
    if d is None or d.get("seq") != _stage_seq(e):
        d = {"seq": _stage_seq(e), "prep": [], "chosen": None, "removed": None}
        setattr(e, key, d)
    return d


def _duel_bar(e, bar, prep, now):
    """Who was picked in a duel's prep phase.  During the prep every squad card is in the bar (those already put in
    front of the enemy leave it); when the fight starts the bar holds only the picked operators (plus summon
    cards) and the other cards are gone — taken by the stage, never deployed."""
    d = _duel_store(e)
    ops = [(n, r) for n, r, *_ in bar if r != "Drone"]
    if prep:
        if len(ops) >= len(d["prep"]):
            d["prep"] = ops
        d["chosen"] = d["removed"] = None
    elif d["prep"] and d["chosen"] is None and ops and len(ops) < len(d["prep"]) and _duel_recent(e, now, 30.0):
        d["chosen"] = [n or f"?({ROLE_CN.get(r, r)})" for n, r in ops]
        left = list(ops)
        rem = []
        for n, r in d["prep"]:                           # the prep cards that are not among the picked ones
            hit = next((x for x in left if (n and x[0] == n) or (not n and not x[0] and x[1] == r)), None)
            if hit is not None:
                left.remove(hit)
            else:
                rem.append(n or f"?({ROLE_CN.get(r, r)})")
        d["removed"] = rem
    return d


def duel_line(e):
    """The `see` line about a duel's squad limit (None outside duel stages / before the fight starts)."""
    if not is_duel(e):
        return None
    d = _duel_store(e)
    if not d.get("chosen"):
        return None
    return (f"对决关: 这一场只能用预备环节选的{len(d['chosen'])}名干员({' '.join(d['chosen'])})"
            + (f" | 其余{len(d['removed'])}张卡({' '.join(d['removed'])})是关卡收走的, 不是部署, 也没有上过场" if d["removed"] else ""))


def _duel_recent(e, now, within=6.0):
    t = getattr(e, "duel_prep_t" + ("" if getattr(e, "frozen", None) is None else "_off"), None)
    return t is not None and 0 <= now - t < within


def _cam_shift(boxes, tr0, m):
    """(dx, dy) when the whole picture stands shifted against the last read: the units already followed (their last
    boxes in tr0["box"]) are — three or more, and 70 % of them — each found at one common offset of 25-120 px, and
    fewer than half of them are still where they were.  None otherwise."""
    if tr0 is None or tr0.get("stage") != m["level"] or not boxes:
        return None
    old = [b for t, b in (tr0.get("box") or {}).items() if t in (tr0.get("tiles") or {})]
    if len(old) < 3:
        return None
    near = lambda x, y, r: any(abs(b[0] - x) <= r and abs(b[1] - y) <= r for b in boxes)
    if sum(1 for o in old if near(o[0], o[1], 14)) * 2 >= len(old):
        return None                                      # most of them stand where they stood
    best = None
    for o in old:
        for b in boxes:
            dx, dy = b[0] - o[0], b[1] - o[1]
            d = (dx * dx + dy * dy) ** 0.5
            if not 25 <= d <= 120:
                continue
            n = sum(1 for q in old if near(q[0] + dx, q[1] + dy, 16))
            if best is None or n > best[0]:
                best = (n, dx, dy)
    if best is None or best[0] < 3 or best[0] < 0.7 * len(old):
        return None
    return int(round(best[1])), int(round(best[2]))


def _gate_view(frame, m):
    """"top" / "side" / None: under which projection the cyan wireframe boxes of the stage's blue gates (蓝) are
    where they should be.  The gates do not move, so this does not depend on how many units stand on the field:
    one unit alone often fits a tile in both projections (BV1jnWz6vEpu “灭身” 5030: 1,2 from above = 1,1 tilted,
    and a lifted card made it "tilted" -> a deploy on the wrong tile).
    The centre of a gate's cyan pixels sits 24 px above the tile's projection (500 gates seen from above: dx +5,
    dy -24; 36 tilted: -6, -23), and 60-90 px from where the other projection puts it.  Each gate votes for the
    projection it is clearly nearer to; opposing votes = no answer."""
    import cv2
    import numpy as np
    try:
        H = m["h"]
        gates = [(r, c) for r in range(H) for c in range(m["w"]) if m["grid"][H - 1 - r][c] == "蓝"]
        if not gates:
            return None
        hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
        mk = cv2.inRange(hsv, (92, 110, 150), (108, 255, 255))
        votes = [0, 0]
        for r, c in gates:
            xt, yt = tile_xy(m, r, c, False)
            xs, ys = tile_xy(m, r, c, True)
            x0, x1 = max(0, min(xt, xs) - 70), min(W_SCREEN, max(xt, xs) + 70)
            y0, y1 = max(0, min(yt, ys) - 110), min(H_SCREEN, max(yt, ys) + 40)
            if x1 - x0 < 60 or y1 - y0 < 60 or y0 > 560:
                continue
            yy, xx = np.nonzero(mk[y0:y1, x0:x1])
            if len(xx) < 300:
                continue
            cx, cy = float(xx.mean()) + x0, float(yy.mean()) + y0
            dt = math.hypot(cx - xt, cy - (yt - 24))
            ds = math.hypot(cx - xs, cy - (ys - 24))
            if dt <= 45 and dt + 15 < ds:
                votes[0] += 1
            elif ds <= 45 and ds + 15 < dt:
                votes[1] += 1
        if votes[0] and not votes[1]:
            return "top"
        if votes[1] and not votes[0]:
            return "side"
    except Exception:
        pass
    return None


WIDE_K = 0.9          # a 2:1 (or 1.95:1) screen recorded into a 16:9 frame: x squeezed about the centre


def _unsqueeze(e, frame, m):
    """A recording of a wider-than-16:9 screen resized to 16:9: the battlefield is the usual projection squeezed
    in x about the screen centre (BV1jnWz6vEpu, 2:1: units stand ~30 px inside their tiles near the left / right
    edge, so half the frames read "boxes off the deployable tiles" or the side view).  Loaded frames only.
    Over the last 40 frames with boxes, the squeezed geometry must explain clearly more boxes than the plain one;
    then the frame is stretched back (the 16:9 middle of the wide screen) and everything is read from that."""
    e.field_wide = None
    if getattr(e, "frozen", None) is None or frame is None or frame.shape[:2] != (H_SCREEN, W_SCREEN):
        return frame
    import collections
    import cv2
    # one recording = one folder of frames: its shape does not change between stages, and a stage whose units all
    # stand near the middle (熄日) cannot show the squeeze by itself -> once seen, it holds for the folder
    src = getattr(e, "frozen_dir", None)
    win = getattr(e, "wide_win", None)
    if win is None or getattr(e, "wide_src", None) != src:
        win = e.wide_win = collections.deque(maxlen=40)
        e.wide_src, e.wide_known = src, False
    both = field_boxes(frame, low=0.2)
    bx = both[0] if both else None
    if bx and len(bx) >= 2:
        n1 = sum(1 for b in bx if box_tile(m, b, False))
        nk = sum(1 for b in bx if box_tile(m, (W_SCREEN / 2 + (b[0] - W_SCREEN / 2) / WIDE_K, b[1], b[2] / WIDE_K) + tuple(b[3:]), False))
        win.append((m["level"], len(bx), n1, nk))
    rows = [r for r in win if r[0] == m["level"]]
    nb, n1, nk = (sum(r[i] for r in rows) for i in (1, 2, 3))
    if not (nb < 20 or nk - n1 < 8 or nk < 1.2 * n1):
        e.wide_known = True
    if not (getattr(e, "wide_known", False) and src):
        if nb < 20 or nk - n1 < 8 or nk < 1.2 * n1:
            return frame
    w2 = int(round(W_SCREEN / WIDE_K))
    big = cv2.resize(frame, (w2, H_SCREEN), interpolation=cv2.INTER_LINEAR)
    x0 = (w2 - W_SCREEN) // 2
    e.field_wide = WIDE_K
    return big[:, x0:x0 + W_SCREEN].copy()


def field_units(e, frame, m, bar_names, bar=None):
    """[(row, col, name or None, skill-ready)] of the units on the field, names tracked from the deploy bar:
    a tile that became occupied while a squad member's card had left the bar is that member (deploy also records).
    Also kept per tile in e.field_track: facing votes ("face": chevron + MAA model, summed over reads) and summons
    ("summon": tile -> (token name, owner)): a tile that appears while no card is unaccounted for, or right next
    to an operator that brings summons (battle_data tokens, e.g. 维什戴尔 -> 魂灵之影) without a chevron of its own."""
    frame = _unsqueeze(e, frame, m)
    both = field_boxes(frame, low=0.2)
    boxes, weak = both if both is not None else (None, [])
    if boxes is None:
        e.field_boxes_last = None
        return None
    # a unit the tracker already has on a tile stays there on a weak box of the same size (not a new unit, and
    # not something else walking over the tile: an enemy's bars give another box shape)
    tr0 = track(e)
    if weak and tr0 is not None and tr0.get("stage") == m["level"] and tr0.get("box"):
        strong = {box_tile(m, b, s) for b in boxes for s in (False, True)}
        for b in weak:
            for s in (False, True):
                t = box_tile(m, b, s)
                old = tr0["box"].get(t) if t else None
                if old and t in tr0.get("tiles", {}) and t not in strong                         and abs(b[2] - old[2]) <= 0.25 * old[2] and abs(b[3] - old[3]) <= 0.3 * old[3]:
                    boxes = boxes + [b]
                    break
    # bars the detector did not box (half covered by the blue box / another sprite, low HP): see _bar_boxes
    if tr0 is not None and tr0.get("stage") == m["level"] and tr0.get("seq") == _stage_seq(e)             and not getattr(e, "bar_raised", None):
        try:
            boxes = boxes + _bar_boxes(e, frame, m, boxes, tr0, bar if bar is not None else [(n, None) for n in bar_names])
        except Exception:
            pass
    e.field_boxes_last = boxes
    e.field_cam_shift = None
    try:
        sh = _cam_shift(boxes, tr0, m)
        if sh is not None:
            boxes = [(b[0] - sh[0], b[1] - sh[1]) + tuple(b[2:]) for b in boxes]
            e.field_cam_shift = sh
    except Exception:
        pass
    # an operator selected -> the camera turns to the side view (and a panel covers the left): use whichever
    # projection explains more of the boxes
    views = []
    for side in (False, True):
        ts = []
        for b in boxes:
            t = box_tile(m, b, side)
            if t and t not in ts:
                ts.append(t)
        views.append(ts)
    # The view that keeps the units we already follow on their tiles wins; more boxes explained only breaks a tie.
    # (无主地 11-12: one unit on the field, a card being dragged — her bars sat 78 px to the right, which is tile 3,6
    # in the normal projection and her own 3,5 in the side one: 1 box against 1, the normal view was taken, she
    # "left" 3,5, became a summon on 3,6 and stayed a summon, so none of her skills were recorded.)  A card held up
    # in the bar = the camera is tilted: then a tie goes to the side view.
    known0 = set(tr0.get("tiles", {})) if (tr0 is not None and tr0.get("stage") == m["level"]) else set()
    k0, k1 = sum(1 for t in views[0] if t in known0), sum(1 for t in views[1] if t in known0)
    s0, s1 = (k0, len(views[0])), (k1, len(views[1]))
    side = s1 > s0 or (bool(getattr(e, "bar_raised", None)) and s1 >= s0)
    e.field_view_by = None
    if views[0] != views[1] and boxes and abs(len(views[1]) - len(views[0])) < 3:
        # few boxes, or boxes that fit both views: the map's gates decide (a box 40 px off its unit fits the
        # other projection by chance — “灭身” 5037)
        gv = _gate_view(frame, m)
        if gv is not None:
            side, e.field_view_by = (gv == "side"), "gates"
    tiles = views[1] if side else views[0]
    e.field_side = side
    box_of = {}
    for b in boxes:
        t = box_tile(m, b, side)
        if t and t not in box_of:
            box_of[t] = b
    # most boxes off this stage's deployable tiles: the remembered stage is probably not the one on screen
    e.field_mismatch = len(boxes) >= 2 and len(tiles) < 0.5 * len(boxes)
    if e.field_mismatch:
        return []                                        # an unreadable frame must not touch the tracking
    from collections import Counter
    now = _now(e)
    if bar is None:
        bar = [(n, None) for n in bar_names]
    tr = track(e)
    seq = _stage_seq(e)
    if (tr is None or tr.get("stage") != m["level"] or tr.get("seq") != seq or now - tr.get("last", now) > 120
            or now < tr.get("last", now) - 1):
        # first read of this battle (other stage, a new loading card / `stage`, or 2 min without a battle read):
        # what stands now is just "unknown"
        tr = {"stage": m["level"], "seq": seq, "tiles": {} if side else {t: None for t in tiles}, "bar": set(bar_names),
              "first": set() if side else set(tiles), "born": {} if side else {t: now for t in tiles}}
        setattr(e, _track_attr(e), tr)
    tr["last"] = now
    for k, v in (("pending", []), ("face", {}), ("summon", {}), ("roles", None), ("gone", {}), ("air", {})):
        tr.setdefault(k, v)
    air_now = {} if side else _airborne(frame, m, boxes, tiles, tr, now)
    for t2 in (tr.get("air_alias") or {}):               # the tile its bars seemed to stand on is not occupied
        if t2 in tiles:
            tiles.remove(t2)
        box_of.pop(t2, None)
    tr["air"] = {t: ts for t, ts in tr["air"].items() if now - ts < 4 and t not in tiles}
    for t, b in air_now.items():                         # lifted by its own skill: still the unit of its tile
        tiles.append(t)
        box_of[t] = b
        tr["air"][t] = now
    if not side and any(p["role"] != "Drone" for p in tr["pending"]):
        # an operator card is owed a tile: a box on no tile that sits in the hover spot of exactly one free tile, on
        # two reads in a row, is that operator — already in the air
        used = {id(b) for b in air_now.values()}
        prev_c, cand_c = tr.get("air_new") or {}, {}
        pos0 = _tiles(m)
        for b in boxes:
            if float(b[4]) < 0.5 or id(b) in used or box_tile(m, b) is not None:
                continue
            hits = [t for t, (x, y) in pos0.items()
                    if m["grid"][m["h"] - 1 - t[0]][t[1]] in "近高" and t not in tiles and t not in tr["tiles"]
                    and t not in tr["gone"] and t not in tr["summon"]
                    and abs(b[0] - x) <= 30 and -66 <= b[1] - (y + 0.42 * min(b[2], 104)) <= -28]
            if len(hits) == 1:
                t = hits[0]
                cand_c[t] = prev_c.get(t, 0) + 1
                if cand_c[t] >= 2:
                    tiles.append(t)
                    box_of[t] = b
                    air_now[t] = b
                    tr["air"][t] = now
        tr["air_new"] = cand_c
    known = tr["tiles"]
    vanished = [t for t in known if t not in tiles]
    if not side and len(known) >= 2 and len(vanished) > 0.5 * len(known) and tr.get("hiccup", 0) < 2:
        # most tracked units gone in one read: a detection hiccup (a dim / flashing frame, rogue7 哀悼铁腕 0220),
        # not a mass retreat -> report what is seen, leave the tracking alone.  Twice in a row at most: when it
        # stays that way the tracking is what is wrong (铁腕迷思 11-11: two tiles picked up in a side-view frame
        # never showed again, every later read was a "hiccup" and no unit placed after it got a name or a facing)
        tr["hiccup"] = tr.get("hiccup", 0) + 1
        return [(t[0], t[1], known.get(t), False) for t in tiles]
    if not side:
        tr["hiccup"] = 0
    for t in [t for t in known if t not in tiles and not side]:   # retreated / fell (not judged in side view)
        # kept 8 s: the detector misses a unit for a read now and then (effects, a bubble); back on the same tile
        # with no card having left the bar meanwhile it is the same unit, not a new one / a summon
        tr["gone"][t] = {"name": known.pop(t), "face": tr["face"].pop(t, None), "summon": tr["summon"].pop(t, None), "t": now,
                         "skill": (tr.get("skill") or {}).pop(t, None), "air": t in (tr.get("air") or {}),
                         "moved": (tr.get("moved") or {}).pop(t, None)}
        tr.get("first", set()).discard(t)
        tr.get("role_of", {}).pop(t, None)
        if (tr["gone"][t]["summon"] or ())[2:3] == ("部署栏",):
            tr["bar_summon_off"] = now
    # A named operator whose card has not come back is still on the field however long nobody sees her (live 11-13
    # 虫虫游戏厅: 予愿安洁莉娜 hovering for 15 s with no bar the detector could find; landing on her own tile she
    # came back as a nameless summon).  She is remembered for a minute; a unit that fell is marked "back" at once
    # when its card returns, and a new deployment on the tile has a card that left the bar: neither is taken for her.
    tr["gone"] = {t: g for t, g in tr["gone"].items()
                  if now - g["t"] < (60 if (g["name"] and not g["summon"] and not g.get("back")) else 8)}
    # cards that left the bar since the last read, counted by class so it also works without names (a red cooldown
    # card, a squad never seen on the formation page): each is a unit owed a tile.  Kept 40 s, so a unit the
    # detector finds a few reads late still gets its card; a class read wrong once only costs a late expiry.
    roles = Counter(b[1] for b in bar)
    prep_now = duel_prep(e, frame)
    if prep_now or _duel_recent(e, now):
        # duel prep (and the 6 s after it): the cards that go away now were never deployed — start the card
        # accounting again from what the bar shows once the fight runs
        tr["pending"], tr["roles"] = [], None
    if is_duel(e):
        try:
            _duel_bar(e, bar, prep_now, now)
        except Exception:
            pass
    if tr["roles"] is not None:
        for role, k in (tr["roles"] - roles).items():
            named = [n for n in tr["bar"] if n not in bar_names and n not in known.values() and (role in roles_of(n) or role is None)]
            for i in range(k):
                tr["pending"].append({"name": named[i] if i < len(named) else None, "role": role, "t": now})
        # a card of that class back in the bar: a unit that fell / was taken off (its tile gone), else a card owed a
        # tile came back without one (取景胜地 run 7: 拉普兰德 left at 221519, back red at 221528 -> she must not
        # name the summon placed later)
        for role, k in (roles - tr["roles"]).items():
            back = [n for n, r, *_ in bar if r == role and n]
            for _ in range(k):
                # whose card is it?  A unit known by name with that class first, a nameless one only after — and never
                # one that is hovering over its tile right now (陌生旅伴 11-12: 冬时's card came back while 予愿安洁莉娜
                # was in the air and nameless; she was taken for the one that left and then for a summon)
                cand_g = [g for t, g in tr["gone"].items() if not g.get("back") and not g["summon"] and t not in air_now]
                g = (next((g for g in cand_g if g["name"] and role in roles_of(g["name"])), None)
                     or next((g for g in cand_g if g["name"] is None), None))
                if g is not None:
                    g["back"] = True
                    _note_left(e, tr, next((t for t, gg in tr["gone"].items() if gg is g), None), g, role, now)
                    continue
                lost = [t for t in known if t not in tiles and t not in tr["summon"] and t not in air_now]
                t_l = (next((t for t in lost if known[t] and role in roles_of(known[t])), None)
                       or next((t for t in lost if known[t] is None and tr.get("role_of", {}).get(t) in (None, role)), None))
                if t_l is not None:
                    tr["gone"][t_l] = {"name": known.pop(t_l), "face": tr["face"].pop(t_l, None), "summon": None, "t": now,
                                       "skill": (tr.get("skill") or {}).pop(t_l, None), "back": True}
                    _note_left(e, tr, t_l, tr["gone"][t_l], role, now)
                    tr.get("first", set()).discard(t_l)
                    tr.get("role_of", {}).pop(t_l, None)
                    continue
                p = (next((p for p in tr["pending"] if p["role"] == role and p["name"] in back), None)
                     or next((p for p in tr["pending"] if p["role"] == role), None))
                if p is not None:
                    tr["pending"].remove(p)
    tr["roles"], tr["bar"] = roles, set(bar_names)
    tr["pending"] = [p for p in tr["pending"] if now - p["t"] < 40
                     and (p["name"] is None or (p["name"] not in bar_names and p["name"] not in known.values()))]
    for t in [t for t in tiles if t not in known and t in tr["gone"]]:
        g0 = tr["gone"][t]
        if not g0["summon"] and (g0.get("back") or (g0["name"] and g0["name"] in bar_names)):
            # its card is back in the bar: it fell / was taken off, so whoever stands on the tile now is a NEW unit
            # (灌水贤者 run 12: 凯尔希 died on 2,5, 维什戴尔 was put on 2,5 three seconds later — restoring the old
            # unit left her card unpaired and it then named her first 魂灵之影 at 1,5)
            tr["gone"].pop(t)
            continue
        # back on its tile: the same unit, unless a summon stood there and an operator card has left the bar since
        # (急不可耐 21:29: the user took the 3,5 summon off and put 阿米娅 there 2 s later)
        if not (tr["gone"][t]["summon"] and any(p["role"] != "Drone" for p in tr["pending"])):
            g = tr["gone"].pop(t)
            known[t] = g["name"]
            mv = g.get("moved")
            if mv and mv["home"] in tr["gone"] and not tr["gone"][mv["home"]].get("back"):
                tr.setdefault("moved", {})[t] = mv           # the detector only blinked: she is still over there
            if g.get("skill"):
                tr.setdefault("skill", {})[t] = g["skill"]
            if g["face"]:
                tr["face"][t] = g["face"]
            if g["summon"]:
                tr["summon"][t] = g["summon"]
    if not side:
        bx = tr.setdefault("box", {})
        for t, b in box_of.items():
            if b[4] >= 0.3 and t not in air_now:          # the home spot stays the reference while it hovers
                bx[t] = b
        for t in [t for t in bx if t not in tiles and t not in tr["gone"]]:
            bx.pop(t)
    pos = _tiles(m, side)
    xy = {t: (int(round(pos[t][0])), int(round(pos[t][1]))) for t in tiles}
    new = [] if side else [t for t in tiles if t not in known]
    for t in new:
        tr.setdefault("born", {})[t] = now
    # chevrons only read in the normal view; in the side view (a card picked up) the class accounting still runs,
    # but a unit first seen there is not taken into the tracking: it gets its card at the next normal-view read
    def _lim(t):                                         # a neighbour on the same row: its arrow is not mine
        return min([50.0] + [abs(xy[o][0] - xy[t][0]) / 2.0 for o in tiles if o != t and abs(xy[o][1] - xy[t][1]) < 12])

    # (a hovering unit's ring and arrow stay on its tile and nothing stands on them: 急不可耐 11-12, the ^ of 予愿
    # 安洁莉娜 — hidden behind her on the ground — showed on 16 of 20 hovering frames; her own bars are painted out)
    soft_ = getattr(e, "frozen", None) is not None        # (recordings: washed-out arrows)
    chev = {t: ((chevron(_without_bars(frame, air_now[t]), *xy[t], limit=_lim(t), soft=soft_) if t in air_now
                 else chevron(frame, *xy[t], limit=_lim(t), soft=soft_)) if not side else (None, 0)) for t in tiles}
    if not side:
        ha = tr.setdefault("had_arrow", {})
        for t in tiles:
            if chev[t][0] is not None:
                ha[t] = (chev[t][0], now)                # the last arrow read on this tile
            elif t in ha and now - ha[t][1] <= 120.0:
                fv = tr.setdefault("face", {}).setdefault(t, {"v": [0.0] * 4, "chev": [0] * 4, "mv": [0.0] * 4, "m": 0, "n": 0, "fixed": None})
                fv["prev_arrow"] = (ha[t][0], int(now - ha[t][1]))
    if not side and soft_:
        for t in tiles:                                  # (recordings) no arrow and nobody on the tile below
            if chev[t][0] is None and t not in air_now and (t[0] - 1, t[1]) not in tiles:
                fv = tr.setdefault("face", {}).setdefault(t, {"v": [0.0] * 4, "chev": [0] * 4, "mv": [0.0] * 4, "m": 0, "n": 0, "fixed": None})
                fv["open2"], fv["rec"] = fv.get("open2", 0) + 1, True
    if not side:
        for t in tiles:
            # a read where an arrow, had there been one at the left / right / below, would have shown
            if chev[t][0] is None and t not in air_now and now - tr.get("born", {}).get(t, now) <= 20.0                     and not any(o in tiles for o in ((t[0], t[1] - 1), (t[0], t[1] + 1), (t[0] - 1, t[1]))):
                fv = tr.setdefault("face", {}).setdefault(t, {"v": [0.0] * 4, "chev": [0] * 4, "mv": [0.0] * 4, "m": 0, "n": 0, "fixed": None})
                fv["open"] = fv.get("open", 0) + 1
                fv["rec"] = soft_

    def need_of(p):                                      # 近 / 高 / None for the operator behind a card
        ps = positions_of(p["name"]) if p["name"] else set()
        if len(ps) == 1:
            return {"MELEE": "近", "RANGED": "高"}.get(next(iter(ps)))
        return None if p["name"] and ps else ROLE_TILE.get(p["role"])

    def fits(t, p):                                      # the tile's ground / high-ground type suits the card's operator
        need = need_of(p)
        return bool(need) and m["grid"][m["h"] - 1 - t[0]][t[1]] == need

    def misfits(t, p):                                   # the tile type is known to be wrong for the card
        need = need_of(p)
        return bool(need) and m["grid"][m["h"] - 1 - t[0]][t[1]] != need

    def take(p):
        tr["pending"].remove(p)
        return p["name"]

    drops = []                                           # where the user let go of cards lately (touch device)
    try:
        import arktouch
        drops = [d for d in arktouch.card_drops(e, now - 45.0, lambda x, y: side_tile_at(m, x, y), until=now) if d["tile"]]
    except Exception:
        drops = []
    # with drops on record, an operator the user placed stands on / next to one of them; without any (the touch
    # listener is off, a script placed it) nothing is ruled out
    near_drop = lambda t: not drops or any(abs(d["tile"][0] - t[0]) + abs(d["tile"][1] - t[1]) <= 1 for d in drops)
    if new:
        owners = {t: n for t, n in known.items() if n and tokens_of(n)}
        squad_owners = [n for n in (getattr(e, "squad_names", None) or []) if tokens_of(n)]
        ops_p = [p for p in tr["pending"] if p["role"] != "Drone"]
        cand = []
        for t in new:
            near = [n for tt, n in owners.items() if abs(tt[0] - t[0]) + abs(tt[1] - t[1]) <= 2]
            # next to 维什戴尔 & co. with no chevron of its own: her summon, unless an operator card is owed a tile
            # that suits it (取景胜地 run 7: 阿米娅 put on 2,2 beside 维什戴尔, facing up = no visible arrow)
            if near and not chev[t][0] and not any(not misfits(t, p) for p in ops_p):
                tr["summon"][t] = (tokens_of(near[0])[0], near[0], "", {"t": now, "why": "near"})
                known[t] = None
            else:
                cand.append(t)
        # pair the cards that left with the new tiles: tiles showing a chevron first (skill summons have none), then
        # those whose ground type fits a card, a summoner's neighbours last; tiles left over had no card -> summons
        near_owner = lambda t: any(abs(tt[0] - t[0]) + abs(tt[1] - t[1]) <= 2 for tt in owners)
        # ... and before all of that, the tile the user's card drag ended on (touch device): the operator stands there
        # or on a neighbour (the side-view point can be a tile off).  Live 11-13 败叶: the card 斩业星熊 went to a
        # false box under the top HUD (7,4) while she stood nameless on 4,8, where the card had been dropped.
        used = tr.setdefault("drop_used", set())
        free = sorted((d for d in drops if round(d["t"], 2) not in used), key=lambda d: d["t"])
        gd = lambda d, t: abs(d["tile"][0] - t[0]) + abs(d["tile"][1] - t[1])
        tile_drop = {}
        for t in sorted(cand, key=lambda t: min([gd(d, t) for d in free] or [9])):
            ds = [d for d in free if gd(d, t) <= 1 and not any(d is v for v in tile_drop.values())]
            if ds:
                tile_drop[t] = min(ds, key=lambda d: gd(d, t))
        by_rank = {}
        if tile_drop:
            # the cards waiting for a tile, in the order they left the bar, against the drops in the order they
            # were made: the k-th with the k-th — only when there are as many of the one as of the other and every
            # card was seen leaving on a read of its own
            pend_all = sorted(tr["pending"], key=lambda p: p["t"])
            if len(pend_all) == len(free) and len({round(p["t"], 1) for p in pend_all}) == len(pend_all):
                for t, d in tile_drop.items():
                    by_rank[t] = pend_all[next(i for i, x in enumerate(free) if x is d)]
            for d in tile_drop.values():
                used.add(round(d["t"], 2))
            # a summon card's tile is settled further down (with the Drone card); the others take operator cards
            op_tiles = [t for t in sorted(tile_drop, key=lambda t: tile_drop[t]["t"])
                        if not (t in by_rank and by_rank[t]["role"] == "Drone")][:len(ops_p)]
            rest = [t for t in cand if t not in op_tiles]
        else:
            cand.sort(key=lambda t: (-chev[t][1], -sum(fits(t, p) for p in ops_p), near_owner(t)))
            op_tiles, rest = cand[:len(ops_p)], cand[len(ops_p):]
        for k, t in enumerate(op_tiles):
            ops_p = [p for p in tr["pending"] if p["role"] != "Drone"]
            if not ops_p:
                break
            pr = by_rank.get(t)
            if pr is not None and pr["role"] != "Drone" and any(pr is p for p in tr["pending"]):
                tr.setdefault("role_of", {})[t] = pr["role"]   # this very card was dropped here
                known[t] = take(pr)
                continue
            f = [p for p in ops_p if fits(t, p)]
            # the last tile with the last card, or the only card whose ground type fits this tile
            last = len(ops_p) == 1 and k == len(op_tiles) - 1
            if last or len(f) == 1:
                pk = ops_p[0] if last else f[0]
                tr.setdefault("role_of", {})[t] = pk["role"]
                known[t] = take(pk)
            else:                                        # cannot tell which card: still use one up (an unnamed first)
                pk = next((p for p in ops_p if p["name"] is None), ops_p[0])
                tr.setdefault("role_of", {})[t] = pk["role"] if len({p["role"] for p in ops_p}) == 1 else None
                take(pk)
                known[t] = None
        owners = {t: n for t, n in known.items() if n and tokens_of(n)}   # incl. a summoner placed in this read
        # the summon card's unit was placed with a direction (an arrow); skill summons have none: arrows first
        rest.sort(key=lambda t: -chev[t][1])
        for t in rest:
            drone = next((p for p in tr["pending"] if p["role"] == "Drone"), None)
            bt = [x for x in (getattr(e, "bar_tokens", None) or getattr(e, "bar_tokens_prev", None) or []) if x[0]]
            btok, bown = bt[0] if len({x[0] for x in bt}) == 1 else (None, None)
            mover = next(((gt_, g) for gt_, g in tr["gone"].items()
                          if g["name"] in MOVERS and not g["summon"] and not g.get("back") and g["name"] not in bar_names
                          and not any(v["home"] == gt_ and mt in tiles for mt, v in (tr.get("moved") or {}).items())), None)
            if drone:                                    # a summon card left the bar
                take(drone)
                tr["summon"][t] = (btok, bown, "部署栏", {"t": now, "why": "bar"})
            elif mover is not None:
                # 予愿安洁莉娜's skill flies her onto an enemy's tile: her ring and bars stand there, her own tile keeps
                # only the oranges (no bars).  She is off her tile, her card is not back, and no card explains this
                # one: it is her (live 11-13 未来见闻 3,3 with her home 2,5; 搏杀 3,13 / 4,15 / 3,15 with home 2,12)
                tr.setdefault("moved", {})[t] = {"name": mover[1]["name"], "home": mover[0], "t": now}
            elif chev[t][0] and (any(b[1] == "Drone" for b in bar) or now - tr.get("bar_summon_off", -99) < 30):
                # deployed with a direction but no card left: a summon card with uses left (X2 -> X1 stays put), or
                # a bar summon taken off and put back between two reads (取景胜地 run 7: the dog 1,1 -> 1,3)
                tr["summon"][t] = (btok, bown, "部署栏", {"t": now, "why": "bar"})
            elif chev[t][0]:
                pass                                     # its own chevron: an operator found late, not a skill summon
            elif any(g["name"] and not g["summon"] and not g.get("back") and (g.get("air") or (g.get("skill") or {}).get("state") == "技能中")
                     and gt_ == (t[0] - 1, t[1]) for gt_, g in tr["gone"].items()):
                # bars showing up on the tile right above an operator who is in the air and out of sight: her own
                # bars, hanging one tile up — not a new summon
                below = next(g for gt_, g in tr["gone"].items() if gt_ == (t[0] - 1, t[1]) and g["name"])
                tr["summon"][t] = (None, below["name"], "多半是浮空中的", {"t": now, "why": "hover"})
            else:                                        # no card left for it: a skill / talent summon
                near = sorted(owners.items(), key=lambda kv: abs(kv[0][0] - t[0]) + abs(kv[0][1] - t[1]))
                owner = (near[0][1] if near else None) or (squad_owners[0] if len(squad_owners) == 1 else None)
                tr["summon"][t] = ((tokens_of(owner) or [None])[0] if owner else None, owner,
                                   "" if owner in owners.values() else "多半是", {"t": now, "why": "nocard"})
            known[t] = None
    # a unit can show on the field one read before its card leaves the bar (rogue3 遗忘时间 3,1) and was then taken
    # for a summon: an operator card leaving now with no new tile for it turns the latest such "summon" (< 6 s old,
    # ground type right for the card) back into that operator
    for p in [p for p in tr["pending"] if p["role"] != "Drone" and p["t"] == now]:
        # only a unit that appeared alone and just before (a skill spawns its summons several at once; 取景胜地 run 7:
        # three 魂灵之影 appeared while 机械师's card was being dragged — none of them is 机械师)
        same_read = lambda s: sum(1 for o in tr["summon"].values() if len(o) > 3 and o[3]["t"] == s[3]["t"])
        prov = [(s[3]["t"], t) for t, s in tr["summon"].items() if len(s) > 3 and s[3]["why"] in ("nocard", "near")
                and 0 < now - s[3]["t"] <= 3 and same_read(s) == 1 and not misfits(t, p) and near_drop(t)]
        if prov:
            t = max(prov)[1]
            tr["summon"].pop(t)
            known[t] = take(p)
    # a skill summon has no arrow.  A "summon" tile that shows its own arrow twice while an operator card is owed a
    # tile IS that operator: it was put where the summon stood and the tile never read empty in between (远北猎场
    # 11-11: 凯尔希 placed on 4,6 over a 魂灵之影; her card then named 机械师's device at 6,5 half a minute later)
    if not side:
        for p in [p for p in tr["pending"] if p["role"] != "Drone"]:
            cands = [t for t, sm in tr["summon"].items() if t in tiles and len(sm) > 3 and sm[3]["why"] in ("nocard", "near")
                     and chev[t][0] and sum((tr["face"].get(t) or {}).get("chev", [0])) >= 1 and not misfits(t, p) and near_drop(t)]
            if len(cands) == 1:
                t = cands[0]
                tr["summon"].pop(t)
                tr["face"].pop(t, None)                  # the votes so far were the summon's
                known[t] = take(p)
    out = []
    # facing (the classifiers only know the normal view): a clear chevron decides on its own; otherwise MAA's model,
    # which costs ~35 ms a unit -> at most 3 per read, the least-read units first, until each unit has settled
    # every normal-view read counts (a read with no arrow is evidence for 上 by the user's rule); MAA's model only
    # for unclear arrows / none, at most 3 units a read and 3 reads a unit (it is a cross-check by then)
    need = []
    for t in ([] if side else tiles):
        if t in air_now:
            if chev[t][0] and chev[t][1] >= 50:           # the arrow on the ring it left behind
                v = _face_vote(tr, t, *chev[t])
                v["air_arrow"] = v.get("air_arrow", 0) + 1
            _air_face(e, frame, tr, t, air_now[t], known.get(t), now, bool(chev[t][0]))   # else: kept / off the sprite
            continue
        v = tr["face"].get(t)
        if v is not None:
            v["r"] = v.get("r", v["n"]) + 1               # every normal-view read of this unit, voting or not
        nm = known.get(t)
        if nm and t not in tr["summon"]:
            try:
                arrows = sum(v["chev"]) if v else 0
                if chev[t][0] and chev[t][1] >= 80 and v is not None and v["chev"][DIR4.index(chev[t][0])] >= 3 \
                        and v["chev"][DIR4.index(chev[t][0])] >= 0.8 * arrows:
                    sprite_learn(e, frame, *xy[t], nm, chev[t][0], now)       # facing known from its own arrow
                elif not chev[t][0] and arrows < 3 and v is not None and (v.get("sp") or {}).get("n", 0) < 12:
                    _sprite_vote(v, sprite_facing(e, frame, *xy[t], nm))
            except Exception:
                pass
        if v is not None and _settled(v):
            # settled = MAA's model is no longer asked.  Arrows keep counting (they are read anyway): two wrong reads
            # in the first seconds must not stick for the whole battle (永无安宁 11-11 机械师 6,9: 右 2 / 左 1 off his
            # neighbours while he was being placed, then 下 on 39 reads that were never counted)
            if chev[t][0] and not v.get("fixed"):
                _face_vote(tr, t, *chev[t])
            continue
        d, a = chev[t]
        cap = 3 if (v is not None and sum(v["chev"]) > 0) else 6
        if (d and a >= 80) or (v is not None and v.get("m", 0) >= cap):
            _face_vote(tr, t, d, a)
        else:
            need.append((v["n"] if v else 0, t))
    need.sort()
    for i, (_, t) in enumerate(need):
        d, a = chev[t]
        _face_vote(tr, t, d, a, facing_cls(frame, *xy[t]) if i < 3 else None)
    # head count, for units whose card history is unknown (already standing at the first read, 狂热敬虔 run 7):
    # operators on the field = squad - operator cards in the bar (cooldown cards included).  When the units with
    # an arrow already make up that number, the arrowless rest (read twice) are skill summons.
    squad = getattr(e, "squad_names", None) or []
    if squad and not side:
        on_field = len(squad) - sum(1 for b in bar if b[1] != "Drone")
        unk = [t for t in tiles if known.get(t) is None and t not in tr["summon"]]
        named_ops = sum(1 for t in tiles if known.get(t))
        arrow = [t for t in unk if sum((tr["face"].get(t) or {}).get("chev", [0])) > 0]
        bare = [t for t in unk if t not in arrow and (tr["face"].get(t) or {}).get("n", 0) >= 2]
        if bare and len(arrow) + named_ops == on_field:
            owners = [n for n in squad if tokens_of(n)]
            owner = owners[0] if len(owners) == 1 else None
            for t in bare:
                tr["summon"][t] = (tokens_of(owner)[0] if owner else None, owner, "多半是" if owner else "",
                                   {"t": now, "why": "count"})
    # A summon nobody could name: when only one kind of summon / device can be in this battle at all (the level's own
    # card — 障碍物 ×5 keeps its card in the bar while the count goes down, so "a card left the bar" never fires — or
    # the one summoner's token), it is that one.
    for t, sm in list(tr["summon"].items()):
        if sm[0] is None:
            tok, owner = guess_token(e, None)
            if tok:
                tr["summon"][t] = (tok, owner, "多半是", sm[3] if len(sm) > 3 else {"t": now, "why": "only"})
    sk = tr.setdefault("skill", {})
    tr.setdefault("skill_events", [])
    gt = _clock_gt(e, now)                                # this frame on the cost clock (None: clock not fed)
    n_ev0 = len(tr["skill_events"])
    try:                                                  # "tapped a unit, then its skill button" (user 11-13)
        import arktouch
        arktouch.interpret(e, tr, m, now, tile_xy, getattr(_timer_of(e), "sel_at", None), lambda x, y: side_tile_at(m, x, y))
        if not side:
            drag_faces(tr, now)
            facing_ask(e, tr, frame, xy, now)
    except Exception:
        pass
    for t in list(sk):
        if t not in tiles and not side:
            sk.pop(t)                                    # (a unit that went missing took its state into tr["gone"])
    for t in tiles:
        x, y = xy[t]
        p = None if (side or t in air_now) else skill_ready(frame, x, y)
        ready = p is not None and p >= 0.6
        if side and (sk.get(t) or {}).get("state") == "就绪":
            ready = True                                 # the side view is not read: say what it was, not "not ready"
        out.append((t[0], t[1], known.get(t), ready))
        if side or t in tr["summon"]:
            continue                                     # summons carry a constant orange bar: no skill state
        sp = sp_state(frame, box_of.get(t))
        s = sk.setdefault(t, {"state": None, "fill": None, "ready_seen": False, "cand": None})
        obs = "就绪" if ready else (sp[0] if sp else None)
        if obs is None:
            continue                                     # bar not readable this time (effects, overlap)
        s["seen_t"] = now
        fill = sp[1] if sp else None
        if ready:
            s["ready_seen"] = True
        if obs == "技能中" and s["state"] in ("充能", "就绪"):
            # green / ready -> orange: the skill was switched on (the orange bar is its time left).  Confirmed by a
            # second orange read so a flash of effects is not taken for it; the time is the first orange read.
            # A unit lifted off its tile with an orange bar shows two signs at once: no second read needed.
            if s["cand"] is None:
                s["cand"] = now
                # how full it was before (ready = full): what "the points fell back" is measured against
                s["cand_pre"] = 1.0 if s["state"] == "就绪" else (s.get("fill") if s.get("fill") is not None else 1.0)
                s["fill"] = fill
                # it happened after the last read that still showed it charging and before this one
                s["cand_gt"] = (s.get("gt_last"), gt)
                s["hist"] = [(gt, fill)] if gt is not None and fill is not None else []
                s["hi"] = s["low"] = None
                if t not in air_now and _press_peek(tr, t, now) is None:
                    s["gt_on_last"] = gt
                    continue
            ev = {"t": s["cand"], "tile": t, "name": known.get(t), "manual": s["ready_seen"], "kind": "持续",
                  "fill0": round(s["fill"], 2) if s.get("fill") is not None else None}
            if s.get("cand_gt") and s["cand_gt"][1] is not None:
                ev["gt_lo"], ev["gt"] = s["cand_gt"]
            tr["skill_events"].append(ev)
            s["ev"] = ev
            s["cand"], s["ready_seen"] = None, False
        elif obs != "技能中":
            ev_on = s.get("ev")
            if s["state"] == "技能中" and ev_on is not None and "gt_end" not in ev_on and gt is not None:
                # the orange bar gave way to green: the skill ran out between the last orange read and this one
                ev_on["t_end"] = now
                ev_on["gt_end_lo"], ev_on["gt_end"] = s.get("gt_on_last"), gt
                start = ev_on.get("gt_est")
                if start is None and ev_on.get("gt") is not None:
                    start = ev_on["gt"] if ev_on.get("gt_lo") is None else (ev_on["gt_lo"] + ev_on["gt"]) / 2.0
                end = gt if s.get("gt_on_last") is None else (s["gt_on_last"] + gt) / 2.0
                if start is not None:
                    ev_on["dur"] = round(max(0.0, end - start), 1)
            # (取景胜地 run 7, 维什戴尔's second S3: orange once at 44 %, one unreadable read, then green 36 % — she had
            # been at 84-92 % before; the touch log has the tap)
            if s.get("cand") is not None and obs == "充能" and fill is not None                     and fill <= max(0.35, (s.get("cand_pre") or 1.0) - 0.3):
                ev = {"t": s["cand"], "tile": t, "name": known.get(t), "manual": s["ready_seen"], "kind": "持续",
                      "why": "橙条只读到一次, 随后技力已回到开头(短技能)", "t_end": now}
                if s.get("cand_gt") and s["cand_gt"][1] is not None:
                    ev["gt_lo"], ev["gt"] = s["cand_gt"]
                    if gt is not None:
                        ev["gt_end_lo"], ev["gt_end"] = s.get("gt_on_last"), gt
                tr["skill_events"].append(ev)
                s["ready_seen"] = False
            s["cand"], s["ev"], s["hist"] = None, None, None
            # A skill with no duration never shows an orange bar: the points just fall back to the start.
            # ready (or >= 80 % full) -> <= 35 % on two reads in a row, the unit still standing there, no orange
            # in between = an instant skill fired (also the auto-triggered "next attack" kind: manual = False
            # when the ready mark was never seen).
            if obs == "就绪" or (fill is not None and fill >= 0.8):
                s["hi"] = {"t": now, "gt": gt, "ready": obs == "就绪" or s["ready_seen"]}
                s["low"] = None
            elif fill is not None and fill <= 0.35 and s.get("hi") is not None and now - s["hi"]["t"] <= 15:
                first_low = s.get("low") is None
                if first_low:
                    s["low"] = {"t": now, "gt": gt}
                if not first_low or _press_peek(tr, t, now, since=s["hi"]["t"]) is not None:
                    hi_, low_ = s["hi"], s["low"]
                    ev = {"t": low_["t"], "tile": t, "name": known.get(t), "manual": bool(hi_["ready"]), "kind": "瞬发",
                          "why": "技力从满掉回开头, 中间没有橙条"}
                    if low_["gt"] is not None:
                        ev["gt_lo"], ev["gt"] = hi_["gt"], low_["gt"]
                    tr["skill_events"].append(ev)
                    s["hi"] = s["low"] = None
                    s["ready_seen"] = False
            else:
                s["low"] = None
        if gt is not None:
            if obs != "技能中":
                s["gt_last"] = gt
            else:
                s["gt_on_last"] = gt
                if sp and s.get("hist") is not None and (not s["hist"] or s["hist"][-1][0] != gt):
                    # a timed skill's orange bar shrinks in a straight line: a few reads give the moment it was full
                    s["hist"] = (s["hist"] + [(gt, sp[1])])[-8:]
                    if s.get("ev") is not None and "gt" in s["ev"] and len(s["hist"]) >= 3:
                        import arkclock
                        est = arkclock.skill_start(s["hist"], s["ev"].get("gt_lo"), s["ev"]["gt"])
                        if est is not None and s["ev"].get("gt_touch") is None:   # (the tap itself is the better time)
                            s["ev"]["gt_est"] = est
        if obs == "技能中":
            s["hi"] = s["low"] = None
        s["state"], s["fill"] = obs, fill
    try:
        _press_settle(e, tr, sk, known, now, gt, n_ev0)
    except Exception:
        pass
    tr["skill_events"] = tr["skill_events"][-50:]
    # An operator whose tile read empty but whose card did NOT come back to the bar is still on the field: hidden by
    # an effect, or between the ground and the air (陌生旅伴 11-12: three reads in a row without her at the lift-off).
    # Listed for up to 6 s, flagged; a unit that fell / was taken off has its card back in the bar at once.
    ghost = {}
    try:
        import arkclock
        hud = arkclock.cost_bar(frame)[1] not in ("nohud", "size")   # the cost bar is there: still a battle frame
    except Exception:
        hud = False
    if not side and hud:
        for mt, mv in (tr.get("moved") or {}).items():
            if mt in tiles and mv["home"] in tr["gone"]:
                tr["gone"][mv["home"]]["t"] = now          # seen on the other tile: still on the field
        for t, g in tr["gone"].items():
            lim = 30 if (g.get("air") or (g.get("skill") or {}).get("state") == "技能中") else 6   # lifted by her own skill: longer
            if g["summon"] or g.get("back") or g.get("moved") or t in tiles or now - g["t"] > lim or (g["name"] and g["name"] in bar_names):
                continue
            ghost[t] = g
            out.append((t[0], t[1], g["name"], (g.get("skill") or {}).get("state") == "就绪"))
    tr["ghost"] = ghost
    return out


def sp_state(frame, box):
    """The bar right under a unit's blue HP bar: green = skill points charging, orange = the skill is running (its
    length = time / ammo left).  -> ("充能" | "技能中", fill 0-1 of the bar) or None.  Recorded battles: green fills
    to ~0.85-0.9 (the ready icon shows), then orange starts high and shrinks, then green from low again (生存习性 1,1:
    G85* -> O78 O65 O54 O43 O33 O23 -> G13).  Summons show a constant orange bar (not a skill)."""
    import cv2
    if box is None:
        return None
    cx, cy, w, h = (int(v) for v in box[:4])
    x0, y0 = max(0, cx - w // 2), max(0, cy - h // 2)
    crop = frame[y0:cy + h // 2, x0:cx + w // 2]
    if crop.size == 0:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV).astype(int)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    hp = ((H >= 90) & (H <= 110) & (S > 90) & (V > 170)).mean(1)
    rows = [i for i, v in enumerate(hp) if v >= 0.2]
    if not rows:
        return None
    best = None
    for yy in range(rows[-1] + 1, min(H.shape[0], rows[-1] + 9)):  # the SP bar sits 1-8 rows under the HP bar
        g = ((H[yy] >= 28) & (H[yy] <= 46) & (S[yy] > 90) & (V[yy] > 120)).mean()
        o = ((H[yy] >= 12) & (H[yy] <= 25) & (S[yy] > 140) & (V[yy] > 150)).mean()
        for kind, v in (("充能", g), ("技能中", o)):
            if v >= 0.08 and (best is None or v > best[1]):
                best = (kind, v)
    if best is None:
        return None
    return best[0], min(1.0, best[1] / 0.88)            # a full bar fills ~0.88 of the box width


def enemy_bars(frame, allies, m):
    """Enemies that show an HP bar (the ones already hit / fighting): orange bars (normal) and red ones (seen on a
    boss), 4-8 px tall, 22-80 px long incl. the grey lost-HP part, with a dark edge above or below.  Enemies at full
    HP that have not been hit show no bar and are not found.  Ally bars (operators_det boxes) and the red spawn
    gates' wire frame are skipped.  -> [{"x", "y" (bar centre), "w", "hp" (0-1), "red"}]"""
    import cv2
    import numpy as np
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV).astype(np.int16)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    mask = (((h <= 15) | (h >= 172)) & (s >= 140) & (v >= 150)).astype(np.uint8)
    mask[:65] = 0
    mask[575:] = 0
    pos = _tiles(m)
    H = m["h"]
    gates = [pos[t] for t in pos if m["grid"][H - 1 - t[0]][t[1]] in "红飞"]
    # pass 2: pure red only -- a boss bar sitting on an orange halo merges with it in the orange mask (0063: 78x13,
    # fill 0.57) but is a clean 77x9 block in red alone
    red_mask = (((h <= 5) | (h >= 172)) & (s >= 150) & (v >= 150)).astype(np.uint8)
    rmask = ((h <= 8) | (h >= 170)) & (s >= 120) & (v >= 120)       # loose red, for the ring / diamond checks
    red_mask[:65] = 0
    red_mask[575:] = 0
    out = []
    for msk, only_long in ((mask, False), (red_mask, True)):
        n, _, st, _ = cv2.connectedComponentsWithStats(msk, 8)
        for i in range(1, n):
            x, y, w, hh, a = (int(t) for t in st[i])
            if not (4 <= hh <= 11 and 4 <= w <= 130):     # boss bars are thicker (6-9 px) and longer
                continue
            if only_long and w < 40:
                continue
            if any(abs(x + w / 2 - bx) < bw / 2 + 6 and abs(y - by) < bh / 2 + 10 for bx, by, bw, bh, _ in allies):
                continue
            yc = y + hh // 2
            g = 0
            for xx in range(x + w, min(x + w + 70, frame.shape[1])):
                p = hsv[yc, xx]
                if p[1] < 70 and 130 <= p[2] <= 240:
                    g += 1
                elif g == 0 and xx - (x + w) < 2:
                    continue
                else:
                    break
            total = w + g
            core = float(v[y:y + hh, x:x + w].mean())
            edge = min(float(v[max(0, y - 2), x:x + total].mean()), float(v[min(frame.shape[0] - 1, y + hh + 1), x:x + total].mean()))
            if not (22 <= total <= 130 and core - edge >= 40 and a / float(w * hh) >= 0.6):
                continue
            cx = x + total / 2
            if any(abs(cx - o["x"]) < 30 and abs(yc - o["y"]) < 10 for o in out):
                continue                                 # already found by the first pass
            red = only_long or float(((h[y:y + hh, x:x + w] <= 4) | (h[y:y + hh, x:x + w] >= 172)).mean()) > 0.5
            boss = False
            if red:
                # a real bar stands alone (red around it <= 0.03 on the recordings); red gate wire frames continue
                # into other lines (>= 0.05).  A BOSS bar carries a red diamond in its middle (score 14-29 vs 0).
                if _red_ring(rmask, x, y, total, hh) > 0.04:
                    continue
                boss = _boss_diamond(rmask, int(cx), int(yc), hh) >= 10
            near_gate = any(abs(cx - gx) < 70 and -150 < y - gy < 40 for gx, gy in gates)
            if near_gate and not boss and (red or not (total >= 45 and hh >= 5)):
                continue                                 # the red spawn gate's wire frame
            out.append({"x": int(cx), "y": int(yc), "w": total, "hp": round(w / total, 2), "red": red, "thick": hh,
                        "boss": boss})
    return out


def _red_ring(rmask, x, y, w, hh):
    """Share of red pixels in an 8 px ring around a bar (gate wire frames run on; HP bars stand alone)."""
    y0, y1, x1 = y - 1, y + hh + 1, x + w
    big = rmask[max(0, y0 - 8):y1 + 8, max(0, x - 8):x1 + 8]
    inner = rmask[max(0, y0):y1, max(0, x):x1]
    area = big.size - inner.size
    return float(big.sum() - inner.sum()) / area if area > 0 else 1.0


def _boss_diamond(rmask, cx, yc, hh):
    """The red diamond a BOSS bar carries in its middle: red just above/below the bar near the centre, not along it."""
    top, bot = yc - hh // 2 - 1, yc + hh // 2 + 1
    best = 0
    for dx in range(-14, 15, 2):
        x = cx + dx
        if x - 14 < 0 or x + 15 > rmask.shape[1] or top - 7 < 0 or bot + 8 > rmask.shape[0]:
            continue
        above = rmask[top - 7:top, x - 3:x + 4].sum()
        below = rmask[bot + 1:bot + 8, x - 3:x + 4].sum()
        side = rmask[top - 7:top, x - 14:x - 8].sum() + rmask[top - 7:top, x + 9:x + 15].sum()
        best = max(best, int(above + below - side))
    return best


def enemy_tile(m, bar):
    """Tile an enemy stands on: like the ally boxes, its HP bar sits ~0.43 tile widths below the tile centre."""
    pos = _tiles(m)
    best = None
    for t, (x, y) in pos.items():
        nb = pos.get((t[0], t[1] + 1)) or pos.get((t[0], t[1] - 1))
        tw = abs(nb[0] - x) if nb else 95
        d = math.hypot(x - bar["x"], y - (bar["y"] - 0.43 * tw))
        if d <= 0.6 * tw and (best is None or d < best[0]):
            best = (d, t)
    return best[1] if best else None


def _tile_w(m, t):
    pos = _tiles(m)
    if not t or t not in pos:
        return 95
    nb = pos.get((t[0], t[1] + 1)) or pos.get((t[0], t[1] - 1))
    return abs(nb[0] - pos[t][0]) if nb else 95


def bar_kind(m, t, b):
    """BOSS = red bar with the red diamond in its middle (埃尔伯特 79 px, 6-9 px thick; 永无安宁 82 px); a long
    orange bar (>= 0.55 tile) = elite / large enemy (永无安宁's red beasts too); short red bars are plain enemies."""
    tw = _tile_w(m, t)
    if b.get("boss"):
        return "BOSS"
    if not b["red"] and b["w"] >= 0.55 * tw:
        return "精英"
    return ""


def boss_info(stage):
    """BOSS-level enemy names of a stage and their stats (data/rogue_stages.json)."""
    try:
        import arkinfo
        bd = arkinfo._battle_data()
    except Exception:
        return [], {}
    st = bd["stages"].get(stage or "", {})
    en = bd["enemies"]
    names = []
    for g, d in st.get("groups", {}).items():
        if g.startswith(("shsdgo", "rand:")):
            continue
        for nm in d:
            if en.get(nm, {}).get("lv") == "BOSS" and nm not in names:
                names.append(nm)
    return names, {nm: en.get(nm, {}) for nm in names}


def route_dist(m):
    """Steps left to the protect point (蓝) for every tile on a walking route (smallest over routes)."""
    key = "dist" + m["level"]
    if key not in _TILE_CACHE:
        d = {}
        for rt in m["routes"]:
            if rt["mode"] != "WALK":
                continue
            for k, cell in enumerate(reversed(rt["cells"])):
                d[tuple(cell)] = min(d.get(tuple(cell), 99), k)
        _TILE_CACHE[key] = d
    return _TILE_CACHE[key]


def field_map(m, units, enemies, summons=()):
    """Text picture of the field now: terrain + our units (召 = a summon) + enemies with a visible HP bar."""
    H, W = m["h"], m["w"]
    our = {(r, c): (ready, n) for r, c, n, ready in units}
    foe = {}
    for t, b in enemies:
        if t:
            k = {"BOSS": "王", "精英": "精"}.get(b.get("kind", ""), "敌")
            if foe.get(t) != "王":
                foe[t] = k if foe.get(t) in (None, "敌") or k == "王" else foe[t]
    if not our and not foe:
        return []
    rows = []
    for r in range(H - 1, -1, -1):
        s = ""
        for c in range(W):
            if (r, c) in foe:
                s += foe[(r, c)]
            elif (r, c) in our:
                s += "召" if (r, c) in summons else ("技" if our[(r, c)][0] else "我")
            else:
                s += m["grid"][H - 1 - r][c]
        rows.append(f"   行{r:<2d} {s}")
    return ([f"战场实况(行0在最下): 我=我方单位 技=我方技能就绪 召=召唤物 敌=露出血条的敌人 王=BOSS 精=精英/大型 | 其余同 battlemap(近/高=空位)",
             "        " + _colhead(W)] + rows)


def field_table(st):
    """`field`: every unit on the field, one per line — operators (name, facing + how it was read, skill state),
    summons (whose), units of unknown identity — from a battle_state() snapshot."""
    if not st.get("in_battle"):
        return ["不在战斗中(没有部署栏/场上单位/击杀数)"]
    if st.get("panel") and not any(c.get("raised") for c in st.get("bar", [])):
        return [f"选中了一个单位({st.get('panel_name') or '?'}), 镜头拉近, 格子暂时对不上: 点空白处关面板后再 field"]
    ops, summ, unk = [], [], []
    for u in st.get("units", []):
        tile = f"{u['r']},{u['c']}"
        face = f"朝{u['facing']}({u['facing_src']}){'' if u.get('sure') else '?'}" if u.get("facing") else "朝向?"
        skill = {"技能中": f"技能中{' 剩约' + str(int(u['skill_fill'] * 100)) + '%' if u.get('skill_fill') else ''}",
                 "就绪": "技能可开", "充能": f"充能{' ' + str(int(u['skill_fill'] * 100)) + '%' if u.get('skill_fill') else ''}"}.get(u.get("skill"), "")
        if u.get("summon"):
            summ.append(f"召唤物 {tile} {u['summon']}" + (f"({u['owner']}的)" if u.get("owner") else "")
                        + ("(没有卡离开部署栏: 技能/天赋生成)" if u["summon"] == "召唤物" else "")
                        + (f" {face}" if u.get("facing_src") == "箭头" else ""))
        elif u.get("name") and not u["name"].startswith("身份不明"):
            ops.append(f"干员   {tile} {u['name']} {face}" + (f" {skill}" if skill else "") + (" (技能可开)" if u.get("ready") and u.get("skill") != "就绪" else "")
                       + (" (浮空中: 被自己的技能抬离格子, 仍算在这一格)" if u.get("air") else "")
                       + (" (这一帧没看到, 但卡片没回部署栏 → 仍在场: 特效挡住 / 正在起飞落地)" if u.get("unseen") else ""))
        else:
            unk.append(f"未认名 {tile} {face}" + (f" {skill}" if skill else "") + "  (干员, 名字没对上: 部署时卡片没认出 / 开始读之前就在场)"
                       + (" (浮空中)" if u.get("air") else "") + (" (这一帧没看到, 卡片没回部署栏 → 仍在场)" if u.get("unseen") else ""))
    head = (f"场上(关卡={st.get('stage') or '?'}, 行,列 行0在最下): 干员{len(ops) + len(unk)}个 召唤物{len(summ)}个"
            + (f" | 击杀={st['kills']}" if st.get("kills") else "") + (f" 费用={st['cost']}" if st.get("cost") else "")
            + (f" 生命={st['life']}" if st.get("life") else "") + (" | 暂停中" if st.get("paused") else "")
            + (" | 侧视镜头(拿起了卡片), 朝向/技能这次不读" if st.get("side") else "")
            + (f" | 费用(含小数)={st['cost_x']:.2f}" if st.get("cost_x") is not None else ""))
    bar = " ".join(f"{c['name'] or c.get('token') or '?'}[{ROLE_CN.get(c['role'], c['role'])}{' ' + str(c['cost']) + '费' if c.get('cost') else ''}"
                   f"{' ' + c['state'] if c.get('state') else ''}{' 拿起' if c.get('raised') else ''}]" for c in st.get("bar", []))
    ev = st.get("skill_events") or []
    ck = st.get("clock") or {}
    if ck.get("dp") is not None:
        import arkclock
        head2 = [arkclock.line(ck)]
        tml = arkclock.timer_line(ck)
        if tml:
            head2.append(tml)
        evs = arkclock.event_lines(ck)
        if evs:
            head2.append("费用变动: " + " | ".join(evs))
        tl = [x for x in (st.get("timeline") or []) if not x["kind"].startswith("召唤物")]
        if tl:
            head2.append("时间线(费用计时, 按先后; a~b = 发生在这两次读屏之间):")
            head2.extend("  " + ln for ln in arkclock.timeline_lines(tl, 30))
    else:
        head2 = []
    return ([head] + head2 + ops + unk + summ + ([f"部署栏: {bar}"] if bar else [])
            + ([f"本场开过技能: " + " ".join(f"{v['r']},{v['c']}{'=' + v['name'] if v.get('name') else ''}{'(手动)' if v.get('manual') else ''}" for v in ev[-12:])] if ev else []))


_OPSK = None
_SKILL_SEEN = None
SKILL_SEEN = os.path.expanduser("~/.arkfast/cache/op_skill_seen.json")
SP_FULL = 0.88                         # how full the green bar reads when the skill is ready (0.85-0.9 measured)


def op_skill_table():
    """data/op_skills.json: {operator: [{n, i, rec, trig, kind, cost[2], init[2], dur[2], desc}]} (level 7, mastery 3)."""
    global _OPSK
    if _OPSK is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "op_skills.json"), encoding="utf-8") as f:
                _OPSK = json.load(f)
        except (OSError, ValueError):
            _OPSK = {}
    return _OPSK


def _skill_mem(e):
    """Only panels seen in this battle may identify the equipped slot."""
    attr = "_panel_skills_live" if getattr(e, "frozen", None) is None else "_panel_skills_offline"
    seq = _stage_seq(e)
    record = getattr(e, attr, None)
    if record is None or record[0] != seq:
        record = (seq, {})
        setattr(e, attr, record)
    return record[1]


def panel_skill_title(name, texts):
    """Resolve the panel title only against this operator's skills, rejecting ambiguous OCR."""
    from difflib import SequenceMatcher
    names = [r["n"] for r in op_skill_table().get(name, [])]
    exact = {t for t in texts if t in names}
    if exact:
        return next(iter(exact)) if len(exact) == 1 else None
    plausible = set()
    for t in texts:
        if not t or len(t) < 4:
            continue
        scores = sorted(((SequenceMatcher(None, n, t).ratio(), n) for n in names), reverse=True)
        if scores and scores[0][0] >= .78 and (len(scores) == 1 or scores[0][0] - scores[1][0] >= .16):
            plausible.add(scores[0][1])
    return next(iter(plausible)) if len(plausible) == 1 else None


def note_skill(e, name, skill, recover=None, trigger=None, dur=None, sp=None):
    import time
    snap = panel_skill_title(name, [skill])
    if not snap:
        return None
    mem = _skill_mem(e)
    old = mem.get(name) or {}
    same = old.get("skill") == (snap or skill)
    new = {"skill": snap or skill, "rec": recover or (old.get("rec") if same else None),
           "trig": trigger or (old.get("trig") if same else None), "dur": dur if dur else (old.get("dur") if same else None),
           "sp": sp if sp else (old.get("sp") if same else None), "t": round(time.time())}
    mem[name] = new
    return new


def skill_info(e, name):
    """What is known about the skill `name` carries -> None (operator not in the table and never seen) or
    {"known": bool, "name", "i", "rec", "trig", "kind", "cost": [lo, hi], "init": [lo, hi], "dur", "exact_cost": bool,
     "cands": [names]} — known=False: never seen on a panel, only the candidates are given."""
    if not name:
        return None
    rows = op_skill_table().get(name) or []
    mem = _skill_mem(e).get(name)
    if not mem:
        return {"known": False, "cands": [r["n"] for r in rows]} if rows else None
    row = next((r for r in rows if r["n"] == mem["skill"]), None)
    cost = [mem["sp"], mem["sp"]] if mem.get("sp") else (sorted(row["cost"]) if row else None)
    return {"known": True, "name": mem["skill"], "i": row["i"] if row else None,
            "rec": (mem.get("rec") or (row["rec"] if row else None)),
            "trig": (mem.get("trig") or "").replace("触发", "") or (row["trig"] if row else None),
            "kind": row["kind"] if row else None, "cost": cost, "exact_cost": bool(mem.get("sp")),
            "init": sorted(row["init"]) if row else None,
            "dur": mem.get("dur") or (max(row["dur"]) if row and max(row["dur"]) > 0 else None), "cands": [r["n"] for r in rows]}


def op_skill_rows(e, units):
    """Per operator on the field (summons left out): the skill, the state of its bar, estimates, activations."""
    tr = track(e) or {}
    sk, summ = tr.get("skill", {}), tr.get("summon", {})
    rng = lambda a, b: f"{a}" if a == b else f"{a}~{b}"
    rows = []
    for r, c, n, _ in units:
        if (r, c) in summ or not n or (r, c) in (tr.get("moved") or {}):
            continue
        info = skill_info(e, n)
        if info is None:
            continue
        s = sk.get((r, c)) or {}
        evs = [v for v in tr.get("skill_events", []) if tuple(v["tile"]) == (r, c)]
        row = {"r": r, "c": c, "name": n, "info": info, "state": s.get("state"), "fill": s.get("fill"), "count": len(evs),
               "times": [v.get("gt") for v in evs], "eta": None, "left": None}
        if info["known"]:
            fill = s.get("fill")
            if s.get("state") == "充能" and fill is not None and info["rec"] == "自动回复" and info.get("cost"):
                frac = min(1.0, fill / SP_FULL)
                row["eta"] = [int(round((1 - frac) * info["cost"][0])), int(round((1 - frac) * info["cost"][1]))]
            if s.get("state") == "技能中" and fill is not None and info.get("kind") == "持续" and info.get("dur"):
                row["left"] = int(round(min(1.0, fill / SP_FULL) * info["dur"]))
            num = []
            if info.get("cost"):
                num.append(f"技力{rng(*info['cost'])}" + ("" if info["exact_cost"] or info["cost"][0] == info["cost"][1] else "(7级~专三)"))
            if info.get("dur"):
                num.append(f"持续{info['dur']}秒")
            elif info.get("kind") == "弹药":
                num.append("弹药型(打完为止)")
            head = (f"「{info['name']}」" + (f"S{info['i']}" if info.get("i") else "") + " "
                    + "·".join(x for x in (info.get("trig"), info.get("rec")) if x) + (" " + " ".join(num) if num else ""))
        else:
            head = "带哪个技能还没见过(" + " / ".join(info["cands"]) + "; 点一下她或她的卡, 面板上会写, 之后就记住)"
        st = s.get("state")
        now_txt = ("" if not st else
                   " | 现在=" + (f"充能{int(min(1.0, (s.get('fill') or 0) / SP_FULL) * 100)}%"
                               + (f"(约还要{rng(*sorted(row['eta']))}秒可开, 按每秒1点技力算)" if row["eta"] is not None else "") if st == "充能"
                               else "就绪(可开)" if st == "就绪"
                               else "技能中" + (f"(约还剩{row['left']}秒)" if row["left"] is not None
                                             else f"(剩约{int((s.get('fill') or 0) * 100)}%)" if s.get("fill") is not None else "")))
        cnt = f" | 本场开过{len(evs)}次" + ("(" + " ".join(_mmss(v.get("gt")) for v in evs if v.get("gt") is not None) + ")"
                                         if any(v.get("gt") is not None for v in evs) else "") if evs else ""
        row["text"] = f"{r},{c}={n} {head}{now_txt}{cnt}"
        rows.append(row)
    return rows


def _mmss(t):
    return f"{int(t // 60)}:{int(t % 60):02d}" if t is not None else "?"


def skill_lines(e, units):
    """Which operators have their skill running (orange bar under the HP bar) and which switched it on lately."""
    import time
    tr = track(e) or {}
    sk = tr.get("skill", {})
    on = []
    for r, c, n, _ in units:
        s = sk.get((r, c))
        if s and s["state"] == "技能中":
            on.append(f"{r},{c}{'=' + n if n else ''}" + (f"(剩约{int(s['fill'] * 100)}%)" if s.get("fill") else ""))
    out = []
    try:                                                 # which skill each operator carries, its numbers, the state now
        rows = op_skill_rows(e, units)
        if rows:
            out.append("干员技能(带的是哪个技能: 仅按本场已核实的面板; 技力/时长来自面板或游戏数据; 估计的秒数是战斗时间): "
                       + " || ".join(x["text"] for x in rows))
    except Exception as ex:
        out.append(f"(干员技能出错: {type(ex).__name__}: {ex})")
    if on:
        out.append("技能中(干员血条下的技力条变橙=技能在放, 百分比=剩余时间/弹药): " + " ".join(on))
    now = _now(e)
    ev = [v for v in tr.get("skill_events", []) if now - v["t"] <= 20]
    if ev:
        out.append("刚开了技能(绿/就绪→橙): " + " ".join(
            f"{v['tile'][0]},{v['tile'][1]}{'=' + v['name'] if v['name'] else ''}({'手动, 之前亮过可开' if v['manual'] else '自动或没看到可开'}, {int(now - v['t'])}秒前)"
            for v in ev))
    # the user's own taps (arktouch): which of those skills were pressed by hand, and presses still waiting for the bar
    pr = [p for p in (tr.get("press") or []) if now - p["t"] <= 20]
    if pr:
        def who(p):
            t = p["tile"]
            return (f"{t[0]},{t[1]}" + (f"={tr['tiles'][t]}" if tr.get("tiles", {}).get(t) else "")) if t else "?(没看到选的是谁)"
        out.append("触摸记录(用户亲手点的 干员→技能键): " + " | ".join(
            who(p) + " " + ("技力条已确认" if p["used"] == "事件" else "只有点按, 没读到技力条" if p["used"] == "事件(仅点按)"
                            else "等技力条确认" if p["used"] is None else "不算: " + p["used"]) + f"({int(now - p['t'])}秒前)" for p in pr))
    rps = [rp for rp in (tr.get("retreat_press") or []) if now - rp["t"] <= 20]
    if rps:
        out.append("触摸记录(用户亲手点的 干员→撤退键): " + " | ".join(
            (f"{rp['tile'][0]},{rp['tile'][1]}" + (f"={rp['name']}" if rp.get("name") else "") if rp["tile"] else "?")
            + " " + (rp.get("result") or "待定") + f"({int(now - rp['t'])}秒前)" for rp in rps))
    return out


def _unit_kinds(e, units):
    """[(r, c, name, kind)] for the cost clock's timeline: kind = 干员 / 召唤物 (skill, talent) / 部署栏召唤物."""
    summ = (track(e) or {}).get("summon", {})
    out = []
    for r, c, n, _ in units:
        s = summ.get((r, c))
        out.append((r, c, n or (s[0] if s else None), "干员" if not s else ("部署栏召唤物" if s[2] == "部署栏" else "召唤物")))
    return out


def _timer_of(e):
    import arkclock
    ck = arkclock.clock_of(e)
    return getattr(ck, "timer", None) if ck is not None else None


def _press_peek(tr, t, now, since=None):
    """A skill-button press of the user (arktouch) on tile t that nothing has accounted for yet, made in the 20 s
    before `now` (8 s when the press does not say which unit) -> the press or None.  (tile None = the HUD showed a unit selected, the tap that chose it was not seen.)"""
    for p in reversed(tr.get("press") or []):
        if p["used"] is None and p["tile"] in (t, None) and now - (20.0 if p["tile"] == t else 8.0) <= p["t"] <= now + 0.3 \
                and (since is None or p["t"] >= since - 0.5):
            return p
    return None


def _press_settle(e, tr, sk, known, now, gt, n_ev0):
    """Put the user's skill-button presses together with what the SP bars showed in this read:
      press + the bar changed (orange / points fell back)  -> the event carries the tap: touch_t, gt_touch, conf 点按+技力条
      press, the unit readable afterwards, bar unchanged   -> nothing happened (the skill was not ready): dropped
      press, the unit not readable for 4 s                 -> an event of its own, conf 仅点按: only when the panel
                                                              went away right after the tap (HUD buttons), or — where
                                                              that was not watched — the skill had been seen ready
    A later bar reading of a 仅点按 event upgrades it instead of adding a second event."""
    import arkclock
    evs = tr.setdefault("skill_events", [])
    tm = _timer_of(e)
    for ev in list(evs[n_ev0:]):
        p = _press_peek(tr, ev["tile"], ev["t"])
        if p is not None:
            p["used"] = "事件"
            ev["touch_t"], ev["manual"], ev["conf"] = p["t"], True, "点按+技力条"
            ev["why"] = ((ev["why"] + "; ") if ev.get("why") else "") + "触摸记录: 点了干员再点技能键"
            gtt = arkclock.clock_at(e, p["t"])
            if gtt is not None:
                ev["gt_touch"] = gtt
                if ev.get("gt_est") is None and (ev.get("gt") is None or gtt <= ev["gt"] + 1.0) \
                        and (ev.get("gt_lo") is None or gtt >= ev["gt_lo"] - 1.0):
                    ev["gt_est"] = gtt
        old = next((o for o in reversed(evs[:n_ev0]) if o.get("conf") == "仅点按" and o["tile"] == ev["tile"]
                    and 0 <= ev["t"] - o["t"] <= 40), None)
        if old is not None and p is None:
            # the bar was finally read for a skill already booked from the tap alone: one event, not two
            keep = {k: old[k] for k in ("t", "touch_t", "gt_touch", "gt_est") if old.get(k) is not None}
            old.update(ev)
            old.update(keep)
            old["manual"], old["conf"] = True, "点按+技力条"
            old["why"] = "触摸记录: 点了干员再点技能键; 技力条稍后才读到"
            evs.remove(ev)
            for s in sk.values():
                if s.get("ev") is ev:
                    s["ev"] = old
    for rp in tr.get("retreat_press") or []:
        if rp.get("result") is not None:
            continue
        if "gt_touch" not in rp:
            rp["gt_touch"] = arkclock.clock_at(e, rp["t"])
        tile, age = rp["tile"], now - rp["t"]
        if tile is None:
            rp["result"] = "不知道点的是谁" if age > 6.0 else None
        elif tile not in (tr.get("tiles") or {}):
            rp["result"] = "离场"                          # the tile is empty now: the retreat went through
        elif age >= 1.5 and (tm.closed_after(rp["t"]) if tm is not None else None) is False:
            rp["result"] = "没生效(面板还开着)"
        elif age > 8.0:
            rp["result"] = "没生效(干员还在场)"
    for p in tr.get("press") or []:
        if p["used"] is not None:
            continue
        age = now - p["t"]
        tile = p["tile"]
        tagged_summon = tile is not None and tile in (tr.get("summon") or {})
        s = sk.get(tile) if tile is not None else None
        late = next((o for o in reversed(evs) if o["tile"] == tile and o.get("touch_t") is None
                     and -1.5 <= o["t"] - p["t"] <= 12.0), None) if tile is not None else None
        if late is not None:
            # the bar was read first and the tap handed in a moment later (time stamps a second apart at most)
            p["used"] = "事件"
            late["touch_t"], late["manual"], late["conf"] = p["t"], True, "点按+技力条"
            late["why"] = ((late["why"] + "; ") if late.get("why") else "") + "触摸记录: 点了干员再点技能键"
            gtt = arkclock.clock_at(e, p["t"])
            if gtt is not None:
                late["gt_touch"] = gtt
            continue
        if s is not None and s.get("seen_t") == now:
            if s.get("state") == "技能中":
                if p.get("pre") == "技能中":
                    p["used"] = "按的时候技能已经在放"
                elif s.get("ev") is None and s.get("cand") is None and age >= 0.3:
                    ev = {"t": p["t"], "tile": tile, "name": known.get(tile) or p.get("name"), "manual": True, "kind": "持续",
                          "touch_t": p["t"], "conf": "点按+技力条", "why": "触摸记录: 点了干员再点技能键; 之后技力条是橙的"}
                    gtt = arkclock.clock_at(e, p["t"])
                    ev["gt_lo"], ev["gt"] = (s.get("gt_last"), gt) if gtt is None else (gtt, gtt)
                    if gtt is not None:
                        ev["gt_touch"] = ev["gt_est"] = gtt
                    evs.append(ev)
                    s["ev"], s["hist"], s["ready_seen"] = ev, [], False
                    p["used"] = "事件"
            elif age >= 1.2:
                p["clear"] = p.get("clear", 0) + 1         # read well after the tap and the bar says nothing happened
                if p["clear"] >= 2 and s.get("low") is None:
                    p["used"] = "没生效: 技力条没变(技能还没好?)"
        elif age > 4.0:
            closed = tm.closed_after(p["t"]) if tm is not None else None
            ready = p.get("pre") == "就绪" or p.get("pre_ready") or (p.get("pre_fill") or 0) >= 0.9
            if tagged_summon and closed is not True:
                p["used"] = "跟踪里这一格是召唤物, 也没看到面板关闭"
            elif tile is not None and (closed is True or (closed is None and ready)):
                gtt = arkclock.clock_at(e, p["t"])
                ev = {"t": p["t"], "tile": tile, "name": known.get(tile) or p.get("name"), "manual": True, "kind": "点按",
                      "touch_t": p["t"], "conf": "仅点按",
                      "why": "触摸记录: 点了干员再点技能键" + (", 面板随即关闭" if closed else ", 之前技能是就绪的")
                             + "; 之后没读到技力条(干员被挡住 / 浮空 / 战斗结束)"
                             + ("; 跟踪里这一格标成了召唤物, 但召唤物没有技能键可点: 多半是干员" if tagged_summon else "")}
                if gtt is not None:
                    ev["gt_lo"] = ev["gt"] = ev["gt_touch"] = ev["gt_est"] = gtt
                elif gt is not None:
                    ev["gt_lo"], ev["gt"] = (s or {}).get("gt_last"), gt
                evs.append(ev)
                p["used"] = "事件(仅点按)"
            elif closed is False:
                p["used"] = "面板没关: 技能没开出来"
            elif age > 20.0:
                p["used"] = "没有画面可核对"


def touch_flush(e):
    """Take in the user's touches made since the last field reading (the battle may be over: no more field readings
    will come) and settle the skill-button presses with what is known.  -> the tracker or None.  Read-only."""
    tr = track(e)
    if not tr:
        return None
    try:
        _, m = _stage_map(e)
    except BattleFail:
        m = None
    now = _now(e)
    try:
        import arktouch
        arktouch.interpret(e, tr, m, now, tile_xy, getattr(_timer_of(e), "sel_at", None),
                           (lambda x, y: side_tile_at(m, x, y)) if m is not None else None)
        drag_faces(tr, now)
        evs = tr.setdefault("skill_events", [])
        _press_settle(e, tr, tr.setdefault("skill", {}), tr.get("tiles") or {}, now, _clock_gt(e, now), len(evs))
    except Exception:
        pass
    return tr


def _note_left(e, tr, tile, g, role, now):
    """An operator's card is back in the bar: it left the field (retreat or fallen — left_rows tells which)."""
    try:
        import arkclock
        ck = arkclock.clock_of(e)
        cost = (ck.last or {}).get("cost") if ck is not None else None
    except Exception:
        cost = None
    tr.setdefault("left_events", []).append({"t": now, "gt": _clock_gt(e, now), "tile": tile, "name": g.get("name"),
                                             "role": role, "cost": cost})


def left_rows(e, tr):
    """Who left the field in this battle and how: [{t, gt, r, c, name, role, how, refund, by}].
    how = 撤退 (the cost jumped by a refund on that read and / or the user pressed the retreat button on that tile),
    倒下 (no refund and no press: fell, or was taken off the field by an enemy), 分不清 (the cost was at the cap, so
    a refund could not show, and nobody pressed retreat)."""
    if not tr:
        return []
    try:
        import arkclock
        ck = arkclock.clock_of(e)
        evs = [v for v in (ck.events if ck is not None else []) if v["kind"] == "返还"]
    except Exception:
        evs = []
    out = []
    for v in (tr.get("left_events") or [])[-12:]:
        press = next((rp for rp in (tr.get("retreat_press") or []) if rp.get("result") == "离场" and rp.get("tile") == v["tile"]
                      and abs(rp["t"] - v["t"]) < 12), None)
        ref = next((x for x in evs if abs(x["wall"] - v["t"]) < 4.5), None)
        if press or ref:
            how = "撤退"
        elif v.get("cost") is not None and v["cost"] >= 97:
            how = "分不清"
        else:
            how = "倒下"
        out.append({"t": v["t"], "gt": v.get("gt"), "r": v["tile"][0] if v["tile"] else None, "c": v["tile"][1] if v["tile"] else None,
                    "name": v.get("name"), "role": v.get("role"), "how": how, "refund": ref["amount"] if ref else None,
                    "by": "用户点了撤退键" if press else None})
    return out


def left_line(e, tr):
    """The `see` line for left_rows (None when nobody left)."""
    import arkclock
    rows = left_rows(e, tr)
    if not rows:
        return None
    def one(v):
        who = (f"{v['r']},{v['c']}" if v["r"] is not None else "?") + "=" + (v["name"] or f"?({ROLE_CN.get(v['role'], v['role'] or '?')})")
        if v["how"] == "撤退":
            why = "; ".join(x for x in (v["by"], f"费用返还≈{v['refund']:.0f}" if v["refund"] else None) if x)
            how = f"撤退({why})"
        elif v["how"] == "倒下":
            how = "倒下(卡回到部署栏, 没有费用返还, 也没有撤退键记录)"
        else:
            how = "撤退还是倒下分不清(当时费用已满, 返还看不出来)"
        return (arkclock.mmss(v["gt"]) + " " if v.get("gt") is not None else "") + who + " " + how
    return "离场记录(干员的卡回到部署栏; 时间=战斗时间): " + " | ".join(one(v) for v in rows[-6:])


def _name_by_cost(e, cards):
    """A card whose face was not recognised on this read (greyed out while it cannot be paid for) but whose class and
    cost are those of exactly one card named earlier in this battle, which is neither in the bar now nor on the
    field: that card.  (Live 11-13 未来见闻: 褐果 read "?" on the very read 凯尔希·思衡托 left the bar, two medic names
    were missing and her tile was named 褐果.)"""
    seq = _stage_seq(e)
    memo = getattr(e, "_cost_names", None)
    if memo is None or memo[0] != seq:
        memo = e._cost_names = (seq, {})
    mem = memo[1]
    here = {k["name"] for k in cards if k["name"]}
    for k in cards:
        if k["name"] and k["role"] != "Drone" and k["cost"] is not None and k["state"] != "冷却":
            mem[k["name"]] = (k["role"], k["cost"])
    tr = track(e) or {}
    out_there = {n for n in (tr.get("tiles") or {}).values() if n} | {g["name"] for g in (tr.get("gone") or {}).values()
                                                                    if g.get("name") and not g.get("back")}
    for k in cards:
        if k["name"] is None and k["role"] != "Drone" and k["cost"] is not None and k["state"] != "冷却":
            c = [n for n, rc in mem.items() if rc == (k["role"], k["cost"]) and n not in here and n not in out_there]
            if len(c) == 1:
                k["name"], k["name_src"] = c[0], "费用"
                here.add(c[0])


def retreat_rows(tr):
    """The user's retreat-button presses (arktouch): [{t, gt_touch, r, c, name, result}], result 离场 / 待定 / 没生效…"""
    return [{"t": rp["t"], "gt_touch": rp.get("gt_touch"), "r": rp["tile"][0] if rp["tile"] else None,
             "c": rp["tile"][1] if rp["tile"] else None, "name": rp.get("name"), "result": rp.get("result") or "待定"}
            for rp in (tr.get("retreat_press") or [])[-20:]]


def skill_event_rows(tr):
    """tr["skill_events"] in the shape `battlestate` gives them."""
    return [{"t": v["t"], "gt": v.get("gt"), "gt_lo": v.get("gt_lo"), "gt_est": v.get("gt_est"),
             "r": v["tile"][0], "c": v["tile"][1], "name": v["name"] or (tr.get("tiles") or {}).get(v["tile"]),
             "manual": v["manual"], "kind": v.get("kind") or "持续", "t_end": v.get("t_end"),
             "gt_end": v.get("gt_end"), "gt_end_lo": v.get("gt_end_lo"), "dur": v.get("dur"),
             "fill0": v.get("fill0"), "why": v.get("why"), "touch_t": v.get("touch_t"),
             "gt_touch": v.get("gt_touch"), "conf": v.get("conf") or "技力条"} for v in tr.get("skill_events", [])]


def _clock_gt(e, now):
    """The cost clock's game time for the frame being read (None if the clock was not fed for this frame)."""
    import arkclock
    ck = arkclock.clock_of(e)
    if ck is None or ck.t_wall is None or abs(ck.t_wall - now) > 2.0 or ck.last is None:
        return None
    return round(ck.T, 2)



def battle_state(e, frame, r=None, fast=False):
    """Read-only snapshot for the touch recorder (`battlestate`, one JSON line): HUD (ROI OCR only), deploy bar with
    the picked-up card, the unit panel (open? whose? where are its skill / retreat buttons), field units with tile,
    name, facing and summon tag (this also feeds the shared field tracking, like `cards`)."""
    import time
    memo = getattr(e, "_bs_ocr_memo", None)
    if memo is None:
        memo = e._bs_ocr_memo = {}

    def ocr_at(img, roi):
        # the same pixels read the same: HUD numbers and card costs stand still for many reads in a row
        if not hasattr(e, "ocr_line"):
            return ""
        x, y, w, h = (int(v) for v in roi)
        k = (x, y, w, h, img[max(0, y):y + h, max(0, x):x + w].tobytes())
        if k not in memo:
            if len(memo) > 400:
                memo.clear()
            memo[k] = e.ocr_line(img, roi) or ""
        return memo[k]

    ocr = lambda roi: ocr_at(frame, roi)
    fix = lambda s: re.sub(r"[OoD]", "0", s)

    def num(roi, pat):
        mm = re.search(pat, fix(ocr(roi)))
        return mm.group(0) if mm else None

    import arkclock
    st = {"t": arkclock.now(e), "kills": arkclock.kills_fix(e, num((500, 5, 160, 50), r"\d+/\d+")), "life": num((720, 10, 80, 40), r"\d+"),
          "cost": num((1190, 495, 90, 40), r"\d+")}
    try:
        btn_speed, btn_pause = arkclock.hud_buttons(frame)   # the icons themselves (user 11-13: 内置计时器)
    except Exception:
        btn_speed, btn_pause = "?", "?"
    if btn_speed in ("1X", "2X"):
        st["speed"] = btn_speed
    elif btn_speed == "none":
        st["speed"] = None                                # greyed (>>>): bullet time; the label is not shown
    else:
        sp = re.search(r"[12]\s*[Xx×]", ocr((1066, 22, 66, 44)))
        st["speed"] = sp.group(0)[0] + "X" if sp else None
    # fast (for polling several times a second): the cost having moved since the last read means the game runs,
    # so the two pause-banner reads over the animated battlefield are skipped (a pause shows one read later)
    frac_now, frac_why = arkclock.cost_bar(frame)
    # the cost with the bar under the number as its fraction (user 11-12: 「费用最好能识别小数点，通过费用下面的那个条」);
    # the clock has used it since round 10 (clock.dp) — here it is as plain fields of the snapshot too
    st["cost_frac"] = round(frac_now, 2) if frac_now is not None else None
    st["cost_x"] = (round(int(st["cost"]) + frac_now, 2) if frac_now is not None else float(st["cost"]) if frac_why == "max" else None) \
        if st["cost"] else None
    d_now = (st["cost"], round(frac_now, 3) if frac_now is not None else None)
    d_key = "_bs_d" if getattr(e, "frozen", None) is None else "_bs_d_offline"
    moving = fast and d_now[1] is not None and getattr(e, d_key, None) not in (None, d_now) and getattr(e, d_key)[1] is not None
    setattr(e, d_key, d_now)
    if btn_pause in ("run", "play"):
        st["paused"] = btn_pause == "play"                # the pause button shows ▶ while paused, II while running
    elif moving:
        st["paused"] = False
    else:
        pause_txt = ocr((500, 365, 280, 40)) + " " + ocr((470, 290, 340, 80))
        st["paused"] = "暂停" in pause_txt or "PAUSE" in pause_txt.upper()
    st["fast"] = bool(fast)
    cards = bar_info(e, frame, int(st["cost"]) if st["cost"] else None, ocr_at if hasattr(e, "ocr_line") else None)
    st["bar"] = [{"name": k["name"], "role": k["role"], "cost": k["cost"], "state": k["state"], "x": k["x"], "y": k["y"],
                  "raised": k["card"]["iy"] <= 590, "token": k.get("token"), "owner": k.get("owner"), "uses": k.get("uses")}
                 for k in cards]
    unit_p = unit_panel(e, frame)                         # the retreat ✕ of a selected field unit (no OCR needed)
    panel_txt = "" if (unit_p or fast) else ocr((20, 200, 400, 140))   # (fast: the ✕ / panel icons decide alone)
    st["panel"] = bool(unit_p) or bool(getattr(e, "bar_junk", None)) or bool(re.search(r"攻击|防御|阻挡|法抗", panel_txt))
    st["panel_name"] = (ocr((10, 165, 250, 55)).strip() or None) if st["panel"] else None
    st["buttons"] = {}
    if st["panel"] and not any(c["raised"] for c in st["bar"]):
        p = unit_p                                        # a field unit selected: retreat ✕ + skill bar at a fixed offset
        if p:
            st["buttons"] = {"retreat": list(p["retreat"]), "skill": list(p["skill"]["xy"])}
            st["panel_skill"] = {"ready": p["skill"]["ready"], "state": p["skill"]["state"], "sp": p["skill"]["sp"]}
    try:
        stage, m = _stage_map(e)
    except BattleFail:
        stage, m = None, None
    st["stage"] = stage
    st["units"] = []
    st["side"] = False
    units_read = False
    # the cost clock first (game seconds = cost now - cost at the start + cost spent): the field reading below
    # stamps what it sees (a skill switched on, a unit arriving) with this frame's clock
    st["clock"] = None
    unit_open = st["panel"] and not any(c["raised"] for c in st["bar"])
    if st["cost"] and (st["bar"] or st["kills"]):
        try:
            st["clock"] = arkclock.observe(e, frame, int(st["cost"]), None if unit_open else st["bar"], paused=st["paused"],
                                           speed=st["speed"], units=None, kills=st["kills"], stage=stage, seq=_stage_seq(e), t=st["t"])
        except Exception as ex:                           # the clock must never cost a battle reading
            st["clock"] = {"error": f"{type(ex).__name__}: {ex}"}
    if m is not None and not (st["panel"] and not any(c["raised"] for c in st["bar"])):
        units = field_units(e, frame, m, [k["name"] for k in cards if k["name"]], [(k["name"], k["role"]) for k in cards])
        units_read = units is not None and not getattr(e, "field_mismatch", False)
        units = units or []
        tr = track(e) or {}
        st["side"] = bool(getattr(e, "field_side", False))
        for rr, cc, n, ready in units:
            gh = tr.get("ghost", {}).get((rr, cc))
            f = facing_of(tr.get("face", {}).get((rr, cc)) or (gh or {}).get("face"))
            s = tr.get("summon", {}).get((rr, cc))
            k = tr.get("skill", {}).get((rr, cc)) or {}
            st["units"].append({"r": rr, "c": cc, "name": n, "ready": bool(ready),
                                "air": (rr, cc) in tr.get("air", {}) and gh is None, "unseen": gh is not None,
                                "facing": f[0] if f else None, "facing_src": f[1] if f else None, "sure": bool(f and f[2]),
                                "summon": (s[0] or ("部署栏召唤物" if s[2] == "部署栏" else "召唤物")) if s else None,
                                "owner": s[1] if s else None,
                                "skill": k.get("state"), "skill_fill": round(k["fill"], 2) if k.get("fill") is not None else None,
                                "role": tr.get("role_of", {}).get((rr, cc))})
            try:
                si = skill_info(e, n) if n and not s else None
                if si:
                    st["units"][-1]["skill_info"] = {kk: si.get(kk) for kk in ("known", "name", "i", "rec", "trig", "kind", "cost", "exact_cost", "dur", "cands")}
            except Exception:
                pass
            dg = (tr.get("face", {}).get((rr, cc)) or {}).get("drag")
            if dg:                                           # the user's own swipe when placing it
                st["units"][-1]["facing_drag"] = {"dir": dg["dir"], "dx": dg["dx"], "dy": dg["dy"], "t": dg["t"]}
            aq = (tr.get("ask") or {}).get((rr, cc))
            if aq and not (f and f[2]):                      # only while the facing is still unsure
                st["units"][-1]["facing_ask"] = aq["path"]
            mv = (tr.get("moved") or {}).get((rr, cc))
            if mv:                                           # an operator's skill carried her here (name stays None)
                st["units"][-1]["moved"] = mv["name"]
                st["units"][-1]["moved_from"] = list(mv["home"])
    if is_duel(e):
        tm = duel_timer(e, frame)
        dd = _duel_store(e)
        st["life"] = None                                # (no life counter in a duel: the box read there is the countdown's edge)
        st["duel"] = {"timer": tm[0] if tm else None, "left_s": tm[1] if tm else None,
                      "prep": _duel_recent(e, _now(e), 0.5), "chosen": dd.get("chosen"), "removed": dd.get("removed")}
    st["in_battle"] = bool(st["bar"] or st["units"] or st["kills"])
    try:
        if st["clock"] and "error" not in st["clock"]:
            st["leak_events"] = [{"t": v["wall"], "gt": v["T"], "from": v["from"], "to": v["to"], "sure": v["sure"]}
                                 for v in arkclock.note_life(e, st["life"])]
        st["left_events"] = left_rows(e, track(e))
    except Exception as ex:                              # never lose a battle reading over the logs
        st["log_error"] = f"{type(ex).__name__}: {ex}"
    if unit_p and unit_open and st["clock"] and "error" not in st["clock"]:
        try:
            _panel_skill_note(e, unit_p, st["clock"].get("t"))
        except Exception:
            pass
    if st["clock"] and "error" not in st["clock"]:
        try:
            if units_read and st["side"]:
                held = [(t[0], t[1], n, False) for t, n in ((track(e) or {}).get("tiles") or {}).items()]
                got = arkclock.note_units(e, _unit_kinds(e, held))
            else:
                got = arkclock.note_units(e, _unit_kinds(e, units) if units_read else None)
            if got:
                st["clock"] = dict(got, bar=st["clock"].get("bar"))
        except Exception as ex:
            st["clock"]["units_error"] = f"{type(ex).__name__}: {ex}"
    tr = track(e) or {}
    if m is not None:
        st["skill_events"] = [{"t": v["t"], "gt": v.get("gt"), "gt_lo": v.get("gt_lo"), "gt_est": v.get("gt_est"),
                               "r": v["tile"][0], "c": v["tile"][1], "name": v["name"] or (track(e) or {}).get("tiles", {}).get(v["tile"]),
                               "manual": v["manual"], "kind": v.get("kind") or "持续", "t_end": v.get("t_end"),
                               "gt_end": v.get("gt_end"), "gt_end_lo": v.get("gt_end_lo"), "dur": v.get("dur"),
                               "fill0": v.get("fill0"), "why": v.get("why"), "touch_t": v.get("touch_t"),
                               "gt_touch": v.get("gt_touch"), "conf": v.get("conf") or "技力条"}
                              for v in tr.get("skill_events", [])]
        # one orange read so far, not yet confirmed by a second one (or by the points falling back): shown apart, so
        # a skill fired in the last second of a battle / just before the reads stop is not lost without a trace
        st["skill_pending"] = [{"t": k["cand"], "r": t[0], "c": t[1], "name": tr.get("tiles", {}).get(t),
                                "gt_lo": (k.get("cand_gt") or (None, None))[0], "gt": (k.get("cand_gt") or (None, None))[1],
                                "fill": round(k["fill"], 2) if k.get("fill") is not None else None}
                               for t, k in (tr.get("skill") or {}).items() if k.get("cand") is not None]
        # ... and the user's skill-button presses nothing has confirmed or ruled out yet
        st["skill_pending"] += [{"t": p["t"], "r": p["tile"][0] if p["tile"] else None, "c": p["tile"][1] if p["tile"] else None,
                                 "name": p.get("name"), "press": True, "gt": None, "gt_lo": None, "fill": None}
                                for p in (tr.get("press") or []) if p["used"] is None]
        st["retreat_events"] = retreat_rows(tr)
        try:
            import arktouch
            st["touch"] = arktouch.status(e)
            st["touch"]["presses"] = [{"t": p["t"], "r": p["tile"][0] if p["tile"] else None, "c": p["tile"][1] if p["tile"] else None,
                                       "name": p.get("name"), "result": p["used"] or "待定"} for p in (tr.get("press") or [])[-8:]]
            st["touch"]["selected"] = ((tr.get("touch") or {}).get("sel") or {}).get("tile")
        except Exception:
            pass
    if st["clock"] and "error" not in st["clock"]:
        st["timeline"] = arkclock.timeline(st["clock"], st.get("skill_events"), st.get("retreat_events"))
    return st


def unit_lines(e, units):
    """The facing of each operator on the field and which tiles hold summons (own lines: the `场上单位` tokens
    stay as they were, the battle recorder parses them)."""
    tr = track(e) or {}
    summ = tr.get("summon", {})
    try:
        _resolve_drops(e, tr)
    except Exception:
        pass
    face, sm = [], []
    for r, c, n, _ in units:
        f = facing_of(tr.get("face", {}).get((r, c)) or (tr.get("ghost", {}).get((r, c)) or {}).get("face"))
        if (r, c) in summ:
            tok, owner, how = summ[(r, c)][:3]
            dt = drop_token(tr, (r, c), (tr.get("born") or {}).get((r, c), -1e9))
            if dt is not None and (tok, owner, how) != (dt[0], dt[1], "部署栏"):
                tok, owner, how = dt[0], dt[1], "部署栏"   # the card the user's finger let go here says what it is
                summ[(r, c)] = (tok, owner, how) + tuple(summ[(r, c)][3:])
            if tok is None and how == "部署栏":
                bt = {x for x in (getattr(e, "bar_tokens", None) or []) + (getattr(e, "bar_tokens_prev", None) or []) if x[0]}
                if len({x[0] for x in bt}) == 1:
                    tok, owner = next(iter(bt))
                    summ[(r, c)] = (tok, owner) + tuple(summ[(r, c)][2:])
            src = ((f"({owner}的, 部署栏召唤物卡放的)" if owner else "(部署栏召唤物卡放的)") if how == "部署栏"
                   else (f"({how}{owner}的)" if owner else "(没有卡离开部署栏, 技能/天赋生成)"))
            sm.append(f"{r},{c}={tok or '召唤物'}{src}" + (f"朝{f[0]}" if f and f[1] == "箭头" else ""))
        elif f:
            who = n or ("身份不明(开始读之前就在场)" if (r, c) in tr.get("first", ()) else "")
            face.append(f"{r},{c}{'=' + who if who else ''}:{f[0]}{'' if f[2] else '?'}({f[1]})")
    out = []
    moved = {t: v for t, v in (tr.get("moved") or {}).items() if any((r, c) == t for r, c, _, _ in units)}
    if moved:
        # new line (the 场上单位 tokens of these tiles stay unnamed: a second named tile would read as a second deploy)
        out.append("位置变了(技能中飞到别的格的干员; 不是新部署, 也不是召唤物): " + " ".join(
            f"{t[0]},{t[1]}={v['name']}(多半; 部署格 {v['home'][0]},{v['home'][1]}, 技能结束回去)" for t, v in sorted(moved.items())))
        face = [x for x in face if not any(x.startswith(f"{t[0]},{t[1]}:") for t in moved)]
    if face:
        out.append("朝向(箭头=脚下橙色箭头看到了 没看到箭头=按规则算朝上(朝上的箭头在身后被挡住) 模型=MAA朝向模型 ?=不确定): "
                   + " ".join(face))
    nm_of = {(r, c): n for r, c, n, _ in units}
    drags = [(t, v["drag"]) for t, v in (tr.get("face") or {}).items() if v.get("drag") and t in nm_of]
    if drags:
        # the user's own swipe when placing the unit (touch device): the first source for the facing
        out.append("朝向(用户拖动): " + " | ".join(
            f"{t[0]},{t[1]} {nm_of[t] or '?'} → {d['dir']} (dx={d['dx']:+d} dy={d['dy']:+d}"
            + ("; 落点旁边有两个单位, 按落点猜的是这一格" if d.get("guess") else "") + ")" for t, d in sorted(drags)))
    loose = [d for d in (tr.get("drag_face") or []) if d["used"] is None]
    if loose:
        out.append("朝向(用户拖动, 还没对上场上的单位): " + " | ".join(
            f"拖卡落点 {d['x']},{d['y']}" + (f"(侧视格 {d['tile'][0]},{d['tile'][1]})" if d["tile"] else "")
            + f" → {d['dir'] or '看不出(太短 / 太斜)'} (dx={d['dx']:+d} dy={d['dy']:+d})" for d in loose[-4:]))
    try:
        out += card_drop_lines(e, tr)
    except Exception:
        pass
    def unsure(t):                                       # still not known: no swipe, and the reads do not settle it
        f = facing_of((tr.get("face") or {}).get(t))
        return f is None or not f[2]

    asks = [(t, a) for t, a in (tr.get("ask") or {}).items() if t in nm_of and unsure(t)]
    if asks:
        out.append("朝向待确认(不确定的才列, 把图发给用户看): " + " | ".join(
            f"{t[0]},{t[1]} {nm_of[t] or '?'} 现在的判断=" + _guess_now(tr, t) + f" → 图 {a['path']}"
            for t, a in sorted(asks)))
    if sm:
        out.append("召唤物(不是干员本体; 撤走/消失不等于干员离场): " + " ".join(sm))
        movers = {n for n in list((tr.get("tiles") or {}).values()) + [g.get("name") for g in (tr.get("gone") or {}).values()]
                  if n in ("予愿安洁莉娜",)}
        if movers and any("没有卡离开部署栏" in s for s in sm):
            # live 11-13 搏杀: her skill flies her onto the enemy's tile (her bars show up there, the oranges stay
            # behind on her own tile) — those boxes are not new deployments
            out.append(f"提示: {'/'.join(sorted(movers))} 开技能后会飞到敌人所在的格(原来的格上留下酸橙): 上面没有卡片来源的“召唤物”"
                       "多半是她本人换了位置, 不是新部署的单位")
    return out


def battle_lines(e, frame, cost_now=None, panel=False, words=None, hud=None):
    """The `see` lines for a battle frame: deploy bar (who/cost/state) and the field (occupied tiles, skills).
    panel=True: a deployed unit is selected -> the camera zooms onto it, tiles cannot be read until it closes."""
    ocr = (lambda img, roi: e.ocr_line(img, roi)) if hasattr(e, "ocr_line") else None
    cards = bar_info(e, frame, cost_now, ocr, words)
    try:
        _bar_note(e, cards)
    except Exception:
        pass
    lines = []
    if cards:
        def fmt(k):
            role = ROLE_CN.get(k["role"], k["role"])
            nm = k["name"] or ((k.get("token") or "召唤物") if k["role"] == "Drone" else "?")
            st = k["state"] or ""
            if st == "冷却" and k["timer"]:
                st += k["timer"] + "s"
            return f"{nm}[{role}{' ' + str(k['cost']) + '费' if k['cost'] is not None else ''}{' ' + st if st else ''}]@{k['x']},{k['y']}"
        def drone_note(k):
            ti = token_info(k["token"], k.get("owner")) if k.get("token") else None
            where = {"MELEE": "只能放近(地面)", "RANGED": "只能放高(高台)", "ALL": "近/高都能放"}.get((ti or {}).get("pos"), "")
            return (f"{k.get('token') or '没认出是哪种(编队页没见过它的主人: see 一次编队页)'}"
                    + (f"×{k['uses']}" if k.get("uses") is not None else "")
                    + ((f"(本关给的装置" if k["owner"] == STAGE_OWNER else f"({k['owner']}的") + (f", {where}" if where else "") + ")"
                       if k.get("owner") else "")
                    + f" → deploy {k.get('token') or '@' + str(k['x'])} 行,列 [朝向]")
        drones = [k for k in cards if k["role"] == "Drone"]
        lines.append(f"部署栏(左→右 {len(cards)}张): " + " | ".join(fmt(k) for k in cards)
                     + (" | 召唤物卡: " + " ; ".join(drone_note(k) for k in drones) if drones else "")
                     + (" | ?=名字没认出(编队页没记过这个人: 进战斗前在编队页 see 一次就会记住)"
                        if any(k["name"] is None and k["role"] != "Drone" and k["state"] != "冷却" for k in cards)
                        else (" | 冷却中的红卡认不出脸, 名字看“编队里不在部署栏的”" if any(k["name"] is None and k["state"] == "冷却" for k in cards) else "")))
    try:
        stage, m = _stage_map(e)
    except BattleFail:
        stage, m = None, None
    bar_names = [k["name"] for k in cards if k["name"]]
    junk_ = getattr(e, "bar_junk", None) or []
    if getattr(e, "frozen", None) is not None:           # (a recording: only what looks like a unit panel's icons)
        junk_ = [c for c in junk_ if c.get("score", 0) >= 0.8 and c.get("iy", 0) >= 602]
    panel = panel or bool(junk_)                         # panel icons beside the bar: a field unit is selected
    units = None
    ck = None
    if cost_now is not None:
        try:
            import arkclock
            hud = hud or {}
            unit_open = panel and not getattr(e, "bar_raised", None)
            ck = arkclock.observe(
                e, frame, int(cost_now),
                None if unit_open else [{"name": k["name"], "role": k["role"], "cost": k["cost"]} for k in cards],
                paused=bool(hud.get("paused")), speed=hud.get("speed"), units=None,
                kills=hud.get("kills"), stage=stage, seq=_stage_seq(e))
        except Exception as ex:
            lines.append(f"(费用计时出错: {type(ex).__name__}: {ex})")
    if m is not None and panel and not getattr(e, "bar_raised", None):
        lines.append("场上单位: 选中了一个单位(镜头拉近到它身上), 格子坐标暂时对不上: 点空白处关面板后再 see")
        names, _ = boss_info(stage)
        for bb in enemy_bars(frame, field_boxes(frame) or [], m):
            if bb.get("boss"):                           # the boss and its HP still read fine, only the tile does not
                lines.append(f"BOSS: {'/'.join(names) or '?'} 血{int(bb['hp'] * 100)}% (镜头拉近中, 位置关面板后再看)")
    elif m is not None:
        units = field_units(e, frame, m, bar_names, [(k["name"], k["role"]) for k in cards])
        if units is not None and getattr(e, "field_mismatch", False):
            lines.append(f"场上检测到{len(e.field_boxes_last or [])}个我方单位, 但大多对不上“{stage}”的可放格: 可能不是这一关"
                         f"(或镜头在动)。先 `stage 关卡名` 告诉我是哪关再 see")
            units = None
        if units is not None:
            if units:
                side = getattr(e, "field_side", False)
                lines.append(f"场上单位({len(units)}个, 行,列 行0在最下): " + " ".join(
                    f"{r},{c}{'=' + n if n else ''}{'(技能就绪)' if ready else ''}" for r, c, n, ready in units)
                    + (" | 现在是选中干员后的侧视镜头(左边面板挡住的单位看不到, 技能就绪不判断): 点空白处关面板再 see" if side else "")
                    + (f" | 这一帧画面整体偏了{getattr(e, 'field_cam_shift')[0]:+d},{getattr(e, 'field_cam_shift')[1]:+d}px"
                       "(镜头在两个视角之间), 格子已按偏移换算回去" if getattr(e, "field_cam_shift", None) else "")
                    + (" | 录像是宽屏画面横向压扁的, 战场已按比例拉回去再读" if getattr(e, "field_wide", None) else ""))
            else:
                lines.append("场上单位: 没检测到(还没部署)")
            lines.extend(unit_lines(e, units))
            ready = [f"{r},{c}" for r, c, _, rd in units if rd]
            if ready:
                lines.append("技能可开: " + " ".join(ready) + " → `skill 行,列`")
            lines.extend(skill_lines(e, units))
            if not getattr(e, "field_side", False):
                allies = getattr(e, "field_boxes_last", None) or []
                bars = enemy_bars(frame, allies, m)
                foes = [(enemy_tile(m, b), b) for b in bars]
                for t, b in foes:
                    b["kind"] = bar_kind(m, t, b)
                if foes:
                    dist = route_dist(m)
                    def where(t, b):
                        return (f"{t[0]},{t[1]}" if t else f"@{b['x']},{b['y']}") + (f" 离蓝{dist[t]}格" if t and t in dist else "")
                    names, stats = boss_info(stage)
                    for t, b in foes:
                        if b["kind"] == "BOSS":
                            hp = f"血{int(b['hp'] * 100)}%"
                            if len(names) == 1 and stats.get(names[0], {}).get("hp"):
                                full = stats[names[0]]["hp"]
                                hp += f"(约{int(full * b['hp'])}/{full})"
                            st = stats.get(names[0], {}) if len(names) == 1 else {}
                            extra = " ".join(f"{k}{st[key]}" for k, key in (("攻", "atk"), ("防", "def"), ("抗", "res")) if st.get(key) is not None)
                            lines.append(f"BOSS: {'/'.join(names) or '?'} 在 {where(t, b)} {hp}" + (f" | {extra}" if extra else "")
                                         + " (红色粗血条+中间红菱形)")
                    def fe(t, b):
                        tag = {"BOSS": "BOSS ", "精英": "精英/大型 "}.get(b["kind"], "")
                        return f"{where(t, b)}[{tag}血{int(b['hp'] * 100)}%]"
                    foes.sort(key=lambda tb: dist.get(tb[0], 99) if tb[0] else 99)
                    lines.append(f"敌人(只看得到露出血条的, {len(foes)}个, 离保护点近的在前): " + " ".join(fe(t, b) for t, b in foes))
                lines.extend(field_map(m, units, foes, set((track(e) or {}).get("summon", {}))))
    if ck is not None:
        try:
            import arkclock
            ck = arkclock.note_units(e, _unit_kinds(e, units) if (units is not None and not getattr(e, "field_side", False)) else None) or ck
            cl = arkclock.line(ck)
            if cl:
                lines.append(cl)
            tml = arkclock.timer_line(ck)
            if tml:
                lines.append(tml)
        except Exception as ex:
            lines.append(f"(费用计时出错: {type(ex).__name__}: {ex})")
    try:
        dl = duel_line(e)
        if dl:
            lines.append(dl)
    except Exception as ex:
        lines.append(f"(对决关信息出错: {type(ex).__name__}: {ex})")
    try:                                                 # the logs of this battle: who left and how, what leaked
        import arkclock
        ll = left_line(e, track(e))
        if ll:
            lines.append(ll)
        if ck is not None and (hud or {}).get("life"):
            arkclock.note_life(e, hud["life"])
        lk = arkclock.leak_line(e, [(m["h"] - 1 - y, x) for y, row in enumerate(m["grid"]) for x, ch in enumerate(row) if ch == "蓝"]
                                if m is not None else None)
        if lk:
            lines.append(lk)
    except Exception as ex:
        lines.append(f"(离场/漏怪记录出错: {type(ex).__name__}: {ex})")
    squad = getattr(e, "squad_names", None) or []
    out_of_bar = [n for n in squad if n not in bar_names]
    if out_of_bar and cards:
        lines.append("编队里不在部署栏的(已上场 / 冷却中没认出 / 临时干员已离队): " + " ".join(out_of_bar))
    return lines


DIRS = {"上": (0, -1), "下": (0, 1), "左": (-1, 0), "右": (1, 0), "up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}


def _cell(m, spec):
    """'行,列' (game row, 0 = bottom) or MAA's '[列,行]' (x, y with y 0 = top, as in knowledge/levels' left labels and
    MAA autopilot/copilot location) -> (row, col, symbol)."""
    mm = re.fullmatch(r"\[\s*(\d+)\s*[,，]\s*(\d+)\s*\]", spec)
    if mm:
        col, row = int(mm.group(1)), m["h"] - 1 - int(mm.group(2))
    else:
        mm = re.fullmatch(r"(\d+)\s*[,，]\s*(\d+)", spec)
        if not mm:
            raise BattleFail(f"格子要写成 行,列 (行0在最下) 或 MAA 的 [列,行] (行0在最上): {spec}")
        row, col = int(mm.group(1)), int(mm.group(2))
    if not (0 <= row < m["h"] and 0 <= col < m["w"]):
        raise BattleFail(f"{row},{col} 不在地图里 ({m['h']}行×{m['w']}列)")
    return row, col, m["grid"][m["h"] - 1 - row][col]


def deploy(r, args):
    """deploy <干员> <行,列> <上|下|左|右>"""
    e = r.e
    import re as _re
    if len(args) == 2 and _re.fullmatch(r"\d+,\d+", args[-1]):
        args = list(args) + ["无"]                       # `deploy 召唤物 3,3`: no direction (traps have none)
    if len(args) < 3 or (args[-1] not in DIRS and args[-1] != "无"):
        raise BattleFail("用法: deploy 干员名 行,列 上|下|左|右   (行0在最下; 方向=干员朝向) | 召唤物/陷阱卡: deploy 召唤物 行,列 [朝向]  或 deploy @卡的x 行,列 [朝向]")
    stage, m = _stage_map(e)
    row, col, sym = _cell(m, args[-2])
    if sym not in "近高":
        raise BattleFail(f"{row},{col} 是“{sym}”, 不能放干员 (近=地面 高=高台)")
    name = " ".join(args[:-2])
    tok_name = name if token_info(name) else None
    if tok_name is None and (name in SUMMON_WORDS or name[:1] in "@＠"):
        tok_name = next((t for t, _ in (getattr(e, "bar_tokens", None) or []) if t), None) if len(getattr(e, "bar_tokens", None) or []) == 1 else None
    pos = positions_of(arkinfo_fix(e, name))
    if tok_name:
        tp = (token_info(tok_name) or {}).get("pos")
        pos = {tp} if tp else set()
    if pos and "ALL" not in pos:
        need = "近" if pos == {"MELEE"} else ("高" if pos == {"RANGED"} else None)
        if need and sym != need:
            raise BattleFail(f"{name} 是{'近战' if need == '近' else '远程'}位, 只能放“{need}”格; {row},{col} 是“{sym}”")
    # placing while paused works in the game (the 11-10 "paused deploys failed" were the side-view offset below)
    boxes = field_boxes(e.cap()) or []
    if any(box_tile(m, b) == (row, col) for b in boxes):
        raise BattleFail(f"{row},{col} 上已经有单位了(场上检测), 换一格或先 retreat {row},{col}")
    card = find_card(r, name)
    # while a card is dragged the game turns the camera to the side view (MAA Tile-Pos view[1]); the normal-view
    # point lands about one column to the left there (11-10 live: 1,7 -> 1,6, 2,8 -> the blue gate 2,7)
    tx, ty = tile_xy(m, row, col, side=True)
    frame0 = e.cap()
    occ0 = {box_tile(m, b) for b in (field_boxes(frame0) or [])} - {None}
    cards0 = bar_cards(frame0)
    cost0 = _hud_number(e, (1199, 494, 80, 44), r"(\d+)") if hasattr(e, "ocr_line") else None
    e.drag(card["x"], card["y"], tx, ty, ms=320, hold=0.18)
    r.breathe(0.3)
    is_drone = card.get("role") == "Drone"
    if args[-1] == "无" and not is_drone:
        raise BattleFail(f"{name} 是干员卡, 要给朝向: deploy {name} {row},{col} 上|下|左|右 (卡已经拖到格子上: 点红色✕取消, 或直接再发一次带朝向的 deploy)")
    ok = where = None
    why = ""
    if is_drone:
        # a trap (望's 棋子) is placed the moment it is dropped: no direction ring.  Look before swiping — a swipe on
        # a placed unit would select it.  A summon that does take a direction is still waiting: then swipe.
        r.breathe(0.25)
        ok, where, why = _landed(e, m, row, col, card, occ0, cards0, cost0)
        if ok:
            why += " (落下即部署, 没有选朝向这一步)"
    dx, dy = DIRS.get(args[-1], DIRS["右"])
    if not ok:
        # the direction ring (still side view): a held drag outwards — a quick swipe sometimes left the ring up
        # (fighter, 11-11 live: "the facing ring stayed")
        e.drag(tx, ty, tx + dx * 170, ty + dy * 170, ms=240, hold=0.05)
        r.breathe(0.4)
        ok, where, why = _landed(e, m, row, col, card, occ0, cards0, cost0)
    if not ok and where is None:
        e.drag(tx, ty, tx + dx * 170, ty + dy * 170, ms=300, hold=0.08)   # ring still up? swipe once more
        r.breathe(0.4)
        ok, where, why = _landed(e, m, row, col, card, occ0, cards0, cost0)
        why += " (朝向又滑了一次)"
    if where is not None and where != (row, col):
        return (f"{name} → 目标 {row},{col} 朝{args[-1]} @{tx},{ty}: 已部署但⚠放到了 {where[0]},{where[1]} (不是目标格; {why}) — 要换位置先 retreat {where[0]},{where[1]}")
    if ok:
        tr = track(e)
        if tr is None or tr.get("stage") != m["level"]:
            tr = {"stage": m["level"], "seq": _stage_seq(e), "tiles": {}, "bar": set()}
            setattr(e, _track_attr(e), tr)
        if is_drone:                                     # a summon / trap from the bar, not an operator
            tr["tiles"][(row, col)] = None
            ti = token_info(tok_name) if tok_name else None
            tr.setdefault("summon", {})[(row, col)] = (tok_name, (ti or {}).get("owner"), "部署栏", {"t": _now(e), "why": "bar"})
            return (f"{tok_name or name} → {row},{col}({sym}) @{tx},{ty}: 已部署 ✓ ({why})")
        tr["tiles"][(row, col)] = arkinfo_fix(e, name)
        tr["bar"].discard(tr["tiles"][(row, col)])
        tr.setdefault("face", {})[(row, col)] = {"v": [0.0] * 4, "chev": [0] * 4, "n": 0,
                                                  "fixed": {"up": "上", "down": "下", "left": "左", "right": "右"}.get(args[-1], args[-1])}
        tr.get("summon", {}).pop((row, col), None)
        tr["pending"] = [p for p in tr.get("pending", []) if p.get("name") != tr["tiles"][(row, col)]]
        if tr.get("roles") is not None and tr["roles"].get(card.get("role"), 0) > 0:
            tr["roles"][card["role"]] -= 1           # this card's leaving is accounted for already
    return (f"{name} → {row},{col}({sym}) 朝{args[-1]} @{tx},{ty}: "
            + (f"已部署 ✓ ({why})" if ok else f"卡片还在栏里, 没放下: {why} (费用不够/冷却中/格子被占, 或朝向没选上)"))


def _landed(e, m, row, col, card, occ0, cards0, cost0):
    """Did the drag place the unit?  -> (ok, tile it stands on or None, evidence).  The target tile occupied now
    is the proof; else the dragged card gone from the bar (same class count fell — not the bar length: 机械师 adds
    her 结构性原理 card when placed, the 11-11 live 'card stays' that made the fighter retreat 维什戴尔) and the cost
    spent.  A new unit on another tile = landed elsewhere."""
    frame = e.cap()
    occ = {box_tile(m, b) for b in (field_boxes(frame) or [])} - {None}
    cards = bar_cards(frame)
    role = card.get("role")
    gone = sum(c["role"] == role for c in cards) < sum(c["role"] == role for c in cards0)
    cost = _hud_number(e, (1199, 494, 80, 44), r"(\d+)") if hasattr(e, "ocr_line") else None
    spent = cost is not None and cost0 is not None and cost <= cost0 - 3
    ev = [f"费用 {cost0}→{cost}" if cost0 is not None and cost is not None else None, "卡片离栏" if gone else None]
    ev = ", ".join(x for x in ev if x)
    if (row, col) in occ and (row, col) not in occ0:
        return True, (row, col), "目标格出现单位" + (f", {ev}" if ev else "")
    new = sorted(occ - occ0, key=lambda t: abs(t[0] - row) + abs(t[1] - col))
    if new and (gone or spent):
        return False, new[0], f"新单位在 {new[0][0]},{new[0][1]}" + (f", {ev}" if ev else "")
    if gone and spent:
        return True, None, ev + ", 场上还没认出新单位(特效挡着?)"
    return False, None, ev or "卡片还在栏里, 费用没变"


def _paused(e):
    """The big PAUSE / ----暂停中---- banner in the middle of the battle screen (recorded at y≈330 / 383)."""
    try:
        frame = e.cap()
        try:
            import arkclock
            btn = arkclock.hud_buttons(frame)[1]          # ▶ = paused, II = running (no OCR needed)
        except Exception:
            btn = "?"
        if btn in ("run", "play"):
            return btn == "play"
        t = (e.ocr_line(frame, (500, 365, 280, 40)) or "") + " " + (e.ocr_line(frame, (470, 290, 340, 80)) or "")
    except Exception:
        return False
    return "暂停" in t or "PAUSE" in t.upper()


PAUSE_XY = (1200, 50)                                    # MAA BattlePause: specificRect [1170, 20, 60, 60]


def pausedeploy(r, args):
    """pausedeploy <干员> <行,列> <方向>: make sure the battle is paused (tap ⏸ once if not, then confirm the
    暂停中 banner), deploy, check the card left the bar, and leave the game PAUSED for the caller to resume."""
    e = r.e
    if not _paused(e):
        e.tap(*PAUSE_XY)
        r.breathe(0.45)
        if not _paused(e):
            raise BattleFail(f"点了右上暂停 {PAUSE_XY[0]},{PAUSE_XY[1]} 也没看到“暂停中”(不在战斗中 / 正在动画 / 已结束?): 先 see; "
                             "若其实已暂停但没认出, 直接用 deploy")
    msg = deploy(r, args)
    still = _paused(e)
    return msg + (f" | 仍暂停中 → 继续: tap {PAUSE_XY[0]},{PAUSE_XY[1]}" if still else " | ⚠ 部署后没看到“暂停中”, 先 see 确认状态")


# ---- acting at a time on the cost clock (user rule 2026-11-11: 部署干员时, 在对应时间先暂停, 再部署) -----------------
def _parse_clock(s):
    """'46.2' or '0:46.2' -> game seconds on the cost clock."""
    m = re.fullmatch(r"(?:(\d+):)?(\d+(?:\.\d+)?)", s.strip())
    if not m:
        raise BattleFail(f"时间写成 秒 或 分:秒 (例: 46.2 / 0:46.2), 不是 {s!r}")
    return (int(m.group(1)) * 60 if m.group(1) else 0) + float(m.group(2))


def _light_clock(r):
    """One cheap clock reading while waiting (~40 ms): a capture, the cost number's own box, the cost bar."""
    import arkclock
    import arkinfo
    e = r.e
    frame = e.cap()
    # only on a battle screen: the cost bar under the number must be there.  (Live 11-11: on the 任务 page the
    # same box held a digit, a clock started from it — and a pause tap must never land on another page.)
    frac, why = arkclock.cost_bar(frame)
    if frac is None and why not in ("max", "locked"):
        return None
    raw = (e.ocr_line(frame, (1190, 495, 90, 40)) or "").translate(arkinfo._DIGIT_LOOKALIKE)
    mm = re.fullmatch(r"\s*(\d{1,2})\s*", raw)
    if not mm:
        return None
    try:
        stage, _ = _stage_map(e)
    except BattleFail:
        stage = None
    return arkclock.observe(e, frame, int(mm.group(1)), None, stage=stage, seq=_stage_seq(e))


def _wait_clock(r, target, timeout):
    import time
    import arkclock
    sleep = lambda s: time.sleep(s) if s <= 0.6 else r.breathe(s)   # the last stretch keeps the lock: nobody cuts in
    return arkclock.wait_until(lambda: _light_clock(r), sleep, time.perf_counter, target, timeout)


def waitclock(r, args):
    """waitclock <时间> [超时秒]: read-only, returns when the cost clock reaches that game time."""
    import arkclock
    if not args:
        raise BattleFail("用法: waitclock <秒 | 分:秒> [超时秒]")
    target, timeout = _parse_clock(args[0]), float(args[1]) if len(args) > 1 else 240.0
    ck, why = _wait_clock(r, target, timeout)
    if why == "nocost":
        raise BattleFail("读不到右下角费用: 不在战斗中, 或 HUD 被挡住")
    if why == "timeout":
        raise BattleFail(f"等到费用时间 {arkclock.mmss(target)} 超时 (现在 {arkclock.mmss(ck['t']) if ck else '?'}; 游戏暂停着的话时间不走)")
    return f"费用时间 {arkclock.mmss(ck['t'])} (目标 {arkclock.mmss(target)})"


def _pause_at(r, target, timeout=240.0):
    """Wait for the cost clock, then pause and confirm the 暂停中 banner.  -> (clock summary, note).
    Never taps ⏸ on a game that is already paused (that would resume it)."""
    import time
    import arkclock
    e = r.e
    ck = _light_clock(r)
    if ck is None:
        raise BattleFail("读不到右下角费用: 不在战斗中, 或 HUD 被挡住 — 先 see")
    for _ in range(4):
        if _paused(e):
            if ck["t"] >= target - 0.6:
                return ck, f"已在暂停中 费用时间 {arkclock.mmss(ck['t'])} (目标 {arkclock.mmss(target)})"
            raise BattleFail(f"游戏已经暂停在费用时间 {arkclock.mmss(ck['t'])}, 还没到 {arkclock.mmss(target)}: 先继续 (tap {PAUSE_XY[0]},{PAUSE_XY[1]}) 再来")
        if ck["t"] > target + 1.0:
            note0 = f"⚠已经过了目标 {arkclock.mmss(target)} (现在 {arkclock.mmss(ck['t'])}), 立刻暂停"
        else:
            note0 = ""
            ck2, why = _wait_clock(r, target, timeout)
            if why == "nocost":
                raise BattleFail("等待中读不到费用了 (战斗结束 / 界面变了?): 先 see")
            if why == "timeout":
                raise BattleFail(f"等到费用时间 {arkclock.mmss(target)} 超时 (现在 {arkclock.mmss(ck2['t']) if ck2 else '?'})")
            ck = ck2
            if ck.get("predicted"):                       # slept through the last stretch: did the game really move?
                real = _light_clock(r)
                if real is not None and real["t"] < target - 0.5:
                    ck = real                             # it stalled (paused / a card being dragged): look again
                    continue
        e.tap(*PAUSE_XY)
        for _ in range(7):
            time.sleep(0.15)
            if _paused(e):
                now = _light_clock(r) or ck
                return now, (note0 + " | " if note0 else "") + f"已暂停 费用时间 {arkclock.mmss(now['t'])} (目标 {arkclock.mmss(target)}, 差 {now['t'] - target:+.1f}秒)"
        raise BattleFail(f"到时间点了右上暂停 {PAUSE_XY[0]},{PAUSE_XY[1]}, 但没看到“暂停中”: 先 see 确认状态")
    raise BattleFail(f"游戏时间不走 (停在 {arkclock.mmss(ck['t'])}): 暂停着 / 正拖着卡片?")


def pauseat(r, args):
    """pauseat <时间> [超时秒]: wait for the cost clock, pause, confirm.  The game stays paused."""
    if not args:
        raise BattleFail("用法: pauseat <秒 | 分:秒> [超时秒]")
    _, note = _pause_at(r, _parse_clock(args[0]), float(args[1]) if len(args) > 1 else 240.0)
    return note + f" | 继续: tap {PAUSE_XY[0]},{PAUSE_XY[1]}"


def deployat(r, args):
    """deployat <时间> <干员> <行,列> <方向> [hold]: at that time on the cost clock PAUSE first, confirm 暂停中, deploy,
    check the unit landed, then resume (hold = stay paused, e.g. to place a second operator at the same moment).
    If the deployment did not land the game is left paused for the caller to sort out."""
    import time
    hold = "hold" in args
    args = [a for a in args if a != "hold"]
    if len(args) < 4:
        raise BattleFail("用法: deployat <秒 | 分:秒> <干员> <行,列> <上|下|左|右> [hold]")
    e = r.e
    _, note = _pause_at(r, _parse_clock(args[0]))
    msg = deploy(r, args[1:])
    out = f"{note} | {msg}"
    if "已部署 ✓" not in msg:
        return out + f" | 没放下, 游戏保持暂停: 处理完后 tap {PAUSE_XY[0]},{PAUSE_XY[1]} 继续"
    if hold:
        return out + f" | 保持暂停 (hold) → 继续: tap {PAUSE_XY[0]},{PAUSE_XY[1]}"
    if not _paused(e):
        return out + " | ⚠ 部署后已经不在暂停中 (没有再点继续): 先 see"
    e.tap(*PAUSE_XY)
    for _ in range(7):
        time.sleep(0.15)
        if not _paused(e):
            return out + " | 已继续"
    return out + f" | ⚠ 点了继续但还显示暂停中: tap {PAUSE_XY[0]},{PAUSE_XY[1]}"


def _panel_skill_note(e, unit_p, gt):
    """A selected unit's panel shows its skill button: READY / charging means the skill was NOT on yet at this
    moment (the field cannot be read while the camera is zoomed in, so this keeps the 'not before' bound fresh);
    'running' on a unit last seen charging is the skill switched on."""
    tr = track(e)
    if not tr or gt is None or not unit_p:
        return
    ops = [t for t in tr.get("tiles", {}) if t not in tr.get("summon", {})]
    name = arkinfo_fix(e, unit_p["name"]) if unit_p.get("name") else None
    tile = next((t for t in ops if name and tr["tiles"].get(t) == name), None) or (ops[0] if len(ops) == 1 else None)
    if tile is None:
        return
    s = tr.setdefault("skill", {}).setdefault(tile, {"state": None, "fill": None, "ready_seen": False, "cand": None})
    state = unit_p["skill"]["state"]
    if state in ("ready", "charging"):
        s["gt_last"] = gt
        if state == "ready":
            s["ready_seen"] = True
    elif state == "running" and s.get("state") in ("充能", "就绪") and s.get("cand") is None:
        ev = {"t": _now(e), "tile": tile, "name": tr["tiles"].get(tile), "manual": True, "gt_lo": s.get("gt_last"), "gt": gt}
        tr.setdefault("skill_events", []).append(ev)
        s.update({"state": "技能中", "ev": ev, "hist": [], "ready_seen": False})


# ---- the "hands" on the battlefield ------------------------------------------------------------------------------
# A field unit selected: the camera moves it to a fixed spot, the retreat button (red ✕) sits at ~613,204 (27 recorded
# panels: 593-617 x 193-226) and the skill bar ("⚡ READY" / "⚡ 12/50") at +236,+270 from it (849,473).  MAA's READY
# template scores 0.73-0.77 on real ready bars, under the 0.8 MAA uses -> the old `skill` never found the button.
_TPL = {}
DESELECT_XY = (60, 600)        # closes a unit panel (the fighter's live-tested spot)
SKILL_FROM_RETREAT = (236, 270)


def _tpl(name):
    if name not in _TPL:
        import cv2
        import numpy as np
        p = os.path.join(os.path.expanduser(os.environ.get("BLACKFLOW_MAA_RESOURCE", "~/maa-cli/data/resource")), "template/Battle/BattleFlag", name + ".png")
        _TPL[name] = cv2.imdecode(np.fromfile(p, np.uint8), cv2.IMREAD_COLOR) if os.path.exists(p) else None
    return _TPL[name]


def _match(frame, name, roi):
    """best TM_CCOEFF_NORMED of a MAA template inside roi (x, y, w, h) -> (score, cx, cy)"""
    import cv2
    t = _tpl(name)
    x, y, w, h = roi
    x, y = max(0, x), max(0, y)
    crop = frame[y:y + h, x:x + w]
    if t is None or crop.shape[0] < t.shape[0] or crop.shape[1] < t.shape[1]:
        return 0.0, 0, 0
    res = cv2.matchTemplate(crop, t, cv2.TM_CCOEFF_NORMED)
    _, mx, _, loc = cv2.minMaxLoc(res)
    return float(mx), x + loc[0] + t.shape[1] // 2, y + loc[1] + t.shape[0] // 2


def unit_panel(e, frame):
    """Is a deployed unit selected right now?  -> None, or {"retreat": (x, y), "name": str|None,
    "skill": {"ready": bool, "xy": (x, y), "sp": "12/50"|None, "score": f}}."""
    sc, rx, ry = _match(frame, "BattleOperRetreat", (545, 140, 140, 120))
    if sc < 0.7:
        return None
    bx, by = rx + SKILL_FROM_RETREAT[0], ry + SKILL_FROM_RETREAT[1]
    ocr = (lambda roi: e.ocr_line(frame, roi) or "") if hasattr(e, "ocr_line") else (lambda roi: "")
    # the bar is searched for, not assumed: the zoom differs a little per stage (rogue5: READY at +48,+40 from the
    # usual spot).  Yellow-green bar = READY / SP a/b; orange bar = the skill is running (ammo / time, button STOP)
    bar = _skill_bar(frame, bx, by)
    s2, kx, ky = _match(frame, "BattleSkillReadyOnClick-TopView", (bx - 140, by - 70, 280, 170))
    sp, state = None, "charging"
    spre = r"(\d{1,3})\s*/\s*(\d{1,3})"
    if s2 >= 0.65:
        state, (bx, by) = "ready", (kx, ky)
    elif bar is not None and bar[1] == "green":          # a full green bar = READY (drawn larger on some stages)
        state, (bx, by) = "ready", bar[0]
    elif bar is not None:                               # orange: the skill is running (ammo / time left), button STOP
        (cx, cy), _, (x0, y0, w, h) = bar
        mm = re.search(spre, ocr((x0 + 18, y0 - 2, w - 18, h + 4)))
        sp = f"{mm.group(1)}/{mm.group(2)}" if mm else None
        state, (bx, by) = "running", (cx, cy)
    if state == "charging":                              # a dark bar with a green fill up to the SP: read a/b
        mm = re.search(spre, ocr((bx - 40, by - 16, 110, 34)))
        sp = f"{mm.group(1)}/{mm.group(2)}" if mm else None
        if sp is None and hasattr(e, "ocr"):             # the bar sits elsewhere on some stages (199: -23,-44)
            try:
                words = e.ocr(frame, (bx - 140, by - 90, 280, 150)) or []
            except Exception:
                words = []
            hits = [(abs(d["x"] + d["w"] / 2 - bx) + abs(d["y"] + d["h"] / 2 - by), m_)
                    for d in words for m_ in [re.search(spre, d.get("t", ""))] if m_]
            if hits:
                m_ = min(hits, key=lambda h: h[0])[1]
                sp = f"{m_.group(1)}/{m_.group(2)}"
    if sp:                                               # the ⚡ in front is read as a digit now and then: 417/36
        a_, b_ = sp.split("/")
        while len(a_) > 1 and int(a_) > int(b_):
            a_ = a_[1:]
        sp = f"{a_}/{b_}"
    name = (ocr((10, 165, 250, 55)).strip() or None)
    return {"retreat": (rx, ry), "name": name,
            "skill": {"ready": state == "ready", "state": state, "xy": (bx, by), "sp": sp, "score": round(s2, 2)}}


def _skill_bar(frame, bx, by):
    """The skill bar under a selected unit's skill icon near (bx, by): a wide yellow-green (H 28-42) or orange
    (H 5-22) strip, 90-160 x 16-34 px.  -> ((cx, cy), colour, (x, y, w, h)) or None."""
    import cv2
    x0, y0 = max(0, bx - 150), max(0, by - 80)
    crop = frame[y0:by + 100, x0:bx + 150]
    if crop.size == 0:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    best = None
    for colour, lo, hi in (("green", (28, 110, 150), (42, 255, 255)), ("orange", (5, 150, 160), (22, 255, 255))):
        m = cv2.inRange(hsv, lo, hi)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 5)))   # letters cut the bar
        n, _, st, _ = cv2.connectedComponentsWithStats(m)
        for i in range(1, n):
            x, y, w, h, a = (int(v) for v in st[i])
            if 85 <= w <= 190 and 14 <= h <= 46 and a >= 0.45 * w * h:
                c = (x0 + x + w // 2, y0 + y + h // 2)
                d = abs(c[0] - bx) + abs(c[1] - by)
                if best is None or d < best[0]:
                    best = (d, c, colour, (x0 + x, y0 + y, w, h))
    return best[1:] if best else None


def _close_panel(r):
    e = r.e
    for _ in range(2):
        if unit_panel(e, e.cap()) is None:
            return True
        e.adb_tap(*DESELECT_XY) if hasattr(e, "adb_tap") else e.tap(*DESELECT_XY)
        r.breathe(0.35)
    return unit_panel(e, e.cap()) is None


def _stable_skill_panel(e):
    """The skill bar can still move by 60 px after the retreat icon first appears."""
    import time
    previous = None
    saw_panel = False
    for i in range(9):
        time.sleep(.08)
        panel = unit_panel(e, e.cap())
        if panel is not None:
            saw_panel = True
            if previous and i >= 3 and panel.get("name") == previous.get("name"):
                x,y = panel["skill"]["xy"]
                rx,ry = panel["retreat"]
                px,py = previous["skill"]["xy"]
                # Wait for the normal view of the icon, not a floating strip over the field.
                if (max(abs(x-px),abs(y-py))<=4 and 175<=x-rx<=300 and 205<=y-ry<=315
                        and panel["skill"]["state"]==previous["skill"]["state"]):
                    return panel
        previous = panel
    if saw_panel:
        raise BattleFail("技能面板在移动，未能连续核对按钮位置，未按技能。")
    return None


def _select(r, m, spec, fast=False):
    """Select the unit on a tile and make sure its panel opened: a held tap on the tile (normal view), then 22 px
    higher (on the sprite), then the same through `adb input tap`; a panel for another unit (name differs from the
    tracked one) is closed and the next try made.  -> (row, col, x, y, panel, how)"""
    e = r.e
    row, col, _ = _cell(m, spec)
    x, y = tile_xy(m, row, col)
    want = ((track(e) or {}).get("tiles") or {}).get((row, col))
    if unit_panel(e, e.cap()) is not None:
        _close_panel(r)
    if not fast and not getattr(e, "dry", False) and _paused(e):
        # live 11-11 (fighter): a unit is only selected while the battle runs (selecting starts bullet time)
        raise BattleFail(f"{row},{col}: 战斗暂停中选不中场上单位(实机试过) — 先继续(tap {PAUSE_XY[0]},{PAUSE_XY[1]})再 select/skill/retreat")
    # live 11-11: only `adb shell input tap` selected units (MaaTouch taps never did) — adb first, on the tile centre,
    # then higher on the sprite (a high-ground unit stands above its tile point); a held MaaTouch tap last
    tries = [((x, y), "adb点"), ((x, y - 22), "adb点(高22)"), ((x, y - 45), "adb点(高45)"), ((x, y - 22), "按住点(高22)")]
    for (px, py), how in tries:
        if how.startswith("adb") and hasattr(e, "adb_tap"):
            e.adb_tap(px, py)
        elif hasattr(e, "hold_tap"):
            e.hold_tap(px, py)
        else:
            e.tap(px, py)
        if fast and not getattr(e, "dry", False):
            try:
                p = _stable_skill_panel(e)
            except BattleFail:
                _close_panel(r)
                raise
        else:
            r.breathe(0.45)
            p = unit_panel(e, e.cap())
        if p is None:
            continue
        if want and p["name"] and want not in p["name"] and p["name"] not in want:
            _close_panel(r)                              # selected a neighbour
            continue
        return row, col, int(px), int(py), p, how
    raise BattleFail(f"{row},{col}: 点了 4 次(adb 中心/高22/高45 + 按住点)都没选中单位(没出现撤退键): 这格没有单位 / 镜头不在正视 / 被面板挡住? 先 field 看看")


def select(r, args):
    """select <行,列>: select the unit (its panel opens) and report its skill state; leaves the panel open."""
    stage, m = _stage_map(r.e)
    row, col, x, y, p, how = _select(r, m, args[0] if args else "")
    k = p["skill"]
    return (f"{row},{col}: 选中 {p['name'] or '?'} ({how} @{x},{y}) | 技能 "
            + (f"可开: 点技能图标@{k['xy'][0] - 14},{k['xy'][1] - 78} (下面的 READY 条@{k['xy'][0]},{k['xy'][1]} 只是标签, 点它没用; 直接用 `skill 行,列`)" if k["ready"] else
               (f"正在放(STOP{', 剩 ' + k['sp'] if k['sp'] else ''}) — 别点" if k["state"] == "running" else f"没好 SP {k['sp'] or '?'}"))
            + f" | 撤退键@{p['retreat'][0]},{p['retreat'][1]} | 关面板: tap {DESELECT_XY[0]},{DESELECT_XY[1]}")


def _stored_skill(name):
    """A second READY can be another charge. When the slot is unknown, err against a second tap."""
    return any(row.get("trig") == "手动" and re.search(r"充能\s*[2-9]\s*次", row.get("desc",""))
               for row in op_skill_table().get(name, ()))


def _cast_frame(frame, tx, ty):
    """Check only the requested tile, in normal camera view. Ignore panel animation and missing bars."""
    score, _, _ = _match(frame, "BattleOperRetreat", (545, 140, 140, 120))
    if score >= .7:
        return None
    bars = _tile_bars(frame, tx, ty)
    if not bars or not bars.get("sp"):
        return None
    kind, length = bars["sp"]
    if kind == "技能中" and length >= 10:
        return "active"
    if kind == "充能" and length <= 52:
        ready = skill_ready(frame, tx, ty)
        if ready is not None and ready < .2:
            return "spent"
    return None


def _observe_charge(e, tx, ty):
    """Sample immediately. On 2× a short orange bar may disappear before the old 550 ms check."""
    import time
    end = time.perf_counter() + 1.35
    depleted = 0
    for _ in range(24):
        if time.perf_counter() >= end:
            break
        signal = _cast_frame(e.cap(), tx, ty)
        if signal == "active":
            return "目标格出现橙色技能条"
        depleted = depleted + 1 if signal == "spent" else 0
        if depleted >= 2:
            return "目标格连续两帧技力回落且不再就绪"
        time.sleep(.035)
    return None


def _stop_mechanist_last_round(r, stage, m):
    """Emergency 急不可耐 only. Verify both the selected panel and the post-tap field."""
    e = r.e
    if stage != "急不可耐" or getattr(e, "dry", False):
        raise BattleFail("本关不支持机械师停技")
    x, y = tile_xy(m, 3, 4)
    _select(r, m, "3,4", fast=True)
    frame = e.cap()
    panel = unit_panel(e, frame)
    try:
        k = (panel or {}).get("skill", {})
        if (not panel or panel.get("name") != "机械师" or k.get("state") != "running"
                or k.get("sp") != "1/3"):
            raise BattleFail("未核实机械师技能正在运行且剩一发，未停技")
        bx, by = k["xy"]
        def line(roi):
            return re.sub(r"\s+", "", e.ocr_line(frame, roi) or "")
        if (line((500, 5, 160, 50)) != "13/16" or line((89, 411, 74, 26)) != "聚类分析"
                or line((bx - 46, by - 56, 84, 32)).upper() != "STOP"):
            raise BattleFail("未核实 13/16、聚类分析及 STOP 按钮，未停技")
    except Exception:
        _close_panel(r)
        raise

    (e.adb_tap if hasattr(e, "adb_tap") else e.tap)(bx - 14, by - 68)
    clear = 0
    for _ in range(8):
        r.breathe(.1)
        frame = e.cap()
        bars = _tile_bars(frame, x, y) if unit_panel(e, frame) is None else None
        clear = clear + 1 if bars and (not bars["sp"] or bars["sp"][0] == "充能") else 0
        if clear == 2:
            return "3,4 机械师 聚类分析 停技已核实 ✓"
    _close_panel(r)
    raise BattleFail("未确认机械师停技，未重复点击")


def skill(r, args, fast=False):
    """skill <行,列>: select the unit, read its skill bar; READY -> press it and check it took (the panel closes and
    the unit's bar turns orange); not ready -> close the panel and say how far the SP is."""
    e = r.e
    stage, m = _stage_map(e)
    if list(args) == ["stop-mechanist-1of3"]:
        return _stop_mechanist_last_round(r, stage, m)
    row, col, x, y, p, how = _select(r, m, args[0] if args else "", fast=fast)
    k = p["skill"]
    if k["state"] == "running":
        _close_panel(r)
        raise BattleFail(f"{row},{col} {p['name'] or ''}: 技能正在放(按钮是 STOP{', 剩 ' + k['sp'] if k['sp'] else ''}) — 没点(点了会关掉技能), 已关面板")
    if not k["ready"]:
        _close_panel(r)
        raise BattleFail(f"{row},{col} {p['name'] or ''}: 技能还没好 (SP {k['sp'] or '?'}; 自动触发的技能不用点) — 已关面板")
    bx, by = k["xy"]
    tx_, ty_ = (int(round(v)) for v in tile_xy(m, row, col))
    if _stored_skill(p.get("name")) and not getattr(e, "dry", False):
        # Never spend a second charge to find out if the first tap succeeded.
        px, py = bx - 14, by - 68
        (e.adb_tap(px, py) if hasattr(e, "adb_tap") else e.tap(px, py))
        evidence = _observe_charge(e, tx_, ty_)
        if evidence:
            return f"{row},{col} {p['name']}: 开技能 ({how}选中, 点技能图标@{px},{py}) ✓ {evidence}"
        now = unit_panel(e, e.cap())
        if now is not None:
            _close_panel(r)
        raise BattleFail(f"{row},{col} {p['name']}: 已点一次，未核实充能消耗。仍就绪可能是下一次充能，未重复点击。")

    def fired():
        """After a press: 'yes' (bar orange / STOP button / the ready mark gone), 'no' (still READY), or 'closed'
        (the panel shut but the unit still shows ready: the press missed the button and only deselected it)."""
        now = unit_panel(e, e.cap())
        if now is not None:
            if now["skill"]["state"] == "running":
                return "yes", now
            if now["skill"]["ready"]:
                return "no", now
            return "yes", now                            # READY is gone, SP counting again
        frame = e.cap()
        b = next((b for b in (field_boxes(frame) or []) if box_tile(m, b) == (row, col)), None)
        try:
            sp = sp_state(frame, b) if b is not None else None
        except Exception:
            sp = None
        if sp is not None and sp[0] == "技能中":
            return "yes", None
        try:
            still = skill_ready(frame, tx_, ty_)
        except Exception:
            still = None
        return ("closed" if still is not None and still >= 0.5 else "yes"), None

    # The button is the square skill ICON; the green "⚡READY" strip under it is only a label (live 11-11, 猎犬病原:
    # 24 presses on READY@849,473 closed the panel and never fired; 枝头陷阱 panel frame: strip centre 835,463, icon
    # centre 826,400).  So: the icon first (63 px above the strip), a second point for the larger zoom, the strip last.
    # (4 stages / zooms checked 11-11: both icon points fall inside the icon square on every one)
    points = [((bx - 14, by - 78), "技能图标"), ((bx - 9, by - 63), "技能图标(低一点)"), ((bx, by), "READY条")]
    tried, res, now = [], "no", None
    for (px, py), what in points:
        if res == "closed":                              # the last press deselected the unit: select it again
            try:
                row, col, x, y, p, how = _select(r, m, args[0] if args else "")
            except BattleFail as ex:
                raise BattleFail(f"{row},{col}: 点了 {' → '.join(tried)} 面板关了但技能还是就绪(点偏了), 再选中时失败: {ex}")
            if not p["skill"]["ready"]:
                res = "yes"
                break
        (e.adb_tap(px, py) if hasattr(e, "adb_tap") else e.tap(px, py))
        tried.append(f"{what}@{px},{py}")
        r.breathe(0.55)
        res, now = fired()
        if res == "no":                                  # still READY with the panel open: a held press on the same spot
            (e.hold_tap(px, py) if hasattr(e, "hold_tap") else e.tap(px, py))
            tried.append(f"按住{what}@{px},{py}")
            r.breathe(0.55)
            res, now = fired()
        if res == "yes" or getattr(e, "dry", False):
            break
    if res != "yes":
        if unit_panel(e, e.cap()) is not None:
            _close_panel(r)
        raise BattleFail(f"{row},{col} {p['name'] or ''}: 技能没开出来 — 点了 {' → '.join(tried)}, "
                         + ("面板还开着、按钮还是 READY" if res == "no" else "面板关了但这个单位头上还是技能就绪(点偏了, 只是取消了选中)")
                         + "; 已关面板。把这时的 `ark shot` 发给识图会话校准按钮位置")
    if now is not None:
        _close_panel(r)
    r.breathe(0.3)
    sp = None
    try:
        frame = e.cap()
        b = next((b for b in (field_boxes(frame) or []) if box_tile(m, b) == (row, col)), None)
        sp = sp_state(frame, b)
    except Exception:
        pass
    seen = sp is not None and sp[0] == "技能中"
    return (f"{row},{col} {p['name'] or ''}: 开技能 ({how}选中, 点 {tried[-1]})"
            + (" ✓ 技力条变橙" if seen else " ✓ 技能就绪标记消失(瞬发技能 / 技力重新开始计)"))


def _skill_look(e, m, row, col, deep=False):
    """One look at a unit's skill WITHOUT selecting it: -> (state, fill, frame).  state: "ready" (the ready mark over
    its head, MAA skill_ready_cls >= 0.6) | "charging" | "running" | "nobox" (no unit bars on that tile) | None
    (not looked: deep=False only reads the ready mark, ~20 ms)."""
    frame = e.cap()
    x, y = (int(round(v)) for v in tile_xy(m, row, col))
    try:
        p = skill_ready(frame, x, y)
    except Exception:
        p = None
    if p is not None and p >= 0.6:
        return "ready", p, frame
    if not deep:
        return None, p, frame
    try:
        boxes = field_boxes(frame) or []
        b = next((b for b in boxes if box_tile(m, b) == (row, col)), None)
        if b is None:                                    # hovering over its tile (its own skill lifted it)?
            b = next((b for b in boxes if box_tile(m, b) is None and abs(b[0] - x) <= 42
                      and -62 <= b[1] - (y + 0.42 * min(b[2], 104)) <= -20), None)
        sp = sp_state(frame, b) if b is not None else None
    except Exception:
        b, sp = None, None
    if b is None:
        return "nobox", None, frame
    if sp is None:
        return "charging", None, frame
    return ("running" if sp[0] == "技能中" else "charging"), sp[1], frame


def _skill_when(r, spec, at=None, max_s=30.0):
    """Fire a unit's skill at a time on the cost clock, or — if it is not ready then (or no time was given) — the
    moment it becomes ready.  The unit is NOT selected while waiting (user 11-12: 「干员如果不开技能的话不要保持在技能
    页面」): the ready mark over its head is watched on the plain battlefield, ~15 looks a second near the end."""
    import time
    import arkclock
    e = r.e
    stage, m = _stage_map(e)
    row, col, _ = _cell(m, spec)
    dry = getattr(e, "dry", False)
    if unit_panel(e, e.cap()) is not None:
        _close_panel(r)                                  # a panel left open: the field cannot be read through it
    notes = []
    t0 = time.perf_counter()
    if at is not None:
        ck = _light_clock(r)
        if ck is None:
            raise BattleFail("读不到右下角费用: 不在战斗中, 或 HUD 被挡住 — 先 see")
        if ck["t"] > at + 1.0:
            notes.append(f"⚠已经过了目标 {arkclock.mmss(at)} (现在 {arkclock.mmss(ck['t'])}), 现在就开")
        elif not dry:
            ck2, why = _wait_clock(r, at - 0.15, max(max_s, 240.0))
            if why == "nocost":
                raise BattleFail("等待中读不到费用了 (战斗结束 / 界面变了?): 先 see — 技能没开")
            if why == "timeout":
                raise BattleFail(f"等到费用时间 {arkclock.mmss(at)} 超时 (现在 {arkclock.mmss(ck2['t']) if ck2 else '?'}; 游戏暂停着的话时间不走) — 技能没开")
    state, fill, _ = _skill_look(e, m, row, col, deep=True)
    if state == "running":
        raise BattleFail(f"{row},{col}: 技能正在放(血条下是橙色条{', 剩约' + str(int(fill * 100)) + '%' if fill else ''}) — 没有选中它, 没点")

    def wait_ready(state, fill):
        # not ready at the time asked for: wait on the field, panel shut, and fire the moment the ready mark shows
        first = (state, fill)
        t_wait = time.perf_counter()
        last_deep, miss, last_pause = t_wait, (1 if state == "nobox" else 0), t_wait
        hits = 0
        while True:
            el = time.perf_counter() - t_wait
            if el > (0.3 if dry else max_s):
                raise BattleFail(f"{row},{col}: 等了{el:.0f}秒技能还没好 (技力条 "
                                 + (f"充能{int(fill * 100)}%" if state == "charging" and fill is not None else {"nobox": "这格没看到单位", None: "?"}.get(state, state or "?"))
                                 + f"; 自动触发 / 被动技能不会出现就绪标记) — 没开, 没有选中过它" + ("" if not dry else " [离线: 不等]"))
            near = fill is None or fill >= 0.7
            if near:
                time.sleep(0.05)                         # the lock is kept: nobody cuts in before the press
            else:
                r.breathe(0.3)                           # far from ready: let other readers (the recorder) through
            s2, p2, _ = _skill_look(e, m, row, col)
            if s2 == "ready":
                hits += 1
                if hits >= 2 or p2 >= 0.85:
                    break
                continue
            hits = 0
            now_t = time.perf_counter()
            if now_t - last_deep >= (0.8 if near else 0.3):
                last_deep = now_t
                state, f2, _ = _skill_look(e, m, row, col, deep=True)
                if state == "ready":
                    break
                if state == "running":
                    raise BattleFail(f"{row},{col}: 等的时候技能自己开了(血条下变橙色: 自动触发 / 别人点了) — 我没点")
                if state == "nobox":
                    miss += 1
                    if miss >= 4:
                        raise BattleFail(f"{row},{col}: 这格看不到单位了(撤退 / 倒下 / 选中了别的东西挡住画面?) — 技能没开; 先 field")
                else:
                    miss = 0
                    fill = f2 if f2 is not None else fill
            if now_t - last_pause >= 4.0:
                last_pause = now_t
                if _paused(e):
                    raise BattleFail(f"{row},{col}: 游戏暂停中, 技力不会涨 — 技能没开; 先继续(tap {PAUSE_XY[0]},{PAUSE_XY[1]})")
        notes.append(f"到点时还没好({'充能' + str(int(first[1] * 100)) + '%' if first[0] == 'charging' and first[1] is not None else '没就绪'}), "
                     f"面板关着等了 {time.perf_counter() - t_wait:.1f}秒, 就绪标记一出现就开")
    for attempt in range(3):
        if state != "ready":
            wait_ready(state, fill)
        ck = _light_clock(r)                             # the clock at the moment of the press (~40 ms)
        try:
            msg = skill(r, [spec], fast=True)
            break
        except BattleFail as ex:
            # the mark was read a moment early (the panel says SP a/b): skill() has shut the panel — keep waiting
            if "技能还没好" not in str(ex) or attempt == 2 or dry:
                raise
            notes.append("选中后面板说还没好(就绪标记看早了), 已关面板继续等")
            state, fill = "charging", None
    if ck is not None:
        notes.append(f"开在费用时间 {arkclock.mmss(ck['t'])}" + (f" (目标 {arkclock.mmss(at)}, 差 {ck['t'] - at:+.1f}秒)" if at is not None else ""))
    notes.append(f"面板已关" if unit_panel(e, e.cap()) is None else "⚠面板还开着: tap %d,%d" % DESELECT_XY)
    return msg + " | " + " | ".join(notes) + f" | 共 {time.perf_counter() - t0:.1f}秒"


def _kv(args, key, default=None):
    v = next((a.split("=", 1)[1] for a in args if a.startswith(key + "=")), None)
    return v if v is not None else default


def waitskill(r, args):
    """waitskill <行,列> [max=秒] [at=费用时间]: fire the skill the moment it is ready (panel shut while waiting);
    with at= first wait for that time on the cost clock."""
    pos = [a for a in args if "=" not in a]
    if not pos:
        raise BattleFail("用法: waitskill <行,列> [max=30] [at=费用时间]   (技能好了立刻开; 等的时候不选中它)")
    at = _kv(args, "at")
    return _skill_when(r, pos[0], _parse_clock(at) if at else None, float(_kv(args, "max", 30)))


def skillat(r, args):
    """skillat <时间> <行,列> [max=秒]: at that time on the cost clock fire the unit's skill; not ready then -> wait
    (panel shut) and fire the moment it is (at most max seconds, default 30)."""
    pos = [a for a in args if "=" not in a]
    if len(pos) < 2:
        raise BattleFail("用法: skillat <秒 | 分:秒> <行,列> [max=30]   (到点开技能; 到点还没好就等好了立刻开)")
    return _skill_when(r, pos[1], _parse_clock(pos[0]), float(_kv(args, "max", 30)))


def retreat(r, args):
    """retreat <行,列>: select the unit, press its retreat button, check the tile emptied."""
    e = r.e
    stage, m = _stage_map(e)
    row, col, x, y, p, how = _select(r, m, args[0] if args else "")
    rx, ry = p["retreat"]
    e.adb_tap(rx, ry) if hasattr(e, "adb_tap") else e.tap(rx, ry)
    r.breathe(0.5)
    if unit_panel(e, e.cap()) is not None:              # still open: press once more, held
        e.hold_tap(rx, ry) if hasattr(e, "hold_tap") else e.tap(rx, ry)
        r.breathe(0.5)
    frame = e.cap()
    if unit_panel(e, frame) is not None:                 # the zoomed panel view cannot show the tile: no claim
        _close_panel(r)
        raise BattleFail(f"{row},{col} {p['name'] or ''}: 点了撤退键 @{rx},{ry} 面板还开着(没撤成?) — 已关面板, 先 field 看看")
    still = any(box_tile(m, b) == (row, col) for b in (field_boxes(frame) or []))
    tr = track(e)
    if tr and not still:
        tr["tiles"].pop((row, col), None)
        tr.get("face", {}).pop((row, col), None)
        tr.get("summon", {}).pop((row, col), None)
    return (f"{row},{col} {p['name'] or ''}: 撤退 @{rx},{ry} ({how}选中)"
            + (" ✓ 格子空了" if not still else " ⚠ 格子上还有单位(没撤成? 先 field 看看)"))


def _hud_number(e, roi, pat):
    import arkinfo
    raw = e.ocr_line(e.cap(), roi).translate(arkinfo._DIGIT_LOOKALIKE)
    mm = re.search(pat, raw)
    return int(mm.group(1)) if mm else None


def wait_number(r, args, kind):
    """waitcost N [秒] / waitkill N [秒]: poll the HUD until 费用 / 击杀 reaches N."""
    import time
    if not args or not args[0].isdigit():
        raise BattleFail(f"用法: wait{kind} N [超时秒]")
    goal, timeout = int(args[0]), float(args[1]) if len(args) > 1 else 120.0
    roi, pat = ((1199, 494, 80, 44), r"(\d+)") if kind == "cost" else ((500, 5, 160, 50), r"(\d+)\s*/\s*\d+")
    t0 = time.perf_counter()
    while True:
        v = _hud_number(r.e, roi, pat)
        if v is not None and v >= goal:
            return f"{'费用' if kind == 'cost' else '击杀'}={v} (≥{goal}) after {(time.perf_counter() - t0):.1f}s"
        if time.perf_counter() - t0 >= timeout:
            raise BattleFail(f"等{'费用' if kind == 'cost' else '击杀'}到 {goal} 超时 (现在 {v})")
        r.breathe(0.25)


# ---------------------------------------------------------------------------------------------------------------
# What the AI reads: the grid, where enemies walk, where most of them pass (block points)
# ---------------------------------------------------------------------------------------------------------------
FW = "０１２３４５６７８９"
LEGEND = "近=地面可放 高=高台可放 路=只能走 ■=不可放 红=出怪点 蓝=保护点(漏怪扣血) 飞=飞行出怪 入/出=传送 洞=坑"


def _colhead(w):
    return "".join(FW[c] if c < 10 else chr(0x2469 + c - 10) for c in range(w))


def _heat(m):
    heat = {}
    for rt in m["routes"]:
        if rt["mode"] != "WALK":
            continue
        for cell in {tuple(c) for c in rt["cells"]}:
            heat[cell] = heat.get(cell, 0) + rt["n"]
    return heat


def _corners(cells):
    """Route cells reduced to the turning points."""
    out = [cells[0]]
    for k in range(1, len(cells) - 1):
        a, b, c = cells[k - 1], cells[k], cells[k + 1]
        if (b[0] - a[0], b[1] - a[1]) != (c[0] - b[0], c[1] - b[1]):
            out.append(b)
    if len(cells) > 1:
        out.append(cells[-1])
    return out


def spawn_lines(name, m):
    """Which enemies come out of which spawn point (default + normal groups), with first/last appearance time and
    where that spawn's route ends, from data/rogue_stages.json."""
    try:
        import arkinfo
        st = arkinfo._battle_data()["stages"].get(name)
    except Exception:
        st = None
    if not st or not st.get("order"):
        return []
    groups = ("", "normal")
    per = {}
    for t, nm, n, grp, p in st["order"]:
        if grp not in groups or not p:
            continue
        d = per.setdefault(p, {})
        a = d.setdefault(nm, [0, t, t])
        a[0] += n
        a[1], a[2] = min(a[1], t), max(a[2], t)
    if not per:
        return []
    ends = {}
    for rt in m["routes"]:
        ends.setdefault(f"{rt['cells'][0][0]},{rt['cells'][0][1]}", set()).add(
            ("飞" if rt["mode"] == "FLY" else "") + f"{rt['cells'][-1][0]},{rt['cells'][-1][1]}")
    parts = []
    for p, d in sorted(per.items(), key=lambda kv: min(v[1] for v in kv[1].values())):
        who = " ".join(f"{nm}×{a[0]}({int(a[1])}s" + (f"-{int(a[2])}s" if a[2] > a[1] else "") + ")"
                       for nm, a in sorted(d.items(), key=lambda kv: kv[1][1]))
        to = "/".join(sorted(ends.get(p, [])))
        parts.append(f"{p}{'→' + to if to else ''}: {who}")
    return ["各出怪点(行,列→终点)的敌人(默认出怪组, 括号=出现时间): " + " | ".join(parts)]


def map_lines(name):
    m = find_stage(name)
    if m is None:
        return [f"战场地图: 没有 {name} 的地图数据(data/rogue_maps.json 只有黑流树海的关卡)"]
    H, W = m["h"], m["w"]
    sym = lambda r, c: m["grid"][H - 1 - r][c]
    heat = _heat(m)
    top = max(heat.values() or [1])
    out = [f"战场地图 {name}({m['code']}) {H}行×{W}列, 坐标=行,列 (行0在最下, 列0在最左) | {LEGEND}",
           "        " + _colhead(W) + "      敌人路线热度(数字=经过该格的敌人数, 按最多的折成0-9)"]
    for r in range(H - 1, -1, -1):
        row = "".join(sym(r, c) for c in range(W))
        hrow = "".join((FW[min(9, max(1, round(9 * heat[(r, c)] / top)))] if (r, c) in heat and sym(r, c) not in "红蓝" else
                        (sym(r, c) if sym(r, c) in "红蓝■" else "・")) for c in range(W))
        out.append(f"   行{r:<2d} {row}      {hrow}")
    near = sum(row.count("近") for row in m["grid"])
    high = sum(row.count("高") for row in m["grid"])
    out.append(f"可放: 地面{near}格 高台{high}格")
    pos = _tiles(m)
    off = [f"{r},{c}" for (r, c), (x, y) in sorted(pos.items()) if sym(r, c) in "近高" and not (0 <= x < W_SCREEN and 0 <= y < H_SCREEN)]
    low = [f"{r},{c}" for (r, c), (x, y) in sorted(pos.items()) if sym(r, c) in "近高" and 0 <= x < W_SCREEN and 565 <= y < H_SCREEN]
    if off:
        out.append(f"画面外的可放格(这关镜头看不到, 放不了): {' '.join(off[:30])}" + (" …" if len(off) > 30 else ""))
    if low:
        out.append(f"最下排可放格在部署栏高度(卡多时可能被卡片挡住, 拖到这里前看一眼卡片位置): {' '.join(low)}")
    # routes grouped by (start, end)
    groups = {}
    for rt in m["routes"]:
        key = (rt["mode"], tuple(rt["cells"][0]), tuple(rt["cells"][-1]))
        g = groups.setdefault(key, {"n": 0, "cells": rt["cells"]})
        g["n"] += rt["n"]
    lines = []
    for (mode, a, b), g in sorted(groups.items(), key=lambda kv: -kv[1]["n"]):
        pts = "→".join(f"{r},{c}" for r, c in _corners(g["cells"]))
        lines.append(f"{'飞行' if mode == 'FLY' else '地面'} {g['n']}个: {pts}")
    out.append("敌人路线(起点→拐点→终点): " + " | ".join(lines[:8]) + (f" | …另有{len(lines) - 8}条" if len(lines) > 8 else ""))
    out.extend(spawn_lines(name, m))
    # block points: the cells most enemies cross, preferring ones nearer the 保护点
    total = sum(rt["n"] for rt in m["routes"] if rt["mode"] == "WALK") or 1
    dist_end = {}
    for rt in m["routes"]:
        if rt["mode"] == "WALK":
            for k, cell in enumerate(reversed(rt["cells"])):
                dist_end[tuple(cell)] = min(dist_end.get(tuple(cell), 99), k)
    cand = sorted((cell for cell in heat if sym(*cell) not in "红蓝"), key=lambda cl: (-heat[cl], dist_end.get(cl, 99)))
    picks = []
    for cl in cand:
        if len(picks) >= 4 or heat[cl] < 0.3 * total:
            break
        if any(max(abs(cl[0] - p[0]), abs(cl[1] - p[1])) <= 1 for p in picks):
            continue
        picks.append(cl)
    if picks:
        def around(cl):
            r0, c0 = cl
            ground = [f"{r},{c}" for r in range(r0 - 1, r0 + 2) for c in range(c0 - 1, c0 + 2)
                      if (r, c) != cl and 0 <= r < H and 0 <= c < W and sym(r, c) == "近"]
            highs = [f"{r},{c}" for r in range(r0 - 2, r0 + 3) for c in range(c0 - 2, c0 + 3)
                     if 0 <= r < H and 0 <= c < W and sym(r, c) == "高"]
            return ("本格可放阻挡" if sym(*cl) == "近" else "本格不可放") + (f", 旁边地面{' '.join(ground[:4])}" if ground else "") \
                + (f", 2格内高台{' '.join(highs[:5])}" if highs else ", 2格内没有高台")
        out.append("多数敌人必经的格(离保护点由近到远, 挡人/放范围技能参考): "
                   + " | ".join(f"{r},{c}[{heat[(r, c)]}/{total}个, 离蓝{dist_end.get((r, c), '?')}步: {around((r, c))}]"
                                for r, c in sorted(picks, key=lambda cl: dist_end.get(cl, 99))))
    return out

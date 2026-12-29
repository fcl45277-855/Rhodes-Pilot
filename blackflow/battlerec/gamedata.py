"""Read-only access to the static data the recorder needs (stdlib only).

- MAA tile files   ~/maa-cli/data/resource/Arknights-Tile-Pos/ro6_*.json   (tiles[y][x], y=0 top)
- MAA battle data  ~/maa-cli/data/resource/battle_data.json                (class, position, ranges)
- recruitment      ~/maa-cli/config/resource/roguelike/BlackFlow/recruitment.json (autopilot groups)
- ark stage data   ~/.claude/skills/arknights-fast/data/rogue_stages.json                (stage list, boss flag)

Coordinates: ark/recorder tile = (r, c) with row 0 at the BOTTOM; MAA = [x, y] with y = 0 at the TOP.
    x = c, y = H-1-r      and back   r = H-1-y, c = x
Nothing here writes anything.
"""
import glob
import json
import os
import re
import sqlite3
import unicodedata
from contextlib import closing
from functools import lru_cache
from pathlib import Path

MAA = os.environ.get("BATTLEREC_MAA", os.path.expanduser("~/maa-cli"))
TILE_DIR = os.path.join(os.environ.get("BLACKFLOW_MAA_RESOURCE", MAA + "/data/resource"), "Arknights-Tile-Pos")
BATTLE = os.path.join(os.environ.get("BLACKFLOW_MAA_RESOURCE", MAA + "/data/resource"), "battle_data.json")
RECRUIT = [MAA + "/config/resource/roguelike/BlackFlow/recruitment.json",
           MAA + "/data/resource/roguelike/BlackFlow/recruitment.json"]
ROGUE_STAGES = str(Path(__file__).resolve().parents[2] / "recognition/data/rogue_stages.json")

PROF_CN = {"CASTER": "术师", "MEDIC": "医疗", "PIONEER": "先锋", "SNIPER": "狙击", "SPECIAL": "特种",
           "SUPPORT": "辅助", "TANK": "重装", "WARRIOR": "近卫", "TOKEN": "召唤物", "TRAP": "召唤物"}
DIRS = ("right", "left", "up", "down")
DIR_CN = {"right": "右", "left": "左", "up": "上", "down": "下", None: "?", "unknown": "?"}
CN_DIR = {"右": "right", "左": "left", "上": "up", "下": "down"}

# role fallback lists, copied from autopilot/gen.py (single source of the hand-written plans)
VAN = ["挡人先锋", "投锋", "回费"]
TANK = ["机械师", "重装", "奶盾", "地面阻挡"]
BLOCK = ["重装", "近卫", "奶盾", "地面阻挡"]
MAIN = ["益达", "提丰", "新能", "高台输出", "狙击"]
TYPHON = ["提丰", "益达", "新能", "速狙", "高台输出"]
HEAL = ["群奶", "单奶", "奶", "元素奶"]
HIGH = ["高台输出", "术师", "狙击", "辅助", "其他高台"]
CASTER = ["术师", "高台输出", "辅助"]
GRANGED = ["领主", "地面远程", "伊内丝", "近卫", "重装", "地面阻挡"]

_cache = {}


@lru_cache(maxsize=1)
def _skill_rows():
    path = Path(__file__).resolve().parent.parent / "blackflow.db"
    rows = {}
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            for op, slot, name, mode in db.execute(
                    "SELECT c.name, s.slot, s.name, s.skill_type FROM op_chars c JOIN op_skills s USING(char_id)"):
                rows.setdefault(op, []).append((slot, name, mode.lower()))
    except sqlite3.Error:
        return {}
    return rows


def panel_skill(operator, text):
    """Match a panel to this operator's catalog only. OCR can clip the closing quote on 乌啾 S2."""
    def title(name):
        value = unicodedata.normalize("NFKC", name).strip().strip('“”「」"')
        return value.removesuffix("·y型") + "·γ型" if value.endswith("·y型") else value
    if not text:
        return None
    found = {(i, skill) for i, skill, _ in _skill_rows().get(operator, ())
             if skill and title(skill) == title(text)}
    return found.pop() if len(found) == 1 else None


def skill_trigger_mode(operator, name=None, slot=None):
    """Unknown equipped slot can still prove the trigger type when all this operator's skills share it."""
    rows = _skill_rows().get(operator, ())
    modes = {mode for i, skill, mode in rows if (not name or name == skill) and (slot is None or slot == i)}
    if len(modes) == 1:
        return modes.pop()
    return None


def _load(p):
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def tiles_by_name():
    """name -> [(stageId, file basename, data)], normal first, then emergency, then boss alternates."""
    if "tiles" not in _cache:
        idx = {}
        order = {"n": 0, "e": 1, "b": 2}
        files = glob.glob(TILE_DIR + "/ro6_*.json")

        def key(f):
            m = re.match(r"ro6_([a-z])_", os.path.basename(f))
            return (order.get(m.group(1) if m else "z", 9), f)
        for f in sorted(files, key=key):
            d = _load(f)
            idx.setdefault(d["name"], []).append((d.get("stageId"), os.path.basename(f), d))
        _cache["tiles"] = idx
    return _cache["tiles"]


def stage_map(name, variant=None):
    """-> dict(stage_id, tile_file, width, height, tiles) or None.  variant normal|emergency|boss picks the stageId."""
    cand = tiles_by_name().get(name)
    if not cand:
        return None
    want = {"normal": "ro6_n_", "emergency": "ro6_e_", "boss": "ro6_b_"}.get(variant or "")
    pick = next((c for c in cand if want and (c[0] or "").startswith(want)), None)
    sid_known = pick is not None
    pick = pick or cand[0]
    sid, fn, d = pick
    return {"stage_id": sid if sid_known else None, "stage_id_guess": sid, "tile_file": fn,
            "width": d["width"], "height": d["height"], "tiles": d["tiles"], "code": d.get("code")}


def to_maa(tile, H):
    r, c = tile
    return [c, H - 1 - r]


def from_maa(loc, H):
    x, y = loc
    return (H - 1 - y, x)


def tile_kind(t):
    """MAA tile -> None (not deployable) / 'ANY' (fence) / 'MELEE' (近) / 'RANGED' (高); same as validate_autopilot.kind"""
    if t is None:
        return None
    b, h = t["buildableType"], t["heightType"]
    if b == 0:
        return None
    if b == 3:
        return "ANY"
    return "MELEE" if h == 0 else "RANGED"


KIND_CN = {"MELEE": "近", "RANGED": "高", "ANY": "栏", None: "不可放"}


def tile_at(smap, loc):
    x, y = loc
    if not smap or not (0 <= x < smap["width"] and 0 <= y < smap["height"]):
        return None
    return smap["tiles"][y][x]


def battle_data():
    if "bd" not in _cache:
        d = _load(BATTLE)
        by, alts, keys = {}, {}, {}
        for k, v in d["chars"].items():
            by.setdefault(v["name"], v)
            if k.startswith("char_"):
                alts.setdefault(v["name"], []).append(v)
            keys[k] = v
        _cache["bd"] = (by, d["ranges"])
        _cache["alts"] = alts                   # 阿米娅 has 3 forms (术师 / 近卫 / 医疗): pick by the card's class
        _cache["keys"] = keys
    return _cache["bd"]


def op_info(name, role=None):
    """-> {'class': '狙击', 'position': 'RANGED', 'range': [[dx,dy]..]} or None.  role (the bar card's class, e.g.
    '医疗') picks the matching form of an operator with several (阿米娅: 术师 RANGED, 近卫 MELEE, 医疗 RANGED)."""
    if not name:
        return None
    by, ranges = battle_data()
    v = by.get(name)
    if v is None:
        return None
    if role:
        for alt in _cache.get("alts", {}).get(name, []):
            if PROF_CN.get(alt.get("profession")) == role:
                v = alt
                break
    rid = (v.get("rangeId") or ["0-1"])[-1]
    return {"class": PROF_CN.get(v.get("profession"), v.get("profession")), "position": v.get("position"),
            "range": ranges.get(rid, [[0, 0]]), "range_id": rid}


def _char_key(name):
    battle_data()
    return next((k for k, v in _cache["keys"].items() if k.startswith("char_") and v.get("name") == name), None)


def field_tokens(name):
    """skill / talent summons an operator puts on tiles by itself (battle_data `tokens`): 维什戴尔 -> ['魂灵之影']"""
    by, _ = battle_data()
    return list((by.get(name) or {}).get("tokens") or [])


def token_owner(token):
    """owner operator of a token by the game-data key: token_10035_wisdel_wward (魂灵之影) -> char_1035_wisdel
    (维什戴尔); token_10069_mcnist_mcgraf (结构性原理) -> 机械师.  None when unknown."""
    battle_data()
    for k, v in _cache["keys"].items():
        if k.startswith(("token_", "trap_")) and v.get("name") == token:
            parts = k.split("_")
            if len(parts) >= 3:
                suf = parts[2]
                own = next((cv for ck, cv in _cache["keys"].items() if ck.startswith("char_")
                            and ck.split("_", 2)[-1] == suf), None)
                if own:
                    return own["name"]
    return None


def card_tokens(name):
    """tokens of an operator that are NOT auto-placed (deployed from a 召唤物 bar card): 机械师 -> ['结构性原理']"""
    key = _char_key(name)
    if not key:
        return []
    suf = key.split("_", 2)[-1]
    auto = set(field_tokens(name))
    return [v["name"] for k, v in _cache["keys"].items() if k.startswith("token_") and len(k.split("_")) >= 3
            and k.split("_")[2] == suf and v.get("name") not in auto]


def fits(position, kind):
    if kind is None:
        return False
    if kind == "ANY" or position in ("NONE", None):
        return True
    return position == kind


def groups():
    """recruitment.json -> (OrderedDict-like dict group -> [operator names], path)"""
    if "groups" not in _cache:
        for p in RECRUIT:
            if os.path.exists(p):
                d = _load(p)
                _cache["groups"] = ({g["name"]: [o["name"] for o in g["opers"]] for g in d["priority"]}, p)
                break
        else:
            _cache["groups"] = ({}, None)
    return _cache["groups"]


def group_fits(group, kind):
    """True when at least one member of the group can stand on that tile kind (else the validator says ERROR)."""
    by, _ = battle_data()
    mem = groups()[0].get(group, [])
    return any(fits((by.get(o) or {}).get("position"), kind) for o in mem)


def groups_for(op, kind, roster=(), used=()):
    """Groups that contain `op`, ranked: (another not-yet-used roster member that fits the tile precedes `op` in
    the group, index of op in group, group size).  -> [(group, idx, size, blockers)]"""
    by, _ = battle_data()
    out = []
    for g, mem in groups()[0].items():
        if op not in mem:
            continue
        if not group_fits(g, kind):
            continue
        i = mem.index(op)
        blockers = [o for o in mem[:i] if o in roster and o not in used and o != op
                    and fits((by.get(o) or {}).get("position"), kind)]
        out.append((g, i, len(mem), blockers))
    out.sort(key=lambda t: (bool(t[3]), t[1], t[2]))
    return out


def role_fallback(cls, kind, name=None):
    """gen.py role list for a class on a tile kind (used when no old autopilot entry sits on the tile)."""
    if kind == "MELEE" or (kind == "ANY" and cls in ("先锋", "重装", "近卫", "特种")):
        return {"先锋": VAN, "重装": TANK, "近卫": BLOCK, "特种": BLOCK, "医疗": HEAL}.get(cls, GRANGED)
    return {"狙击": MAIN, "术师": CASTER, "医疗": HEAL, "辅助": HIGH}.get(cls, HIGH)


def rotate(off, d):
    """validate_autopilot.rotate: range offsets are for facing right, MAA coordinates (y down)."""
    dx, dy = off
    if d == "right":
        return dx, -dy
    if d == "left":
        return -dx, dy
    if d == "down":
        return dy, dx
    if d == "up":
        return -dy, -dx
    return dx, -dy


def rogue_stages():
    if "rs" not in _cache:
        try:
            _cache["rs"] = _load(ROGUE_STAGES).get("stages", {})
        except OSError:
            _cache["rs"] = {}
    return _cache["rs"]


def is_stage(name):
    return bool(name) and (name in rogue_stages() or name in tiles_by_name())


def stage_floor(name):
    s = rogue_stages().get(name) or {}
    m = re.search(r"rogue6_(\d)-", s.get("level", ""))
    if m:
        return int(m.group(1))
    if name == "永无安宁":
        return 5
    return None


def stage_is_boss(name):
    return bool((rogue_stages().get(name) or {}).get("boss"))


def kill_target(name):
    """sum of enemies in the stage's default groups (normal + ''), None if unknown; only a staleness hint."""
    s = rogue_stages().get(name) or {}
    g = s.get("groups") or {}
    n = 0
    for k in ("normal", ""):
        n += sum((g.get(k) or {}).values())
    return n or None

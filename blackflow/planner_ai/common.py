"""planner_ai.common - shared paths and read-only helpers (stdlib only).

Everything in planner_ai is OFFLINE: no ark / adb / MAA commands, nothing written outside planner_ai/.
Other blackflow code is imported read-only (sys.dont_write_bytecode so no __pycache__ lands next to it).

Coordinates: a plan tile is (row, col) with row 0 at the BOTTOM (ark / recorder / user_confirmed).
The manual, stage_tips and the recorder's `maa` field use MAA [x, y] with y = 0 at the TOP:
    x = col, y = H-1-row        and back        row = H-1-y, col = x
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys

sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
BLACKFLOW = os.path.dirname(HERE)
MAA_AGENT = os.path.dirname(BLACKFLOW)
DB_PATH = os.path.join(BLACKFLOW, "blackflow.db")
PLANS_DIR = os.path.join(BLACKFLOW, "battle_plans")
UC_DIR = os.path.join(PLANS_DIR, "user_confirmed")
BATTLEREC = os.path.join(BLACKFLOW, "battlerec")
PILOT = os.path.join(BLACKFLOW, "pilot_live")                       # the OFFLINE copy (never pilot_live)
PILOT_LIVE_LOGS = os.path.join(BLACKFLOW, "pilot_live", "logs")  # read only: recordings of live battles
OVERLAYS = os.path.join(PILOT, "policy_overlays")
KNOWLEDGE = os.path.join(MAA_AGENT, "knowledge")
ROSTER = os.environ.get("PLANNER_ROSTER", os.path.join(MAA_AGENT, "data", "accounts", "current", "roster.json"))
RUN_STATE = os.path.join(BLACKFLOW, "pilot_live", "state", "run_state.json")   # read only

for p in (BATTLEREC, PILOT):
    if p not in sys.path:
        sys.path.append(p)

DIRS = ("up", "down", "left", "right")
DIR_CN = {"right": "右", "left": "左", "up": "上", "down": "下"}
CN_DIR = {v: k for k, v in DIR_CN.items()}

# The user's fixed skill choices (H-12) and other hard rules; plan.py and the validator both use these.
FIXED_SKILLS = {"维什戴尔": 3, "酒神": 2, "圣聆初雪": 2}
DUEL_STAGES = ("搏杀", "共斗", "狭路相逢")
DUEL_MAX_OPS = 2


# skill slot by elite (user rules): 机械师 精一 S2 / 精二 S3 (2026-11-13 13:05);
# 予愿安洁莉娜 精一 S2 重力自定义 / 精二 S3 酸橙的心事 (2026-11-13, relayed by the coordinating session)
ELITE_SKILLS = {"机械师": (2, 3), "予愿安洁莉娜": (2, 3)}


def elite_skill(name: str, elite: int):
    v = ELITE_SKILLS.get(name)
    if not v:
        return None
    return v[1] if (elite or 0) >= 2 else v[0]


def mechanic_skill(elite: int) -> int:
    """机械师: S2 at E1, S3 after 精二 (user rule)."""
    return elite_skill("机械师", elite)


def load_json(path: str):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def dump_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


_DB = None


def db():
    """Shared read-only connection to blackflow.db."""
    global _DB
    if _DB is None:
        uri = "file:" + DB_PATH.replace("\\", "/") + "?mode=ro"
        _DB = sqlite3.connect(uri, uri=True)
        _DB.row_factory = sqlite3.Row
    return _DB


def is_duel(stage: str, variant: str = "") -> bool:
    s = f"{stage} {variant or ''}"
    return any(k in s for k in DUEL_STAGES)


def maa_to_tile(x: int, y: int, H: int) -> tuple:
    return (H - 1 - y, x)


def tile_to_maa(r: int, c: int, H: int) -> tuple:
    return (c, H - 1 - r)


_MAA_XY = re.compile(r"\[(\d{1,2}),\s*(\d{1,2})\]")


def annotate_maa(text: str, H: int, W: int) -> str:
    """'机械师 [4,3]' (MAA x,y from top) -> '机械师 [4,3](=行3,列4)'.  Only for coordinates inside the map."""
    def rep(m):
        x, y = int(m.group(1)), int(m.group(2))
        if 0 <= x < W and 0 <= y < H:
            r, c = maa_to_tile(x, y, H)
            return f"{m.group(0)}(=行{r},列{c})"
        return m.group(0)
    return _MAA_XY.sub(rep, text)


def is_player_cast(step: dict) -> bool:
    # User-described and annotated plans have no recorder evidence field.
    return step.get("type") == "skill" and step.get("cast_evidence") not in ("visual", "auto", "passive")


def drop_tail_ghosts(names: list) -> list:
    """Formation reads before 2026-11-14 add a ghost member for a card whose name was shown only in part:
    「安洁莉娜」 next to 「予愿安洁莉娜」.  Drop a name when another member's name ends with it (pilot
    FORMATION_TAIL_MERGE_ON does the same).  Works on names or on dicts with a "name" key."""
    def nm(x):
        return x.get("name") if isinstance(x, dict) else x
    all_names = [nm(x) for x in names if nm(x)]
    return [x for x in names if not nm(x) or not any(o != nm(x) and o.endswith(nm(x)) for o in all_names)]


SUMMON_RE = re.compile(r"[（(]([^)）]+)[)）]")


def summon_token_name(name: str) -> str:
    """'深海色的召唤物(触手)' -> '触手'; '结构性原理' -> '结构性原理'."""
    m = SUMMON_RE.search(name or "")
    return m.group(1) if m else (name or "")

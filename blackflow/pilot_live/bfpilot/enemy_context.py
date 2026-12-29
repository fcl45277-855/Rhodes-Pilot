"""Small read-only stage briefs for the decision model. Never infer a stage from a node type."""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from functools import lru_cache
import json
import re
import sqlite3

from bfpilot import types as T


_RANK = {"BOSS": "领袖", "ELITE": "精英", "NORMAL": "普通"}
_PRIORITY = {"领袖": 0, "精英": 1, "普通": 2}
_LIMIT = 5


def _plain(text, limit=100):
    text = re.sub(r"<(?:[@$][^>]*|/)>", "", text or "")
    text = text.replace("\\n", " ").replace("<", "「").replace(">", "」")
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _conditions(stage):
    # The first paragraph is story text. Only keep marked gameplay notes and the raid rule.
    lines = (stage["description"] or "").replace("\\n", "\n").splitlines()
    notes = [_plain(line) for line in lines if "<@rolv.rem>" in line or "<@lv.item>" in line]
    if stage["is_elite"] and stage["elite_desc"]:
        notes.append(_plain(stage["elite_desc"]))
    return list(dict.fromkeys(notes))


def _multipliers(db, stage):
    """Only unconditional level runes for this mode. Do not apply optional runes or rogue grades."""
    rows = db.execute("""SELECT blackboard_json FROM st_difficulty_mods
                         WHERE level_key=? AND scope='level_rune' AND mod_key='enemy_attribute_mul'
                         AND difficulty_mask IN ('ALL', ?) ORDER BY id""",
                      (stage["level_key"], stage["difficulty"]))
    out = []
    for row in rows:
        data = {v["key"]: v["valueStr"] or v["value"] for v in json.loads(row[0])}
        targets = set(data.pop("enemy", "").split("|")) - {""}
        out.append((targets, data))
    return out


def _threat(row, modifiers):
    rank = _RANK.get(row["enemy_level"], "未知")
    facts = dict(name=row["name"], rank=rank, fixed=row["fixed"])
    for key in ("hp", "atk", "def", "res"):
        value = row[key]
        if value is None:
            continue
        for targets, factors in modifiers:
            if not targets or row["enemy_id"] in targets:
                value *= factors.get("max_hp" if key == "hp" else key, 1)
        value = round(value, 3)
        facts[key] = int(value) if value == int(value) else value
    # ability_text loses bracketed unit names. Keep the original skill text, e.g. 汉科's drones.
    lines = json.loads(row["ability_list_json"] or "[]")
    ability = " ".join(line["text"] for line in lines if line.get("text"))
    ability = ability or row["ability_text"] or row["db_description"] or row["base_ability"]
    if ability:
        facts["ability"] = _plain(ability, 205 if rank == "领袖" else 80)
    if row["motion"] == "FLY":
        facts["flight"] = True
    if row["life_point_reduce"] is not None and row["life_point_reduce"] > 1:
        facts["leak"] = row["life_point_reduce"]
    immune = [label for key, label in (("stun_immune", "晕眩"), ("silence_immune", "沉默"),
                                        ("frozen_immune", "冻结")) if row[key]]
    if immune:
        facts["immune"] = "、".join(immune)
    return facts


def _variant(db, stage):
    # Normal and raid share a level_key. The per-mode counts already incorporate replacements
    # and enabled groups. Joining st_spawns again would duplicate enemies and count branches.
    suffix = "four_star" if stage["is_elite"] else "normal"
    rows = db.execute(f"""SELECT l.enemy_id, l.name, l.enemy_level, l.hp, l.atk, l.def, l.res,
                         l.motion, l.life_point_reduce, l.stun_immune, l.silence_immune, l.frozen_immune,
                         l.not_count_in_total, l.db_description, b.ability_list_json, b.ability_text,
                         base.ability_text AS base_ability,
                         l.fixed_count_{suffix} AS fixed, l.expected_count_{suffix} AS expected
                         FROM st_level_enemies l
                         LEFT JOIN en_enemies b ON b.enemy_id=l.enemy_id
                         LEFT JOIN en_enemies base ON base.enemy_id=l.base_enemy_id
                         WHERE l.level_key=? AND (l.fixed_count_{suffix}>0 OR l.expected_count_{suffix}>0)
                         ORDER BY l.enemy_id""", (stage["level_key"],)).fetchall()
    if not rows:
        return None
    modifiers = _multipliers(db, stage)
    roster = {}
    random = {}
    total = 0
    uncounted = False
    for row in rows:
        count = row["fixed"] or 0
        if (row["expected"] or 0) > count:
            random[row["enemy_id"]] = row["expected"]
        if not count:
            continue
        total += count
        uncounted |= bool(row["not_count_in_total"])
        if not row["name"]:
            continue
        enemy = _threat(row, modifiers)
        # Different in-level IDs can resolve to the same displayed unit, e.g. 空植体.
        key = tuple((k, v) for k, v in enemy.items() if k != "fixed")
        if key in roster:
            roster[key]["fixed"] += count
        else:
            roster[key] = enemy
    return dict(conditions=_conditions(stage), fixed_count=total,
                threats=list(roster.values()), random=random, uncounted=uncounted)


def _priority(enemy):
    return (_PRIORITY.get(enemy["rank"], 3), -enemy.get("atk", 0), -enemy.get("fixed", 0), enemy["name"])


def _common_threats(variants):
    """Keep only facts agreed on by all versions, including cases with a DLC-only stat bonus."""
    agreed = []
    for enemy in variants[0]["threats"]:
        same = [[e for e in v["threats"] if e["name"] == enemy["name"]] for v in variants]
        if all(len(group) == 1 for group in same):
            facts = {k: value for k, value in enemy.items() if all(g[0].get(k) == value for g in same)}
            if "rank" in facts:
                agreed.append(facts)
    return agreed


@lru_cache(maxsize=256)
def _read(uri, name, emergency):
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        stages = db.execute("""SELECT stage_id,level_key,description,elite_desc,is_elite,is_boss,difficulty,category
                               FROM st_stages WHERE name=? ORDER BY stage_id""", (name,)).fetchall()
        if emergency is not None:
            stages = [s for s in stages if s["is_elite"] == int(emergency)]
        if not stages or any(s["difficulty"] != ("FOUR_STAR" if s["is_elite"] else "NORMAL") for s in stages):
            return {}
        result = dict(name=name, source="blackflow.db")
        if len({s["is_elite"] for s in stages}) > 1:
            return dict(result, ambiguous=True, reason="同名关卡有普通和紧急两种，需核对节点。")
        versions = [_variant(db, stage) for stage in stages]
    if any(v is None for v in versions):
        return {}
    stage = stages[0]
    result["mode"] = ("首领" if stage["is_boss"] else "紧急" if stage["is_elite"]
                      else "普通" if stage["category"] == "normal" else "特殊")
    result["stage_ids"] = [s["stage_id"] for s in stages]
    first = versions[0]
    diverge = any(v != first for v in versions[1:])
    if diverge:
        result.update(ambiguous=True, reason="同名版本有差异，只列各版本一致的情报。")
    result["conditions"] = [note for note in first["conditions"] if all(note in v["conditions"] for v in versions)]
    if all(v["fixed_count"] == first["fixed_count"] for v in versions):
        result["fixed_count"] = first["fixed_count"]
    threats = _common_threats(versions) if diverge else first["threats"]
    result["threats"] = sorted(threats, key=_priority)[:_LIMIT]
    result["note"] = "仅列重点敌人。数量按固定刷出统计，随机与分支另计。属性按关卡倍率换算，未计难度档和局内增益。"
    if any(v["uncounted"] for v in versions):
        result["note"] += "部分单位不计入击杀数。"
    if any(v["random"] for v in versions):
        result["random"] = True
    return result


def stage_threats(name: str, *, emergency: bool | None = None) -> dict:
    """Resolve an exact visible stage name. An empty result carries no actionable evidence."""
    if not isinstance(name, str) or (emergency is not None and not isinstance(emergency, bool)):
        return {}
    name = name.strip()
    if not name or "?" in name or "？" in name:
        return {}
    try:
        return deepcopy(_read(T.DB_URI, name, emergency))
    except (sqlite3.Error, OSError, KeyError, TypeError, ValueError, OverflowError):
        return {}

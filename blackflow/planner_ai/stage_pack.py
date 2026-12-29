"""planner_ai/stage_pack.py - assemble one JSON "stage pack" for the battle planner (offline, read-only).

    python stage_pack.py <stage> [--variant normal|emergency|boss|...] [--recording DIR]
                                 [--squad "a,b,c"] [--run-state FILE] [--floor N] [--holdout] [-o OUT]

Sources (all read-only):
  map / routes / spawns / enemies   blackflow.db (st_*, v_stage_enemies) + MAA tile file via battlerec.gamedata
  route heat / chokes               battlemap.txt from a recording (battlerec.snapshot.parse_battlemap)
  operators                         roster.json (via blackflow.db v_owned_ops / op_chars / op_skills) + the run's squad
  collectibles / 实托邦              run state (pilot_live/state/run_state.json) + rl_relics / rc_weather
  tips                              knowledge/黑流树海_融合总手册.md, integrated/04_*.md, 05_*.md,
                                    pilot/policy_overlays/*.json (stage-keyed entries, e.g. 60_battle stage_tips)
  recorded wins                     battle_plans/<stage>*.json, battle_plans/user_confirmed/<stage>*.json

--holdout drops every recorded win of the stage and every user-derived stage note (auto_replay entries,
user_stage_skills, …) so backtest.py can test the planner on stages the user has already won.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import common as C  # noqa: E402

PACK_FORMAT = "planner_ai-stage-pack/1"
STAGE_ALIASES = {"搏杀": ["狭路相逢·搏杀", "原始娱乐"], "共斗": ["狭路相逢·共斗", "掠夺成性"]}
MANUALS = ["黑流树海_融合总手册.md", "integrated/04_关卡_一至三层.md", "integrated/05_关卡_四至六层.md"]
MANUAL_SECTION_MAX = 6000          # chars per matching section
MANUAL_LINES_MAX = 30              # loose lines (tables elsewhere) mentioning the stage
# user-derived notes that would leak the user's own play of THIS stage into a backtest
HOLDOUT_OVERLAY_FILES = ("93_user_auto_replay.json", "93b_user_emergency_ops.json")
HOLDOUT_PATH_WORDS = ("user_stage_skills", "auto_replay", "user_confirmed")
HOLDOUT_TEXT_WORDS = ("user_confirmed", "battle_plans/", "你赢过", "用户实战", "用户 实战")


# ------------------------------------------------------------------------------------------------ stage
def find_stage(con, name: str, variant: str = "") -> dict:
    rows = [dict(r) for r in con.execute("SELECT * FROM st_stages WHERE name=?", (name,))]
    if not rows:
        for alias, names in STAGE_ALIASES.items():
            if name in names:
                rows = [dict(r) for r in con.execute("SELECT * FROM st_stages WHERE name=?", (alias,))]
    if not rows:
        raise SystemExit(f"stage {name!r} not in blackflow.db st_stages")
    v = (variant or "").lower()
    want = "emergency" if v in ("emergency", "four_star", "紧急") else "normal" if v in ("normal", "普通", "") else None

    def score(r):
        s = 0
        if want and r["category"] == want:
            s += 10
        if r.get("maa_tile_file"):
            s += 2
        if r.get("is_dlc1"):
            s -= 1
        return -s
    rows.sort(key=score)
    st = rows[0]
    st.pop("raw_json", None)
    return st


def scenario_of(st: dict) -> str:
    return "four_star" if st.get("difficulty") == "FOUR_STAR" else "normal"


# ------------------------------------------------------------------------------------------------ map
TILE_SYMBOL = {"tile_start": "红", "tile_end": "蓝", "tile_flystart": "飞", "tile_ftstart": "飞", "tile_hole": "洞",
               "tile_telin": "入", "tile_telout": "出"}


def build_map(con, st: dict) -> dict:
    import gamedata as gd                       # battlerec (read-only)
    level_key = st["level_key"]
    lv = dict(con.execute("SELECT * FROM st_levels WHERE level_key=?", (level_key,)).fetchone())
    H, W = lv["height"], lv["width"]
    cells = {}
    for r in con.execute("SELECT row,col,tile_key,height_type,buildable_type,passable_mask FROM st_tiles "
                         "WHERE level_key=?", (level_key,)):
        cells[(r["row"], r["col"])] = dict(r)
    smap = None
    if st.get("maa_tile_file"):
        smap = gd.stage_map(st["name"], {"normal": "normal", "emergency": "emergency", "boss": "boss"}.get(
            st.get("category")))
    ground, high, fence = [], [], []
    rows_txt = []
    for r in range(H - 1, -1, -1):
        line = ""
        for c in range(W):
            t = cells.get((r, c)) or {}
            key = t.get("tile_key") or ""
            b, h = t.get("buildable_type"), t.get("height_type")
            if key in TILE_SYMBOL:
                ch = TILE_SYMBOL[key]
            elif b == "ALL":
                ch, _ = "栏", fence.append([r, c])
            elif b in ("MELEE", "RANGED") and h == "LOWLAND":
                ch, _ = "近", ground.append([r, c])
            elif b in ("MELEE", "RANGED") and h == "HIGHLAND":
                ch, _ = "高", high.append([r, c])
            elif t.get("passable_mask") == "ALL":
                ch = "路"
            else:
                ch = "■"
            line += ch
        rows_txt.append(f"行{r:<2} {line}")
    special = {k: [[r, c] for (r, c), t in sorted(cells.items()) if t.get("tile_key") == k]
               for k in TILE_SYMBOL}
    preds = [dict(inst_key=p["inst_key"], alias=p["alias"], tile=[p["row"], p["col"]], hidden=p["hidden"],
                  hard=p["hard"]) for p in con.execute(
        "SELECT * FROM st_predefines WHERE level_key=? ORDER BY hard, idx", (level_key,))]
    names = {}
    for p in preds:
        row = con.execute("SELECT name FROM op_chars WHERE char_id=?", (p["inst_key"],)).fetchone()
        p["name"] = row["name"] if row else p["inst_key"]
    return {
        "width": W, "height": H,
        "coords": "tile = [行,列], 行0 在最下、列0 在最左（与 user_confirmed / ark 相同）。"
                  "手册 / stage_tips 里的 [x,y] 是 MAA 坐标（y 从上数），已在文本里注出 (=行r,列c)。",
        "legend": "近=地面可部署 高=高台可部署 栏=两类都可 路=只能走 ■=不可放 红=出怪点 蓝=保护点 飞=飞行出怪 "
                  "洞=坑 入/出=传送",
        "grid_top_first": rows_txt,
        "deployable": {"ground": ground, "high": high, "any": fence},
        "red_spawns": special["tile_start"], "blue_bases": special["tile_end"],
        "fly_spawns": special["tile_flystart"] + special["tile_ftstart"], "holes": special["tile_hole"],
        "teleports": {"in": special["tile_telin"], "out": special["tile_telout"]},
        "predefined_objects": preds,
        "maa_tile_file": (smap or {}).get("tile_file") or st.get("maa_tile_file"),
        "_level": lv,
    }


def battle_basics(lv: dict, st: dict) -> dict:
    rate = 1.0 / lv["cost_increase_time"] if lv.get("cost_increase_time") else 1.0
    return {"initial_cost": lv["initial_cost"], "max_cost": lv["max_cost"], "cost_per_second": round(rate, 3),
            "deploy_limit": lv["character_limit"], "life_points": lv["max_life_point"],
            "max_play_time": lv.get("max_play_time"),
            "cost_clock": "触发时间 = 费用钟秒数（游戏内秒 = 当前费用 − 开局费用 + 已花费用 ÷ 回费速度；不受暂停/倍速影响）。"
                          "第 t 秒能用的总费用 ≈ initial_cost + t × cost_per_second（不计回费干员和藏品）。"}


# ------------------------------------------------------------------------------------------------ battlemap
def battlemap_candidates(stage: str) -> list:
    pats = [os.path.join(C.BATTLEREC, "recordings", "*", "battlemap.txt"),
            os.path.join(C.BLACKFLOW, "battlerec_v*", "recordings", "*", "battlemap.txt"),
            os.path.join(C.PILOT_LIVE_LOGS, "*", "battles", "*", "battlemap.txt")]
    out = []
    for p in pats:
        for f in glob.glob(p):
            if "discarded" in f or "excluded" in f:
                continue
            try:
                with open(f, encoding="utf-8") as fh:
                    head = fh.readline()
            except OSError:
                continue
            if f"# 战场地图 {stage}(" in head:
                out.append(f)
    out.sort(key=lambda f: os.path.basename(os.path.dirname(f)), reverse=True)
    return out


def load_battlemap(path: str) -> dict:
    import snapshot                             # battlerec (read-only)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    bm = snapshot.parse_battlemap(text) or {}
    lines = text.splitlines()
    summary = [ln.lstrip("# ").strip() for ln in lines if ln.startswith("# ") and not re.match(r"^#\s+行\d", ln)][1:]
    heat_rows = []
    for ln in lines:
        m = re.match(r"^#\s+行(\d+)\s+(\S+)\s+(\S+)\s*$", ln)
        if m:
            heat_rows.append(f"行{int(m.group(1)):<2} {m.group(3)}")
    return {"source": path, "heat_top_first": heat_rows,
            "heat_legend": "数字=经过该格的敌人数（按最多的折成 0-9），・=没人走，蓝=保护点",
            "summary": summary, "_heat": bm.get("heat") or {}}


# ------------------------------------------------------------------------------------------------ enemies / spawns
def enemies(con, st: dict) -> list:
    cols = ("enemy_name,enemy_level,expected_count,first_spawn_t,hidden_only,hp,atk,def,res,move_speed,"
            "range_radius,apply_way,motion,attack_type,life_point_reduce,ability_text")
    out = []
    for r in con.execute(f"SELECT {cols} FROM v_stage_enemies WHERE stage_id=? ORDER BY first_spawn_t IS NULL, "
                         f"first_spawn_t", (st["stage_id"],)):
        d = dict(r)
        if d.get("ability_text"):
            d["ability_text"] = d["ability_text"][:240]
        if (d.get("expected_count") or 0) <= 0 and d.get("first_spawn_t") is None:
            continue
        out.append(d)
    return out


def spawn_timeline(con, st: dict, limit: int = 80) -> list:
    sc = scenario_of(st)
    out = []
    for r in con.execute(
            f"SELECT wave_idx,t_abs_{sc} AS t,t_last_{sc} AS t_last,enemy_name,enemy_level,count,interval,"
            f"start_row,start_col,end_row,end_col,motion_mode,hidden_group,random_group,pick_prob_{sc} AS p "
            f"FROM st_spawns WHERE level_key=? AND action_type='SPAWN' AND active_{sc}=1 AND source='wave' "
            f"ORDER BY t_abs_{sc}, wave_idx", (st["level_key"],)):
        d = dict(r)
        if d["enemy_name"] is None:
            continue
        e = {"t": d["t"], "t_last": d["t_last"], "enemy": d["enemy_name"], "lvl": d["enemy_level"],
             "n": d["count"], "from": [d["start_row"], d["start_col"]], "to": [d["end_row"], d["end_col"]],
             "move": d["motion_mode"]}
        if d.get("hidden_group"):
            e["hidden_group"] = d["hidden_group"]
        if d.get("p") is not None and d["p"] < 1:
            e["prob"] = round(d["p"], 3)
        prev = out[-1] if out else None
        if prev and all(prev.get(k) == e.get(k) for k in ("t", "t_last", "enemy", "lvl", "from", "to", "move",
                                                           "hidden_group", "prob")):
            prev["n"] += e["n"]                  # same group split over several routes -> one row
            continue
        out.append(e)
    return out[:limit]


# ------------------------------------------------------------------------------------------------ operators
def _skill_rows(con, char_id: str, elite: int) -> list:
    out = []
    for s in con.execute("SELECT slot,name,unlock_phase,sp_type_cn,lv7_sp_cost,lv7_init_sp,lv7_duration,lv7_desc "
                         "FROM op_skills WHERE char_id=? ORDER BY slot", (char_id,)):
        out.append({"slot": s["slot"], "name": s["name"], "usable": s["unlock_phase"] <= elite,
                    "unlock_elite": s["unlock_phase"], "sp": s["sp_type_cn"], "sp_cost": s["lv7_sp_cost"],
                    "init_sp": s["lv7_init_sp"], "duration": s["lv7_duration"],
                    "desc": (s["lv7_desc"] or "").replace("\n", " ")[:260]})
    return out


def operator_info(con, name: str, elite: int | None = None, temporary: bool = False, skill: str | None = None,
                  elite_source: str = "") -> dict:
    import gamedata as gd
    ch = con.execute("SELECT * FROM op_chars WHERE name=? AND kind='char' ORDER BY is_not_obtainable, char_id",
                     (name,)).fetchone() \
        or con.execute("SELECT * FROM op_chars WHERE name=? ORDER BY char_id DESC", (name,)).fetchone()
    if ch is None:
        return {"name": name, "unknown": True}
    ch = dict(ch)
    own = con.execute("SELECT elite,level,potential,skill_rank,s1_mastery,s2_mastery,s3_mastery,module_name "
                      "FROM v_owned_ops WHERE char_id=?", (ch["char_id"],)).fetchone()
    own = dict(own) if own else None
    if elite is None:
        max_phase = ch.get("max_phase") or 0
        elite = min(1, max_phase)
        elite_source = elite_source or "assumed (肉鸽内进阶前为精一)"
    stats = json.loads(ch.get("stats_json") or "[]")
    ph = next((p for p in stats if p.get("phase") == elite), stats[-1] if stats else {})
    mx = (ph.get("max") or {}) if ph else {}
    rid = ph.get("rangeId") if ph else None
    _, ranges = gd.battle_data()
    info = {
        "name": name, "char_id": ch["char_id"], "class": ch.get("profession_cn"),
        "branch": ch.get("sub_profession_name"), "rarity": ch.get("rarity"),
        "position": ch.get("position"),
        "tile_rule": {"MELEE": "只能放地面(近)或栏", "RANGED": "只能放高台(高)或栏"}.get(ch.get("position"), "?"),
        "elite": elite, "elite_source": elite_source, "temporary": bool(temporary),
        "cost": mx.get("cost", ch.get("cost")), "block": mx.get("blockCnt", ch.get("block")),
        "hp": mx.get("maxHp"), "atk": mx.get("atk"), "def": mx.get("def"),
        "attack_interval": mx.get("baseAttackTime"), "respawn_s": mx.get("respawnTime"),
        "range_id": rid, "range_offsets_facing_right": ranges.get(rid) if rid else None,
        "trait": (ch.get("trait") or "")[:200],
        "talents": (ch.get(f"talents_e{min(elite, 2)}") or ch.get("talents_e2") or "")[:300],
        "skills": _skill_rows(con, ch["char_id"], elite),
        "summons": gd.card_tokens(name), "auto_tokens": gd.field_tokens(name),
    }
    if own:
        info["account"] = {k: own[k] for k in ("elite", "level", "potential", "skill_rank", "s1_mastery",
                                                 "s2_mastery", "s3_mastery", "module_name")}
    if skill:
        info["run_skill"] = skill
    return info


def token_info(con, name: str) -> dict | None:
    t = con.execute("SELECT * FROM op_chars WHERE name=? AND kind!='char'", (name,)).fetchone()
    if not t:
        return None
    t = dict(t)
    return {"name": name, "position": t["position"], "cost": t["cost"], "block": t["block"],
            "range_id": t.get("range_e2") or t.get("range_e1"), "trait": (t.get("trait") or "")[:160]}


def squad_from_run_state(path: str) -> tuple[list, dict]:
    try:
        rs = C.load_json(path)
    except (OSError, ValueError):
        return [], {}
    sq = []
    for s in rs.get("squad") or []:
        if s.get("away"):
            continue
        sq.append({"name": s["name"], "elite": 2 if s.get("promoted") else None,
                   "elite_source": "run_state promoted" if s.get("promoted") else "",
                   "temporary": bool(s.get("temp")), "skill": s.get("skill")})
    return sq, rs


def elite_from_skill_name(con, name: str, skill_name: str | None) -> int | None:
    """The formation page showed a skill that unlocks at 精二 -> the operator is 精二 (else unknown)."""
    if not skill_name:
        return None
    r = con.execute("SELECT s.unlock_phase FROM op_skills s JOIN op_chars c ON c.char_id=s.char_id "
                    "WHERE c.name=? AND s.name=?", (name, skill_name)).fetchone()
    return 2 if r and r["unlock_phase"] >= 2 else None


def squad_from_recorder_squad(con, squad: list) -> list:
    out = []
    for s in C.drop_tail_ghosts(squad or []):
        if s.get("class") == "召唤物":
            continue
        e = elite_from_skill_name(con, s["name"], s.get("skill_name"))
        out.append({"name": s["name"], "elite": e,
                    "elite_source": "recording formation (shown skill unlocks at 精二)" if e else "",
                    "temporary": bool(s.get("temporary")), "skill": None})
    return out


def squad_from_recording(rec_dir: str) -> list:
    p = os.path.join(rec_dir, "plan.json")
    if os.path.exists(p):
        try:
            d = C.load_json(p)
        except ValueError:
            return []
        return squad_from_recorder_squad(C.db(), d.get("squad") or [])
    return []


# ------------------------------------------------------------------------------------------------ relics / utopia
def relic_info(con, names: list) -> list:
    out = []
    for n in names or []:
        r = con.execute("SELECT name,usage,short_usage,category,tags FROM rl_relics WHERE name=?", (n,)).fetchone()
        out.append({"name": n, "effect": (r["usage"] or r["short_usage"] or "") if r else "?",
                    "category": r["category"] if r else None})
    return out


def utopia_info(con, text: str | None) -> dict | None:
    """text = the floor's 实托邦 effect text from the run state (utopia_effect_fN) or a name like 易碎同盟/去温栏."""
    if not text:
        return None
    for r in con.execute("SELECT name,level_name,function_desc FROM rc_weather WHERE kind='main'"):
        nm = (r["name"] or "").strip("“”\"")
        if r["function_desc"] == text or nm == text.strip("“”\""):
            return {"name": nm, "level": r["level_name"], "effect": r["function_desc"], "matched": True}
    return {"name": None, "effect": text, "matched": False}


# ------------------------------------------------------------------------------------------------ tips
def _sections(md: str, names: list) -> list:
    lines = md.splitlines()
    out = []
    i = 0
    while i < len(lines):
        m = re.match(r"^(#{1,6})\s+(.*)$", lines[i])
        if m and any(n in m.group(2) for n in names):
            lvl = len(m.group(1))
            j = i + 1
            while j < len(lines):
                m2 = re.match(r"^(#{1,6})\s", lines[j])
                if m2 and len(m2.group(1)) <= lvl:
                    break
                j += 1
            out.append("\n".join(lines[i:j]).strip()[:MANUAL_SECTION_MAX])
            i = j
            continue
        i += 1
    return out


def manual_tips(stage: str, H: int, W: int, holdout: bool = False) -> list:
    names = [stage] + STAGE_ALIASES.get(stage, [])
    out, seen_lines = [], set()
    for rel in MANUALS:
        p = os.path.join(C.KNOWLEDGE, rel)
        try:
            with open(p, encoding="utf-8") as f:
                md = f.read()
        except OSError:
            continue
        secs = _sections(md, names)
        for s in secs:
            key = (s.split("\n", 1) + [""])[1][:300]        # body without the heading (numbering differs per file)
            if key in seen_lines:
                continue
            seen_lines.add(key)
            for ln in s.splitlines():
                seen_lines.add(ln.strip())
            out.append({"source": f"knowledge/{rel}", "text": _filter(C.annotate_maa(s, H, W), holdout)})
        loose = []
        if rel.startswith("黑流"):
            for ln in md.splitlines():
                t = ln.strip()
                if t and any(n in t for n in names) and t not in seen_lines and not t.startswith("#") \
                        and not t.startswith("- [") and len(loose) < MANUAL_LINES_MAX:
                    seen_lines.add(t)
                    loose.append(t[:400])
            if loose:
                out.append({"source": f"knowledge/{rel} (其他提到本关的行)",
                            "text": _filter(C.annotate_maa("\n".join(loose), H, W), holdout)})
    return out


def _filter(text: str, holdout: bool) -> str:
    if not holdout:
        return text
    return "\n".join(ln for ln in text.splitlines() if not any(w in ln for w in HOLDOUT_TEXT_WORDS))


def overlay_tips(stage: str, H: int, W: int, holdout: bool = False) -> list:
    names = [stage] + STAGE_ALIASES.get(stage, [])
    out = []

    def keyhit(k: str) -> bool:
        return any(n == part or n in part for part in str(k).split("|") for n in names)

    for f in sorted(glob.glob(os.path.join(C.OVERLAYS, "*.json"))):
        base = os.path.basename(f)
        if holdout and base in HOLDOUT_OVERLAY_FILES:
            continue
        try:
            d = C.load_json(f)
        except ValueError:
            continue

        def walk(o, path):
            if isinstance(o, dict):
                for k, v in o.items():
                    if k.startswith("_") or k in ("bb_cites", "cites", "cite"):
                        continue
                    p2 = path + [str(k)]
                    if keyhit(k):
                        if holdout and any(w in ".".join(p2) for w in HOLDOUT_PATH_WORDS):
                            continue
                        txt = json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v
                        out.append({"source": f"pilot/policy_overlays/{base}:{'.'.join(p2)}",
                                    "text": _filter(C.annotate_maa(txt[:3000], H, W), holdout)})
                    else:
                        walk(v, p2)
        walk(d, [])
    return [t for t in out if t["text"].strip()]


def general_rules() -> dict:
    prefs = {}
    try:
        pd = C.load_json(os.path.join(C.PILOT, "policy_data.json"))
        sp = pd.get("skill_prefs") or {}
        prefs = {k: sp.get(k) for k in ("user_fixed", "user_fixed_e2", "default_others") if sp.get(k)}
    except (OSError, ValueError):
        pass
    return {
        "user_rules": [
            "机械师：精一用 S2（协防术式），精二后用 S3（工程学十字星）。",
            "临时 / 应急机械师（temporary=true）只能用一次：只有这关确实需要时才上，plan 里要写 temp_mechanic_reason。",
            "予愿安洁莉娜：精一用 S2（重力自定义），精二用 S3（酸橙的心事）。",
            "维什戴尔固定 S3（爆裂黎明），酒神固定 S2，圣聆初雪固定 S2。",
            "朝向按部署时拖动的方向判断（用户 2026-11-13 确认）。",
            "朝向：没有箭头 = 朝上；但浮空的凯尔希·思衡托不显示箭头，录像要看立绘判断（规划时照常写朝向）。",
            "狭路相逢（搏杀 / 共斗）只能用选好的 2 名干员。",
            "部署 / 技能时间都用费用钟秒数；第一步要算上开局费用，别比费用更早。",
        ],
        "skill_prefs": prefs,
    }


# ------------------------------------------------------------------------------------------------ recorded wins
def _compact_uc(uc: dict) -> dict:
    return {"skills": uc.get("skills"), "steps": [{k: s[k] for k in ("n", "type", "operator", "owner", "tile",
                                                                    "direction", "trigger") if k in s}
                                                   for s in uc.get("steps") or []]}


def example_actions(steps):
    """Only player actions belong in a strategy example; the full observations stay in the manifest."""
    keys = ("n", "type", "operator", "tile", "direction", "trigger", "owner", "skill",
            "facing_confirmed", "time_approx", "cast_evidence")
    return [{k: step[k] for k in keys if k in step} for step in steps
            if step.get("type") != "skill" or C.is_player_cast(step)]


def recorded_wins(stage: str, limit: int = 4) -> list:
    import manifest as MF
    out = []
    for f in sorted(glob.glob(os.path.join(C.UC_DIR, f"{stage}*.json"))):
        try:
            uc = C.load_json(f)
        except ValueError:
            continue
        out.append({"source": os.path.relpath(f, C.BLACKFLOW), "kind": "user_confirmed",
                    "variant": uc.get("variant"), **_compact_uc(uc)})
    rec = []
    for f in glob.glob(os.path.join(C.PLANS_DIR, f"{stage}.*.json")):
        if f.endswith(".copilot.json"):
            continue
        try:
            d = C.load_json(f)
        except ValueError:
            continue
        if (d.get("result") or {}).get("outcome") != "win":
            continue
        steps, _ = MF.compact_steps_from_actions(d)
        steps = example_actions(steps)
        rec.append((os.path.basename(f), {"source": os.path.relpath(f, C.BLACKFLOW), "kind": "recorder",
                                          "variant": d.get("variant"), "result": d.get("result", {}).get("leaks"),
                                          "squad": [s.get("name") for s in d.get("squad") or []],
                                          "steps": steps}))
    # Dated re-analyses share the same win. Select the highest numeric revision before taking the limit.
    revisions = {}
    for filename, row in rec:
        stem = filename.removesuffix(".json")
        base, sep, suffix = stem.rpartition("_")
        key, rev = (base, int(suffix)) if sep and suffix.isdecimal() else (stem, 1)
        if key not in revisions or rev > revisions[key][0]:
            revisions[key] = rev, row
    out += [revisions[k][1] for k in sorted(revisions, reverse=True)[:limit]]
    return out


# ------------------------------------------------------------------------------------------------ pack
FEATURE_RULES = os.path.join(C.HERE, "feature_rules.json")
BOX_PREFIX = ("trap_32",)          # trap_320_shtlbx / 321_shnbox / 322_shrbox / 323_shsbox: rogue_6 boxes


def _feature_rules() -> dict:
    try:
        return C.load_json(FEATURE_RULES)
    except (OSError, ValueError):
        return {}


def features_section(stage: str, mp: dict, actual) -> dict:
    """actual: the fight's features (list = checked, [] = none, None = not checked).  Adds what the stage data
    and the manual say can appear here, and the rules for every kind present or possible."""
    fr = _feature_rules()
    id_kind = {i: k for k, v in (fr.get("kinds") or {}).items() for i in v.get("ids") or []}
    possible, by_tile = [], {}
    for p in mp.get("predefined_objects") or []:
        if str(p.get("inst_key", "")).startswith(BOX_PREFIX):
            e = by_tile.setdefault(tuple(p["tile"]), {"kind": "箱子/刺箱子/宝箱怪 slot (stage data)",
                                                       "tile": p["tile"], "objects": [], "random": False,
                                                       "source": "blackflow.db st_predefines"})
            label = f"{p.get('name')}={id_kind.get(p.get('inst_key'), '?')}"
            if label not in e["objects"]:
                e["objects"].append(label)
            e["random"] = e["random"] or bool(p.get("hidden"))
    possible += list(by_tile.values())
    for e in (fr.get("stages") or {}).get(stage, []):
        possible.append({"kind": e.get("kind"), "tiles": e.get("tiles"), "note": e.get("note"),
                         "source": e.get("source")})
    kinds = {f.get("kind") for f in (actual or [])}
    kinds |= {p.get("kind") for p in possible if p.get("kind") in (fr.get("kinds") or {})}
    if any("箱" in (p.get("kind") or "") for p in possible):
        kinds |= {"刺箱子", "箱子"}
    rules = {k: [r.get("text") for r in v.get("rules") or []][:12]
             for k, v in (fr.get("kinds") or {}).items() if k in kinds}
    return {"present": actual, "checked": actual is not None,
            "note": ("features.present 是这一场实际出现的（[] = 确认没有）" if actual is not None else
                     "这一场有没有刺箱子 / 箱子 / 宝箱怪 没有记录：按 possible 准备，有箱子时的调整写进 risks"),
            "possible": possible[:12], "rules": rules}


def examples_for(stage: str, squad_names: list, holdout: bool, k_other: int = 3, k_same: int = 3,
                 features=None) -> list:
    """Few-shot examples from train_manifest.json (the user's own wins).  Same stage first (never in a holdout),
    then one example per other stage, those sharing the most operators first.  features_match=false marks an
    example whose features differ from this fight's (never reuse a no-feature plan for a feature fight)."""
    try:
        import manifest as MF
        man = MF.load()
    except Exception:
        return []
    # user rows: only verified 0-leak fights the user played (user 2026-11-27, manifest.learnable)
    inc = [e for e in man.get("examples") or [] if MF.learnable(e) and e.get("steps")]
    sq = set(squad_names)
    want_feat = bool(features)

    import priors as PR
    here = PR.geometry(stage)
    hv = PR.stage_vector(here) if here else None
    sim_cache: dict = {}

    def sim(e):
        if hv is None:
            return 0.0
        if e["stage"] not in sim_cache:
            g = PR.geometry(e["stage"], e.get("variant") or "")
            sim_cache[e["stage"]] = PR.stage_similarity(hv, PR.stage_vector(g)) if g else 0.0
        return sim_cache[e["stage"]]

    def rank(e):
        ops = {s.get("operator") for s in e["steps"] if s.get("type") == "deploy"}
        overlap = len(ops & sq) / max(1, len(ops))
        # stage-feature similarity + squad overlap + source weight (user_confirmed > recorder > recording > vod)
        return (-(2.0 * sim(e) + 1.5 * overlap + e.get("weight", 0.5)), len(ops - sq), e["id"])
    same = sorted([e for e in inc if e["stage"] == stage], key=rank)
    other = sorted([e for e in inc if e["stage"] != stage], key=rank)
    seen, pick_other = set(), []
    for e in other:
        if e["stage"] not in seen:
            seen.add(e["stage"])
            pick_other.append(e)
    chosen = ([] if holdout else same[:k_same]) + pick_other[:k_other]
    out = []
    for e in chosen:
        ctx = e.get("context_inline")                    # vod files carry their context inline
        if e.get("context"):
            try:
                ctx = C.load_json(os.path.join(C.BLACKFLOW, e["context"]))
            except (OSError, ValueError):
                ctx = None
        ef = (ctx or {}).get("features") if ctx else e.get("features")
        out.append({"id": e["id"], "stage": e["stage"], "variant": e.get("variant"),
                    "same_stage": e["stage"] == stage, "stage_similarity": sim(e), "source": e.get("kind"),
                    "squad": [f["name"] for f in (ctx or {}).get("formation") or []] or None,
                    "utopia": (ctx or {}).get("utopia"), "features": ef,
                    "features_match": (bool(ef) == want_feat) if ef is not None else None,
                    "outcome": e.get("outcome"), "skills": e.get("skills"),
                    "steps": example_actions(e["steps"])[:12]})
    return out


def learned_style(stage: str, squad_names: list, holdout: bool) -> dict | None:
    """Stage-independent habits learned from the user's wins (priors.py); a held-out stage is never learned from."""
    try:
        import priors as PR
        pr = PR.learn_cached([stage] if holdout else [])
    except Exception as e:                           # priors are advisory
        return {"error": f"{type(e).__name__}: {e}"}
    return {"text": PR.style_text(pr, squad_names), "n_ops_median": pr["n_ops"]["median"],
            "first": pr["first"], "later": pr["later"],
            "operators": {k: v for k, v in pr["operators"].items() if k in squad_names},
            "trained_on": pr["trained_on"]}


def apply_context(ctx: dict) -> dict:
    """CONTEXT_SCHEMA snapshot -> build_pack keyword arguments."""
    st = ctx.get("stage") or {}
    squad = [{"name": f["name"], "elite": f.get("elite"), "temporary": f.get("temporary", False),
              "skill": f.get("skill_name") or (f"S{f['skill']}" if f.get("skill") else None),
              "elite_source": "context" if f.get("elite") is not None else ""}
             for f in ctx.get("formation") or []]
    u = ctx.get("utopia") or {}
    return {"stage": st.get("name"), "variant": st.get("variant") or "", "squad": squad or None,
            "floor": st.get("floor"), "relics": ctx.get("collectibles"),
            "utopia": u.get("effect") or u.get("name"), "features": ctx.get("features"), "run": ctx.get("run"),
            "duel": ctx.get("duel")}


def parse_features(text):
    """'刺箱子@1,4;宝箱怪' -> [{kind, tile, detected_by:'user'}];  'none' -> [];  None -> None."""
    if text is None:
        return None
    if text.strip().lower() in ("none", "无", ""):
        return []
    out = []
    for part in text.split(";"):
        k, _, t = part.strip().partition("@")
        out.append({"kind": k.strip(), "tile": [int(x) for x in t.split(",")] if t else None,
                    "detected_by": "user"})
    return out


def build_pack(stage: str, variant: str = "", recording: str | None = None, squad: list | None = None,
               run_state: str | None = None, floor: int | None = None, holdout: bool = False,
               relics: list | None = None, utopia: str | None = None, battlemap: str | None = None,
               features=None, run: dict | None = None, duel: dict | None = None, examples: bool = True) -> dict:
    import routes as RT
    con = C.db()
    st = find_stage(con, stage, variant)
    mp = build_map(con, st)
    lv = mp.pop("_level")
    H, W = mp["height"], mp["width"]

    # run context
    rs = {}
    if squad is None:
        if recording:
            squad = squad_from_recording(recording)
        if not squad:
            squad, rs = squad_from_run_state(run_state or C.RUN_STATE)
    elif run_state:
        _, rs = squad_from_run_state(run_state)
    fl = floor or st.get("floor") or rs.get("floor")
    if relics is None:
        relics = list(rs.get("relics") or [])
    if utopia is None and fl:
        utopia = (rs.get("flags") or {}).get(f"utopia_effect_f{fl}")
    if run is None and rs:
        run = {"difficulty": rs.get("difficulty"), "squad_type": rs.get("squad_name"), "life": rs.get("life"),
               "life_max": rs.get("life_max"), "shield": rs.get("shield"), "target_ending": rs.get("target_ending")}

    ops, tokens = [], []
    for s in squad or []:
        s = s if isinstance(s, dict) else {"name": s}
        info = operator_info(con, s["name"], s.get("elite"), s.get("temporary", False), s.get("skill"),
                             s.get("elite_source", ""))
        ops.append(info)
        for tk in info.get("summons") or []:
            ti = token_info(con, tk)
            if ti:
                ti["owner"] = s["name"]
                tokens.append(ti)

    # battlemap (heat)
    bm = None
    path = battlemap
    if not path and recording and os.path.exists(os.path.join(recording, "battlemap.txt")):
        path = os.path.join(recording, "battlemap.txt")
    if not path:
        cands = battlemap_candidates(st["name"])
        path = cands[0] if cands else None
    if path:
        bm = load_battlemap(path)
        bm.pop("_heat", None)

    # routes, recomputed around boxes known to sit on a tile
    feats = features_section(st["name"], mp, features)
    blocked = [f["tile"] for f in (features or []) if f.get("tile") and "箱" in str(f.get("kind"))]
    routes = RT.routes_for_stage(con, st, blocked=blocked)

    is_duel = C.is_duel(st["name"], variant) or st.get("category") == "duel"
    pack = {
        "format": PACK_FORMAT,
        "stage": {"name": st["name"], "variant": variant or st.get("category"), "stage_id": st["stage_id"],
                  "code": st.get("code"), "category": st.get("category"), "floor": fl,
                  "difficulty": st.get("difficulty"), "description": st.get("description"),
                  "elite_desc": st.get("elite_desc"), "is_duel": is_duel,
                  "duel_rule": f"只能用选好的 {C.DUEL_MAX_OPS} 名干员（squad 里列出的就是可选的）" if is_duel else None,
                  "duel_allowed_ops": (duel or {}).get("allowed_ops")},
        "run": run,
        "battle": battle_basics(lv, st),
        "map": mp,
        "routes": routes,
        "route_heat": bm,
        "features": feats,
        "enemies": enemies(con, st),
        "spawn_timeline": spawn_timeline(con, st),
        "waves": [dict(w) for w in con.execute(
            "SELECT wave_idx,pre_delay,max_wait,t_start_normal,t_spawn_end_normal,t_start_four_star,"
            "t_spawn_end_four_star FROM st_waves WHERE level_key=? ORDER BY wave_idx", (st["level_key"],))],
        "operators": ops,
        "summons": tokens,
        "collectibles": relic_info(con, relics),
        "utopia": utopia_info(con, utopia),
        "rules": general_rules(),
        "tips": manual_tips(st["name"], H, W, holdout) + overlay_tips(st["name"], H, W, holdout),
        "examples": examples_for(st["name"], [o["name"] for o in ops], holdout, features=features)
        if examples else [],
        "learned_style": learned_style(st["name"], [o["name"] for o in ops], holdout) if examples else None,
        "holdout": holdout,
        "sources": {"db": os.path.relpath(C.DB_PATH, C.BLACKFLOW), "battlemap": path,
                    "run_state": None if squad and not rs else (run_state or C.RUN_STATE),
                    "recording": recording},
    }
    return pack


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("stage")
    ap.add_argument("--variant", default="")
    ap.add_argument("--recording", help="a recording dir (battlemap.txt, plan.json squad)")
    ap.add_argument("--squad", help="comma-separated operator names (overrides run state)")
    ap.add_argument("--run-state", help="run_state.json to read squad / relics / 实托邦 from")
    ap.add_argument("--floor", type=int)
    ap.add_argument("--utopia", help="实托邦 effect text or name (e.g. 易碎同盟)")
    ap.add_argument("--relics", help="comma-separated collectible names")
    ap.add_argument("--holdout", action="store_true", help="hide the user's recorded wins of this stage")
    ap.add_argument("--features", help="'刺箱子@1,4;宝箱怪' (tile = row,col); 'none' = checked, none present")
    ap.add_argument("--context", help="a CONTEXT_SCHEMA json (sets stage / squad / relics / 实托邦 / features)")
    ap.add_argument("-o", "--out")
    a = ap.parse_args(argv)
    squad = [{"name": n.strip()} for n in a.squad.split(",") if n.strip()] if a.squad else None
    relics = [n.strip() for n in a.relics.split(",") if n.strip()] if a.relics else None
    if a.context:
        kw = apply_context(C.load_json(a.context))
        stage = kw.pop("stage") or a.stage
        pack = build_pack(stage, recording=a.recording, holdout=a.holdout, **kw)
    else:
        pack = build_pack(a.stage, a.variant, a.recording, squad, a.run_state, a.floor, a.holdout, relics, a.utopia,
                          features=parse_features(a.features))
    out = a.out or os.path.join(C.HERE, "packs", f"{pack['stage']['name']}.json")
    C.dump_json(out, pack)
    n = len(json.dumps(pack, ensure_ascii=False))
    print(f"wrote {out}  ({n // 1024} KB, {len(pack['operators'])} operators, {len(pack['tips'])} tips, "
          f"{len(pack['routes']['routes'])} routes, {len(pack['examples'])} examples, "
          f"heat={'yes' if pack['route_heat'] else 'no'})")


if __name__ == "__main__":
    main()

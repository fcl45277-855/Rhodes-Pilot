"""bfpilot.skillset - set every formation member's skill before a battle (user 2026-11-12 09:19
「下次每次战斗前都要确认技能带的是正确的」; per-stage choices 「这关董事(冬时)带一技能」).

check_formation(ark, ending, stage) -> (lines, unreadable): `ark` is a callable that posts one ark script and returns
its text (env.client.post in the pilot, HTTP in tools/skillcheck.py).  Rules: battleflow.skill_for (user_fixed /
user_advice / 金乌 / ending exceptions) after skill_prefs.user_stage_skills.<stage>.  Skill names from blackflow.db
op_skills; the ICON (≈65 px above the name label) is tapped; the ✓ is verified; 确认 keeps the member.
Unreadable panels are returned for the 识图 session (user 「遇到不能用脚本识别的全部交给另一个session」).
"""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing

from bfpilot import types as T

DB = os.path.join(T.BLACKFLOW_DIR, "blackflow.db")


def skill_names(op: str) -> list[str]:
    try:
        with closing(sqlite3.connect(DB)) as c:
            rows = c.execute("select s.slot, s.name from op_skills s join op_chars o on o.char_id=s.char_id "
                             "where o.name=? order by s.slot", (op,)).fetchall()
        if not rows and op == "莫菲丝":
            # The shipped database predates her. These two slots are visible in the recorded picker and battle.
            return ["群星高高挂", "闹钟静悄悄"]
        return [n for _, n in rows]
    except Exception:                                    # noqa: BLE001
        return []


def relic_exception(op: str, relics, pd=None) -> int | None:
    """v10 P41: skill_prefs.relic_skill_exceptions.<op> = {relic, skill}: holding that relic → that skill."""
    if not relics:
        return None
    try:
        if pd is None:
            from bfpilot import policy_common as pc
            from bfpilot import types as T
            pd = pc.PolicyData(T.POLICY_DATA_PATH)
        tbl = pd.get("skill_prefs.relic_skill_exceptions", None) if hasattr(pd, "get") else None
    except Exception:                                    # noqa: BLE001
        tbl = None
    ent = (tbl or {}).get(op) if isinstance(tbl, dict) else None
    if not isinstance(ent, dict) or not ent.get("relic") or not isinstance(ent.get("skill"), int):
        return None
    if any(str(ent["relic"]) in str(r) for r in relics):
        return int(ent["skill"])
    return None


def wanted(op: str, level: int, ending: str | None, stage: str | None, relics=None) -> int | None:
    from bfpilot import battleflow as BF
    from bfpilot import policy_common as pc
    from bfpilot import types as T
    pd = pc.PolicyData(T.POLICY_DATA_PATH)
    # user per-stage choices win (2026-11-12 「这关董事(冬时)带一技能」 → skill_prefs.user_stage_skills.陌生旅伴.冬时=1)
    try:
        st = (pd.get("skill_prefs.user_stage_skills", None) or {}).get(stage or "", {})
    except Exception:                                    # noqa: BLE001
        st = {}
    if isinstance(st, dict) and isinstance(st.get(op), int):
        return int(st[op])
    rx = relic_exception(op, relics, pd)
    if rx is not None:
        return rx
    elite = 2 if level >= 90 else 1
    txt, _c = BF.skill_for(op, elite, pd, ending=ending, stage=stage)
    m = re.match(r"S([123])", txt or "")
    return int(m.group(1)) if m else None


def members(out: str) -> list[tuple[str, int, int, int]]:
    m = re.search(r"# info: 肉鸽编队 \d+/\d+: (.*)", out)
    res = []
    for part in (m.group(1).split(" | ") if m else []):
        mm = re.match(r"(.+?)(?: Lv(\d+))?@(\d+),(\d+)$", part.strip())
        if mm and mm.group(2):                           # cards without a level are OCR noise (「公」「心」)
            res.append((mm.group(1).strip(), int(mm.group(2)), int(mm.group(3)), int(mm.group(4))))
        elif mm and len(mm.group(1).strip()) >= 2 and skill_names(mm.group(1).strip()):
            # run 24 F2 (user 「记得提前看所有技能选的正不正确」): 「冬时@266,339」 lost its Lv in OCR and her skill was
            # never checked — a known operator name without a level is a real card (level unknown → 1 = 精一 rules)
            # run 25 (user 「为甚恶魔微时代二老是切换回二技能」): unknown level is 0 = UNKNOWN, not 精一 — check_member
            # decides the elite from the run state / the picker and never downgrades an S3 operator on a guess
            res.append((mm.group(1).strip(), 0, int(mm.group(3)), int(mm.group(4))))
    return res


def _skill_label(label: str) -> str:
    # The live 褐果 picker reads the same S2 label as 厚土进发 on both the card and its icon.
    name = label.strip()
    return "厚土迸发" if name == "厚土进发" else name


def icon_points(out: str) -> dict:
    """ark #22: `技能图标(选技能点这里; 点名字不一定生效): 极速送达@49,402 | 重力自定义@50,566` → {name: (x, y)}."""
    m = re.search(r"技能图标\([^)]*\): (.*)", out)
    pts = {}
    for part in (m.group(1).split(" | ") if m else []):
        mm = re.match(r"\s*(.+?)[@＠](\d+),(\d+)", part)
        if mm:
            pts[_skill_label(mm.group(1))] = (int(mm.group(2)), int(mm.group(3)))
    return pts


def read_skills(out: str, names: list[str]) -> list[dict]:
    m = re.search(r"# info: 技能\(从上到下\): (.*)", out)
    found = []
    if not m:
        return found
    for part in m.group(1).split(" | "):
        mm = re.match(r"\s*(.+?)(\(✓当前选用\))?(?:\[[^\]]*\])?@(\d+),(\d+)", part)
        if not mm:
            continue
        name = _skill_label(mm.group(1))
        if names and name not in names:
            continue                                     # 「Q 范围」 etc.
        found.append({"name": name, "slot": names.index(name) + 1 if name in names else None,
                      "sel": bool(mm.group(2)), "xy": (int(mm.group(3)), int(mm.group(4)))})
    return found


def viewing_name(out: str) -> str | None:
    """the picker's full name: `查看中=予愿安洁莉娜` (the formation card OCR can drop a prefix: 「安洁莉娜 Lv80」)."""
    m = re.search(r"查看中=([^\s|]+)", out or "")
    return m.group(1).strip() if m else None


def _squad_level_hint(op: str, squad) -> int:
    """0 unknown; 90 when the run state says 精二 (promoted / Lv>=90), 1 when it says not promoted."""
    for e in squad or []:
        n = getattr(e, "name", "") or ""
        if n and (n == op or n.endswith(op) or op.endswith(n)):
            lv = getattr(e, "level", None)
            if getattr(e, "promoted", None) is True or (isinstance(lv, int) and lv >= 90):
                return 90
            if getattr(e, "promoted", None) is False:
                return 1
    return 0


def check_member(ark, op: str, level: int, xy: tuple, ending, stage, relics=None, squad=None, *, required_slot=None) -> str:
    out = None
    if not level and required_slot is None:
        # run 25 (user （手动操作偏好）): the card's Lv was not read → elite from the run state, else
        # from the picker (a 3rd skill is only listed at 精二); never fall back to the 精一 rule on a guess
        level = _squad_level_hint(op, squad)
        if not level:
            out = ark(f"tap {xy[0]},{xy[1]}; ready 2")
            names0 = skill_names(viewing_name(out) or op)
            sk0 = read_skills(out, names0)
            if len(names0) >= 3 and not any(s["slot"] == 3 for s in sk0):
                out = ark("swipe 180,600 180,420; ready 2")
                sk0 = read_skills(out, names0)
            level = 90 if any(s["slot"] == 3 for s in sk0) else (1 if len(sk0) >= 2 else 0)
            if not level:
                ark("tap 1182,676; ready 2")
                return f"SKILL? {op}: 等级和精英化都读不出 — 没改 (不按精一规则降技能)"
    want = required_slot if required_slot is not None else wanted(op, level, ending, stage, relics)
    if want is None:
        # user 2026-11-12 run 22 「你要解决这个名字识别问题」: 「安洁莉娜 Lv80」 was 予愿安洁莉娜 → open the card and
        # read the picker's full name before deciding there is no rule
        out = ark(f"tap {xy[0]},{xy[1]}; ready 2")
        full = viewing_name(out)
        if full and full != op:
            want = wanted(full, level, ending, stage)
            if want is not None:
                op = full
        if want is None:
            # user 2026-11-13 （手动操作偏好）: read the selected skill even when there is no rule
            who = full or op
            names = skill_names(who)
            sk = read_skills(out, names)
            cur = next((s for s in sk if s["sel"]), None)
            if cur is None and len(names) >= 3:
                out = ark("swipe 180,600 180,420; ready 2")
                sk = read_skills(out, names)
                cur = next((s for s in sk if s["sel"]), None)
            ark("tap 1182,676; ready 2")
            if cur is not None:
                return f"{who}: S{cur['slot'] or '?'} {cur['name']} (没有规则, 按你习惯, 没改)"
            return f"SKILL? {who}: 技能读不出 (读到 {[s['name'] for s in sk]}) — 没改"
    names = skill_names(op)
    if out is None:
        out = ark(f"tap {xy[0]},{xy[1]}; ready 2")
    if required_slot is not None and viewing_name(out) != op:
        if viewing_name(out):
            ark("tap 1182,676; ready 2")
        return f"UNREADABLE {op}: 无法从技能页确认干员全名"
    sk = read_skills(out, names)
    if want in (2, 3) and not any(s["slot"] == want for s in sk):
        out = ark("swipe 180,600 180,420; ready 2")
        if required_slot is not None and viewing_name(out) != op:
            return f"UNREADABLE {op}: 滚动后无法确认技能页"
        sk = read_skills(out, names)
    cur = next((s for s in sk if s["sel"]), None)
    tgt = next((s for s in sk if s["slot"] == want), None)
    if tgt is None:
        ark("tap 1182,676; ready 2")
        return f"UNREADABLE {op}: S{want} ({names[want - 1] if len(names) >= want else '?'}) not found in {sk}"
    if cur and cur["slot"] == want and not (op == "莫菲丝" and len(sk) == 1):
        ark("tap 1182,676; ready 2")
        return f"{op}: S{want} {tgt['name']} ✓ (already)"
    ic = icon_points(out).get(tgt["name"]) or (tgt["xy"][0] - 1, tgt["xy"][1] - 65)   # ark #22 icon line first
    out = ark(f"tap {ic[0]},{ic[1]}; ready 2")
    sk2 = read_skills(out, names)
    now = next((s for s in sk2 if s["sel"]), None)
    if not now or now["slot"] != want:                   # second try: the card body next to the icon
        out = ark(f"tap {tgt['xy'][0] + 150},{tgt['xy'][1] - 40}; ready 2")
        sk2 = read_skills(out, names)
        now = next((s for s in sk2 if s["sel"]), None)
    ark("tap 1182,676; ready 2")
    if now and now["slot"] == want:
        return f"{op}: {cur['name'] if cur else '?'} → S{want} {tgt['name']} ✓"
    return f"UNREADABLE {op}: tapped S{want} {tgt['name']} but ✓ reads {now['name'] if now else 'none'}"




def check_formation(ark, ending=None, stage=None, relics=None, squad=None) -> tuple[list[str], list[str]]:
    out = ark("see")
    if "肉鸽编队" not in out:
        return ["not on the 肉鸽编队 page"], []
    lines, bad = [], []
    for op, lv, x, y in members(out):
        line = check_member(ark, op, lv, (x, y), ending, stage, relics, squad)
        lines.append(line)
        if line.startswith("UNREADABLE"):
            bad.append(line)
        if "肉鸽编队" not in ark("see"):
            lines.append("left the formation page unexpectedly — stop")
            bad.append(lines[-1])
            break
    return lines, bad

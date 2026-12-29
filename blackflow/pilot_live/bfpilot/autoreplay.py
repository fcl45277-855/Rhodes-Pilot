"""bfpilot.autoreplay - replay the user's own verified battle plans (user 2026-11-11 ~20:00).

User, 2026-11-11 ~20:00: （手动操作偏好）
(杰哥开 = 洁开: the 予愿安洁莉娜 opening).  20:05 the user dictated the play step by step; the coordinator wrote it to
battle_plans/<stage>.json under `user_confirmed` (that block wins over the recorder's `actions`).

This is the ONE place where the pilot itself sends battle input, and only for combos the user approved by name:
policy overlay `user_rules.auto_replay` (policy_overlays/93_user_auto_replay.json) lists {stage, variant, opening,
plan_file, approved, …}.  Everything else stays user-fought / fighter-fought exactly as before (H-04).

Flow (hooked from battleflow.through_battle, i.e. `run --forever` / `run --until run-end` / `--through-battles`):
  formation page + an entry matching stage / variant / every operator the plan uses on the formation + life > 2 +
  flags.auto_replay_off not set + a live client that has post_replay
    -> tap 开始行动 (the page's own 开始行动@x,y, inside the H-04 zone) -> wait for the battle (any popup, e.g. the
       应急干员 leave dialog = hand over) -> for every step: wait for its trigger (cost-clock time / kills / skill
       READY) with read-only `battlestate fast` polls, then `deployat <t> <op> <行,列> <方向>` / `skill 行,列` /
       `retreat 行,列` -> after the last step watch until the battle ends -> read-only wait_battle to the result page.
  Any FAIL, a life drop (leak), a timeout, an unexpected page -> pause the game (one tap on ⏸ 1200,50, only when
  `battlestate` says it is running) and return WaitResult('autoreplay_handover'): drive stops with exit 10 and the
  message tells the user to take over.  No match / a precondition not met -> None: the normal hand-off runs.

Every script goes through replay_check (allowlist: battlestate / clock / see / field / cards / deployat / waitclock /
skill / retreat, taps only on ⏸ 1200,50 or inside the 开始行动 zone) and ArkClient.post_replay (live port only).
Every step is logged ([auto-replay] lines in the run log).

User 2026-11-13 16:30 (「只有需要的时候才带机械师，现在的机械师是临时的，只能用一次」, bfpilot/emergency_ops.py):
before 开始行动 an 应急干员 the plan does not need is taken off the formation (member card -> his card on the
squad-pick page -> 确认), and the 「应急干员X将在本次战斗后离开」 dialog gets 取消 (never 确认) + the same removal.
Those taps are allowed one at a time through granted_taps(), at the coordinates the page itself printed.

2026-11-13 16:40 (run 25 F1 急不可耐 ran ~14 s late): the first step's deployat goes out right after the first
battlestate when its time is near (ark's deployat waits for the cost clock itself), the 1X→2X tap comes after that
step, and every time trigger returns one poll early (the game time one poll took) instead of a fixed 1.5 s.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from bfpilot import emergency_ops as EM
from bfpilot import types as T
from bfpilot.types import PageKind, PopupKind

PLANS_DIR = os.path.join(T.BLACKFLOW_DIR, "battle_plans")
OVERLAY_KEY = "user_rules.auto_replay"
PAUSE_XY = (1200, 50)                    # MAA BattlePause (ark arkbattle.PAUSE_XY)
START_ZONE = ((1080, 667), 70)           # types.FORBIDDEN zone of 开始行动 (H-04); the only other tap allowed here
START_DEFAULT = (1081, 667)
LOW_LIFE = 2                             # life <= this before the battle -> hand over (flag auto_replay_low_life_ok)
POLL_S = 1.0
ENTER_TIMEOUT_S = 120.0                  # 开始行动 -> battle HUD
EVENT_TIMEOUT_S = 240.0                  # kills / READY triggers (wall seconds)
END_TIMEOUT_S = 900.0                    # last step -> battle over
SKILL_RETRY_S = 60.0                     # `skill` says 还没好: retry this long
CLEAR_TILE_WAIT_S = 10.0           # v10 CT-1: after `retreat r,c` the tile must be free within this time
TRIGGER_LEAD_S = 1.5               # a time trigger counts as met this many game seconds before the target
MAX_POLL_LEAD_S = 8.0              # + the game time one battlestate poll took (deploy / skill: ark waits the rest)
FIRST_STEP_NEAR_S = 20.0           # first step a deploy due within this (game s): deployat at once, 2X after it
CONFIRM_XY = (1182, 676)           # squad-pick 「完成: tap 确认@1182,676」 (the page's own value must be near it)
CONFIRM_R = 40
CANCEL_XY = (364, 484)             # 应急干员 leave dialog 取消@364,484 (run 25 F1; rogue8/0054 363,484)
CANCEL_R = 60
PAGE_TRIES = 5                     # observes while waiting for the squad-pick / formation page
DIR_WORD = {"right": "右", "left": "左", "up": "上", "down": "下", "右": "右", "左": "左", "上": "上", "下": "下"}


def _verified_plans(battleflow):
    shared = os.path.join(os.path.dirname(battleflow.PLAY_SUMMARY_PATH), "shared_playbooks.json")
    return battleflow.zero_leak_allowlist() | battleflow.zero_leak_allowlist(shared)


class ReplayRefused(Exception):
    """replay_check: a statement auto-replay never sends."""


class _Abort(Exception):
    """Stop the replay: pause and hand over."""


class _FeatureHandover(_Abort):
    """A stage feature (刺箱子 …) with no user play for it, or not readable: pause, and the battle goes on as a user
    battle with the recorder (battleflow.through_battle), user 2026-11-13 （手动操作偏好）."""


FEATURE_HANDOVER = "autoreplay_feature_handover"


class _BattleOver(Exception):
    """The battle HUD is gone (the battle ended while we were waiting for a trigger)."""


# ------------------------------------------------------------------------------------------------------------
# script allowlist (the transport check for post_replay)
# ------------------------------------------------------------------------------------------------------------
_TIME = r"(?:\d+:)?\d+(?:\.\d+)?"
_TILE = r"\d{1,2},\d{1,2}"
_NAME = r"[^\s;|/:@+\-]{1,16}"
_ALLOWED = [
    re.compile(r"quiet"),
    re.compile(r"battlestate(?: fast)?"),
    re.compile(r"clock(?: reset)?"),
    re.compile(r"see|field|cards"),
    re.compile(rf"deployat {_TIME} {_NAME} {_TILE} [上下左右](?: hold)?"),
    re.compile(rf"waitclock {_TIME}(?: \d+)?"),
    re.compile(rf"skill {_TILE}"),
    re.compile(r"skill stop-mechanist-1of3"),
    # ark #22 (2026-11-12): fire at the cost-clock time; not ready → wait with the panel CLOSED, fire the moment it is
    # (user （手动操作偏好） / 「不要保持在技能页面」)
    re.compile(rf"skillat {_TIME} {_TILE}(?: max=\d+)?"),
    re.compile(rf"waitskill {_TILE}(?: max=\d+)?(?: at={_TIME})?"),
    re.compile(rf"retreat {_TILE}"),
]


def _statements(script: str) -> list[str]:
    from bfpilot.arkclient import statements
    return statements(script)


SPEED_XY = (1099, 46)                    # 1X / 2X toggle (user 2026-11-12 「平常要保持二倍速，不要一直在一倍速」)


_GRANTED: set = set()                    # exact taps allowed for one step (granted_taps); empty otherwise


@contextlib.contextmanager
def granted_taps(*xys):
    """Allow `tap x,y` at exactly these points while the block runs (the 应急干员 removal steps, user 2026-11-13)."""
    pts = [(int(xy[0]), int(xy[1])) for xy in xys if xy]
    new = [p for p in pts if p not in _GRANTED]
    _GRANTED.update(new)
    try:
        yield
    finally:
        for p in new:
            _GRANTED.discard(p)


def _tap_ok(x: int, y: int) -> bool:
    if (x, y) in (PAUSE_XY, SPEED_XY) or (x, y) in _GRANTED:
        return True
    (cx, cy), r = START_ZONE
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def replay_check(script: str) -> None:
    """Raise ReplayRefused unless every statement is on the auto-replay allowlist."""
    sts = _statements(script)
    if not sts:
        raise ReplayRefused("empty script")
    for st in sts:
        s = re.sub(r"\s+", " ", st.strip())
        m = re.fullmatch(r"tap (\d{1,4}),(\d{1,4})", s)
        if m:
            if not _tap_ok(int(m.group(1)), int(m.group(2))):
                raise ReplayRefused(f"`{s}`: auto-replay only taps ⏸ {PAUSE_XY} or 开始行动")
            continue
        if not any(p.fullmatch(s) for p in _ALLOWED):
            raise ReplayRefused(f"`{s}` is not on the auto-replay allowlist")


# ------------------------------------------------------------------------------------------------------------
# plan -> steps
# ------------------------------------------------------------------------------------------------------------
@dataclass
class Step:
    n: int
    kind: str                       # deploy | skill | stop_skill | retreat | clear_tile (v10 CT-1)
    operator: str                   # who (the owner for a summon)
    card: str                       # the ark deploy name (operator, or 召唤物 / a summon name)
    tile: Optional[tuple] = None    # ark 行,列 (row 0 at the bottom)
    direction: Optional[str] = None # 上下左右
    trigger: dict = field(default_factory=dict)   # {'time': s} | {'kills': n} | {'ready': True}
    note: str = ""

    previous_summon_gone: bool = False
    vacated_by: str = ""            # observed departure; verify the tile instead of forcing a retreat
    min_dp: int = 0                # optional recorded cost, checked alongside the live card

    def label(self) -> str:
        t = self.trigger
        when = (f"费用时间 {mmss(t['time'])}" if "time" in t else f"击杀≥{t['kills']}" if "kills" in t
                else "技能就绪" if t.get("ready") else "?")
        where = f"{self.tile[0]},{self.tile[1]}" if self.tile else "?"
        what = {"deploy": f"部署 {self.card} {where} {self.direction or ''}".rstrip(),
                "skill": f"开技能 {self.operator}@{where}",
                "device_skill": f"侦测器反隐@{where}",
                "stop_skill": f"剩一发时停技 {self.operator}@{where}",
                "retreat": f"撤退 {self.card if self.note == '召唤物' else self.operator}@{where}",
                "clear_tile": f"先清格 {self.operator or '?'}@{where}"}[self.kind]
        return f"#{self.n} {what} ({when})"


@dataclass
class Replay:
    entry: dict
    plan: dict
    steps: list
    required: list                  # operators that must be on the formation
    source: str                     # 'user_confirmed' | 'actions'


def mmss(t: float) -> str:
    t = max(0.0, float(t))
    return f"{int(t // 60)}:{t - 60 * int(t // 60):04.1f}"


def _tile(v: Any) -> Optional[tuple]:
    if isinstance(v, (list, tuple)) and len(v) == 2:
        try:
            return int(v[0]), int(v[1])
        except (TypeError, ValueError):
            return None
    return None


def text_trigger(*texts: Any) -> dict:
    """The free-text 'when' / 'trigger' of a user_confirmed step -> a trigger (kills / READY first, then the time)."""
    s = " ".join(str(t) for t in texts if t)
    m = re.search(r"waitkill\s*(\d+)", s) or re.search(r"击杀数?到\s*(\d+)", s)
    if m:
        return {"kills": int(m.group(1))}
    if re.search(r"READY|一好就开|就绪就开|好了就开", s):
        return {"ready": True}
    m = re.search(r"录像\s*[≈~约]?\s*(\d+):(\d{2}(?:\.\d+)?)", s)
    if m:
        return {"time": int(m.group(1)) * 60 + float(m.group(2))}
    return {}


def _norm_trigger(tr: Any) -> dict:
    if not isinstance(tr, dict):
        return {}
    if tr.get("time") is not None:
        return {"time": float(tr["time"])}
    if tr.get("kills") is not None:
        return {"kills": int(tr["kills"])}
    if tr.get("ready"):
        return {"ready": True}
    return {}


def _last_tile(steps: list, op: str) -> Optional[tuple]:
    for s in reversed(steps):
        if s.kind == "deploy" and s.operator == op and s.tile:
            return s.tile
    return None


def steps_from_user_confirmed(uc: dict, entry: dict, *, review_only=False) -> tuple[list, list]:
    """user_confirmed.steps -> (steps, problems).  Triggers: the step's own dict trigger, then the overlay's
    step_triggers[n], then the step's text."""
    over = entry.get("step_triggers") or {}
    cards = entry.get("cards") or {}
    steps, problems = [], []
    for raw in uc.get("steps") or []:
        n = int(raw.get("n") or len(steps) + 1)
        kind = str(raw.get("type") or "")
        op = str(raw.get("operator") or "")
        tr = _norm_trigger(raw.get("trigger")) or _norm_trigger(over.get(str(n))) \
            or text_trigger(raw.get("trigger"), raw.get("when"))
        if not tr:
            problems.append(f"#{n} 没有触发条件")
        min_dp = raw.get("min_dp", 0)
        if type(min_dp) is not int or not 0 <= min_dp <= 99:
            problems.append(f"#{n} 部署费用无效")
            continue
        if kind == "device_skill":
            if not (review_only and uc.get("replay_status") == "learning_only"
                    and uc.get("stage") == "湖中魇" and uc.get("stage_id") == "ro6_e_t_5"
                    and uc.get("variant") == "emergency" and op == "侦测器"
                    and raw.get("skill_name") == "反隐" and raw.get("tile") == [3, 4]
                    and "owner" not in raw and not min_dp):
                problems.append(f"#{n} 未核准的装置技能")
                continue
            steps.append(Step(n, kind, "", op, (3, 4), None, tr, "关卡装置"))
        elif kind == "summon":
            owner = str(raw.get("owner") or "")
            tile = _tile(raw.get("tile"))
            if not tile:
                problems.append(f"#{n} 召唤物没有格子")
                continue
            learning = uc.get("replay_status") == "learning_only"
            card = str(cards.get(str(n)) or (op if learning and op else "召唤物"))
            direction = DIR_WORD.get(str(raw.get("direction") or ""), "左")
            if raw.get("direction") == "none":
                if not (learning and owner == "酒神" and op == "本能的召唤"
                        and raw.get("placement") == "single_drag"):
                    problems.append(f"#{n} 未支持的无方向召唤")
                    continue
                direction = None
            steps.append(Step(n, "deploy", owner or op, card, tile,
                              direction, tr, "召唤物",
                              min_dp=min_dp, previous_summon_gone=raw.get("previous_summon_gone") is True,
                              vacated_by=raw.get("vacated_by") or ""))
        elif kind in ("deploy", "stage_device"):
            tile, d = _tile(raw.get("tile")), DIR_WORD.get(str(raw.get("direction") or ""))
            if (kind == "stage_device" and op == "障碍物" and tile and not raw.get("owner")
                    and uc.get("replay_status") == "learning_only" and uc.get("stage") == "焦土之家"
                    and raw.get("direction") == "none" and raw.get("placement") == "single_drag"):
                steps.append(Step(n, "deploy", "", op, tile, None, tr, "关卡装置", min_dp=min_dp))
                continue
            if not tile or not d:
                problems.append(f"#{n} 部署缺格子或朝向")
                continue
            if raw.get("clear_tile_first") and not (steps and steps[-1].kind == "clear_tile"
                                                    and steps[-1].tile == tile):
                steps.append(Step(n, "clear_tile", str(raw.get("if_occupied_by") or ""), "", tile, None, tr,
                                  "clear_tile_first"))
            if kind == "stage_device" and not op:
                problems.append(f"#{n} 关卡装置缺少卡名")
            steps.append(Step(n, "deploy", "" if kind == "stage_device" else op,
                              str(cards.get(str(n)) or op), tile, d, tr,
                              "关卡装置" if review_only and kind == "stage_device" else "",
                              min_dp=min_dp, vacated_by=raw.get("vacated_by") or ""))
        elif kind == "stop_skill":
            # The recorded STOP is not a normal cast. Never infer one from a running skill.
            if review_only and not entry and uc.get("replay_status") == "learning_only":
                tile = _tile(raw.get("tile"))
                previous = next((s for s in reversed(steps) if s.operator == op and s.tile == tile
                                 and s.kind in ("deploy", "retreat", "skill", "stop_skill")), None)
                if (not tile or not previous or previous.kind != "skill"
                        or not raw.get("gestures") or len(raw.get("frames") or []) < 2):
                    problems.append(f"#{n} 停技缺少开技或触控画面证据")
                    continue
                steps.append(Step(n, kind, op, op, tile, None, tr))
                continue
            if (entry.get("plan_file") != JIBU_EMERGENCY_PLAN or uc.get("stage_id") != "ro6_e_1_3"
                    or uc.get("variant") != "emergency" or op != "机械师" or _tile(raw.get("tile")) != (3, 4)
                    or (uc.get("skills") or {}).get(op) != 1 or raw.get("remaining_ammo") != 1
                    or n != 11 or tr != {"time": 186.0}):
                problems.append(f"#{n} 未授权的手动停技")
                continue
            steps.append(Step(n, kind, op, op, (3, 4), None, tr))
        elif kind in ("skill", "retreat"):
            # user 2026-12-04 遗忘时间: the user retreated 机械师's 结构性原理 (a summon: owner = who must be on the
            # formation, the tile is the summon's own)
            owner = str(raw.get("owner") or "") if kind == "retreat" else ""
            tile = _tile(raw.get("tile")) or (None if owner else _last_tile(steps, op))
            if not tile:
                problems.append(f"#{n} {kind} 找不到 {op} 的格子")
                continue
            steps.append(Step(n, kind, owner or op, op, tile, None, tr, "召唤物" if owner else ""))
        elif kind == "clear_tile":
            tile = _tile(raw.get("tile"))
            if not tile:
                problems.append(f"#{n} 清格没有格子")
                continue
            steps.append(Step(n, "clear_tile", str(raw.get("if_occupied_by") or op or ""), "", tile, None, tr))
        else:
            problems.append(f"#{n} 不认识的动作 {kind!r}")
    problems += tile_conflicts(steps)
    return steps, problems


def tile_conflicts(steps: list) -> list:
    """v10 H3-7 (HANDOFF §3 #7: 远北猎场 #6 结构性原理 and #9 冬时 both on 4,5): a deploy onto a tile still held by an
    earlier deploy (no retreat / clear_tile of that tile in between) → a question for the user; the plan is not
    auto-played until it is answered.  A summon (结构性原理 …) counts as a unit on its tile."""
    occupied: dict = {}
    out = []
    for st in steps:
        if not st.tile:
            continue
        t = tuple(st.tile)
        if st.kind in ("retreat", "clear_tile"):
            occupied.pop(t, None)
        elif st.kind == "deploy":
            prev = occupied.get(t)
            who = st.card if st.card and st.card != "召唤物" else st.operator
            repeated_summon = (st.previous_summon_gone and prev is not None
                               and (prev.operator, prev.card, prev.note) == (st.operator, st.card, "召唤物")
                               and st.note == "召唤物")
            if st.previous_summon_gone and not repeated_summon:
                out.append(f"#{st.n} 同格没有对应的前一次召唤记录")
            recorded_departure = bool(st.vacated_by and prev and prev.card == st.vacated_by)
            if st.vacated_by and not recorded_departure:
                out.append(f"#{st.n} 录像中的离场者和此前部署不符")
            if prev is not None and not (repeated_summon or recorded_departure):
                out.append(f"#{st.n} {who} 部署到 {t[0]},{t[1]}，但 #{prev.n} {prev.card} 还在那里（中间没有撤退/阵亡记录）"
                           f"—— 请用户确认是哪一个读错了")
            occupied[t] = st
    return out


def steps_from_actions(plan: dict, entry: dict) -> tuple[list, list]:
    """The recorder's actions[] (no user_confirmed block): time = trigger.dp_time, else elapsed_s."""
    over = entry.get("step_triggers") or {}
    steps, problems = [], []
    for a in plan.get("actions") or []:
        n = int(a.get("seq") or len(steps) + 1)
        kind, op = str(a.get("type") or ""), str(a.get("operator") or "")
        t = a.get("trigger") or {}
        tr = _norm_trigger(over.get(str(n)))
        if not tr:
            tt = t.get("dp_time", t.get("elapsed_s"))
            tr = {"time": float(tt)} if tt is not None else {}
        if not tr:
            problems.append(f"#{n} 没有时间")
        tile = _tile(a.get("tile"))
        if kind in ("deploy", "summon"):
            d = DIR_WORD.get(str(a.get("direction") or "")) or ("左" if kind == "summon" else None)
            if not tile or not d:
                problems.append(f"#{n} 部署缺格子或朝向")
                continue
            if a.get("clear_tile_first") and not (steps and steps[-1].kind == "clear_tile"
                                                  and steps[-1].tile == tile):
                steps.append(Step(n, "clear_tile", str(a.get("if_occupied_by") or ""), "", tile, None, tr,
                                  "clear_tile_first"))
            steps.append(Step(n, "deploy", op, "召唤物" if kind == "summon" else op, tile, d, tr))
        elif kind in ("skill", "retreat"):
            tile = tile or _last_tile(steps, op)
            if not tile:
                problems.append(f"#{n} {kind} 没有格子")
                continue
            steps.append(Step(n, kind, op, op, tile, None, tr))
        elif kind == "clear_tile":
            if not tile:
                problems.append(f"#{n} 清格没有格子")
                continue
            steps.append(Step(n, "clear_tile", str(op or a.get("if_occupied_by") or ""), "", tile, None, tr))
        else:
            problems.append(f"#{n} 不认识的动作 {kind!r}")
    # v10 CT-1: a clear_tile step without its own time takes the following deploy's trigger
    for i, st in enumerate(steps):
        if st.kind == "clear_tile" and not st.trigger:
            nxt = next((x for x in steps[i + 1:] if x.kind == "deploy" and x.tile == st.tile), None)
            if nxt is not None and nxt.trigger:
                st.trigger = dict(nxt.trigger)
    problems = [p for p in problems if not (p.endswith("没有时间") and any(
        x.kind == "clear_tile" and x.trigger and p.startswith(f"#{x.n} ") for x in steps))]
    problems += tile_conflicts(steps)
    return steps, problems


def load_plan(entry: dict, plans_dir: Optional[str] = None) -> tuple[Optional[dict], str]:
    name = str(entry.get("plan_file") or "")
    if not name or os.path.basename(name) != name or not name.endswith(".json"):
        return None, f"plan_file 不合法: {name!r}"
    if entry.get("opening_playbook"):
        # The recorder can replace the undated main file with a different variant.
        # Only the independently saved playbook contains the user's corrected actions.
        try:
            with open(os.path.join(plans_dir or PLANS_DIR, "user_confirmed", name), encoding="utf-8") as f:
                uc = json.load(f)
            if (not isinstance(uc, dict) or uc.get("stage") != entry["stage"]
                    or uc.get("variant") != entry["variant"] or uc.get("result_outcome") != "win"
                    or not uc.get("steps")):
                return None, "独立打法的关卡、版本或胜局记录不匹配"
            return {"stage_name": uc["stage"], "user_confirmed": uc, "result": {"outcome": "win"}}, ""
        except (OSError, ValueError):
            return None, "读取独立打法失败"
    path = os.path.join(plans_dir or PLANS_DIR, name)
    try:
        with open(path, encoding="utf-8") as f:
            plan = json.load(f)
    except (OSError, ValueError) as e:
        return None, f"读不了 {name}: {type(e).__name__}"
    # 2026-11-12: the user's confirmed steps live in battle_plans/user_confirmed/<plan_file> — a file the recorder
    # never writes (a recorder merge of a later win had replaced the plan and dropped user_confirmed).  It wins.
    uc_path = os.path.join(plans_dir or PLANS_DIR, "user_confirmed", name)
    try:
        with open(uc_path, encoding="utf-8") as f:
            uc = json.load(f)
        if isinstance(uc, dict) and uc.get("steps"):
            plan = dict(plan)
            plan["user_confirmed"] = uc
            if uc.get("result_outcome"):
                plan["result"] = {**(plan.get("result") or {}), "outcome": uc["result_outcome"]}
    except (OSError, ValueError):
        pass
    return plan, ""


def build_replay(entry: dict, plans_dir: Optional[str] = None) -> tuple[Optional[Replay], str]:
    plan, why = load_plan(entry, plans_dir)
    if plan is None:
        return None, why
    if plan.get("stage_name") and plan.get("stage_name") != entry.get("stage"):
        return None, f"打法文件是 {plan.get('stage_name')}，不是 {entry.get('stage')}"
    res = plan.get("result") or {}
    if res.get("outcome") not in (None, "win"):
        return None, "打法文件不是胜利记录"
    uc = plan.get("user_confirmed")
    if entry.get("plan_file") == JIBU_NORWELL_PLAN:
        if not _norwell_plan_ok(uc, entry):
            return None, "急不可耐三人版的授权、费用轴或动作未能核实"
        # Preserve the original kill observations. Kills 0/0/0 cannot
        # distinguish deployment, summoning and the first skill.
        uc = dict(uc, steps=[dict(s, trigger={"time": s["dp_clock"]}) for s in uc["steps"]])
        plan = dict(plan, user_confirmed=uc)
    if entry.get("replay_status") == "learning_only" or (
            isinstance(uc, dict) and uc.get("replay_status") == "learning_only"):
        return None, "仅供学习的记录，交给玩家"
    # A confirmed result may have only touch timings. Never fill its missing
    # cost-clock triggers from overlay defaults or an older team.
    if entry.get("replay_status") == "pending" or (isinstance(uc, dict) and uc.get("replay_status") == "pending"):
        return None, "本场零漏已记录，技能、费用钟或箱位证据待核对，交给玩家"
    if isinstance(uc, dict) and uc.get("steps"):
        steps, problems, src = *steps_from_user_confirmed(uc, entry), "user_confirmed"
    else:
        steps, problems, src = *steps_from_actions(plan, entry), "actions"
    if problems:
        return None, "打法不能完整重放: " + "；".join(problems)
    if not steps:
        return None, "打法里没有动作"
    req = list(entry.get("require_ops") or [])
    for s in steps:
        if s.operator and s.operator not in req:
            req.append(s.operator)
    return Replay(entry, plan, steps, req, src), ""


# ------------------------------------------------------------------------------------------------------------
# matching
# ------------------------------------------------------------------------------------------------------------
def _base(s: Any) -> str:
    s = re.sub(r"\s+", "", str(s or ""))
    s = re.sub(r"Lv\d+$", "", s)
    return re.sub(r"[(（][^)）]*[)）]", "", s)


def entries(pd: Any) -> list:
    v = None
    if pd is not None:
        try:
            v = pd.get(OVERLAY_KEY, None)
        except Exception:
            v = None
    return [e for e in (v or []) if isinstance(e, dict)]


def approved(entry: dict) -> bool:
    return (not entry.get("manual_only") and entry.get("enabled", True) is not False and entry.get("replay_status") != "pending"
            and "用户" in str(entry.get("approved") or ""))


def manual_variant(env, stage, variant):
    """A player's latest handoff preference applies to all teams for this variant."""
    return any(e.get("stage") == stage and e.get("variant") == variant and e.get("manual_only") is True
               for e in entries(getattr(env, "pd", None)))


def entry_features(e: dict) -> frozenset:
    return frozenset(str(f) for f in (e.get("features") or []))


def match(pd: Any, page: Any, bc: dict, variant: str, squad_name: Optional[str] = None,
          plans_dir: Optional[str] = None, features: Optional[frozenset] = None,
          candidates=None) -> tuple[Optional[Replay], str]:
    """-> (Replay, '') or (None, why).  why == '' means 'no entry for this stage' (silent).
    features: the stage objects seen on the field (stage_features probe, after the battle started).  None = not
    probed yet (formation page): entries without features come first.  A set: only entries whose `features`
    equal it (user 2026-11-13: the 刺箱子 version of 遗忘时间 is a different play from the normal one)."""
    stage = bc.get("stage")
    cands = [e for e in (entries(pd) if candidates is None else candidates) if e.get("stage") == stage and approved(e)]
    if not stage or not cands:
        return None, ""
    if features is None:
        cands.sort(key=lambda e: len(entry_features(e)))
    else:
        cands = [e for e in cands if entry_features(e) == features]
        if not cands:
            return None, f"这局有 {'、'.join(sorted(features)) or '（没有特殊物件）'}，没有对应的用户打法"
    fp = getattr(page, "payload", None)
    members = {_base(m.name) for m in (getattr(fp, "members", None) or [])}
    whys = []
    for e in cands:
        if str(e.get("variant") or "normal") != variant:
            whys.append(f"{e.get('opening') or ''}: 这场是 {variant}，打法只管 {e.get('variant') or 'normal'}")
            continue
        sq = e.get("squad_names")
        if sq and squad_name not in sq:
            whys.append(f"{e.get('opening') or ''}: 分队 {squad_name} 不在 {sq}")
            continue
        rp, why = build_replay(e, plans_dir)
        if rp is None:
            whys.append(f"{e.get('opening') or ''}: {why}")
            continue
        # user 2026-11-12 run 22: the formation OCR read 予愿安洁莉娜 as 「安洁莉娜」 → a member name that is the tail
        # (≥3 glyphs) of a required name counts as that operator
        missing = [op for op in rp.required if _base(op) not in members and not any(
            len(m) >= 3 and _base(op).endswith(m) for m in members)]
        if missing:
            whys.append(f"{e.get('opening') or ''}: 编队里没有 {'、'.join(missing)}")
            continue
        return rp, ""
    return None, "；".join(whys) or "没有可用的条目"


def ark_script(step: Step, t_now: Optional[float] = None) -> str:
    """The battle command of one step (the trigger wait is separate)."""
    r, c = step.tile
    if step.kind == "device_skill":
        if (r, c) != (3, 4) or step.card != "侦测器":
            raise ValueError("未知装置技能")
        return "skill 3,4"
    if step.kind == "deploy":
        t = step.trigger.get("time")
        t = t if t is not None else (t_now or 0.0)
        return f"deployat {mmss(t)} {step.card} {r},{c} {step.direction}"
    if step.kind == "stop_skill" and step.operator == "机械师" and (r, c) == (3, 4):
        return "skill stop-mechanist-1of3"
    return f"{step.kind} {r},{c}"


def plan_commands(rp: Replay) -> list[str]:
    """Human-readable command sequence (README / logs): trigger waits as the ark command they correspond to."""
    out = []
    for s in rp.steps:
        t = s.trigger
        if s.kind == "deploy":
            if "time" not in t:
                out.append(f"waitkill {t['kills']}" if "kills" in t else "(等技能就绪)")
            out.append(ark_script(s, None))
            continue
        if "time" in t:
            out.append(f"waitclock {mmss(t['time'])}")
        elif "kills" in t:
            out.append(f"waitkill {t['kills']}")
        else:
            out.append(f"(battlestate 轮询到 {s.tile[0]},{s.tile[1]} 技能就绪)")
        out.append(ark_script(s))
    return out


# ------------------------------------------------------------------------------------------------------------
# the run
# ------------------------------------------------------------------------------------------------------------
def _emit(env: Any, line: str) -> None:
    from bfpilot import battleflow as BF
    BF._emit(env, "[auto-replay] " + line)


def _int(v: Any) -> Optional[int]:
    m = re.match(r"\s*(\d+)", str(v)) if v is not None else None
    return int(m.group(1)) if m else None


def parse_state(text: str) -> Optional[dict]:
    for ln in (text or "").splitlines():
        if ln.startswith("# state "):
            try:
                return json.loads(ln[len("# state "):])
            except ValueError:
                return None
    return None


def fail_text(text: str) -> Optional[str]:
    for ln in (text or "").splitlines():
        if ln.startswith("FAIL"):
            return ln
    return None


class Runner:
    def __init__(self, env: Any, rp: Replay, *, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time):
        self.env, self.rp, self.sleep, self.clock = env, rp, sleep, clock
        self.client = env.client
        self.life0: Optional[int] = None
        self.expected_shielded_life: Optional[int] = None
        self.low_life = 0
        self.gone = 0
        self.last: Optional[dict] = None
        self.done: list[str] = []
        self.seen: tuple = ()

    # -- transport --------------------------------------------------------------------------------------------
    def send(self, script: str, timeout: Optional[float] = None, quiet: bool = False) -> str:
        replay_check(script)
        # A state sample is reusable only until the next command.
        self.last = None
        if not quiet:
            _emit(self.env, f"→ {script}")
        text = self.client.post_replay(script, timeout=timeout)
        first = next((ln for ln in (text or "").splitlines() if ln.startswith(("ok ", "FAIL"))), "")
        if first:
            _emit(self.env, f"← {first[:300]}")
        return text or ""

    def state(self, fast: bool = True) -> Optional[dict]:
        return parse_state(self.send("battlestate fast" if fast else "battlestate", timeout=30, quiet=True))

    # -- monitoring --------------------------------------------------------------------------------------------
    def set_map_life(self, life, shield):
        # The map shows two numbers. The combat HUD may already include the shield.
        # A stale shield count by itself must never cause a pause.
        self.life0 = life
        self.expected_shielded_life = life + shield if life and shield and shield > 0 else None

    def poll(self) -> dict:
        """One read-only battlestate: life / leak check, battle-over check.  Returns the state."""
        bs = self.state()
        in_battle = bool(bs) and bool(bs.get("in_battle") or bs.get("cost"))
        if not in_battle:
            self.low_life = 0
            self.gone += 1
            if self.gone >= 2:
                raise _BattleOver()
            return bs or {}
        self.gone = 0
        self.last = bs
        seen = (bs.get("kills"), bs.get("life"))
        if seen != self.seen:                          # log the HUD only when it changes (polls are ~1/s)
            self.seen = seen
            t = self.clock_t(bs)
            _emit(self.env, f"  击杀 {seen[0]} 生命 {seen[1]} 费用时间 {mmss(t) if t is not None else '?'}")
        life = _int(bs.get("life"))
        if life is None:
            self.low_life = 0
        else:
            if self.life0 is None or (bs.get("in_battle") and life == self.expected_shielded_life):
                self.life0 = life
                self.expected_shielded_life = None
            if life < self.life0:
                self.low_life += 1
                if self.low_life >= 2:              # two reads in a row: one misread never stops the replay
                    raise _Abort(f"战斗生命值连续两次低于开局值（{self.life0}→{life}），请接手核对漏怪情况")
            else:
                self.low_life = 0
        return bs

    @staticmethod
    def clock_t(bs: dict) -> Optional[float]:
        ck = bs.get("clock") if isinstance(bs, dict) else None
        if isinstance(ck, dict) and ck.get("t") is not None and "error" not in ck:
            try:
                return float(ck["t"])
            except (TypeError, ValueError):
                return None
        return None

    def wait_trigger(self, step: Step) -> Optional[float]:
        """Poll until the trigger is (nearly) met.  Returns the last clock reading.
        Time trigger of a deploy / skill (ark's deployat / skillat wait for the exact cost-clock time themselves):
        met when the NEXT poll would overshoot, i.e. TRIGGER_LEAD_S + the game time the last poll took (≤
        MAX_POLL_LEAD_S).  Run 25 F1: a poll took ~2.7 s wall = ~5.5 game s at 2X, so a fixed 1.5 s lead let a step
        start up to a whole poll late.  Retreat / clear_tile keep the fixed lead (nothing in ark waits for them)."""
        tr = step.trigger
        t0 = self.clock()
        if "time" in tr:
            target = float(tr["time"])
            limit = max(60.0, target * 3 + 60.0)
        else:
            target, limit = None, EVENT_TIMEOUT_S
        ark_waits = step.kind in ("deploy", "skill")
        prev_t: Optional[float] = None
        ready_seen = 0
        while True:
            bs = self.poll()
            t = self.clock_t(bs)
            if target is not None and t is not None:
                lead = TRIGGER_LEAD_S
                if ark_waits and prev_t is not None:
                    lead += min(max(t - prev_t, 0.0), MAX_POLL_LEAD_S)
                if t >= target - lead:
                    return t
                prev_t = t
            if "kills" in tr and (_int(bs.get("kills")) or 0) >= int(tr["kills"]):
                return t
            if tr.get("ready"):
                hit = any(u.get("ready") and (u.get("r"), u.get("c")) == tuple(step.tile)
                          for u in bs.get("units") or [])
                ready_seen = ready_seen + 1 if hit else 0
                if ready_seen >= 2:                  # two reads in a row (not a stale mark right after a skill)
                    return t
            if self.clock() - t0 > limit:
                raise _Abort(f"{step.label()}: 等了 {int(limit)} 秒触发条件没到（暂停着 / 读不到 HUD?）")
            delay = POLL_S
            if target is not None and t is not None:
                speed = 2 if bs.get("speed") == "2X" else 1
                delay = min(POLL_S, max(0.08, (target-t-lead)/speed - 0.25))
            self.sleep(delay)

    # -- actions -----------------------------------------------------------------------------------------------
    def wait_deploy_cost(self, step: Step) -> None:
        # Run even on the first-step fast path. A time trigger cannot establish available DP.
        deadline = self.clock() + 25
        sample = self.last
        while self.clock() < deadline:
            bs = sample or self.poll()
            sample = None
            dp = _int(bs.get("cost"))
            cards = [c for c in bs.get("bar") or []
                     if (c.get("token") or c.get("summon_name") or c.get("name")) == step.card]
            if len(cards) == 1 and bs.get("in_battle") and not bs.get("panel") and not cards[0].get("raised"):
                card = cards[0]
                cost = _int(card.get("cost"))
                if (card.get("state") == "可放" and dp is not None and cost is not None
                        and 0 <= cost <= 99 and max(step.min_dp, cost) <= dp <= 99):
                    return
            if bs.get("paused"):
                break
            self.sleep(0.12)
        raise _Abort(f"{step.label()}：未能核实卡片可放且费用充足")

    def do_deploy(self, step: Step, t_now: Optional[float]) -> None:
        if step.min_dp or (step.operator and step.card == step.operator and step.card in self.rp.required):
            self.wait_deploy_cost(step)
        if step.previous_summon_gone or step.vacated_by:
            field = self.state(fast=False) or {}
            units = field.get("units") or []
            if (not field.get("in_battle") or field.get("panel") or not units
                    or any((u.get("r"), u.get("c")) == step.tile for u in units)):
                raise _Abort(f"{step.label()}: 无法确认{step.vacated_by or '第一只召唤物'}已经离场")
        text = self.send(ark_script(step, t_now), timeout=90)
        f = fail_text(text)
        if f:
            raise _Abort(f"{step.label()}: {f}")
        if "已部署 ✓" not in text:
            raise _Abort(f"{step.label()}: 没放下（ark: {text.strip()[:200]}）")
        if "点了继续但还显示暂停中" in text:
            raise _Abort(f"{step.label()}: 放下了，但继续没点成（还显示暂停中）")

    def do_skill(self, step: Step) -> None:
        # ark #22: one command does it all — at the user's cost-clock time fire; not ready → wait with the panel
        # closed and fire the instant it is ready (no round trips, no re-selecting).  Older arkd → the loop below.
        tile = f"{step.tile[0]},{step.tile[1]}"
        script = (f"skillat {mmss(step.trigger['time'])} {tile} max=60" if "time" in step.trigger
                  else f"waitskill {tile} max={int(EVENT_TIMEOUT_S)}" if step.trigger.get("ready") else None)
        if script:
            text = self.send(script, timeout=EVENT_TIMEOUT_S + 300)
            f = fail_text(text)
            if self.rp.entry.get("plan_file") == JIBU_EMERGENCY_PLAN and step.operator == "褐果":
                # An already active bar is not evidence of spending the next charge.
                if f or "褐果" not in text or not any(proof in text for proof in (
                        "✓ 目标格出现橙色技能条", "✓ 目标格连续两帧技力回落且不再就绪")):
                    raise _Abort(f"{step.label()} 未确认本次消耗充能，未补点")
            if not f:
                return
            if "正在放" in f and not step.trigger.get("ready"):
                _emit(self.env, f"{step.label()}: 技能已经在放（没再点）")
                return
            if "unknown command" not in f and "不认识" not in f:
                raise _Abort(f"{step.label()}: {f}")
        t0 = self.clock()
        if "time" in step.trigger:
            f = fail_text(self.send(f"waitclock {mmss(step.trigger['time'])}", timeout=90))
            if f:
                raise _Abort(f"{step.label()}: {f}")
        ready_step = bool(step.trigger.get("ready"))
        limit = EVENT_TIMEOUT_S if ready_step else SKILL_RETRY_S
        while True:
            text = self.send(f"skill {step.tile[0]},{step.tile[1]}", timeout=60)
            f = fail_text(text)
            if not f:
                return
            if "正在放" in f and not ready_step:
                _emit(self.env, f"{step.label()}: 技能已经在放（没再点）")
                return
            if "还没好" not in f and "正在放" not in f:
                raise _Abort(f"{step.label()}: {f}")
            if self.clock() - t0 > limit:
                raise _Abort(f"{step.label()}: {int(limit)} 秒内技能一直没好: {f}")
            # user 2026-11-12 「干员如果不开技能的话不要保持在技能页面」: ark closed the panel; do NOT re-select
            # every second — read the SP from the reply and wait on the cost clock until it is due (2× safe)
            m = re.search(r"SP (\d+)/(\d+)", f)
            t_now = self.clock_t(self.poll())
            if m and t_now is not None:
                due = t_now + max(0.5, int(m.group(2)) - int(m.group(1)))
                g = fail_text(self.send(f"waitclock {mmss(due)}", timeout=120))
                if g:
                    raise _Abort(f"{step.label()}: {g}")
            elif ready_step:
                # 'a READY mark' was a stale read (the previous skill still running / SP not full): wait again
                self.sleep(POLL_S * 2)
                self.wait_trigger(step)
            else:
                self.sleep(POLL_S * 1.5)
                self.poll()

    def do_clear_tile(self, step: Step) -> None:
        """v10 CT-1 (pilot_specs_pending/clear_tile_rule.md, user 2026-11-11 09:20): the recorded unit died on this
        tile; if a unit still stands there now, retreat it first (only the one the plan names), then the deploy."""
        bs = self.poll()
        tile = tuple(step.tile)
        occ = [u for u in bs.get("units") or [] if (u.get("r"), u.get("c")) == tile]
        where = f"{tile[0]},{tile[1]}"
        if not occ:
            _emit(self.env, f"{where} 已经空了（录像里阵亡的那位这次也没了），跳过")
            return
        want = step.operator or ""
        u = occ[0]
        name = _base(u.get("name") or "")
        if want and not want.startswith("?") and name and _base(want) != name:
            raise _Abort(f"{step.label()}: {where} 上是 {u.get('name')}，不是计划里的 {want}（场面和录像对不上）")
        text = self.send(f"retreat {where}", timeout=60)
        f = fail_text(text)
        if f and not any(w in f for w in ("没有", "空")):
            raise _Abort(f"{step.label()}: {f}")
        t0 = self.clock()
        while self.clock() - t0 <= CLEAR_TILE_WAIT_S:
            bs = self.poll()
            if not any((x.get("r"), x.get("c")) == tile for x in bs.get("units") or []):
                return
            self.sleep(POLL_S)
        raise _Abort(f"{step.label()}: {where} 撤了还占着")

    def do_stop_skill(self, step: Step) -> None:
        rec = self.env.state.flags.get("auto_replay_last") or {}
        bs = self.last or {}
        if (self.rp.entry.get("plan_file") != JIBU_EMERGENCY_PLAN or rec.get("plan") != JIBU_EMERGENCY_PLAN
                or rec.get("variant") != "emergency" or rec.get("verified_layout") != "empty"
                or bs.get("stage") != "急不可耐" or bs.get("kills") != "13/16"
                or bs.get("panel") or bs.get("paused") or not bs.get("in_battle")):
            raise _Abort("未核实紧急急不可耐无箱及 13/16，未停技")
        result = self.send(ark_script(step), timeout=30)
        if fail_text(result) or "停技已核实 ✓" not in result:
            raise _Abort(f"{step.label()} 停技未确认，交给玩家")

    def do_retreat(self, step: Step) -> None:
        text = self.send(f"retreat {step.tile[0]},{step.tile[1]}", timeout=60)
        f = fail_text(text)
        if self.rp.entry.get("plan_file") == JIBU_EMERGENCY_PLAN and "✓ 格子空了" not in text:
            raise _Abort("未核实 3,3 的结构性原理已经撤回")
        if f:
            raise _Abort(f"{step.label()}: {f}")

    def pause(self) -> str:
        """Pause for the user: one tap on ⏸ only when battlestate reads a running battle."""
        try:
            bs = self.state(fast=False)
        except Exception as e:
            return f"读不了战斗状态（{type(e).__name__}），没点暂停"
        if not bs or not (bs.get("in_battle") or bs.get("cost")):
            return "不在战斗画面，没点暂停"
        if bs.get("paused"):
            return "游戏已经停在暂停中"
        try:
            self.send(f"tap {PAUSE_XY[0]},{PAUSE_XY[1]}", timeout=30)
            self.sleep(0.6)
            bs2 = self.state(fast=False)
        except Exception as e:
            return f"点暂停时出错（{type(e).__name__}）：请马上看一眼游戏"
        return "已点暂停（右上 ⏸），游戏停在暂停中" if bs2 and bs2.get("paused") \
            else "点了 ⏸ 但没确认到“暂停中”：请马上看一眼游戏"

    def ensure_2x(self, bs: Optional[dict] = None) -> None:
        """user 2026-11-12 「平常要保持二倍速」: one tap on the speed toggle when battlestate reads 1X (the cost
        clock is game time, so every DP-timed step is unaffected).  bs: a reading just taken (no extra poll)."""
        bs = bs if bs is not None else self.poll()
        if str(bs.get("speed") or "").upper() == "1X":
            self.send(f"tap {SPEED_XY[0]},{SPEED_XY[1]}", timeout=30)
            self.sleep(0.5)
            bs2 = self.poll()
            _emit(self.env, f"倍速 → {bs2.get('speed')}")

    def _speed(self, bs: Optional[dict] = None) -> None:
        try:
            self.ensure_2x(bs)
        except _BattleOver:
            raise
        except Exception as e:                       # noqa: BLE001 - speed is a convenience, never a stop
            _emit(self.env, f"二倍速没开成: {type(e).__name__}")

    def first_step_now(self, t: Optional[float]) -> bool:
        """The first step is a time-triggered deploy due within FIRST_STEP_NEAR_S of the clock now: send its deployat
        at once (ark waits for the time itself) and toggle 2X after it.  Run 25 F1 急不可耐: 0:01.4 read, then a speed
        poll + tap (1.6 s) + 2 more polls → deployat saw 0:18.9 for a 0:06.0 step."""
        steps = self.rp.steps
        if not steps or steps[0].kind != "deploy" or "time" not in steps[0].trigger:
            return False
        return float(steps[0].trigger["time"]) - (t or 0.0) <= FIRST_STEP_NEAR_S

    def timeline(self, *, completed=0, skipped=()) -> None:
        if completed:
            if (not 0 < completed < len(self.rp.steps)
                    or self.done != [s.label() for s in self.rp.steps[:completed] if s.n not in skipped]):
                raise _Abort("续打步骤和已确认的记录不一致")
            first_now = False  # never reset the live cost clock midway through a replay
        else:
            bs = self.poll()
            t = self.clock_t(bs)
            if t is not None and t > 30.0:
                _emit(self.env, f"费用时钟读到 {mmss(t)}（刚开打不可能），clock reset")
                self.send("clock reset", timeout=30)
                t = None
            first_now = self.first_step_now(t)
            if not first_now:
                self._speed(bs)
        for i, step in enumerate(self.rp.steps[completed:], completed):
            _emit(self.env, f"等 {step.label()}")
            if i == 0 and first_now:
                _emit(self.env, "  第一步时间就在眼前：直接发 deployat（ark 自己等到费用时间），这步之后再开二倍速")
                t_now = t
            else:
                t_now = self.wait_trigger(step)
            if step.kind == "deploy":
                self.do_deploy(step, t_now)
            elif step.kind == "skill":
                try:
                    self.do_skill(step)
                except _Abort as exc:
                    # Chestnut S1 has two separately timed presses. A sent
                    # press is never retried, nor counted as a confirmed cast.
                    if not self.uncertain_charge(step, str(exc)):
                        raise
                    rec = self.env.state.flags["auto_replay_last"]
                    rec.setdefault("unverified_skills", []).append(step.n)
                    _emit(self.env, f"第 {step.n} 步只点了一次，充能消耗未核实，按原时钟继续。")
                    continue
            elif step.kind == "stop_skill":
                self.do_stop_skill(step)
            elif step.kind == "clear_tile":
                self.do_clear_tile(step)
            else:
                self.do_retreat(step)
            self.done.append(step.label())
            _emit(self.env, f"✓ {step.label()}")
            if i == 0 and first_now:
                self._speed()

    def uncertain_charge(self, step, message):
        if (step.n not in (5,6) or step.operator!="褐果" or tuple(step.tile)!=(2,3)
                or self.rp.entry.get("plan_file")!="急不可耐_20261204.json"
                or "褐果: 已点一次，未核实充能消耗" not in message):
            return False
        rec = self.env.state.flags.get("auto_replay_last") or {}
        if rec.get("plan")!="急不可耐_20261204.json" or rec.get("features")!=[]:
            return False
        bs = self.state(fast=False) or {}
        now = self.clock_t(bs)
        return (bs.get("stage")=="急不可耐" and not bs.get("panel") and not bs.get("paused")
                and (bs.get("clock") or {}).get("exact") and now is not None
                and step.trigger["time"] <= now <= self.rp.steps[step.n].trigger["time"]+2
                and any((u.get("r"),u.get("c"))==(2,3) and u.get("name")=="褐果"
                        and u.get("sure") and not u.get("unseen") and u.get("facing")=="右"
                        for u in bs.get("units",[])))

    def watch_to_end(self) -> None:
        t0 = self.clock()
        while self.clock() - t0 < END_TIMEOUT_S:
            self.poll()
            self.sleep(POLL_S * 2)
        raise _Abort(f"打完最后一步后 {int(END_TIMEOUT_S)} 秒战斗还没结束")


# ------------------------------------------------------------------------------------------------------------
# stage features: random stage objects that change the play (user 2026-11-13, run 23 遗忘时间:
# 「因为这关有刺箱子，在红门下面，脚本要能识别那个此项…和先前那个打法区分开来」（手动操作偏好）)
# ------------------------------------------------------------------------------------------------------------
FEATURES_KEY = "user_rules.stage_features"
ARK_PY = str(Path(__file__).resolve().parents[3] / "runtime" / "python.exe")
if not os.path.isfile(ARK_PY):
    ARK_PY = os.path.join(os.path.expanduser("~"), ".arkfast", "venv", "Scripts", "python.exe")
PROBE_PY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "tile_probe.py")
PROBE_TRIES = 3


def stage_feature_checks(pd: Any, stage: Optional[str]) -> list:
    v = None
    if pd is not None and stage:
        try:
            v = pd.get(FEATURES_KEY, None)
        except Exception:
            v = None
    return [c for c in ((v or {}).get(stage) or []) if isinstance(c, dict)] if isinstance(v, dict) else []


def _shot_path(text: str) -> Optional[str]:
    m = re.search(r"\bshot[ \t]+([^\r\n]+?\.(?:jpg|png))(?=[ \t]+\(|[ \t]*\r?$)", text or "", re.M | re.I)
    return m.group(1) if m else None


def run_probe(shot: str, baseline: str, xy: Any) -> Optional[float]:
    """tools/tile_probe.py under the ark venv (cv2) -> mean grey diff of the tile ROI, None on any error."""
    import subprocess
    try:
        r = subprocess.run([ARK_PY, "-I", PROBE_PY, shot, baseline, f"{int(xy[0])},{int(xy[1])}"],
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        return float(json.loads(r.stdout.strip().splitlines()[-1])["diff"])
    except Exception:
        return None


UPPER_BOX_LAYOUT = "急不可耐_5,3"


def upper_box_plan(rec):
    return (rec.get("stage") == "急不可耐" and rec.get("variant") == "normal"
            and rec.get("plan") == "急不可耐_20261204.json")


def allowed_layouts(check, floor, *, receipt=None):
    """F1 normally requires an empty layout. Only the authorized play can use the upper box."""
    refs = check.get("approved_layouts", ())
    if floor == 1:
        empty = [ref for ref in refs if os.path.basename(ref).endswith("_无箱.jpg.npz")]
        if empty and receipt and upper_box_plan(receipt) and check.get("for_plans") == [receipt["plan"]]:
            return empty + list(check.get("first_floor_upper_box", ()))
        return empty
    return list(refs)


YIWANG_PLAN = "遗忘时间_双箱_20261226.json"
YIWANG_E2_PLAN = "遗忘时间_精二机械师_20261227.json"
YIWANG_E2_RECORDING = "遗忘时间.20261227-1156.json"
YIWANG_E2_MINIMUM = {"机械师": 2, "卡达": 2, "褐果": 1}
YIWANG_DATED = "遗忘时间.20261226-2006.json"
GUANSHUI_DATED = "灌水贤者.20261227-0817.json"
GUANSHUI_PLAN = "灌水贤者_双箱_20261227.json"
GUANSHUI_EMPTY = "灌水贤者_机械师卡达_20261224.json"
GUANSHUI_LAYOUT = "灌水贤者_普通箱4,7+刺箱1,3"
GUANSHUI_SLOTS = frozenset(("箱位4,7", "箱位1,3"))
GUANSHUI_SKILLS = {"机械师": 2, "卡达": 2, "褐果": 1}
GUANSHUI_POINTS = [[891, 200], [462, 479], [904, 283], [1047, 353]]
GUANSHUI_BASELINES = ("灌水贤者_start.jpg.npz", "灌水贤者_双箱.jpg.npz")


def _guanshui_layout(scores):
    # Normal upper box, lower thorn box, empty middle and static high ground.
    # A large difference from bare terrain alone is never a positive match.
    if (not isinstance(scores, list) or len(scores) != 2 or any(
            not isinstance(row, list) or len(row) != 4
            or any(type(x) not in (int, float) or not 0 <= x <= 255 for x in row)
            or row[2] > 6 or row[3] > 4 for row in scores)):
        return None
    empty, pair = scores
    if max(empty[:2]) <= 6 and min(pair[:2]) >= 30:
        return frozenset()
    if min(empty[:2]) >= 35 and max(pair[:2]) <= 11:
        return GUANSHUI_SLOTS
    return None


def _guanshui_trio(st):
    return (st.floor == 1 and len(st.squad or []) == 3
            and {_base(o.name) for o in st.squad if not o.away and not o.hired} == set(GUANSHUI_SKILLS))


def _guanshui_candidate(env, page, rp, receipt, feats, plans_dir):
    from bfpilot import battleflow as BF
    if (feats != GUANSHUI_SLOTS or receipt.get("verified_layout") != GUANSHUI_LAYOUT
            or receipt.get("stage") != "灌水贤者" or receipt.get("variant") != "normal"
            or receipt.get("plan") != GUANSHUI_EMPTY or rp.entry.get("plan_file") != GUANSHUI_EMPTY
            or receipt.get("checked_skills") != GUANSHUI_SKILLS or not _guanshui_trio(env.state)
            or not all(opening_member(page, name) for name in GUANSHUI_SKILLS)
            or len(page.payload.members) != 3 or GUANSHUI_DATED not in _verified_plans(BF)):
        return None
    rows = [e for e in entries(env.pd) if e.get("plan_file") == GUANSHUI_PLAN
            and e.get("stage") == "灌水贤者" and e.get("stage_id") == "ro6_n_1_4"
            and e.get("variant") == "normal" and e.get("opening_playbook") is True
            and e.get("box_layout") == GUANSHUI_LAYOUT and e.get("skills") == GUANSHUI_SKILLS
            and entry_features(e) == feats and e.get("cite") == GUANSHUI_DATED]
    if len(rows) != 1:
        return None
    candidate = dict(rows[0], enabled=True)
    saved, _ = build_replay(candidate, plans_dir)
    if not saved or set(saved.required) != set(GUANSHUI_SKILLS):
        return None
    uc = saved.plan.get("user_confirmed") or {}
    if (uc.get("skills") != GUANSHUI_SKILLS or uc.get("elite") != dict.fromkeys(GUANSHUI_SKILLS, 1)
            or uc.get("dated_plan") != GUANSHUI_DATED or uc.get("box_layout") != GUANSHUI_LAYOUT
            or uc.get("stage_id") != "ro6_n_1_4" or uc.get("floor") != 1 or uc.get("variant") != "normal"):
        return None
    return candidate


YIWANG_SLOTS = ("普通箱5,4", "普通箱3,7")
YIWANG_DOUBLE = "遗忘时间_5,4+3,7"
YIWANG_POINTS = [[640, 177], [922, 322], [263, 322]]
YIWANG_BASELINES = ("遗忘时间_无箱.jpg.npz", "遗忘时间_双箱.jpg.npz")


def _yiwang_label(feats):
    return {frozenset(YIWANG_SLOTS): YIWANG_DOUBLE,
            frozenset(YIWANG_SLOTS[:1]): "遗忘时间_5,4",
            frozenset(YIWANG_SLOTS[1:]): "遗忘时间_3,7"}.get(feats)


def _yiwang_candidate(env, page, rp, receipt, feats, plans_dir):
    # Both plays use identical S2 slots. Switch only after the opening image
    # proves exactly one or two ordinary boxes in the recorded positions.
    from bfpilot import battleflow as BF
    label = _yiwang_label(feats)
    if (not label or receipt.get("verified_layout") != label or env.state.floor != 1
            or receipt.get("stage") != "遗忘时间" or receipt.get("variant") != "normal"
            or rp.entry.get("plan_file") != "遗忘时间_20261204.json"
            or receipt.get("plan") != rp.entry["plan_file"]
            or YIWANG_DATED not in _verified_plans(BF)):
        return None
    slots = dict.fromkeys(_RECORDED_TEAM, 2)
    if rp.plan["user_confirmed"].get("skills") != slots:
        return None
    for op in slots:
        if not opening_member(page, op) or not any(
                _base(o.name) == op and not o.away and not o.hired for o in env.state.squad):
            return None
    rows = [e for e in entries(env.pd) if e.get("plan_file") == YIWANG_PLAN and
            e.get("stage") == "遗忘时间" and e.get("stage_id") == "ro6_n_1_2" and
            e.get("variant") == "normal" and e.get("opening_playbook") is True and
            label in e.get("approved_layouts", ()) and e.get("skills") == slots]
    if len(rows) != 1:
        return None
    candidate = dict(rows[0], enabled=True, features=sorted(feats))
    saved, _ = build_replay(candidate, plans_dir)
    if not saved or set(saved.required) != set(slots):
        return None
    uc = saved.plan["user_confirmed"]
    if (uc.get("skills") != slots or uc.get("elite") != dict.fromkeys(slots, 1)
            or uc.get("box_layout") != YIWANG_DOUBLE or uc.get("dated_plan") != YIWANG_DATED
            or uc.get("stage_id") != "ro6_n_1_2" or uc.get("floor") != 1):
        return None
    return candidate


def _yiwang_layout(scores):
    """Both random tiles and the blue gate must be readable in one normal-view frame."""
    if (not isinstance(scores, list) or len(scores) != 2
            or any(not isinstance(row, list) or len(row) != 3
                   or any(type(d) not in (float, int) or not 0 <= d <= 255 for d in row)
                   or row[2] > 4 for row in scores)):
        return None
    empty, double = scores
    hits = []
    for i in range(2):
        bare = empty[i] <= 6
        gold = double[i] <= 7
        if bare == gold or (gold and empty[i] < 10):
            return None
        if gold:
            hits.append(YIWANG_SLOTS[i])
    return frozenset(hits)


def _probe_pair(env, base_dir, receipt, sleep):
    """Old probes took two shots across the spawn animation and lost the 3,7 box."""
    import subprocess
    notes = []
    receipt.pop("verified_layout", None)
    stage = receipt["stage"]
    guan = stage == "灌水贤者"
    points = GUANSHUI_POINTS if guan else YIWANG_POINTS
    bases = GUANSHUI_BASELINES if guan else YIWANG_BASELINES
    refs = [os.path.join(base_dir, "baselines", ref) for ref in bases]
    for i in range(PROBE_TRIES):
        path = _shot_path(env.client.post("shot", timeout=30))
        if path:
            try:
                args = [ARK_PY, "-I", PROBE_PY, "--paired-slots", path, json.dumps(points), *refs]
                result = subprocess.run(args, capture_output=True, encoding="utf-8", timeout=15, check=True)
                scores = json.loads(result.stdout)
                notes.append(f"{stage}同帧核对全部箱位和对照格，无箱及双箱差值 {scores}")
                hits = _guanshui_layout(scores) if guan else _yiwang_layout(scores)
                if hits is not None:
                    if not hits:
                        receipt["verified_layout"] = "empty"
                    else:
                        receipt["verified_layout"] = GUANSHUI_LAYOUT if guan else _yiwang_label(hits)
                    return hits, notes, []
            except (ValueError, TypeError, OSError, subprocess.SubprocessError) as ex:
                notes.append(f"未能核对完整布局 {ex}")
        if i + 1 < PROBE_TRIES:
            sleep(.25)
    return frozenset(), notes, [stage + "完整箱位"]


def floor_one_probes_ready(stage, checks):
    """Require every random slot or a full empty layout before entering on F1."""
    if stage == "灌水贤者":
        return (len(checks) == 3 and {c.get("name"): c.get("tile") for c in checks}
                == {"箱位4,7": [4, 7], "箱位1,3": [1, 3], "箱位3,7": [3, 7]}
                and all(c.get("control_xy") == GUANSHUI_POINTS[3] for c in checks))
    if stage == "遗忘时间":
        return (len(checks) == 2 and {c.get("name"): c.get("tile") for c in checks}
                == {"箱位5,4": [5, 4], "刺箱子": [3, 7]}
                and all(c.get("control_xy") == YIWANG_POINTS[2] for c in checks))
    if stage == "猎犬病原":
        # The intro can show three bare tiles BEFORE objects spawn. Match the
        # terrain and the second butcher in the very same shot as all three slots.
        if len(checks) != 1:
            return False
        check = checks[0]
        return (check.get("for_plans") == [HOUND_MECHANIST_PLAN, HOUND_E2_PLAN, HOUND_E1_PLAN]
                and check.get("tiles") == [[5, 1], [5, 2], [3, 5]]
                and check.get("layout_points") == [[296, 154], [382, 154], [640, 300], [551, 216], [835, 290]]
                and check.get("layout_limits") == [10, 13, 10, 4, 12]
                and check.get("approved_layouts") == ["baselines/猎犬病原_无箱.jpg.npz"])
    if stage == "急不可耐":
        for c in checks:
            if JIBU_EMERGENCY_PLAN in (c.get("for_plans") or ()):
                if (c.get("for_plans") != [JIBU_EMERGENCY_PLAN] or c.get("first_floor_upper_box")
                        or c.get("approved_layouts") != ["baselines/急不可耐_无箱.jpg.npz"]):
                    return False
    required = {
        **OPENING_REQUIRED_CHECKS,
        "无主地": ("录像箱位",),
        "枝头陷阱": ("录像箱位",),
    }.get(stage, ())
    if not set(required).issubset({c.get("name") for c in checks}):
        return False
    for c in checks:
        if c.get("approved_layouts"):
            points, limits = c.get("layout_points") or [], c.get("layout_limits") or []
            if not allowed_layouts(c, 1) or not points or len(points) != len(limits):
                return False
            if stage == "急不可耐" and (points != [[580, 480], [510, 169], [695, 235]] or limits != [10, 7, 5]):
                return False
        elif not all(c.get(k) for k in ("xy","baseline","control_xy")):
            return False
    return True


def probe_features(env: Any, checks: list, *, sleep: Callable[[float], None] = time.sleep,
                   probe: Optional[Callable[[str, str, Any], Optional[float]]] = None,
                   plans_dir: Optional[str] = None, receipt: Optional[dict] = None) -> tuple[frozenset, list, list]:
    """Read-only (`shot` + local image diff) right after the battle starts, before any deploy.
    -> (present names, notes, unsure names).  Per check: control tile diff ≤ control_max (the camera is the
    normal start view), then target diff ≥ min_diff = present, ≤ absent_max = absent; anything else retried
    PROBE_TRIES times, then unsure (the caller hands over: a wrong guess would run the wrong play)."""
    present, notes, unsure = set(), [], []
    floor = getattr(getattr(env, "state", None), "floor", None)
    layout = "empty"
    probe = probe or run_probe
    base_dir = plans_dir or PLANS_DIR
    if floor == 1 and receipt and receipt.get("stage") in ("遗忘时间", "灌水贤者"):
        stage = receipt["stage"]
        if receipt.get("variant") != "normal" or not floor_one_probes_ready(stage, checks):
            return frozenset(), [], [f"未核准的{stage}版本或箱位"]
        return _probe_pair(env, base_dir, receipt, sleep)
    for c in checks:
        name = str(c.get("name") or "?")
        baseline = os.path.join(base_dir, str(c.get("baseline") or ""))
        verdict = None
        for i in range(PROBE_TRIES):
            try:
                path = _shot_path(env.client.post("shot", timeout=30))
            except Exception as e:                    # noqa: BLE001
                path = None
                notes.append(f"{name}: shot 出错 {type(e).__name__}")
            if not path:
                notes.append(f"{name}: 截图失败（第 {i + 1} 次）")
                sleep(1.0)
                continue
            if c.get("approved_layouts"):
                # A complete known layout permits this play; mixed or unreadable slots hand over.
                import subprocess
                limits = c["layout_limits"]
                try:
                    layouts = allowed_layouts(c, floor, receipt=receipt)
                    refs = [os.path.join(base_dir, ref) for ref in layouts]
                    if not refs:
                        notes.append(f"{name}: 缺少无箱对照，交给玩家")
                        break
                    args = [ARK_PY, "-I", PROBE_PY, "--layouts", path, json.dumps(c["layout_points"]), *refs]
                    result = subprocess.run(args, capture_output=True, encoding="utf-8", timeout=15, check=True)
                    scores = json.loads(result.stdout)
                    notes.append(f"{name}: 各布局的格位差 {scores}")
                    if len(scores) != len(layouts):
                        raise ValueError("对照数不符")
                    matched = [ref for ref, row in zip(layouts, scores)
                               if len(row) == len(limits) and all(0 <= d <= lim for d, lim in zip(row, limits))]
                    if matched:
                        upper = [ref for ref in matched if ref in c.get("first_floor_upper_box", ())]
                        if floor == 1 and upper:
                            if len(upper) != len(matched):
                                raise ValueError("同帧同时匹配有箱和无箱")
                            layout = UPPER_BOX_LAYOUT
                            notes.append("已核对急不可耐上方单箱，5,3 有箱，1,4 为空")
                        verdict = False
                        break
                except (ValueError, TypeError, OSError, subprocess.SubprocessError) as ex:
                    notes.append(f"{name}: 无法核对布局 {ex}")
                sleep(0.3)
                continue
            ctl = probe(path, baseline, c.get("control_xy"))
            d = probe(path, baseline, c.get("xy"))
            notes.append(f"{name}: 目标差 {d} 对照差 {ctl}（第 {i + 1} 次，截图 {path}）")
            if ctl is not None and d is not None and ctl <= float(c.get("control_max", 4)):
                if d >= float(c.get("min_diff", 10)):
                    verdict = True
                elif d <= float(c.get("absent_max", 6)):
                    verdict = False
            if verdict is not None:
                break
            sleep(1.0)
        if verdict:
            present.add(name)
        elif verdict is None:
            unsure.append(name)
    if receipt is not None and checks and floor == 1 and not present and not unsure:
        receipt["verified_layout"] = layout
    return frozenset(present), notes, unsure


def mechanic_e2(state, page):
    """The player's handoff applies to the run roster, even outside the formation."""
    members = getattr(getattr(page, "payload", None), "members", None) or []
    return any(_base(op.name) == "机械师" and (
        getattr(op, "promoted", None) is True or 80 < (getattr(op, "level", None) or 0) <= 90
    ) for op in [*(getattr(state, "squad", None) or []), *members])


def mechanic_manual(env, page):
    if not mechanic_e2(env.state, page):
        return False
    if env.state.floor != 1 or (env.state.flags or {}).get("battle_stage") != "遗忘时间":
        return True
    return (personal_playbook(env, page) or {}).get("plan_file") != YIWANG_E2_PLAN


def enabled(env: Any) -> tuple[bool, str]:
    if mechanic_manual(env, getattr(env, "last_page", None)):
        return False, "机械师已精二，本局战斗交给玩家手打"
    fl = env.state.flags or {}
    if fl.get("auto_replay_off"):
        return False, "flags.auto_replay_off 已设"
    return True, ""


# ------------------------------------------------------------------------------------------------------------
# 应急干员 off the formation (user 2026-11-13 16:30, bfpilot/emergency_ops.py)
# ------------------------------------------------------------------------------------------------------------
def _near(xy: Any, ref: tuple, r: float) -> bool:
    return bool(xy) and (int(xy[0]) - ref[0]) ** 2 + (int(xy[1]) - ref[1]) ** 2 <= r * r


def _plan_names(rp: Optional[Replay]) -> list:
    if rp is None:
        return []
    return list(dict.fromkeys([str(x) for x in rp.required] + [s.operator for s in rp.steps if s.operator]))


def _wait_kind(env: Any, kind: PageKind, sleep) -> Optional[Any]:
    """Observe (read-only) until a page of `kind`; transitions (trivial / unknown / loading) are skipped.
    -> the page, or None (another page kind came up, or it never showed)."""
    from bfpilot import engine as E
    for _ in range(PAGE_TRIES):
        sleep(POLL_S)
        _, page = E.observe_and_classify(env)
        if page.kind == kind:
            return page
        if page.kind not in (PageKind.TRIVIAL, PageKind.UNKNOWN):
            return None
    return None


def _remove_member(env: Any, runner: Runner, member: Any, sleep) -> tuple[Optional[Any], str]:
    """Formation → tap his member card → squad-pick page: tap his card on the right (deselect) → 确认 → the
    formation page without him.  Every tap at the coordinates the page printed, granted one at a time.
    -> (formation page, '') or (None, why)."""
    name = EM.base(member.name)
    xy = tuple(member.xy or ())
    if len(xy) != 2:
        return None, f"编队页没读到 {name} 的成员卡坐标"
    _emit(env, f"移出应急干员 {name}: 点成员卡 {xy[0]},{xy[1]}")
    with granted_taps(xy):
        runner.send(f"tap {xy[0]},{xy[1]}", timeout=30)
    sp_page = _wait_kind(env, PageKind.SQUAD_PICK, sleep)
    if sp_page is None:
        return None, f"点了编队里的 {name} 没进选人页（没再点别的）"
    sp = sp_page.payload
    cand = next((c for c in getattr(sp, "candidates", None) or [] if EM.base(c.name) == name), None)
    if cand is None or not cand.xy:
        return None, f"选人页右侧没找到 {name}（没再点别的）"
    ok = getattr(sp, "confirm_xy", None)
    if not _near(ok, CONFIRM_XY, CONFIRM_R):
        return None, f"选人页没读到「确认@{CONFIRM_XY[0]},{CONFIRM_XY[1]}」附近的确认（读到 {ok}）"
    cxy = (int(cand.xy[0]), int(cand.xy[1]))
    _emit(env, f"选人页: 点 {name}@{cxy[0]},{cxy[1]} 取消选中")
    with granted_taps(cxy):
        runner.send(f"tap {cxy[0]},{cxy[1]}", timeout=30)
    okxy = (int(ok[0]), int(ok[1]))
    _emit(env, f"选人页: 点 确认@{okxy[0]},{okxy[1]}")
    with granted_taps(okxy):
        runner.send(f"tap {okxy[0]},{okxy[1]}", timeout=30)
    fpage = _wait_kind(env, PageKind.FORMATION, sleep)
    if fpage is None:
        return None, f"选人页点了确认，没回到编队页"
    if any(EM.base(m.name) == name for m in getattr(fpage.payload, "members", None) or []):
        return None, f"{name} 还在编队里（取消选中没成功）"
    EM.note_formation(env.state, fpage)          # he does not go into this battle → not used up (11-13)
    return fpage, ""


EM_USER_DROP_ON = True      # test switch: user 2026-11-14 「不需要机械师的时候不要让临时机械师入队」


def drop_for_user(env: Any, page: Any, stage: Optional[str], sleep=time.sleep) -> tuple[Any, str]:
    """User battles too (user 2026-11-14 16:15): before the hand-off, take every 应急干员 the stage does not need
    off the formation, with the same granted taps as the auto-replay.  -> (formation page, '') or (None, why)."""
    if not EM_USER_DROP_ON or page is None or page.kind != PageKind.FORMATION:
        return page, ""
    if not hasattr(getattr(env, "client", None), "post_replay"):
        return page, ""                                   # live only (offline / fixture: nothing is sent)
    ms = EM.unneeded_members(env.state, page.payload, getattr(env, "pd", None), stage)
    if not ms:
        return page, ""
    runner = Runner(env, None, sleep=sleep)              # rp unused by _remove_member
    cur = page
    for m in ms:
        mm = next((x for x in cur.payload.members if EM.base(x.name) == EM.base(m.name)), None)
        if mm is None:
            continue
        _emit(env, EM.DEFAULT_LINE.format(name=EM.base(m.name)) + "：交接前先把他移出编队（用户 2026-11-14）")
        cur, why = _remove_member(env, runner, mm, sleep)
        if why:
            return None, why
    return cur, ""


def _drop_unneeded(env: Any, runner: Runner, page: Any, rp: Replay, stage: Optional[str],
                   sleep) -> tuple[Any, str]:
    """Take every 应急干员 the plan does not need off the formation.  -> (current formation page, '') or (_, why)."""
    st, pd = env.state, getattr(env, "pd", None)
    cur = page
    for m in EM.unneeded_members(st, page.payload, pd, stage, extra=_plan_names(rp)):
        _emit(env, EM.DEFAULT_LINE.format(name=EM.base(m.name)) + "：自动重放先把他移出编队")
        mm = next((x for x in cur.payload.members if EM.base(x.name) == EM.base(m.name)), None)
        if mm is None:
            continue
        cur, why = _remove_member(env, runner, mm, sleep)
        if why:
            return None, why
    if cur is not page:
        members = {_base(x.name) for x in cur.payload.members}
        miss = [op for op in rp.required if _base(op) not in members
                and not any(len(x) >= 3 and _base(op).endswith(x) for x in members)]
        if miss:
            return None, f"移出应急干员后编队里没有 {'、'.join(miss)}"
    return cur, ""


def _cancel_leave_dialog(env: Any, runner: Runner, page: Any, em: dict, sleep) -> Optional[str]:
    """「应急干员X将在本次战斗后离开，是否要继续？」 after 开始行动: never 确认.  X not needed → 取消 (the dialog's own
    取消@), remove him, and em['start'] = 开始行动 of the new formation page.  -> None or why (hand over)."""
    from bfpilot import battleflow as BF
    pl = page.payload
    names = EM.leaving_names([getattr(pl, "text", "") or ""] + list(page.info or []))
    for n in names:
        EM.mark(env.state, n)
    if names:
        BF._save(env)
    head = f"点了开始行动后弹出应急干员离队确认（{' '.join(page.info[:2])[:120]}）"
    if not names:
        return head + "：没读出是谁，交给你决定"
    need = [n for n in names if EM.needed(n, em.get("stage"), getattr(env, "pd", None), env.state.flags,
                                          extra=_plan_names(em.get("rp")))[0]]
    if need:
        return head + f"：这关要用 {'、'.join(need)}，确认只能你自己点，交给你决定"
    cxy = getattr(pl, "cancel_xy", None)
    if not _near(cxy, CANCEL_XY, CANCEL_R):
        return head + f"：没读到弹窗的取消按钮（读到 {cxy}），交给你决定"
    cxy = (int(cxy[0]), int(cxy[1]))
    _emit(env, f"应急干员 {'、'.join(names)} 这关不需要（只能用一次，用户 11-13）：点 取消@{cxy[0]},{cxy[1]}，不点确认")
    with granted_taps(cxy):
        runner.send(f"tap {cxy[0]},{cxy[1]}", timeout=30)
    fpage = _wait_kind(env, PageKind.FORMATION, sleep)
    if fpage is None:
        return head + "：点了取消，没回到编队页"
    for n in names:
        mm = next((x for x in fpage.payload.members if EM.base(x.name) == n), None)
        if mm is None:
            continue
        fpage, why = _remove_member(env, runner, mm, sleep)
        if why:
            return why
    start = getattr(fpage.payload, "start_xy", None) or START_DEFAULT
    if not _tap_ok(*start):
        return f"移出应急干员后 开始行动@{start} 不在预期位置"
    em["start"] = start
    return None


def _enter_battle(env: Any, runner: Runner, start_xy: tuple, sleep, clock, em: Optional[dict] = None) -> Optional[str]:
    """Tap 开始行动 and wait for the battle HUD.  -> None (in battle) or why not.
    em ({'stage', 'rp'}): the 应急干员 leave dialog → 取消 + removal + one more 开始行动 (user 2026-11-13)."""
    from bfpilot import battleflow as BF
    from bfpilot import engine as E
    runner.send(f"tap {start_xy[0]},{start_xy[1]}", timeout=30)
    t0, formation = clock(), 0
    while clock() - t0 < ENTER_TIMEOUT_S:
        sleep(POLL_S * 1.5)
        try:
            _, page = E.observe_and_classify(env)
        except Exception as e:
            return f"点了开始行动后看不了画面: {type(e).__name__}: {e}"
        if em and em.get("opening_playbook"):
            seen = getattr(page.payload, "stage", None) or BF.page_stage_line(page)
            if seen and seen != em["stage"]:
                return f"画面关卡为{seen}，与所选打法{em['stage']}不符"
        if BF.is_battle_page(page):
            return None
        if page.kind == PageKind.POPUP:
            pk = getattr(page.payload, "kind", None)
            if pk == PopupKind.HIRED_LEAVES and em is not None and not em.get("retried"):
                em["retried"] = True
                why = _cancel_leave_dialog(env, runner, page, em, sleep)
                if why:
                    return why
                start_xy = em["start"]
                runner.send(f"tap {start_xy[0]},{start_xy[1]}", timeout=30)
                t0, formation = clock(), 0
                continue
            what = "应急干员离队确认" if pk == PopupKind.HIRED_LEAVES else "弹窗"
            return f"点了开始行动后弹出{what}（{' '.join(page.info[:2])[:120]}）：交给你决定"
        if page.kind == PageKind.FORMATION:
            formation += 1
            if formation >= 3:
                return "点了开始行动，画面还停在编队页（没再点第二次）"
            continue
        if page.kind in (PageKind.TRIVIAL, PageKind.UNKNOWN):
            continue                                   # 关卡加载中 / 过场
        return f"点了开始行动后到了意外的页面 {page.kind.value}"
    return f"点了开始行动 {int(ENTER_TIMEOUT_S)} 秒还没进战斗"


OPENING_RECORDINGS = {
    "急不可耐": "急不可耐.20261112-0859_3.json",
    # user 2026-12-03: the new hand-played 0-leak win (予愿安洁莉娜 alone) replaces 灌水贤者.20261112-2250 for this
    # switch; the old plan file and its overlay entry stay untouched
    "灌水贤者": "灌水贤者.20261203-1905.json",
    "猎犬病原": "猎犬病原.20261113-1015.json",
    "遗忘时间": None,  # The user dictated this play independently of the recorder.
}
# The playbook file each stage uses for this switch (battle_plans/user_confirmed/<file>); default <stage>.json.
OPENING_PLAN_FILES = {
    "灌水贤者": "灌水贤者_20261203.json",
}
# Stage objects that must be probed (user_rules.stage_features names) before the playbook may run; a missing
# check means the probe cannot be trusted → hand the fight back.
OPENING_REQUIRED_CHECKS = {
    "急不可耐": ("未授权箱位",),
    "遗忘时间": ("刺箱子", "箱位5,4"),
    "灌水贤者": ("箱位4,7", "箱位3,7", "箱位1,3"),   # level_rogue6_1-4 box slots (刺箱 / 箱子 / 宝箱怪)
}


# user 2026-12-04 （手动操作偏好）: personally approved hand-played 0-leak
# recordings of a whole team (no 予愿安洁莉娜).  Same gate as confirmed_guanshui (floor-1 plain normal 作战 node,
# recording on the zero-leak allowlist) + every team member on the formation; the overlay entry is the playbook.
# A variant is authorized only by its own recording and a current node of the same kind.
_RECORDED_TEAM = ("机械师", "卡达", "褐果")
JIBU_EMERGENCY_PLAN = "急不可耐_紧急_20261226.json"
JIBU_NORWELL_PLAN = "急不可耐_普通_一层_20261228_115527.json"
JIBU_NORWELL_RECORD = "急不可耐.20261228-1155.json"
JIBU_SKILLS = {"机械师": 2, "卡达": 1, "诺威尔": 2}
JIBU_LEVELS = {"机械师": 80, "卡达": 60, "诺威尔": 70}


def _norwell_plan_ok(uc, entry):
    if not isinstance(uc, dict) or not (
            uc.get("replay_status") == "approved" and uc.get("dated_plan") == JIBU_NORWELL_RECORD
            and uc.get("stage_id") == entry.get("stage_id") == "ro6_n_1_3"
            and uc.get("variant") == entry.get("variant") == "normal"
            and uc.get("floor") == entry.get("floor") == 1 and uc.get("initial_dp") == 20
            and uc.get("box_layout") == "empty" and uc.get("checked_slots") == [[1,4],[5,3]]
            and uc.get("occupied_slots") == [] and entry.get("approved_layouts") == ["empty"]
            and uc.get("elite") == uc.get("minimum_elite") == dict.fromkeys(JIBU_SKILLS, 1)
            and uc.get("levels") == JIBU_LEVELS and uc.get("skills") == entry.get("skills") == JIBU_SKILLS
            and entry.get("require_ops") == list(JIBU_SKILLS)
            and entry.get("cards") == {"2":"结构性原理", "7":"结构性原理"}):
        return False
    return [(s.get("n"), s.get("dp_clock"), s.get("type"), s.get("operator"), s.get("tile"),
             s.get("direction"), s.get("min_dp"), s.get("owner")) for s in uc["steps"]] == [
        (1,2,"deploy","机械师",[3,4],"right",20,None),
        (2,11,"summon","结构性原理",[4,6],"down",10,"机械师"),
        (3,26,"skill","机械师",[3,4],None,None,None),
        (4,41,"deploy","卡达",[2,3],"up",18,None),
        (5,72,"deploy","诺威尔",[2,5],"left",20,None),
        (6,82,"skill","卡达",[2,3],None,None,None),
        (7,83,"summon","结构性原理",[3,3],"left",10,"机械师"),
        (8,90,"skill","诺威尔",[2,5],None,None,None)]
HOUND_E1_PLAN = "猎犬病原_精一机械师_20261227.json"
HOUND_E2_PLAN = "猎犬病原_精二机械师_20261226.json"
PERSONAL_PLAYBOOKS = {
    ("猎犬病原", "normal"): ("猎犬病原.20261226-2108.json", HOUND_E2_PLAN),
    ("急不可耐", "emergency"): ("急不可耐.20261226-1810.json", JIBU_EMERGENCY_PLAN),
    ("灌水贤者", "normal"): ("灌水贤者.20261224-2141.json", "灌水贤者_机械师卡达_20261224.json"),
    ("毛绒游戏", "normal"): ("毛绒游戏.20261204-1537.json", "毛绒游戏_20261204.json"),
    ("急不可耐", "normal"): ("急不可耐.20261204-1429.json", "急不可耐_20261204.json"),
    ("枝头陷阱", "normal"): ("枝头陷阱.20261204-1415.json", "枝头陷阱_20261204.json"),
    ("无主地", "normal"): ("无主地.20261204-1359.json", "无主地_20261204.json"),
    ("陌生旅伴", "event_battle"): ("陌生旅伴.20261204-1037.json", "陌生旅伴_事件_20261204.json"),
    ("遗忘时间", "normal"): ("遗忘时间.20261204-0952.json", "遗忘时间_20261204.json"),
    ("遗忘时间", "emergency"): ("遗忘时间.20261204-0956.json", "遗忘时间_紧急_20261204.json"),
}


WUZHUDI_CAT_PLAN = "无主地_天猫_20261204.json"
HOUND_MECHANIST_PLAN = "猎犬病原_机械师褐果卡达_20261226.json"


def _playbook(stage, variant, plan_file=None):
    pair = PERSONAL_PLAYBOOKS.get((stage, variant))
    if pair is None:
        return None
    if plan_file == JIBU_NORWELL_PLAN:
        if (stage,variant) != ("急不可耐","normal"):
            return None
        return dict(recording=JIBU_NORWELL_RECORD, plan_file=plan_file, variant=variant,
                    team=tuple(JIBU_SKILLS), skills=JIBU_SKILLS, stage_id="ro6_n_1_3",
                    checks=OPENING_REQUIRED_CHECKS[stage])
    if plan_file == YIWANG_E2_PLAN:
        if (stage, variant) != ("遗忘时间", "normal"):
            return None
        return {"recording": YIWANG_E2_RECORDING, "plan_file": plan_file,
                "variant": variant, "team": _RECORDED_TEAM, "stage_id": "ro6_n_1_2",
                "skills": {"机械师": 2, "卡达": 2, "褐果": 1},
                "checks": ("箱位5,4", "刺箱子"), "e2_level_caps": {"机械师": 80, "卡达": 60}}
    if stage == "猎犬病原":
        if plan_file == HOUND_E1_PLAN:
            return {"recording": "猎犬病原.20261227-0830.json", "plan_file": plan_file,
                    "variant": variant, "team": _RECORDED_TEAM, "skills": {"机械师": 2, "卡达": 2, "褐果": 1},
                    "stage_id": "ro6_n_1_1", "checks": ("三箱位全空",)}
        if plan_file not in (None, HOUND_E2_PLAN):
            return None
        return {"recording": pair[0], "plan_file": HOUND_E2_PLAN, "variant": variant,
                "team": _RECORDED_TEAM, "skills": {"机械师": 2, "卡达": 2, "褐果": 1},
                "stage_id": "ro6_n_1_1", "checks": ("三箱位全空",), "e2_level_caps": {"机械师": 80}}
    if (stage, variant) == ("灌水贤者", "normal"):
        # A different filename belongs to the older Angelina playbook.
        if plan_file is not None and plan_file != pair[1]:
            return None
        return {"recording": pair[0], "plan_file": pair[1], "variant": variant,
                "team": ("机械师", "卡达"), "skills": {"机械师": 2, "卡达": 2},
                "stage_id": "ro6_n_1_4", "checks": OPENING_REQUIRED_CHECKS[stage]}
    if (stage, variant) == ("毛绒游戏", "normal"):
        team = ("机械师", "凯尔希·思衡托", "梅")
        return {"recording": pair[0], "plan_file": pair[1], "variant": variant, "team": team,
                "skills": dict.fromkeys(team, 2), "stage_id": "ro6_c_1_b", "checks": (),
                "e2_level_caps": {"机械师": 80, "梅": 60}, "hunt": True}
    if stage == "急不可耐":
        if plan_file is not None and plan_file != pair[1]:
            return None
        return {"recording": pair[0], "plan_file": pair[1], "variant": variant, "team": _RECORDED_TEAM,
                "skills": {"机械师": 1, "卡达": 2, "褐果": 1},
                "stage_id": "ro6_e_1_3" if variant == "emergency" else "ro6_n_1_3",
                "checks": ("未授权箱位",)}
    if (stage, variant) == ("枝头陷阱", "normal"):
        return {"recording": pair[0], "plan_file": pair[1], "variant": variant,
                "team": ("机械师", "卡达", "莫菲丝"), "skills": {"机械师": 3, "卡达": 2, "莫菲丝": 2},
                "checks": ("录像箱位",), "e2_level_caps": {"机械师": 80}, "stage_id": "ro6_n_2_5"}
    if (stage, variant) == ("无主地", "normal"):
        if plan_file == WUZHUDI_CAT_PLAN:
            team = ("机械师", "凯尔希·思衡托", "梅", "卡达")
            return {"recording": "无主地.20261204-1543.json", "plan_file": plan_file, "variant": variant,
                    "team": team, "skills": dict(zip(team, (3, 2, 2, 2))), "checks": ("录像箱位",),
                    "stage_id": "ro6_n_2_2", "e2_level_caps": {"机械师": 80, "梅": 60}}
        return {"recording": pair[0], "plan_file": pair[1], "variant": variant,
                "team": ("机械师", "桃金娘", "卡达", "褐果"),
                "skills": {"机械师": 3, "桃金娘": 1, "卡达": 2, "褐果": 2}, "checks": ("录像箱位",), "e2_level_caps": {"机械师": 80}, "stage_id": "ro6_n_2_2"}
    if (stage, variant) == ("陌生旅伴", "event_battle"):
        return {"recording": pair[0], "plan_file": pair[1], "variant": variant, "team": _RECORDED_TEAM,
                "skills": {"机械师": 2, "卡达": 2, "褐果": 1}, "checks": (), "stage_id": "ro6_t_1"}
    return {"recording": pair[0], "plan_file": pair[1], "variant": variant, "team": _RECORDED_TEAM,
            "skills": dict.fromkeys(_RECORDED_TEAM, 2), "checks": ("箱位5,4", "刺箱子")}


def replay_variant(env, bc):
    from bfpilot import battleflow as BF
    commit = (env.state.flags or {}).get("event_battle_commit")
    variant = BF.battle_variant(bc)
    if variant == "normal" and isinstance(commit, dict) and commit.get("event"):
        return "event_battle"
    return variant


def personal_playbook(env, page):
    """-> the PERSONAL_PLAYBOOKS config of this formation page (dict with 'stage'), or None."""
    from bfpilot import battleflow as BF
    if page is None or page.kind != PageKind.FORMATION:
        return None
    bc = BF.battle_context(env.state, page)
    stage, variant = bc.get("stage"), replay_variant(env, bc)
    if manual_variant(env, stage, variant):
        return None
    plans = [_playbook(stage, variant)]
    if (stage, variant) == ("急不可耐", "normal"):
        plans.insert(0, _playbook(stage, variant, JIBU_NORWELL_PLAN))
    if stage == "遗忘时间" and mechanic_e2(env.state, page):
        # No fallback to the E1 or two-box recording.
        plans = [_playbook(stage, variant, YIWANG_E2_PLAN)]
    if (stage, variant) == ("猎犬病原", "normal"):
        plans.append(_playbook(stage, variant, HOUND_E1_PLAN))
    if (stage, variant) == ("无主地", "normal"):
        plans.append(_playbook(stage, variant, WUZHUDI_CAT_PLAN))
    for pb in plans:
        if pb and _personal_eligible(env, page, bc, stage, variant, pb):
            return dict(pb, stage=stage)
    return None


def _personal_eligible(env, page, bc, stage, variant, pb):
    from bfpilot import battleflow as BF
    flags = env.state.flags or {}
    emergency = variant == "emergency"
    if pb["plan_file"] == JIBU_NORWELL_PLAN:
        if env.state.floor != 1 or flags.get("event_battle_commit") or variant != "normal":
            return False
        for name, cap in JIBU_LEVELS.items():
            owned = [o for o in env.state.squad or [] if _base(o.name) == name and not o.away and not o.hired]
            member = opening_member(page,name)
            if (len(owned) != 1 or owned[0].promoted is not False
                    or owned[0].level != cap or (member is not None and member.level != cap)):
                return False
    if pb["plan_file"] == YIWANG_E2_PLAN:
        if env.state.floor != 1 or flags.get("event_battle_commit") or variant != "normal":
            return False
        for name in pb["team"]:
            owned = [o for o in env.state.squad or [] if _base(o.name) == name and not o.away and not o.hired]
            if len(owned) != 1 or getattr(owned[0], "source", "") in ("support_temp", "emergency"):
                return False
            if name == "褐果" and owned[0].promoted is None and not (
                    (owned[0].level or 0) > 45 or (getattr(opening_member(page, name), "level", 0) or 0) > 45):
                return False
    kinds = ("紧急作战", "紧急", "突袭作战", "突袭") if emergency else ("普通作战", "常规作战", "作战")
    if pb["plan_file"] == HOUND_E1_PLAN:
        # Never fall back to the E1 sequence when the E2 recording is ineligible.
        mech = next((o for o in env.state.squad or [] if _base(o.name) == "机械师"), None)
        card = opening_member(page, "机械师")
        if (not mech or mech.promoted is not False or not mech.level
                or max(mech.level, getattr(card, "level", 0) or 0) > 80):
            return False
    if pb["plan_file"] in (HOUND_E1_PLAN, HOUND_E2_PLAN):
        if env.state.floor != 1 or flags.get("event_battle_commit"):
            return False
        if not all(any(_base(op.name) == name and not op.away and not op.hired
                       for op in env.state.squad or []) for name in pb["team"]):
            return False
    if pb["plan_file"] == JIBU_EMERGENCY_PLAN and flags.get("event_battle_commit"):
        return False
    if (stage == "灌水贤者" or pb["plan_file"] == JIBU_EMERGENCY_PLAN) and env.state.floor != 1:
        return False
    if (bc.get("settlement") or bc.get("boss") or env.state.floor is None
            or flags.get("battle_stage_floor") != env.state.floor or flags.get("battle_stage") != stage
            or flags.get("battle_emergency") is not emergency or flags.get("battle_kind_text") not in kinds):
        return False
    owned = {_base(op.name) for op in env.state.squad or [] if not op.away}
    if not all(op in owned for op in pb["team"]):
        return False
    for name, e1_cap in pb.get("e2_level_caps", {}).items():
        op = next(op for op in env.state.squad if _base(op.name) == name and not op.away)
        card = opening_member(page, name)
        if op.promoted is not True and max(op.level or 0, getattr(card, "level", 0) or 0) <= e1_cap:
            return False
    if pb.get("hunt") and not any(
            row.get("step") == flags.get("battle_stage_step") and row.get("outcome") == "ok"
            and row.get("label") == f"出发前往 (追猎·作战·{stage})" for row in env.state.decisions):
        return False
    if flags.get("battle_stage_refused") == stage:
        return False
    if "stage_id" in pb:
        from bfpilot.context_json import stage_id_for
        commit = flags.get("event_battle_commit") or {}
        if variant == "event_battle" and (commit.get("event") != "思乡心切" or commit.get("option") != "强行驱赶"):
            return False
        sid, _ = stage_id_for(stage, emergency, env.state.floor)
        if sid != pb["stage_id"]:
            return False
    if pb["recording"] not in _verified_plans(BF):
        return False
    return True


def confirmed_personal(env, page):
    """Only these current personal recordings can open the desktop replay channel."""
    return personal_playbook(env, page) is not None


def personal_candidates(env, page, bc, variant, pb):
    st, stage = env.state, bc.get("stage")
    flags = st.flags or {}
    if variant != pb["variant"] or bc.get("settlement") or flags.get("battle_stage_refused") == stage:
        return [], "当前节点与录制版本不匹配"
    for op in pb["team"]:
        if not any(_base(o.name) == op and not o.away and (not o.hired or "stage_id" in pb)
                   for o in st.squad or []):
            return [], f"本局队伍里没确认到 {op}（或是应急 / 离队），交给你"
    loaded = {c.get("name") for c in stage_feature_checks(env.pd, stage)
              if not c.get("for_plans") or pb["plan_file"] in c["for_plans"]}
    if not all(n in loaded for n in pb["checks"]):
        return [], "未能加载箱位识别，普通打法交给你确认"
    out = []
    for e in entries(env.pd):
        if not (e.get("stage") == stage and e.get("variant") == variant and e.get("plan_file") == pb["plan_file"]
                and not entry_features(e) and "用户" in str(e.get("approved", "")) and e.get("opening_playbook") is True):
            continue
        if pb["plan_file"] == YIWANG_E2_PLAN and (
                e.get("floor") != 1 or e.get("stage_id") != pb["stage_id"] or e.get("skills") != pb["skills"]
                or e.get("approved_layouts") != ["empty"] or e.get("minimum_elite") != YIWANG_E2_MINIMUM):
            continue
        out.append(dict(e, enabled=True, opening_playbook=True))
    return out, "" if out else "未找到此版本的用户打法"


def confirmed_guanshui(env, page):
    from bfpilot import battleflow as BF
    if page is None or page.kind != PageKind.FORMATION:
        return False
    bc = BF.battle_context(env.state, page)
    flags = env.state.flags or {}
    return (bc.get("stage") == "灌水贤者" and BF.battle_variant(bc) == "normal" and not bc.get("settlement")
            and env.state.floor is not None and flags.get("battle_stage_floor") == env.state.floor
            and flags.get("battle_stage") == "灌水贤者" and flags.get("battle_emergency") is False
            and flags.get("battle_kind_text") in ("作战", "普通作战", "常规作战")
            and OPENING_RECORDINGS["灌水贤者"] in _verified_plans(BF))


def opening_candidates(env, page, bc, variant):
    from bfpilot import battleflow as BF
    st, stage = env.state, bc.get("stage")
    pb = personal_playbook(env, page)
    if mechanic_e2(st, page) and (pb or {}).get("plan_file") != YIWANG_E2_PLAN:
        return [], "精二机械师仅限已核实的一层普通无箱遗忘时间"
    if pb is not None and pb["stage"] == stage:
        return personal_candidates(env, page, bc, variant, pb)
    personal = stage == "灌水贤者" and confirmed_guanshui(env, page)
    if (st.floor != 1 and not personal) or variant != "normal" or bc.get("settlement") or bc.get("boss"):
        return [], "此开关只适用于一层普通作战"
    flags = st.flags or {}
    if (stage not in OPENING_RECORDINGS or flags.get("battle_stage_floor") != st.floor
            or flags.get("battle_stage") != stage or flags.get("battle_emergency") is not False
            or flags.get("battle_stage_refused") == stage
            or flags.get("battle_kind_text") not in ("作战", "普通作战", "常规作战")):
        return [], "未识别到有对应打法的一层普通节点"
    core = "予愿安洁莉娜"
    if not any(op.name == core and (personal or op.source == "initial") and not op.away and not op.hired for op in st.squad):
        if stage == "猎犬病原" and any(e.get("plan_file") == HOUND_MECHANIST_PLAN
                                      and e.get("replay_status") == "pending" for e in entries(env.pd)):
            return [], "猎犬病原的机械师、褐果、卡达打法已记录，战中技能、费用钟和箱位仍需核对。请你接手。"
        if personal:
            return [], "普通灌水贤者的已确认打法需要予愿安洁莉娜，当前没有可用的她。请你接手。"
        return [], "本局未确认是予愿安洁莉娜开局"
    if opening_member(page, core) is None:
        return [], "当前编队中无法定位予愿安洁莉娜"
    recording = OPENING_RECORDINGS[stage]
    if recording and recording not in _verified_plans(BF):
        return [], "该场实录未通过手打零漏核对"
    need = OPENING_REQUIRED_CHECKS.get(stage) or ()
    plan_file = OPENING_PLAN_FILES.get(stage, stage + ".json")
    loaded = {c.get("name") for c in stage_feature_checks(env.pd, stage)
              if not c.get("for_plans") or plan_file in c["for_plans"]}
    if need and not all(n in loaded for n in need):
        what = "刺箱子" if stage == "遗忘时间" else "刺箱 / 箱子"
        return [], f"未能加载{what}识别，普通打法交给你确认"
    candidates = [
        dict(e, enabled=True, opening_playbook=True) for e in entries(env.pd)
        if e.get("stage") == stage and e.get("variant") == "normal"
        and e.get("plan_file") == plan_file and not entry_features(e)
        and "用户" in str(e.get("approved", ""))
        and (approved(e) or e.get("manual_by_preference") is True
             or e.get("opening_playbook") is True)
    ]
    return candidates, "" if candidates else "未找到你指定复用的普通关打法"


def opening_member(page, op):
    names = {op, "安洁莉娜"} if op == "予愿安洁莉娜" else {op}
    matches = [m for m in getattr(page.payload, "members", []) if _base(m.name) in names]
    return matches[0] if len(matches) == 1 else None


def opening_skills(env, page, rp):
    from bfpilot import engine, skillset
    slots = rp.plan["user_confirmed"].get("skills") or {}
    pb = _playbook(rp.entry.get("stage"), rp.entry.get("variant"), rp.entry.get("plan_file"))
    must = pb["skills"] if pb and rp.entry.get("plan_file") == pb["plan_file"] else {"予愿安洁莉娜": None}
    if any(op not in slots or (want is not None and slots[op] != want) for op, want in must.items()):
        return page, "编队与打法不符"
    if rp.entry.get("plan_file") == GUANSHUI_EMPTY and _guanshui_trio(env.state):
        slots = GUANSHUI_SKILLS
    for op, slot in slots.items():
        m = opening_member(page, op)
        if not m or not all(m.xy) or slot not in (1, 2, 3):
            return page, f"无法核对{op}的技能"
        line = skillset.check_member(env.client.post, op, m.level, m.xy, None, rp.entry["stage"], required_slot=slot)
        _emit(env, line)
        _, page = engine.observe_and_classify(env)
        env.last_page = page
        if page.kind != PageKind.FORMATION or "✓" not in line or line.startswith("UNREADABLE"):
            return page, f"{op}的{slot}技能未确认"
        # Closing a member panel can temporarily hide another card or
        # change its OCR label. Never tap a remembered coordinate.
        for _ in range(3):
            if all(opening_member(page, name) is not None for name in rp.required):
                break
            time.sleep(0.25)
            _, page = engine.observe_and_classify(env)
            env.last_page = page
            if page.kind != PageKind.FORMATION:
                return page, "核对技能后不在编队页"
        if any(opening_member(page, name) is None for name in rp.required):
            return page, "核对技能后未能读全实录所需干员"
    if any(op not in slots for op in must) or any(opening_member(page, op) is None for op in rp.required):
        return page, "编队与打法不符"
    return page, ""


def maybe_replay(env: Any, out: Any, settings: Any, *, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time, plans_dir: Optional[str] = None):
    """battleflow.through_battle hook.  None = not replayed (the normal hand-off runs; nothing was sent).
    Otherwise a battleflow.WaitResult: 'ended' etc. from the read-only result wait, or 'autoreplay_handover'."""
    from bfpilot import battleflow as BF
    page = getattr(env, "last_page", None)
    if page is None or page.kind != PageKind.FORMATION:
        return None
    st = env.state
    bc = BF.battle_context(st, page)
    variant = replay_variant(env, bc)

    def skip(msg: str):
        _emit(env, msg)
        out.message = ((out.message or "") + f"\n未自动开战。{msg}").strip()
        return None

    if mechanic_manual(env, page):
        return skip("机械师已精二，本局战斗交给玩家手打。")
    if manual_variant(env, bc.get("stage"), variant):
        label = "紧急" if variant == "emergency" else "普通" if variant == "normal" else "特殊"
        return skip(f"{label}「{bc.get('stage')}」已设为手打，请你接手。")
    only_stage = (st.flags or {}).get("auto_replay_only_stage")
    pb = personal_playbook(env, page)
    practical = getattr(settings, "manual_battles_only", False)
    if getattr(settings, "jibu_norwell_only", False) and (pb or {}).get("plan_file") != JIBU_NORWELL_PLAN:
        return skip("本局只授权一层普通无箱急不可耐的诺威尔版。")
    if practical and (st.floor != 1 or not getattr(settings, "angelina_f1_auto", False)):
        return skip("本局只在一层且开启自动战斗时使用已确认打法。")
    if only_stage and only_stage != bc.get("stage"):
        return skip(f"本局自动重放范围为{only_stage}，本场交接")
    personal = pb is not None or confirmed_guanshui(env, page)
    # The original Angelina openings have a separate recording allowlist.
    # They still pass opening_candidates, match, skill checks and the layout probe.
    if practical and not personal and bc.get("stage") not in OPENING_RECORDINGS:
        return skip("没有与当前关卡、版本和阵容匹配的授权打法，请你接手。")
    scoped = personal or (getattr(settings, "manual_battles_only", False) and getattr(settings, "angelina_f1_auto", False))
    selection = {}
    if scoped:
        candidates, why = opening_candidates(env, page, bc, variant)
        if not candidates:
            return skip(why)
        selection["candidates"] = candidates
    on, why = enabled(env)
    if not on:
        return skip(why)
    if not BF.can_wait(env, settings) or not hasattr(env.client, "post_replay"):
        _emit(env, f"{bc.get('stage')} 可以自动重放，但只在 --live 下执行（这里只交接）")
        return None
    life = st.life
    # LIVE_RUN_GAPS #52 (run 21, 2026-11-12): a fresh run's first battle has no life reading yet; no battle fought
    # this run → life is still the starting value (> LOW_LIFE), so unknown life does not block the replay there.
    fresh = life is None and int((st.counters or {}).get("battles_done", 0) or 0) == 0 and (st.floor in (None, 1))
    if (life is None and not fresh) or (life is not None and life <= LOW_LIFE and not (personal and life > 0)
                                        and not (st.flags or {}).get("auto_replay_low_life_ok")):
        return skip(f"生命 {life if life is not None else '未知'} ≤{LOW_LIFE}：不自动打，交给你"
                    "（确定要自动打: state set flags.auto_replay_low_life_ok=true）")
    # Box positions only become visible in battle. Prepare the union of the
    # two compatible rosters before starting, without changing the no-box plan.
    trio = bool(pb and pb["plan_file"] == GUANSHUI_EMPTY and _guanshui_trio(st))
    team = tuple(GUANSHUI_SKILLS) if trio else (pb["team"] if pb else ())
    if pb and any(opening_member(page, op) is None for op in team):
        from bfpilot import replay_formation
        if len(candidates) != 1:
            return skip("未找到唯一授权打法")
        planned, why = build_replay(candidates[0], plans_dir)
        if planned is None or set(planned.required) != set(pb["team"]):
            return skip(why or "录像所需干员与授权不符")
        try:
            page, why = replay_formation.prepare(env, page, team, sleep)
        except Exception as ex:
            return skip(f"补编队中断：{ex}")
        if why or personal_playbook(env, page) != pb:
            return skip(why or "补编队后关卡未能复核")
    rp, why = match(getattr(env, "pd", None), page, bc, variant, st.squad_name, plans_dir, **selection)
    if rp is None:
        return skip(why) if why else None
    if mechanic_e2(st, page):
        uc = rp.plan.get("user_confirmed") or {}
        if (not pb or rp.entry.get("plan_file") != YIWANG_E2_PLAN or set(rp.required) != set(_RECORDED_TEAM)
                or uc.get("skills") != pb["skills"] or uc.get("minimum_elite") != YIWANG_E2_MINIMUM
                or uc.get("box_layout") != "empty" or uc.get("occupied_slots") != []
                or uc.get("checked_slots") != [[5, 4], [3, 7]] or uc.get("dated_plan") != YIWANG_E2_RECORDING):
            return skip("精二机械师的无箱实录、用人或技能不匹配")
    checks = [c for c in stage_feature_checks(getattr(env, "pd", None), bc.get("stage"))
              if not c.get("for_plans") or rp.entry.get("plan_file") in c["for_plans"]]
    if rp.entry.get("plan_file") == JIBU_EMERGENCY_PLAN and (
            st.floor != 1 or len(checks) != 1 or checks[0].get("for_plans") != [JIBU_EMERGENCY_PLAN]):
        return skip("缺少紧急急不可耐独立的无箱对照")
    if rp.entry.get("plan_file") == JIBU_NORWELL_PLAN and (
            st.floor != 1 or len(checks) != 1 or checks[0].get("for_plans") != [JIBU_NORWELL_PLAN]
            or checks[0].get("approved_layouts") != ["baselines/急不可耐_无箱.jpg.npz"]
            or checks[0].get("first_floor_upper_box")
            or not os.path.isfile(os.path.join(plans_dir or PLANS_DIR,"baselines","急不可耐_无箱.jpg.npz"))):
        return skip("未能核对急不可耐诺威尔版的独立无箱基准")
    if rp.entry.get("plan_file") in (HOUND_E1_PLAN, HOUND_E2_PLAN) and not os.path.isfile(
            os.path.join(plans_dir or PLANS_DIR, "baselines", "猎犬病原_无箱.jpg.npz")):
        return skip("猎犬病原缺少三箱位对照，请接手本关。")
    if st.floor == 1 and bc.get("stage") == "遗忘时间" and not all(
            os.path.isfile(os.path.join(plans_dir or PLANS_DIR, "baselines", ref)) for ref in YIWANG_BASELINES):
        return skip("遗忘时间缺少完整箱位对照，交给玩家")
    if st.floor == 1 and not floor_one_probes_ready(bc.get("stage"), checks):
        return skip("缺少完整的无箱对照，请接手本关。")
    if st.floor == 1 and bc.get("stage") == "灌水贤者" and not all(
            os.path.isfile(os.path.join(plans_dir or PLANS_DIR, "baselines", ref)) for ref in GUANSHUI_BASELINES):
        return skip("缺少灌水贤者三箱位对照，交给玩家")
    if scoped:
        if not getattr(page.payload, "start_xy", None):
            return skip("编队页未识别到开始行动")
        try:
            page, why = opening_skills(env, page, rp)
        except Exception as ex:
            return skip(f"技能核对中断：{ex}")
        if why:
            return skip(why)
        checked = BF.battle_context(st, page)
        if rp.entry.get("plan_file") == JIBU_NORWELL_PLAN and personal_playbook(env,page) != pb:
            return skip("切技能后未能核对三人版")
        if mechanic_e2(st, page) and (rp.entry.get("plan_file") != YIWANG_E2_PLAN
                                       or personal_playbook(env, page) != pb):
            return skip("切技能后机械师精英化或授权条件不符，交给玩家")
        if (not page.payload.start_xy or checked["stage"] != bc["stage"]
                or replay_variant(env, checked) != variant or checked["settlement"]):
            return skip("核对技能后未能确认原关卡和开始行动")
    fp = page.payload
    start = getattr(fp, "start_xy", None) or START_DEFAULT
    if (scoped and not _near(start, *START_ZONE)) or not _tap_ok(*start):
        return skip(f"开始行动@{start} 不在预期位置")
    e = rp.entry
    if scoped:
        BF._emit(env, f"[一层自动战斗] {bc['stage']} · 已核对编队和技能，按你的打法开始行动")
    _emit(env, f"{bc.get('stage')} ({variant}, {e.get('opening') or ''}) 按用户打法自动打: {e.get('plan_file')} "
               f"[{rp.source}] 授权: {e.get('approved')}")
    for s in rp.steps:
        _emit(env, "  " + s.label())
    runner = Runner(env, rp, sleep=sleep, clock=clock)
    if variant != "event_battle":
        runner.set_map_life(life, getattr(st, "shield", None))
    st.counters["auto_replays"] = st.counters.get("auto_replays", 0) + 1
    rec = {"stage": bc.get("stage"), "variant": variant, "opening": e.get("opening"), "plan": e.get("plan_file"),
           "at": time.strftime("%Y-%m-%d %H:%M:%S"), "outcome": None}
    if trio and scoped:
        rec["checked_skills"] = dict(GUANSHUI_SKILLS)
    st.flags["auto_replay_last"] = rec
    BF._save(env)
    stage_pre = True
    opening_probed = False
    try:
        cur, why = (page, "") if scoped else _drop_unneeded(env, runner, page, rp, bc.get("stage"), sleep)
        if why:
            raise _Abort(why)
        if cur is not page:
            start = getattr(cur.payload, "start_xy", None) or START_DEFAULT
            if not _tap_ok(*start):
                raise _Abort(f"移出应急干员后 开始行动@{start} 不在预期位置")
        why = _enter_battle(env, runner, start, sleep, clock,
                            em={"stage": bc.get("stage"), "rp": rp, "opening_playbook": scoped})
        if why:
            raise _Abort(why)
        stage_pre = False
        if st.floor == 1 and bc.get("stage") == "遗忘时间":
            # A bare plank during the intro is not evidence of an empty slot.
            for _ in range(5):
                hud = runner.poll()
                if (hud.get("stage") == "遗忘时间" and hud.get("kills") == "0/18"
                        and hud.get("in_battle") and not hud.get("panel") and not hud.get("paused")
                        and 12 <= (_int(hud.get("cost")) or 0) <= 99):
                    break
                sleep(.35)
            else:
                raise _FeatureHandover("未核实遗忘时间开局及箱位生成时机，未部署")
        if bc.get("stage") == "灌水贤者" and st.floor == 1:
            # The top box appears later than the lower thorn. Require a live,
            # settled HUD, even when an initial DP bonus makes cost high early.
            sleep(1.6)
            for _ in range(5):
                hud = runner.poll()
                if (hud.get("stage") == "灌水贤者" and hud.get("kills") in ("0/16", "0/17", "0/18")
                        and hud.get("in_battle") and not hud.get("panel") and not hud.get("paused")
                        and 12 <= (_int(hud.get("cost")) or 0) <= 99):
                    break
                sleep(.3)
            else:
                raise _FeatureHandover("未核实灌水贤者箱位生成时机，未部署")
        if e.get("plan_file") in (HOUND_E1_PLAN, HOUND_E2_PLAN):
            for _ in range(5):
                hud = runner.poll()
                if (hud.get("stage") == "猎犬病原" and hud.get("kills") == "0/15"
                        and hud.get("in_battle") and not hud.get("panel") and not hud.get("paused")
                        and 17 <= (_int(hud.get("cost")) or 0) <= 25):
                    break
                sleep(.3)
            else:
                raise _FeatureHandover("未确认普通猎犬病原开局和箱位生成时机，未部署")
        if e.get("plan_file") == JIBU_NORWELL_PLAN:
            for _ in range(6):
                hud = runner.poll()
                if (hud.get("stage") == "急不可耐" and hud.get("kills") == "0/15"
                        and hud.get("in_battle") and not hud.get("panel") and not hud.get("paused")
                        and 21 <= (_int(hud.get("cost")) or 0) <= 26):
                    break
                sleep(.22)
            else:
                raise _FeatureHandover("未核实普通急不可耐 0/15 与开局费用，未部署")
        if e.get("plan_file") == JIBU_EMERGENCY_PLAN:
            # The intro can show bare tiles before the traps spawn. Check after the
            # first DP tick and require the emergency HUD (normal has 15 enemies).
            for _ in range(4):
                hud = runner.poll()
                if (hud.get("stage") == "急不可耐" and hud.get("kills") == "0/16"
                        and hud.get("in_battle") and not hud.get("panel") and not hud.get("paused")
                        and 21 <= (_int(hud.get("cost")) or 0) <= 99):
                    break
                sleep(0.25)
            else:
                raise _FeatureHandover("未确认紧急急不可耐 0/16 已开局，未部署")
        if checks:
            feats, notes, unsure = probe_features(env, checks, sleep=sleep, plans_dir=plans_dir, receipt=rec)
            opening_probed = True
            for n in notes:
                _emit(env, "物件识别 " + n)
            rec["features"] = sorted(feats)
            if feats:
                st.flags["stage_feature_last"] = {"stage": bc.get("stage"), "features": sorted(feats),
                                                  "at": time.strftime("%Y-%m-%d %H:%M:%S")}
                BF._save(env)
            if unsure:
                raise _FeatureHandover(f"认不准这局有没有 {'、'.join(unsure)}（画面和平常的开局对不上）")
            if e.get("plan_file") == JIBU_NORWELL_PLAN and (feats or rec.get("verified_layout") != "empty"):
                raise _FeatureHandover("普通急不可耐三人版两处均须无箱，未部署")
            if e.get("plan_file") == YIWANG_E2_PLAN and (feats or rec.get("verified_layout") != "empty"):
                raise _FeatureHandover("精二机械师仅授权普通遗忘时间完全无箱，未部署")
            if st.floor == 1 and feats:
                resolve = _guanshui_candidate if bc.get("stage") == "灌水贤者" else _yiwang_candidate
                candidate = resolve(env, page, rp, rec, feats, plans_dir)
                if candidate is None:
                    raise _FeatureHandover("未匹配已授权的一层物件布局和干员，交给你打")
                selection = {"candidates": [candidate]}
            if st.floor == 1:
                BF._save(env)
            if feats != entry_features(e):
                rp2, why2 = match(getattr(env, "pd", None), page, bc, variant, st.squad_name, plans_dir,
                                  features=feats, **selection)
                if rp2 is None:
                    where = "；".join(f"{c.get('name')} 在 {c.get('where') or c.get('tile')}" for c in checks
                                     if c.get("name") in feats)
                    raise _FeatureHandover(f"这局有 {'、'.join(sorted(feats))}（{where}），跟平常的打法不一样，按约定交给你打；"
                                 f"打完告诉我，我把你的打法另存为 {bc.get('stage')}_{'_'.join(sorted(feats))}（{why2}）")
                rp, e = rp2, rp2.entry
                runner = Runner(env, rp2, sleep=sleep, clock=clock)
                if variant != "event_battle":
                    runner.set_map_life(life, getattr(st, "shield", None))
                rec.update(plan=e.get("plan_file"), opening=e.get("opening"))
                _emit(env, f"这局有 {'、'.join(sorted(feats))}：换用 {e.get('plan_file')}")
                for s in rp2.steps:
                    _emit(env, "  " + s.label())
        try:
            runner.timeline()
            _emit(env, "所有步骤都做完了，看着打完（生命掉了就暂停交给你）")
            runner.watch_to_end()
        except _BattleOver:
            left = len(rp.steps) - len(runner.done)
            if left:
                # battlestate lost the HUD with steps still to do: a real end (a fast win / a loss) or a misread.
                # Look at the page: a running battle must never be left alone with the plan half done.
                from bfpilot import engine as E
                _, now = E.observe_and_classify(env)
                if now.scene in ("in_battle", "battle_paused", "battle_menu") and not BF.page_failed(now):
                    raise _Abort(f"读不到战斗 HUD 了，但画面还在战斗中（还有 {left} 步没做）")
            _emit(env, "战斗画面结束了" + (f"（还有 {left} 步没做）" if left else ""))
    except _Abort as ab:
        how = runner.pause() if not stage_pre or scoped else "还没进战斗，没点暂停"
        done = "；".join(runner.done) or "无"
        if scoped:
            msg = f"请接手本场战斗：{ab}。{how}。已做：{done}。助手会等待战斗结束。"
            # Only the opening layout probe ran. Even a failed deployment
            # later in the replay cannot be treated as a manual battle.
            manual = isinstance(ab, _FeatureHandover) and opening_probed and not runner.done
            kind = FEATURE_HANDOVER if manual else "autoreplay_handover"
        elif isinstance(ab, _FeatureHandover) and not stage_pre:
            msg = (f"{ab}。{how}。你从暂停接着打就行；记录器在录，pilot 等这场打完再继续"
                   f"（之后我把你的打法存成单独一份，不和平常的打法混）")
            kind = FEATURE_HANDOVER
        else:
            msg = (f"自动重放停下，交给你打：{ab}。{how}。已做: {done}。"
                   f"你接手打完后再跑 pilot（关自动重放: state set flags.auto_replay_off=true）")
            kind = "autoreplay_handover"
        _emit(env, msg)
        rec.update(outcome="handover", why=str(ab), done=runner.done)
        BF._save(env)
        return BF.WaitResult(kind, msg, getattr(env, "last_page", page))
    except Exception as ex:                             # transport / refusal: same, never retried
        how = runner.pause() if not stage_pre or scoped else "还没进战斗，没点暂停"
        msg = f"自动重放出错，交给你打：{type(ex).__name__}: {ex}。{how}。已做: {'；'.join(runner.done) or '无'}"
        _emit(env, msg)
        rec.update(outcome="error", why=f"{type(ex).__name__}: {ex}", done=runner.done)
        BF._save(env)
        return BF.WaitResult("autoreplay_handover", msg, getattr(env, "last_page", page))
    res = BF.wait_battle(env, settings, None, initial=None, sleep=sleep, clock=clock, battle_seen=True)
    BF.after_battle(st, res)
    rec.update(outcome=("loss" if res.failed else "win") if res.kind == "ended" else res.kind, done=runner.done)
    res.message = f"自动重放（{e.get('opening') or ''} {bc.get('stage')}）: {res.message}"
    BF._save(env)
    _emit(env, f"{res.kind}: {res.message}")
    if scoped:
        BF._emit(env, f"[battle wait] {res.kind}: {res.message}")
    return res

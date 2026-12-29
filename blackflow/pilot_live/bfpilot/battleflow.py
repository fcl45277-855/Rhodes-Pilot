"""bfpilot.battleflow - battle hand-off: hand-off note, fighter or user, read-only wait, battle recorder, multi-battle runs.

v0.4 (LIVE_RUN_GAPS #11 / #30-fighter, user rule 11-10 23:20 「战斗你也要自己打」): BattleSettings.mode /
PilotConfig.battle_mode = 'fighter' (default) runs blackflow/fighter (`fighter.py --live fight [--stage S]
[--variant V]`, argv checked by check_fighter_argv) as a separate process at the hand-off, without battlerec; exit
0/1 -> read-only wait for the result page, any other exit / timeout -> STOP (never retried); fighter missing, not
authorized in fighter/config.json, or BLACKFLOW_FIGHTER_BRIDGE=1 -> the old stop-at-formation hand-off (exit 10).
mode 'user' (`--battle-mode user`) = the v0.2 behaviour below, unchanged.  The pilot process itself still never sends
input on formation / squad-pick / battle pages (H-04).

v0.2 (user rule 11-10 18:20, LIVE_RUN_GAPS #9 #10 #11).  What this module guarantees:

* FORMATION and battle-side SQUAD_PICK pages always end in HANDOVER: no operator / skill picks, never 开始行动,
  in every mode (pick mode is gone; `pilot.py --formation-picks` is a usage error).
* The hand-off note names the stage from the last selected fight-node panel (gap #9), adds the manual's notes
  for that stage (knowledge/integrated 04/05, knowledge/stages; or policy_data.stage_notes when present) and
  suggests skills by the operator's CURRENT elite level (gap #10: an E1 维什戴尔 has only S1/S2 -> S2).
* At the hand-off the read-only battle recorder (battlerec/recorder.py record) is started as a detached process
  (live mode; a fake command in tests).  A missing or failing recorder only logs a warning.  In --live only the
  canonical blackflow/battlerec/recorder.py runs, only its `record` sub-command with read-only options
  (check_recorder_argv), and only while its ark link still is the read-only allowlist arklink.screen
  (live_recorder_problem); config battlerec_cmd / battlerec_dir are refused in --live (safety review v0.2).
* The wait is read-only: `see` only (observe + classify), no scripts, no taps, until a result page follows.  Then
  the normal step loop continues (`run --through-battles`, `run --until run-end`, `run --forever`).  A weak
  "battle over" page (anything but 作战结算 / run end / loot / main page, see strong_end) must be seen on two
  polls in a row before the pilot touches the game again.

Imports: types, state, engine (one way: pilot.py -> battleflow -> engine).  engine imports this module lazily
(`_try_import("battleflow")`) for the page memo and the formation / squad-pick decisions.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional

from bfpilot import jinwu as JW               # user 2026-11-11 20:00 金乌 wins (skills / briefing / 异客 / hire)
from bfpilot import state as S
from bfpilot import types as T
from bfpilot.types import (Decision, DecisionKind, Page, PageKind, PopupKind, RunState, StepOutcome, TrivialKind)

# ----------------------------------------------------------------------------------------------------------
# paths and defaults
# ----------------------------------------------------------------------------------------------------------
MAA_AGENT_DIR = os.path.dirname(T.BLACKFLOW_DIR)
KNOWLEDGE_DIR = os.path.join(MAA_AGENT_DIR, "knowledge")
MANUAL_STAGE_FILES = (os.path.join(KNOWLEDGE_DIR, "integrated", "04_关卡_一至三层.md"),
                      os.path.join(KNOWLEDGE_DIR, "integrated", "05_关卡_四至六层.md"))
STAGES_DIR = os.path.join(KNOWLEDGE_DIR, "stages")
# battle_briefing chunk 2 (int010 / doc013): ending-boss sections of manual 06 (## per ending, ### per topic).
# Read-only; text only (H-04).  stage -> the 06 sections whose deployment table / items reach the briefing.
ENDING_MANUAL_FILE = os.path.join(KNOWLEDGE_DIR, "integrated", "06_结局与机制.md")
ENDING_SECTIONS = {"永无安宁": ("3.3",), "混沌源阶理论": ("4.3",), "失恒常量": ("4.4",), "畸症": ("5.4", "5.5"),
                   "熄日": ("6.4",), "痛苦将息": ("3.4",)}
ENDING_MECHANICS = {
    "永无安宁": ("3.2", "痛吼前把能扛伤害的干员放到卡德霍身边，尽量贴近；范围内无人会导致全场受击并眩晕。"),
    "痛苦将息": ("3.4", "开局先点破伪装炮台。卡德霍出场后第14秒前在它身边放人接痛吼，二阶段先处理左下化身。"),
    "混沌源阶理论": ("4.1", "击倒洛伦茨前先部署治疗。装置依次在右、左、下方出现，轮转换奶位；主输出放源阶方正下方同列。"),
    "失恒常量": ("4.4", "先攻击辨认真身，预留防空；模块按右、左、左右同时出现的顺序安排治疗。"),
    "畸症": ("5.3", "激光锁起飞时最大生命最高的可选干员。先定承伤人并与高台核心分开，被锁后留场，撤退会延长激光10秒。"),
    "熄日": ("6.3", "物理主输出先用法伤推鸟，法术主输出先用物伤推豹。转形前最后下廉价诱饵，在目标形态内打完第一条命。"),
}
USER_RULE_BANNED_RE = re.compile(r"异客|黑键")          # never recruited (user rule): such plans are only 参考
BANNED_NOTE = "（含异客 / 黑键：用户规则不招，这套不照抄，C-BB-05）"
STAGE_ALIASES_DEFAULT = {"掠夺成性": "共斗", "原始娱乐": "搏杀"}
BATTLEREC_DIR = os.path.join(T.BLACKFLOW_DIR, "battlerec")
RECORDER_PY = os.path.join(BATTLEREC_DIR, "recorder.py")
FIGHTER_DIR = os.path.join(T.BLACKFLOW_DIR, "fighter")         # another session's tool: only run it, never edit
FIGHTER_PY = os.path.join(FIGHTER_DIR, "fighter.py")
FIGHTER_CONFIG = os.path.join(FIGHTER_DIR, "config.json")
FIGHTER_BRIDGE_ENV = "BLACKFLOW_FIGHTER_BRIDGE"                  # set by fighter.py auto: never spawn it back
FIGHTER_STOP_EXITS = {2: "安全中止(游戏停在暂停)", 3: "预检拒绝", 4: "内部错误", 10: "不在战斗相关页面",
                      20: "STOP 文件", 64: "参数错误"}

FORBIDDEN_PORTS_NON_LIVE = (17317, 17318, 17319, 17321)   # never hand these to a recorder outside --live

# H-12 (user-fixed skills) when policy_data has none; E1 fallbacks for fixed skills that need E2 (gap #10)
H12_DEFAULT = {"维什戴尔": "S3 爆裂黎明", "酒神": "S2 群体性谵妄", "圣聆初雪": "S2 霜涛覆岭", "机械师": "S2 协防术式"}
H12_E2_DEFAULT = {"机械师": "S3 工程学十字星"}   # user 2026-11-13: 机械师精二之后默认三技能
BELOW_E2_DEFAULT = {"维什戴尔": "S2 饱和复仇"}
SLOT_UNLOCK_DEFAULT = {1: 0, 2: 1, 3: 2}                   # skill slot -> elite needed (6★/5★ in-run)

FIGHT_KIND_RE = re.compile(r"作战|恶敌|据点|凶戾|追猎|BOSS|boss")


@dataclass
class BattleSettings:
    """Knobs of the battle hand-off.  pilot.py fills them from config.json (raw keys, PilotConfig is frozen by
    DESIGN Appendix T) and CLI flags; tests construct them directly."""
    poll_s: float = 5.0                    # read-only poll without a recorder (config poll_battle_s)
    poll_recorder_s: float = 15.0          # with a live recorder: it shares arkd and its name inference
    timeout_s: Optional[float] = 3600.0    # None only in the bound Agent's single-run, read-only hand-off
    grace_s: float = 60.0                  # recorder grace after the result page
    startup_check_s: float = 2.0           # look for an immediate recorder exit (bad --stage -> retry auto)
    # audit 2026-11-14 #11: a 「关卡更正」 restart waits (≤ this) for the old recorder to announce its recording dir,
    # so the superseded recording always exists to receive its context.json (it was killed before creating it)
    restart_wait_dir_s: float = 5.0
    recorder: bool = True                  # start battlerec at the hand-off
    recorder_cmd: Optional[list] = None    # argv prefix replacing [python, -I, -X, utf8, recorder.py] (tests)
    recorder_dir: str = BATTLEREC_DIR
    wait_outside_live: bool = False        # tests: allow the wait with a scripted fake client
    max_observe_errors: int = 3
    # LIVE_RUN_GAPS #11 / #30-fighter (user 11-10 23:20): who fights.  'fighter' = run blackflow/fighter
    # (`fighter.py --live fight`), 'user' = the old stop-at-formation hand-off + battlerec + read-only wait.
    mode: str = "fighter"
    manual_battles_only: bool = False
    angelina_f1_auto: bool = False
    jibu_norwell_only: bool = False
    fighter_cmd: Optional[list] = None     # argv prefix replacing [python, -I, -X, utf8, fighter.py, --live, fight] (tests)
    fighter_timeout_s: float = 1800.0
    # v0.5 (W1 ③(4)): the fighter refused with skip_recommended → 'stop' (default: stop at the formation, exit 10,
    # the user decides) | 'user' (fall back to the user battle mode for this battle: battlerec + read-only wait)
    fighter_skip_fallback: str = "stop"

    @classmethod
    def from_config(cls, config_path: Optional[str], cfg: Any = None, **cli: Any) -> "BattleSettings":
        s = cls()
        if cfg is not None and getattr(cfg, "poll_battle_s", None):
            s.poll_s = float(cfg.poll_battle_s)
        raw: dict = {}
        if config_path and os.path.exists(config_path):
            try:
                with open(config_path, encoding="utf-8") as f:
                    raw = json.load(f) or {}
            except (OSError, ValueError):
                raw = {}
        s.manual_battles_only = raw.get("manual_battles_only") is True
        s.angelina_f1_auto = raw.get("angelina_f1_auto") is True
        s.jibu_norwell_only = raw.get("jibu_norwell_only") is True
        keymap = {"battle_poll_s": "poll_s", "battle_poll_recorder_s": "poll_recorder_s",
                  "battle_timeout_s": "timeout_s", "battle_grace_s": "grace_s", "battlerec": "recorder",
                  "battlerec_cmd": "recorder_cmd", "battlerec_dir": "recorder_dir",
                  "battle_mode": "mode", "fighter_timeout_s": "fighter_timeout_s",
                  "fighter_skip_fallback": "fighter_skip_fallback"}
        # never `fighter_cmd` from a config file: like battlerec_cmd in --live, a config must not choose the program
        # that sends battle input (#11).  Tests set BattleSettings.fighter_cmd directly.
        if cfg is not None and getattr(cfg, "battle_mode", None):
            s.mode = S.normalize_battle_mode(cfg.battle_mode)
        for k, attr in keymap.items():
            if k in raw and raw[k] is not None:
                v = raw[k]
                if attr == "recorder_cmd" and isinstance(v, str):
                    v = v.split()
                setattr(s, attr, v)
        for k, v in cli.items():
            if v is not None and hasattr(s, k):
                setattr(s, k, v)
        s.mode = S.normalize_battle_mode(s.mode)
        try:
            s.fighter_timeout_s = float(s.fighter_timeout_s)
        except (TypeError, ValueError):
            s.fighter_timeout_s = 1800.0
        return s


# ----------------------------------------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------------------------------------
def _norm(s: Optional[str]) -> str:
    return re.sub(r"\s+", "", s or "")


def base_name(s: Optional[str]) -> str:
    s = _norm(s)
    s = re.sub(r"Lv\d+$", "", s)
    return re.sub(r"[(（][^)）]*[)）]", "", s)


def _pdget(pd: Any, dotted: str, default: Any = None) -> Any:
    if pd is None:
        return default
    if hasattr(pd, "get") and not isinstance(pd, dict):
        try:
            v = pd.get(dotted, None)
            if v is not None:
                return v
        except Exception:
            pass
    cur: Any = getattr(pd, "raw", pd)
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def _emit(env: Any, line: str) -> None:
    log = getattr(env, "log", None)
    if log is not None and hasattr(log, "console"):
        try:
            log.console(line)
            return
        except Exception:
            pass
    pr = getattr(env, "printer", None)
    if pr is not None:
        try:
            pr(line)
        except Exception:
            pass


# ----------------------------------------------------------------------------------------------------------
# 1. stage memo from the selected map panel (gap #9)
# ----------------------------------------------------------------------------------------------------------
def is_fight_kind(kind_text: str) -> bool:
    return bool(FIGHT_KIND_RE.search(kind_text or ""))


def note_page(st: RunState, page: Page, step: int) -> list[str]:
    """Remember the stage of the last selected fight-node panel; forget it after a battle result.
    Called by engine.step right after state.observe (and safe to call on any page)."""
    notes: list[str] = []
    pl = page.payload
    fl = st.flags
    if page.kind == PageKind.MAP and isinstance(pl, T.MapView) and pl.selected is not None:
        sel = pl.selected
        if is_fight_kind(sel.kind_text) and sel.name:
            if fl.get("battle_stage") != sel.name:
                notes.append(f"battle memo: selected {sel.kind_text}·{sel.name}")
            fl["battle_stage"] = sel.name
            fl.pop("battle_stage_source", None)
            fl.pop("battle_stage_refused", None)         # a fresh selection: the pilot decides on it again
            fl["battle_kind_text"] = sel.kind_text
            fl["battle_emergency"] = "紧急" in sel.kind_text
            fl["battle_boss"] = bool(re.search(r"恶敌|BOSS|boss", sel.kind_text))
            fl["battle_settlement"] = "据点" in sel.kind_text
            fl["battle_stage_floor"] = st.floor
            fl["battle_stage_step"] = step
            if pl.stage_brief is not None and (not pl.stage_brief.name or pl.stage_brief.name == sel.name):
                fl["battle_brief"] = {"enemies": pl.stage_brief.enemies, "elites": pl.stage_brief.elites}
        elif sel.kind_text or sel.name:
            # another (non-fight) node is selected now: the old fight memo no longer describes the next battle
            if fl.get("battle_stage"):
                notes.append(f"battle memo cleared ({sel.kind_text}·{sel.name} selected)")
            clear_memo(st)
    elif page.kind == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage) and pl.kind == TrivialKind.LOADING \
            and pl.stage:
        # #26 / #30: 「关卡加载中: 关卡=X」 is the best evidence of the battle's stage (run 7 sent 秘境行商 for the
        # boss 狂热敬虔).  The other memo flags (emergency / boss / brief) stay.
        if fl.get("battle_stage") != pl.stage:
            notes.append(f"battle memo: 加载页 关卡={pl.stage}")
        fl["battle_stage"] = pl.stage
        fl["battle_stage_source"] = "加载页"
        fl["battle_stage_floor"] = st.floor
        fl["battle_stage_step"] = step
    elif page.kind == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage) \
            and pl.kind in (TrivialKind.BATTLE_RESULT, TrivialKind.RUN_SUMMARY):
        if fl.get("battle_stage"):
            notes.append("battle memo cleared (result page)")
        clear_memo(st)
        fl.pop("event_battle_commit", None)            # EV-05: the committed event battle is over
        fl.pop("battle_handover", None)                # cross-area BB-3.1: that event's handover text too
    return notes


def clear_memo(st: RunState) -> None:
    for k in ("battle_stage", "battle_kind_text", "battle_emergency", "battle_boss", "battle_settlement",
              "battle_stage_floor", "battle_stage_step", "battle_brief", "battle_stage_source"):
        st.flags.pop(k, None)


_FIGHT_NODE_KINDS = {k.value for k in (T.NodeKind.BATTLE, T.NodeKind.EMERGENCY, T.NodeKind.BOSS,
                                       T.NodeKind.BOSS_UNSEEN, T.NodeKind.SETTLEMENT, T.NodeKind.NARROW,
                                       T.NodeKind.UNKNOWN_OMINOUS)}


def hop_target_stage(st: RunState) -> Optional[str]:
    """Stage name of the pending hop's TARGET cell from the floor memory (scout rows / panel detail), else None.
    A hop's data['stage'] is the hop PHASE ('select' / 'go'), never a 关卡 name: the v0.2 integration replay
    (rogue7 frame 549) showed the hand-off note 「关卡: select | 来源: pending hop」 from the old fallback."""
    p = st.pending
    if p is None or p.kind != "hop" or not isinstance(p.data, dict):
        return None
    cell = p.data.get("cell")
    if not isinstance(cell, (list, tuple)) or len(cell) != 2:
        return None
    fm = (st.floors or {}).get(str(st.floor)) if st.floor is not None else None
    try:
        memo = fm.nodes.get(T.cell_key((int(cell[0]), int(cell[1])))) if fm is not None else None
    except (TypeError, ValueError):
        return None
    det = memo.detail if memo is not None else None
    if det is None or not det.name:
        return None
    kind = getattr(memo.kind, "value", memo.kind)
    return det.name if (kind in _FIGHT_NODE_KINDS or is_fight_kind(det.kind_text)) else None


_PAGE_STAGE_RE = re.compile(r"(?:^|[\s|:：])关卡=([^\s(（|,，)）]+)")


def page_stage_line(page: Optional[Page]) -> Optional[str]:
    """ark's 「关卡=X」 on a battle-side page (formation / squad pick / popup / battle / loading), else None.  Result
    pages (作战结算 / 作战失败) name the PREVIOUS battle and are ignored."""
    if page is None or page.kind not in (PageKind.FORMATION, PageKind.SQUAD_PICK, PageKind.POPUP, PageKind.BATTLE,
                                         PageKind.TRIVIAL, PageKind.UNKNOWN):
        return None
    if isinstance(page.payload, T.TrivialPage) and page.payload.kind != TrivialKind.LOADING:
        return None
    for ln in page.info or []:
        s = str(ln or "")
        if s.startswith(("作战结算", "作战失败", "本次探索结算")):
            continue
        m = _PAGE_STAGE_RE.search(s)
        if m and m.group(1) not in ("?", "？"):
            return m.group(1)
    return None


def battle_context(st: RunState, page: Optional[Page] = None) -> dict:
    """{'stage', 'emergency', 'boss', 'settlement', 'source'} of the battle at hand, best evidence first (#26):
    the battle page's own 关卡=, the loading page (关卡加载中: 关卡=, on screen or remembered), the selected-panel
    memo (same floor), the pending hop's target, a committed event battle (EV-05), and last the last visited node
    only when that node is a fight (run 7: the visited 秘境行商 became the boss's stage name)."""
    fl = st.flags or {}
    out = {"stage": None, "emergency": False, "boss": False, "settlement": False, "source": ""}
    if page is not None and isinstance(page.payload, T.BattleInfo) and page.payload.stage:
        out.update(stage=page.payload.stage, source="作战画面")
    if not out["stage"] and page is not None and isinstance(page.payload, T.TrivialPage) \
            and page.payload.kind == TrivialKind.LOADING and page.payload.stage:
        out.update(stage=page.payload.stage, source="加载页")
    if not out["stage"] and page is not None:
        nm = page_stage_line(page)                     # ark's own 「关卡=X」 on the hand-off page (run 25: 败叶)
        if nm:
            out.update(stage=nm, source="交接页关卡=")
    memo_ok = fl.get("battle_stage") and (fl.get("battle_stage_floor") in (None, st.floor) or st.floor is None)
    if memo_ok and fl.get("battle_stage_refused") and fl.get("battle_stage_refused") == fl.get("battle_stage") \
            and fl.get("battle_stage_source") != "加载页":
        # run 25 F5 step 0480: the pilot read 紧急作战·刺生灾害 on a panel and REFUSED it (打/跳 跳); the user then walked
        # into the 据点 败叶 by hand and the recorder was started with --stage 刺生灾害.  A refused panel is not the
        # battle at hand → no memo stage (the recorder then reads the stage itself: --stage auto)
        memo_ok = False
    if memo_ok:
        if not out["stage"]:
            src = "加载页" if fl.get("battle_stage_source") == "加载页" else "选中节点面板"
            out.update(stage=fl.get("battle_stage"), source=src)
        if out["stage"] == fl.get("battle_stage"):
            out["emergency"] = bool(fl.get("battle_emergency"))
            out["boss"] = bool(fl.get("battle_boss"))
            out["settlement"] = bool(fl.get("battle_settlement"))
    if not out["stage"]:
        nm = hop_target_stage(st)             # never pending.data['stage']: that is the hop phase ('select'/'go')
        if nm:
            out.update(stage=nm, source="pending hop 的目标节点")
    ebc = fl.get("event_battle_commit")
    if isinstance(ebc, dict) and ebc.get("event"):
        if not out["stage"] and ebc.get("stage_hint"):
            out.update(stage=str(ebc.get("stage_hint")), source=f"事件战斗({ebc.get('event')})")
        out["emergency"] = out["emergency"] or bool(ebc.get("emergency"))
    fm = (st.floors or {}).get(str(st.floor)) if st.floor is not None else None
    if fm is not None and fm.visited_order:
        memo = fm.nodes.get(T.cell_key(fm.visited_order[-1]))
        if memo is not None:
            kind = getattr(memo.kind, "value", memo.kind)
            fight = kind in _FIGHT_NODE_KINDS or (memo.detail is not None and is_fight_kind(memo.detail.kind_text))
            if fight and not out["stage"] and memo.detail is not None and memo.detail.name:
                out.update(stage=memo.detail.name, source="上一个走到的节点")
            out["emergency"] = out["emergency"] or memo.kind == T.NodeKind.EMERGENCY
            out["boss"] = out["boss"] or memo.kind in (T.NodeKind.BOSS, T.NodeKind.BOSS_UNSEEN)
    return out


def battle_variant(bc: dict) -> str:
    """fighter.py --variant from battle_context (#11): emergency -> 'emergency', floor boss -> 'boss'."""
    if bc.get("emergency"):
        return "emergency"
    if bc.get("boss"):
        return "boss"
    return "normal"


# ----------------------------------------------------------------------------------------------------------
# 2. manual stage notes
# ----------------------------------------------------------------------------------------------------------
_NOTE_CACHE: dict[str, tuple[list[str], list[str]]] = {}
_FILE_CACHE: dict[str, list[str]] = {}


def _read_lines(path: str) -> list[str]:
    if path not in _FILE_CACHE:
        try:
            with open(path, encoding="utf-8") as f:
                _FILE_CACHE[path] = f.read().splitlines()
        except OSError:
            _FILE_CACHE[path] = []
    return _FILE_CACHE[path]


def _clip(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def _strip_md(s: str) -> str:
    return re.sub(r"\*\*|`", "", s)


def _name_key(s: Optional[str]) -> str:
    return re.sub(r"[\s·・•]", "", s or "")


def manual_section(stage: str, files: tuple = MANUAL_STAGE_FILES) -> tuple[Optional[str], list[str], str]:
    """(heading, body lines, cite) of the manual 04/05 section whose ### / #### heading names the stage."""
    if not stage:
        return None, [], ""
    # battle_briefing int006/int007: 「一层追猎：毛绒游戏 / …」 names split on 「：」 too, and 「狭路相逢 · 搏杀」 matches
    # 「狭路相逢·搏杀」 (spaces / 「·」 ignored when comparing)
    sn = _name_key(stage)
    for path in files:
        lines = _read_lines(path)
        for i, l in enumerate(lines):
            m = re.match(r"^(#{3,4})\s+(.*)$", l)
            if not m:
                continue
            title = m.group(2)
            head = re.sub(r"^[\d.]+\s*", "", title)
            names = re.split(r"[／/、：:]|\s+", re.split(r"[（(—]", head)[0])
            hk = _name_key(re.split(r"[（(—]", head)[0])
            if not any(n.strip() == stage or (sn and _name_key(n) == sn) for n in names if n.strip()) \
                    and not head.startswith(stage) and not (sn and hk.startswith(sn)):
                continue
            level = len(m.group(1))
            body = []
            for l2 in lines[i + 1:]:
                mm = re.match(r"^(#{1,4})\s", l2)
                if mm and len(mm.group(1)) <= level:
                    break
                body.append(l2)
            sec = re.match(r"^([\d.]+)", title)
            cite = f"手册{os.path.basename(path)[:2]}§{sec.group(1) if sec else stage}"
            return title, body, cite
    return None, [], ""


UNVERIFIED_PLAN_RE = re.compile(r"未实战|未验证")       # （手动操作偏好） is not a 实战 plan (int007)
EXTRA_COL_RE = re.compile(r"时机|技能|要点")


def _table_plans(body: list[str]) -> list[tuple[str, list[list[str]], dict]]:
    """Plans of the FIRST deployment table whose first column is 「方案」: [(label, rows (cells), header info)].
    Continuation rows have an empty first cell.  header info: {'extra': [column indexes of 时机/技能/要点]}."""
    tables: list[list[list[str]]] = []
    prev_table = False
    for l in body:
        if not l.startswith("|"):
            prev_table = False
            continue
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        if not prev_table:
            tables.append([])
        prev_table = True
        if not cells or all(c and set(c) <= set("-: ") for c in cells):
            continue                                   # header separator row
        tables[-1].append(cells)
    for tb in tables:
        if not tb or "方案" not in _strip_md(tb[0][0]):
            continue
        header = [_strip_md(c) for c in tb[0]]
        xy = next((i for i, h in enumerate(header) if i >= 2 and "[x,y]" in h.replace(" ", "")), None)
        face = next((i for i, h in enumerate(header) if i >= 2 and "朝向" in h), None)
        info = {"xy": xy, "face": face,
                "extra": [i for i, h in enumerate(header) if i >= 2 and i not in (xy, face)
                          and EXTRA_COL_RE.search(h) and "来源" not in h]}
        plans: list[tuple[str, list[list[str]], dict]] = []
        for cells in tb[1:]:
            first = _strip_md(cells[0])
            if first:
                plans.append((first, [cells], info))
            elif plans:
                plans[-1][1].append(cells)
        return plans
    return []


def _plan_row_text(cells: list[str], info: dict) -> str:
    def cell(i: Optional[int]) -> str:
        v = _strip_md(cells[i]).strip() if i is not None and i < len(cells) else ""
        return "" if v in ("—", "-", "") else v
    op, xy, face = cell(1), cell(info.get("xy")), cell(info.get("face"))
    extra = "，".join(x for x in (cell(i) for i in info.get("extra") or []) if x)
    return _clip(" ".join(x for x in (op, xy, face) if x) + (f"（{extra}）" if extra else ""), 90)


def _is_marked(label: str, marker: str) -> bool:
    return marker in label and not UNVERIFIED_PLAN_RE.search(label)


def _table_rows_marked(body: list[str], marker: str = "实战", limit: int = 8) -> list[str]:
    """Rows of the deployment table that belong to the plan whose first cell contains the marker (the
    continuation rows have an empty first cell).  A label saying 未实战 / 未验证 is never a 实战 plan, and the
    要点 text comes from the 时机 / 技能 / 要点 column found in the header (5.1 has 时机/技能 in column 4)."""
    for label, rows, info in _table_plans(body):
        if _is_marked(label, marker):
            return [_plan_row_text(c, info) for c in rows[:limit]]
    return []


# short names the manual tables use for squad operators (alt-plan matching only)
OP_ALIASES = {"予愿安洁莉娜": ("洁",), "凛御银灰": ("银灰",), "圣聆初雪": ("初雪",),
              "凯尔希·思衡托": ("天猫", "凯尔希"), "赤刃明霄陈": ("火陈",), "斩业星熊": ("星熊",),
              "维什戴尔": ("维什",), "新约能天使": ("新能", "能天使"), "望": ("望",)}


def _mentions(text: str, op: str) -> bool:
    for n in (op,) + OP_ALIASES.get(op, ()):
        if n == "望":
            if re.search(r"(?<![希期展渴盼瞭眺张])望(?![远])", text):
                return True
        elif n and n in text:
            return True
    return False


def squad_plan_rows(body: list[str], squad: list[str], limit: int = 6) -> tuple[Optional[str], list[str]]:
    """int005/int006 (E1 / alt carries, 洁开 / 望 / 结城理 …): when the 实战 plan's operators are mostly not in the
    squad (or there is no 实战 plan), the plan whose label / operator cells name the most squad members.
    Text only (H-04)."""
    names = [base_name(n) for n in squad or [] if base_name(n)]
    if not names:
        return None, []
    plans = _table_plans(body)
    best: tuple[int, int, Optional[tuple]] = (0, 0, None)
    for idx, (label, rows, info) in enumerate(plans):
        if UNVERIFIED_PLAN_RE.search(label):
            continue
        text = label + " " + " ".join(_strip_md(c[1]) for c in rows if len(c) > 1)
        hits = [n for n in names if _mentions(text, n)]
        if _is_marked(label, "实战"):
            ops = [_strip_md(c[1]) for c in rows if len(c) > 1 and _strip_md(c[1]).strip()]
            covered = sum(1 for o in ops if any(_mentions(o, n) for n in names))
            if ops and covered * 2 >= len(ops):
                return None, []                        # the 实战 plan fits this squad: nothing extra
            continue
        if len(hits) > best[0]:
            best = (len(hits), idx, (label, rows, info))
    if best[2] is None:
        return None, []
    label, rows, info = best[2]
    return label, [_plan_row_text(c, info) for c in rows[:limit]]


def stages_file_notes(stage: str) -> tuple[list[str], str]:
    """Fallback: knowledge/stages/<NN>_<层>-<name>-….md 打不打 + 推荐干员 first bullets."""
    try:
        names = sorted(os.listdir(STAGES_DIR))
    except OSError:
        return [], ""
    for n in names:
        if not n.endswith(".md") or stage not in n:
            continue
        lines = _read_lines(os.path.join(STAGES_DIR, n))
        out: list[str] = []
        for head, label in (("## 打不打", "打不打"), ("## 推荐干员", "推荐"), ("## 难点", "难点")):
            for i, l in enumerate(lines):
                if l.startswith(head):
                    for l2 in lines[i + 1:]:
                        if l2.startswith("## "):
                            break
                        if l2.strip().startswith("- "):
                            out.append(f"{label}: {_clip(_strip_md(l2.strip()[2:]), 140)}")
                            break
                    break
        return out, f"knowledge/stages/{n[:-3]}"
    return [], ""


STAGE_MECHANICS_JSON = os.path.join(FIGHTER_DIR, "fighter_core", "rules", "stage_mechanics.json")  # read-only
EXTRA_BULLETS_RE = re.compile(r"规则|机制|部署|裁定|实战|解法|打法|紧急版|必须打时|条件|选项|版本|站位|控熊轴|出怪|通用")
FACING_ARROW = {"left": "←", "right": "→", "up": "↑", "down": "↓"}
_MECH_CACHE: dict[str, Any] = {}


def _bullet_block(body: list[str], i: int) -> list[str]:
    """Nested sub-bullets (indented 「- 」 or 「1. 」 lines) right after body[i] (chunk 2: 败叶「执行规则」 is a
    numbered list)."""
    out = []
    for l2 in body[i + 1:]:
        if not l2.strip() or not l2.startswith((" ", "\t")):
            break
        t = l2.strip()
        if t.startswith("- "):
            out.append(t[2:])
        elif re.match(r"\d+\.\s", t):
            out.append(re.sub(r"^\d+\.\s*", "", t))
    return out


def _manual_lines(stage: str, title: str, body: list[str]) -> list[str]:
    """结论 / 威胁 (≤400, nested sub-bullets when the bullet itself is empty) / 判定 / 规则·机制·部署·裁定·实战教训·解法
    bullets (battle_briefing int006: the briefing used to drop everything but 威胁 / 判定) / 实战 deployment."""
    lines: list[str] = []
    if "—" in title:
        verdict = _strip_md(title.split("—", 1)[1]).lstrip("—- ")
        if verdict:
            lines.append("结论: " + _clip(verdict, 80))
    for i, l in enumerate(body):
        if l.startswith((" ", "\t")):
            continue                                   # nested bullets are read with their parent
        m = re.match(r"^- \*\*([^*]{1,16})\*\*[：:]?\s*(.*)$", l.strip())
        if not m:
            continue
        label, text = m.group(1), _strip_md(m.group(2)).strip()
        base = re.split(r"[（(]", label)[0].strip()
        if not text:
            sub = _bullet_block(body, i)
            mine = [x for x in sub if _strip_md(x).startswith(stage)]
            text = "；".join(_strip_md(x).rstrip("；;。 ") for x in (mine or sub))
        if not text:
            continue
        if base == "威胁":
            lines.append("威胁: " + _clip(text, 400))
        elif base == "判定":
            lines.append("判定: " + _clip(text, 200))
        elif EXTRA_BULLETS_RE.search(base):
            lines.append(f"{base}: " + _clip(text, 160))
    rows = _table_rows_marked(body)
    if rows:
        lines.append("我们实战部署: " + "；".join(rows))
    else:
        # chunk 2 (int008 / int009, high): no 实战 plan → the first (verified) plan of the deployment table, so a
        # floor 4–6 brief carries tiles and order, not only the verdict
        plan = next(((lb, rs, inf) for lb, rs, inf in _table_plans(body) if not UNVERIFIED_PLAN_RE.search(lb)), None)
        if plan:
            lb, rs, inf = plan
            lines.append(f"部署参考（{_clip(lb, 20)}）: " + "；".join(_plan_row_text(c, inf) for c in rs[:4]))
    if all(l.startswith("结论") for l in lines):
        # chunk 8 (stg065, 咩的朋友 04§2.9): a section whose tactics sit in an unlabelled bullet → its first plain one
        plain = next((_strip_md(l.strip()[2:]) for l in body if l.startswith("- ") and not l.startswith("- **")), "")
        if plain:
            lines.append("要点: " + _clip(plain, 200))
    return lines


def manual_sections(stage: str, files: tuple = MANUAL_STAGE_FILES) -> list[tuple[str, list[str], str]]:
    """Every manual file's section for the stage (chunk 2, int009: 枯枝 / 败叶 / 强买强卖 / 进退趋同 / 搏杀 have a
    04 AND a 05 section; the 05 extras were never briefed)."""
    out = []
    for path in files:
        title, body, cite = manual_section(stage, (path,))
        if title:
            out.append((title, body, cite))
    return out


def stage_alias(stage: Optional[str], pd: Any = None, floor: Optional[int] = None) -> Optional[str]:
    """Narrow-path stage names → the manual's 搏杀 / 共斗 (chunk 2, int008): formation_templates.stage_aliases
    (掠夺成性 = 共斗, 原始娱乐 = 搏杀), and a bare 「狭路相逢」 by floor (三层 100% 搏杀, 五层 100% 共斗, 05§5.1)."""
    if not stage:
        return stage
    table = _pdget(pd, "formation_templates.stage_aliases", None) or STAGE_ALIASES_DEFAULT
    for k, v in table.items():
        if k not in ("cite", "doc") and k and k in stage and isinstance(v, str):
            return v
    if "狭路相逢" in stage and not any(x in stage for x in ("搏杀", "共斗")):
        if floor == 3:
            return "搏杀"
        if floor == 5:
            return "共斗"
    return stage


def section_by_number(num: str, path: str = ENDING_MANUAL_FILE) -> tuple[Optional[str], list[str]]:
    """(### heading, body) of the manual section numbered ``num`` (e.g. '3.3')."""
    lines = _read_lines(path)
    for i, l in enumerate(lines):
        m = re.match(r"^(#{2,4})\s+" + re.escape(num) + r"\s+(.*)$", l)
        if not m:
            continue
        level = len(m.group(1))
        body = []
        for l2 in lines[i + 1:]:
            mm = re.match(r"^(#{1,4})\s", l2)
            if mm and len(mm.group(1)) <= level:
                break
            body.append(l2)
        return m.group(2), body
    return None, []


def _first_table_rows(body: list[str], limit: int = 5) -> list[str]:
    """Rows of the first markdown table (source columns dropped), each 「cell cell …」 clipped."""
    rows: list[list[str]] = []
    started = False
    for l in body:
        if l.startswith("|"):
            started = True
            cells = [c.strip() for c in l.strip().strip("|").split("|")]
            if all(c and set(c) <= set("-: ") for c in cells):
                continue
            rows.append(cells)
        elif started:
            break
    if len(rows) < 2:
        return []
    header = [_strip_md(c) for c in rows[0]]
    keep = [i for i, h in enumerate(header) if "来源" not in h and "依据" not in h]
    out = []
    for cells in rows[1:limit + 1]:
        txt = " ".join(_strip_md(cells[i]) for i in keep if i < len(cells) and _strip_md(cells[i]) not in ("", "—", "-"))
        out.append(_clip(txt, 110))
    return out


JINWU_YIKE_NOTE = "（金乌畸症伤害线：异客可以招，用户 11-11 20:00 金乌胜，C-BB-05）"


def _banned_note(text: str, stage: Optional[str]) -> str:
    """BANNED_NOTE for rows naming 异客 / 黑键 (user rule: never recruited) — except 金乌's 畸症 damage line
    (火陈 + 初雪 + 异客 + 维什戴尔, 06§5.4 #3): user 2026-11-11 20:00 金乌 wins → 异客 allowed there (黑键 still not)."""
    if not USER_RULE_BANNED_RE.search(text):
        return ""
    if "金乌" in text and "黑键" not in text and stage and "畸症" in stage:
        return JINWU_YIKE_NOTE
    return BANNED_NOTE


def ending_manual_notes(stage: Optional[str], path: str = ENDING_MANUAL_FILE) -> tuple[list[str], list[str]]:
    """battle_briefing chunk 2 (int010 / doc013, high): the 06 deployment table rows and numbered / top-level items
    for an ending boss (永无安宁 §3.3, 混沌源阶理论 §4.3, 失恒常量 §4.4, 畸症 §5.4–5.5, 熄日 §6.4).  A row that
    names 异客 / 黑键 (never recruited, user rule) is marked, not dropped.  Text only (H-04)."""
    if not stage:
        return [], []
    boss = next((k for k in ENDING_SECTIONS if k in stage), None)
    if not boss or (boss == "熄日" and "熄日余径" in stage):
        return [], []
    lines, cites = [], []
    mechanism_section, advice = ENDING_MECHANICS[boss]
    if section_by_number(mechanism_section, path)[0]:
        lines.append(f"临战要点（手册06§{mechanism_section}） {advice}")
        cites.append(f"手册06§{mechanism_section}")
    for num in ENDING_SECTIONS[boss]:
        title, body = section_by_number(num, path)
        if not title:
            continue
        items = []
        for l in body:
            if l.startswith((" ", "\t", "|")):
                continue
            m = re.match(r"^(?:-|\d+\.)\s+(.*)$", l.strip())
            if not m or re.match(r"\**(视频补学|核验补充|出怪不一致|运营)", m.group(1)):
                continue
            full = _strip_md(m.group(1))
            items.append(_clip(full, 150) + _banned_note(full, stage))
        rows = _first_table_rows(body)
        parts = [r + _banned_note(r, stage) for r in rows] + items[:4]
        if parts:
            lines.append(f"手册06§{num}: " + "；".join(parts))
            cites.append(f"手册06§{num}")
    return lines, list(dict.fromkeys(cites))


def _load_mechanics(path: str = STAGE_MECHANICS_JSON) -> dict:
    if path not in _MECH_CACHE:
        try:
            with open(path, encoding="utf-8") as f:
                _MECH_CACHE[path] = json.load(f) or {}
        except (OSError, ValueError):
            _MECH_CACHE[path] = {}
    return _MECH_CACHE[path]


def mechanics_notes(stage: Optional[str], emergency: bool = False, path: str = STAGE_MECHANICS_JSON
                    ) -> tuple[Optional[str], str]:
    """battle_briefing int006 (high): one 「机制库」 line read-only from fighter_core/rules/stage_mechanics.json
    (先做 reveal_first.action / 规则 rules / 避开 avoid_tiles.reason / 注意 skip_if(warn).why / 站位 preferred
    op@[x,y], variant-filtered).  The fighter stays disabled: this only reads its knowledge file.  Text only (H-04)."""
    if not stage:
        return None, ""
    d = _load_mechanics(path)
    e = d.get(stage)
    if not isinstance(e, dict):
        sk = _name_key(stage)
        e = next((v for k, v in d.items() if not k.startswith("_") and isinstance(v, dict) and len(k) >= 2
                  and (k in stage or _name_key(k) == sk)), None)
    if not isinstance(e, dict):
        return None, ""
    want = "emergency" if emergency else "normal"

    def ok(it: dict) -> bool:
        return it.get("variant") in (None, "", "all", want)

    def man(t: Any) -> str:
        return re.sub(r"\s*\[(?:man|dec|les|src)[^\]]*\]", "", _strip_md(str(t or ""))).strip()

    parts: list[str] = []
    rf = [man(x.get("action")) for x in e.get("reveal_first") or [] if isinstance(x, dict) and ok(x) and x.get("action")]
    if rf:
        parts.append("先做: " + "；".join(_clip(x, 90) for x in rf[:2]))
    rules = [man(x) for x in e.get("rules") or [] if isinstance(x, str)]
    if rules:
        parts.append("规则: " + "；".join(_clip(x, 110) for x in rules[:4]))
    av = [man(x.get("reason")) for x in e.get("avoid_tiles") or [] if isinstance(x, dict) and ok(x) and x.get("reason")]
    if av:
        parts.append("避开: " + "；".join(_clip(x, 80) for x in list(dict.fromkeys(av))[:2]))
    warn = [man(x.get("why")) for x in e.get("skip_if") or []
            if isinstance(x, dict) and x.get("action") == "warn" and x.get("why")]
    if warn:
        parts.append("注意: " + "；".join(_clip(x, 80) for x in warn[:2]))
    pref = []
    for x in e.get("preferred") or []:
        if not isinstance(x, dict) or not ok(x):
            continue
        tile = (x.get("tile") or {}).get("maa")
        if not isinstance(tile, list) or len(tile) != 2:
            continue
        who = x.get("op") or x.get("role") or "?"
        pref.append(f"{who}[{tile[0]},{tile[1]}]{FACING_ARROW.get(str(x.get('facing')), '')}")
        if len(pref) >= 3:
            break
    if pref:
        parts.append("站位: " + " → ".join(pref))
    if not parts:
        return None, ""
    return "机制库: " + _clip(" | ".join(parts), 700), "fighter_core/rules/stage_mechanics.json(只读)"


def _fixed_slot_table(pd: Any) -> dict[str, int]:
    table = _pdget(pd, "skill_prefs.user_fixed", None) or H12_DEFAULT
    out = {}
    for k, v in table.items():
        slot, _ = _parse_skill(str(v))
        if slot:
            out[base_name(k)] = slot
    return out


H12_GUARD_NOTE = "（仅参考，技能按 H-12 不变）"
JINWU_SKILL_NOTE = "（金乌胜：这关按金乌的技能，用户 11-11 20:00）"
H12_ALIASES = {"圣聆初雪": ("初雪",), "维什戴尔": ("维什",)}


def h12_guard(line: str, pd: Any = None, stage: Optional[str] = None, flags: Optional[dict] = None) -> str:
    """battle_briefing int006 conflict (急不可耐沙暴「机械师改 S1」, 机械师 S3 交替, 焦土之家 维什戴尔 S2 …): a note that
    names a different skill for an H-12 operator gets 「仅参考，技能按 H-12 不变」.  Never changes a skill.
    user 2026-11-11 20:00 金乌 wins: when skill_prefs.jinwu_exceptions gives that operator exactly that skill on this
    ``stage`` (急不可耐 沙丘版 机械师 S1, 咩的朋友 / 辟路行进 / 预算否决 / 狭路 / 一视同仁 精二机械师 S3), the line is
    金乌's version and is tagged 「金乌胜」 instead (skill_for shows the same skill)."""
    if H12_GUARD_NOTE in line or JINWU_SKILL_NOTE in line:
        return line
    for op, slot in _fixed_slot_table(pd).items():
        for n in (op,) + H12_ALIASES.get(op, ()):
            for m in re.finditer(re.escape(n) + r"[^S。；;|/\[]{0,6}?S(\d)", line):
                if int(m.group(1)) != slot:
                    row = JW.skill_exception(op, 2, pd, stage, flags) if stage else None
                    if row is not None and JW.skill_slot(row) == int(m.group(1)):
                        return line + JINWU_SKILL_NOTE
                    e2_table = _pdget(pd, "skill_prefs.user_fixed_e2", None) or H12_E2_DEFAULT
                    e2 = next((v for k, v in e2_table.items() if not k.startswith("_") and base_name(k) == op), None)
                    if e2 and _parse_skill(e2)[0] == int(m.group(1)):
                        continue                       # user 2026-11-13: 机械师精二默认 S3 → an S3 line is not a conflict
                    return line + H12_GUARD_NOTE
    return line


def _apply_note_fixes(stage: str, lines: list[str], pd: Any) -> list[str]:
    """formation_templates.note_fixes.<stage>: [{pattern, replace}] corrections of outdated manual lines
    (int006: 开业剪彩「鸭爵约 62 s 出（概率刷）」 → 只在艰难版出)."""
    table = _pdget(pd, "formation_templates.note_fixes", None) or {}
    fixes = next((v for k, v in table.items() if k != "cite" and any(n and n in stage for n in str(k).split("|"))),
                 None)
    if not isinstance(fixes, list):
        return lines
    out = []
    for l in lines:
        for fx in fixes:
            if isinstance(fx, dict) and fx.get("pattern"):
                try:
                    l = re.sub(fx["pattern"], str(fx.get("replace", "")), l)
                except re.error:
                    pass
        out.append(l)
    return out


def stage_notes(stage: Optional[str], pd: Any = None, squad: Optional[list] = None,
                emergency: bool = False, floor: Optional[int] = None) -> tuple[list[str], list[str]]:
    """(note lines, cites) for the stage.  policy_data.stage_notes.<stage> (W4's extraction) wins; else the
    manual 04/05 section (verdict, 威胁, 判定, 规则/机制/部署/裁定/实战教训, 实战 deployment, the plan that fits the
    squad), the fighter knowledge 「机制库」 line (read-only), else knowledge/stages.  Lines naming another skill
    for an H-12 operator are marked 「仅参考」.
    chunk 2: narrow-path names resolve to 搏杀 / 共斗 (stage_alias), a 05 section is added when the 04 one won,
    ending bosses get their 06 rows (ending_manual_notes), and an empty manual section falls back to stages/."""
    if not stage:
        return [], []
    stage = stage_alias(stage, pd, floor) or stage
    pdn = _pdget(pd, f"stage_notes.{stage}", None)
    if pdn:
        if isinstance(pdn, str):
            return [_clip(pdn, 300)], ["policy_data.stage_notes"]
        if isinstance(pdn, list):
            return [_clip(str(x), 200) for x in pdn[:5]], ["policy_data.stage_notes"]
        if isinstance(pdn, dict):
            lines = []
            for k in ("verdict", "判定", "threat", "威胁", "deploy", "部署", "text", "notes"):
                v = pdn.get(k)
                if isinstance(v, list):
                    lines += [_clip(str(x), 200) for x in v[:4]]
                elif v:
                    lines.append(_clip(f"{k}: {v}" if k in ("verdict", "threat", "deploy") else str(v), 260))
            cite = pdn.get("cite") or "policy_data.stage_notes"
            if lines:
                return lines, [str(cite)]
    if stage in _NOTE_CACHE:
        lines, cites = (list(x) for x in _NOTE_CACHE[stage])
    else:
        secs = manual_sections(stage)
        lines, cites = [], []
        for n, (title, body, cite) in enumerate(secs):
            more = _manual_lines(stage, title, body)
            if n == 0:
                lines += more
            else:                                      # the second manual (05 after 04): its extras, labelled
                more = [l for l in more if not l.startswith("结论")][:4]
                lines += [f"{cite[2:4]}补充 {l}" for l in more]
            if n == 0 or more:
                cites.append(cite)
        # a section with no bullets, or only the title verdict / one plain bullet (chunk 8, stg065: 咩的朋友
        # 「结论: 最简单的追猎」 used to block the stage record): knowledge/stages too
        if secs and all(l.startswith(("结论", "要点")) for l in lines):
            more, c2 = stages_file_notes(stage)
            lines += more
            if c2:
                cites.append(c2)
        el, ec = ending_manual_notes(stage)
        lines += el
        cites += ec
        _NOTE_CACHE[stage] = (list(lines), list(cites))
    if squad:
        title, body, _ = manual_section(stage)
        if title:
            label, rows = squad_plan_rows(body, list(squad))
            if rows:
                lines.append(f"按你的队伍可参考部署（{_clip(label or '', 24)}）: " + "；".join(rows))
    mline, mcite = mechanics_notes(stage, emergency)
    if mline:
        lines.append(mline)
        cites.append(mcite)
    if not lines:
        more, c2 = stages_file_notes(stage)
        lines += more
        if c2:
            cites.append(c2)
    lines = [h12_guard(l, pd, stage) for l in _apply_note_fixes(stage, lines, pd)]
    return lines, cites


# ----------------------------------------------------------------------------------------------------------
# 3. skills by current elite (gap #10)
# ----------------------------------------------------------------------------------------------------------
_SKILL_DB: dict[str, list[tuple[int, str, int]]] = {}


def db_skills(name: str) -> list[tuple[int, str, int]]:
    """[(slot, skill name, unlock elite)] from blackflow.db (read-only); [] when unavailable."""
    if name in _SKILL_DB:
        return _SKILL_DB[name]
    rows: list = []
    try:
        con = sqlite3.connect(T.DB_URI, uri=True)
        try:
            rows = con.execute("select s.slot, s.name, s.unlock_phase from op_skills s join op_chars c "
                               "on c.char_id = s.char_id where c.name = ? order by s.slot", (name,)).fetchall()
        finally:
            con.close()
    except Exception:
        rows = []
    _SKILL_DB[name] = [(int(a), str(b), int(c) if c is not None else SLOT_UNLOCK_DEFAULT.get(int(a), 2))
                       for a, b, c in rows]
    return _SKILL_DB[name]


def operator_elite(entry: Any) -> tuple[int, bool]:
    """(in-run elite, known).  In 黑流树海 an operator joins at E1 (6★/5★/4★) and is E2 only after 进阶 /
    直升 (OperatorEntry.promoted).  The account roster's E2 does not carry into the run."""
    promoted = getattr(entry, "promoted", None)
    if promoted is True:
        return 2, True
    return 1, promoted is False


def _parse_skill(text: str) -> tuple[Optional[int], str]:
    m = re.match(r"\s*S(\d)\s*(.*)$", str(text or ""))
    if not m:
        return None, str(text or "").strip()
    return int(m.group(1)), m.group(2).strip()


def _ending_exception(nm: str, pd: Any, ending: Optional[str], stage: Optional[str]) -> Optional[dict]:
    """skill_prefs.ending_exceptions entry for this operator that applies to this ending AND stage (CC-ES-05:
    user 2026-11-11 「酒神S1」 only for ending III 畸症; everywhere else skill_prefs.user_fixed still wins)."""
    if not ending or not stage:
        return None
    table = _pdget(pd, "skill_prefs.ending_exceptions", None) or {}
    ex = next((v for k, v in table.items() if base_name(k) == nm), None)
    if not isinstance(ex, dict) or not ex.get("skill"):
        return None
    if str(ending) not in [str(x) for x in (ex.get("endings") or [])]:
        return None
    stages = ex.get("stages") or []
    if stages and not any(str(x) in str(stage) for x in stages):
        return None
    return ex


def skill_for(name: str, elite: int, pd: Any = None, ending: Optional[str] = None,
              stage: Optional[str] = None, flags: Optional[dict] = None, relics: Optional[list] = None
              ) -> tuple[str, list[str]]:
    """Skill suggestion text for an operator at this elite, and cites. ``ending``/``stage`` enable the
    skill_prefs.ending_exceptions override (CC-ES-05).  user 2026-11-11 20:00 金乌 wins: then
    skill_prefs.jinwu_exceptions (金乌's stage skills; ``flags`` for the 实托邦 rows) before H-12."""
    nm = base_name(name)
    if relics:                                          # v10 P41: 冬时 S1 only while holding 钝爪-先机
        ent = (_pdget(pd, "skill_prefs.relic_skill_exceptions", None) or {}).get(nm)
        if isinstance(ent, dict) and ent.get("relic") and any(str(ent["relic"]) in str(r) for r in relics):
            return f"S{ent.get('skill')}（持{ent['relic']}：{ent.get('cite') or 'relic_skill_exceptions'}）", ["P41"]
    ex = _ending_exception(nm, pd, ending, stage)
    if ex:
        return f"{ex['skill']}（用户例外：结局{ending} {stage}）", ["CC-ES-05"]
    jw = JW.skill_exception(nm, elite, pd, stage, flags)
    if jw is not None and not jw.get("conditional"):
        return (f"{jw['skill']}（金乌：{_clip(str(jw.get('why') or stage), 40)}；{JW.TAG}）",
                [str(jw.get("id") or "JW-SK"), JW.CITE])
    if jw is not None:                                 # 实托邦 unknown: keep H-12, say what 金乌 does on that version
        txt, cites = skill_for(name, elite, pd, ending, None)
        return (txt + f"｜金乌：{'/'.join(jw.get('utopia_any') or [])}版改 {jw['skill']}（{JW.TAG}）",
                cites + [str(jw.get("id") or "JW-SK")])
    fixed = None
    if elite >= 2:                                     # user 2026-11-13: 机械师精二之后默认三技能
        e2_table = _pdget(pd, "skill_prefs.user_fixed_e2", None) or H12_E2_DEFAULT
        fixed = next((v for k, v in e2_table.items() if not k.startswith("_") and base_name(k) == nm), None)
    fixed_table = _pdget(pd, "skill_prefs.user_fixed", None) or H12_DEFAULT
    fixed = fixed or next((v for k, v in fixed_table.items() if base_name(k) == nm), None)
    if fixed:
        slot, sname = _parse_skill(fixed)
        db = {s: (n, u) for s, n, u in db_skills(nm)}
        need = db.get(slot, (None, SLOT_UNLOCK_DEFAULT.get(slot or 0, 0)))[1] if slot else 0
        if slot is None or elite >= need:
            return f"S{slot} {sname}（H-12）" if slot else f"{fixed}（H-12）", ["H-12"]
        below = (_pdget(pd, "skill_prefs.below_e2", None) or _pdget(pd, "skill_prefs.e1_fallback", None)
                 or BELOW_E2_DEFAULT)
        alt = next((v for k, v in below.items() if base_name(k) == nm), None)
        if not alt:
            ok = [(s, n) for s, n, u in db_skills(nm) if u <= elite]
            alt = f"S{ok[-1][0]} {ok[-1][1]}" if ok else None
        if not alt:
            alt = "S2" if elite >= 1 else "S1"
        return (f"{alt}（精{'一二'[min(elite, 2) - 1] if elite else '零'}没有 S{slot}；H-12 的 S{slot} {sname} 要精二后再用）",
                ["H-12", "LIVE_RUN_GAPS#10"])
    others = _pdget(pd, "skill_prefs.default_others", None) or {}
    txt = next((v for k, v in others.items() if base_name(k) == nm), None)
    if txt:
        txt = str(txt)
        m1 = re.search(r"精一\s*(S\d[^/／]*)", txt)
        m2 = re.search(r"精二\s*(S\d[^/／]*)", txt)
        if elite >= 2 and m2:
            return f"{m2.group(1).strip()}（建议）", ["手册03§8"]
        if elite < 2 and m1:
            return f"{m1.group(1).strip()}（建议）", ["手册03§8"]
        slot, _ = _parse_skill(txt)
        if slot == 3 and elite < 2:
            ok = [(s, n) for s, n, u in db_skills(nm) if u <= elite]
            if ok:
                return f"S{ok[-1][0]} {ok[-1][1]}（精一没有 S3；精二后 {txt}）", ["手册03§8", "LIVE_RUN_GAPS#10"]
            return f"S2（精一没有 S3；精二后 {txt}）", ["手册03§8", "LIVE_RUN_GAPS#10"]
        return f"{txt}（建议）", ["手册03§8"]
    return "按你习惯", []


_KNOWN_OPS: Optional[set] = None


def known_operator(name: str) -> Optional[bool]:
    """True/False from blackflow.db op_chars; None when the DB is not available (then nothing is filtered)."""
    global _KNOWN_OPS
    if _KNOWN_OPS is None:
        try:
            con = sqlite3.connect(T.DB_URI, uri=True)
            try:
                _KNOWN_OPS = {r[0] for r in con.execute("select distinct name from op_chars") if r[0]}
            finally:
                con.close()
        except Exception:
            _KNOWN_OPS = set()
    if not _KNOWN_OPS:
        return None
    return base_name(name) in _KNOWN_OPS


def exec_tip(name: str, pd: Any = None, stage: Optional[str] = None) -> str:
    """battle_briefing int004: ≤1 short execution tip per fielded operator (skill_prefs.ending_tips.<op>.<stage>
    first, else skill_prefs.exec_tips.<op>[0]).  Text only: never changes the skill (H-12) and never an input."""
    nm = base_name(name)
    et = _pdget(pd, "skill_prefs.ending_tips", None) or {}
    per = next((v for k, v in et.items() if base_name(k) == nm), None)
    if isinstance(per, dict) and stage:
        hit = next((str(v) for k, v in per.items() if any(s and s in stage for s in str(k).split("|"))), None)
        if hit:
            return _clip(hit, 70)
    tips = _pdget(pd, "skill_prefs.exec_tips", None) or {}
    t = next((v for k, v in tips.items() if base_name(k) == nm), None)
    if isinstance(t, list) and t:
        t = t[0]
    return _clip(str(t), 70) if t else ""


def skill_advice(st: RunState, page: Optional[Page], pd: Any = None, boss: bool = False,
                 stage: Optional[str] = None) -> tuple[list[str], list[str]]:
    """One line per operator: formation members first, then the rest of the (non-away) squad.  A formation 'member'
    that is neither in the squad nor an operator of blackflow.db is OCR noise (rogue7 0549: 「福@302,422」 next to
    three real members of 「肉鸽编队 3/7」) and is left out (v0.2 integration)."""
    entries = {base_name(e.name): e for e in (st.squad or []) if not e.away}
    names: list[str] = []
    if page is not None and isinstance(page.payload, T.FormationPage):
        names += [base_name(m.name) for m in page.payload.members
                  if base_name(m.name) and (base_name(m.name) in entries or known_operator(m.name) is not False)]
    for n, e in entries.items():
        # user 2026-11-11 20:00 金乌 wins (C-SH-50): a hired 机械师 is used on an ordinary 黑流地脉 node (金乌 P8 / P12)
        if n not in names and (not e.hired or boss or JW.hire_use_now(pd, st, n)):
            names.append(n)
    out, cites = [], []
    for n in names:
        e = entries.get(n)
        elite, known = operator_elite(e)
        tag = "精二" if elite >= 2 else ("精一" if known else "精一?")
        txt, c = skill_for(n, elite, pd, ending=getattr(st, "target_ending", None), stage=stage,
                           flags=getattr(st, "flags", None))
        tip = exec_tip(n, pd, stage)
        out.append(f"{n}({tag}) {txt}" + (f"｜{tip}" if tip else ""))
        cites += c + (["skill_prefs.exec_tips"] if tip else [])
    return out, list(dict.fromkeys(cites))


# ----------------------------------------------------------------------------------------------------------
# 4. the hand-off note and the decisions (never an input)
# ----------------------------------------------------------------------------------------------------------
def _lineup_lines(ctx: Any, stage: Optional[str], emergency: bool) -> list[str]:
    """policy_ops.suggest_lineup text without the lines this note replaces (stage header, skills, 开始行动)."""
    try:
        from bfpilot import policy_ops as po      # lazy: optional module, owned by policy authors
    except Exception:
        return []
    if not hasattr(po, "suggest_lineup") or ctx is None:
        return []
    try:
        text = po.suggest_lineup(ctx, stage, emergency)
    except Exception:
        return []
    drop = ("关卡:", "建议上场:", "「开始行动」", JW.BRIEF_PREFIX)    # 金乌 lines are printed earlier
    return [l for l in (text or "").splitlines() if l.strip() and not l.startswith(drop)]


# ----------------------------------------------------------------------------------------------------------
# 4a. the user's own verified wins (battle_plans, read-only) and the user-approved stage briefs (run 12, 11-11)
# ----------------------------------------------------------------------------------------------------------
# battle_plans/ is written by the recorder (another session's tool): the pilot only READS it.  Tile convention:
# the recorder's 「格 行,列」 counts 行 from the BOTTOM (行0 = bottom row); its 「MAA [x,y]」 is [列,行] from the
# TOP-LEFT, the same convention as the guides / 手册 / stage_tips (远北猎场 蓝门 = 格 6,3 = [3,1]).  The note prints
# [列,行] from the top-left: the 'maa' field, else [列, map.height-1-行].
BATTLE_PLANS_DIR = os.path.join(T.BLACKFLOW_DIR, "battle_plans")
_DATED_PLAN_RE = re.compile(r"^\d{8}-\d{4}(?:_\d+)?$")
_ARROW = {"left": "←", "right": "→", "up": "↑", "down": "↓"}
_SEEN_FACING = ("observed", "user", "drag", "sprite", "no_marker+model")
VARIANT_CN = {"normal": "普通", "emergency": "紧急", "boss": "boss"}
_HANDOVER_KILLS_RE = re.compile(r"(\d+)/(\d+)\s*击杀[，,]\s*漏\s*(\d+)")


def _read_json(path: str) -> Any:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _guide_tile(a: dict, height: Any = None) -> Optional[list]:
    """[列,行] from the top-left (guides' convention) for a battle_plans action / layout row."""
    m = a.get("maa")
    if isinstance(m, (list, tuple)) and len(m) == 2:
        return [m[0], m[1]]
    t = a.get("tile")
    if isinstance(t, (list, tuple)) and len(t) == 2 and isinstance(height, int):
        return [t[1], height - 1 - t[0]]
    return None


def _mmss(sec: Any) -> str:
    if not isinstance(sec, (int, float)):
        return "?:??"
    s = int(round(sec))
    return f"{s // 60}:{s % 60:02d}"


def _win_from_plan(d: dict, src: str) -> Optional[dict]:
    """One win from a battle_plans plan (format blackflow-battle-plan/1) with its TIMELINE: every deploy / skill /
    retreat / death in order, with game time (trigger.elapsed_s) and kill count (user 11-11 18:xx: 「记住我什么时候
    放的干员，什么时候开的技能，开技能的顺序」)."""
    res = d.get("result") or {}
    if res.get("outcome") != "win":
        return None
    height = (d.get("map") or {}).get("height")
    snum = {s.get("name"): s.get("skill") for s in (d.get("squad") or []) if isinstance(s, dict)}
    events = []
    for a in d.get("actions") or []:
        op, typ = a.get("operator"), a.get("type")
        if not op or op == "召唤物" or str(op).startswith("?") or typ not in ("deploy", "skill", "retreat"):
            continue
        if typ == "skill" and a.get("trigger_mode") in ("auto", "passive"):
            continue
        trig = a.get("trigger") or {}
        events.append({"t": trig.get("elapsed_s"), "kills": trig.get("kills"), "type": typ, "op": op,
                       "tile": _guide_tile(a, height), "dir": a.get("direction"),
                       "dir_ok": a.get("direction_source") in _SEEN_FACING,
                       "pressed": bool(a.get("touch_press")), "visual_cast": bool(a.get("evidence")),
                       "cost_time": trig.get("dp_time"), "clock_range": trig.get("dp_time_range"),
                       "clock_source": trig.get("dp_time_source"),
                       "redeploy": a.get("redeploy"), "cause": a.get("cause"),
                       "skill": (a.get("skill") or snum.get(op)) if typ == "skill" else None})
    # Keep one time basis throughout a fight, including extrapolated segments of the DP clock.
    cost_times = [ev["cost_time"] for ev in events]
    use_cost = (any(ev["clock_source"] in ("dp", "mixed") for ev in events)
                and all(type(t) in (int, float) and 0 <= t < float("inf") for t in cost_times)
                and all(a <= b for a, b in zip(cost_times, cost_times[1:])))
    if use_cost:
        for ev in events:
            ev["t"] = ev["cost_time"]
            ev["time_approx"] = ev["clock_source"] != "dp"
    rec = d.get("recording") or {}
    ls, le = res.get("life_start"), res.get("life_end")
    leak_flag = (any(w in str(res.get("leaks_note") or "") for w in ("掉血标记", "至少漏过"))
                 or (type(ls) in (int, float) and type(le) in (int, float) and le < ls))
    return {"cost_timeline": use_cost, "recorded_at": rec.get("recorded_at") or "", "variant": d.get("variant"),
            "cooldown_seconds": (d.get("run") or {}).get("cooldown_seconds"),
            "kills": res.get("kills"), "total": res.get("total"), "leaks": res.get("leaks"),
            "leak_flag": leak_flag, "plan_id": str(d.get("best") or src),
            "events": events, "src": src}


def _win_from_index(e: dict) -> Optional[dict]:
    """Fallback when the plan files are gone: index.json's layout (order only, no times)."""
    if not isinstance(e, dict) or e.get("outcome") != "win":
        return None
    m = _HANDOVER_KILLS_RE.search(str(e.get("handover") or ""))
    events = [{"t": None, "kills": r.get("kills"), "type": "deploy", "op": r.get("operator"), "tile": _guide_tile(r),
               "dir": r.get("direction"), "dir_ok": r.get("direction_source") in _SEEN_FACING, "redeploy": None,
               "cause": None, "skill": None}
              for r in (e.get("layout") or [])
              if isinstance(r, dict) and r.get("operator") and not str(r.get("operator")).startswith("?")]
    return {"recorded_at": e.get("recorded_at") or "", "variant": e.get("variant"),
            "kills": int(m.group(1)) if m else None, "total": int(m.group(2)) if m else None,
            "leaks": int(m.group(3)) if m else None, "leak_flag": False, "plan_id": str(e.get("dated") or ""),
            "events": events, "src": "index.json"}


ZERO_LEAK_GATE = True       # test switch: user 2026-11-27 （手动操作偏好）
ZERO_LEAK_RULE = "zero-leak/1"


def zero_leak_allowlist(path: Optional[str] = None) -> set:
    """The dated battle_plans names planner_ai/user_play.py accepted as learning samples (user_play_summary.json
    zero_leak_samples.plans): fights the user played by hand with the user's own word that nothing leaked
    (planner_ai/zero_leak.py).  Missing / older summary -> empty set: no history is shown."""
    try:
        with open(path or PLAY_SUMMARY_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:                                  # noqa: BLE001 - no summary: nothing is verified
        return set()
    zs = data.get("zero_leak_samples") if isinstance(data, dict) else None
    if not isinstance(zs, dict) or zs.get("rule") != ZERO_LEAK_RULE:
        return set()
    return {str(n) for n in zs.get("plans") or [] if n}


def zero_leak_win(w: dict, allow: set) -> bool:
    """A recorded win may be shown as the user's play only if it is a verified 0-leak sample: its own leaks are
    exactly 0, no leak badge / life drop of its own, and its plan is on the allowlist.  An unchanged life alone is
    never enough (the shield absorbs leaks first; some enemies leak without costing life)."""
    if not ZERO_LEAK_GATE:
        return True
    if w.get("leaks") != 0 or w.get("leak_flag"):
        return False
    pid = w.get("plan_id") or ""
    return bool(pid) and (pid in allow or (pid + ".json") in allow)


def user_battle_wins(stage: Optional[str], plans_dir: Optional[str] = None,
                     allow: Optional[set] = None) -> list[dict]:
    """Every recorded win of ``stage`` (newest first), one per recording: battle_plans/<stage>.json (the main plan,
    preferred), the dated <stage>.<yyyymmdd-hhmm>[_n].json plans (the one index.json points at, else the last
    merge _n), else index.json stages.<stage> (one entry or a list).  Read-only; a missing directory gives [].
    User 2026-11-27: only verified 0-leak samples (zero_leak_win; ``allow`` defaults to zero_leak_allowlist())."""
    if not stage:
        return []
    if allow is None:
        allow = zero_leak_allowlist() if ZERO_LEAK_GATE else set()
    pdir = plans_dir or BATTLE_PLANS_DIR
    idx = _read_json(os.path.join(pdir, "index.json"))
    entries = (idx or {}).get("stages", {}).get(stage) if isinstance(idx, dict) else None
    entries = entries if isinstance(entries, list) else ([entries] if isinstance(entries, dict) else [])
    pointed = {e.get("dated") for e in entries if isinstance(e, dict) and e.get("dated")}
    try:
        names = sorted(os.listdir(pdir))
    except OSError:
        names = []
    by_rec: dict = {}                                  # recorded_at -> (priority, win)
    for name in names:
        if not (name.startswith(stage + ".") and name.endswith(".json")):
            continue
        if not _DATED_PLAN_RE.match(name[len(stage) + 1:-5]):
            continue
        d = _read_json(os.path.join(pdir, name))
        w = _win_from_plan(d, name) if isinstance(d, dict) else None
        if w:
            prio = 1 if name in pointed else 0         # later names (merge _n) replace earlier ones at equal priority
            key = w["recorded_at"] or name
            if key not in by_rec or prio >= by_rec[key][0]:
                by_rec[key] = (prio, w)
    main = _read_json(os.path.join(pdir, stage + ".json"))
    w = _win_from_plan(main, stage + ".json") if isinstance(main, dict) else None
    if w:
        by_rec[w["recorded_at"] or stage] = (9, w)
    for e in entries:                                  # index rows whose plan files are gone
        w = _win_from_index(e)
        if w and (w["recorded_at"] or "?") not in by_rec:
            by_rec[w["recorded_at"] or "?"] = (-1, w)
    return sorted((w for _, w in by_rec.values() if zero_leak_win(w, allow)), key=lambda w: w["recorded_at"],
                  reverse=True)


def _fmt_event(ev: dict, seen: set) -> str:
    when = ""
    if ev.get("t") is not None:
        when = f"{'约' if ev.get('time_approx') else ''}{_mmss(ev['t'])}(杀{ev['kills'] if ev.get('kills') is not None else '?'}) "
    op = ev["op"]
    if ev["type"] == "deploy":
        tile = f"[{ev['tile'][0]},{ev['tile'][1]}]" if ev.get("tile") else ""
        arrow = _ARROW.get(ev.get("dir") or "", "")
        face = (arrow + ("" if ev.get("dir_ok") else "?")) if arrow else "?"
        again = "再" if (ev.get("redeploy") or op in seen) else ""
        seen.add(op)
        return f"{when}{again}{op}{tile}{face}"
    if ev["type"] == "skill":
        label = f"{when}技能 {op}" + (f"(S{ev['skill']})" if ev.get("skill") else "")
        if ev.get("pressed"):
            label += "（触摸已核对"
            bounds = ev.get("clock_range")
            if (ev.get("clock_source") in ("dp", "mixed") and isinstance(bounds, (list, tuple)) and len(bounds) == 2
                    and all(isinstance(n, (int, float)) for n in bounds)):
                label += f"，费用钟约 {bounds[0]:g}–{bounds[1]:g} 秒"
            label += "）"
        elif ev.get("visual_cast"):
            label += "（就绪标记消失，按键待核）"
        return label
    return f"{when}{'阵亡' if ev.get('cause') == 'death' else '离场'} {op}"


def _win_head(w: dict) -> str:
    kt = f"{w['kills']}/{w['total']} 击杀" if w.get("kills") is not None else "击杀 ?"
    lk = f"漏 {w['leaks']}" if w.get("leaks") is not None else "漏 ?"
    var = VARIANT_CN.get(w.get("variant"), w.get("variant") or "?")
    return f"（{(w.get('recorded_at') or '?')[:10]}, {kt}, {lk}, {var}）"


def user_win_lines(stage: Optional[str], emergency: bool = False, boss: bool = False,
                   plans_dir: Optional[str] = None, limit: int = 2, first_n: int = 12,
                   rest_n: int = 30) -> tuple[list[str], list[str]]:
    """「你赢过这关（日期, 击杀, 漏, 变体）: 0:22(杀0) 机械师[9,2]↓ → …」 + 「之后: …」 — the user's own verified
    0-leak wins only (user 2026-11-27, zero_leak_win) as a timeline (game time, kills, deploy / skill / 离场 / 阵亡 / 再部署), the variant at hand first; an
    older win of the same variant gets one short 「更早一次」 line (newest first, at most ``limit`` wins)."""
    want = "boss" if boss else ("emergency" if emergency else "normal")
    summ = play_summary_lines(stage, want)              # battle-plan session's per-stage summary (user 11-14)
    try:
        wins = user_battle_wins(stage, plans_dir)
    except Exception:                                  # never let a recorder file break the hand-off
        return summ, (["planner_ai/user_play_summary.json"] if summ else [])
    if not wins:
        return summ, (["planner_ai/user_play_summary.json"] if summ else [])
    lines_s, cites_s = summ, (["planner_ai/user_play_summary.json"] if summ else [])
    same = [w for w in wins if w.get("variant") in (want, None)]
    pick = same[0] if same else wins[0]
    seen: set = set()
    evs = [_fmt_event(e, seen) for e in pick["events"]]
    head = "你赢过这关" if same else f"你赢过这关的{VARIANT_CN.get(pick.get('variant'), pick.get('variant') or '?')}版"
    more = f" …（后面还有 {len(evs) - first_n} 步，见「之后」）" if len(evs) > first_n else ""
    line = head + _win_head(pick) + ": " + (" → ".join(evs[:first_n]) or "?") + more
    if same:
        line += ("——你自己打赢、你确认过 0 漏的，优先照这个；时间 = 游戏内 m:ss，(杀N) = 当时击杀数，格子 [列,行] 从左上数"
                 "（同攻略 / 手册），朝向带 ? 的是录像没看清")
    else:
        line += (f"——这次是{VARIANT_CN.get(want, want)}版，敌人 / 出怪不同，只作参考；格子 [列,行] 从左上数"
                 "（同攻略 / 手册）")
    lines = [line]
    if pick.get("cost_timeline"):
        lines[0] += "。时间取同一条费用钟，约表示该处含推算。"
    covered = pick.get("cooldown_seconds")
    if isinstance(covered, (int, float)) and covered > 0:
        lines[0] += f"。其中 {covered:g} 游戏秒由卡牌再部署倒计时核对。"
    if len(evs) > first_n:
        rest = evs[first_n:]
        lines.append("之后: " + " → ".join(rest[:rest_n])
                     + (f" …（共 {len(evs)} 步，全表见 battle_plans/{pick['src']}）" if len(rest) > rest_n else ""))
    for w in same[1:limit]:
        seen2: set = set()
        ev2 = [_fmt_event(e, seen2) for e in w["events"]]
        lines.append("更早一次" + _win_head(w) + ": " + " → ".join(ev2[:8])
                     + (f" …（共 {len(ev2)} 步）" if len(ev2) > 8 else ""))
    return lines_s + lines, cites_s + ["battle_plans(只读)"]


PLAY_SUMMARY_ON = True      # test switch: user 2026-11-14 （手动操作偏好） → battle-plan session's summary
PLAY_SUMMARY_PATH = os.path.join(os.path.dirname(T.PILOT_DIR), "planner_ai", "user_play_summary.json")


def play_summary_lines(stage: Optional[str], want: str = "normal", path: Optional[str] = None) -> list[str]:
    """planner_ai/user_play_summary.json (written by planner_ai/user_play.py from the user's own verified 0-leak
    fights only; user 2026-11-27): stages[<stage>].latest_win.lines (ready-to-print, with the spawn routes each deploy covers) + the user's notes."""
    if not PLAY_SUMMARY_ON or not stage:
        return []
    try:
        with open(path or PLAY_SUMMARY_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:                                  # noqa: BLE001 - no summary yet: nothing to add
        return []
    if ZERO_LEAK_GATE and (data or {}).get("rule") != ZERO_LEAK_RULE:
        return []                                      # an older summary (before the 0-leak rule): not shown
    s = ((data or {}).get("stages") or {}).get(stage)
    if not isinstance(s, dict) or (ZERO_LEAK_GATE and s.get("zero_leak_verified") is not True):
        return []
    out = []
    lw = s.get("latest_win")
    if isinstance(lw, dict) and lw.get("lines") and (not ZERO_LEAK_GATE or lw.get("zero_leak_verified") is True):
        var = lw.get("variant")
        tag = "" if var in (want, None) else f"（{VARIANT_CN.get(var, var)}版，这次是{VARIANT_CN.get(want, want)}版，只作参考）"
        squad = "、".join(lw.get("squad") or [])
        out.append(f"你的打法汇总{tag}（最新一局 {lw.get('stamp') or '?'}，编队 {squad or '?'}）: "
                   + " | ".join(str(x) for x in lw["lines"][:10]))
    notes = [str(n) for n in (s.get("notes") or [])[:2] if n]
    if notes:
        out.append("你说过: " + "；".join(notes))
    return out


def user_stage_brief_line(stage: Optional[str], pd: Any, squad: Optional[list] = None, emergency: bool = False,
                          boss: bool = False) -> tuple[Optional[str], list[str]]:
    """「推荐打法（已给你用过）: …」 from policy_overlays/96_user_stage_briefs.json user_stage_briefs.<stage>."""
    if not stage:
        return None, []
    b = _pdget(pd, f"user_stage_briefs.{stage}", None)
    if not isinstance(b, dict) or not b.get("plan"):
        return None, []
    plan = b["plan"] if isinstance(b["plan"], list) else [b["plan"]]
    text = "；".join(f"{i}. {p}" for i, p in enumerate(plan, 1))
    want = "boss" if boss else ("emergency" if emergency else "normal")
    var = b.get("variant")
    pre = ""
    if var and var != want and not (boss and var == "boss"):
        pre = f"（这份是{VARIANT_CN.get(var, var)}版的打法，这次是{VARIANT_CN.get(want, want)}版，只作参考）"
    miss = [o for o in (b.get("ops") or []) if squad is not None and o not in squad]
    post = f"（队里现在没有: {'、'.join(miss)} → 换成同位置能做同样事的人）" if miss else ""
    when = " ".join(str(x) for x in (b.get("date"), b.get("given")) if x)
    return f"推荐打法（已给你用过{('，' + when) if when else ''}）{pre}: {text}{post}", \
        [str(b.get("cite") or "user_stage_briefs")]


def handover_note(st: RunState, page: Optional[Page], pd: Any = None, ctx: Any = None,
                  battle_ctx: Optional[dict] = None, mode: str = "user") -> tuple[str, list[str]]:
    bc = battle_ctx or battle_context(st, page)
    stage = bc.get("stage")
    tags = ("（紧急）" if bc.get("emergency") else "") + ("（boss）" if bc.get("boss") else "") \
        + ("（据点）" if bc.get("settlement") else "")
    life = "未知(战后未读到)" if (st.life is None or st.life_stale) else str(st.life)
    if S.normalize_battle_mode(mode) == "fighter":
        head = ("到作战了，交给 fighter 打（fighter.py --live fight，用户规则 11-10 23:20）：pilot 自己不选人、不选技能、"
                "不点「开始行动」，战斗中不发任何输入（H-04）。")
    else:
        head = "到作战了，交给你打：pilot 不选人、不选技能、不点「开始行动」，战斗中不发任何输入（H-04，用户规则 11-10）。"
    lines = [head,
             f"关卡: {stage or '?'}{tags} | 第{st.floor if st.floor is not None else '?'}层"
             + (f" | 来源: {bc.get('source')}" if stage and bc.get("source") else "")
             + f" | 生命 {life}"]
    cites = ["H-04", "LIVE_RUN_GAPS#11"]
    # user 2026-11-13 16:30 「只有需要的时候才带机械师…只能用一次」: an unneeded 应急干员 on the formation → say so
    # (text only: the pilot does not pick operators, H-04)
    from bfpilot import emergency_ops as EM
    eml = EM.handover_lines(st, page, pd, stage)
    if eml:
        lines += eml
        cites.append(EM.CITE)
    # user 11-11 (run 12): the user's own verified wins FIRST (timeline from battle_plans, read-only), then the stage
    # plan the main session gave and the user used (policy_overlays/96_user_stage_briefs.json)
    squad_names = [base_name(e.name) for e in (st.squad or []) if not e.away]
    wl, wc = user_win_lines(stage, emergency=bool(bc.get("emergency")), boss=bool(bc.get("boss")))
    lines += wl
    cites += wc
    bl, bcites = user_stage_brief_line(stage, pd, squad=squad_names or None, emergency=bool(bc.get("emergency")),
                                       boss=bool(bc.get("boss")))
    if bl:
        lines.append(bl)
        cites += bcites
    brief = (st.flags or {}).get("battle_brief") if stage and stage == (st.flags or {}).get("battle_stage") else None
    if isinstance(brief, dict) and (brief.get("enemies") or brief.get("elites")):
        lines.append(f"关卡数据: 敌人约{brief.get('enemies') or '?'} | 精英/BOSS: {brief.get('elites') or '-'}")
    # cross-area EV-e (knowledge integration 2026-11-11): the chosen battle-event option's prep hints (狭路选档 /
    # 汉科隐匿 …).  The table handover itself is printed by template_extras from flags.battle_handover.
    ebc = (st.flags or {}).get("event_battle_commit")
    if isinstance(ebc, dict) and ebc.get("advice"):
        adv = [str(a) for a in ebc["advice"] if a and not ((st.flags or {}).get("battle_handover")
                                                           and str(a).startswith("表: "))]
        if adv:
            lines.append("事件提示: " + " / ".join(adv)[:400])
    # user 2026-11-11 20:00 金乌 wins: 金乌's version of this stage FIRST, as the default (C-BB-35 / 45 / 22 / 46 …);
    # the manual's other readings follow as alternatives
    jl = JW.briefing_lines(pd, stage_alias(stage, pd, st.floor) or stage, squad_names,
                          emergency=bool(bc.get("emergency"))) if stage else []
    if jl:
        lines += jl
        cites.append(JW.CITE)
    notes, ncites = stage_notes(stage, pd, squad=squad_names, emergency=bool(bc.get("emergency")), floor=st.floor)
    if notes:
        lines.append("手册: " + " / ".join(notes))
        cites += ncites
    elif stage:
        lines.append("手册: 没找到这一关的笔记")
    skills, scites = skill_advice(st, page, pd, boss=bool(bc.get("boss")), stage=stage)
    if skills:
        lines.append("技能(按当前精英化): " + "；".join(skills))
        cites += scites
    lines += _lineup_lines(ctx, stage, bool(bc.get("emergency")))
    return "\n".join(lines), list(dict.fromkeys(cites))


def formation_decision(env: Any, page: Page, ctx: Any) -> Decision:
    """FORMATION: always HANDOVER with the note; zero input in every mode."""
    st = env.state
    text, cites = handover_note(st, page, getattr(env, "pd", None), ctx, mode=_env_mode(env))
    return Decision(kind=DecisionKind.HANDOVER, handover_text=text,
                    reason="作战编队页: 战斗归用户，不选人不选技能不点开始行动 (H-04, 11-10)",
                    cites=list(dict.fromkeys(cites + ["C-01"])), policy="battleflow.formation",
                    clear_pending=st.pending is not None)


def _env_mode(env: Any) -> str:
    return S.normalize_battle_mode(getattr(getattr(env, "config", None), "battle_mode", "fighter"))


RECRUIT_SQUAD_VARIANTS = ("temp_recruit", "boost_recruit")


def squad_pick_is_battle_side(page: Page) -> bool:
    sp = page.payload
    return page.kind == PageKind.SQUAD_PICK and getattr(sp, "variant", "viewing") not in RECRUIT_SQUAD_VARIANTS


def squad_pick_decision(env: Any, page: Page, ctx: Any) -> Optional[Decision]:
    """Battle-side squad pick (opened from the formation): HANDOVER, no input.  Recruit variants: None (policy)."""
    if not squad_pick_is_battle_side(page):
        return None
    st = env.state
    text, cites = handover_note(st, None, getattr(env, "pd", None), ctx, mode=_env_mode(env))
    return Decision(kind=DecisionKind.HANDOVER, handover_text="编队选人/选技能页（战斗准备侧）。\n" + text,
                    reason="战斗侧选人页: 用户在选人/技能，pilot 不发输入 (H-04, 11-10)",
                    cites=list(dict.fromkeys(cites + ["C-01"])), policy="battleflow.squad_pick",
                    clear_pending=st.pending is not None and st.pending.kind == "squad")


# ----------------------------------------------------------------------------------------------------------
# 5. the battle recorder (detached, read-only; it is another session's tool: only run it)
# ----------------------------------------------------------------------------------------------------------
@dataclass
class RecorderSession:
    pid: int
    out: str
    started: float
    stage: str
    cmd: list = field(default_factory=list)
    log_path: str = ""
    proc: Any = None                      # subprocess.Popen when started by this invocation

    def to_flag(self) -> dict:
        return {"pid": self.pid, "out": self.out, "started": self.started, "stage": self.stage,
                "log": self.log_path}


_KNOWN_STAGES: Optional[set] = None


def known_stage(name: Optional[str]) -> bool:
    """Stage names the recorder accepts (--stage must pass gamedata.is_stage): blackflow.db st_stages."""
    global _KNOWN_STAGES
    if not name:
        return False
    if _KNOWN_STAGES is None:
        try:
            con = sqlite3.connect(T.DB_URI, uri=True)
            try:
                _KNOWN_STAGES = {r[0] for r in con.execute("select distinct name from st_stages") if r[0]}
            finally:
                con.close()
        except Exception:
            _KNOWN_STAGES = set()
    return name in _KNOWN_STAGES


_FLAG_CACHE: dict[str, set] = {}


def recorder_flags(path: str = RECORDER_PY) -> set:
    """Options the `record` sub-command declares (read from the source; no process, no daemon)."""
    if path not in _FLAG_CACHE:
        try:
            with open(path, encoding="utf-8") as f:
                src = f.read()
        except OSError:
            src = ""
        m = re.search(r'add_parser\("record"\)(.*?)(?:add_parser\(|\Z)', src, re.S)
        _FLAG_CACHE[path] = set(re.findall(r'add_argument\("(--[\w-]+)"', m.group(1) if m else ""))
    return _FLAG_CACHE[path]


def recorder_command(settings: BattleSettings, stage: Optional[str], out_dir: str, *, mode: str,
                     port: Optional[int] = None) -> list:
    if settings.recorder_cmd:
        base = [str(x) for x in settings.recorder_cmd]
        flags = {"--out", "--squad-from-formation", "--stage", "--port"}
    else:
        rp = os.path.join(settings.recorder_dir, "recorder.py")
        base = [sys.executable, "-I", "-X", "utf8", rp]
        flags = recorder_flags(rp)
    cmd = base + ["record", "--stage", stage if stage and (settings.recorder_cmd or known_stage(stage)) else "auto"]
    if "--squad-from-formation" in flags:
        cmd.append("--squad-from-formation")
    if out_dir and "--out" in flags:
        cmd += ["--out", out_dir]
    if mode != "live" and port and "--port" in flags:
        if port in FORBIDDEN_PORTS_NON_LIVE:
            raise ValueError(f"refusing to point a recorder at port {port} outside --live")
        cmd += ["--port", str(port)]
    # the recorder gives up after 10 min without a battle and stops after 25 min (its defaults); the pilot waits up
    # to battle_timeout_s for formation dwell + battle.  Align both so a slow formation is still recorded.
    minutes = ("0" if settings.timeout_s is None and mode == "live" and not settings.recorder_cmd
               else str(max(1, int(-(-float(settings.timeout_s or 0) // 60)))))
    if "--max-wait" in flags:
        cmd += ["--max-wait", minutes]
    if "--max-minutes" in flags:
        cmd += ["--max-minutes", minutes]
    return cmd


# ----------------------------------------------------------------------------------------------------------
# the recorder must stay read-only (safety review v0.2, 2026-11-10)
# ----------------------------------------------------------------------------------------------------------
# `record` options the pilot may pass: all of them only steer what is READ and where files go.  Never another
# sub-command (merge / summarize / replay-test), never --port in live mode.
RECORDER_SAFE_FLAGS = {"--stage": True, "--squad-from-formation": False, "--out": True, "--max-wait": True,
                       "--max-minutes": True, "--port": True}           # flag -> takes a value
_ARKLINK_MARKERS = ("def screen(", "READ_STATEMENTS")


def check_recorder_argv(cmd: list, *, mode: str) -> Optional[str]:
    """None when this recorder argv is acceptable, else the reason.  The sub-command is `record` and every option
    after it is in RECORDER_SAFE_FLAGS (no --port in live mode)."""
    try:
        i = cmd.index("record")
    except ValueError:
        return "argv 里没有 `record` 子命令"
    j = i + 1
    while j < len(cmd):
        tok = str(cmd[j])
        if tok not in RECORDER_SAFE_FLAGS:
            return f"记录器参数 {tok!r} 不在只读白名单里"
        if tok == "--port" and mode == "live":
            return "--live 下不给记录器 --port（它自己只连 17317 且只读）"
        if RECORDER_SAFE_FLAGS[tok]:
            if j + 1 >= len(cmd) or str(cmd[j + 1]).startswith("--"):
                return f"记录器参数 {tok} 缺少值"
            j += 2
        else:
            j += 1
    return None


def live_recorder_problem(settings: BattleSettings) -> Optional[str]:
    """--live only runs <blackflow>/battlerec/recorder.py, and only while its ark link is still the read-only
    allowlist (arklink.screen: see / cards / stage / shot / battlemap).  config.json `battlerec_cmd` /
    `battlerec_dir` are for offline tests; in --live they make the pilot refuse the recorder (the read-only wait
    still happens).  Returns None when the recorder may be started."""
    if settings.recorder_cmd:
        return "config battlerec_cmd 只给离线测试用，--live 只运行 blackflow/battlerec/recorder.py"
    rdir = os.path.normcase(os.path.abspath(settings.recorder_dir or ""))
    if rdir != os.path.normcase(os.path.abspath(BATTLEREC_DIR)):
        return f"--live 只运行 {BATTLEREC_DIR}\\recorder.py（配置给的是 {settings.recorder_dir}）"
    rp, ap = os.path.join(BATTLEREC_DIR, "recorder.py"), os.path.join(BATTLEREC_DIR, "arklink.py")
    try:
        with open(rp, encoding="utf-8") as f:
            rsrc = f.read()
        with open(ap, encoding="utf-8") as f:
            asrc = f.read()
    except OSError as e:
        return f"读不到记录器源码 ({type(e).__name__}: {e})"
    if not all(m in asrc for m in _ARKLINK_MARKERS):
        return "battlerec/arklink.py 里找不到只读白名单 screen()/READ_STATEMENTS，先人工确认记录器仍然只读"
    if not re.search(r"^from arklink import ArkReader\b", rsrc, re.M):
        return "recorder.py 不再通过 arklink.ArkReader 读 ark，先人工确认记录器仍然只读"
    if re.search(r"^\s*(?:import|from)\s+(?:urllib|http|socket|requests)\b", rsrc, re.M):
        return "recorder.py 自己连网络（应只经 arklink），先人工确认记录器仍然只读"
    return None


def _creationflags() -> int:
    if os.name != "nt":
        return 0
    return getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def pid_alive(pid: Optional[int]) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        try:
            import ctypes
            k = ctypes.windll.kernel32
            h = k.OpenProcess(0x1000, False, int(pid))          # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return False
            try:
                code = ctypes.c_ulong()
                if not k.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == 259                           # STILL_ACTIVE
            finally:
                k.CloseHandle(h)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


PID_IMAGE_CHECK_ON = True   # test switch: run 29 — the saved recorder pid was reused by conhost.exe


def pid_image(pid: Optional[int]) -> Optional[str]:
    """Windows: the executable path of a live pid (None = unknown / not Windows)."""
    if not pid or os.name != "nt":
        return None
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return None
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = ctypes.c_ulong(1024)
            if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return None
            return buf.value
        finally:
            k.CloseHandle(h)
    except Exception:                                 # noqa: BLE001
        return None


def session_alive(sess: Optional[RecorderSession]) -> bool:
    if sess is None:
        return False
    if sess.proc is not None:
        return sess.proc.poll() is None
    if not pid_alive(sess.pid):
        return False
    if PID_IMAGE_CHECK_ON:
        # run 29 (2026-11-14): 遗忘时间's recorder pid 37744 ended and was reused by conhost.exe → the next battle
        # (急不可耐, the user's win) got 「已在运行」 and was never recorded.  The recorder is always a python process.
        img = pid_image(sess.pid)
        if img is not None and "python" not in os.path.basename(img).lower():
            return False
    return True


def session_from_state(st: RunState) -> Optional[RecorderSession]:
    d = (st.flags or {}).get("_battle_session")
    if not isinstance(d, dict) or not d.get("pid"):
        return None
    return RecorderSession(pid=int(d["pid"]), out=str(d.get("out") or ""), started=float(d.get("started") or 0),
                           stage=str(d.get("stage") or ""), log_path=str(d.get("log") or ""))


def start_recorder(env: Any, settings: BattleSettings, stage: Optional[str], *,
                   sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time
                   ) -> tuple[Optional[RecorderSession], str]:
    """(session or None, message).  Live mode starts battlerec; other modes only a configured fake command."""
    st = env.state
    if not settings.recorder:
        return None, "战斗记录器: 已关闭 (config battlerec=false)"
    old = session_from_state(st)
    if old is not None and session_alive(old):
        return old, f"战斗记录器: 已在运行 (pid {old.pid})"
    if old is not None:
        st.flags.pop("_battle_session", None)
    if env.mode != "live" and not settings.recorder_cmd:
        return None, ""                               # offline / fixture: no recorder, nothing to report
    if not settings.recorder_cmd and not os.path.exists(os.path.join(settings.recorder_dir, "recorder.py")):
        return None, "战斗记录器: battlerec/recorder.py 不存在，只做只读等待"
    if env.mode == "live":
        why = live_recorder_problem(settings)
        if why:
            return None, f"战斗记录器: 未启动（{why}），只做只读等待"
    log_dir = getattr(getattr(env, "log", None), "dir", None) or os.path.join(T.LOG_DIR, st.run_id or "battles")
    n = len(st.battles or []) + 1
    out_root = os.path.join(log_dir, "battles")
    try:
        os.makedirs(out_root, exist_ok=True)
    except OSError:
        pass
    safe = re.sub(r"[^\w一-鿿-]+", "_", stage or "auto")
    log_path = os.path.join(out_root, f"{n:02d}_{safe}_recorder.txt")
    tried: list[str] = []
    for stg in ([stage, None] if stage else [None]):
        try:
            cmd = recorder_command(settings, stg, out_root, mode=env.mode, port=getattr(env.client, "port", None))
        except ValueError as e:
            return None, f"战斗记录器: 未启动 ({e})"
        why = check_recorder_argv(cmd, mode=env.mode)
        if why:
            return None, f"战斗记录器: 未启动（{why}），只做只读等待"
        try:
            lf = open(log_path, "a", encoding="utf-8")
        except OSError:
            lf = subprocess.DEVNULL
        envv = dict(os.environ)
        envv["PYTHONIOENCODING"] = "utf-8"
        envv["PYTHONDONTWRITEBYTECODE"] = "1"            # battlerec/ belongs to another session: no __pycache__ there
        try:
            proc = subprocess.Popen(cmd, cwd=settings.recorder_dir if os.path.isdir(settings.recorder_dir) else None,
                                    stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, env=envv,
                                    creationflags=_creationflags(), close_fds=True)
        except Exception as e:
            return None, f"战斗记录器: 启动失败 ({type(e).__name__}: {e})，只做只读等待"
        finally:
            if lf is not subprocess.DEVNULL:
                try:
                    lf.close()
                except Exception:
                    pass
        t0 = clock()
        while proc.poll() is None and clock() - t0 < settings.startup_check_s:
            sleep(0.2)
        code = proc.poll()
        if code is None:
            sess = RecorderSession(pid=proc.pid, out=out_root, started=time.time(), stage=stg or "auto", cmd=cmd,
                                   log_path=log_path, proc=proc)
            st.flags["_battle_session"] = sess.to_flag()
            return sess, f"战斗记录器: 已启动 pid {proc.pid} (--stage {stg or 'auto'}) → {out_root}"
        tried.append(f"--stage {stg or 'auto'} 退出码 {code}")
        if code != 2:
            break
    return None, f"战斗记录器: 没能运行 ({'; '.join(tried)}，见 {log_path})，只做只读等待"


def stop_recorder(env: Any, sess: Optional[RecorderSession], settings: BattleSettings, *, grace: bool,
                  sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time) -> str:
    """Let the recorder finish (it stops by itself on the result page) for up to grace_s, then terminate it.
    A recorder from an earlier invocation (no process handle) is only terminated when it is still a python
    process, so a recycled pid is never killed."""
    st = env.state
    if sess is None:
        sess = session_from_state(st)
    if sess is None:
        return ""
    msg = ""
    if grace:
        t0 = clock()
        while session_alive(sess) and clock() - t0 < settings.grace_s:
            sleep(min(2.0, max(0.05, settings.grace_s / 30)))
    if session_alive(sess):
        try:
            if sess.proc is not None:
                sess.proc.terminate()
                try:
                    sess.proc.wait(timeout=10)
                except Exception:
                    pass
                msg = f"战斗记录器 pid {sess.pid} 已结束 (terminate)"
            elif _is_python_pid(sess.pid):
                subprocess.run(["taskkill", "/PID", str(sess.pid), "/T", "/F"] if os.name == "nt"
                               else ["kill", str(sess.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               timeout=15)
                msg = f"战斗记录器 pid {sess.pid} 已结束 (taskkill)"
            else:
                msg = f"pid {sess.pid} 不是 python 进程，不动它"
        except Exception as e:
            msg = f"结束战斗记录器失败: {type(e).__name__}: {e}"
    else:
        code = sess.proc.poll() if sess.proc is not None else None
        msg = f"战斗记录器 pid {sess.pid} 已自行退出" + (f" (退出码 {code})" if code is not None else "")
    st.flags.pop("_battle_session", None)
    return msg


def _is_python_pid(pid: int) -> bool:
    if os.name != "nt":
        return pid_alive(pid)
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, int(pid))
        if not h:
            return False
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(1024)
            if not k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return False
            return "python" in os.path.basename(buf.value).lower()
        finally:
            k.CloseHandle(h)
    except Exception:
        return False


# ----------------------------------------------------------------------------------------------------------
# 6. the read-only wait
# ----------------------------------------------------------------------------------------------------------
def page_failed(page: Page) -> bool:
    if getattr(page.payload, "failed", False):
        return True
    if page.scene == "battle_failed":
        return True
    return any("行动失败" in (t.t or "") for t in page.texts[:40]) or any("行动失败" in l for l in page.info[:6])


def is_battle_page(page: Page) -> bool:
    return page.kind == PageKind.BATTLE or page.scene in BATTLE_SCENES or page_failed(page)


# ark #57: battle_menu = the in-battle gear menu (已暂停 | 继续 | 放弃行动): still the user's battle — the pilot never
# presses 继续 / 放弃行动 there (H-04: no input at all during a user battle)
BATTLE_SCENES = ("in_battle", "battle_paused", "battle_menu", "battle_failed")


_AFTER_BATTLE_INFO = re.compile(r"^(剧情动画|本次探索结算页|本次探索新解锁收藏品|肉鸽结算|特勤经验转化)")


def after_battle_page(page: Page) -> bool:
    """An UNKNOWN page that can only follow a finished battle: the ending cut-scene (`剧情动画(结局/过场)`) or the
    run-end cards parse does not classify.  v0.2 integration (rogue8 0283 → 0295): after the final boss the game
    shows the cut-scene, which waits for a tap; classify_wait called it 'user' and the read-only wait would sit
    there until battle_timeout_s (1 h)."""
    return page.kind == PageKind.UNKNOWN and any(_AFTER_BATTLE_INFO.match(l or "") for l in page.info[:4])


def classify_wait(page: Page, battle_seen: bool) -> str:
    """'battle' | 'user' (still the user's: keep waiting) | 'end' (result: continue the run) | 'left' (the user
    left the formation without a battle: STOP)."""
    pk, pl = page.kind, page.payload
    if is_battle_page(page):
        return "battle"
    if battle_seen and after_battle_page(page):
        return "end"
    if pk in (PageKind.FORMATION, PageKind.SQUAD_PICK, PageKind.ENEMY_INTEL, PageKind.UNKNOWN):
        return "user"
    if pk == PageKind.POPUP and getattr(pl, "kind", None) in (PopupKind.PREPARE, PopupKind.HIRED_LEAVES):
        return "user"
    if pk == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage):
        if pl.kind == TrivialKind.LOADING:
            return "user"
        if pl.kind in (TrivialKind.BATTLE_RESULT, TrivialKind.RUN_SUMMARY):
            return "end"
        return "end" if battle_seen else "user"
    if pk in (PageKind.LOOT, PageKind.LOOT_PICK, PageKind.ROGUE_MAIN, PageKind.COMMISSION):
        return "end"
    if battle_seen:
        return "end"
    return "left"


def strong_end(page: Page) -> bool:
    """A page that only exists once a battle is over: the result card (作战结算), the run-end pages, the ending
    cut-scene, loot / N选1 and the theme main page.  The read-only wait ends on the first sight of one of these.
    Any other page after a battle (map, event, a popup, other continue cards) ends the wait only when the NEXT poll
    agrees, so one misread frame in the middle of the user's battle can never hand the game back to the pilot's
    taps (safety review v0.2, 2026-11-10)."""
    pl = page.payload
    if after_battle_page(page):
        return True
    if page.kind == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage) \
            and pl.kind in (TrivialKind.BATTLE_RESULT, TrivialKind.RUN_SUMMARY):
        return True
    return page.kind in (PageKind.LOOT, PageKind.LOOT_PICK, PageKind.ROGUE_MAIN)


@dataclass
class WaitResult:
    kind: str                       # ended | left | timeout | error | not_waited
    message: str = ""
    page: Optional[Page] = None
    battle_seen: bool = False
    failed: bool = False
    polls: int = 0
    seconds: float = 0.0
    session: Any = None             # the recorder session at the end (#26: a loading-page restart replaces it)
    fighter: Optional[dict] = None  # the fighter's RESULT json (#11)


def can_wait(env: Any, settings: BattleSettings) -> bool:
    if getattr(env, "dry_run", False):
        return False
    return env.mode == "live" or settings.wait_outside_live


_REC_ANNOUNCE_RE = re.compile(r"recording to \S|文件 recording:")


def wait_recording_dir(sess: Optional[RecorderSession], settings: BattleSettings, *,
                       sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time) -> bool:
    """audit #11 (flaky StageRename test, real too): under load the recorder subprocess had not created its
    `<stamp>_<stage>` dir yet when the 「关卡更正」 restart terminated it → no superseded recording.  Wait (bounded by
    settings.restart_wait_dir_s, read-only) until the running recorder has announced its dir in its log.  True = seen."""
    if sess is None or not session_alive(sess) or not getattr(sess, "log_path", None):
        return False
    t0 = clock()
    while True:
        try:
            with open(sess.log_path, encoding="utf-8", errors="replace") as f:
                if _REC_ANNOUNCE_RE.search(f.read()):
                    return True
        except OSError:
            pass
        if clock() - t0 >= float(getattr(settings, "restart_wait_dir_s", 0) or 0) or not session_alive(sess):
            return False
        sleep(0.1)


def restart_recorder(env: Any, settings: BattleSettings, sess: Optional[RecorderSession], stage: str, *,
                     sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.time
                     ) -> tuple[Optional[RecorderSession], str]:
    """#26: the loading page names another stage than the recorder was started with: stop it, start it again."""
    wait_recording_dir(sess, settings, sleep=sleep, clock=clock)
    m1 = stop_recorder(env, sess, settings, grace=False, sleep=sleep, clock=clock)
    new, m2 = start_recorder(env, settings, stage, sleep=sleep, clock=clock)
    return new, "；".join(m for m in (m1, m2) if m)


def _loading_correction(env: Any, settings: BattleSettings, sess: Optional[RecorderSession], page: Page, *,
                        sleep, clock) -> Optional[RecorderSession]:
    """#26: on 「关卡加载中: 关卡=Y」 correct the stage memo; restart a recorder that runs with another --stage."""
    pl = page.payload
    if not (page.kind == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage) and pl.kind == TrivialKind.LOADING
            and pl.stage):
        return sess
    st = env.state
    old = (sess.stage if sess is not None else None) or st.flags.get("battle_stage")
    st.flags["battle_stage"] = pl.stage
    st.flags["battle_stage_source"] = "加载页"
    st.flags["battle_stage_floor"] = st.floor
    if old and old != "auto" and old != pl.stage:
        _emit(env, f"[battle] 关卡更正: {old} → {pl.stage} (加载页)")
        if sess is not None and sess.stage not in ("", "auto"):
            new, msg = restart_recorder(env, settings, sess, pl.stage, sleep=sleep, clock=clock)
            if msg:
                _emit(env, msg)
            _ctx_hook(env, "restart", sess, new, pl.stage)   # 11-13 18:10: the stopped recording gets its context
            sess = new
    return sess


def _battle_transition(page: Optional[Page], battle_seen: bool) -> bool:
    return page is not None and (
        page.scene in ("loading", "stage_loading", "battle_failed")
        or (isinstance(page.payload, T.TrivialPage) and page.payload.kind == TrivialKind.LOADING)
        or (battle_seen and page.kind == PageKind.UNKNOWN))


def _late_wave_hint(page: Optional[Page]) -> Optional[str]:
    """A scheduling hint only. 败叶 can still have active enemies at 6/6."""
    if page is None or page.kind != PageKind.BATTLE or page.scene != "in_battle":
        return None
    hud = page.payload
    if not isinstance(hud, T.BattleInfo) or hud.paused:
        return None
    kills, total = hud.kills, hud.kills_total
    if type(kills) is int and type(total) is int and 0 < kills <= total:
        if kills == total:
            return "full"
        if total - kills <= 2 and kills * 5 >= total * 4:
            return "near"
    # 对决关 show a countdown instead of kills. Read only the HUD line from arkinfo.
    if any(re.search(r"(?:^| )倒计时=0:0[0-5](?!\d)", line or "") for line in page.info[:2]):
        return "full"
    return None


def _manual_poll_delay(page: Optional[Page], elapsed: float, transition_reads: int,
                       *, battle_seen: bool, confirming: bool, late_wave: bool = False) -> float:
    """Aim for start-to-start intervals. Keep a real idle gap even when OCR is slow."""
    if confirming:
        # Two weak readings must not be two captures of the same animation frame.
        period, idle = 1.5, .55
    elif _battle_transition(page, battle_seen) and transition_reads <= 5:
        # A short burst covers the loading screen before the result or loot card.
        period, idle = .65, .15
    elif page and (page.scene in ("battle_paused", "battle_menu") or
                   page.kind in (PageKind.FORMATION, PageKind.SQUAD_PICK, PageKind.ENEMY_INTEL)):
        period, idle = 3., .6
    elif late_wave:
        period, idle = .95, .18
    elif battle_seen:
        period, idle = 1.8, .35
    else:
        period, idle = 2.5, .5
    return max(idle, period - max(0., elapsed))


def wait_battle(env: Any, settings: BattleSettings, sess: Optional[RecorderSession] = None, *,
                initial: Optional[Page] = None, sleep: Callable[[float], None] = time.sleep,
                clock: Callable[[], float] = time.time, battle_seen: bool = False) -> WaitResult:
    """Poll `see` (observe + classify only) until the battle is over.  Never runs a script, never taps.
    battle_seen=True: the battle is known to have happened (the fighter fought it, #11)."""
    from bfpilot import engine as E                  # lazy (engine imports this module lazily too)
    t0 = clock()
    battle_seen = battle_seen or (initial is not None and is_battle_page(initial))
    failed = initial is not None and page_failed(initial)
    last_kind = initial.kind.value if initial is not None else None
    polls = errors = 0
    weak_end = 0                                     # consecutive weak "battle over" polls (see strong_end)
    left_reads = transition_reads = 0
    weak_kind = None
    # Leave recorder contention, custom polling and automated fights on their existing schedules.
    adaptive = (getattr(env, "mode", None) == "live" and not getattr(env, "dry_run", False)
                and not getattr(env, "validate", False) and settings.mode == "user"
                and settings.manual_battles_only and not settings.recorder and sess is None
                and settings.poll_s == BattleSettings.poll_s)
    started = previous = None
    # Per battle, not per HUD change. A stuck or flickering counter cannot keep OCR in a busy loop.
    bursts = {"near": 4, "full": 6}
    menu_open = False                                # ark #57 battle_menu seen on the last battle poll (log once)
    page = initial
    while settings.timeout_s is None or clock() - t0 < settings.timeout_s:
        if adaptive and not errors:
            elapsed = clock() - started if started is not None else 0.
            hint = _late_wave_hint(page)
            quick = bursts.get(hint, 0) > 0
            if quick:
                bursts[hint] -= 1
            sleep(_manual_poll_delay(page, elapsed, transition_reads, battle_seen=battle_seen,
                                     confirming=bool(weak_end or left_reads), late_wave=quick))
        else:
            # The recorder already tracks the HUD. Wake on its exit instead
            # of sleeping through up to 15 seconds of the reward screen.
            # The next read must still independently confirm the result.
            active = session_alive(sess)
            recorder_proc = getattr(sess, "proc", None)
            if (active and getattr(env, "mode", None) == "live"
                    and isinstance(recorder_proc, subprocess.Popen) and sleep is time.sleep):
                try:
                    recorder_proc.wait(timeout=settings.poll_recorder_s)
                except subprocess.TimeoutExpired:
                    pass
            else:
                sleep(settings.poll_recorder_s if active else settings.poll_s)
        if adaptive:
            previous, started = started, clock()
        try:
            _, page = E.observe_and_classify(env)
        except Exception as e:
            if adaptive:
                weak_end = left_reads = 0
                weak_kind = None
            errors += 1
            if errors >= settings.max_observe_errors:
                return WaitResult("error", f"看画面连续失败 {errors} 次: {type(e).__name__}: {e}", page,
                                  battle_seen, failed, polls, clock() - t0)
            continue
        errors = 0
        polls += 1
        sess = _loading_correction(env, settings, sess, page, sleep=sleep, clock=clock)
        c = classify_wait(page, battle_seen)
        if adaptive:
            transition_reads = transition_reads + 1 if _battle_transition(page, battle_seen) else 0
            if c == "end" and not strong_end(page):
                kind = (page.kind, getattr(page.payload, "kind", None))
                if weak_kind != kind:
                    weak_end = 0
                weak_kind = kind
        if page.kind.value != last_kind:
            _emit(env, f"[battle wait] {page.kind.value} scene={page.scene} → {c}")
            last_kind = page.kind.value
        if c != "end":
            weak_end = 0
        if c == "battle":
            battle_seen = True
            failed = failed or page_failed(page)
            left_reads = 0
            menu = page.scene == "battle_menu"
            if menu and not menu_open:
                _emit(env, "[battle wait] 战斗内菜单开着(已暂停)：战斗还没结束，只读等待；pilot 不点「继续」也不点「放弃行动」(H-04)")
            menu_open = menu
            continue
        if c == "user":
            left_reads = 0
            if page.kind == PageKind.POPUP and getattr(page.payload, "kind", None) == PopupKind.HIRED_LEAVES:
                _hired_dialog_note(env, page)
            if page.kind == PageKind.FORMATION and not battle_seen:
                try:                                 # the user may still change the formation: the last one counts
                    from bfpilot import emergency_ops as EM
                    EM.note_formation(env.state, page, getattr(env.state, "step", 0) or 0)
                except Exception:                    # noqa: BLE001 - bookkeeping only, never blocks the wait
                    pass
            continue
        if c == "end" and battle_seen and not strong_end(page) and weak_end < 1:
            weak_end += 1                            # e.g. a map / event frame right after the battle: look again
            _emit(env, f"[battle wait] {page.kind.value} 像是打完了，下一次再看一眼确认（只读）")
            continue
        if c == "end":
            res = "行动失败" if failed else "作战结束"
            if after_battle_page(page) or (isinstance(page.payload, T.TrivialPage)
                                           and page.payload.kind == TrivialKind.RUN_SUMMARY):
                res += "，本局也结束了 (结局/结算画面)"
            res += f"，现在是 {page.kind.value}"
            if adaptive:
                res += f"，末次识别 {clock()-started:.2f} 秒"
                if previous is not None:
                    res += f"，两次开始读图相隔 {started-previous:.2f} 秒"
            return WaitResult("ended", res, page, battle_seen, failed, polls,
                              clock() - t0, session=sess)
        # LRG #47 (2026-11-12): one stray map frame right after the skill check (page transition) ended the wait
        # although the formation page was still up → only two non-formation reads in a row count as 「离开了编队」
        left_reads += 1
        if left_reads < 2:
            _emit(env, f"[battle wait] 看到 {page.kind.value}，再看一眼确认是不是真的离开了编队（只读）")
            continue
        return WaitResult("left", f"还没开打就离开了编队（现在是 {page.kind.value}）：停下来问你接下来怎么做",
                          page, battle_seen, failed, polls, clock() - t0, session=sess)
    return WaitResult("timeout", f"等了 {int(settings.timeout_s)} 秒战斗还没结束", page, battle_seen, failed, polls,
                      clock() - t0, session=sess)


def _hired_dialog_note(env: Any, page: Page) -> None:
    """Read-only (user mode): the 「应急干员X将在本次战斗后离开」 dialog names a one-battle operator → mark him in the
    state (shop / 典训 targets ignore him) and, when this stage does not need him, print the user's rule once."""
    from bfpilot import emergency_ops as EM
    st = env.state
    names = EM.leaving_names([getattr(page.payload, "text", "") or ""] + list(page.info or []))
    new = [n for n in names if EM.mark(st, n)]
    if not new:
        return
    _save(env)
    stage = (st.flags or {}).get("battle_stage")
    for n in new:
        if not EM.needed(n, stage, getattr(env, "pd", None), st.flags)[0]:
            _emit(env, "[battle wait] " + EM.DEFAULT_LINE.format(name=n) + "：弹窗点「取消」，不点确认")


def pending_feature_plan(st: RunState, sess: Any = None) -> str:
    """v10 H3-5 (LRG #73): the user played a stage-feature version (遗忘时间 刺箱子) → remember that it must be saved as
    battle_plans/user_confirmed/<stage>_<features>.json + an overlay 93 entry.  Never written automatically (the user
    approves the plan first); `pilot.py state show` keeps printing it until the flag is cleared."""
    last = st.flags.get("stage_feature_last") or {}
    feats = list(last.get("features") or [])
    stage = last.get("stage")
    if not feats or not stage:
        return ""
    st.flags["pending_feature_plan"] = {"stage": stage, "features": feats,
                                        "rec_dir": getattr(sess, "out_dir", None) if sess is not None else None,
                                        "run": getattr(st, "run_id", "")}
    return pending_feature_text(st)


def pending_feature_text(st: RunState) -> str:
    p = (st.flags or {}).get("pending_feature_plan")
    if not isinstance(p, dict) or not p.get("stage"):
        return ""
    f = "_".join(p.get("features") or [])
    return (f"[待存] 用户打了 {p['stage']}({'、'.join(p.get('features') or [])}) — 存成 battle_plans/user_confirmed/"
            f"{p['stage']}_{f}.json，并在 overlay 93 auto_replay 加一条 features:{list(p.get('features') or [])}（等用户确认；"
            "只有用户说这场 0 漏才当样本，漏怪 / 不确定只留录像）"
            + (f"；录像 {p['rec_dir']}" if p.get("rec_dir") else ""))


def after_battle(st: RunState, res: WaitResult) -> None:
    """Bookkeeping after the wait: life is stale (re-read on the next HUD), remember a failed battle."""
    st.life_stale = True
    if res.kind == "ended":
        st.flags["last_battle_failed"] = bool(res.failed)
        if res.failed:                                  # VOD-PD-ECO-01: a failed battle is never perfect
            S.note_battle_outcome(st, None, failed=True, source="作战失败(等待结果)")
        st.counters["battles_waited"] = st.counters.get("battles_waited", 0) + 1
        st.flags.pop("_last_go", None)
        st.flags.pop("battle_stage_refused", None)
        if res.battle_seen:
            # user 2026-11-13 16:30 「只有需要的时候才带机械师，现在的机械师是临时的，只能用一次」: the one-battle
            # operators that stood in this battle's formation are used up (removed, never brought / counted again)
            from bfpilot import emergency_ops as EM
            gone = EM.spend_after_battle(st, getattr(st, "step", 0) or 0, require_formation=True)
            if gone:
                res.message = (res.message or "") + f"；应急/临时干员 {'、'.join(gone)} 这场用掉了（只能用一次）"
    elif res.kind == "left" and not res.battle_seen:
        # v10 H3-2 (LRG #85, HANDOFF §3 #2): the user backed out of the formation → the node is not visited
        cell = S.undo_last_go(st)
        if cell:
            res.message = (res.message or "") + f"；{cell} 没打，已改回未访问"


# ----------------------------------------------------------------------------------------------------------
# 7. hand-off orchestration and the run modes
# ----------------------------------------------------------------------------------------------------------
def _save(env: Any) -> None:
    try:
        from bfpilot import engine as E
        E._save(env)
    except Exception:
        pass


def _ctx_hook(env: Any, name: str, *args: Any, **kw: Any) -> Any:
    """user 2026-11-13 （手动操作偏好）: context.json (planner_ai-context/1) in every
    recording dir (bfpilot/context_json.py).  A failure is printed to the console and never touches the battle."""
    try:
        from bfpilot import context_json as CJ
        return getattr(CJ, name)(env, *args, **kw)
    except Exception as e:                            # noqa: BLE001
        _emit(env, f"[context] {name} 出错（不影响战斗流程）: {type(e).__name__}: {e}")
        return None


PRE_HANDOVER_ON = True      # test switch: run 28 — plain `run --until battle` also gets skill_check + 应急干员 removal


def _drop_emergency(env: Any, out: StepOutcome, sleep) -> None:
    """user 2026-11-14 「不需要机械师的时候不要让临时机械师入队」: take an unneeded 应急干员 off the formation."""
    from bfpilot import autoreplay as AR
    try:
        lp = getattr(env, "last_page", None)
        bcx = battle_context(env.state, lp) if lp is not None else {}
        cur, why = AR.drop_for_user(env, lp, bcx.get("stage"), sleep=sleep)
        if why:
            out.message = f"{out.message or ''}\n移出应急干员没成功: {why}（请手动移出）".strip()
        elif cur is not None and cur is not lp:
            env.last_page = cur
            out.message = f"{out.message or ''}\n已把这关不需要的应急干员移出编队（用户 2026-11-14）".strip()
    except Exception as e:                            # noqa: BLE001 - never block the hand-off
        out.message = f"{out.message or ''}\n移出应急干员出错: {type(e).__name__}: {e}（请手动移出）".strip()


def on_handover(env: Any, out: StepOutcome, settings: BattleSettings, *, sleep=time.sleep, clock=time.time
                ) -> tuple[Optional[RecorderSession], str]:
    """At a battle hand-off (plain `run`, exit 10): start the recorder (live, not dry-run).  Returns the
    session and a message line for the user."""
    if getattr(env, "dry_run", False):
        return None, ""                               # dry-run: never start anything
    if S.normalize_battle_mode(settings.mode) == "fighter":
        # #11: the fighter writes its own record (fighter/DESIGN.md §11); battlerec would record the fighter's
        # battle as "the user's layout".  Only `--battle-mode user` starts battlerec.
        return None, ""
    page = getattr(env, "last_page", None)
    if (not settings.manual_battles_only and PRE_HANDOVER_ON and page is not None and page.kind == PageKind.FORMATION and can_wait(env, settings)
            and getattr(env, "_pre_handover_step", None) != getattr(env.state, "step", None)):
        # run 28 (2026-11-14): `run --until battle` handed over without the skill check (user 11-12 09:19) and with
        # the temporary 机械师 still in (user 11-14) — through_battle did both, the plain hand-off did neither
        env._pre_handover_step = getattr(env.state, "step", None)
        skill_check(env, out)
        _drop_emergency(env, out, sleep)
        page = getattr(env, "last_page", None)
    if page is not None and not (page.kind in (PageKind.FORMATION, PageKind.SQUAD_PICK, PageKind.BATTLE,
                                               PageKind.POPUP) or _is_stage_loading(page)):
        return None, ""
    stage = battle_context(env.state, page).get("stage")
    sess, msg = start_recorder(env, settings, stage, sleep=sleep, clock=clock)
    if PLAIN_CONTEXT_ON and sess is not None and getattr(env, "_ctx_started_step", None) != getattr(env.state, "step", None):
        # run 29 (2026-11-14): plain `run --until battle` recordings had no context.json (user 11-13 17:10
        # （手动操作偏好）) — through_battle wrote it, the plain hand-off did not
        env._ctx_started_step = getattr(env.state, "step", None)
        _ctx_hook(env, "start", sess, page)
    _save(env)
    return sess, msg


PLAIN_CONTEXT_ON = True     # test switch: run 29 — context.json for plain `run --until battle` hand-offs


def finish_stale_context(env: Any) -> Optional[str]:
    """The next pilot start after a plain hand-off: the recorder has exited → write its context.json (the
    pending snapshot from the hand-off) into the recording dir.  A live recorder: nothing yet."""
    if not PLAIN_CONTEXT_ON:
        return None
    try:
        from bfpilot import context_json as CJ
        info = (env.state.flags or {}).get(CJ.FLAG)
    except Exception:                                 # noqa: BLE001
        return None
    if not isinstance(info, dict) or not info.get("pending"):
        return None
    sess = session_from_state(env.state)
    if sess is not None and session_alive(sess):
        return None
    return _ctx_hook(env, "finish", sess, None)


def _is_stage_loading(page: Optional[Page]) -> bool:
    return page is not None and page.kind == PageKind.TRIVIAL and isinstance(page.payload, T.TrivialPage) \
        and page.payload.kind == TrivialKind.LOADING


# ----------------------------------------------------------------------------------------------------------
# 7a. the fighter (LIVE_RUN_GAPS #11 / #30-fighter, user rule 11-10 23:20: Claude fights battles)
# ----------------------------------------------------------------------------------------------------------
FIGHTER_VARIANTS = ("normal", "emergency", "boss")


def fighter_base(settings: BattleSettings) -> list:
    """argv up to and including `--live fight`.  fighter_cmd replaces the program part (tests only; a config file
    can never set it); `--live fight` is appended when the override does not carry it."""
    base = [str(x) for x in (settings.fighter_cmd or
                             [sys.executable, "-I", "-X", "utf8", FIGHTER_PY, "--live", "fight"])]
    if "fight" not in base:
        base += ["--live", "fight"]
    return base


def check_fighter_argv(cmd: list) -> Optional[str]:
    """None when the fighter argv is acceptable, else the reason (#11).  After the program: exactly `--live fight`,
    then optionally `--stage <a known stage>` and `--variant normal|emergency|boss`.  Anything else (--plan,
    --no-formation, --dry, another sub-command) is refused."""
    cmd = [str(x) for x in cmd]
    try:
        i = cmd.index("fight")
    except ValueError:
        return "argv 里没有 `fight` 子命令"
    if i == 0 or cmd[i - 1] != "--live":
        return "fighter 只用 `--live fight`"
    seen: set = set()
    j = i + 1
    while j < len(cmd):
        tok = cmd[j]
        if tok not in ("--stage", "--variant") or tok in seen:
            return f"fighter 参数 {tok!r} 不在白名单里（只允许 --stage / --variant）"
        if j + 1 >= len(cmd):
            return f"fighter 参数 {tok} 缺少值"
        val = cmd[j + 1]
        if tok == "--stage" and not known_stage(val):
            return f"--stage {val!r} 不是已知关卡名"
        if tok == "--variant" and val not in FIGHTER_VARIANTS:
            return f"--variant {val!r} 只能是 normal / emergency / boss"
        seen.add(tok)
        j += 2
    return None


def fighter_command(settings: BattleSettings, bc: dict) -> list:
    cmd = fighter_base(settings)
    stage = bc.get("stage")
    if stage and known_stage(stage):
        cmd += ["--stage", str(stage)]
    cmd += ["--variant", battle_variant(bc)]
    return cmd


FIGHTER_AUTH_AT = "2026-11-10 23:20"     # the user's rule 「战斗你也要自己打…」 (fighter/fighter_core/safety.AUTH_AT)


def fighter_auth_problem(cfg: Any) -> Optional[str]:
    """The fighter's own §0.1 gate (fighter_core/safety.authorized), mirrored read-only so the pilot never launches a
    fighter that would refuse with exit 3: autonomous_battles.authorized is true, by == "user", a non-empty quote of
    the user's words, and `at` starting with 2026-11-10 23:20.  The main session writes the file; nobody else."""
    ab = cfg.get("autonomous_battles") if isinstance(cfg, dict) else None
    if not (isinstance(ab, dict) and ab.get("authorized") is True):
        return "fighter/config.json 没有 autonomous_battles.authorized=true（用户授权门）"
    if ab.get("by") != "user":
        return "fighter/config.json autonomous_battles.by 不是 \"user\""
    if not str(ab.get("quote") or "").strip():
        return "fighter/config.json autonomous_battles.quote 为空（要用户原话）"
    if not str(ab.get("at") or "").startswith(FIGHTER_AUTH_AT):
        return f"fighter/config.json autonomous_battles.at 不是 {FIGHTER_AUTH_AT}"
    return None


def fighter_problem(settings: BattleSettings, config_path: Optional[str] = None) -> Optional[str]:
    """Why the fighter cannot be used now (None = it can): the recursion guard (the fighter's own `auto` bridge
    calls the pilot), a missing fighter.py, or fighter/config.json without the user's authorization (read-only; the
    fighter's DESIGN §0.1 gate, same fields as fighter_core/safety.authorized).  Then the pilot stops at the
    formation (exit 10)."""
    if os.environ.get(FIGHTER_BRIDGE_ENV) == "1":
        return f"{FIGHTER_BRIDGE_ENV}=1：pilot 是被 fighter 的 auto 桥调用的，不再反过来启动 fighter"
    if not os.path.exists(FIGHTER_PY):
        return f"{FIGHTER_PY} 不存在（fighter 还没建好）"
    try:
        with open(config_path or FIGHTER_CONFIG, encoding="utf-8") as f:
            cfg = json.load(f) or {}
    except (OSError, ValueError) as e:
        return f"读不到 fighter/config.json ({type(e).__name__})"
    return fighter_auth_problem(cfg)


def parse_fighter_result(text: str) -> dict:
    """The last `RESULT {json}` line of the fighter's stdout ({} when there is none / it is not JSON)."""
    for line in reversed((text or "").splitlines()):
        line = line.strip()
        if line.startswith("RESULT "):
            try:
                v = json.loads(line[len("RESULT "):])
                return v if isinstance(v, dict) else {}
            except ValueError:
                return {}
    return {}


def run_fighter(env: Any, settings: BattleSettings, bc: dict) -> tuple[Optional[int], dict, str]:
    """(exit code or None on timeout/launch failure, RESULT json, message).  The fighter is a separate process
    that owns formation → battle → the result page appearing; the pilot sends nothing meanwhile (H-04)."""
    cmd = fighter_command(settings, bc)
    why = check_fighter_argv(cmd)
    if why:
        return None, {}, f"fighter 参数被拒: {why}"
    envv = dict(os.environ)
    envv["PYTHONIOENCODING"] = "utf-8"
    envv["PYTHONDONTWRITEBYTECODE"] = "1"                 # fighter/ belongs to another session: no __pycache__
    _emit(env, "[fighter] " + " ".join(cmd[cmd.index("fight") - 1:]))
    try:
        cp = subprocess.run(cmd, cwd=FIGHTER_DIR if os.path.isdir(FIGHTER_DIR) else None, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=envv,
                            timeout=float(settings.fighter_timeout_s), creationflags=_creationflags())
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        return None, parse_fighter_result(out), f"fighter 超时 ({int(settings.fighter_timeout_s)} 秒)"
    except Exception as e:
        return None, {}, f"fighter 启动失败: {type(e).__name__}: {e}"
    text = cp.stdout.decode("utf-8", "replace") if isinstance(cp.stdout, bytes) else (cp.stdout or "")
    return cp.returncode, parse_fighter_result(text), ""


SKIP_OUTCOMES = ("skip_recommended", "skip")
SKIP_FLAG = "fighter_skip_stages"


def is_skip_recommended(result: dict) -> bool:
    """The fighter's RESULT says it refused to fight because the stage's skip_if holds (stage_mechanics.json; W1
    ①/②(c)(v)): outcome 'skip_recommended' (or 'skip'), or a reason starting with / naming skip_recommended."""
    if not isinstance(result, dict):
        return False
    if str(result.get("outcome") or "").strip().lower() in SKIP_OUTCOMES:
        return True
    return bool(re.search(r"(?<![A-Za-z0-9_])skip_recommended(?![A-Za-z0-9_])", str(result.get("reason") or "")))


def note_skip(st: RunState, stage: Optional[str], result: dict, variant: Optional[str] = None) -> str:
    """Remember the stage the fighter wants skipped (flags.fighter_skip_stages, kept across runs) for routing: a
    battle node cannot be left once entered, but next time the stage is optional the route can avoid it."""
    key = str(stage or result.get("stage") or "?")
    reg = dict(st.flags.get(SKIP_FLAG) or {})
    prev = dict(reg.get(key) or {})
    reg[key] = {"reason": str(result.get("reason") or result.get("outcome") or "skip_recommended")[:200],
                "variant": variant or result.get("variant"), "floor": st.floor, "run_id": st.run_id,
                "count": int(prev.get("count", 0) or 0) + 1}
    st.flags[SKIP_FLAG] = reg
    return key


def _skip_recommended(env: Any, out: StepOutcome, settings: BattleSettings, bc: dict, rc: Optional[int],
                      result: dict, page: Optional[Page], *, sleep=time.sleep, clock=time.time) -> WaitResult:
    st = env.state
    stage = note_skip(st, bc.get("stage"), result, bc.get("variant"))
    _save(env)
    reason = str(result.get("reason") or result.get("outcome") or "")
    try:
        from bfpilot import engine as E
        _, now = E.observe_and_classify(env)            # read-only: where did the fighter leave the game?
    except Exception:
        now = page
    where = now.kind.value if now is not None else "?"
    _emit(env, f"[fighter] 建议跳过 {stage}（退出码 {rc}）: {reason}；已记进 flags.{SKIP_FLAG}；现在是 {where}")
    if str(getattr(settings, "fighter_skip_fallback", "stop") or "").strip().lower() == "user"             and now is not None and (now.kind in (PageKind.FORMATION, PageKind.SQUAD_PICK) or is_battle_page(now)):
        from dataclasses import replace as _replace
        _emit(env, "[fighter] fighter_skip_fallback=user：这一场改由用户打（启动录像，只读等待）")
        return through_battle(env, out, _replace(settings, mode="user"), sleep=sleep, clock=clock)
    msg = (f"fighter 建议跳过「{stage}」（{reason or 'skip_recommended'}），没有开打。已记下（以后这关可选时路线绕开）。"
           f"现在是 {where}：请你自己打（`--battle-mode user run` 会启动录像并只读等待），或在编队页按返回退出"
           f"（不耗行动力）。pilot 不在编队页发任何输入 (H-04)")
    return WaitResult("fighter_skip", msg, now, fighter=result or None)


def fight_battle(env: Any, out: StepOutcome, settings: BattleSettings, *, sleep=time.sleep, clock=time.time
                 ) -> WaitResult:
    """#11 fighter mode: hand-off note → fighter subprocess → read-only wait for the result page → bookkeeping.
    No battlerec.  Exit 0/1 → wait_battle (read-only) until strong_end; any other exit or a timeout → 'fighter_stop'
    (never retried).  Fighter unavailable → 'fighter_unavailable' (drive returns the stop-at-formation hand-off)."""
    st = env.state
    page = getattr(env, "last_page", None)
    _emit(env, "[handover→fighter] " + (out.message or ""))
    if not can_wait(env, settings):
        return WaitResult("not_waited", "只在 --live 下交给 fighter（offline/fixture/dry-run 不启动它）", page)
    why = fighter_problem(settings)
    if why:
        _emit(env, f"[fighter] 不可用: {why} → 停在编队页交给用户")
        return WaitResult("fighter_unavailable", f"fighter 不可用（{why}），停在编队页", page)
    bc = battle_context(st, page)
    rc, result, msg = run_fighter(env, settings, bc)
    reason = str(result.get("reason") or result.get("outcome") or "")
    if is_skip_recommended(result):                       # W1 ③(4): never 'fighter_stop' / a retry for this
        return _skip_recommended(env, out, settings, bc, rc, result, page, sleep=sleep, clock=clock)
    if rc not in (0, 1):
        what = FIGHTER_STOP_EXITS.get(rc, "") if rc is not None else ""
        text = msg or f"fighter 退出码 {rc}{('（' + what + '）') if what else ''}"
        _save(env)
        return WaitResult("fighter_stop", f"{text}: {reason or '没有 RESULT'}；pilot 不重试，停下来", page,
                          fighter=result or None)
    _emit(env, f"[fighter] 退出码 {rc} ({'胜' if rc == 0 else '负'}) {reason}")
    res = wait_battle(env, settings, None, initial=None, sleep=sleep, clock=clock, battle_seen=True)
    res.failed = res.failed or rc == 1
    res.fighter = result or {"outcome": "win" if rc == 0 else "loss"}
    after_battle(st, res)
    _save(env)
    _emit(env, f"[battle wait] {res.kind}: {res.message} ({res.polls} 次查看, {int(res.seconds)} 秒)")
    return res


def skill_check(env: Any, out: StepOutcome) -> None:
    """user 2026-11-12 09:19 「下次每次战斗前都要确认技能带的是正确的」: on the formation page (live only) set every
    member's skill by bfpilot.skillset; unreadable panels are reported in the hand-off message (→ 识图 session)."""
    try:
        env.ctx_skill_lines = None                    # context.json: only this battle's skill read counts
    except Exception:                                 # noqa: BLE001
        pass
    page = getattr(env, "last_page", None)
    if getattr(env, "mode", "") != "live" or page is None or page.kind != PageKind.FORMATION             or not hasattr(getattr(env, "client", None), "post"):
        return
    try:
        from bfpilot import skillset as SK
        bc = battle_context(env.state, page)
        lines, bad = SK.check_formation(lambda sc: env.client.post(sc, timeout=60),
                                        getattr(env.state, "target_ending", None), bc.get("stage"),
                                        relics=list(getattr(env.state, "relics", None) or []),
                                        squad=list(getattr(env.state, "squad", None) or []))
    except Exception as e:                            # noqa: BLE001 - a failed check never blocks the hand-off
        lines, bad = [f"技能检查出错: {type(e).__name__}: {e}"], ["error"]
    for ln in lines:
        _emit(env, "[skills] " + ln)
    try:
        env.ctx_skill_lines = list(lines)
    except Exception:                                 # noqa: BLE001
        pass
    if bad:
        out.message = ((out.message or "") + chr(10) + "技能没确认(请看一眼编队): " + "；".join(bad)).strip()
    try:                                              # the page changed under the checker: re-read it
        from bfpilot import engine as E
        _o, env.last_page = E.observe_and_classify(env)
    except Exception:                                 # noqa: BLE001
        pass


def _notify_player_battle() -> None:
    """Release an optional waiting client without changing battle ownership."""
    notify = getattr(sys.modules.get("guide.decisions"), "finish_wait", None)
    if notify is not None:
        notify("player_battle")


def through_battle(env: Any, out: StepOutcome, settings: BattleSettings, *, sleep=time.sleep, clock=time.time
                   ) -> WaitResult:
    """Hand-off note → recorder → read-only wait → recorder grace/stop → bookkeeping (battle_mode 'user'), or the
    fighter hand-off (battle_mode 'fighter', #11)."""
    from bfpilot import autoreplay as AR             # user 2026-11-11 ~20:00: replay the user's approved plans
    ar = None
    # A saved personal plan still needs explicit permission for this floor.
    if settings.manual_battles_only and settings.angelina_f1_auto and getattr(env.state, "floor", None) == 1:
        ar = AR.maybe_replay(env, out, settings, sleep=sleep, clock=clock)
        if ar is not None and ar.kind == "autoreplay_handover":
            # A partially automated fight must not enter the human recorder or training set.
            _emit(env, "[handover] " + ar.message)
            _notify_player_battle()
            res = wait_battle(env, settings, None, sleep=sleep, clock=clock)
            after_battle(env.state, res)
            _save(env)
            _emit(env, f"[battle wait] {res.kind}: {res.message}")
            return res
    elif not settings.manual_battles_only:
        skill_check(env, out)
        ar = AR.maybe_replay(env, out, settings, sleep=sleep, clock=clock)
    if ar is not None and ar.kind != AR.FEATURE_HANDOVER:
        return ar
    # user 2026-11-13 （手动操作偏好）: a stage-feature hand-over (the battle
    # is running, paused at the start) goes on as a user battle: recorder + read-only wait, then the run continues
    feature = ar is not None
    from dataclasses import replace as _replace
    if feature:
        out.message = f"{out.message or ''}\n{ar.message}".strip()
    elif not settings.manual_battles_only and S.normalize_battle_mode(settings.mode) == "fighter":
        return fight_battle(env, out, settings, sleep=sleep, clock=clock)
    if not settings.manual_battles_only and not feature and can_wait(env, settings):
        _drop_emergency(env, out, sleep)              # user 2026-11-14 「不需要机械师的时候不要让临时机械师入队」
        env._pre_handover_step = getattr(env.state, "step", None)
    st = env.state
    page = getattr(env, "last_page", None)
    _emit(env, "[handover] " + (out.message or ""))
    sess, msg = (on_handover(env, out, _replace(settings, mode="user"), sleep=sleep, clock=clock) if feature
                 else on_handover(env, out, settings, sleep=sleep, clock=clock))
    if msg:
        _emit(env, msg)
    if sess is not None:
        _ctx_hook(env, "start", sess, page, feature=feature)    # pending_context_*.json (11-13 18:10)
    if not can_wait(env, settings):
        if sess is not None:
            stop_recorder(env, sess, settings, grace=False, sleep=sleep, clock=clock)
            _ctx_hook(env, "finish", sess, None)
        return WaitResult("not_waited", "只在 --live 下等待战斗（offline/fixture/dry-run 画面不会变）", page)
    try:
        _notify_player_battle()
        res = wait_battle(env, settings, sess, initial=page, sleep=sleep, clock=clock, battle_seen=feature)
    except BaseException:                            # Ctrl+C / crash: never leave a recorder behind
        stop_recorder(env, sess, settings, grace=False, sleep=sleep, clock=clock)
        _ctx_hook(env, "finish", sess, None)
        _save(env)
        raise
    if res.session is not None or sess is None:
        sess = res.session
    smsg = stop_recorder(env, sess, settings, grace=(res.kind == "ended"), sleep=sleep, clock=clock)
    if smsg:
        _emit(env, smsg)
        res.message += f"；{smsg}"
    _ctx_hook(env, "finish", sess, res)               # context.json into the recording dir (+ the outcome)
    after_battle(st, res)
    if feature and res.kind == "ended" and not res.failed:
        pend = pending_feature_plan(st, sess)
        if pend:
            _emit(env, pend)
            res.message += f"；{pend}"
    _save(env)
    _emit(env, f"[battle wait] {res.kind}: {res.message} ({res.polls} 次查看, {int(res.seconds)} 秒)")
    return res


_WAIT_OUTCOME = {"left": "stop", "timeout": "stop", "error": "error", "fighter_stop": "stop"}


def _wait_for_player_until_end(env: Any, settings: BattleSettings) -> bool:
    """Keep the default deadline unless this live exploration belongs to the active Agent."""
    if (env.mode != "live" or getattr(env, "dry_run", False) or getattr(env, "validate", False)
            or not settings.manual_battles_only or settings.mode != "user"
            or (settings.recorder and (settings.recorder_cmd or
                    getattr(getattr(env, "client", None), "continuous_recording", False) is not True))
            or settings.timeout_s != BattleSettings.timeout_s or env.state.ended
            or os.environ.get("RHODES_LLM_MODE") != "agent" or not os.environ.get("RHODES_LLM_STOP")):
        return False
    from guide import session_state
    session = env.state.flags.get(session_state.KEY) or {}
    if not (session.get("mode") == "agent" and session.get("run_id") == env.state.run_id
            and session.get("id")):
        return False
    if session.get("host"):
        return session["host"] == session_state.host_stamp(session["id"])
    # Desktop sessions may use the local agent without a host stamp. Keep
    # waiting only with the native recorder and a pause-aware desktop client.
    client = getattr(env, "client", None)
    return bool(settings.recorder and getattr(client, "continuous_recording", False) is True
                and callable(getattr(client, "cancelled", None)) and callable(getattr(client, "check", None)))


def drive(env: Any, *, until: str = "run-end", forever: bool = False, settings: Optional[BattleSettings] = None,
          max_runs: Optional[int] = None, sleep: Callable[[float], None] = time.sleep,
          clock: Callable[[], float] = time.time) -> StepOutcome:
    """The step loop that keeps going through battles (the user plays them; the pilot waits read-only).

    until: 'battle' (= no extra condition: keep going through battles) / 'run-end' (until the run is over:
    rogue_main after the summary; never starts another run) / 'floor' / N actions.
    forever: after a finished run, start the next one (needs --new-run; the rogue_main policy starts it).
    The per-invocation action cap (max_actions_per_run) is a per-segment cap here: it resets after every battle."""
    from bfpilot import engine as E
    settings = settings or BattleSettings()
    st = env.state
    start_floor = st.floor
    n_until = int(until) if str(until).isdigit() else None
    acted = battles = runs = 0
    seg_steps = 0
    max_seg = env.config.max_actions_per_run * 3
    prev_sig = None
    out = StepOutcome(step=st.step, kind="done", message="nothing to do")
    while True:
        if seg_steps >= max_seg:
            return StepOutcome(step=out.step, kind="limit", page_kind=out.page_kind,
                               message=f"{max_seg} steps without a battle")
        out = E.step(env)
        seg_steps += 1
        st = env.state
        if out.kind == "handover":
            handoff = settings
            if until == "run-end" and not forever and _wait_for_player_until_end(env, settings):
                # Scope this to one battle. DesktopClient still checks pause on every observation.
                handoff = replace(settings, timeout_s=None)
                _emit(env, "[battle wait] 等你打完后自动继续本局。战斗中只读画面，可随时暂停助手。")
            res = through_battle(env, out, handoff, sleep=sleep, clock=clock)
            if res.kind == "not_waited":
                return out
            if res.kind in ("fighter_unavailable", "fighter_skip",    # #11 / W1 ③(4): stop at the formation (exit 10)
                            "autoreplay_handover"):                   # auto-replay paused the battle: user's now
                return StepOutcome(step=out.step, kind="handover", page_kind=out.page_kind,
                                   message=f"{out.message or ''}\n{res.message}".strip(), decision=out.decision)
            if res.kind != "ended":
                kind = _WAIT_OUTCOME.get(res.kind, "stop")
                return StepOutcome(step=out.step, kind=kind, page_kind=res.page.kind.value if res.page else "",
                                   message=res.message, decision=out.decision)
            battles += 1
            env.invocation_actions = 0
            seg_steps = 0
            prev_sig = None
            if res.page is not None and after_battle_page(res.page):
                # the ending cut-scene / run-end cards: out-of-run pages the engine does not know (it would wait
                # once, then STOP).  `run --forever` hands them to postrun; `run --until run-end` ends here.
                return StepOutcome(step=out.step, kind="done", page_kind=res.page.kind.value,
                                   message=f"{res.message}。局外页面 (结局动画/结算) 交给 `pilot.py postrun` "
                                           f"(run --forever 会自动接着走)", decision=out.decision)
            continue
        if out.kind == "done":
            if forever and st.ended and getattr(env, "new_run", False) and (max_runs is None or runs + 1 < max_runs):
                runs += 1
                _emit(env, f"[forever] 第 {runs} 局结束，开始下一局")
                env.state = S.new_run(st, target_ending=st.target_ending, mode=env.mode)
                _save(env)
                seg_steps = 0
                env.invocation_actions = 0
                continue
            return out
        if out.kind in E._TERMINAL:
            return out
        if until == "run-end" and st.ended and not forever:
            env.new_run = False                       # this run is over: never start another one in run-end mode
        if out.kind in ("acted", "dry"):
            acted += 1
        if until == "floor" and st.floor is not None and start_floor is not None and st.floor > start_floor \
                and out.page_kind == PageKind.MAP.value:
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message=f"reached floor {st.floor}", decision=out.decision)
        if n_until is not None and acted >= n_until:
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message=f"{acted} actions done", decision=out.decision)
        if env.invocation_actions >= env.config.max_actions_per_run:
            return StepOutcome(step=out.step, kind="limit", page_kind=out.page_kind,
                               message=f"max_actions_per_run={env.config.max_actions_per_run} reached "
                                       f"(since the last battle)")
        sig = env.last_page.signature if env.last_page is not None else None
        if env.dry_run and sig is not None and sig == prev_sig:
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message="dry-run: the page does not change without input", decision=out.decision)
        prev_sig = sig


def wait_command(env: Any, settings: BattleSettings, *, sleep=time.sleep, clock=time.time) -> tuple[str, str]:
    """`pilot.py --live wait-battle`: read-only wait on whatever battle-side page is showing.
    Returns (outcome, message) with outcome in done | stop | error."""
    from bfpilot import engine as E
    try:
        _, page = E.observe_and_classify(env)
    except Exception as e:
        return "error", f"observe failed: {type(e).__name__}: {e}"
    c = classify_wait(page, False)
    sess = session_from_state(env.state)
    if c in ("end", "left"):
        smsg = ""
        if sess is not None:
            smsg = stop_recorder(env, sess, settings, grace=False, sleep=sleep, clock=clock)
            _ctx_hook(env, "finish", sess, None)
            _save(env)
        return "done", f"不在战斗里（现在是 {page.kind.value}）" + (f"；{smsg}" if smsg else "")
    res = wait_battle(env, settings, sess, initial=page, sleep=sleep, clock=clock)
    smsg = stop_recorder(env, sess, settings, grace=(res.kind == "ended"), sleep=sleep, clock=clock)
    if res.session is not None:
        sess = res.session
    _ctx_hook(env, "finish", sess, res)
    after_battle(env.state, res)
    _save(env)
    msg = res.message + (f"；{smsg}" if smsg else "")
    return {"ended": "done", "error": "error"}.get(res.kind, "stop"), msg

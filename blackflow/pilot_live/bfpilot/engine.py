"""bfpilot.engine - the step loop: observe -> classify -> remember -> check -> decide -> vet -> execute -> record.

Owner: F.  DESIGN §2, §3, §6 (pending TTL), §8.1 (ROUTES), §8.9 (built-ins), §10 (safety at every execute).

Safety properties enforced here (in addition to safety.vet):
- every ACT / WAIT decision is vetted immediately before compile/execute; a blocked decision is never sent;
- BATTLE, FORMATION and battle-side SQUAD_PICK pages always end in HANDOVER with zero input (v0.2: no pick
  mode; the note comes from battleflow.py);
- unknown pages: one WAIT (`ready 3`), then STOP;
- policy crashes / NotImplementedError become STOP, never a tap;
- a FAIL inside the guard prefix (nothing tapped yet) re-observes and re-decides once; a FAIL after the first
  tap is verify_fail (STOP) and the script is never resent;
- dry-run never sends input (only read-only `see`, or `dry; …` with --validate).
"""
from __future__ import annotations

import json
import os
import re
import time
import traceback
import urllib.request
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Optional

from bfpilot import safety
from bfpilot import state as S
from bfpilot import logs as L
from bfpilot import policyload as _policyload
from bfpilot import types as T
from bfpilot.types import (ActKind, Action, ArkFail, ArkResult, Ctx, Decision, DecisionKind, Observation, Page,
                           PageKind, Pending, PilotConfig, PopupKind, RunState, Safety, SeeDump, StepOutcome,
                           TrivialKind)

# ----------------------------------------------------------------------------------------------------------
# environment
# ----------------------------------------------------------------------------------------------------------
@dataclass
class Env:
    client: Any                                  # arkclient.ArkClient / FixtureArk / ScriptedArk (observe(), run())
    state: RunState
    config: PilotConfig
    pd: Any = None                               # policy_common.PolicyData (or a fallback dict wrapper)
    kb: Any = None                               # policy_common.Kb (read-only) or None
    log: Any = None                              # logs.RunLog or None
    mode: str = "fixture"                        # live | offline | fixture
    state_path: Optional[str] = None
    dry_run: bool = False
    validate: bool = False
    formation_picks: bool = False
    new_run: bool = False
    user_choice: bool = False                    # only `pilot.py do`
    frame: Optional[str] = None                  # offline frame
    verbose: bool = False
    save: bool = True
    invocation_actions: int = 0
    last_obs: Optional[Observation] = None
    last_page: Optional[Page] = None
    printer: Optional[Callable[[str], None]] = None
    classifier: Optional[Callable[[Observation], Page]] = None   # test hook; default parse.classify


class EngineError(Exception):
    pass


# ----------------------------------------------------------------------------------------------------------
# optional modules (other implementers); missing ones degrade to STOP, never to a tap
# ----------------------------------------------------------------------------------------------------------
def _try_import(name: str) -> Any:
    try:
        return __import__(f"bfpilot.{name}", fromlist=[name])
    except Exception:
        return None


_ROUTE_SPEC: dict[PageKind, tuple[str, str]] = {
    PageKind.MAP: ("policy_nodes", "decide_map"), PageKind.EVENT: ("policy_events", "decide_event"),
    PageKind.SHOP: ("policy_shop", "decide_shop"), PageKind.SHOP_CONFIRM: ("policy_shop", "decide_shop_confirm"),
    PageKind.INVESTMENT: ("policy_shop", "decide_investment"),
    PageKind.INVESTMENT_CONFIRM: ("policy_shop", "decide_investment_confirm"),
    PageKind.SEED_PLANT: ("policy_shop", "decide_seed_plant"),
    PageKind.LOOT: ("policy_loot", "decide_loot"), PageKind.LOOT_PICK: ("policy_loot", "decide_loot_pick"),
    PageKind.PARTS_BOX: ("policy_loot", "decide_parts_box"), PageKind.PART_DETAIL: ("policy_loot", "decide_part_detail"),
    PageKind.RECRUIT: ("recruit_eligibility", "decide_recruit"), PageKind.TICKETS: ("policy_ops", "decide_tickets"),
    PageKind.RECRUIT_DONE: ("policy_ops", "decide_recruit_done"), PageKind.TICKET_KEEP: ("policy_ops", "decide_ticket_keep"),
    PageKind.SPECIAL_RECRUIT: ("policy_ops", "decide_special_recruit"),
    PageKind.FORWARD_STEP: ("policy_ops", "decide_forward_step"), PageKind.HIRE: ("policy_ops", "decide_hire"),
    PageKind.CARDS: ("policy_ops", "decide_cards"), PageKind.FORMATION: ("policy_ops", "decide_formation"),
    PageKind.SQUAD_PICK: ("recruit_eligibility", "decide_squad_pick"),
}
_EXTRA_SPEC = {"box_full": ("policy_loot", "decide_box_full_popup"),
               "difficulty": ("policy_opening", "decide_difficulty")}      # v0.2 opening (was policy_ops: STOP)

ROUTES: dict[PageKind, Optional[Callable]] = {}
_OVERRIDES: dict[str, Callable] = {}             # tests may inject 'policy_x.decide_y' -> fn


def _resolve(mod: str, fn: str) -> Optional[Callable]:
    key = f"{mod}.{fn}"
    if key in _OVERRIDES:
        return _OVERRIDES[key]
    m = _try_import(mod)
    return getattr(m, fn, None) if m is not None else None


def load_routes() -> dict[PageKind, Optional[Callable]]:
    ROUTES.clear()
    for k, (m, f) in _ROUTE_SPEC.items():
        ROUTES[k] = _resolve(m, f)
    return ROUTES


def set_override(name: str, fn: Optional[Callable]) -> None:
    """Test hook: replace a policy function by dotted name ('policy_ops.decide_formation')."""
    if fn is None:
        _OVERRIDES.pop(name, None)
    else:
        _OVERRIDES[name] = fn


# ----------------------------------------------------------------------------------------------------------
# policy data fallback (when policy_common is not there yet)
# ----------------------------------------------------------------------------------------------------------
class FallbackPD:
    def __init__(self, path: str = T.POLICY_DATA_PATH) -> None:
        self.raw = _policyload.load_policy_raw(path)

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.raw
        for k in dotted.split("."):
            if not isinstance(cur, dict) or k not in cur:
                return default
            cur = cur[k]
        return cur

    def cite_of(self, dotted: str) -> str:
        parts = dotted.split(".")
        while parts:
            v = self.get(".".join(parts))
            if isinstance(v, dict) and "cite" in v:
                return str(v["cite"])
            parts.pop()
        return ""


def load_pd() -> Any:
    pc = _try_import("policy_common")
    if pc is not None and hasattr(pc, "PolicyData"):
        try:
            return pc.PolicyData()
        except Exception:
            pass
    return FallbackPD()


def load_kb() -> Any:
    """ctx.kb.  BUG-MZ-02 (2026-11-13): policy_common deliberately has no Kb (hasattr switches), so this was always
    None and every kb fallback was dead.  Now bfpilot.kb.Kb — read-only and narrow: only item() (rc_scrap part rows);
    the event / relic / operator / stage lookups stay undefined, so those decisions do not change."""
    if not os.path.exists(T.DB_PATH):
        return None
    pc = _try_import("policy_common")
    if pc is not None and hasattr(pc, "Kb"):
        try:
            return pc.Kb()
        except Exception:
            return None
    kbm = _try_import("kb")
    if kbm is not None and hasattr(kbm, "Kb"):
        try:
            kb = kbm.Kb()
        except Exception:
            return None
        return kb if len(kb) > 0 else None
    return None


def make_ctx(env: Env, page: Optional[Page], step: int) -> Ctx:
    vars_: dict = {}
    pc = _try_import("policy_common")
    if pc is not None and hasattr(pc, "derive_vars"):
        try:
            vars_ = pc.derive_vars(env.state, page, env.pd)
        except Exception as e:
            vars_ = {"_derive_error": f"{type(e).__name__}: {e}"}
    vars_ = dict(vars_ or {})
    vars_["_formation_picks"] = env.formation_picks
    vars_["_new_run"] = env.new_run
    vars_["_mode"] = env.mode
    return Ctx(state=env.state, config=env.config, pd=env.pd, kb=env.kb, step=step, dry_run=env.dry_run,
               vars=vars_)


# ----------------------------------------------------------------------------------------------------------
# minimal fallbacks for observing / parsing exec output (used only when arkclient/parse lack them)
# ----------------------------------------------------------------------------------------------------------
_FAIL_RE = re.compile(r"^FAIL (\d+)/(\d+) `(.*?)`: (.*)$", re.M)


def parse_see_text(text: str) -> SeeDump:
    """Small `see` text parser (DESIGN §3.2) used by the fallback clients."""
    sd = SeeDump(scene="unknown", raw=text or "")
    for line in (text or "").splitlines():
        if line.startswith("# OFFLINE"):
            sd.offline = True
        elif line.startswith("# scene="):
            m = re.match(r"# scene=(\S+)(?: widgets: (.*?))? texts=\d+", line)
            if m:
                sd.scene = m.group(1)
                for w in (m.group(2) or "").split():
                    mm = re.match(r"(\w+)@(\d+),(\d+)$", w)
                    if mm:
                        sd.widgets[mm.group(1)] = (int(mm.group(2)), int(mm.group(3)))
            else:
                sd.scene = line[len("# scene="):].split()[0]
        elif line.startswith("# info: "):
            sd.info.append(line[len("# info: "):])
        elif line.startswith("# total"):
            m = re.search(r"(\d+)ms", line)
            sd.ms = int(m.group(1)) if m else None
        elif line.startswith("#") or line.startswith("## "):
            continue
        else:
            for item in re.split(r"  +", line.strip()):
                mm = re.match(r"(.+)@(\d+),(\d+)$", item)
                if mm:
                    t = mm.group(1)
                    low = t.endswith("?")
                    sd.texts.append(T.OcrText(t=t[:-1] if low else t, x=int(mm.group(2)), y=int(mm.group(3)),
                                              low_conf=low))
    return sd


def parse_exec_text(script: str, port: int, text: str) -> ArkResult:
    r = ArkResult(script=script, port=port, text=text or "")
    m = _FAIL_RE.search(text or "")
    if m:
        r.ok = False
        r.fail = ArkFail(step=int(m.group(1)), total=int(m.group(2)), command=m.group(3), reason=m.group(4))
    r.log = [l for l in (text or "").splitlines() if l.startswith("ok ")]
    mm = re.search(r"# total (\d+)ms", text or "")
    r.ms = int(mm.group(1)) if mm else None
    return r


def read_fixture_sections(path: str) -> tuple[Optional[str], str, str]:
    """(frame, rogue_text, see_text) of a fixtures/*.txt file."""
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    frame = lines[0].strip() if lines else None
    rogue, see, cur = [], [], None
    for l in lines[1:]:
        if l.startswith("## ark:"):
            cur = see if l.rstrip().endswith("see") else rogue
            continue
        if cur is not None:
            cur.append(l)
    return frame, "\n".join(rogue), "\n".join(see)


class FallbackFixtureClient:
    """Serves fixture `see` sections; run() records scripts and answers ok.  No network, ever."""
    mode = "fixture"
    port = None

    def __init__(self, paths: list[str], advance: bool = False) -> None:
        self.paths = list(paths)
        self.i = 0
        self.advance = advance
        self.sent: list[str] = []

    @classmethod
    def from_file(cls, path: str) -> "FallbackFixtureClient":
        return cls([path])

    def observe(self) -> Observation:
        p = self.paths[min(self.i, len(self.paths) - 1)]
        frame, _, see = read_fixture_sections(p)
        return Observation(see=parse_see_text(see), source="fixture", frame=frame, t=time.time())

    def run(self, script: str, timeout: Optional[float] = None) -> ArkResult:
        self.sent.append(script)
        if self.advance and self.i < len(self.paths) - 1:
            self.i += 1
        return ArkResult(script=script, port=0, text="ok (fixture)", ok=True, offline=True)


class FallbackHttpClient:
    """Minimal ark HTTP client (DESIGN §3.1) used only if arkclient is unavailable.  Port rules via safety."""

    def __init__(self, mode: str, port: int, frame: Optional[str] = None, live_flag: bool = False) -> None:
        safety.check_client(mode, port, live_flag)
        self.mode, self.port, self.frame = mode, port, frame
        self._op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.sent: list[str] = []

    def _post(self, script: str, timeout: float) -> str:
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}/run", data=script.encode("utf-8"), method="POST")
        try:
            with self._op.open(req, timeout=timeout) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:
            raise EngineError(f"ark transport error on port {self.port}: {type(e).__name__}: {e}")

    def observe(self) -> Observation:
        script = f"load {self.frame}; see" if (self.mode == "offline" and self.frame) else "see"
        text = self._post(script, 120)
        return Observation(see=parse_see_text(text), source=self.mode, frame=self.frame, t=time.time())

    def run(self, script: str, timeout: Optional[float] = None) -> ArkResult:
        self.sent.append(script)
        text = self._post(script, timeout or 120)
        return parse_exec_text(script, self.port, text)


def _client_prepends_load(client: Any) -> bool:
    return bool(getattr(client, "prepends_load", False) or getattr(client, "auto_load", False))


# ----------------------------------------------------------------------------------------------------------
# settle suffixes (DESIGN §5.1)
# ----------------------------------------------------------------------------------------------------------
SETTLE: dict[ActKind, str] = {
    ActKind.SELECT_NODE: "ready 3", ActKind.GO: "ready 8", ActKind.OPEN_MOVE_PANEL: "ready 3",
    ActKind.SET_MOVE_MODE: "ready 3", ActKind.CLOSE_PANEL: "ready 3", ActKind.ZOOM_OUT: "ready 3",
    ActKind.LOCATE: "ready 3", ActKind.SCROLL: "ready 2", ActKind.EVENT_OPTION: "wait 确定这么做 3",
    ActKind.EVENT_CONFIRM: "ready 8", ActKind.BUY: "wait 确认购买 3", ActKind.SELL: "wait 确认出售 3",
    ActKind.CONFIRM_TRADE: "ready 8", ActKind.CANCEL: "ready 3", ActKind.SHOP_TAB: "ready 5",
    ActKind.REFRESH: "ready 5", ActKind.LEAVE: "ready 8", ActKind.PLANT: "ready 3", ActKind.PICK_CARD: "ready 3",
    ActKind.RECRUIT_CONFIRM: "ready 2", ActKind.KEEP_TICKET: "ready 5", ActKind.USE_TICKET: "ready 5",
    ActKind.HIRE_CONFIRM: "ready 2", ActKind.AVATAR: "ready 3", ActKind.CHOOSE_CARD: "ready 3",
    ActKind.CARD_CONFIRM: "ready 8", ActKind.SKILL: "ready 3", ActKind.MEMBER: "ready 3",
    ActKind.SQUAD_CONFIRM: "ready 5", ActKind.TAKE: "ready 5", ActKind.PICK_ONE: "ready 5",
    ActKind.OPEN_BOX: "wait 收起 4", ActKind.DISCARD_SELECT: "wait 丢弃 3", ActKind.DISCARD: "ready 5",
    ActKind.CONFIRM: "ready 5", ActKind.CLOSE: "ready 5", ActKind.ENTER_RUN: "ready 15",
}
_SETTLED_CMDS = ("ready", "wait", "gone", "scout", "mapscan", "parts", "utopia")   # parts: ark #34 closes the box itself (#77)


def _strip_quiet(script: str) -> str:
    st = safety.statements(script)
    while st and st[0] == "quiet":
        st = st[1:]
    return "; ".join(st)


def compose(env: Env, script: str) -> str:
    """What is actually POSTed: the client's compose() when it has one (arkclient adds `load F;` offline and
    `dry;` for --validate itself), else the same rules here for the minimal fallback clients."""
    validate = env.dry_run and env.validate
    c = env.client
    if hasattr(c, "compose"):
        return c.compose(script, validate=validate)
    if env.mode == "offline" and env.frame:
        return f"load {env.frame}; " + _strip_quiet(script)
    if validate:
        return "dry; " + _strip_quiet(script)
    return script


EVENT_CONFIRM_GUARD_WAIT = 2.0      # seconds the ✓ guard of an event confirm may wait for 「确定这么做」 (0 = old expect)


def compile_script(env: Env, action: Action) -> tuple[str, int]:
    """(script handed to the client, number of prefix statements in the POSTed script).  While the FAIL index
    is <= the prefix count nothing has been tapped yet (only load/quiet/dry/expect ran)."""
    body = safety.statements(action.script)
    if not body:
        raise EngineError(f"action '{action.label}' has an empty script")
    if body[0].split()[0] in ("quiet", "dry", "load"):
        raise EngineError("action scripts must not carry quiet/dry/load prefixes (the engine adds them)")
    last = body[-1].split()[0]
    if action.kind not in (ActKind.WAIT, ActKind.CONTINUE, ActKind.SCOUT, ActKind.MAPSCAN) \
            and last not in _SETTLED_CMDS and action.kind in SETTLE:
        body.append(SETTLE[action.kind])
    if env.mode == "offline":
        # a frozen offline frame never shows the next page: `wait <next-page text> N` would always time out.
        # The taps are what offline validation proves; settle with `ready N` instead.
        m = re.fullmatch(r"wait\s+(.+?)\s+(\d+(?:\.\d+)?)", body[-1])
        if m:
            body[-1] = f"ready {m.group(2)}"
    prefix: list[str] = []
    if env.mode == "live" and action.kind != ActKind.MAPSCAN:
        prefix.append("quiet")
    for g in action.guards:
        g = (g or "").strip()
        if g:
            if action.kind == ActKind.EVENT_CONFIRM and EVENT_CONFIRM_GUARD_WAIT > 0:
                # run 25 F5 steps 0559–0562 (无人商店「搬一个大桶」): after the option tap the card expanded (·开拓之手 →
                # the collectible's full text) and the 「确定这么做？」 box was being redrawn when the ✓ script ran →
                # `expect` failed once (guard_fail) and the option had to be picked again.  `wait` still checks the box
                # BEFORE any tap (timeout = FAIL = guard_fail), it only tolerates the redraw.  Which option the ✓
                # confirms is checked by policy_events (selected option == the chosen title) as before.
                prefix.append(f"wait {g} {EVENT_CONFIRM_GUARD_WAIT:g}")
            else:
                prefix.append(f"expect {g}")
    script = "; ".join(prefix + body)
    posted = compose(env, script)
    return script, len(safety.statements(posted)) - len(body)


# ----------------------------------------------------------------------------------------------------------
# decisions: helpers + built-ins (DESIGN §8.9)
# ----------------------------------------------------------------------------------------------------------
def stop(question: str, reason: str = "", cites: Optional[list[str]] = None, **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.STOP, question=question, reason=reason or question,
                    cites=cites or ["H-07"], **kw)


def wait_decision(n: int, reason: str, cites: Optional[list[str]] = None) -> Decision:
    return Decision(kind=DecisionKind.WAIT, action=Action(kind=ActKind.WAIT, label=f"等待 ready {n}",
                                                          script=f"ready {n}"),
                    reason=reason, cites=cites or ["DESIGN §8.9"])


def _is_exhaust_popup(pl: Any) -> bool:
    """「确认直接耗尽剩余行动力?」 (H-03).  Same test as parse.is_exhaust_popup, kept here so the engine does not
    depend on parse being importable.  Any OTHER_CONFIRM that mentions 耗尽 counts (an OCR slip in 行动力 must not
    turn the exhaust dialog into an ordinary NEEDS_USER confirm; review fix 2026-11-10)."""
    text = re.sub(r"\s+", "", getattr(pl, "text", "") or "")
    return getattr(pl, "kind", None) == PopupKind.OTHER_CONFIRM and "耗尽" in text


def _first(page: Page, kind: ActKind, ok_only: bool = True) -> Optional[Action]:
    for a in page.find(kind=kind):
        if not ok_only or a.safety in (Safety.OK, Safety.COSTLY):
            return a
    return None


def _act(a: Action, reason: str, cites: list[str], **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.ACT, action=a, reason=reason, cites=cites, **kw)


def default_handover_text(page: Page, st: RunState) -> str:
    life = "未知(战后未读到)" if (st.life is None or st.life_stale) else str(st.life)
    stage = None
    if isinstance(page.payload, T.BattleInfo):
        stage = page.payload.stage
    return (f"到作战{('(' + stage + ')') if stage else ''}了，交给你打。pilot 不点「开始行动」、不做战斗内操作 (H-04)。"
            f" 技能固定: 维什戴尔 S3、酒神 S2、圣聆初雪 S2、机械师 S2 (H-12)。生命 {life}。"
            f" 打完后再运行 pilot.py --live run。")


# ----------------------------------------------------------------------------------------------------------
# 进入新层 title card that does not move on by itself (live 2026-11-27, desktop app: 「进入新层: 第3层 血色空脉」
# stayed > 30 s; `wait 行动力 15` timed out → verify_fail → every 开始/继续 waited the same 15 s again).  The user
# verified that a tap on the blank part of the card (640,600) opens the map.  Conservative sequence:
#   1. first sight of 第N层 X: the old `wait 行动力 15` (no input).  A timeout of that pure wait is not a failure
#      any more (nothing was tapped): the loop observes again (step(): floor_title_wait_timed_out).
#   2. the very next fresh observation is still the SAME floor (number + name) on an explicit title card (scene
#      unknown, no map HUD / battle words, the floor name OCR'd in the middle of the card) → ONE tap 640,600.
#      Same title but the frame does not look like a plain title card → STOP, no tap.
#   3. the title is still there right after that tap → STOP (never a second tap).
# A map, a battle or any other page in between takes its own normal path: nothing here taps it.
# ----------------------------------------------------------------------------------------------------------
FLOOR_TITLE_TAP = True                                   # module switch
FLOOR_TITLE_TAP_XY = T.FIXED_TAPS["blank_continue"]      # (640, 600): safety's TRIVIAL fixed tap, user-verified here
FLOOR_TITLE_WAIT_FLAG = "_floor_title_wait"              # {floor, name, step} of the first-sight wait
FLOOR_TITLE_TAP_FLAG = "_floor_title_tap"                # {floor, name, step} of the one tap
_FLOOR_NAME_BOX = (540, 550, 740, 635)                   # live frames (35 of them): the name at ~(636–642, 591)
_FLOOR_TITLE_SCENES = ("", "unknown")                    # every recorded title card is scene=unknown
_NOT_TITLE_WORDS = re.compile(r"行动力|指挥等级|目标生命值|开始行动|部署费用|剩余可放置|暂停中|放弃行动")


def floor_title_mark(page: Page) -> Optional[dict]:
    """{floor, name} of a parsed 「进入新层: 第N层 X」 card (parse.parse_trivial), else None."""
    pl = page.payload
    if page.kind != PageKind.TRIVIAL or not isinstance(pl, T.TrivialPage) or pl.kind != TrivialKind.FLOOR_TITLE:
        return None
    if pl.floor is None or not pl.floor_name:
        return None
    return {"floor": int(pl.floor), "name": str(pl.floor_name)}


def floor_title_explicit(page: Page) -> tuple[bool, str]:
    """(True, '') when this frame is nothing but the 进入新层 title card; else (False, why).  Reuses the classifier's
    result plus the frame's own OCR: no map HUD, no battle words, no dialog buttons, the floor name on the card."""
    mark = floor_title_mark(page)
    if mark is None:
        return False, "没解析出层号和层名"
    scene = page.scene or ""
    if scene not in _FLOOR_TITLE_SCENES:
        return False, f"scene={scene}"
    hud = page.hud
    if hud is not None and any(getattr(hud, k, None) is not None for k in ("floor", "ap", "ingots", "life", "hope")):
        return False, "读到了地图 HUD 数值"
    words = [(t.t or "").strip() for t in page.texts or []]
    hit = next((w for w in words if _NOT_TITLE_WORDS.search(w)), None)
    if hit:
        return False, f"画面里有地图/战斗文字「{hit[:12]}」"
    dialog = sorted(k for k in ("confirm", "cancel", "close") if k in (page.widgets or {}))
    if dialog:
        return False, f"画面上有按钮 {','.join(dialog)}"
    x0, y0, x1, y1 = _FLOOR_NAME_BOX
    if not any(mark["name"] in (t.t or "") and x0 <= t.x <= x1 and y0 <= t.y <= y1 for t in page.texts or []):
        return False, f"标题卡中部没读到层名「{mark['name']}」"
    return True, ""


def _floor_flag_is(st: RunState, flag: str, mark: dict) -> bool:
    """The flag was written by the step just before this one, for the same floor number and name."""
    v = st.flags.get(flag)
    return isinstance(v, dict) and v.get("floor") == mark["floor"] and v.get("name") == mark["name"] \
        and v.get("step") == st.step


def floor_title_decision(page: Page, st: RunState) -> Optional[Decision]:
    mark = floor_title_mark(page)
    if mark is None:
        return None                                     # unparsed title line: the generic continue (old behaviour)
    pl = page.payload
    what = f"第{mark['floor']}层 {mark['name']}"
    memo_mark = {**mark, "step": st.step + 1}
    cites = ["DESIGN §3.4", "T.TRIVIAL_RULES", "live 2026-11-27 floor title"]
    x, y = FLOOR_TITLE_TAP_XY
    if _floor_flag_is(st, FLOOR_TITLE_TAP_FLAG, mark):
        return stop(f"点了「进入新层: {what}」标题页空白 ({x},{y}) 之后标题还在：不再点。请看一下画面，进了地图后再继续",
                    reason="floor title still there after the tap", cites=cites + ["H-07"])
    if _floor_flag_is(st, FLOOR_TITLE_WAIT_FLAG, mark):
        ok, why = floor_title_explicit(page)
        if not ok:
            return stop(f"「进入新层: {what}」等过一轮还没自己进地图，但这一帧不像单纯的标题页（{why}），不点。"
                        f"请看一下画面", reason="floor title not explicit", cites=cites + ["H-07"])
        a = Action(kind=ActKind.CONTINUE, label="点空白进地图 (floor_title)", target="floor_title", xy=(x, y),
                   script=f"tap {x},{y}; ready 8")
        return _act(a, f"「进入新层: {what}」等过一轮、新的一帧仍是同一标题页 → 点一次空白 ({x},{y}) 进地图", cites,
                    memo={f"flags.{FLOOR_TITLE_TAP_FLAG}": memo_mark})
    a = _first(page, ActKind.CONTINUE)
    if a is None:
        if not pl.script:
            return stop(f"trivial page {pl.kind.value} without a continue script: {pl.text}")
        a = Action(kind=ActKind.CONTINUE, label=f"继续({pl.kind.value})", script=pl.script)
    return _act(a, f"continue-only page {pl.kind.value}: {pl.text[:40]}", ["DESIGN §3.4", "T.TRIVIAL_RULES"],
                memo={f"flags.{FLOOR_TITLE_WAIT_FLAG}": memo_mark})


def _only_waits(script: str) -> bool:
    body = [s for s in safety.statements(script or "") if s.split()[0] != "quiet"]
    return bool(body) and all(s.split()[0] == "wait" for s in body)


def floor_title_wait_timed_out(page: Page, decision: Decision, res: Optional[ArkResult]) -> bool:
    """The first-sight `wait 行动力 15` of a floor title timed out.  A pure `wait` sends no input, so this is not a
    failed action: observe again (the next step confirms the same title before the one tap)."""
    a = decision.action
    fail = getattr(res, "fail", None) if res is not None else None
    return bool(FLOOR_TITLE_TAP and a is not None and floor_title_mark(page) is not None
                and f"flags.{FLOOR_TITLE_WAIT_FLAG}" in (decision.memo or {})
                and _only_waits(a.script) and fail is not None
                and str(fail.command or "").startswith("wait") and "timeout" in str(fail.reason or ""))


_PART_FADING = "按钮还没出现(卡片在淡入)"
_CHOICE_PAGE = "二选一页(CHOICE"


def _recruit_skip_after_wait(page, st):
    """Keep the recruit SKIP timeout through at most two input-free transitions."""
    if (page.scene != "unknown" or set(page.widgets) != {"skip"} or page.hud
            or not st.decisions or st.decisions[-1].step != st.step):
        return False
    x, y = page.widgets["skip"]
    if not (1190 <= x <= 1255 and 26 <= y <= 65 and sum(
            w.t.upper() == "SKIP" and not w.low_conf and abs(w.x-x) <= 12
            and abs(w.y-y) <= 12 for w in page.texts) == 1):
        return False
    for offset, d in enumerate(reversed(st.decisions[-3:])):
        if d.step != st.step - offset:
            return False
        if (d.page_kind == "unknown" and d.outcome == "wait" and d.reason in
                ("招募确认后过场，提前复读画面", "招募过场尚未结束，保留原有等待余量")):
            continue
        return d.outcome == "ok" and d.page_kind == "recruit" and d.label.startswith("确认招募 ")
    return False


def builtin(env: Env, page: Page, ctx: Ctx) -> Optional[Decision]:
    """Engine built-in pages.  Returns None when the page is routed to a policy."""
    st = env.state
    pk = page.kind
    pl = page.payload
    # Confirmation can leave one frame of the same selected card before the reveal.
    # A wait becomes the latest decision, so this read cannot repeat indefinitely.
    if pk == PageKind.RECRUIT and isinstance(pl, T.RecruitPage) and pl.detail_name and st.decisions:
        last = st.decisions[-1]
        if (last.outcome == "ok" and last.page_kind == pk.value
                and last.label == f"确认招募 {pl.detail_name}"):
            return wait_decision(1, "招募确认后仍显示同一张卡，复读画面", ["H-07"])
    if pk == PageKind.MAP and isinstance(pl, T.MapView) and st.pending is None and pl.player_xy and not pl.zoom_incomplete:
        count = getattr(page.hud, "relic_count", None)
        floor = getattr(page.hud, "floor", None)
        a = _first(page, ActKind.OPEN_RELICS)
        old = st.flags.get("relic_count_hud")
        known = len(set(st.relics))
        stamp = [floor, old, known]
        if (a and floor is not None and count is None and isinstance(old, int) and known > old
                and not pl.selected and not pl.panel_covers_map and st.flags.get("relic_missing_check") != stamp):
            return _act(a, f"地图没读到藏品数，旧读数{old}，已记名{known}，打开列表复核",
                        ["H-11"], memo={"flags.relic_missing_check": stamp, "flags.relic_audit_at": [floor, known],
                                         "flags.relic_audit_active": True, "flags.relic_audit_pages": []})
        if (a and floor is not None and isinstance(count, int) and count > len(set(st.relics))
                and st.flags.get("relic_audit_at") != [floor, count]):
            return _act(a, f"面板有 {count} 藏，已记名 {len(set(st.relics))} 件，先核对效果和搭配",
                        ["用户12月3日藏品按队伍估值"], memo={"flags.relic_audit_at": [floor, count],
                        "flags.relic_audit_active": True, "flags.relic_audit_pages": []})
    if pk == PageKind.BATTLE:
        return Decision(kind=DecisionKind.HANDOVER, handover_text="战斗进行中，轮到你操作 (H-04)。pilot 不发任何输入。",
                        reason="battle page: the user plays", cites=["H-04"])
    if pk == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage):
        if pl.kind == TrivialKind.LOADING:
            # #30: 「关卡加载中: 关卡=X」 (or a loading page right after the formation / battle-side squad pick / a
            # battle-prep popup with a fight memo) = the battle starts: hand over (recorder or fighter), no input.
            prev = st.last_page_kind
            if pl.stage or prev in (PageKind.FORMATION.value, PageKind.SQUAD_PICK.value) \
                    or (prev == PageKind.POPUP.value and st.flags.get("battle_stage")):
                fighter = str(getattr(env.config, "battle_mode", "fighter") or "fighter") != "user"
                txt = ("关卡加载中 = 战斗开始（#30）：" + ("交给 fighter（fighter.py --live fight），pilot 不发输入"
                                                   if fighter else "先启动记录器，只读等待")
                       + (f"\n关卡: {pl.stage}" if pl.stage else ""))
                return Decision(kind=DecisionKind.HANDOVER, handover_text=txt, reason="stage loading = battle start",
                                cites=["H-04", "#30"], policy="engine.builtin")
            if pl.text == "曲折密道传送中":
                return wait_decision(1, "等待密道传送后重新定位，不重复前往", ["DESIGN §3.4"])
            return wait_decision(15, "关卡/页面加载中", ["DESIGN §3.4"])
        if pl.kind == TrivialKind.FLOOR_TITLE and FLOOR_TITLE_TAP:
            d = floor_title_decision(page, st)
            if d is not None:
                return d
        a = _first(page, ActKind.CONTINUE)
        if a is None:
            if not pl.script:
                return stop(f"trivial page {pl.kind.value} without a continue script: {pl.text}")
            a = Action(kind=ActKind.CONTINUE, label=f"继续({pl.kind.value})", script=pl.script)
        recruit_animation = pl.kind == TrivialKind.ANIMATION and (
            pl.text.startswith(("干员招募展示页", "干员登场动画", "招募动画"))
            or (pl.text.startswith("动画中") and (str(st.last_label or "").startswith("确认招募")
                or (a.script == "skip; ready 8" and _recruit_skip_after_wait(page, st))))
        )
        # A fading operator splash can first read as an event result, then as
        # the same recruit. A second continue would land on the shop underneath.
        if (recruit_animation and pl.obtained and st.decisions and a.script.startswith("tap ")
                and st.decisions[-1].outcome == "ok" and st.decisions[-1].page_kind == pk.value
                and st.decisions[-1].label in ("继续 (event_result)", "继续 (animation)")
                and any(d.label == "确认招募 " + pl.obtained and d.outcome == "ok"
                        for d in st.decisions[-4:-1])):
            # SKIP ends the movie and opens a separate operator splash. Only
            # a prior blank-area tap can have dismissed the splash itself.
            if not _fresh_recruit_splash(env, page, st):
                return wait_decision(2, "同一招募动画仍在退场，等待页面稳定后复核", ["H-07"])
        if (recruit_animation or pl.kind == TrivialKind.JOINED) and a.script and a.script.endswith("; ready 8"):
            a = replace(a, script=a.script.removesuffix("; ready 8") + "; ready 1")
        reason = f"continue-only page {pl.kind.value}: {pl.text[:40]}"
        d = _act(a, reason, ["DESIGN §3.4", "T.TRIVIAL_RULES"])
        if (pl.kind == TrivialKind.OBTAINED and pl.text.startswith("获得加工品:")
                and pl.obtained in T.MOVE_ITEMS):
            d.memo["flags._mover_gain"] = dict(step=ctx.step, name=pl.obtained,
                count=st.box_count, cap=st.box_cap, total=st.flags.get("appraisal_hud"),
                names=[p.name for p in st.parts])
        if pl.kind == TrivialKind.RUN_SUMMARY:
            d.reason += "；本局结束，写复盘草稿 (H-13)"
            d.cites.append("H-13")
        return d
    if pk == PageKind.POPUP and isinstance(pl, T.PopupPage):
        if pl.kind == PopupKind.BOX_FULL:
            return None
        if pl.kind == PopupKind.GIVE_UP:
            a = _first(page, ActKind.CANCEL)
            if a is None and "cancel" in page.widgets:
                a = Action(kind=ActKind.CANCEL, label="取消(放弃探索弹窗)", target="取消", script="cancel")
            if a is None:
                return stop("放弃本次探索的确认弹窗，但找不到取消按钮", cites=["R-F-69", "H-07"])
            return _act(a, "放弃本次探索弹窗：永远取消 (R-F-69)", ["R-F-69"])
        if pl.kind == PopupKind.TUTORIAL:
            a = _first(page, ActKind.CLOSE)
            if a is None:
                return stop("教程弹窗没有可用的关闭按钮")
            return _act(a, "关闭教程/说明弹窗", ["DESIGN §8.9"])
        if pl.kind == PopupKind.NO_ESCAPE:
            a = _first(page, ActKind.CONFIRM)
            if a is None:
                return stop("无路可逃弹窗没有确认按钮")
            planned = bool(st.flags.get("hunt_planned"))
            return _act(a, f"无路可逃(行动力耗尽)：确认后进入追猎编队页；{'计划内' if planned else '非计划'}的追猎",
                        ["R-F-30", "DESIGN §8.9"], memo={"counters.forced_hunts": 1})
        if pl.kind in (PopupKind.HIRED_LEAVES, PopupKind.PREPARE):
            text = "战斗准备侧的确认弹窗：交给你决定 (H-04)。"
            if pl.kind == PopupKind.HIRED_LEAVES:
                # user 2026-11-13 16:30 「只有需要的时候才带机械师…只能用一次」: text only, the user taps (H-04)
                from bfpilot import emergency_ops as EM
                stage = (st.flags or {}).get("battle_stage")
                for n in EM.leaving_names([pl.text or ""] + list(page.info or [])):
                    if not EM.needed(n, stage, getattr(env, "pd", None), st.flags)[0]:
                        text += "\n" + EM.DEFAULT_LINE.format(name=n) + "：点「取消」，不点确认"
            return Decision(kind=DecisionKind.HANDOVER, handover_text=text,
                            reason=f"battle-side popup {pl.kind.value}", cites=["H-04"])
        if pl.kind == PopupKind.ITEM_DETAIL:
            # A single card still gets exactly one close. 囊中骨 can present
            # three identical parts, so the first two can both show NEXT.
            a = _first(page, ActKind.CLOSE)
            if a is None:
                return stop(f"物品详情框盖在页面上但没有关闭点: {pl.text[:60]}", cites=["ark#57-5", "H-07"])
            repeated = st.last_page_sig == page.signature and st.last_label == a.label
            if a.meta.get("reward_next") and a.target == "NEXT":
                if repeated and st.repeat_count >= 1:
                    return stop("同名奖励连续两次 NEXT 后仍未变化，请核对奖励页。", cites=["H-07"])
                return _act(a, "已获得的物品还有下一张，核对 NEXT 后继续查看。", ["ark#57-5"])
            if repeated:
                return stop(f"点了物品详情框的 ✕ ({a.xy[0]},{a.xy[1]}) 之后它还在: {pl.text[:60]}。请手动关掉它再继续",
                            cites=["ark#57-5", "H-07"])
            return _act(a, f"物品详情框盖在页面上({pl.text[:30]}) → 点 ✕ 关掉 (ark #57-5)", ["ark#57-5", "DESIGN §8.9"])
        if _is_exhaust_popup(pl):
            # POLICY H-03: 弹出「确认直接耗尽剩余行动力?」时点「取消」.  The pilot never opens it itself, so after
            # cancelling it stops and reports (something tapped near 1197,135 / 1235,162).
            a = _first(page, ActKind.CANCEL, ok_only=False)
            if a is None or a.safety == Safety.FORBIDDEN:
                return stop("「确认直接耗尽剩余行动力?」弹窗，但找不到取消按钮 (H-03)", cites=["H-03", "H-07"])
            if a.safety != Safety.OK:
                a = Action(**{**a.__dict__, "safety": Safety.OK})
            return _act(a, "「确认直接耗尽剩余行动力?」弹窗：永远点取消 (H-03)", ["H-03"],
                        memo={"flags._stop_next": "刚才弹出了「确认直接耗尽剩余行动力?」(已点取消, H-03)。"
                                                  "有一次点击落到了耗尽按钮附近，请看一下画面再继续。"})
        if st.pending is not None and st.pending.kind == "recruit_giveup":
            # LIVE_RUN_GAPS #17 / REC-6: the 放弃 confirm of the recruit page is not recorded yet (ARK_REQUESTS V04-3);
            # an OTHER_CONFIRM is never auto-confirmed (safety), so the user confirms it
            return stop(f"放弃这张招募券的确认弹窗（没有推荐的人，按 #17/#21 不招）: {pl.text[:80]}。确认放弃请点确认，"
                        f"不想放弃就点取消后告诉我", cites=["LIVE_RUN_GAPS#17", "#21", "H-07"])
        return stop(f"未知确认弹窗: {pl.text[:120]}", cites=["H-07"])
    if pk == PageKind.COLLECTIBLES:
        stamp = st.flags.get("relic_audit_at")
        names = tuple(getattr(pl, "relics", []) or [])
        seen = st.flags.get("relic_audit_pages") or []
        if (st.flags.get("relic_audit_active") and isinstance(stamp, list) and len(stamp) == 2
                and stamp[0] == st.floor and isinstance(stamp[1], int)
                and len(set(st.relics)) < stamp[1] and names and list(names) not in seen and len(seen) < 12
                and any("swipe 640,520 640,260" in line for line in page.info)):
            a = Action(kind=ActKind.SCROLL, label="查看下一屏收藏品", target="relics_up", script="swipe 640,520 640,260; ready 2")
            return _act(a, "当前列表还有未核对的藏品，翻页读取", ["用户12月3日藏品按队伍估值"],
                        memo={"flags.relic_audit_pages": [*seen, list(names)]})
        a = _first(page, ActKind.CLOSE)
        if a is None:
            return stop("收藏品列表没有收起按钮")
        return _act(a, "收藏品已记录，收起列表", ["DESIGN §8.9"], memo={"flags.relic_audit_active": False})
    if pk in (PageKind.ENEMY_INTEL, PageKind.COMMISSION):
        a = _first(page, ActKind.CLOSE)
        if a is None:
            return stop(f"{pk.value} 页面没有关闭按钮")
        return _act(a, f"关闭 {pk.value}", ["DESIGN §8.9"])
    if pk == PageKind.ROGUE_MAIN:
        pf = _try_import("pagefix")
        if pf is not None and pf.theme_of(page) == "other":
            # gap #36: 集成战略 opens the last-used theme (水月 …).  Never 继续探索 / 开新局 in another theme;
            # `pilot.py` navigates to 黑流树海 at start (bfpilot/rognav.py), mid-loop this is a STOP.
            return stop(f"肉鸽主页不是黑流树海 ({'; '.join(pf.theme_texts(page)) or 'OCR'})：不在别的主题里点任何东西。"
                        f"`pilot.py --live nav`（或重新运行 pilot，--live 开始时会自己切回黑流树海）或手动切换主题",
                        cites=["LIVE_RUN_GAPS#36", "H-07"])
        if st.ended:
            return Decision(kind=DecisionKind.DONE, reason="本局已结束，回到肉鸽主页", cites=["DESIGN §8.9"])
        a = _first(page, ActKind.ENTER_RUN)
        unfinished = getattr(pl, "unfinished_at", None) or getattr(pl, "continue_xy", None)
        if a is not None and unfinished:
            return _act(a, f"有未完成的探索({getattr(pl, 'unfinished_at', '') or '?'})：继续探索", ["DESIGN §8.9"])
        if env.new_run and env.config.allow_new_run:
            return _opening_rogue_main(env, page, ctx)          # v0.2 opening: difficulty → 开始探索 (gap #1)
        return stop("没有进行中的探索；要开新局请用 --new-run (并在聊天里确认)", cites=["DESIGN §8.9"])
    if pk == PageKind.DIFFICULTY:
        if env.new_run:
            return None
        return stop("难度选择页：只有 --new-run 时才处理", cites=["DESIGN §8.9"])
    if pk == PageKind.LIFEGAME:
        return stop("生命游戏页：step/run 不碰；局外流程用 `pilot.py postrun`（或 `run --forever --new-run`）按手册顺序点",
                    cites=["DESIGN §0", "LIVE_RUN_GAPS#2"])
    if pk == PageKind.UNKNOWN:
        pn = _try_import("policy_nodes")
        swap = pn.loss_gain_swap_handoff(page.info, st) if pn is not None and \
            hasattr(pn, "loss_gain_swap_handoff") else None
        if swap:
            pev = _try_import("policy_events")
            adv = pev.loss_gain_advice(ctx) if pev is not None and hasattr(pev, "loss_gain_advice") else []
            if adv:
                swap += "。提示: " + "；".join(adv)
            # user 2026-11-13 16:50 (回滚文明 / 失与得 default 复原藏品, one collectible): ark prints the swap page by icon
            # names; the pilot gives no input on an unknown page (H-07) → precise handoff (which item, where)
            return stop(swap, cites=["USER-LG-2026-11-13", "手册01§4.9", "H-07"])
        choice = next((ln for ln in page.info or [] if ln.startswith(_CHOICE_PAGE)), None)
        if choice is not None:
            # ark #59: the F6 坎诺特 二选一页 (右 = 「“请”坎诺特“降价”」 = rob the shop; VOD-YY-END-01 hands the rob to the
            # user): the pilot never taps a side of it
            return stop(f"二选一页(坎诺特的决策页)，由你来选，pilot 不点: {choice[:160]}",
                        cites=["ark#59", "VOD-YY-END-01", "H-07"])
        pf, nav = _try_import("pagefix"), _try_import("rognav")
        card = pf.blackflow_card(page) if pf else None
        if card and nav and not st.ended:
            xy = card[0]
            script = f"tap {xy[0]},{xy[1]}; ready 3"
            if nav.vet_nav(script, page, "theme_list") is None:
                previous = st.flags.get("active_theme_card")
                if not previous or not T.near(tuple(previous), xy, nav.STABLE_PX):
                    decision = wait_decision(2, "读到黑流主题卡，再核对入口位置", ["H-07"])
                    decision.memo = {"flags.active_theme_card": list(xy)}
                    return decision
                a = Action(kind=ActKind.ENTER_RUN, label="进入黑流主题", target="进入主题", xy=xy,
                           script=script, guards=["进入主题"], safety=Safety.OK)
                decision = _act(a, "黑流主题卡入口已定位，返回主题主页", ["H-07"])
                decision.memo = {"flags.active_theme_card": None}
                return decision
        streak = int(st.flags.get("_unknown_streak", 0) or 0)
        if (st.ended and st.flags.get("run_failed") is True and not page.info and not page.texts
                and 1 <= streak <= 6):
            # The defeat fade can outlast ready's first blank-frame settle.
            # Poll for the summary without sending any input to a blank screen.
            return wait_decision(1, "信息丢失后等待结算页，空白转场只读", ["H-07"])
        if (streak == 2 and st.decisions and st.decisions[-1].outcome == "wait"
                and st.decisions[-1].reason == "招募确认后过场，提前复读画面"):
            return wait_decision(2, "招募过场尚未结束，保留原有等待余量", ["H-07"])
        if streak <= 1:
            # A blank transition immediately after a confirmed hire is common.
            # Take one earlier observation without authorizing any further tap.
            last = st.decisions[-1] if st.decisions else None
            if (last and last.outcome == "ok" and not page.texts and not page.info
                    and ((last.page_kind == PageKind.RECRUIT.value and last.label.startswith("确认招募 "))
                         or (last.page_kind == PageKind.SQUAD_PICK.value and last.label == "招募并增益"))):
                return wait_decision(1, "招募确认后过场，提前复读画面", ["H-07"])
            return wait_decision(3, f"未知页面 ({page.unknown_reason or page.scene})：等一下再看一次", ["H-07"])
        rows = [f"{t.t}@{t.x},{t.y}" for t in page.texts[:12]]
        rn = _try_import("rognav")
        hint = ""
        if rn is not None and rn.nav_kind(page) in rn.STARTABLE:
            hint = "。这是肉鸽外的页面：`pilot.py --live nav` 会走到黑流树海主页（--live 的 run/step/postrun 开始时也会自动走）"
        return stop(f"未知页面，停下来问 (H-07)。scene={page.scene}；info={page.info[:4]}；OCR={rows}{hint}",
                    cites=["H-07"] + (["LIVE_RUN_GAPS#36"] if hint else []))
    return None


def _policy_name(fn: Optional[Callable], fallback: str) -> str:
    if fn is None:
        return fallback
    mod = getattr(fn, "__module__", "") or ""
    return f"{mod.rsplit('.', 1)[-1]}.{getattr(fn, '__name__', '?')}"


def call_policy(fn: Optional[Callable], name: str, page: Page, ctx: Ctx) -> Decision:
    if fn is None:
        return stop(f"{name} 还没有实现 (模块缺失)：请手动处理这一页", reason=f"{name} not available",
                    cites=["DESIGN §8.1"], policy=name)
    try:
        d = fn(page, ctx)
    except NotImplementedError as e:
        return stop(f"{name} 未实现: {e}", reason="NotImplementedError", cites=["DESIGN §8.1"], policy=name)
    except Exception as e:
        tb = traceback.extract_tb(e.__traceback__)[-3:]
        where = " | ".join(f"{os.path.basename(f.filename)}:{f.lineno} {f.name}" for f in tb)
        return stop(f"{name} 出错: {type(e).__name__}: {e} [{where}]", reason="policy crashed",
                    cites=["DESIGN §8.1"], policy=name)
    if not isinstance(d, Decision):
        return stop(f"{name} 返回了 {type(d).__name__} 而不是 Decision", cites=["DESIGN §8.2"], policy=name)
    d.policy = d.policy or name
    if d.kind in (DecisionKind.ACT, DecisionKind.WAIT) and d.action is None:
        return stop(f"{name} 返回 {d.kind.value} 但没有动作", cites=["DESIGN §8.2"], policy=name)
    if not d.reason:
        d.reason = "(policy gave no reason)"
    return d


def decide(env: Env, page: Page, ctx: Ctx) -> Decision:
    st = env.state
    pk = page.kind
    # forced STOP queued by a previous step (unexpected dialog cancelled)
    if st.flags.get("_stop_next"):
        msg = st.flags.pop("_stop_next")
        return stop(str(msg), cites=["DESIGN §6"])
    if pk == PageKind.PART_DETAIL and any(_PART_FADING in (ln or "") for ln in page.info or []):
        # ark #59: the part card is still fading in (no 丢弃@ / 装载零件@ yet) — never a tap (not even the close), look again
        return wait_decision(1, "零件详情卡还在淡入(按钮没出现) → 等一下再看 (ark #59)", ["ark#59", "H-11"])
    # unexpected dialogs (DESIGN §6): cancel, then STOP
    d = _unexpected_dialog(page, st)
    if d is not None:
        return d
    # formation and battle-side squad pick: ALWAYS hand over, zero input, in every mode (H-04; user rule
    # 11-10 18:20: battles are the user's, no operator/skill picks, never 开始行动).  Pick mode is gone.
    if pk == PageKind.FORMATION:
        return _battle_side_handover(env, page, ctx)
    if pk == PageKind.SQUAD_PICK:
        bf = _try_import("battleflow")
        side = bf.squad_pick_is_battle_side(page) if bf is not None else \
            getattr(page.payload, "variant", "viewing") not in ("temp_recruit", "boost_recruit")
        if side:
            return _battle_side_handover(env, page, ctx)
    if getattr(ctx,"llm_active",False):
        from .agent_actions import dispatch
        try:
            menu = dispatch(page,ctx)
        except Exception as exc:
            return stop(f"候选操作生成失败，未发送输入。{exc}", cites=["LLM"])
        if menu is not None:
            return menu
    if pk == PageKind.EXCHANGE:
        from .policy_nodes import loss_gain_swap_handoff
        return stop(loss_gain_swap_handoff(page.info, st) or "等待确认交换物品。", cites=["手册01§4.9", "H-07"])
    b = builtin(env, page, ctx)
    if b is not None:
        b.policy = b.policy or "engine.builtin"
        return b
    if pk == PageKind.POPUP and getattr(page.payload, "kind", None) == PopupKind.BOX_FULL:
        m, f = _EXTRA_SPEC["box_full"]
        return call_policy(_resolve(m, f), f"{m}.{f}", page, ctx)
    if pk == PageKind.DIFFICULTY:
        m, f = _EXTRA_SPEC["difficulty"]
        return call_policy(_resolve(m, f), f"{m}.{f}", page, ctx)
    od = _opening_route(page, ctx)                              # v0.2 opening: cards / tickets / initial recruit
    if od is not None:
        return od
    if pk in _ROUTE_SPEC:
        m, f = _ROUTE_SPEC[pk]
        return call_policy(_resolve(m, f), f"{m}.{f}", page, ctx)
    return stop(f"没有处理 {pk.value} 页面的规则", cites=["H-07"])


def _battle_side_handover(env: Env, page: Page, ctx: Ctx) -> Decision:
    """HANDOVER for FORMATION / battle-side SQUAD_PICK with the battleflow note (stage, manual notes, skills by
    elite).  Whatever happens in there, the result is a HANDOVER without an action."""
    st = env.state
    bf = _try_import("battleflow")
    d = None
    if bf is not None:
        try:
            fn = bf.formation_decision if page.kind == PageKind.FORMATION else bf.squad_pick_decision
            d = fn(env, page, ctx)
        except Exception as e:
            st.flags.setdefault("_absorb_errors", []).append(f"battleflow: {type(e).__name__}: {e}")
            d = None
    if d is None or d.kind != DecisionKind.HANDOVER or not d.handover_text:
        d = Decision(kind=DecisionKind.HANDOVER, handover_text=default_handover_text(page, st),
                     reason=f"{page.kind.value}: battles are the user's, hand over", cites=["H-04", "C-01"],
                     policy="engine.battle_side")
    d.action = None
    d.pending = None
    d.memo = {}
    return d


_DIALOG_PENDING = {PageKind.SHOP_CONFIRM: ("buy", "sell"), PageKind.TICKET_KEEP: ("ticket_keep",),
                   PageKind.PART_DETAIL: ("discard",)}


TICKET_KEEP_CANCEL_CONTINUE = True     # module switch (BUG-QY-03; old exact tests patch it off)
TICKET_KEEP_LOOP_STEPS = 6
TICKET_KEEP_FLAG = "ticket_keep_unexpected_step"


def _unexpected_dialog(page: Page, st: RunState) -> Optional[Decision]:
    want = _DIALOG_PENDING.get(page.kind)
    if want is None:
        return None
    if st.pending is not None and st.pending.kind in want:
        return None
    kind = ActKind.CLOSE if page.kind == PageKind.PART_DETAIL else ActKind.CANCEL
    a = _first(page, kind)
    msg = (f"出现了没预期的 {page.kind.value} 对话框 (pending={st.pending.kind if st.pending else None})；"
           f"已{'关闭' if a else '无法关闭'}，请确认接下来怎么做")
    if a is None and page.kind == PageKind.TICKET_KEEP and TICKET_KEEP_CANCEL_CONTINUE:
        tk = page.payload
        xy = getattr(tk, "cancel_xy", None)
        if xy is not None:
            a = Action(kind=ActKind.CANCEL, label="取消存券", target="取消", xy=tuple(xy),
                       script=f"tap {xy[0]},{xy[1]}; ready 3", guards=["取消"], safety=Safety.OK)
    if a is not None and page.kind == PageKind.TICKET_KEEP and TICKET_KEEP_CANCEL_CONTINUE:
        # BUG-QY-03 (幻术杯 青云 BV1D9Wb6wEiY 8:07 / 10:29, R1 / R2): the 留存招募券弹窗 without a pilot 存券 intent
        # (a tap that hit 「把券存下来」, or the popup left open by hand) used to cancel AND stop.  Cancelling returns to
        # the recruit page, where the user's recruit order (policy_ops.decide_recruit) decides store / recruit again
        # → continue.  A second unexpected popup within TICKET_KEEP_LOOP_STEPS steps → the old cancel-then-stop.
        last = st.flags.get(TICKET_KEEP_FLAG)
        step = int(getattr(st, "step", 0) or 0)
        if not (isinstance(last, int) and 0 <= step - last <= TICKET_KEEP_LOOP_STEPS):
            tk = page.payload
            return _act(a, (f"存券弹窗「{getattr(tk, 'ticket', '') or '?'}」(已留存{getattr(tk, 'kept', '?')}/"
                            f"{getattr(tk, 'cap', '?')}) 不是 pilot 要存的 → 取消, 回招募页按用户招募顺序重新决定"
                            "(BUG-QY-03; 存券记录跟页面同步 VOD-QY-EV-01)"),
                        ["DESIGN §6", "BUG-QY-03", "R-R-02"], memo={f"flags.{TICKET_KEEP_FLAG}": step})
    if a is None:
        return stop(msg, cites=["DESIGN §6", "H-07"])
    return _act(a, "没预期的对话框：先取消/关闭再停下来问 (DESIGN §6)", ["DESIGN §6", "H-07"],
                memo={"flags._stop_next": msg})


# ----------------------------------------------------------------------------------------------------------
# verification of the previous step (expect, pending TTL)
# ----------------------------------------------------------------------------------------------------------
_TTL = {"hop": 3, "move_mode": 8, "event": 5, "event_scan": 3, "buy": 2, "sell": 2, "card": 2, "recruit": 3,
        "hire": 3, "discard": 4, "box_read": 6, "plant": 8, "squad": 6, "ticket_keep": 3, "loot_pick": 3}


def check_prev(env: Env, page: Page, step: int) -> tuple[dict, Optional[Decision]]:
    st = env.state
    notes: list[str] = []
    ok = True
    hard_fail = None
    ex = st.last_expect
    if ex is not None:
        if ex.kinds and page.kind not in ex.kinds and page.kind.value not in [getattr(k, "value", k) for k in ex.kinds]:
            ok = False
            notes.append(f"expected page {[getattr(k, 'value', k) for k in ex.kinds]}, got {page.kind.value}")
        for g in ex.gone:
            if g and page.has_text(g):
                ok = False
                notes.append(f"'{g}' should be gone")
        for p in ex.present:
            if p and not page.has_text(p):
                ok = False
                notes.append(f"'{p}' should be present")
        base = st.flags.get("_expect_base") or {}
        for k, delta in (ex.hud or {}).items():
            before = base.get(k)
            now = getattr(page.hud, k, None) if page.hud is not None else None
            if before is not None and now is not None and now - before != delta:
                ok = False
                notes.append(f"HUD {k}: expected Δ{delta:+d}, got {before}→{now}")
        if not ok and ex.hard:
            hard_fail = stop("上一步的结果和预期不符: " + "; ".join(notes), reason="verify_fail",
                             cites=["DESIGN §2"])
        st.last_expect = None
    p = st.pending
    if p is not None:
        ttl = p.ttl or _TTL.get(p.kind, 4)
        if p.created_step and step - p.created_step > ttl:
            msg = f"流程 {p.kind}({p.target}) 在 {ttl} 步内没有完成"
            st.pending = None
            notes.append(msg)
            if hard_fail is None:
                hard_fail = stop(msg + "，停下来确认画面", reason="pending expired", cites=["DESIGN §6"])
    return {"ok": ok, "notes": notes}, hard_fail


# ----------------------------------------------------------------------------------------------------------
# execute
# ----------------------------------------------------------------------------------------------------------
def execute(env: Env, decision: Decision) -> tuple[str, Optional[ArkResult], str, dict]:
    """Run the (already vetted) decision.  Returns (outcome_kind, result, message, exec_info)."""
    start_dispatch = time.perf_counter()
    a = decision.action
    assert a is not None
    try:
        script, n_prefix = compile_script(env, a)
    except EngineError as e:
        return "error", None, str(e), {"script": a.script, "ok": False, "fail": str(e)}
    try:
        posted = compose(env, script)
    except Exception as e:
        return "error", None, f"compose: {type(e).__name__}: {e}", {"script": script, "ok": False, "fail": str(e)}
    info: dict = {"script": posted, "ok": None, "fail": None, "ms": None}
    if env.dry_run and not env.validate:
        info["ok"] = True
        info["note"] = "dry-run: not sent"
        return "dry", None, "dry-run", info
    if env.dry_run and env.validate and env.mode == "fixture":
        return "dry", None, "dry-run (fixture: nothing to validate)", info
    if env.dry_run and env.validate and env.mode == "live" and not posted.startswith("dry"):
        return "error", None, "refusing to validate: composed live script lacks the `dry;` prefix", info
    t0 = time.time()
    try:
        from bfpilot.arkclient import MAPSCAN_TIMEOUT
        timeout = scout_timeout(script) if a.kind == ActKind.SCOUT else MAPSCAN_TIMEOUT if a.kind == ActKind.MAPSCAN else 120
        validate = env.dry_run and env.validate
        if not env.dry_run:
            info["prepare_ms"] = round((time.perf_counter() - start_dispatch)*1000, 1)
        if hasattr(env.client, "compose"):
            res = env.client.run(script, validate=validate, timeout=timeout)
        else:
            try:
                res = env.client.run(posted, timeout=timeout)
            except TypeError:
                res = env.client.run(posted)
    except Exception as e:
        info.update(ok=False, fail=f"{type(e).__name__}: {e}")
        return "error", None, f"ark error: {type(e).__name__}: {e}", info
    if isinstance(res, str):
        res = parse_exec_text(script, getattr(env.client, "port", 0) or 0, res)
    info["ms"] = res.ms if res.ms is not None else int((time.time() - t0) * 1000)
    info["ok"] = res.ok
    issued = getattr(res, "first_input_at", None)
    if (not env.dry_run and type(issued) in (float, int)
            and start_dispatch <= issued <= time.perf_counter()):
        info["dispatch_to_input_ms"] = round(max(0., (issued-start_dispatch)*1000 - info["prepare_ms"]), 1)
    if res.fail is not None:
        info["fail"] = T.to_jsonable(res.fail)
    if not res.ok:
        if res.fail is not None and res.fail.step <= n_prefix:
            return "guard_fail", res, f"guard failed before any tap: {res.fail.command}: {res.fail.reason}", info
        if res.fail is not None and map_needed_fail(a, res.fail):
            # LRG #91 (run 25 F1 raw 0034–0035): `mapscan` sent while the shop page was still opening → ark refused it
            # before any tap 「mapscan needs the roguelike map (close the node panel / popups first)」.  Nothing was
            # tapped: re-observe once like a guard failure (a second refusal is still verify_fail).
            return "guard_fail", res, f"{res.fail.command} refused off the map (re-observe): {res.fail.reason}", info
        if res.fail is not None:
            return "verify_fail", res, f"ark FAIL {res.fail.step}/{res.fail.total} `{res.fail.command}`: {res.fail.reason}", info
        return "error", res, "ark returned an error without a FAIL line", info
    if a.kind != ActKind.WAIT:
        env.invocation_actions += 1             # the per-invocation action limit (§10.9) counts inputs, not waits
    if (env.mode == "live" and not (env.dry_run or env.validate)
            and a.kind in (ActKind.CONFIRM_TRADE, ActKind.RECRUIT_CONFIRM)
            and "ok ready timeout" in (res.text or "")):
        # Acknowledged tap, unknown server response. Never resubmit the confirmation.
        env.pending_transition = (PageKind.SHOP_CONFIRM if a.kind == ActKind.CONFIRM_TRADE
                                  else PageKind.RECRUIT)
    if (env.mode == "live" and not (env.dry_run or env.validate)
            and a.kind == ActKind.TAKE and a.meta.get("loot_kind") == "ticket"):
        # ready can return the old ticket one more time before the list opens.
        env.pending_transition = PageKind.LOOT
    _absorb_exec(env, a, res)
    return ("dry" if env.dry_run else "acted"), res, "ok", info


MAP_NEEDED_TRANSIENT = True                  # module switch (LRG #91)
_MAP_NEEDED_RE = re.compile(r"needs the roguelike map|需要.{0,6}肉鸽地图|不在肉鸽地图")


def map_needed_fail(a: Action, fail: Any) -> bool:
    """A `mapscan` / `scout` that ark refused because the screen is not the roguelike map (no tap was made)."""
    if not MAP_NEEDED_TRANSIENT or a.kind not in (ActKind.MAPSCAN, ActKind.SCOUT):
        return False
    text = f"{getattr(fail, 'command', '')} {getattr(fail, 'reason', '')}"
    return bool(_MAP_NEEDED_RE.search(text))


SCOUT_XY_TOLERANCE = 12      # px between a scout row's tap point and the node-list point of the same node


def scout_timeout(script: str) -> int:
    """Client timeout for `scout n=N`.  Run 24 F5 (2026-11-13): with ark #47 (close panel / re-locate the player before
    each tap) `scout n=24` ran past the old fixed 60 s twice → 「arkd unreachable: timed out」; n=12 took 30 s by hand.
    ~6 s per node + 60 s slack, never below 150 s."""
    m = re.search(r"scout\s+n=(\d+)", script or "")
    n = int(m.group(1)) if m else 12
    return max(150, 6 * n + 60)


def _scout_rels(details: list, page: Optional[Page]) -> None:
    """`scout` rows carry the node's screen xy but no lattice offset, and state.absorb_scout drops rows without
    `rel`: every scout result was thrown away, so stage names never reached the 打/跳 table (R-F-02) or the
    跳舞 check (R-E-01).  Map each row to the UNIQUE node of the page the scout ran on (same label, tap point
    within SCOUT_XY_TOLERANCE px); anything ambiguous stays unmapped (review fix 2026-11-10)."""
    mv = page.payload if page is not None and isinstance(page.payload, T.MapView) else None
    if mv is None or mv.marker_missing:
        return
    nodes = [n for n in mv.nodes if n.xy is not None and n.source not in ("nomarker", "floor")]
    for d in details:
        if getattr(d, "rel", None) is not None or getattr(d, "xy", None) is None:
            continue
        near = [n for n in nodes if T.near(tuple(n.xy), tuple(d.xy), SCOUT_XY_TOLERANCE)]
        if d.label:
            same = [n for n in near if n.label == d.label]
            near = same if same else [n for n in near if n.kind == T.NodeKind.UNREAD]
        if len(near) == 1:
            d.rel = tuple(near[0].rel)


def _absorb_parts(env: Env, res: ArkResult) -> None:
    """ark #34 `parts`: the whole inventory with duplicates (the box-page merge dropped 种子×3 / 枯苔藓球×3, run 23
    F3).  Use the dedicated star readings when verified, not the static 每件n次 capacity.
    Reconcile with the map HUD even if the box header was cropped. Unresolved reads remain partial."""
    parse = _try_import("parse")
    out = parse.parse_parts(res.text) if parse is not None and hasattr(parse, "parse_parts") else None
    st = env.state
    if out is None:
        st.flags[f"parts_cmd_failed_f{st.floor}"] = True
        st.flags["parts_cmd_failed_text"] = (res.text or "")[:600]
        try:
            if env.log is not None and getattr(env.log, "dir", None):
                raw = os.path.join(env.log.dir, "raw")
                os.makedirs(raw, exist_ok=True)
                with open(os.path.join(raw, f"{st.step:04d}_parts_fail.txt"), "w", encoding="utf-8") as f:
                    f.write(res.text or "")
        except Exception:                              # noqa: BLE001 - logging never blocks a step
            pass
        return
    from . import appraisal, inventory
    observed = getattr(env, "last_page", None)
    hud = observed.hud if observed else None
    step = st.step + 1
    items = list(out["items"])
    if hud:
        st.flags["price_scan_key"] = appraisal.scan_key(observed, st.floor)
    if hud and hud.box_count is not None:
        conflict = (out["box_count"] not in (None, hud.box_count)
                    or hud.box_cap is not None and out["box_cap"] not in (None, hud.box_cap))
        out["box_count"], out["box_cap"] = hud.box_count, hud.box_cap
        st.box_count = hud.box_count
        if hud.box_cap is not None:
            st.box_cap = hud.box_cap
        if conflict or len(items) != hud.box_count:
            out["ok"] = False
            if not conflict:
                if inventory.same_box_crop(st, items, hud):
                    st.flags.pop(f"parts_recheck_f{st.floor}", None)
                    return
                resolved = inventory.resolve_mover_overlap(st, items, hud)
                if resolved is not None:
                    items, out["ok"] = resolved, True
    if not out["ok"]:
        have: dict = {}
        for n, _v in items:
            have[n] = have.get(n, 0) + 1
        for p in st.parts or []:                        # merge: a part the state knows more of than ark listed stays
            mine = sum(1 for q in st.parts if q.name == p.name)
            if mine > have.get(p.name, 0):
                items.append((p.name, p.value))
                have[p.name] = have.get(p.name, 0) + 1
        if out["box_count"] is not None and len(items) > out["box_count"]:
            # Never inflate the movement budget by arbitrarily keeping one side
            # of a conflicting merge. Block planning until the next full read.
            st.flags["parts_partial"] = True
            st.flags.pop(f"parts_recheck_f{st.floor}", None)
            return
    if out["ok"] and hud and hud.box_count == out["box_count"] and hud.box_cap == out["box_cap"]:
        items, sources, verified = appraisal.box_receipt(st, items, hud)
        st.flags["part_receipt"] = dict(step=step, total=hud.appraisal, verified=verified,
            items=[dict(name=n, value=v, source=source) for (n, v), source in zip(items, sources)])
    inventory.replace_unidentified_parts(st, [T.PartEntry(name=n, value=v, seen_step=step) for n, v in items])
    hud_box = st.box_count
    if out["box_count"] is not None and (out["ok"] or hud_box is None or out["box_count"] >= len(out["items"])):
        st.box_count = out["box_count"]
    if out["box_cap"] is not None:
        st.box_cap = out["box_cap"]
    st.flags["parts_partial"] = not out["ok"]
    if out["ok"] and out["box_count"]==len(items) and all(n and n not in ("?", "未知零件", "？") for n,_ in items):
        st.flags.pop("_mover_gain", None)
        inventory.box_read_done(st, True)
    if "移动件余次:" in res.text:
        from . import box_movers
        box_movers.attach(st, hud, step, res.text)
    st.flags.pop(f"parts_recheck_f{st.floor}", None)


def _absorb_utopia_cmd(env: Env, res: ArkResult) -> None:
    """v10 UT-04: `ark utopia` → per-floor flags (kind / stage / 方针 / effect, read)."""
    parse = _try_import("parse")
    st = env.state
    n = st.floor
    out = parse.parse_utopia(res.text) if parse is not None and hasattr(parse, "parse_utopia") else None
    if n is None:
        return
    if out is None:
        st.flags[f"utopia_cmd_failed_f{n}"] = True
        st.flags[f"utopia_cmd_failed_text_f{n}"] = (res.text or "")[:400]
        return
    if out.get("present") is False:
        S.absorb_utopia(st, n, present=False)
    else:
        S.absorb_utopia(st, n, present=True, kind=out.get("kind"), stage=out.get("stage"),
                        policy=out.get("policy"), effect=out.get("effect"), policy_effect=out.get("policy_text"))
        if out.get("box_open"):
            st.flags[f"utopia_box_open_f{n}"] = True
    st.flags[f"utopia_read_f{n}"] = True
    st.flags[f"utopia_unread_f{n}"] = False


def _scout_utopia(env: Env, res: ArkResult, parse) -> None:
    """v10 UT-05: the scout's 「实托邦: … | 范围内的节点: … | 理想源多半是: …」 summary → range / source-guess flags."""
    if not hasattr(parse, "parse_scout_utopia"):
        return
    su = parse.parse_scout_utopia(res.text)
    st = env.state
    n = st.floor
    if su is None or n is None:
        return
    S.absorb_utopia(st, n, present=True, kind=su.get("kind"), stage=su.get("stage"), policy=su.get("policy"))
    page = env.last_page
    mv = page.payload if page is not None and isinstance(page.payload, T.MapView) else None
    fm = S.cur_floor(st)
    pc = fm.player_cell if fm is not None else None
    if mv is None or mv.marker_missing or pc is None:
        return
    nodes = [nd for nd in mv.nodes if nd.xy is not None and nd.source not in ("nomarker", "floor")]

    def cell_of(label, xy):
        near = [nd for nd in nodes if T.near(tuple(nd.xy), tuple(xy), SCOUT_XY_TOLERANCE)]
        if label:
            same = [nd for nd in near if nd.label == label or label in nd.label or nd.label in label]
            near = same or [nd for nd in near if nd.kind == T.NodeKind.UNREAD]
        if len(near) != 1:
            return None
        return (pc[0] + near[0].rel[0], pc[1] + near[0].rel[1])

    inside = [c for c in (cell_of(lab, xy) for lab, xy, _r in su.get("inside") or []) if c is not None]
    if inside:
        S.add_utopia_range(st, n, inside)
    guess = [c for c in (cell_of(lab, xy) for lab, xy in su.get("source_guess") or []) if c is not None]
    if len(guess) == 1:
        st.flags[f"utopia_source_guess_f{n}"] = [T.cell_key(guess[0])]


def _absorb_scout_delta(env: Env, action: Action, res: ArkResult, parse) -> None:
    """An incremental panel read has no authority to certify an entire floor on its own."""
    from . import policy_nodes
    st, page = env.state, env.last_page
    delta = action.meta.get("scout_delta")
    key = f"scout_cov_f{st.floor}"
    stamp = st.step + 1
    receipt = {"step": stamp, "verified": False}
    st.flags[f"scout_delta_f{st.floor}"] = receipt
    try:
        overview = bool(delta and delta.get("overview"))
        expected = policy_nodes.scout_delta(page, st, overview=overview) if page else None
        if not expected or delta != expected or not res.ok:
            return
        tokens = re.findall(r"^\s*节点补读回执 ([0-9a-f]{64})\s*$", res.text, re.M)
        details = list(parse.parse_scout(res.text) or [])
        targets = delta["targets"]
        if tokens != [delta["token"]] or len(details) != len(targets):
            return
        residents = {(x, y): status for x, y, status in delta.get("residents", [])}
        for d, (i, j, label) in zip(details, targets):
            if d.rel != (i, j) or d.label != label or not d.name or not d.kind_text:
                return
            if "实托邦" in d.desc:
                zone = delta.get("zone")
                if (not zone or "⚠实托邦范围内" not in d.desc
                        or abs(i-zone[0]) + abs(j-zone[1]) > zone[2]):
                    return
            if (delta.get("labels_only") or overview) and (i, j) not in residents:
                # A new compact scout has no prior details to compare against.
                # Fight types must agree exactly, including ordinary vs emergency.
                if T.node_kind(label) in (T.NodeKind.BATTLE,T.NodeKind.EMERGENCY,T.NodeKind.BOSS):
                    if T.node_kind(d.kind_text) != T.node_kind(label):
                        return
                elif label not in (d.name,d.kind_text):
                    return
            # A roaming fight is named by the underlying node in the map,
            # but the battle panel must explicitly name the same occupied site.
            status = residents.get((i, j))
            if d.is_settlement() != (status == "base") or ("占领" in d.desc) != (status == "occupied"):
                return
            if status == "occupied":
                sites = re.findall(r'居民[”」"]?占领了([^，。|]+?)节点', d.desc)
                if sites != [label] or d.kind_text not in ("作战", "紧急作战"):
                    return
            elif status == "base":
                if T.node_kind(d.kind_text) != T.NodeKind.SETTLEMENT:
                    return
            elif status == "released" and label not in (d.name, d.kind_text):
                return
            if ((status in ("occupied", "base")
                 or T.node_kind(label) in (T.NodeKind.BATTLE, T.NodeKind.EMERGENCY, T.NodeKind.BOSS))
                    and (d.name in ("未知的凶戾", "未知的诡秘", "未知节点", label, d.kind_text)
                         or "盲遇" in d.kind_text)):
                return
        fm = st.floors[str(st.floor)]
        checked = []
        allowed = policy_nodes.OVERVIEW_LABELS if overview else policy_nodes.LABEL_ONLY
        for i,j,label in delta.get("labels_only",()):
            x,y = fm.player_cell
            memo = fm.nodes.get(T.cell_key((x+i,y+j)))
            if (not memo or memo.kind not in allowed or memo.label != label or
                    memo.badge or memo.pending_downgrade or memo.detail):
                return
            checked.append(memo)
        if delta.get("prune"):
            x, y = fm.player_cell
            absolute = lambda c: (x+c[0], y+c[1])
            fm.edges = sorted(T.sorted_edge(absolute(a), absolute(b)) for a,b in page.payload.grid.edges)
        S.absorb_scout(st, details, stamp)
        if overview:
            receipt["overview"] = True
            receipt["zone"] = delta.get("zone")
        if delta.get("refresh_beasts"):
            # Only after all panels and the second graph have matched.
            positions = set(map(tuple, delta["refresh_beasts"]))
            for memo in fm.nodes.values():
                if tuple(memo.cell) in positions:
                    memo.badge, memo.resident_seen_from = "兽头", fm.player_cell
                elif memo.badge == "兽头" and memo.kind == T.NodeKind.EMPTY:
                    memo.badge = memo.resident_seen_from = None
            receipt["refresh_beasts"] = delta["refresh_beasts"]
        if checked:
            # Confirmation came from the fresh graph in the scout receipt.
            # Do not fabricate a description, stage, cost or reachable button.
            for memo in checked:
                memo.checked_label = memo.label
            receipt["labels_only"] = delta["labels_only"]
            st.flags[f"scout_runs_f{st.floor}"] = int(st.flags.get(f"scout_runs_f{st.floor}") or 0)+1
        receipt.update(verified=True, token=delta["token"], targets=targets, reused=delta["reused"])
    finally:
        st.flags[key] = receipt["verified"]


def _absorb_exec(env: Env, a: Action, res: ArkResult) -> None:
    if a.kind == ActKind.OPEN_BOX and a.target == "parts":
        _absorb_parts(env, res)
        return
    if a.kind == ActKind.UTOPIA:
        _absorb_utopia_cmd(env, res)
        return
    if a.kind not in (ActKind.SCOUT, ActKind.MAPSCAN):
        return
    parse = _try_import("parse")
    if parse is None:
        return
    try:
        if a.kind == ActKind.SCOUT and hasattr(parse, "parse_scout"):
            if a.meta.get("scout_delta") or " focus=" in a.script:
                _absorb_scout_delta(env, a, res, parse)
                return
            details = list(parse.parse_scout(res.text) or [])
            if hasattr(parse, "parse_scout_coverage"):          # user 2026-11-12: every node read before routing
                fl = env.state.floor
                env.state.flags[f"scout_cov_f{fl}"] = parse.parse_scout_coverage(res.text)
                env.state.flags[f"scout_runs_f{fl}"] = int(env.state.flags.get(f"scout_runs_f{fl}") or 0) + 1
            _scout_rels(details, env.last_page)
            S.absorb_scout(env.state, details, env.state.step + 1)
            _scout_utopia(env, res, parse)
        elif a.kind == ActKind.MAPSCAN and hasattr(parse, "parse_mapscan"):
            fm = S.cur_floor(env.state)
            if fm is not None:
                # Invalidate the old proof even if parsing this new scan fails.
                fm.verified_cells.clear()
                fm.verified_edges.clear()
                fm.topology_failures += 1
            if hasattr(parse, "parse_scout_coverage"):          # ark #21: mapscan has the coverage line too
                cov = parse.parse_scout_coverage(res.text)
                if cov is not None:
                    env.state.flags[f"scout_cov_f{env.state.floor}"] = cov
            if hasattr(parse, "parse_link_check"):              # ark #63: every node + link of the layout (user 11-14)
                fl = env.state.floor
                env.state.flags[f"link_cov_f{fl}"] = parse.parse_link_check(res.text)
                env.state.flags[f"mapscan_runs_f{fl}"] = int(env.state.flags.get(f"mapscan_runs_f{fl}") or 0) + 1
            out = parse.parse_mapscan(res.text)
            grid, nodes = (out if isinstance(out, tuple) else (getattr(out, "grid", None), getattr(out, "nodes", [])))
            S.absorb_mapscan(env.state, grid, list(nodes or []), env.state.step + 1)
            if fm is not None and fm.player_cell is not None and parse.checked_mapscan(res.text, grid, nodes):
                cx, cy = fm.player_cell
                def absolute(cell):
                    return cx + cell[0], cy + cell[1]
                fm.verified_cells = sorted(absolute(c) for c in grid.cells)
                fm.verified_edges = sorted(T.sorted_edge(absolute(a), absolute(b)) for a, b in grid.edges)
                fm.topology_failures = 0
    except Exception as e:
        env.state.flags.setdefault("_absorb_errors", []).append(f"{a.kind.value}: {type(e).__name__}: {e}")


# ----------------------------------------------------------------------------------------------------------
# v0.2 opening hooks (owner: implementer "opening"; the decisions live in policy_opening.py)
#   - 收获培育成果 (UNKNOWN to parse, old and new arkd) becomes a TRIVIAL ✓ page          (gap #4)
#   - rogue_main + --new-run: reset a finished/stale run state in place, then policy_meta.decide_pre_run (if it
#     exists: theme rewards / life game, returns None when nothing to do) → policy_opening.decide_rogue_main
#     (保密等级 → 开始探索)                                                                  (gaps #1 #3)
#   - CARDS / TICKETS / initial RECRUIT → policy_opening                                     (gaps #5 #6 #7)
# ----------------------------------------------------------------------------------------------------------
_OPENING_KEEP_FLAGS = ("difficulty_target", "target_ending_fixed")      # user choices for the next run (R-S-02)
_OPENING_ROUTES = {PageKind.CARDS: "decide_cards", PageKind.TICKETS: "decide_tickets"}


def _opening_reclassify(page: Page) -> Page:
    if page.kind != PageKind.UNKNOWN:
        return page
    po = _try_import("policy_opening")
    if po is None:
        return page
    try:
        p2 = po.harvest_page(page)
    except Exception:
        return page
    return p2 if p2 is not None else page


def _opening_needs_reset(env: Env, page: Page) -> bool:
    st = env.state
    if page.kind != PageKind.ROGUE_MAIN or not (env.new_run and env.config.allow_new_run):
        return False
    pl = page.payload
    if getattr(pl, "unfinished_at", None) or getattr(pl, "continue_xy", None):
        return False
    if st.ended and env.invocation_actions > 0:
        return False            # the run ended during THIS invocation: DONE, never chain into another run
    return bool(st.ended or not st.flags.get("_opening_fresh") or st.floor is not None or st.squad)


def _opening_reset(env: Env, page: Page) -> str:
    """Fresh RunState (in place: env.state stays the same object) when --new-run reaches rogue_main with no run
    in progress and the state still belongs to an earlier run.  Keeps the step counter and user flags."""
    if not _opening_needs_reset(env, page):
        return ""
    from dataclasses import fields as _dc_fields
    st = env.state
    old = st.run_id
    keep = {k: st.flags[k] for k in _OPENING_KEEP_FLAGS if k in st.flags}
    fresh = S.new_run(st, target_ending=st.target_ending or env.config.target_ending, mode=st.mode)
    step_no = st.step
    for f in _dc_fields(RunState):
        setattr(st, f.name, getattr(fresh, f.name))
    st.step = step_no
    st.flags.update(keep)
    st.flags["_opening_fresh"] = st.run_id
    return f"new run: state reset ({old} → {st.run_id}) for --new-run"


def _opening_rogue_main(env: Env, page: Page, ctx: Ctx) -> Decision:
    pre = _resolve("policy_meta", "decide_pre_run")
    if pre is not None:
        try:
            d = pre(page, ctx)
        except Exception as e:
            return stop(f"policy_meta.decide_pre_run 出错: {type(e).__name__}: {e}", reason="policy crashed",
                        cites=["DESIGN §8.1"], policy="policy_meta.decide_pre_run")
        if isinstance(d, Decision):
            d.policy = d.policy or "policy_meta.decide_pre_run"
            return d
    return call_policy(_resolve("policy_opening", "decide_rogue_main"), "policy_opening.decide_rogue_main", page, ctx)


def _opening_route(page: Page, ctx: Ctx) -> Optional[Decision]:
    pk = page.kind
    if pk not in _OPENING_ROUTES and pk != PageKind.RECRUIT:
        return None
    if _try_import("policy_opening") is None and not any(k.startswith("policy_opening.") for k in _OVERRIDES):
        return None             # module missing: the v1 routes (policy_ops) still apply
    if pk in _OPENING_ROUTES:
        f = _OPENING_ROUTES[pk]
        return call_policy(_resolve("policy_opening", f), f"policy_opening.{f}", page, ctx)
    chk = _resolve("policy_opening", "is_initial_recruit")
    try:
        initial = bool(chk(page, ctx)) if chk is not None else False
    except Exception:
        initial = False
    if not initial:
        return None
    return call_policy(_resolve("policy_opening", "decide_initial_recruit"), "policy_opening.decide_initial_recruit",
                       page, ctx)


def _v05_reclassify(page: Page) -> Page:
    """v0.5 (live 2026-11-11, bfpilot/pagefix.py): the run-failed card 「信息丢失」 becomes a TRIVIAL RUN_SUMMARY
    (tap 640,600 through to the summary pages; it used to be UNKNOWN and the battle wait sat on it for 3600 s), and
    the 保密等级 list ark does not know at low tiers becomes a DIFFICULTY page parsed from the OCR digits."""
    if page.kind != PageKind.UNKNOWN:
        return page
    pf = _try_import("pagefix")
    if pf is None:
        return page
    try:
        return pf.reclassify(page)
    except Exception:
        return page


# ----------------------------------------------------------------------------------------------------------
# observe + classify
# ----------------------------------------------------------------------------------------------------------
def _transient_map_blank(st, see) -> bool:
    """A named, unvisited cell can briefly lose its label as the scout panel closes.
    Ask for another image only. The last image and the normal change checks still decide."""
    floor = getattr(st, "floor", None)
    fm = getattr(st, "floors", {}).get(str(floor))
    if not fm or not fm.template or not fm.player_cell:
        return False
    from .parse import parse_map
    try:
        view = parse_map(see.info)
    except (AttributeError, TypeError, ValueError, IndexError):
        return False
    if (not view.grid or view.marker_missing or view.selected or view.move_panel or view.zoomed
            or view.panel_covers_map or view.template_fit != "吻合" or view.template != fm.template
            or view.template_me != fm.player_cell or view.spacing_px != 101):
        return False
    x, y = fm.player_cell
    for (i, j), label in view.grid.cells.items():
        if label != "○":
            continue
        m = fm.nodes.get(T.cell_key((x+i, y+j)))
        if m and not m.visited and m.kind not in S._NOT_CONTENT and not m.pending_downgrade:
            return True
    return False


def _unobstructed_event_intro(see: SeeDump) -> Optional[str]:
    """An isolated top-right movement notice cannot cover a bottom continuation.

    Match the title to actual text on the left. A reward, another option on
    the right, a popup, a battle result or an unclear title needs a full wait.
    """
    info = getattr(see, "info", ())
    if (len(info) != 2 or not info[1].startswith("事件描述: ") or getattr(see, "widgets", None)
            or getattr(see, "scene", "") != "unknown"):
        return None
    match = re.fullmatch(r"事件引子/结果页: (\S{3,15}) \(当前装载的加工品已损毁; 自动切换为徒步跋涉模式\) "
                         r"\| 点空白继续: tap 640,600", info[0])
    if not match or any(w.x > 740 and 135 < w.y < 620 for w in see.texts):
        return None
    if (sum(not w.low_conf and w.t == match[1] and 240 <= w.x <= 505 and 480 <= w.y <= 534
            for w in see.texts) == 1 and any(
            w.t == "当前装载的加工品已损毁" and w.x > 970 and 60 < w.y < 135 for w in see.texts)):
        return match[1]
    return None


def _poll_gap(obs, period):
    """Space out capture starts, not the end of OCR and the next capture.

    Only discount a measured read. Keep a small yield for the controller
    and stop requests, even when one read already took the whole period.
    """
    elapsed = getattr(obs, "ms", None)
    if type(elapsed) not in (int, float) or not 0 < elapsed < 60000:
        return period
    return max(min(.012, period), period - elapsed / 1000)


def _settled_observation(env: Env, *, meter=None) -> Observation:
    """Never act on the map behind the submission spinner."""
    def read(period=0):
        if period:
            gap = _poll_gap(obs, period)
            time.sleep(gap)
            if meter is not None:
                meter["poll_sleep_ms"] += gap * 1000
        result = env.client.observe()
        if meter is not None:
            meter["captures"] += 1
            durations = getattr(result, "read_ms", None)
            if isinstance(durations,dict):
                for name, value in durations.items():
                    if name in ("grab","ocr","info","widgets","scene","atlas") and type(value) in (int,float):
                        meter[name] = meter.get(name,0.) + value
                meter["samples"] = meter.get("samples",0) + 1
        return result

    if meter is not None:
        meter.update(captures=0, poll_sleep_ms=0.)
    obs = read()
    if getattr(env, "mode", None) != "live":
        return obs
    panel_reads = 0
    # Keep the 1.75 s grace period but sample quickly when a banner
    # is already fading. Do not spend the map retry budget on a toast.
    banner_delays = (.08, .14, .23, .35, .45, .50)
    banner_reads, last_intro = 0, None
    # A travel toast can precede another message during store entry.
    # Share one bounded retry budget across clipped and full OCR results.
    shop_delays = (.06, .10, .16, .22, .28, .32) + (.35,) * 10
    shop_reads = 0
    recruit_fade_reads = 0
    grid_rechecked = False
    # Watch short server acknowledgements closely. Four early reads use
    # the old first 1.5 s of sleep, retaining the 90 s total wait budget.
    feedback_delays = (0.12, 0.25, 0.45, 0.68)
    for attempt in range(64):
        if "正在提交反馈至神经" not in re.sub(r"\s+", "", obs.see.raw or ""):
            # Right after the node panel opens, a temporary template fill
            # can turn an unreadable node into a blank one. Settle before
            # presenting the choices, keeping the full post-decision check.
            raw = obs.see.raw or ""
            # Zoom and marker animations can draw one false link. Try a
            # fresh image once instead of immediately opening every node.
            if (not grid_rechecked and attempt < 60
                    and ("画面上像有连线、但整层版型" in raw or (
                         "画面上不明显、按整层版型" in raw and "173px" not in raw
                         # A missing balance or node already triggers its
                         # own fresh observation below. Do not add one.
                         and not ("地图网格:" in raw and ("未知节点@" in raw or
                                  ("行动力" in raw and not re.search(r"源石锭\s*\d+", raw))))
                         and re.search(r"补上的[^\n]{0,64}连线[12]条",raw)))
                    and "画面外还有0个" in raw and "已选节点:" not in raw
                    and "移动方式面板" not in raw and "出发前往" not in raw):
                grid_rechecked = True
                obs = read()
                continue
            # A fading loot button can look like the first operator. Read
            # again without dragging. Persistent overlap stays UNKNOWN.
            if (recruit_fade_reads < 2 and attempt < 60
                    and "# scene=rogue_recruit " in raw
                    and "可招募: 直接离开 Lv" in raw and "直接离开@" in raw):
                recruit_fade_reads += 1
                obs = read(.08)
                continue
            if "# scene=rogue_team_transition" in raw or "事件页被弹窗遮挡" in raw:
                if panel_reads >= 4 or attempt >= 60:
                    raise EngineError("两层界面仍重叠，未点击")
                panel_reads += 1
                obs = read(.10)
                continue
            # A toast can mask the sell tab or appear as a phantom SKU.
            broken = ("当前装载的加工品已损毁" in raw
                      or re.search(r"右上提示[:：][^\n|]*已损毁", raw))
            if ("商店=" in raw and (broken or ("零件已成功售" in raw and "购买页签@" not in raw)
                    or ("购买页" in raw and (
                        re.search(r"已损(?:坏)?@1[0-2]\d\d,(?:1\d\d|2[0-4]\d)\b", raw)
                        or ("售卖页签@" not in raw and
                            re.search(r"(?:零件箱已超载|商品已刷新)@1[01]\d\d,1[0-5]\d\b", raw)))))):
                if shop_reads >= len(shop_delays) or attempt >= 60:
                    raise EngineError("零件提示仍遮挡商店，未点击商品")
                obs = read(shop_delays[shop_reads])
                shop_reads += 1
                continue
            # A mode switch can hide the player itself in the top-right
            # corner. In that case arkinfo has no grid or AP field at all.
            # Do not infer a new origin from the previous frame.
            if ("没找到当前位置标记" in raw and "已选节点:" not in raw
                    and "移动方式面板开着" not in raw and "选择移动方式面板:" not in raw
                    and re.search(r"右上提示[:：][^\n|]*(?:已卸下加工|已切换移)", raw)):
                if panel_reads >= 5 or attempt >= 60:
                    raise EngineError("移动提示仍遮挡当前位置，未移动。")
                panel_reads += 1
                obs = read(.12)
                continue
            # Reread a sparse transition before spending a full unknown-page
            # wait. Never tap SKIP without an independently identified page.
            sparse = ("# scene=unknown " in raw and "# info:" not in raw
                      and (re.search(r"\btexts=0\s*\Z|\btexts=1\s+G\??@4\d,3\d\s*\Z", raw)
                           or ("widgets: skip@" in raw and "SKIP@" in raw and re.search(r"\btexts=[1-4]\b", raw))))
            # A panning splash may show only the transliterated name for
            # several frames. Re-observe without tapping or inferring a name.
            splash = ("# scene=unknown texts=" in raw and "# info:" not in raw
                      and re.search(r"\btexts=1\s+[^\s@]{1,12}@(?:[5-9]\d\d),5[6789]\d\s*\Z", raw))
            if panel_reads < (5 if splash else 2) and attempt < 60 and ("地图画面没读出节点(过场" in raw or sparse or splash):
                panel_reads += 1
                obs = read(.10)
                continue
            # Unloading a part already says "徒步" but the toast can obscure
            # AP. A fresh frame is enough; never substitute the last AP count.
            if (panel_reads < 4 and attempt < 60 and "地图网格:" in raw
                    and ("行动力?" in raw or "# info: 步骤/位置=" in raw)
                    and not re.search(r"# info: 步骤/位置=[^\n]*?行动力\s*\d+", raw)
                    and re.search(r"右上提示[:：][^\n|]*(?:已卸下|已切换|徒步跋涉模式|已损毁)", raw)
                    and "已选节点:" not in raw and "移动方式面板开着" not in raw):
                panel_reads += 1
                obs = read(.12)
                continue
            # A cropped switch toast can turn a mounted part into a false
            # walk reading with a plausible but wrong AP. Re-read before
            # the HUD is absorbed, without opening the panel again.
            if ("移动方式=徒步" in raw and "地图网格:" in raw
                    and "移动方式面板开着" not in raw and "已选节点:" not in raw):
                pending = getattr(getattr(env, "state", None), "pending", None)
                if (getattr(pending, "kind", None) == "move_mode" and pending.data
                        and pending.data.get("stage") == "closing"
                        and pending.data.get("loaded_name") in T.MOVE_ITEMS
                        and ("右上提示: 已切换移" in raw
                             or (panel_reads == 0 and not pending.data.get("reverified")))):
                    if panel_reads >= 3 or attempt >= 60:
                        raise EngineError("切换提示仍遮挡行动力，未按徒步读数移动")
                    panel_reads += 1
                    obs = read(.12)
                    continue
            # The movement toast can last longer than the first verify read.
            # Prefer a few fresh frames to a second open/close cycle. The normal
            # loaded item, remaining charges and destination checks still run.
            if (panel_reads < 3 and attempt < 60 and "已切换移动方式" in raw
                    and "地图网格:" in raw and "移动方式=" not in raw and "移动方式面板开着" not in raw):
                pending = getattr(getattr(env, "state", None), "pending", None)
                if (getattr(pending, "kind", None) == "move_mode" and pending.data
                        and pending.data.get("stage") == "closing" and pending.data.get("hud_waited")
                        and not pending.data.get("reverified")):
                    panel_reads += 1
                    obs = read(.12)
                    continue
            # Retry if the independent life crops did not reach agreement.
            if (panel_reads < 3 and attempt < 60 and "地图网格:" in raw
                    and not re.search(r"目标生命\d+/\d+", raw)
                    and any(196 <= t.x <= 213 and 36 <= t.y <= 51
                            and re.fullmatch(r"1?\d",t.t) for t in getattr(obs.see,"texts",()))):
                panel_reads += 1
                obs = read()
                continue
            # When the 11/10 counter overlaps the inventory icon, one frame
            # can lose the numerator or append the icon to the appraisal.
            if (panel_reads < 4 and "零件超载" in raw and "# info: 零件箱:" in raw
                    and attempt < 60):
                panel_reads += 1
                obs = read()
                continue
            if (panel_reads < 2 and attempt < 60 and "# info: 商店=" in raw
                    and "零件箱超载" in raw and not re.search(r"零件箱\d+/\d+", raw)):
                # The moving red background may wash out the slash (12/11).
                panel_reads += 1
                obs = read()
                continue
            if broken or ("零件箱" in raw and "右上提示: 零件已丢弃" in raw):
                intro = _unobstructed_event_intro(obs.see)
                if intro and last_intro == (attempt-1, intro):
                    return obs
                last_intro = (attempt, intro) if intro else None
                if banner_reads < len(banner_delays) and attempt < 60:
                    obs = read(banner_delays[banner_reads])
                    banner_reads += 1
                    continue
                if "# info: 商店=" in raw:
                    raise EngineError("零件提示仍遮挡商店，未点击商品")
            # The bobbing marker can shift all projected dots away from
            # their actual centres. Retry a read, never substitute old cells.
            if (panel_reads < 4 and attempt < 60 and "地图网格:" in raw
                    and "移动方式面板开着" not in raw and "选择移动方式面板:" not in raw
                    and (("行动力" in raw and not re.search(r"源石锭\s*\d+", raw))
                         or "未知节点@" in raw or "最接近的版型也有" in raw
                         or re.search(r"(?:未知的(?:诡秘|凶戾)){2,}@", raw))
                    and "已选节点:" not in raw):
                panel_reads += 1
                obs = read()
                continue
            if (panel_reads < 2 and attempt < 60 and "地图网格:" in raw and "○" in raw
                    and "已选节点:" not in raw and "移动方式面板开着" not in raw
                    and _transient_map_blank(getattr(env, "state", None), obs.see)):
                panel_reads += 1
                obs = read()
                continue
            if panel_reads < 4 and attempt < 60 and "肉鸽编队 " in raw and "开始行动@" in raw:
                from .parse import parse_formation
                roster = parse_formation(obs.see.info)
                if roster.count is not None and len(roster.members)<roster.count:
                    # One frame may miss a name under a skill icon. Never
                    # merge frames or infer the missing operator from level.
                    panel_reads += 1
                    obs = read()
                    continue
            inferred = "画面上不明显、按整层版型(" in raw and re.search(r"(?:节点[1-9]\d*个|连线[1-9]\d*条):",raw)
            # The panel edge may look like an isolated empty cell. Never
            # delete a real island. Reobserve and keep the final full map.
            stray = "不在本层版型里" in raw and "无路线; 连着?(没看到连线)" in raw
            if (panel_reads < 3 and "已选节点:" in raw and attempt < 60
                    and (inferred or stray or "基本吻合:" in raw or "最接近的版型也有" in raw)):
                panel_reads += 1
                obs = read()
                continue
            return obs
        signal = os.environ.get("RHODES_LLM_STOP")
        if attempt == 63 or (signal and os.path.isfile(signal)):
            raise EngineError("仍在提交反馈，未重发上一步。请等游戏响应后继续。")
        if attempt == 0 and env.printer:
            env.printer("游戏正在提交反馈，等待响应，期间只读画面。")
        obs = read(feedback_delays[attempt] if attempt < len(feedback_delays) else 1.5)


def _fresh_recruit_splash(env: Env, page: Page, st: RunState) -> bool:
    """Verify the same operator twice after SKIP. Never tap through an underlying store."""
    last = st.decisions[-1]
    if (env.mode != "live" or env.validate or env.dry_run or last.step != st.step
            or not re.fullmatch(r"(?:quiet; )?skip; ready [18]", last.script or "")
            or page.scene != "unknown" or page.hud or page.widgets or len(page.info) != 1
            or not page.payload.text.startswith(("干员登场动画", "干员招募展示页"))):
        return False
    _, check = observe_and_classify(env)
    return (check.kind == page.kind and check.scene == page.scene and not check.hud
            and not check.widgets and len(check.info) == 1 and isinstance(check.payload, T.TrivialPage)
            and check.payload.kind == TrivialKind.ANIMATION
            and check.payload.obtained == page.payload.obtained
            and check.payload.script == page.payload.script and check.payload.text == page.payload.text)


def _confirmed_recruit_skip(page: Page, st: RunState) -> Page:
    """A sparse animation requires the preceding successful recruit and both
    current SKIP readings. Never infer an operator, a reward or a tap target.
    """
    if (page.kind != PageKind.UNKNOWN or page.scene != "unknown" or page.info or st.ended
            or not st.decisions or set(page.widgets) != {"skip"} or not 1 <= len(page.texts) <= 5):
        return page
    last = st.decisions[-1]
    boost = last.page_kind == "squad_pick" and last.label == "招募并增益"
    if (last.outcome != "ok" or last.step != st.step or last.page_kind not in ("recruit", "hire", "squad_pick")
            or not (boost or last.label.startswith(("确认招募 ", "确认雇佣 ")))
            or not re.search(r"expect (?:确认招募|招募并增益|雇佣);\s*tap \d+,\d+;\s*ready [12]$", last.script or "")):
        return page
    x, y = page.widgets["skip"]
    markers = [w for w in page.texts if w.t.upper() == "SKIP" and not w.low_conf
               and abs(w.x-x) <= 12 and abs(w.y-y) <= 12]
    if len(markers) != 1 or not (1190 <= x <= 1255 and 26 <= y <= 65):
        return page
    others = [w for w in page.texts if w not in markers]
    if boost:
        # Only the toast for this exact operator and an owned relic may
        # accompany SKIP. A fresh observation must identify the splash.
        names = [op.name for op in st.squad if op.joined_step == last.step]
        if (len(names) != 1 or "expect 招募并增益;" not in last.script
                or not 1 <= len(others) <= 3 or any(w.low_conf or not (970 <= w.x <= 1270
                   and 80 <= w.y <= 157) for w in others)
                or "".join(w.t for w in others) not in
                   {f"{names[0]}获得了{r}的效果" for r in st.relics if r}):
            return page
    elif any(len(w.t) > 2 or re.search(r"[\u4e00-\u9fff]", w.t) for w in others):
        return page
    data = T.SeeDump(scene=page.scene, widgets=page.widgets, texts=page.texts,
                     info=["招募动画: 已确认招募，跳过控件和文字位置吻合"])
    return _try_import("parse").classify(data)


def _recent_hire_intro(page: Page, st: RunState) -> Page:
    """Recover the two Latin name lines on a just-hired operator's splash."""
    if (page.kind != PageKind.UNKNOWN or page.scene != "unknown" or page.info or st.ended
            or page.widgets or not 2 <= len(page.texts) <= 14):
        return page
    import unicodedata
    def fold(text):
        return "".join(c for c in unicodedata.normalize("NFD", text)
                       if not unicodedata.combining(c)).casefold()
    for op in reversed(st.squad):
        if (not op.hired or op.joined_step is None or not 0 <= st.step - op.joined_step <= 10
                or not op.name.isascii() or (not op.name.isalpha() and op.name not in ("12F","PhonoR-0")) or len(op.name)<3):
            continue
        rows = [w for w in page.texts if 300 <= w.x <= 1100 and fold(w.t)==op.name.casefold()]
        # The smaller PHONOR-0 caption reads as PHONOR-O. Require the literal
        # name on the large line and the matching caption below it.
        if op.name == "PhonoR-0":
            if not any(w.t == op.name and not w.low_conf and 505 <= w.y <= 555 for w in rows):
                continue
            rows = [replace(w,t="PHONOR-0") if w.t == "PHONOR-O" else w
                    for w in page.texts if 300 <= w.x <= 1100 and w.t in (op.name,"PHONOR-0","PHONOR-O")]
        if (any(505 <= w.y <= 555 for w in rows)
                and any(560 <= w.y <= 610 and w.t==op.name.upper() and not w.low_conf for w in rows)):
            line = f"干员登场动画: {op.name} | 跳过: skip (没有 SKIP 就 tap 640,600)"
            return _try_import("parse").classify(T.SeeDump(scene=page.scene,info=[line],texts=page.texts))
    return page


def _single_life_glyph(img):
    from recognition.scripts.arkinfo import _single_life_glyph as match
    return match(img)


def _recover_single_life(env, page, raw):
    if (env.mode != "live" or page.kind != PageKind.MAP or not page.hud
            or page.hud.life is not None or page.hud.life_max is not None
            or not hasattr(env.client, "post") or "目标生命值@" not in raw):
        return page
    caps = re.findall(r"(?<!\S)/([1-9]\d?)@(?:19\d|20\d),4\d\b", raw)
    if len(caps) != 1:
        return page
    try:
        from .source_ring import _shots
        if _single_life_glyph(next(_shots(env.client), None)):
            return replace(page, hud=replace(page.hud,life=1,life_max=int(caps[0])))
    except (ImportError, OSError, RuntimeError, ValueError):
        pass
    return page


def observe_and_classify(env: Env) -> tuple[Observation, Page]:
    start = time.perf_counter()
    meter = {}
    obs = _settled_observation(env, meter=meter)
    captured = time.perf_counter()
    parse = _try_import("parse")
    if env.classifier is not None:
        page = env.classifier(obs)
    elif parse is None or not hasattr(parse, "classify"):
        page = Page(kind=PageKind.UNKNOWN, scene=obs.see.scene, info=list(obs.see.info), texts=list(obs.see.texts),
                    widgets=dict(obs.see.widgets), payload=T.TextPage(lines=list(obs.see.info)),
                    unknown_reason="parse.classify not available")
    else:
        try:
            page = parse.classify(obs)
        except Exception as e:
            page = Page(kind=PageKind.UNKNOWN, scene=obs.see.scene, info=list(obs.see.info),
                        texts=list(obs.see.texts), widgets=dict(obs.see.widgets),
                        payload=T.TextPage(lines=list(obs.see.info)),
                        unknown_reason=f"classify crashed: {type(e).__name__}: {e}")
    if getattr(env,"state",None) is not None:
        page = _confirmed_recruit_skip(page, env.state)
        page = _recent_hire_intro(page, env.state)
        page = _recover_single_life(env, page, obs.see.raw)
    page = _opening_reclassify(page)                            # v0.2 opening: 收获培育成果 (gap #4)
    page = _v05_reclassify(page)                                # v0.5 live: 信息丢失 / OCR-only 难度页
    if not page.signature:
        page.signature = f"{page.kind.value}|" + "|".join(page.info[:3])[:200]
    env.last_obs, env.last_page = obs, page
    if hasattr(env, "read_times"):
        env.read_times.append({"capture_ocr_settle_ms": round((captured-start)*1000,1),
                               "captures": meter["captures"],
                               "poll_sleep_ms": round(meter["poll_sleep_ms"],1),
                               "parse_ms": round((time.perf_counter()-captured)*1000,1)})
        if meter.get("samples") == meter["captures"]:
            env.read_times[-1].update({key+"_ms":round(meter[key],2)
                                       for key in ("grab","ocr","info","widgets","scene","atlas") if key in meter})
    return obs, page


# ----------------------------------------------------------------------------------------------------------
# step
# ----------------------------------------------------------------------------------------------------------
_TERMINAL = ("handover", "stop", "done", "blocked", "error", "verify_fail")


def step(env: Env, *, _retry: bool = False) -> StepOutcome:
    step_started = time.perf_counter()
    st = env.state
    env.read_times = []
    n = st.step + 1
    # 1 observe + 2 classify
    try:
        obs, page = observe_and_classify(env)
        previous = getattr(env, "pending_transition", None)
        if previous is not None:
            for delay in (.10, .20, .40, .80, 1.2, 1.5):
                if page.kind != previous:
                    break
                time.sleep(_poll_gap(obs, delay))
                obs, page = observe_and_classify(env)
            if page.kind == previous:
                raise EngineError("确认后页面仍未切换，保留现场，不重复购买或招募")
            env.pending_transition = None
    except Exception as e:
        msg = f"observe failed: {type(e).__name__}: {e}"
        out = StepOutcome(step=n, kind="error", message=msg)
        _log(env, n, None, None, None, None, {"ok": False, "fail": msg}, None, [], "", out)
        return out
    observed_at = time.perf_counter()
    raw_rel = env.log.raw(n, page.kind.value, obs.see.raw or "\n".join(obs.see.info)) if env.log else ""
    reset_note = _opening_reset(env, page)                      # v0.2 opening: fresh state for a --new-run
    # Bind a model to the actual exploration after the opening reset, before any model call.
    conversation = None
    if env.mode=="live" and not env.dry_run and not env.validate and (
            os.environ.get("RHODES_LLM_MODE","rules")!="rules" or "_model_session" in st.flags):
        try:
            from guide import session_state
            new_binding = session_state.KEY not in st.flags
            conversation = session_state.bind(st)
            if new_binding:
                _save(env)
        except Exception as exc:
            return StepOutcome(step=n,kind="stop",page_kind=page.kind.value,message=f"无法续接模型会话。{exc}")
    ring_note = None
    memory_page = page
    if (env.mode == "live" and not env.dry_run and not env.validate
            and isinstance(page.payload, T.MapView) and page.hud and page.hud.utopia_present
            and page.hud.floor == st.floor and not getattr(S.cur_floor(st), "utopia_outline", None)):
        try:
            from bfpilot.source_ring import verify
            # The added evidence belongs to floor memory. The pre-tap guard
            # must compare the two unmodified OCR observations.
            memory_page = replace(page, payload=replace(page.payload))
            ring_note = verify(env.client, st, memory_page.payload)
        except Exception as exc:
            ring_note = f"触须未能核对，保留原识别流程 ({type(exc).__name__})"
    # 3 remember
    notes = S.observe(st, memory_page, n)
    if ring_note:
        notes.append(ring_note)
    if reset_note:
        notes.insert(0, reset_note)
    _bf = _try_import("battleflow")              # battle memo: stage of the last selected fight panel (gap #9)
    if _bf is not None:
        try:
            notes.extend(_bf.note_page(st, page, n) or [])
        except Exception as e:
            notes.append(f"battleflow.note_page: {type(e).__name__}: {e}")
    if page.kind == PageKind.UNKNOWN:
        st.flags["_unknown_streak"] = int(st.flags.get("_unknown_streak", 0) or 0) + 1
    else:
        st.flags["_unknown_streak"] = 0
    # 4 check
    ctx = make_ctx(env, page, n)
    verify_prev, forced = check_prev(env, page, n)
    # 5 decide
    ctx.llm_session = conversation
    ctx.llm_active = conversation is not None
    previous_turns = conversation["turns"] if conversation else 0
    if ctx.llm_active:
        try:
            from . import run_memory
            run_memory.on_observe(st,page,n,verify_prev)
        except Exception as exc:
            forced = stop(f"没能核对上一步的结果，暂停操作。{exc}",cites=["LLM"])
    if ctx.llm_active:
        from guide.decisions import step_times
        from . import agent_move
        agent_move.bind_order(env, ctx, page, forced is None and verify_prev.get("ok") is True)
        timings = {}
        token = step_times.set(timings)
    try:
        decision = forced if forced is not None else decide(env, page, ctx)
        if ctx.llm_active:
            try:
                from .llm_decision import review
                decision = review(env,page,ctx,decision)
            except Exception as exc:
                decision = stop(f"模型决策未完成，已暂停。{exc}",cites=["LLM"])
    finally:
        if ctx.llm_active:
            step_times.reset(token)
    if ctx.llm_active and "published" in timings:
        ctx.capture_to_request_ms = round((timings["published"]-step_started)*1000, 1)
        ctx.observed_to_request_ms = round((timings["published"]-observed_at)*1000, 1)
        if "received" in timings:
            ctx.request_wait_ms = round(timings["waiting"]*1000, 1)
            ctx.answer_received_at = timings["received"]
    decision = _cap_waits(st, page, decision)
    decision = _cap_oscillation(st, page, decision)
    # 6 vet
    verdict = safety.vet(decision, page, ctx, user_choice=env.user_choice, formation_picks=env.formation_picks,
                         new_run=env.new_run, actions_taken=env.invocation_actions)
    out: StepOutcome
    exec_info = None
    if not verdict.ok:
        msg = f"safety blocked ({verdict.rule}): {verdict.reason}"
        out = StepOutcome(step=n, kind="blocked", page_kind=page.kind.value, message=msg, decision=decision)
    elif decision.kind in (DecisionKind.STOP, DecisionKind.HANDOVER, DecisionKind.DONE):
        kind = {DecisionKind.STOP: "stop", DecisionKind.HANDOVER: "handover", DecisionKind.DONE: "done"}[decision.kind]
        if forced is not None and decision.reason == "verify_fail":
            kind = "verify_fail"
        msg = decision.question or decision.handover_text or decision.reason
        out = StepOutcome(step=n, kind=kind, page_kind=page.kind.value, message=msg or "", decision=decision)
    else:
        # 7 execute
        if conversation and conversation["turns"] != previous_turns:
            # A stop signal can interrupt the device call. Retain the proposal, never assume success.
            saving = time.perf_counter()
            _save(env)
            ctx.proposal_save_ms = round((time.perf_counter()-saving)*1000, 1)
        ready = time.perf_counter()
        ok_kind, res, msg, exec_info = execute(env, decision)
        received = getattr(ctx, "reply_received", None)
        if received is not None and exec_info and "prepare_ms" in exec_info:
            # The client still checks the target on-device before the actual tap.
            ctx.reply_to_dispatch_ms = round((ready-received)*1000 + exec_info["prepare_ms"], 1)
            if "dispatch_to_input_ms" in exec_info:
                ctx.reply_to_input_ms = round(ctx.reply_to_dispatch_ms + exec_info["dispatch_to_input_ms"], 1)
                if hasattr(ctx, "answer_received_at"):
                    ctx.answer_to_input_ms = round(ctx.reply_to_input_ms +
                                                    (received-ctx.answer_received_at)*1000, 1)
        if exec_info and "dispatch_to_input_ms" in exec_info:
            ctx.step_to_input_ms = round((ready-step_started)*1000 + exec_info.get("prepare_ms", 0.)
                                         + exec_info["dispatch_to_input_ms"], 1)
        if ok_kind == "verify_fail" and floor_title_wait_timed_out(page, decision, res):
            ok_kind = "wait"                    # no input was sent: the next step looks again (live 2026-11-27)
            msg = f"进入新层标题页 {msg} — 没自己进地图，下一步重新观察确认"
            notes.append("floor title: the pure wait timed out (no input sent); re-observe before the one tap")
        if decision.kind == DecisionKind.WAIT and ok_kind in ("acted", "dry"):
            ok_kind = "wait" if ok_kind == "acted" else "dry"
        out = StepOutcome(step=n, kind=ok_kind, page_kind=page.kind.value, message=msg, decision=decision, result=res)
    if (ctx.llm_active and out.kind == "acted" and decision.action and ctx.llm_session
            and getattr(ctx,"llm_reply", None) and getattr(ctx,"llm_map", None)
            and decision.action.kind == ActKind.OPEN_MOVE_PANEL):
        env.move_order = agent_move.load_order(ctx, page, ctx.llm_map, decision)
    elif (ctx.llm_active and getattr(ctx,"move_order",None) and not getattr(ctx,"llm_reply",None)
          and out.kind in ("acted", "wait") and decision.action
          and decision.action.kind in (ActKind.SET_MOVE_MODE, ActKind.CLOSE_PANEL, ActKind.WAIT,
                                       ActKind.OPEN_MOVE_PANEL, ActKind.SCROLL)):
        env.move_order = ctx.move_order
    # 8 record
    if out.kind == "guard_fail":
        S.apply(st, Decision(kind=DecisionKind.WAIT, reason=out.message, cites=["DESIGN §3.5"]),
                StepOutcome(step=n, kind="wait", page_kind=page.kind.value, message=out.message), n, page=page)
    else:
        S.apply(st, decision, out, n, page=page)
    if ctx.llm_active:
        try:
            run_memory.on_result(st,page,n,decision,out,getattr(ctx,"llm_reply",None))
        except Exception as exc:
            # The command may already have been sent. Persist state and stop rather than trying again.
            notes.append(f"本轮执行结果未能写入复盘。{exc}")
            out = StepOutcome(step=n,kind="stop",page_kind=page.kind.value,message=notes[-1],decision=decision)
    if page.kind == PageKind.TRIVIAL and isinstance(page.payload, T.TrivialPage) \
            and page.payload.kind == TrivialKind.RUN_SUMMARY and env.log is not None:
        try:
            notes.append("review draft: " + env.log.write_review(st))
        except OSError as e:
            notes.append(f"review draft failed: {e}")
    _save(env)
    _log(env, n, page, decision, verdict, exec_info, verify_prev, ctx, notes, raw_rel, out)
    if out.kind == "guard_fail":
        if not _retry:
            return step(env, _retry=True)
        out = StepOutcome(step=n, kind="verify_fail", page_kind=page.kind.value,
                          message="guard failed twice: " + out.message, decision=decision, result=out.result)
    return out


MAX_SAME_WAITS = 6          # identical WAITs on an unchanged page (e.g. 加载中 `ready 15`) before asking the user


def _cap_waits(st: RunState, page: Page, decision: Decision) -> Decision:
    """The loop detector (safety §10.9) skips WAITs, so a page that never changes (a stuck loading screen, a
    policy that keeps waiting) would be waited on until max_steps (600 × `ready 15`).  After MAX_SAME_WAITS
    identical waits on the same page signature → STOP (review fix 2026-11-10)."""
    a = decision.action
    if decision.kind != DecisionKind.WAIT or a is None or not page.signature:
        return decision
    if st.last_page_sig == page.signature and st.last_label == a.label and st.repeat_count >= MAX_SAME_WAITS - 1:
        return stop(f"页面一直没变化(已经等了 {st.repeat_count + 1} 次「{a.label}」): {page.kind.value} "
                    f"{(page.signature or '')[:80]}。请看一下画面。", reason="wait loop", cites=["H-07", "§10.9"],
                    policy=decision.policy or "engine.wait_cap")
    return decision


OSC_WINDOW = 8              # live 2026-11-11 (run 12): 售卖页签↔离开商店 and 上滑↔离开 looped 40+ times unnoticed


def _cap_oscillation(st: RunState, page: Page, decision: Decision) -> Decision:
    """§10.9 only catches one label repeated on one page.  Two actions alternating while nothing in the HUD changes
    (floor / AP / 锭 / hope / life) is the same kind of loop: after OSC_WINDOW such actions → STOP and ask."""
    a = decision.action
    if decision.kind != DecisionKind.ACT or a is None:
        return decision
    hud = [st.floor, st.ap, st.ingots, st.hope, st.life]
    hist = [h for h in (st.flags.get("_act_hist") or []) if isinstance(h, list) and len(h) == 2]
    hist = [h for h in hist if h[1] == hud][-(OSC_WINDOW - 1):]
    key = a.label
    if (a.kind == ActKind.CLOSE and isinstance(page.payload, T.PopupPage)
            and page.payload.kind == PopupKind.ITEM_DETAIL):
        # Several different awards can share one close button and the
        # same HUD. Use the item name, not the flickering description.
        name = re.split(r"[:：]", page.payload.text or "", maxsplit=1)[0].strip()
        if name and name != "?":
            key += " " + name[:30]
    labels = {h[0] for h in hist} | {key}
    if len(hist) >= OSC_WINDOW - 1 and len(labels) <= 2:
        st.flags["_act_hist"] = []
        return stop(f"同一页面上反复做「{'」/「'.join(sorted(labels))}」{len(hist) + 1} 次，状态没有任何变化，"
                    f"像是卡在循环里：{page.kind.value}。请看一下画面（识别不了的界面交给识图 session）。",
                    reason="oscillation", cites=["H-07", "§10.9"], policy=decision.policy or "engine.osc_cap")
    st.flags["_act_hist"] = (hist + [[key, hud]])[-(OSC_WINDOW * 2):]
    return decision


def _save(env: Env) -> None:
    if not env.save or not env.state_path:
        return
    if env.dry_run and env.mode == "live":
        return          # a live dry-run never changes the live state file
    S.save_state(env.state, env.state_path)


def _log(env: Env, n: int, page: Optional[Page], decision: Optional[Decision], verdict: Any, exec_info: Any,
         verify_prev: Any, ctx: Any, notes: list, raw_rel: str, out: StepOutcome) -> None:
    if env.log is None:
        return
    try:
        if out.result is not None and out.result.text:
            env.log.raw(n, page.kind.value if page else "error", "\n## exec\n" + out.result.text)
        entry = L.step_entry(n, env.mode, env.dry_run, page, decision, verdict, exec_info, verify_prev,
                             list(notes or []), raw_rel)
        if getattr(env, "read_times", None):
            entry["timing_ms"] = dict(reads=env.read_times,
                                      guide=getattr(ctx,"guide_ms",None),
                                      route_search=getattr(ctx,"route_search_ms",None))
            if getattr(decision, "script_from", None) is not None:
                entry["timing_ms"]["script_from"] = decision.script_from
            for name in ("proposal_save", "reply_to_dispatch", "reply_to_input", "capture_to_request",
                         "observed_to_request", "request_wait", "answer_to_input", "step_to_input"):
                duration = getattr(ctx, name + "_ms", None)
                if duration is not None:
                    entry["timing_ms"][name] = duration
        env.log.record(entry)
        status = out.kind if out.kind not in ("acted",) else "ok"
        if out.kind == "blocked":
            status = "BLOCKED " + out.message
        env.log.console(L.console_line(n, page, env.state, decision, status,
                                       (exec_info or {}).get("ms", 0) / 1000 if exec_info and exec_info.get("ms") else None))
        fp = (decision.memo or {}).get("flags.floor_plan") if decision is not None else None
        if isinstance(fp, dict) and fp.get("announce"):
            env.log.console("    " + str(fp["announce"]))          # R-F-91: the committed floor plan, printed once
    except Exception as e:  # logging must never break a step
        try:
            print(f"[log error] {type(e).__name__}: {e}")
        except Exception:
            pass


# ----------------------------------------------------------------------------------------------------------
# run loop, `do`, replay
# ----------------------------------------------------------------------------------------------------------
def run(env: Env, until: str = "battle", *, max_steps: Optional[int] = None) -> StepOutcome:
    st = env.state
    start_floor = st.floor
    acted = 0
    n_until = int(until) if str(until).isdigit() else None
    max_steps = max_steps or env.config.max_actions_per_run * 3
    prev_sig = None
    out = StepOutcome(step=st.step, kind="done", message="nothing to do")
    for _ in range(max_steps):
        out = step(env)
        if out.kind in _TERMINAL:
            return out
        if out.kind in ("acted", "dry"):
            acted += 1
        if until == "floor" and st.floor is not None and start_floor is not None and st.floor > start_floor \
                and out.page_kind == PageKind.MAP.value:
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message=f"reached floor {st.floor}", decision=out.decision)
        if n_until is not None and acted >= n_until:
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message=f"{acted} actions done", decision=out.decision)
        # per invocation (DESIGN §2: `run --until` stops after max_actions_per_run actions).  The persistent
        # counters['actions_this_run'] sums the whole 肉鸽 run (a full run needs ~350+ actions: rogue7 + rogue8
        # replays), so using it here blocked every live run for good after ~200 actions (review fix 2026-11-10).
        if env.invocation_actions >= env.config.max_actions_per_run:
            return StepOutcome(step=out.step, kind="limit", page_kind=out.page_kind,
                               message=f"max_actions_per_run={env.config.max_actions_per_run} reached "
                                       f"(this invocation)")
        sig = env.last_page.signature if env.last_page is not None else None
        if env.dry_run and sig is not None and sig == prev_sig:
            return StepOutcome(step=out.step, kind="until", page_kind=out.page_kind,
                               message="dry-run: the page does not change without input", decision=out.decision)
        prev_sig = sig
    return StepOutcome(step=out.step, kind="limit", page_kind=out.page_kind, message=f"{max_steps} steps")


def do_action(env: Env, text: str) -> StepOutcome:
    """Execute the unique action whose target/label contains `text` (the user chose it in chat).
    NEEDS_USER is allowed; FORBIDDEN is still blocked by safety.vet."""
    st = env.state
    n = st.step + 1
    try:
        obs, page = observe_and_classify(env)
    except Exception as e:
        return StepOutcome(step=n, kind="error", message=f"observe failed: {type(e).__name__}: {e}")
    raw_rel = env.log.raw(n, page.kind.value, obs.see.raw) if env.log else ""
    notes = S.observe(st, page, n)
    ctx = make_ctx(env, page, n)
    c = (text or "").replace(" ", "")
    cands = [a for a in page.actions if c and (c in a.target.replace(" ", "") or c in a.label.replace(" ", ""))]
    exact = [a for a in cands if a.target.replace(" ", "") == c or a.label.replace(" ", "") == c]
    if len(cands) > 1 and len(exact) == 1:
        cands = exact
    if len(cands) != 1:
        labels = [f"{a.label} [{a.safety.value}]" for a in (cands or page.actions)]
        decision = stop(f"`do {text}` 需要正好匹配一个动作，匹配到 {len(cands)} 个: {labels}", cites=["DESIGN §12"])
    else:
        decision = Decision(kind=DecisionKind.ACT, action=cands[0], reason=f"用户在聊天里选择了: {text}",
                            cites=["DESIGN §12", "§5.3"], policy="user.do")
        if page.kind == T.PageKind.EVENT:
            # BUG-ZS-01: the user's pick of a battle event option is the Q-10 OK → flags.event_battle_commit (user_ok),
            # so its forced follow-up page (鸭托邦 故意挑事 → 区区商人！) goes on without asking again
            try:
                from bfpilot import policy_events as _PE
                um = _PE.user_do_memo(page, cands[0], ctx)
            except Exception:                          # noqa: BLE001 - a memo never blocks the user's own action
                um = {}
            if um:
                decision.memo = {**(decision.memo or {}), **um}
                decision.cites = list(decision.cites) + ["BUG-ZS-01"]
    verdict = safety.vet(decision, page, ctx, user_choice=True, formation_picks=env.formation_picks,
                         new_run=env.new_run, actions_taken=env.invocation_actions)
    exec_info = None
    if not verdict.ok:
        out = StepOutcome(step=n, kind="blocked", page_kind=page.kind.value,
                          message=f"safety blocked ({verdict.rule}): {verdict.reason}", decision=decision)
    elif decision.kind == DecisionKind.STOP:
        out = StepOutcome(step=n, kind="stop", page_kind=page.kind.value, message=decision.question or "",
                          decision=decision)
    else:
        k, res, msg, exec_info = execute(env, decision)
        if k == "guard_fail":
            k = "verify_fail"
        out = StepOutcome(step=n, kind=k, page_kind=page.kind.value, message=msg, decision=decision, result=res)
    S.apply(st, decision, out, n, page=page)
    _save(env)
    _log(env, n, page, decision, verdict, exec_info, None, ctx, notes, raw_rel, out)
    return out


# ----------------------------------------------------------------------------------------------------------
# exit codes
# ----------------------------------------------------------------------------------------------------------
EXIT = {"done": 0, "until": 0, "acted": 0, "dry": 0, "wait": 0, "handover": 10, "battle_ready": 10, "stop": 2, "limit": 2,
        "blocked": 3, "error": 4, "verify_fail": 5, "usage": 64}


def result_outcome(kind: str) -> str:
    return {"acted": "until", "dry": "until", "wait": "until"}.get(kind, kind)


def exit_code(kind: str) -> int:
    return EXIT.get(kind, 2)

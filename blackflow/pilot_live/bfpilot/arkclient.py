"""bfpilot.arkclient - talking to arkd over HTTP (live / offline), plus fixture doubles (owner: implementer A).

DESIGN §3.1 (requests), §3.6 (offline daemon), §13.1 (FixtureArk / ScriptedArk), H-01 / H-08 / H-14.

    ArkClient("offline", port=17318, frame=F)   POST 'load F; see' / 'load F; expect …; tap …' (dry by ark)
    ArkClient("live", port=17317, live_flag=True)  only for `pilot.py --live` (the user's game).  Implementers
                                                 and tests never construct this.
    FixtureArk.from_file(path)                  no network; observe() serves the fixture's `see` section
    ScriptedArk([paths …])                      advances to the next fixture after each run()

Port rules (check_port): offline never uses 17317; live needs 17317 AND live_flag; anything else raises
PortRefused before a socket is opened.  Scripts are also screened by hard_check (no `rogue N`, `move`,
`choose`, `stop`, … ever; live `rogue` only after `dry`).  safety.scan_script (F) is the full whitelist; this is
the transport-level backstop.  Transport problems raise ArkError; nothing is retried.
"""
from __future__ import annotations

import os
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Optional, Union

from bfpilot import parse as P
from bfpilot import types as T
from bfpilot.types import ArkResult, Observation

DEFAULT_TIMEOUT = 120.0
SLOW_TIMEOUT = 150.0         # scout / mapscan (run 24 F5: ark #47 scout re-locates the player → >60 s timed out)
MAPSCAN_TIMEOUT = 300.0     # ambiguous fog can require a second pass over node panels
PING_TIMEOUT = 5.0


class ArkError(Exception):
    """Transport / daemon problem.  The engine reports it and exits 4; it never retries input blindly."""


class PortRefused(ArkError):
    """H-01: a port that this mode must never use."""


class ScriptRefused(ArkError):
    """The transport-level backstop refused a script (see hard_check)."""


def check_port(mode: str, port: Optional[int], live_flag: bool = False) -> None:
    """H-01 port rules.  Raises PortRefused; returns None when the combination is allowed."""
    if mode == "fixture":
        return
    if port is None:
        raise PortRefused(f"{mode}: no port given (never fall back to a default: it would be the live 17317)")
    if mode == "offline":
        if port == T.LIVE_PORT:
            raise PortRefused("offline mode refuses port 17317 (the user's live arkd)")
        return
    if mode == "live":
        if not live_flag:
            raise PortRefused("live mode needs the explicit --live flag")
        if port != T.LIVE_PORT:
            raise PortRefused(f"live mode is port {T.LIVE_PORT} only, got {port}")
        return
    raise PortRefused(f"unknown mode {mode!r}")


# ops that the pilot never sends, in any mode (DESIGN §3.1, §5.1 'Rejected').  safety.scan_script is stricter.
HARD_DENY = {"move", "choose", "stop", "reconnect", "text", "key", "goto", "open", "deploy", "retreat", "skill",
             "craft", "module", "battlemap", "waitcost", "waitkill", "stage", "mark", "sleep", "seek", "adb",
             "maa", "shell", "input",
             "pausedeploy",          # ark 11-10 19:10 (LIVE_RUN_GAPS #12): a deploy variant; battles are the user's
             # safety review v0.2: ops that tap or chain commands; safety.scan_script never allows them either
             "next", "if", "ifnot", "until", "while", "survey", "menu", "home"}


def statements(script: str) -> list[str]:
    """Same splitting as arkd.split_script (';' and newlines, '"' quotes kept, '#' comments dropped)."""
    cmds, cur, q = [], "", None
    for ch in script:
        if q:
            cur += ch
            if ch == q:
                q = None
        elif ch == '"':
            q = ch
            cur += ch
        elif ch in ";\n":
            cmds.append(cur)
            cur = ""
        else:
            cur += ch
    cmds.append(cur)
    return [c.strip() for c in cmds if c.strip() and not c.strip().startswith("#")]


# Text / template tap targets that are never sent, whatever the layers above decided (safety review v0.2,
# 2026-11-10): the user's hard rules H-02 (前瞻性投资), H-03 (直接耗尽行动力), H-04 (开始行动), H-05 (originite),
# R-F-69 (放弃本次探索).  Coordinate taps are screened by safety.py / postrun.vet_post (zones, provenance).
DENY_TAP_TEXT = re.compile(r"(?i)开始行动|开始突袭|直接耗尽|耗尽行动力|余额提取|确认提取|投资入口|前瞻性投资|确认投资|"
                           r"放弃本次探索|确认放弃|至纯源石|合成玉|提货券|"
                           # ark ALIASES / MAA nodes: @编队开始 = StartButton2 (开始行动), @肉鸽放弃(确认) = give up,
                           # formation edits and PRTS auto-deploy
                           r"编队开始|startbutton|快捷编队|编队清空|编队确认|quickformation|代理指挥|useprts|"
                           r"肉鸽放弃|abandon")
_COORD_ARG = re.compile(r"\d{1,4},\d{1,4}")
# tap target forms the pilot never writes: /regex/, :point, a|b alternatives, text+dx,dy offsets
_UNSAFE_TAP_FORM = re.compile(r"^/.*/$|^:|\||^.*\S\s*[+-]\d+,[+-]?\d+$")


NAV_GOTO = ["goto", "terminal"]          # the one `goto` the transport lets through (rognav, gap #36)


def hard_check(script: str, mode: str) -> None:
    """Transport backstop.  Raises ScriptRefused for scripts the pilot must never send."""
    seen_dry = mode == "offline"
    for st in statements(script):
        parts = st.split()
        op = parts[0].lower()
        if op in ("dry", "load"):
            seen_dry = True
            if op == "load" and mode != "offline":
                raise ScriptRefused("`load` is offline-only")
            continue
        if op == "goto" and [p.lower() for p in parts] == NAV_GOTO:
            # v0.5 (LIVE_RUN_GAPS #36): bfpilot.rognav's first step from a non-rogue page.  Exactly `goto terminal`;
            # safety.scan_script still rejects `goto` in every engine decision, so no policy can send it.
            continue
        if op in HARD_DENY:
            raise ScriptRefused(f"`{op}` is never sent by the pilot (DESIGN §3.1/§5.1)")
        if op in ("tap", "tap?") and len(parts) > 1:
            arg = st.split(None, 1)[1].strip()
            if not _COORD_ARG.fullmatch(arg):
                if DENY_TAP_TEXT.search(arg.replace(" ", "").lstrip("@")):
                    raise ScriptRefused(f"`{st}`: this text is never tapped by the pilot (H-02/H-03/H-04/H-05/R-F-69)")
                if _UNSAFE_TAP_FORM.search(arg):
                    raise ScriptRefused(f"`{st}`: regex / :point / a|b / offset tap targets are never sent")
        if op == "rogue":
            if len(parts) > 1:
                raise ScriptRefused("`rogue N` is never sent (gap 5: daemon-global menu)")
            if not seen_dry:
                raise ScriptRefused("live `rogue` auto-clicks pages: only `dry; rogue` is allowed")


def _strip_quiet(script: str) -> str:
    st = statements(script)
    while st and st[0].lower() == "quiet":
        st = st[1:]
    return "; ".join(st)


def _frame_arg(frame: str) -> str:
    f = frame.replace("\\", "/")
    return f'"{f}"' if " " in f else f


class ArkClient:
    """HTTP client of one arkd.  mode 'live' | 'offline'."""

    def __init__(self, mode: str = "offline", port: Optional[int] = None, *, live_flag: bool = False,
                 frame: Optional[str] = None, timeout: float = DEFAULT_TIMEOUT, host: str = "127.0.0.1"):
        if mode not in ("live", "offline"):
            raise PortRefused(f"ArkClient mode must be 'live' or 'offline', got {mode!r} (fixtures: FixtureArk)")
        if port is None and mode == "offline":
            port = T.OFFLINE_PORT
        check_port(mode, port, live_flag)
        self.mode, self.port, self.live_flag = mode, port, live_flag
        self.frame = frame
        self.timeout = timeout
        self.host = host
        self.sent: list[str] = []
        self._meter = threading.local()
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # = curl --noproxy '*'

    # -- transport --------------------------------------------------------------------------------------
    def _url(self, path: str) -> str:
        return f"http://{self.host}:{self.port}{path}"

    def ping(self) -> bool:
        try:
            with self._opener.open(self._url("/ping"), timeout=PING_TIMEOUT) as r:
                return r.read().decode("utf-8", "replace").strip() == "ready"
        except (urllib.error.URLError, OSError, ValueError):
            return False

    def post(self, script: str, timeout: Optional[float] = None) -> str:
        """POST one script (after hard_check).  Returns the raw response text."""
        check_port(self.mode, self.port, self.live_flag)
        hard_check(script, self.mode)
        req = urllib.request.Request(self._url("/run"), data=script.encode("utf-8"), method="POST",
                                     headers={"Content-Type": "text/plain; charset=utf-8"})
        self.sent.append(script)
        measure = self.mode == "live" and self.host in ("127.0.0.1", "localhost")
        if measure:
            req.add_header("X-Rhodes-Measure", "1")
        self._meter.first = None
        self._meter.read_ms = None
        before = time.perf_counter_ns()
        # Offer the terminal ready frame only to this caller's immediately
        # following observation. Older recognition services ignore the header.
        previous = getattr(self._meter, "next_frame", None)
        self._meter.next_frame = None
        offer = measure and (script == "quiet; parts" or
                             (script.startswith("quiet; ") and re.search(r"; ready [1-9]\d*$", script)))
        if offer:
            req.add_header("X-Rhodes-Frame", str(before))
        elif measure and script == "see" and previous:
            req.add_header("X-Rhodes-Frame", previous)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as r:
                text = r.read().decode("utf-8", "replace")
                if offer:
                    self._meter.next_frame = str(before)
                if measure:
                    if script == "see":
                        timing = (getattr(r, "headers", None) or {}).get("X-Rhodes-Read-Us")
                        if isinstance(timing,str) and re.fullmatch(r"[0-9]{1,8}(?:,[0-9]{1,8}){5}",timing):
                            parts = ("grab","ocr","info","widgets","scene","atlas")
                            self._meter.read_ms = {k:int(v)/1000 for k,v in zip(parts,timing.split(","))}
                    # Same-host monotonic clock. Old daemons simply omit this
                    # optional header. A timing sample cannot change the reply.
                    raw = (getattr(r, "headers", None) or {}).get("X-Rhodes-Input-Ns")
                    if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,20}", raw):
                        ns = int(raw)
                        if before <= ns <= time.perf_counter_ns():
                            self._meter.first = ns/1e9
                return text
        except urllib.error.HTTPError as ex:
            body = ex.read().decode("utf-8", "replace") if ex.fp else ""
            raise ArkError(f"arkd HTTP {ex.code}: {body.strip()[:200]}") from ex
        except (urllib.error.URLError, OSError) as ex:
            raise ArkError(f"arkd unreachable on port {self.port}: {ex}") from ex

    def post_replay(self, script: str, timeout: Optional[float] = None) -> str:
        """User-approved auto-replay only (bfpilot.autoreplay, user 2026-11-11 ~20:00): live port only; the script
        is screened by autoreplay.replay_check (deployat / skill / retreat / battlestate …, taps only on ⏸ or
        开始行动) instead of hard_check's battle denials.  Nothing else in the pilot calls this."""
        from bfpilot import autoreplay as AR
        if self.mode != "live":
            raise ScriptRefused("auto-replay input is live-only")
        check_port(self.mode, self.port, self.live_flag)
        try:
            AR.replay_check(script)
        except AR.ReplayRefused as ex:
            raise ScriptRefused(f"auto-replay: {ex}") from ex
        req = urllib.request.Request(self._url("/run"), data=script.encode("utf-8"), method="POST",
                                     headers={"Content-Type": "text/plain; charset=utf-8"})
        self.sent.append(script)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as ex:
            body = ex.read().decode("utf-8", "replace") if ex.fp else ""
            raise ArkError(f"arkd HTTP {ex.code}: {body.strip()[:200]}") from ex
        except (urllib.error.URLError, OSError) as ex:
            raise ArkError(f"arkd unreachable on port {self.port}: {ex}") from ex

    # -- requests (DESIGN §3.1) -----------------------------------------------------------------------------
    def compose(self, script: str, *, validate: bool = False) -> str:
        """What is actually POSTed for an action script (the engine already added quiet/guards/settle)."""
        if self.mode == "offline":
            if not self.frame:
                raise ArkError("offline mode needs a frame (load <frame>; …)")
            return f"load {_frame_arg(self.frame)}; " + _strip_quiet(script)
        if validate:
            return "dry; " + _strip_quiet(script)
        return script

    def observe_script(self) -> str:
        if self.mode == "offline":
            if not self.frame:
                raise ArkError("offline mode needs a frame (load <frame>; see)")
            return f"load {_frame_arg(self.frame)}; see"
        return "see"

    def observe(self) -> Observation:
        t0 = time.time()
        text = self.post(self.observe_script())
        sd = P.parse_see(text)
        if sd.scene == "unknown" and "# scene=" not in text:
            raise ArkError(f"no screen dump in the `see` reply: {text.strip()[:200]}")
        return Observation(see=sd, source=self.mode, frame=self.frame, t=t0,
                           ms=sd.ms if sd.ms is not None else int((time.time() - t0) * 1000),
                           read_ms=getattr(self._meter, "read_ms", None))

    def run(self, script: str, *, validate: bool = False, timeout: Optional[float] = None) -> ArkResult:
        full = self.compose(script, validate=validate)
        self._meter.first = None
        text = self.post(full, timeout)
        res = P.parse_exec(text, full, self.port or 0)
        res.offline = res.offline or self.mode == "offline"
        if self.mode == "live" and not res.offline and not validate:
            res.first_input_at = self._meter.first
        return res

    def scout(self, n: int = 12) -> ArkResult:
        return self.run(f"quiet; scout n={int(n)}", timeout=SLOW_TIMEOUT)

    def mapscan(self) -> ArkResult:
        return self.run("mapscan", timeout=MAPSCAN_TIMEOUT)

    def set_frame(self, frame: Optional[str]) -> None:
        self.frame = frame


# --------------------------------------------------------------------------------------------------------------
# fixture doubles (no network at all)
# --------------------------------------------------------------------------------------------------------------
def read_fixture(path: str) -> tuple[str, Optional[str], str]:
    """fixtures/*.txt -> (frame path, rogue section or None, see section)."""
    with open(path, encoding="utf-8") as f:
        return P.split_fixture(f.read())


class FixtureArk:
    """Serves one fixture's `see` section as the observation.  run() records the script and returns ok."""

    mode = "fixture"
    port: Optional[int] = None

    def __init__(self, see_text: str, rogue_text: Optional[str] = None, frame: Optional[str] = None,
                 path: Optional[str] = None):
        self.see_text, self.rogue_text, self.frame, self.path = see_text, rogue_text, frame, path
        self.sent: list[str] = []

    @classmethod
    def from_file(cls, path: str) -> "FixtureArk":
        frame, rogue, see = read_fixture(path)
        return cls(see, rogue, frame, path)

    def ping(self) -> bool:
        return True

    def observe(self) -> Observation:
        sd = P.parse_see(self.see_text)
        rd = P.parse_rogue(self.rogue_text) if self.rogue_text else None
        return Observation(see=sd, rogue=rd, source="fixture", frame=self.frame, t=time.time(), ms=sd.ms or 0)

    def compose(self, script: str, *, validate: bool = False) -> str:
        return script

    def run(self, script: str, *, validate: bool = False, timeout: Optional[float] = None) -> ArkResult:
        hard_check(script, "offline")
        self.sent.append(script)
        return ArkResult(script=script, port=0, text="", ok=True, offline=True)

    def scout(self, n: int = 12) -> ArkResult:
        return self.run(f"quiet; scout n={int(n)}")

    def mapscan(self) -> ArkResult:
        return self.run("mapscan")

    def set_frame(self, frame: Optional[str]) -> None:
        pass


class ScriptedArk:
    """A sequence of fixtures: observe() serves the current one, every run() advances to the next.

    results: optional {run index (0-based): raw exec text} to simulate FAIL / scout / mapscan replies; the text
    is parsed with parse.parse_exec.  observe() after the last fixture raises ArkError('script exhausted')."""

    mode = "fixture"
    port: Optional[int] = None

    def __init__(self, items: list[Union[str, FixtureArk]], results: Optional[dict[int, str]] = None):
        self.items = [it if isinstance(it, FixtureArk) else FixtureArk.from_file(it) for it in items]
        self.results = dict(results or {})
        self.index = 0
        self.sent: list[str] = []
        self.observed = 0

    @property
    def current(self) -> FixtureArk:
        if self.index >= len(self.items):
            raise ArkError("script exhausted: no more fixtures")
        return self.items[self.index]

    @property
    def frame(self) -> Optional[str]:
        return self.items[self.index].frame if self.index < len(self.items) else None

    def ping(self) -> bool:
        return True

    def observe(self) -> Observation:
        obs = self.current.observe()
        self.observed += 1
        return obs

    def compose(self, script: str, *, validate: bool = False) -> str:
        return script

    def run(self, script: str, *, validate: bool = False, timeout: Optional[float] = None) -> ArkResult:
        hard_check(script, "offline")
        k = len(self.sent)
        self.sent.append(script)
        self.index += 1
        if k in self.results:
            return P.parse_exec(self.results[k], script, 0)
        return ArkResult(script=script, port=0, text="", ok=True, offline=True)

    def scout(self, n: int = 12) -> ArkResult:
        return self.run(f"quiet; scout n={int(n)}")

    def mapscan(self) -> ArkResult:
        return self.run("mapscan")

    def set_frame(self, frame: Optional[str]) -> None:
        pass


def fixture_paths(directory: str = T.FIXTURE_DIR) -> list[str]:
    return sorted(os.path.join(directory, f) for f in os.listdir(directory) if f.endswith(".txt"))


def make_client(mode: str, *, port: Optional[int] = None, live_flag: bool = False, frame: Optional[str] = None,
                fixture: Optional[str] = None):
    """Factory for pilot.py (F): 'live' | 'offline' | 'fixture'."""
    if mode == "fixture":
        if not fixture:
            raise ArkError("fixture mode needs a fixture path")
        return FixtureArk.from_file(fixture)
    return ArkClient(mode, port, live_flag=live_flag, frame=frame)

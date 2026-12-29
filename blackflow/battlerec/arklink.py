"""Read-only link to arkd (stdlib urllib).  Never spawns a daemon, never sends input.

The ONLY code path that sends anything to arkd is ArkReader._post(); it re-screens the exact request body
immediately before the socket write.  screen() is an allowlist of whole statements (regex fullmatch), not a list
of first words:
    see | cards | stage | shot | battlemap [<stage name>]          (live and offline)
    load <frame path>                                             (offline daemon only, first statement only)
Anything else is refused before a request exists: tap/swipe/drag/deploy/skill/retreat/pause/speed/key/text/
rogue/goto/next/mark/reconnect/`stage <name>`/`see <roi>`/`json`/`stop`/`retry`/quotes/comments/empty statements.

    ArkReader.live_reader()     -> http://127.0.0.1:17317 (the user's arkd; only reads)
    ArkReader.offline(17321)    -> isolated offline daemon (offline_arkd.py); refuses 17317-17319

Hang safety: one request in flight per reader (client-side lock, so the facing thread never queues extra work
in arkd), a socket timeout on every request, and every transport failure (refused, reset, timeout, HTTP 5xx,
malformed reply) becomes ConnectionError so the caller can back off; nothing here retries in a tight loop.
"""
import http.client
import re
import threading
import time
import urllib.error
import urllib.request

LIVE_PORT = 17317
OTHER_SESSION_PORTS = (17318, 17319)
HOST = "127.0.0.1"

_NAME = r"[^\s;\"'#|&<>`$\\]{1,40}"                    # a stage name token: no separators, quotes or shell chars
READ_STATEMENTS = (
    re.compile(r"see"),
    re.compile(r"cards"),
    re.compile(r"stage"),                              # bare query only; `stage <name>` writes ark's stage memory
    re.compile(r"shot"),
    re.compile(r"battlemap(?: %s)?" % _NAME),
)
LOAD_STATEMENT = re.compile(r"load [^;\"\n\r#]{1,400}\.(?:jpg|jpeg|png)", re.I)
READ_OPS = {"see", "cards", "battlemap", "stage", "shot"}   # informational (tests); screen() is the enforcement


class ArkRefused(Exception):
    pass


def statements(script):
    """split like arkd's split_script (';' and newlines outside double quotes), but keep empty / comment
    statements so screen() can refuse them."""
    out, cur, q = [], "", None
    for ch in script:
        if q:
            cur += ch
            if ch == q:
                q = None
        elif ch == '"':
            q = ch
            cur += ch
        elif ch in ";\n":
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    out.append(cur.strip())
    return out


def screen(script, allow_load=False):
    """raise ArkRefused unless every statement is an allowlisted read (H: the recorder is strictly read-only).
    allow_load: offline daemon only; then the FIRST statement must be `load <frame>` and the rest reads."""
    if not isinstance(script, str) or not script.strip():
        raise ArkRefused("empty request (arkd would run its default)")
    if any(c in script for c in '"\r\x00'):
        raise ArkRefused("quotes / control characters are not used by the recorder")
    if script.strip().lower() in ("stop", "retry"):
        raise ArkRefused("daemon control word")
    parts = statements(script)
    for i, s in enumerate(parts):
        if not s:
            raise ArkRefused("empty statement in %r" % script)
        if allow_load and i == 0 and LOAD_STATEMENT.fullmatch(s):
            continue
        if not any(rx.fullmatch(s) for rx in READ_STATEMENTS):
            raise ArkRefused("not an allowlisted read: %r" % s)
    if allow_load and (len(parts) < 2 or not LOAD_STATEMENT.fullmatch(parts[0])):
        raise ArkRefused("offline request must be `load <frame>; <read>`")
    return True


class ArkReader:
    def __init__(self, port, live, timeout=20.0):
        if live and port != LIVE_PORT:
            raise ArkRefused("live mode is port 17317 only")
        if not live and port in (LIVE_PORT,) + OTHER_SESSION_PORTS:
            raise ArkRefused("offline mode refuses 17317-17319 (live / other sessions)")
        self.port, self.live, self.timeout = port, live, float(timeout)
        self.frame = None                     # offline: the frame to `load` before each command
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self._lock = threading.Lock()         # one request in flight from this process
        self._tl = threading.local()
        self.requests = 0

    @property
    def last_ms(self):
        """latency of the calling thread's last request (thread-local: the facing thread does not skew the
        main loop's backoff)."""
        return getattr(self._tl, "ms", 0.0)

    @classmethod
    def live_reader(cls):
        return cls(LIVE_PORT, True)

    @classmethod
    def offline(cls, port=17321):
        return cls(port, False)

    def ping(self):
        """GET /ping (arkd answers its status for any GET; no command is run)."""
        try:
            with self.opener.open("http://%s:%d/ping" % (HOST, self.port), timeout=2) as r:
                return r.read(200).decode("utf-8", "replace").strip()
        except (OSError, http.client.HTTPException, ValueError) as ex:
            return "down: %s" % ex

    def _post(self, body):
        screen(body, allow_load=not self.live)          # last check, on the exact bytes that will be sent
        data = body.encode("utf-8")
        req = urllib.request.Request("http://%s:%d/run" % (HOST, self.port), data=data, method="POST")
        with self._lock:
            t = time.perf_counter()
            try:
                with self.opener.open(req, timeout=self.timeout) as r:
                    out = r.read(4 << 20).decode("utf-8", "replace")
            except (OSError, http.client.HTTPException, ValueError) as ex:   # URLError, timeout, reset, 5xx
                self._tl.ms = 1000 * (time.perf_counter() - t)
                raise ConnectionError("arkd on port %d: %s: %s (the recorder never starts or restarts it)"
                                      % (self.port, type(ex).__name__, ex))
            self._tl.ms = 1000 * (time.perf_counter() - t)
            self.requests += 1
        return out

    def run(self, cmd):
        screen(cmd)
        if self.live:
            return self._post(cmd)
        if not self.frame:
            raise ArkRefused("offline reader needs .frame set")
        return self._post("load %s; %s" % (self.frame, cmd))

    def see(self):
        return self.run("see")

    def cards(self):
        return self.run("cards")

    def battlemap(self, name=None):
        if name and not re.fullmatch(_NAME, name):
            raise ArkRefused("bad stage name")
        return self.run("battlemap %s" % name if name else "battlemap")

    def stage(self):
        return self.run("stage")

    def shot(self):
        out = self.run("shot")
        m = re.search(r"shot ([^\r\n]+?\.jpg)(?=[ \t]+\(|[ \t]*\r?$)", out, re.M | re.I)
        return m.group(1) if m else None

    # v2 frame capture: `cards; shot` / `see; shot` in ONE request.  arkd sets `dirty` once at the start of a
    # request, `cards`/`see` capture the screen, and `shot` reuses that frame (e.frame), so the jpg is exactly the
    # frame the text was read from.  Both statements are allowlisted reads; nothing else is added.
    def cards_shot(self):
        out = self.run("cards; shot")
        return out, shot_path(out)

    def see_shot(self):
        out = self.run("see; shot")
        return out, shot_path(out)


def shot_path(text):
    m = re.search(r"^shot ([^\r\n]+?\.(?:jpg|png))(?=[ \t]+\(|[ \t]*\r?$)", text or "", re.M | re.I)
    return m.group(1) if m else None

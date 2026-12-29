"""arktouch — the user's own touches as a second witness for what happened in a battle (user 2026-11-13: 「能不能根据
是否点干员，然后点技能那个相应区域辅助综合判断是否开技能」).

Read-only.  `adb shell getevent -lt <touchscreen>` streams the emulator's touch device; nothing is ever sent to the
game.  Only a real finger / the user's mouse shows up there: input injected by scripts (MAA, `adb shell input`, ark's
own taps) goes in above the kernel and is invisible here — so a touch seen here is the user's.

    gesture   {"n", "t0", "t1", "x0", "y0", "x1", "y1", "move"}        1280x720 screen points, wall time
    press     {"t", "tile", "name", "t_sel", "xy", "used", ...}         "tapped a unit, then tapped its skill button"

What a tap means is decided by a small automaton, helped by the HUD buttons when the built-in timer has watched the
moment (speed button greyed + pause button lit = a field unit is selected):
    nothing selected : a tap on a unit's tile selects it           (camera moves, the panel opens)
    a unit selected  : a tap in SKILL_RECT   = the skill button     -> a press
                       a tap near RETREAT_XY = the retreat button
                       a tap anywhere else   = the panel closes
A press alone is not a skill: the button does nothing while the skill is not ready.  arkbattle puts the press together
with the SP bar (see field_units / _press_settle).
"""
import json
import math
import re
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

HOME = Path.home() / ".arkfast"
CALIB = HOME / "touch_calib.json"
W, H = 1280, 720
# a selected unit is moved to a fixed spot: the retreat ✕ sits at ~613,204, the skill icon at ~835,408 with the
# "READY" / "12/50" bar under it at ~849,473 (run 7: 15 skill presses landed in x 806-870, y 380-439)
SKILL_RECT = (755, 335, 925, 505)
RETREAT_XY, RETREAT_R = (613, 204), 55
TAP_MOVE = 25                    # a finger that travelled less than this is a tap
UNIT_R = 62                      # a tap this close to a unit's tile point is a tap on the unit
BAR_Y = 585                      # the deploy bar
LINE = re.compile(r"\[\s*(\d+\.\d+)\]\s+(EV_\w+)\s+(\S+)\s+(\S+)")


def _gesture(n, pts):
    (t0, x0, y0), (t1, x1, y1) = pts[0], pts[-1]
    far = max(math.hypot(x - x0, y - y0) for _, x, y in pts)
    return {"n": n, "t0": round(t0, 3), "t1": round(t1, 3), "x0": round(x0), "y0": round(y0), "x1": round(x1), "y1": round(y1),
            "move": round(far)}


class Decoder:
    """getevent -lt lines -> gestures.  to_screen(raw x, raw y) -> 1280x720; clock(kernel seconds) -> wall time."""

    def __init__(self, to_screen, clock, emit):
        self.to_screen, self.clock, self.emit = to_screen, clock, emit
        self.slot, self.slots, self.active, self.n, self.last_id = 0, {}, {}, 0, 0

    def feed(self, line):
        m = LINE.search(line)
        if not m:
            return None
        kt, typ, code, val = float(m.group(1)), m.group(2), m.group(3), m.group(4)
        s = self.slots.setdefault(self.slot, {"id": None, "x": None, "y": None})
        if typ == "EV_ABS":
            v = int(val, 16) if re.fullmatch(r"[0-9a-fA-F]+", val) else None
            if code == "ABS_MT_SLOT" and v is not None:
                self.slot = v
            elif code == "ABS_MT_TRACKING_ID":
                s["id"] = None if val.lower() == "ffffffff" else v
            elif code == "ABS_MT_POSITION_X" and v is not None:
                s["x"] = v
            elif code == "ABS_MT_POSITION_Y" and v is not None:
                s["y"] = v
        elif typ == "EV_SYN" and code == "SYN_REPORT":
            t = self.clock(kt)
            for k, sv in list(self.slots.items()):
                if sv["id"] is not None and sv["x"] is not None and sv["y"] is not None:
                    x, y = self.to_screen(sv["x"], sv["y"])
                    if k not in self.active:
                        self.active[k] = [(t, x, y)]
                    elif self.active[k][-1][1:] != (x, y):
                        self.active[k].append((t, x, y))
                elif sv["id"] is None and k in self.active:
                    pts = self.active.pop(k)
                    pts.append((t, pts[-1][1], pts[-1][2]))
                    self.n += 1
                    self.last_id = max(self.last_id + 1, int(round(t * 1000)))   # grows across reader restarts
                    self.emit(_gesture(self.last_id, pts))
                    sv["x"] = sv["y"] = None
        return kt


def screen_map(maxx=899, maxy=1599, rot=90):
    """MuMu: a portrait touch device (0-899 x 0-1599) under a display rotated 90: x = raw_y, y = max_x - raw_x."""
    sx, sy = W / (maxy + 1.0), H / (maxx + 1.0)
    if rot == 90:
        return lambda rx, ry: (ry * sx, (maxx - rx) * sy)
    return lambda rx, ry: ((maxy - ry) * sx, rx * sy)


def parse_jsonl(path):
    """The gestures arkd keeps in ~/.arkfast/touch_log/YYYYMMDD.jsonl -> gestures for offline frames: their times
    (epoch seconds) become seconds of the local day, the clock the recorder's frame names use."""
    out = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                g = json.loads(line)
            except ValueError:
                continue
            if not all(k in g for k in ("t0", "t1", "x0", "y0", "x1", "y1")):
                continue
            if not all(-50 <= g[k] <= W + 50 for k in ("x0", "x1")) or not all(-50 <= g[k] <= H + 50 for k in ("y0", "y1")):
                continue
            for k in ("t0", "t1"):
                if g[k] > 1e6:
                    lt = time.localtime(g[k])
                    g[k] = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec + (g[k] % 1.0)
            g.setdefault("move", round(math.hypot(g["x1"] - g["x0"], g["y1"] - g["y0"])))
            g.setdefault("n", len(out) + 1)
            out.append(g)
    return out


def card_drops(e, since, side_tile=None, until=None):
    """Where the user let go of the cards carried from the deploy bar between wall times `since` and `until`:
    [{"t", "x", "y", "tile"}] (tile = the side-view tile under the point, None when it cannot be told).
    (`until`: a replayed log holds the whole evening — what comes after the frame in hand has not happened yet.)"""
    out = []
    for g in gestures(e):
        if g["t1"] < since or (until is not None and g["t1"] > until + 0.05) or kind_of(g) != "drag"                 or not (g["y0"] >= BAR_Y - 5 and g["y1"] < BAR_Y - 30):
            continue
        tile = None
        if side_tile is not None:
            try:
                tile = side_tile(g["x1"], g["y1"])
            except Exception:
                tile = None
        out.append({"t": g["t1"], "x": g["x1"], "y": g["y1"], "tile": tile})
    return out


def parse_log(path, offset):
    """A saved getevent log -> gestures; wall time = kernel time + offset (offline tests)."""
    out = []
    dec = Decoder(screen_map(), lambda kt: kt + offset, out.append)
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            dec.feed(line)
    return out


# ---------------------------------------------------------------------------------------------------------------
class Reader(threading.Thread):
    """The live stream.  Starts `adb shell getevent -lt`, keeps the last 600 gestures in `self.g`."""

    def __init__(self, adb, addr):
        super().__init__(daemon=True)
        self.adb, self.addr = adb, addr
        self.g = deque(maxlen=600)
        self.status = "starting"
        self.dev = None
        self.offset = None                              # host time - kernel time (smallest seen = least delay)
        self.proc = None
        self.alive = True
        self.lines = 0
        self.count = 0
        self.t_start = time.time()

    def _find(self):
        out = subprocess.run([self.adb, "-s", self.addr, "shell", "getevent", "-pl"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=20, creationflags=_NOWIN).stdout
        best = None
        for block in re.split(r"(?=add device \d+:)", out):
            m = re.search(r"add device \d+:\s*(\S+)", block)
            mx = re.search(r"ABS_MT_POSITION_X\s*:.*?max (\d+)", block)
            my = re.search(r"ABS_MT_POSITION_Y\s*:.*?max (\d+)", block)
            if m and mx and my:
                score = 1 if "touch" in block.lower() else 0
                if best is None or score > best[0]:
                    best = (score, m.group(1), int(mx.group(1)), int(my.group(1)))
        return best

    def _clock(self, kt):
        now = time.time()
        self.offset = now - kt if self.offset is None else min(self.offset, now - kt)
        return kt + self.offset

    def run(self):
        try:
            best = self._find()
            if not best:
                self.status = "没找到触摸屏设备 (getevent -pl 里没有 ABS_MT_POSITION_X)"
                return
            _, self.dev, maxx, maxy = best
            rot = 90
            try:
                c = json.loads(CALIB.read_text(encoding="utf-8"))
                if c.get("maxx") == maxx and c.get("maxy") == maxy and c.get("rot") in (90, 270):
                    rot = c["rot"]
            except Exception:
                pass
            def emit(g):
                if not (-50 <= g["x0"] <= W + 50 and -50 <= g["x1"] <= W + 50 and -50 <= g["y0"] <= H + 50 and -50 <= g["y1"] <= H + 50):
                    return                                # a coordinate off the screen: a decoder glitch, not a touch
                try:                                      # every gesture also goes to disk (an arkd restart loses the buffer)
                    d = HOME / "touch_log"
                    d.mkdir(exist_ok=True)
                    with open(d / (time.strftime("%Y%m%d", time.localtime(g["t0"])) + ".jsonl"), "a", encoding="utf-8") as fh:
                        fh.write(json.dumps(g) + "\n")
                except Exception:
                    pass
                self.count += 1
                self.g.append(g)

            dec = Decoder(screen_map(maxx, maxy, rot), self._clock, emit)
            _kill_stale()
            self.proc = subprocess.Popen([self.adb, "-s", self.addr, "shell", "getevent", "-lt", self.dev],
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                                         encoding="utf-8", errors="replace", bufsize=1, creationflags=_NOWIN)
            self.status = "on"
            try:
                PIDFILE.write_text(str(self.proc.pid), encoding="utf-8")
                import atexit
                atexit.register(self.stop)
            except Exception:
                pass
            for line in self.proc.stdout:
                self.lines += 1
                dec.feed(line)
                if not self.alive:
                    break
            self.status = "getevent 结束了" if self.alive else "stopped"
        except Exception as ex:
            self.status = f"出错: {type(ex).__name__}: {ex}"

    def stop(self):
        self.alive = False
        try:
            if self.proc:
                self.proc.kill()
        except Exception:
            pass


_NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PIDFILE = HOME / "touch_reader.pid"


def _kill_stale():
    """An `adb shell getevent` left behind by a daemon that was killed: stop it before starting another one."""
    try:
        pid = int(PIDFILE.read_text(encoding="utf-8").strip())
    except Exception:
        return
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             timeout=10, creationflags=_NOWIN).stdout
        if "adb" in out.lower():
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10, creationflags=_NOWIN)
    except Exception:
        pass
    try:
        PIDFILE.unlink()
    except Exception:
        pass


def ensure(e, cfg=None):
    """Start the live reader if it is not running (never for an offline engine).  -> the reader or None."""
    if getattr(e, "frozen", None) is not None or getattr(e, "touch_off", False):
        return getattr(e, "touch_reader", None)
    rd = getattr(e, "touch_reader", None)
    if rd is not None and rd.is_alive():
        return rd
    if rd is not None and time.time() - rd.t_start < 30:
        return rd                                         # it just failed: not again right away
    cfg = cfg or getattr(e, "cfg", None) or {}
    adb, addr = cfg.get("adb"), cfg.get("address")
    if not adb or not addr:
        return None
    rd = Reader(adb, addr)
    e.touch_reader = rd
    rd.start()
    return rd


def gestures(e):
    """The gestures to interpret for the frame being read: the loaded log for an offline frame, else the live ones."""
    if getattr(e, "frozen", None) is not None:
        return getattr(e, "touch_log", None) or []
    rd = getattr(e, "touch_reader", None)
    return list(rd.g) if rd is not None else []


def status(e):
    if getattr(e, "frozen", None) is not None:
        g = getattr(e, "touch_log", None)
        return {"on": bool(g), "src": "离线记录", "n": len(g or [])}
    rd = getattr(e, "touch_reader", None)
    if rd is None:
        return {"on": False, "src": None, "n": 0}
    last = rd.g[-1] if rd.g else None
    return {"on": rd.status == "on", "src": rd.status, "dev": rd.dev, "n": rd.count,
            "last_t": last["t1"] if last else None}


# ---------------------------------------------------------------------------------------------------------------
def _in_rect(x, y, r):
    return r[0] <= x <= r[2] and r[1] <= y <= r[3]


def kind_of(g):
    return "tap" if g["move"] < TAP_MOVE else "drag"


DRAG_MIN, DRAG_RATIO = 40, 1.4       # a direction swipe: this long on its main axis, this much longer than across it
DROP_NEAR, DROP_WAIT = 120, 25.0      # it starts this close to where the card was let go, at most this long after


def drag_dir(dx, dy):
    """上 / 下 / 左 / 右 for a swipe, None when it is too short or too diagonal to tell (screen up = map up)."""
    big, small = max(abs(dx), abs(dy)), min(abs(dx), abs(dy))
    if big < DRAG_MIN or big < DRAG_RATIO * small:
        return None
    if abs(dx) > abs(dy):
        return "右" if dx > 0 else "左"
    return "下" if dy > 0 else "上"


def interpret(e, tr, m, now, tile_xy, sel_at=None, side_tile=None):
    """Consume the gestures up to `now` that this battle's tracker has not seen yet.  New skill presses go to
    tr["press"]; tr["touch"] keeps the automaton.  tile_xy(m, r, c) -> screen point in the normal view;
    sel_at(t) -> True / False / None: was a field unit selected at wall time t, by the HUD buttons."""
    gs = gestures(e)
    tc = tr.setdefault("touch", {"n": None, "sel": None, "seen": 0})
    press = tr.setdefault("press", [])
    if tc["n"] is None:
        # the first read of this battle: only what happened in the last few seconds belongs to it — taps of the
        # last 4 s, and the deploy swipes of the last 25 s (the first unit is often placed before the first read)
        old = [g["n"] for g in gs if g["t1"] < now - 25.0]
        tc["n"] = max(old) if old else 0
        tc["t_first"] = now
    if not gs:
        return press
    units = {t: tile_xy(m, t[0], t[1]) for t in (tr.get("tiles") or {})} if m is not None else {}
    log = tc.setdefault("log", [])

    def note(g, what):
        log.append({"t": g["t0"], "x": g["x0"], "y": g["y0"], "what": what})
        del log[:-40]
    for g in gs:
        if g["n"] <= tc["n"] or g["t1"] > now + 0.05:
            continue
        tc["n"] = g["n"]
        if kind_of(g) != "drag" and g["t1"] < tc.get("t_first", -1e9) - 4.0:
            continue                                      # an old tap from before this battle's first read
        tc["seen"] += 1
        sel = tc["sel"]
        if sel is not None and sel.get("pressed") is not None and g["t0"] - sel["pressed"] > 1.5:
            sel = tc["sel"] = None                        # a press that worked closed the panel long ago
        if kind_of(g) == "drag":
            tc["sel"] = None                              # a card being placed / a direction swipe
            dx, dy = g["x1"] - g["x0"], g["y1"] - g["y0"]
            drop = tc.get("drop")
            if g["y0"] >= BAR_Y - 5 and g["y1"] < BAR_Y - 30:
                # a card carried from the bar onto the field: where it was let go (the camera is in the side view)
                tile = None
                if side_tile is not None:
                    try:
                        tile = side_tile(g["x1"], g["y1"])
                    except Exception:
                        tile = None
                tc["drop"] = {"t": g["t1"], "x": g["x1"], "y": g["y1"], "tile": tile}
                # (every card carried out of the bar, with where the finger came down: arkbattle.card_drop_lines)
                tr.setdefault("card_drop", []).append({"t": g["t1"], "t0": g["t0"], "x0": g["x0"], "x": g["x1"], "y": g["y1"],
                                                       "tile": tile, "dir": None})
                del tr["card_drop"][:-30]
                note(g, f"拖卡到 {g['x1']},{g['y1']}" + (f" (格 {tile[0]},{tile[1]})" if tile else ""))
            elif drop and 0 <= g["t0"] - drop["t"] <= DROP_WAIT and math.hypot(g["x0"] - drop["x"], g["y0"] - drop["y"]) <= DROP_NEAR:
                # the swipe that starts on the operator just placed: its direction is the facing
                d = drag_dir(dx, dy)
                for cd in reversed(tr.get("card_drop") or []):
                    if cd["t"] == drop["t"]:
                        cd["dir"] = d or cd["dir"]
                        break
                tr.setdefault("drag_face", []).append({"t": g["t1"], "t_drop": drop["t"], "tile": drop["tile"], "x": drop["x"],
                                                       "y": drop["y"], "dir": d, "dx": dx, "dy": dy, "used": None})
                del tr["drag_face"][:-30]
                if d:
                    tc["drop"] = None                     # (an unclear swipe leaves the diamond up: the next one counts)
                note(g, f"拖方向 {d or '看不出(太短 / 太斜)'} (dx={dx:+d} dy={dy:+d})")
            else:
                note(g, f"拖到 {g['x1']},{g['y1']}")
            continue
        x, y = g["x0"], g["y0"]
        hud = sel_at(g["t0"] - 0.03) if sel_at is not None else None
        if hud is False and sel is not None and (sel.get("t") is None or g["t0"] - sel["t"] > 3.0):
            # the buttons say no unit was selected when the finger came down.  (A unit tapped a moment ago is
            # believed over them: a frame's time stamp can be a little off, 取景胜地 run 7 22:15:16.)
            sel = tc["sel"] = None
        elif hud is True and sel is None and (_in_rect(x, y, SKILL_RECT)
                                              or math.hypot(x - RETREAT_XY[0], y - RETREAT_XY[1]) <= RETREAT_R):
            # the buttons show a unit selected and the tap is on one of its two buttons: whose, nobody saw
            sel = tc["sel"] = {"tile": None, "name": None, "t": None, "src": "按钮"}
        if sel is not None:
            if _in_rect(x, y, SKILL_RECT):
                p = {"t": g["t0"], "tile": sel["tile"], "name": sel.get("name"), "t_sel": sel.get("t"), "xy": (x, y),
                     "used": None, "hud": hud, "n": g["n"]}
                s = (tr.get("skill") or {}).get(sel["tile"]) if sel["tile"] is not None else None
                if s:
                    p["pre"], p["pre_fill"], p["pre_ready"] = s.get("state"), s.get("fill"), bool(s.get("ready_seen"))
                press.append(p)
                sel["pressed"] = g["t0"]
                note(g, f"点技能键 (选中的是 {sel['tile']})")
                continue
            if math.hypot(x - RETREAT_XY[0], y - RETREAT_XY[1]) <= RETREAT_R:
                tr.setdefault("retreat_press", []).append({"t": g["t0"], "tile": sel["tile"], "name": sel.get("name")})
                tc["sel"] = None
                note(g, f"点撤退键 (选中的是 {sel['tile']})")
                continue
            fresh = sel.get("pressed") is not None        # after a press the panel is normally gone already:
            sel = tc["sel"] = None                        # then this tap is a new one, not "close the panel"
            if not fresh:
                note(g, "点别处: 面板关掉")
                continue
        if y >= BAR_Y or (y <= 100 and x >= 1040):
            note(g, "点部署栏" if y >= BAR_Y else "点暂停 / 倍速")
            continue                                      # the deploy bar / the pause and speed buttons
        best = min(((math.hypot(x - ux, y - uy), t) for t, (ux, uy) in units.items()), default=None)
        if best is not None and best[0] <= UNIT_R:
            tc["sel"] = {"tile": best[1], "name": (tr.get("tiles") or {}).get(best[1]), "t": g["t0"], "src": "点按"}
            note(g, f"选中 {best[1]} (离格子点 {best[0]:.0f}px)")
        else:
            note(g, "点空处" + (f" (最近的单位 {best[1]} 离 {best[0]:.0f}px)" if best else " (场上没有跟踪到单位)"))
    del press[:-30]
    return press

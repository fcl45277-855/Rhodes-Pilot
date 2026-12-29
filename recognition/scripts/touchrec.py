"""touchrec — record every effective operation of a battle the USER plays, exactly, for scripts to learn from.
Read-only: it never sends input to the game.

    ~/.arkfast/venv/Scripts/python.exe -B touchrec.py [--out DIR] [--port 17317] [--minutes 20] [--keep-going]

How it works
  1. Touches: `adb shell getevent -lt <touchscreen>` streams the emulator's virtual touchscreen (MuMu: "Xiaomi
     Touchscreen", portrait 0-900 x 0-1600, display rotated 90°).  Every finger down / move / up becomes a gesture
     (tap or drag) with its time.  Screen point (1280x720) = rotate + scale; the rotation sign is taken from the first
     card drag (it always starts in the deploy bar at the bottom) and saved to ~/.arkfast/touch_calib.json.
  2. State: around every touch (and every ~0.8 s) the live arkd is asked `battlestate` (read-only): HUD (kills,
     cost, life, paused), the deploy bar incl. the picked-up card, the unit panel and its skill / retreat buttons,
     field units with tile / name / facing / summon / skill state, and skill switch-on events.
  3. Gestures + states -> actions:
       部署   a card dragged from the bar onto a tile, then the direction swipe (facing = the swipe direction);
              confirmed when the card left the bar / the tile is occupied
       技能   tap a unit (its panel opens), tap the skill button; confirmed by the orange skill bar
       撤退   tap a unit, tap the retreat button; confirmed by the tile emptying
       暂停/继续, 倍速   the buttons top right
     plus what the screen shows by itself: 技能(自动) (skill bar turned orange without a tap), 离场 (a unit gone
     without a retreat: fell / its time ran out).
     Each action carries the battle clock, kills, cost and life when the finger went down.
Output (default ~/.arkfast/touchrec/<time>_<stage>/):
  actions.json / actions.md (the list, rewritten after every action), gestures.jsonl, states.jsonl, raw.log
  (getevent), frames/ (a frame after each action).
Waits (up to --wait-minutes) for a battle to start, then records; stops after --minutes, when the battle has been
over for 12 s (unless --keep-going), or when a file STOP appears in the output folder (while waiting: in
arkfast-dev/touchrec/).
"""
import argparse
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
HOME = Path.home() / ".arkfast"
CALIB = HOME / "touch_calib.json"
DEFAULT_OUT = Path.home() / ".arkfast/touchrec"
W, H = 1280, 720
BAR_Y = 585                    # deploy bar: card icons y >= ~590, cards y 600-720
PAUSE_RECT = (1160, 10, 1245, 90)
SPEED_RECT = (1040, 10, 1150, 90)
DIR_OF = lambda dx, dy: ("右" if dx > 0 else "左") if abs(dx) >= abs(dy) else ("下" if dy > 0 else "上")


# ---------------------------------------------------------------------------------------------------------------
# adb / getevent
def adb_conf():
    cfg = {}
    p = HOME / "config.json"
    if p.exists():
        cfg = json.loads(p.read_text(encoding="utf-8"))
    adb, addr = cfg.get("adb"), cfg.get("address")
    prof = Path.home() / "maa-cli/config/profiles/default.json"
    if (not adb or not addr) and prof.exists():
        conn = json.loads(prof.read_text(encoding="utf-8")).get("connection", {})
        adb, addr = adb or conn.get("adb_path"), addr or conn.get("address") or conn.get("device")
    return adb, addr


def find_touch(adb, addr):
    """-> (device path, max raw x, max raw y) of the multi-touch screen."""
    out = subprocess.run([adb, "-s", addr, "shell", "getevent", "-pl"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=20).stdout
    best = None
    for block in re.split(r"(?=add device \d+:)", out):
        m = re.search(r"add device \d+:\s*(\S+)", block)
        mx = re.search(r"ABS_MT_POSITION_X\s*:.*?max (\d+)", block)
        my = re.search(r"ABS_MT_POSITION_Y\s*:.*?max (\d+)", block)
        if m and mx and my:
            score = 1 if "touch" in block.lower() else 0
            if best is None or score > best[0]:
                best = (score, m.group(1), int(mx.group(1)), int(my.group(1)))
    if not best:
        raise SystemExit("没找到触摸屏设备 (getevent -pl 里没有 ABS_MT_POSITION_X)")
    return best[1], best[2], best[3]


class TouchReader(threading.Thread):
    """getevent -lt -> gestures {t0, t1, raw: [(t, rx, ry), ...]} via callbacks on_down(g) / on_up(g)."""
    LINE = re.compile(r"\[\s*(\d+\.\d+)\]\s+(EV_\w+)\s+(\S+)\s+(\S+)")

    def __init__(self, adb, addr, dev, on_down, on_up, raw_log):
        super().__init__(daemon=True)
        self.cmd = [adb, "-s", addr, "shell", "getevent", "-lt", dev]
        self.on_down, self.on_up, self.raw_log = on_down, on_up, raw_log
        self.offset = None                              # host time - kernel time (smallest seen = least delay)
        self.proc = None
        self.alive = True

    def host(self, kt):
        return kt + self.offset

    def run(self):
        self.proc = subprocess.Popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     encoding="utf-8", errors="replace", bufsize=1)
        slot, slots, active = 0, {}, {}
        for line in self.proc.stdout:
            now = time.time()
            self.raw_log.write(f"{now:.3f} {line}")
            m = self.LINE.search(line)
            if not m:
                continue
            kt, typ, code, val = float(m.group(1)), m.group(2), m.group(3), m.group(4)
            self.offset = now - kt if self.offset is None else min(self.offset, now - kt)
            s = slots.setdefault(slot, {"id": None, "x": None, "y": None})
            if typ == "EV_ABS":
                v = int(val, 16) if re.fullmatch(r"[0-9a-fA-F]+", val) else None
                if code == "ABS_MT_SLOT" and v is not None:
                    slot = v
                elif code == "ABS_MT_TRACKING_ID":
                    s["id"] = None if val.lower() == "ffffffff" else v
                elif code == "ABS_MT_POSITION_X" and v is not None:
                    s["x"] = v
                elif code == "ABS_MT_POSITION_Y" and v is not None:
                    s["y"] = v
            elif typ == "EV_SYN" and code == "SYN_REPORT":
                t = self.host(kt)
                for k, sv in slots.items():
                    if sv["id"] is not None and sv["x"] is not None and sv["y"] is not None:
                        if k not in active:
                            active[k] = {"t0": t, "raw": [(t, sv["x"], sv["y"])]}
                            self.on_down(active[k])
                        elif active[k]["raw"][-1][1:] != (sv["x"], sv["y"]):
                            active[k]["raw"].append((t, sv["x"], sv["y"]))
                    elif sv["id"] is None and k in active:
                        g = active.pop(k)
                        g["t1"] = t
                        self.on_up(g)
            if not self.alive:
                break

    def stop(self):
        self.alive = False
        if self.proc:
            self.proc.kill()


# ---------------------------------------------------------------------------------------------------------------
class Mapper:
    """raw touch (portrait) -> game screen 1280x720.  Display rotated 90: x' = raw_y, y' = maxx - raw_x (Android
    InputReader for ROTATION_90); the other sign is the 270 case.  Picked from the first card drag."""

    def __init__(self, maxx, maxy):
        self.maxx, self.maxy = maxx, maxy
        self.rot = None
        if CALIB.exists():
            try:
                c = json.loads(CALIB.read_text(encoding="utf-8"))
                if c.get("maxx") == maxx and c.get("maxy") == maxy:
                    self.rot = c.get("rot")
            except ValueError:
                pass

    def map(self, rx, ry, rot=None):
        rot = rot or self.rot or 90
        sx, sy = W / (self.maxy + 1), H / (self.maxx + 1)
        if rot == 90:
            return ry * sx, (self.maxx - rx) * sy
        return (self.maxy - ry) * sx, rx * sy

    def learn(self, g):
        """A long drag starting in the bottom bar under one rotation and at the top under the other decides it."""
        if self.rot or len(g["raw"]) < 3:
            return
        (_, rx0, ry0), (_, rx1, ry1) = g["raw"][0], g["raw"][-1]
        for rot in (90, 270):
            x0, y0 = self.map(rx0, ry0, rot)
            x1, y1 = self.map(rx1, ry1, rot)
            if y0 >= BAR_Y + 10 and y1 < y0 - 120:
                self.rot = rot
                CALIB.write_text(json.dumps({"rot": rot, "maxx": self.maxx, "maxy": self.maxy,
                                             "from": "first card drag", "t": time.strftime("%Y-%m-%d %H:%M:%S")}),
                                 encoding="utf-8")
                return


# ---------------------------------------------------------------------------------------------------------------
class Ark:
    def __init__(self, port):
        self.url = f"http://127.0.0.1:{port}/run"
        self.lock = threading.Lock()

    def state(self, save=None):
        # fast: skips the slow extras so the screen can be read several times a second — the tighter the reads,
        # the narrower the interval each event falls in, and the surer the ORDER of events
        cmd = "battlestate fast" + (f" save={save}" if save else "")
        with self.lock:
            req = urllib.request.Request(self.url, data=cmd.encode("utf-8"))
            txt = urllib.request.urlopen(req, timeout=30).read().decode("utf-8")
        m = re.search(r"^# state (\{.*\})\s*$", txt, re.M)
        if not m:
            raise RuntimeError("arkd 没有 battlestate (旧版本? 需要重启 arkd): " + txt[:200])
        return json.loads(m.group(1))


# ---------------------------------------------------------------------------------------------------------------
class Recorder:
    """Gestures + states -> actions.  Pure logic (no I/O except through the callbacks), testable offline."""

    def __init__(self, mapper, get_state, out=None, frame_dir=None):
        self.mapper, self.get_state = mapper, get_state
        self.out, self.frame_dir = out, frame_dir
        self.states = []                 # sorted by t
        self.gestures = []
        self.actions = []
        self.pending = None              # deploy waiting for its direction swipe
        self.sel = None                  # a field unit tapped: {"tile", "name", "t"}
        self.confirm = []                # (due time, action) to confirm from later states
        self.start = None
        self.seen_events = set()
        self.unmapped = []               # gestures before the rotation was known
        self.cards_left = []             # cards that left the bar, waiting for their unit (screen-only layer)
        self.facing_watch = {}           # deploy actions whose facing is still settling

    # -- states ---------------------------------------------------------------------------------------------
    def add_state(self, st):
        self.states.append(st)
        self.states.sort(key=lambda s: s["t"])
        if self.start is None and st.get("in_battle"):
            self.start = st["t"]
        for ev in st.get("skill_events", []):
            key = (ev["r"], ev["c"], round(ev["t"], 1))
            if key in self.seen_events:
                continue
            self.seen_events.add(key)
            # a manual skill tap close by already explains it
            if any(a["type"] == "技能" and a["tile"] == [ev["r"], ev["c"]] and abs(a["t"] - ev["t"]) < 4 for a in self.actions):
                for a in self.actions:
                    if a["type"] == "技能" and a["tile"] == [ev["r"], ev["c"]] and abs(a["t"] - ev["t"]) < 4:
                        a["confirmed"] = True
                        a["evidence"] = a.get("evidence", "") + " | 技力条变橙"
                continue
            self.add_action({"t": ev["t"], "type": "技能(自动)" if not ev["manual"] else "技能(看到开启, 没录到点按)",
                             "tile": [ev["r"], ev["c"]], "name": ev["name"], "confirmed": True,
                             "evidence": "技力条绿/就绪→橙" + (", 之前亮过可开" if ev["manual"] else "")}, hud_at=ev["t"])
        self.check_confirm()
        self.check_left(st)

    def before(self, t):
        cand = [s for s in self.states if s["t"] <= t]
        return cand[-1] if cand else None

    def after(self, t, within=3.0):
        return [s for s in self.states if t < s["t"] <= t + within]

    def dp_time(self, t):
        """Game seconds on ark's cost clock (费用计时: 现在费用 - 开局费用 + 已花费用) at wall time t, interpolated
        between the two battlestate readings around it; None if the daemon has no clock (old arkd)."""
        ck = lambda s: ((s or {}).get("clock") or {}).get("t")
        b = next((s for s in reversed(self.states) if s["t"] <= t and ck(s) is not None), None)
        a = next((s for s in self.states if s["t"] > t and ck(s) is not None), None)
        if b is None:
            return ck(a)
        if a is None or a["t"] <= b["t"]:
            return ck(b)
        return round(ck(b) + (ck(a) - ck(b)) * (t - b["t"]) / (a["t"] - b["t"]), 1)

    def hud(self, t):
        s = self.before(t) or (self.states[0] if self.states else {})
        return {"clock": round(t - self.start, 1) if self.start is not None else None, "kills": s.get("kills"),
                "cost": s.get("cost"), "life": s.get("life")}

    # -- actions ----------------------------------------------------------------------------------------------
    def add_action(self, a, hud_at=None):
        a.update(self.hud(hud_at if hud_at is not None else a["t"]))
        a["n"] = len(self.actions) + 1
        self.actions.append(a)
        if self.out:
            self.out(self)
        return a

    # -- what the screen shows by itself (works without any touch: MuMu injects input above the kernel, so getevent
    #    sees nothing there) --------------------------------------------------------------------------------------
    def check_left(self, st):
        """Screen-only actions from consecutive usable states (in battle, stage known, no panel, normal view):
        部署 (a new operator tile, with the card that left the bar; facing from the field reading, refined while it
        settles), 召唤物出现, 撤退 / 离场 (a tile gone for two reads: cost jumping back up = retreat refund, else it
        fell / its time ran out), 暂停/继续 (the PAUSE banner), 卡离栏 (a card left but no unit showed)."""
        usable = st.get("in_battle") and st.get("stage") and not st.get("panel") and not st.get("side")
        if st.get("in_battle") and "paused_prev" in self.__dict__ and st.get("paused") != self.paused_prev:
            if not any(a["type"] in ("暂停", "继续", "暂停/继续") and abs(a["t"] - st["t"]) < 3 for a in self.actions):
                self.add_action({"t": st["t"], "type": "暂停" if st.get("paused") else "继续", "confirmed": True,
                                 "evidence": "画面中间的 PAUSE/暂停中 横幅" + ("出现" if st.get("paused") else "消失"), "src": "画面"})
        if st.get("in_battle"):
            self.paused_prev = st.get("paused")
        # cards that left the bar (by class), kept until a unit takes them
        bar_now = [c for c in st.get("bar", [])]
        if st.get("in_battle") and not st.get("panel") and hasattr(self, "bar_prev"):
            from collections import Counter
            lost = Counter(c["role"] for c in self.bar_prev) - Counter(c["role"] for c in bar_now)
            for role, k in lost.items():
                gone = [c for c in self.bar_prev if c["role"] == role and not any(n.get("name") and n["name"] == c.get("name") for n in bar_now)]
                for i in range(k):
                    c = gone[i] if i < len(gone) else {"role": role}
                    self.cards_left.append({"t": st["t"], "card": c})
        if st.get("in_battle") and not st.get("panel"):
            self.bar_prev = bar_now
        if not usable:
            return
        now = {(u["r"], u["c"]): u for u in st.get("units", [])}
        # a tile is new when none of the last 3 usable reads had it (a unit missed for a read, or hidden while a
        # panel was open / a card was being dragged, is not a new deploy)
        recent = self.__dict__.setdefault("recent_tiles", [])
        first_read = not recent
        new_tiles = [t for t in now if not any(t in r for r in recent)]
        recent.append(set(now))
        del recent[:-3]
        for t in ([] if first_read else new_tiles):
            u = now[t]
            if u.get("summon"):
                drone = next((k for k, cl in enumerate(self.cards_left)
                              if cl["card"].get("role") == "Drone" and st["t"] - cl["t"] <= 15), None)
                if drone is not None:                    # placed from the summon card: the user's own deploy
                    cl = self.cards_left.pop(drone)
                    a = self.add_action({"t": cl["t"], "type": "部署(召唤物卡)", "name": u["summon"], "role": "Drone",
                                         "card_cost": cl["card"].get("cost"), "tile": list(t), "facing": u.get("facing"),
                                         "facing_src": f"场上读的({u.get('facing_src')})" if u.get("facing") else None,
                                         "confirmed": True, "src": "画面", "evidence": "召唤物卡离栏 + 新召唤物"},
                                        hud_at=cl["t"] - 0.1)
                    self.facing_watch[tuple(t)] = a
                    continue
                self.add_action({"t": st["t"], "type": "召唤物出现", "tile": list(t), "name": u["summon"],
                                 "owner": u.get("owner"), "confirmed": True, "src": "画面",
                                 "evidence": "新单位, 跟踪认成召唤物" + (f"({u['owner']}的)" if u.get("owner") else "")}, hud_at=st["t"])
                continue
            card = None
            # the card behind it: same name, else the class the field tracker paired it with, else the oldest one
            ok = [k for k, cl in enumerate(self.cards_left) if cl["card"].get("role") != "Drone" and st["t"] - cl["t"] <= 40
                  and (not u.get("name") or not cl["card"].get("name") or cl["card"]["name"] == u["name"])]
            pick = ([k for k in ok if u.get("name") and self.cards_left[k]["card"].get("name") == u["name"]]
                    or [k for k in ok if u.get("role") and self.cards_left[k]["card"].get("role") == u["role"]] or ok)
            if pick:
                card = self.cards_left.pop(pick[0])
            # a touch-recorded deploy of the same tile explains it already
            touch = next((a for a in self.actions if a["type"] == "部署" and a.get("tile") == list(t) and abs(a["t"] - st["t"]) < 8), None)
            if touch:
                touch["confirmed"] = True
                continue
            c = (card or {}).get("card", {})
            a = self.add_action({"t": card["t"] if card else st["t"], "type": "部署", "name": u.get("name") or c.get("name"),
                                 "role": c.get("role"), "card_cost": c.get("cost"), "tile": list(t),
                                 "facing": u.get("facing"), "facing_src": f"场上读的({u.get('facing_src')})" if u.get("facing") else None,
                                 "confirmed": card is not None, "src": "画面",
                                 "evidence": ("卡片离栏 + 新单位" if card else "新单位出现, 没看到卡离栏(可能是开始读之前放的)")},
                                hud_at=(card["t"] - 0.1) if card else st["t"])
            self.facing_watch[tuple(t)] = a
        # facing keeps settling for a while after the deploy: update the action until the tracker is sure
        for t, a in list(self.facing_watch.items()):
            u = now.get(t)
            if u and u.get("facing"):
                a["facing"], a["facing_src"] = u["facing"], f"场上读的({u.get('facing_src')}{'' if u.get('sure') else ',不确定'})"
            if (u and u.get("sure")) or st["t"] - a["t"] > 20 or t not in now:
                self.facing_watch.pop(t)
        # tiles gone for two usable reads in a row (a read losing most units at once is a detection hiccup: skipped)
        miss = self.__dict__.setdefault("tile_miss", {})
        last_full = self.__dict__.get("units_last_full") or {}
        if len(last_full) >= 2 and sum(t not in now for t in last_full) > 0.5 * len(last_full):
            return
        for t, u in list(last_full.items()):
            if t in now:
                miss.pop(t, None)
                continue
            m = miss.setdefault(t, {"n": 0, "t": st["t"], "u": u, "cost": self._cost(self.before(st["t"] - 0.01)),
                                    "cost_after": self._cost(st), "dt": st["t"] - (self.before(st["t"] - 0.01) or st)["t"]})
            m["n"] += 1
            if m["n"] < 2:
                continue
            miss.pop(t)
            if u.get("summon"):
                typ, ev = "召唤物消失", "召唤物的格子空了"
            elif any(a["type"] == "撤退" and a.get("tile") == list(t) and abs(a["t"] - m["t"]) < 6 for a in self.actions):
                continue
            else:
                dep = next((a for a in reversed(self.actions) if a["type"] == "部署" and a.get("tile") == list(t)), None)
                # retreat refunds half the deploy cost: the cost jumps by more than its normal growth over the same
                # read interval (growth rate = median of recent cost rises per second)
                cost_at = m["cost_after"]
                jump = (cost_at - m["cost"]) if cost_at is not None and m["cost"] is not None else None
                natural = self._cost_rate(m["t"]) * max(0.0, m["dt"])
                refund = (dep or {}).get("card_cost")
                need = max(3, int(refund * 0.4)) if refund else 4
                if jump is not None and m["dt"] <= 4 and jump - natural >= need:
                    typ, ev = "撤退", f"格子空了 + 费用跳涨 {m['cost']}→{cost_at}(正常涨约{natural:.0f}, 撤退返还一半部署费)"
                elif jump is None or m["dt"] > 4:
                    typ, ev = "离场", "格子空了(两次读间隔太长, 分不清撤退还是倒下)"
                else:
                    typ, ev = "离场", f"格子空了, 费用没跳涨({m['cost']}→{cost_at}): 倒下 / 时间到"
            self.add_action({"t": m["t"], "type": typ, "tile": list(t), "name": u.get("name") or u.get("summon"),
                             "confirmed": True, "src": "画面", "evidence": ev}, hud_at=m["t"])
        self.units_last_full = {**{t: u for t, u in (self.__dict__.get("units_last_full") or {}).items() if t in miss}, **now}

    def _cost_rate(self, t):
        """cost per second lately (median of rises between reads in the 15 s before t; deploys make drops, skipped)"""
        pts = [(s["t"], self._cost(s)) for s in self.states if t - 15 <= s["t"] <= t and self._cost(s) is not None]
        rates = sorted((c2 - c1) / (t2 - t1) for (t1, c1), (t2, c2) in zip(pts, pts[1:]) if t2 > t1 and c2 >= c1 and c2 < 99)
        return rates[len(rates) // 2] if rates else 1.0

    @staticmethod
    def _cost(st):
        try:
            return int(st.get("cost")) if st and st.get("cost") is not None else None
        except ValueError:
            return None

    def check_confirm(self, now=None):
        now = now if now is not None else (self.states[-1]["t"] if self.states else time.time())
        keep = []
        for due, a in self.confirm:
            if now < due:
                keep.append((due, a))
                continue
            # a check that cannot decide yet (no usable state after the touch: panel / side view / no read) waits,
            # up to 12 s past its due time
            if a["_check"](a) is False and now < due + 12:
                keep.append((due, a))
                continue
            a.pop("_check", None)
        self.confirm = keep

    # -- gestures ---------------------------------------------------------------------------------------------
    def on_down(self, g):
        pass

    def on_gesture(self, g):
        self.mapper.learn(g)
        if self.mapper.rot is None and len(self.unmapped) < 6:
            self.unmapped.append(g)                     # wait for the rotation (first card drag) a little
            return
        for u in self.unmapped + [g]:
            self.classify(u)
        self.unmapped = []

    def classify(self, g):
        (t0, rx0, ry0), (t1, rx1, ry1) = g["raw"][0], g["raw"][-1]
        x0, y0 = self.mapper.map(rx0, ry0)
        x1, y1 = self.mapper.map(rx1, ry1)
        dist = math.hypot(x1 - x0, y1 - y0)
        kind = "tap" if dist < 25 and g["t1"] - g["t0"] < 0.7 else ("hold" if dist < 25 else "drag")
        rec = {"t0": round(g["t0"], 3), "t1": round(g["t1"], 3), "x0": round(x0), "y0": round(y0), "x1": round(x1),
               "y1": round(y1), "kind": kind, "n": len(g["raw"]), "rot": self.mapper.rot}
        self.gestures.append(rec)
        what = self._classify(rec)
        rec["as"] = what
        return rec

    def _stage_map(self, st):
        import arkbattle
        return arkbattle.find_stage(st["stage"]) if st and st.get("stage") else None

    def _unit_at(self, st, x, y):
        """The occupied tile whose unit (sprite above the tile centre) contains the screen point."""
        import arkbattle
        m = self._stage_map(st)
        if m is None:
            return None
        best = None
        for u in st.get("units", []):
            tx, ty = arkbattle.tile_xy(m, u["r"], u["c"])
            tw = arkbattle._tile_w(m, (u["r"], u["c"]))
            if abs(x - tx) <= 0.6 * tw and ty - 115 <= y <= ty + 30:
                d = math.hypot(x - tx, y - (ty - 40))
                if best is None or d < best[0]:
                    best = (d, u)
        return best[1] if best else None

    def _drop_tile(self, st, x, y):
        """Where a dragged card was let go: the deployable tile nearest in the side view (the camera while dragging)."""
        import arkbattle
        m = self._stage_map(st)
        if m is None:
            return None
        best = None
        for r in range(m["h"]):
            for c in range(m["w"]):
                if m["grid"][m["h"] - 1 - r][c] not in "近高":
                    continue
                tx, ty = arkbattle.tile_xy(m, r, c, side=True)
                d = math.hypot(x - tx, y - ty)
                if best is None or d < best[0]:
                    best = (d, r, c)
        return [best[1], best[2]] if best and best[0] <= 70 else None

    def _classify(self, g):
        t0, t1 = g["t0"], g["t1"]
        x0, y0, x1, y1 = g["x0"], g["y0"], g["x1"], g["y1"]
        pre = self.before(t0)

        # the direction swipe of a deploy in progress
        if self.pending and t0 - self.pending["t"] < 8:
            p = self.pending
            if g["kind"] == "drag" and math.hypot(x1 - x0, y1 - y0) >= 30:
                p["facing"] = DIR_OF(x1 - x0, y1 - y0)
                p["swipe"] = [x0, y0, x1, y1]
                self.pending = None
                self._finish_deploy(p, t1)
                return "朝向滑动"
            self.pending = None
            self._finish_deploy(p, t1)                  # a tap instead: cancelled? (checked from the states)
        elif self.pending:
            p, self.pending = self.pending, None
            self._finish_deploy(p, p["t"])

        if g["kind"] == "tap" and PAUSE_RECT[0] <= x0 <= PAUSE_RECT[2] and PAUSE_RECT[1] <= y0 <= PAUSE_RECT[3]:
            a = {"t": t0, "type": "暂停/继续", "confirmed": False, "evidence": "点右上暂停键"}

            def chk(a):
                st = self.after(a["t"], 2.5)
                if st:
                    a["type"] = "暂停" if st[-1].get("paused") else "继续"
                    a["confirmed"] = True
                if self.out:
                    self.out(self)
            a["_check"] = chk
            self.add_action(a, hud_at=t0)
            self.confirm.append((t0 + 1.2, a))
            return "暂停键"
        if g["kind"] == "tap" and SPEED_RECT[0] <= x0 <= SPEED_RECT[2] and SPEED_RECT[1] <= y0 <= SPEED_RECT[3]:
            self.add_action({"t": t0, "type": "倍速切换", "confirmed": True, "evidence": "点右上倍速键"}, hud_at=t0)
            return "倍速键"

        # a card dragged out of the deploy bar onto the field
        if g["kind"] == "drag" and y0 >= BAR_Y and y1 < BAR_Y - 10:
            down = [s for s in self.states if t0 <= s["t"] <= t0 + 1.2 and any(c.get("raised") for c in s.get("bar", []))]
            card = None
            if down:
                card = next(c for c in down[0]["bar"] if c.get("raised"))
            elif pre:
                near = sorted(pre.get("bar", []), key=lambda c: abs(c["x"] - x0))
                card = near[0] if near and abs(near[0]["x"] - x0) <= 60 else None
            st = pre or (self.states[-1] if self.states else None)
            self.pending = {"t": t1, "t_down": t0, "card": card, "drop": self._drop_tile(st, x1, y1), "drop_xy": [x1, y1],
                            "pre": pre}
            return "拖卡上场"

        if y0 < BAR_Y and g["kind"] == "tap":
            # second tap with a unit panel open: its skill / retreat button?
            if self.sel and t0 - self.sel["t"] < 15:
                panel = [s for s in self.states if self.sel["t"] < s["t"] <= t0 and s.get("panel")]
                btn = panel[-1].get("buttons", {}) if panel else {}
                for key, typ, rad in (("skill", "技能", 55), ("retreat", "撤退", 45)):
                    b = btn.get(key)
                    if b and math.hypot(x0 - b[0], y0 - b[1]) <= rad:
                        a = {"t": t0, "type": typ, "tile": self.sel["tile"], "name": self.sel["name"], "confirmed": False,
                             "evidence": f"点{'技能' if key == 'skill' else '撤退'}按钮@{b[0]},{b[1]}"}
                        a["_check"] = self._check_skill if key == "skill" else self._check_retreat
                        self.add_action(a, hud_at=self.sel["t"])
                        self.confirm.append((t0 + 2.5, a))
                        self.sel = None
                        return typ + "按钮"
                if not btn and panel:
                    # buttons not found by template: the classic spots relative to the zoomed unit are unknown, keep raw
                    pass
                self.sel = None
            u = self._unit_at(pre, x0, y0) if pre else None
            if u is not None:
                self.sel = {"tile": [u["r"], u["c"]], "name": u.get("name"), "t": t0}
                return "点场上单位"
        return "其它"

    def _finish_deploy(self, p, t_end):
        card = p.get("card") or {}
        a = {"t": p["t_down"], "type": "部署", "name": card.get("name"), "role": card.get("role"),
             "card_cost": card.get("cost"), "tile": p.get("drop"), "facing": p.get("facing"),
             "facing_src": "滑动方向" if p.get("facing") else None, "drop_xy": p.get("drop_xy"),
             "confirmed": False, "evidence": "从部署栏拖到场上" + (" + 朝向滑动" if p.get("facing") else ", 没录到朝向滑动")}
        a["_check"] = lambda a: self._check_deploy(a, p)
        self.add_action(a, hud_at=p["t_down"])
        self.confirm.append((t_end + 1.5, a))

    def _check_deploy(self, a, p):
        pre = p.get("pre") or {}
        before_tiles = {(u["r"], u["c"]) for u in pre.get("units", [])}
        posts = [s for s in self.after(a["t"], 25) if not s.get("panel") and not s.get("side")]
        if not posts:
            return False
        new = []
        for s in posts:
            new = [u for u in s.get("units", []) if (u["r"], u["c"]) not in before_tiles and not u.get("summon")]
            if new:
                break
        card = p.get("card") or {}
        bar_after = posts[-1].get("bar", []) if posts else None
        left = bar_after is not None and card.get("name") is not None and all(c.get("name") != card["name"] for c in bar_after)
        shorter = bar_after is not None and len(bar_after) < len(pre.get("bar", []))
        if new:
            drop = a.get("tile")
            u = min(new, key=lambda u: math.hypot(u["r"] - (drop or [u["r"], u["c"]])[0], u["c"] - (drop or [u["r"], u["c"]])[1]))
            if drop and [u["r"], u["c"]] != drop:
                a["evidence"] += f" | 松手点算出 {drop[0]},{drop[1]}, 场上新单位在 {u['r']},{u['c']} (以场上为准)"
            a["tile"] = [u["r"], u["c"]]
            a["name"] = a["name"] or u.get("name")
            if not a.get("facing") and u.get("facing"):
                a["facing"], a["facing_src"] = u["facing"], "场上读的(" + (u.get("facing_src") or "") + ")"
            elif a.get("facing") and u.get("facing") and u.get("facing_src") == "箭头" and u["facing"] != a["facing"]:
                a["evidence"] += f" | 场上箭头读的是{u['facing']}"
            a["confirmed"] = True
        elif left or shorter:
            a["confirmed"] = True
            a["evidence"] += " | 卡片离栏了, 场上还没认出新单位"
        else:
            if posts[-1]["t"] - a["t"] < 6:
                return False                             # give the game / the detector a few more reads
            a["type"] = "部署(取消/没放下)"
            a["evidence"] += " | 卡片还在栏里, 场上没有新单位"
        if self.out:
            self.out(self)

    def _check_skill(self, a):
        for s in self.after(a["t"] - 0.5, 4):
            u = next((u for u in s.get("units", []) if [u["r"], u["c"]] == a["tile"]), None)
            if u and u.get("skill") == "技能中":
                a["confirmed"] = True
                a["evidence"] += " | 技力条变橙"
                break
        if self.out:
            self.out(self)

    def _check_retreat(self, a):
        for s in self.after(a["t"], 4):
            if s.get("panel") or s.get("side") or not s.get("units"):
                continue
            if not any([u["r"], u["c"]] == a["tile"] for u in s["units"]):
                a["confirmed"] = True
                a["evidence"] += " | 格子空了"
                break
        if self.out:
            self.out(self)

    def flush(self):
        if self.pending:
            p, self.pending = self.pending, None
            self._finish_deploy(p, p["t"])
        self.check_confirm(now=float("inf"))


# ---------------------------------------------------------------------------------------------------------------
def write_out(rec, out_dir, stage_name):
    acts = sorted(({k: v for k, v in a.items() if not k.startswith("_")} for a in rec.actions), key=lambda a: a["t"])
    for i, a in enumerate(acts, 1):
        a["n"] = i
        a["dp_time"] = rec.dp_time(a["t"])                # game seconds from the cost (independent of pause / 2x)
    (out_dir / "actions.json").write_text(json.dumps({"stage": stage_name, "start": rec.start, "rot": rec.mapper.rot,
                                                      "actions": acts}, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = [f"# {stage_name or '?'} — 用户操作记录 (touchrec, {time.strftime('%Y-%m-%d %H:%M')})", "",
             "费用时间 = 现在费用 − 开局费用 + 已花费用 (游戏内秒数, 不受暂停/倍速影响); 时间 = 墙上时钟。", "",
             "| # | 费用时间 | 时间 | 击杀 | 费用 | 生命 | 动作 | 干员 | 格 行,列 | 朝向 | 确认 | 依据 |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for a in acts:
        clock = a.get("clock")
        tm = f"{int(clock // 60)}:{int(clock % 60):02d}" if clock is not None else "?"
        tile = f"{a['tile'][0]},{a['tile'][1]}" if a.get("tile") else ""
        face = (a.get("facing") or "") + (f"({a['facing_src']})" if a.get("facing_src") else "")
        dp = a.get("dp_time")
        dpt = f"{int(dp // 60)}:{dp % 60:04.1f}" if dp is not None else "?"
        lines.append(f"| {a['n']} | {dpt} | {tm} | {a.get('kills') or ''} | {a.get('cost') or ''} | {a.get('life') or ''} | {a['type']} | "
                     f"{a.get('name') or a.get('summon') or ''} | {tile} | {face} | {'✓' if a.get('confirmed') else '?'} | {a.get('evidence', '')} |")
    # the ordered timeline from ark's cost clock: every event with the two screen readings it fell between
    last = next((st for st in reversed(rec.states) if st.get("timeline")), None)
    if last:
        def mmss(t):
            return f"{int(t // 60)}:{t % 60:04.1f}"
        lines += ["", "## 时间线（费用计时，按先后）", "",
                  "a~b = 发生在这两次读屏之间；⚠ = 和上一条挤在同一个区间里，谁先谁后没看清。", "",
                  "| 费用时间 | 事件 | 格 行,列 | 干员 | 顺序 |", "|---|---|---|---|---|"]
        for ev in last["timeline"]:
            if ev["kind"].startswith("召唤物") or ev["kind"] == "开始读时已在场":
                continue
            when = mmss(ev["hi"]) if ev["hi"] - ev["lo"] < 0.25 else f"{mmss(ev['lo'])}~{mmss(ev['hi'])}"
            lines.append(f"| {when} | {ev['kind']}{'(手动)' if ev.get('manual') else ''} | {ev['r']},{ev['c']} | {ev.get('name') or ''} | "
                         f"{'确定' if ev['sure'] else '⚠不确定'} |")
        (out_dir / "timeline.json").write_text(json.dumps({"stage": stage_name, "clock": last.get("clock"), "timeline": last["timeline"]},
                                                          ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "actions.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--port", default=os.environ.get("ARKFAST_PORT", "17317"))
    ap.add_argument("--minutes", type=float, default=20, help="recording limit once the battle has started")
    ap.add_argument("--wait-minutes", type=float, default=60, help="how long to wait for a battle to start")
    ap.add_argument("--stage", default=None, help="stage name, when arkd has not seen the node panel / loading card")
    ap.add_argument("--period", type=float, default=0.25)   # seconds between reads when nothing is touched
    ap.add_argument("--keep-going", action="store_true", help="do not stop when the battle ends")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    ark = Ark(args.port)
    if args.stage:                                       # tell arkd the stage (memory only, nothing sent to the game)
        req = urllib.request.Request(ark.url, data=f"stage {args.stage}".encode("utf-8"))
        print(urllib.request.urlopen(req, timeout=30).read().decode("utf-8").strip().splitlines()[-1], flush=True)
    first = ark.state()
    t_wait = time.time() + args.wait_minutes * 60
    if not first.get("in_battle"):
        print(f"touchrec: 还没进战斗, 每 2 秒看一次, 最多等 {args.wait_minutes:g} 分钟 (建 STOP 文件或 Ctrl-C 取消)", flush=True)
    while not first.get("in_battle") and time.time() < t_wait:
        if args.out and (Path(args.out) / "STOP").exists():
            return
        if (DEFAULT_OUT / "STOP").exists():
            (DEFAULT_OUT / "STOP").unlink()
            print("touchrec: 收到 STOP, 不录了", flush=True)
            return
        time.sleep(2)
        try:
            first = ark.state()
        except Exception as ex:
            print("battlestate failed:", ex, flush=True)
    if not first.get("in_battle"):
        print("touchrec: 等了这么久也没进战斗, 退出", flush=True)
        return
    stage_name = first.get("stage")
    out_dir = Path(args.out) if args.out else DEFAULT_OUT / f"{time.strftime('%Y%m%d-%H%M%S')}_{stage_name or 'unknown'}"
    (out_dir / "frames").mkdir(parents=True, exist_ok=True)
    adb, addr = adb_conf()
    dev, maxx, maxy = find_touch(adb, addr)
    mapper = Mapper(maxx, maxy)
    print(f"touchrec: {dev} raw {maxx}x{maxy} rot={mapper.rot or '待第一次拖卡确定'} -> {out_dir}", flush=True)
    if not stage_name:
        print("touchrec: arkd 不知道是哪一关 → 场上格子读不了, 只能记卡片/费用/击杀; 下次用 --stage 关卡名", flush=True)

    states_f = open(out_dir / "states.jsonl", "a", encoding="utf-8")
    gest_f = open(out_dir / "gestures.jsonl", "a", encoding="utf-8")
    raw_f = open(out_dir / "raw.log", "a", encoding="utf-8")
    lock = threading.RLock()
    saved = {"n": 0}

    def out(rec):
        write_out(rec, out_dir, stage_name)

    def get_state(save=None):
        st = ark.state(save)
        states_f.write(json.dumps(st, ensure_ascii=False) + "\n")
        states_f.flush()
        return st

    rec = Recorder(mapper, get_state, out=out)
    rec.add_state(first)
    poll_now = threading.Event()

    def on_down(g):
        poll_now.set()                                   # catch the raised card / the panel

    def on_up(g):
        with lock:
            n_before = len(rec.gestures)
            rec.on_gesture(g)
            for gg in rec.gestures[n_before:]:
                gest_f.write(json.dumps(gg, ensure_ascii=False) + "\n")
            gest_f.flush()
            raw_f.flush()
        poll_now.set()

    reader = TouchReader(adb, addr, dev, on_down, on_up, raw_f)
    reader.start()
    t_end = time.time() + args.minutes * 60
    over_since = None
    n_act = 0
    try:
        while time.time() < t_end and not (out_dir / "STOP").exists():
            poll_now.wait(args.period)
            poll_now.clear()
            try:
                save = None
                with lock:
                    if len(rec.actions) > n_act:
                        saved["n"] += 1
                        save = str(out_dir / "frames" / f"{saved['n']:03d}_after_action{len(rec.actions)}.jpg")
                        n_act = len(rec.actions)
                st = get_state(save)
            except Exception as ex:                       # arkd busy / restarting: keep the touches anyway
                print("battlestate failed:", ex, flush=True)
                time.sleep(1)
                continue
            with lock:
                rec.add_state(st)
            if rec.start is not None and not st.get("in_battle"):
                over_since = over_since or time.time()
                if not args.keep_going and time.time() - over_since > 12:
                    print("touchrec: 战斗结束了, 停止", flush=True)
                    break
            else:
                over_since = None
    except KeyboardInterrupt:
        pass
    finally:
        reader.stop()
        with lock:
            rec.flush()
            out(rec)
        print(f"touchrec: {len(rec.actions)} 个动作, {len(rec.gestures)} 次触摸 -> {out_dir / 'actions.md'}", flush=True)


if __name__ == "__main__":
    main()

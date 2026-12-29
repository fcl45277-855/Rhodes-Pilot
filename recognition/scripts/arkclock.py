"""Battle clock from the deployment cost (费用 / DP), the user's idea of 2026-11-11.

    战斗时间 = 现在的费用 − 开局费用 + 已经花掉的费用 (− 撤退返还 / 技能回费)

Cost comes back at 1 per game second, so this counts *game* seconds: it stops while the game is paused, slows down
while a card is being dragged, and does not care about 1x / 2x or about how often the screen is read.  The white bar
under the cost number is the fraction of the next point, which makes the clock good to about a tenth of a second.

Pure functions + one small state object; no input is ever sent.  Used by arkbattle (battlestate / field / see).
"""
import re
import time
from collections import deque

BAR_ROWS = (541, 544)       # the cost bar: 3 bright rows, x 1160..1279 at 1280x720 (full = to the screen edge)
BAR_X0, BAR_X1 = 1160, 1280
CAP = 99                    # cost stops rising here: the clock falls back on the wall clock until it drops again
_STAGE_COST = None
ROLE_CN = {"Caster": "术师", "Drone": "召唤物卡", "Medic": "医疗", "Pioneer": "先锋", "Sniper": "狙击", "Special": "特种",
           "Support": "辅助", "Tank": "重装", "Warrior": "近卫"}       # a card whose name was not recognised


def stage_cost(stage):
    """{"init", "max", "sec_per_cost"} of a 黑流树海 stage (data/rogue_cost.json, from the level files) or None."""
    global _STAGE_COST
    if _STAGE_COST is None:
        import json
        import os
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "rogue_cost.json"), encoding="utf-8") as fh:
                _STAGE_COST = json.load(fh)
        except Exception:
            _STAGE_COST = {}
    return _STAGE_COST.get(stage) if stage else None
MAX_RATE = 3.2              # cost per wall second that natural regeneration can reach (2x speed + regen bonuses)


def cost_bar(frame):
    """(fraction 0..1 of the next cost point, 'ok' | 'dim') from the bar under the cost number, or (None, why).
    Normal HUD: white fill (~250) over a dark track (~40-70).  While a card is dragged / a unit is selected the HUD
    is greyed: fill ~155, track ~40, still readable ('dim').  At the cost cap the whole bar is grey with the word
    MAX on it -> (None, 'max').  A sealed cost (red bands over the number, 本性难移 11-11: the cost does not
    regenerate while it lasts) shows an even mid-grey bar with no fill -> (None, 'locked')."""
    import numpy as np
    seg = frame[BAR_ROWS[0]:BAR_ROWS[1], BAR_X0:BAR_X1].astype(np.int16)
    if seg.shape[1] != BAR_X1 - BAR_X0:
        return None, "size"
    val = seg.max(axis=2).mean(axis=0)
    sat = (seg.max(axis=2) - seg.min(axis=2)).mean(axis=0)
    if sat.mean() > 30:
        return None, "nohud"                              # coloured: this is not the HUD strip
    if val.std() < 6 and 105 <= val.mean() <= 140:
        return None, "locked"                             # (24 of 1321 recorded frames, all in the sealed stretch)
    lead = float(val[:3].mean())
    if lead < 115:
        med = float(sorted(val)[len(val) // 2])
        if 60 <= med <= 112 and val.max() - med >= 40 and (val >= med + 30).sum() <= 30:
            return None, "max"                            # the MAX bar dimmed by bullet time (铁腕迷思 11-13 00:10:43)
        # no fill at the left end: an empty bar is an even dark-grey strip
        if val.max() < 140 and val.std() < 16 and val.mean() >= 20:
            return 0.0, "ok"
        return None, "nohud"
    kind = "ok" if lead >= 205 else "dim"
    thr = 190 if kind == "ok" else lead - 45
    n = 0
    while n < len(val) and val[n] >= thr:
        n += 1
    rest = val[min(n + 2, len(val)):]
    if kind == "dim" and (val >= 205).sum() >= 6:
        return None, "max"                                # grey bar with the bright word MAX: cost is at the cap
    if rest.size and rest.max() >= thr - 15:
        return None, "unclear"
    return min(n / float(len(val)), 0.99), kind


def frame_time(path):
    """Seconds of day from a recording's file name (0005_084147.170_bar.jpg, 084126_530.jpg, 053_181537.jpg)."""
    name = re.sub(r"\.[A-Za-z]+$", "", path.replace("\\", "/").rsplit("/", 1)[-1])
    m = re.search(r"(?<!\d)([0-2]\d)([0-5]\d)([0-5]\d)[._](\d{3})(?!\d)", name)
    if m:
        return int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + int(m[4]) / 1000.0
    ms = re.findall(r"(?<!\d)([0-2]\d)([0-5]\d)([0-5]\d)(?!\d)", name)
    if ms:
        h, mi, s = ms[-1]
        return int(h) * 3600 + int(mi) * 60 + int(s)
    return None


def mmss(t):
    t = max(0.0, t)
    return f"{int(t // 60)}:{t % 60:04.1f}"


# ---------------------------------------------------------------------------------------------------------------
# The built-in game timer (user 2026-11-13: 「做一个游戏内置计时器，放干员时时间流速明显放缓，暂停时时间暂停」).
# The two buttons at the top right of the battle HUD say how fast game time runs, without any OCR:
#     pause button  II bright = running      ▶ bright = paused       greyed = a card is held up / being placed
#     speed button  1X / 2X bright           greyed (>>>) = bullet time (a card held up, or a field unit selected)
# Measured on 56 recorded battles (dev/tools/rate_states.py): running 1.0 / 2.0 game seconds per wall second,
# bullet time 0.2 per wall second at 1X and at 2X alike, paused 0.  The timer integrates that rate over wall time.
SLOW = 0.2
SPEED_BOX = (1060, 14, 76, 72)     # x, y, w, h at 1280x720
PAUSE_BOX = (1168, 14, 76, 72)
TIMER_BREAK = 120.0                # no reading for this long: the stretch is not counted (and is reported)
_HUD_TPL = None


def _hud_tpl():
    global _HUD_TPL
    if _HUD_TPL is None:
        import os
        import cv2
        import numpy as np
        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tpl_hud")
        out = {}
        for name in ("speed_1X", "speed_2X", "pause_run", "pause_play"):
            try:
                img = cv2.imdecode(np.fromfile(os.path.join(base, name + ".png"), np.uint8), cv2.IMREAD_GRAYSCALE)
            except Exception:
                img = None
            if img is not None:
                out[name] = img > 127
        _HUD_TPL = out
    return _HUD_TPL


def hud_buttons(frame):
    """(speed, pause): speed '1X' | '2X', pause 'run' | 'play'; 'none' = the button is greyed / not there;
    '?' = something bright that is not the icon (not the battle HUD, or a flash behind the button)."""
    tpl = _hud_tpl()
    out = []
    for key, (x, y, w, h) in (("speed", SPEED_BOX), ("pause", PAUSE_BOX)):
        seg = frame[y:y + h, x:x + w]
        if seg.shape[:2] != (h, w):
            return "?", "?"
        m = seg.min(axis=2) >= 200
        n = int(m.sum())
        if n < 20:
            out.append("none")
            continue
        best = ("?", 0.0)
        for name, t in tpl.items():
            if not name.startswith(key) or t.shape != m.shape:
                continue
            u = int((m | t).sum())
            sc = int((m & t).sum()) / float(u) if u else 0.0
            if sc > best[1]:
                best = (name.split("_", 1)[1], sc)
        out.append(best[0] if best[1] >= 0.5 else "?")
    if out[0] in ("1X", "2X") and out[1] in ("none", "?") and "pause_run" in tpl and "pause_play" in tpl:
        # the speed label is lit but the pause icon is not at full white: it is fading in (battle start, 枝头陷阱
        # 11-11 16:20:12: icon level 175) or something bright sits behind it.  Decide by which shape stands out.
        x, y, w, h = PAUSE_BOX
        seg = frame[y:y + h, x:x + w].min(axis=2).astype("int32")
        run, play = tpl["pause_run"], tpl["pause_play"]
        a, b = seg[run & ~play], seg[play & ~run]
        bg = seg[~(run | play)]
        if a.size and b.size and bg.size:
            a, b, bg = float(a.mean()), float(b.mean()), float(bg.mean())
            if a - bg >= 90 and a - b >= 60:
                out[1] = "run"
            elif b - bg >= 90 and b - a >= 60:
                out[1] = "play"
    return out[0], out[1]


def time_state(frame, was_paused=False, recent=False):
    """How fast game time runs in this frame -> None (not a battle HUD / not readable) or
    {"rate": game seconds per wall second, "state": '暂停' | '子弹时间' | '1X' | '2X', "paused", "speed", "sure"}.
    was_paused: the last definite reading of the pause button (both buttons are greyed while a card is being
    dragged or its direction picked; a game paused before that stays paused through it).
    recent: a definite battle reading was made a moment ago (then two greyed buttons are enough)."""
    speed, pause = hud_buttons(frame)
    if "?" in (speed, pause):
        return None
    # "sel": a field unit is selected (its panel is open) = the pause button is lit while the speed button is greyed
    if pause == "play":
        return {"rate": 0.0, "state": "暂停", "paused": True, "speed": speed if speed != "none" else None, "sure": True,
                "sel": speed == "none"}
    if pause == "run":
        if speed == "none":
            return {"rate": SLOW, "state": "子弹时间", "paused": False, "speed": None, "sure": True, "sel": True}
        return {"rate": 2.0 if speed == "2X" else 1.0, "state": speed, "paused": False, "speed": speed, "sure": True, "sel": False}
    if speed != "none":
        return None                                       # a speed label without the pause button: not the battle HUD
    if not recent and cost_bar(frame)[1] not in ("ok", "dim", "max", "locked"):
        return None                                       # both greyed and no cost bar: not a battle
    if was_paused:
        return {"rate": 0.0, "state": "暂停", "paused": True, "speed": None, "sure": False}
    return {"rate": SLOW, "state": "子弹时间", "paused": False, "speed": None, "sure": False}


class GameTimer:
    """Game seconds by integration: every reading of the HUD buttons says how fast time runs; between two readings
    half of the gap goes to each state (a switch happens somewhere in between: the error is at most
    |rate difference| x gap / 2, summed in `err`)."""

    def __init__(self, g0=0.0):
        self.g = self.g0 = float(g0)
        self.t = None               # wall time of the last reading
        self.t_sure = None          # ... of the last one with a lit button (II / ▶)
        self.rate = None
        self.state = None
        self.paused = False
        self.speed = None
        self.n = 0
        self.gap = 0.0              # longest gap between two readings (wall seconds)
        self.err = 0.0
        self.skipped = 0.0          # wall seconds in gaps too long to count
        self.changes = 0            # how often the state changed, or a frame could not be read
        self.seg_gap = 0.0          # longest gap between readings since the last mark()
        self.hist = deque(maxlen=3000)      # (wall time, game seconds, unit selected: True / False / None) per reading
        self.sure = False
        self.wall = {"暂停": 0.0, "子弹时间": 0.0, "1X": 0.0, "2X": 0.0}

    def tick(self, t, st):
        if st is None:
            self.changes += 1                             # unreadable: whatever happened here was not seen
            return self.g
        if self.t is not None:
            dt = t - self.t
            if dt < 0:
                return self.g                             # an older frame than the last one: ignore
            self.seg_gap = max(self.seg_gap, dt)
            if st["state"] != self.state:
                self.changes += 1
            if dt > TIMER_BREAK or (dt > 5.0 and not (self.sure and st.get("sure"))):
                self.skipped += dt
            elif dt > 0:
                self.g += 0.5 * dt * (self.rate + st["rate"])
                self.err += 0.5 * dt * abs(self.rate - st["rate"])
                self.wall[self.state] += 0.5 * dt
                self.wall[st["state"]] += 0.5 * dt
                self.gap = max(self.gap, dt)
        self.t, self.rate, self.state = t, st["rate"], st["state"]
        self.hist.append((t, self.g, st.get("sel")))
        self.sure = bool(st.get("sure"))
        if st.get("sure"):
            self.paused, self.t_sure = st["paused"], t
        if st.get("speed"):
            self.speed = st["speed"]
        self.n += 1
        return self.g

    def recent(self, t):
        return self.t_sure is not None and 0 <= t - self.t_sure < 3.0

    def g_at(self, t):
        """Game seconds at wall time t (between two readings: a straight line), None outside what was watched."""
        h = self.hist
        if not h or t < h[0][0] - 0.05 or t > h[-1][0] + 0.6:
            return None
        prev = None
        for i in range(len(h) - 1, -1, -1):
            if h[i][0] <= t:
                prev = i
                break
        if prev is None:
            return h[0][1]
        if prev == len(h) - 1:
            return h[prev][1] + (self.rate or 0.0) * max(0.0, t - h[prev][0])
        (t0, g0, _), (t1, g1, _) = h[prev], h[prev + 1]
        return g0 if t1 <= t0 else g0 + (g1 - g0) * (t - t0) / (t1 - t0)

    def sel_at(self, t, tol=0.45):
        """Was a field unit selected at wall time t?  True / False from the reading nearest before t (within tol
        seconds), None when nothing was read then or the buttons were both greyed."""
        h = self.hist
        for i in range(len(h) - 1, -1, -1):
            if h[i][0] <= t:
                return h[i][2] if t - h[i][0] <= tol else None
            if h[i][0] < t - 60:
                break
        return None

    def closed_after(self, t, within=1.2):
        """After a tap at wall time t: did the unit panel go away?  True / False / None (not watched)."""
        seen = None
        for ht, _, sel in self.hist:
            if ht <= t + 0.08:
                continue
            if ht > t + within:
                break
            if sel is False:
                return True
            if sel is True:
                seen = False
        return seen

    def mark(self):
        """Called at every cost reading: the timer's value plus how well the stretch since the last mark was
        watched (the cost clock only cross-checks itself against stretches without a change of state)."""
        q = {"g": self.g, "changes": self.changes, "seg_gap": self.seg_gap, "state": self.state, "rate": self.rate, "sure": self.sure}
        self.seg_gap = 0.0
        return q

    def summary(self, cost_t=None):
        out = {"t": round(self.g, 2), "mmss": mmss(self.g), "state": self.state, "rate": self.rate, "speed": self.speed,
               "paused": self.paused, "n": self.n, "gap": round(self.gap, 2), "err": round(self.err, 2),
               "wall": {k: round(v, 1) for k, v in self.wall.items()}, "skipped": round(self.skipped, 1)}
        if cost_t is not None:
            out["drift"] = round(self.g - cost_t, 2)      # timer minus cost clock (cost made by skills shows up here)
        return out


def tick(e, frame, t=None):
    """One reading for the running battle's timer (called for every screenshot the daemon takes during a battle,
    and by its background sampler).  Never raises; -> the time state or None."""
    try:
        ck = clock_of(e)
        tm = getattr(ck, "timer", None) if ck is not None else None
        t = now(e) if t is None else t
        st = time_state(frame, tm.paused if tm is not None else False, tm.recent(t) if tm is not None else False)
        if st is not None:
            if st["sure"]:
                e.gt_seen = time.time()                   # a battle HUD is on screen: the sampler keeps going
            if tm is not None:
                tm.tick(t, st)
        return st
    except Exception:
        return None


def clock_at(e, t):
    """The cost clock at an earlier wall time t (a touch): now's value minus what the built-in timer counted
    since.  None when the timer did not watch that moment."""
    ck = clock_of(e)
    tm = getattr(ck, "timer", None) if ck is not None else None
    if tm is None:
        return None
    g = tm.g_at(t)
    if g is None:
        return None
    return round(max(0.0, ck.T - (tm.g - g) * ck.regen()), 2)


def timer_line(ck):
    """The timer as one line for `see` / `field` / `clock` (None when there is no timer)."""
    g = (ck or {}).get("gtimer")
    if not g:
        return None
    w = g["wall"]
    s = (f"内置计时≈{g['mmss']} (读右上角的暂停/倍速按钮按流速累计: 现在{g['state'] or '?'}"
         f" | 墙上时间里 暂停{w['暂停']:.1f}秒 子弹时间{w['子弹时间']:.1f}秒 1X {w['1X']:.1f}秒 2X {w['2X']:.1f}秒"
         f" | 读了{g['n']}次, 最长间隔{g['gap']:.1f}秒, 误差≤±{g['err']:.1f}秒")
    if g.get("drift") is not None:
        s += f" | 比费用计时{'快' if g['drift'] >= 0 else '慢'}{abs(g['drift']):.1f}秒"
    if g.get("skipped"):
        s += f" | ⚠有{g['skipped']:.0f}秒没有读屏, 没算进去"
    return s + ")"


class DpClock:
    """Feed it every cost reading of one battle; `T` is the game time in seconds since the cost started ticking."""

    def __init__(self, key=None, init=None):
        self.key = key
        self.init = init            # the stage's starting cost from the level data (None = unknown)
        self.d0_src = None
        self.d0 = None              # cost at the start
        self.spent = 0.0            # cost paid for deployments (and anything else that took cost away)
        self.back = 0.0             # cost that did not come from time: retreat refunds, skills / talents / relics
        self.extra = 0.0            # seconds taken from the wall clock while the cost sat at the cap
        self.last = None            # last accepted reading: dict(t, d, exact, cost, cards)
        self.hold = None            # a drop nothing explains yet (one misread digit looks like this)
        self.rates = deque(maxlen=9)
        self.events = []
        self.units = {}             # (r, c) -> {"name", "T", "T_lo"}: when each unit was first seen
        self.left = []              # units that left: {"tile", "name", "T"}
        self.T = 0.0
        self.late = False           # the first reading was not at the start of the battle
        self.n = 0
        self.exact = False
        self.capped = False
        self.t_wall = None
        self.kills = None
        self.T_prev = 0.0           # clock at the reading before this one (an event seen now happened after it)
        self.speed_seen = None      # game speed while the rate samples were taken
        self.timer = None           # GameTimer of this battle (zero = this clock's zero)
        self.k_dd = self.k_dg = 0.0  # natural cost gain / timer seconds over the same stretches -> cost per game second
        self.cap_src = None         # what the time at the cost cap was taken from: '内置计时' | '墙上时钟'
        self.locked = False         # the cost is sealed right now (it does not regenerate)
        self.k_samples = deque(maxlen=41)   # cost per game second in clean running stretches
        self.k = None               # ... the value they agree on (None = not known well enough to check against)
        self.k_rej = deque(maxlen=41)       # samples away from it, and since when nothing but those came
        self.k_rej_t = None
        self.resid = 0.0            # cost gained beyond what the game time explains, not booked yet
        self.checked = 0.0          # cost booked as 额外回费 by the cross-check with the timer

    # ---- helpers
    def rate(self, speed=None, paused=False):
        """Cost per wall second right now (≈ game speed x regen bonus; 0 while paused)."""
        if paused:
            return 0.0
        now = 2.0 if speed and str(speed).upper().startswith("2") else (1.0 if speed else None)
        live = [r for r in self.rates if r > 0.3]
        if live:
            live.sort()
            r = live[len(live) // 2]
            if now and self.speed_seen and now != self.speed_seen:
                r *= now / self.speed_seen                # the speed button was pressed since the samples
            return min(r, MAX_RATE)
        return now or 1.0

    def regen(self):
        """Cost per game second (1 unless the stage / a relic changes it), from stretches both clocks measured."""
        return self.k if self.k is not None else 1.0

    def _regen_sample(self, t, ratio):
        """One clean running stretch gave `ratio` cost per game second.  Both tails lie: a skill adds cost on top
        (too high), a slow-down between two readings that nobody saw takes some away (too low).  The regen is where
        most samples sit: at least 8 of them, 60% inside one 10%-wide band; until then it counts as unknown and
        nothing is checked against it.  Once known, samples away from it are set aside; if nothing else comes for
        a minute the value is learnt again from those."""
        k = self.k
        if k is not None and not (0.85 * k <= ratio <= 1.2 * k):
            self.k_rej.append(ratio)
            if self.k_rej_t is None:
                self.k_rej_t = t
            if t - self.k_rej_t < 60.0 or len(self.k_rej) < 8:
                return
            self.k_samples = deque(self.k_rej, maxlen=41)
            self.k_rej.clear()
        else:
            self.k_samples.append(ratio)
        self.k_rej_t = None
        v = sorted(self.k_samples)
        if len(v) < 8:
            return
        best = max(((sum(1 for x in v if lo <= x <= lo * 1.1), lo) for lo in v), key=lambda c: c[0])
        if best[0] < 0.6 * len(v):
            self.k = None
            return
        band = [x for x in v if best[1] <= x <= best[1] * 1.1]
        med = band[len(band) // 2]
        self.k = 1.0 if abs(med - 1.0) < 0.08 else (med if 0.4 <= med <= 2.5 else None)

    def _cross(self, t, dt, dd, T_before, q, q0):
        """Both clocks watched this stretch and the game's time rate did not change in it: cost that came on top
        of what the game time explains was made by a skill / talent, not by time (桃金娘's skill: 14 cost in 8 s
        would otherwise put the clock 14 s ahead).  It is booked once 0.8 has piled up; cost that came *slower*
        than the time explains is left alone."""
        dg = q["g"] - q0["g"]
        if q["rate"] >= 1.0 and dg > 0.2:
            self._regen_sample(t, dd / dg)
        if self.k is None:
            return
        if q["rate"] < 1.0 and q["seg_gap"] > 0.4:
            return                                        # a slow stretch must be watched closely: letting a card go
                                                          # and picking the next one inside the gap looks like extra cost
        if not q["sure"]:                                 # greyed buttons: paused or bullet time, take the faster one
            dg = max(dg, SLOW * dt)
        off = dd - self.regen() * dg
        if off < 0.12:
            self.resid = max(0.0, self.resid + min(off, 0.0)) * (0.6 if off > -0.12 else 1.0)
            return
        self.resid += off
        if self.resid < 0.8:
            return
        amount, self.resid = self.resid, 0.0
        self.back += amount
        self.checked += amount
        last = self.events[-1] if self.events else None
        if last is not None and last.get("src") == "内置计时核对" and t - last["wall"] <= 4.0:
            last["amount"] = round(last["amount"] + amount, 1)
            last["wall"], last["T"] = t, round(max(T_before, self.T), 2)
        else:
            ev = self._event("额外回费", amount, t, T_before, note="费用涨得比游戏时间快: 技能 / 天赋回的费(用内置计时核对出来的)")
            ev["src"] = "内置计时核对"

    def _gain(self, dt, speed, paused, g, L):
        """Cost that regeneration added over the last gap, when the number itself cannot tell (cost at the cap)."""
        if g is not None and L.get("g") is not None:
            self.cap_src = "内置计时"
            return min(max(0.0, g - L["g"]), 2.05 * dt + 1.0) * self.regen()   # (a guard against a runaway value only:
                                                                                # the two time stamps may be a little apart)
        self.cap_src = "墙上时钟"
        return self.rate(speed, paused) * dt

    @staticmethod
    def _cards(cards):
        """[(label, cost)] of a deploy-bar reading, None when the bar could not be read."""
        if cards is None:
            return None
        return [((c.get("name") or ROLE_CN.get(c.get("role"), c.get("role")) or "?"), c.get("cost")) for c in cards]

    @staticmethod
    def _gone(before, after):
        """Cards of `before` that are missing in `after` (multiset by label)."""
        if before is None or after is None:
            return None
        rest = list(after)
        out = []
        for lab, cost in before:
            hit = next((x for x in rest if x[0] == lab), None)
            if hit is not None:
                rest.remove(hit)
            else:
                out.append((lab, cost))
        return out

    def _match(self, gone, obs, dt, tol):
        """The departed card(s) whose cost explains a drop of `obs` (cost regenerates during the gap)."""
        if not gone:
            return None
        cands = [[g] for g in gone if g[1] is not None]
        cands += [[a, b] for i, a in enumerate(gone) for b in gone[i + 1:] if a[1] is not None and b[1] is not None]
        best = None
        for c in cands:
            cost = sum(x[1] for x in c)
            if cost - MAX_RATE * dt - tol - 0.4 <= obs <= cost + tol + 0.4:
                err = abs(cost - obs - self.rate() * dt)
                if best is None or err < best[0]:
                    best = (err, c)
        return best[1] if best else None

    def _event(self, kind, amount, t, T_lo, names=None, note=None):
        ev = {"kind": kind, "amount": round(amount, 1), "T": round(self.T, 2), "T_lo": round(T_lo, 2), "wall": t}
        if names:
            ev["names"] = names
        if note:
            ev["note"] = note
        self.events.append(ev)
        return ev

    def _cancel_pair(self, ev):
        """A misread digit shows up as a jump and a drop of the same size a moment apart: forget both."""
        opp = {"扣费": ("额外回费", "返还"), "额外回费": ("扣费",), "返还": ("扣费",)}.get(ev["kind"])
        if not opp:
            return
        for old in reversed(self.events[:-1]):
            if ev["wall"] - old["wall"] > 6:
                break
            if old["kind"] in opp and abs(old["amount"] - ev["amount"]) <= 2.5 and not old.get("names") and not ev.get("names"):
                self.events.remove(old)
                self.events.remove(ev)
                self.events.append({"kind": "误读已抵消", "amount": ev["amount"], "T": ev["T"], "T_lo": old["T_lo"], "wall": ev["wall"]})
                return

    # ---- the one entry point
    def update(self, t, cost, frac=None, cards=None, paused=False, speed=None, units=None, at_start=True, g=None, locked=False, gq=None):
        """t: wall seconds; cost: the integer on screen; frac: cost_bar() fraction or None; cards: deploy bar
        [{name, role, cost}] or None if it was not readable; units: [(r, c, name)] on the field or None."""
        if cost is None:
            return self.summary()
        self.n += 1
        self.t_wall = t
        exact = frac is not None
        d = cost + (frac if exact else 0.5)
        if cost >= CAP:
            d, exact = float(CAP), True                   # full: the bar shows MAX, the value is exactly the cap
        cards = self._cards(cards)
        if self.last is None:
            # the start cost is a whole number.  Read at the very start it is the number on screen; a first reading
            # that comes a moment late (2x speed: +2 a second) is corrected with the stage's own starting cost
            if at_start and self.init is not None and 0 <= cost - self.init <= 4:
                self.d0, self.d0_src = float(self.init), "关卡数据"
            else:
                self.d0, self.d0_src = float(cost), "第一次读数"
            self.late = not at_start
            self.last = {"t": t, "d": d, "exact": exact, "cost": cost, "cards": cards, "g": g, "locked": locked, "gq": gq}
            self.locked = locked
            self.T = max(0.0, d - self.d0) if (exact or self.d0 != cost) else 0.0
            self.exact = exact
            self._units(units, self.T)
            return self.summary()
        L = self.last
        dt = max(t - L["t"], 0.0)
        dd = d - L["d"]
        tol = 0.25 if (exact and L["exact"]) else 1.1
        T_before = self.T
        self.T_prev = T_before
        gone = self._gone(L["cards"], cards)
        back = self._gone(cards, L["cards"])              # cards that came back to the bar (retreat / death)
        accept = True
        self.capped = cost >= CAP
        self.locked = locked
        stuck = cost >= CAP or locked                     # the cost does not follow time now
        was = L["cost"] >= CAP or bool(L.get("locked"))   # ... nor did it at the last reading
        if stuck and not dd < -(tol + 0.35):
            # at the cap / while sealed the cost says nothing: time = what regeneration would have added, from the
            # built-in timer (or, without one, the wall clock)
            gain = self._gain(dt, speed, paused, g, L)
            if locked and dd > gain + tol + 0.6:          # sealed, yet it rose: a refund, not time
                self.back += dd - gain
                self.T = d - self.d0 + self.spent - self.back + self.extra
                self._event("返还" if back else "额外回费", dd - gain, t, T_before, names=[x[0] for x in back] if back else None)
            else:
                self.extra += max(0.0, gain - max(dd, 0.0))
                self.T = d - self.d0 + self.spent - self.back + self.extra
        elif dd < -(tol + 0.35):
            obs = -dd
            pick = self._match(gone, obs, dt, tol)
            if pick:
                self.hold = None
                paid = sum(x[1] for x in pick)
                self.spent += paid
                if was or stuck:                          # it sat full / sealed until the deploy: that wait is not in the cost
                    self.extra += max(0.0, self._gain(dt, speed, paused, g, L) - (d - (L["d"] - paid)))
                self.T = d - self.d0 + self.spent - self.back + self.extra
                self._event("部署", sum(x[1] for x in pick), t, T_before, names=[x[0] for x in pick])
            elif self.hold is None:
                # nothing left the bar: wait for the next reading before believing it (18 read as 1 looks like this)
                self.hold = {"t": t, "obs": obs}
                accept = False
                self.T = T_before + min(self.rate(speed, paused) * dt, MAX_RATE * dt)
            else:
                self.hold = None
                amount = obs + self.rate(speed, paused) * dt
                amount = round(amount) if not (exact and L["exact"]) else amount
                self.spent += amount
                self.T = d - self.d0 + self.spent - self.back + self.extra
                ev = self._event("扣费", amount, t, T_before, note="没有卡片离开部署栏(或部署栏没读到)")
                self._cancel_pair(ev)
        else:
            self.hold = None
            nat = MAX_RATE * dt + tol + 0.35
            if dd > nat:
                jump = dd - self.rate(speed, paused) * dt
                self.back += jump
                self.T = d - self.d0 + self.spent - self.back + self.extra
                ev = self._event("返还" if back else "额外回费", jump, t, T_before,
                                 names=[x[0] for x in back] if back else None)
                self._cancel_pair(ev)
            else:
                if exact and L["exact"] and 0.25 <= dt <= 6 and cost < CAP and L["cost"] < CAP:
                    self.rates.append(dd / dt)
                    q0 = L.get("gq")
                    if (gq and q0 and dt <= 2.0 and gq["changes"] == q0["changes"] and gq["seg_gap"] <= 0.8
                            and gq["state"] == q0["state"] and not was and self.hold is None):
                        self._cross(t, dt, dd, T_before, gq, q0)
                    if speed:
                        self.speed_seen = 2.0 if str(speed).upper().startswith("2") else 1.0
                if was:                                   # the seal just ended: the last gap is still the timer's
                    self.extra += max(0.0, self._gain(dt, speed, paused, g, L) - max(dd, 0.0))
                self.T = d - self.d0 + self.spent - self.back + self.extra
        if accept:
            self.last = {"t": t, "d": d, "exact": exact, "cost": cost, "cards": cards if cards is not None else L["cards"], "g": g, "locked": locked, "gq": gq}
            self.exact = exact
        if self.T < T_before:                             # game time never runs backwards (half-point jitter)
            self.T = T_before
        self._units(units, T_before)
        return self.summary(speed, paused)

    def mark_late(self):
        """Units already stood on the field at the very first reading: the battle did not start just now."""
        if self.n == 1 and self.last is not None:
            self.late = True
            if self.d0_src == "关卡数据":
                self.d0, self.d0_src = float(self.last["cost"]), "第一次读数"
                self.T = max(0.0, self.last["d"] - self.d0) if self.last["exact"] else 0.0

    def _units(self, units, T_lo, pre=False):
        """units: [(r, c, name)] or [(r, c, name, kind)], kind = 干员 / 召唤物 / 部署栏召唤物.
        pre: they already stood there at the first reading of a battle that had begun (not an arrival)."""
        if units is None:
            return
        now = {(u[0], u[1]): (u[2], u[3] if len(u) > 3 else None) for u in units}
        for tile, (name, kind) in now.items():
            u = self.units.get(tile)
            if u is None:
                self.units[tile] = {"name": name, "kind": kind, "T": round(self.T, 2), "T_lo": round(T_lo, 2), "miss": 0,
                                    "seen": self.T, "pre": bool(pre)}
            else:
                u["miss"], u["seen"] = 0, self.T
                if name and not u["name"]:
                    u["name"] = name
                if kind:
                    u["kind"] = kind                      # the tracker may re-classify (summon <-> operator) later
        for tile in list(self.units):
            if tile not in now:
                u = self.units[tile]
                u["miss"] += 1
                if u["miss"] == 1:
                    u["gone"] = self.T                    # first reading without it
                if u["miss"] >= 3:                        # three reads in a row without it: it really left
                    self.left.append({"tile": list(tile), "name": u["name"], "kind": u.get("kind"), "pre": u.get("pre", False), "T_in": u["T"],
                                      "T_in_lo": u["T_lo"], "T_lo": round(u["seen"], 2), "T": round(u["gone"], 2)})
                    del self.units[tile]

    def summary(self, speed=None, paused=False):
        d = self.last["d"] if self.last else None
        tm = self.timer
        return {"gtimer": tm.summary(self.T) if tm is not None else None, "cap_src": self.cap_src, "regen": round(self.regen(), 2),
                "locked": self.locked, "checked": round(self.checked, 1), "regen_n": len(self.k_samples), "regen_known": self.k is not None,
                "rate_now": round(tm.rate * self.regen(), 2) if (tm is not None and tm.rate is not None) else None,
                "t": round(self.T, 2), "t_prev": round(self.T_prev, 2), "rate_n": sum(1 for r in self.rates if r > 0.3),
                "mmss": mmss(self.T), "dp": round(d, 2) if d is not None else None,
                "dp0": self.d0, "dp0_src": self.d0_src, "spent": round(self.spent, 1), "back": round(self.back, 1), "cap_s": round(self.extra, 1),
                "rate": round(self.rate(speed, paused), 2), "exact": self.exact, "late": self.late, "capped": self.capped,
                "hold": bool(self.hold), "n": self.n, "events": self.events[-16:],
                "units": [{"r": k[0], "c": k[1], "name": v["name"], "kind": v.get("kind"), "t": v["T"], "t_lo": v["T_lo"], "pre": v.get("pre", False)}
                          for k, v in self.units.items()],
                "left": self.left[-20:]}


# ---------------------------------------------------------------------------------------------------------------
def _attr(e):
    return "dp_clock" if getattr(e, "frozen", None) is None else "dp_clock_offline"


def now(e):
    """Wall time of the frame being read: the recording's own time for an offline `load`."""
    if getattr(e, "frozen", None) is not None:
        ft = getattr(e, "frozen_t", None)
        if ft is not None:
            return ft
        return time.time()
    ft = getattr(e, "frame_t", None)                      # when the live frame in hand was taken (arkd.Engine.cap)
    t = time.time()
    return ft if ft is not None and 0 <= t - ft <= 3.0 else t


def clock_of(e):
    return getattr(e, _attr(e), None)


def kills_fix(e, s):
    """'12/365250', '10/362': the kill target ran into the life icon next to it (live 11-13 未来见闻: the new "target"
    restarted both clocks mid-battle).  A target that is this battle's target with digits stuck on is cut back;
    with no target known yet one of 4+ digits (or above 250) keeps its first two digits (three if those are below
    the kills).  -> the corrected "done/total" (or s unchanged)."""
    m = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", str(s or ""))
    if not m:
        return s
    done, total = m[1], m[2]
    ck = clock_of(e)
    known = str(ck.key[2]) if ck is not None and ck.key[2] is not None and ck.t_wall is not None and abs(now(e) - ck.t_wall) < 120 else None
    if known and total != known and total.startswith(known) and int(known) >= int(done):
        return f"{done}/{known}"
    if len(total) >= 4 or int(total) > 250:
        cut = total[:2] if int(total[:2]) >= int(done) else total[:3]
        if int(cut) >= int(done):
            return f"{done}/{cut}"
    return s


def note_life(e, life):
    """The life counter of this battle: every drop is a leak (or damage to the protect point), kept with the battle
    time on this battle's clock.  A drop is believed once the next read shows it too; a read that jumps back up
    takes the unconfirmed one away again (a misread digit).  -> the leak list (may be empty)."""
    ck = clock_of(e)
    if ck is None:
        return []
    leaks = ck.__dict__.setdefault("leaks", [])
    try:
        n = int(life)
    except (TypeError, ValueError):
        return leaks
    prev = getattr(ck, "life", None)
    if prev is None:
        ck.life = n
    elif n < prev:
        leaks.append({"wall": now(e), "T": round(ck.T, 2), "from": prev, "to": n, "n": prev - n, "sure": False})
        ck.life = n
    elif n == prev:
        if leaks and not leaks[-1]["sure"]:
            leaks[-1]["sure"] = True
    elif leaks and not leaks[-1]["sure"] and leaks[-1]["from"] == n:
        leaks.pop()                                       # back up to what it was: that drop was a misread
        ck.life = n
    return leaks


def leak_line(e, protect=None):
    """The `see` line for the leak log (None when nothing leaked)."""
    ck = clock_of(e)
    leaks = getattr(ck, "leaks", None) if ck is not None else None
    if not leaks:
        return None
    where = ""
    if protect:
        where = (f" | 保护点在 {protect[0][0]},{protect[0][1]}" if len(protect) == 1
                 else " | 保护点有" + " ".join(f"{r},{c}" for r, c in protect) + "(漏进哪一个分不出)")
    return ("漏怪记录(生命值每掉一次记一条; 时间=战斗时间): "
            + " | ".join(f"{mmss(v['T'])} 生命{v['from']}→{v['to']}" + ("" if v["sure"] else "(刚读到, 下一次读数确认)") for v in leaks[-8:])
            + where)


def observe(e, frame, cost, cards=None, paused=False, speed=None, units=None, kills=None, stage=None, seq=None, t=None):
    """Update this battle's clock with one screen reading and return its summary (None if no cost was read).
    A new clock starts when the stage / loading-card counter / kill target changes, the kill count goes down,
    time goes backwards or two minutes passed without a battle reading."""
    frac, why = cost_bar(frame)
    if cost is None or why in ("nohud", "size"):
        # no cost number, or no cost bar under it: not the battle HUD (live 11-11: the 任务 page had a digit in the
        # cost box and a clock was started from it)
        ck = clock_of(e)
        return ck.summary(speed, paused) if ck is not None else None
    t = now(e) if t is None else t
    done = total = None
    if kills:
        m = re.match(r"(\d+)\s*/\s*(\d+)", str(kills_fix(e, kills)))
        if m:
            done, total = int(m[1]), int(m[2])
    key = (stage, seq, total)
    ck = clock_of(e)
    fresh = ck is None or ck.t_wall is None or t < ck.t_wall - 1 or t - ck.t_wall > 120
    if not fresh:
        if ck.key[0] != key[0] or ck.key[1] != key[1] or (total is not None and ck.key[2] is not None and total != ck.key[2]):
            fresh = True
        elif done is not None and getattr(ck, "kills", None) is not None and done < ck.kills:
            fresh = True
    if fresh:
        ck = DpClock(key, (stage_cost(stage) or {}).get("init"))
        setattr(e, _attr(e), ck)
    if ck.key[2] is None and total is not None:
        ck.key = (ck.key[0], ck.key[1], total)
    if done is not None:
        ck.kills = done
    at_start = (done in (None, 0)) and not units
    locked = why == "locked"
    if not locked and ck.last is not None and ck.last.get("locked") and frac == 0.0 and int(cost) == ck.last["cost"]:
        locked, frac = True, None                         # the sealed bar dimmed by bullet time looks like an empty one
    tm, g, gq = ck.timer, None, None
    live = getattr(e, "frozen", None) is None
    if live:
        e.gt_until = time.time() + 20.0                   # a battle is being read: the daemon's sampler may run
    if tm is not None:
        if not (live and getattr(e, "gt_frame", None) == id(frame)):
            tm.tick(t, time_state(frame, tm.paused, tm.recent(t)))   # (live frames are ticked when they are taken)
        gq = tm.mark()
        g = gq["g"]
    out = ck.update(t, int(cost), frac, cards, paused=paused, speed=speed, units=units, at_start=at_start, g=g, locked=locked, gq=gq)
    if tm is None:
        st0 = time_state(frame, bool(paused))
        if st0 is not None:
            tm = ck.timer = GameTimer(ck.T)               # the timer starts where the cost clock stands
            tm.tick(t, st0)
            if ck.last is not None:
                ck.last["gq"] = tm.mark()
                ck.last["g"] = tm.g
            out = ck.summary(speed, paused)
    out["bar"] = why
    return out


def note_units(e, units):
    """Tell this battle's clock who stands where after the same frame's field reading -> the refreshed summary.
    units: [(r, c, name, kind)] or None when the field could not be read this time."""
    ck = clock_of(e)
    if ck is None:
        return None
    if units is not None:
        first = ck.n == 1
        if first and any((u[3] if len(u) > 3 else None) != "召唤物" for u in units):
            ck.mark_late()
        ck._units(units, ck.T_prev, pre=first and ck.late)
    return ck.summary()


def skill_start(hist, lo, hi):
    """When a skill was switched on, from how its orange bar shrinks: hist = [(game time, fill 0-1)] of the reads
    since.  A timed skill's bar falls in a straight line from full, so the line's crossing of `full` is the start;
    it must land in [lo, hi] (the last charging read .. the first orange read) to be believed.  Ammo skills fall in
    steps and are left to the interval."""
    pts = [(t, f) for t, f in hist if t is not None and f is not None and f < 0.985]
    if len(pts) < 3 or pts[-1][0] - pts[0][0] < 2.0:
        return None
    n = float(len(pts))
    mt, mf = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
    var = sum((p[0] - mt) ** 2 for p in pts)
    if var <= 0:
        return None
    b = sum((p[0] - mt) * (p[1] - mf) for p in pts) / var
    a = mf - b * mt
    if b > -0.004 or max(abs(a + b * t - f) for t, f in pts) > 0.035:
        return None
    t0 = (1.0 - a) / b
    lo_ = lo if lo is not None else hi - 3.0
    if hi is None or not (lo_ - 0.1 <= t0 <= hi + 0.1):
        return None
    return round(min(max(t0, lo_), hi), 2)


def timeline(ck, skills=None, retreats=None):
    """Everything that happened, in order, each with the interval it happened in (between two screen readings):
    [{kind, r, c, name, lo, hi, est, sure}] — `sure` False = it may have happened before the previous main event
    (their intervals overlap), so the ORDER of those two is not known.  Summon appearances never make it unsure."""
    if not ck:
        return []
    ev = []
    spends = [e for e in ck.get("events", []) if e["kind"] == "部署"]
    used = set()

    def deploy_iv(lo, hi):
        # the cost drop of this deployment narrows it: the card was paid between those two readings
        for i, s in enumerate(spends):
            if i not in used and s["T_lo"] <= hi + 0.01 and s["T"] >= lo - 0.01:
                used.add(i)
                return max(lo, s["T_lo"]), min(hi, s["T"])
        return lo, hi

    ins = [dict(u, _in=True) for u in ck.get("units", [])] + \
          [{"r": u["tile"][0], "c": u["tile"][1], "name": u["name"], "kind": u.get("kind"), "t": u["T_in"],
            "t_lo": u.get("T_in_lo", u["T_in"]), "pre": u.get("pre", False), "_in": True} for u in ck.get("left", [])]
    for u in sorted(ins, key=lambda u: u["t"]):
        summon = u.get("kind") == "召唤物"
        if u.get("pre"):                                  # not an arrival: it was there before the first reading
            ev.append({"kind": "开始读时已在场", "r": u["r"], "c": u["c"], "name": u.get("name"), "lo": u["t"], "hi": u["t"], "minor": True})
            continue
        lo, hi = (u["t_lo"], u["t"]) if summon else deploy_iv(u["t_lo"], u["t"])
        ev.append({"kind": "召唤物出现" if summon else ("部署(召唤物卡)" if u.get("kind") == "部署栏召唤物" else "部署"),
                   "r": u["r"], "c": u["c"], "name": u.get("name"), "lo": lo, "hi": hi, "minor": summon})
    for u in ck.get("left", []):
        summon = u.get("kind") == "召唤物"
        ev.append({"kind": "召唤物消失" if summon else "离场", "r": u["tile"][0], "c": u["tile"][1], "name": u.get("name"),
                   "lo": u["T_lo"], "hi": u["T"], "minor": summon})
        for rp in retreats or []:
            # the user pressed this unit's retreat button a moment before it was gone (arktouch)
            if [rp.get("r"), rp.get("c")] == list(u["tile"]) and rp.get("gt_touch") is not None \
                    and u["T_lo"] - 4.0 <= rp["gt_touch"] <= u["T"] + 1.0:
                ev[-1]["retreat"] = rp["gt_touch"]
    for s in skills or []:
        if s.get("gt") is None:
            continue
        lo = s.get("gt_lo") if s.get("gt_lo") is not None else s["gt"]
        ev.append({"kind": "开技能", "r": s["r"], "c": s["c"], "name": s.get("name"), "lo": lo, "hi": s["gt"],
                   "est": s.get("gt_est"), "manual": s.get("manual"), "minor": False,
                   "skill_kind": s.get("kind"), "dur": s.get("dur"), "end": s.get("gt_end"),
                   "conf": s.get("conf"), "gt_touch": s.get("gt_touch")})
    for e in ev:
        if e.get("est") is None:
            e["est"] = round((e["lo"] + e["hi"]) / 2.0, 2)
    ev.sort(key=lambda e: (e["est"], e["hi"]))
    prev = None
    for e in ev:
        e["sure"] = True
        if e["minor"]:
            continue
        if prev is not None and e["lo"] < prev["hi"] - 0.01 and not (e["r"], e["c"]) == (prev["r"], prev["c"]):
            # same-tile events are ordered by logic (it comes on before it does anything); others only by time
            e["sure"] = False
        prev = e
    for e in ev:
        e.pop("minor", None)
    return ev


def timeline_lines(tl, limit=40):
    out = []
    for e in tl[-limit:]:
        when = mmss(e["hi"]) if e["hi"] - e["lo"] < 0.25 else f"{mmss(e['lo'])}~{mmss(e['hi'])}"
        if e["kind"] == "开技能" and e.get("est") is not None and e["hi"] - e["lo"] >= 0.25:
            when += f"(约{mmss(e['est'])})"
        who = f"{e['r']},{e['c']}" + (f"={e['name']}" if e.get("name") else "")
        out.append(f"{when} {e['kind']} {who}" + ("(手动)" if e.get("manual") else "")
                   + ("" if e["sure"] else "  ⚠和上一条谁先谁后没看清(发生在同两次读屏之间)")
                   + ((" [瞬发]" if e.get("skill_kind") == "瞬发" else "")
                      + (f" [持续约{e['dur']:.0f}秒, 到{mmss(e['end'])}结束]" if e.get("dur") is not None and e.get("end") is not None else "")
                      + ((" [点按+技力条" + (f", 点按在{mmss(e['gt_touch'])}" if e.get("gt_touch") is not None else "") + "]")
                         if e.get("conf") == "点按+技力条" else " [仅点按: 点了干员再点技能键, 没读到技力条]" if e.get("conf") == "仅点按" else "")
                      if e["kind"] == "开技能" else "")
                   + (f" [用户点了撤退键, 在{mmss(e['retreat'])}]" if e.get("retreat") is not None else ""))
    return out


def wait_until(read, sleep, mono, target, timeout=180.0):
    """Block until the cost clock reaches `target` game seconds.  read() -> clock summary or None; sleep(s);
    mono() -> wall seconds.  The last stretch is slept through at the measured cost rate (a read costs time too),
    but only once that rate has been measured; before that it just polls.  -> (summary, 'ok' | 'timeout' | 'nocost')"""
    t0, miss, ck = mono(), 0, None
    while True:
        s = read()
        if s is None or s.get("dp") is None:
            miss += 1
            if miss >= 15:
                return ck, "nocost"
            sleep(0.15)
        else:
            miss, ck = 0, s
            remain = target - s["t"]
            if remain <= 0.05:
                return s, "ok"
            rate = s.get("rate") or 0.0
            known = rate >= 0.3 and s.get("rate_n", 0) >= 2
            if s.get("rate_now") is not None:
                # the built-in timer knows how fast time runs right now; in bullet time / a pause it may change any
                # moment, so nothing is slept through there: just keep polling
                rate, known = s["rate_now"], s["rate_now"] >= 1.0
            if known:
                w = remain / rate
                if w <= 0.6:
                    sleep(max(0.0, w))
                    return dict(s, t=round(target, 2), predicted=True), "ok"
                sleep(min(w * 0.6, 1.5))
            else:
                sleep(0.1)
        if mono() - t0 > timeout:
            return ck, "timeout"


def line(ck):
    """One line for `see` / `field`."""
    if not ck or ck.get("dp") is None:
        return None
    s = (f"战斗时间≈{ck['mmss']} (费用计时={ck['t']}秒: 现在{ck['dp']:.1f} − 开局{ck['dp0']:.0f}"
         f"{'(第一次读数)' if ck.get('dp0_src') == '第一次读数' else ''} + 已花{ck['spent']:.0f}"
         + (f" − 返还/额外回费{ck['back']:.1f}" if ck["back"] else "")
         + (f" + 满费用期间按时钟{ck['cap_s']:.0f}秒" if ck["cap_s"] else "") + ")")
    s += f" | 回费≈{ck['rate']:.1f}/秒"
    if ck.get("checked"):
        s += f" | 其中{ck['checked']:.1f}费是技能/天赋回的(内置计时核对), 已不算时间"
    if ck.get("regen") and abs(ck["regen"] - 1.0) >= 0.08:
        s += f" | 这局每游戏秒回{ck['regen']:.2f}费(费用计时的单位是费用点, 内置计时才是秒)"
    if not ck["exact"]:
        s += " | 进度条这次没读到, 精度±0.5秒"
    if ck["late"]:
        s += " | ⚠第一次读数时战斗已经开始: 时间从那一刻算起"
    if ck["capped"]:
        s += " | ⚠费用已满99, 这段时间按墙上时钟估"
        if ck.get("cap_src") == "内置计时":
            s += "(已用内置计时折算暂停 / 子弹时间 / 倍速)"
    if ck.get("locked"):
        s += (" | ⚠费用被封住了(数字上有红条, 不回费): 这段时间按" + ("内置计时" if (ck.get("cap_src") == "内置计时" or (ck.get("cap_src") is None and ck.get("gtimer"))) else "墙上时钟") + "算")
    if ck["hold"]:
        s += " | 费用突然变少但没有卡片离栏: 等下一次读数确认"
    return s


def event_lines(ck, limit=8):
    if not ck:
        return []
    out = []
    for ev in ck["events"][-limit:]:
        who = "+".join(ev["names"]) if ev.get("names") else ""
        when = mmss(ev["T"]) if abs(ev["T"] - ev["T_lo"]) < 0.3 else f"{mmss(ev['T_lo'])}~{mmss(ev['T'])}"
        out.append(f"{when} {ev['kind']}{' ' + who if who else ''} {ev['amount']:g}费" + (f" ({ev['note']})" if ev.get("note") else ""))
    return out

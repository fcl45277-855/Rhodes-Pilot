"""DP clock (费用计时器, user idea 2026-11-11): battle time read off the deploy-cost counter.  stdlib only, no I/O.

    G(t)       = DP(t) - ledger(t) - DP0      DP the regen has produced since the battle started
    ledger(t)  = - card costs paid (the cost on the card when it left the bar: 召唤物 cards and raised redeploy
                 costs included) + retreat refunds + detected gains (vanguard skills, relics, ...) - unexplained drains
    dp_time(t) = G(t) / rate                  game seconds; rate = 1 DP per game second unless calibrated

DP regen runs on the game clock, so G needs no pause / 1x / 2x knowledge and is not fooled by the bullet time while a
card is lifted or its direction chosen (the wall-clock estimate counts that as full speed).  Run 12 evidence:
  * 遗忘时间: DP stayed 24 from the moment the 维什戴尔 card turned 可放 through 3.2 s of 2x wall time of drag +
    direction choice (frame 0004_084145.759_drag shows 24); the wall estimate gained 6.4 game s there.
  * 灌水贤者: the 凯尔希 cooldown timer (game seconds) went 66.1 -> 0.3 while DP went 19 -> 85 with nothing spent:
    1.003 DP per game second; while a card was lifted the timer ran at 0.14 of 2x speed (66.8 -> 66.6 in 0.72 s).

Observations = intervals on G at wall times:
  * HUD `费用=d` (see, every ~4 s): d <= DP < d+1; d >= 99 (cap) is a lower bound only.
  * the bar (every poll, ~0.7 s): a named card 可放 => DP >= its cost, 费用不够 => DP < its cost (uppers not used while
    剩余可放置 is 0).  A card turning 可放 pins G to its cost within one poll.
Filtering: a HUD read that contradicts the bar of its own screen and its neighbours is dropped; one that jumps / drops
beyond what the game can do (> 2.2 DP per wall second, any decrease) and reverts at the next read is an OCR misread;
a jump that persists is a gain (`refund` when a unit left in that gap, `vanguard` with a 先锋 on the field, else
`unexplained`), a persistent drop an unexplained drain: both go into the ledger and are logged.
Then G never decreases and grows at most 2.2 DP per wall second (forward + backward passes tighten every interval);
inside its interval the point estimate follows confirmed redeployment countdown deltas. Other intervals use the
tracker clock with pause, speed and drag adjustments. At the cap DP supplies no upper bound (`wall`).

Rate (stage / relic 回费 modifiers): fitted per battle from cooldown timers (game seconds) when they span >= 10 s,
else from quiet stretches (no spend, no pause, no drag, same HUD speed at both ends, uncapped) against
wall x speed; kept at 1.0 when the fit is within 12 %, clamped to [0.25, 4].

dp_time_source per event: `dp` (both neighbouring observations tight and <= 12 s apart), `mixed` (one side loose /
far / capped), `wall` (no DP bound: capped or no reads).  `dp_time_range` = the G interval at that time / rate.
"""
import bisect
import math

DP_CAP = 99
RATE_DEFAULT = 1.0          # DP per game second (Arknights default regen)
MAX_SPEED = 2.0             # fastest game speed
RATE_SLACK = 1.1            # growth bound = MAX_SPEED * rate * slack per wall second (+ display granularity)
DRAG_FACTOR = 0.15          # game speed while a card is lifted / its direction chosen (灌水贤者 run 12: 0.14)
TIGHT = 3.0                 # G interval width (DP) that still counts as a DP-anchored time
GAP_DP = 12.0               # wall s between neighbouring observations for a `dp` time
RATE_SNAP = 0.12            # |fit - 1| within this: keep 1.0
RATE_BOUNDS = (0.25, 4.0)
LOOKAHEAD = 2               # reads after a jump / drop that may still revert it (two misreads in a row happen)
TIMER_MIN_SPAN = 10.0       # game s of cooldown timers needed to calibrate from them
WALL_MIN_SPAN = 20.0        # game s of quiet stretches needed to calibrate from the wall clock
NO_SPEND = ("ocr_miss", "withdrawn")
INF = float("inf")


def _interp(xs, ys, x):
    if not xs:
        return 0.0
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect.bisect_right(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    if x1 - x0 < 1e-9:
        return y1
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def shape_series(clock, drag_at, measured_intervals=None):
    """Shape between DP anchors: measured timer deltas, otherwise rate with drag slow-down."""
    T, Wv, w, prev = [], [], 0.0, None
    for c in clock:
        t, g = c[0], c[1]
        if prev is not None:
            dg = max(0.0, g - prev[1])
            d0, d1 = drag_at.get(prev[0], False), drag_at.get(t, False)
            f = DRAG_FACTOR if (d0 and d1) else ((1.0 + DRAG_FACTOR) / 2.0 if (d0 or d1) else 1.0)
            w += (measured_intervals or {}).get((prev[0], t), dg * f)
        T.append(t)
        Wv.append(w)
        prev = (t, g)
    return T, Wv


def _named(c):
    return bool(c.get("name")) and c.get("name") != "?"


def bar_bounds(snap, left_zero=False):
    """(lo, hi) on DP from the bar of one read: 可放 named cards => DP >= cost, 费用不够 => DP < cost.  A 召唤物 card
    greys out for other reasons too (its summon already placed, 取景胜地 run 7 22:15:28 showed 召唤10 费用不够 at
    DP ~40): it only gives lower bounds."""
    lo, hi = None, None
    for c in snap.get("bar") or []:
        cost = c.get("cost")
        if cost is None or c.get("timer") or c.get("state") == "冷却" or not _named(c):
            continue
        summon = c.get("role") == "召唤物" or c.get("name") == "召唤物"
        if c.get("state") == "可放":
            lo = cost if lo is None else max(lo, cost)
        elif c.get("state") == "费用不够" and not left_zero and not summon:
            hi = cost if hi is None else min(hi, cost)
    return lo, hi


class DPClock:
    def __init__(self, rate_default=RATE_DEFAULT):
        self.rate_default = rate_default
        self.rate = rate_default
        self.ok = False
        self.T, self.W = [], []
        self.ledger = []
        self.obs = []
        self.dp0 = None
        self.dp0_source = None
        self.log = []                         # jumps / drops / misreads, human readable dicts
        self.rejected = {"hud_ocr": 0, "hud_bar_conflict": 0, "bar_conflict": 0, "ambiguous": 0}
        self.fit = {}
        self.caps = []                        # DP-at-cap episodes (regen wasted)

    # ---------------------------------------------------------------------------------------------- inputs
    def solve(self, snaps, cards, events, clock, t_start, t_end=None, saw_pre=True, in_battle=None,
              measured_intervals=None):
        """snaps: tracker snapshots (time order); cards: tracker.cards (every card that left the bar); events:
        tracker events (leave causes -> refunds); clock: tracker.clock.  -> self"""
        if t_start is None:
            return self
        t_end = t_end if t_end is not None else (snaps[-1]["t"] if snaps else t_start)
        drag_at = {s["t"]: bool(s.get("dragging")) for s in snaps}
        self.T, self.W = shape_series(clock, drag_at, measured_intervals)
        self.events = events
        self._ledger(cards, events)
        battle = [s for s in snaps if t_start - 1e-6 <= s["t"] <= t_end + 1e-6
                  and (in_battle is None or s["src"] != "see" or in_battle(s))]
        self.battle = battle
        huds, bars, left = [], [], None
        for s in battle:
            hud = s.get("hud") or {}
            if "left" in hud:
                left = hud["left"]
            if s["src"] == "see" and hud.get("cost") is not None:
                huds.append({"t": s["t"], "d": int(hud["cost"]), "speed": hud.get("speed"),
                             "paused": bool(s.get("paused")), "frame": s.get("frame"), "snap": s})
            if not s.get("panel") and s.get("bar"):
                lo, hi = bar_bounds(s, left_zero=(left == 0))
                if lo is not None or hi is not None:
                    bars.append({"t": s["t"], "lo": lo, "hi": hi, "frame": s.get("frame"), "snap": s})
        if not huds:
            self.dp0_source = "no DP reads"
            return self
        self._inputs = (huds, bars, saw_pre)
        self._base_ledger = [dict(x) for x in self.ledger]
        self._run()
        if not self.obs:
            return self
        self.ok = True
        self._calibrate(battle)
        if abs(self.rate - self.rate_default) > 1e-9:
            self._run()                                   # the growth bounds and cap waste depend on the rate
        return self

    def _run(self):
        huds, bars, saw_pre = self._inputs
        self.ledger = [dict(x) for x in self._base_ledger]
        self.log = []
        self.rejected = {k: 0 for k in self.rejected}
        for b in bars:
            b.pop("drop", None)
        # DP0 from the first read the next one agrees with (a misread first read must not shift the whole clock)
        self.dp0 = 0.0
        clean = [h for h in huds if not self.ambiguous(h["t"])] or huds
        h0 = next((h for h, n in zip(clean, clean[1:]) if self._anomaly(h, n)[0] is None), clean[0])
        w0 = self.w(h0["t"])
        self.dp0 = h0["d"] - self.ledger_at(h0["t"]) - math.floor(w0 * self.rate + 1e-9)
        self.dp0_source = ("first_read" if w0 <= 1.5 else "first_read_minus_wall") if saw_pre else \
            "first_read (recorder joined mid-battle: dp_time counts from the first read)"
        ok = self._filter_huds(huds, bars)
        self._cap_episodes(ok)
        self._build_obs(ok, bars)
        if self.obs:
            self._estimate()

    # ---------------------------------------------------------------------------------------------- DP cap
    def _cap_episodes(self, huds):
        """runs of HUD reads at the cap (>= 99).  Regen is wasted while DP sits there, so after the run
        DP + spent - DP0 is behind the game clock by the time spent at the cap: estimated from the wall shape
        between the last uncapped read before (a) and the first one after (b).  -> self.caps"""
        caps, i, n = [], 0, len(huds)
        while i < n:
            if huds[i]["d"] < DP_CAP:
                i += 1
                continue
            j = i
            while j + 1 < n and huds[j + 1]["d"] >= DP_CAP:
                j += 1
            a = huds[i - 1] if i > 0 else None
            b = huds[j + 1] if j + 1 < n else None
            ep = {"t_a": a["t"] if a else huds[i]["t"], "t_b": b["t"] if b else INF, "first": huds[i]["frame"],
                  "last": huds[j]["frame"], "reads": j - i + 1, "waste": 0.0}
            if a is not None and b is not None:
                ra = self._g(a)[0] + 0.5
                rb = self._g(b)[0] + 0.5
                ep["waste"] = max(0.0, self.rate * max(0.0, self.w(b["t"]) - self.w(a["t"])) - (rb - ra))
            caps.append(ep)
            i = j + 1
        self.caps = caps
        for ep in caps:
            self.log.append({"kind": "cap", "t": ep["t_a"], "frame": ep["first"], "between": [ep["first"], ep["last"]],
                             "amount": round(ep["waste"], 1),
                             "why": "DP at the cap for %d reads: %s" % (
                                 ep["reads"], "%.1f DP of regen wasted (wall-shape estimate)" % ep["waste"]
                                 if ep["t_b"] != INF else "until the end (clock runs on the wall shape)")})

    def _off(self, t):
        """(offset for lower bounds, offset for upper bounds) at wall time t from the cap episodes."""
        lo = sum(ep["waste"] for ep in self.caps if t >= ep["t_b"] - 1e-6)
        hi = lo + sum(ep["waste"] for ep in self.caps if ep["t_a"] + 1e-6 < t < ep["t_b"] - 1e-6)
        return lo, hi

    def in_cap(self, t):
        return any(ep["t_a"] + 1e-6 < t < ep["t_b"] - 1e-6 for ep in self.caps)

    def _ledger(self, cards, events):
        L = []
        for c in cards or []:
            if c.get("status") in NO_SPEND or not c.get("cost") or c.get("t") is None:
                continue
            t0 = c.get("t_prev") if c.get("t_prev") is not None else c["t"]
            L.append({"t": c["t"], "t0": min(t0, c["t"]), "delta": -float(c["cost"]), "kind": "spend",
                      "name": c.get("name") or "?%s" % (c.get("role") or ""), "card": c.get("id")})
        deps = {e["id"]: e for e in events}
        for e in events:
            if e["type"] == "leave" and e.get("cause") == "retreat":
                cost = (deps.get(e.get("unit_event")) or {}).get("cost_paid")
                if not cost:
                    continue
                t1 = e.get("card_back_t") or e.get("gone_t") or e["t"]
                t0 = e["t"] if e.get("t") is not None else t1
                L.append({"t": max(t0, t1), "t0": min(t0, t1), "delta": float(int(cost) // 2), "kind": "refund",
                          "name": e.get("name"), "event": e["id"]})
        L.sort(key=lambda x: x["t"])
        self.ledger = L

    def ledger_at(self, t):
        return sum(x["delta"] for x in self.ledger if x["t"] <= t + 1e-6)

    def ambiguous(self, t):
        """a read inside a spend/refund/gain window (the last read before it .. the first read after it)."""
        return any(x["t0"] + 1e-6 < t < x["t"] - 1e-6 for x in self.ledger)

    def w(self, t):
        return _interp(self.T, self.W, t)

    # ---------------------------------------------------------------------------------------------- HUD filter
    def _g(self, h):
        base = self.ledger_at(h["t"]) + self.dp0
        lo = h["d"] - base
        return lo, (INF if h["d"] >= DP_CAP else lo + 1.0)

    def _anomaly(self, p, i):
        """'up' / 'down' / None between accepted read p and read i."""
        ap, bp = self._g(p)
        ai, bi = self._g(i)
        dt = max(0.0, i["t"] - p["t"])
        maxg = MAX_SPEED * self.rate * RATE_SLACK * dt + 0.5
        if bp != INF and ai - bp > maxg:
            return "up", ai - bp - maxg
        if bi <= ap - 1e-6:
            return "down", bi - ap
        return None, 0.0

    def _filter_huds(self, huds, bars):
        bar_at = {b["t"]: b for b in bars}
        ok = []
        cand = [h for h in huds if not self.ambiguous(h["t"])]
        self.rejected["ambiguous"] += len(huds) - len(cand)
        i = 0
        while i < len(cand):
            h = cand[i]
            nxt = cand[i + 1] if i + 1 < len(cand) else None
            b = bar_at.get(h["t"])
            conflict = b is not None and ((b["lo"] is not None and h["d"] < b["lo"]) or
                                          (b["hi"] is not None and h["d"] >= b["hi"] and h["d"] < DP_CAP))
            if not ok:
                if conflict and nxt is not None and self._anomaly(h, nxt)[0]:
                    self.rejected["hud_bar_conflict"] += 1
                    self.log.append({"kind": "misread", "t": h["t"], "frame": h["frame"], "read": h["d"],
                                     "why": "contradicts the bar and the next read"})
                    i += 1
                    continue
                ok.append(h)
                i += 1
                continue
            p = ok[-1]
            kind, size = self._anomaly(p, h)
            if conflict and (kind or (nxt is not None and self._anomaly(h, nxt)[0])):
                self.rejected["hud_bar_conflict"] += 1
                self.log.append({"kind": "misread", "t": h["t"], "frame": h["frame"], "read": h["d"],
                                 "why": "contradicts the bar of the same screen"})
                i += 1
                continue
            if kind is None:
                if conflict:
                    b["drop"] = True                     # the HUD fits its neighbours: the bar read is the odd one
                ok.append(h)
                i += 1
                continue
            ahead = cand[i + 1:i + 1 + LOOKAHEAD]
            transient = not ahead or any(self._anomaly(p, x)[0] is None for x in ahead)
            digit = kind == "down" and self._digit_drop(p, h)
            if transient or digit:
                self.rejected["hud_ocr"] += 1
                self.log.append({"kind": "misread", "t": h["t"], "frame": h["frame"], "read": h["d"],
                                 "why": "%s %.1f DP beyond what the game can do, %s" % (
                                     "jump" if kind == "up" else "drop", abs(size),
                                     "a dropped digit (%s)" % digit if digit and not transient
                                     else "not confirmed by the next reads")})
                i += 1
                continue
            self._add_gain(p, h, kind, size)
            ok.append(h)
            i += 1
        return ok

    def _digit_drop(self, p, h):
        """a one-digit read after a two-digit one, where putting the lost digit back (d0..d9 or 1d..9d) lands
        inside what the game allows since p: OCR dropped a digit ('34' read as '3').  -> the completion or None"""
        if h["d"] > 9 or p["d"] < 10:
            return None
        ap, bp = self._g(p)
        base_h = self.ledger_at(h["t"]) + self.dp0
        maxg = MAX_SPEED * self.rate * RATE_SLACK * max(0.0, h["t"] - p["t"]) + 0.5
        for v in [h["d"] * 10 + k for k in range(10)] + [k * 10 + h["d"] for k in range(1, 10)]:
            g = v - base_h
            if ap - 1.0 <= g <= (bp if bp != INF else ap) + maxg and v <= DP_CAP:
                return v
        return None

    def _add_gain(self, p, h, kind, size):
        ap, bp = self._g(p)
        ai, bi = self._g(h)
        mp = ap + 0.5 if bp != INF else ap
        mi = ai + 0.5 if bi != INF else ai
        est = (mi - mp) - self.rate * max(0.0, self.w(h["t"]) - self.w(p["t"]))
        if kind == "up":
            amount = max(int(round(est)), int(math.ceil(size)), 1)
        else:
            amount = min(int(round(est)), -1)
        why = "unexplained"
        if kind == "up":
            for e in self.events:
                if e["type"] in ("leave", "retreat_summon") and e.get("cause") != "death" and e.get("t") is not None:
                    te = e.get("card_back_t") or e.get("gone_t") or e["t"]
                    if p["t"] - 2.0 <= te <= h["t"] + 2.0:
                        why = "refund (%s left, cause %s)" % (e.get("name") or "?", e.get("cause") or e["type"])
                        break
            else:
                if self._vanguard_on_field(h["t"]):
                    why = "vanguard (先锋 on the field: skill / talent DP)"
        else:
            why = "unexplained drain (a card cost missed? stage effect?)"
        self.ledger.append({"t": h["t"], "t0": p["t"], "delta": float(amount), "kind": "gain" if amount > 0 else "drain",
                            "why": why})
        self.ledger.sort(key=lambda x: x["t"])
        self.log.append({"kind": "gain" if amount > 0 else "drain", "t": h["t"], "frame": h["frame"],
                         "between": [p["frame"], h["frame"]], "amount": amount, "why": why})

    def _vanguard_on_field(self, t):
        for e in self.events:
            if e["type"] == "deploy" and e.get("role") == "先锋" and e.get("t") is not None and e["t"] <= t:
                gone = next((x.get("gone_t") or x["t"] for x in self.events if x.get("unit_event") == e["id"]
                             and x["type"] in ("leave", "end_clear")), None)
                if gone is None or gone >= t - 5:
                    return True
        return False

    # ---------------------------------------------------------------------------------------------- intervals
    def _build_obs(self, huds, bars):
        obs = []
        for h in huds:
            lo, hi = self._g(h)
            olo, ohi = self._off(h["t"])
            lo, hi = lo + olo, hi + ohi
            obs.append({"t": h["t"], "lo": lo, "hi": hi, "hi_raw": hi, "kind": "hud", "frame": h["frame"],
                        "read": h["d"], "cap": self.in_cap(h["t"]) or h["d"] >= DP_CAP})
        obs.sort(key=lambda o: o["t"])
        self._propagate(obs)
        for b in bars:
            if b.get("drop"):
                self.rejected["bar_conflict"] += 1
                continue
            if self.ambiguous(b["t"]):
                self.rejected["ambiguous"] += 1
                continue
            base = self.ledger_at(b["t"]) + self.dp0
            olo, ohi = self._off(b["t"])
            o = {"t": b["t"], "lo": (b["lo"] - base + olo) if b["lo"] is not None else -INF,
                 "hi": (b["hi"] - base + ohi) if b["hi"] is not None else INF, "kind": "bar", "frame": b["frame"],
                 "cap": self.in_cap(b["t"])}
            o["hi_raw"] = o["hi"]
            lo_now, hi_now = self._bounds_at(obs, o["t"])
            if o["lo"] > hi_now + 0.3 or o["hi"] < lo_now - 0.3:
                self.rejected["bar_conflict"] += 1
                continue
            k = bisect.bisect_right([x["t"] for x in obs], o["t"])
            trial = obs[:k] + [o] + obs[k:]
            saved = [(x["lo"], x["hi"]) for x in trial]
            if self._propagate(trial):
                obs = trial
            else:
                for x, (lo, hi) in zip(trial, saved):
                    x["lo"], x["hi"] = lo, hi
                self.rejected["bar_conflict"] += 1
        for o in obs:
            o["lo"] = max(o["lo"], 0.0)
        self.obs = obs

    def _bounds_at(self, obs, t):
        """the propagated (lo, hi) on G at wall time t from the observations around it."""
        vmax = MAX_SPEED * self.rate * RATE_SLACK
        k = bisect.bisect_right([o["t"] for o in obs], t)
        lo, hi = -INF, INF
        if k > 0:
            a = obs[k - 1]
            lo = a["lo"]
            if a["hi"] != INF:
                hi = a["hi"] + vmax * (t - a["t"]) + 0.5
        if k < len(obs):
            b = obs[k]
            hi = min(hi, b["hi"])
            if b["lo"] != -INF:
                lo = max(lo, b["lo"] - vmax * (b["t"] - t) - 0.5)
        return lo, hi

    def _propagate(self, obs):
        """monotone + growth-bound tightening in place; False if some interval became empty."""
        vmax = MAX_SPEED * self.rate * RATE_SLACK
        for i in range(1, len(obs)):
            a, b = obs[i - 1], obs[i]
            b["lo"] = max(b["lo"], a["lo"])
            if a["hi"] != INF:
                b["hi"] = min(b["hi"], a["hi"] + vmax * (b["t"] - a["t"]) + 0.5)
        for i in range(len(obs) - 2, -1, -1):
            a, b = obs[i], obs[i + 1]
            a["hi"] = min(a["hi"], b["hi"])
            if b["lo"] != -INF:
                a["lo"] = max(a["lo"], b["lo"] - vmax * (b["t"] - a["t"]) - 0.5)
        return all(o["lo"] <= o["hi"] + 1e-6 for o in obs)

    # ---------------------------------------------------------------------------------------------- estimate
    def _estimate(self):
        obs = self.obs
        n = len(obs)
        r = self.rate
        gf, gb = [0.0] * n, [0.0] * n

        def mid(o):
            if o["hi"] == INF or o.get("open"):
                return o["lo"]
            return (o["lo"] + o["hi"]) / 2.0

        def clamp(x, o):
            return min(max(x, o["lo"]), o["hi"])

        gf[0] = mid(obs[0])
        for i in range(1, n):
            gf[i] = clamp(gf[i - 1] + r * max(0.0, self.w(obs[i]["t"]) - self.w(obs[i - 1]["t"])), obs[i])
        fut = INF                                           # open = no upper bound from this read or any later
        for o in reversed(obs):                             # one (DP at the cap until the end): shape only
            fut = min(fut, o["hi_raw"])
            o["open"] = fut == INF
        gb[-1] = gf[-1] if obs[-1]["open"] else mid(obs[-1])
        for i in range(n - 2, -1, -1):
            gb[i] = clamp(gb[i + 1] - r * max(0.0, self.w(obs[i + 1]["t"]) - self.w(obs[i]["t"])), obs[i])
        for i, o in enumerate(obs):
            width = o["hi"] - o["lo"]
            if o["open"]:
                o["g"], o["src"] = gf[i], "wall"
            else:
                o["g"] = (gf[i] + gb[i]) / 2.0
                o["src"] = "dp" if width <= TIGHT else ("mixed" if width <= 4 * TIGHT else "wall")
                if o.get("cap") and o["src"] == "dp" and width > 1.5:
                    o["src"] = "mixed"
                elif o.get("cap") and width > 1.5:
                    o["src"] = "wall"
        for i in range(1, n):                               # the average of two monotone sequences is monotone;
            obs[i]["g"] = max(obs[i]["g"], obs[i - 1]["g"])  # guard against float noise anyway

    def at(self, t):
        """-> (dp_time s, source, [lo s, hi s|None]) or (None, None, None)."""
        if not self.ok or t is None:
            return None, None, None
        obs, r = self.obs, self.rate
        ts = [o["t"] for o in obs]
        k = bisect.bisect_right(ts, t)
        if k == 0:
            o = obs[0]
            g = max(0.0, o["g"] - r * max(0.0, self.w(o["t"]) - self.w(t)))
            src = o["src"] if o["t"] - t <= GAP_DP / 2 else ("mixed" if o["src"] != "wall" else "wall")
            return round(g / r, 1), src, [0.0, round(o["hi"] / r, 1) if not o["open"] else None]
        a = obs[k - 1]
        if k == len(obs):
            g = a["g"] + r * max(0.0, self.w(t) - self.w(a["t"]))
            src = a["src"] if t - a["t"] <= 5.0 else "wall"
            if src == "dp" and t - a["t"] > 2.0:
                src = "mixed"
            return round(g / r, 1), src, [round(a["lo"] / r, 1), None]
        b = obs[k]
        wa, wb, wt = self.w(a["t"]), self.w(b["t"]), self.w(t)
        if wb - wa > 1e-6:
            f = min(1.0, max(0.0, (wt - wa) / (wb - wa)))
        else:
            f = (t - a["t"]) / max(1e-6, b["t"] - a["t"])
        g = a["g"] + f * (b["g"] - a["g"])
        if a["src"] == "dp" and b["src"] == "dp" and b["t"] - a["t"] <= GAP_DP:
            src = "dp"
        elif a["src"] == "wall" and b["src"] == "wall":
            src = "wall"
        else:
            src = "mixed"
        lo = a["lo"]
        hi = b["hi"] if not b["open"] else None
        return round(g / r, 1), src, [round(lo / r, 1), round(hi / r, 1) if hi is not None else None]

    # ---------------------------------------------------------------------------------------------- rate
    def _g_at(self, t):
        v, src, _ = self.at(t)
        return (v * self.rate if v is not None else None), src

    def _calibrate(self, battle):
        fit = {"rate_default": self.rate_default}
        # 1) cooldown timers: game seconds on screen
        runs = {}
        spans = []
        for s in battle:
            for c in s.get("bar") or []:
                if not c.get("timer"):
                    continue
                try:
                    tv = float(c["timer"])
                except (TypeError, ValueError):
                    continue
                key = (c.get("role"), c.get("cost"))
                run = runs.get(key)
                if run and tv < run[-1][1] - 0.05 and (run[-1][1] - tv) <= MAX_SPEED * 1.3 * (s["t"] - run[-1][0]) + 1.0:
                    run.append((s["t"], tv))
                elif run and abs(tv - run[-1][1]) <= 0.05:
                    continue
                else:
                    if run and len(run) >= 2:
                        spans.append(run)
                    runs[key] = [(s["t"], tv)]
        spans += [r for r in runs.values() if len(r) >= 2]
        dg_sum, dgame_sum = 0.0, 0.0
        for run in spans:
            pts = [(t, tv) for t, tv in run if not self.ambiguous(t)]
            if len(pts) < 2:
                continue
            (ta, va), (tb, vb) = pts[0], pts[-1]
            ga, sa = self._g_at(ta)
            gb, sb = self._g_at(tb)
            if ga is None or gb is None or "wall" in (sa, sb) or va - vb < 5:
                continue
            if any(ep["t_a"] < tb and ta < ep["t_b"] for ep in self.caps):
                continue
            dg_sum += gb - ga
            dgame_sum += va - vb
        if dgame_sum > 0:
            fit["timer"] = {"rate": round(dg_sum / dgame_sum, 3), "game_s": round(dgame_sum, 1)}
        # 2) quiet stretches between HUD reads against wall x speed
        huds = [o for o in self.obs if o["kind"] == "hud"]
        speed_of = {s["t"]: (s.get("hud") or {}).get("speed") for s in battle if s["src"] == "see"}
        paused_of = {s["t"]: bool(s.get("paused")) for s in battle if s["src"] == "see"}
        dg2, dw2, n2 = 0.0, 0.0, 0
        for a, b in zip(huds, huds[1:]):
            if a["read"] >= DP_CAP or b["read"] >= DP_CAP:
                continue
            sa, sb = speed_of.get(a["t"]), speed_of.get(b["t"])
            if not sa or sa != sb or paused_of.get(a["t"]) or paused_of.get(b["t"]):
                continue
            if b["t"] - a["t"] < 3.0:
                continue
            if any(a["t"] - 1e-6 <= x["t0"] <= b["t"] + 1e-6 or a["t"] - 1e-6 <= x["t"] <= b["t"] + 1e-6
                   for x in self.ledger):
                continue
            mid = [s for s in battle if a["t"] <= s["t"] <= b["t"]]
            if any(s.get("dragging") or s.get("paused") for s in mid):
                continue
            v = 2.0 if sa.startswith("2") else 1.0
            dg2 += b["read"] - a["read"]
            dw2 += v * (b["t"] - a["t"])
            n2 += 1
        if dw2 > 0:
            fit["wall"] = {"rate": round(dg2 / dw2, 3), "game_s": round(dw2, 1), "stretches": n2}
        chosen, basis = self.rate_default, "default"
        if "timer" in fit and fit["timer"]["game_s"] >= TIMER_MIN_SPAN:
            chosen, basis = fit["timer"]["rate"], "cooldown timers"
        elif "wall" in fit and fit["wall"]["game_s"] >= WALL_MIN_SPAN:
            chosen, basis = fit["wall"]["rate"], "quiet stretches vs wall x speed"
        if abs(chosen - self.rate_default) <= RATE_SNAP * self.rate_default:
            fit["used"], fit["basis"] = self.rate_default, basis + (" (within %d%%: default kept)" %
                                                                    int(RATE_SNAP * 100) if basis != "default" else "")
        else:
            chosen = min(max(chosen, RATE_BOUNDS[0]), RATE_BOUNDS[1])
            fit["used"], fit["basis"] = round(chosen, 3), basis
            fit["warning"] = "回费 %.2f/s (不是 1/s): 关卡/藏品回费修正? dp_time 按 %.2f 换算" % (chosen, chosen)
        self.rate = fit["used"]
        self.fit = fit

    # ---------------------------------------------------------------------------------------------- output
    def summary(self):
        if not self.ok:
            return {"ok": False, "reason": self.dp0_source or "no battle"}
        srcs = {}
        for o in self.obs:
            srcs[o["src"]] = srcs.get(o["src"], 0) + 1
        capped = [o for o in self.obs if o["kind"] == "hud" and o.get("read", 0) >= DP_CAP]
        return {"ok": True, "dp0": self.dp0, "dp0_source": self.dp0_source, "rate": self.rate, "rate_fit": self.fit,
                "observations": {"hud": sum(1 for o in self.obs if o["kind"] == "hud"),
                                 "bar": sum(1 for o in self.obs if o["kind"] == "bar"), "by_source": srcs},
                "rejected": dict(self.rejected),
                "spent": -sum(x["delta"] for x in self.ledger if x["kind"] == "spend"),
                "refunds": sum(x["delta"] for x in self.ledger if x["kind"] == "refund"),
                "gains": [dict(x) for x in self.ledger if x["kind"] in ("gain", "drain")],
                "capped_reads": len(capped),
                "cap_episodes": [{"from": ep["first"], "to": ep["last"], "reads": ep["reads"],
                                  "waste_dp": round(ep["waste"], 1), "until_end": ep["t_b"] == INF}
                                 for ep in getattr(self, "caps", [])],
                "log": self.log[:40]}


def from_tracker(tr, rate_default=RATE_DEFAULT):
    from snapshot import in_battle_scene
    # play_clock's third column increases only on confirmed redeployment timer reads.
    # The measured delta already includes pauses and drag slow-down.
    play = getattr(tr, "play_clock", ())
    measured = {(a[0], b[0]): b[2] - a[2] for a, b in zip(play, play[1:]) if b[2] > a[2]}
    return DPClock(rate_default).solve(tr.snaps, tr.cards, tr.events, tr.clock, tr.battle_start_t,
                                       tr.battle_end_t, saw_pre=tr.saw_pre, in_battle=in_battle_scene,
                                       measured_intervals=measured)


def stamp(tr, clk):
    """dp_time / dp_time_source / dp_time_range on every event (and into its trigger)."""
    for e in tr.events:
        v, src, rng = clk.at(e.get("t"))
        e["dp_time"], e["dp_time_source"] = v, src
        if rng is not None:
            e["dp_time_range"] = rng
        if isinstance(e.get("trigger"), dict):
            e["trigger"]["dp_time"] = v
            e["trigger"]["dp_time_source"] = src
            if rng is not None:
                e["trigger"]["dp_time_range"] = rng

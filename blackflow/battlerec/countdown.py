"""Measure elapsed game seconds from consecutive reads of a redeployment countdown."""
import math
from statistics import median


def _cards(bar):
    timers = {}
    seen = set()
    for card in bar or ():
        key = card.get("role"), card.get("cost")
        if not key[0] or key[1] is None:
            continue
        if key in seen:
            timers.pop(key, None)       # two cards with this class and cost cannot identify one operator
            continue
        seen.add(key)
        if card.get("state") != "冷却" or card.get("role") == "召唤物":
            continue
        try:
            seconds = float(card["timer"])
        except (KeyError, ValueError, TypeError):
            continue
        if math.isfinite(seconds) and seconds > 0:
            timers[key] = (seconds, card.get("name"))
    return timers


class Countdown:
    def __init__(self):
        self.previous = {}
        self.previous_frame = None
        self.decreasing = set()
        self.observed_s = 0.0
        self.intervals = 0
        self.first_interval = None

    def read(self, snap, dt, paused_throughout):
        current = _cards(snap.get("bar"))
        frame = snap.get("frame") or snap["t"]
        previous, self.previous = self.previous, current
        last_frame, self.previous_frame = self.previous_frame, frame
        supported, self.decreasing = self.decreasing, set()
        if paused_throughout or frame == last_frame or not 0 < dt <= 3:
            return None
        drops = {}
        for key in current.keys() & previous.keys():
            seconds, name = current[key]
            old, old_name = previous[key]
            if name and old_name and name != old_name:
                continue
            drop = old - seconds
            # The game runs at most at 2x. Allow for the timer's decimal rounding and capture jitter.
            if 0.05 < drop <= 2 * dt + 0.35:
                drops[key] = drop
        if not drops or max(drops.values()) - min(drops.values()) > 0.35:
            return None
        self.decreasing = set(drops)
        confirmed = [drop for key, drop in drops.items() if key in supported]
        if not confirmed:
            return None
        delta = median(confirmed)
        if self.first_interval is None:
            self.first_interval = snap["t"] - dt
        self.observed_s += delta
        self.intervals += 1
        return delta

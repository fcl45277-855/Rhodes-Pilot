"""BattleTracker v2: consecutive snapshots (snapshot.py) -> battle events (stdlib only, no I/O).

Feed every snapshot in time order with feed(snap); call finalize() once at the end.

v2 model (battlerec_next plan, run-7 ground truth): the deploy BAR is the ground truth for operators.
  * an operator card leaving the bar = that operator is on the field from then on (deploy at the card time);
  * an operator leaves ONLY when its card comes back (cooldown / '?' card of its class, redeploy cost up;
    剩余可放置 +1 corroborates).  A vanished operator tile with no card back is a detector miss: the unit stays.
    Departure time = the last reliable read that showed the tile.  Temporary operators (pilot run_state) leave
    when their tile stays empty >= 5 s and 剩余可放置 goes up.
  * a tile that appears with no operator card owed is a TOKEN (skill / talent summon, e.g. 维什戴尔's 魂灵之影):
    owner = the summoner whose skill just fired / who was just deployed / the nearest one.  A token is gone after
    2 reliable misses spanning >= 2.5 s: `retreat_summon` when its panel (选中干员: 魂灵之影) was open in the 3 s
    before, else `summon_gone`.  Never an operator `leave`.
  * a 召唤物 bar card: appearing in the same read as an operator card leaves = that operator brought it; leaving the
    bar while its owner stays = a card summon deploy (`summon`, it has a facing marker); vanishing in the same read
    as the owner's cooldown card comes back = withdrawn with its owner (no deploy).
  * a new tile that fits a pending card but could also be a summoner's fresh token (talent: <= 3.5 s after the
    summoner's card left; S3: around its skill event; <= 2 tiles from the summoner) is kept `unknown` until
    evidence decides it: skill-ready flag / skill use on the tile, a direction marker (ark 箭头 or the vision
    worker's arrowhead), ark naming the pending card, or the summoner's token quota already filled elsewhere.
  * replacement: ark names a token tile with a pending card's name, or a token tile vanished and came back right
    after a card left -> the token is closed at its miss time and a NEW deploy is created at the card time.
Reads are reliable for appearances AND departures only when: normal view, no panel, no card lifted (y 647 /
选中部署栏卡片 / 点击取消), not the first read after a lifted card drops back, not an empty field while >= 2 units are
tracked, and not a one-off read where >= 50% of the tracked units vanish together.

Events: battle_start / battle_end / deploy / summon (card summon) / token (skill/talent summon appeared) / leave /
retreat_summon / summon_gone / skill / unit_seen (undecided tile) / unit_gone / deploy_unseen / deploy_unplaced /
pause / resume / speed / end_clear.
Elapsed time: game_s = sum(dt_wall * speed) over running intervals (pause from `see`, carried over `cards`
polls unless cooldown timers / bar states show the game running).  Basis is wall-clock: ark has no game clock.
"""
import re
import time
import traceback

import dpclock
from countdown import Countdown
import facing
import gamedata as gd
from snapshot import equipped_pick, in_battle_scene, selected_panel

REFUND_MIN = 3
FIELD_SUMMONERS = {"维什戴尔"}           # fallback when battle_data has no `tokens` list
TALENT_WINDOW = 3.5                       # s after a field summoner's card left: her talent token (run 7: 0.2-1.4 s)
SKILL_WINDOW = (-3.5, 2.5)                # s around a summoner's skill event: its skill tokens
TALENT_QUOTA, SKILL_QUOTA = 1, 2
TOKEN_RANGE = 2                           # Manhattan distance token <-> owner (run 7: all <= 2)
TOKEN_GONE_S = 2.5                        # a token/undecided tile is gone after >= 2 reliable misses this far apart
UNKNOWN_GONE_S = 4.0
REVIVE_S = 8.0                            # back on the same tile within this, no card left meanwhile: same unit
LATE_S = 60.0                             # a pending card may take a tile first seen this long after it left
# late-unit guard (2026-11-16, user OK via main: 「Yes, with a check」): a tile whose only fitting cards left more than
# LATE_GUARD_S before it was first seen must be read in >= 2 frames before it becomes a unit / takes a card.  A real
# late unit (token, a unit hidden under a pause / skill animation / panel) is still there next read and binds with
# its first-seen time; a one-frame misread (a camera-transition frame read one column off: E某人QAQ 012453000 /
# 008754000, cards that "left" 35-50 s earlier on a flickering bar) is dropped as detector noise.
TRACK_LATE_UNIT_GUARD_ON = True
LATE_GUARD_S = 8.0
LATE_KEEP_S = 6.0                         # a guarded single read waits this long for its 2nd read (detector flicker)
EARLY_S = 1.5                             # ... or a read before (the unit can show one read before the card leaves)
FIRST_READ_S = 2.5                        # "first reliable read after the card": tile within this of the card
SUMMON_PANEL_S = 3.0
TEMP_GONE_S = 5.0
EMPTY_BAR_READS = 2
# module switch (ark #68, 2026-11-15): ark's `召唤物卡部署(用户拖卡, 触摸记录)` line -> one `token_card` event per drop
# (dedup by time + drop point; the count on the card is filled in when a later read has it).  A field unit within one
# tile that shows up -3..+20 s around the drop is that card's unit (ark's own drop_token rule): the tracker's own
# skill/talent-token guess for it is dropped (无主地 run 30 3,4 was `“一会儿见！”(予愿安洁莉娜的)`, really 深海色's 触手).
# A 召唤物 card that left the bar -2..+12 s after the drop is that drop's card: an existing `summon` event takes the
# line's name / tile / facing (the token_card is `same_as` it, not a second deploy); a card never tied to a tile is not
# reported `deploy_unplaced`.  dragface: swipes from these drop points are no `拖动朝向没对上部署` notes.
ARK68_TOKEN_CARD_ON = True
TC_BORN = (-3.0, 20.0)                    # s, unit first seen - drop (ark arkbattle.drop_token)
TC_CARD = (-2.0, 12.0)                    # s, summon card left the bar - drop
TC_DIST = 1                               # tiles: the drop tile is a side-view conversion (may be one tile off)
DIR_EN = {"右": "right", "下": "down", "左": "left", "上": "up"}


def _key(card):
    return card["name"] if card.get("name") else "?%s%s" % (card.get("role"), card.get("cost"))


def _tile(u):
    return (u["r"], u["c"])


def _dist(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def is_summon_card(c):
    return c.get("role") == "召唤物" or c.get("name") == "召唤物"


def _summon_order(prev, cur):
    """prev 召唤物 cards sorted so the ones whose summon_name now has fewer cards come first (the ones that left)."""
    left = {}
    for c in prev:
        left[c.get("summon_name")] = left.get(c.get("summon_name"), 0) + 1
    for c in cur:
        left[c.get("summon_name")] = left.get(c.get("summon_name"), 0) - 1
    first, rest = [], []
    for c in prev:
        nm = c.get("summon_name")
        if left.get(nm, 0) > 0:
            left[nm] -= 1
            first.append(c)
        else:
            rest.append(c)
    return first + rest


def skill_time(t_ready, t_notready):
    """when a skill fired: shortly after the last read that still showed it ready.  The first read without the flag
    can come seconds later (the unit's panel, a lifted card or the read right after a drop are not compared), so
    the estimate is the last ready read + half the gap, at most one poll (0.7 s).  Run 7 (16 skills from the touch
    log): |error| <= 0.7 s; the first not-ready read alone was up to 4.6 s late (取景胜地 维什戴尔 S3)."""
    if t_ready is None or t_notready is None or t_notready <= t_ready:
        return t_notready
    return t_ready + min(0.7, (t_notready - t_ready) / 2.0)


def summoner_tokens(name):
    if not name:
        return []
    try:
        toks = gd.field_tokens(name)
    except (OSError, ValueError, KeyError):
        toks = []
    if not toks and name in FIELD_SUMMONERS:
        toks = ["魂灵之影"]
    return toks


class BattleTracker:
    def __init__(self, stage=None, squad=None, speed_default=2, stage_kind=None, temp=None):
        self.stage = stage
        self.stage_source = "user" if stage else None
        self.stage_kind = stage_kind
        self.stage_code = None
        self.squad = list(squad or [])
        self.squad_source = "user" if squad else None
        self.temp = set(temp or [])             # temporary operators (do not come back to the bar)
        self.skills = {}                        # name -> {idx, name, source}
        self.speed_default = speed_default
        self.phase = "pre"
        self.saw_pre = False
        self.snaps = []
        self.events = []
        self.units = {}                         # (r,c) -> unit dict
        self.new_cand = {}                      # (r,c) -> {first_t, first_frame, reads, name, ...}
        self.cards = []                         # every card that left the bar (pending / placed / unseen / ...)
        self.card_hints = []                    # raised card + panel name
        self.name_hints = {}                    # (r,c) -> (name, t) from ark's field tokens (weak, validated)
        self.summon_card_owner = {}             # ark #19 `| 召唤物卡: 棋子×6(望的, …)`: summon name -> owner
        self.windows = []                       # token windows: {owner, t, kind, quota, used, owner_tile}
        self.summon_panels = []                 # (t, token name) a token's panel was open (retreat_summon)
        self.recent_gone = {}                   # (r,c) -> {unit, t, event}
        self.recent_left = {}                   # (r,c) -> t an operator left (lingering tile is not a new unit)
        self.prev_bar = None
        self.prev_t = None
        self.cool_counts = []                   # (t, {class: cooldown cards}) of the bar reads of the last 3 s
        self.fresh_prev = []                    # available cards that were new in the previous bar read
        self.prev_dragging = False
        self.last_mass_vanish = None
        self.empty_bar_run = []
        self.paused = False
        self.speed = None
        self.speed_source = None
        self.game_s = 0.0
        self.wall_s = 0.0
        self.clock = []                         # (t, game_s, wall_active_s)
        self.countdown = Countdown()
        self.play_clock = []                    # (t, elapsed game seconds, cumulative seconds read from timers)
        self.hud_series = []                    # (t, hud dict) from see
        self.hud_last = {}
        self.battle_start_t = None
        self.battle_end_t = None
        self.outcome = None
        self.outcome_evidence = None
        self.result_info = None
        self.after_battle = 0                   # see polls since the battle screen was left
        self.deploy_limit_start = None
        self.warnings = []
        self.duel_chosen = []                   # ark #48 对决关: the 2 operators chosen in the 预备环节
        self.duel_removed = []                  # ark #48: cards the duel stage took off the bar (NOT deploys)
        self._eid = 0
        self._cid = 0
        self.battlemap = None                   # parsed battlemap (snapshot.parse_battlemap), optional
        self.field_read_ts = []                 # wall times of reliable field reads
        self.leak_badge = None                  # first frame with the red ×-N life-loss badge
        self.read_log = []                      # (t, frame, reliable, reason) for review
        self.dp_clock = None                    # dpclock summary (finalize): DP-based game time of every event
        self.token_cards = {}                   # ark #68: (HH:MM:SS, x, y) of a drop -> its token_card event id
        self._new = []

    # ------------------------------------------------------------------------------------------ helpers
    def _ev(self, typ, snap, **kw):
        self._eid += 1
        ev = {"id": self._eid, "type": typ, "t": snap["t"] if snap else None,
              "frame": snap.get("frame") if snap else None}
        ev.update(kw)
        ev["game_s"] = round(self.game_at(ev["t"]), 1) if ev["t"] is not None and self.battle_start_t is not None             else None
        self.events.append(ev)
        self._new.append(ev)
        return ev

    def _retime(self, ev, t, frame=None):
        ev["t"] = t
        if frame is not None:
            ev["frame"] = frame
        ev["game_s"] = round(self.game_at(t), 1) if t is not None and self.battle_start_t is not None else None

    @staticmethod
    def _rid(snap):
        """one 'read' = one screen: a see and a cards of the same recorded frame count once (replays)."""
        return snap.get("frame") or snap["t"]

    def game_at(self, t, samples=None):
        """game seconds since battle start at wall time t (linear between clock samples)."""
        samples = self.clock if samples is None else samples
        if not samples or t is None:
            return 0.0
        prev = samples[0]
        if t <= prev[0]:
            return prev[1]
        for c in samples[1:]:
            if t <= c[0]:
                f = (t - prev[0]) / max(1e-6, c[0] - prev[0])
                return prev[1] + f * (c[1] - prev[1])
            prev = c
        return prev[1]

    def tile_kind(self, tile):
        sm = gd.stage_map(self.stage) if self.stage else None
        if sm:
            return gd.tile_kind(gd.tile_at(sm, gd.to_maa(tile, sm["height"])))
        if self.battlemap:
            ch = self.battlemap["cells"].get(tuple(tile))
            return {"近": "MELEE", "高": "RANGED"}.get(ch)
        return None

    def elapsed_at(self, t):
        """Best game-time estimate, using cooldown intervals when available."""
        return self.game_at(t, self.play_clock or self.clock)

    def _role_fits(self, role, kind, name=None):
        if role == "召唤物" or kind in (None, "ANY"):
            return True
        info = gd.op_info(name, role) if name else None
        if info:
            return gd.fits(info["position"], kind)
        ranged = role in ("狙击", "术师", "医疗", "辅助")
        melee = role in ("先锋", "重装", "近卫", "特种")
        return (kind == "RANGED" and not melee) or (kind == "MELEE" and not ranged)

    def _event(self, eid):
        return next(e for e in self.events if e["id"] == eid)

    def _card(self, cid):
        return next((c for c in self.cards if c["id"] == cid), None)

    def pending(self, summon=None):
        """cards that left the bar and are owed a tile."""
        return [c for c in self.cards if c["status"] == "pending" and (summon is None or c["summon"] == summon)]

    def summoners_on_field(self):
        return {tuple(un["tile"]): un for un in self.units.values()
                if un["kind"] == "op" and summoner_tokens(un.get("name"))}

    # ------------------------------------------------------------------------------------------ feed
    def feed(self, snap):
        self._new = []
        self.snaps.append(snap)
        if self.phase == "ended":
            return self._new
        self._stage_info(snap)
        if snap.get("duel"):
            self.duel_chosen = snap["duel"].get("chosen") or self.duel_chosen
            for r in snap["duel"].get("removed") or []:
                if r not in self.duel_removed:
                    self.duel_removed.append(r)
        if self.phase == "pre":
            self._pre(snap)
            if in_battle_scene(snap) or (snap["src"] == "cards" and snap.get("bar")):
                self._start(snap)
            else:
                return self._new
        if self.phase == "battle":
            self._battle(snap)
        elif self.phase == "leaving":
            self._leaving(snap)
        return self._new

    def _stage_info(self, snap):
        ld = snap.get("loading")
        if ld and ld.get("stage") and gd.is_stage(ld["stage"]) and self.stage_source != "user":
            if self.phase in ("pre",) or self.stage != ld["stage"]:
                self.stage, self.stage_source = ld["stage"], "loading"
            if ld.get("code"):
                self.stage_code = ld["code"]
        if snap.get("stage") and self.stage_source not in ("user", "loading"):
            if not snap.get("stage_mismatch") and gd.is_stage(snap["stage"]):
                self.stage, self.stage_source = snap["stage"], "see"
                self.stage_kind = snap.get("stage_kind") or self.stage_kind
        if snap.get("stage") and snap.get("stage_kind") and snap["stage"] == self.stage:
            self.stage_kind = snap["stage_kind"]
        if snap.get("stage_mismatch") and snap.get("stage") and not any("stage_mismatch" in w for w in self.warnings):
            if self.stage_source == "loading" and snap["stage"] == self.stage:
                self.warnings.append("stage_mismatch: ark 的 %s 敌人数据合计和击杀目标对不上 (加载页也是这关, 格子没问题)"
                                     % snap["stage"])
            elif self.stage_source == "user" and snap["stage"] == self.stage:
                self.warnings.append("stage_mismatch: ark 的 %s 敌人数据合计和击杀目标对不上 (关卡由 pilot 指定, 格子没问题)"
                                     % snap["stage"])
            else:
                self.warnings.append("stage_mismatch: ark remembers %s but the kill target does not fit (stale?)"
                                     % snap["stage"])

    def _pre(self, snap):
        if snap["src"] == "see" and not in_battle_scene(snap):
            self.saw_pre = True
        if snap.get("formation"):
            names = [n for n in snap["formation"] if gd.op_info(n)]
            if names and self.squad_source != "user":
                self.squad, self.squad_source = names, "formation"
        sp = equipped_pick(snap)
        if sp:
            sk = self.skills.setdefault(sp["name"], {"idx": None, "name": None, "source": None})
            entries = sp.get("entries") or []
            complete_top = len(entries) >= 2 and not sp.get("scrolled") and not sp.get("skill_note")
            if complete_top:
                sk["entries"] = entries
            if sp.get("skill_idx"):
                name = sp.get("skill_name")
                known = gd.panel_skill(sp["name"], name)
                if known:
                    idx, name = known
                else:
                    idx = sp["skill_idx"] if complete_top else None
                if name != sk.get("name"):
                    sk.pop("trigger_mode", None)
                sk.update({"idx": idx, "name": name, "source": "squad_pick",
                           "note": None if known else sp.get("skill_note")})
                if sp.get("trigger_mode"):
                    sk["trigger_mode"] = sp["trigger_mode"]

    def _start(self, snap):
        self.phase = "battle"
        self.battle_start_t = snap["t"]
        self.prev_t = snap["t"]
        self.clock.append((snap["t"], 0.0, 0.0))
        self.play_clock.append((snap["t"], 0.0, 0.0))
        self._ev("battle_start", snap, stage=self.stage, squad=list(self.squad))
        for c in snap.get("bar") or []:
            if c.get("name") and c["name"] not in self.squad and not is_summon_card(c):
                self.squad.append(c["name"])
                self.squad_source = self.squad_source or "deploy_bar"

    # ------------------------------------------------------------------------------------------ battle
    def _battle(self, snap):
        if snap["src"] == "see" and not in_battle_scene(snap):
            self._left_battle_screen(snap)
            return
        self._clock(snap)
        if snap["src"] == "see":
            self._hud(snap)
        self._hints(snap)
        self._bar(snap)
        self._ark_hints(snap)
        if ARK68_TOKEN_CARD_ON:
            self._token_card_lines(snap)
        why = self._unreliable(snap)
        if why is None:
            self._field(snap)
        else:
            snap["unreliable"] = why
            if snap.get("side_view") and snap.get("field") and not snap.get("dragging") and why == "side view" \
                    and not self.prev_dragging:
                self._side_view(snap)
        self.read_log.append((snap["t"], snap.get("frame"), why is None, why))
        self._resolve(snap)
        if ARK68_TOKEN_CARD_ON:
            self._link_token_cards(snap)
        self._temp_departures(snap)
        self.prev_dragging = bool(snap.get("dragging"))
        for c in snap.get("squad_out") or []:
            if c not in self.squad and gd.op_info(c):
                self.squad.append(c)

    def _clock(self, snap):
        t = snap["t"]
        dt = max(0.0, t - (self.prev_t if self.prev_t is not None else t))
        was = self.paused
        previous_speed = self.speed
        if snap["src"] == "see":
            now = bool(snap.get("paused"))
            sp = (snap.get("hud") or {}).get("speed")
            if sp:
                v = 2 if sp.startswith("2") else 1
                if v != self.speed:
                    if self.speed is not None:
                        self._ev("speed", snap, speed="%dx" % v)
                    self.speed, self.speed_source = v, (snap["hud"].get("speed_src") or "hud")
        else:
            now = self.paused and not self._running_evidence(snap)
        if now != was:
            self._ev("pause" if now else "resume", snap)
        run = 0.0 if (was and now) else (0.5 if (was or now) else 1.0)
        speed = self.speed or self.speed_default
        # The speed/pause boundary lies between samples. Integrate both endpoint rates.
        wall_estimate = dt * ((0 if was else previous_speed or speed) + (0 if now else speed)) / 2
        self.game_s += wall_estimate
        observed = self.countdown.read(snap, dt, was and now)
        elapsed = (self.play_clock[-1][1] if self.play_clock else 0.0) + (wall_estimate if observed is None else observed)
        self.play_clock.append((t, elapsed, self.countdown.observed_s))
        self.wall_s += dt * run
        self.paused = now
        self.prev_t = t
        self.clock.append((t, self.game_s, self.wall_s))

    def _running_evidence(self, snap):
        """a cards poll proves the game runs when a cooldown timer went down or a card became affordable."""
        if not self.prev_bar or not snap.get("bar"):
            return False
        prev = {_key(c): c for c in self.prev_bar}
        for c in snap["bar"]:
            p = prev.get(_key(c))
            if not p:
                continue
            if p.get("timer") and c.get("timer"):
                try:
                    if float(c["timer"]) < float(p["timer"]) - 0.4:
                        return True
                except ValueError:
                    pass
            if p.get("state") == "费用不够" and c.get("state") == "可放":
                return True
        return False

    def _hud(self, snap):
        if snap.get("leak_badge") and self.leak_badge is None:
            self.leak_badge = {"t": snap["t"], "frame": snap.get("frame"), "text": snap["leak_badge"]}
        hud = {k: v for k, v in (snap.get("hud") or {}).items() if k != "speed_src"}
        if hud:
            self.hud_series.append((snap["t"], hud))
            self.hud_last.update(hud)
            if self.deploy_limit_start is None and "left" in hud and not self.units and not self.cards:
                self.deploy_limit_start = hud["left"]

    def _hints(self, snap):
        for sc in snap.get("bar_summon_cards") or []:
            if sc.get("name") and sc.get("owner"):
                self.summon_card_owner[sc["name"]] = sc["owner"]
        sel = selected_panel(snap)
        drag = snap.get("drag_card")
        if drag and drag.get("name"):
            nm = drag["name"]
            if drag.get("skill") and gd.op_info(nm):
                self._panel_skill(nm, drag["skill"], "drag_panel")
            raised = [c for c in (snap.get("bar") or []) if c.get("raised")]
            if len(raised) == 1:
                c = raised[0]
                self.card_hints.append({"role": c["role"], "cost": c.get("cost"), "x": c["x"], "name": nm,
                                        "t": snap["t"]})
        if not sel or sel.get("kind") != "干员":
            return
        nm = sel["name"]
        raised = [c for c in (snap.get("bar") or []) if c.get("raised")]
        if len(raised) == 1:
            # the panel of the lifted card (older ark printed it as 选中干员): names a '?' card
            c = raised[0]
            self.card_hints.append({"role": c["role"], "cost": c.get("cost"), "x": c["x"], "name": nm,
                                    "t": snap["t"]})
            for p in self.pending():
                if not p.get("name") and p.get("role") == c["role"]:
                    p["name"], p["name_source"] = nm, "raised_card_panel"
            if sel.get("skill") and gd.op_info(nm):
                self._panel_skill(nm, sel["skill"], "drag_panel")
            return
        if gd.token_owner(nm) or nm == "召唤物" or (not gd.op_info(nm) and nm not in self.squad):
            self.summon_panels.append((snap["t"], nm))      # a token's panel is open: retreat_summon evidence
            return
        if sel.get("skill") and self._panel_skill(nm, sel["skill"], "battle_panel"):
            if sel.get("trigger_mode") in ("manual", "auto"):
                self.skills[nm]["trigger_mode"] = sel["trigger_mode"]
            if sel.get("skill_ready"):
                units = [u for u in self.units.values() if u.get("kind") == "op" and u.get("name") == nm]
                if len(units) == 1:
                    self._skill(units[0], {"ready": True}, snap)

    def _panel_skill(self, nm, skill, src="battle_panel"):
        """Resolve an equipped panel skill by operator and name, even if the squad picker was not recorded."""
        sk = self.skills.setdefault(nm, {"idx": None, "name": None, "source": None})
        catalog = gd.panel_skill(nm, skill)
        entries = sk.get("entries") or []
        if catalog:
            idx, skill = catalog
        elif skill in entries:
            idx = entries.index(skill) + 1
        elif gd.panel_skill(nm, sk.get("name")):
            return False   # One unreadable panel title cannot replace a previously identified skill.
        else:
            idx = None
        if sk.get("name") == skill:
            idx = idx or sk.get("idx")
            if sk.get("idx") == idx and sk.get("source") == src:
                return True
        elif sk.get("name") and sk.get("source") == "squad_pick":
            sk["note"] = "squad pick showed %s, %s shows %s" % (sk["name"], src, skill)
        if sk.get("name") != skill:
            sk.pop("trigger_mode", None)
        sk.update({"name": skill, "idx": idx, "source": src})
        return True

    @staticmethod
    def _cooldown(c):
        return c.get("state") == "冷却" or (not c.get("name") and c.get("timer"))

    # ------------------------------------------------------------------------------------------ bar
    def _bar(self, snap):
        bar = snap.get("bar")
        if snap.get("panel"):
            return                                   # panel open: the bar read misses cards (取景胜地 22:14:41.8)
        if bar is None:
            # no bar line at all while units are on screen = every card is out (灌水贤者 21:38:25.9: the last card,
            # 召唤物, was used).  Two such reads in a row; the battle-end fade has an empty field instead.
            if snap.get("field") and self.prev_bar:
                self.empty_bar_run.append(snap)
                if len(self.empty_bar_run) >= EMPTY_BAR_READS:
                    first = self.empty_bar_run[0]
                    self.empty_bar_run = []
                    self._bar_diff([], first)
            else:
                self.empty_bar_run = []
            return
        self.empty_bar_run = []
        self._bar_diff(bar, snap)

    def _bar_diff(self, bar, snap):
        if self.prev_bar is not None:
            prev, cur = {}, {}
            for c in self.prev_bar:
                prev.setdefault(_key(c), []).append(c)
            for c in bar:
                cur.setdefault(_key(c), []).append(c)
            gone, new = [], []
            for k, lst in prev.items():
                if len(lst) > 1 and any(c.get("summon_name") for c in lst):
                    lst = _summon_order(lst, cur.get(k, []))
                gone += lst[:max(0, len(lst) - len(cur.get(k, [])))]
            for k, lst in cur.items():
                new += lst[:max(0, len(lst) - len(prev.get(k, [])))]
            # the same card changing face: a raised/selected card loses its name ('?') or a '?' gets recognised;
            # a cooldown card turning available ('?[近卫 28 冷却]' -> '拉普兰德[近卫 28 可放]').
            for g in list(gone):
                m = None
                if not self._cooldown(g):
                    m = next((n for n in new if not self._cooldown(n) and n.get("role") == g.get("role")
                              and n.get("cost") == g.get("cost") and bool(n.get("name")) != bool(g.get("name"))), None)
                else:
                    # a cooldown card read again with another cost (OCR) or turning available: the same card
                    m = next((n for n in new if n.get("role") == g.get("role")
                              and (n.get("cost") == g.get("cost") or self._cooldown(n))
                              and (not g.get("name") or n.get("name") in (None, g.get("name")))), None)
                if m is None and not self._cooldown(g) and any(_key(f) == _key(g) for f in self.fresh_prev):
                    # a cooldown card misread as available for one read and cooling again ('?[特种 冷却36.6s]' ->
                    # '?[特种 0费 可放]' -> '?[特种 冷却35.6s]', 永无安宁 run 7 22:37:37): the same card, not a deploy
                    m = next((n for n in new if self._cooldown(n) and n.get("role") == g.get("role")
                              and (not g.get("name") or n.get("name") in (None, g.get("name")))), None)
                if m is not None:
                    gone.remove(g)
                    new.remove(m)
            back = [c for c in new if self._cooldown(c)]
            fresh = [c for c in new if not self._cooldown(c)]
            left = [c for c in gone if not self._cooldown(c)]
            t = snap["t"]
            # more cooldown cards of a class than in any read of the last 3 s = a real return; a card that only
            # flickered out of one read and back is not (a second operator of the same class still counts)
            counts = {}
            for c in bar:
                if self._cooldown(c):
                    counts[c.get("role")] = counts.get(c.get("role"), 0) + 1
            recent = [cn for tt, cn in self.cool_counts if t - tt <= 3.0]
            keep = []
            for c in back:
                role = c.get("role")
                allowed = counts.get(role, 0) - max([cn.get(role, 0) for cn in recent] or [0])
                if sum(1 for k in keep if k.get("role") == role) < allowed:
                    keep.append(c)
            back = keep
            self.cool_counts = [x for x in self.cool_counts if t - x[0] <= 3.0] + [(t, counts)]
            new_summon_card = any(is_summon_card(c) for c in fresh)
            # 1) operator cards that left: pending (a card that left AND came back within one interval is matched
            #    by its cooldown card below -> deploy_unseen; rogue8 0061-0062: 维什戴尔 24 -> ?狙击 36)
            for c in left:
                if is_summon_card(c):
                    continue
                hint = None
                if not c.get("name"):
                    hint = next((h["name"] for h in reversed(self.card_hints)
                                 if h["role"] == c["role"] and (h["cost"] in (None, c.get("cost")))), None)
                ent = self._card_entry(c, snap, hint=hint)
                if new_summon_card:
                    ent["brought_summon_card"] = True      # its 召唤物 card appeared: this operator is on the field
                self.cards.append(ent)
                if summoner_tokens(ent.get("name")):
                    self.windows.append({"owner": ent["name"], "t": snap["t"], "kind": "talent",
                                         "quota": TALENT_QUOTA, "used": 0, "owner_tile": None, "card": ent["id"]})
            if new_summon_card and not any(not is_summon_card(c) for c in left):
                # the 召唤物 card showed up a read after its owner's card left
                prev_op = [c for c in self.cards if not c["summon"] and t - c["t"] <= 2.5
                           and c["status"] in ("pending", "placed")]
                if prev_op:
                    prev_op[-1]["brought_summon_card"] = True
            # 2) cooldown cards: an operator came off the field (and its 召唤物 card may go with it)
            withdrawn = set()
            for c in back:
                owner_un = self._card_back(c, snap)
                if owner_un is not None:
                    for g in left:
                        if is_summon_card(g) and id(g) not in withdrawn and self._owns_summon(owner_un):
                            withdrawn.add(id(g))
                            break
            # 3) 召唤物 cards that left: a card summon deploy, unless withdrawn with its owner
            for c in left:
                if not is_summon_card(c):
                    continue
                self.cards.append(self._card_entry(c, snap, status="withdrawn" if id(c) in withdrawn else "pending"))
            for c in fresh:
                # the same card reappearing = earlier OCR miss: drop it again (never deployed).  Same key first;
                # else the same class with a compatible name (it can come back with another face: '?[近卫 0费]' ->
                # '拉普兰德[近卫 21费]', 永无安宁 run 7)
                k = _key(c)
                recent = [p for p in reversed(self.cards) if p["status"] == "pending" and snap["t"] - p["t"] < 8
                          and p["summon"] == is_summon_card(c)
                          and not (p.get("summon_name") and c.get("summon_name")
                                   and p["summon_name"] != c["summon_name"])]
                p = next((p for p in recent if p.get("bar_key", _key(p)) == k), None) or \
                    next((p for p in recent if p.get("role") == c.get("role")
                          and (not p.get("name") or not c.get("name") or p["name"] == c["name"])), None)
                if p is not None:
                    p["status"] = "ocr_miss"
                    self.windows = [w for w in self.windows if w.get("card") != p["id"]]
            self.fresh_prev = fresh
        self.prev_bar = bar
        self.prev_t_bar = snap["t"]

    prev_t_bar = None

    def _card_entry(self, c, snap, status="pending", hint=None):
        self._cid += 1
        nm = c.get("name") or hint
        if nm == "召唤物":
            nm = None
        ent = {"id": self._cid, "name": nm, "role": c.get("role"), "cost": c.get("cost"), "t": snap["t"],
               "bar_key": _key(c), "t_prev": self.prev_t_bar, "frame": snap.get("frame"), "status": status,
               "name_source": "bar" if c.get("name") else ("raised_card_panel" if hint else None),
               "summon": is_summon_card(c), "tile": None, "event": None}
        if ent["summon"] and c.get("summon_name"):
            # ark #19: `棋子[召唤物 3费 可放]` -> the summon's own name; owner from `召唤物卡: 棋子×6(望的, …)`
            ent["summon_name"] = c["summon_name"]
            ent["summon_owner"] = self.summon_card_owner.get(c["summon_name"]) or gd.token_owner(c["summon_name"])
        return ent

    def _owns_summon(self, un_or_card):
        nm = un_or_card.get("name")
        card = self._card(un_or_card["card"]) if un_or_card.get("card") else None
        return bool(un_or_card.get("brought_summon_card") or (card or {}).get("brought_summon_card")
                    or (nm and gd.card_tokens(nm)))

    def _card_back(self, c, snap):
        """a cooldown / '?' card appeared: an operator came off the field.  Matched first against operators on the
        field (named, then by class; a missing tile first), then against cards still owed a tile (an undecided
        tile of theirs that vanished, else `deploy_unseen`).  -> the departed unit (or card) or None."""
        role, name = c.get("role"), c.get("name")
        ops = [un for un in self.units.values() if un["kind"] == "op" and
               ((name and un.get("name") == name) or (not name and un.get("role") == role))]
        if not ops and not name:
            # units already there when the recorder started have no class: match a name of that class
            ops = [un for un in self.units.values() if un["kind"] == "op" and not un.get("role")
                   and (not un.get("name") or (gd.op_info(un["name"], role) or {}).get("class") == role)]
        if ops:
            ops.sort(key=lambda u: (u.get("miss_t") is None, -(u.get("miss_t") or 0), u.get("since_t") or 0))
            un = ops[0]
            self._op_leave(tuple(un["tile"]), un, snap, c)
            return un
        p = next((p for p in reversed(self.pending(summon=False)) if (name and p.get("name") == name) or
                  (not name and p.get("role") == role)), None)
        if p is None:
            return None
        # its tile may be an undecided one that just vanished
        und = [un for un in self.units.values() if un["kind"] == "unknown" and p["id"] in un.get("cands", [])]
        und.sort(key=lambda u: (u.get("miss_t") is None, -(u.get("miss_t") or 0)))
        if und and und[0].get("miss_t") is not None:
            un = und[0]
            self._bind(tuple(un["tile"]), un, p, snap, "card_back")
            self._op_leave(tuple(un["tile"]), un, snap, c)
            return un
        p["status"] = "unseen"
        ev = self._ev("deploy_unseen", snap, name=p.get("name") or p.get("summon_name"), name_source=p.get("name_source"),
                      owner=p.get("summon_owner"), role=p.get("role"),
                      cost_paid=p.get("cost"), summon=p.get("summon"), card_left_t=p["t"], t_prev=p.get("t_prev"),
                      card_back_t=snap["t"], redeploy_cost=c.get("cost"),
                      evidence="card left the bar, came back on cooldown, no tile ever tied to it")
        self._retime(ev, p["t"], p.get("frame"))
        p["event"] = ev["id"]
        return p

    # ------------------------------------------------------------------------------------------ ark hints
    def _facing_vote(self, unit, snap, kind, direction):
        # see, cards and the summon annotation can all describe one capture. Count it once for this occupant.
        if snap.get("field_mismatch") or self.prev_dragging:
            return
        frames = unit.setdefault("_facing_reads", {}).setdefault(kind, {})
        rid = self._rid(snap)
        tally_key = {"arrow": "ark_arrow_dirs", "sprite": "ark_sprite_dirs", "unsure": "ark_unsure"}.get(kind)
        tally = unit.setdefault(tally_key, {}) if tally_key else {}
        if rid in frames:
            old = frames[rid]
            if old is None or old == direction:
                return
            if tally_key:
                tally[old] -= 1
                if tally[old] == 0:
                    del tally[old]
            frames[rid] = None   # two directions from the same capture: neither gets a vote
        else:
            frames[rid] = direction
            if tally_key:
                tally[direction] = tally.get(direction, 0) + 1
        if kind == "arrow":
            unit["ark_arrow"] = sum(tally.values())
        elif kind == "noarrow":
            unit["ark_noarrow_up"] = len(frames)

    def _ark_hints(self, snap):
        """ark's own per-tile names / facing / summon tags: weak evidence, validated against the bar.  Not from
        reads taken while a card is lifted (drag previews / garbage tiles)."""
        if snap.get("panel") or snap.get("field") is None or snap.get("dragging"):
            return
        t = snap["t"]
        for u in snap["field"]:
            if u.get("name"):
                self.name_hints[_tile(u)] = (u["name"], t)
        for f in snap.get("ark_facing") or []:
            tile = (f["r"], f["c"])
            if f.get("name") and gd.op_info(f["name"]):
                self.name_hints[tile] = (f["name"], t)
            un = self.units.get(tile)
            if un is not None and not snap.get("side_view"):
                if f.get("name") and un.get("name") and f["name"] != un["name"]:
                    continue   # the bar/field tracker resolves a replacement later in this read
                un["ark_face"] = [f["dir"], f["src"], f["sure"]]
                kind = facing.ark_src_kind(f["src"])
                if not f["sure"]:
                    # ark #7 `左?(模型:小人是正面不是背面,箭头被挡住)` / `上?(没看到箭头,…)`: needs confirmation
                    k = "%s?(%s)" % (f["dir"], f["src"])
                    self._facing_vote(un, snap, "unsure", k)
                elif kind == "arrow":
                    self._facing_vote(un, snap, "arrow", f["dir"])
                elif kind == "sprite":
                    # ark #10 `右(小人图像:和记住的同名干员对比)`
                    self._facing_vote(un, snap, "sprite", f["dir"])
                elif kind == "noarrow" and f["dir"] == "上":
                    self._facing_vote(un, snap, "noarrow", "上")
        for s in snap.get("ark_summons") or []:
            un = self.units.get((s["r"], s["c"]))
            if un is not None:
                un["ark_token"] = [s.get("token"), s.get("owner"), s.get("bar_card")]
                if un.get("kind") == "card_summon" and s.get("bar_card") and un.get("event"):
                    # ark #19 `2,4=结构性原理(机械师的, 部署栏召唤物卡放的)`: fill a card summon's missing name / owner
                    ev = next((e for e in self.events if e["id"] == un["event"]), None)
                    if ev is not None and not ev.get("name") and s.get("token") not in (None, "召唤物"):
                        ev["name"], ev["name_source"] = s["token"], "ark_field"
                        un["name"] = s["token"]
                    if ev is not None and not ev.get("owner") and s.get("owner"):
                        ev["owner"] = un["owner"] = s["owner"]
                if s.get("dir") and not snap.get("side_view"):
                    # ark called it a summon but saw an arrowhead on it (取景胜地 5,1 拉普兰德 `…的)朝右`)
                    self._facing_vote(un, snap, "arrow", s["dir"])

    # ------------------------------------------------------------------------------------------ ark #68 token cards
    @staticmethod
    def _hms_t(hms, snap):
        """`21:13:18` of an ark #68 entry -> wall time, taken relative to this read (its `HH:MM:SS.mmm` frame label when
        it has one, else the local clock) so a replay elsewhere gives the same time; the middle of that whole second."""
        try:
            h, m, s = (int(x) for x in str(hms).split(":"))
        except ValueError:
            return None
        t = snap["t"]
        fm = re.match(r"^(\d{1,2}):(\d{2}):(\d{2}(?:\.\d+)?)$", str(snap.get("frame") or ""))
        if fm:
            ref = int(fm.group(1)) * 3600 + int(fm.group(2)) * 60 + float(fm.group(3))
        else:
            lt = time.localtime(t)
            ref = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec + (t % 1.0)
        return t + ((h * 3600 + m * 60 + s + 0.5 - ref + 43200.0) % 86400.0 - 43200.0)

    def _event_or_none(self, eid):
        return next((e for e in self.events if e["id"] == eid), None) if eid is not None else None

    def _token_card_lines(self, snap):
        """ark #68 entries -> token_card events.  The same entry repeats on every read until it ages out (6 per
        battle): time + drop point is the key.  A count that was `还没变` when first read is filled in later."""
        for d in snap.get("ark_token_cards") or []:
            key = (d.get("time"), d.get("x"), d.get("y"))
            ev = self._event_or_none(self.token_cards.get(key))
            if ev is None:
                t_drop = self._hms_t(d.get("time"), snap)
                if t_drop is None or (self.battle_start_t is not None and t_drop < self.battle_start_t - 60.0):
                    continue
                tile = [d["r"], d["c"]] if d.get("r") is not None and d.get("c") is not None else None
                ev = self._ev("token_card", snap, name=d.get("name"), owner=d.get("owner"),
                              stage_device=bool(d.get("stage_device")), tile=tile,
                              tile_kind=self._kind_cn(tile) if tile else None, dir=d.get("dir"),
                              direction=DIR_EN.get(d.get("dir")), drop=[d["x"], d["y"]], drop_time=d.get("time"),
                              count_from=d.get("count_from"), count_to=d.get("count_to"),
                              count_state=d.get("count_state"), count_text=d.get("count_text"), note=d.get("note"),
                              maybe_not_placed=bool(d.get("maybe_not_placed")), bar_age_s=d.get("bar_age_s"),
                              source="ark68", first_read_t=snap["t"], card=None, same_as=None, unit_tile=None,
                              tile_seen_t=None)
                self._retime(ev, t_drop)
                self.token_cards[key] = ev["id"]
                continue
            st = d.get("count_state")
            if st and st != "pending" and (st, d.get("count_from"), d.get("count_to")) != \
                    (ev.get("count_state"), ev.get("count_from"), ev.get("count_to")):
                ev.update(count_from=d.get("count_from"), count_to=d.get("count_to"), count_state=st,
                          count_text=d.get("count_text"), count_t=snap["t"])
            if d.get("name") and not ev.get("name"):
                ev.update(name=d["name"], owner=d.get("owner"), stage_device=bool(d.get("stage_device")))
                un = next((u for u in self.units.values() if u.get("token_card") == ev["id"]), None)
                if un is not None and not un.get("name"):
                    un["name"], un["owner"] = ev["name"], ev.get("owner")
            if d.get("note") and d["note"] != ev.get("note"):
                ev.update(note=d["note"], maybe_not_placed=bool(d.get("maybe_not_placed")), bar_age_s=d.get("bar_age_s"))
            if d.get("dir") and not ev.get("dir"):
                ev.update(dir=d["dir"], direction=DIR_EN.get(d["dir"]))

    def _link_token_cards(self, snap, final=False):
        """tie each token_card to the 召唤物 card that left the bar for it (-> an existing `summon` event takes the
        line's name / tile / facing) or to the field unit that showed up on its tile (-> the tracker's own token
        guess for that unit is dropped).  final: a summon card it claimed that never got a tile is not unplaced."""
        evs = sorted((e for e in (self._event_or_none(i) for i in self.token_cards.values()) if e is not None),
                     key=lambda e: (e["t"] or 0, e["id"]))
        for ev in evs:
            p = self._card(ev["card"]) if ev.get("card") is not None else None
            if p is not None and p["status"] == "ocr_miss":         # the card only flickered out of one bar read
                p.pop("token_card", None)
                p.pop("token_card_tile", None)
                ev["card"] = ev["card_left_t"] = None
                p = None
            if p is None and ev.get("count_state") not in ("changed", "unchanged"):
                p = self._tc_card(ev)
            if p is not None:
                self._tc_summon(ev, p)
            if ev.get("tile") and not ev.get("unit_tile") and not ev.get("same_as"):
                self._tc_unit(ev)
        if final:
            for p in self.cards:
                if p["status"] == "pending" and p.get("token_card"):
                    ev = self._event_or_none(p["token_card"])
                    p["status"], p["event"] = "token_card", p["token_card"]
                    p["tile"] = list(ev["tile"]) if ev and ev.get("tile") else None

    def _tc_card(self, ev):
        """the 召唤物 card that left the bar -2..+12 s after this drop (count went to `卡离开了部署栏`, or not read yet)."""
        cands = [p for p in self.cards if p["summon"] and not p.get("token_card") and p["status"] in ("pending", "placed")
                 and TC_CARD[0] <= p["t"] - ev["t"] <= TC_CARD[1]
                 and (not ev.get("name") or not p.get("summon_name") or p["summon_name"] == ev["name"])]
        if not cands:
            return None
        p = min(cands, key=lambda c: abs(c["t"] - ev["t"] - 1.0))
        p["token_card"] = ev["id"]
        if ev.get("tile"):
            p["token_card_tile"] = list(ev["tile"])
        ev.update(card=p["id"], card_left_t=p["t"], cost_paid=p.get("cost"))
        return p

    def _tc_summon(self, ev, p):
        """the bar diff already made this card a `summon` deploy: the line's name / owner / tile / facing win; the
        token_card is `same_as` that event (one deploy, not two).  Idempotent (runs on every read)."""
        se = self._event_or_none(p.get("event")) if p["status"] == "placed" else None
        if se is None or se["type"] != "summon":
            return
        ev["same_as"] = se["id"]
        se["token_card"] = ev["id"]
        if ev.get("name") and se.get("name") != ev["name"]:
            se.setdefault("name_tracker", se.get("name"))
            se["name"], se["name_source"] = ev["name"], "ark68_token_card"
        if ev.get("stage_device"):
            if se.get("owner") is not None:
                se.setdefault("owner_tracker", se.get("owner"))
            se["owner"], se["stage_device"] = None, True
        elif ev.get("owner") and se.get("owner") != ev["owner"]:
            se.setdefault("owner_tracker", se.get("owner"))
            se["owner"] = ev["owner"]
        if ev.get("tile") and list(se.get("tile") or []) != list(ev["tile"]):
            se.setdefault("tile_tracker", list(se["tile"]) if se.get("tile") else None)
            se["tile"], se["tile_kind"] = list(ev["tile"]), self._kind_cn(ev["tile"])
        if ev.get("dir"):
            se["token_card_dir"] = ev["dir"]
        ev["unit_tile"] = se.get("tile_tracker") or se.get("tile")
        ev["tile_seen_t"] = se.get("tile_seen_t")
        un = next((u for u in self.units.values() if u.get("event") == se["id"]), None)
        if un is not None:
            un["token_card"] = ev["id"]
            un["name"], un["owner"] = se.get("name"), se.get("owner")

    def _tc_unit(self, ev):
        """a field unit the tracker took for a skill / talent token (no card left the bar: the count on the card just
        went down) within one tile of the drop and first seen -3..+20 s around it IS the card's unit."""
        tile = tuple(ev["tile"])
        best = None
        for ut, un in self.units.items():
            if un["kind"] != "token" or un.get("token_card") or _dist(ut, tile) > TC_DIST:
                continue
            dt = un["since_t"] - ev["t"]
            if not TC_BORN[0] <= dt <= TC_BORN[1]:
                continue
            k = (_dist(ut, tile), abs(dt))
            if best is None or k < best[0]:
                best = (k, ut, un)
        if best is None:
            return
        _, ut, un = best
        old = self._event_or_none(un.get("event"))
        if old is not None:
            ev["replaced_token"] = {k: old.get(k) for k in ("id", "type", "name", "owner", "owner_basis")}
            if old.get("owner_basis") in ("skill", "talent"):
                ws = [w for w in self.windows if w["owner"] == old.get("owner") and w["kind"] == old["owner_basis"]
                      and w["used"] > 0]
                if ws:
                    min(ws, key=lambda w: abs(w["t"] - un["since_t"]))["used"] -= 1
            self.events = [e for e in self.events if e is not old]
            self._new = [e for e in self._new if e is not old]
            for e in self.events:
                if e.get("unit_event") == old["id"]:
                    e["unit_event"] = ev["id"]
        un["kind"], un["summon"] = "card_summon", True
        un["name"], un["owner"] = ev.get("name"), ev.get("owner")
        un["event"] = un["token_card"] = ev["id"]
        ev["unit_tile"], ev["tile_seen_t"] = list(ut), un["since_t"]

    def _valid_name(self, tile, t, name=None):
        """a name ark put on this tile that the bar can back: an operator whose card is pending (left the bar,
        not placed).  Names of operators whose card sits in the bar on cooldown / already placed are ignored
        (取景胜地 22:15:36: ark named the 召唤物 on 1,1 `拉普兰德` while her card was cooling down)."""
        if name is None:
            h = self.name_hints.get(tuple(tile))
            if not h or t - h[1] > 3.0:
                return None
            name = h[0]
        if not name or not gd.op_info(name):
            return None
        if any(p.get("name") == name for p in self.pending(summon=False)):
            return name
        return None

    # ------------------------------------------------------------------------------------------ reliability
    def _tracked(self):
        """units seen in the last reliable read (the set a mass vanish is judged against)."""
        last = self.field_read_ts[-1] if self.field_read_ts else None
        return {t for t, un in self.units.items() if not un.get("side_only") and last is not None
                and un.get("last_seen_t") == last}

    def _unreliable(self, snap):
        """None when this read may be diffed (appearances and departures), else the reason."""
        if snap.get("field") is None:
            return "no field" if not snap.get("panel") else "panel"
        if snap.get("panel"):
            return "panel"
        if snap.get("side_view"):
            return "side view"
        if snap.get("dragging"):
            return "card lifted"
        if self.prev_dragging:
            return "first read after a drag"
        cur = {_tile(u) for u in snap["field"]}
        tracked = self._tracked()
        vis = self._vision_present(snap)
        if not cur and not vis and len([u for u in self.units.values() if not u.get("side_only")]) >= 2:
            snap["suspect_empty"] = True
            return "empty with units tracked"
        vanished = tracked - cur - vis
        if len(vanished) >= 2 and len(vanished) >= 0.5 * len(tracked):
            if self.last_mass_vanish == vanished:
                self.last_mass_vanish = None            # the same tiles missing twice in a row: a real change
                return None
            self.last_mass_vanish = vanished
            return "mass vanish %d/%d" % (len(vanished), len(tracked))
        self.last_mass_vanish = None
        return None

    def _vision_new(self, snap, cur):
        """[(tile, 'arrow'|'changed'|'weak')] tiles the frame shows occupied that ark's list lacks and a pending
        operator / summon card could hold (normal view, no lifted card, no panel)"""
        v = snap.get("vision") or {}
        if v.get("view") != "normal" or v.get("raised") or v.get("panel"):
            return []
        pend = [p for p in self.cards if p["status"] == "pending"]
        if not pend:
            return []
        changed = v.get("changed") or {}
        out = []
        for r, c, score in v.get("boxes") or []:
            tile = (r, c)
            if tile in cur or tile in self.units or score < 0.15:
                continue
            if not any(self._fits(p, tile, snap["t"]) for p in pend):
                continue
            tv = (v.get("tiles") or {}).get("%d,%d" % tile) or {}
            if tv.get("arrow") and not tv.get("hud"):
                out.append((tile, "arrow"))
            elif changed.get("%d,%d" % tile):
                out.append((tile, "changed"))
            else:
                out.append((tile, "weak"))
        return out

    @staticmethod
    def _vision_present(snap):
        """tiles the vision worker sees occupied in this exact frame (weak operators_det boxes included)."""
        v = snap.get("vision") or {}
        if v.get("view") != "normal":
            return set()
        return {tuple(x[:2]) for x in v.get("boxes") or [] if x[2] >= 0.15}

    # ------------------------------------------------------------------------------------------ field
    def _side_view(self, snap):
        """panel-open side view (`cards` still lists tiles, the left panel hides some): appearances only, and only
        to place a deploy whose card already left the bar but whose tile the normal view never showed (圣聆初雪 on
        哀悼铁腕 1,8 behind the '剩余可放置角色' label).  Never while a card is lifted (drag preview tiles)."""
        for u in snap["field"]:
            tile = _tile(u)
            if tile in self.units:
                continue
            # no 60 s limit here: the unit was never seen in the normal view at all (哀悼铁腕: 158 s later); but the
            # card must have stayed out of the bar for a while (a flickering card is no deploy)
            ps = [p for p in self.pending(summon=False) if p["t"] <= snap["t"] - 2.0 and
                  self._role_fits(p.get("role"), self.tile_kind(tile), p.get("name"))]
            if not ps:
                continue
            cand = {"first_t": snap["t"], "first_frame": snap.get("frame"), "reads": {self._rid(snap)},
                    "name": u.get("name"), "t_prev": self.last_field_t, "side_view": True}
            un = self._new_unit(tile, cand, snap)
            self.units[tile] = un
            named = [p for p in ps if u.get("name") and p.get("name") == u["name"]]
            self._bind(tile, un, (named or ps)[0], snap, "side_view")
            un["side_only"] = True

    def _field(self, snap):
        ready = {tuple(tile) for tile in snap.get("skill_ready") or []}
        cur = {_tile(u): dict(u, ready=True) if _tile(u) in ready else u for u in snap["field"]}
        vis_present = self._vision_present(snap)
        first_battle_read = self.field_reads == 0      # units already there when the recorder first looked
        self.field_reads += 1
        self.field_read_ts.append(snap["t"])
        t = snap["t"]
        # 1) units on the field: presence, skills, replacement
        for tile, u in cur.items():
            un = self.units.get(tile)
            if un is None:
                continue
            if self._replacement(tile, un, u, snap):
                continue
            self._present(un, snap, u)
        # 2) new tiles (named ones first, incl. ark's name from a read just before, so 4,6=维什戴尔 binds before her
        #    token beside her: 木本玉米 21:46:39.6)
        order = sorted((tl for tl in cur if tl not in self.units),
                       key=lambda tl: (not self._valid_name(tl, t, cur[tl].get("name")), tl))
        self._read_new = list(order)
        for tile in order:
            u = cur[tile]
            if tile in self.recent_left and t - self.recent_left[tile] < 3.0:
                continue                                # a departed operator still fading out
            cand = self.new_cand.setdefault(tile, {"first_t": t, "first_frame": snap.get("frame"), "reads": set(),
                                                   "name": None, "t_prev": self.last_field_t})
            cand["reads"].add(self._rid(snap))
            cand["count"] = len(cand["reads"])
            cand["name"] = u.get("name") or cand["name"]
            cand["ready"] = cand.get("ready") or u.get("ready")
            if self._arrow_at(snap, tile) or any((f["r"], f["c"]) == tile and f["src"] == "箭头"
                                                 for f in snap.get("ark_facing") or []):
                cand["arrow"] = True
            owed = any(self._fits(p, tile, cand["first_t"]) for p in self.cards if p["status"] == "pending")
            # units already standing when the recorder first looked (started mid-battle, no card left yet)
            before = first_battle_read and not self.saw_pre and not self.cards
            if self._late_single_read(tile, cand) and not self._revivable(tile, t):
                cand["late_wait"] = True
                continue                                # wait for a second frame (late-unit guard)
            if cand["count"] >= 2 or owed or self._valid_name(tile, t, cand["name"]) or cand.get("arrow") or \
                    before or self._revivable(tile, t):
                del self.new_cand[tile]
                self._confirm_new(tile, cand, snap, before_recording=before)
        # 2b) deploy localisation from the frame: a pending card's unit that ark's field list misses (weak
        #     operators_det box 0.15-0.3 / grass / shield bubble) but the vision worker sees on a fitting tile with
        #     its own direction marker, or with a weak box where the frame changed against the battle-start frame
        #     (木本玉米 run 7: 机械师 on 4,5 was missing from 16 reads, box 0.36 in the first frame taken)
        for tile, ev in self._vision_new(snap, cur):
            if tile in self.units:
                continue
            cand = self.new_cand.setdefault(tile, {"first_t": t, "first_frame": snap.get("frame"), "reads": set(),
                                                   "name": None, "t_prev": self.last_field_t})
            cand["reads"].add(self._rid(snap))
            cand["count"] = len(cand["reads"])
            cand["vision"] = ev
            if ev == "arrow":
                cand["arrow"] = True
            if self._late_single_read(tile, cand):
                cand["late_wait"] = True
                continue                                # wait for a second frame (late-unit guard)
            if ev in ("arrow", "changed") or cand["count"] >= 2:
                del self.new_cand[tile]
                self._confirm_new(tile, cand, snap)
                un = self.units.get(tile)
                if un is not None and un.get("event"):
                    self._event(un["event"])["tile_source"] = "vision_" + ev
        for tile in list(self.new_cand):
            if tile not in cur and tile not in vis_present:
                c = self.new_cand[tile]
                if c.get("late_wait") and t - c["first_t"] <= LATE_KEEP_S:
                    continue                             # late-unit guard: a flickering real unit gets a 2nd read
                del self.new_cand[tile]                  # seen once, then gone: detector noise
        # 3) missing units
        for tile, un in list(self.units.items()):
            if tile in cur or un.get("side_only"):
                continue
            if tile in vis_present:
                un["weak_seen"] = un.get("weak_seen", 0) + 1     # the vision worker still sees it (weak box)
                continue
            un.setdefault("miss_reads", set()).add(self._rid(snap))
            un["miss"] = len(un["miss_reads"])
            if "miss_t" not in un:
                un["miss_t"], un["miss_frame"] = t, snap.get("frame")
            span = t - un["miss_t"]
            if un["kind"] in ("token", "card_summon") and un["miss"] >= 2 and span >= TOKEN_GONE_S:
                self._token_gone(tile, un, snap)
            elif un["kind"] == "unknown" and un["miss"] >= 2 and span >= UNKNOWN_GONE_S:
                self._unknown_gone(tile, un, snap)
        self.last_field_t = t

    last_field_t = None
    field_reads = 0

    def _present(self, un, snap, u):
        un.pop("side_only", None)
        un["miss"] = 0
        un.pop("miss_reads", None)
        un.pop("miss_t", None)
        un.pop("miss_frame", None)
        un["last_seen_t"], un["last_seen_frame"] = snap["t"], snap.get("frame")
        if un["kind"] == "op" and not un.get("name") and u.get("name"):
            self._name_unit(un, u["name"])
        if u.get("ready"):
            un["ready_seen"] = un.get("ready_seen", 0) + 1
        if self._arrow_at(snap, tuple(un["tile"])):
            un["vis_arrow"] = un.get("vis_arrow", 0) + 1
        if un["kind"] != "token":
            self._skill(un, u, snap)

    def _name_unit(self, un, name):
        """an operator placed from a '?' card that ark names later (its own tracker): accept a squad operator of
        the card's class that is not standing elsewhere."""
        info = gd.op_info(name, un.get("role"))
        if not info or (un.get("role") and info["class"] != un["role"]):
            return
        if any(o is not un and o["kind"] == "op" and o.get("name") == name for o in self.units.values()):
            return
        un["name"], un["name_source"] = name, "ark_field"
        ev = self._event(un["event"])
        ev["name"], ev["name_source"] = name, "ark_field"
        ev["redeploy"] = any(x["type"] == "deploy" and x.get("name") == name and x["id"] != ev["id"]
                             and x["t"] < ev["t"] for x in self.events)
        c = self._card(un.get("card")) if un.get("card") else None
        if c is not None:
            c["name"], c["name_source"] = name, "ark_field"
        for e in self.events:
            if e.get("unit_event") == un.get("event"):
                e["name"] = name
        if summoner_tokens(name) and c is not None and not any(w.get("card") == c["id"] for w in self.windows):
            self.windows.append({"owner": name, "t": c["t"], "kind": "talent", "quota": TALENT_QUOTA, "used": 0,
                                 "owner_tile": list(un["tile"]), "card": c["id"]})

    @staticmethod
    def _arrow_at(snap, tile):
        """an arrowhead under this tile in the read's own frame = operator (or card summon) evidence; tokens have
        none.  The box may be weak (that is when it helps most); HUD / grass / flash zones do not count.  The
        facing DIRECTION is decided separately (facing.decide, clean frames only)."""
        v = snap.get("vision") or {}
        if v.get("view") != "normal" or v.get("raised") or v.get("panel"):
            return None
        tv = (v.get("tiles") or {}).get("%d,%d" % tuple(tile)) or {}
        if tv.get("hud") or (tv.get("green") or 0) >= 0.25 or (tv.get("flash") or 0) >= 0.25:
            return None
        return tv.get("arrow")

    def _late_single_read(self, tile, cand):
        """late-unit guard: True while a candidate tile has been read in only one frame and every pending card that
        fits it left more than LATE_GUARD_S before it was first seen (no card that could have just been placed).
        Tiles no pending card fits are not affected (tokens / noise follow their own rules)."""
        if not TRACK_LATE_UNIT_GUARD_ON or cand.get("count", 0) >= 2:
            return False
        fit = [p for p in self.cards if p["status"] == "pending" and self._fits(p, tile, cand["first_t"])]
        return bool(fit) and all(cand["first_t"] - p["t"] > LATE_GUARD_S for p in fit)

    def _fits(self, p, tile, first_t):
        """card p may be the unit first seen on tile at first_t: the right ground type, the right time window,
        not a name that contradicts ark's name for the tile."""
        if p["t"] > first_t + EARLY_S or first_t - p["t"] > LATE_S:
            return False
        if p["summon"]:
            if ARK68_TOKEN_CARD_ON and p.get("token_card_tile"):
                return _dist(p["token_card_tile"], tile) <= TC_DIST   # ark #68 says where the user dropped it
            return True
        return self._role_fits(p.get("role"), self.tile_kind(tile), p.get("name"))

    def _revivable(self, tile, t):
        g = self.recent_gone.get(tile)
        if not g or t - g["t"] > REVIVE_S:
            return False
        return not any(p["t"] > g["t"] - 0.01 for p in self.cards if p["status"] in ("pending", "placed")
                       and p["t"] <= t)

    def _new_unit(self, tile, cand, snap, kind="unknown"):
        return {"tile": list(tile), "kind": kind, "name": None, "name_source": None, "role": None, "cost": None,
                "summon": False, "since_t": cand["first_t"], "first_frame": cand.get("first_frame"), "miss": 0,
                "ready": bool(cand.get("ready")), "ready_seen": 1 if cand.get("ready") else 0, "notready": 0,
                "last_seen_t": snap["t"], "last_seen_frame": snap.get("frame"),
                "vis_arrow": 1 if cand.get("arrow") else 0, "t_prev": cand.get("t_prev")}

    def _confirm_new(self, tile, cand, snap, before_recording=False):
        t0 = cand["first_t"]
        if self._revivable(tile, snap["t"]):
            self._revive(tile, snap)
            return
        name = self._valid_name(tile, snap["t"], cand.get("name"))
        ops = [p for p in self.pending(summon=False) if self._fits(p, tile, t0)]
        sums = [p for p in self.pending(summon=True) if self._fits(p, tile, t0)]
        un = self._new_unit(tile, cand, snap)
        self.units[tile] = un
        if name:
            p = next(p for p in self.pending(summon=False) if p.get("name") == name)
            self._bind(tile, un, p, snap, "ark_field")
            return
        if before_recording and not ops and not sums:
            un["kind"] = "op"
            nm = cand.get("name") if cand.get("name") and gd.op_info(cand["name"]) else None
            un["name"], un["name_source"] = nm, ("ark_field" if nm else None)
            ev = self._ev("deploy", snap, tile=list(tile), name=nm, name_source=un["name_source"], role=None,
                          cost_paid=None, tile_kind=self._kind_cn(tile), redeploy=False, before_recording=True,
                          t_prev=cand.get("t_prev"), card_left_t=None)
            self._retime(ev, t0, cand.get("first_frame"))
            un["event"] = ev["id"]
            return
        if not ops and not sums:
            if cand.get("arrow"):
                un["vis_arrow"] = un.get("vis_arrow") or 1
            self._make_token(tile, un, snap)
            return
        if not ops:
            self._bind(tile, un, min(sums, key=lambda p: p["t"]), snap, "bar")
            return
        windows = self._open_windows(tile, t0)
        # a summoner comes before her own tokens: the first fitting tile after her card left is her
        own = [p for p in ops if any(w["card"] == p["id"] for w in windows)]
        if windows and own and all(w.get("card") in {p["id"] for p in own} for w in windows):
            self._bind(tile, un, own[0], snap, "bar")
            twins = [list(tl) for tl in getattr(self, "_read_new", []) if tl != tile and tl not in self.units
                     and self._fits(own[0], tl, t0)]
            if twins:                                    # her token may be the other one: say so
                self._event(un["event"])["tile_ambiguous"] = twins
            return
        if not windows or self._evidence_op(un, cand):
            self._bind(tile, un, self._best_card(ops, tile, cand), snap, "bar")
            return
        # could be the operator or a fresh token: decide later on evidence
        un["cands"] = [p["id"] for p in ops]
        ev = self._ev("unit_seen", snap, tile=list(tile), name=None, role=None, tile_kind=self._kind_cn(tile),
                      undecided=True, candidates=[p.get("name") or "?" + (p.get("role") or "") for p in ops],
                      windows=[w["owner"] + ":" + w["kind"] for w in windows], t_prev=cand.get("t_prev"))
        self._retime(ev, t0, cand.get("first_frame"))
        un["event"] = ev["id"]

    def _kind_cn(self, tile):
        k = self.tile_kind(tile)
        return gd.KIND_CN.get(k) if k else None

    def _best_card(self, ops, tile, cand):
        nm = cand.get("name")
        same = [p for p in ops if nm and p.get("name") == nm]
        return same[0] if same else min(ops, key=lambda p: p["t"])

    @staticmethod
    def _evidence_op(un, cand=None):
        """text / vision evidence that a tile holds an operator (tokens have no manual skill and no marker)."""
        return bool(un.get("ready_seen") or un.get("skill_seen") or un.get("ark_arrow") or un.get("vis_arrow")
                    or (cand or {}).get("ready") or (cand or {}).get("arrow"))

    def _open_windows(self, tile, t):
        """token windows that could explain a new unit on tile at t (quota left, owner close enough)."""
        out = []
        for w in self.windows:
            if w["used"] >= w["quota"]:
                continue
            if w["kind"] == "talent" and not (w["t"] - 0.5 <= t <= w["t"] + TALENT_WINDOW):
                continue
            if w["kind"] == "skill" and not (w["t"] + SKILL_WINDOW[0] <= t <= w["t"] + SKILL_WINDOW[1]):
                continue
            if w.get("owner_tile") and _dist(w["owner_tile"], tile) > TOKEN_RANGE:
                continue
            if w.get("owner_tile") and tuple(w["owner_tile"]) == tuple(tile):
                continue
            out.append(w)
        return out

    def _bind(self, tile, un, p, snap, src):
        """tie card p to the unit on tile: a deploy (operator) or a summon (召唤物 card) at the card time."""
        old = un.get("event")
        p["status"], p["tile"] = "placed", list(tile)
        un["card"] = p["id"]
        un["role"], un["cost"] = p.get("role"), p.get("cost")
        un.pop("cands", None)
        if p["summon"]:
            un["kind"], un["summon"] = "card_summon", True
            ark_tok = un.get("ark_token") or [None, None, None]
            ark_name = ark_tok[0] if ark_tok[0] not in (None, "召唤物") and ark_tok[2] else None
            owner = p.get("summon_owner") or self._summon_owner(p) or (ark_tok[1] if ark_tok[2] else None)
            un["owner"] = owner
            name = p.get("summon_name") or ark_name or ((gd.card_tokens(owner) or [None])[0] if owner else None)
            typ, nsrc = "summon", "bar"
        else:
            un["kind"] = "op"
            name = p.get("name")
            nsrc = (src if src == "ark_field" else p.get("name_source")) if name else None
            typ = "deploy"
        un["name"], un["name_source"] = name, nsrc
        redeploy = bool(name) and typ == "deploy" and any(
            e["type"] == "deploy" and e.get("name") == name for e in self.events)
        kw = dict(tile=list(tile), name=name, name_source=nsrc, role=p.get("role"), cost_paid=p.get("cost"),
                  tile_kind=self._kind_cn(tile), redeploy=redeploy, t_prev=p.get("t_prev"), card_left_t=p["t"],
                  tile_seen_t=un["since_t"], bind=src)
        if typ == "summon":
            kw["owner"] = un.get("owner")
        if src == "side_view":
            kw["tile_source"] = "side_view"
        if old is not None:                              # an undecided unit_seen resolved: same unit, same event
            ev = self._event(old)
            ev["type"] = typ
            ev.pop("undecided", None)
            ev.update(kw)
            ev["resolved_t"] = snap["t"]
        else:
            ev = self._ev(typ, snap, **kw)
        ev["bound_t"] = snap["t"]
        self._retime(ev, p["t"], p.get("frame"))
        if un["since_t"] < p["t"] - 0.01:
            ev["tile_seen_t"] = un["since_t"]
        un["event"] = ev["id"]
        p["event"] = ev["id"]
        for w in self.windows:
            if w.get("card") == p["id"]:
                w["owner_tile"] = list(tile)
        for e in self.events:                            # skills seen before it was decided
            if e.get("unit_event") == ev["id"] and e["type"] == "skill":
                e["name"] = name
        self._ambiguity(ev)

    def _summon_owner(self, p):
        owners = [c for c in self.cards if not c["summon"] and c.get("brought_summon_card") and c["t"] <= p["t"]]
        if owners:
            return owners[-1].get("name")
        for un in self.units.values():
            if un["kind"] == "op" and gd.card_tokens(un.get("name")):
                return un["name"]
        return None

    def _ambiguity(self, ev):
        """two cards that left in the same read tied to two tiles in the same read where swapping them also fits
        (both ranged, both melee): the bar cannot tell which is which (狂热敬虔 0065: 三角初华 and 维什戴尔 on two
        high tiles).  Keep the guess but flag it; `recorder.py merge --set "7=三角初华"` fixes a name.  A card
        summon placed in the same way counts as `召唤物` (rogue8 0063: 号角 / 结构性原理)."""
        if ev["type"] not in ("deploy", "summon") or ev.get("card_left_t") is None:
            return
        if ev["type"] == "deploy" and (ev.get("name_source") not in ("bar", "raised_card_panel") or not ev.get("name")):
            return
        for o in self.events:
            if o is ev or o["type"] not in ("deploy", "summon") or o.get("card_left_t") is None:
                continue
            if o["type"] == "deploy" and (o.get("name_source") not in ("bar", "raised_card_panel") or not o.get("name")):
                continue
            if ev["type"] == "summon" and o["type"] == "summon":
                continue
            if abs(o["card_left_t"] - ev["card_left_t"]) > 0.01 or \
                    abs(o.get("tile_seen_t", o["t"]) - ev.get("tile_seen_t", ev["t"])) > 0.01:
                continue
            if self._role_fits(ev.get("role"), self.tile_kind(o["tile"]), ev.get("name")) and \
                    self._role_fits(o.get("role"), self.tile_kind(ev["tile"]), o.get("name")):
                for a, b in ((ev, o), (o, ev)):
                    a.setdefault("name_ambiguous", [])
                    bn = b["name"] if b["type"] == "deploy" else "召唤物"
                    if bn not in a["name_ambiguous"]:
                        a["name_ambiguous"].append(bn)

    def _make_token(self, tile, un, snap, why=None):
        """a tile no operator card is owed: a skill / talent summon of the summoner whose window is open, or of
        the nearest summoner (`owner_guess`)."""
        t0 = un["since_t"]
        ws = self._open_windows(tile, t0)
        ws.sort(key=lambda w: (w["kind"] != "skill", abs(w["t"] - t0)))
        owner, how = None, None
        marker = bool(un.get("vis_arrow") or un.get("ark_arrow"))
        if ws and not marker:
            w = ws[0]
            w["used"] += 1
            owner, how = w["owner"], w["kind"]
        elif not marker:
            near = sorted(self.summoners_on_field().items(), key=lambda kv: _dist(kv[0], tile))
            if near and _dist(near[0][0], tile) <= TOKEN_RANGE + 1:
                owner, how = near[0][1]["name"], "nearest"
            else:
                sq = self.squad_summoners()
                if len(sq) == 1:
                    owner, how = sq[0], "squad"
        # skill / talent summons have no direction marker: a marked tile with no card owed is unexplained
        # (a card summon whose card was missed, an operator found after its card came back, detector noise)
        typ = "token" if owner else "unit_seen"
        un["kind"] = "token"                             # either way it departs like a token (no card owed)
        un["owner"] = owner
        tok = (summoner_tokens(owner) or [None])[0] if owner else None
        un["name"] = tok
        ev = self._ev(typ, snap, tile=list(tile), name=tok, owner=owner, owner_basis=how,
                      tile_kind=self._kind_cn(tile), why=why or ("direction marker, no card left" if marker else None),
                      t_prev=un.get("t_prev"))
        self._retime(ev, t0, un.get("first_frame"))
        un["event"] = ev["id"]

    def squad_summoners(self):
        return [n for n in self.squad if summoner_tokens(n)]

    def _replacement(self, tile, un, u, snap):
        """a different unit now stands where a token / undecided unit was (急不可耐 21:30:05-07: the user retreated
        the 魂灵之影 on 3,5 and put 阿米娅 there).  The old unit is closed at its miss time, a new deploy is created
        at the card time; the old event is never renamed.  -> True when replaced."""
        if un["kind"] not in ("token", "card_summon", "unknown"):
            return False                                 # an operator leaves only when its card comes back
        t = snap["t"]
        name = self._valid_name(tile, t, u.get("name"))
        ps = [p for p in self.pending(summon=False) if p["t"] > un["since_t"] + 0.5 and self._fits(p, tile, t)]
        card = None
        if name and name != un.get("name"):
            card = next((p for p in ps if p.get("name") == name), None)
        elif un["kind"] in ("token", "card_summon") and un.get("miss_t") is not None:
            later = [p for p in ps if p["t"] >= un["miss_t"] - 0.01]
            if later:
                card = min(later, key=lambda p: p["t"])
        if card is None:
            return False
        miss_t = un.get("miss_t") or card["t"]
        if un["kind"] == "op":
            self._op_leave(tile, un, snap, None, t_gone=miss_t)
        elif un["kind"] == "unknown":
            self._unknown_gone(tile, un, snap, t_gone=miss_t)
        else:
            self._token_gone(tile, un, snap, t_gone=miss_t)
        cand = {"first_t": t, "first_frame": snap.get("frame"), "t_prev": self.last_field_t, "ready": u.get("ready")}
        nu = self._new_unit(tile, cand, snap)
        self.units[tile] = nu
        self.recent_gone.pop(tile, None)
        self._bind(tile, nu, card, snap, "ark_field" if name else "replacement")
        self._event(nu["event"])["replaced"] = un.get("name") or un["kind"]
        return True

    # ------------------------------------------------------------------------------------------ departures
    def _keep_evidence(self, un):
        """copy what was seen of a unit onto its deploy / summon / token event (facing, markers, skill flags)."""
        if not un.get("event"):
            return
        try:
            ev = self._event(un["event"])
        except StopIteration:
            return
        for k in ("ark_face", "ark_arrow", "ark_arrow_dirs", "ark_token", "ready_seen", "vis_arrow", "skill_seen",
                  "weak_seen", "revived", "ark_sprite_dirs", "ark_noarrow_up", "ark_unsure"):
            if un.get(k):
                ev[k] = un[k]

    def _op_leave(self, tile, un, snap, card_back, t_gone=None):
        self._keep_evidence(un)
        if self.units.get(tile) is un:
            del self.units[tile]
        t_last = un.get("last_seen_t") or un["since_t"]
        gone_t = t_gone or min(x for x in (un.get("miss_t"), snap["t"]) if x is not None)
        ev = self._ev("leave", snap, tile=list(tile), name=un.get("name"), role=un.get("role"),
                      unit_event=un.get("event"), card_returned=card_back is not None,
                      redeploy_cost=(card_back or {}).get("cost"),
                      cost_up=bool(card_back and card_back.get("cost") and un.get("cost")
                                   and card_back["cost"] > un["cost"]),
                      gone_t=gone_t, card_back_t=snap["t"] if card_back else None, t_prev=t_last,
                      cause=None, cause_source=None)
        self._retime(ev, t_last, un.get("last_seen_frame"))
        self.recent_left[tile] = snap["t"]
        if un.get("card"):
            c = self._card(un["card"])
            if c:
                c["status"] = "left"
        return ev

    def _token_gone(self, tile, un, snap, t_gone=None):
        self._keep_evidence(un)
        if self.units.get(tile) is un:
            del self.units[tile]
        t = t_gone or un.get("miss_t") or snap["t"]
        retreat = next((p for p in reversed(self.summon_panels) if t - SUMMON_PANEL_S <= p[0] <= t + 0.5), None)
        typ = "retreat_summon" if retreat else "summon_gone"
        ev = self._ev(typ, snap, tile=list(tile), name=un.get("name"), owner=un.get("owner"),
                      unit_event=un.get("event"), card_summon=un["kind"] == "card_summon",
                      panel=retreat[1] if retreat else None, t_prev=un.get("last_seen_t"))
        self._retime(ev, t, un.get("miss_frame"))
        self.recent_gone[tile] = {"unit": un, "t": t, "event": ev["id"]}
        return ev

    def _unknown_gone(self, tile, un, snap, t_gone=None):
        if self.units.get(tile) is un:
            del self.units[tile]
        t = t_gone or un.get("miss_t") or snap["t"]
        ev = self._ev("unit_gone", snap, tile=list(tile), unit_event=un.get("event"), t_prev=un.get("last_seen_t"))
        self._retime(ev, t, un.get("miss_frame"))
        self.recent_gone[tile] = {"unit": un, "t": t, "event": ev["id"]}

    def _revive(self, tile, snap):
        g = self.recent_gone.pop(tile)
        un = g["unit"]
        self.events = [e for e in self.events if e["id"] != g["event"]]
        self._new = [e for e in self._new if e["id"] != g["event"]]
        for k in ("miss", "miss_reads", "miss_t", "miss_frame"):
            un.pop(k, None)
        un["miss"] = 0
        un["last_seen_t"], un["last_seen_frame"] = snap["t"], snap.get("frame")
        un["revived"] = un.get("revived", 0) + 1
        self.units[tile] = un

    def _temp_departures(self, snap):
        """temporary operators never come back to the bar: gone when the tile stays empty >= 5 s and 剩余可放置 rose."""
        if not self.temp or snap["src"] != "see":
            return
        left_now = (snap.get("hud") or {}).get("left")
        for tile, un in list(self.units.items()):
            if un["kind"] != "op" or un.get("name") not in self.temp or un.get("miss_t") is None:
                continue
            if snap["t"] - un["miss_t"] < TEMP_GONE_S or left_now is None:
                continue
            b = self.hud_before(un["miss_t"] - 0.01, "left")
            if b is not None and left_now > b[1]:
                self._op_leave(tile, un, snap, None, t_gone=un["miss_t"])

    # ------------------------------------------------------------------------------------------ skills
    def _skill(self, un, u, snap):
        if u.get("ready"):
            un["ready"], un["notready"] = True, 0
            un["ready_t"] = snap["t"]
            un.pop("nr_reads", None)
            un.pop("nr_t", None)
            return
        if un.get("ready"):
            if un.get("ready_t") == snap["t"]:
                return  # the selected panel showed READY on this same observation
            un.setdefault("nr_reads", set()).add(self._rid(snap))
            un["notready"] = len(un["nr_reads"])
            if "nr_t" not in un:
                un["nr_t"], un["nr_frame"] = snap["t"], snap.get("frame")
            if un["notready"] >= 2:
                nm = un.get("name") if un["kind"] in ("op", "card_summon") else None
                sk = self.skills.get(nm or "", {})
                ev = self._ev("skill", snap, tile=list(un["tile"]), name=nm, unit_event=un.get("event"),
                              manual=None, skill_name=sk.get("name"), skill_idx=sk.get("idx"),
                              trigger_mode=sk.get("trigger_mode") or gd.skill_trigger_mode(nm, sk.get("name"), sk.get("idx")),
                              evidence="技能就绪 → 未就绪, unit stayed",
                              t_last_ready=un.get("ready_t"), t_first_notready=un["nr_t"])
                t_det = un["nr_t"]                    # the read that showed it: token windows stay keyed to it
                self._retime(ev, skill_time(un.get("ready_t"), t_det), un["nr_frame"])
                un["ready"], un["notready"] = False, 0
                un["skill_seen"] = un.get("skill_seen", 0) + 1
                un.pop("nr_reads", None)
                un.pop("nr_t", None)
                if un["kind"] == "op" and summoner_tokens(un.get("name")):
                    self.windows.append({"owner": un["name"], "t": t_det, "kind": "skill", "quota": SKILL_QUOTA,
                                         "used": 0, "owner_tile": list(un["tile"]), "card": None})
                    self._late_skill_tokens(un, t_det)

    def _late_skill_tokens(self, owner_un, t_det):
        """tokens that showed up in the same reads as the skill (before the skill was confirmed) and were taken for
        nearest-summoner tokens: attribute them to this skill (t_det = the read that first showed it not ready)."""
        w = self.windows[-1]
        for un in self.units.values():
            if un["kind"] != "token" or w["used"] >= w["quota"]:
                continue
            e = self._event(un["event"])
            if e.get("owner_basis") in ("nearest", "squad", None) and \
                    t_det + SKILL_WINDOW[0] <= un["since_t"] <= t_det + SKILL_WINDOW[1] and \
                    _dist(un["tile"], owner_un["tile"]) <= TOKEN_RANGE:
                e["owner"], e["owner_basis"] = owner_un["name"], "skill"
                un["owner"] = owner_un["name"]
                w["used"] += 1

    # ------------------------------------------------------------------------------------------ resolve
    def _resolve(self, snap, final=False):
        """undecided tiles: bind them to their card once evidence shows an operator (skill-ready flag / skill use /
        a direction marker / ark naming the card) or once the summoner's token quota is filled elsewhere; turn them
        into tokens when no candidate card is left.  final (end of battle, text only): a tile that showed up in the
        first reads after its card left and is that card's only candidate takes it."""
        if final:
            und = [un for un in self.units.values() if un["kind"] == "unknown"]
            for un in und:
                cands = [p for p in (self._card(cid) for cid in un.get("cands", [])) if p and p["status"] == "pending"]
                quick = [p for p in cands if -EARLY_S <= un["since_t"] - p["t"] <= FIRST_READ_S]
                for p in quick:
                    rivals = [o for o in und if o is not un and o["kind"] == "unknown" and p["id"] in o.get("cands", [])
                              and -EARLY_S <= o["since_t"] - p["t"] <= FIRST_READ_S]
                    if not rivals:
                        self._bind(tuple(un["tile"]), un, p, snap, "first_read")
                        break
        for tile, un in list(self.units.items()):
            if un["kind"] != "unknown":
                continue
            cands = [self._card(cid) for cid in un.get("cands", [])]
            cands = [p for p in cands if p and p["status"] == "pending"]
            if not cands:
                un["kind"] = "token_pending"
                ev = self._event(un["event"])
                self.events = [e for e in self.events if e is not ev]
                self._new = [e for e in self._new if e is not ev]
                un.pop("event", None)
                self._make_token(tile, un, snap, why="its candidate cards were placed elsewhere")
                continue
            name = self._valid_name(tile, snap["t"])
            card = next((p for p in cands if name and p.get("name") == name), None)
            if card is None and (self._evidence_op(un) or not self._open_windows(tile, un["since_t"])):
                card = self._best_card(cands, tile, {})
            if card is not None:
                self._bind(tile, un, card, snap, "ark_field" if name else "evidence")

    # ------------------------------------------------------------------------------------------ end
    def _left_battle_screen(self, snap):
        sc = snap.get("scene")
        if sc == "battle_failed":
            return self._end(snap, "loss", "scene=battle_failed")
        if snap.get("result"):
            return self._end(snap, "win" if snap["result"].get("win") else "unknown",
                             "作战结算" + (" 成功通过" if snap["result"].get("win") else ""))
        if sc == "rogue_summary" or snap.get("summary"):
            return self._summary_end(snap)
        self.phase = "leaving"
        self.battle_end_t = self.battle_end_t or snap["t"]
        self.after_battle = 1 if sc not in (None, "unknown", "loading", "stage_loading") else 0

    def _leaving(self, snap):
        if snap["src"] == "cards":
            return
        if in_battle_scene(snap):                        # black frame / loading misread mid-battle: back in
            self.phase = "battle"
            self.battle_end_t = None
            self._battle(snap)
            return
        sc = snap.get("scene")
        if sc == "battle_failed" or snap.get("result") or sc == "rogue_summary" or snap.get("summary"):
            return self._left_battle_screen(snap)
        if snap.get("loading") or sc in ("loading", "stage_loading"):
            self.cutscene = True
        if sc not in (None, "unknown", "loading", "stage_loading"):
            self.after_battle += 1
        if self.after_battle >= 4 or (snap["t"] - (self.battle_end_t or snap["t"]) > 90):
            self._end(snap, "win" if self._kills_done() else "unknown",
                      "no result page seen; kills %s" % ("complete" if self._kills_done() else "incomplete"))

    cutscene = False

    def _summary_end(self, snap):
        """run summary right after a battle: 结局=…(本局失败) is a loss; any other ending (e.g. 永无安宁 ->
        loading -> cutscene -> summary) means the final battle was won."""
        txt = snap.get("summary") or ""
        m = re.search(r"结局=([^|]*)", txt)
        ending = ("结局=" + m.group(1).strip()) if m else ""      # keep only the ending, not the player line
        if "失败" in ending:
            return self._end(snap, "loss", "rogue_summary " + ending)
        if ending or self._kills_done():
            return self._end(snap, "win", "rogue_summary " + (ending or "kills complete"))
        return self._end(snap, "unknown", "rogue_summary")

    def _kills_done(self):
        h = self.hud_last
        return h.get("kills") is not None and h.get("target") and h["kills"] >= h["target"]

    def _end(self, snap, outcome, evidence):
        self.phase = "ended"
        self.battle_end_t = self.battle_end_t or snap["t"]
        self.outcome, self.outcome_evidence = outcome, evidence
        self.result_info = {"frame": snap.get("frame"), "scene": snap.get("scene"), "result": snap.get("result"),
                            "evidence": evidence}
        if snap.get("result") and snap["result"].get("stage") and gd.is_stage(snap["result"]["stage"]):
            if self.stage_source != "user" and snap["result"]["stage"] != self.stage:
                self.warnings.append("result page names %s, recorder had %s" % (snap["result"]["stage"], self.stage))
        self._ev("battle_end", snap, outcome=outcome, evidence=evidence)

    # ------------------------------------------------------------------------------------------ finalize
    def hud_before(self, t, key):
        best = None
        for ht, h in self.hud_series:
            if ht <= t + 1e-6 and key in h:
                best = (ht, h[key])
        return best

    def hud_after(self, t, key):
        for ht, h in self.hud_series:
            if ht >= t - 1e-6 and key in h:
                return (ht, h[key])
        return None

    _finalized = False

    def finalize(self):
        if self._finalized:
            return self
        self._finalized = True
        last = self.snaps[-1] if self.snaps else None
        self._new = []
        if self.phase != "ended" and self.battle_start_t is not None:
            self.phase = "ended"
            self.outcome = self.outcome or ("unknown" if not self._kills_done() else "unknown_kills_complete")
            self.outcome_evidence = self.outcome_evidence or "recording stopped before a result page"
            self._ev("battle_end", last, outcome=self.outcome, evidence=self.outcome_evidence)
        if last is not None:
            self._resolve(last, final=True)
        if ARK68_TOKEN_CARD_ON and last is not None:
            self._link_token_cards(last, final=True)
        self._unplaced()
        for un in self.units.values():
            self._keep_evidence(un)
        for e in self.events:
            if e["type"] in ("deploy", "summon", "skill", "leave", "unit_seen", "unit_gone", "summon_gone", "token",
                             "retreat_summon", "deploy_unseen", "deploy_unplaced", "token_card"):
                self._fill_hud(e)
        self._end_clear()
        for e in self.events:
            if e["type"] == "leave":
                self._classify_leave(e)
        self._squad_elimination()
        self._dp_clock()
        return self

    def _dp_clock(self):
        """费用计时器: every event gets dp_time / dp_time_source (and its trigger a dp_time).  Never fatal."""
        try:
            clk = dpclock.from_tracker(self)
            dpclock.stamp(self, clk)
            self.dp_clock = clk.summary()
            w = (self.dp_clock.get("rate_fit") or {}).get("warning")
            if w and w not in self.warnings:
                self.warnings.append(w)
        except Exception:  # noqa: BLE001 - the DP clock is advisory: a bug in it must not cost the recording
            self.dp_clock = {"ok": False, "reason": "dpclock error", "traceback": traceback.format_exc()[-1500:]}

    def _unplaced(self):
        """cards that left the bar but were never tied to a tile: report them with the tiles that appeared after
        the card left and fit its role (the user can place them with `recorder.py merge --place 名字=r,c`)."""
        for p in [p for p in self.cards if p["status"] == "pending"]:
            cands = []
            for un in self.units.values():
                if un["kind"] == "unknown" and p["id"] in un.get("cands", []) and un["tile"] not in cands:
                    cands.append(un["tile"])
            for e in self.events:
                if e["type"] in ("unit_seen", "token") and e["t"] is not None and e["t"] >= p["t"] - EARLY_S \
                        and e["t"] - p["t"] <= LATE_S and self._role_fits(p.get("role"), self.tile_kind(e["tile"]),
                                                                          p.get("name")) and e["tile"] not in cands:
                    cands.append(e["tile"])
            ev = self._ev("deploy_unplaced", None, name=p.get("name") or p.get("summon_name"),
                          name_source=p.get("name_source"), owner=p.get("summon_owner"),
                          role=p.get("role"), cost_paid=p.get("cost"), summon=p.get("summon"), card_left_t=p["t"],
                          t_prev=p.get("t_prev"), tile_candidates=cands,
                          brought_summon_card=p.get("brought_summon_card"),
                          evidence="card left the bar; no tile could be tied to it")
            self._retime(ev, p["t"], p.get("frame"))
            p["status"], p["event"] = "unplaced", ev["id"]

    def _end_clear(self):
        """units that vanish together in the last field reads (result/black screen still parsed as battle) are the
        battle ending, not departures: if no later reliable read showed any unit, mark them end_clear."""
        last_with_units = None
        for sn in self.snaps:
            if sn["t"] >= (self.battle_start_t or 0) and sn.get("field") and not sn.get("unreliable") \
                    and sn.get("src") in ("see", "cards"):
                last_with_units = sn["t"]
        if last_with_units is None:
            return
        group = [x for x in self.events if x["type"] in ("leave", "summon_gone", "unit_gone", "retreat_summon")
                 and x["t"] > last_with_units and not x.get("card_returned")]
        if len(group) >= 2:
            for e in group:
                e["type"], e["end_clear"] = "end_clear", True

    def _fill_hud(self, e):
        t, tp = e["t"], e.get("t_prev") or e["t"]
        if t is None:
            return
        trig = {}
        for k in ("kills", "cost", "life", "left"):
            b = self.hud_before(t, k)
            if b is not None:
                trig[k] = b[1]
        trig["elapsed_s"] = e.get("game_s")
        if self.countdown.first_interval is not None and t > self.countdown.first_interval:
            # Keep the original estimate for old recordings and comparisons against the independent DP clock.
            trig["rate_elapsed_s"] = trig["elapsed_s"]
            trig["elapsed_s"] = round(self.elapsed_at(t), 1)
            trig["elapsed_basis"] = "cooldown+rate"
        e["trigger"] = trig
        kb, ka = self.hud_before(tp, "kills"), self.hud_after(t, "kills")
        e["window"] = {"kills": [kb[1] if kb else None, ka[1] if ka else None],
                       "elapsed_s": [round(self.elapsed_at(tp), 1), trig["elapsed_s"]],
                       "wall": [tp, t]}

    def _classify_leave(self, e):
        dep = next((x for x in self.events if x["id"] == e.get("unit_event")), None)
        cost = (dep or {}).get("cost_paid")
        tb = e["t"]
        ta = e.get("gone_t") or e["t"]
        b, a = self.hud_before(tb, "cost"), self.hud_after(ta, "cost")
        if a is not None and b is not None and a[0] <= b[0]:
            a = next(((ht, h["cost"]) for ht, h in self.hud_series if ht > b[0] and "cost" in h), None)
        lb, la = self.hud_before(tb, "left"), self.hud_after(ta, "left")
        if lb is not None and la is not None and la[0] > lb[0]:
            e["left_change"] = [lb[1], la[1]]
        e["cause"], e["cause_source"] = "left_field", "unknown"
        if not cost or b is None or a is None:
            e["cost_check"] = "no cost reading around the departure" if cost else "deploy cost unknown"
            return
        if a[0] - b[0] > 15 or b[1] >= 99 or a[1] >= 99:
            e["cost_check"] = "cost readings %.0fs apart / capped: can't tell" % (a[0] - b[0])
            return
        paid = sum(x.get("cost_paid") or 0 for x in self.events
                   if x["type"] in ("deploy", "summon") and b[0] < x["t"] <= a[0] and x is not dep)
        regen = self.game_at(a[0]) - self.game_at(b[0])        # ~1 cost per game second
        refund = a[1] - b[1] + paid - regen
        unc = 0.35 * regen + 2
        half = cost / 2.0
        e["cost_check"] = {"cost_before": b[1], "cost_after": a[1], "paid_between": paid,
                           "regen_est": round(regen, 1), "refund_est": round(refund, 1), "half_cost": half}
        if refund - unc >= 0.5 * half and refund >= REFUND_MIN:
            e["cause"], e["cause_source"] = "retreat", "cost_refund"
        elif refund + unc < 0.5 * half and e.get("card_returned"):
            e["cause"], e["cause_source"] = "death", "no_cost_refund"

    def _interval(self, e):
        end = next((x.get("gone_t") or x["t"] for x in self.events if x.get("unit_event") == e["id"]
                    and x["type"] in ("leave", "end_clear")), None)
        return e["t"], (end if end is not None else 1e18)

    def _squad_elimination(self):
        """unnamed deploys ('?' cards): the only squad member of that class who fits the tile and who was not
        standing anywhere else while this unit stood (one operator cannot hold two tiles): a first deploy, or a
        redeploy after he/she left (永无安宁 run 7: `?近卫` cards after 拉普兰德 died)."""
        for e in sorted(self.events, key=lambda x: (x["t"] or 0, x["id"])):
            if e["type"] != "deploy" or e.get("name") or e["t"] is None:
                continue
            kind = self.tile_kind(e["tile"])
            a0, a1 = self._interval(e)
            cands = []
            for n in self.squad:
                info = gd.op_info(n, e.get("role"))
                if not info or (e.get("role") and info["class"] != e["role"]):
                    continue
                if kind and not gd.fits(info["position"], kind):
                    continue
                others = [self._interval(x) for x in self.events if x["type"] == "deploy" and x.get("name") == n
                          and x is not e and x["t"] is not None]
                if any(b0 < a1 and a0 < b1 for b0, b1 in others):
                    continue
                if any(x["type"] in ("deploy_unseen", "deploy_unplaced") and x.get("name") == n
                       and abs((x["t"] or 0) - a0) < 0.01 for x in self.events):
                    continue
                cands.append((n, bool(others)))
            if len(cands) != 1:
                if cands:
                    e["name_candidates"] = [n for n, _ in cands]
                continue
            nm, again = cands[0]
            e["name"], e["name_source"] = nm, "squad_availability" if again else "squad_elimination"
            e["redeploy"] = any(x["type"] == "deploy" and x.get("name") == nm and x["t"] is not None
                                and x["t"] < e["t"] for x in self.events if x is not e)
            for x in self.events:
                if x.get("unit_event") == e["id"]:
                    x["name"] = nm

    # ------------------------------------------------------------------------------------------ outputs
    def unit_intervals(self):
        """[(event, tile, t_from, t_to)] for every placed operator / card summon (facing frames are looked up here)."""
        out = []
        ends = {}
        for e in self.events:
            if e["type"] in ("leave", "summon_gone", "retreat_summon", "end_clear") and e.get("unit_event"):
                ends[e["unit_event"]] = e.get("gone_t") or e["t"]
        for e in self.events:
            if e["type"] in ("deploy", "summon") and e.get("tile"):
                t0 = max(e["t"], e.get("tile_seen_t") or e["t"])
                out.append((e, tuple(e["tile"]), e["t"], ends.get(e["id"], 1e18), t0))
        return out

    def state(self):
        return {"stage": self.stage, "stage_source": self.stage_source, "stage_kind": self.stage_kind,
                "stage_code": self.stage_code, "squad": self.squad, "squad_source": self.squad_source,
                "skills": self.skills, "phase": self.phase, "outcome": self.outcome,
                "outcome_evidence": self.outcome_evidence, "speed": self.speed, "speed_source": self.speed_source,
                "speed_default": self.speed_default, "game_s": round(self.game_s, 1),
                "elapsed_s": round(self.play_clock[-1][1], 1) if self.play_clock else round(self.game_s, 1),
                "cooldown_intervals": self.countdown.intervals, "cooldown_seconds": round(self.countdown.observed_s, 1),
                "wall_active_s": round(self.wall_s, 1), "battle_start_t": self.battle_start_t,
                "battle_end_t": self.battle_end_t, "hud_last": self.hud_last,
                "life_start": next((h["life"] for _, h in self.hud_series if "life" in h), None),
                "deploy_limit_start": self.deploy_limit_start, "warnings": self.warnings,
                "leak_badge": self.leak_badge,
                "life_last_t": next((t for t, h in reversed(self.hud_series) if "life" in h), None),
                "result_info": self.result_info, "dp_clock": self.dp_clock,
                "cards": [{k: v for k, v in c.items()} for c in self.cards],
                "unreliable_reads": sum(1 for r in self.read_log if not r[2]),
                "reads": len(self.read_log)}

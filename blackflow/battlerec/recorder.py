"""BlackFlow human-battle recorder v2 (stdlib only; run with python -I).  STRICTLY READ-ONLY against the game:
it only sends `see`, `cards`, `battlemap <stage>`, `stage` (query) and `shot` (as `cards; shot` / `see; shot`:
the exact frame the read analysed; --no-facing turns frames off); arklink.screen (a whole-statement allowlist)
refuses anything else before a request is sent.  One `record` at a time (.recorder.lock); failed reads back off
1-15 s and give up after --give-up s; the recorder never starts, restarts or stops arkd.  battle_plans/ and
autopilot/ are written only for a CONFIRMED win (planner.confirmed_win).  The only process it starts is the ark venv
python running vision_worker.py (visionlink.py), which reads the copied frames at low priority.

  python -I recorder.py record --stage <name|auto> [--squad-from-formation] [--out DIR] [--no-merge]
        start at the formation page (one `see` there memorizes portraits + squad) or already in battle.
        polls `cards` every ~0.7 s and `see` every ~4 s (backs off when ark is slow), stops on the result page.
        Frames (v2): `; shot` rides on the normal polls at battle start, while a card is lifted, at every bar change
        (+ a burst at +0.7..2.8 s), +6/12/24 s after each deploy, on tile / skill / panel changes, every 10 s and at
        the end (<= ~90 frames); each jpg is copied at once to <rec>/frames/ (ark prunes its shots at 40) and read by
        the vision worker (weak boxes, the facing marker under each unit, MAA's direction model).
        Always saves recordings/<date>_<stage>/ (snapshots.jsonl, events.jsonl, frames.jsonl, vision.jsonl,
        summary.txt, plan.json; since 2026-11-13 touches.jsonl = this battle's slice of ark's touch log, and
        facing_ask/ = copies of ark's pictures of units whose facing is unsure).  At the end: a text-only plan.json at once, then <= 30 s for the vision backlog,
        then the tracker re-runs with the vision evidence and the final plan / merge is written.
        On 成功通过: battle_plans/<stage>.json/.md (+ dated copy, copilot json, index for the pilot) and the
        deployment goes into autopilot/<stage>.json (backup, validate, mirror to maa-cli config; restore on failure).
        Only directions seen (marker / no marker + model / model) or confirmed by the user are written; an unknown
        one keeps the old autopilot entry on that tile and is asked in the plan's questions.
  python -I recorder.py summarize <recording_dir> [--vision] [--write-plan] [--merge] [--stage X] [--save-touches]
        re-run the tracker on the saved snapshots (re-parsed from ark's raw text); --vision first analyses the
        saved frames that vision.jsonl lacks (vision worker, ark venv) and uses them.  --stage re-files a recording
        started under the wrong stage.  Facings from the user's deploy swipes (dragface.py; the FIRST source, user
        2026-11-13) come from ark's 朝向(用户拖动) lines + <rec>/touches.jsonl (saved at record end), else the
        battle's slice of ~/.arkfast/touch_log (--save-touches keeps a copy in the recording).
  python -I recorder.py review <recording_dir>
        per-unit contact sheets (tile crops over time + the facing verdict) and labels.tsv rows (ark venv).
  python -I recorder.py replay-test <frames_dir | fixtures/seq_*.txt> [--from N --to M] [--port 17321] [--stage X]
        offline: feeds recorded frames through the same pipeline via the OFFLINE daemon (or a saved seq_*.txt
        without any daemon).  Never writes battle_plans/ or autopilot/: plan files go into the replay folder and
        the autopilot merge runs as a dry run (validated on a temp copy).
  python -I recorder.py merge <plan.json> [--place "机械师=3,7"] [--set "7=三角初华"] [--dirs "1=右,3=下"] [--dry]
        [--force-diverged] [--confirm-win]
        re-merge a saved plan, e.g. after confirming directions (sets direction_source=user) or placing a deploy
        whose tile was not recognised (plan.unplaced).  Deploys the user has not confirmed first take the direction
        of the user's own deploy swipe (direction_source=drag; read from the recording; --no-drag turns it off).
"""
import argparse
import datetime as _dt
import json
import os
import re
import shutil
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import dragface  # noqa: E402
import skillpress  # noqa: E402
import facing  # noqa: E402
import gamedata as gd  # noqa: E402
import merge as mg  # noqa: E402
import planner  # noqa: E402
import retention  # noqa: E402
from battle_video import BattleVideo
import snapshot as S  # noqa: E402
import visionlink  # noqa: E402
from arklink import ArkReader  # noqa: E402
from locks import FileLock, LockBusy  # noqa: E402
from tracker import BattleTracker  # noqa: E402
import tracker as trk  # noqa: E402  (ark #68 module switch)

REC_ROOT = os.path.join(HERE, "recordings")
VENV_PY = visionlink.VENV_PY
VISION_WAIT_S = 30.0                    # finalize waits this long for the vision backlog (pilot kills us at 60 s)
# where a WIN is written (tests point these at temp dirs)
DEST = {"plans": planner.PLANS_DIR, "autopilot": planner.AUTOPILOT_DIR, "config": mg.CONFIG_DIR,
        "touch_log": None}                  # None = dragface.TOUCH_DIR (~/.arkfast/touch_log; read only)


def out(*a):
    print(*a, flush=True)


def _utf8():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")


def _hms(t):
    return _dt.datetime.fromtimestamp(t).strftime("%H%M%S.%f")[:10]


# ================================================================================================ recording files
class RecordingDir:
    def __init__(self, root, stage_hint):
        self.root = root
        os.makedirs(root, exist_ok=True)
        self.stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.path = os.path.join(root, "%s_%s" % (self.stamp, stage_hint or "pending"))
        os.makedirs(self.path, exist_ok=True)
        self.fs = open(os.path.join(self.path, "snapshots.jsonl"), "a", encoding="utf-8", newline="\n")
        self.fe = open(os.path.join(self.path, "events.jsonl"), "a", encoding="utf-8", newline="\n")
        self.ff = self.fv = None
        self.frames = []                     # frames.jsonl records
        self.vision = {}                     # frame file -> vision result
        self._vlock = threading.Lock()
        self.frame_bytes = 0

    def snap(self, snap, raw):
        rec = {k: v for k, v in snap.items() if k != "vision"}
        rec["raw"] = raw
        self.fs.write(json.dumps(rec, ensure_ascii=False, default=list) + "\n")
        self.fs.flush()

    def events(self, evs):
        for e in evs:
            self.fe.write(json.dumps(e, ensure_ascii=False, default=list) + "\n")
        self.fe.flush()

    def write(self, name, text):
        with open(os.path.join(self.path, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def add_frame(self, src, snap, reason, game_s=None):
        """copy ark's shot jpg into frames/ at once (ark prunes its shots folder at 40) -> frames.jsonl record"""
        if not src or not re.search(r"[\\/]shots[\\/][^\\/]+\.jpg$", src) or not os.path.isfile(src):
            return None
        fd = os.path.join(self.path, "frames")
        os.makedirs(fd, exist_ok=True)
        n = len(self.frames) + 1
        name = "%04d_%s_%s.jpg" % (n, _hms(snap["t"]), reason)
        try:
            shutil.copyfile(src, os.path.join(fd, name))
        except OSError:
            return None
        rec = {"n": n, "file": "frames/" + name, "t": snap["t"], "game_s": game_s, "reason": reason,
               "src": snap["src"], "read": snap.get("frame"), "shot": src}
        self.frame_bytes += os.path.getsize(os.path.join(fd, name))
        self.frames.append(rec)
        if self.ff is None:
            self.ff = open(os.path.join(self.path, "frames.jsonl"), "a", encoding="utf-8", newline="\n")
        self.ff.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.ff.flush()
        snap["frame_file"], snap["frame_n"] = rec["file"], n
        return rec

    def add_vision(self, rec, msg):
        """called from the vision reader thread"""
        with self._vlock:
            if self.fv is None:
                self.fv = open(os.path.join(self.path, "vision.jsonl"), "a", encoding="utf-8", newline="\n")
            res = msg.get("res") if msg.get("ok") else {"error": msg.get("error")}
            self.vision[rec["file"]] = res
            self.fv.write(json.dumps({"n": rec["n"], "file": rec["file"], "t": rec["t"], "res": res},
                                     ensure_ascii=False) + "\n")
            self.fv.flush()

    def close(self, stage=None):
        for f in (self.fs, self.fe, self.ff, self.fv):
            if f is not None:
                f.close()
        if stage and self.path.endswith("_pending"):
            new = os.path.join(self.root, "%s_%s" % (self.stamp, stage))
            try:
                os.replace(self.path, new)
                self.path = new
            except OSError:
                pass
        return self.path


# ================================================================================================ frame capture
class Capture:
    """when to add `; shot` to the next poll.  Every trigger is a (due time, reason) item; a poll takes one frame
    for every item due by then.

    Budget (v2.2b, LIVE_RUN_GAPS #41: 永无安宁 ~10 min used all 90 frames on bar bursts by 17:22:54, the later
    deploys' facings could not be shown): the soft budget max_frames / max_mb is shared by priority (bar changes up
    to 100 %, facing / skill / panel / drag up to 85 %, tile / periodic up to 60 %, bursts only up to 50 %: they are
    the first to stop).  KEY frames sit on top of it: one clean frame per deploy (its card left the bar
    KEY_DEPLOY_S ago) and one per skill event, plus the start and result frames.  Any frame taken at or after a key's
    due time in a clean read (no lifted card / panel / side view, field read) satisfies every key due by then (one
    frame shows the whole field); an unclean read retries KEY_RETRY_S later, at most KEY_TRIES times.  Key frames
    only stop at the hard cap HARD_MULT x the soft budget."""
    PRIO = {"start": 9, "end": 9, "bar": 8, "burst": 7, "facing": 6, "skill": 5, "panel": 5, "drag": 5, "tile": 4,
            "periodic": 2}
    TIER = {"bar": 1.0, "burst": 0.5, "facing": 0.85, "skill": 0.85, "panel": 0.85, "drag": 0.85, "tile": 0.6,
            "periodic": 0.6, "start": 1.0, "end": 1.0}
    ESSENTIAL = ("start", "end")             # like key frames: never blocked by the soft budget
    BURST = (0.7, 1.4, 2.1, 2.8)
    FACING = (6.0, 12.0, 24.0)
    PERIODIC_S = 10.0
    KEY_DEPLOY_S = 3.0                        # >= facing.MIN_GAP_S after the card left (deploy flash gone)
    KEY_RETRY_S = 1.5
    KEY_TRIES = 6
    HARD_MULT = 3.0

    def __init__(self, max_frames=90, max_mb=25.0):
        self.max_frames, self.max_bytes = max_frames, max_mb * 1e6
        self.q = []
        self.keys = []                        # [{"due", "why", "tries"}] owed key frames (deploy / skill)
        self.n = 0
        self.bytes = 0
        self.n_key = 0                        # frames taken for a deploy / skill key (not charged to the soft budget)
        self.bytes_key = 0
        self.key_done = 0
        self.key_dropped = 0
        self.last_t = 0.0
        self.last_drag = 0.0
        self.drag_n = 0
        self.started = False
        self.cards_seen = 0
        self.prev_bar = None
        self.prev_field = None
        self._last_reason = None

    def add(self, due, reason):
        self.q.append((due, self.PRIO[reason], reason))

    def add_key(self, due, why):
        self.keys.append({"due": due, "why": why, "tries": 0})

    def _hard_ok(self):
        return self.n < self.max_frames * self.HARD_MULT and self.bytes < self.max_bytes * self.HARD_MULT

    def _allowed(self, prio, reason=None):
        if reason in self.ESSENTIAL:
            return self._hard_ok()
        tier = self.TIER.get(reason) if reason else None
        if tier is None:
            tier = 1.0 if prio >= 7 else (0.85 if prio >= 5 else 0.6)
        return (self.n - self.n_key) < self.max_frames * tier and (self.bytes - self.bytes_key) < self.max_bytes \
            and self._hard_ok()

    def due(self, now):
        ready = [x for x in self.q if x[0] <= now]
        spent = [k for k in self.keys if k["tries"] >= self.KEY_TRIES]   # never got a clean read: give up on it
        if spent:
            self.key_dropped += len(spent)
            self.keys = [k for k in self.keys if k["tries"] < self.KEY_TRIES]
        rk = [k for k in self.keys if k["due"] <= now]
        if rk and self._hard_ok():
            self.q = [x for x in self.q if x[0] > now]      # the soft items due now are served by the same frame
            for k in rk:
                k["tries"] += 1
            why = "skill_key" if any(k["why"] == "skill" for k in rk) else "deploy_key"
            self._last_reason = why
            return why
        if not ready:
            if self.started and now - self.last_t >= self.PERIODIC_S and self._allowed(self.PRIO["periodic"],
                                                                                       "periodic"):
                self._last_reason = "periodic"
                return "periodic"
            return None
        self.q = [x for x in self.q if x[0] > now]
        best = max(ready, key=lambda x: x[1])
        if self._allowed(best[1], best[2]):
            self._last_reason = best[2]
            return best[2]
        return None

    def taken(self, now, nbytes, clean=True, reason=None):
        """a frame was saved.  clean: the read it rode on was diffable (no lifted card / panel / side view); a clean
        frame at or after a key's due time satisfies it, an unclean one pushes the due keys KEY_RETRY_S later."""
        reason = reason or self._last_reason
        self._last_reason = None
        self.n += 1
        self.bytes += nbytes
        self.last_t = now
        if reason in ("deploy_key", "skill_key"):         # start / end are charged to the soft budget
            self.n_key += 1
            self.bytes_key += nbytes
        due = [k for k in self.keys if k["due"] <= now + 1e-6]
        if not due:
            return
        if clean:
            self.key_done += len(due)
            self.keys = [k for k in self.keys if k["due"] > now + 1e-6]
        else:
            for k in due:
                k["due"] = now + self.KEY_RETRY_S

    def stats(self):
        return {"frames": self.n, "key_frames": self.n_key, "keys_satisfied": self.key_done,
                "keys_dropped": self.key_dropped, "keys_open": len(self.keys)}

    @staticmethod
    def _bar_sig(bar):
        return tuple((c.get("name"), c.get("role"), c.get("cost"), c.get("state") == "冷却") for c in bar)

    def observe(self, snap, evs, tr, now):
        if tr.phase == "battle" and not self.started:
            self.started = True
            self.add(now, "start")
        if any(e["type"] == "battle_end" for e in evs):
            self.add(now, "end")
        bar = snap.get("bar")
        if bar is not None and not snap.get("panel"):
            sig = self._bar_sig(bar)
            if self.prev_bar is not None and sig != self.prev_bar:
                self.add(now, "bar")
                for d in self.BURST:
                    self.add(now + d, "burst")
            self.prev_bar = sig
        for c in tr.cards[self.cards_seen:]:
            for d in self.FACING:
                self.add(c["t"] + d, "facing")
            if c.get("status") != "withdrawn":
                self.add_key(c["t"] + self.KEY_DEPLOY_S, "deploy")   # #41: one clean frame per deploy, always
        self.cards_seen = len(tr.cards)
        if snap.get("dragging"):
            if self.drag_n < 2 and now - self.last_drag >= 1.4:      # <= 2 frames per drag
                self.last_drag = now
                self.drag_n += 1
                self.add(now, "drag")
        else:
            self.drag_n = 0
        if snap.get("field") is not None and not snap.get("unreliable"):
            fs = frozenset((u["r"], u["c"]) for u in snap["field"])
            if self.prev_field is not None and fs != self.prev_field:
                self.add(now, "tile")
                self.add(now + 2.0, "tile")
            self.prev_field = fs
        if any(e["type"] == "skill" for e in evs):
            self.add(now, "skill")
            self.add_key(now, "skill")                                # #41: one frame per skill event, always
        if snap.get("selected"):
            self.add(now, "panel")


# ================================================================================================ summary text
ACT_CN = {"retreat_summon": "撤回召唤物", "summon_gone": "召唤物消失"}
DRAG_VIA_CN = {"ark": "ark", "touch": "触摸记录", "ark+touch": "ark+触摸记录", "ark68": "ark 召唤物卡部署"}


def summary_text(tr, plan=None, merge_rep=None, files=None):
    st = tr.state()
    L = []
    res = (plan or {}).get("result") or {}
    L.append("== 战斗录像: %s (%s, 来源 %s) 结果=%s [%s]" % (st["stage"] or "?", st.get("stage_kind") or "?",
                                                    st["stage_source"], st["outcome"], st.get("outcome_evidence")))
    h = st["hud_last"]
    L.append("   击杀 %s/%s  生命 %s→%s  用时 ~%s (游戏秒, %s)  编队 %s" % (
        h.get("kills"), h.get("target"), st.get("life_start"), h.get("life"), planner._mmss(st.get("elapsed_s", st["game_s"])),
        ("%dx" % st["speed"]) if st.get("speed") else "%dx 假定" % st["speed_default"], ", ".join(st["squad"]) or "?"))
    dc = st.get("dp_clock") or {}
    if st.get("cooldown_intervals"):
        L.append("   卡牌再部署倒计时覆盖 %g 游戏秒（%d 段），其余时间按倍速和暂停估算。" %
                 (st["cooldown_seconds"], st["cooldown_intervals"]))
    if dc.get("ok"):
        end = next((e for e in reversed(tr.events) if e["type"] == "battle_end"), None)
        fit = dc.get("rate_fit") or {}
        L.append("   费用钟: 开局费用 %s, 回费 %s/s (%s), 读数 %s 次费用 + %s 次部署栏, 丢弃 %s, 补正 %s%s" % (
            dc.get("dp0"), dc.get("rate"), fit.get("basis", "?"), (dc.get("observations") or {}).get("hud"),
            (dc.get("observations") or {}).get("bar"),
            sum((dc.get("rejected") or {}).get(k, 0) for k in ("hud_ocr", "hud_bar_conflict")),
            ", ".join("%+d(%s)" % (g.get("delta"), g.get("why")) for g in dc.get("gains") or []) or "无",
            ("; 结束时 %s" % planner.dp_txt({"dp_time": end.get("dp_time"),
                                              "dp_time_source": end.get("dp_time_source")})) if end else ""))
    elif dc:
        L.append("   费用钟: 不可用 (%s)" % dc.get("reason"))
    vis = (plan or {}).get("vision") or {}
    if vis:
        cs = vis.get("capture") or {}
        L.append("   截图 %s 张, 识图 %s 张%s%s" % (vis.get("frames"), vis.get("analysed"),
                                             (" (每次部署/技能必存的 %s 张)" % cs["key_frames"]) if cs.get("key_frames")
                                             else "", ("; " + vis["note"]) if vis.get("note") else ""))
        if vis.get("units_without_frame"):
            L.append("   没有截图可看朝向: %s" % ", ".join(vis["units_without_frame"]))
    acts = (plan or {}).get("actions")
    if acts is None:
        acts = []
    for a in acts:
        trg = a.get("trigger") or {}
        kills = trg.get("kills", "?")
        bounds = (a.get("window") or {}).get("kills")
        if a["type"] == "deploy" and bounds and len(bounds) == 2 and bounds[0] != bounds[1]:
            kills = "%s至%s（采样区间）" % tuple(bounds)
        when = "%s 击杀%s 费用%s 费用钟%s" % (planner._mmss(trg.get("elapsed_s")), kills,
                                           trg.get("cost", "?"), planner.dp_txt(trg))
        times = (a.get("drag") or {}).get("wall_seconds")
        if times:
            when += " 开战后拖动%.2f至%.2f秒" % tuple(times)
        nm = a.get("operator") or "?%s%s" % (a.get("role") or "", "(候选 %s)" % "/".join(a["name_candidates"])
                                              if a.get("name_candidates") else "")
        if a["type"] == "deploy":
            L.append("   #%-2d %s  %s%s %s → %d,%d %s 朝%s(%s)%s" % (
                a["seq"], when, "召唤物 " if a.get("summon") else "", nm, "(名字来源 %s)" % a.get("name_source"),
                a["tile"][0], a["tile"][1], "[%d,%d]" % tuple(a["maa"]) if a.get("maa") else "",
                (gd.DIR_CN.get(a.get("direction"), "?") + ("?" if a.get("direction") else ""))
                if a.get("direction_source") not in facing.TRUSTED else gd.DIR_CN.get(a.get("direction"), "?"),
                planner.SRC_CN.get(a.get("direction_source"), "?"),
                " 再部署" if a.get("redeploy") else ""))
        elif a["type"] == "clear_tile":
            L.append("   #%-2d %s  先清格: %s 还在 %d,%d 就先撤退, 再部署 #%s %s" % (
                a["seq"], when, nm, a["tile"][0], a["tile"][1], a.get("for_seq", "?"), a.get("for_operator") or "?"))
        elif a["type"] == "skill":
            L.append("   #%-2d %s  技能 %s @%d,%d%s" % (a["seq"], when, nm, a["tile"][0], a["tile"][1],
                                                     (" S%s" % a["skill"] if a.get("skill") else "") +
                                                     (" %s" % a["skill_name"] if a.get("skill_name") else "") +
                                                     ("（%s）" % planner.cast_label(a))))
        elif a.get("summon"):
            L.append("   #%-2d %s  %s %s @%d,%d (%s的)" % (a["seq"], when, ACT_CN.get(a.get("cause"), "召唤物离场"), nm,
                                                      a["tile"][0], a["tile"][1], a.get("owner") or "?"))
        else:
            L.append("   #%-2d %s  %s %s @%d,%d (%s)" % (a["seq"], when, planner.CAUSE_CN.get(a.get("cause"), "离场"), nm,
                                                     a["tile"][0], a["tile"][1], a.get("cause_source")))
    if not acts:
        for e in tr.events:
            if e["type"] not in ("battle_start", "battle_end"):
                L.append("   %s %s %s %s" % (e["type"], e.get("tile", ""), e.get("name") or "", e.get("cause") or ""))
    if res:
        L.append("   漏怪: %s (生命 %s→%s)" % (res.get("leaks") if res.get("leaks") is not None else "?",
                                              res.get("life_start"), res.get("life_end")))
    # 2026-11-13 (new lines, appended): the user's deploy swipes (first facing source) and ark's pictures to ask with
    drags = [a for a in acts if a["type"] == "deploy" and (a.get("drag") or {}).get("dir")]
    if drags:
        L.append("   拖动朝向: " + " | ".join("#%d %s %s%s(%s%s)" % (
            a["seq"], a.get("operator") or "?", a["drag"]["dir"], "" if a["drag"].get("sure") else "?",
            ("dx=%+d dy=%+d, " % (a["drag"]["dx"], a["drag"]["dy"])) if a["drag"].get("dx") is not None else "",
            DRAG_VIA_CN.get(a["drag"].get("via"), "?")) for a in drags))
    for a in acts:
        if a["type"] == "deploy" and a.get("facing_ask") and a.get("direction_source") not in facing.TRUSTED:
            L.append("   朝向待确认的图: #%d %s @%d,%d → %s" % (a["seq"], a.get("operator") or "?", a["tile"][0],
                                                          a["tile"][1], a.get("facing_ask_copy") or a["facing_ask"]))
    if not plan:
        for w in st.get("warnings") or []:
            L.append("   注意: %s" % w)
    for q in (plan or {}).get("questions") or []:
        L.append("   问题: %s" % q)
    for n in (plan or {}).get("notes") or []:
        L.append("   备注: %s" % n)
    if merge_rep:
        L.append("   脚本: %s" % merge_rep.get("summary"))
        for w in merge_rep.get("warnings") or []:
            L.append("     警告: %s" % w)
    for k, v in (files or {}).items():
        L.append("   文件 %s: %s" % (k, v))
    return "\n".join(L)


# ================================================================================================ finishing
PILOT_STATE = os.path.join(os.path.dirname(HERE), "pilot", "state", "run_state.json")


def pilot_context(max_age_h=12):
    """read-only: difficulty / squad name / temporary operators from the pilot's current run, when it is fresh."""
    try:
        with open(PILOT_STATE, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("ended"):
            return {}
        up = _dt.datetime.fromisoformat(str(d.get("updated_at"))).timestamp()
        if time.time() - up > max_age_h * 3600:
            return {}
        temp = [m["name"] for m in d.get("squad") or [] if m.get("temp") or m.get("hired")]
        return {"difficulty": d.get("difficulty"), "squad_name": d.get("squad_name"), "temp": temp,
                "pilot_run_id": d.get("run_id")}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def vision_records(snaps, vision):
    """[(t, result)] for the snapshots whose frame was analysed (t = the read's time).  Frames whose read ark
    flagged as a unit panel / side view / lifted card / off-stage boxes are left out: the camera is not the normal
    one and the marker geometry is off (永无安宁 run 7 22:35:58: 凛御银灰's panel open, the operators_det boxes still
    looked like a normal view, 6,7 read 'no arrowhead' at the wrong spot)."""
    out = []
    for s in snaps:
        f = s.get("frame_file")
        if f and f in vision and isinstance(vision[f], dict) and "error" not in vision[f]:
            if s.get("frame_exact", True) and (s.get("panel") or s.get("side_view") or s.get("dragging")
                                               or s.get("field_mismatch")):
                continue                    # frame_exact False: a shot taken apart from this read (v1 recordings)
            out.append((s["t"], vision[f]))
    return out


def rerun(tr, vision):
    """the same snapshots through a fresh tracker, each frame's vision result attached (weak boxes keep flickering
    units alive, arrowheads count as operator evidence).  -> new tracker (finalized)"""
    tr2 = BattleTracker(stage=tr.stage if tr.stage_source == "user" else None, speed_default=tr.speed_default,
                        temp=tr.temp)
    if tr.squad_source == "user":
        tr2.squad, tr2.squad_source = list(tr.squad), "user"
    tr2.battlemap = tr.battlemap
    for s in tr.snaps:
        s2 = {k: v for k, v in s.items() if k not in ("unreliable", "suspect_empty", "vision")}
        f = s.get("frame_file")
        if f and isinstance(vision.get(f), dict) and "error" not in vision[f]:
            s2["vision"] = vision[f]
        tr2.feed(s2)
    return tr2.finalize()


def apply_facing(tr, records):
    """per deployed unit: facing.decide() over its tile's clean frames >= 1 s after its card left."""
    n = 0
    for ev, tile, t_card, t_end, t0 in tr.unit_intervals():
        obs = facing.unit_observations(records, tile, t_card, t_end)
        if not obs and not records:
            continue
        dec = facing.decide(obs, name=ev.get("name"))
        dec["frames"] = len(obs)
        ev["facing_decision"] = dec
        n += 1
    return n


def units_without_frame(tr, frames):
    """#41 check: deployed units (and card summons) with no saved frame >= facing.MIN_GAP_S after their card left
    and before they left -> ["name@r,c m:ss"]; with key frames this should stay empty."""
    ts = sorted(f["t"] for f in frames if f.get("t") is not None)
    out = []
    for ev, tile, t_card, t_end, _t0 in tr.unit_intervals():
        lo = (t_card or ev["t"]) + facing.MIN_GAP_S
        if not any(lo <= t < (t_end if t_end is not None else float("inf")) for t in ts):
            out.append("%s@%d,%d %s" % (ev.get("name") or ev["type"], tile[0], tile[1],
                                        planner._mmss(tr.game_at(ev["t"])) if tr.battle_start_t else "?"))
    return out


def apply_drag(tr, gestures=None):
    """user rule 2026-11-13: the deploy swipe is the FIRST facing source (dragface.py).  ark's 朝向(用户拖动) lines in
    the recorded reads + the touch-log swipes -> ev["drag_facing"], ev["facing_ask"] per placed unit; unmatched
    swipes -> tr.drag_notes.  -> number of units with a swipe direction."""
    iv = tr.unit_intervals()
    units = [{"key": ev["id"], "tile": tile, "t_card": ev.get("card_left_t") or t_card, "t_end": t_end,
              "name": ev.get("name"), "role": ev.get("role"), "summon": ev["type"] == "summon"}
             for ev, tile, t_card, t_end, _t0 in iv]
    tcs = None
    if trk.ARK68_TOKEN_CARD_ON:
        # ark #68: the summon / device card drops (`召唤物卡部署`) explain their own swipes (no 拖动朝向没对上部署 note)
        tcs = [{"key": e["id"], "x": e["drop"][0], "y": e["drop"][1], "t": e["t"], "tile": e.get("tile"),
                "dir": e.get("dir")} for e in tr.events if e["type"] == "token_card" and e.get("drop") and e["t"]]
    res, notes = dragface.assign(units, tr.snaps, gestures, token_cards=tcs, stage=tr.stage)
    by = {ev["id"]: ev for ev, *_ in iv}
    for k, r in res.items():
        by[k]["drag_facing"] = r
        if r.get("ask"):
            by[k]["facing_ask"] = r["ask"]
    tr.drag_notes = notes
    for tc in tcs or ():
        tev = next(e for e in tr.events if e["id"] == tc["key"])
        if tc.get("swipe"):
            tev["swipe"] = tc["swipe"]
        se = by.get(tev.get("same_as"))
        if se is not None and tev.get("dir"):
            # a summon card deploy the bar diff found: the facing in ark's line wins (the swipe after its drop point)
            sw = tc.get("swipe") or {}
            se["drag_facing"] = {"dir": tev["dir"], "dir_en": dragface.DIR_EN[tev["dir"]], "dx": sw.get("dx"),
                                 "dy": sw.get("dy"), "sure": True, "via": "ark68", "conflict": None, "ask": None,
                                 "hint": None, "detail": "召唤物卡部署(ark #68) 朝%s%s" % (
                                     tev["dir"], (" (dx=%+d dy=%+d)" % (sw["dx"], sw["dy"])) if sw else "")}
    return sum(1 for r in res.values() if r.get("dir"))


def touch_slice(tr, log_dir=None):
    """this battle's gestures from ark's touch log (~/.arkfast/touch_log) -> list ([] when there is none)."""
    w = dragface.battle_window(tr.snaps, tr.battle_start_t, tr.battle_end_t)
    if not w:
        return []
    try:
        return dragface.load_touch_log(w[0], w[1], log_dir)
    except (OSError, ValueError):
        return []


def apply_recorded_touches(tr, gestures):
    count = apply_drag(tr, gestures)
    try:
        skillpress.apply(tr, gestures)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        tr.warnings.append("技能触摸记录未能核对: %s" % exc)
    return count


def copy_asks(plan, rd_path):
    """ark keeps <= 300 pictures in ~/.arkfast/facing_ask: copy the ones this plan asks about into <rec>/facing_ask/."""
    for a in plan.get("actions") or []:
        p = a.get("facing_ask")
        if not p or not os.path.isfile(p):
            continue
        d = os.path.join(rd_path, "facing_ask")
        try:
            os.makedirs(d, exist_ok=True)
            shutil.copyfile(p, os.path.join(d, os.path.basename(p)))
            a["facing_ask_copy"] = os.path.join(d, os.path.basename(p)).replace("\\", "/")
        except OSError:
            pass


def finish(tr, rd, args, battlemap=None, write_real=True, interval=None, vw=None, tracker_error=None,
           touches=None, live=False):
    """touches: the battle's touch-log slice (live record: saved as touches.jsonl); live: copy ark's facing_ask
    pictures into the recording."""
    if tracker_error:
        rd.write("tracker_error.txt", tracker_error)
    tr.finalize()
    rd.events([e for e in tr.events])
    try:
        apply_recorded_touches(tr, touches)
    except Exception:  # noqa: BLE001 - the swipe facings must never cost the recording
        rd.write("drag_error.txt", traceback.format_exc())
    ctx = pilot_context() if write_real else {}
    # 1) a text-only plan at once (if the pilot kills us while waiting for vision, this one stays)
    plan = planner.build_plan(tr, rec_dir=rd.path.replace("\\", "/"), battlemap=battlemap,
                              frame_interval=interval, autopilot_dir=DEST["autopilot"], run_ctx=ctx)
    plan["vision"] = {"status": "pending" if rd.frames else "no frames", "frames": len(rd.frames)}
    rd.write("plan.json", json.dumps(plan, ensure_ascii=False, indent=2, default=list))
    # 2) the vision backlog, bounded; 3) re-run the tracker with the vision evidence + facing decisions
    note = None
    if vw is not None:
        left = vw.wait_idle(VISION_WAIT_S)
        vw.close()
        if left:
            note = "%d 张截图没来得及识图 (超过 %ds); 可离线 `recorder.py summarize <本录像> --vision`" % (left, VISION_WAIT_S)
    records = vision_records(tr.snaps, rd.vision)
    if records:
        try:
            tr = rerun(tr, rd.vision)
            apply_facing(tr, records)
        except Exception:  # noqa: BLE001 - vision must never cost the recording: keep the text-only result
            rd.write("vision_error.txt", traceback.format_exc())
            note = "识图结果合并出错 (见 vision_error.txt), 用的是纯文字结果"
        try:
            apply_recorded_touches(tr, touches)        # the re-run tracker has fresh events
        except Exception:  # noqa: BLE001
            rd.write("drag_error.txt", traceback.format_exc())
    plan = planner.build_plan(tr, rec_dir=rd.path.replace("\\", "/"), battlemap=battlemap,
                              frame_interval=interval, autopilot_dir=DEST["autopilot"], run_ctx=ctx)
    plan["touches"] = {"source": "touches.jsonl" if touches is not None else "none", "gestures": len(touches or []),
                       "units_with_swipe": sum(1 for e in tr.events if (e.get("drag_facing") or {}).get("dir"))}
    if touches and tr.stage:
        plan["touches"]["review_presses"] = skillpress.review_presses(tr.stage, touches, tr.snaps)
    if live:
        copy_asks(plan, rd.path)
    plan["vision"] = {"status": "used" if records else ("no frames" if not rd.frames else "none analysed"),
                      "frames": len(rd.frames), "analysed": len({s.get("frame_file") for s in tr.snaps
                                                                 if s.get("vision")}), "note": note}
    if getattr(rd, "capture_stats", None):
        plan["vision"]["capture"] = rd.capture_stats
    if rd.frames:
        plan["vision"]["units_without_frame"] = units_without_frame(tr, rd.frames)
    if getattr(args, "difficulty", None):
        plan["run"]["difficulty"] = args.difficulty
    if tracker_error:
        plan["notes"].append("记录器追踪出错 (见 tracker_error.txt), 这一份结果不完整, 没有写脚本; 修好后离线重跑 "
                             "`recorder.py summarize <本录像> --vision --write-plan --merge`")
    files, merge_rep = {}, None
    win = planner.confirmed_win(plan)                  # result page 成功通过 / run summary; never an inferred win
    try:
        if win and write_real and retention.desktop_recording(rd.path):
            # Keep the per-fight plan next to its frames for review. The learner
            # admits it only after the user's zero-leak confirmation.
            out("桌面手打录像按场保存，学习时核对本人零漏确认")
        elif win and write_real:
            if not args.no_merge:
                merge_rep = mg.merge_plan(plan, autopilot_dir=DEST["autopilot"], config_dir=DEST["config"])
            paths = planner.write_plan_files(plan, plans_dir=DEST["plans"], battlemap=battlemap,
                                             merge_report=merge_rep)
            planner.update_index(plan, paths, plans_dir=DEST["plans"], merge_report=merge_rep)
            files.update(paths)
            files["index"] = os.path.join(DEST["plans"], "index.json")
        elif win:
            sub = os.path.join(rd.path, "battle_plans")
            merge_rep = mg.merge_plan(plan, autopilot_dir=DEST["autopilot"], config_dir=DEST["config"], dry=True)
            paths = planner.write_plan_files(plan, plans_dir=sub, battlemap=battlemap, merge_report=merge_rep)
            planner.update_index(plan, paths, plans_dir=sub, merge_report=merge_rep)
            files.update({"plan(replay)": paths["main"], "md(replay)": paths["md"]})
    except Exception:  # noqa: BLE001 - keep the recording + plan.json even if writing the win failed
        tb = traceback.format_exc()
        rd.write("finish_error.txt", tb)
        plan["notes"].append("写入胜利文件时出错 (见 finish_error.txt); 录像和 plan.json 已保存, 可用 "
                             "`recorder.py merge <本录像>/plan.json` 重试")
        out(tb)
    if merge_rep:
        rd.write("merge_report.json", json.dumps({k: v for k, v in merge_rep.items() if k != "validator_output"},
                                                 ensure_ascii=False, indent=2, default=list))
        if merge_rep.get("validator_output"):
            rd.write("validator.txt", merge_rep["validator_output"])
        if merge_rep.get("gen_snippet"):
            rd.write("gen_snippet.py.txt", merge_rep["gen_snippet"])
    rd.write("plan.json", json.dumps(plan, ensure_ascii=False, indent=2, default=list))
    rd.write("state.json", json.dumps(tr.state(), ensure_ascii=False, indent=2, default=list))
    rd.write("events_final.jsonl", "".join(json.dumps(e, ensure_ascii=False, default=list) + "\n" for e in tr.events))
    rd.write("facing.json", json.dumps(
        [{"seq": a["seq"], "operator": a.get("operator"), "tile": a["tile"], "direction": a.get("direction"),
          "source": a.get("direction_source"), "detail": a.get("direction_detail"), "facing": a.get("facing"),
          "question": a.get("question"), "drag": a.get("drag"), "facing_ask": a.get("facing_ask")}
         for a in plan["actions"] if a["type"] == "deploy"], ensure_ascii=False, indent=1, default=list))
    previous = rd.path
    path = rd.close(plan.get("stage_name"))
    if path != previous:
        # A loading-screen identification renames the pending folder. Keep
        # the recording and any local direction evidence resolvable.
        old, new = previous.replace("\\", "/"), path.replace("\\", "/")
        plan["recording"]["rec_dirs"] = [new]
        for action in plan["actions"]:
            copy = action.get("facing_ask_copy")
            if copy and copy.startswith(old + "/facing_ask/"):
                action["facing_ask_copy"] = new + copy[len(old):]
        rd.write("plan.json", json.dumps(plan, ensure_ascii=False, indent=2, default=list))
    files["recording"] = path
    text = summary_text(tr, plan, merge_rep, files)
    with open(os.path.join(path, "summary.txt"), "w", encoding="utf-8", newline="\n") as f:
        f.write(text + "\n")
    return plan, merge_rep, text


# ================================================================================================ record (live)
LOCK_PATH = os.path.join(HERE, ".recorder.lock")


class Backoff:
    """transport failures: wait 1, 2, 4, 8 … (max 15) s between attempts; give up after `give_up_s` of failures
    in a row.  A success resets it.  The recorder never restarts arkd."""

    def __init__(self, give_up_s=90.0):
        self.give_up_s, self.fail_since, self.n, self.until = give_up_s, None, 0, 0.0

    def ok(self):
        self.fail_since, self.n = None, 0

    def failed(self, now):
        self.fail_since = self.fail_since or now
        self.n += 1
        self.until = now + min(15.0, 2.0 ** (self.n - 1))
        return now - self.fail_since < self.give_up_s


def cmd_record(args):
    _utf8()
    ark = ArkReader.offline(args.port) if args.port and args.port != 17317 else ArkReader.live_reader()
    if not ark.live:
        out("record needs the live arkd (17317); use replay-test for offline frames")
        return 2
    try:
        lock = FileLock(LOCK_PATH).acquire()
    except LockBusy:
        out("another recorder.py record is already running (lock %s); not starting a second one" % LOCK_PATH)
        return 4
    try:
        msg = mg.recover()
        if msg:
            out(msg)
        return _record(args, ark)
    finally:
        lock.release()


def _record(args, ark):
    p = ark.ping()
    if p != "ready":
        out("arkd is not ready (%s). Start it with any `ark` command first; the recorder never starts it." % p)
        return 3
    stage = None if args.stage in (None, "auto") else args.stage
    if stage and not gd.is_stage(stage):
        out("unknown stage %r (黑流树海 only)" % stage)
        return 2
    ctx = pilot_context()
    tr = BattleTracker(stage=stage, speed_default=args.speed_default, temp=ctx.get("temp"))
    rd = RecordingDir(args.out or REC_ROOT, stage)
    meta = {"started": _dt.datetime.now().astimezone().isoformat(timespec="seconds"), "args": vars(args),
            "mode": "live", "ark_port": ark.port, "recorder": "battlerec/2.2"}
    rd.write("meta.json", json.dumps(meta, ensure_ascii=False, indent=2, default=str))
    out("recording to %s  (Ctrl+C to stop; only ark read commands are used)" % rd.path)
    st = {"battlemap": None, "bm_tried": set(), "next_see": 0.0, "next_cards": 0.0, "stage_q_done": False,
          "cap": Capture(args.max_frames, args.max_frames_mb) if args.facing else None, "vw": None,
          "vw_tried": False, "bg": None, "vjobs": {}}
    if args.facing and retention.desktop_recording(rd.path):
        st["video"] = BattleVideo(rd.path, release_copies=True, still_interval=3)
        args.pre_see_every = min(args.pre_see_every, .7)
        args.see_every = min(args.see_every, 1.5)
        args.cards_every = min(args.cards_every, .45)
    if args.facing:
        # start the vision worker now (formation dwell), never mid-battle: it loads its models while nothing happens
        jobs = st["vjobs"]
        st["vw_tried"] = True
        st["vw"] = visionlink.VisionLink.start(
            on_result=lambda msg: rd.add_vision(jobs[msg["id"]], msg) if msg.get("id") in jobs else None)
        if st["vw"] is None:
            out("  (vision worker not available: frames are kept, `summarize --vision` can read them later)")
    t0 = time.time()
    bo = Backoff(args.give_up)
    try:
        while True:
            now = time.time()
            if args.max_minutes != 0 and now - t0 > args.max_minutes * 60:
                out("max time reached; stopping")
                break
            if tr.phase == "pre" and args.max_wait != 0 and now - t0 > args.max_wait * 60:
                out("no battle seen within %d min; stopping" % args.max_wait)
                break
            if now < bo.until:
                time.sleep(min(0.5, bo.until - now))
                continue
            try:
                did = _poll_once(args, ark, tr, rd, st)
            except ConnectionError as ex:
                if not bo.failed(time.time()):
                    out("ark link lost for %ds: %s; stopping" % (args.give_up, ex))
                    break
                out("ark read failed (%s); retry in %.0fs" % (ex, bo.until - time.time()))
                continue
            bo.ok()
            if tr.phase == "ended" or st.get("stop"):
                break
            if not did:
                nxt = min(st["next_see"], st["next_cards"]) if tr.phase == "battle" else st["next_see"]
                if tr.phase == "battle" and st.get("video") and not st["video"].error:
                    st["video"].idle(ark, nxt)
                    if st["video"].due > time.time():
                        nxt = min(nxt, st["video"].due)
                time.sleep(min(1.0, max(0.05, nxt - time.time())))
    except KeyboardInterrupt:
        out("stopped by user")
    except Exception:  # noqa: BLE001 - a parser bug must not lose the recording: stop polling, still finish
        out("recorder error, polling stopped (snapshots so far are saved):\n" + traceback.format_exc())
    finally:
        if st.get("video"):
            stats = st["video"].close()
            rd.write("battle.video.json", json.dumps(stats, ensure_ascii=False))
            out("MuMu 战斗录像：%d 帧 %s" % (stats["frames"], stats["error"]))
    if st["cap"] is not None and tr.phase == "ended" and tr.outcome in ("win", "loss") and st["cap"].n:
        try:                                            # the result page itself (evidence of 成功通过)
            raw, path = ark.see_shot()
            snap = S.from_see(raw, time.time(), _dt.datetime.now().strftime("%H:%M:%S.%f")[:12])
            rd.add_frame(path, snap, "result")
            rd.snap(snap, raw)
        except (ConnectionError, OSError):
            pass
    if st["cap"] is not None:
        rd.capture_stats = st["cap"].stats()
    if st.get("tracker_error"):
        args.no_merge = True                            # never merge from a tracker that crashed mid-battle
    touches = None
    try:                                                # the user's swipes: the first facing source (dragface.py)
        touches = touch_slice(tr, DEST.get("touch_log"))
        dragface.save_touches(os.path.join(rd.path, "touches.jsonl"), touches)
    except Exception:  # noqa: BLE001 - never cost the recording
        rd.write("drag_error.txt", traceback.format_exc())
    plan, rep, text = finish(tr, rd, args, battlemap=st["battlemap"], write_real=not st.get("tracker_error"),
                             interval=args.cards_every, vw=st["vw"], tracker_error=st.get("tracker_error"),
                             touches=touches, live=True)
    out(text)
    return 0


def _feed(tr, snap, st):
    """tr.feed(), but a tracker bug must not stop the recording: snapshots and frames keep being saved (an offline
    `summarize` re-runs them), the battle end is still watched, and nothing is merged automatically."""
    if st.get("tracker_error"):
        if snap["src"] == "see" and (snap.get("result") or snap.get("summary") or
                                     snap.get("scene") in ("battle_failed", "rogue_summary")):
            st["stop"] = True
        return []
    try:
        return tr.feed(snap)
    except Exception:  # noqa: BLE001
        st["tracker_error"] = traceback.format_exc()
        out("recorder error in the tracker; recording continues (snapshots are saved), no automatic merge:\n"
            + st["tracker_error"])
        return []


def _read(ark, kind, shot):
    """one allowlisted read; with shot=True the same request also returns the frame it analysed"""
    if shot:
        raw, path = (ark.cards_shot() if kind == "cards" else ark.see_shot())
        return raw, path
    return (ark.cards() if kind == "cards" else ark.see()), None


def _take_frame(args, tr, rd, st, snap, path, reason):
    cap = st["cap"]
    rec = rd.add_frame(path, snap, reason, round(tr.game_at(snap["t"]), 1) if tr.battle_start_t else None)
    if rec is None:
        return
    cap.taken(snap["t"], os.path.getsize(os.path.join(rd.path, rec["file"])),
              clean=S.field_reliable(snap) and not snap.get("unreliable"), reason=reason)
    if reason == "start" and st["bg"] is None:
        st["bg"] = os.path.join(rd.path, rec["file"])
    if not tr.stage:
        return
    jobs = st.setdefault("vjobs", {})
    vw = st["vw"]
    if vw is not None:
        tiles = sorted({tuple(u["tile"]) for u in tr.units.values()} | set(tr.new_cand))
        for fr in rd.frames:                        # incl. frames taken before the stage was known
            if fr["n"] not in jobs:
                jobs[fr["n"]] = fr
                vw.submit(fr["n"], os.path.join(rd.path, fr["file"]), tr.stage, tiles, st["bg"])


def _poll_once(args, ark, tr, rd, st):
    """one scheduling step of the live loop; only ark reads (see / stage / battlemap / cards, each optionally with
    `; shot`).  -> True when a request was made.  Polls are scheduled start-to-start: period = max(gap, k x latency)."""
    now = time.time()
    in_b = tr.phase in ("battle", "leaving")
    cap = st["cap"]
    did = False
    if now >= st["next_see"]:
        t_call = time.time()
        reason = cap.due(t_call) if (cap is not None and (in_b or cap.started)) else None
        # The request that detects the first battle frame still starts in
        # pre-battle. Ask for its image on the same read, including loading.
        want_video = st.get("video")
        raw, path = _read(ark, "see", bool(reason or want_video))
        ms = ark.last_ms
        snap = S.from_see(raw, time.time(), _dt.datetime.now().strftime("%H:%M:%S.%f")[:12])
        evs = _feed(tr, snap, st)
        if want_video and tr.phase == "pre" and snap.get("scene") in ("formation", "rogue_squad_pick"):
            # The selection screen can replace an earlier skill. Wait for the final formation.
            want_video.remember_formation(path if snap["scene"] == "formation" else None, snap["t"])
        if st.get("video") and tr.phase == "battle":
            st["video"].add(path, snap["t"])
            if cap is not None and not cap.started and path:
                reason = "start"
                cap.started = True
        if reason:
            _take_frame(args, tr, rd, st, snap, path, reason)
            if reason == "start" and not snap.get("frame_file"):
                cap.add(snap["t"], "start")  # image expired, retry on the next cards read
        rd.snap(snap, raw)
        rd.events(evs)
        _print_events(evs)
        if cap is not None:
            cap.observe(snap, evs, tr, snap["t"])
        gap = args.see_every if in_b else args.pre_see_every
        st["next_see"] = t_call + max(gap, 3 * ms / 1000.0)
        did = True
        if not st["stage_q_done"] and snap.get("scene") in ("in_battle", "battle_paused") and not tr.stage:
            st["stage_q_done"] = True
            q = ark.stage()
            m = re.search(r"^# stage = (\S+?)(?:\(|$)", q, re.M)
            if m and gd.is_stage(m.group(1)):
                tr.stage, tr.stage_source = m.group(1), "ark_stage_query"
    if tr.phase == "ended" or st.get("stop"):
        return did
    if in_b and tr.stage and tr.stage not in st["bm_tried"]:
        st["bm_tried"].add(tr.stage)
        txt = ark.battlemap(tr.stage)
        rd.write("battlemap.txt", txt)
        st["battlemap"] = S.parse_battlemap(txt)
        tr.battlemap = st["battlemap"]
    if tr.phase == "battle" and time.time() >= st["next_cards"]:
        t_call = time.time()
        reason = cap.due(t_call) if cap is not None else None
        raw, path = _read(ark, "cards", bool(reason or st.get("video")))
        ms = ark.last_ms
        snap = S.from_cards(raw, time.time(), _dt.datetime.now().strftime("%H:%M:%S.%f")[:12])
        evs = _feed(tr, snap, st)
        if st.get("video") and tr.phase == "battle":
            st["video"].add(path, snap["t"])
        if reason:
            _take_frame(args, tr, rd, st, snap, path, reason)
        rd.snap(snap, raw)
        rd.events(evs)
        _print_events(evs)
        if cap is not None:
            cap.observe(snap, evs, tr, snap["t"])
        st["next_cards"] = t_call + max(args.cards_every, 1.5 * ms / 1000.0)
        did = True
    return did


def _print_events(evs):
    for e in evs:
        if e["type"] in ("battle_start", "battle_end", "deploy", "summon", "leave", "skill", "token",
                         "retreat_summon", "summon_gone", "unit_seen"):
            out("  [%s] %s %s %s" % (e.get("frame"), e["type"], e.get("tile", ""), e.get("name") or e.get("outcome") or ""))


# ================================================================================================ summarize
def load_recording(path):
    """saved snapshots, RE-PARSED from their raw ark text with the current grammar (v1 recordings lack the v2
    flags such as `dragging`), plus meta.json and the battlemap."""
    snaps = []
    with open(os.path.join(path, "snapshots.jsonl"), encoding="utf-8") as f:
        for ln in f:
            if ln.strip():
                d = S.reparse(json.loads(ln))
                d["skill_ready"] = [tuple(x) for x in d.get("skill_ready") or []]
                snaps.append(d)
    meta = {}
    mp = os.path.join(path, "meta.json")
    if os.path.exists(mp):
        with open(mp, encoding="utf-8") as f:
            meta = json.load(f)
    bm = None
    bp = os.path.join(path, "battlemap.txt")
    if os.path.exists(bp):
        with open(bp, encoding="utf-8") as f:
            bm = S.parse_battlemap(f.read())
    return snaps, meta, bm


def load_vision(path):
    vision = {}
    vp = os.path.join(path, "vision.jsonl")
    if os.path.exists(vp):
        with open(vp, encoding="utf-8") as f:
            for ln in f:
                if ln.strip():
                    d = json.loads(ln)
                    vision[d["file"]] = d.get("res")
    return vision


def load_rec_touches(rec, tr=None, window=None):
    """offline: <rec>/touches.jsonl (saved at record end), else this battle's slice of ark's touch log (read only).
    -> (gestures | None, source text)"""
    g = dragface.load_touches(os.path.join(rec, "touches.jsonl"))
    if g is not None:
        return g, "touches.jsonl"
    log_dir = DEST.get("touch_log") or dragface.TOUCH_DIR
    if not os.path.isdir(log_dir):
        return None, "none"
    if window is None and tr is not None:
        window = dragface.battle_window(tr.snaps, tr.battle_start_t, tr.battle_end_t)
    if not window:
        return None, "none"
    return dragface.load_touch_log(window[0], window[1], log_dir), log_dir.replace("\\", "/")


def cmd_summarize(args):
    _utf8()
    rec = args.recording_dir
    if args.vision:
        out(visionlink.run_batch(rec).strip())
    snaps, meta, bm = load_recording(rec)
    a = meta.get("args", {})
    stage = a.get("stage") if a.get("stage") not in (None, "auto") else None
    if getattr(args, "stage", None):
        # re-file a recording the pilot started under the wrong stage (run 25 19:37 刺生灾害 was really 败叶); the
        # saved battlemap.txt belongs to the old stage then and is not used
        if not gd.is_stage(args.stage):
            out("unknown stage %r (黑流树海 only)" % args.stage)
            return 2
        if bm and bm.get("name") and bm["name"] != args.stage:
            bm = None
        stage = args.stage
    tr = BattleTracker(stage=stage, speed_default=a.get("speed_default", 2))
    tr.battlemap = bm
    vision = load_vision(rec)
    for s in snaps:
        f = s.get("frame_file")
        if f and isinstance(vision.get(f), dict) and "error" not in vision[f]:
            s["vision"] = vision[f]
        tr.feed(s)
    tr.finalize()
    records = vision_records(tr.snaps, vision)
    if records:
        apply_facing(tr, records)
    touches, tsrc = load_rec_touches(rec, tr)
    if touches is not None and tsrc != "touches.jsonl" and getattr(args, "save_touches", False):
        dragface.save_touches(os.path.join(rec, "touches.jsonl"), touches)
        tsrc += " (saved to touches.jsonl)"
    nd = apply_recorded_touches(tr, touches)
    plan = planner.build_plan(tr, rec_dir=rec, battlemap=bm, autopilot_dir=DEST["autopilot"])
    plan["touches"] = {"source": tsrc, "gestures": len(touches or []), "units_with_swipe": nd}
    plan["vision"] = {"status": "used" if records else "none",
                      "frames": len({s["frame_file"] for s in snaps if s.get("frame_file")}),
                      "analysed": len({s["frame_file"] for s in snaps if s.get("vision")})}
    rep, files = None, {}
    if args.write_plan and not planner.confirmed_win(plan):
        out("--write-plan: not a confirmed win (%s); nothing written. If you did win, use "
            "`recorder.py merge <dir>/plan.json --confirm-win`." % plan["result"])
    if args.write_plan and planner.confirmed_win(plan):
        if args.merge:
            rep = mg.merge_plan(plan, autopilot_dir=DEST["autopilot"], config_dir=DEST["config"])
        paths = planner.write_plan_files(plan, plans_dir=DEST["plans"], battlemap=bm, merge_report=rep)
        planner.update_index(plan, paths, plans_dir=DEST["plans"], merge_report=rep)
        files.update(paths)
    if args.out_plan:
        with open(args.out_plan, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(plan, ensure_ascii=False, indent=2, default=list) + "\n")
        files["plan"] = args.out_plan
    out(summary_text(tr, plan, rep, files))
    out("   触摸记录: %s, %d 个手势; %d 个单位有拖动朝向" % (tsrc, len(touches or []), nd))
    return 0


def cmd_review(args):
    _utf8()
    out(visionlink.run_review(args.recording_dir).strip())
    return 0


# ================================================================================================ replay-test
def frame_time(name, day_offset=0):
    m = re.match(r"\d+_(\d{2})(\d{2})(\d{2})", os.path.basename(name))
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + day_offset


def seq_blocks(path):
    """fixtures/seq_*.txt -> [(frame label, cmd, text)]"""
    txt = open(path, encoding="utf-8").read()
    outl = []
    for blk in re.split(r"^### ", txt, flags=re.M)[1:]:
        head, _, body = blk.partition("\n")
        parts = head.split()
        outl.append((parts[0], parts[1], body))
    return outl


def cmd_replay(args):
    _utf8()
    src = args.source
    base = os.path.splitext(os.path.basename(src.rstrip("/\\")))[0]
    rd = RecordingDir(args.out or os.path.join(REC_ROOT, "replay"), "replay_" + base)
    stage = args.stage
    tr = BattleTracker(stage=stage, speed_default=args.speed_default)
    meta = {"mode": "replay", "source": src, "args": vars(args), "recorder": "battlerec/2.2"}
    rd.write("meta.json", json.dumps(meta, ensure_ascii=False, indent=2, default=str))
    base_t = time.mktime(_dt.date.today().timetuple())
    battlemap = None
    last_t, day = None, 0

    def tstamp(label):
        nonlocal last_t, day
        ft = frame_time(label)
        if ft is None:
            ft = (last_t or 0) + 1
        elif last_t is not None and ft + day < last_t - 3600:
            day += 86400
        last_t = ft + day if frame_time(label) is not None else ft
        return base_t + last_t

    if os.path.isfile(src):
        for label, cmd, body in seq_blocks(src):
            n = int(re.match(r".*?/?(\d+)_", label).group(1)) if re.match(r".*?/?(\d+)_", label) else None
            if (args.from_ is not None and n is not None and n < args.from_) or \
               (args.to is not None and n is not None and n > args.to):
                continue
            t = tstamp(label) + (0.5 if cmd == "cards" else 0.0)
            snap = S.from_see(body, t, label) if cmd == "see" else S.from_cards(body, t, label)
            evs = tr.feed(snap)
            rd.snap(snap, body)
            rd.events(evs)
            _print_events(evs)
            if tr.phase == "ended":
                break
    else:
        ark = ArkReader.offline(args.port)
        if ark.ping() != "ready":
            out("offline arkd on port %d is not ready (%s): start offline_arkd.py first" % (args.port, ark.ping()))
            return 3
        frames = []
        for f in sorted(os.listdir(src)):
            m = re.match(r"(\d+)_\d{6}\.jpg$", f)
            if m and (args.from_ is None or int(m.group(1)) >= args.from_) and \
                    (args.to is None or int(m.group(1)) <= args.to):
                frames.append(os.path.join(src, f).replace("\\", "/"))
        for i, fp in enumerate(frames):
            ark.frame = fp
            label = os.path.basename(os.path.dirname(fp)) + "/" + os.path.basename(fp)
            t = tstamp(fp)
            raw = ark.see()
            snap = S.from_see(raw, t, label)
            evs = tr.feed(snap)
            rd.snap(snap, raw)
            rd.events(evs)
            _print_events(evs)
            if tr.phase == "ended":
                break
            if tr.phase == "battle":
                if tr.stage and battlemap is None:
                    txt = ark.battlemap(tr.stage)
                    rd.write("battlemap.txt", txt)
                    battlemap = S.parse_battlemap(txt)
                    tr.battlemap = battlemap
                raw = ark.cards()
                snap = S.from_cards(raw, t + 0.5, label)
                evs = tr.feed(snap)
                rd.snap(snap, raw)
                rd.events(evs)
                _print_events(evs)
    if battlemap is None and args.battlemap_file:
        with open(args.battlemap_file, encoding="utf-8") as f:
            for chunk in re.split(r"^## client_ms=\d+\s*$", f.read(), flags=re.M):
                bm = S.parse_battlemap(chunk)
                if bm and bm["name"] == tr.stage:
                    battlemap = bm
                    tr.battlemap = bm
    args.no_merge = True
    vw = None
    if args.facing and tr.stage:
        # the recorded frames themselves: every battle read's frame through the vision worker
        root = os.path.dirname(src.rstrip("/\\")) if os.path.isdir(src) else args.frames_root
        vw = visionlink.VisionLink.start()
        if vw is None:
            out("(vision worker not available: --facing skipped)")
        else:
            seen = {}
            for s in tr.snaps:
                lab = s.get("frame")
                if not lab or s["t"] < (tr.battle_start_t or 0) or (tr.battle_end_t and s["t"] > tr.battle_end_t):
                    continue
                if lab not in seen:
                    fp = os.path.join(root, lab)
                    if not os.path.exists(fp):
                        continue
                    seen[lab] = {"n": len(seen) + 1, "file": lab, "t": s["t"]}
                    vw.submit(seen[lab]["n"], fp, tr.stage, [])
                s["frame_file"] = lab
            vw.wait_idle(600)
            by_n = {v["n"]: v for v in seen.values()}
            for jid, msg in list(vw.results.items()):
                if jid in by_n:
                    rd.add_vision(by_n[jid], msg)
            rd.frames = list(seen.values())
            vw.close()
            vw = None
    plan, rep, text = finish(tr, rd, args, battlemap=battlemap, write_real=False, vw=vw)
    out(text)
    return 0


# ================================================================================================ merge
def plan_rec_dir(plan, plan_path):
    """the recording folder of a plan: recording.rec_dirs (a `_pending` folder is renamed at close: the plan file's
    own folder then), else the folder plan.json sits in.  None when no snapshots.jsonl is found."""
    cands = list((plan.get("recording") or {}).get("rec_dirs") or [])
    cands.append(os.path.dirname(os.path.abspath(plan_path)))
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "snapshots.jsonl")):
            return d
    return None


def apply_drag_to_plan(plan, rec):
    """merge offline: the user's deploy swipes (ark 朝向(用户拖动) lines in <rec>/snapshots.jsonl + <rec>/touches.jsonl,
    else ark's touch log) for every deploy whose direction the user has not confirmed (`--dirs` still wins: it is
    applied after this).  A sure swipe sets direction_source=drag, also over a frame-based direction (user rule
    2026-11-13: the swipe is the first source); an unsure one only goes into the question.  -> (changed, touch src)"""
    snaps, _meta, _bm = load_recording(rec)
    deps = [a for a in plan.get("actions") or []
            if a["type"] == "deploy" and a.get("tile") and ((a.get("window") or {}).get("wall") or [None, None])[1]]
    if not deps:
        return [], None
    units = []
    for a in deps:
        t = a["window"]["wall"][1]
        nxt = [b["window"]["wall"][1] for b in plan["actions"]
               if b is not a and b["type"] in ("deploy", "retreat") and b.get("tile") == a["tile"]
               and ((b.get("window") or {}).get("wall") or [None, None])[1] and b["window"]["wall"][1] > t]
        units.append({"key": a["seq"], "tile": a["tile"], "t_card": t, "t_end": min(nxt) if nxt else None,
                      "name": a.get("operator") if a.get("operator") != "召唤物" else None, "role": a.get("role"),
                      "summon": bool(a.get("summon"))})
    ts = [u["t_card"] for u in units]
    touches, tsrc = load_rec_touches(rec, window=(min(ts) - 60.0, max(ts) + 30.0))
    res, _notes = dragface.assign(units, snaps, touches, stage=plan.get("stage_name"))
    changed = []
    for a in deps:
        r = res.get(a["seq"])
        if not r or a.get("summon") or a.get("direction_source") == "user":
            continue
        if r.get("ask"):
            a["facing_ask"] = r["ask"]
        if not (r.get("dir") or r.get("conflict")):
            continue
        a["drag"] = {k: r.get(k) for k in ("dir", "dx", "dy", "sure", "via", "conflict", "hint")}
        if r.get("drop_tile"):
            a["drag"]["drop_tile"] = r["drop_tile"]
        if r.get("dir") and r.get("sure"):
            if a.get("direction") != r["dir_en"] or a.get("direction_source") != "drag":
                was = "%s/%s" % (a.get("direction"), a.get("direction_source"))
                a["direction"], a["direction_source"] = r["dir_en"], "drag"
                a["direction_detail"] = "%s; merge 前是 %s" % (r["detail"], was)
                a.pop("question", None)
                changed.append(a)
        elif a.get("direction_source") not in facing.TRUSTED:
            q = "拖动朝向%s不确定: %s" % ((" " + r["dir"]) if r.get("dir") else "", r.get("conflict") or "?")
            if q not in (a.get("question") or ""):
                a["question"] = "%s; %s" % (q, a.get("question") or a.get("direction_detail") or "?") + \
                    (("; 图 %s" % r["ask"]) if r.get("ask") else "")
                changed.append(a)
    if changed:
        planner.refresh_questions(plan)
    return changed, tsrc


def cmd_merge(args):
    _utf8()
    msg = mg.recover()
    if msg:
        out(msg)
    with open(args.plan, encoding="utf-8") as f:
        plan = json.load(f)
    res = plan.setdefault("result", {})
    if args.confirm_win and not planner.confirmed_win(plan):
        if res.get("outcome") == "loss":
            out("--confirm-win refused: the recording shows a loss (%s)" % res.get("settlement_text"))
            return 2
        res["outcome"], res["win_confirmed"] = "win", "user"
        res["confirmed_at"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        out("win confirmed by the user (was %s / %s)" % (res.get("outcome_detail"), res.get("settlement_text")))
    if not planner.confirmed_win(plan):
        out("not a confirmed win (outcome=%s, confirmed=%s): nothing merged or written. If you did win this battle, "
            "add --confirm-win." % (res.get("outcome"), res.get("win_confirmed")))
        return 2
    if args.place:
        for a in planner.place_unplaced(plan, args.place):
            out("placed #%d %s → %d,%d %s" % (a["seq"], a.get("operator") or "?", a["tile"][0], a["tile"][1],
                                             a.get("maa")))
    if args.set:
        for part in re.split(r"[,;，；]", args.set):
            k, _, v = part.partition("=")
            a = next((a for a in plan["actions"] if str(a["seq"]) == k.strip() and a["type"] == "deploy"), None)
            if a is None or not v.strip():
                out("--set: no deploy #%s" % k.strip())
                return 2
            a["operator"], a["name_source"] = v.strip(), "user"
            a.pop("name_ambiguous", None)
            out("set #%s → %s" % (a["seq"], a["operator"]))
    drag_changed = []
    if not getattr(args, "no_drag", False):
        rec = plan_rec_dir(plan, args.plan)
        if rec:
            try:
                drag_changed, tsrc = apply_drag_to_plan(plan, rec)
            except Exception:  # noqa: BLE001 - the swipes are a help, never a reason to fail a merge
                out("拖动朝向: 读录像出错, 跳过:\n" + traceback.format_exc())
                drag_changed, tsrc = [], None
            for a in drag_changed:
                d = a.get("drag") or {}
                out("拖动朝向: #%d %s → %s%s (dx=%s dy=%s, %s)" % (
                    a["seq"], a.get("operator") or "?", d.get("dir") or "看不出",
                    "" if d.get("sure") else ("?" if d.get("dir") else "") + " 待确认",
                    "%+d" % d["dx"] if d.get("dx") is not None else "?",
                    "%+d" % d["dy"] if d.get("dy") is not None else "?",
                    DRAG_VIA_CN.get(d.get("via"), "?") + ("; 触摸记录 %s" % tsrc if tsrc else "")))
    if args.dirs:
        for part in args.dirs.split(","):
            k, _, v = part.partition("=")
            d = gd.CN_DIR.get(v.strip(), v.strip())
            for a in plan["actions"]:
                if str(a["seq"]) == k.strip() and a["type"] == "deploy" and d in gd.DIRS:
                    a["direction"], a["direction_source"] = d, "user"
        planner.refresh_questions(plan)
    cleared = []
    if plan.get("clear_tile_rule") != planner.CLEAR_TILE_RULE and plan.get("actions"):
        cleared = planner.apply_clear_tile_rule(plan)          # a plan written before the rule (seq renumbered)
        for c in cleared:
            out("clear_tile rule: #%d 先清格 %s @%d,%d before #%s" % (c["seq"], c.get("operator") or "?",
                                                                    c["tile"][0], c["tile"][1], c.get("for_seq")))
    rep = mg.merge_plan(plan, autopilot_dir=DEST["autopilot"], config_dir=DEST["config"], dry=args.dry,
                        force_diverged=args.force_diverged)
    if not args.dry and (args.dirs or args.place or args.set or cleared or drag_changed
                         or res.get("win_confirmed") == "user"):
        with open(args.plan, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    if not args.dry and rep.get("written"):
        paths = planner.write_plan_files(plan, plans_dir=DEST["plans"], merge_report=rep)
        planner.update_index(plan, paths, plans_dir=DEST["plans"], merge_report=rep)
    out(rep["summary"])
    for w in rep.get("warnings") or []:
        out("  警告:", w)
    for q in plan.get("questions") or []:
        out("  问题:", q)
    if rep.get("gen_snippet"):
        out("gen.py snippet (gen.py 会覆盖本文件; 要保留实战站位请把这段贴进 gen.py 的 S[...]):")
        out(rep["gen_snippet"])
    return 0 if (rep.get("written") or args.dry) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="recorder.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--stage", default="auto")
    r.add_argument("--squad-from-formation", action="store_true",
                   help="(default behaviour) read the squad from the formation page if the recorder starts there")
    r.add_argument("--out")
    r.add_argument("--no-merge", action="store_true", help="win: write battle_plans only, do not touch autopilot/")
    r.add_argument("--cards-every", type=float, default=0.7)
    r.add_argument("--see-every", type=float, default=4.0)
    r.add_argument("--pre-see-every", type=float, default=2.0)
    r.add_argument("--speed-default", type=int, default=2)
    r.add_argument("--max-minutes", type=float, default=25)
    r.add_argument("--max-wait", type=float, default=10, help="minutes to wait for the battle to start")
    r.add_argument("--difficulty", type=int)
    r.add_argument("--no-facing", dest="facing", action="store_false",
                   help="take no frames (`; shot`): no vision, every direction stays unknown unless ark saw a marker")
    r.add_argument("--max-frames", type=int, default=90, help="frames per battle (default 90)")
    r.add_argument("--max-frames-mb", type=float, default=25.0, help="MB of frames per battle (default 25)")
    r.add_argument("--port", type=int, default=17317)
    r.add_argument("--give-up", type=float, default=90,
                   help="seconds of failed ark reads in a row before the recorder stops (backoff 1-15 s)")
    s = sub.add_parser("summarize")
    s.add_argument("recording_dir")
    s.add_argument("--vision", action="store_true", help="analyse the saved frames vision.jsonl lacks first")
    s.add_argument("--write-plan", action="store_true")
    s.add_argument("--merge", action="store_true")
    s.add_argument("--out-plan", help="also save the rebuilt plan to this file (nothing else is written)")
    s.add_argument("--stage", help="re-file under this stage (the recording was started with the wrong one)")
    s.add_argument("--save-touches", action="store_true",
                   help="no touches.jsonl in the recording: save the slice read from ~/.arkfast/touch_log there")
    v = sub.add_parser("review")
    v.add_argument("recording_dir")
    p = sub.add_parser("replay-test")
    p.add_argument("source")
    p.add_argument("--from", dest="from_", type=int)
    p.add_argument("--to", type=int)
    p.add_argument("--port", type=int, default=17321)
    p.add_argument("--stage")
    p.add_argument("--out")
    p.add_argument("--speed-default", type=int, default=2)
    p.add_argument("--difficulty", type=int)
    p.add_argument("--battlemap-file", default=os.path.join(HERE, "fixtures", "battlemap_samples.txt"))
    p.add_argument("--facing", action="store_true", help="read the facing markers from the frame files (vision worker)")
    p.add_argument("--frames-root", default=REC_ROOT,
                   help="seq_*.txt mode: folder that holds the rogueN/ frame folders")
    m = sub.add_parser("merge")
    m.add_argument("plan")
    m.add_argument("--dirs")
    m.add_argument("--place", help='"机械师=3,7;乌啾=1,8": tiles (行,列) for deploys in plan.unplaced; applied '
                                   'before --dirs, seq numbers are renumbered by time')
    m.add_argument("--set", help='"7=三角初华": rename deploy #7 (e.g. a flagged name_ambiguous pair)')
    m.add_argument("--dry", action="store_true")
    m.add_argument("--force-diverged", action="store_true")
    m.add_argument("--confirm-win", action="store_true",
                   help="the user confirms this battle was won (no result page was seen); never for a loss")
    m.add_argument("--no-drag", action="store_true",
                   help="do not re-read the user's deploy swipes (touches.jsonl / ark 朝向(用户拖动) lines) for "
                        "directions nobody confirmed")
    a = ap.parse_args(argv)
    return {"record": cmd_record, "summarize": cmd_summarize, "review": cmd_review, "replay-test": cmd_replay,
            "merge": cmd_merge}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())

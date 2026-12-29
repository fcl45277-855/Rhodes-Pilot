"""Turn raw ark text (`see` / `cards` / `battlemap`) into one normalized snapshot dict (stdlib only).

Snapshot keys (all optional except t/src):
  t        wall clock seconds (float)            src     'see' | 'cards'
  frame    label (frame file name or HH:MM:SS)   scene   see scene (None for cards)
  hud      {kills,target,life,cost,left,speed}   paused  True/False/None (see only)
  bar      [bar items] or None (not read)        field   [units] / [] / None (panel open or side view: unreliable)
  skill_ready [(r,c)]                            selected {kind,name,...}
  stage / stage_kind / stage_mismatch            loading {stage,code}     result {stage,win}
  formation [names]  squad_pick {name, skill_idx, skill_name}           ms     ark time
v2:
  dragging   a bar card is lifted (y 647) / `选中部署栏卡片` / OCR `点击取消` `拖回中心区域取消`: field not diffable
  drag_card  {name, skill} of the lifted card (its panel names the equipped skill)
  ark_facing [{r, c, name, dir, sure, src}]   ark_summons [{r, c, token, owner, bar_card, dir}]   (weak evidence)
  bar_summon_cards [{name, count, owner}]  ark #19 `| 召唤物卡: 棋子×6(望的, …)` (bar items: summon_name)
  weak_units [{r, c, score}] (future ark #25)    field_mismatch  ark: boxes off this stage's tiles
  ark_drag [{r, c, name, dir, dx, dy, guess}]  ark #51 `朝向(用户拖动)` (the user's deploy swipe, first facing source)
  ark_drag_loose [{x, y, tile, dir, dx, dy}]   ark_face_ask [{r, c, name, guess, path}]   duel {chosen, removed}
  ark_token_cards [{name, owner, stage_device, r, c, dir, time, x, y, count_from, count_to, count_state, note}]
             ark #68 `召唤物卡部署(用户拖卡, 触摸记录)` (summon / device cards the user dragged out; tracker: token_card)
  frame_file / frame_n   the recorder's copy of the frame this read analysed (`cards; shot`), set by recorder.py
  vision     that frame's vision_worker result (attached for the final re-run)
"""
import re

import grammar

FW = {chr(0xFF10 + i): i for i in range(10)}          # full-width digits ０..９


def selected_panel(snap):
    """Recover the equipped skill, READY lamp and trigger type from older stored observations."""
    sel = snap.get("selected")
    if sel and sel.get("kind") == "干员" and not sel.get("trigger_mode") and isinstance(snap.get("raw"), str):
        lines = [line[8:] for line in snap["raw"].splitlines() if line.startswith("# info: 选中干员: ")]
        if len(lines) == 1:
            panel = grammar.parse_lines(lines).get("selected") or {}
            if panel.get("name") == sel.get("name") and panel.get("skill"):
                return panel
    return sel


def parse_formation(info_lines):
    """'肉鸽编队 3/7: 维什戴尔@279,215 | 机械师@278,339' -> ['维什戴尔', '机械师']"""
    for ln in info_lines:
        m = re.match(r"^肉鸽编队 (\d+)/(\d+): (.*)$", ln)
        if m:
            names = []
            for part in m.group(3).split(" | "):
                n = re.sub(r"@\d+,\d+$", "", part.strip())
                if n:
                    names.append(n)
            return names
    return None


def parse_squad_pick(info_lines):
    """肉鸽选人/选技能 page: which member is shown and which skill has ✓当前选用 (index among skill entries)."""
    who, skills = None, None
    for ln in info_lines:
        m = re.match(r"^肉鸽选人/选技能: 查看中=(\S+)", ln)
        if m:
            who = m.group(1)
        if ln.startswith("技能(从上到下): "):
            skills = ln[len("技能(从上到下): "):]
    if not who:
        return None
    out = {"name": who, "skill_idx": None, "skill_name": None, "skill_note": None}
    if skills:
        entries = []
        for part in skills.split(" | "):
            m = re.match(r"^\s*(?P<n>[^\[(@|]+?)(?P<sel>\(✓当前选用\))?\[(?P<k>[^\]]*)\]@(?P<x>\d+),(?P<y>\d+)", part)
            if m:
                entries.append((m["n"].strip(), bool(m["sel"]), int(m["y"]), m["k"]))
        out["entries"] = [e[0] for e in entries]
        out["scrolled"] = bool(entries) and entries[0][2] < 400
        sel = [i for i, e in enumerate(entries) if e[1]]
        if len(sel) == 1:
            i = sel[0]
            out["skill_name"] = entries[i][0]
            out["skill_idx"] = i + 1
            modes = [mode for label, mode in (("手动触发", "manual"), ("自动触发", "auto"), ("被动", "passive"))
                     if label in entries[i][3]]
            if len(modes) == 1:
                out["trigger_mode"] = modes[0]
            if len(entries) == 1 or entries[0][2] < 400:
                out["skill_note"] = "list may be scrolled: index counted from the top of what was visible"
    return out


def equipped_pick(snap):
    pick = snap.get("squad_pick")
    if pick and "trigger_mode" not in pick and isinstance(snap.get("raw"), str):
        lines = [l[8:] for l in snap["raw"].splitlines() if l.startswith("# info: ")]
        parsed = parse_squad_pick(lines)
        if parsed and "entries" in parsed and parsed.get("name") == pick.get("name"):
            return parsed
    return pick


def raw_rows(text):
    """OCR rows of `see`: 'text@x,y  text@x,y' -> [(text, x, y)]"""
    out = []
    for ln in text.splitlines():
        if ln.startswith("#") or "@" not in ln or ln.startswith(("ocr_device", "last dump")):
            continue
        for tok in re.split(r"\s{2,}", ln.strip()):
            m = re.match(r"^(.*)@(\d+),(\d+)$", tok)
            if m:
                out.append((m.group(1), int(m.group(2)), int(m.group(3))))
    return out


def speed_from_rows(rows):
    """ark misses 2X on some HUDs (OCR '21'/'211' at ~1149,50 outside its ROI): read it from the raw rows."""
    for t, x, y in rows:
        if 1040 <= x <= 1180 and y <= 80:
            s = t.strip().upper()
            if re.fullmatch(r"2X|2X>+|21{1,2}|2>+", s):
                return "2X"
            if re.fullmatch(r"1X|1X>+|1>+", s):
                return "1X"
    return None


def leak_badge(rows):
    """the red '×-2' badge right of the life counter (HUD ~855,20) appears once life was lost (哀悼铁腕 11→9,
    铁腕迷思, 永无安宁 20→18).  ark's life OCR misses red single digits, so this is the only leak evidence then."""
    for t, x, y in rows:
        if 830 <= x <= 890 and y <= 32 and re.fullmatch(r".?-\d", t.strip()):
            return t.strip()
    return None


CANCEL_WORDS = ("点击取消", "拖回中心区域取消")       # OCR on screen while a card is dragged / its direction is chosen


def from_see(text, t, frame=None):
    st = grammar.parse_see(text)
    info = [raw[len("# info: "):] for raw in text.splitlines() if raw.startswith("# info: ")]
    snap = {"t": t, "src": "see", "frame": frame, "scene": st.get("scene"), "ms": st.get("ms")}
    _common(snap, st, pc="PC 端录像" in text)
    rows = raw_rows(text)
    if any(w in r[0] for r in rows for w in CANCEL_WORDS):
        snap["cancel_ocr"] = True
        snap["dragging"] = True
    snap["paused"] = bool(st.get("paused")) or st.get("scene") == "battle_paused"
    hud = dict(st.get("hud") or {})
    if "speed" not in hud:
        sp = speed_from_rows(raw_rows(text))
        if sp:
            hud["speed"] = sp
            hud["speed_src"] = "raw"
    snap["hud"] = hud
    lb = leak_badge(raw_rows(text))
    if lb:
        snap["leak_badge"] = lb
    for k in ("selected", "stage", "stage_kind", "stage_mismatch", "loading", "result"):
        if k in st:
            snap[k] = st[k]
    f = parse_formation(info)
    if f is not None:
        snap["formation"] = f
    sp = parse_squad_pick(info)
    if sp:
        snap["squad_pick"] = sp
    if any(ln.startswith("本次探索结算页") for ln in info):
        snap["summary"] = next(ln for ln in info if ln.startswith("本次探索结算页"))
    elif (snap["scene"] == "unknown" and not snap.get("result") and not snap.get("loading")
          and not snap.get("bar") and not hud.get("target")
          and any(500 <= x <= 780 and 300 <= y <= 430
                  and re.fullmatch(r"信息丢[失夫][?？]?", label) for label, x, y in rows)
          and any("黑流树海中的道路危机四伏" in label and y > 430 for label, _, y in rows)):
        # The forest's failure card can be the only post-battle frame for
        # over a minute. Never infer a result from a generic loading tip.
        snap["scene"] = "battle_failed"
    return snap


def from_cards(text, t, frame=None):
    st = grammar.parse_cards(text)
    snap = {"t": t, "src": "cards", "frame": frame, "scene": None, "ms": st.get("ms"), "hud": {}, "paused": None}
    _common(snap, st)
    return snap


def reparse(rec):
    """a saved snapshots.jsonl record -> a fresh snapshot parsed from its raw text with THIS grammar (v1 recordings
    lack the v2 flags such as `dragging`).  Records without raw text are returned as stored."""
    raw = rec.get("raw")
    if not raw:
        d = dict(rec)
        d.pop("raw", None)
        return d
    fn = from_see if rec.get("src") == "see" else from_cards
    snap = fn(raw, rec["t"], rec.get("frame"))
    for k in ("shot", "frame_file", "frame_n"):
        if rec.get(k):
            snap[k] = rec[k]
    return snap


SLOT_X0, SLOT_DX, SLOT_TOL = 1229, 118.7, 20         # deploy-bar cards are right-aligned on this grid


# PC-client recordings (vodscan, ark `PC 端录像: … 部署栏画得小一号`): the bar is drawn one size smaller, cards ~107 px
# apart, right card @1233-1236, y up to ~670 (BV1nRWz6GEpy / BV1BHWa6DEoq).  The phone grid above called every such
# bar "panel open" and the tracker dropped all frames (2026-11-16).  Used when ark says PC, or for a bar whose cards
# ALL sit on the PC grid (a phone bar cannot: its 2nd card is 16 px off).
PC_SLOT_X0, PC_SLOT_DX, PC_SLOT_TOL, PC_Y = 1234, 107.3, 12, (638, 676)
# VOD only (vodscan/vs_battle.py turns it on): the bar grid measured from its own rightmost cards.  Off for live
# recordings: a card lifted mid-drag shifts the bar into a ~113 px spacing that would read as a real bar (live
# fixture run25 败叶 2026-11-16).
INFER_BAR_GRID = False
PC_X0_RANGE, PC_DX_RANGE = (1195, 1262), (95, 116.5)   # 116.5: 1440x810 videos scaled to 1280 (明久 ~113-114 px); phone = 118.7; 1262: BV1iaW16HEoT wide-screen bar ends @1253 (~108.6 px)


def _chain(items, x0, dx, tol, ylo, yhi):
    good = []
    for k, c in enumerate(items):
        x, y = c.get("x"), c.get("y")
        if x is None or abs(x - (x0 - dx * k)) > tol or not (ylo <= (y or 0) <= yhi):
            return good, items[k:]
        good.append(c)
    return good, []


def clean_bar(bar, pc=False):
    """-> (real cards, bogus items).  Real cards sit on the right-aligned slot grid with no gaps (1229, 1110, 991,
    ...; y 647 raised / 660).  With a unit panel open, ark reads panel icons on the left as extra '?[重装]' cards
    (e.g. @508,666 / @613,670 / @658,650): everything from the first off-chain item leftwards is bogus.
    pc=True: the PC-client grid (PC_SLOT_*)."""
    if not bar:
        return bar, []
    items = sorted(bar, key=lambda c: -c.get("x", 0))
    ph = _chain(items, SLOT_X0, SLOT_DX, SLOT_TOL, 638, 668)
    # A full phone bar compresses to the screen width. A lifted card can
    # skew nearby centres by ~13px. Check both edges and every neighbour
    # instead of extrapolating the first gap across the whole bar.
    if (ph[1] and len(items) >= 11 and all(c.get("x") is not None for c in items)
            and abs(items[0]["x"] - SLOT_X0) <= 7 and abs(items[-1]["x"] - 66) <= 7):
        pitch = (SLOT_X0 - 66) / (len(items) - 1)
        if pitch >= 50 and all(abs(a["x"] - b["x"] - pitch) <= min(9, pitch * .12)
                               for a, b in zip(items, items[1:])):
            ph = _chain(items, SLOT_X0, pitch, min(16, pitch * .20), 638, 668)
    alts = [_chain(items, PC_SLOT_X0, PC_SLOT_DX, PC_SLOT_TOL, *PC_Y)]
    # PC recordings come in more than one size (BV1aqWa66EUV: right card @1218, ~104 px apart): a grid measured from
    # the two rightmost cards, if they look like a deploy bar (right card near the right edge, a card-width apart)
    if INFER_BAR_GRID and len(items) >= 2 and None not in (items[0].get("x"), items[1].get("x")):
        x0, dx = items[0]["x"], items[0]["x"] - items[1]["x"]
        if PC_X0_RANGE[0] <= x0 <= PC_X0_RANGE[1] and PC_DX_RANGE[0] <= dx <= PC_DX_RANGE[1]:
            alts.append(_chain(items, x0, dx, PC_SLOT_TOL, *PC_Y))
    # the grid that explains the whole bar wins (ark's PC hint also shows up on some phone-layout frames); a tie
    # (both or neither) goes to the hinted grid; one card fits every grid, so a single card stays on the phone rule
    full = [a for a in alts if not a[1]]
    if len(items) >= 2 and full and ph[1]:
        good, bogus = max(full, key=lambda a: len(a[0]))
    elif pc and not (ph[1] == [] and all(a[1] for a in alts)) and max(len(a[0]) for a in alts) > len(ph[0]):
        good, bogus = max(alts, key=lambda a: len(a[0]))
    else:
        good, bogus = ph
    return list(reversed(good)), bogus


def _common(snap, st, pc=False):
    bar, bogus = clean_bar(st.get("bar"), pc=pc)
    snap["bar"] = bar                                # None: no bar line at all
    if bogus:
        # a unit panel is open: the bar read is partial and the field read (often '没检测到') is not a real read
        snap["bar"] = None
        snap["bar_bogus"] = [(c.get("role"), c.get("cost"), c.get("x"), c.get("y")) for c in bogus]
        snap["panel"] = True
    if "field" in st:
        snap["field"] = st["field"]                  # None when a panel is open
        if st.get("side_view"):
            snap["side_view"] = True
    else:
        snap["field"] = None
        snap["no_field_line"] = True
    snap["panel"] = bool(st.get("panel")) or bool(snap.get("panel"))
    snap["skill_ready"] = st.get("skill_ready", [])
    if "squad_out" in st:
        snap["squad_out"] = st["squad_out"]
    if st.get("error"):
        snap["error"] = st["error"]
    # v2: a lifted card (y 647) / the drag panel / ark's drag line = the user is dragging a card or choosing its
    # direction: the field list is a side-view preview or garbage (急不可耐 21:29:41.6 `3,2`, 灌水贤者 21:37:32.3 `1,4`)
    if st.get("drag_card"):
        snap["drag_card"] = st["drag_card"]
    if st.get("drag_card") or st.get("drag_field") or any(c.get("raised") for c in (snap.get("bar") or [])):
        snap["dragging"] = True
    if st.get("field_mismatch"):
        snap["field_mismatch"] = True                # ark: most boxes off this stage's tiles (camera moving / panel)
    for k in ("ark_facing", "ark_summons", "weak_units", "bar_summon_cards",
              "ark_drag", "ark_drag_loose", "ark_face_ask",      # ark #51: the user's deploy swipes / facing asks
              "ark_token_cards"):                                # ark #68: 召唤物卡部署(用户拖卡, 触摸记录)
        if st.get(k):
            snap[k] = st[k]
    if st.get("duel"):
        # ark #48 对决关 (run 25 搏杀: the removed cards were still listed as unplaced deploys — grammar parsed the
        # line, but the snapshot never carried it to the tracker)
        snap["duel"] = st["duel"]


def shot_path(text):
    """`cards; shot` / `see; shot` replies end with `shot <path> (1280x720, …)`: the frame the read analysed."""
    m = grammar.SHOT.search(text or "")
    return m.group("path") if m else None


def field_reliable(snap):
    """field list usable for appear/disappear diffs: not panel-open, not side view, line present, no card being
    dragged (v2).  The tracker adds its own per-read checks (first read after a drag, mass vanish, empty)."""
    return snap.get("field") is not None and not snap.get("side_view") and not snap.get("panel") \
        and not snap.get("dragging")


def bar_battle_evidence(snap):
    return bool(snap.get("bar"))


def in_battle_scene(snap):
    return snap.get("scene") in ("in_battle", "battle_paused")


# ---------------------------------------------------------------------------------------------- battlemap
def parse_battlemap(text):
    """`battlemap` text -> {name, code, H, W, cells{(r,c): ch}, heat{(r,c): 0-9}} or None"""
    head = None
    cells, heat = {}, {}
    for ln in text.splitlines():
        m = re.match(r"^# 战场地图 (\S+?)\((ISW-\w+)\) (\d+)行×(\d+)列", ln)
        if m:
            head = {"name": m.group(1), "code": m.group(2), "H": int(m.group(3)), "W": int(m.group(4))}
            continue
        m = re.match(r"^#\s+行(\d+)\s+(\S+)\s+(\S+)\s*$", ln)
        if m and head:
            r = int(m.group(1))
            row, hrow = m.group(2), m.group(3)
            for c, ch in enumerate(row[:head["W"]]):
                cells[(r, c)] = ch
            for c, ch in enumerate(hrow[:head["W"]]):
                if ch in FW:
                    heat[(r, c)] = FW[ch]
                elif ch == "・":
                    heat[(r, c)] = 0
                elif ch == "蓝":
                    heat[(r, c)] = 9
    if not head:
        return None
    head["cells"], head["heat"] = cells, heat
    return head

"""Frame analysis for battlerec v2 (ark venv only: cv2 + numpy; imports the skill's arkbattle READ-ONLY for the tile
geometry, MAA's operators_det / deploy_direction_cls nets and the bar-card templates).  Never touches the game:
it only reads image files that the recorder copied into its recording folder.

    analyze(frame, stage) -> {
        "view": "normal" | "side",          which projection explains the operators_det boxes (side = card lifted /
                                             unit selected)
        "raised": bool, "panel": bool,      a bar card is lifted (icon y 585) / panel icons beside the bar
        "boxes": [[r, c, score], ...],      normal-view tiles of every operators_det box >= 0.15 (weak ones included)
        "tiles": {"r,c": {box, arrow, L, R, D, ring, green, flash, hud, clean, maa}},
        "changed": {"r,c": diff},           deployable tiles that differ from the battle-start frame (bg), if given
        "ms": analysis time }

Facing marker (user rule 2026-11-10: 「可以用每个角色底下的光标识别朝向」「左右下都能看的很清楚，都没有就是朝上」):
every deployed operator (and card summon) stands on a thin white ring with an orange arrowhead on the side it faces.
Geometry in units of the local tile width tw (88-120 px), relative to arkbattle.tile_xy (normal view):
    left '<'  tip at dx -0.44 (+-0.04), dy 0 (+-0.05), inner edge ~-0.18, height 0.4-0.6 tw;  right '>' mirrored
    down 'V'  dx +-0.25, dy +0.23..+0.40 (the HP bar starts at ~+0.42);  up: on the top arc, behind the body: never seen
Colour (OpenCV HSV): normal H 16-20 S 170-255 V 150-255; fog / dark scenes V 145-195; under 机械师's S2 shield
H 19-28 S 120-225.  Two passes: H13-22 S>=150 V>=135, then the shield pass H19-29 S>=120 V>=200.
Skill tokens (魂灵之影) have neither ring nor arrowhead.  A frame votes for facing only when it is CLEAN: normal view,
no panel, no lifted card, an operators_det box >= 0.35 on the tile, grass < 0.25, flash < 0.25 and the marker zone
clear of the HUD / bar.  facing.py turns a unit's clean frames into a decision.
"""
import os
import sys
import time

SKILL_SCRIPTS = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../recognition/scripts"))
if SKILL_SCRIPTS not in sys.path:
    sys.path.insert(0, SKILL_SCRIPTS)

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import arkbattle as ab  # noqa: E402  (read-only: tile_xy / find_stage / field_boxes / box_tile / facing_cls / bar_cards)

STRICT = ((13, 150, 135), (22, 255, 255))     # the arrowhead's own orange (V down to ~140 in dim / fogged scenes)
SHIELD = ((19, 120, 200), (29, 255, 255))     # tinted by a yellow shield bubble (V>=200: the bubble itself is dimmer)
GREEN = ((35, 70, 50), (90, 255, 255))        # grass blades
DIR4 = ("右", "下", "左", "上")                 # MAA deploy_direction_cls class order
WEAK, STRONG = 0.15, 0.35
# screen parts that cover the field (1280x720): settings, kill/life counter, speed/pause, cost, 剩余可放置角色
HUD_RECTS = ((0, 0, 95, 95), (440, 0, 845, 60), (1040, 0, 1280, 100), (1150, 485, 1280, 545), (1050, 545, 1280, 582))

_MAPS = {}
_BG = {}


def stage_map(stage):
    if stage not in _MAPS:
        _MAPS[stage] = ab.find_stage(stage)
    return _MAPS[stage]


def read(path):
    f = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if f is not None and f.shape[:2] != (720, 1280):
        f = cv2.resize(f, (1280, 720), interpolation=cv2.INTER_AREA)
    return f


def deployable(m):
    H, W = m["h"], m["w"]
    return [(r, c) for r in range(H) for c in range(W) if m["grid"][H - 1 - r][c] in "近高"]


def tile_geom(m, r, c):
    """normal-view centre and the local tile width (px) of tile r,c.  The width is measured between the
    neighbours projected at THIS tile's height (v2.0 used their own heights: a high tile between ground tiles came
    out ~7% narrow, 取景胜地 4,2 86 px instead of 93, and its arrowheads fell outside the windows)."""
    x, y = ab.tile_xy(m, r, c)
    H, W = m["h"], m["w"]
    i = H - 1 - r
    c0, c1 = max(0, c - 1), min(W - 1, c + 1)
    if 0 <= i < H and 0 <= c < W and (m["high"][i][c0] != m["high"][i][c] or m["high"][i][c1] != m["high"][i][c]):
        high = [list(row) for row in m["high"]]
        high[i][c0] = high[i][c1] = m["high"][i][c]
        m = dict(m, high=high)                       # a copy: same-height neighbours (the stage map is untouched)
    tw = (ab.tile_xy(m, r, c1)[0] - ab.tile_xy(m, r, c0)[0]) / max(1, c1 - c0)
    return int(round(x)), int(round(y)), float(tw)


def _arrowheads(mask, cx, cy, tw):
    """-> {dir: largest area} of components shaped and placed like an L/R/D arrowhead"""
    best = {"左": 0, "右": 0, "下": 0}
    n, _, st, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    for i in range(1, n):
        bx, by, bw, bh, a = (int(v) for v in st[i])
        if a < 0.006 * tw * tw or bh <= 6:                 # specks; SP-bar segments are <= 6-7 px tall
            continue
        lft, rgt, top, bot = (bx - cx) / tw, (bx + bw - cx) / tw, (by - cy) / tw, (by + bh - cy) / tw
        mx, my = (lft + rgt) / 2, (top + bot) / 2
        if bh >= 0.9 * bw and -0.14 <= my <= 0.14 and 0.12 <= bh / tw <= 0.65:
            if -0.52 <= lft <= -0.36 and rgt <= -0.08:
                best["左"] = max(best["左"], a)
            elif 0.36 <= rgt <= 0.52 and lft >= 0.08:
                best["右"] = max(best["右"], a)
        if bw >= 1.3 * bh and abs(mx) <= 0.12 and 0.28 <= bot <= 0.47 and top >= 0.10 and 0.22 <= bw / tw <= 0.70:
            best["下"] = max(best["下"], a)
    return best


def ring_bottom(hsv, cx, cy, tw):
    """share of the bottom arc (55..125 deg) where a thin bright low-saturation ridge follows the ring ellipse"""
    V, S = hsv[..., 2].astype(int), hsv[..., 1].astype(int)
    h, w = V.shape
    rx, ry = 0.34 * tw, 0.24 * tw
    hits = n = 0
    for a in range(55, 126, 5):
        ct, sn = np.cos(np.deg2rad(a)), np.sin(np.deg2rad(a))
        ok = False
        for k in np.linspace(-0.25, 0.25, 11):
            px, py = int(round(cx + rx * (1 + k) * ct)), int(round(cy + ry * (1 + k) * sn))
            qx, qy = int(round(cx + rx * (1 + k + 0.22) * ct)), int(round(cy + ry * (1 + k + 0.22) * sn))
            ux, uy = int(round(cx + rx * (1 + k - 0.22) * ct)), int(round(cy + ry * (1 + k - 0.22) * sn))
            if not all(0 <= vx < w and 0 <= vy < h for vx, vy in ((px, py), (qx, qy), (ux, uy))):
                continue
            if S[py, px] <= 90 and V[py, px] - max(V[qy, qx], V[uy, ux]) >= 15:
                ok = True
                break
        n += 1
        hits += ok
    return hits / max(1, n)


def under_hud(x, y, tw, bar_x0=None):
    """the marker zone of a tile overlaps a HUD element or the deploy bar"""
    zx0, zx1, zy0, zy1 = x - 0.6 * tw, x + 0.6 * tw, y - 0.15 * tw, y + 0.5 * tw
    rects = list(HUD_RECTS)
    if bar_x0 is not None:
        rects.append((bar_x0, 580, 1280, 720))
    return any(zx0 < r[2] and zx1 > r[0] and zy0 < r[3] and zy1 > r[1] for r in rects)


def marker(frame, x, y, tw, dbg=None):
    """one tile's direction marker in one frame: arrowhead areas + the cleanliness of its zone"""
    R = int(0.6 * tw) + 4
    x0, y0 = max(0, x - R), max(0, y - R)
    crop = frame[y0:y + R, x0:x + R]
    if crop.size == 0:
        return {"dir": "?", "why": "off-screen"}
    cx, cy = x - x0, y - y0
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    strict = cv2.inRange(hsv, *STRICT)
    best = _arrowheads(strict, cx, cy, tw)
    if max(best.values()) == 0:
        # an arrowhead cut into pieces by thin effect lines (取景胜地 4,2: 维什戴尔's S3 rays): close 2-px gaps
        best = _arrowheads(cv2.morphologyEx(strict, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8)), cx, cy, tw)
    tint = ""
    if max(best.values()) == 0:
        best = _arrowheads(cv2.inRange(hsv, *SHIELD), cx, cy, tw)
        tint = "shield" if max(best.values()) else ""
    yy, xx = np.mgrid[0:crop.shape[0], 0:crop.shape[1]]
    ex, ey = (xx - cx) / (0.42 * tw), (yy - cy) / (0.30 * tw)
    zone = (np.hypot(ex, ey) >= 0.55) & (np.hypot(ex, ey) <= 1.25) & (yy >= cy - 0.1 * tw)
    green = float((cv2.inRange(hsv, *GREEN)[zone] > 0).mean()) if zone.any() else 0.0
    flash = float(((hsv[..., 1] <= 40) & (hsv[..., 2] >= 245))[zone].mean()) if zone.any() else 0.0
    ring = ring_bottom(hsv, cx, cy, tw)
    top = max(best, key=best.get)
    second = sorted(best.values())[-2]
    if best[top] and best[top] >= 2 * max(1, second):
        d, why = top, "arrowhead" + ("(" + tint + ")" if tint else "")
    elif green >= 0.25:
        d, why = "?", "grass over the marker zone"
    elif flash >= 0.25:
        d, why = "?", "flash over the marker zone"
    else:
        d, why = "上?", "no L/R/D arrowhead in a clean marker zone (one UP vote)"
    out = {"dir": d, "why": why, "L": best["左"], "R": best["右"], "D": best["下"], "ring": round(ring, 2),
           "green": round(green, 2), "flash": round(flash, 2), "xy": [x, y], "tw": round(tw, 1)}
    if dbg is not None:
        vis = crop.copy()
        vis[strict > 0] = (255, 0, 255)
        cv2.ellipse(vis, (cx, cy), (int(0.34 * tw), int(0.24 * tw)), 0, 0, 360, (0, 255, 0), 1)
        for dx, dy in ((-0.44, 0), (0.44, 0), (0, 0.40)):
            cv2.drawMarker(vis, (int(cx + dx * tw), int(cy + dy * tw)), (0, 255, 255), cv2.MARKER_CROSS, 6, 1)
        cv2.putText(vis, {"左": "L", "右": "R", "下": "D", "上?": "U?", "?": "?"}[d], (2, 12), 0, 0.45, (0, 255, 255), 1)
        dbg.append(cv2.resize(np.hstack([crop, vis]), None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST))
    return out


def maa_probs(frame, x, y):
    p = ab.facing_cls(frame, x, y)
    return None if p is None else [round(float(v), 3) for v in p]


def bar_state(frame):
    """(raised, panel, leftmost card x) from the bar-card templates"""
    junk = []
    try:
        cards = ab.bar_cards(frame, junk=junk)
    except Exception:  # noqa: BLE001 - templates missing: unknown bar
        return False, False, None
    raised = any(c["iy"] <= 590 for c in cards)
    x0 = min((c["ix"] for c in cards), default=None)
    return raised, bool(junk), (x0 - 20 if x0 is not None else None)


def left_panel(frame):
    """the unit / card info panel on the left is open (a unit or a lifted card selected): its HP gauge is a light-blue
    bar running from the screen's left edge at y 270-400 (a field HP bar is <= 110 px and never starts at x 0).
    The bar-icon test (bar_state) misses it; with a unit panel the camera is zoomed and every tile position is off
    (永无安宁 run 7 22:35:58 凛御银灰's panel read as a normal view).  Over 263 frames the run is 0 or >= 160 px."""
    hsv = cv2.cvtColor(frame[270:400, 0:160], cv2.COLOR_BGR2HSV)
    blue = cv2.inRange(hsv, (92, 70, 120), (112, 255, 255)) > 0
    for row in blue:
        if not row[:6].any():
            continue
        run, gap = 0, 0
        for x in range(row.shape[0]):
            if row[x]:
                run, gap = x + 1, 0
            else:
                gap += 1
                if gap > 3:
                    break
        if run >= 100:
            return True
    return False


def tile_diff(frame, bg, m, tiles):
    """mean absolute grey difference of the unit-body patch above each tile vs the battle-start frame"""
    if bg is None:
        return {}
    g1 = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY).astype(np.int16)
    g0 = cv2.cvtColor(bg, cv2.COLOR_BGR2GRAY).astype(np.int16)
    out = {}
    for r, c in tiles:
        x, y, tw = tile_geom(m, r, c)
        x0, x1 = int(x - 0.25 * tw), int(x + 0.25 * tw)
        y0, y1 = int(y - 0.75 * tw), int(y + 0.05 * tw)
        if x0 < 0 or y0 < 0 or x1 > 1280 or y1 > 720:
            continue
        d = float(np.abs(g1[y0:y1, x0:x1] - g0[y0:y1, x0:x1]).mean())
        if d >= 12:
            out["%d,%d" % (r, c)] = round(d, 1)
    return out


def _overlap(a, b):
    """area of the intersection of two (x0, y0, x1, y1) rectangles"""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


OCCLUDED = 0.3                   # a frame whose marker core is covered this much does not vote "no arrowhead"
                                 # (UP frames of 取景胜地 2,2 / 急不可耐 2,5: <= 0.22; 永无安宁 6,7 / 7,7: 0.76-1.0)


def occlusion(m, t, units):
    """how much of tile t's marker core (ring + L/R/D arrowheads: x +-0.45 tw, y -0.2..+0.3 tw) another unit
    covers: its HP/SP bars (= its operators_det box) -> the covered share; or its body, when it stands in front of t
    less than 0.65 tw lower on the screen (a high tile right in front of a low one) -> 1.0.  Rows are normally
    0.8-1.2 tw apart and the marker stays visible (木本玉米 4,6 behind a token: arrowheads seen).  Run 7 永无安宁
    (tw ~66): 7,7 sits 0.52 tw behind the high 6,7 and 7,7's bars cross 6,7's ring; neither marker was visible in 50 /
    31 frames and MAA's model said 左 for both (truth 下 / 右).  units: [(tile, box)] of this frame's boxes."""
    x, y, tw = tile_geom(m, *t)
    zone = (x - 0.45 * tw, y - 0.2 * tw, x + 0.45 * tw, y + 0.3 * tw)
    area = (zone[2] - zone[0]) * (zone[3] - zone[1])
    occ = 0.0
    for tu, b in units:
        if tuple(tu) == tuple(t):
            continue
        bar = (b[0] - b[2] / 2.0, b[1] - b[3] / 2.0, b[0] + b[2] / 2.0, b[1] + b[3] / 2.0)
        occ = max(occ, _overlap(zone, bar) / area)
        xu, yu, twu = tile_geom(m, *tu)
        if y < yu < y + 0.65 * tw and abs(xu - x) < 0.6 * tw:
            occ = 1.0
    return round(occ, 2)


def analyze(frame, stage, tiles=None, bg=None, maa=True):
    """see the module docstring.  tiles: extra tiles to read even without a box (e.g. the units the tracker
    holds); bg: the battle-start frame (BGR) for `changed`."""
    t0 = time.perf_counter()
    m = stage_map(stage)
    if m is None:
        return {"error": "unknown stage %s" % stage}
    boxes = ab.field_boxes(frame, thr=WEAK) or []
    nv = [ab.box_tile(m, b) for b in boxes]
    sv = [ab.box_tile(m, b, True) for b in boxes]
    view = "side" if sum(map(bool, sv)) > sum(map(bool, nv)) else "normal"
    raised, panel, bar_x0 = bar_state(frame)
    info_panel = left_panel(frame)
    panel = panel or info_panel
    out = {"view": view, "raised": raised, "panel": panel, "info_panel": info_panel, "boxes": [], "tiles": {}}
    best = {}
    for b, t in zip(boxes, nv if view == "normal" else sv):
        if t:
            out["boxes"].append([t[0], t[1], round(float(b[4]), 2)])
            best[t] = max(best.get(t, 0.0), float(b[4]))
    want = set(best) | {tuple(t) for t in (tiles or [])}
    if view == "normal":
        units = [(t, b) for b, t in zip(boxes, nv) if t and float(b[4]) >= STRONG]
        for t in sorted(want):
            x, y, tw = tile_geom(m, *t)
            if not (0 <= x < 1280 and 0 <= y < 720):
                continue
            mk = marker(frame, x, y, tw)
            hud = under_hud(x, y, tw, bar_x0)
            box = round(best.get(t, 0.0), 2)
            clean = (not raised and not panel and box >= STRONG and mk.get("green", 1) < 0.25
                     and mk.get("flash", 1) < 0.25 and not hud)
            occ = occlusion(m, t, units)
            # an arrowhead may vote through grass / a flash (they hide markers, they never draw an orange chevron:
            # labeled frames 7/7 right; 永无安宁 run 7 予愿安洁莉娜 6,9 showed her 下 in 8 grassy frames)
            arrow_ok = not raised and not panel and box >= STRONG and not hud
            rec = {"box": box, "arrow": mk["dir"] if mk["dir"] in ("左", "右", "下") else None,
                   "L": mk.get("L"), "R": mk.get("R"), "D": mk.get("D"), "ring": mk.get("ring"),
                   "green": mk.get("green"), "flash": mk.get("flash"), "hud": hud, "clean": clean,
                   "arrow_ok": arrow_ok, "occluded": occ, "why": mk.get("why")}
            if maa and box >= WEAK and not rec["arrow"]:
                rec["maa"] = maa_probs(frame, x, y)
            out["tiles"]["%d,%d" % t] = rec
        if bg is not None:
            out["changed"] = tile_diff(frame, bg, m, deployable(m))
    out["ms"] = round(1000 * (time.perf_counter() - t0))
    return out


def analyze_file(path, stage, tiles=None, bg_path=None, maa=True):
    f = read(path)
    if f is None:
        return {"error": "cannot read %s" % path}
    bg = None
    if bg_path:
        if bg_path not in _BG:
            _BG.clear()
            _BG[bg_path] = read(bg_path)
        bg = _BG[bg_path]
    return analyze(f, stage, tiles, bg, maa)

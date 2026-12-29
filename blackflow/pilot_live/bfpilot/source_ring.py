"""Read the animated tendrils on a 理想源 when fog edges are ambiguous."""
from __future__ import annotations

import re
import time
from collections import Counter
from pathlib import Path

from bfpilot import types as T


def strength(image, x, y):
    import cv2
    import numpy as np
    if not (65 < x < 1205 and 145 < y < 550) or (x > 900 and y < 240):
        return 0
    a = image[y-56:y+57, x-56:x+57].astype("float32")
    _, green, red = cv2.split(a)
    grey = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    v, u = np.mgrid[-56:57, -56:57]
    d = np.hypot(u, v)
    # Exclude the icon, edges, label, and the horizontal/vertical paths.
    ring = (d > 32) & (d < 52) & ((v < -12) | (v > 32)) & (abs(u) > 7)
    light = (grey - cv2.GaussianBlur(grey, (0, 0), 4) > 6) & (red > green-4) & (grey < 105)
    counts = [int(np.count_nonzero(ring & light & (u*i > 0) & (v*j > 0)))
              for i in (1, -1) for j in (1, -1)]
    return sum(min(30, n) for n in counts) if sorted(counts)[1] >= 4 else 0


def match(frames, nodes):
    votes = Counter()
    seen = set()
    for img in frames:
        if img is None or img.shape != (720, 1280, 3):
            return None
        marks = sorted(((strength(img, *n.xy), n.rel) for n in nodes), reverse=True)
        if not marks or marks[0][0] < 36 or (len(marks) > 1 and marks[1][0] >= marks[0][0]/2):
            continue
        # Repeated cached frames do not constitute a second observation.
        x, y = next(n.xy for n in nodes if n.rel == marks[0][1])
        key = img[y-50:y+51, x-50:x+51].tobytes()
        if key not in seen:
            seen.add(key)
            votes[marks[0][1]] += 1
    return next(iter(votes)) if len(votes) == 1 and sum(votes.values()) >= 2 else None


def _shots(client):
    import cv2
    import numpy as np
    for i in range(5):
        if i:
            time.sleep(0.23)
        result = client.post("shot", timeout=8)
        found = re.search(r"shot\s+(.+?\.(?:jpg|png))(?=\s|$)", result)
        if not found:
            return
        path = Path(found[1]).resolve()
        if path.parent != (Path.home()/".arkfast"/"shots").resolve():
            return
        yield cv2.imdecode(np.fromfile(path, np.uint8), 1)


def verify(client, state, view):
    floor = state.floor
    if (view.selected or view.move_panel or view.panel_covers_map or view.marker_missing
            or view.zoomed or view.zoom_incomplete or view.spacing_px != 101
            or not view.template_me or view.template_fit != "吻合" or view.offscreen_count != 0
            or not isinstance(state.difficulty, int) or view.utopia_outline
            or not state.flags.get(f"utopia_present_f{floor}")
            or state.flags.get(f"utopia_cleared_f{floor}")):
        return
    candidates = [n for n in view.nodes if n.kind in (T.NodeKind.EMERGENCY, T.NodeKind.UNKNOWN_OMINOUS)
                  and n.source == "view" and n.xy]
    if not candidates:
        return
    rel = match(_shots(client), candidates)
    if rel is None:
        return
    x, y = (a+b for a, b in zip(view.template_me, rel))
    radius = 3 if state.difficulty >= 12 else 2
    for cell in state.flags.get(f"utopia_range_f{floor}") or ():
        i, j = T.key_cell(cell)
        if abs(i-x)+abs(j-y) > radius:
            return
    sources = state.flags.get(f"utopia_source_f{floor}")
    if sources and set(sources) != {T.cell_key((x, y))}:
        return
    view.utopia_outline = (*rel, radius)
    return f"多帧核对理想源触须 ({x},{y})，难度{state.difficulty}，半径{radius}"

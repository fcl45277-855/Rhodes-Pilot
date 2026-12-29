"""Read-only scene evidence for the agent. Never runs a task from the MAA database."""
from __future__ import annotations

from collections import defaultdict
import unicodedata


def _normal(text):
    return unicodedata.normalize("NFKC", text).replace(" ", "").casefold()


def maa_matches(page, nodes, limit=20):
    """Label exact, confident text inside an installed MAA OCR task's own ROI.

    Including every substring match makes labels like ‘开始’ look actionable on
    dozens of unrelated screens. Keep ambiguous matches grouped by observation.
    """
    seen = defaultdict(list)
    for t in page.texts:
        if not t.low_conf and len(t.t.strip()) >= 2:
            seen[_normal(t.t)].append(t)
    if nodes is None or not seen:
        return []
    matched = defaultdict(set)
    for name in nodes.tasks:
        node = nodes.get(name)
        if not node or node.get("algorithm") != "OcrDetect":
            continue
        roi = node.get("roi")
        labels = node.get("text")
        if not (isinstance(labels, list) and isinstance(roi, list) and len(roi) == 4
                and all(isinstance(n, int) for n in roi)):
            continue
        x, y, w, h = roi
        if w <= 0 or h <= 0 or (w >= 1280 and h >= 720):
            continue
        for label in labels:
            if not isinstance(label, str):
                continue
            for t in seen.get(_normal(label), ()):
                if x <= t.x < x + w and y <= t.y < y + h:
                    matched[t.t, t.x, t.y].add((w*h, name))
    return [dict(text=t, xy=[x, y], nodes=[n for _, n in sorted(hits)[:3]])
            for (t, x, y), hits in sorted(matched.items(), key=lambda it: min(it[1]))[:limit]]


def describe(page, nav, nodes=None):
    """Use the same classifier as navigation, even on a previously unseen page."""
    rn = nav.RN
    route = nav.classify(page)
    block = nav.navigation_guard(page)
    if nav.active_battle(page):
        block = "battle"
    hidden = block == "account" or page.scene == "login"
    reliable = [t for t in page.texts if not t.low_conf]
    known = page.kind.value != "unknown" or page.scene not in ("", "unknown") or route == "theme_list"
    if route == "theme_list":
        surface = "integrated_themes"
    elif page.kind.value == "formation" and route == "dismiss":
        surface = "stage_formation"
    elif page.kind.value == "formation" and any(s.startswith("肉鸽编队") for s in page.info):
        surface = "rogue_formation"
    else:
        surface = page.kind.value if page.kind.value != "unknown" else page.scene
    hint = "wait"
    if block:
        hint = "player"
    elif route == "blackflow_main":
        hint = "arrived"
    elif route == "takeover":
        hint = "in_run_or_settlement"
    elif route == "terminal":
        target = rn.terminal_target(page)
        if target and not rn.vet_nav(rn.terminal_command(page)[0], page, route):
            hint = {"card": "open_integrated_strategies", "tab": "long_term_tab",
                    "icon": "long_term_maa_icon"}[target[0]]
    elif route == "login":
        hint = "start_title" if nav.title_start(page) else "player"
    elif route == "outside":
        hint = "terminal"
    elif route == "theme_list":
        hint = "verify_theme_card" if rn.PF.blackflow_card(page) else "search_themes"
    elif route == "other_main" and page.widgets.get("back"):
        hint = "theme_list"
    elif route in ("dismiss", "unknown", "transition"):
        xy = nav.return_target(page)
        if xy and not nav._vet(f"tap {xy[0]},{xy[1]}; ready 3", page, "return_page"):
            hint = "dismiss"
    return dict(read_only=True, scene=page.scene, surface=surface, known=known,
                navigation=dict(state=route, next=hint, blocked_by=block),
                widgets={} if hidden else page.widgets,
                maa_ocr=[] if hidden else maa_matches(page, nodes),
                info=[] if hidden else [line[:320] for line in page.info[:12]],
                text=[] if hidden else [[t.t[:100], t.x, t.y] for t in reliable[:120]],
                low_confidence=sum(t.low_conf for t in page.texts), login_redacted=hidden)

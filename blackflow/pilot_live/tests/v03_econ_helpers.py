"""Helpers for the v0.3 economy tests (implementer C: policy_shop / policy_loot / policy_ops per squad profile).

No tests in here.  `profile_pd(name)` applies a profile's overlay the way the profile files describe it
(overlay.merge_rules: dict → recursive merge, list / scalar → replace, 'key+' → append, null → delete) to a COPY of
policy_data.json, so these tests do not depend on the CC-01 loader (another implementer's module).
"""
from __future__ import annotations

import copy
import json
import os
import sys

PILOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PILOT not in sys.path:
    sys.path.insert(0, PILOT)

from bfpilot import types as T  # noqa: E402
from bfpilot.types import Page, PageKind, ShopItem, ShopPage  # noqa: E402

SPECS = os.path.join(PILOT, "specs")
_BASE = None


def base_pd() -> dict:
    global _BASE
    if _BASE is None:
        with open(T.POLICY_DATA_PATH, encoding="utf-8") as f:
            _BASE = json.load(f)
    return _BASE


def profile(name: str) -> dict:
    with open(os.path.join(SPECS, f"squad_profile_{name}.json"), encoding="utf-8") as f:
        return json.load(f)


def _merge(dst: dict, key: str, val):
    if key.endswith("+"):
        k = key[:-1]
        cur = dst.get(k)
        dst[k] = (list(cur) if isinstance(cur, list) else []) + (list(val) if isinstance(val, list) else [val])
        return
    if val is None:
        dst.pop(key, None)
        return
    if isinstance(val, dict) and isinstance(dst.get(key), dict):
        for k2, v2 in val.items():
            _merge(dst[key], k2, v2)
        return
    dst[key] = copy.deepcopy(val)


def _set_dotted(raw: dict, dotted: str, val):
    parts = dotted.split(".")
    cur = raw
    for p in parts[:-1]:
        if not isinstance(cur.get(p), dict):
            cur[p] = {}
        cur = cur[p]
    _merge(cur, parts[-1], val)


def profile_pd(name: str) -> dict:
    """policy_data with the profile's policy_overrides + floors node values merged in (CC-01 semantics)."""
    raw = copy.deepcopy(base_pd())
    prof = profile(name)
    for dotted, val in (prof.get("policy_overrides") or {}).items():
        _set_dotted(raw, dotted, val)
    for n, fl in (prof.get("floors") or {}).items():
        if isinstance(fl, dict) and isinstance(fl.get("node_value_overrides"), dict):
            _set_dotted(raw, f"node_value.{n}", fl["node_value_overrides"])
    return raw


def op(name, promoted=None, hired=False):
    return T.OperatorEntry(name=name, promoted=promoted, hired=hired)


def parts(*names):
    return [T.PartEntry(name=n) for n in names]


def ctx(pd=None, *, squad_name=None, floor=None, ingots=None, squad=(), parts_=(), relics=(), flags=None,
        counters=None, pending=None, ending="I", box=(None, None), difficulty=None, vars=None, hope=None):
    st = T.RunState(run_id="v03", mode="fixture", floor=floor, ingots=ingots, squad_name=squad_name,
                    target_ending=ending, flags=dict(flags or {}), counters=dict(counters or {}), pending=pending,
                    relics=list(relics), difficulty=difficulty, hope=hope)
    st.squad = [e if isinstance(e, T.OperatorEntry) else T.OperatorEntry(name=e) for e in squad]
    st.parts = [p if isinstance(p, T.PartEntry) else T.PartEntry(name=p) for p in parts_]
    st.box_count, st.box_cap = box
    return T.Ctx(state=st, config=T.PilotConfig(), pd=pd if pd is not None else base_pd(), kb=None,
                 vars=dict(vars or {}))


def shop_page(kind="secret", items=(), sells=(), tab="buy", ingots=20, floor=2, name=None, refresh_cost=None,
              refresh=True, next_row=()):
    """items: (name, price) on the buy shelf; sells: (name, price) on the sell tab."""
    name = name or ("诡意行商" if kind == "strange" else "秘境行商·机械师的园圃")
    its = []
    x = 300
    if tab == "buy":
        for n, p in items:
            its.append(ShopItem(name=n, price=p, xy=(x, 250)))
            x += 120
    else:
        for n, p in sells:
            its.append(ShopItem(name=n, price=p, sell=True, xy=(x, 250)))
            x += 120
    sp = ShopPage(name=name, kind=kind, tab=tab, ingots=ingots, items=its, next_row=list(next_row),
                  refresh_cost=refresh_cost, refresh_xy=(1100, 600) if refresh else None, sell_tab_xy=(80, 300),
                  buy_tab_xy=(80, 200), leave_xy=(1200, 40))
    hud = T.Hud(floor=floor, ingots=ingots)
    return Page(kind=PageKind.SHOP, payload=sp, hud=hud)


def visit(page, floor, **extra):
    from bfpilot import policy_loot as L
    v = {"key": f"{floor}|{L.key(page.payload.name)}", "sell_checked": True, "seeds_done": True, "rows_scrolled": False,
         "refreshes": 0, "bought": [], "sold": [], "fodder_bought": [], "filler": None, "fodder_resold": False}
    v.update(extra)
    return v

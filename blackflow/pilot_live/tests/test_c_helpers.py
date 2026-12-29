"""Test helpers for implementer C (policy_events / policy_nodes).  No tests in here.

Pages come from parse.classify over the captured fixtures when parse.py is importable; otherwise the tests
that need fixture pages are skipped and the hand-built pages below are used.
"""
from __future__ import annotations

import json
import os
import sys

PILOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PILOT not in sys.path:
    sys.path.insert(0, PILOT)

from bfpilot import types as T  # noqa: E402
from bfpilot.types import (Action, ActKind, EventOption, EventPage, Hud, MapNode, MapView, Page,  # noqa: E402
                           PageKind, PilotConfig, RunState, Safety)

FIX = os.path.join(PILOT, "fixtures")

with open(T.POLICY_DATA_PATH, encoding="utf-8") as _f:
    PD_RAW = json.load(_f)


def policy_data():
    """policy_common.PolicyData when E's module exists, else the raw dict (policies accept both)."""
    try:
        from bfpilot import policy_common
        return policy_common.PolicyData(T.POLICY_DATA_PATH)
    except Exception:
        return PD_RAW


def have_parse() -> bool:
    try:
        from bfpilot import parse, arkclient  # noqa: F401
        return hasattr(parse, "classify") and hasattr(arkclient, "FixtureArk")
    except Exception:
        return False


def fixture_page(name: str) -> Page:
    from bfpilot import arkclient, parse
    fa = arkclient.FixtureArk.from_file(os.path.join(FIX, name + ".txt"))
    return parse.classify(fa.observe())


def ctx(state: RunState | None = None, config: PilotConfig | None = None, vars: dict | None = None,
        kb=None) -> T.Ctx:
    return T.Ctx(state=state or RunState(), config=config or PilotConfig(), pd=policy_data(), kb=kb,
                 step=10, vars=dict(vars or {}))


def event_page(title: str, options: list[tuple[str, str]], *, selected: int | None = None,
               confirm_xy=None, description: str = "", ys: list[int] | None = None,
               hud: Hud | None = None) -> Page:
    """Hand-built EventPage + EVENT_OPTION actions (no parse needed)."""
    ys = ys or [157 + 165 * i for i in range(len(options))]
    opts = []
    for i, (t, eff) in enumerate(options):
        opts.append(EventOption(index=i + 1, title=t, effect=eff, raw=f"{t}({eff})", xy=(930, ys[i]),
                                selected=(selected == i)))
    ev = EventPage(title=title, options=opts, confirm_xy=confirm_xy, description=description,
                   maybe_more_below=bool(opts) and opts[-1].xy[1] >= 480)
    actions = [Action(kind=ActKind.EVENT_OPTION, label=f"选 {o.title}", target=o.title, xy=o.xy,
                      script=f"tap {o.xy[0]},{o.xy[1]}; wait 确定这么做 3") for o in opts]
    if confirm_xy is not None:
        actions.append(Action(kind=ActKind.EVENT_CONFIRM, label="确认", target="确定这么做", xy=confirm_xy,
                              script=f"tap {confirm_xy[0]},{confirm_xy[1]}; ready 8",
                              safety=Safety.OK if confirm_xy[1] <= 620 else Safety.FORBIDDEN))
    return Page(kind=PageKind.EVENT, scene="rogue_run", hud=hud or Hud(), payload=ev, actions=actions)


def map_page(view: MapView, hud: Hud | None = None, actions: list[Action] | None = None) -> Page:
    return Page(kind=PageKind.MAP, scene="rogue_run", hud=hud or Hud(), payload=view, actions=actions or [])


def small_map(*, zoomed: bool = False, extra_nodes: list[MapNode] | None = None) -> MapView:
    """A 4-column, 2-row visible lattice; player at rel (0,0) = screen (300,400), spacing 101.

        行0   ★我 ─ ○ ─ 不期而遇 ─ 险路尽头
              │
        行↓1  作战
    """
    from bfpilot.types import GridMap, NodeKind as K
    cells = {(0, 0): "★我", (1, 0): "○", (2, 0): "不期而遇", (3, 0): "险路尽头", (0, 1): "作战"}
    edges = {T.sorted_edge((0, 0), (1, 0)), T.sorted_edge((1, 0), (2, 0)), T.sorted_edge((2, 0), (3, 0)),
             T.sorted_edge((0, 0), (0, 1))}
    grid = GridMap(cells=cells, edges=edges, cols=(0, 3), rows=(0, 1))
    nodes = [MapNode(rel=(2, 0), label="不期而遇", kind=K.ENCOUNTER, xy=(502, 400), steps=2, route="→→"),
             MapNode(rel=(3, 0), label="险路尽头", kind=K.DEAD_END, xy=(603, 400), steps=3, route="→→→"),
             MapNode(rel=(0, 1), label="作战", kind=K.BATTLE, xy=(300, 501), steps=1, route="↓")]
    nodes += extra_nodes or []
    return MapView(player_xy=(300, 400), spacing_px=101, zoomed=zoomed, grid=grid, nodes=nodes)

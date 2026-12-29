"""Shared builders for the F tests (no TestCase in here).  Hand-built pages: no parse.py dependency."""
import os
import sys
import time

PILOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PILOT not in sys.path:
    sys.path.insert(0, PILOT)

from bfpilot import types as T                      # noqa: E402
from bfpilot.types import (ActKind, Action, ArkFail, ArkResult, Ctx, Decision, DecisionKind, Hud,  # noqa: E402
                           Observation, Page, PageKind, PilotConfig, RunState, Safety, SeeDump)


def act(kind, label, xy=None, script=None, target="", safety=Safety.OK, guards=None, cost=None, rule="", meta=None):
    if script is None and xy is not None:
        script = f"tap {xy[0]},{xy[1]}"
    return Action(kind=kind, label=label, target=target or label, xy=xy, script=script or "",
                  guards=list(guards or []), cost=dict(cost or {}), safety=safety, rule=rule, meta=dict(meta or {}))


def page(kind, payload=None, actions=None, hud=None, sig=None, info=None, widgets=None, scene="rogue_run"):
    p = Page(kind=kind, scene=scene, hud=hud, payload=payload, actions=list(actions or []), info=list(info or []),
             widgets=dict(widgets or {}))
    p.signature = sig or f"{kind.value}|{id(p)}"
    return p


def ctx(state=None, config=None, pd=None):
    return Ctx(state=state or RunState(mode="fixture"), config=config or PilotConfig(), pd=pd, kb=None)


def decide_act(a):
    return Decision(kind=DecisionKind.ACT, action=a, reason="test", cites=["TEST"])


# ---------------------------------------------------------------- typical pages
def map_page(selected=None, move_panel=None, hud=None, nodes=None, actions=None, sig=None):
    mv = T.MapView(player_xy=(640, 400), spacing_px=101, selected=selected, move_panel=move_panel,
                   nodes=list(nodes or []))
    return page(PageKind.MAP, mv, actions or [], hud=hud or Hud(floor=3, ap=5, ingots=10), sig=sig)


def settlement_selected():
    return T.SelectedNode(kind_text="“居民”据点", name="败叶", go_label="步行前往", go_cost=1, go_xy=(1100, 560))


def formation_page():
    fp = T.FormationPage(count=2, cap=7, members=[T.Member("维什戴尔", xy=(281, 214)), T.Member("机械师", xy=(275, 339))],
                         start_xy=(1080, 667))
    acts = [act(ActKind.MEMBER, "点成员 维什戴尔", (281, 214), target="维什戴尔"),
            act(ActKind.MEMBER, "点成员 机械师", (275, 339), target="机械师"),
            act(ActKind.BATTLE_START, "开始行动", (1080, 667), target="开始行动", safety=Safety.FORBIDDEN, rule="H-04")]
    return page(PageKind.FORMATION, fp, acts, scene="formation", sig="formation|2")


def event_page(confirm_y=523, options=None):
    opts = options or [T.EventOption(1, "上去帮个小忙", xy=(1000, 300), selected=True),
                       T.EventOption(2, "离开", xy=(1000, 420))]
    ev = T.EventPage(title="沉重的契约", options=opts, confirm_xy=(1185, confirm_y))
    acts = [act(ActKind.EVENT_OPTION, o.title, o.xy, target=o.title) for o in opts]
    acts.append(act(ActKind.EVENT_CONFIRM, "确认选项", (1185, confirm_y), target="确定这么做", guards=["确定这么做"],
                    safety=Safety.OK if confirm_y <= 620 else Safety.FORBIDDEN, rule="" if confirm_y <= 620 else "H-10"))
    return page(PageKind.EVENT, ev, acts, sig=f"event|{confirm_y}")


def trivial_page(kind=T.TrivialKind.EVENT_RESULT, script="tap 640,600; ready 8", **kw):
    tp = T.TrivialPage(kind=kind, text=kw.pop("text", "事件引子/结果页"), script=script, **kw)
    return page(PageKind.TRIVIAL, tp, [act(ActKind.CONTINUE, f"继续({kind.value})", script=script)],
                sig=f"trivial|{kind.value}|{tp.text}")


def unknown_page(sig="unknown|x"):
    return page(PageKind.UNKNOWN, T.TextPage(lines=["???"]), [], sig=sig, scene="unknown")


# ---------------------------------------------------------------- fake ark
class FakeArk:
    """Pages served in order; run() records the script and advances (unless told otherwise)."""

    def __init__(self, pages, results=None, advance=True):
        self.pages = list(pages)
        self.i = 0
        self.sent = []
        self.results = list(results or [])
        self.advance = advance
        self.port = 0

    def observe(self):
        p = self.pages[min(self.i, len(self.pages) - 1)]
        return Observation(see=SeeDump(scene=p.scene, raw=f"# fake page {p.kind.value}"), source="fixture",
                           t=time.time())

    def classify(self, obs):
        return self.pages[min(self.i, len(self.pages) - 1)]

    def run(self, script, timeout=None):
        self.sent.append(script)
        r = self.results.pop(0) if self.results else ArkResult(script=script, port=0, text="ok", ok=True)
        r.script = script
        if r.ok and self.advance and self.i < len(self.pages) - 1:
            self.i += 1
        return r


def fail_result(step, total, cmd="expect 步行前往", reason="not found"):
    return ArkResult(script="", port=0, text=f"FAIL {step}/{total} `{cmd}`: {reason}", ok=False,
                     fail=ArkFail(step=step, total=total, command=cmd, reason=reason))

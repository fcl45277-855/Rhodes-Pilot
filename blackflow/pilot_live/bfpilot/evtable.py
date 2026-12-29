"""bfpilot.evtable - the 黑流树海 event decision table (specs/events_all.json, built by specs/evtable_builder from the
ev_* tables of blackflow.db: 62 events / 357 scenes / 420 options).  EV-01 (v0.4).

load()                      -> the raw table ({} when the file is missing / broken)
match_scene(title, options) -> SceneMatch | None: which scene of which event is on screen, and the table row of
                               every on-screen option (matched by TEXT, never by position)
Stdlib only, read-only, no I/O except reading the json once (cached).
"""
from __future__ import annotations

import functools
import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Optional

from bfpilot import types as T

TITLE_ALIASES = {"失与得": "回滚文明"}
_BATTLE_EFFECT_RE = re.compile(r"遭遇.{0,8}(战斗|作战|险路恶敌|决战)")
_PUNCT = str.maketrans({"“": "\"", "”": "\"", "「": "\"", "」": "\"", "『": "\"", "』": "\"", "…": "...",
                        "—": "-", "－": "-", "～": "~", "?": "？", "!": "！"})


def norm(s: Optional[str]) -> str:
    if not s:
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).translate(_PUNCT).replace("?", "？").replace("!", "！")


def base_title(t: Optional[str]) -> str:
    return re.split(r"[（(]", t or "", maxsplit=1)[0].strip()


@dataclass
class Row:
    event_key: str
    scene_id: str
    titles: list[str]
    effect: str
    choice_ids: list[str]
    kind: str
    priority: int
    choose: str = ""
    condition: str = ""
    confidence: str = ""
    handover: Optional[str] = None
    battle: bool = False
    text: str = ""

    @property
    def title(self) -> str:
        return self.titles[0] if self.titles else ""


@dataclass
class SceneMatch:
    event_key: str
    scene_id: str
    rows: dict = field(default_factory=dict)          # norm(on-screen title) -> Row
    unmatched: list = field(default_factory=list)     # on-screen titles without a row
    all_rows: list = field(default_factory=list)      # every row of the scene, table order

    @property
    def first(self) -> Optional[Row]:
        return next((r for r in self.all_rows if r.titles), None)


@functools.lru_cache(maxsize=4)
def load(path: str = T.EVENTS_ALL_PATH) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _split_text(text: str) -> tuple[list[str], str]:
    """'赶跑它（我也迷路了！）' -> (['赶跑它'], '我也迷路了！').  A text that starts with '（' is a pseudo row
    (result page): no titles."""
    text = (text or "").strip()
    i = text.find("（")
    head, eff = (text, "") if i < 0 else (text[:i], text[i + 1:])
    if eff.endswith("）"):
        eff = eff[:-1]
    titles = [t.strip() for t in head.split(" / ") if t.strip()]
    return titles, eff


def _row(event_key: str, scene_id: str, o: dict) -> Row:
    titles, eff = _split_text(str(o.get("text") or ""))
    try:
        from bfpilot import policy_events as pe
        battle_titles = {norm(t) for t in pe.BATTLE_OPTION_TITLES}
    except Exception:                          # noqa: BLE001
        battle_titles = set()
    battle = bool(_BATTLE_EFFECT_RE.search(eff) or "遭遇" in eff or "险路恶敌" in eff or o.get("handover")
                  or any(norm(t) in battle_titles for t in titles))
    try:
        pri = int(o.get("priority") or 99)
    except (TypeError, ValueError):
        pri = 99
    return Row(event_key=event_key, scene_id=scene_id, titles=titles, effect=eff,
               choice_ids=list(o.get("choice_ids") or []), kind=str(o.get("kind") or ""), priority=pri,
               choose=str(o.get("choose") or ""), condition=str(o.get("condition") or ""),
               confidence=str(o.get("confidence") or ""), handover=o.get("handover"), battle=battle,
               text=str(o.get("text") or ""))


def scene_rows(event_key: str, scene_id: str, table: Optional[dict] = None) -> list[Row]:
    table = table if table is not None else load()
    sc = ((table.get(event_key) or {}).get("scenes") or {}).get(scene_id) or {}
    return [_row(event_key, scene_id, o) for o in sc.get("options") or [] if isinstance(o, dict)]


def events_for(title: str, table: Optional[dict] = None) -> list[str]:
    table = table if table is not None else load()
    t = norm(base_title(title))
    t = norm(TITLE_ALIASES.get(t, t))
    return [k for k, e in table.items() if not k.startswith("_") and isinstance(e, dict)
            and norm(base_title(e.get("title"))) == t]


def _title_match(a: str, b: str) -> bool:
    try:
        from bfpilot import policy_events as pe
        return pe.title_match(a, b)
    except Exception:                          # noqa: BLE001
        return norm(a) == norm(b)


def _variant_bonus(event: dict, description: Optional[str]) -> int:
    """溯源 variants differ only by the fog colour of the description (红雾 / 蓝雾 …): 1 when it matches."""
    if not description:
        return 0
    m = re.search(r"(\S)雾", str(event.get("title") or ""))
    return 1 if m and (m.group(1) + "色") in description else 0


def match_scene(title: str, options: list, table: Optional[dict] = None,
                description: Optional[str] = None) -> Optional[SceneMatch]:
    """The scene whose rows match most on-screen options (tie: the description names the variant (溯源 fog colour),
    the row count equals the option count, then table order).  None when the event is not in the table or no
    option matches."""
    table = table if table is not None else load()
    best = None
    for key in events_for(title, table):
        vb = _variant_bonus(table.get(key) or {}, description)
        for sid in ((table.get(key) or {}).get("scenes") or {}):
            rows = scene_rows(key, sid, table)
            if not rows or all(not r.choice_ids for r in rows):
                continue
            hits, unmatched = {}, []
            for o in options:
                ot = getattr(o, "title", o)
                r = next((r for r in rows if any(_title_match(ot, t) for t in r.titles)), None)
                if r is None:
                    unmatched.append(ot)
                else:
                    hits[norm(ot)] = r
            if not hits:
                continue
            score = (len(hits), vb, 1 if len([r for r in rows if r.titles]) == len(options) else 0)
            if best is None or score > best[0]:
                best = (score, SceneMatch(event_key=key, scene_id=sid, rows=hits, unmatched=unmatched,
                                          all_rows=rows))
    return best[1] if best else None


def row_for(match: Optional[SceneMatch], title: str) -> Optional[Row]:
    if match is None:
        return None
    r = match.rows.get(norm(title))
    if r is not None:
        return r
    return next((r for r in match.all_rows if any(_title_match(title, t) for t in r.titles)), None)

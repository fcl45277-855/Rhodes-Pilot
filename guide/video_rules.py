"""Retrieve scoped, timestamped guide evidence. Never ranks game actions."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re

from .search import ROOT, source


NOTES = (
    "BV1zVse6ZE4Z_凉笙づ_决策条件.md",
    "BV1xhHu6bEy3_金乌_决策条件.md",
    "BV1iVxw6aEgX_抱小老虎的伯爵_决策条件.md",
    "BV1nHYc6XEFF_awsdf9_决策条件.md",
    "BV1VA8a6xE93_凉笙づ_决策条件.md",
)
SQUADS = {"文明": "文明开化", "多边": "多边贸易", "通用": ""}
ENDINGS = {"一结局": "I", "二结局": "II", "三结局": "III", "四结局": "IV"}
LAYOUTS = {"双绿双尽头": "floor-1-vertical-fork", "单绿双尽头": "floor-1-horizontal-fork",
           "单绿单尽头": "floor-1-single-exit",
           "二层图10": "floor-2-10", "二层图09": "floor-2-09"}
MOMENTS = set("路线 绿店 黄店 选物 丢弃 招募 事件 换物 追猎 开局 先行 支援 结局".split())
# Map labels and event titles differ. Use only exact, observed event titles
# (specs/events_all.json). A shop-like event is still an event.
EVENT_LABELS = {
    "无人商店": "得偿所愿", "回滚文明": "失与得", "金色凝滞": "安全的角落",
    "原始娱乐": "狭路相逢", "掠夺成性": "狭路相逢", "溯源": "误入奇境",
    "未涉足之树": "先行一步", "敲动杠杆": "地鼠", "货从口出": "马头",
    "三重身": "险路小径", "被歌颂的影子": "跳舞", "沉寂之屋": "笼控器",
}
STAMP = re.compile(r"(?:(P[1-9]\d*) )?(\d{2}):([0-5]\d)\Z")


@dataclass(frozen=True)
class Passage:
    file: str
    line: int
    stamp: str
    part: int
    seconds: int
    scope: str
    squad: str
    ending: str
    difficulty: int
    floors: range
    moments: frozenset[str]
    triggers: tuple[str, ...]
    text: str
    layout: str = ""
    entry_only: bool = False

    def reference(self):
        video, author, _ = self.file.split("_", 2)
        section = self.scope + " · " + self.stamp
        hit = source("knowledge/sources/" + self.file, "笔记", author + " · " + section,
                     section, self.line, self.line, self.text)
        hit["video"] = f"https://www.bilibili.com/video/{video}/?p={self.part}&t={self.seconds}"
        return hit


def parse(path: Path):
    """Only the six-column tables are live. Example counts remain documentation."""
    for lineno, row in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not re.match(r"^\| (?:P\d+ )?\d\d:", row):
            continue
        try:
            stamp, scope, levels, phase, terms, text = (x.strip() for x in row.strip("|").split("|"))
            match = STAMP.fullmatch(stamp)
            prefix, *filters = scope.split("·")
            squad = SQUADS[prefix]
            ending, difficulty, layout, entry_only = "", 0, "", False
            for item in filters:
                if item in ENDINGS:
                    ending = ENDINGS[item]
                elif item == "入层":
                    entry_only = True
                elif item in LAYOUTS:
                    layout = LAYOUTS[item]
                elif re.fullmatch("N[0-9]+", item):
                    difficulty = int(item[1:])
                else:
                    raise ValueError(item)
            bounds = [int(n) for n in levels.split("-")]
            phases = frozenset(phase.split("/"))
            triggers = () if terms == "常规" else tuple(terms.split("、"))
            if (not match or not 1 <= len(bounds) <= 2 or not 1 <= bounds[0] <= bounds[-1] <= 7
                    or not phases <= MOMENTS or not text or "" in triggers):
                raise ValueError(row)
            yield Passage(path.name, lineno, stamp, int((match[1] or "P1")[1:]),
                          int(match[2])*60 + int(match[3]), scope, squad, ending, difficulty,
                          range(bounds[0], bounds[-1]+1), phases, triggers, text, layout, entry_only)
        except (ValueError, KeyError) as exc:
            raise ValueError(f"{path.name} L{lineno} {exc}") from exc


@lru_cache(maxsize=2)
def passages(revision):
    # The guide index changes version on edited/deleted notes. No state,
    # recognitions, or previous recommendations are cached here.
    rows = []
    for name in NOTES:
        path = ROOT / "knowledge" / "sources" / name
        if path.is_file():
            rows.extend(parse(path))
    return tuple(rows)


def _phases(page, task, board, choices):
    kind = page.get("kind", "")
    payload = page.get("payload") or {}
    actions = {c.get("kind") for c in choices}
    if any(a in actions for a in ("discard", "discard_select")):
        return {"丢弃"}
    if kind == "map":
        if not board or not any(x in task for x in ("路线", "路径规划", "选路", "追猎")):
            return set()
        return {"路线", "追猎"} if (board.get("hunt_review") or "追猎" in task) else {"路线"}
    if kind in ("shop", "seed_plant"):
        store = payload.get("kind") if isinstance(payload, dict) else ""
        name = str(payload.get("name", "")) if isinstance(payload, dict) else ""
        if kind == "seed_plant" or store == "secret" or "秘境行商" in name:
            return {"黄店"}
        if store == "strange" or "诡意行商" in name:
            return {"绿店"}
        return set()
    if kind == "exchange":
        return {"换物"}
    if kind == "forward_step":
        return {"先行"}
    if kind in ("recruit", "special_recruit", "hire", "ticket_keep", "tickets"):
        return {"招募"}
    if kind == "event":
        if "event_confirm" in actions:
            return set()
        phases = {"事件", "结局"}
        title = payload.get("title") if isinstance(payload, dict) else None
        if title == "未涉足之树":
            phases.add("先行")
        if title == "回滚文明" and any(c.get("target") in ("复原藏品", "复原零件") for c in choices):
            phases.add("换物")
        return phases
    if kind in ("loot", "loot_pick", "part_detail", "parts_box"):
        return {"选物"} if kind != "parts_box" else {"丢弃"}
    if kind == "cards" and ("开局" in task or "支援" in task):
        return {"支援"} if "支援" in task + str(payload.get("step", "") if isinstance(payload, dict) else "") else {"开局"}
    return set()


def _join(values):
    return " ".join(dict.fromkeys(x for x in values if isinstance(x, str) and x))


def _map_text(board):
    if not board:
        return ""
    values = []
    for node in board.get("nodes", ()):
        if node.get("visited") and not node.get("revisitable"):
            continue
        values.extend((node.get("kind"), node.get("label")))
        detail = node.get("detail") or {}
        if isinstance(detail, dict):
            values.append(detail.get("name"))
    if board.get("residents"):
        values.append("流窜居民")
    if board.get("settlements"):
        values.append("居民据点")
    if board.get("islands"):
        values.append("空岛")
    if (board.get("utopia") or {}).get("active"):
        values.append("理想源")
    # Only literal sightings enter the trigger set, never predictions.
    return (_join(values).replace("未知的诡秘", "未知诡秘").replace("未知的凶戾", "未知凶戾")
            .replace("“居民”据点", "居民据点"))


def relevant(revision, *, goals, floor, page, task, choices, inventory, board=None, tags=(), limit=4):
    """Rank citations by current screen and constraints, not by projected payoff."""
    phases = _phases(page, task, board, choices)
    if not phases or limit <= 0 or not choices:
        return []
    if not floor and (phases & {"开局", "支援"} or task == "开局招募券"):
        floor = 1
    if not floor:
        return []
    squad = (goals.get("squad") or "").removesuffix("分队")
    ending, difficulty = goals.get("ending"), goals.get("difficulty")
    payload = page.get("payload") or {}
    panel = [payload.get(k) for k in ("title", "name", "step")] if isinstance(payload, dict) else []
    if "事件" in phases and isinstance(payload, dict):
        panel.append(EVENT_LABELS.get(payload.get("title")))
    options = _join(c.get(k) for c in choices for k in ("label", "target"))
    offered = _join([*panel, *tags, options, "先行一步" if "先行" in phases else ""])
    items = _join([r.get("name") for group in ("parts", "relics", "squad")
                   for r in inventory.get(group, ()) if isinstance(r, dict)])
    relics = {r.get("name") for r in inventory.get("relics", ()) if isinstance(r, dict)}
    locations = _map_text(board)
    if "路线" in phases:
        offered = locations
    layout = (board or {}).get("template") if (board or {}).get("template_fit") == "吻合" else None
    opening = ("路线" in phases and board.get("visited_order") == [] and not board.get("issues")
               and not board.get("settlements") and "居民据点" not in locations)
    ranked = []
    for item in passages(revision):
        if (floor not in item.floors or not item.moments & phases
                or item.layout and ("路线" not in phases or item.layout != layout or board.get("issues"))
                or item.entry_only and not opening
                or item.squad and item.squad != squad
                or item.ending and item.ending != ending
                or item.difficulty and item.difficulty != difficulty):
            continue
        if item.ending == "IV" and floor >= 3 and "路线" in phases:
            if "谒日之祈" not in relics or "祭日之契" in relics:
                continue
        matched = tuple(x for x in item.triggers if x in offered)
        owned = tuple(x for x in item.triggers if x in items)
        visible = tuple(x for x in item.triggers if x in locations)
        if item.triggers and not matched:
            # A cached map is context only. A shop, exchange or pickup may
            # depend on a held item. An old sighting alone cannot trigger it.
            if not owned or phases & {"招募", "开局", "支援", "先行", "事件"}:
                continue
        # Two simultaneously offered items can call for a comparison that a
        # generic merchant heading (or another author's opinion) would crowd out.
        direct = sum(k in options for k in matched) if "路线" not in phases else 0
        score = (3*min(2, direct) + 8*bool(matched) + 3*bool(owned) + 2*bool(visible)
                 + min(3, len(matched)+len(owned)) + 2*bool(item.squad)
                 + int(bool(matched) and len(matched) == len(item.triggers))
                 + 2*bool(item.ending or item.difficulty) + 2*(len(item.floors) == 1)
                 + 3*bool("追猎" in item.moments & phases) + 3*(not item.triggers) + 7*bool(item.layout)
                 + 4*item.entry_only)
        ranked.append((score, item, matched or owned))
    # Keep a floor/phase reference alongside specific choices. Retain
    # independent viewpoints where two authors disagree on the same pair.
    if not ranked:
        return []
    result, used, authors = [], Counter(), Counter()
    general = [r for r in ranked if not r[1].triggers]
    backups = []
    if general and limit > 1:
        lead = max(general, key=lambda r: r[0])
        backups = [r for r in general if r is not lead]
        result.append(lead[1].reference())
        authors[lead[1].file] += 1
        ranked = [r for r in ranked if r[1].triggers]
    # Keep direct matches ahead of general remarks. If fewer than four
    # sources qualify, use the free slots for other applicable views.
    while (ranked or backups) and len(result) < limit:
        if not ranked:
            ranked, backups = backups, []
        def priority(row):
            n, p, keys = row
            return n - 2 * authors[p.file] - min((used[k] for k in keys), default=0)
        best = max(ranked, key=priority)
        ranked.remove(best)
        _, entry, keys = best
        if authors[entry.file] >= 2:
            continue
        result.append(entry.reference())
        used.update(keys)
        authors[entry.file] += 1
    return result

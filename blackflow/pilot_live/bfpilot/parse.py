"""bfpilot.parse - ark text output -> typed pages and safety-tagged actions (owner: implementer A).

Pure functions: no I/O, no network, stdlib only.  Grammar sources: DESIGN.md §3, §4, §5 and Appendix A.

Entry points
  parse_see(text) -> SeeDump              `see` text (also the trailing dump inside exec output)
  parse_rogue(text) -> RogueDump          `rogue` text (tests / cross-checks only)
  parse_exec(text, script, port) -> ArkResult
  parse_scout(text) -> list[NodeDetail]   `scout n=12` output
  parse_mapscan(text) -> (GridMap | None, list[MapNode])
  parse_grid(lines) / render_grid(g)      the lattice grammar (DESIGN §3.3)
  parse_hud(line) -> Hud
  classify(obs) -> Page                   kind + hud + payload + actions + signature
  classify_explain(see) -> (kind, reason, citation)
  build_actions(page) -> list[Action]
  page_signature(page) -> str
  guard_text(s), norm(s), dw(s), parse_rel(s), format_rel(rel), split_fixture(text)

Every function that makes a choice (classify_explain) returns (choice, reason, citation).  Everything else is a
plain parser.  Unknown text never becomes an executable action: it becomes OTHER / NEEDS_USER or FORBIDDEN.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Optional, Union

from bfpilot import types as T
from bfpilot.types import (XY, Rel, ActKind, Action, ArkFail, ArkMenuItem, ArkResult, BattleInfo, CardOption,
                           CardsPage, CollectiblesPage, EventOption, EventPage, ExitInfo, FormationPage,
                           ForwardStepPage, GridMap, HireCard, HirePage, Hud, InvestmentConfirm, InvestmentPage,
                           LootEntry, LootPage, LootPickPage, MapNode, MapView, Member, MoveOption, MovePanel,
                           NearestExit, NodeDetail, NodeKind, Observation, OcrText, Page, PageKind, PartDetailPage,
                           PartSlot, PartsBoxPage, PickCard, PopupKind, PopupPage, RecruitCard, RecruitDone,
                           RecruitPage, RogueDump, RogueMainPage, Safety, SeedPlantPage, SeeDump, SelectedNode,
                           ShopConfirm, ShopItem, ShopPage, SkillOption, SpecialRecruitPage, SquadPickPage,
                           StageBrief, TextPage, Ticket, TicketKeepPopup, TicketsPage, TrivialKind, TrivialPage)

# ----------------------------------------------------------------------------------------------------------
# small text helpers
# ----------------------------------------------------------------------------------------------------------
_WS = re.compile(r"\s+")


def norm(s: str) -> str:
    """NFKC + all whitespace removed (DESIGN §3.5).  Same as policy_common.norm."""
    return _WS.sub("", unicodedata.normalize("NFKC", s or ""))


def cw(ch: str) -> int:
    """Display width of one character, exactly as arkinfo._dw: > U+2E7F counts 2."""
    return 2 if ord(ch) > 0x2E7F else 1


def dw(s: str) -> int:
    """Display width of a string (DESIGN §3.3)."""
    return sum(cw(c) for c in s)


_GUARD_CUT = re.compile(r"[|@#;:/+,\"(（\[【]")


def guard_text(s: str) -> str:
    """Safe ark guard from a title / name: first <=8 chars of norm(s), cut at any of | @ # ; : / + , " ( [ and
    with leading digits removed.  '' when nothing is left (then: no guard)."""
    n = norm(s)
    m = _GUARD_CUT.search(n)
    if m:
        n = n[:m.start()]
    n = n.lstrip("0123456789")
    return n[:8]


def _xy(a: Any, b: Any) -> XY:
    return int(a), int(b)


def _int(s: Optional[str]) -> Optional[int]:
    if s is None:
        return None
    s = s.strip()
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return None


def _segments(s: str) -> list[str]:
    """Split an info line on ' | ' (ark's segment separator)."""
    return [p.strip() for p in s.split(" | ")]


def _split_title_effect(text: str) -> tuple[str, str, bool]:
    """'推翻石磨(消耗…，获得5行动力)(已选中)' -> ('推翻石磨', '消耗…，获得5行动力', True).  Effects may nest parens."""
    selected = False
    t = text.strip()
    for mark in ("(已选中)", "（已选中）"):
        if t.endswith(mark):
            t = t[: -len(mark)].rstrip()
            selected = True
    i = min([p for p in (t.find("("), t.find("（")) if p >= 0], default=-1)
    if i < 0:
        return t, "", selected
    title = t[:i].strip()
    depth, eff = 0, []
    for ch in t[i:]:
        if ch in "(（":
            depth += 1
            if depth == 1:
                continue
        elif ch in ")）":
            depth -= 1
            if depth == 0:
                break
        eff.append(ch)
    return title, "".join(eff), selected


# ----------------------------------------------------------------------------------------------------------
# relative coordinates
# ----------------------------------------------------------------------------------------------------------
_REL_RE = re.compile(r"^(?:([→←])(\d+))?(?:([↑↓])(\d+))?$")


def parse_rel(s: str) -> Rel:
    """'→1↑2' -> (1, -2); '0' -> (0, 0).  dy is down-positive (DESIGN §3.3).  ValueError on junk."""
    s = s.strip()
    if s in ("0", ""):
        return (0, 0)
    m = _REL_RE.match(s)
    if not m or not (m.group(1) or m.group(3)):
        raise ValueError(f"bad rel label {s!r}")
    dx = int(m.group(2)) * (1 if m.group(1) == "→" else -1) if m.group(1) else 0
    dy = int(m.group(4)) * (1 if m.group(3) == "↓" else -1) if m.group(3) else 0
    return (dx, dy)


def format_rel(rel: Rel) -> str:
    """Inverse of parse_rel (same text as arkinfo._rel)."""
    i, j = rel
    s = (f"→{i}" if i > 0 else f"←{-i}" if i < 0 else "") + (f"↓{j}" if j > 0 else f"↑{-j}" if j < 0 else "")
    return s or "0"


# ----------------------------------------------------------------------------------------------------------
# `see` text
# ----------------------------------------------------------------------------------------------------------
_SCENE_RE = re.compile(r"^# scene=(\S+)(?: widgets: (.*?))? texts=(\d+)\s*$")
_WIDGET_RE = re.compile(r"(\w+)@(\d+),(\d+)")
_OCR_ITEM_RE = re.compile(r"^(.*)@(\d+),(\d+)$")
_TOTAL_RE = re.compile(r"^# total (\d+)ms")


def parse_see(text: str) -> SeeDump:
    """Parse `see` text.  Lines before the first '# scene=' line (exec 'ok …' lines) are ignored."""
    lines = (text or "").splitlines()
    sd = SeeDump(scene="unknown", raw=text or "")
    started = False
    for ln in lines:
        if ln.startswith("# OFFLINE image"):
            sd.offline = True
            continue
        m = _SCENE_RE.match(ln)
        if m and not started:
            started = True
            sd.scene = m.group(1)
            if m.group(2):
                for w in _WIDGET_RE.finditer(m.group(2)):
                    sd.widgets[w.group(1)] = _xy(w.group(2), w.group(3))
            continue
        mt = _TOTAL_RE.match(ln)
        if mt:
            sd.ms = int(mt.group(1))
            continue
        if not started:
            continue
        if ln.startswith("# info: "):
            sd.info.append(ln[len("# info: "):])
            continue
        if ln.startswith("# info:"):
            sd.info.append(ln[len("# info:"):].lstrip(" ") if ln.strip() == "# info:" else ln[len("# info:"):])
            continue
        if ln.startswith("#") or not ln.strip():
            continue
        for item in ln.split("  "):
            item = item.strip()
            if not item:
                continue
            mo = _OCR_ITEM_RE.match(item)
            if not mo:
                continue
            t, low = mo.group(1), False
            if t.endswith("?") and len(t) > 1:
                t, low = t[:-1], True
            sd.texts.append(OcrText(t, int(mo.group(2)), int(mo.group(3)), low))
    _recover_hunt_departure(sd)
    # The defender glyph can merge with 火神 and the edge of the shield
    # with VULCAN. Require the three stacked title lines on a bare splash.
    if (sd.scene == "unknown" and not sd.info and not sd.widgets and 3 <= len(sd.texts) <= 12
            and any(w.t == "DEFENDER" and 440 <= w.x <= 560 and 485 <= w.y <= 515 for w in sd.texts)
            and any(w.t in ("重火神","重装火神","火神") and 550 <= w.x <= 820 and 515 <= w.y <= 551
                    and not w.low_conf for w in sd.texts)
            and any(w.t in ("VULCAN","TVULCAN") and 600 <= w.x <= 820 and 570 <= w.y <= 600
                    and not w.low_conf for w in sd.texts)):
        sd.info.append("干员登场动画: 火神 | 跳过: skip (没有 SKIP 就 tap 640,600)")
    if (sd.scene == "unknown" and not sd.info and not sd.widgets and 3 <= len(sd.texts) <= 14
            and any(w.t in ("CASTER","CASTE") and 435 <= w.x <= 580 and 480 <= w.y <= 515 for w in sd.texts)
            and any(re.fullmatch("[一-鿿]{0,2}12F",w.t) and 540 <= w.x <= 830 and 515 <= w.y <= 550
                    and not w.low_conf for w in sd.texts)
            and any(w.t=="12F" and 570 <= w.x <= 840 and 570 <= w.y <= 610 and not w.low_conf for w in sd.texts)):
        sd.info.append("干员登场动画: 12F | 跳过: skip (没有 SKIP 就 tap 640,600)")
    if (sd.scene == "rogue_run" and any(
            line.startswith("已选节点: 紧急作战·湖中魔 — ") and "拖下了湖水" in line
            and "侦测器" in line and "出发前往" in line for line in sd.info)):
        sd.info = [line.replace("紧急作战·湖中魔 ", "紧急作战·湖中魇 ") for line in sd.info]
    return sd


def _recover_hunt_departure(see: SeeDump) -> None:
    """The hunt panel can arrive as a generic event departure over the floor HUD."""
    if see.scene != "rogue_run" or any(line.startswith("追猎(行动力耗尽") for line in see.info):
        return
    left = [t.t for t in see.texts if not t.low_conf and t.x < 650]
    if "追猎" not in left or not any("耗尽了所有行动力" in t and "追上" in t for t in left):
        return
    selected = next((parse_selected(line) for line in see.info if line.startswith("已选节点: ")), None)
    if not selected or not selected.name or selected.go_label != "出发前往" or not selected.go_xy:
        return
    x, y = selected.go_xy
    if not any(t.t == "出发前往" and not t.low_conf and abs(t.x - x) <= 15 and abs(t.y - y) <= 15
               for t in see.texts):
        return
    if not any(t.t == selected.name and not t.low_conf and t.x > 750 and t.y < 230 for t in see.texts):
        return
    see.info = [line for line in see.info if not line.startswith("⚠当前节点有一场事件带出来的战斗还没打:")]
    see.info.append(f"追猎(行动力耗尽, 被追上了): 必须打一场特殊战斗 — {selected.kind_text}·{selected.name}"
                    f" | 出发前往@{x},{y}(进编队 / 战斗; 没有别的选项)")


# ----------------------------------------------------------------------------------------------------------
# `rogue` text (tests / cross-checks)
# ----------------------------------------------------------------------------------------------------------
_STATE_RE = re.compile(r"^STATE scene=(\S+)(.*)$")
_MENU_RE = re.compile(r"^\s+(\d+)\. (.*?)    \[(.*)\]$")


def parse_rogue(text: str) -> RogueDump:
    rd = RogueDump(scene="unknown", raw=text or "")
    in_actions = False
    for ln in (text or "").splitlines():
        if ln.startswith("# OFFLINE") or ln.startswith("# total"):
            continue
        m = _STATE_RE.match(ln)
        if m:
            rd.scene = m.group(1)
            rest = m.group(2)
            if " | 已自动跳过: " in rest:
                rest, sk = rest.rsplit(" | 已自动跳过: ", 1)
                rd.skipped = [s.strip() for s in sk.split(" → ") if s.strip()]
            rest = rest.lstrip(" |")
            rd.hud_line = rest if rest.startswith("步骤/位置=") else ""
            continue
        if ln.startswith("ACTIONS ("):
            in_actions = True
            continue
        if ln.startswith("ACTIONS: ") or ln.startswith("  | ACTIONS:"):
            rd.menu_note = ln.split("ACTIONS:", 1)[1].strip()
            continue
        if ln.startswith("(离线/预演") or ln.startswith("do "):
            rd.did = ln.strip()
            continue
        if ln.strip().startswith("(页面就绪"):
            rd.ready = ln.strip()
            continue
        if in_actions:
            mm = _MENU_RE.match(ln)
            if mm:
                rd.menu.append(ArkMenuItem(int(mm.group(1)), mm.group(2), mm.group(3)))
            continue
        if ln.startswith("  "):
            rd.body.append(ln[2:])
    return rd


# ----------------------------------------------------------------------------------------------------------
# exec output
# ----------------------------------------------------------------------------------------------------------
_FAIL_RE = re.compile(r"^FAIL (\d+)/(\d+) `(.*?)`: (.*)$")


def parse_exec(text: str, script: str = "", port: int = 0) -> ArkResult:
    """Exec output: 'ok <cmd> …' lines, an optional 'FAIL i/n `cmd`: reason' (+ dump), '# total Nms'."""
    text = text or ""
    res = ArkResult(script=script, port=port, text=text)
    for ln in text.splitlines():
        if ln.startswith("ok "):
            res.log.append(ln)
        elif ln.startswith("FAIL") and res.fail is None:
            m = _FAIL_RE.match(ln)
            if m:
                res.fail = ArkFail(int(m.group(1)), int(m.group(2)), m.group(3), m.group(4))
            else:
                res.fail = ArkFail(0, 0, "", ln)
            res.ok = False
        elif ln.startswith("ERROR ") or ln.startswith("arkd not ready"):
            res.ok = False
            if res.fail is None:
                res.fail = ArkFail(0, 0, "", ln.strip())
        elif ln.startswith("# OFFLINE image"):
            res.offline = True
        mt = _TOTAL_RE.match(ln)
        if mt:
            res.ms = int(mt.group(1))
    if re.search(r"^# scene=", text, re.M):
        res.screen = parse_see(text)
    return res


# ----------------------------------------------------------------------------------------------------------
# lattice grammar (DESIGN §3.3)
# ----------------------------------------------------------------------------------------------------------
def _positions(s: str) -> list[tuple[int, str]]:
    out, pos = [], 0
    for ch in s:
        out.append((pos, ch))
        pos += cw(ch)
    return out


def is_grid_header(line: str) -> bool:
    return line.lstrip(" ").startswith("列    ")


def _is_grid_body(line: str, indent: int) -> bool:
    if not line.startswith(" " * indent):
        return False
    rest = line[indent:]
    if rest.startswith("行"):
        return True
    return bool(rest.strip()) and set(rest.strip()) <= {"│", " "}


GRID_BLANK_CONNECTOR = True                  # module switch (LRG #93)


def grid_blocks(info: list[str]) -> list[tuple[int, list[str]]]:
    """[(start index, [header, rows/connectors …]), …] for every lattice in the info lines."""
    out, i = [], 0
    while i < len(info):
        if is_grid_header(info[i]):
            indent = len(info[i]) - len(info[i].lstrip(" "))
            block = [info[i]]
            j = i + 1
            while j < len(info):
                if _is_grid_body(info[j], indent):
                    block.append(info[j])
                    j += 1
                elif GRID_BLANK_CONNECTOR and not (info[j] or "").strip() and j + 1 < len(info) \
                        and _is_grid_body(info[j + 1], indent) and info[j + 1][indent:].startswith("行"):
                    # LRG #93 (run 25 F3 raw 0296): two grid rows with no │ between them → ark prints a blank connector
                    # line; it used to end the grid, so only row 0 was read and the re-anchor matched one cell
                    block.append(" " * indent)
                    j += 1
                else:
                    break
            out.append((i, block))
            i = j
        else:
            i += 1
    return out


def parse_grid(lines: list[str]) -> GridMap:
    """Parse one lattice block (header line first).  Indentation is detected from the header."""
    header = lines[0]
    indent = len(header) - len(header.lstrip(" "))
    h = header[indent:]
    labels: list[tuple[int, str]] = []
    cur: Optional[list] = None
    for pos, ch in _positions(h):
        if ch != " ":
            if cur is None:
                cur = [pos, ch]
            else:
                cur[1] += ch
        elif cur is not None:
            labels.append((cur[0], cur[1]))
            cur = None
    if cur is not None:
        labels.append((cur[0], cur[1]))
    if not labels or labels[0][1] != "列":
        raise ValueError(f"not a grid header: {header!r}")
    cols = labels[1:]
    if not cols:
        raise ValueError("grid without columns")
    prefix = cols[0][0]
    width = (cols[1][0] - cols[0][0]) if len(cols) >= 2 else 10 ** 6
    dxs = [parse_rel(c[1])[0] for c in cols]
    g = GridMap(cols=(min(dxs), max(dxs)))
    rows_dy: list[int] = []
    pending_down: list[int] = []        # column indices with │ under the previous row
    for ln in lines[1:]:
        body = ln[indent:]
        if body.startswith("行"):
            dy = parse_rel(body[1:4].strip())[1]
            if pending_down and rows_dy:
                prev = rows_dy[-1]
                for k in pending_down:
                    g.edges.add(T.sorted_edge((dxs[k], prev), (dxs[k], dy)))
            pending_down = []
            rows_dy.append(dy)
            cells: dict[int, list[str]] = {}
            for pos, ch in _positions(body):
                if pos < prefix:
                    continue
                k = (pos - prefix) // width
                cells.setdefault(k, []).append(ch)
            for k, chars in cells.items():
                if k >= len(dxs):
                    raise ValueError(f"cell beyond header in {ln!r}")
                txt = "".join(chars)
                link = "─" in txt
                lab = txt.replace("─", "").strip()
                if lab and lab != "·":
                    g.cells[(dxs[k], dy)] = lab
                if link and k + 1 < len(dxs):
                    g.edges.add(T.sorted_edge((dxs[k], dy), (dxs[k + 1], dy)))
        else:
            pending_down = []
            if not body.strip():
                continue                           # LRG #93: a blank connector line = no │ between the two rows
            for pos, ch in _positions(body):
                if ch == "│":
                    if (pos - prefix) % width != 0 and width < 10 ** 6:
                        raise ValueError(f"misaligned connector in {ln!r}")
                    pending_down.append((pos - prefix) // width if width < 10 ** 6 else 0)
    if rows_dy:
        g.rows = (min(rows_dy), max(rows_dy))
    return g


def render_grid(g: GridMap, indent: int = 0) -> list[str]:
    """Re-render with arkinfo.rogue_grid semantics (used by the round-trip test)."""
    i0, i1 = g.cols
    j0, j1 = g.rows

    def cell(i: int, j: int) -> str:
        return g.cells.get((i, j), "·")

    width = max(dw(cell(i, j)) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)) + 2

    def pad(s: str, ch: str = " ") -> str:
        return s + ch * max(0, width - dw(s))

    es = {frozenset(e) for e in g.edges}
    rows = ["列    " + "".join(pad(format_rel((i, 0)) if i else "0") for i in range(i0, i1 + 1))]
    for j in range(j0, j1 + 1):
        line = ""
        for i in range(i0, i1 + 1):
            link = frozenset(((i, j), (i + 1, j))) in es
            line += pad(cell(i, j) + (" " if link else ""), "─" if link else " ")
        rows.append(f"行{(format_rel((0, j)) if j else '0'):<3} " + line.rstrip())
        if j < j1:
            v = "".join(pad("│" if frozenset(((i, j), (i, j + 1))) in es else "") for i in range(i0, i1 + 1))
            rows.append("      " + v.rstrip())
    return [" " * indent + r for r in rows]


# ----------------------------------------------------------------------------------------------------------
# HUD
# ----------------------------------------------------------------------------------------------------------
_HUD_TITLE = re.compile(r"步骤/位置=([^|(]+)(?:\(第(\d+)层\))?")


def parse_hud(line: str) -> Hud:
    """HUD from the '步骤/位置=…' info line.  Missing fields stay None (DESIGN §9: keep last known in state)."""
    h = Hud(raw=line)
    m = _HUD_TITLE.search(line)
    if m:
        h.title = m.group(1).strip()
        h.floor = _int(m.group(2))
    if (m := re.search(r"目标生命(\d+)/(\d+)", line)):
        h.life, h.life_max = int(m.group(1)), int(m.group(2))
    if (m := re.search(r"护盾(\d{1,3})(?!\d)", line)):      # ark #59: a 4+-digit misread is not printed; never trust one
        h.shield = int(m.group(1))
    if (m := re.search(r"指挥经验(\d+)/(\d+)", line)):
        h.cmd_exp, h.cmd_exp_max = int(m.group(1)), int(m.group(2))
    if (m := re.search(r"希望(\d+)(?:/(\d+))?", line)):
        h.hope, h.hope_max = int(m.group(1)), _int(m.group(2))
    if (m := re.search(r"源石锭(\d+)", line)):
        h.ingots = int(m.group(1))
    if (m := re.search(r"行动力(\d+|\?)", line)):
        h.ap = _int(m.group(1))
    if (m := re.search(r"移动方式=(徒步|已装载加工品)", line)):
        h.move_mode = "walk" if m.group(1) == "徒步" else "item"
    if (m := re.search(r"已装载加工品\(剩余(\d+)次\): (.*)$", line)):
        h.move_mode = "item"
        h.loaded_uses = int(m.group(1))
        h.loaded_effect = re.split(r" \| (?:收藏品|总估价|零件箱)\d", m.group(2))[0].strip()
    if (m := re.search(r"\(右上提示: ([^)]*)\)", line)):
        h.hint = m.group(1)
    h.box_overload = "零件箱超载" in line
    # ark #6 (2026-11-11 18:00): bottom-bar counts at the end of the HUD line; a missing segment = unknown, not 0
    if (m := re.search(r"\| 收藏品(\d+)", line)):
        h.relic_count = int(m.group(1))
    if (m := re.search(r"\| 总估价(\d+)", line)):
        h.appraisal = int(m.group(1))
    if (m := re.search(r"\| 零件箱(\d+)/(\d+)", line)):
        h.box_count, h.box_cap = int(m.group(1)), int(m.group(2))
    _hud_utopia(h, line)
    return h


def _covered_hud(page: Page) -> Optional[Hud]:
    """Read unobstructed counters on a watermarked recording. The warning's top-bar numbers can be wrong."""
    line = _first(page.info, r"^⚠顶栏被遮住.*?\| 步骤/位置=")
    if not line:
        return None
    reported = parse_hud(line)
    result = Hud(raw=line)
    words = [t for t in page.texts if not t.low_conf]

    def counter(label, expected, xmin, xmax, ymin, ymax, min_dy, max_dy):
        if expected is None:
            return False
        anchors = [t for t in words if t.t == label and xmin <= t.x <= xmax and ymin <= t.y <= ymax]
        if len(anchors) != 1:
            return False
        anchor = anchors[0]
        values = {t.t for t in words if abs(t.x - anchor.x) <= 24 and min_dy <= t.y - anchor.y <= max_dy
                  and re.fullmatch(r"[0-9]+(?:/[0-9]+)?", t.t)}
        return values == {str(expected)}

    if counter("总估价", reported.appraisal, 530, 710, 610, 690, 8, 43):
        result.appraisal = reported.appraisal
    box = f"{reported.box_count}/{reported.box_cap}" if reported.box_count is not None else None
    if counter("零件箱", box, 740, 905, 610, 690, 8, 43):
        result.box_count, result.box_cap = reported.box_count, reported.box_cap
        result.box_overload = result.box_count > result.box_cap
    if counter("收藏品", reported.relic_count, 70, 240, 650, 718, -45, -8):
        result.relic_count = reported.relic_count
    if page.kind == PageKind.MAP and isinstance(page.payload, MapView):
        if counter("行动力", reported.ap, 1050, 1240, 50, 155, 12, 55):
            result.ap = reported.ap
        template = re.fullmatch(r"floor-([1-6])-[0-9]+", page.payload.template or "")
        if (page.payload.template_fit == "吻合" and template and int(template[1]) == reported.floor
                and any(t.t == reported.title and 500 <= t.x <= 770 and t.y <= 70 for t in words)):
            result.floor, result.title = reported.floor, reported.title
    return result if any(x is not None for x in (
        result.floor, result.ap, result.box_count, result.appraisal, result.relic_count)) else None


_HUD_UTOPIA_RE = re.compile(r"⚠本层有实托邦=[“\"]([^”\"]+)[”\"](初期|早期|中期|晚期)?:?\s*([^|]*)")
_HUD_UTOPIA_POLICY_RE = re.compile(r"⚠本层有实托邦[^|]*\|\s*方针 (改良|修正|激进|增益):?\s*([^|]*)")
_HUD_UTOPIA_DIAGNOSTIC = re.compile(
    r"\(种类是按标题旁的图标认的;|\(这种实托邦的图标记下了,|\(这种图标还没学过:"
    r"|; 还没点开看过效果: `utopia`| \(理想源=带触手/波纹的红色紧急节点"
)


def _weather_effect(text: str) -> Optional[str]:
    # Icon learning is reported only once. Keep raw text and the explicit
    # unread flag, but don't persist a parser note as part of a game effect.
    # Costs in parentheses are significant and must survive the recheck.
    return _HUD_UTOPIA_DIAGNOSTIC.split(text, maxsplit=1)[0].strip() or None


def _hud_utopia(h: Hud, line: str) -> None:
    """v10 UT-01 (ark arkinfo L2879): the floor's 实托邦 part of the HUD line (append-only parsing)."""
    if "⚠本层有实托邦" not in line:
        return
    h.utopia_present = True
    if (m := _HUD_UTOPIA_RE.search(line)):
        h.utopia_kind = m.group(1).strip()
        h.utopia_stage = T.norm_utopia_stage(m.group(2))
        h.utopia_effect = _weather_effect(m.group(3))
    if (m := _HUD_UTOPIA_POLICY_RE.search(line)):
        h.utopia_policy = m.group(1)
        h.utopia_policy_effect = _weather_effect(m.group(2))
    h.utopia_unread = "还没点开看过效果" in line


_UTOPIA_BOX_RE = re.compile(r"实托邦详情框\(点标题旁的图标打开的\): (改良|修正|激进|增益)?[“\"]([^”\"]+)[”\"]"
                            r"(初期|早期|中期|晚期)?")


def parse_utopia(text: str) -> Optional[dict]:
    """v10 UT-04: ark `utopia` (arkflow.rogue_utopia).  {'present': False} for 「这一层没有实托邦」; None when the box
    did not open (FAIL 详情框没有出现) or the line is absent."""
    t = text or ""
    if "这一层没有实托邦" in t:
        return {"present": False}
    m = _UTOPIA_BOX_RE.search(t)
    if not m:
        return None
    eff = re.search(r"效果\(画面上写的\): ([^|]+)", t)
    pol = re.search(r"方针 (改良|修正|激进|增益): ([^|]+)", t)
    return {"present": True, "kind": m.group(2).strip(), "stage": T.norm_utopia_stage(m.group(3)),
            "policy": m.group(1) or (pol.group(1) if pol else None),
            "effect": eff.group(1).strip() if eff else None,
            "policy_text": pol.group(2).strip() if pol else None,
            "box_open": "详情框可能还开着" in t}


def parse_scout_utopia(text: str) -> Optional[dict]:
    """v10 UT-05 (ark arkflow L1203): the 「  实托邦: “<kind>”<stage>: … | 方针 X: … | 范围内的节点: <label>@x,y[rel] … |
    理想源多半是: <label>@x,y」 summary after the scout rows.  None when absent."""
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s.startswith("实托邦: ") and not s.startswith("实托邦:"):
            continue
        out: dict = {"kind": None, "stage": None, "policy": None, "inside": [], "source_guess": []}
        if (m := re.search(r"[“\"]([^”\"]+)[”\"](初期|早期|中期|晚期)?", s)):
            out["kind"] = m.group(1).strip()
            out["stage"] = T.norm_utopia_stage(m.group(2))
        if (m := re.search(r"方针 (改良|修正|激进|增益)", s)):
            out["policy"] = m.group(1)
        for seg in s.split(" | "):
            seg = seg.strip()
            if seg.startswith("范围内的节点:"):
                for it in re.finditer(r"(\S+?)@(\d+),(\d+)\[([^\]]*)\]", seg[len("范围内的节点:"):]):
                    out["inside"].append((it.group(1), _xy(it.group(2), it.group(3)), it.group(4)))
            elif seg.startswith("理想源多半是:"):
                for it in re.finditer(r"(\S+?)@(\d+),(\d+)", seg[len("理想源多半是:"):]):
                    out["source_guess"].append((it.group(1), _xy(it.group(2), it.group(3))))
        return out
    return None


# ----------------------------------------------------------------------------------------------------------
# map
# ----------------------------------------------------------------------------------------------------------
_POS_RE = re.compile(r"^当前位置@(\d+),(\d+) \| 地图网格: .*相邻两格相距(\d+)px")
_NODE_ITEM = re.compile(r"(\S+?)@(\d+),(\d+)\[([^\]]*)\]\((\d+)步:([↑↓←→]*)\)")
_UNLINKED_ITEM = re.compile(r"(\S+?)@(\d+),(\d+)\[([^\]]*)\]")
_BADGE_ITEM = re.compile(r"(\S+?)\[([^\]]*)\](?:\((\d+)步\))?=(橡果|兽头|人形|其他)")
_FLOOR_RE = re.compile(r"^整层地图\(MAA楼层版型 (\S+), (吻合|基本吻合): 看到的(\d+)条连线.*?\): "
                       r"本层(\d+)行×(\d+)列 (\d+)个节点, 画面外还有(\d+)个.*?(?:\| 出口: (.*))?$")
_EXIT_ITEM = re.compile(r"(险路尽头|险路恶敌\(BOSS\))\[([^\]]*)\]\((?:(\d+)步:([↑↓←→]*)|连不上\?)\)"
                        r"(?: 在画面上@(\d+),(\d+)| 在画面外)( ⚠行动力不够)?")
_NEAREST_RE = re.compile(r"^去最近的(\S+?)\((\d+)步\): (先 )?move (\d+),(\d+)")
# ark #64 (2026-11-14): （手动操作偏好） on the 整层地图 line — the player's cell in the layout, so the
# floor memory needs no shift-matching (run 29 F3: 「无法确定自己在本层地图上的位置」 when a side block was on screen)
_TEMPLATE_ME_RE = re.compile(r"我在版型里的格子:\s*行(-?\d+)\s*列(-?\d+)")
TEMPLATE_ME_ON = True       # test switch
_SELECTED_RE = re.compile(r"^已选节点: ([^·|—]*)·?([^|—]*?)(?: — ([^|]*))? \| "
                          r"(?:(\S*前往)\(行动力(-?\d+|\?)[^)@|]*\)@(\d+),(\d+)|(无法抵达\([^)]*\)))"
                          r"(?: \| 敌方情报@(\d+),(\d+))? \| 点别的节点可改选")
_BRIEF_RE = re.compile(r"^关卡数据\((.+?)\): 敌人约(\d+)(?: \| 精英/BOSS: ([^|]+))?(?: \| 其余: ([^|]+))?")
_MOVE_ITEM = re.compile(r"^([^|:]+?)(\(装载中\))?(?: 剩余(\d+)次)?: ([^|]*?) → tap (\d+),(\d+)$")


def canonical_label(raw: str) -> tuple[str, NodeKind]:
    k = T.node_kind(raw)
    if k == NodeKind.UNREAD and raw.strip() != NodeKind.UNREAD.value:
        return raw.strip(), k
    return k.value, k


# ark #63/#70 (2026-11-15): 「另有一块和本层地图不相连的区域(3个节点: 未知的凶戾 未知的诡秘 未知的诡秘; 位置 [→6] [→6↓1]
# [→6↓2]): 不在本层版型里, 画面上没有任何连线通到它…」 (older wording 「单独的区域(…)」) → MapView.separate_blocks
ARK70_ISLAND_ON = True
_ISLAND_RE = re.compile(r"(?:不相连的区域|单独的区域)\((\d+)个节点:[^;；]*[;；]\s*位置\s*((?:\[[^\]]*\]\s*)+)\)")


def _pond_layout(mv: MapView) -> None:
    """Match the complete visible pond, including every empty cell and every edge."""
    g = mv.grid
    if (not g or len(g.cells) not in (6, 9, 10, 16) or not g.cells.get((0, 0), "").startswith("★")
            or not mv.player_xy or mv.marker_missing or mv.panel_covers_map or mv.separate_blocks
            or mv.floor_grid or mv.template or mv.offscreen_count or mv.exits):
        return
    x0 = min(x for x, _ in g.cells)
    y0 = min(y for _, y in g.cells)
    if len(g.cells) == 6:
        # The straight pond must fit on screen with room for another tile on
        # both sides. A cropped section of a larger grid is not a floor.
        s = mv.spacing_px or 0
        px, py = mv.player_xy
        if (not 95 <= s <= 109 or mv.zoomed or mv.zoom_incomplete or mv.selected
                or px + x0*s < 2*s or px + (x0+5)*s > 1280-2*s or not 240 <= py <= 445
                or any(not n.linked or n.rel not in g.cells for n in mv.nodes)):
            return
        name, width = "黑潭横排六格", 6
        cells = {(x0+x, 0) for x in range(width)}
        edges = {((x, 0), (x+1, 0)) for x in range(x0, x0+5)}
    elif len(g.cells) == 9:  # 0860–0872
        name, width = "黑潭三横道", 3
        cells = {(x0+x, y0+y) for x in range(3) for y in range(3)}
        edges = {((x, y), (x+1, y)) for x, y in cells if x < x0+2}
        edges.update(((x, y), (x, y+1)) for x, y in cells if x != x0+1 and y < y0+2)
        # A second nine-cell layout also links both sides of the centre vertically.
        middle = {((x0+1, y), (x0+1, y+1)) for y in (y0, y0+1)}
        if g.edges == edges | middle:
            name = "黑潭九宫格"
            edges.update(middle)
    elif len(g.cells) == 16:
        # 全知者盲区: three full rows and a single entrance below the centre.
        name, width = "黑潭十六格", 5
        cells = {(x0+x, y0+y) for y in range(3) for x in range(5)}
        cells.add((x0+2, y0+3))
        edges = {((x, y), b) for x, y in cells
                 for b in ((x+1, y), (x, y+1)) if b in cells}
    else:  # 1228–1230, upper right tip and a four-cell base
        name, width = "黑潭三角形", 4
        cells = {(x0+x, y0+y) for y in range(4) for x in range(3-y, 4)}
        edges = {((x, y), b) for x, y in cells
                 for b in ((x+1, y), (x, y+1)) if b in cells}
    if cells != g.cells.keys() or edges != g.edges:
        return
    mv.floor_grid = T.GridMap(dict(g.cells), edges, g.cols, g.rows)
    mv.floor_rows, mv.floor_cols = len({y for _, y in cells}), width
    mv.offscreen_count, mv.floor_node_count = 0, len(cells)
    mv.template, mv.template_fit, mv.template_me = name, "吻合", (-x0, -y0)


def parse_map(info: list[str]) -> MapView:
    info = [line.replace("送別仪式", "送别仪式") for line in info]
    # Standalone node labels only. Never infer the stage name or change an emergency node.
    info = [re.sub(r"(?<![\u4e00-\u9fff])作誠(?=@|\s|─|$)", "作战", line) for line in info]
    mv = MapView()
    nodes: dict[Rel, MapNode] = {}
    order: list[Rel] = []

    def put(n: MapNode) -> None:
        if n.rel not in nodes:
            order.append(n.rel)
        nodes[n.rel] = n

    blocks = grid_blocks(info)
    for _, block in blocks:
        indent = len(block[0]) - len(block[0].lstrip(" "))
        g = parse_grid(block)
        if indent == 0 and mv.grid is None:
            mv.grid = g
        elif indent > 0 and mv.floor_grid is None:
            mv.floor_grid = g
    nomarker_items: list[MapNode] = []
    for ln in info:
        if ARK70_ISLAND_ON and ("不相连的区域" in ln or "单独的区域" in ln):
            for bm in _ISLAND_RE.finditer(ln):            # ark #63/#70: the 熄日余径 island (no edges, outside the layout)
                rels = []
                for lab in re.findall(r"\[([^\]]*)\]", bm.group(2)):
                    try:
                        rels.append(parse_rel(lab))
                    except ValueError:
                        continue
                if rels and tuple(rels) not in mv.separate_blocks:
                    mv.separate_blocks.append(tuple(rels))
        if (m := _POS_RE.match(ln)):
            mv.player_xy = _xy(m.group(1), m.group(2))
            mv.spacing_px = int(m.group(3))
        elif ln.startswith("节点(名字@点击坐标"):
            for it in _NODE_ITEM.finditer(ln.split("): ", 1)[1] if "): " in ln else ln):
                lab, kind = canonical_label(it.group(1))
                put(MapNode(rel=parse_rel(it.group(4)), label=lab, kind=kind, xy=_xy(it.group(2), it.group(3)),
                            steps=int(it.group(5)), route=it.group(6), linked=True))
        elif ln.startswith("连线没看清"):
            for it in _UNLINKED_ITEM.finditer(ln.split("): ", 1)[1] if "): " in ln else ln):
                lab, kind = canonical_label(it.group(1))
                rel = parse_rel(it.group(4))
                if rel not in nodes:
                    put(MapNode(rel=rel, label=lab, kind=kind, xy=_xy(it.group(2), it.group(3)), linked=False))
        elif ln.startswith("地图节点(没找到当前位置标记"):
            mv.marker_missing = True
            body = ln.split("): ", 1)[1] if "): " in ln else ln
            body = body.split(" | ", 1)[0]
            for it in re.finditer(r"(\S+?)@(\d+),(\d+)", body):
                lab, kind = canonical_label(it.group(1))
                nomarker_items.append(MapNode(rel=(0, 0), label=lab, kind=kind, xy=_xy(it.group(2), it.group(3)),
                                              linked=False, source="nomarker"))
        elif "这是放大视图" in ln:
            mv.zoomed = True
        elif ln.startswith("⚠ 放大视图且有节点没显示完"):
            mv.zoomed = True
            mv.zoom_incomplete = True
        elif ln.startswith("右侧面板遮住了一部分地图"):
            mv.panel_covers_map = True
        elif ln.startswith("出口(险路尽头/恶敌)不在当前画面"):
            mv.exits_offscreen_note = True
        elif ln.startswith("画面提示: "):
            mv.hint = ln[len("画面提示: "):]
        elif ln.startswith("⚠这个节点在实托邦范围内"):
            mv.selected_utopia = True                      # v10 UT-05 (ark arkinfo L3112)
        elif ln.startswith("实托邦覆盖的节点(按地图上的雾边认的;"):
            match = re.search(r"理想源=[^\[]+\[(脚下|0|[←→↑↓\d]+)\], 打赢它就消除; 离它([23])格内", ln)
            if match:
                rel = (0, 0) if match[1] == "脚下" else parse_rel(match[1])
                mv.utopia_outline = (*rel, int(match[2]))
        elif ln.startswith("整层地图"):
            tm = _TEMPLATE_ME_RE.search(ln)
            if tm and TEMPLATE_ME_ON:                      # ark #64: my cell in the layout (row, col from 0)
                mv.template_me = (int(tm.group(2)), int(tm.group(1)))
            fm = _FLOOR_RE.match(ln)
            if fm:
                mv.template, mv.template_fit = fm.group(1), fm.group(2)
                mv.floor_rows, mv.floor_cols = int(fm.group(4)), int(fm.group(5))
                start = re.search(r"版型起点:\s*行(\d+)\s*列(\d+)", ln)
                if (start and mv.template_fit == "吻合" and mv.template_me is not None
                        and int(start[1]) < mv.floor_rows and int(start[2]) < mv.floor_cols):
                    mv.template_start = (int(start[2]), int(start[1]))
                mv.floor_node_count, mv.offscreen_count = int(fm.group(6)), int(fm.group(7))
                for seg in _segments(fm.group(8) or ""):
                    em = _EXIT_ITEM.match(seg)
                    if not em:
                        continue
                    mv.exits.append(ExitInfo(
                        kind=NodeKind.BOSS if em.group(1).startswith("险路恶敌") else NodeKind.DEAD_END,
                        rel=parse_rel(em.group(2)), steps=_int(em.group(3)), route=em.group(4) or "",
                        reachable=em.group(3) is not None,
                        xy=_xy(em.group(5), em.group(6)) if em.group(5) else None, ap_short=bool(em.group(7))))
        elif (m := _NEAREST_RE.match(ln)):
            mv.nearest_exit = NearestExit(name=m.group(1), steps=int(m.group(2)), xy=_xy(m.group(4), m.group(5)),
                                          partial=bool(m.group(3)))
        elif ln.startswith("已选节点: "):
            mv.selected = parse_selected(ln)
        elif (m := _BRIEF_RE.match(ln)):
            mv.stage_brief = StageBrief(name=m.group(1), enemies=int(m.group(2)), elites=(m.group(3) or "").strip(),
                                        others=(m.group(4) or "").strip())
        elif ln.startswith("选择移动方式面板: "):
            mv.move_panel = parse_move_panel(ln)
    if mv.spacing_px and mv.spacing_px > 130:
        mv.zoomed = True
    # cells only the lattices know (empty junctions, unlisted labels, full-floor '？'/'出口?')
    for src, g in (("view", mv.grid), ("floor", mv.floor_grid)):
        if g is None:
            continue
        for rel, txt in sorted(g.cells.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            if rel in nodes or txt.startswith("★"):
                continue
            lab, kind = canonical_label(txt)
            put(MapNode(rel=rel, label=lab, kind=kind, xy=None, linked=True, source=src))
    for ln in info:
        if ln.startswith("节点徽记"):
            body = ln.split("): ", 1)[1] if "): " in ln else ln
            body = body.split(" | ", 1)[0]
            for it in _BADGE_ITEM.finditer(body):
                rel = parse_rel(it.group(2))
                if rel in nodes:
                    nodes[rel].badge = it.group(4)
                else:
                    lab, kind = canonical_label(it.group(1))
                    put(MapNode(rel=rel, label=lab, kind=kind, steps=_int(it.group(3)), badge=it.group(4)))
    mv.nodes = [nodes[r] for r in order] + nomarker_items
    for n in mv.nodes:
        if n.kind == NodeKind.PATH_EXIT and n.source != "nomarker":
            mv.exits.append(ExitInfo(kind=NodeKind.PATH_EXIT, rel=n.rel, steps=n.steps, route=n.route,
                                     reachable=n.steps is not None, xy=n.xy))
    if any(re.match(r"^步骤/位置=未萌生的摇篮(?:\s|$)", line) for line in info):
        _pond_layout(mv)
    return mv


def parse_selected(ln: str) -> SelectedNode:
    m = _SELECTED_RE.match(ln)
    if not m:
        body = ln[len("已选节点: "):]
        return SelectedNode(desc=body)
    cost = m.group(5)
    return SelectedNode(kind_text=m.group(1).strip(), name=m.group(2).strip(), desc=(m.group(3) or "").strip(),
                        go_label=m.group(4), go_cost=abs(int(cost)) if cost and cost != "?" else None,
                        go_xy=_xy(m.group(6), m.group(7)) if m.group(6) else None,
                        unreachable=m.group(8), intel_xy=_xy(m.group(9), m.group(10)) if m.group(9) else None)


def go_cost_reading(raw: Optional[int], expected: Optional[int] = None) -> tuple[Optional[int], str]:
    """The AP cost to trust from a node panel's 「X前往(行动力-N)」 (LIVE_RUN_GAPS #8, v0.2).

    ark reads the AP icon right after the digit as one more digit: the live panel showed 「步行前往(行动力-1)」 and
    ark printed 「步行前往(行动力-12)」 (raw OCR word `-12@1121,554`, logs/20261110-175848/raw/0023_map.txt).  N comes
    only from 「行动力-N」; a two-digit N (≥10) is accepted as its leading digit only when that digit is exactly the
    planned cost — the trailing digit is the icon.  Anything else is returned unchanged, so the hop check STOPs on the
    mismatch (no guessing without a plan).  Returns (cost, note); note is non-empty when the reading was corrected."""
    if raw is None or raw < 10 or expected is None:
        return raw, ""
    s = str(int(raw))
    if len(s) == 2 and int(s[0]) == int(expected) and int(expected) > 0:
        return int(s[0]), (f"面板读成「行动力-{raw}」, 按计划的 -{s[0]} 处理(行动力图标被 OCR 成数字 {s[1]}; "
                           f"LIVE_RUN_GAPS #8, ark RV-1)")
    return raw, ""


def parse_move_panel(ln: str) -> MovePanel:
    mp = MovePanel()
    for seg in _segments(ln[len("选择移动方式面板: "):]):
        if (m := _MOVE_ITEM.match(seg)):
            mp.options.append(MoveOption(name=m.group(1).strip(), loaded=bool(m.group(2)), uses_left=_int(m.group(3)),
                                         effect=m.group(4).strip(), xy=_xy(m.group(5), m.group(6))))
        elif (m := re.match(r"^直接耗尽行动力@(\d+),(\d+)", seg)):
            mp.exhaust_xy = _xy(m.group(1), m.group(2))
        elif seg.startswith("面板提示: "):
            mp.hint = seg[len("面板提示: "):]
        elif seg.startswith("列表能上下滑"):
            mp.scrollable = True
    return mp


# ----------------------------------------------------------------------------------------------------------
# scout / mapscan output
# ----------------------------------------------------------------------------------------------------------
_SCOUT_HEAD = re.compile(r"^scout (\d+)个节点")
_SCOUT_ITEM = re.compile(r"^\s+(\S+?)@(\d+),(\d+)\((?:(\d+)步|无路线)\): (.*)$")


# v10 H3-3 (HANDOFF §0/§3.3, LRG #77 #64): ark #41 prints 「(零件箱写 6/12, 数目对不上: 再 `ark parts` 一次…)」 — the
# colon inside that note broke the old regex (→ None → parts disabled for the rest of the run).  The box group is
# optional; ✓/✗ optional; any 「, …」 note inside the parentheses is skipped.
_PARTS_HEAD = re.compile(r"parts (\d+)件(?: \(零件箱写 (\d+)/(\d+)(?: ?([✓✗]))?(?:,[^)]*)?\))?(?: \[\d+ms\])?: (.*)$")
_PARTS_SEG = re.compile(r"^(.+?)(?:×(\d+))?(?:\(估价(\d+)\))?$")
_PARTS_NOT_PART = ("装载中",)


def _parts_non_part(name: str, value: Optional[int]) -> bool:
    """ark also lists non-part tokens (险路尽头, 装载中): no (估价n) and a known node label / 装载中."""
    if value is not None:
        return False
    n = norm(name)
    if n in _PARTS_NOT_PART:
        return True
    try:
        k = T.node_kind(n)
    except Exception:                          # noqa: BLE001
        return False
    return k is not None and k != NodeKind.UNREAD


def parse_parts(text: str) -> Optional[dict]:
    """ark #34 `parts` (零件清点, user 「要能准确识别自己拥有的全部零件，用来做路径规划」):
    {count, box_count, box_cap, ok, mismatch, items: [(name, value)] one per part (×n expanded)}; None when absent."""
    for ln in (text or "").splitlines():
        m = _PARTS_HEAD.search(ln.strip())          # run 24: inside a script the line may carry an 「ok parts …」 prefix
        if not m:
            continue
        items = []
        ignored_labels = 0
        for seg in _segments(re.sub(r"\s*\[\d+ms\]\s*$", "", m.group(5))):   # 「ok parts … [Nms]」 suffix
            sm = _PARTS_SEG.match(seg.strip().removesuffix("(估价)"))
            if not sm or not sm.group(1).strip():
                continue
            name, val = sm.group(1).strip(), _int(sm.group(3))
            if _parts_non_part(name, val):
                if not sm.group(2) and name in T.NODE_LABELS:
                    ignored_labels += 1
                continue
            items += [(name, val)] * (int(sm.group(2)) if sm.group(2) else 1)
        count = int(m.group(1))
        box_count = _int(m.group(2))
        box_cap = _int(m.group(3))
        mismatch = (box_count is not None and box_count != len(items)) or count != len(items) or "数目对不上" in ln
        # Map text behind the box can be counted as an extra card. Only
        # reconcile exact node labels when the HUD and all priced cards agree.
        if (ignored_labels and count == len(items) + ignored_labels and box_count == len(items)
                and items and all(value is not None for _,value in items)):
            mismatch = False
        return {"count": count, "box_count": box_count, "box_cap": box_cap, "ok": not mismatch,
                "mismatch": mismatch, "items": items}
    return None


def parse_scout_coverage(text: str) -> Optional[bool]:
    """ark #18 「本层节点覆盖」 line at the end of `scout` (user 2026-11-12 「在每层做路线决策之前都要看所有的节点」):
    True = 「✓ 这一层的节点都看过了」, False = 「⚠ 还没看全」, None = no coverage line (older arkd)."""
    for ln in (text or "").splitlines():
        if "本层节点覆盖" in ln:
            if "✓ 这一层的节点都看过了" in ln:
                return True
            if "还没看全" in ln:
                # run 23 F3 (2026-11-13): all 29 nodes seen (template matched), the only unread one was 「只看到类型
                # 没点开: 未知的凶戾」 — an unknown node's panel shows nothing beyond its type → counts as read.  Any
                # other gap (a named node not read, nodes off-screen) stays 「没看全」
                m = re.search(r"只看到类型没点开\d+个: ([^→;；]+)", ln)
                names = [x.strip() for x in re.split(r"[、,，]", m.group(1)) if x.strip()] if m else []
                others = re.sub(r"只看到类型没点开\d+个: [^→;；]+", "", ln.split("→")[0])   # ark's hint after → repeats 「点了没读到」
                if names and all(n.startswith("未知的") for n in names) and "点了没读到" not in others                         and not re.search(r"画面外还有[1-9]", ln):
                    return True
                return False
            if "△ 没法核对" in ln:                          # ark #21 mapscan: every direction dragged → plan with it
                return True
    return None


def parse_link_check(text: str) -> Optional[bool]:
    """ark #63 mapscan 「本层连线核对(版型 …): 节点 a/b, 连线 c/d … → ✓ / ⚠ 见上」 (user 2026-11-14 「对于这种地图一定
    要识别所有节点和路径，包括空节点」): True = ✓ every node and link of the floor's layout read, False = ⚠, None = no
    line (no layout decided / older arkd)."""
    for ln in (text or "").splitlines():
        if "本层连线核对" in ln:
            if "→ ✓" in ln or "→✓" in ln:
                return True
            if "⚠" in ln:
                return False
    return None


def checked_mapscan(text: str, grid: Optional[GridMap], nodes: list[MapNode]) -> bool:
    """Check the actual lattice consumed by routing against the scanner's independent listings."""
    if not grid or (0, 0) not in grid.cells or parse_link_check(text) is not True:
        return False
    lines = [line.strip() for line in text.splitlines()]
    edge_line = next((line for line in lines if line.startswith("全部连线(")), "")
    count = re.match(r"全部连线\((\d+)条", edge_line)
    rel = r"(0|[←→↑↓\d]+)"
    pairs = re.findall(r"\[" + rel + r"\]—\[" + rel + r"\]", edge_line)
    listed = {T.sorted_edge(parse_rel(a), parse_rel(b)) for a, b in pairs}
    if not count or len(pairs) != len(listed) or len(listed) != int(count[1]) or listed != grid.edges:
        return False
    empties = next((line for line in lines if line.startswith("空节点(")), "")
    # The lattice, the named rows and the empty-node list must agree on
    # identity as well as coordinates. A set alone hides duplicate OCR rows.
    blank = [parse_rel(pos) for pos in re.findall(r"○\[" + rel + r"\]", empties)]
    declared = re.search(r"(\d+)个", empties)
    if ((declared and len(blank) != int(declared[1]))
            or any(grid.cells.get(c) != "○" for c in blank)
            or any(grid.cells.get(n.rel) != n.label for n in nodes)):
        return False
    cells = {(0, 0), *blank, *(n.rel for n in nodes)}
    if len(cells) != 1 + len(blank) + len(nodes):
        return False
    return cells == set(grid.cells) and all(a in cells and b in cells for a, b in listed)


def parse_scout(text: str) -> list[NodeDetail]:
    out: list[NodeDetail] = []
    started = False
    for ln in (text or "").splitlines():
        if _SCOUT_HEAD.match(ln.strip()):
            started = True
            continue
        if not started:
            continue
        m = _SCOUT_ITEM.match(ln)
        if not m:
            if ln.strip() and not ln.startswith(" "):
                started = False
            continue
        lab, _ = canonical_label(m.group(1))
        nd = NodeDetail(label=lab, xy=_xy(m.group(2), m.group(3)), steps=_int(m.group(4)))
        rest = m.group(5)
        if rest.startswith("点了没有出现详情"):
            out.append(nd)
            continue
        segs = _segments(rest)
        for segment in segs[1:]:
            pos = re.fullmatch(r"位置(0|[←→↑↓\d]+)(?: 路线[←→↑↓]+)?", segment)
            if pos and (pos[1] == "0" or _REL_RE.fullmatch(pos[1])):
                nd.rel = parse_rel(pos[1])
        kn = segs[0]
        if "·" in kn:
            nd.kind_text, nd.name = (x.strip() for x in kn.split("·", 1))
        else:
            nd.name = kn.strip()
        nd.kind_text = "" if nd.kind_text == "?" else nd.kind_text
        nd.name = "" if nd.name == "?" else nd.name
        tail = segs[-1] if len(segs) > 1 else ""
        mid = segs[1:-1] if len(segs) > 2 else []
        gm = re.search(r"(\S*前往)\(行动力(-?\d+|\?)[^)]*\)$", tail)
        if gm:
            nd.go_label = re.sub(r"^-?\d+\s*", "", gm.group(1)) or gm.group(1)
            nd.go_cost = abs(int(gm.group(2))) if gm.group(2) != "?" else None
            nd.reachable = True
        elif tail.startswith("当前不能直接前往"):
            nd.reachable = False
        elif tail:
            mid.append(tail)
        nd.desc = " | ".join(mid)
        out.append(nd)
    return out


_MAPSCAN_HEAD = re.compile(r"^mapscan: 合并了(\d+)个视野, 共(\d+)个有内容的节点")
_MAPSCAN_ITEM = re.compile(r"(\S+?)\[([^\]]*)\]\((?:(\d+)步:([↑↓←→]*)|连线没看清)\)")


def parse_mapscan(text: str) -> tuple[Optional[GridMap], list[MapNode]]:
    lines = (text or "").splitlines()
    grid: Optional[GridMap] = None
    nodes: list[MapNode] = []
    blocks = grid_blocks(lines)
    if blocks:
        grid = parse_grid(blocks[0][1])
    for ln in lines:
        s = ln.strip()
        if grid is not None and s.startswith("全层徽记逐格:"):
            for rel, badge in re.findall(r"\[(0|[←→↑↓\d]+)\]=(无|兽头|橡果|人形|其他)", s):
                grid.badge_reads[parse_rel(rel)] = badge
        if grid is not None and s.startswith("面板确认实托邦影响:"):
            grid.utopia_panel_cells.update(parse_rel(rel) for rel in re.findall(r"\[(0|[←→↑↓\d]+)\]", s))
        if grid is not None and s.startswith("全层实托邦: 理想源["):
            outline = re.search(r"理想源\[(0|[←→↑↓\d]+)\] 半径([23])", s)
            if outline:
                grid.utopia_outline = (*parse_rel(outline[1]), int(outline[2]))
        elif grid is not None and s.startswith("全层实托邦: 多视野冲突"):
            grid.utopia_outline_conflict = True
        if s.startswith("节点[相对位置](步数:路线): "):
            for it in _MAPSCAN_ITEM.finditer(s.split(": ", 1)[1]):
                lab, kind = canonical_label(it.group(1))
                nodes.append(MapNode(rel=parse_rel(it.group(2)), label=lab, kind=kind, steps=_int(it.group(3)),
                                     route=it.group(4) or "", linked=it.group(3) is not None, source="mapscan"))
    return grid, nodes


# ----------------------------------------------------------------------------------------------------------
# other payloads
# ----------------------------------------------------------------------------------------------------------
_EVENT_RE = re.compile(r"^不期而遇事件=([^|]+?) \| (.*)$")
_OPTION_RE = re.compile(r"选项(\d+) (.+?)@(\d+),(\d+)(?= \||$)")


# Confirmed three-row layouts, in screen order. A fourth option would shift
# this centered stack. Never use the library's visible subset alone as proof.
_EVENT_STACKS = {
    ("无人商店", "搬一个大桶", "搬两个小桶", "先撬开木桶再说！"),
    ("回滚文明", "复原藏品", "复原零件", "离开"),
    ("溯源", "发动引擎规避风险", "或许该挑选一下", "不应该冒进"),
    ("沉重的契约", "上去帮个小忙", "推翻石磨", "不关我的事"),
    ("线人", "我受雇于梅兰德", "我是一名独立探险家", "我是联合政府派来的"),
    ("湖中仙女", "拿出诚意", "休想骗我", "离开"),
    ("湖中仙女", "继续拿出诚意", "休想骗我", "离开"),
    ("未涉足之树", "尝试探索树的内部", "尝试探索树的源头", "休息"),
    ("险路尽头", "说服同伴", "召集同伴", "离开黑池"),
}


def _complete_event_stack(ev, info):
    names = [o.title for o in ev.options]
    if ((ev.title, *names) not in _EVENT_STACKS or ev.confirm_xy
            or any("列表没有完全显示" in line or "被卷上去" in line or "标题被挡住" in line
                   or "下面还有" in line for line in info)
            or event_library_titles(info) != names):
        return False
    return all(o.index == i and not o.selected and o.effect and o.xy
               and 800 <= o.xy[0] <= 1140 and abs(o.xy[1] - y) <= 7
               for i, (o, y) in enumerate(zip(ev.options, (156, 321, 486)), 1))


def _visible_event_effects(ev, info):
    """Remove a known icon or restore the last glyph only with an exact library row.

    Keep the item, counts and the raw option from the screenshot. No hidden
    choice or payment can be inferred from the static event catalogue.
    """
    if ev.title not in ("掠夺成性", "溯源"):
        return
    lines = [s for s in info if s.startswith("事件库(游戏数据里的完整效果): ")]
    if len(lines) != 1:
        return
    rows = lines[0].split(": ", 1)[1].split(" | ")
    if len(rows) != len(ev.options) or event_library_titles(info) != [o.title for o in ev.options]:
        return
    for opt, row in zip(ev.options, rows):
        if (not opt.selected and opt.effect.startswith("天 ")
                and (ev.title, opt.title, opt.effect[2:]) in (
                    ("掠夺成性", "放弃金块", "寡不敌众"), ("溯源", "不应该冒进", "多一事不如少一事"))
                and row == f"选项{opt.index}={opt.title}: {opt.effect[2:]}"):
            opt.effect = opt.effect[2:]
    full = "消耗零件箱里的1件加工品，进入黑潭"
    if (ev.title == "溯源" and [o.title for o in ev.options] == ["发动引擎规避风险","或许该挑选一下","不应该冒进"]
            and _complete_event_stack(ev, info)
            and rows[:2] == [f"选项{o.index}={o.title}[消耗零件]: {full}" for o in ev.options[:2]]
            and re.fullmatch(full + r" ·[^\s·]+", ev.options[0].effect)
            and re.fullmatch(full[:-1] + r" ·[^\s·]+", ev.options[1].effect)):
        ev.options[1].effect = full + ev.options[1].effect[len(full)-1:]


def parse_event(info: list[str]) -> EventPage:
    ev = EventPage(title="")
    for ln in info:
        if (m := _EVENT_RE.match(ln)):
            ev.title = m.group(1).strip()
            body = m.group(2)
            for om in _OPTION_RE.finditer(body):
                raw = om.group(2)
                if ev.title == "桑尼的邀请":
                    raw = raw.replace("唱一首搖篮曲", "唱一首摇篮曲")
                title, eff, sel = _split_title_effect(raw)
                # Both dot glyphs separate a reward icon from its item name.
                eff = eff.replace(" ・", " ·")
                # The animated icon at this specific spring option OCRs as 口.
                if (ev.title, title, eff) == ("金色凝滞", "向泉水许愿", "口 获得3希望"):
                    eff = "获得3希望"
                if ev.title == "无人商店":
                    if title in ("搬一个大桶", "搬两个小桶", "推装着轮子的巨大木桶"):
                        eff = re.sub(r"^[一国] +(?=获得1件收藏品 )", "", eff)
                    elif title in ("先撬开木桶再说！", "先撬开木桶再说!"):
                        title = "先撬开木桶再说！"
                        if eff == "“朋 消耗4源石锭，换一批更高级的收藏品":
                            eff = "消耗4源石锭，换一批更高级的收藏品"
                ev.options.append(EventOption(index=int(om.group(1)), title=title, effect=eff, raw=raw,
                                              xy=_xy(om.group(3), om.group(4)), selected=sel))
            if (cm := re.search(r"已选中一个选项, 确认: tap (\d+),(\d+)", body)):
                ev.confirm_xy = _xy(cm.group(1), cm.group(2))
        elif ln.startswith("事件描述: "):
            ev.description = ln[len("事件描述: "):]
    # The animated pool can yield a stray glyph above the actual title.
    if (len(ev.title) <= 1 and (ev.description or "").startswith("险路尽头你在密林中发现了一处黑色的池塘")
            and {"说服同伴", "召集同伴"}.issubset(o.title for o in ev.options)):
        ev.title, ev.description = "险路尽头", ev.description[len("险路尽头"):]
    if EVENT_LIB_TITLES:
        complete_cut_titles(ev, info)
        _visible_event_effects(ev, info)
    if MJ2_HIDDEN_OPT_ON and ev.options:
        add_hidden_above(ev, info)
    if ev.options and max(o.xy[1] for o in ev.options) >= 480:
        ev.maybe_more_below = not _complete_event_stack(ev, info)
    return ev


# GAP-MJ2-05 (丶明久 BV1wFxs66EYs E18 `004771000` 五层回滚文明: 「选项列表没有完全显示: 上面还有一个被卷上去的选项「复原藏品」(标题在
# 画面外 …)」 — only 复原零件 / 离开 were listed, so the pilot left although 囊中骨 was tradable): an option ark names as rolled
# up above the list is added as an off-screen option (index 0, xy (0,0) = policy_events._merged_only: never tapped;
# option_decision scrolls the list down to it, 「目标选项在上方, 先下滑」).  A rolled-up row without a 「title」 is not added.
MJ2_HIDDEN_OPT_ON = True
_HIDDEN_ABOVE_RE = re.compile(r"上面还有一个被卷上去的选项「([^」]+)」")


def add_hidden_above(ev: EventPage, info: list[str]) -> None:
    have = {norm(o.title) for o in ev.options}
    for ln in info or []:
        for m in _HIDDEN_ABOVE_RE.finditer(ln or ""):
            t = m.group(1).strip()
            if t and norm(t) not in have:
                ev.options.insert(0, EventOption(index=0, title=t, effect="", raw=f"{t}(上面被卷上去, 不在画面上)",
                                                 xy=(0, 0)))
                have.add(norm(t))


# ark #59 (BUG-PM-01 complement): a covered title is cut on the option row (险路尽头 「说服」 「召集同」, 金色凝滞 「向泉」);
# the event-library line has it whole: 「事件库(游戏数据里的完整效果): 选项1=说服同伴: … | 选项1=向泉水许愿(画面上的标题
# 被挡住, 只读到“向泉”): 获得3希望」.  An on-screen title that is a strict prefix of exactly ONE library title becomes that
# title (the option's raw text keeps what was read).
EVENT_LIB_TITLES = True                      # module switch
_LIB_ITEM_RE = re.compile(r"选项(\d+)=([^:：|]+?)(?:\[[^\]]*\])?(?:\(画面上的标题被挡住[^)]*\))?(?:[:：]|\s*\||$)")


def event_library_titles(info: list[str]) -> list[str]:
    for ln in info or []:
        if ln.startswith("事件库"):
            body = ln.split("): ", 1)[1] if "): " in ln else ln
            return [m.group(2).strip() for m in _LIB_ITEM_RE.finditer(body) if m.group(2).strip()]
    return []


def complete_cut_titles(ev: EventPage, info: list[str]) -> None:
    lib = event_library_titles(info)
    if not lib:
        return
    for o in ev.options:
        t = norm(o.title)
        if not t or any(norm(x) == t for x in lib):
            continue
        hits = [x for x in lib if norm(x).startswith(t) and len(norm(x)) > len(t)]
        if len(hits) == 1:
            o.title = hits[0]


# Integration v0.3 (IT3-3): ark does not list an event option whose title sits at the very top of the option column
# (live run 7: 险路尽头 0088 「说服同伴@922,74」 and 0149 「说服同伴@923,72」, with 召集同伴@237 listed as 选项1).  It
# is the first option, so no swipe brings it lower; after the event_scan's up-swipe it is off screen and the
# pilot stopped (0150: （手动操作偏好） not on the page).  Known titles of such events are taken from THIS
# frame's OCR (text and xy, H-08) when they sit above the listed options in the same column.
CUT_OPTION_TITLES = {"险路尽头": ("说服同伴", "召集同伴", "帮助倒下的探险家同伴")}


def recover_cut_options(ev: EventPage, texts: list) -> None:
    known = {norm(k) for k in CUT_OPTION_TITLES.get((ev.title or "").strip(), ())}
    if not known or not ev.options:
        return
    have = {norm(o.title) for o in ev.options}
    xs = [o.xy[0] for o in ev.options]
    top = min(o.xy[1] for o in ev.options)
    for t in sorted(texts or [], key=lambda u: -u.y):
        tt = norm(t.t)
        if tt not in known or tt in have:
            continue
        if not (55 <= t.y <= top - 40) or min(abs(t.x - x) for x in xs) > 120:
            continue
        eff = "".join(u.t for u in sorted(texts, key=lambda u: u.y)
                      if 0 < u.y - t.y < min(top - t.y - 20, 100) and abs(u.x - t.x) <= 260 and norm(u.t) not in known)
        ev.options.insert(0, EventOption(index=0, title=t.t.strip(), effect=eff, raw=f"{t.t.strip()}({eff})",
                                         xy=(int(t.x), int(t.y))))
        have.add(tt)


_SHOP_RE = re.compile(r"^商店=([^(| ]+)(?:\(([^)]*)\))? (购买页|售卖页\(卖出自己的东西\))(?: \| 持有源石锭(\d+))? \| "
                      r"(?:商品|可卖): (.*)$")
_SHOP_ITEM = re.compile(r"^(.+?) (?:(卖出\+)?(\d+)锭|(售罄|价格被遮住|价格未读到))@(\d+),(\d+)$")
_BUTTON = re.compile(r"(\S+?)@(\d+),(\d+)")


def parse_shop(info: list[str]) -> ShopPage:
    sp = ShopPage(name="")
    effects: dict[str, str] = {}
    for ln in info:
        if (m := _SHOP_RE.match(ln)):
            sp.name, sp.keeper = m.group(1), m.group(2) or ""
            sp.kind = "strange" if sp.name.startswith("诡意行商") else "secret" if sp.name.startswith("秘境行商") else "other"
            if sp.kind == "other" and sp.name.endswith("行商"):
                # run 24 F2 (2026-11-13): 「商店=行商(机械师)」 — the title was not read; the 诡意行商 is always 古怪商人坎诺特,
                # the 秘境行商 (黄店) keeper varies (机械师 …) → a 行商 with another keeper is the 黄店
                sp.kind = "strange" if "坎诺特" in (sp.keeper or "") else "secret"
            sp.tab = "buy" if m.group(3) == "购买页" else "sell"
            sp.ingots = _int(m.group(4))
            for seg in _segments(m.group(5)):
                im = _SHOP_ITEM.match(seg)
                if not im:
                    continue
                st = {"售罄": "sold_out", "价格被遮住": "price_hidden", "价格未读到": "price_unread"}.get(im.group(4) or "", "ok")
                sp.items.append(ShopItem(name=im.group(1).strip(), price=_int(im.group(3)), status=st,
                                         sell=bool(im.group(2)) or sp.tab == "sell", xy=_xy(im.group(5), im.group(6))))
            continue
        if ln.startswith("商品效果(游戏数据): "):
            for seg in _segments(ln[len("商品效果(游戏数据): "):]):
                if ": " in seg:
                    k, v = seg.split(": ", 1)
                    effects[k.strip()] = v.strip()
            continue
        if not sp.name:
            continue
        for seg in _segments(ln):
            if seg.startswith("买得起: "):
                sp.affordable = seg[len("买得起: "):].split()
            elif seg.startswith("下一行还有: "):
                sp.next_row = seg[len("下一行还有: "):].split(" (", 1)[0].split()
            elif seg.startswith("投资: "):
                if (bm := re.search(r"余额(\d+)@(\d+),(\d+)", seg)):
                    sp.investment_balance = int(bm.group(1))
                    sp.investment_xy = _xy(bm.group(2), bm.group(3))
            elif seg.startswith("种子培育: "):
                if (bm := re.search(r"开始培育@(\d+),(\d+)", seg)):
                    sp.seed_xy = _xy(bm.group(1), bm.group(2))
            elif seg.startswith("按钮: "):
                for bm in _BUTTON.finditer(seg[len("按钮: "):]):
                    name, xy = bm.group(1), _xy(bm.group(2), bm.group(3))
                    if name.startswith("刷新"):
                        sp.refresh_xy = xy
                        if (cm := re.search(r"花费(\d+)锭", name)):
                            sp.refresh_cost = int(cm.group(1))
                    elif name == "售卖页签":
                        sp.sell_tab_xy = xy
                    elif name == "购买页签":
                        sp.buy_tab_xy = xy
                    elif name == "批量出售":
                        sp.batch_sell_xy = xy
                    elif name == "离开":
                        sp.leave_xy = xy
                    elif name == "试探性碰碰商品":
                        sp.poke_xy = xy
    for it in sp.items:
        it.effect = effects.get(it.name, "")
        it.affordable = (it.name in sp.affordable) if sp.tab == "buy" and sp.affordable is not None else None
    return sp


_SHOPCONF_RE = re.compile(r"^(购买|出售)确认弹窗: (.+?)(?: (?:花费|卖得)(\d+)锭)?(?: \| 确认(?:购买|出售)@(\d+),(\d+))?"
                          r"(?: \| 算了@(\d+),(\d+))?$")


_ELIGIBLE_RE = re.compile(r"你有\s*(\d+)\s*名可以生效的干员")
_NO_ELIGIBLE_RE = re.compile(r"(?:暂无|没有)\s*可以生效")


def eligible_count(lines: list[str]) -> Optional[int]:
    """LRG #23 / #29⑨: N of 「你有N名可以生效的干员」 on the buy popup (新典训 / 券); 0 for 「暂无/没有可以生效」."""
    for ln in lines:
        if (m := _ELIGIBLE_RE.search(ln or "")):
            return int(m.group(1))
    if any(_NO_ELIGIBLE_RE.search(ln or "") for ln in lines):
        return 0
    # OCR may cut 「你有」「0」「名可以生效的干员」 into separate boxes (verify 2026-11-11, LRG #23): join them once
    joined = "".join(re.sub(r"@\d+,\d+", "", ln or "") for ln in lines)
    if (m := _ELIGIBLE_RE.search(joined)):
        return int(m.group(1))
    if _NO_ELIGIBLE_RE.search(joined):
        return 0
    return None


def parse_shop_confirm(info: list[str], texts: Optional[list] = None) -> ShopConfirm:
    extra = [getattr(t, "t", str(t)) for t in (texts or [])]
    for ln in info:
        if (m := _SHOPCONF_RE.match(ln)):
            name, desc, _ = _split_title_effect(m.group(2))
            return ShopConfirm(op="buy" if m.group(1) == "购买" else "sell", name=name, desc=desc,
                               amount=_int(m.group(3)), ok_xy=_xy(m.group(4), m.group(5)) if m.group(4) else None,
                               cancel_xy=_xy(m.group(6), m.group(7)) if m.group(6) else None,
                               eligible=eligible_count([ln, desc] + list(info) + extra))
    return ShopConfirm(op="?", name="")


def _find_xy(pattern: str, s: str) -> Optional[XY]:
    m = re.search(pattern + r"@(\d+),(\d+)", s)
    return _xy(m.group(1), m.group(2)) if m else None


def _find_tap(pattern: str, s: str) -> Optional[XY]:
    m = re.search(pattern + r"\s*tap (\d+),(\d+)", s)
    return _xy(m.group(1), m.group(2)) if m else None


def parse_investment(info: list[str]) -> InvestmentPage:
    for ln in info:
        if (m := re.match(r"^前瞻性投资系统(?:\((.*?)\))?: 当前余额(\d+|\?)", ln)):
            return InvestmentPage(keeper=m.group(1) or "", balance=_int(m.group(2)),
                                  deposit_xy=_find_xy("投资入口", ln), withdraw_xy=_find_xy("余额提取", ln),
                                  leave_xy=_find_xy("算了", ln), rewards_xy=_find_xy("查看投资奖赏", ln))
    return InvestmentPage()


def parse_investment_confirm(info: list[str], widgets: dict[str, XY]) -> InvestmentConfirm:
    for ln in info:
        if (m := re.match(r"^前瞻性投资系统·(余额提取|投资)确认: (.*)$", ln)):
            cancel = _find_xy("算了", ln) or _find_xy("取消", ln) or widgets.get("cancel")
            op = "withdraw" if m.group(1) == "余额提取" else "deposit"
            # user 2026-11-11 20:00 金乌 wins (CIV-61 deposit): a 投资 dialog's amount and confirm button.  The
            # dialog was never recorded (ARK_REQUESTS「存入弹窗」); unknown → None → the policy stops and asks.
            amount = confirm = None
            if op == "deposit":
                am = re.search(r"(\d+)\s*(?:个)?(?:源石锭|锭)", m.group(2))
                amount = int(am.group(1)) if am else None
                cm = re.search(r"(?:确认投资|确认存入|确认)@(\d+),(\d+)", ln)
                confirm = _xy(cm.group(1), cm.group(2)) if cm else None
            return InvestmentConfirm(op=op, text=m.group(2), cancel_xy=cancel, amount=amount, confirm_xy=confirm)
    return InvestmentConfirm(op="?")


def parse_seed_plant(info: list[str]) -> SeedPlantPage:
    for ln in info:
        if ln.startswith("种子培育: ") and "数量=" in ln:
            m = re.search(r"数量=(\d+|\?)(?: \(库存(\d+)\))?", ln)
            return SeedPlantPage(count=_int(m.group(1)) if m else None, stock=_int(m.group(2)) if m else None,
                                 min_xy=_find_xy("最少", ln), max_xy=_find_xy("最多", ln),
                                 minus_xy=_find_tap("减一", ln), plus_xy=_find_tap("加一", ln),
                                 confirm_xy=_find_xy("确认培育", ln), cancel_xy=_find_xy("算了", ln))
    return SeedPlantPage()


# ark #34 (2026-11-13): every card has 「LvN」 or 「Lv?(等级被左侧面板挡住: …)」; an unreadable name is
# 「?(名字没认出: 原文)(…)」 — both must still parse (a dropped card = a recruit the pilot never sees)
_RECRUIT_CARD = re.compile(r"^([^|]+?)(\(临时\))?(\(进阶\))?(?: Lv(\d+|\?)(?:\([^)]*\))?)? 希望(\d+|\?)(✗希望不足)?@(\d+),(\d+)$")
# ark #69 (2026-11-15): a note may sit between the hope and the @: 「予愿安洁莉娜 Lv80 希望?(没读到; 这一页其它6★的招募卡都是
# 希望7)@627,183」 / 「红 Lv70 希望?(这张卡的“招募/进阶”标签被挡住, 按卡片网格的位置补的)@x,y」.  The old regex dropped such
# cards from the list entirely (R02: 予愿 vanished).  With the switch on the note is accepted, and a 「同页其它N★都是希望X」 note
# fills the missing hope (hope_inferred) once the card's rarity is known (招募卡星级 line).
ARK69_HOPE_NOTE_ON = True
_RECRUIT_CARD69 = re.compile(r"^([^|]+?)(\(临时\))?(\(进阶\))?(?: Lv(\d+|\?)(?:\([^)]*\))?)? 希望(\d+|\?)(✗希望不足)?"
                             r"(?:\(([^)]*)\))?(✗希望不足)?@(\d+),(\d+)$")
_SAME_PAGE_HOPE = re.compile(r"这一页其它([1-6])★的招募卡都是希望(\d+)")


def _match_recruit_card(seg: str):
    """-> (name, temp, promoted, level, hope, lacking, note, x, y) or None."""
    if ARK69_HOPE_NOTE_ON:
        cm = _RECRUIT_CARD69.match(seg)
        if not cm:
            return None
        return (cm.group(1), cm.group(2), cm.group(3), cm.group(4), cm.group(5), cm.group(6) or cm.group(8),
                cm.group(7), cm.group(9), cm.group(10))
    cm = _RECRUIT_CARD.match(seg)
    if not cm:
        return None
    return (cm.group(1), cm.group(2), cm.group(3), cm.group(4), cm.group(5), cm.group(6), None, cm.group(7), cm.group(8))
_RECRUIT_STARS = re.compile(r"^招募卡星级(?:\([^)]*\))?: (.*)$")
_STAR_SEG = re.compile(r"^(.+?)=([1-6])★")
# ark #54 (2026-11-13): 「招募卡名字存疑(<reason>): 安洁莉娜@627,183 也可能是 予愿安洁莉娜 | B@x,y 也可能是 C / D | 按这张卡
# 做决定之前点一下它, 左侧详情里的名字是完整的」 — the card name was corrected against the roster and a longer operator
# ending with it exists (front of the name hidden / not read).  Never decide on the short name: tap, read 左侧详情.
_RECRUIT_DOUBT = re.compile(r"^招募卡名字存疑(?:\(.*?\))?:\s*(.*)$")
_DOUBT_SEG = re.compile(r"^(.+?)@(\d+),(\d+)\s*也可能是\s*(.+)$")


def parse_recruit_doubt(ln: str) -> list[tuple[str, XY, list[str]]]:
    """ark #54 line → [(short_name, xy, [longer candidates])]; [] when the line is something else."""
    m = _RECRUIT_DOUBT.match(ln or "")
    if not m:
        return []
    out = []
    for seg in _segments(m.group(1)):
        dm = _DOUBT_SEG.match(seg)
        if not dm:
            continue
        longs = [x.strip() for x in re.split(r"\s*/\s*|、|\s或\s", dm.group(4)) if x.strip()]
        out.append((dm.group(1).strip(), _xy(dm.group(2), dm.group(3)), longs))
    return out


def base_card_name(name: str) -> str:
    return re.sub(r"\((临时|进阶)\)", "", name or "").strip()


def parse_recruit(info: list[str], texts=()) -> RecruitPage:
    rp = RecruitPage()
    rp.doubtful = []                                   # type: ignore[attr-defined]  ark #54 (types.py is Appendix T)
    rp.doubtful_names = {}                             # type: ignore[attr-defined]  {short: (xy, [long candidates])}
    for ln in info:
        if ln.startswith("招募卡名字存疑"):
            for short, xy, longs in parse_recruit_doubt(ln):
                rp.doubtful.append((short, xy, longs))      # type: ignore[attr-defined]
                rp.doubtful_names.setdefault(short, (xy, longs))   # type: ignore[attr-defined]
            continue
        if (m := re.match(r"^希望=(\d+|\?)(?:/(\d+))?(?: \| 可招募: (.*))?", ln)):
            rp.hope, rp.hope_max = _int(m.group(1)), _int(m.group(2))
            for seg in _segments(m.group(3) or ""):
                cm = _match_recruit_card(seg)
                if not cm:
                    continue
                c_name, c_temp, c_prom, c_lv, c_hope, c_lack, c_note, c_x, c_y = cm
                name = c_name.strip()
                hope = _int(c_hope)
                card = RecruitCard(name=name, temp=bool(c_temp), promoted=bool(c_prom),
                                   level=_int(c_lv), hope=hope, lacking_hope=bool(c_lack),
                                   random_direct=name == "随机直升",
                                   suspect_ocr=(hope is None and name != "随机直升") or name.startswith("?"),   # ark #34 ?(名字没认出)
                                   xy=_xy(c_x, c_y))
                if c_note:
                    card.hope_note = c_note                    # type: ignore[attr-defined]  ark #69 (types.py is Appendix T)
                rp.cards.append(card)
            continue
        if (sm := _RECRUIT_STARS.match(ln)):
            # ark #34: 「招募卡星级(…): 罗小黑=4★ Lv60 | 羽毛笔=5★ Lv1 | …」, same order as 可招募 → card.rarity
            stars = [_STAR_SEG.match(x.strip()) for x in _segments(sm.group(1))]
            for i, st_m in enumerate(stars):
                if st_m is None or i >= len(rp.cards):
                    continue
                c = rp.cards[i]
                if norm(base_card_name(c.name)) == norm(st_m.group(1)) or len(stars) == len(rp.cards):
                    c.rarity = int(st_m.group(2))           # type: ignore[attr-defined]  (types.py is Appendix T)
            if ARK69_HOPE_NOTE_ON:
                # ark #69: 「希望?(没读到; 这一页其它6★的招募卡都是希望7)」 → the same-rarity cards on this page all cost 7
                for c in rp.cards:
                    hm = _SAME_PAGE_HOPE.search(getattr(c, "hope_note", "") or "")
                    if c.hope is None and hm and getattr(c, "rarity", None) == int(hm.group(1)):
                        c.hope = int(hm.group(2))
                        c.hope_inferred = True              # type: ignore[attr-defined]
                        if not c.name.startswith("?"):
                            c.suspect_ocr = False
            continue
        if (km := re.search(r"把券存下来@(\d+),(\d+)(?:\(已留存(\d+)/(\d+)\))?", ln)):
            rp.keep_xy = _xy(km.group(1), km.group(2))
            rp.kept, rp.keep_cap = _int(km.group(3)), _int(km.group(4))
            if rp.kept is None and (k2 := re.search(r"把券存下来@\d+,\d+\(已留存(\d)(3)\)", ln)):
                # 幻术杯 青云 BV1D9Wb6wEiY 5:05: OCR dropped the slash 「已留存03」 (cap is always 3) — VOD-QY-EV-01
                rp.kept, rp.keep_cap = int(k2.group(1)), 3
        if (xy := _find_xy("确认招募", ln)):
            rp.confirm_xy = xy
        if (xy := _find_xy("放弃", ln)):
            rp.giveup_xy = xy
        if "更多干员: drag" in ln:
            rp.more_drag = True
        if (dm := re.search(r"左侧详情: ([^|(]+)", ln)):
            rp.detail_name = dm.group(1).strip()
    # Older recognizers only label CJK detail titles. Require both the highlighted
    # card and the actual title, never the pending target or the card's own OCR.
    if not rp.detail_name and rp.confirm_xy:
        selected = [seg.strip().split("=", 1)[0] for ln in info if (m := _RECRUIT_STARS.match(ln))
                    for seg in _segments(m.group(1)) if "[已选中]" in seg and "=" in seg]
        titles = [t.t.strip() for t in texts if 0 < t.x < 200 and 85 <= t.y <= 115]
        if (len(selected) == 1 and selected == titles and re.fullmatch(r"(?:12F|[A-Za-z][A-Za-z0-9.-]*)", titles[0])
                and sum(c.name == titles[0] and not c.suspect_ocr for c in rp.cards) == 1):
            rp.detail_name = titles[0]
    return rp


_TICKET_RE = re.compile(r"^(\S+招募券)(?:\((.*?)\))?(?:\[(.*?)\])?: (?:招募@(\d+),(\d+)|(已用))")


# LRG #16: ark's event ✓ is the 「确定这么做？」 label + (0, 51) (fixtures event_suyuan_1 265→316, event_suyuan_2
# 595→646, event_xianlujintou_2 472→523).  A ✓ below y 620 would hit the bottom bar (H-10), so only y 100..560.
EVENT_CONFIRM_DY = 51


def recover_dead_end_confirm(tp: TicketsPage, texts: list) -> None:
    """险路尽头「召集同伴」 selected but not confirmed: ark prints the 招募券 line (「你有1张招募券」) while the event's
    ✓ is still on screen.  Like IT3-3 recover_cut_options: put the ✓ coordinate into the payload (H-08 provenance)."""
    if any(not t.used and t.xy is not None for t in tp.tickets):
        return
    tt = [(norm(t.t), t) for t in (texts or [])]
    if not any("召集同伴" in n for n, _ in tt):
        return
    for n, t in tt:
        if "确定这么做" in n and 100 <= int(t.y) <= 560:
            tp.call_confirm_xy = (int(t.x), int(t.y) + EVENT_CONFIRM_DY)
            return


def parse_tickets(info: list[str]) -> TicketsPage:
    tp = TicketsPage()
    for ln in info:
        if ln.startswith("招募券: "):
            for seg in _segments(ln[len("招募券: "):]):
                if (m := _TICKET_RE.match(seg)):
                    tp.tickets.append(Ticket(name=m.group(1), desc=m.group(2) or "", note=m.group(3) or "",
                                             used=bool(m.group(6)),
                                             xy=_xy(m.group(4), m.group(5)) if m.group(4) else None))
    return tp


def parse_recruit_done(info: list[str]) -> RecruitDone:
    for ln in info:
        if (m := re.match(r"^招募完成(?:\(队伍: (.*?)\))?, 进入探索: tap (\d+),(\d+)", ln)):
            return RecruitDone(team=(m.group(1) or "").split(), enter_xy=_xy(m.group(2), m.group(3)))
    return RecruitDone()


def parse_ticket_keep(info: list[str]) -> TicketKeepPopup:
    for ln in info:
        if ln.startswith("留存招募券弹窗: "):
            segs = _segments(ln[len("留存招募券弹窗: "):])
            name, _, _ = _split_title_effect(segs[0]) if segs else ("", "", False)
            km = re.search(r"已留存(\d+|\?)/(\d+)", ln)
            return TicketKeepPopup(ticket=name, kept=_int(km.group(1)) if km else None,
                                   cap=_int(km.group(2)) if km else None,
                                   ok_xy=_find_xy("确认留存", ln), cancel_xy=_find_xy("取消", ln))
    return TicketKeepPopup()


def parse_special_recruit(info: list[str], texts: Optional[list] = None) -> SpecialRecruitPage:
    sp = SpecialRecruitPage()
    for ln in info:
        if ln.startswith("干员特别招募"):
            for m in re.finditer(r"(\S+招募券)@(\d+),(\d+)(?:\(([^)]*)\))?", ln):
                sp.tickets.append(Ticket(name=m.group(1), note=m.group(4) or "", xy=_xy(m.group(2), m.group(3))))
            sp.go_xy = _find_xy("去招募", ln)
            sp.leave_xy = _find_xy("离开", ln)
            sp.none_left = "没有留存的招募券" in ln
    if sp.leave_xy is None and texts:
        # integration fix: the "没有留存的招募券" variant prints only 去招募 in its info line, but the bottom-right
        # 「确认离开」 button is in this observation's OCR rows (othershots2/205602: 确认离开@1221,582).
        for t in texts:
            if norm(getattr(t, "t", "")) == "确认离开" and t.x >= 1100 and 520 <= t.y <= 640:
                sp.leave_xy = (t.x, t.y)
                break
    return sp


_LOOT_ITEM = re.compile(r"^(.+?) → (收下|选择)@(\d+),(\d+)")


def parse_loot(info: list[str]) -> LootPage:
    lp = LootPage()
    for ln in info:
        if ln.startswith("战利品: "):
            for seg in _segments(ln[len("战利品: "):]):
                if (m := _LOOT_ITEM.match(seg)):
                    label = m.group(1).strip()
                    if label.startswith("战利品: "):
                        label = label[len("战利品: "):]
                    kind, amount = "other", None
                    if "抉择" in label:
                        kind = "choice"
                    elif label.startswith("源石锭"):
                        kind = "ingots"
                        am = re.search(r"[×x](\d+)", label)
                        amount = int(am.group(1)) if am else None
                    elif "招募券" in label:
                        kind = "ticket"
                    lp.entries.append(LootEntry(label=label, verb=m.group(2), xy=_xy(m.group(3), m.group(4)),
                                                kind=kind, amount=amount))
                elif seg.startswith("都不要: 直接离开@"):
                    lp.leave_xy = _find_xy("直接离开", seg)
            _leave_confirm_read(lp, ln)
        if "⚠ 零件箱已超载" in ln:
            lp.box_overloaded = True
    return lp


_LEAVE_OK_RE = re.compile(r"确定离开.{0,4}已经弹出: 确认离开[^@|]*?✓@(\d+),(\d+)")
_LEAVE_NO_RE = re.compile(r"不走了 ✕@(\d+),(\d+)")


def _leave_confirm_read(lp: Any, ln: str) -> None:
    """ark #53 (live 11-13 run 25 F4): 直接离开 opens a small 「确定离开？」 box under it; only its ✓ leaves.
    「… | ⚠“确定离开？”已经弹出: 确认离开(剩下的战利品不要了) ✓@x,y | 不走了 ✕@x,y」 → lp.leave_confirm_xy / leave_cancel_xy."""
    if not hasattr(lp, "leave_confirm_xy"):
        lp.leave_confirm_xy, lp.leave_cancel_xy = None, None
    if (m := _LEAVE_OK_RE.search(ln)):
        lp.leave_confirm_xy = _xy(m.group(1), m.group(2))
    if (m := _LEAVE_NO_RE.search(ln)):
        lp.leave_cancel_xy = _xy(m.group(1), m.group(2))


def _leave_confirm_actions(b: Any, p: Any) -> None:
    """The ✓ / ✕ of the 「确定离开？」 box (ark #53) as typed actions (policy_loot decides which one)."""
    ok, no = getattr(p, "leave_confirm_xy", None), getattr(p, "leave_cancel_xy", None)
    if ok:
        b.tap(ActKind.CONFIRM, "确认离开 ✓ (剩下的战利品不要了)", "确认离开", ok, "ready 8", leave_confirm=True)
    if no:
        b.tap(ActKind.CANCEL, "不走了 ✕", "不走了", no, "ready 3", leave_cancel=True)


_PICK_CARD = re.compile(r"^([^(:]+)(?:\((加工品|自然物|概念体|种子|收藏品)\))?(?:: (.*))?$")


def _ticket_pick(texts):
    """The reward reader sometimes counts only 收下/获得 and misses 招募."""
    titles = sorted((t for t in texts if t.t.endswith("招募券")), key=lambda t: t.x)
    buttons = sorted((t for t in texts if t.t == "招募"), key=lambda t: t.x)
    if len(titles) not in (2, 3) or len(buttons) != len(titles):
        return LootPickPage()
    if any(t.t in ("收下", "获得", "直接离开", "选择") for t in texts):
        return LootPickPage()
    cards = []
    for i, (t, btn) in enumerate(zip(titles, buttons)):
        if (t.low_conf or btn.low_conf or not re.fullmatch(r"[一-龥]{2,8}招募券", t.t)
                or not (110 <= t.x <= 1170 and 300 <= t.y <= 345 and 490 <= btn.y <= 535)
                or abs(btn.x - t.x) > 16 or (i and t.x - titles[i-1].x < 230)):
            return LootPickPage()
        desc = sorted((s for s in texts if abs(s.x - t.x) <= 35 and 348 <= s.y <= 425
                       and not s.low_conf), key=lambda s: s.y)
        effect = "".join(s.t for s in desc)
        if not re.fullmatch(r"招募一个[一-龥、]+干员", effect):
            return LootPickPage()
        cards.append(PickCard(name=t.t, category=None, effect=effect, verb="招募", xy=(btn.x, btn.y)))
    return LootPickPage(n=len(cards), cards=cards)


def parse_loot_pick(info: list[str], texts=()) -> LootPickPage:
    for ln in info:
        if (m := re.match(r"^(\d)选1\(只能拿一个\): (.*)$", ln)):
            pp = LootPickPage(n=int(m.group(1)))
            body = m.group(2)
            if pp.n == 0 and body.strip() == "| 点想要那张卡下面的按钮":
                return _ticket_pick(texts)
            pp.leave_xy = _find_xy("都不要: 直接离开", body)
            _leave_confirm_read(pp, body)
            for cm in re.finditer(r"(?:^| 或 )(.+?) → (收下|获得|选择)@(\d+),(\d+)", body):
                card = cm.group(1).strip()
                if card.startswith("都不要") or card.startswith("| "):
                    continue
                pm = _PICK_CARD.match(card)
                name, cat, eff = (pm.group(1).strip(), pm.group(2), (pm.group(3) or "").strip()) if pm else (card, None, "")
                pp.cards.append(PickCard(name=name, category=cat, effect=eff, verb=cm.group(2),
                                         xy=_xy(cm.group(3), cm.group(4))))
            return pp
    return LootPickPage()


def parse_forward_step(info: list[str]) -> ForwardStepPage:
    fp = ForwardStepPage()
    for ln in info:
        if ln.startswith("先行一步: "):
            if (m := re.search(r"干员头像\([^)]*\): ((?:\d+,\d+ ?)+)", ln)):
                fp.avatars = [_xy(*p.split(",")) for p in m.group(1).split()]
            # ark #27/#28 (2026-11-12): 「头像名字(6个, 按编队页立绘认): #1=深海色@730,224 #2=予愿安洁莉娜@841,224 …」
            fp.avatar_names = {nm.strip(): int(i) for i, nm in re.findall(r"#(\d+)=([^@#|]+?)@\d+,\d+", ln)}
            # ark writes "确认: @x,y" before an avatar is tapped and "确认: x,y" after (live 2026-11-11 16:16)
            if (m := re.search(r"确认: @?(\d+),(\d+)", ln)):
                fp.confirm_xy = _xy(m.group(1), m.group(2))
            fp.back_xy = _find_xy("上一步", ln)
            # ark #53 (2026-11-13): the page's own sentence names the picked operator →
            # 「已选中 X(页面左下那句话里写的): 确认派出@x,y」; older ark 「已选: X(头像#1) | 派出: 另辟蹊径@x,y」
            fp.selected_name, fp.send_xy = None, None
            if (m := re.search(r"已选中 ([^(（|:：@]+?)(?:[(（][^)）]*[)）])?: 确认派出@(\d+),(\d+)", ln)):
                fp.selected_name, fp.send_xy = m.group(1).strip(), _xy(m.group(2), m.group(3))
            elif (m := re.search(r"已选: ([^(（|:：@]+?)(?:[(（][^)）]*[)）])?(?: \||$)", ln)):
                fp.selected_name = m.group(1).strip()
                if (m2 := re.search(r"派出: [^@|]*@(\d+),(\d+)", ln)):
                    fp.send_xy = _xy(m2.group(1), m2.group(2))
            verified = re.search(r"左卡核验: 姓名=(\S+) 当前精英=([12?]) 头像序号=(\d+)", ln)
            if verified:
                fp.occupied_indices = sorted({int(i) for i in re.findall(r"#(\d+)=[^@#|]+?@\d+,\d+", ln)})
                fp.selected_index = int(verified[3])
                # A fading highlight can report index zero. Recover it only
                # from the same operator in the footer, portrait and left card.
                if not fp.selected_index and fp.selected_name == verified[1] != "?" and fp.send_xy:
                    picked = re.search(r"已选: ([^()|]+)\(头像#(\d+)\)", ln)
                    matches = [int(i) for i,n in re.findall(r"#(\d+)=([^@#|]+?)@\d+,\d+",ln)
                               if n.strip() == fp.selected_name]
                    if (picked and picked[1] == fp.selected_name and matches == [int(picked[2])]
                            and 1 <= matches[0] <= len(fp.avatars)):
                        fp.selected_index = matches[0]
                fp.selected_name = None if verified[1] == "?" else verified[1]
                fp.selected_elite = int(verified[2]) if verified[2].isdigit() and fp.selected_name else None
                button = re.search(r" \| 派出: [^@|]*@(\d+),(\d+)", ln)
                fp.send_xy = fp.confirm_xy = _xy(button[1], button[2]) if button and fp.selected_name else None
    return fp


_HIRE_CARD = re.compile(r"^([^|]+?) (?:(\d+)锭|(价格被遮住)\(上滑\)|(价格在下方)\(上滑\)|(价格\?))@(\d+),(\d+)"
                        r"(?:\(已有(\d+)名同类干员\))?$")


def parse_hire(info: list[str]) -> HirePage:
    hp = HirePage()
    for ln in info:
        if (m := re.match(r"^应急雇佣(?:\((.*?)\))?(?: 剩余(\d+)次)?: (.*)$", ln)):
            hp.keeper, hp.left = m.group(1) or "", _int(m.group(2))
            for seg in _segments(m.group(3)):
                if (cm := _HIRE_CARD.match(seg)):
                    # A cropped row can show the cost multiplier × as a card
                    # named X. These are not selectable operators.
                    if cm.group(1).strip() in ("X", "×", "x"):
                        continue
                    state = "ok" if cm.group(2) else "hidden" if cm.group(3) else "below" if cm.group(4) else "unknown"
                    hp.cards.append(HireCard(name=cm.group(1).strip(), price=_int(cm.group(2)), price_state=state,
                                             same_class=_int(cm.group(8)), xy=_xy(cm.group(6), cm.group(7))))
            continue
        if hp.cards or ln.startswith("买得起: "):
            for seg in _segments(ln):
                if seg.startswith("买得起: "):
                    hp.affordable = [n for n in seg[len("买得起: "):].split() if n not in ("X", "×", "x")]
                elif (xy := _find_xy("雇佣", seg)):
                    hp.hire_xy = xy
                elif seg.startswith("刷新"):
                    hp.refresh_xy = _find_xy(r"刷新(?:\(花费\d+锭\))?", seg)
                    if (cm := re.search(r"花费(\d+)锭", seg)):
                        hp.refresh_cost = int(cm.group(1))
                elif seg.startswith("离开@"):
                    hp.leave_xy = _find_xy("离开", seg)
                elif (cm := re.match(r"^确认离开[@＠](\d+),(\d+)", seg)):
                    # ark #5 (2026-11-11 17:25): after one tap on 离开 the button turns into 确认离开 (tap it again)
                    hp.leave_xy = _xy(cm.group(1), cm.group(2))
                    hp.leave_confirm = True
    return hp


_SLOT_RE = re.compile(r"^([^|:(]+?)(?:\(估价(\d+)\))?(?:: ([^@|]*))?@(\d+),(\d+)$")


def parse_parts_box(info: list[str]) -> PartsBoxPage:
    pb = PartsBoxPage()
    for ln in info:
        if (m := re.match(r"^零件箱(?: (\d+)/(\d+))?: (.*)$", ln)):
            pb.count, pb.cap = _int(m.group(1)), _int(m.group(2))
            for seg in _segments(m.group(3)):
                if seg.startswith("排序") or seg.startswith("多于"):
                    if seg.startswith("多于"):
                        pb.more_right = True
                    continue
                if seg.startswith("关闭"):
                    pb.close_xy = _find_xy("收起", seg)
                    continue
                if (sm := _SLOT_RE.match(seg)):
                    if norm(sm.group(1)) == "装载中":
                        continue        # the 「装载中」 badge of the loaded item, not a slot (rogue8/0092, 0172, 0174)
                    pb.slots.append(PartSlot(name=sm.group(1).strip(), value=_int(sm.group(2)),
                                             effect=(sm.group(3) or "").strip(), xy=_xy(sm.group(4), sm.group(5))))
        elif (m := re.match(r"^⚠ 零件超载: 还要丢弃 (\d+) 件", ln)):
            pb.must_discard = int(m.group(1))
    return pb


# GAP-PH-03 (幻术杯 pharmarcist BV1npW16tEHp 47:04–47:44): the forced 零件超载 discard page (title 「当前零件数量过多，无法
# 移动，请选择部分零件进行丢弃」) is read by ark as parts_box most rounds (002824000 / 002826000), but some rounds as a
# 不期而遇 event (002828000 「不期而遇事件=总点价」, 002840000 「=力反馈方向盘」, 002864000 「=总估价」) whose 'options' are
# the part cards / the sort button — choosing one would tap a part.  With the title on screen such a page becomes the
# parts box again, rebuilt from the OCR texts (exact part names on the card grid, 「零件箱容量 N/M」, 「收起」); when the
# count is unreadable it is UNKNOWN (no tap).  Part names = blackflow.db v_item_parts (2026-11-14).
OVERLOAD_RECOVER_ON = True              # test switch: GAP-PH-03 overload discard page misread as an event → parts box
OVERLOAD_TITLE_RE = re.compile(r"零件数量过多|请选择部分零件进行丢|无法移动.{0,4}请选择")
OVERLOAD_PART_NAMES = frozenset(set(T.MOVE_ITEMS) | {
    "简易遥控器", "白模鸟", "白模狗", "白模鱼", "涂装黎博利", "涂装佩洛", "涂装阿戈尔", "洛伦茨之眼", "白模坎诺特", "涂装坎诺特",
    "种子", "血蕈", "雾滚草", "回声玉米", "浪花", "霜晶树", "多生苔藓", "枯苔藓球", "板藤", "恋家果", "光彩松露", "笼控器",
    "薄葬草", "生逝", "血橙", "旅行绒", "恋心草", "无缘果", "种荚"})
_BOX_COUNT_RE = re.compile(r"^(?:零件箱容量\s*)?(\d{1,2})/(\d{1,2})$")


def overload_title(texts: list) -> bool:
    return any(OVERLOAD_TITLE_RE.search(norm(t.t)) for t in texts or [] if 60 <= t.y <= 130)


def _box_numbers(words: list[OcrText], label: str, bounds: tuple, offsets: tuple) -> list[str]:
    """Read one labelled counter, keeping token boundaries and left-to-right order."""
    x0, x1, y0, y1 = bounds
    anchors = [w for w in words if norm(w.t) == label and x0 <= w.x <= x1 and y0 <= w.y <= y1]
    if len(anchors) != 1 or anchors[0].low_conf:
        return []
    a = anchors[0]
    dx0, dx1, dy0, dy1 = offsets
    row = [w for w in words if dx0 <= w.x - a.x <= dx1 and dy0 <= w.y - a.y <= dy1
           and re.fullmatch(r"[0-9/]+", norm(w.t))]
    if any(w.low_conf for w in row):
        return []
    return [norm(w.t) for w in sorted(row, key=lambda w: w.x)]


def _reconcile_box_totals(page: Page) -> None:
    """Cross-check the open box sidebar against its own footer. Never use a previous frame."""
    box, hud, words = page.payload, page.hud, page.texts
    if not isinstance(box, PartsBoxPage) or not hud or not box.slots:
        return
    side = _box_numbers(words, "零件箱容量", (60, 245, 370, 425), (25, 150, -12, 12))
    bottom = _box_numbers(words, "零件箱", (740, 905, 640, 680), (-52, 52, 12, 42))
    # The count and slash may be split or overlap, e.g. «11» + «1/10».
    m = re.fullmatch(r"(?:([0-9]{1,2}) )?([0-9]{0,2})/([0-9]{1,2})", " ".join(bottom))
    if not m:
        return
    left, suffix, limit = m.groups()
    used = left or suffix
    if not used or (left and suffix and (len(left) <= len(suffix) or not left.endswith(suffix))):
        return
    n, cap = int(used), int(limit)
    if not cap or n < len(box.slots) or (box.count, box.cap) not in ((None, None), (n, cap)):
        return
    if side not in ([used], [used, limit], [used, "/" + limit], [used + "/" + limit], ["/" + limit]):
        return
    if side == ["/" + limit] and (left or (hud.box_count, hud.box_cap) != (n, cap)):
        return
    # A cropped fraction from an overlapping token is only contradicted when it
    # cannot even hold the visible slots. A different plausible reading stays a conflict.
    if (hud.box_count, hud.box_cap) not in ((None, None), (n, cap)):
        if not (left and suffix and hud.box_count == int(suffix) < len(box.slots) and hud.box_cap == cap):
            return
    extra = max(0, n - cap)
    if (bool(extra) != bool(box.must_discard) or bool(extra) != overload_title(words)
            or (not extra and hud.box_overload)):
        return
    # arkinfo emits a fallback warning of one when it cannot read the sidebar fraction.
    if box.must_discard != extra and not (box.count is None and box.must_discard == 1 and side != ["/" + limit]):
        return
    hud.box_count, hud.box_cap, hud.box_overload = n, cap, bool(extra)
    box.count, box.cap, box.must_discard = n, cap, extra

    sidebar = _box_numbers(words, "总估价", (70, 245, 505, 570), (8, 78, 25, 65))
    footer = _box_numbers(words, "总估价", (515, 710, 640, 680), (-28, 28, 10, 43))
    if len(sidebar) != 1 or len(footer) != 1 or not all(v.isdigit() and len(v) <= 4 for v in sidebar + footer):
        return
    value = int(sidebar[0])
    if value == hud.appraisal:
        return
    # The grey icon to the left of the footer amount sometimes becomes a leading
    # digit. Use the independently printed sidebar amount, never a stripped HUD number.
    merged_icon = (str(hud.appraisal) == footer[0] and len(footer[0]) == len(sidebar[0]) + 1
                   and footer[0][1:] == sidebar[0])
    known = [s.value for s in box.slots if s.value is not None]
    consistent = sum(known) <= value and (len(known) < n or sum(known) == value)
    hud.appraisal = value if consistent and (sidebar == footer or merged_icon) else None


def recover_overload_box(texts: list) -> Optional[PartsBoxPage]:
    """The 零件超载 discard page rebuilt from OCR texts, or None when 「N/M」 next to 零件箱容量 is unreadable."""
    count = cap = None
    label = next((t for t in texts if norm(t.t).startswith("零件箱容量")), None)
    if label is None:
        return None
    for t in [label] + [t for t in texts if t is not label]:
        if abs(t.y - label.y) > 12 or t.x < label.x - 10 or t.x > label.x + 160:
            continue
        m = _BOX_COUNT_RE.match(norm(t.t).replace("零件箱容量", "") or "-")
        if m:
            count, cap = int(m.group(1)), int(m.group(2))
            break
    if count is None or cap is None or cap <= 0:
        return None
    pb = PartsBoxPage(count=count, cap=cap)
    for t in sorted(texts, key=lambda t: (t.x // 100, t.y)):
        if 150 <= t.y <= 620 and t.x >= 300 and norm(t.t) in OVERLOAD_PART_NAMES:
            pb.slots.append(PartSlot(name=norm(t.t), value=None, effect="", xy=(t.x, t.y)))
    pb.slots.sort(key=lambda s: (round(s.xy[0] / 120), s.xy[1]))
    pb.must_discard = max(0, count - cap)
    pb.more_right = count > len(pb.slots)
    close = next((t for t in texts if norm(t.t) == "收起" and t.y >= 600), None)
    pb.close_xy = (close.x, close.y) if close is not None else None
    return pb


_BOX_LOADED_RE = re.compile(r"\| 装载中(?:: ([^|]+?)\s*(?:\||$)|的那件名字没露出来)")


def parts_box_loaded(info: list[str]) -> Optional[str]:
    """ark #59: the 零件箱 line ends with 「 | 装载中: 气垫底座」 (the loaded part) or 「 | 装载中的那件名字没露出来(…)」.
    → the name, '' (a part is loaded, name not visible), None (no such segment)."""
    for ln in info or []:
        if not ln.startswith("零件箱"):
            continue
        m = _BOX_LOADED_RE.search(ln)
        if m:
            return (m.group(1) or "").strip()
    return None


def parse_part_detail(info: list[str]) -> PartDetailPage:
    for ln in info:
        if (m := re.match(r"^零件详情: ([^(:]+)(?:\((\S+?)(?: 估价(\d+))?\))?(?:: ([^|]*))?", ln)):
            pd = PartDetailPage(name=m.group(1).strip(), category=m.group(2), value=_int(m.group(3)),
                                desc=(m.group(4) or "").strip())
            pd.discard_xy = _find_xy("丢弃", ln)
            if (tm := re.search(r"换一件: tap (\d+),(\d+) / tap (\d+),(\d+)", ln)):
                pd.prev_xy, pd.next_xy = _xy(tm.group(1), tm.group(2)), _xy(tm.group(3), tm.group(4))
            pd.close_xy = _find_tap("关闭:", ln)
            # ark #57: 「 | 装载零件@772,505 | 剩余1次」 appended at the end of the line
            pd.load_xy = _find_xy("装载零件", ln) or _find_xy("卸下零件", ln)
            if (um := re.search(r"\| 剩余(\d+)次", ln)):
                pd.uses_left = int(um.group(1))
            return pd
    return PartDetailPage(name="")


def parse_cards(info: list[str], hud: Optional[Hud]) -> CardsPage:
    cp = CardsPage(step=hud.title if hud else "")
    descs: dict[str, str] = {}
    for ln in info:
        if (m := re.match(r"^选项: (.*?) \| (?:已选中 (\S+): 确认 tap (\d+),(\d+)|先点一张卡片)", ln)):
            for c in re.finditer(r"(\S+?)@(\d+),(\d+)", m.group(1)):
                cp.options.append(CardOption(name=c.group(1), xy=_xy(c.group(2), c.group(3))))
            if m.group(2):
                cp.selected = m.group(2)
                cp.confirm_xy = _xy(m.group(3), m.group(4))
            cp.more_right = "右侧还有卡片时" in ln
        elif ln.startswith("卡片说明: "):
            for seg in _segments(ln[len("卡片说明: "):]):
                if ": " in seg:
                    k, v = seg.split(": ", 1)
                    descs[k.strip()] = v.strip()
        elif ln.startswith("页面说明: "):
            cp.note = ln[len("页面说明: "):]
    for o in cp.options:
        o.desc = descs.get(o.name, "")
    return cp


_MEMBER_RE = re.compile(r"^([^|]+?)(\(临时\))?(?: Lv(\d+))?@(\d+),(\d+)$")


_NOT_MEMBER = re.compile(r"是否|继续|提示|取消|确认|离开|开始行动|[?？，,。!！]")


def _plausible_member(name: str) -> bool:
    """An operator name, not a popup line that ark folded into the member list while a dialog fades in
    (rogue8/0052: '应急干员号角将在本次战斗后离开是否要继续@633,289 | 取消@363,484 | 本次探索不再提示@636,384')."""
    n = norm(name)
    return bool(n) and len(n) <= 12 and not _NOT_MEMBER.search(n)


def parse_formation(info: list[str]) -> FormationPage:
    fp = FormationPage()
    for ln in info:
        if (m := re.match(r"^肉鸽编队 (?:(\d+)/(\d+))?: (.*)$", ln)):
            fp.count, fp.cap = _int(m.group(1)), _int(m.group(2))
            for seg in _segments(m.group(3)):
                if (mm := _MEMBER_RE.match(seg)):
                    name = mm.group(1).strip()
                    if name == "果果":
                        name = "褐果"    # Formation card OCR. The skill picker still verifies the full operator name.
                    if not _plausible_member(name):
                        continue        # popup text over the formation (rogue8/0052: 应急干员…是否要继续 / 取消)
                    fp.members.append(Member(name=name, temp=bool(mm.group(2)), level=_int(mm.group(3)),
                                             xy=_xy(mm.group(4), mm.group(5))))
        elif "开始行动@" in ln:
            fp.start_xy = _find_xy("开始行动", ln)
            fp.quick_xy = _find_xy("快捷编队", ln)
            if (em := re.search(r"加人: (.*?)(?: \||$)", ln)):
                fp.empty_slots = [_xy(a, b) for a, b in re.findall(r"@(\d+),(\d+)", em.group(1))]
    return fp


_SKILL_RE = re.compile(r"^([^|\[@(]+)(\(✓当前选用\))?(?:\[([^\]]*)\])?@(\d+),(\d+)(?:: ([^|]*))?$")


def parse_squad_pick(info: list[str]) -> SquadPickPage:
    sp = SquadPickPage()
    icons = {}
    for ln in info:
        body = ln
        if body.startswith("临时招募页 |"):
            sp.variant = "temp_recruit"
            body = body.split("|", 1)[1].strip()
        if (m := re.match(r"^肉鸽选人/选技能: 查看中=(\S+)", body)):
            if sp.variant == "viewing":
                sp.variant = "viewing"
            sp.viewing = m.group(1)
        elif body.startswith("肉鸽选人: 还没选中干员"):
            if sp.variant not in ("temp_recruit", "boost_recruit"):
                sp.variant = "none_selected"
        elif body.startswith("收藏品增益招募"):
            sp.variant = "boost_recruit"
            recipient = re.search(r": 干员=([^\s|?？]+)", body)
            if recipient:
                sp.viewing = recipient[1]
        if body.startswith("技能图标("):
            for name, x, y in re.findall(r"([^\s|:]+)@(\d+),(\d+)", body):
                icons.setdefault(name, set()).add(_xy(x, y))
        if "探查中不可选: " in body:
            away = body.split("探查中不可选: ", 1)[1].split(" | ", 1)[0]
            sp.scouting.extend(x.strip() for x in away.split("、") if x.strip())
        if "右侧干员: " in body:
            tail = body.split("右侧干员: ", 1)[1].split(" | ", 1)[0]
            for c in re.finditer(r"([^@]+?)@(\d+),(\d+)", tail):
                name = c.group(1).strip()
                # live 2026-11-13 (run 24 F3): 「进阶」 / 增益 text on the boost page was read as a candidate name
                if (not name or name in ("招募", "进阶", "增益", "招募并增益", "探查中", "调遣中")
                        or name.replace(" ", "").upper() in ("INSCOUTING", "SCOUTING")
                        or name.startswith("招募后激活")):
                    continue
                temp = name.endswith("(临时)")
                sp.candidates.append(Member(name=name[: -len("(临时)")] if temp else name, temp=temp,
                                            xy=_xy(c.group(2), c.group(3))))
        if body.startswith("技能(从上到下): "):
            for seg in _segments(body[len("技能(从上到下): "):]):
                if (sm := _SKILL_RE.match(seg)):
                    sp.skills.append(SkillOption(name=sm.group(1).strip(), current=bool(sm.group(2)),
                                                 tags=f"[{sm.group(3)}]" if sm.group(3) else "",
                                                 desc=(sm.group(6) or "").strip(), xy=_xy(sm.group(4), sm.group(5))))
        if "第3个技能在下面" in body or "第3个技能:" in body:
            sp.third_skill_hidden = True
        if (xy := _find_xy("确认", body)) and "完成" in body:
            sp.confirm_xy = xy
        if (xy := _find_xy("招募并增益", body)):
            sp.confirm_xy = xy
        if (xy := _find_xy("放弃", body)):
            sp.giveup_xy = xy
    # On the 1280x720 boost panel the glowing tick joins/leaves the OCR
    # box (1166 -> 1179). Anchor to the button interior only with both
    # labels and a recognized card. Keep other layouts unmodified.
    if (sp.variant == "boost_recruit" and sp.confirm_xy and sp.giveup_xy
            and (any(c.name == sp.viewing for c in sp.candidates)
                 or (not sp.viewing and not sp.skills and len(sp.candidates) == 1))
            and 1150 <= sp.confirm_xy[0] <= 1182 and abs(sp.confirm_xy[1]-677) <= 4
            and abs(sp.giveup_xy[0]-970) <= 5 and abs(sp.giveup_xy[1]-677) <= 4):
        sp.confirm_xy = (1158, 677)
    for skill in sp.skills:
        coords = icons.get(skill.name, set())
        if len(coords) == 1:
            skill.xy = next(iter(coords))
    if not sp.skills:
        sp.third_skill_hidden = False
    if sp.scouting:
        sp.candidates = [m for m in sp.candidates if m.name not in sp.scouting]
    return sp


def parse_battle(info: list[str], scene: str) -> BattleInfo:
    b = BattleInfo(paused=scene in ("battle_paused", "battle_menu"))
    for ln in info:
        if (m := re.search(r"击杀=(\d+)/(\d+)", ln)):
            b.kills, b.kills_total = int(m.group(1)), int(m.group(2))
        if (m := re.search(r"(?:^| )生命=(\d+)", ln)):
            b.life = int(m.group(1))
        if (m := re.search(r"费用=(\d+)", ln)):
            b.cost = int(m.group(1))
        if (m := re.search(r"剩余可放置=(\d+)", ln)):
            b.deploy_left = int(m.group(1))
        if (m := re.match(r"^关卡=(\S+?)(?:\((.*?)\))? ", ln)):
            b.stage = m.group(1)
        if ln.startswith(("战斗暂停中", "战斗内菜单")):
            b.paused = True
    return b


def parse_popup(info: list[str], widgets: dict[str, XY]) -> PopupPage:
    for ln in info:
        if ln.startswith("放弃本次探索的确认弹窗"):
            return PopupPage(kind=PopupKind.GIVE_UP, text=ln, ok_xy=widgets.get("confirm"),
                             cancel_xy=widgets.get("cancel"))
        if (m := re.match(r"^确认弹窗: (.*?) \| 确认@(\d+),(\d+) 取消@(\d+),(\d+)(?: \| (.*))?$", ln)):
            text = m.group(1)
            kind = (PopupKind.BOX_FULL if "零件箱已满" in text else
                    PopupKind.HIRED_LEAVES if "将在本次战斗后离开" in text else
                    PopupKind.PREPARE if "确认准备" in text else PopupKind.OTHER_CONFIRM)
            return PopupPage(kind=kind, text=text, ok_xy=_xy(m.group(2), m.group(3)),
                             cancel_xy=_xy(m.group(4), m.group(5)), extra=m.group(6) or "")
        if ln.startswith("确认弹窗: "):
            return PopupPage(kind=PopupKind.OTHER_CONFIRM, text=ln[len("确认弹窗: "):],
                             ok_xy=_find_xy("确认", ln) or widgets.get("confirm"),
                             cancel_xy=_find_xy("取消", ln) or widgets.get("cancel"))
        if (m := re.match(r"^教程/说明弹窗(?:\((.*?)\))?: 关闭@(\d+),(\d+)", ln)):
            return PopupPage(kind=PopupKind.TUTORIAL, text=m.group(1) or "", close_xy=_xy(m.group(2), m.group(3)))
        if ln.startswith("无路可逃"):
            return PopupPage(kind=PopupKind.NO_ESCAPE, text=ln, ok_xy=_find_xy("无路可逃", ln))
    ip = parse_item_popup(info)
    if ip is not None:
        return ip
    return PopupPage(kind=PopupKind.OTHER_CONFIRM)


# ark #57-5 (gap 4): an item card that was just obtained stays over the page (map / shop / loot …):
# 「⚠ 物品详情弹窗盖在页面上(刚获得的东西): 名字: 效果 | 先关掉它: tap 645,548(✕; 这次没读到 ✕ 字样, 按固定位置) — …」.
# The only input on it is that ✕ (ark's point, else the fixed 645,548 tools/newrun.py uses); never a card button.
ITEM_POPUP_CLOSE = True                      # module switch (gap 4)
ITEM_POPUP_FALLBACK_XY: XY = (645, 548)
_ITEM_POPUP_RE = re.compile(r"物品详情弹窗盖在(?:页面|结算页)上")      # ark #59: also over the battle result
_ITEM_POPUP_TAP_RE = re.compile(r"先关掉它: tap (\d+),(\d+)")


def item_popup_line(info: list[str]) -> Optional[str]:
    return next((ln for ln in info or [] if _ITEM_POPUP_RE.search(ln or "")), None) if ITEM_POPUP_CLOSE else None


def parse_item_popup(info: list[str]) -> Optional[PopupPage]:
    ln = item_popup_line(info)
    if ln is None:
        return None
    m = _ITEM_POPUP_TAP_RE.search(ln)
    xy = _xy(m.group(1), m.group(2)) if m else ITEM_POPUP_FALLBACK_XY
    body = ln.split("): ", 1)[1] if "): " in ln else ln
    return PopupPage(kind=PopupKind.ITEM_DETAIL, text=body.split(" | ", 1)[0].strip(), close_xy=xy,
                     extra="result" if "盖在结算页上" in ln else "")


def item_popup_name(pp: Any) -> str:
    """The card's item name: 「探测先锋: 效果…」 → 探测先锋."""
    return str(getattr(pp, "text", "") or "").split(": ", 1)[0].split(":", 1)[0].strip()


def parse_collectibles(info: list[str]) -> CollectiblesPage:
    cp = CollectiblesPage()
    for ln in info:
        if ln.startswith("收藏品列表"):
            body = ln.split("): ", 1)[1] if "): " in ln else ln
            for seg in _segments(body):
                if seg.startswith("关闭"):
                    cp.close_xy = _find_xy("收起", seg)
                elif seg.startswith("多于"):
                    continue
                elif (m := re.match(r"^([^:]+): (.*)@(\d+),(\d+)$", seg)):
                    cp.relics.append(m.group(1).strip())
    return cp


def parse_rogue_main(info: list[str]) -> RogueMainPage:
    rm = RogueMainPage()
    for ln in info:
        if ln.startswith("主题="):
            if (m := re.search(r"前瞻性投资系统余额=(\d+)", ln)):
                rm.balance = int(m.group(1))
            if (m := re.search(r"有未完成的探索\(停在 ([^)]*)\)", ln)):
                rm.unfinished_at = m.group(1).strip()
            rm.continue_xy = _find_xy("继续探索", ln)
            rm.giveup_xy = _find_xy("放弃本次探索", ln)
            rm.start_xy = _find_xy("开始探索", ln) or rm.start_xy
        if ln.startswith("入口: ") and rm.start_xy is None:
            rm.start_xy = _find_xy("常规行动", ln)
    return rm


# Extra continue-only pages (types.TRIVIAL_RULES must stay verbatim).  NB the ending 剧情动画 is NOT trivial: the
# run flow hands it to `pilot.py postrun` (test_v02_integration.CutsceneEndsTheWait).
EXTRA_TRIVIAL_RULES: list = [
    (r"^干员招募展示页", TrivialKind.ANIMATION, "tap 640,650; ready 8"),   # ark #10 reply (2026-11-11): 6★ splash
    # ark #59: the title-less story text page (溯源 → 奇境 cut-scene) 「剧情文字页(没有标题, …) | 点空白继续」
    (r"^剧情文字页", TrivialKind.EVENT_RESULT, "tap 640,600; ready 3"),
]
ALL_TRIVIAL_RULES = list(T.TRIVIAL_RULES) + EXTRA_TRIVIAL_RULES


_RESULT_LIFE_RE = re.compile(r"目标生命(\d{1,2})/(\d{1,2})(?!\d)")
_RESULT_LIFE_MAX_RE = re.compile(r"目标生命\?/(\d{1,2})(?!\d)")
_RESULT_SHIELD_RE = re.compile(r"护盾(\d{1,2})(?!\d)")
_RESULT_CHANGE_RE = re.compile(r"本次作战生命变化([-+]?\d{1,2})(?!\d)")


def parse_result_numbers(tp: TrivialPage, info: list[str]) -> None:
    """ark #57: 「结算数值: 目标生命8/8 护盾4 本次作战生命变化0 | 完美的战术」 under the 作战结算 line → tp.result_*.
    A '?' value stays None: 「目标生命?/10(当前值没读准: …)」 (only the cap is kept), 「护盾?」, 「本次作战生命变化?」 /
    「本次作战生命变化?(读到数字1, 正负号没读到)」.  Never 0 for an unread value."""
    ln = next((s for s in info if (s or "").startswith("结算数值: ")), None)
    if ln is None:
        return
    tp.result_line = ln
    body, _, tail = ln[len("结算数值: "):].partition(" | ")
    if (m := _RESULT_LIFE_RE.search(body)):
        cur, cap = int(m.group(1)), int(m.group(2))
        if 0 < cap and cur <= cap:
            tp.result_life, tp.result_life_max = cur, cap
    elif (m := _RESULT_LIFE_MAX_RE.search(body)):
        tp.result_life_max = int(m.group(1)) or None
    if (m := _RESULT_SHIELD_RE.search(body)):
        tp.result_shield = int(m.group(1))
    if (m := _RESULT_CHANGE_RE.search(body)):
        tp.result_life_change = int(m.group(1))
    tp.result_perfect = "完美的战术" in tail


def parse_trivial(info: list[str], widgets: dict[str, XY]) -> Optional[TrivialPage]:
    for pat, kind, script in ALL_TRIVIAL_RULES:
        for ln in info:
            if re.search(pat, ln):
                sc = script.replace("{skip}", "skip" if "skip" in widgets else "tap 640,600")
                if "{storyskip}" in sc:
                    m = re.search(r"跳过[@＠](\d+),(\d+)", ln)
                    sc = sc.replace("{storyskip}", f"tap {m.group(1)},{m.group(2)}" if m else "skip")
                tp = TrivialPage(kind=kind, text=ln[:80], script=sc)
                if kind == TrivialKind.FLOOR_TITLE and (m := re.match(r"^进入新层: 第(\d+)层 (\S+)", ln)):
                    tp.floor, tp.floor_name = int(m.group(1)), m.group(2)
                elif kind == TrivialKind.BATTLE_RESULT:
                    m = re.match(r"^作战结算(?: 关卡=(\S+?))?(\(成功通过\))?(?:: (.*?))?(?: \| 本次作战: (.*?))? \| 点空白继续", ln)
                    if m:
                        tp.stage = m.group(1)
                        tp.success = True if m.group(2) else (False if "失败" in ln else None)
                        tp.rewards = (m.group(4) or m.group(3) or "").strip()
                    parse_result_numbers(tp, info)              # ark #57 「结算数值: …」
                elif kind == TrivialKind.LOADING and (m := re.search(r"关卡=(\S+)", ln)):
                    # A single traditional glyph must not restart the active recorder.
                    tp.stage = "遗忘时间" if m.group(1) in ("遺忘时间", "遗忘時間", "遺忘時間") else m.group(1)
                elif kind == TrivialKind.OBTAINED and (m := re.match(r"^获得(加工品|收藏品|种子): (.+?)(?: — (.*?))? \|", ln)):
                    tp.obtained = m.group(2).strip()
                elif kind == TrivialKind.HARVEST and (m := re.match(r"^培育收获: (.*) \| 收下", ln)):
                    tp.obtained = m.group(1).strip()
                elif kind == TrivialKind.JOINED and (m := re.match(r"^(\S+) 加入了队伍", ln)):
                    tp.obtained = m.group(1)
                elif kind == TrivialKind.ANIMATION and (m := re.match(r"^干员登场动画: (\S+)", ln)):
                    tp.obtained = m.group(1)
                elif kind == TrivialKind.ANIMATION and (m := re.match(r"^干员招募展示页(?:\([^)]*\))?: ([^|\s]+)", ln)):
                    tp.obtained = m.group(1).strip()        # LRG #95: 「干员招募展示页(大立绘 + 名字 + 星级): 乌啾 | …」
                return tp
    return None


# ----------------------------------------------------------------------------------------------------------
# classification (DESIGN §4.2: first match wins)
# ----------------------------------------------------------------------------------------------------------
def _first(info: list[str], pattern: str) -> Optional[str]:
    rx = re.compile(pattern)
    for ln in info:
        if rx.search(ln):
            return ln
    return None


def _popup_kind_of(ln: str) -> PopupKind:
    if "零件箱已满" in ln:
        return PopupKind.BOX_FULL
    if "将在本次战斗后离开" in ln:
        return PopupKind.HIRED_LEAVES
    if "确认准备" in ln:
        return PopupKind.PREPARE
    return PopupKind.OTHER_CONFIRM


# (rule id, page kind, test)  test: (scene, info) -> matched line or None.  Order == DESIGN §4.2.
_SC = lambda *names: (lambda scene, info: f"scene={scene}" if scene in names else None)        # noqa: E731
_LN = lambda pat: (lambda scene, info: _first(info, pat))                                      # noqa: E731
CLASSIFY_RULES: list[tuple[str, PageKind, Any]] = [
    # ark #57: battle_menu = the in-battle gear menu (已暂停 / 继续 / 放弃行动): the battle still runs → BATTLE (H-04)
    ("§4.2-1 battle scene", PageKind.BATTLE, _SC("in_battle", "battle_paused", "battle_menu")),
    ("§4.2-2 formation", PageKind.FORMATION,
     lambda s, i: (f"scene={s}" if s == "formation" else None) or _first(i, r"^肉鸽编队")),
    ("§4.2-3 squad pick", PageKind.SQUAD_PICK, _SC("rogue_squad_pick")),
    ("§4.2-4 give-up popup", PageKind.POPUP, _LN(r"^放弃本次探索的确认弹窗")),
    ("§4.2-4 investment confirm", PageKind.INVESTMENT_CONFIRM, _LN(r"^前瞻性投资系统·(余额提取|投资)确认")),
    ("§4.2-4 shop confirm", PageKind.SHOP_CONFIRM, _LN(r"^(购买|出售)确认弹窗")),
    ("§4.2-4 ticket keep", PageKind.TICKET_KEEP, _LN(r"^留存招募券弹窗")),
    ("§4.2-4 confirm popup", PageKind.POPUP, _LN(r"^确认弹窗: ")),
    ("§4.2-4 tutorial", PageKind.POPUP, _LN(r"^教程/说明弹窗")),
    ("§4.2-4 no escape", PageKind.POPUP, _LN(r"^无路可逃")),
    ("§4.2-4 seed plant", PageKind.SEED_PLANT, _LN(r"^种子培育: .*数量=")),
    ("§4.2-4 part detail", PageKind.PART_DETAIL, _LN(r"^零件详情: ")),
    ("§4.2-5 parts box", PageKind.PARTS_BOX, _LN(r"^零件箱.*@\d+,\d+")),
    # ark #57-5 (gap 4): the item card popup over the map / shop / loot page → POPUP ITEM_DETAIL (close ✕ only)
    ("ark#57-5 item popup", PageKind.POPUP, lambda s, i: item_popup_line(i)),
    # ark #53: 「追猎(行动力耗尽, 被追上了): 必须打一场特殊战斗 — X | 出发前往@x,y」 = the map-side panel of the forced hunt
    # fight (one button, no options) → a MAP page; policy_nodes.decide_map presses 出发前往 (pending_event_battle)
    ("ark#53 forced hunt", PageKind.MAP, _LN(r"^追猎\(行动力耗尽")),
    ("ark#46 pending battle", PageKind.MAP, _LN(r"^⚠当前节点有一场事件带出来的战斗还没打:.*出发前往@\d+,\d+")),
    ("§4.2-6 N pick 1", PageKind.LOOT_PICK, _LN(r"^\d选1")),
    ("§4.2-6 loot", PageKind.LOOT, _LN(r"^战利品: ")),
    ("§4.2-7 event", PageKind.EVENT, _LN(r"^不期而遇事件=")),
    ("§4.2-8 shop", PageKind.SHOP, _LN(r"^商店=")),
    ("§4.2-8 investment", PageKind.INVESTMENT, _LN(r"^前瞻性投资系统(\(.*?\))?: 当前余额")),
    ("§4.2-9 recruit", PageKind.RECRUIT,
     lambda s, i: _first(i, r"^希望=.*可招募") or (_first(i, r"^希望=") if s == "rogue_recruit" else None)),
    ("§4.2-9 tickets", PageKind.TICKETS, _LN(r"^招募券: ")),
    ("§4.2-9 recruit done", PageKind.RECRUIT_DONE, _LN(r"^招募完成")),
    ("§4.2-9 special recruit", PageKind.SPECIAL_RECRUIT, _LN(r"^干员特别招募")),
    ("§4.2-10 forward step", PageKind.FORWARD_STEP, _LN(r"^先行一步: ")),
    ("§4.2-10 hire", PageKind.HIRE, _LN(r"^应急雇佣")),
    ("§4.2-11 cards", PageKind.CARDS, _LN(r"^选项: ")),
    ("§4.2-12 collectibles", PageKind.COLLECTIBLES, _LN(r"^收藏品列表")),
    ("§4.2-12 enemy intel", PageKind.ENEMY_INTEL, _SC("enemy_intel")),
    ("§4.2-12 commission", PageKind.COMMISSION, _LN(r"^本月委托")),
    ("§4.2-13 trivial", PageKind.TRIVIAL,
     lambda s, i: next((ln for pat, _, _ in ALL_TRIVIAL_RULES for ln in i if re.search(pat, ln)), None)),
    ("ark#59 fullscreen node panel", PageKind.MAP, _LN(r"^节点面板\(整屏立绘")),   # policy_nodes.fullscreen_node_panel
    ("§4.2-14 map", PageKind.MAP, _LN(r"^(当前位置@|地图节点\()")),
    ("§4.2-15 rogue main", PageKind.ROGUE_MAIN, _SC("rogue_main")),
    ("§4.2-15 difficulty", PageKind.DIFFICULTY, _SC("rogue_difficulty")),
    ("§4.2-15 lifegame", PageKind.LIFEGAME, _SC("rogue_lifegame")),
]


def classify_explain(see: SeeDump) -> tuple[PageKind, str, str]:
    """(choice, reason, citation): which page kind, the matched line/scene, and the DESIGN rule."""
    # Loot can still cover the first recruit column during the cross-fade.
    # Dragging here would scroll the highest-rarity candidates out of view.
    if (see.scene == "rogue_recruit" and
            any("可招募: 直接离开 Lv" in line for line in see.info)
            and any(w.t == "直接离开" for w in see.texts)):
        return PageKind.UNKNOWN, "战利品仍覆盖招募列表，等待首屏", "H-07"
    for rule, kind, test in CLASSIFY_RULES:
        hit = test(see.scene, see.info)
        if hit:
            return kind, f"matched {hit[:60]!r}", f"DESIGN {rule}"
    first = see.info[0][:60] if see.info else "no info lines"
    return PageKind.UNKNOWN, f"scene={see.scene}; {first}", "DESIGN §4.2-16 / H-07"


def _payload_for(kind: PageKind, see: SeeDump, hud: Optional[Hud]) -> Any:
    info, w = see.info, see.widgets
    if kind == PageKind.MAP:
        view = parse_map(info)
        node = view.selected
        # The background glyph between the description and the passive notice is not part of either.
        if node and node.name == "得偿所愿" and node.go_label == "加工品前往":
            body = [t.t for t in see.texts if not t.low_conf and 795 <= t.x <= 1250
                    and 205 < t.y < 260 and t.t.endswith("。")]
            notice = [t.t for t in see.texts if not t.low_conf and 1010 < t.x < 1160
                      and 465 <= t.y <= 510 and re.fullmatch(r"[A-Za-z]?将激活概念体", t.t)]
            stray = [t.t for t in see.texts if t.low_conf and len(t.t)==1
                     and 820 < t.x < 1260 and 260 <= t.y < 450]
            if (len(body)==len(notice)==1 and len(stray)<=1
                    and node.desc == body[0] + "".join(stray) + notice[0]):
                node.desc = body[0] + "将激活概念体"
        # At 1280x720 OCR sometimes includes the cost in the text box.
        # Centre on the four-character label as in the split-token reading.
        if node and node.go_label == "步行前往" and node.go_cost == 1 and node.go_xy:
            x,y = node.go_xy
            if (1153 <= x <= 1173 and 548 <= y <= 557 and
                    any(t.t.replace(" ","") == "-1步行前往" and (t.x,t.y)==(x,y) for t in see.texts)):
                node.go_xy = (1194,y)
        return view
    if kind == PageKind.EVENT:
        ev = parse_event(info)
        recover_cut_options(ev, see.texts)                 # IT3-3
        return ev
    if kind == PageKind.SHOP:
        shop = parse_shop(info)
        # A plus sign can merge with a two-digit sale price. Only accept
        # a clear read under that card on a complete, balanced sale page.
        if (shop.tab == "sell" and hud and hud.box_count == len(shop.items)
                and hud.appraisal is not None and not shop.next_row):
            missing = [item for item in shop.items if item.status != "ok" or item.price is None]
            if len(missing) == 1 and missing[0].status == "price_unread" and missing[0].xy:
                item = missing[0]
                x, y = item.xy
                prices = [int(t.t[1:]) for t in see.texts if not t.low_conf
                          and 12 <= t.x-x <= 84 and 79 <= t.y-y <= 111
                          and re.fullmatch(r"\+[1-9][0-9]?", t.t)]
                if len(prices) == 1 and prices[0] + sum(i.price for i in shop.items if i is not item) == hud.appraisal:
                    item.price, item.status = prices[0], "ok"
        return shop
    if kind == PageKind.SHOP_CONFIRM:
        return parse_shop_confirm(info, see.texts)
    if kind == PageKind.INVESTMENT:
        return parse_investment(info)
    if kind == PageKind.INVESTMENT_CONFIRM:
        return parse_investment_confirm(info, w)
    if kind == PageKind.SEED_PLANT:
        return parse_seed_plant(info)
    if kind == PageKind.RECRUIT:
        return parse_recruit(info, see.texts)
    if kind == PageKind.TICKETS:
        tp = parse_tickets(info)
        recover_dead_end_confirm(tp, see.texts)            # LRG #16
        return tp
    if kind == PageKind.RECRUIT_DONE:
        return parse_recruit_done(info)
    if kind == PageKind.TICKET_KEEP:
        return parse_ticket_keep(info)
    if kind == PageKind.SPECIAL_RECRUIT:
        return parse_special_recruit(info, see.texts)
    if kind == PageKind.LOOT:
        return parse_loot(info)
    if kind == PageKind.LOOT_PICK:
        return parse_loot_pick(info, see.texts)
    if kind == PageKind.FORWARD_STEP:
        return parse_forward_step(info)
    if kind == PageKind.HIRE:
        return parse_hire(info)
    if kind == PageKind.PARTS_BOX:
        return parse_parts_box(info)
    if kind == PageKind.PART_DETAIL:
        return parse_part_detail(info)
    if kind == PageKind.CARDS:
        return parse_cards(info, hud)
    if kind == PageKind.FORMATION:
        return parse_formation(info)
    if kind == PageKind.SQUAD_PICK:
        return parse_squad_pick(info)
    if kind == PageKind.BATTLE:
        return parse_battle(info, see.scene)
    if kind == PageKind.POPUP:
        return parse_popup(info, w)
    if kind == PageKind.TRIVIAL:
        return parse_trivial(info, w)
    if kind == PageKind.COLLECTIBLES:
        return parse_collectibles(info)
    if kind == PageKind.ROGUE_MAIN:
        return parse_rogue_main(info)
    close = None
    if kind == PageKind.ENEMY_INTEL:
        close = w.get("back")
    elif kind == PageKind.COMMISSION:
        close = T.FIXED_TAPS["commission_close"]
    return TextPage(lines=list(info), close_xy=close)


def _centered_relic(see: SeeDump, *, settlement=False):
    """Reward overlay without an info line. Only dismiss an exact game-data match."""
    if see.scene != "unknown" or see.info or see.widgets:
        return None
    rows = sorted((t for t in see.texts if not (t.x < 80 and t.y < 65)), key=lambda t: t.y)
    if not (3 <= len(rows) <= 10 and all(550 <= t.x <= 860 and 244 <= t.y <= 500
                                        and not t.low_conf for t in rows)
            and rows[0].y <= 296 and 32 <= rows[1].y - rows[0].y <= 60):
        return None
    import sqlite3
    from contextlib import closing
    try:
        with closing(sqlite3.connect(T.DB_URI, uri=True)) as db:
            matches = db.execute("SELECT usage_plain,description FROM rc_relics WHERE name=?",
                                 (rows[0].t,)).fetchall()
    except sqlite3.Error:
        return None
    normalize = lambda s: re.sub(r"[，,。\s]", "", s or "")
    body = normalize("".join(t.t for t in rows[1:]))
    for effect, desc in matches:
        if not effect or not desc:
            continue
        full = normalize(effect + desc)
        if body == full or (settlement and len(body) >= len(normalize(effect)) + 10 and full.startswith(body)):
            return rows[0].t
    return None


def _inspection_card(see: SeeDump):
    """A bottom-bar inspection is visually similar to a new reward.
    Require actual on-card text and an observed X. Viewing is never a receipt.
    """
    if not ITEM_POPUP_CLOSE or see.scene != "rogue_run" or not any(
            ln.startswith("物品说明卡: ") for ln in see.info):
        return None
    if any(kw in word.t for word in see.texts for kw in (
            "确定", "确认", "丢弃", "装载零件", "取消", "放弃", "NEXT", "是否")):
        return None
    buttons = [t for t in see.texts if t.t in ("X","×","✕","✖","x") and not t.low_conf
               and 633 <= t.x <= 657 and 535 <= t.y <= 561]
    if len(buttons) != 1:
        return None
    rows = [t for t in see.texts if 550 <= t.x <= 860 and 244 <= t.y <= 500]
    # A multi-relic entry bonus can cover 无人商店. The last flavor line
    # is clipped, but the exact effect, title and observed X are intact.
    over_store = any(t.t == "无人商店" and not t.low_conf and t.x < 440 and 440 <= t.y <= 500
                     for t in see.texts)
    name = _centered_relic(SeeDump(scene="unknown", texts=rows), settlement=over_store)
    if not name or not any(ln.startswith(f"物品说明卡: {name} — ") for ln in see.info):
        return None
    return PopupPage(kind=PopupKind.ITEM_DETAIL, text=name, close_xy=(buttons[0].x,buttons[0].y),
                     extra="inspection")


def _settlement_relic(see: SeeDump):
    """Success screen under a batch of acquired relics. Flavor text may be clipped."""
    if (see.scene not in ("unknown", "rogue_run") or see.widgets or len(see.info) != 1
            or not see.info[0].startswith("事件引子/结果页:")
            or "点空白继续" not in see.info[0]
            or not any(t.t == "成功通过" and not t.low_conf and 80 <= t.x <= 265
                       and 505 <= t.y <= 585 for t in see.texts)
            or any(t.t in ("选择", "收下", "确认", "取消", "放弃", "丢弃") for t in see.texts)):
        return None
    rows = [t for t in see.texts if 550 <= t.x <= 860 and 244 <= t.y <= 500]
    name = _centered_relic(SeeDump(scene="unknown", texts=rows), settlement=True)
    return name if name and name != "血孩子" else None


def classify(obs: Union[Observation, SeeDump]) -> Page:
    """Observation (or a bare SeeDump) -> Page with kind, HUD, payload, safety-tagged actions and signature."""
    see = obs.see if isinstance(obs, Observation) else obs
    rogue = obs.rogue if isinstance(obs, Observation) else None
    kind, reason, cite = classify_explain(see)
    hud_line = _first(see.info, r"^步骤/位置=")
    hud = parse_hud(hud_line) if hud_line else None
    page = Page(kind=kind, scene=see.scene, hud=hud, info=list(see.info), texts=list(see.texts),
                widgets=dict(see.widgets), skipped=list(rogue.skipped) if rogue else [])
    try:
        page.payload = _payload_for(kind, see, hud)
    except Exception as ex:                      # a parser bug must never turn into a guess: page becomes UNKNOWN
        page.kind = PageKind.UNKNOWN
        page.payload = TextPage(lines=list(see.info))
        page.unknown_reason = f"parse error on {kind.value}: {type(ex).__name__}: {ex}"
    if page.hud is None:
        page.hud = _covered_hud(page)
    elif page.kind == PageKind.PARTS_BOX:
        _reconcile_box_totals(page)
    if page.kind == PageKind.UNKNOWN and (card := _inspection_card(see)):
        page.kind, page.payload = PageKind.POPUP, card
    if ((page.kind == PageKind.UNKNOWN and (reward := _centered_relic(see)))
            or (page.kind == PageKind.TRIVIAL and isinstance(page.payload, TrivialPage)
                and page.payload.kind == TrivialKind.EVENT_RESULT and (reward := _settlement_relic(see)))):
        page.kind = PageKind.TRIVIAL
        page.payload = TrivialPage(kind=TrivialKind.OBTAINED, text=f"获得收藏品: {reward}",
                                   obtained=reward, script="tap 646,550; ready 3")
    if page.kind == PageKind.UNKNOWN and page.scene in ("unknown", "rogue_run"):
        words = {re.sub(r"[\s，,。]", "", t.t) for t in page.texts}
        if {"离开黑潭", "你耗尽了所有行动力即将返回林间"} <= words:
            page.kind = PageKind.TRIVIAL
            page.payload = TrivialPage(kind=TrivialKind.EVENT_RESULT, text="离开黑潭，返回林间",
                                       script="tap 640,600; ready 5")
    if page.kind == PageKind.UNKNOWN and page.scene == "rogue_run" and page.hud is not None:
        if any(line.startswith("失与得·交换页(") for line in page.info):
            from .exchange import read_panel
            panel = read_panel(page)
            if panel:
                page.kind, page.payload = PageKind.EXCHANGE, panel
    if page.kind in (PageKind.UNKNOWN, PageKind.MAP) and page.scene == "rogue_run" and page.hud is not None:
        # The dimmed grid can still be recognised behind the return notice.
        # Never expose the underlying map's actions, even if the × is obscured.
        over_grid = page.kind == PageKind.MAP
        for t in page.texts:
            match = re.fullmatch(r"([\u4e00-\u9fff·]{1,12})归队了", t.t)
            if not match or not (560 <= t.x <= 720 and 340 <= t.y <= 405):
                continue
            if over_grid:
                page.kind, page.payload = PageKind.UNKNOWN, TextPage(lines=list(see.info))
                page.unknown_reason = "归队提示尚未核准，地图被遮挡"
                crosses = [u for u in page.texts if u.t in ("X","x","×","✕") and not u.low_conf
                           and 632 <= u.x <= 660 and 536 <= u.y <= 564]
                # In the pond the white cross can merge into the forest.
                # Require the missing marker and a separate matching banner
                # with the exact returning operator and the reward.
                covered = (not any(u.t in ("X","x","×","✕") for u in page.texts)
                           and any("没找到当前位置标记" in line for line in page.info)
                           and any(line.startswith("画面提示:") and
                                   f"{t.t} 干员{match[1]}打破了认知边界，带回了2希望" in line
                                   for line in page.info)
                           and any(line.startswith("步骤/位置=未萌生的摇篮") for line in page.info))
                if (len(crosses) != 1 and not covered) or any(re.search("确认购买|确认出售|确定这么做|确认招募|出发前往", u.t)
                                             for u in page.texts):
                    break
            if t.low_conf:
                break
            if any(not u.low_conf and 410 <= u.y <= 460 and 440 <= u.x <= 830 and
                   u.t.startswith(f"干员{match[1]}打破了认知边界") for u in page.texts):
                page.kind = PageKind.TRIVIAL
                page.unknown_reason = ""
                page.payload = TrivialPage(kind=TrivialKind.EVENT_RESULT, text=t.t, script="tap 646,550; ready 3")
                break
    if (page.kind in (PageKind.UNKNOWN, PageKind.MAP) and page.scene in ("rogue_run","unknown")
            and any("正在前往曲折密道的彼端" in t.t
                    and (page.kind == PageKind.UNKNOWN and page.scene == "rogue_run"
                         or (not t.low_conf and 535 <= t.x <= 745 and 615 <= t.y <= 678))
                    for t in page.texts)):
        page.kind = PageKind.TRIVIAL
        page.unknown_reason = ""
        page.payload = TrivialPage(kind=TrivialKind.LOADING, text="曲折密道传送中")
    if page.kind == PageKind.TRIVIAL and page.payload is None:
        page.kind, page.payload = PageKind.UNKNOWN, TextPage(lines=list(see.info))
    if OVERLOAD_RECOVER_ON and page.kind in (PageKind.EVENT, PageKind.UNKNOWN) and overload_title(see.texts):
        pb = recover_overload_box(see.texts)               # GAP-PH-03: 零件超载 discard page read as an event
        if pb is not None and pb.must_discard > 0 and pb.slots:
            was = page.kind.value
            page.kind, page.payload = PageKind.PARTS_BOX, pb
            page.info = list(page.info) + [f"(pilot GAP-PH-03: 零件超载丢弃页被认成「{was}」→ 按零件箱读: "
                                           f"{pb.count}/{pb.cap}, 还要丢 {pb.must_discard} 件)"]
        else:
            page.kind, page.payload = PageKind.UNKNOWN, TextPage(lines=list(see.info))
            page.unknown_reason = "零件超载丢弃页（当前零件数量过多…请选择部分零件进行丢弃）被认成事件，零件数 N/M 没读到 (GAP-PH-03)"
    if page.kind == PageKind.UNKNOWN and not page.unknown_reason:
        page.unknown_reason = reason
    page.actions = build_actions(page)
    page.signature = page_signature(page)
    return page


# ----------------------------------------------------------------------------------------------------------
# actions (DESIGN §4.3, §5)
# ----------------------------------------------------------------------------------------------------------
def page_scopes(page: Page) -> set[str]:
    """FORBIDDEN_ZONES scopes that apply on this page (safety.py should use the same mapping)."""
    s = {"any"}
    if page.kind == PageKind.MAP:
        s.add("map")
        if isinstance(page.payload, MapView) and page.payload.move_panel is not None:
            s.add("move_panel")
    elif page.kind == PageKind.FORMATION:
        s.add("formation")
    elif page.kind in (PageKind.INVESTMENT, PageKind.INVESTMENT_CONFIRM):
        s.add("investment")
    elif page.kind == PageKind.SHOP:
        s.add("shop")
    return s


_TAP_XY = re.compile(r"^(tap\??)\s+(\d+),(\d+)$")


def script_statements(script: str) -> list[str]:
    """';' and newlines both end a statement in arkd (same split as safety.statements; review 2026-11-10)."""
    return [s.strip() for s in re.split(r"[;\n\r]", script or "") if s.strip()]


def script_tap_points(script: str) -> list[XY]:
    out = []
    for st in script_statements(script):
        m = _TAP_XY.match(st)
        if m:
            out.append(_xy(m.group(2), m.group(3)))
    return out


def script_text_targets(script: str) -> list[str]:
    """Text targets inside a script: `tap X`, `tap? X`, `expect X`, `wait X N`, `gone X N` (non-coordinates)."""
    out = []
    for st in script_statements(script):
        parts = st.split()
        if not parts:
            continue
        op = parts[0]
        if op in ("tap", "tap?", "expect") and len(parts) > 1 and not re.fullmatch(r"\d+,\d+", parts[1]):
            out.append(" ".join(parts[1:]))
        elif op in ("wait", "gone") and len(parts) > 1:
            args = parts[1:]
            if args and re.fullmatch(r"\d+(\.\d+)?", args[-1]):
                args = args[:-1]
            if args:
                out.append(" ".join(args))
    return out


def forbidden_text_hit(texts: list[str]) -> Optional[str]:
    for t in texts:
        if not t:
            continue
        for pat, rule in T.FORBIDDEN_TEXT:
            if re.search(pat, t) or re.search(pat, norm(t)):
                return rule
    return None


def forbidden_zone_hit(points: list[XY], scopes: set[str]) -> Optional[tuple[str, str]]:
    for xy in points:
        for name, c, r, rule, scope in T.FORBIDDEN_ZONES:
            if scope in scopes and T.near(xy, c, r):
                return name, rule
    return None


class _B:
    """Action list builder with xy de-duplication and the final safety pass."""

    def __init__(self, page: Page):
        self.page = page
        self.acts: list[Action] = []
        self.used: set[XY] = set()
        self.ocr = [norm(t.t) for t in page.texts]

    def guard(self, s: Optional[str]) -> list[str]:
        """A guard only when it can match an OCR text of THIS page (ark matches exact / prefix / contains)."""
        g = guard_text(s or "")
        while len(g) >= 2:
            if any(g in t for t in self.ocr):
                return [g]
            g = g[:-1]
        return []

    def add(self, kind: ActKind, label: str, target: str = "", xy: Optional[XY] = None, script: str = "",
            guards: Optional[list[str]] = None, cost: Optional[dict[str, int]] = None,
            safety: Safety = Safety.OK, rule: str = "", **meta: Any) -> Action:
        a = Action(kind=kind, label=label, target=target, xy=xy, script=script, guards=list(guards or []),
                   cost=dict(cost or {}), safety=safety, rule=rule, meta=dict(meta))
        self.acts.append(a)
        if xy is not None:
            self.used.add(xy)
        return a

    def tap(self, kind: ActKind, label: str, target: str, xy: Optional[XY], settle: str = "ready 3",
            guard: Optional[str] = None, **kw: Any) -> Optional[Action]:
        if xy is None:
            return None
        g = self.guard(guard) if guard else []
        return self.add(kind, label, target=target, xy=xy, script=f"tap {xy[0]},{xy[1]}; {settle}", guards=g, **kw)

    def scroll(self, name: str, label: str = "") -> Action:
        (x1, y1), (x2, y2), verb = T.SWIPES[name]
        return self.add(ActKind.SCROLL, label or f"滑动 {name}", target=name, xy=None,
                        script=f"{verb} {x1},{y1} {x2},{y2}; ready 2", gesture=name)

    def generic(self) -> None:
        """Remaining `X@x,y` in the info lines -> OTHER (NEEDS_USER), 开始行动 -> BATTLE_START."""
        for ln in self.page.info:
            if ln.startswith("当前位置") or ln.startswith("地图节点"):
                continue
            for m in re.finditer(r"([^\s|:：@]{1,24}?)@(\d+),(\d+)", ln):
                xy = _xy(m.group(2), m.group(3))
                if xy in self.used:
                    continue
                lab = m.group(1)
                if lab.startswith("开始行动"):
                    self.add(ActKind.BATTLE_START, "开始行动 (用户自己按)", target="开始行动", xy=xy,
                             script=f"tap {xy[0]},{xy[1]}", safety=Safety.FORBIDDEN, rule="H-04")
                else:
                    self.add(ActKind.OTHER, f"点 {lab}", target=lab, xy=xy, script=f"tap {xy[0]},{xy[1]}; ready 3",
                             safety=Safety.NEEDS_USER, rule="H-07", generic=True)

    def finish(self) -> list[Action]:
        scopes = page_scopes(self.page)
        for a in self.acts:
            if a.safety == Safety.FORBIDDEN:
                continue
            rule = forbidden_text_hit([a.target] + script_text_targets(a.script))
            zone = forbidden_zone_hit(script_tap_points(a.script) + ([a.xy] if a.xy else []), scopes)
            if rule or zone:
                a.meta.setdefault("orig_kind", a.kind.value)
                if a.kind != ActKind.BATTLE_START:
                    a.kind = ActKind.FORBIDDEN
                a.safety = Safety.FORBIDDEN
                a.rule = rule or zone[1]
                if zone:
                    a.meta["zone"] = zone[0]
        return self.acts


def build_actions(page: Page) -> list[Action]:
    if page.scene == "rogue_team_transition" or (page.kind == PageKind.UNKNOWN and any(
            line.startswith(("物品说明卡: ", "事件页被弹窗遮挡")) for line in page.info)):
        return []
    b = _B(page)
    p = page.payload
    k = page.kind
    if k == PageKind.BATTLE:
        return []                                             # H-04: nothing at all while a battle runs
    if k == PageKind.MAP and isinstance(p, MapView):
        _map_actions(b, p, page)
        relic_button = [t for t in page.texts if t.t == "收藏品" and not t.low_conf
                        and 110 <= t.x <= 240 and 655 <= t.y <= 716]
        if len(relic_button) == 1 and p.selected is None and p.move_panel is None:
            t = relic_button[0]
            b.tap(ActKind.OPEN_RELICS, "核对已持有收藏品", "收藏品", (t.x, t.y), "ready 2", guard="收藏品")
    elif k == PageKind.EXCHANGE and isinstance(p, T.ExchangePage):
        from .exchange import controls
        controls(b, p)
    elif k == PageKind.EVENT and isinstance(p, EventPage):
        _event_actions(b, p)
        if p.title == "溯源" and not any(o.selected for o in p.options):
            box_labels = [t for t in page.texts if t.t.strip() == "零件箱" and t.y >= 600]
            if len(box_labels) == 1:
                label = box_labels[0]
                b.tap(ActKind.OPEN_BOX, "打开零件箱", "零件箱", (label.x, label.y), "wait 收起 4", guard="零件箱")
    elif k == PageKind.SHOP and isinstance(p, ShopPage):
        _shop_actions(b, p)
    elif k == PageKind.SHOP_CONFIRM and isinstance(p, ShopConfirm):
        word = "确认购买" if p.op == "buy" else "确认出售"
        if p.op == "buy":
            b.tap(ActKind.CONFIRM_TRADE, f"{word} {p.name} {p.amount}锭", p.name, p.ok_xy, "ready 8", guard=word,
                  cost={"ingots": p.amount} if p.amount is not None else {}, safety=Safety.COSTLY, rule="R-SH-03",
                  op=p.op, amount=p.amount)
        else:
            b.tap(ActKind.CONFIRM_TRADE, f"{word} {p.name} +{p.amount}锭", p.name, p.ok_xy, "ready 8", guard=word,
                  op=p.op, gain=p.amount)
        b.tap(ActKind.CANCEL, "算了", "算了", p.cancel_xy)
    elif k == PageKind.INVESTMENT and isinstance(p, InvestmentPage):
        if p.withdraw_xy:
            b.add(ActKind.FORBIDDEN, "余额提取 (永不)", "余额提取", p.withdraw_xy, f"tap {p.withdraw_xy[0]},{p.withdraw_xy[1]}",
                  safety=Safety.FORBIDDEN, rule="H-02", orig_kind="withdraw")
        if p.deposit_xy:
            b.add(ActKind.FORBIDDEN, "投资入口 (不进)", "投资入口", p.deposit_xy, f"tap {p.deposit_xy[0]},{p.deposit_xy[1]}",
                  safety=Safety.FORBIDDEN, rule="H-02", orig_kind="deposit")
        b.tap(ActKind.CANCEL, "算了 (离开投资)", "算了", p.leave_xy, rule="H-02")
        b.tap(ActKind.OTHER, "查看投资奖赏", "查看投资奖赏", p.rewards_xy, safety=Safety.NEEDS_USER, rule="H-02")
    elif k == PageKind.INVESTMENT_CONFIRM and isinstance(p, InvestmentConfirm):
        for ln in page.info:
            for m in re.finditer(r"(确认提取|确认投资|确认)@(\d+),(\d+)", ln):
                xy = _xy(m.group(2), m.group(3))
                b.add(ActKind.FORBIDDEN, f"{m.group(1)} (永不)", m.group(1), xy, f"tap {xy[0]},{xy[1]}",
                      safety=Safety.FORBIDDEN, rule="H-02")
        if p.cancel_xy:
            b.tap(ActKind.CANCEL, "算了 (不提取)", "算了", p.cancel_xy, rule="H-02")
    elif k == PageKind.SEED_PLANT and isinstance(p, SeedPlantPage):
        for name, xy in (("最少", p.min_xy), ("最多", p.max_xy), ("减一", p.minus_xy), ("加一", p.plus_xy)):
            b.tap(ActKind.PLANT, f"培育 {name}", name, xy, "ready 3")
        b.tap(ActKind.PLANT, "确认培育", "确认培育", p.confirm_xy, "ready 8", guard="确认培育")
        b.tap(ActKind.CANCEL, "算了", "算了", p.cancel_xy)
    elif k == PageKind.RECRUIT and isinstance(p, RecruitPage):
        _recruit_actions(b, p)
    elif k == PageKind.TICKETS and isinstance(p, TicketsPage):
        for t in p.tickets:
            if t.xy and not t.used:
                b.tap(ActKind.USE_TICKET, f"用 {t.name} 招募", t.name, t.xy, "ready 5", guard=t.name, desc=t.desc)
    elif k == PageKind.RECRUIT_DONE and isinstance(p, RecruitDone):
        b.tap(ActKind.ENTER_RUN, "进入探索", "进入探索", p.enter_xy or T.FIXED_TAPS["recruit_done_enter"], "ready 15",
              team=list(p.team))
    elif k == PageKind.TICKET_KEEP and isinstance(p, TicketKeepPopup):
        b.tap(ActKind.KEEP_TICKET, f"确认留存 {p.ticket}", p.ticket or "确认留存", p.ok_xy, "ready 5", guard="确认留存")
        b.tap(ActKind.CANCEL, "取消", "取消", p.cancel_xy)
    elif k == PageKind.SPECIAL_RECRUIT and isinstance(p, SpecialRecruitPage):
        for t in p.tickets:
            b.tap(ActKind.USE_TICKET, f"选 {t.name}", t.name, t.xy, "ready 3", guard=t.name, note=t.note)
        b.tap(ActKind.USE_TICKET, "去招募", "去招募", p.go_xy, "ready 8", guard="去招募")
        b.tap(ActKind.LEAVE, "离开", "离开", p.leave_xy, "ready 8")
    elif k == PageKind.LOOT and isinstance(p, LootPage):
        for e in p.entries:
            b.tap(ActKind.TAKE, f"{e.verb} {e.label[:30]}", e.label, e.xy, "ready 5", verb=e.verb, loot_kind=e.kind,
                  amount=e.amount)
        b.tap(ActKind.LEAVE, "直接离开 (都不要)", "直接离开", p.leave_xy, "ready 8")
        _leave_confirm_actions(b, p)
    elif k == PageKind.LOOT_PICK and isinstance(p, LootPickPage):
        for c in p.cards:
            b.tap(ActKind.PICK_ONE, f"只拿 {c.name}", c.name, c.xy, "ready 5", category=c.category, verb=c.verb)
        b.tap(ActKind.LEAVE, "都不要", "直接离开", p.leave_xy, "ready 8")
        _leave_confirm_actions(b, p)
    elif k == PageKind.FORWARD_STEP and isinstance(p, ForwardStepPage):
        for i, xy in enumerate(p.avatars, 1):
            b.tap(ActKind.AVATAR, f"头像#{i}", f"avatar#{i}", xy, "ready 3", index=i)
        b.tap(ActKind.CONFIRM, "确认派遣", "确认", p.confirm_xy, "ready 5")
        b.tap(ActKind.CANCEL, "上一步", "上一步", p.back_xy, "ready 5")
    elif k == PageKind.HIRE and isinstance(p, HirePage):
        for c in p.cards:
            b.tap(ActKind.PICK_CARD, f"选 {c.name} " + (f"{c.price}锭" if c.price is not None else f"(价格{c.price_state})"),
                  c.name, c.xy, "ready 3", guard=c.name, price=c.price, price_state=c.price_state,
                  same_class=c.same_class)
        b.tap(ActKind.HIRE_CONFIRM, "雇佣 (先选干员卡)", "雇佣", p.hire_xy, "ready 2", guard="雇佣",
              safety=Safety.COSTLY, rule="R-SH-30", cost_from="selected card price")
        if p.refresh_xy:
            b.tap(ActKind.REFRESH, f"刷新(花费{p.refresh_cost}锭)", "刷新", p.refresh_xy, "ready 3; tap? 确定@800,430,440,110; ready 2", guard="刷新",
                  cost={"ingots": p.refresh_cost} if p.refresh_cost is not None else {}, safety=Safety.COSTLY,
                  rule="R-SH-30")
        b.tap(ActKind.LEAVE, "离开", "离开", p.leave_xy, "ready 8")
    elif k == PageKind.PARTS_BOX and isinstance(p, PartsBoxPage):
        for s in p.slots:
            b.tap(ActKind.DISCARD_SELECT, f"看 {s.name} (准备丢弃)", s.name, s.xy, "wait 丢弃 3", guard=s.name,
                  value=s.value)
        b.tap(ActKind.CLOSE, "收起零件箱", "收起", p.close_xy, "ready 5")
        b.scroll("box_right", "零件箱 往右看")
        b.scroll("box_left", "零件箱 往左看")
    elif k == PageKind.PART_DETAIL and isinstance(p, PartDetailPage):
        if p.discard_xy:
            g = b.guard(p.name)
            b.add(ActKind.DISCARD, f"丢弃 {p.name}", p.name, p.discard_xy,
                  f"tap {p.discard_xy[0]},{p.discard_xy[1]}; tap? 确认; ready 5", guards=g, rule="H-11",
                  category=p.category, value=p.value)
        b.tap(ActKind.CLOSE, "关闭详情", "关闭", p.close_xy or T.FIXED_TAPS["part_detail_close"], "ready 5")
        b.tap(ActKind.OTHER, "上一件", "上一件", p.prev_xy, safety=Safety.NEEDS_USER)
        b.tap(ActKind.OTHER, "下一件", "下一件", p.next_xy, safety=Safety.NEEDS_USER)
    elif k == PageKind.CARDS and isinstance(p, CardsPage):
        for o in p.options:
            b.tap(ActKind.CHOOSE_CARD, f"选卡 {o.name}", o.name, o.xy, "ready 3", guard=o.name, desc=o.desc)
        if p.confirm_xy:
            b.tap(ActKind.CARD_CONFIRM, f"确认 {p.selected}", p.selected or "确认", p.confirm_xy, "ready 5",
                  guard="确定要这么做")
        elif p.options:
            b.add(ActKind.CARD_CONFIRM, "确认 (@肉鸽确认, 只在选卡之后)", "确认", None, "tap @肉鸽确认; ready 5",
                  fallback=True)
        if p.more_right:
            b.scroll("cards_left", "卡片 往左滑看更多")
    elif k == PageKind.FORMATION and isinstance(p, FormationPage):
        for m in p.members:
            b.tap(ActKind.MEMBER, f"点成员 {m.name}", m.name, m.xy, "ready 3", safety=Safety.NEEDS_USER, rule="H-04",
                  temp=m.temp, pick_mode_only=True)
        for i, xy in enumerate(p.empty_slots, 1):
            b.tap(ActKind.MEMBER, f"空位#{i}", f"empty#{i}", xy, "ready 3", safety=Safety.NEEDS_USER, rule="H-04",
                  pick_mode_only=True)
        if p.start_xy:
            b.add(ActKind.BATTLE_START, "开始行动 (用户自己按)", "开始行动", p.start_xy,
                  f"tap {p.start_xy[0]},{p.start_xy[1]}", safety=Safety.FORBIDDEN, rule="H-04")
        b.tap(ActKind.OTHER, "快捷编队", "快捷编队", p.quick_xy, safety=Safety.NEEDS_USER, rule="H-04")
    elif k == PageKind.SQUAD_PICK and isinstance(p, SquadPickPage):
        for c in p.candidates:
            b.tap(ActKind.PICK_CARD, f"选干员 {c.name}", c.name, c.xy, "ready 3", guard=c.name, temp=c.temp)
        for i, s in enumerate(p.skills, 1):
            b.tap(ActKind.SKILL, f"选技能{i} {s.name}", s.name, s.xy, "ready 3", guard=s.name, index=i, current=s.current)
        if p.confirm_xy:
            word = "招募并增益" if p.variant == "boost_recruit" else "确认"
            wait = "ready 2" if p.variant == "boost_recruit" else "ready 8"
            b.tap(ActKind.SQUAD_CONFIRM, word, word, p.confirm_xy, wait, guard=word)
        b.tap(ActKind.CANCEL, "放弃", "放弃", p.giveup_xy, safety=Safety.NEEDS_USER, rule="R-R")
        if p.skills:
            b.scroll("skills_down", "技能 往下滑 (看第3个)")
    elif k == PageKind.POPUP and isinstance(p, PopupPage):
        _popup_actions(b, p)
    elif k == PageKind.TRIVIAL and isinstance(p, TrivialPage):
        pts = script_tap_points(p.script)
        kind = ActKind.WAIT if p.kind == TrivialKind.LOADING else ActKind.CONTINUE
        b.add(kind, f"继续 ({p.kind.value})", p.kind.value, pts[0] if pts else None, p.script)
    elif k == PageKind.COLLECTIBLES and isinstance(p, CollectiblesPage):
        for ln in page.info:
            if ln.startswith("收藏品列表"):
                for m in re.finditer(r"(?:^|\| |: )([^:|]+): [^|]*?@(\d+),(\d+)", ln.split("): ", 1)[-1]):
                    xy = _xy(m.group(2), m.group(3))
                    if xy not in b.used:
                        b.add(ActKind.OTHER, f"看 {m.group(1).strip()}", m.group(1).strip(), xy,
                              f"tap {xy[0]},{xy[1]}; ready 3", safety=Safety.NEEDS_USER)
        b.tap(ActKind.CLOSE, "收起收藏品", "收起", p.close_xy, "ready 5")
    elif k == PageKind.ENEMY_INTEL:
        if "back" in page.widgets:
            b.add(ActKind.CLOSE, "返回 (back)", "back", page.widgets["back"], "back; ready 3")
    elif k == PageKind.COMMISSION:
        xy = T.FIXED_TAPS["commission_close"]
        b.add(ActKind.CLOSE, "关闭本月委托", "关闭", xy, f"tap {xy[0]},{xy[1]}; ready 5")
    elif k == PageKind.ROGUE_MAIN and isinstance(p, RogueMainPage):
        b.tap(ActKind.ENTER_RUN, "继续探索", "继续探索", p.continue_xy, "ready 15", guard="继续探索")
        if p.giveup_xy:
            b.add(ActKind.FORBIDDEN, "放弃本次探索 (永不)", "放弃本次探索", p.giveup_xy,
                  f"tap {p.giveup_xy[0]},{p.giveup_xy[1]}", safety=Safety.FORBIDDEN, rule="R-F-69")
        if p.start_xy:
            b.tap(ActKind.ENTER_RUN, "开始新的探索 (只在 --new-run)", "开始探索", p.start_xy, "ready 15",
                  safety=Safety.NEEDS_USER, rule="R-S-01", new_run=True)
    elif k in (PageKind.DIFFICULTY, PageKind.LIFEGAME):
        pass                                                  # generic pass below: everything NEEDS_USER / FORBIDDEN
    # A detail card overlays other controls. Only the X detected on that card is actionable.
    if not (k == PageKind.POPUP and getattr(p, "extra", None) == "inspection"):
        b.generic()
    return b.finish()


def _map_actions(b: _B, mv: MapView, page: Page) -> None:
    panel_open = mv.move_panel is not None
    if not panel_open:
        for n in mv.nodes:
            if n.xy is None:
                continue
            if n.xy in b.used:
                continue
            rel_s = format_rel(n.rel) if n.source != "nomarker" else "?"
            steps = f" {n.steps}步" if n.steps is not None else ""
            b.add(ActKind.SELECT_NODE, f"选中 {n.label}[{rel_s}]{steps}", n.label, n.xy, f"tap {n.xy[0]},{n.xy[1]}; ready 3",
                  rel=None if n.source == "nomarker" else list(n.rel), steps=n.steps, node_kind=n.kind.value,
                  route=n.route, linked=n.linked, badge=n.badge, source=n.source)
        for e in mv.exits:
            if e.xy is None or e.xy in b.used:
                continue
            b.add(ActKind.SELECT_NODE, f"选中 出口 {e.kind.value}[{format_rel(e.rel)}]", e.kind.value, e.xy,
                  f"tap {e.xy[0]},{e.xy[1]}; ready 3", rel=list(e.rel), steps=e.steps, node_kind=e.kind.value,
                  route=e.route, exit=True, reachable=e.reachable, ap_short=e.ap_short, source="exit_list")
    sel = mv.selected
    if sel is not None:
        if sel.go_xy is not None:
            g = b.guard(sel.go_label) if sel.go_label else []
            b.add(ActKind.GO, f"{sel.go_label}(行动力-{sel.go_cost if sel.go_cost is not None else '?'}) "
                              f"{sel.kind_text}·{sel.name}", sel.name or sel.kind_text, sel.go_xy,
                  f"tap {sel.go_xy[0]},{sel.go_xy[1]}; ready 8", guards=g,
                  cost={"ap": sel.go_cost} if sel.go_cost is not None else {}, safety=Safety.COSTLY, rule="H-09",
                  go_label=sel.go_label, kind_text=sel.kind_text,
                  go_cost_suspect=sel.go_cost is not None and sel.go_cost >= 10)   # LIVE_RUN_GAPS #8
        if sel.intel_xy is not None:
            b.tap(ActKind.OTHER, f"敌方情报 {sel.name}", "敌方情报", sel.intel_xy, safety=Safety.NEEDS_USER)
    if panel_open:
        mp = mv.move_panel
        for o in mp.options:
            b.tap(ActKind.SET_MOVE_MODE, f"装载 {o.name}" + (" (装载中)" if o.loaded else ""), o.name, o.xy, "ready 3",
                  guard=o.name, loaded=o.loaded, uses_left=o.uses_left, rule="H-09")
        if mp.exhaust_xy:
            b.add(ActKind.FORBIDDEN, "直接耗尽行动力 (永不)", "直接耗尽行动力", mp.exhaust_xy,
                  f"tap {mp.exhaust_xy[0]},{mp.exhaust_xy[1]}", safety=Safety.FORBIDDEN, rule="H-03")
        if mp.scrollable:
            b.scroll("move_panel_down", "移动方式列表 往下滑")
            b.scroll("move_panel_up", "移动方式列表 回到顶部")
    else:
        xy = T.FIXED_TAPS["move_panel_open"]
        b.add(ActKind.OPEN_MOVE_PANEL, "打开移动方式面板", "移动方式", xy, f"tap {xy[0]},{xy[1]}; ready 3", rule="H-09")
    xy = T.FIXED_TAPS["map_blank"]
    b.add(ActKind.CLOSE_PANEL, "点地图空白关面板 (40,420)", "关闭面板", xy, f"tap {xy[0]},{xy[1]}; ready 3", rule="H-09")
    if not panel_open:
        if mv.zoomed:
            xy = T.FIXED_TAPS["map_zoom_out"]
            b.add(ActKind.ZOOM_OUT, "缩小地图", "缩小", xy, f"tap {xy[0]},{xy[1]}; ready 3")
        xy = T.FIXED_TAPS["map_locate"]
        b.add(ActKind.LOCATE, "定位到自己", "定位", xy, f"tap {xy[0]},{xy[1]}; ready 3")
        if not mv.marker_missing:
            b.add(ActKind.SCOUT, "scout 读节点详情 (只选中不移动)", "scout", None, "scout n=24")
            b.add(ActKind.MAPSCAN, "mapscan 扫整层", "mapscan", None, "mapscan")


def _event_actions(b: _B, ev: EventPage) -> None:
    for o in ev.options:
        if o.xy[1] > 620:
            b.add(ActKind.FORBIDDEN, f"选项{o.index} {o.title} (被底栏挡住, 先上滑)", o.title, o.xy,
                  f"tap {o.xy[0]},{o.xy[1]}", safety=Safety.FORBIDDEN, rule="H-10", orig_kind="event_option",
                  index=o.index)
            continue
        b.tap(ActKind.EVENT_OPTION, f"选项{o.index} {o.title}" + (f"({o.effect})" if o.effect else ""), o.title, o.xy,
              "wait 确定这么做 3", guard=o.title, index=o.index, effect=o.effect, raw=o.raw, selected=o.selected)
    if ev.confirm_xy:
        x, y = ev.confirm_xy
        if y <= 620:
            b.add(ActKind.EVENT_CONFIRM, "确认 (✓)", "确定这么做", ev.confirm_xy, f"tap {x},{y}; ready 8",
                  guards=b.guard("确定这么做"), selected=next((o.title for o in ev.options if o.selected), None))
        else:
            b.add(ActKind.FORBIDDEN, f"确认 ✓ 在 y={y} (被编队栏挡住, 先 event_up 上滑)", "确定这么做", ev.confirm_xy,
                  f"tap {x},{y}", safety=Safety.FORBIDDEN, rule="H-10", orig_kind="event_confirm")
    b.scroll("event_up", "事件选项 上滑")
    b.scroll("event_down", "事件选项 下滑")


def _shop_actions(b: _B, sp: ShopPage) -> None:
    if sp.investment_xy:
        x, y = sp.investment_xy
        b.add(ActKind.FORBIDDEN, f"余额{sp.investment_balance} (投资系统入口, 永不)", f"余额{sp.investment_balance}",
              sp.investment_xy, f"tap {x},{y}", safety=Safety.FORBIDDEN, rule="H-02")
    for it in sp.items:
        if sp.tab == "sell":
            b.tap(ActKind.SELL, f"卖 {it.name} +{it.price}锭", it.name, it.xy, "wait 确认出售 3", guard=it.name,
                  gain=it.price, price=it.price)
        elif it.status == "ok" and it.price is not None:
            b.tap(ActKind.BUY, f"买 {it.name} {it.price}锭", it.name, it.xy, "wait 确认购买 3", guard=it.name,
                  cost={"ingots": it.price}, safety=Safety.COSTLY, rule="R-SH", price=it.price,
                  affordable=it.affordable, effect=it.effect)
        else:
            b.tap(ActKind.OTHER, f"{it.name} ({it.status})", it.name, it.xy, safety=Safety.NEEDS_USER, status=it.status)
    if sp.refresh_xy:
        b.tap(ActKind.REFRESH, f"刷新(花费{sp.refresh_cost if sp.refresh_cost is not None else '?'}锭)", "刷新",
              sp.refresh_xy, "ready 3; tap? 确定@800,430,440,110; ready 5", guard="刷新",
              cost={"ingots": sp.refresh_cost} if sp.refresh_cost is not None else {}, safety=Safety.COSTLY,
              rule="R-SH-13", cost_unknown=sp.refresh_cost is None)
    b.tap(ActKind.SHOP_TAB, "售卖页签", "售卖页签", sp.sell_tab_xy, "ready 5", guard="售卖", tab="sell")
    b.tap(ActKind.SHOP_TAB, "购买页签", "购买页签", sp.buy_tab_xy, "ready 5", guard="购买", tab="buy")
    if sp.leave_xy:
        x, y = sp.leave_xy
        b.add(ActKind.LEAVE, "离开商店", "离开", sp.leave_xy, f"tap {x},{y}; ready 3; tap? @肉鸽离开确认; ready 8",
              guards=b.guard("离开"))
    b.tap(ActKind.POKE, "试探性碰碰商品 (抢店)", "试探性碰碰商品", sp.poke_xy, safety=Safety.NEEDS_USER, rule="R-SH-31")
    b.tap(ActKind.PLANT, "开始培育", "开始培育", sp.seed_xy, "ready 5", guard="开始培育")
    b.tap(ActKind.OTHER, "批量出售", "批量出售", sp.batch_sell_xy, safety=Safety.NEEDS_USER)
    if sp.next_row:
        b.scroll("shop_rows_up", "货架 上滑看下一行价格")


def _recruit_actions(b: _B, rp: RecruitPage) -> None:
    for c in rp.cards:
        tag = ("(临时)" if c.temp else "") + ("(进阶)" if c.promoted else "")
        hope = "?" if c.hope is None else c.hope
        if c.random_direct or c.suspect_ocr or c.lacking_hope:
            why = "随机直升" if c.random_direct else "希望不足" if c.lacking_hope else "名字/希望没读清"
            b.tap(ActKind.OTHER, f"{c.name}{tag} 希望{hope} ({why})", c.name, c.xy, safety=Safety.NEEDS_USER,
                  hope=c.hope, why=why)
        else:
            b.tap(ActKind.PICK_CARD, f"选 {c.name}{tag} 希望{hope}", c.name, c.xy, "ready 3", guard=c.name,
                  hope=c.hope, temp=c.temp, promoted=c.promoted, level=c.level)
    if rp.confirm_xy:
        sel = next((c for c in rp.cards if rp.detail_name and c.name == rp.detail_name), None)
        cost = {"hope": sel.hope} if sel is not None and sel.hope is not None else {}
        # The animated portrait may keep moving indefinitely. Return to the
        # read loop early. It still checks server feedback and the splash.
        b.tap(ActKind.RECRUIT_CONFIRM, f"确认招募 {rp.detail_name or '(先选卡)'}", rp.detail_name or "确认招募",
              rp.confirm_xy, "ready 1", guard="确认招募", cost=cost, safety=Safety.COSTLY, rule="R-R")
    b.tap(ActKind.KEEP_TICKET, f"把券存下来 (已留存{rp.kept}/{rp.keep_cap})", "把券存下来", rp.keep_xy, "ready 5",
          guard="把券存下来", kept=rp.kept, cap=rp.keep_cap)
    b.tap(ActKind.CANCEL, "放弃 (会丢掉这张券)", "放弃", rp.giveup_xy, safety=Safety.NEEDS_USER, rule="R-R")
    if rp.more_drag:
        b.scroll("recruit_more", "更多干员 (拖动)")


def is_exhaust_popup(p: Any) -> bool:
    """The 「确认直接耗尽剩余行动力?」 confirm dialog (H-03).  Any generic confirm that mentions 耗尽 counts: an OCR
    slip in 行动力 must not turn the exhaust dialog into an ordinary NEEDS_USER confirm (review fix 2026-11-10)."""
    return isinstance(p, PopupPage) and p.kind == PopupKind.OTHER_CONFIRM and "耗尽" in norm(p.text or "")


def _popup_actions(b: _B, p: PopupPage) -> None:
    k = p.kind
    if k == PopupKind.BOX_FULL:
        b.tap(ActKind.CONFIRM, "确认 (打开零件箱整理)", "确认", p.ok_xy, "ready 5", popup=k.value)
        b.tap(ActKind.CANCEL, "取消 (先不走)", "取消", p.cancel_xy, popup=k.value)
    elif k == PopupKind.GIVE_UP:
        if p.ok_xy:
            b.add(ActKind.FORBIDDEN, "确认放弃本次探索 (永不)", "确认放弃", p.ok_xy, "confirm",
                  safety=Safety.FORBIDDEN, rule="R-F-69")
        if p.cancel_xy:
            b.add(ActKind.CANCEL, "不放弃 (cancel)", "不放弃", p.cancel_xy, "cancel; ready 3", popup=k.value)
    elif k == PopupKind.TUTORIAL:
        b.tap(ActKind.CLOSE, f"关闭教程 {p.text}", "关闭", p.close_xy, "ready 3", guard="关闭")
    elif k == PopupKind.ITEM_DETAIL:
        # A batch of awards has NEXT instead of the standalone close icon.
        # Require the acquisition overlay and a distinct, centered control.
        nexts = [t for t in b.page.texts if t.t == "NEXT" and not t.low_conf
                 and 620 <= t.x <= 661 and 545 <= t.y <= 570]
        if (len(nexts) == 1 and "刚获得的东西" in (item_popup_line(b.page.info) or "")
                and p.close_xy and abs(p.close_xy[0]-nexts[0].x) <= 16 and abs(p.close_xy[1]-nexts[0].y) <= 16
                and not any(x in t.t for t in b.page.texts for x in ("丢弃", "装载零件", "确认购买", "确认出售"))):
            b.tap(ActKind.CLOSE, "继续查看已获得的物品 (NEXT)", "NEXT", p.close_xy, "ready 3",
                  guard="NEXT", popup=k.value, reward_next=True)
        else:
            b.tap(ActKind.CLOSE, "关闭物品详情框 (✕)", "✕", p.close_xy, "ready 3", popup=k.value)
    elif k == PopupKind.NO_ESCAPE:
        b.tap(ActKind.CONFIRM, "无路可逃 (进追猎战的编队页)", "无路可逃", p.ok_xy, "ready 8", guard="无路可逃",
              popup=k.value)
    elif k in (PopupKind.HIRED_LEAVES, PopupKind.PREPARE):
        if p.ok_xy:
            b.add(ActKind.FORBIDDEN, "确认 (战斗侧, 用户自己按)", "确认", p.ok_xy, f"tap {p.ok_xy[0]},{p.ok_xy[1]}",
                  safety=Safety.FORBIDDEN, rule="H-04", popup=k.value)
        b.tap(ActKind.CANCEL, "取消", "取消", p.cancel_xy, safety=Safety.NEEDS_USER, rule="H-04", popup=k.value)
    elif is_exhaust_popup(p):
        # 「确认直接耗尽剩余行动力?」 (rogue8/0160): its 确认 IS the exhaust button (H-03), and the popup wording
        # (…耗尽剩余行动力) slips past FORBIDDEN_TEXT 直接耗尽行动力.  POLICY H-03: 弹出这个确认框时点「取消」.
        if p.ok_xy:
            b.add(ActKind.FORBIDDEN, "确认 (直接耗尽行动力, 永不)", "直接耗尽行动力", p.ok_xy,
                  f"tap {p.ok_xy[0]},{p.ok_xy[1]}", safety=Safety.FORBIDDEN, rule="H-03", popup=k.value)
        b.tap(ActKind.CANCEL, "取消 (不耗尽行动力)", "取消", p.cancel_xy, "ready 3", rule="H-03", popup=k.value)
    else:
        b.tap(ActKind.CONFIRM, f"确认 ({p.text[:20]})", "确认", p.ok_xy, "ready 5", safety=Safety.NEEDS_USER,
              rule="H-07", popup=k.value)
        b.tap(ActKind.CANCEL, "取消", "取消", p.cancel_xy, safety=Safety.NEEDS_USER, rule="H-07", popup=k.value)


# ----------------------------------------------------------------------------------------------------------
# signature
# ----------------------------------------------------------------------------------------------------------
def page_signature(page: Page) -> str:
    """Stable short string for loop / no-change detection (DESIGN §4.2)."""
    p, h = page.payload, page.hud
    parts = [page.kind.value]
    if isinstance(p, MapView):
        parts += [f"F{h.floor if h and h.floor is not None else '?'}",
                  f"{p.player_xy[0]},{p.player_xy[1]}" if p.player_xy else "nomarker",
                  f"ap{h.ap if h and h.ap is not None else '?'}",
                  f"sel={p.selected.name if p.selected else ''}",
                  f"panel={'move' if p.move_panel else ''}{'node' if p.panel_covers_map else ''}"]
    elif isinstance(p, EventPage):
        parts += [p.title, ",".join(norm(o.title) for o in p.options),
                  f"sel={next((o.title for o in p.options if o.selected), '')}"]
    elif isinstance(p, T.ExchangePage):
        parts += [p.what, str(p.selected), ",".join(item[0] for item in p.items)]
    elif isinstance(p, ShopPage):
        parts += [p.name, p.tab, f"锭{p.ingots}", ",".join(f"{i.name}:{i.status}" for i in p.items)]
    elif isinstance(p, ShopConfirm):
        parts += [p.op, p.name, str(p.amount)]
    elif isinstance(p, RecruitPage):
        parts += [f"hope{p.hope}", ",".join(c.name for c in p.cards), f"detail={p.detail_name}"]
    elif isinstance(p, HirePage):
        parts += [",".join(c.name for c in p.cards), f"left{p.left}"]
    elif isinstance(p, LootPage):
        parts += [",".join(e.label[:12] for e in p.entries)]
    elif isinstance(p, LootPickPage):
        parts += [",".join(c.name for c in p.cards)]
    elif isinstance(p, PartsBoxPage):
        parts += [f"{p.count}/{p.cap}", ",".join(s.name for s in p.slots), f"must{p.must_discard}"]
    elif isinstance(p, PartDetailPage):
        parts += [p.name]
    elif isinstance(p, CardsPage):
        parts += [p.step, ",".join(o.name for o in p.options), f"sel={p.selected}"]
    elif isinstance(p, SquadPickPage):
        parts += [p.variant, str(p.viewing), ",".join(c.name for c in p.candidates)]
    elif isinstance(p, FormationPage):
        parts += [",".join(m.name for m in p.members)]
    elif isinstance(p, PopupPage):
        parts += [p.kind.value, p.text[:30]]
    elif isinstance(p, TrivialPage):
        parts += [p.kind.value, p.text[:30]]
    elif isinstance(p, TicketsPage):
        parts += [",".join(f"{t.name}:{int(t.used)}" for t in p.tickets)]
    else:
        body = [ln for ln in page.info if not ln.startswith("步骤/位置=")]
        parts += [page.scene, body[0][:40] if body else ""]
    return "|".join(str(x) for x in parts)


# ----------------------------------------------------------------------------------------------------------
# fixture text (fixtures/*.txt)
# ----------------------------------------------------------------------------------------------------------
def split_fixture(text: str) -> tuple[str, Optional[str], str]:
    """Fixture file text -> (frame path, rogue section or None, see section)."""
    lines = text.splitlines()
    frame = lines[0].strip() if lines else ""
    sections: dict[str, list[str]] = {}
    cur: Optional[str] = None
    for ln in lines[1:]:
        if ln.startswith("## ark: "):
            cur = "rogue" if ln.rstrip().endswith("; rogue") else "see" if ln.rstrip().endswith("; see") else ln
            sections[cur] = []
            continue
        if cur is not None:
            sections[cur].append(ln)
    rogue = "\n".join(sections["rogue"]) if "rogue" in sections else None
    see = "\n".join(sections.get("see", []))
    return frame, rogue, see

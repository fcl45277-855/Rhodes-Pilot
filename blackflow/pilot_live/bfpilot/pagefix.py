"""bfpilot.pagefix - live-run page re-classifications (pilot v0.5, live 2026-11-11).  Pure functions on a classified
Page; the engine applies them in observe_and_classify (after the opening's 收获培育成果 fix), so the step loop, the
read-only battle wait and postrun all see the same page.

  run_lost_page        「信息丢失」 (the run-failed card shown after the last life is lost; scene=unknown, no info
                       line; OCR 信息丢失 / 通过提升干员等级、技能等级… / 黑流树海中的道路危机四伏…) → TRIVIAL
                       RUN_SUMMARY that taps 640,600 through to the summary pages.  Live run 11 (02:45): after the
                       fighter's rogue_loss the pilot waited 3600 s on this page (it was UNKNOWN = 'user' to the wait).
  difficulty_ocr_page  the 保密等级 list at low tiers is scene=unknown to ark (no info line; OCR only: 保密,
                       ADDITIONAL, the tier digits at x≈530 y≈220/380/525, 选择@1219,380) → DIFFICULTY page with the
                       same info line ark prints for the tiers it knows, marked "(OCR)".
  theme helpers        which 集成战略 theme a page shows (黑流树海 or another one); used by rognav and the engine's
                       rogue_main guard.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Optional

from bfpilot import types as T
from bfpilot.types import Action, ActKind, Page, PageKind, Safety, TrivialKind

XY = tuple[int, int]

# ----------------------------------------------------------------------------------------------------------
# 1. 信息丢失 (run lost)
# ----------------------------------------------------------------------------------------------------------
RUN_LOST_CONTINUE: XY = (640, 600)
RUN_LOST_TEXT = "本次探索结算页: 结局=信息丢失(本局失败) (信息丢失页, OCR)"
_LOST_EXACT = re.compile(r"信息丢失")
# OCR variants seen by the fighter (fighter/DESIGN §9.1: 信息夫 / 信息庆 / 信息失)
_LOST_VARIANT = re.compile(r"信息[丢夫庆失]")
_LOST_SECONDARY = re.compile(r"提升干员等级|技能等级|危机四伏|黑流树海中的道路")


def is_run_lost(page: Page) -> bool:
    """The 「信息丢失」 card: an exact 信息丢失 word, or an OCR variant plus one of the card's sentences."""
    words = [t.t or "" for t in page.texts or []] + list(page.info or [])
    if any(_LOST_EXACT.search(w) for w in words):
        return True
    return any(_LOST_VARIANT.search(w) for w in words) and any(_LOST_SECONDARY.search(w) for w in words)


def run_lost_page(page: Page) -> Optional[Page]:
    """UNKNOWN 信息丢失 page → TRIVIAL RUN_SUMMARY (continue = tap 640,600).  None when not that page.  Pages parse
    already classified (the ark-known 本次探索结算页 is TRIVIAL RUN_SUMMARY already) are left alone."""
    if page.kind != PageKind.UNKNOWN or page.scene in ("in_battle", "battle_paused", "battle_menu") \
            or not is_run_lost(page):
        return None
    x, y = RUN_LOST_CONTINUE
    script = f"tap {x},{y}; ready 8"
    tp = T.TrivialPage(kind=TrivialKind.RUN_SUMMARY, text=RUN_LOST_TEXT, script=script)
    a = Action(kind=ActKind.CONTINUE, label="继续(信息丢失: 本局失败)", target="结算继续", xy=(x, y), script=script,
               safety=Safety.OK, rule="LIVE_RUN_GAPS run11", meta={"run_lost": True})
    return replace(page, kind=PageKind.TRIVIAL, payload=tp, actions=[a], info=[RUN_LOST_TEXT] + list(page.info or []),
                   signature="trivial|run_summary|信息丢失", unknown_reason="")


def page_is_run_lost(page: Optional[Page]) -> bool:
    """A page that run_lost_page produced (or the raw UNKNOWN card itself)."""
    if page is None:
        return False
    pl = page.payload
    if page.kind == PageKind.TRIVIAL and isinstance(pl, T.TrivialPage) and pl.kind == TrivialKind.RUN_SUMMARY:
        return "信息丢失" in (pl.text or "")
    return page.kind == PageKind.UNKNOWN and is_run_lost(page)


# ----------------------------------------------------------------------------------------------------------
# 2. the difficulty list at low tiers (OCR only)
# ----------------------------------------------------------------------------------------------------------
TIER_X = (500, 560)               # the tier digits sit at x≈511-532
TIER_Y = (150, 720)               # y≈220 / 380 / 525 (+ 670); 「1?@511,107」 (a cut-off tier at the top) is ignored
SELECT_XY: XY = (1219, 380)
SELECT_TOL = 40
OCR_MARK = "(OCR: ark 不认识这一页)"
_TIER = re.compile(r"\d{1,3}")
MAX_TIER = 16                     # NORMAL grades in blackflow.db rc_difficulties
TIER_PITCH = 146                  # px between two tiers (rec: 232→374→(525)→675; run 7: 239→380)
MIDDLE_Y = 377                    # the middle row (选择 applies to it): 374 (rec/rogue 003) .. 380 (run 7)
MIDDLE_TOL = 45
GRID_SLACK = 0.3                  # a row further than 0.3 pitch off the grid = the list is still moving


def tier_candidates(text: str) -> list[int]:
    """The tier numbers an OCR word in the tier column can mean.  A locked tier carries a lock glyph left of the digit
    that OCR reads as one more digit (live run 7: 「39」 = 🔒9; rec rogue8/0313: 「19」), so a 2-3 digit word also
    means its last one / two digits.  Only 0..MAX_TIER."""
    s = (text or "").strip().rstrip("?？").strip()
    if not _TIER.fullmatch(s):
        return []
    out: list[int] = []
    for k in [int(s)] + ([int(s[1:]), int(s[-1])] if len(s) >= 2 else []):
        if 0 <= k <= MAX_TIER and k not in out:
            out.append(k)
    return out


@dataclass
class TierRead:
    rows: list = field(default_factory=list)            # [(candidates, (x, y))] top → bottom
    levels: list = field(default_factory=list)          # [(n, (x, y))] resolved rows, top → bottom
    middle_direct: Optional[int] = None                 # the middle row's own digit (unambiguous)
    middle_inferred: Optional[int] = None               # from the other rows' positions (grid of TIER_PITCH)
    support: int = 0                                    # rows agreeing with middle_inferred
    conflict: bool = False                              # rows disagree / list still moving


def tier_rows(page: Page, extra: Optional[list] = None) -> list:
    """[(candidates, (x, y))] of the tier column (x 500-560, y 150-720), one per row band, top → bottom.  `extra` =
    (text, x, y) rows from ark's info line (they are merged with the OCR words; the OCR word wins a band)."""
    raw: list = []
    for t in page.texts or []:
        if TIER_X[0] <= t.x <= TIER_X[1] and TIER_Y[0] <= t.y <= TIER_Y[1]:
            c = tier_candidates(t.t or "")
            if c:
                raw.append((c, (int(t.x), int(t.y)), 0))
    for s, x, y in extra or []:
        c = tier_candidates(str(s))
        if c and TIER_Y[0] - 60 <= y <= TIER_Y[1]:
            raw.append((c, (int(x), int(y)), 1))
    raw.sort(key=lambda r: (r[1][1], r[2]))
    keep: list = []
    for c, xy, src in raw:
        if keep and abs(xy[1] - keep[-1][1][1]) < 60:        # same band: keep the first (OCR before info)
            continue
        keep.append((c, xy))
    return keep


def read_tiers(page: Page, middle_y: int = MIDDLE_Y, extra: Optional[list] = None) -> TierRead:
    """Which tier is in the middle.  Direct: the middle row's digit.  Inferred: every row votes middle = n + k where
    k = round((y - middle_y) / TIER_PITCH) (higher tiers sit ABOVE the middle).  Rows off the grid (list moving) are
    ignored and flag `conflict`; the inference needs >= 2 rows and no dissent (>= 3 rows: >= 2/3 agree)."""
    tr = TierRead(rows=tier_rows(page, extra))
    votes: dict[int, float] = {}                    # the literal reading weighs 1, a lock-glyph reading 0.6
    rows_for: dict[int, int] = {}
    used = 0
    for cands, (x, y) in tr.rows:
        k = (y - middle_y) / TIER_PITCH
        if abs(k - round(k)) > GRID_SLACK:
            tr.conflict = True
            continue
        used += 1
        seen_m: set = set()
        for i, c in enumerate(cands):
            m = c + round(k)
            if 0 <= m <= MAX_TIER and m not in seen_m:
                seen_m.add(m)
                votes[m] = votes.get(m, 0.0) + (1.0 if i == 0 else 0.6)
                rows_for[m] = rows_for.get(m, 0) + 1
    if votes:
        best = max(votes.values())
        tops = [m for m, v in votes.items() if v == best]
        n = rows_for.get(tops[0], 0) if len(tops) == 1 else 0
        if n >= 2 and (n == used or (used >= 3 and n * 3 >= used * 2)):
            tr.middle_inferred, tr.support = tops[0], n
        elif used >= 2:
            tr.conflict = True
    for cands, (x, y) in tr.rows:
        k = round((y - middle_y) / TIER_PITCH)
        if len(cands) == 1:
            n = cands[0]
        elif tr.middle_inferred is not None and (tr.middle_inferred - k) in cands:
            n = tr.middle_inferred - k
        else:
            continue                                     # ambiguous (e.g. 「13」 = 13 or 🔒3) and nothing to decide by
        tr.levels.append((n, (x, y)))
        if abs(y - middle_y) <= MIDDLE_TOL:
            tr.middle_direct = n
    return tr


def _tiers(page: Page) -> list[tuple[int, XY]]:
    return read_tiers(page).levels


def _select_xy(page: Page) -> Optional[XY]:
    for t in page.texts or []:
        if (t.t or "").strip() == "选择" and abs(t.x - SELECT_XY[0]) <= SELECT_TOL and abs(t.y - SELECT_XY[1]) <= SELECT_TOL:
            return (t.x, t.y)
    return None


def is_difficulty_ocr(page: Page) -> bool:
    texts = page.texts or []
    title = any("保密" in (t.t or "") and t.x >= 950 and t.y <= 100 for t in texts)
    marker = any((t.t or "").upper().startswith("ADDITIONAL") or "难度详情" in (t.t or "") or "增益详情" in (t.t or "")
                 for t in texts)
    # 选择 is absent when the middle tier is locked: the page is still the list (the policy swipes)
    return title and marker and bool(_tiers(page) or read_tiers(page).rows)


def difficulty_ocr_page(page: Page) -> Optional[Page]:
    """UNKNOWN 保密等级 list → DIFFICULTY page whose info line has ark's format (tiers top → bottom, 选择@x,y), plus
    a 选择 action at the OCR position (provenance, H-08).  None when not that page."""
    if page.kind != PageKind.UNKNOWN or not is_difficulty_ocr(page):
        return None
    tiers = _tiers(page)
    sel = _select_xy(page)
    body = " ".join(f"{n}@{x},{y}" for n, (x, y) in tiers)
    line = f"保密等级(难度)列表: {body}" + (f" | 选择@{sel[0]},{sel[1]} (选中间那一档)" if sel else "") + f" | {OCR_MARK}"
    acts = []
    if sel:
        sx, sy = sel
        acts.append(Action(kind=ActKind.OTHER, label="点 选择", target="选择", xy=(sx, sy), script=f"tap {sx},{sy}; ready 3",
                           safety=Safety.NEEDS_USER, rule="R-S-01", meta={"ocr": True}))
    return replace(page, kind=PageKind.DIFFICULTY, payload=T.TextPage(lines=[line]), info=[line] + list(page.info or []),
                   actions=acts, signature="difficulty|ocr|" + body, unknown_reason="")


# ----------------------------------------------------------------------------------------------------------
# 3. themes (集成战略)
# ----------------------------------------------------------------------------------------------------------
BLACKFLOW = re.compile(r"黑流树海|沉[沦仑伦]者的?黑流|沉[沦仑伦]者")
OTHER_THEMES = re.compile(r"水月|深蓝之树|傀影|猩红孤钻|银凇|探索者的|萨卡兹|无终奇语|界园|岁的界园")


def theme_texts(page: Page) -> list[str]:
    out = []
    for ln in page.info or []:
        m = re.search(r"主题=([^|]+)", ln)
        if m:
            out.append(m.group(1).strip())
    return out


def theme_of(page: Page) -> Optional[str]:
    """'blackflow' | 'other' | None (no theme visible).  The info line `主题=X` wins; else the OCR titles."""
    named = theme_texts(page)
    for s in named:
        if BLACKFLOW.search(s):
            return "blackflow"
        if OTHER_THEMES.search(s):
            return "other"
    words = [t.t or "" for t in page.texts or []]
    bf = any(BLACKFLOW.search(w) for w in words)
    other = any(OTHER_THEMES.search(w) for w in words)
    if bf and not other:
        return "blackflow"
    if other and not bf:
        return "other"
    return None


# the theme list (集成战略 → back from a theme's main page; rec rogue5/210-211): one card per theme in a row, the
# card title (沉沦者的黑流树海, OCR 「沉沦者的黑流海」/「沉仑者的黑流渊海」@627,571) and its 「进入主题》」 ~174 px right of the
# title's centre and ~70 px below (801,641).  The top half repeats the highlighted theme's name (水月与深蓝之树@295,196).
ENTER_THEME = re.compile(r"进入主题")
ENTRY_Y = (600, 690)
ENTRY_DX = 174
ENTRY_DX_TOL = 90
ENTRY_DY = (35, 120)


def theme_entries(page: Page) -> list[XY]:
    return [(int(t.x), int(t.y)) for t in page.texts or []
            if not t.low_conf and ENTER_THEME.search(t.t or "") and ENTRY_Y[0] <= t.y <= ENTRY_Y[1]]


def is_theme_list(page: Page) -> bool:
    """The 集成战略 theme list: >= 2 「进入主题」 buttons in the bottom row, and nothing of a run (HUD / map)."""
    if (page.scene or "").startswith("rogue_") or page.kind not in (PageKind.UNKNOWN,):
        return False
    entries = theme_entries(page)
    if len(entries) >= 2:
        return True
    if len(entries) != 1:
        return False
    ex, ey = entries[0]
    words = page.texts or []
    if page.scene == "integrated_themes" and any(
            (BLACKFLOW.search(t.t or "") or OTHER_THEMES.search(t.t or ""))
            and t.y >= 450 and ENTRY_DY[0] <= ey - t.y <= ENTRY_DY[1] for t in words):
        return True
    return (any(t.t == "探索中" and 40 <= ex - t.x <= 155 and abs(t.y - ey) <= 16 for t in words)
            and any("正在游玩其他主题" in t.t and abs(t.y - ey) <= 18 for t in words))


def blackflow_card(page: Page) -> Optional[tuple[XY, XY, str]]:
    """(进入主题 xy, title xy, title text) of the 黑流树海 card on the theme list, or None (not visible / no entry
    under it).  Only card titles in the bottom half count (the header names the highlighted theme)."""
    if not is_theme_list(page):
        return None
    entries = theme_entries(page)
    best = None
    for t in page.texts or []:
        w = t.t or ""
        if t.low_conf or t.y < 450 or not (BLACKFLOW.search(w) or re.search(r"沉论者的黑流", w)) or ENTER_THEME.search(w):
            continue
        for ex, ey in entries:
            dx = abs(ex - (t.x + ENTRY_DX))
            if dx <= ENTRY_DX_TOL and ENTRY_DY[0] <= ey - t.y <= ENTRY_DY[1]:
                if best is None or dx < best[0]:
                    best = (dx, (ex, ey), (int(t.x), int(t.y)), w)
    return None if best is None else (best[1], best[2], best[3])


def reclassify(page: Page) -> Page:
    """All v0.5 re-classifications of an UNKNOWN page (first match wins)."""
    if page.kind != PageKind.UNKNOWN:
        return page
    for fn in (run_lost_page, difficulty_ocr_page):
        try:
            p2 = fn(page)
        except Exception:
            p2 = None
        if p2 is not None:
            return p2
    return page


__all__ = ["run_lost_page", "is_run_lost", "page_is_run_lost", "difficulty_ocr_page", "is_difficulty_ocr", "theme_texts",
           "theme_of", "reclassify", "BLACKFLOW", "OTHER_THEMES", "OCR_MARK", "tier_candidates", "read_tiers", "TierRead",
           "theme_entries", "is_theme_list", "blackflow_card"]

"""Admission for regular five-star recruits and verified free temporary offers.

A named free temporary offer takes priority on exploration tickets. The same
offer is checked when picking, returning to its page, and confirming its name.
Regular five-star cards still require a recommendation for the current squad.
"""
from __future__ import annotations

import copy as _copy
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from bfpilot import policy_ops as P
from bfpilot import types as T
from bfpilot.types import ActKind, Alternative, DecisionKind, Pending

ELIG_ON = True                         # module switch (tests patch it off for the old behaviour)
SQUAD_PICK_ON = True                   # also gate the temp / boost recruit squad-pick pages
STRONG_TIERS = ("first", "second")     # operator_tiers rows that are strong when their `if` (if any) holds
COND_TIERS = ("cond",)                 # rows that are strong only with an `if` that holds
WEAK_MARKERS = ("verified:false", "verified: false", "单源", "单局", "单视频")
DENY_TOL = 60                          # px: a denied pick vs the card it came from
MAX_RETRY = 4
CITES = ["USER-RR-5STAR-GATE", "user 2026-11-27「除了攻略在当前阵容强烈推荐的五星，其他五星都不要招」"]
RECRUIT_PENDING_DROP = ("picked", "retap", "hope", "promotion", "promoted", "direct", "temp", "why", "cites")


@dataclass
class Verdict:
    subject: bool                      # a new 5★ recruit: the gate applies
    allowed: bool
    why: str = ""
    basis: list[str] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return self.subject and not self.allowed


# ---------------------------------------------------------------------------------------------------------------
# the verdict
# ---------------------------------------------------------------------------------------------------------------
def _vars(ctx, cache: Optional[dict]) -> dict:
    if cache is not None and "v" in cache:
        return cache["v"]
    try:
        v = P.build_vars(ctx)
    except Exception:                                  # noqa: BLE001 - no vars: every `if` is unknown → not strong
        v = {}
    if cache is not None:
        cache["v"] = v
    return v


def _account_e2(ctx, name: str) -> Optional[bool]:
    """The account's operator is 精二 (kb row as score_recruit reads it, else profiles.roster()); None = unknown."""
    row = P._kb_op(ctx, name)
    if row:
        try:
            return int(row.get("elite", 0) or 0) >= 2
        except (TypeError, ValueError):
            return None
    try:
        from bfpilot import profiles as _PF
        el = _PF.roster().elite(P.base_name(name))
    except Exception:                                  # noqa: BLE001 - no roster: unknown
        return None
    return (int(el) >= 2) if isinstance(el, int) and not isinstance(el, bool) else None


def _card_vars(ctx, name: str, card, cache: Optional[dict]) -> dict:
    """build_vars + the per-card variables score_recruit adds (can_e2 / can_e2_now); unknown stays None."""
    vv = dict(_vars(ctx, cache))
    if "can_e2" not in vv:
        vv["can_e2"] = _account_e2(ctx, name)
    if "can_e2_now" not in vv:
        hope = ctx.state.hope
        h = getattr(card, "hope", None) if card is not None else None
        after = (hope - h) if isinstance(hope, int) and isinstance(h, int) else None
        try:
            vv["can_e2_now"] = bool(getattr(card, "promoted", False)) or (
                after is not None and after >= P.promote_cost(ctx, name))
        except Exception:                              # noqa: BLE001
            vv["can_e2_now"] = None
    return vv


def _holds(ctx, expr, cache: Optional[dict], name: str = "", card=None) -> Optional[bool]:
    """True / False / None (unknown) for a row's `if`; a missing `if` is True."""
    if expr is None or str(expr).strip() == "":
        return True
    try:
        val, _missing = P.cond(expr, _card_vars(ctx, name, card, cache), P.cond_funcs(ctx))
    except Exception:                                  # noqa: BLE001
        return None
    return val if isinstance(val, bool) else None


def _weak_row(ent: dict) -> bool:
    if ent.get("verified") is False or ent.get("dissent"):
        return True
    txt = " ".join(str(ent.get(k) or "") for k in ("note", "cite", "tier_cite", "note_cite"))
    return any(m in txt for m in WEAK_MARKERS)


def card_rarity(ctx, name: str, hint: Any = None) -> Optional[int]:
    """The card's own 星级 (ark #34: name table or colour band) when given, else the operator tables / DB."""
    if isinstance(hint, int) and not isinstance(hint, bool):
        return hint
    try:
        return P.rarity(ctx, P.base_name(name))
    except Exception:                                  # noqa: BLE001
        return None


def _user_named(ctx, name: str) -> Optional[str]:
    from bfpilot import recruit_systems
    if recruit_systems.prefers_five_star_medic(ctx, name):
        return "五星医疗优先诺威尔，其次乌啾。医者-新典训优先给诺威尔"
    ucf = P.pdget(ctx, "recruit.user_class_first", None)
    if isinstance(ucf, dict):
        for cls, ops in ucf.items():
            if any(P.same_op(name, o) for o in (ops or []) if isinstance(o, str)):
                return f"用户点名 {cls}券优先（recruit.user_class_first）"
    sl = P.pdget(ctx, "hope.user_strong_low", None)
    if isinstance(sl, list) and any(P.same_op(name, o) for o in sl if isinstance(o, str)):
        return "用户点名强力低星（hope.user_strong_low）"
    try:                                               # the user's explicit 作战体系 (desktop app / config), if any
        from bfpilot import recruit_systems as _RS
        plan = _RS.selected(ctx)
        if plan is not None and any(P.same_op(name, t[1]) for t in getattr(plan, "tickets", ()) or ()):
            return f"用户选的作战体系「{plan.name}」点名"
    except Exception:                                  # noqa: BLE001 - module absent (older pilot copy)
        pass
    return None


def strong_basis(ctx, name: str, card=None, cache: Optional[dict] = None) -> tuple[Optional[str], str]:
    """(basis, why-not).  basis = why this 5★ is strongly recommended for the current lineup; None = it is not."""
    n = P.base_name(name)
    if any(P.same_op(n, x) for x in P.never_names(ctx)):
        return None, f"{n} 在不抓名单"
    un = _user_named(ctx, n)
    if un:
        return un, ""
    try:
        plan = P.squad_plan_entry(ctx, n, _vars(ctx, cache), card)
    except Exception:                                  # noqa: BLE001
        plan = None
    if isinstance(plan, dict):
        return (f"分队招募计划 {plan.get('id') or ''}: {plan.get('why') or ''}".strip(), "")
    _cls, ent = P.tier_entry(ctx, n)
    if ent is None:
        if P.useful_5star(ctx, n):
            return None, f"{n} 只在 hope.useful_5star 名单里（一条名字，不算当前阵容强推）"
        return None, f"{n} 不在抓位表 / 分队计划里"
    tier = str(ent.get("tier") or "")
    if _weak_row(ent):
        return None, f"{n} 的抓位表条目是单源 / 未核实（不当强推）"
    expr = ent.get("if")
    if ent.get("rank_as_6star") or tier in STRONG_TIERS:
        h = _holds(ctx, expr, cache, n, card)
        if h is True:
            what = "按六星主力对待（rank_as_6star）" if ent.get("rank_as_6star") else f"抓位表 {tier}"
            return f"{what}{'，条件 ' + str(expr) + ' 成立' if expr else ''}", ""
        return None, f"{n} 抓位表 {tier} 的条件 {expr} {'不成立' if h is False else '未知'}"
    if tier in COND_TIERS:
        if not expr:
            return None, f"{n} 是条件卡但没有可判断的条件"
        h = _holds(ctx, expr, cache, n, card)
        if h is True:
            return f"抓位表条件卡，条件 {expr} 成立", ""
        return None, f"{n} 条件卡的条件 {expr} {'不成立' if h is False else '未知'}（不当强推）"
    return None, f"{n} 在抓位表里只是 {tier or '?'} 档（低星补位，不是当前阵容强推）"


def _ticket_mismatch(ctx, name):
    """Only compare a known single-class voucher with an unambiguous operator."""
    pen = P.pending_of(ctx, "recruit")
    if not pen or not name or name == "阿米娅" or name.startswith("预备干员"):
        return ""
    cls = pen.data.get("cls")
    if cls not in P.CLASSES:
        return ""
    ticket = P.norm(pen.data.get("ticket") or "")
    # After a card pick, cls alone can be inferred from a mixed promotion list.
    if ticket not in (cls, cls + "招募券"):
        return ""
    from bfpilot import policy_shop
    actual = policy_shop._db_class(name)
    if actual in P.CLASSES and actual != cls:
        return f"{cls}券上读到{actual}干员{name}，需要重读卡片"
    return ""


def verdict(ctx, name: str, *, promoted: bool = False, rarity_hint: Any = None, card=None,
            cache: Optional[dict] = None, initial: bool = False, temporary_offer: bool = False) -> Verdict:
    from bfpilot import recruit_systems
    n = P.base_name(name or "")
    mismatch = _ticket_mismatch(ctx, n)
    if mismatch:
        return Verdict(True, False, mismatch)
    if not recruit_systems.allows_name(ctx, n, temporary=temporary_offer or bool(getattr(card, "temp", False))):
        return Verdict(True, False, recruit_systems.restriction(ctx, n))
    if temporary_offer or (card is not None and P.free_temp_offer(card)):
        return Verdict(False, True, "已识别的免费临时招募")
    if not n or n.startswith("预备干员"):
        return Verdict(False, True)
    if card_rarity(ctx, n, rarity_hint) != 5:
        return Verdict(False, True)
    probe = card if card is not None else T.RecruitCard(name=n, promoted=bool(promoted))
    try:
        if P.is_promotion_card(ctx, probe, initial):
            return Verdict(False, True, f"{n} 是队里干员的进阶")
    except Exception:                                  # noqa: BLE001
        pass
    if P.in_squad(ctx, n):
        return Verdict(False, True, f"{n} 已在队里")
    basis, why_not = strong_basis(ctx, n, card, cache)
    if basis:
        return Verdict(True, True, f"{n}: {basis}", [basis])
    return Verdict(True, False, why_not or f"{n} 不是当前阵容攻略强推的五星")


def _card_verdict(ctx, c, cache) -> Verdict:
    if getattr(c, "random_direct", False):
        return Verdict(False, True)
    return verdict(ctx, c.name, promoted=bool(getattr(c, "promoted", False)), rarity_hint=getattr(c, "rarity", None),
                   card=c, cache=cache)


# ---------------------------------------------------------------------------------------------------------------
# recruit page
# ---------------------------------------------------------------------------------------------------------------
def _near(a, b, tol: int = DENY_TOL) -> bool:
    try:
        return a is not None and b is not None and abs(int(a[0]) - int(b[0])) <= tol and abs(int(a[1]) - int(b[1])) <= tol
    except (TypeError, ValueError, IndexError):
        return False


def filter_view(rp, ctx, deny_xy=(), cache: Optional[dict] = None) -> tuple[Any, list[tuple[Any, Verdict]]]:
    """(page view without the blocked 5★ cards, [(card, verdict)] removed)."""
    keep, out = [], []
    for c in list(rp.cards or []):
        if any(_near(c.xy, d) for d in deny_xy):
            out.append((c, Verdict(True, False, f"{c.name} 详情确认后是不准入的五星")))
            continue
        vd = _card_verdict(ctx, c, cache)
        if vd.blocked:
            out.append((c, vd))
        else:
            keep.append(c)
    if not out:
        return rp, []
    view = _copy.copy(rp)
    view.cards = keep
    return view, out


def clean_seen(ctx, cache: Optional[dict] = None) -> list[str]:
    """Drop blocked 5★ from flags.recruit_seen (the cross-page memory); the names removed."""
    fl = ctx.state.flags
    seen = (fl or {}).get("recruit_seen")
    if not isinstance(seen, dict) or not seen:
        return []
    gone = []
    for n, v in list(seen.items()):
        v = v if isinstance(v, dict) else {}
        vd = verdict(ctx, n, promoted=bool(v.get("promoted")), rarity_hint=v.get("rarity"), cache=cache,
                     temporary_offer=bool(v.get("temp")) and v.get("hope") == 0)
        if vd.blocked:
            gone.append(n)
    if gone:
        fl["recruit_seen"] = {k: v for k, v in seen.items() if k not in gone}
    return gone


def _pending_target_verdict(ctx, rp, pend, cache) -> Optional[Verdict]:
    tgt = P.base_name(pend.target or "")
    if not tgt:
        return None
    mismatch = _ticket_mismatch(ctx, tgt)
    if mismatch:
        return Verdict(True, False, mismatch)
    card = next((c for c in rp.cards or [] if c.name and P.same_op(c.name, tgt)
                 and bool(c.promoted) == bool(pend.data.get("promoted"))), None) \
        or next((c for c in rp.cards or [] if c.name and P.same_op(c.name, tgt)), None)
    if pend.data.get("promotion"):
        return Verdict(False, True)
    if card is not None:
        return _card_verdict(ctx, card, cache)
    return verdict(ctx, tgt, promoted=bool(pend.data.get("promoted")), cache=cache,
                   temporary_offer=bool(pend.data.get("temp")) and pend.data.get("hope") == 0)


def _inner(mod: str, fn: str) -> Callable:
    eng = sys.modules.get("bfpilot.engine")
    ov = getattr(eng, "_OVERRIDES", {}) if eng is not None else {}
    f = ov.get(f"{mod}.{fn}")
    if f is not None:
        return f
    m = P if mod == "policy_ops" else __import__(f"bfpilot.{mod}", fromlist=[fn])
    return getattr(m, fn)


def _page_with(page, payload):
    p2 = _copy.copy(page)
    p2.payload = payload
    return p2


def _names(rows: list, k: int = 4) -> str:
    ns = []
    for r in rows:
        n = P.base_name(r if isinstance(r, str) else r[0].name)
        if n not in ns:
            ns.append(n)
    return "、".join(ns[:k]) + (f" 等 {len(ns)} 名" if len(ns) > k else "")


def _annotate(d, removed: list, seen_gone: list, tgt_note: str) -> None:
    if not (removed or seen_gone or tgt_note) or d is None:
        return
    parts = []
    if tgt_note:
        parts.append(tgt_note)
    if removed:
        parts.append(f"跳过非当前阵容攻略强推的五星 {_names(removed)}")
    gone = [n for n in seen_gone if not any(P.same_op(n, c.name) for c, _v in removed)]
    if gone:
        parts.append(f"翻页记忆里去掉 {_names(gone)}")
    note = "五星准入：" + "；".join(parts)
    d.reason = f"{d.reason}；{note}" if d.reason else note
    if d.question and d.kind == DecisionKind.STOP:
        d.question = f"{d.question}（{note}）"
    for c in CITES:
        if c not in d.cites:
            d.cites.append(c)
    have = {a.label for a in d.alternatives or []}
    for c, vd in removed[:3]:
        lab = f"{c.name}(希望{c.hope})"
        if lab not in have:
            d.alternatives.append(Alternative(label=lab, score=None, why_not=f"五星准入：{vd.why}"))


def _picked_name(d) -> tuple[Optional[str], bool]:
    a = d.action
    if d.kind != DecisionKind.ACT or a is None:
        return None, False
    if a.kind == ActKind.PICK_CARD and not (a.meta or {}).get("inspect"):
        p = d.pending
        if p is not None and p.kind == "recruit" and p.target:
            return p.target, bool(p.data.get("promoted")) and not p.data.get("promotion")
        return a.target or None, False
    return None, False


def decide_recruit(page, ctx):
    """Engine route for PageKind.RECRUIT: policy_ops.decide_recruit behind the 5★ admission gate."""
    inner = _inner("policy_ops", "decide_recruit")
    rp = getattr(page, "payload", None)
    if not ELIG_ON or not isinstance(rp, T.RecruitPage) or P._is_initial(ctx):
        return inner(page, ctx)
    cache: dict = {}
    seen_gone = clean_seen(ctx, cache)
    st = ctx.state
    saved = st.pending
    tgt_note = ""
    pend = P.pending_of(ctx, "recruit")
    if pend is not None and pend.target:
        vd = _pending_target_verdict(ctx, rp, pend, cache)
        if vd is not None and vd.blocked:
            data = {k: v for k, v in (pend.data or {}).items() if k not in RECRUIT_PENDING_DROP}
            st.pending = Pending("recruit", "", data, created_step=pend.created_step, ttl=pend.ttl)
            tgt_note = f"已选中的 {P.base_name(pend.target)} 不确认（{vd.why}），重新选"
    deny: list = []
    try:
        for _ in range(MAX_RETRY + 1):
            if deny:                                       # a retry: the policy may have remembered the denied name
                seen_gone += [n for n in clean_seen(ctx, cache) if n not in seen_gone]
            view, removed = filter_view(rp, ctx, deny, cache)
            d = inner(_page_with(page, view), ctx)
            name, promoted = _picked_name(d)
            if name:
                # the policy's view may carry a full name read from 左侧详情 (ark #54) for a short-named card
                card = next((c for c in view.cards if c.name and P.same_op(c.name, name)), None)
                vd = _card_verdict(ctx, card, cache) if card is not None \
                    else verdict(ctx, name, promoted=promoted, cache=cache)
                if vd.blocked:
                    xy = d.action.xy if d.action is not None else None
                    if xy is None or any(_near(xy, x) for x in deny):
                        break
                    deny.append(xy)
                    continue
            a = d.action
            if d.kind == DecisionKind.ACT and a is not None and a.kind == ActKind.RECRUIT_CONFIRM and not tgt_note:
                # fail-safe: the pre-check above already dropped a blocked pending target
                p0 = saved
                tname = P.base_name(getattr(p0, "target", "") or a.target or "")
                pdata = (getattr(p0, "data", None) or {}) if p0 is not None else {}
                if tname and not pdata.get("promotion"):
                    vd = _pending_target_verdict(ctx, rp, p0, cache) if p0 else verdict(ctx, tname, cache=cache)
                    if vd.blocked:
                        return P.stop(f"想确认招募 {tname}，但它是不准入的五星（{vd.why}）。不确认；要招谁？",
                                      "五星准入：拒绝确认", list(CITES) + ["H-07"])
            if d.kind == DecisionKind.STOP and tgt_note and d.pending is None and not d.clear_pending:
                d.pending = st.pending                     # keep the ticket context, never the blocked target
            seen_gone += [n for n in clean_seen(ctx, cache) if n not in seen_gone]
            memo_seen = (d.memo or {}).get("flags.recruit_seen")
            if isinstance(memo_seen, dict):
                for n in seen_gone:
                    memo_seen.pop(n, None)
            _annotate(d, removed, seen_gone, tgt_note)
            return d
        return P.stop("招募页: 选来选去都是不准入的五星（名字在左侧详情里确认后才知道）。招谁 / 存券 / 放弃？",
                      "五星准入：重试上限", list(CITES) + ["H-07"])
    finally:
        if tgt_note:
            st.pending = saved                             # state.apply sets the decision's pending afterwards


# ---------------------------------------------------------------------------------------------------------------
# squad-pick recruit variants (临时招募 / 收藏品增益招募)
# ---------------------------------------------------------------------------------------------------------------
def decide_squad_pick(page, ctx):
    """Engine route for PageKind.SQUAD_PICK: policy_ops.decide_squad_pick; its temp / boost recruit variants behind
    the 5★ admission gate (squad members' 进阶 are not gated)."""
    inner = _inner("policy_ops", "decide_squad_pick")
    sp = getattr(page, "payload", None)
    if not (ELIG_ON and SQUAD_PICK_ON) or not isinstance(sp, T.SquadPickPage) \
            or sp.variant not in ("temp_recruit", "boost_recruit") or P._is_initial(ctx):
        return inner(page, ctx)
    cache: dict = {}
    st = ctx.state
    saved = st.pending
    tgt_note = ""
    pend = P.pending_of(ctx, "squad")
    def recipient_verdict(name):
        if sp.variant == "boost_recruit" and P.formal_member(ctx, name):
            return Verdict(False, True)
        return verdict(ctx, name, cache=cache, temporary_offer=sp.variant == "temp_recruit")

    if pend is not None and pend.target:
        vd = recipient_verdict(pend.target)
        if vd.blocked:
            st.pending = None
            tgt_note = f"已选中的 {P.base_name(pend.target)} 不确认（{vd.why}），重新选"

    def blocked(m) -> Optional[Verdict]:
        vd = recipient_verdict(m.name)
        return vd if vd.blocked else None

    removed = [(m, v) for m in sp.candidates for v in [blocked(m)] if v is not None]
    try:
        if not removed and not tgt_note:
            return inner(page, ctx)
        view = _copy.copy(sp)
        view.candidates = [m for m in sp.candidates if not any(m is r for r, _ in removed)]
        if not view.candidates:
            what = "临时招募" if sp.variant == "temp_recruit" else "收藏品增益招募"
            d = P.stop(f"{what}页只有不准入的五星 {[m.name for m, _ in removed]}（不是当前阵容攻略强推）。"
                       f"不招；放弃还是招谁？", "五星准入：没有可招的候选", list(CITES) + ["H-07"])
            return d
        d = inner(_page_with(page, view), ctx)
        a = d.action
        if d.kind == DecisionKind.ACT and a is not None and a.kind == ActKind.PICK_CARD:
            vd = recipient_verdict(a.target or "")
            if vd.blocked:
                return P.stop(f"想选 {a.target}，但它是不准入的五星（{vd.why}）。招谁？", "五星准入",
                              list(CITES) + ["H-07"])
        rows = [(T.RecruitCard(name=m.name, temp=m.temp, hope=0, xy=m.xy), v) for m, v in removed]
        _annotate(d, rows, [], tgt_note)
        return d
    finally:
        if tgt_note:
            st.pending = saved


__all__ = ["Verdict", "verdict", "strong_basis", "card_rarity", "filter_view", "clean_seen", "decide_recruit",
           "decide_squad_pick", "ELIG_ON", "SQUAD_PICK_ON"]

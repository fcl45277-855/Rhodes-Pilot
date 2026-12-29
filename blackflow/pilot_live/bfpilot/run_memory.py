"""A bounded, observational ledger. It never credits a reward or spends a resource."""
from __future__ import annotations

from copy import deepcopy

from bfpilot import types as T

KEY = "_decision_feedback_v1"
LIMIT = 10
MAX_WAIT = 5
P, A = T.PageKind, T.ActKind
RESOURCES = ("ap", "ingots", "hope", "life", "shield", "relic_count", "box_count", "box_cap", "appraisal")
SELECTIONS = {A.BUY, A.SELL, A.SELECT_NODE, A.PICK_CARD, A.CHOOSE_CARD, A.DISCARD_SELECT, A.AVATAR}
BATTLE_PAGES = {P.BATTLE, P.FORMATION}
COSTS = {A.GO: "ap", A.RECRUIT_CONFIRM: "hope", A.HIRE_CONFIRM: "ingots", A.REFRESH: "ingots"}


def _book(st, create=True):
    book = st.flags.get(KEY)
    if not isinstance(book, dict) or book.get("run_id") != st.run_id:
        book = dict(run_id=st.run_id, recent=[], pending=None, warnings=[])
        if create:
            st.flags[KEY] = book
    return book


def summary(st) -> dict:
    """Detached context for the model, safe to request before the first live step."""
    book = _book(st, create=False)
    return deepcopy({k: book[k] for k in ("recent", "pending", "warnings")})


def _warn(book, text):
    book["warnings"] = (book["warnings"] + [text])[-5:]


def _read(st, page):
    # State can contain predicted shop cash, post-click inventory or an old HUD.
    # Only use counters actually printed on this observation.
    result = {}
    for key in RESOURCES:
        n = getattr(page.hud, key, None)
        panel = getattr(page.payload, key, None) if key in ("ingots", "hope") else None
        if n is None:
            n = panel
        if type(n) is not int or n < 0 or panel is not None and panel != n:
            continue
        if key == "ap" and st.flags.get("ap_suspect"):
            continue
        if key == "hope" and isinstance(page.payload, T.RecruitPage) and page.payload.detail_name:
            # A selected card can display the post-recruitment preview.
            continue
        if key == "life" and n == 0 and st.life:
            continue
        result[key] = n
    return result


def _expected(page, decision):
    a = decision.action
    if a.kind in SELECTIONS:
        return {}
    # The policy knows bonuses such as 多边贸易's third sale. Never apply both
    # its signed expectation and the unsigned price of the same transaction.
    expected = {k: n for k, n in getattr(decision.expect, "hud", {}).items()
                if k in RESOURCES and type(n) is int}
    key = COSTS.get(a.kind)
    if key and type(a.cost.get(key)) is int:
        expected.setdefault(key, -a.cost[key])
    if a.kind == A.CONFIRM_TRADE and isinstance(page.payload, T.ShopConfirm):
        trade = page.payload
        if trade.op in ("buy", "sell") and type(trade.amount) is int:
            expected.setdefault("ingots", trade.amount * (-1 if trade.op == "buy" else 1))
    if a.kind == A.TAKE and isinstance(page.payload, T.LootPage):
        hits = [x for x in page.payload.entries if x.xy == a.xy and x.kind == "ingots"]
        if len(hits) == 1 and type(hits[0].amount) is int:
            expected.setdefault("ingots", hits[0].amount)
    return expected


def _finish(book, step, status, after=None, page=None, *, deferred=None):
    row = deferred if deferred is not None else book["pending"]
    if not row:
        return
    before, expected = row["before"], row["expected_delta"]
    after = after or {}
    observed = {k: after[k] - before[k] for k in RESOURCES if k in after and k in before
                and (before[k] != after[k] or k in expected)}
    attributed = {}
    if status == "observed" and expected:
        if not expected.keys() <= observed.keys():
            status = "unknown"
        elif any(observed[k] != n for k, n in expected.items()):
            status = "mismatch"
            _warn(book, f"第 {row['step']} 步「{row['label']}」的实际变化与预期不符，下一步请核对面板。")
        elif row.get("verified_page") is False:
            status = "uncertain"
        else:
            status = "matched"
            attributed = dict(expected)
    row.update(status=status, observed_step=step, after_page=page.kind.value if page else None,
               observed_delta=observed, attributed_delta=attributed,
               unattributed_delta={k: v for k, v in observed.items() if k not in attributed})
    if status in ("unknown", "interrupted", "uncertain") and expected:
        _warn(book, f"第 {row['step']} 步「{row['label']}」未核实，不能据此再次扣费或发放奖励。")
    book["recent"] = (book["recent"] + [row])[-LIMIT:]
    if deferred is None:
        book["pending"] = None


def _battle(page):
    return page.kind in BATTLE_PAGES or (isinstance(page.payload, T.TrivialPage)
                                         and page.payload.kind == T.TrivialKind.BATTLE_RESULT)


def on_observe(st, page, step, verify_prev):
    """Called after state.observe and check_prev. Re-reading a frame cannot close a row twice."""
    if st.mode != "live":
        return
    book = _book(st)
    if step <= book.get("observed", -1):
        return
    book["observed"] = step
    row = book["pending"]
    # A 新典训 opens the recipient picker before the shop balance is visible.
    # Keep its receipt separate from the model's choice of operator.
    boost = page.kind == P.SQUAD_PICK and getattr(page.payload, "variant", None) == "boost_recruit"
    trade = book.get("training_trade")
    if trade:
        transient = page.kind == P.TRIVIAL and getattr(page.payload, "kind", None) in (
            T.TrivialKind.LOADING, T.TrivialKind.ANIMATION)
        if trade["floor"] != st.floor or step - trade["step"] > MAX_WAIT or not (
                boost or transient or page.kind == P.SHOP):
            _finish(book, step, "interrupted", deferred=book.pop("training_trade"))
        elif page.kind == P.SHOP:
            _finish(book, step, "observed", _read(st, page), page, deferred=book.pop("training_trade"))
    if (boost and row and step == row["step"] + 1 and row["floor"] == st.floor
            and row["action"] == A.CONFIRM_TRADE.value and row["target"].endswith("-新典训")
            and row["expected_delta"].get("ingots", 0) < 0 and not trade):
        row["verified_page"] = (verify_prev or {}).get("ok")
        book["training_trade"], book["pending"] = row, None
        return
    if _battle(page):
        if row:
            row["interrupted"] = "battle"
        # A battle summary contains no operator, position, gesture or replay.
        if not book.get("battle"):
            book["battle"] = dict(step=step, floor=st.floor, before=book.get("last", {}))
        return
    if page.kind == P.TRIVIAL and getattr(page.payload, "kind", None) in (
            T.TrivialKind.LOADING, T.TrivialKind.ANIMATION, T.TrivialKind.FLOOR_TITLE):
        return
    if page.kind == P.UNKNOWN:
        if row:
            row["interrupted"] = "unknown_page"
        return
    now = _read(st, page)
    battle = book.get("battle")
    if battle and now:
        book.pop("battle")
        if not row:
            row = book["pending"] = dict(**battle, action="battle_interval", label="战斗前后",
                                          expected_delta={}, interrupted="battle")
    if now:
        book["last"] = now
    if not row or step <= row["step"]:
        return
    if row["floor"] is not None and st.floor is not None and row["floor"] != st.floor:
        _finish(book, step, "floor_changed", now, page)
        return
    if row.get("interrupted"):
        if now or step - row["step"] >= MAX_WAIT:
            _finish(book, step, "interrupted", now, page)
        return
    expected = row["expected_delta"]
    if step == row["step"] + 1 and isinstance(verify_prev, dict):
        row["verified_page"] = verify_prev.get("ok")
    if expected and not expected.keys() <= now.keys():
        if step - row["step"] >= MAX_WAIT:
            _finish(book, step, "unknown", now, page)
        return
    # The first frame after a trade can still be the dialog or show the old
    # cash balance. One later observation can disambiguate it without a retry.
    same = expected and all(now[k] == row["before"].get(k) for k in expected)
    if same and any(expected.values()) and not row.get("rechecked"):
        row["rechecked"] = True
        return
    if row.get("rechecked") and page.kind == P.SHOP and row["action"] == A.CONFIRM_TRADE.value:
        row["verified_page"] = True
    if row["action"] == A.CONFIRM_TRADE.value and page.kind != P.SHOP:
        row["verified_page"] = False
    _finish(book, step, "observed", now, page)


def on_result(st, page, step, decision, out, reply):
    """Called after state.apply. A successful input starts an observation, never a receipt."""
    if st.mode != "live":
        return
    book = _book(st)
    if step <= book.get("result", -1):
        return
    book["result"] = step
    if out.kind == "handover" and (_battle(page) or getattr(page.payload, "kind", None) == T.TrivialKind.LOADING):
        book.setdefault("battle", dict(step=step, floor=st.floor, before=book.get("last", {})))
        if book["pending"]:
            book["pending"]["interrupted"] = "battle"
        return
    if out.kind != "acted" or decision.kind != T.DecisionKind.ACT or _battle(page):
        return
    from bfpilot.llm_decision import STRATEGIC
    a = decision.action
    if not a or a.kind.value not in STRATEGIC:
        return
    if book["pending"]:
        _finish(book, step, "unknown")
    book.pop("battle", None)
    before = _read(st, page)
    target = a.target or ""
    prev = book["recent"][-1] if book["recent"] else None
    adjacent = (prev and prev["step"] == step - 1 and prev["floor"] == st.floor
                and prev["status"] == "observed" and prev.get("verified_page") is not False)
    # Reuse a pre-selection read only for a matching, adjacent two-step flow.
    # The selected node panel often hides AP. No other stored balance is a receipt.
    cell = None
    if a.kind in (A.GO, A.SELECT_NODE):
        cell = a.meta.get("cell") or getattr(decision.pending, "data", {}).get("cell")
        if cell:
            cell = list(cell)
        if (adjacent and cell and prev["action"] == A.SELECT_NODE.value and prev.get("cell") == cell
                and "ap" in prev["before"]):
            before.setdefault("ap", prev["before"]["ap"])
    if a.kind == A.RECRUIT_CONFIRM and isinstance(page.payload, T.RecruitPage):
        if (adjacent and prev["action"] == A.PICK_CARD.value and page.payload.detail_name
                and page.payload.detail_name == prev.get("target") and "hope" in prev["before"]):
            before.setdefault("hope", prev["before"]["hope"])
    if a.kind == A.CONFIRM_TRADE and isinstance(page.payload, T.ShopConfirm):
        target = page.payload.name
        if (adjacent and prev["action"] == page.payload.op and prev.get("target") == target
                and "ingots" in prev["before"]):
            before.setdefault("ingots", prev["before"]["ingots"])
    row = dict(step=step, floor=st.floor, page=page.kind.value, action=a.kind.value,
               label=a.label[:100], target=target[:80], before=before, status="pending",
               expected_delta=_expected(page, decision))
    if cell:
        row["cell"] = cell
    if getattr(decision, "script_from", None) is not None:
        row["script_from"] = decision.script_from
    if reply:
        row["model"] = dict(choice=str(reply.get("choice", ""))[:12], why=str(reply.get("why", ""))[:180],
                            cite=reply.get("cite"))
    book["pending"] = row

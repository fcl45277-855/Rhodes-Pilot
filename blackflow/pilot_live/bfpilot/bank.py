"""bfpilot.bank - the 前瞻性投资 bank of the 诡意行商 (PilotConfig.bank_mode; desktop-configurable).

bank_mode
  guide    (default) the old behaviour, byte for byte: H-02 never withdraws; the one deposit is 金乌 CIV-61
           「六层存 30 锭」 (bfpilot.jinwu, user 2026-11-11 20:00 金乌胜).
  off      no bank action at all (the 金乌 deposit too): investment pages only 算了 / 取消.
  reserve  threshold rule, the ONLY path that may withdraw (user request 2026-11-27: 桌面可配置存钱和取钱):
             a 诡意行商 visit is finished (policy_shop decided to LEAVE) and the page shows the bank entry 余额N@x,y →
             cash <  bank_cash_target → withdraw, one confirm dialog at a time, only while THAT dialog's own numbers say
                                        cash + 取走N ≤ target and 余额 after ≥ bank_keep_balance;
             cash >  bank_cash_target → deposit only the surplus (cash − target); each dialog's amount must keep
                                        cash ≥ target and stay within what is left of the surplus;
             cash == target, unreadable cash / balance, or the bank button missing → leave as before.
           One direction per shop visit; once the visit's bank session closed it never reopens in that visit
           (no 存了又取 / 取了又存).  While a visit has a withdraw session the shop does not spend any more
           (the withdrawn ingots are the reserve, not shopping money): policy_shop turns BUY / REFRESH into LEAVE.

Archived frames (~/.arkfast/dev/rec/rogue7, fixtures shop_buy_1 / investment_1 /
investment_withdraw_confirm_1), the only real bank evidence:
  0119 shop      持有源石锭11, 投资: 前瞻性投资系统 余额998@521,253
  0120 bank      当前余额998(跨局继承) | 投资入口@543,313(把本局源石锭存进去) | 余额提取@953,313(从余额换源石锭) | 算了@803,491
  0121 dialog    前瞻性投资系统·余额提取确认: 是否取走1？(本次储备余额-1) (余额 997) | 确认提取@984,491 算了@621,492
                 (OCR 998@648,363 → 997@957,364; ark note: 每次提取1个源石锭, 每次花的余额比上次多)
  0122 shop      HUD 锭 12, bank entry 997 — after 确认提取 the game goes straight back to the SHOP page.
  => one confirm = 取走 N (1) ingot for a balance cost that grows per withdrawal; every further ingot is another
     shop → bank → 余额提取 → 确认 cycle.  The 存入 (deposit) dialog was never recorded (ARK_REQUESTS 「存入弹窗」):
     it is confirmed only when ark prints an amount and a confirm point for it; anything else is cancelled.

Every reserve tap is an ActKind.BANK_RESERVE action whose meta["bank_op"] names the step.  safety.vet and
policy_loot.final_check do not trust the policy: they recompute plan_for_page() from the same page and state and
accept only the single coordinate tap it yields (step_ok).  The withdraw exemption from the H-02 zones exists only
for those recomputed withdraw steps.  The session lives in state.flags["bank_reserve"].

This module imports only types and jinwu (safety, policy_loot and policy_shop all use it).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from bfpilot import jinwu as JW
from bfpilot import types as T
from bfpilot.types import (ActKind, Action, Ctx, Decision, DecisionKind, Expect, Page, PageKind, Safety)

MODES = ("guide", "off", "reserve")
DEFAULT_MODE = "guide"
DEFAULT_CASH_TARGET = 15
DEFAULT_KEEP_BALANCE = 30
CONFIG_KEYS = ("bank_mode", "bank_cash_target", "bank_keep_balance")
VALUE_MAX = 999                 # the bank balance never showed more than 3 digits (998 in rogue7)
BALANCE_CAP = 999               # assumed cap: no deposit at/above it

FLAG = "bank_reserve"           # state.flags: the current / last session
CLOSED_FLAG = "bank_reserve_visits"   # state.flags: visit ids whose session closed (newest last)
CLOSED_KEEP = 40
SESSION_TTL = 6                 # steps between two bank steps of one session; older = stale
ENTRY_RETRIES = 2               # 余额提取 / 投资入口 taps per bank page visit without a dialog
OPEN_SLACK = 2                  # failed bank-entry taps tolerated per session
MAX_CONFIRMS = 30
CITES = ["BANK-RESERVE", "user 2026-11-27 桌面可配置存钱和取钱", "H-02(reserve 窄口)"]
TAP_OPS = ("open", "withdraw", "deposit", "confirm_withdraw", "confirm_deposit")
WITHDRAW_OPS = ("withdraw", "confirm_withdraw")
_WITHDRAW_SPOT = (953, 313)     # T.FORBIDDEN_ZONES 余额提取


# ----------------------------------------------------------------------------------------------------------
# config
# ----------------------------------------------------------------------------------------------------------
def normalize_mode(v: Any) -> str:
    s = str(v if v is not None else "").strip().lower()
    return s if s in MODES else DEFAULT_MODE


def _int_in(v: Any, default: int) -> int:
    if isinstance(v, bool):
        return default
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return n if 0 <= n <= VALUE_MAX else default


def normalize_config(cfg: Any) -> Any:
    """In place: unknown mode → guide; targets outside 0..999 or not integers → their defaults."""
    cfg.bank_mode = normalize_mode(getattr(cfg, "bank_mode", DEFAULT_MODE))
    cfg.bank_cash_target = _int_in(getattr(cfg, "bank_cash_target", DEFAULT_CASH_TARGET), DEFAULT_CASH_TARGET)
    cfg.bank_keep_balance = _int_in(getattr(cfg, "bank_keep_balance", DEFAULT_KEEP_BALANCE), DEFAULT_KEEP_BALANCE)
    return cfg


def mode(ctx: Optional[Ctx]) -> str:
    return normalize_mode(getattr(getattr(ctx, "config", None), "bank_mode", DEFAULT_MODE))


def guide_mode(ctx: Optional[Ctx]) -> bool:
    """True when the old 金乌 CIV-61 deposit path may run (no ctx = old callers = guide)."""
    return ctx is None or mode(ctx) == "guide"


def cash_target(ctx: Ctx) -> int:
    return _int_in(getattr(ctx.config, "bank_cash_target", DEFAULT_CASH_TARGET), DEFAULT_CASH_TARGET)


def keep_balance(ctx: Ctx) -> int:
    return _int_in(getattr(ctx.config, "bank_keep_balance", DEFAULT_KEEP_BALANCE), DEFAULT_KEEP_BALANCE)


# ----------------------------------------------------------------------------------------------------------
# readings
# ----------------------------------------------------------------------------------------------------------
def _i(v: Any) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _floor(page: Page, state: Any) -> Optional[int]:
    f = _i(getattr(page.hud, "floor", None)) if page.hud is not None else None
    return f if f is not None else _i(getattr(state, "floor", None))


def _hud_cash(page: Page) -> Optional[int]:
    return _i(getattr(page.hud, "ingots", None)) if page.hud is not None else None


def shop_cash(page: Page) -> Optional[int]:
    """持有源石锭 of the shop line and the HUD 锭: one known → it; both known and different → None (unreadable)."""
    a = _i(getattr(page.payload, "ingots", None))
    b = _hud_cash(page)
    if a is not None and b is not None and a != b:
        return None
    return a if a is not None else b


_WD_AMOUNT = re.compile(r"是否取走\s*(\d+)")
_WD_COST = re.compile(r"储备余额\s*[-−－]\s*(\d+)")
_AFTER = re.compile(r"[(（]\s*余额\s*(\d+)\s*[)）]")
_WD_CONFIRM = re.compile(r"确认提取@(\d+),(\d+)")
_DEP_AMOUNT = re.compile(r"是否(?:投入|投资|存入|存放|存)\s*(\d+)")


@dataclass
class Dialog:
    op: str                                   # withdraw | deposit | ?
    amount: Optional[int] = None              # ingots moved by THIS confirm
    cost: Optional[int] = None                # withdraw: balance spent by THIS confirm
    after: Optional[int] = None               # balance after this confirm
    confirm_xy: Optional[T.XY] = None
    cancel_xy: Optional[T.XY] = None


def read_dialog(page: Page) -> Dialog:
    """The numbers of a 前瞻性投资系统·(余额提取|投资)确认 dialog, from ark's line (InvestmentConfirm.text)."""
    ic = page.payload
    if not isinstance(ic, T.InvestmentConfirm):
        return Dialog(op="?")
    txt = str(getattr(ic, "text", "") or "")
    head = txt.split("|", 1)[0]                # ark's trailing 「每次提取1个源石锭…」 note is not the dialog
    d = Dialog(op=str(ic.op or "?"), cancel_xy=ic.cancel_xy)
    am = _AFTER.search(head)
    d.after = int(am.group(1)) if am else None
    if d.op == "withdraw":
        m = _WD_AMOUNT.search(head)
        d.amount = int(m.group(1)) if m else None
        c = _WD_COST.search(head)
        d.cost = int(c.group(1)) if c else None
        cm = _WD_CONFIRM.search(txt)
        d.confirm_xy = (int(cm.group(1)), int(cm.group(2))) if cm else None
        if d.confirm_xy is not None and not _seen_on_page(page, d.confirm_xy):
            d.confirm_xy = None
    elif d.op == "deposit":
        m = _DEP_AMOUNT.search(head)
        d.amount = int(m.group(1)) if m else _i(getattr(ic, "amount", None))
        d.confirm_xy = tuple(ic.confirm_xy) if getattr(ic, "confirm_xy", None) else None
    return d


def _seen_on_page(page: Page, xy: T.XY) -> bool:
    pat = f"@{xy[0]},{xy[1]}"
    return any(pat in (ln or "") for ln in page.info or []) or any(
        a.xy is not None and tuple(a.xy) == tuple(xy) for a in page.actions or [])


# ----------------------------------------------------------------------------------------------------------
# session
# ----------------------------------------------------------------------------------------------------------
def visit_id(state: Any, page: Page, floor: Optional[int]) -> str:
    """floor|cell#visits of this 诡意行商 visit (floor|name#? when the cell is unknown: then a re-entry of that shop
    on that floor counts as the same visit, which only ever means fewer bank trips)."""
    fm = (getattr(state, "floors", None) or {}).get(str(floor)) if floor is not None else None
    cell = getattr(fm, "player_cell", None) if fm is not None else None
    if cell is not None:
        ck = T.cell_key(tuple(cell))
        memo = (getattr(fm, "shops", None) or {}).get(ck)
        n = max(1, int(getattr(memo, "visits", 1) or 1)) if memo is not None else 1
        return f"{floor}|{ck}#{n}"
    name = re.sub(r"\s+", "", str(getattr(page.payload, "name", "") or "")).split("·")[0]
    return f"{floor}|{name}#?"


def _node(vid: str) -> str:
    return str(vid or "").split("#", 1)[0]


def session(state: Any) -> dict:
    v = (getattr(state, "flags", None) or {}).get(FLAG)
    return dict(v) if isinstance(v, dict) else {}


def closed_visits(state: Any) -> list:
    v = (getattr(state, "flags", None) or {}).get(CLOSED_FLAG)
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


def _stale(sess: dict, step: int) -> bool:
    ls = _i(sess.get("last_step"))
    return ls is None or step - ls > SESSION_TTL


def _cfg_changed(sess: dict, ctx: Ctx) -> bool:
    """The thresholds the session was opened with are not the configured ones any more (desktop edit mid-visit)."""
    return sess.get("target") != cash_target(ctx) or sess.get("keep") != keep_balance(ctx)


def _live(sess: dict, ctx: Ctx, floor: Optional[int]) -> bool:
    """An open (not closed, not stale, same floor, same thresholds) session."""
    return bool(sess) and not sess.get("closed") and not _stale(sess, ctx.step) and sess.get("floor") == floor \
        and not _cfg_changed(sess, ctx)


def _same_visit(sess: dict, vid: str, ctx: Ctx) -> bool:
    """The session belongs to this shop visit: the same id with a known cell (state counts a re-entry as visit+1;
    the shop's own bank pages do not count), or the same node seen within SESSION_TTL steps (every reserve
    decision on that shop refreshes seen_step, so a long stay in one visit never looks like a new visit)."""
    if not sess:
        return False
    if sess.get("visit") == vid and not str(vid).endswith("#?"):
        return True
    seen = _i(sess.get("seen_step"))
    if seen is None:
        seen = _i(sess.get("last_step"))
    return _node(sess.get("visit", "")) == _node(vid) and seen is not None and ctx.step - seen <= SESSION_TTL


def _close(sess: dict, why: str, step: int) -> dict:
    s = dict(sess)
    s.update(closed=True, why=why, stage="closed", last_step=step, seen_step=step)
    s.pop("await", None)
    return s


@dataclass
class Plan:
    op: str                                   # open | withdraw | deposit | confirm_* | cancel | none
    why: str
    xy: Optional[T.XY] = None
    amount: int = 0
    session: Optional[dict] = None            # the new flags.bank_reserve (None = unchanged)
    closed_visit: Optional[str] = None        # append to flags.bank_reserve_visits
    expect: list = field(default_factory=list)
    hud_delta: Optional[int] = None


def _memo(plan: Plan, state: Any) -> dict:
    m: dict = {}
    if plan.session is not None:
        m[f"flags.{FLAG}"] = plan.session
    if plan.closed_visit:
        cv = closed_visits(state)
        if plan.closed_visit not in cv:
            m[f"flags.{CLOSED_FLAG}"] = (cv + [plan.closed_visit])[-CLOSED_KEEP:]
    return m


def _closing(sess: dict, why: str, ctx: Ctx, op: str = "none") -> Plan:
    s = _close(sess, why, ctx.step)
    return Plan(op=op, why=why, session=s, closed_visit=s.get("visit"))


def _settle(sess: dict, cash: Optional[int], balance: Optional[int], ctx: Ctx) -> tuple[dict, Optional[str]]:
    """Check the last confirm against THIS page (cash ± amount, the balance the dialog announced).  Returns the
    updated session and a reason to close it (None = verified or nothing to check)."""
    aw = sess.get("await")
    if not isinstance(aw, dict):
        return sess, None
    s = dict(sess)
    s.pop("await", None)
    op, n, before = aw.get("op"), _i(aw.get("amount")), _i(aw.get("cash_before"))
    exp_bal = _i(aw.get("balance_after"))
    if cash is None or n is None or before is None:
        return s, "确认之后读不到现金，不再继续"
    want = before + n if op == "withdraw" else before - n
    if cash == before:
        return s, f"确认之后现金还是 {cash}（没有生效），不再继续"
    if cash != want:
        return s, f"确认之后现金 {before}→{cash}，和确认页的 {n} 锭对不上，不再继续"
    if exp_bal is not None and balance is not None and balance != exp_bal:
        return s, f"确认之后余额 {balance}，确认页写的是 {exp_bal}，不再继续"
    s["moved"] = int(s.get("moved") or 0) + n
    if op == "withdraw" and _i(aw.get("cost")) is not None:
        s["balance_spent"] = int(s.get("balance_spent") or 0) + int(aw["cost"])
    s["cash"] = cash
    if balance is not None:
        s["balance"] = balance
    elif exp_bal is not None:
        s["balance"] = exp_bal
    return s, None


def _need(sess: dict, cash: int, balance: Optional[int], target: int, keep: int) -> Optional[str]:
    """Why the session's direction still has work at this cash / balance, or None when it is finished."""
    if sess.get("dir") == "withdraw":
        if cash >= target:
            return None
        if balance is not None and balance - 1 < keep:
            return None
        if int(sess.get("confirms") or 0) >= min(MAX_CONFIRMS, max(0, target - int(sess.get("base_cash") or 0))):
            return None
        return f"现金 {cash} < 目标 {target}，余额 {balance} 还高于保留 {keep}"
    if sess.get("dir") == "deposit":
        surplus = int(sess.get("surplus") or 0)
        if cash <= target or int(sess.get("moved") or 0) >= surplus:
            return None
        if balance is not None and balance >= BALANCE_CAP:
            return None
        if int(sess.get("confirms") or 0) >= min(MAX_CONFIRMS, surplus):
            return None
        return f"现金 {cash} > 目标 {target}，只存富余（还差 {surplus - int(sess.get('moved') or 0)} 锭）"
    return None


def _finished_why(sess: dict, cash: int, balance: Optional[int], target: int, keep: int) -> str:
    if sess.get("dir") == "withdraw":
        if cash >= target:
            return f"现金 {cash} 已到目标 {target}"
        if balance is not None and balance - 1 < keep:
            return f"余额 {balance} 再取就低于保留 {keep}"
        return "取钱次数到上限"
    if cash <= target:
        return f"现金 {cash} 已降到目标 {target}"
    if balance is not None and balance >= BALANCE_CAP:
        return f"余额 {balance} 已满"
    return "富余已存完"


# ----------------------------------------------------------------------------------------------------------
# plans (pure: the same page + state always give the same plan; policy and safety both call them)
# ----------------------------------------------------------------------------------------------------------
def plan_shop(page: Page, ctx: Ctx) -> Optional[Plan]:
    """SHOP page, reserve mode: open the bank (op 'open'), or record a verified / closed session ('none'), or
    None (nothing to do, no session).  The caller only acts on it when the shop decided to LEAVE."""
    if mode(ctx) != "reserve" or page.kind != PageKind.SHOP or not isinstance(page.payload, T.ShopPage):
        return None
    shop: T.ShopPage = page.payload
    if shop.investment_xy is None or shop.kind == "secret":    # 秘境行商 (黄店) has no bank
        return None
    floor = _floor(page, ctx.state)
    if floor is None:
        return None
    target, keep = cash_target(ctx), keep_balance(ctx)
    cash, balance = shop_cash(page), _i(shop.investment_balance)
    vid = visit_id(ctx.state, page, floor)
    sess = session(ctx.state)
    if sess and _same_visit(sess, vid, ctx) and sess.get("floor") == floor:
        if sess.get("closed"):
            return None
        if _stale(sess, ctx.step):
            return _closing(sess, "银行流程过期（隔了太多步），本店不再存取", ctx)
        if _cfg_changed(sess, ctx):
            return _closing(sess, "银行阈值配置改了，本店不再存取（下一家店按新阈值）", ctx)
        sess, bad = _settle(sess, cash, balance, ctx)
        if bad:
            return _closing(sess, bad, ctx)
        if cash is None or balance is None:
            return _closing(sess, "商店页读不到现金 / 余额，本店不再存取", ctx)
        if _need(sess, cash, balance, int(sess.get("target", target)), int(sess.get("keep", keep))) is None:
            return _closing(sess, _finished_why(sess, cash, balance, int(sess.get("target", target)),
                                                int(sess.get("keep", keep))), ctx)
        if int(sess.get("opens") or 0) >= int(sess.get("confirms") or 0) + OPEN_SLACK:
            return _closing(sess, "银行入口点了没打开，本店不再存取", ctx)
        s = dict(sess, opens=int(sess.get("opens") or 0) + 1, stage="opening", entry_taps=0, last_step=ctx.step,
                 seen_step=ctx.step, visit=vid)
        return Plan(op="open", xy=tuple(shop.investment_xy), session=s, expect=[PageKind.INVESTMENT],
                    why=_need(sess, cash, balance, int(sess["target"]), int(sess["keep"])) or "")
    if vid in closed_visits(ctx.state):
        return None
    if cash is None or balance is None:
        return None
    if cash < target and balance - 1 >= keep:
        direction, why = "withdraw", f"现金 {cash} < 目标 {target}，余额 {balance} > 保留 {keep}：取到 {target}（每次看确认页）"
    elif cash > target and balance < BALANCE_CAP:
        direction, why = "deposit", f"现金 {cash} > 目标 {target}：只存富余 {cash - target} 锭"
    else:
        return None
    s = {"visit": vid, "floor": floor, "dir": direction, "target": target, "keep": keep, "base_cash": cash,
         "base_balance": balance, "cash": cash, "balance": balance, "surplus": max(0, cash - target),
         "opens": 1, "entry_taps": 0, "confirms": 0, "moved": 0, "stage": "opening", "opened_step": ctx.step,
         "last_step": ctx.step, "seen_step": ctx.step, "closed": False}
    return Plan(op="open", xy=tuple(shop.investment_xy), session=s, expect=[PageKind.INVESTMENT], why=why)


def plan_investment(page: Page, ctx: Ctx) -> Optional[Plan]:
    """INVESTMENT page, reserve mode with a live session: 余额提取 / 投资入口 of the session's direction, or 'cancel'.
    None = no reserve session here (the caller falls back to 算了)."""
    if mode(ctx) != "reserve" or page.kind != PageKind.INVESTMENT or not isinstance(page.payload, T.InvestmentPage):
        return None
    inv: T.InvestmentPage = page.payload
    floor = _floor(page, ctx.state)
    sess = session(ctx.state)
    if not sess or sess.get("closed"):
        return None
    if not _live(sess, ctx, floor) or sess.get("stage") not in ("opening", "entry", "confirmed"):
        return _closing(sess, "银行页不在当前的存取流程里（过期 / 换层 / 阈值改了），只点算了", ctx, "cancel")
    cash, balance = _hud_cash(page), _i(inv.balance)
    verifying = isinstance(sess.get("await"), dict)
    sess, bad = _settle(sess, cash, balance, ctx)
    if bad:
        return _closing(sess, bad, ctx, "cancel")
    if cash is None or balance is None:
        return _closing(sess, "银行页读不到现金 / 余额，只点算了", ctx, "cancel")
    if not verifying and (_i(sess.get("cash")) not in (None, cash) or _i(sess.get("balance")) not in (None, balance)):
        return _closing(sess, f"银行页读数（现金 {cash} / 余额 {balance}）和上一页（{sess.get('cash')} / "
                              f"{sess.get('balance')}）对不上，只点算了", ctx, "cancel")
    if sess.get("stage") == "entry":
        if int(sess.get("entry_taps") or 0) >= ENTRY_RETRIES:
            return _closing(sess, "存取按钮点了没弹确认框，不再继续", ctx, "cancel")
    else:
        sess = dict(sess, entry_taps=0)
    target, keep = int(sess.get("target", cash_target(ctx))), int(sess.get("keep", keep_balance(ctx)))
    need = _need(sess, cash, balance, target, keep)
    if need is None:
        return _closing(sess, _finished_why(sess, cash, balance, target, keep), ctx, "cancel")
    s = dict(sess, stage="entry", entry_taps=int(sess.get("entry_taps") or 0) + 1, last_step=ctx.step,
             seen_step=ctx.step, cash=cash, balance=balance)
    if sess.get("dir") == "withdraw":
        xy = tuple(inv.withdraw_xy) if inv.withdraw_xy else None
        if xy is None or (inv.deposit_xy is not None and T.near(xy, tuple(inv.deposit_xy), 100)):
            return _closing(sess, "银行页找不到余额提取按钮（或和投资入口挨着），只点算了", ctx, "cancel")
        return Plan(op="withdraw", xy=xy, session=s, expect=[PageKind.INVESTMENT_CONFIRM], why=need)
    xy = tuple(inv.deposit_xy) if inv.deposit_xy else None
    if xy is None or (inv.withdraw_xy is not None and T.near(xy, tuple(inv.withdraw_xy), 100)) \
            or T.near(xy, _WITHDRAW_SPOT, 100):
        return _closing(sess, "银行页找不到投资入口（或位置靠近余额提取），只点算了", ctx, "cancel")
    return Plan(op="deposit", xy=xy, session=s, expect=[PageKind.INVESTMENT_CONFIRM], why=need)


def plan_confirm(page: Page, ctx: Ctx) -> Optional[Plan]:
    """INVESTMENT_CONFIRM page, reserve mode with a live session waiting for this dialog: confirm when the dialog's
    own numbers (取走 / 投入 N, 储备余额 −K, 余额 after) satisfy the thresholds, else 'cancel'."""
    if mode(ctx) != "reserve" or page.kind != PageKind.INVESTMENT_CONFIRM:
        return None
    floor = _floor(page, ctx.state)
    sess = session(ctx.state)
    if not sess or sess.get("closed"):
        return None
    if not _live(sess, ctx, floor) or sess.get("stage") != "entry" or isinstance(sess.get("await"), dict):
        return _closing(sess, "确认框不在当前的存取流程里（过期 / 换层 / 阈值改了 / 已确认过），只点取消", ctx, "cancel")
    dg = read_dialog(page)
    cash = _hud_cash(page)
    target, keep = int(sess.get("target", cash_target(ctx))), int(sess.get("keep", keep_balance(ctx)))
    prev_bal = _i(sess.get("balance"))
    if dg.op != ("withdraw" if sess.get("dir") == "withdraw" else "deposit"):
        return _closing(sess, f"弹出的是{'提取' if dg.op == 'withdraw' else '投资'}确认框，和本店的方向"
                              f"（{'取钱' if sess.get('dir') == 'withdraw' else '存钱'}）不符，取消", ctx, "cancel")
    if cash is None or dg.amount is None or dg.amount <= 0 or dg.confirm_xy is None:
        return _closing(sess, "确认框的数量 / 确认按钮 / 现金读不清，取消", ctx, "cancel")
    if _i(sess.get("cash")) is not None and cash != sess.get("cash"):
        return _closing(sess, f"确认框上的现金 {cash} 和银行页的 {sess.get('cash')} 对不上，取消", ctx, "cancel")
    if dg.op == "withdraw":
        after = dg.after
        if after is None and dg.cost is not None and prev_bal is not None:
            after = prev_bal - dg.cost
        if after is None:
            return _closing(sess, "提取确认框读不到取后余额，取消", ctx, "cancel")
        if dg.cost is not None and prev_bal is not None and prev_bal - dg.cost != after:
            return _closing(sess, f"提取确认框的费用 {dg.cost} 和余额 {prev_bal}→{after} 对不上，取消", ctx, "cancel")
        if dg.cost is None and prev_bal is not None and after >= prev_bal:
            return _closing(sess, f"提取确认框的余额 {prev_bal}→{after} 不合理，取消", ctx, "cancel")
        if cash + dg.amount > target:
            return _closing(sess, f"取走 {dg.amount} 后现金 {cash + dg.amount} 会超过目标 {target}，取消", ctx, "cancel")
        if after < keep:
            return _closing(sess, f"取后余额 {after} 低于保留 {keep}，取消", ctx, "cancel")
        if int(sess.get("confirms") or 0) >= MAX_CONFIRMS:
            return _closing(sess, "取钱次数到上限，取消", ctx, "cancel")
        cost = dg.cost if dg.cost is not None else (prev_bal - after if prev_bal is not None else None)
        s = dict(sess, stage="confirmed", confirms=int(sess.get("confirms") or 0) + 1, last_step=ctx.step,
                 seen_step=ctx.step, cash=cash, balance=prev_bal)
        s["await"] = {"op": "withdraw", "amount": dg.amount, "cash_before": cash, "balance_after": after, "cost": cost}
        return Plan(op="confirm_withdraw", xy=dg.confirm_xy, amount=dg.amount, session=s,
                    expect=[PageKind.SHOP, PageKind.INVESTMENT], hud_delta=dg.amount,
                    why=f"确认页：取走 {dg.amount} 锭，余额 {prev_bal if prev_bal is not None else '?'}→{after}"
                        f"（费用 {cost if cost is not None else '?'}），现金 {cash}→{cash + dg.amount} ≤ 目标 {target}，"
                        f"余额 ≥ 保留 {keep}")
    left = int(sess.get("surplus") or 0) - int(sess.get("moved") or 0)
    if cash - dg.amount < target:
        return _closing(sess, f"存 {dg.amount} 后现金 {cash - dg.amount} 会低于目标 {target}，取消", ctx, "cancel")
    if dg.amount > left:
        return _closing(sess, f"这次要存 {dg.amount} 锭，富余只剩 {left}，取消", ctx, "cancel")
    if dg.after is not None and prev_bal is not None and dg.after != prev_bal + dg.amount:
        return _closing(sess, f"存款确认框余额 {prev_bal}→{dg.after} 和数量 {dg.amount} 对不上，取消", ctx, "cancel")
    s = dict(sess, stage="confirmed", confirms=int(sess.get("confirms") or 0) + 1, last_step=ctx.step,
             seen_step=ctx.step, cash=cash, balance=prev_bal)
    s["await"] = {"op": "deposit", "amount": dg.amount, "cash_before": cash, "balance_after": dg.after}
    return Plan(op="confirm_deposit", xy=dg.confirm_xy, amount=dg.amount, session=s,
                expect=[PageKind.SHOP, PageKind.INVESTMENT], hud_delta=-dg.amount,
                why=f"确认页：存 {dg.amount} 锭，现金 {cash}→{cash - dg.amount} ≥ 目标 {target}（富余还剩 {left}）")


def plan_for_page(page: Page, ctx: Ctx) -> Optional[Plan]:
    if page.kind == PageKind.SHOP:
        return plan_shop(page, ctx)
    if page.kind == PageKind.INVESTMENT:
        return plan_investment(page, ctx)
    if page.kind == PageKind.INVESTMENT_CONFIRM:
        return plan_confirm(page, ctx)
    return None


# ----------------------------------------------------------------------------------------------------------
# actions / decisions
# ----------------------------------------------------------------------------------------------------------
_LABELS = {"open": "银行(reserve): 打开存取页", "withdraw": "银行(reserve): 点取钱按钮", "deposit": "银行(reserve): 点存钱按钮",
           "confirm_withdraw": "银行(reserve): 取钱确认", "confirm_deposit": "银行(reserve): 存钱确认"}
_TARGETS = {"open": "银行存取", "withdraw": "银行取钱", "deposit": "银行存钱", "confirm_withdraw": "银行取钱确认",
            "confirm_deposit": "银行存钱确认"}


def action_for(plan: Plan) -> Action:
    xy = (int(plan.xy[0]), int(plan.xy[1]))
    label = _LABELS[plan.op] + (f" {plan.amount}锭" if plan.amount else "")
    cost = {"ingots": plan.amount} if plan.op == "confirm_deposit" else {}
    return Action(kind=ActKind.BANK_RESERVE, label=label, target=_TARGETS[plan.op], xy=xy,
                  script=f"tap {xy[0]},{xy[1]}; ready 5", cost=cost,
                  safety=Safety.COSTLY if cost else Safety.OK, rule="BANK-RESERVE",
                  meta={"bank_op": plan.op, "amount": plan.amount})


def _decision(plan: Plan, ctx: Ctx, prefix: str = "") -> Decision:
    hud = {"ingots": plan.hud_delta} if plan.hud_delta else {}
    return Decision(kind=DecisionKind.ACT, action=action_for(plan), reason=f"{prefix}银行 reserve：{plan.why}",
                    cites=list(CITES), memo=_memo(plan, ctx.state),
                    expect=Expect(kinds=list(plan.expect), hud=hud))


def _tap_points(script: str) -> list[tuple[int, int]]:
    return [(int(a), int(b)) for a, b in re.findall(r"(?:^|;)\s*tap\??\s+(\d+),(\d+)\s*(?=;|$)", script or "")]


def step_ok(action: Optional[Action], page: Page, ctx: Optional[Ctx]) -> bool:
    """The narrow H-02 gate for bank taps.  guide: the old 金乌 CIV-61 deposit (INVEST_DEPOSIT only).  reserve: a
    BANK_RESERVE action that is exactly the one tap plan_for_page() recomputes for this page and state.  off: never."""
    if action is None or ctx is None:
        return False
    m = mode(ctx)
    if action.kind == ActKind.INVEST_DEPOSIT:
        if m != "guide":
            return False
        try:
            return JW.deposit_step_ok(action, page, getattr(ctx, "state", None), getattr(ctx, "pd", None))
        except Exception:                              # noqa: BLE001 - any doubt = no exception
            return False
    if action.kind != ActKind.BANK_RESERVE or m != "reserve":
        return False
    try:
        plan = plan_for_page(page, ctx)
    except Exception:                                  # noqa: BLE001
        return False
    if plan is None or plan.op not in TAP_OPS or plan.xy is None:
        return False
    xy = tuple(plan.xy)
    if (action.meta or {}).get("bank_op") != plan.op or action.xy is None or tuple(action.xy) != xy:
        return False
    if _tap_points(action.script) != [xy]:
        return False
    if plan.op == "confirm_deposit" and (action.cost or {}).get("ingots") != plan.amount:
        return False
    return True


def withdraw_step(action: Optional[Action]) -> bool:
    """A BANK_RESERVE withdraw step (only meaningful after step_ok passed)."""
    return action is not None and action.kind == ActKind.BANK_RESERVE and \
        (action.meta or {}).get("bank_op") in WITHDRAW_OPS


# ---- policy hooks ----------------------------------------------------------------------------------------
_SPEND = (ActKind.BUY, ActKind.REFRESH)


def shop_hook(d: Decision, page: Page, ctx: Ctx) -> Decision:
    """policy_shop.decide_shop, reserve mode only (other modes: d unchanged).
    1. a visit with a withdraw session (open or closed) spends nothing more: BUY / REFRESH → the page's LEAVE;
    2. LEAVE → open the bank when plan_shop says so; a session verified / closed on this page rides on the memo."""
    if mode(ctx) != "reserve" or page.kind != PageKind.SHOP or not isinstance(page.payload, T.ShopPage):
        return d
    floor = _floor(page, ctx.state)
    sess = session(ctx.state)
    here = bool(sess) and floor is not None and sess.get("floor") == floor \
        and _same_visit(sess, visit_id(ctx.state, page, floor), ctx)
    a = d.action
    if d.kind == DecisionKind.ACT and a is not None and a.kind in _SPEND and here and sess.get("dir") == "withdraw":
        leave = next((x for x in page.actions if x.kind == ActKind.LEAVE), None)
        if leave is not None:
            d = Decision(kind=DecisionKind.ACT, action=leave, cites=list(CITES) + list(d.cites),
                         reason=f"银行 reserve：本店取过钱，取出的锭是备用金，不再花（原计划：{a.label}）")
            a = leave
    if d.kind != DecisionKind.ACT or a is None or a.kind != ActKind.LEAVE:
        return _seen(d, sess, here, ctx)
    plan = plan_shop(page, ctx)
    if plan is None:
        return _seen(d, sess, here, ctx)
    if plan.op == "open":
        return _decision(plan, ctx, "离店前，")
    memo = _memo(plan, ctx.state)
    if memo:
        d.memo = {**(d.memo or {}), **memo}
        d.reason = (d.reason or "") + f"（银行 reserve 结束：{plan.why}）"
    return d


def _seen(d: Decision, sess: dict, here: bool, ctx: Ctx) -> Decision:
    """Still in the session's shop visit: refresh seen_step (visit identity only; the flow's last_step is untouched,
    so an open session that waits too long still expires)."""
    key = f"flags.{FLAG}"
    if here and key not in (d.memo or {}):
        d.memo = {**(d.memo or {}), key: dict(sess, seen_step=ctx.step)}
    return d


def decide_investment(page: Page, ctx: Ctx, cancel: Optional[Action]) -> Optional[Decision]:
    """INVESTMENT / INVESTMENT_CONFIRM in reserve mode with a session: the plan's tap, or 算了 / 取消 with the
    session closed.  None = no session (the caller's old 算了 path runs)."""
    plan = plan_for_page(page, ctx)
    if plan is None or page.kind not in (PageKind.INVESTMENT, PageKind.INVESTMENT_CONFIRM):
        return None
    if plan.op in TAP_OPS:
        return _decision(plan, ctx)
    memo = _memo(plan, ctx.state)
    if cancel is None:
        return Decision(kind=DecisionKind.STOP, reason="银行页找不到算了",
                        question=f"银行 reserve 结束（{plan.why}），但这页找不到“算了 / 取消”。请手动返回商店。",
                        cites=list(CITES), memo=memo)
    nxt = [PageKind.SHOP, PageKind.INVESTMENT] if page.kind == PageKind.INVESTMENT_CONFIRM else [PageKind.SHOP]
    return Decision(kind=DecisionKind.ACT, action=cancel, reason=f"银行 reserve：{plan.why}；点算了",
                    cites=list(CITES), memo=memo, expect=Expect(kinds=nxt))


def describe(ctx: Ctx) -> str:
    """One line for logs / the desktop: what the current thresholds mean."""
    m = mode(ctx)
    if m == "guide":
        return "银行=guide：沿用原行为（永不取钱；只有金乌六层存 30 锭）"
    if m == "off":
        return "银行=off：不存不取（金乌六层存款也不做），投资页只点算了"
    return (f"银行=reserve：离开诡意行商时，现金 < {cash_target(ctx)} 就按确认页逐次取到不超过 {cash_target(ctx)}"
            f"（取后余额必须 ≥ {keep_balance(ctx)}）；现金 > {cash_target(ctx)} 只存超出的部分；一次进店只朝一个方向")

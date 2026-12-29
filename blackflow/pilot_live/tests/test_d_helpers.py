"""Test helpers for implementer D (no tests in here).

Builds `Page` objects for D's page kinds straight from the captured fixtures, with a minimal re-implementation
of the Appendix A §4 grammar and the §4.3 action table.  This keeps D's tests independent of parse.py (A);
when parse.py exists, test_d_parse_integration.py also runs the policies on parse.classify output.
"""
from __future__ import annotations

import json
import os
import re
import sys

PILOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PILOT not in sys.path:
    sys.path.insert(0, PILOT)

from bfpilot import types as T  # noqa: E402
from bfpilot.types import Action, ActKind, Page, PageKind, Safety  # noqa: E402

FIX = os.path.join(PILOT, "fixtures")


def read_see(name: str) -> tuple[str, dict, list[str], list[T.OcrText]]:
    path = os.path.join(FIX, name if name.endswith(".txt") else name + ".txt")
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    see = raw.split("; see\n", 1)[1]
    scene, widgets, info, texts = "unknown", {}, [], []
    for line in see.splitlines():
        if line.startswith("# scene="):
            m = re.match(r"# scene=(\S+)(?: widgets: (.*?))? texts=", line)
            scene = m.group(1)
            for w in re.findall(r"(\w+)@(\d+),(\d+)", m.group(2) or ""):
                widgets[w[0]] = (int(w[1]), int(w[2]))
        elif line.startswith("# info: "):
            info.append(line[len("# info: "):])
        elif line.startswith("#") or not line.strip():
            continue
        else:
            for item in line.split("  "):
                m = re.match(r"^(.*)@(\d+),(\d+)$", item.strip())
                if m:
                    t = m.group(1)
                    low = t.endswith("?")
                    texts.append(T.OcrText(t.rstrip("?"), int(m.group(2)), int(m.group(3)), low))
    return scene, widgets, info, texts


def hud_of(info: list[str]) -> T.Hud:
    h = T.Hud()
    if not info or not info[0].startswith("步骤/位置="):
        return h
    s = info[0]
    h.raw = s
    m = re.search(r"\(第(\d)层\)", s)
    h.floor = int(m.group(1)) if m else None
    m = re.search(r"目标生命(\d+)/(\d+)", s)
    if m:
        h.life, h.life_max = int(m.group(1)), int(m.group(2))
    m = re.search(r"源石锭(\d+)", s)
    h.ingots = int(m.group(1)) if m else None
    m = re.search(r"行动力(\d+)", s)
    h.ap = int(m.group(1)) if m else None
    m = re.search(r"希望(\d+)(?:/(\d+))?", s)
    if m:
        h.hope = int(m.group(1))
    h.box_overload = "零件箱超载" in s
    return h


def _xy(a, b) -> tuple[int, int]:
    return int(a), int(b)


def act(kind, label, xy, script_tail="", target="", safety=Safety.OK, cost=None, guards=None, rule=""):
    script = f"tap {xy[0]},{xy[1]}" + (f"; {script_tail}" if script_tail else "")
    return Action(kind=kind, label=label, target=target or label, xy=xy, script=script, guards=guards or [],
                  cost=cost or {}, safety=safety, rule=rule)


def build_page(name: str) -> Page:
    scene, widgets, info, texts = read_see(name)
    hud = hud_of(info)
    body = info[1:] if info and info[0].startswith("步骤/位置=") else info
    first = body[0] if body else ""
    page = Page(kind=PageKind.UNKNOWN, scene=scene, hud=hud, info=info, texts=texts, widgets=widgets)
    A = page.actions
    if first.startswith("商店="):
        m = re.match(r"^商店=([^(| ]+)(?:\(([^)]*)\))? (购买页|售卖页\(卖出自己的东西\))(?: \| 持有源石锭(\d+))? \| (?:商品|可卖): (.*)$", first)
        shop = T.ShopPage(name=m.group(1), keeper=m.group(2) or "",
                          kind="strange" if m.group(1).startswith("诡意") else ("secret" if m.group(1).startswith("秘境") else "other"),
                          tab="buy" if m.group(3) == "购买页" else "sell",
                          ingots=int(m.group(4)) if m.group(4) else None)
        for it in m.group(5).split(" | "):
            mi = re.match(r"^(.+?) (?:(卖出\+)?(\d+)锭|(售罄|价格被遮住|价格未读到))@(\d+),(\d+)$", it.strip())
            st = {"售罄": "sold_out", "价格被遮住": "price_hidden", "价格未读到": "price_unread"}.get(mi.group(4) or "", "ok")
            si = T.ShopItem(name=mi.group(1), price=int(mi.group(3)) if mi.group(3) else None, status=st,
                            sell=bool(mi.group(2)), xy=_xy(mi.group(5), mi.group(6)))
            shop.items.append(si)
            if si.sell:
                A.append(act(ActKind.SELL, f"卖 {si.name} +{si.price}锭", si.xy, "wait 确认出售 3", si.name))
            elif st == "ok":
                A.append(act(ActKind.BUY, f"买 {si.name} {si.price}锭", si.xy, "wait 确认购买 3", si.name,
                             Safety.COSTLY, {"ingots": si.price}))
            else:
                A.append(act(ActKind.OTHER, f"点 {si.name}", si.xy, "", si.name, Safety.NEEDS_USER))
        sec = body[1] if len(body) > 1 else ""
        m2 = re.search(r"买得起: ([^|]*)", sec)
        if m2:
            shop.affordable = m2.group(1).split()
        m2 = re.search(r"下一行还有: (.*?) \(上滑", sec)
        if m2:
            shop.next_row = m2.group(1).split()
        m2 = re.search(r"投资: 前瞻性投资系统 余额(\d+)@(\d+),(\d+)", sec)
        if m2:
            shop.investment_balance = int(m2.group(1))
            shop.investment_xy = _xy(m2.group(2), m2.group(3))
            A.append(act(ActKind.FORBIDDEN, f"点 余额{m2.group(1)}", shop.investment_xy, "", f"余额{m2.group(1)}",
                         Safety.FORBIDDEN, rule="H-02"))
        m2 = re.search(r"开始培育@(\d+),(\d+)", sec)
        if m2:
            shop.seed_xy = _xy(*m2.groups())
            A.append(act(ActKind.PLANT, "开始培育", shop.seed_xy, "ready 3"))
        m2 = re.search(r"刷新(?:\(花费(\d+)锭\))?@(\d+),(\d+)", sec)
        if m2:
            shop.refresh_cost = int(m2.group(1)) if m2.group(1) else None
            shop.refresh_xy = _xy(m2.group(2), m2.group(3))
            A.append(act(ActKind.REFRESH, "刷新", shop.refresh_xy, "ready 5", "刷新", Safety.COSTLY,
                         {"ingots": shop.refresh_cost} if shop.refresh_cost else {}, ["刷新"]))
        for word, attr in (("售卖页签", "sell_tab_xy"), ("购买页签", "buy_tab_xy"), ("批量出售", "batch_sell_xy"),
                           ("离开", "leave_xy"), ("试探性碰碰商品", "poke_xy")):
            m2 = re.search(word + r"@(\d+),(\d+)", sec)
            if m2:
                setattr(shop, attr, _xy(*m2.groups()))
        if shop.sell_tab_xy:
            A.append(act(ActKind.SHOP_TAB, "售卖页签", shop.sell_tab_xy, "ready 5", guards=["售卖页签"]))
        if shop.buy_tab_xy:
            A.append(act(ActKind.SHOP_TAB, "购买页签", shop.buy_tab_xy, "ready 5", guards=["购买页签"]))
        if shop.leave_xy:
            A.append(act(ActKind.LEAVE, "离开", shop.leave_xy, "ready 3; tap? @肉鸽离开确认; ready 8", "离开",
                         guards=["离开"]))
        if shop.poke_xy:
            A.append(act(ActKind.POKE, "试探性碰碰商品", shop.poke_xy, "", safety=Safety.NEEDS_USER, rule="R-SH-31"))
        for l in body:
            if l.startswith("商品效果"):
                for part in l.split(": ", 1)[1].split(" | "):
                    if ": " in part:
                        n, e = part.split(": ", 1)
                        for si in shop.items:
                            if si.name == n:
                                si.effect = e
        page.kind, page.payload = PageKind.SHOP, shop
    elif re.match(r"^(购买|出售)确认弹窗", first):
        m = re.match(r"^(购买|出售)确认弹窗: (.+?)(?: (?:花费|卖得)(\d+)锭)?(?: \| 确认(?:购买|出售)@(\d+),(\d+))?(?: \| 算了@(\d+),(\d+))?$", first)
        nm = m.group(2)
        sc = T.ShopConfirm(op="buy" if m.group(1) == "购买" else "sell", name=re.split(r"[(（]", nm, maxsplit=1)[0],
                           desc=nm, amount=int(m.group(3)) if m.group(3) else None,
                           ok_xy=_xy(m.group(4), m.group(5)) if m.group(4) else None,
                           cancel_xy=_xy(m.group(6), m.group(7)) if m.group(6) else None)
        word = "确认购买" if sc.op == "buy" else "确认出售"
        A.append(act(ActKind.CONFIRM_TRADE, word, sc.ok_xy, "ready 8", word,
                     Safety.COSTLY if sc.op == "buy" else Safety.OK, {"ingots": sc.amount} if sc.op == "buy" else {},
                     [word]))
        A.append(act(ActKind.CANCEL, "算了", sc.cancel_xy, "ready 3"))
        page.kind, page.payload = PageKind.SHOP_CONFIRM, sc
    elif first.startswith("前瞻性投资系统·"):
        m = re.search(r"(确认提取|确认投资)@(\d+),(\d+)", first)
        c = re.search(r"算了@(\d+),(\d+)", first)
        ic = T.InvestmentConfirm(op="withdraw" if "提取" in first.split(":")[0] else "deposit", text=first,
                                 cancel_xy=_xy(*c.groups()) if c else None)
        if m:
            A.append(act(ActKind.FORBIDDEN, m.group(1), _xy(m.group(2), m.group(3)), "", m.group(1),
                         Safety.FORBIDDEN, rule="H-02"))
        if c:
            A.append(act(ActKind.CANCEL, "算了", ic.cancel_xy, "ready 3"))
        page.kind, page.payload = PageKind.INVESTMENT_CONFIRM, ic
    elif first.startswith("前瞻性投资系统"):
        inv = T.InvestmentPage()
        for word, attr in (("投资入口", "deposit_xy"), ("余额提取", "withdraw_xy"), ("算了", "leave_xy"),
                           ("查看投资奖赏", "rewards_xy")):
            m = re.search(word + r"@(\d+),(\d+)", first)
            if m:
                setattr(inv, attr, _xy(*m.groups()))
        A.append(act(ActKind.FORBIDDEN, "余额提取", inv.withdraw_xy, "", "余额提取", Safety.FORBIDDEN, rule="H-02"))
        A.append(act(ActKind.FORBIDDEN, "投资入口", inv.deposit_xy, "", "投资入口", Safety.FORBIDDEN, rule="H-02"))
        A.append(act(ActKind.CANCEL, "算了", inv.leave_xy, "ready 3"))
        A.append(act(ActKind.OTHER, "查看投资奖赏", inv.rewards_xy, "", safety=Safety.NEEDS_USER))
        page.kind, page.payload = PageKind.INVESTMENT, inv
    elif first.startswith("种子培育:"):
        sp = T.SeedPlantPage()
        m = re.search(r"数量=(\d+) \(库存(\d+)\)", first)
        sp.count, sp.stock = int(m.group(1)), int(m.group(2))
        for word, attr in (("最少@", "min_xy"), ("最多@", "max_xy"), ("减一 tap ", "minus_xy"), ("加一 tap ", "plus_xy"),
                           ("确认培育@", "confirm_xy"), ("算了@", "cancel_xy")):
            m = re.search(re.escape(word) + r"(\d+),(\d+)", first)
            if m:
                setattr(sp, attr, _xy(*m.groups()))
                lab = word.strip("@ ").replace(" tap", "")
                kind = ActKind.CANCEL if lab == "算了" else ActKind.PLANT
                A.append(act(kind, lab, getattr(sp, attr), "ready 3", lab))
        page.kind, page.payload = PageKind.SEED_PLANT, sp
    elif re.match(r"^\d选1", first):
        m = re.match(r"^(\d)选1\(只能拿一个\): (.*?) \| (?:都不要: 直接离开@(\d+),(\d+) \| )?点想要", first)
        lp = T.LootPickPage(n=int(m.group(1)))
        if m.group(3):
            lp.leave_xy = _xy(m.group(3), m.group(4))
            A.append(act(ActKind.LEAVE, "直接离开", lp.leave_xy, "ready 8"))
        for c in m.group(2).split(" 或 "):
            mc = re.match(r"^([^(:]+)(?:\((加工品|自然物|概念体|种子|收藏品)\))?(?:: (.*))? → (收下|获得|选择)@(\d+),(\d+)$", c)
            card = T.PickCard(name=mc.group(1).strip(), category=mc.group(2), effect=mc.group(3) or "",
                              verb=mc.group(4), xy=_xy(mc.group(5), mc.group(6)))
            lp.cards.append(card)
            A.append(act(ActKind.PICK_ONE, f"只拿 {card.name}", card.xy, "ready 5", card.name))
        page.kind, page.payload = PageKind.LOOT_PICK, lp
    elif first.startswith("战利品: "):
        lp = T.LootPage(box_overloaded="零件箱已超载" in first)
        body0 = first[len("战利品: "):]
        for seg in body0.split(" | "):
            m = re.match(r"^(.+?) → (收下|选择)@(\d+),(\d+)", seg)
            if m:
                lab = m.group(1)
                kind = ("ingots" if lab.startswith("源石锭") else "choice" if "抉择" in lab
                        else "ticket" if "招募券" in lab else "other")
                am = re.search(r"×(\d+)", lab)
                e = T.LootEntry(label=lab, verb=m.group(2), xy=_xy(m.group(3), m.group(4)), kind=kind,
                                amount=int(am.group(1)) if am else None)
                lp.entries.append(e)
                A.append(act(ActKind.TAKE, f"{e.verb} {lab.split()[0]}", e.xy, "ready 5", lab.split()[0]))
            m = re.match(r"^都不要: 直接离开@(\d+),(\d+)", seg)
            if m:
                lp.leave_xy = _xy(*m.groups())
                A.append(act(ActKind.LEAVE, "直接离开", lp.leave_xy, "ready 8"))
        page.kind, page.payload = PageKind.LOOT, lp
    elif re.match(r"^零件箱(?: \d+/\d+)?: ", first) and "@" in first:
        m = re.match(r"^零件箱(?: (\d+)/(\d+))?: (.*)", first)
        box = T.PartsBoxPage(count=int(m.group(1)) if m.group(1) else None, cap=int(m.group(2)) if m.group(2) else None)
        for seg in m.group(3).split(" | "):
            ms = re.match(r"^([^|:(]+?)(?:\(估价(\d+)\))?(?:: ([^@|]*))?@(\d+),(\d+)$", seg.strip())
            if ms and not seg.startswith(("排序", "关闭")):
                s = T.PartSlot(name=ms.group(1), value=int(ms.group(2)) if ms.group(2) else None,
                               effect=ms.group(3) or "", xy=_xy(ms.group(4), ms.group(5)))
                box.slots.append(s)
                A.append(act(ActKind.DISCARD_SELECT, f"选中 {s.name}", s.xy, "wait 丢弃 3", s.name))
        mc = re.search(r"收起@(\d+),(\d+)", first)
        if mc:
            box.close_xy = _xy(*mc.groups())
            A.append(act(ActKind.CLOSE, "收起", box.close_xy, "ready 5", "收起"))
        box.more_right = "多于6件在右边" in first
        for l in body[1:]:
            mo = re.match(r"^⚠ 零件超载: 还要丢弃 (\d+) 件", l)
            if mo:
                box.must_discard = int(mo.group(1))
        page.kind, page.payload = PageKind.PARTS_BOX, box
    elif first.startswith("零件详情: "):
        m = re.match(r"^零件详情: ([^(:]+)(?:\((\S+?)(?: 估价(\d+))?\))?", first)
        d = T.PartDetailPage(name=m.group(1), category=m.group(2), value=int(m.group(3)) if m.group(3) else None)
        md = re.search(r"丢弃@(\d+),(\d+)", first)
        if md:
            d.discard_xy = _xy(*md.groups())
            A.append(act(ActKind.DISCARD, f"丢弃 {d.name}", d.discard_xy, "tap? 确认; ready 5", d.name))
        d.close_xy = (640, 640)
        A.append(act(ActKind.CLOSE, "关闭", d.close_xy, "ready 5", "关闭"))
        page.kind, page.payload = PageKind.PART_DETAIL, d
    elif first.startswith("确认弹窗: "):
        m = re.match(r"^确认弹窗: (.*?) \| 确认@(\d+),(\d+) 取消@(\d+),(\d+)", first)
        kind = T.PopupKind.BOX_FULL if "零件箱已满" in m.group(1) else T.PopupKind.OTHER_CONFIRM
        pp = T.PopupPage(kind=kind, text=m.group(1), ok_xy=_xy(m.group(2), m.group(3)),
                         cancel_xy=_xy(m.group(4), m.group(5)))
        A.append(act(ActKind.CONFIRM, "确认", pp.ok_xy, "ready 5", "确认"))
        A.append(act(ActKind.CANCEL, "取消", pp.cancel_xy, "ready 3", "取消"))
        page.kind, page.payload = PageKind.POPUP, pp
    elif first.startswith("战利品已全部领取"):
        page.kind = PageKind.TRIVIAL
        page.payload = T.TrivialPage(kind=T.TrivialKind.LOOT_DONE, text=first[:80], script="tap 640,518; ready 8")
        A.append(Action(kind=ActKind.CONTINUE, label="继续(战利品已全部领取)", xy=(640, 518),
                        script="tap 640,518; ready 8"))
    return page


def policy_data() -> dict:
    with open(T.POLICY_DATA_PATH, encoding="utf-8") as f:
        return json.load(f)


_PD = None


def ctx(**kw) -> T.Ctx:
    """Ctx with a fresh RunState; keyword args set RunState fields, `vars=` sets ctx.vars."""
    global _PD
    if _PD is None:
        _PD = policy_data()
    vars_ = kw.pop("vars", {})
    st = T.RunState(**kw)
    return T.Ctx(state=st, config=T.PilotConfig(), pd=_PD, kb=None, vars=vars_)


def parts(*names_vals) -> list[T.PartEntry]:
    out = []
    for nv in names_vals:
        if isinstance(nv, tuple):
            out.append(T.PartEntry(name=nv[0], value=nv[1]))
        else:
            out.append(T.PartEntry(name=nv))
    return out


INVEST_RE = re.compile(r"余额提取|确认提取|投资入口|前瞻性投资|^余额\d+$")


def assert_never_investment(tc, decision, page=None):
    """No decision may ever act on the bank (H-02)."""
    a = decision.action
    if a is None:
        return
    tc.assertFalse(INVEST_RE.search(a.target or ""), f"investment target: {a}")
    tc.assertFalse(INVEST_RE.search(a.label or ""), f"investment label: {a}")
    tc.assertNotEqual(a.kind, ActKind.FORBIDDEN)
    tc.assertNotIn(a.safety, (Safety.FORBIDDEN, Safety.NEEDS_USER))
    for m in re.finditer(r"tap\s+(\d+),(\d+)", a.script or ""):
        xy = (int(m.group(1)), int(m.group(2)))
        for bad in ((953, 313), (543, 313)):
            tc.assertFalse(T.near(xy, bad, 40), f"tap near investment button {bad}: {a.script}")
        if page is not None and isinstance(page.payload, T.ShopPage) and page.payload.investment_xy:
            tc.assertFalse(T.near(xy, page.payload.investment_xy, 40), f"tap on bank entry: {a.script}")
        if page is not None and page.kind == PageKind.INVESTMENT_CONFIRM:
            tc.assertFalse(T.near(xy, (984, 491), 40), f"tap on 确认提取: {a.script}")

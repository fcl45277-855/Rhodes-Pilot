"""回滚文明的右侧列表只做预览，交出时另读左侧名称和确认键。"""
import re

from . import types as T
from .types import ActKind as A


def read_panel(page):
    from .policy_nodes import loss_gain_swap_page
    lines = [line for line in page.info if line.startswith("失与得·交换页(")]
    if len(lines) != 1 or "格子不在实机的位置" in lines[0]:
        return None
    line = lines[0]
    data = loss_gain_swap_page(lines)
    if not data or not data["back_xy"] or not data["items"]:
        return None
    p = T.ExchangePage(**data)
    words = {t.t for t in page.texts if not t.low_conf}
    if ("失与得" not in words or "上一步" not in words or
            not ({p.what+"列表", "以上"+p.what+"可供交换"} & words)):
        return None
    count = re.search(r"可交换(\d+)个", line)
    points = {xy for _,xy,_ in p.items}
    x,y = p.back_xy
    if (not count or int(count[1]) != len(points) or len(points) != len(p.items)
            or not (665 <= x <= 824 and 565 <= y <= 635)
            or not all(685 <= x <= 1230 and 165 <= y <= 510 for x,y in points)):
        return None
    p.scrollable = len(points) >= 15
    if p.selected:
        detail = re.search(r"\| 已选中 [^|:：]+[:：]\s*([^|]+)", line)
        p.effect = detail[1].strip() if detail else ""
        slots = re.findall(r"\(已选中\)@(\d+),(\d+)", line)
        if len(slots)==1:
            point = tuple(map(int,slots[0]))
            p.selected_slot = next((i for i,(name,xy,_) in enumerate(p.items,1)
                                    if xy==point and name==p.selected),None)
        left = [t for t in page.texts if not t.low_conf and t.x < 630 and 430 <= t.y <= 540]
        titles = [t for t in left if t.t == "已选择"]
        desc = "".join(t.t for t in sorted(page.texts,key=lambda w:(round(w.y/14),w.x))
                       if len(titles)==1 and 25 <= t.y-titles[0].y <= 95 and t.x < 620
                       and not t.low_conf and re.search(r"[\u4e00-\u9fff]", t.t))
        ok = [t for t in page.texts if not t.low_conf and (t.x,t.y) == p.confirm_xy
              and re.sub(r"[\s,，]", "", t.t) in ("失去并等待", "失去并等待…", "失去并等待……", "失去并等待...")]
        if (len(titles)!=1 or len(ok)!=1 or not desc or desc.replace(" ","") != p.effect.replace(" ","") or not any(
                t.t==p.selected and t.x>titles[0].x and abs(t.y-titles[0].y)<14 for t in left)):
            p.confirm_xy = None
        elif 1030 <= ok[0].x <= 1040 and 592 <= ok[0].y <= 596:
            # Punctuation changes the text centroid by five pixels on the same wide button.
            p.confirm_xy = (1035,594)
    return p


def controls(b, p):
    for i,(name,xy,sure) in enumerate(p.items,1):
        b.tap(A.EXCHANGE_PREVIEW, f"查看第{i}格 {name}", name, xy, "ready 2",
              slot=i, identified=sure)
    b.tap(A.CANCEL, "返回回滚文明选项", "上一步", p.back_xy)
    if p.scrollable:
        b.scroll("exchange_down", "查看列表下方")
        b.scroll("exchange_up", "返回列表上方")
    if p.selected and p.effect and p.confirm_xy and p.selected_slot:
        x,y = p.confirm_xy
        if 865 <= x <= 1240 and 565 <= y <= 635:
            b.tap(A.EXCHANGE_GIVE, f"交出{p.what}「{p.selected}」换取随机{p.what}", p.selected,
                  p.confirm_xy, "ready 4", safety=T.Safety.COSTLY, slot=p.selected_slot,
                  cost={"relic" if p.what=="收藏品" else "part": 1},
                  effect=p.effect)


def decisions(page, ctx):
    from .agent_actions import act, actions
    p, st = page.payload, ctx.state
    key = "_exchange_preview"
    seen = st.flags.get(key) or {}
    for a in actions(page,A.EXCHANGE_PREVIEW,A.CANCEL,A.SCROLL,A.EXCHANGE_GIVE):
        memo = {"flags."+key: None}
        if a.kind == A.EXCHANGE_PREVIEW:
            memo["flags."+key] = dict(what=p.what, slot=a.meta["slot"], name=a.target,
                                       sure=a.meta["identified"], step=ctx.step, floor=st.floor)
        if a.kind == A.EXCHANGE_GIVE:
            owned = st.relics if p.what=="收藏品" else [item.name for item in st.parts]
            if (seen.get("what") != p.what or seen.get("floor") != st.floor
                    or seen.get("slot") != p.selected_slot or p.selected not in owned
                    or not 0 < ctx.step-seen.get("step",0) <= 3
                    or (seen.get("sure") and seen.get("name") != p.selected)):
                continue
        yield act(a, memo=memo, clear=True)

"""Decision packets are read-only. Only the engine can execute a validated choice."""
from __future__ import annotations

import dataclasses
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from copy import deepcopy
from functools import lru_cache
import re
from types import SimpleNamespace

from bfpilot import map_context, route, types as T

# A tap which only obtains information or closes a read-only page needs no strategic choice.
STRATEGIC = set("""
select_node go set_move_mode event_option event_confirm buy sell confirm_trade refresh leave plant
pick_card recruit_confirm keep_ticket use_ticket hire_confirm avatar choose_card card_confirm take
pick_one discard_select discard invest_deposit bank_reserve confirm cancel shop_tab skill squad_confirm enter_run
""".split())


def _boost_readings(page):
    """Read hope and zero-cost badges only from the current boost voucher."""
    panel = page.payload
    words = page.texts
    def single(rows):
        return rows[0] if len(rows) == 1 and not rows[0].low_conf else None
    hope = single([w for w in words if 460 <= w.x <= 565 and 18 <= w.y <= 48
                   and re.fullmatch(r"希望\d{1,2}",w.t)])
    saved = single([w for w in words if 980 <= w.x <= 1170 and 28 <= w.y <= 64
                    and re.fullmatch(r"已留存\d/\d",w.t)])
    if not (hope and saved and panel.confirm_xy and panel.giveup_xy):
        return {}
    free = []
    for m in panel.candidates:
        if not m.xy or m.temp or not m.name or "?" in m.name:
            continue
        x,y = m.xy
        if (not 480 <= x <= 1180 or not 169 <= y <= 608
                or not single([w for w in words if abs(w.x-x)<15 and abs(w.y-y)<7 and w.t == m.name])):
            continue
        fee = single([w for w in words if abs(w.x-x)<65 and 18 <= y-w.y <= 36])
        tag = single([w for w in words if abs(w.x-x)<90 and 38 <= y-w.y <= 56])
        selected = panel.viewing == m.name
        if (fee and fee.t == "0" and tag and tag.t == ("招募后激活收藏品增益" if selected else "招募")
                and (not selected or single([w for w in words if w.t == m.name and w.x<230 and 72<=w.y<=138]))):
            free.append(m.name)
    return dict(hope=int(hope.t[2:]), voucher_count=saved.t, free_boost=sorted(free))


def screen_payload(page):
    result = clean(page.payload)
    if isinstance(page.payload, T.SquadPickPage) and page.payload.variant == "boost_recruit":
        result.update(_boost_readings(page))
    if page.kind==T.PageKind.FORWARD_STEP:
        for key in ("selected_name","avatar_names","send_xy"):
            result[key] = clean(getattr(page.payload,key,None))
    return result


def clean(value):
    if dataclasses.is_dataclass(value):
        value = dataclasses.asdict(value)
    if isinstance(value,dict):
        return {str(k):clean(v) for k,v in value.items()
                if k not in ("script","guards","raw","xy","ocr_xy") and v is not None}
    if isinstance(value,(set,frozenset)):
        return sorted((clean(x) for x in value),key=repr)
    if isinstance(value,(list,tuple)):
        return [clean(x) for x in value]
    return map_context._json(value)


@lru_cache(maxsize=192)
def _lookup(revision, query, squad, floor, ending, operators, parts, relics,limit=6):
    """Only cache retrieval, never a previous choice or a game observation."""
    from guide.search import search
    return search(query,dict(squad=squad,floor=floor,ending=ending,operators=list(operators),
                             parts=list(parts),relics=list(relics)),limit,revision=revision)


def _references_for_queries(info, opts, queries, items):
    """Look up independent questions concurrently, keeping the original evidence order."""
    revision = info.get("text_version", info["version"])
    context = (opts["squad"], opts["floor"], opts["ending"], tuple(opts["operators"]),
               tuple(opts["parts"]), tuple(opts["relics"]))
    jobs = [(q, 6) for q in queries] + [(name, 16) for name in items]

    def read(job):
        q, limit = job
        return _lookup(revision, q, *context, limit)

    # Each SQLite reader opens its own read-only connection. Never put game I/O here.
    workers = min(6, max(1, (os.cpu_count() or 2) // 2), len(jobs))
    if workers <= 1:
        return [read(job) for job in jobs]
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="guide") as pool:
        return list(pool.map(read, jobs))


_EARL_NOTE = "sources/BV1iVxw6aEgX_抱小老虎的伯爵_文明开化分层运营.md"
_TIANLI_NOTE = "sources/BV1fhSczyECc_天离beta_运营胜率与概率.md"


def _tianli_topic(st, task, board, tags):
    """Offer one applicable trade-off, without importing the author's roster."""
    floor = st.floor
    if floor not in range(1, 8):
        return None
    if re.search("商店|交易|购买|刷新|出售|离店", task) and floor >= 4:
        if "出售" in task:
            return "跨层收支"
        if "刷新" in task or any("招募券" in tag for tag in tags):
            return "刷券的代价"
    if re.search("招募|进阶|雇佣|开局|先行一步", task):
        if floor in (4, 5, 7) and st.target_ending == "II" and re.search("招募|进阶", task):
            return "二结局补位"
        return None
    parts = {p.name for p in st.parts}
    if board and re.search("路线|路径规划|选路", task):
        if floor == 7:
            return "黑潭越层战"
        if floor == 5 and st.target_ending == "II":
            return "五层二结局"
        if floor == 2 and board.get("hunt_review") and st.squad_name in ("文明开化", "文明开化分队"):
            return "二层追猎"
        if "涂装阿戈尔" in parts and any(n.get("kind") == "失与得" for n in board["nodes"]):
            return "阿戈尔换藏"
        return {2:"二层移动", 3:"三层探图", 4:"四层兑现"}.get(floor, "保底和期望")
    shop = re.search("商店|交易|购买|刷新|出售|离店", task)
    if not shop and not re.search("战斗奖励|藏品|零件", task):
        return None
    if shop and floor == 1 and any(
            op.name == "机械师" and op.promoted is False and not op.away and not op.hired
            for op in st.squad):
        return "找重装券"
    if any(name in tag for tag in tags for name in ("白模鱼", "白模狗", "白模鸟")):
        return "白模选择"
    if floor == 2 and (shop or "零件" in task):
        return "二层移动"
    if shop or "藏品" in task:
        return "按持有人估值"
    return None


def _earl_topic(st, task, board, tags):
    """Select one passage. A cached map can also accompany recruitment or loot."""
    floor = st.floor
    if st.squad_name not in ("文明开化", "文明开化分队") or floor not in range(1, 7):
        return None
    if any(word in task for word in ("招募", "进阶", "雇佣", "开局")):
        return None
    if "先行一步" in task and 2 <= floor <= 5:
        return "先行一步"
    if any(word in task for word in ("商店", "交易", "购买", "出售", "离店", "刷新")):
        if "白模坎诺特" in tags or any(p.name == "白模坎诺特" for p in st.parts):
            return "白模坎诺特"
        if floor == 2 and task not in ("刷新", "商店刷新"):
            return "二层找黄店"
        return "刷新预算" if st.difficulty == 16 else None
    route_task = board and any(word in task for word in ("路线", "路径规划", "选路"))
    if floor <= 4 and ("追猎" in task or (route_task and board.get("hunt_review"))):
        return "追猎条件"
    if not route_task:
        return None
    if floor <= 2:
        return "一层留移动次数" if floor == 1 else "二层找黄店"
    if st.target_ending == "IV" and "谒日之祈" in st.relics and "祭日之契" not in st.relics:
        return {3: "三层", 4: "四层", 5: "五层"}.get(floor)
    return None


def references(ctx, task, board, tags, *, live=None):
    from guide.search import prepare, search, ROOT, norm
    from guide.advice import anchor
    st = ctx.state
    info = prepare()
    floor = st.floor if st.floor in range(1,8) else None
    ending = st.target_ending if st.target_ending in ("I","II","III","IV") else None
    opts = dict(squad=st.squad_name or "",floor=floor,ending=ending,operators=[o.name for o in st.squad],
                parts=[x.name for x in st.parts],relics=st.relics)
    where = ("一二三四五六七"[floor-1]+"层") if floor else ""
    goal = "一二三四"[len(ending)-1]+"结局" if ending and ending!="IV" else "四结局" if ending else ""
    labels = " ".join(sorted({n["kind"] for n in (board or {}).get("nodes",[])}))
    queries = [task, opts["squad"]+where+"路线", where+goal+"运营"]
    if tags:
        queries.insert(0, " ".join(dict.fromkeys(tags))[:55])
    if board:
        special = ["居民" if board["residents"] else "", "实托邦" if board["utopia"].get("kind") else ""]
        special += [key for key in ("误入奇境","诡意行商","狭路相逢","不期而遇","险路恶敌") if key in labels]
        queries.extend(x+where for x in special if x)
    part_names = list(dict.fromkeys(opts["parts"]))
    if part_names and not board:
        queries.append(" ".join(part_names)+" 零件")
    if opts["relics"]:
        queries.append(" ".join(opts["relics"][-2:])+" 藏品")
    if opts["operators"]:
        queries.append(" ".join(opts["operators"][:2])+" 招募")
    geology = "地质调查" in opts["squad"]
    recruiting = any(word in task for word in ("招募", "进阶", "雇佣"))
    geo_chapter = "integrated/02_分队与开局.md"
    def applicable(r):
        # Multi-row tables must go through their scope checks. Their full-text
        # passages can straddle two floors or cover another squad's economy.
        if r["path"].endswith("_决策条件.md"):
            return False
        if "BV1nHYc6XEFF" in r["path"] and "多边贸易" not in opts["squad"]:
            return False
        if "BV1xhHu6bEy3" in r["path"] and "文明开化" not in opts["squad"]:
            return False
        # These sources also contain author-specific rosters and ending IV routes.
        # Only return its scoped excerpt, never a second generic or inventory hit.
        if any(bv in r["path"] for bv in ("BV1iVxw6aEgX", "BV1fhSczyECc", "BV1VA8a6xE93")):
            return False
        label = norm(r["title"]+" "+r["section"])
        if geology:
            if "地质调查" not in label and re.search("文明开化|多边贸易|突击战术|远程战术|后勤分队|指挥分队",label):
                return False
            # These are economy and route guides, not a new recruit order.
            if any(bv in r["path"] for bv in ("BV1Aj3y68EV8", "BV1HzbX6tEfR")) and (
                    recruiting or "开局" in task or "开局" in r["excerpt"] and "桃金娘" in r["excerpt"]):
                return False
        roman = re.findall(r"结局\s*(iv|iii|ii|i)(?![iv])",label)
        if ending and roman and ending.lower() not in roman:
            return False
        if where and re.search("[一二三四五六七]层",label) and where not in label:
            return False
        if goal and re.search("[一二三四]结局",label) and goal not in label:
            return False
        if "文明开化" in opts["squad"] and "文明开化" not in label and re.search(
                "多边贸易|突击战术|远程战术|地质调查|后勤分队|指挥分队",label):
            return False
        return not re.search("待补|来源索引|脚本还没覆盖|待验证清单|文件目录",r["section"])

    hits = []
    queries = list(dict.fromkeys(queries))
    answers = _references_for_queries(info, opts, queries, part_names if board else ())
    for found in answers[:len(queries)]:
        if found:
            useful = [r for r in found if applicable(r)]
            hits.append(sorted(useful,key=lambda x:x["kind"] in ("配置","数据","工具")))
    evidence = []
    def add(path,needle,title,length=1):
        hit = anchor(ROOT/"knowledge"/path,needle,title,length)
        if hit:
            evidence.append(dict(hit,id=len(evidence)+1))
    if not recruiting and any(w in task or w in tags for w in ("回滚文明","失与得","复原藏品","继续赞助它")):
        add("integrated/01_总纲与运营.md","**失与得交藏**","运营 · 失与得交藏")
        add("integrated/文明开化一结局实录.md","两次失与得","实录 · 失与得交换")
    if (not recruiting and (board or any(w in task for w in ("商店","零件","战利品","丢弃","出售","购买","交换")))
            and (ROOT/"knowledge/integrated/01_总纲与运营.md").is_file()):
        add("integrated/01_总纲与运营.md","**看图选零件**","运营 · 看图选零件",5)
    macro = "宏观路线规划_全攻略汇总.md"
    earl = _earl_topic(st, task, board, tags)
    if earl and (ROOT/"knowledge"/_EARL_NOTE).is_file():
        add(_EARL_NOTE, "**"+earl+"**", "伯爵 · 文明开化 · "+earl)
    if geology and not recruiting:
        def geo(heading):
            add(geo_chapter, "- "+heading+"。", "地质调查 · "+heading)
        shop = any(w in task for w in ("商店","交易","购买","出售","离店","刷新","培育"))
        if board:
            geo("路线总则")
            if floor and floor >= 3:
                geo("探图距离")
        if board or shop or "先行一步" in task:
            geo({1:"一层选路",2:"二层探路"}.get(floor,"后段选路") if floor else "开局准备")
        elif not floor or ("开局" in task or "分队" in task):
            geo("开局准备")
        if shop or "零件" in task or (board and floor and floor >= 2):
            geo("黄店买卖")
            geo("箱位分配")

        if ending == "II":
            geo("二结局收尾" if floor == 5 else "二结局单盘")
    tianli = _tianli_topic(st, task, board, tags)
    if tianli and (ROOT/"knowledge"/_TIANLI_NOTE).is_file():
        add(_TIANLI_NOTE, "**"+tianli+"**", "天离beta · "+tianli)
    if board and floor and floor<=6:
        add(macro,"| "+where[0]+" | ","分队对照 · "+where+"（依次为文明开化、多边贸易、通用、地质调查）")
        if "文明开化" in opts["squad"]:
            add("文明开化_分阶段运营_金乌为主.md","### 阶段"+where[0]+"：","金乌 · 文明开化 · "+where,7)
    if goal and not (geology and ending == "II" and not recruiting):
        add(macro,"- **"+"ⅠⅡⅢⅣ"["一二三四".index(goal[0])],goal+"的准备")
    if "被歌颂的影子" in tags:
        add("integrated/01_总纲与运营.md", "| 跳舞逐圈 |", "跳舞每圈的消耗和可能奖励")
        if ending == "I" and floor == 4 and "文明开化" in opts["squad"]:
            add("integrated/文明开化一结局实录.md", "这局以 8 点生命", "四层跳舞的实测结果", 3)
    if ending == "I" and "文明开化" in opts["squad"] and floor in (3, 7):
        record = "integrated/文明开化一结局实录.md"
        if board and "涂装佩洛" in part_names and "得偿所愿" in labels:
            add(record, "手里有涂装佩洛", "实录 · 佩洛与得偿所愿", 3)
        if floor == 3 and "误入奇境" in labels:
            add(record, "这次用一次性喷气背包", "实录 · 黑潭行动力")
        if floor == 7 and "失与得" in labels and not any(e["title"] == "实录 · 失与得交换" for e in evidence):
            add(record, "两次失与得", "实录 · 失与得交换")
    if not board and "生逝" in opts["parts"]:
        for hit in search("生逝",opts,5):
            if hit["kind"]=="数据" and hit["title"]=="生逝":
                evidence.append(dict(hit,id=len(evidence)+1))
                break
    if live:
        from guide.video_rules import relevant
        for row in relevant(info.get("text_version", info["version"]), floor=st.floor, task=task,
                            tags=tags, board=board, **live):
            evidence.append(dict(row, id=len(evidence)+1))
    # Round robin keeps both situation-specific advice and inventory facts in view.
    for rank in range(6):
        for rows in hits:
            if rank >= len(rows):
                continue
            r = rows[rank]
            if any(x["path"]==r["path"] and x["section"]==r["section"] for x in evidence):
                continue
            evidence.append(dict(r,id=len(evidence)+1))
            if len(evidence)>=10:
                break
        if len(evidence)>=10:
            break
    if board:
        # Each distinct part gets its own lookup outside the general top ten. Duplicate
        # copies retain their own price and charges in the inventory.
        for name, rows in zip(part_names, answers[len(queries):]):
            eligible = [r for r in rows if name in r["excerpt"] and applicable(r)
                        and r["kind"] in ("手册","专题","笔记")]
            squad = opts["squad"].removesuffix("分队")
            advice = min(eligible,key=lambda r:(name not in r["section"],not (squad and squad in r["title"]),
                         "金乌" not in r["title"],r["kind"]=="笔记"),default=None)
            fact = next((r for r in rows if r["kind"]=="数据" and r["title"]==name
                         and "rc_scrap" in r["section"]),None)
            for hit in (advice, fact):
                if hit and not any(x["path"]==hit["path"] and x["excerpt"]==hit["excerpt"] for x in evidence):
                    evidence.append(dict(hit,id=len(evidence)+1))
    return info["version"], evidence


def _map_gaps(st,board,inventory):
    gaps = list(board["issues"])
    counts = inventory["counts"]
    if counts["parts"]["gap"] or st.flags.get("parts_partial") or st.flags.get("inv_unsure"):
        gaps.append("零件箱数量与明细不符，请重新清点。")
    elif any(x.get("initial_uses") and x["uses_left"] is None
             and map_context.policy.canon_item(x["name"]) not in board.get("excluded_movers",[])
             and map_context.policy.canon_item(x["name"]) not in board.get("partial_movers",{})
             for x in inventory["parts"]):
        gaps.append("需要复核移动件剩余次数。")
    if counts["relics"]["gap"]:
        gaps.append("收藏品总数与已识别的名称不符。")
    return gaps


def packet(ctx,page,task,choices,board=None,tags=(),preview=False,*,inventory=None):
    from bfpilot.inventory_context import build
    from bfpilot import mission,run_memory
    st = ctx.state
    live_map = board is not None
    if not live_map:
        board = st.flags.get("llm_last_map")
        if board and (board.get("floor")!=st.floor or board.get("run_id")!=st.run_id):
            board = None
    screen = dict(kind=page.kind.value,hud=clean(page.hud))
    if isinstance(page.payload,T.MapView):
        v = page.payload
        screen.update(clean(dict(selected=v.selected,stage_brief=v.stage_brief,move_panel=v.move_panel,
                                 hint=v.hint,exits=v.exits,nearest=v.nearest_exit,details=v.details,
                                 selected_utopia=v.selected_utopia,outline=v.utopia_outline)))
    else:
        screen.update(payload=screen_payload(page))
        if page.kind==T.PageKind.FORWARD_STEP:
            screen["verified_avatars"] = clean(st.flags.get("forward_verified_names",{}))
    if inventory is None:
        inventory = build(ctx,page)
    goals = dict(ending=st.target_ending, squad=st.squad_name, difficulty=st.difficulty,
                 recruit_system=ctx.config.recruit_system, bank_mode=ctx.config.bank_mode)
    start = time.perf_counter()
    version, refs = references(ctx, task, board, tags, live=dict(
        goals=goals, page=screen, choices=choices, inventory=inventory))
    ctx.guide_ms = round((time.perf_counter()-start)*1000,1)
    extra = {}
    from . import agent_move
    if agent_move.active(ctx):
        from . import part_context
        links = part_context.facts(st,page,board,inventory,choices,live=live_map)
        if links:
            extra["part_context"] = links
    if not live_map and not agent_move.active(ctx) and (page.kind in (T.PageKind.SHOP, T.PageKind.SHOP_CONFIRM, T.PageKind.PARTS_BOX,
                                       T.PageKind.LOOT, T.PageKind.LOOT_PICK, T.PageKind.PART_DETAIL)
                         or any(c.get("kind") in ("exchange_give","exchange_preview","discard","discard_select")
                                or c.get("target") in T.MOVE_ITEMS for c in choices if isinstance(c.get("target"),str))):
        from . import part_routes
        extra["part_routes"] = part_routes.compare(st,board,inventory,choices)
    blocking = _map_gaps(st,board,inventory) if live_map else []
    brief = mission.strategic_brief(ctx,page,board)
    if agent_move.active(ctx) and isinstance(page.payload,(T.ShopPage,T.ExchangePage)):
        from . import trade_context
        trade = brief.get("trade") or {}
        if terms := trade_context.facts(st,page,inventory,trade,choices):
            brief = dict(brief,trade=dict(trade,**terms))
    return dict(task=task,step=ctx.step,run_id=st.run_id,preview_only=preview,screen=screen,
                mission=brief,feedback=run_memory.summary(st),
                state=inventory,map=board,map_source="current" if live_map else "previous" if board else "unknown",
                goals=goals,
                pending=clean(st.pending),previous_route=None if agent_move.active(ctx) else clean(st.flags.get("plan_ahead")),choices=choices,
                blocking=blocking,revision=version,evidence=refs,**extra)


_last_search = ContextVar("last_route_search", default=None)


def review_planner(ctx,page,g,req):
    """Keep one session's pure searches while an item is being loaded.

    Only pixel positions and the open/closed movement mode can vary. Every
    request, including both terminal policies, is compared separately. Never
    store a model answer or an executable action in this memo.
    """
    from .inventory_context import build
    from .route_ballot import context_key
    st = ctx.state
    session = getattr(ctx, "llm_session", None)
    ctx.route_search_memo = None
    ctx.reused_plans = []
    if (not isinstance(session,dict) or not session.get("id") or not st.run_id or not page.hud
            or req.ap < 3):
        _last_search.set(None)
        return route.plan
    board = map_context.snapshot(g,page.payload,ctx,req)
    board.update(run_id=st.run_id,hunt_review=getattr(ctx,"hunt_review",None))
    inventory = build(ctx,page)
    if _map_gaps(st,board,inventory):
        _last_search.set(None)
        return route.plan
    signature = context_key(dict(map=board,state=inventory,screen=dict(hud=clean(page.hud)),
                                 mission=dict(goal=(st.squad_name,st.target_ending,st.difficulty,st.stored_tickets))))
    # The planner operates on logical cells. All taps still use the new frame.
    graph = dataclasses.replace(g, nodes={c:dataclasses.replace(n,xy=None) for c,n in g.nodes.items()})
    scope = (session["id"],signature,graph,board["coverage"],st.life,st.shield,st.ingots,st.hope,
             st.life_stale,tuple(i.get("stale") for i in inventory["parts"]))
    prior = st.flags.get("llm_last_map") or {}
    old = _last_search.get()
    if (old is None or old.scope != scope or not prior.get("route_review") or old.step >= ctx.step
            or prior.get("step") != old.step or prior.get("run_id") != st.run_id):
        old = SimpleNamespace(scope=deepcopy(scope),best=[],options=[])
    old.step = ctx.step
    ctx.route_search_memo = old
    _last_search.set(old)

    def plan(current,request):
        for previous,result in old.best:
            if current is g and previous == request:
                selected = deepcopy(result)
                ctx.reused_plans.append(selected)
                return selected
        result = route.plan(current,request)
        if current is g and len(old.best) < 4:
            old.best.append(deepcopy((request,result)))
        return result
    return plan


def _copy_options(rows):
    """Copy mutable containers, retaining the planner's shared leg prefixes per batch."""
    legs = {}
    out = []
    for row in rows:
        if type(row) is not T.RoutePlan:
            out.append(deepcopy(row))
            continue
        route_legs = []
        for leg in row.legs:
            key = id(leg)
            if key not in legs:
                legs[key] = (T.Leg(leg.mode, leg.src, leg.dst, list(leg.path), leg.ap, leg.purpose, leg.value)
                             if type(leg) is T.Leg else deepcopy(leg))
            route_legs.append(legs[key])
        out.append(T.RoutePlan(route_legs, row.exit, row.end, row.value, row.ap_used, row.ap_left,
                               dict(row.item_uses), list(row.notes), list(row.alternatives)))
    return out


def _options(ctx,g,req,primary,searches):
    # A new item budget can turn an empty guide plan into a legal exit.
    # Rebuild before caching, so the empty plan cannot displace a real first choice.
    if not primary.legs and primary.end == "none":
        primary = route.plan(g, req)
    memo = getattr(ctx,"route_search_memo",None)
    if memo is None:
        return candidates(g,req,primary,searches=searches)
    for request,first,rest,stats in memo.options:
        if request == req and first == primary:
            searches.extend(dict(row,reused=True) for row in stats)
            return [primary,*_copy_options(rest)]
    start = len(searches)
    rows = candidates(g,req,primary,searches=searches)
    if (rows and len(rows) <= 65536 and len(memo.options) < 2
            and sum(len(row.legs) for row in rows) <= 440000):
        memo.options.append((deepcopy(req),deepcopy(primary),_copy_options(rows[1:]),deepcopy(searches[start:])))
    return rows


def candidates(g,req,primary,*,searches=None):
    """Keep every distinct completion, including forks after the same first move."""
    def key(leg):
        return leg.mode,leg.dst,leg.purpose
    if not primary.legs:
        return []
    plans = [primary]
    used = {tuple(map(key,primary.legs))}
    first = {key(primary.legs[0])}
    planner = route._Planner(g,req)
    done,expanded = planner.run(keep_orders=True)
    if searches is not None:
        searches.append(dict(end=primary.end,max_legs=req.max_legs,beam=req.beam,
                             expanded=expanded,pruned=planner.pruned,complete=len(done)))
    for diverse in (True, False):
        for d in done:
            if not d.legs or (diverse and key(d.legs[0]) in first):
                continue
            if d.ap_left < 0:
                continue
            legs = tuple(map(key,d.legs))
            if legs in used:
                continue
            used.add(legs)
            # These are the planner's own legal transitions. Replay the selected one
            # once before execution, instead of repeating every prefix for every row.
            first.add(legs[0])
            plans.append(T.RoutePlan(legs=list(d.legs),exit=d.exit,end=d.end,value=d.score,
                                     ap_used=d.ap_used,ap_left=d.ap_left,item_uses=route._uses_by_name(d.legs)))
    return plans


def _leg_fields(leg):
    # A large map can have tens of thousands of legs. Copy only the
    # mutable coordinates here, leaving all route candidates independent.
    if type(leg) is not T.Leg:
        return clean(leg)
    return dict(mode=leg.mode, src=list(leg.src), dst=list(leg.dst),
                path=[list(c) for c in leg.path], ap=leg.ap, purpose=leg.purpose,
                value=map_context._json(leg.value))


def describe(g,req,plan,index,*,planner=None):
    growth = getattr(req,"growth",None)
    if growth and planner is None:
        planner = route._Planner(g,req)
    money = growth.cash if growth else None
    seen = set(planner.start_state().seen) if growth else set()
    legs = []
    triggered = set()
    for i,leg in enumerate(plan.legs):
        step = _leg_fields(leg)
        step["label"] = g.nodes[leg.dst].label
        if leg.mode!="walk":
            for name,bonus,once in getattr(req,"item_entry",{}).get(leg.dst,()):
                if not once or name not in triggered:
                    step.setdefault("passives",[]).append(name)
                    if once:
                        triggered.add(name)
            if leg.dst in getattr(req,"convert_value",{}).get(leg.mode,{}):
                step["conversion"] = clean(T.MOVE_ITEMS[leg.mode].converts)
        if money is not None:
            path = leg.path if leg.mode=="walk" else [leg.dst]
            toll = growth.policy_toll(req,seen,path,money)
            _,paid = growth.move(money-toll,leg.mode)
            state = SimpleNamespace(cash=money,seen=seen,legs=plan.legs[:i])
            after,_ = planner.growth_move(state,leg.mode,leg.purpose,leg.dst,path)
            step.update(growth=dict(cash_before=money,policy_toll=toll,spent=paid,appraisal_gain=3*paid,
                                    cash_after=after))
            money = after
            if leg.purpose=="visit":
                seen.add(leg.dst)
        legs.append(step)
    return dict(id=f"R{index}",legs=legs,exit=plan.exit,end=plan.end,estimated_score=round(plan.value,2),
                ap_used=plan.ap_used,ap_left=plan.ap_left,uses=plan.item_uses,notes=plan.notes[:4])


def _describe_candidates(g, req, plans, exit_ids, ordinary_exit):
    # Growth uses the same board and policy for every route in each search.
    # Keep the hunt and ordinary exit separate. Cash and triggers reset per path.
    choices, planners = [], {}
    for i, plan in enumerate(plans, 1):
        request = ordinary_exit[1] if id(plan) in exit_ids else req
        key = id(request)
        if getattr(request, "growth", None) and key not in planners:
            planners[key] = route._Planner(g, request)
        choices.append(describe(g, request, plan, i, planner=planners[key]) if key in planners
                       else describe(g, request, plan, i))
    return choices


def route_packet(g,view,ctx,req,primary,page,preview=False,ordinary_exit=None):
    start = time.perf_counter()
    board = map_context.snapshot(g,view,ctx,req)
    board.update(step=ctx.step,run_id=ctx.state.run_id)
    if getattr(ctx, "hunt_review", None):
        board["hunt_review"] = clean(ctx.hunt_review)
    partial = map_context.policy.partial_movers(ctx)
    excluded = map_context.policy.ambiguous_movers(ctx) - partial.keys()
    if partial:
        board["partial_movers"] = partial
        board.setdefault("warnings", []).append("两件一次性喷气背包只核实一件剩余1次，另一件暂不计入路线。")
    if excluded:
        board["excluded_movers"] = sorted(excluded)
        board["warnings"].append("同名移动件的剩余次数未能逐件确认，本轮全部保留：" + "、".join(sorted(excluded)))
    inventory = None
    if not preview and page is not None:
        from .inventory_context import build
        inventory = build(ctx,page)
        gaps = _map_gaps(ctx.state,board,inventory)
        if gaps:
            # The caller can only rescan or stop. A full route comparison and
            # guide retrieval belong to the next complete observation.
            ctx.route_search_ms = round((time.perf_counter()-start)*1000,1)
            return dict(map=board,blocking=gaps,choices=[],state=inventory),[]
    searches = []
    plans = _options(ctx,g,req,primary,searches)
    exit_ids = set()
    # The hunt search removes exits from its graph. Compare the independently
    # planned way out using its own movement costs and restrictions.
    if ordinary_exit and primary.end == "hunt":
        escape, exit_req = ordinary_exit
        if (escape.end == "exit" and escape.legs and escape.ap_left >= 0
                and escape.exit in exit_req.exits and escape.legs[-1].dst == escape.exit
                and escape.legs[0].src == g.player):
            alternatives = _options(ctx,g,exit_req,escape,searches)
            exit_ids = {id(p) for p in alternatives}
            plans.extend(alternatives)
            board["exit_movement"] = clean(map_context._movement(g,ctx,exit_req,True)[0])
            board["exit_movement"].update(clean(dict(forbidden=exit_req.forbidden,
                                                       impassable=exit_req.impassable,
                                                       goals=[dict(cell=c,goal=v) for c,v in exit_req.exits.items()])))
    missing = board["coverage"]["missing_details"]
    generated = len(plans)
    if partial:
        plans = [p for p in plans if all(sum(leg.mode == name for leg in p.legs) <= limit
                                        for name,limit in partial.items())]
    if excluded:
        plans = [p for p in plans if not any(leg.mode in excluded for leg in p.legs)]
    # A remote fight is only a provisional leg. Check again after every move.
    if not preview and plans:
        plans = [p for p in plans if list(p.legs[0].dst) not in missing]
        if not plans:
            board["issues"].append("下一步战斗没读到关卡名。")
    choices = _describe_candidates(g, req, plans, exit_ids, ordinary_exit)
    ctx.route_search_ms = round((time.perf_counter()-start)*1000,1)
    data = packet(ctx,page,"整层路线 行动力 出口",choices,board,preview=preview,inventory=inventory)
    from bfpilot.route_review import compare
    from bfpilot import macroplan
    evidence = data.get("evidence",[])
    for item in data["state"].get("parts",[]):
        item["references"] = [r["id"] for r in evidence if item["name"] in r["excerpt"]]
    data.update(carry_targets=clean(macroplan.carry_targets(ctx,ctx.state.floor,None)),
                route_search=dict(searches=searches,offered=len(plans),blocked_first=generated-len(plans),
                                  scope="按本局移动、零件预留及安全规则搜索，步行按规划器路径。pruned 非零表示剪枝，不能声称穷尽。"),
                comparison=compare(board,choices,data["state"]),
                reserve_ap=req.reserve_ap,allow_hunt=req.allow_no_exit,
                movement_budget=clean(getattr(req,"growth",None)),search_limit=req.beam)
    return data, plans


def select_route(g,view,ctx,req,primary,page,ordinary_exit=None):
    from guide.decisions import decide
    data,plans = route_packet(g,view,ctx,req,primary,page,ordinary_exit=ordinary_exit)
    ctx.llm_map = data["map"]
    if data["blocking"]:
        return primary, data["blocking"]
    if not plans:
        return primary,["没有可交给模型核对的完整路线。"]
    from bfpilot import route_ballot
    opts = {"session":ctx.llm_session} if getattr(ctx,"llm_session",None) else {}
    def ask(packet):
        reply = decide(packet, **opts)
        ctx.reply_received = time.perf_counter()
        return reply
    if opts:
        prior = (ctx.state.flags.get("llm_last_map") or {}).get("route_review")
        reply = route_ballot.navigate(data,ask,prior)
    else:
        reply = route_ballot.choose(data,ask)
    if reply["choice"]=="STOP":
        raise ValueError("模型暂停规划，"+reply["why"])
    ctx.llm_route = ctx.llm_reply = reply
    selected = plans[int(reply["choice"][1:])-1]
    if opts:
        row = next(r for r in data["choices"] if r["id"]==reply["choice"])
        ctx.llm_map["route_review"] = dict(state=route_ballot.context_key(data),
                                             path=route_ballot._route_key(row))
    reused = any(selected is p for p in getattr(ctx,"reused_plans",()))
    if reused or (selected is not primary and not (ordinary_exit and selected is ordinary_exit[0])):
        check_req = ordinary_exit[1] if ordinary_exit and selected.end=="exit" else req
        legs = [(leg.mode,leg.dst,leg.purpose) for leg in selected.legs]
        checked = route.replay(g,check_req,legs)
        if (not checked or checked.end!=selected.end or checked.ap_left!=selected.ap_left
                or checked.legs!=selected.legs):
            raise ValueError("所选路线的行动力、路径或零件消耗无法复核，暂停移动。")
        # Keep the original identity for the policy's hunt/exit dispatch.
        if not reused:
            selected = checked
    return selected,[]


def same_point(a,b,*,tolerance=4):
    if a==b:
        return True
    def point(xy):
        return isinstance(xy,(tuple,list)) and len(xy)==2 and all(type(i) is int for i in xy)
    return point(a) and point(b) and max(abs(x-y) for x,y in zip(a,b))<=tolerance


def same_fields(a,b):
    if isinstance(a,dict) and isinstance(b,dict):
        if a.keys()!=b.keys():
            return False
        for k,v in a.items():
            if ((k=="effect" or (k=="desc" and "discard_xy" in a)) and isinstance(v,str) and isinstance(b[k],str)
                    and (("loaded" in a and "uses_left" in a) or ("name" in a and "value" in a)
                         or (k=="effect" and {"index","title","selected"} <= a.keys()))):
                brackets=str.maketrans("（）！？","()!?") if {"index","title","selected"} <= a.keys() else str.maketrans("（）","()")
                if v.translate(brackets)!=b[k].translate(brackets):
                    return False
            elif (k == "desc" and {"op","amount","ok_xy","cancel_xy","name"} <= a.keys()
                  and isinstance(v, str) and isinstance(b[k], str)):
                # The final full stop in a trade's flavour text may blink off.
                marks = str.maketrans("（）", "()")
                ticket = re.fullmatch(r"(先锋|近卫|重装|狙击|术师|医疗|辅助|特种)招募券", a["name"] or "")
                if ticket and a["op"] == "buy" and all(
                        re.fullmatch(r"招募一?个" + ticket[1] + r"干员(?:价格){0,2}。?", s)
                        for s in (v, b[k])):
                    # OCR may attach the adjacent price label. The name, price,
                    # balance and target coordinates are checked independently.
                    continue
                if v.translate(marks).removesuffix("。") != b[k].translate(marks).removesuffix("。"):
                    return False
            elif k=="description" and {"title","options","maybe_more_below"} <= a.keys() and isinstance(v,str) and isinstance(b[k],str):
                # Animated event prose alternates ASCII/full-width punctuation.
                # The options, their effects, selection and HUD still match exactly.
                marks = str.maketrans("？！，。", "?!,.")
                if v.translate(marks) != b[k].translate(marks):
                    return False
            elif k=="desc" and "go_label" in a and a.get("kind_text")=="事件" and a.get("name")=="不期而遇":
                # The map's generic encounter teaser has an animated ellipsis.
                def teaser(text):
                    return re.sub(r"(?<=老对头)[.。…]{2,}(?=奇遇不会老去)", "…", str(text))
                if teaser(v)!=teaser(b[k]):
                    return False
            elif k=="desc" and "go_label" in a and a.get("kind_text")=="险路恶敌":
                # The two glyphs of a narrative em dash can OCR as 一—.
                # Require an actual dash flanked by prose, never a number or a cost.
                def prose(s):
                    return re.sub(r"(?<=[一-鿿])(?:一—|—一)(?=[一-鿿])", "——", str(s))
                if prose(v)!=prose(b[k]):
                    return False
            elif k=="desc" and "go_label" in a and "作战" in str(a.get("kind_text")):
                # Limit OCR corrections to punctuation and the fixed obstacle tooltip.
                # Keep amounts, signs, target, button and spend fields exact.
                def synopsis(s):
                    if a.get("name") in ("搏杀","共斗") and a.get("go_label")=="出发前往":
                        s = re.sub(r"选择对手[讲进]行战斗[.。，,]", "选择对手进行战斗，", str(s))
                    # The sentence stop sometimes vanishes at a line break.
                    s = re.sub(r"(?<=[一-鿿])[。.](?=[一-鿿])", "", str(s))
                    s = re.sub(r"可以[阳阻]挡敌人的行[讲进]路线的<障碍物>", "可以阻挡敌人的行进路线的<障碍物>", str(s))
                    return re.sub(r"(?<=[\u4e00-\u9fff])[—一-]+(?=[“「])","—",
                                  str(s).translate(str.maketrans("？！，。","?!,.")))
                if synopsis(v)!=synopsis(b[k]):
                    return False
            elif not (same_point(v,b[k]) if k.endswith("_xy") else same_fields(v,b[k])):
                return False
        return True
    if isinstance(a,list) and isinstance(b,list):
        return len(a)==len(b) and all(same_fields(x,y) for x,y in zip(a,b))
    return a==b


def movement_baseline(page,action,state):
    # Use the same confirmed HP the agent saw in run state if the panel OCR
    # missed both numbers. The new observation must independently read both.
    hud = page.hud
    if (action.kind==T.ActKind.GO and page.kind==T.PageKind.MAP and hud
            and hud.life is None and hud.life_max is None
            and hud.floor is not None and hud.floor==state.floor and not state.life_stale
            and state.life is not None and state.life_max is not None):
        return dataclasses.replace(page,hud=dataclasses.replace(
            hud,life=state.life,life_max=state.life_max))
    return page


def canonical_walk_hints(payload):
    # For a one-step walk the arrows to more distant cells are just BFS
    # tie-breaks. Still compare the graph, costs, directions and destination.
    for node in payload.get("nodes", []):
        path = node.get("route", "")
        if (isinstance(path,str) and len(path)>1 and len(path)==node.get("steps")
                and set(path)<=set("↑↓←→")):
            node["route"]="".join(sorted(path))
    return payload


def reconcile_fog_blanks(left, right, board, action):
    """A fog particle can turn a distant dot into 未知节点 on the open panel.
    Only reconcile a dot corroborated by the full map and one of the two
    frames. Never touch edges, badges, the selected cell or a walking path.
    """
    if (not board or board.get("issues") or action.kind != T.ActKind.GO
            or action.meta.get("mode") is None or not action.meta.get("cell")
            or (board.get("utopia") or {}).get("theme") != "弥散虚雾"):
        return
    origin = board.get("player")
    if not origin or len(origin) != 2:
        return
    if action.meta["mode"] == "walk":
        # A one-edge walk cannot cross any distant dot. Require both panels
        # to show the same adjacent one-AP walk from the verified position.
        dest = action.meta["cell"]
        if (action.cost != {"ap": 1} or len(dest) != 2
                or sum(abs(a-b) for a,b in zip(dest,origin)) != 1
                or any(tuple(p.get("template_me") or ()) != tuple(origin)
                       or (p.get("selected") or {}).get("go_label") != "步行前往"
                       or (p.get("selected") or {}).get("go_cost") != 1
                       for p in (left,right))):
            return
    def indexed(data):
        return {tuple(n["rel"]):n for n in data.get("nodes",[]) if n.get("rel")}
    x,y = indexed(left), indexed(right)
    if len(x)!=len(left.get("nodes",[])) or len(y)!=len(right.get("nodes",[])) or x.keys()!=y.keys():
        return
    changed = False
    for node in board.get("nodes",[]):
        cell = node.get("cell")
        if (not cell or not node.get("visible") or node.get("kind")!="○" or node.get("badge")
                or tuple(cell)==tuple(action.meta["cell"])):
            continue
        rel = (cell[0]-origin[0],cell[1]-origin[1])
        if rel not in x or abs(rel[0])+abs(rel[1])<=3:
            continue
        if {x[rel].get("kind"), y[rel].get("kind")} != {"○","未知节点"}:
            continue
        for data,row in ((left,x[rel]),(right,y[rel])):
            if row.get("kind")!="未知节点" or row.get("label")!="未知节点":
                continue
            row.update(kind="○",label="○",route="")
            row.pop("steps",None)
            for key in ("grid","floor_grid"):
                cells = (data.get(key) or {}).get("cells",{})
                if cells.get(str(rel))=="未知节点":
                    cells[str(rel)]="○"
            changed = True
    if changed:
        for data in (left,right):
            data["nodes"].sort(key=lambda n:tuple(n["rel"]))


def _shop_slot_order(original, current, field):
    """Reconcile OCR order only, never an actual shelf swap or missing card."""
    if len(original) != len(current):
        return None
    indices = []
    for row in original:
        hits = [i for i, item in enumerate(current) if row.xy and item.xy
                and getattr(row,field) == getattr(item,field) and same_point(row.xy,item.xy)]
        if len(hits) != 1 or hits[0] in indices:
            return None
        indices.append(hits[0])
    return indices


def _same_shop_navigation_hud(before, after, action):
    """Ignore only known transient shop overlays. Resources still have to match."""
    if (action.kind == T.ActKind.LEAVE and all(
            p.kind == T.PageKind.SHOP and isinstance(p.payload, T.ShopPage)
            and p.payload.tab == "buy" and p.payload.items and p.hud and p.hud.ingots is not None
            and p.hud.ingots == p.payload.ingots and p.payload.leave_xy for p in (before, after))
            and action.xy == before.payload.leave_xy
            and same_point(before.payload.leave_xy, after.payload.leave_xy)):
        a, b = before.hud, after.hud
        if (a.hint and not b.hint and a.hint.startswith("已留存招募券")
                and not re.search(r"[0-9]|支付|购买|花费|确认", a.hint)):
            return clean(dataclasses.replace(a, hint=b.hint)) == clean(b)
    if (action.kind not in (T.ActKind.SCROLL, T.ActKind.SHOP_TAB)
            or any(p.kind != T.PageKind.SHOP or not isinstance(p.payload, T.ShopPage)
                   or not p.hud or not p.hud.box_overload for p in (before, after))):
        return False
    a, b = before.hud, after.hud
    if a.box_count is None:
        a, b = b, a
    if not (a.box_count and a.box_cap and a.box_count > a.box_cap
            and b.box_count is None and b.box_cap is None and a.appraisal is not None
            and a.ingots is not None):
        return False
    return clean(dataclasses.replace(a, box_count=None, box_cap=None)) == clean(b)


def _hud_omission(before, after, action):
    """A missing number warrants a fresh read, never permission to tap."""
    if not before.hud or not after.hud or before.kind != after.kind:
        return False
    missing = {key: None for key in ("ingots", "hope", "hope_max", "shield", "life",
                                      "life_max", "cmd_exp", "cmd_exp_max", "relic_count",
                                      "box_count", "box_cap", "appraisal", "ap")
               if getattr(before.hud, key, None) is not None and getattr(after.hud, key, None) is None}
    # A shield icon and its single digit can be read as "01" then "7?".
    # This only permits another observation. Never replace the fresh reading.
    if (not missing and before.kind == T.PageKind.MAP
            and action.kind in (T.ActKind.SELECT_NODE,T.ActKind.OPEN_MOVE_PANEL,T.ActKind.GO)
            and before.hud.shield is not None and after.hud.shield is not None
            and before.hud.shield != after.hud.shield
            and any(w.low_conf and w.t == str(after.hud.shield)
                    and 245 <= w.x <= 295 and 22 <= w.y <= 62 for w in after.texts)):
        missing["shield"] = after.hud.shield
    # On the black pond event overlay OCR can drop the leading 1 (17 -> 7?).
    # Retry only an otherwise identical confirmation. The actual tap still
    # requires a fresh, complete HUD match against the original proposal.
    cash = after.hud.ingots
    if (not missing and action.kind == T.ActKind.EVENT_CONFIRM and cash is not None
            and str(before.hud.ingots) == "1" + str(cash)
            and any(t.low_conf and t.t == str(cash) and 1200 <= t.x <= 1250
                    and 20 <= t.y <= 48 for t in after.texts)):
        missing["ingots"] = cash
    if not missing or len(missing) > 2:
        return False
    expected = dataclasses.replace(before, hud=dataclasses.replace(before.hud, **missing))
    return unchanged(expected, after, action)


def _panel_snapshot(selected):
    fields = clean(selected) or {}
    # Only normalize a missing thin stroke in a known story sentence.
    # Keep the emergency modifiers, enemy changes and all costs verbatim.
    if fields.get("name") == "急不可耐" and fields.get("desc"):
        fields["desc"] = fields["desc"].replace("要踏过条漫长的征途", "要踏过一条漫长的征途")
    if fields.get("name") == "种植园惊魂" and fields.get("desc"):
        fields["desc"] = re.sub(r"还剩八个人[.…]{2,6}敌人的", "还剩八个人…敌人的", fields["desc"])
    return fields


def _same_civ_card(before, after, action):
    """On the clipped last row verify the free target, not the opposite edge's cropped text."""
    if (before.kind != T.PageKind.CARDS or after.kind != before.kind
            or action.kind != T.ActKind.CHOOSE_CARD or action.target != "文明开化分队"
            or action.cost or not before.hud or clean(before.hud) != clean(after.hud)):
        return False
    panels = (before.payload, after.payload)
    for panel in panels:
        if (panel.step != "选择分队" or panel.selected or panel.confirm_xy
                or len(panel.options) != 5 or panel.options[0].xy[0] > 95
                or panel.options[0].name not in ("波坏战术分队", "破坏战术分队")
                or [o.name for o in panel.options[1:]] != [
                    "高台突破分队", "地面突破分队", "本源研修分队", "文明开化分队"]):
            return False
        target = panel.options[-1]
        if (not same_point(action.xy,target.xy) or not 1150 <= target.xy[0] <= 1225
                or not 450 <= target.xy[1] <= 480
                or not re.fullmatch(r"消除实托邦中的理想源后获得2(?:点行)?动力和4个随机收藏品，不受实(?:托邦)?方针影响，当通过追猎进入下(?:一区域|-)?时，触发实托邦概率增加",target.desc)):
            return False
    return all(same_point(x.xy,y.xy) for x,y in zip(panels[0].options,panels[1].options))


def unchanged(before,after,action,verified_board=None):
    # A saved-ticket toast fades above the loot cards after returning from recruit.
    if (before.kind == after.kind == T.PageKind.LOOT and action.kind == T.ActKind.TAKE
            and not action.cost and before.hud and after.hud and not after.hud.hint
            and (before.hud.hint or "").startswith("已留存招募券")
            and before.payload == after.payload):
        after = dataclasses.replace(after, hud=dataclasses.replace(after.hud, hint=before.hud.hint))
    if (before.kind == after.kind == T.PageKind.FORWARD_STEP and action.kind == T.ActKind.CONFIRM
            and before.hud and after.hud and not action.cost
            and all(isinstance(p.payload,T.ForwardStepPage) and p.payload.selected_name
                    and p.payload.selected_index and p.payload.selected_elite == 1
                    and p.payload.send_xy == action.xy for p in (before,after))
            and before.payload == after.payload):
        # A dispatch has no life cost. Ignore a blinking digit, never two different readings.
        fields = ("life","life_max","shield")
        if all(x is None or y is None or x == y for x,y in
               ((getattr(before.hud,k),getattr(after.hud,k)) for k in fields)):
            after=dataclasses.replace(after,hud=dataclasses.replace(after.hud,
                **{k:getattr(before.hud,k) for k in fields}))
    if before.kind!=after.kind or (clean(before.hud)!=clean(after.hud)
                                   and not _same_shop_navigation_hud(before, after, action)):
        return False
    if before.kind == T.PageKind.ROGUE_MAIN and action.kind == T.ActKind.ENTER_RUN:
        # The idle start label moved by (5, 1) between two reads of the same menu.
        # Never treat a resume or an abandon button as the start of a new run.
        if (before.signature != after.signature or action.target != "开始探索"
                or action.meta.get("new_run") is not True or action.cost):
            return False
        # policy_opening wraps the parser's idle-menu action after selecting difficulty.
        opening = (action.meta == {"new_run": True, "opening": True}
                   and action.label == "开始探索 (新的一局)" and action.rule == "R-S-01"
                   and action.safety == T.Safety.NEEDS_USER)
        expected_meta = {"new_run": True} if opening else action.meta
        expected_label = "开始新的探索 (只在 --new-run)" if opening else action.label
        for page in (before, after):
            menu = page.payload
            entries = [v for v in page.actions if v.kind == action.kind]
            if (not isinstance(menu, T.RogueMainPage) or menu.unfinished_at is not None
                    or menu.continue_xy or menu.giveup_xy or not menu.start_xy or len(entries) != 1
                    or entries[0].xy != menu.start_xy or entries[0].target != action.target
                    or entries[0].meta != expected_meta or entries[0].label != expected_label or entries[0].cost):
                return False
        return (action.xy == before.payload.start_xy
                and dataclasses.replace(after.payload, start_xy=action.xy) == before.payload
                and same_point(action.xy, after.payload.start_xy, tolerance=6))
    if action.kind == T.ActKind.OPEN_BOX and before.kind == T.PageKind.SHOP:
        from .appraisal import shop_can_inspect
        if not (shop_can_inspect(before) and shop_can_inspect(after)):
            return False
    if (before.kind == T.PageKind.RECRUIT and action.kind == T.ActKind.PICK_CARD and not action.cost
            and isinstance(before.payload,T.RecruitPage) and isinstance(after.payload,T.RecruitPage)
            and before.signature != after.signature):
        # Only preview a stable named card. One other name can come into
        # focus while the list stays fixed. Confirming hope is a separate turn.
        old, new = before.payload, after.payload
        if (old.detail_name or new.detail_name or old.hope is None or len(old.cards) != len(new.cards)
                or dataclasses.replace(old,cards=[]) != dataclasses.replace(new,cards=[])):
            return False
        drift = hits = 0
        for a,b in zip(old.cards,new.cards):
            if not a.xy or not b.xy:
                return False
            if a.name == b.name:
                if dataclasses.replace(a,xy=b.xy) != b or not same_point(a.xy,b.xy):
                    return False
                if a.name == action.target:
                    if a.suspect_ocr or not same_point(a.xy,action.xy) or not same_point(b.xy,action.xy):
                        return False
                    hits += 1
            else:
                if (action.target in (a.name,b.name) or not any(
                        c.name=="?(名字没认出)" and c.suspect_ocr for c in (a,b))
                        or abs(a.xy[0]-b.xy[0])>35 or abs(a.xy[1]-b.xy[1])>4
                        or dataclasses.replace(a,name=b.name,suspect_ocr=b.suspect_ocr,xy=b.xy) != b):
                    return False
                drift += 1
        return hits == drift == 1 and all(sum(
            d.kind==action.kind and d.target==action.target and d.meta==action.meta
            and d.cost==action.cost and same_point(d.xy,action.xy) for d in pg.actions)==1
            for pg in (before,after))
    if (before.kind == T.PageKind.HIRE and action.kind in
            (T.ActKind.PICK_CARD, T.ActKind.HIRE_CONFIRM, T.ActKind.SCROLL, T.ActKind.LEAVE)
            and isinstance(before.payload, T.HirePage) and isinstance(after.payload, T.HirePage)
            and (before.payload.refresh_cost is None or after.payload.refresh_cost is None)
            and same_point(before.payload.refresh_xy, after.payload.refresh_xy)):
        # Only the unrelated refresh label may blink. All operator prices,
        # controls and resources still go through the normal action checks.
        after = dataclasses.replace(after, payload=dataclasses.replace(
            after.payload, refresh_cost=before.payload.refresh_cost))
    if before.kind == T.PageKind.HIRE and action.kind == T.ActKind.REFRESH:
        # Refresh has its own price and button. The class counts beside
        # other cards can blink and the affordable summary is unordered.
        old, new = before.payload, after.payload
        if not isinstance(old, T.HirePage) or not isinstance(new, T.HirePage):
            return False
        def offer(p):
            return dataclasses.replace(p, affordable=sorted(p.affordable),
                cards=[dataclasses.replace(c, same_class=None) for c in p.cards])
        return bool(old.refresh_cost is not None and old.refresh_xy and action.xy == old.refresh_xy
                    and same_point(old.refresh_xy, new.refresh_xy)
                    and same_fields(clean(offer(old)), clean(offer(new)))
                    and all(same_point(x.xy, y.xy) for x,y in zip(old.cards, new.cards)))
    if before.kind==T.PageKind.HIRE and action.kind in (T.ActKind.PICK_CARD,T.ActKind.HIRE_CONFIRM):
        # A cropped, unpriced name may flicker. It cannot be selected. Require all
        # priced rows (including their positions), the budget and controls to match.
        def available(p):
            return [c for c in p.cards if c.price is not None and c.price_state=="ok"]
        old,new=before.payload,after.payload
        if not isinstance(old,T.HirePage) or not isinstance(new,T.HirePage):
            return False
        a,b=available(old),available(new)
        if not a or len(a)!=len(b) or not same_fields(clean(dataclasses.replace(old,cards=a)),
                                                     clean(dataclasses.replace(new,cards=b))):
            return False
        if not all(same_point(x.xy,y.xy) for x,y in zip(a,b)):
            return False
        if action.kind==T.ActKind.PICK_CARD:
            return any(c.name==action.target and c.xy==action.xy for c in a)
        return bool(old.hire_xy and old.hire_xy==action.xy and same_point(old.hire_xy,new.hire_xy))
    dy = 0
    previous = screen_payload(before)
    current = screen_payload(after)
    if (before.kind == T.PageKind.CARDS and action.kind == T.ActKind.CHOOSE_CARD
            and not action.cost and action.target == "文明开化分队"
            and previous.get("step") == current.get("step") == "选择分队"
            and not before.payload.selected and not after.payload.selected):
        # Two faint characters can disappear while the row decelerates.
        # Keep the numbers, all other text and the entire row comparison.
        for view in (previous, current):
            for option in view.get("options", []):
                if option.get("name") == action.target and option.get("desc"):
                    option["desc"] = option["desc"].replace(
                        "理想源后获得2点动力和4个随机收藏品", "理想源后获得2点行动力和4个随机收藏品"
                    ).replace("不受实托方针影响", "不受实托邦方针影响")
    if (before.kind == T.PageKind.SQUAD_PICK and previous.get("variant") == current.get("variant") == "boost_recruit"
            and action.kind in (T.ActKind.SCROLL, T.ActKind.PICK_CARD, T.ActKind.SQUAD_CONFIRM)):
        # A blinking price on a different row must not invalidate a scroll.
        # Always compare the selected price, balance, roster and all controls.
        for view in (previous, current):
            target = (view.get("viewing") if action.kind == T.ActKind.SQUAD_CONFIRM
                      else action.target if action.kind == T.ActKind.PICK_CARD else None)
            if "free_boost" in view:
                view["free_boost"] = [s for s in view["free_boost"] if s == target]
    if (before.kind == T.PageKind.SHOP_CONFIRM and action.kind == T.ActKind.CONFIRM_TRADE
            and previous.get("op") == current.get("op") and previous.get("op") in ("buy","sell")
            and previous.get("name") == current.get("name") == action.target
            and type(previous.get("amount")) is int and previous["amount"] == current.get("amount")):
        for fields in (previous,current):
            if isinstance(fields.get("desc"),str):
                fields["desc"] = re.sub("。价格$", "。", fields["desc"])
                fields["desc"] = re.sub(r"(?<=[一-鿿])[.…]{2,}(?=[一-鿿])","……",fields["desc"])
    if (before.kind == T.PageKind.SHOP_CONFIRM and action.kind == T.ActKind.CONFIRM_TRADE
            and previous.get("name") == current.get("name") == "“老妈的鼓励”"):
        for fields in (previous, current):
            fields["desc"] = re.sub(r"^下(?:-一|--|一)(?=个招募或进阶的干员)", "下一", fields["desc"])
    if (before.kind == T.PageKind.LOOT and action.kind == T.ActKind.TAKE
            and "招募券" in action.target and before.hud and after.hud
            and before.hud.box_count == after.hud.box_count and before.hud.box_cap == after.hud.box_cap
            and before.hud.box_count is not None and before.hud.box_cap is not None
            and before.hud.box_count > before.hud.box_cap > 0):
        # The red warning flashes. Both numerical reads still prove overload.
        previous["box_overloaded"] = current["box_overloaded"] = True
    if (before.kind == T.PageKind.EVENT and action.kind == T.ActKind.EVENT_CONFIRM
            and previous.get("title") == current.get("title") == "沉重的契约"):
        # The last line of the story overlaps the unselected leave option.
        for fields in (previous, current):
            for opt in fields.get("options", []):
                if (not opt.get("selected") and opt.get("title") == "不关我的事"
                        and opt.get("effect") in ("天 “在转完之前我会 多一事不如少一事",
                                                  "“在转完之前我会 多一事不如少一事")):
                    opt["effect"] = "多一事不如少一事"
    if before.kind == T.PageKind.EVENT and action.kind == T.ActKind.EVENT_CONFIRM:
        for fields in (previous,current):
            for opt in fields.get("options",[]):
                if (not opt.get("selected") and opt.get("title") == "离开"
                        and opt.get("effect") == "天 多一事不如少一事"):
                    opt["effect"] = "多一事不如少一事"
                if (fields.get("title") == "险路尽头" and not opt.get("selected")
                        and opt.get("title") == "离开黑池"
                        and opt.get("effect") == "天 现在不宜探索它的奥秘"):
                    opt["effect"] = "现在不宜探索它的奥秘"
    if (before.kind == T.PageKind.EVENT and previous.get("title") == current.get("title") == "回滚文明"):
        # Faint quotes and the trailing ellipsis in the story blink. Options,
        # rewards, selection, price and the confirm button are still compared.
        for fields in (previous, current):
            if isinstance(fields.get("description"), str):
                fields["description"] = fields["description"].replace("‘", "").replace("’", "").rstrip(".…")
            for option in fields.get("options", []):
                if (not option.get("selected") and option.get("title") == "有点可疑"
                        and option.get("effect") == "天 见好就收"):
                    option["effect"] = "见好就收"
    if (before.kind == T.PageKind.POPUP and action.kind == T.ActKind.CONFIRM
            and action.target == "无路可逃" and not action.cost
            and previous.get("kind") == current.get("kind") == "no_escape"):
        # OCR embeds the same button's coordinates in the prompt as well as ok_xy.
        for fields in (previous, current):
            xy = fields.get("ok_xy")
            if xy and len(xy) == 2:
                fields["text"] = fields.get("text", "").replace(f"无路可逃@{xy[0]},{xy[1]} ", "无路可逃@ ")
    if isinstance(before.payload,T.MapView):
        a,b = before.payload,after.payload
        # The marker bobs vertically on a stationary board. Check the pixel delta
        # separately while keeping every grid cell, edge, HUD field and panel.
        if not isinstance(b,T.MapView):
            return False
        if a.player_xy and b.player_xy:
            dy = b.player_xy[1]-a.player_xy[1]
            dx = b.player_xy[0]-a.player_xy[0]
            # A two-pixel lateral shift is allowed only for node selection.
            # Below, every hit target must also shift by the exact same vector.
            if abs(dx)>(2 if action.kind == T.ActKind.SELECT_NODE else 1) or abs(dy)>10:
                return False
            hunt_panel = (action.kind == T.ActKind.GO and not action.cost and abs(dy) <= 4
                          and all(v.panel_covers_map and "耗尽了所有行动力" in (v.hint or "")
                                  and v.selected and v.selected.name == action.target
                                  and v.selected.go_label == "出发前往" and v.selected.go_xy == action.xy
                                  for v in (a, b)))
            if not hunt_panel and (dx or (a.zoomed and abs(dy)>5)):
                # The large map can bob 7px. Accept this only when all node
                # targets translate by exactly the same amount as the marker.
                def aligned(page,offset_x,offset_y):
                    return [(x.target,x.xy[0]-offset_x,x.xy[1]-offset_y) for x in page.actions
                            if x.kind==T.ActKind.SELECT_NODE and x.xy]
                nodes=aligned(before,0,0)
                if len(nodes)<2 or nodes!=aligned(after,dx,dy):
                    return False
            current["player_xy"]=list(a.player_xy)
        elif a.player_xy!=b.player_xy:
            return False
        def stable(sig):
            return re.sub(r"^(map\|[^|]+\|)\d+,\d+\|",r"\1@|",sig or "")
        if stable(before.signature)!=stable(after.signature):
            return False
    elif before.kind==T.PageKind.RECRUIT_DONE and action.kind==T.ActKind.ENTER_RUN:
        # The generic signature embeds the OCR tap position. Check it below with same_point.
        def roster_signature(p):
            return re.sub(r"(?<=进入探索: tap )\d+,\d+", "@", p.signature or "")
        if roster_signature(before)!=roster_signature(after):
            return False
    elif before.kind==T.PageKind.SHOP and before.signature!=after.signature:
        # The signature embeds the same shelf in OCR order. Require the
        # complete permutation, and still compare the actual card payload.
        order = _shop_slot_order(before.payload.items, after.payload.items, "name")
        head1, _, rows1 = (before.signature or "").rpartition("|")
        head2, _, rows2 = (after.signature or "").rpartition("|")
        if (not order or not head1.startswith("shop|") or head1 != head2
                or len(rows2.split(",")) != len(order)
                or rows1.split(",") != [rows2.split(",")[i] for i in order]):
            return False
    elif before.signature!=after.signature:
        return False
    if (isinstance(before.payload, T.MapView) and action.kind == T.ActKind.GO
            and before.payload.selected and after.payload.selected):
        previous["selected"] = _panel_snapshot(before.payload.selected)
        current["selected"] = _panel_snapshot(after.payload.selected)
    if (action.kind == T.ActKind.SET_MOVE_MODE and not action.cost and verified_board
            and not verified_board.get("issues") and isinstance(before.payload,T.MapView)
            and verified_board.get("coverage",{}).get("complete")
            and all(v.move_panel and not v.selected and v.panel_covers_map
                    and v.template and v.template == verified_board.get("template")
                    and v.template_fit == "吻合" and v.template_me
                    and list(v.template_me) == verified_board.get("player")
                    for v in (before.payload,after.payload))):
        # Loading an item does not move the player. The menu can cover
        # a far-off hidden icon and the template then substitutes a dot.
        # Require the icon in the full board and one panel view, the blank
        # without a tap point, and otherwise identical panels and edges.
        x,y = verified_board["player"]
        for node in verified_board["nodes"]:
            # A scouted blank can flicker between a detected unread dot
            # and its template fallback during loading. Never use this
            # equivalence to tap the map or to spend a movement charge.
            if (node.get("visible") and not node.get("badge") and node["kind"] == "○"
                    and (node.get("detail") or {}).get("name") == "林间空地"):
                rel = node["cell"][0]-x,node["cell"][1]-y
                for data,other in ((previous,current),(current,previous)):
                    dot = next((n for n in data["nodes"] if n["rel"]==list(rel)),None)
                    blank = next((n for n in other["nodes"] if n["rel"]==list(rel)),None)
                    if (not dot or not blank or dot["kind"]!="未知节点" or blank["kind"]!="○"
                            or dot.get("badge") or blank.get("badge")
                            or dot.get("linked") != blank.get("linked")):
                        continue
                    data["nodes"] = [blank if n is dot else n for n in data["nodes"]]
                    for key in ("grid","floor_grid"):
                        cells = (data.get(key) or {}).get("cells",{})
                        if cells.get(str(rel))=="未知节点":
                            cells[str(rel)] = "○"
                    for panel in (data,other):
                        panel["nodes"].sort(key=lambda n: tuple(n["rel"]))
            if not node.get("visible") or node.get("badge") or node["kind"] not in ("未知的凶戾","未知的诡秘"):
                continue
            rel = node["cell"][0]-x,node["cell"][1]-y
            if rel[0] < 3:
                continue
            for view,data,other in ((before.payload,previous,current),(after.payload,current,previous)):
                if not any(n.rel==rel and n.kind==T.NodeKind.EMPTY and n.xy is None for n in view.nodes):
                    continue
                visible = next((n for n in other["nodes"] if n["rel"]==list(rel) and n["kind"]==node["kind"]),None)
                if not visible:
                    continue
                data["nodes"] = [visible if n["rel"]==list(rel) else n for n in data["nodes"]]
                for key in ("grid","floor_grid"):
                    cells = (data.get(key) or {}).get("cells",{})
                    if cells.get(str(rel))=="○":
                        cells[str(rel)] = node["kind"]
                for panel in (data,other):
                    panel["nodes"].sort(key=lambda n: tuple(n["rel"]))
    if (isinstance(before.payload,T.ShopPage) and isinstance(after.payload,T.ShopPage)
            and previous.get("tab") in ("buy","sell") and previous["tab"]==current.get("tab")):
        order = _shop_slot_order(before.payload.items, after.payload.items, "name")
        if order and len(current.get("items", [])) == len(order):
            current["items"] = [current["items"][i] for i in order]
            for block in (previous,current):
                if isinstance(block.get("affordable"),list):
                    block["affordable"] = sorted(block["affordable"])
        # The keeper's subtitle blinks when he speaks. Only the ordinary
        # merchant caption may vanish. Items, prices and controls still match.
        if (previous.get("name") == current.get("name") == "诡意行商"
                and previous.get("kind") == current.get("kind") == "strange"
                and {previous.get("keeper"), current.get("keeper")} == {"古怪商人坎诺特", ""}
                and previous.get("ingots") is not None and previous.get("items")):
            previous.pop("keeper")
            current.pop("keeper")
        # The highlighted tab can disappear in the glare. Its own label is
        # not needed to tap the opposite tab. Require the destination itself.
        for key in ("buy_tab_xy","sell_tab_xy","refresh_xy","leave_xy","seed_xy"):
            # Targets of the chosen operation are checked separately below.
            # A missing label on a different control isn't a stock change.
            if key.endswith("_tab_xy") or action.kind in (T.ActKind.BUY,T.ActKind.SELL):
                previous.pop(key,None)
                current.pop(key,None)
    if verified_board and isinstance(before.payload,T.MapView):
        reconcile_fog_blanks(previous,current,verified_board,action)
    # Selecting a node or opening the inventory cannot traverse the map.
    # Route arrows may use either shortest path to a remote node. Keep
    # every edge, distance, endpoint and action target in the comparison.
    if isinstance(before.payload,T.MapView) and (
            action.kind in (T.ActKind.OPEN_MOVE_PANEL,T.ActKind.SELECT_NODE,T.ActKind.SET_MOVE_MODE)
            or (action.kind==T.ActKind.GO and
                ((action.cost=={"ap":1} and action.meta.get("go_label")=="步行前往")
                 or action.meta.get("mode") not in (None,"walk")))):
        canonical_walk_hints(previous)
        canonical_walk_hints(current)
    if before.kind == T.PageKind.DIFFICULTY and action.kind == T.ActKind.CONFIRM:
        from .policy_opening import parse_difficulty
        a, b = parse_difficulty(before), parse_difficulty(after)
        # The description scrolls and the confirmation glyph shifts by a pixel.
        # Recheck the actual levels, unlocks and button instead of the flavour text.
        return bool(a.middle is not None and a.middle == b.middle == action.meta.get("target_level")
                    and a.locked == b.locked and a.middle not in a.locked
                    and not a.conflict and not b.conflict and a.select_xy and b.select_xy
                    and same_point(a.select_xy,b.select_xy) and same_point(action.xy,b.select_xy)
                    and all(v.middle_direct or v.support >= 2 for v in (a,b))
                    and [n for n,_ in a.levels] == [n for n,_ in b.levels]
                    and all(abs(x[1]-y[1]) <= 4 or (
                        # Cropping the bottom glyph can shift its raw OCR centre
                        # while the independently fitted four rows stay identical.
                        min(x[1], y[1]) >= 660 and abs(x[1]-y[1]) <= 12
                        and n != a.middle and a.middle_direct and b.middle_direct
                        and a.support == b.support == len(a.levels) == 4
                        and before.info and after.info
                        and before.info[0].startswith("保密等级(难度)列表:")
                        and before.info[0].split(" | ")[0] == after.info[0].split(" | ")[0])
                        for (n,x),(_,y) in zip(a.levels,b.levels)))
    if not same_fields(previous,current):
        return False
    def targets(page):
        return [a for a in page.actions if a.kind==action.kind
                and (action.kind!=T.ActKind.SHOP_TAB or a.target==action.target)]
    old,new = targets(before),targets(after)
    if before.kind == T.PageKind.SHOP and action.kind in (T.ActKind.BUY, T.ActKind.SELL):
        order = _shop_slot_order(old, new, "target")
        if order:
            new = [new[i] for i in order]
    if action.kind==T.ActKind.SHOP_TAB and (len(old)!=1 or not action.xy or old[0].xy!=action.xy):
        return False
    if len(old)!=len(new):
        return False
    drift = 0
    if (action.kind == T.ActKind.CHOOSE_CARD and before.kind == T.PageKind.CARDS
            and before.payload.step == "选择分队" and not before.payload.selected
            and len(old) >= 3 and all(x.xy and 440 <= x.xy[1] <= 490 for x in old+new)
            and all(b.xy[0]-a.xy[0] > 245 for row in (old, new) for a,b in zip(row, row[1:]))):
        # The row travels the last few pixels after a drag. Require every
        # original card, text and price to agree and the entire row to move
        # together. The old centre remains deep inside the same 260px card.
        offsets = [b.xy[0]-a.xy[0] for a,b in zip(old,new)]
        if max(map(abs, offsets)) <= 12 and max(offsets)-min(offsets) <= 2:
            drift = offsets[0]
    for a,b in zip(old,new):
        if (a.target,a.cost,a.label)!=(b.target,b.cost,b.label):
            return False
        # Card scroll settles a few pixels after ready. No tolerance for a missing hit target.
        expected = a.xy
        if drift:
            expected = (a.xy[0]+drift, a.xy[1])
        if a.kind==T.ActKind.SELECT_NODE and dy and a.xy:
            expected = (a.xy[0],a.xy[1]+dy)
        if not same_point(expected,b.xy):
            return False
    return True


def recovered_pond_panel(page, current, action, board):
    """A dim link can reappear behind the panel. Re-propose only, never execute the old choice."""
    if (action.kind != T.ActKind.GO or not board or board.get("floor") != 7
            or board.get("template") != "黑潭三横道" or not board.get("coverage", {}).get("complete")
            or board.get("issues") or not page.hud or page.hud.title != "未萌生的摇篮"):
        return False
    a,b = page.payload,current.payload
    if not all(isinstance(v,T.MapView) and v.grid and v.selected and v.panel_covers_map
               and v.player_xy and not v.marker_missing for v in (a,b)):
        return False
    x,y = board["player"]
    expected = {T.sorted_edge((i-x,j-y),(k-x,l-y)) for (i,j),(k,l) in board["edges"]}
    if len(expected)!=10 or b.grid.edges != expected or not a.grid.edges < expected:
        return False
    repaired = dataclasses.replace(a,grid=dataclasses.replace(a.grid,edges=expected))
    return unchanged(dataclasses.replace(page,payload=repaired),current,action,board)


def _nearby_preview(before,after,action,board):
    """Only open a neighbouring card. A distant scouted fight may fade
    to a template-only blank. GO still runs its own full comparison."""
    dst = action.meta.get("rel") if action.kind == T.ActKind.SELECT_NODE else None
    if (not dst or max(map(abs,dst)) != 1 or action.cost or not board or board.get("issues")
            or not board.get("coverage",{}).get("complete")
            or not all(isinstance(p.payload,T.MapView) and not p.payload.selected
                       and not p.payload.panel_covers_map and not p.payload.move_panel
                       and p.payload.template_fit == "吻合" and p.payload.template == board.get("template")
                       and list(p.payload.template_me or ()) == board.get("player")
                       and p.hud and p.hud.ap == board.get("ap") and p.hud.floor == board.get("floor")
                       for p in (before,after))):
        return False
    x,y = board["player"]
    for node in board["nodes"]:
        rx,ry = rel = node["cell"][0]-x,node["cell"][1]-y
        if (abs(rx)+abs(ry)<5 or node["kind"] != "作战" or not node.get("visible")
                or not (node.get("detail") or {}).get("name") or node.get("badge") or node.get("visited")):
            continue
        pair = [next((n for n in pg.payload.nodes if n.rel==rel),None) for pg in (before,after)]
        if (not all(n and not n.badge for n in pair)
                or {n.kind for n in pair} != {T.NodeKind.BATTLE,T.NodeKind.EMPTY}
                or any(n.xy for n in pair if n.kind == T.NodeKind.EMPTY)):
            continue
        def strip(pg):
            v = pg.payload
            def grid(g):
                return g and dataclasses.replace(g,cells={k:c for k,c in g.cells.items() if k!=rel})
            return dataclasses.replace(pg, payload=dataclasses.replace(v,grid=grid(v.grid),
                floor_grid=grid(v.floor_grid),nodes=[n for n in v.nodes if n.rel!=rel]),
                actions=[a for a in pg.actions if a.kind!=T.ActKind.SELECT_NODE or a.meta.get("rel")!=list(rel)])
        return unchanged(strip(before),strip(after),action)
    return False


def _open_move_only(before,after,action,board):
    # No item selected or spent here. The actual move still requires a
    # separate, fully rechecked proposal after the panel closes.
    if (action.kind != T.ActKind.OPEN_MOVE_PANEL or action.cost
            or action.xy != T.FIXED_TAPS["move_panel_open"] or not board
            or board.get("issues") or not board.get("coverage",{}).get("complete")
            or not all(isinstance(p.payload,T.MapView) and not p.payload.selected
                       and not p.payload.move_panel and not p.payload.panel_covers_map
                       and p.hud and p.hud.floor == board.get("floor") and p.hud.ap == board.get("ap")
                       and p.payload.template == board.get("template") and p.payload.template_me
                       and list(p.payload.template_me) == board.get("player")
                       and any(a.kind==action.kind and a.xy==action.xy and a.script==action.script
                               for a in p.actions) for p in (before,after))):
        return False
    ut = board.get("utopia") or {}
    for p in (before,after):
        if p.payload.utopia_outline:
            dx,dy,r = p.payload.utopia_outline
            x,y=board["player"]
            if ut.get("outline_conflict") or list(ut.get("outline") or []) != [x+dx,y+dy,r]:
                return False
    return _map_signal_gap(before,after,action)


def _map_signal_gap(before,after,action):
    """Re-propose a route from scratch if a missing shield or outline reappears."""
    if (action.kind not in (T.ActKind.SELECT_NODE,T.ActKind.OPEN_MOVE_PANEL,T.ActKind.GO)
            or not before.hud or not after.hud
            or not all(isinstance(p.payload,T.MapView) and p.payload.player_xy
                       and p.payload.template_fit == "吻合" and not p.payload.marker_missing
                       for p in (before,after))):
        return False
    a,b=before.payload,after.payload
    shield = (before.hud.shield is None) != (after.hud.shield is None)
    outline = (a.utopia_outline is None) != (b.utopia_outline is None)
    if not (shield or outline):
        return False
    updated=dataclasses.replace(after,
        hud=dataclasses.replace(after.hud,shield=before.hud.shield) if shield else after.hud,
        payload=dataclasses.replace(b,utopia_outline=a.utopia_outline) if outline else b)
    return unchanged(before,updated,action)


def _restored_map_panel(before, after, action, board, pending):
    """A panel settled into an exact match to the previously scanned map. Ask again."""
    if (action.kind != T.ActKind.GO or not board or board.get("issues")
            or not board.get("coverage",{}).get("complete") or not board.get("player")
            or not pending or pending.kind != "hop" or not pending.data.get("dst")
            or not before.hud or clean(before.hud) != clean(after.hud)
            or not all(isinstance(v,T.MapView) and v.selected and v.panel_covers_map
                       and v.template and v.template == board.get("template") and v.floor_grid
                       and v.template_me and list(v.template_me) == board["player"]
                       and v.player_xy and not v.marker_missing for v in (before.payload,after.payload))):
        return False
    a,b = before.payload,after.payload
    if (a.template_fit != "基本吻合" or b.template_fit != "吻合"
            or not same_point(a.player_xy,b.player_xy)
            or not same_fields(clean(a.selected),clean(b.selected))):
        return False
    x,y = board["player"]
    nodes = {tuple(n["cell"]):n for n in board.get("nodes",())}
    dst = tuple(pending.data["dst"])
    if not b.selected.name or (nodes.get(dst,{}).get("detail") or {}).get("name") != b.selected.name:
        return False
    edges = {T.sorted_edge((i-x,j-y),(k-x,l-y)) for (i,j),(k,l) in board.get("edges",())}
    return bool(edges and b.floor_grid.edges == edges
                and set(b.floor_grid.cells) == {(i-x,j-y) for i,j in nodes})


def _flickering_distant_label(before, after, action, board, pending):
    """Re-propose, never waive a failed check, when one distant icon fades under a panel."""
    a,b = before.payload,after.payload
    if before.hud and after.hud and (before.hud.shield is None) != (after.hud.shield is None):
        after = dataclasses.replace(after,hud=dataclasses.replace(after.hud,shield=before.hud.shield))
    if (action.kind != T.ActKind.GO or not board or board.get("issues")
            or not board.get("coverage",{}).get("complete") or not board.get("player")
            or not pending or pending.kind != "hop" or not pending.data.get("dst")
            or not before.hud or clean(before.hud) != clean(after.hud)
            or not all(isinstance(v,T.MapView) and v.selected and v.panel_covers_map and v.grid
                       and v.template and v.template == board.get("template") and v.template_fit == "吻合"
                       and v.template_me and list(v.template_me) == board["player"] for v in (a,b))
            or a.grid.edges != b.grid.edges or set(a.grid.cells) != set(b.grid.cells)):
        return False
    same_panel = same_fields(_panel_snapshot(a.selected),_panel_snapshot(b.selected))
    if not same_panel:
        x, y = a.selected.go_xy or (0,0)
        u, v = b.selected.go_xy or (0,0)
        if not (1140 <= min(x,u) <= max(x,u) <= 1210 and abs(x-u) <= 25
                and 530 <= y <= 570 and abs(y-v) <= 2
                and a.selected == dataclasses.replace(b.selected,go_xy=a.selected.go_xy)):
            return False
    if (same_panel and a.grid.cells == b.grid.cells and a.floor_grid and b.floor_grid
            and a.floor_grid.edges == b.floor_grid.edges and a.floor_grid.cells.keys() == b.floor_grid.cells.keys()):
        changes = [c for c,v in a.floor_grid.cells.items() if v != b.floor_grid.cells[c]]
        if len(changes) == 1:
            pos = changes[0]
            cell = [p+i for p,i in zip(board["player"],pos)]
            return (sum(map(abs,pos)) >= 3 and cell != list(pending.data["dst"])
                    and {a.floor_grid.cells[pos],b.floor_grid.cells[pos]} == {"险路尽头","出口?"}
                    and any(n["cell"] == cell and n.get("exit") and n.get("visible") and not n.get("badge")
                            and n.get("label") == "险路尽头" for n in board["nodes"]))
    different = [c for c in a.grid.cells if a.grid.cells[c] != b.grid.cells[c]]
    if len(different) != 1:
        return False
    pos = different[0]
    dst = [p+i for p,i in zip(board["player"],pos)]
    if sum(map(abs,pos)) < 3 or dst == list(pending.data["dst"]):
        return False
    known = next((n for n in board["nodes"] if n["cell"] == dst), {})
    if not known.get("visible") or known.get("badge"):
        return False
    if same_panel and known.get("exit") and known.get("label") == "险路尽头":
        return {a.grid.cells[pos],b.grid.cells[pos]} == {"险路尽头","出口?"}
    if known.get("visited") and known.get("passable") and known.get("label") == "○":
        return {a.grid.cells[pos], b.grid.cells[pos]} == {"未知节点","○"}
    if not same_panel or not (known.get("detail") or {}).get("name"):
        return False
    return {a.grid.cells[pos],b.grid.cells[pos]} == {"○",known["label"]} and known["label"] != "○"


def _shifted_battle_loot(before, after, action):
    """Only re-request decisions after a visible one-card shift past an ingot reward."""
    if (action.kind != T.ActKind.TAKE or before.kind != T.PageKind.LOOT or after.kind != before.kind
            or not before.hud or not after.hud or before.hud.floor != after.hud.floor
            or not isinstance(before.payload, T.LootPage) or not isinstance(after.payload, T.LootPage)
            or before.payload.box_overloaded or after.payload.box_overloaded):
        return False
    old, new = before.payload.entries, after.payload.entries
    if len(old) < 3 or len(new) < len(old)-1 or old[0].kind != "ingots" or not old[0].amount:
        return False
    def signature(entry):
        return entry.kind, entry.label, entry.verb, entry.amount
    return (signature(old[0]) != signature(new[0])
            and all(signature(a) == signature(b) for a, b in zip(old[1:], new))
            and all(same_point(a.xy, b.xy) for a, b in zip(old[:-1], new))
            and all(a.xy[0] - b.xy[0] > 150 for a, b in zip(old[1:], new)))


def _confirmed_move(page, ctx, proposed, board):
    """Use only the immediate, already checked continuation of the agent's own selection."""
    a, p, nxt = proposed.action, ctx.state.pending, proposed.pending
    selected = page.payload.selected
    pond = (page.hud and page.hud.floor is None and page.hud.title == "未萌生的摇篮"
            and board.get("floor") == 7 and board.get("coverage", {}).get("complete")
            and board.get("template") in ("黑潭十六格", "黑潭横排六格"))
    if (hasattr(ctx, "agent_menu") or not page.hud or (not pond and page.hud.floor != board.get("floor"))
            or selected.unreachable or not selected.go_xy or a.xy != selected.go_xy
            or not selected.name or selected.go_label not in a.guards
            or len([x for x in page.actions if x.kind == T.ActKind.GO and x.xy == a.xy
                    and not x.meta.get("go_cost_suspect")]) != 1):
        return False
    duel = selected.name == "搏杀"
    if (pond and board.get("template") == "黑潭横排六格" and selected.name == "共斗"
            and len(ctx.state.decisions) >= 2):
        option, confirm = ctx.state.decisions[-2:]
        duel = (option.step == ctx.step - 2 and confirm.step == ctx.step - 1
                and option.page_kind == confirm.page_kind == "event" and option.outcome == confirm.outcome == "ok"
                and option.label == "选项1 争夺(遭遇一场特殊的战斗)" and confirm.label == "确认 (✓)")
    if ("USER-DUEL-FIGHT" in proposed.cites and duel
            and selected.go_label == "出发前往" and selected.kind_text == "作战"
            and selected.go_cost is None and not a.cost and not nxt):
        return True
    choice = board.get("chosen_move") or {}
    if (board.get("planning") != "agent" or board.get("step") != ctx.step - 1
            or not p or p.kind != "hop" or not nxt or nxt.kind != "hop"
            or p.data.get("stage") != "select" or nxt.data.get("stage") != "go"
            or not p.data.get("final") or not choice or page.hud.ap is None
            or page.hud.ap != board.get("ap") or a.meta.get("battle_advice")):
        return False
    mode, dst, cost = choice.get("mode"), choice.get("dst"), choice.get("expect_cost")
    if (not mode or not dst or type(cost) is not int or not 0 <= cost <= page.hud.ap
            or a.cost != {"ap": cost} or selected.go_cost != cost
            or page.hud.move_mode != ("walk" if mode == "walk" else "item")
            or a.meta.get("cell") != dst or a.meta.get("mode") != mode):
        return False
    for data in (p.data, nxt.data):
        if (data.get("cell") != dst or data.get("dst") != dst or data.get("mode") != mode
                or data.get("expect_cost") != cost or data.get("expect_go") != selected.go_label):
            return False
    name = choice.get("target")
    return (name == selected.name == a.target or
            (name in ("○", "林间空地") and selected.name == "林间空地" and a.target == selected.name))


# The prior choice, including any payment, must already have been
# confirmed. These last captions have no alternate outcome. A battle
# caption leads to formation, never to a start command.
_COMMITTED_EVENTS = {
    ("掠夺成性", "争夺", "遭遇一场特殊的战斗"): "选项1 走近金块(我需要纪念品)",
    ("原始娱乐", "应战", "遭遇一场特殊的战斗"): "选项1 直视对方(我与它同样渴望战斗)",
    ("思乡心切", "强行驱赶", "遭遇一场特殊的战斗"): "选项1 赶跑它(我也迷路了！管不了你！)",
    ("湖中仙女", "我不要困在这里！", "遭遇一场艰难的特殊战斗"): "选项1 继续拿出诚意(失去1源石锭)",
}


def _single_result(page, ctx, choices):
    """An already committed event with one known, free completion."""
    if (page.kind != T.PageKind.EVENT or len(choices) != 1 or not page.hud
            or page.payload.confirm_xy or page.payload.maybe_more_below or len(page.payload.options) != 1):
        return None
    a = choices[0]
    o = page.payload.options[0]
    if (a["kind"] != "event_option" or a.get("cost") or o.selected or not o.xy
            or o.index != 1 or o.title != a["target"] or not 80 <= o.xy[1] <= 610):
        return None
    title = page.payload.title
    pond = (title, o.title, o.effect) == ("溯源", "成功了", "进入黑潭")
    committed = _COMMITTED_EVENTS.get((title, o.title, o.effect))
    if not (pond or committed) and (title != "回滚文明" or o.title != "接过藏品" or "血孩子" in o.effect):
        return None
    # No decisions, handovers or unknown frames between commitment and reward.
    for i, d in enumerate(reversed(ctx.state.decisions[-5:]), 1):
        if d.step != ctx.step - i or d.outcome != "ok":
            return None
        if d.page_kind == "trivial" and d.label == "继续 (event_result)" and title in d.reason:
            continue
        if pond or committed:
            prior = next((x for x in ctx.state.decisions[-6:] if x.step == d.step-1), None)
            if (d.page_kind != "event" or d.label != "确认 (✓)" or not prior or prior.outcome != "ok"
                    or prior.page_kind != "event" or not prior.label.startswith("选项")
                    or (pond and "进入黑潭" not in prior.label)
                    or (committed and (prior.label != committed or i == 1))):
                return None
        elif d.page_kind != "exchange" or not re.fullmatch("交出收藏品「.+」换取随机收藏品", d.label):
            return None
        break
    else:
        return None
    from bfpilot import inventory_context
    inventory = inventory_context.build(ctx, page)
    if not (pond or committed):
        offers = inventory.get("offers", [])
        reward = offers[0].get("reward", {}) if len(offers) == 1 else {}
        name = reward.get("name")
        if (not name or reward.get("kind") != "relic" or reward.get("effect_source") != "blackflow.db"
                or not (o.effect in ("获得1件收藏品 ·"+name, "获得1件收藏品 “"+name+"”")
                        or (name.startswith("《") and name.endswith("》") and o.effect == "获得1件收藏品 "+name))):
            return None
    return dict(automatic_result=True, step=ctx.step, run_id=ctx.state.run_id, state=inventory,
                screen=dict(kind="event", hud=clean(page.hud), payload=screen_payload(page)))


def _confirmation(env, page, ctx, choices, previous):
    """Use this process's last decision once. No coordinates, scripts or stale requests survive."""
    if not previous or ctx.step != previous[0]["step"] + 1:
        return None
    from bfpilot import inventory_context, run_memory
    from guide.action_batch import confirmation
    old, selected = previous
    session = getattr(ctx, "llm_session", None)
    if (not session or session["id"] != old["session"]["id"] or session["turns"] != old["session"]["turns"]
            or page.kind not in (T.PageKind.EVENT, T.PageKind.RECRUIT, T.PageKind.SHOP_CONFIRM,
                                 T.PageKind.TICKET_KEEP, T.PageKind.SEED_PLANT, T.PageKind.CARDS,
                                 T.PageKind.SQUAD_PICK)):
        return None
    current = dict(step=ctx.step, run_id=ctx.state.run_id, session=session, choices=choices,
                   pending=clean(ctx.state.pending), feedback=run_memory.summary(ctx.state),
                   screen=dict(kind=page.kind.value, hud=clean(page.hud), payload=screen_payload(page)),
                   state=inventory_context.build(ctx, page))
    return confirmation(old, selected, current)


def _forced_hunt_transition(page, eligible):
    """Only after pursuit is compulsory. Never select a route or start a battle."""
    if len(eligible) != 1 or not eligible[0].action:
        return False
    a = eligible[0].action
    if a.cost or not a.xy:
        return False
    if page.kind == T.PageKind.POPUP and a.kind == T.ActKind.CONFIRM:
        p = page.payload
        return (p.kind == T.PopupKind.NO_ESCAPE and a.target == "无路可逃"
                and p.ok_xy == a.xy and not p.cancel_xy and not p.close_xy
                and "只能进这场特殊战斗" in p.text and a.meta.get("popup") == "no_escape")
    if page.kind == T.PageKind.MAP and a.kind == T.ActKind.GO:
        from bfpilot.policy_nodes import forced_hunt_battle, pending_event_battle
        fight = forced_hunt_battle(page)
        node = page.payload.selected
        return bool(fight and fight == pending_event_battle(page) and node and node.name
                    and fight[0].endswith("·" + node.name) and fight[1] == node.go_xy == a.xy
                    and a.label == f"出发前往 ({fight[0]})" and a.target == "出发前往"
                    and "ark#53" in eligible[0].cites)
    return False


def review(env,page,ctx,proposed):
    from bfpilot import engine, safety
    from guide.decisions import decide,stopped
    previous = getattr(env, "next_confirmation", None)
    env.next_confirmation = None
    scripted = None
    order = offer = None
    requested = False
    first_choice = None
    if proposed.kind!=T.DecisionKind.ACT or not proposed.action:
        return proposed
    kind = proposed.action.kind.value
    if kind=="go":
        board = ctx.state.flags.get("llm_last_map") or {}
        if board.get("run_id")!=ctx.state.run_id or board.get("floor")!=ctx.state.floor or board.get("issues"):
            return engine.stop("缺少这局的已核对路线图，请收起节点面板再规划。",cites=["LLM"])
        selected = getattr(page.payload,"selected",None)
        if not selected or ("作战" in selected.kind_text and not selected.name):
            return engine.stop("已选节点的详情没读清，暂停前往。",cites=["LLM"])
        if not stopped() and _confirmed_move(page, ctx, proposed, board):
            # hop_step already checked the panel, charge, item freshness and battle gates.
            # engine.step still runs safety.vet and verifies arrival on the next observation.
            proposed.reason = "执行已核准的节点选择。" + proposed.reason
            return proposed
    chosen = proposed
    reply = getattr(ctx,"llm_route",None)
    board = getattr(ctx,"llm_map",None)
    from bfpilot import agent_actions
    if reply and getattr(ctx,"agent_detour",None) and kind in ("select_node","open_move_panel"):
        agent_actions.compare_detour(ctx,proposed)
    move_panel = kind=="close_panel" and getattr(page.payload,"move_panel",None) and not ctx.state.pending
    if hasattr(ctx,"agent_menu") or (reply and "flags.bagua_planned" in proposed.memo) or (not reply and (kind in STRATEGIC or move_panel)):
        from bfpilot.decision_options import options
        eligible = []
        menu = agent_actions.alternatives if agent_actions.active(ctx) else options
        for d in menu(page,ctx,proposed):
            if d.kind!=T.DecisionKind.ACT or not d.action:
                continue
            if safety.vet(d,page,ctx,user_choice=env.user_choice,formation_picks=env.formation_picks,
                          new_run=env.new_run,actions_taken=env.invocation_actions).ok:
                eligible.append(d)
        if not eligible:
            return engine.stop("没有通过安全检查的模型选项。",cites=["LLM"])
        if (not reply and agent_actions.active(ctx) and _forced_hunt_transition(page, eligible)
                and not stopped()):
            return eligible[0]
        if page.kind == T.PageKind.LOOT and hasattr(ctx, "agent_menu") and not reply and not stopped():
            quick = agent_actions.free_battle_reward(page, ctx, eligible)
            if quick:
                return quick
        if page.kind == T.PageKind.RECRUIT and not getattr(env, "opening_order", None) and not stopped():
            scroll = agent_actions.empty_recruit_scroll(page, ctx, eligible)
            if scroll:
                return scroll
        choices = []
        for i,d in enumerate(eligible,1):
            a = d.action
            row = dict(id=f"A{i}",kind=a.kind.value,label=a.label,target=a.target,cost=a.cost,
                       reason=d.reason,rules=d.cites)
            if a.meta:
                row["details"] = clean(a.meta)
            if d.pending:
                row["selected_target"] = d.pending.target
                row["terms"] = {k:d.pending.data[k] for k in ("price","hope","promotion","temp","agent_value","dst","mode","want","expect_cost")
                                if k in d.pending.data}
            choices.append(row)
        if (isinstance(page.payload,T.SquadPickPage) and page.payload.variant == "boost_recruit"
                and not page.payload.viewing and not page.payload.skills and not ctx.state.pending
                and not page.payload.scouting):
            readings = _boost_readings(page)
            for row in choices:
                if (row["kind"] == "pick_card" and readings.get("hope") == ctx.state.hope
                        and readings.get("free_boost", []).count(row["target"]) == 1
                        and row.get("details", {}).get("temp") is False and not row["cost"]):
                    row["label"] = "选定并招募 " + row["target"] + "（0希望，消耗本次收藏品增益）"
                    row["details"]["confirm_free_boost"] = True
        tags = [d.action.target for d in eligible if d.action.target]
        if isinstance(page.payload, T.EventPage) and page.payload.title:
            # A confirmation can be labelled only "收下". Keep the event
            # title on the confirm step as well as the initial selection.
            tags.insert(0, page.payload.title)
        topic = {"buy":"商店购买","sell":"零件出售","pick_card":"招募","take":"战斗奖励",
                 "pick_one":"藏品选择","event_option":"不期而遇","avatar":"先行一步",
                 "go":"路径规划 行动力"}.get(kind, proposed.action.label)
        if hasattr(ctx,"agent_menu"):
            topic = {"exchange":"回滚文明 失与得 复原藏品 交换","shop":"商店 买卖 培育 刷新 离店","event":"不期而遇","loot":"战斗奖励",
                     "loot_pick":"藏品 零件选择","hire":"应急雇佣","recruit":"招募 进阶 存券",
                     "forward_step":"先行一步","cards":"开局选择","seed_plant":"培育数量",
                     "squad_pick":"招募 增益","parts_box":"零件箱","tickets":"开局招募券",
                     "special_recruit":"特别招募"}.get(page.kind.value,topic)
        from bfpilot import agent_move
        loading = agent_move.equipment(ctx, choices)
        scripted = loading or _confirmation(env, page, ctx, choices, previous)
        session = getattr(ctx, "llm_session", None)
        from . import opening_batch
        order = getattr(env, "opening_order", None)
        env.opening_order = None
        if session and session.get("mode") == "agent" and getattr(env, "mode", None) == "live" and not stopped():
            if order:
                follow = order.next(ctx, page, choices, scripted)
                if follow:
                    scripted = follow
                else:
                    # An expired order must not fall back to a standalone
                    # confirmation, even when the selected card still matches.
                    if not loading:
                        scripted = None
                    order = None
            elif (not scripted and not reply and env.new_run and session.get("id")
                  and opening_batch.requested_setting(page, ctx, eligible)):
                requested = True
                scripted = choices[0]
            elif not scripted and not reply:
                offer = opening_batch.offer(page, ctx, choices)
                if offer:
                    eligible.append(eligible[next(i for i,c in enumerate(choices)
                        if (c["kind"], c["target"]) == (offer["kind"], offer["target"]))])
                    choices.append(offer)
        else:
            order = None
        result = _single_result(page, ctx, choices) if session and session.get("id") and not scripted else None
        if scripted:
            chosen = eligible[choices.index(scripted)]
            if order and scripted["kind"] == "scroll" and not stopped():
                # No agent wait or spend on this frame. As with the ordinary
                # empty-recruit scroll the next read checks the new roster.
                chosen.script_from = order.start
                env.opening_order = order
                return chosen
            if order and scripted["kind"] in ("pick_card", "choose_card"):
                from . import inventory_context
                first_choice = (dict(opening_from=order.start, step=ctx.step, run_id=ctx.state.run_id,
                    session={"id": session["id"], "turns": session["turns"]},
                    screen=dict(kind=page.kind.value, hud=clean(page.hud), payload=screen_payload(page)),
                    state=inventory_context.build(ctx,page)), scripted)
        elif result:
            chosen = eligible[0]
            scripted = choices[0]
            first_choice = (dict(result, session={"id": session["id"], "turns": session["turns"]}), scripted)
        else:
            data = packet(ctx,page,topic,choices,board,tags)
            reply = ctx.llm_reply = decide(data,session=session)
            ctx.reply_received = time.perf_counter()
            if reply["choice"]=="STOP":
                return engine.stop(reply["why"],cites=["LLM"])
            index = int(reply["choice"][1:])-1
            chosen = eligible[index]
            from guide.action_batch import CONFIRMATIONS
            if (session and session.get("id") and getattr(env, "mode", None) == "live"
                    and choices[index]["kind"] in CONFIRMATIONS
                    and page.kind not in (T.PageKind.TICKET_KEEP, T.PageKind.SEED_PLANT)
                    and not data.get("preview_only") and not data.get("blocking")):
                first_choice = (dict(data, session={"id": session["id"], "turns": session["turns"]}), choices[index])
        kind = chosen.action.kind.value
    if reply or scripted:
        page = movement_baseline(page,chosen.action,ctx.state)
        observation,current = engine.observe_and_classify(env)
        # The inventory overlays the map. A shield icon or a background
        # digit can merge with the HUD. Read again only while the same
        # items, costs and controls are present. The final check includes HUD.
        if page.kind in (T.PageKind.PARTS_BOX, T.PageKind.PART_DETAIL):
            for _ in range(3):
                if (stopped() or page.kind != current.kind
                        or unchanged(page,current,chosen.action)
                        or not unchanged(page,dataclasses.replace(current,hud=page.hud),chosen.action)):
                    break
                observation,current = engine.observe_and_classify(env)
        # A single 6 became E on the event confirmation screen. Retry only
        # omissions and low-confidence clipping. Never accept a changed balance.
        if page.hud and page.kind not in (T.PageKind.PARTS_BOX, T.PageKind.PART_DETAIL):
            for _ in range(4 if isinstance(page.payload,T.MapView) else 2):
                if (stopped() or (kind == "go" and current.hud
                                  and current.hud.life is None and current.hud.ingots == page.hud.ingots)
                        or not _hud_omission(page,current,chosen.action)):
                    break
                observation,current = engine.observe_and_classify(env)
        # A new outline may appear as the shield blinks out. Retry together
        # only in this direction. A newly visible shield needs a new proposal.
        if (page.hud and page.hud.shield is not None and current.hud and current.hud.shield is None
                and _map_signal_gap(page,current,chosen.action) and not stopped()):
            observation,current = engine.observe_and_classify(env)
        # The life digits briefly disappear into the map animation. Resample
        # only if the entire panel, target and other resources still match.
        if kind=="go" and page.hud and page.hud.life is not None and page.hud.life_max is not None:
            missing_hp = dataclasses.replace(page,hud=dataclasses.replace(page.hud,life=None,life_max=None))
            for _ in range(6):
                if stopped() or not unchanged(missing_hp,current,chosen.action):
                    break
                observation,current = engine.observe_and_classify(env)
        # Neighbouring labels occasionally merge into one OCR box. All
        # resources, the current panel and the final full match stay mandatory.
        checked_map = ctx.state.flags.get("llm_last_map") if kind in ("go","set_move_mode") else None
        for _ in range(5 if isinstance(page.payload, T.MapView) else 1):
            if (stopped() or not isinstance(page.payload,T.MapView) or not isinstance(current.payload,T.MapView)
                    or clean(page.hud)!=clean(current.hud)
                    or not same_fields(
                        {k:v for k,v in _panel_snapshot(page.payload.selected).items() if k!="go_xy"},
                        {k:v for k,v in _panel_snapshot(current.payload.selected).items() if k!="go_xy"})
                    or unchanged(page,current,chosen.action,checked_map)
                    or _nearby_preview(page,current,chosen.action,board)
                    or _restored_map_panel(page, current, chosen.action, checked_map, ctx.state.pending)
                    or _flickering_distant_label(page,current,chosen.action,checked_map,ctx.state.pending)):
                break
            # The side panel can cover a distant cell. Require a full map match before moving.
            observation,current = engine.observe_and_classify(env)
        if stopped() or not (unchanged(page,current,chosen.action,checked_map)
                              or _same_civ_card(page,current,chosen.action)
                             or _nearby_preview(page,current,chosen.action,board)
                             or _open_move_only(page,current,chosen.action,board)):
            if env.log and observation:
                env.log.raw(ctx.step,"recheck",observation.see.raw)
            if (not stopped() and page.kind == current.kind == T.PageKind.HIRE
                    and isinstance(page.payload, T.HirePage) and isinstance(current.payload, T.HirePage)
                    and current.payload.keeper and current.payload.keeper == page.payload.keeper
                    and current.payload.left == page.payload.left and clean(page.hud) == clean(current.hud)
                    and chosen.action.kind in (T.ActKind.SCROLL, T.ActKind.LEAVE, T.ActKind.PICK_CARD)):
                key = f"hire_rescan_{ctx.state.floor}_{ctx.state.ap}_{current.payload.left}"
                if ctx.state.counters.get(key,0) < 2:
                    d = engine.wait_decision(1, "雇佣列表的读数有变，取消操作并重新交给模型。", ["R-SH-30"])
                    d.memo["counters."+key] = 1
                    return d
            if (not stopped() and page.kind == current.kind == T.PageKind.SHOP
                    and chosen.action.kind in (T.ActKind.SCROLL, T.ActKind.SHOP_TAB)
                    and page.payload.name and page.payload.name == current.payload.name
                    and page.payload.tab == current.payload.tab
                    and page.hud and clean(page.hud) == clean(current.hud)
                    and page.payload.ingots is not None and page.payload.ingots == current.payload.ingots):
                key = f"shop_reread_{ctx.state.floor}_{page.payload.tab}_{page.payload.ingots}_{chosen.action.target}"
                if ctx.state.counters.get(key, 0) < 2:
                    d = engine.wait_decision(1, "货架两次读取不一致，未点击，重新读取并交给模型。", ["LLM"])
                    d.memo["counters."+key] = 1
                    return d
            if not stopped() and _shifted_battle_loot(page, current, chosen.action):
                key = f"loot_shift_{ctx.state.floor}_{ctx.state.counters.get('battles_done',0)}"
                if ctx.state.counters.get(key, 0) < 2:
                    d = engine.wait_decision(1, "锭奖励已移出，取消旧点击，重新读取战利品交给模型。", ["LLM"])
                    d.memo["counters."+key] = 1
                    return d
            if not stopped() and _map_signal_gap(page,current,chosen.action):
                key = f"map_signal_{ctx.state.floor}_{ctx.state.ap}_{chosen.action.target}"
                if ctx.state.counters.get(key,0) < 2:
                    d = engine.wait_decision(1,"护盾或实托邦轮廓缺读，取消旧点击并按新画面复核。",["H-09"])
                    d.memo["counters."+key] = 1
                    return d
            if not stopped() and (_flickering_distant_label(
                    page, current, chosen.action, checked_map, ctx.state.pending)
                    or _restored_map_panel(page, current, chosen.action, checked_map, ctx.state.pending)):
                key = f"panel_label_{ctx.state.floor}_{ctx.state.ap}_{ctx.state.pending.created_step}"
                if ctx.state.counters.get(key, 0) < 2:
                    d = engine.wait_decision(1, "面板后方地图读数不稳定，取消旧点击并重新核对。", ["H-09"])
                    d.memo["counters."+key] = 1
                    return d
            if not stopped() and recovered_pond_panel(page,current,chosen.action,checked_map):
                key = f"pond_recheck_{ctx.state.flags.get('wonderland_fog_floor')}_{ctx.state.ap}_{chosen.action.target}"
                if ctx.state.counters.get(key,0) < 2:
                    d = engine.wait_decision(1,"黑潭面板后方连线已恢复。取消旧选择，重新提交整帧。",["H-09"])
                    d.memo["counters."+key] = 1
                    return d
            # Never replay a rejected choice. For the non-destructive
            # preview only, ask the same Agent again from the newer state.
            if (not stopped() and page.kind == current.kind == T.PageKind.PARTS_BOX
                    and chosen.action.kind == T.ActKind.DISCARD_SELECT
                    and page.payload.must_discard and current.payload.must_discard
                    and [s.name for s in page.payload.slots] == [s.name for s in current.payload.slots]
                    and current.payload.count and current.payload.cap
                    and current.payload.count > current.payload.cap):
                key = f"preview_rescan_{ctx.state.floor}_{current.payload.count}_{ctx.state.ap}"
                if ctx.state.counters.get(key,0) < 2:
                    d = engine.wait_decision(1,"容量或读数发生变化。未点选零件，重新读取后交给模型。",["H-11"])
                    d.memo["counters."+key] = 1
                    return d
            if (page.kind == current.kind == T.PageKind.CARDS
                    and page.payload.step == current.payload.step == "选择分队"
                    and chosen.action.kind == T.ActKind.CHOOSE_CARD and not chosen.action.cost
                    and page.signature == current.signature and clean(page.hud) == clean(current.hud)
                    and not current.payload.selected
                    and sum(o.name == chosen.action.target for o in current.payload.options) == 1):
                key = f"squad_card_settle_{ctx.state.run_id}"
                if not ctx.state.counters.get(key):
                    d = engine.wait_decision(1, "分队卡滑动尚未稳定，未点选，重新核对卡面", ["H-07"])
                    d.memo["counters."+key] = 1
                    return d
            return engine.stop("模型答复期间画面、目标或资源变化，已取消这一步。",cites=["LLM"])
        if requested:
            chosen.reason = "已核对本局指定的开局设置。" + chosen.reason
        elif scripted and order:
            chosen.script_from = order.start
            chosen.reason = f"执行第{order.start}步选定的开局方案。" + chosen.reason
            env.next_confirmation = first_choice
            if order.phase != "done":
                env.opening_order = order
        elif scripted and scripted["kind"] == "set_move_mode":
            chosen.script_from = ctx.move_order["step"]
            chosen.reason = "按本次落点装载已核实余次的移动方式。" + chosen.reason
        elif reply and reply.get("script_from"):
            if chosen.action.kind != T.ActKind.SELECT_NODE:
                return engine.stop("装载后原落点不再唯一，已取消这一步。",cites=["LLM"])
            chosen.script_from = reply["script_from"]
        elif scripted and first_choice:
            chosen.reason = "已核实本次事件的唯一免费结果。" + chosen.reason
            env.next_confirmation = first_choice
        elif scripted:
            chosen.script_from = previous[0]["step"]
            chosen.reason = f"脚本复核第{chosen.script_from}步的目标和费用，执行确认。" + chosen.reason
        else:
            chosen.reason = f"模型 {reply['choice']} · {reply['why']} [{reply['cite']}]。"+chosen.reason
            env.next_confirmation = first_choice
            if (offer and offer["id"] == reply["choice"] and not data.get("preview_only")
                    and not data.get("blocking")):
                env.opening_order = opening_batch.Order(ctx.state.run_id, session["id"], session["turns"],
                    ctx.step, "combo" if offer["kind"] == "scroll" else "card_confirm")
        if board:
            chosen.memo["flags.llm_last_map"] = board
    return chosen

"""Build answers from specific source passages, local mechanics and a bounded evidence packet."""
import json
import re
import sqlite3
from contextlib import closing
from .search import ROOT, GAME, PILOT, source, prepare, search, norm, terms, NOISE

CIV = ROOT/"knowledge/文明开化_分阶段运营_金乌为主.md"
GENERAL = ROOT/"knowledge/integrated/01_总纲与运营.md"
OPS = PILOT/"bfpilot/policy_ops.py"
SHOP = PILOT/"bfpilot/policy_shop.py"
SYS = PILOT/"bfpilot/recruit_systems.py"


def squads():
    with closing(sqlite3.connect(GAME.as_uri()+"?mode=ro",uri=True)) as game:
        return [x[0] for x in game.execute("select distinct name from rc_squads order by name")]


def context_for(q, options):
    ctx = {}
    s = str(options.get("squad") or "")
    names = [name for name in squads() if name.removesuffix("分队") in q]
    if not s and len(names)==1:
        s = names[0]
    if s:
        s = s if s.endswith("分队") else s+"分队"
        if s not in squads():
            raise ValueError("没有这个分队，请检查名称。")
        ctx["squad"]=s
    for key,limit in [("floor",7),("cash",9999),("price",9999),("moves",99)]:
        val = options.get(key)
        if val not in (None,""):
            if type(val) is not int or not (1 if key=="floor" else 0)<=val<=limit:
                raise ValueError("请检查楼层、锭数或移动次数。")
            ctx[key]=val
    floors = re.findall(r"([一二三四五六七])层",q)
    if "floor" not in ctx and len(set(floors))==1:
        ctx["floor"]="一二三四五六七".index(floors[0])+1
    for key,rx in [("cash",r"(?:手上|身上|有|剩|带|拿着)\s*(\d{1,4})锭"),
                   ("price",r"(?:买|花|卖价|售价|价格|要价)\s*(\d{1,4})锭"),
                   ("moves",r"(?:移动|走了?|跳)\s*(\d{1,2})\s*次")]:
        m=re.search(rx,q)
        if m:
            ctx.setdefault(key,int(m[1]))
    price=re.search(r"(\d{1,4})锭的(?:藏品|商品|零件|典训)",q)
    if price:
        ctx.setdefault("price",int(price[1]))
    if options.get("ending"):
        if options["ending"] not in ("I","II","III","IV"):
            raise ValueError("请选择结局 I 至 IV。")
        ctx["ending"]=options["ending"]
    for key in ("operators","parts","relics"):
        items=options.get(key)
        if not items:
            continue
        if not isinstance(items,list) or len(items)>80 or any(not isinstance(x,str) or not 1<=len(x)<=42 for x in items):
            raise ValueError("请按名称逐个填写干员、零件和藏品。")
        ctx[key]=items
    return ctx


def anchor(file, needle, title, length=1):
    if isinstance(file,str):
        file=PILOT/"bfpilot"/file
    lines=file.read_text(encoding="utf-8-sig").splitlines()
    for i,line in enumerate(lines):
        if needle in line:
            end=min(len(lines),i+length)
            kind={".py":"脚本",".md":"攻略",".json":"配置"}[file.suffix]
            return source(file.relative_to(ROOT).as_posix(), kind, title,file.name,i+1,end,
                          "\n".join(lines[i:end]),[needle],limit=1800)
    return None


def note(video, needle, title):
    for file in sorted((ROOT/"knowledge/sources").glob(video+"*.md")):
        if file.name.endswith("_决策条件.md"):
            continue
        hit=anchor(file,needle,title)
        if hit:
            return hit


def _matches_chapter_floor(floor, section, line):
    """Scope only a heading or a leading label, never an incidental mention."""
    if not floor:
        return True
    for label in (line, section):
        match = re.match(r"^(?:\d+[.、]\s*)?[-\s*]*(?:第)?([一二三四五六七])层(以后|及以后|后|以上)?", label)
        if match:
            level = "一二三四五六七".index(match[1]) + 1
            return floor >= level if match[2] else floor == level
    return True


def named_dlc1_note(q, revision=None, floor=None, squad=None):
    """An explicit video ID takes precedence over creator and current squad."""
    q = norm(q)
    trade = bool(re.search(r"多边(?:贸易)?|商店队|均藏\s*200", q))
    if not trade and not re.search(r"文明(?:开化)?|DLC1", q, re.I):
        trade = (squad or "").removesuffix("分队") == "多边贸易"
    sources = (
        ("BV1iVxw6aEgX", "抱小老虎的伯爵", r"抱小老虎的伯爵|伯爵", "按满级文明开化、N16 四结局的条件理解。"),
        ("BV1fhSczyECc", "天离beta", r"天离(?:beta)?", "这是 DLC1 的运营分析，胜率算例不能当作实际概率。"),
        ("BV1zVse6ZE4Z", "凉笙づ", r"凉笙づ?", "按 DLC1 文明开化的资源和实托邦条件判断。"),
        ("BV1VA8a6xE93", "凉笙づ", r"凉笙づ?", "原片为 DLC0 多边贸易。按本局分队等级、背包、可见地图和实际标价重算。"),
        ("BV1xhHu6bEy3", "金乌", r"(?<!襁褓)金乌_*", "按文明开化的双盘示例理解，只采用与本局结局相符的部分。"),
        ("BV1nHYc6XEFF", "awsdf9", r"awsdf9", "原例为多边贸易，其他分队不能套用卖三件的额外收入。"),
    )
    matches = [r for r in sources if r[0].lower() in q]
    if not matches:
        matches = [r for r in sources if re.search(r[2], q)
                   and (r[1] != "凉笙づ" or (r[0] == "BV1VA8a6xE93") == trade)]
    if [m[0] for m in matches] == [sources[0][0], sources[1][0]] and "追猎" in q and "二层" in q:
        return ("二层追猎的两种取舍",
                "伯爵倾向让满级文明开化追猎，提高下层实托邦出现的机会。[1] "
                "天离还要算自然出邦、打不赢追猎或清不掉理想源的风险。[2]",
                "先检查留队战力和结局必经点。地质调查没有文明开化的清理奖励。",
                [note(matches[0][0], "**追猎条件**", matches[0][1]),
                 note(matches[1][0], "**二层追猎**", matches[1][1])])
    if len(matches) != 1:
        return None
    bv, author, alias, scope = matches[0]
    query = re.sub(alias+"|"+bv.lower(), " ", q)
    query = re.sub(r"(?:文明开化|多边(?:贸易)?)(?:分队)?|商店队|均藏\s*200\+?|dlc[01]|"
                   r"黑流树海|视频|攻略|作者|提到|认为|建议|怎么说", " ", query)
    # Keep e.g. 二层黄店 separate so 层黄 cannot match incidental prose.
    query = re.sub(r"([一二三四五六七])[层楼]", r" \1层 ", query)
    query = re.sub(r"选路|路线规划|走法|怎么走|如何走|走哪条路", " 路线 ", query)
    finding = bool(re.search(r"(?:找|搜|探|定位)(?:到)?(?:黄店|绿店|商店|店)|(?:黄店|绿店|商店).{0,4}(?:找|搜|探|定位)", query))
    # "黄店怎么买" requests buying advice, whereas "黄店怎么找" asks
    # about scouting. Never let the common shop label switch those intents.
    purchase = re.compile(r"(?:怎么|如何|优先|先|应该)?买(?:什么|哪个|哪些|啥)|(?:怎么|如何)买|购买(?:顺序|优先级)")
    buying = bool(purchase.search(query))
    if buying:
        query = purchase.sub(" 购买顺序 ", query)
    if finding:
        query = re.sub(r"(?:找|搜|探|定位)(?:到)?(?=黄店|绿店|商店)", " ", query)
    tokens = set(terms(NOISE.sub(" ", query.replace("店的", "店 ")))) - {"说的", "他的", "说过", "对于", "的看", "看法"}
    if not tokens:
        return None
    best, ref = 0, None
    from .video_rules import MOMENTS, passages
    floors = {x for x in tokens if re.fullmatch("[一二三四五六七]层", x)}
    if not floor and len(floors) == 1:
        floor = "一二三四五六七".index(next(iter(floors))[0])+1
    topic = tokens - floors
    general = bool(topic) and topic <= MOMENTS
    shops = topic & {"黄店", "绿店"}
    general_buy = buying and bool(shops) and topic <= shops | set(terms("购买顺序"))
    phrases = [s for s in re.split(r"的|\s+", query) if len(s) >= 4]
    for path in (ROOT/"knowledge/sources").glob(bv+"_*.md"):
        if path.name.endswith("_决策条件.md"):
            continue
        section = ""
        for i, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
            if line.startswith("#"):
                section = line.lstrip("# ")
                continue
            if not line or line.lstrip().startswith("|") or "https://" in line:
                continue
            if not _matches_chapter_floor(floor, section, line):
                continue
            content = norm(line)
            hits = {t for t in tokens if t in content}
            if not hits - {"一层","二层","三层","四层","五层","六层","结局","分队"}:
                continue
            if len(hits) < .35 * len(tokens):
                continue
            score = len(hits)*3 + sum(t in norm(section) for t in tokens)
            if any(phrase in content for phrase in phrases):
                score += 5
            if general_buy and re.search(r"可买|买入|购买|先买", content):
                score += 6
            if finding and "定位" in content:
                score += 3
            if "概率" in tokens and "概率" in content:
                score += 2
            if score > best:
                best = score
                ref = source(path.relative_to(ROOT).as_posix(), "笔记", author, section,
                             i, i, line, limit=1200)
    for item in passages(revision):
        if not item.file.startswith(bv+"_") or floor and floor not in item.floors:
            continue
        text = norm(item.text)
        words = text + " " + norm(" ".join(item.triggers))
        hits = {t for t in topic if t in words}
        phases = topic.intersection(item.moments)
        matched = hits | phases
        # A floor + phase alone may ask for the general strategy. With a
        # named object the phase cannot stand in for the subject of the query.
        if finding and "路线" not in item.moments:
            continue
        if general_buy and not phases & shops:
            continue
        if not matched or (not general and not general_buy and not (hits - MOMENTS)):
            continue
        if not general_buy and len(matched | floors) < .35 * len(tokens):
            continue
        names = sum(norm(term) in query or any(norm(term).endswith(t) for t in hits if len(t) >= 2) for term in item.triggers)
        score = (len(matched | floors)*4 + bool(item.squad) + int(len(item.floors) == 1)
                 + min(2, names)*2 + min(3, sum(t in text for t in hits)) + 1)
        if general_buy:
            score += 3 * (not item.triggers) + 2 * ("选物" in item.moments)
            if "购买顺序" in text:
                score += 4
            if re.search("买|卖价|进货|自然物", text):
                score += 2
        if general:
            # The exact floor and an explicit mention beat inventory advice
            # tagged for every shop from floor two to the final battle.
            score += 5 * bool(phases and not finding) + 3 * (not item.triggers)
            if floor and len(item.floors) == 1:
                score += 2
                if hits & {"黄店", "绿店"} and "路线" in item.moments:
                    score += 6
        if finding and re.search("候选|搜店|搜黄店|定位|搜索范围", text):
            score += 6
            if "定位" in text and "候选" in text:
                score += 5
        if score > best:
            best, ref = score, item.reference()
    if ref:
        return author+" · "+ref["section"], ref["excerpt"].removeprefix("- ")+" [1]", scope, [ref]
    return None


def tip(q,c):
    """Each lead has an explicit scope. Omit it if its anchors disappear after a guide update."""
    squad=c.get("squad","")
    f=c.get("floor")
    civ="文明开化" in squad
    trade="多边贸易" in squad
    if "贫瘠行军" in q and ("黑潭" in q or f == 7):
        return ("黑潭紧急贫瘠行军先核实80藏",
                "当前未确认至少80件藏品时，黑潭紧急贫瘠行军不纳入选路。精二塔露拉也不能放宽。普通版和主图单独判断。[1]",
                "达到门槛后再看阻挡、对空、治疗和敌人强化，比较先进店和绕行的代价。[2]",
                [anchor("policy_nodes.py","def _pond_march_gate(", "玩家指定的黑潭紧急关限制",10),
                 anchor(ROOT/"knowledge/integrated/文明开化二结局藏品复盘.md","**黑潭最后两步**","最后两步如何取舍",1)])
    if re.search("节点预测|预测节点|路标预测|lubiao", q, re.I):
        return ("看三至五层当前地图的预测和可探视野",
                "先看 map.forecast.cells，再按 probes 的动作编号比较能揭开的格子。生成距离从出生点算，走路按当前位置和连线算。权重只用于比较候选。[1]",
                "先算没猜中时能否转向和出层。当前地图变化就重新读，剩余零件和实际步数按新图核对。[2]",
                [anchor(ROOT/"knowledge/integrated/文明开化二结局藏品复盘.md","## 三至五层怎么用路标预测","节点预测与实测",9),
                 anchor(ROOT/"guide/agent_view.py","def forecast_probes(", "可用首步与探图范围",16)])
    if "谒日之祈" in q and re.search("哪|拿|钱|锭|买|多少|获取|代价|费用|价格",q):
        return ("谒日之祈要花 10 锭",
                "先通关任意结局一次。在一层或二层的险路尽头，选第四项「帮助倒下的探险家同伴」。险路小径没有这个选项。[1]",
                "四结局路线还没拿到它时，算一算走到尽头还有几次移动。带着生逝要另留路费。[2]",
                [anchor(ROOT/"knowledge/integrated/06_结局与机制.md","帮助倒下的探险家同伴", "四结局 · 旧日重燃"),
                 anchor(SHOP,"def _prayer_travel_cost(","谒日之祈的路费",17)])
    if (f in (1,None) and ("出店" in q or (re.search("商店|绿店|锭",q) and
            re.search("留|底线|保底|预留|买|20锭",q))) and "板藤" not in q and "生逝" not in q):
        cash, price=c.get("cash"),c.get("price")
        if trade:
            return ("多边贸易一层要先看「鳍」",
                "点亮「鳍」时，分队配置把最低余额改成 10 锭，20 锭是储蓄目标。没点亮或还没确认时，通用配置给多边贸易留 5 锭。[1][2][3]",
                "若走四结局且还没拿谒日之祈，另算这笔钱和路费，按较高的底线留钱。[4]",
                [anchor("profiles.py","def profile_for(", "「鳍」决定用哪套配置",17),
                 anchor(PILOT/"specs/squad_profile_多边贸易.json",'"thresholds.floor1_exit_cash_multitrade": 10',"多边贸易的底线和目标",2),
                 anchor(PILOT/"policy_data.json",'"floor1_exit_cash_multitrade": 5',"通用配置中的分队例外"),
                 anchor(SHOP,"def _reserve_hard(", "结局预留的处理",22)])
        if civ or not squad:
            detail="金乌建议带至少 20 锭进二层，留给黄店和结局。他打二、四结局时可以提款补足。[1] 助手按不提款的打法，文明开化走一结局也会提前留这笔钱。[2]"
            calc="如果你玩的是多边贸易，还要看「鳍」有没有点亮。换分队再查，底线会变。[3]"
            if civ and cash is not None and price is not None:
                rest=cash-price
                calc=(f"你有 {cash} 锭，这件要 {price} 锭，" + (f"还差 {-rest} 锭。" if rest<0 else
                    f"买完剩 {rest} 锭。" + ("低于 20 锭，先跳过。[2]" if rest<20 else
                    "过了留钱这一关。还要看本层已经花了多少、这件能不能补上队伍短板。[2]")))
            return ("文明开化一层，先留够二层的钱" if civ else "20 锭这条要看分队",detail,calc,
                    [note("BV1xhHu6bEy3","保证至少有 20 块","金乌 · 文明开化运营教学 · 2:25–2:32"),
                     anchor(SHOP,"def _reserve_hard(", "一层离店时，助手为什么会少买",20),
                     anchor("profiles.py","def profile_for(", "多边贸易的配置条件",16)])
    if "小八界" in q and re.search("四节点|洞|消耗螺旋|橙雾|稳定",q):
        return ("四节点橙洞，把小八界留到最后 1 点行动力",
          "先走能直接到的节点。只剩一个没点亮的诡秘，走路又够不到时，先核对小八界的所有可能落点。它免步但落点随机，跳完重读地图和行动力。[1][2]",
          "要先认全四个节点、确认落点和回程。外层路线还要用它，或者跳过去不比步行赚，就留着。三层、四结局前两层尚缺谒日之祈等情况也有限制。[2]",
          [note("BV1VA8a6xE93","稳定的一步","凉笙づ · 消耗螺旋里的落点"),
           anchor("cave_bagua.py","Release (all must hold", "实际启用条件",13)])
    if "板藤" in q and re.search("最后|卖|腾|估价|战前|战后",q):
        return ("最后一株板藤，先对比最近两场的估价",
            "多边贸易到了四层绿店，箱里只剩 0 或 1 格时，才考虑用这条规则腾位置。最近两场都要在三、四层，每场原有自然物净增至少 39，而且都得超过板藤自己的涨幅。[1]",
            "两场得连得上，库存也要对得上。新捡的零件不算增长，浪花随机涨价也不算。缺一份记录，就不能凭这条规则判断该卖。[1][2]",
            [anchor("plank_appraisal.py",'def sale_reason(', "卖最后一株板藤的门槛",17),
             anchor("plank_appraisal.py","def measured(", "怎么排除新掉落和随机涨价",14)])
    if "生逝" in q:
        n=c.get("moves")
        cash=c.get("cash")
        copies=max(1,c.get("parts",[]).count("生逝"))
        math="比如只带一件，手上至少 3 锭，移动 3 次就花 3 锭，估价加 9。卖掉前这笔估价不能拿来买东西。[1]"
        if n is not None:
            paid=min(copies*n,cash) if cash is not None else copies*n
            math=(f"按 {copies} 件、移动 {n} 次算，" + ("假设钱够，" if cash is None else "途中没有别的收支，") +
                  f"共扣 {paid} 锭，估价合计加 {paid*3}。" + (f"手上还剩 {cash-paid} 锭。" if cash is not None else "")+"[1]")
        return ("生逝看移动次数，每扣 1 锭就加 3 估价",
          "规划器按一次移动结算一次。一次跨几格都只算一次，用零件跳过去也算。没钱扣的那次不加估价，别把结局要花的钱也算进收益。[1]",math,
          [anchor("route.py","class GrowthBudget:", "路线搜索怎样扣锭和计算估价",22)])
    if ("先行一步" in q or "未涉足之树" in q) and not re.search("源头|三结局|信标",q) and c.get("ending")!="III":
        return ("先行一步，先看谁还能精二",
          "机械师已经精二就跳过他。主力能留场时，优先看其他能晋升的精一六星，再检查零件箱有没有空位。[1]",
          "如果要派走的是唯一能出战的六星，先用现有移动件算一条避开战斗的路。不能确认能走到出口，就把他留在队里。[2]",
          [anchor(OPS,'other6 = best_e1_six_star(ctx, exclude=tuple(MAIN_CARRIES)', "先行一步的候选顺序",35),
           anchor("no_six_guard.py","def forward_send_block(", "派出最后一个六星前的检查",15)])
    if ("诺威尔" in q and re.search("典训|电讯",q)) or re.search("医者[-·]?新?典训", q):
        return ("医者-新典训优先给诺威尔",
          "诺威尔在正式队伍里、还没精二、也没有外出时，商店和奖励里的医者-新典训都排在一般通用藏品前面。预算够就优先拿给她，即使队里还有六星医疗。她能免费进阶，此后每次治疗还会给目标回复 2 点技力。[1][2]",
          "任何体系都能招诺威尔。一、二层可以先补主力，三层起优先招她。[3]",
          [anchor(OPS,"def training_priority(", "医者典训的可选对象和分配顺序",30),
           anchor(SHOP,"def _dianxun_score(", "商店与奖励中的医者典训优先级",9),
           anchor(SYS,"LATE_FLOOR =", "中后期的招募偏好",17)])
    if re.search("典训|电讯", q):
        return ("新典训先核对受益人",
          "优先同职业可进阶的六星和指定特殊五星。医者-新典训优先给诺威尔。只有四星卡达时跳过断杖-新典训。[1]",
          "已精二、外出和单场雇佣不算。没核实受益人就留钱，别为了眼前多一件藏品压缩下层预算。[1][2]",
          [anchor(OPS,"def preferred_training_targets(", "典训的职业和进阶条件",15),
           anchor(SHOP,"def _dianxun_score(", "核对生效人数与购买价值",26)])
    if re.search("诺威尔|诺维尔|乌啾|五星医疗|五九|塔露拉|冻河",q) and re.search("招|抓|体系|医疗|层|优先|几时|什么时候",q):
        return ("五星医疗先诺威尔，后乌啾" if re.search("诺威尔|诺维尔|乌啾|五九|五星医疗",q) else "三层起顺路招塔露拉和冻河",
            "任何体系选五星医疗时先看诺威尔，其次乌啾，再看其他五星医疗。一、二层先补主力。三层起可以顺路招塔露拉和冻河，无需精二主力。指定塔露拉开局时照常选她。优先拿藏，不为招人绕路或刷店。[1][2]",
            "遇到免费临时招募，先看临时人选。要花希望时，核对卡面费用和留给主力精二的希望。[3][4]",
            [anchor(SYS,"LATE_FLOOR =", "中后期的招募偏好",17),
             anchor(SYS,"def named_pick(", "三人的可选卡与翻页检查",25),
             anchor(OPS,"def choose_recruit(", "免费临时招募的顺序",15),
             anchor(OPS,"# R-R-01 ②: keep hope", "主力精二的希望预留",14)])
    if "临时招募" in q:
        return ("先找带「临时」标记的免费人选",
            "开局以后，优先看队里还没有、花费 0 希望的临时干员。临时人选有好几位时，三层起先看塔露拉、冻河和诺威尔，同档再比星级和等级。[1][2]",
            "普通免费四星也可能显示 0 希望。没有「临时」标记，不能只凭费用判断。[1]",
            [anchor(OPS,"def preferred_temporary(", "临时招募与翻页检查",17),
             anchor(SYS,"LATE_FLOOR =", "中后期的招募偏好",17)])
    if ("莫菲丝" in q or "术师" in q) and re.search("招|抓|优先|券|术师",q):
        return ("术师券先看莫菲丝",
           "开局以后，助手先检查所选体系的核心，再把莫菲丝当作术师首选。已经精二、希望不够或受益对象有限制，都可能改变选择。[1]",
           "曾经有一局明明有 14 希望，助手却存了券。复盘发现受益名单漏了她。现在「老妈的鼓励」会认可莫菲丝。[2][3]",
           [anchor(SYS,"def core_pick(", "术师券的首选顺序",30),
            anchor(OPS,'if rel == "老妈的鼓励" and same_op', "受益名单的例外",2),
            anchor(ROOT/"knowledge/多边贸易一结局_2026-12-04_藏品复盘.md","有 14 希望","一次漏招的复盘")])
    if ("黄店" in q or "居民" in q or "不期" in q) and f==2 and civ:
        return ("文明开化二层，找黄店之前先看居民",
           "先看实托邦和居民据点。北城的找店办法是先看哪几个诡秘被居民占了，把它们从商店候选里划掉。上一层留下的移动件这时就用得上。[1][2]",
           "金乌在二层会避开不期而遇。先确认出口，别为了多打一个小居民把回程堵死。[2][3]",
           [anchor(CIV,"二层除了邦以外最重要", "金乌 · 二层居民据点"),
            anchor(CIV,"北城技巧","北城 · 怎么缩小黄店范围"),
            anchor(CIV,"二层是绝对绝对不会走的","二层为什么绕开不期")])
    if "黄店" in q and f==2 and trade and re.search("买|顺序|拿|换",q):
        return ("多边贸易二层，先种完再买",
           "凉笙づ会先种完手里的种子。货架上有种子先买，弹簧、小八界能多走有收益的节点时也优先。长期养的自然物先看回声玉米和苔藓。[1]",
           "如果这层用不上移动件，别只因为它免费移动就买。看剩余箱位，再决定要不要带血蕈或雾滚草去三层卖。[1]",
           [note("BV1VA8a6xE93","二层黄店购买顺序","凉笙づ · 二层黄店")])
    if "回声玉米" in q and re.search("招|估价|涨|成长|券",q):
        return ("玉米和券一起掉，先拿玉米",
          "每招一名干员，每根回声玉米就加 3 估价。先拿玉米再开券，这次招募也能算进去。[1]",
          "进阶不算新招募。如果已经有 3 根玉米，招一人合计加 9 估价。[1]",
          [anchor(GENERAL,"应急助力临时招募也算","回声玉米的成长条件")])
    if re.search("刷图|刷关|理智药|吃药|碎石",q) and not re.search("肉鸽|集成战略",q):
        return ("刷关预设只用现有理智",
            "用 farm 指定关卡和次数。默认不吃理智药、过期药，也不碎石。先加 --dry-run 验证配置，不会开打。[1]",
            "需要先解锁代理。预演通过只能说明配置能读，完成次数还得看实际结算。[1]",
            [anchor(ROOT/"rhodes.py",'if cmd == "farm":',"刷图参数与预演",13)])
    return None


def packet(question,context,title,answer,reason,refs,mode):
    instructions=(ROOT/"guide/prompts"/(mode+".md")).read_text(encoding="utf8").strip()
    evidence=[]
    for i,r in enumerate(refs,1):
        at=r["path"]+(f'#L{r["first"]}-L{r["last"]}' if r["first"] else "")
        evidence.append({"id":i,"type":r["kind"],"source":at,"section":r["section"],
                         "passage":r["excerpt"]})
    return instructions+"\n\n"+json.dumps({"question":question,"situation":context,
        "local_reading":[title,answer,reason],"evidence":evidence},ensure_ascii=False,indent=2)


def ask(question, **options):
    if not isinstance(question,str) or not 1 <= len(question.strip()) <= 260:
        raise ValueError("问题请写在 1 到 260 个字之间。")
    question=question.strip()
    q=norm(question)
    ctx=context_for(q,options)
    info=prepare()
    candidates=search(q,ctx,8)
    primary=named_dlc1_note(q, info.get("text_version", info["version"]), ctx.get("floor"), ctx.get("squad")) or tip(q,ctx)
    mode="advice"
    if re.search("路线|走法|怎么走|行动力|走哪|追猎|规划|绕路|出口",q):
        mode="route"
    elif re.search("模拟器|连接|日常|工作流|刷图|理智药|吃药|碎石|maa|mcp|adb",q):
        mode="operations"
    refs=[]
    if primary and all(primary[3]):
        title,answer,reason,refs=primary
        status="advice"
    elif candidates and candidates[0]["kind"]=="数据" and norm(candidates[0]["title"]) in q:
        first=candidates[0]
        title=first["title"]+"的效果"
        answer=first["excerpt"].partition("　")[2]+" [1]"
        reason="同一分队的不同等级可能有不同效果，请对照游戏里已解锁的那一档。" if title.startswith(tuple(squads())) else ""
        status="fact"
    elif candidates:
        first=candidates[0]
        title="找到几段相关记录，先看适用条件"
        answer="以下是本地资料中的原文。要结合队伍和本局资源判断，可以把问题和出处一起交给 Agent。"
        reason=""
        status="passages"
    else:
        title="暂时没有能回答这个问题的资料"
        answer="试试游戏里显示的关卡名、藏品名或零件名。问路线时，最好带上分队和楼层。"
        reason=""
        status="insufficient"
    for r in candidates:
        if len(refs)>=5:
            break
        if not any(x["path"]==r["path"] and x["first"]<=r["last"] and x["last"]>=r["first"] for x in refs):
            refs.append(r)
    return dict(question=question,context=ctx,status=status,title=title,answer=answer,reason=reason,
                sources=refs,mode=mode,revision=info["version"],
                prompt=packet(question,ctx,title,answer,reason,refs,mode))


def saved_options():
    path=PILOT/"state/run_state.json"
    if not path.is_file():
        raise ValueError("本机没有可用的黑流存档。")
    state=json.loads(path.read_text(encoding="utf-8-sig"))
    if not state.get("run_id") or state.get("ended"):
        raise ValueError("存档已结束或缺少局号，不能作为本局参考。")
    return dict(squad=state.get("squad_name"),floor=state.get("floor"),ending=state.get("target_ending"),
                cash=state.get("ingots"),relics=state.get("relics"),
                operators=[x["name"]+(":2" if x.get("promoted") else "") for x in state.get("squad",[])
                           if not x.get("away") and x.get("name")],
                parts=[x["name"] for x in state.get("parts",[]) if x.get("name")])


def videos(query,limit=20):
    import sqlite3
    from contextlib import closing
    from . import catalog
    from .search import DB
    prepare()
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True)) as db:
        return catalog.lookup(db,query,limit)


def run_cli(args):
    if args.command=="videos":
        rows=videos(args.query,args.limit)
        if args.json:
            print(json.dumps(rows,ensure_ascii=False))
        for v in ([] if args.json else rows):
            print(v["bv"],v["author"],v["title"],v["coverage"],v["url"])
        return
    if args.command=="library":
        from .webapp import serve
        return serve(args.port,not args.no_open,args.model,args.model_port)
    if args.command=="index":
        print(json.dumps(prepare(args.rebuild),ensure_ascii=False,indent=2))
        return
    ctx=saved_options() if args.saved else {}
    options=vars(args)
    ctx.update({k:options[k] for k in ("squad","ending","floor","price","cash","moves","parts","operators","relics")
                if options.get(k) is not None})
    from .model import explain
    result=explain(ask(args.question,**ctx),args.model,args.model_port)
    if args.json:
        print(json.dumps(result,ensure_ascii=False))
    elif args.prompt:
        print(result["prompt"])
    else:
        if args.saved:
            print("沿用本机存档。没有读取游戏画面，请确认仍是这局。")
        print(result["title"])
        print(result["answer"])
        if result["reason"]:
            print(result["reason"])
        for i,r in enumerate(result["sources"],1):
            at=r["path"]+(f':{r["first"]}' if r["first"] else " / "+r["section"])
            print(f'[{i}] {r["kind"]} · {r["title"]}  {at}')
            if result["status"]=="passages":
                print(r["excerpt"])


def register(sub):
    vid=sub.add_parser("videos",help="按 BV 号、作者或主题查视频笔记")
    vid.add_argument("query",nargs="?",default="")
    vid.add_argument("--limit",type=int,default=20)
    vid.add_argument("--json",action="store_true")
    p=sub.add_parser("ask",help="查攻略、解释脚本的选择，附原文和出处")
    p.add_argument("question")
    p.add_argument("--squad")
    p.add_argument("--ending",choices=["I","II","III","IV"])
    p.add_argument("--saved",action="store_true")
    for k in ("floor","cash","price","moves"):
        p.add_argument("--"+k,type=int)
    for k in ("operator","part","relic"):
        p.add_argument("--"+k,action="append",dest=k+"s")
    out=p.add_mutually_exclusive_group()
    for k in ("json","prompt"):
        out.add_argument("--"+k,action="store_true")
    sub.add_parser("index",help="查看或重建本机索引").add_argument("--rebuild",action="store_true")
    web=sub.add_parser("library",help="在浏览器里查攻略、推演路线")
    web.add_argument("--port",type=int,default=0)
    web.add_argument("--no-open",action="store_true")
    for parser in (web,p):
        parser.add_argument("--model")
        parser.add_argument("--model-port",default=11434,type=int)

"""Parsers for the ark battle readouts (`see` and `cards` text output), stdlib only.

Grammar is documented in SPEC (see the bottom of this file / the battlerec report).  Verified against the
offline replays in fixtures/seq_*.txt:  python -I grammar.py  (prints coverage + any unparsed battle line).

`see`  : lines "# scene=<scene> ..." then "# info: <line>" ... then raw OCR rows "text@x,y  text@x,y".
`cards`: lines "# <line>" with the SAME bodies as the see info lines 部署栏 / 场上单位 / 技能可开 / 编队里不在部署栏的
         (no HUD, no scene, no 选中干员, no enemies).  "# 部署栏: 没有卡片" when nothing at all was found.
"""
import re

ROLES = "术师|召唤物|医疗|先锋|狙击|特种|辅助|重装|近卫|Caster|Drone|Medic|Pioneer|Sniper|Special|Support|Tank|Warrior|\\?"

RX = {
    "scene": re.compile(r"^# scene=(?P<scene>\w+)"),
    "total": re.compile(r"^# total (?P<ms>\d+)ms"),
    # HUD (see only).  Every field is optional (OCR misses); order is fixed.
    "hud": re.compile(r"^(?=\S)(?:击杀=(?P<kills>\d+)/(?P<target>\d+))?\s*(?:生命=(?P<life>\d+))?\s*(?:费用=(?P<cost>\d+))?\s*"
                      r"(?:剩余可放置=(?P<left>\d+))?\s*(?:倍速=(?P<speed>[12]X))?$"),
    "paused": re.compile(r"^战斗暂停中\(PAUSE\)$"),
    "bar": re.compile(r"^部署栏\(左→右 (?P<n>\d+)张\): (?P<items>.*)$"),
    "bar_item": re.compile(r"^(?P<name>[^\[\]|]+?)\[(?P<role>" + ROLES + r")(?: (?P<cost>\d+)费)?(?: (?P<state>可放|费用不够|冷却)"
                           r"(?:(?P<timer>\d{1,3}(?:\.\d)?)s)?)?\][@＠](?P<x>\d+),(?P<y>\d+)$"),
    # ark #19 (2026-11-11): the bar line may end in `| 召唤物卡: 棋子×6(望的, 只能放近(地面)) → deploy 棋子 行,列 [朝向]`
    "bar_summons": re.compile(r"^召唤物卡[:：]\s*(?P<body>.*)$"),
    "bar_summon_tok": re.compile(r"(?P<name>[^\s:：×(（,，;；/|→]+)×(?P<n>\d+)(?:[(（](?:(?:多半是)?(?P<owner>[^,，()（）\s]+?)的)?)?"),
    "bar_none": re.compile(r"^部署栏: 没有卡片$"),
    "field": re.compile(r"^场上单位\((?P<n>\d+)个, 行,列 行0在最下\): (?P<units>.*?)(?P<side> \| 现在是选中干员后的侧视镜头.*)?$"),
    "unit": re.compile(r"^(?P<r>\d+),(?P<c>\d+)(?:=(?P<name>[^()\s]+))?(?P<ready>\(技能就绪\))?$"),
    "field_none": re.compile(r"^场上单位: 没检测到\(还没部署\)$"),
    "field_panel": re.compile(r"^场上单位: 选中了一个单位"),
    "skills": re.compile(r"^技能可开: (?P<tiles>\d+,\d+(?: \d+,\d+)*) → "),
    "squad_out": re.compile(r"^编队里不在部署栏的\(已上场 / 冷却中没认出 / 临时干员已离队\): (?P<names>.*)$"),
    # `| 技能 爆裂黎明 READY(可开) (自动回复 手动触发) | 技能说明: …`: the name is the first token after 技能 (v1 took
    # the whole tail up to the next ' |', 木本玉米 run 7: '爆裂黎明 READY(可开) (自动回复 手动触发)')
    "selected": re.compile(r"^选中(?P<kind>干员|敌人): (?P<name>\S+) (?P<stats>(?:(?:Lv\d+|攻|防|抗|阻挡)\d* ?)*)"
                           r"(?:生命(?P<hp>\d+/\d+))?"
                           r"(?:.*?\| 技能 (?P<skill>[^|(\s]+)(?P<ready> READY\(可开\))?(?P<trig> \([^)|]*\))?)?"),
    # a deploy-bar card is lifted (drag in progress): `选中部署栏卡片(还没放, 拖到格子上部署): 维什戴尔 Lv90 攻… | 技能 爆裂黎明 (…)`
    "drag": re.compile(r"^选中部署栏卡片\([^)]*\): (?P<name>\S+)(?:.*?\| 技能 (?P<skill>[^|(\s]+))?"),
    # ark #26 (future): `场上单位: 正在拖卡/选朝向(格子不可靠)`; ark #7 (future): `抬起的卡: <name>`
    "field_drag": re.compile(r"^场上单位: 正在拖卡"),
    "raised_name": re.compile(r"^抬起的卡: (?P<name>\S+)"),
    # ark #25 (future): `场上疑似单位(低置信度): 4,5(0.22) 2,3(0.31)`
    "weak": re.compile(r"^场上疑似单位\([^)]*\): (?P<toks>.*)$"),
    "weak_tok": re.compile(r"(?P<r>\d+),(?P<c>\d+)\((?P<s>[01]?\.\d+)\)"),
    # ark 7th update: `朝向(…): 3,4=机械师:左(箭头) 2,5:上(模型) 4,2:左?(模型)` (description may hold nested parens)
    # ark #51 (2026-11-13): the user's own deploy swipe (touch log) — checked BEFORE "facing", which would swallow it
    # `朝向(用户拖动): 1,6 维什戴尔 → 上 (dx=-2 dy=-209) | 4,5 ? → 右 (dx=+296 dy=+17; 落点旁边有两个单位, 按落点猜的是这一格)`
    "drag_facing": re.compile(r"^朝向\(用户拖动\): (?P<toks>.*)$"),
    "drag_facing_tok": re.compile(r"^(?P<r>\d+),(?P<c>\d+) (?P<name>\S+) → (?P<dir>[上下左右]) "
                                  r"\(dx=(?P<dx>[+-]?\d+) dy=(?P<dy>[+-]?\d+)(?P<guess>;[^)]*)?\)$"),
    # `朝向(用户拖动, 还没对上场上的单位): 拖卡落点 645,273(侧视格 4,4) → 右 (dx=+178 dy=+2) | …`
    "drag_loose": re.compile(r"^朝向\(用户拖动, 还没对上场上的单位\): (?P<toks>.*)$"),
    "drag_loose_tok": re.compile(r"^拖卡落点 (?P<x>\d+),(?P<y>\d+)(?:\(侧视格 (?P<r>\d+),(?P<c>\d+)\))? → (?P<dir>.+?) "
                                 r"\(dx=(?P<dx>[+-]?\d+) dy=(?P<dy>[+-]?\d+)\)$"),
    # Direction review uses a local, non-distributed screenshot.
    "face_ask": re.compile(r"^朝向待确认\([^)]*\): (?P<toks>.*)$"),
    "face_ask_tok": re.compile(r"^(?P<r>\d+),(?P<c>\d+) (?P<name>\S+) 现在的判断=(?P<guess>.*?) → 图 (?P<path>\S+)$"),
    "facing": re.compile(r"^朝向\(.*?\): (?P<toks>\d+,\d+.*)$"),
    "facing_tok": re.compile(r"^(?P<r>\d+),(?P<c>\d+)(?:=(?P<name>.+?))?:(?P<dir>[上下左右])(?P<unsure>\?)?\((?P<src>[^()]*)\)$"),
    # `召唤物(…): 3,5=魂灵之影(维什戴尔的) 2,4=召唤物(没有卡离开部署栏, 技能/天赋生成) 5,9=召唤物(部署栏召唤物卡放的)朝下`
    "summons": re.compile(r"^召唤物\(.*?\): (?P<toks>\d+,\d+.*)$"),
    "summon_tok": re.compile(r"(?P<r>\d+),(?P<c>\d+)=(?P<tok>[^()\s]+)\((?P<how>[^()]*)\)(?:朝(?P<dir>[上下左右]))?"),
    # ark #68 (2026-11-15): the 召唤物 / device cards the user dragged out of the bar (touch record), newest 6 per battle
    # `召唤物卡部署(用户拖卡, 触摸记录): 罗德岛临时雇员(本关给的装置) → 5,5 朝左 [21:13:18 落点716,204 卡上次数5→4] | …
    #  | 格子按松手时的侧视落点换算(可能差一格); 这类单位不一定出现在“场上单位”里`   (checked BEFORE "summons")
    "token_cards": re.compile(r"^召唤物卡部署\([^)]*\): (?P<toks>.*)$"),
    "token_card_tok": re.compile(r"^(?P<who>.+?) → (?:(?P<r>\d+),(?P<c>\d+)|格子看不出) (?:朝(?P<dir>[上下左右])|没有方向拖动) "
                                 r"\[(?P<time>\d{1,2}:\d{2}:\d{2}) 落点(?P<x>\d+),(?P<y>\d+)(?: (?P<cnt>[^;\]]*?))?"
                                 r"(?:\s*;\s*(?P<note>[^\]]*?))?\s*\]$"),
    # `场上检测到3个我方单位, 但大多对不上“木本玉米”的可放格: 可能不是这一关(或镜头在动)` -> no usable tiles this read
    "field_mismatch": re.compile(r"^场上检测到\d+个我方单位, 但大多对不上"),
    # ark #48 (2026-11-13): 对决关 (搏杀 / 共斗) — only the 2 operators chosen in the 预备环节 can be used; the stage takes
    # the other cards off the bar at the start (they are NOT deploys)
    "duel": re.compile(r"^对决关: 这一场只能用预备环节选的\d+名干员\((?P<chosen>[^)]*)\)(?: \| 其余\d+张卡\((?P<removed>.*)\)是关卡收走的)?"),
    "stage": re.compile(r"^关卡=(?P<stage>[^ (]+)(?:\((?P<kind>[^)]*)\))? 敌人(?P<mismatch>\(数据合计\d+, 与击杀目标(?:\d+|\?)不一致)?"),
    "stage_query": re.compile(r"^# stage = (?P<stage>unknown|[^(\s]+)(?:\((?P<kind>[^)]*)\))?$"),
    "loading": re.compile(r"^关卡加载中(?:: 关卡=(?P<stage>\S+))?(?: 代号=(?P<code>\S+))?"),
    "result": re.compile(r"^作战结算(?: 关卡=(?P<stage>[^(:|]+?))?(?P<win>\(成功通过\))?(?:\s*[:|]|$)"),
    "error": re.compile(r"^\(部署栏/场上识别出错: (?P<err>.*)\)$"),
}
# lines that are known and carry nothing a recorder needs (enemy data, hints, ark's text map of the field)
IGNORE = re.compile(r"^(精英/BOSS能力|追猎时会来|可能随机出1只|出怪顺序|关卡数据|待部署干员费用|战场实况|敌人\(|BOSS:|"
                    r"行\d+\s|[０-９⑩⑪⑫⑬⑭⑮]+$|换技能:|"
                    # ark round 10-12 (2026-11-11): own DP clock line + drag/facing states; battlerec keeps its own clock
                    r"战斗时间≈|部署中·拖卡|部署中·选朝向|关卡物件)")   # ark #12: stage objects (宝箱位) line
SHOT = re.compile(r"^shot (?P<path>[^\r\n]+?\.(?:jpg|png))(?=[ \t]+\(|[ \t]*\r?$)", re.M | re.I)
# module switch (ark #68, 2026-11-15): the `召唤物卡:` segment of the bar line is read card by card (` ; ` between
# cards: the old parser kept only the first card), `没认出是哪种(…)×5` is an unnamed card (it used to come out as a card
# named `一次编队页)`), and `(本关给的装置)` is a stage device (owner None, stage_device True) instead of owner `本关给`
ARK68_BAR_SUMMONS_ON = True
STAGE_DEVICE = "本关给的装置"
UNKNOWN_SUMMON = "没认出是哪种"


def parse_bar_items(s, summon_cards=None):
    """bar items; a 召唤物 card ark could name (ark #19: `棋子[召唤物 3费 可放]@x,y`) keeps name '召唤物' (the bar
    diff key stays the same whether or not ark names it in a read) and carries the summon's own name in
    `summon_name`.  summon_cards (a list) collects the trailing `召唤物卡: 棋子×6(望的, …)` segment."""
    out = []
    for part in s.split(" | "):
        part = part.strip()
        m = RX["bar_item"].match(part)
        if m:
            d = m.groupdict()
            d["cost"] = int(d["cost"]) if d["cost"] else None
            d["x"], d["y"] = int(d["x"]), int(d["y"])
            d["raised"] = d["y"] < 655                   # a selected (lifted) card: y 647 instead of 660
            d["name"] = None if d["name"] == "?" else d["name"]
            if d["role"] == "召唤物" and d["name"] and d["name"] != "召唤物":
                d["summon_name"], d["name"] = d["name"], "召唤物"
            out.append(d)
            continue
        m = RX["bar_summons"].match(part)
        if m and summon_cards is not None:
            summon_cards.extend(parse_bar_summon_cards(m["body"]))
    return out


def parse_bar_summon_cards(body):
    """`棋子×6(望的, 只能放近(地面)) → deploy 棋子 行,列 [朝向]` -> [{name, count, owner}] (owner None if not given).
    ark #68 (ARK68_BAR_SUMMONS_ON): every card of `触手×3(深海色的, …) → deploy … ; 罗德岛临时雇员×2(本关给的装置) → …`;
    `没认出是哪种(编队页没见过它的主人: …)×5 → deploy @1228 …` -> name None; a stage device -> owner None +
    stage_device True."""
    if not ARK68_BAR_SUMMONS_ON:
        body = body.split("→")[0]
        return [{"name": m["name"], "count": int(m["n"]), "owner": m["owner"]}
                for m in RX["bar_summon_tok"].finditer(body)]
    out = []
    for piece in re.split(r"\s+[;；]\s+", body):
        piece = piece.split("→")[0].strip()
        if piece.startswith(UNKNOWN_SUMMON):
            rest = re.sub(r"^%s(?:\([^()]*\))?" % UNKNOWN_SUMMON, "", piece)
            m = re.match(r"^(?:×(?P<n>\d+))?(?:[(（](?P<own>[^,，()（）]*))?", rest)
            ent = {"name": None, "count": int(m["n"]) if m["n"] else None, "owner": None}
            _summon_owner(ent, m["own"])
            out.append(ent)
            continue
        for m in RX["bar_summon_tok"].finditer(piece):
            ent = {"name": m["name"], "count": int(m["n"]), "owner": m["owner"]}
            if STAGE_DEVICE in piece[m.end("n"):m.end("n") + len(STAGE_DEVICE) + 2]:
                ent["owner"], ent["stage_device"] = None, True
            out.append(ent)
    return out


def _summon_owner(ent, own):
    """'深海色的' -> owner 深海色; '本关给的装置' -> stage_device (owner None)."""
    own = (own or "").strip()
    if own == STAGE_DEVICE:
        ent["owner"], ent["stage_device"] = None, True
    elif own:
        m = re.match(r"^(?:多半是)?(\S+?)的$", own)
        ent["owner"] = m.group(1) if m else own
    return ent


def parse_token_cards(s):
    """ark #68 `罗德岛临时雇员(本关给的装置) → 5,5 朝左 [21:13:18 落点716,204 卡上次数5→4] | …` ->
    [{name, owner, stage_device, r, c, dir, time, x, y, count_from, count_to, count_state, note}] (missing values None).
    count_state: changed (`卡上次数5→4`) / left_bar (`卡上次数5→卡离开了部署栏`) / unchanged (`卡上次数5没变`) / pending
    (`卡上次数还没变(刚放下, 等下一次读部署栏)`: the same time+drop shows the count in a later read).  `召唤物(没认出是哪种)`
    -> name None; `格子看不出` -> r/c None; `没有方向拖动` -> dir None; text after `;` in the bracket -> note.  The last
    segment (a fixed note) and anything else that is not an entry is ignored."""
    out = []
    for tok in s.split(" | "):
        m = RX["token_card_tok"].match(tok.strip())
        if not m:
            continue
        who = m["who"].strip()
        ent = {"name": None, "owner": None, "stage_device": False}
        if who.startswith("召唤物(" + UNKNOWN_SUMMON + ")"):
            rest = who[len("召唤物(" + UNKNOWN_SUMMON + ")"):]
        else:
            w = re.match(r"^(?P<name>.+?)(?:\((?P<own>[^()]*)\))?$", who)
            ent["name"], rest = w["name"], ("(%s)" % w["own"]) if w["own"] is not None else ""
        o = re.match(r"^\((?P<own>[^()]*)\)$", rest)
        if o:
            _summon_owner(ent, o["own"])
        cnt = (m["cnt"] or "").strip()
        a = b = None
        state = None
        c = re.match(r"^卡上次数(?P<a>\d+|\?)→(?P<b>\d+|卡离开了部署栏)$", cnt)
        if c:
            a = int(c["a"]) if c["a"] != "?" else None
            if c["b"] == "卡离开了部署栏":
                state = "left_bar"
            else:
                b, state = int(c["b"]), "changed"
        else:
            c = re.match(r"^卡上次数(?P<a>\d+|\?)没变$", cnt)
            if c:
                a = b = int(c["a"]) if c["a"] != "?" else None
                state = "unchanged"
            elif cnt.startswith("卡上次数还没变"):
                state = "pending"
        note = (m["note"] or "").strip() or None
        age = re.search(r"部署栏是(\d+)秒前读的", note or "")
        ent.update({"r": int(m["r"]) if m["r"] else None, "c": int(m["c"]) if m["c"] else None, "dir": m["dir"],
                    "time": m["time"], "x": int(m["x"]), "y": int(m["y"]), "count_from": a, "count_to": b,
                    "count_state": state, "count_text": cnt or None, "note": note,
                    "maybe_not_placed": "可能没放成" in (note or ""), "bar_age_s": int(age.group(1)) if age else None})
        out.append(ent)
    return out


def parse_units(s):
    out = []
    for tok in s.split():
        m = RX["unit"].match(tok)
        if m:
            out.append({"r": int(m["r"]), "c": int(m["c"]), "name": m["name"], "ready": bool(m["ready"])})
    return out


def parse_duel_removed(txt):
    """'?(近卫) 古米 机械师' -> [{'name': None, 'role': '近卫'}, {'name': '古米', 'role': None}, ...] (ark #48)."""
    out = []
    for tok in txt.split():
        m = re.match(r"^\?\((\S+?)\)$", tok)
        out.append({"name": None, "role": m.group(1)} if m else {"name": tok, "role": None})
    return out


def parse_facing_tokens(s):
    """`3,4=机械师:左(箭头) 2,5:上(模型) 4,2:左?(模型)` -> [{r, c, name, dir, sure, src}] (ark's own guess: weak evidence)"""
    out = []
    for tok in s.split():
        m = RX["facing_tok"].match(tok)
        if m:
            out.append({"r": int(m["r"]), "c": int(m["c"]), "name": m["name"], "dir": m["dir"],
                        "sure": not m["unsure"], "src": m["src"]})
    return out


def parse_drag_facing(s):
    """ark #51 `1,6 维什戴尔 → 上 (dx=-2 dy=-209) | 4,5 ? → 右 (dx=+296 dy=+17; 落点旁边有两个单位, …)`
    -> [{r, c, name, dir, dx, dy, guess}] (the swipe the user made when placing the unit: the first facing source)"""
    out = []
    for tok in s.split(" | "):
        m = RX["drag_facing_tok"].match(tok.strip())
        if m:
            out.append({"r": int(m["r"]), "c": int(m["c"]), "name": None if m["name"] == "?" else m["name"],
                        "dir": m["dir"], "dx": int(m["dx"]), "dy": int(m["dy"]), "guess": bool(m["guess"])})
    return out


def parse_drag_loose(s):
    """`拖卡落点 645,273(侧视格 4,4) → 右 (dx=+178 dy=+2) | …` -> [{x, y, tile, dir, dx, dy}] (swipes ark has not
    matched to a unit yet; dir None for `看不出(太短 / 太斜)`)"""
    out = []
    for tok in s.split(" | "):
        m = RX["drag_loose_tok"].match(tok.strip())
        if m:
            out.append({"x": int(m["x"]), "y": int(m["y"]),
                        "tile": [int(m["r"]), int(m["c"])] if m["r"] is not None else None,
                        "dir": m["dir"] if m["dir"] in ("上", "下", "左", "右") else None,
                        "dx": int(m["dx"]), "dy": int(m["dy"])})
    return out


def parse_face_ask(s):
    """`7,4 斩业星熊 现在的判断=上?(…) → 图 <path> | …` -> [{r, c, name, guess, path}] (ark kept a picture to ask)"""
    out = []
    for tok in s.split(" | "):
        m = RX["face_ask_tok"].match(tok.strip())
        if m:
            out.append({"r": int(m["r"]), "c": int(m["c"]), "name": None if m["name"] == "?" else m["name"],
                        "guess": m["guess"], "path": m["path"]})
    return out


def parse_summon_tokens(s):
    """`3,5=魂灵之影(维什戴尔的) 5,9=召唤物(部署栏召唤物卡放的)朝下` -> [{r, c, token, how, owner, dir}] (weak evidence).
    ark #19: a bar-card summon carries its name and owner, `2,4=结构性原理(机械师的, 部署栏召唤物卡放的)朝左`
    -> token 结构性原理, owner 机械师, bar_card True."""
    out = []
    for m in RX["summon_tok"].finditer(s):
        how = m["how"]
        bar = "召唤物卡" in how
        owner = None
        for piece in re.split(r"\s*[,，]\s*", how):
            if "召唤物卡" in piece:
                continue
            own = re.match(r"^(?:多半是)?(\S+?)的$", piece)
            if own:
                owner = own.group(1)
                break
        out.append({"r": int(m["r"]), "c": int(m["c"]), "token": m["tok"], "how": how,
                    "owner": owner, "bar_card": bar, "dir": m["dir"]})
    return out


def parse_lines(lines):
    """lines without the '# info: ' / '# ' prefix -> dict of what was read (keys present only when seen)."""
    st = {"unparsed": []}
    for ln in lines:
        ln = ln.strip()
        if not ln:
            continue
        m = RX["paused"].match(ln)
        if m:
            st["paused"] = True
            continue
        m = RX["bar"].match(ln)
        if m:
            sc = []
            st["bar"] = parse_bar_items(m["items"], sc)
            if sc:
                st["bar_summon_cards"] = sc
            continue
        if RX["bar_none"].match(ln):
            st["bar"] = []
            continue
        m = RX["field"].match(ln)
        if m:
            st["field"] = parse_units(m["units"])
            st["side_view"] = bool(m["side"])
            continue
        if RX["field_none"].match(ln):
            st["field"] = []
            continue
        if RX["field_panel"].match(ln):
            st["field"] = None
            st["panel"] = True
            continue
        m = RX["skills"].match(ln)
        if m:
            st["skill_ready"] = [tuple(map(int, t.split(","))) for t in m["tiles"].split()]
            continue
        m = RX["squad_out"].match(ln)
        if m:
            st["squad_out"] = m["names"].split()
            continue
        m = RX["selected"].match(ln)
        if m:
            st["selected"] = {"kind": m["kind"], "name": m["name"], "stats": m["stats"].strip(), "hp": m["hp"],
                              "skill": (m["skill"] or "").strip() or None, "skill_ready": bool(m["ready"])}
            mode = re.findall(r"(手动|自动)触发", m["trig"] or "")
            if len(mode) == 1:
                st["selected"]["trigger_mode"] = {"手动": "manual", "自动": "auto"}[mode[0]]
            continue
        m = RX["drag"].match(ln)
        if m:
            st["drag_card"] = {"name": m["name"], "skill": m["skill"]}
            continue
        if RX["field_drag"].match(ln):
            st["field"] = None
            st["drag_field"] = True
            continue
        m = RX["raised_name"].match(ln)
        if m:
            st["drag_card"] = {"name": m["name"], "skill": None}
            continue
        m = RX["weak"].match(ln)
        if m:
            st["weak_units"] = [{"r": int(w["r"]), "c": int(w["c"]), "score": float(w["s"])}
                                for w in RX["weak_tok"].finditer(m["toks"])]
            continue
        m = RX["drag_facing"].match(ln)
        if m:
            st["ark_drag"] = parse_drag_facing(m["toks"])
            continue
        m = RX["drag_loose"].match(ln)
        if m:
            st["ark_drag_loose"] = parse_drag_loose(m["toks"])
            continue
        m = RX["face_ask"].match(ln)
        if m:
            st["ark_face_ask"] = parse_face_ask(m["toks"])
            continue
        m = RX["facing"].match(ln)
        if m:
            st["ark_facing"] = parse_facing_tokens(m["toks"])
            continue
        m = RX["token_cards"].match(ln)
        if m:
            st["ark_token_cards"] = parse_token_cards(m["toks"])      # ark #68
            continue
        m = RX["summons"].match(ln)
        if m:
            st["ark_summons"] = parse_summon_tokens(m["toks"])
            continue
        if RX["field_mismatch"].match(ln):
            st["field_mismatch"] = True
            continue
        m = RX["duel"].match(ln)
        if m:
            st["duel"] = {"chosen": (m["chosen"] or "").split(), "removed": parse_duel_removed(m["removed"] or "")}
            continue
        m = RX["stage"].match(ln)
        if m:
            st["stage"], st["stage_kind"] = m["stage"], m["kind"]
            st["stage_mismatch"] = bool(m["mismatch"])   # remembered stage does not fit the HUD kill target: stale?
            continue
        m = RX["loading"].match(ln)
        if m:
            st["loading"] = {"stage": m["stage"], "code": m["code"]}
            continue
        m = RX["result"].match(ln)
        if m:
            st["result"] = {"stage": m["stage"], "win": bool(m["win"])}
            continue
        m = RX["error"].match(ln)
        if m:
            st["error"] = m["err"]
            continue
        if IGNORE.match(ln):
            continue
        m = RX["hud"].match(ln)
        if m and any(m.groupdict().values()):
            st["hud"] = {k: (v if k == "speed" else int(v)) for k, v in m.groupdict().items() if v is not None}
            continue
        st["unparsed"].append(ln)
    return st


def parse_see(text):
    """Full `see` text -> {'scene', ...parse_lines of the info lines, 'ms'}."""
    scene, info, ms = None, [], None
    for raw in text.splitlines():
        m = RX["scene"].match(raw)
        if m:
            scene = m["scene"]
        elif raw.startswith("# info: "):
            info.append(raw[len("# info: "):])
        else:
            m = RX["total"].match(raw)
            if m:
                ms = int(m["ms"])
    st = parse_lines(info)
    st["scene"], st["ms"] = scene, ms
    return st


def parse_cards(text):
    """Full `cards` text -> parse_lines of its '# ' lines.  NB: no scene/HUD; on non-battle screens with a known stage
    it still prints '场上单位: 没检测到(还没部署)', so 'bar' missing/[] + field [] does NOT prove a battle."""
    body = [raw[2:] for raw in text.splitlines()
            if raw.startswith("# ") and not raw.startswith(("# OFFLINE", "# total", "# DRY"))]
    st = parse_lines(body)
    m = re.search(r"^# total (\d+)ms", text, re.M)
    st["ms"] = int(m.group(1)) if m else None
    return st


if __name__ == "__main__":
    import glob
    import os
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
    n = {"see_battle": 0, "cards": 0, "unparsed": 0, "bar_items": 0, "bar_items_bad": 0}
    for fn in sorted(glob.glob(os.path.join(here, "seq_*.txt"))):
        txt = open(fn, encoding="utf-8").read()
        for blk in re.split(r"^### ", txt, flags=re.M)[1:]:
            head, _, body = blk.partition("\n")
            cmd = head.split()[1]
            st = parse_see(body) if cmd == "see" else parse_cards(body)
            if cmd == "see" and st["scene"] not in ("in_battle", "battle_paused"):
                continue
            n["see_battle" if cmd == "see" else "cards"] += 1
            bar_line = next((l for l in body.splitlines() if "部署栏(" in l), "")
            if bar_line:
                want = int(re.search(r"(\d+)张", bar_line).group(1))
                n["bar_items"] += want
                n["bar_items_bad"] += want - len(st.get("bar", []))
            for u in st["unparsed"]:
                n["unparsed"] += 1
                print("UNPARSED", os.path.basename(fn), head.split()[0], cmd, "|", u[:160])
    print(n)

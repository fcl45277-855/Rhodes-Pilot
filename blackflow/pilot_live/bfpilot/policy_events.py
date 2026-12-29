"""bfpilot.policy_events - 不期而遇 event pages (DESIGN §8.5, POLICY §3).  Owner: C.

decide_event(page, ctx) -> Decision
    1. continue an `event` flow (option tapped → ✓; ✓ under the 编队 bar → scroll first, H-10)
    2. special titles → policy_nodes.special_event (险路尽头 三重身 金色凝滞 无人商店 未涉足之树 回滚文明 安眠一隅 溯源)
    3. `maybe_more_below` → `event_scan` (swipe event_up, merge options by title)
    4. rule from policy_data.events (default / alt / rules / pay) → on-screen option BY TEXT (never by position)
    5. gate (FORBIDDEN text, H-06 守卫和平, battle options need the user: Q-10)
    6. `event` flow (§6)
Unknown event / unmatched option → STOP with every option + DB hints (R-E-03, H-07).

Every rule function returns (choice, reason, cites): choice is an on-screen option title or None (= ask the user).
Pure: no I/O except read-only ctx.pd / ctx.kb lookups; never mutates ctx.state (memo / pending only).
"""
from __future__ import annotations

import ast
import operator
import re
import unicodedata
from typing import Any, Optional

from bfpilot import types as T
from bfpilot.types import (Action, ActKind, Alternative, Decision, DecisionKind, EventOption, EventPage, Expect,
                           Page, PageKind, Pending, Safety)

try:                                    # E's module; optional while the team integrates (fallbacks below)
    from bfpilot import policy_common as pc   # type: ignore
except Exception:                       # pragma: no cover - depends on integration state
    pc = None

POLICY = "policy_events.decide_event"
H10_MAX_Y = 620                         # ✓ / option banners below this can hit the 编队 bar (y≈646)
MAX_SCAN_SCROLLS = 3
LONG_SCENE_ROWS = 5                     # LRG #20: scenes this long can scroll an option past EVENT_TOP_Y
EVENT_TOP_Y = 120                       # LRG #20: the first option sits at y ≤ ~120 when the list is at its top

# Titles handled by policy_nodes.special_event (game title → POLICY section)
SPECIAL_TITLES = {"险路尽头", "三重身", "金色凝滞", "无人商店", "未涉足之树", "回滚文明", "失与得", "安眠一隅", "溯源"}

# ----------------------------------------------------------------------------------------------------------
# text helpers
# ----------------------------------------------------------------------------------------------------------
_PUNCT = str.maketrans({"“": "\"", "”": "\"", "「": "\"", "」": "\"", "『": "\"", "』": "\"", "…": "...",
                        "—": "-", "－": "-", "～": "~"})


def norm(s: Optional[str]) -> str:
    """NFKC + spaces removed (same idea as parse.norm); also unifies quotes so OCR variants compare equal."""
    if not s:
        return ""
    if pc is not None and hasattr(pc, "norm"):
        try:
            return pc.norm(s).translate(_PUNCT)
        except Exception:
            pass
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s)).translate(_PUNCT)


def guard_text(s: str) -> str:
    """DESIGN §3.5: first ≤8 chars of norm(s) with | @ # ; : / + , and leading digits cut away."""
    try:
        from bfpilot import parse as _parse   # type: ignore
        return _parse.guard_text(s)
    except Exception:
        pass
    t = norm(s)
    t = re.split(r"[|@#;:/+,]", t)[0]
    t = re.sub(r"^\d+", "", t)
    return t[:8]


def title_match(opt_title: str, cand: str) -> bool:
    """Exact, or one is a prefix of the other (OCR can cut a title; min 2 chars)."""
    t, c = norm(opt_title), norm(cand)
    if not t or not c:
        return False
    if t == c:
        return True
    if len(c) >= 2 and t.startswith(c):
        return True
    if len(t) >= 3 and c.startswith(t):
        return True
    return False


def find_option(options: list[EventOption], cands: list[str]) -> Optional[EventOption]:
    """First option (screen order) whose title matches any candidate (candidates in priority order)."""
    for c in cands:
        for o in options:
            if title_match(o.title, c):
                return o
    return None


def find_option_prefix(options: list[EventOption], cand: str, known, min_len: int = 2) -> Optional[EventOption]:
    """BUG-PM-01 (幻术杯 飘渺 BV1f7WD6KEwu 57:14 四层险路尽头: ark read 「说服」 / 「召集同」 / 「离开黑池」): an option title
    the OCR cut short matches `cand` when it is a prefix (≥ min_len chars, title_match needs 3 for that direction) of
    cand AND of no other title in `known` (the event's full option texts) — 「说服」 → 说服同伴, never a guess between two
    options."""
    c = norm(cand)
    for o in options:
        t = norm(o.title)
        if len(t) < min_len or not c.startswith(t):
            continue
        if sum(1 for k in known if norm(k).startswith(t)) == 1:
            return o
    return None


def option_text(o: EventOption) -> str:
    return f"{o.title}({o.effect})" if o.effect else o.title


# ----------------------------------------------------------------------------------------------------------
# rule shorthand (policy_data.events) → on-screen option titles.  Titles copied from blackflow.db
# v_event_options (2026-11-10).  A list of lists is a CHAIN across scenes: later steps are preferred when on
# screen ('加入队伍 → 守卫和平！' shows 加入队伍… first, then 守卫和平！ on the next scene).
# ----------------------------------------------------------------------------------------------------------
LEAVE_TITLES = ["离开", "安慰它", "装没听到", "兴趣缺缺", "不理会她", "快逃", "不关我的事", "不感兴趣", "我不饿",
                "没什么想买的", "无能为力", "对这些毫无兴趣", "这也太可疑了", "她在说什么疯话？", "前行的速度更重要",
                "我是联合政府派来的", "小心为上", "离开队伍", "我不会跳舞", "不想再跳了", "回避视线", "放弃金块",
                "呼唤救援队来帮忙", "远离这个疯子", "自己找路", "不应该冒进", "有点可疑", "太诡异了",
                "我们无能为力", "不必依靠外物"]
LEAVE_EFFECT = "多一事不如少一事"

ALIASES: dict[str, dict[str, list]] = {
    "沉寂之屋": {"付2目标生命": ["清理门上的人形藤蔓"], "付8锭": ["试图和人形藤蔓交流"], "离开": ["离开"]},
    "呼吸的红苔": {"交笼控器: +30锭 + 下层沃土": ["尝试驱赶猎狗"], "种1颗种子 → 沃土": ["将种子埋在此处"],
                "离开": ["快逃"]},
    "思乡心切": {"安慰它": ["安慰它"]},
    "桑尼的邀请": {"10锭": ["唱一首摇篮曲", "唱一首搖篮曲"], "3希望": ["帮它梳理绒毛"]},
    "色味不同源": {"苹果(生命上限+3)": ["拿走看上去像是苹果的食物"], "鱼": ["拿走看上去像是鱼的食物"]},
    "敲动杠杆": {"敲三次": ["敲三次"], "敲一次": ["敲一次"], "不敲": ["不感兴趣"]},
    "划算买卖": {"装没听到": ["装没听到"], "为客户群体发声！": [["让它闭嘴"], ["为客户群体发声！"]]},
    "临时中介所": {"2希望+直升": ["可靠的中介值得信任"], "随机6★临时招募": ["合格的帮手应当仔细挑选"]},
    # BUG-MG-02 (摩根和外公 BV1onWD6PE9e E12 2:01:31): the on-screen title is only 「上去」 (effect 获得2行动力)
    "沉重的契约": {"+2行动力(免费)": ["上去帮个小忙", "上去"], "一半目标生命 → +5": ["推翻石磨"]},
    "血衣之下": {"割怪花→剑锤": ["割下怪花"], "离开(生命上限+2)": ["离开"]},
    "独活": {"同行者": [["去看看小狗"], ["请小狗告知营地位置"]]},
    "线人": {"我受雇于梅兰德": ["我受雇于梅兰德"], "独立探险家": ["我是一名独立探险家"]},
    "货从口出": {"4锭买": ["想要一个能节省力气的"], "离开": ["没什么想买的"],
             "保值(4锭)": ["想要一个可以保值的"],
             "纪念品(4锭)": ["想要一个树海特色纪念品"]},                   # VOD-ZS-EV-01 rev2
    "洞中宝": {"掏(5锭)": ["树洞里肯定有好东西"], "离开": ["离开", "太诡异了"]},
    "鸭托邦": {"呛一句": [["呛一句"], ["区区打手！"]], "无事选项": ["兴趣缺缺"],
            "故意挑事": [["故意挑事"], ["区区商人！"]]},                 # VOD-MG-EV-04 (艰难 / 紧急 开业剪彩)
    "湖中仙女": {"拿出诚意 ×3": [["上前看看"], ["继续拿出诚意", "拿出诚意"]], "离开": ["不理会她", "离开"]},
    "擒与缚": {"帮蛇(翱翼)": ["帮助蛇"], "帮鹰(虬蜕)": ["帮助鹰"]},
    "和平守卫者": {"离开队伍": ["离开队伍"], "加入队伍 → 守卫和平！": [["加入队伍，接取悬赏", "加入队伍"], ["守卫和平！"]]},
    "黑诞": {"猎印": ["掏出笼控器控制猎狗"], "付3血逃": ["落荒而逃"]},
    "愈创之心": {"+5行动力": ["检测此地有无危险"], "3行动力换追忆": ["紧紧拥抱愈创木"],
              "随机2件加工品换追忆": ["让这里有一个秋千"], "离开": ["闭上眼感受宁静"],
              "源私钥换追忆": ["比对像素小猫和树干刻痕"]},
    "传奇团伙": {"扎穿货车车胎": ["扎穿货车车胎"], "阻拦到底": [["凭什么？"], ["阻拦到底"]], "原地坐下": ["凭什么？"]},
    "泪之聚落": {"倾囊资助": ["倾囊资助"], "不进/离开": ["无能为力"]},
    "好奇心与死": {"这是什么戏法？": ["这是什么戏法？"], "修正结果": ["修正结果，必须找到目标", "修正结果"]},
    "窥视箱中": {"等等，这东西不太对劲": ["等等，这东西不太对劲"],
              "保护证据，查缴那些机器！": ["保护证据，查缴那些机器！"]},
    "大红按钮": {"这个按钮是做什么用的?": ["这个按钮是做什么用的？"], "离开": ["这也太可疑了"]},     # EV-10
    "制图桌": {"拿珍贵藏品": [["查看那张粗糙的涂鸦"], ["这下要发财了"]]},
    "手术祭坛": {"不选": ["呼唤救援队来帮忙"]},
    "安眠一隅": {"继续": ["进入神秘空间"]},
}

# 'never' entries of policy_data → on-screen titles
NEVER_ALIASES: dict[str, list[str]] = {
    "他缚": ["拽出衣服寻找可用物资"], "一串钱伥": ["砍断藤蔓"], "从长计议": ["从长计议"],
    "和猎狗战斗到底": ["和猎狗战斗到底"], "果断求饶": ["果断求饶"], "故意挑事 → 区区商人！": ["故意挑事", "区区商人！"],
    "源私钥": ["比对像素小猫和树干刻痕"], "生命蓝图": ["端详那册精致的图纸"],      # EV-09
}

# Options that start a battle (DB outcome_kind battle_* / boss, 2026-11-10).  Q-10: NEEDS_USER by default.
BATTLE_OPTION_TITLES = {"强行驱赶", "为客户群体发声！", "故意挑事", "区区打手！", "区区商人！", "扎穿货车车胎", "阻拦到底",
                        "就挑衅，怎么了？", "到此为止了！", "我不要困在这里！", "放开我！", "和猎狗战斗到底", "这下有麻烦了",
                        "应战", "争夺", "保护证据，查缴那些机器！", "这块石板在“打印”怪物？", "你将见证一场毁灭，抑或新生"}
BATTLE_EFFECT_RE = re.compile(r"遭遇.{0,8}(战斗|作战|险路恶敌|决战)")
BATTLE_OUTCOMES = {"battle_hard", "battle_special", "battle_special_hard", "boss"}
NEEDS_USER_TITLES = {"故意挑事", "区区商人！", "加入队伍，接取悬赏", "加入队伍"}   # never_without_user / H-06 chain
# EV-06: options whose NEXT page is a forced battle (the table's scene_1 of these events has only the battle button)
LEADS_TO_BATTLE_TITLES = {"凭什么？", "赶跑它", "让它闭嘴", "呛一句", "直视对方", "走近金块", "这个按钮是做什么用的？",
                          "休想骗我"}                     # 湖中仙女 bat5_1 → bat5_3 到此为止了！ (verify 2026-11-11)
# EV-12: options that cost target life / life max (H-06: never at life ≤7 or unknown)
LIFE_COST_RE = re.compile(r"消耗\d*\s*目标生命|失去.{0,4}目标生命|一半.{0,3}目标生命|目标生命值上限-|消耗.{0,4}目标生命值上限")
LOW_CONF_COST_RE = re.compile(r"消耗|交出|失去|遭遇")

# 被歌颂的影子 (跳舞)
DANCE_TITLE = "被歌颂的影子"
DANCE_JOIN = "加入它们"
DANCE_STOP = ["不想再跳了", "我不会跳舞"]


# ----------------------------------------------------------------------------------------------------------
# policy data / vars / conditions
# ----------------------------------------------------------------------------------------------------------
def pd_get(pd: Any, dotted: str, default: Any = None) -> Any:
    if pd is None:
        return default
    if hasattr(pd, "get") and not isinstance(pd, dict):
        try:
            v = pd.get(dotted, None)
            return default if v is None else v
        except Exception:
            pass
    cur = getattr(pd, "raw", pd)
    for p in dotted.split("."):
        if isinstance(cur, dict) and p in cur:
            cur = cur[p]
        else:
            return default
    return cur


def pd_event(pd: Any, title: str) -> Optional[dict]:
    ent = pd_get(pd, "events", {}) or {}
    e = ent.get(title)
    if isinstance(e, dict) and "see" in e:
        tgt = str(e["see"])
        return pd_get(pd, tgt, None)
    return e if isinstance(e, dict) else None


def cite_of(pd: Any, dotted: str) -> str:
    if pd is not None and hasattr(pd, "cite_of"):
        try:
            return pd.cite_of(dotted) or ""
        except Exception:
            pass
    parts = dotted.split(".")
    while parts:
        node = pd_get(pd, ".".join(parts), None)
        if isinstance(node, dict) and isinstance(node.get("cite"), str):
            return node["cite"]
        parts.pop()
    return ""


def life_for_rules(st: Any) -> int:
    """Life for H-06-type rules: unknown or stale → 0 (treated as ≤7)."""
    if pc is not None and hasattr(pc, "life_for_rules"):
        try:
            return int(pc.life_for_rules(st))
        except Exception:
            pass
    life = getattr(st, "life", None)
    if life is None or getattr(st, "life_stale", True):
        return 0
    return int(life)


def part_names(st: Any) -> list[str]:
    return [norm(p.name) for p in (getattr(st, "parts", None) or [])]


def holds(st: Any, name: str) -> bool:
    n = norm(name)
    return any(n and (n == x or n in x) for x in part_names(st) + [norm(r) for r in (st.relics or [])])


def reserve_cash(floor: Optional[int], pd: Any) -> int:
    """本层预留 [推断]: floors 1-2 keep 20 (一层出店 ≥20, 第一次进黄店带 20); later floors keep the encounter floor 4."""
    if floor in (1, 2):
        return int(pd_get(pd, "thresholds.floor1_exit_cash", 20) or 20)
    return int(pd_get(pd, "thresholds.encounter_min_cash", 4) or 4)


PM02_ON = True                          # module switch (BUG-PM-02; old exact tests patch it off)


def _pm02_state_vars(ctx: T.Ctx, v: dict, sd) -> None:
    """BUG-PM-02 (幻术杯 飘渺 BV1f7WD6KEwu 金色凝滞 / 愈创之心 / 货从口出 / 临时中介所: 「缺变量 ap / box_free / main_c_e2,
    已按保守分支」): the event rules read these names, but only policy_ops.build_vars derived main_c_e2 / mech_in_team /
    mech_e2, and box_free needed BOTH box numbers.  Fallbacks from the run state (ctx.vars / page readings still win, sd
    only fills a missing name): box_free = box_cap − (box_count, else the parts the state holds, when it holds any);
    main_c_e2 (only with a read squad) = the main
    carry (policy_ops.main_carry: flags.main_c, else the first MAIN_CARRIES member) is E2 in the squad; mech_in_team /
    mech_e2 = a formal (not hired / temporary) 机械师.  'ap' already comes from state.ap (every page's HUD, event pages
    included, updates it); with no AP reading at all it stays missing — an AP is never invented."""
    st = ctx.state
    if v.get("box_free") is None and st.box_cap is not None:
        n = st.box_count if st.box_count is not None else (len(st.parts) if st.parts else None)   # none read → unknown
        if n is not None:
            sd("box_free", int(st.box_cap) - int(n))
    if v.get("main_c_e2") is None or v.get("mech_in_team") is None or v.get("mech_e2") is None:
        try:
            from bfpilot import policy_ops as O
            if st.squad:                               # an unread squad stays unknown
                sd("main_c_e2", bool(O.is_e2(ctx, O.main_carry(ctx, v))))
                sd("mech_in_team", bool(O.in_squad(ctx, "机械师")))
                sd("mech_e2", bool(O.is_e2(ctx, "机械师")))       # same as policy_ops.build_vars
        except Exception:                              # noqa: BLE001 - an extra var never breaks the rules
            pass


def rule_vars(ctx: T.Ctx) -> dict[str, Any]:
    """ctx.vars (policy_common.derive_vars) + fallbacks from RunState.  'life' is ALWAYS the conservative
    life_for_rules value (unknown / stale → 0), the raw last-known value is 'life_raw'."""
    st, cfg = ctx.state, ctx.config
    v: dict[str, Any] = dict(ctx.vars or {})

    def sd(k: str, val: Any) -> None:
        if v.get(k) is None:
            v[k] = val
    sd("floor", st.floor)
    sd("cash", st.ingots)
    sd("hope", st.hope)
    sd("ap", st.ap)
    sd("difficulty", st.difficulty)
    sd("target_ending", st.target_ending or getattr(cfg, "target_ending", "I"))
    sd("squad", st.squad_name)
    sd("life_max", st.life_max)
    sd("shield", st.shield)
    v["life_raw"] = st.life
    v["life"] = life_for_rules(st)
    if st.box_cap is not None and st.box_count is not None:
        sd("box_free", st.box_cap - st.box_count)
    if PM02_ON:
        _pm02_state_vars(ctx, v, sd)                  # BUG-PM-02: box_free / main_c_e2 / mech_* from the run state
    names = part_names(st)
    sd("holds_cage", any("笼控器" in n for n in names))
    sd("ever_held_cage", bool(st.flags.get("ever_held_cage")) or v.get("holds_cage"))
    sd("seeds", sum(1 for p in (st.parts or []) if p.category == "种子" or "种子" in p.name))
    _rc = (st.flags or {}).get("relic_count_hud")                    # LRG #38
    sd("relic_count", _rc if isinstance(_rc, int) else len(st.relics or []))
    sd("reserve", reserve_cash(v.get("floor"), ctx.pd))
    # user 2026-11-11 no wasted nodes: an UNSET flags.user_ok_event_battle is decided at the end of this function
    # (no_wasted_nodes.event_battle_default); an explicit true / false (or the config switch) wins as before
    _ueb = st.flags.get("user_ok_event_battle")
    if getattr(cfg, "allow_battle_event_options", False) or _ueb:
        sd("user_ok_event_battle", True)
    elif _ueb is not None:
        sd("user_ok_event_battle", False)
    sd("has_sandbox", bool(st.flags.get("has_sandbox")) or holds(st, "沙盘"))
    sd("has_beacon", bool(st.flags.get("has_beacon")) or holds(st, "怦然信标"))
    for k, val in (st.flags or {}).items():           # user judgements: `pilot.py state set flags.strong_team=true`
        if isinstance(k, str) and not k.startswith("_"):
            sd(k, val)
    sd("want_recollection", True)                      # EV-15: 追忆 is a must-take for every squad (a flag may say no)
    # VOD-XL2-RS-02 (血狼 BV1y2xh6aEHY 2:53:30 和平守卫者 → 守卫和平！ → 据点): a 居民据点 already fought on THIS floor
    # (floor memory: a visited SETTLEMENT node, or flags.settlement_done_f<floor>)
    _fl = v.get("floor")
    _done = bool(st.flags.get(f"settlement_done_f{_fl}")) if _fl is not None else False
    _mem = (st.floors or {}).get(str(_fl)) if _fl is not None else None
    if not _done and _mem is not None:
        _done = any(getattr(m, "visited", False) and getattr(m, "kind", None) == T.NodeKind.SETTLEMENT
                    for m in (_mem.nodes or {}).values())
    sd("settlement_done_this_floor", _done)
    # v0.3 (CC-09): events seen on THIS floor (flags.seen_event_<title> = floor, written by decide_event)
    fl = v.get("floor")
    for var, title in SEEN_EVENT_VARS.items():
        seen = st.flags.get(f"seen_event_{title}")
        sd(var, fl is not None and seen == fl)
    # C01-155 (M-31): 沉重的契约 appears once per run → 「seen on any floor」 (五层 gamble only when it never came)
    sd("heavy_contract_seen_run", st.flags.get(f"seen_event_{SEEN_EVENT_VARS['seen_heavy_contract']}") is not None)
    # v0.3 (CC-10): 愈创之心 vars.  v0.7-K: the precious list is data (events.愈创之心.precious_items, +小八界, Moveut时差)
    moves = [norm(p.name) for p in (st.parts or []) if norm(p.name) in _MOVE_NAMES]
    precious = [str(x) for x in (pd_get(ctx.pd, "events.愈创之心.precious_items", None) or PRECIOUS_ITEMS)]
    own_precious = any(any(norm(x) in m for x in precious) for m in moves)
    if own_precious and "has_precious_items" not in (st.flags or {}):
        # 复核 2026-11-11: engine.make_ctx puts policy_common.derive_vars' has_precious_items (its list has no 小八界)
        # into ctx.vars first, so sd() alone never applied the data list in a live step → OR it in
        v["has_precious_items"] = True
    sd("has_precious_items", own_precious)
    sd("only_cheap_items", bool(moves) and all(any(norm(x) in m for x in CHEAP_ITEMS) for m in moves))
    sd("has_noncheap_items", any(not any(norm(x) in m for x in CHEAP_ITEMS) for m in moves))
    # v0.7-K (events integration 2026-11-11): squad-derived vars the event rules read
    sd("anti_stealth", anti_stealth_from_squad(st, ctx.pd))          # int006: 湖中仙女 / 传奇团伙 advice
    sd("narrow_loss_no_life", v.get("floor") == 3)                   # src053: 三层搏杀打输不扣目标生命 (GShan P90)
    sd("sandbox_count", sum(1 for r in (st.relics or []) if "沙盘" in norm(r)))
    sd("squad_size", len(st.squad or []))
    win_vars(ctx, v)                                   # 2026-11-15 winners' adoption (overlay 99e rows read these)
    # user 2026-11-11 no wasted nodes (overlay 36): 一结局低藏局五层「五层不打仗」 (手册01§5, M-15; same 低藏 test as
    # policy_nodes.map_vars' relic_count_low, which stays a map-only var)
    if v.get("f5_low_relic_no_fight") is None:
        _rc2 = (st.flags or {}).get("relic_count_hud")
        low = v.get("relic_count_low")
        if low is None:
            low = (_rc2 if isinstance(_rc2, int) else len(st.relics or [])) < 6
        v["f5_low_relic_no_fight"] = bool(v.get("floor") == 5 and v.get("target_ending") == "I" and low)
    if v.get("user_ok_event_battle") is None:
        ok, why = event_battle_default(ctx, v, "event_battle_default")
        v["user_ok_event_battle"] = ok
        v["event_battle_by_default"] = ok
        v["_event_battle_default_why"] = why
    if v.get("portal_entry_ok") is None:
        # 溯源 (误入奇境): explicit flag / config first, else no_wasted_nodes.portal_default (life>7, team can fight)
        if getattr(cfg, "allow_battle_event_options", False) or _ueb:
            v["portal_entry_ok"] = True
        elif _ueb is not None:
            v["portal_entry_ok"] = False
        else:
            v["portal_entry_ok"] = event_battle_default(ctx, v, "portal_default")[0]
    _gate_weakeners(ctx, v)                    # 2026-11-11 wiring: endings.III.weakeners_priority (C-EV-05 金乌)
    return v


# 2026-11-11 wiring (C-EV-05 金乌胜; endings.III.weakeners_priority had no reader): on the 结局Ⅲ line the weakener
# sources the priority list does not name are not PURSUED by the route — 复原文明 (M-RN-33 「another 失与得 this
# floor」) and 倾囊资助 (泪之聚落).  An explicit user flag (need_burn_civilization / need_weaken_god, set by hand) is a
# live instruction and still wins; flags.allow_all_weakeners=true restores the old three-source table.
WEAKENER_VARS = {"倾囊资助": "need_weaken_god", "复原文明": "need_burn_civilization"}


def weakeners_priority(ctx: T.Ctx) -> Optional[list]:
    lst = pd_get(ctx.pd, "endings.III.weakeners_priority", None)
    return [str(x) for x in lst] if isinstance(lst, list) else None


def weakener_wanted(ctx: T.Ctx, name: str) -> bool:
    """True when the route may pursue this 结局Ⅲ weakener source (in weakeners_priority, no list, or the user's
    allow_all_weakeners / need_* flag)."""
    fl = ctx.state.flags or {}
    if fl.get("allow_all_weakeners") is True or fl.get(WEAKENER_VARS.get(name, "")) is True             or (ctx.vars or {}).get(WEAKENER_VARS.get(name, "")) is True:
        return True
    pri = weakeners_priority(ctx)
    return pri is None or name in pri


def _gate_weakeners(ctx: T.Ctx, v: dict) -> None:
    pri = weakeners_priority(ctx)
    if pri is not None and v.get("target_ending") == "III":
        v["iii_weakeners"] = list(pri)


def no_waste_cfg(pd: Any) -> dict:
    """user 2026-11-11 no wasted nodes: policy_overlays/36_user_no_wasted_nodes.json → no_wasted_nodes ({} = off)."""
    c = pd_get(pd, "no_wasted_nodes", None)
    return c if isinstance(c, dict) and c.get("enabled", True) else {}


def _e2_carry(ctx: T.Ctx) -> Optional[bool]:
    """policy_ops.build_vars' has_e2_carry (精二 主C; 文明开化 counts 机械师) without the rest of build_vars.
    GAP-NR-01 (policy_ops.E2_CARRY_WIDE_ON): the shared policy_ops.has_e2_carry — also the profile's main_c (突击战术
    赤刃明霄陈) and T0/T1 6★; temporary / hired never count."""
    try:
        from bfpilot import policy_ops as O
        if getattr(O, "E2_CARRY_WIDE_ON", False):
            return O.has_e2_carry(ctx)
        carries = tuple(O.MAIN_CARRIES) + (("机械师",) if O.squad_profile(ctx) == "文明开化" else ())
        return any(O.is_e2(ctx, n) for n in carries)
    except Exception:                                  # noqa: BLE001 - an extra var never breaks the rules
        return None


def _portal_relax_on() -> bool:
    try:
        from bfpilot import policy_nodes as _PN
        return bool(getattr(_PN, "USER_PORTAL_RELAX_ON", False))
    except Exception:                                  # noqa: BLE001
        return False


def event_battle_default(ctx: T.Ctx, v: dict, key: str) -> tuple[bool, str]:
    """user 2026-11-11 no wasted nodes (「不要浪费自己走过的和要走的每个节点」): with flags.user_ok_event_battle UNSET an
    event battle (狭路 / 赶跑 …, key event_battle_default) or the 溯源 entry (key portal_default) is acceptable when
    no_wasted_nodes.<key>.if holds - life>7 (H-06), the team can handle it (flags.strong_team or an E2 main carry),
    and not the 一结局低藏 floor 5 (「五层不打仗」).  The user fights every battle; the Q-10 gate still asks first."""
    cfg = no_waste_cfg(ctx.pd).get(key)
    if not isinstance(cfg, dict) or not cfg.get("enabled", True) or not cfg.get("if"):
        return False, ""
    cv = dict(v)
    cv["strong_team"] = bool(v.get("strong_team"))
    if cv.get("has_e2_carry") is None:
        cv["has_e2_carry"] = bool(_e2_carry(ctx))
    expr = cfg.get("if")
    if key == "portal_default" and _portal_relax_on():
        # user 2026-11-14 22:0x 「生命 >7； 这个不需要」 (policy_nodes.USER_PORTAL_RELAX_ON): the 溯源 default drops life>7
        expr = re.sub(r"\blife\s*>\s*7\s+and\s+", "", str(expr))
    if WIN_LIFE_OFF_ON:
        # WIN-LIFE-01 (user 2026-11-15 「以他们为准，不要在意生命值」; x2048x 湖中仙女 / 鸭托邦 at life 7): any known life
        expr = re.sub(r"\blife\s*>\s*7\b", "life>=1", str(expr))
    val, miss = cond(expr, ctx, cv)
    why = f"{key}: {cfg['if']} " + ("成立" if val else ("不成立" if val is False else f"未知(缺{miss})"))
    return bool(val), why


# (name, needs E2) - fallback of thresholds.anti_stealth_ops.  复核 2026-11-11 (C-EV-17): 凯尔希·思衡托 has no 隐匿失效 in
# blackflow.db (talents / skills) → removed; 银灰 (鹰眼视觉) / 伊内丝 (影哨) break stealth by their E2 talent
ANTI_STEALTH_OPS = (("凛御银灰", True), ("银灰", True), ("伊内丝", True))


def anti_stealth_from_squad(st: Any, pd: Any) -> bool:
    """True when the squad has a 破隐 operator (thresholds.anti_stealth_ops: 凯尔希·思衡托; 精二凛御银灰 S3).  A user
    flag (flags.anti_stealth) wins - rule_vars reads the flags first."""
    ops = pd_get(pd, "thresholds.anti_stealth_ops", None)
    pairs = []
    for e in (ops if isinstance(ops, list) else []):
        if isinstance(e, dict) and e.get("name"):
            pairs.append((str(e["name"]), bool(e.get("e2"))))
        elif isinstance(e, str):
            pairs.append((e, False))
    for name, e2 in (pairs or list(ANTI_STEALTH_OPS)):
        for o in (getattr(st, "squad", None) or []):
            if norm(o.name) == norm(name) and (not e2 or o.promoted):
                return True
    return False


def event_round_vars(entry: Optional[dict], ev: EventPage, ctx: T.Ctx, vars: dict) -> dict:
    """调谐仪式 (src035, RRRRRROAR BV1MRKP6CErt): which round is on screen (events.<t>.round_by_option) and the round the
    single 源私钥 should cover (key_target): only one item missing from this round on → that round; ≥2 missing → round 2
    (焚毁「文明」) when it is missing, else the last missing round.  Items of later rounds are still held, so the answer
    is the same as counting at the entrance."""
    out: dict = {}
    if not entry or not isinstance(entry.get("round_by_option"), dict):
        return out
    rnd = None
    for t, r in entry["round_by_option"].items():
        if find_option(ev.options, [t]) is not None:
            rnd = int(r)
            break
    if rnd is None:
        return out
    out["tuning_round"] = rnd
    items = entry.get("round_items") or {}
    missing = [int(r) for r, it in sorted(items.items(), key=lambda kv: int(kv[0]))
               if int(r) >= rnd and not holds(ctx.state, str(it))]
    if missing:
        out["key_target"] = missing[0] if len(missing) == 1 else (2 if 2 in missing else missing[-1])
    return out


def event_vars(entry: Optional[dict], ev: EventPage, ctx: T.Ctx) -> dict:
    v = rule_vars(ctx)
    v.update(event_round_vars(entry, ev, ctx, v))
    return v


def event_advice(entry: Optional[dict], ctx: T.Ctx, vars: dict, key: str = "advice") -> list[str]:
    """events.<title>.advice (v0.7-K): hint lines for the user ({text, if?, cite}).  An item without 'if' is always
    shown; one with 'if' only when it is True (unknown → hidden).  Text only: the user still decides (tier picks, swaps)."""
    out: list[str] = []
    for a in ((entry or {}).get(key) or []):
        if isinstance(a, str):
            out.append(a)
            continue
        if not isinstance(a, dict) or not a.get("text"):
            continue
        if "if" in a:
            val, _ = cond(a.get("if"), ctx, vars)
            if val is not True:
                continue
        out.append(str(a["text"]) + (f" [{a['cite']}]" if a.get("cite") else ""))
    return out


_AP_COST_RE = re.compile(r"消耗\s*(\d+)\s*点?行动力")


def ap_cost(shorthand: str, opt: Optional[EventOption]) -> int:
    """Action points an option costs (shorthand '3行动力…' or the effect '消耗3行动力'); 0 = none."""
    m = re.match(r"^(\d+)行动力", shorthand or "")
    if m:
        return int(m.group(1))
    if opt is not None:
        m = _AP_COST_RE.search((opt.effect or "") + (opt.raw or ""))
        if m:
            return int(m.group(1))
    return 0


def dance_reach(entry_life: int, costs: list[int], first_floor: int, later_floor: int = 8) -> int:
    """Rounds danced with no refund under dance_choice's floors (EV-16: round 1 needs first_floor, later rounds
    life ≥ later_floor, and life − cost ≥ 1).  src049: 13 → 4, 19 → 7, 22 → 8."""
    life, n = int(entry_life), 0
    for i, c in enumerate(costs):
        need = first_floor if i == 0 else later_floor
        if life < need or life - c < 1:
            break
        life -= c
        n += 1
    return n


SEEN_EVENT_VARS = {"seen_heavy_contract": "沉重的契约", "seen_lake_fairy": "湖中仙女"}
PRECIOUS_ITEMS = ("结构性原理", "简易遥控器", "一次性喷气背包", "力反馈方向盘", "坎诺特特快", "小八界")
CHEAP_ITEMS = ("报废轮子", "报废假肢", "标准引擎", "鸣笛", "紧急逃生座椅")
_MOVE_NAMES = {norm(n) for n in list(T.MOVE_ITEMS) + list(T.MOVE_ITEM_ALIASES)}


def count_parts(st: Any, name: str) -> int:
    """count('回声玉米') in policy conditions (M-MB-01): parts whose name contains it."""
    n = norm(name)
    return sum(1 for x in part_names(st) if n and n in x)


# ---- 幻术杯 钠镓 BV1CgW86nE7x (团结阵线 塔露拉开; 四层洞内 取景胜地 败北, 命 2/10 盾 0 持 2 件恋心草) ----------------------
# Shared by policy_nodes (route / 溯源), policy_shop (buy / sell), policy_loot (2选1) and this module (event battles, dance).
# 恋心草: every leak costs 1 more 目标生命 per plant held, so one leak costs 1 + n.  leaks_to_die = ceil((life + shield) /
# (1 + n)); unknown life → None (the rules stay silent); a stale life counts (battles only take life: an upper bound).
# VOD-NA-LIFE-01 (F3+, leaks_to_die ≤ 1): no optional fight / 误入奇境 / dance, sell 恋心草 at the next shop, head for the
#   exit (狭路相逢 is still fought: user 2026-11-13, its failure costs no target life; the floor boss stays the exit).
# VOD-NA-LP-02 (F3+): hold at most max(1, (life + shield − 1) // 2) 恋心草 — no buying / picking past it, the extras are
#   sold at the next shop.  The 多边 恋心草 farm (89j VOD-PD-ECO-01, its own perfect-streak / life > 3 / sell-after-leak
#   gates) outranks this cap while it holds; VOD-NA-LIFE-01 outranks the farm.
NA_LIFE01_ON = True             # test switch: VOD-NA-LIFE-01 one leak kills (leaks_to_die ≤1, F3+) → no optional fight
NA_LP02_ON = True               # test switch: VOD-NA-LP-02 from F3 hold ≤ max(1, (life+shield−1)//2) 恋心草
NA_TEMP_OPS_ON = True           # test switch: has()/has_e2() never count a 应急 / support temporary operator (团结阵线 棋盒)
LOVEGRASS = "恋心草"
NA_LIFE01_FLOOR = 3
NA_LIFE01_CITES = ["VOD-NA-LIFE-01", "钠镓 BV1CgW86nE7x 55:20–63:50", "解说(幻术杯) BV1CgW86nE7x 43:00"]
NA_LP02_CITES = ["VOD-NA-LP-02", "钠镓 BV1CgW86nE7x 25:11", "解说(幻术杯) BV1CgW86nE7x 29:00"]

# ---- 2026-11-15 winners' adoption (user 「如果最后赢了，就接纳他们的所有决策」; on the life rules taken from LOST runs:
# 「以他们为准，不要在意生命值」).  Every switch below is the new behaviour; False = the old rule (tests patch them off).
# The only life floor left: never pick an option whose KNOWN life cost leaves ≤0 life, and an unknown / stale life still
# counts as 0 (LIFE_ZERO_GUARD / life_for_rules — recognition, not a gate).  Log: pilot_specs_pending/duel_default_fight.md
WIN_LIFE_OFF_ON = True          # WIN-LIFE-01: VOD-NA-LIFE-01 one-leak-kills (钠镓, lost) off everywhere; H-06/EV-12 life
#                                 cost options + life>7 event-battle gates → life after ≥1 (飘渺 / 哲三 / 青云 / x2048x)
WIN_DANCE_ON = True             # WIN-DANCE-01: 被歌颂的影子 — dance while life − cost ≥1 (no 9 / 8 floors)
WIN_Q10_FIGHT_ON = True         # WIN-Q10-01: user 2026-11-15 「Pick without asking」 for the winners' event battles
WIN_BLACK_BIRTH_ON = True       # WIN-EV-BB: 黑诞 和猎狗战斗到底 (x2048x E17, 绵阳怪兽 E6)
WIN_SNAKE_ON = True             # WIN-EV-SNAKE: 擒与缚 帮助蛇 (摩根 E11, 血狼 E10)
WIN_SUNNY_ON = True             # WIN-EV-SUNNY: 桑尼的邀请 hope_short_for_core_e2 derived (血狼 E01)
WIN_INFORMANT_ON = True         # WIN-EV-INFORMANT: 线人 → 梅兰德 on the IV line with <2 沙盘 (余余银 E03, 血狼 E05)
WIN_SILENT_ON = True            # WIN-EV-SILENT: 沉寂之屋 pay 2 life when life after ≥1, else 8 锭 (5 winners)
WIN_BUTTON_ON = True            # WIN-EV-BUTTON: 大红按钮 once the remaining legs are walk-only (摩根 E15, 皮蛋 #29, 青云 #58)
WIN_CIV_TALULAH_ON = True       # WIN-CIV-01: 文明开化 E2 lists count every E2 carry (血狼 塔露拉; has_e2_carry derivation)
WIN_SOUL_ON = True              # WIN-RT-SOUL: 余径 灵魂归宿 at ≥50 藏 with the 探险家 (x2048x B09)
WIN_BOND_ON = True              # WIN-RT-BOND: 不解之缘 with plain E2 银灰 / 塔露拉 / ≥3 E2 (x2048x B10)
WIN_GOLD_CUP_ON = True          # WIN-LT-GOLDCUP: relic_tiers.must_if 金酒之杯 at cash ≥40 (皮丶蛋丶丶 #33; overlay 99e row)
# ---- living小唯 BV1jnWz6vEpu (踏足遍历 机械师, 结局Ⅳ 143 藏, 38 battles all won), 2026-11-15 ----
WIN_BUTTON_F34_DECLINE_ON = True  # VOD-JN-RB-01 (user 「Yes, decline on F3/F4」): IV + 谒日之祈, F3/F4 button → 这也太可疑了
WIN_BUTTON_BOSS_AP_ON = True      # VOD-JN-RB-02: F5 button also when AP ≤ 1 + the AP the plan still needs to the boss
WIN_GANG_EMERGENCY_ON = True      # VOD-JN-GANG-01 (user 「Yes, auto-pick it」): 传奇团伙 扎穿货车车胎 at life+shield ≥8, E2 ≥4
WIN_GOLD_E2_ON = True             # VOD-JN-GOLD-01: 金色凝滞 查看无人机 (高级物资配给券 = 进阶任意干员 不消耗希望, DB)
#                                   when a recommended formal 6★ is not E2 and the hope does not cover it
WIN_JN_TABLE_ON = True            # GAP-JN-04 / VOD-JN-F6-01: fight-skip rows 种植园惊魂 F3, 丛林法则 / 恶意讨薪 F4, 灰坑 F5,
#                                   F6 不解之缘 / 贫瘠行军 with ≥5 E2 (overlay 99f rows read win_jn_table)
WIN_FIGHT_EVENTS = {             # WIN-Q10-01: event → option titles the user approved without asking (2026-11-15)
    "鸭托邦": ("故意挑事", "区区商人！"),
    "传奇团伙": ("扎穿货车车胎", "阻拦到底", "凭什么？", "就挑衅，怎么了？"),
    "湖中仙女": ("拿出诚意", "继续拿出诚意", "我不要困在这里！", "到此为止了！"),
    "黑诞": ("和猎狗战斗到底",),
}
WIN_CITES = ["用户 2026-11-15「如果最后赢了，就接纳他们的所有决策」", "用户 2026-11-15「以他们为准，不要在意生命值」"]
_LIFE_COST_N_RE = re.compile(r"消耗\s*(\d+)\s*目标生命")

# ---- 2026-11-15 GUIDE-RECHECK (guide-vs-script audits A / B / C; user decisions 2026-11-15) ------------------------
# GR-LIFE-ALL (user 2026-11-15 「All off」 under 「不要在意生命值」): every remaining life threshold in a rule condition
# collapses to the one floor that stays — a KNOWN life of ≥1 (life ≥N → life ≥1, life ≤N → life <1, half-life ≥N →
# half-life ≥1, so an option whose known life cost leaves ≤0 is still never taken).  An unknown / stale life still reads
# 0 (LIFE_ZERO_GUARD / life_for_rules: HUD misreads), so a ≥1 term stays False and a <1 term True, as before.
# Applied by the readers of: node_value.modifiers (M-06 / M-07 / M-31 / M-32 / M-RN-14 / M-RN-21 / M-RN-24 /
# M-CIV-06 / 07 / 10 …), macro_plan rules (MR-137..141, MR3-nodes-031, MR4-LOVE-02), battle_fight_skip conds (败叶(据点)),
# endings.weak_run_fallback, hunt_policy.<n>.life_never_if, the events in USER_LIFE_EVENT_TITLES (文明开化 沉重的契约
# alt life/2>=10, 洞中宝 life>7); code gates: policy_nodes.boss_gate (R-F-23 life ≥8), low_life_leak_skip,
# map_vars life_not_low, macroplan.resource_adjust battle_mult.  NOT touched: VOD-JN-GANG-01 「命+盾 ≥8」 (user-approved,
# WIN_GANG_EMERGENCY_ON; `life+shield` is not a plain life term) and LIFE_ZERO_GUARD.
USER_LIFE_ALL_OFF_ON = True
USER_LIFE_EVENT_TITLES = ("沉重的契约", "洞中宝")
USER_LIFE_CITES = ["GR-LIFE-ALL", "用户 2026-11-15「All off」「不要在意生命值」"]
_UL_HALF_RE = re.compile(r"\blife\s*/\s*2\s*(>=|>)\s*(\d+)")
_UL_GE_RE = re.compile(r"\b(life_raw|life)\s*(>=|>)\s*(\d+)(?![\d.])")
_UL_LE_RE = re.compile(r"\b(life_raw|life)\s*(<=|<)\s*(\d+)(?![\d.])")


def user_life_expr(expr: Any) -> Any:
    """GR-LIFE-ALL: `expr` with every plain life threshold moved to the ≥1 floor (unchanged when the switch is off,
    for a non-string, or for a threshold already at / below the floor: life>=0, life>=1, life<1 stay)."""
    if not USER_LIFE_ALL_OFF_ON:
        return expr
    return _life_rewrite(expr)


# GR-LIFE-PREFS (user 2026-11-15 「Drop them too」): the life-driven PREFERENCES, not gates, go to the same floor —
# macroplan.resource_adjust heal_nodes bonus, special_nodes.safe_corner.pick2_rank life rows (坐下休息 / 目标生命上限+3),
# 色味不同源 alt life ≤7 (鱼), 文明开化 events._gate_by_floor.4 life ≥10, 大红按钮 fallback life >7, the floor
# checklist 「生命 ≥8」 item.  The floor (a known cost never to ≤0), LIFE_ZERO_GUARD and VOD-JN-GANG-01 stay.
USER_LIFE_PREFS_OFF_ON = True
USER_LIFE_PREF_EVENT_TITLES = ("色味不同源", "大红按钮")


def user_life_pref_expr(expr: Any) -> Any:
    """GR-LIFE-PREFS: like user_life_expr, for the preference rows (own switch)."""
    if not USER_LIFE_PREFS_OFF_ON:
        return expr
    return _life_rewrite(expr)


def _life_rewrite(expr: Any) -> Any:
    if not isinstance(expr, str) or "life" not in expr:
        return expr
    s = _UL_HALF_RE.sub("life/2>=1", expr)

    def _ge(m: "re.Match") -> str:
        need = int(m.group(3)) + (1 if m.group(2) == ">" else 0)
        return m.group(0) if need <= 1 else f"{m.group(1)}>=1"

    def _le(m: "re.Match") -> str:
        top = int(m.group(3)) - (1 if m.group(2) == "<" else 0)
        return m.group(0) if top < 1 else f"{m.group(1)}<1"
    return _UL_LE_RE.sub(_le, _UL_GE_RE.sub(_ge, s))


def user_life_entry(entry: Any, fn: Any = None) -> Any:
    """GR-LIFE-ALL for an events.<title> entry: a copy with the rules / alt / pay conditions rewritten by `fn`
    (default user_life_expr; user_life_pref_expr for USER_LIFE_PREF_EVENT_TITLES)."""
    fn = fn or user_life_expr
    if not isinstance(entry, dict) or fn(" life>=9") == " life>=9":
        return entry                                   # the switch behind `fn` is off
    out = dict(entry)
    for k in ("rules", "alt", "pay"):
        seq = entry.get(k)
        if isinstance(seq, list):
            out[k] = [({**r, "if": fn(r.get("if"))} if isinstance(r, dict) and "if" in r else r)
                      for r in seq]
    if "if" in entry:
        out["if"] = fn(entry.get("if"))
    return out


# GR-CIV-INFORMANT (audit C Doc3 §3.2, 金乌 「双沙盘别在二层太早拿」 outranks the other winners for 文明开化): the
# WIN-EV-INFORMANT row (overlay 99e) gets `(floor>=3 or squad_profile!='文明开化' or not gr_civ_informant)`.
GR_CIV_INFORMANT_ON = True
# GR-CIV-CASH50 (audit C Doc3 §3.4, 金乌 CIV-44 「留 ~50 锭等传奇团伙紧急版」): overlay 99g target row (MR-085 was 通用 only)
GR_CIV_CASH50_ON = True


def win_fight_ok(event_title: str, option_title: str) -> bool:
    """WIN-Q10-01: the user approved this winner's event-battle option without a confirmation stop."""
    if not WIN_Q10_FIGHT_ON:
        return False
    for ev_t, opts in WIN_FIGHT_EVENTS.items():
        if ev_t in (event_title or "") and any(title_match(option_title or "", o) or norm(o) == norm(option_title)
                                               for o in opts):
            return True
    return False


def life_after_cost(life: int, text: str) -> Optional[int]:
    """WIN-LIFE-01: life left after an option's KNOWN life cost (None = no life cost in the text)."""
    t = text or ""
    keep1 = "至少保留1目标生命" in t
    m = _LIFE_COST_N_RE.search(t)
    if m:
        after = life - int(m.group(1))
        return max(after, 1) if keep1 and life >= 1 else after
    if re.search(r"一半.{0,3}目标生命", t):
        return life // 2
    if LIFE_COST_RE.search(t):
        m2 = re.search(r"目标生命值上限\s*-\s*(\d+)", t)
        return life - int(m2.group(1)) if m2 else life - 1
    return None


def win_vars(ctx: T.Ctx, v: dict) -> None:
    """2026-11-15 winners' adoption: the switch-backed vars the overlay 99e rows read (all False with a switch off)."""
    st = ctx.state
    v.setdefault("win_life_ok", bool(WIN_LIFE_OFF_ON and life_for_rules(st) >= 1))
    v.setdefault("win_black_birth", WIN_BLACK_BIRTH_ON)
    v.setdefault("win_snake", WIN_SNAKE_ON)
    v.setdefault("win_informant", WIN_INFORMANT_ON)
    v.setdefault("win_silent", WIN_SILENT_ON)
    v.setdefault("win_button", WIN_BUTTON_ON)
    v.setdefault("win_soul", WIN_SOUL_ON)
    v.setdefault("win_bond", WIN_BOND_ON)
    v.setdefault("win_civ", WIN_CIV_TALULAH_ON)
    v.setdefault("gr_civ_informant", GR_CIV_INFORMANT_ON)          # 2026-11-15 GUIDE-RECHECK (金乌: not on F2)
    v.setdefault("gr_civ_cash50", GR_CIV_CASH50_ON)                # GR-CIV-CASH50 (overlay 99g, CIV-44)
    if v.get("squad_profile") is None and WIN_INFORMANT_ON:
        try:
            from bfpilot import policy_ops as _O
            v["squad_profile"] = _O.squad_profile(ctx)
        except Exception:                              # noqa: BLE001
            pass
    if v.get("win_civ_e2_count") is None:
        n = 0
        if WIN_CIV_TALULAH_ON:
            try:
                from bfpilot import policy_ops as _O
                n = len(_O.e2_carries(ctx))
            except Exception:                          # noqa: BLE001 - an extra var never breaks the rules
                n = 0
        v["win_civ_e2_count"] = n
    if v.get("button_rest_walk_only") is None:
        v["button_rest_walk_only"] = bool(WIN_BUTTON_ON and button_rest_walk_only(ctx))
    v.setdefault("win_button_f34", WIN_BUTTON_F34_DECLINE_ON)
    v.setdefault("win_gang_emergency", WIN_GANG_EMERGENCY_ON)
    v.setdefault("win_jn_table", WIN_JN_TABLE_ON)
    if v.get("gold_ticket_e2") is None:
        v["gold_ticket_e2"] = bool(WIN_GOLD_E2_ON and gold_ticket_e2(ctx, v))
    if v.get("ph_em01_block") is None and WIN_GANG_EMERGENCY_ON:
        try:                                           # VOD-PH-EM-01 still applies to the 传奇团伙 紧急 (user 11-15)
            from bfpilot import policy_nodes as _PN
            v["ph_em01_block"] = bool(_PN.ph_em01_reason(ctx, v.get("floor")))
        except Exception:                              # noqa: BLE001
            v["ph_em01_block"] = False
    if v.get("button_ap_to_boss") is None:
        v["button_ap_to_boss"] = bool(WIN_BUTTON_BOSS_AP_ON and button_ap_to_boss(ctx))
    if WIN_SUNNY_ON and v.get("hope_short_for_core_e2") is None:
        hs = hope_short_for_core_e2(ctx, v)
        if hs is not None:
            v["hope_short_for_core_e2"] = hs


def button_rest_walk_only(ctx: T.Ctx) -> bool:
    """WIN-EV-BUTTON (摩根 BV1onWD6PE9e E15: pressed mid-F5, then walked to 无人商店 / 绿店 / 回滚文明): 祭日之契 breaks a
    part after one move, so the button is fine once no planned leg after this node needs a part.  Reads
    flags.plan_ahead.legs (policy_nodes' memo [{'cell', 'via': 'walk'|<item>}…], written at the last plan, i.e. before
    the step onto this node: legs[0] is the leg INTO the button, the rest come after it).  Unknown → False."""
    pa = (ctx.state.flags or {}).get("plan_ahead")
    if not isinstance(pa, dict) or (pa.get("floor") is not None and pa.get("floor") != ctx.state.floor):
        return False
    legs = pa.get("legs")
    if not isinstance(legs, list) or not legs:
        return False
    return all(isinstance(l, dict) and str(l.get("via") or "walk") == "walk" for l in legs[1:])


def gold_ticket_e2(ctx: T.Ctx, v: dict) -> bool:
    """VOD-JN-GOLD-01 (living小唯 BV1jnWz6vEpu 44:53–44:55: 金色凝滞 → 酒神(进阶) 0, [推断] 查看无人机): a formal 6★ member
    that is the main C, in MAIN_CARRIES or a T0/T1 6★ is still E1 and the hope on hand is below its promotion cost."""
    hope = v.get("hope")
    if not isinstance(hope, int) or isinstance(hope, bool):
        return False
    try:
        from bfpilot import policy_ops as _O
        mc = _O.main_carry(ctx, v)
        for e in ctx.state.squad or []:
            if e.promoted or temporary_entry(e) or getattr(e, "temp", False):
                continue
            n = _O.base_name(e.name)
            if _O.rarity(ctx, n) != 6:
                continue
            rec = _O.same_op(n, mc) or any(_O.same_op(n, x) for x in _O.MAIN_CARRIES) \
                or _O.six_star_tier(ctx, n) in ("T0", "T1")
            if rec and hope < int(_O.promote_cost(ctx, n) or 6):
                return True
    except Exception:                                  # noqa: BLE001
        return False
    return False


def button_ap_to_boss(ctx: T.Ctx) -> bool:
    """VOD-JN-RB-02 (living小唯 BV1jnWz6vEpu 2:40:28: F5 余径 AP2 → 大红按钮 → 灰坑 → 「加工品前往 −1」 → boss at AP0;
    x2048x 3:18:01 AP1): what is left of the committed plan after this node is only the way to the floor exit / boss
    (flags.plan_ahead.legs[1:]: no more visits, the last leg the exit) and the AP on hand is at most 1 + what those legs
    cost — the remaining AP is exactly the walk to the boss.  Unknown AP / plan → False."""
    ap = getattr(ctx.state, "ap", None)
    pa = (ctx.state.flags or {}).get("plan_ahead")
    if not isinstance(ap, int) or isinstance(ap, bool) or not isinstance(pa, dict):
        return False
    if pa.get("floor") is not None and pa.get("floor") != ctx.state.floor:
        return False
    legs = pa.get("legs")
    if not isinstance(legs, list) or len(legs) < 2 or not all(isinstance(l, dict) for l in legs):
        return False
    if legs[-1].get("purpose") != "exit" or any(not isinstance(l.get("ap"), int) for l in legs[1:]):
        return False
    if any(l.get("purpose") == "visit" for l in legs[1:]):
        return False                                   # more nodes planned after the button: not yet
    return ap <= 1 + sum(int(l["ap"]) for l in legs[1:])


def hope_short_for_core_e2(ctx: T.Ctx, v: dict) -> Optional[bool]:
    """WIN-EV-SUNNY (血狼 BV1y2xh6aEHY E01 桑尼的邀请 → 梳理绒毛 +3 希望): the main carry is not E2 yet and the hope on hand
    is below its promotion cost (policy_ops.promote_cost; 6★ fallback 6).  Unknown hope / no main carry → None."""
    hope = v.get("hope")
    if not isinstance(hope, int) or isinstance(hope, bool):
        return None
    try:
        from bfpilot import policy_ops as _O
        mc = _O.main_carry(ctx, v)
        if not mc or not _O.in_squad(ctx, mc):
            return None
        if _O.is_e2(ctx, mc):
            return False
        cost = None
        fn = getattr(_O, "promote_cost", None)
        if fn is not None:
            try:
                cost = fn(ctx, mc)
            except Exception:                          # noqa: BLE001
                cost = None
        cost = cost if isinstance(cost, int) and not isinstance(cost, bool) else 6
        return hope < cost
    except Exception:                                  # noqa: BLE001
        return None


def lovegrass_held(st: Any) -> int:
    """How many 恋心草 the parts box holds (each one adds 1 to every leak)."""
    return count_parts(st, LOVEGRASS)


def _life_shield(st: Any) -> Optional[tuple[int, int]]:
    life = getattr(st, "life", None)
    if life is None or isinstance(life, bool):
        return None
    try:
        return int(life), int(getattr(st, "shield", None) or 0)
    except (TypeError, ValueError):
        return None


def leaks_to_die(st: Any, extra_lovegrass: int = 0) -> Optional[int]:
    """ceil((life + shield) / (1 + 恋心草 held [+ extra])); None = life unknown."""
    ls = _life_shield(st)
    if ls is None:
        return None
    per = 1 + lovegrass_held(st) + max(0, int(extra_lovegrass))
    tot = max(0, ls[0] + ls[1])
    return -(-tot // per)


def _na_floor(ctx: T.Ctx, floor: Optional[int]) -> Optional[int]:
    fl = floor if floor is not None else getattr(ctx.state, "floor", None)
    return int(fl) if isinstance(fl, int) and not isinstance(fl, bool) else None


def one_leak_kills(ctx: T.Ctx, floor: Optional[int] = None) -> Optional[str]:
    """VOD-NA-LIFE-01: why one leak kills now (F3+, leaks_to_die ≤ 1), else None (switch off / F1–2 / unknown life).
    WIN-LIFE-01 (WIN_LIFE_OFF_ON): off — a lost run's lesson; the winners fought / farmed / entered at life 1–2."""
    if not NA_LIFE01_ON or WIN_LIFE_OFF_ON:
        return None
    fl = _na_floor(ctx, floor)
    if fl is None or fl < NA_LIFE01_FLOOR:
        return None
    k = leaks_to_die(ctx.state)
    if k is None or k > 1:
        return None
    life, sh = _life_shield(ctx.state) or (0, 0)
    n = lovegrass_held(ctx.state)
    return (f"一次漏怪就死(目标生命 {life} + 护盾 {sh} ≤ 1 + 恋心草 {n}, leaks_to_die={k}; VOD-NA-LIFE-01)")


def lovegrass_cap(ctx: T.Ctx, floor: Optional[int] = None) -> Optional[int]:
    """VOD-NA-LP-02: the most 恋心草 to hold from F3 on, max(1, (life + shield − 1) // 2); None = no cap (switch off /
    F1–2 / unknown life)."""
    if not NA_LP02_ON or WIN_LIFE_OFF_ON:              # WIN-LIFE-01: a lost run's life cap (皮蛋 farmed at life 1–2)
        return None
    fl = _na_floor(ctx, floor)
    if fl is None or fl < NA_LIFE01_FLOOR:
        return None
    ls = _life_shield(ctx.state)
    if ls is None:
        return None
    return max(1, (ls[0] + ls[1] - 1) // 2)


def temporary_entry(o: Any) -> bool:
    """A squad entry that is not a formal member: 应急雇佣 / 应急干员 (团结阵线 棋盒, hired) or the support / 应急 slot
    (source support_temp / emergency) — policy_ops._temporary's test; a (临时) recruit is a normal member."""
    return bool(getattr(o, "hired", False)) or (getattr(o, "source", "") or "") in ("support_temp", "emergency")


_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_CMP = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt,
        ast.GtE: operator.ge, ast.In: lambda a, b: a in b, ast.NotIn: lambda a, b: a not in b}


class _Missing(Exception):
    pass


def _fallback_eval(expr: str, vars: dict, funcs: dict) -> tuple[Optional[bool], list[str], Optional[str]]:
    """Tiny safe evaluator used only while policy_common is absent (same subset as pc.eval_cond)."""
    missing: list[str] = []
    try:
        tree = ast.parse(expr.replace("==", "==").strip(), mode="eval")
    except SyntaxError:
        return None, [], "free_text"

    def ev(n: ast.AST) -> Any:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in ("True", "False", "None"):
                return {"True": True, "False": False, "None": None}[n.id]
            if n.id not in vars or vars[n.id] is None:
                missing.append(n.id)
                raise _Missing(n.id)
            return vars[n.id]
        if isinstance(n, (ast.List, ast.Tuple)):
            return [ev(e) for e in n.elts]
        if isinstance(n, ast.BoolOp):
            vals = []
            for e in n.values:
                try:
                    vals.append(ev(e))
                except _Missing:
                    vals.append(None)
            if isinstance(n.op, ast.And):
                if any(x is not None and not x for x in vals):
                    return False
                if any(x is None for x in vals):
                    raise _Missing("?")
                return True
            if any(x for x in vals if x is not None):
                return True
            if any(x is None for x in vals):
                raise _Missing("?")
            return False
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return not ev(n.operand)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, right in zip(n.ops, n.comparators):
                r = ev(right)
                if not _CMP[type(op)](left, r):
                    return False
                left = r
            return True
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs:
            return funcs[n.func.id](*[ev(a) for a in n.args])
        raise ValueError(f"unsupported {type(n).__name__}")
    try:
        return bool(ev(tree)), [], None
    except _Missing:
        return None, sorted(set(m for m in missing if m != "?")), None
    except Exception as e:                    # noqa: BLE001
        return None, [], f"{type(e).__name__}: {e}"


def temp_mechanic_entry(o: Any) -> bool:
    """BUG-XL2-03 (血狼 BV1y2xh6aEHY 29:00, spec E02–E04): the one-battle 应急 / 后备精通 / support 机械师 never counts
    as owned (用户 2026-11-13 16:30 「临时的机械师不是正式的机械师 … 只能用一次」).  True for a 机械师 entry that is
    hired (应急雇佣) or came from the support / 应急 slot (source support_temp / emergency) — the same test as
    policy_ops._temporary; a (临时) recruit is a normal member."""
    if norm(getattr(o, "name", "") or "").split("(")[0] != norm("机械师"):
        return False
    return bool(getattr(o, "hired", False)) or (getattr(o, "source", "") or "") in ("support_temp", "emergency")


def cond(expr: Any, ctx: T.Ctx, vars: Optional[dict] = None) -> tuple[Optional[bool], list[str]]:
    """Evaluate a policy_data condition.  (value, missing names).  None = unknown → caller takes the
    conservative branch.  Free text that neither evaluator understands → (None, ['free_text:<expr>'])."""
    if expr is None or expr is True:
        return True, []
    if expr is False:
        return False, []
    vars = vars if vars is not None else rule_vars(ctx)
    st = ctx.state
    # 团结阵线 BV1CgW86nE7x (48:23 「凯尔希已离队」): its 棋盒 应急干员 join every area for one battle → never a member
    # (NA_TEMP_OPS_ON; before only the temporary 机械师 was excluded, so an 应急 凯尔希 opened has('凯尔希·思衡托') rows)
    def _tmp(o: Any) -> bool:
        return temp_mechanic_entry(o) or (NA_TEMP_OPS_ON and temporary_entry(o))
    funcs = {"holds": lambda n: holds(st, n), "holds_any": lambda *ns: any(holds(st, n) for n in ns),
             "has": lambda n: any(norm(o.name) == norm(n) and not _tmp(o) for o in st.squad),
             "has_e2": lambda n: any(norm(o.name) == norm(n) and o.promoted and not _tmp(o)
                                     for o in st.squad),
             # v10 UT-12: 黑流地脉 hounds etc. only in affected nodes → a node known OUTSIDE the range is not hit
             "utopia": lambda n: bool(st.flags.get(f"utopia_{n}")) and vars.get("in_utopia_range") is not False,
             "count": lambda n: count_parts(st, n)}
    if pc is not None and hasattr(pc, "eval_cond"):
        try:
            r = pc.eval_cond(str(expr), vars, funcs)
            if r.error == "free_text" or (r.error and r.value is None and not r.missing):
                return None, [f"free_text:{expr}"]
            return r.value, list(r.missing or [])
        except TypeError:
            try:
                r = pc.eval_cond(str(expr), vars)
                return r.value, list(r.missing or [])
            except Exception:
                pass
        except Exception:
            pass
    val, missing, err = _fallback_eval(str(expr), vars, funcs)
    if err:
        return None, [f"free_text:{expr}"]
    return val, missing


# ----------------------------------------------------------------------------------------------------------
# DB helpers (read-only Kb; every call may fail → None)
# ----------------------------------------------------------------------------------------------------------
def db_identify(ev: EventPage, ctx: T.Ctx) -> list[dict]:
    kb = ctx.kb
    if kb is None or not hasattr(kb, "identify_event"):
        return []
    try:
        return list(kb.identify_event(ev.title, [o.title for o in ev.options]) or [])
    except Exception:
        return []


def db_rows(ctx: T.Ctx, hit: Optional[dict]) -> list[dict]:
    kb = ctx.kb
    if kb is None or not hit or not hasattr(kb, "event_options"):
        return []
    try:
        return list(kb.event_options(hit.get("event_key"), hit.get("scene_id")) or [])
    except Exception:
        return []


def db_hints(ctx: T.Ctx, hit: Optional[dict]) -> list[str]:
    kb, out = ctx.kb, []
    if kb is None or not hit:
        return out
    key = hit.get("event_key")
    try:
        md = kb.maa_default(key) if hasattr(kb, "maa_default") else None
        if md:
            txt = md.get("option_text_json") or md.get("choose")
            out.append(f"MAA默认: {txt}")
    except Exception:
        pass
    try:
        for g in (kb.guide_advice(key) if hasattr(kb, "guide_advice") else [])[:4]:
            out.append(f"攻略: {g.get('option')} → {g.get('advice') or g.get('result')}")
    except Exception:
        pass
    return out


def is_battle_option(opt: EventOption, rows: list[dict]) -> bool:
    if norm(opt.title) in {norm(t) for t in BATTLE_OPTION_TITLES}:
        return True
    if BATTLE_EFFECT_RE.search(opt.effect or "") or BATTLE_EFFECT_RE.search(opt.raw or ""):
        return True
    for r in rows:
        if title_match(opt.title, r.get("choice_title") or "") and (r.get("outcome_kind") in BATTLE_OUTCOMES):
            return True
    return False


# ----------------------------------------------------------------------------------------------------------
# identify / choose / gate
# ----------------------------------------------------------------------------------------------------------
def identify(ev: EventPage, ctx: T.Ctx) -> dict:
    """{'title', 'policy': policy_data entry or None, 'special': bool, 'db': [...hits], 'rows': [...]}"""
    hits = db_identify(ev, ctx)
    rows = db_rows(ctx, hits[0]) if hits else []
    title = ev.title.strip()
    try:
        from bfpilot import evtable
        table = evtable.match_scene(title, ev.options, description=ev.description)
    except Exception:                                  # noqa: BLE001 - the table is an extra source
        table = None
    return {"title": title, "policy": pd_event(ctx.pd, title), "special": title in SPECIAL_TITLES,
            "db": hits, "rows": rows, "table": table}


def table_row(info: Optional[dict], title: str):
    """The events_all row of an on-screen option (None without a table match)."""
    try:
        from bfpilot import evtable
        return evtable.row_for((info or {}).get("table"), title)
    except Exception:                                  # noqa: BLE001
        return None


def resolve(event_title: str, shorthand: str, options: list[EventOption], ctx: T.Ctx,
            rows: Optional[list[dict]] = None) -> Optional[EventOption]:
    """Map a policy_data option shorthand to the on-screen option (by text)."""
    if not shorthand:
        return None
    sh = shorthand.strip()
    # generic leave
    if sh in ("离开", "不选", "不进/离开", "不跳/离开", "无事选项", "不敲"):
        al = ALIASES.get(event_title, {}).get(sh)
        if al:
            o = _resolve_alias(al, options)
            if o is not None:
                return o
        return leave_option(options)
    al = ALIASES.get(event_title, {}).get(sh)
    if al:
        o = _resolve_alias(al, options)
        if o is not None:
            return o
    # direct title / effect text
    o = find_option(options, [sh])
    if o is not None:
        return o
    n = norm(sh)
    eff = [x for x in options if n and (n in norm(x.effect) or n in norm(x.title))]
    if len(eff) == 1:
        return eff[0]
    # policy_common.match_option (digit-aware)
    if pc is not None and hasattr(pc, "match_option"):
        try:
            idx, _why = pc.match_option(sh, [option_text(x) for x in options])
            if idx is not None and 0 <= idx < len(options):
                return options[idx]
        except Exception:
            pass
    # DB: a row whose title/desc contains the shorthand core → its title on screen
    core = re.sub(r"[()（）→>+×x\s\d锭]", "", sh)
    for r in rows or []:
        txt = norm((r.get("choice_title") or "") + (r.get("choice_desc") or ""))
        if core and core in txt:
            o = find_option(options, [r.get("choice_title") or ""])
            if o is not None:
                return o
    return None


def _resolve_alias(al: list, options: list[EventOption]) -> Optional[EventOption]:
    if al and isinstance(al[0], list):             # chain: prefer later steps
        for step in reversed(al):
            o = find_option(options, step)
            if o is not None:
                return o
        return None
    return find_option(options, al)


def leave_option(options: list[EventOption], never: Optional[set] = None) -> Optional[EventOption]:
    never = never or set()
    opts = [o for o in options if norm(o.title) not in never]          # EV-09: a never title is no way out
    o = find_option(opts, LEAVE_TITLES)
    if o is not None:
        return o
    for x in opts:
        if LEAVE_EFFECT in norm(x.effect) or LEAVE_EFFECT in norm(x.raw):
            return x
    return None


def never_options(entry: Optional[dict], ctx: T.Ctx, vars: dict, table: Any = None) -> set[str]:
    """Normalized titles the policy forbids for this event, plus (EV-09) every on-screen option whose events_all
    row is kind 'never'."""
    out: set[str] = set()
    for t, r in (getattr(table, "rows", None) or {}).items():
        if getattr(r, "kind", "") == "never":
            out.add(t)
            out.update(norm(x) for x in (getattr(r, "titles", None) or []))   # keys are evtable.norm (？ ！ ， differ)
    if not entry:
        return out
    names = list(entry.get("never") or []) + list(entry.get("never_without_user") or [])
    if vars.get("target_ending") == "III":
        names += list(entry.get("never_if_ending_III") or [])
    lift = entry.get("never_unless_var")               # 2026-11-15 (overlay 99e): {option: var} — a true var lifts it
    lifted = [n for n in (lift or {}) if vars.get(str(lift[n])) is True] if isinstance(lift, dict) else []
    names = [n for n in names if n not in lifted]
    for n in names:
        for t in NEVER_ALIASES.get(n, [n]):
            out.add(norm(t))
    for n in lifted:                                   # also the events_all 'never' row of that option (EV-09)
        for t in NEVER_ALIASES.get(n, [n]):
            out.discard(norm(t))
    return out


def _pick_rule(entry: dict, ctx: T.Ctx, vars: dict) -> tuple[Optional[str], list[str], list[str]]:
    """Evaluate default/alt/rules/pay.  → (shorthand, why-lines, missing names)."""
    why: list[str] = []
    missing: list[str] = []
    seq = entry.get("rules") or entry.get("pay")
    if seq:
        for r in seq:
            if "else" in r:
                why.append("其余情况 → " + str(r["else"]))
                return str(r["else"]), why, missing
            val, miss = cond(r.get("if"), ctx, vars)
            missing += miss
            if val:
                why.append(f"{r.get('if')} 成立 → {r.get('option')}")
                return str(r.get("option")), why, missing
            if val is None:
                why.append(f"{r.get('if')} 未知(缺 {','.join(miss) or '?'}) → 按保守跳过")
        if entry.get("default"):
            return str(entry["default"]), why, missing
        return None, why, missing
    for alt in entry.get("alt") or []:
        val, miss = cond(alt.get("if"), ctx, vars)
        missing += miss
        if val:
            why.append(f"{alt.get('if')} 成立 → {alt.get('option')}")
            return str(alt.get("option")), why, missing
        if val is None:
            why.append(f"{alt.get('if')} 未知(缺 {','.join(miss) or '?'}) → 用默认")
    if "if" in entry and "else" in entry:           # 三重身-style
        val, miss = cond(entry.get("if"), ctx, vars)
        missing += miss
        if val:
            return str(entry.get("default")), why, missing
        return str(entry.get("else")), why, missing
    if entry.get("default"):
        return str(entry["default"]), why, missing
    return None, why, missing


def _pick_rule_candidates(entry: dict, ctx: T.Ctx, vars: dict) -> tuple[list[tuple[str, str, bool]], list[str]]:
    """EV-04: every rule / alt whose condition is True, in order, then the default / else last.
    → ([(shorthand, why, is_fallback)], missing names).  Unknown conditions count as False."""
    out: list[tuple[str, str, bool]] = []
    missing: list[str] = []
    seq = entry.get("rules") or entry.get("pay")
    if seq:
        tail = None
        for r in seq:
            if "else" in r:
                tail = (str(r["else"]), "其余情况 → " + str(r["else"]), True)
                break
            val, miss = cond(r.get("if"), ctx, vars)
            missing += miss
            if val:
                out.append((str(r.get("option")), f"{r.get('if')} 成立 → {r.get('option')}", False))
        if tail is None and entry.get("default"):
            tail = (str(entry["default"]), f"默认 {entry['default']}", True)
        if tail is not None:
            out.append(tail)
        return out, missing
    for alt in entry.get("alt") or []:
        val, miss = cond(alt.get("if"), ctx, vars)
        missing += miss
        if val:
            out.append((str(alt.get("option")), f"{alt.get('if')} 成立 → {alt.get('option')}", False))
    if "if" in entry and "else" in entry:           # 三重身-style
        val, miss = cond(entry.get("if"), ctx, vars)
        missing += miss
        out.append((str(entry.get("default") if val else entry.get("else")), "if/else", True))
    elif entry.get("default"):
        out.append((str(entry["default"]), f"默认 {entry['default']}", True))
    return out, missing


def _table_cond(title: str, opt_title: str, ctx: T.Ctx, vars: dict) -> Optional[str]:
    tbl = pd_get(ctx.pd, f"events_table_conds.{title}", None) or {}
    if not isinstance(tbl, dict):
        return None
    for k, v in tbl.items():
        if title_match(opt_title, k) and isinstance(v, str):
            return v
    return None


def _trow(m: Any, title: str):
    """The SceneMatch row of an on-screen option.  match.rows is keyed by evtable.norm (？ ！ ， “ kept apart from
    policy_events.norm) - looking it up with norm() missed 18 table titles (守卫和平！ 放开我！ 这是什么戏法？ …)."""
    try:
        from bfpilot import evtable
        return m.rows.get(evtable.norm(title))
    except Exception:                                  # noqa: BLE001
        return None


def table_choice(info: dict, ev: EventPage, ctx: T.Ctx, vars: dict, never: set,
                 conditional_only: bool = False) -> tuple[Optional[EventOption], str, Optional[str]]:
    """EV-03: the events_all answer for this scene → (option | None, why, guess).  (a) never rows skipped; (b) a single
    forced / fallback row; (c) conditional rows with a machine condition (policy_data events_table_conds) in priority
    order; (d) the first default row; (e) an ask_user row → None with a guess; (f) None."""
    m = info.get("table")
    if m is None:
        return None, "", None
    title = info.get("title") or ev.title
    on = [(o, _trow(m, o.title)) for o in ev.options]
    on = [(o, r) for o, r in on if r is not None and r.kind != "never" and norm(o.title) not in never]
    if not conditional_only and len(ev.options) == 1 and on and on[0][1].kind in ("forced", "fallback"):
        return on[0][0], f"表 {m.event_key}/{m.scene_id}: 本页只有「{on[0][0].title}」({on[0][1].kind})", None
    for o, r in sorted(on, key=lambda t: t[1].priority):
        if r.kind != "conditional":
            continue
        expr = _table_cond(title, o.title, ctx, vars)
        if expr is None:
            continue
        val, _ = cond(expr, ctx, vars)
        if val is True:
            return o, f"表 {m.event_key}/{m.scene_id}: {expr} 成立 → {o.title}", None
    if conditional_only:
        return None, "", None
    for o, r in sorted(on, key=lambda t: t[1].priority):
        if r.kind == "default":
            return o, f"表 {m.event_key}/{m.scene_id}: 默认 {o.title}", None
    for o, r in sorted(on, key=lambda t: t[1].priority):
        if r.kind == "ask_user":
            return None, f"表 {m.event_key}/{m.scene_id}: 该情况问用户", o.title
    return None, "", None


def forced_table_option(info: dict, ev: EventPage, ctx: T.Ctx, never: set
                        ) -> Optional[tuple[str, str, list[str]]]:
    """EV-05 (verify 2026-11-11): a page whose only non-never option is an events_all 'forced' row (the forced battle
    pages 阻拦到底 / 就挑衅，怎么了？ / 这下有麻烦了 / 你将见证… / 这块石板…, and 守卫和平！ next to the never 从长计议) IS that
    row: the event's entry-scene rules (else ask_user / 离开) do not apply to it.  The gate still decides (守卫和平！ →
    NEEDS_USER / FORBIDDEN at life ≤7).  A policy-never title (区区商人！) passes only after the event's battle was
    committed (flags.event_battle_commit)."""
    m = info.get("table")
    if m is None:
        return None
    live = [(o, _trow(m, o.title)) for o in ev.options]
    live = [(o, r) for o, r in live if r is None or r.kind != "never"]
    if len(live) != 1 or live[0][1] is None or live[0][1].kind != "forced":
        return None
    o, r = live[0]
    if norm(o.title) in never:
        if not commit_covers(ev, ctx, o.title):
            if ZS_BUG01_ON and norm(o.title) == norm(DUCK_FORCED_TITLE):
                # BUG-ZS-01: say what the page is instead of 「规则选无事选项但画面上没有」
                return None, (f"「{ev.title}」本页只剩强制选项「{o.title}」(故意挑事的后续, 艰难战斗), 但没有记录到你同意"
                              f"「{DUCK_PICK_TITLE}」(Q-10) → 问你: 同意就运行 pilot.py do \"{o.title}\""), \
                    ["BUG-ZS-01", "VOD-MG-EV-04", "EV-05", "Q-10", "H-07"]
            return None
    return o.title, f"表 {m.event_key}/{m.scene_id}: 本页唯一可选「{o.title}」(forced, EV-05)", ["events_all", "EV-05"]


# BUG-ZS-01 (幻术杯 哲三 BV1iaW16HEoT 1:03:25 四层奇境 鸭托邦: the forced single-option page 「区区商人！」 (已选中) → pilot stop).
# Why it stopped even when the user had agreed: flags.event_battle_commit was only written by option_decision's own ✓
# — never reached for 故意挑事 (NEEDS_USER_TITLES → the pilot stops and the USER runs `pilot.py do`), and engine.do_action
# wrote no memo.  So the VOD-MG-EV-04 continuation (gate_why / forced_table_option) never saw a commit.  Now: the user's
# `do` of a battle option (or of ✓ on it) records the commit (user_ok), the pilot may then press ✓ on THAT option without
# asking again, and 「区区商人！」 passes only after 「故意挑事」 (a commit for that option — the pilot never confirms
# 故意挑事 without the user's OK).  No commit → still asks, with a clear question.
ZS_BUG01_ON = True              # test switch: BUG-ZS-01 鸭托邦 区区商人！ forced page after the user's 故意挑事 OK
DUCK_PICK_TITLE = "故意挑事"
DUCK_FORCED_TITLE = "区区商人！"


def commit_covers(ev: EventPage, ctx: T.Ctx, title: str) -> bool:
    """flags.event_battle_commit is for this event (and, BUG-ZS-01, for 「区区商人！」 only when the committed option is
    故意挑事 or the page itself)."""
    commit = (ctx.state.flags or {}).get("event_battle_commit")
    if not (isinstance(commit, dict) and commit.get("event") == ev.title.strip()):
        return False
    if ZS_BUG01_ON and norm(title) == norm(DUCK_FORCED_TITLE):
        return norm(str(commit.get("option") or "")) in {norm(DUCK_PICK_TITLE), norm(DUCK_FORCED_TITLE)}
    return True


def user_do_memo(page: Page, action: Any, ctx: T.Ctx) -> dict:
    """BUG-ZS-01: memo for the user's `pilot.py do` on an event page.  Tapping (or confirming ✓ on) an option that is /
    leads to a battle = the user's Q-10 OK → flags.event_battle_commit (user_ok).  Picking a non-battle option instead
    drops an earlier user commit of the same event.  {} = nothing to record (switch off / not an event option)."""
    if not ZS_BUG01_ON or page is None or page.kind != PageKind.EVENT or not isinstance(page.payload, EventPage):
        return {}
    ev = page.payload
    kind = getattr(action, "kind", None)
    if kind == ActKind.EVENT_OPTION:
        opt = find_option(ev.options, [str(getattr(action, "target", "") or "")])
    elif kind == ActKind.EVENT_CONFIRM:
        opt = next((o for o in ev.options if o.selected), None)
    else:
        return {}
    if opt is None:
        return {}
    commit = _battle_commit(ev, ctx, opt)
    if commit:
        return {"flags.event_battle_commit": {**commit, "user_ok": True}}
    old = (ctx.state.flags or {}).get("event_battle_commit")
    if isinstance(old, dict) and old.get("user_ok") and old.get("event") == ev.title.strip():
        return {"flags.event_battle_commit": None}
    return {}


def flag_low(info: dict, ev: EventPage, title: Optional[str], reason: str, cites: list[str]
             ) -> tuple[Optional[str], str, list[str]]:
    """EV-07: a pick whose events_all row is confidence 'low' is flagged (EVT-LOW); a low conditional / ask_user row
    that costs something is not auto-picked (→ ask, with the pick as the guess).  EV-09: never a table never-row."""
    if title is None:
        return title, reason, cites
    m = info.get("table")
    r = table_row(info, title)
    if r is None:
        return title, reason, cites
    if r.kind == "never":
        return None, f"「{title}」在事件表里是 never(EV-09)；建议: 问用户", list(cites) + ["EV-09", "H-07"]
    if r.confidence != "low":
        return title, reason, cites
    opt = find_option(ev.options, [title])
    eff = (r.effect or "") + (opt.effect if opt is not None else "")
    tag = f"[事件表低置信度 {m.event_key}/{m.scene_id}] "
    if r.kind in ("conditional", "ask_user") and LOW_CONF_COST_RE.search(eff):
        return None, tag + f"建议「{title}」但它要付代价且置信度低 → 问用户", list(cites) + ["EVT-LOW", "H-07"]
    return title, tag + reason, list(cites) + ["EVT-LOW"]


TEMP_AGENCY_TITLE = "临时中介所"
TEMP_AGENCY_KEY = "vod_hx.temp_agency"
TEMP_AGENCY_PROMOTE = "可靠的中介值得信任"
_OP_CLASSES = ("先锋", "近卫", "重装", "辅助", "医疗", "狙击", "术师", "特种")


def want_promote_le5star(ev: EventPage, ctx: T.Ctx, vars: dict) -> tuple[bool, str]:
    """BUG-HX-03 (幻术杯 青岛萌香 BV1aqWa66EUV E12 1:49:35 临时中介所; events_all hire1 「choose: if want_promote_le5star」):
    the rule variable was never defined, so every 临时中介所 took the conservative branch with 「缺变量」.  Defined here
    from the page (events_all hire1 condition): the 「可靠的中介值得信任」 variant names a class pair; True only when that
    pair holds a ≤5★ we want (operator_tiers first / second / true cond at 5★, hope.useful_5star — policy_shop.
    useful_5stars_for) that is not in the squad yet AND the team is not short (no power_short, ≥ min_members formal
    members).  Otherwise False = the table default 「合格的帮手应当仔细挑选」 (random 6★ 临时; 解说 E12 leans that way).
    flags.want_promote_le5star (user) wins."""
    fl = ctx.state.flags or {}
    if fl.get("want_promote_le5star") is not None:
        return bool(fl["want_promote_le5star"]), "用户设置 flags.want_promote_le5star"
    cfg = pd_get(ctx.pd, TEMP_AGENCY_KEY, {}) or {}
    opt = find_option(ev.options, [str(cfg.get("option") or TEMP_AGENCY_PROMOTE)])
    if opt is None:
        return False, "画面上没有「可靠的中介值得信任」"
    txt = option_text(opt) + " " + (opt.raw or "")
    classes = [c for c in _OP_CLASSES if c in txt]
    if not classes:
        return False, "「可靠的中介」没写职业对 → 不知道能直升谁, 按默认"
    try:
        from bfpilot import policy_ops as _po
        from bfpilot import policy_shop as _ps
    except Exception:                                  # noqa: BLE001
        return False, "队伍模块不可用"
    if _po.power_short(ctx):
        return False, "战力不足(没有精二) → 6★ 临时招募更有用"
    members = [o for o in (ctx.state.squad or []) if not o.hired and not _po._temporary(o)]
    need = int(cfg.get("min_members", 6) or 6)
    if len(members) < need:
        return False, f"正式干员只有 {len(members)} 人(<{need}, 缺人) → 6★ 临时招募"
    wanted: list[str] = []
    for c in classes:
        for n in _ps.useful_5stars_for(ctx, c):
            if n not in wanted and not _po.in_squad(ctx, n):
                wanted.append(n)
    if wanted:
        return True, f"职业对 {'/'.join(classes)} 里有想要还没招到的 ≤5★: {'、'.join(wanted)}"
    return False, f"职业对 {'/'.join(classes)} 里没有想要还没招到的 ≤5★"


RECOLLECTION_IV_KEY = "vod_xl2.recollection_iv"


def recollection_iv(entry: dict, ctx: T.Ctx, vars: dict, never: set) -> tuple[dict, set]:
    """VOD-XL2-IV-01 (血狼 BV1y2xh6aEHY 1:51:40 （手动操作偏好） → 追忆层多一层矿; 1:42:00 他选秋千被随机吃掉
    结构性原理, 自己说运气差): on the 结局Ⅳ line 愈创之心 always goes for 追忆 and NEVER 「让这里有一个秋千」 (random 2
    加工品 could take 谒日之祈 / 祭日之契 / 结构性原理).  Data vod_xl2.recollection_iv (kept outside events.愈创之心 so a
    squad profile replacing that entry — 文明开化 — keeps it): never titles + rules inserted before the table's else.
    Other endings: unchanged (金乌 only_cheap_items → 秋千 stays)."""
    cfg = pd_get(ctx.pd, RECOLLECTION_IV_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return entry, never
    if vars.get("target_ending") != str(cfg.get("ending") or "IV"):
        return entry, never
    never = set(never) | {norm(t) for t in (cfg.get("never") or ["让这里有一个秋千"])}
    add = [r for r in (cfg.get("rules") or []) if isinstance(r, dict) and r.get("option")]
    if add:
        rules = list(entry.get("rules") or [])
        at = next((i for i, r in enumerate(rules) if "else" in r), len(rules))
        entry = {**entry, "rules": rules[:at] + add + rules[at:]}
    return entry, never


# VOD-PM-EV-01 (幻术杯 飘渺 BV1f7WD6KEwu 1:06:55–1:06:59 四层愈创之心: 结构性原理最后一次飞到这里, 行动力 1 → 「让这里有一个
# 秋千」交随机 2 件加工品换追忆 → 四层整层刷新, 第二遍 35→61 藏).  Data vod_pm.recollection_low_ap (overlay 89p).
PM_EV01_ON = True                       # module switch (old exact tests patch it off)
PM_EV01_KEY = "vod_pm.recollection_low_ap"
PM_EV01_CITES = ["VOD-PM-EV-01", "飘渺 BV1f7WD6KEwu 1:06:59"]
SWING_TITLE = "让这里有一个秋千"


def swing_items(ctx: T.Ctx, cfg: Optional[dict] = None) -> tuple[list[str], list[str]]:
    """(plain 加工品 held, protected 加工品 held).  The random 2 of 「让这里有一个秋千」 come from the 加工品 (blackflow.db
    rc_scrap type MOVE = T.MOVE_ITEMS); protected = never_discard ∪ events.愈创之心.precious_items ∪ cfg.protect
    (结构性原理 / 喷气背包 / 遥控器 / 方向盘 / 坎诺特特快 / 触须 / 融雪 / 小八界 …).  自然物 / 概念体 / 种子 are never drawn."""
    cfg = cfg or {}
    prot = [norm(x) for x in list(pd_get(ctx.pd, "never_discard", []) or [])
            + list(pd_get(ctx.pd, "events.愈创之心.precious_items", None) or PRECIOUS_ITEMS)
            + list(cfg.get("protect") or [])]
    plain: list[str] = []
    guarded: list[str] = []
    for p in ctx.state.parts or []:
        n = norm(p.name)
        canon = norm(T.MOVE_ITEM_ALIASES.get(p.name, p.name)).strip("\"“”")
        if canon not in _MOVE_NAMES and n not in _MOVE_NAMES:
            continue                                   # not a 加工品
        if any(x and (x == canon or canon.startswith(x) or x in canon) for x in prot):
            guarded.append(p.name)
        else:
            plain.append(p.name)
    return plain, guarded


def recollection_low_ap(entry: dict, ctx: T.Ctx, vars: dict, never: set) -> tuple[dict, set]:
    """VOD-PM-EV-01: 愈创之心 with AP < 3 (a READ AP; unknown → no change) still takes 追忆 — 「让这里有一个秋千」 (random
    2 加工品) — when the box holds ≥ min_plain plain 加工品 and NO protected 加工品 (the random draw can then only take
    plain ones: H-11 never_discard / 结构性原理 are never risked).  Then the 秋千 title is lifted from the never set
    VOD-XL2-IV-01 added (that rule stays for every other case: a protected item in the box, or AP ≥ 3 where 「紧紧拥抱
    愈创木」 pays 3 AP instead) and the row is inserted before the table's else.  Any ending / squad; floors from data."""
    cfg = pd_get(ctx.pd, PM_EV01_KEY, None)
    if not PM_EV01_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return entry, never
    fl = vars.get("floor")
    if cfg.get("floors") and fl not in [int(x) for x in cfg.get("floors") or []]:
        return entry, never
    ap = vars.get("ap")
    if not isinstance(ap, int) or isinstance(ap, bool) or ap >= int(cfg.get("ap_below", 3)):
        return entry, never
    if vars.get("holds_cage"):
        return entry, never                            # +5 行动力 first (the table's first row)
    plain, guarded = swing_items(ctx, cfg)
    vars["swing_plain"] = len(plain)
    vars["swing_safe"] = bool(len(plain) >= int(cfg.get("min_plain", 2)) and not guarded)
    if not vars["swing_safe"]:
        return entry, never
    never = set(never) - {norm(SWING_TITLE)}
    row = {"if": str(cfg.get("if") or "want_recollection and swing_safe"), "option": "随机2件加工品换追忆",
           "cite": " / ".join(PM_EV01_CITES)}
    rules = list(entry.get("rules") or [])
    at = next((i for i, r in enumerate(rules) if "else" in r), len(rules))
    return {**entry, "rules": rules[:at] + [row] + rules[at:]}, never


WIN_HEART_TAZU_ON = True                # VOD-JN-HEART-01 (2026-11-15 winners' adoption; 踏足遍历 only)
WIN_HEART_TAZU_MIN_PLAIN = 4
WIN_HEART_TAZU_CITES = ["VOD-JN-HEART-01", "living小唯 BV1jnWz6vEpu 1:05:00", "飘渺 BV1f7WD6KEwu 1:06:59"]


def recollection_tazu(entry: dict, ctx: T.Ctx, vars: dict, never: set) -> tuple[dict, set]:
    """VOD-JN-HEART-01 (living小唯 BV1jnWz6vEpu 1:05:00: 踏足遍历 F4 AP5, box 10/12 with 4 plain 加工品 (轮子 / 气垫 / 外骨骼
    / 引擎) and 融雪 / 结构性原理 → 「让这里有一个秋千」, the AP stays for nodes; 追忆 → F4 again, 藏 32→58): squad 踏足遍历
    only, on the data floors of vod_pm.recollection_low_ap (4), a READ AP ≥3, no 笼控器 (+5 AP row first) and ≥4 plain
    加工品 → the 秋千 row goes first.  Below 3 AP VOD-PM-EV-01 decides as before; 文明开化 (金乌) / 多边 / others unchanged.
    The random 2 may hit a protected part (the winner's box held 结构性原理 / 融雪 too)."""
    if not WIN_HEART_TAZU_ON or "踏足" not in str(ctx.state.squad_name or ""):
        return entry, never
    cfg = pd_get(ctx.pd, PM_EV01_KEY, None) or {}
    fl = vars.get("floor")
    if cfg.get("floors") and fl not in [int(x) for x in cfg.get("floors") or []]:
        return entry, never
    ap = vars.get("ap")
    if not isinstance(ap, int) or isinstance(ap, bool) or ap < 3 or vars.get("holds_cage"):
        return entry, never
    plain, _guarded = swing_items(ctx, cfg)
    vars["swing_plain"] = len(plain)
    if len(plain) < WIN_HEART_TAZU_MIN_PLAIN:
        return entry, never
    vars["swing_tazu"] = True
    never = set(never) - {norm(SWING_TITLE)}
    row = {"if": "want_recollection and swing_tazu", "option": "随机2件加工品换追忆",
           "cite": " / ".join(WIN_HEART_TAZU_CITES)}
    return {**entry, "rules": [row] + list(entry.get("rules") or [])}, never


# VOD-PM-EV-03 (幻术杯 飘渺 BV1f7WD6KEwu 58:31–1:01:11 四层奇境 洞中宝: 掏 → 「我的了」+5 锭 → 「一定是错觉」继续掏 → 被咬
# 进「艰难的战斗」恶意讨薪, 完美).  Data vod_pm.hollow_dig (overlay 89p).  The F3 exception of VOD-QY-EV-03 stays.
PM_EV03_ON = True                       # module switch (old exact tests patch it off)
PM_EV03_KEY = "vod_pm.hollow_dig"
PM_EV03_CITES = ["VOD-PM-EV-03", "飘渺 BV1f7WD6KEwu 58:31"]
HOLLOW_TITLE = "洞中宝"
HOLLOW_DIG_TITLES = ("树洞里肯定有好东西", "一定是错觉", "定是错觉")


def hollow_dig_pick(ev: EventPage, ctx: T.Ctx, vars: dict, never: set) -> tuple[Optional[EventOption], str]:
    """VOD-PM-EV-03: 洞中宝 — dig (and keep digging on the 「呼噜噜」 page) when every gate holds: floor in floors, a
    fresh life > min_life (H-06; unknown / stale → no), ≥ min_e2 formal E2 members (应急 / 临时 never count), the
    event-battle switch is not off (user_ok_event_battle: explicit flag, else no_wasted_nodes default), the last battle
    was not lost — and NOT the VOD-QY-EV-03 case (floor 3 holding 霜晶树 / 恋心草: a bite costs the growing naturals,
    青云 25:01).  A bite is a forced 艰难 battle the user fights (the forced page passes the Q-10 gate as before).
    → (option | None, why); None = the old rules decide (离开 / 太诡异了)."""
    cfg = pd_get(ctx.pd, PM_EV03_KEY, None)
    if not PM_EV03_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None, ""
    opt = find_option(ev.options, [str(t) for t in (cfg.get("titles") or HOLLOW_DIG_TITLES)])
    if opt is None or norm(opt.title) in never:
        return None, ""
    fl = vars.get("floor")
    if fl not in [int(x) for x in cfg.get("floors") or [4, 5]]:
        return None, ""
    life = life_for_rules(ctx.state)
    if life <= int(cfg.get("min_life", 7)):
        return None, ""
    keep = [str(x) for x in cfg.get("f3_keep_naturals") or ["霜晶树", "恋心草"]]
    if fl == 3 and any(holds(ctx.state, n) for n in keep):
        return None, ""                                # VOD-QY-EV-03 (青云 BV1D9Wb6wEiY 25:01)
    mg = vod_mg_vars(ctx, {})
    e2 = mg.get("e2_count")
    if not isinstance(e2, int) or e2 < int(cfg.get("min_e2", 2)):
        return None, ""
    if not vars.get("user_ok_event_battle"):
        return None, ""                                # explicit false / default not met
    if mg.get("last_battle_failed"):
        return None, ""
    return opt, (f"VOD-PM-EV-03: 第{fl}层, 生命 {life} >{int(cfg.get('min_life', 7))}, 精二 {e2} 人 ≥"
                 f"{int(cfg.get('min_e2', 2))}, 可以打事件战斗 → 掏（+5 锭可继续掏 / 1 件藏品结束 / 被咬 = 当场艰难战斗, "
                 "你来打）")


# VOD-ZS-EV-01 rev1 (SUPERSEDED by rev2 below — rev1 misread the option contents): 货从口出 → 「想要一个可以保值的」
# (4 锭).  The events_all row (res3) is a low-confidence conditional that used to stop the pilot (EVT-LOW); from floor 4
# with a free box slot and the cash above the reserve it is now the pick, ahead of 「想要一个能节省力气的」 (4锭买, still
# floor 3); box full / cash short → 离开 as before.  NB the table's effect text says 随机概念体 for this row while the spec
# reads it as 自然物 — the option title is wired, its content is not assumed.
#
# rev2 2026-11-14 (fork frame check): game data (blackflow.db ev_choices res3_1/2/3) = 能节省力气的 → 随机加工品,
# 可以保值的 → 随机概念体, 树海特色纪念品 → 随机自然物.  The two players did NOT agree: 飘渺 003484000.jpg took 纪念品
# (自然物, F4 box 10/12 55锭), 哲三 006046000.jpg took 保值 (概念体, F6).  Rule now: floor ≥4, box free, cash-4 ≥ reserve and
# ≥2 carried move parts (events_all res3_3 「加工品已经够用（≥2 件移动件）」) → 纪念品 (自然物 grows / sells, and a random
# 概念体 breaks the user's 「概念体只在能马上用时买」); fewer move parts → 4锭买 (加工品) as before.  保值 is never picked on
# floors 3–5 — EXCEPT floor 6 (user 2026-11-17 「Yes, F6 only」, VOD-MJ2-EV-04 丶明久 2:22:14 / 2:37:06 + 哲三 006046000: the
# concept fires on the same last floor; MJ2_EV04_ON below).
ZS_EV01_ON = True              # test switch: VOD-ZS-EV-01 rev2 货从口出 「想要一个树海特色纪念品」 on floors 4–6
# user 2026-11-14 17:15 (run 29 F2, pilot took 安慰它): 「为啥不打狗本」（手动操作偏好）「下次直接进，任何情况下」
# → 思乡心切: 赶跑它 → 强行驱赶 (the dog fight), whatever the life / squad (overlay 99c_user_dog_event.json picks it,
# this lets its battle options through the Q-10 gate and past EVT-LOW).
USER_FIGHT_ON = True             # test switch
USER_ALWAYS_FIGHT_EVENTS = ("思乡心切",)
# VOD-MJ2-EV-01 (丶明久 BV1wFxs66EYs 14:55 `000893000`: 二层 AP1, 锭 ≈17, the 尽头 still to come with 谒日之祈 10 锭 → 「敲一次」
# 4 锭 → 1 收藏品, 13 left, 尽头 13 → 3): events.敲动杠杆 measures the knock against the floor's cash reserve, which on floors
# 1–2 is larger than the 10 the 谒日之祈 needs, so the pilot said 不感兴趣.  When the rows say 不敲, the 谒日之祈 is still wanted
# on this floor (policy_nodes.prayer_wanted: ending IV, not held / bought, the floor's cash rule) and cash − 4 still pays
# the 10 → 敲一次.  Only once: 敲三次 stays with the reserve rows.
MJ2_EV01_ON = True
LEVER_TITLE = "敲动杠杆"
MJ2_LEVER_ONCE = "敲一次"
MJ2_LEVER_COST = 4
MJ2_PRAYER_COST = 10
MJ2_EV01_CITES = ["VOD-MJ2-EV-01", "丶明久 BV1wFxs66EYs 14:55"]


def mj2_lever_once(ev: EventPage, ctx: T.Ctx) -> Optional[tuple[str, str, list[str]]]:
    o = find_option(ev.options, [MJ2_LEVER_ONCE])
    if o is None:
        return None
    cash = rule_vars(ctx).get("cash")
    if not isinstance(cash, int) or isinstance(cash, bool) or cash - MJ2_LEVER_COST < MJ2_PRAYER_COST:
        return None
    try:
        from bfpilot import policy_nodes as _pn
        ok, pwhy = _pn.prayer_wanted(ctx, _pn.map_vars(ctx))
    except Exception:                                   # noqa: BLE001 - no map vars → the old rows decide
        return None
    if not ok:
        return None
    return o.title, (f"「{LEVER_TITLE}」→「{o.title}」: 本层险路尽头还要买谒日之祈（{pwhy}），现金 {cash} − {MJ2_LEVER_COST} = "
                     f"{cash - MJ2_LEVER_COST} 仍够 {MJ2_PRAYER_COST} 锭 → 只敲一次（VOD-MJ2-EV-01 丶明久 二层 17 锭敲一次）"), \
        ["POLICY§3"] + list(MJ2_EV01_CITES)


GOODS_TITLE = "货从口出"
GOODS_KEEP_VALUE = "想要一个树海特色纪念品"      # rev2: the 自然物 option (the name is kept for callers)
GOODS_MOVE_PARTS_MIN = 2
ZS_EV01_CITES = ["VOD-ZS-EV-01", "飘渺 BV1f7WD6KEwu 003484000", "events_all res3_3"]
ZS_EV01_ROW = {"if": "floor>=4 and box_free>=1 and cash-4>=reserve and goods_move_parts>=2", "option": "纪念品(4锭)",
               "id": "VOD-ZS-EV-01"}


def goods_move_parts(ctx: T.Ctx) -> int:
    """Carried move parts (not random-pattern, not single-floor) with a use left — VOD-ZS-EV-01 rev2's 「加工品已经够用」."""
    n = 0
    for p in getattr(ctx.state, "parts", None) or []:
        sp = T.MOVE_ITEMS.get(getattr(p, "name", ""))
        if sp is None or sp.pattern == "random" or not sp.carry:
            continue
        left = getattr(p, "uses_left", None)
        if left is None or left >= 1:
            n += 1
    return n


def goods_keep_value(entry: dict) -> dict:
    """VOD-ZS-EV-01 rev2: put the 「想要一个树海特色纪念品」 row first in 货从口出's rules (switch ZS_EV01_ON)."""
    if not ZS_EV01_ON or not isinstance(entry, dict):
        return entry
    rules = list(entry.get("rules") or [])
    if any(isinstance(r, dict) and r.get("id") == ZS_EV01_ROW["id"] for r in rules):
        return entry
    return {**entry, "rules": [dict(ZS_EV01_ROW, cite=" / ".join(ZS_EV01_CITES))] + rules}


# VOD-MJ2-EV-04 (丶明久 BV1wFxs66EYs E26 `008522000`: 六层 货从口出 ×2 「想要一个可以保值的」 at 32 / 143 锭 → 随机概念体; user
# 2026-11-17 「Yes, F6 only」): on floor 6, a free box slot and cash − 4 ≥ reserve → 保值 (概念体) first; floors 3–5 keep
# VOD-ZS-EV-01 (纪念品 / 4锭买).  Box full / cash short → the old rows.
MJ2_EV04_ON = True
MJ2_EV04_ID = "VOD-MJ2-EV-04"
MJ2_EV04_ROW = {"if": "floor==6 and box_free>=1 and cash-4>=reserve", "option": "保值(4锭)", "id": MJ2_EV04_ID}
MJ2_EV04_CITES = [MJ2_EV04_ID, "user 2026-11-17 「Yes, F6 only」", "丶明久 BV1wFxs66EYs 2:22:14", "哲三 006046000"]
GOODS_CONCEPT = "想要一个可以保值的"


def goods_f6_concept(entry: dict) -> dict:
    """VOD-MJ2-EV-04: put the F6 「想要一个可以保值的」 row first in 货从口出's rules."""
    if not isinstance(entry, dict):
        return entry
    rules = list(entry.get("rules") or [])
    if any(isinstance(r, dict) and r.get("id") == MJ2_EV04_ID for r in rules):
        return entry
    return {**entry, "rules": [dict(MJ2_EV04_ROW, cite=" / ".join(MJ2_EV04_CITES))] + rules}


VOD_MG_EVENT_TITLES = ("鸭托邦", "传奇团伙")


def vod_mg_vars(ctx: T.Ctx, vars: dict) -> dict:
    """Rule variables of the 摩根和外公 BV1onWD6PE9e event rules (overlay 89g_vod_mg.json): has_e2_carry (精二主C),
    e2_count (formal E2 members; 应急 / 临时 never count), last_battle_failed.  Existing values / user flags win."""
    out: dict = {}
    if vars.get("has_e2_carry") is None:
        out["has_e2_carry"] = bool(_e2_carry(ctx))
    if vars.get("e2_count") is None:
        try:
            from bfpilot import policy_ops as O
            out["e2_count"] = sum(1 for o in ctx.state.squad or []
                                  if o.promoted and not o.hired and not O._temporary(o) and not o.away)
        except Exception:                              # noqa: BLE001 - an extra var never breaks the rules
            pass
    if vars.get("last_battle_failed") is None:
        out["last_battle_failed"] = bool((ctx.state.flags or {}).get("last_battle_failed"))
    return out


HEAVY_CONTRACT_TITLE = "沉重的契约"
HEAVY_CONTRACT_KEY = "user_rules.heavy_contract"


def heavy_contract_nodes(ctx: T.Ctx, floor: Optional[int], useful: dict) -> tuple[Optional[int], list[str]]:
    """VOD-MG-EV-02: high-value nodes still ahead on this floor (floor memory state.floors): unvisited, not the player's
    cell, and — when the memory has edges and a player cell — connected to the player's cell.  Kinds from
    useful.node_kinds (命运所指 / 误入奇境 / 紧急作战), panel / label text marks (灰坑 / 大红按钮 / 理想源, plus
    flags.utopia_source_f<n> cells when utopia_source), and a SECOND 诡意行商 (one already visited on this floor, or the
    unvisited ones beyond the first).  (None, []) = no floor memory."""
    if floor is None:
        return None, []
    mem = (ctx.state.floors or {}).get(str(floor))
    if mem is None or not mem.nodes:
        return None, []
    here = tuple(mem.player_cell) if mem.player_cell is not None else None
    reach: Optional[set] = None
    if here is not None and mem.edges:
        adj: dict = {}
        for a, b in mem.edges:
            a, b = tuple(a), tuple(b)
            adj.setdefault(a, set()).add(b)
            adj.setdefault(b, set()).add(a)
        if adj.get(here):
            reach, frontier = {here}, [here]
            while frontier:
                nxt = []
                for c in frontier:
                    for nb in adj.get(c, ()):
                        if nb not in reach:
                            reach.add(nb)
                            nxt.append(nb)
                frontier = nxt
    kinds = {str(k) for k in (useful.get("node_kinds") or [])}
    marks = [norm(str(m)) for m in (useful.get("text_marks") or []) if m]
    src: set = set()
    if useful.get("utopia_source", True):
        raw = (ctx.state.flags or {}).get(f"utopia_source_f{floor}")
        for it in (raw if isinstance(raw, (list, tuple, set)) else ([raw] if raw is not None else [])):
            try:
                src.add(tuple(it) if isinstance(it, (list, tuple)) else T.key_cell(str(it)))
            except Exception:                          # noqa: BLE001 - a bad flag never breaks the event
                continue
    picked: list[str] = []
    shops_ahead: list[str] = []
    shop_visited = any(getattr(s, "kind", "") == "strange" and (getattr(s, "visits", 0) or getattr(s, "done", False))
                       for s in (mem.shops or {}).values())
    for m in mem.nodes.values():
        cell = tuple(m.cell)
        if m.kind == T.NodeKind.STRANGE_SHOP and m.visited:
            shop_visited = True
        if m.visited or cell == here or (reach is not None and cell not in reach):
            continue
        d = m.detail
        txt = norm(" ".join(x for x in (m.label, m.badge or "", d.label if d else "", d.kind_text if d else "",
                                         d.name if d else "", d.desc if d else "") if x))
        txt = re.sub(r"破坏(?:区域|范围)内?的?理想源(?:节点)?(?:后)?[^。|]*", "", txt)   # UT-05: affected node, not the source
        name = f"{m.kind.value}@{cell[0]},{cell[1]}"
        if m.kind == T.NodeKind.STRANGE_SHOP and useful.get("second_strange_shop", True):
            shops_ahead.append(name)
        elif m.kind.value in kinds or cell in src or any(k and k in txt for k in marks):
            picked.append(name)
    picked += shops_ahead if shop_visited else shops_ahead[1:]
    return len(picked), picked


# VOD-MJ2-EV-03 (丶明久 BV1wFxs66EYs 1:35:18 `005718000`: 五层 AP3, 命 4/8+5 → 推翻石磨 (命 4→2, AP 8), then 送别仪式 (紧急) /
# 进退趋同 ×2 / 败叶 / 羽瞰点 / 诡意行商 / 金色凝滞 — all won; E某人QAQ BV1FdWz6rEMd also on F5): on floor 5 the +5 counts as
# useful when this floor's map memory has more unvisited valuable nodes than the AP in hand (VOD-MJ-EV-01's count), or
# when the count is unknown (no floor memory: the pilot took +2 「缺 ap_shortfall」).  Life after ≥1 as before (WIN-LIFE-01).
MJ2_EV03_ON = True
MJ2_EV03_FLOOR = 5
MJ2_EV03_CITES = ["VOD-MJ2-EV-03", "丶明久 BV1wFxs66EYs 1:35:18"]


def mj2_ev03_useful(ctx: T.Ctx, vars: dict) -> str:
    """VOD-MJ2-EV-03: why-text when the +5 AP is useful on floor 5; '' = no."""
    if not MJ2_EV03_ON:
        return ""
    floor = vars.get("floor") if vars.get("floor") is not None else ctx.state.floor
    if floor != MJ2_EV03_FLOOR:
        return ""
    ap = vars.get("ap")
    if not isinstance(ap, int) or isinstance(ap, bool):
        ap = ctx.state.ap if isinstance(ctx.state.ap, int) and not isinstance(ctx.state.ap, bool) else None
    try:
        from bfpilot import policy_nodes as _pn
        left = _pn.mj_nodes_left(ctx, floor)
    except Exception:                                   # noqa: BLE001
        left = None
    if left is None:
        return f"五层本层没走的节点数未知 → 按赢家推翻石磨(VOD-MJ2-EV-03 丶明久 五层 AP3 推翻 → 用满 8 步)"
    if isinstance(ap, int) and left > ap:
        return f"五层还有 {left} 个没走的有价值节点 > 行动力 {ap}(VOD-MJ2-EV-03 丶明久)"
    return ""


def heavy_contract_pick(ev: EventPage, ctx: T.Ctx, vars: dict, never: set
                        ) -> tuple[Optional[EventOption], str]:
    """VOD-MG-EV-02 (user 2026-11-14 「Yes, allow it」; 摩根和外公 BV1onWD6PE9e 2:01:31 F5: 2 AP → 推翻石磨 → +9 nodes,
    +21 collectibles, 祭日之契).  Overlay 89l user_rules.heavy_contract.  「推翻石磨」 (half of 目标生命 → +5 AP) when the
    life AFTER paying is still ≥ min_life_after (8; floor(life/2) — the game's rounding is unknown, conservative) with a
    readable, fresh life (unknown / stale → never), AND the +5 is useful: AP ≤ ap_max (2) or ≥ min_high_value_nodes (4)
    high-value unvisited reachable nodes on this floor.  Any floor.  → (option | None, why); None = keep the old choice."""
    cfg = pd_get(ctx.pd, HEAVY_CONTRACT_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None, ""
    life = life_for_rules(ctx.state)                   # unknown / stale → 0
    if not life or life <= 0:
        return None, "VOD-MG-EV-02: 目标生命读不到/过期 → 不推翻石磨"
    after = life // 2
    need = int(cfg.get("min_life_after", 8) or 8)
    if WIN_LIFE_OFF_ON:
        need = 1          # WIN-LIFE-01: 皮丶蛋丶丶 4→2, 飘渺 2→1 (both won); the floor: life after ≥1
    if after < need:
        return None, f"VOD-MG-EV-02: 生命 {life} 推翻后剩 {after} < {need} → 不推翻石磨"
    useful = cfg.get("useful") or {}
    ap = vars.get("ap")
    ap_max = int(useful.get("ap_max", 2))
    n, names = heavy_contract_nodes(ctx, vars.get("floor"), useful)
    n_min = int(useful.get("min_high_value_nodes", 4))
    if isinstance(ap, int) and not isinstance(ap, bool) and ap <= ap_max:
        why = f"行动力 {ap} ≤{ap_max}"
    elif n is not None and n >= n_min:
        why = f"本层还有 {n} 个高价值节点({'、'.join(names)}) ≥{n_min}"
    elif (vars.get("floor") == 4 and isinstance(ap, int) and 0 <= ap <= 7 and after >= 4):
        why = f"四层行动力 {ap}，付费后仍有 {after} 生命，按本局选择多拿3行动力"
    elif mj2_ev03_useful(ctx, vars):
        why = mj2_ev03_useful(ctx, vars)
    else:
        return None, (f"VOD-MG-EV-02: +5 行动力用不上(行动力 {ap}, 本层高价值节点 "
                      f"{'未知' if n is None else n} <{n_min}) → 不推翻石磨")
    opt = resolve(HEAVY_CONTRACT_TITLE, str(cfg.get("option") or "一半目标生命 → +5"), ev.options, ctx)
    if opt is None or norm(opt.title) in never:
        return None, "VOD-MG-EV-02: 画面上没有「推翻石磨」"
    return opt, f"VOD-MG-EV-02(用户 2026-11-14): 生命 {life} 推翻后剩 {after} ≥{need}, {why} → 推翻石磨(+5 行动力)"


GAP_FD02_ON = True               # test switch: GAP-FD-02 a rule's leave option that is off screen → scroll for it / STOP
GAP_FD02_CITES = ["GAP-FD-02", "E某人QAQ BV1FdWz6rEMd 3:17:24"]
LEAVE_SHORTHANDS = ("离开", "不选", "不进/离开", "不跳/离开", "无事选项", "不敲")


def offscreen_leave(event_title: str, shorthand: str, why: str, ev: EventPage, never: set
                    ) -> Optional[tuple[str, str]]:
    """GAP-FD-02: (title, why) of the event's named leave option (ALIASES[event][leave shorthand], a flat list) when it
    is not on this screen and not forbidden; None otherwise (no alias = no way to tell where it is)."""
    if not GAP_FD02_ON or shorthand.strip() not in LEAVE_SHORTHANDS or len(ev.options or []) < 2:
        return None                    # a single-option page is a forced follow-up scene: its leave does not exist
    al = ALIASES.get(event_title, {}).get(shorthand.strip())
    if not al or isinstance(al[0], list):
        return None
    t = str(al[0])
    if norm(t) in never or find_option(ev.options, [t]) is not None:
        return None
    return t, why


CIV_INV_EVENT_ON = True                 # 2026-12-03 文明开化 双沙盘: 线人（手动操作偏好） timing (civ_inventory)


def choose(ev: EventPage, ctx: T.Ctx) -> tuple[Optional[str], str, list[str]]:
    """(option title on screen, reason, cites).  None = no rule / no match → ask the user.  GAP-FD-02: a rule's leave
    option that exists in the event but is off this screen is returned by name (option_decision scrolls / STOPs).
    USER-NO6-20261127: with no deployable 6★ a battle-leading pick becomes a non-battle option (none → ask)."""
    title, reason, cites = _choose_outer(ev, ctx)
    if CIV_INV_EVENT_ON and "线人" in (ev.title or ""):
        try:                                           # 文明开化 双沙盘计划 (学集裁判09 3:06–3:29; civ_inventory)
            from bfpilot import civ_inventory as _CI
            ic = _CI.informant_choice(ctx, ctx.state.floor, [o.title for o in ev.options])
        except Exception:                              # noqa: BLE001
            ic = None
        if ic is not None and ic[0] and norm(ic[0]) != norm(title or ""):
            title, reason, cites = ic[0], f"{ic[1]}（原规则：{reason}）", list(cites) + list(ic[2])
        elif ic is not None and ic[0]:
            reason, cites = f"{reason}；{ic[1]}", list(cites) + list(ic[2])
    try:
        from bfpilot import no_six_guard as _NG
    except Exception:                                  # noqa: BLE001 - module missing: unchanged
        return title, reason, cites
    return _NG.event_veto(ev, ctx, title, reason, cites)


def _choose_outer(ev: EventPage, ctx: T.Ctx) -> tuple[Optional[str], str, list[str]]:
    info = identify(ev, ctx)
    title, reason, cites = _choose(ev, ctx, info)
    if "BUG-YY-05" in (cites or []) or "VOD-MG-EV-01" in (cites or []) or "Q-MJ2-01" in (cites or []):
        # (VOD-MG-EV-01: the red-fog table rows say never-enter — the rule that replaces exactly that default decided,
        # with the usual gates, in policy_nodes._portal)
        # 溯源 without a fog colour: the events_all variant (portal1a … = one table per fog) cannot be told apart, so
        # the matched variant's rows (e.g. red's never-enter) say nothing about this page — policy_nodes._portal decided
        # with wonderland_fog.unknown and the usual gates (life / portal_entry_ok / cheapest sacrifice / ≥3 moves)
        return title, reason, cites
    if USER_FIGHT_ON and title is not None and info.get("title") in USER_ALWAYS_FIGHT_EVENTS:
        # user 2026-11-14 「下次直接进，任何情况下」: the user's own rule → never an EVT-LOW stop
        return title, f"{reason}（用户 2026-11-14：思乡心切 任何情况下都打）", list(cites) + ["用户 2026-11-14 17:15"]
    if title is not None and win_fight_ok(str(info.get("title") or ev.title or ""), title):
        # WIN-Q10-01 (user 2026-11-15 「Pick without asking」): the winner's event battle is the user's rule → no EVT-LOW stop
        return title, f"{reason}（用户 2026-11-15：赢家的事件战斗直接选, WIN-Q10-01）", list(cites) + ["WIN-Q10-01"]
    if MJ2_EV01_ON and info.get("title") == LEVER_TITLE and (title is None or norm(title) == norm("不感兴趣")):
        alt = mj2_lever_once(ev, ctx)                  # VOD-MJ2-EV-01 (丶明久 14:55): knock once, keep the 10 for 谒日之祈
        if alt is not None:
            return alt
    if ZS_EV01_ON and title is not None and info.get("title") == GOODS_TITLE and norm(title) == norm(GOODS_KEEP_VALUE):
        # VOD-ZS-EV-01 rev2: the events_all low-confidence row no longer stops the pilot (EVT-LOW)
        return title, (f"{reason}（VOD-ZS-EV-01：移动件已够，4 锭买随机自然物（飘渺四层同选）；保值=随机概念体不买）"),\
            list(cites) + list(ZS_EV01_CITES)
    if MJ2_EV04_ON and title is not None and info.get("title") == GOODS_TITLE and norm(title) == norm(GOODS_CONCEPT) \
            and ctx.state.floor == 6:
        # VOD-MJ2-EV-04: the user's answer replaces the events_all low-confidence stop for this F6 pick
        return title, f"{reason}（VOD-MJ2-EV-04：六层 4 锭买随机概念体，当层就能触发；用户 11-17「Yes, F6 only」）", \
            list(cites) + list(MJ2_EV04_CITES)
    return flag_low(info, ev, title, reason, cites)


def free_box_gain(o: EventOption) -> int:
    """Number of slots in an unconditional, standalone reward printed on the option."""
    if any(word in norm(o.title + o.raw) for word in ("消耗", "支付", "扣除", "失去", "交换", "若", "花费", "需要")):
        return 0
    match = re.fullmatch(r"零件箱容量(?:上限)?(?:\+|增加|提升)([1-9]\d*)(?:格)?[。!]?", norm(o.effect or o.title))
    return int(match[1]) if match else 0


def free_reward_pick(ev: EventPage, ctx: T.Ctx, info: dict, never: set) -> Optional[EventOption]:
    # Known rules, multi-stage choices and opening trades have their own handlers. Apply the
    # cross-event preference only when every alternative actually describes a simple free reward.
    if (not ctx.state.floor or not ev.title.strip() or ev.title.strip() == "行动奖励" or info["special"]
            or info["table"] or info["rows"] or len(ev.options) < 2):
        return None
    gains = []
    for opt in ev.options:
        gain = free_box_gain(opt)
        if not gain and not re.fullmatch(r"获得[1-9]\d*(?:源石锭|行动力|希望|目标生命值上限)[。!]?", norm(opt.effect)):
            return None
        if gain and norm(opt.title) not in never and not forbidden_rule(opt.title):
            gains.append((gain, opt))
    return max(gains, key=lambda pair: pair[0])[1] if gains else None


def _choose(ev: EventPage, ctx: T.Ctx, info: dict) -> tuple[Optional[str], str, list[str]]:
    title = info["title"]
    cites = ["POLICY§3"]
    vars = rule_vars(ctx)
    if info["special"]:
        try:
            from bfpilot import policy_nodes
            r = policy_nodes.special_choice(ev, ctx)
            if r is not None:
                if r[0] is None:                        # a forced non-battle single page the handler did not know
                    o, why, _g = table_choice(info, ev, ctx, vars, never_options(None, ctx, vars, info.get("table")))
                    if o is not None and len(ev.options) == 1 and not is_battle_option(o, info["rows"]):
                        return o.title, why, ["events_all"]
                return r
        except ImportError:
            pass
    if title == DANCE_TITLE:
        return dance_choice(ev, ctx)
    entry = info["policy"]
    vars.update(event_round_vars(entry, ev, ctx, vars))          # v0.7-K: 调谐仪式 round / key_target
    never = never_options(entry, ctx, vars, info.get("table"))
    if title == "愈创之心" and entry is not None:
        entry, never = recollection_iv(entry, ctx, vars, never)       # VOD-XL2-IV-01 (血狼 1:42:00)
        entry, never = recollection_low_ap(entry, ctx, vars, never)   # VOD-PM-EV-01 (飘渺 1:06:59)
        entry, never = recollection_tazu(entry, ctx, vars, never)     # VOD-JN-HEART-01 (living小唯 1:05:00)
        if vars.get("swing_safe"):
            cites += list(PM_EV01_CITES)
        if vars.get("swing_tazu"):
            cites += list(WIN_HEART_TAZU_CITES)
    if title == GOODS_TITLE and entry is not None and ZS_EV01_ON:
        entry = goods_keep_value(entry)                                # VOD-ZS-EV-01 rev2 (飘渺 003484000)
        vars.setdefault("goods_move_parts", goods_move_parts(ctx))
    if title == GOODS_TITLE and entry is not None and MJ2_EV04_ON:
        entry = goods_f6_concept(entry)                                # VOD-MJ2-EV-04 (user 11-17 「Yes, F6 only」)
    if title == HOLLOW_TITLE:
        _hd, _hdwhy = hollow_dig_pick(ev, ctx, vars, never)           # VOD-PM-EV-03 (飘渺 58:31–1:01:11)
        if _hd is not None:
            return _hd.title, f"「{title}」→「{_hd.title}」: {_hdwhy}", cites + list(PM_EV03_CITES)
    if title == "呼吸的红苔" and ("文明开化" in str(ctx.state.squad_name or "")
                                  or vars.get("squad_profile") == "文明开化"):
        # v10 UT-29 (融合总手册 L562 / L1323): 沃土 replaces the next floor's 实托邦 → 文明开化 (理想源 = +2 AP / 藏品) never
        # picks it
        soil = {norm(o.title) for o in ev.options
                if "沃土" in option_text(o) or o.title.strip() in ("尝试驱赶猎狗", "将种子埋在此处")}
        never |= soil
    forced = forced_table_option(info, ev, ctx, never)
    if forced is not None:
        return forced
    if entry is None:
        reward = free_reward_pick(ev, ctx, info, never)
        if reward:
            return reward.title, f"事件奖励优先免费扩容：零件箱容量 +{free_box_gain(reward)}", ["C01-80"]
        o, why, guess = table_choice(info, ev, ctx, vars, never)
        if o is not None:
            return o.title, why, ["events_all", "EV-03"]
        return None, f"事件「{title}」不在 policy_data.events 里(R-E-03)" + (f"；建议: {guess}" if guess else ""), \
            ["R-E-03", "H-07"]
    cite = entry.get("cite") or cite_of(ctx.pd, f"events.{title}") or ""
    if cite:
        cites.append(cite)
    floors = entry.get("floors")
    fl = vars.get("floor")
    note = ""
    if floors and fl is not None and fl not in floors:
        note = f"(注意: 表上该事件出现在 {floors} 层, 当前第{fl}层) "
    if title == TEMP_AGENCY_TITLE and vars.get("want_promote_le5star") is None:
        # BUG-HX-03 (幻术杯 BV1aqWa66EUV E12): the variable is page-derived; no more 「缺变量」 conservative branch
        _wp, _wpwhy = want_promote_le5star(ev, ctx, vars)
        vars["want_promote_le5star"] = _wp
        note += f"(want_promote_le5star={_wp}: {_wpwhy}; BUG-HX-03) "
        cites.append("BUG-HX-03")
    if title in VOD_MG_EVENT_TITLES or (WIN_BLACK_BIRTH_ON and title == "黑诞"):
        vars.update(vod_mg_vars(ctx, vars))           # VOD-MG-EV-04 / -05 (has_e2_carry, e2_count, last_battle_failed)
    if title == HEAVY_CONTRACT_TITLE:
        preferred = mill_option(ev)
        if preferred and gate(preferred.title,ev,ctx) == Safety.OK:
            return preferred.title, "玩家指定推翻石磨，花一半目标生命换5行动力", cites + ["USER-MILL"]
        # VOD-MG-EV-02 (user 2026-11-14): 推翻石磨 when life after ≥8 and +5 AP is useful; otherwise the old rules (+2)
        _hc, _hcwhy = heavy_contract_pick(ev, ctx, vars, never)
        if _hc is not None:
            return _hc.title, f"{note}「{title}」→「{_hc.title}」: {_hcwhy}", cites + ["VOD-MG-EV-02"] + \
                (list(MJ2_EV03_CITES) if "VOD-MJ2-EV-03" in _hcwhy else [])
        if _hcwhy:
            note += f"({_hcwhy}) "
    if USER_LIFE_ALL_OFF_ON and title in USER_LIFE_EVENT_TITLES:
        entry = user_life_entry(entry)                 # GR-LIFE-ALL: 沉重的契约 (文明开化 alt) / 洞中宝 life terms → ≥1
    if USER_LIFE_PREFS_OFF_ON and title in USER_LIFE_PREF_EVENT_TITLES:
        entry = user_life_entry(entry, user_life_pref_expr)   # GR-LIFE-PREFS: 色味不同源 alt / 大红按钮 fallback
    cands, missing = _pick_rule_candidates(entry, ctx, vars)
    tried = []
    off_leave: Optional[tuple[str, str]] = None        # GAP-FD-02: (alias title, rule why) of a leave not on screen
    for shorthand, why, fallback in cands:
        if shorthand == "ask_user":
            # EV-06: the rule table says "stop and ask" for this situation
            return None, f"{note}「{title}」表: 该情况停下来问用户 ({why})", cites + ["H-07"]
        opt = resolve(title, shorthand, ev.options, ctx, info["rows"])
        if opt is None or norm(opt.title) in never:
            tried.append(shorthand)
            if opt is None and off_leave is None:
                off_leave = offscreen_leave(title, shorthand, why, ev, never)
            continue
        if (title == "沉寂之屋" and shorthand == "付8锭" and fl == 1 and vars.get("target_ending") == "I"
                and isinstance(vars.get("cash"), int) and vars["cash"] - 8 < reserve_cash(fl, ctx.pd) + 4):
            from bfpilot import civ_inventory, policy_ops
            fm = ctx.state.floors.get(str(fl))
            shopped = fm and any(n.visited and n.kind == T.NodeKind.STRANGE_SHOP for n in fm.nodes.values())
            if (not shopped and civ_inventory.low_early_collection(ctx) and policy_ops.boss_power_gap(ctx)
                    and isinstance(vars.get("hope"), int) and any(vars["hope"] >= policy_ops.promote_cost(ctx, op)
                        for op in policy_ops.promotion_carries(ctx))):
                leave = resolve(title, "离开", ev.options, ctx, info["rows"])
                if leave and norm(leave.title) not in never:
                    return leave.title, (f"笼控器要8锭，付后只剩{vars['cash'] - 8}。先留{reserve_cash(fl, ctx.pd)}锭"
                                         "和4锭进阶券给一层绿店，二层卖价须成交后才可用"), cites
        need = ap_cost(shorthand, opt)
        if need and not (isinstance(vars.get("ap"), int) and vars["ap"] >= need):
            # v0.7-K (doc020): an option that costs action points is never picked without them (a profile's rule list
            # may drop the 'ap>=3' guard, e.g. squad_profile_文明开化 events.愈创之心)
            tried.append(f"{shorthand}(要 {need} 行动力, 现在 {vars.get('ap')})")
            continue
        if fallback:
            # a generic else / default must not hide a table conditional whose machine condition holds (EV-03)
            t_opt, t_why, _ = table_choice(info, ev, ctx, vars, never, conditional_only=True)
            if t_opt is not None:
                return t_opt.title, f"{note}{t_why}", cites + ["events_all", "EV-03"]
        reason = f"{note}「{title}」→「{opt.title}」: {why}" + (f"（画面上没有 {tried}）" if tried else "")
        if missing:
            reason += f" (缺变量 {','.join(sorted(set(missing)))}, 已按保守分支)"
        return opt.title, reason, cites
    if off_leave is not None:
        # GAP-FD-02 (E某人QAQ BV1FdWz6rEMd 3:17:24 货从口出 `011844000.jpg`: an option was selected, the list moved and
        # 「没什么想买的」 (data: res3_4 离开) went below the fold): the rule's leave option exists but is off screen → name
        # it; option_decision scrolls for it (GAP-JN-05, ≤2 swipes) and STOPs cleanly when it never shows
        return off_leave[0], (f"{note}「{title}」→「{off_leave[0]}」: {off_leave[1]}（这一屏没有「{off_leave[0]}」，"
                              f"上滑找它, 找不到就停下; GAP-FD-02）"), cites + list(GAP_FD02_CITES)
    # a follow-up scene: the event table (EV-03), then a single safe option
    o, t_why, guess = table_choice(info, ev, ctx, vars, never)
    if o is not None:
        return o.title, f"{note}{t_why}", cites + ["events_all", "EV-03"]
    single = single_safe_option(ev, ctx, info["rows"], never)
    if single is not None:
        return single.title, f"{note}「{title}」后续页只有一个可选项「{single.title}」, 继续", cites
    if not cands:
        return None, f"{note}「{title}」规则没有给出选项", cites + ["R-E-03"]
    return None, f"{note}规则选「{'/'.join(tried) or '?'}」但画面上没有对应选项" + (f"；建议: {guess}" if guess else ""), \
        cites + ["R-E-03"]


def single_safe_option(ev: EventPage, ctx: T.Ctx, rows: list[dict], never: set[str]) -> Optional[EventOption]:
    if len(ev.options) != 1:
        return None
    o = ev.options[0]
    if norm(o.title) in never or forbidden_rule(o.title):
        return None
    if is_battle_option(o, rows) and gate_why(o.title, ev, ctx)[0] != Safety.OK:
        return None                                    # EV-05: a forced battle page passes only when the gate says OK
    return o


def forbidden_rule(text: str) -> Optional[str]:
    for pat, rule in T.FORBIDDEN_TEXT:
        if re.search(pat, text or ""):
            return rule
    return None


def gate(title: str, ev: EventPage, ctx: T.Ctx) -> Safety:
    """FORBIDDEN_TEXT / 守卫和平 with life ≤7 or unknown → FORBIDDEN; battle options & the 守卫和平 chain &
    never_without_user → NEEDS_USER (Q-10); otherwise OK."""
    s, _why = gate_why(title, ev, ctx)
    return s


def leads_to_battle(opt: EventOption, rows: list[dict], row: Any = None) -> bool:
    """A battle option, an option whose next page is a forced battle (EV-06), or a table row marked battle."""
    return is_battle_option(opt, rows) or norm(opt.title) in {norm(t) for t in LEADS_TO_BATTLE_TITLES} \
        or bool(getattr(row, "battle", False))


def gate_why(title: str, ev: EventPage, ctx: T.Ctx) -> tuple[Safety, str]:
    from bfpilot import safety as _sf                # the safety gate's floor: thresholds never go below 8 (H-06)
    if forbidden_rule(title):
        # Q-RN-09 (用户 2026-11-13 「Yes, allow it」): 「离开黑池」 at 险路尽头 on a hunting floor is the one exception
        # (safety.black_pool_leave_ok → policy_nodes.dead_end_leave_allowed; never 小八界误入 EV-17)
        if not (_sf.only_black_pool(title) and _sf.black_pool_leave_ok(ev, ctx)):
            return Safety.FORBIDDEN, f"「{title}」命中 FORBIDDEN_TEXT ({forbidden_rule(title)})"
    min_life = _sf.life_floor(ctx, "thresholds.peace_guard_defend_min_life", _sf.PEACE_GUARD_MIN_LIFE)
    opt = find_option(ev.options, [title])
    if WIN_LIFE_OFF_ON:
        # WIN-LIFE-01 (user 2026-11-15 「以他们为准，不要在意生命值」): the one floor left — a KNOWN life cost may not leave
        # ≤0 life; unknown / stale life is still 0 (recognition guard)
        min_life = 1
        if opt is not None:
            _life = life_for_rules(ctx.state)
            _after = life_after_cost(_life, (opt.effect or "") + (opt.raw or ""))
            if _after is not None and (_life < 1 or _after < 1):
                return Safety.FORBIDDEN, f"生命 {_life} 付完剩 {_after} ≤0 / 生命未知 → 不付血(WIN-LIFE-01 底线)"
    elif opt is not None and LIFE_COST_RE.search((opt.effect or "") + (opt.raw or "")) \
            and life_for_rules(ctx.state) < min_life:
        return Safety.FORBIDDEN, "H-06: 生命≤7/未知时不付血(EV-12)"
    if "守卫和平" in norm(title):
        if life_for_rules(ctx.state) < min_life:
            return Safety.FORBIDDEN, "H-06: 生命 ≤7/未知/过期时永不选「守卫和平！」"
        return Safety.NEEDS_USER, "「守卫和平！」会直接传送进居民据点(战斗), 需要用户确认"
    rows = db_rows(ctx, (db_identify(ev, ctx) or [None])[0])
    if norm(title) in {norm(t) for t in NEEDS_USER_TITLES}:
        commit = (ctx.state.flags or {}).get("event_battle_commit")
        if norm(title) == norm("区区商人！") and isinstance(commit, dict) and commit.get("event") == ev.title.strip() \
                and commit_covers(ev, ctx, title):
            # VOD-MG-EV-04: the user already agreed to 故意挑事 (do) → its forced follow-up page is that same battle
            # (BUG-ZS-01: only a commit of 故意挑事 itself counts)
            return Safety.OK, "强制战斗页(用户已同意「故意挑事」, EV-05)"
        if ZS_BUG01_ON and isinstance(commit, dict) and commit.get("user_ok") and \
                commit.get("event") == ev.title.strip() and norm(str(commit.get("option") or "")) == norm(title):
            # BUG-ZS-01: the user picked exactly this option with `pilot.py do` (Q-10 OK) → the pilot may press ✓
            return Safety.OK, f"用户已同意「{title}」(pilot.py do, Q-10; BUG-ZS-01)"
        if win_fight_ok(ev.title, title):
            # WIN-Q10-01 (user 2026-11-15 「Pick without asking」): the winners' event battles need no confirmation stop
            return Safety.OK, f"用户 2026-11-15 已同意赢家的事件战斗「{title}」(WIN-Q10-01, 不再先问)"
        return Safety.NEEDS_USER, f"「{title}」需要用户同意(never_without_user / 守卫和平链)"
    info = None
    try:
        from bfpilot import evtable
        info = {"table": evtable.match_scene(ev.title.strip(), ev.options, description=ev.description)}
    except Exception:                                  # noqa: BLE001
        info = None
    row = table_row(info, title) if info else None
    if opt is not None and leads_to_battle(opt, rows, row):
        # Offer the requested ending to the agent on the true node only.
        # The battle itself still goes through the formation handover.
        if (ev.title == "窥视箱中" and title == opt.title == "保护证据，查缴那些机器！"
                and re.sub(r"\s+", "", opt.effect or "") == "找到传出声音的位置将遭遇险路恶敌"
                and (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent"
                and ctx.state.floor == 5 and ctx.state.target_ending == "II"
                and ctx.state.flags.get("target_ending_fixed") == "II"
                and {"沙盘α","沙盘β"}.issubset(ctx.state.relics)):
            board = ctx.state.flags.get("llm_last_map") or {}
            move = board.get("chosen_move") or {}
            if (ctx.state.run_id and board.get("run_id") == ctx.state.run_id and board.get("floor") == 5
                    and board.get("planning") == "agent" and not board.get("issues")
                    and board.get("coverage", {}).get("complete") and move.get("exit")
                    and move.get("target") == "命运所指" and move.get("ap_left") == 0):
                return Safety.OK, "双沙盘结局Ⅱ已选真命运所指，保护证据后交给玩家作战"
        # user 2026-11-13 （手动操作偏好）: 狭路相逢 duels (原始娱乐 = 搏杀, 掠夺成性 = 共斗) always fight
        if any(k in ev.title for k in ("原始娱乐", "掠夺成性")):
            return Safety.OK, "狭路相逢默认打(用户 2026-11-13: 以后这个都默认打，不要撤退)"
        if USER_FIGHT_ON and any(k in ev.title for k in USER_ALWAYS_FIGHT_EVENTS):
            return Safety.OK, "用户 2026-11-14「下次直接进，任何情况下」: 这个事件的战斗一律打"
        if win_fight_ok(ev.title, title):
            return Safety.OK, f"用户 2026-11-15「Pick without asking」: 赢家的事件战斗「{title}」直接选(WIN-Q10-01)"
        kill = one_leak_kills(ctx)                     # VOD-NA-LIFE-01: an optional event fight is never auto-taken
        if getattr(ctx.config, "allow_battle_event_options", False) and not kill:
            return Safety.OK, "战斗选项, config.allow_battle_event_options=true"
        commit = (ctx.state.flags or {}).get("event_battle_commit")
        if isinstance(commit, dict) and commit.get("event") == ev.title.strip():
            return Safety.OK, "强制战斗页(已确认进入这场事件战斗, EV-05)"
        if len(ev.options) == 1 and row is not None and row.kind == "forced":
            return Safety.OK, "强制战斗页(表 forced, 本页唯一按钮, EV-05)"
        if kill:
            return Safety.NEEDS_USER, (f"「{title}」会开始战斗, {kill}: 可以不打的事件战斗不进"
                                       f"(Q-10 / config.allow_battle_event_options 都不自动同意)")
        return Safety.NEEDS_USER, f"「{title}」会开始战斗(Q-10: 进战斗的事件选项先问用户)"
    return Safety.OK, ""


# ----------------------------------------------------------------------------------------------------------
# 被歌颂的影子 (跳舞): multi-round, rounds counted in counters['dance_rounds']
# ----------------------------------------------------------------------------------------------------------
def dance_target(ctx: T.Ctx) -> tuple[int, str]:
    entry = pd_event(ctx.pd, DANCE_TITLE) or {}
    if WIN_DANCE_ON:
        # WIN-DANCE-01 (青云 BV1D9Wb6wEiY 11→3, 飘渺 BV1f7WD6KEwu 6→1, 哲三 BV1iaW16HEoT 9→1, x2048x 7 圈到 1; all won):
        # keep dancing while the round's cost leaves ≥1 life — dance_choice checks that per round
        costs = list(entry.get("rounds_cost") or [1, 1, 2, 2, 2, 3, 3, 3])
        return len(costs), f"WIN-DANCE-01: 每圈只要跳完还剩 ≥1 生命就跳(最多 {len(costs)} 圈; 赢家都跳到 1–3 血)"
    vars = rule_vars(ctx)
    entry_life = (ctx.state.flags or {}).get("dance_entry_life")
    if isinstance(entry_life, int):
        vars["life"] = entry_life                     # EV-16: plan the rounds from the life at the entrance
    shorthand, why, missing = _pick_rule(entry, ctx, vars) if entry else ("不跳/离开", ["无规则"], [])
    sh = shorthand or ""
    if "8" in sh:
        n = 8
    elif "7" in sh:
        n = 7
    elif "5" in sh:
        n = int((pd_get(ctx.pd, "thresholds.dance_9_to_12_stop_after_round", {}) or {}).get("value", 5)
                if isinstance(pd_get(ctx.pd, "thresholds.dance_9_to_12_stop_after_round"), dict) else 5)
    else:
        n = 0
    reach = ""
    if n and isinstance(vars.get("life"), int):
        # src049 (增压子 BV1oSKc6JEhn): the per-round floor (≥8 before every later round) caps what the plan text says
        costs = list(entry.get("rounds_cost") or [1, 1, 2, 2, 2, 3, 3, 3])
        first = int(pd_get(ctx.pd, "thresholds.dance_never_below", 9) or 9)
        r = dance_reach(vars["life"], costs, first)
        if r < n:
            reach = f" (入场生命{vars['life']}: 没有退血时最多跳{r}圈——每圈开跳前要生命≥8; 有退血才可能到{n}圈)"
    return n, f"{sh}: " + "; ".join(why) + reach


def dance_choice(ev: EventPage, ctx: T.Ctx) -> tuple[Optional[str], str, list[str]]:
    cites = ["POLICY§3 被歌颂的影子", "手册01§7.2"]
    entry = pd_event(ctx.pd, DANCE_TITLE) or {}
    costs = list(entry.get("rounds_cost") or [1, 1, 2, 2, 2, 3, 3, 3])
    entering = find_option(ev.options, ["我不会跳舞"]) is not None
    done = 0 if entering else int(ctx.state.counters.get("dance_rounds", 0))
    target, why = dance_target(ctx)
    join = find_option(ev.options, [DANCE_JOIN])
    stop = find_option(ev.options, DANCE_STOP)
    if join is None:
        if len(ev.options) == 1 and not is_battle_option(ev.options[0], []):
            return ev.options[0].title, f"跳舞结果页「{ev.options[0].title}」, 继续", cites
        if stop is not None:
            return stop.title, "跳舞: 只剩停止选项", cites
        return None, "跳舞页面没认出「加入它们」/停止选项", cites + ["H-07"]
    life = life_for_rules(ctx.state)
    never_below = int(pd_get(ctx.pd, "thresholds.dance_never_below", 9) or 9)
    nxt = costs[done] if done < len(costs) else costs[-1]
    # EV-16: the first round needs dance_never_below (9); later rounds life_now ≥ 8 and life_now > cost
    floor_life = never_below if done == 0 else 8
    if WIN_DANCE_ON:
        floor_life = 1                                 # WIN-DANCE-01: only life − cost ≥1 (below)
        cites = cites + ["WIN-DANCE-01"]
    kill = one_leak_kills(ctx)
    if kill and stop is not None:
        # VOD-NA-LIFE-01 (钠镓 BV1CgW86nE7x 41:4x 命3 跳一圈 → 2/10): no round while one leak kills
        return stop.title, f"跳舞停在第{done}圈: {kill} → 不跳", cites + list(NA_LIFE01_CITES)
    if done < target and life >= floor_life and life - nxt >= 1:
        return join.title, f"跳舞第{done + 1}圈(目标{target}圈, 生命{life}, 本圈耗{nxt}): {why}", cites
    if stop is None:
        if len(ev.options) == 1:
            return None, f"跳舞已到目标({done}/{target}圈)或生命不足({life}), 但画面没有停止选项", cites + ["H-07"]
        return None, "跳舞: 找不到停止选项", cites + ["H-07"]
    return stop.title, f"跳舞停在第{done}圈(目标{target}, 生命{life}<{never_below}或已达标): {why}", cites


# ----------------------------------------------------------------------------------------------------------
# actions
# ----------------------------------------------------------------------------------------------------------
def _page_action(page: Page, kind: ActKind, title: Optional[str] = None, xy: Optional[T.XY] = None
                 ) -> Optional[Action]:
    for a in page.actions:
        if a.kind != kind or a.safety == Safety.FORBIDDEN:
            continue
        if title is not None and not title_match(a.target or a.label, title):
            continue
        if xy is not None and a.xy is not None and tuple(a.xy) != tuple(xy):
            continue
        return a
    return None


def option_action(page: Page, opt: EventOption) -> Action:
    a = _page_action(page, ActKind.EVENT_OPTION, opt.title)
    if a is not None:
        return a
    x, y = opt.xy
    g = guard_text(opt.title)
    return Action(kind=ActKind.EVENT_OPTION, label=f"选 {opt.title}", target=opt.title, xy=(x, y),
                  script=f"tap {x},{y}; wait 确定这么做 3", guards=[g] if g else [], safety=Safety.OK,
                  meta={"index": opt.index, "effect": opt.effect, "raw": opt.raw})


def confirm_action(page: Page, ev: EventPage, title: str) -> Action:
    a = _page_action(page, ActKind.EVENT_CONFIRM, None, ev.confirm_xy)
    if a is not None:
        return a
    x, y = ev.confirm_xy
    return Action(kind=ActKind.EVENT_CONFIRM, label=f"确认 {title}", target=title, xy=(x, y),
                  script=f"tap {x},{y}; ready 8", guards=["确定这么做"], safety=Safety.OK)


def scroll_action(page: Page, name: str) -> Action:
    for a in page.actions:
        if a.kind == ActKind.SCROLL and a.target == name:
            return a
    (x1, y1), (x2, y2), verb = T.SWIPES[name]
    label = "上滑事件选项" if name == "event_up" else "下滑事件选项"
    return Action(kind=ActKind.SCROLL, label=label, target=name, xy=None,
                  script=f"{verb} {x1},{y1} {x2},{y2}; ready 2", safety=Safety.OK)


def stop(question: str, reason: str, cites: list[str], *, clear: bool = False,
         alternatives: Optional[list[Alternative]] = None) -> Decision:
    return Decision(kind=DecisionKind.STOP, question=question, reason=reason, cites=list(dict.fromkeys(cites)),
                    clear_pending=clear, alternatives=alternatives or [], policy=POLICY)


def options_listing(ev: EventPage) -> str:
    return " | ".join(f"{o.index}.{option_text(o)}{'(已选中)' if o.selected else ''}" for o in ev.options)


def ask_decision(ev: EventPage, ctx: T.Ctx, reason: str, cites: list[str], *, guess: Optional[str] = None,
                 info: Optional[dict] = None) -> Decision:
    info = info or identify(ev, ctx)
    hints = db_hints(ctx, info["db"][0] if info["db"] else None)
    q = f"事件「{ev.title}」需要你选: {options_listing(ev)}"
    if guess:
        q += f"。我的建议: {guess}"
    if hints:
        q += "。参考: " + "; ".join(hints)
    q += "。选好后用 pilot.py do \"<选项文字>\""
    return stop(q, reason, cites + ["R-E-03", "H-07"], clear=True)


def _battle_commit(ev: EventPage, ctx: T.Ctx, opt: EventOption) -> Optional[dict]:
    """EV-05: confirming an option that is / leads to a battle → remember it (stage hint for the hand-off note and
    the fighter; the next forced battle page of this event passes the gate)."""
    try:
        from bfpilot import evtable
        info = {"table": evtable.match_scene(ev.title.strip(), ev.options, description=ev.description)}
    except Exception:                                  # noqa: BLE001
        info = {}
    row = table_row(info, opt.title)
    if not leads_to_battle(opt, [], row):
        return None
    hint = None
    entry = pd_event(ctx.pd, ev.title.strip()) or {}
    for r in (entry.get("rules") or []) + (entry.get("alt") or []):
        if isinstance(r, dict) and r.get("leads_to_battle") and title_match(opt.title, str(r.get("option") or "")):
            hint = str(r["leads_to_battle"])
    if hint is None:
        for r in (entry.get("rules") or []):
            if isinstance(r, dict) and r.get("leads_to_battle"):
                hint = str(r["leads_to_battle"])
                break
    eff = (opt.effect or "") + (getattr(row, "effect", "") or "")
    out = {"event": ev.title.strip(), "option": opt.title, "stage_hint": hint,
           "emergency": bool(re.search("艰难|紧急|险路恶敌", eff))}
    # v0.7-K: hints for the user's battle prep (narrow-path tier, 汉科 隐匿 …): events.<t>.advice + the table's handover
    try:
        advice = event_advice(entry, ctx, event_vars(entry, ev, ctx))
    except Exception:                                  # noqa: BLE001 - hints never block the flow
        advice = []
    if getattr(row, "handover", None):
        advice.append("表: " + str(row.handover))
        out["handover"] = str(row.handover)
    if advice:
        out["advice"] = advice
    return out


GAP_JN05_ON = True              # GAP-JN-05 (2026-11-15): scroll for an option not on screen (bounded), then STOP
GAP_JN05_MAX_SCROLLS = 2


def _merged_only(o: EventOption) -> bool:
    """An option of the event_scan merged view that was seen before the swipe (not on this screen)."""
    return o.index == 0 and tuple(o.xy or (0, 0)) == (0, 0)


def option_decision(page: Page, ev: EventPage, ctx: T.Ctx, title: str, reason: str, cites: list[str], *,
                    alternatives: Optional[list[Alternative]] = None, memo_on_confirm: Optional[dict] = None,
                    score: Optional[float] = None, merged: Optional[list[str]] = None) -> Decision:
    """Drive the `event` flow toward `title`: tap the banner, scroll when anything sits under the 编队 bar
    (H-10), then press ✓.  Gate is applied first: NEEDS_USER / FORBIDDEN → STOP."""
    from bfpilot import no_six_guard
    checked, reason, cites = no_six_guard.event_veto(ev, ctx, title, reason, cites)
    if checked is None:
        return stop(reason, reason, cites, clear=True)
    changed = checked != title
    if changed:
        title, memo_on_confirm, score, alternatives = checked, None, None, None
    cites = list(dict.fromkeys(cites))
    safety, gwhy = gate_why(title, ev, ctx)
    if safety == Safety.FORBIDDEN:
        return stop(f"事件「{ev.title}」: 规则想选「{title}」但被禁止({gwhy}), 请你决定: {options_listing(ev)}",
                    gwhy, cites + ["H-07"], clear=True)
    if safety == Safety.NEEDS_USER:
        return stop(f"事件「{ev.title}」: 建议「{title}」, 但{gwhy}。同意就运行 pilot.py do \"{title}\", "
                    f"否则告诉我改选哪个: {options_listing(ev)}", reason + "; " + gwhy, cites + ["Q-10"], clear=True)
    pend = ctx.state.pending
    pdata = dict(pend.data) if (not changed and pend is not None and pend.kind == "event" and isinstance(pend.data, dict)
                               and pend.data.get("title") == ev.title) else {}
    scrolls = int(pdata.get("scrolls", 0))
    # `ev` may be the event_scan MERGED view (policy_nodes.special_event gets it): options seen before the swipe
    # carry index 0 / xy (0,0) and are NOT on this screen.  Only on-screen options are ever tapped (H-08); a merged
    # one means "scroll back down" (review fix 2026-11-10: 溯源 built `tap 0,0`, which safety then blocked).
    on_screen = [o for o in ev.options if not _merged_only(o)]
    off_screen = [o.title for o in ev.options if _merged_only(o)]
    opt = find_option(on_screen, [title])
    all_titles = merged or pdata.get("merged") or ([o.title for o in ev.options] if off_screen else [])
    base = {"title": ev.title, "option": title, "memo": memo_on_confirm or pdata.get("memo") or {},
            "scrolls": scrolls, "merged": all_titles}
    if opt is None:
        known = list(merged or []) + off_screen + list(pdata.get("merged") or [])
        if any(title_match(t, title) for t in known) and scrolls < MAX_SCAN_SCROLLS:
            return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_down"),
                            reason=f"{reason}; 目标选项在上方, 先下滑", cites=cites,
                            pending=Pending("event", target=title, data={**base, "scrolls": scrolls + 1}, ttl=5),
                            policy=POLICY)
        if GAP_JN05_ON and scrolls < GAP_JN05_MAX_SCROLLS and on_screen \
                and not any(title_match(t, title) for t in known):
            # GAP-JN-05 (living小唯 BV1jnWz6vEpu 45:08 溯源: 「不应该冒进」 below the fold): the wanted option was never
            # seen → scroll the list up (rows below come into view) a bounded number of times, then STOP
            return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_up"),
                            reason=f"{reason}; 画面上没有「{title}」, 上滑找下面的选项({scrolls + 1}/"
                                   f"{GAP_JN05_MAX_SCROLLS}, GAP-JN-05)", cites=cites + ["GAP-JN-05", "H-10"],
                            pending=Pending("event", target=title, data={**base, "scrolls": scrolls + 1}, ttl=5),
                            policy=POLICY)
        return stop(f"事件「{ev.title}」: 想选「{title}」但画面上找不到: {options_listing(ev)}",
                    reason, cites + ["H-07"], clear=True)
    if opt.selected and ev.confirm_xy is not None:
        if ev.confirm_xy[1] > H10_MAX_Y:
            if scrolls >= MAX_SCAN_SCROLLS:
                return stop(f"事件「{ev.title}」: ✓ 一直在 y={ev.confirm_xy[1]}(编队栏下), 上滑没用, 请手动确认「{title}」",
                            "H-10 scroll limit", cites + ["H-10"], clear=True)
            return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_up"),
                            reason=f"{reason}; ✓ 在 y={ev.confirm_xy[1]} 会点到编队栏, 先上滑(H-10)",
                            cites=cites + ["H-10"],
                            pending=Pending("event", target=title, data={**base, "scrolls": scrolls + 1}, ttl=5),
                            policy=POLICY)
        act = confirm_action(page, ev, title)
        memo = dict(pdata.get("memo") or memo_on_confirm or {})
        memo["floor.events_done+"] = ev.title
        # A preview alone is not a reward. Retain the verified choice until
        # the following named result page, even if the bottom counter is hidden.
        if opt.selected and ((ev.title == "无人商店" and opt.title in (
                "搬一个大桶", "搬两个小桶", "推装着轮子的巨大木桶"))
                or (ev.title == "回滚文明" and opt.title == "接过藏品")):
            from . import inventory_context as inventory
            import sqlite3
            try:
                item = inventory._event_offer(opt, inventory._catalog(T.DB_URI), []).get("reward")
            except (sqlite3.Error, OSError):
                item = None
            if item and item.get("canonical") and item["canonical"] != "血孩子":
                memo["flags._event_relic_pending"] = dict(
                    event=ev.title, name=item["canonical"], floor=ctx.state.floor, step=ctx.step)
        commit = _battle_commit(ev, ctx, opt)
        if commit:
            memo["flags.event_battle_commit"] = commit
            if commit.get("handover"):           # cross-area BB-3.1 / BB-8.1: template_extras prints 「事件交接」
                memo["flags.battle_handover"] = commit["handover"]
        # cross-area RN-c2 (route_nodes chunk 2): the option that makes the next area fertile (沃土) → M-RN-17 reads it
        if ev.title.strip() == "呼吸的红苔" and ("沃土" in option_text(opt) or "笼控器" in title or "种" in title):
            fl_now = page.hud.floor if page.hud is not None and page.hud.floor is not None else ctx.state.floor
            if fl_now is not None:
                memo["flags.fertile_soil_floor"] = int(fl_now) + 1
        return Decision(kind=DecisionKind.ACT, action=act, reason=f"{reason}; 已选中「{title}」, 点 ✓ 确认",
                        cites=cites, clear_pending=True, memo=memo, score=score, alternatives=alternatives or [],
                        expect=Expect(gone=[o.title for o in ev.options][:4]), policy=POLICY)
    if opt.xy[1] > H10_MAX_Y:
        if scrolls >= MAX_SCAN_SCROLLS:
            return stop(f"事件「{ev.title}」: 选项「{title}」在 y={opt.xy[1]}, 上滑没用", "H-10 scroll limit",
                        cites + ["H-10"], clear=True)
        return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_up"),
                        reason=f"{reason}; 选项在 y={opt.xy[1]} 靠近编队栏, 先上滑(H-10)", cites=cites + ["H-10"],
                        pending=Pending("event", target=title, data={**base, "scrolls": scrolls + 1}, ttl=5),
                        policy=POLICY)
    if pdata.get("option") and title_match(pdata["option"], title) and pdata.get("tapped") \
            and opt.selected and ev.confirm_xy is None:
        return stop(f"事件「{ev.title}」: 点了「{title}」但没看到 ✓", "confirm button not found", cites + ["H-07"],
                    clear=True)
    act = option_action(page, opt)
    return Decision(kind=DecisionKind.ACT, action=act, reason=reason, cites=cites, score=score,
                    alternatives=alternatives or [],
                    pending=Pending("event", target=title, data={**base, "tapped": True}, ttl=5),
                    expect=Expect(kinds=[PageKind.EVENT], present=["确定这么做"]), policy=POLICY)


# ----------------------------------------------------------------------------------------------------------
# entry point
# ----------------------------------------------------------------------------------------------------------
def _merged_page(ev: EventPage, saved: list[list]) -> tuple[EventPage, list[str], bool]:
    """Merge the options seen before scrolling with this screen (by normalized title)."""
    have = {norm(o.title) for o in ev.options}
    extra = []
    new = False
    prev_titles = {norm(s[0]) for s in saved}
    for o in ev.options:
        if norm(o.title) not in prev_titles:
            new = True
    for s in saved:
        if norm(s[0]) not in have:
            extra.append(EventOption(index=0, title=s[0], effect=s[1] if len(s) > 1 else "",
                                     raw=s[2] if len(s) > 2 else "", xy=(0, 0)))
    merged = EventPage(title=ev.title, options=extra + list(ev.options), confirm_xy=ev.confirm_xy,
                       description=ev.description, maybe_more_below=ev.maybe_more_below)
    return merged, [o.title for o in merged.options], new


SUN_PACT_EVENT = "大红按钮"
SUN_PACT_OPTION = "这个按钮是做什么用的"


def mill_option(ev):
    if ev.title != "沉重的契约":
        return None
    matches = [o for o in ev.options if o.title == "推翻石磨"]
    if len(matches) != 1 or not re.fullmatch(r"消耗一半目标生命值[，,、]?获得5行动力",
                                              re.sub(r"\s+", "", matches[0].effect or "")):
        return None
    return matches[0]


def decide_event(page: Page, ctx: T.Ctx) -> Decision:
    """v0.3 wrapper: every decision on an event page remembers the title as seen on this floor
    (flags.seen_event_<title> = floor; CC-09: seen_heavy_contract / seen_lake_fairy), and confirming 大红按钮 records
    祭日之契 (flags.sun_pact_done: the 余径 is gone and items break after one move, CC-08)."""
    d = _decide_event(page, ctx)
    ev = page.payload
    if not isinstance(ev, EventPage) or not ev.title.strip():
        return d
    floor = page.hud.floor if page.hud is not None and page.hud.floor is not None else ctx.state.floor
    memo = dict(d.memo or {})
    commit = (ctx.state.flags or {}).get("event_battle_commit")
    if isinstance(commit, dict) and commit.get("event") != ev.title.strip():
        memo.setdefault("flags.event_battle_commit", None)              # EV-05: another event now
        if (ctx.state.flags or {}).get("battle_handover"):
            memo.setdefault("flags.battle_handover", None)
    if ev.title.strip() == DANCE_TITLE and find_option(ev.options, ["我不会跳舞"]) is not None:
        memo.setdefault("flags.dance_entry_life", life_for_rules(ctx.state))   # EV-16
    key = f"flags.seen_event_{ev.title.strip()}"
    if floor is not None and ctx.state.flags.get(key[6:]) != floor:
        memo.setdefault(key, floor)
    a = d.action
    if ev.title.strip() == SUN_PACT_EVENT and a is not None and a.kind == ActKind.EVENT_CONFIRM \
            and (title_match(a.target or "", SUN_PACT_OPTION)
                 or any(o.selected and title_match(o.title, SUN_PACT_OPTION) for o in ev.options)):
        memo["flags.sun_pact_done"] = floor if floor is not None else True
    if memo:
        d.memo = memo
    return d


def _first_row(m: Any):
    """The table row shown first in the game: the smallest choice-id number (choice_ro6_final1_1 = 说服同伴)."""
    best = None
    for r in m.all_rows:
        if not r.titles:
            continue
        nums = [int(x) for c in r.choice_ids for x in re.findall(r"_(\d+)$", str(c))]
        if nums and (best is None or min(nums) < best[0]):
            best = (min(nums), r)
    return best[1] if best else None


def _top_check(page: Page, ev: EventPage, ctx: T.Ctx):
    """LRG #20.  Returns a Decision (swipe event_down), a (merged view, titles) tuple once the list is back at the top
    (the options seen while scrolled are merged in, so no event_scan is needed), or None (nothing to do)."""
    pend = ctx.state.pending
    mine = pend is not None and isinstance(pend.data, dict) and pend.data.get("title") == ev.title
    sig = [[o.title, o.effect, o.raw, list(o.xy or (0, 0))] for o in ev.options]
    if mine and pend.kind == "event_top":
        n = int(pend.data.get("n", 1))
        top_y = min((o.xy[1] for o in ev.options if o.xy), default=0)
        changed = [s[:3] + [s[3][1]] for s in sig] != [s[:3] + [s[3][1]] for s in pend.data.get("sig") or []]
        first_off = bool(pend.data.get("first_title")) and not any(
            title_match(o.title, t) for o in ev.options for t in pend.data["first_title"])
        if changed and (top_y > EVENT_TOP_Y or first_off) and n < 3:
            return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_down"),
                            reason=f"事件「{ev.title}」选项还在往回滑, 再下滑一次", cites=["LRG-20", "DESIGN§6 event_scan"],
                            pending=Pending("event_top", target=ev.title,
                                            data={**pend.data, "n": n + 1, "sig": sig}, ttl=3), policy=POLICY)
        merged, titles, _new = _merged_page(ev, pend.data.get("options") or [])
        return merged, titles
    if mine and pend.kind in ("event", "event_scan"):
        return None
    if ev.title == "湖中仙女" and not ev.maybe_more_below:
        from .parse import _complete_event_stack
        if _complete_event_stack(ev, page.info):
            # 继续拿出诚意 replaces 拿出诚意 on this page. It is not a scrolled-off row.
            return None
    if not ev.options or not any(o.xy for o in ev.options):
        return None
    low_top = min(o.xy[1] for o in ev.options if o.xy) > EVENT_TOP_Y
    try:
        from bfpilot import evtable
        m = evtable.match_scene(ev.title.strip(), ev.options, description=ev.description)
    except Exception:                                  # noqa: BLE001
        m = None
    if m is None or any(o.selected for o in ev.options):
        return None                                    # unknown event / an option already selected
    # the scene's option 1 (smallest choice id = the top of the list in the game) is not on screen → scrolled
    first = _first_row(m)
    if first is None or any(any(title_match(o.title, t) for t in first.titles) for o in ev.options):
        return None
    if not low_top and len({norm(r.title) for r in m.all_rows if r.titles}) < LONG_SCENE_ROWS:
        # the top option sits high: a list of ≤4 rows scrolls at most ~85 px (run 7 险路尽头 0149 → 0150: 237 → 154),
        # so it is at its top and the first row is simply not offered.  A long scene (愈创之心 / 安全的角落 / 开局支援 /
        # 失与得Ⅲ: 5+ distinct rows) can scroll a whole option past y=120 (verify 2026-11-11, LRG #20) → swipe anyway.
        return None
    missing = [first.title]
    return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_down"),
                    reason=f"事件选项滑回顶部: 「{ev.title}」的选项「{missing[0]}」不在画面上(LRG#20)",
                    cites=["LRG-20", "DESIGN§6 event_scan"],
                    pending=Pending("event_top", target=ev.title,
                                    data={"title": ev.title, "first": [o.title for o in ev.options][:1], "n": 1,
                                          "first_title": list(first.titles),
                                          "sig": sig, "options": [[o.title, o.effect, o.raw] for o in ev.options]},
                                    ttl=3), policy=POLICY)


# VOD-NA-EV-01 / BUG-NA-01 (幻术杯 钠镓 BV1CgW86nE7x 23:06, frame 001386000): 原始娱乐's second page offers only 「应战」
# (已选中, 遭遇一场特殊的战斗), but the read also carried a stray 「好犀利的操作」 (a 弹幕 line at x≈1183) as option 1 → two
# options, the EV-05 forced-page rule (forced_table_option, single_safe_option) never saw a single option and the pilot
# stopped (「规则选「直视对方/回避视线」但画面上没有对应选项」).  狭路相逢 is always fought (user 2026-11-13), so on these
# events an on-screen 'option' that is no option of the event in the game data is dropped when exactly one real option
# stays; the EV-05 / BUG-ZS-01 forced-page machinery then confirms 「应战」 as before (gate_why: 狭路相逢默认打).
NA_EV01_ON = True               # test switch: VOD-NA-EV-01 / BUG-NA-01 原始娱乐 「应战」 page: stray non-event options ignored
NA_DUEL_TITLES = ("原始娱乐", "掠夺成性")
NA_EV01_CITES = ["VOD-NA-EV-01", "BUG-NA-01", "钠镓 BV1CgW86nE7x 23:06"]


def duel_noise_view(ev: EventPage) -> Optional[tuple[EventPage, list[str]]]:
    """(page without the stray options, their titles) on a 狭路相逢 event page whose options include text that is no
    option of the event (events_all, every scene) while exactly one real option stays; None = nothing to drop."""
    if not NA_EV01_ON or not any(k in (ev.title or "") for k in NA_DUEL_TITLES):
        return None
    try:
        from bfpilot import evtable
        table = evtable.load()
        known = [t for key in evtable.events_for(ev.title.strip(), table)
                 for sid in ((table.get(key) or {}).get("scenes") or {})
                 for r in evtable.scene_rows(key, sid, table) for t in r.titles]
    except Exception:                                  # noqa: BLE001 - no table → keep the page as read
        return None
    if not known:
        return None
    real = [o for o in ev.options if any(title_match(o.title, t) for t in known)]
    noise = [o.title for o in ev.options if o not in real]
    if not noise or len(real) != 1:
        return None
    import dataclasses as _dc
    return _dc.replace(ev, options=real), noise


def _decide_event(page: Page, ctx: T.Ctx) -> Decision:
    ev = page.payload
    if not isinstance(ev, EventPage):
        return stop("事件页没解析出选项", "payload is not EventPage", ["H-07"])
    if not ev.options:
        return stop(f"事件「{ev.title}」没有读到任何选项", "no options", ["H-07"])
    noise: list[str] = []
    dn = duel_noise_view(ev)                           # VOD-NA-EV-01 / BUG-NA-01
    if dn is not None:
        ev, noise = dn
    st = ctx.state
    pend = st.pending

    # Re-read the payment after a selection change, even on resume with a stale cash target.
    if ev.title == "沉寂之屋":
        hp = life_for_rules(st)
        if page.hud and page.hud.life is not None:
            hp = min(hp, page.hud.life)
        vine = [o for o in ev.options if o.title == "清理门上的人形藤蔓" and not _merged_only(o)]
        if (hp > 2 and len(vine) == 1 and "消耗2目标生命值，获得笼控器" in (vine[0].effect or "")
                and sum(bool(o.selected) for o in ev.options) <= 1):
            return option_decision(page, ev, ctx, vine[0].title,
                                   f"沉寂之屋用2目标生命换笼控器，剩{hp - 2}，省8锭", ["USER-SILENT-HOUSE"])

    # 1. continue an `event` flow for this event (tap → ✓, H-10 scrolls)
    if pend is not None and pend.kind == "event" and isinstance(pend.data, dict) \
            and pend.data.get("title") == ev.title and pend.data.get("option"):
        want = pend.data["option"]
        if find_option(ev.options, [want]) is not None or pend.data.get("scrolls"):
            return option_decision(page, ev, ctx, want, f"继续选「{want}」", ["POLICY§3", "H-10"],
                                   memo_on_confirm=pend.data.get("memo") or None,
                                   merged=pend.data.get("merged"))

    # 1a. BUG-ZS-01: the user picked an option with `pilot.py do` (Q-10 OK, flags.event_battle_commit.user_ok) and it is
    # selected on screen → press its ✓; the rules never re-pick over the user's choice
    uc = (st.flags or {}).get("event_battle_commit")
    if ZS_BUG01_ON and isinstance(uc, dict) and uc.get("user_ok") and uc.get("event") == ev.title.strip():
        uo = find_option(ev.options, [str(uc.get("option") or "")])
        if uo is not None and uo.selected:
            return option_decision(page, ev, ctx, uo.title, f"你已选「{uo.title}」(pilot.py do), 确认",
                                   ["Q-10", "BUG-ZS-01", "EV-05"])

    # 1b. LRG #20: an option list first seen scrolled (the table's first option is not on screen and the topmost
    # option sits low) is swiped back to the top before it is read; event_down until it stops changing.
    merged_titles: Optional[list[str]] = None
    view = ev
    top = _top_check(page, ev, ctx)
    if isinstance(top, Decision):
        return top
    if isinstance(top, tuple):
        view, merged_titles = top

    # 2. scan for options below the fold (event_scan)
    scanning = (pend is not None and pend.kind == "event_scan" and isinstance(pend.data, dict)
                and pend.data.get("title") == ev.title)
    if scanning:
        view, merged_titles, new = _merged_page(ev, pend.data.get("options") or [])
        sc = int(pend.data.get("scrolls", 1))
        if new and ev.maybe_more_below and sc < MAX_SCAN_SCROLLS:
            return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_up"),
                            reason=f"事件「{ev.title}」选项还没看全, 继续上滑", cites=["DESIGN§6 event_scan"],
                            pending=Pending("event_scan", target=ev.title,
                                            data={"title": ev.title, "scrolls": sc + 1,
                                                  "options": [[o.title, o.effect, o.raw] for o in view.options]},
                                            ttl=3), policy=POLICY)
    elif ev.maybe_more_below and merged_titles is None and not (
            pend is not None and pend.kind == "event" and isinstance(pend.data, dict)
            and pend.data.get("title") == ev.title):
        return Decision(kind=DecisionKind.ACT, action=scroll_action(page, "event_up"),
                        reason=f"事件「{ev.title}」最后一个选项在 y≥480, 先上滑看有没有更多选项再决定",
                        cites=["DESIGN§6 event_scan", "H-10"],
                        pending=Pending("event_scan", target=ev.title,
                                        data={"title": ev.title, "scrolls": 1,
                                              "options": [[o.title, o.effect, o.raw] for o in ev.options]},
                                        ttl=3), policy=POLICY)

    from . import agent_actions
    if agent_actions.active(ctx):
        if ev.title == "沉重的契约":
            opt = mill_option(view)
            if not opt or not page.hud or not page.hud.life or page.hud.life != ctx.state.life:
                return stop("沉重的契约未核准推翻石磨的效果或当前生命，未确认。","USER-MILL",["H-07"])
            d = option_decision(page,view,ctx,opt.title,"玩家指定消耗一半生命换5行动力",
                                ["USER-MILL"],merged=merged_titles)
            if d.action and d.action.kind == ActKind.EVENT_CONFIRM:
                if ([o.title for o in ev.options if o.selected] != [opt.title]
                        or d.action.meta.get("selected") != opt.title):
                    return stop("推翻石磨选中状态不明确，未确认。","USER-MILL",["H-07"])
            elif not d.pending or d.pending.target != opt.title:
                return stop("推翻石磨未通过复核，未改选。","USER-MILL",["H-07"])
            return agent_actions.register(ctx,[d])
        return agent_actions.register(ctx,agent_actions.event_choices(page,ctx,view,merged_titles))

    # 3. special titles (policy_nodes) — they reuse option_decision
    if view.title.strip() in SPECIAL_TITLES:
        try:
            from bfpilot import policy_nodes
            d = policy_nodes.special_event(page, view, ctx)
        except ImportError:
            d = None
        if d is not None:
            if scanning:
                d.clear_pending = d.clear_pending or d.pending is None
            if view.title.strip() in LOSS_GAIN_TITLES and d.kind in (DecisionKind.STOP, DecisionKind.ACT):
                # v0.7-K: the user does the swap (the swap page itself is handed over with the same advice, engine)
                d = _with_advice(d, loss_gain_advice(ctx))
            return d

    # 4. rule → option
    title, reason, cites = choose(view, ctx)
    if noise and title is not None:
        reason += (f"（画面上的「{'/'.join(noise)}」不是「{view.title}」的选项(弹幕 / 识图串入), 不算; "
                   f"狭路相逢照打, VOD-NA-EV-01 / BUG-NA-01）")
        cites = list(cites) + list(NA_EV01_CITES)
    adv = _advice_for(view, ctx)
    if title is None:
        return _with_advice(ask_decision(view, ctx, reason, cites), adv)
    memo = {}
    if view.title == DANCE_TITLE and norm(title) == norm(DANCE_JOIN):
        entering = find_option(view.options, ["我不会跳舞"]) is not None
        memo = {"counters=dance_rounds": 1} if entering else {"counters.dance_rounds": 1}
    alts = [Alternative(label=o.title, why_not="规则没选") for o in view.options if not title_match(o.title, title)]
    d = option_decision(page, ev, ctx, title, reason, cites, alternatives=alts, memo_on_confirm=memo or None,
                        merged=merged_titles)
    if scanning and d.pending is None:
        d.clear_pending = True
    return _with_advice(d, adv)


LOSS_GAIN_TITLES = ("失与得", "回滚文明")


def _advice_for(ev: EventPage, ctx: T.Ctx) -> list[str]:
    try:
        entry = pd_event(ctx.pd, ev.title.strip())
        return event_advice(entry, ctx, event_vars(entry, ev, ctx)) if entry else []
    except Exception:                                  # noqa: BLE001 - hints never block the flow
        return []


def _with_advice(d: Decision, adv: list[str]) -> Decision:
    """v0.7-K: append the event's advice lines to the reason, and to the question when the user must answer."""
    if not adv:
        return d
    txt = "提示: " + "；".join(adv)
    d.reason = (d.reason + "; " if d.reason else "") + txt
    if d.kind == DecisionKind.STOP and d.question:
        d.question += "。" + txt
    return d


def loss_gain_advice(ctx: T.Ctx) -> list[str]:
    """失与得 swap hints (special_nodes.loss_gain.swap_advice): the swap UI is the user's (policy_nodes asks)."""
    try:
        return event_advice({"advice": pd_get(ctx.pd, "special_nodes.loss_gain.swap_advice", []) or []}, ctx,
                            rule_vars(ctx))
    except Exception:                                  # noqa: BLE001
        return []

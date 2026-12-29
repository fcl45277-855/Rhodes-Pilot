"""bfpilot.policy_nodes - map decisions, exits, special nodes (DESIGN §7.5, §8.4; POLICY §2, §7).  Owner: C.

decide_map(page, ctx) -> Decision, in this order (DESIGN §8.4):
    1 marker missing → WAIT, LOCATE, STOP          2 zoom_incomplete → WAIT
    3 hud.box_overload → policy_loot.box_overload_action
    4 move panel open → continue `move_mode` or CLOSE_PANEL (40,420 only; H-09)
    5 pending `hop` → verify the node panel, gates, GO with `expect 步行前往|加工品前往` (H-09)
    6 floor information gathering (zoom out / mapscan / scout), once per floor, nothing pending
    7 node panel open with nothing pending → CLOSE_PANEL
    8 plan (route.plan over build_request)         9 no plan → hunt check / STOP (R-F-30/33/69)
    10 mode check: walking with an item loaded → move_mode 徒步跋涉; item hop not verified → move_mode <item>
    11 SELECT_NODE the hop target with pending `hop`
Gates at GO time: R-F-23 floor-3 boss, H-06 settlement, R-F-13 last-AP shop, R-E-01 encounter cash.

special_event(page, ev, ctx): 险路尽头 三重身 金色凝滞 无人商店 未涉足之树 回滚文明(失与得) 安眠一隅 溯源(误入奇境).
Every rule helper returns (choice, reason, cites[, memo]); Decisions carry reason + cites.  Pure: never mutates
ctx.state (memo / pending only), never calls ark, never writes files.

v0.3 (squad profiles, specs/squad_profile_*.json; owner B).  All hooks read ctx.pd, i.e. they act once the CC-01
overlay loader has merged the active profile; with the plain policy_data.json every hook is inert:
  * hunt preference (CC-03/04/06, CIV-10/11/12/84): hunt_policy.<floor>.prefer / prefer_if → `hunt_pref`; hunting
    floors drop the 险路尽头 / 小径 / 出口? (and 三层 boss) exit goals, R-F-11 is off, the AP is spent to exactly 0 with
    the last point into a fight (route MapPlanRequest.hunt_zero_ap / hunt_last_kinds); final_check / legs_guard /
    lineup_gate / require_before_hunt / ask_user_if (flags.hunt_ack_f<floor>) gate it;
  * 险路尽头 for 谒日之祈 (CC-04 ②, CC-05, CIV-13/26, CC-MB-07): a visit, not an exit; after 帮助 the event is left
    through an exit control ark must provide (none recorded → STOP, ARK_REQUESTS V03-4);
  * 实托邦 (CC-07): theme / 理想源 cell / stage from view hint, node badge / label / detail and state.flags; the
    理想源 is valued with node_value key `utopia_source` and nets +1 AP (−1 walk, +2 on the win); 储藏室 → shops wait
    until the source is cleared (M-22); 文明开化 floor-2 no-邦 / floor-3 圆石 reports (CC-15);
  * 熄日余径 (CC-08): fly-only region cells, `remnant` node value for its fights, per-floor AP reserve on entry,
    explorer state for the 打/跳 table, 大红按钮 only as the last AP, 祭日之契 → region gone + items single-use;
  * 不期 gate by floor + seen-event flags (CC-09); 文明开化 item costs (CC-12); 通用 small-team floor-1 skip
    (CC-GN-05) and 踏足遍历 floor-1 reveal item (CC-GN-08); 多边 N16 hunt_extra_nodes (CC-MB-06).
"""
from __future__ import annotations

import dataclasses
import re
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from typing import Any, Optional

from bfpilot import civ_dlc1 as civ_guide
from bfpilot import macroplan as MP           # user 2026-11-12 宏观路线规划 (guides → floor planner)
from bfpilot import no_six_guard as _NG       # USER-NO6-20261127: no fight without a deployable 6★
from bfpilot import policy_events as pe
from bfpilot import safety as SF               # H-06 floors shared with the safety gate (safety review v0.3)
from bfpilot import types as T
from bfpilot.state import ENDING_ENCOUNTER_NAMES
from bfpilot.types import (Action, ActKind, Alternative, CarriedItem, Cell, Decision, DecisionKind, EventOption,
                           EventPage, ExitGoal, Expect, FloorGraph, FloorMemory, GNode, MapView, MovePanel,
                           NodeKind, Page, PageKind, Pending, PlanRequest, RoutePlan, Safety)

K = NodeKind
POLICY = "policy_nodes.decide_map"
ROUTE_OVERRIDE: Any = None          # tests may inject a route stub; normally bfpilot.route is imported lazily

EXIT_KINDS = {K.DEAD_END, K.PATH_EXIT, K.BOSS, K.EXIT_UNSEEN, K.BOSS_UNSEEN}
BATTLE_KINDS = {K.BATTLE, K.EMERGENCY, K.SETTLEMENT, K.BOSS}
# Cells whose page is a fight (or may be one).  Entering one IS fighting it, so a 0-value one is never used as a
# corridor: policy_data node_value.doc「A battle node whose verdict is skip gets 0 (may still be walked through
# only if it is not a battle)」, R-F-02「分数置 0 … 不进」 (integration fix, 2026-11-10).
NO_TRANSIT_FIGHT_KINDS = {K.BATTLE, K.EMERGENCY, K.SETTLEMENT, K.NARROW, K.UNKNOWN_OMINOUS}
SHOP_KINDS = {K.STRANGE_SHOP, K.SECRET_SHOP}
WALK_ROW = "徒步跋涉"

# exit valuation [推断]: exits are worth a constant; leftover AP per R-F-14 / R-F-20
EXIT_BASE = 50.0
DEAD_END_AP_VALUE = 2.0             # AP → hope 1:1 at the 尽头 is cheap: spend the steps first (R-F-14)
PATH_EXIT_AP_VALUE = 8.0            # AP carried to the next floor through 小径 / 三重身 (R-F-14, R-F-20)
# stored tickets can only be redeemed at a 险路尽头 (AU-34; user AP rule 2026-11-11): with tickets the 小径 is only a
# fallback — it loses its carry-AP bonus and ranks below a reachable 尽头
STORED_TICKET_PATH_VALUE = EXIT_BASE - 10.0
PATH_EXIT_FLOOR4_BONUS = 20.0       # R-F-20: 四层倾向小径
UNSEEN_EXIT_VALUE = 30.0
HUNT_NOT_PLANNED = -50.0
UNKNOWN_STAGE_DISCOUNT = 0.6        # §7.5: unknown stage → value × 0.6

# item use costs (R-F-53 ranking, R-F-54 full-map items protected) [推断]
# user 2026-11-13 run 24 F2 (walked 2 AP into 远北猎场 holding 力反馈方向盘 / 气垫底座): 「用了零件只损失一步，完全可以用」
# 「尽量不要走空节点浪费步数，除非万不得已」「你可以多用零件」 → ordinary movers cost little (a saved step is worth more);
# the precious ones (喷气背包 / 结构性原理 / 坎诺特特快) keep their protection; per-floor keeps stay in plan_items caps
ITEM_USE_COST = {"报废轮子": 1.0, "报废假肢": 1.0, "标准引擎": 2.0, "试作外骨骼": 2.0, "气垫底座": 2.0,
                 "力反馈方向盘": 2.0, "重弹簧": 0.0, "小八界": 0.0, "一次性喷气背包": 20.0, "简易遥控器": 1.0,
                 "老妈妈的融雪": 2.0, "坎诺特的触须": 3.0, "结构性原理": 30.0, "坎诺特特快": 40.0,
                 "紧急逃生座椅": 2.0, "鸣笛": 0.0}
ATTACK_SPEED_CONCEPTS = ("白模鸟", "涂装黎博利")
EMPTY_WALK_PENALTY = 15.0   # user 2026-11-13: per unvisited ○ a leg enters (item use costs are 1–3, see ITEM_USE_COST)
SHOP_MOVE_VALUE = 10.0      # value per expected extra move after a 多边 黄店 (was counted as AP before)
JW_F1_LEGS = frozenset(name for name, spec in T.MOVE_ITEMS.items()
                       if MP.carry_group(name, spec) == "legs" and "ALL" in spec.targets)
# 金乌 3:19: keep a leg for F2 unless the F1 route improves substantially.
# One ordinary fight's base value is our estimate of that future opportunity.
JW_F1_LAST_LEG_VALUE = 60.0
SHOP_RESTOCK_CASH = 8       # cash that buys a leg at the 黄店 (carry reserve lifted while an unvisited 黄店 is ahead)
USER_MUST_VISIT_BONUS = 500.0   # flags.user_must_visit_f<floor> (cells the user named for this floor)

# ---- v0.3 constants (squad profiles) -----------------------------------------------------------------------
CIV, MB, GENERIC = "文明开化", "多边贸易", "通用"
HUNT_VALUE_DEFAULT = 60.0             # hunt_policy.<n>.hunt_value when the profile gives none (CIV: 60)
PRAYER_VISIT_VALUE = 80.0             # 险路尽头 visited for 谒日之祈 (10 锭) [推断: above every ordinary node]
BIG_RED_VALUE = 90.0                  # 大红按钮 = 祭日之契, the 结局Ⅳ 前置 (CIV-53) [推断 value; last AP only]
# CIV-82 「最后 1 火进作战」: the leg that spends the last AP enters a fight (the hunt follows the battle)
HUNT_LAST_KINDS = frozenset({K.BATTLE, K.EMERGENCY, K.SETTLEMENT, K.UNKNOWN_OMINOUS})
# VOD-JW-XH-002 (金乌 BV1xhHu6bEy3 例图 A/B, user-approved 2026-11-13): 文明开化 floor 1 may end the hunt route on these
# too, when the 「last step = battle」 plan fails or scores more than HUNT_LAST_RELAX_MAX_LOSS below (shops never: R-F-13)
HUNT_LAST_RELAX_F1_CIV = frozenset({K.UNKNOWN_SECRET, K.ENCOUNTER})
HUNT_LAST_RELAX_MAX_LOSS = 0.15
UTOPIA_CLEAR_AP = 2                   # 理想源: entering costs 1, the win gives +2 (CC-07, game data rogue_6_ap 2)
# v10 UT-02/UT-03: the 10 real kinds (blackflow.md §4.4, ark rogue_weather.json); 减回费 = the rules' old name of 停止点
# (kept so cond utopia('减回费') / M-RN-01 still work).  路过扣锭 is NOT a kind: it is 方针 改良 (run 24 F3 live bug).
UTOPIA_KINDS = T.UTOPIA_KINDS
UTOPIA_LEGACY = {"路过扣锭": ("policy", "改良"), "减回费": ("kind", "停止点")}
UTOPIA_THEMES = UTOPIA_KINDS + ("减回费",)
UTOPIA_HINT_RE = re.compile(r"实托邦: ?(\S+?)(?: (初期|早期|中期|晚期))?(?: 方针(改良|修正|激进|增益))?(?:\(|\s|$)")
UTOPIA_MARK = "理想源"
# route_nodes integration 2026-11-11 (policy_overlays/10_route_nodes.json)
FRUIT_BADGE = "橡果"                   # node badge 橡果 = 藏果地 [推断, DESIGN §badges] → policy key fruit_ground
AUTOPSY_NAME = "无效验尸"
REMNANT_MAP_FLOORS = {3: (4,), 4: (5,), 5: (5, 6)}   # 余径作战用下一层的图 (手册05§0.2; 五层余径会出同域共存)
FLOOR3_BOSS_AP_VALUE = 2.0            # 三层 boss 后剩余行动力 1:1 转希望 (04§4 引言, R-F-15) = 尽头的 2/点
REMNANT_MARK = "余径"
BIG_RED_BUTTON = "大红按钮"
REMNANT_RESERVE_DESCRIPTIVE = {3}     # 三层「剩 2–4 火」是描述不是门槛 (squad_profile_文明开化 floors.3.ap_plan)
CIV_ITEM_COST = {"结构性原理": 40.0, "老妈妈的融雪": 8.0, "坎诺特的触须": 6.0, "一次性喷气背包": 15.0}   # CC-12
SMALL_TEAM_SKIP_F1 = ("灌水贤者",)    # CC-GN-05 / GN-F-01: 炮手图 with ≤3 people and no E2 carry (实战6)
SMALL_TEAM_MAX = 3
REVEAL_MAX_UNREVEALED = 2             # CC-GN-08 [推断]: 踏足遍历 may spend 1 one-use item when ≤2 cells are hidden
DEAD_END_EXIT_CONTROLS = ("暂时离开", "返回地图", "返回", "退出事件", "退出")   # 「离开黑池」 is not one of them
# Q-RN-09 (用户 2026-11-13 「Yes, allow it」): 「离开黑池」 only through dead_end_leave_allowed() (hunt floors, never EV-17)
BLACK_POOL_LEAVE = "离开黑池"
DEAD_END_LEFT_FLAG = "dead_end_left"     # flags.dead_end_left = floor where the pilot left 险路尽头 via 「离开黑池」
# VOD-JW-XH-005 (金乌 BV1xhHu6bEy3 3:24 「一层腿如果非常多 可以顺手把结局拿了 再进追猎」 + MR-012; 用户 2026-11-13
# 「Yes, add it」): data hunt_policy.1.xh005_floor1_sun_pact (squad_profile_文明开化 floors.1.hunt_policy), predicate
# xh005_floor1_sun_pact(); flags.xh005_sun_pact = floor once 谒日之祈 was bought under it (cites of the 离开黑池 step)
XH005_KEY = "hunt_policy.1.xh005_floor1_sun_pact"
XH005_FLAG = "xh005_sun_pact"
XH005_CITES = ["VOD-JW-XH-005", "MR-012", "金乌 BV1xhHu6bEy3 3:24"]
GATE_HARD_FLOORS = (2, 3)             # CC-09: the floors whose 不期 rule was hard-coded in _encounter_ok
CIV_E2_CARRIES = ("机械师", "维什戴尔", "克莱门莎", "予愿安洁莉娜", "凯尔希·思衡托", "赤刃明霄陈", "斩业星熊", "圣聆初雪")
# route_nodes integration chunk 2 (2026-11-11, policy_overlays/10_route_nodes.json)
WEAKENER_NODE_NAMES = ("泪之聚落", "回滚文明", AUTOPSY_NAME)   # 结局Ⅲ 削弱节点 (blackflow.md §1.2 居民据点行, 贴吧; M-RN-14)
SETTLEMENT_RESIDENT_STEPS = 5          # 据点 = 离每个初始居民都 ≤5 步的凶戾 (里雪 BV14j3q6jELP 核心结论 6)
LEFTMOST_FIGHT_KINDS = (K.BATTLE, K.EMERGENCY, K.SETTLEMENT, K.UNKNOWN_OMINOUS)
NEAR_EXIT_SHOP_WEIGHT = 1.5            # 一层黄店一般在终点附近 (泥萌都是托 BV15aNZ6NE89, 单源) [推断 weight]
NO_ITEM_INTO_KINDS = (K.BATTLE, K.EMERGENCY, K.SETTLEMENT, K.UNKNOWN_OMINOUS)   # 白模鸟: 只用加工品进 boss (金乌)
LAST_USE_FREE_RELIC = "果腹"           # 加工品最后一次移动不耗行动力 (糯米没有球 BV1EWxd6sEVn)
# route_nodes chunk 3 (2026-11-11)
SUN_PACT_RELIC = "祭日之契"             # 耐久 >1 的加工品不再触发果腹 / 复得之轮 (里雪りあ BV1UFJq6iELk 核心结论 5)
GHOST_MAP_MAX_NODES = 2                # 一层鬼图: 6 行动力只能走 2 个有效节点 (白樱 BV1GdKk64Eo9 核心结论 1; R-F-69)
GHOST_MAP_MIN_AP = 5                   # floor_initial_ap.1 = 5 (+1 翅膀): only judged on the floor's first look
GHOST_MAP_IDLE_KINDS = (K.EMPTY, K.CLEARING, K.LOOKOUT, K.UNSEEN, K.UNREAD)   # 「有效节点」 = not these
THIN_FLOOR1_MAX_CONTENT = 4            # 一层瘦图 = 2 作战 + 1 不期 + 1 店 (exits.dead_end_options_order[0].timing)
LEGEND_GANG_TITLE = "传奇团伙"           # 六层「压本」 (Benren BV1MLtM6VE79 六层)
DUCK_STAGE_WORDS = ("合伙人会议", "鸭爵")   # 五层鸭本 ≈ 5 藏 (昀屿 BV1RPum67Efg 1:39:50)
KEEP_NODE_WORDS = WEAKENER_NODE_NAMES + ("失与得", FRUIT_BADGE)   # 居民占着、要保留的节点 (昀屿 BV1VpMB6nEp2 57:49)
# route_nodes chunk 4 (2026-11-11)
REVEAL_BONUS_BY_FLOOR = {1: 15, 2: 20, 3: 30, 4: 40, 5: 50}   # 《去踏足》 全揭露给锭 (幻天冥 BV1k3W86SEo8; route_hints.full_reveal)
CROSSROADS_DEFAULT = {"floors": [2, 3, 4, 5], "min_hidden": 2, "bonus_per_hidden_neighbour": 5, "max_bonus": 15}
# route_nodes chunk 5 (2026-11-11): roster-derived cond vars (route_hints.derived_vars overrides these lists)
DERIVED_VARS_DEFAULT = {
    "arts_dps_ops": ["阿米娅", "卡达"],                        # stages P10 虫虫游戏厅「阿米娅 / 卡达 / 术师」 (+ 术师 class)
    "cost_regen_ops": ["桃金娘", "冬时", "可露希尔", "新约能天使"],   # 金乌 BV1sFJd6JEXt 刺生灾害
    "arts_carry_ops": ["凯尔希·思衡托"],                       # 05§3.4 丛林法则「天猫真伤」 (+ 精二术师)
}
LOOKOUT_BONUS_DEFAULT = {"floors": [1, 2, 3, 4, 5], "per_unseen": 2, "min_unseen": 2, "max_bonus": 8}
HOUND_LEAK_DEFAULT = {"min_difficulty": 14, "extra_reserve": 1, "stages": ["猎犬病原"]}
# route_nodes chunk 6 (金乌 BV1L3hG6GEkA P1-25): 实托邦 phase / range / settlement text
UTOPIA_PHASE_RE = re.compile(r"(初期|早期|中期|晚期)")     # v10 UT-03: ark / game text says 初期 (= manuals' 早期)
# v10 UT-05: + scout row tag 「⚠实托邦范围内」 / panel 「本节点受到实托邦影响」 (contains 实托邦影响)
UTOPIA_AFFECT_MARKS = ("受实托邦影响", "实托邦的影响", "实托邦影响", "实托邦范围内")
# affected node's panel line 「破坏区域/范围内的理想源节点后…」 names the 理想源 but the node is not one (UT-05)
UTOPIA_SOURCE_HINT_RE = re.compile(r"破坏(?:区域|范围)内?的?理想源(?:节点)?(?:后)?[^。|]*")
UTOPIA_STAGE_BY_DIFFICULTY = {2: "初期", 6: "中期", 12: "晚期"}   # v10 UT-08 (融合总手册 §6.1 L1591-1605)
UTOPIA_POLICY_FROM_DIFFICULTY = 6                               # 方针 appears from N6 (blackflow.md §4.4)
UTOPIA_POLICY_PANEL = (("源石锭", "改良"), ("护盾", "修正"), ("生命", "激进"), ("估价", "增益"))
UTOPIA_DANGER_DEFAULT = {"去温栏": ["初期", "中期", "晚期"], "黑流地脉": ["初期", "中期", "晚期"], "微型胶囊": ["中期", "晚期"]}
UTOPIA_CLEARED_RE = re.compile(r"消除了?本?区域的?实托邦影响")          # P4 结算 「你消除了本区域的实托邦影响」
# 2026-11-13 audit: a 护盾 lost per affected node must weigh at least as much as an empty-node step (15)
WALK_SHIELD_DEFAULT = {"themes": {"黑流地脉": ["晚期"]}, "assume_phase_from_floor": {}, "penalty": 15.0,
                       "penalty_low_life": 25.0, "low_life": 7, "note": "护盾"}
FLOOR3_BOSS_MIN_TEAM = 6               # endings_squads.md 结局Ⅰ「三层进 boss 前 6 人以上」(LESSONS L18/L27)
_MAA_TEMPLATE_RE = re.compile(r"floor-(\d)-(\d{2})")


def _route():
    if ROUTE_OVERRIDE is not None:
        return _NG.wrap(ROUTE_OVERRIDE)
    try:
        from bfpilot import route
        return _NG.wrap(route)      # USER-NO6-20261127: battle cells forbidden while no 6★ can deploy (decide_map scope)
    except ImportError:
        return None


# ----------------------------------------------------------------------------------------------------------
# small builders
# ----------------------------------------------------------------------------------------------------------
def _act(page: Page, kind: ActKind, *, xy: Optional[T.XY] = None, target: Optional[str] = None) -> Optional[Action]:
    for a in page.actions:
        if a.kind != kind or a.safety == Safety.FORBIDDEN:
            continue
        if xy is not None and (a.xy is None or tuple(a.xy) != tuple(xy)):
            continue
        if target is not None and pe.norm(a.target) != pe.norm(target):
            continue
        return a
    return None


def fixed_action(page: Page, kind: ActKind) -> Action:
    """CLOSE_PANEL 40,420 / ZOOM_OUT 55,573 / LOCATE 55,515 / OPEN_MOVE_PANEL 1235,162 (FIXED_TAPS)."""
    key, label = {ActKind.CLOSE_PANEL: ("map_blank", "关面板(点左侧空白 40,420)"),
                  ActKind.ZOOM_OUT: ("map_zoom_out", "缩小地图"),
                  ActKind.LOCATE: ("map_locate", "定位到自己"),
                  ActKind.OPEN_MOVE_PANEL: ("move_panel_open", "打开移动方式面板")}[kind]
    xy = T.FIXED_TAPS[key]
    a = _act(page, kind, xy=xy)
    if a is not None:
        return a
    return Action(kind=kind, label=label, target=label, xy=xy, script=f"tap {xy[0]},{xy[1]}; ready 3",
                  safety=Safety.OK, rule="H-09" if kind == ActKind.CLOSE_PANEL else "")


SCOUT_N_MIN, SCOUT_N_MAX = 24, 40


def scout_n(page: Page) -> int:
    """How many content nodes `scout` should open.  run 24 F5 (floor-5-04, 2026-11-13): 25 content nodes, `scout n=24`
    left one 「超出 n=24 没点」 and ark (rightly) kept 「⚠ 还没看全」 → n = distinct non-empty, non-self nodes the page
    knows (after mapscan: the whole floor) + 1, between SCOUT_N_MIN and SCOUT_N_MAX."""
    v = page.payload if isinstance(page.payload, MapView) else None
    cells = {tuple(n.rel) for n in (v.nodes if v is not None else []) if n.kind not in (K.EMPTY, K.PLAYER)}
    return max(SCOUT_N_MIN, min(SCOUT_N_MAX, len(cells) + 1))


# Same four generic panels as arkflow.SCOUT_PLAIN. Never exempt an occupant,
# a real stage, a shop, a badge or an unknown *reading* from inspection.
LABEL_ONLY = frozenset((K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS, K.SAFE_CORNER, K.PASSAGE))
# These generic panels repeat the map icon. They do not reveal the event
# outcome, a shop's stock or a hidden node. A badge always takes precedence.
OVERVIEW_LABELS = LABEL_ONLY | frozenset((
    K.ENCOUNTER, K.STRANGE_SHOP, K.SECRET_SHOP, K.EMERGENCY_AID, K.FORWARD_STEP,
    K.LOOKOUT, K.LOSS_GAIN, K.DEAD_END, K.PATH_EXIT, K.WISH, K.WONDERLAND,
))


def _survey(page, ctx):
    from . import agent_move
    return scout_delta(page, ctx.state, overview=agent_move.active(ctx))


def _survey_mist(st, v, hud, fm):
    """A prior *confirmed* outline and today's source tile must agree."""
    if (not hud.utopia_present or hud.utopia_unread or not hud.utopia_kind or not hud.utopia_effect
            or not fm.utopia_outline or v.grid.utopia_outline_conflict
            or st.flags.get(f"utopia_cleared_f{st.floor}") or type(st.difficulty) is not int
            or (st.difficulty >= 6 and not hud.utopia_policy)):
        return None
    x, y, radius = fm.utopia_outline
    rel = x - fm.player_cell[0], y - fm.player_cell[1]
    zone = (*rel, radius)
    if (radius != (3 if st.difficulty >= 12 else 2)
            or any(c and tuple(c) != zone for c in (v.utopia_outline, v.grid.utopia_outline))
            or v.grid.cells.get(rel) not in ("紧急作战", "未知的凶戾")):
        return None
    return list(zone)


def scout_delta(page: Page, st: T.RunState, *, overview=False) -> Optional[dict]:
    """Require a fresh, independently matched graph before reusing static information."""
    import hashlib
    import json
    from .route import full_visible_topology
    v, hud, floor = page.payload, page.hud, st.floor
    fm = st.floors.get(str(floor))
    first = bool(fm and not fm.scouted)
    coverage = st.flags.get(f"scout_cov_f{floor}")
    if (not isinstance(v, MapView) or not hud or hud.floor != floor or not fm or fm.floor != floor
            or (not first and coverage is not True) or coverage is False
            or st.flags.get(f"utopia_unread_f{floor}") or hud.utopia_unread
            or st.flags.get(f"link_cov_f{floor}") is False or fm.topology_failures
            or any("画面上不明显、按整层版型" in line or "画面上像有连线、但整层版型" in line
                   for line in page.info or ())
            or not v.template or fm.template != v.template or not v.template_me or not v.player_xy
            or tuple(fm.player_cell or ()) != tuple(v.template_me) or v.spacing_px != 101
            or v.selected or v.move_panel or v.zoomed or v.zoom_incomplete or v.separate_blocks
            or v.panel_covers_map or v.marker_missing
            or not full_visible_topology(v) or not v.grid.edges):
        return None
    zone = None
    if (v.utopia_outline or fm.utopia_outline or hud.utopia_present
            or st.flags.get(f"utopia_present_f{floor}") or v.grid.utopia_outline or v.grid.utopia_outline_conflict):
        zone = _survey_mist(st, v, hud, fm) if overview else None
        if not zone:
            return None
    ordinary = OVERVIEW_LABELS if overview else LABEL_ONLY
    # In a fully visible F5 opening, three roaming badges can all be on
    # empty junctions. Their graph positions still participate in the fresh
    # scout proof. Inspect the base and every fate panel, skip only plain
    # labels. This exception does not apply after movement or to a fight.
    opening_badges = (first and floor == 5 and sum(n.kind == K.SETTLEMENT for n in v.nodes) == 1
                      and sum(n.kind == K.FATE for n in v.nodes) == 3
                      and sum(n.badge == "人形" and n.kind == K.FATE for n in v.nodes) == 1
                      and sum(n.badge == "兽头" and n.kind == K.EMPTY for n in v.nodes) == 3
                      and sum(bool(n.badge) for n in v.nodes) == 4)
    # The base may still be hidden. A complete graph can prove the
    # locations of three roaming badges without guessing which ominous
    # tile is the base. Keep every occupied panel, revealed base, stage
    # and fate panel in the request, including any site just vacated.
    roaming = (overview and floor in (4, 5)
               and sum(n.kind == K.SETTLEMENT for n in v.nodes) <= 1
               and sum(n.badge == "兽头" for n in v.nodes) == 3
               and sum(n.badge == "人形" for n in v.nodes) <= 1
               and all(not n.badge or n.badge == "兽头" or
                       (floor == 5 and n.kind == K.FATE and n.badge == "人形") for n in v.nodes))
    if first and (floor not in range(1,6) or fm.visited_order or fm.player_cell != fm.start_cell
                  or (v.template_start and v.template_start != fm.start_cell)
                  or st.flags.get(f"scout_runs_f{floor}") or any(m.detail or m.pending_downgrade for m in fm.nodes.values())
                  or (not (opening_badges or roaming)
                      and any(n.badge or n.kind == K.SETTLEMENT for n in v.nodes))):
        return None
    x, y = fm.player_cell
    def absolute(rel):
        return x + rel[0], y + rel[1]
    cells = {absolute(c) for c in v.grid.cells}
    edges = {T.sorted_edge(absolute(a), absolute(b)) for a, b in v.grid.edges}
    remembered = {T.sorted_edge(tuple(a), tuple(b)) for a, b in fm.edges}
    # A zoomed partial view can add a phantom link. Only let a pair of
    # independently complete, template-matched graphs replace tentative edges.
    prune = bool(overview and not fm.verified_cells and not fm.verified_edges and edges < remembered)
    if (cells != {tuple(m.cell) for m in fm.nodes.values()}
            or (edges != remembered and not prune)
            or (fm.verified_cells and (cells != set(map(tuple, fm.verified_cells))
                or edges != {T.sorted_edge(tuple(a), tuple(b)) for a, b in fm.verified_edges}))):
        return None
    by_rel = {tuple(n.rel): n for n in v.nodes}
    if len(by_rel) != len(v.nodes) or set(by_rel) != set(v.grid.cells) - {(0, 0)}:
        return None
    rows, targets, reused = [], [], 0
    residents, needs_read, labels_only = [], False, []
    checked_badges = True
    for rel, n in sorted(by_rel.items()):
        memo = fm.nodes.get(T.cell_key(absolute(rel)))
        if (not memo or memo.pending_downgrade or n.source != "view" or not n.linked
                or n.label != v.grid.cells[rel] or n.kind in (K.UNREAD, K.UNSEEN, K.EXIT_UNSEEN, K.BOSS_UNSEEN)
                or n.badge == "其他"):
            return None
        rows.append([*rel, n.label, n.badge or ""])
        # A beast on an empty junction has no panel. Require the last
        # multi-view badge read and this view to agree even on these cells.
        if "兽头" in (n.badge, memo.badge):
            checked_badges &= (n.badge == memo.badge and tuple(memo.resident_seen_from or ()) == (x, y))
        d = memo.detail
        occupied = bool(d and "占领" in (d.desc or ""))
        old_base = bool(d and d.is_settlement())
        if n.kind == K.EMPTY:
            if (occupied or old_base) and not memo.visited:
                return None
            continue
        fate = (n.kind == K.FATE and n.badge == memo.badge == "人形" and floor == 5)
        if (not n.xy or (n.badge not in (None, "兽头") and not fate) or (d and "实托邦" in (d.desc or "") and
                (not zone or abs(rel[0]-zone[0]) + abs(rel[1]-zone[1]) > zone[2]))
                or (memo.badge == "兽头" and n.badge != memo.badge)):
            return None
        if n.kind == K.SETTLEMENT and n.badge:
            return None
        # Once one panel needs a refresh, recheck every base, current
        # occupant and previously occupied site. Never reuse a moving fight.
        resident = ("base" if n.kind == K.SETTLEMENT else "occupied" if n.badge == "兽头"
                    else "released" if occupied or old_base else None)
        if (n.kind in ordinary and not resident and not n.badge and not memo.badge and not d
                and n.kind == memo.kind and memo.label == n.label and n.label == n.kind.value):
            if first or (overview and memo.checked_label != n.label):
                labels_only.append([*rel, n.label])
                continue
            if memo.checked_label == n.label:
                reused += 1
                continue
        missing = (not d or not d.step_read or d.step_read < fm.entered_step or d.label != n.label
                   or (not resident and n.kind in (K.BATTLE, K.EMERGENCY, K.BOSS)
                       and d.kind_text != n.label)
                   or not d.kind_text or not d.name or (n.kind in BATTLE_KINDS
                   and (d.name == n.label or T.node_kind(d.name) in (K.UNKNOWN_OMINOUS, K.UNKNOWN_SECRET)
                        or "盲遇" in d.kind_text)))
        if resident:
            residents.append([*rel, resident])
            missing = (missing or tuple(d.rel or ()) != rel or occupied != (resident == "occupied")
                       or old_base != (resident == "base"))
        if missing or resident:
            targets.append([*rel, n.label])
            needs_read |= missing
        else:
            reused += 1
    if (not (needs_read or (overview and labels_only)) or not (reused or labels_only)
            or len(targets) > SCOUT_N_MAX):
        return None
    # A complete single-screen floor need never have been panned. After
    # moving, bind every visible badge (even on empty cells) to a second
    # independent recognition in _scout_focus before updating any location.
    refresh_beasts = []
    refresh_needed = (residents and not opening_badges and
                      (not checked_badges or not fm.mapscanned or not fm.verified_cells
                       or st.flags.get(f"link_cov_f{floor}") is not True
                       or tuple(fm.resident_scan_cell or ()) != (x, y)))
    if roaming or refresh_needed:
        beasts = sorted(absolute(rel) for rel,n in by_rel.items() if n.badge == "兽头")
        if not roaming and (first or floor != 5 or fm.mapscanned or fm.verified_cells or fm.verified_edges
                             or len(beasts) != 3 or sum(role == "base" for _,_,role in residents) != 1
                             or any(n.badge and n.badge != "兽头" and not (n.kind == K.FATE and n.badge == "人形")
                                    for n in v.nodes)):
            return None
        if (v.offscreen_count != 0 or v.floor_node_count != len(cells)
                or (fm.verified_edges and not fm.verified_cells)
                or (fm.resident_scan_cell == (x, y) and not checked_badges)):
            return None
        for m in fm.nodes.values():
            if tuple(m.cell) in beasts:
                if m.badge != "兽头":
                    return None
            elif m.badge == "兽头" and (m.kind != K.EMPTY or tuple(m.resident_seen_from or ()) == (x, y)):
                return None
        refresh_beasts = [list(c) for c in beasts]
    if labels_only:
        # Alternate repeated battle names before signing. A second panel of
        # the same type must otherwise be closed and opened again to prove
        # it really changed. This only orders read-only observations.
        from collections import Counter
        remaining, targets = targets, []
        counts = Counter(t[2] for t in remaining)
        while remaining:
            a,b,last = targets[-1] if targets else (0,0,"")
            k = min(range(len(remaining)), key=lambda i: (
                last == remaining[i][2], -counts[remaining[i][2]],
                abs(remaining[i][0]-a) + abs(remaining[i][1]-b),i))
            row = remaining.pop(k)
            counts[row[2]] -= 1
            targets.append(row)
    # The recognition process independently computes the same signature on its fresh screen.
    proof = [floor, v.template, [x, y], rows, sorted(sorted(edge) for edge in v.grid.edges)]
    proof.append([t[:2] for t in targets])
    if overview:
        proof.append(["overview", zone])
    token = hashlib.sha256(json.dumps(proof, separators=(",", ":")).encode()).hexdigest()
    delta = {"token": token, "targets": targets, "reused": reused}
    if overview:
        delta["overview"] = True
        if prune:
            delta["prune"] = True
        if zone:
            delta["zone"] = zone
    if refresh_beasts:
        delta["refresh_beasts"] = refresh_beasts
    if labels_only:
        delta["labels_only"] = labels_only
    if residents:
        delta["residents"] = residents
    return delta


def tool_action(page: Page, kind: ActKind, *, delta=None) -> Action:
    if kind == ActKind.SCOUT and delta:
        cells = ",".join(f"{i}:{j}" for i, j, _ in delta["targets"]) or "screen"
        cmd = f"scout n={scout_n(page)} focus={cells} proof={delta['token']}"
        if delta.get("overview"):
            cmd += " overview"
            if delta.get("zone"):
                cmd += " zone=" + ":".join(map(str, delta["zone"]))
        return Action(kind=kind, label="复核全图并读取节点详情" if delta.get("labels_only") else "补读变化的节点详情", target="scout", script=cmd,
                      safety=Safety.OK, meta={"scout_delta": delta})
    a = _act(page, kind)
    if a is not None:
        if kind == ActKind.SCOUT:
            n = scout_n(page)
            a = replace(a, script=re.sub(r"scout n=\d+", f"scout n={n}", a.script),
                        target=re.sub(r"scout n=\d+", f"scout n={n}", a.target or ""))
        return a
    script = f"scout n={scout_n(page)}" if kind == ActKind.SCOUT else "mapscan"
    label = "侦察附近节点详情(只选不走)" if kind == ActKind.SCOUT else "扫描整层地图"
    return Action(kind=kind, label=label, target=script, script=script, safety=Safety.OK)


def wait_action(n: int = 2) -> Action:
    return Action(kind=ActKind.WAIT, label=f"等待 {n}s", script=f"ready {n}", safety=Safety.OK)


def scroll_action(page: Page, name: str) -> Action:
    for a in page.actions:
        if a.kind == ActKind.SCROLL and a.target == name:
            # A clipped lower row may show its remaining uses but not its name. A full
            # swipe hides the count under the hunt warning on the next page.
            # Take an overlapping view. Still require a real 剩余N次 on that row.
            if (name == "move_panel_down" and isinstance(page.payload, T.MapView)
                    and page.payload.move_panel and page.payload.move_panel.scrollable
                    and ((any(o.name == WALK_ROW for o in page.payload.move_panel.options)
                          and any(920 <= w.x <= 1070 and 647 <= w.y <= 695 and "周围12格" in w.t
                              for w in page.texts))
                         or (any(920 <= w.x <= 1000 and 630 <= w.y <= 652
                                 and re.fullmatch(r"剩余[1-9]次", w.t) for w in page.texts)
                             and any(920 <= w.x <= 1080 and 675 <= w.y <= 708
                                     and ("相邻8格" in w.t or "任意非作战" in w.t)
                                     for w in page.texts)))):
                return scroll_action(page, "move_panel_overlap")
            return a
    (x1, y1), (x2, y2), verb = T.SWIPES[name]
    return Action(kind=ActKind.SCROLL, label=f"滑动 {name}", target=name, script=f"{verb} {x1},{y1} {x2},{y2}; ready 2",
                  safety=Safety.OK)


def act(action: Action, reason: str, cites: list[str], **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.ACT, action=action, reason=reason, cites=list(dict.fromkeys(cites)),
                    policy=POLICY, **kw)


def wait(reason: str, cites: list[str], n: int = 2, **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.WAIT, action=wait_action(n), reason=reason, cites=cites, policy=POLICY, **kw)


def stop(question: str, reason: str, cites: list[str], **kw: Any) -> Decision:
    return Decision(kind=DecisionKind.STOP, question=question, reason=reason, cites=list(dict.fromkeys(cites)),
                    policy=POLICY, **kw)


def _merge(d: Decision, memo: dict, clear: bool = False) -> Decision:
    if memo:
        m = dict(memo)
        m.update(d.memo or {})
        d.memo = m
    if clear and d.pending is None:
        d.clear_pending = True
    return d


def canon_item(name: str) -> str:
    n = (name or "").strip()
    n = T.MOVE_ITEM_ALIASES.get(n, n)
    n = n.strip("“”\"「」")
    return n


# ----------------------------------------------------------------------------------------------------------
# vars for map rules
# ----------------------------------------------------------------------------------------------------------
def cur_floor(ctx: T.Ctx, page: Optional[Page] = None) -> Optional[int]:
    if page is not None and page.hud is not None and page.hud.floor is not None:
        return page.hud.floor
    return ctx.state.floor


def floor_mem(ctx: T.Ctx, floor: Optional[int]) -> Optional[FloorMemory]:
    if floor is None:
        return None
    return ctx.state.floors.get(str(floor))


def ambiguous_movers(ctx):
    """One visible durability can't identify two copies on different panel pages."""
    if not getattr(ctx, "llm_active", False):
        return set()
    known, unknown = set(), set()
    for p in ctx.state.parts or []:
        name = canon_item(p.name)
        if name in T.MOVE_ITEMS:
            (unknown if p.uses_left is None else known).add(name)
    return known & unknown


def partial_movers(ctx):
    """A verified single-use pack is spendable even when its twin is clipped."""
    if not getattr(ctx, "llm_active", False):
        return {}
    uses = [p.uses_left for p in ctx.state.parts or [] if canon_item(p.name) == JETPACK]
    if len(uses) == 2 and None in uses and any(type(u) is int and u == 1 for u in uses):
        return {JETPACK: 1}
    return {}


def carried_items(ctx: T.Ctx) -> list[tuple[str, int]]:
    out = []
    excluded = ambiguous_movers(ctx) - partial_movers(ctx).keys()
    for p in ctx.state.parts or []:
        n = canon_item(p.name)
        spec = T.MOVE_ITEMS.get(n)
        if spec is None or n in excluded:
            continue
        if n == JETPACK and getattr(ctx, "llm_active", False) and p.uses_left != 1:
            continue  # Never assign a fresh pack's capacity to the unread copy.
        uses = p.uses_left if p.uses_left is not None else (0 if getattr(ctx,'require_known_uses',False) else spec.uses)
        if uses and uses > 0:
            out.append((n, int(uses)))
    return out


def natural_value_total(ctx: T.Ctx) -> Optional[int]:
    """自然物估价合计 (shop page 'valuation' var if read, else Σ held natural parts' value); None = unknown."""
    try:
        from bfpilot import policy_loot as L
        v = L.var(ctx, "valuation")
        if v is not None:
            return int(v)
        vals = [p.value for p in ctx.state.parts if L.item_category(p.name, ctx) == "natural"]
        if any(x is None for x in vals):
            return None
        return int(sum(vals))
    except Exception:                                   # noqa: BLE001
        return None


def map_vars(ctx: T.Ctx, g: Optional[FloorGraph] = None, page: Optional[Page] = None) -> dict[str, Any]:
    v = pe.rule_vars(ctx)
    if v.get("has_e2_carry") is None:
        # run 24 F2 (2026-11-13): the plan valued 远北猎场(紧急版) 「has('望') or has_e2_carry」 with the var unknown,
        # its panel check said 跳 → STOP.  Known for both now (精二 主C; 文明开化 also counts 机械师)
        ec = pe._e2_carry(ctx) if hasattr(pe, "_e2_carry") else None
        if ec is not None:
            v["has_e2_carry"] = bool(ec)
    floor = cur_floor(ctx, page)
    if floor is not None:
        v["floor"] = floor
    hud = page.hud if page is not None else None
    if hud is not None:
        if hud.ap is not None:
            v["ap"] = hud.ap
        if hud.ingots is not None:
            v["cash"] = hud.ingots
    mem = floor_mem(ctx, floor)
    v.setdefault("battles_done", mem.battles_done if mem is not None else 0)
    if v.get("battles_done") is None:
        v["battles_done"] = mem.battles_done if mem is not None else 0
    items = carried_items(ctx)
    legs = sum(1 for n, u in items if u >= 2 and T.MOVE_ITEMS[n].pattern in ("chebyshev", "manhattan", "cross", "line"))
    if v.get("legs") is None:
        v["legs"] = legs
    if v.get("relic_count_low") is None:
        _rc = (ctx.state.flags or {}).get("relic_count_hud")         # LRG #38: the game's count wins over our list
        v["relic_count_low"] = (_rc if isinstance(_rc, int) else len(ctx.state.relics or [])) < 6   # [推断] 低藏局
    if g is not None:
        if floor == 3 and ctx.config.battle_mode == "user":
            v["_battle_before_encounter"] = _battle_before_encounter(g)
        if v.get("count_secrets") is None:
            v["count_secrets"] = sum(1 for n in g.nodes.values() if n.kind == K.UNKNOWN_SECRET)
        if v.get("unknown_secrets_left") is None:
            v["unknown_secrets_left"] = v["count_secrets"]
        if v.get("_seen_counts") is None:
            v["_seen_counts"] = seen_kind_counts(g)          # node_steps.counts (AU-135) for unknown_prior
    if v.get("can_still_reach_exit") is None:
        v["can_still_reach_exit"] = True       # the planner itself enforces reaching an exit
    from bfpilot import policy_ops
    v["boss_power_gap"] = policy_ops.boss_power_gap(ctx, v)
    if v["boss_power_gap"]:
        v["power_short"] = True
        v["boss_promotion_targets"] = policy_ops.promotion_carries(ctx, v)
    if v.get("forward_step_useful") is None or (v["boss_power_gap"] and floor in (1, 2)):
        mi, me, mc = v.get("mech_in_team"), v.get("mech_e2"), v.get("main_c_e2")
        useful = bool((mi and not me) or (mc is False)
                      or (v.get("target_ending") == "III" and not v.get("has_beacon")))
        fs_opt = None
        try:
            # VOD-XL2-FS-01 (血狼 BV1y2xh6aEHY 0:45:00–0:52:00 二层没有值得派的人就不去先行一步): the node is worth a
            # visit only when the user's send order (policy_ops.forward_step_option: 机械师 > 有主C时其他精一六星 > 主C …
            # > 五星 / 四星; a temporary 机械师 never counts) sends someone — 「休息」 alone is not a reason to go
            from bfpilot import policy_ops
            fs_opt, target, *_ = policy_ops.forward_step_option(ctx)
            v["forward_promotes_carry"] = bool(target and target in v.get("boss_promotion_targets", ()))
        except Exception:                          # noqa: BLE001 - the old estimate stays when E's table fails
            fs_opt = None
        if fs_opt is not None:
            useful = pe.norm(fs_opt) != pe.norm("休息")
        if not useful and fs_opt is None:
            # R-N-01 ④ 「有精一六星 → 派他精二」 is only in E's rule table: ask it (the allowed cross-policy call;
            # run 5 floor 4 sent 赤刃明霄陈, M-09 had valued the node 20).  Integration fix 2026-11-10.
            try:
                from bfpilot import policy_ops
                opt = policy_ops.forward_step_option(ctx)[0]
                useful = bool(opt) and pe.norm(opt) != pe.norm("休息")
            except Exception:
                pass
        if v.get("forward_step_useful") is None:
            v["forward_step_useful"] = useful
    # user 2026-11-11 no wasted nodes: only THIS floor's fog (flags.wonderland_fog_floor); the old floor-less flag
    # leaked a previous floor's 红雾 into M-16 and zeroed the next floor's 误入奇境
    fl_ = ctx.state.flags or {}
    if v.get("wonderland_fog") is not None and v.get("wonderland_fog") == fl_.get("wonderland_fog") \
            and (floor is None or fl_.get("wonderland_fog_floor") != floor):
        v["wonderland_fog"] = None                     # rule_vars copied the floor-less flag
    v.setdefault("wonderland_fog", None)
    if v.get("loss_gain_has_trade") is None:
        # no wasted nodes: 失与得 with nothing to swap; user 2026-11-13 16:50 default = collectibles only (no parts)
        v["loss_gain_has_trade"] = bool(loss_gain_goods(ctx, v)) if loss_gain_parts_ok(ctx) \
            else bool(loss_gain_relic_order(ctx, v))
    if v.get("shops_unvisited") is None:
        v["shops_unvisited"] = shops_unvisited(ctx, floor, g)      # VOD-XL2-LG-01 (node_value M-XL2-LG-*)
    if v.get("hammer_goal") is None:
        v["hammer_goal"] = hammer_goal(ctx, v, g)[0]
    if v.get("wonderland_threshold_ok") is None:
        # user 2026-11-14 22:0x (via the battle-plan session, verbatim): 「生命 >7； 这个不需要，交完祭品后还剩至少 3 次全向
        # 移动。理由是"树洞里打输 = 整局结束"。这个也不需要」 → the ≥3-moves threshold is off (M-16 keeps the fog rule)
        v["wonderland_threshold_ok"] = True if USER_PORTAL_RELAX_ON else omni_moves(ctx) >= int(
            pe.pd_get(ctx.pd, "thresholds.wonderland_min_omni_moves_after_sacrifice", 3) or 3) + 1
    if v.get("dist_exit") is None:
        de = dist_to_exit(ctx, floor, g)                # BUG-YY-06: 金色凝滞 「+2行动力」 if ap - dist_exit <= 2
        if de is not None:
            v["dist_exit"] = de
    _route_node_vars(v, ctx, floor, g)
    _baihui_vars(v, ctx, g)
    _profile_vars(v, ctx, floor, g, page)
    return v


HIGH_VALUE_F2_KINDS = (K.SECRET_SHOP, K.SETTLEMENT, K.FORWARD_STEP)


def dist_to_exit(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph] = None) -> Optional[int]:
    """BUG-YY-06 (余余银 BV1npW16tEU5 58:47 金色凝滞 at floor 4's first step, AP 7 → 「抚摸静止的小动物」 +2): the variable
    `dist_exit` (policy_data vars: 「min AP to chosen exit (尽头/小径/boss) from current node」) of the 安全的角落 row
    「+2行动力 if ap - dist_exit <= 2」 was never computed → that row was always skipped (缺 dist_exit) and the corner fell
    back to 坐下休息.  Steps (1 AP each) from the player's cell to the nearest known exit: the map graph when given (plain
    BFS through any cell), else the floor memory's edges; a floor without edges uses the column distance (a lower
    bound: never makes the AP look tighter than it is).  None = no player cell / no exit known."""
    exits_kinds = set(EXIT_KINDS)
    if g is not None:
        ex = [c for c, gn in g.nodes.items() if gn.kind in exits_kinds and c != g.player]
        if ex:
            try:
                steps = _route().unrestricted_steps(g, g.player)
            except Exception:                           # noqa: BLE001 - a helper var never breaks the route
                steps = {}
            ds = [steps[c] for c in ex if c in steps]
            if ds:
                return int(min(ds))
    fm = floor_mem(ctx, floor)
    if fm is None or fm.player_cell is None:
        return None
    here = tuple(fm.player_cell)
    exits = {tuple(c) for c in fm.exit_cells or []}
    exits |= {tuple(m.cell) for m in (fm.nodes or {}).values() if m.kind in exits_kinds}
    exits.discard(here)
    if not exits:
        return None
    adj: dict = {}
    for a, b in fm.edges or []:
        a, b = tuple(a), tuple(b)
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    if adj.get(here):
        seen, frontier, d = {here}, [here], 0
        while frontier:
            d += 1
            nxt = []
            for c in frontier:
                for nb in adj.get(c, ()):
                    if nb in seen:
                        continue
                    if nb in exits:
                        return d
                    seen.add(nb)
                    nxt.append(nb)
            frontier = nxt
    return int(min(abs(c[0] - here[0]) for c in exits)) or 1


def _baihui_vars(v: dict, ctx: T.Ctx, g: Optional[FloorGraph]) -> None:
    """柏喙攻略组 series (policy_overlays/45_baihui_series.json, 2026-11-11): vars M-BH-01..03 name.  Flags / ctx.vars
    win (only None is filled).
    natural_value_total — sum of the KNOWN 估价 of held 自然物 (unknown ones count 0 → a lower bound, so the
      「自然物总价值 >60 → 走诡意行商卖货」 row only fires when we know; BV1PTGc6rEUS 3:42).
    unknown_nodes_count — unvisited 未知的诡秘 + 未知的凶戾 on this floor's graph (「大量诡秘或凶戾的预感」 3:07).
    high_value_node_seen — a 秘境行商 / 据点 / 先行一步 is revealed on this floor (「高价值节点不明显」 is its negation)."""
    def sd(k: str, val: Any) -> None:
        if v.get(k) is None:
            v[k] = val
    try:
        from bfpilot import policy_loot as _L          # lazy: policy_loot imports policy_nodes helpers
        tot = 0
        for p in ctx.state.parts or []:
            cat = {"自然物": "natural"}.get(p.category) or _L.item_category(p.name, ctx)
            if cat == "natural" and isinstance(p.value, int):
                tot += p.value
        sd("natural_value_total", tot)
    except Exception:                                  # noqa: BLE001 - a broken table never stops a step
        pass
    if g is None:
        return
    sd("unknown_nodes_count", sum(1 for gn in g.nodes.values() if not gn.visited
                                  and gn.kind in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS)))
    sd("high_value_node_seen", any(gn.kind in HIGH_VALUE_F2_KINDS for gn in g.nodes.values()))


def _route_node_vars(v: dict, ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph]) -> None:
    """route_nodes integration (2026-11-11): vars the node_value modifiers / battle_fight_skip conds named but nothing
    computed (M-23, M-26, M-RN-xx, 焦土之家 / 黑色逆流 / 诞生礼 / 暴力押运 / 丛林法则).  Flags and ctx.vars win."""
    st = ctx.state
    fl = st.flags or {}

    def sd(k: str, val: Any) -> None:
        if v.get(k) is None:
            v[k] = val
    # M-23 (柏喙 BV1PTGc6rEUS 2:45): a 秘境行商 entered on floor 1
    seen1 = False
    mem1 = floor_mem(ctx, 1)
    if mem1 is not None:
        seen1 = any(m.visited and m.kind == K.SECRET_SHOP for m in mem1.nodes.values())
    if not seen1 and floor == 1 and g is not None:
        seen1 = any(gn.visited and gn.kind == K.SECRET_SHOP for gn in g.nodes.values())
    sd("visited_secret_merchant_floor1", seen1)
    sd("omni_moves", omni_moves(ctx))
    sd("command_level", getattr(st, "command_level", None))
    sd("sun_pact_done", bool(st.flags.get("sun_pact_done")))                       # MB2-152 (多边全攻略)
    sd("natural_value_total", natural_value_total(ctx))                             # MB2-121 / 四层穷富分支
    # user 2026-11-13 run 22 F4 （手动操作偏好） (M-USER-EM-02)
    # _triage G1: cells a 兽头 resident stood on this floor (residents never stand on shops / 狭路 / exits)
    if g is not None and floor is not None:
        key = f"resident_trail_f{floor}"
        trail = set(st.flags.get(key) or [])
        now = {T.cell_key(c) for c, gn in g.nodes.items() if gn.badge == "兽头"}
        if now - trail:
            trail |= now
            st.flags[key] = sorted(trail)
        v["_resident_trail"] = trail
    _o = _ops()
    sd("has_e2_six_star", any(o.promoted and _o is not None and _o.rarity(ctx, o.name) == 6
                              for o in st.squad or [] if not o.hired))
    life = v.get("life")
    sd("life_not_low", isinstance(life, (int, float))
       and life >= (1 if pe.USER_LIFE_ALL_OFF_ON else 8))                          # 04§3.6 黑色逆流; GR-LIFE-ALL
    sd("has_strong_single_target", _e2_named(ctx, ("维什戴尔", "提丰")))           # 04§3.6 [维什戴尔/提丰级]
    # 05§3.4 丛林法则: the concept only fires on an ITEM entry (05§0.2 不想上班456; 道爷 P32 白魔鸟+2 黎博利 = +140%).
    # The route never item-enters an ordinary fight by default (no_item_into, 金乌 / C-RN-16), so the relic only
    # counts once the user opted in (flags.concept_item_entry_ok) and a move item is in hand (route_nodes chunk 5).
    sd("attack_speed_relic", any(pe.holds(st, c) for c in ATTACK_SPEED_CONCEPTS) and concept_item_entry(ctx))
    members = team_members(ctx)
    _derived_roster_vars(v, ctx, members)                                          # route_nodes chunk 5
    v["anti_stealth_ok"] = v.get("anti_stealth") is True          # flag, or rule_vars' thresholds.anti_stealth_ops
    ops = _ops()
    if members and ops is not None and hasattr(ops, "class_of"):
        try:
            classes = [ops.class_of(ctx, o.name) for o in members]
            sd("vanguards", sum(1 for c in classes if c == "先锋"))                 # 05§2.4 诞生礼 (lower bound)
            sd("heavy_count", sum(1 for c in classes if c == "重装"))               # 05§2.5 暴力押运 (lower bound)
            sd("medic_at_start", any(c == "医疗" for c in classes))                 # 04§1.1 猎犬病原 紧急版
            sd("ranged_dps_count", sum(1 for c in classes if c in ("狙击", "术师")))  # 道爷 P52 痛苦将息 (高台输出)
            # route_nodes chunk 5: 重装 = block 3 (lower bound; a block-3 guard is not counted), 近卫 / 重装 = melee
            sd("block3_count", sum(1 for c in classes if c == "重装"))              # 暴力押运 / 预算否决 (has_block3)
            sd("has_block3", v.get("block3_count", 0) >= 1)
            sd("melee_blockers", sum(1 for c in classes if c in ("近卫", "重装")))  # 趁火打劫 (道爷 P18)
            arts = _derived_list(ctx, "arts_dps_ops")
            sd("has_arts_dps", any(c == "术师" for c in classes)
               or any(_base(o.name) in arts for o in members))                     # 虫虫游戏厅 (道爷 P10)
            carry = _derived_list(ctx, "arts_carry_ops")
            sd("arts_true_dps_carry", any(_base(o.name) in carry for o in members)
               or any(o.promoted and c == "术师" for o, c in zip(members, classes)))   # 丛林法则 (05§3.4)
        except Exception:                      # noqa: BLE001
            pass
    # 沃土 floor (里雪 BV1CrYB6eEt5 2:07): flags.fertile_soil_floor = the floor 呼吸的红苔 made fertile (events area)
    sd("fertile_soil_this_floor", floor is not None and fl.get("fertile_soil_floor") == floor)
    # route_nodes chunk 3 (2026-11-11)
    sd("legend_gang_seen_run", fl.get(f"seen_event_{LEGEND_GANG_TITLE}") is not None)   # M-RN-22 (Benren 六层)
    sd("dance_seen_run", fl.get(f"seen_event_{pe.DANCE_TITLE}") is not None)           # M-RN-22
    sd("duck_done", bool(fl.get("duck_done")) or _duck_fought(ctx))                   # M-RN-23 (昀屿 鸭本)
    sd("explorer_revived", bool(fl.get("explorer_revived")))                           # M-RN-26 (阿泽: 只复活一次)
    # M-RN-33; 2026-11-11 wiring C-EV-05: only while 复原文明 is still a wanted weakener (endings.III.weakeners_priority)
    sd("civ_ember_hidden_this_floor", floor is not None and bool(fl.get(f"civ_ember_hidden_f{floor}"))
       and pe.weakener_wanted(ctx, "复原文明"))
    code, guess = template_code(ctx, floor)
    sd("map_template_code", code)                                                       # RN-R24 (黑蓑 基底)
    sd("map_template_guess", guess)
    sd("thin_floor1", thin_floor1(ctx, g if floor == 1 else None))                     # exits [0].if (C-RN-20)
    v["_visited_types"] = visited_policy_keys(ctx, g)                                   # M-RN-28 (翎樱 地质)
    if g is None:
        # run 23 F3 (2026-11-13): the hop check calls map_vars(ctx, None, page) — without this the 焦土之家 rule
        # 「not planning_dance_this_floor」 was 未知 → 跳 → the planned fight was refused at its own panel (STOP).
        # Same answer as the graph branch below, from the flag or this floor's memory
        if v.get("planning_dance_this_floor") is None:
            pf = fl.get(f"plan_dance_f{floor}")
            if isinstance(pf, bool):
                v["planning_dance_this_floor"] = pf
            else:
                fm = floor_mem(ctx, floor)
                dance = fm is not None and any(not m.visited and m.detail is not None and m.kind == K.ENCOUNTER
                                               and pe.norm(m.detail.name) == pe.norm(pe.DANCE_TITLE)
                                               for m in fm.nodes.values())
                v["planning_dance_this_floor"] = bool(dance and isinstance(life, (int, float))
                                                  and life >= (2 if pe.USER_LIFE_ALL_OFF_ON else 13))   # GR-LIFE-ALL
        return
    sd("visited_shop_this_floor", any(gn.visited and gn.kind in SHOP_KINDS for gn in g.nodes.values()))   # M-RN-18
    res_cells = [c for c, gn in g.nodes.items() if gn.badge == "兽头" and not gn.visited]
    sd("resident_on_lookout", any(g.nodes[c].kind == K.LOOKOUT or FRUIT_BADGE in _node_text(g.nodes[c])
                                  for c in res_cells))                             # RN-R11 (真人不露相)
    # 2026-11-11 wiring C-EV-05: only the weakener sources still wanted (endings.III.weakeners_priority = [无效验尸])
    _wk = {"泪之聚落": "倾囊资助", "回滚文明": "复原文明"}
    wnames = [n for n in WEAKENER_NODE_NAMES if pe.weakener_wanted(ctx, _wk.get(n, "无效验尸"))]
    sd("weakener_node_occupied", bool(fl.get(f"weakener_occupied_f{floor}")) or any(
        any(n in _node_text(g.nodes[c]) for n in wnames) for c in res_cells))   # M-RN-14
    # 昀屿 BV1VpMB6nEp2 / 黑蓑 BV1VqKF6zEJa: beating the resident removes the node it stands on → a resident on a
    # node we want to keep (削弱节点 / 失与得 / 藏果地) is not fought (M-RN-27): wait or take the 据点 first
    v["_keep_resident_cells"] = {c for c in res_cells if any(w in _node_text(g.nodes[c]) for w in KEEP_NODE_WORDS)}
    sd("bagua_remnant_entry", bagua_remnant_entry(ctx, floor, g, v))                  # RN-R33 (阿泽40K)
    sd("wonderland_on_map", any(gn.kind == K.WONDERLAND and not gn.visited for gn in g.nodes.values()))   # RN-R17
    v["_likely_settlement"] = likely_settlement_cells(ctx, floor, g)[0]
    if floor == 1:
        exits = [c for c, gn in g.nodes.items() if gn.kind in (K.DEAD_END, K.PATH_EXIT, K.EXIT_UNSEEN)]
        v["_near_exit_cells"] = {n for c in exits for n in g.adj.get(c, ())}
    seen = v.get("_seen_counts") or seen_kind_counts(g)
    sd("wish_seen_count", int(seen.get("wish", 0) or 0))                          # M-RN-02 (凉笙)
    fm = floor_mem(ctx, floor)
    arrived = {m.cell for m in fm.nodes.values() if m.visited and encounter_slot(m)} if fm else set()
    encounter_cells = {c for c, gn in g.nodes.items() if encounter_slot(gn)}
    v["_encounter_slot_cells"] = encounter_cells | arrived
    sd("encounters_visited_this_floor", len(arrived | {c for c in encounter_cells if g.nodes[c].visited}))
    # route_nodes chunk 4: 十字路口 (awsdf9 BV1nHYc6XEFF P3 4.1「视野 = 行动力」) — unknown 诡秘 next to each cell
    sd("secret_merchant_seen_this_floor", bool(seen.get("secret_merchant")))
    v["_hidden_nb"] = {c: sum(1 for n in g.adj.get(c, ()) if n in g.nodes and not g.nodes[n].visited
                              and g.nodes[n].kind == K.UNKNOWN_SECRET) for c in g.nodes}
    if GR_SHOP_SEARCH_ON:
        # 2026-11-15 GUIDE-RECHECK GR-SHOP-SEARCH: cells next to a 诡意行商 (C01-49 「四层起…黄店在绿店旁边」) and the
        # only unlit 诡秘 left once every 羽瞰点 of the floor is used (C01-59 「照亮后唯一没亮的多半是黄店」) → shop_weights
        v["_next_to_strange"] = {n for c, gn in g.nodes.items() if gn.kind == K.STRANGE_SHOP
                                 for n in g.adj.get(c, ())}
        looks = [gn for gn in g.nodes.values() if gn.kind == K.LOOKOUT]
        unlit = [c for c, gn in g.nodes.items() if gn.kind == K.UNKNOWN_SECRET and not gn.visited]
        v["_last_unlit_secret"] = unlit[0] if (looks and all(gn.visited for gn in looks) and len(unlit) == 1) \
            else None
    # route_nodes chunk 5: 羽瞰点 reveal (round2_机制数值 §D-5 里雪生成: 未进入曼哈顿 1–2, 进入后 1–3) — fog cells it
    # would light up when stepped on (lookout_bonus)
    rad = lookout_radius(ctx)
    if rad:
        unseen = [c for c, gn in g.nodes.items() if gn.kind in (K.UNSEEN, K.EXIT_UNSEEN, K.BOSS_UNSEEN)]
        v["_lookout_unseen"] = {c: sum(1 for u in unseen if 0 < abs(u[0] - c[0]) + abs(u[1] - c[1]) <= rad[1])
                                for c, gn in g.nodes.items() if gn.kind == K.LOOKOUT and not gn.visited}
    # 焦土之家 (04§3.5): skip only when this floor's dance (被歌颂的影子, 15 life) is planned
    if v.get("planning_dance_this_floor") is None:
        pf = fl.get(f"plan_dance_f{floor}")
        if isinstance(pf, bool):
            v["planning_dance_this_floor"] = pf
        else:
            dance = any(not gn.visited and gn.kind == K.ENCOUNTER and gn.detail is not None
                        and pe.norm(gn.detail.name) == pe.norm(pe.DANCE_TITLE) for gn in g.nodes.values())
            v["planning_dance_this_floor"] = bool(dance and isinstance(life, (int, float))
                                                  and life >= (2 if pe.USER_LIFE_ALL_OFF_ON else 13))   # GR-LIFE-ALL
    # 无效验尸 (手册01§5.3 Benren/芜香芋; 重生之冰: 持信标在四层 → 最后一个没揭开的未知的凶戾就是它)
    ominous = [c for c, gn in g.nodes.items() if not gn.visited and gn.kind == K.UNKNOWN_OMINOUS]
    named = any(AUTOPSY_NAME in _node_text(gn) for gn in g.nodes.values())
    cand = ominous[0] if (floor == 4 and v.get("has_beacon") and len(ominous) == 1 and not named) else None
    v["_autopsy_cell"] = cand
    sd("autopsy_located", bool(fl.get(f"autopsy_located_f{floor}")) or named or cand is not None)
    # 六层 (三结局) boss 四周固定 (route_hints.floor6_III_fixed, 手册01§2.3)
    if floor == 6 and v.get("target_ending") == "III":
        v["_f6_boss_adj"] = {n for c, gn in g.nodes.items() if gn.kind in (K.BOSS, K.BOSS_UNSEEN)
                             for n in g.adj.get(c, ())}
    # M-26 (白樱 BV1GdKk64Eo9): floor 2, no 秘境行商 seen yet → a battle next to ≥2 unknown 诡秘 is worth one fight
    if floor == 2 and not any(gn.kind == K.SECRET_SHOP for gn in g.nodes.values()):
        cells = set()
        for c, gn in g.nodes.items():
            if gn.visited or gn.kind != K.BATTLE:
                continue
            unk = [n for n in g.adj.get(c, ()) if n in g.nodes and not g.nodes[n].visited
                   and g.nodes[n].kind == K.UNKNOWN_SECRET]
            if len(unk) >= 2:
                cells.add(c)
        v["_view_battle_cells"] = cells


def _base(name: str) -> str:
    """Normalised operator name without the 「(特限)」-style suffix (same rule as policy_common.has)."""
    return pe.norm(name or "").split("(")[0]


def _derived_list(ctx: T.Ctx, key: str) -> set:
    lst = pe.pd_get(ctx.pd, f"route_hints.derived_vars.{key}", None)
    if not isinstance(lst, list):
        lst = DERIVED_VARS_DEFAULT.get(key, [])
    return {_base(n) for n in lst if isinstance(n, str)}


def _derived_roster_vars(v: dict, ctx: T.Ctx, members: list) -> None:
    """route_nodes chunk 5: cond vars the battle_fight_skip / battle_emergency_variant / safe_corner rows name but
    nothing computed (pe.cond → unknown → 'skip').  Flags / ctx.vars win (only None is filled).  The roster lists
    are lower bounds (route_hints.derived_vars): a missing op only keeps the old conservative verdict."""
    st = ctx.state

    def sd(k: str, val: Any) -> None:
        if v.get(k) is None:
            v[k] = val
    # anti_stealth itself comes from policy_events.rule_vars (thresholds.anti_stealth_ops, DB-checked 精二凛御银灰 /
    # 银灰 / 伊内丝, C-EV-17) — not derived again here (C-RN-59)
    if members:
        regen = _derived_list(ctx, "cost_regen_ops")
        sd("cost_regen_count", sum(1 for o in members if _base(o.name) in regen))   # 刺生灾害 紧急 (金乌 BV1sFJd6JEXt)
    # a hired (应急雇佣) E2 机械师 fights this one battle (金乌 BV1S8Jd6ZEyq P78 / BV1L3hG6GEkA)
    sd("mech_e2_incl_hired", any(o.promoted and _base(o.name) == _base("机械师") for o in st.squad or []))
    # 安全的角落「尝试发出求援信号」= 用存券招募, only with 生命游戏 血管 lit (bwiki §4 血管; guides summary §4)
    sd("stored_tickets_count", len(getattr(st, "stored_tickets", None) or []))
    sd("concept_item_entry_ok", st.flags.get("concept_item_entry_ok") is True)      # RN-R44 / Q-RN-28 (C-RN-16)
    try:
        from bfpilot import profiles as PF
        sd("lifegame_vessel", PF.lifegame_has(st.flags, "血管"))
    except Exception:                          # noqa: BLE001
        pass


def concept_item_entry(ctx: T.Ctx) -> bool:
    """丛林法则 / 贫瘠行军 (route_hints.item_entry_battles): the user allowed spending the 攻速概念体 on an item entry
    (flags.concept_item_entry_ok, C-RN-16) and a non-random move item is in hand."""
    if ctx.state.flags.get("concept_item_entry_ok") is not True:
        return False
    return any(T.MOVE_ITEMS[n].pattern != "random" for n, _u in carried_items(ctx))


def _duck_fought(ctx: T.Ctx) -> bool:
    """昀屿 BV1RPum67Efg 1:39:50: the floor-5 鸭本 (紧急鸭爵 / 合伙人会议) was fought → 六层不期收益低 (M-RN-23)."""
    mem = floor_mem(ctx, 5)
    if mem is None:
        return False
    for m in mem.nodes.values():
        name = pe.norm((m.detail.name if m.detail is not None else "") or "")
        if m.visited and name and any(w in name for w in DUCK_STAGE_WORDS):
            return True
    return False


def template_code(ctx: T.Ctx, floor: Optional[int]) -> tuple[Optional[str], Optional[str]]:
    """arkrog 基底 code ('1a', '4j') of this floor (黑蓑 BV1J5MQ6PEQF 核心结论 8): (confirmed, guess).
    confirmed = flags.map_template_f<n> (user); guess = FloorMemory.template 「floor-N-KK」 mapped to N + KK-th letter
    [推断: MAA 版型序号 = arkrog 字母序, 未核对 Q-RN-15] — the guess only feeds a reminder that says so."""
    if floor is None:
        return None, None
    f = ctx.state.flags.get(f"map_template_f{floor}")
    code = f.strip().lower() if isinstance(f, str) and f.strip() else ""     # "" = known absent (not unknown)
    guess = ""
    mem = floor_mem(ctx, floor)
    m = _MAA_TEMPLATE_RE.search((mem.template or "") if mem is not None else "")
    if m and int(m.group(1)) == floor and 1 <= int(m.group(2)) <= 26:
        guess = f"{floor}{chr(96 + int(m.group(2)))}"
    return code, guess


def thin_floor1(ctx: T.Ctx, g: Optional[FloorGraph]) -> Optional[bool]:
    """一层瘦图 (exits.dead_end_options_order[0].timing「2 作战 + 1 不期 + 1 店」): floor 1 has ≤4 content nodes (not
    start / 空地 / 林间空地 / 羽瞰点 / exits).  None while floor 1 is unmapped or still has unseen cells at ≤4."""
    if g is not None:
        kinds = [gn.kind for c, gn in g.nodes.items() if c != g.player]
    else:
        mem = floor_mem(ctx, 1)
        kinds = [m.kind for m in mem.nodes.values()] if mem is not None else []
    if not kinds:
        return None
    content = [k for k in kinds if k not in GHOST_MAP_IDLE_KINDS and k not in EXIT_KINDS and k != K.PLAYER]
    if len(content) > THIN_FLOOR1_MAX_CONTENT:
        return False
    if any(k in (K.UNSEEN, K.UNREAD) for k in kinds):
        return None
    return True


def visited_policy_keys(ctx: T.Ctx, g: Optional[FloorGraph]) -> set:
    """Policy keys of every node visited this run (all FloorMemory + this graph): 地质调查 「走没走过的类型叠笔记」."""
    out: set = set()
    for mem in (ctx.state.floors or {}).values():
        for m in (getattr(mem, "nodes", None) or {}).values():
            info = T.KIND_INFO.get(m.kind)
            if m.visited and info is not None and info.policy_key:
                out.add(info.policy_key)
    for gn in (g.nodes.values() if g is not None else ()):
        info = T.KIND_INFO.get(gn.kind)
        if gn.visited and info is not None and info.policy_key:
            out.add(info.policy_key)
    return out


def bagua_remnant_entry(ctx: T.Ctx, floor: Optional[int], g: FloorGraph, v: dict) -> bool:
    """阿泽40K BV1cd4A62EGv: 结局Ⅳ、祭日之契还没拿、持小八界、本层剩下的未知诡秘全在熄日余径 → 小八界 = 0 行动力定向飞进
    余径.  Only a reminder (RN-R33): route.py never plans the random 小八界 (R-F-52, Q-RN-14)."""
    st = ctx.state
    if v.get("target_ending") != "IV" or st.flags.get("sun_pact_done") or pe.holds(st, SUN_PACT_RELIC):
        return False
    if not pe.holds(st, "小八界"):
        return False
    rem = remnant_cells(ctx, floor, g)
    unk = [c for c, gn in g.nodes.items() if gn.kind == K.UNKNOWN_SECRET and not gn.visited]
    return bool(rem) and bool(unk) and all(c in rem for c in unk)


def lookout_reveal(ctx: T.Ctx) -> Optional[tuple[int, int]]:
    """ap_sources 羽瞰点 reveal_radius (白樱 BV1GdKk64Eo9 评论区, verified:false): (起始, 走过后) cells by difficulty."""
    diff = ctx.state.difficulty if ctx.state.difficulty is not None else (ctx.vars or {}).get("difficulty")
    if not isinstance(diff, int):
        return None
    for ent in pe.pd_get(ctx.pd, "ap_sources", []) or []:
        rr = ent.get("reveal_radius") if isinstance(ent, dict) else None
        if isinstance(rr, dict):
            val = rr.get("N3+" if diff >= 3 else "N0-2")
            if isinstance(val, (list, tuple)) and len(val) == 2:
                return int(val[0]), int(val[1])
    return None


def safe_corner_useful(ctx: T.Ctx, v: dict) -> int:
    """重生之冰 BV1Fqtd6YE21 12:52: how many 安全的角落 options are useful to us now = the distinct
    special_nodes.safe_corner.pick2_rank options whose own `if` holds (unconditional rows do not count)."""
    names = set()
    for r in pe.pd_get(ctx.pd, "special_nodes.safe_corner.pick2_rank", []) or []:
        if isinstance(r, dict) and r.get("if") and r.get("option") not in names:
            ok, _miss = pe.cond(pe.user_life_pref_expr(r["if"]), ctx, v)          # GR-LIFE-PREFS
            if ok:
                names.add(r.get("option"))
    return len(names)


def _visited_settlement(ctx, floor, g):
    if any(n.kind == K.SETTLEMENT and n.visited for n in g.nodes.values()):
        return True
    mem = floor_mem(ctx, floor)
    return bool(mem and any(n.visited and n.detail and n.detail.is_settlement() for n in mem.nodes.values()))


def likely_settlement_cells(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph]) -> tuple[set, str]:
    """Where the 居民据点 probably is (route_hints.residents / likely_settlement):
    ① first look at a floor (nothing visited yet), ≥2 residents → the 未知的凶戾 within 5 steps of EVERY resident
      (里雪りあ BV14j3q6jELP 核心结论 6; only valid before the residents move → remembered in
      flags.likely_settlement_f<n> by plan_and_hop);
    ② floor 5: the leftmost fight node, when it is an unrevealed 凶戾 and nothing unseen lies further left
      (阿泽40K / 柏喙 BV1PTGc6rEUS, 单源 verified:false).
    Returns (cells, why); empty when the floor has no 据点 score, a 据点 is already revealed, or nothing narrows it."""
    if g is None or floor is None or _base_value(ctx.pd, floor, "settlement") is None:
        return set(), ""
    if any(gn.kind == K.SETTLEMENT for gn in g.nodes.values()) or _visited_settlement(ctx, floor, g):
        return set(), ""
    ominous = {c for c, gn in g.nodes.items() if gn.kind == K.UNKNOWN_OMINOUS and not gn.visited}
    if not ominous:
        return set(), ""
    flagged = _flag_cells(ctx, f"likely_settlement_f{floor}") & ominous
    if flagged:
        return flagged, "进层第一眼的居民位置推断(已记住)"
    residents = [c for c, gn in g.nodes.items() if gn.badge == "兽头" and not gn.visited]
    mem = floor_mem(ctx, floor)
    first_look = (mem is not None and mem.start_cell is not None and g.player == mem.start_cell
                  and not mem.visited_order and not any(gn.visited for c, gn in g.nodes.items() if c != g.player))
    if first_look and len(residents) >= 2:
        near = ominous.difference(residents)
        for rc in residents:
            dist = {rc: 0}
            q = deque([rc])
            while q:
                c = q.popleft()
                if dist[c] >= SETTLEMENT_RESIDENT_STEPS:
                    continue
                for n in g.adj.get(c, ()):
                    if n not in dist:
                        dist[n] = dist[c] + 1
                        q.append(n)
            near &= set(dist)
        if near and near != ominous:
            return near, f"离 {len(residents)} 个居民都 ≤{SETTLEMENT_RESIDENT_STEPS} 步的凶戾(里雪)"
    if floor == 5:
        fights = [(c, gn) for c, gn in g.nodes.items() if gn.kind in LEFTMOST_FIGHT_KINDS and not gn.visited
                  and gn.badge != "兽头"]
        if fights:
            left = min(c[0] for c, _ in fights)
            at = [(c, gn) for c, gn in fights if c[0] == left]
            hidden_left = any(gn.kind in (K.UNSEEN, K.UNREAD) and c[0] <= left for c, gn in g.nodes.items())
            if len(at) == 1 and at[0][1].kind == K.UNKNOWN_OMINOUS and not hidden_left:
                return {at[0][0]}, "五层最左边的作战节点 = 据点(阿泽40K/柏喙, 单源)"
    return set(), ""


def settlement_memo(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph]) -> dict:
    """Remember the first-look 据点 inference (the residents walk away afterwards)."""
    if floor is None or g is None or ctx.state.flags.get(f"likely_settlement_f{floor}"):
        return {}
    cells, why = likely_settlement_cells(ctx, floor, g)
    if cells and "居民" in why:
        return {f"flags.likely_settlement_f{floor}": sorted(T.cell_key(c) for c in cells)}
    return {}


# ----------------------------------------------------------------------------------------------------------
# v0.3: profile / team / 实托邦 / 余径 vars (CC-02)
# ----------------------------------------------------------------------------------------------------------
def _ops():
    try:
        from bfpilot import policy_ops
        return policy_ops
    except Exception:                          # noqa: BLE001 - optional cross-policy helpers
        return None


def squad_profile(ctx: T.Ctx) -> str:
    """'文明开化' | '多边贸易' | '通用' (overlay.activate_if of the three profile files)."""
    ops = _ops()
    if ops is not None and hasattr(ops, "squad_profile"):
        try:
            return ops.squad_profile(ctx)
        except Exception:                      # noqa: BLE001
            pass
    sq = pe.norm(ctx.state.squad_name)
    if CIV in sq:
        return CIV
    fin = ctx.state.flags.get("lifegame_fin", (ctx.vars or {}).get("lifegame_fin"))
    if MB in sq and fin:
        return MB
    return GENERIC


def team_members(ctx: T.Ctx) -> list:
    """Operators that can be deployed now: not 应急雇佣 (hired), not away on 先行一步."""
    return [o for o in ctx.state.squad or [] if not o.hired and not o.away]


def _is_six_star(ctx: T.Ctx, name: str) -> bool:
    ops = _ops()
    if ops is not None:
        try:
            return bool(ops.six_star_tier(ctx, ops.base_name(name)) or ops.rarity(ctx, ops.base_name(name)) == 6)
        except Exception:                      # noqa: BLE001
            pass
    return pe.norm(name) in {pe.norm(n) for n in CIV_E2_CARRIES}


def _e2_named(ctx: T.Ctx, names) -> bool:
    want = {pe.norm(n) for n in names}
    return any(o.promoted and pe.norm(o.name) in want for o in ctx.state.squad or []
               if not o.hired and not pe.temp_mechanic_entry(o))     # BUG-XL2-03: the temporary 机械师 is not owned


@dataclass
class UtopiaInfo:
    """实托邦 on this floor (CC-07).  present None = unknown (ark does not mark it yet: ARK_REQUESTS V03-1)."""
    present: Optional[bool] = None
    theme: Optional[str] = None
    source_cells: set = field(default_factory=set)
    stage: Optional[str] = None
    cleared: bool = False
    why: list = field(default_factory=list)
    phase: Optional[str] = None           # 初期 / 中期 / 晚期 from HUD / hint / panel 「修正"黑流地脉"（晚期）」 (chunk 6)
    range_cells: set = field(default_factory=set)   # nodes whose panel shows the 实托邦 modifier (受实托邦影响)
    walk_shield: bool = False             # a panel says 「途经受实托邦影响的节点时护盾 −1」
    policy: Optional[str] = None          # v10 UT-02: 方针 改良 / 修正 / 激进 / 增益 (None below N6)
    effect: Optional[str] = None          # v10 UT-11: the kind's effect text (HUD / ark utopia)
    range_derived: bool = False           # v10 UT-06: range_cells widened from the 理想源 (Manhattan 2 / 3)
    source_why: str = ""                  # v10 UT-07: how the 理想源 was found when not marked


def _node_text(gn: GNode) -> str:
    d = gn.detail
    return pe.norm(" ".join(x for x in (gn.label, gn.badge or "", d.label if d else "", d.kind_text if d else "",
                                        d.name if d else "", d.desc if d else "") if x))


def _flag_cells(ctx: T.Ctx, key: str) -> set:
    raw = ctx.state.flags.get(key)
    if raw is None:
        return set()
    items = raw if isinstance(raw, (list, tuple, set)) else [raw]
    out = set()
    for it in items:
        try:
            out.add(tuple(it) if isinstance(it, (list, tuple)) else T.key_cell(str(it)))
        except Exception:                      # noqa: BLE001
            continue
    return out


def _utopia_difficulty(ctx: T.Ctx) -> Optional[int]:
    d = ctx.state.difficulty if ctx.state.difficulty is not None else (ctx.vars or {}).get("difficulty")
    return d if isinstance(d, int) and not isinstance(d, bool) else None


def utopia_stage_for_difficulty(ctx: T.Ctx) -> Optional[str]:
    """v10 UT-08: the stage comes from the difficulty band (N2–5 初期, N6–11 中期, N12+ 晚期), not the floor."""
    d = _utopia_difficulty(ctx)
    if d is None:
        return None
    band = pe.pd_get(ctx.pd, "utopia.stage_by_difficulty", None)
    table = {int(k): v for k, v in band.items()} if isinstance(band, dict) and band else UTOPIA_STAGE_BY_DIFFICULTY
    out = None
    for lo in sorted(table):
        if d >= lo:
            out = table[lo]
    return T.norm_utopia_stage(out)


def parse_utopia_hint(hint: str) -> Optional[tuple]:
    """v10 UT-02: 「实托邦: 易碎同盟 中期 方针改良(路过扣锭)」 → (kind|None, stage|None, policy|None); 「种类未知」 → kind None.
    None when the hint does not name a 实托邦."""
    if "实托邦" not in (hint or ""):
        return None
    m = UTOPIA_HINT_RE.search(hint)
    if not m:
        return (None, None, None)
    kind = m.group(1).strip("“”\"")
    kind = kind if kind in UTOPIA_THEMES else None
    return kind, T.norm_utopia_stage(m.group(2)), m.group(3)


def utopia_info(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph] = None,
                view: Optional[MapView] = None, *, include_outline: bool = True) -> UtopiaInfo:
    """Sources, strongest first (v10 UT-02): user / HUD / `ark utopia` flags (flags.utopia_present_f<n> /
    utopia_type_f<n> / utopia_phase_f<n> / utopia_policy_f<n> / utopia_source_f<n> / utopia_cleared_f<n>), the view
    hint (「实托邦: 易碎同盟 中期 方针改良(…)」), node badge / label / panel text 「理想源」 / 「受实托邦影响」, theme flags
    flags.utopia_<theme> (cond utopia()).  A stored kind that is not a real kind (路过扣锭) never blocks a real one."""
    fl = ctx.state.flags
    u = UtopiaInfo()
    if floor is None:
        return u
    p = fl.get(f"utopia_present_f{floor}")
    if isinstance(p, bool):
        u.present = p
        u.why.append(f"flags.utopia_present_f{floor}={p}")
    legacy_policy = None
    t = fl.get(f"utopia_type_f{floor}")
    if isinstance(t, str) and t:
        if t in UTOPIA_THEMES:
            u.theme = t
        elif t in UTOPIA_LEGACY and UTOPIA_LEGACY[t][0] == "policy":
            legacy_policy = UTOPIA_LEGACY[t][1]
    if fl.get("utopia_路过扣锭") is True:
        legacy_policy = legacy_policy or "改良"
    hint = view.hint if view is not None and view.hint else ""      # raw: the hint parser needs the spaces
    hint_policy = None
    hp = parse_utopia_hint(hint)
    if hp is not None:
        if u.present is None:
            u.present = True
            u.why.append("画面提示有实托邦")
        if u.theme is None and hp[0]:
            u.theme = hp[0]
        if hp[1]:
            u.phase = hp[1]
        hint_policy = hp[2]
    if u.theme is None:
        u.theme = next((th for th in UTOPIA_THEMES if fl.get(f"utopia_{th}") is True
                        and fl.get(f"utopia_type_f{floor}") in (None, th) + tuple(UTOPIA_LEGACY)), None)
    u.source_cells |= _flag_cells(ctx, f"utopia_source_f{floor}")
    u.range_cells |= _flag_cells(ctx, f"utopia_range_f{floor}")
    panel_policy = None
    if g is not None:
        for c, gn in g.nodes.items():
            txt = _node_text(gn)
            # chunk 6 (金乌 P11): an affected node's panel says 「破坏区域内理想源节点后，将消除此实托邦的影响」 —
            # that sentence names the 理想源 but the node is not one
            if UTOPIA_MARK in UTOPIA_SOURCE_HINT_RE.sub("", txt):
                u.source_cells.add(c)
            affected = any(m in txt for m in UTOPIA_AFFECT_MARKS) or (
                "修正" in txt and any(th in txt for th in UTOPIA_THEMES))
            if affected:
                u.range_cells.add(c)
                m = UTOPIA_PHASE_RE.search(txt)
                if m and u.phase is None:
                    u.phase = T.norm_utopia_stage(m.group(1))
                if "途经" in txt:
                    if "护盾" in txt:
                        u.walk_shield = True
                    if panel_policy is None:
                        seg = txt[txt.index("途经"):]
                        panel_policy = next((pol for w, pol in UTOPIA_POLICY_PANEL if w in seg), None)
        mem = floor_mem(ctx, floor) if include_outline else None
        if mem and mem.utopia_outline and u.present is not False and not fl.get(f"utopia_cleared_f{floor}"):
            x, y, radius = mem.utopia_outline
            if (x, y) in g.nodes and (not u.source_cells or u.source_cells == {(x, y)}):
                u.source_cells.add((x, y))
                u.range_cells.update(c for c in g.nodes if abs(c[0]-x) + abs(c[1]-y) <= radius)
        u.source_cells = {c for c in u.source_cells if c in g.nodes}
        u.range_cells = {c for c in u.range_cells if c in g.nodes and c not in u.source_cells}
    # v10 UT-07: ark's scout guess / the only 紧急 inside a known range
    if g is not None and not u.source_cells:
        _utopia_source_guess(ctx, floor, g, u)
    if g is not None:
        for c in sorted(u.source_cells):
            gn = g.nodes[c]
            if gn.detail is not None and gn.detail.name and u.stage is None:
                u.stage = gn.detail.name
            if gn.visited:
                if _utopia_source_won(ctx, floor, gn):
                    u.cleared = True
                else:
                    u.why.append("理想源访问过但没有胜利记录")      # v10 UT-24 (退出编队没打, HANDOFF §3 #2)
    if u.source_cells and u.present is None:
        u.present = True
        u.why.append("地图上有理想源")
    if fl.get(f"utopia_cleared_f{floor}") is True:
        u.cleared = True
    if not u.cleared and _settlement_cleared(ctx, floor):
        u.cleared = True                     # chunk 6: 结算「你消除了本区域的实托邦影响」 (金乌 BV1L3hG6GEkA P4)
        u.why.append("结算: 消除了本区域的实托邦影响")
    st = fl.get(f"utopia_stage_f{floor}")
    if u.stage is None and isinstance(st, str) and st:
        u.stage = st
    ph = fl.get(f"utopia_phase_f{floor}")
    if isinstance(ph, str) and ph:
        u.phase = T.norm_utopia_stage(ph)          # HUD / ark utopia (flags) outrank the hint and the panels
    if u.phase is None and (u.present or (isinstance(t, str) and t in UTOPIA_THEMES)):
        u.phase = utopia_stage_for_difficulty(ctx)  # v10 UT-08 fallback
    pol = fl.get(f"utopia_policy_f{floor}")
    u.policy = (pol if pol in T.UTOPIA_POLICIES else None) or hint_policy or panel_policy or legacy_policy
    if u.policy is None and u.walk_shield:
        u.policy = "修正"
    diff = _utopia_difficulty(ctx)
    pmin = int(pe.pd_get(ctx.pd, "utopia.policy_from_difficulty", UTOPIA_POLICY_FROM_DIFFICULTY) or 6)
    if u.policy is not None and diff is not None and diff < pmin:
        u.why.append(f"难度{diff}<{pmin}: 没有方针")
        u.policy = None                             # v10 UT-08: 方针 only from N6
    eff = fl.get(f"utopia_effect_f{floor}")
    if isinstance(eff, str) and eff:
        u.effect = eff
        if (floor == 7 and ctx.state.floor_name == "未萌生的摇篮"
                and fl.get("wonderland_theme") == "消耗螺旋" and fl.get("wonderland_fog") == "orange"
                and t in (None, "", "?(名字没认出)", "消耗螺旋")
                and u.present and not u.cleared and u.theme in (None, "", "消耗螺旋")
                and not u.policy and not fl.get("utopia_policy_effect_f7")
                and re.match(r"每名[干于]员仅可在一场狭路相逢中出战", eff.replace(" ", ""))):
            u.theme, u.phase = "消耗螺旋", None
            u.effect = "每名干员仅可在一场狭路相逢中出战"
        if (floor == 7 and ctx.state.floor_name == "未萌生的摇篮"
                and fl.get("wonderland_theme") == "全知者盲区"
                and t in (None, "", "?(名字没认出)", "全知者盲区")
                and u.present and not u.cleared and not u.theme and not u.policy
                and re.match(r"每次移动后[，,]刷新其余未经过节点", eff.replace(" ", ""))):
            u.theme, u.phase = "全知者盲区", None
            u.effect = "每次移动后，刷新其余未经过节点"
        if (floor == 7 and ctx.state.floor_name == "未萌生的摇篮"
                and fl.get("wonderland_fog_floor") == 3 and fl.get("wonderland_fog") == "purple"
                and t in (None, "", "?(名字没认出)", "换心联结") and not fl.get("utopia_policy_effect_f7")
                and u.present and not u.cleared and not u.theme and not u.policy
                and not u.source_cells and not u.range_cells
                and re.match(r"每完成一个失与得节点[，,]获得5源石锭", eff.replace(" ", ""))):
            u.theme, u.phase = "换心联结", None
            u.why.append("黑潭入场提示与详情效果一致，每完成一个失与得获得5源石锭。")
        elif (floor == 7 and ctx.state.floor_name == "未萌生的摇篮"
              and fl.get("wonderland_fog") == "red"
              and fl.get("wonderland_theme") in (None, "巨人摇篮")
              and t in (None, "", "?(名字没认出)", "巨人摇篮")
              and u.present and not u.cleared and not u.theme and not u.policy
              and re.match(r"我方攻击力提升[，,]但对较远的敌人造成的伤害降低", eff.replace(" ", ""))):
            u.theme, u.phase = "巨人摇篮", None
            u.effect = "我方攻击力提升，但对较远的敌人造成的伤害降低。"
            u.why.append("黑潭红色环境，按详情核对近距离增益和远距离减伤。")
        elif (floor == 7 and ctx.state.floor_name == "未萌生的摇篮"
              and t in (None, "", "?(名字没认出)", "迪斯科狂热")
              and u.present and not u.cleared and not u.theme and not u.policy
              and re.match(r"我方干员技力需求降低[，,]技能结束后向周围随机移动", eff.replace(" ", ""))):
            u.theme, u.phase = "迪斯科狂热", None
            u.effect = "我方干员技力需求降低，技能结束后向周围随机移动。"
            u.why.append("按黑潭详情效果辨认。技能结束后注意干员位置。")
    # v10 UT-06: the range from the 理想源 (lattice Manhattan ≤2, ≤3 from N12) on top of the read cells
    if g is not None and u.source_cells and not u.cleared:
        reach = utopia_reach(ctx)
        derived = {c for c in g.nodes
                   if any(abs(c[0] - s[0]) + abs(c[1] - s[1]) <= reach for s in u.source_cells)
                   and c not in u.source_cells and c != g.player}
        if derived - u.range_cells:
            u.range_cells |= derived
            u.range_derived = True
    return u


def utopia_reach(ctx: T.Ctx) -> int:
    """v10 UT-06 (融合总手册 §2.5 L556, ark arkinfo L2737): 2 cells below N12, 3 from N12."""
    cfg = pe.pd_get(ctx.pd, "utopia.range_reach", None) or {}
    d = _utopia_difficulty(ctx) or 0
    return int(cfg.get("ge12", 3) if d >= 12 else cfg.get("lt12", 2))


def _utopia_source_won(ctx: T.Ctx, floor: int, gn: GNode) -> bool:
    """v10 UT-24: a visited 理想源 counts as cleared only with a won battle of this floor (stage = the source's name,
    or no stage recorded) or the 结算 text — not when the user backed out of the formation."""
    name = pe.norm(gn.detail.name) if gn.detail is not None and gn.detail.name else ""
    for b in getattr(ctx.state, "battles", None) or []:
        if not isinstance(b, dict) or b.get("floor") != floor or b.get("success") is not True:
            continue
        stg = pe.norm(str(b.get("stage") or ""))
        if not stg or not name or stg == name or name in stg or stg in name:
            return True
    return _settlement_cleared(ctx, floor)


def _utopia_source_guess(ctx: T.Ctx, floor: int, g: FloorGraph, u: "UtopiaInfo") -> None:
    """v10 UT-07: ark's scout guess (flags.utopia_source_guess_f<n>, exactly one, a 紧急 / 凶戾 / unread node inside
    the range), else the only unvisited 紧急 inside a range of ≥3 cells.  Never a non-battle node."""
    ok_kinds = (K.EMERGENCY, K.UNKNOWN_OMINOUS, K.UNREAD)
    guess = [c for c in _flag_cells(ctx, f"utopia_source_guess_f{floor}") if c in g.nodes]
    if len(guess) == 1:
        c = guess[0]
        if g.nodes[c].kind in ok_kinds and (not u.range_cells or c in u.range_cells):
            u.source_cells.add(c)
            u.range_cells.discard(c)
            u.source_why = "ark scout: 理想源多半是"
            return
    if len(u.range_cells) >= 3:
        ems = [c for c in u.range_cells if c in g.nodes and g.nodes[c].kind == K.EMERGENCY and not g.nodes[c].visited]
        if len(ems) == 1:
            u.source_cells.add(ems[0])
            u.range_cells.discard(ems[0])
            u.source_why = "范围内唯一的紧急"


def _settlement_cleared(ctx: T.Ctx, floor: int) -> bool:
    """A battle result of this floor whose text says 「你消除了本区域的实托邦影响」 (金乌 BV1L3hG6GEkA P4: shown even
    when the node was not recognised as the 理想源).  Reads every text field state.py kept for the battle."""
    for b in getattr(ctx.state, "battles", None) or []:
        if not isinstance(b, dict) or b.get("floor") != floor:
            continue
        if any(isinstance(v, str) and UTOPIA_CLEARED_RE.search(pe.norm(v)) for v in b.values()):
            return True
    return False


def utopia_memo(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph], view: Optional[MapView]) -> dict:
    """Remember what the map showed about this floor's 实托邦 (flags; cond utopia('<theme>') reads
    flags.utopia_<theme>, so the other themes are cleared once this floor's theme is known)."""
    if floor is None:
        return {}
    fl = ctx.state.flags
    u = utopia_info(ctx, floor, g, view, include_outline=False)
    out: dict[str, Any] = {}
    if u.present is not None and fl.get(f"utopia_present_f{floor}") is None:
        out[f"flags.utopia_present_f{floor}"] = u.present
    if u.theme and fl.get(f"utopia_type_f{floor}") != u.theme:
        out[f"flags.utopia_type_f{floor}"] = u.theme
        for th in UTOPIA_THEMES:
            out[f"flags.utopia_{th}"] = th == u.theme or (th == "减回费" and u.theme == "停止点")
    if u.theme in UTOPIA_KINDS and fl.get("utopia_路过扣锭") is not False:
        out["flags.utopia_路过扣锭"] = False             # v10 UT-02: 路过扣锭 was 方针 改良, never a kind
    if u.policy and fl.get(f"utopia_policy_f{floor}") != u.policy:
        out[f"flags.utopia_policy_f{floor}"] = u.policy     # v10 UT-11
    if u.effect and fl.get(f"utopia_effect_f{floor}") != u.effect:
        out[f"flags.utopia_effect_f{floor}"] = u.effect
    rkeys = sorted(T.cell_key(c) for c in u.range_cells)
    if not u.source_why and rkeys and sorted(str(x) for x in (fl.get(f"utopia_range_f{floor}") or [])) != rkeys:
        out[f"flags.utopia_range_f{floor}"] = rkeys
    if u.present is False and fl.get(f"utopia_type_f{floor}") is None:
        for th in UTOPIA_THEMES + ("路过扣锭",):
            if fl.get(f"utopia_{th}"):
                out[f"flags.utopia_{th}"] = False
    if u.stage and fl.get(f"utopia_stage_f{floor}") != u.stage:
        out[f"flags.utopia_stage_f{floor}"] = u.stage
    keys = sorted(T.cell_key(c) for c in u.source_cells)
    if not u.source_why and keys and sorted(str(x) for x in (fl.get(f"utopia_source_f{floor}") or [])) != keys:
        out[f"flags.utopia_source_f{floor}"] = keys
    if u.phase and fl.get(f"utopia_phase_f{floor}") != u.phase:
        out[f"flags.utopia_phase_f{floor}"] = u.phase
    if u.cleared and not u.source_why:
        # chunk 6 (金乌 P4): the floor's 实托邦 is gone → cleared flag, and the theme flags off so cond utopia('…')
        # (猎犬 warnings, hound_leak_reserve …) stop firing for the rest of the floor
        if fl.get(f"utopia_cleared_f{floor}") is not True:
            out[f"flags.utopia_cleared_f{floor}"] = True
        for th in UTOPIA_THEMES + ("路过扣锭",):
            if fl.get(f"utopia_{th}") or out.get(f"flags.utopia_{th}"):
                out[f"flags.utopia_{th}"] = False
    return out


def civ_report(ctx: T.Ctx, floor: Optional[int], vars: dict) -> Optional[Decision]:
    """CC-15 (文明开化 stop-loss).  Floor 3 理想源 = 圆石技艺 below the gate → ask the three choices once (CIV-31/33);
    floor 2 without 实托邦 → a one-time report in the next decision's reason (CIV-25; the run goes on: the pilot
    never abandons a run itself, R-F-69)."""
    if squad_profile(ctx) != CIV or floor is None:
        return None
    fl = ctx.state.flags
    if floor == 3 and vars.get("utopia_ghost_pending") and not fl.get("civ_report_f3"):
        dark = vars.get("utopia_theme") == "黑流地脉"
        q = ("三层理想源是「圆石技艺」, 精二六星不到 4 个(维云斯门槛, 单源估计)。三选一: ① 先打别的红点 / 树洞 / 绿店 / "
             "应急助力补战力, 够了再打(我现在按这个走: 理想源分数 0); ② 打不过就当没刷邦; ③ 退出重开(只有你能决定, "
             "我不会自己放弃, R-F-69)。" + ("另外本层是黑流地脉: 北城说最后 1 火打, AU-136 说放弃(CIV-33)。" if dark else "")
             + "继续就再运行; 想硬打请 `pilot.py state set flags.power_short=false` 并告诉我。")
        return stop(q, "CC-15: 圆石理想源门槛不够", ["CIV-31", "CIV-33", "CC-15", "R-F-69"],
                    memo={"flags.civ_report_f3": True})
    return None


def utopia_display_note(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph]) -> tuple[str, dict]:
    """v10 UT-27 (utopia.rules display_bug; 融合总手册 L563): the HUD says there is a 实托邦 of a known kind, the
    floor is fully scouted, and no 理想源 was found → report once (no stop, no routing on it)."""
    if floor is None:
        return "", {}
    fl = ctx.state.flags or {}
    if fl.get(f"utopia_display_note_f{floor}") or fl.get(f"utopia_present_f{floor}") is not True \
            or fl.get(f"scout_cov_f{floor}") is not True:
        return "", {}
    u = utopia_info(ctx, floor, g, None)
    if not u.theme or u.source_cells or u.cleared or fl.get(f"utopia_source_guess_f{floor}"):
        return "", {}
    return ("实托邦显示可能残缺(没找到理想源): 战斗外重进游戏可修(只提醒, UT-27)",
            {f"flags.utopia_display_note_f{floor}": True})


def civ_report_note(ctx: T.Ctx, floor: Optional[int], vars: dict) -> tuple[str, dict]:
    """CIV-25: floor 2 known to have no 实托邦 → report once (no stop)."""
    if squad_profile(ctx) != CIV or floor != 2 or vars.get("utopia_present") is not False \
            or ctx.state.flags.get("civ_report_f2"):
        return "", {}
    note = ("报告: 二层没有实托邦(约 25–30%)。金乌: 不打连胜可以退了重开; 维云斯: 稳健运营能救。我继续稳健运营, "
            "要重开请你停下来自己决定(R-F-69, CIV-25)")
    return note, {"flags.civ_report_f2": True}


def remnant_cells(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph], view: Optional[MapView] = None,
                  vars: Optional[dict] = None) -> set:
    """熄日余径 cells (CC-08): node badge / label / panel text 「余径」, flags.remnant_cells_f<n> (list of 'c,r'), and
    (ARK70_ISLAND_REMNANT_ON) the separate island ark #63/#70 reports in this view (island_remnant_cells)."""
    if g is None or floor is None:
        return set()
    out = {c for c in _flag_cells(ctx, f"remnant_cells_f{floor}") if c in g.nodes}
    for c, gn in g.nodes.items():
        if c != g.player and REMNANT_MARK in _node_text(gn):
            out.add(c)
    out |= island_remnant_cells(ctx, floor, g, view, vars)
    return out


# ark #63/#70 (coordinator 2026-11-15): `see` reports the 熄日余径 island as 「另有一块和本层地图不相连的区域(n个节点: …;
# 位置 [→6] [→6↓1] [→6↓2]): 不在本层版型里, 画面上没有任何连线通到它」 → MapView.separate_blocks.  On floors 3–5, a block
# that lies right of the layout (every dx > floor_cols − 1 − my layout column; layout unknown → right of me) is the 余径
# — only on the ending-Ⅳ line: outside Ⅳ the island has no use (its 命运所指 needs 谒日之祈; the 余径 reserve / gates
# are Ⅳ-only), so marking it would only invite full-map items into it.  decide_map persists the cells in
# flags.remnant_cells_f<n> (island_remnant_memo), so later views that no longer show the block keep them.
ARK70_ISLAND_REMNANT_ON = True
ARK70_ISLAND_FLOORS = (3, 4, 5)


def island_remnant_cells(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph], view: Optional[MapView],
                         vars: Optional[dict] = None) -> set:
    if not ARK70_ISLAND_REMNANT_ON or g is None or view is None or floor not in ARK70_ISLAND_FLOORS:
        return set()
    te = (vars or {}).get("target_ending") or getattr(ctx.state, "target_ending", None) \
        or (ctx.vars or {}).get("target_ending")
    if te != "IV":
        return set()
    blocks = getattr(view, "separate_blocks", None) or []
    if not blocks:
        return set()
    right = 0
    tm, cols = getattr(view, "template_me", None), getattr(view, "floor_cols", None)
    if tm and isinstance(cols, int):
        right = int(cols) - 1 - int(tm[0])
    r = _route()
    out: set = set()
    for b in blocks:
        rels = [tuple(x) for x in b or ()]
        if not rels or min(dx for dx, _dy in rels) <= right:
            continue
        for rel in rels:
            c = r.cell_of(g.anchor, rel) if r is not None and g.anchor is not None else None
            if c is not None and c in g.nodes and c != g.player:
                out.add(c)
    return out


def island_remnant_memo(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph], view: Optional[MapView],
                        vars: Optional[dict] = None) -> dict:
    """ARK70: {flags.remnant_cells_f<n>: […'c,r']} when this view adds island cells to the stored 余径 list."""
    cells = island_remnant_cells(ctx, floor, g, view, vars)
    if not cells:
        return {}
    have = _flag_cells(ctx, f"remnant_cells_f{floor}")
    if cells <= have:
        return {}
    return {f"flags.remnant_cells_f{floor}": sorted(T.cell_key(c) for c in have | cells)}


def _remnant_reserve(ctx: T.Ctx, floor: Optional[int], vars: dict) -> int:
    """AP that must be in hand when flying into the 余径 (CIV-41/50; 「留 3–4 火给右边」): the lower bound of
    endings.IV.remnant_ap_reserve_by_floor.<floor>, ending IV only; floor 3 is descriptive (0)."""
    if floor is None or vars.get("target_ending") != "IV" or floor in REMNANT_RESERVE_DESCRIPTIVE:
        return 0
    rng = pe.pd_get(ctx.pd, f"endings.IV.remnant_ap_reserve_by_floor.{floor}", None)
    if isinstance(rng, (list, tuple)) and rng:
        return int(rng[0])
    if isinstance(rng, (int, float)):
        return int(rng)
    return 0


def _profile_vars(v: dict, ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph], page: Optional[Page]) -> None:
    """CC-02 vars for map rules (state.flags and ctx.vars win: only None values are filled)."""
    st = ctx.state

    def sd(k: str, val: Any) -> None:
        if v.get(k) is None:
            v[k] = val
    prof = squad_profile(ctx)
    sd("squad_profile", prof)
    members = team_members(ctx)
    if members:
        sd("team_size", len(members))
    ops = _ops()
    try:
        sd("e2_count", ops.e2_count(ctx) if ops is not None else sum(1 for o in members if o.promoted))
        sd("six_star_count", ops.six_star_count(ctx) if ops is not None
           else sum(1 for o in members if _is_six_star(ctx, o.name)))
    except Exception:                          # noqa: BLE001
        sd("e2_count", sum(1 for o in members if o.promoted))
    if prof == CIV and not v.get("has_e2_carry") and _e2_named(ctx, ("机械师",)):
        v["has_e2_carry"] = True                                   # CC-02: 文明开化 counts 机械师 (unset otherwise:
        #                                                            boss_gate keeps its own fallback list)
    sd("mech_e2", _e2_named(ctx, ("机械师",)))
    sd("mech_in_team", any(pe.norm(o.name) == pe.norm("机械师") for o in st.squad or []
                           if not o.hired and not pe.temp_mechanic_entry(o)))   # BUG-XL2-03 / VOD-XL2-FS-01
    sd("safe_corner_useful", safe_corner_useful(ctx, v))                           # 重生之冰 BV1Fqtd6YE21 12:52
    # move items: 「腿」 for the floor-1 legs guard (CC-04 ③)
    sd("move_item_uses", sum(u for n, u in carried_items(ctx) if T.MOVE_ITEMS[n].pattern != "random"))
    # 实托邦 (CC-07)
    view = page.payload if page is not None and isinstance(page.payload, MapView) else None
    u = utopia_info(ctx, floor, g, view)
    sd("utopia_present", u.present)
    # v10 UT-03: utopia_theme keeps the real name 「停止点」; the rules' old name 「减回费」 is utopia_kind_alias
    sd("utopia_theme", u.theme)
    if u.theme == "停止点":
        sd("utopia_kind_alias", "减回费")
    sd("utopia_source_stage", u.stage)
    sd("utopia_phase", u.phase)
    sd("utopia_cleared", u.cleared)
    sd("utopia_policy", u.policy)                       # v10 UT-11
    sd("utopia_phase_known", bool(u.phase))
    sd("utopia_phase_late", u.phase in ("中期", "晚期"))
    sd("utopia_range_known", bool(u.range_cells))
    mem = floor_mem(ctx, floor)
    v["_utopia_partial_range"] = bool(st.flags.get(f"utopia_panel_range_f{floor}") and not (mem and mem.utopia_outline))
    if v.get("_utopia_range_cells") is None:
        v["_utopia_range_cells"] = set(u.range_cells) if not u.cleared else set()
    sd("storage_utopia_active", bool(u.theme == "储藏室" and u.present is not False and not u.cleared))
    sd("utopias_cleared", int(st.counters.get("utopias_cleared", 0)))
    if v.get("utopia_ghost_pending") is None:
        gate = int(pe.pd_get(ctx.pd, "thresholds.civ.utopia_ghost_gate_e2_six", 4) or 4)
        e2_six = sum(1 for o in members if o.promoted and _is_six_star(ctx, o.name))
        v["utopia_ghost_pending"] = bool(prof == CIV and floor == 3 and u.stage == "圆石技艺" and not u.cleared
                                         and e2_six < gate)
    if v.get("power_short") is None:
        v["power_short"] = bool(v.get("utopia_ghost_pending")) or (v.get("e2_count") or 0) == 0
    # 余径 / 熄日 (CC-08)
    sd("explorer_dead", bool(st.flags.get("explorer_dead")))
    sd("sun_pact_done", bool(st.flags.get("sun_pact_done")))
    sd("left_side_done", bool(st.flags.get(f"left_side_done_f{floor}") or st.flags.get("left_side_done")))
    # shops seen this floor (M-CIV-11)
    if v.get("visited_secret_merchant_this_floor") is None:
        seen = False
        if g is not None:
            seen = any(gn.visited and gn.kind == K.SECRET_SHOP for gn in g.nodes.values())
        mem = floor_mem(ctx, floor)
        if not seen and mem is not None:
            seen = any(m.visited and m.kind == K.SECRET_SHOP for m in mem.nodes.values())
        v["visited_secret_merchant_this_floor"] = seen
    if g is not None and v.get("dead_end_on_route") is None:
        reach = _bfs_steps(g)
        v["dead_end_on_route"] = any(gn.kind == K.DEAD_END and c in reach for c, gn in g.nodes.items())
    # hunt preference (CC-03): computed last, it reads the vars above
    hp = hunt_pref(floor, ctx, v)
    v["_hunt_pref"] = hp
    if v.get("hunt_preferred_this_floor") is None:
        v["hunt_preferred_this_floor"] = hp.preferred
    v["ap_low_rule_off"] = bool(hp.preferred and hp.ap_low_off)


def omni_moves(ctx: T.Ctx, exclude: Optional[str] = None) -> int:
    """Uses of omni-directional move items (chebyshev / manhattan / 'any' with ALL targets) [推断]."""
    total, skipped = 0, False
    for n, u in carried_items(ctx):
        if exclude and not skipped and pe.norm(n) == pe.norm(exclude):
            skipped = True
            continue
        spec = T.MOVE_ITEMS[n]
        if spec.pattern in ("chebyshev", "manhattan") or (spec.pattern == "any" and "ALL" in spec.targets):
            total += u
    return total


# ----------------------------------------------------------------------------------------------------------
# node values (§7.5)
# ----------------------------------------------------------------------------------------------------------
def _range(txt: Any) -> Optional[tuple[int, int]]:
    s = str(txt or "").replace("?", "").strip()
    if not s or s in ("—", "-"):
        return None
    m = re.match(r"^(\d+)(\+)?(?:-(\d+)(\+)?)?$", s)
    if not m:
        return None
    lo = int(m.group(1))
    if m.group(3):
        hi = int(m.group(3))
        if m.group(4):
            hi = 99
    else:
        hi = 99 if m.group(2) else lo
    return lo, hi


def _bfs_steps(g: FloorGraph) -> dict[Cell, int]:
    return _bfs_from(g, g.player)


def _base_value(pd: Any, floor: Optional[int], key: Optional[str]) -> Optional[float]:
    if floor is None or key is None:
        return None
    tbl = pe.pd_get(pd, f"node_value.{floor}", {}) or {}
    v = tbl.get(key)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def encounter_slot(gn: GNode | T.NodeMemo) -> bool:
    if gn.kind == K.ENCOUNTER:
        return True
    if gn.kind not in (K.FATE, K.UNKNOWN_SECRET, K.UNREAD, K.EMPTY, K.PLAYER):
        return False
    names = [gn.label]
    if gn.detail:
        if gn.visited and gn.detail.label == K.ENCOUNTER.value:
            return True
        names.extend((gn.detail.name, gn.detail.label))
    return any(pe.norm(n).strip('"') in ENDING_ENCOUNTER_NAMES for n in names)


def seen_kind_counts(g: Optional[FloorGraph]) -> dict[str, int]:
    """Revealed nodes per policy key on this floor's graph (visited ones included) — for node_steps.counts."""
    out: dict[str, int] = {}
    if g is None:
        return out
    for gn in g.nodes.values():
        info = T.KIND_INFO.get(gn.kind)
        pk = info.policy_key if info is not None else None
        if pk and gn.kind not in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS):
            out[pk] = out.get(pk, 0) + 1
    return out


def _count_full(counts_tbl: Any, key: str, floor: int, seen_n: int) -> bool:
    """node_steps.counts.<key>.<floor> = [min, max] (AU-135): True when `max` of them are already revealed."""
    ent = counts_tbl.get(key) if isinstance(counts_tbl, dict) else None
    rng = ent.get(str(floor)) if isinstance(ent, dict) else None
    if not isinstance(rng, (list, tuple)) or len(rng) != 2:
        return False
    try:
        return seen_n >= int(rng[1])
    except (TypeError, ValueError):
        return False


def floor6_boss_cands(kind: NodeKind, ctx: T.Ctx) -> Optional[list[str]]:
    """route_hints.floor6_III_fixed (手册01§2.3 里雪/柏喙 ×2): on floor 6 (三结局) the boss's neighbours are always
    不期 / 作战 / 命运所指 / 诡意行商 → an unrevealed neighbour is one of those (命运所指 has no score)."""
    fx = pe.pd_get(ctx.pd, "route_hints.floor6_III_fixed", None)
    if not isinstance(fx, dict):
        return None
    keys = [k for k in (fx.get("boss_neighbours") or []) if isinstance(k, str)]
    battle_keys = {"battle", "emergency"}
    out = [k for k in keys if (k in battle_keys) == (kind == K.UNKNOWN_OMINOUS)]
    return out or None


def hidden_dead_end_possible(ctx: T.Ctx, floor: Optional[int], seen: Optional[dict]) -> bool:
    """里雪りあ BV14j3q6jELP 补充 A / 核心结论 1: on N3+ floors 1 / 2 / 4 some 险路尽头 are hidden as 未知的诡秘 →
    an unknown 诡秘 may be a (0-value) 尽头 while fewer than dead_end_counts.<floor> 尽头 are revealed."""
    if floor not in (1, 2, 4):
        return False
    diff = ctx.state.difficulty if ctx.state.difficulty is not None else (ctx.vars or {}).get("difficulty")
    if not isinstance(diff, int) or diff < 3:
        return False
    rng = _range(str((pe.pd_get(ctx.pd, "dead_end_counts", {}) or {}).get(str(floor), "")))
    if rng is None:
        return False
    return int((seen or {}).get("dead_end", 0) or 0) < rng[1]


UNKNOWN_SECRET_CANDS = ("secret_merchant", "strange_merchant", "wish", "encounter", "loss_gain", "safe_corner",
                        "forward_step", "emergency_aid", "wonderland", "narrow", "lookout", "path_exit")
RESIDENT_NEVER_ON = {"secret_merchant", "strange_merchant", "narrow", "dead_end", "path_exit"}


# BV1xhHu6bEy3 4:27–5:47, floor-2-01. The prediction tool's generation graph
# connects neighbors of each danger-end. These distances must never price a move.
JW_F2_SECRET_DISTANCE = {(1, 0): 4, (0, 1): 2, (3, 0): 5, (3, 1): 5, (3, 3): 3}
# lubiao.wiki blackstream-route, merged-node-distance@1, floor 2. Columns d=2..5.
# Each entry counts observed nodes, pooled across floor-2 layouts.
JW_F2_SECRET_COUNTS = {
    "strange_merchant": (1, 669, 430, 295), "safe_corner": (1, 698, 467, 296),
    "encounter": (2813, 1701, 1290, 1270), "wish": (0, 0, 1331, 1273),
    "loss_gain": (0, 1023, 770, 536), "forward_step": (1830, 1202, 804, 0),
    "emergency_aid": (1063, 539, 418, 277), "secret_merchant": (1398, 913, 752, 709),
    "path_exit": (0, 0, 8, 258), "lookout": (0, 1162, 848, 829),
}


def civ_f1_secret_options(g: FloorGraph, start: Cell) -> dict:
    """Known shop and exit locations relative to spawn, as shown by 凉笙 11:16, 15:05 and 15:48."""
    from .node_forecast import FIRST
    known = {(cell[0] - start[0], cell[1] - start[1]): node.kind for cell, node in g.nodes.items()}
    for _, shops, exits, event_only, paths in FIRST.values():
        if not all(known.get(p) == K.STRANGE_SHOP for p in shops) or not all(known.get(p) == K.DEAD_END for p in exits):
            continue
        options = {}
        for rel, kind in known.items():
            if kind != K.UNKNOWN_SECRET:
                continue
            opts = ["wish", "encounter"]
            if rel not in event_only:
                opts.append("secret_merchant")
                if rel in paths:
                    opts.append("path_exit")
            options[(rel[0] + start[0], rel[1] + start[1])] = opts
        return options
    return {}


def possible_shop(cell: Cell, ctx: T.Ctx, floor: int, facts: dict, merchant: str) -> bool:
    """Can an unrevealed 诡秘 still be this merchant, given the facts for the current floor?"""
    options = (facts.get("_civ_f1_secrets") or {}).get(cell)
    if options is not None and merchant not in options:
        return False
    if cell in facts.get("_encounter_slot_cells", ()):
        return False
    seen = (facts.get("_seen_counts") or {}).get(merchant, 0)
    counts = pe.pd_get(ctx.pd, "node_steps.counts", {})
    if _count_full(counts, merchant, floor, seen) or pe.holds(ctx.state, "鸭力板"):
        return False
    if T.cell_key(cell) in (facts.get("_resident_trail") or ()):
        return False
    allowed = pe.pd_get(ctx.pd, f"route_hints.start_adjacent.{floor}", None)
    if GR_START_ADJ_ON and cell in (facts.get("_adjacent_cells") or ()) and allowed and merchant not in allowed:
        return False
    span = _range(pe.pd_get(ctx.pd, f"node_steps.{merchant}.{floor}", None))
    distance = (facts.get("_start_steps") or {}).get(cell)
    if cell not in (facts.get("_remnant_cells") or ()) and merchant in (civ_guide.excluded_kinds(ctx, floor, distance) or ()):
        return False
    return (floor == 5 or cell in (facts.get("_remnant_cells") or ()) or distance is None
            or span is None or span[0] <= distance <= span[1])


def unknown_prior(kind: NodeKind, steps: Optional[int], floor: Optional[int], ctx: T.Ctx,
                  seen: Optional[dict] = None, cands: Optional[list[str]] = None,
                  weights: Optional[dict] = None, caps: Optional[dict] = None,
                  mvars: Optional[dict] = None, zero: Optional[set] = None,
                  observed_distance: bool = False) -> tuple[float, str]:
    """Expected value of an unrevealed cell from node_steps priors (R-F-64).  `seen` (policy key → revealed count on
    this floor, seen_kind_counts) drops a candidate whose per-floor maximum (node_steps.counts, AU-135) is already
    on the map: 二层黄店最多 1 个 → once it is seen, an unknown 诡秘 is no longer valued as a 黄店.  `cands` replaces the
    candidate list when the floor structure is fixed (floor6_boss_cands, likely 据点).  `weights` ({key: w}, default
    1) weight the average (route_nodes chunk 2: 应急助力 seen → 黄店 less likely; 一层终点旁 → 黄店 more likely).
    N3+ floors 1/2/4: a hidden 险路尽头 is a 0-value candidate (hidden_dead_end_possible)."""
    if floor is None:
        return 0.0, "层数未知"
    steps_tbl = pe.pd_get(ctx.pd, "node_steps", {}) or {}
    counts_tbl = steps_tbl.get("counts") if isinstance(steps_tbl, dict) else None
    zero_keys: set = set(zero or ())             # VOD-NA-LIFE-01: candidates worth 0 (no macro bonus revives them)
    if observed_distance:
        zero_keys.add("path_exit")  # walking onward has route value, revealing an exit awards no node loot
    if cands is not None:
        cands = list(cands)
    elif kind == K.UNKNOWN_OMINOUS:
        cands = ["emergency", "battle", "settlement"] if floor != 3 else ["emergency", "battle"]
    else:
        cands = list(UNKNOWN_SECRET_CANDS)
        if hidden_dead_end_possible(ctx, floor, seen):
            cands.append("dead_end")
            zero_keys.add("dead_end")
    weights = weights or {}
    excluded = civ_guide.excluded_kinds(ctx, floor, steps) if kind == K.UNKNOWN_SECRET else None
    vals = []
    full: list[str] = []
    for key in cands:
        if not observed_distance and excluded and key in excluded:
            continue
        base = 0.0 if key in zero_keys else _base_value(ctx.pd, floor, key)
        if base is None:
            continue
        if key == "emergency":
            cap = emergency_base_cap(ctx, floor)          # VOD-XL-EM-01: an unknown that may be an ordinary 紧急
            if cap is not None:
                base = min(base, cap)
        if caps and key in caps:
            base = min(base, caps[key][0])       # user 2026-11-11 no wasted nodes: a known decline counts as passing
        elif base > 0 and key in PRIORITY_KEYS:
            ub, _un = user_priority_bonus(key, ctx, {**(mvars or {}), "floor": floor})   # user 2026-11-13 21:2x
            base += ub
        rng = _range((steps_tbl.get(key) or {}).get(str(floor))) if steps is not None else None
        if floor == 5 and key not in ("narrow", "wonderland"):
            rng = None                              # v10 R3-1 (MR3-routing-020): 五层步数表基本没用
        if not observed_distance and steps is not None and key in steps_tbl and rng is not None and not (rng[0] <= steps <= rng[1]):
            continue
        if seen and _count_full(counts_tbl, key, floor, int(seen.get(key, 0) or 0)):
            full.append(key)
            continue
        w = weights.get(key, 1.0)
        if w > 0:
            if mvars is not None and key not in zero_keys:
                # user 2026-11-13 「尤其是先着重学习多边贸易分队的路径规划…」: the macro plan's bonus for a node type
                # (多边 二层黄店必进 +40, 购物 / 备货 …) also counts for an unknown that may BE that node, so the route
                # goes looking for the 黄店 instead of ignoring the unknowns (run 22 F2 never found it)
                try:
                    mb, _n = MP.node_bonus([key], ctx, {**mvars, "floor": floor})
                    if mb != float("-inf"):
                        base = max(0.0, base + float(mb))
                    elif observed_distance:
                        base = 0.0  # a declined outcome still consumes its share of observations
                except Exception:                    # noqa: BLE001 - a macro rule never breaks valuation
                    pass
            vals.append((key, base, float(w)))
    note = f"; 本层已满额 {','.join(full)}(node_steps.counts, AU-135)" if full else ""
    if not vals:
        return 20.0, "步数表没有候选, 给 20" + note
    avg = sum(b * w for _, b, w in vals) / sum(w for _, _, w in vals)
    if kind == K.UNKNOWN_OMINOUS:
        avg *= UNKNOWN_STAGE_DISCOUNT
    wnote = "".join(f"; {k}×{weights[k]:g}" for k, _, _ in vals if weights.get(k, 1.0) != 1.0)
    return avg, f"步数{steps}的候选 {','.join(k for k, _, _ in vals)} 平均" + note + wnote


GR_SHOP_SEARCH_ON = True            # 2026-11-15 GUIDE-RECHECK GR-SHOP-SEARCH (C01-49 / C01-59)
GR_NEXT_TO_STRANGE_WEIGHT = 1.5
GR_LAST_UNLIT_WEIGHT = 2.0
GR_START_ADJ_ON = True              # 2026-11-15 GUIDE-RECHECK GR-START-ADJ (C01-13 route_hints.start_adjacent)
GR_LOOKOUT_RESIDENT_ON = True       # 2026-11-15 GUIDE-RECHECK GR-LOOKOUT-RES (C01-45)


# Positive sightings in exact MAA floor layouts; positions are (column, row), zero-based.
# Recorded runs and full-map VOD frames with a visible shop label are indexed in COVERAGE.md.
F2_SHOP_SIGHTINGS = {
    "floor-2-01": {(0, 0), (2, 3), (3, 1), (3, 2), (3, 3)},
    "floor-2-02": {(0, 2), (4, 1)},
    "floor-2-03": {(3, 2)},
    "floor-2-04": {(0, 0), (3, 1)},
    "floor-2-05": {(1, 1)},
    "floor-2-06": {(0, 0), (3, 2), (3, 3)},
    "floor-2-07": {(2, 1), (2, 3), (3, 2)},
    "floor-2-08": {(1, 1), (2, 0), (2, 1), (2, 3), (4, 3)},
    "floor-2-09": {(1, 2), (2, 2), (3, 1), (4, 2)},
    "floor-2-10": {(1, 2), (3, 1)},
}


def shop_weights(gn: GNode, ctx: T.Ctx, vars: dict) -> dict:
    """route_hints.yellow_shop_search: 应急助力 seen on floor ≥2 and no 秘境行商 yet → p(no 黄店) + bump (黑蓑
    BV1J5MQ6PEQF / 柏喙: 应急助力按商店类生成、占名额); floor 1, an unknown 诡秘 next to the exit → 黄店 more likely
    (泥萌都是托 BV15aNZ6NE89, 单源)."""
    floor = vars.get("floor")
    seen = vars.get("_seen_counts") or {}
    out: dict = {}
    if gn.kind == K.UNKNOWN_SECRET and not gn.visited and gn.cell not in (vars.get("_remnant_cells") or ()):
        if floor in (2, 3, 4, 5) and vars.get("_main_encounter_slots", 0) >= 2:
            # Two revealed encounters reduce the relative weight of a third; it remains a candidate.
            out["encounter"] = 0.5
    ys = pe.pd_get(ctx.pd, "route_hints.yellow_shop_search", {}) or {}
    if isinstance(floor, int) and floor >= 2 and seen.get("emergency_aid") and not seen.get("secret_merchant"):
        bump = ys.get("p_no_yellow_shop_bump", 0.3) if isinstance(ys, dict) else 0.3
        out["secret_merchant"] = max(0.0, 1.0 - float(bump or 0.0))
    if floor == 1 and gn.cell in (vars.get("_near_exit_cells") or ()):
        out["secret_merchant"] = out.get("secret_merchant", 1.0) * NEAR_EXIT_SHOP_WEIGHT
    # v10 LR2 / R3-1 (宏观 第三轮 要点1, MR3-mb_long-003): 起点 4 格内必有商店 (应急助力也算) → while none is seen there,
    # an unknown 诡秘 within that radius is likelier a shop
    sr = pe.pd_get(ctx.pd, "route_hints.start_shop_radius", None) or {}
    ss = vars.get("_start_steps")
    if isinstance(sr, dict) and sr and isinstance(ss, dict) and gn.kind == K.UNKNOWN_SECRET and not gn.visited             and isinstance(floor, int) and 2 <= floor <= 5:
        rad = int(sr.get("radius", 4) or 4)
        if (ss.get(gn.cell, 99) <= rad) and not vars.get("_shop_near_start"):
            w = float(sr.get("weight", 2.0) or 2.0)
            out["secret_merchant"] = out.get("secret_merchant", 1.0) * w
            out["strange_merchant"] = out.get("strange_merchant", 1.0) * w
    if GR_SHOP_SEARCH_ON and gn.kind == K.UNKNOWN_SECRET and not gn.visited and isinstance(floor, int) \
            and not seen.get("secret_merchant"):
        if floor >= 4 and gn.cell in (vars.get("_next_to_strange") or ()) and omni_moves(ctx) < 2:
            # C01-49 (手册01§2.6 / route_hints.yellow_shop_search.floor_ge4): 四层起缺大飞找黄店 → 黄店在绿店旁边
            out["secret_merchant"] = out.get("secret_merchant", 1.0) * GR_NEXT_TO_STRANGE_WEIGHT
        if 2 <= floor <= 4 and gn.cell == vars.get("_last_unlit_secret"):
            # C01-59 (手册01§2.8 / R-F-60): 羽瞰点都用过后唯一没亮的诡秘多半是黄店
            out["secret_merchant"] = out.get("secret_merchant", 1.0) * GR_LAST_UNLIT_WEIGHT
        if floor == 2 and gn.cell in vars.get("_f2_shop_spots", ()) and possible_shop(gn.cell, ctx, 2, vars, "secret_merchant"):
            out["secret_merchant"] = out.get("secret_merchant", 1.0) * 2.0
    # v10 M8-10: 鸭力板 reveals both shop types → an unknown 诡秘 is not a shop
    if pe.holds(ctx.state, "鸭力板") and gn.kind == K.UNKNOWN_SECRET:
        out["secret_merchant"] = 0.0
        out["strange_merchant"] = 0.0
    return out


# GAP-JN-04 (living小唯 BV1jnWz6vEpu: 种植园惊魂 F3 紧急 41:16, 丛林法则 F4 紧急, 恶意讨薪 F4 紧急 1:3x, 灰坑 F5 2:40 —
# all perfect; the table had them only on other floors or not at all → 'unknown').  Switch policy_events.WIN_JN_TABLE_ON.
WIN_JN_STAGES = {
    3: {"种植园惊魂": "fight"},
    4: {"丛林法则": {"cond": "attack_speed_relic or arts_true_dps_carry or e2_count>=4"}, "恶意讨薪": "fight"},
    5: {"灰坑": "fight"},
}
WIN_JN_F6_E2 = 5                    # VOD-JN-F6-01: F6 不解之缘 / 贫瘠行军 with ≥5 formal E2
# GAP-MJ-04: the floor-3 险路恶敌 stages (blackflow.db st_stages is_boss=1: ro6_b_1 铁腕迷思, ro6_b_2 光荣远征, ro6_b_3 狂热敬虔;
# the *_b 追猎 variants 哀悼铁腕 / 赤金厄运 / 冰冷流亡 are hunts, not listed) were missing from the F3 table by name
MJ_GAP04_ON = True
MJ_BOSS_STAGES = {3: ("铁腕迷思", "光荣远征", "狂热敬虔")}
# VOD-MJ2-BT-01 / GAP-MJ2-06: 送别仪式 (the floor-5 map; 四 / 五层余径 use it too) is fought with ≥5 formal E2
MJ2_BT01_ON = True
MJ2_BT01_FLOOR = 5
MJ2_BT01_STAGES = ("送别仪式",)
MJ2_BT01_E2 = 5


def _battle_before_encounter(g: FloorGraph) -> set:
    """A fresh battle and an empty tile are alternative two-edge walks to the same encounter."""
    adjacent = g.adj.get(g.player, set())
    via_empty = set()
    for cell in adjacent:
        node = g.nodes.get(cell)
        if node and node.kind == K.EMPTY and not node.badge:
            via_empty.update(g.adj.get(cell, ()))
    encounters = {c for c in via_empty if c != g.player and c in g.nodes
                  and g.nodes[c].kind == K.ENCOUNTER and not g.nodes[c].visited}
    return {c for c in adjacent if c in g.nodes and g.nodes[c].kind == K.BATTLE
            and not g.nodes[c].visited and g.adj.get(c, set()) & encounters}


def talulah_ready(ctx: T.Ctx) -> bool:
    """Check the current run, including returns from 先行一步. A support hire cannot cover a route."""
    from bfpilot import policy_ops as ops
    return any(ops.base_name(op.name) in ("塔露拉", "塔鲁拉") and not op.away and not ops._temporary(op)
               and (not op.temp or op.source in ("recruit", "loot")) and ops._run_e2(op)
               for op in ctx.state.squad or ())


def _pond_march_gate(floor, stage, emergency, ctx, page=None):
    """Only the emergency version in the pond. Live movement requires the current HUD."""
    if floor != 7 or not emergency or "贫瘠行军" not in (stage or ""):
        return ""
    count = (getattr(page.hud, "relic_count", None) if page is not None
             else ctx.state.flags.get("relic_count_hud"))
    if type(count) is int and count >= 80:
        return ""
    have = str(count) if type(count) is int and count >= 0 else "未核实"
    return f"黑潭紧急「贫瘠行军」仅在已确认至少80件收藏品时考虑，当前{have}"


def _talulah_emergency(ctx, kind, stage):
    return (kind == K.EMERGENCY and bool(stage) and stage not in
            ("紧急作战", "未知的凶戾", "未知节点", "未知", "?", "？") and talulah_ready(ctx))


def battle_verdict(floor: Optional[int], stage: Optional[str], ctx: T.Ctx, vars: Optional[dict] = None
                   ) -> tuple[str, str]:
    """('fight' | 'skip' | 'unknown', why) from battle_fight_skip (R-F-02)."""
    if not stage:
        return "unknown", "关卡名未知"
    gate = _pond_march_gate(floor, stage, (vars or {}).get("emergency"), ctx)
    if gate:
        return "skip", gate
    if (vars or {}).get("emergency") is True and _talulah_emergency(ctx, K.EMERGENCY, stage):
        return "fight", "精二塔露拉可出战，紧急关可打。按路线收益决定是否进入。"
    gate = user_relic_gate(stage, ctx)                   # user 2026-11-13: 50 藏品以下不走灵魂归宿 (before every table)
    if gate:
        return "skip", gate
    small = small_team_skip(floor, stage, ctx, vars)
    if small:
        return "skip", small
    leak = low_life_leak_skip(stage, ctx, vars)          # 2026-11-11 wiring: run 13 虫虫游戏厅 (生命 3 → 0)
    if leak:
        return "skip", leak
    fs = fighter_skip_note(stage, ctx)                   # 2026-11-11 wiring LIVE_RUN_GAPS W1 #38 (fighter_skip_stages)
    if fs:
        return "skip", fs
    # 余径作战用下一层的图 (手册05§0.2 阿泽40K/青云/里雪; 三层余径→四层图, 四/五层余径→五层图, 五层还可能是同域共存)
    floors = [floor]
    if (vars or {}).get("_remnant_node") and floor in REMNANT_MAP_FLOORS:
        floors = list(REMNANT_MAP_FLOORS[floor]) + [floor]
    s = pe.norm(stage)
    if pe.WIN_JN_TABLE_ON and floor == 6 and any(k in s for k in ("不解之缘", "贫瘠行军")):
        e2c = (vars or {}).get("e2_count")
        if isinstance(e2c, int) and not isinstance(e2c, bool) and e2c >= WIN_JN_F6_E2:
            # VOD-JN-F6-01 (living小唯 BV1jnWz6vEpu 3:00:34 / 3:04:12 / 3:07:10 贫瘠行军 ×2 + 不解之缘 完美; x2048x
            # 3:53:58 不解之缘 without 凛御银灰): a formed team (≥5 formal E2) fights them (life part dropped: user 11-15)
            return _emergency_variant(floor, stage, ctx, vars, ("fight", f"{stage}: 精二 {e2c} 人 ≥{WIN_JN_F6_E2}"
                                                                        f"（VOD-JN-F6-01 living小唯 / x2048x）"))
    if MJ2_BT01_ON and MJ2_BT01_FLOOR in floors and any(pe.norm(k) in s for k in MJ2_BT01_STAGES):
        e2c = (vars or {}).get("e2_count")
        if isinstance(e2c, int) and not isinstance(e2c, bool) and e2c >= MJ2_BT01_E2:
            # VOD-MJ2-BT-01 / GAP-MJ2-06 (丶明久 BV1wFxs66EYs 1:38:27 紧急 送别仪式 命 2+5 / 2:03:17 余径岛 紧急 送别仪式 命 14,
            # both won with 7 formal E2): the 「has('水月(特限)')」 row is replaced by ≥5 formal E2 (the 紧急 variant rows
            # still apply); fewer E2 → the old row
            return _emergency_variant(MJ2_BT01_FLOOR, stage, ctx, vars,
                                      ("fight", f"{stage}: 精二 {e2c} 人 ≥{MJ2_BT01_E2}（VOD-MJ2-BT-01 丶明久 两次紧急送别仪式全胜）"))
    for fl in floors:
        tbl = pe.pd_get(ctx.pd, f"battle_fight_skip.{fl}", {}) or {}
        if pe.WIN_JN_TABLE_ON and WIN_JN_STAGES.get(fl):
            # GAP-JN-04 (living小唯 BV1jnWz6vEpu, all fought perfectly): stages the table did not list → 'unknown' before
            have = {pe.norm(re.sub(r"\(.*?\)", "", n)) for key in tbl for n in str(key).split("|")}
            tbl = {**tbl, **{k: v_ for k, v_ in WIN_JN_STAGES[fl].items() if pe.norm(k) not in have}}
        if MJ_GAP04_ON and MJ_BOSS_STAGES.get(fl):
            # GAP-MJ-04 (丶明久 BV1uK4u6LEL1 B02 `002743000`: 铁腕迷思 → 'unknown'): the floor's boss stages by name
            # (blackflow.db st_stages ro6_b_1..3, is_boss 1) take the table's own 「boss」 verdict
            have = {pe.norm(re.sub(r"\(.*?\)", "", n)) for key in tbl for n in str(key).split("|")}
            bv = tbl.get("boss", "must")
            tbl = {**tbl, **{k: bv for k in MJ_BOSS_STAGES[fl] if pe.norm(k) not in have}}
        tag = f"(余径用第{fl}层图)" if fl != floor else ""
        for key, verdict in tbl.items():
            names = [pe.norm(re.sub(r"\(.*?\)", "", k)) for k in key.split("|")]
            if s not in names and not any(n and n in s for n in names):
                continue
            if isinstance(verdict, dict) and "cond" in verdict:
                # 手册 05, 败叶. Only this fight has a documented E2 机械师 setup.
                # Do not infer heavy blocking from a job class, or override a player's negative flag.
                if (floor == 4 and s == "败叶" and getattr(ctx, "llm_active", False)
                        and (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent"
                        and (vars or {}).get("has_heavy_blocker") is None
                        and ctx.state.flags.get("has_heavy_blocker") is None
                        and pe.life_for_rules(ctx.state) >= 8
                        and any(o.promoted is True and pe.norm(o.name) == "机械师"
                                and not pe.temp_mechanic_entry(o) for o in team_members(ctx))):
                    vars = dict(vars or {}, has_heavy_blocker=True)
                val, miss = pe.cond(pe.user_life_expr(verdict["cond"]), ctx, vars)   # GR-LIFE-ALL: 败叶(据点) life≥8
                if val:
                    return _emergency_variant(fl, stage, ctx, vars, ("fight", f"{key}{tag}: {verdict['cond']} 成立"))
                why = f"{key}{tag}: {verdict['cond']} " + ("不成立" if val is False else f"未知(缺{miss})→跳")
                extra = _extra_or("battle_fight_skip_or", fl, stage, ctx, vars)
                if extra:                                  # 15_route_partials: sourced extra OR-condition
                    return _emergency_variant(fl, stage, ctx, vars, ("fight", f"{why}; 但{extra}"))
                # 本人手打：同样两步到不期，允许走上路普通黑色逆流，多打一场。
                facts = vars or {}
                if (floor == 3 and s == "黑色逆流" and ctx.config.battle_mode == "user"
                        and facts.get("battle_before_encounter") and facts.get("emergency") is False
                        and facts.get("life_not_low") and not facts.get("_remnant_node")
                        and not facts.get("in_utopia_range") and _NG.six_status(ctx).ok):
                    return "fight", "普通黑色逆流：两步都能到同一个不期，手打走作战比走空地多一场"
                return "skip", why
            if verdict in ("fight", "must", "acceptable"):
                return _emergency_variant(fl, stage, ctx, vars, ("fight", f"{key}{tag}: {verdict}"))
            if verdict == "skip_if_unsure":                # a sourced extra OR-condition = 「有把握」
                extra = _extra_or("battle_fight_skip_or", fl, stage, ctx, vars)
                if extra:
                    return _emergency_variant(fl, stage, ctx, vars, ("fight", f"{key}{tag}: {verdict}; 但{extra}"))
            return "skip", f"{key}{tag}: {verdict}"
    return "unknown", f"「{stage}」不在第{floor}层打/跳表"


def relic_count(ctx: T.Ctx) -> int:
    """Collectibles held: the HUD count (flags.relic_count_hud, LRG #38) wins over our relic list."""
    rc = (ctx.state.flags or {}).get("relic_count_hud")
    return rc if isinstance(rc, int) else len(ctx.state.relics or [])


def user_relic_gate(stage: Optional[str], ctx: T.Ctx) -> str:
    """policy_data battle_fight_user_gates: {stage: {min_relics, user_rule, cite}} — skip the stage (normal, 紧急 and
    余径 alike) while collectibles < min_relics.  user 2026-11-13 （手动操作偏好）.  '' = no gate."""
    gates = pe.pd_get(ctx.pd, "battle_fight_user_gates", {}) or {}
    s = pe.norm(stage or "")
    for key, g in gates.items():
        if not isinstance(g, dict) or not g.get("min_relics"):
            continue
        if any(n and pe.norm(n) in s for n in key.split("|")):
            have = relic_count(ctx)
            if have < int(g["min_relics"]):
                return (f"{key}: 藏品 {have} < {g['min_relics']} → 不走（{g.get('cite') or '用户规则'}: "
                        f"{g.get('user_rule') or ''}）")
    return ""


def fighter_skip_note(stage: Optional[str], ctx: T.Ctx) -> str:
    """2026-11-11 wiring (LIVE_RUN_GAPS W1 #38 「路线规划还没读 fighter_skip_stages」): a stage the fighter refused
    (skip_recommended, flags.fighter_skip_stages, kept across runs) is avoided by the route — only while the fighter
    fights (config battle_mode 'fighter'); in user mode the user fights and decides.  '' = silent."""
    if not stage or str(getattr(ctx.config, "battle_mode", "") or "").lower() != "fighter":
        return ""
    reg = (ctx.state.flags or {}).get("fighter_skip_stages")
    if not isinstance(reg, dict):
        return ""
    s = pe.norm(stage)
    for k, ent in reg.items():
        n = pe.norm(re.sub(r"\(.*?\)", "", str(k)))
        if n and (n == s or n in s):
            why = (ent or {}).get("reason") if isinstance(ent, dict) else ""
            return f"{k}: fighter 上次 skip_recommended（{str(why or '')[:60]}）→ 路线绕开（battle_mode=fighter）"
    return ""


def weak_run_ask(ctx: T.Ctx, vars: dict) -> Optional[Decision]:
    """2026-11-11 wiring (endings.weak_run_fallback, Q-18, 手册06§1.1): 结局Ⅱ/Ⅲ线到了四层还没有精二主 C 或生命 ≤7 →
    停下来问一次（flags.weak_run_asked）要不要改打结局Ⅰ保底；不回答就按原目标继续。改目标 = 用户自己 set target_ending."""
    wr = pe.pd_get(ctx.pd, "endings.weak_run_fallback", None)
    if not isinstance(wr, dict) or wr.get("enabled") is False or not wr.get("if") or wr.get("action") != "ask_user":
        return None
    if (ctx.state.flags or {}).get("weak_run_asked"):
        return None
    v2 = dict(vars)
    # last known life, not the 「unknown → 0」 rule value; unknown life alone never triggers the ask
    v2["life"] = v2["life_raw"] if v2.get("life_raw") is not None else 99
    val, _ = pe.cond(pe.user_life_expr(wr["if"]), ctx, v2)      # GR-LIFE-ALL: the life<=7 term → life<1
    if val is not True:
        return None
    return stop(f"{wr.get('text') or '这局打得吃力，要不要改打结局Ⅰ保底？'} 要改请 `pilot.py state set target_ending=I`；"
                f"不改就直接再跑，我按原目标（结局{vars.get('target_ending')}）继续，不再问。",
                "weak run: ask_user (Q-18)", ["Q-18", "endings.weak_run_fallback", "手册06§1.1"],
                memo={"flags.weak_run_asked": True})


def low_life_leak_skip(stage: Optional[str], ctx: T.Ctx, vars: Optional[dict] = None) -> str:
    """2026-11-11 wiring (第 13 局复盘 ②: N10 生命 3, 二层 虫虫游戏厅 77/77 击杀仍漏 2 → 生命 0; the verdict only asked
    「能不能打」, never the life margin).  thresholds.low_life_leak_skip.stages.<stage> = {leak, safe_if,
    low_life_safe_if, low_life_avoid}: with the last known life L (state.life, even if stale) —
      L ≤ life_max (3) and the stage is low_life_avoid → skip unless low_life_safe_if holds;
      L ≤ leak (the guide's 「可能漏 N」 without the answer) → skip unless safe_if holds.
    '' = rule silent (life unknown, stage not listed, condition holds)."""
    cfg = pe.pd_get(ctx.pd, "thresholds.low_life_leak_skip", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False or not stage:
        return ""
    if pe.USER_LIFE_ALL_OFF_ON:
        return ""          # GR-LIFE-ALL (user 2026-11-15 「All off」): a possible leak is no known life cost → no skip
    life = (vars or {}).get("life_raw")
    if life is None:
        life = ctx.state.life
    if not isinstance(life, (int, float)) or isinstance(life, bool):
        return ""
    s = pe.norm(stage)
    for key, ent in (cfg.get("stages") or {}).items():
        if key.startswith("_") or not isinstance(ent, dict):
            continue
        names = [pe.norm(re.sub(r"\(.*?\)", "", k)) for k in key.split("|")]
        if not any(n and (n == s or n in s) for n in names):
            continue
        lmax = int(cfg.get("life_max", 3) or 3)
        if life <= lmax and ent.get("low_life_avoid"):
            expr = ent.get("low_life_safe_if")
            ok = pe.cond(expr, ctx, vars)[0] if expr else False
            if not ok:
                return (f"{key}: 生命 {life} ≤{lmax}，{ent.get('why') or '漏怪图'}"
                        f"{'（' + expr + ' 不成立）' if expr else ''} → 绕开（第 13 局教训）")
        leak = ent.get("leak")
        if isinstance(leak, (int, float)) and life <= leak:
            expr = ent.get("safe_if")
            ok = pe.cond(expr, ctx, vars)[0] if expr else False
            if not ok:
                return (f"{key}: 生命 {life} ≤ 可能漏 {leak}（{ent.get('why') or ''}"
                        f"{'；' + expr + ' 不成立' if expr else ''}）→ 绕开（第 13 局教训）")
        return ""
    return ""


def _emergency_variant(floor: Optional[int], stage: str, ctx: T.Ctx, vars: Optional[dict],
                       res: tuple[str, str]) -> tuple[str, str]:
    """battle_emergency_variant.<floor>.<stage> (04§1.1/§2.1/§2.2 梦马/金乌): the 紧急 version of a fight-verdict stage
    needs this extra condition too (the node is a 紧急作战: vars.emergency, set per node by _node_vars)."""
    if not (vars or {}).get("emergency"):
        return res
    tbl = pe.pd_get(ctx.pd, f"battle_emergency_variant.{floor}", {}) or {}
    s = pe.norm(stage)
    for key, expr in (tbl.items() if isinstance(tbl, dict) else ()):
        if key.startswith("_") or not isinstance(expr, str):
            continue
        n = pe.norm(re.sub(r"\(.*?\)", "", key))
        if not n or (n != s and n not in s):
            continue
        val, miss = pe.cond(expr, ctx, vars)
        if val:
            return res[0], res[1] + f"; 紧急版 {expr} 成立"
        why = f"{key}(紧急版): {expr} " + ("不成立" if val is False else f"未知(缺{miss})→跳")
        extra = _extra_or("battle_emergency_variant_or", floor, stage, ctx, vars)
        if extra:                                          # 15_route_partials: sourced extra OR-condition
            return res[0], res[1] + f"; {why}，但{extra}"
        return "skip", why
    return res


def _extra_row_holds(row: Any, ctx: T.Ctx, vars: Optional[dict], key: str = "or") -> Optional[str]:
    """One sourced extra OR-row {id, or|if, cite, enabled?, requires_flag?} (policy_overlays/15_route_partials.json).
    A row with enabled:false, or whose requires_flag is not True in flags / vars (user opt-in for single-source
    loosenings), never fires.  Returns the why-text when the row's expression holds."""
    if not isinstance(row, dict) or row.get("enabled") is False:
        return None
    flag = row.get("requires_flag")
    if flag and (ctx.state.flags or {}).get(flag) is not True and (vars or {}).get(flag) is not True:
        return None
    expr = row.get(key)
    if not isinstance(expr, str) or not expr.strip():
        return None
    val, _miss = pe.cond(expr, ctx, vars)
    if not val:
        return None
    cite = str(row.get("cite", ""))
    return f"补充条件 {row.get('id', '')} {expr} 成立（{cite[:60] + ('…' if len(cite) > 60 else '')}）"


def _extra_or(table: str, floor: Optional[int], stage: str, ctx: T.Ctx, vars: Optional[dict]) -> Optional[str]:
    """<table>.<floor>.<stage> = [rows]: extra OR-conditions that let a stage the base cond skips be fought.  Kept
    in their own table so a later overlay rewriting the base cond never drops them, and every row names its source
    (route partials 2026-11-11: 有精二 BV1YFKi66E7L / 小鬼卡比 BV16HKn6gEN1 / 金乌 BV1L3hG6GEkA)."""
    tbl = pe.pd_get(ctx.pd, f"{table}.{floor}", {}) or {}
    if not isinstance(tbl, dict) or not stage:
        return None
    s = pe.norm(stage)
    for key, rows in tbl.items():
        if key.startswith("_") or not isinstance(rows, list):
            continue
        names = [pe.norm(re.sub(r"\(.*?\)", "", k)) for k in key.split("|")]
        if s not in names and not any(n and n in s for n in names):
            continue
        for row in rows:
            why = _extra_row_holds(row, ctx, vars)
            if why:
                return why
    return None


def small_team_skip(floor: Optional[int], stage: str, ctx: T.Ctx, vars: Optional[dict] = None) -> str:
    """CC-GN-05 / GN-13 (通用 profile): floor 1, ≤3 deployable people and no E2 维什戴尔 / 圣聆初雪 → the 炮手图
    灌水贤者 is skipped (实战6: 3 人开局被炮手打光; 堡垒直升的精二机械师 did not prevent it).  '' = rule silent."""
    if floor != 1 or not stage or squad_profile(ctx) != GENERIC:
        return ""
    names = pe.pd_get(ctx.pd, "thresholds.small_team_skip_f1", None) or SMALL_TEAM_SKIP_F1
    if not any(pe.norm(n) and pe.norm(n) in pe.norm(stage) for n in names):
        return ""
    members = team_members(ctx)
    size = (vars or {}).get("team_size")
    size = len(members) if size is None and members else size
    if size is None:
        return ""
    carry = (vars or {}).get("has_e2_carry")
    if carry is None:
        carry = _e2_named(ctx, ("维什戴尔", "圣聆初雪"))
    if size <= int(pe.pd_get(ctx.pd, "thresholds.small_team_max", SMALL_TEAM_MAX) or SMALL_TEAM_MAX) and not carry:
        # 15_route_partials RP-01: user-opt-in exemptions (thresholds.small_team_skip_exempt, requires_flag)
        for row in pe.pd_get(ctx.pd, "thresholds.small_team_skip_exempt", None) or []:
            if _extra_row_holds(row, ctx, vars, key="if"):
                return ""
        return f"「{stage}」是炮手图, 现在只有 {size} 人且没有精二主C → 一层不进(CC-GN-05, 实战6)"
    return ""


def _policy_keys(gn: GNode, vars: Optional[dict] = None) -> list[str]:
    keys = []
    pk = T.KIND_INFO[gn.kind].policy_key
    if gn.kind == K.UNREAD and vars and gn.cell in (vars.get("_utopia_cells") or ()):
        pk = "emergency"                    # a 理想源 ark printed with an unknown label is an emergency fight
    if pk:
        keys.append(pk)
    if gn.badge == "兽头":
        keys.append("wandering_resident")
    if gn.badge == FRUIT_BADGE:
        keys.insert(0, "fruit_ground")      # 藏果地 [推断 badge]: first = looked up last (never replaces a kind's base)
    if vars and vars.get("target_ending") == "III" and gn.kind != K.BOSS and AUTOPSY_NAME in _node_text(gn):
        keys.append("invalid_autopsy")      # 结局Ⅲ 前置 (染雨阳 BV1G9KJ68EWV: 二层就可能出现) → node_value.<n>.invalid_autopsy
    if vars:
        if gn.cell in (vars.get("_remnant_cells") or ()) and gn.kind in (K.BATTLE, K.EMERGENCY, K.UNKNOWN_OMINOUS):
            keys.append("remnant")          # 余径作战 (CC-08)
        if gn.cell in (vars.get("_utopia_cells") or ()):
            keys.append("utopia_source")    # 理想源 (CC-07); last = looked up first
    return keys


# WIN-LIFE-ROUTE (user 2026-11-15 「以他们为准，不要在意生命值」 after 「如果最后赢了，就接纳他们的所有决策」): the life-only
# node vetoes M-08 (life ≤7 → no 据点) and M-RN-15 (life ≤3 → no 普通作战 / 居民) are skipped; 飘渺 据点 at life 2, 青云 /
# 皮丶蛋丶丶 played floors 3–5 at life 1–3 (all won).  settlement_min_life drops to 1 with safety.WIN_LIFE_H06_ON.
WIN_LIFE_ROUTE_ON = True
WIN_LIFE_ROUTE_MODS = ("M-08", "M-RN-15")


def _apply_modifiers(val: float, gn: GNode, ctx: T.Ctx, vars: dict) -> tuple[float, list[str]]:
    notes = []
    keys = set(_policy_keys(gn, vars))
    vars = _node_vars(gn, vars)
    # route_nodes 复核 (2026-11-11): a "set": 0 is a veto between the base rows and the route_nodes rows (M-RN-*), which
    # were appended without regard to the earlier zeros: an M-RN lift (set_min / positive add) never undoes an earlier
    # set 0 (M-08 生命≤7 不进紧急 / 据点, M-15 五层低藏局, M-16 红雾, M-19 …), and an M-RN set 0 (M-RN-03 信标不盲进,
    # M-RN-15 生命≤3, M-RN-37 …) is never undone by a later row.  Base ↔ base / profile rows keep their old order rule.
    zero_by: Optional[str] = None
    for m in pe.pd_get(ctx.pd, "node_value.modifiers", []) or []:
        nodes = m.get("node")
        nodes = [nodes] if isinstance(nodes, str) else list(nodes or [])
        if not keys.intersection(nodes):
            continue
        if not any(op in m for op in ("set", "set_min", "set_max", "add")):
            continue
        if WIN_LIFE_ROUTE_ON and str(m.get("id") or "") in WIN_LIFE_ROUTE_MODS:
            continue                    # WIN-LIFE-ROUTE: user 2026-11-15 「以他们为准，不要在意生命值」
        # GR-LIFE-ALL (user 2026-11-15 「All off」): life thresholds → the ≥1 floor (M-06 / M-07 / M-31 / M-32 / M-RN-14 /
        # M-RN-21 / M-RN-24 / M-CIV-06 / 07 / 10 …); the cash / seed / E2 terms stay
        ok, _miss = pe.cond(pe.user_life_expr(m.get("if")), ctx, vars)
        if not ok:
            continue
        old = val
        new = val
        if "set" in m:
            new = float(m["set"])
        if "set_min" in m:
            new = max(new, float(m["set_min"]))
        if "set_max" in m:
            new = min(new, float(m["set_max"]))
        if "add" in m:
            new = new + float(m["add"])
        mid = str(m.get("id") or "")
        if zero_by is not None and new > old and (_route_nodes_row(mid) or _route_nodes_row(zero_by)):
            notes.append(f"{mid}: 不抬高 {zero_by} 的 0")
            continue
        val = new
        if "set" in m and float(m["set"]) == 0 and val <= 0:
            zero_by = mid or "set0"
        elif val > 0:
            zero_by = None
        if val != old:
            notes.append(f"{mid}:{old:g}→{val:g}")
    return val, notes


# VOD-NA-LIFE-01 (幻术杯 钠镓 BV1CgW86nE7x 55:20–63:50: 四层洞里 命 2/10 盾 0 持 2 件恋心草 → 一次漏怪 −3, 进可选作战「取景胜地」
# 败北): F3+ and pe.one_leak_kills (leaks_to_die ≤ 1) → every optional fight node (作战 / 紧急 / 理想源 / 余径作战 / 据点 /
# 流窜居民, the same nodes inside a 黑潭) and 误入奇境 are worth 0 (a corridor at most: route.py may still pass one when it
# is the only way on, with the forced-fight penalty), the unknown 凶戾 candidates too; 狭路相逢 keeps its value (user
# 2026-11-13: always fought, its failure costs no target life); the boss stays the exit.  Holding 恋心草, an unvisited
# 秘境行商 (黄店 buys naturals) gets NA_LIFE01_SHOP_BONUS so the plan passes a shop to sell them, then the exit.  It joins
# the existing low-life rows (M-08 生命≤7 不进紧急 / 据点, M-RN-15 生命≤3 不进普通作战, H-06 奇境 / 据点) — those stay.
NA_LIFE01_VETO_KEYS = ("battle", "emergency", "settlement", "wandering_resident", "remnant", "utopia_source",
                       "wonderland")
NA_LIFE01_SHOP_BONUS = 30.0


def na_life01_zero(ctx: T.Ctx, vars: Optional[dict]) -> set:
    """VOD-NA-LIFE-01: the optional-fight / 误入奇境 keys an unknown cell's candidate average counts as 0 (empty set when
    the rule is silent)."""
    return set(NA_LIFE01_VETO_KEYS) if pe.one_leak_kills(ctx, (vars or {}).get("floor")) else set()


def na_life01_veto(gn: GNode, ctx: T.Ctx, vars: Optional[dict]) -> Optional[str]:
    kill = pe.one_leak_kills(ctx, (vars or {}).get("floor"))
    if not kill or gn.kind in (K.NARROW, K.BOSS, K.BOSS_UNSEEN):
        return None
    keys = set(_policy_keys(gn, vars))
    if not keys.intersection(NA_LIFE01_VETO_KEYS):
        return None
    return f"{kill} → 不进可以不打的作战 / 误入奇境(狭路相逢照打, boss 照打)"


# VOD-PH-EM-01 / Q-PH-01 (幻术杯 pharmarcist BV1npW16tEHp: 四层 紧急 未来见闻 命 6 盾 0 → −3; 四层洞里 紧急 灵魂归宿 命 2 盾 3、
# 恋心草 1 (leaks_to_die = 3) → 败北; user 2026-11-14 「Yes, skip at ≤3 leaks」): from floor 4 on — inside a 黑潭 / 洞 entered
# from floor 4+ too — an optional 紧急作战 node (policy key 'emergency') is worth 0 while leaks_to_die (VOD-NA-LIFE-01's
# ceil((生命 + 护盾) / (1 + 恋心草))) ≤ 3; unknown 凶戾 cells count their 紧急 candidate as 0.  An ending-required fight
# (battle_fight_skip 'must', flags.ending_required_stages, the boss) is still fought.  It adds to USER-EM-01 /
# M-USER-EM-02 / VOD-XL-EM-01 / VOD-NA-LIFE-01 (all unchanged).  Three-floor caves keep the old rules (the VOD's floor-3
# 黑潭 / 余径 紧急 at life 7–8 were won).
PH_EM01_ON = True               # test switch: VOD-PH-EM-01 F4+ (洞内也算) leaks_to_die ≤3 → no optional 紧急作战
PH_EM01_FLOOR = 4
PH_EM01_LEAKS = 3
PH_EM01_CITES = ["VOD-PH-EM-01", "Q-PH-01", "user 2026-11-14 「Yes, skip at ≤3 leaks」",
                 "pharmarcist BV1npW16tEHp 1:11:57–1:26:22", "pharmarcist BV1npW16tEHp 59:37–1:07:08"]


def ph_outer_floor(ctx: T.Ctx, floor: Optional[int]) -> Optional[int]:
    """The real floor: inside a 黑潭 / 洞 (ark 第7层 未萌生的摇篮) the floor it was entered from (the highest floor < 7
    the run has a memory of); None when unknown."""
    from bfpilot import policy_loot as _L                # lazy (policy_loot is a leaf policy module)
    f = floor if isinstance(floor, int) and not isinstance(floor, bool) else ctx.state.floor
    if not isinstance(f, int):
        return None
    if _L.in_cave(ctx, f):
        outer = [int(k) for k in (ctx.state.floors or {}) if str(k).isdigit() and int(k) < _L.PH_CAVE_FLOOR]
        return max(outer) if outer else None
    return f


def ph_em01_reason(ctx: T.Ctx, floor: Optional[int]) -> Optional[str]:
    if not PH_EM01_ON:
        return None
    fl = ph_outer_floor(ctx, floor)
    if fl is None or fl < PH_EM01_FLOOR:
        return None
    k = pe.leaks_to_die(ctx.state)
    if k is None or k > PH_EM01_LEAKS:
        return None
    from bfpilot import policy_loot as _L
    life, sh = pe._life_shield(ctx.state) or (0, 0)
    where = "洞里(四层起)" if _L.in_cave(ctx, floor) else f"{fl}层"
    return (f"{where}剩余漏怪 {k} ≤{PH_EM01_LEAKS}（目标生命 {life} + 护盾 {sh}，恋心草 {pe.lovegrass_held(ctx.state)}；"
            f"VOD-PH-EM-01 / 用户 11-14）")


def ph_em01_required(gn: GNode, ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> bool:
    """An ending-required 紧急作战: the battle_fight_skip verdict is 'must', or flags.ending_required_stages names it."""
    stage = gn.detail.name if gn.detail is not None else None
    if not stage:
        return False
    req = (ctx.state.flags or {}).get("ending_required_stages") or []
    if any(pe.norm(str(x)) and pe.norm(str(x)) in pe.norm(stage) for x in req):
        return True
    _v, why = battle_verdict(floor, stage, ctx, _node_vars(gn, vars) if vars is not None else None)
    return ": must" in why


def ph_em01_zero(ctx: T.Ctx, vars: Optional[dict]) -> set:
    return {"emergency"} if ph_em01_reason(ctx, (vars or {}).get("floor")) else set()


def ph_em01_veto(gn: GNode, ctx: T.Ctx, vars: Optional[dict]) -> Optional[str]:
    if gn.kind in (K.NARROW, K.BOSS, K.BOSS_UNSEEN) or "emergency" not in _policy_keys(gn, vars):
        return None
    floor = (vars or {}).get("floor")
    why = ph_em01_reason(ctx, floor)
    if not why or ph_em01_required(gn, ctx, floor, vars):
        return None
    return f"{why} → 不进可以不打的紧急作战（结局要打的照打）"


def na_life01_shop_bonus(gn: GNode, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    if gn.kind != K.SECRET_SHOP or gn.visited:
        return 0.0, ""
    kill = pe.one_leak_kills(ctx, (vars or {}).get("floor"))
    n = pe.lovegrass_held(ctx.state)
    if not kill or n <= 0:
        return 0.0, ""
    return NA_LIFE01_SHOP_BONUS, f"{kill}: 先进黄店卖掉 {n} 件恋心草 +{NA_LIFE01_SHOP_BONUS:g}"


def no_waste_caps(ctx: T.Ctx, vars: Optional[dict]) -> dict[str, tuple[float, str]]:
    """user 2026-11-11 no wasted nodes (「不要浪费自己走过的和要走的每个节点」): policy key → (cap, why) for the node
    types whose decision on arrival is already known to be a pure decline (no_wasted_nodes.node_caps rows: 误入奇境
    not allowed in, 狭路 fight not allowed, 应急助力 without the cash for a 六星, 失与得 with nothing to swap).  Such a
    node is worth its pass-through value only.  Applied AFTER every node_value modifier (a later set_min / add of
    another overlay cannot lift it) and inside unknown_prior's candidate average."""
    cfg = pe.no_waste_cfg(ctx.pd)
    out: dict[str, tuple[float, str]] = {}
    v = vars or {}
    for r in cfg.get("node_caps") or []:
        if not isinstance(r, dict) or not r.get("if"):
            continue
        ok, _miss = pe.cond(r.get("if"), ctx, v)
        if not ok:
            continue
        cap = float(r.get("set_max", cfg.get("decline_value", 1)))
        nodes = r.get("node")
        for k in ([nodes] if isinstance(nodes, str) else list(nodes or [])):
            if k not in out or cap < out[k][0]:
                out[k] = (cap, f"{r.get('id', 'U-NW')}: {r.get('why', '到了也只会离开')}")
    return out


def _route_nodes_row(mid: Optional[str]) -> bool:
    # M-BH-* (45_baihui_series) are learning-record rows like M-RN-*: they never lift an earlier set 0 (M-19 …).
    # Adversarial verify 2026-11-13: so are the appended overlay rows M-UT-* (88 实托邦: M-UT-SOIL-02 +10 lifted an
    # M-15 五层低藏局 battle veto) and M-PW-* (46 pending wiring: M-PW-03 地质调查 +10 lifted M-08 生命≤7 据点,
    # M-PW-02 set_min 60 lifted M-19 最后一点行动力不进商店)
    return str(mid or "").startswith(("M-RN-", "M-BH-", "M-UT-", "M-PW-", "M-XL2-"))   # M-XL2: overlay 89c (血狼 XL2)


_VETO_MARK = re.compile(r"宏观规划避开|M-1[69]:[^;]*→0(?![0-9.])|红雾")


def _vetoed_why(why: str) -> bool:
    """node_value_why's reason says a rule vetoed the node (not merely 'no value'): 宏观 avoid.never, M-16 红雾 / M-19
    set 0 (_triage G12)."""
    return bool(_VETO_MARK.search(why or ""))


def node_value(gn: GNode, ctx: T.Ctx, *, vars: Optional[dict] = None, steps: Optional[int] = None) -> float:
    return node_value_why(gn, ctx, vars=vars, steps=steps)[0]


def _node_vars(gn: GNode, vars: Optional[dict]) -> dict:
    """Per-node vars on top of the floor vars: adjacent_to_start (M-CIV-09), remnant_with_explorer (余径作战 with
    the explorer alive, AU-90/91 conds of battle_fight_skip), known_dance (CIV gate 3)."""
    v = dict(vars or {})
    v["battle_before_encounter"] = gn.kind == K.BATTLE and gn.cell in (v.get("_battle_before_encounter") or ())
    adj = v.get("_adjacent_cells")
    if adj is not None:
        v["adjacent_to_start"] = gn.cell in adj
    if gn.cell in (v.get("_remnant_cells") or ()):
        if v.get("remnant_with_explorer") is None:
            v["remnant_with_explorer"] = v.get("target_ending") == "IV" and not v.get("explorer_dead")
    elif v.get("remnant_with_explorer") is None and v.get("_remnant_cells"):
        v["remnant_with_explorer"] = False      # only once the region is known: an unmarked cell stays unknown
    name = gn.detail.name if gn.detail is not None else ""
    v["known_dance"] = pe.norm(name) == pe.norm(pe.DANCE_TITLE)
    # chunk 6 (M-RN-21): always a bool, so an unread 理想源 name (stage None = missing in cond) still gets the bonus
    v["utopia_source_is_cobble"] = v.get("utopia_source_stage") == "圆石技艺"
    # route_nodes integration 2026-11-11
    v["_remnant_node"] = gn.cell in (v.get("_remnant_cells") or ())           # battle_verdict: next floor's maps
    if gn.kind == K.EMERGENCY:
        v["emergency"] = True                   # 紧急版 conds (暴力押运 / 取景胜地 / battle_emergency_variant)
    elif gn.kind in (K.BATTLE, K.SETTLEMENT):
        v["emergency"] = False
    v["stage_known"] = bool(name)                                              # M-RN-03 / M-RN-09 「盲进」
    v["autopsy_node"] = AUTOPSY_NAME in _node_text(gn) or gn.cell == v.get("_autopsy_cell")   # M-RN-13
    v["utopia_node"] = gn.cell in (v.get("_utopia_cells") or ())                       # M-RN-13
    rng = v.get("_utopia_range_cells")                                         # v10 UT-12: None = range unknown
    v["in_utopia_range"] = (gn.cell in rng or v["utopia_node"]) if rng else None   # the 理想源 counts as inside
    if v["in_utopia_range"] is False and v.get("_utopia_partial_range"):
        v["in_utopia_range"] = None
    v["autopsy_candidate"] = gn.cell == v.get("_autopsy_cell")                 # M-RN-04 / M-RN-05
    vb = v.get("_view_battle_cells")
    if vb is not None and v.get("need_view_of_adjacent_unknown") is None:
        v["need_view_of_adjacent_unknown"] = gn.cell in vb                    # M-26
    # route_nodes chunk 3 (2026-11-11)
    v["in_remnant"] = v["_remnant_node"]                                       # M-RN-25 / M-RN-26
    vt = v.get("_visited_types")
    if vt is not None:
        pk = T.KIND_INFO[gn.kind].policy_key if gn.kind in T.KIND_INFO else None
        v["new_node_type"] = bool(pk) and pk not in vt                         # M-RN-28 (翎樱 地质调查)
    v["resident_on_keep_node"] = gn.cell in (v.get("_keep_resident_cells") or ())   # M-RN-27
    return v


def is_utopia_cell(gn: GNode, vars: Optional[dict]) -> bool:
    return bool(vars) and gn.cell in (vars.get("_utopia_cells") or ())


def crossroads_bonus(gn: GNode, ctx: T.Ctx, vars: Optional[dict]) -> float:
    """route_hints.crossroads (awsdf9 BV1nHYc6XEFF P3 4.1 / 商店队 B2-4① / 三档汇总 §F): floors 2–5, while the
    high-value nodes are still hidden (route_hints.crossroads.if), a cell next to ≥min_hidden unknown 诡秘 lights them
    up → + bonus_per_hidden_neighbour each (capped).  Only on a cell that already has a value (never makes a skipped
    fight worth entering).  0 when the data is missing or the condition is not known True."""
    v = vars or {}
    cfg = pe.pd_get(ctx.pd, "route_hints.crossroads", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return 0.0
    cfg = {**CROSSROADS_DEFAULT, **cfg}
    if v.get("floor") not in (cfg.get("floors") or []):
        return 0.0
    n = int((v.get("_hidden_nb") or {}).get(gn.cell, 0) or 0)
    if n < int(cfg.get("min_hidden") or 2):
        return 0.0
    ok, _miss = pe.cond(cfg.get("if"), ctx, v) if cfg.get("if") else (True, [])
    if not ok:
        return 0.0
    return float(min(n * float(cfg["bonus_per_hidden_neighbour"]), float(cfg["max_bonus"])))


def item_entry_cells(g: FloorGraph, values: dict, ctx: T.Ctx) -> frozenset:
    """Valued, unvisited 作战 / 紧急 cells whose stage is in route_hints.item_entry_battles (熄日 is the boss: exits),
    while holding an 攻速概念体 and concept_item_entry (user opt-in + a move item)."""
    if not any(pe.holds(ctx.state, c) for c in ATTACK_SPEED_CONCEPTS) or not concept_item_entry(ctx):
        return frozenset()
    names = [pe.norm(n) for n in pe.pd_get(ctx.pd, "route_hints.item_entry_battles", []) or [] if n]
    out = set()
    for c in values:
        gn = g.nodes.get(c)
        if gn is None or gn.visited or gn.kind not in (K.BATTLE, K.EMERGENCY) or gn.detail is None:
            continue
        stage = pe.norm(gn.detail.name or "")
        if stage and any(n and n in stage for n in names):
            out.add(c)
    return frozenset(out)


def hound_leak_reserve(g: FloorGraph, values: dict, ctx: T.Ctx, vars: dict) -> Optional[tuple[int, str]]:
    """route_hints.hound_leak_ap (round2_机制数值 §A-6 金乌地脉 2 票): from N14 every 猎犬 leaked in a fight costs 1
    more AP.  Hounds are only in ordinary / 紧急 fights under the 黑流地脉 实托邦 (§B-2 隐藏组) or in a listed stage
    (猎犬病原).  While such a fight is still valued on this floor, keep extra_reserve AP at the exit so a leak cannot
    zero the AP away from an exit (= 强制追猎).  None = rule silent."""
    cfg = pe.pd_get(ctx.pd, "route_hints.hound_leak_ap", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    cfg = {**HOUND_LEAK_DEFAULT, **cfg}
    diff = vars.get("difficulty")
    if not isinstance(diff, int) or diff < int(cfg["min_difficulty"]):
        return None
    st = ctx.state
    tide = (vars.get("utopia_theme") == "黑流地脉" and vars.get("utopia_present") is not False
            and not vars.get("utopia_cleared")) or bool(st.flags.get("utopia_黑流地脉"))
    names = [pe.norm(n) for n in cfg.get("stages") or [] if n]
    rng = vars.get("_utopia_range_cells") or set()          # v10 UT-12: hounds only in the affected nodes
    src = vars.get("_utopia_cells") or set()
    hit = []
    for c in values:
        gn = g.nodes.get(c)
        if gn is None or gn.visited or gn.kind not in (K.BATTLE, K.EMERGENCY):
            continue
        stage = pe.norm(gn.detail.name if gn.detail is not None and gn.detail.name else "")
        if (tide and (not rng or c in rng or c in src)) or (stage and any(n in stage for n in names)):
            hit.append(c)
    if not hit:
        return None
    n = int(cfg["extra_reserve"])
    return n, (f"N{diff}: 每漏 1 只猎犬再扣 1 行动力 → 出口多留 {n} 点(round2 §A-6 金乌地脉; "
               f"{'黑流地脉' if tide else '猎犬关'})")


def _hound_tide(ctx: T.Ctx, vars: dict) -> bool:
    return bool((vars.get("utopia_theme") == "黑流地脉" and vars.get("utopia_present") is not False
                 and not vars.get("utopia_cleared")) or ctx.state.flags.get("utopia_黑流地脉"))


def hound_leak_ap_cost(g: FloorGraph, values: dict, ctx: T.Ctx, vars: dict) -> dict:
    """route_hints.hound_leak_ap.expected_leak (金乌 BV1L3hG6GEkA P20 未来见闻 −8 / P25 不解之缘 −2 / 暴力押运 −1):
    from N14 each leaked 猎犬 costs per_dog AP, so a valued 黑流地脉 fight of a listed map costs its expected leak in AP
    on top of the walk.  {cell: −AP} for route ap_bonus_cells (the planner never lets it zero the AP: R-F-12)."""
    cfg = pe.pd_get(ctx.pd, "route_hints.hound_leak_ap", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return {}
    leak = cfg.get("expected_leak") or {}
    if not isinstance(leak, dict) or not leak:
        return {}
    diff = vars.get("difficulty")
    if not isinstance(diff, int) or diff < int(cfg.get("min_difficulty", HOUND_LEAK_DEFAULT["min_difficulty"])):
        return {}
    if not _hound_tide(ctx, vars):
        return {}
    per = int(cfg.get("per_dog", 1) or 1)
    kinds = {K.EMERGENCY} if "紧急" in (cfg.get("expected_leak_kinds") or ["紧急"]) else set()
    if "普通" in (cfg.get("expected_leak_kinds") or []):
        kinds.add(K.BATTLE)
    out = {}
    rng = vars.get("_utopia_range_cells") or set()          # v10 UT-12: hounds only in the affected nodes
    src = vars.get("_utopia_cells") or set()
    for c in values:
        gn = g.nodes.get(c)
        if gn is None or gn.visited or gn.kind not in kinds or gn.detail is None or not gn.detail.name:
            continue
        if rng and c not in rng and c not in src:
            continue
        name = pe.norm(gn.detail.name)
        n = next((int(v) for k, v in leak.items() if pe.norm(k) and pe.norm(k) in name), 0)
        if n > 0:
            out[c] = -n * per
    return out


POLICY_WALK_DEFAULT = {
    "改良": {"unit": "源石锭", "amount": 2, "penalty_by_floor": {"1": 6, "2": 6, "3": 6, "4": 3, "5": 3, "6": 3}},
    "修正": {"unit": "护盾", "amount": 1, "penalty": 15, "penalty_low_life": 25, "low_life": 7},
    "激进": {"unit": "生命", "amount": 1, "penalty": 20, "penalty_low_life": 40, "low_life": 7},
    "增益": {"unit": "估价", "bonus_per_goods": 3},
}


def _policy_walk_cfg(ctx: T.Ctx, pol: str) -> dict:
    base = dict(POLICY_WALK_DEFAULT.get(pol) or {})
    over = pe.pd_get(ctx.pd, f"utopia.policy_walk_cost.{pol}", None)
    if isinstance(over, dict):
        base.update(over)
    if pol == "修正":                     # v10 UT-10: the legacy key (overlay 10 walk_shield_cost) may still set these
        legacy = pe.pd_get(ctx.pd, "utopia.walk_shield_cost", None)
        if isinstance(legacy, dict) and not isinstance(over, dict):
            for k in ("penalty", "penalty_low_life", "low_life"):
                if isinstance(legacy.get(k), (int, float)):
                    base[k] = legacy[k]
    return base


def civ_policy_immune(ctx: T.Ctx) -> bool:
    """文明开化 with 顶冠 (squad_band ≥1 or lifegame 顶冠) is immune to 方针 (融合总手册 L1327, UT-09 / UT-29)."""
    if squad_profile(ctx) != CIV:
        return False
    fl = ctx.state.flags or {}
    band = fl.get("squad_band")
    if isinstance(band, int) and not isinstance(band, bool) and band >= 1:
        return True
    try:
        from bfpilot import profiles as PF
        return bool(PF.lifegame_has(fl, "顶冠"))
    except Exception:                          # noqa: BLE001
        return False


def held_goods_count(ctx: T.Ctx) -> int:
    """自然物 held (增益 方针: 自然物估价 +2 per affected node)."""
    names = set()
    try:
        names = {pe.norm(n) for n in (MP.cfg(ctx).get("goods_parts") or {})}
    except Exception:                          # noqa: BLE001
        names = set()
    n = 0
    for p in ctx.state.parts or []:
        cat = str(getattr(p, "category", "") or "")
        if "自然" in cat or pe.norm(p.name) in names:
            n += 1
    return n


def utopia_policy_walk_cost(g: FloorGraph, ctx: T.Ctx, floor: Optional[int], u: "UtopiaInfo", vars: dict
                            ) -> tuple[dict, str, str]:
    """v10 UT-09 / UT-10 (blackflow.md §4.4 方针表; run 24 F3 23→21 锭): every affected node entered (walk path + item
    landing, never the 理想源 itself, nothing after it is cleared) costs the 方针: 改良 −2 锭, 修正 −1 护盾, 激进 −1 生命.
    Returns ({cell: penalty} for route walk_penalty, note, unit).  增益 is a value bonus (UT-09 ④), not a penalty.
    Nothing below N6, once cleared, or for 文明开化 with 顶冠 (immune to 方针)."""
    if floor is None or u.cleared or u.policy is None:
        return {}, "", ""
    pol = u.policy
    diff = _utopia_difficulty(ctx)
    if diff is not None and diff < int(pe.pd_get(ctx.pd, "utopia.policy_from_difficulty",
                                                   UTOPIA_POLICY_FROM_DIFFICULTY) or 6):
        return {}, "", ""
    if civ_policy_immune(ctx):
        return {}, f"第{floor}层方针{pol}: 文明开化顶冠免疫方针, 不计路过代价(融合总手册)", ""
    cfg = _policy_walk_cfg(ctx, pol)
    unit = str(cfg.get("unit") or "")
    if pol == "增益":
        return {}, f"第{floor}层方针增益: 途经受影响节点自然物估价+2(范围内节点加分)", unit
    if pol == "改良":
        pbf = cfg.get("penalty_by_floor") or {}
        per = float(pbf.get(str(floor), pbf.get(floor, 3)) if isinstance(pbf, dict) else 3)
        cash = vars.get("cash") if vars.get("cash") is not None else getattr(ctx.state, "ingots", None)
        if isinstance(cash, (int, float)) and cash < int(cfg.get("amount", 2) or 2):
            per /= 2.0                                     # nothing left to lose
    else:
        life = pe.life_for_rules(ctx.state)
        low = isinstance(life, int) and life <= int(cfg.get("low_life", 7))
        per = float(cfg.get("penalty_low_life" if low else "penalty", 15))
    amount = cfg.get("amount", 1)
    cells = {c: per for c in u.range_cells if c in g.nodes and c != g.player and c not in u.source_cells}
    head = (f"第{floor}层{u.theme or '实托邦'}{u.phase or ''} 方针{pol}: 途经受影响的节点{unit} −{amount}"
            + ("(范围按理想源推算)" if u.range_derived else ""))
    if not cells:
        return {}, head + "(影响范围还没读到, 看节点面板 / scout; 能绕就绕, 先清理想源)", unit
    return cells, head + f" → 已计入路线({len(cells)} 格, 先清理想源可解除; blackflow.md §4.4)", unit


def walk_shield_cost(g: FloorGraph, ctx: T.Ctx, floor: Optional[int], u: "UtopiaInfo", vars: dict
                     ) -> tuple[dict, str]:
    """Kept for callers of the old name: the 方针 cost (v10 UT-09 generalises it)."""
    cells, note, _unit = utopia_policy_walk_cost(g, ctx, floor, u, vars)
    return cells, note


def lookout_radius(ctx: T.Ctx) -> Optional[tuple[int, int]]:
    """Manhattan radii (before, after stepping on) of a 羽瞰点 from ap_sources reveal_radius (cells 4/12/24 =
    radius 1/2/3, a diamond of 2r(r+1) cells).  None when the difficulty / data is unknown."""
    rv = lookout_reveal(ctx)
    if not rv:
        return None
    out = []
    for n in rv:
        r = next((r for r in range(1, 6) if 2 * r * (r + 1) >= n), 5)
        out.append(r)
    return out[0], out[1]


def lookout_bonus(gn: GNode, ctx: T.Ctx, vars: Optional[dict]) -> float:
    """route_hints.lookout_reveal_bonus (round2_机制数值 §D-5, 里雪生成): an unvisited 羽瞰点 that would light ≥min
    fog cells (Manhattan ≤ the after-entry radius) is worth per_unseen each (capped) — 用来判断踩上去能不能照出要找的
    未知格.  Only adds to a cell that already has a value; 0 when the data is missing."""
    if gn.kind != K.LOOKOUT or gn.visited:
        return 0.0
    if GR_LOOKOUT_RESIDENT_ON and gn.badge == "兽头":
        return 0.0     # GR-LOOKOUT-RES (R-F-60 / C01-45): beating the resident on it → this 羽瞰点 no longer reveals
    v = vars or {}
    cfg = pe.pd_get(ctx.pd, "route_hints.lookout_reveal_bonus", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return 0.0
    cfg = {**LOOKOUT_BONUS_DEFAULT, **cfg}
    if v.get("floor") not in (cfg.get("floors") or []):
        return 0.0
    n = int((v.get("_lookout_unseen") or {}).get(gn.cell, 0) or 0)
    if n < int(cfg.get("min_unseen") or 2):
        return 0.0
    return float(min(n * float(cfg["per_unseen"]), float(cfg["max_bonus"])))


def shop_funding_penalty(gn: GNode, ctx: T.Ctx, vars: Optional[dict]) -> Optional[tuple[float, str]]:
    """user 2026-11-11 17:20 (R-SH-33, shops.shop_funding.node_value): cash + sellable parts (policy_shop.
    funding_capacity) < the cheapest worthwhile item such a shop likely has → (mult, why).  Never 0: a shop still
    buys our parts.  None when the cash or a sell price is unknown, or the data is missing."""
    cfg = pe.pd_get(ctx.pd, "shops.shop_funding", None)
    nv = cfg.get("node_value") if isinstance(cfg, dict) and cfg.get("enabled", True) else None
    cash = (vars or {}).get("cash")
    if not isinstance(nv, dict) or not isinstance(cash, int):
        return None
    kind = "strange" if gn.kind == K.STRANGE_SHOP else "secret"
    low = (nv.get("likely_min_price") or {}).get(kind)
    if low is None:
        return None
    try:
        from bfpilot import policy_shop as PS             # lazy: policy_shop imports policy_nodes lazily too
        sell = PS.funding_capacity(ctx, (vars or {}).get("floor"), kind)
    except Exception:                                   # noqa: BLE001 - an extra rule never breaks the route
        return None
    if sell is None or cash + sell >= int(low):
        return None
    mult = float(nv.get("mult", 0.8))
    return mult, (f"现金{cash}+可卖零件{sell}<{low}(这类店最便宜的值得买的): ×{mult:g}"
                  f"(用户 2026-11-11 17:20 进店要带够钱, R-SH-33)")


FLAT_PRIORITY_KEYS = {"wonderland": "误入奇境", "settlement": "居民据点",
                      "forward_step": "先行一步"}        # user 2026-11-14 「这样明显收益最高」 (overlay 99d)
PRIORITY_KEYS = ("strange_merchant", "secret_merchant", *FLAT_PRIORITY_KEYS, "narrow")
PRIORITY_KINDS = (K.STRANGE_SHOP, K.SECRET_SHOP, K.WONDERLAND, K.SETTLEMENT, K.NARROW)
COLLECT_CHECKPOINT_KEY = "vod_economy.collect_checkpoints"
GR_CHECKPOINT_ALL_ON = True             # 2026-11-15 GUIDE-RECHECK GR-CHECKPOINT (non-多边 squads: F4 < 50 藏)
GR_CHECKPOINT_TARGETS = {"4": 50}


def collect_checkpoint_bonus(key: Optional[str], ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    """VOD-ECON-CP-01 (收藏品方法_VOD综合_2026-11-13 §0 / §2-5; 青岛萌香 层末 38 / 77 / ~99, run 25 6 / 8 / 9): 多边贸易
    floors 3–5 whose collectible count (HUD) is still below the floor's end target (30 / 50 / 80) → 诡意行商 / 误入奇境 /
    狭路相逢 get vod_economy.collect_checkpoints.bonus.  (0, "") when silent."""
    cfg = pe.pd_get(ctx.pd, COLLECT_CHECKPOINT_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False or not key:
        return 0.0, ""
    b = (cfg.get("bonus") or {}).get(key)
    if not isinstance(b, (int, float)) or isinstance(b, bool) or b <= 0:
        return 0.0, ""
    prof = cfg.get("profile")
    floor = (vars or {}).get("floor")
    targets = cfg.get("targets") or {}
    tag = "VOD-ECON-CP-01 多边进度落后"
    trade_squad = prof == "多边贸易" and "多边贸易" in (ctx.state.squad_name or "")
    if prof and squad_profile(ctx) != prof and not trade_squad:
        if not GR_CHECKPOINT_ALL_ON:
            return 0.0, ""
        # GR-CHECKPOINT (audit C §3 方法8, MR-153 「四层末约 50 藏」 / 金乌 MR-036): every other squad gets the F4 line
        targets, tag = GR_CHECKPOINT_TARGETS, "GR-CHECKPOINT MR-153 / MR-036 四层末 50 藏"
        if key == "strange_merchant" and isinstance(floor, int):
            try:
                from bfpilot import policy_shop as PS             # 文明开化 F2–F4 leaves the 诡意行商 (CIV-70)
                if PS._strange_skip_reason(int(floor), ctx):
                    return 0.0, ""
            except Exception:                                   # noqa: BLE001
                pass
    tgt = targets.get(str(floor)) if floor is not None else None
    if not isinstance(tgt, (int, float)) or isinstance(tgt, bool):
        return 0.0, ""
    have = relic_count(ctx)
    if have >= tgt:
        return 0.0, ""
    return float(b), f"收藏品 {have} < 第{floor}层层末目标 {tgt:g} → +{b:g}({tag})"


def user_priority_bonus(key: Optional[str], ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    """user_priority (overlay 95b) + the 多边 collectible checkpoints (VOD-ECON-CP-01, overlay 89e).  (bonus, note)."""
    b1, n1 = _user_priority_bonus(key, ctx, vars)
    try:
        b2, n2 = collect_checkpoint_bonus(key, ctx, vars)
    except Exception:                                   # noqa: BLE001 - an extra rule never breaks the route
        b2, n2 = 0.0, ""
    try:
        b3, n3 = wonderland_cash_bonus(key, ctx, vars)   # VOD-PD-WL-01 (overlay 89j)
    except Exception:                                   # noqa: BLE001 - an extra rule never breaks the route
        b3, n3 = 0.0, ""
    b4, n4 = 0.0, ""
    if WIN_TAZU_PORTAL_ON and key == "wonderland" and "踏足" in str(ctx.state.squad_name or "") \
            and (vars or {}).get("floor") in (3, 4, 5):
        # WIN-TAZU-PORTAL (VOD-PM-TR-01 飘渺 BV1f7WD6KEwu 踏足遍历 结局Ⅳ 151 藏, won: 溯源 planned on every floor 3–5)
        b4, n4 = WIN_TAZU_PORTAL_BONUS, f"踏足遍历三到五层：溯源 / 误入奇境 +{WIN_TAZU_PORTAL_BONUS:g}(WIN-TAZU-PORTAL 飘渺)"
    if b2 <= 0 and b3 <= 0 and b4 <= 0:
        return b1, n1
    return b1 + max(b2, 0.0) + max(b3, 0.0) + b4, "; ".join(
        x for x in (n1, n2 if b2 > 0 else "", n3 if b3 > 0 else "", n4) if x)


WIN_TAZU_PORTAL_ON = True               # WIN-TAZU-PORTAL (2026-11-15 winners' adoption; 踏足遍历 only)
WIN_TAZU_PORTAL_BONUS = 30.0


# VOD-PD-WL-01 (幻术杯 皮丶蛋丶丶 BV1BHWa6DEoq 2:48:36–3:03:16: 五层带 292 锭进误入奇境 → 奇境里两家诡意行商 +48, 三次奇境
# 共 +64 藏): 误入奇境 with cash ≥ cash_min (floor overrides cash_min_by_floor) gets bonus on top of the user's +25
# (overlay 95b).  The life gate stays: the bonus needs life ≥ min_life (H-06 / the portal rows' 生命 >7), and like every
# user_priority part it is only added to a node that still has a value (portal gates / 雾色 / 不浪费节点 zero it first).
WONDERLAND_CASH_KEY = "vod_pd.wonderland_cash"
WONDERLAND_CASH_ON = True               # module switch (old exact tests patch it off)


def wonderland_cash_bonus(key: Optional[str], ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    if not WONDERLAND_CASH_ON or key != "wonderland":
        return 0.0, ""
    cfg = pe.pd_get(ctx.pd, WONDERLAND_CASH_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return 0.0, ""
    floor = (vars or {}).get("floor")
    if floor not in (cfg.get("floors") or []):
        return 0.0, ""
    cash = (vars or {}).get("cash")
    if cash is None:
        cash = getattr(ctx.state, "ingots", None)
    if not isinstance(cash, (int, float)) or isinstance(cash, bool):
        return 0.0, ""
    need = (cfg.get("cash_min_by_floor") or {}).get(str(floor), cfg.get("cash_min", 100))
    if not isinstance(need, (int, float)) or cash < need:
        return 0.0, ""
    life = pe.life_for_rules(ctx.state)
    if not isinstance(life, int) or life < (1 if pe.WIN_LIFE_OFF_ON else int(cfg.get("min_life", 8))):
        return 0.0, ""            # WIN-LIFE-01: 皮丶蛋丶丶 #21 entered the 奇境 at life 1 → any known life
    b = float(cfg.get("bonus", 0) or 0)
    if b <= 0:
        return 0.0, ""
    return b, (f"带着 {int(cash)} 锭(≥{need:g}) → 误入奇境 +{b:g}(VOD-PD-WL-01 皮丶蛋丶丶 五层 292 锭进奇境两家绿店 +48)")


GR_CIV_RICH_SKIP_ON = True      # 2026-11-15 GUIDE-RECHECK GR-CIV-RICH (overlay 95b rich_shop off where CIV-70 skips)


def _user_priority_bonus(key: Optional[str], ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    """user 2026-11-13 (run 25 F5, 63 锭 and the route skipped the 诡意行商): 「在源石锭充足的时候强烈提升商店的优先级」
    「同时也要提升误入奇境的优先级」 (user_priority, overlay 95b).  Returns (bonus, note) for one policy key; (0, "")
    when the rule is silent.  The caller adds it only to a node that still has a value and is not a known decline."""
    v = vars or {}
    floor = v.get("floor")
    if key in ("strange_merchant", "secret_merchant"):
        cfg = pe.pd_get(ctx.pd, "user_priority.rich_shop", None)
        if not isinstance(cfg, dict) or cfg.get("enabled") is False or floor not in (cfg.get("floors") or []):
            return 0.0, ""
        if GR_CIV_RICH_SKIP_ON and key == "strange_merchant" and isinstance(floor, int):
            # GR-CIV-RICH (user 2026-11-15 「金乌: skip it」): 文明开化 F2–F4 leaves a 诡意行商 without buying
            # (policy_shop._strange_skip_reason, CIV-70) → no rich-shop pull there; power_short → the shop is used again
            try:
                from bfpilot import policy_shop as PS             # lazy (policy_shop imports policy_nodes lazily)
                if PS._strange_skip_reason(int(floor), ctx):
                    return 0.0, ""
            except Exception:                                   # noqa: BLE001 - an extra rule never breaks the route
                pass
        cash = v.get("cash") if v.get("cash") is not None else getattr(ctx.state, "ingots", None)
        if not isinstance(cash, (int, float)) or isinstance(cash, bool):
            return 0.0, ""
        funds, sell = int(cash), None
        if cfg.get("count_sellable", True):
            try:
                from bfpilot import policy_shop as PS             # lazy (policy_shop imports policy_nodes lazily)
                sell = PS.funding_capacity(ctx, floor, "strange" if key == "strange_merchant" else "secret")
            except Exception:                                   # noqa: BLE001 - an extra rule never breaks the route
                sell = None
            if isinstance(sell, int) and sell > 0:
                funds += sell
            else:
                sell = None
        bonus = 0.0
        for row in (cfg.get("tiers") or {}).get(key) or []:
            try:
                need, b = float(row[0]), float(row[1])
            except (TypeError, ValueError, IndexError):
                continue
            if funds >= need and b > bonus:
                bonus = b
        if bonus <= 0:
            return 0.0, ""
        src = f"现金{int(cash)}" + (f"+可卖零件{sell}" if sell else "")
        return bonus, f"源石锭充足({src}={funds}) → 商店 +{bonus:g}(用户 2026-11-13 强烈提升商店优先级)"
    if key in FLAT_PRIORITY_KEYS:                 # 误入奇境 / 居民据点 (「提高居民据点的权重」 user 2026-11-13)
        cfg = pe.pd_get(ctx.pd, f"user_priority.{key}", None)
        if not isinstance(cfg, dict) or cfg.get("enabled") is False or floor not in (cfg.get("floors") or []):
            return 0.0, ""
        if key == "settlement":                   # M-08 / H-06: life ≤7 never goes to a 据点, so no bonus either
            life = pe.life_for_rules(ctx.state)
            if not isinstance(life, int) or life < settlement_min_life(ctx):
                return 0.0, ""
        b = float(cfg.get("bonus", 0) or 0)
        what = FLAT_PRIORITY_KEYS[key]
        return (b, f"{what} +{b:g}(用户 2026-11-13 提升{what}优先级)") if b > 0 else (0.0, "")
    return 0.0, ""


def utopia_dog_maps(ctx: T.Ctx) -> list:
    maps = pe.pd_get(ctx.pd, "formation_templates.utopia_dog_maps.maps", None) \
        or pe.pd_get(ctx.pd, "battle_tips.utopia_dog_maps.maps", None)
    return list(maps) if isinstance(maps, (list, tuple)) else ["暴力押运", "未来见闻", "命运共享", "同域共存", "不解之缘",
                                                               "安魂节起义", "选边站", "长刀寒夜"]


def strong_team(ctx: T.Ctx, vars: Optional[dict]) -> bool:
    """flags.strong_team (user) or ≥3 精二 in the squad."""
    v = vars or {}
    if v.get("strong_team") or (ctx.state.flags or {}).get("strong_team"):
        return True
    e2 = v.get("e2_count")
    if not isinstance(e2, int):
        e2 = sum(1 for o in ctx.state.squad or [] if o.promoted and not getattr(o, "hired", False))
    return e2 >= 3


def utopia_dog_source(stage: Optional[str], ctx: T.Ctx, vars: Optional[dict]) -> bool:
    """v10 UT-13: the 黑流地脉 理想源 is a map with hounds on the field at the start and the team is not strong."""
    v = vars or {}
    if v.get("utopia_theme") != "黑流地脉" or v.get("utopia_cleared") or not stage:
        return False
    nm = pe.norm(stage)
    if not any(pe.norm(m) and pe.norm(m) in nm for m in utopia_dog_maps(ctx)):
        return False
    return not strong_team(ctx, v)


COBBLE_STAGE = "圆石技艺"


def cobble_counter(ctx: T.Ctx) -> bool:
    """融合总手册 §3.7 / 03 抓位表 (圆石技艺 对策): 精二维什戴尔, or 赤刃明霄陈 with 塔露拉 / 机械师 (all 精二).
    Hired (one battle) and 先行一步 (away) members do not count."""
    e2 = {pe.norm(o.name) for o in ctx.state.squad or []
          if o.promoted and not getattr(o, "hired", False) and not getattr(o, "away", False)}
    if pe.norm("维什戴尔") in e2:
        return True
    return pe.norm("赤刃明霄陈") in e2 and bool(e2 & {pe.norm("塔露拉"), pe.norm("机械师")})


def cobble_block(floor: Optional[int], stage: Optional[str], ctx: T.Ctx) -> Optional[str]:
    """Adversarial verify 2026-11-13 (run 24 F3: 圆石技艺 one step from the start): floor 3 「圆石技艺」 is never
    fought without its counter — not as a forced transit (LRG #18) either (融合总手册 L561/L1324 「没有精二维什戴尔 /
    双核时别打、绕开或重开」, 7 票; 打不过就绕, 缺腿就重开 → the user decides, R-F-69).  Returns the reason or None."""
    if floor != 3 or not stage or COBBLE_STAGE not in str(stage) or cobble_counter(ctx):
        return None
    return ("三层「圆石技艺」没有对策核心(精二维什戴尔, 或精二赤刃明霄陈+塔露拉/机械师)不打, 也不当被迫路过的作战"
            "(融合总手册 §3.7, 7 票; 打不了就绕, 缺腿问你)")


def utopia_source_veto(stage: Optional[str], ctx: T.Ctx, vars: Optional[dict], cell=None,
                       kind: K = K.EMERGENCY) -> Optional[str]:
    """Adversarial verify 2026-11-13: a 理想源 valued before its stage name was read (scout missed it) is re-judged
    when its panel names the stage — the node_value.modifiers chain of the plan (M-17 三层圆石技艺 → 0, a profile's
    M-CIV-05 lift, M-RN-01 …) runs again with that name.  Returns the modifier notes when the 理想源 ends at ≤ 0."""
    if not stage:
        return None
    v = dict(vars or {})
    floor = v.get("floor")
    base = _base_value(ctx.pd, floor, "utopia_source")
    if base is None or base <= 0:
        return None
    c = tuple(cell) if cell else (0, 0)
    v["utopia_source_stage"] = stage
    v["utopia_source_is_cobble"] = COBBLE_STAGE in str(stage)
    v["_utopia_cells"] = set(v.get("_utopia_cells") or ()) | {c}
    gn = T.GNode(cell=c, kind=kind, label=kind.value, detail=T.NodeDetail(kind_text=kind.value, name=stage))
    val, notes = _apply_modifiers(base, gn, ctx, v)
    if val > 0:
        return None
    return " ".join(notes) or "set 0"


def utopia_danger_listed(ctx: T.Ctx, u: "UtopiaInfo") -> bool:
    """v10 UT-14: 去温栏 (all stages), 黑流地脉, 微型胶囊 中/晚期 (utopia.danger); unknown stage counts only when every
    stage of the kind is listed."""
    if not u.theme or u.cleared or u.present is False:
        return False
    dz = pe.pd_get(ctx.pd, "utopia.danger", None)
    dz = dz if isinstance(dz, dict) and dz else UTOPIA_DANGER_DEFAULT
    stages = dz.get(u.theme)
    if not isinstance(stages, (list, tuple)):
        return False
    if u.phase is None:
        return all(x in stages for x in ("初期", "中期", "晚期"))
    return T.norm_utopia_stage(u.phase) in [T.norm_utopia_stage(x) for x in stages]


def node_value_why(gn: GNode, ctx: T.Ctx, *, vars: Optional[dict] = None, steps: Optional[int] = None
                   ) -> tuple[float, str]:
    vars = vars if vars is not None else map_vars(ctx)
    if gn.detail and (gate := _pond_march_gate(vars.get("floor", ctx.state.floor), gn.detail.name,
                                              gn.kind == K.EMERGENCY, ctx)):
        return 0.0, gate
    value, why = _node_value_why(gn, ctx, vars=vars, steps=steps)
    if (not gn.visited and gn.badge != "兽头" and gn.detail
            and _talulah_emergency(ctx, gn.kind, gn.detail.name)):
        # A difficult stage is a candidate even when old squad/HP rules gave it
        # zero. Leave the planner's exit, movement, occupancy and AP checks intact.
        floor = ph_outer_floor(ctx, vars.get("floor")) or vars.get("floor")
        ordinary = _base_value(ctx.pd, floor, "battle") or 0.0
        emergency = _base_value(ctx.pd, floor, "emergency") or 0.0
        value = max(value, emergency, ordinary + 1.0)
        why = "精二塔露拉可出战，同等消耗优先紧急。原攻略评估：" + why
    return value, why


def _node_value_why(gn: GNode, ctx: T.Ctx, *, vars: dict, steps: Optional[int] = None
                    ) -> tuple[float, str]:
    floor = vars.get("floor")
    utopia = is_utopia_cell(gn, vars)
    if gn.kind == K.PLAYER or gn.kind in EXIT_KINDS:
        return 0.0, "出口/自己"
    if gn.visited:
        if gn.kind in (K.STRANGE_SHOP, K.SECRET_SHOP):           # W4 planned shop revisit (用户 2026-11-12 宏观规划)
            from bfpilot import shop_memory as _SHM                 # live 2026-11-27: the shop cell's own record gates it
            rv, rwhy = _SHM.revisit_value(gn, ctx, vars, MP.shop_revisit_value(T.KIND_INFO[gn.kind].policy_key, gn.cell,
                                                                               ctx, vars))
            hb, hwhy = hammer_shop_bonus(gn, ctx, vars)          # VOD-ZS-HM-01 + PM-EC-01: last-floor revisit
            if hb > 0 and rv < hb:
                return hb, (rwhy + "; " if rv > 0 else "") + hwhy
            return rv, rwhy
        return 0.0, "已访问"
    if (gn.kind in (K.UNSEEN, K.EMPTY) and gn.badge != FRUIT_BADGE) or (gn.kind == K.UNREAD and not utopia):
        return 0.0, "未知/空"
    if gn.kind == K.UNKNOWN_SECRET and encounter_slot(gn) and not utopia:
        identified = dataclasses.replace(gn, kind=K.ENCOUNTER)
        value, reason = node_value_why(identified, ctx, vars=vars, steps=steps)
        return value, "面板已识别结局专属不期；" + reason
    if gn.kind in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS) and not utopia:
        f6 = floor6_boss_cands(gn.kind, ctx) if gn.cell in (vars.get("_f6_boss_adj") or ()) else None
        cands, extra = f6, ""
        likely = vars.get("_likely_settlement") or set()
        if cands is None and gn.kind == K.UNKNOWN_OMINOUS and likely:
            if gn.cell in likely:
                cands, extra = ["settlement"], "; 推断这里是居民据点(route_hints.likely_settlement)"
            else:
                cands, extra = ["emergency", "battle"], "; 据点推断在别处"
        if cands is None and gn.kind == K.UNKNOWN_SECRET and T.cell_key(gn.cell) in (vars.get("_resident_trail") or ()):
            # _triage G1 (白袜 BV1eMe46HEoY / MB2-019): 居民 never walk into 黄店 / 绿店 / 狭路 / 险路尽头 / 小径 → an unknown
            # 诡秘 a resident stood on is none of those
            cands = [k for k in UNKNOWN_SECRET_CANDS if k not in RESIDENT_NEVER_ON]
            extra = "; 居民走过这格 → 不是商店 / 狭路 / 出口(_triage G1)"
        if cands is None and GR_START_ADJ_ON and gn.cell in (vars.get("_adjacent_cells") or ()):
            sa = (pe.pd_get(ctx.pd, "route_hints.start_adjacent", None) or {}).get(str(floor))
            if isinstance(sa, list) and sa:
                base_c = (list(UNKNOWN_SECRET_CANDS) if gn.kind == K.UNKNOWN_SECRET else
                          (["emergency", "battle", "settlement"] if floor != 3 else ["emergency", "battle"]))
                inter = [k for k in base_c if k in sa]
                if inter:
                    # GR-START-ADJ (手册01§2.1, AU-21 里雪, C01-13): 起点相邻节点的类型是限定的
                    cands, extra = inter, f"; 起点相邻 → 只可能是 {','.join(inter)}(route_hints.start_adjacent)"
        # 手册01 §2.2 is measured from the floor entrance, even after a jump. Its sample excludes 熄日余径.
        allowed = (vars.get("_civ_f1_secrets") or {}).get(gn.cell)
        if allowed and gn.kind == K.UNKNOWN_SECRET:
            narrowed = [k for k in allowed if cands is None or k in cands]
            if narrowed:
                cands = narrowed
                extra += "; 一层构型固定点位排除（凉笙 11:16 / 15:05 / 15:48）"
        if "_start_steps" in vars:
            steps = vars["_start_steps"].get(gn.cell)
        if gn.cell in (vars.get("_remnant_cells") or ()):
            steps = None
        weights = shop_weights(gn, ctx, vars) if gn.kind == K.UNKNOWN_SECRET else None
        distance = (vars.get("_jw_f2_distances") or {}).get(gn.cell)
        observed = distance is not None and weights is not None and gn.cell not in (vars.get("_remnant_cells") or ())
        if observed:
            steps = distance
            cands = [k for k in JW_F2_SECRET_COUNTS if cands is None or k in cands]
            weights = {k: JW_F2_SECRET_COUNTS[k][distance - 2] * weights.get(k, 1.0) for k in cands}
            extra += f"; 金乌二层示例（floor-2-01），按生成距离{distance}的二层样本计权"
        val, why = unknown_prior(gn.kind, steps, floor, ctx, seen=vars.get("_seen_counts"), cands=cands, mvars=vars,
                                 weights=weights, observed_distance=observed,
                                 caps=no_waste_caps(ctx, vars),          # user 2026-11-11 no wasted nodes
                                 zero=na_life01_zero(ctx, vars) | ph_em01_zero(ctx, vars))   # VOD-NA-LIFE-01 / PH-EM-01
        why += extra
        if gn.cell in vars.get("_forward_search", ()):
            val += 8.0
            why += "; 二层黄店后重弹簧可以免费探先行一步候选 +8"
        if f6:
            why += "; 六层 boss 四周固定(不期/作战/命运所指/诡意行商, 里雪/柏喙)"
    else:
        keys = _policy_keys(gn, vars)
        base, used = None, None
        for k in keys[::-1]:             # 兽头 badge → wandering_resident first; 理想源 / 余径 before the kind key
            base = _base_value(ctx.pd, floor, k)
            if base is None and floor == 7 and ctx.state.floor_name == "未萌生的摇篮":
                outer = ph_outer_floor(ctx, floor)
                if outer and outer != floor:
                    base = _base_value(ctx.pd, outer, k)
            if base is not None:
                used = k
                break
        extra_why = ""
        if base is None and gn.kind == K.SETTLEMENT and "settlement" in keys:
            base = settlement_goal_missing_value(ctx, floor)           # VOD-XL-RS-01: 三层表里没有据点分数
            if base is not None:
                used, extra_why = "settlement", f" (第{floor}层表里没有据点分数, 按 VOD-XL-RS-01 的 {base:g})"
        if base is None:
            return 0.0, f"第{floor}层没有 {keys} 的分数"
        if used == "emergency" and not utopia:
            cap = emergency_base_cap(ctx, floor)                     # VOD-XL-EM-01: 三层起普通紧急 ≤ 得偿所愿
            if cap is not None and base > cap:
                extra_why = f" (VOD-XL-EM-01 三层起普通紧急 {base:g}→{cap:g}, 血狼 BV18yM26MEzE 0:00)"
                base = cap
        val, why = base, f"基础{base:g}" + (" (理想源)" if utopia else "") + extra_why
        if gn.kind == K.LOOKOUT:
            rv = lookout_reveal(ctx)
            if rv:
                why += f"; 照亮 起始{rv[0]}格/走过后{rv[1]}格(白樱评论, 未核对)"
        if gn.kind in BATTLE_KINDS or gn.badge == "兽头" or utopia:
            stage = gn.detail.name if gn.detail is not None else None
            if (floor == 3 and utopia and gn.kind == K.EMERGENCY and squad_profile(ctx) == CIV
                    and stage in (None, "", "紧急作战", "未知", "?")):
                return 0.0, "文明开化三层先探明理想源关名，再决定能否打（凉笙 37:08；学集裁判09 18:24）"
            verdict, vwhy = battle_verdict(floor, stage, ctx, _node_vars(gn, vars))
            if utopia and utopia_dog_source(stage, ctx, vars):
                return 0.0, ("黑流地脉理想源是开场狗图, 队伍不够强 → 不打(HANDOFF §4; flags.strong_team 或 ≥3 精二可改)"
                             " (UT-13)")
            if verdict == "skip" and utopia:
                # the 理想源's own stage (圆石技艺 …) is judged by the utopia modifiers (M-17 / M-CIV-05 / M-CIV-10),
                # not by the generic 打/跳 table (CC-07, CIV-31)
                why += f"; 打/跳表说跳({vwhy}), 理想源按实托邦修正项判"
                verdict = "fight"
            if verdict == "skip":
                return 0.0, f"跳: {vwhy} (R-F-02)"
            if verdict == "unknown" and utopia and stage:
                why += f"; 理想源关卡「{stage}」已看清(不打折)"         # 「先探视野、看清关名再进」 (utopia.rules+)
            elif verdict == "unknown":
                val *= UNKNOWN_STAGE_DISCOUNT
                why += f"; {vwhy} ×{UNKNOWN_STAGE_DISCOUNT}"
            else:
                why += f"; 打: {vwhy}"
    val, notes = _apply_modifiers(val, gn, ctx, vars)
    if (val > 0 and floor == 7 and gn.kind == K.ENCOUNTER and civ_guide.applies(ctx)
            and ctx.state.floor_name == "未萌生的摇篮" and ctx.state.flags.get("wonderland_fog_floor") == 4
            and ph_outer_floor(ctx, floor) == 4 and ctx.state.flags.get("wonderland_fog") in ("blue", "green")):
        val += 32
        notes.append("四层刷新洞／居民洞优先踩已辨认的不期，找追忆（凉笙 44:27）")
    if notes:
        why += "; " + " ".join(notes)
    if gn.kind not in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS) or utopia:
        nv = na_life01_veto(gn, ctx, vars)                     # VOD-NA-LIFE-01 (钠镓 BV1CgW86nE7x 55:20)
        if nv:
            return 0.0, why + "; " + nv
        pv = ph_em01_veto(gn, ctx, vars)                       # VOD-PH-EM-01 (pharmarcist BV1npW16tEHp 1:11:57)
        if pv:
            return 0.0, why + "; " + pv
    declined = False
    if val > 0 and gn.kind not in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS):
        # user 2026-11-11 no wasted nodes: a node we would only decline is worth its pass-through value
        caps = no_waste_caps(ctx, vars)
        hit = [caps[k] for k in _policy_keys(gn, vars) if k in caps]
        if hit:
            cap, cwhy = min(hit)
            if val > cap:
                val, why = cap, why + f"; {cwhy} → 只算路过价值 {cap:g}(用户 2026-11-11 不浪费节点)"
                declined = True
    if val > 0 and gn.kind in (K.STRANGE_SHOP, K.SECRET_SHOP):
        fp = shop_funding_penalty(gn, ctx, vars)             # user 2026-11-11 17:20 (R-SH-33)
        if fp is not None:
            val, why = val * fp[0], why + "; " + fp[1]
    if val > 0 and not declined and gn.kind in PRIORITY_KINDS:
        ub, unote = user_priority_bonus(T.KIND_INFO[gn.kind].policy_key, ctx, vars)   # user 2026-11-13 21:2x
        if ub > 0:
            val, why = val + ub, why + "; " + unote
    if not declined:
        sb, snote = na_life01_shop_bonus(gn, ctx, vars)        # VOD-NA-LIFE-01: sell 恋心草 at the next 黄店
        if sb > 0:
            val, why = max(val, 0.0) + sb, why + "; " + snote
    if not declined and (val > 0 or gn.kind not in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS)):
        # (a node we would only decline - 不浪费节点 cap - yields no collectible and gets no macro bonus)
        mb, mnotes = MP.node_bonus(_policy_keys(gn, vars), ctx, vars)        # 宏观规划 + 零件估价 (用户 2026-11-12)
        if mb == float("-inf"):
            return 0.0, why + "; " + " ".join(mnotes)
        if mb and val > 0:              # never revives a node a safety rule zeroed (H-06 生命≤7, 打/跳表 跳 …)
            val += mb
            why += "; " + " ".join(mnotes)
        val, rnotes = MP.resource_adjust(_policy_keys(gn, vars), val, ctx, vars)   # 血量 / 希望 (用户 2026-11-12)
        if rnotes:
            why += "; " + " ".join(rnotes)
    boss_prep = False
    occupied = gn.detail and "占领了" in (gn.detail.desc or "") and "居民" in gn.detail.desc
    if val > 0 and not declined and not occupied and vars.get("boss_power_gap"):
        # 先行一步 returns its promoted operator on the NEXT floor; it cannot fix this floor's Boss.
        if ((gn.kind == K.FORWARD_STEP and floor in (1, 2) and vars.get("forward_step_useful") and vars.get("forward_promotes_carry"))
                or (gn.kind == K.SAFE_CORNER and vars.get("boss_promotion_targets"))):
            boss_prep = True
            val += EXIT_BASE
            why += "; 三层Boss缺精二主C，此节点有机会培养在队主C"
        if gn.kind == K.STRANGE_SHOP:
            from bfpilot import policy_shop as PS
            cash = vars.get("cash")
            shop = T.ShopPage(name="诡意行商", kind="strange", ingots=cash)
            reserve, _ = PS.necessary_reserve(shop, floor, ctx)
            # A voucher costs 4; a training item costs 8. An unseen shelf is never a guaranteed upgrade.
            if isinstance(cash, int) and cash - reserve >= 4:
                boss_prep = True
                val += EXIT_BASE / 2
                why += f"; 三层Boss缺精二主C，留{reserve}锭后可用{cash-reserve}锭，进绿店找培养机会"
    count = (ctx.state.flags or {}).get("relic_count_hud")
    from bfpilot.civ_inventory import low_early_collection
    early_wish = (val > 0 and not declined and not occupied and gn.kind == K.WISH and floor == 2
                  and low_early_collection(ctx))
    if early_wish:
        val += EXIT_BASE
        why += "; 二层至多两藏，已发现得偿所愿，可当场选藏品"
    if val > 0:
        if not declined and floor == 3 and isinstance(count, int) and 0 <= count < 6 and gn.kind == K.WISH:
            val += 18
            why += f"; 三层仅{count}藏，优先走能当场选收藏品的得偿所愿（用户12月3日复盘）"
        if gn.kind == K.ENCOUNTER and floor in (2, 3) and squad_profile(ctx) == CIV:
            # A known event and an event revealing a junction can justify the step in their own right.
            hidden = (vars.get("_hidden_nb") or {}).get(gn.cell)
            event = getattr(gn.detail, "name", "") if gn.detail else ""
            if hidden is not None and hidden <= 1 and gn.label == K.ENCOUNTER.value and event in ("", "不期而遇", "未知"):
                if floor == 2 or not pe.holds(ctx.state, "笼控器"):
                    val *= 0.55
                    why += "; 文明开化优先黄店和理想源，此不期视野少（凉笙 9:52 / 学集裁判09 17:12）"
        cb = crossroads_bonus(gn, ctx, vars)
        if cb > 0:
            val += cb
            why += f"; 十字路口: 相邻{(vars.get('_hidden_nb') or {}).get(gn.cell, 0)}个未知诡秘 +{cb:g}(awsdf9 P3 4.1)"
        hb, hwhy = hammer_shop_bonus(gn, ctx, vars)            # VOD-ZS-HM-01: holding the hammer → green shop first
        if hb > 0:
            val += hb
            why += "; " + hwhy
        lb = lookout_bonus(gn, ctx, vars)
        if lb > 0:
            val += lb
            why += (f"; 羽瞰点能照亮{(vars.get('_lookout_unseen') or {}).get(gn.cell, 0)}个未见格 +{lb:g}"
                    f"(里雪生成 曼哈顿1–3)")
    ap = vars.get("ap")
    low = int(pe.pd_get(ctx.pd, "thresholds.ap_low_only_to_exit", 2) or 2)
    if floor == 7 and ctx.state.floor_name == "未萌生的摇篮":
        return max(0.0, val), why + "; 黑潭行动力独立，无需给主图出口留步"
    if ap is not None and ap <= low and vars.get("ap_low_rule_off"):
        return max(0.0, val), why + f"; 行动力{ap}≤{low} 但本层要追猎: R-F-11 不适用(CIV-84)"
    if ap is not None and ap <= low and floor5_tail(floor, vars) \
            and pe.pd_get(ctx.pd, "thresholds.floor5_tail_spend_low_ap", True) is not False \
            and not (gn.kind == K.SECRET_SHOP and any(pe.holds(ctx.state, c) for c in ATTACK_SPEED_CONCEPTS)):
        # (R-F-15 kept: with the 攻速概念体 already held the last-2-AP 秘境行商 is not kept)
        # user 2026-11-13 「不是告诉你要正好耗完吗」 / 「Fight 作战, then boss」 (run 25 F5, AP 2 at (9,0)): on floor 5
        # (I / III / IV) the last AP are spent before the boss; the planner already keeps the last step for the
        # boss (floor5_boss_leftover_penalty, exits only at the boss), so R-F-11 would only waste them
        return max(0.0, val), why + f"; 行动力{ap}≤{low} 但五层要用完行动力再进 boss: R-F-11 不适用(用户 2026-11-13)"
    if ap is not None and ap <= low:
        if early_wish and ap >= 2:
            return val, why + "; 路线同时核对去得偿和回出口的行动力"
        if boss_prep and floor in (2, 3) and ap >= 2:
            return val, why + "; 保留备战节点，由路线规划核对剩余行动力能否到出口"
        if gn.kind == K.SECRET_SHOP and floor5_tail(floor, vars) \
                and not any(pe.holds(ctx.state, c) for c in ATTACK_SPEED_CONCEPTS):
            # R-F-15 / TEST_REPORT §6.1: on floor 5 (I/III) the last two AP are 秘境行商 (攻速概念体) + item → boss
            return max(0.0, val), why + f"; 行动力{ap}≤{low} 但五层还没有攻速概念体: 秘境行商保留(R-F-15)"
        return 0.0, f"行动力{ap}≤{low}: 只走向出口(R-F-11)"
    return max(0.0, val), why


# ----------------------------------------------------------------------------------------------------------
# exits, items, request
# ----------------------------------------------------------------------------------------------------------
def floor5_tail(floor: Optional[int], vars: Optional[dict]) -> bool:
    """TEST_REPORT §6.1 decision (v0.2): floor 5, endings I/III — spend every AP before the boss (R-END-03, manual
    五层 「行动力用完再进 boss」; R-F-15: the last two AP are 秘境行商 for 攻速概念体, then a full-map item into the boss).
    Ending II keeps its reserve for 命运所指."""
    return floor == 5 and (vars or {}).get("target_ending") != "II"


# END-F5-FATE (2026-11-27 结局核查; 手册06§1 表「结局Ⅱ: 五层 3 个命运所指 1 真 2 假 … 真节点『窥视箱中』」、§1「五层 boss /
# 命运所指一进就开打」、POLICY R-F-16 / R-END-03): 命运所指 had no node value and was never an exit, so a 结局Ⅱ run holding a
# 沙盘 planned straight into the 五层 boss (永无安宁 = 结局Ⅰ), and macro_plan K-II-FATE (node 'fate') never matched any node.
# Now on floor 5, main-map (not 余径岛) unvisited 命运所指 cells are: ending II with a 沙盘 → the floor's goal (exits; the boss
# exit is dropped while one is left; R-F-16's 3-AP reserve is unchanged, 窥视箱中 still needs ap==0 or asks); endings I / III
# with a 沙盘 → never entered (a 0-value AP sink there can start the Ⅱ boss).  IV keeps its 窥视箱中 rules (VOD-XL2-BOSS-01).
END_F5_FATE_ON = True


def floor5_fate_targets(g: FloorGraph, ctx: T.Ctx, vars: dict, remnant: Any = ()
                        ) -> Optional[tuple[str, list[Cell], str]]:
    """('goal' | 'avoid', cells, note) for the 五层 main-map 命运所指, or None (not floor 5 / no 沙盘 / none on the map)."""
    if not END_F5_FATE_ON or vars.get("floor") != 5:
        return None
    te = str(vars.get("target_ending") or "")
    if te not in ("I", "II", "III"):
        return None
    if not any("沙盘" in pe.norm(r) for r in (getattr(ctx.state, "relics", None) or [])) \
            and not (ctx.state.flags or {}).get("has_sandbox"):
        return None
    rem = set(remnant or ())
    cells = sorted(c for c, gn in g.nodes.items() if gn.kind == K.FATE and not gn.visited and c not in rem)
    if not cells:
        return None
    if te == "II":
        return "goal", cells, (f"结局Ⅱ五层: 命运所指 {cells} 是本层终点(真节点「窥视箱中」=结局Ⅱ boss), 不走五层 boss"
                               f"(永无安宁=结局Ⅰ); 手册06§1, R-F-16, END-F5-FATE")
    if not _walk_reaches_boss_without(g, set(cells)):
        return None                    # the boss is only reachable through a 命运所指: keep the old plan (conservative)
    return "avoid", cells, (f"结局{te}五层: 持沙盘时命运所指 {cells} 不进(进去可能直接开结局Ⅱ boss), 去五层 boss; "
                            f"手册06§1, END-F5-FATE")


def _walk_reaches_boss_without(g: FloorGraph, avoid: set) -> bool:
    """A walk from the player to a boss cell that never steps on `avoid` (unvisited content nodes end a walk)."""
    goals = {c for c, gn in g.nodes.items() if gn.kind in (K.BOSS, K.BOSS_UNSEEN)}
    seen, todo = {g.player}, [g.player]
    while todo:
        cur = todo.pop()
        for nb in g.adj.get(cur, ()):
            if nb in seen or nb in avoid or nb not in g.nodes:
                continue
            if nb in goals:
                return True
            seen.add(nb)
            gn = g.nodes[nb]
            if gn.visited or not T.KIND_INFO[gn.kind].content:
                todo.append(nb)
    return False


def fullmap_boss_item(ctx: T.Ctx, floor: Optional[int]) -> Optional[str]:
    """A carried full-map item (pattern 'any') that can enter the boss and has a use the plan may spend."""
    for it in plan_items(ctx, floor):
        if it.spec.pattern == "any" and it.uses_left > 0 and (it.max_spend is None or it.max_spend > 0) \
                and T.item_can_target(it.spec, K.BOSS):
            return it.name
    return None


F5_BOSS_LEFTOVER_PENALTY = 20.0


# user 2026-11-14 18:0x (run 29 F3: 2 AP left, went 险路恶敌 directly past an adjacent 先行一步): 「无论怎么样都应该到
# boss关的时候正好行动力耗完」 → every AP left when entering ANY boss costs this much (overrides the floor-3 hope 1:1
# conversion R-F-15 and the floor-5-only rule); like F5 it is above EMPTY_WALK_PENALTY, so even ○ steps are taken.
USER_BOSS_AP_ON = True          # test switch
USER_BOSS_AP_PENALTY = 30.0


def floor5_boss_leftover_penalty(ctx: T.Ctx) -> float:
    """user 2026-11-13 「你现在为什么没有耗尽行动值就去打boss了，不是告诉你要正好耗完吗」 (R-END-03 「行动力用完再进
    boss」): on floor 5 (endings I / III / IV, floor5_tail) every AP left when entering the boss costs this much — a
    little more than walking an empty cell (EMPTY_WALK_PENALTY), so the route spends it on nodes, even via ○.
    exits.floor5_boss_leftover_ap_penalty overrides (0 = off)."""
    v = pe.pd_get(ctx.pd, "exits.floor5_boss_leftover_ap_penalty", F5_BOSS_LEFTOVER_PENALTY)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else 0.0


def floor3_boss_ap_value(ctx: T.Ctx) -> float:
    """04§4 引言 / R-F-15: AP left when entering the floor-3 boss turns into hope 1:1 → same 2/AP as the 尽头
    (exits.floor3_boss_leftover_ap_value)."""
    v = pe.pd_get(ctx.pd, "exits.floor3_boss_leftover_ap_value", FLOOR3_BOSS_AP_VALUE)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else FLOOR3_BOSS_AP_VALUE


def exit_goals(g: FloorGraph, ctx: T.Ctx, vars: Optional[dict] = None) -> dict[Cell, ExitGoal]:
    vars = vars if vars is not None else map_vars(ctx, g)
    floor = vars.get("floor")
    out: dict[Cell, ExitGoal] = {}
    concepts = any(pe.holds(ctx.state, c) for c in ATTACK_SPEED_CONCEPTS)
    have_items = bool(carried_items(ctx))
    diff = vars.get("difficulty") or 0
    tail5 = floor5_tail(floor, vars)
    fullmap5 = tail5 and fullmap_boss_item(ctx, floor) is not None
    helped_here = floor is not None and ctx.state.flags.get("dead_end_helped") == floor
    for c, gn in g.nodes.items():
        if gn.kind not in EXIT_KINDS:
            continue
        if gn.visited and gn.kind != K.BOSS and not (gn.kind == K.DEAD_END and helped_here):
            continue                 # (a 险路尽头 left after 谒日之祈 is still this floor's exit: CC-05)
        if gn.kind == K.DEAD_END:
            out[c] = ExitGoal(kind=gn.kind, value=EXIT_BASE, leftover_ap_value=0.0 if tail5 else DEAD_END_AP_VALUE)
        elif gn.kind == K.PATH_EXIT:
            bonus = PATH_EXIT_FLOOR4_BONUS if floor == 4 or (isinstance(diff, int) and diff >= 16) else 0.0
            if getattr(ctx.state, "stored_tickets", None):
                out[c] = ExitGoal(kind=gn.kind, value=STORED_TICKET_PATH_VALUE,
                                  leftover_ap_value=0.0 if tail5 else DEAD_END_AP_VALUE)
            else:
                out[c] = ExitGoal(kind=gn.kind, value=EXIT_BASE + bonus,
                                  leftover_ap_value=0.0 if tail5 else PATH_EXIT_AP_VALUE)
        elif gn.kind in (K.BOSS, K.BOSS_UNSEEN):
            req_item = floor in (3, 5) and concepts and have_items       # R-F-23 [推断: only with 攻速概念体]
            req_item = req_item or fullmap5                               # §6.1: full-map item into the 5F boss
            # 06§1.1 / §6.4 (维云斯) [推断]: Ⅲ(畸症) / Ⅳ(熄日) boss 在六层 → 攻速概念体 also triggers there by item entry
            req_item = req_item or (floor == 6 and vars.get("target_ending") in ("III", "IV") and concepts
                                    and have_items)
            out[c] = ExitGoal(kind=gn.kind, value=EXIT_BASE if gn.kind == K.BOSS else UNSEEN_EXIT_VALUE,
                              require_item_entry=req_item,
                              leftover_ap_value=(-USER_BOSS_AP_PENALTY if USER_BOSS_AP_ON
                                                 else floor3_boss_ap_value(ctx) if floor == 3
                                                 else (-floor5_boss_leftover_penalty(ctx) if tail5 else 0.0)))
        else:
            out[c] = ExitGoal(kind=gn.kind, value=UNSEEN_EXIT_VALUE,
                              leftover_ap_value=0.0 if tail5 else DEAD_END_AP_VALUE)
    return macro_exits(out, ctx, vars)


def part_gains(g: FloorGraph, items: list, values: dict, ctx: T.Ctx, floor: Optional[int], vars: dict
               ) -> tuple[dict, dict]:
    """({item: value per use}, {item: {cell: extra value}}) from the move parts' own effects (rc_scrap on_move_bonus /
    node_change_target): 锭 → value via the collectible exchange (10 锭 ≈ 1 藏) or macro_plan.ingot_value."""
    cc = MP.collect_cfg(ctx)
    per_ingot = (float(cc.get("weight", 60.0)) / float(cc.get("cash_per_collectible", 10.0) or 10.0)) if cc         else float(MP.cfg(ctx).get("ingot_value", 0.0) or 0.0)
    gains, conv = {}, {}
    for it in items:
        sp = it.spec
        if getattr(sp, "ingot_bonus", 0) and per_ingot:
            gains[it.name] = float(sp.ingot_bonus) * per_ingot
        if getattr(sp, "converts", None) == "BATTLE_SHOP":
            base = _base_value(ctx.pd, floor, "strange_merchant") or 0.0
            shop_v = float(base) + MP.collectible_bonus({"strange_merchant"}, ctx, vars)[0]
            cells = {c: max(0.0, shop_v - float(values.get(c, 0.0))) for c, gn in g.nodes.items()
                     if gn.kind == K.ENCOUNTER and not gn.visited}
            cells = {c: v for c, v in cells.items() if v > 0}
            if cells:
                conv[it.name] = cells
    return gains, conv


def macro_exits(out: dict, ctx: T.Ctx, vars: Optional[dict]) -> dict:
    """用户 2026-11-12: the macro plan's exit choice (分队 / 结局 / 难度 per floor, from the guides) on top of the defaults."""
    tickets = bool(getattr(ctx.state, "stored_tickets", None))
    floor = (vars or {}).get("floor")
    hx = MP.hope_exit_ap_extra(ctx, floor, vars)              # 希望不够: 尽头 / 三层 boss 剩余行动力 1:1 换希望更值钱
    for c, goal in list(out.items()):
        if hx and goal.leftover_ap_value > 0 and (goal.kind == K.DEAD_END or (floor == 3 and goal.kind in
                                                                             (K.BOSS, K.BOSS_UNSEEN))):
            goal = dataclasses.replace(goal, leftover_ap_value=goal.leftover_ap_value + hx)
            out[c] = goal
        if tickets and goal.kind == K.PATH_EXIT:
            continue                              # R-F-14 / AU-34: with stored tickets the 尽头 ranks first
        b, _n = MP.exit_bonus(goal.kind, ctx, vars)
        if b:
            out[c] = dataclasses.replace(goal, value=max(1.0, goal.value + b))
    return out


def template_exits(g: FloorGraph, view: MapView, have: dict, forbidden: set, floor: Optional[int],
                   *, boss_item_entry: bool = False, tail5: bool = False) -> dict[Cell, ExitGoal]:
    """ExitGoals for cells that ark's 整层地图 exit list (MAA floor template) names as 险路尽头 / 险路小径 / BOSS
    while the grid still shows an unrevealed label there (route.view_exit_cells)."""
    r = _route()
    if r is None or not hasattr(r, "view_exit_cells") or g.anchor is None:
        return {}
    try:
        named = r.view_exit_cells(view, g.anchor)
    except Exception:
        return {}
    sure = (g.anchor.confidence or 0.0) >= 1.0
    out: dict[Cell, ExitGoal] = {}
    for c, info in sorted(named.items()):
        if c in have or c in forbidden or c == g.player or c not in g.nodes:
            continue
        gn = g.nodes[c]
        if gn.visited or gn.kind in EXIT_KINDS or not getattr(info, "reachable", True):
            continue
        if gn.kind not in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS, K.UNSEEN, K.UNREAD):
            continue                       # a revealed non-exit label wins over the template
        if info.kind == K.DEAD_END:
            out[c] = ExitGoal(kind=K.DEAD_END, value=EXIT_BASE if sure else UNSEEN_EXIT_VALUE,
                              leftover_ap_value=0.0 if tail5 else DEAD_END_AP_VALUE)
        elif info.kind == K.PATH_EXIT:
            bonus = PATH_EXIT_FLOOR4_BONUS if floor == 4 else 0.0
            out[c] = ExitGoal(kind=K.PATH_EXIT, value=(EXIT_BASE if sure else UNSEEN_EXIT_VALUE) + bonus,
                              leftover_ap_value=0.0 if tail5 else PATH_EXIT_AP_VALUE)
        elif info.kind in (K.BOSS, K.BOSS_UNSEEN):
            out[c] = ExitGoal(kind=K.BOSS_UNSEEN, value=UNSEEN_EXIT_VALUE, require_item_entry=boss_item_entry)
    return out


def concept_kept_for_boss(ctx: T.Ctx, floor: Optional[int]) -> bool:
    """Only 白模鸟 is spent on landing. 涂装黎博利 applies again on the next item landing."""
    st = ctx.state
    if st.target_ending == "I" and pe.holds(st, "白模鸟"):
        n = MP.held_counts(ctx).get(pe.norm("白模鸟"), 0) or (1 if pe.holds(st, "白模鸟") else 0)
        return floor == 5 or n <= 1
    return False


def _bfs_from(g: FloorGraph, src: Cell) -> dict:
    dist = {src: 0}
    q = deque([src])
    while q:
        c = q.popleft()
        for n in g.adj.get(c, ()):
            if n not in dist:
                dist[n] = dist[c] + 1
                q.append(n)
    return dist


def plan_items(ctx: T.Ctx, floor: Optional[int], *, reveal_item: Optional[str] = None,
               carry: bool = True, yellow_shop_hunt: bool = False,
               release_keep: tuple = ()) -> list[CarriedItem]:
    """release_keep: item names whose macro part_use keep_uses is NOT applied (TENT-SHOP-01 F3–F4 触须 exception)."""
    out = []
    items = carried_items(ctx)
    wheels = sum(1 for n, _ in items if n == "报废轮子")
    civ = squad_profile(ctx) == CIV
    pact = bool(ctx.state.flags.get("sun_pact_done"))
    revealed = False
    for n, u in items:
        spec = T.MOVE_ITEMS[n]
        if spec.pattern == "random":                                     # 小八界: not planned (R-F-52)
            continue
        if pact:
            u = min(u, 1)                    # 祭日之契: every item breaks after one move (CC-08, CIV-53)
        max_spend: Optional[int] = None
        if n == "结构性原理" and (floor not in (3, 5) or (civ and floor == 3)):
            max_spend = max(0, u - 1)        # keep 1 use for the boss (R-F-54); 文明开化 keeps it to floor 5 (CIV-52)
        if n == "报废轮子" and (floor or 0) < 6 and wheels <= 1:
            # keep 1 wheel for floor 6 (R-F-53); v10 M8-4 (宏观 §8.4, 金乌): on floor 2 with no 黄店 visited yet the
            # last wheel may be used to find the 黄店
            max_spend = 1 if (yellow_shop_hunt and floor == 2) else 0
        if n == "坎诺特特快":
            reserve_floor = ph_outer_floor(ctx, floor) if civ else floor
            if (reserve_floor or 0) < 6:
                max_spend = 0    # BV1mQyuzeEAS 1:38: 洞内显示七层，仍给主图六层留特快
        if n == "坎诺特的触须":
            max_spend = max(0, u - 1)                                    # 常备1个 (R-F-55)
        if floor == 1 and spec.ap_cost > 0 and u < 3:
            max_spend = 0                                                # 一层尽量不用加工品 (R-F-56)
            if reveal_item is not None and n == reveal_item and not revealed:
                max_spend, revealed = 1, True                            # 踏足遍历 全揭露 (CC-GN-08)
        if n in BOSS_RESERVE_ITEMS and floor in NON_BOSS_FLOORS and n in exit_only_items(ctx) \
                and not reserve_released(ctx, n, floor):
            max_spend = 0      # LRG #29⑥/⑧: a single-use full-map item waits for a boss hop (floors 3/5); lifted
            #                    only when no other route exists (plan_and_hop fallback, before the #32 one)
        mk = None if n in release_keep else MP.keep_uses(ctx, n, floor, None)   # 宏观规划 part_use keep_uses (用户 11-12)
        if mk is not None:
            max_spend = max(0, min(u if max_spend is None else max_spend, u - mk))
        out.append(CarriedItem(name=n, uses_left=u, spec=spec, max_spend=max_spend,
                               exit_only=n in exit_only_items(ctx)))
    return carry_reserve(out, ctx, floor, pact) if carry else out


def carry_reserve(items: list, ctx: T.Ctx, floor: Optional[int], pact: bool = False,
                  groups: tuple = ("fullmap", "legs")) -> list:
    """用户 2026-11-12 「什么时候需要为下一层预留零件，这个也要考虑」: the macro plan's carry targets for this floor
    (macroplan.carry_targets: full-map jumps / regular legs that must still be in the box when the floor ends) cap
    max_spend.  Full-map: 结构性原理 kept first (重生之冰 / 金乌: 先用一次性大飞, 留结构性原理); legs: multi-use first.
    Items that do not carry to the next floor (重弹簧, 小八界) never count; 祭日之契 breaks every item after one
    move, so nothing is reserved under it (里雪: 用掉)."""
    if pact or not items:
        return items
    tgt = MP.carry_targets(ctx, floor, None)
    out = list(items)
    if floor == 4 and "fullmap" in groups and civ_guide.applies(ctx):
        from bfpilot.civ_inventory import combo_supplies
        if combo_supplies(ctx):
            # 鸭力板 reveals shops. A tentacle can replace the return to a shop only, never a free-target jump.
            jumps = [i for i, it in enumerate(out) if it.spec.carry and it.spec.pattern == "any"
                     and "ALL" in it.spec.targets and it.uses_left > 0]
            full = sum(out[i].uses_left for i in jumps)
            tendril = next((i for i, it in enumerate(out) if it.name == "坎诺特的触须" and it.uses_left > 0), None)
            substitute = full < 2 and tendril is not None and pe.holds(ctx.state, "鸭力板")
            if substitute:
                it = out[tendril]
                cap = it.uses_left if it.max_spend is None else it.max_spend
                out[tendril] = dataclasses.replace(it, max_spend=min(cap, it.uses_left - 1))
            need = 1 if substitute else 2
            for i in jumps:
                it = out[i]
                cap = it.uses_left if it.max_spend is None else it.max_spend
                keep = min(need, it.uses_left)
                out[i] = dataclasses.replace(it, max_spend=min(cap, it.uses_left - keep))
                need -= keep
                if not need:
                    break

    def avail(it):
        return it.uses_left if it.max_spend is None else min(it.uses_left, it.max_spend)

    for group, need in (("fullmap", int(tgt.get("fullmap") or 0)), ("legs", int(tgt.get("legs") or 0))):
        if need <= 0 or group not in groups:
            continue
        order = MP.CARRY_KEEP_ORDER[group]
        cands = [i for i, it in enumerate(out) if it.spec.carry and MP.carry_group(it.name, it.spec) == group]
        cands.sort(key=lambda i: (order.index(out[i].name) if out[i].name in order else len(order), -out[i].uses_left))
        kept_already = sum(out[i].uses_left - avail(out[i]) for i in cands)
        need -= kept_already                                  # uses already held back by other rules count
        for i in cands:
            if need <= 0:
                break
            it = out[i]
            a = avail(it)
            k = min(a, need)
            if k > 0:
                out[i] = dataclasses.replace(it, max_spend=a - k)
                need -= k
    # 手册01 §6 / 柏喙 19:09: bring one usable movement into ending III's sixth floor.
    # A use reserved by another rule already satisfies this; a floor-only spring does not.
    if floor == 5 and ctx.state.target_ending == "III" and "legs" in groups:
        carry = [i for i, it in enumerate(out) if it.spec.carry and it.spec.pattern != "random" and it.uses_left > 0]
        if carry and all(avail(out[i]) == out[i].uses_left for i in carry):
            i = max(carry, key=lambda j: (out[j].spec.pattern == "any", out[j].uses_left))
            out[i] = dataclasses.replace(out[i], max_spend=avail(out[i]) - 1)
    return out


def final_floor_items(ctx: T.Ctx, floor: Optional[int], vars: dict, items: list, costs: dict
                      ) -> Optional[tuple[list, dict, str]]:
    """user 2026-11-11 no wasted nodes (run 12: 结局Ⅰ entered 永无安宁 with 3 AP and 3 uses of 结构性原理 left): on the
    run's LAST floor (no_wasted_nodes.final_floor.by_ending, 结局Ⅰ → 5) nothing carries past the boss, so the
    floor-to-floor reservations (exit_only full-map items, R-F-53 last wheel, R-F-54 …) are void.  One 0-AP boss item
    (喷气背包 / 座椅) stays exit_only for the boss hop; every other item may be spent on valued nodes at a token cost.
    The AP rule (overlay 99: 五层末尾剩余行动力 0 分) is unchanged - the planner still needs a complete route to the
    boss.  None when this is not the last floor."""
    cfg = pe.no_waste_cfg(ctx.pd).get("final_floor")
    if not isinstance(cfg, dict) or not cfg.get("enabled", True):
        return None
    last = (cfg.get("by_ending") or {}).get(str(vars.get("target_ending") or ""))
    if last is None or floor is None or int(last) != int(floor) or not items:
        return None
    keep = next((i.name for i in items if i.name in BOSS_RESERVE_ITEMS and i.uses_left > 0), None)
    tok = float(cfg.get("item_use_cost", 1.0))
    new = [dataclasses.replace(i, max_spend=None, exit_only=(i.name == keep)) for i in items]
    newc = {n: (c if n == keep else min(float(c), tok)) for n, c in costs.items()}
    freed = [i.name for i in items if i.name != keep]
    if not freed:
        # run 25 F5 22:40: only the boss item (喷气背包) was left, carry_reserve had set its max_spend 0 (给六层留任意门)
        # and this returned None → 「没有可行路线, 险路恶敌要 4 行动力」 with the jetpack in the box.  Release it.
        if not any(i.max_spend is not None for i in items):
            return None
        return new, newc, (f"第{floor}层是本局最后一层(结局{vars.get('target_ending')}): 不再给后面层预留, "
                           f"「{keep or items[0].name}」用来进 boss(用户 2026-11-11 不浪费节点)")
    return new, newc, (f"第{floor}层是本局最后一层(结局{vars.get('target_ending')}): boss 之后加工品没用了 → "
                       f"{'/'.join(freed)} 可以用来走有收益的节点" + (f", 「{keep}」留给进 boss" if keep else "")
                       + "(用户 2026-11-11 不浪费节点)")


EXIT_ONLY_ITEMS = ("一次性喷气背包", "紧急逃生座椅", "结构性原理")
# LRG #29⑥ (「全图/任意出口类加工品留给后面层的 boss/出口，本层用相邻类加工品」) / #29⑧ (五层 boss 前要有 0 行动力进
# boss 的件): run-7 review.  On a floor whose exit is not a boss the planner used the only 喷气背包 / 座椅 just to carry
# AP through a 险路小径 although walking worked.  结构性原理 keeps its own R-F-54 rule (1 use for the boss).
BOSS_RESERVE_ITEMS = ("一次性喷气背包", "紧急逃生座椅")
NON_BOSS_FLOORS = (1, 2, 4)


def reserve_released(ctx: T.Ctx, item: str, floor: Optional[int]) -> bool:
    """items.<item>.release_if (route_nodes chunk 4; 阿巴阿ba阿baa BV1hLp16uEAX 核心结论 6, 里雪 BV1UFJq6iELk): the
    #29⑥ boss reserve does not apply — e.g. 紧急逃生座椅 on the 结局Ⅱ line, whose floor-5 exit is 命运所指 (the 座椅
    cannot reach it), is the last-AP exit hop on floors 1–4.  Unknown → reserve kept."""
    expr = pe.pd_get(ctx.pd, f"items.{item}.release_if", None)
    if not isinstance(expr, str) or not expr:
        return False
    v = pe.rule_vars(ctx)
    v["floor"] = floor
    ok, _miss = pe.cond(expr, ctx, v)
    return bool(ok)


def _lift_boss_reserve(items: list, floor: Optional[int]) -> list:
    """The items with the #29⑥ reserve (max_spend 0 from plan_items) released; [] when none was reserved."""
    if floor not in NON_BOSS_FLOORS:
        return []
    hit = [i for i in items if i.name in BOSS_RESERVE_ITEMS and i.max_spend == 0]
    if not hit:
        return []
    return [dataclasses.replace(i, max_spend=None) if i in hit else i for i in items]


TENT_SHOP_KEY = "route_hints.tentacle_shop"
TENTACLE = "坎诺特的触须"


def tentacle_shop_cfg(ctx: T.Ctx) -> dict:
    v = pe.pd_get(ctx.pd, TENT_SHOP_KEY, None)
    return v if isinstance(v, dict) else {}


def _plan_cells(plan: Any) -> set:
    out: set = set()
    if plan is None or getattr(plan, "end", "none") == "none":
        return out
    for lg in getattr(plan, "legs", None) or ():
        out.add(lg.dst)
        out.update(lg.path or ())
    return out


def tentacle_shop_release(g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int], cash: Any,
                          released: list) -> Optional[tuple[PlanRequest, str]]:
    """TENT-SHOP-01 (VOD 决策 2026-11-14; overlay 89k_tentacle_shop.json): MR3-mb_tutorials-038 keeps 2 uses of
    坎诺特的触须 on floors 3–4 for floor 5 (default unchanged).  Exception: on route_hints.tentacle_shop.floors with
    cash ≥ cash_min, a valued unvisited 诡意行商 that the plan WITHOUT the 触须 does not visit but a plan with the macro
    keep released does (a 触须 leg) → that request (like the #29⑥ _lift_boss_reserve fallback).  `released` = the
    plan_items list with the keep lifted for the 触须 (R-F-55 常备1个 / carry reserve still apply).  Only the 触须 —
    never the 喷气背包 (user rule: never into shops).  None = keep the request."""
    cfg = tentacle_shop_cfg(ctx)
    if not cfg or cfg.get("enabled", True) is False:
        return None
    try:
        floors = {int(f) for f in (cfg.get("floors") or [])}
    except (TypeError, ValueError):
        return None
    if floor not in floors:
        return None
    cmin = float(cfg.get("cash_min", 100) or 0)
    if not isinstance(cash, (int, float)) or isinstance(cash, bool) or cash < cmin:
        return None
    name = TENTACLE
    cur = next((i for i in req.items if i.name == name), None)
    rel = next((i for i in released if i.name == name), None)
    if cur is None or rel is None or cur.max_spend is None:
        return None
    if not (rel.max_spend is None or rel.max_spend > cur.max_spend):
        return None
    vals = req.values or {}
    shops = sorted(c for c, gn in g.nodes.items() if gn.kind == K.STRANGE_SHOP and not gn.visited
                   and c != g.player and (vals.get(c) or 0) > 0 and c not in (req.forbidden or ()))
    if not shops:
        return None
    r = _route()
    if r is None:
        return None
    try:
        in_a = _plan_cells(r.plan(g, req))
        miss = [c for c in shops if c not in in_a]
        if not miss:
            return None                                          # walkable / already planned → keep the 触须
        req_b = dataclasses.replace(req, items=[dataclasses.replace(i, max_spend=rel.max_spend) if i.name == name
                                                else i for i in req.items])
        plan_b = r.plan(g, req_b)
    except Exception:                                            # noqa: BLE001
        return None
    if plan_b.end == "none" or not plan_b.legs or not any(lg.mode == name for lg in plan_b.legs):
        return None
    got = [c for c in miss if c in _plan_cells(plan_b)]
    if not got:
        return None
    c = got[0]
    note = (f"{floor}层触须例外: 诡意行商{c}不用坎诺特的触须本层到不了、有 {int(cash)} 锭(≥{cmin:g}) → 这次用触须进店, "
            f"不再给五层留 2 次(MR3-mb_tutorials-038 例外; {cfg.get('cite') or 'TENT-SHOP-01 VOD 决策 2026-11-14'})")
    return req_b, note


def exit_only_items(ctx: T.Ctx) -> tuple:
    """LRG #32a / #29⑥: full-map / any-exit items are kept for the planned last hop (boss / exit)."""
    v = pe.pd_get(ctx.pd, "items.exit_only", None)
    return tuple(v) if isinstance(v, list) else EXIT_ONLY_ITEMS


def reveal_item(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph]) -> Optional[str]:
    """CC-GN-08 / GN-14 [推断]: 踏足遍历 on floor 1 may spend ONE one-use item (R-F-56 override) when only a few
    cells are still hidden, so the whole floor can be revealed (+15 锭).  Never the last wheel (R-F-53).
    route_nodes chunk 4 (幻天冥 BV1k3W86SEo8 核心结论 1/2/5): floors 2–5 too (《去踏足》 20/30/40/50 锭,
    route_hints.full_reveal.bonus_by_floor) when the bonus beats the item's use cost; there the full-map / exit
    items (exit_only_items) are never the reveal item."""
    if g is None or "踏足遍历" not in pe.norm(ctx.state.squad_name):
        return None
    fr = pe.pd_get(ctx.pd, "route_hints.full_reveal", None)
    table = (fr.get("bonus_by_floor") if isinstance(fr, dict) else None) or REVEAL_BONUS_BY_FLOOR
    try:
        bonus = float(table.get(str(floor), table.get(floor)) or 0) if floor is not None else 0.0
    except (TypeError, ValueError, AttributeError):
        bonus = 0.0
    if floor != 1 and bonus <= 0:
        return None
    r = _route()
    hidden = r.unrevealed_cells(g) if r is not None and hasattr(r, "unrevealed_cells") else []
    if not hidden or len(hidden) > int(pe.pd_get(ctx.pd, "thresholds.reveal_max_unrevealed",
                                                   REVEAL_MAX_UNREVEALED) or REVEAL_MAX_UNREVEALED):
        return None
    items = carried_items(ctx)
    wheels = sum(1 for n, _ in items if n == "报废轮子")
    keep = exit_only_items(ctx) if floor != 1 else ()
    for pref in ("报废假肢", "鸣笛", "报废轮子", "紧急逃生座椅"):
        for n, u in items:
            if n == pref and u == 1 and T.MOVE_ITEMS[n].ap_cost > 0 and not (n == "报废轮子" and wheels <= 1) \
                    and n not in keep and (floor == 1 or bonus >= ITEM_USE_COST.get(n, 10.0)):
                return n
    return None


def settlement_possible(floor: Optional[int], ctx: T.Ctx) -> bool:
    """居民据点 can spawn on this floor: policy_data node_value.<floor> has a numeric 'settlement' score
    (floors 2, 4, 5; 三层不出据点, 一层/六层 have none).  Unknown floor → True (conservative, H-06).  Safety review
    v0.3: the same test as the safety gate (safety.settlement_floor) — floors 2 / 4 / 5 always, and the plain
    policy_data counts too, so a squad profile cannot switch the 凶戾 gate off."""
    return SF.settlement_floor(ctx, floor)


def settlement_min_life(ctx: T.Ctx) -> int:
    """thresholds.settlement_min_life, never below 8 (H-06; same floor as safety.vet).  WIN-LIFE-H06: 1."""
    if SF.WIN_LIFE_H06_ON:
        return 1
    return SF.life_floor(ctx, "thresholds.settlement_min_life", SF.SETTLEMENT_MIN_LIFE)


# VOD-XL-RS-01 (血狼破军 BV18yM26MEzE 0:14-0:32 「双黄店加一场居民据点是必打…这不打就会…很穷」; user 2026-11-13
# 「Yes, adopt 1」): floors 3–5 plan at least one 居民据点 when one fits.  Soft-required: the best plan WITH a 据点 is
# taken when it scores ≥ (1 − max_value_loss) of the best plan without (the XH-005 「顺手」 pattern); otherwise the better
# plan stays and the reason / 清单 line says why.  Life ≤7: goal off, the 据点 stays forbidden (M-08 / H-06).
SETTLEMENT_GOAL_KEY = "route_hints.settlement_goal"
SETTLEMENT_GOAL_CITES = ["VOD-XL-RS-01", "血狼破军 BV18yM26MEzE 0:14"]
SETTLEMENT_GOAL_BONUS = 500.0           # search-only bonus; the chosen plan is re-scored without it (route.replay)
SETTLEMENT_GOAL_MAX_LOSS = 0.15
EMERGENCY_DEMOTION_KEY = "route_hints.emergency_demotion"   # VOD-XL-EM-01 (血狼 BV18yM26MEzE 0:00, 用户 11-13)


def settlement_goal_cfg(ctx: T.Ctx) -> dict:
    v = pe.pd_get(ctx.pd, SETTLEMENT_GOAL_KEY, None)
    return v if isinstance(v, dict) and v.get("enabled", True) else {}


def settlement_goal_active(ctx: T.Ctx, floor: Optional[int]) -> tuple[bool, str]:
    """(on, why-not).  On floors route_hints.settlement_goal.floors (3, 4, 5) with life ≥ settlement_min_life."""
    cfg = settlement_goal_cfg(ctx)
    if not cfg:
        return False, "VOD-XL-RS-01 数据没开"
    floors = {int(x) for x in (cfg.get("floors") or []) if isinstance(x, (int, float)) and not isinstance(x, bool)}
    if floor is None or int(floor) not in floors:
        return False, f"第{floor}层不在 VOD-XL-RS-01 的层"
    life, ml = pe.life_for_rules(ctx.state), settlement_min_life(ctx)
    if life < ml:
        return False, f"生命{life}≤{ml - 1}(或未知): 不进居民据点(M-08 / H-06), 本层不要求据点"
    return True, ""


def settlement_goal_missing_value(ctx: T.Ctx, floor: Optional[int]) -> Optional[float]:
    """A revealed 据点 on a floor whose node_value has no 'settlement' score (三层: null) is worth value_if_missing
    while the goal is on (only for the goal; safety.settlement_floor / the H-06 凶戾 gate stay as they are)."""
    if not settlement_goal_active(ctx, floor)[0]:
        return None
    v = settlement_goal_cfg(ctx).get("value_if_missing")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def emergency_base_cap(ctx: T.Ctx, floor: Optional[int]) -> Optional[float]:
    """VOD-XL-EM-01 (用户 2026-11-13 「Yes, follow 血狼」): from floor 3 an ORDINARY 紧急's base value is at most
    route_hints.emergency_demotion.max_base[<floor>] (= 得偿所愿), i.e. below 据点 / 黄店 / 树洞 / 狭路.  The 理想源 is
    never capped (callers pass only non-utopia cells).  None = no cap."""
    cfg = pe.pd_get(ctx.pd, EMERGENCY_DEMOTION_KEY, None)
    if not isinstance(cfg, dict) or not cfg.get("enabled", True) or floor is None:
        return None
    if int(floor) not in {int(x) for x in (cfg.get("floors") or []) if isinstance(x, (int, float))}:
        return None
    v = (cfg.get("max_base") or {}).get(str(int(floor)))
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _plan_ok(p: Any) -> bool:
    return p is not None and p.end != "none" and bool(p.legs)


def _plan_visits(p: Any) -> set:
    return {lg.dst for lg in (p.legs or []) if lg.purpose == "visit"} if p is not None else set()


def settlement_goal_plan(r: Any, g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int], plan: Any
                         ) -> tuple[Any, str, bool, Optional[str]]:
    """VOD-XL-RS-01 at commit time → (plan, reason note, applied, 清单 line or None).
    applied = the plan includes a 据点 because of the goal (cite VOD-XL-RS-01).  The other hard rules are untouched:
    the candidate plans use the same request (forbidden / hunt policy / floor-3 boss exit / 实托邦 penalties / AP), only
    the 据点 gets a search bonus, and the plan is re-scored without it."""
    on, why_off = settlement_goal_active(ctx, floor)
    cands = sorted(c for c, gn in g.nodes.items() if gn.kind == K.SETTLEMENT and not gn.visited and c != g.player)
    if not on:
        if cands and "生命" in why_off:
            return plan, f"{why_off}(VOD-XL-RS-01 关)", False, None
        return plan, "", False, None
    if _visited_settlement(ctx, floor, g):
        return plan, "本层已打过居民据点(VOD-XL-RS-01 ✓)", False, None
    if not cands:
        return plan, "", False, None
    lab = {c: f"{g.nodes[c].label}{c}" for c in cands}
    hit = [c for c in cands if c in _plan_visits(plan)]
    if _plan_ok(plan) and hit:
        return plan, f"本层规划含居民据点 {lab[hit[0]]}(VOD-XL-RS-01 每层一场据点)", True, None
    valid = [c for c in cands if c not in req.forbidden and (req.values.get(c) or 0.0) > 0]
    if not valid:
        # LRG #96: say which (禁止进入 = a rule / the 打/跳 table forbids it; 价值0 = a modifier such as M-15 set it to 0)
        why = "; ".join(f"{lab[c]} " + ("禁止进入(规则 / 打跳表)" if c in req.forbidden else "价值0") for c in cands)
        return plan, "", False, f"居民据点不能进: {why} → 本层没有据点(VOD-XL-RS-01)"
    cfg = settlement_goal_cfg(ctx)
    loss = float(cfg.get("max_value_loss", SETTLEMENT_GOAL_MAX_LOSS) or 0.0)
    bonus = float(cfg.get("search_bonus", SETTLEMENT_GOAL_BONUS) or SETTLEMENT_GOAL_BONUS)
    best = None                                       # (real value, cell, real plan, bonus plan)
    for c in valid:
        vals = dict(req.values)
        vals[c] = vals[c] + bonus
        pb = r.plan(g, dataclasses.replace(req, values=vals))
        if not _plan_ok(pb) or c not in _plan_visits(pb):
            continue
        real = None
        if hasattr(r, "replay"):
            try:
                real = r.replay(g, req, [(lg.mode, lg.dst, lg.purpose) for lg in pb.legs])
            except Exception:                         # noqa: BLE001 - a replay failure falls back to the estimate
                real = None
        if real is None:
            real = dataclasses.replace(pb, value=pb.value - bonus)
        else:
            real = dataclasses.replace(real, notes=list(pb.notes or []))
        if best is None or real.value > best[0] + 1e-9:
            best = (real.value, c, real, pb)
    if best is None:
        res = int(getattr(req, "reserve_ap", 0) or 0)            # LRG #96: the real limit in the line
        lim = f"行动力 {req.ap}" + (f", 出层后要留 {res}" if res else "")
        return plan, "", False, (f"居民据点 {', '.join(lab[c] for c in valid)} 在本层行动力 / 路线限制内排不进"
                                 f"({lim}; 进去、走回来再接走路或加工品都到不了出口)(VOD-XL-RS-01)")
    val, c, real, _pb = best
    if not _plan_ok(plan):
        fits, free_txt = True, "不带据点没有路线"
    else:
        fits = val >= plan.value - loss * abs(plan.value)
        free_txt = f"不带据点 {plan.value:.1f}"
    if fits:
        real = dataclasses.replace(real, alternatives=([f"不进据点的路线 得分{plan.value:.1f}"] if _plan_ok(plan) else [])
                                   + list(plan.alternatives or [])[:2])
        return real, (f"VOD-XL-RS-01 排进居民据点 {lab[c]}: 得分 {val:.1f}({free_txt}; 血狼 BV18yM26MEzE 0:14 「双黄店 + "
                      f"一场居民据点是必打」)"), True, None
    why = f"居民据点 {lab[c]}: 带上它得分 {val:.1f} 比不带的 {plan.value:.1f} 低 >{loss:.0%} → 不强求(VOD-XL-RS-01 软目标)"
    return plan, why, False, why


# VOD-ECON-GS-01 (收藏品方法_VOD综合_2026-11-13 §1 M1 / §2-1 / §2-6; 青岛萌香 BV1aqWa66EUV 三层 19→32、四层 54→77、五层
# 80→99, each floor 50–153 锭 into a 诡意行商; run 25 entered none on floors 4–5): floors 3–5 commit a plan with one
# 诡意行商, entered with cash ≥ cash_target (多边 ≥80).  Short of it → the 诡意行商 is gated behind an unvisited 秘境行商
# (sell the naturals there first).  Soft-required like VOD-XL-RS-01: the same request (exits / 追猎 / AP reserve / jetpack
# never to shops unchanged), only the shop gets a search bonus, the plan is re-scored without it and taken when it scores
# ≥ (1 − max_value_loss) of the plan without.  Off when the squad's own rule skips 诡意行商 on this floor (文明开化 CIV-70).
STRANGE_GOAL_KEY = "route_hints.strange_shop_goal"
STRANGE_GOAL_CITES = ["VOD-ECON-GS-01", "青岛萌香 BV1aqWa66EUV"]


def strange_goal_cfg(ctx: T.Ctx) -> dict:
    v = pe.pd_get(ctx.pd, STRANGE_GOAL_KEY, None)
    return v if isinstance(v, dict) and v.get("enabled", True) else {}


def strange_goal_active(ctx: T.Ctx, floor: Optional[int]) -> tuple[bool, str]:
    """(on, why-not).  Floors route_hints.strange_shop_goal.floors (3, 4, 5); off when policy_shop's squad rule leaves
    a 诡意行商 without buying on this floor (文明开化 二~四层, shops.strange_merchant.visit_by_floor / CIV-70)."""
    cfg = strange_goal_cfg(ctx)
    if not cfg:
        return False, "VOD-ECON-GS-01 数据没开"
    floors = {int(x) for x in (cfg.get("floors") or []) if isinstance(x, (int, float)) and not isinstance(x, bool)}
    if floor is None or int(floor) not in floors:
        return False, f"第{floor}层不在 VOD-ECON-GS-01 的层"
    try:
        from bfpilot import policy_shop as PS             # lazy: policy_shop imports policy_nodes lazily too
        skip = PS._strange_skip_reason(int(floor), ctx)
    except Exception:                                   # noqa: BLE001 - an extra rule never breaks the route
        skip = None
    if skip:
        return False, f"{skip}(分队规则, VOD-ECON-GS-01 本层不排诡意行商)"
    return True, ""


def strange_goal_money(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict]) -> dict:
    """{'cash', 'target', 'sell_here', 'sell_secret', 'direct', 'via', 'unknown', 'text', 'min_cash'} for the goal:
    direct = cash + what the 诡意行商 itself buys (三层: no naturals, only 回声玉米 + other parts), via = cash + what a
    秘境行商 buys (policy_shop.funding_capacity; an unknown 估价 counts 0)."""
    cfg = strange_goal_cfg(ctx)
    v = vars or {}
    cash = v.get("cash") if v.get("cash") is not None else getattr(ctx.state, "ingots", None)
    cash = int(cash) if isinstance(cash, (int, float)) and not isinstance(cash, bool) else None
    prof = squad_profile(ctx)
    target = (cfg.get("cash_target_by_profile") or {}).get(prof, cfg.get("cash_target", 50))
    target = int(target) if isinstance(target, (int, float)) and not isinstance(target, bool) else 50
    nat_from = int(cfg.get("strange_buys_naturals_from_floor", 4) or 4)
    sell_here = sell_secret = None
    try:
        from bfpilot import policy_shop as PS
        if PS.GR_F3_STRANGE_BUYS_NAT_ON:
            nat_from = min(nat_from, PS.GR_F3_STRANGE_NAT_FLOOR)   # GR-F3-NAT: the floor-3 诡意行商 buys 自然物
        excl = ("natural",) if floor is not None and int(floor) < nat_from else ()
        sell_here = PS.funding_capacity(ctx, floor, "strange", exclude_cats=excl)
        sell_secret = PS.funding_capacity(ctx, floor, "secret")
    except Exception:                                   # noqa: BLE001
        pass
    unknown = sell_here is None or sell_secret is None
    exp_note = ""
    ex = cfg.get("expected_sale") if isinstance(cfg.get("expected_sale"), dict) else {}
    if unknown and ex and ex.get("enabled") is not False:
        # VOD-MZ-RT-01 (绵阳怪兽 BV1i8Wa6LE4k 1:29:51 四层入口 27 锭 估价 250, 绿店 3 步没去): an unknown 估价 no longer
        # counts 0 — the known part values + factor × the shop page's 估价 (valuation) are the expected sale income
        try:
            from bfpilot import policy_loot as L
            from bfpilot import policy_shop as PS
            val = L.var(ctx, "valuation")
            fac = float(ex.get("valuation_factor", 0.5) or 0.0)
            for kind in ("strange", "secret"):
                if (sell_here if kind == "strange" else sell_secret) is not None:
                    continue
                excl = ("natural",) if kind == "strange" and floor is not None and int(floor) < nat_from else ()
                est = int(PS.funding_capacity(ctx, floor, kind, exclude_cats=excl, partial=True) or 0)
                if val is not None and not excl:
                    est = max(est, int(float(val) * fac))
                if kind == "strange":
                    sell_here = est
                else:
                    sell_secret = est
            exp_note = " (估价未知部分按预计卖货收入算, VOD-MZ-RT-01)"
        except Exception:                               # noqa: BLE001
            pass
    c0 = cash or 0
    direct = c0 + int(sell_here or 0)
    via = c0 + max(int(sell_secret or 0), int(sell_here or 0))
    txt = (f"现金{cash if cash is not None else '?'}" + (f"+诡意行商可卖{sell_here}" if sell_here else "")
           + (f"(黄店可卖{sell_secret})" if sell_secret and sell_secret != sell_here else "")
           + (" 零件估价有未知" if unknown else "") + exp_note + f" → 进绿店目标 ≥{target}")
    return {"cash": cash, "target": target, "sell_here": sell_here, "sell_secret": sell_secret, "direct": direct,
            "via": via, "unknown": unknown, "text": txt, "min_cash": int(cfg.get("min_cash", 25) or 0)}


def _visit_order(p: Any) -> list:
    return [lg.dst for lg in (p.legs or []) if lg.purpose == "visit"] if p is not None else []


def _secret_before(p: Any, cell: Cell, secrets: Any) -> bool:
    order = _visit_order(p)
    if cell not in order:
        return False
    return any(c in secrets for c in order[:order.index(cell)])


def strange_goal_plan(r: Any, g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int], plan: Any,
                      vars: Optional[dict] = None, keep: Any = frozenset()
                      ) -> tuple[Any, str, bool, Optional[str], Optional[dict]]:
    """VOD-ECON-GS-01 at commit time → (plan, reason note, applied, 清单 line or None, goal record or None).
    keep = cells an earlier goal put into the plan (VOD-XL-RS-01 据点): they get the same search bonus and must stay.
    The goal record ({'cell', 'cash_goal', 'presell'}) goes into the committed floor plan (policy_shop reads the cash
    goal through flags.plan_ahead)."""
    on, why_off = strange_goal_active(ctx, floor)
    cands = sorted(c for c, gn in g.nodes.items() if gn.kind == K.STRANGE_SHOP and not gn.visited and c != g.player)
    if not on:
        return plan, (why_off if cands and "分队规则" in why_off else ""), False, None, None
    hammer_all = bool(WIN_HAMMER_BONUS_ON and pe.holds(ctx.state, HAMMER) and floor is not None
                      and int(floor) in ZS_HM01_FLOORS)
    if any(gn.kind == K.STRANGE_SHOP and gn.visited for gn in g.nodes.values()) and not (hammer_all and cands):
        # WIN-RT-HAMMER (余余银 M8): with 锈蚀的铁锤 on floors 4–6 every reachable 诡意行商 stays a goal, not only the first
        return plan, "本层已进过诡意行商(VOD-ECON-GS-01 ✓)", False, None, None
    money = strange_goal_money(ctx, floor, vars)
    if not cands:
        # §2-6 floor-start note: no 诡意行商 revealed yet (the unknown 诡秘 keep their shop prior)
        return plan, f"本层还没看到诡意行商({money['text']}; VOD-ECON-GS-01)", False, None, None
    lab = {c: f"{g.nodes[c].label}{c}" for c in cands}
    valid = [c for c in cands if c not in req.forbidden and (req.values.get(c) or 0.0) > 0]
    if not valid:
        why = "; ".join(f"{lab[c]} " + ("禁止进入(规则)" if c in req.forbidden else "价值0") for c in cands)
        return plan, "", False, f"诡意行商不能进: {why} → 本层没有绿店(VOD-ECON-GS-01)", None
    secrets = frozenset(c for c, gn in g.nodes.items() if gn.kind == K.SECRET_SHOP and not gn.visited
                        and c != g.player and c not in req.forbidden and (req.values.get(c) or 0.0) > 0)
    cfg = strange_goal_cfg(ctx)
    short = money["direct"] < money["target"]
    want_secret = bool(short and secrets and cfg.get("presell_at_secret", True) and money["via"] > money["direct"])
    keep = frozenset(c for c in (keep or ()) if c in g.nodes)
    hit = [c for c in valid if c in _plan_visits(plan)]
    if _plan_ok(plan) and hit and (not want_secret or _secret_before(plan, hit[0], secrets)):
        pre = _secret_before(plan, hit[0], secrets)
        return plan, (f"本层规划含诡意行商 {lab[hit[0]]}" + ("(先去秘境行商卖货)" if pre else "")
                      + f"({money['text']})(VOD-ECON-GS-01 ✓)"), True, None, \
            {"cell": list(hit[0]), "cash_goal": money["target"], "presell": pre}
    loss = float(cfg.get("max_value_loss", 0.2) or 0.0)
    bonus = float(cfg.get("search_bonus", 500.0) or 500.0)
    groups = []
    if want_secret:
        groups.append(("先黄店卖货", True))
    if not short or money["direct"] >= money["min_cash"]:
        groups.append(("直接", False))
    if not groups:
        why = (f"诡意行商 {', '.join(lab[c] for c in valid)}: {money['text']}, 现金 + 可卖 {money['direct']} <"
               f"{money['min_cash']} 且没有能先卖货的秘境行商 → 不强求(VOD-ECON-GS-01)")
        return plan, why, False, why, None

    def _search(c: Cell, gate: bool) -> Optional[tuple]:
        rq = req
        if gate:
            gd = dict(getattr(req, "gated", None) or {})
            if c in gd:                               # an existing gate (储藏室 M-22 …) stays; one gate set per cell
                return None
            gd[c] = secrets
            rq = _set_req(req, gated=gd)
        vals = dict(rq.values)
        vals[c] = vals[c] + bonus
        for k in keep:
            if k in vals:
                vals[k] = vals[k] + bonus
        try:
            pb = r.plan(g, dataclasses.replace(rq, values=vals))
        except Exception:                             # noqa: BLE001 - a failed candidate never blocks the route
            return None
        if not _plan_ok(pb) or c not in _plan_visits(pb) or not keep <= _plan_visits(pb):
            return None
        if gate and not _secret_before(pb, c, secrets):
            return None
        real = None
        if hasattr(r, "replay"):
            try:
                real = r.replay(g, rq, [(lg.mode, lg.dst, lg.purpose) for lg in pb.legs])
            except Exception:                         # noqa: BLE001 - a replay failure falls back to the estimate
                real = None
        if real is None:
            real = dataclasses.replace(pb, value=pb.value - bonus * (1 + len(keep & _plan_visits(pb))))
        else:
            real = dataclasses.replace(real, notes=list(pb.notes or []))
        return real.value, c, real

    tried = []
    for how, gate in groups:
        best = None
        for c in valid:
            res = _search(c, gate)
            if res is not None and (best is None or res[0] > best[0] + 1e-9):
                best = res
        if best is None:
            tried.append(f"{how}: 行动力 / 路线限制内到不了(进店后还要能走到出口)")
            continue
        val, c, real = best
        fits = (not _plan_ok(plan)) or val >= plan.value - loss * abs(plan.value)
        free_txt = f"不带绿店 {plan.value:.1f}" if _plan_ok(plan) else "不带绿店没有路线"
        if not fits:
            tried.append(f"{how}: 带上 {lab[c]} 得分 {val:.1f} 比{free_txt}低 >{loss:.0%}")
            continue
        real = dataclasses.replace(real, alternatives=([f"不进诡意行商的路线 得分{plan.value:.1f}"] if _plan_ok(plan)
                                                       else []) + list(plan.alternatives or [])[:2])
        pre = _secret_before(real, c, secrets)
        note = (f"VOD-ECON-GS-01 排进诡意行商 {lab[c]}" + ("(先去秘境行商卖自然物 / 零件)" if pre else "")
                + f": 得分 {val:.1f}({free_txt}; {money['text']}; 青岛萌香三~五层每层买空一家绿店)")
        return real, note, True, None, {"cell": list(c), "cash_goal": money["target"], "presell": pre}
    res_ap = int(getattr(req, "reserve_ap", 0) or 0)
    lim = f"行动力 {req.ap}" + (f", 出层后要留 {res_ap}" if res_ap else "")
    if _plan_ok(plan) and hit:
        # the plan has the 诡意行商, only the 「先卖货」 order did not fit: keep it, say so
        return plan, (f"本层规划含诡意行商 {lab[hit[0]]}({money['text']}; 先去秘境行商卖货的顺序走不通: "
                      f"{'; '.join(tried) or '?'}; {lim})(VOD-ECON-GS-01)"), True, None,             {"cell": list(hit[0]), "cash_goal": money["target"], "presell": False}
    why = (f"诡意行商 {', '.join(lab[c] for c in valid)} 没排进本层规划({'; '.join(tried) or '?'}; {lim}; "
           f"{money['text']}) → 不强求(VOD-ECON-GS-01 软目标)")
    return plan, why, False, why, None


# VOD-TN-RISK-01 (幻术杯 特南辛罗 BV1f7WD6KEWG 31:57–38:29: 三层 AP3 锭10 命2/4 盾2, 唯一的六星是精二机械师, 本层没进绿店,
# 直接打险路恶敌「侵占家园」18/37 败北; 解说 30:40 / 37:37 / 38:43 「三层得去绿店补战力」, 30:51 「应该先打理想源」).  Before
# the floor-3 boss: ≤ max_e2_six_star formal E2 6★ (hired / 应急 / support_temp / emergency / the temporary 机械师 never
# count; 先行一步 away members are not in the boss fight), known 目标生命 + 护盾 ≤ max_life_shield (a stale life is an upper
# bound: battles only take life), no 诡意行商 entered on this floor → the floor plan takes a reachable 诡意行商 (else the
# 理想源) with the VOD-ECON-GS-01 search bonus and a wide value tolerance; the 黄店 keeps its cash for that 绿店 and sells
# the growth naturals (policy_shop).  Exits / 追猎 / jetpack-only-exits / AP reserve are the same request (unchanged).
TN_RISK_KEY = "vod_tn.f3_boss_power_risk"
TN_RISK_ON = True                       # module switch (old exact tests patch it off)
TN_RISK_CITES = ["VOD-TN-RISK-01", "特南辛罗 BV1f7WD6KEWG 38:43"]


def boss_risk_cfg(ctx: T.Ctx) -> dict:
    if not TN_RISK_ON:
        return {}
    v = pe.pd_get(ctx.pd, TN_RISK_KEY, None)
    return v if isinstance(v, dict) and v.get("enabled", True) else {}


def formal_e2_six_stars(ctx: T.Ctx) -> list:
    """Formal E2 6★ members (the squad's own; hired / 应急 / support_temp / emergency / temporary 机械师 / away never)."""
    out = []
    for o in ctx.state.squad or []:
        if not o.promoted or o.hired or o.away or pe.temp_mechanic_entry(o) or \
                (getattr(o, "source", "") or "") in ("support_temp", "emergency", "hire"):
            continue
        if _is_six_star(ctx, o.name):
            out.append(o.name)
    return out


def strange_visited_on_floor(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph] = None) -> bool:
    if g is not None and any(gn.kind == K.STRANGE_SHOP and gn.visited for gn in g.nodes.values()):
        return True
    fm = ctx.state.floors.get(str(floor)) if floor is not None else None
    if fm is None:
        return False
    if any(m.kind == "strange" and (m.visits or m.bought or m.done) for m in fm.shops.values()):
        return True
    return any(n.kind == K.STRANGE_SHOP and n.visited for n in fm.nodes.values())


def boss_power_risk(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph] = None) -> tuple[bool, str]:
    """(on, why) for VOD-TN-RISK-01 on this floor; off when data is off, the floor is not listed, life is unknown or
    the floor's 诡意行商 was already entered."""
    cfg = boss_risk_cfg(ctx)
    if not cfg or floor is None:
        return False, ""
    if int(floor) not in {int(x) for x in (cfg.get("floors") or [3]) if isinstance(x, (int, float))}:
        return False, ""
    st = ctx.state
    if st.life is None:
        return False, "VOD-TN-RISK-01: 目标生命未知"
    life_sh = int(st.life) + int(getattr(st, "shield", None) or 0)
    if life_sh > int(cfg.get("max_life_shield", 4)):
        return False, ""
    e2 = formal_e2_six_stars(ctx)
    if len(e2) > int(cfg.get("max_e2_six_star", 1)):
        return False, ""
    if strange_visited_on_floor(ctx, floor, g):
        return False, "本层已进过诡意行商(VOD-TN-RISK-01 ✓)"
    six = "、".join(e2) if e2 else "没有"
    return True, (f"三层 boss 前战力不够: 精二六星{six}(≤{cfg.get('max_e2_six_star', 1)} 个), 目标生命+护盾 {life_sh}"
                  f"(≤{cfg.get('max_life_shield', 4)}), 本层还没进诡意行商 → 先去绿店补战力(VOD-TN-RISK-01 特南辛罗 "
                  f"BV1f7WD6KEWG 三层直接打 boss 18/37 败北)")


def boss_risk_plan(r: Any, g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int], plan: Any,
                   vars: Optional[dict] = None, keep: Any = frozenset()
                   ) -> tuple[Any, str, bool, Optional[str], Optional[dict]]:
    """VOD-TN-RISK-01 at commit time, after VOD-ECON-GS-01 did not put a 诡意行商 into the plan → (plan, note, applied,
    清单 line or None, goal record or None).  Candidates: the unvisited valued 诡意行商 (gated behind an unvisited 秘境行商
    first when one is valued — sell the growth naturals there; floor 3 绿店 do not buy naturals), else the 理想源
    (vars._utopia_cells).  A candidate is taken when it reaches an exit and scores ≥ (1 − max_value_loss) of the plan
    without it."""
    on, why = boss_power_risk(ctx, floor, g)
    if not on:
        return plan, "", False, None, None
    cfg = boss_risk_cfg(ctx)
    kind_of = {}
    for c, gn in g.nodes.items():
        if c == g.player or gn.visited or c in req.forbidden or (req.values.get(c) or 0.0) <= 0:
            continue
        if gn.kind == K.STRANGE_SHOP:
            kind_of[c] = "strange"
    if not kind_of and cfg.get("utopia_fallback", True):
        for c in (vars or {}).get("_utopia_cells") or ():
            gn = g.nodes.get(c)
            if gn is not None and c != g.player and not gn.visited and c not in req.forbidden \
                    and (req.values.get(c) or 0.0) > 0:
                kind_of[c] = "utopia"
    if not kind_of:
        line = f"{why}; 但本层没有能进的诡意行商 / 理想源 → 照常规划(VOD-TN-RISK-01)"
        return plan, line, False, line, None
    lab = {c: f"{g.nodes[c].label}{c}" for c in kind_of}
    hit = [c for c in sorted(kind_of) if c in _plan_visits(plan)]
    if _plan_ok(plan) and hit:
        rec = {"cell": list(hit[0]), "cash_goal": int(cfg.get("cash_goal", 40)), "presell": False,
               "risk": "VOD-TN-RISK-01", "kind": kind_of[hit[0]]}
        return plan, f"本层规划已含 {lab[hit[0]]}({why})", True, None, rec if kind_of[hit[0]] == "strange" else None
    secrets = frozenset(c for c, gn in g.nodes.items() if gn.kind == K.SECRET_SHOP and not gn.visited
                        and c != g.player and c not in req.forbidden and (req.values.get(c) or 0.0) > 0)
    loss = float(cfg.get("max_value_loss", 1.0) or 0.0)
    bonus = float(cfg.get("search_bonus", 500.0) or 500.0)
    keep = frozenset(c for c in (keep or ()) if c in g.nodes)

    def _search(c: Cell, gate: bool) -> Optional[tuple]:
        rq = req
        if gate:
            gd = dict(getattr(req, "gated", None) or {})
            if c in gd:
                return None
            gd[c] = secrets
            rq = _set_req(req, gated=gd)
        vals = dict(rq.values)
        vals[c] = vals[c] + bonus
        for k in keep:
            if k in vals:
                vals[k] = vals[k] + bonus
        try:
            pb = r.plan(g, dataclasses.replace(rq, values=vals))
        except Exception:                             # noqa: BLE001 - a failed candidate never blocks the route
            return None
        if not _plan_ok(pb) or c not in _plan_visits(pb) or not keep <= _plan_visits(pb):
            return None
        if gate and not _secret_before(pb, c, secrets):
            return None
        real = None
        if hasattr(r, "replay"):
            try:
                real = r.replay(g, rq, [(lg.mode, lg.dst, lg.purpose) for lg in pb.legs])
            except Exception:                         # noqa: BLE001
                real = None
        if real is None:
            real = dataclasses.replace(pb, value=pb.value - bonus * (1 + len(keep & _plan_visits(pb))))
        else:
            real = dataclasses.replace(real, notes=list(pb.notes or []))
        return real.value, c, real

    try:
        from bfpilot import policy_shop as _PS
        nat_ok = bool(_PS.GR_F3_STRANGE_BUYS_NAT_ON)     # GR-F3-NAT: the 绿店 buys the naturals → no 黄店-first gate
    except Exception:                                   # noqa: BLE001
        nat_ok = False
    groups = ([("先黄店卖货", True)] if secrets and not nat_ok and any(k == "strange" for k in kind_of.values())
              else []) + [("直接", False)]
    tried = []
    for how, gate in groups:
        best = None
        for c in sorted(kind_of):
            if gate and kind_of[c] != "strange":
                continue
            res = _search(c, gate)
            if res is None:
                continue
            # a 诡意行商 beats the 理想源 (the 绿店 is the power buy); same kind → the better score
            rank = (1 if kind_of[c] == "strange" else 0, res[0])
            if best is None or rank > best[0]:
                best = (rank, res)
        if best is None:
            tried.append(f"{how}: 行动力 / 路线限制内到不了(进店后还要能走到出口)")
            continue
        val, c, real = best[1]
        free_txt = f"不带 {plan.value:.1f}" if _plan_ok(plan) else "不带没有路线"
        if _plan_ok(plan) and val < plan.value - loss * abs(plan.value):
            tried.append(f"{how}: 带上 {lab[c]} 得分 {val:.1f} 比{free_txt}低 >{loss:.0%}")
            continue
        real = dataclasses.replace(real, alternatives=([f"不先补战力的路线 得分{plan.value:.1f}"] if _plan_ok(plan)
                                                       else []) + list(plan.alternatives or [])[:2])
        pre = _secret_before(real, c, secrets)
        note = (f"VOD-TN-RISK-01 排进{'诡意行商' if kind_of[c] == 'strange' else '理想源'} {lab[c]}"
                + ("(先去秘境行商卖成长自然物)" if pre else "") + f": 得分 {val:.1f}({free_txt}; {why})")
        rec = {"cell": list(c), "cash_goal": int(cfg.get("cash_goal", 40)), "presell": pre, "risk": "VOD-TN-RISK-01",
               "kind": kind_of[c]}
        return real, note, True, None, rec if kind_of[c] == "strange" else None
    line = (f"{why}; {', '.join(lab[c] for c in sorted(kind_of))} 排不进本层规划({'; '.join(tried) or '?'}) → 照常规划"
            f"(VOD-TN-RISK-01)")
    return plan, line, False, line, None


# VOD-XL2-UT-01 (血狼 BV1y2xh6aEHY 32:20 「邦肯定是要拆的」, 1:00:40 「拆完邦才有后续」, 1:27:00, 2:50:00 「直接喷了 把它拆了」;
# 金乌 二层清邦第一): on 文明开化 floors the 理想源 (拆邦: +2 行动力 +4 藏) is the FIRST stop of the committed plan.  Data
# route_hints.utopia_anchor (overlay 89c).  实托邦 rules stay: a forbidden / 0-value 理想源 (圆石技艺 无对策, 打/跳表 跳 …) is
# never forced.  When walking cannot reach it first, the one-shot 一次性喷气背包 may fly there (user 11-13: only to a node
# worth ≥80, never a shop; the 理想源 is the only non-exit landing cell it gets here); on floor 5 only while another 0-AP
# boss entry (a second jetpack use / 紧急逃生座椅) stays for the boss (LRG #29⑧).
UTOPIA_ANCHOR_KEY = "route_hints.utopia_anchor"
UTOPIA_ANCHOR_CITES = ["VOD-XL2-UT-01", "血狼破军 BV1y2xh6aEHY 1:00:40"]
JETPACK = "一次性喷气背包"


def utopia_anchor_cfg(ctx: T.Ctx) -> dict:
    v = pe.pd_get(ctx.pd, UTOPIA_ANCHOR_KEY, None)
    return v if isinstance(v, dict) and v.get("enabled", True) else {}


def _first_visit(p: Any) -> Optional[Cell]:
    for lg in (p.legs or []) if p is not None else []:
        if lg.purpose == "visit" and (lg.value or 0) > 0:
            return lg.dst
    return None


def _utopia_first(p: Any, ucells: frozenset, on_path: frozenset) -> bool:
    """The plan's valued visits before its first 理想源 visit are all on the way there (none = 理想源 first)."""
    for lg in p.legs or []:
        if lg.purpose != "visit" or (lg.value or 0) <= 0:
            continue
        if lg.dst in ucells:
            return True
        if lg.dst not in on_path:
            return False
    return False


def _cells_on_shortest_paths(g: FloorGraph, targets: frozenset) -> frozenset:
    """Cells (targets excluded) on some shortest walk from the player to any target cell (graph adjacency)."""
    dp = _bfs_steps(g)
    out: set = set()
    for t in targets:
        if t not in dp:
            continue
        dt = {t: 0}
        q = deque([t])
        while q:
            c = q.popleft()
            for n in g.adj.get(c, ()):
                if n not in dt:
                    dt[n] = dt[c] + 1
                    q.append(n)
        out |= {c for c in dp if c != t and c in dt and dp[c] + dt[c] == dp[t]}
    return frozenset(out - {g.player})


def utopia_anchor_plan(r: Any, g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int], plan: Any,
                       vars: dict) -> tuple[Any, str, bool, PlanRequest]:
    """VOD-XL2-UT-01 at commit time → (plan, note, applied, request the plan was made under — the settlement goal
    plans under it so 「先拆邦」 stays first).  Candidates (all under the same request otherwise):
      ① every other valued stop gated behind the 理想源 (route.gated) → walks there first;
      ② ① with the 喷气背包 allowed to land on the 理想源 only (exit_only lifted for that leg, item_never = all else);
    a candidate is taken when it scores ≥ (1 - max_value_loss) of the free plan; else the free plan stays (note says
    why).  Off: other squads, floors outside cfg.floors, no / cleared / forbidden / 0-value 理想源, a plan that already
    visits it first."""
    cfg = utopia_anchor_cfg(ctx)
    if not cfg or floor is None:
        return plan, "", False, req
    sq = cfg.get("squad")
    if sq and squad_profile(ctx) != sq:
        return plan, "", False, req
    if int(floor) not in {int(x) for x in (cfg.get("floors") or []) if isinstance(x, (int, float))}:
        return plan, "", False, req
    cells = sorted(c for c in (vars.get("_utopia_cells") or ()) if c in g.nodes and not g.nodes[c].visited
                   and c != g.player and c not in req.forbidden and (req.values.get(c) or 0.0) > 0)
    if not cells:
        return plan, "", False, req
    lab = ", ".join(f"{g.nodes[c].label}{c}" for c in cells)
    ucells = frozenset(cells)
    # walking: the nodes ON a shortest walk to the 理想源 are entered on the way (walking through a node = visiting it)
    on_path = _cells_on_shortest_paths(g, ucells)
    if _plan_ok(plan) and _utopia_first(plan, ucells, on_path):
        return plan, f"本层第一站拆邦 {lab}(VOD-XL2-UT-01 ✓)", True, req
    exits = set(req.exits or {}) | set(getattr(req, "visit_exits", ()) or ())
    gates = {c: ucells for c, v in (req.values or {}).items()
             if c not in ucells and c not in exits and (v or 0.0) > 0 and c in g.nodes}
    gates.update(dict(getattr(req, "gated", {}) or {}))      # the existing gates (储藏室 M-22) stay as they are
    loss = float(cfg.get("max_value_loss", 0.15) or 0.0)
    cands = []
    req_a = _set_req(req, gated={c: gs for c, gs in gates.items() if c not in on_path})
    cands.append(("步行", req_a))
    jet = next((i for i in req.items or [] if i.name == JETPACK and i.uses_left > 0), None)
    if jet is not None and cfg.get("jetpack", True):
        spare = jet.uses_left >= 2 or any(i.name == "紧急逃生座椅" and i.uses_left > 0 for i in req.items or [])
        if int(floor) != 5 or spare:
            items = [dataclasses.replace(i, exit_only=False, max_spend=1) if i is jet else i for i in req.items]
            inever = dict(getattr(req, "item_never", {}) or {})
            inever[JETPACK] = frozenset(inever.get(JETPACK, frozenset())) | frozenset(
                c for c in g.nodes if c not in ucells)
            cands.append(("喷气背包", _set_req(req, gated=gates, items=items, item_never=inever)))
    best = None
    for how, rq in cands:
        try:
            p = r.plan(g, rq)
        except Exception:                              # noqa: BLE001 - a failed candidate never blocks the route
            continue
        if not _plan_ok(p) or not _utopia_first(p, ucells, on_path):
            continue
        if how == "喷气背包" and not any(lg.dst in ucells and lg.mode == JETPACK for lg in p.legs):
            how = "步行"
        if best is None or p.value > best[1].value + 1e-9:   # walking first on a tie (it is tried first)
            best = (how, p, rq)
    if best is None:
        return plan, f"拆邦 {lab} 排不成本层第一站(行动力 / 路线 / 喷气背包限制) → 照常规划(VOD-XL2-UT-01)", False, req
    how, p, rq = best
    if _plan_ok(plan) and p.value < plan.value - loss * abs(plan.value):
        return plan, (f"先拆邦 {lab} 的路线得分 {p.value:.1f} 比自由路线 {plan.value:.1f} 低 >{loss:.0%} → 不强求"
                      f"(VOD-XL2-UT-01)"), False, req
    p = dataclasses.replace(p, alternatives=([f"不先拆邦的路线 得分{plan.value:.1f}"] if _plan_ok(plan) else [])
                            + list(getattr(plan, "alternatives", None) or [])[:2])
    return p, (f"VOD-XL2-UT-01 本层第一站拆邦 {lab}({how}; 得分 {p.value:.1f}; 血狼 BV1y2xh6aEHY 1:00:40 「拆完邦才有"
               f"后续」)"), True, rq


def low_life_ominous_risk(floor: Optional[int], ctx: T.Ctx) -> bool:
    """H-06 / R-F-67: life ≤7 (or unknown / stale) on a floor with 居民据点 → an unrevealed 「未知的凶戾」 may be the
    据点, so it is never entered (review fix 2026-11-10; TEST_REPORT §6.7 had left it as a residual risk)."""
    return pe.life_for_rules(ctx.state) < settlement_min_life(ctx) and settlement_possible(floor, ctx)


def _template_exit_cells(g: FloorGraph, view: MapView) -> set[Cell]:
    """Cells the floor template / exit list names as an exit (险路尽头 / 小径 / BOSS): never a 据点."""
    r = _route()
    if r is None or not hasattr(r, "view_exit_cells") or g.anchor is None:
        return set()
    try:
        return {c for c, info in r.view_exit_cells(view, g.anchor).items()
                if getattr(info, "kind", None) in EXIT_KINDS}
    except Exception:
        return set()


def _map_plan_request(**kw: Any) -> PlanRequest:
    """route.MapPlanRequest (v0.3 options) when route is importable, else a plain PlanRequest."""
    try:
        from bfpilot.route import MapPlanRequest
        return MapPlanRequest(**kw)
    except Exception:                          # noqa: BLE001
        return PlanRequest(**kw)


def _set_req(req: PlanRequest, **kw: Any) -> PlanRequest:
    """Set v0.3 options; a plain PlanRequest (no such fields) is upgraded through route.MapPlanRequest."""
    fields_ = {f.name for f in dataclasses.fields(req)}
    if all(k in fields_ for k in kw):
        return dataclasses.replace(req, **kw)
    base = {f.name: getattr(req, f.name) for f in dataclasses.fields(req)}
    base.update(kw)
    return _map_plan_request(**base)


def _spend_ap_rule_applies(ctx: T.Ctx, floor: Optional[int], vars: dict) -> bool:
    """LRG #28 / #29⑦ switch: on, no preferred hunt, not the floor-5 tail."""
    hp0 = vars.get("_hunt_pref")
    return pe.pd_get(ctx.pd, "thresholds.spend_ap_before_dead_end", True) is not False \
        and not (hp0 is not None and getattr(hp0, "preferred", False)) and not floor5_tail(floor, vars)


def _dead_end_spend_replan(r, g: FloorGraph, view: MapView, ctx: T.Ctx, page: Optional[Page], vars: dict,
                           req: PlanRequest, plan) -> Optional[tuple]:
    """LRG #28: build_request keeps R-F-11 on whenever ANY 险路小径 is on the map.  When the plan still leaves through
    a 险路尽头 (the 小径 is out of reach), re-plan with R-F-11 off and take that plan when it is worth more and still
    ends in a 险路尽头.  None = keep the first plan."""
    if plan is None or plan.end != "exit" or plan.exit is None or vars.get("ap_low_rule_off"):
        return None
    goal = req.exits.get(plan.exit)
    if goal is None or goal.kind != K.DEAD_END:
        return None
    floor = vars.get("floor")
    if not _spend_ap_rule_applies(ctx, floor, vars):
        return None
    vars2 = dict(vars)
    vars2["ap_low_rule_off"] = True
    vars2.pop("_req_notes", None)
    try:
        req2 = build_request(g, view, ctx, page=page, vars=vars2)
        plan2 = r.plan(g, req2)
    except Exception:                                              # noqa: BLE001
        return None
    if plan2.end != "exit" or not plan2.legs or plan2.exit is None:
        return None
    g2 = req2.exits.get(plan2.exit)
    if g2 is None or g2.kind != K.DEAD_END or plan2.value <= plan.value + 1e-6:
        return None
    return plan2, req2, vars2


# VOD handover 2026-11-14 (knowledge/VOD学习_总交接_2026-11-14.md §5, overlay 89o):
ORDER_GATE_CYCLE_SAFE = True     # two macro order rules that gate cells behind each other: the earlier one stands
TS01_ID = "VOD-XL-TS-01"         # 血狼 BV18yM26MEzE 0:32–0:44 树洞(误入奇境)排在本层黄店之后 — an order rule in 89o
TS01_SOFT = True                 # soft: when that order would lose the 误入奇境 a plan without it visits → no order
TS01_CITES = [TS01_ID, "血狼破军 BV18yM26MEzE 0:32"]
# 2026-11-15 GUIDE-RECHECK GR-ORDER (audit B #1 「precedence pairs plus planned revisits」): the overlay 99g order rows
# (effect.soft) use the same gates as the 47 order rules, but (a) never gate a cell some other rule already gates (the
# gates are OR: adding one would weaken it), and (b) are soft like VOD-XL-TS-01: a plan that loses the ordered cell is
# re-planned without that order.  Exits / AP reserve / boss entry are untouched (0 AP at the boss, 先行一步 +60 and the
# 大红按钮 timing stay as they are).
GR_ORDER_ON = True
GR_F3_BLIND_ON = True           # 2026-11-15 GUIDE-RECHECK GR-F3-BLIND (MR-136)
GR_CIV_BLIND_UT_ON = True       # 2026-11-15 GUIDE-RECHECK GR-CIV-BLIND-UT (金乌 CIV-30)
GR_CIV_BLIND_UT_PEN = 20.0
GR_F3_BLIND_ITEMS = ("结构性原理", "一次性喷气背包", "老妈妈的融雪")


def _agent_fog_source(ctx, g, view, u, floor, exits, forbidden, impassable):
    """弥散虚雾 hides the stage name even when the source location is verified."""
    if (floor != 3 or ctx.state.floor != 3 or not getattr(ctx, "llm_active", False)
            or (getattr(ctx, "llm_session", None) or {}).get("mode") != "agent"
            or squad_profile(ctx) != CIV or u.theme != "弥散虚雾" or u.present is not True
            or u.cleared or u.source_why or len(u.source_cells) != 1):
        return None
    cell = next(iter(u.source_cells))
    node = g.nodes.get(cell)
    if (not node or node.kind != K.UNKNOWN_OMINOUS or node.visited or cell == g.player
            or cell in exits or cell in forbidden or cell in impassable or cell in _template_exit_cells(g, view)):
        return None
    # Use the same outline conflict and policy checks as the live map packet.
    from . import map_context
    info, verified = map_context._utopia(g, view, floor_mem(ctx, floor), ctx, [])
    if not verified or not info["active"]:
        return None
    marked = UTOPIA_MARK in UTOPIA_SOURCE_HINT_RE.sub("", _node_text(node))
    if not (info["outline"] or marked or cell in _flag_cells(ctx, f"utopia_source_f{floor}")):
        return None
    return cell


def tuning_entrance(g: FloorGraph, start: Optional[Cell]) -> Optional[Cell]:
    adjacent = [c for c in g.adj.get(start, ()) if g.nodes[c].kind == K.FATE and not g.nodes[c].visited]
    for c in adjacent:
        detail = g.nodes[c].detail
        if detail and detail.name == "调谐仪式":
            return c
    if len(adjacent) == 1:
        gn = g.nodes[adjacent[0]]
        if not gn.detail or gn.detail.name in ("", K.FATE.value):
            return gn.cell
    return None


def _fourth_shop_order_met(mem):
    """The fourth-floor order needs one earlier stop, even after its icon becomes ★ or ○."""
    if not mem or mem.floor != 4:
        return False
    eligible = {K.ENCOUNTER, K.NARROW, K.SETTLEMENT}
    for memo in mem.nodes.values():
        if not memo.visited:
            continue
        if memo.kind in eligible:
            return True
        if memo.detail and (T.node_kind(memo.detail.name or "") in eligible
                            or T.node_kind(memo.detail.kind_text or "") in eligible):
            return True
    return False


def build_request(g: FloorGraph, view: MapView, ctx: T.Ctx, *, page: Optional[Page] = None,
                  vars: Optional[dict] = None, direct=False) -> PlanRequest:
    vars = vars if vars is not None else map_vars(ctx, g, page)
    floor = vars.get("floor")
    ap = vars.get("ap")
    steps = _bfs_steps(g)
    values: dict[Cell, float] = {}
    forbidden: set[Cell] = set()
    impassable: set[Cell] = set()
    notes: list[str] = []
    life = pe.life_for_rules(ctx.state)
    min_life = settlement_min_life(ctx)
    enc_cash = int(pe.pd_get(ctx.pd, "thresholds.encounter_min_cash", 4) or 4)
    cash = vars.get("cash")
    ominous_risk = low_life_ominous_risk(floor, ctx)
    # v0.3: 实托邦 / 余径 cells and per-node context for node_value_why (CC-07, CC-08)
    utopia = utopia_info(ctx, floor, g, view)
    utopia_cells = {c for c in utopia.source_cells if not g.nodes[c].visited}
    remnant = remnant_cells(ctx, floor, g, view, vars)              # ARK70: + the separate 余径 island
    vars["_utopia_cells"] = utopia_cells
    vars["_remnant_cells"] = remnant
    vars["_main_encounter_slots"] = len(set(vars.get("_encounter_slot_cells", ())) - set(remnant))
    exact_f2 = (floor == 2 and view.template_fit == "吻合" and g.anchor
                and g.anchor.method == "template" and g.anchor.confidence == 1.0)
    vars["_f2_shop_spots"] = F2_SHOP_SIGHTINGS.get(view.template, ()) if exact_f2 else ()
    vars["_jw_f2_distances"] = (JW_F2_SECRET_DISTANCE if exact_f2 and view.template == "floor-2-01"
                                and squad_profile(ctx) == CIV else {})
    if remnant and floor == 3 and vars.get("target_ending") == "IV":
        _remnant_floor3_gate(ctx, g, remnant, vars)                      # M-RN-11 (凉笙 / 伯爵 playbook L326)
    if remnant and floor == 4:
        from bfpilot import vod_three_review as _vod3                    # VOD3-MB-RN-01 (真人不露相 BV1LbnR6eEKL 14:58)
        _vod3.remnant_floor4_shop_first(ctx, g, remnant, vars, floor)
    mem = floor_mem(ctx, floor)
    start = mem.start_cell if mem is not None and mem.start_cell is not None else None
    if floor == 1 and start is not None and squad_profile(ctx) == CIV:
        vars["_civ_f1_secrets"] = civ_f1_secret_options(g, start)
    vars["_start_steps"] = {}   # an unknown entrance cannot justify ruling out a node type by distance
    vars["_forward_search"] = set()
    if start is not None and start in g.nodes:
        vars["_adjacent_cells"] = set(g.adj.get(start, ()))
        ss = _bfs_from(g, start)
        vars["_start_steps"] = ss
        rad = int((pe.pd_get(ctx.pd, "route_hints.start_shop_radius.radius", 4) or 4))
        vars["_shop_near_start"] = any(gn.kind in (K.SECRET_SHOP, K.STRANGE_SHOP, K.EMERGENCY_AID)
                                       and ss.get(c, 99) <= rad for c, gn in g.nodes.items())
        if (floor == 2 and vars.get("forward_step_useful") and not (vars.get("_seen_counts") or {}).get("forward_step")
                and any(n.visited and n.kind == K.SECRET_SHOP for n in g.nodes.values())
                and any(name == "重弹簧" and uses > 0 for name, uses in carried_items(ctx))):
            # C01-138: only a zero-AP targeted jump can deliberately scout this cell. The random 小八界
            # remains under its own last-AP rule. Stop searching as soon as 先行一步 is revealed.
            spring = T.MOVE_ITEMS["重弹簧"]
            vars["_forward_search"] = {c for c in _route().item_targets(g, g.player, spring)
                                       if 2 <= ss.get(c, 99) <= 4 and not g.nodes[c].visited
                                       and g.nodes[c].kind == K.UNKNOWN_SECRET and not encounter_slot(g.nodes[c])}
    pact = bool(ctx.state.flags.get("sun_pact_done"))
    # only a fully matching template (吻合) may vouch that an unrevealed 凶戾 is the boss, not a 据点
    sure_anchor = g.anchor is not None and (g.anchor.confidence or 0.0) >= 1.0
    named_exits = _template_exit_cells(g, view) if (ominous_risk and sure_anchor) else set()
    storage_block = bool(vars.get("storage_utopia_active")) and bool(utopia_cells) and pe.pd_get(ctx.pd, "utopia.storage_gate", True) is not False   # user 2026-11-13 21:20: 实托邦 penalties are small
    storage_held: list = []
    gated: dict = {}
    # LRG #28 / #29⑦ (user 11-10 22:20, 手册01§3.3): the target exit is a 险路尽头 → spend the AP on valuable nodes
    # (R-F-11 off); with a 险路小径 (or a preferred hunt / the floor-5 tail) R-F-11 stays: AP may be carried.
    if _spend_ap_rule_applies(ctx, floor, vars):
        path_exit = any(gn.kind == K.PATH_EXIT and not gn.visited for gn in g.nodes.values())
        try:
            r0 = _route()
            if not path_exit and r0 is not None and g.anchor is not None and hasattr(r0, "view_exit_cells"):
                path_exit = any(getattr(i, "kind", None) == K.PATH_EXIT
                                for i in r0.view_exit_cells(view, g.anchor).values())
        except Exception:                                          # noqa: BLE001
            pass
        dead_end = any(gn.kind == K.DEAD_END and not gn.visited for gn in g.nodes.values())
        if dead_end and not path_exit and not vars.get("ap_low_rule_off"):
            vars["ap_low_rule_off"] = True
            notes.append("目标出口是险路尽头: 剩余行动力花在有价值节点上, 最后一步进尽头(LRG#28, 手册01§3.3)")
    # LRG #18: why each fight cell is forbidden (only the 'soft' reasons: skip verdict / 0-value fight)
    soft: dict = {}
    if ominous_risk and any(gn.kind == K.UNKNOWN_OMINOUS and not gn.visited and c not in named_exits
                            for c, gn in g.nodes.items()):
        notes.append("生命≤7/未知: 未知的凶戾可能是居民据点, 不进(H-06)")
    blind = no_blind_cells(g, view, ctx, floor, vars, utopia_cells | set(remnant))
    if blind:
        notes.append(f"第{floor}层不盲进未知的凶戾 / 关名未知的作战, 先探出关名(构史学泰斗 BV1t4nc6KESj; "
                     f"route_hints.no_blind_ominous)")
    for c, gn in g.nodes.items():
        if gn.badge == "兽头":
            impassable.add(c)
        # A resident can occupy a non-combat node. Its panel names the real battle.
        detail = gn.detail
        if c != g.player and not gn.visited and detail:
            emergency = gn.kind == K.EMERGENCY or "紧急" in (detail.kind_text or "")
            gate = _pond_march_gate(floor, detail.name, emergency, ctx, page)
            if gate:
                forbidden.add(c)
                notes.append(gate)
                continue  # Never put this in the soft list, even for transit or an ideal source.
        if (c != g.player and not gn.visited and detail and detail.name and "作战" in (detail.kind_text or "")
                and "占领了" in (detail.desc or "") and "居民" in detail.desc
                and battle_verdict(floor, detail.name, ctx, _node_vars(gn, vars))[0] == "skip"):
            forbidden.add(c)
            continue
        if c in remnant and pact and c != g.player:
            forbidden.add(c)                                             # 祭日之契: the 余径 is gone (CC-08)
            continue
        if gn.kind == K.SETTLEMENT and life < min_life:
            forbidden.add(c)                                             # H-06
            continue
        if gn.kind == K.UNKNOWN_OMINOUS and ominous_risk and not gn.visited and c not in named_exits:
            forbidden.add(c)                                             # H-06 / R-F-67: may be the 据点
            continue
        if c in blind:
            forbidden.add(c)                                             # 三层不盲跳 (route_nodes chunk 4)
            if gn.badge != "兽头" and c not in impassable:
                soft[c] = ("unknown", gn.kind)                           # LRG #18: forced only when no other way
            continue
        if gn.kind in SHOP_KINDS and ap is not None and ap <= 1:
            forbidden.add(c)                                             # R-F-13
        if (gn.kind in SHOP_KINDS or gn.kind == K.EMERGENCY_AID) and storage_block and not gn.visited \
                and (not utopia.range_cells or c in utopia.range_cells):
            # M-22: 储藏室 → clear the 理想源 first.  IT3-8: gated on the source (route.MapPlanRequest.gated)
            # instead of forbidden, so a floor whose way out passes a shop still has a route (source → shop).
            # v10 UT-15: only the shops inside the range (when known); 应急助力 counts as a shop (黑蓑)
            gated[c] = frozenset(utopia_cells)
            storage_held.append(c)
        if _button_node(c, gn, floor, vars):
            continue                                                     # valued below (last AP only) or never
        if gn.kind == K.ENCOUNTER and not _encounter_ok(gn, floor, cash, enc_cash, ctx=ctx, vars=vars):
            # R-E-01: not worth a visit → value 0.  Not forbidden: 「无路可走」 is an explicit exception, so the
            # planner may still pass through it as a 0-value transit stop when it is the only way out.
            continue
        if (gn.kind in BATTLE_KINDS or gn.kind == K.UNKNOWN_OMINOUS) and gn.kind != K.BOSS \
                and gn.detail is not None and gn.detail.name and c not in utopia_cells:
            verdict, _w = battle_verdict(floor, gn.detail.name, ctx, _node_vars(gn, vars))
            if verdict == "skip":
                forbidden.add(c)                                         # R-F-02
                if gn.badge != "兽头" and c not in impassable:
                    soft[c] = ("skip", gn.kind)                          # LRG #18
        if gn.kind in EXIT_KINDS:
            continue
        v, vwhy = node_value_why(gn, ctx, vars=vars, steps=steps.get(c))
        if v > 0 and c not in forbidden:
            values[c] = v
        elif v <= 0 and not gn.visited and gn.kind not in NO_TRANSIT_FIGHT_KINDS and _vetoed_why(vwhy):
            # MR3-nodes-015 (_triage G12): a non-battle node a rule vetoed (宏观 avoid never / 红雾 M-16 / M-19 set 0)
            # is not a corridor either — entering it would trigger the very node the rule keeps us out of
            forbidden.add(c)
        elif (gn.kind == K.EMERGENCY and vars.get("floor") in (4, 5) and not vars.get("has_e2_six_star")) or \
                ((not gn.visited or not gn.passable) and (gn.kind in NO_TRANSIT_FIGHT_KINDS or gn.badge == "兽头"
                                                          or c in utopia_cells)):
            # run 22 F4 (user （手动操作偏好）): every 紧急 on floors 4–5 is off-limits —
            # also one the user backed out of (the pilot sees it as visited and would jump onto it again)
            # a 0-value fight (skip verdict, M-08 life ≤7/unknown, M-15, R-F-11 AP ≤2 …) is never a transit stop:
            # route.py would otherwise enter it as a 'reposition' corridor, i.e. start that battle (R-F-02).
            forbidden.add(c)
            if gn.kind in FORCED_BATTLE_KINDS and gn.badge != "兽头" and c not in utopia_cells \
                    and c not in impassable and c not in soft:
                vd = "unknown"
                if gn.detail is not None and gn.detail.name:
                    vd = battle_verdict(floor, gn.detail.name, ctx, _node_vars(gn, vars))[0]
                soft[c] = (vd, gn.kind)                                  # LRG #18: a 0-value fight
    for c in sorted(soft):
        gn = g.nodes.get(c)
        cb = cobble_block(floor, gn.detail.name if gn is not None and gn.detail is not None else None, ctx)
        if cb:
            soft.pop(c)                                                  # never the forced fight (adversarial 11-13)
            notes.append(f"{gn.label}{c}: {cb}")
    vars["_soft_fight"] = soft
    vars["_forced_penalty"] = pe.pd_get(ctx.pd, "thresholds.forced_battle_penalty", None) or {}
    if storage_block and storage_held:
        notes.append(f"储藏室实托邦: {'范围内' if utopia.range_cells else '本层'}{len(storage_held)}个商店/应急助力"
                     f"先打理想源再进(栏位 −1/2/3、卖价打折; M-22, v10 UT-15)")
    # v10 UT-14 (blackflow.md §4.4 决策): 去温栏 / 黑流地脉 / 微型胶囊(中晚期) → in-range fights only after the 理想源;
    # no reachable 理想源 → in-range fights at half value (items fly past them, they are not corridors)
    if utopia_danger_listed(ctx, utopia) and utopia.range_cells:
        free_src = frozenset(c for c in utopia_cells if c not in forbidden)
        fac = float(pe.pd_get(ctx.pd, "utopia.in_range_battle_factor", 0.5) or 0.5)
        hit = []
        for c in sorted(utopia.range_cells):
            gn = g.nodes.get(c)
            if gn is None or gn.visited or c in utopia_cells or c not in values \
                    or gn.kind not in (K.BATTLE, K.EMERGENCY, K.UNKNOWN_OMINOUS):
                continue
            if free_src:
                gated[c] = gated.get(c, frozenset()) | free_src
            else:
                values[c] *= fac
            hit.append(c)
        if hit:
            notes.append(f"{utopia.theme}{utopia.phase or ''}实托邦: " + (
                f"先清理想源再打范围内的作战({len(hit)}个)" if free_src
                else f"理想源打不了: 范围内作战按{fac:g}倍价值, 用加工品绕过({len(hit)}个)") + "(blackflow.md §4.4, UT-14)")
    # v10 UT-21: the 理想源's value by kind / shops in range / 方针 cells ahead (only on a valued source)
    sb = pe.pd_get(ctx.pd, "utopia.source_bonus", None) or {}
    if isinstance(sb, dict) and sb:
        for c in utopia_cells:
            if values.get(c, 0) <= 0 or c in forbidden:
                continue
            add, why_b = 0.0, []
            if utopia_danger_listed(ctx, utopia) and utopia.theme != "黑流地脉":     # 黑流地脉: M-RN-21 already
                add += float(sb.get("danger", 0) or 0)
                why_b.append("有害实托邦")
            if utopia.theme == "储藏室":
                ns = sum(1 for x in utopia.range_cells if x in g.nodes and not g.nodes[x].visited
                         and (g.nodes[x].kind in SHOP_KINDS or g.nodes[x].kind == K.EMERGENCY_AID))
                if ns:
                    add += float(sb.get("storage_per_shop", 0) or 0) * ns
                    why_b.append(f"范围内{ns}个店")
            ppc = (sb.get("policy_per_cell") or {}).get(utopia.policy or "")
            if ppc and not civ_policy_immune(ctx):
                nv = sum(1 for x in utopia.range_cells if x in values and values[x] > 0 and x != c
                         and not g.nodes[x].visited)
                if nv:
                    add += float(ppc) * nv
                    why_b.append(f"方针{utopia.policy}×{nv}格")
            if add:
                values[c] += add
                notes.append(f"理想源 +{add:g}({', '.join(why_b)}; UT-21)")
    # route_hints.visit_order.rules[0] (手册01§2.6 / 05§6.1 重生之冰, R-F-80①): 打据点会驱逐全部流窜居民 → a valued
    # 据点 is entered only after a valued resident (gated: one of the residents first; 居民会游走, re-planned each hop)
    res_gate = resident_gate(g, values, forbidden, ctx)
    res_expels: dict = {}
    if res_gate:
        for c in res_gate[0]:
            gated[c] = gated.get(c, frozenset()) | res_gate[1]
            # LRG #96 (run 25 F5): an ORDER, not a prerequisite — the 据点 expels the residents (route.visit_expels):
            # residents first when both fit, else the 据点 alone (before: unplannable while the resident was out of reach)
            res_expels[c] = frozenset(res_gate[1])
        notes.append("先打流窜居民再打据点(打据点会驱逐全部居民, R-F-80①)")
    fs_gate = forward_step_gate(g, values, forbidden, ctx, vars)
    if fs_gate:
        for c in fs_gate[0]:
            gated[c] = gated.get(c, frozenset()) | fs_gate[1]
        notes.append("开拓者: 先行一步排在本层作战之后(派出的人下一层才回来; 我好长一管血条呢 BV1fEGc6AEaw)")
    # 宏观 order rules (_triage G2, user 2026-11-13 「…多边贸易分队的路径规划以及各种抉择…」): 「先黄店再树洞」「先清绿店
    # 再打紧急」… → an `after` cell only after one of the `before` cells (soft: dropped again when no exit is left)
    vars["_gated_base"] = {c: gs for c, gs in gated.items()}
    mg_notes = []
    gated_wo_ts = {c: gs for c, gs in gated.items()}       # VOD-XL-TS-01 soft: the same gates without that rule
    ts_cells: set = set()
    shop_order_only = set()
    cyc: list = []
    soft_ids = MP.order_soft_ids(ctx)
    for after_keys, before_keys, tag in MP.order_gates(ctx, floor, vars):
        rid = tag.split(" ")[0]
        civ_shop = rid == "MR3-ORD-F4-CIV" and floor == 4
        if civ_shop and _fourth_shop_order_met(floor_mem(ctx, floor)):
            notes.append("四层已走过不期、狭路或据点，不再要求绕到另一个未探索的节点才能进店。")
            continue
        if rid == "GR-ORD-F3-WL" and floor == 3 and rid in soft_ids:
            # This precedence is satisfied by an earlier visit. The current
            # values table only includes unspent nodes, so consult this floor.
            history = floor_mem(ctx, floor)
            if (ctx.state.flags.get("utopia_cleared_f3") or
                    (history and any(store.kind == "secret" and store.visits
                                     for store in history.shops.values()))):
                notes.append("本层已到访黄店或清除理想源，树洞无需再以普通作战为前置。")
                continue
        if rid in soft_ids and not GR_ORDER_ON:
            continue                                 # GR-ORDER switch off → the overlay 99g order rows are inert
        before_cells = frozenset(c for c in values if c not in forbidden and c in g.nodes
                                 and set(_policy_keys(g.nodes[c], vars)) & before_keys)
        if not before_cells:
            continue
        is_gr = rid in soft_ids                      # GR-ORDER (2026-11-15 GUIDE-RECHECK): soft precedence pair
        is_ts = TS01_ID in tag or is_gr
        hit = False
        for c, gn in g.nodes.items():
            if c in before_cells or gn.visited or c in forbidden or c not in values:
                continue
            if is_gr and c in gated:
                continue                             # GR-ORDER: never weakens a cell another rule already gates
            if set(_policy_keys(gn, vars)) & after_keys:
                bc = before_cells
                if ORDER_GATE_CYCLE_SAFE:
                    # VOD handover benchmark (run 25 F4, 多边): MR3-ORD-F45-1 「诡意行商 before 不期」 and
                    # MR4-ORD-F4-SHOPLAST 「不期 … before 诡意行商」 gated each behind the other → neither could ever be
                    # entered and the floor's only 诡意行商 silently dropped out of every plan.  A before cell that
                    # itself waits for c is no gate for c; nothing left → the earlier rule's order stands
                    bc = frozenset(b for b in before_cells if c not in gated.get(b, frozenset()))
                    if not bc:
                        cyc.append(f"{gn.label}{c}({tag.split(' ')[0]})")
                        continue
                if civ_shop and c not in gated:
                    shop_order_only.add(c)
                elif not is_ts:
                    shop_order_only.discard(c)
                gated[c] = gated.get(c, frozenset()) | bc
                if is_ts:
                    ts_cells.add(c)
                else:
                    gated_wo_ts[c] = gated_wo_ts.get(c, frozenset()) | bc
                hit = True
        if hit:
            mg_notes.append(f"{'/'.join(sorted(before_keys))} 在 {'/'.join(sorted(after_keys))} 之前({tag})")
    if mg_notes:
        notes.append("宏观顺序: " + "；".join(mg_notes))
    if cyc:
        notes.append("宏观顺序互相等待 → 先到的规则为准, 不再反向卡住: " + ", ".join(cyc))
    if ts_cells:
        vars["_ts01_soft"] = {"cells": sorted(ts_cells), "gated": gated_wo_ts}
    notes.extend(route_reminders(ctx, vars))
    exits = {c: e for c, e in exit_goals(g, ctx, vars).items() if c not in forbidden}
    # Exits the floor template names under an unrevealed label (B's note §4: grid_f2_floor-2-06 [↓3] is a
    # 险路尽头 shown as 未知的诡秘; run 5 left floor 2 through exactly that cell).  Integration fix 2026-11-10.
    tail5 = floor5_tail(floor, vars)
    boss_item = tail5 and fullmap_boss_item(ctx, floor) is not None
    for c, goal in template_exits(g, view, exits, forbidden, floor, boss_item_entry=boss_item, tail5=tail5).items():
        exits[c] = goal
        values.pop(c, None)
    f5 = floor5_fate_targets(g, ctx, vars, remnant)          # END-F5-FATE: 结局Ⅱ 进命运所指, 其他结局不误进
    if f5 is not None:
        mode, fcells, fwhy = f5
        if mode == "goal":
            for c in fcells:
                exits[c] = ExitGoal(kind=K.FATE, value=EXIT_BASE, leftover_ap_value=0.0)
                values.pop(c, None)
            for c in [c for c, e in exits.items() if e.kind in (K.BOSS, K.BOSS_UNSEEN)]:
                exits.pop(c)
        else:
            forbidden |= set(fcells)
            for c in fcells:
                values.pop(c, None)
        notes.append(fwhy)
    reserve = 0
    if floor == 5:
        te = vars.get("target_ending")
        # TEST_REPORT §6.1 (v0.2): endings I/III reserve 0 (the old default 2 left 2 AP unspent; run 5 used all 12)
        reserve = int(pe.pd_get(ctx.pd, "thresholds.floor5_reserve_ap_ending_II", 3) if te == "II"
                      else pe.pd_get(ctx.pd, "thresholds.floor5_reserve_ap_before_boss_I_III", 0) or 0)
    hl = hound_leak_reserve(g, values, ctx, vars)           # route_nodes chunk 5 (N14 漏猎犬 −1 行动力)
    if hl is not None:
        reserve += hl[0]
        notes.append(hl[1])
    hp: HuntPref = vars.get("_hunt_pref") or hunt_pref(floor, ctx, vars)
    # hunt_allowed + the user's answer (ask_user_if / flags.hunt_ack_f<n>) + the profile gates (final_check …)
    hunt_ok = hp.allowed
    if getattr(hp, "nr_hunt01", False):
        nr_cells = nr_hunt01_cells(g, values, forbidden, remnant)
        if not nr_cells:
            # VOD-NR-HUNT-01: no 紧急 / 余径 battle worth taking → the old route (boss); vars is the caller's dict, so
            # decide_map sees the same (non-NR) hunt preference
            vars[NR_HUNT01_OFF_VAR] = True
            hp_old = hunt_pref(floor, ctx, vars)
            vars.update({"_hunt_pref": hp_old, "hunt_preferred_this_floor": hp_old.preferred,
                         "ap_low_rule_off": bool(hp_old.preferred and hp_old.ap_low_off)})
            return build_request(g, view, ctx, page=page, vars=vars, direct=direct)
        for c in nr_cells:
            values[c] = values.get(c, 0.0) + NR_HUNT01_VALUE
        notes.append(hp.why[0] if hp.why else "VOD-NR-HUNT-01")
        notes.append("余径 / 紧急作战 +" + f"{NR_HUNT01_VALUE:g}: " + ", ".join(
            f"{g.nodes[c].label}{c}" for c in nr_cells) + " (VOD-NR-HUNT-01)")
    reveal = reveal_item(ctx, floor, g)
    # user 2026-11-13 run 24 F2 (「将所有的零件用于路径规划」): the floor-exit carry checklist (二层 常规腿 ≥2 + 1 全图飞)
    # is met by BUYING legs at the 黄店 (「黄店后补 2–3 个轮子 / 假肢」) — with an unvisited 黄店 on this floor and the cash to
    # buy, the movers in hand are free to get there instead of being hoarded
    cash_now = vars.get("cash") if vars.get("cash") is not None else getattr(ctx.state, "ingots", None)
    shop_ahead = any(gn.kind == K.SECRET_SHOP and not gn.visited for gn in g.nodes.values())
    carry_ok = not (shop_ahead and isinstance(cash_now, (int, float)) and cash_now >= SHOP_RESTOCK_CASH)
    # v10 M8-4 / T8-RF53 (宏观 §8.4, 金乌): floor 2, no 黄店 visited yet → the last 报废轮子 may find it
    yshop = floor == 2 and not any(gn.kind == K.SECRET_SHOP and gn.visited for gn in g.nodes.values()) \
        and not ctx.state.flags.get("secret_shop_visited_f2") and not ctx.state.flags.get("visited_secret_merchant_f2")
    # Carry targets are advice for the agent. Keep the guide route and compare
    # using ordinary movement parts, including a wheel to scout the F2 shop.
    # plan_items(carry=False) still applies named reserves and exit-only rules.
    compare_agent_legs = (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent"
    compare_legs = (carry_ok and floor == 2 and getattr(ctx, "llm_active", False)
                    and (compare_agent_legs or (squad_profile(ctx) == CIV and ctx.state.target_ending == "I")))
    items = plan_items(ctx, floor, reveal_item=reveal, carry=carry_ok, yellow_shop_hunt=yshop)
    # An ordinary leg can cash in a concept on F4 without touching the
    # last flight into the boss. Keep the original carry plan for comparison.
    if (floor == 4 and carry_ok and getattr(ctx, "llm_active", False)
            and (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent"
            and squad_profile(ctx) == CIV and ctx.state.target_ending == "I"
            and any(i.name in (JETPACK, "紧急逃生座椅") and i.uses_left == 1 for i in items)
            and any(pe.holds(ctx.state, name) for name in
                    ("白模狗","白模鱼","白模鸟","涂装佩洛","涂装阿戈尔","涂装坎诺特","洛伦茨之眼"))):
        compare_legs = True
    optional_legs = ()
    if compare_legs or (compare_agent_legs and carry_ok and getattr(ctx, "llm_active", False)
                        and floor in (3, 4, 5)):
        uncapped = plan_items(ctx, floor, reveal_item=reveal, carry=False, yellow_shop_hunt=yshop)
        optional_legs = tuple((old,new) for old,new in zip(items,uncapped)
                              if old != new and old.name == new.name and not new.exit_only
                              and MP.carry_group(old.name,old.spec) == "legs")
    # Preserve the R-F-53 route as the baseline. On the main map the agent
    # can weigh spending a final wheel against taking it into F6. Explicit
    # item-specific holds, exit-only moves and uncertain counts still apply.
    if (compare_agent_legs and getattr(ctx, "llm_active", False) and floor in (3, 4, 5)
            and not ctx.state.flags.get("sun_pact_done")):
        wheels = [i for i in items if i.name == "报废轮子"]
        if (len(wheels) == 1 and wheels[0].uses_left == 1 and wheels[0].max_spend == 0
                and not wheels[0].exit_only and not MP.keep_uses(ctx, "报废轮子", floor, None)
                and not any(old.name == "报废轮子" for old, _ in optional_legs)):
            optional_legs += ((wheels[0], dataclasses.replace(wheels[0], max_spend=1)),)
    # After clearing F3, compare spending one spare charge with keeping both.
    # Keep the usual destination filters, a confirmed boss flight and one
    # long-range charge for later floors (运营 §加工品).
    if (floor == 3 and squad_profile(ctx) == CIV and ctx.state.target_ending == "I"
            and getattr(ctx, "llm_active", False) and (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent"
            and ctx.state.flags.get("utopia_cleared_f3") and not ctx.state.flags.get("sun_pact_done")
            and any(i.name in (JETPACK, "紧急逃生座椅") and i.uses_left == 1 and i.max_spend != 0
                    for i in items)):
        spare = next((i for i in items if i.name == "结构性原理" and i.uses_left == 2 and i.max_spend == 0), None)
        if spare and any(node.kind == K.BOSS and not node.visited for node in g.nodes.values()):
            optional_legs += ((spare, dataclasses.replace(spare, max_spend=1)),)
    if not carry_ok:
        # verify 2026-11-13 (user 11-13 「一次性喷气背包非常珍贵…只飞价值 ≥80 的节点或出口/boss」): the 黄店 restocks LEGS
        # (「黄店后补 2–3 个轮子 / 假肢」), not the full-map jump the next floor needs — keep the full-map carry target, so a
        # floor-3 jetpack is not burnt on a walkable exit just because a 黄店 is on the map.  Floor 2 is unchanged (run 24
        # F2 「将所有的零件用于路径规划」; the 二层黄店 sells the 喷气背包 「必买」, and its own #29⑥ reserve still holds)
        if (floor or 0) >= 3:
            items = carry_reserve(items, ctx, floor, bool(ctx.state.flags.get("sun_pact_done")), groups=("fullmap",))
        notes.append(f"本层还有没去的黄店、有 {cash_now} 锭：出层要带的腿到黄店补，手上的零件放开用"
                     + ("（全图飞照旧留，用户 11-13 喷气背包珍贵）" if (floor or 0) >= 3 else "") + "（用户 11-13）")
    flexible_legs = (floor == 1 and squad_profile(ctx) == CIV and ctx.state.target_ending == "I")
    if flexible_legs:
        items = [dataclasses.replace(i, max_spend=None) if i.name in JW_F1_LEGS else i for i in items]
    costs = {i.name: ITEM_USE_COST.get(i.name, 10.0) for i in items}
    for i in items:                                                       # 宏观规划 item_policy.use_cost
        uc = MP.item_policy(ctx, i.name).get("use_cost")
        if isinstance(uc, (int, float)) and not isinstance(uc, bool):
            costs[i.name] = float(uc)
    zmin = int(pe.pd_get(ctx.pd, "route_hints.zero_ap_item_min_ap", 0) or 0)
    if USER_AP01_ALL_ON or (NR_AP01_F5_ON and floor == 5):
        # user 2026-11-15 「都融入到脚本里面」 (after the floor-5-only version): every floor drops the penalty
        # VOD-NR-AP-01 (x2048x BV1nRWz6GEpy, ending IV 116 藏): on floor 5 he stayed at AP 1 and chained battles with
        # 重弹簧 (ap_cost 0) — the MR3-routing-016 「0 行动力件只在自己还有 ≥3 行动力时用」 penalty would block exactly
        # that.  Single source → lifted on floor 5 only; floors 1–4 keep the guide rule.
        zmin = 0
    if zmin and isinstance(ap, int) and ap < zmin:
        # v10 R3-3 (MR3-routing-016): use a 0-AP mover only with ≥3 AP of your own left (小八界 is bagua_eval's)
        for i in items:
            if i.spec.ap_cost == 0 and i.name != "小八界" and i.name in costs:
                costs[i.name] = costs[i.name] + 15.0
    hdef = MP.hope_deficit(ctx, floor, vars)                              # 希望不够: 融雪(+2希望)用起来更划算
    hcfg = (MP.cfg(ctx).get("resources") or {}).get("hope") or {}
    for n, gain in (hcfg.get("item_gain") or {}).items() if hdef else ():
        if n in costs:
            costs[n] = max(0.0, costs[n] - float(hcfg.get("per_point", 3.0)) * min(float(gain), float(hdef)))
    if squad_profile(ctx) == CIV:                                         # CC-12 / CIV-52 / CIV-74
        for n, cst in CIV_ITEM_COST.items():
            if n in costs and not (n == "结构性原理" and (floor or 0) >= 5):
                costs[n] = cst
    fin = final_floor_items(ctx, floor, vars, items, costs)
    if fin is not None:                                  # user 2026-11-11 no wasted nodes (AP before the last boss)
        items, costs, fnote = fin
        notes.append(fnote)
    if reveal is not None and reveal in costs:
        costs[reveal] = 0.0
        if floor == 1:
            notes.append(f"踏足遍历: 一层只剩少量未揭露节点, 允许用 1 件「{reveal}」(CC-GN-08)")
        else:
            notes.append(f"踏足遍历: 第{floor}层只剩少量未揭露节点, 用 1 件「{reveal}」点亮全图拿《去踏足》"
                         f"(route_hints.full_reveal, 幻天冥 BV1k3W86SEo8)")
    # Keep a single-use 白模鸟 for the boss. Reusable paint alone does not restrict landings.
    no_item_into = frozenset()
    if concept_kept_for_boss(ctx, floor):
        no_item_into = frozenset(c for c, gn in g.nodes.items() if not gn.visited and c not in remnant
                                 and (gn.kind in NO_ITEM_INTO_KINDS or gn.badge == "兽头"))
    # route_nodes chunk 5 (道爷 P32 丛林法则 白魔鸟+2 黎博利 = +140%; 05§0.2 不想上班456): with the user's opt-in
    # (flags.concept_item_entry_ok, C-RN-16) a valued high-pressure fight of route_hints.item_entry_battles is entered
    # ONLY by an item leg (so the concept fires), never walked into
    item_only = item_entry_cells(g, values, ctx)
    if item_only:
        no_item_into = frozenset(c for c in no_item_into if c not in item_only)
    # 果腹 (糯米没有球 BV1EWxd6sEVn): the last use of every 加工品 costs 0 AP
    last_free = frozenset(i.name for i in items) if pe.holds(ctx.state, LAST_USE_FREE_RELIC) else frozenset()
    if last_free and (ctx.state.flags.get("sun_pact_done") or pe.holds(ctx.state, SUN_PACT_RELIC)):
        # 里雪りあ BV1UFJq6iELk 核心结论 5: under 祭日之契 an item with durability >1 breaks on use WITHOUT triggering
        # 果腹 → only items really at 1 use stay free (so the planner spends those first)
        multi = {n for n, u in carried_items(ctx) if u > 1}
        last_free = frozenset(n for n in last_free if n not in multi)
        notes.append("持祭日之契: 只有耐久剩 1 的加工品触发果腹(先用它们; 里雪)")
    # 2026-11-13 audit (blackflow.md L647, game data immediate_reward_on_weather_clear): +2 行动力 for clearing a 理想源
    # is the 文明开化 squad effect — other squads get no AP from it
    ap_bonus = ({c: UTOPIA_CLEAR_AP for c in utopia_cells if c not in forbidden}
                if squad_profile(ctx) == CIV else {})
    leak_ap = hound_leak_ap_cost(g, values, ctx, vars)   # chunk 6 (金乌 P20/P25): expected 漏猎犬 AP per map
    if leak_ap:
        for c, d in leak_ap.items():
            ap_bonus[c] = ap_bonus.get(c, 0) + d
        notes.append("黑流地脉漏狗预计扣行动力(金乌 BV1L3hG6GEkA P20/P25): " + ", ".join(
            f"{g.nodes[c].detail.name}{c} {d}" for c, d in sorted(leak_ap.items())))
    # _triage G3 (MR3-mb_long-027 / MR3-routing-003 / MB2-189): for 多边 the 黄店 is the mover source — the parts bought
    # there (引擎 / 外骨骼 / 重弹簧 / 小八界 …) are worth extra moves afterwards, so an early 黄店 visit opens more of the
    # floor.  Counted as an expected AP gain after the shop (positive: route.safe_from ignores it, the exit guarantee is
    # unchanged; the plan is redone after the shop because the item set changes)
    # user-chosen nodes for this floor (run 24 F2: 「你完全可以使用三次零件即通过紧急作战又可以通过黄店」): flags.
    # user_must_visit_f<floor> = ["c,r", …] → a large bonus; the route (items, AP, exit guarantee) is still planned
    avoid_tuning = None
    if floor == 6 and vars.get("target_ending") == "III":
        ceremony = tuning_entrance(g, start)
        if ceremony is not None and ceremony not in forbidden and ceremony not in impassable and ceremony != g.player:
            offerings = ("击坠“神明”", "焚毁“文明”", "湮没“光明”", "源私钥")
            if any(pe.holds(ctx.state, name) for name in offerings):
                values[ceremony] = max(values.get(ceremony, 0), USER_MUST_VISIT_BONUS / 2)
                notes.append("六层入口调谐仪式：有可提交的削弱藏品或源私钥，优先前往")
            elif ctx.state.flags.get("relic_count_hud") == len(set(ctx.state.relics)) and items:
                avoid_tuning = ceremony
    for key in ((ctx.state.flags or {}).get(f"user_must_visit_f{floor}") or []):
        try:
            c = tuple(int(x) for x in str(key).split(","))
        except ValueError:
            continue
        if c in g.nodes and not g.nodes[c].visited and c not in forbidden:
            values[c] = values.get(c, 0.0) + USER_MUST_VISIT_BONUS
            notes.append(f"用户指定要去 {g.nodes[c].label}{c}（+{USER_MUST_VISIT_BONUS:.0f}）")
    # run 24 F2 (user 2026-11-13): as an AP gain this let the plan walk 2 AP into a 紧急 「because the 黄店 will sell
    # movers」 → now a value bonus only (no AP is counted before the movers are really bought)
    smg = MP.shop_move_gain(ctx, floor, vars)
    if smg:
        for c, gn in g.nodes.items():
            if gn.kind == K.SECRET_SHOP and not gn.visited and c in values and c not in forbidden:
                values[c] = values.get(c, 0.0) + SHOP_MOVE_VALUE * smg
                notes.append(f"黄店是加工品来源: 进店后预计多 {smg} 次移动, 记为价值 +{SHOP_MOVE_VALUE * smg:.0f}"
                             f"(不当成行动力, _triage G3)")
    shield_pen, shield_note, pol_unit = utopia_policy_walk_cost(g, ctx, floor, utopia, vars)
    if shield_note:
        notes.append(shield_note)
    if utopia.policy == "增益" and pol_unit and not utopia.cleared:
        # v10 UT-09 ④: 增益 = 自然物估价 +2 per affected node → a value bonus on valued in-range content cells only
        bpg = float(_policy_walk_cfg(ctx, "增益").get("bonus_per_goods", 3) or 0)
        ng = held_goods_count(ctx)
        if bpg and ng:
            for c in utopia.range_cells:
                if c in values and values[c] > 0 and c not in forbidden:
                    values[c] += bpg * ng
    if GR_CIV_BLIND_UT_ON and floor == 3 and squad_profile(ctx) == CIV and utopia.present is not False \
            and not utopia.cleared and utopia_cells and "迷雾" not in str(utopia.theme or ""):
        # GR-CIV-BLIND-UT (金乌 CIV-30 「打连胜时不盲踩邦（迷雾除外）」, CC-07): 文明开化 floor 3, 理想源 not cleared → an
        # unrevealed cell inside the 实托邦 range is worth GR_CIV_BLIND_UT_PEN less (never below 0)
        hit = []
        for c in utopia.range_cells:
            gn = g.nodes.get(c)
            if gn is not None and gn.kind in (K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS) and not gn.visited \
                    and c not in utopia_cells and (values.get(c) or 0) > 0:
                values[c] = max(0.0, values[c] - GR_CIV_BLIND_UT_PEN)
                hit.append(c)
        if hit:
            notes.append(f"文明开化三层不盲踩邦: 实托邦范围内的未知节点 −{GR_CIV_BLIND_UT_PEN:g}"
                         f"({len(hit)} 格, 金乌 CIV-30)")
    # §6.1: with reserve 0 on floor 5 the AP must never run out at a non-exit node (= a 无路可逃 hunt), so the tail
    # plans only end at the boss; no exit plan at all still STOPs for the user (decide_map step 9)
    # integration v0.3 (IT3-6): a hunt only starts when the AP reaches 0 by walking (R-F-33; never 直接耗尽,
    # H-03), so every hunt end must spend the AP to exactly 0 — not only on a preferred hunting floor.  Run 7 F5
    # (堡垒, ending II) planned 「追猎」 with 1 AP left: after the legs the pilot would stop with AP it cannot use.
    mres, mnotes = MP.reserve_ap(ctx, floor, vars)                      # 宏观规划: AP kept for the next floor / boss
    if mres > reserve and not tail5:
        reserve = mres
        notes.extend(mnotes)
    hpen, hnote = hunt_life_penalty(ctx, floor, vars) if hunt_ok and not hp.preferred else (0.0, "")
    if hnote:
        notes.append(hnote)                                            # VOD-NA-HUNT-01
    req = _map_plan_request(ap=int(ap) if ap is not None else 0, reserve_ap=reserve, items=items, values=values,
                            forbidden=forbidden, impassable=impassable, exits=exits,
                            allow_no_exit=bool(hunt_ok) and not (tail5 and exits),
                            hunt_value=(0.0 - hpen) if hunt_ok else HUNT_NOT_PLANNED,
                            item_use_cost=costs)
    # Keeping short moves for F2 is a preference. Show the model what each
    # one actually buys, including a whistle to a battle across a gap.
    # Leave exit-only, full-map and other reserved items unchanged.
    if floor == 1 and _model_reviews_hunt(ctx):
        optional_legs += tuple(
            (i, dataclasses.replace(i, max_spend=i.uses_left))
            for i in items if i.name in JW_F1_LEGS | {"鸣笛"}
            and i.max_spend == 0 and i.uses_left > 0 and not i.exit_only
        )
    if optional_legs:
        req = _set_req(req, optional_legs=optional_legs)
    if flexible_legs:
        req = _set_req(req, reserve_leg_names=JW_F1_LEGS, last_leg_value=JW_F1_LAST_LEG_VALUE)
    growth_copies = sum(pe.norm(p.name) == "生逝" for p in ctx.state.parts)
    if growth_copies and isinstance(cash, int) and cash >= 0:
        from bfpilot import policy_shop
        from bfpilot.route import GrowthBudget
        # The shop's reserve also includes its remaining moves; here the search charges those itself.
        prayer = policy_shop.prayer_reserve(ctx, floor) is not None
        reserve_cash = int(pe.pd_get(ctx.pd, "thresholds.prayer_reserve_floor2", 10)) if prayer else 0
        sale_factor = float(strange_goal_cfg(ctx).get("expected_sale", {}).get("valuation_factor", 0.5))
        req = _set_req(req, growth=GrowthBudget(growth_copies, cash, reserve_cash,
                       float(MP.cfg(ctx).get("ingot_value", 1.0)), sale_factor))
    if hunt_ok:
        req = _set_req(req, hunt_zero_ap=True)
    # 用户 2026-11-12 「根据零件进行路径规划」: a MOVE part landing on a node fires the held passive parts
    # (涂装阿戈尔 → 失与得 2 收藏品, 涂装佩洛 → 得偿所愿, 白模狗 → 非作战, 洛伦茨之眼 → 羽瞰点 …)
    ient = MP.item_entry_bonus({c: gn for c, gn in g.nodes.items() if c not in forbidden},
                               lambda gn: _policy_keys(gn, vars), ctx, vars) if items else {}
    # Keep both approaches to adjacent fights. The model gets the actual speed effect
    # in route_review, not an invented cash or collectible value.
    if items and pe.holds(ctx.state, "涂装黎博利"):
        for c, gn in g.nodes.items():
            if (not gn.visited and c not in forbidden and c not in no_item_into
                    and (gn.kind in (K.BATTLE, K.EMERGENCY, K.SETTLEMENT) or gn.badge == "兽头")
                    and not any(p[0] == "涂装黎博利" for p in ient.get(c, ()))):
                ient.setdefault(c, []).append(("涂装黎博利", 0.0, False))
    if ient:
        req = _set_req(req, item_entry=ient)
        notes.append("被动零件: 用加工品进 " + ", ".join(sorted({n for v in ient.values() for n, _b, _o in v}))
                     + " 对应的节点有额外收益(用户 2026-11-12 零件规划)")
    # 用户 2026-11-12 「结构性原理的收益很高 … 确保能够把收益放到最大」: precious items fly only to legs worth it
    imin = {i.name: float(MP.item_policy(ctx, i.name).get("min_leg_value")) for i in items
            if isinstance(MP.item_policy(ctx, i.name).get("min_leg_value"), (int, float))}
    if imin:
        req = _set_req(req, item_min_value=imin)
    # Compare flying to an already revealed tree hollow with keeping the
    # pack. Preserve the score threshold, destination bans and boss reserve.
    # Only the first verified copy can gain a non-exit destination.
    if (floor == 3 and squad_profile(ctx) == CIV and ctx.state.target_ending == "I"
            and getattr(ctx, "llm_active", False) and (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent"
            and ctx.state.flags.get("utopia_cleared_f3")
            and any(i.name == "紧急逃生座椅" and i.uses_left and i.max_spend != 0 for i in items)):
        holes = {c for c, node in g.nodes.items() if node.kind == K.WONDERLAND
                 and not node.visited and c not in forbidden and c not in impassable and c not in gated
                 and values.get(c, 0) >= imin.get(JETPACK, 80)}
        pack = next((i for i in items if i.name == JETPACK and i.uses_left == 1 and i.max_spend != 0), None)
        if holes and pack and pack.exit_only:
            items = [dataclasses.replace(i, exit_only=False) if i is pack else i for i in items]
            req = _set_req(req, items=items)
            notes.append("清邦后已确认树洞和逃生座椅。比较喷气背包直飞树洞与保留方案。")
        else:
            holes = set()
    else:
        holes = set()
    inever = {}
    for i in items:
        bad = set(MP.item_policy(ctx, i.name).get("never_into") or [])
        if bad:
            cells = frozenset(c for c, gn in g.nodes.items() if set(_policy_keys(gn, vars)) & bad)
            if cells:
                inever[i.name] = cells
        if GR_F3_BLIND_ON and floor == 3 and pe.norm(i.name) in {pe.norm(x) for x in GR_F3_BLIND_ITEMS}:
            # GR-F3-BLIND (明光子 MR-136 「三层不盲跳：大飞别飞进没视野的未知凶戾」): a full-map item never lands on an
            # unrevealed 凶戾 on floor 3 (a template-named exit / boss stays allowed)
            blind = frozenset(c for c, gn in g.nodes.items() if gn.kind == K.UNKNOWN_OMINOUS and not gn.visited
                              and c not in exits)
            if blind and i.name == "结构性原理":
                source = _agent_fog_source(ctx, g, view, utopia, floor, exits, forbidden, impassable)
                if source in blind:
                    blind = blind - {source}
                    notes.append("弥散虚雾遮住关名，理想源位置已核实。可选结构性原理直达，胜利后才计清除收益。")
            if blind:
                inever[i.name] = frozenset(inever.get(i.name, frozenset())) | blind
    if yshop and any(i.name == "报废轮子" and i.max_spend for i in items):
        inever["报废轮子"] = frozenset(inever.get("报废轮子", frozenset())) | frozenset(
            c for c, gn in g.nodes.items() if gn.kind not in (K.SECRET_SHOP, K.UNKNOWN_SECRET))
        notes.append("本层还没进黄店: 允许用最后一个报废轮子找黄店 (R-F-53 豁免, 金乌)")
    if holes:
        inever[JETPACK] = frozenset(inever.get(JETPACK, ())) | frozenset(
            c for c in g.nodes if c not in holes and c not in exits and c not in remnant)
    if inever:
        req = _set_req(req, item_never=inever)
    if MJ2_GAP03_ON and remnant and any(i.name in MJ2_GAP03_STRICT for i in items):
        # GAP-MJ2-03 (丶明久 M05 `006972000` / `006804000`: AP5 → 结构性原理 [→9] into the 余径岛): with the island now
        # planned (GAP-MJ2-02 + MJ_F5_HUNT_ON) the region's exemption from item_policy (「熄日余径 只能飞到, 不受门槛」)
        # stays for 结构性原理 / 触须 / 方向盘, but NOT for the 一次性喷气背包: user 11-13 「只飞价值 ≥80 的节点或出口/boss」
        # and its never_into (shops / 不期 / 得偿) also hold inside the island
        req = _set_req(req, item_strict_region=frozenset(i.name for i in items if i.name in MJ2_GAP03_STRICT))
    f2ap =int(pe.pd_get(ctx.pd, "route_hints.f2_shop_arrive_ap", 0) or 0)
    if floor == 2 and f2ap:
        # v10 R3-2 (宏观 第三轮 要点2): 二层到黄店至少留 2 行动力 (the 重弹簧 / 小八界 bought there need it)
        arr = {}
        for c, gn in g.nodes.items():
            if gn.visited:
                continue
            if gn.kind == K.SECRET_SHOP:
                arr[c] = f2ap
            elif gn.kind == K.UNKNOWN_SECRET and possible_shop(c, ctx, floor, vars, "secret_merchant"):
                arr[c] = f2ap
        if arr:
            req = _set_req(req, arrive_ap_min=arr)
    if floor == 4:
        # 追忆 is bought inside an encounter. AP remaining at a dead end cannot pay for it.
        for rule in MP.rules(ctx, floor, vars, ("ap",)):
            minimum = (rule.get("effect") or {}).get("arrive_ap_min")
            if rule.get("node") != "encounter" or not minimum:
                continue
            event_ap = {c: minimum for c, gn in g.nodes.items() if not gn.visited and c not in remnant
                        and gn.kind == K.ENCOUNTER and
                        (not gn.detail or gn.detail.name in ("", "不期而遇", "未知", "?", "愈创之心"))}
            if event_ap:
                req = _set_req(req, arrive_ap_min={**req.arrive_ap_min, **event_ap})
                notes.append(f"四层不期有机会遇到愈创之心，优先抵达时留 {minimum} 行动力换追忆")
    # 用户 2026-11-12 「零件对路线的影响很大」: what a move part GIVES when used (触须 +4 锭 per move → 收藏品),
    # and 坎诺特特快 turning a 不期 into a 诡意行商 (worth a whole shop visit)
    ig, cv = part_gains(g, items, values, ctx, floor, vars)
    if ig:
        req = _set_req(req, item_gain_value=ig)
    if cv:
        req = _set_req(req, convert_value=cv)
        notes.append("坎诺特特快: 用它进不期会变成诡意行商(按一次商店的价值算)")
    if no_item_into:
        req = _set_req(req, no_item_into=no_item_into)
        notes.append("为首领保留一次性的白模鸟，普通战斗先走路。涂装黎博利可以反复触发。")
    if item_only:
        req = _set_req(req, item_only_into=item_only)
        notes.append("你允许把攻速概念体用在高压关: " + ", ".join(
            f"{(g.nodes[c].detail.name if g.nodes[c].detail is not None else '')}{c}" for c in sorted(item_only))
            + " 只用加工品进(道爷 P32 / 不想上班456)")
    if last_free:
        req = _set_req(req, last_use_free=last_free)
        notes.append("持果腹: 每件加工品最后一次移动不耗行动力(已按 0 计算)")
    if ap_bonus:
        req = _set_req(req, ap_bonus_cells=ap_bonus)
    # user 2026-11-13 run 24 F2: 「尽量不要走空节点浪费步数，除非万不得已」「一定要增加走空节点的惩罚，将所有的零件用于路径
    # 规划」 → every unvisited empty node a leg enters costs EMPTY_WALK_PENALTY, so one item jump beats walking through ○
    # whenever a carried mover reaches; walking through ○ stays possible when nothing else gets there (万不得已)
    empty_pen = {c: EMPTY_WALK_PENALTY for c, gn in g.nodes.items()
                 if gn.kind == K.EMPTY and c not in forbidden}
    if mem and (under_player := mem.nodes.get(T.cell_key(g.player))) and under_player.kind == K.EMPTY:
        empty_pen[g.player] = EMPTY_WALK_PENALTY
    history = frozenset(tuple(c) for c in mem.visited_order) if mem else frozenset()
    req = _set_req(req, revisit_penalty=EMPTY_WALK_PENALTY, traversed_cells=history,
                   permanent_walk_penalty=empty_pen)
    notes.append(f"重复经过每格另扣 {EMPTY_WALK_PENALTY:.0f}，包括本层已走过和计划内的回头路")
    if empty_pen:
        notes.append(f"走空节点每格扣 {EMPTY_WALK_PENALTY:.0f}（用户 11-13：能用零件就别走空节点）")
    if shield_pen or empty_pen:
        wp = {c: p for c, p in (shield_pen or {}).items() if c not in forbidden}
        for c, p in empty_pen.items():
            wp[c] = wp.get(c, 0.0) + p
        req = _set_req(req, walk_penalty=wp,
                       walk_penalty_clearable=frozenset(c for c in (shield_pen or {}) if c not in forbidden),
                       walk_penalty_clear=frozenset(utopia_cells) if shield_pen else frozenset(),
                       walk_penalty_note=(pol_unit or "护盾") if shield_pen else "空节点",
                       walk_penalty_amount=int(_policy_walk_cfg(ctx, utopia.policy).get("amount", 1) or 1)
                       if shield_pen and utopia.policy else 1)
    live_gated = {c: gs for c, gs in gated.items() if c not in forbidden}
    if live_gated:
        # Exclude mixed cases. In particular a locked shop must still wait for the source.
        advisory = {c: live_gated[c] for c in ts_cells if c in live_gated and c not in gated_wo_ts}
        # An order from a guide is not a lock in the game. Keep the script
        # order, but let the model compare a near shop with the later visit.
        advisory.update({c: live_gated[c] for c in shop_order_only if c in live_gated})
        req = _set_req(req, gated=live_gated, preferred_after=advisory)
    live_expels = {c: xs for c, xs in res_expels.items() if c not in forbidden}
    if live_expels:
        req = _set_req(req, visit_expels=live_expels)                    # LRG #96: R-F-80① as an order
    if (floor == 1 and civ_guide.applies(ctx) and mem and mem.battles_done < 3
            and hdef and hdef > 0 and _NG.six_status(ctx).ok
            and any(gn.kind == K.STRANGE_SHOP and not gn.visited for gn in g.nodes.values())):
        req = _set_req(req, visit_before=((K.BATTLE, K.STRANGE_SHOP), (K.EMERGENCY, K.STRANGE_SHOP)))
        notes.append("一层希望不足，同收益路线先打已规划的战斗再进绿店用券（207藏实录 02:40）")
    if floor == 3 and any(gn.kind == K.WONDERLAND and not gn.visited for gn in g.nodes.values()):
        from bfpilot import policy_loot as loot
        order = []
        if vars.get("forward_step_useful") and any(gn.kind == K.FORWARD_STEP for gn in g.nodes.values()):
            order.append((K.FORWARD_STEP, K.WONDERLAND))
        # Conservative reading of “自然物多、值钱的少”: at least two seen and every one has a low known appraisal.
        naturals = [p for p in ctx.state.parts if loot.item_category(p.name, ctx, p.category) == "natural"]
        if (loot.ending_of(ctx) == "III" and pe.weakener_wanted(ctx, "复原文明")
                and ctx.state.box_count == len(ctx.state.parts) and not ctx.state.flags.get("parts_partial")
                and len(naturals) >= 2 and all(p.value is not None and p.value <= 5 for p in naturals)
                and any(gn.kind == K.LOSS_GAIN for gn in g.nodes.values())):
            order.append((K.WONDERLAND, K.LOSS_GAIN))
        if order:
            req = _set_req(req, visit_before=tuple(order))
    if not _start_landing_ok(g, ctx, floor):
        req = _set_req(req, start_landing=False)                         # LRG #96: standing on a shop / door
    # 余径 (CC-08): fly-only region, AP reserve on entry (ending IV)
    live_remnant = frozenset(c for c in remnant if c not in forbidden)
    if live_remnant and MJ2_GAP02_ON and g.player is not None and g.player not in live_remnant \
            and _player_on_island(view):
        # GAP-MJ2-02 (M06 `007997000`: standing ON the 余径岛 at AP2 the plan flew back to the main map's 秘境行商 and
        # then back to the 命运所指): ark lists the player's own cell ([0]) in the island block, but island_remnant_cells
        # leaves the player out, so the region rule 「no visit leaves the 余径」 (CC-08) did not hold → the player's cell
        # belongs to the region when the island block contains it
        live_remnant = live_remnant | {g.player}
    if live_remnant:
        req = _set_req(req, region=live_remnant, region_entry_min_ap=_remnant_reserve(ctx, floor, vars))
    if direct:
        if floor == 7 and (getattr(getattr(page, "hud", None), "title", "") or ctx.state.floor_name) == "未萌生的摇篮":
            req = _set_req(req, exits={}, safe_exits=None, allow_no_exit=True, black_pond=True)
        return req
    # CC-MB-06: 多边 N16 floor 1 — the allow rule needs hunt_extra_nodes (route-computed)
    allow_expr = str(pe.pd_get(ctx.pd, f"hunt_policy.{floor}.allow", "") or "")
    if "hunt_extra_nodes" in allow_expr and vars.get("hunt_extra_nodes") is None and _route() is not None:
        extra = hunt_extra_nodes(g, req)
        vars["hunt_extra_nodes"] = extra
        hp = hunt_pref(floor, ctx, vars, extra_nodes=extra)
        vars["_hunt_pref"] = hp
        hunt_ok = hp.allowed
        hpen2, _hn2 = hunt_life_penalty(ctx, floor, vars) if hunt_ok and not hp.preferred else (0.0, "")
        req = _set_req(req, allow_no_exit=bool(hunt_ok) and not (tail5 and exits),
                       hunt_value=(0.0 - hpen2) if hunt_ok else HUNT_NOT_PLANNED, hunt_zero_ap=bool(hunt_ok))   # IT3-6
        notes.append(f"追猎比去尽头多走 {extra} 个有效节点(CC-MB-06)")
    if hp.preferred:
        req = _apply_hunt_pref(req, g, ctx, floor, hp, vars, steps, notes)
    else:
        # 大红按钮 is only ever the last AP before a hunt (痛苦将息): without a planned hunt it is never entered
        # WIN-EV-BUTTON (摩根 E15: pressed mid-F5 on a 多边 IV run, kept walking, won): not 文明开化, ending IV, holding
        # 谒日之祈 → the button is a valued visit with walk-only legs after it
        win_reds = _big_red_cells(g, floor, vars) if (pe.WIN_BUTTON_ON and squad_profile(ctx) != CIV
                                                       and pe.holds(ctx.state, "谒日之祈")) else set()
        for c, gn in g.nodes.items():
            if _button_node(c, gn, floor, vars) and not gn.visited and c not in win_reds:
                req.forbidden.add(c)
        if win_reds:
            vals = dict(req.values)
            for c in win_reds:
                if c not in req.forbidden:
                    vals[c] = BIG_RED_VALUE
            req = _set_req(req, values=vals, walk_after=frozenset(win_reds))
            notes.append("大红按钮(持谒日之祈, 结局Ⅳ): 按完之后只走路(WIN-EV-BUTTON 摩根和外公 E15)")
    if tail5 and req.ap > req.max_legs:
        # §6.1: one visit per AP is possible on floor 5 (run 5: 12 AP, 11 legs); the default 8-visit bound alone
        # left 2 AP unspent even with reserve 0
        req.max_legs = min(int(req.ap), 14)
    # R-F-90 / LRG #43 (user 2026-11-11 20:20 「攻略没说要触发追猎就要避免 … 通过计算找到不触发追猎且收益最高的路线」):
    # without an allowed hunt, every leg must keep a SCREEN-CONFIRMED exit reachable; an exit known only from the
    # floor template (cell still 未知的诡秘 / 凶戾 / unseen) is an optional upside, never the only way out (run 16 F1)
    req = _set_req(req, safe_exits=confirmed_exits(g, req))
    if any(i.name == TENTACLE and i.max_spend is not None for i in req.items):
        # TENT-SHOP-01 (VOD 决策 2026-11-14): F3–F4 2-use 触须 into an otherwise unreachable 诡意行商 with ≥100 锭
        rel_items = plan_items(ctx, floor, reveal_item=reveal, carry=carry_ok, yellow_shop_hunt=yshop,
                               release_keep=(TENTACLE,))
        if not carry_ok and (floor or 0) >= 3:
            rel_items = carry_reserve(rel_items, ctx, floor, bool(ctx.state.flags.get("sun_pact_done")),
                                      groups=("fullmap",))
        ts = tentacle_shop_release(g, req, ctx, floor, cash_now, rel_items)
        if ts is not None:
            req = ts[0]
            notes.append(ts[1])
    if avoid_tuning is not None and not ctx.state.flags.get("user_must_visit_f6") and req.safe_exits:
        bypass = _set_req(req, forbidden=req.forbidden | {avoid_tuning})
        plan = _route().plan(g, bypass)
        if plan.end == "exit" and plan.exit in req.safe_exits:
            req = bypass
            notes.append("六层入口调谐仪式：已核对藏品，无物可交；绕过后仍能到达已确认出口")
    if floor == 7 and (getattr(getattr(page, "hud", None), "title", "") or ctx.state.floor_name) == "未萌生的摇篮":
        req = _set_req(req, exits={}, safe_exits=None, allow_no_exit=True, black_pond=True, hunt_value=0)
        notes.append("黑潭使用独立行动力，按可访问节点的收益规划，用完回原层")
    if civ_guide.applies(ctx) and mem is not None:
        if floor == 1 and any(g.nodes[c].kind == K.ENCOUNTER for c in req.values):
            wishes = {c for c in req.values if g.nodes[c].kind == K.WISH and not g.nodes[c].visited}
            if wishes:
                req = _set_req(req, values={c: v + (5 if c in wishes else 0) for c, v in req.values.items()})
                notes.append("一层得偿略优于普通不期，顺路不期仍可走（凉笙 8:16；学集裁判09 6:16）")
        if floor in (3, 4, 5) and remnant:
            fights = {c for c in remnant if c in req.values and g.nodes[c].kind in (K.BATTLE, K.EMERGENCY)}
            if fights:
                ops = _ops()
                active = {o.name for o in ctx.state.squad or [] if not o.away and ops and ops.formal_member(ctx, o.name)}
                control = bool(active & {"灵知", "伊内丝", "予愿安洁莉娜"})
                spike = bool(active & {"麒麟R夜刀", "麒麟R夜刀(异格)"})
                spare = isinstance(ap, int) and ap >= 3 and any(
                    it.name in MP.FULLMAP_PARTS and it.uses_left > 0 and it.max_spend != 0 for it in req.items)
                ready = strong_team(ctx, vars) and control and spike and spare
                delta = (12 if floor in (3, 5) else 4) if ready else (-20 if floor == 4 else -8)
                req = _set_req(req, mining_entry_adjustment={c: delta for c in fights})
                notes.append(f"余径作战：按战力、控制、拆刺箱和机动余量调整 {delta:+}（学集裁判09 20:07）")
        if floor == 4 and g.player not in remnant:
            dev = {c for c in req.values if g.nodes[c].kind in (K.SETTLEMENT, K.WONDERLAND, K.SECRET_SHOP,
                                                                 K.STRANGE_SHOP, K.NARROW) and not g.nodes[c].visited}
            events = {c for c in req.values if g.nodes[c].kind == K.ENCOUNTER and c not in remnant
                      and not g.nodes[c].visited
                      and (not g.nodes[c].detail or g.nodes[c].detail.name in ("", "不期而遇", "未知", "?"))}
            count = civ_guide.early_events(mem)
            if dev and events and count is not None:
                req = _set_req(req, early_encounters=count, development_cells=frozenset(dev),
                               ordinary_encounters=frozenset(events))
                notes.append("四层优先发育，连续第三个普通不期降权（学集裁判09 23:07）")
        if floor == 2:
            residents = {(g.player[0] + n.rel[0], g.player[1] + n.rel[1]) for n in view.nodes
                         if n.source == "view" and n.linked and n.badge == "兽头"}
            moves = civ_guide.resident_moves(g, residents, mem)
            steer = civ_guide.resident_first_step(g, moves)
            if steer:
                req = _set_req(req, resident_first_step=steer)
                notes.append("根据当前连线、走过的格子和居民位置，优先留出羽瞰点／藏果地（凉笙 23:01）")
    vars["_req_notes"] = notes
    return _late_agent_jumps(g, req, ctx, floor)


def _late_agent_jumps(g, req, ctx, floor):
    """Price spare long jumps per physical copy. A pond still owes its outer floor's reserves."""
    if (floor not in (4, 5, 7) or not getattr(ctx, "llm_active", False)
            or (getattr(ctx, "llm_session", None) or {}).get("mode") != "agent"
            or ctx.state.target_ending != "I" or squad_profile(ctx) != CIV
            or (floor == 7 and not req.black_pond)):
        return req
    principal = "结构性原理"
    jumps = {i.name for i in req.items if i.name in (JETPACK, principal)}
    if not jumps:
        return req
    outer = ph_outer_floor(ctx, floor)
    if outer not in (4, 5):
        return req
    # carried_items excludes unread packs. Don't count a clipped twin as the boss reserve.
    items = list(req.items)
    packs = [j for j, item in enumerate(items) if item.name == JETPACK and item.uses_left == 1]
    keep = max(1, MP.keep_uses(ctx, JETPACK, outer, None) or 0)
    for j in packs[:-keep]:
        items[j] = dataclasses.replace(items[j], exit_only=False, max_spend=1)
    for j in packs[-keep:]:
        # The last pack can enter the actual boss, never a pond exit or a remnant stop.
        items[j] = dataclasses.replace(items[j], exit_only=True, max_spend=1 if floor == 5 else 0)
    # Compare both ways to retain a boss jump. With one pack and one chair
    # the two actions are alternatives, never consecutive expenses.
    reserve = set(packs) if floor == 4 else set()
    never = dict(req.item_never)
    # The hunt comparison clears req.exits but shares the same verified board.
    known_exit = confirmed_exits(g, req) or (req.allow_no_exit and any(
        n.known and not n.visited and n.kind in (K.DEAD_END, K.PATH_EXIT)
        and c not in req.forbidden for c, n in g.nodes.items()))
    if floor == 4 and packs and known_exit:
        for j, item in enumerate(items):
            if item.name == "紧急逃生座椅" and item.uses_left == 1:
                items[j] = dataclasses.replace(item, exit_only=True, max_spend=1)
                jumps.add(item.name)  # forbid any other exit still hidden under a template label
                reserve.add(j)
                fights = {c for c, n in g.nodes.items() if n.kind in (K.SETTLEMENT, K.EMERGENCY)
                          and n.known and not n.visited and n.detail and (n.detail.name or "").strip()
                          and c not in req.forbidden and c not in req.no_item_into}
                if len(packs) == keep == 1 and fights:
                    idx = packs[0]
                    items[idx] = dataclasses.replace(items[idx], exit_only=False, max_spend=1)
                    never[JETPACK] = frozenset(never.get(JETPACK, ())) | frozenset(g.nodes.keys() - fights)
                break
    if floor == 7 and outer == 4 and principal in jumps:
        # MR-098 protects two charges until F5. The pond's own floor number would release one.
        need = max(1, MP.keep_uses(ctx, principal, outer, None) or 0)
        for j, item in enumerate(items):
            if item.name == principal:
                cap = item.uses_left if item.max_spend is None else item.max_spend
                items[j] = dataclasses.replace(item, max_spend=min(cap, max(0, item.uses_left - need)))
    # Score includes entry bonuses. Let the planner calculate it at each landing.
    minimum = dict(req.item_min_value)
    for name in jumps:
        minimum.setdefault(name, 80)
    blind = frozenset(c for c, n in g.nodes.items()
                      if not n.known or n.kind in (K.UNSEEN, K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS,
                                                   K.UNREAD, K.EXIT_UNSEEN, K.BOSS_UNSEEN)
                      or (n.kind in (K.BATTLE, K.EMERGENCY, K.SETTLEMENT)
                          and not (n.detail and (n.detail.name or "").strip())))
    return _set_req(req, items=items, item_min_value=minimum, verified_flights=frozenset(jumps),
                    blind_flights=blind, item_never=never, shared_boss_reserve=frozenset(reserve))


CONFIRMED_EXIT_KINDS = frozenset({K.DEAD_END, K.PATH_EXIT, K.BOSS})


def confirmed_exits(g: FloorGraph, req: PlanRequest) -> frozenset:
    """R-F-90: exits of the request whose cell SHOWS an exit label (险路尽头 / 险路小径 / boss) — not the template
    exits put under an unrevealed label (template_exits) and not 出口? / BOSS? of the full-floor grid."""
    return frozenset(c for c, e in req.exits.items()
                     if c in g.nodes and (g.nodes[c].kind in CONFIRMED_EXIT_KINDS or g.nodes[c].kind == K.FATE)
                     and e.kind == g.nodes[c].kind)          # K.FATE: END-F5-FATE 结局Ⅱ goal (floor5_fate_targets)


def _remnant_floor3_gate(ctx: T.Ctx, g: FloorGraph, remnant: set, vars: dict) -> None:
    """Ending IV, floor 3: fly right into the 熄日余径 only after the left half is cleared, with several move items and
    30+ relics (playbook L326-327 凉笙 / 伯爵; route_hints.remnant.floor3_jump_gate).  left_side_done = the user flag
    or every content node outside the 余径 visited.  Sets vars remnant_gate_ok (always a bool here)."""
    if not vars.get("left_side_done"):
        done = True
        for c, gn in g.nodes.items():
            if c in remnant or c == g.player or gn.visited or gn.kind in EXIT_KINDS:
                continue
            if gn.kind in (K.EMPTY, K.CLEARING, K.LOOKOUT, K.PLAYER):
                continue
            done = False
            break
        vars["left_side_done"] = done
    expr = pe.pd_get(ctx.pd, "route_hints.remnant.floor3_jump_gate", None) \
        or "left_side_done and omni_moves>=2 and relic_count>=30"
    ok, _miss = pe.cond(expr, ctx, vars)
    vars["remnant_gate_ok"] = bool(ok)


def _start_landing_ok(g: FloorGraph, ctx: T.Ctx, floor: Optional[int]) -> bool:
    """LRG #96: the start cell may be walked back onto (then an item jump) unless the player stands on a cell that stays
    a stop when entered again (visited shop / 应急助力 / door: route.STAY_STOP_KINDS)."""
    r = _route()
    fm = floor_mem(ctx, floor)
    m = (fm.nodes or {}).get(T.cell_key(g.player)) if fm is not None else None
    if r is None or m is None or not hasattr(r, "STAY_STOP_KINDS"):
        return True
    kind = m.kind if isinstance(m.kind, K) else r._kind(m.label or "")
    return kind not in r.STAY_STOP_KINDS


def resident_gate(g: FloorGraph, values: dict, forbidden: set, ctx: T.Ctx) -> Optional[tuple[set, frozenset]]:
    """(据点 cells, resident cells) when route_hints.visit_order has the wandering_resident → settlement rule and both
    a valued 据点 and a valued 流窜居民 are on the map; None otherwise."""
    rules = pe.pd_get(ctx.pd, "route_hints.visit_order.rules", []) or []
    if not any(isinstance(r, dict) and r.get("first") == "wandering_resident" and r.get("then") == "settlement"
               and not r.get("if") for r in rules):
        return None
    settle = {c for c, gn in g.nodes.items() if gn.kind == K.SETTLEMENT and not gn.visited and c in values
              and c not in forbidden and gn.badge != "兽头"}
    res = frozenset(c for c, gn in g.nodes.items() if gn.badge == "兽头" and not gn.visited and c in values
                    and c not in forbidden)
    if not settle or not res:
        return None
    return settle, res


def no_blind_cells(g: FloorGraph, view: MapView, ctx: T.Ctx, floor: Optional[int], vars: dict,
                   skip: set) -> set:
    """route_hints.no_blind_ominous (构史学泰斗 BV1t4nc6KESj 核心结论 1 + 评论; 昀屿 BV1shtW67EdU 核心结论 6;
    手册01 L610 「三层不盲跳」): on its `floors` an unrevealed 「未知的凶戾」 or a 作战 / 紧急 whose stage name is still
    unknown is not a walk / hop target until it is revealed.  Not on a floor where the hunt is preferred (the last
    AP goes into a fight), never the 理想源 / 余径 (own rules: M-RN-08 / M-RN-11 / CC-07) or a template exit (boss)."""
    cfg = pe.pd_get(ctx.pd, "route_hints.no_blind_ominous", None)
    if not isinstance(cfg, dict) or floor not in (cfg.get("floors") or []):
        return set()
    if vars.get("hunt_preferred_this_floor"):
        return set()
    try:
        tmpl = _template_exit_cells(g, view)
    except Exception:                          # noqa: BLE001
        tmpl = set()
    out = set()
    for c, gn in g.nodes.items():
        if gn.visited or c == g.player or c in skip or c in tmpl:
            continue
        named = gn.detail is not None and bool(gn.detail.name)
        if gn.kind == K.UNKNOWN_OMINOUS and not named:
            out.add(c)
        elif gn.kind in (K.BATTLE, K.EMERGENCY) and not named and cfg.get("unknown_stage", True):
            out.add(c)
    return out


def forward_step_gate(g: FloorGraph, values: dict, forbidden: set, ctx: T.Ctx, vars: dict
                      ) -> Optional[tuple[set, frozenset]]:
    """special_nodes.forward_step.after_battles_if (开拓者, 我好长一管血条呢 BV1fEGc6AEaw 核心结论 4): the 先行一步
    is entered only after one of this floor's valued fights (route.MapPlanRequest.gated: after one of the gate cells),
    because the operator sent away is back only at the next floor.  None when the condition is not True or there is
    no valued fight / 先行一步."""
    expr = pe.pd_get(ctx.pd, "special_nodes.forward_step.after_battles_if", None)
    if not isinstance(expr, str) or not expr:
        return None
    ok, _miss = pe.cond(expr, ctx, vars)
    if not ok:
        return None
    fs = {c for c, gn in g.nodes.items() if gn.kind == K.FORWARD_STEP and not gn.visited and c in values
          and c not in forbidden}
    fights = frozenset(c for c, gn in g.nodes.items() if not gn.visited and c in values and c not in forbidden
                       and gn.kind in (K.BATTLE, K.EMERGENCY, K.SETTLEMENT) and gn.badge != "兽头")
    if not fs or not fights:
        return None
    return fs, fights


def route_reminders(ctx: T.Ctx, vars: dict) -> list[str]:
    """route_hints.reminders: [{id, if, note, cite}] → the notes whose condition holds (handover / plan text only,
    they never change a route).  Unknown vars → silent."""
    out = []
    for r in pe.pd_get(ctx.pd, "route_hints.reminders", []) or []:
        if not isinstance(r, dict) or not (r.get("note") or r.get("note_from")):
            continue
        ok, _miss = pe.cond(r.get("if"), ctx, vars)
        if not ok:
            continue
        note = r.get("note")
        if r.get("note_from"):
            # route_nodes chunk 3: print a route_hints table (floor1_templates / template_tendencies.<code>)
            try:
                path = str(r["note_from"]).format(**{k: x for k, x in vars.items()
                                                      if isinstance(k, str) and not k.startswith("_")})
            except (KeyError, IndexError, ValueError):
                continue
            note = _hint_text(pe.pd_get(ctx.pd, path, None))
            if not note:
                continue
            note = str(r.get("prefix") or "") + note
        out.append(f"{note}({r.get('id', '')})")
    return out


_HINT_META_KEYS = ("cite", "used_by", "verified", "status", "data_only", "live", "note_cite")


def _hint_text(x: Any) -> str:
    """A route_hints entry as one line: a string as is, a dict's string values (metadata keys left out)."""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return "; ".join(f"{k}: {v}" for k, v in x.items() if isinstance(v, str) and k not in _HINT_META_KEYS)
    return ""


def hunt_tradeoff(ctx: T.Ctx, floor: Optional[int], boss: Optional[str] = None) -> str:
    """hunt_policy.<floor>.costs / rewards (04§5 引言 / §5.1 结算) as one line for the hunt question / plan."""
    hp = pe.pd_get(ctx.pd, f"hunt_policy.{floor}", None)
    if not isinstance(hp, dict) or not (hp.get("costs") or hp.get("rewards")):
        return ""
    parts = []
    if hp.get("costs"):
        parts.append("代价: " + "、".join(str(x) for x in hp["costs"]))
    rw = hp.get("rewards")
    if isinstance(rw, dict) and rw:
        sel = {k: x for k, x in rw.items() if not boss or pe.norm(k) == pe.norm(boss)} or rw
        parts.append("收益: " + "; ".join(f"{k} {'、'.join(str(i) for i in x)}" for k, x in sel.items()))
    alt = hp.get("alt_plans")
    if isinstance(alt, dict) and boss:
        # route_nodes chunk 5: the non-hunt plan for this boss (光荣远征 + 谒日之祈: 暗索 S1 / 钩索拉金条, 撤在门前一格)
        for k, x in alt.items():
            if pe.norm(k) == pe.norm(boss) and isinstance(x, str):
                parts.append(f"不追的打法: {x}")
    return "追猎" + "; ".join(parts)


def _is_big_red_button(gn: GNode, floor: Optional[int]) -> bool:
    name = gn.detail.name if gn.detail is not None else ""
    return floor == 5 and (BIG_RED_BUTTON in pe.norm(name) or BIG_RED_BUTTON in pe.norm(gn.label))


# GAP-MJ2-02 (丶明久 BV1wFxs66EYs M06 `007997000` / `008010000`: F5 余径岛, 谒日之祈 held, AP2 — the pilot planned 触须 → 秘境行商
# → 结构性原理 → boss and never went to the 命运所指 next to it; E24b: on the event page it does press): on the map the island's
# button shows as 「命运所指」 (K.FATE; ark #63/#70: 「里面的『命运所指』是事件“大红按钮”… 要持有【谒日之祈】才出现」), not as a
# 不期而遇 named 大红按钮, so _big_red_cells never found it and MJ_F5_HUNT_ON fell back to 「地图上没有大红按钮: 照常走出口」.
# A 命运所指 inside this floor's 熄日余径 cells (vars._remnant_cells, floor 5, ending IV) is now the button (valued / last AP /
# required exactly like the 不期而遇 one).  Main-map 命运所指 cells are unchanged.
MJ2_GAP02_ON = True
MJ2_GAP02_CITES = ["GAP-MJ2-02", "VOD-MJ2-IV-01", "丶明久 BV1wFxs66EYs 2:13:31"]
MJ2_GAP03_ON = True                 # GAP-MJ2-03: the jetpack keeps its ≥80 / never_into rule inside the 余径岛 too
MJ2_GAP03_STRICT = ("一次性喷气背包",)


def _player_on_island(view: Optional[MapView]) -> bool:
    """GAP-MJ2-02: ark's separate island block (MapView.separate_blocks, relative cells) contains the player's own [0]."""
    for b in (getattr(view, "separate_blocks", None) or []) if view is not None else []:
        if any(tuple(x) == (0, 0) for x in b or ()):
            return True
    return False


def _button_node(c: Cell, gn: GNode, floor: Optional[int], vars: Optional[dict]) -> bool:
    """The 大红按钮 on the map: a 不期而遇 named so (panel / label), or (MJ2_GAP02_ON) the 余径岛's 命运所指 on floor 5."""
    if gn.kind == K.ENCOUNTER and _is_big_red_button(gn, floor):
        return True
    return bool(MJ2_GAP02_ON and floor == 5 and gn.kind == K.FATE and (vars or {}).get("target_ending") == "IV"
                and c in ((vars or {}).get("_remnant_cells") or ()))


# VOD-NA-HUNT-01 (幻术杯 钠镓 BV1CgW86nE7x 31:41 「你耗尽了所有行动力，它们追上了你」 → 三层追猎 赤金厄运, 团结阵线解放德莱昂进门
# −7, 命 10 → 3; 47_macro_plan 「追猎赤金厄运直接漏 boss 约扣 7」; 黑白的星子 cv51804141 「至少扣 1–2 血」).  Already there:
# hunts never planned unless hunt_policy allows them (user 「不主动追猎」), R-F-90 safe_exits keeps a confirmed exit in
# reach after every leg when no hunt is allowed, forced_hunt_salvage when no exit can be reached any more.  Missing: on a
# floor where hunt_policy ALLOWS a hunt but does not prefer it, a plan that spends the AP to 0 (the hunt end, value 0)
# competed with the exit plans for free — the hunt boss's life was not counted.  Now that end carries the expected
# target-life loss × the per-life value (utopia 激进: 20, 40 when the life after is ≤7; a loss that kills = 1000), so
# plans that keep the AP for the exit score higher.  A preferred hunt (hunt_policy prefer / profile) is unchanged.
NA_HUNT01_ON = True             # test switch: VOD-NA-HUNT-01 a non-preferred allowed hunt end counts the hunt boss's life
NA_HUNT_LIFE_COST = {3: 7}      # floor → expected 目标生命 lost (F3 赤金厄运 boss let in); other floors NA_HUNT_LIFE_DEFAULT
NA_HUNT_LIFE_DEFAULT = 2
NA_HUNT_LETHAL = 1000.0


def hunt_life_penalty(ctx: T.Ctx, floor: Optional[int], vars: Optional[dict] = None) -> tuple[float, str]:
    """VOD-NA-HUNT-01: (value subtracted from a hunt end, note).  (0, '') when the switch is off."""
    if not NA_HUNT01_ON or floor is None:
        return 0.0, ""
    cost = int(NA_HUNT_LIFE_COST.get(int(floor), NA_HUNT_LIFE_DEFAULT))
    cfg = _policy_walk_cfg(ctx, "激进")
    life = ctx.state.life if isinstance(ctx.state.life, int) and not isinstance(ctx.state.life, bool) else None
    sh = int(getattr(ctx.state, "shield", None) or 0)
    if life is not None and life + sh - cost <= 0:
        return NA_HUNT_LETHAL, (f"追猎预计 −{cost} 目标生命, 现在生命 {life}+护盾 {sh} → 会死: 行动力留给出口"
                                f"(VOD-NA-HUNT-01)")
    low = life is None or life + min(sh, cost) - cost <= int(cfg.get("low_life", 7))
    per = float(cfg.get("penalty_low_life" if low else "penalty", 20))
    pen = cost * per
    src = "三层赤金厄运放 boss 约 −7" if int(floor) == 3 else "追猎至少扣 1–2 血"
    return pen, (f"追猎预计 −{cost} 目标生命({src}) → 追猎结尾记 −{pen:g}, "
                 f"留够行动力走出口的路线更优(VOD-NA-HUNT-01)")


def hunt_extra_nodes(g: FloorGraph, req: PlanRequest) -> int:
    """CC-MB-06: valued visits of the best hunt plan (AP spent to 0, no exits) minus those of the best exit plan."""
    r = _route()
    try:
        a = r.plan(g, dataclasses.replace(req, allow_no_exit=False))
        b = r.plan(g, _set_req(req, exits={}, allow_no_exit=True, hunt_value=0.0, hunt_zero_ap=True))
        if b.end != "hunt":
            return 0
        return r.visit_count(b) - (r.visit_count(a) if a.end == "exit" else 0)
    except Exception:                          # noqa: BLE001 - no route / stub: unknown → 0 (no hunt)
        return 0


def _apply_hunt_pref(req: PlanRequest, g: FloorGraph, ctx: T.Ctx, floor: Optional[int], hp: HuntPref, vars: dict,
                     steps: dict, notes: list) -> PlanRequest:
    """CC-03 / CC-04 / CC-05: a hunting floor.  No 险路尽头 / 小径 / 出口? (and no 三层 boss) exit goals; the AP is
    spent to exactly 0 with the last point into a fight; 险路尽头 becomes a 谒日之祈 stop when it is wanted."""
    drop = {K.DEAD_END, K.PATH_EXIT, K.EXIT_UNSEEN}
    if getattr(hp, "mj2_f4portal", False):
        return _apply_f4portal(req, g, hp, notes)
    mj5 = getattr(hp, "mj_f5hunt", False)
    if mj5 and not _big_red_cells(g, floor, vars) and not (pe.holds(ctx.state, SUN_PACT_RELIC)
                                                            or ctx.state.flags.get("sun_pact_done")):
        # VOD-MJ-BTN-01: no 大红按钮 reachable on this map and no 祭日之契 yet → keep the normal exits (no hunt)
        notes.append("五层持谒日之祈但地图上没有大红按钮: 本层不追猎, 照常走出口(VOD-MJ-BTN-01)")
        return req
    if floor == 3 or getattr(hp, "fd_f6hunt", False) or mj5:
        # VOD-FD-F6HUNT-01: F6 with 祭日之契 — the hunt is 熄日; VOD-MJ-BTN-01: F5 — the hunt is 痛苦将息
        drop |= {K.BOSS, K.BOSS_UNSEEN}
    exits = {c: e for c, e in req.exits.items() if e.kind not in drop}
    values = dict(req.values)
    visit_exits: set = set()
    requires: frozenset = frozenset()
    # Q-RN-09 loop guard: the pilot already left this floor's 险路尽头 through 「离开黑池」 → no 谒日之祈 visit and
    # (below, once the hunt plan stands) the 尽头 is never entered again
    left_here = floor is not None and ctx.state.flags.get(DEAD_END_LEFT_FLAG) == floor
    if hp.prayer:
        ends = sorted((steps.get(c, 99), c) for c, gn in g.nodes.items()
                      if gn.kind == K.DEAD_END and not gn.visited and c not in req.forbidden and not left_here)
        if ends:
            for _s, c in ends:
                values[c] = PRAYER_VISIT_VALUE
                visit_exits.add(c)
            if hp.prayer_required:
                requires = frozenset([ends[0][1]])
            elif floor == 1 and xh005_floor1_sun_pact(ctx, vars)[0]:
                # VOD-JW-XH-005 (金乌 BV1xhHu6bEy3 3:24 + MR-012): 一层腿多 → the nearest 尽头 is a required STOP (not an
                # exit) before the hunt; decide_map tries the other 尽头 cells, then drops the requirement (as before)
                # when no hunt route includes one within max_value_loss of the free route (「顺手」)
                requires = frozenset([ends[0][1]])
                vars["_xh005"] = ends[0][1]
                vars["_xh005_cands"] = [c for _s, c in ends]
                notes.append(xh005_floor1_sun_pact(ctx, vars)[1])
            notes.append("险路尽头只为谒日之祈进去, 拿完退出事件继续(CC-05)")
        elif hp.prayer_required:
            # Ⅳ 线二层: the 尽头 is not on the map yet → keep the normal exits, no hunt (CIV-26/27)
            notes.append("要先拿谒日之祈但地图上还没看到险路尽头: 本层先不追猎")
            return req
    if left_here:
        for c, gn in g.nodes.items():
            if gn.kind == K.DEAD_END and c != g.player:
                req.forbidden.add(c)
        notes.append("本层已从险路尽头「离开黑池」回到地图: 不再进尽头, 继续耗行动力进追猎(Q-RN-09)")
    reds = _big_red_cells(g, floor, vars)
    for c, gn in g.nodes.items():
        if _button_node(c, gn, floor, vars) and not gn.visited and c not in reds:
            req.forbidden.add(c)
    for c in reds:
        if c not in req.forbidden:
            values[c] = BIG_RED_VALUE
    walk_after = frozenset()
    if reds and mj5:
        # VOD-MJ-BTN-01 (丶明久 1:50:48 AP1 → 按钮, E某人 3:01): the button is the LAST AP, the 灰坑 / 祭日之契 follow and the
        # AP-0 hunt is the boss; the button must be on the plan (hunt_requires)
        reds_last = frozenset(reds)
        requires = frozenset(requires) | frozenset(reds)
        notes.append("五层: 大红按钮放在最后 1 行动力, 之后行动力 0 → 追猎 = 痛苦将息(VOD-MJ-BTN-01)")
    elif reds and pe.WIN_BUTTON_ON and squad_profile(ctx) != CIV:
        # WIN-EV-BUTTON (摩根和外公 BV1onWD6PE9e E15 pressed mid-F5, then 无人商店 / 2nd 绿店 / 回滚文明; 皮丶蛋丶丶 #29 and
        # 青云 #58 pressed with AP >1; all won): the button may come before other visits as long as every leg after it
        # walks (祭日之契 breaks a part after one move).  文明开化 keeps 金乌 CIV-53 (last AP only).
        walk_after, reds_last = frozenset(reds), frozenset()
        notes.append("大红按钮: 之后只走路(祭日之契让加工品用一次就坏), 不必是最后一点行动力(WIN-EV-BUTTON)")
    else:
        reds_last = frozenset(reds)
        if reds:
            notes.append("大红按钮只在最后一点行动力按(之后余径消失、加工品只能用一次, CIV-53)")
    if getattr(hp, "fd_f6hunt", False) or mj5:
        notes.append(hp.why[0] if hp.why else ("VOD-MJ-BTN-01" if mj5 else "VOD-FD-F6HUNT-01"))
    last_kinds = HUNT_LAST_KINDS
    if floor == 3 and squad_profile(ctx) == CIV and ctx.state.target_ending == "I":
        last_kinds = last_kinds | {K.WONDERLAND}
        notes.append("三层一结局：最后一点可进作战或误入奇境，按路线收益选择")
    else:
        notes.append("本层偏好追猎: 不以险路尽头/小径出层, 行动力用到 0 且最后一点进作战(CC-03, CIV-82)")
    return _set_req(req, exits=exits, values=values, allow_no_exit=True, hunt_value=hp.value, hunt_zero_ap=True,
                    hunt_last_kinds=last_kinds, visit_exits=frozenset(visit_exits), hunt_requires=requires,
                    last_only=reds_last, walk_after=walk_after)


def _apply_f4portal(req: PlanRequest, g: FloorGraph, hp: HuntPref, notes: list) -> PlanRequest:
    """Q-MJ2-01: the last AP into an unvisited, not forbidden 误入奇境; no exits; 结构性原理 out of the items."""
    portals = frozenset(c for c, gn in g.nodes.items() if gn.kind == K.WONDERLAND and not gn.visited
                        and c not in req.forbidden and c not in req.impassable and c != g.player)
    if not portals:
        notes.append("四层最后 1 行动力但地图上没有能去的误入奇境: 照常走出口(Q-MJ2-01)")
        return req
    values = dict(req.values)
    for c in portals:
        values[c] = max(float(values.get(c, 0.0) or 0.0), MJ2_F4PORTAL_VALUE)
    keep = {pe.norm(n) for n in MJ2_F4PORTAL_KEEP}
    items = [i for i in req.items if pe.norm(canon_item(i.name)) not in keep]
    notes.append(hp.why[0] if hp.why else "Q-MJ2-01")
    notes.append("四层: 最后 1 行动力进误入奇境(结构性原理留给五层余径岛), 之后行动力 0 → 追猎(Q-MJ2-01)")
    return _set_req(req, exits={}, values=values, items=items, allow_no_exit=True, hunt_value=hp.value,
                    hunt_zero_ap=True, hunt_last_kinds=frozenset({K.WONDERLAND}), last_only=portals,
                    visit_exits=frozenset(), hunt_requires=frozenset())


def _big_red_cells(g: FloorGraph, floor: Optional[int], vars: dict) -> set:
    """大红按钮 (灰坑 → 祭日之契): ending IV, floor 5, only as the last AP before the hunt (CIV-53)."""
    if floor != 5 or vars.get("target_ending") != "IV":
        return set()
    return {c for c, gn in g.nodes.items() if _button_node(c, gn, floor, vars) and not gn.visited}


TRANSIT_VALUE = 0.01
TRANSIT_KINDS = {K.ENCOUNTER, K.WISH, K.LOSS_GAIN, K.SAFE_CORNER, K.FORWARD_STEP, K.EMERGENCY_AID, K.STRANGE_SHOP,
                 K.SECRET_SHOP, K.UNKNOWN_SECRET, K.PASSAGE, K.FATE}


def transit_request(g: FloorGraph, req: PlanRequest) -> tuple[PlanRequest, list[str]]:
    """Second pass when no route exists: non-battle content cells with value 0 that are not forbidden get a
    token value so the planner may cross them (POLICY R-E-01 「无路可走」 exception) [推断].  Battles, settlements,
    forbidden and 兽头 cells are never added."""
    import dataclasses as _dc
    values = dict(req.values)
    crossed = []
    for c, gn in g.nodes.items():
        if c in values or c in req.forbidden or c in req.impassable or gn.visited or gn.badge == "兽头":
            continue
        if gn.kind in TRANSIT_KINDS:
            values[c] = TRANSIT_VALUE
            crossed.append(f"{gn.label}{c}")
    return _dc.replace(req, values=values), crossed


FORCED_BATTLE_KINDS = {K.BATTLE, K.EMERGENCY, K.UNKNOWN_OMINOUS, K.NARROW}      # never a 据点 (H-06)
FORCED_PENALTY = {"battle": 15.0, "skip_battle": 30.0, "emergency": 35.0, "ominous": 40.0, "narrow": 45.0}


def battle_transit_request(g: FloorGraph, req: PlanRequest, vars: dict) -> tuple[PlanRequest, list]:
    """LRG #18: every route to an exit passes a battle (e.g. floor 2 「不打普通作战」, AP ≤2): open the 'soft'
    fight cells (skip verdict / 0-value fight; never H-06 据点 / risky 凶戾 / 兽头 / 余径 / 实托邦) with a negative
    value = the battle's cost, so the cheapest one is chosen: a known battle (15) < a skip battle (30) < an
    emergency (35) < an unknown 凶戾 (40) < 狭路相逢 (45)."""
    import dataclasses as _dc
    soft = vars.get("_soft_fight") or {}
    pen = dict(FORCED_PENALTY)
    for k, v in (vars.get("_forced_penalty") or {}).items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            pen[k] = float(v)
    values = dict(req.values)
    forbidden = set(req.forbidden)
    used = []
    for c, (verdict, kind) in sorted(soft.items()):
        if c not in forbidden or c in req.impassable or c not in g.nodes:
            continue
        if kind == K.BATTLE:
            p = pen["skip_battle"] if verdict == "skip" else pen["battle"]
        elif kind == K.EMERGENCY:
            p = pen["emergency"]
        elif kind == K.UNKNOWN_OMINOUS:
            p = pen["ominous"]
        elif kind == K.NARROW:
            p = pen["narrow"]
        else:
            continue
        forbidden.discard(c)
        values[c] = -p
        used.append(c)
    return _dc.replace(req, values=values, forbidden=forbidden), used


def _encounter_ok(gn: GNode, floor: Optional[int], cash: Optional[int], enc_cash: int, *,
                  ctx: Optional[T.Ctx] = None, vars: Optional[dict] = None) -> bool:
    """R-E-01: cash ≥4; 二层不走不期; 三层只走已知高收益(跳舞).  CC-09: a profile's events._gate_by_floor.<floor>.if
    replaces the hard-coded rule of floors 2 / 3 (文明开化: 2 never, 3 known dance).  On the other floors the gate
    text is the rule the node scores implement (文明开化 4: M-CIV-06/07 85/35; 5: M-CIV-08 35 once 五火 + 仙女 were
    seen), so it is only a hard gate there when the entry says "hard": true."""
    name = gn.detail.name if gn.detail is not None else ""
    if cash is not None and cash < enc_cash:
        return False
    gate = pe.pd_get(ctx.pd, f"events._gate_by_floor.{floor}", None) if ctx is not None and floor is not None \
        else None
    if isinstance(gate, dict) and gate.get("if") not in (None, "") and (floor in GATE_HARD_FLOORS
                                                                       or gate.get("hard") is True):
        v = _node_vars(gn, vars if vars is not None else map_vars(ctx))
        if cash is not None:
            v["cash"] = cash
        val, _miss = pe.cond(pe.user_life_pref_expr(gate["if"]), ctx, v)     # GR-LIFE-PREFS (文明开化 4: life ≥10)
        return bool(val)
    if floor == 2:
        # 手册01§6 二层5 (暴力澄闪 BV1iy8o6eEKa): 缺钱时一次不期为呼吸的红苔 → special_nodes.encounter_floor2_exception
        exc = pe.pd_get(ctx.pd, "special_nodes.encounter_floor2_exception", None) if ctx is not None else None
        if isinstance(exc, dict) and exc.get("if"):
            v = _node_vars(gn, vars if vars is not None else map_vars(ctx))
            if cash is not None:
                v["cash"] = cash
            val, _miss = pe.cond(exc["if"], ctx, v)
            return bool(val)
        return False
    if floor == 3:
        return pe.norm(name) == pe.norm(pe.DANCE_TITLE)
    return True


GR_HUNT_F3_ONLY_ON = True     # 2026-11-15 GUIDE-RECHECK GR-HUNT-F3 (user 「F3 only」 for every squad but 文明开化)
GR_HUNT_F3_FLOOR = 3


def hunt_allowed(floor: Optional[int], ctx: T.Ctx, vars: Optional[dict] = None) -> tuple[bool, str]:
    hp = pe.pd_get(ctx.pd, f"hunt_policy.{floor}", None)
    if not isinstance(hp, dict):
        return False, "没有追猎规则"
    if GR_HUNT_F3_ONLY_ON and floor != GR_HUNT_F3_FLOOR and squad_profile(ctx) != CIV:
        # GR-HUNT-F3 (user 2026-11-15 「F3 only」, Q-NR-01; 「攻略没说要追猎就避免追猎」): no voluntary hunt on F1 / F2 /
        # F4 / F5 / F6 (hunt_policy.1/2 N16, .5 痛苦将息 / Ⅳ, .6) — the route keeps an exit; an AP-0 forced hunt is
        # still handled (decide_map stop).  文明开化 keeps 金乌's hunt floors (its profile hunt_policy)
        return False, f"第{floor}层不主动追猎(用户 2026-11-15「F3 only」, 文明开化除外)"
    a = hp.get("allow")
    if hp.get("life_never_if") and a not in (False, None):
        # route_nodes chunk 4 (黑白的星子 cv51804141 核心结论 7): 目标生命 ≤5 时三、四层不触发追猎 (至少扣 1–2 血);
        # read per floor, so a squad profile's own hunt_policy.<n> (文明开化) keeps it.  Unknown life → silent.
        lv, _ = pe.cond(pe.user_life_expr(hp["life_never_if"]), ctx, dict(vars or map_vars(ctx)))   # GR-LIFE-ALL
        if lv:
            return False, f"{hp['life_never_if']} (生命太低不追猎)"
    if a in (False, None):
        return False, "本层不追猎(R-F-30)"
    v = dict(vars or map_vars(ctx))
    v.setdefault("boss", ctx.state.flags.get(f"boss_f{floor}"))
    if hp.get("never_if"):
        # route_nodes chunk 5: checked before an unconditional allow too (hunt_policy.6 allow:true + never_if 结局Ⅲ
        # 持白模鸟 / 涂装黎博利: 六层追猎的畸症不吃「进 boss 前触发」的攻速藏, 04 畸症 4:20-4:35)
        nv, _ = pe.cond(hp["never_if"], ctx, v)
        if nv:
            return False, f"{hp['never_if']}" + (f" ({hp['never_note']})" if hp.get("never_note") else "")
    if a is True:
        return True, hp.get("note", "允许")
    val, miss = pe.cond(a, ctx, v)
    return bool(val), f"{a}: {'成立' if val else ('未知' if val is None else '不成立')}"


def _hunt_never(floor: Optional[int], ctx: T.Ctx, vars: dict) -> Optional[str]:
    """The hunt_policy.<floor> life_never_if / never_if row that holds now (None = neither, or unknown)."""
    hp = pe.pd_get(ctx.pd, f"hunt_policy.{floor}", None)
    if not isinstance(hp, dict):
        return None
    for key in ("life_never_if", "never_if"):
        if hp.get(key):
            val, _miss = pe.cond(pe.user_life_expr(hp[key]), ctx, vars)     # GR-LIFE-ALL (life_never_if)
            if val:
                return str(hp[key])
    return None


# ----------------------------------------------------------------------------------------------------------
# v0.3 hunt preference (CC-03 / CC-04 / CC-05 / CC-MB-06)
# ----------------------------------------------------------------------------------------------------------
@dataclass
class HuntPref:
    allowed: bool = False
    preferred: bool = False
    value: float = 0.0
    ap_low_off: bool = False
    prayer: bool = False                 # visit 险路尽头 for 谒日之祈 before hunting (CC-04 ②, CIV-13)
    prayer_required: bool = False        # CIV-26: Ⅳ 线二层 — no hunt before it
    ask: Optional[str] = None            # ask_user_if holds and flags.hunt_ack_f<floor> is unset
    why: list = field(default_factory=list)
    nr_hunt01: bool = False              # VOD-NR-HUNT-01: the F3 谒日之祈 hunt instead of the boss (nr_hunt01_gate)
    fd_f6hunt: bool = False              # VOD-FD-F6HUNT-01: F6 with 祭日之契 — the AP-0 hunt IS 熄日 (fd_f6hunt_gate)
    mj_f5hunt: bool = False              # VOD-MJ-BTN-01 / Q-MJ-01: F5 button at the last AP, the AP-0 hunt IS 痛苦将息
    mj2_f4portal: bool = False           # Q-MJ2-01: F4 last AP into the 误入奇境, then the AP-0 hunt (晶矿惊蝗)


def _expr(s: Any) -> Any:
    """policy text like "boss=='狂热敬虔' (追猎是…)" → the expression part."""
    if not isinstance(s, str):
        return s
    return re.split(r"\s*（|\s+\(", s.strip(), maxsplit=1)[0].strip()      # never inside has('x') calls


def dead_end_help_cond(ctx: T.Ctx) -> str:
    """Condition of 「帮助倒下的探险家同伴」 (谒日之祈): exits.dead_end_options_order[0].if (CC-05); 多边贸易 → its
    conditional_overrides entry or 「付完仍 ≥5」 (CC-MB-07, MB-28)."""
    default = "target_ending=='IV' and option_present and ((floor==1 and cash-10>=20) or (floor>=2 and cash>=10))"
    legacy = "target_ending=='IV' and option_present and cash-10>=20"                  # v0.3 data (EV-17)
    expr = default
    for ent in pe.pd_get(ctx.pd, "exits.dead_end_options_order", []) or []:
        if isinstance(ent, dict) and pe.norm(ent.get("option")) == pe.norm("帮助倒下的探险家同伴"):
            expr = ent.get("if") or default
            break
    for co in pe.pd_get(ctx.pd, "conditional_overrides", []) or []:
        if isinstance(co, dict) and co.get("key") == "exits.dead_end_options_order[0].if":
            ok, _ = pe.cond(co.get("applies_if"), ctx)
            if ok and isinstance(co.get("value"), str):
                if MJ_F1_PRAYER_ON and squad_profile(ctx) == MB and "floor" not in co["value"] \
                        and re.search(r"cash-10>=\d+\s*$", co["value"]):
                    return default                   # VOD-MJ-F1-01: the 多边 profile's inferred 「付完仍 ≥5」 (MB-28)
                return co["value"]
    if MJ_F1_PRAYER_ON and squad_profile(ctx) == MB and "floor" not in str(expr) \
            and re.search(r"cash-10>=\d+\s*$", str(expr)):
        return default                               # VOD-MJ-F1-01: the 多边 profile row 「cash-10>=5」 merged into the data
    if squad_profile(ctx) == MB and expr in (default, legacy):
        if MJ_F1_PRAYER_ON:
            # VOD-MJ-F1-01 (丶明久 BV1uK4u6LEL1 09:07 一层 AP1 锭≈15 → 三重身「接受它的提议」, 不买; 22:27 二层尽头 11 → 1 锭买谒日之祈;
            # won): 多边 follows the floor split too — floor 1 only with ≥20 left after the 10, floor 2+ with 10 in hand
            # (the 多边 「付完仍 ≥5」 (MB-28) would buy at 15 on F1 and refuse at 11 on F2 — both the winner's opposite)
            return default
        left = int(pe.pd_get(ctx.pd, "thresholds.multitrade_prayer_min_left", 5) or 5)
        return f"target_ending=='IV' and option_present and cash-10>={left}"
    if WIN_PRAYER_F1_ON and squad_profile(ctx) != CIV:
        # WIN-RT-PRAYER1 (x2048x BV1nRWz6GEpy E01 and 余余银 both took 谒日之祈 on floor 1, both won): the floor-1 branch
        # keeps cash-10 ≥20 but no longer needs a thin floor (文明开化 stays on 金乌 CIV-13)
        expr = re.sub(r"\s+and\s+thin_floor1\b", "", str(expr))
    return expr


WIN_PRAYER_F1_ON = True             # WIN-RT-PRAYER1 (2026-11-15 winners' adoption)
MJ_F1_PRAYER_ON = True              # VOD-MJ-F1-01 (丶明久 BV1uK4u6LEL1 09:07 / 22:27): 多边 uses the F1 ≥20-left / F2+ ≥10 split


def prayer_wanted(ctx: T.Ctx, vars: dict) -> tuple[bool, str]:
    """Should the plan visit 险路尽头 for 谒日之祈 on this floor?  Never twice, never when already held."""
    floor = vars.get("floor")
    st = ctx.state
    if vars.get("target_ending") != "IV":
        return False, "不打结局Ⅳ"
    if pe.holds(st, "谒日之祈") or st.flags.get("prayer_taken"):
        return False, "已有谒日之祈"
    if st.flags.get("dead_end_helped") is not None:
        return False, f"第{st.flags.get('dead_end_helped')}层已经帮过探险家"
    expr = dead_end_help_cond(ctx)
    val, miss = pe.cond(expr, ctx, {**vars, "option_present": True})
    if not val:
        return False, f"{expr} " + ("不成立" if val is False else f"未知(缺{miss})")
    return True, f"{expr} 成立"


def xh005_floor1_sun_pact(ctx: T.Ctx, vars: Optional[dict] = None) -> tuple[bool, str]:
    """VOD-JW-XH-005 (金乌 BV1xhHu6bEy3 3:24 屏幕字「一层腿如果非常多 可以顺手把结局拿了 再进追猎」; MR-012; 用户
    2026-11-13 「Yes, add it」, thresholds 推断 approved as-is).  True when ALL hold (data hunt_policy.1.xh005_floor1_sun_pact):
      squad profile 文明开化, floor == cfg.floor (1), target_ending == cfg.ending ('IV'), 谒日之祈 not held / not bought
      (prayer_taken, dead_end_helped), move_item_uses >= cfg.move_item_uses_min (3; map_vars move_item_uses = uses left
      of every carried non-random move item, the legs_guard count) and cash >= cfg.cash_min (30 = 10 锭 for the item +
      20 to enter floor 2; cash on hand = HUD / state ingots, never 前瞻性投资).  Unknown counts → False.
    Then the hunt route (_apply_hunt_pref) makes the nearest 险路尽头 a required stop, _dead_end buys 谒日之祈 there and
    「离开黑池」 (dead_end_leave_allowed, Q-RN-09) returns to the map for the hunt.  False → everything as before
    (floor 1: CIV-13 optional stop; floor 2: MR-012 / CIV-26)."""
    cfg = pe.pd_get(ctx.pd, XH005_KEY, None)
    if not isinstance(cfg, dict) or not cfg:
        return False, "没有 VOD-JW-XH-005 数据"
    v = vars if vars is not None else map_vars(ctx)
    st = ctx.state
    if squad_profile(ctx) != CIV or (cfg.get("squad") and pe.norm(str(cfg["squad"])) not in pe.norm(st.squad_name)):
        return False, "不是文明开化"
    floor = v.get("floor")
    if floor is None or floor != int(cfg.get("floor", 1)):
        return False, f"第{floor}层不是一层"
    if v.get("target_ending") != str(cfg.get("ending") or "IV"):
        return False, f"目标结局 {v.get('target_ending')} 不是 {cfg.get('ending') or 'IV'}"
    if pe.holds(st, "谒日之祈") or st.flags.get("prayer_taken") or st.flags.get("dead_end_helped") is not None:
        return False, "谒日之祈已拿"
    uses, need_uses = v.get("move_item_uses"), int(cfg.get("move_item_uses_min", 3))
    cash, need_cash = v.get("cash"), int(cfg.get("cash_min", 30))
    if uses is None or uses < need_uses:
        return False, f"移动件剩余次数 {uses} < {need_uses}"
    cage_credit = 16 if pe.holds(st, "笼控器") else 0
    if cash is not None and 10 <= cash < need_cash and cage_credit:
        after = cash - 10
        # On N9+ allow for the floor-change tax. Unknown difficulty uses the conservative estimate too.
        if st.difficulty is None or st.difficulty >= 9:
            after = after * 9 // 10
        if after + cage_credit >= need_cash - 10:
            return True, (f"文明开化顺路上供后预计进二层黄店有 {after} 锭，笼控器可卖 16 锭，"
                          f"合计 ≥{need_cash - 10}（学集裁判09 7:39–8:02；凉笙 12:34）")
    if cash is None or cash < need_cash:
        return False, f"现金 {cash} < {need_cash}"
    return True, (f"一层腿多(移动件剩余 {uses} 次 ≥{need_uses})且现金 {cash} ≥{need_cash} → 顺手进险路尽头拿谒日之祈, "
                  "再离开黑池继续追猎(VOD-JW-XH-005, 金乌 3:24, MR-012)")


# VOD-NR-HUNT-01 (幻术杯 x2048x BV1nRWz6GEpy 1:17:51–1:25:40: 三层持谒日之祈不打 boss, 最后 1 行动力飞进熄日余径打诞生礼 →
# AP0 接受追猎「哀悼铁腕」完美 +2 藏; pharmarcist BV1npW16tEHp 48:45 持谒日之祈打险路恶敌赤金厄运 −3 命 −3 盾; 手册 06 §6.1
# 「持谒日之祈…也可以三层追猎」).  User 2026-11-15 「Yes, do it on F3」 (Q-NR-01 = F3 only).  On floor 3 with 谒日之祈 and
# target ending IV the floor plan no longer ends at the boss: hunt_pref returns a preferred hunt (exits incl. the boss
# dropped by _apply_hunt_pref, AP spent to exactly 0, the last AP into a fight), and build_request gives the 余径 /
# 紧急 battles a bonus.  This overrides, here only, hunt_policy.3 (no voluntary hunt), R-F-90 (exit reachable),
# NA-HUNT-01's hunt-life penalty (the hunt is preferred) and USER_BOSS_AP_ON (no boss end).  Gates (all must hold;
# otherwise the old route): life known, life + shield ≥ 6 (spec), the NA-HUNT-01 life model says the hunt does not kill
# (life + shield − NA_HUNT_LIFE_COST[3] > 0), boss_gate (R-F-23: E2 carry + life ≥8), flags.hunt_ack_f3 not False,
# no hunt_fallback_f3 (IT3-7: no hunt route → boss), and (build_request) at least one unvisited, not forbidden
# 紧急 or 余径 battle whose value is > 0 after every life veto (VOD-NA-LIFE-01, PH-EM-01 …).  Floors ≠ 3 unchanged.
NR_HUNT01_ON = True             # test switch: VOD-NR-HUNT-01 F3 谒日之祈 → last AP into a battle, accept the 追猎
NR_HUNT01_FLOOR = 3
NR_HUNT01_VALUE = 40.0          # spec effect.bonus: the hunt end and each qualifying battle
NR_HUNT01_MIN_LIFE = 6          # spec: life + shield ≥ 6
NR_HUNT01_REMNANT_KINDS = frozenset({K.BATTLE, K.EMERGENCY, K.UNKNOWN_OMINOUS})
NR_HUNT01_OFF_VAR = "_nr_hunt01_off"
NR_HUNT01_CITES = ["VOD-NR-HUNT-01", "Q-NR-01", "user 2026-11-15 「Yes, do it on F3」", "x2048x BV1nRWz6GEpy 1:17:51",
                   "pharmarcist BV1npW16tEHp 48:45", "手册06§6.1"]


def nr_hunt01_gate(floor: Optional[int], ctx: T.Ctx, vars: Optional[dict]) -> tuple[bool, str]:
    """VOD-NR-HUNT-01 gates that need no map (the battle check is nr_hunt01_cells in build_request)."""
    v = vars or {}
    st = ctx.state
    if not NR_HUNT01_ON or floor != NR_HUNT01_FLOOR or v.get(NR_HUNT01_OFF_VAR):
        return False, ""
    if v.get("target_ending") != "IV" or not pe.holds(st, "谒日之祈"):
        return False, "不是结局Ⅳ持谒日之祈"
    if st.flags.get(f"hunt_fallback_f{floor}") or st.flags.get(f"hunt_ack_f{floor}") is False:
        return False, "本层已改走出口 / 你答过不追猎"
    life = st.life if isinstance(st.life, int) and not isinstance(st.life, bool) and not st.life_stale else None
    if life is None:
        return False, "生命未知"
    sh = int(getattr(st, "shield", None) or 0)
    cost = int(NA_HUNT_LIFE_COST.get(int(floor), NA_HUNT_LIFE_DEFAULT))
    if life + sh < NR_HUNT01_MIN_LIFE or life + sh - cost <= 0:
        return False, f"生命 {life}+护盾 {sh}: 追猎预计 −{cost} 会死 / 不到 {NR_HUNT01_MIN_LIFE}"
    ok, why = boss_gate(ctx, v)
    if not ok:
        return False, why
    return True, (f"三层持谒日之祈(结局Ⅳ): 不打险路恶敌 boss, 最后 1 行动力打余径 / 紧急作战后接受追猎"
                  f"(生命 {life}+护盾 {sh}, 追猎预计 −{cost}; VOD-NR-HUNT-01, 用户 11-15「Yes, do it on F3」)")


# VOD-FD-F6HUNT-01 / Q-FD-01 (幻术杯 E某人QAQ BV1FdWz6rEMd 3:28:07 `012487000.jpg` 「行动力耗尽未击败险路恶敌 将强制触发追猎」
# → 3:29:24 `012564000.jpg` 关卡加载「熄日」 → 3:32:11 `012731000.jpg` 旧日重燃; user 2026-11-15 「Yes, F6 hunt = 熄日」):
# on floor 6 while holding 祭日之契 (ending IV) the AP-0 hunt opens 熄日 itself → the floor plan spends the AP to exactly 0
# (last point into a fight, like every hunting floor) and walks no steps to the 熄日 node: the boss exits are dropped
# (_apply_hunt_pref).  An exception to GR_HUNT_F3_ONLY_ON / Q-NR-01 for this floor only; F2 / F4 / F5 voluntary hunts
# stay off.  USER_BOSS_AP_ON is consistent (the boss fight starts at 0 AP); 大红按钮 is floor 5 only (_big_red_cells).
# Gates: switch, floor 6, target ending IV, 祭日之契 held (or flags.sun_pact_done), no hunt_fallback_f6 (IT3-7: no hunt
# route → the old boss route), flags.hunt_ack_f6 not False.
WIN_FD_F6HUNT_ON = True         # test switch: VOD-FD-F6HUNT-01 F6 祭日之契 → AP 0, the hunt is 熄日
FD_F6HUNT_FLOOR = 6
FD_F6HUNT_VALUE = 40.0          # spec effect.bonus
FD_F6HUNT_CITES = ["VOD-FD-F6HUNT-01", "Q-FD-01", "user 2026-11-15 「Yes, F6 hunt = 熄日」",
                   "E某人QAQ BV1FdWz6rEMd 3:28:07–3:32:11"]


def fd_f6hunt_gate(floor: Optional[int], ctx: T.Ctx, vars: Optional[dict]) -> tuple[bool, str]:
    """VOD-FD-F6HUNT-01 gates (see above)."""
    v = vars or {}
    st = ctx.state
    if not WIN_FD_F6HUNT_ON or floor != FD_F6HUNT_FLOOR:
        return False, ""
    if v.get("target_ending", getattr(st, "target_ending", None)) != "IV":
        return False, "不是结局Ⅳ"
    if not (pe.holds(st, SUN_PACT_RELIC) or st.flags.get("sun_pact_done")):
        return False, "没有祭日之契"
    if st.flags.get(f"hunt_fallback_f{floor}") or st.flags.get(f"hunt_ack_f{floor}") is False:
        return False, "本层已改走出口 / 你答过不追猎"
    return True, ("六层持祭日之契(结局Ⅳ): 行动力用到 0 时的追猎就是熄日 → 不留步数走去熄日节点, 本层行动力全花在节点上"
                  "(VOD-FD-F6HUNT-01, 用户 11-15「Yes, F6 hunt = 熄日」)")


# VOD-MJ-BTN-01 / Q-MJ-01 (丶明久 BV1uK4u6LEL1 1:45:59–1:58:12: 五层 结构性原理 → 余径岛诡意行商 (藏 86→109) → AP1 大红按钮
# 「这个按钮是做什么用的?」 `006648000` → 灰坑 → 祭日之契 `006856000` → AP0 「无路可逃」 `006869000` → 追猎 = 险路恶敌·痛苦将息
# `006871000` (the F5 boss itself) → 六层; E某人QAQ BV1FdWz6rEMd 2:58:04–3:06:23 the same; user 2026-11-16 「Yes, F5 too」):
# on floor 5 (ending IV) while holding 谒日之祈 — or already 祭日之契 — the plan spends the AP to exactly 0 with the 大红按钮
# as the LAST AP (last_only) and no steps to the boss node (boss exits dropped): the AP-0 hunt is 痛苦将息.  The saved steps
# go to the floor's other nodes (one more shop).  No button reachable on the map and no 祭日之契 yet → the old exit plan.
# A second exception to GR_HUNT_F3_ONLY_ON next to WIN_FD_F6HUNT_ON (F6 = 熄日); F2 / F4 voluntary hunts stay off.  The life
# floor stays: life + shield must stay above the hunt's expected cost (LIFE_ZERO_GUARD as everywhere).
MJ_F5_HUNT_ON = True
MJ_F5HUNT_FLOOR = 5
MJ_F5HUNT_VALUE = 40.0
MJ_F5HUNT_CITES = ["VOD-MJ-BTN-01", "Q-MJ-01", "user 2026-11-16 「Yes, F5 too」", "丶明久 BV1uK4u6LEL1 1:50:48–1:54:29",
                   "E某人QAQ BV1FdWz6rEMd 2:58:04"]


def mj_f5hunt_gate(floor: Optional[int], ctx: T.Ctx, vars: Optional[dict]) -> tuple[bool, str]:
    """VOD-MJ-BTN-01 / Q-MJ-01 gates that need no map (the button itself is checked in _apply_hunt_pref)."""
    v = vars or {}
    st = ctx.state
    if not MJ_F5_HUNT_ON or floor != MJ_F5HUNT_FLOOR or squad_profile(ctx) == CIV:
        return False, ""                               # 文明开化 keeps 金乌's own hunt floors
    if v.get("target_ending", getattr(st, "target_ending", None)) != "IV":
        return False, "不是结局Ⅳ"
    pact = pe.holds(st, SUN_PACT_RELIC) or bool(st.flags.get("sun_pact_done"))
    if not (pe.holds(st, "谒日之祈") or pact):
        return False, "没有谒日之祈 / 祭日之契"
    if st.flags.get(f"hunt_fallback_f{floor}") or st.flags.get(f"hunt_ack_f{floor}") is False:
        return False, "本层已改走出口 / 你答过不追猎"
    life = st.life if isinstance(st.life, int) and not isinstance(st.life, bool) and not st.life_stale else None
    if life is None:
        return False, "生命未知"
    sh = int(getattr(st, "shield", None) or 0)
    cost = int(NA_HUNT_LIFE_COST.get(int(floor), NA_HUNT_LIFE_DEFAULT))
    if life + sh - cost <= 0:
        return False, f"生命 {life}+护盾 {sh}: 追猎预计 −{cost} 会到 0（LIFE_ZERO_GUARD）"
    return True, ("五层持谒日之祈(结局Ⅳ): 最后 1 行动力按大红按钮 → 灰坑 → 祭日之契 → 行动力 0 的追猎就是痛苦将息(五层 boss), "
                  "不留步数走去 boss, 省下的步数多进一家店(VOD-MJ-BTN-01, 用户 11-16「Yes, F5 too」)")


# Q-MJ2-01 / VOD-MJ2-CAVE-F4 (丶明久 BV1wFxs66EYs 48:42 `002912000` → `002922000`: 四层 AP1 next to the 误入奇境 → 溯源 交 报废轮子
# → 未萌生的摇篮 (紧急 诞生礼 + 紧急 种植园惊魂 + 洞尾诡意行商, 藏 14→25) → AP0 「你耗尽了所有行动力，它们追上了你」 → 追猎 晶矿惊蝗
# 完美 `003555000`; the pilot flew out with the protected 结构性原理 to the 险路小径; user 2026-11-17 「Yes, allow on F4」): on
# floor 4 with exactly the LAST AP (1) and a reachable unvisited 误入奇境, the plan spends that AP into the 误入奇境 (exits
# dropped, the 误入奇境 is the only allowed last leg) and accepts the AP-0 hunt.  结构性原理 is never used for that leg (it
# is kept for the F5 余径岛) and the 溯源 offering rules are unchanged (never_discard parts never go).  A fourth exception to
# GR_HUNT_F3_ONLY_ON next to F3 (NR_HUNT01), F5 (MJ_F5_HUNT_ON) and F6 (WIN_FD_F6HUNT_ON).  Gates: switch, floor 4, ending IV
# (the spec scope), not 文明开化 (金乌's own hunt floors), AP known == 1, an offerable move part held (not never_discard;
# else nothing to give at 溯源), no hunt_fallback_f4 / hunt_ack_f4 False, life + shield above the hunt's expected cost
# (LIFE_ZERO_GUARD).  No reachable 误入奇境 → the old exit plan.
MJ2_F4_PORTAL_HUNT_ON = True
MJ2_F4PORTAL_FLOOR = 4
MJ2_F4PORTAL_VALUE = 60.0
MJ2_F4PORTAL_KEEP = ("结构性原理",)
MJ2_F4PORTAL_CITES = ["Q-MJ2-01", "VOD-MJ2-CAVE-F4", "user 2026-11-17 「Yes, allow on F4」", "丶明久 BV1wFxs66EYs 48:42",
                      "丶明久 BV1wFxs66EYs 59:47"]


def mj2_f4portal_gate(floor: Optional[int], ctx: T.Ctx, vars: Optional[dict]) -> tuple[bool, str]:
    """Q-MJ2-01 gates that need no map (the 误入奇境 itself is checked in _apply_hunt_pref)."""
    v = vars or {}
    st = ctx.state
    if not MJ2_F4_PORTAL_HUNT_ON or floor != MJ2_F4PORTAL_FLOOR or squad_profile(ctx) == CIV:
        return False, ""
    if v.get("target_ending", getattr(st, "target_ending", None)) != "IV":
        return False, "不是结局Ⅳ"
    ap = v.get("ap") if isinstance(v.get("ap"), int) and not isinstance(v.get("ap"), bool) else st.ap
    if not isinstance(ap, int) or isinstance(ap, bool) or ap != 1:
        return False, f"行动力 {ap} 不是最后 1 点"
    if st.flags.get(f"hunt_fallback_f{floor}") or st.flags.get(f"hunt_ack_f{floor}") is False:
        return False, "本层已改走出口 / 你答过不追猎"
    never = {pe.norm(n) for n in (pe.pd_get(ctx.pd, "never_discard", []) or [])}
    offer = [p.name for p in st.parts or [] if canon_item(p.name) in T.MOVE_ITEMS and pe.norm(canon_item(p.name)) not in never
             and (p.uses_left is None or p.uses_left > 0)]
    if not offer:
        return False, "没有能交给溯源的加工品(永不丢弃的不交)"
    life = st.life if isinstance(st.life, int) and not isinstance(st.life, bool) and not st.life_stale else None
    if life is None:
        return False, "生命未知"
    sh = int(getattr(st, "shield", None) or 0)
    cost = int(NA_HUNT_LIFE_COST.get(int(floor), NA_HUNT_LIFE_DEFAULT))
    if life + sh - cost <= 0:
        return False, f"生命 {life}+护盾 {sh}: 追猎预计 −{cost} 会到 0（LIFE_ZERO_GUARD）"
    return True, (f"四层最后 1 行动力: 进误入奇境(溯源交 {offer[0]} 这类件, 不用结构性原理), 出来行动力 0 接受追猎"
                  f"(Q-MJ2-01 丶明久 四层奇境 → 晶矿惊蝗, 用户 11-17「Yes, allow on F4」)")


def nr_hunt01_cells(g: FloorGraph, values: dict, forbidden, remnant) -> list:
    """VOD-NR-HUNT-01: unvisited, allowed 紧急 / 余径 battles still worth something (value > 0 after the life vetoes)."""
    out = []
    for c, gn in g.nodes.items():
        if gn.visited or c in forbidden or c == g.player or (values.get(c) or 0) <= 0:
            continue
        if gn.kind == K.EMERGENCY or (c in remnant and gn.kind in NR_HUNT01_REMNANT_KINDS):
            out.append(c)
    return sorted(out)


def _model_reviews_hunt(ctx):
    return bool(getattr(ctx, "llm_active", False)
                and (getattr(ctx, "llm_session", None) or {}).get("mode") in ("agent", "local", "responses"))


def hunt_pref(floor: Optional[int], ctx: T.Ctx, vars: dict, *, extra_nodes: Optional[int] = None) -> HuntPref:
    """CC-03: hunt_policy.<floor>.prefer (or prefer_if) on a floor where the hunt is allowed → plan to be hunted with
    the last AP spent in a fight.  Gates, all from the merged profile data: ask_user_if (answered with
    flags.hunt_ack_f<floor>=true/false), hunt_preferred_floors, lineup_gate (AU-32), legs_guard (CIV-12 方案③: no
    move item → 险路尽头), final_check (CIV-11: no 6★ → 险路尽头), floor-3 R-F-23 boss gate, require_before_hunt
    (CIV-26: 谒日之祈 first)."""
    hp = pe.pd_get(ctx.pd, f"hunt_policy.{floor}", None)
    out = HuntPref()
    nr_ok, nr_why = nr_hunt01_gate(floor, ctx, vars)
    if nr_ok:                                          # VOD-NR-HUNT-01 (user 「Yes, do it on F3」): before hunt_policy
        return HuntPref(allowed=True, preferred=True, value=NR_HUNT01_VALUE, ap_low_off=True, nr_hunt01=True,
                        why=[nr_why])
    f6_ok, f6_why = fd_f6hunt_gate(floor, ctx, vars)
    if f6_ok:                                          # VOD-FD-F6HUNT-01 (user 「Yes, F6 hunt = 熄日」): before hunt_policy
        return HuntPref(allowed=True, preferred=True, value=FD_F6HUNT_VALUE, ap_low_off=True, fd_f6hunt=True,
                        why=[f6_why])
    f5_ok, f5_why = mj_f5hunt_gate(floor, ctx, vars)
    if f5_ok:                                          # VOD-MJ-BTN-01 (user 「Yes, F5 too」, Q-MJ-01): before hunt_policy
        return HuntPref(allowed=True, preferred=True, value=MJ_F5HUNT_VALUE, ap_low_off=True, mj_f5hunt=True,
                        why=[f5_why])
    f4_ok, f4_why = mj2_f4portal_gate(floor, ctx, vars)
    if f4_ok:                                          # Q-MJ2-01 (user 「Yes, allow on F4」): before hunt_policy
        return HuntPref(allowed=True, preferred=True, value=MJ2_F4PORTAL_VALUE, ap_low_off=True, mj2_f4portal=True,
                        why=[f4_why])
    if floor is None or not isinstance(hp, dict):
        return out
    v = dict(vars)
    v.setdefault("boss", ctx.state.flags.get(f"boss_f{floor}"))
    if extra_nodes is not None:
        v["hunt_extra_nodes"] = extra_nodes
    allowed, awhy = hunt_allowed(floor, ctx, v)
    out.why.append(awhy)
    trade = hunt_tradeoff(ctx, floor, v.get("boss"))
    if trade:
        out.why.append(trade)                          # hunt_policy.<n>.costs / rewards (04§5 引言, §5.1)
    ack = ctx.state.flags.get(f"hunt_ack_f{floor}")
    ask = _expr(hp.get("ask_user_if"))
    if isinstance(ack, bool):
        # route_nodes 复核: the answer to an ask (霜晶树 / ask_user_if …) never lifts a hard "never" row of this floor
        # (life_never_if 生命≤5, never_if 光荣远征没谒日之祈 / 结局Ⅲ 持白模鸟) — those are checked again here
        hard = _hunt_never(floor, ctx, v)
        allowed = ack and not hard and (allowed or hp.get("allow") not in (False, None))
        out.why.append(f"用户 flags.hunt_ack_f{floor}={ack}" + (f"; 但 {hard} → 不追" if ack and hard else ""))
    elif allowed and ask:
        a_val, _ = pe.cond(ask, ctx, v)
        if a_val:
            out.ask = ask
            # The route ballot compares both outcomes. This doesn't set an
            # acknowledgement or override the formation and ending checks.
            allowed = _model_reviews_hunt(ctx)
            out.why.append(f"{ask} → " + ("交给模型比较路线" if allowed else "先问用户"))
    fg = hp.get("frost_guard")
    if allowed and not isinstance(ack, bool) and isinstance(fg, dict) and fg.get("if"):
        # route_nodes chunk 4 (黑白的星子 cv51804141 核心结论 7): 追猎 / 非完美作战会碎掉霜晶树 → 先卖或不追, 问用户一次
        f_val, _ = pe.cond(fg["if"], ctx, v)
        if f_val:
            out.ask = str(fg.get("ask") or fg["if"])
            allowed = False
            out.why.append(f"{fg['if']} → {out.ask}")
    out.allowed = bool(allowed)
    if not out.allowed:
        return out
    prefer = hp.get("prefer") is True
    if not prefer and hp.get("prefer_if"):
        pv, _ = pe.cond(_expr(hp["prefer_if"]), ctx, v)
        prefer = bool(pv)
    if not prefer:
        return out

    def no(why: str, block: bool = True) -> HuntPref:
        """block: the profile's gate failed → no hunt at all on this floor (the exits win: CIV-11/12/27)."""
        out.why.append(why)
        if block:
            out.allowed = False
        return out
    floors = v.get("hunt_preferred_floors")
    if isinstance(floors, (list, tuple)) and floor not in floors:
        return no(f"hunt_preferred_floors 不含第{floor}层", block=False)
    if ctx.state.flags.get(f"hunt_fallback_f{floor}"):
        # IT3-7: decide_map found no hunt route on this floor earlier and switched to the ordinary exit route
        return no(f"第{floor}层的追猎路线排不出来(谒日之祈 + 行动力正好用到 0), 本层改走出口", block=False)
    if hp.get("lineup_gate"):
        lv, miss = pe.cond(_expr(hp["lineup_gate"]), ctx, v)
        if not lv:
            if lv is False and str(hp.get("lineup_gate_else") or "").startswith("ask_user"):
                # 2026-11-11 wiring AU-32 lineup_gate_else: a failed lineup gate asks the user once
                # (flags.hunt_ack_f<n>); true = hunt anyway, false / no answer = no hunt
                if ack is True:
                    out.why.append(f"阵容门槛 {hp['lineup_gate']} 不成立，但用户确认仍追猎")
                elif ack is None:
                    out.ask = str(hp["lineup_gate"])
                    out.why.append(f"阵容门槛 {hp['lineup_gate']} 不成立 → 先问用户（AU-32）")
                    return no("等用户回答追猎阵容门槛")
                else:
                    return no(f"阵容门槛 {hp['lineup_gate']} 不成立（用户答不追）")
            else:
                return no(f"阵容门槛 {hp['lineup_gate']} " + ("不成立" if lv is False else f"未知(缺{miss})"))
    alt = _expr(hp.get("lineup_gate_alt"))
    if alt and not isinstance(ack, bool):
        # 自在道爷 P52 (blackflow_stages L371): 痛苦将息 also needs attack speed + a blocker + ≥5 high-ground damage
        # dealers.  The main gate passed but this one is known False → ask the user once (flags.hunt_ack_f<n>) before
        # planning the preferred hunt; unknown → note only.  A non-preferred fallback hunt is unaffected.
        av, amiss = pe.cond(alt, ctx, v)
        if av is False:
            out.ask = alt
            out.why.append(f"追猎阵容门槛 {alt} 不成立(道爷 P52) → 先问用户")
            return no("等用户回答追猎阵容门槛")
        if av is None:
            out.why.append(f"追猎阵容门槛 {alt} 未知(缺{amiss})")
    if floor == 1 and "legs_guard" in hp and not (v.get("move_item_uses") or 0):
        return no("没有移动件(腿) → 方案③: 进险路尽头出层拿 1 件加工品(CIV-12)")
    if hp.get("final_check"):
        fv, miss = pe.cond(_expr(hp["final_check"]), ctx, v)
        if not fv:
            return no("最后一火前的阵容检查不成立(没有精一六星) → 走险路尽头出层(CIV-11)")
    if floor == 3:
        ok, why = boss_gate(ctx, v)
        if not ok:
            return no(why)
    want, pwhy = prayer_wanted(ctx, v)
    if not want and floor == 1:
        xh_ok, xh_why = xh005_floor1_sun_pact(ctx, v)      # VOD-JW-XH-005 (same thresholds; data may differ)
        if xh_ok:
            want, pwhy = True, xh_why
    if hp.get("require_before_hunt"):
        rv, _ = pe.cond(_expr(hp["require_before_hunt"]), ctx, v)
        if not rv:
            if not want:
                return no(f"追猎前要先拿谒日之祈({hp['require_before_hunt']}), 但现在拿不了: {pwhy}")
            out.prayer_required = True
    out.prayer = want
    if want:
        out.why.append(f"先进险路尽头拿谒日之祈({pwhy}), 拿完退出事件继续追猎(CC-05)")
    out.preferred = True
    out.value = float(hp.get("hunt_value", HUNT_VALUE_DEFAULT) or HUNT_VALUE_DEFAULT)
    # R-F-11 「行动力 ≤2 只走向出口」 means nothing when the floor ends in a hunt: off unless the profile keeps it
    out.ap_low_off = hp.get("disable_ap_low_only_to_exit") is not False
    out.why.append(f"本层偏好追猎(hunt_value {out.value:g})")
    return out


# ----------------------------------------------------------------------------------------------------------
# floor-3 boss gate (R-F-23)
# ----------------------------------------------------------------------------------------------------------
def boss_team_size(ctx: T.Ctx) -> Optional[int]:
    """Operators that can stand in the floor-3 boss fight: the squad incl. 应急雇佣 (hired), minus those away on
    先行一步.  None while the squad is not read."""
    sq = [o for o in ctx.state.squad or [] if not getattr(o, "away", False)]
    return len(sq) if sq else None


def boss_team_note(ctx: T.Ctx) -> str:
    """thresholds.floor3_boss_min_team (endings_squads.md 结局Ⅰ「三层进 boss 前 6 人以上，可以用应急助力雇推荐六星」;
    fighter_live/LESSONS L18 / L27: 4–5 人 N9 两次输 boss).  Report only (never a gate: the user decides, recruit
    order unchanged).  '' = fine / unknown."""
    need = int(pe.pd_get(ctx.pd, "thresholds.floor3_boss_min_team", FLOOR3_BOSS_MIN_TEAM) or FLOOR3_BOSS_MIN_TEAM)
    n = boss_team_size(ctx)
    if n is None or n >= need:
        return ""
    return (f"三层 boss 前只有 {n} 人（建议 ≥{need} 人，含应急临时；4–5 人 N9 输过两次 boss，LESSONS L18/L27）："
            f"本层可走应急助力雇推荐六星，是否照常进 boss 由你决定")


def boss_gate(ctx: T.Ctx, vars: Optional[dict] = None) -> tuple[bool, str]:
    v = vars or map_vars(ctx)
    life = pe.life_for_rules(ctx.state)
    min_life = SF.life_floor(ctx, "thresholds.floor3_boss_min_life", 8)      # never below 8 (R-F-23)
    if pe.USER_LIFE_ALL_OFF_ON:
        # GR-LIFE-ALL (user 2026-11-15 「All off」): R-F-23 keeps the E2 carry; its life part → a known life ≥1
        # (unknown / stale still reads 0 = blocked, LIFE_ZERO_GUARD)
        min_life = 1
    from bfpilot import policy_ops
    if policy_ops.boss_power_gap(ctx, dict(v, floor=3)):
        return False, "三层 boss 前需要精二主C(R-F-23), 现在没有"
    if life < min_life:
        return False, f"三层 boss 前生命要 ≥{min_life} 且已知(现在 {ctx.state.life}, 过期={ctx.state.life_stale})"
    return True, f"精二主C 且生命 ≥{min_life}"


# ----------------------------------------------------------------------------------------------------------
# move-mode flow (H-09)
# ----------------------------------------------------------------------------------------------------------
def _row(panel: MovePanel, want: str):
    """The panel row for `want`; with duplicate rows (two 标准引擎, rogue8 0155/0177) the (装载中) one wins."""
    w = pe.norm(canon_item(want))
    rows = [o for o in panel.options if pe.norm(canon_item(o.name)) == w]
    for o in rows:
        if o.loaded:
            return o
    if canon_item(want) in T.MOVE_ITEMS:
        from . import appraisal
        for o in rows:
            if appraisal.panel_uses(o) is not None:
                return o
    return rows[0] if rows else None


def loaded_rows(panel: MovePanel) -> list:
    return [o for o in panel.options if o.loaded]


def panel_conflict(panel: MovePanel, hud: Optional[T.Hud] = None) -> Optional[str]:
    """Panel-internal check only.  TEST_REPORT §6.2 decision (v0.2): while the move panel is open the top-right HUD
    text is NOT the loaded item (rogue8 0113/0123/0155/0178/0200/0241/0268: e.g. 0123 HUD 「剩余3次: …任意节点」 vs the
    panel's 标准引擎(装载中) 剩余2次; 0241 HUD 「剩余1次: …周围12格」 vs 徒步跋涉(装载中)), so the HUD is ignored and the
    single (装载中) row is the authority.  `hud` is accepted for compatibility and ignored."""
    loaded = loaded_rows(panel)
    if len(loaded) > 1:
        return "面板上有多行(装载中): " + ", ".join(o.name for o in loaded)
    return None


def _hud_disagrees(hud: Optional[T.Hud], walk: bool, data: dict) -> Optional[str]:
    """After closing the panel at 40,420: does the HUD contradict the (装载中) row the panel showed?"""
    mode = hud.move_mode if hud is not None else None
    if mode is None:
        return "关了面板但右上没显示移动方式"
    if walk and mode != "walk":
        return f"面板是徒步跋涉(装载中), 右上却显示 {mode}"
    if not walk and mode != "item":
        return f"面板是「{data.get('loaded_name')}」(装载中), 右上却显示 {mode}"
    if not walk and hud.loaded_uses is not None and data.get("loaded_uses") is not None \
            and hud.loaded_uses != data["loaded_uses"]:
        return f"右上剩余{hud.loaded_uses}次 vs 面板剩余{data['loaded_uses']}次"
    if not walk and hud.loaded_effect and data.get("loaded_effect"):
        # H-09 「关完再截图确认装载状态」: the closed-panel HUD names the loaded item's effect; it must be the
        # effect of the row the panel showed as (装载中) (review fix 2026-11-10: only item/walk + uses were checked)
        a = pe.norm(hud.loaded_effect)[:12]
        b = pe.norm(str(data["loaded_effect"]))[:12]
        if a and b and not (a.startswith(b[:len(a)]) or b.startswith(a[:len(b)])):
            return (f"关面板后右上的装载效果「{hud.loaded_effect[:24]}」不是「{data.get('loaded_name')}」的"
                    f"「{str(data['loaded_effect'])[:24]}」")
    return None


BAGUA_MIN_EV = 25.0          # [推断] a 小八界 gamble is worth it when the average landing is worth ≥ one ordinary node
BAGUA_FIGHT_KINDS = {K.BATTLE, K.EMERGENCY, K.SETTLEMENT, K.NARROW, K.UNKNOWN_OMINOUS, K.BOSS, K.BOSS_UNSEEN}


BAGUA_HX_KEY = "route_hints.bagua_blueprint_risk"


def bagua_blueprint_risk(g: FloorGraph, landing: list, unseen: list, ctx: T.Ctx, floor: Optional[int]) -> str:
    """VOD-HX-XBJ-01 (幻术杯 青岛萌香 BV1aqWa66EUV 33:39: 小八界落到制图桌 → 《大静谧》, 结局Ⅱ蓝图没了; 解说 34:07 「这里真不该用
    小八界」, 47:18 「小八界把蓝图害得没了」): on the 制图桌 floors (data floors, 3–5) no 小八界 while a landing may be a
    制图桌 — a known unvisited 制图桌 among the landings, or unlit 未知的诡秘 landings (any of them can be one).  Once the
    floor's 诡秘 are lit and none is a 制图桌 the old rule applies.  '' = no risk."""
    cfg = pe.pd_get(ctx.pd, BAGUA_HX_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False or floor is None:
        return ""
    if int(floor) not in {int(x) for x in cfg.get("floors") or [3, 4, 5]}:
        return ""
    if ctx.state.flags.get(f"drafting_table_done_f{floor}"):       # user / pilot: this floor's 制图桌 is done
        return ""
    name = str(cfg.get("node_name") or "制图桌")
    known = [c for c in landing if name in _node_text(g.nodes[c])]
    if known:
        return f"小八界可能落到 {name} {known[0]} (会被迫拿走蓝图; VOD-HX-XBJ-01 幻术杯 33:39 / 47:18) → 不用"
    if unseen and cfg.get("unlit_secret_is_risk", True):
        return (f"小八界的落点里有 {len(unseen)} 个没点亮的诡秘, 第{floor}层可能是{name} (蓝图会被吃掉; VOD-HX-XBJ-01 "
                f"幻术杯 33:39 / 47:18) → 不用")
    return ""


GR_EIGHT_LAST_AP_ON = True      # 2026-11-15 GUIDE-RECHECK GR-EIGHT-LAST-AP (Q-RN-14 「Last AP only」)


def bagua_last_ap_ok(plan: Any, vars: dict) -> bool:
    """GR-EIGHT-LAST-AP (user 2026-11-15 「Last AP only」 for Q-RN-14): the held 小八界 (random teleport) is considered only
    once the planned route is done — no valued visit leg left (the caller's `weak`) — AND either nothing is planned at
    all (no legs) or only the last AP is left (AP ≤1).  With ≥2 AP and an exit leg still in the plan, the exit leg is
    walked as planned (it is never replaced; 0 AP at the boss and the exit rules come first).  Buying is unchanged."""
    if not GR_EIGHT_LAST_AP_ON:
        return True
    if plan is None or plan.end == "none" or not plan.legs:
        return True
    ap = vars.get("ap")
    return isinstance(ap, int) and not isinstance(ap, bool) and ap <= 1


def bagua_eval(g: FloorGraph, req: Any, ctx: T.Ctx, floor: Optional[int], vars: dict) -> dict:
    """_triage G6: should the random 小八界 (0 AP, lands on a random NON-battle node, unlit 未知的诡秘 first, cannot be
    carried to the next floor) be used now?  {ok, ev, n, why}.  Rules (playbook R2 #78, items.小八界, MB2-188,
    MR3-mb_long-015 「最坏落点也能接受」): not on floor 3 before the boss, not with 4–5 AP, not on the Ⅳ line before
    谒日之祈 on floors 1–2; landings = the unvisited unknown 诡秘 if any, else every unvisited non-battle node; every
    landing must still reach an exit on foot with the AP left (it is free); average landing value ≥ BAGUA_MIN_EV."""
    st = ctx.state
    out = {"ok": False, "ev": 0.0, "n": 0, "why": ""}
    if not pe.holds(st, "小八界"):
        return out
    ap = vars.get("ap")
    if ap is None or ap in (4, 5) or floor == 3:
        out["why"] = "行动力 4–5 或三层 boss 前不用小八界"
        return out
    if vars.get("target_ending") == "IV" and (floor or 0) <= 2 and not pe.holds(st, "谒日之祈"):
        out["why"] = "Ⅳ线一二层还没拿谒日之祈"
        return out
    unseen = [c for c, gn in g.nodes.items() if gn.kind == K.UNKNOWN_SECRET and not gn.visited and c != g.player]
    landing = unseen or [c for c, gn in g.nodes.items() if not gn.visited and c != g.player
                         and gn.kind not in BAGUA_FIGHT_KINDS and gn.kind not in (K.UNSEEN, K.EMPTY, K.PLAYER)]
    if not landing:
        return out
    bp = bagua_blueprint_risk(g, landing, unseen, ctx, floor)
    if bp:
        out["why"] = bp
        return out
    values = dict(getattr(req, "values", {}) or {})
    exits = {c for c, gn in g.nodes.items() if gn.kind in EXIT_KINDS}

    def steps_to_exit(src) -> Optional[int]:
        seen, frontier, d = {src}, [src], 0
        while frontier:
            if any(c in exits for c in frontier):
                return d
            d += 1
            nxt = []
            for c in frontier:
                for nb in g.adj.get(c, ()):
                    if nb not in seen and nb in g.nodes and g.nodes[nb].kind not in BAGUA_FIGHT_KINDS - {K.BOSS}:
                        seen.add(nb)
                        nxt.append(nb)
            frontier = nxt
        return None

    unsafe = [c for c in landing if g.nodes[c].kind not in EXIT_KINDS
              and (steps_to_exit(c) is None or steps_to_exit(c) > ap)]
    if unsafe:
        out["why"] = f"有 {len(unsafe)} 个落点走不到出口(最坏落点不能接受)"
        return out
    ev = sum(values.get(c, 0.0) for c in landing) / len(landing)
    out.update({"ev": ev, "n": len(landing),
                "why": f"{len(landing)} 个落点{'(未点亮诡秘)' if unseen else ''}平均价值 {ev:.0f}，最坏落点也能走到出口"})
    out["ok"] = ev >= BAGUA_MIN_EV
    if not out["ok"]:
        out["why"] += f"，低于 {BAGUA_MIN_EV:g}"
    return out


def start_move_mode(page: Page, want: str, reason: str, cites: list[str], memo: Optional[dict] = None) -> Decision:
    return _merge(act(fixed_action(page, ActKind.OPEN_MOVE_PANEL), reason, cites + ["H-09"],
                      pending=Pending("move_mode", target=want, data={"want": want, "stage": "open", "scrolls": 0,
                                                                      "opens": 1}, ttl=8)), memo or {})


def _movers_scanned(page: Page, ctx: T.Ctx, panel: MovePanel, data: dict) -> bool:
    """Prove coverage from the just-read box and actual remaining-use labels in this scan."""
    from .parse import OVERLOAD_PART_NAMES
    st, hud = ctx.state, page.hud
    parts = st.parts or []
    stamp = data.get("scan_box_step")
    if (not stamp or not hud or hud.floor != st.floor or hud.box_count != len(parts)
            or st.flags.get("parts_partial") or st.flags.get("inv_unsure")
            or any(p.seen_step != stamp or canon_item(p.name) not in OVERLOAD_PART_NAMES for p in parts)):
        return False
    expected = Counter(canon_item(p.name) for p in parts if canon_item(p.name) in T.MOVE_ITEMS)
    rows = {}
    for row in panel.options:
        name = canon_item(row.name)
        if name == WALK_ROW:
            continue
        if name not in expected:
            return False
        rows.setdefault(name, []).append(row)
    seen = dict(data.get("scan_seen") or {})
    for name, group in rows.items():
        # Two glimpses of one pack cannot count as two packs. Require every
        # copy of a name together. A later clipped row may omit its uses.
        if len(group) > expected[name]:
            return False
        if len(group) != expected[name] or any(r.uses_left is None for r in group):
            continue
        if (any(not r.xy or r.xy[1] < 185 or type(r.uses_left) is not int
                or not 0 < r.uses_left <= T.MOVE_ITEMS[name].uses for r in group)
                or len({r.xy[1] for r in group}) != len(group)):
            return False
        uses = sorted(r.uses_left for r in group)
        if name in seen and seen[name] != uses:
            data.pop("scan_box_step", None)
            return False
        seen[name] = uses
    data["scan_seen"] = seen
    if len(seen) < len(expected) and not data.get("scan_scrolls"):
        from . import box_movers
        seen = box_movers.fill_hidden(st, hud, ctx.step, stamp, rows, seen)
    return bool(expected) and all(
        name in seen and Counter(seen[name]) == Counter(p.uses_left for p in parts if canon_item(p.name) == name)
        for name in expected)


def move_mode_panel(page: Page, view: MapView, ctx: T.Ctx, pend: Pending) -> Decision:
    """Panel open with a move_mode pending.  The panel is the authority (TEST_REPORT §6.2, v0.2): the HUD is ignored
    while it is open; exactly one (装载中) row must name the planned item before the panel is closed at 40,420."""
    panel = view.move_panel
    data = dict(pend.data or {})
    want = data.get("want") or WALK_ROW
    cites = ["H-09", "R-F-59"]
    loaded = loaded_rows(panel)
    rereads = int(data.get("rereads", 0))

    def _pend(d: dict) -> Pending:
        return Pending("move_mode", target=want, data=d, ttl=8)

    if len(loaded) > 1:
        if rereads < 1:
            data["rereads"] = rereads + 1
            return act(scroll_action(page, "move_panel_up"),
                       f"面板上有{len(loaded)}行(装载中)({', '.join(o.name for o in loaded)}), 滑回顶部重读一次", cites,
                       pending=_pend(data))
        return stop(f"移动方式面板上有多行(装载中)({', '.join(o.name for o in loaded)}), 读不出现在装载的是哪件。"
                    f"请看一下面板告诉我", "panel: 2+ (装载中) rows", cites + ["H-07"], clear_pending=True)
    if data.get("scan") and not data.get("scan_done"):
        # LIVE_RUN_GAPS #77 (run 23 F2): parts read — page down through the panel (every view is absorbed into
        # st.parts by state._absorb_move_panel), then find 徒步跋涉 again and close
        ss = int(data.get("scan_scrolls", 0))
        bottom = (data.get("scan_fragment") or {}).get("layout") == "bottom"
        complete = _movers_scanned(page, ctx, panel, data)
        # Keep the initial equipped walk proof only across contiguous
        # verified list swipes, never a tap, failed gesture or session gap.
        if (not ss and len(loaded) == 1 and loaded[0].name == WALK_ROW and loaded[0].xy
                and loaded[0].xy[1] >= 185 and data.get("scan_box_step")):
            data["walk_at"] = ctx.step
        elif data.get("walk_at"):
            last = ctx.state.decisions[-1] if ctx.state.decisions else None
            gesture = (last.script or "").removeprefix("quiet; ").split(";")[0] if last else ""
            if (loaded or not last or last.step != ctx.step-1 or last.outcome != "ok"
                    or pend.created_step != last.step or data["walk_at"] != last.step
                    or gesture not in ("swipe 1060,550 1060,450", "swipe 1060,550 1060,300")):
                data.pop("walk_at", None)
            else:
                data["walk_at"] = ctx.step
        if panel.scrollable and ss < 3 and not complete and not bottom:
            data["scan_scrolls"] = ss + 1
            return act(scroll_action(page, "move_panel_down"),
                       f"读零件({ss + 1}/3): 往下翻移动方式面板, 记下所有移动件和剩余次数", cites, pending=_pend(data))
        data["scan_done"] = True
        if (complete and want == WALK_ROW and not loaded
                and ((bottom and data.get("scan_walk_verified") == ctx.step)
                     or (ss and data.get("walk_at") == ctx.step))):
            # The first page showed 徒步跋涉(装载中). Every subsequent action
            # was a verified list scroll. Still verify the closed-panel HUD.
            data.update(stage="closing", loaded_name=WALK_ROW, loaded_uses=None, loaded_effect="")
            return act(fixed_action(page, ActKind.CLOSE_PANEL),
                       "移动件逐行核对完成，首屏已装载徒步，期间仅滚动列表。关面板后再核对移动方式。",
                       cites, pending=_pend(data))
    row = _row(panel, want)
    from . import appraisal
    check_uses = getattr(ctx, "llm_active", False) and canon_item(want) in T.MOVE_ITEMS
    if check_uses and row and appraisal.panel_uses(row) is None:
        # A clipped label under the fixed header will not improve by waiting.
        # A long reverse swipe can put the same item below the bottom bar.
        if (panel.scrollable and row.xy and 140 <= row.xy[1] < 245
                and not data.get("short_reveal") and not row.loaded
                and not any(o.name == WALK_ROW for o in panel.options)):
            data["short_reveal"] = True
            return act(scroll_action(page, "move_panel_reveal"),
                       f"「{want}」次数被顶栏挡住，短滑后重新核对完整行。", cites, pending=_pend(data))
        # The effect text 可移动N次 is the design capacity, not a current reading.
        if rereads < 1:
            data["rereads"] = rereads + 1
            return wait(f"「{want}」剩余次数未核实，保留零件并重读面板。", cites, pending=_pend(data))
        if (panel.scrollable and row.xy and row.xy[1] < 250 and not data.get("uses_scroll")
                and canon_item(want) != JETPACK):
            data["uses_scroll"] = True
            return act(scroll_action(page, "move_panel_up"), f"「{want}」在面板顶部，滑回完整行核对余次。",
                       cites, pending=_pend(data))
        if row.loaded or not panel.scrollable:
            return stop(f"「{want}」本行的剩余次数没读清，未使用或删除零件。", "unverified mover",
                        cites + ["H-07"], clear_pending=True)
        row = None  # Look for a fully readable copy on another page.
    # A partial scroll leaves the walking row behind the header. Its label
    # alone doesn't tell us whether the current mode is already equipped.
    if row and row.xy and row.xy[1] < 185 and not row.loaded and panel.scrollable:
        if data.get("header_retries",0) < 2:
            data["header_retries"] = data.get("header_retries",0) + 1
            return act(scroll_action(page, "move_panel_up"),
                       "移动方式被顶部提示挡住，滑回完整行再核对。", cites, pending=_pend(data))
        return stop("移动方式仍被标题遮挡，未点击。", "move mode row clipped", cites, clear_pending=True)
    if row is None:
        sc = int(data.get("scrolls", 0))
        # Opening the list centres the equipped item, which may be below the target.
        if (panel.scrollable and check_uses and sc == 0 and not data.get("seek_from_top")
                and not any(o.name == WALK_ROW for o in panel.options)):
            data["seek_from_top"] = True
            return act(scroll_action(page, "move_panel_up"),
                       f"面板从中段打开，先回顶部核对「{want}」及余次。", cites, pending=_pend(data))
        if panel.scrollable and sc < 3:
            name = "move_panel_up" if pe.norm(want) == pe.norm(WALK_ROW) else "move_panel_down"
            data["scrolls"] = sc + 1
            return act(scroll_action(page, name), f"移动方式面板里没看到「{want}」, 滑动找", cites, pending=_pend(data))
        if check_uses:
            return stop(f"移动面板未找到已核实的「{want}」，保留零件等待复查。", "mover not visible",
                        cites + ["H-07"], clear_pending=True)
        if pe.norm(want) != pe.norm(WALK_ROW):
            # live 2026-11-11 (run 12): a used-up / discarded item stays in state.parts → drop it and re-plan
            import dataclasses as _dc
            keep = [_dc.asdict(p) for p in (ctx.state.parts or []) if canon_item(p.name) != canon_item(want)]
            return act(fixed_action(page, ActKind.CLOSE_PANEL),
                       f"移动方式面板里没有「{want}」(用完 / 丢了), 从状态里删掉, 关面板重新规划", cites,
                       clear_pending=True, memo={"parts": keep, "box_count": len(keep)})
        return stop(f"移动方式面板里找不到「{want}」", "row not found", cites + ["H-07"], clear_pending=True)
    if row.loaded:
        reverified = bool(data.get("reverify"))
        data.update(stage="closing", loaded_name=canon_item(row.name), loaded_uses=row.uses_left,
                    loaded_effect=row.effect, reverified=reverified)
        return act(fixed_action(page, ActKind.CLOSE_PANEL),
                   f"面板确认「{row.name}」(装载中){'(重新核对)' if reverified else ''}; 点 40,420 关面板(不点 900,620)",
                   cites, pending=_pend(data))
    if data.get("reverify"):
        # re-opened because the closed-panel HUD disagreed: the panel must still show the planned item (装载中)
        now = loaded[0].name if loaded else "看不到(装载中)的行"
        return stop(f"关面板后右上和面板对不上({data.get('hud_note') or '?'}), 重新打开面板: 「{want}」不是(装载中)"
                    f"(现在: {now})。请看一下移动方式面板", "reverify: planned item not loaded",
                    cites + ["H-07"], clear_pending=True)
    if data.get("stage") == "set" and not loaded:
        # just tapped the row and no row shows (装载中): re-read once (no input), then STOP
        if rereads < 1:
            data["rereads"] = rereads + 1
            return wait(f"点了「{row.name}」后面板上没有(装载中)的行, 重读一次", cites, pending=_pend(data))
        return stop(f"点了「{row.name}」后面板上一直没有(装载中)的行, 无法核对装载", "panel: no (装载中) row",
                    cites + ["H-07"], clear_pending=True)
    a = _act(page, ActKind.SET_MOVE_MODE, xy=row.xy) or Action(
        kind=ActKind.SET_MOVE_MODE, label=f"装载 {row.name}", target=row.name, xy=row.xy,
        script=f"tap {row.xy[0]},{row.xy[1]}; ready 3", guards=[pe.guard_text(row.name)], safety=Safety.OK)
    data.update(stage="set", sets=int(data.get("sets", 0)) + 1)
    if data["sets"] > 2:
        return stop(f"点了两次「{row.name}」还没显示(装载中)", "set_move_mode retry limit", cites + ["H-07"],
                    clear_pending=True)
    return act(a, f"切换移动方式到「{row.name}」", cites, pending=Pending("move_mode", target=want, data=data, ttl=8))


def move_mode_closed(page: Page, view: MapView, ctx: T.Ctx, pend: Pending) -> Optional[Decision] | dict:
    """Panel closed with a move_mode pending: verify the HUD (returns a memo dict when verified)."""
    """Panel closed with a move_mode pending: verify the HUD (returns a memo dict when verified).

    v0.2 (TEST_REPORT §6.2): a HUD that disagrees with the (装载中) row is not an immediate STOP.  A missing HUD mode
    (the 「已切换移动方式」 banner covers it: rogue8 0114/0179/0201) gets one re-read; then the panel is re-opened ONCE
    (`reverify`).  If the panel still shows the planned item (装载中), the move proceeds and the HUD lag is logged
    (flags.hud_lag); otherwise move_mode_panel STOPs."""
    data = dict(pend.data or {})
    want = data.get("want") or WALK_ROW
    cites = ["H-09"]
    stage = data.get("stage")
    if stage == "closing":
        hud = page.hud
        walk = pe.norm(want) == pe.norm(WALK_ROW)
        verified = {"loaded_item": None if walk else canon_item(data.get("loaded_name") or want),
                    "loaded_verified": True, "move_mode": "walk" if walk else "item"}
        verified["flags._loaded_mover"] = None if walk else dict(
            name=verified["loaded_item"], uses=data.get("loaded_uses"), step=ctx.step)
        bad = _hud_disagrees(hud, walk, data)
        if bad is None:
            verified["flags.hud_lag"] = None
            return verified
        if data.get("reverified"):
            # the re-opened panel showed the planned item (装载中) again: trust the panel, log the HUD lag
            verified["flags.hud_lag"] = WALK_ROW if walk else verified["loaded_item"]
            verified["flags.hud_lag_note"] = f"HUD lag: {bad}; 面板两次都显示「{data.get('loaded_name') or want}」(装载中)"
            return verified
        mode = hud.move_mode if hud is not None else None
        if mode is None and not data.get("hud_waited"):
            data["hud_waited"] = 1
            return wait(f"{bad}(可能是「已切换移动方式」提示挡住), 重读一次", cites,
                        pending=Pending("move_mode", target=want, data=data, ttl=8))
        # opens stays as is: the re-verification open itself may be retried once by the branch below
        data.update(stage="open", reverify=1, hud_note=bad, opens=int(data.get("opens", 1)), rereads=0, scrolls=0)
        return act(fixed_action(page, ActKind.OPEN_MOVE_PANEL),
                   f"关面板后右上和面板对不上({bad}): 重新打开面板核对一次「{want}」(H-09)", cites,
                   pending=Pending("move_mode", target=want, data=data, ttl=8))
    opens = int(data.get("opens", 1))
    if opens >= 2:
        return stop("移动方式面板打不开/自己关了", "move panel did not stay open", cites + ["H-07"], clear_pending=True)
    # live 2026-11-12 run 20 step 25/26: the panel was still animating in when the page was read → a second tap on
    # 1235,162 landed on 「直接耗尽剩余行动力」 (H-03 popup, cancelled).  Wait and re-read once before any re-tap.
    if not data.get("open_waited"):
        data["open_waited"] = 1
        return wait("刚点了打开移动方式面板, 面板可能还在弹出: 等一下再看(不连点 1235,162, H-03)", cites,
                    pending=Pending("move_mode", target=want, data=data, ttl=8))
    data.update(stage="open", opens=opens + 1, open_waited=0)
    return act(fixed_action(page, ActKind.OPEN_MOVE_PANEL), f"重新打开移动方式面板核对「{want}」", cites,
               pending=Pending("move_mode", target=want, data=data, ttl=8))


def item_verified(ctx: T.Ctx, item: str, hud: Optional[T.Hud]) -> bool:
    st = ctx.state
    if st.loaded_verified_step is None or pe.norm(canon_item(st.loaded_item or "")) != pe.norm(canon_item(item)):
        return False
    if hud is not None and hud.move_mode == "walk" \
            and pe.norm(str(st.flags.get("hud_lag") or "")) != pe.norm(canon_item(item)):
        return False                   # (a HUD lag the re-opened panel already overruled is not a reason)
    for rec in reversed(st.decisions):
        if rec.step <= st.loaded_verified_step:
            break
        if rec.script and "加工品前往" in rec.script and rec.outcome in ("ok", "acted"):
            return False
    return True


# ----------------------------------------------------------------------------------------------------------
# hop flow
# ----------------------------------------------------------------------------------------------------------
_KIND_TEXTS = {K.BATTLE: ("作战",), K.EMERGENCY: ("作战", "紧急"), K.BOSS: ("作战", "险路恶敌", "boss", "BOSS"),
               K.SETTLEMENT: ("据点", "作战"), K.STRANGE_SHOP: ("商店", "行商"), K.SECRET_SHOP: ("商店", "行商"),
               K.ENCOUNTER: ("事件",), K.PASSAGE: ("传送", "密道")}


_FIGHT_PANEL_WORDS = ("作战", "据点", "险路恶敌", "紧急")
# targets that are never a fight: a panel that says 作战 / 据点 / 险路恶敌 means the tap hit another node
_NON_FIGHT_TARGETS = {K.EMPTY, K.CLEARING, K.LOOKOUT, K.UNKNOWN_SECRET, K.ENCOUNTER, K.WISH, K.LOSS_GAIN,
                      K.FORWARD_STEP, K.WONDERLAND, K.SAFE_CORNER, K.EMERGENCY_AID, K.STRANGE_SHOP, K.SECRET_SHOP,
                      K.PASSAGE, K.FATE, K.DEAD_END, K.PATH_EXIT}


def selected_matches(sel: T.SelectedNode, data: dict) -> tuple[bool, str]:
    label = data.get("label") or ""
    kind = NodeKind(data["kind"]) if data.get("kind") in {k.value for k in NodeKind} else None
    txt = pe.norm(sel.kind_text + sel.name)
    if (sel.kind_text.strip(" “ ”「」\"") == "居民" and sel.name and
            re.search(r"清除[“「\"]?居民[”」\"]?据点后[，,]?流窜", pe.norm(sel.desc or ""))):
        return kind == K.SETTLEMENT, "节点说明确认是居民据点"
    occ = re.search(r"居民.{0,2}占领了(\S+?)节点", sel.desc or "")
    if occ and (pe.norm(occ.group(1)) in pe.norm(label) or (kind is not None and pe.norm(occ.group(1)) in pe.norm(kind.value))):
        # run 25 F5 (2026-11-13): a roaming 居民 stood on the target 未知的诡秘 → the panel is 「作战·进退趋同 — “居民”占领了
        # 未知的诡秘节点，战胜后此节点将变为林间空地」: same node, now a resident fight (handed to the user as usual)
        return True, f"居民占领了目标节点「{occ.group(1)}」→ 先打流窜居民「{sel.name}」"
    if kind in _NON_FIGHT_TARGETS and any(w in pe.norm(sel.kind_text) for w in _FIGHT_PANEL_WORDS):
        # review fix 2026-11-10: a computed / stale tap that selected a neighbouring fight must not be confirmed
        # just because the target is an 'empty / unknown' cell (that branch below checks nothing but the cost)
        return False, f"目标是「{label or kind.value}」(不是作战), 面板却是「{sel.kind_text}·{sel.name}」"
    if label and pe.norm(label) and (pe.norm(label) in txt or pe.norm(sel.name) == pe.norm(label)):
        return True, "名字一致"
    if kind is not None and kind in _KIND_TEXTS and any(pe.norm(t) in txt for t in _KIND_TEXTS[kind]):
        return True, "类型一致"
    if kind in (K.EMPTY, K.CLEARING, K.LOOKOUT, K.UNKNOWN_SECRET, K.UNKNOWN_OMINOUS, K.UNREAD, None):
        return True, "空节点/未知节点: 只核对按钮和行动力[待验证]"
    return False, f"面板是「{sel.kind_text}·{sel.name}」, 目标是「{label}」"


def _panel_node_vars(sel: T.SelectedNode, data: dict, gv: dict) -> dict:
    """LRG #96: the panel's 打/跳 check uses the same per-node vars (_node_vars) as build_request's R-F-02 forbid, so the
    plan and the panel agree on a named stage."""
    try:
        kind = K(data.get("kind")) if data.get("kind") else K.BATTLE
    except ValueError:
        kind = K.BATTLE
    cell = tuple(data.get("cell")) if data.get("cell") else (0, 0)
    gn = GNode(cell=cell, kind=kind, label=data.get("label") or kind.value,
               detail=T.NodeDetail(kind_text=sel.kind_text or "", name=sel.name or ""))
    if data.get("battle_before_encounter") and data.get("mode") == "walk":
        gv["_battle_before_encounter"] = {cell}
    return _node_vars(gn, gv)


def _panel_skip_replan(sel: T.SelectedNode, data: dict, ctx: T.Ctx, page: Page, gate: tuple) -> Optional[Decision]:
    """LRG #96 (run 25 F5, 紧急作战·刺生灾害): the plan valued a fight before its stage was known (the cell had just turned
    from 未知的凶戾 into 紧急作战, no scout since); the panel names a stage the 打/跳 table skips (unknown → 跳).  The name is
    in floor memory now (state.observe reads the panel), so build_request forbids the cell (R-F-02) → close the panel
    and re-plan from it (run 25: 居民据点 → back to ★ → 报废轮子 into the boss) instead of stopping the run.  Once per
    cell and floor; when memory did not take the name the old stop stays."""
    if "R-F-02" not in (gate[1] or []) or "打/跳表结论是跳" not in (gate[0] or "") or not sel.name:
        return None
    floor = cur_floor(ctx, page)
    fm = floor_mem(ctx, floor)
    cell = data.get("cell")
    if fm is None or not cell:
        return None
    key = T.cell_key(tuple(cell))
    m = (fm.nodes or {}).get(key)
    if m is None or m.detail is None or pe.norm(m.detail.name or "") != pe.norm(sel.name):
        return None
    flag = f"panel_skip_replan_f{floor}"
    done = list(ctx.state.flags.get(flag) or [])
    if key in done:
        return None
    return act(fixed_action(page, ActKind.CLOSE_PANEL),
               f"不前往「{sel.name}」: {gate[0]} → 关卡名已记进本层地图, 关面板按它重新规划(不停下, LRG#96)",
               ["DESIGN§6 hop", "H-09", "LIVE_RUN_GAPS#96"] + list(gate[1] or []), clear_pending=True,
               memo={f"flags.{flag}": done + [key], **_refused_memo(sel)})


def _refused_memo(sel: T.SelectedNode) -> dict:
    """run 25 F5 (step 0480 → 0481): the refused panel's stage stayed the battle memo and the recorder got --stage 刺生灾害
    for the 败叶 the user walked into by hand → battleflow.battle_context ignores a memo the pilot refused."""
    return {"flags.battle_stage_refused": sel.name} if sel is not None and sel.name else {}


def _go_gates(sel: T.SelectedNode, data: dict, ctx: T.Ctx, page: Page, *,
              advice: Optional[list[str]] = None) -> Optional[tuple[str, list[str]]]:
    ng = _NG.go_block(sel, data, ctx)                        # USER-NO6-20261127: the final check before 前往
    if ng is not None:
        return ng
    kind = data.get("kind")
    txt = (sel.kind_text or "") + (sel.name or "") + (data.get("label") or "")
    floor = cur_floor(ctx, page)
    gate = _pond_march_gate(floor, sel.name or data.get("label"),
                            kind == K.EMERGENCY.value or "紧急" in txt, ctx, page)
    if gate:
        return gate, ["用户规则"]
    if kind == K.SETTLEMENT.value or "据点" in txt:
        if pe.life_for_rules(ctx.state) < settlement_min_life(ctx):
            return "生命 ≤7/未知/过期: 不进居民据点(H-06)", ["H-06"]
    if (kind == K.UNKNOWN_OMINOUS.value or "凶戾" in txt) and data.get("purpose") != "exit" \
            and low_life_ominous_risk(floor, ctx):
        return ("生命 ≤7/未知/过期: 没翻开的「未知的凶戾」可能就是居民据点, 不进(H-06, R-F-67)。"
                "生命读到 ≥8 后再走, 或 `pilot.py state set life=N`"), ["H-06", "R-F-67"]
    forced = bool(data.get("forced_battle"))                 # LRG #18: the cheapest battle of a forced route
    if kind in {k.value for k in NO_TRANSIT_FIGHT_KINDS} and data.get("purpose") not in ("visit", "exit") \
            and not forced:
        # the plan only 'visits' a fight it values; any other purpose means passing through = fighting it.  An
        # 'exit' hop is the template-named boss under 未知的凶戾 (R-F-24), not a corridor (review 2026-11-10)
        return "这是不打算打的作战类节点, 进去就要开打, 不当通道走(R-F-02)", ["R-F-02"]
    if sel.name and ("作战" in (sel.kind_text or "") or "据点" in (sel.kind_text or "")) \
            and kind not in (K.BOSS.value, K.BOSS_UNSEEN.value) and data.get("purpose") != "exit" \
            and not data.get("utopia") and not forced:   # 理想源: utopia modifiers (CC-07); LRG #18: forced
        # the panel names the stage: re-check the 打/跳 table (R-F-02) — the plan may have valued the cell before
        # the stage was known (unscouted / unrevealed); review fix 2026-11-10
        # route_nodes chunk 5: the same vars the plan valued the cell with (roster-derived vanguards / anti_stealth /
        # has_arts_dps …, chunk 1 + 5) — with rule_vars only those were unknown here and a planned fight was refused
        gv = map_vars(ctx, None, page)
        if kind == K.EMERGENCY.value:
            gv["emergency"] = True
        elif kind in (K.BATTLE.value, K.SETTLEMENT.value):
            gv["emergency"] = False
        gv = _panel_node_vars(sel, data, gv)       # LRG #96: the per-node vars build_request judges the cell with
        verdict, vwhy = battle_verdict(floor, sel.name, ctx, gv)
        if verdict == "skip":
            if advice is None:
                return f"面板显示关卡「{sel.name}」, 打/跳表结论是跳({vwhy}), 不进(R-F-02)", ["R-F-02"]
            # Keep evaluating independent restrictions, including 圆石技艺.
            advice.append(f"攻略建议跳过「{sel.name}」：{vwhy}")
    allowed_emergency = (kind == K.EMERGENCY.value and "紧急" in (sel.kind_text or "")
                         and _talulah_emergency(ctx, K.EMERGENCY, sel.name))
    if sel.name and data.get("utopia") and data.get("purpose") != "exit" and not allowed_emergency:
        # v10 UT-13: a 黑流地脉 理想源 that is a dog-at-start map keeps R-F-02 when the team is not strong
        gv = map_vars(ctx, None, page)
        if utopia_dog_source(sel.name, ctx, gv):
            return (f"理想源「{sel.name}」是黑流地脉开场狗图, 队伍不够强, 不进(HANDOFF §4, R-F-02)", ["R-F-02", "UT-13"])
        # adversarial verify 11-13: the plan may have valued this 理想源 before its name was read → the panel name
        # goes through the utopia_source vetoes (M-17 三层圆石技艺 …) the plan would have applied
        try:
            _k = K(data.get("kind")) if data.get("kind") else K.EMERGENCY
        except ValueError:
            _k = K.EMERGENCY
        vt = utopia_source_veto(sel.name, ctx, gv, data.get("cell"), _k)
        if vt:
            return f"面板显示理想源关卡「{sel.name}」, 实托邦修正项不打({vt}), 不进(CC-07)", ["CC-07", "UT-SRC"]
    if sel.name and not allowed_emergency and data.get("purpose") != "exit" and kind not in (K.BOSS.value, K.BOSS_UNSEEN.value):
        cb = cobble_block(floor, sel.name, ctx)               # also a forced (LRG #18) fight: never 圆石技艺 uncountered
        if cb:
            return f"面板显示关卡「{sel.name}」: {cb}", ["R-F-02"]
    # floor 3's only exit is the boss; since template_exits (integration fix #2) the boss may sit under an unrevealed
    # label (未知的凶戾 / 未知节点), so an exit hop counts too — else R-F-23's hard check was skipped (review 2026-11-10)
    boss_exit = data.get("purpose") == "exit" and data.get("final", True)
    if floor == 3 and (kind in (K.BOSS.value, K.BOSS_UNSEEN.value) or "险路恶敌" in txt or boss_exit):
        ok, why = boss_gate(ctx)
        # A named manual hand-off on the last AP can reach formation without an E2 carry.
        # Keep the ordinary route gate, item verification and all battle controls intact.
        manual_exit = (ctx.config.battle_mode == "user" and ctx.state.target_ending == "I"
                       and sel.name and ctx.state.flags.get("manual_f3_boss") == sel.name
                       and sel.kind_text == "险路恶敌" and page.hud is not None
                       and page.hud.ap == sel.go_cost == 1 and pe.life_for_rules(ctx.state) >= 8)
        if not ok and not manual_exit:
            return why, ["R-F-23"]
    if floor is not None and floor >= 5 and (kind in (K.BOSS.value, K.BOSS_UNSEEN.value) or "险路恶敌" in txt
                                            or boss_exit):
        g2 = ending2_go_gate(ctx)
        if g2:
            return g2, ["endings.II.go_gate", "R-END-01"]
    hud = page.hud
    ap = hud.ap if hud is not None and hud.ap is not None else ctx.state.ap
    cave_aid = (floor == 7 and ctx.state.floor_name == "未萌生的摇篮" and kind == K.EMERGENCY_AID.value
                and K.EMERGENCY_AID.value in (sel.name or ""))
    if (kind in (K.STRANGE_SHOP.value, K.SECRET_SHOP.value) or "商店" in (sel.kind_text or "")) \
            and not cave_aid and ap is not None and sel.go_cost is not None and ap - sel.go_cost < 1 and data.get("final", True):
        return f"进商店后行动力会是 {ap - sel.go_cost}: 最后一点行动力不进商店(R-F-13)", ["R-F-13"]
    if (kind == K.ENCOUNTER.value or (sel.kind_text == "事件" and "不期而遇" in txt)) \
            and (data.get("leg_value") or 0) > 0:          # a 0-value transit through it is allowed (无路可走)
        cash = hud.ingots if hud is not None and hud.ingots is not None else ctx.state.ingots
        need = int(pe.pd_get(ctx.pd, "thresholds.encounter_min_cash", 4) or 4)
        if cash is not None and cash < need:
            return f"现金 {cash} < {need}: 不进不期(R-E-01)", ["R-E-01"]
    return None


# cross-area PL-2 (postrun_lifegame gap #11; knowledge integration 2026-11-11): ending II needs healing that covers the
# left / right / bottom 高台 and a 洛伦茨 answer.  Before the floor-5 boss on the II line, a failing endings.II.go_gate
# STOPs and asks (the ending is never changed by the pilot).  `pilot.py state set flags.ending2_go_ack=true` = go on.
LORENZ_CONTROL_OPS = ("阿消", "水月", "水月(特限)", "暗索", "琳琅诗怀雅")
RANGED_BURST_CARRIES = ("维什戴尔", "圣聆初雪", "望", "灵知")


def ending2_go_gate(ctx: T.Ctx) -> Optional[str]:
    st = ctx.state
    if str(st.target_ending or "") != "II" or (st.flags or {}).get("ending2_go_ack"):
        return None
    gate = pe.pd_get(ctx.pd, "endings.II.go_gate", None)
    if not isinstance(gate, dict) or not gate.get("if"):
        return None
    try:
        from bfpilot import policy_ops as _po
        members = [o for o in st.squad or [] if not o.hired and not o.away]
        v = {"healer_count": sum(1 for o in members if _po.class_of(ctx, o.name) == "医疗"),
             "has_lorenz_control": any(_po.same_op(o.name, n) for o in members for n in LORENZ_CONTROL_OPS)
             or bool((st.flags or {}).get("has_lorenz_control")),
             "has_e2_ranged_burst": any(o.promoted and _po.same_op(o.name, n) for o in members
                                        for n in RANGED_BURST_CARRIES),
             "relies_on_attack_speed_parts": bool((st.flags or {}).get("relies_on_attack_speed_parts"))}
        for k in ("healer_count", "has_lorenz_control", "has_e2_ranged_burst"):
            if (st.flags or {}).get(k) is not None:
                v[k] = st.flags[k]
        val, _ = _po.cond(str(gate["if"]), v, _po.cond_funcs(ctx))
    except Exception:                                   # noqa: BLE001 - a broken gate never blocks silently-wrong
        return None
    if val is True:
        return (f"{gate.get('text') or '结局Ⅱ门槛不够'}（奶 {v['healer_count']} / 控洛伦茨 {v['has_lorenz_control']} / "
                f"精二远程爆发 {v['has_e2_ranged_burst']}）。继续打Ⅱ就 `pilot.py state set flags.ending2_go_ack=true`")
    return None


LIFE_REREADS = 2
GO_SETTLE_WAITS = 2          # LRG #91: `ready 3` waits after a GO into a content node while the frame is still the map


def _boss_life_reread(sel: T.SelectedNode, data: dict, ctx: T.Ctx, page: Page, pend: Pending) -> Optional[Decision]:
    """LRG #22: on floor 3 the boss gate is the only hard stop.  When its only failing condition is an unknown /
    stale life, re-read the HUD (no input: `ready 2`) up to LIFE_REREADS times; then the gate STOPs (R-F-23).
    TODO(ark IT3-A): use the read-only `hud` command (OCR of 0,0,320,70) once ark offers it."""
    floor = cur_floor(ctx, page)
    kind = data.get("kind")
    txt = (sel.kind_text or "") + (sel.name or "") + (data.get("label") or "")
    boss_exit = data.get("purpose") == "exit" and data.get("final", True)
    if floor != 3 or not (kind in (K.BOSS.value, K.BOSS_UNSEEN.value) or "险路恶敌" in txt or boss_exit):
        return None
    st = ctx.state
    if not (st.life is None or st.life_stale):
        return None
    ok, why = boss_gate(ctx)
    if ok:
        return None
    probe = dataclasses.replace(st, life=99, life_stale=False)
    ok2, _ = boss_gate(dataclasses.replace(ctx, state=probe))
    if not ok2:
        return None                                   # something else fails too: the gate decides
    n = int(st.counters.get("life_reread", 0) or 0)
    if n >= LIFE_REREADS:
        return stop("三层 boss 前读不到生命: 用 `pilot.py state set life=N`（生命 ≥8 才进 boss）", "life unknown before the "
                    "floor-3 boss", ["R-F-23", "LIVE_RUN_GAPS#22", "H-07"], clear_pending=True,
                    memo={"counters=life_reread": 0})
    a = Action(kind=ActKind.WAIT, label="重读 HUD 生命", target="", script="ready 2", safety=Safety.OK)
    return act(a, f"三层 boss 前生命未知/过期: 重读 HUD（第 {n + 1} 次，LRG#22）", ["R-F-23", "LIVE_RUN_GAPS#22"],
               memo={"counters.life_reread": 1}, pending=Pending("hop", target=pend.target, data=dict(pend.data or {}),
                                                                ttl=3))


def hop_step(page: Page, view: MapView, ctx: T.Ctx, pend: Pending) -> Decision | dict:
    """Continue a `hop`.  Returns a Decision, or a memo dict when the hop finished (caller replans)."""
    data = dict(pend.data or {})
    stage = data.get("stage")
    cites = ["DESIGN§6 hop", "H-09"]
    hud = page.hud
    if stage == "select":
        sel = view.selected
        if sel is None:
            # LIVE_RUN_GAPS #65 (run 22 F4 / F5): after loading an item the map re-centres (locate / mapscan) and the
            # tap lands on the node's OLD position → no panel.  Drop the hop once and replan from the current screen
            # (fresh coordinates); only a second miss in a row stops.
            n = int(ctx.state.counters.get("hop_noselect", 0) or 0)
            if n < 1:
                a = Action(kind=ActKind.WAIT, label="重读地图再选节点", target="", script="ready 2", safety=Safety.OK)
                return act(a, f"点了「{data.get('label')}」没弹出节点面板 → 地图可能刚移动过，按现在的画面重新规划(#65)",
                           cites + ["LIVE_RUN_GAPS#65"], clear_pending=True, memo={"counters.hop_noselect": 1})
            return stop(f"点了「{data.get('label')}」没弹出节点面板(空节点面板[待验证])", "no node panel",
                        cites + ["H-07"], clear_pending=True, memo={"counters=hop_noselect": 0})
        if ctx.state.counters.get("hop_noselect"):
            ctx.state.counters["hop_noselect"] = 0
        if sel.go_xy and not (sel.name or sel.kind_text) and data.get("kind") in (K.BATTLE.value, K.EMERGENCY.value):
            # The description and GO button can appear before the fight title after a tap.
            reads = data.get("panel_title_reads", 0)
            if reads < 2:
                data["panel_title_reads"] = reads + 1
                return act(wait_action(2), "节点面板已打开，等作战标题显示后核对关卡", cites,
                           pending=Pending("hop", target=pend.target, data=data, ttl=3))
        if "cave_entry" in data:
            fm = ctx.state.floors.get("7")
            if (ctx.state.floor != 7 or not fm or fm.entered_step != data["cave_entry"]
                    or (hud.ap if hud and hud.ap is not None else ctx.state.ap) != 1
                    or ctx.state.flags.get("bagua_used_cave_entry") == data["cave_entry"]
                    or (hud and hud.move_mode == "walk")
                    or (hud and isinstance(hud.box_count, int) and isinstance(data.get("box_before"), int)
                        and hud.box_count < data["box_before"])
                    or sel.name != K.UNKNOWN_SECRET.value or sel.go_cost != 0):
                return stop("洞内落点、行动力或前往费用与计划不符，重新核对面板", "cave bagua panel mismatch",
                            cites, clear_pending=True)
        ok, why = selected_matches(sel, data)
        if not ok:
            return stop(f"选中的节点不是目标: {why}", why, cites + ["H-07"], clear_pending=True)
        if sel.go_xy is None or sel.go_label is None:
            return stop(f"「{sel.name or data.get('label')}」不能前往: {sel.unreachable or '没有前往按钮'}",
                        "unreachable", cites, clear_pending=True)
        if sel.go_label != data.get("expect_go"):
            return stop(f"面板按钮是「{sel.go_label}」, 计划是「{data.get('expect_go')}」(H-09)", "go label mismatch",
                        cites, clear_pending=True)
        exp = data.get("expect_cost")
        cost_note = ""
        if exp == 1 and sel.go_cost == 0 and pe.holds(ctx.state, LAST_USE_FREE_RELIC):
            mode = data.get("mode")
            charges = [uses for name, uses in carried_items(ctx) if name == mode]
            if charges and all(uses == 1 for uses in charges) and not ctx.state.flags.get("parts_partial"):
                exp = data["expect_cost"] = 0
                cost_note = "果腹：已核对加工品剩一次，面板显示不消耗行动力"
        if sel.go_cost is not None and exp is not None:
            # LIVE_RUN_GAPS #8: 「步行前往(行动力-1)」 read as -12 (the AP icon became a digit) → take the planned N
            from bfpilot import parse as _P
            fixed, correction = _P.go_cost_reading(sel.go_cost, exp)
            cost_note = correction or cost_note
            if fixed != sel.go_cost:
                import dataclasses as _dc
                sel = _dc.replace(sel, go_cost=fixed)
        if exp is not None and sel.go_cost is not None and sel.go_cost != exp:
            return stop(f"前往要行动力 {sel.go_cost}, 计划是 {exp}(可能路过内容节点)", "go cost mismatch",
                        cites, clear_pending=True)
        if exp is not None and sel.go_cost is None:
            reads = data.get("panel_cost_reads", 0)
            if reads < 2:
                data["panel_cost_reads"] = reads + 1
                return act(wait_action(2), "前往按钮已出现，等行动力数字显示后再核对", cites,
                           pending=Pending("hop", target=pend.target, data=data, ttl=3))
            return stop("面板没读到行动力消耗, 不敢前往", "go cost unknown", cites, clear_pending=True)
        reread = _boss_life_reread(sel, data, ctx, page, pend)
        if reread is not None:
            return reread
        from . import agent_actions
        advice = [] if agent_actions.active(ctx) else None
        gate = _go_gates(sel, data, ctx, page, advice=advice)
        if gate is not None:
            rp = _panel_skip_replan(sel, data, ctx, page, gate)      # LRG #96: re-plan, don't stop
            if rp is not None:
                return rp
            return stop(f"不前往「{sel.name or data.get('label')}」: {gate[0]}", gate[0], cites + gate[1],
                        clear_pending=True, memo=_refused_memo(sel))
        mode = data.get("mode") or "walk"
        if mode != "walk" and not item_verified(ctx, mode, hud):
            if agent_actions.active(ctx) and not ctx.state.counters.get("llm_load_recheck"):
                return act(fixed_action(page, ActKind.CLOSE_PANEL),
                           "装载核对已过期，关闭节点面板重新确认移动方式。",
                           cites, clear_pending=True, memo={"counters.llm_load_recheck": 1})
            return stop(f"要用「{mode}」前往但装载没核对(H-09)", "item not verified", cites, clear_pending=True)
        guard = data.get("expect_go")
        base = _act(page, ActKind.GO, xy=sel.go_xy)
        cost = {"ap": int(sel.go_cost)} if sel.go_cost is not None else {}
        a = Action(kind=ActKind.GO, label=f"{guard} {sel.name or data.get('label')} (行动力-{sel.go_cost})",
                   target=sel.name or data.get("label") or "", xy=tuple(sel.go_xy),
                   script=(base.script if base is not None else f"tap {sel.go_xy[0]},{sel.go_xy[1]}; ready 8"),
                   guards=[guard], cost=cost, safety=Safety.COSTLY,
                   meta={"kind": data.get("kind"), "cell": data.get("cell"), "mode": mode,
                         "purpose": data.get("purpose")})
        ap = hud.ap if hud is not None and hud.ap is not None else ctx.state.ap
        data.update(stage="go", ap_before=ap)
        content = data.get("final") and data.get("kind") not in (K.EMPTY.value, K.CLEARING.value, K.LOOKOUT.value)
        exp_kinds = [] if content else [PageKind.MAP]
        if cost_note:
            a.meta["go_cost_note"] = cost_note
            why = f"{why}; {cost_note}"
        d = act(a, f"{data.get('why') or ''} 面板核对通过({why}), {guard}".strip(), cites + data.get("cites", []),
                pending=Pending("hop", target=pend.target, data=data, ttl=25 if content else 3),
                expect=Expect(kinds=exp_kinds, hud={"ap": -int(sel.go_cost)}
                              if (sel.go_cost and not content and data.get("kind") != K.LOOKOUT.value) else {}))
        if "cave_entry" in data:
            d.memo["flags.bagua_used_cave_entry"] = data["cave_entry"]
        if ctx.state.counters.get("llm_load_recheck"):
            d.memo["counters=llm_load_recheck"] = 0
        if ctx.state.counters.get("life_reread"):
            d = _merge(d, {"counters=life_reread": 0})          # LRG #22: the re-read worked
        if advice:
            warning = advice[0]
            d.reason += "。" + warning
            d.cites = [*d.cites, "R-F-02"]
            a.meta["battle_advice"] = warning
            close = act(fixed_action(page, ActKind.CLOSE_PANEL),
                        warning + "。关闭面板，保留行动力并重新规划路线。",
                        [*cites, "R-F-02"], clear_pending=True, memo=_refused_memo(sel))
            return agent_actions.register(ctx, [d, close])
        return d
        # (a 羽瞰点 refunds its step after arrival, IT3-11: the HUD AP change is not asserted there)
    if stage == "go":
        r = _route()
        target = tuple(data.get("cell") or ())
        moved = False
        if r is not None and target:
            try:
                pc_ = r.locate_player(view, floor_mem(ctx, cur_floor(ctx, page)))
                moved = pc_ is not None and tuple(pc_) == target
            except Exception:
                moved = False
        ap_now = hud.ap if hud is not None else None
        if not moved and ap_now is not None and data.get("ap_before") is not None and data.get("expect_cost") is not None:
            moved = data["ap_before"] - ap_now == data["expect_cost"] and data["expect_cost"] > 0
        if not moved and (data.get("expect_cost") == 0 or data.get("kind") == K.LOOKOUT.value)                 and view.selected is None:
            moved = True                                            # 羽瞰点: net 0 AP after the refund [待验证]
        if not moved and ctx.state.last_page_kind not in (None, PageKind.MAP.value):
            moved = True                                            # the GO opened the node's page(s) → entered
        if not moved:
            from bfpilot import state as ledger
            if (data.get("expect_cost") == 0 and ap_now is None and not view.player_xy
                    and view.selected and not data.get("free_hop_waited")
                    and any("小人在移动动画中" in line for line in page.info)):
                data["free_hop_waited"] = True
                return wait("免耗移动后人物标记还未出现，等待动画结束再核对。", cites, n=2,
                            pending=dataclasses.replace(pend, data=data))
            if getattr(ctx, "llm_active", False) and ledger.unspent_hop(ctx.state, page, ctx.step):
                key = f"hop_reread_{ctx.state.floor}_{ap_now}_{target}"
                if not data.get("verify_waited"):
                    data["verify_waited"] = True
                    return wait("尚在原节点，先等移动动画结束。", cites, n=2,
                                pending=dataclasses.replace(pend, data=data))
                if not ctx.state.counters.get(key):
                    ledger.undo_last_go(ctx.state)
                    return wait("行动力和位置仍未变化，清点零件后让模型重新选路。", cites,
                                clear_pending=True, memo={"counters."+key: 1,
                                "flags.plan_ahead": None, "flags.floor_plan": None})
            return stop(f"前往「{data.get('label')}」后位置/行动力没变化", "hop verify failed", cites + ["H-07"],
                        clear_pending=True)
        content = data.get("final") and data.get("kind") not in (K.EMPTY.value, K.CLEARING.value, K.LOOKOUT.value)
        if GO_SETTLE_WAITS > 0 and content and ctx.state.last_page_kind == PageKind.MAP.value:
            # LRG #91 (run 25 F1 raw 0034–0035): right after 「步行前往 诡意行商」 the next frame was still the map (the
            # shop UI was opening, AP already −1) → the replan sent `mapscan` → ark FAIL → STOP.  The hop went INTO a
            # content node: let its page come up (ready 3, at most GO_SETTLE_WAITS times) before any info gathering.
            n = int(data.get("settle_waits", 0) or 0)
            if n < GO_SETTLE_WAITS:
                data["settle_waits"] = n + 1
                a = Action(kind=ActKind.WAIT, label="等节点页面打开", target="", script="ready 3", safety=Safety.OK)
                return act(a, f"已前往「{data.get('label')}」, 画面还是地图 → 等它的页面打开再继续 "
                              f"({n + 1}/{GO_SETTLE_WAITS}, LRG#91)", cites + ["LIVE_RUN_GAPS#91"],
                           pending=Pending("hop", target=pend.target, data=data, ttl=25))
        return {"_hop_done": target}
    return stop(f"未知的 hop 阶段 {stage}", "bad pending", cites, clear_pending=True)


# ----------------------------------------------------------------------------------------------------------
# decide_map
# ----------------------------------------------------------------------------------------------------------
def _jw_last_relax(r: Any, g: FloorGraph, ctx: T.Ctx, floor: Optional[int], req: PlanRequest, plan: Any) -> tuple:
    """VOD-JW-XH-002 (金乌 BV1xhHu6bEy3 1:51-2:06 例图 A/B 最后一步进未知的诡秘; user-approved 2026-11-13): 文明开化一层
    first plans 「最后一点进作战」 (CIV-82); when that fails or scores >15% below the plan whose last step may also be
    未知的诡秘 / 不期而遇 (never a shop: route.hunt_ok R-F-13), take the latter.  Other squads / floors unchanged.
    → (plan, req, relaxed, transit_note)."""
    if getattr(req, "hunt_last_kinds", None) and floor == 1 and squad_profile(ctx) == CIV:
        req_j = _set_req(req, hunt_last_kinds=HUNT_LAST_KINDS | HUNT_LAST_RELAX_F1_CIV)
        plan_j = r.plan(g, req_j)
        if plan_j.end != "none" and plan_j.legs and (
                plan.end == "none" or not plan.legs or plan.value < (1.0 - HUNT_LAST_RELAX_MAX_LOSS) * plan_j.value):
            note = (f"; 最后一步进作战的路线{'排不出' if plan.end == 'none' or not plan.legs else f'得分 {plan.value:.1f}'}"
                    f" 比最后一步可进诡秘/不期的路线 {plan_j.value:.1f} 低 >{HUNT_LAST_RELAX_MAX_LOSS:.0%}"
                    f" → 用后者(VOD-JW-XH-002)")
            return plan_j, req_j, True, note
    return plan, req, False, ""


_PENDING_BATTLE_RE = re.compile(r"⚠当前节点有一场事件带出来的战斗还没打:\s*([^|]*?)\s*\|\s*出发前往@(\d+),(\d+)")
# ark #53 (2026-11-13 19:37, 幻术杯 frame 011032000): out of AP the hunters caught up → ONE forced fight, the page has only
# this button: 「追猎(行动力耗尽, 被追上了): 必须打一场特殊战斗 — 险路恶敌·熄日 | 出发前往@1185,566(进编队 / 战斗; 没有别的选项)」
_FORCED_HUNT_RE = re.compile(r"追猎\(行动力耗尽, ?被追上了\):\s*必须打一场特殊战斗\s*[—-]+\s*([^|]*?)\s*\|\s*出发前往@(\d+),(\d+)")


def forced_hunt_battle(page: Page) -> Optional[tuple[str, tuple[int, int]]]:
    """ark #53 forced-hunt line -> ('追猎·险路恶敌·熄日', xy of 出发前往).  Not an event choice: the only button."""
    for ln in page.info or []:
        m = _FORCED_HUNT_RE.search(ln)
        if m:
            return "追猎·" + (m.group(1).strip() or "特殊战斗"), (int(m.group(2)), int(m.group(3)))
    return None


def pending_event_battle(page: Page) -> Optional[tuple[str, tuple[int, int]]]:
    """ark #46 info line 「⚠当前节点有一场事件带出来的战斗还没打: 作战·搏杀 | 出发前往@1198,552 …」 -> (what, xy).
    Also ark #53 「追猎(行动力耗尽, 被追上了): 必须打一场特殊战斗 — X | 出发前往@x,y」 (forced hunt, the page's only button)."""
    for ln in page.info or []:
        m = _PENDING_BATTLE_RE.search(ln)
        if m:
            return m.group(1).strip() or "事件战斗", (int(m.group(2)), int(m.group(3)))
    return forced_hunt_battle(page)


# ark #59: a node panel over a full-screen illustration with no map behind it (奇境's boss node …):
# 「节点面板(整屏立绘, 后面没有地图): 紧急作战·湖中魇(读成“湖中魔”, 按关卡表改的) — … | 出发前往@1183,549 | 敌方情报@872,314」.
# parse classifies it as a MAP page; 出发前往 (→ formation → the user's battle) only where the existing rules let the
# pilot enter that fight (_go_gates + the 打/跳 table, R-F-02; a boss passes the boss gates), else STOP and ask.
FULLSCREEN_PANEL_GO = True
MAPSCAN_ON_GAP = True       # test switch: run 29 F3 — a ⚠ scout with nothing off-screen → mapscan before re-scouting
LINK_CHECK_ON = True        # test switch: user 2026-11-14 — ark #63 「本层连线核对 ⚠」 → rescan once, then STOP
# user 2026-11-14 22:0x 「生命 >7；这个不需要，交完祭品后还剩至少 3 次全向移动…这个也不需要」: 误入奇境 / 溯源 entry no
# longer needs life >7 nor ≥3 omni moves after the sacrifice (E2 carry / strong team, fog table, VOD-NA-LIFE-01 stay)
USER_PORTAL_RELAX_ON = True
NR_AP01_F5_ON = True        # test switch: VOD-NR-AP-01 — floor 5 drops the zero_ap_item_min_ap (+15) penalty
USER_AP01_ALL_ON = True     # test switch: user 2026-11-15 「都融入到脚本里面」 — every floor drops it
_FS_PANEL_RE = re.compile(r"^节点面板\(整屏立绘[^)]*\):\s*([^·\s|]+)·([^\s(|—]+)")
_FS_GO_RE = re.compile(r"出发前往@(\d+),(\d+)")


def fullscreen_node_panel(page: Page) -> Optional[dict]:
    for ln in page.info or []:
        m = _FS_PANEL_RE.match(ln or "")
        if m:
            g = _FS_GO_RE.search(ln)
            return {"kind_text": m.group(1), "name": m.group(2), "line": ln,
                    "xy": (int(g.group(1)), int(g.group(2))) if g else None}
    return None


def fullscreen_panel_go(page: Page) -> Optional[tuple[str, tuple[int, int]]]:
    """(what, 出发前往 xy) of the full-screen node panel (safety's 出发前往 check), None when absent."""
    fp = fullscreen_node_panel(page)
    if fp is None or fp["xy"] is None:
        return None
    return f"{fp['kind_text']}·{fp['name']}", fp["xy"]


def fullscreen_panel_decision(page: Page, ctx: T.Ctx, fp: dict) -> Decision:
    kt, name, xy = fp["kind_text"], fp["name"], fp["xy"]
    cites = ["ark#59", "R-F-02", "H-04"]
    kind = K.BOSS if "恶敌" in kt else K.EMERGENCY if "紧急" in kt else K.BATTLE if "作战" in kt else None
    if not FULLSCREEN_PANEL_GO or kind is None or xy is None:
        return stop(f"整屏节点面板「{kt}·{name}」(后面没有地图): 不是我能判断的作战, 请你决定(要打就点出发前往)",
                    "fullscreen panel", cites + ["H-07"])
    sel = T.SelectedNode(kind_text=kt, name=name, go_label="出发前往", go_xy=xy)
    data = {"kind": kind.value, "label": kt, "purpose": "exit" if kind == K.BOSS else "visit", "final": True}
    gate = _go_gates(sel, data, ctx, page)
    if gate is not None:
        return stop(f"整屏节点面板「{kt}·{name}」: {gate[0]}。要打请你点出发前往", gate[0], cites + list(gate[1]))
    why = "险路恶敌"
    if kind != K.BOSS:
        gv = map_vars(ctx, None, page)
        gv["emergency"] = kind == K.EMERGENCY
        gv = _panel_node_vars(sel, data, gv)
        verdict, why = battle_verdict(cur_floor(ctx, page), name, ctx, gv)
        if verdict != "fight":
            return stop(f"整屏节点面板「{kt}·{name}」: 打/跳表结论是{ {'skip': '跳', 'unknown': '未知'}.get(verdict, verdict)}"
                        f"({why})。要打请你点出发前往", "fullscreen panel not a fight", cites + ["H-07"])
    a = Action(kind=ActKind.GO, label=f"出发前往 ({kt}·{name})", target="出发前往", xy=xy,
               script=f"tap {xy[0]},{xy[1]}; ready 3", guards=["出发前往"], safety=Safety.OK, rule="R-F-01")
    return act(a, f"整屏节点面板「{kt}·{name}」(后面没有地图), 规则允许打({why}) → 点出发前往进编队(交给用户打; ark #59)",
               cites)


def _pond_memory(view, mem):
    """Only a complete, anchored pond can reuse scout names after the view moves."""
    from bfpilot.route import full_visible_topology
    if (not mem or view.template not in ("黑潭三角形", "黑潭九宫格", "黑潭十六格", "黑潭横排六格") or view.template != mem.template
            or not mem.player_cell or view.template_me != mem.player_cell
            or not full_visible_topology(view) or not mem.entered_step):
        return None
    x, y = mem.player_cell
    def absolute(c):
        return x + c[0], y + c[1]
    if ({absolute(c) for c in view.grid.cells} != {n.cell for n in mem.nodes.values()}
            or {T.sorted_edge(absolute(a), absolute(b)) for a, b in view.grid.edges} != set(mem.edges)):
        return None
    # The same floor number is reused by every pond. Never mix their panels.
    if any(n.detail and n.detail.step_read < mem.entered_step for n in mem.nodes.values()):
        return None
    return mem


def decide_map(page: Page, ctx: T.Ctx) -> Decision:
    """USER-NO6-20261127 scope: while no 6★ can deploy, every plan / re-plan inside this decision is battle-free
    (no_six_guard.GuardedRoute via _route()), the final action is vetted, and a no-route STOP names the reason after
    one inventory re-read (the move panel lists every mover + uses) on this floor."""
    tok = _NG.enter(ctx, cur_floor(ctx, page))
    try:
        d = _decide_map_body(page, ctx)
        gd = _NG.current()
        if gd is None:
            return d
        return _no6_finish(d, gd, page, ctx)
    finally:
        _NG.leave(tok)


def _no6_finish(d: Decision, gd: Any, page: Page, ctx: T.Ctx) -> Decision:
    a = d.action
    if d.kind == DecisionKind.ACT and a is not None and a.kind == ActKind.GO:
        meta = getattr(a, "meta", None) or {}
        if meta.get("kind") in {k.value for k in _NG.BATTLE_KINDS} or _NG.battle_text(a.label, a.target):
            return stop(f"{gd.status.summary()}：「{a.label}」会进战斗 → 不前往（用户 2026-11-27 硬规则）",
                        "no deployable 6★", list(_NG.CITES) + ["H-04"], clear_pending=True)
    view = page.payload
    if d.kind == DecisionKind.STOP and "USER-NO6-20261127" in (d.cites or []) and isinstance(view, MapView) \
            and view.selected is not None and view.move_panel is None:
        # the selected node (an older plan's hop) would start a fight: close its panel; the next step re-plans
        # battle-free (forbidden cells) instead of stopping — the user only decides when no safe route exists
        return act(fixed_action(page, ActKind.CLOSE_PANEL),
                   f"{d.question or d.reason} → 关掉这个节点面板，按没有六星的规则重新规划", list(d.cites),
                   clear_pending=True, memo={**(d.memo or {}), "flags.battle_stage_refused": view.selected.name
                                             if getattr(view.selected, "name", None) else None})
    if d.kind != DecisionKind.STOP or not gd.planned or gd.found:
        return d
    floor = cur_floor(ctx, page)
    fl = ctx.state.flags or {}
    if floor is not None and not fl.get(f"no6_recheck_f{floor}") and isinstance(view, MapView) \
            and view.move_panel is None and ctx.state.pending is None:
        sc = start_move_mode(page, WALK_ROW, f"{gd.status.summary()}，按已知零件找不到不打仗的出口 → 先打开移动方式面板"
                                             f"清点全部移动件和剩余次数，再规划（不动地图）", list(_NG.CITES) + ["R-F-91"],
                             memo={f"flags.no6_recheck_f{floor}": True})
        if sc.pending is not None:
            sc.pending.data["scan"] = True
        return sc
    txt = _NG.no_route_text(gd, ctx)
    return dataclasses.replace(d, question=f"{txt}（原因：{d.question or d.reason}）",
                               reason=f"{txt}；{d.reason}", cites=list(dict.fromkeys(list(d.cites) + _NG.CITES)))


def _decide_map_body(page: Page, ctx: T.Ctx) -> Decision:
    view = page.payload
    if not isinstance(view, MapView):
        return stop("地图页没有解析出 MapView", "payload type", ["H-07"])
    fsp = fullscreen_node_panel(page)
    if fsp is not None:
        return fullscreen_panel_decision(page, ctx, fsp)
    st, cfg = ctx.state, ctx.config
    hud = page.hud
    pend = st.pending
    floor = cur_floor(ctx, page)
    memo: dict[str, Any] = {}
    # LIVE_RUN_GAPS #94 / ark #46 (run 24 F4, run 25 F3+F4 狭路相逢 → 争夺 / 应战): an event battle is pending on THIS node;
    # the map panel shows 「出发前往」 (enters the formation, no AP). The pilot kept tapping 40,420 to close the panel → loop
    # stop. User 2026-11-13: duels are always fought → press 出发前往 (the formation is then handed over as usual).
    dep = pending_event_battle(page)
    if dep is not None and _NG.blocked(ctx) is not None:
        # USER-NO6-20261127: a battle already pending on this node (event / forced hunt) — no deployable 6★ → no input
        return stop(f"当前节点有一场要打的战斗（{dep[0]}），但{_NG.blocked(ctx).summary()} → 不点出发前往，"
                    f"交给你决定（用户 2026-11-27 硬规则）", "no deployable 6★", list(_NG.CITES) + ["H-04"])
    if dep is not None:
        what, xy = dep
        a = Action(kind=ActKind.GO, label=f"出发前往 ({what})", target="出发前往", xy=xy,
                   script=f"tap {xy[0]},{xy[1]}; ready 3", guards=["出发前往"], safety=Safety.OK, rule="R-F-01")
        if forced_hunt_battle(page) is not None and not any(_PENDING_BATTLE_RE.search(ln) for ln in page.info or []):
            # ark #53: the forced hunt fight after 行动力耗尽 — the page's ONLY button (never an event option); the
            # formation is handed over to the user as usual (H-04)
            return act(a, f"行动力耗尽, 被追猎追上了: 必须打一场特殊战斗 {what} → 点出发前往进编队(交给用户打; ark #53, "
                          f"没有别的选项)", ["ark#53", "R-F-30", "H-04"],
                       memo={**memo, "counters.forced_hunt_battles": 1})
        return act(a, f"当前节点有一场事件带出来的战斗还没打: {what} → 点出发前往进编队(交给用户打; LRG#94, ark #46)",
                   ["LIVE_RUN_GAPS#94", "ark#46", "USER-DUEL-FIGHT"], memo=memo)
    if st.flags.get("hire_rows_scrolled"):
        # user 2026-11-11 no wasted nodes (run 12 step 1554): the flag survived the floor-3 hire node, so the floor-5
        # 应急助力 never scrolled to its 0 锭 rows and left with nothing → back on the map = that hire page is over
        memo["flags.hire_rows_scrolled"] = False

    # 1. marker missing
    # live 2026-11-11 (run 12): the open move panel hides the marker → handle the panel first (step 4), never
    # 「定位」 with it open (safety H-09 blocks that and the pilot was stuck)
    # run 24 F2 (ark #43): with an item loaded the selected node's panel (「加工品前往(行动力-1)」) moves the map and
    # hides the player marker → a hop in flight with its panel open is handled by hop_step (step 5), not here
    hop_panel_open = view.selected is not None and pend is not None and pend.kind == "hop"
    if (view.marker_missing or view.player_xy is None) and view.move_panel is None and not hop_panel_open:
        n = int(st.counters.get("marker_missing", 0))
        if n == 0:
            return wait("没找到当前位置标记, 等一下再看", ["DESIGN§8.4"], memo={"counters.marker_missing": 1})
        if n == 1:
            return act(fixed_action(page, ActKind.LOCATE), "还是没找到当前位置, 点定位", ["DESIGN§8.4"],
                       memo={"counters.marker_missing": 1})
        return stop("地图上找不到自己的位置标记", "marker missing x3", ["H-07"], memo={"counters=marker_missing": 0})
    if st.counters.get("marker_missing"):
        memo["counters=marker_missing"] = 0
    # A fully readable movement list covers part of a zoomed map. Finish
    # just the scan, never plan a route until the unobscured map is ready.
    scan_panel = (view.move_panel and view.move_panel.options and not view.selected
                  and pend and pend.kind == "move_mode" and pend.data.get("scan")
                  and pend.data.get("want") == WALK_ROW and hud and hud.floor == st.floor
                  and not hud.box_overload)
    # 2. floor-entry animation
    if view.zoom_incomplete and not scan_panel:
        n = int(st.counters.get("zoom_wait", 0))
        if n < 3:
            return wait("放大视图还有节点没显示完(进层动画), 等", ["DESIGN§8.4"], memo={"counters.zoom_wait": 1})
        return stop("地图一直没显示完", "zoom_incomplete x3", ["H-07"], memo={"counters=zoom_wait": 0})
    if st.counters.get("zoom_wait"):
        memo["counters=zoom_wait"] = 0
    # 3. overload
    if hud is not None and hud.box_overload:
        try:
            from bfpilot import policy_loot
            return _merge(policy_loot.box_overload_action(page, ctx), memo)
        except ImportError:
            return stop("零件箱超载, 需要先丢零件(policy_loot 不可用)", "box overload", ["R-L-30", "H-11"])
    # 3b. LIVE_RUN_GAPS #55 (run 21 F1, 2026-11-12): the HUD's 行动力 was hidden by a node panel and the floor was
    # re-planned with the stale state value (6 instead of 5) — the route then ran 1 AP short of the exit.  With no
    # hop in flight, close the panel and read the real AP before any planning (at most twice per map page).
    if hud is not None and hud.ap is None and view.move_panel is None and pend is None:
        n = int(st.counters.get("ap_reread", 0) or 0)
        if n < 2:
            return _merge(act(fixed_action(page, ActKind.CLOSE_PANEL),
                              "行动力被面板挡住了读不到 → 先关面板读真实行动力再规划(不用旧值, #55)", ["H-09", "R-F-91"],
                              memo={"counters.ap_reread": 1}), memo)
    elif st.counters.get("ap_reread"):
        memo["counters=ap_reread"] = 0
    # 4. move panel
    if view.move_panel is not None:
        if pend is not None and pend.kind == "move_mode":
            return _merge(move_mode_panel(page, view, ctx, pend), memo)
        conflict = panel_conflict(view.move_panel, hud)
        reason = "移动方式面板开着但没有在切换, 点 40,420 关掉" + (f"(注意: {conflict})" if conflict else "")
        return _merge(act(fixed_action(page, ActKind.CLOSE_PANEL), reason, ["H-09"]), memo)
    if pend is not None and pend.kind == "move_mode":
        r = move_mode_closed(page, view, ctx, pend)
        if isinstance(r, Decision):
            return _merge(r, memo)
        memo.update(r)
        memo_clear = True
        pend = None
    else:
        memo_clear = False
    # 5. hop in flight
    if pend is not None and pend.kind == "hop":
        r = hop_step(page, view, ctx, pend)
        if isinstance(r, Decision):
            return _merge(r, memo)
        memo_clear = True
        pend = None
    elif pend is not None and pend.kind not in ("move_mode",):
        memo_clear = True            # a stale flow from another page; the map takes over (DESIGN §6)
        pend = None
    if pend is None:
        from bfpilot import plank_appraisal
        scan = plank_appraisal.request(page, ctx)
        if scan is not None:
            return _merge(scan, memo, clear=memo_clear)
        sc = parts_scan(page, ctx, floor)
        if sc is not None:
            return _merge(sc, memo, clear=memo_clear)
        us = utopia_scan(page, ctx, floor)
        if us is not None:
            return _merge(us, memo, clear=memo_clear)
    d = plan_and_hop(page, view, ctx, memo)
    return _merge(d, memo, clear=memo_clear)


def parts_scan(page: Page, ctx: T.Ctx, floor: Optional[int]) -> Optional[Decision]:
    """LIVE_RUN_GAPS #77 (run 23 F2, user 「解决问题，一定要完全按照攻略来」): the box held 8 parts (incl. the 标准引擎
    from F1's 说服同伴) but st.parts was empty → the floor planner only ever walked: no 黄店 search on F2, although the
    guides make F2 「加工品耗尽前找到黄店」 (白樱 / 凉笙 / MB rules) and MR3-mb_cup-019 「加工品前往作战节点不花行动力」.
    Once per floor, before planning, when the box holds more parts than the pilot knows: open the move panel, page
    through it (state._absorb_move_panel records every mover + 剩余次数), back to 徒步跋涉, close."""
    st = ctx.state
    fl = st.flags or {}
    if floor is None:
        return None
    hud = page.hud
    if hud is not None and hud.ap is not None and hud.ap <= 0:
        return None
    count = getattr(hud, "box_count", None) if hud is not None else None
    count = count if isinstance(count, int) else st.box_count
    known = len(st.parts or [])
    # ① user 2026-11-13 「规划路径的时候一定要考虑到自己拥有的所有零件」: the 零件箱 page lists every part (movers,
    #   自然物, 概念体 / 涂装 — the passive ones change node values too); read it once per floor when it is unknown
    a = None
    # v10 H3-3: a failed `parts` only stops it for that floor; H3-2: an item hop the user backed out of → read again
    recheck = bool(fl.get(f"parts_recheck_f{floor}"))
    # A passive can fire on the way to battle and be replaced in loot.
    # Identical box counts and appraisal do not imply identical inventory.
    formation_step = (fl.get("_battle_formation") or {}).get("step")
    battle_scan_key = f"parts_after_battle_f{floor}"
    after_battle = (getattr(ctx, "llm_active", False) and fl.get("battle_stage_floor") == floor
                    and isinstance(formation_step, int) and formation_step > fl.get(battle_scan_key, 0)
                    and any((p.seen_step or 0) < formation_step for p in st.parts or []))
    recheck = recheck or after_battle
    from . import appraisal
    if (getattr(ctx,"llm_active",False) and hud and count and appraisal.number(hud.appraisal)
            and not appraisal.matches(st.parts, hud)
            and fl.get("price_scan_key") != appraisal.scan_key(page, floor)):
        recheck = True
    if count and (not fl.get(f"box_read_f{floor}") or recheck) and (fl.get("ark_parts") or getattr(ctx,"llm_active",False)) and not fl.get(f"parts_cmd_failed_f{floor}"):
        # ark #34 `parts`: one command reads the whole box with duplicates (taps 零件箱, pages, closes) — every floor
        return act(Action(kind=ActKind.OPEN_BOX, label="零件清点 (ark parts)", target="parts", script="parts",
                          safety=Safety.OK),
                   f"零件箱 {count} 件 → 用 ark parts 清点全部零件（含同名的几件）再规划路线（#77）", ["R-F-91", "H-11"],
                   memo={f"flags.box_read_f{floor}": True, f"flags.parts_recheck_f{floor}": None,
                         **({"flags."+battle_scan_key: formation_step, f"flags.parts_scan_f{floor}": False}
                            if after_battle else {})})
    if count and not fl.get(f"box_read_f{floor}") and (known < count or fl.get("parts_partial")):
        a = next((x for x in page.actions if x.kind == ActKind.OPEN_BOX), None)
        if a is None:
            # same text tap as policy_loot.box_overload_action (DESIGN §5.1 `tap 零件箱@bottom`)
            cands = [t for t in page.texts if pe.norm(t.t) == "零件箱" and t.y >= 600]
            if len(cands) == 1:
                t = cands[0]
                a = Action(kind=ActKind.OPEN_BOX, label="打开零件箱", target="零件箱", xy=(t.x, t.y),
                           script="tap 零件箱; wait 收起 4", guards=["零件箱"], meta={"ocr_xy": (t.x, t.y)})
    if count and not fl.get(f"box_read_f{floor}") and (known < count or fl.get("parts_partial")) and a is not None:
        return act(a, f"零件箱 {count} 件、我只知道 {known} 件 → 先打开零件箱读全部零件再规划路线（#77）",
                   ["R-F-91", "H-11"], pending=Pending("box_read", data={"swipes": 0}, ttl=6),
                   memo={f"flags.box_read_f{floor}": True}, expect=Expect(kinds=[PageKind.PARTS_BOX]))
    # ② Only open the move panel for movers or remaining uses not proved by the box.
    movers = [p for p in st.parts or [] if canon_item(p.name) in ITEM_USE_COST]
    need = (count and known < count) or any(p.uses_left is None for p in movers)
    if not need:
        return None
    # A new acquisition can change the mover multiset on the same floor. The
    # box proves quantities only. An earlier scan cannot prove the new copy's uses.
    stamp = st.parts[0].seen_step if known else None
    fresh_box = (stamp and stamp < ctx.step and count == known and fl.get("parts_partial") is False
                 and not fl.get("inv_unsure") and all(p.seen_step == stamp for p in st.parts))
    scan_key = [stamp, sorted(canon_item(p.name) for p in movers)] if fresh_box else None
    if scan_key and len(movers) == 7 and 4 in Counter(scan_key[1]).values():
        # A previous single-page scan could not verify the fourth copy. Retry
        # this box once with the paired-row reader, never with guessed capacity.
        scan_key.append("跨页余次含徒步")
    if fl.get(f"parts_scan_f{floor}") and (not scan_key or fl.get(f"mover_scan_f{floor}") == scan_key):
        return None
    d = start_move_mode(page, WALK_ROW, f"读移动件的剩余次数（零件箱 {count} 件、已知 {known} 件）→ 打开移动方式面板"
                                        f"（规划要用加工品走路：二层加工品耗尽前找到黄店，#77）",
                        ["R-F-91", "MR3-mb_cup-019"], memo={f"flags.parts_scan_f{floor}": True,
                                                           f"flags.mover_scan_f{floor}": scan_key})
    if d.pending is not None:
        d.pending.data["scan"] = True
        if fresh_box:
            d.pending.data["scan_box_step"] = stamp
    return d


def utopia_scan(page: Page, ctx: T.Ctx, floor: Optional[int]) -> Optional[Decision]:
    """v10 UT-04 (HANDOFF §4b, user 11-13 「要能识别所有的实托邦…每次这个改变，要点开看一下效果」): once per floor on the
    map page (no node panel / move panel), and again while the HUD says 「还没点开看过效果」, run
    `ark utopia` (opens the 详情框 next to the floor title, reads kind / stage / 方针 / effect, closes it)."""
    st = ctx.state
    fl = st.flags or {}
    if floor is None or page.kind != PageKind.MAP:
        return None
    view = page.payload if isinstance(page.payload, MapView) else None
    hud = page.hud
    if view is None or hud is None or "⚠本层有实托邦" not in (hud.raw or ""):
        return None
    if fl.get(f"utopia_box_open_f{floor}"):
        return stop("实托邦详情框可能还开着, 请点地图空白处关掉再继续(ark utopia 说的; 我不再多点)",
                    "utopia box may be open", ["UT-04", "H-07"], memo={f"flags.utopia_box_open_f{floor}": None})
    if view.selected is not None or view.move_panel is not None or fl.get(f"utopia_cmd_failed_f{floor}"):
        return None
    n = int(fl.get(f"utopia_reads_f{floor}") or 0)
    unread = bool(getattr(hud, "utopia_unread", False))
    memo = {f"flags.utopia_read_f{floor}": True, f"flags.utopia_reads_f{floor}": n + 1}
    if fl.get(f"utopia_read_f{floor}"):
        if not unread:
            return None
        if n >= 2:
            # arkd forgets the opened panel on reconnection. Re-read once
            # from a known position, without discarding earlier map checks.
            if (not getattr(ctx, "llm_active", False) or not view.template_me or view.marker_missing
                    or view.template_fit != "吻合" or not fl.get(f"utopia_phase_f{floor}")
                    or "还没点开看过效果" not in hud.raw):
                return None
            pos = f"utopia_recheck_{floor}_{view.template_me[0]}_{view.template_me[1]}"
            if st.counters.get(pos):
                return None
            memo["counters."+pos] = 1
    return act(Action(kind=ActKind.UTOPIA, label="实托邦详情 (ark utopia)", target="utopia", script="utopia",
                      safety=Safety.OK),
               "本层有实托邦 → 点标题旁图标读种类/阶段/方针再规划(用户 11-13)", ["R-F-91", "UT-04"],
               memo=memo)


def _info_gathering(page: Page, view: MapView, ctx: T.Ctx, floor: Optional[int]) -> Optional[Decision]:
    cfg = ctx.config
    mem = floor_mem(ctx, floor)
    if floor is None:
        return None
    if (view.zoomed and cfg.zoom_out_on_floor_entry and view.player_xy and not view.marker_missing
            and not (view.selected or view.move_panel or view.panel_covers_map)):
        # The game can restore the enlarged view after a battle (1256). Retry
        # once per position change, never double-tap the zoom toggle on a stale frame.
        stamp = [floor, mem.entered_step, len(mem.visited_order), mem.battles_done] if mem else [floor]
        if (not mem or not mem.zoomed_out or
                (mem.battles_done and ctx.state.flags.get("map_zoom_stamp") != stamp)):
            return act(fixed_action(page, ActKind.ZOOM_OUT), "当前地图处于放大视图，缩小后再核对节点和连线", ["DESIGN§7.7"],
                       memo={"floor.zoomed_out": True, "flags.map_zoom_stamp": stamp})
    if LINK_CHECK_ON and cfg.mapscan_on_floor_entry and not view.marker_missing:
        from bfpilot.route import full_visible_topology
        whole = full_visible_topology(view)
        if not whole and mem and mem.player_cell is not None and mem.verified_cells and view.grid:
            cx, cy = mem.player_cell
            def absolute(c):
                return cx + c[0], cy + c[1]
            whole = (mem.player_cell in mem.verified_cells
                     and {absolute(c) for c in view.grid.cells}.issubset(mem.verified_cells)
                     and {T.sorted_edge(absolute(a), absolute(b)) for a, b in view.grid.edges}.issubset(mem.verified_edges))
        if not whole:
            if view.selected is not None:
                close = fixed_action(page, ActKind.CLOSE_PANEL)
                st = ctx.state
                # A frozen emulator can acknowledge taps without updating its
                # screen. On resumption re-read once before closing a stale
                # panel. Never repeat movement or spending from this branch.
                if (close and st.decisions and st.decisions[-1].outcome == "blocked"
                        and st.last_label == close.label and st.last_page_sig == page.signature
                        and st.repeat_count >= 2 and view.template_me and not view.marker_missing
                        and view.template_fit == "吻合" and mem and mem.player_cell == view.template_me
                        and page.hud and page.hud.ap is not None and page.hud.ap == st.ap):
                    key = f"verify_panel_f{floor}_{view.template_me[0]}_{view.template_me[1]}_{st.ap}"
                    if not st.counters.get(key):
                        return wait("恢复后重新核对被遮挡的地图和行动力", ["R-F-91"], n=2,
                                    memo={"counters."+key: 1})
                return act(close, "关掉遮挡地图的节点面板，再核对整层", ["R-F-91"])
            # After zooming out, a fading battle icon can leave a single hole
            # in the 16-cell pond (2722). Re-read before dragging over a node.
            if (floor == 7 and mem and view.grid and not view.panel_covers_map
                    and not view.move_panel and not view.zoomed and view.player_xy
                    and len(view.grid.cells) in (15, 16) and len(view.grid.edges) < 23):
                key = f"pond_grid_retry_{mem.entered_step}_{ctx.state.ap}_{mem.battles_done}"
                if not ctx.state.counters.get(key):
                    return wait("黑潭缩放后节点或连线不全，原位再读一次", ["R-F-91"],
                                memo={"counters."+key: 1})
            if mem and mem.topology_failures >= 2:
                return stop("整层扫描连续两次未能核对全部节点与步行连线，请接管地图。", "floor topology unverified", ["R-F-91", "H-07"])
            return act(tool_action(page, ActKind.MAPSCAN), "按版型逐格核对整层节点和每条步行连线", ["R-F-91"])
    if cfg.mapscan_on_floor_entry and mem and mem.player_cell and not view.marker_missing:
        residents = any(n.badge == "兽头" or n.kind == K.SETTLEMENT for n in mem.nodes.values())
        offscreen = view.offscreen_count is None or view.offscreen_count > 0
        if offscreen and residents and tuple(mem.resident_scan_cell or ()) != tuple(mem.player_cell):
            return act(tool_action(page, ActKind.MAPSCAN), "玩家已移动或首次看到居民，扫描画面外的居民位置",
                       ["R-F-91"], memo={"floor.mapscanned": True})
    if cfg.mapscan_on_floor_entry and not (mem is not None and mem.mapscanned) and view.floor_grid is not None \
            and any(lab in ("？", "?", "出口?", "BOSS?") for lab in view.floor_grid.cells.values()):
        return act(tool_action(page, ActKind.MAPSCAN), "整层还有没看到的格子, 扫描一次整层", ["DESIGN§7.7", "R-F-03"],
                   memo={"floor.mapscanned": True})
    # R-F-91 (user 2026-11-11 20:25 「每进入新的一层 … 你要看所有节点, 再规划出最优路线」): no template match (no
    # floor grid) or nodes reported off-screen → one mapscan of the whole floor before the first plan
    if cfg.mapscan_on_floor_entry and not (mem is not None and mem.mapscanned) \
            and (view.floor_grid is None or (view.offscreen_count or 0) > 0) \
            and ((view.offscreen_count or 0) > 0 or not (mem is not None and any(m.visited for m in mem.nodes.values()))):
        why = "整层版型还对不上" if view.floor_grid is None else f"画面外还有 {view.offscreen_count} 个节点"
        return act(tool_action(page, ActKind.MAPSCAN), f"{why}, 先扫描一次整层再规划(R-F-91)",
                   ["DESIGN§7.7", "R-F-03", "R-F-91"], memo={"floor.mapscanned": True})
    if cfg.scout_on_floor_entry and mem and mem.scouted:
        failed = ctx.state.flags.get(f"scout_delta_f{floor}") or {}
        if (failed.get("verified") is False and not failed.get("retried")
                and ctx.state.flags.get(f"scout_cov_f{floor}") is False):
            from .route import full_visible_topology
            if full_visible_topology(view) and not view.selected and not view.move_panel:
                return act(tool_action(page, ActKind.SCOUT), "节点补读未核实，当前整层连线完整，重新逐点侦察",
                           ["R-F-92"], memo={f"flags.scout_delta_f{floor}": dict(failed, retried=True)})
        delta = _survey(page, ctx)
        if delta:
            return act(tool_action(page, ActKind.SCOUT, delta=delta),
                       (f"整层节点和连线与版型一致，补读 {len(delta['targets'])} 个变化或缺少详情的节点"
                        if delta["targets"] else "复核整层图标和连线，无需点开节点"),
                       ["R-F-91", "R-F-92"])
    if cfg.scout_on_floor_entry and not (mem is not None and mem.scouted):
        lacking = [n for n in view.nodes if n.xy is not None and T.KIND_INFO[n.kind].content
                   and n.kind not in (K.UNSEEN, K.EXIT_UNSEEN, K.BOSS_UNSEEN)]
        if lacking:
            first = _survey(page, ctx)
            if first and first.get("labels_only"):
                return act(tool_action(page, ActKind.SCOUT, delta=first),
                           f"复核整层图标和连线，只补读 {len(first['targets'])} 个需要看详情的节点",
                           ["R-F-91","R-F-92"])
            return act(tool_action(page, ActKind.SCOUT), f"侦察 {len(lacking)} 个节点的详情(关卡名/事件名)",
                       ["DESIGN§7.7", "R-F-02"], memo={"floor.scouted": True})
    # 用户 2026-11-12 「在每层做路线决策之前都要看所有的节点，根据所有节点以及其他信息，综合决定路线」 (R-F-92):
    # scout's 「本层节点覆盖」 line said ⚠ (not every node read) → mapscan the off-screen part / scout again before
    # the first plan of the floor (at most 3 scouts; then plan with what is known and say so)
    fl = ctx.state.floor
    cov = ctx.state.flags.get(f"scout_cov_f{fl}")
    runs = int(ctx.state.flags.get(f"scout_runs_f{fl}") or 0)
    planned = isinstance(ctx.state.flags.get(FLOOR_PLAN_FLAG), dict) and         ctx.state.flags[FLOOR_PLAN_FLAG].get("floor") == floor
    if cfg.scout_on_floor_entry and cov is False and runs >= 1 and not planned:
        uf = utopia_info(ctx, floor, None, view)
        if uf.theme == "弥散虚雾" and not uf.cleared:
            # v10 UT-17 (blackflow.md §4.4): affected nodes cannot be revealed → plan with the known nodes, no stop
            cov = None
    # A refresh pond changes its contents without changing the 16 cells or
    # 23 edges. Re-read the panels in place instead of dragging a full view.
    if fl == 7 and cov is False and view.selected and view.panel_covers_map and not ctx.state.pending:
        close = fixed_action(page, ActKind.CLOSE_PANEL)
        if close:
            return act(close, "黑潭侦察前收起遮挡视野的节点详情", ["R-F-91"])
    from bfpilot.route import full_visible_topology
    visible_pond = (fl == 7 and view.template in ("黑潭十六格", "黑潭横排六格")
                    and view.template_fit == "吻合" and not view.panel_covers_map
                    and full_visible_topology(view))
    if MAPSCAN_ON_GAP and cfg.scout_on_floor_entry and cov is False and not planned and not visible_pond \
            and not (mem is not None and mem.mapscanned):
        # run 29 F3 (2026-11-14): 3 scouts said ⚠ (「画面上这部分还对不出整层是哪种版型 … 先 `mapscan`」) with nothing
        # reported off-screen → the pilot never ran mapscan and stopped.  ark's own hint: mapscan the whole floor
        # (nodes + the ─ │ links between them, every direction dragged); its 「△ 没法核对」 counts as seen
        return act(tool_action(page, ActKind.MAPSCAN), "侦察说节点还没看全 → 按 ark 提示先扫描整层(四个方向各一屏, 节点 + 连线)",
                   ["DESIGN§7.7", "R-F-91", "R-F-92", "run29-F3"], memo={"floor.mapscanned": True})
    if cfg.scout_on_floor_entry and cov is False and runs < 3 and not planned:
        if (view.offscreen_count or 0) > 0:
            return act(tool_action(page, ActKind.MAPSCAN), "节点还没看全(画面外还有), 先扫描整层(R-F-92)",
                       ["DESIGN§7.7", "R-F-91", "R-F-92"], memo={"floor.mapscanned": True})
        return act(tool_action(page, ActKind.SCOUT), f"节点还没看全(第{runs}次侦察), 再侦察一次再定路线(R-F-92)",
                   ["DESIGN§7.7", "R-F-02", "R-F-92"], memo={"floor.scouted": True})
    lk = ctx.state.flags.get(f"link_cov_f{fl}")
    if LINK_CHECK_ON and lk is False and not planned:
        # user 2026-11-14 18:1x 「对于这种地图一定要识别所有节点和路径，包括空节点，不行的话交给另一个session」: ark #63's
        # 「本层连线核对 … → ⚠」 = a node / link of the layout missing → one more mapscan, then STOP for the 识图 session
        mruns = int(ctx.state.flags.get(f"mapscan_runs_f{fl}") or 0)
        if mruns < 2:
            return act(tool_action(page, ActKind.MAPSCAN), "本层连线核对 ⚠（节点 / 连线没读全）→ 再扫描一次整层",
                       ["R-F-91", "R-F-92", "用户 2026-11-14 18:1x"], memo={"floor.mapscanned": True})
        return stop(f"第 {floor} 层扫描了 {mruns} 次, ark「本层连线核对」还是 ⚠（节点或连线没读全）, 不按残缺的地图规划路线。"
                    "请把这一层的 mapscan 输出交给识图 session(Fast mode 费用和用途)", "link check incomplete",
                    ["R-F-91", "R-F-92", "H-07", "用户 2026-11-14 18:1x"])
    if cfg.scout_on_floor_entry and cov is False and runs >= 3 and not planned:
        # user 2026-11-13 「在规划路线之前一定要能稳定读到每层地图的所有节点」 (run 23 F2: 3 scouts capped at n=12 on a
        # 19-node floor, then planned without 未知的诡秘[←2]) → never plan on a partial read: stop and hand the
        # recognition gap to the 识图 session
        return stop(f"第 {floor} 层侦察了 {runs} 次节点还是没看全(ark「本层节点覆盖 ⚠」), 不按残缺的地图规划路线。"
                    f"请把这一层的 scout / mapscan 输出交给识图 session 看(LIVE_RUN_GAPS #78)", "node coverage incomplete",
                    ["R-F-91", "R-F-92", "H-07"])
    return None


def shop_plan_legs(req, legs):
    """Publish departure costs for the shop, before its purchases or sales change the cash balance."""
    from bfpilot.route import GrowthBudget
    seen = set()
    result = []
    for leg in legs[:40]:
        row = {"cell": list(leg.dst), "via": str(leg.mode or "walk"), "ap": int(leg.ap or 0), "purpose": leg.purpose}
        toll = GrowthBudget.policy_toll(req, seen, leg.path or [leg.dst])
        if toll:
            row["policy_ingots"] = toll
        result.append(row)
        seen.add(leg.dst)
    return result


def _relax_order_if_stranded(g, req, plan, variables):
    """Only drop suggested visit order, retaining the original gates and forbidden cells."""
    if (plan.end != "none" and plan.legs) or "_gated_base" not in variables:
        return plan, req, False
    gates = {c: gs for c, gs in (variables.get("_gated_base") or {}).items() if c not in req.forbidden}
    if gates == getattr(req, "gated", {}):
        return plan, req, False
    fallback = dataclasses.replace(req, gated=gates)
    alternative = _route().plan(g, fallback)
    if alternative.end == "none" or not alternative.legs:
        return plan, req, False
    alternative.notes.append("按攻略推荐的顺序走不到出口，本次只放宽访问顺序。")
    return alternative, fallback, True


def _model_items(req):
    """Preserve the original plan, then also price routes spending ordinary carry reserves."""
    # Keep the guide plan in the ballot. Let the model compare alternative
    # orders only for explicit soft preferences whose prerequisites have not changed.
    advisory = getattr(req, "preferred_after", {})
    if advisory:
        req = _set_req(req, gated={c: gs for c,gs in req.gated.items() if advisory.get(c) != gs})
    pairs = list(getattr(req,"optional_legs",()))
    if not pairs:
        return req
    items = list(req.items)
    for before,after in pairs:
        if before in items:
            items[items.index(before)] = after
    # A small floor with two single-use legs can have four spend/keep cases per
    # walk. Give each the regular frontier budget on short AP horizons.
    width = req.beam
    if req.beam == PlanRequest.beam and req.ap <= 6:
        width *= 2 ** min(len(pairs), 2)
    return _set_req(req,items=items,beam=width,optional_legs=())


def plan_and_hop(page: Page, view: MapView, ctx: T.Ctx, memo: dict) -> Decision:
    st, cfg = ctx.state, ctx.config
    hud = page.hud
    floor = cur_floor(ctx, page)
    # 6. information gathering
    d = _info_gathering(page, view, ctx, floor)
    if d is not None:
        return d
    # 7. node panel open, nothing pending
    if view.selected is not None:
        return act(fixed_action(page, ActKind.CLOSE_PANEL), "节点面板开着且没有进行中的移动, 关掉再规划",
                   ["DESIGN§8.4"])
    # 8. plan
    r = _route()
    if r is None:
        return stop("路线规划模块 route.py 不可用", "route missing", ["DESIGN§7"])
    mem = floor_mem(ctx, floor) or FloorMemory(floor=floor or 0)
    cave_view = floor == 7 and st.floor_name == "未萌生的摇篮" and view.player_xy and not view.marker_missing
    visible_mem = _pond_memory(view, mem) if cave_view else mem
    anchor = r.anchor_view(view, visible_mem)
    if anchor is None:
        n = int(st.counters.get("anchor_fail", 0))
        if n == 0:
            return act(fixed_action(page, ActKind.LOCATE), "定不出自己在本层的格子, 先定位", ["DESIGN§7.1"],
                       memo={"counters.anchor_fail": 1})
        return stop("无法确定自己在本层地图上的位置", "anchor failed", ["DESIGN§7.1", "H-07"],
                    memo={"counters=anchor_fail": 0})
    if st.counters.get("anchor_fail"):
        memo["counters=anchor_fail"] = 0
    if st.flags.get("ap_suspect"):
        # LRG #22: the HUD AP dropped more than any move explains (run 7: 7 read as 1): look once more
        sus = st.flags.get("ap_suspect")
        return wait(f"HUD 行动力读数可疑({sus}), 再看一次再规划(LRG#22)", ["LIVE_RUN_GAPS#22"],
                    memo={"flags.ap_suspect": None, "flags.ap_suspect_checked": True})
    # The cave scrolls after a duel. Its identical adjacent duels cannot anchor visited cells reliably.
    g = r.build_graph(view, visible_mem, anchor, doors_teleport=cfg.doors_teleport)
    vars = map_vars(ctx, g, page)
    from bfpilot import cave_bagua as _cxb             # VOD-LS-XBJ-CAVE-01: 消耗螺旋 entry snapshot / reveals
    memo.update(_cxb.track(view, ctx, floor, page))
    memo.update(utopia_memo(ctx, floor, g, view))
    memo.update(settlement_memo(ctx, floor, g))                       # first-look 据点 inference (里雪)
    memo.update(island_remnant_memo(ctx, floor, g, view, vars))       # ARK70: keep the 余径 island cells
    f3_note = None
    if floor == 3 and not st.flags.get("floor3_boss_ack"):
        # LRG #22: the floor-3 check only stops before entering the boss (_go_gates), never on floor entry
        ok, why = boss_gate(ctx, vars)
        if not ok:
            f3_note = f"三层硬性检查暂未通过: {why}（进 boss 前再查，R-F-23）"
            memo["flags.f3_gate_note"] = why
    if floor == 3:
        tn = boss_team_note(ctx)                     # route_nodes chunk 5: report only, the user decides
        if tn:
            f3_note = (f3_note + "; " + tn) if f3_note else tn
    rep = civ_report(ctx, floor, vars)
    if rep is not None:
        return rep
    wr = weak_run_ask(ctx, vars)                     # 2026-11-11 wiring Q-18 endings.weak_run_fallback
    if wr is not None:
        return wr
    from . import agent_move
    if agent_move.active(ctx):
        # A roaming resident's old panel can hide the actual ideal-source stage.
        # Recheck an adjacent released node before deriving the combat exclusions.
        for c in g.adj.get(g.player, ()):
            n = g.nodes[c]
            d = n.detail
            if (not n.visited and n.badge != "兽头" and d and d.rel is not None
                    and tuple(d.rel) != (c[0]-g.player[0], c[1]-g.player[1])
                    and "居民" in (d.desc or "") and "占领了" in d.desc):
                key = f"vacated_{floor}_{g.player}_{c}_{d.step_read}"
                if not st.counters.get(key):
                    return act(tool_action(page, ActKind.SCOUT, delta=_survey(page, ctx)),
                               "居民已移动，复核相邻原占领格的真实关卡", ["R-F-91"],
                               memo={"counters."+key: 1})
        try:
            req = build_request(g, view, ctx, page=page, vars=vars, direct=True)
            req = agent_move.request(g, ctx, req, vars)
            plan, gaps = agent_move.select(g, view, ctx, req, page)
        except Exception as exc:
            return stop(f"自主选路已暂停。{exc}", "LLM", ["R-F-91"])
        if gaps:
            return _map_gap_action(page, view, ctx, floor, g, gaps)
        memo.update({"flags.floor_plan": None, "flags.plan_ahead": None})
        return _execute_plan(page, view, ctx, memo, g, req, plan, vars, floor, ["R-F-91"], set())
    req = build_request(g, view, ctx, page=page, vars=vars)
    if f3_note:
        vars.setdefault("_req_notes", []).append(f3_note)
    hp: Optional[HuntPref] = vars.get("_hunt_pref")
    if hp is not None and hp.ask and _model_reviews_hunt(ctx):
        boss = vars.get("boss") or st.flags.get(f"boss_f{floor}")
        ctx.hunt_review = dict(boss=boss, risk=hp.ask, tradeoff=hunt_tradeoff(ctx, floor, boss),
                               allowed=bool(hp.allowed), reasons=hp.why)
    elif hp is not None and hp.ask and not st.flags.get(f"hunt_asked_f{floor}"):
        hpol = pe.pd_get(ctx.pd, f"hunt_policy.{floor}", {}) or {}
        trade = hunt_tradeoff(ctx, floor, vars.get("boss") or st.flags.get(f"boss_f{floor}"))
        return stop(f"第{floor}层可以追猎({hpol.get('ask_user_if') or hp.ask})。" + (f"{trade}。" if trade else "")
                    + "追猎战由你来打。要追请 "
                    f"`pilot.py state set flags.hunt_ack_f{floor}=true`, 不追请设 false; 不回答我按不追走。",
                    "hunt: ask_user_if", ["R-F-30", "CC-03"] + (["CC-MB-06"] if "hunt_extra_nodes" in
                                                                   str(hpol.get("allow")) else []),
                    memo={f"flags.hunt_asked_f{floor}": True})
    plan_current = r.plan
    if getattr(ctx,"llm_active",False):
        from .llm_decision import review_planner
        plan_current = review_planner(ctx,page,g,req)
    plan = plan_current(g, req)
    transit_note = ""
    plan28 = _dead_end_spend_replan(r, g, view, ctx, page, vars, req, plan)
    if plan28 is not None:
        # LRG #28 (verify 2026-11-11): a 险路小径 on the map that the plan does not take (too far) kept R-F-11 on, so
        # a 紧急作战 next to the 险路尽头 was skipped with AP ≤2.  The plan's TARGET exit decides, not the map.
        plan, req, vars = plan28
        if f3_note:
            vars.setdefault("_req_notes", []).append(f3_note)
        transit_note += "; 目标出口是险路尽头(险路小径走不到): 剩余行动力花在有价值节点上(LRG#28)"
    tn0 = transit_note
    plan, req, jw_relaxed, jw_note = _jw_last_relax(r, g, ctx, floor, req, plan)      # VOD-JW-XH-002
    transit_note = tn0 + jw_note
    xh005_cell = vars.get("_xh005")
    if xh005_cell is not None and xh005_cell in (getattr(req, "hunt_requires", None) or ()):
        # VOD-JW-XH-005 (金乌 BV1xhHu6bEy3 3:24 「一层腿如果非常多 可以顺手把结局拿了 再进追猎」 + MR-012): the required
        # 险路尽头 stop is kept only 「顺手」 — the hunt route through it exists and scores at most max_value_loss (15%,
        # 推断) below the route without the requirement.  Else the floor's other 尽头 cells are tried (nearest first);
        # none fits → the route without the requirement, i.e. exactly as before (the 尽头 stays CIV-13's optional
        # 谒日之祈 stop), never a switch of the floor to an exit (IT3-7)
        def _ok(p_: Any) -> bool:
            return p_.end != "none" and bool(p_.legs)
        loss = float((pe.pd_get(ctx.pd, XH005_KEY, {}) or {}).get("max_value_loss", HUNT_LAST_RELAX_MAX_LOSS) or 0.0)
        base_req = _set_req(req, hunt_requires=frozenset(c for c in req.hunt_requires if c != xh005_cell))
        if jw_relaxed:
            base_req = _set_req(base_req, hunt_last_kinds=HUNT_LAST_KINDS)
        free = _jw_last_relax(r, g, ctx, floor, base_req, r.plan(g, base_req))

        def _fits(p_: Any) -> bool:
            return _ok(p_) and (not _ok(free[0]) or p_.value >= (1.0 - loss) * free[0].value)
        if not _fits(plan):
            why_x = "排不出追猎路线" if not _ok(plan) else (
                f"得分 {plan.value:.1f} 比不强求尽头的 {free[0].value:.1f} 低 >{loss:.0%}")
            chosen = None
            for c in vars.get("_xh005_cands") or ():
                if c == xh005_cell:
                    continue
                req_c = _set_req(base_req, hunt_requires=frozenset(base_req.hunt_requires | {c}))
                cand = _jw_last_relax(r, g, ctx, floor, req_c, r.plan(g, req_c))
                if _fits(cand[0]):
                    chosen = (c, cand)
                    break
            if chosen is not None:
                xh005_cell, (plan, req, jw_relaxed, note_c) = chosen
                transit_note = tn0 + note_c + (f"; 最近的险路尽头{why_x} → 改走 {g.nodes[xh005_cell].label}{xh005_cell}"
                                               "(VOD-JW-XH-005)")
            else:
                plan, req, jw_relaxed, note_x = free
                xh005_cell = None
                transit_note = tn0 + note_x + f"; 必经险路尽头时{why_x} → 不强求一层拿谒日之祈, 照旧(VOD-JW-XH-005 顺手才拿)"
    if (plan.end == "none" or not plan.legs) and getattr(req, "hunt_last_kinds", None):
        # a hunting floor where no plan can put the last AP into a fight: any non-shop last stop (still at 0 AP)
        req_r = _set_req(req, hunt_last_kinds=None)
        plan_r = r.plan(g, req_r)
        if plan_r.end != "none" and plan_r.legs:
            plan, req = plan_r, req_r
            transit_note = "; 最后一点行动力进不了作战 → 进别的非商店节点"
    if plan.end == "none" or not plan.legs:
        req2, crossed = transit_request(g, req)
        if crossed:
            plan2 = r.plan(g, req2)
            if plan2.end != "none" and plan2.legs:
                plan, req = plan2, req2
                used = sorted({f"{g.nodes[c].label}{c}" for lg in plan2.legs for c in (lg.path or [lg.dst])
                               if req2.values.get(c) == TRANSIT_VALUE and c in g.nodes})
                transit_note += f"; 无路可走 → 允许路过 0 分的非战斗节点 {','.join(used) or '?'} (R-E-01 例外)"
    forced_cells: set = set()
    if (plan.end == "none" or not plan.legs) and vars.get("_soft_fight"):
        # LRG #18: every route to an exit passes a battle → fight the cheapest one (the first plan already tried
        # the carried items, i.e. skipping the battles with a move item)
        req5, used = battle_transit_request(g, req, vars)
        if used:
            plan5 = r.plan(g, req5)
            if plan5.end != "none" and plan5.legs:
                hit = [c for lg in plan5.legs for c in (list(lg.path or []) + [lg.dst]) if c in used]
                if hit:
                    plan, req = plan5, req5
                    forced_cells = set(hit)
                    fc = hit[0]
                    transit_note += (f"; 所有路线都要过战斗 → 选代价最小的一场 {g.nodes[fc].label}{fc} (LRG#18)")
                    memo[f"flags.forced_battle_f{floor}"] = list(fc)
    if plan.end == "none" or not plan.legs:
        # LRG #29⑥: no route without the reserved single-use full-map item → it may serve this floor's exit hop
        lifted = _lift_boss_reserve(list(req.items), floor)
        if lifted:
            req7 = dataclasses.replace(req, items=lifted)
            plan7 = r.plan(g, req7)
            if plan7.end != "none" and plan7.legs:
                plan, req = plan7, req7
                transit_note += "; 没有别的路 → 本层出口用留给 boss 的全图件(#29⑥)"
    plan, req, relaxed_order = _relax_order_if_stranded(g, req, plan, vars)
    if relaxed_order:
        transit_note += "; 宏观顺序让本层走不出去 → 这次不按顺序"
    ts01 = vars.get("_ts01_soft")
    if TS01_SOFT and isinstance(ts01, dict) and plan.end != "none" and plan.legs:
        # VOD-XL-TS-01 is an order preference (血狼 「把它排在这个黄商店后面」), never a reason to skip the 误入奇境
        # (user 2026-11-13 21:45 「提升误入奇境的优先级」, overlay 95b): it lost the hole → plan again without it
        miss = [tuple(c) for c in ts01.get("cells") or [] if tuple(c) not in _plan_visits(plan)]
        if miss:
            wo = ts01.get("gated") or {}
            gd = dict(getattr(req, "gated", None) or {})
            for c in miss:
                if c in wo:
                    gd[c] = wo[c]
                else:
                    gd.pop(c, None)
            reqt = _set_req(req, gated=gd)
            try:
                plant = r.plan(g, reqt)
            except Exception:                           # noqa: BLE001 - a soft rule never blocks the route
                plant = None
            if plant is not None and plant.end != "none" and plant.legs and \
                    any(c in _plan_visits(plant) for c in miss):
                plan, req = plant, reqt
                transit_note += (f"; 按宏观顺序会丢掉{','.join(str(c) for c in miss)} → 这次不按这条顺序"
                                 f"({TS01_ID} / GR-ORDER 只是顺序偏好)")
    if (plan.end == "none" or not plan.legs) and getattr(req, "reserve_ap", 0):
        # run 22 F4 (1 AP, 紧急逃生座椅 in hand): an AP reserve (MB2-125 追忆 / next-floor reserve) must never block the
        # only way out — with no route, plan again with reserve 0 (and the boss-reserved exit items released)
        import dataclasses as _dc0
        req8 = _dc0.replace(req, reserve_ap=0, items=(_lift_boss_reserve(list(req.items), floor) or list(req.items)))
        plan8 = r.plan(g, req8)
        if plan8.end != "none" and plan8.legs:
            plan, req = plan8, req8
            transit_note += "; 留行动力的规则让本层走不出去 → 这次不留(只在没有别的路时)"
    if (plan.end == "none" or not plan.legs) and any(getattr(i, "exit_only", False) for i in req.items):
        # LRG #32a: no other route → the full-map / 0-AP items may be used mid-floor after all
        import dataclasses as _dc
        req6 = _dc.replace(req, items=[_dc.replace(i, exit_only=False)
                                       for i in (_lift_boss_reserve(list(req.items), floor) or req.items)])
        plan6 = r.plan(g, req6)
        if plan6.end != "none" and plan6.legs:
            plan, req = plan6, req6
            transit_note += "; 没有别的路 → 允许中途用全图/0行动力件(#32)"
    if (plan.end == "none" or not plan.legs) and hp is not None and hp.preferred:
        # IT3-7: a preferred hunt that cannot be routed (run 7 F2 for 文明开化: 谒日之祈 first, then the AP to exactly
        # 0 with the last point into a fight, 5 AP) stopped on the floor's first map.  「偏好追猎」 is a preference:
        # fall back to the floor's ordinary route (exits back, 说服同伴 allowed again via flags.hunt_fallback_f<n>).
        hp_fb = dataclasses.replace(hp, preferred=False, prayer=False, prayer_required=False,
                                    why=list(hp.why) + ["追猎路线排不出来 → 改走出口(IT3-7)"])
        vars_fb = dict(vars)
        vars_fb.update({"_hunt_pref": hp_fb, "hunt_preferred_this_floor": False, "ap_low_rule_off": False})
        req_fb = build_request(g, view, ctx, page=page, vars=vars_fb)
        plan_fb = r.plan(g, req_fb)
        if plan_fb.end != "none" and plan_fb.legs:
            plan, req, vars = plan_fb, req_fb, vars_fb
            memo[f"flags.hunt_fallback_f{floor}"] = True
            transit_note += "; 本层偏好追猎但排不出追猎路线(谒日之祈/行动力正好用到0/最后进作战) → 改走出口(IT3-7)"
    if (plan.end == "none" or not plan.legs) and floor5_tail(floor, vars) \
            and any(e.require_item_entry for e in req.exits.values()) \
            and not any(pe.holds(st, c) for c in ATTACK_SPEED_CONCEPTS):      # (R-F-23 concept rule stays hard)
        # §6.1: the 'full-map item into the boss' preference must never leave the floor without a plan
        import dataclasses as _dc
        req3 = _dc.replace(req, exits={c: _dc.replace(e, require_item_entry=False) for c, e in req.exits.items()})
        plan3 = r.plan(g, req3)
        if plan3.end != "none" and plan3.legs:
            plan, req = plan3, req3
            transit_note += "; 全图飞进 boss 走不通 → 允许步行进 boss"
    # R-F-90 / LRG #43: no route to any exit and no hunt allowed → first reveal an unknown node that may help
    if (plan.end == "none" or not plan.legs) and not req.allow_no_exit:
        rv = reveal_plan(r, g, view, req)
        if rv is not None:
            plan = rv
            transit_note += "; " + rv.notes[0]
    elif plan.legs and any("画面上确认的出口已经走不到" in str(n) for n in plan.notes or []):
        transit_note += "; 画面上确认的出口已经走不到(只算确定的行动力): 只能去模板出口碰运气(R-F-90)"
    if (plan.end == "none" or not plan.legs) and not floor5_tail(floor, vars):
        sv = forced_hunt_salvage(r, g, req, ctx, floor, vars)
        if sv is not None:
            plan = sv
            transit_note += "; 追猎已不可避免(到不了出口) → 剩余行动力花在紧急等高收益节点(用户 11-12 22:40, USER-EM-01, R-F-33)"
    # MR-001: price the optional hunt and ordinary exit with the same node values.
    ordinary_exit = None
    model_compare = getattr(ctx, "llm_active", False)
    if ((model_compare or (floor == 1 and st.target_ending == "I" and squad_profile(ctx) == CIV))
            and plan.end == "hunt" and hp and hp.preferred and st.flags.get(f"hunt_ack_f{floor}") is not True):
        exit_hp = HuntPref()
        exit_vars = dict(vars, _hunt_pref=exit_hp, hunt_preferred_this_floor=False, ap_low_rule_off=False)
        exit_req = build_request(g, view, ctx, page=page, vars=exit_vars)
        exit_req = _set_req(exit_req, allow_no_exit=False)
        if model_compare:
            exit_req = _model_items(exit_req)
        exit_plan = plan_current(g, exit_req)
        alternative = _dead_end_spend_replan(r, g, view, ctx, page, exit_vars, exit_req, exit_plan)
        if alternative is not None:
            exit_plan, exit_req, exit_vars = alternative
        if (exit_plan.end == "exit" and exit_plan.exit in exit_req.exits
                and (exit_req.exits[exit_plan.exit].kind in (K.DEAD_END, K.PATH_EXIT)
                     or (model_compare and floor == 3 and exit_req.exits[exit_plan.exit].kind == K.BOSS))):
            values = dict(exit_req.values)
            for c in req.visit_exits:
                values[c] = req.values.get(c, 0.0)
            risk, _ = hunt_life_penalty(ctx, floor, vars)
            # Both terminal values include the floor-completion baseline. Keep the incremental
            # reward for the hunt fight/ticket, discounted by this squad's survival estimate.
            hunt_req = _set_req(req, values=values, arrive_ap_min=exit_req.arrive_ap_min,
                                hunt_value=req.hunt_value - risk)
            hunt_plan = plan_current(g, hunt_req)
            hunt_plan, hunt_req, relaxed, _ = _jw_last_relax(r, g, ctx, floor, hunt_req, hunt_plan)
            hunt_gain = hunt_plan.value - EXIT_BASE
            exit_gain = exit_plan.value - EXIT_BASE
            if hunt_plan.end == "hunt" and hunt_plan.legs:
                memo["floor.route_comparison"] = {"hunt": hunt_gain, "exit": exit_gain,
                                                  "hunt_nodes": len(_plan_visits(hunt_plan)),
                                                  "exit_nodes": len(_plan_visits(exit_plan))}
                transit_note += (f"; 追猎净收益 {hunt_gain:.1f}，正常出层 {exit_gain:.1f}"
                                 "（含零件消耗与剩余行动力）")
            if hunt_plan.end == "hunt" and hunt_plan.legs and (model_compare or hunt_gain > exit_gain + 1e-6):
                plan, req, jw_relaxed = hunt_plan, hunt_req, jw_relaxed or relaxed
                ordinary_exit = (exit_plan, exit_req)
            else:
                plan, req, vars, hp = exit_plan, exit_req, exit_vars, exit_hp
                jw_relaxed = False
    # R-F-91 (user 2026-11-11 20:25): one whole-floor plan per floor, committed; later hops follow it and re-plan only
    # when new information (a reveal, AP / items / rules changed, off the route) changes it — the reason is logged
    sg_applied = False
    sg_cites_extra: list = []
    if plan.end != "none" and plan.legs:
        fplan, fwhy, prog = follow_committed(r, g, req, ctx, floor, vars.get("ap"), vars.get("cash"))
        if fplan is not None and "floor.route_comparison" in memo and fplan.end != plan.end:
            fwhy, fplan = "重新比较追猎和出层后，最优路线的终点已变", None
        if fplan is not None and plan.end == fplan.end and plan.value > fplan.value + 1e-6:
            fwhy = f"按当前地图重算，原路线剩余收益 {fplan.value:.1f}，新路线 {plan.value:.1f}"
            fplan = None
        if fplan is not None:
            plan = fplan
            transit_note += f"; 按本层规划继续({prog}, R-F-91)"
        else:
            rnotes = list(vars.get("_req_notes") or [])
            # VOD-XL2-UT-01 (血狼 BV1y2xh6aEHY 1:00:40, 文明开化): the 理想源 is the first stop of the floor plan
            plan, ua_note, ua_applied, ua_req = utopia_anchor_plan(r, g, req, ctx, floor, plan, vars)
            if ua_note:
                rnotes.insert(0, ua_note)
                transit_note += "; " + ua_note
            if ua_applied:
                sg_cites_extra.extend(UTOPIA_ANCHOR_CITES)
            # VOD-XL-RS-01 (血狼 BV18yM26MEzE 0:14, 用户 11-13): floors 3–5 commit a plan with one 居民据点 when it fits
            plan, sg_note, sg_applied, sg_todo = settlement_goal_plan(r, g, ua_req if ua_applied else req, ctx, floor,
                                                                      plan)
            if sg_note:
                rnotes.insert(0, sg_note)
                transit_note += "; " + sg_note
            # VOD-ECON-GS-01 (收藏品方法_VOD综合 M1, 青岛萌香 BV1aqWa66EUV): floors 3–5 commit one 诡意行商 with cash
            kept = frozenset(c for c in _plan_visits(plan) if c in g.nodes and g.nodes[c].kind == K.SETTLEMENT) \
                if sg_applied else frozenset()
            plan, gs_note, gs_applied, gs_todo, gs_rec = strange_goal_plan(r, g, ua_req if ua_applied else req, ctx,
                                                                           floor, plan, vars, keep=kept)
            if gs_note:
                rnotes.insert(0, gs_note)
                transit_note += "; " + gs_note
            if gs_applied:
                sg_cites_extra.extend(STRANGE_GOAL_CITES)
            else:
                # VOD-TN-RISK-01 (特南辛罗 BV1f7WD6KEWG 三层 boss 败北): weak squad + low life → a 绿店 / 理想源 first
                plan, rk_note, rk_applied, rk_todo, rk_rec = boss_risk_plan(r, g, ua_req if ua_applied else req, ctx,
                                                                            floor, plan, vars, keep=kept)
                if rk_note:
                    rnotes.insert(0, rk_note)
                    transit_note += "; " + rk_note
                if rk_applied:
                    sg_cites_extra.extend(TN_RISK_CITES)
                if rk_rec:
                    gs_rec = rk_rec
                if rk_todo:
                    gs_todo = rk_todo if not gs_todo else gs_todo + "; " + rk_todo
            rec = commit_record(g, plan, req, ctx, floor, vars.get("ap"), rnotes, "")
            if gs_rec:
                rec["strange_goal"] = gs_rec
            rec["announce"] = (f"本层重新规划({fwhy}): " if fwhy else "") + rec["line"]
            brief = MP.floor_brief(ctx, floor, vars)                     # 宏观规划 (用户 2026-11-12)
            if floor == 1:
                hint = civ_guide.floor1_hint(ctx, sum(n.kind == K.UNKNOWN_SECRET for n in g.nodes.values()))
                if hint:
                    brief.insert(0, hint)
            todo = [f"{t}" for t, ok, _tg in MP.checklist(ctx, floor, vars) if ok is False]
            if sg_todo:
                todo.insert(0, sg_todo)
            if gs_todo:
                todo.insert(0, gs_todo)
            if brief or todo:
                rec["macro"] = {"brief": brief, "todo": todo}
                rec["announce"] += "".join(chr(10) + "    " + b for b in brief[:3]) + (
                    chr(10) + "    清单未达成: " + "; ".join(todo[:5]) if todo else "")
            memo[f"flags.{FLOOR_PLAN_FLAG}"] = rec
            transit_note += (f"; {fwhy} → 重新规划(R-F-91)" if fwhy else "; 已定本层规划(R-F-91)")
    if getattr(ctx, "llm_active", False):
        from .llm_decision import select_route
        try:
            req = _model_items(req)
            selected, gaps = select_route(g, view, ctx, req, plan, page, ordinary_exit=ordinary_exit)
        except Exception as exc:
            return stop(f"路线决策已暂停。{exc}", "LLM", ["R-F-91"])
        if gaps:
            return _map_gap_action(page, view, ctx, floor, g, gaps)
        if selected is not plan:
            plan = selected
            if ordinary_exit and selected.end == "exit":
                req, vars, hp, jw_relaxed = exit_req, exit_vars, exit_hp, False
            old = memo.get(f"flags.{FLOOR_PLAN_FLAG}") or st.flags.get(FLOOR_PLAN_FLAG) or {}
            rec = commit_record(g, plan, req, ctx, floor, vars.get("ap"), [ctx.llm_route["why"]], "")
            if old.get("macro"):
                rec["macro"] = old["macro"]
            rec["announce"] = "模型选择路线 "+rec["line"]
            memo[f"flags.{FLOOR_PLAN_FLAG}"] = rec
            transit_note = "模型按本层资源和攻略重新选路"
    try:
        lines = r.explain(g, plan)
    except Exception:
        lines = []
    memo["floor.plan_lines"] = lines[:40]
    # user 2026-11-11 17:20 (R-SH-32 / R-SH-33): the shops this plan still visits + its move-item hops, so the shop
    # policy can keep money for a later shop and knows which move items the floor still needs
    try:
        memo["flags.plan_ahead"] = {
            "floor": floor,
            "end": plan.end, "confirmed_exit": plan.exit in g.nodes and g.nodes[plan.exit].kind in CONFIRMED_EXIT_KINDS,
            "ap_left": plan.ap_left, "reserve_ap": req.reserve_ap,
            "origin": list(g.player), "step": ctx.step,
            "shops": [{"kind": g.nodes[lg.dst].kind.value, "cell": list(lg.dst)} for lg in plan.legs
                      if lg.purpose == "visit" and lg.dst in g.nodes
                      and g.nodes[lg.dst].kind in (K.STRANGE_SHOP, K.SECRET_SHOP)],
            "items": dict(plan.item_uses or {}),
            # VOD-PM-EC-01: every node the plan still visits, in order (the last shop counts the ingots after it)
            "visits": [{"kind": g.nodes[lg.dst].kind.value, "cell": list(lg.dst), "purpose": lg.purpose}
                       for lg in plan.legs if lg.purpose in ("visit", "exit") and lg.dst in g.nodes][:40],
            # WIN-EV-BUTTON: how every remaining leg moves (walk / item) — 大红按钮 is fine once the rest is walk-only
            "legs": shop_plan_legs(req, plan.legs)}
        fp_now = memo.get(f"flags.{FLOOR_PLAN_FLAG}") or (st.flags or {}).get(FLOOR_PLAN_FLAG)
        sgo = fp_now.get("strange_goal") if isinstance(fp_now, dict) and fp_now.get("floor") == floor else None
        if isinstance(sgo, dict) and isinstance(sgo.get("cash_goal"), int):       # VOD-ECON-GS-01
            memo["flags.plan_ahead"]["strange_cash_goal"] = int(sgo["cash_goal"])
    except Exception:                                   # noqa: BLE001 - an extra memo never blocks the route
        pass
    gd = ghost_map_check(g, plan, ctx, floor, vars, lines)                 # 一层鬼图 (R-F-69, route_nodes chunk 3)
    if gd is not None:
        # A confirmed route already answers the low-yield prompt. Keep
        # the warning, never turn it into a reset or a different route.
        if not _agent_kept_route(ctx, plan):
            return gd
        memo.update(gd.memo)
        transit_note += "；一层有效节点少，模型已确认沿本局出口路线继续"
    sl = stop_loss_check(g, plan, ctx, floor, vars)                        # v10 LR1-STOPLOSS (ask once per floor)
    if sl is not None:
        return sl
    cites = ["R-F-01", "R-F-03", "R-F-10", "DESIGN§7.5"] + (["LRG-18"] if forced_cells else []) \
        + (list(SETTLEMENT_GOAL_CITES) if sg_applied else []) + sg_cites_extra
    # _triage G6 (MB2-188 / MR3-mb_long-015 / mb_tutorials-027 / nodes-029; playbook R2 #78): 小八界 by expected value —
    # only when the walk/item plan has nothing left to visit (or no route at all)
    cxb = _cxb.evaluate(view, ctx, floor, page, vars)   # VOD-LS-XBJ-CAVE-01 (凉笙 BV1VA8a6xE93 29:42–30:18)
    if cxb.get("ok"):
        pos, land = cxb["pos"], cxb["landing"]
        rel = (land[0] - pos[0], land[1] - pos[1])
        choices = [n for n in view.nodes if n.source == "view" and n.rel == rel and n.kind == K.UNKNOWN_SECRET]
        if len(choices) == 1:
            node = choices[0]
            action = _act(page, ActKind.SELECT_NODE, xy=node.xy) if node.xy else None
            if action and action.target == K.UNKNOWN_SECRET.value:
                if not (item_verified(ctx, "小八界", page.hud) or
                        (memo.get("loaded_verified") and memo.get("loaded_item") == "小八界")):
                    detour = start_move_mode(page, "小八界", f"四节点消耗螺旋: {cxb['why']}", cxb["cites"],
                                             memo={**memo, "flags.bagua_planned": floor})
                else:
                    cell = [g.player[0] + rel[0], g.player[1] + rel[1]]
                    data = dict(cell=cell, dst=cell, final=True, kind=node.kind.value, label=node.label, mode="小八界",
                                stage="select", purpose="visit", expect_go="加工品前往", expect_cost=0,
                                cave_entry=st.floors[str(floor)].entered_step, box_before=st.box_count,
                                cites=cxb["cites"], why=cxb["why"])
                    detour = act(action, cxb["why"], cxb["cites"], memo=dict(memo),
                                 pending=Pending("hop", target=node.label, data=data, ttl=3), expect=Expect(kinds=[PageKind.MAP]))
                if not model_compare:
                    return detour
                ctx.agent_detour = detour
    if cxb.get("why") and floor == _cxb.CAVE_FLOOR:
        memo["flags.cave_bagua_why"] = cxb["why"]
    weak = plan.end == "none" or not plan.legs or not any(lg.purpose == "visit" and (lg.value or 0) > 0
                                                          for lg in plan.legs)
    if weak and not bagua_last_ap_ok(plan, vars):
        weak = False                     # GR-EIGHT-LAST-AP (user 「Last AP only」, Q-RN-14): the exit leg comes first
    if weak and not getattr(ctx,"agent_detour",None):
        bg = bagua_eval(g, req, ctx, floor, vars)
        if bg.get("ok"):
            loaded = pe.norm(canon_item(st.loaded_item or "")) == pe.norm("小八界")
            if loaded and st.flags.get("bagua_planned") == floor:
                return stop(f"小八界已装载({bg['why']})。使用小八界的界面还没录过: 请你点一下使用(随机传到非作战节点), "
                            "我会把这一步记下来", "bagua use UI", ["MB2-188", "H-07"])
            detour = start_move_mode(page, "小八界", f"本层没有更值的路了 → 用小八界赌一把({bg['why']})",
                                     ["MB2-188", "R2#78"], memo={**memo, "flags.bagua_planned": floor})
            if not model_compare:
                return detour
            ctx.agent_detour = detour
    if plan.end == "none" or not plan.legs:
        # 9. no plan → hunt check / STOP (never the exhaust button, never abandon)
        ap = vars.get("ap")
        hunt_ok, hwhy = hunt_allowed(floor, ctx, vars)
        if plan.end == "hunt" or (ap is not None and ap <= 0):
            return stop(f"本层行动力已用完/计划是追猎({hwhy})。下一步会被追猎(战斗由你来)。", "hunt",
                        ["R-F-30", "R-F-33", "H-03"])
        extra = "; ".join(vars.get("_req_notes") or [])
        try:
            help_txt = no_route_help(g, req, ctx, floor)                   # R-F-90 ③: make the stop actionable
        except Exception:                                                  # noqa: BLE001
            help_txt = ""
        return stop("没有可行路线到出口: " + "; ".join(plan.notes or ["?"]) + (f" ({extra})" if extra else "")
                    + "。不会自己放弃本局(R-F-69), 也不按直接耗尽行动力(H-03), 请决定。"
                    + (f" {help_txt}" if help_txt else ""),
                    "no plan", ["R-F-69", "R-F-10", "R-F-90"] + (["R-F-30"] if not hunt_ok else []))
    return _execute_plan(page, view, ctx, memo, g, req, plan, vars, floor, cites, forced_cells,
                         transit_note, hp, jw_relaxed, xh005_cell)


def _map_gap_action(page, view, ctx, floor, g, gaps):
    st, hud = ctx.state, page.hud
    reason = " ".join(gaps)
    key = f"llm_scan_{floor}_{g.player[0]}_{g.player[1]}"
    # Checking a move's durability or panning the map cannot read
    # stage names. Give the panel scout its own attempt per position.
    detail_key = key + "_details"
    coverage = (getattr(ctx, "llm_map", None) or {}).get("coverage", {})
    if gaps and all(gap.startswith("当前行动力缺失") for gap in gaps):
        # Panning/reopening the floor cannot repair a covered or stale AP.
        # A retry only observes the UI; the next turn must verify AP anew.
        fm = st.floors.get(str(floor))
        ap_key = key + "_ap_" + str(len(fm.visited_order) if fm else 0)
        if not st.counters.get(ap_key):
            return wait(reason + " 等待行动力显示稳定后重读。", ["R-F-91"], n=1,
                        memo={"counters."+ap_key: 1})
        return stop("行动力复核未通过，未移动。", "LLM AP", ["R-F-91"])
    checked = (st.flags.get(f"link_cov_f{floor}") is True
               or (coverage.get("topology_verified") and coverage.get("view_agrees")
                   and coverage.get("topology_source") == "view" and not coverage.get("offscreen")))
    if (("侦察报告仍有节点没读全" in reason or "没读到关卡名" in reason)
            and checked and not st.counters.get(detail_key)):
        delta = _survey(page, ctx)
        return act(tool_action(page, ActKind.SCOUT, delta=delta), reason, ["R-F-91"],
                   memo={"counters."+detail_key: 1})
    if "收藏品总数" in reason:
        a = next((a for a in page.actions if a.kind == ActKind.OPEN_RELICS), None)
        total = getattr(hud,"relic_count",None)
        # A second pass is useful after a partial scroll. Repeating
        # the same incomplete inventory must not spend map retries.
        audit = f"{key}_relics_{total}_{len(set(st.relics))}"
        if a and total is not None and not st.counters.get(audit):
            return act(a, reason, ["H-11"], memo={"counters."+audit:1, "flags.relic_audit_active": True,
                       "flags.relic_audit_at":[floor,total], "flags.relic_audit_pages":[]})
        return stop(reason, "LLM inventory", ["H-11"])
    if "零件箱" in reason:
        key += f"_box_{st.box_count}_{'full' if view.offscreen_count == 0 else 'partial'}"
    elif "移动件剩余" in reason:
        key += "_charges"
        if any(p.name == "重弹簧" and p.uses_left is None for p in st.parts or []):
            key += "_spring_overlap"
    count = st.counters.get(key, 0)
    if count < 2:
        if "移动件剩余" in reason:
            d = start_move_mode(page, WALK_ROW, reason, ["R-F-91"], memo={"counters."+key: 1})
            if d.pending:
                d.pending.data["scan"] = True
            return d
        if "零件箱" in reason and not st.flags.get(f"parts_cmd_failed_f{floor}"):

            return act(Action(kind=ActKind.OPEN_BOX,label="复核零件箱",target="parts",script="parts",
                              safety=Safety.OK), reason, ["R-F-91"], memo={"counters."+key: 1})
        tool = ActKind.SCOUT if "没读到关卡名" in reason and count else ActKind.MAPSCAN
        return act(tool_action(page, tool), reason, ["R-F-91"], memo={"counters."+key: 1})
    return stop("补读后仍有信息不全，暂停移动。"+reason, "LLM map", ["R-F-91"])


def _execute_plan(page, view, ctx, memo, g, req, plan, vars, floor, cites, forced_cells,
                  transit_note="", hp=None, jw_relaxed=False, xh005_cell=None):
    st, cfg, hud, r = ctx.state, ctx.config, page.hud, _route()
    direct_walk = cfg.direct_multi_step_walk and not getattr(req, "revisit_penalty", 0)
    hop = r.next_hop(g, plan, view, direct_multi_step_walk=direct_walk)
    if hop is None:
        n = int(st.counters.get("hop_none", 0))
        if view.zoomed and n == 0:
            return act(fixed_action(page, ActKind.ZOOM_OUT), "下一步的节点没有可点的坐标, 先缩小", ["DESIGN§7.6"],
                       memo={"counters.hop_none": 1})
        if n <= 1:
            return act(fixed_action(page, ActKind.LOCATE), "下一步的节点不在画面上, 定位后重试", ["DESIGN§7.6"],
                       memo={"counters.hop_none": 1})
        return stop("下一步的目标在画面上找不到安全的点击坐标", "no hop xy", ["DESIGN§7.6", "H-08"],
                    memo={"counters=hop_none": 0})
    if st.counters.get("hop_none"):
        memo["counters=hop_none"] = 0
    # 10. mode check (H-09); `memo` may carry a verification made on THIS page (move_mode flow just finished)
    just = memo.get("loaded_verified") is True
    if hop.mode == "walk":
        hud_mode = hud.move_mode if hud is not None else None
        if just:
            # a HUD lag accepted by the re-opened panel (TEST_REPORT §6.2) must not restart the move_mode flow
            walk_ok = memo.get("loaded_item") is None and (hud_mode != "item" or memo.get("flags.hud_lag") == WALK_ROW)
        else:
            lag_walk = (st.flags.get("hud_lag") == WALK_ROW and st.loaded_verified_step is not None
                        and not st.loaded_item)
            walk_ok = hud_mode == "walk" or lag_walk or (hud_mode is None and not st.loaded_item
                                                         and st.move_mode == "walk")
        if not walk_ok:
            return start_move_mode(page, WALK_ROW, "下一跳是步行, 但当前装载着加工品/装载状态不明: 先切回徒步(R-F-59)",
                                   ["R-F-59", "R-F-50"])
    else:
        if just:
            ok_item = pe.norm(canon_item(memo.get("loaded_item") or "")) == pe.norm(canon_item(hop.mode))
        else:
            ok_item = item_verified(ctx, hop.mode, hud)
        if not ok_item:
            return start_move_mode(page, hop.mode, f"下一跳用「{hop.mode}」, 先在面板核对装载(H-09)",
                                   ["R-F-53", "R-F-54"])
    # 11. select the hop target
    gn = g.nodes.get(hop.target)
    if gn and gn.kind in (K.BATTLE, K.EMERGENCY, K.UNKNOWN_OMINOUS, K.BOSS, K.SETTLEMENT) and not gn.visited:
        from bfpilot import plank_appraisal
        scan = plank_appraisal.request(page, ctx, hop.target)
        if scan is not None:
            return scan
    label = gn.label if gn is not None else "?"
    kind = gn.kind.value if gn is not None else None
    a = _act(page, ActKind.SELECT_NODE, xy=hop.xy) or Action(
        kind=ActKind.SELECT_NODE, label=f"选 {label}", target=label, xy=tuple(hop.xy),
        script=f"tap {hop.xy[0]},{hop.xy[1]}; ready 3", safety=Safety.OK,
        meta={"cell": list(hop.target), "kind": kind, "xy_source": hop.xy_source})
    leg = hop.leg
    val = plan.value
    notes = list(vars.get("_req_notes") or [])
    rnote, rmemo = civ_report_note(ctx, floor, vars)
    if rnote:
        notes.insert(0, rnote)
        memo.update(rmemo)
    dnote, dmemo = utopia_display_note(ctx, floor, g)
    if dnote:
        notes.insert(0, dnote)
        memo.update(dmemo)
    why = (f"计划: {plan.end}, 价值{val:g}, 用{plan.ap_used}行动力剩{plan.ap_left}; 下一步 {leg.mode} → {label}"
           f"({'到达' if hop.final else '途经'}, 目的 {leg.purpose}){transit_note}"
           + (f" [{'; '.join(notes)}]" if notes else ""))
    if plan.end == "agent":
        why = ctx.llm_route["why"]
    utopia_hop = tuple(hop.target) in (vars.get("_utopia_cells") or ())
    if hp is not None and hp.preferred:
        cites = cites + ["CC-03", "CIV-82"]
    if jw_relaxed:
        cites = cites + ["VOD-JW-XH-002"]
    if xh005_cell is not None and xh005_cell in (getattr(req, "hunt_requires", None) or ()) and plan.end == "hunt":
        cites = cites + XH005_CITES          # 金乌 BV1xhHu6bEy3 3:24 + MR-012: 一层腿多, 尽头 = 必经停靠点
    data = {"cell": list(hop.target), "mode": hop.mode, "expect_go": hop.expect_go, "expect_cost": hop.expect_cost,
            "final": hop.final, "kind": kind, "label": label, "stage": "select", "purpose": leg.purpose,
            "dst": list(leg.dst), "why": why, "cites": cites, "leg_value": leg.value, "utopia": utopia_hop,
            "forced_battle": tuple(hop.target) in forced_cells or tuple(leg.dst) in forced_cells}
    if hop.mode == "walk" and tuple(hop.target) in (vars.get("_battle_before_encounter") or ()):
        data["battle_before_encounter"] = True
    _rng = vars.get("_utopia_range_cells")
    data["in_utopia_range"] = (tuple(hop.target) in _rng or utopia_hop) if _rng else None   # v10 UT-12
    if data["in_utopia_range"] is False and vars.get("_utopia_partial_range"):
        data["in_utopia_range"] = None
    if hop.final and kind == K.DEAD_END.value and leg.purpose == "visit":
        data["prayer_visit"] = True          # 险路尽头 for 谒日之祈 only (CC-05): _dead_end leaves it afterwards
    alts = [Alternative(label=s, why_not="分数更低") for s in (plan.alternatives or [])[:3]]
    return act(a, why, cites, score=val, alternatives=alts,
               pending=Pending("hop", target=label, data=data, ttl=3),
               expect=Expect(kinds=[PageKind.MAP]))


# ----------------------------------------------------------------------------------------------------------
# R-F-91 committed floor plan (user 2026-11-11 20:25 「每进入新的一层，你都能看到全部的节点 … 你要看所有节点，再根据
# 你有的零件参考攻略规划出最优路线，而不是走一步看一步」) and R-F-90 reveal fallback (LRG #43)
# ----------------------------------------------------------------------------------------------------------
FLOOR_PLAN_FLAG = "floor_plan"
REVEAL_KINDS = (K.UNKNOWN_SECRET, K.UNREAD, K.UNSEEN)
REVEAL_WHY = "可能是安全的角落(+2行动力) / 秘境行商(卖移动件) / 出口"


def _ck(c) -> str:
    return f"{c[0]},{c[1]}"


def _item_totals(items) -> dict:
    out: dict = {}
    for i in items:
        out[i.name] = out.get(i.name, 0) + int(i.uses_left or 0)
    return out


def other_part_snapshot(ctx: T.Ctx) -> list:
    # Movement charges are reconciled per executed hop in follow_committed.
    # Include unmodelled parts and 小八界 so acquiring or losing them prompts a fresh comparison.
    entries = []
    for p in ctx.state.parts or ():
        spec = T.MOVE_ITEMS.get(canon_item(p.name))
        if spec is None or spec.pattern == "random":
            entries.append([p.name, p.category, p.value, p.uses_left])
    return sorted(entries, key=lambda row: tuple(map(str, row)))


def plan_snapshot(g: FloorGraph, req: PlanRequest) -> dict:
    """What the committed plan was computed from: unvisited node labels, move items, forbidden cells, exits."""
    growth = getattr(req, "growth", None)
    return {"growth_copies": growth.copies if growth else 0,
            "labels": {_ck(c): gn.label for c, gn in sorted(g.nodes.items()) if c != g.player and not gn.visited},
            "items": _item_totals(req.items),
            "forbidden": sorted(_ck(c) for c in req.forbidden if c in g.nodes),
            "exits": sorted(_ck(c) for c in req.exits)}


def floor_plan_line(g: FloorGraph, plan: RoutePlan, ap: Optional[int], notes: list) -> str:
    """「本层规划: A → B → 险路尽头，用 5/6 行动力，剩 1 换希望；理由 …」"""
    parts = []
    for lg in plan.legs:
        gn = g.nodes.get(lg.dst)
        lab = f"{gn.label if gn is not None else '?'}({lg.dst[0]},{lg.dst[1]})"
        parts.append(lab if lg.mode == "walk" else f"「{lg.mode}」{lab}")
    if plan.end == "hunt":
        parts.append("追猎")
    tail = {"exit": "", "hunt": "(本层追猎: hunt_policy 允许)", "reveal": "(先揭开未知节点再定)"}.get(plan.end, "")
    total = ap if isinstance(ap, int) else plan.ap_used + plan.ap_left
    why = "; ".join((s if len(s) <= 48 else s[:47] + "…") for s in (str(n) for n in (notes or [])[:3]))
    return (f"本层规划: {' → '.join(parts) or '(原地)'}{tail}，用 {plan.ap_used}/{total} 行动力，剩 {plan.ap_left}"
            f"，价值 {plan.value:g}" + (f"；理由: {why}" if why else ""))


def commit_record(g: FloorGraph, plan: RoutePlan, req: PlanRequest, ctx: T.Ctx, floor: Optional[int],
                  ap: Optional[int], notes: list, announce: str) -> dict:
    a = int(ap) if isinstance(ap, int) else int(req.ap)
    legs = []
    for lg in plan.legs:
        a -= lg.ap
        gn = g.nodes.get(lg.dst)
        legs.append({"mode": lg.mode, "dst": list(lg.dst), "path": [list(c) for c in lg.path],
                     "purpose": lg.purpose, "ap_after": a, "label": gn.label if gn is not None else "?"})
    rec = {"floor": floor, "step": ctx.step, "start": list(g.player), "ap": int(ap) if isinstance(ap, int) else req.ap,
           "legs": legs, "end": plan.end, "exit": list(plan.exit) if plan.exit is not None else None,
           "value": plan.value, "ap_used": plan.ap_used, "ap_left": plan.ap_left,
           "line": floor_plan_line(g, plan, ap, notes), "reasons": [str(n) for n in (notes or [])[:6]],
           "announce": announce}
    if isinstance(getattr(ctx.state, "ingots", None), int):
        rec["cash"] = int(ctx.state.ingots)            # VOD-MZ-RT-01: a later sale that reaches the 绿店 goal re-plans
    rec["other_parts"] = other_part_snapshot(ctx)
    rec.update(plan_snapshot(g, req))
    growth = getattr(req, "growth", None)
    if growth and legs:
        cash_left = growth.cash
        total_paid = 0
        prayer_cost = 0
        visited = set()
        total_toll = 0
        for leg in legs:
            path = [tuple(c) for c in leg["path"]] or [tuple(leg["dst"])]
            toll = growth.policy_toll(req, visited, path, cash_left)
            if toll:
                leg["policy_ingots_paid"] = toll
                total_toll += toll
            cash_left, paid = growth.move(cash_left - toll, leg["mode"])
            visited.add(tuple(leg["dst"]))
            total_paid += paid
            if (0 < growth.reserve <= cash_left and leg["purpose"] == "visit"
                    and tuple(leg["dst"]) in req.visit_exits and not prayer_cost):
                prayer_cost = growth.reserve
                cash_left -= prayer_cost
                leg["prayer_paid"] = prayer_cost
            leg.update(cash_after=cash_left, growth_paid=paid, growth_appraisal=3 * total_paid)
        summary = f"生逝 ×{growth.copies}，{len(legs)} 次移动共扣 {total_paid} 锭，估价 +{3 * total_paid}，预计现金 {cash_left}"
        if total_toll:
            summary += f"，改良方针另扣 {total_toll} 锭"
        if prayer_cost:
            summary += f"，中途谒日之祈另付 {prayer_cost} 锭"
        elif (growth.reserve > cash_left and plan.exit in g.nodes and g.nodes[plan.exit].kind == K.DEAD_END):
            summary += f"，到险路尽头还差 {growth.reserve - cash_left} 锭付谒日之祈"
        rec["line"] += "；" + summary
        rec["announce"] += "；" + summary
    return rec


def strange_goal_cash_change(ctx: T.Ctx, g: FloorGraph, fp: dict, floor: Optional[int], cash: Optional[int]
                             ) -> Optional[str]:
    """VOD-MZ-RT-01 (绵阳怪兽 BV1i8Wa6LE4k 2:03:48: 四层黄店卖完板藤后 91–103 锭, 3 步外的诡意行商已经不在规划里, 带 103 锭出层;
    解说 1:31:02 「先打俩紧急…然后进入绿商店」): the committed plan has no 诡意行商 (VOD-ECON-GS-01 did not take it, e.g. the
    cash was short at commit time) and the cash on hand now reaches the 进绿店 target → the money is new information:
    re-plan (the goal search then sees the new cash).  None = no change worth a re-plan."""
    cfg = pe.pd_get(ctx.pd, "route_hints.strange_shop_goal.replan_on_cash", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    if not isinstance(cash, int) or not isinstance(fp.get("cash"), int) or cash <= int(fp["cash"]):
        return None
    if isinstance(fp.get("strange_goal"), dict):
        return None                                     # the plan already holds its 诡意行商
    on, _why = strange_goal_active(ctx, floor)
    if not on:
        return None
    if any(gn.kind == K.STRANGE_SHOP and gn.visited for gn in g.nodes.values()):
        return None                                     # this floor's 诡意行商 is done (VOD-ECON-GS-01 ✓)
    if not any(gn.kind == K.STRANGE_SHOP and not gn.visited and c != g.player for c, gn in g.nodes.items()):
        return None
    planned = {tuple(lg.get("dst") or ()) for lg in fp.get("legs") or [] if lg.get("purpose") == "visit"}
    if any(c in planned for c, gn in g.nodes.items() if gn.kind == K.STRANGE_SHOP):
        return None
    target = strange_goal_money(ctx, floor, {"cash": cash})["target"]
    gain = int(cfg.get("min_gain", 30) or 0)
    if int(fp["cash"]) >= target or cash < target or cash - int(fp["cash"]) < gain:
        return None
    return f"现金 {fp['cash']}→{cash}(卖货后够进诡意行商目标 ≥{target}, VOD-MZ-RT-01)"


def follow_committed(r, g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int], ap: Optional[int],
                     cash: Optional[int] = None) -> tuple[Optional[RoutePlan], Optional[str], str]:
    """(replayed plan, None, progress) = keep following the committed plan; (None, why, '') = re-plan because new
    information changed it (why is logged); (None, None, '') = nothing committed for this floor."""
    if getattr(req, "black_pond", False):
        return None, "黑潭移动后重新读当前可见节点", ""
    fp = ctx.state.flags.get(FLOOR_PLAN_FLAG)
    if not isinstance(fp, dict) or fp.get("floor") != floor or not fp.get("legs") or not hasattr(r, "replay"):
        return None, None, ""
    legs = fp["legs"]
    pos = g.player
    start = tuple(fp.get("start") or ())
    ap0 = fp.get("ap")
    cands = ([(-1, ap0)] if pos == start else []) + [(i, lg.get("ap_after")) for i, lg in enumerate(legs)
                                                      if tuple(lg["dst"]) == pos]
    k, exp_ap, rest_from = None, None, None
    if cands:
        hit = [c for c in cands if ap is None or c[1] == ap]
        k, exp_ap = (hit or cands)[-1]
        rest_from = k + 1
    else:
        for i, lg in enumerate(legs):
            path = [tuple(c) for c in lg.get("path") or []]
            if lg["mode"] == "walk" and pos in path[:-1]:
                k, rest_from = i - 1, i
                before = legs[i - 1]["ap_after"] if i > 0 else ap0
                exp_ap = before - (path.index(pos) + 1) if isinstance(before, int) else None
                break
    if k is None:
        gn = g.nodes.get(pos)
        return None, f"我在 {gn.label if gn is not None else '?'}({pos[0]},{pos[1]}), 不在本层规划的路线上", ""
    changes = []
    if isinstance(ap, int) and isinstance(exp_ap, int) and ap != exp_ap:
        changes.append(f"行动力 {ap}(规划预计 {exp_ap})")
    done = {start} | {tuple(c) for lg in legs[:max(0, k + 1)] for c in ([lg["dst"]] + list(lg.get("path") or []))}
    if rest_from is not None and rest_from > k + 1:
        done.add(pos)
    snap = plan_snapshot(g, req)
    if other_part_snapshot(ctx) != fp.get("other_parts", []):
        changes.append("当前持有零件或估价变化")
    if snap["growth_copies"] != fp.get("growth_copies", 0):
        changes.append("生逝持有数变化")
    elif snap["growth_copies"] and isinstance(cash, int):
        expected = fp.get("cash") if k == -1 else legs[k].get("cash_after")
        if expected != cash:
            changes.append(f"生逝路线预计现金 {expected}，当前 {cash}")
    old_labels = fp.get("labels") or {}
    for key, lab in snap["labels"].items():
        cell = tuple(int(x) for x in key.split(","))
        if cell in done:
            continue
        old = old_labels.get(key)
        if old is None:
            changes.append(f"新看到 {lab}({key})")
        elif old != lab:
            changes.append(f"{old}({key})→{lab}")
    exp_items = dict(fp.get("items") or {})
    for lg in legs[:max(0, k + 1)]:
        if lg["mode"] != "walk" and lg["mode"] in exp_items:
            exp_items[lg["mode"]] -= 1
    exp_items = {n: u for n, u in exp_items.items() if u > 0}
    if {n: u for n, u in snap["items"].items() if u > 0} != exp_items:
        changes.append(f"移动件 {exp_items or '无'}→{snap['items'] or '无'}")
    old_f = {x for x in fp.get("forbidden") or [] if tuple(int(v) for v in x.split(",")) not in done}
    new_f = {x for x in snap["forbidden"] if tuple(int(v) for v in x.split(",")) not in done}
    if old_f != new_f:
        changes.append("可进节点变了(战斗判定/生命/规则): " + ", ".join(
            [f"禁{x}" for x in sorted(new_f - old_f)] + [f"解禁{x}" for x in sorted(old_f - new_f)]))
    if set(fp.get("exits") or []) != set(snap["exits"]):
        changes.append(f"出口 {fp.get('exits')}→{snap['exits']}")
    try:
        cc = strange_goal_cash_change(ctx, g, fp, floor, cash if cash is not None else getattr(ctx.state, "ingots", None))
    except Exception:                                   # noqa: BLE001 - an extra trigger never blocks the route
        cc = None
    if cc:
        changes.append(cc)
    if changes:
        return None, "新信息: " + "; ".join(changes[:5]), ""
    rest = [(lg["mode"], tuple(lg["dst"]), lg["purpose"]) for lg in legs[rest_from:]]
    if not rest:
        return None, "上一段规划已走完", ""
    rp = r.replay(g, req, rest)
    if rp is None:
        return None, "原规划剩下的路线走不通了", ""
    return rp, None, f"第 {rest_from + 1}/{len(legs)} 步"


def reveal_plan(r, g: FloorGraph, view: MapView, req: PlanRequest) -> Optional[RoutePlan]:
    """R-F-90 fallback: no plan reaches any exit and no hunt is allowed → walk to the cheapest reachable unrevealed
    node that may be an AP source / move-item shop / exit (template exits first), one leg, then re-plan."""
    if not hasattr(r, "walk_paths") or req.ap < 1:
        return None
    tmpl = _template_exit_cells(g, view)
    walks = r.walk_paths(g, g.player, set(req.forbidden) | set(req.impassable))
    cands = []
    for c, (cost, path) in walks.items():
        gn = g.nodes.get(c)
        if gn is None or gn.visited or c in req.forbidden or not path:
            continue
        if not (gn.kind in REVEAL_KINDS or (c in tmpl and gn.kind == K.UNKNOWN_OMINOUS)):
            continue
        if len(path) > req.ap:
            continue
        cands.append((0 if c in tmpl else 1, len(path), -float(req.values.get(c, 0.0)), c, cost, path))
    if not cands:
        return None
    _t, _n, negv, c, cost, path = min(cands)
    leg = T.Leg(mode="walk", src=g.player, dst=c, path=list(path), ap=cost, purpose="visit", value=-negv)
    why = f"没有确定能到的出口, 也不允许追猎 → 先揭开 {g.nodes[c].label}({c[0]},{c[1]})({REVEAL_WHY})"
    return RoutePlan(legs=[leg], exit=None, end="reveal", value=-negv, ap_used=cost, ap_left=req.ap - cost,
                     notes=[why + "(R-F-90)"], alternatives=[])


def no_route_help(g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int]) -> str:
    """R-F-90 / LRG #43 ③: what the user can do when no route reaches a confirmed exit."""
    r = _route()
    steps = r.unrestricted_steps(g, g.player) if r is not None and hasattr(r, "unrestricted_steps") else {}
    ex = [f"{g.nodes[c].label}({c[0]},{c[1]}) 至少 {steps.get(c, '?')} 步" for c in sorted(confirmed_exits(g, req))]
    items = _item_totals(req.items)
    hp = pe.pd_get(ctx.pd, f"hunt_policy.{floor}", {}) or {}
    can_ack = isinstance(hp, dict) and hp.get("allow") not in (False, None)
    opts = [f"现有行动力 {req.ap}; 画面上确认的出口: {'; '.join(ex) or '没有'}; 我按读到的移动件规划: {items or '无'}",
            "你可以: ① 零件箱里有我没读到的移动件(标准引擎/喷气背包…)就先装载或告诉我",
            (f"② 接受追猎(追猎战由你来打): `pilot.py state set flags.hunt_ack_f{floor}=true` 后再运行" if can_ack
             else f"② 第{floor}层 hunt_policy 不允许追猎, 要追猎请你接管本层"),
            "③ 你接管本层手动走"]
    return " | ".join(opts)


def effective_visits(g: FloorGraph, plan: RoutePlan) -> int:
    """Nodes the plan really visits that are not 空地 / 林间空地 / 羽瞰点 / unknown (「有效节点」, 白樱)."""
    n = 0
    for lg in plan.legs:
        gn = g.nodes.get(lg.dst)
        if lg.purpose == "visit" and gn is not None and gn.kind not in GHOST_MAP_IDLE_KINDS \
                and gn.kind not in EXIT_KINDS:
            n += 1
    return n


def forced_hunt_salvage(r: Any, g: FloorGraph, req: PlanRequest, ctx: T.Ctx, floor: Optional[int], vars: dict
                        ) -> Optional[RoutePlan]:
    """v10 P52 (user 11-12 22:40 「已经不可避免要追猎的时候，剩余行动力花在紧急等高收益节点上，不是走进不期再离开」):
    no plan reaches an exit and the AP is ≥1 → plan the leftover AP into valued non-不期 nodes (hunt at 0 AP; the hunt
    battle itself is the user's, H-04).  None when nothing valued is reachable."""
    ap = vars.get("ap")
    if r is None or not isinstance(ap, int) or ap < 1 or not (req.exits or {}):
        return None                                # no exit known at all: it may be unseen → still ask (R-F-69)
    vals = {c: v for c, v in (req.values or {}).items() if c in g.nodes and g.nodes[c].kind != K.ENCOUNTER}
    if not vals:
        return None
    p2 = None
    for zero in (True, False):                     # AP exactly 0 first; else the leftover is spent by the hunt anyway
        try:
            req2 = _set_req(req, exits={}, allow_no_exit=True, hunt_value=0.0, hunt_zero_ap=zero, values=vals,
                            safe_exits=None)
            p2 = r.plan(g, req2)
        except Exception:                          # noqa: BLE001
            p2 = None
        if p2 is not None and p2.legs:
            break
    if p2 is None or not p2.legs or not any(lg.purpose == "visit" and (lg.value or 0) > 0 for lg in p2.legs):
        return None
    return p2


def stop_loss_check(g: FloorGraph, plan: RoutePlan, ctx: T.Ctx, floor: Optional[int], vars: dict
                    ) -> Optional[Decision]:
    """v10 LR1-STOPLOSS (学习记录 §1; policy_data stop_loss_report_only): once per floor, after every node was read
    (scout coverage ✓): F2 without 黄店 / 实托邦 / 居民 / 据点, or F4–F5 without any shop → ask the user (攻略建议重开;
    the pilot never restarts itself, R-F-69)."""
    if floor not in (2, 4, 5):
        return None
    fl = ctx.state.flags or {}
    if fl.get(f"stop_loss_f{floor}_asked") or fl.get(f"scout_cov_f{floor}") is not True:
        return None
    rows = pe.pd_get(ctx.pd, "stop_loss_report_only", None) or []
    def maybe_shop(c, gn):
        merchants = ("secret_merchant",) if floor == 2 else ("secret_merchant", "strange_merchant")
        return gn.kind == K.UNKNOWN_SECRET and not gn.visited and any(
            possible_shop(c, ctx, floor, vars, merchant) for merchant in merchants)
    kinds = {gn.kind for gn in g.nodes.values()}
    if floor == 2:
        u = utopia_info(ctx, floor, g, None)
        if K.SECRET_SHOP in kinds or K.SETTLEMENT in kinds or u.present is True or u.source_cells \
                or any(gn.badge == "兽头" for gn in g.nodes.values()) \
                or any(maybe_shop(c, gn) for c, gn in g.nodes.items()):
            return None
        rule = next((str(x) for x in rows if "二层" in str(x)), "二层无黄店无邦无居民")
    else:
        if K.SECRET_SHOP in kinds or K.STRANGE_SHOP in kinds or any(maybe_shop(c, gn) for c, gn in g.nodes.items()):
            return None
        rule = next((str(x) for x in rows if "四五层" in str(x) or "商店" in str(x)), "四五层找不到商店")
    if "二层无黄店无邦无居民" not in rule and floor == 2:
        rule = "二层无黄店无邦无居民：" + rule
    if floor in (4, 5) and "四五层找不到商店" not in rule:
        rule = "四五层找不到商店：" + rule
    q = f"{rule}：攻略建议重开（R-F-69 不自己放弃）。继续这一局还是你来重开？"
    return stop(q, f"stop loss F{floor}", ["R-F-69", "stop_loss_report_only", "学习记录 §1"],
                memo={f"flags.stop_loss_f{floor}_asked": True})


def _agent_kept_route(ctx, plan):
    review = getattr(ctx, "llm_route", None) or {}
    return (getattr(ctx, "llm_active", False)
            and (getattr(ctx, "llm_session", None) or {}).get("mode") == "agent"
            and plan.end == "exit" and plan.ap_left >= 0 and bool(plan.legs)
            and isinstance(review, dict) and bool(re.fullmatch(r"R[1-9][0-9]*", str(review.get("choice")))))


def ghost_map_check(g: FloorGraph, plan: RoutePlan, ctx: T.Ctx, floor: Optional[int], vars: dict,
                    lines: Optional[list] = None) -> Optional[Decision]:
    """一层「鬼图」(白樱 BV1GdKk64Eo9 核心结论 1 / 一层图 2; R-F-69, stop_loss_report_only[0]): on the first look at a
    fully seen floor 1, the best plan with ≥5 AP reaches ≤2 有效节点 → STOP once and report the options.  The pilot
    never abandons the run; 一层追猎 stays off (hunt_policy.1) unless the user takes over."""
    if floor != 1 or plan.end == "none" or not plan.legs:
        return None
    st = ctx.state
    if st.flags.get("ghost_map_reported_f1") is not None:
        return None
    if any(gn.visited for c, gn in g.nodes.items() if c != g.player):
        return None
    if any(gn.kind == K.UNSEEN for gn in g.nodes.values()):
        return None                                   # the map is not fully seen yet: no judgement
    ap = vars.get("ap")
    if not isinstance(ap, int) or ap < GHOST_MAP_MIN_AP:
        return None
    n = effective_visits(g, plan)
    if n > GHOST_MAP_MAX_NODES:
        return None
    rule = next((x for x in (pe.pd_get(ctx.pd, "stop_loss_report_only", []) or []) if "鬼图" in str(x)), "一层鬼图")
    route_txt = " / ".join(str(x) for x in (lines or [])[:4])
    q = (f"一层可能是「鬼图」({rule}): {ap} 行动力的最好路线只能走 {n} 个有效节点(非空地)。"
         "我不会自己放弃本局(R-F-69)。可选: ① 照常走(再运行我就按这条路线走到出口); "
         "② 多打一场作战后让追猎「拼死一搏」(白樱; hunt_policy.1 现在不允许一层追猎, 要这么打请你接管本层); "
         "③ 重开只能由你自己决定、自己操作。" + (f" 路线: {route_txt}" if route_txt else ""))
    return stop(q, "ghost map floor 1", ["R-F-69", "stop_loss_report_only", "白樱 BV1GdKk64Eo9"],
                memo={"flags.ghost_map_reported_f1": n})


def plan_for_display(page: Page, ctx: T.Ctx, *, graph_sink=None, context_sink=None) -> tuple[Optional[RoutePlan], list[str]]:
    view = page.payload
    r = _route()
    if not isinstance(view, MapView) or r is None:
        return None, ["不是地图页或 route 不可用"]
    floor = cur_floor(ctx, page)
    mem = floor_mem(ctx, floor) or FloorMemory(floor=floor or 0)
    cave_view = floor == 7 and ctx.state.floor_name == "未萌生的摇篮" and view.player_xy and not view.marker_missing
    visible_mem = _pond_memory(view, mem) if cave_view else mem
    anchor = r.anchor_view(view, visible_mem)
    if anchor is None:
        return None, ["定位失败"]
    g = r.build_graph(view, visible_mem, anchor, doors_teleport=ctx.config.doors_teleport)
    vars = map_vars(ctx, g, page)
    req = build_request(g, view, ctx, page=page, vars=vars)
    plan, req, _ = _relax_order_if_stranded(g, req, r.plan(g, req), vars)
    lines = list(r.explain(g, plan))
    if context_sink is not None:
        from .llm_decision import route_packet
        req = _model_items(req)
        if not plan.legs and getattr(req,"hunt_last_kinds",None):
            req = _set_req(req,hunt_last_kinds=None)
            plan = r.plan(g,req)
        ordinary_exit = None
        if (plan.end == "hunt" and floor in (1,2) and ctx.state.target_ending == "I"
                and squad_profile(ctx) == CIV and ctx.state.flags.get(f"hunt_ack_f{floor}") is not True
                and getattr(vars.get("_hunt_pref"),"preferred",False)):
            exit_vars = dict(vars,_hunt_pref=HuntPref(),hunt_preferred_this_floor=False,ap_low_rule_off=False)
            exit_req = _model_items(_set_req(build_request(g,view,ctx,page=page,vars=exit_vars),allow_no_exit=False))
            ordinary_exit = (r.plan(g,exit_req),exit_req)
        context_sink.update(route_packet(g, view, ctx, req, plan, page, preview=True,ordinary_exit=ordinary_exit)[0])
    if graph_sink is not None:
        graph_sink.update(player=g.player, nodes=[
            dict(cell=cell,label=node.label,kind=node.kind.value,visited=node.visited,known=node.known)
            for cell,node in sorted(g.nodes.items())],
            edges=[[cell,dst] for cell,targets in sorted(g.adj.items()) for dst in sorted(targets) if cell < dst])
    steps = _bfs_steps(g)
    for c, v in sorted(req.values.items(), key=lambda kv: -kv[1])[:12]:
        _v, why = node_value_why(g.nodes[c], ctx, vars=vars, steps=steps.get(c))
        lines.append(f"  值 {g.nodes[c].label}{c}: {v:g} ({why})")
    if req.forbidden:
        lines.append("  禁入: " + ", ".join(f"{g.nodes[c].label}{c}" for c in sorted(req.forbidden) if c in g.nodes))
    for k, v in floor_checklist(ctx).items():
        lines.append(f"  清单 {k}: {v}")
    return plan, lines


def floor_checklist(ctx: T.Ctx) -> dict[str, Optional[bool]]:
    v = map_vars(ctx)
    floor = v.get("floor")
    items = pe.pd_get(ctx.pd, f"floor_checklists.{floor}", []) or []
    st = ctx.state
    mem = floor_mem(ctx, floor)
    names = [p.name for p in st.parts]
    box_free = v.get("box_free")
    out: dict[str, Optional[bool]] = {}
    for it in items:
        val: Optional[bool] = None
        if "战" in it and "打了" in it:
            val = (mem.battles_done if mem is not None else 0) >= 2
        elif it.startswith("现金"):
            need = 5 if (st.squad_name or "").startswith("多边") else 20
            val = None if v.get("cash") is None else v["cash"] >= need
        elif "移动件" in it:
            val = bool(carried_items(ctx))
        elif "零件箱空" in it or "零件箱留空" in it:
            m = re.search(r">=(\d+)", it)
            val = None if box_free is None else box_free >= int(m.group(1) if m else 1)
        elif "玉米" in it:
            val = sum(1 for n in names if "玉米" in n) >= 2
        elif "腿" in it:
            items_ = carried_items(ctx)
            legs = v.get("legs") or 0
            fullmap = any(T.MOVE_ITEMS[n].pattern == "any" for n, _ in items_)
            val = legs >= 2 and fullmap
        elif "精二主C" in it or "主C或机械师" in it:
            val = v.get("main_c_e2") if v.get("main_c_e2") is not None else v.get("has_e2_carry")
            if "机械师" in it and v.get("mech_e2"):
                val = True
        elif "指挥" in it:
            cl = v.get("command_level") or st.command_level
            val = None if cl is None else cl >= 3
        elif re.search(r"≥(\d+)人", it):                    # route_nodes chunk 5: 三层 boss 前 ≥6 人(含应急临时)
            n = boss_team_size(ctx)
            val = None if n is None else n >= int(re.search(r"≥(\d+)人", it).group(1))
        elif "生命" in it:
            if pe.USER_LIFE_PREFS_OFF_ON and "护盾" not in it:
                continue                  # GR-LIFE-PREFS (user 「Drop them too」): the F3 「生命>=8」 item is dropped
                #                           (the F5 「生命+护盾 ≥41」 熄日 line is not a plain life item → kept)
            val = None if st.life is None or st.life_stale else st.life >= 8
        out[it] = val
    for text, ok, tag in MP.checklist(ctx, floor, v):                   # 宏观规划清单 (用户 2026-11-12)
        out[f"宏观 {text} [{tag}]"] = ok
    return out


# ----------------------------------------------------------------------------------------------------------
# special events (POLICY §7, R-F-20..22, R-F-65/66, R-N-*)
# ----------------------------------------------------------------------------------------------------------
SAFE_CORNER_ALIASES = {"高级配给券": ["查看无人机"], "+2行动力": ["抚摸静止的小动物"], "零件箱+1": ["整理行囊"],
                       "目标生命上限+3": ["坐下休息"], "+3希望": ["向泉水许愿"], "可携带+1": ["采样金色泉水"],
                       "尝试发出求援信号(存券)": ["尝试发出求援信号"]}
SAFE_CORNER_EFFECT = {"高级配给券": "配给券", "+2行动力": "2行动力", "零件箱+1": "零件箱容量+1",
                      "目标生命上限+3": "3目标生命值上限", "+3希望": "3希望", "可携带+1": "可携带干员+1"}
SLEEP_PREF = ["进入神秘空间", "抚摸小狗的脑袋", "安静观察", "拾起松鼠落下的橡实", "目送豹子们远去", "闭眼感受", "帮忙采摘"]
SLEEP_NEVER = ["触碰图案", "四处看看"]
FOG_COLORS = {"橙": "orange", "蓝": "blue", "紫": "purple", "绿": "green", "金": "gold", "红": "red"}
SACRIFICE_PREF = ["报废轮子", "报废假肢", "标准引擎", "鸣笛", "紧急逃生座椅", "气垫底座", "试作外骨骼", "重弹簧",
                  "小八界", "力反馈方向盘"]


def _opt(ev: EventPage, cands: list[str]) -> Optional[EventOption]:
    return pe.find_option(ev.options, cands)


def _single(ev: EventPage) -> Optional[EventOption]:
    if len(ev.options) == 1 and not pe.is_battle_option(ev.options[0], []) and not pe.forbidden_rule(ev.options[0].title):
        return ev.options[0]
    return None


def special_choice(ev: EventPage, ctx: T.Ctx) -> Optional[tuple[Optional[str], str, list[str]]]:
    r = _special(ev, ctx)
    return None if r is None else r[:3]


def special_event(page: Page, ev: EventPage, ctx: T.Ctx) -> Optional[Decision]:
    """Decision for the special titles, or None when `ev` is not one of them."""
    r = _special(ev, ctx)
    if r is None:
        return None
    title, reason, cites, memo = r
    if title is None and memo and memo.get("_exit_event"):
        return _leave_dead_end(page, ev, ctx, reason, cites)
    if title is not None and not ({"BUG-YY-05", "VOD-MG-EV-01"} & set(cites or [])):
        # (溯源 decided by _portal's own fog rule + gates: the matched variant's never-enter rows do not apply —
        # same exception as policy_events.choose)
        picked = title
        title, reason, cites = pe.flag_low(pe.identify(ev, ctx), ev, title, reason, cites)   # EV-07 / EV-09
        if title is None:
            memo = dict(memo or {}, _guess=picked)
    if title is None:
        return pe.ask_decision(ev, ctx, reason, cites, guess=memo.get("_guess") if memo else None)
    memo = {k: v for k, v in (memo or {}).items() if not k.startswith("_")}
    if ev.title == "溯源" and memo.get("flags.wonderland_fog") == "purple" and ctx.state.floor == 3:
        from bfpilot import policy_loot as loot
        offer = pe.find_option(ev.options, [title])
        if offer and _sacrifice_item(offer):
            prepare = loot.purple_box_open(page, ctx, _sacrifice_item(offer))
            if prepare is not None:
                return prepare
    alts = [Alternative(label=o.title, why_not="规则没选") for o in ev.options if not pe.title_match(o.title, title)]
    return pe.option_decision(page, ev, ctx, title, reason, cites, alternatives=alts, memo_on_confirm=memo or None)


def _special(ev: EventPage, ctx: T.Ctx) -> Optional[tuple[Optional[str], str, list[str], dict]]:
    t = ev.title.strip()
    fn = {"险路尽头": _dead_end, "三重身": _doppelganger, "金色凝滞": _safe_corner, "无人商店": _wish,
          "未涉足之树": _forward_step, "回滚文明": _loss_gain, "失与得": _loss_gain, "安眠一隅": _sleep_corner,
          "溯源": _portal}.get(t)
    if fn is None:
        return None
    return fn(ev, ctx)


def _committed_first_exit(ctx: T.Ctx) -> bool:
    """An actual last hop to the exit supersedes the squad's generic hunt preference."""
    st = ctx.state
    plan = st.flags.get("plan_ahead") or {}
    legs = plan.get("legs") or []
    return bool(st.floor == plan.get("floor") and (st.floor == 1 or (st.floor == 2 and getattr(ctx, "llm_active", False)))
                and st.target_ending == "I"
                and plan.get("end") == "exit" and plan.get("confirmed_exit") is True
                and len(legs) == 1 and legs[0].get("purpose") == "exit"
                and st.flags.get(f"hunt_ack_f{st.floor}") is not True)


def dead_end_leave_allowed(ctx: T.Ctx) -> tuple[bool, str]:
    """Q-RN-09 / R-F-21 exception (用户 2026-11-13 「Yes, allow it」; 幻术杯 BV1aqWa66EUV 10:24–10:50: 「离开黑池」
    returns to the SAME floor's map with the AP intact, the player fought one more node, then hunted; MR-012 /
    C-RN-11 / 金乌 BV1xhHu6bEy3).  The pilot may pick 「离开黑池」 at 险路尽头 itself only when ALL hold:
      1. not 小八界误入 — flags.landed_by_xiaobajie unset (EV-17 stays FORBIDDEN, user 2026-11-13);
      2. the floor is known and flags.hunt_fallback_f<floor> is unset (no switch to the ordinary exit route);
      3. this floor's plan ends in 追猎: map_vars hunt_preferred_this_floor is True AND hunt_pref(...).preferred
         (hunt_policy.<floor> prefer / prefer_if with every gate passed and no open ask_user_if / lineup question).
    Anything else (a floor that leaves through 说服同伴, unknown floor, 小八界) → False = forbidden as before.
    safety.vet and policy_events.gate_why ask this same function (safety.black_pool_leave_ok)."""
    st = ctx.state
    if st.flags.get("landed_by_xiaobajie"):
        return False, "小八界误入的险路尽头(EV-17): 「离开黑池」仍是禁止项"
    if _committed_first_exit(ctx):
        return False, "一结局首层已选定正常出层"
    v = map_vars(ctx)
    floor = v.get("floor")
    if floor is None:
        return False, "层数未知"
    if st.flags.get(f"hunt_fallback_f{floor}"):
        return False, f"第{floor}层已改走出口路线(hunt_fallback)"
    hp = v.get("_hunt_pref")
    if v.get("hunt_preferred_this_floor") is not True or not getattr(hp, "preferred", False):
        return False, f"第{floor}层的计划不是以追猎结束"
    return True, f"第{floor}层计划以追猎结束"


def _leave_dead_end(page: Page, ev: EventPage, ctx: T.Ctx, reason: str, cites: list[str]) -> Decision:
    """CC-05: after 谒日之祈 on a hunting floor, go back to the map without 说服同伴.  An exit control the page
    itself offers (an option or a LEAVE action named 暂时离开 / 返回 / 退出 …) is used first; otherwise the option
    「离开黑池」 when dead_end_leave_allowed() holds (Q-RN-09, 用户 2026-11-13; it returns to the same floor's map with
    the AP intact, 幻术杯 BV1aqWa66EUV 10:24) with flags.dead_end_left = floor on confirm; else STOP."""
    cites = cites + ["CC-05", "CIV-13", "CIV-26"]
    for o in ev.options:
        t = pe.norm(o.title)
        if "黑池" in t or pe.forbidden_rule(o.title):
            continue
        if any(pe.norm(x) == t for x in DEAD_END_EXIT_CONTROLS):
            return pe.option_decision(page, ev, ctx, o.title, reason + f"; 选「{o.title}」回地图", cites)
    for a in page.actions:
        if a.kind != ActKind.LEAVE or a.safety == Safety.FORBIDDEN:
            continue
        txt = pe.norm(f"{a.label}{a.target}{a.script}")
        if "黑池" in txt:
            continue
        if any(pe.norm(x) in pe.norm(f"{a.label}{a.target}") for x in DEAD_END_EXIT_CONTROLS):
            return act(a, reason + f"; 点「{a.label or a.target}」回地图(不说服同伴)", cites,
                       expect=Expect(kinds=[PageKind.MAP]), clear_pending=True)
    black_opt = next((o for o in ev.options if pe.norm(BLACK_POOL_LEAVE) in pe.norm(o.title)), None)
    black = black_opt.title if black_opt is not None else None
    if black_opt is not None:
        ok, why = dead_end_leave_allowed(ctx)
        if ok:
            # Q-RN-09 closed (用户 2026-11-13 「Yes, allow it」): on a hunting floor the pilot clicks 「离开黑池」 itself.
            # 幻术杯 BV1aqWa66EUV 10:24–10:50: back on the SAME floor's map with the AP intact → one more node → 追猎.
            # flags.dead_end_left = floor: _apply_hunt_pref never routes back into the 尽头, _dead_end stops on re-entry
            floor = map_vars(ctx).get("floor")
            xh = floor is not None and ctx.state.flags.get(XH005_FLAG) == floor     # bought under VOD-JW-XH-005
            return pe.option_decision(page, ev, ctx, black, reason + f"; {why} → 选「{black}」回本层地图(行动力保留), "
                                      "继续耗行动力进追猎(Q-RN-09" + (", VOD-JW-XH-005 金乌 3:24" if xh else "") + ")",
                                      cites + ["Q-RN-09", "C-RN-11", "幻术杯 BV1aqWa66EUV 10:24"]
                                      + (XH005_CITES if xh else []),
                                      memo_on_confirm={f"flags.{DEAD_END_LEFT_FLAG}": floor})
        reason = reason + f"; 离开黑池 not allowed: {why}"
    if black is not None and squad_profile(ctx) == CIV:
        # 白樱iridescent BV16QJY6LEb7 0:38 / events_all final1: 文明开化 hunting floors leave through 「离开黑池」 so the
        # 鸣管 「追猎后实托邦率提高」 applies.  The pilot clicks it only when dead_end_leave_allowed() holds (Q-RN-09);
        # here it does not → the user decides
        return stop(f"险路尽头: 谒日之祈已拿。文明开化攻略(白樱 BV16QJY6LEb7): 追猎层选最下面的「{black}」回地图、"
                    "继续耗行动力进追猎(不选「说服同伴」)。现在不满足 pilot 自己点它的条件(Q-RN-09: 本层计划以追猎结束、"
                    "不是小八界误入), 请你自己决定, 然后再运行我。",
                    reason + "; 离开黑池 is user-only here", cites + ["C-RN-11", "Q-RN-09"])
    return stop("险路尽头: 谒日之祈已拿(本层要追猎, 不选「说服同伴」也绝不选「离开黑池」)。ark 还没录到这个事件页的"
                "退出/返回控件, 请你手动退出事件回到地图, 然后再运行我(ARK_REQUESTS V03-4)。",
                reason + "; no recorded exit control", cites + ["H-07"])


DEAD_END_MAX_CALLS = 3                  # 存券上限 3 → at most 3 召集同伴 per floor (loop guard, VOD-QY-EV-01)
DEAD_END_PAGE_COUNT = True              # module switch: read 「你有N张招募券」 at 险路尽头 (VOD-QY-EV-01 / BUG-QY-02)


def _dead_end_page_tickets(ev: EventPage) -> Optional[int]:
    if not DEAD_END_PAGE_COUNT:
        return None
    from bfpilot import state as _S
    return _S.dead_end_ticket_count(ev)


def _dead_end_calls(st: T.RunState, floor: Optional[int]) -> int:
    d = (st.flags or {}).get("dead_end_calls")
    if not isinstance(d, dict) or floor is None:
        return 0
    try:
        return int(d.get(str(floor), 0) or 0)
    except (TypeError, ValueError):
        return 0


DEAD_END_TITLES = ("帮助倒下的探险家同伴", "召集同伴", "离开黑池", "说服同伴", "进入下一区域")
PM01_ON = True                          # module switch (BUG-PM-01; old exact tests patch it off)
PM01_CITES = ["BUG-PM-01", "飘渺 BV1f7WD6KEwu 57:14"]
XIAOBAJIE_TOAST = "小八界将你带到"


def _de_opt(ev: EventPage, name: str) -> Optional[EventOption]:
    """险路尽头 option by its full title; BUG-PM-01: a title the OCR cut short (「说服」 / 「召集同」) by a unique prefix of
    the event's known option texts (DEAD_END_TITLES)."""
    o = _opt(ev, [name])
    if o is not None or not PM01_ON:
        return o
    return pe.find_option_prefix(ev.options, name, DEAD_END_TITLES)


def _xiaobajie_toast(ev: EventPage) -> bool:
    """BUG-PM-01: the 「小八界将你带到了 尽头节点」 toast on the 险路尽头 page (飘渺 57:14: ark merged it into option 1's
    effect) = 小八界误入 (EV-17), even when flags.landed_by_xiaobajie was never set."""
    if not PM01_ON:
        return False
    txt = pe.norm(ev.description) + "".join(pe.norm(f"{o.title}{o.effect}{o.raw}") for o in ev.options)
    return pe.norm(XIAOBAJIE_TOAST) in txt


def _dead_end(ev: EventPage, ctx: T.Ctx):
    """R-F-21: ① 帮助倒下的探险家同伴 (IV) → ② 召集同伴 (存券) → ③ 说服同伴.
    v0.3: ① reads exits.dead_end_options_order (CC-05; 多边 CC-MB-07), never twice in a run; on a hunting floor
    (hunt_preferred_this_floor) ③ is replaced by leaving the event (CC-05 / CIV-13 / CIV-26): 「离开黑池」 only when
    dead_end_leave_allowed() holds (Q-RN-09); 小八界误入 (EV-17) is still asked; back in the same 尽头 after leaving
    it through 「离开黑池」 on this floor → ask (loop guard).  BUG-PM-01: cut titles match by prefix (_de_opt) and the
    page's 小八界 toast counts as 小八界误入."""
    v = map_vars(ctx)
    st = ctx.state
    floor = v.get("floor")
    cites = ["R-F-21", "R-F-14", pe.cite_of(ctx.pd, "exits") or "手册01§3.3"]
    toast = _xiaobajie_toast(ev)
    if (st.flags.get("landed_by_xiaobajie") or toast) and _de_opt(ev, "离开黑池") is not None:
        # EV-17: 小八界误入 → the table allows 离开黑池, but it stays FORBIDDEN for the pilot: ask the user
        return None, ("小八界误入的险路尽头" + ("(页面提示「小八界将你带到了尽头节点」)" if toast else "")
                      + ": 表上可以「离开黑池」退出, pilot 不点(FORBIDDEN), 请你决定"), \
            cites + ["EV-17", "H-07"] + (list(PM01_CITES) if toast else []), {"_guess": "离开黑池(表: 小八界误入可退出)"}
    help_ = _de_opt(ev, "帮助倒下的探险家同伴")
    cash = v.get("cash")
    if help_ is not None and st.flags.get("dead_end_helped") != floor:
        want, why = prayer_wanted(ctx, v)
        xh_ok, xh_why = xh005_floor1_sun_pact(ctx, v)
        if xh_ok:
            # VOD-JW-XH-005 (金乌 BV1xhHu6bEy3 3:24 + MR-012): 一层腿多 → buy here, then 「离开黑池」 back to the hunt
            want, why = True, (f"{why}; {xh_why}" if want else xh_why)
        if want:
            return help_.title, f"结局Ⅳ线, {why} (现金{cash}) → 先帮探险家拿谒日之祈(①必须在②之前)", \
                cites + (XH005_CITES if xh_ok else []), \
                {"flags.dead_end_helped": floor, **({f"flags.{XH005_FLAG}": floor} if xh_ok else {})}
    call = _de_opt(ev, "召集同伴")
    n_page = _dead_end_page_tickets(ev)
    calls = _dead_end_calls(st, floor)
    if n_page is not None:
        # VOD-QY-EV-01 / BUG-QY-02 (幻术杯 青云 BV1D9Wb6wEiY 11:20 「你有3张招募券」, 23:19–23:36 召集同伴 ×3): the page's
        # count is the truth (state may have lost the tickets); one call per ticket, at most DEAD_END_MAX_CALLS a floor
        have = n_page > 0 and calls < DEAD_END_MAX_CALLS
        tickets_txt = f"页面: 你有{n_page}张招募券" + (f", 记录 {st.stored_tickets}" if st.stored_tickets else "")
    else:
        have = bool(st.stored_tickets) and st.flags.get("dead_end_called") != floor
        tickets_txt = f"{st.stored_tickets}"
    if call is not None and have:
        hope = v.get("hope")
        enough = v.get("hope_enough_for_planned_pick")
        if enough is None:
            enough = hope is None or hope >= 2
        if enough:
            memo = {"flags.dead_end_called": floor}
            if n_page is not None and floor is not None:
                memo["flags.dead_end_calls"] = {**(st.flags.get("dead_end_calls") or {}), str(floor): calls + 1}
            return call.title, (f"有存券 {tickets_txt}, 希望{hope} → 召集同伴(特别招募页按招募规则挑人, "
                                f"招完确认离开再回来说服同伴)"), cites + ["R-R-02"] + (
                ["VOD-QY-EV-01"] if n_page is not None else []), memo
    if v.get("hunt_preferred_this_floor") and not _committed_first_exit(ctx):
        if floor is not None and st.flags.get(DEAD_END_LEFT_FLAG) == floor and _de_opt(ev, BLACK_POOL_LEAVE) is not None:
            # Q-RN-09 loop guard: this floor's 尽头 was already left through 「离开黑池」 — never leave / re-enter in a loop
            return None, ("本层已经从险路尽头「离开黑池」回过地图, 现在又在尽头: pilot 不再自动离开(防循环), "
                          "请你决定(继续追猎就「离开黑池」, 出层就「说服同伴」)"), cites + ["Q-RN-09", "H-07"], \
                {"_guess": "离开黑池(本层追猎) / 说服同伴(出层)"}
        # CC-05: on a hunting floor the 尽头 is only the 谒日之祈 stop — no 说服同伴 (it would end the floor)
        return None, "本层要追猎: 险路尽头只拿谒日之祈, 不选说服同伴, 退出事件回地图", cites, {"_exit_event": True}
    persuade = _de_opt(ev, "说服同伴")
    if persuade is not None:
        cut = PM01_ON and pe.norm(persuade.title) != pe.norm("说服同伴") and _opt(ev, ["说服同伴"]) is None
        return persuade.title, "说服同伴: 拿 1 件加工品, 剩余行动力换希望, 进下一层(不是追猎层: 不选离开黑池)" + (
            f"(标题被截成「{persuade.title}」, 按前缀认出; BUG-PM-01)" if cut else ""), \
            cites + (list(PM01_CITES) if cut else []), {}
    nxt = _de_opt(ev, "进入下一区域") or _single(ev)
    if nxt is not None:
        return nxt.title, f"险路尽头后续页「{nxt.title}」", cites, {}
    return None, "险路尽头页面没有认出的选项", cites + ["H-07"], {"_guess": "说服同伴"}


# VOD-NA-TR-01 (幻术杯 钠镓 BV1CgW86nE7x 07:36, 一层: 作战 ×3 / 诡意行商 / 尽头买完谒日之祈 → 三重身「接受它的提议」, 二层零件箱
# 多了一次性喷气背包): the pilot knew the floor was done only when the hop's purpose was 'exit'; arriving at a 不期 that turned
# out 三重身 (purpose 'visit') always meant 自己找路.  Now the committed floor plan (flags.plan_ahead.visits, written at the
# last route plan) decides: this cell is in it and no 'visit' stop follows (only the exit) → done; a later visit → not
# done.  A remaining 险路尽头 while 谒日之祈 is still wanted is not done (三重身 skips the 尽头).  blackflow.db evacuate*:
# 接受它的提议 = TRADE, gains scrap_processed 1 (「获得1件珍贵的加工品，保留目前行动力，直接进入下一区域」), no cost, no battle.
NA_TR01_ON = True               # test switch: VOD-NA-TR-01 三重身 「接受它的提议」 once the committed floor plan is done
NA_TR01_CITES = ["VOD-NA-TR-01", "钠镓 BV1CgW86nE7x 07:36", "blackflow.db ev_choices choice_ro6_evacuate_1"]


def plan_done_here(ctx: T.Ctx) -> tuple[Optional[bool], str]:
    """VOD-NA-TR-01: is the committed floor plan done once this cell is handled?  None = no plan / cell not in it."""
    if not NA_TR01_ON:
        return None, ""
    st = ctx.state
    floor = st.floor
    pa = (st.flags or {}).get("plan_ahead")
    if not isinstance(pa, dict) or floor is None or pa.get("floor") != floor:
        return None, ""
    fm = floor_mem(ctx, floor)
    here = tuple(fm.player_cell) if fm is not None and fm.player_cell is not None else None
    visits = [v for v in pa.get("visits") or [] if isinstance(v, dict) and v.get("cell") is not None]
    idx = next((i for i, v in enumerate(visits) if here is not None and tuple(v["cell"]) == here), None)
    if idx is None:
        return None, ""
    rest = visits[idx + 1:]
    todo = [v for v in rest if v.get("purpose") == "visit"]
    if todo:
        return False, (f"本层规划在这之后还要去 {'、'.join(str(v.get('kind')) for v in todo[:4])} "
                       f"(VOD-NA-TR-01)")
    if any(str(v.get("kind")) == K.DEAD_END.value for v in rest):
        want, wwhy = prayer_wanted(ctx, map_vars(ctx))
        if want:
            return False, f"本层规划的出口是险路尽头, 还要买谒日之祈({wwhy}; VOD-NA-TR-01)"
    return True, "本层规划的节点都做完了, 这之后只剩出口(VOD-NA-TR-01)"


def floor_tasks_done(ctx: T.Ctx) -> tuple[Optional[bool], str]:
    st = ctx.state
    flag = st.flags.get("floor_tasks_done")
    if isinstance(flag, bool) and flag:
        return True, "用户标记本层事情已做完"
    p = st.pending
    if p is not None and p.kind == "hop" and isinstance(p.data, dict) and p.data.get("purpose") == "exit":
        return True, "路线规划把这里当作出口(本层要做的事已做完)"
    pd_, pwhy = plan_done_here(ctx)
    if pd_ is not None:
        return pd_, pwhy
    if p is not None and p.kind == "hop" and isinstance(p.data, dict):
        return False, f"路线规划的目的是 {p.data.get('purpose')}, 不是出口"
    if ctx.vars.get("floor_tasks_done") is not None:
        return bool(ctx.vars["floor_tasks_done"]), "vars.floor_tasks_done"
    return None, "不知道本层事情是否做完"


def _doppelganger(ev: EventPage, ctx: T.Ctx):
    """R-F-22: 本层事情做完 → 接受它的提议; 还有事 → 自己找路."""
    cites = ["R-F-22", "R-F-14", pe.cite_of(ctx.pd, "exits") or "实战5"]
    accept = _opt(ev, ["接受它的提议"])
    own = _opt(ev, ["自己找路"])
    if accept is None:
        nxt = _single(ev)
        if nxt is not None:
            return nxt.title, f"三重身后续页「{nxt.title}」(保留行动力进下一区域)", cites, {}
        return None, "三重身页面没有认出的选项", cites + ["H-07"], {}
    if own is not None and map_vars(ctx).get("hunt_preferred_this_floor"):
        return own.title, "本层要追猎: 三重身不当出口 → 自己找路(CC-06)", cites + ["CC-06"], {}
    done, why = floor_tasks_done(ctx)
    if done:
        extra = list(NA_TR01_CITES) if "VOD-NA-TR-01" in why else []
        return accept.title, f"{why} → 接受它的提议(1 件珍贵加工品 + 保留行动力 + 直接下层)", cites + extra, {}
    if done is False and own is not None:
        extra = list(NA_TR01_CITES) if "VOD-NA-TR-01" in why else []
        return own.title, f"{why} → 不选, 自己找路", cites + extra, {}
    if own is not None:
        # EV-18: unknown → the table default 自己找路 (keeps the exit)
        return own.title, "不知道本层是否做完 → 表默认 自己找路(保留出口)", cites + ["events_all evacuate"], {}
    return None, f"三重身: {why}。做完了选「接受它的提议」, 否则「自己找路」", cites, {"_guess": "接受它的提议(若本层已做完)"}


SAFE_CORNER_MG = True               # VOD-MG-EV-03 module switch (old exact tests patch it off)
SAFE_CORNER_HO = True               # VOD-PD-EV-02 / VOD-QY-EV-05 rows (overlay 89o) module switch


# WIN-EV-CORNER (2026-11-15 winners' adoption; 文明开化 keeps the 金乌 profile order): 金色凝滞 / 安全的角落 —
#   皮丶蛋丶丶 BV1BHWa6DEoq #11 (F2 命 4/4 → 整理行囊, not 配给券 / 坐下休息): the VOD-PD-EV-02 row goes first;
#   飘渺 F4, 哲三 F2 / F6, 余余银 (+2 行动力, 4 winner picks): an unconditional 「+2行动力」 before the first 「目标生命上限+3」.
WIN_CORNER_ON = True
# GAP-FD-03 (E某人QAQ BV1FdWz6rEMd 53:41, F3 AP2 箱 11/12: `003224000.jpg` 选项 抚摸静止的小动物 / 整理行囊 / 坐下休息 →
# `003225000.jpg` 「这些小动物…」 → `003226000.jpg` AP 4): the spec's 「金色凝滞 uses the 安全的角落 table」 is not a mix-up —
# blackflow.db: rc_node_types REST name 安全的角落 = ev_events 'rest' title 金色凝滞 (one event, 7 choices), so the table
# is right and keeps WIN_CORNER_ON / WIN_GOLD_E2_ON.  The offline 「查看无人机」 came from a page built with all 7 DB
# choices (the screen had 3), and on the real page the pilot took 整理行囊 because the row 「+2行动力 if ap - dist_exit
# <= 2」 was unknown without a map (dist_exit).  The player took +2 AP (not 发出求援信号 — no recruit page, hope 0).
GAP_FD03_ON = True               # test switch: GAP-FD-03 unknown dist_exit → its lower bound 0 in the corner rank


def win_corner_rank(rank: list) -> list:
    out = [r for r in rank if not (isinstance(r, dict) and r.get("id") == "VOD-PD-EV-02")]
    pd_rows = [r for r in rank if isinstance(r, dict) and r.get("id") == "VOD-PD-EV-02"]
    idx = next((i for i, r in enumerate(out) if isinstance(r, dict) and r.get("option") == "目标生命上限+3"), None)
    if idx is not None:
        out.insert(idx, {"option": "+2行动力", "id": "WIN-EV-CORNER"})
    return pd_rows + out


# VOD-MJ-EV-01 (丶明久 BV1uK4u6LEL1 1:00:15, 四层金色凝滞 AP4、零件箱 14/14 满: the option page was not captured, the result
# 「这些小动物…浑身充满了干劲」 `003618000` = 抚摸静止的小动物 (+2 行动力, AP 4→6); the 6 steps went 过度繁殖 / 传奇团伙 / 取景胜地
# (紧急) / 败叶(据点) / 溯源 3 战 / 险路尽头, 藏 41→51; the full box was cleared at the next shop): from floor 3, when this
# floor's map memory still has more unvisited valuable nodes than the AP in hand, +2 行动力 comes before 整理行囊 — a full
# box included (VOD-MG-EV-03 / VOD-XL2-SC-01 lose to the winner here).  The option is matched by its title, the alias
# 抚摸静止的小动物 or its 「行动力」 effect text.  文明开化 keeps the 金乌 rank.
MJ_EV01_ON = True
MJ_EV01_MIN_FLOOR = 3
MJ_EV01_CITES = ["VOD-MJ-EV-01", "丶明久 BV1uK4u6LEL1 1:00:15"]
MJ_EV01_KINDS = (K.BATTLE, K.EMERGENCY, K.SETTLEMENT, K.STRANGE_SHOP, K.SECRET_SHOP, K.ENCOUNTER, K.WISH, K.LOSS_GAIN,
                 K.FORWARD_STEP, K.WONDERLAND, K.NARROW, K.FATE, K.LOOKOUT, K.SAFE_CORNER, K.UNKNOWN_SECRET,
                 K.UNKNOWN_OMINOUS)


def mj_nodes_left(ctx: T.Ctx, floor: Optional[int]) -> Optional[int]:
    """VOD-MJ-EV-01: unvisited valuable nodes in this floor's map memory (exits / boss / ○ / 应急助力 not counted);
    None = no map memory for the floor."""
    if floor is None:
        return None
    fm = floor_mem(ctx, floor)
    if fm is None or not fm.nodes:
        return None
    here = tuple(fm.player_cell) if fm.player_cell is not None else None
    return sum(1 for m in fm.nodes.values() if not m.visited and m.kind in MJ_EV01_KINDS
               and (here is None or tuple(m.cell) != here))


def _mj_ev01_ap_opt(ev: EventPage) -> Optional[EventOption]:
    o = _opt(ev, SAFE_CORNER_ALIASES.get("+2行动力", []) + ["+2行动力"])
    if o is not None:
        return o
    for x in ev.options:
        t = pe.norm(x.title)
        txt = pe.norm((x.effect or "") + (x.raw or ""))
        if "抚摸" in t or "小动物" in t or ("行动力" in txt and "2" in txt and "零件箱" not in txt):
            return x
    return None


def _safe_corner(ev: EventPage, ctx: T.Ctx):
    """R-N-11/12: rank only the options actually on screen (C-04)."""
    v = map_vars(ctx)
    st = ctx.state
    mj_row: Optional[dict] = None
    if MJ_EV01_ON and squad_profile(ctx) != CIV:
        fl, ap = v.get("floor") if v.get("floor") is not None else st.floor, v.get("ap")
        if not isinstance(ap, int) or isinstance(ap, bool):
            ap = st.ap if isinstance(st.ap, int) else None
        left = mj_nodes_left(ctx, fl)
        if fl is not None and int(fl) >= MJ_EV01_MIN_FLOOR and isinstance(ap, int) and left is not None and left > ap:
            mj_row = {"option": "+2行动力", "id": "VOD-MJ-EV-01",
                      "why": (f"本层还有 {left} 个没走的有价值节点 > 行动力 {ap}：零件箱满也拿行动力，下一家店卖便宜件腾格"
                              f"（VOD-MJ-EV-01 丶明久 四层 AP4 箱 14/14 → +2，藏 41→51）")}
    # VOD-MG-EV-03 (摩根和外公 BV1onWD6PE9e 1:11:41 +2 行动力 / 2:02:09 整理行囊 12/16): 多边贸易 rows of the rank use these
    if st.box_cap and st.box_count is not None and v.get("box_fill") is None:
        v["box_fill"] = round(st.box_count / st.box_cap, 3)
    v.setdefault("vod_mg_ev03", SAFE_CORNER_MG and squad_profile(ctx) == "多边贸易"
                 and pe.pd_get(ctx.pd, "vod_mg.safe_corner_multitrade", True) is not False)
    # VOD-PD-EV-02 (皮丶蛋丶丶 二层命满 → 整理行囊) / VOD-QY-EV-05 (青云 六层 → 采样金色泉水): rows of the 89o rank
    v.setdefault("vod_ho_corner", SAFE_CORNER_HO)
    mapped_exit_distance = v.get("dist_exit")
    if GAP_FD03_ON and v.get("dist_exit") is None and isinstance(v.get("ap"), int) and not isinstance(v.get("ap"), bool):
        # GAP-FD-03: dist_exit ≥ 0, so with dist_exit unknown the row 「+2行动力 if ap - dist_exit <= 2」 is decided by
        # its lower bound 0 (true exactly when AP ≤ 2 — then it holds for every distance; AP ≥ 3 stays not-taken)
        v = dict(v)
        v["dist_exit"] = 0
    if v.get("life_full") is None:
        lf, lm = st.life, getattr(st, "life_max", None)
        v["life_full"] = (isinstance(lf, int) and isinstance(lm, int) and not getattr(st, "life_stale", False)
                          and lf >= lm) if lf is not None and lm is not None else None
    cites = ["R-N-11", "R-N-12", "C-04", pe.cite_of(ctx.pd, "special_nodes.safe_corner") or "手册01§5.3"]
    rank = pe.pd_get(ctx.pd, "special_nodes.safe_corner.pick2_rank", []) or []
    if WIN_CORNER_ON and squad_profile(ctx) != CIV:
        rank = win_corner_rank(rank)
        cites = cites + ["WIN-EV-CORNER"]
    if pe.WIN_GOLD_E2_ON and squad_profile(ctx) != CIV:
        # VOD-JN-GOLD-01: 查看无人机 = 高级物资配给券 (blackflow.db: 进阶一个任意干员（不消耗希望）) for a recommended 6★ the
        # hope cannot promote (living小唯 44:53 酒神); 文明开化 keeps the 金乌 order
        rank = [{"option": "高级配给券", "if": "gold_ticket_e2", "id": "VOD-JN-GOLD-01"}] + list(rank)
    if isinstance(st.box_cap, int) and 0 < st.box_cap < 12 and squad_profile(ctx) != CIV:
        # Prefer capacity to discretionary rewards. Only displace the ordinary AP fallback early,
        # when the mapped exit is affordable with more than two AP to spare (裁定 #73).
        ap, distance = v.get("ap"), mapped_exit_distance
        early_spare = v.get("floor") in (1, 2, 3) and isinstance(ap, int) and isinstance(distance, int) and ap - distance > 2
        idx = next((i for i, row in enumerate(rank) if row.get("option") == ("+2行动力" if early_spare else "+3希望")
                    and "if" not in row), len(rank))
        rank = list(rank)
        rank.insert(idx, {"option": "零件箱+1", "id": "C01-80", "why": f"零件箱 {st.box_cap} 格，优先免费扩到 12 格"})
    if mj_row is not None:
        # VOD-MJ-EV-01: ahead of every 零件箱+1 (整理行囊) row; the E2 rows (配给券) above it keep their place
        idx = next((i for i, r in enumerate(rank) if isinstance(r, dict) and r.get("option") == "零件箱+1"), len(rank))
        rank = list(rank[:idx]) + [mj_row] + list(rank[idx:])
        cites = cites + list(MJ_EV01_CITES)
    never = [pe.norm(t) for n in (pe.pd_get(ctx.pd, "special_nodes.safe_corner.never", []) or [])
             for t in SAFE_CORNER_ALIASES.get(n, [n])]
    skipped = []
    for i, r in enumerate(rank, 1):
        name = r.get("option")
        o = _opt(ev, SAFE_CORNER_ALIASES.get(name, [name]))
        if name == "零件箱+1":
            # The known title suffices when OCR omits the effect. A visible price or capacity
            # loss always takes precedence over the alias, including on older rank rows.
            o = next((x for x in ev.options if pe.free_box_gain(x) or
                      (pe.norm(x.title) == "整理行囊" and not x.effect and pe.norm(x.raw) in ("", "整理行囊"))), None)
        elif o is None:
            eff = SAFE_CORNER_EFFECT.get(name)
            o = next((x for x in ev.options if eff and pe.norm(eff) in pe.norm(x.effect + x.raw)), None)
        if o is None and r.get("id") == "VOD-MJ-EV-01":
            o = _mj_ev01_ap_opt(ev)                      # title / alias / effect text, robust (the frame showed no page)
        if o is None or (pe.norm(o.title) in never and not (r.get("lift_never") and "if" in r)):
            continue                 # chunk 5: a row with lift_never + its own `if` (存券 + 血管) may pick a never option
        if "if" in r:
            val, miss = pe.cond(pe.user_life_pref_expr(r["if"]), ctx, v)   # GR-LIFE-PREFS: life ≤7 rows → off
            if not val:
                skipped.append(f"「{name}」条件 {r['if']} " + ("不成立" if val is False else f"未知(缺{miss})"))
                continue
        if r.get("id") == "C01-80":
            cites = cites + ["C01-80"]
        return o.title, f"安全的角落排序第{i}项「{name}」" + (f"：{r['why']}" if r.get("why") else "") + \
            (f" ({'; '.join(skipped)})" if skipped else ""), cites, {"counters.safe_corner_picks": 1}
    nxt = _single(ev)
    if nxt is not None and pe.norm(nxt.title) not in never:
        return nxt.title, f"安全的角落后续页「{nxt.title}」", cites, {}
    return None, "安全的角落: 画面上的选项都不在排序表里", cites + ["H-07"], {}


def _relic_lists(ctx: T.Ctx) -> tuple[list[str], list[str], list[str]]:
    rt = pe.pd_get(ctx.pd, "relic_tiers", {}) or {}
    must = list(rt.get("must") or [])
    # Conditions share the same observation. Do not re-derive the full
    # squad and economy once per condition, or reuse them across turns.
    facts = None
    for m in rt.get("must_if") or []:
        if isinstance(m, dict) and m.get("switch") and not getattr(pe, str(m["switch"]), True):
            continue                     # 2026-11-15 overlay 99e row whose module switch is off
        if facts is None:
            facts = pe.rule_vars(ctx)
        val, _ = pe.cond(m.get("if"), ctx, facts)
        if val:
            must.append(m.get("relic"))
    return must, list(rt.get("good") or []), list(rt.get("skip") or [])


def _relic_in(o: EventOption, names: list[str]) -> Optional[str]:
    txt = pe.norm(o.title + o.effect + o.raw)
    for n in names:
        if n and pe.norm(n).strip("\"") and pe.norm(n).strip("\"") in txt:
            return n
    return None


WISH_XL2_KEY = "special_nodes.wish.clover_wheel"
WIN_WISH_PRY_FIRST_ON = True            # WIN-EV-WISHPRY (2026-11-15 winners' adoption): with the clover, pry first
WIN_WISH_PRY_MIN_FLOOR = 3              # every clover case was F3+; floors 1–2 keep the old reserve rule
WIN_WISH_PRY_MIN_CASH = 4               # 青云 F5 pried at 4 → 0; at 1 he took the wheel


def _wish_strip_condition(o: EventOption, ctx: T.Ctx) -> EventOption:
    """BUG-XL2-02: drop the condition phrases (data special_nodes.wish.clover_wheel.condition_text, default
    「持有四叶草化石」) from an option's effect / raw so the relic matcher only sees the displayed relic."""
    cfg = pe.pd_get(ctx.pd, WISH_XL2_KEY, {}) or {}
    phrases = list(cfg.get("condition_text") or ["持有四叶草化石", "需持有四叶草化石", "需持四叶草化石"])
    eff, raw = o.effect or "", o.raw or ""
    for ph in sorted(phrases, key=len, reverse=True):
        eff, raw = eff.replace(ph, ""), raw.replace(ph, "")
    if eff == (o.effect or "") and raw == (o.raw or ""):
        return o
    return dataclasses.replace(o, effect=eff, raw=raw)


def _wish_wheel_barrel(opts: list, ctx: T.Ctx, skip: list) -> Optional[EventOption]:
    """VOD-XL2-EV-01: with 四叶草化石 held the page offers 「推装着轮子的巨大木桶」 = a free collectible → take it before
    any 4-锭 pry (血狼 BV1y2xh6aEHY 3:10:33 → 液体化肥, 3:40:00 → 古旧的蒸汽甲胄).  The option only exists when the clover
    is held, so its presence counts as held (the parts list may be unread).  A displayed relic in the skip tier → no."""
    cfg = pe.pd_get(ctx.pd, WISH_XL2_KEY, {}) or {}
    if cfg.get("enabled") is False:
        return None
    title = str(cfg.get("option") or "推装着轮子的巨大木桶")
    o = next((x for x in opts if pe.title_match(x.title, title)), None)
    if o is None or _relic_in(o, skip):
        return None
    return o


WISH_HX_KEY = "special_nodes.wish.multitrade_forest_hand"


def _wish_forest_hand(opts: list, ctx: T.Ctx, v: dict) -> Optional[tuple[EventOption, str]]:
    """VOD-HX-EV-02 (幻术杯 青岛萌香 BV1aqWa66EUV 22:15, 解说 22:14–22:19 「可以拿小手」): 多边贸易 → a page-1 barrel
    showing 林中小手 (3 random ordinary naturals = money for 多边) beats the other barrels and the 4-锭 pry, when the box
    has room for the 3 items (box_free ≥ box_free_min, 3; unknown → no).  After 悲伤的红 / must-tier / the free 四叶草
    轮子木桶 (BUG-XL2-02 handling unchanged)."""
    cfg = pe.pd_get(ctx.pd, WISH_HX_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    if squad_profile(ctx) != str(cfg.get("profile") or MB):
        return None
    relic = str(cfg.get("relic") or "林中小手")
    free = v.get("box_free")
    need = int(cfg.get("box_free_min", 3))
    for o in opts:
        if pe.title_match(o.title, "先撬开木桶") or not _relic_in(o, [relic]):
            continue
        if free is None or free < need:
            return None
        return o, (f"多边贸易: 第一页有「{relic}」(立得 3 个普通自然物 = 钱), 零件箱空 {free} 格 ≥{need} → 拿它, "
                   f"不撬桶(VOD-HX-EV-02, 幻术杯 青岛萌香 22:15)")
    return None


def _wish(ev: EventPage, ctx: T.Ctx):
    """R-N-20: 悲伤的红 > must/good relic > 先撬开木桶(4锭, 现金够) > least-bad; never 血孩子."""
    v = pe.rule_vars(ctx)
    cites = ["R-N-20", "R-E-02", pe.cite_of(ctx.pd, "special_nodes.wish") or "手册01§4.10"]
    # BUG-XL2-02 / VOD-XL2-EV-01 (血狼 BV1y2xh6aEHY 3:10:33, 3:40:00): 「推装着轮子的巨大木桶」's text carries the
    # CONDITION 「持有四叶草化石」 — never read it as the relic on the shelf (it was matched as a 好档 relic → 4 锭 pry)
    opts = [_wish_strip_condition(o, ctx) for o in ev.options
            if not pe.forbidden_rule(o.title) and "血孩子" not in o.raw]
    must, good, skip = _relic_lists(ctx)
    for o in opts:
        if _relic_in(o, ["悲伤的红"]):
            return o.title, "第一页有悲伤的红 → 直接拿", cites, {}
    pry = _opt(ev, ["先撬开木桶再说！", "先撬开木桶"])
    cash, reserve = v.get("cash"), v.get("reserve") or 0
    floor = v.get("floor")
    can_pry = pry is not None and ctx.state.flags.get("wish_pried") != floor and cash is not None \
        and cash - 4 >= reserve
    from bfpilot import policy_loot as loot
    # Only the reward immediately following 收藏品 is a candidate. Descriptions can name
    # another relic that activates a synergy, or give a condition for opening the barrel.
    known = []
    for opt in opts:
        if not any(word in opt.title for word in ("搬", "推")):
            continue
        match = re.search(r"(?:获得|获取)?\s*(?:1|一)?\s*件?收藏品\s*[·：:「『“《\"\s]*([^\s)）·，,。；;」』”》]+)", opt.effect or opt.raw)
        if match:
            name = next((n for n in sorted(loot._db_relic_names(), key=lambda n: (-len(n), n))
                         if loot.key(match[1]).startswith(n)), None)
            if name:
                known.append((opt, name))
    values = loot.relic_values([n for _, n in known], None, ctx) if known else {}
    ranked = sorted(known, key=lambda x: -values[x[1]][0])
    scored_options = {id(opt): values[n][0] for opt, n in known}
    if len(ranked) >= 2:
        option, name = ranked[0]
        score, reason, sources = values[name]
        if score >= 85 or (not can_pry and _wish_wheel_barrel(opts, ctx, skip) is None):
            return option.title, f"得偿所愿：比较已显示藏品，选{name}。{reason}", cites + sources, {}
    for n in must:
        for o in opts:
            if _relic_in(o, [n]) and scored_options.get(id(o), 90) >= 85:
                return o.title, f"有必拿档藏品「{n}」→ 拿", cites + ["R-L-20"], {}
    wheel = _wish_wheel_barrel(opts, ctx, skip)
    if wheel is not None and WIN_WISH_PRY_FIRST_ON and pry is not None and ctx.state.flags.get("wish_pried") != floor \
            and cash is not None and isinstance(floor, int) and floor >= WIN_WISH_PRY_MIN_FLOOR \
            and cash >= WIN_WISH_PRY_MIN_CASH:
        # WIN-EV-WISHPRY: every winner holding 四叶草化石 with ≥4 锭 pried FIRST (4 锭, page 2 still has the wheel barrel):
        # 皮丶蛋丶丶 F3 20 / F4 10, 青云 F5 4→0, 血狼 F5 ×2 (frames 011430 / 013197 show the page-2 text), 余余银 F5 / F6,
        # 飘渺 F5 75→71; the only wheel-without-pry is 青云 F5 at 1 锭 (cannot pry).  Page 2 → the wheel rule below.
        return pry.title, (f"持有四叶草化石: 现金{cash}≥{WIN_WISH_PRY_MIN_CASH} → 先花 4 锭撬桶换更高级的一批, 第二页还有轮子木桶"
                           f"(WIN-EV-WISHPRY: 皮丶蛋丶丶 / 青云 / 血狼 / 余余银 / 飘渺 都先撬)"), \
            cites + ["WIN-EV-WISHPRY"], {"flags.wish_pried": floor}
    if wheel is not None:
        return wheel.title, ("持有四叶草化石: 「推装着轮子的巨大木桶」免费拿 1 件收藏品 → 选它, 不花 4 锭撬桶"
                             "(VOD-XL2-EV-01, 血狼 BV1y2xh6aEHY 3:10:33 / 3:40:00)"), \
            cites + ["VOD-XL2-EV-01", "BUG-XL2-02"], {}
    hand = _wish_forest_hand(opts, ctx, v)
    if hand is not None:
        return hand[0].title, hand[1], cites + ["VOD-HX-EV-02", WISH_HX_KEY], {}
    for tier, names in (("必拿", must), ("好", good)):
        for n in names:
            for o in opts:
                if _relic_in(o, [n]) and scored_options.get(id(o), 90) >= (85 if tier == "必拿" else 50):
                    if tier == "好" and can_pry and isinstance(floor, int) and floor >= 4:
                        # MR3-mb_tutorials-033 (真人不露相 BV1LbnR6eEKL; _triage G9): 四层起花 4 锭刷新能把 8 锭档换成
                        # 12、12 换 16 → only a must-tier relic is taken on page 1
                        return pry.title, (f"四层起: 第一页只有好档「{n}」, 现金{cash}-4≥预留{reserve} → 花 4 锭换高一档"
                                           f"(MR3-mb_tutorials-033)"), cites + ["MR3-mb_tutorials-033"], \
                            {"flags.wish_pried": floor}
                    return o.title, f"有{tier}档藏品「{n}」→ 拿", cites + ["R-L-20"], {}
    if pry is not None and ctx.state.flags.get("wish_pried") != floor and cash is not None and cash - 4 >= reserve:
        return pry.title, f"第一页没有好藏品, 现金{cash}-4≥预留{reserve} → 花 4 锭看第二页", cites, \
            {"flags.wish_pried": floor}
    if ranked:
        option, name = ranked[0]
        score, reason, sources = values[name]
        if score >= 50:
            return option.title, f"木桶已显示{name}。{reason}", cites + sources, {}
    pick = [o for o in opts if not _relic_in(o, skip) and not pe.title_match(o.title, "先撬开木桶")]
    best = pe.find_option(pick, ["搬一个大桶", "搬两个小桶", "推装着轮子的巨大木桶"]) or (pick[0] if len(pick) == 1 else None)
    if best is not None:
        why = "现金不够撬第二页" if pry is not None else "第二页/没有撬桶选项"
        return best.title, f"{why}, 藏品名看不到 → 选「{best.title}」(MAA 默认, [推断])", cites, {}
    return None, "得偿所愿: 没有可选的木桶", cites + ["H-07"], {}


def _forward_step(ev: EventPage, ctx: T.Ctx):
    """R-N-01 via policy_ops.forward_step_option (E); the avatar page itself is policy_ops'."""
    cites = ["R-N-01", "R-N-02"]
    nxt = None
    if _opt(ev, ["尝试探索树的内部", "休息", "尝试探索树的源头"]) is None:
        nxt = _single(ev)
        if nxt is not None:
            return nxt.title, f"先行一步后续页「{nxt.title}」", cites, {}
        return None, "未涉足之树页面没有认出的选项", cites + ["H-07"], {}
    try:
        from bfpilot import policy_ops
        option, op, why, c2 = policy_ops.forward_step_option(ctx)
    except Exception as e:                        # noqa: BLE001
        option, op, why, c2 = _forward_step_local(ctx)
        why += f" (policy_ops 不可用: {type(e).__name__})"
    o = _opt(ev, [option])
    if o is None:
        rest = _opt(ev, ["休息"])
        if rest is not None:
            return rest.title, f"规则选「{option}」但画面上没有 → 休息 +2 希望", cites + list(c2), {}
        return None, f"规则选「{option}」但画面上没有", cites + list(c2), {}
    memo = {"flags.forward_step_send": op} if op else {}
    if op:                                    # 2026-11-11 wiring LRG #39: state._forward_step_return reads these
        memo.update({"flags.forward_step_option": o.title, "flags.forward_step_floor": ctx.state.floor})
    return o.title, why + (f" (派 {op})" if op else ""), cites + list(c2), memo


def _forward_step_local(ctx: T.Ctx) -> tuple[str, Optional[str], str, list[str]]:
    v = pe.rule_vars(ctx)
    for r in pe.pd_get(ctx.pd, "special_nodes.forward_step.decision", []) or []:
        if "else" in r:
            return r["else"], None, f"其余 → {r['else']}", ["R-N-01"]
        val, _ = pe.cond(r.get("if"), ctx, v)
        if val:
            send = r.get("send")
            return r.get("option"), (v.get("main_c") if send == "main_c" else send), f"{r.get('if')} 成立", ["R-N-01"]
    return "休息", None, "没有规则命中 → 休息", ["R-N-01"]


def _loss_gain(ev: EventPage, ctx: T.Ctx):
    """失与得 + route_nodes chunk 3 (某中二的鸽子 BV1cZ3J6xEsE 核心结论 1、4): 结局Ⅲ线、还没有焚毁“文明”, and this 失与得
    has no 复原文明 option (迷藏的藏果地盖住了文明之烬) → remember flags.civ_ember_hidden_f<n>; M-RN-33 then sends the
    route to another 失与得 on this floor."""
    res = _loss_gain_main(ev, ctx)
    st = ctx.state
    floor = st.floor
    first_page = _opt(ev, ["复原藏品"]) is not None or _opt(ev, ["离开", "远离这个疯子"]) is not None
    burn = _opt(ev, ["等待结果", "复原“文明”", "复原\"文明\""])
    if res is None or floor is None or burn is not None or not first_page \
            or st.target_ending != "III" or pe.holds(st, "焚毁“文明”"):
        return res
    opt, why, cites, memo = res
    return opt, why + "; 这个失与得没有「复原文明」(可能被藏果地盖住) → 本层另找一个失与得上供(鸽子 BV1cZ3J6xEsE)", \
        cites, {**(memo or {}), f"flags.civ_ember_hidden_f{floor}": True}


def loss_gain_goods(ctx: T.Ctx, v: dict) -> list[str]:
    """What we would hand over at a 失与得, best first (empty → the node ends in 离开 and the route values it as a
    pass-through only, user 2026-11-11 no wasted nodes).  Order = special_nodes.loss_gain.give_priority (overlay 48:
    探测先锋 → 结构性原理只剩1次 → 2 薄葬草 → 四层笼控器 → 一次性藏品 → 16 锭无数值藏 (金乌) → 8 锭低价藏(有空格,
    非文明开化)); never_give: 结局道具 / 源私钥 / 涂装阿戈尔.  The older relic_swap_order entries come first as before.
    user 2026-11-12 「失与得该换」/「一次性收益的藏品可以用来交换」/「失与得的应对策略根据攻略写进脚本」."""
    st = ctx.state
    lg = pe.pd_get(ctx.pd, "special_nodes.loss_gain", {}) or {}
    never = [pe.norm(x) for x in (lg.get("never_give") or [])]
    swap = lg.get("relic_swap_order", []) or []
    out = [s for s in swap if pe.holds(st, re.sub(r"\(.*?\)", "", s))]
    relics = [r for r in (getattr(st, "relics", None) or [])
              if not any(n and (pe.norm(r).startswith(n) or n in pe.norm(r)) for n in never)]
    parts = list(st.parts or [])

    def add(x):
        if x not in out:
            out.append(x)

    for e in lg.get("give_priority") or []:
        if not isinstance(e, dict):
            continue
        if e.get("if"):
            ok, _ = pe.cond(e["if"], ctx, {**pe.rule_vars(ctx), **(v or {})})
            if ok is not True:
                continue
        w, opt = str(e.get("what") or ""), e.get("option")
        tag = f"→{opt}" if opt else ""
        if w == "one_shot_relic":
            for r in relics:
                if _relic_one_shot(r):
                    add(f"{r}(一次性收益, 已经拿到了{tag})")
        elif w.startswith("16锭"):
            for r in relics:
                if _relic_price(r) == 16 and not _relic_one_shot(r):
                    add(f"{r}(16锭藏品{tag})")
        elif w.startswith("8锭"):
            for r in relics:
                pr = _relic_price(r)
                if pr is not None and pr <= 8 and not _relic_one_shot(r):
                    add(f"{r}(低价藏品{pr}锭{tag})")
        elif w == "结构性原理(只剩1次)":
            if any(pe.norm(p.name) == pe.norm("结构性原理") and p.uses_left == 1 for p in parts):
                add(f"结构性原理(只剩1次{tag})")
        elif e.get("kind") == "part":
            n = sum(1 for p in parts if pe.norm(p.name) == pe.norm(w))
            if n >= int(e.get("min_count", 1) or 1):
                add(f"{w}×{n}({tag.lstrip('→') or '换零件'})")
        elif any(pe.norm(w) in pe.norm(r) for r in relics):
            add(f"{w}({tag})" if tag else w)
    # junk natural items (user 10:30): 枯苔藓球 as a 复原零件 swap when nothing better
    for p in parts:
        if pe.norm(p.name) == pe.norm("枯苔藓球"):
            add("枯苔藓球(换零件)")
            break
    return out


_RELIC_ONE_SHOT: dict = {}


def _relic_one_shot(name: str) -> bool:
    if name not in _RELIC_ONE_SHOT:
        try:
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(T.DB_URI, uri=True)) as c:
                row = c.execute("select is_consumable_or_one_shot from rl_relics where name=? limit 1", (name,)).fetchone()
                if row is None and MJ_GAP01_ON:
                    # GAP-MJ-01: 《杜林地上环游记》 read without its 《》 (or a bare DB name read with them)
                    bare = name.strip().strip("《》")
                    for alt in (bare, f"《{bare}》"):
                        if alt != name:
                            row = c.execute("select is_consumable_or_one_shot from rl_relics where name=? limit 1",
                                            (alt,)).fetchone()
                            if row is not None:
                                break
                _RELIC_ONE_SHOT[name] = bool(row and str(row[0]) in ("1", "True", "true"))
        except Exception:                                # noqa: BLE001
            _RELIC_ONE_SHOT[name] = False
    return _RELIC_ONE_SHOT[name]


_RELIC_PRICE: dict = {}


def _relic_price(name: str) -> Optional[int]:
    if name not in _RELIC_PRICE:
        try:
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(T.DB_URI, uri=True)) as c:
                row = c.execute("select price from rl_relics where name=? and price is not null limit 1", (name,)).fetchone()
                _RELIC_PRICE[name] = int(row[0]) if row and str(row[0]).strip().lstrip("-").isdigit() else None
        except Exception:                                # noqa: BLE001
            _RELIC_PRICE[name] = None
    return _RELIC_PRICE[name]


_RELIC_USAGE: dict = {}


def _relic_usage(name: str) -> str:
    if name not in _RELIC_USAGE:
        try:
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(T.DB_URI, uri=True)) as c:
                row = c.execute("select usage from rl_relics where name=? limit 1", (name,)).fetchone()
                _RELIC_USAGE[name] = str(row[0] or "") if row else ""
        except Exception:                                # noqa: BLE001
            _RELIC_USAGE[name] = ""
    return _RELIC_USAGE[name]


def _relic_junk(name: str, ctx: T.Ctx, *, tiers=None) -> bool:
    """「无用藏」 for the 失与得 order: relic_tiers.skip, or an effect_skip system relic without its system (弹药 / 起飞
    …, policy_shop._effect_skip on the DB usage text).  Unknown → not junk (never trade a relic we cannot judge)."""
    _m, _g, skip = tiers if tiers is not None else _relic_lists(ctx)
    if any(pe.norm(name) == pe.norm(x) for x in skip if x):
        return True
    try:
        from bfpilot import policy_shop as _ps
        if _ps._effect_skip(name, _relic_usage(name), ctx):
            return True
    except Exception:                                    # noqa: BLE001
        pass
    if WIN_LG_NOSUB_ON and not any(pe.norm(name) == pe.norm(x) for x in _m if x):
        # WIN-LG-NOSUB (皮丶蛋丶丶 BV1BHWa6DEoq #18: gave 开拓之手 (尖兵 / 冲锋手 / 策士 only, none in the squad) for 红日冠冕,
        # won): a relic whose every DB buff targets sub-professions no squad member has is 无用藏; a true must_if row
        # (开拓之手 with 凛御银灰 = 策士) keeps it (it is in _m then)
        subs = _relic_sub_profs(name)
        have = _squad_sub_profs(ctx)
        if subs and have is not None and not (subs & have):
            return True
    return False


WIN_LG_NOSUB_ON = True              # WIN-LG-NOSUB (2026-11-15 winners' adoption)
WIN_LG_BAG_ON = True                # WIN-LG-BAG: a held 薄行囊 (spent one-shot, 零件箱+4) may be handed over (皮蛋 #28)
_RELIC_SUBS: dict = {}
_OP_SUB: dict = {}


def _relic_sub_profs(name: str) -> Optional[set]:
    """The sub-professions every buff of the relic is limited to (rc_relics.buffs_json selector.sub_profession); None =
    unknown or some buff is not limited (then the relic helps everyone)."""
    if name not in _RELIC_SUBS:
        out: Optional[set] = None
        try:
            import json as _json
            import sqlite3
            from contextlib import closing
            with closing(sqlite3.connect(T.DB_URI, uri=True)) as c:
                row = c.execute("select buffs_json from rc_relics where name=? limit 1", (name,)).fetchone()
                buffs = _json.loads(row[0]) if row and row[0] else []
                subs: set = set()
                for b in buffs if isinstance(buffs, list) else []:
                    sel = [x for x in (b.get("blackboard") or []) if x.get("key") == "selector.sub_profession"]
                    if not sel:
                        subs = set()
                        break
                    subs |= {s for s in str(sel[0].get("valueStr") or "").split("|") if s}
                out = subs or None
        except Exception:                                # noqa: BLE001
            out = None
        _RELIC_SUBS[name] = out
    return _RELIC_SUBS[name]


def _squad_sub_profs(ctx: T.Ctx) -> Optional[set]:
    """Sub-professions of every squad member (op_chars.sub_profession_id); None when one member is unknown."""
    out: set = set()
    for o in ctx.state.squad or []:
        n = re.split(r"[(（]", o.name or "", maxsplit=1)[0].strip()
        if n not in _OP_SUB:
            try:
                import sqlite3
                from contextlib import closing
                with closing(sqlite3.connect(T.DB_URI, uri=True)) as c:
                    row = c.execute("select sub_profession_id from op_chars where name=? limit 1", (n,)).fetchone()
                    _OP_SUB[n] = str(row[0]) if row and row[0] else None
            except Exception:                            # noqa: BLE001
                _OP_SUB[n] = None
        if _OP_SUB[n] is None:
            return None
        out.add(_OP_SUB[n])
    return out if out else None


LG_USER_KEY = "special_nodes.loss_gain.user_default"
LG_USER_RULE = "USER-LG-2026-11-13"
LG_PARTS_FLAG = "loss_gain_parts_ok"


def loss_gain_parts_ok(ctx: T.Ctx) -> bool:
    """复原零件 only when the user asked (flags.loss_gain_parts_ok=true) or the user default is switched off in data."""
    cfg = pe.pd_get(ctx.pd, LG_USER_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return True
    return bool((ctx.state.flags or {}).get(LG_PARTS_FLAG))


def _lost_key_used(ctx: T.Ctx) -> bool:
    """失落之钥 pays 50 锭 at 指挥等级 10 (overlay 10 RN 失落之钥) — 「用过的」 = that level reached or the user says so."""
    st = ctx.state
    if (st.flags or {}).get("lost_key_used"):
        return True
    lvl = getattr(st, "command_level", None)
    return isinstance(lvl, int) and lvl >= 10


GR_CIV_PROBE_ON = True          # 2026-11-15 GUIDE-RECHECK GR-CIV-PROBE (文明开化 探测先锋 per 金乌, CIV-77)
GR_CIV_PROBE_STACKS_FLAG = "probe_vanguard_stacks"     # optional user / recognition count (ark reads no stacks yet)


def civ_probe_trade_ok(ctx: T.Ctx) -> bool:
    """GR-CIV-PROBE: 文明开化 gives 探测先锋 priority only after a 黑流地脉 实托邦 was seen this run (any floor's
    flags.utopia_type_f<n>, or the live utopia_黑流地脉 flag) or flags.probe_vanguard_stacks ≥2."""
    fl = ctx.state.flags or {}
    if fl.get("utopia_黑流地脉"):
        return True
    if any(str(k).startswith("utopia_type_f") and v == "黑流地脉" for k, v in fl.items()):
        return True
    n = fl.get(GR_CIV_PROBE_STACKS_FLAG)
    return isinstance(n, int) and not isinstance(n, bool) and n >= 2


def loss_gain_relic_order(ctx: T.Ctx, v: Optional[dict] = None) -> list[tuple[str, str]]:
    """User default (2026-11-13 16:49–16:50, manual §4.9 「探测先锋（负面，必换）> 薄行囊（交 8 锭藏）> 用过的失落之钥 >
    16 锭无用藏 > 其他过手藏」): the collectibles we may hand over, best first, as (name, why).  never_give (结局道具 /
    源私钥 / 涂装阿戈尔 …) and the kept tiers (relic_tiers must / good, data keep) are never offered.  Data:
    special_nodes.loss_gain.user_default.order (overlay 89d)."""
    st = ctx.state
    lg = pe.pd_get(ctx.pd, "special_nodes.loss_gain", {}) or {}
    cfg = lg.get("user_default") if isinstance(lg.get("user_default"), dict) else {}
    never = [pe.norm(x) for x in (lg.get("never_give") or [])]
    tiers = _relic_lists(ctx)
    must, good, _skip = tiers
    keep = [pe.norm(x) for x in list(cfg.get("keep") or []) + (must if cfg.get("keep_must", True) else [])
            + (good if cfg.get("keep_good", True) else []) if x]
    if WIN_LG_BAG_ON:
        # WIN-LG-BAG (皮丶蛋丶丶 BV1BHWa6DEoq #28 gave 薄行囊 → 撕咬的渴望, won; DB is_consumable_or_one_shot = 1, 零件箱容量+4
        # is paid on pickup — the user's own words 「交一次性已生效的」): a held 薄行囊 is no longer kept
        keep = [x for x in keep if x != pe.norm("薄行囊")]
    relics = [r for r in (getattr(st, "relics", None) or [])
              if not any(n and (pe.norm(r).startswith(n) or n in pe.norm(r)) for n in never)]
    pats = [pe.norm(x) for x in cfg.get("keep_patterns") or ["新典训"] if x]
    out: list[tuple[str, str]] = []
    from bfpilot import policy_loot as loot
    residual = loot.relic_evals(relics, None, ctx, mode="keep")
    # The user's exchange order sets the price bands. Within each band prefer losing the
    # least remaining benefit; a paid-out reward has different value from a new pickup.
    if LG_TAIL_ON:
        relics.sort(key=lambda name: residual[name].score if name in residual else 30.0)

    def kept(r: str) -> bool:
        n = pe.norm(r)
        return n in keep or any(p in n for p in pats)

    def add(r: str, why: str) -> None:
        if all(r != x for x, _ in out):
            e = residual.get(r)
            if e is not None and "next_recruit" in e.flags and pe.norm(r) == pe.norm(st.flags.get("pending_next_op_relic") or ""):
                return  # giving it now would forfeit the next recruit's active benefit
            if e is not None and e.combat >= 10 and e.fit in ("full", "partial") and not spent(r):
                return
            if e is not None and "unknown_name" not in e.flags:
                why += "；保留价值：" + e.why(2)
            out.append((r, why))

    tail = _lg_tail_cfg(ctx)
    hard_keep = [pe.norm(x) for x in cfg.get("keep") or [] if x
                 and not (WIN_LG_BAG_ON and pe.norm(x) == pe.norm("薄行囊"))]

    def spent(r: str) -> bool:
        """VOD-QY-LG-01: an already-used one-shot relic (DB is_consumable_or_one_shot, or the data list) — the data list
        outranks the must / good tiers (囊中骨 is 'good', 迷藏 'must'), never the explicit keep list / patterns."""
        n = pe.norm(r)
        if tail and _lg_listed_spent(r, tail, st.floor):
            return n not in hard_keep and not any(p in n for p in pats)
        return _relic_one_shot(r) and not kept(r)

    order = cfg.get("order") or ["探测先锋", "8锭藏", "用过的失落之钥", "16锭无用藏", "过手藏"]
    jw_exchange = st.floor == 2 and squad_profile(ctx) == CIV
    jw_preferred = set()
    first_bag_offer = None
    probe_late = GR_CIV_PROBE_ON and squad_profile(ctx) == CIV and not civ_probe_trade_ok(ctx)
    if probe_late:
        # GR-CIV-PROBE (金乌 5:29–5:33, CIV-77): 文明开化 hands 探测先锋 over only after 黑流地脉 / ≥2 stacks → last
        order = [s for s in order if str(s) != "探测先锋"] + ["探测先锋"]
    for step in order:
        step = str(step)
        before_step = len(out)
        if step == "探测先锋" and probe_late:
            for r in relics:
                if pe.norm("探测先锋") in pe.norm(r):
                    add(r, "探测先锋: 文明开化没遇到黑流地脉 / 层数 <2 → 排在最后(金乌 CIV-77)")
        elif step == "探测先锋":
            for r in relics:
                if pe.norm("探测先锋") in pe.norm(r):
                    add(r, "探测先锋: 负面藏品, 必换")
        elif step.startswith("8锭") and tail and tail.get("bag_step_spent_only", True):
            # VOD-QY-LG-01 / BUG-QY-01 (幻术杯 青云 BV1D9Wb6wEiY 43:15 / 1:36:22 / 2:06:22): the 薄行囊 step hands over an
            # 8-锭 relic that has already paid out (林中小手 / 囊中骨 / 人事部铜印 …); an active stat relic judged useless
            # (舞者手链 10% 闪避) waits for the end of the §4.9 tail
            for r in relics:
                pr = _relic_price(r)
                if pr is not None and pr <= 8 and pe.norm("薄行囊") not in pe.norm(r) and spent(r):
                    add(r, f"{pr}锭(N档)已生效的一次性藏品: 只有 8 锭藏能换出薄行囊")
        elif step.startswith("8锭"):
            for r in relics:
                pr = _relic_price(r)
                if (pr is not None and pr <= 8 and not kept(r) and pe.norm("薄行囊") not in pe.norm(r)
                        and (_relic_one_shot(r) or _relic_junk(r, ctx, tiers=tiers))):
                    add(r, f"{pr}锭(N档){'已生效的一次性' if _relic_one_shot(r) else '没用的'}藏品: 只有 8 锭藏能换出薄行囊")
        elif "失落之钥" in step:
            for r in relics:
                if pe.norm("失落之钥") in pe.norm(r) and _lost_key_used(ctx):
                    add(r, "失落之钥已经用过(指挥等级 10 的 50 锭已拿)")
        elif step.startswith("16锭"):
            for r in relics:
                if _relic_price(r) == 16 and not _relic_one_shot(r) and not kept(r) and _relic_junk(r, ctx, tiers=tiers):
                    e = residual.get(r)
                    if jw_exchange and e is not None and "unknown_name" not in e.flags and max(e.combat, e.economy, e.ending) <= 0:
                        jw_preferred.add(r)
                    add(r, "16锭无用藏(没有对应体系 / 跳过档; 可能换到锈蚀的铁锤)"
                        + ("；金乌二层先换战力藏" if r in jw_preferred else ""))
        elif step in ("过手藏", "one_shot_relic") and tail:
            # VOD-QY-LG-01: the §4.9 tail 「其他过手藏 / 一次性已生效」 — used one-shot relics first (林中小手 / 囊中骨 /
            # 凉拌海草-γ / 五层起的迷藏), then the useless 8-锭 relics (relic_tiers.skip / effect_skip)
            for r in relics:
                if spent(r):
                    add(r, "一次性收益已经拿到的过手藏" if _relic_one_shot(r) else
                        f"已经用过 / 后面用不上的藏品({tail.get('id', 'VOD-QY-LG-01')})")
            if tail.get("junk_8_last", True):
                for r in relics:
                    pr = _relic_price(r)
                    if pr is not None and pr <= 8 and not kept(r) and pe.norm("薄行囊") not in pe.norm(r) \
                            and _relic_junk(r, ctx, tiers=tiers):
                        add(r, f"{pr}锭没用的藏品(评级表跳过档 / 没有对应体系; 排在一次性藏品后面, VOD-QY-LG-01)")
        elif step in ("过手藏", "one_shot_relic"):
            for r in relics:
                if _relic_one_shot(r) and not kept(r):
                    add(r, "一次性收益已经拿到的过手藏")
        if step.startswith("8锭") and first_bag_offer is None and len(out) > before_step:
            first_bag_offer = before_step
    if MJ2_EV02_ON:
        # VOD-MJ2-EV-02 / GAP-MJ2-05 (丶明久 BV1wFxs66EYs 43:18 四层交 天穹尘埃, 1:19:32 五层 / 1:56:53 余径岛 交 囊中骨, 复原藏品 →
        # 继续赞助 each time; E10 / E18: the pilot left): these two may be handed over even when the relic tiers keep them —
        # last in the order, never the explicit keep list / 新典训; still ONE collectible, never parts (user 11-13 16:50)
        for r in relics:
            n = pe.norm(r).strip("《》")
            if any(n == pe.norm(x) for x in MJ2_LG_TRADE) and n not in hard_keep and not any(p in n for p in pats):
                add(r, "赢家交过的藏品(VOD-MJ2-EV-02 丶明久 回滚文明交 天穹尘埃 / 囊中骨)")
    if jw_preferred and first_bag_offer is not None:
        # Promote only relics that passed add() and have no remaining numeric benefit.
        # Keep 探测先锋 and all other entries ahead of the first 8-ingot gamble in place.
        rest = out[first_bag_offer:]
        out[first_bag_offer:] = ([entry for entry in rest if entry[0] in jw_preferred]
                                + [entry for entry in rest if entry[0] not in jw_preferred])
    return out


# VOD-MJ2-EV-02 / GAP-MJ2-05: collectibles the 回滚文明 may take besides the §4.9 order (丶明久 traded them three times)
MJ2_EV02_ON = True
MJ2_LG_TRADE = ("天穹尘埃", "囊中骨")


LG_TAIL_KEY = "vod_qy.loss_gain_tail"
LG_TAIL_ON = True                       # module switch (VOD-QY-LG-01; old exact tests patch it off)


def _lg_tail_cfg(ctx: T.Ctx) -> dict:
    if not LG_TAIL_ON:
        return {}
    c = pe.pd_get(ctx.pd, LG_TAIL_KEY, None)
    return c if isinstance(c, dict) and c.get("enabled", True) else {}


def _lg_listed_spent(r: str, tail: dict, floor: Optional[int]) -> bool:
    n = pe.norm(r)
    if any(pe.norm(x) and pe.norm(x) == n for x in tail.get("spent_relics") or []):
        return True
    if any(s and n.endswith(pe.norm(s)) for s in tail.get("spent_suffixes") or []):
        return True
    for name, f0 in (tail.get("spent_from_floor") or {}).items():
        if pe.norm(name) == n and floor is not None and isinstance(f0, (int, float)) and int(floor) >= int(f0):
            return True
    return False


_SWAP_LINE_RE = re.compile(r"失与得·交换页\((收藏品|零件)\)")
_SWAP_ITEM_RE = re.compile(r"([^|@]+?)@(\d+),(\d+)")


def loss_gain_swap_page(info: list) -> Optional[dict]:
    """ark 「失与得·交换页(收藏品): … | 可交换N个(名字是按图标认的): 名字@x,y | ?(最像 X, 没认准)@x,y | … | 已选中 名字: … |
    确认交出: 失去, 并等待@x,y | 上一步@x,y」 (arknights-fast roguelike.md 11-13 18:20) → {what, items: [(name, xy,
    sure)], selected, confirm_xy, back_xy}.  None when no such line."""
    for ln in info or []:
        m = _SWAP_LINE_RE.search(ln or "")
        if not m:
            continue
        out: dict = {"what": m.group(1), "items": [], "selected": None, "confirm_xy": None, "back_xy": None}
        for seg in ln.split("|"):
            seg = seg.strip()
            if "失去, 并等待@" in seg or "失去，并等待@" in seg:
                mm = re.search(r"@(\d+),(\d+)", seg)
                out["confirm_xy"] = (int(mm.group(1)), int(mm.group(2))) if mm else None
                continue
            if seg.startswith("上一步@"):
                mm = re.search(r"@(\d+),(\d+)", seg)
                out["back_xy"] = (int(mm.group(1)), int(mm.group(2))) if mm else None
                continue
            if seg.startswith("已选中"):
                out["selected"] = seg[len("已选中"):].split(":")[0].split("：")[0].strip() or None
                continue
            if seg.startswith("可交换") and ":" in seg:
                seg = seg.split(":", 1)[1].strip()          # 「可交换N个(名字是按图标认的): 名字@x,y」
            mm = _SWAP_ITEM_RE.fullmatch(seg)
            if not mm or "请选择" in seg:
                continue
            name = mm.group(1).strip()
            sure = not name.startswith("?")
            name = re.sub(r"\(已选中\)$", "", name).strip()
            name = re.sub(r"\(或 .*\)$", "", name).strip() if sure else name
            out["items"].append((name, (int(mm.group(2)), int(mm.group(3))), sure))
        return out
    return None


def loss_gain_swap_handoff(info: list, st: T.RunState) -> Optional[str]:
    """The swap page is an UNKNOWN page for the pilot (no input there, H-07), so it is handed to the user — with the
    exact collectible to give (flags.loss_gain_give, then the rest of flags.loss_gain_give_order) and its tap point when
    ark named its icon.  A 零件 swap page → 「上一步」 (parts are never given unless the user asked)."""
    sp = loss_gain_swap_page(info)
    if sp is None:
        return None
    fl = st.flags or {}
    if sp["what"] == "零件" and not fl.get(LG_PARTS_FLAG):
        back = sp.get("back_xy")
        return ("失与得·交换页(零件): 默认不交零件(用户 2026-11-13 16:50) → 请点「上一步」"
                + (f"@{back[0]},{back[1]}" if back else "") + " 回到事件选项, 选「复原藏品」或离开")
    order = [str(x) for x in (fl.get("loss_gain_give_order") or [])]
    give = fl.get("loss_gain_give")
    if give and give not in order:
        order.insert(0, str(give))
    found = None
    for want in order:
        for name, xy, sure in sp["items"]:
            if sure and pe.norm(want) and (pe.norm(want) in pe.norm(name) or pe.norm(name) in pe.norm(want)):
                found = (want, xy)
                break
        if found:
            break
    listing = "、".join(f"{n}@{x},{y}" for n, (x, y), _s in sp["items"]) or "(图标没数出来)"
    if found:
        msg = (f"失与得·交换页(收藏品): 只交一件「{found[0]}」 → 点 {found[1][0]},{found[1][1]}, 左下角确认是它后点「失去, 并等待」"
               + (f"@{sp['confirm_xy'][0]},{sp['confirm_xy'][1]}" if sp.get("confirm_xy") else ""))
    else:
        msg = (f"失与得·交换页(收藏品): 按顺序交 {' > '.join(order) or '(没有记录)'} 里的第一件; 图标列表: {listing} "
               "(带 ? 的没认准, 点一下看左下角名字)")
    return msg + "；换完下一页选「有点可疑」(不选继续赞助)。交换页 pilot 不点(未知页面不输入, H-07), 请你来换 " \
                 f"({LG_USER_RULE} 用户 2026-11-13 16:50 / 手册01§4.9)"


# GAP-MJ-01 (丶明久 BV1uK4u6LEL1 E11 四层回滚文明 `002968000`: the pilot left although 《杜林地上环游记》 (护盾+4, DB
# is_consumable_or_one_shot 1) was tradable): ark read the 复原藏品 banner by its subtitle 「拿出珍藏赞(助研究)」 (选项2 复原零件
# = 「拿出工具赞助研究」), so 「复原藏品」 was never found and the reason claimed nothing could be traded.  The subtitle now names
# the option; a relic name read without its 《》 (or with them) is matched against the DB either way.
MJ_GAP01_ON = True
MJ_GAP01_RESTORE_SUB = ("拿出珍藏",)


def _lg_restore_opt(ev: EventPage) -> Optional[EventOption]:
    o = _opt(ev, ["复原藏品"])
    if o is not None or not MJ_GAP01_ON:
        return o
    return next((x for x in ev.options if any(s in pe.norm(x.title + (x.effect or "") + (x.raw or ""))
                                              for s in MJ_GAP01_RESTORE_SUB)
                 and "工具" not in pe.norm(x.title)), None)


def _loss_gain_main(ev: EventPage, ctx: T.Ctx):
    """R-N-30..33 (回滚文明 = 失与得).  Swaps need a selection UI we have not recorded → ask the user."""
    v = pe.rule_vars(ctx)
    cites = ["R-N-31", "R-N-32", "R-N-33", pe.cite_of(ctx.pd, "special_nodes.loss_gain") or "手册01§4.9"]
    burn = _opt(ev, ["等待结果", "复原“文明”", "复原\"文明\""])
    if burn is not None and v.get("target_ending") == "III" and v.get("need_burn_civilization"):
        return burn.title, "结局Ⅲ线需要焚毁“文明” → 交随机 2 个自然物(先卖掉值钱自然物)", cites, {}
    take = _opt(ev, ["接过藏品", "接过零件"])
    if take is not None and len(ev.options) == 1:
        return take.title, f"收下交换结果「{take.title}」", cites, {}
    restore = _lg_restore_opt(ev)
    if restore is None and _opt(ev, ["有点可疑"]) is not None:
        o = _opt(ev, ["有点可疑"])
        return o.title, "交换后见好就收(有点可疑)", cites, {}
    if not loss_gain_parts_ok(ctx):
        # user 2026-11-13 16:49–16:50 (run 25 F3 「这些都很值钱啊，返回上一步」（手动操作偏好）「不要再换了，这是好东西」), made
        # the default everywhere 2026-11-13 20:30: 复原藏品 (never 复原零件 unless the user asks), ONE collectible in the
        # manual §4.9 order, then 有点可疑(见好就收) — never 继续赞助
        order = loss_gain_relic_order(ctx, v)
        hg, hwhy = hammer_goal(ctx, v)
        if order and restore is not None:
            give, gwhy = order[0]
            names = [n for n, _w in order]
            why = (f"失与得: 复原藏品, 只交一件藏品「{give}」({gwhy}); 顺序 {' > '.join(names)}; 不交零件, 换完选「有点可疑」"
                   "(用户 2026-11-13 16:50 / 手册01§4.9)")
            if hg:
                why += (f"; 五层目标锈蚀的铁锤(商店 -50%; {hwhy}, VOD-XL2-LG-01 血狼 2:59:40): "
                        "拿到铁锤后本层商店都要进")
            return restore.title, why, cites + [LG_USER_RULE, "手册01§4.9", LG_USER_KEY] + (
                ["VOD-XL2-LG-01"] if hg else []), \
                {"flags.loss_gain_give": give, "flags.loss_gain_give_order": names,
                 "flags.loss_gain_give_floor": ctx.state.floor}
        leave = _opt(ev, ["离开", "远离这个疯子"]) or pe.leave_option(ev.options)
        if leave is not None:
            return leave.title, ("没有可以交的藏品(探测先锋 / 8锭藏 / 用过的失落之钥 / 16锭无用藏 / 一次性已生效藏) → 离开; "
                                 "零件不交(用户 2026-11-13 16:50)"), cites + [LG_USER_RULE], {}
        nxt = _single(ev)
        if nxt is not None and pe.find_option([nxt], ["继续赞助", "复原零件"]) is None:
            return nxt.title, f"失与得后续页「{nxt.title}」", cites, {}
        return None, "失与得页面没有认出的选项(不选复原零件 / 继续赞助)", cites + ["H-07", LG_USER_RULE], {}
    goods = loss_gain_goods(ctx, v)
    hg, hwhy = hammer_goal(ctx, v)
    if hg:
        # VOD-XL2-LG-01 (血狼 BV1y2xh6aEHY 2:59:40 「该换铁锤啦」): F5 失与得 aims for 锈蚀的铁锤 — user rule: ONE collectible
        # in the §4.9 order, never a part (unless the user asks), then 有点可疑
        goods = [x for x in goods if "零件" not in x and not x.startswith("结构性原理")]
        if goods and restore is not None:
            what = "、".join(goods)
            return None, (f"失与得(五层, {hwhy}): 目标锈蚀的铁锤(商店 -50%) → 只交一件藏品, 按顺序: {what}"
                          "（不交零件；换完选「有点可疑」）。交换的选择界面还没录过, 请你来换；拿到铁锤后本层的商店都要进"
                          "(VOD-XL2-LG-01 血狼 2:59:40 / 3:21:40)"),                 cites + ["VOD-XL2-LG-01", "H-07", "special_nodes.loss_gain"],                 {"_guess": f"复原藏品, 交 {goods[0]}"}
    if goods and restore is not None:
        what = "、".join(goods)
        return None, (f"失与得: 按攻略该换 → 交出顺序: {what}（overlay 48 give_priority, 金乌胜）。交换的选择界面还没录过, 请你来换；我会截图给识图 session 做 swapgive"), cites + ["H-07", "special_nodes.loss_gain"], \
            {"_guess": f"复原藏品/零件, 换掉 {what}"}
    leave = _opt(ev, ["离开", "远离这个疯子"]) or pe.leave_option(ev.options)
    if leave is not None:
        return leave.title, "没有要换的东西, 不走复原文明线 → 离开", cites, {}
    nxt = _single(ev)
    if nxt is not None:
        return nxt.title, f"失与得后续页「{nxt.title}」", cites, {}
    return None, "失与得页面没有认出的选项", cites + ["H-07"], {}


HAMMER_GOAL_KEY = "special_nodes.loss_gain.hammer_goal"
HAMMER = "锈蚀的铁锤"

# VOD-ZS-HM-01 (weak, 哲三 BV1iaW16HEoT 1:51:33–1:51:35: 六层紧急「不解之缘」掉了锈蚀的铁锤, 之后没有商店 → 铁锤白拿; 解说
# 「铁锤来晚了」) + VOD-PM-EC-01 / VOD-ZS-EC-01 (138 锭进熄日没花).  Holding the hammer (商店半价) on floors 4–6:
#  · an unvisited 诡意行商 gets a modest bonus on top of its value (M-XL2-LG-02 already lifts all shops to ≥90 from
#    floor 5; this one also covers floor 4 and puts the green shop ahead of the 黄店);
#  · on the run's last floor (policy_shop.run_last_floor) a 诡意行商 already visited once is worth one revisit while the
#    cash is ≥ revisit_cash — the hammer came after the floor's last shop, and policy_shop.final_shop_spend (PM-EC-01)
#    spends the cash there instead of carrying it into the boss.
ZS_HM01_ON = True               # test switch: VOD-ZS-HM-01 hammer → green shop bonus / last-floor revisit (cash not stranded)
ZS_HM01_FLOORS = (4, 5, 6)
ZS_HM01_BONUS = 10.0
ZS_HM01_REVISIT_VALUE = 20.0
ZS_HM01_REVISIT_CASH = 30
ZS_HM01_CITES = ["VOD-ZS-HM-01", "VOD-PM-EC-01", "哲三 BV1iaW16HEoT 1:51:33"]
WIN_HAMMER_BONUS_ON = True      # WIN-RT-HAMMER (2026-11-15 winners' adoption): unvisited 诡意行商 with the hammer +60
WIN_HAMMER_BONUS = 60.0


def hammer_shop_bonus(gn: GNode, ctx: T.Ctx, vars: Optional[dict]) -> tuple[float, str]:
    """VOD-ZS-HM-01: (bonus, why) for a 诡意行商 while holding 锈蚀的铁锤 on floors 4–6; (0, '') = rule silent.
    Unvisited → +ZS_HM01_BONUS.  Visited once (ShopMemo.visits < 2) on the run's last floor with cash ≥ ZS_HM01_REVISIT_CASH
    → ZS_HM01_REVISIT_VALUE (a revisit, so the cash is not stranded; PM-EC-01 spends it there)."""
    if not ZS_HM01_ON or gn.kind != K.STRANGE_SHOP or not pe.holds(ctx.state, HAMMER):
        return 0.0, ""
    v = vars or {}
    floor = v.get("floor") if v.get("floor") is not None else ctx.state.floor
    if floor is None or int(floor) not in ZS_HM01_FLOORS:
        return 0.0, ""
    if not gn.visited:
        if WIN_HAMMER_BONUS_ON:
            # WIN-RT-HAMMER (余余银 BV1npW16tEU5 M8: two 诡意行商 on F5 with the hammer, both bought out): +60 so the
            # plan chains every reachable 绿店 instead of preferring the 秘境 (offline 281 vs 227)
            return WIN_HAMMER_BONUS, (f"持锈蚀的铁锤(商店半价): 诡意行商 +{WIN_HAMMER_BONUS:g}(WIN-RT-HAMMER 余余银 M8; "
                                      f"VOD-ZS-HM-01)")
        return ZS_HM01_BONUS, f"持锈蚀的铁锤(商店半价): 诡意行商 +{ZS_HM01_BONUS:g}(VOD-ZS-HM-01, 哲三 1:51:33)"
    try:
        from bfpilot import policy_shop as PS             # lazy: policy_shop imports policy_nodes lazily too
        last = PS.run_last_floor(ctx)
    except Exception:                                  # noqa: BLE001 - an extra bonus never breaks the route
        return 0.0, ""
    if int(floor) != int(last):
        return 0.0, ""
    fm = (ctx.state.floors or {}).get(str(floor))
    memo = fm.shops.get(T.cell_key(gn.cell)) if fm is not None else None
    if int(getattr(memo, "visits", 1) or 1) >= 2:
        return 0.0, ""
    cash = v.get("cash")
    if cash is None:
        cash = ctx.state.ingots
    if cash is None or cash < ZS_HM01_REVISIT_CASH:
        return 0.0, ""
    return ZS_HM01_REVISIT_VALUE, (f"本局最后一层、持锈蚀的铁锤、现金 {cash} ≥{ZS_HM01_REVISIT_CASH}: 回访诡意行商半价花掉, "
                                   f"别带进 boss(VOD-ZS-HM-01 + VOD-PM-EC-01, 哲三 138 锭没花)")


def shops_unvisited(ctx: T.Ctx, floor: Optional[int], g: Optional[FloorGraph] = None) -> Optional[int]:
    """诡意行商 + 秘境行商 cells on this floor not visited yet (the map graph, else the floor memory); None = unknown."""
    kinds = (K.STRANGE_SHOP, K.SECRET_SHOP)
    if g is not None:
        return sum(1 for c, gn in g.nodes.items() if gn.kind in kinds and not gn.visited and c != g.player)
    mem = floor_mem(ctx, floor)
    if mem is None or not mem.nodes:
        return None
    return sum(1 for m in mem.nodes.values() if m.kind in kinds and not m.visited)


def hammer_goal(ctx: T.Ctx, v: Optional[dict] = None, g: Optional[FloorGraph] = None) -> tuple[bool, str]:
    """VOD-XL2-LG-01 (血狼 BV1y2xh6aEHY 2:59:40 「嗯该换铁锤啦」, 3:00:40 「三个商店搬空」, 3:21:40 「少去了一个商店」):
    on the data floors (5) with cash ≥ cash_min (100, cash on hand) and ≥ shops_min (2) shops still ahead on this floor and
    no 锈蚀的铁锤 yet → the 失与得 trade aims for the hammer.  Unknown shop count → False."""
    cfg = pe.pd_get(ctx.pd, HAMMER_GOAL_KEY, None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return False, "没有铁锤目标数据"
    v = v if v is not None else pe.rule_vars(ctx)
    floor = v.get("floor") if v.get("floor") is not None else ctx.state.floor
    if floor is None or int(floor) not in {int(x) for x in (cfg.get("floors") or [5])}:
        return False, f"第{floor}层不是铁锤层"
    if pe.holds(ctx.state, str(cfg.get("relic") or HAMMER)):
        return False, "已有锈蚀的铁锤"
    cash = v.get("cash")
    if cash is None:
        cash = ctx.state.ingots
    if cash is None or cash < int(cfg.get("cash_min", 100)):
        return False, f"现金 {cash} < {cfg.get('cash_min', 100)}"
    n = v.get("shops_unvisited")
    if n is None:
        n = shops_unvisited(ctx, floor, g)
    if n is None or n < int(cfg.get("shops_min", 2)):
        return False, f"本层没去的商店 {n} < {cfg.get('shops_min', 2)}"
    return True, f"现金 {cash} ≥{cfg.get('cash_min', 100)}、本层还有 {n} 个商店"


def _sleep_corner(ev: EventPage, ctx: T.Ctx):
    cites = ["POLICY§3 安眠一隅", "R-F-52"]
    o = _opt(ev, SLEEP_PREF)
    if o is not None:
        return o.title, f"安眠一隅: 继续「{o.title}」(本层直接结束)[推断排序]", cites, {}
    nxt = _single(ev)
    if nxt is not None and pe.find_option([nxt], SLEEP_NEVER) is None:
        return nxt.title, f"安眠一隅后续页「{nxt.title}」", cites, {}
    if nxt is not None:
        # EV-04: the follow-up page has only 「四处看看」/「触碰图案」 (table kind forced): tap it
        return nxt.title, f"安眠一隅后续页只有「{nxt.title}」(表: forced)", cites + ["events_all surprise"], {}
    return None, "安眠一隅: 只有随机传送类选项", cites + ["H-07"], {}


def fog_color(ev: EventPage) -> Optional[str]:
    text = ev.description or ""
    m = re.search(r"([橙蓝紫绿金红])色的雾气", text)
    if m:
        return FOG_COLORS[m.group(1)]
    concepts = {"舍生忘死": "orange", "灵活调整": "blue", "追溯本源": "purple", "全民皆兵": "green",
                "熔炼历史": "gold", "趋利避害": "red"}
    for k, c in concepts.items():
        if k in text:
            return c
    return None


def _sacrifice_item(o: EventOption) -> Optional[str]:
    txt = (o.effect or "") + " " + (o.raw or "")
    m = re.search(r"[·・]\s*([^\s()（）|]+)", txt)
    if m:
        return canon_item(m.group(1))
    if MJ2_GAP01_ON:
        # GAP-MJ2-01 (丶明久 BV1wFxs66EYs E12 `002922000`: 「或许该挑选一下(消耗零件箱里的1件加工品 报废轮子)」 — no 「·」 before the
        # part, so the 报废轮子 option was not an offering and the pilot thought only 结构性原理 could go): the word after
        # 「加工品」 is the part when it is a known move part (types.MOVE_ITEMS; the 1-件 offering is always a 加工品)
        for mm in _SAC_BARE_RE.finditer(txt):
            n = canon_item(mm.group(1))
            if n in T.MOVE_ITEMS:
                return n
            hit = next((k for k in sorted(T.MOVE_ITEMS, key=len, reverse=True) if n.startswith(k)), None)
            if hit:
                return hit
    return None


MJ2_GAP01_ON = True
_SAC_BARE_RE = re.compile(r"加工品\s*([^\s()（）|·・，,。]+)")


def portal_enter_late(ctx: T.Ctx, fog: Optional[str], enter: Any) -> Optional[str]:
    """VOD-MG-EV-01: the enter condition that replaces a fog row's 'do not enter' (False / None / 'optional') on the
    floors of vod_mg.portal_enter_late {floors, fogs, enter_if} (overlay 89g).  None = rule off / not this floor / fog."""
    cfg = pe.pd_get(ctx.pd, "vod_mg.portal_enter_late", None)
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    if enter not in (False, None, "optional"):
        return None
    floors = list(cfg.get("floors") or [])
    if WIN_RED_FOG_F3_ON and 3 not in floors:
        floors.append(3)          # WIN-RT-REDFOG: 哲三 BV1iaW16HEoT F3 red-fog 溯源 at life 7 with an E2 carry (won)
    if ctx.state.floor not in floors or fog not in (cfg.get("fogs") or []):
        return None
    if WIN_CAVE_F3_ON and ctx.state.floor == 3 and 3 not in (cfg.get("floors") or []):
        # VOD-JN-CAVE-01 (living小唯 BV1jnWz6vEpu 45:08 三层溯源 精二 5 人 → 黑潭 3 战全胜; x2048x 56:36): floor 3 also
        # needs ≥3 formal E2 (the spec's life + shield ≥10 dropped: user 2026-11-15 「不要在意生命值」)
        return f"({cfg.get('enter_if') or 'has_e2_carry'}) and e2_count>=3"
    return str(cfg.get("enter_if") or "has_e2_carry")


WIN_CAVE_F3_ON = True             # VOD-JN-CAVE-01 (2026-11-15): the floor-3 溯源 entry also needs ≥3 E2


WIN_RED_FOG_F3_ON = True          # WIN-RT-REDFOG (2026-11-15 winners' adoption): VOD-MG-EV-01 also on floor 3


# VOD-QY-EV-04 (幻术杯 青云 BV1D9Wb6wEiY 1:49:05–1:49:12, 五层溯源: 交只剩 1 次的坎诺特的触须, 留 2 次的试作外骨骼和 3 次的
# 标准引擎; 解说 1:49:00 「须子也可以交了」): the sacrifice is the 加工品 this floor's committed plan does not use
# (flags.plan_ahead.items), then the one with the fewest uses left, then the old SACRIFICE_PREF order.  never_discard
# stays (结构性原理 etc. never), except vod_handover.portal_sacrifice.last_use_ok (坎诺特的触须) on its LAST use, on
# last_use_floors, when the plan is known and does not use it.  Every other 溯源 gate (fog, life >7, portal_entry_ok,
# ≥3 omni moves after the sacrifice) is unchanged.  Data overlay 89o.
QY04_ON = True                          # module switch (old exact tests patch it off)
QY04_KEY = "vod_handover.portal_sacrifice"
QY04_CITES = ["VOD-QY-EV-04", "青云 BV1D9Wb6wEiY 1:49:05"]


def portal_sacrifice_cfg(ctx: T.Ctx) -> Optional[dict]:
    cfg = pe.pd_get(ctx.pd, QY04_KEY, None)
    if not QY04_ON or not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    return cfg


def _held_uses(item: str, ctx: T.Ctx) -> Optional[int]:
    """Fewest uses left among the held copies of `item` (None = none held / unknown)."""
    us = [p.uses_left for p in ctx.state.parts or [] if pe.norm(canon_item(p.name)) == pe.norm(item)]
    known = [int(u) for u in us if isinstance(u, int) and not isinstance(u, bool)]
    return min(known) if known else None


def _plan_uses(item: str, ctx: T.Ctx) -> Optional[int]:
    """Hops the committed floor plan still makes with `item` (flags.plan_ahead.items); None = no plan for this floor."""
    pa = (ctx.state.flags or {}).get("plan_ahead")
    if not isinstance(pa, dict) or pa.get("floor") != ctx.state.floor:
        return None
    items = pa.get("items") or {}
    return int(sum(int(v or 0) for k, v in items.items() if pe.norm(canon_item(k)) == pe.norm(item)))


def _last_use_ok(item: str, ctx: T.Ctx, cfg: dict) -> bool:
    if pe.norm(item) not in {pe.norm(x) for x in cfg.get("last_use_ok") or []}:
        return False
    fl = cfg.get("last_use_floors") or [5]
    if ctx.state.floor not in [int(x) for x in fl]:
        return False
    return _held_uses(item, ctx) == 1 and _plan_uses(item, ctx) == 0


def _sacrifice_key(item: str, pref_rank: int, ctx: T.Ctx) -> tuple:
    need = _plan_uses(item, ctx)
    uses = _held_uses(item, ctx)
    return (1 if need else 0, uses if uses is not None else 99, pref_rank)


def _sacrifice_why(item: str, ctx: T.Ctx) -> str:
    need, uses = _plan_uses(item, ctx), _held_uses(item, ctx)
    return ("本层规划不用它" if need == 0 else "本层规划未知" if need is None else f"本层规划还要用 {need} 次") + \
        (f", 只剩 {uses} 次" if uses is not None else "")


# VOD-NR-SAC-01 / Q-NR-02 / GAP-NR-02 (幻术杯 x2048x BV1nRWz6GEpy 1:48:39: 四层溯源页三个祭品都是永不丢弃的件 → 交只剩 1 次的
# 坎诺特的触须进「消耗螺旋」, 3 战全胜 +27 锭; user 2026-11-15 「Yes, 1-use items only」): when every offerable part on the
# 溯源 page is never_discard (the old 「祭品只能交永不丢弃的件 → 不进」), 坎诺特的触须 or 老妈妈的融雪 may go if it has
# EXACTLY 1 use left (unknown uses = no).  Any cheaper non-protected part still goes first (this runs only when none can),
# 结构性原理 is never offered whatever its uses.  Every other 溯源 gate (fog, portal_entry_ok, one-leak-kills) unchanged.
NR_SAC01_ON = True              # test switch: VOD-NR-SAC-01 1-use 触须 / 融雪 when only never_discard parts are offered
NR_SAC01_ITEMS = ("坎诺特的触须", "老妈妈的融雪")
NR_SAC01_NEVER = ("结构性原理",)
NR_SAC01_CITES = ["VOD-NR-SAC-01", "Q-NR-02", "GAP-NR-02", "user 2026-11-15 「Yes, 1-use items only」",
                  "x2048x BV1nRWz6GEpy 1:48:39"]


def nr_sac01_pick(sac: list, ctx: T.Ctx) -> Optional[EventOption]:
    """VOD-NR-SAC-01: the 1-use-left 触须 / 融雪 option (one the floor plan does not need first), else None."""
    if not NR_SAC01_ON:
        return None
    ok = {pe.norm(n) for n in NR_SAC01_ITEMS} - {pe.norm(n) for n in NR_SAC01_NEVER}
    cands = []
    for i, o in enumerate(sac):
        item = _sacrifice_item(o)
        if item is None or pe.norm(item) not in ok or _held_uses(item, ctx) != 1:
            continue
        cands.append((1 if _plan_uses(item, ctx) else 0, i, o))
    return min(cands, key=lambda t: (t[0], t[1]))[2] if cands else None


def _portal(ev: EventPage, ctx: T.Ctx):
    """溯源 (误入奇境 entry): fog colour (R-F-66) + threshold (R-F-65: ≥3 omni moves after the sacrifice)."""
    cites = ["R-F-65", "R-F-66", pe.cite_of(ctx.pd, "wonderland_fog") or "手册01§2.7"]
    leave = _opt(ev, ["不应该冒进"]) or pe.leave_option(ev.options)
    sac = [o for o in ev.options if "消耗零件箱里的1件加工品" in pe.norm(o.effect + o.raw) or _sacrifice_item(o)]
    if leave is None and sac and pe.GAP_JN05_ON:
        # GAP-JN-05 (living小唯 BV1jnWz6vEpu 45:08, `002709000.jpg`: three sacrifice rows fill the list, 「不应该冒进」 is the
        # 4th row below the fold): name it anyway — option_decision scrolls the list to find it (bounded), then STOPs
        leave = T.EventOption(index=0, title="不应该冒进", effect="多一事不如少一事", raw="", xy=(0, 0))
    if not sac:
        nxt = _single(ev)
        if nxt is not None:
            return nxt.title, f"溯源后续页「{nxt.title}」", cites, {}
        if leave is not None:
            return leave.title, "溯源: 没有可交的加工品 → 不应该冒进", cites, {}
        return None, "溯源页面没有认出的选项", cites + ["H-07"], {}
    fog = fog_color(ev)
    # user 2026-11-11 no wasted nodes: remember WHICH floor the fog belongs to (map_vars ignores another floor's fog;
    # a stale 红雾 from floor 4 zeroed every floor-5 误入奇境 through M-16)
    memo = {"flags.wonderland_fog": fog or "unknown", "flags.wonderland_fog_floor": ctx.state.floor}
    if fog is None:
        # BUG-YY-05 (余余银 BV1npW16tEU5 1:11:48 / 2:22:39, 绵阳怪兽 BV1i8Wa6LE4k E8): the 溯源 page often shows only the
        # sacrifice options (·试作外骨骼 / ·结构性原理 / ·标准引擎) and no 「X色的雾气」 → the data row wonderland_fog.unknown
        # (overlay 89f) decides; without it the old stop
        if not isinstance(pe.pd_get(ctx.pd, "wonderland_fog.unknown", None), dict):
            return None, "溯源: 认不出雾的颜色(事件描述里没有 X色的雾气)", cites + ["H-07"], {"_guess": "不应该冒进"}
        fog = "unknown"
        cites = cites + ["BUG-YY-05", "wonderland_fog.unknown"]
    wf = pe.pd_get(ctx.pd, f"wonderland_fog.{fog}", {}) or {}
    enter = wf.get("enter")
    label = f"{fog}「{wf.get('concept', '')}」{wf.get('type', '')}"
    if wf.get("note"):
        label += f"(注: {wf['note']})"            # e.g. 源石之城 100 锭封顶 / 洞尾必有商店 (里雪 BV14j3q6jELP 补充 F)
    late = portal_enter_late(ctx, fog, enter)
    if late is not None:
        # VOD-MG-EV-01 (摩根和外公 BV1onWD6PE9e 1:11:57 F4 红雾 → 交气垫底座进「未萌生的摇篮」: 克莱门莎精二 + 三角初华 + 湖中仙女
        # + 小八界落绿店 +13 藏; 绵阳怪兽 BV1i8Wa6LE4k 2:13:33 F5): floors 4–5 enter with a spare 加工品 and an E2 main carry.
        # Only the R-F-66 default changes; every gate below stays (life >7, portal_entry_ok, never 结构性原理, ≥3 moves)
        enter = late
        label += "(四五层: 有精二主C + 多余加工品 → 进, VOD-MG-EV-01)"
        cites = cites + ["VOD-MG-EV-01"]
    ie = pe.pd_get(ctx.pd, "wonderland_fog.inside_encounter", None)      # 芜香芋 BV1UbbC6VECS (route_nodes chunk 3)
    if isinstance(ie, dict) and ie.get("note") and pe.cond(ie.get("if"), ctx)[0]:
        label += f"(洞内: {ie['note']})"
    if enter is False or enter is None:
        if leave is None:
            return None, f"溯源 {label}: 不进, 但没找到离开选项", cites, memo
        return leave.title, f"溯源 {label}: 默认不进(R-F-66)", cites, memo
    # events_all portal*: every entry row needs life>7 (user rule H-06) and user_ok_event_battle (the hole's battles,
    # Q-10); otherwise the table's default 不应该冒进 (verify 2026-11-11)
    pv = pe.rule_vars(ctx)
    # user 2026-11-11 no wasted nodes: portal_entry_ok = the explicit flag, else no_wasted_nodes.portal_default
    # (life>7 and the team can fight: the hole's battles use the next floor's maps, losing inside ends the run)
    kill = pe.one_leak_kills(ctx)                       # VOD-NA-LIFE-01: one leak kills → no 误入奇境 either
    if kill and pe.life_for_rules(ctx.state) >= 8 and pv.get("portal_entry_ok"):
        cites = cites + list(pe.NA_LIFE01_CITES)
        if leave is None:
            return None, f"溯源 {label}: {kill} → 不进, 但没找到离开选项", cites + ["H-07"], memo
        return leave.title, f"溯源 {label}: {kill} → 不进(洞里的作战都是可以不打的作战)", cites, memo
    life_block = pe.life_for_rules(ctx.state) < 8 and not USER_PORTAL_RELAX_ON     # user 2026-11-14: no life >7 gate
    if life_block or not pv.get("portal_entry_ok"):
        why = "生命≤7/未知(H-06)" if life_block else \
            ("未允许事件战斗(user_ok_event_battle=false, Q-10)" if ctx.state.flags.get("user_ok_event_battle") is False
             else "队伍不够硬(没有精二主C / flags.strong_team; no_wasted_nodes.portal_default)") + \
            "; 要进就 state set flags.user_ok_event_battle=true"
        if leave is None:
            return None, f"溯源 {label}: {why} → 不进, 但没找到离开选项", cites + ["H-06", "Q-10"], memo
        return leave.title, f"溯源 {label}: {why} → 不进(表 portal: 默认不应该冒进)", \
            cites + ["events_all", "H-06", "Q-10"], memo
    if enter == "optional":
        return None, f"溯源 {label}: 可进可不进(我方第5局未进), 请你决定", cites, {**memo, "_guess": "不应该冒进"}
    if isinstance(enter, str):
        cv = dict(pv)
        if cv.get("has_e2_carry") is None:                 # 源石之城 needs a carry (昀屿 BV1VpMB6nEp2, C-RN-22)
            ops = _ops()
            try:
                cv["has_e2_carry"] = ops.build_vars(ctx).get("has_e2_carry") if ops is not None else None
            except Exception:                              # noqa: BLE001
                pass
        if cv.get("e2_count") is None and "e2_count" in enter:     # VOD-JN-CAVE-01: formal E2 members
            cv.update({k: v_ for k, v_ in pe.vod_mg_vars(ctx, cv).items() if k == "e2_count"})
        val, miss = pe.cond(enter, ctx, cv)
        if not val:
            if leave is None:
                return None, f"溯源 {label}: 条件 {enter} 不满足, 但没找到离开选项", cites, memo
            return leave.title, f"溯源 {label}: 进入条件 {enter} " + ("不成立" if val is False else f"未知(缺{miss})") + \
                " → 不进", cites, memo
    # enter: pick the cheapest sacrifice, then check the threshold
    never = {pe.norm(n) for n in (pe.pd_get(ctx.pd, "never_discard", []) or [])}
    best, best_rank = None, None
    sq = portal_sacrifice_cfg(ctx)
    for o in sac:
        item = _sacrifice_item(o)
        if item is None:
            continue
        if pe.norm(item) in never and not (sq and _last_use_ok(item, ctx, sq)):
            continue
        pref = SACRIFICE_PREF.index(item) if item in SACRIFICE_PREF else 50
        planned, uses, order = _sacrifice_key(item, pref, ctx) if sq else (0, 0, pref)
        # C01-57: keep a spring or 小八界 for the extra step inside 消耗螺旋; committed route uses come first.
        keep_for_cave = (fog == "orange" and item in ("重弹簧", "小八界")
                         or fog == "red" and ctx.state.floor == 5 and item in ("融雪", "小八界"))
        rank = (planned, keep_for_cave, uses, order)
        if best_rank is None or rank < best_rank:
            best, best_rank = o, rank
    if sq and best is not None:
        cites = cites + list(QY04_CITES)
    if best is None:
        best = nr_sac01_pick(sac, ctx)                         # VOD-NR-SAC-01: a never_discard part on its last use
        if best is not None:
            cites = cites + list(NR_SAC01_CITES)
            label += f"(只剩永不丢弃的件: 交只剩 1 次的「{_sacrifice_item(best)}」, VOD-NR-SAC-01)"
    if best is None:
        if leave is None:
            return None, f"溯源 {label}: 可交的都是永不丢弃的件", cites, memo
        return leave.title, f"溯源 {label}: 祭品只能交永不丢弃的件(结构性原理等) → 不进", cites + ["R-L-31"], memo
    item = _sacrifice_item(best)
    if not ctx.state.parts:
        return None, f"溯源 {label}: 零件箱内容未知, 无法算交完祭品后的全向移动次数", cites, \
            {**memo, "_guess": f"交「{item}」进入"}
    need = int(pe.pd_get(ctx.pd, "thresholds.wonderland_min_omni_moves_after_sacrifice", 3) or 3)
    left = omni_moves(ctx, exclude=item)
    if left < need and not USER_PORTAL_RELAX_ON:                  # user 2026-11-14: the ≥3-moves gate is off
        if leave is None:
            return None, f"溯源 {label}: 交完「{item}」只剩 {left} 次全向移动 < {need}", cites, memo
        return leave.title, f"溯源 {label}: 交完「{item}」只剩 {left} 次全向移动 < {need}(树洞里打输=整局结束) → 不进", \
            cites, memo
    how = (f"交本层用不上、剩余次数最少的「{item}」({_sacrifice_why(item, ctx)}, VOD-QY-EV-04 青云 1:49:05)" if sq
           else f"交最便宜的「{item}」")
    if _f4portal_event(ctx):
        # Q-MJ2-01: the floor plan spent the last AP to get here on purpose — the user's answer replaces the events_all
        # low-confidence stop (EVT-LOW) for this entry; the fog rows / offering rules above still decided it
        how += "; 四层最后 1 行动力进奇境, 出来行动力 0 接受追猎(Q-MJ2-01, 用户 11-17「Yes, allow on F4」)"
        cites = cites + list(MJ2_F4PORTAL_CITES)
    # Freeze the OUTER floor budget on confirmed entry. The next map/plan belongs to the cave.
    memo["flags.orange_outer_spare"] = None
    memo["flags.orange_outer_moves"] = []
    memo["flags.cave_bagua_reserved"] = False
    if ctx.state.floor in (4, 5):
        route_before = ctx.state.flags.get("plan_ahead") or {}
        arrival = ctx.state.flags.get("_last_go") or {}
        legs_before = route_before.get("legs") or []
        if (arrival.get("floor") == route_before.get("floor") == ctx.state.floor
                and isinstance(arrival.get("step"), int) and isinstance(route_before.get("step"), int)
                and arrival["step"] >= route_before["step"] and legs_before
                and legs_before[0].get("cell") == arrival.get("cell") and legs_before[0].get("purpose") == "visit"):
            memo["flags.cave_bagua_reserved"] = any(lg.get("via") == "小八界" for lg in legs_before[1:])
    if ctx.state.floor == 5 and fog in ("orange", "unknown"):
        # A later cave title can resolve an unreadable entry. Overwrite stale fog from a previous portal.
        memo.update({"flags.wonderland_fog_floor": 5, "flags.wonderland_fog": fog})
        pa = ctx.state.flags.get("plan_ahead") or {}
        hop = ctx.state.flags.get("_last_go") or {}
        visits, legs = pa.get("visits") or [], pa.get("legs") or []
        if (pa.get("floor") == hop.get("floor") == 5 and isinstance(pa.get("step"), int)
                and isinstance(hop.get("step"), int) and hop["step"] >= pa["step"]
                and pa.get("end") == "exit" and pa.get("confirmed_exit") and visits and legs
                and legs[0].get("purpose") == "visit" and visits[0].get("kind") == K.WONDERLAND.value
                and legs[0].get("cell") == visits[0].get("cell") == hop.get("cell")
                and isinstance(ctx.state.ap, int) and all(isinstance(lg.get("ap"), int) for lg in legs[1:])):
            spare = ctx.state.ap - sum(lg["ap"] for lg in legs[1:]) - int(pa.get("reserve_ap") or 0)
            if isinstance(pa.get("ap_left"), int):
                spare = min(spare, pa["ap_left"] - int(pa.get("reserve_ap") or 0))
            if spare > 0:
                memo["flags.orange_outer_spare"] = spare
                remaining = Counter(lg["via"] for lg in legs[1:] if lg.get("via") in T.MOVE_ITEMS)
                memo["flags.orange_outer_moves"] = {"step": ctx.step, "uses": dict(remaining)}
    return best.title, f"溯源 {label}: 进(雾分 {wf.get('score')}), {how}, 之后还剩 {left} 次全向移动", \
        cites, memo


def _f4portal_event(ctx: T.Ctx) -> bool:
    """Q-MJ2-01 at the 溯源 page: floor 4, ending IV, not 文明开化, AP ≤1 (the last AP was spent to reach it) or unknown."""
    st = ctx.state
    if not MJ2_F4_PORTAL_HUNT_ON or st.floor != MJ2_F4PORTAL_FLOOR or squad_profile(ctx) == CIV:
        return False
    if getattr(st, "target_ending", None) != "IV" or st.flags.get(f"hunt_ack_f{st.floor}") is False:
        return False
    ap = st.ap
    return not (isinstance(ap, int) and not isinstance(ap, bool) and ap > 1)

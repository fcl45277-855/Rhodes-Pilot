"""bfpilot.types - shared data types and constants of the blackflow pilot.

Pure data + tiny pure helpers: no I/O, no network, no imports from other bfpilot modules.
Python 3.10+ (runs on 3.13), stdlib only.  Owner: implementer A (written FIRST, verbatim from DESIGN.md
Appendix T).  Any change to a name, field or default here is a DESIGN.md change: tell every implementer.

Coordinate conventions (used everywhere):
  XY   = (x, y)   tap point in the 1280x720 frame (ark coordinates).
  Rel  = (dx, dy) lattice offset from the PLAYER: dx > 0 = right (→), dy > 0 = DOWN (↓).
                  ark '[→1↑2]' == (1, -2); '0' == (0, 0).  Same sign convention as ark's internal (i, j).
  Cell = (c, r)   absolute cell on the current floor: c from the left, r from the TOP, 0-based, in the
                  full-floor grid (整层地图 / MAA template).  cell = anchor.player_cell + rel.
"""
from __future__ import annotations

import dataclasses
import enum
from functools import lru_cache
import os
import re
from dataclasses import dataclass, field
from typing import Any, Optional, Union

# ----------------------------------------------------------------------------------------------------------
# basic aliases, ports, paths
# ----------------------------------------------------------------------------------------------------------
XY = tuple[int, int]
Rel = tuple[int, int]
Cell = tuple[int, int]
Edge = tuple[Cell, Cell]           # always stored sorted: (min(a, b), max(a, b))
RelEdge = tuple[Rel, Rel]          # same, for GridMap (relative coordinates)

LIVE_PORT = 17317                  # the user's live arkd: only with `pilot.py --live`
OFFLINE_PORT = 17318               # offline arkd (ARKFAST_OFFLINE=1); never 17317 in offline mode
SCREEN_W, SCREEN_H = 1280, 720

PILOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))     # ...\blackflow\pilot
BLACKFLOW_DIR = os.path.dirname(PILOT_DIR)                                  # ...\blackflow
POLICY_DATA_PATH = os.path.join(PILOT_DIR, "policy_data.json")
EVENTS_ALL_PATH = os.path.join(PILOT_DIR, "specs", "events_all.json")             # EV-01: event decision table
CONFIG_PATH = os.path.join(PILOT_DIR, "config.json")                        # optional user overrides
STATE_DIR = os.path.join(PILOT_DIR, "state")
LIVE_STATE_PATH = os.path.join(STATE_DIR, "run_state.json")
OFFLINE_STATE_PATH = os.path.join(STATE_DIR, "offline_run_state.json")      # offline/fixture never touch the live file
LOG_DIR = os.path.join(PILOT_DIR, "logs")
FIXTURE_DIR = os.path.join(PILOT_DIR, "fixtures")
DB_PATH = os.path.join(BLACKFLOW_DIR, "blackflow.db")
DB_URI = "file:" + DB_PATH.replace("\\", "/") + "?mode=ro"                  # sqlite3.connect(DB_URI, uri=True)
TOOLS_DIR = os.path.join(BLACKFLOW_DIR, "tools")                            # relic_value.py lives here

# ----------------------------------------------------------------------------------------------------------
# enums
# ----------------------------------------------------------------------------------------------------------
class PageKind(str, enum.Enum):
    """What the screen is.  Page.payload type per kind: see PAYLOAD_OF (bottom of this file)."""
    MAP = "map"                                # rogue_run with 当前位置@ … or 地图节点(没找到当前位置标记…)
    EVENT = "event"                            # 不期而遇事件=…  (also 险路尽头 / 三重身 / 无人商店 / 金色凝滞 / 未涉足之树 / 溯源…)
    SHOP = "shop"                              # 商店=… 购买页 | 售卖页
    SHOP_CONFIRM = "shop_confirm"              # 购买确认弹窗 / 出售确认弹窗
    INVESTMENT = "investment"                  # 前瞻性投资系统(…): 当前余额…
    INVESTMENT_CONFIRM = "investment_confirm"  # 前瞻性投资系统·(余额提取|投资)确认
    SEED_PLANT = "seed_plant"                  # 种子培育: …
    RECRUIT = "recruit"                        # 希望=… | 可招募: …
    TICKETS = "tickets"                        # 招募券: … (初始招募)
    RECRUIT_DONE = "recruit_done"              # 招募完成(队伍: …), 进入探索: tap x,y
    TICKET_KEEP = "ticket_keep"                # 留存招募券弹窗
    SPECIAL_RECRUIT = "special_recruit"        # 干员特别招募(用留存的券)
    LOOT = "loot"                              # 战利品: …
    LOOT_PICK = "loot_pick"                    # N选1(只能拿一个)
    FORWARD_STEP = "forward_step"              # 先行一步: 派人 (avatar grid, no names)
    HIRE = "hire"                              # 应急雇佣(…)
    PARTS_BOX = "parts_box"                    # 零件箱 n/m: …
    PART_DETAIL = "part_detail"                # 零件详情: …
    CARDS = "cards"                            # 选项: … (选择分队 / 选择支援 / 招募组合)
    FORMATION = "formation"                    # scene=formation, 肉鸽编队 … 开始行动@
    SQUAD_PICK = "squad_pick"                  # scene=rogue_squad_pick
    BATTLE = "battle"                          # scene in_battle / battle_paused
    POPUP = "popup"                            # 确认弹窗 / 放弃确认 / 教程 / 无路可逃
    COLLECTIBLES = "collectibles"              # 收藏品列表(…)
    EXCHANGE = "exchange"                      # 失与得 / 回滚文明
    ENEMY_INTEL = "enemy_intel"                # scene=enemy_intel
    TRIVIAL = "trivial"                        # continue-only pages (TRIVIAL_RULES)
    ROGUE_MAIN = "rogue_main"
    DIFFICULTY = "difficulty"
    LIFEGAME = "lifegame"
    COMMISSION = "commission"                  # 本月委托(进行中)
    UNKNOWN = "unknown"

class TrivialKind(str, enum.Enum):
    EVENT_RESULT = "event_result"      # 事件引子/结果页
    FLOOR_TITLE = "floor_title"        # 进入新层: 第N层 X
    ANIMATION = "animation"            # 干员登场动画 / 招募动画 / 动画中 / 培育动画
    JOINED = "joined"                  # X 加入了队伍
    OBTAINED = "obtained"              # 获得加工品/收藏品/种子
    HARVEST = "harvest"                # 培育收获
    LOOT_DONE = "loot_done"            # 战利品已全部领取
    BATTLE_RESULT = "battle_result"    # 作战结算
    RUN_SUMMARY = "run_summary"        # 本次探索结算页 / 肉鸽结算 / 特勤经验转化
    LOADING = "loading"                # 关卡加载中 / 加载中

class PopupKind(str, enum.Enum):
    BOX_FULL = "box_full"              # 确认弹窗: 零件箱已满…是否打开零件箱进行整理？
    HIRED_LEAVES = "hired_leaves"      # 确认弹窗: 应急干员X将在本次战斗后离开… (after 开始行动: battle side)
    PREPARE = "prepare"                # 确认弹窗: 确认准备吗？ (battle prep side)
    GIVE_UP = "give_up"                # 放弃本次探索的确认弹窗
    TUTORIAL = "tutorial"              # 教程/说明弹窗(…): 关闭@
    NO_ESCAPE = "no_escape"            # 无路可逃(行动力耗尽, 被追猎)
    OTHER_CONFIRM = "other_confirm"    # any other 确认弹窗 (never auto-confirmed)
    ITEM_DETAIL = "item_detail"        # ark #57-5: 「⚠ 物品详情弹窗盖在页面上(…) | 先关掉它: tap X,Y(✕…)」 (close only)

class NodeKind(str, enum.Enum):
    """Map node kinds; value = the canonical label ark prints in the grid / node list."""
    BATTLE = "作战"
    EMERGENCY = "紧急作战"
    BOSS = "险路恶敌"
    SETTLEMENT = "“居民”据点"
    STRANGE_SHOP = "诡意行商"
    SECRET_SHOP = "秘境行商"
    ENCOUNTER = "不期而遇"
    WISH = "得偿所愿"
    LOSS_GAIN = "失与得"
    FORWARD_STEP = "先行一步"
    WONDERLAND = "误入奇境"
    NARROW = "狭路相逢"
    FATE = "命运所指"
    PASSAGE = "曲折密道"
    DEAD_END = "险路尽头"
    PATH_EXIT = "险路小径"
    EMERGENCY_AID = "应急助力"
    LOOKOUT = "羽瞰点"
    CLEARING = "林间空地"
    SAFE_CORNER = "安全的角落"
    UNKNOWN_SECRET = "未知的诡秘"      # unrevealed non-battle node
    UNKNOWN_OMINOUS = "未知的凶戾"     # unrevealed battle-type node
    UNREAD = "未知节点"                # ark saw a node but could not read its label
    EMPTY = "○"                        # unlabelled junction (空节点)
    UNSEEN = "？"                      # full-floor grid: cell never seen
    EXIT_UNSEEN = "出口?"              # full-floor grid: unseen exit (尽头 or 小径)
    BOSS_UNSEEN = "BOSS?"              # full-floor grid: unseen boss
    PLAYER = "★我"

class ActKind(str, enum.Enum):
    # map / movement
    SELECT_NODE = "select_node"            # tap a node: select only (opens the node panel)
    GO = "go"                              # press 步行前往 / 加工品前往 of the selected node
    OPEN_MOVE_PANEL = "open_move_panel"    # tap 1235,162 (only while the panel is CLOSED)
    SET_MOVE_MODE = "set_move_mode"        # tap a row of the 选择移动方式面板 (徒步跋涉 or an item)
    CLOSE_PANEL = "close_panel"            # tap 40,420 (move panel or node panel; NEVER 900,620)
    ZOOM_OUT = "zoom_out"                  # tap 55,573
    LOCATE = "locate"                      # tap 55,515 (centre on the player)
    SCOUT = "scout"                        # ark `scout n=12` (select-only taps, reads node panels)
    UTOPIA = "utopia"                      # ark `utopia` (UT-04: opens/reads/closes the 实托邦 详情框 on the map)
    MAPSCAN = "mapscan"                    # ark `mapscan` (drags the map, merges views)
    SCROLL = "scroll"                      # a whitelisted swipe/drag from SWIPES
    EXCHANGE_PREVIEW = "exchange_preview"
    EXCHANGE_GIVE = "exchange_give"
    # events
    EVENT_OPTION = "event_option"          # tap an option banner (selects it)
    EVENT_CONFIRM = "event_confirm"        # tap the ✓ under 确定这么做？
    # shops
    BUY = "buy"                            # tap a shelf item (opens 购买确认弹窗)
    SELL = "sell"                          # tap an own item on the 售卖页 (opens 出售确认弹窗)
    CONFIRM_TRADE = "confirm_trade"        # 确认购买 / 确认出售 in the dialog
    SHOP_TAB = "shop_tab"                  # 售卖页签 / 购买页签
    REFRESH = "refresh"                    # 刷新(花费n锭) (shop or 应急雇佣)
    LEAVE = "leave"                        # 离开 (+ @肉鸽离开确认) / 直接离开 / 离开 (特别招募)
    PLANT = "plant"                        # 开始培育 / 最少 / 最多 / 减一 / 加一 / 确认培育
    POKE = "poke"                          # 试探性碰碰商品 (shop robbery path: NEEDS_USER)
    # recruit / operators
    PICK_CARD = "pick_card"                # select a recruit / hire / squad-pick operator card (no cost yet)
    RECRUIT_CONFIRM = "recruit_confirm"    # 确认招募 / 招募并增益
    KEEP_TICKET = "keep_ticket"            # 把券存下来 / 确认留存
    USE_TICKET = "use_ticket"              # 招募 on an initial ticket / pick a stored ticket / 去招募
    HIRE_CONFIRM = "hire_confirm"          # 雇佣
    AVATAR = "avatar"                      # 先行一步 avatar
    CHOOSE_CARD = "choose_card"            # 分队 / 支援 / 招募组合 card (select)
    CARD_CONFIRM = "card_confirm"          # the ✓ after a card is selected
    SKILL = "skill"                        # pick a skill on the squad-pick page
    MEMBER = "member"                      # formation member card (pick mode only)
    SQUAD_CONFIRM = "squad_confirm"        # 确认 on the squad-pick page
    ENTER_RUN = "enter_run"                # 招募完成→进入探索 (1146,421) / 继续探索
    # loot / parts box
    TAKE = "take"                          # 收下 / 选择(抉择) on the loot page
    PICK_ONE = "pick_one"                  # the button under one card of N选1
    OPEN_RELICS = "open_relics"            # visible 收藏品 button on the map
    OPEN_BOX = "open_box"                  # tap 零件箱 on the bottom bar
    DISCARD_SELECT = "discard_select"      # tap a part in the box (opens 零件详情)
    DISCARD = "discard"                    # 丢弃 (+ tap? 确认)
    # generic
    CONTINUE = "continue"                  # TRIVIAL page continue script
    CONFIRM = "confirm"                    # popup ✓ (BOX_FULL, NO_ESCAPE) or the 先行一步 确认 button; never battle-side
    CANCEL = "cancel"                      # 算了 / 取消 / ✗
    # user 2026-11-11 20:00 金乌 wins: the ONE H-02 exception, 金乌 CIV-61 「六层存 30 锭」 (deposit only, never
    # 提取).  safety.vet / policy_loot.final_check allow it only via bfpilot.jinwu.deposit_step_ok.
    INVEST_DEPOSIT = "invest_deposit"
    # PilotConfig.bank_mode == 'reserve' (user 2026-11-27): one threshold bank step (open / 取 / 存 / confirm, meta
    # bank_op).  safety.vet / policy_loot.final_check allow it only via bfpilot.bank.step_ok (recomputed plan, 1 tap).
    BANK_RESERVE = "bank_reserve"
    CLOSE = "close"                        # 关闭 / 收起 / back
    WAIT = "wait"                          # `ready n` only, no tap
    # never executed (kept so logs show they were seen and blocked)
    BATTLE_START = "battle_start"          # 开始行动 (H-04)
    FORBIDDEN = "forbidden"                # any FORBIDDEN_TEXT / FORBIDDEN_ZONES hit
    OTHER = "other"                        # generic `X@x,y` not mapped to a typed action (NEEDS_USER)

class Safety(str, enum.Enum):
    OK = "ok"                    # executable when a policy picks it
    COSTLY = "costly"            # spends ingots / hope / AP / item uses: Action.cost must be filled, safety checks it
    NEEDS_USER = "needs_user"    # never automatic; only via `pilot.py do …` after the user chose it in chat
    FORBIDDEN = "forbidden"      # never, not even via `do` (H-02 H-03 H-04 H-05 …)

class DecisionKind(str, enum.Enum):
    ACT = "act"                  # execute decision.action
    STOP = "stop"                # stop and ask the user (decision.question)
    HANDOVER = "handover"        # battle: return control to the user (decision.handover_text)
    WAIT = "wait"                # transition: re-observe after `ready` (decision.action is a WAIT action)
    DONE = "done"                # nothing left to do (run over / requested condition reached)

# ----------------------------------------------------------------------------------------------------------
# raw ark output
# ----------------------------------------------------------------------------------------------------------
@dataclass
class OcrText:
    t: str
    x: int
    y: int
    low_conf: bool = False       # ark prints a trailing '?' on low-confidence words ('G?@43,32'); t has it stripped

@dataclass
class SeeDump:
    scene: str                                         # '# scene=<s>' (a hint; texts are the facts)
    widgets: dict[str, XY] = field(default_factory=dict)   # 'confirm' -> (952, 493) …
    info: list[str] = field(default_factory=list)      # complete '# info:' lines, prefix removed, leading spaces KEPT
    texts: list[OcrText] = field(default_factory=list)
    offline: bool = False                              # '# OFFLINE image (dry run)'
    ms: Optional[int] = None                           # '# total Nms'
    raw: str = ""

@dataclass
class ArkMenuItem:
    index: int
    label: str
    script: str

@dataclass
class RogueDump:
    """`rogue` text output.  Only used for tests / cross-checks: the pilot observes with `see`."""
    scene: str
    hud_line: str = ""                                 # '步骤/位置=…' or ''
    skipped: list[str] = field(default_factory=list)   # '已自动跳过: a → b'
    body: list[str] = field(default_factory=list)      # 2-space-indented body lines (may be cut at 420 chars + ' …')
    menu: list[ArkMenuItem] = field(default_factory=list)
    menu_note: str = ""                                # '(战斗中由用户操作; …)' / '(没认出可做的事: …)'
    did: str = ""                                      # 'do N: label' (live) or '(离线/预演: 会执行 …)'
    ready: str = ""                                    # '(页面就绪: …)'
    raw: str = ""

@dataclass
class ArkFail:
    step: int
    total: int
    command: str
    reason: str

@dataclass
class ArkResult:
    script: str                                        # exactly what was POSTed (incl. load/quiet/dry prefixes)
    port: int
    text: str = ""                                     # raw response text
    ok: bool = True                                    # False when a FAIL line is present or transport failed
    fail: Optional[ArkFail] = None
    log: list[str] = field(default_factory=list)       # 'ok …' step lines
    screen: Optional[SeeDump] = None                   # trailing screen dump if present (FAIL dumps one)
    ms: Optional[int] = None
    offline: bool = False
    first_input_at: Optional[float] = None  # same-host monotonic seconds, diagnostic only

@dataclass
class Observation:
    see: SeeDump
    rogue: Optional[RogueDump] = None                  # fixtures / cross-checks only
    source: str = "live"                               # 'live' | 'offline' | 'fixture'
    frame: Optional[str] = None                        # offline frame path / fixture frame path
    t: float = 0.0                                     # time.time() when observed
    ms: int = 0
    read_ms: Optional[dict[str, float]] = None         # optional, local recognition timings only

# ----------------------------------------------------------------------------------------------------------
# HUD
# ----------------------------------------------------------------------------------------------------------
# v10 UT-02/UT-03: the 10 实托邦 kinds (blackflow.md §4.4 / ark data rogue_weather.json) and the 4 方针
UTOPIA_KINDS = ("黑流地脉", "去温栏", "倾斜沙丘", "易碎同盟", "停止点", "微型胶囊", "储藏室", "弥散虚雾", "美丽新大地",
                "希望的沃土")
UTOPIA_POLICIES = ("改良", "修正", "激进", "增益")


def norm_utopia_stage(s: Optional[str]) -> Optional[str]:
    """早期 (manuals) = 初期 (ark / game text)."""
    return "初期" if s == "早期" else (s or None)


@dataclass
class Hud:
    title: str = ""                       # floor name (玻利瓦尔肤层…) or step name (选择分队 / 初始招募 …)
    floor: Optional[int] = None           # from '(第N层)'
    life: Optional[int] = None            # 目标生命 a/b  (often MISSING: keep last known in RunState)
    life_max: Optional[int] = None
    shield: Optional[int] = None
    cmd_exp: Optional[int] = None
    cmd_exp_max: Optional[int] = None
    hope: Optional[int] = None
    hope_max: Optional[int] = None
    ingots: Optional[int] = None          # 源石锭
    ap: Optional[int] = None              # 行动力 (None if missing or '?')
    move_mode: Optional[str] = None       # 'walk' (移动方式=徒步) | 'item' (已装载加工品) | None
    loaded_uses: Optional[int] = None     # 已装载加工品(剩余n次)
    loaded_effect: Optional[str] = None   # effect text after it (no item name; may be cut)
    hint: Optional[str] = None            # (右上提示: …)
    box_overload: bool = False            # 零件箱超载(要先丢零件才能移动)
    raw: str = ""
    # ark #6 bottom-bar counts (were set dynamically before v10)
    relic_count: Optional[int] = None
    appraisal: Optional[int] = None
    box_count: Optional[int] = None
    box_cap: Optional[int] = None
    # v10 UT-01: 「⚠本层有实托邦=“<种类>”<阶段>: <效果> | 方针 <方针>: <方针效果> (理想源=…)」
    utopia_present: Optional[bool] = None
    utopia_kind: Optional[str] = None
    utopia_stage: Optional[str] = None     # 初期 / 中期 / 晚期 (早期 normalised to 初期)
    utopia_policy: Optional[str] = None    # 改良 / 修正 / 激进 / 增益
    utopia_effect: Optional[str] = None
    utopia_policy_effect: Optional[str] = None
    utopia_unread: bool = False            # 「还没点开看过效果: `utopia`」

# ----------------------------------------------------------------------------------------------------------
# map
# ----------------------------------------------------------------------------------------------------------
@dataclass
class GridMap:
    """One ark lattice picture: the visible grid, the 整层地图 full-floor grid, or a mapscan grid."""
    cells: dict[Rel, str] = field(default_factory=dict)       # rel -> raw cell text ('★我', '○', '未知的诡秘', '？', '出口?')
    edges: set[RelEdge] = field(default_factory=set)          # walking links, each pair sorted
    cols: tuple[int, int] = (0, 0)                            # min/max dx of the header
    rows: tuple[int, int] = (0, 0)                            # min/max dy (dy down-positive)
    badge_reads: dict = field(default_factory=dict)
    utopia_panel_cells: set = field(default_factory=set)
    utopia_outline_conflict: bool = False
    utopia_outline: Optional[tuple] = None  # relative source column, row, Manhattan radius

@dataclass
class MapNode:
    rel: Rel
    label: str                            # canonical label (NodeKind value or the raw text)
    kind: "NodeKind"
    xy: Optional[XY] = None               # tap point when on screen (node list / 连线没看清 / 地图节点 / 在画面上@)
    steps: Optional[int] = None           # ark shortest walking steps (through ANY nodes); None = unknown
    route: str = ""                       # ark arrows, e.g. '↑↑→'
    linked: bool = True                   # False when listed under 连线没看清
    badge: Optional[str] = None           # '橡果' | '兽头' | '人形' | '其他'
    source: str = "view"                  # 'view' | 'floor' (full-floor grid only) | 'mapscan' | 'memory'

@dataclass
class ExitInfo:
    kind: "NodeKind"                      # DEAD_END | BOSS (整层地图 exit list); PATH_EXIT comes from the node list
    rel: Rel
    steps: Optional[int] = None
    route: str = ""
    reachable: bool = True                # False for '连不上?'
    xy: Optional[XY] = None               # '在画面上@x,y'
    ap_short: bool = False                # '⚠行动力不够'

@dataclass
class NearestExit:
    name: str                             # '险路尽头' / '险路恶敌(BOSS)'
    steps: int
    xy: XY                                # the `move x,y` point
    partial: bool = False                 # '先 move …' = farthest on-screen point of the route

@dataclass
class SelectedNode:
    """'已选节点: kind·name — desc | 步行前往(行动力-1)@x,y | 敌方情报@x,y | 点别的节点可改选'."""
    kind_text: str = ""                   # '作战' / '商店' / '事件' / '“居民”据点' …
    name: str = ""                        # '灌水贤者' / '诡意行商' …
    desc: str = ""
    go_label: Optional[str] = None        # '步行前往' | '加工品前往' | None
    go_cost: Optional[int] = None         # n of '(行动力-n)'; None when '?' or absent
    go_xy: Optional[XY] = None
    unreachable: Optional[str] = None     # text of '无法抵达(…)'
    intel_xy: Optional[XY] = None         # 敌方情报@x,y

@dataclass
class StageBrief:
    """'关卡数据(灌水贤者): 敌人约13 | 精英/BOSS: … | 其余: …'."""
    name: str
    enemies: Optional[int] = None
    elites: str = ""
    others: str = ""

@dataclass
class MoveOption:
    name: str                             # '徒步跋涉' or an item name
    loaded: bool = False                  # '(装载中)'
    uses_left: Optional[int] = None       # '剩余n次'
    effect: str = ""
    xy: XY = (0, 0)                       # '→ tap x,y' (loads that row)

@dataclass
class MovePanel:
    options: list[MoveOption] = field(default_factory=list)
    exhaust_xy: Optional[XY] = None       # 直接耗尽行动力@x,y  (FORBIDDEN, H-03)
    hint: str = ""                        # 面板提示: …
    scrollable: bool = False              # '列表能上下滑'

@dataclass
class NodeDetail:
    """A node's panel content: from `scout`, from the 已选节点 panel, or from live rogue 节点详情."""
    label: str = ""                       # map label when read
    kind_text: str = ""                   # '作战' / '事件' / '商店' / '“居民”据点' …
    name: str = ""                        # stage / event / shop name
    desc: str = ""
    xy: Optional[XY] = None
    rel: Optional[Rel] = None
    steps: Optional[int] = None
    reachable: Optional[bool] = None
    enemies: Optional[int] = None
    elites: str = ""
    go_label: Optional[str] = None
    go_cost: Optional[int] = None
    step_read: int = 0                    # pilot step when read

    def is_settlement(self) -> bool:
        return node_kind(self.kind_text) == NodeKind.SETTLEMENT or bool(
            re.search(r"清除[“「\"]?居民[”」\"]?据点后", self.desc or ""))

@dataclass
class MapView:
    """Payload of PageKind.MAP."""
    player_xy: Optional[XY] = None        # 当前位置@x,y; None when the marker was not found
    spacing_px: Optional[int] = None      # 101 standard, ~173 zoomed
    zoomed: bool = False                  # '这是放大视图' or spacing > 130
    zoom_incomplete: bool = False         # '⚠ 放大视图且有节点没显示完' (floor-entry animation)
    marker_missing: bool = False          # '地图节点(没找到当前位置标记…)'
    grid: Optional[GridMap] = None        # visible lattice
    nodes: list[MapNode] = field(default_factory=list)   # node list + 连线没看清 + 地图节点 + full-floor-only cells
    floor_grid: Optional[GridMap] = None  # 整层地图 grid (？ / 出口? / BOSS?)
    template: Optional[str] = None        # 'floor-4-04'
    template_fit: Optional[str] = None    # '吻合' | '基本吻合' | None ('还对不出')
    floor_rows: Optional[int] = None
    floor_cols: Optional[int] = None
    floor_node_count: Optional[int] = None
    template_me: Optional[tuple] = None      # ark #64 （手动操作偏好） → (col, row)
    offscreen_count: Optional[int] = None
    exits: list[ExitInfo] = field(default_factory=list)
    nearest_exit: Optional[NearestExit] = None
    selected: Optional[SelectedNode] = None
    stage_brief: Optional[StageBrief] = None
    move_panel: Optional[MovePanel] = None
    panel_covers_map: bool = False        # '右侧面板遮住了一部分地图'
    exits_offscreen_note: bool = False    # '出口(险路尽头/恶敌)不在当前画面'
    hint: str = ""                        # 画面提示: …
    details: list[NodeDetail] = field(default_factory=list)   # live rogue 节点详情 (normally empty)
    selected_utopia: bool = False         # v10 UT-05: 「⚠这个节点在实托邦范围内: …」 under the selected node panel
    utopia_outline: Optional[tuple] = None
    separate_blocks: list = field(default_factory=list)   # ark #63/#70 「另有一块和本层地图不相连的区域(…; 位置 [→6] …)」: one tuple of rels per block (熄日余径 island)
    template_start: Optional[Cell] = None  # immutable entrance from an exact map match, (column, row)

# ----------------------------------------------------------------------------------------------------------
# page payloads (one dataclass per PageKind, see PAYLOAD_OF)
# ----------------------------------------------------------------------------------------------------------
@dataclass
class EventOption:
    index: int                            # 1-based on THIS screen (changes after scrolling: match by title)
    title: str                            # '上去帮个小忙'
    effect: str = ""                      # text inside the outer parentheses, e.g. '获得2行动力'
    raw: str = ""                         # full option text as printed (incl. '(已选中)')
    xy: XY = (0, 0)
    selected: bool = False

@dataclass
class EventPage:
    title: str                            # '沉重的契约' / '险路尽头' / '溯源' …
    options: list[EventOption] = field(default_factory=list)
    confirm_xy: Optional[XY] = None       # '已选中一个选项, 确认: tap x,y'
    description: str = ""                 # 事件描述
    maybe_more_below: bool = False        # last option y >= 480: scroll SWIPES['event_up'] and re-read before deciding

@dataclass
class ShopItem:
    name: str
    price: Optional[int] = None           # ingots; None when sold out / hidden / unread
    status: str = "ok"                    # 'ok' | 'sold_out' | 'price_hidden' | 'price_unread'
    sell: bool = False                    # True on the 售卖页 ('卖出+n锭')
    xy: XY = (0, 0)
    effect: str = ""                      # from 商品效果(游戏数据)
    affordable: Optional[bool] = None     # in 买得起: …

@dataclass
class ShopPage:
    name: str                             # '诡意行商' | '秘境行商·机械师的园圃'
    keeper: str = ""                      # '古怪商人坎诺特' | '机械师'
    kind: str = "other"                   # 'strange' (诡意行商, 绿店) | 'secret' (秘境行商, 黄店) | 'other'
    tab: str = "buy"                      # 'buy' | 'sell'
    ingots: Optional[int] = None          # 持有源石锭
    items: list[ShopItem] = field(default_factory=list)
    next_row: list[str] = field(default_factory=list)      # 下一行还有: names (prices need SWIPES['shop_rows_up'])
    affordable: list[str] = field(default_factory=list)
    investment_xy: Optional[XY] = None    # 投资: 前瞻性投资系统 余额N@x,y  -> FORBIDDEN target (H-02)
    investment_balance: Optional[int] = None
    refresh_cost: Optional[int] = None
    refresh_xy: Optional[XY] = None
    sell_tab_xy: Optional[XY] = None
    buy_tab_xy: Optional[XY] = None
    batch_sell_xy: Optional[XY] = None
    leave_xy: Optional[XY] = None
    poke_xy: Optional[XY] = None          # 试探性碰碰商品 (NEEDS_USER)
    seed_xy: Optional[XY] = None          # 种子培育: 开始培育@x,y

@dataclass
class ShopConfirm:
    op: str                               # 'buy' | 'sell'
    name: str
    desc: str = ""
    amount: Optional[int] = None          # 花费n锭 / 卖得n锭
    ok_xy: Optional[XY] = None            # 确认购买@ / 确认出售@
    cancel_xy: Optional[XY] = None        # 算了@
    eligible: Optional[int] = None        # LRG #23 / #29⑨: 「你有N名可以生效的干员」 (None = not shown)
    eligible: Optional[int] = None        # LRG #23 / #29⑨: 「你有N名可以生效的干员」 (None = not shown)

@dataclass
class InvestmentPage:
    keeper: str = ""
    balance: Optional[int] = None
    deposit_xy: Optional[XY] = None       # 投资入口  -> FORBIDDEN (R-SH-26)
    withdraw_xy: Optional[XY] = None      # 余额提取  -> FORBIDDEN (H-02)
    leave_xy: Optional[XY] = None         # 算了
    rewards_xy: Optional[XY] = None       # 查看投资奖赏

@dataclass
class InvestmentConfirm:
    op: str                               # 'withdraw' | 'deposit'
    text: str = ""
    cancel_xy: Optional[XY] = None        # from widgets 'cancel' or 取消/算了@
    amount: Optional[int] = None          # user 2026-11-11 20:00 金乌 wins: N 锭 read from a 投资 dialog's text
    confirm_xy: Optional[XY] = None       # its confirm (确认@ / 确认投资@); only jinwu.deposit_step_ok may tap it

@dataclass
class SeedPlantPage:
    count: Optional[int] = None           # 数量=n
    stock: Optional[int] = None           # (库存k)
    min_xy: Optional[XY] = None
    max_xy: Optional[XY] = None
    minus_xy: Optional[XY] = None         # 减一 tap x,y
    plus_xy: Optional[XY] = None          # 加一 tap x,y
    confirm_xy: Optional[XY] = None       # 确认培育@
    cancel_xy: Optional[XY] = None        # 算了@

@dataclass
class RecruitCard:
    name: str
    temp: bool = False                    # (临时)
    promoted: bool = False                # (进阶)
    level: Optional[int] = None           # LvN
    hope: Optional[int] = None            # None for '希望?'
    lacking_hope: bool = False            # ✗希望不足
    random_direct: bool = False           # '随机直升' pseudo-card
    suspect_ocr: bool = False             # hope '?' and name unknown to the DB/roster ('Yor', 'ARX')
    xy: XY = (0, 0)

@dataclass
class RecruitPage:
    hope: Optional[int] = None
    hope_max: Optional[int] = None
    cards: list[RecruitCard] = field(default_factory=list)
    keep_xy: Optional[XY] = None          # 把券存下来@x,y
    kept: Optional[int] = None            # (已留存a/b)
    keep_cap: Optional[int] = None
    confirm_xy: Optional[XY] = None       # 确认招募@
    giveup_xy: Optional[XY] = None        # 放弃@
    detail_name: Optional[str] = None     # 左侧详情: <name> (the selected card)
    more_drag: bool = False               # '更多干员: drag 1100,380 500,380'

@dataclass
class Ticket:
    name: str                             # '重装招募券'
    desc: str = ""
    note: str = ""                        # '[…]' / '(已有N名同类干员)'
    used: bool = False
    xy: Optional[XY] = None

@dataclass
class TicketsPage:
    tickets: list[Ticket] = field(default_factory=list)
    call_confirm_xy: Optional[XY] = None  # LRG #16: 险路尽头「召集同伴」 selected, its ✓ (「确定这么做？」 + (0, 51))

@dataclass
class RecruitDone:
    team: list[str] = field(default_factory=list)
    enter_xy: Optional[XY] = None         # 'tap 1146,421'

@dataclass
class TicketKeepPopup:
    ticket: str = ""
    kept: Optional[int] = None
    cap: Optional[int] = None
    ok_xy: Optional[XY] = None            # 确认留存@
    cancel_xy: Optional[XY] = None        # 取消@

@dataclass
class SpecialRecruitPage:
    tickets: list[Ticket] = field(default_factory=list)
    go_xy: Optional[XY] = None            # 去招募@
    leave_xy: Optional[XY] = None         # 离开@
    none_left: bool = False               # 没有留存的招募券

@dataclass
class LootEntry:
    label: str                            # cleaned (no '战利品: ' prefix)
    verb: str                             # '收下' | '选择'
    xy: XY = (0, 0)
    kind: str = "other"                   # 'ingots' | 'ticket' | 'choice' (“抉择”) | 'relic' | 'part' | 'other'
    amount: Optional[int] = None          # '源石锭 ×5' -> 5

@dataclass
class LootPage:
    entries: list[LootEntry] = field(default_factory=list)
    leave_xy: Optional[XY] = None         # 都不要: 直接离开@
    box_overloaded: bool = False          # '⚠ 零件箱已超载'

@dataclass
class PickCard:
    name: str
    category: Optional[str] = None        # 加工品 | 自然物 | 概念体 | 种子 | 收藏品 | None (relic without tag)
    effect: str = ""
    verb: str = ""                        # 收下 | 获得 | 选择
    xy: XY = (0, 0)

@dataclass
class LootPickPage:
    n: int = 2                            # N of 'N选1'
    cards: list[PickCard] = field(default_factory=list)
    leave_xy: Optional[XY] = None         # 都不要: 直接离开@

@dataclass
class ForwardStepPage:
    # None for older readers; zero means the current reader couldn't bind a unique selected tile.
    selected_index: Optional[int] = None
    selected_elite: Optional[int] = None
    occupied_indices: list[int] = field(default_factory=list)
    avatars: list[XY] = field(default_factory=list)       # grid order: left→right, top→bottom; NO names
    confirm_xy: Optional[XY] = None       # bottom-right button (becomes 确认 after an avatar tap)
    back_xy: Optional[XY] = None          # 上一步@

@dataclass
class HireCard:
    name: str
    price: Optional[int] = None
    price_state: str = "ok"               # 'ok' | 'hidden' (价格被遮住) | 'below' (价格在下方) | 'unknown'
    same_class: Optional[int] = None      # (已有N名同类干员)
    xy: XY = (0, 0)

@dataclass
class HirePage:
    keeper: str = ""                      # 佩德洛
    left: Optional[int] = None            # 剩余n次
    cards: list[HireCard] = field(default_factory=list)
    affordable: list[str] = field(default_factory=list)
    hire_xy: Optional[XY] = None          # 雇佣@
    refresh_cost: Optional[int] = None
    refresh_xy: Optional[XY] = None
    leave_xy: Optional[XY] = None

@dataclass
class PartSlot:
    name: str
    value: Optional[int] = None           # 估价
    effect: str = ""
    xy: XY = (0, 0)

@dataclass
class PartsBoxPage:
    count: Optional[int] = None
    cap: Optional[int] = None
    slots: list[PartSlot] = field(default_factory=list)   # only those on screen
    must_discard: int = 0                 # '⚠ 零件超载: 还要丢弃 n 件'
    more_right: bool = False              # '多于6件在右边' (SWIPES['box_right'])
    close_xy: Optional[XY] = None         # 收起@

@dataclass
class PartDetailPage:
    name: str
    category: Optional[str] = None
    value: Optional[int] = None
    desc: str = ""
    discard_xy: Optional[XY] = None       # 丢弃@
    prev_xy: Optional[XY] = None          # 换一件: tap 205,564
    next_xy: Optional[XY] = None          # tap 1060,564
    close_xy: Optional[XY] = None         # tap 640,640
    load_xy: Optional[XY] = None          # ark #57: 「| 装载零件@772,505」 (or 卸下零件@) — never pressed by the parser
    uses_left: Optional[int] = None       # ark #57: 「| 剩余N次」 (move items)

@dataclass
class CardOption:
    name: str
    xy: XY = (0, 0)
    desc: str = ""                        # 卡片说明

@dataclass
class CardsPage:
    step: str = ""                        # HUD title: 选择分队 / 选择支援 / 选择招募组合 …
    options: list[CardOption] = field(default_factory=list)
    selected: Optional[str] = None        # '已选中 X'
    confirm_xy: Optional[XY] = None       # '确认 tap x,y'
    note: str = ""                        # 页面说明
    more_right: bool = False              # '右侧还有卡片时 swipe left'

@dataclass
class Member:
    name: str
    temp: bool = False
    level: Optional[int] = None
    xy: XY = (0, 0)

@dataclass
class FormationPage:
    count: Optional[int] = None
    cap: Optional[int] = None
    members: list[Member] = field(default_factory=list)
    start_xy: Optional[XY] = None         # 开始行动@  (BATTLE_START: never tapped)
    empty_slots: list[XY] = field(default_factory=list)
    quick_xy: Optional[XY] = None         # 快捷编队@

@dataclass
class SkillOption:
    name: str
    current: bool = False                 # (✓当前选用)
    tags: str = ""                        # '[自动回复/手动触发30秒]'
    desc: str = ""
    xy: XY = (0, 0)

@dataclass
class SquadPickPage:
    variant: str = "viewing"              # 'viewing' | 'none_selected' | 'temp_recruit' | 'boost_recruit'
    viewing: Optional[str] = None         # 查看中=X
    candidates: list[Member] = field(default_factory=list)   # 右侧干员 (stray '招募@' tokens dropped)
    skills: list[SkillOption] = field(default_factory=list)
    third_skill_hidden: bool = False      # needs SWIPES['skills_down']
    confirm_xy: Optional[XY] = None       # 确认@ / 招募并增益@
    giveup_xy: Optional[XY] = None        # 放弃@
    scouting: list[str] = field(default_factory=list)  # visible but cannot be picked

@dataclass
class BattleInfo:
    kills: Optional[int] = None
    kills_total: Optional[int] = None
    life: Optional[int] = None
    cost: Optional[int] = None
    deploy_left: Optional[int] = None
    stage: Optional[str] = None
    paused: bool = False

@dataclass
class PopupPage:
    kind: PopupKind
    text: str = ""
    ok_xy: Optional[XY] = None            # 确认@ / confirm widget / 无路可逃@
    cancel_xy: Optional[XY] = None        # 取消@ / cancel widget
    close_xy: Optional[XY] = None         # 关闭@ (tutorial)
    extra: str = ""

@dataclass
class TrivialPage:
    kind: TrivialKind
    text: str = ""                        # the matched info line (first 80 chars)
    script: str = ""                      # the continue script chosen for THIS screen (skip widget aware)
    floor: Optional[int] = None           # FLOOR_TITLE: 第N层
    floor_name: str = ""
    stage: Optional[str] = None           # BATTLE_RESULT / LOADING: 关卡=…
    success: Optional[bool] = None        # BATTLE_RESULT: (成功通过)
    rewards: str = ""                     # BATTLE_RESULT: 本次作战: …
    obtained: str = ""                    # OBTAINED / HARVEST / JOINED: item / operator text
    # ark #57 BATTLE_RESULT 「结算数值: 目标生命8/8 护盾4 本次作战生命变化0 | 完美的战术」 (None = not on the page or '?')
    result_line: str = ""
    result_life: Optional[int] = None
    result_life_max: Optional[int] = None
    result_shield: Optional[int] = None
    result_life_change: Optional[int] = None
    result_perfect: bool = False

@dataclass
class ExchangePage:
    what: str
    items: list
    selected: Optional[str]
    confirm_xy: Optional[XY]
    back_xy: Optional[XY]
    effect: str = ""
    selected_slot: Optional[int] = None
    scrollable: bool = False

@dataclass
class CollectiblesPage:
    relics: list[str] = field(default_factory=list)      # names (from 'name: effect@x,y')
    close_xy: Optional[XY] = None         # 收起@

@dataclass
class RogueMainPage:
    balance: Optional[int] = None         # 前瞻性投资系统余额=N (read only)
    unfinished_at: Optional[str] = None   # 有未完成的探索(停在 X)
    continue_xy: Optional[XY] = None      # 继续探索@
    giveup_xy: Optional[XY] = None        # 放弃本次探索@ (FORBIDDEN)
    start_xy: Optional[XY] = None         # 开始探索@ / 常规行动@

@dataclass
class TextPage:
    """DIFFICULTY / LIFEGAME / COMMISSION / ENEMY_INTEL / UNKNOWN: the info lines are all we keep."""
    lines: list[str] = field(default_factory=list)
    close_xy: Optional[XY] = None

Payload = Union[MapView, EventPage, ShopPage, ShopConfirm, InvestmentPage, InvestmentConfirm, SeedPlantPage,
                RecruitPage, TicketsPage, RecruitDone, TicketKeepPopup, SpecialRecruitPage, LootPage, LootPickPage,
                ForwardStepPage, HirePage, PartsBoxPage, PartDetailPage, CardsPage, FormationPage, SquadPickPage,
                BattleInfo, PopupPage, TrivialPage, CollectiblesPage, RogueMainPage, TextPage]

# ----------------------------------------------------------------------------------------------------------
# actions and decisions
# ----------------------------------------------------------------------------------------------------------
@dataclass
class Action:
    kind: ActKind
    label: str                                          # human label with CORRECT names ('买 沙盘β 1锭')
    target: str = ""                                    # the thing acted on: option title / item / operator / node / button
    xy: Optional[XY] = None                             # main tap point, read from THIS page (or FIXED_TAPS)
    script: str = ""                                    # exact ark script, without guards / quiet / load prefixes
    guards: list[str] = field(default_factory=list)     # ark targets that must exist first -> 'expect <g>; '
    cost: dict[str, int] = field(default_factory=dict)  # {'ingots': 4} {'hope': 2} {'ap': 1} {'uses': 1}
    safety: Safety = Safety.OK
    rule: str = ""                                      # rule id that set safety ('H-03') or justified the cost
    ark_index: Optional[int] = None                     # matching item of ark's rogue menu (tests only)
    meta: dict[str, Any] = field(default_factory=dict)  # free-form: price, rel, cell, option effect …

@dataclass
class Expect:
    """Post-conditions checked on the NEXT observation (engine)."""
    kinds: list[PageKind] = field(default_factory=list)  # acceptable next page kinds (empty = any)
    gone: list[str] = field(default_factory=list)        # texts that must have disappeared
    present: list[str] = field(default_factory=list)     # texts that must be present
    hud: dict[str, int] = field(default_factory=dict)    # expected HUD deltas, e.g. {'ingots': -1}
    hard: bool = False                                   # mismatch -> STOP (otherwise: warning in the log)

@dataclass
class Pending:
    """Intent carried across pages of a multi-page flow (DESIGN §6)."""
    kind: str                                            # 'hop' 'move_mode' 'event' 'event_scan' 'buy' 'sell' 'recruit'
                                                         # 'hire' 'discard' 'ticket_keep' 'card' 'loot_pick' 'plant' 'squad'
    target: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    created_step: int = 0
    ttl: int = 4                                         # steps; an expired pending -> STOP ('flow did not complete')

@dataclass
class Alternative:
    label: str
    score: Optional[float] = None
    why_not: str = ""

@dataclass
class Decision:
    kind: DecisionKind
    action: Optional[Action] = None
    reason: str = ""                                     # one or two sentences (Chinese is fine)
    cites: list[str] = field(default_factory=list)       # ['R-F-10', '手册01§1.3', 'H-06']
    score: Optional[float] = None
    alternatives: list[Alternative] = field(default_factory=list)
    question: Optional[str] = None                       # STOP: what the user must answer
    handover_text: Optional[str] = None                  # HANDOVER: lineup / skills / threats text
    pending: Optional[Pending] = None                    # set (replace) the pending intent
    clear_pending: bool = False
    memo: dict[str, Any] = field(default_factory=dict)   # dotted RunState updates, e.g. {'flags.has_beacon': True}
    expect: Optional[Expect] = None
    policy: str = ""                                     # 'policy_shop.decide_shop' (filled by the engine)
    script_from: Optional[int] = None                    # adjacent model selection, for in-process confirmation receipts

# ----------------------------------------------------------------------------------------------------------
# page
# ----------------------------------------------------------------------------------------------------------
@dataclass
class Page:
    kind: PageKind
    scene: str = "unknown"
    hud: Optional[Hud] = None
    payload: Optional[Payload] = None
    actions: list[Action] = field(default_factory=list)  # every actionable element, safety-tagged by parse
    info: list[str] = field(default_factory=list)
    texts: list[OcrText] = field(default_factory=list)
    widgets: dict[str, XY] = field(default_factory=dict)
    skipped: list[str] = field(default_factory=list)     # pages ark auto-skipped (rogue dumps only)
    signature: str = ""                                  # parse.page_signature(page): loop / no-change detection
    unknown_reason: str = ""

    def find(self, kind: Optional[ActKind] = None, target: Optional[str] = None,
             contains: Optional[str] = None) -> list[Action]:
        """Actions filtered by kind / exact target / substring of target-or-label (spaces ignored)."""
        out = []
        for a in self.actions:
            if kind is not None and a.kind != kind:
                continue
            if target is not None and a.target != target:
                continue
            if contains is not None:
                c = contains.replace(" ", "")
                if c not in a.target.replace(" ", "") and c not in a.label.replace(" ", ""):
                    continue
            out.append(a)
        return out

    def has_text(self, s: str) -> bool:
        s = s.replace(" ", "")
        return any(s in t.t.replace(" ", "") for t in self.texts) or any(s in l.replace(" ", "") for l in self.info)

# ----------------------------------------------------------------------------------------------------------
# route planning (route.py implements; policy_nodes builds PlanRequest)
# ----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class MoveItemSpec:
    name: str
    uses: int                    # uses of a fresh item
    ap_cost: int                 # AP per use (0 = free)
    pattern: str                 # 'chebyshev' | 'manhattan' | 'cross' | 'line' | 'any' | 'random'
    radius: Optional[int]        # for chebyshev / manhattan / cross
    targets: tuple[str, ...]     # DB target_nodes: ALL | BATTLES | EVENTS | EMPTY | BATTLE_SHOP | SCRAP_SHOP | INCIDENT | FINAL | BATTLE_BOSS | EVACUATE
    carry: bool                  # carry_to_next_zone
    ap_bonus: int = 0
    hope_bonus: int = 0
    ingot_bonus: int = 0
    converts: Optional[str] = None

@dataclass
class Anchor:
    player_cell: Cell
    rows: Optional[int] = None
    cols: Optional[int] = None
    method: str = "template"     # 'template' | 'reanchor' | 'start'
    confidence: float = 1.0

@dataclass
class GNode:
    cell: Cell
    kind: NodeKind
    label: str
    xy: Optional[XY] = None
    visited: bool = False
    badge: Optional[str] = None
    detail: Optional[NodeDetail] = None
    known: bool = True           # False for UNSEEN / EXIT_UNSEEN / BOSS_UNSEEN
    passable: bool = False       # walking THROUGH it opens no page (see DESIGN §7.2)

@dataclass
class FloorGraph:
    nodes: dict[Cell, GNode]
    adj: dict[Cell, set[Cell]]
    player: Cell
    anchor: Anchor
    doors: list[Edge] = field(default_factory=list)      # teleport pairs (only if config.doors_teleport)

@dataclass
class CarriedItem:
    name: str
    uses_left: int
    spec: MoveItemSpec
    max_spend: Optional[int] = None      # policy cap on uses this floor (None = all)
    exit_only: bool = False              # LRG #32a: full-map / 0-AP items only on the last hop (boss / exit)

@dataclass
class ExitGoal:
    kind: NodeKind                       # DEAD_END | PATH_EXIT | BOSS | EXIT_UNSEEN | BOSS_UNSEEN
    value: float                         # value of leaving this way
    leftover_ap_value: float = 0.0       # value per AP still unspent on arrival
    require_item_entry: bool = False     # R-F-23: enter the boss with an item move

@dataclass
class PlanRequest:
    ap: int
    reserve_ap: int = 0                                  # AP that must remain AFTER arriving at the exit
    walk_allowed: bool = True
    items: list[CarriedItem] = field(default_factory=list)
    values: dict[Cell, float] = field(default_factory=dict)       # value of ENTERING a cell (missing/<=0 = no visit)
    forbidden: set[Cell] = field(default_factory=set)             # never enter (H-06 settlement, skip-battles …)
    impassable: set[Cell] = field(default_factory=set)            # never walk through (兽头 residents …)
    exits: dict[Cell, ExitGoal] = field(default_factory=dict)
    allow_no_exit: bool = False                                   # True when 追猎 is acceptable (hunt_policy)
    hunt_value: float = 0.0                                       # value of ending without an exit (only if allow_no_exit)
    item_use_cost: dict[str, float] = field(default_factory=dict) # value lost per use, by item name
    lookout_refund: bool = True                                   # entering a 羽瞰点 costs net 0 AP (R-F-60) [待验证]
    max_legs: int = 8
    beam: int = 256

@dataclass
class Leg:
    mode: str                            # 'walk' | item name
    src: Cell
    dst: Cell
    path: list[Cell] = field(default_factory=list)       # cells after src up to dst; [dst] for item jumps
    ap: int = 0                                          # net AP cost
    purpose: str = "visit"                               # 'visit' | 'exit' | 'reposition'
    value: float = 0.0

@dataclass
class RoutePlan:
    legs: list[Leg] = field(default_factory=list)
    exit: Optional[Cell] = None
    end: str = "none"                    # 'exit' | 'hunt' | 'none'
    value: float = 0.0
    ap_used: int = 0
    ap_left: int = 0
    item_uses: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    alternatives: list[str] = field(default_factory=list)

@dataclass
class Hop:
    mode: str                            # 'walk' | item name
    target: Cell                         # the cell to SELECT now
    xy: XY
    xy_source: str                       # 'node_list' | 'computed' | 'exit_list'
    expect_go: str                       # '步行前往' | '加工品前往'
    expect_cost: Optional[int]           # AP the go button must show
    final: bool                          # True when target == leg.dst (entering it opens its page)
    leg: Leg

# ----------------------------------------------------------------------------------------------------------
# run state (state.py persists it to state/run_state.json)
# ----------------------------------------------------------------------------------------------------------
@dataclass
class PartEntry:
    name: str
    category: str = "?"                  # 加工品 | 自然物 | 概念体 | 种子 | ?
    value: Optional[int] = None          # 估价
    uses_left: Optional[int] = None      # move items
    seen_step: int = 0

@dataclass
class OperatorEntry:
    name: str
    promoted: Optional[bool] = None      # in-run 进阶 / 直升 (E2); None = unknown
    level: Optional[int] = None
    temp: bool = False                   # (临时): joined at 0 hope, normal member
    hired: bool = False                  # 应急雇佣: leaves after one battle (R-SH-30)
    skill: Optional[str] = None
    source: str = ""                     # initial | recruit | hire | event | special | forward_step
    away: bool = False                   # sent on 先行一步, back next floor
    joined_step: int = 0

@dataclass
class NodeMemo:
    cell: Cell
    label: str
    kind: NodeKind
    detail: Optional[NodeDetail] = None
    visited: bool = False
    visited_step: Optional[int] = None
    badge: Optional[str] = None
    last_seen_step: int = 0
    # LRG #92: a content node (作战 / 紧急 / 事件 …) read as ○ once is kept until a second read on a later step agrees
    pending_downgrade: Optional[str] = None     # the ○ label waiting for its second read
    pending_downgrade_step: Optional[int] = None
    resident_seen_from: Optional[Cell] = None   # panel or multi-view evidence while player is stationary
    visited_as: Optional[str] = None  # observed node type before a consumed node becomes ○
    checked_label: Optional[str] = None  # two independent frames, no claim of a panel read

@dataclass
class ShopMemo:
    kind: str                            # 'strange' | 'secret' | 'hire'
    cell: Optional[Cell] = None
    visits: int = 0
    refreshes: int = 0
    bought: list[str] = field(default_factory=list)
    sold: list[str] = field(default_factory=list)
    shelves: list[list[str]] = field(default_factory=list)
    done: bool = False
    appraisal_on_leave: Optional[int] = None
    restock_prices: dict[str, int] = field(default_factory=dict)
    free_on_leave: Optional[int] = None
    stock_family: Optional[str] = None

@dataclass
class FloorMemory:
    floor: int
    name: str = ""
    entered_step: int = 0
    ap_start: Optional[int] = None
    template: Optional[str] = None
    rows: Optional[int] = None
    cols: Optional[int] = None
    player_cell: Optional[Cell] = None
    start_cell: Optional[Cell] = None
    nodes: dict[str, NodeMemo] = field(default_factory=dict)     # key 'c,r'
    edges: list[Edge] = field(default_factory=list)
    exit_cells: list[Cell] = field(default_factory=list)
    visited_order: list[Cell] = field(default_factory=list)
    battles_done: int = 0
    events_done: list[str] = field(default_factory=list)
    shops: dict[str, ShopMemo] = field(default_factory=dict)     # key 'c,r' (or 'step<N>' when the cell is unknown)
    zoomed_out: bool = False
    scouted: bool = False
    mapscanned: bool = False
    verified_cells: list[Cell] = field(default_factory=list)
    verified_edges: list[Edge] = field(default_factory=list)
    topology_failures: int = 0
    plan_lines: list[str] = field(default_factory=list)          # last route.explain() output
    checklist: dict[str, Optional[bool]] = field(default_factory=dict)
    utopia_outline: Optional[tuple] = None  # absolute source column, row, radius
    resident_scan_cell: Optional[Cell] = None

@dataclass
class DecisionRecord:
    step: int
    t: str
    page_kind: str
    kind: str                            # DecisionKind value
    label: str = ""
    script: str = ""
    reason: str = ""
    cites: list[str] = field(default_factory=list)
    outcome: str = ""                    # ok | fail | blocked | dry | stop | handover | wait | done

@dataclass
class RunState:
    version: int = 1
    run_id: str = ""
    mode: str = "live"                   # live | offline | fixture
    started_at: str = ""
    updated_at: str = ""
    step: int = 0
    ended: bool = False
    # goals / setup
    target_ending: str = "I"
    difficulty: Optional[int] = None
    squad_name: Optional[str] = None
    support_name: Optional[str] = None
    recruit_combo: Optional[str] = None
    # HUD, last known values
    floor: Optional[int] = None
    floor_name: Optional[str] = None
    step_title: Optional[str] = None
    life: Optional[int] = None
    life_max: Optional[int] = None
    life_seen_step: Optional[int] = None
    life_stale: bool = True              # True until read; set True again after every battle
    shield: Optional[int] = None
    hope: Optional[int] = None
    hope_max: Optional[int] = None
    ingots: Optional[int] = None
    ap: Optional[int] = None
    ap_seen_step: Optional[int] = None
    cmd_exp: Optional[int] = None
    cmd_exp_max: Optional[int] = None
    command_level: Optional[int] = None
    move_mode: Optional[str] = None      # 'walk' | 'item' (HUD)
    loaded_item: Optional[str] = None    # verified on the move panel
    loaded_verified_step: Optional[int] = None
    box_count: Optional[int] = None
    box_cap: Optional[int] = None
    # inventory and team
    parts: list[PartEntry] = field(default_factory=list)
    relics: list[str] = field(default_factory=list)
    stored_tickets: list[str] = field(default_factory=list)
    squad: list[OperatorEntry] = field(default_factory=list)
    # per-floor memory, key str(floor)
    floors: dict[str, FloorMemory] = field(default_factory=dict)
    # flags (ever_held_cage, has_beacon, has_sandbox, user judgement vars …) and counters
    flags: dict[str, Any] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)
    # flow control
    pending: Optional[Pending] = None
    last_expect: Optional[Expect] = None
    last_page_kind: Optional[str] = None
    last_page_sig: Optional[str] = None
    last_label: Optional[str] = None
    repeat_count: int = 0
    paused_reason: Optional[str] = None
    # history (compact; full history in logs/)
    decisions: list[DecisionRecord] = field(default_factory=list)   # newest last, capped at 200
    battles: list[dict[str, Any]] = field(default_factory=list)     # {'floor','stage','success','rewards','step'}

@dataclass
class PilotConfig:
    exact_difficulty: bool = False                 # keep an explicitly requested tier when the carousel skips it
    formation_mode: str = "handover_only"          # | 'pick_squad_and_skills' (needs config AND --formation-picks)
    target_ending: str = "I"
    allow_battle_event_options: bool = False       # Q-10
    allow_withdraw_investment: bool = False        # H-02: user rule, keep False
    bank_mode: str = "guide"                       # 前瞻性投资 (bfpilot.bank): 'guide' old behaviour | 'off' | 'reserve'
    bank_cash_target: int = 15                     # reserve: cash to leave a 诡意行商 with (取到 / 存到这个数)
    bank_keep_balance: int = 30                    # reserve: a withdraw must leave the bank balance >= this
    allow_new_run: bool = False                    # start a run from rogue_main (also needs --new-run)
    max_actions_per_run: int = 200
    scout_on_floor_entry: bool = True
    mapscan_on_floor_entry: bool = True
    zoom_out_on_floor_entry: bool = True
    doors_teleport: bool = True                    # 曲折密道 pairs = free teleport (verified 2026-11-13: official loading tip 「曲折密道两两一组出现，可不消耗行动力移动至曲折密道的另一端」 血狼 BV1y2xh6aEHY 37:48; 金乌 BV1xhHu6bEy3 9:44)
    direct_multi_step_walk: bool = True            # select the target directly when every shortest path is passable
    poll_battle_s: float = 5.0
    battle_mode: str = "fighter"                   # LIVE_RUN_GAPS #11 (user 11-10 23:20): 'fighter' | 'user'
    recruit_system: str = "auto"                   # 作战体系 (independent of the squad): one of RECRUIT_SYSTEMS
    civ_combo_supplies: bool = False               # 文明开化 目标Ⅱ/Ⅳ: 为蓝图Ⅱ＋Ⅳ连打备货 (user only; stock, not a promise)

# 作战体系 (PilotConfig.recruit_system).  Chosen explicitly by the user (desktop app / config.json / CLI), never by
# policy data.  'auto' = 通用 (default; also every missing or unknown value). All builds may recruit 诺威尔.
RECRUIT_SYSTEMS: tuple[str, ...] = ("auto", "talulah", "angelina", "wang", "mechanic")
RECRUIT_SYSTEM_LABELS: dict[str, str] = {"auto": "通用", "talulah": "塔露拉火雨", "angelina": "予愿安洁莉娜",
                                         "wang": "望", "mechanic": "机械师"}

def normalize_recruit_system(v: Any) -> str:
    """A RECRUIT_SYSTEMS key: the key itself (any case / spaces) or its Chinese label; anything else -> 'auto'."""
    if not isinstance(v, str):
        return "auto"
    s = v.strip()
    if s.lower() in RECRUIT_SYSTEMS:
        return s.lower()
    return next((k for k, label in RECRUIT_SYSTEM_LABELS.items() if label == s), "auto")

@dataclass
class Ctx:
    """Everything a policy function may read.  Policies never write files or call ark."""
    state: RunState
    config: PilotConfig
    pd: Any                                        # policy_common.PolicyData
    kb: Any                                        # policy_common.Kb (read-only DB)
    step: int = 0
    dry_run: bool = False
    vars: dict[str, Any] = field(default_factory=dict)   # policy_common.derive_vars(state, page, pd)

@dataclass
class StepOutcome:
    step: int
    kind: str                                      # acted | dry | stop | handover | done | blocked | error | wait | verify_fail
    page_kind: str = ""
    message: str = ""
    decision: Optional[Decision] = None
    result: Optional[ArkResult] = None

# ----------------------------------------------------------------------------------------------------------
# constant tables
# ----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class KindInfo:
    db_type: Optional[str]       # rc_node_types.node_type
    group: str                   # 'BATTLES' | 'EVENTS' | 'EMPTY' | 'UNKNOWN'
    policy_key: Optional[str]    # key in policy_data.json node_value / node_types
    content: bool                # entering it opens a page (a stop); False = junction you can walk through
    exit: bool = False

K = NodeKind
KIND_INFO: dict[NodeKind, KindInfo] = {
    K.BATTLE: KindInfo("BATTLE_NORMAL", "BATTLES", "battle", True),
    K.EMERGENCY: KindInfo("BATTLE_ELITE", "BATTLES", "emergency", True),
    K.BOSS: KindInfo("BATTLE_BOSS", "BATTLES", "boss", True, exit=True),
    K.SETTLEMENT: KindInfo("BATTLE_SAVAGE", "BATTLES", "settlement", True),
    K.STRANGE_SHOP: KindInfo("BATTLE_SHOP", "EVENTS", "strange_merchant", True),
    K.SECRET_SHOP: KindInfo("SCRAP_SHOP", "EVENTS", "secret_merchant", True),
    K.ENCOUNTER: KindInfo("INCIDENT", "EVENTS", "encounter", True),
    K.WISH: KindInfo("WISH", "EVENTS", "wish", True),
    K.LOSS_GAIN: KindInfo("SACRIFICE", "EVENTS", "loss_gain", True),
    K.FORWARD_STEP: KindInfo("EXPEDITION", "EVENTS", "forward_step", True),
    K.WONDERLAND: KindInfo("PORTAL", "EVENTS", "wonderland", True),
    K.NARROW: KindInfo("DUEL", "EVENTS", "narrow", True),
    K.FATE: KindInfo("STORY", "EVENTS", None, True),
    K.PASSAGE: KindInfo("DOOR", "EVENTS", "passage", True),          # a stop in v1 (teleport unverified)
    K.DEAD_END: KindInfo("FINAL", "EVENTS", "dead_end", True, exit=True),
    K.PATH_EXIT: KindInfo("EVACUATE", "EVENTS", "path_exit", True, exit=True),
    K.EMERGENCY_AID: KindInfo("EMPLOY", "EVENTS", "emergency_aid", True),
    K.LOOKOUT: KindInfo("LIGHT", "EVENTS", "lookout", False),        # net 0 AP; no page [待验证]
    K.CLEARING: KindInfo("EMPTY", "EMPTY", "clearing", False),
    K.SAFE_CORNER: KindInfo("REST", "EVENTS", "safe_corner", True),
    K.UNKNOWN_SECRET: KindInfo(None, "EVENTS", "unknown_secret", True),
    K.UNKNOWN_OMINOUS: KindInfo(None, "BATTLES", "unknown_ominous", True),
    K.UNREAD: KindInfo(None, "UNKNOWN", None, True),
    K.EMPTY: KindInfo("EMPTY", "EMPTY", None, False),
    K.UNSEEN: KindInfo(None, "UNKNOWN", None, True),
    K.EXIT_UNSEEN: KindInfo(None, "EVENTS", None, True, exit=True),
    K.BOSS_UNSEEN: KindInfo("BATTLE_BOSS", "BATTLES", "boss", True, exit=True),
    K.PLAYER: KindInfo(None, "EMPTY", None, False),
}

NODE_LABELS: dict[str, NodeKind] = {k.value: k for k in NodeKind}
NODE_LABELS.update({
    '"居民"据点': K.SETTLEMENT, "居民据点": K.SETTLEMENT, "「居民」据点": K.SETTLEMENT,
    "险路恶敌(BOSS)": K.BOSS, "险路恶敌（BOSS）": K.BOSS,
    "空节点": K.EMPTY, "?": K.UNSEEN, "出口？": K.EXIT_UNSEEN, "BOSS？": K.BOSS_UNSEEN,
    "当前位置": K.PLAYER, "★": K.PLAYER,
})

def node_kind(label: str) -> NodeKind:
    """Map an ark node label to a NodeKind (unknown text -> UNREAD)."""
    s = label.strip()
    if s in NODE_LABELS:
        return NODE_LABELS[s]
    if s.startswith("★") or s.startswith("当前位置"):
        return K.PLAYER
    if "据点" in s:
        return K.SETTLEMENT
    if s.startswith("险路恶敌"):
        return K.BOSS
    return K.UNREAD

# Movement items, copied from blackflow.db v_item_parts (scrap_type='MOVE') on 2026-11-10.
MOVE_ITEMS: dict[str, MoveItemSpec] = {s.name: s for s in [
    MoveItemSpec("简易遥控器", 1, 0, "chebyshev", 1, ("ALL",), True, ap_bonus=3),   # DB name has quotes: “简易遥控器”
    MoveItemSpec("一次性喷气背包", 1, 0, "any", None, ("ALL",), True),
    MoveItemSpec("力反馈方向盘", 2, 1, "line", None, ("ALL",), True),               # same row or column, any distance
    MoveItemSpec("坎诺特特快", 1, 1, "any", None, ("INCIDENT",), True, converts="BATTLE_SHOP"),
    MoveItemSpec("坎诺特的触须", 2, 1, "any", None, ("BATTLE_SHOP", "SCRAP_SHOP"), True, ingot_bonus=4),
    MoveItemSpec("小八界", 1, 0, "random", None, ("EVENTS", "EMPTY"), False),
    MoveItemSpec("报废假肢", 1, 1, "chebyshev", 1, ("ALL",), True),
    MoveItemSpec("报废轮子", 1, 1, "cross", 2, ("ALL",), True),
    MoveItemSpec("标准引擎", 3, 1, "chebyshev", 1, ("ALL",), True),
    MoveItemSpec("气垫底座", 2, 1, "manhattan", 2, ("ALL",), True),
    MoveItemSpec("紧急逃生座椅", 1, 1, "any", None, ("FINAL", "BATTLE_BOSS", "EVACUATE"), True),
    MoveItemSpec("结构性原理", 3, 1, "any", None, ("ALL",), True),
    MoveItemSpec("老妈妈的融雪", 1, 1, "any", None, ("EVENTS", "EMPTY"), True, hope_bonus=2),
    MoveItemSpec("试作外骨骼", 2, 1, "cross", 3, ("ALL",), True),
    MoveItemSpec("重弹簧", 1, 0, "manhattan", 2, ("ALL",), False),
    MoveItemSpec("鸣笛", 1, 1, "manhattan", 2, ("BATTLES",), True),
]}
MOVE_ITEM_ALIASES = {"“简易遥控器”": "简易遥控器", '"简易遥控器"': "简易遥控器"}

def item_can_target(spec: MoveItemSpec, kind: NodeKind) -> bool:
    """Target-type filter of a move item (range is route.py's job).  Unrevealed nodes only match broad groups."""
    if kind == K.PLAYER:
        return False
    info = KIND_INFO[kind]
    for t in spec.targets:
        if t == "ALL":
            return True
        if t in ("BATTLES", "EVENTS", "EMPTY") and info.group == t:
            return True
        if info.db_type is not None and info.db_type == t:
            return True
    return False

# Fixed tap points that need no on-page verification (DESIGN §5.2).  Anything else must come from THIS page.
FIXED_TAPS: dict[str, XY] = {
    "blank_continue": (640, 600),      # 事件引子/结果页, 获得X, 作战结算, 结算页, animation without SKIP
    "loot_done_ok": (640, 518),        # 战利品已全部领取 ✓
    "harvest_ok": (640, 642),          # 培育收获 ✓
    "map_blank": (40, 420),            # close the move panel / node panel  (NEVER 900,620: H-09)
    "map_zoom_out": (55, 573),
    "map_locate": (55, 515),
    "move_panel_open": (1235, 162),    # only while the move panel is CLOSED
    "recruit_done_enter": (1146, 421), # 招募完成 → 进入探索
    "commission_close": (640, 690),
    "part_detail_close": (640, 640),
}

# Whitelisted gestures: name -> (from, to, verb).  verb 'swipe' or 'drag'.
SWIPES: dict[str, tuple[XY, XY, str]] = {
    "exchange_down": ((950,470),(950,260),"swipe"),
    "exchange_up": ((950,260),(950,470),"swipe"),
    "event_up": ((1040, 500), (1040, 250), "swipe"),       # H-10: lift event options / reveal more options
    "event_down": ((1040, 250), (1040, 500), "swipe"),
    "move_panel_down": ((1060, 550), (1060, 300), "swipe"),
    "move_panel_overlap": ((1060, 550), (1060, 450), "swipe"),  # keep the clipped spring's charge in view
    "move_panel_reveal": ((1060, 350), (1060, 450), "swipe"),
    "move_panel_up": ((1060, 300), (1060, 550), "swipe"),   # back to the top row (徒步跋涉)
    "shop_rows_up": ((800, 520), (800, 300), "swipe"),
    "shop_rows_down": ((800, 300), (800, 520), "swipe"),
    "relics_up": ((640, 520), (640, 260), "swipe"),
    "box_right": ((1000, 400), (450, 400), "swipe"),
    "box_next_column": ((950, 400), (620, 400), "drag"),
    "box_left": ((450, 400), (1000, 400), "swipe"),
    "recruit_more": ((1100, 380), (500, 380), "drag"),
    "recruit_back": ((500, 380), (1100, 380), "drag"),       # run 16: back to a page seen while scrolling
    "skills_down": ((180, 600), (180, 420), "swipe"),
    "cards_left": ((1000, 467), (300, 467), "swipe"),       # 右侧还有卡片时 swipe left [待验证 coordinates]
}

# (regex on Action.target / text targets inside Action.script, rule id).  Never on page titles.
FORBIDDEN_TEXT: list[tuple[str, str]] = [
    (r"直接耗尽行动力", "H-03"),
    (r"余额提取|确认提取", "H-02"),
    (r"投资入口|前瞻性投资系统", "H-02"),
    (r"^余额\d+$", "H-02"),                      # shop bank entry '余额998@521,253'
    (r"开始行动|开始突袭", "H-04"),
    (r"放弃本次探索|确认放弃", "R-F-69"),
    (r"至纯源石|合成玉|提货券", "H-05"),
    (r"确认升级", "H-07"),                       # 生命游戏: out of scope
    (r"离开黑池", "R-F-21"),
    (r"血孩子", "R-N-20"),
    (r"果断求饶", "R-E(传奇团伙)"),
]

# (name, centre, radius px, rule, scope).  scope: 'map' 'move_panel' 'formation' 'investment' 'shop' 'any'.
FORBIDDEN_ZONES: list[tuple[str, XY, int, str, str]] = [
    ("直接耗尽行动力", (1197, 135), 45, "H-03", "map"),
    ("开始行动", (1080, 667), 70, "H-04", "formation"),
    ("move-panel row trap", (900, 620), 40, "H-09", "move_panel"),
    ("move-panel toggle while open", (1235, 162), 45, "H-09", "move_panel"),
    ("余额提取", (953, 313), 60, "H-02", "investment"),
    ("投资入口", (543, 313), 60, "H-02", "investment"),
    ("shop bank entry", (521, 253), 50, "H-02", "shop"),
    ("shop stray confirm spot", (984, 491), 30, "R-SH-03", "shop"),
]

# Continue-only pages: (regex on any info line, kind, script).  '{skip}' -> 'skip' when the `skip` widget is
# on screen, else 'tap 640,600'.  Same table as arkrogue.TRIVIAL, executed by the pilot itself.
TRIVIAL_RULES: list[tuple[str, TrivialKind, str]] = [
    (r"^事件引子/结果页", TrivialKind.EVENT_RESULT, "tap 640,600; ready 8"),
    (r"^进入新层", TrivialKind.FLOOR_TITLE, "wait 行动力 15"),
    (r"^(干员登场动画|招募动画|动画中|培育动画)", TrivialKind.ANIMATION, "{skip}; ready 8"),
    (r"加入了队伍", TrivialKind.JOINED, "{skip}; ready 8"),
    (r"^获得(加工品|收藏品|种子)", TrivialKind.OBTAINED, "tap 640,600; ready 8"),
    (r"^培育收获", TrivialKind.HARVEST, "tap 640,642; ready 8"),
    (r"^战利品已全部领取", TrivialKind.LOOT_DONE, "tap 640,518; ready 8"),
    (r"^作战结算", TrivialKind.BATTLE_RESULT, "tap 640,600; ready 8"),
    (r"^(特勤经验转化|肉鸽结算)", TrivialKind.RUN_SUMMARY, "tap 640,600; ready 8"),
    (r"^本次探索结算页", TrivialKind.RUN_SUMMARY, "tap 640,600; ready 8"),
    (r"^(关卡加载中|加载中)", TrivialKind.LOADING, "ready 15"),
]

# Rectangle where a computed map tap is allowed (x0, y0, x1, y1); the node panel / HUD / bottom bar are outside.
MAP_SAFE_RECT = (90, 120, 1180, 625)
MAP_SAFE_RECT_PANEL_OPEN = (90, 120, 800, 625)

# Which payload class goes with which page kind.
PAYLOAD_OF: dict[PageKind, type] = {
    PageKind.MAP: MapView, PageKind.EVENT: EventPage, PageKind.SHOP: ShopPage, PageKind.SHOP_CONFIRM: ShopConfirm,
    PageKind.INVESTMENT: InvestmentPage, PageKind.INVESTMENT_CONFIRM: InvestmentConfirm,
    PageKind.SEED_PLANT: SeedPlantPage, PageKind.RECRUIT: RecruitPage, PageKind.TICKETS: TicketsPage,
    PageKind.RECRUIT_DONE: RecruitDone, PageKind.TICKET_KEEP: TicketKeepPopup,
    PageKind.SPECIAL_RECRUIT: SpecialRecruitPage, PageKind.LOOT: LootPage, PageKind.LOOT_PICK: LootPickPage,
    PageKind.FORWARD_STEP: ForwardStepPage, PageKind.HIRE: HirePage, PageKind.PARTS_BOX: PartsBoxPage,
    PageKind.PART_DETAIL: PartDetailPage, PageKind.CARDS: CardsPage, PageKind.FORMATION: FormationPage,
    PageKind.SQUAD_PICK: SquadPickPage, PageKind.BATTLE: BattleInfo, PageKind.POPUP: PopupPage,
    PageKind.COLLECTIBLES: CollectiblesPage, PageKind.EXCHANGE: ExchangePage,
    PageKind.ENEMY_INTEL: TextPage, PageKind.TRIVIAL: TrivialPage,
    PageKind.ROGUE_MAIN: RogueMainPage, PageKind.DIFFICULTY: TextPage, PageKind.LIFEGAME: TextPage,
    PageKind.COMMISSION: TextPage, PageKind.UNKNOWN: TextPage,
}

# ----------------------------------------------------------------------------------------------------------
# tiny pure helpers
# ----------------------------------------------------------------------------------------------------------
def cell_key(c: Cell) -> str:
    return f"{c[0]},{c[1]}"

def key_cell(s: str) -> Cell:
    a, b = s.split(",")
    return int(a), int(b)

def sorted_edge(a: tuple[int, int], b: tuple[int, int]) -> tuple[tuple[int, int], tuple[int, int]]:
    return (a, b) if a <= b else (b, a)

def in_rect(xy: XY, rect: tuple[int, int, int, int]) -> bool:
    return rect[0] <= xy[0] <= rect[2] and rect[1] <= xy[1] <= rect[3]

def near(a: XY, b: XY, r: int) -> bool:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 <= r * r

def to_jsonable(obj: Any) -> Any:
    """dataclass -> dict, Enum -> value, tuple -> list, set -> sorted list, dict tuple keys -> 'a,b' strings."""
    # Most of a late-run save is already scalar. StrEnum/IntEnum need the
    # enum branch below, hence the exact type check.
    if obj is None or type(obj) in (str, int, float, bool):
        return obj
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, dict):
        return {(",".join(str(x) for x in k) if isinstance(k, tuple) else str(k)): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_jsonable(v) for v in obj]
    if isinstance(obj, (set, frozenset)):
        return sorted((to_jsonable(v) for v in obj), key=repr)
    return obj

@lru_cache(maxsize=128)
def _schema(tp: type) -> tuple:
    """Resolve postponed annotations once per persisted dataclass, never cache player data."""
    import typing
    hints = typing.get_type_hints(tp)
    return tuple((f.name, hints[f.name]) for f in dataclasses.fields(tp))


def from_jsonable(tp: Any, data: Any) -> Any:
    """Inverse of to_jsonable for the persisted types (RunState and everything inside it, FloorGraph, Decision …).

    tp is a type or a typing alias (e.g. RunState, Optional[Cell], dict[str, FloorMemory]).  Unknown keys in
    data are ignored; missing keys take the dataclass defaults (so old state files keep loading)."""
    import typing
    if data is None or tp is Any or type(data) is tp and tp in (str, int, float, bool):
        return data
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin is Union or (origin is not None and getattr(origin, "__name__", "") == "UnionType"):
        options = [a for a in args if a is not type(None)]
        if len(options) == 1:
            return from_jsonable(options[0], data)
        for a in options:                                   # ambiguous union: first one that fits
            try:
                return from_jsonable(a, data)
            except (TypeError, ValueError, KeyError):
                continue
        return data
    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        return tp(data)
    if isinstance(tp, type) and dataclasses.is_dataclass(tp):
        if not isinstance(data, dict):
            raise TypeError(f"{tp.__name__} expects an object, got {type(data).__name__}")
        kwargs = {name: from_jsonable(hint, data[name]) for name, hint in _schema(tp) if name in data}
        return tp(**kwargs)
    if origin is list:
        return [from_jsonable(args[0], v) for v in data]
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(from_jsonable(args[0], v) for v in data)
        return tuple(from_jsonable(a, v) for a, v in zip(args, data))
    if origin in (set, frozenset):
        return origin(from_jsonable(args[0], v) for v in data)
    if origin is dict:
        kt, vt = args

        def key(s: str) -> Any:
            if typing.get_origin(kt) is tuple:
                return tuple(int(x) for x in s.split(","))
            if isinstance(kt, type) and issubclass(kt, enum.Enum):
                return kt(s)
            if kt is int:
                return int(s)
            return s
        return {key(k): from_jsonable(vt, v) for k, v in data.items()}
    if tp is int and isinstance(data, str) and data.lstrip("-").isdigit():
        return int(data)
    return data

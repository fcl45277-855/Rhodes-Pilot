"""bfpilot.relic_eval - one explainable value for every collectible (藏品), from its real effects and the run.

User 2026-12-03: 「每一件藏品都按实际效果与手上干员等权衡」.  Shared, pure evaluator; policy_loot.relic_values (and through
it battle loot, N选1, shop shelves) uses it as the base score, the curated tier tables stay on top.

Data (read-only, `?mode=ro`): blackflow.db only — the release / portable build ships it with the bfpilot modules.
  rl_relics (395 rows: name, usage, category, price, related_ending, is_consumable_or_one_shot)
  rl_effects (729 parsed effect rows: kind ally/enemy/resource/economy/recruit/map/meta, target_scope, stat,
              norm_value, polarity, stack_source, condition)
  rl_guide_rating (curated guide ratings → a small prior), op_chars (profession / branch / position / rarity /
  trait / talents of every operator).  No tools/, no .runtime/gamedata, no loader at run time.
The weights are tools/relic_value.py's (COMBAT_W / ECON_W / COND_FACTORS / ENDING_W, 10 pts ≈ all-unit ATK +10 %);
this module adds what the run state knows:
  * who is really there: formal & present 1.0; away (先行一步, back next floor) 0.6; support_temp / 应急 0.3 (0 once
    the one-shot 机械师 is used); hired 0.15 (one fight).  Rarity / E2 weight a member's share (6★ 1.5, 5★ 1.0,
    4★ and below contribute zero personal combat gain; E2 ×1.2). The chosen core and guide-rated six-stars take priority.
  * profession / branch / melee-ranged coverage of every effect row, and the damage role (physical / arts / heal;
    arts = 术师 or a trait / talent that deals 法术伤害 — inferred from text) for enemy 物理 / 法术 damage-taken rows.
  * semantics: mode="acquire" (drop / N选1 / shop / free) counts everything; mode="keep" (what a held relic is still
    worth, e.g. for 失与得 / discard) drops 「获得时立即」 rows and one-shot relics already used, so a spent relic is
    worth ~0; 「下一个招募或进阶的干员」 rows are worth less when another next-recruit effect is already pending;
    「下次探索开局」 rows are worth 0 in this run; placeholder rows (效果由事件/节点逻辑实现) have no number → the guide
    prior or the neutral 30, flagged `no_numeric`.
  * risk: negative rows are summed separately (RelicEval.risk) and shown.
Score scale = policy_loot's: 30 neutral (unknown), ~60 good, ~90 must; score = clamp(30 + raw, 0, 100).
"""
from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

try:
    from bfpilot import types as T
    DB_URI = T.DB_URI
except Exception:                                    # noqa: BLE001 - standalone use
    T = None
    DB_URI = None

RELIC_EVAL_ON = True
SOURCE = "blackflow.db rl_effects (relic_eval)"
NEUTRAL = 30.0

PROF_CN = {"PIONEER": "先锋", "WARRIOR": "近卫", "TANK": "重装", "SNIPER": "狙击", "CASTER": "术师",
           "MEDIC": "医疗", "SUPPORT": "辅助", "SPECIAL": "特种", "TOKEN": "召唤物"}
# tools/relic_value.py weights (kept identical; see its docstring)
COMBAT_W = {
    ("atk", "pct"): 100, ("atk", "add"): 0.05, ("max_hp", "pct"): 45, ("def", "pct"): 30,
    ("def", "add"): 0.06, ("magic_resistance", "add"): 0.5, ("magic_resistance", "pct"): 30,
    ("attack_speed", "add"): 0.8, ("sp_recovery", "add"): 35, ("sp_gain", "add"): 2.5,
    ("initial_sp", "add"): 0.7, ("skill_sp_cost", "pct"): 60, ("cost", "add"): 4, ("cost", "pct"): 40,
    ("dp_gain", "add"): 3, ("initial_cost", "add"): 0.6, ("respawn_time", "pct"): 20,
    ("respawn_reset", "add"): 4, ("block_cnt", "add"): 6, ("damage_scale", "pct"): 70,
    ("first_hit_damage", "pct"): 12, ("heal_received", "pct"): 25, ("hp_regen_scale", "pct"): 0,
    ("hp_recovery", "add"): 1.0, ("hp_recovery_ratio", "pct"): 1000, ("heal_ratio", "pct"): 40,
    ("barrier", "pct"): 15, ("barrier", "add"): 0.05, ("element_resistance", "pct"): 15,
    ("evade_phys", "pct"): 50, ("evade_arts", "pct"): 30, ("evade_both", "pct"): 70,
    ("damage_cap_ratio", "pct"): 15, ("deploy_slot_free", "add"): 5, ("deploy_terrain", "add"): 8,
    ("camouflage", "add"): 2, ("stun", "add"): 1.2, ("levitate", "add"): 1.2, ("silence", "add"): 0.5,
    ("status_immunity", "add"): 10, ("burst_damage_atk_scale", "pct"): 2,
    ("connect_damage_atk_scale", "pct"): 30, ("sluggish", "pct"): 10, ("extra_arts_damage", "pct"): 40,
    ("damage_block_layers", "add"): 3, ("summon", "add"): 5, ("auto_skill", "add"): 8,
    ("ammo_refill", "pct"): 25, ("token_device", "add"): 3, ("revive_hp", "pct"): 15,
    ("def_penetrate", "pct"): 40, ("hp_loss_on_deploy", "pct"): 15, ("hp_loss_on_attack", "add"): 0.05,
    ("skill_forbidden", "add"): 10, ("damage_taken", "pct"): 50, ("deploy_limit", "add"): 6,
    ("enemy:max_hp", "pct"): 100, ("enemy:atk", "pct"): 40, ("enemy:def", "pct"): 25,
    ("enemy:def", "add"): 0.05, ("enemy:magic_resistance", "add"): 0.4, ("enemy:move_speed", "pct"): 20,
    ("enemy:enemy_weight", "add"): 3, ("enemy:phys_damage_taken", "pct"): 70,
    ("enemy:arts_damage_taken", "pct"): 50, ("enemy:true_damage_taken", "pct"): 10,
    ("enemy:element_damage_taken", "pct"): 20, ("enemy:damage_taken", "pct"): 60,
    ("enemy:damage_scale", "pct"): 5, ("enemy:status_duration_taken", "pct"): 10,
    ("enemy:dot_damage", "add"): 0.005, ("enemy:damage", "add"): 0.002, ("enemy:stun", "add"): 1.0,
    ("enemy:silence", "add"): 0.5, ("enemy:damage_reduction", "pct"): 40, ("enemy:ep_burst_atk_down", "add"): 5,
    ("enemy:boss_skill_damage", "pct"): 10, ("enemy:boss_weaken", "add"): 5, ("enemy:atk_scale", "pct"): 2,
    ("enemy:burst_damage_atk_scale", "pct"): 2,
}
UNKNOWN_COMBAT_W = 3
COND_FACTORS = [
    ("递减", 0.4),           # added here (not in tools/relic_value.py): 「60秒内递减」 buffs average well below full
    ("技能触发后1秒内", 0.25), ("战斗开始60秒内", 0.5), ("部署后10秒内", 0.25), ("在场停留", 0.5),
    ("仅阻挡1名敌人", 0.4), ("击倒敌人时，持续", 0.3), ("击倒敌人", 0.6), ("技能结束时", 0.7),
    ("生命越低越高", 0.25), ("闪避后", 0.3), ("弹药", 0.3), ("起飞", 0.15), ("降落", 0.15),
    ("未起飞", 0.5), ("首次部署炎国", 0.2), ("首次部署", 0.5), ("首个部署", 0.3), ("拥有屏障时", 0.5),
    ("周围4格每有1名干员", 1.5), ("敌人进入保护目标点", 0.15), ("晕眩/冻结/束缚", 0.3),
    ("浮空", 0.2), ("战斗开始时拥有护盾值", 0.8), ("蓝色目标点", 0.4), ("仅一次", 0.3),
    ("持有折戟-避锋", 0.3), ("持有铁卫-轻行", 0.3), ("持有残弩-神准", 0.3), ("持有断杖-同调", 0.3),
    ("持有钝爪-先机", 0.3), ("秒内未受到伤害", 0.6), ("攻击后", 1.0), ("自然回复技能", 0.8),
    ("攻击/受击回复技能", 0.4), ("受到伤害时", 0.5), ("受到元素损伤", 0.2), ("攻击面前直线", 0.5),
    ("元素爆发", 0.4), ("损伤爆发", 0.4), ("前两个探索区域", 1.0), ("概率", 1.0), ("每进入新区域", 1.0),
    ("零件", 1.0), ("源石锭", 1.0), ("追猎", 1.0), ("探测先锋", 1.0), ("完美作战", 1.0),
    ("每场战斗后", 1.0), ("击倒一名敌人", 1.0), ("指定作战", 1.0), ("与“居民”作战", 1.0),
    ("下一个招募", 1.0), ("随机", 1.0), ("开启技能时", 0.5), ("每对一个单位造成伤害", 1.0),
    ("精英和领袖登场", 1.0), ("被阻挡的敌人", 1.0), ("单次受到伤害", 1.0), ("攻击范围内", 0.8),
    ("部署时", 0.8), ("攻击时", 1.0), ("每使用1次技能", 1.0), ("技能未开启时", 1.0),
]
DEFAULT_COND = 0.6
# usage-text qualifiers the parsed row did not keep as a condition (applied only when the row has none)
USAGE_FACTORS = [("递减", 0.4), ("技能触发后1秒内", 0.25), ("部署后10秒内", 0.25), ("攻击范围外", 0.3)]
#                  (main-clause qualifiers only; a 「有N%概率」 usually belongs to another clause → not used)
SQUAD_WEIGHT_FLOOR = 4.0         # narrow (职业 / 分支) scopes: share of max(squad weight, this) — later recruits rarely
#                                  share one branch, so a 1-man squad does not make a branch relic «100 %»
ELEM_RE = re.compile(r"(元素损伤|灼燃损伤|凋亡损伤|神经损伤|寒冷损伤|侵蚀损伤)")
ECON_W = {
    "ingot": 1.0, "ingot_battle_drop": 12.0, "ingot_battle_drop_per_layer": 48.0, "exp_battle": 25.0,
    "hope": 2.5, "squad_capacity": 3.0, "part_capacity": 3.0, "action_point": 2.5,
    "employ_operator": 1.5, "random_relic": 8.0, "random_part": 5.0, "random_small_gift": 3.0,
    "loot_option": 30.0, "relic_drop_prob": 20.0, "ticket_option": 15.0, "shop_price:RELIC": 12.0,
    "shop_price:other": 3.0, "free_vehicle_move": 25.0, "vehicle_single_use": 20.0, "ingot_on_discard": 10.0,
    "target_hp": 2.0, "target_hp_max": 2.0, "shield": 2.0, "fail_protect": 15.0, "recruit_ticket": 15.0,
    "recruit_ticket_6": 25.0, "upgrade_ticket": 18.0, "temp_recruit_prob": 5.0, "reveal_nodes": 4.0,
    "relic": 20.0, "hope_cost": 2.0, "direct_upgrade": 6.0, "temp_operator": 4.0, "part": 10.0,
    "shop_refresh_cost": 0.5, "shop_pool": 3.0, "bubble_part": 10.0,
}
ENDING_W = {
    "rogue_6_relic_final_1": {2: 40, "other": -10}, "rogue_6_relic_final_2": {2: 40, "other": -10},
    "rogue_6_relic_final_3": {3: 60, "other": -60}, "rogue_6_relic_final_4": {3: 25, "other": 3},
    "rogue_6_relic_final_5": {3: 25, "other": 3}, "rogue_6_relic_final_6": {3: 30, "other": 3},
    "rogue_6_relic_final_7": {4: 50, "other": -30}, "rogue_6_relic_final_8": {4: 50, "other": -60},
    "rogue_6_relic_final_9": {4: 10, "other": 0}, "rogue_6_relic_final_10": {"other": -30},
    "rogue_6_relic_cargo_13": {3: 15, "other": 0},
}
PRIOR_WEIGHT = 0.5
# Battle-income relics (战斗掉落源石锭 / 指挥经验 multipliers) are worth the base income they multiply, which is tiny
# early: 学集裁判09 10:31「二层普站的收益只有 15 经验和 2 源石锭」; 凉笙 22:11「前两层 … 一战只能带来 1 块钱的额外收益」;
# 凉笙 52:21 late fights ≈ 20 锭 with these relics.  Base 锭 per fight by floor [推断 from those], ~3 fights a floor,
# later money discounted (early money snowballs: 凉笙 14:00「10 块钱的差距往往会被无限放大」).
BASE_DROP = {1: 2, 2: 2, 3: 4, 4: 6, 5: 8, 6: 8}
FIGHTS_PER_FLOOR = 3
LATER_DISCOUNT = 0.8
EXP_PER_FLOOR = 6.0              # points per +100 % 指挥经验 for one floor (≈ 0.5 level → ~2 hope) [推断]
EXHAUST_PER_FLOOR = 1.5          # 加工品使用次数耗尽 events per floor (复得之轮) [推断]
NODE_TYPES_SEEN = 2              # + floor: distinct non-battle node types visited (可疑的集点卡 stacks) [推断]
ZONE_IDX = {"Ⅰ": 1, "Ⅱ": 2, "Ⅲ": 3, "Ⅳ(假)": 4, "Ⅳ": 4, "Ⅴ": 5, "Ⅵ": 6, "Ⅶ": 7}
# presence of a squad member in this run's fights (user: 「临时离队」「借来的未确认能上场的临时支援」)
PRESENCE = {"present": 1.0, "away": 0.6, "support_temp": 0.3, "hired": 0.15, "spent": 0.0}
RARITY_W = {6: 1.5, 5: 1.0, 4: 0.6}
E2_W = 1.2
INSTANT = "获得时立即"
NEXT_RUN = "下次探索开局"
PLACEHOLDER = "占位"
NEXT_RECRUIT = "下一个招募或进阶的干员"


# ----------------------------------------------------------------------------------------------------------
# data (read-only, cached per DB URI)
# ----------------------------------------------------------------------------------------------------------
_LOCK = threading.Lock()
_CACHE: dict = {}


def _norm(s: Any) -> str:
    s = re.sub(r"[\s“”\"'「」『』《》<>（）()·]", "", str(s or ""))
    return s


class _Data:
    def __init__(self, uri: Optional[str]):
        self.error: Optional[str] = None
        self.relics: dict[str, dict] = {}            # id → row
        self.by_name: dict[str, list[str]] = {}       # norm name → ids
        self.effects: dict[str, list[dict]] = {}
        self.priors: dict[str, tuple[float, Optional[str], str]] = {}
        self.aliases: dict[str, str] = {}             # guide short name → real name
        self.ops: dict[str, dict] = {}
        if not uri:
            self.error = "no database path"
            return
        try:
            con = sqlite3.connect(uri, uri=True)
            con.row_factory = sqlite3.Row
            try:
                for r in con.execute("SELECT * FROM rl_relics"):
                    d = dict(r)
                    self.relics[d["id"]] = d
                    self.by_name.setdefault(_norm(d["name"]), []).append(d["id"])
                for r in con.execute("SELECT * FROM rl_effects ORDER BY relic_id, buff_idx, id"):
                    d = dict(r)
                    self.effects.setdefault(d["relic_id"], []).append(d)
                for r in con.execute("SELECT relic_id, rating_score, floor_window, guide_name, relic_name, item_kind "
                                     "FROM rl_guide_rating"):
                    rid, sc, fw, gname, rname, kind = tuple(r)
                    if rid and sc is not None and kind == "relic" and (rid not in self.priors or sc > self.priors[rid][0]):
                        self.priors[rid] = (float(sc), fw, gname or "")
                    if gname and rname and kind == "relic":
                        self.aliases.setdefault(_norm(gname), rname)
                cols = {r[1] for r in con.execute("PRAGMA table_info(op_chars)")}
                want = [c for c in ("char_id", "name", "rarity", "profession", "sub_profession_id", "position",
                                    "trait", "talents_e2", "talents_e1", "is_not_obtainable") if c in cols]
                for r in con.execute(f"SELECT {', '.join(want)} FROM op_chars"):
                    d = dict(r)
                    if not str(d.get("char_id", "")).startswith("char_"):
                        continue
                    k = _norm(d.get("name"))
                    if k and (k not in self.ops or (self.ops[k].get("is_not_obtainable") and not d.get("is_not_obtainable"))):
                        self.ops[k] = d
            finally:
                con.close()
        except sqlite3.Error as e:
            self.error = f"{type(e).__name__}: {e}"


def data(uri: Optional[str] = None) -> _Data:
    u = uri or DB_URI
    with _LOCK:
        d = _CACHE.get(u)
        if d is None:
            d = _CACHE[u] = _Data(u)
    return d


def resolve(name: str, uri: Optional[str] = None) -> Optional[dict]:
    """Relic row for a screen / guide name (quotes, spaces and brackets ignored; guide short names via rl_guide_rating)."""
    d = data(uri)
    k = _norm(name)
    ids = d.by_name.get(k)
    if not ids and k in d.aliases:
        ids = d.by_name.get(_norm(d.aliases[k]))
    if not ids:
        cands = [i for n, lst in d.by_name.items() if k and len(k) >= 2 and k in n for i in lst]
        ids = cands if len({d.relics[i]["name"] for i in cands}) == 1 else None
    if not ids:
        return None
    plain = [i for i in ids if not re.search(r"_[abc]$", i)]          # legacy -α/-β/-γ last
    return d.relics[(plain or ids)[0]]


# ----------------------------------------------------------------------------------------------------------
# run facts
# ----------------------------------------------------------------------------------------------------------
@dataclass
class Member:
    name: str
    profession: Optional[str] = None      # PIONEER … (None = not in op_chars)
    branch: Optional[str] = None
    position: Optional[str] = None        # MELEE / RANGED
    rarity: Optional[int] = None
    e2: bool = False
    presence: str = "present"
    role: str = "phys"                    # phys / arts / heal (inferred)
    element: bool = False                 # deals element damage (trait / talent text)
    barrier: bool = False                 # trait / talent gives 屏障 (skills are not in op_chars text)
    core_priority: float = 1.0

    @property
    def weight(self) -> float:
        if self.rarity is not None and self.rarity <= 4:
            return 0.0
        w = PRESENCE.get(self.presence, 1.0) * RARITY_W.get(self.rarity or 0, 0.4 if self.rarity else 0.8)
        return w * (E2_W if self.e2 else 1.0) * self.core_priority


@dataclass
class Facts:
    squad: list = field(default_factory=list)
    floor: int = 1
    ingots: int = 18
    parts: int = 4
    held: set = field(default_factory=set)       # held relic ids
    goal: int = 1
    next_recruit_pending: bool = False
    unknown_members: list = field(default_factory=list)
    barrier_build: bool = False           # flags.barrier_build (user / tables)

    def barrier_source(self, uri: Optional[str] = None) -> Optional[str]:
        if self.barrier_build:
            return "屏障体系"
        m = next((m for m in self.squad if m.barrier and PRESENCE.get(m.presence, 0) >= PRESENCE["away"]), None)
        #   (a support_temp / hired / spent member is not a standing barrier source)
        if m is not None:
            return m.name
        for rid in self.held:
            if any(e.get("stat") == "barrier" and (e.get("polarity") or 0) > 0 for e in data(uri).effects.get(rid, [])):
                return data(uri).relics.get(rid, {}).get("name") or rid
        return None

    @property
    def zones_left(self) -> int:
        return max(0, 6 - self.floor)

    @property
    def decay(self) -> float:
        return self.zones_left / 5.0


def _role(op: dict) -> str:
    prof = op.get("profession")
    if prof == "MEDIC":
        return "heal"
    if prof == "CASTER":
        return "arts"
    if "造成法术伤害" in str(op.get("trait") or ""):      # e.g. 辅助 / 特种 branches whose attacks deal arts damage
        return "arts"
    return "phys"


def _presence(e: Any, flags: dict) -> str:
    if getattr(e, "away", False):
        return "away"
    if getattr(e, "hired", False):
        return "hired"
    src = getattr(e, "source", "") or ""
    if src in ("support_temp", "emergency"):
        if _norm(getattr(e, "name", "")) == "机械师" and flags.get("temp_mechanic_used"):
            return "spent"
        return "support_temp"
    return "present"


def member(name: str, *, e2: bool = False, presence: str = "present", uri: Optional[str] = None) -> Member:
    op = data(uri).ops.get(_norm(re.sub(r"[(（].*?[)）]", "", name)))
    if op is None:
        return Member(name=name, e2=e2, presence=presence)
    txt = f"{op.get('trait') or ''}{op.get('talents_e1') or ''}{op.get('talents_e2') or ''}"
    return Member(name=name, profession=op.get("profession"), branch=op.get("sub_profession_id"),
                  position=op.get("position"), rarity=op.get("rarity"), e2=e2, presence=presence, role=_role(op),
                  element=bool(ELEM_RE.search(txt)), barrier="屏障" in txt)


def facts_from_ctx(ctx: Any, page: Any = None, uri: Optional[str] = None) -> Facts:
    st = getattr(ctx, "state", None)
    fl = dict(getattr(st, "flags", None) or {})
    from bfpilot import policy_ops, recruit_systems
    system = recruit_systems.selected(ctx)
    core_names = {fl.get("main_c"), (getattr(ctx, "vars", None) or {}).get("main_c"),
                  system.core if system else None}
    tiers = policy_ops.pdget(ctx, "six_star_tiers_dlc1", {}) if getattr(ctx, "pd", None) is not None else {}
    sq, unknown = [], []
    for e in getattr(st, "squad", None) or []:
        m = member(getattr(e, "name", ""), e2=bool(getattr(e, "promoted", False)), presence=_presence(e, fl), uri=uri)
        if m.name in core_names:
            m.core_priority = 1.7
        elif m.name in (tiers or {}).get("T0", []):
            m.core_priority = 1.35
        elif m.name in (tiers or {}).get("T1", []):
            m.core_priority = 1.15
        elif m.rarity == 5:
            m.core_priority = 0.4
        (sq if m.profession else unknown).append(m)
    floor = getattr(getattr(page, "hud", None), "floor", None) or getattr(st, "floor", None) or 1
    cash = getattr(getattr(page, "hud", None), "ingots", None)
    cash = cash if cash is not None else getattr(st, "ingots", None)
    held = set()
    for r in getattr(st, "relics", None) or []:
        row = resolve(r, uri)
        if row:
            held.add(row["id"])
    goal = {"I": 1, "II": 2, "III": 3, "IV": 4}.get(str(getattr(st, "target_ending", None) or "I"), 1)
    return Facts(squad=sq, floor=max(1, min(int(floor), 7)), ingots=int(cash if cash is not None else 10 + 8 * int(floor)),
                 parts=st.box_count if getattr(st, "box_count", None) is not None else len(getattr(st, "parts", None) or []), held=held, goal=goal,
                 next_recruit_pending=bool(fl.get("pending_next_op_relic")), unknown_members=unknown,
                 barrier_build=bool(fl.get("barrier_build")))


# ----------------------------------------------------------------------------------------------------------
# model
# ----------------------------------------------------------------------------------------------------------
def _mclass(mode: Any) -> str:
    return "add" if mode in ("add", "set", None) else "pct"


def coverage(scope: Optional[str], position: Optional[str], f: Facts) -> tuple[float, list[str]]:
    """(share of the squad's weight this scope hits, names hit).  Empty squad → generic defaults."""
    scope = scope or "all"
    sq = [m for m in f.squad if m.weight > 0]
    tot = sum(m.weight for m in sq)
    if scope.startswith("enemy"):
        if scope == "enemy":
            return 1.0, []
        tag = scope.split(":", 1)[1]
        return {"ELITE": 0.5, "居民": 0.15, "blocked": 0.6}.get(tag, 0.1), []
    if scope.startswith("random:"):
        k = float(scope.split(":")[1])
        return min(1.0, k / max(len(sq), 6)), []
    if scope == "char:next_recruit":
        return min(1.0, 2.0 / max(len(sq), 6)) * (0.5 if f.next_recruit_pending else 1.0), []
    if scope.startswith("char:"):
        return 0.15, []
    if scope == "employ":
        return 0.2, []

    def pos_ok(m: Member) -> bool:
        return position is None or (m.position or "").lower() == str(position).lower()

    def share(pred, narrow: bool = False) -> tuple[float, list[str]]:
        hit = [m for m in sq if pred(m)]
        den = max(tot, SQUAD_WEIGHT_FLOOR) if narrow else tot
        return (sum(m.weight for m in hit) / den if den else 0.0), [m.name for m in hit]
    if scope in ("all", "operators", "run") or scope.startswith("unit:"):
        if not sq:
            return (0.5 if position else 1.0), []
        return share(pos_ok)
    if scope.startswith("profession:"):
        profs = scope.split(":", 1)[1].split(";")[0].split(",")
        if f.squad and not sq:
            return 0.0, []
        if "召唤物" in profs:
            return 0.15, []
        if not sq:
            return min(1.0, 0.25 * len(profs)), []
        return share(lambda m: PROF_CN.get(m.profession or "") in profs and pos_ok(m), narrow=True)
    if scope.startswith("branch:"):
        if f.squad and not sq:
            return 0.0, []
        br = scope.split(":", 1)[1].split(";")[0].split("|")
        if not sq:
            return 0.12, []
        return share(lambda m: m.branch in br, narrow=True)
    return (1.0 if not sq else 0.5), []


def role_share(stat: str, f: Facts) -> Optional[tuple[float, str]]:
    """Damage-role share for enemy 物理 / 法术 damage-taken and extra 法术 damage rows (None = not role-specific)."""
    if "element" in stat:
        if not f.squad:
            return 0.25, "没有队伍信息（元素按 1/4）"
        tot = max(sum(m.weight for m in f.squad if m.weight > 0), SQUAD_WEIGHT_FLOOR)   # narrow like a branch
        s = sum(m.weight for m in f.squad if m.weight > 0 and m.element) / tot
        return s, f"元素输出占比 {s:.0%}"
    role = "phys" if "phys" in stat else ("arts" if "arts" in stat else None)
    if role is None:
        return None
    dealers = [m for m in f.squad if m.weight > 0 and m.role != "heal"]
    tot = sum(m.weight for m in dealers)
    if not tot:
        return 0.5, "伤害定位未知（按一半）"
    s = sum(m.weight for m in dealers if m.role == role) / tot
    return s, f"{'物理' if role == 'phys' else '法术'}输出占比 {s:.0%}"


def usage_factor(usage: str) -> tuple[float, Optional[str]]:
    for kw, fct in USAGE_FACTORS:
        if kw in (usage or ""):
            return fct, kw
    return 1.0, None


def cond_factor(cond: Optional[str]) -> float:
    if not cond:
        return 1.0
    for kw, fct in COND_FACTORS:
        if kw in cond:
            return fct
    return DEFAULT_COND


def expected_stacks(e: dict, f: Facts) -> float:
    src, smax = e.get("stack_source"), e.get("stack_max")
    zl = f.zones_left
    cond = e.get("condition") or ""
    if src == "parts":
        s = f.parts
    elif src and src.startswith("ingot:"):
        s = f.ingots / float(src.split(":")[1])
    elif src == "chase_battle":
        s = 0.35 * zl + 0.3
    elif src == "stage_pass":
        s = 0.75 * zl
    elif src == "battle":
        s = 0.5 * 0.3 * 4 * zl
    elif src == "perfect_battle":
        s = 1 + 0.5 * 3 * zl * 0.7
    elif src == "kills":
        s = 0.5 * zl * 60
    elif src and src.startswith("part_value:"):
        s = f.parts * 8 / float(src.split(":")[1])
    elif src == "zone_in":
        s = max(0, 3 - f.floor) / float(zl + 1)
    elif src and src.startswith("relic_layer"):
        s = 0.5
    elif smax and "每使用1次技能" in cond:
        s = 5.0
    elif smax:
        s = 0.4 * smax
    else:
        return 1.0
    if smax:
        s = min(s, smax)
    return max(0.0, s)


def _zone_of(cond: str) -> Optional[int]:
    m = re.search(r"区域(Ⅳ\(假\)|Ⅰ|Ⅱ|Ⅲ|Ⅳ|Ⅴ|Ⅵ|Ⅶ)", cond or "")
    return ZONE_IDX.get(m.group(1)) if m else None


def _floors_left(f: Facts) -> list[int]:
    return [x for x in range(f.floor, 7)]


def battle_income(f: Facts) -> float:
    """Discounted base 锭 still to come from fights (this floor included)."""
    return sum(BASE_DROP.get(x, 8) * FIGHTS_PER_FLOOR * LATER_DISCOUNT ** (x - f.floor) for x in _floors_left(f))


def _disc_floors(f: Facts) -> float:
    return sum(LATER_DISCOUNT ** (x - f.floor) for x in _floors_left(f))


def _econ_value(e: dict, f: Facts) -> tuple[float, Optional[str]]:
    st, v = e.get("stat"), e.get("value")
    cond = e.get("condition") or ""
    zl, decay = f.zones_left, f.decay
    z = _zone_of(cond)
    if z is not None and ("进入区域" in cond or "视野全部揭露" in cond):
        if (z <= f.floor and "视野" not in cond) or z < f.floor:
            return 0.0, "区域已过"
        if "视野" in cond:
            v = (v or 0) * 0.2
    v = 1.0 if v is None else v
    if st == "random_part" and "使用次数耗尽" in cond:
        n = EXHAUST_PER_FLOOR * len(_floors_left(f))
        return v * ECON_W["random_part"] * n, f"约 {n:.0f} 次加工品耗尽"
    if (e.get("source") or "").startswith("bubble:"):
        return ECON_W["bubble_part"] * (zl + 1) * 0.8, f"{zl + 1} 层 × 稀有自然物"
    if st == "ingot":
        if "指挥等级达到" in cond:
            return v * 0.6, "10 级奖励"
        return v * ECON_W["ingot"] * (1.0 if z is not None else 0.5 + 0.5 * decay), None
    if st == "ingot_battle_drop":
        bi = battle_income(f)
        return v * bi, f"后面战斗基础收入约 {bi:.0f} 锭（折现）"
    if st == "ingot_battle_drop_per_layer":
        stacks = min(8, NODE_TYPES_SEEN + f.floor)
        bi = battle_income(f)
        return v * stacks * bi, f"约 {stacks} 种节点 × 战斗收入 {bi:.0f} 锭"
    if st == "exp_battle":
        return v * EXP_PER_FLOOR * _disc_floors(f), None
    if st == "hope":
        return v * ECON_W["hope"] * (0.4 + 0.6 * decay), None
    if str(st).startswith("hope_cost"):
        cov = coverage((e.get("target_scope") or "").split(";")[0], None, f)[0] if e.get("target_scope") else 1
        return -v * ECON_W["hope_cost"] * 3 * decay * max(cov, 0.2) * 2, None
    if st in ("squad_capacity", "part_capacity"):
        return v * ECON_W[st] * (0.3 + 0.7 * decay), None
    if st == "shop_price":
        k = "shop_price:RELIC" if ":RELIC:" in (e.get("target_scope") or "") else "shop_price:other"
        return ECON_W[k] * decay * 2 * abs(e.get("norm_value") or 0), None
    if st == "recruit_ticket":
        return v * (ECON_W["recruit_ticket_6"] if "_6_" in (e.get("resource_id") or "") else ECON_W["recruit_ticket"]), None
    if st in ("target_hp", "target_hp_max", "shield", "fail_protect", "upgrade_ticket", "relic", "part",
              "temp_operator", "direct_upgrade", "shop_pool", "action_point", "employ_operator", "random_relic",
              "random_part", "random_small_gift"):
        return v * ECON_W[st], None
    if st in ("loot_option", "relic_drop_prob", "ticket_option", "temp_recruit_prob", "ingot_on_discard"):
        return v * ECON_W[st] * decay, None
    if st in ("free_vehicle_move", "vehicle_single_use"):
        return v * ECON_W[st] * (0.3 + 0.7 * decay), None
    if st == "reveal_nodes":
        return ECON_W[st] * (0.5 + decay), None
    if st == "shop_refresh_cost":
        return abs(v) * ECON_W[st] * decay, None
    return 0.0, None


ECON_GROUP = {"action_point": "行动力", "free_vehicle_move": "行动力", "vehicle_single_use": "行动力",
              "hope": "希望", "hope_cost": "希望", "target_hp": "生命", "target_hp_max": "生命", "shield": "生命"}


@dataclass
class RelicEval:
    name: str
    relic_id: Optional[str] = None
    score: float = NEUTRAL                        # 0–100, policy_loot scale
    raw: float = 0.0
    combat: float = 0.0
    economy: float = 0.0
    ending: float = 0.0
    prior: float = 0.0
    risk: float = 0.0                             # sum of negative contributions (≤ 0)
    groups: dict = field(default_factory=dict)    # 战斗 / 经济 / 行动力 / 希望 / 生命 → points
    fit: str = "unknown"                          # full / partial / none / unknown / n/a
    usage: str = ""
    lines: list = field(default_factory=list)     # (abs points, text) strongest first
    notes: list = field(default_factory=list)
    flags: set = field(default_factory=set)       # unknown_name / no_numeric / next_run_only / one_shot / spent / ending
    mode: str = "acquire"
    cites: list = field(default_factory=lambda: [SOURCE])

    def why(self, n: int = 3) -> str:
        head = f"效果评估 {self.score:.0f}"
        if "unknown_name" in self.flags:
            return f"{head}（库里没有这个藏品名，按中性 {NEUTRAL:.0f}）"
        parts = [t for _a, t in self.lines[:n]]
        if self.risk < -0.5:
            parts.append(f"代价 {self.risk:.0f}")
        parts += self.notes[:2]
        return head + ("：" + "；".join(parts) if parts else "")


def _row_text(e: dict, pts: float, cov: float, who: list, extra: str = "") -> str:
    tgt = f"估算覆盖权重 {cov:.0%}" + (f"（{'、'.join(who[:3])}）" if who else "")
    return f"{e.get('stat')}{'' if e.get('value') is None else e.get('value')} {tgt}{extra} {pts:+.1f}"


def evaluate(name: str, facts: Facts, *, mode: str = "acquire", spent: bool = False,
             uri: Optional[str] = None) -> RelicEval:
    """One relic.  mode 'acquire' (drop / N选1 / shop / free) or 'keep' (residual value of a held relic, e.g. what
    giving it away at 失与得 costs).  spent=True: a one-shot / next-recruit relic whose effect already fired."""
    row = resolve(name, uri)
    ev = RelicEval(name=name, mode=mode)
    if row is None:
        ev.flags.add("unknown_name")
        ev.notes.append("库里没有这个名字")
        return ev
    d = data(uri)
    ev.relic_id, ev.usage = row["id"], str(row.get("usage") or "")
    effs = d.effects.get(row["id"], [])
    one_shot = bool(row.get("is_consumable_or_one_shot"))
    if one_shot:
        ev.flags.add("one_shot")
    nxt = any(NEXT_RECRUIT in (e.get("condition") or "") or e.get("target_scope") == "char:next_recruit" for e in effs)
    if nxt:
        ev.flags.add("next_recruit")
    if mode == "keep" and (spent or (nxt and row["id"] in facts.held and not facts.next_recruit_pending)):
        ev.flags.add("spent")                         # its 下一个招募 effect already went to someone
    combat = economy = risk = 0.0
    numeric = 0
    covs: list[float] = []
    groups: dict = {}
    casters = sum(1 for m in facts.squad if m.profession == "CASTER") if facts.squad else 2
    for e in effs:
        kind, st = e.get("kind"), e.get("stat") or ""
        cond = e.get("condition") or ""
        if PLACEHOLDER in cond or kind == "meta":
            continue
        companion = re.match(r"持有([\u4e00-\u9fff]{2}-[\u4e00-\u9fff]{2})(?:时|且)", cond)
        if companion:
            required = resolve(companion[1], uri)
            if required is None or required["id"] not in facts.held:
                message = f"组合效果需持有{companion[1]}，当前未确认，暂不计入"
                if message not in ev.notes:
                    ev.notes.append(message)
                continue
        if NEXT_RUN in cond:
            ev.flags.add("next_run_only")
            continue
        if mode == "keep" and ("spent" in ev.flags or cond.strip().startswith(INSTANT)):
            continue                                  # already paid out / used up: nothing left to keep
        pol = e.get("polarity") or 0
        pts, text = 0.0, ""
        if kind in ("ally", "enemy") and st != "initial_cost":
            if pol == 0:
                continue
            key = (("enemy:" if kind == "enemy" else "") + st, _mclass(e.get("value_mode")))
            nv = abs(e["norm_value"] if e.get("norm_value") is not None else (e.get("value") or 0))
            w = COMBAT_W.get(key)
            if w is None:
                cov, who = coverage(e.get("target_scope"), e.get("target_position"), facts)
                pts = UNKNOWN_COMBAT_W * pol * cov
                if pol > 0 and kind == "ally":
                    covs.append(cov)
                text = _row_text(e, pts, cov, who)
            else:
                cov, who = coverage(e.get("target_scope"), e.get("target_position"), facts)
                rs = role_share(st, facts) if (kind == "enemy" or st == "extra_arts_damage") else None
                extra = ""
                if rs is not None:
                    cov *= rs[0]
                    extra = f"，{rs[1]}"
                cf = cond_factor(cond)
                uf, ukw = usage_factor(ev.usage)
                if ukw and ukw not in cond:
                    cf *= uf
                    extra += f"，效果文字「{ukw}」×{uf:g}"
                if "拥有屏障时" in cond or "生命越低越高" in cond:
                    # 屏障 effects need a barrier source; 「生命越低越高」 only pays when low HP can be held (屏障 set) [推断]
                    bs = facts.barrier_source(uri)
                    base_cf = 0.5 if "拥有屏障时" in cond else 0.25
                    cf = base_cf if bs else 0.1
                    extra += f"，屏障来源：{bs}" if bs else "，没有屏障来源 ×0.1"
                stk = expected_stacks(e, facts)
                m = re.search(r"([\d.]+)概率", cond)
                if m and not e.get("stack_source"):
                    cf *= float(m.group(1))
                if "每有1名术师" in cond:
                    stk *= min(max(casters, 0), 8)
                if "每进入新区域时(叠加)" in cond:
                    stk = facts.floor + 0.5 * facts.zones_left
                pts = w * nv * pol * cov * cf * stk
                if pol > 0 and kind == "ally":
                    covs.append(cov)
                    core_hits = [m.name for m in facts.squad if m.name in who and m.core_priority > 1 and m.weight > 0]
                    if core_hits:
                        extra += "，受益主力 " + "、".join(core_hits[:3])
                text = _row_text(e, pts, cov, who, extra)
            combat += pts
            groups["战斗"] = groups.get("战斗", 0.0) + pts
        elif st in ("initial_cost", "deploy_limit"):
            pts = COMBAT_W[(st, "add")] * (e.get("value") or 0)
            combat += pts
            groups["战斗"] = groups.get("战斗", 0.0) + pts
            text = f"{st}+{e.get('value') or 0} {pts:+.1f}"
        elif kind in ("resource", "economy", "recruit", "map"):
            pts, note = _econ_value(e, facts)
            if NEXT_RECRUIT in cond and facts.next_recruit_pending:
                pts *= 0.5
                note = (note + "；" if note else "") + "已有一个『下一个招募』效果在等"
            economy += pts
            g = ECON_GROUP.get(st.split(":")[0], "经济")
            groups[g] = groups.get(g, 0.0) + pts
            text = f"{st} {'' if e.get('value') is None else e.get('value')} {pts:+.1f}" + (f"（{note}）" if note else "")
        else:
            continue
        numeric += 1
        if pts < 0:
            risk += pts
        if abs(pts) >= 0.5 and text:
            ev.lines.append((abs(pts), text))
    if "next_run_only" in ev.flags and not numeric:
        ev.notes.append("只在下次探索开局生效，本局无收益")
    ew = ENDING_W.get(row["id"])
    ending = 0.0
    if ew and mode == "acquire":
        ending = float(ew.get(facts.goal, ew.get("other", 0)))
        ev.flags.add("ending")
        ev.lines.append((abs(ending), f"结局{facts.goal} {ending:+.0f}"))
    prior = 0.0
    pr = d.priors.get(row["id"])
    if pr is not None and mode == "acquire":
        sc, fw, gname = pr
        prior = PRIOR_WEIGHT * (sc - 50)
        if fw and not _in_window(fw, facts.floor):
            prior *= 0.5
        ev.lines.append((abs(prior), f"攻略评分 {sc:.0f}（{gname}）{prior:+.1f}"))
    if not numeric:
        ev.flags.add("no_numeric")
        if "spent" in ev.flags:
            ev.notes.append("一次性效果已用掉，留着没有收益")
        elif "next_run_only" not in ev.flags:
            ev.notes.append("库里没有可计算的数值（效果由事件 / 节点逻辑实现），按攻略评分或中性分")
    if covs:
        mx = max(covs)
        ev.fit = "none" if mx <= 1e-6 else ("partial" if mx < 0.5 else "full")
        if ev.fit == "none":
            ev.notes.append("本局重点干员中没有能吃到这个战斗效果的对象")
    else:
        ev.fit = "n/a"
    ev.combat, ev.economy, ev.ending, ev.prior, ev.risk = combat, economy, ending, prior, risk
    ev.groups = {k: round(v, 1) for k, v in groups.items() if abs(v) >= 0.05}
    ev.raw = combat + economy + ending + prior
    ev.score = max(0.0, min(100.0, NEUTRAL + ev.raw))
    ev.lines.sort(key=lambda x: -x[0])
    if facts.unknown_members:
        ev.notes.append(f"认不出的干员不计入：{'、'.join(m.name for m in facts.unknown_members[:3])}")
    return ev


def _in_window(w: Any, floor: int) -> bool:
    if w in ("any", None, ""):
        return True
    if w == "start":
        return floor <= 1
    m = re.match(r"(\d)(?:-(\d))?$", str(w))
    if not m:
        return True
    lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    return lo <= floor <= hi


def evaluate_many(names: Iterable[str], facts: Facts, *, mode: str = "acquire",
                  uri: Optional[str] = None) -> dict[str, RelicEval]:
    return {n: evaluate(n, facts, mode=mode, uri=uri) for n in names}


def rank(names: Iterable[str], facts: Facts, *, mode: str = "acquire", uri: Optional[str] = None) -> list[RelicEval]:
    """N选1 / free drop / shop shelf: every option through the same evaluate(), best first."""
    return sorted(evaluate_many(list(names), facts, mode=mode, uri=uri).values(), key=lambda e: -e.score)


def for_ctx(names: Iterable[str], ctx: Any, page: Any = None, *, mode: str = "acquire") -> dict[str, RelicEval]:
    """The runtime entry: facts from the run state (squad / floor / cash / parts / held / ending / flags)."""
    return evaluate_many(list(names), facts_from_ctx(ctx, page), mode=mode)


def coverage_report(uri: Optional[str] = None) -> dict:
    """Whole-DB coverage: how many relics have computable numbers, placeholder-only, next-run-only, unknown ops."""
    d = data(uri)
    f = Facts()
    out = {"relics": len(d.relics), "effect_rows": sum(len(v) for v in d.effects.values()), "numeric": 0,
           "no_numeric": [], "next_run_only": [], "one_shot": 0, "with_prior": 0, "error": d.error}
    for rid, r in d.relics.items():
        ev = evaluate(r["name"], f, uri=uri)
        if "no_numeric" in ev.flags:
            out["no_numeric"].append(r["name"])
        else:
            out["numeric"] += 1
        if "next_run_only" in ev.flags:
            out["next_run_only"].append(r["name"])
        out["one_shot"] += 1 if r.get("is_consumable_or_one_shot") else 0
        out["with_prior"] += 1 if rid in d.priors else 0
    return out

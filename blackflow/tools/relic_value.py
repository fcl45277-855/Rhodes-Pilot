"""relic_value.py - in-run value estimate for 「沉沦者的黑流树海」 collectibles (藏品).

Usage (python -I, PYTHONIOENCODING=utf-8):
  python -I relic_value.py --squad 机械师,维什戴尔,酒神 --floor 2 --top 20
  python -I relic_value.py --squad 机械师,维什戴尔,酒神 --floor 1 --candidates 悲伤的红,迷藏,至宝指环
  options: --ingots N (current 源石锭, default 10+8*floor), --goal 1-4 (target ending,
           default 1), --parts N (parts in 零件箱, default 3+floor), --held 悲伤的红,...
           --db PATH, --include-variants (legacy -α/-β/-γ), --json

Data: rl_relics / rl_effects / rl_guide_rating (built by blackflow/loaders/relics.py).
The DB is blackflow/blackflow.db if it holds rl_* tables, else scratch_relics.db, else
the loader is run into an in-memory DB. Operators come from op_chars when present,
else from .runtime/gamedata/character_table.json.

MODEL (heuristic, points ~ "how much this relic helps the run"; 10 pts ~ all-unit ATK +10%)
  score = combat + economy + ending + prior
  combat  = sum over effect rows with kind ally/enemy:
            W[stat, mode-class] * |norm_value| * polarity * coverage * cond_factor * stacks
            - W: COMBAT_W (mode-class 'pct' for percent/mul rows, 'add' for flat rows)
            - polarity: +1 helps us, -1 hurts (from rl_effects)
            - coverage: share of the squad the scope hits (all/operators -> 1, filtered by
              melee/ranged; profession:/branch: -> matching members / squad size; with no
              squad: profession 0.25, branch 0.12, position 0.5); enemy scopes ~1
              (ELITE 0.5, 居民 0.15, blocked 0.6, specific enemy 0.1); single-unit buffs
              (random:N, char:next_recruit) -> N/max(n,6) (next recruit x2: you pick a carry)
            - cond_factor: COND_FACTORS keyword table (e.g. 技能触发后1秒内 0.25,
              战斗开始60秒内 0.5); unknown non-empty condition -> DEFAULT_COND (0.6)
            - stacks: stack_source -> expected stacks (parts -> --parts, ingot:5 -> ingots/5,
              chase_battle -> 0.35*zones_left, ...) or 0.4*stack_max for in-battle stacks
  economy = resource/economy/recruit rows valued with ECON_W, scaled by
            decay = zones_left/5 (zones_left = max(0, 6-floor)): economy is worth more
            early; per-zone rewards count only zones not yet entered.
  ending  = ENDING_W per related_ending vs --goal (key items for the goal are +,
            items that steer away from the goal or are pure handicaps are -).
  prior   = PRIOR_WEIGHT * (guide rating_score - 50) using the best curated rating in
            rl_guide_rating (half weight when --floor is outside its floor_window).
  score_per_ingot = score / price (MAA shop price, or rarity-inferred).
"""
import argparse
import json
import os
import re
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
BLACKFLOW = os.path.dirname(HERE)
ROOT = os.path.dirname(BLACKFLOW)
GAMEDATA = os.path.join(ROOT, '.runtime', 'gamedata')
LOADER = os.path.join(BLACKFLOW, 'loaders', 'relics.py')
DB_CANDIDATES = [os.path.join(BLACKFLOW, 'blackflow.db'), os.path.join(BLACKFLOW, 'scratch_relics.db')]

PROF_CN = {'PIONEER': '先锋', 'WARRIOR': '近卫', 'TANK': '重装', 'SNIPER': '狙击', 'CASTER': '术师',
           'MEDIC': '医疗', 'SUPPORT': '辅助', 'SPECIAL': '特种', 'TOKEN': '召唤物'}

# points per 1.0 of |norm_value| (pct = percent/mul rows, add = flat rows)
COMBAT_W = {
    ('atk', 'pct'): 100, ('atk', 'add'): 0.05, ('max_hp', 'pct'): 45, ('def', 'pct'): 30,
    ('def', 'add'): 0.06, ('magic_resistance', 'add'): 0.5, ('magic_resistance', 'pct'): 30,
    ('attack_speed', 'add'): 0.8, ('sp_recovery', 'add'): 35, ('sp_gain', 'add'): 2.5,
    ('initial_sp', 'add'): 0.7, ('skill_sp_cost', 'pct'): 60, ('cost', 'add'): 4, ('cost', 'pct'): 40,
    ('dp_gain', 'add'): 3, ('initial_cost', 'add'): 0.6, ('respawn_time', 'pct'): 20,
    ('respawn_reset', 'add'): 4, ('block_cnt', 'add'): 6, ('damage_scale', 'pct'): 70,
    ('first_hit_damage', 'pct'): 12, ('heal_received', 'pct'): 25, ('hp_regen_scale', 'pct'): 0,
    ('hp_recovery', 'add'): 1.0, ('hp_recovery_ratio', 'pct'): 1000, ('heal_ratio', 'pct'): 40,
    ('barrier', 'pct'): 15, ('barrier', 'add'): 0.05, ('element_resistance', 'pct'): 15,
    ('evade_phys', 'pct'): 50, ('evade_arts', 'pct'): 30, ('evade_both', 'pct'): 70,
    ('damage_cap_ratio', 'pct'): 15, ('deploy_slot_free', 'add'): 5, ('deploy_terrain', 'add'): 8,
    ('camouflage', 'add'): 2, ('stun', 'add'): 1.2, ('levitate', 'add'): 1.2, ('silence', 'add'): 0.5,
    ('status_immunity', 'add'): 10, ('burst_damage_atk_scale', 'pct'): 2,
    ('connect_damage_atk_scale', 'pct'): 30, ('sluggish', 'pct'): 10, ('extra_arts_damage', 'pct'): 40,
    ('damage_block_layers', 'add'): 3, ('summon', 'add'): 5, ('auto_skill', 'add'): 8,
    ('ammo_refill', 'pct'): 25, ('token_device', 'add'): 3, ('revive_hp', 'pct'): 15,
    ('def_penetrate', 'pct'): 40, ('hp_loss_on_deploy', 'pct'): 15, ('hp_loss_on_attack', 'add'): 0.05,
    ('skill_forbidden', 'add'): 10, ('damage_taken', 'pct'): 50, ('deploy_limit', 'add'): 6,
    # enemy-side
    ('enemy:max_hp', 'pct'): 100, ('enemy:atk', 'pct'): 40, ('enemy:def', 'pct'): 25,
    ('enemy:def', 'add'): 0.05, ('enemy:magic_resistance', 'add'): 0.4, ('enemy:move_speed', 'pct'): 20,
    ('enemy:enemy_weight', 'add'): 3, ('enemy:phys_damage_taken', 'pct'): 70,
    ('enemy:arts_damage_taken', 'pct'): 50, ('enemy:true_damage_taken', 'pct'): 10,
    ('enemy:element_damage_taken', 'pct'): 20, ('enemy:damage_taken', 'pct'): 60,
    ('enemy:damage_scale', 'pct'): 5, ('enemy:status_duration_taken', 'pct'): 10,
    ('enemy:dot_damage', 'add'): 0.005, ('enemy:damage', 'add'): 0.002, ('enemy:stun', 'add'): 1.0,
    ('enemy:silence', 'add'): 0.5, ('enemy:damage_reduction', 'pct'): 40, ('enemy:ep_burst_atk_down', 'add'): 5,
    ('enemy:boss_skill_damage', 'pct'): 10, ('enemy:boss_weaken', 'add'): 5, ('enemy:atk_scale', 'pct'): 2,
    ('enemy:burst_damage_atk_scale', 'pct'): 2,
}
UNKNOWN_COMBAT_W = 3          # flat points for an unlisted combat stat (times polarity)
COND_FACTORS = [               # (keyword in condition, factor) first match wins
    ('技能触发后1秒内', 0.25), ('战斗开始60秒内', 0.5), ('部署后10秒内', 0.25), ('在场停留', 0.5),
    ('仅阻挡1名敌人', 0.4), ('击倒敌人时，持续', 0.3), ('击倒敌人', 0.6), ('技能结束时', 0.7),
    ('生命越低越高', 0.25), ('闪避后', 0.3), ('弹药', 0.3), ('起飞', 0.15), ('降落', 0.15),
    ('未起飞', 0.5), ('首次部署炎国', 0.2), ('首次部署', 0.5), ('首个部署', 0.3), ('拥有屏障时', 0.5),
    ('周围4格每有1名干员', 1.5), ('敌人进入保护目标点', 0.15), ('晕眩/冻结/束缚', 0.3),
    ('浮空', 0.2), ('战斗开始时拥有护盾值', 0.8), ('蓝色目标点', 0.4), ('仅一次', 0.3),
    ('持有折戟-避锋', 0.3), ('持有铁卫-轻行', 0.3), ('持有残弩-神准', 0.3), ('持有断杖-同调', 0.3),
    ('持有钝爪-先机', 0.3), ('秒内未受到伤害', 0.6), ('攻击后', 1.0), ('自然回复技能', 0.8),
    ('攻击/受击回复技能', 0.4), ('受到伤害时', 0.5), ('受到元素损伤', 0.2), ('攻击面前直线', 0.5),
    ('元素爆发', 0.4), ('损伤爆发', 0.4), ('前两个探索区域', 1.0), ('概率', 1.0), ('每进入新区域', 1.0),
    ('零件', 1.0), ('源石锭', 1.0), ('追猎', 1.0), ('探测先锋', 1.0), ('完美作战', 1.0),
    ('每场战斗后', 1.0), ('击倒一名敌人', 1.0), ('指定作战', 1.0), ('与“居民”作战', 1.0),
    ('下一个招募', 1.0), ('随机', 1.0), ('开启技能时', 0.5), ('每对一个单位造成伤害', 1.0),
    ('精英和领袖登场', 1.0), ('被阻挡的敌人', 1.0), ('单次受到伤害', 1.0), ('攻击范围内', 0.8),
    ('部署时', 0.8), ('攻击时', 1.0), ('每使用1次技能', 1.0), ('技能未开启时', 1.0),
]
DEFAULT_COND = 0.6
ECON_W = {   # points per unit of value
    'ingot': 1.0, 'ingot_battle_drop': 12.0, 'ingot_battle_drop_per_layer': 12.0 * 4, 'exp_battle': 25.0,
    'hope': 2.5, 'squad_capacity': 3.0, 'part_capacity': 3.0, 'action_point': 2.5,
    'employ_operator': 1.5, 'random_relic': 8.0, 'random_part': 5.0, 'random_small_gift': 3.0,
    'loot_option': 30.0, 'relic_drop_prob': 20.0, 'ticket_option': 15.0, 'shop_price:RELIC': 12.0,
    'shop_price:other': 3.0, 'free_vehicle_move': 25.0, 'vehicle_single_use': 20.0, 'ingot_on_discard': 10.0,
    'target_hp': 2.0, 'target_hp_max': 2.0, 'shield': 2.0, 'fail_protect': 15.0, 'recruit_ticket': 15.0,
    'recruit_ticket_6': 25.0, 'upgrade_ticket': 18.0, 'temp_recruit_prob': 5.0, 'reveal_nodes': 4.0,
    'relic': 20.0, 'hope_cost': 2.0, 'direct_upgrade': 6.0, 'temp_operator': 4.0, 'part': 10.0,
    'shop_refresh_cost': 0.5, 'shop_pool': 3.0, 'bubble_part': 10.0,
}
ENDING_W = {  # relic id -> {goal: points, 'other': points}
    'rogue_6_relic_final_1': {2: 40, 'other': -10}, 'rogue_6_relic_final_2': {2: 40, 'other': -10},
    'rogue_6_relic_final_3': {3: 60, 'other': -60}, 'rogue_6_relic_final_4': {3: 25, 'other': 3},
    'rogue_6_relic_final_5': {3: 25, 'other': 3}, 'rogue_6_relic_final_6': {3: 30, 'other': 3},
    'rogue_6_relic_final_7': {4: 50, 'other': -30}, 'rogue_6_relic_final_8': {4: 50, 'other': -60},
    'rogue_6_relic_final_9': {4: 10, 'other': 0}, 'rogue_6_relic_final_10': {'other': -30},
    'rogue_6_relic_cargo_13': {3: 15, 'other': 0},
}
PRIOR_WEIGHT = 0.5
PARAM_NOTES = {
    'DEFAULT_COND': (DEFAULT_COND, 'cond_factor for an unrecognised condition'),
    'UNKNOWN_COMBAT_W': (UNKNOWN_COMBAT_W, 'flat points for an unlisted combat stat'),
    'PRIOR_WEIGHT': (PRIOR_WEIGHT, 'points per guide-score point above 50'),
    'DECAY': (5, 'economy decay = max(0, 6-floor)/5'),
}
ZONE_IDX = {'Ⅰ': 1, 'Ⅱ': 2, 'Ⅲ': 3, 'Ⅳ(假)': 4, 'Ⅳ': 4, 'Ⅴ': 5, 'Ⅵ': 6, 'Ⅶ': 7}


# ------------------------------------------------------------------ data access
def _has_rl(conn):
    try:
        return conn.execute("SELECT COUNT(*) FROM rl_effects").fetchone()[0] > 0
    except sqlite3.Error:
        return False


def _load_loader():
    import importlib.util
    spec = importlib.util.spec_from_file_location('blackflow_loader_relics', LOADER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def get_conn(db=None):
    for p in ([db] if db else DB_CANDIDATES):
        if p and os.path.exists(p):
            c = sqlite3.connect(p)
            if _has_rl(c):
                return c
            c.close()
    c = sqlite3.connect(':memory:')
    _load_loader().load(c)
    return c


_OPS = None


def load_operators(conn=None):
    """name -> dict(char_id, profession, branch, position). Prefers obtainable chars."""
    global _OPS
    if _OPS is not None:
        return _OPS
    ops = {}
    rows = []
    if conn is not None:
        try:
            cols = [r[1] for r in conn.execute('PRAGMA table_info(op_chars)')]
            if {'name', 'profession', 'sub_profession_id', 'position'} <= set(cols):
                q = 'SELECT char_id,name,%s,profession,sub_profession_id,position,%s FROM op_chars' % (
                    'appellation' if 'appellation' in cols else "''",
                    'is_not_obtainable' if 'is_not_obtainable' in cols else '0')
                rows = [tuple(r) for r in conn.execute(q)]
        except sqlite3.Error:
            rows = []
    if not rows:
        p = os.path.join(GAMEDATA, 'character_table.json')
        with open(p, encoding='utf-8') as f:
            ct = json.load(f)
        rows = [(k, v['name'], v.get('appellation') or '', v['profession'], v['subProfessionId'],
                 v['position'], 1 if v.get('isNotObtainable') else 0) for k, v in ct.items()
                if k.startswith('char_')]
    for cid, name, app, prof, sub, pos, nob in rows:
        if not str(cid).startswith('char_'):
            continue
        rec = dict(char_id=cid, name=name, profession=prof, branch=sub, position=pos, not_obtainable=nob)
        for key in (name, (app or '').lower()):
            if not key:
                continue
            if key not in ops or (ops[key]['not_obtainable'] and not nob):
                ops[key] = rec
    _OPS = ops
    return ops


def resolve_squad(names, conn=None):
    ops = load_operators(conn)
    out, missing = [], []
    for n in names:
        n = n.strip()
        if not n:
            continue
        r = ops.get(n) or ops.get(n.lower())
        if r is None:
            cands = [v for k, v in ops.items() if n in k and not v['not_obtainable']]
            r = cands[0] if len(cands) == 1 else None
        if r is None:
            missing.append(n)
        else:
            out.append(r)
    return out, missing


# ------------------------------------------------------------------ scoring
class Ctx:
    def __init__(self, squad=None, floor=1, ingots=None, goal=1, parts=None, held=()):
        self.squad = squad or []
        self.floor = max(1, min(int(floor), 7))
        self.ingots = (10 + 8 * self.floor) if ingots is None else ingots
        self.goal = goal or 1
        self.parts = (3 + self.floor) if parts is None else parts
        self.held = set(held or ())
        self.zones_left = max(0, 6 - self.floor)
        self.decay = self.zones_left / 5.0
        self.n = len(self.squad)


def _mclass(mode):
    return 'add' if mode in ('add', 'set', None) else 'pct'


def coverage(scope, position, ctx):
    scope = scope or 'all'
    sq = ctx.squad
    if scope.startswith('enemy'):
        if scope == 'enemy':
            return 1.0
        tag = scope.split(':', 1)[1]
        return {'ELITE': 0.5, '居民': 0.15, 'blocked': 0.6}.get(tag, 0.1)
    if scope.startswith('random:'):
        k = float(scope.split(':')[1])
        return min(1.0, k / max(ctx.n, 6))
    if scope == 'char:next_recruit':
        return min(1.0, 2.0 / max(ctx.n, 6))
    if scope == 'employ':
        return 0.2

    def pos_ok(m):
        return position is None or m['position'].lower() == position.lower()
    if scope in ('all', 'operators', 'run') or scope.startswith('unit:'):
        if not sq:
            return 0.5 if position else 1.0
        return sum(1 for m in sq if pos_ok(m)) / len(sq)
    if scope.startswith('profession:'):
        profs = scope.split(':', 1)[1].split(';')[0].split(',')
        if '召唤物' in profs:
            return 0.15
        if not sq:
            return min(1.0, 0.25 * len(profs))
        return sum(1 for m in sq if PROF_CN.get(m['profession']) in profs and pos_ok(m)) / len(sq)
    if scope.startswith('branch:'):
        br = scope.split(':', 1)[1].split(';')[0].split('|')
        if not sq:
            return 0.12
        return sum(1 for m in sq if m['branch'] in br) / len(sq)
    return 1.0 if not sq else 0.5


def cond_factor(cond):
    if not cond:
        return 1.0
    for kw, f in COND_FACTORS:
        if kw in cond:
            return f
    return DEFAULT_COND


def expected_stacks(e, ctx):
    src, smax = e['stack_source'], e['stack_max']
    zl = ctx.zones_left
    if src == 'parts':
        s = ctx.parts
    elif src and src.startswith('ingot:'):
        s = ctx.ingots / float(src.split(':')[1])
    elif src == 'chase_battle':
        s = 0.35 * zl + 0.3
    elif src == 'stage_pass':
        s = 0.75 * zl
    elif src == 'battle':
        s = 0.5 * 0.3 * 4 * zl
    elif src == 'perfect_battle':
        s = 1 + 0.5 * 3 * zl * 0.7
    elif src == 'kills':
        s = 0.5 * zl * 60
    elif src and src.startswith('part_value:'):
        s = ctx.parts * 8 / float(src.split(':')[1])
    elif src == 'zone_in':      # 襁褓巨龙: only the first two zones, out of the remaining run
        s = max(0, 3 - ctx.floor) / float(ctx.zones_left + 1)
    elif src and src.startswith('relic_layer'):
        s = 0.5
    elif smax and e['condition'] and '每使用1次技能' in e['condition']:
        s = 5.0                 # skills used per operator per battle
    elif smax:
        s = 0.4 * smax          # in-battle stacking (per second / per hit)
    else:
        return 1.0
    if smax:
        s = min(s, smax)
    return max(0.0, s)


def _zone_of(cond):
    if not cond:
        return None
    m = re.search(r'区域(Ⅳ\(假\)|Ⅰ|Ⅱ|Ⅲ|Ⅳ|Ⅴ|Ⅵ|Ⅶ)', cond)
    return ZONE_IDX.get(m.group(1)) if m else None


def _econ_value(e, ctx):
    st, v = e['stat'], e['value']
    cond = e['condition'] or ''
    zl, decay = ctx.zones_left, ctx.decay
    z = _zone_of(cond)
    if z is not None and ('进入区域' in cond or '视野全部揭露' in cond):
        if z <= ctx.floor and '视野' not in cond:
            return 0.0, 'past zone'
        if z < ctx.floor:
            return 0.0, 'past zone'
        if '视野' in cond:
            v = (v or 0) * 0.2          # need to reveal every node of the zone (rarely done)
    v = 1.0 if v is None else v
    if (e['source'] or '').startswith('bubble:'):
        return ECON_W['bubble_part'] * (zl + 1) * 0.8, '%d zones x rare natural' % (zl + 1)
    if st == 'ingot':
        if '指挥等级达到' in cond:
            return v * 0.6, 'lv10 bonus'
        f = 1.0 if z is not None else (0.5 + 0.5 * decay)
        return v * ECON_W['ingot'] * f, None
    if st in ('ingot_battle_drop', 'ingot_battle_drop_per_layer'):
        return v * ECON_W[st] * zl, None
    if st == 'exp_battle':
        return v * ECON_W[st] * zl, None
    if st == 'hope':
        return v * ECON_W['hope'] * (0.4 + 0.6 * decay), None
    if st.startswith('hope_cost'):
        cov = coverage(e['target_scope'].split(';')[0], None, ctx) if e['target_scope'] else 1
        return -v * ECON_W['hope_cost'] * 3 * decay * max(cov, 0.2) * 2, None
    if st in ('squad_capacity', 'part_capacity'):
        w = ECON_W[st]
        if st == 'part_capacity' and ('悲伤的红' in ctx.held or 'rogue_6_relic_cargo_2' in ctx.held):
            w += 0.08 * 100 * 0.7
        return v * w * (0.3 + 0.7 * decay), None
    if st == 'shop_price':
        key = 'shop_price:RELIC' if ':RELIC:' in (e['target_scope'] or '') else 'shop_price:other'
        return ECON_W[key] * decay * 2 * abs(e['norm_value'] or 0), None
    if st == 'recruit_ticket':
        w = ECON_W['recruit_ticket_6'] if '_6_' in (e['resource_id'] or '') else ECON_W['recruit_ticket']
        return v * w, None
    if st in ('target_hp', 'target_hp_max', 'shield', 'fail_protect', 'upgrade_ticket', 'relic', 'part',
              'temp_operator', 'direct_upgrade', 'shop_pool'):
        return v * ECON_W[st], None
    if st in ('action_point', 'employ_operator', 'random_relic', 'random_part', 'random_small_gift'):
        return v * ECON_W[st], None
    if st in ('loot_option', 'relic_drop_prob', 'ticket_option', 'temp_recruit_prob', 'ingot_on_discard'):
        return v * ECON_W[st] * decay, None
    if st in ('free_vehicle_move', 'vehicle_single_use'):
        return v * ECON_W[st] * (0.3 + 0.7 * decay), None
    if st == 'reveal_nodes':
        return ECON_W[st] * (0.5 + decay), None
    if st == 'shop_refresh_cost':
        return abs(v) * ECON_W[st] * decay, None
    return 0.0, None


def score_relic(rel, effects, ctx, prior=None):
    combat = economy = 0.0
    parts = []
    casters = sum(1 for m in ctx.squad if m['profession'] == 'CASTER') if ctx.squad else 2
    for e in effects:
        kind, st = e['kind'], e['stat']
        pol = e['polarity'] or 0
        if kind in ('ally', 'enemy') and st not in ('initial_cost',):
            if pol == 0:
                continue
            key = (('enemy:' if kind == 'enemy' else '') + st, _mclass(e['value_mode']))
            nv = abs(e['norm_value'] if e['norm_value'] is not None else (e['value'] or 0))
            w = COMBAT_W.get(key)
            if w is None:
                pts = UNKNOWN_COMBAT_W * pol
                cov = cf = stk = 1.0
            else:
                cov = coverage(e['target_scope'], e['target_position'], ctx)
                cf = cond_factor(e['condition'])
                stk = expected_stacks(e, ctx)
                m = re.search(r'([\d.]+)概率', e['condition'] or '')
                if m and not e['stack_source']:
                    cf *= float(m.group(1))          # e.g. 猎犬咖啡: 3% of enemies get +100% HP
                if e['condition'] and '每有1名术师' in e['condition']:
                    stk *= min(max(casters, 0), 8)
                if e['condition'] and '每进入新区域时(叠加)' in e['condition']:
                    stk = ctx.floor + 0.5 * ctx.zones_left
                pts = w * nv * pol * cov * cf * stk
            combat += pts
            if abs(pts) >= 0.5:
                parts.append((abs(pts), '%s%+.3g%s cov%.2f cf%.2f x%.1f=%+.1f' % (
                    st, (e['norm_value'] if e['norm_value'] is not None else e['value']) or 0,
                    '' if _mclass(e['value_mode']) == 'add' else '(pct)', cov, cf, stk, pts)))
        elif st == 'initial_cost' or (st == 'deploy_limit'):
            pts = COMBAT_W[(st, 'add')] * (e['value'] or 0)
            combat += pts
            parts.append((abs(pts), '%s+%g=%+.1f' % (st, e['value'] or 0, pts)))
        elif kind in ('resource', 'economy', 'recruit', 'map'):
            pts, note = _econ_value(e, ctx)
            economy += pts
            if abs(pts) >= 0.5:
                parts.append((abs(pts), '%s %s=%+.1f%s' % (st, e['value'] if e['value'] is not None else '',
                                                          pts, (' (%s)' % note) if note else '')))
    ending = 0.0
    ew = ENDING_W.get(rel['id'])
    if ew:
        ending = ew.get(ctx.goal, ew.get('other', 0))
        parts.append((abs(ending), 'ending(goal %d)=%+g' % (ctx.goal, ending)))
    pr = 0.0
    if prior is not None:
        score, window = prior
        pr = PRIOR_WEIGHT * (score - 50)
        if window and not _in_window(window, ctx.floor):
            pr *= 0.5
        parts.append((abs(pr), 'guide %s[%s]=%+.1f' % (score, window, pr)))
    total = combat + economy + ending + pr
    parts.sort(key=lambda x: -x[0])
    price = rel['price']
    return dict(id=rel['id'], name=rel['name'], price=price, category=rel['category'], score=round(total, 1),
                combat=round(combat, 1), economy=round(economy, 1), ending=round(ending, 1), prior=round(pr, 1),
                score_per_ingot=round(total / price, 2) if price else None,
                breakdown='; '.join(p[1] for p in parts[:6]))


def _in_window(w, floor):
    if w in ('any', None, ''):
        return True
    if w == 'start':
        return floor <= 1
    m = re.match(r'(\d)(?:-(\d))?$', w)
    if not m:
        return True
    lo = int(m.group(1))
    hi = int(m.group(2) or lo)
    return lo <= floor <= hi


def _priors(conn):
    out = {}
    for rid, sc, fw in conn.execute(
            "SELECT relic_id, rating_score, floor_window FROM rl_guide_rating "
            "WHERE relic_id IS NOT NULL AND rating_score IS NOT NULL AND item_kind='relic'"):
        if rid not in out or sc > out[rid][0]:
            out[rid] = (sc, fw)
    return out


def score_all(conn, ctx, names=None, include_variants=False, all_types=False):
    conn.row_factory = sqlite3.Row
    q = "SELECT * FROM rl_relics WHERE 1=1"
    args = []
    if not all_types:
        q += " AND item_type='RELIC'"
    rels = [dict(r) for r in conn.execute(q, args)]
    if not include_variants:
        rels = [r for r in rels if not re.search(r'_[abc]$', r['id'])]
    if names:
        rels = [r for r in rels if r['name'] in names or r['id'] in names]
    effs = {}
    for e in conn.execute('SELECT * FROM rl_effects'):
        effs.setdefault(e['relic_id'], []).append(dict(e))
    priors = _priors(conn)
    conn.row_factory = None
    res = [score_relic(r, effs.get(r['id'], []), ctx, priors.get(r['id'])) for r in rels]
    res.sort(key=lambda x: -x['score'])
    return res


def resolve_relic_names(conn, names):
    """Map short/colloquial names (红, 金杯, 指环...) to real relic names via rl_guide_rating."""
    out, missing = [], []
    real = {r[0] for r in conn.execute("SELECT name FROM rl_relics")}
    for n in names:
        n = n.strip()
        if not n:
            continue
        if n in real:
            out.append(n)
            continue
        r = conn.execute("SELECT relic_name FROM rl_guide_rating WHERE guide_name=? AND relic_name IS NOT NULL "
                         "AND item_kind='relic' LIMIT 1", (n,)).fetchone()
        if r:
            out.append(r[0])
            continue
        r = conn.execute("SELECT candidates FROM rl_guide_rating WHERE guide_name=? AND match_type='ambiguous' "
                         "AND candidates IS NOT NULL LIMIT 1", (n,)).fetchone()
        if r:                       # ambiguous short name (盾, 贵宾): score every real candidate
            cs = [x for x in r[0].split(',') if x in real]
            if cs:
                out.extend(cs)
                continue
        c = [x for x in real if n in x]
        if len(c) == 1:
            out.append(c[0])
        else:
            missing.append(n)
    return out, missing


# ------------------------------------------------------------------ DB documentation
SCENARIOS = [('generic_f1', 1, 18, 1), ('generic_f3', 3, 34, 1), ('generic_f5', 5, 50, 1), ('goal3_f3', 3, 34, 3)]


def populate_tables(conn):
    conn.execute('CREATE TABLE IF NOT EXISTS rl_value_params (param TEXT PRIMARY KEY, value REAL, note TEXT)')
    conn.execute('DELETE FROM rl_value_params')
    rows = []
    for (st, mc), w in COMBAT_W.items():
        rows.append(('combat:%s:%s' % (st, mc), w, 'points per 1.0 |norm_value|'))
    for k, w in ECON_W.items():
        rows.append(('economy:%s' % k, w, 'points per unit (scaled by decay where documented)'))
    for kw, f in COND_FACTORS:
        rows.append(('cond:%s' % kw, f, 'condition factor'))
    for rid, d in ENDING_W.items():
        for g, p in d.items():
            rows.append(('ending:%s:%s' % (rid, g), p, 'ending points for goal'))
    for k, (v, note) in PARAM_NOTES.items():
        rows.append((k, v, note))
    conn.executemany('INSERT OR REPLACE INTO rl_value_params VALUES (?,?,?)', rows)
    conn.execute('DELETE FROM rl_value_model')
    for name, fl, ing, goal in SCENARIOS:
        ctx = Ctx(None, fl, ing, goal)
        for r in score_all(conn, ctx):
            conn.execute('INSERT INTO rl_value_model VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                name, r['id'], r['name'], fl, goal, r['score'], r['combat'], r['economy'], r['ending'],
                r['prior'], r['price'], r['score_per_ingot'], r['breakdown']))


# ------------------------------------------------------------------ CLI
def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
    ap = argparse.ArgumentParser(description='Estimate in-run value of BlackFlow relics')
    ap.add_argument('--squad', default='', help='comma separated operator names')
    ap.add_argument('--floor', type=int, default=1)
    ap.add_argument('--ingots', type=int, default=None)
    ap.add_argument('--goal', type=int, default=1, choices=[1, 2, 3, 4])
    ap.add_argument('--parts', type=int, default=None)
    ap.add_argument('--held', default='', help='relics already held (comma separated)')
    ap.add_argument('--top', type=int, default=20)
    ap.add_argument('--candidates', default='', help='only score these relics (short names ok)')
    ap.add_argument('--db', default=None)
    ap.add_argument('--include-variants', action='store_true')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    conn = get_conn(a.db)
    squad, missing = resolve_squad([s for s in re.split('[,，]', a.squad) if s.strip()], conn)
    held, _ = resolve_relic_names(conn, [s for s in re.split('[,，]', a.held) if s.strip()])
    ctx = Ctx(squad, a.floor, a.ingots, a.goal, a.parts, held)
    names = None
    unknown = []
    if a.candidates:
        names, unknown = resolve_relic_names(conn, re.split('[,，]', a.candidates))
    res = score_all(conn, ctx, names, a.include_variants)
    if not a.candidates:
        res = res[:a.top]
    if a.json:
        print(json.dumps(dict(squad=[m['name'] for m in squad], missing=missing, unknown_relics=unknown,
                              floor=ctx.floor, ingots=ctx.ingots, goal=ctx.goal, parts=ctx.parts,
                              results=res), ensure_ascii=False, indent=1))
        return 0
    print('squad: %s%s | floor %d | ingots %d | parts %d | goal ending %d' % (
        ', '.join('%s(%s/%s)' % (m['name'], PROF_CN.get(m['profession']), m['branch']) for m in squad) or '(generic)',
        ('  [unknown: %s]' % ','.join(missing)) if missing else '', ctx.floor, ctx.ingots, ctx.parts, ctx.goal))
    if unknown:
        print('unknown relic names:', ','.join(unknown))
    print('%3s %-14s %5s %6s %6s %6s %5s %5s %6s  %s' % ('#', 'relic', 'price', 'score', 'combat', 'econ',
                                                          'end', 'prior', 'pt/锭', 'breakdown'))
    for i, r in enumerate(res, 1):
        print('%3d %-14s %5s %6.1f %6.1f %6.1f %5.0f %5.1f %6s  %s' % (
            i, r['name'], r['price'] if r['price'] is not None else '-', r['score'], r['combat'], r['economy'],
            r['ending'], r['prior'], r['score_per_ingot'] if r['score_per_ingot'] is not None else '-',
            r['breakdown']))
    return 0


if __name__ == '__main__':
    sys.exit(main())

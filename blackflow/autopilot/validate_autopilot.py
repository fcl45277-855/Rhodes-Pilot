"""Validate MAA roguelike autopilot files (BlackFlow) against MAA's own tile + operator data.

Usage (always run isolated):
    python -I -X utf8 validate_autopilot.py [file_or_dir ...] [--roster 维什戴尔,机械师,...] [--map]

Default target: the directory this script lives in.

Checks per file:
  * JSON keys / stage_name == file stem / direction in up,down,left,right,none
  * every location is inside the MAA tile map
    (~/maa-cli/data/resource/Arknights-Tile-Pos/ro6_*.json, tiles[y][x], y = 0 top row)
  * the tile is deployable (buildableType != 0) and of the right kind for the operators
    in the entry's groups (MELEE -> lowland, RANGED -> highland; position from battle_data.json)
  * every group name exists in recruitment.json (config copy preferred, data copy as fallback)
  * duplicate locations in deploy_plan (allowed: later entries are fallbacks, reported as info)
With --roster: picks, per entry, the first roster operator found in the groups (group order)
that fits the tile, applies its max-elite attack range rotated to the entry's direction and
prints the covered tiles.  With --map: prints the grid with plan indices.

Exit code 1 if any ERROR.
"""
import glob
import json
import os
import sys

MAA = os.path.expanduser("~/maa-cli")
TILE_DIR = MAA + '/data/resource/Arknights-Tile-Pos'
BATTLE = MAA + '/data/resource/battle_data.json'
RECRUIT = [MAA + '/config/resource/roguelike/BlackFlow/recruitment.json',
           MAA + '/data/resource/roguelike/BlackFlow/recruitment.json']
DIRS = {'up', 'down', 'left', 'right', 'none'}
KEYS = {'stage_name', 'replacement_home', 'blacklist_location', 'deploy_plan', 'retreat_plan',
        'role_order', 'force_deploy_direction', 'force_air_defense_when_deploy_blocking_num',
        'not_use_dice'}


def load_json(p):
    with open(p, encoding='utf-8') as f:
        return json.load(f)


def tile_index():
    idx = {}
    # ro6_n_* (normal) and ro6_e_* (emergency) share the same tiles; list normal first
    files = sorted(glob.glob(TILE_DIR + '/ro6_*.json'), key=lambda f: ('_e_' in os.path.basename(f), f))
    for f in files:
        d = load_json(f)
        idx.setdefault(d['name'], []).append((os.path.basename(f), d))
    return idx


def groups_map():
    for p in RECRUIT:
        if os.path.exists(p):
            d = load_json(p)
            return {g['name']: [o['name'] for o in g['opers']] for g in d['priority']}, p
    raise SystemExit('recruitment.json not found')


def ops_map():
    d = load_json(BATTLE)
    by_name = {}
    for v in d['chars'].values():
        by_name.setdefault(v['name'], v)
    return by_name, d['ranges']


def kind(t):
    b, h = t['buildableType'], t['heightType']
    if b == 0:
        return None
    if b == 3:
        return 'ANY'
    return 'MELEE' if h == 0 else 'RANGED'


def fits(pos, k):
    if k is None:
        return False
    if k == 'ANY' or pos in ('NONE', None):
        return True
    return pos == k


def rotate(off, d):
    dx, dy = off  # facing right: dx forward, dy lateral (symmetric in practice)
    if d == 'right':
        return dx, -dy
    if d == 'left':
        return -dx, dy
    if d == 'down':
        return dy, dx
    if d == 'up':
        return -dy, -dx
    return dx, -dy


def main(argv):
    roster, show_map, targets = None, False, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '--roster':
            roster = [x.strip() for x in argv[i + 1].split(',') if x.strip()]; i += 2; continue
        if a == '--map':
            show_map = True; i += 1; continue
        targets.append(a); i += 1
    if not targets:
        targets = [os.path.dirname(os.path.abspath(__file__))]
    files = []
    for t in targets:
        files += sorted(glob.glob(os.path.join(t, '*.json'))) if os.path.isdir(t) else [t]
    tiles = tile_index()
    groups, gpath = groups_map()
    ops, ranges = ops_map()
    print('groups from', gpath)
    n_err = 0
    for f in files:
        errs, warns, infos = [], [], []
        try:
            a = load_json(f)
        except Exception as e:  # noqa
            print('\n##', f, '\n  ERROR bad json', e); n_err += 1; continue
        stem = os.path.splitext(os.path.basename(f))[0]
        name = a.get('stage_name')
        if name != stem:
            errs.append('stage_name %r != file name %r' % (name, stem))
        for k in a:
            if k not in KEYS and not k.endswith('_Doc'):
                warns.append('unknown key %r' % k)
        cand = tiles.get(name)
        if not cand:
            print('\n##', f, '\n  ERROR no ro6 tile file named', name); n_err += 1; continue
        tfile, T = cand[0]
        W, H = T['width'], T['height']
        print('\n## %s  (%s, %dx%d)' % (name, tfile, W, H))

        def tile(loc):
            x, y = loc
            if not (0 <= x < W and 0 <= y < H):
                return None
            return T['tiles'][y][x]
        for h in a.get('replacement_home', []):
            if tile(h['location']) is None:
                errs.append('replacement_home %s out of map' % h['location'])
            if h.get('direction', 'none') not in DIRS:
                errs.append('replacement_home bad direction %r' % h.get('direction'))
        for loc in a.get('blacklist_location', []):
            if tile(loc) is None:
                errs.append('blacklist %s out of map' % loc)
        seen = {}
        grid = [[None] * W for _ in range(H)]
        for n, p in enumerate(a.get('deploy_plan', []), 1):
            loc, d = p.get('location'), p.get('direction', 'none')
            t = tile(loc)
            tag = '#%d %s %s' % (n, loc, d)
            if d not in DIRS:
                errs.append('%s bad direction' % tag)
            if t is None:
                errs.append('%s out of map' % tag); continue
            k = kind(t)
            if k is None:
                errs.append('%s tile not deployable (%s)' % (tag, t['tileKey'])); continue
            if 'condition' in p:
                c = p['condition']
                if not (isinstance(c, list) and len(c) == 2 and c[0] <= c[1]):
                    errs.append('%s bad condition %r' % (tag, c))
            if tuple(loc) in seen:
                infos.append('%s shares tile with #%d (fallback entry)' % (tag, seen[tuple(loc)]))
            seen.setdefault(tuple(loc), n)
            grid[loc[1]][loc[0]] = n
            ok_total = 0
            for g in p.get('groups', []):
                if g not in groups:
                    errs.append('%s unknown group %r' % (tag, g)); continue
                ok = [o for o in groups[g] if fits((ops.get(o) or {}).get('position'), k)]
                bad = [o for o in groups[g] if o in ops and not fits(ops[o]['position'], k)]
                ok_total += len(ok)
                if bad and not ok:
                    errs.append('%s group %s has no op that fits a %s tile' % (tag, g, k))
                elif bad and len(bad) * 4 > len(bad) + len(ok):  # >25% misfit; tokens like Mon3tr are noise
                    warns.append('%s group %s: %d/%d ops do not fit %s tile (e.g. %s)' %
                                 (tag, g, len(bad), len(bad) + len(ok), k, ','.join(bad[:3])))
            if ok_total == 0:
                errs.append('%s no operator of any group fits the tile' % tag)
            if roster:
                pick = None
                for g in p.get('groups', []):
                    for o in groups.get(g, []):
                        if o in roster and o in ops and fits(ops[o]['position'], k):
                            pick = o; break
                    if pick:
                        break
                if pick:
                    rid = ops[pick]['rangeId'][-1]
                    cov = []
                    for off in ranges.get(rid, [[0, 0]]):
                        dx, dy = rotate(off, d)
                        x, y = loc[0] + dx, loc[1] + dy
                        if 0 <= x < W and 0 <= y < H:
                            cov.append([x, y])
                    print('   %-22s -> %s range %s covers %s' % (tag, pick, rid, sorted(cov, key=lambda c: (c[1], c[0]))))
                else:
                    print('   %-22s -> (no roster op)' % tag)
        if show_map:
            sym = lambda t: ('^' if kind(t) in ('RANGED', 'ANY') else '#') if t['heightType'] == 1 else (
                'B' if t['tileKey'] == 'tile_end' else 'R' if 'start' in t['tileKey'] else '.' if kind(t) else '-')
            print('     ' + ''.join('%3d' % x for x in range(W)))
            for y in range(H):
                print('  %2d ' % y + ''.join(('%3d' % grid[y][x]) if grid[y][x] else '  ' + sym(T['tiles'][y][x]) for x in range(W)))
        for e in errs:
            print('  ERROR', e)
        for w in warns:
            print('  WARN ', w)
        for s in infos:
            print('  info ', s)
        if not errs:
            print('  OK (%d plan entries)' % len(a.get('deploy_plan', [])))
        n_err += len(errs)
    print('\nTOTAL errors:', n_err)
    return 1 if n_err else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

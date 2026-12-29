"""Blind replay of hidden-node estimates against later sightings. No emulator access.

Supply a directory of session logs and an installed BlackFlow/map_templates.json.
The first complete, unblocked entrance frame is frozen before any future label
is read. Treat later on-screen labels as OCR references, not human ground truth.
No player data is written or printed.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blackflow/pilot_live"))
from bfpilot import parse, types as T, node_forecast as model

K = T.NodeKind
IGNORE = {K.PLAYER, K.EMPTY, K.CLEARING, K.UNSEEN, K.UNREAD, K.EXIT_UNSEEN, K.BOSS_UNSEEN}


def layouts(path):
    def xy(cell):
        r,c = cell
        return c,r
    for t in json.loads(path.read_text("utf-8-sig"))["templates"]:
        if t["floor"] not in range(1,6):
            continue
        edges = {T.sorted_edge(xy(a),xy(b)) for a,b in t["edges"]}
        cells = {n for edge in edges for n in edge}
        yield t["id"], (t["floor"], xy(t["start"]), {xy(x) for x in t["terminals"]}, cells, edges)


def read_frame(path, templates):
    raw = path.read_text("utf-8-sig", errors="replace").split("## exec")[0]
    page = parse.classify(parse.parse_see(raw))
    v = page.payload
    if (not isinstance(v, T.MapView) or not v.grid or v.template not in templates
            or v.template_fit != "吻合" or v.panel_covers_map or v.zoom_incomplete
            or v.marker_missing or not v.player_xy):
        return None
    floor, start, terminals, cells, edges = templates[v.template]
    if v.template_start and start != v.template_start:
        return None
    rel = {c:T.node_kind(label) for c,label in v.grid.cells.items() if label not in ("·","")}
    # Old logs predate explicit template_me. Only accept a complete, unique
    # translation of all cells AND edges, not a guess from current position.
    if not rel or rel.get((0,0)) != K.PLAYER:
        return None
    if v.template_me:
        player = tuple(v.template_me)
    elif len(rel) == len(cells):
        player = tuple(a-b for a,b in zip(min(cells),min(rel)))
    else:
        return None

    def absolute(c):
        return c[0]+player[0], c[1]+player[1]
    if (player == start and v.zoomed) or (not v.separate_blocks and any(absolute(c) not in cells for c in rel)):
        return None
    labels = {absolute(c):k for c,k in rel.items() if absolute(c) in cells}
    observed = {T.sorted_edge(absolute(a),absolute(b)) for a,b in v.grid.edges
                if absolute(a) in cells or absolute(b) in cells}
    expected = {edge for edge in edges if set(edge) <= labels.keys()}
    if observed != expected or player not in labels or not observed:
        return None
    if not v.template_me and set(labels) != cells:
        return None
    residents=set()
    for n in v.nodes:
        c=absolute(n.rel)
        if n.source != "view" or c not in labels:
            continue
        if n.badge=="兽头":
            residents.add(c)
        if n.kind != labels[c] and labels[c] != K.PLAYER:
            return None
    return v.template, player, labels, residents


def opening(template, t, labels, residents):
    floor, start, terminals, cells, edges = t
    if (labels.keys() != cells or labels.get(start) != K.PLAYER or
            set(labels.values()) & {K.UNSEEN,K.UNREAD,K.EXIT_UNSEEN,K.BOSS_UNSEEN}):
        return None
    nodes=[dict(cell=list(c),kind=k.value,visited=c==start,badge="兽头" if c in residents else None)
           for c,k in sorted(labels.items())]
    return dict(floor=floor,template=template,template_fit="吻合",player=list(start),
                coverage=dict(complete=True,topology_verified=True),
                anchor=dict(method="template",confidence=1),edges=sorted(edges),nodes=nodes,
                residents=sorted(residents), visited_order=[], exits=sorted(terminals))


def trials(paths, templates, stats):
    active, seen = None, set()
    for path in paths:
        stats["raw"]+=1
        frame=read_frame(path,templates)
        if not frame:
            continue
        stats["aligned"]+=1
        template,player,labels,residents=frame
        t=templates[template]
        session=path.parent.parent
        if session.name == "pilot":
            session = session.parent
        if active and (active["template"] != template or active["session"] != session):
            yield active
            active=None
        if player == t[1]:
            board = opening(template,t,labels,residents)
            if not board:
                continue
            sig = (template,tuple(sorted(labels.items())),tuple(sorted(residents)))
            # Repeated reads, camera jitter and a return to the origin do
            # not provide independent labels. Never join different sessions.
            if active or sig in seen:
                continue
            seen.add(sig)
            before=time.perf_counter()
            # Score with the entrance information only. No later positions,
            # manual overrides, future inventory, or ending are used here.
            pred=model.forecast(board,start=t[1],terminals=t[2],limits={})
            elapsed=(time.perf_counter()-before)*1000
            if pred.get("status")!="estimate":
                stats["skipped"]+=1
                continue
            active=dict(template=template,session=session,floor=t[0],time=elapsed,
                        predictions={tuple(row["cell"]):row for row in pred["cells"]},
                        labels=labels, future=defaultdict(set))
        elif active:
            for c,k in labels.items():
                if c in active["predictions"] and k not in IGNORE and k not in model.HIDDEN:
                    active["future"][c].add(k.value)
    if active:
        yield active


def evaluate(paths,templates):
    report=Counter()
    stats=defaultdict(Counter)
    timing=[]
    for game in trials(paths,templates,report):
        report["entrances"]+=1
        timing.append(game["time"])
        for cell,row in game["predictions"].items():
            report["hidden"]+=1
            actual=game["future"][cell]
            if len(actual)!=1:
                report["conflict" if actual else "unseen"]+=1
                continue
            truth=next(iter(actual))
            ranked=list(row.get("weights",{}))
            if "hint" in row:
                ranked=[row["hint"]]
            cls=game["labels"][cell]
            ominous=cls==K.UNKNOWN_OMINOUS
            if not ranked:
                report["abstained"]+=1
            # Same structural hints in both arms. No joint or count information in baseline.
            d = row.get("d")
            local = {k:h[d] for k,h in model.OBSERVED[game["floor"]].items()
                     if d and d<len(h) and h[d] and (k in model.FIGHTS)==ominous}
            base = ranked if "hint" in row else sorted(local,key=local.get,reverse=True)
            for group in ("total", "hint" if "hint" in row else cls.value, "F"+str(game["floor"])):
                stats[group].update(n=1,top1=int(truth in ranked[:1]),top3=int(truth in ranked[:3]),
                                    included=int(truth in ranked),baseline1=int(truth in base[:1]),
                                    baseline3=int(truth in base[:3]))
    if not stats:
        raise ValueError("no unambiguous reveals in fully aligned sessions")
    return {"samples":report,"results":dict(stats),"median_ms":round(statistics.median(timing),3),
            "p95_ms":round(sorted(timing)[int(.95*len(timing))],3)}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--templates",type=Path,required=True)
    parser.add_argument("--sessions",type=Path,required=True)
    args=parser.parse_args()
    files=sorted(f for f in args.sessions.glob("**/raw/*_map.txt") if f.stem.split("_")[0].isdigit())
    print(json.dumps(evaluate(files,dict(layouts(args.templates))),ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()

"""Keep all route IDs selectable without repeating the same legs hundreds of times."""
import json

BATCH = 160
VERBOSE = 12


def _present(data):
    """Use the reviewed triggers on each leg, without changing any candidate or its execution ID."""
    if not data.get("comparison", {}).get("routes"):
        return data
    rows = {r["id"]:r for r in data["comparison"]["routes"]}
    choices = []
    for plan in data["choices"]:
        legs = []
        for leg, step in zip(plan["legs"], rows[plan["id"]]["steps"], strict=True):
            if leg.get("passives") != step.get("passives"):
                leg = dict(leg)
                leg.pop("passives", None)
                if step.get("passives"):
                    leg["passives"] = step["passives"]
            legs.append(leg)
        choices.append(dict(plan, legs=legs))
    return dict(data, choices=choices)


def _compact(packet):
    lookup, segments, choices = {}, {}, []
    comparison = dict(packet["comparison"])
    fields = ("effective_stops", "battles", "events", "hidden", "empty", "revisits", "shop_returns",
              "residents", "expelled", "utopia_hits", "seed_shop")
    routes = comparison.pop("routes")
    warnings = {}
    for plan, row in zip(packet["choices"],routes,strict=True):
        via = []
        for leg,step in zip(plan["legs"],row["steps"],strict=True):
            segment = dict(leg)
            segment.pop("value", None)  # the total estimate is on the plan
            if step.get("checks"):
                segment["checks"] = step["checks"]
            signature = json.dumps(segment, ensure_ascii=False, sort_keys=True)
            key = lookup.setdefault(signature, len(lookup)+1)
            segments[str(key)] = segment
            via.append(key)
        summary = dict(id=plan["id"],via=via,end=plan["end"],ap_left=row["ap_left"],
                       score=plan["estimated_score"],stats=[row[k] for k in fields])
        if row["uses"]:
            summary["uses"] = row["uses"]
        if row["risks"]:
            summary["warnings"] = [warnings.setdefault(t,len(warnings)+1) for t in row["risks"]]
        if row["growth"]:
            summary["growth"] = row["growth"]
        if row.get("economy"):
            summary["economy"] = row["economy"]
        choices.append(summary)
    comparison.update(segments=segments,stats_fields=fields,warnings={i:t for t,i in warnings.items()},
                      note="via 按顺序引用 segments 的路段编号，stats 按 stats_fields 排列。"
                           "本路线剩余次数为 parts.charges 减 uses。事件和隐藏格只计机会。")
    return dict(packet,choices=choices,comparison=comparison)


def _route_key(row):
    return [row["end"], row["ap_left"], [
        [leg["mode"], list(leg["dst"]), leg["purpose"], leg["ap"], leg["path"]]
        for leg in row["legs"]]]


def context_key(data):
    """Ignore observation time and the open movement menu, never a resource or a resident."""
    import hashlib
    m, s = data["map"], data["state"]
    keys = ("run_id", "floor", "player", "template", "ap", "edges", "residents", "settlements",
            "utopia", "doors", "visited_order", "exits", "hunt_review")
    board = {key:m.get(key) for key in keys}
    board["nodes"] = [{k:n.get(k) for k in ("cell","kind","label","badge","visited","forbidden",
                        "impassable","shop","detail","utopia","gated","preferred_after")} for n in m["nodes"]]
    inventory = {key:[{k:v for k,v in item.items() if k not in ("seen_step","stale","references")}
                      for item in s.get(key,[])] for key in ("squad","parts","relics")}
    hud = {k:v for k,v in data["screen"]["hud"].items()
           if k not in ("move_mode","loaded_uses","loaded_effect","hint")}
    snapshot = [board,inventory,hud,data["mission"]["goal"]]
    return hashlib.sha256(json.dumps(snapshot,sort_keys=True,ensure_ascii=False).encode()).hexdigest()


def navigate(data, decide, prior=None):
    """Choose a route prefix by prefix. No intermediate selection acts on the device."""
    from .route_review import branch_coverage

    data = _present(data)
    choices = data["choices"]
    reviews = {r["id"]: r for r in data["comparison"]["routes"]}
    base = {k:v for k,v in data["comparison"].items() if k not in ("routes","baseline")}
    if prior and prior.get("state") == context_key(data):
        match = next((c for c in choices if _route_key(c) == prior.get("path")), None)
        if match:
            packet = dict(data, choices=[match,dict(id="A1",kind="replan",target="all",label="重新比较所有路线")],
                          comparison=dict(base,routes=[reviews[match["id"]]]),
                          route_review="上次选定路线仍在最新候选中。复核整条路线，或重新比较。")
            reply = decide(packet)
            if reply["choice"] != "A1":
                return reply
    depth, parents, returned = 0, [], set()

    def ask(packet):
        # One explicit rewind per identical branch prevents a back/select loop. This
        # sentinel is consumed here and can never be returned as an executable route.
        key = tuple(row["id"] for row in choices)
        ballot = packet.get("ballot") or {}
        restart = ballot.get("final") and ballot.get("stage", 1) > 1
        if (not parents and not restart) or key in returned:
            return decide(packet)
        label = "返回上一级路线比较" if parents else "重新比较全部路线分组"
        back = dict(id="A0", kind="route_back", label=label + "，不移动", target="parent" if parents else "all")
        reply = decide(dict(packet, choices=[*packet["choices"], back]))
        if reply["choice"] == "A0":
            returned.add(key)
        return reply

    while True:
        groups = {}
        if len(choices) > BATCH and any(depth < len(x["legs"]) for x in choices):
            for row in choices:
                leg = row["legs"][depth] if depth < len(row["legs"]) else None
                key = (leg["mode"],tuple(leg["dst"]),leg["purpose"]) if leg else ("end",row["end"])
                groups.setdefault(key,[]).append(row)
        if not groups or len(groups)>BATCH:
            filtered = dict(data,choices=choices,comparison=dict(base,routes=[reviews[x["id"]] for x in choices]))
            reply = _choose(filtered, ask)
            if reply["choice"] != "A0":
                return reply
            choices, depth = parents.pop() if parents else (data["choices"], 0)
            continue
        if len(groups)>1:
            options = []
            for i, rows in enumerate(groups.values(),1):
                path = rows[0]["legs"]
                leg = path[depth] if depth < len(path) else None
                name = (f"{leg['mode']} → {leg['label']} {leg['dst']}" if leg else rows[0]["end"])
                stats = [reviews[row["id"]] for row in rows]
                ranges = {}
                for field in ("ap_left","effective_stops","battles","events","hidden","residents",
                              "empty","revisits","shop_returns","utopia_hits","expelled"):
                    vals = [r[field] for r in stats if r.get(field) is not None]
                    if vals:
                        ranges[field] = [min(vals),max(vals)]
                if all((r.get("growth") or {}).get("complete") for r in stats):
                    for field in ("policy_toll","spent","appraisal_gain","cash_after"):
                        vals = [r["growth"].get(field) for r in stats]
                        if None not in vals:
                            ranges[field] = [min(vals),max(vals)]
                for group in ("direct", "conditional"):
                    facts = [r.get("economy", {}).get(group, {}) for r in stats]
                    for field in sorted({k for fact in facts for k in fact}):
                        vals = [fact.get(field, 0) for fact in facts]
                        ranges[f"{group}.{field}"] = [min(vals), max(vals)]
                options.append(dict(id=f"A{i}",kind="route_branch",target=name,label=name,
                    prefix=[{k:v for k,v in g.items() if k!="value"} for g in path[:depth+1]],
                    coverage=branch_coverage(rows,depth+1,reviews),
                    count=len(rows),ends=sorted({x["end"] for x in rows}),ranges=ranges))
            packet = dict(data,choices=options,comparison=dict(base,note=(
                          "coverage.later 按结尾列出前缀之后可能访问的格子，对照 floor_index 和地图查节点。"
                          "uses 是整条路线用量区间，passives 为可能触发的零件。各格和各项范围不保证同时达到。"
                          "examples 按实有路线列举可同时触发的效果。fires 每行依次为步号、移动方式、落点和触发零件。"
                          "每条示例单独结算。路线编号用于对照，本轮请选择分支编号。")),
                          task="选择路线分支，尚不移动",ballot=dict(stage=depth+1,group=1,groups=1,final=False,
                          branch=True,total=len(choices)))
            reply = ask(packet)
            if reply["choice"]=="STOP":
                return reply
            if reply["choice"]=="A0":
                choices, depth = parents.pop()
                continue
            parents.append((choices, depth))
            choices = next(rows for item,rows in zip(options,groups.values()) if item["id"]==reply["choice"])
        depth += 1


def choose(data, decide):
    """Each ballot uses the same observation. Only the final winner is executed."""
    return _choose(_present(data), decide)


def _choose(data, decide):
    choices = data["choices"]
    if len(choices)<=VERBOSE:
        return decide(data)
    reviews = {r["id"]:r for r in data["comparison"]["routes"]}
    stage = 1
    while True:
        winners = []
        total = (len(choices)+BATCH-1)//BATCH
        for start in range(0,len(choices),BATCH):
            group = choices[start:start+BATCH]
            if len(group)==1:
                winners.append(group[0])
                continue
            rows = [reviews[c["id"]] for c in group]
            comparison = dict(data["comparison"],routes=rows)
            if len(group)<=VERBOSE:
                from .route_review import compare
                comparison = compare(data["map"],group,data["state"])
                # Group-local deltas need fresh routes, but a missed goal or a
                # passive on a different branch still belongs to this floor.
                for field in ("floor_index", "parts", "no_candidate_stop"):
                    if field in data["comparison"]:
                        comparison[field] = data["comparison"][field]
            packet = dict(data,choices=group,comparison=comparison,
                          ballot=dict(stage=stage,group=start//BATCH+1,groups=total,final=total==1))
            reply = decide(_compact(packet) if len(group)>VERBOSE else packet)
            if reply["choice"] in ("STOP", "A0") or total==1:
                return reply
            winners.append(next(c for c in group if c["id"]==reply["choice"]))
        choices = winners
        stage += 1

"""Compare replayed routes. Do not change the planner's score, order or legality checks."""
from collections import Counter, defaultdict
from . import route_goods
from .types import NodeKind as K, KIND_INFO, MOVE_ITEMS, cell_key, item_can_target, node_kind


def _cells(values):
    return {tuple(c) for c in values or ()}


def _team(inventory):
    run = inventory.get("run", {})
    conflicts = run.get("conflicts", {})
    life = None if run.get("life_stale") or "life" in conflicts else run.get("life")
    shield = None if "shield" in conflicts else run.get("shield")
    six = [op for op in inventory.get("squad", []) if op.get("rarity") == 6 and
           op.get("available") and not op.get("away")]
    return dict(life=life, shield=shield,
                available_six=[o["name"] for o in six if not o.get("one_battle")],
                one_battle_six=[o["name"] for o in six if o.get("one_battle")])


def _battle_risks(team, number):
    notes = []
    if not team["available_six"]:
        if not team["one_battle_six"] or number > 1:
            notes.append("没有已确认可出战的六星，优先比较绕行或移动件路线。")
        else:
            notes.append("六星只够出战一次，下一战前重查阵容。")
    if team["life"] is None:
        notes.append("生命读数缺失或过期，先核对血量。")
    elif team["life"] <= 2:
        notes.append("当前生命不超过 2，进战前核对护盾和关卡。")
    return notes


def _growth(legs):
    rows = [leg["growth"] for leg in legs if leg.get("growth")]
    if not rows:
        return None
    # One ledger entry per leg. A walk through several cells is still one move.
    return dict(complete=len(rows) == len(legs), cash_before=rows[0].get("cash_before"),
                spent=sum(x["spent"] for x in rows),
                policy_toll=sum(x["policy_toll"] for x in rows),
                appraisal_gain=sum(x["appraisal_gain"] for x in rows),
                cash_after=rows[-1].get("cash_after"))


_UNKNOWN = frozenset((K.UNSEEN, K.UNREAD, K.BOSS_UNSEEN, K.EXIT_UNSEEN, K.UNKNOWN_OMINOUS, K.UNKNOWN_SECRET))
_SHOPS = (K.STRANGE_SHOP, K.SECRET_SHOP)


def _economy(board, inventory, legs, steps, landings, growth, triggers, goods=None):
    """Project the effects in rc_scrap, independently of macroplan's scoring hints."""
    parts = [p for p in inventory.get("parts", []) if p.get("uses_left") != 0]
    stock = Counter(p["name"] for p in parts)
    # All growth for the full route is already in direct. At the first
    # shop only include the portion up to and including the arrival.
    first_quote = (goods or {}).get("quoted")
    if (any(stock[n] for n in ("旅行绒","浪花","雾滚草","霜晶树","恋家果"))
            or (stock["生逝"] and not (growth or {}).get("complete"))):
        first_quote = None
    remaining_growth = (growth or {}).get("appraisal_gain", 0)
    fights = 0
    direct, conditional = Counter(), Counter()
    used_once = set()
    # A sale must reach 50 on a single natural. Keep individual starting
    # prices and add only the growth earned before the relevant shop.
    kannote = sum(p["name"] == "白模坎诺特" and not p.get("stale") for p in parts)
    sale_items = [(p["name"], p["value"]) for p in parts
                  if (p.get("category") or p.get("observed_category")) in ("自然物", "natural")
                  and type(p.get("value")) is int and p["value"] >= 0 and not p.get("stale")] if kannote else []
    gain_each = Counter()
    pond = board.get("utopia") or {}
    targets = _cells(pond.get("affected_nodes"))
    if growth and growth["complete"]:
        direct["appraisal"] += growth["appraisal_gain"]
        direct["ingots"] -= growth["spent"] + growth["policy_toll"]
    for item in parts:
        if item["name"] == "恋家果":
            # Do not assume a minimum appraisal once the observed value would be exhausted.
            change = 2 * len(legs)
            if isinstance(item.get("value"), (int, float)) and item["value"] >= change and not item.get("stale"):
                direct["appraisal"] -= change
            else:
                conditional["nominal_decay"] -= change
    for leg, step, (kind, battle, fresh, resident, passage_count) in zip(legs, steps, landings, strict=True):
        dst = tuple(leg["dst"])
        mode = leg["mode"]
        spec = MOVE_ITEMS.get(mode)
        known = kind not in _UNKNOWN
        visit = fresh and known and not resident and leg["purpose"] == "visit"
        event = visit and KIND_INFO[kind].group == "EVENTS"
        # A merchant can reopen even after its original event was resolved.
        # Returning by item can activate a dog bought there (BV1nHYc6XEFF P2).
        shop = (not resident and leg["purpose"] == "visit" and
                (kind in _SHOPS or (visit and kind == K.ENCOUNTER and spec and spec.converts == "BATTLE_SHOP")))
        notes = []
        if passage_count and stock["血橙"]:
            gain = 2 * passage_count * stock["血橙"]
            direct["appraisal"] += gain
            notes.append(f"密道两端触发血橙，估价+{gain}，卖出前不计入余额")
            if kind == K.PASSAGE:
                event = False  # the destination is already included in the pair
        if event:
            direct["appraisal"] += 2 * stock["血橙"] + (10 * stock["无缘果"] if shop else 0)
            if (kind == K.LOSS_GAIN and pond.get("active") and not pond.get("cleared")
                    and pond.get("kind") == "换心联结" and pond.get("ingots_per_loss_gain") == 5
                    and dst in targets):
                conditional["completion_ingots"] += 5
                notes.append("换心联结完成失与得后+5锭，未预支")
        if battle and known:
            conditional["battle_appraisal"] += 2 * stock["血蕈"] + 6 * stock["恋心草"]
            conditional["perfect_appraisal"] += 4 * stock["霜晶树"]
            if stock["恋心草"]:
                notes.append("恋心草会增加漏怪损失")
        if spec and spec.pattern != "random" and item_can_target(spec, kind):
            direct["hope"] += spec.hope_bonus
            direct["ingots"] += spec.ingot_bonus
            # Count inventory copies, never repeated planner hints. White birds
            # fire together on the first eligible fight (BV1AfKw6AEft).
            fired = []
            for name, applies, once in (
                ("涂装佩洛", visit and kind == K.WISH, False),
                ("涂装阿戈尔", visit and kind == K.LOSS_GAIN, False),
                ("涂装黎博利", battle and known, False),
                ("涂装坎诺特", visit and kind == K.SAFE_CORNER, False),
                ("白模狗", event or shop, True), ("白模鸟", battle and known, True),
                ("白模鱼", True, True), ("洛伦茨之眼", fresh and kind == K.LOOKOUT, True),
            ):
                if not applies or not stock[name] or name in used_once:
                    continue
                fired.append(name)
                triggers[name].add(dst)
                if once:
                    used_once.add(name)
            if fired:
                step["passives"] = fired
            relics = sum(stock[n] * each for n, each in (("涂装佩洛", 1), ("涂装阿戈尔", 2), ("白模狗", 1))
                         if n in fired)
            if relics:
                direct["relics"] += relics
                notes.append(f"加工品落点额外随机藏品+{relics}")
            if "涂装坎诺特" in fired:
                direct["parts"] += 1
                conditional["part_appraisal"] += 4 * stock["板藤"] + stock["多生苔藓"]
                if sale_items:
                    gain_each["板藤"] += 4
                    gain_each["多生苔藓"] += 1
            if "白模鱼" in fired:
                direct["shield"] += 3
            paint = stock["涂装黎博利"] if "涂装黎博利" in fired else 0
            birds = stock["白模鸟"] if "白模鸟" in fired else 0
            if paint or birds:
                direct["speed_battles"] += 1
            if paint:
                notes.append(f"涂装黎博利本战攻速+{35 * paint}")
            if birds:
                conditional["battle_relics"] += birds
                notes.append(f"白模鸟本战攻速+{50 * birds}，战后随机藏品+{birds}")
            if max(paint, birds) > 1:
                speed = 35 * paint + 50 * birds
                direct["peak_battle_speed_bonus"] = max(direct["peak_battle_speed_bonus"], speed)
                if paint and birds:
                    notes.append(f"本战合计攻速+{speed}")
        if sale_items:
            gain_each["恋家果"] -= 2
            gain_each["血橙"] += 2 * (passage_count + int(event))
            if event and shop:
                gain_each["无缘果"] += 10
            if battle and known:
                gain_each["血蕈"] += 2
                gain_each["恋心草"] += 6
                gain_each["霜晶树"] += 4
            if stock["生逝"] and (leg.get("growth") or {}).get("spent") == stock["生逝"]:
                # Partial funding cannot tell us which copy gained appraisal.
                gain_each["生逝"] += 3
            if shop:
                # 浪花 can fall below the threshold on the way to the shop.
                eligible = next(((n, v + gain_each[n]) for n, v in sale_items
                                 if n != "浪花" and v + gain_each[n] >= 50), None)
                if eligible:
                    name, value = eligible
                    extra = 2 * kannote
                    conditional["sale_relics"] = extra
                    need = "此前须全完美作战，" if name == "霜晶树" and gain_each[name] else ""
                    if name in ("板藤", "多生苔藓") and gain_each[name]:
                        need = "此前须实际收下加工品，"
                    notes.append(f"白模坎诺特：{need}{name}单件预计{value}，核实卖价≥50并卖出才得珍贵藏品+{extra}，仅一次")
                    sale_items = []
        if first_quote is not None:
            remaining_growth -= (leg.get("growth") or {}).get("appraisal_gain", 0)
            fights += int(bool(battle))
            if not known or (spec and spec.pattern == "random") or (shop and not fresh):
                first_quote = None
            elif shop:
                # Only currently owned naturals. Don't add a ticket, a drop,
                # or a second shop's blood-orange bonus to today's price.
                price = first_quote + direct["appraisal"] + conditional["battle_appraisal"] - remaining_growth
                notes.append(f"首店前打{fights}战，若保留原有自然物，到店预计估价{price}锭。未计招募、收件及交易，先复核报价。")
                first_quote = None
        route_goods.landing(notes, kind, stock, visit, shop, shop and kind == K.ENCOUNTER,
                            passage_count, event)
        if notes:
            step.setdefault("checks", []).extend(notes)
    if (growth or stock["生逝"]) and not (growth and growth["complete"]):
        direct["gross_move_ingots"] = direct.pop("ingots", 0)
    # Never turn a random change, an unknown distance formula or a hypothetical drop into money.
    result = {}
    for key, amounts in (("direct", direct), ("conditional", conditional)):
        nonzero = {k: v for k, v in amounts.items() if v}
        if nonzero:
            result[key] = nonzero
    return result


def _review(board, nodes, plan, team, inventory, triggers, goods=None):
    legs = plan["legs"]
    seen = {c for c, n in nodes.items() if n.get("visited") or n.get("traversed_cells")
            or (n.get("shop") or {}).get("visits") or (n.get("shop") or {}).get("done")}
    seen.update(_cells(board.get("visited_order")))
    if board.get("player") is not None:
        seen.add(tuple(board["player"]))
    residents = _cells(board.get("residents"))
    residents.update(c for c, n in nodes.items() if n.get("badge") == "兽头")
    utopia = board.get("utopia") or {}
    active = not utopia.get("cleared") and utopia.get("active", True)
    affected = _cells(utopia.get("range_cells"))
    sources = _cells(utopia.get("source_cells"))
    affected.update(c for c, n in nodes.items() if n.get("utopia") == "范围内")
    sources.update(c for c, n in nodes.items() if n.get("utopia") == "理想源")
    stats = Counter()
    uses = Counter()
    stops = {}
    steps, risks, landings = [], [], []
    hidden = set()
    resolved = set(seen)
    doors = {frozenset(_cells(pair)) for pair in board.get("doors") or () if len(pair) == 2}
    dispatch_seen = False
    ap = board.get("ap")
    for i, leg in enumerate(legs, 1):
        dst, mode = tuple(leg["dst"]), leg["mode"]
        purpose = leg["purpose"]
        node = nodes.get(dst, {})
        label = node.get("label") or leg.get("label") or node.get("kind") or "？"
        kind = node_kind(node.get("kind") or label)
        flags = []
        if ap is not None:
            ap -= leg["ap"]
        if mode != "walk":
            uses[mode] += 1
        path = [tuple(c) for c in leg.get("path", [])] if mode == "walk" else []
        if not path or path[-1] != dst:
            path.append(dst)
        repeat = dst in resolved
        prior = _cells(node.get("preferred_after"))
        if prior and not prior.intersection(seen) and purpose == "visit":
            flags.append("攻略建议先走其中一处 " + "、".join(str(x) for x in sorted(prior)) + "，比较改序收益")
        passage_count = 0
        previous_passage = None
        for cell in path:
            n = nodes.get(cell, {})
            k = node_kind(n.get("kind") or n.get("label") or (label if cell == dst else "？"))
            if doors and mode == "walk" and k == K.PASSAGE and cell not in seen and cell not in residents:
                if previous_passage is not None and frozenset((previous_passage, cell)) in doors:
                    passage_count += 2
                    resolved.update((previous_passage, cell))
                    previous_passage = None
                else:
                    previous_passage = cell
            else:
                previous_passage = None
            if k in (K.EMPTY, K.CLEARING):
                stats["empty"] += 1
                flags.append("途经空地")
            if cell in seen:
                stats["revisits"] += 1
                flags.append("重复经过")
                if (cell == dst and repeat and purpose == "visit" and (k in _SHOPS or "shop" in n)):
                    stats["shop_returns"] += 1
                    flags.append("回店，核对是否有新货或交易需求")
            if active and cell in affected:
                stats["utopia_hits"] += 1
                flags.append("途经实托邦影响区" + ("（范围推算）" if utopia.get("range_derived") else ""))
            if k in _UNKNOWN and cell not in hidden:
                hidden.add(cell)
                stats["hidden"] += 1
                flags.append("类型或内容未揭示")
            seen.add(cell)
        if active and dst in sources and purpose == "visit":
            if utopia.get("source_why") or utopia.get("outline_conflict"):
                flags.append("理想源位置待核对，后续保留影响区提醒")
            else:
                flags.append("后续按成功清除理想源推演，结算后复核")
                active = False
        resident = dst in residents and purpose in ("visit", "exit")
        if resident:
            residents.remove(dst)
            stats["residents"] += 1
            flags.append("有流窜居民，移动前重查位置")
        expelled = _cells(node.get("visit_expels")) & residents if purpose == "visit" else set()
        if expelled:
            stats["expelled"] += len(expelled)
            residents -= expelled
            flags.append(f"预计驱逐尚未处理的居民 {len(expelled)} 个")
        battle = resident or (not repeat and purpose in ("visit", "exit") and KIND_INFO[kind].group == "BATTLES")
        opportunity = purpose == "visit" and not repeat and KIND_INFO[kind].content and kind != K.PASSAGE
        landings.append((kind, battle, not repeat, resident, passage_count))
        if purpose in ("visit", "exit"):
            resolved.add(dst)
        if battle:
            stats["battles"] += 1
            if dispatch_seen:
                flags.append("先行一步后需重查可出战六星，不预设派遣人选")
            flags.extend(_battle_risks(team, stats["battles"]))
            if kind == K.SETTLEMENT and (node.get("detail") or {}).get("name") == "败叶":
                flags.append("败叶需先布置阻挡，进战前核对剩余生命、机械师或支援防暴桩，后段留人守上路。")
            if not (node.get("detail") or {}).get("name"):
                flags.append("关卡名未确认")
        elif opportunity:
            stats["events"] += 1
            if kind == K.FORWARD_STEP:
                dispatch_seen = True
                if len(team["available_six"]) == 1:
                    flags.append("只有一名常驻六星，先看后续战斗再决定是否派出")
        if opportunity or resident:
            stops[dst] = label
        step = dict(step=i, ap_left=ap, label=label, mode=mode)
        if leg.get("opens_content") and opportunity:
            step["opens_content"] = True
            flags.append("抵达会触发事件，结算后重算")
        if flags:
            step["checks"] = list(dict.fromkeys(flags))
        steps.append(step)
    left = plan.get("ap_left", ap)
    if plan["end"] == "hunt":
        risks.append("按追猎收尾，未直接走出口。")
    elif plan["end"] == "black_pond":
        if left == 0:
            risks.append("黑潭行动力用完后返回主图，重新核对主图行动力。")
    elif plan["end"] != "exit" or plan.get("exit") is None:
        risks.append("未确认能走到出口。")
    if ap is not None and left != ap:
        risks.append("逐步行动力和路线结余不一致。")
    if left is not None and (plan["end"] != "black_pond" or left < 0):
        if left < (board.get("movement") or {}).get("reserve_ap", 0):
            risks.append("低于预留行动力。")
        elif left == 0:
            risks.append("没有多余行动力绕路。")
    if stats["utopia_hits"] and utopia.get("walk_shield"):
        risks.append("影响区可能扣护盾，按实托邦面板核对。")
    if stats["shop_returns"]:
        risks.append("需要回店，先确认额外收益是否值得绕路。")
    if stats["battles"]:
        risks.extend(_battle_risks(team, stats["battles"]))
    result = dict(id=plan["id"], steps=steps, end=plan["end"], exit=plan.get("exit"), ap_left=left,
                  uses=dict(uses), growth=_growth(legs), risks=risks,
                  **{k: stats[k] for k in ("battles", "events", "hidden", "empty", "revisits",
                                          "shop_returns", "residents", "expelled", "utopia_hits")})
    economy = _economy(board, inventory, legs, steps, landings, result["growth"], triggers, goods)
    if not (result["growth"] or {}).get("complete") and any(
            p["name"] == "生逝" for p in inventory.get("parts", [])):
        risks.append("生逝扣款记录不全，移动收入不能当作现金净增。")
    if economy:
        result["economy"] = economy
    return result, stops


def _dominates(a, b):
    # Only compare the same ordered stops and exit, with identical economic assumptions.
    if (a["end"] != "exit" or a["exit"] is None or a["exit"] != b["exit"] or b["end"] != "exit"
            or a["growth"] != b["growth"] or a.get("economy") != b.get("economy") or a["uses"] or b["uses"]
            or (a["growth"] and not a["growth"]["complete"])
            or a["residents"] or b["residents"] or a["expelled"] or b["expelled"]
            or a["ap_left"] is None or b["ap_left"] is None
            or a["hidden"] or b["hidden"] or a["risks"] or a["utopia_hits"] or b["utopia_hits"]):
        return False
    costs = ("empty", "revisits", "shop_returns", "expelled")
    return a["ap_left"] > b["ap_left"] and all(a[k] <= b[k] for k in costs)


def _parts(board, inventory):
    """Inventory rows stay per copy. Expenditure by name matches the execution ledger."""
    parts = {}
    for i, item in enumerate(inventory.get("parts", []), 1):
        name = item["name"]
        row = parts.setdefault(name, dict(copies=[], charges=0, budget=0))
        row["copies"].append(i)
        uses = item.get("uses_left")
        if uses is None or row["charges"] is None:
            row["charges"] = None
        else:
            row["charges"] += uses
    for row in parts.values():
        copies = [inventory["parts"][i-1] for i in row["copies"]]
        for field in ("effect", "carry", "ap_cost"):
            # Keep differing readings on the original copies. A per-name
            # summary must not silently pick one of two conflicting effects.
            value = copies[0].get(field)
            if value is not None and all(p.get(field) == value for p in copies):
                row[field] = value
        refs = {ref for p in copies for ref in (p.get("references") or [])}
        if refs:
            row["references"] = sorted(refs)
    for field, key in (("movement","budget"), ("exit_movement","exit_budget")):
        if field not in board:
            continue
        for row in parts.values():
            row[key] = 0
        for item in board[field].get("items",[]):
            row = parts.get(item["name"])
            if row:
                cap = item.get("max_spend")
                row[key] += min(item["uses_left"],cap) if cap is not None else item["uses_left"]
    for name, limit in board.get("partial_movers", {}).items():
        if name in parts:
            row = parts[name]
            row["verified_charges"] = limit
            for key in ("budget", "exit_budget"):
                if key in row:
                    row[key] = min(row[key], limit)
    return parts


def _gaps(board, cell, node, first, missing, exit_forbidden):
    """Report observed constraints, never infer a reason for beam pruning."""
    notes = []
    if cell in missing:
        notes.append("首步进战前需核对关卡名")
    excluded = board.get("excluded_movers", ())
    blocked = sorted({mode for mode, *_ in first if mode in excluded})
    if blocked:
        notes.append("同名零件次数不明，已排除" + "、".join(blocked))
    if first:
        notes.append("有单步方案，当前候选未给出从这里开始的完整路线")
        return notes
    if node.get("forbidden"):
        notes.append("主搜索禁入")
    if cell in exit_forbidden:
        notes.append("普通出口搜索禁入")
    if node.get("impassable"):
        notes.append("不能步行穿过")
    if node.get("item_only_into"):
        notes.append("只能用零件进入")
    if node.get("no_item_into"):
        notes.append("不能用零件进入")
    if node.get("last_only"):
        notes.append("只能在追猎前用最后一点进入")
    walk = node.get("walk") or {}
    if walk.get("enough") is False:
        notes.append("当前步行需要的行动力不足")
    if not notes:
        notes.append("未列为首步，需核对先后条件、预算及搜索剪枝")
    return notes


def _floor_index(board, nodes, choices, parts, triggers):
    """Join actual first transitions to the complete routes before splitting ballots."""
    first = defaultdict(dict)
    goals, transits = defaultdict(set), set()
    # The hunt and ordinary-exit searches can have different item caps and
    # blocked cells. Do not assume that a provisional first leg has an exit.
    for key in ("movement", "exit_movement"):
        for leg in (board.get(key) or {}).get("first_legs", []):
            if all(k in leg for k in ("mode", "ap", "purpose")):
                first[tuple(leg["dst"])].setdefault((leg["mode"], leg["ap"], leg["purpose"]), set())
    for plan in choices:
        for i, leg in enumerate(plan["legs"]):
            dst = tuple(leg["dst"])
            if i == 0:
                first[dst].setdefault((leg["mode"], leg["ap"], leg["purpose"]), set()).add(plan["end"])
            if leg["purpose"] in ("visit", "exit"):
                goals[dst].add(plan["end"])
            else:
                transits.add(dst)
            if leg["mode"] == "walk":
                transits.update(tuple(c) for c in leg.get("path", []) if tuple(c) != dst)
    for name, cells in triggers.items():
        if name in parts:
            parts[name]["triggers_at"] = [cell_key(c) for c in sorted(cells)]
    missing = _cells((board.get("coverage") or {}).get("missing_details"))
    exit_forbidden = _cells((board.get("exit_movement") or {}).get("forbidden"))
    player = tuple(board.get("player") or ())
    cells = {}
    for c, node in nodes.items():
        label = node.get("label") or node.get("kind") or "？"
        row = dict(label=label, ends=sorted(goals[c]))
        if first[c]:
            row["first"] = [[*k, sorted(ends)] for k, ends in first[c].items()]
        if c in transits and not goals[c]:
            row["transit_only"] = True
        shop = node.get("shop") or {}
        if c == player:
            row["current"] = True
        elif node.get("visited") or shop.get("visits") or shop.get("done"):
            row["visited"] = True
        elif (not any(first[c].values()) and
              (node_kind(node.get("kind") or label) not in (K.EMPTY, K.CLEARING, K.PLAYER)
               or node.get("badge") or node.get("utopia") == "理想源")):
            row["gaps"] = _gaps(board, c, node, first[c], missing, exit_forbidden)
        cells[cell_key(c)] = row
    return dict(cells=cells, first_fields=["mode", "net_ap_cost", "purpose", "ends"],
                scope="分支选择前的全部候选。键为列,行。ends 只统计访问或出口，first 为首步及可接的结尾。"
                      "空列表表示本次没搜到，不代表绝对不可达。负消耗含预计返还，进点前仍需核对费用。")


def branch_coverage(rows, prefix_length, reviews=None):
    """Suffix targets by ending and whole-route item costs, not a union path."""
    visits, passives, spending = defaultdict(set), set(), []
    # Describe interactions on a *single* path. A union of individually
    # reachable cells can suggest two triggers that compete for the last mover.
    examples = {}
    for row in rows:
        counts = Counter()
        review = (reviews or {}).get(row.get("id")) or {}
        actual = review.get("steps") or []
        activations = []
        for i, leg in enumerate(row["legs"]):
            step = actual[i] if i < len(actual) else {}
            if i >= prefix_length and (leg["purpose"] in ("visit", "exit") or step.get("opens_content")):
                visits[row["end"]].add(tuple(leg["dst"]))
            if leg["mode"] != "walk":
                counts[leg["mode"]] += 1
            fired = (step if actual else leg).get("passives", [])
            passives.update(fired)
            if fired:
                activations.append([i+1, leg["mode"], leg["dst"], list(fired)])
        spending.append(counts)
        if activations:
            # One example per effect and ending, preferring more simultaneous
            # benefits and fewer detours. These representatives do not prune routes.
            hits = Counter(name for _, _, _, names in activations for name in names)
            for name, n in hits.items():
                key = (row["end"], name)
                order = (n, len(hits), sum(hits.values()), review.get("effective_stops") or 0,
                         -(review.get("revisits") or 0), -(review.get("empty") or 0),
                         row.get("ap_left") or 0, -sum(counts.values()))
                if key not in examples or order > examples[key][0]:
                    examples[key] = (order, row, activations, dict(counts), review.get("economy"))
    result = dict(later={k: [cell_key(c) for c in sorted(v)] for k,v in visits.items()})
    modes = sorted({name for counts in spending for name in counts})
    if modes:
        result["uses"] = {}
        for name in modes:
            ns = [counts[name] for counts in spending]
            result["uses"][name] = [min(ns), max(ns)]
    if passives:
        result["passives"] = sorted(passives)
    if examples:
        paths = {}
        for _, row, activations, costs, economy in examples.values():
            if row.get("id") is None or row["id"] in paths:
                continue
            path = dict(end=row["end"], fires=activations, uses=costs, ap_left=row.get("ap_left"))
            if economy:
                path.update(economy=economy)
            paths[row["id"]] = path
        if paths:
            result["examples"] = paths
    return result


def _physical_stops(nodes, plan):
    """A zero planner score doesn't make an unvisited event passable (live F3, step 1022)."""
    legs = []
    for leg in plan["legs"]:
        node = nodes.get(tuple(leg["dst"]), {})
        if (leg["purpose"] == "reposition" and node.get("passable") is False
                and node.get("visited") is False and not node.get("badge")):
            kind = node_kind(node.get("kind") or node.get("label") or "？")
            if kind not in _UNKNOWN and kind != K.PASSAGE and KIND_INFO[kind].group == "EVENTS" and KIND_INFO[kind].content:
                leg = dict(leg, purpose="visit", opens_content=True)
        legs.append(leg)
    return dict(plan,legs=legs)


def compare(board, choices, inventory):
    """Pure data for the agent. Each step number refers to the corresponding candidate leg."""
    nodes = {tuple(n["cell"]): n for n in board.get("nodes", [])}
    choices = [_physical_stops(nodes, choice) for choice in choices]
    team = _team(inventory)
    triggers = defaultdict(set)
    goods = route_goods.overview(inventory)
    reviewed = [_review(board, nodes, plan, team, inventory, triggers, goods) for plan in choices]
    baseline = reviewed[0][0] if reviewed else {}
    union = {cell: label for _, stops in reviewed for cell, label in stops.items()}
    parts = _parts(board, inventory)
    same_order = defaultdict(list)
    for row, stops in reviewed:
        # _dominates never compares routes that spend a movement item.
        # A single sequence of stops can have hundreds of such variants.
        if not row["uses"]:
            same_order[tuple(stops)].append(row)
    for row, stops in reviewed:
        row["charges_left"] = {name: part["charges"] - row["uses"].get(name, 0)
                               for name,part in parts.items() if part["charges"] is not None}
        row["effective_stops"] = len(stops)
        row["seed_shop"] = bool("种子" in parts and any(
            node_kind(nodes[c]["kind"]) == K.SECRET_SHOP for c in stops if c in nodes))
        row["missed"] = [dict(cell=list(cell), label=label) for cell, label in union.items()
                         if cell not in stops]
        row["vs_baseline"] = {k: row[k]-baseline[k] for k in (
            "battles", "events", "ap_left", "empty", "revisits", "shop_returns", "utopia_hits")
            if row[k] is not None and baseline[k] is not None and row[k] != baseline[k]}
        if row["growth"] and baseline["growth"] and row["growth"]["complete"] and baseline["growth"]["complete"]:
            for k in ("spent", "policy_toll", "appraisal_gain", "cash_after"):
                a, b = row["growth"][k], baseline["growth"][k]
                if a is not None and b is not None and a != b:
                    row["vs_baseline"][k] = a - b
        row["dominated_by"] = [] if row["uses"] else [
            other["id"] for other in same_order[tuple(stops)] if _dominates(other, row)]
    covered = {tuple(leg["dst"]) for plan in choices for leg in plan["legs"]}
    report = dict(baseline=baseline.get("id"), team=team, routes=[row for row, _ in reviewed],
                floor_index=_floor_index(board, nodes, choices, parts, triggers),
                parts=parts, no_candidate_stop=[list(c) for c in nodes if c not in covered],
                note="按首条路线列差值。事件只算机会，未揭示的内容不推测掉落。错过的点只比较其他候选，"
                     "不保证能顺路追加。支配关系仅提示同序同出口下更省行动力的方案，不淘汰候选。")
    if goods:
        report["goods"] = goods
    if any(row.get("economy") for row, _ in reviewed):
        report["economy_scope"] = ("按已记录零件保留到触发时推演，旧读数须复查。direct 为移动及落点净变化，"
            "已含 growth 扣款与估价，估价不能当现金。speed_battles 为受益场数，攻速只限当场。"
            "conditional 分别要求完成事件、战斗、完美作战或实际获得零件，不能提前消费。"
            "阿戈尔、佩洛、黎博利和白模鸟、狗按实物件数算。白模鸟和狗各在首次符合条件时消耗同类全部。"
            "sale_relics 需单件自然物估价达到50并实际出售，全路线只算一次。没有核实的奖励和随机估价不计。")
        if "恋家果" in parts:
            report["economy_scope"] += "恋家果估价不足或未核实时，nominal_decay 仅按每次移动减2列示。"
        flags = inventory.get("flags") or {}
        if (flags.get("inv_unsure") or flags.get("parts_partial")
                or inventory.get("counts", {}).get("parts", {}).get("gap")
                or any(p.get("stale") for p in inventory.get("parts", []))):
            report["economy_check"] = "零件记录可能过期或不完整，所有依赖库存的增量均需复核。"
    return report

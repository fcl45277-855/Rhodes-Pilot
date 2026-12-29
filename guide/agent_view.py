"""Present observations and executable IDs without the rules engine's answer."""
from copy import deepcopy
from pathlib import Path


PROMPT = """
保住目标结局后优先最大化终局藏品数量，招募只顺路。不要为招人绕路、刷商店、卖增值零件或牺牲拿藏机会。遇到券时才比较干员。开局后术师券首选莫菲丝，没有明确留希望指令时，不为尚未出现的近卫券跳过她。重装保留机械师开局和进阶，补位优先零希望古米。普通招募跳过星熊、斩业星熊，给其他强六星留希望。冻河三层起优先考虑。五星医疗先诺威尔，再乌啾。塔露拉默认第三层起可招，无需精二主力。玩家指定开局或本局提前放行时按最新指示。
黑潭紧急「贫瘠行军」必须核实当前至少80藏才考虑。文明开化按路线逐步算净增藏品，交换一换一不算增量。比较得偿、清源、白模和涂装能实际触发几次。进店刷新前对比现货、刷新后购买力和后续战斗掉券机会。高风险作战前比较先去商店把现有锭换成战力的路线。
买新典训先核对 mission.team.training_targets。一般给本职业可进阶六星或指定特殊五星，只有卡达时不买断杖-新典训，不能单为加一藏花钱。任何体系、任何楼层都要看 mission.team.medical_training。诺威尔可进阶时，商店和奖励中的医者-新典训优先于一般通用藏品。先核对价格与必要开销，拿到后优先给她，即使另有六星医疗。若她应在候选中却没读到，先复核。已精二、外出、仅应急雇佣或没有可生效对象时，按实际可用人选重新评估。
自主选路时，按攻略从整层节点和连线独立推演到目标结局的可行走法，逐件核对零件、次数和联动，比较步数、收益、战力和风险。把隐藏奖励与确定收益分开，留足保底资源。空地要说明通过它比其他走法多拿什么。只提交第一步，变化后重算。
若有 map.forecast，d 是从出生点算的生成距离，扣步只按实际连线和移动件。weights 只作候选间的相对比较。把猜中、猜错、沿途揭开后转向三种情况分开比较，检查猜错后还能去哪些有效节点、能否出层。多格争同一名额时不能重复计收益。reveal_on_completion 仅表示完成落点后的潜在视野，合并时去重，刷新洞、传送和居民会改变结果。新图才可更新预测，旧图不能确认落点。
三至五层先读 map.forecast.probes。按 actions 对照合法首步、剩余行动和零件消耗。landing 是要亲自踩的未知格，reveal 是可能顺带看清的其他格。逐格查 cells 的候选，比较探路后能否转向，至少给出一个备选和代价。揭示不是取得奖励，小八界随机落地不能指定目标。
若有 yellow_search，比较每一方案揭开多少不同的黄店候选、若没有店时还能去哪些有效节点。if_one_each 是旧版假设，不能缩小实际可选动作。商店用 mission.trade 的 single_buy 分开比较现金、必要预留和计划预留，卖三只看同一店格。未到账的估价增长或奖励不计现金。
若有 part_context，按每份库存的余次，对比买入、出售、交换和保留后的可达节点与联动。only_mode 仅指同一跳的独有方式，extra_if_acquired 是新增的几何落点。对照本轮 choices、状态和费用。if_revealed 需揭示后复核，旧图不得当成当前可点的路线。
规划前通读 map 的节点、连线、居民及实托邦范围。逐件核对 state.parts，结合藏品比较步行、跳格和跨区保留的收益。若提供 comparison，再看 comparison.goods 和各段触发条件，比较先招人、拿零件再进店，或先卖再打的差别。估价不当现金，未发生的招募和掉落只作条件推演。能留另一件进首领时也要考虑现在花掉背包能多拿什么。用 comparison.floor_index 核对漏看的点。分支 coverage 是多条候选的并集，逐段核对最终路线的行动力、零件次数、扣款、被动收益和出口，不能拼接互斥收益。地图、装备或资源变化后重算。
按攻略选预期净收益最高的完整路线。比较有竞争力的替代路线，解释多得什么、要多花什么。把确定收益与随机机会分开，别把估价当成可立即使用的锭。关卡资料只辅助判断通关风险。
本轮由你作决定。编号只用来执行，不能据此推断推荐顺序。对照实测队伍、装备、目标和攻略，说明你选它的关键原因。只有一个动作时也要独立核对，条件不符就选 STOP。
同一页可能同时有购买、出售、换页、培育、刷新、离开等动作。看清 kind、target、terms 和当前余额再选。点选和确认分两步，改选会替换之前的目标。重复名称按本页顺序区分。确认前核对上一轮选中的对象和本轮显示的代价，缺少关键证据就暂停。
追猎和正常出口同时可选时，先比较同一移动件能否直接出层。两边都会得到的希望、消耗和保留的零件不能算作某一方的优势。区分确定收益、隐藏节点和概率效果，算入下一层行动力、手打风险、漏怪代价和结局需要。在 why 写出另一条路线的编号和选择的依据。上一轮只是提名时，本轮重新判断。
"""


def _guide(data, filename, starts):
    """Add the exact local excerpts to this turn. Keep existing citation IDs."""
    path = Path(__file__).resolve().parents[1] / "knowledge" / filename
    if not path.is_file():
        return
    for line, text in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if text.startswith(starts) and not any(text in ref.get("excerpt", "") for ref in data["evidence"]):
            data["evidence"].append(dict(id=len(data["evidence"])+1, path="knowledge/"+filename,
                title=path.stem, kind="攻略", section="追猎与出层", first=line, last=line, excerpt=text))


def _exit_comparison(data, rows):
    run = (data.get("state") or {}).get("run") or {}
    floor = run.get("floor") or (data.get("map") or {}).get("floor")
    by_end = {end:[c["id"] for c in rows if c.get("end")==end] for end in ("exit","hunt")}
    if not by_end["hunt"]:
        return
    pairs = {}
    segments = (data.get("comparison") or {}).get("segments", {})
    for choice in rows:
        steps = choice.get("legs") or [segments.get(str(i), {}) for i in choice.get("via", [])]
        if len(steps)!=1 or choice.get("end") not in by_end:
            continue
        leg = steps[0]
        mode = leg.get("mode")
        if not mode or not leg.get("src") or leg.get("ap") is None:
            continue
        key = (tuple(leg["src"]), mode, leg["ap"])
        group = pairs.setdefault(key, dict(mode=mode, ap=leg["ap"], exit=[], hunt=[]))
        group[choice["end"]].append(choice["id"])
    parts = (data.get("state") or {}).get("parts", [])
    common = [row for row in pairs.values() if row["exit"] and row["hunt"]]
    for row in common:
        row["effect"] = next((x.get("effect") for x in parts if x.get("name")==row["mode"]), None)
    data["exit_comparison"] = dict(**by_end, same_move=common, floor=floor,
        squad_effect=run.get("squad_effect"), scope="仅比较本轮可选路线。未列出口不代表地图没有出口。")
    if floor in (1,2,4):
        _guide(data, "integrated/01_总纲与运营.md", ("- **代价**（非首领层）", "- **代价**（非 boss 层）", "- **每层追猎最低阵容**"))
    if floor==2 and "文明开化" in (data.get("goals",{}).get("squad") or ""):
        _guide(data, "文明开化_分阶段运营_金乌为主.md", "- **追猎**：伯爵 9:30")


def forecast_probes(packet):
    """Join current legal first steps to the read-only forecast, once per landing."""
    board = packet.get("map") or {}
    overlay = board.get("forecast") or {}
    coverage = board.get("coverage") or {}
    if (packet.get("map_source") != "current" or board.get("planning") != "agent"
            or board.get("floor") not in (3, 4, 5) or board.get("issues")
            or not coverage.get("complete") or not coverage.get("topology_verified")
            or not packet.get("run_id") or packet["run_id"] != board.get("run_id")
            or packet.get("step") is None or packet["step"] != board.get("step")
            or overlay.get("status") != "estimate"):
        return []
    hidden = {tuple(n["cell"]) for n in board["nodes"]
              if not n.get("visited") and n["kind"] in ("未知的诡秘", "未知的凶戾")}
    hidden.intersection_update(tuple(r["cell"]) for r in overlay.get("cells", []))
    sight = {tuple(v["cell"]): v for v in overlay.get("reveal_on_completion", [])}
    probes = {}
    for choice in packet["choices"]:
        terms = choice.get("terms") or {}
        if (choice.get("kind") != "select_node" or terms.get("exit")
                or terms.get("mode") == "小八界" or not terms.get("dst")):
            continue
        dst = tuple(terms["dst"])
        view = sight.get(dst, {})
        revealed = set()
        if (terms.get("ap_left") or 0) > 0:
            revealed = {tuple(c) for field in ("adjacent", "via_empty", "lookout")
                        for c in view.get(field, [])} & (hidden - {dst})
        if dst not in hidden and not revealed:
            continue
        # When no AP remains, do not promise a second move on this map.
        key = (dst, tuple(sorted(revealed)))
        row = probes.setdefault(key, dict(dst=list(dst), actions=[], landing=dst in hidden,
                                          reveal=[list(c) for c in key[1]]))
        row["actions"].append(choice["id"])
    return list(probes.values())


def prepare(packet):
    """Never mutate planner data or change any ID, price, charge, or item appraisal."""
    data = deepcopy(packet)
    # A direct turn supplies the graph, legal first steps and distances.
    # Do not also send the recognizer's single arbitrary arrow path in a tie.
    if (data.get("map") or {}).get("planning") == "agent":
        if data["map"].get("forecast"):
            data["map"]["forecast"].pop("probes", None)
        if probes := forecast_probes(data):
            data["map"]["forecast"]["probes"] = probes
        screen = data.get("screen") or {}
        for exit_info in screen.get("exits") or ():
            if isinstance(exit_info, dict):
                exit_info.pop("route", None)
    rows = data["choices"]
    if not any("legs" in r or "via" in r or "target" in r for r in rows):
        return data
    data["authority"] = dict(decider="agent", options=len(rows), can_stop=True,
                             choice_type="compare" if len(rows)>1 else "verify_only")
    for row in rows:
        for key in ("score","estimated_score","reason","notes"):
            row.pop(key,None)
        for leg in row.get("legs",[]):
            leg.pop("value",None)
    board = data.get("map") or {}
    mission = (data.get("mission") or {}).get("map") or {}
    for obj in [*board.get("nodes",[]), *mission.get("opportunities",[])]:
        obj.pop("value",None)
    for kind in ("movement","exit_movement"):
        movement = board.get(kind) or {}
        for leg in movement.get("first_legs",[]):
            leg.pop("value",None)
        for target in movement.get("goals",[]):
            (target.get("goal") or {}).pop("value",None)
    comparison = data.get("comparison") or {}
    comparison.pop("baseline",None)
    if "routes" in comparison:
        comparison["note"] = "比较实际路径、可见收益和风险。未知节点的内容尚未揭示。"
        for route in comparison["routes"]:
            route.pop("vs_baseline",None)
    for leg in comparison.get("segments",{}).values():
        leg.pop("value",None)
    _exit_comparison(data, rows)
    return data

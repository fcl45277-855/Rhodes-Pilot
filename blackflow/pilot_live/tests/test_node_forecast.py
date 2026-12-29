"""All forecasts must be read-only. The execution graph pays for every edge."""
from copy import deepcopy
from itertools import product
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from bfpilot import types as T, route, parse, state, engine, map_context, node_forecast as nf
from bfpilot.policy_nodes import JW_F2_SECRET_COUNTS, JW_F2_SECRET_DISTANCE

K = T.NodeKind
START = (0,3)
ENDS = {(2,0),(4,2)}


def fixture():
    # Only the links needed to reproduce the five generation distances
    # in 金乌's example. Coordinates are y-down, not row-column pairs.
    paths = [
        [(0,3),(0,2),(0,1),(0,0),(1,0),(2,0),(3,0),(3,1),(3,2),(4,2)],
        [(0,3),(1,3),(2,3),(3,3),(3,2)],
    ]
    edges = {T.sorted_edge(a,b) for path in paths for a,b in zip(path,path[1:])}
    cells = {c for pair in edges for c in pair}
    labels = {c: K.EMPTY.value for c in cells}
    labels.update({c:K.DEAD_END.value for c in ENDS})
    labels.update({c:K.UNKNOWN_SECRET.value for c in JW_F2_SECRET_DISTANCE})
    labels[START] = K.PLAYER.value
    return dict(floor=2,template="floor-2-01",template_fit="吻合",player=list(START),
                coverage=dict(complete=True,topology_verified=True),issues=[],
                anchor=dict(method="template",confidence=1),edges=sorted(edges),
                nodes=[dict(cell=list(c),kind=labels[c],visited=False) for c in sorted(labels)],
                doors=[[[0,3],[3,0]]],residents=[],visited_order=[],exits=sorted(ENDS))


def get(board, c):
    return next(n for n in board["nodes"] if tuple(n["cell"]) == c)


def estimate(b, **kwargs):
    return nf.forecast(b,start=START,terminals=ENDS,limits={},**kwargs)


def by_cell(result):
    return {tuple(r["cell"]):r for r in result["cells"]}


class DistanceEvidence(TestCase):
    def test_tables_and_five_cells(self):
        self.assertEqual(sum(nf.MAPS.values()),20530)
        for key, hist in JW_F2_SECRET_COUNTS.items():
            label = next(k.value for k,v in T.KIND_INFO.items() if v.policy_key==key)
            self.assertEqual((nf.OBSERVED[2][label]+(0,)*6)[2:6],hist)
        self.assertEqual(nf.OBSERVED[2]["安全的角落"][4],467)
        self.assertEqual(sum(nf.OBSERVED[2]["安全的角落"]),1462)
        board = fixture()
        old = deepcopy(board)
        result = estimate(board)
        self.assertEqual(board,old)
        self.assertEqual({c:r["d"] for c,r in by_cell(result).items()},JW_F2_SECRET_DISTANCE)
        self.assertEqual(result,json.loads(json.dumps(result,allow_nan=False)))
        graph = {tuple(n["cell"]):set() for n in board["nodes"]}
        for a,b in board["edges"]:
            graph[a].add(b)
            graph[b].add(a)
        saved = deepcopy(graph)
        self.assertEqual(nf.generation_steps(graph,START,ENDS)[(3,0)],5)
        self.assertEqual(graph,saved)
        self.assertEqual(nf.distances(graph,START)[(3,0)],6)
        self.assertNotIn("先行一步",by_cell(result)[(3,0)]["weights"])
        self.assertIn("先行一步",by_cell(result)[(0,1)]["weights"])

    def test_training_frequency_is_not_the_posterior(self):
        rows = by_cell(estimate(fixture()))
        self.assertNotAlmostEqual(rows[1,0]["weights"]["安全的角落"],467/1462,places=2)
        self.assertLessEqual(sum(r["weights"].get("秘境行商",0) for r in rows.values()),1.003)
        self.assertTrue(all(abs(sum(r["weights"].values())-1)<.003 for r in rows.values()))

    def test_origin_is_fixed_after_player_moves(self):
        board=fixture()
        get(board,START)["kind"]="○"
        get(board,(0,2))["kind"]="★我"
        board["player"]=[0,2]
        board["visited_order"]=[[0,2]]
        self.assertEqual(by_cell(estimate(board))[3,0]["d"],5)
        self.assertEqual(nf.forecast(board,start=None,terminals=ENDS,limits={})["status"],"unknown")

    def test_unresolved_maps_do_not_gain_predictions(self):
        for mod in (dict(issues=["尚未核对"]),dict(coverage={"complete":False}),
                    dict(template_fit="基本吻合"),dict(anchor={"method":"start","confidence":.9}),
                    dict(floor=7),dict(edges=[])):
            self.assertEqual(estimate(dict(fixture(),**mod))["status"],"unknown")
        board=fixture()
        board["islands"]=[[[8,1]]]
        board["nodes"].append(dict(kind="未知的诡秘",cell=[8,1]))
        self.assertEqual(by_cell(estimate(board))[8,1]["unknown"],"独立区域")

    def test_plate_and_resident_trail_only_remove_eligible_nodes(self):
        board=fixture()
        rows=by_cell(estimate(board,trail={"0,1"}))
        self.assertNotIn("秘境行商",rows[0,1]["weights"])
        self.assertTrue(any("秘境行商" in r["weights"] for r in rows.values()))
        plate=estimate(board,shops_revealed=True)
        for r in plate["cells"]:
            self.assertTrue(set(r["weights"]).isdisjoint(nf.SHOPS))

    def test_revealed_and_spent_node_still_uses_quota(self):
        board=fixture()
        for mod in (dict(kind="秘境行商"),dict(kind="○",visited=True,visited_as="秘境行商"),
                    dict(kind="★我",visited=True,memory_label="秘境行商")):
            get(board,(1,3)).update(mod)
            result=estimate(board)
            self.assertEqual(result["remaining_limits"]["秘境行商"],0)
            for r in result["cells"]:
                self.assertNotIn("秘境行商",r["weights"])

    def test_opening_markers_do_not_move_with_player(self):
        board=fixture()
        get(board,(1,0))["kind"]="未知的凶戾"
        board["residents"]=[[0,0],[0,2],[2,3]]
        result = estimate(board)
        self.assertIn("opening_match",by_cell(result)[1,0])
        self.assertNotIn("“居民”据点",by_cell(estimate(board,difficulty=3))[1,0]["weights"])
        board["visited_order"]=[[0,2]]
        self.assertNotIn("opening_match",by_cell(estimate(board))[1,0])
        sites = result["opening_settlement_sites"]
        self.assertEqual(estimate(board,opening_sites=sites)["opening_settlement_sites"],sites)

    def test_ordinary_and_recollection_floor_four_stay_separate(self):
        b=fixture()
        b.update(floor=4,template="floor-4-test")
        ends = ENDS | {(1,3)}
        for r, expected in [(False,3859),(True,244)]:
            self.assertEqual(nf.forecast(b,start=START,terminals=ends,limits={},recalled=r)["maps"],expected)
        self.assertEqual(estimate(fixture(),recalled=True)["cohort"],2)

    def test_dp_matches_exhaustive_small_case(self):
        weights=[dict(a=3,b=2,c=4),dict(a=2,b=6,c=1),dict(a=2,b=3,c=3)]
        limits={"a":1,"b":2}
        rows, approx=nf._marginals(weights,limits)
        self.assertFalse(approx)
        masses=[dict.fromkeys(r,0) for r in weights]
        for choices in product(*weights):
            value=1
            left=limits.copy()
            for i,kind in enumerate(choices):
                value*=weights[i][kind]
                if kind in left:
                    value*=left[kind]/limits[kind]
                    left[kind]-=1
            for i,kind in enumerate(choices):
                masses[i][kind]+=value
        for r,m in zip(rows,masses):
            for k in r:
                self.assertAlmostEqual(r[k],m[k]/sum(m.values()))

    def test_conflicting_limits_do_not_create_certainty(self):
        self.assertIsNone(nf._marginals([{"x":1},{"x":1}],{"x":1})[0])
        oversized = {str(i):1 for i in range(20)}
        out, approx=nf._marginals([oversized]*3,oversized)
        self.assertTrue(approx)
        self.assertEqual(len(out),3)

    def test_scene_specific_structural_hints_have_no_weights(self):
        b=dict(fixture(),floor=7,template="黑潭三横道",utopia={"kind":"换心联结"})
        self.assertTrue(all("失与得" in c["possible"] and "weights" not in c
                            for c in nf.structural(b,"I")["cells"]))
        b["utopia"]["kind"]="全知者盲区"
        self.assertEqual(nf.structural(b,"I")["status"],"unknown")
        b["floor"]=6
        get(b,(2,0))["kind"]="险路恶敌"
        self.assertEqual(nf.structural(b,"IV")["status"],"unknown")
        self.assertIn("命运所指",by_cell(nf.structural(b,"III"))[3,0]["possible"])

    def test_read_entrance_only_on_exact_layout(self):
        raw=(Path(__file__).resolve().parents[3]/"examples/map1.txt").read_text("utf8")
        raw="\n".join(l+" | 我在版型里的格子: 行4 列3 | 版型起点: 行4 列1" if "整层地图(" in l else l
                      for l in raw.splitlines())
        board=lambda x: parse.classify(parse.parse_see(x)).payload
        self.assertEqual(board(raw).template_start,(1,4))
        self.assertIsNone(board(raw.replace("行4 列1","行5 列1")).template_start)
        self.assertIsNone(board(raw.replace(", 吻合:",", 基本吻合:")).template_start)

    def test_complete_context_preserves_original_costs_and_authority(self):
        b=fixture()
        rel=lambda c:(c[0]-START[0],c[1]-START[1])
        grid=T.GridMap(cells={rel(n["cell"]):n["kind"] for n in b["nodes"]},
                       edges={(rel(a),rel(z)) for a,z in b["edges"]})
        view=T.MapView(player_xy=(480,470),grid=grid,floor_grid=deepcopy(grid),
                       template_start=START,template_me=START,template=b["template"],
                       template_fit="吻合",floor_rows=4,floor_cols=5,floor_node_count=len(grid.cells),
                       exits=[T.ExitInfo(K.DEAD_END,rel(end)) for end in ENDS], offscreen_count=0)
        fm=T.FloorMemory(2,template=view.template,player_cell=START,start_cell=START)
        st=T.RunState(floor=2,ap=4,ap_seen_step=10,floors={"2":fm},difficulty=13)
        ctx=T.Ctx(st,T.PilotConfig(),engine.load_pd(),None,step=10,dry_run=True)
        graph=route.build_graph(view,fm,route.anchor_view(view,fm))
        original=deepcopy(graph)
        with patch.object(route,"plan",side_effect=AssertionError), \
             patch.object(route._Planner,"expand",side_effect=AssertionError):
            fresh=map_context.snapshot(graph,view,ctx,direct=True)
        self.assertEqual(fresh["issues"],[])
        self.assertEqual(by_cell(fresh["forecast"])[3,0]["d"],5)
        self.assertEqual(get(fresh,(3,0))["kind"],"未知的诡秘")
        self.assertNotIn("value",get(fresh,(3,0)))
        self.assertEqual(fresh["movement"]["first_legs"],[])
        self.assertEqual(graph,original)
        fm.start_cell=(2,3)
        self.assertEqual(map_context.snapshot(graph,view,ctx,direct=True)["forecast"]["status"],"unknown")

    def test_first_floor_layout_recognizes_hidden_green_and_exit(self):
        b=fixture()
        b.update(template="floor-1-single-exit",floor=1)
        # Separate, inexact data must never replace a real observation.
        cells=[(1,1),(1,0),(2,0),(3,0),(3,1),(4,1)]
        b["edges"]=list(zip(cells,cells[1:]))
        b["nodes"]=[dict(cell=list(c),kind=label) for c,label in zip(
            cells,["★我","作战","未知的诡秘","未知的诡秘","未知的诡秘","未知的诡秘"])]
        b["player"]=[1,1]
        run=lambda: by_cell(nf.forecast(b,start=(1,1),terminals={(4,1)},limits={}))
        rows=run()
        self.assertEqual(rows[3,1]["hint"],"诡意行商")
        self.assertEqual(rows[4,1]["hint"],"险路尽头")
        self.assertEqual(set(rows[2,0]["weights"]),{"不期而遇","得偿所愿"})
        get(b,(3,1))["kind"]="诡意行商"
        self.assertNotIn((3,1),run())

    def test_verification_cannot_turn_a_prediction_into_a_sighting(self):
        board=fixture()
        row=get(board,(1,0))
        row.update(kind="未知的凶戾")
        board["utopia"]=dict(kind="黑流地脉",active=True,source_cells=[[1,0]])
        self.assertEqual(by_cell(estimate(board))[1,0]["hint"],"紧急作战")
        board["utopia"]["kind"]="希望的沃土"
        self.assertNotIn("hint",by_cell(estimate(board))[1,0])
        self.assertEqual(row["kind"],"未知的凶戾")

    def test_visibility_counts_a_landing_only_once(self):
        b=fixture()
        get(b,(1,3))["kind"]="羽瞰点"
        wide=estimate(b,lookout_radius=3)
        sight=next(r for r in wide["reveal_on_completion"] if r["cell"]==[1,3])
        covered=[tuple(c) for k,v in sight.items() if k!="cell" for c in v]
        self.assertTrue(sight["lookout"])
        self.assertEqual(len(covered),len(set(covered)))
        get(b,(1,3))["badge"]="兽头"
        self.assertNotIn("lookout",next(r for r in estimate(b,lookout_radius=3)["reveal_on_completion"]
                                        if r["cell"]==[1,3]))

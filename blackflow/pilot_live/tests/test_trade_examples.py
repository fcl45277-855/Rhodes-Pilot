"""Coordinate-only, read-only regressions from 凉笙 BV1VA8a6xE93.
The speaker's 2026-08 examples are not default game settings.
"""
from copy import deepcopy
from unittest import TestCase

from bfpilot import node_forecast as nf, types as T


K = T.NodeKind
NODES = dict(P=K.PLAYER, B=K.BATTLE, D=K.DEAD_END, S=K.UNKNOWN_SECRET,
             U=K.UNKNOWN_OMINOUS, O=K.LOOKOUT, F=K.FORWARD_STEP, R=K.SETTLEMENT,
             A=K.LOSS_GAIN, W=K.WISH, E=K.EMPTY, H=K.SECRET_SHOP, G=K.STRANGE_SHOP)


def predict(template, rows, links, residents=()):
    nodes = [dict(cell=[x,y],kind=NODES[t].value) for y,line in enumerate(rows)
             for x,t in enumerate(line) if t != "."]
    start, = [tuple(n["cell"]) for n in nodes if n["kind"] == K.PLAYER]
    ends = {tuple(n["cell"]) for n in nodes if n["kind"] == K.DEAD_END}
    edges = [(tuple(map(int,s[:2])),tuple(map(int,s[2:]))) for s in links.split()]
    board = dict(floor=int(template.split("-")[1]), template=template, template_fit="吻合",
                 player=start, coverage=dict(complete=True,topology_verified=True),
                 anchor=dict(method="template",confidence=1), nodes=nodes,edges=edges,residents=residents)
    return board,dict(start=start,terminals=ends,limits={},difficulty=15,lookout_radius=3)


class CoverageCases(TestCase):
    def test_third_secret_is_an_option_not_a_promise(self):
        # 07:35-08:48. Green shops and terminals have already been separated.
        b,args = predict("floor-1-vertical-fork", [".GBSD","EEPUG","DSBS."],
                         "0111 0212 1011 1020 1112 2021 2122 2232 3031 3040 3132 3141")
        original = deepcopy(b)
        f = nf.forecast(b,**args)
        self.assertEqual(f["if_one_each"]["min_yellow_or_path"],1)
        self.assertEqual(f["yellow_search"]["cells"],[[1,2],[3,0]])
        self.assertEqual(b,original)
        # A wish and an encounter have appeared. The old one-each premise
        # would leave only path/shop. The new table still allows an event.
        for c,k in [([3,2],K.WISH),([3,0],K.ENCOUNTER)]:
            next(n for n in b["nodes"] if n["cell"] == c)["kind"] = k
        f = nf.forecast(b,**args)
        opt = f["if_one_each"]["narrowed"]
        self.assertEqual(opt,[{"cell":[1,2],"possible":sorted([K.SECRET_SHOP,K.PATH_EXIT])}])
        self.assertIn("不期而遇",next(r["weights"] for r in f["cells"] if r["cell"] == [1,2]))
        next(n for n in b["nodes"] if n["cell"] == [3,2])["kind"] = K.ENCOUNTER
        self.assertNotIn("if_one_each",nf.forecast(b,**args))

    def test_two_scouting_plans_deduplicate_overlapping_sight(self):
        # 17:57-20:28. Red, green and blue pairs. Three tiles in a
        # lookout radius must not be counted as three additional rewards.
        b,args = predict("floor-2-10",["USSBP","SRSSS",".AW.D",".ODE."],
            "0010 0111 1020 1112 1121 1213 1222 2021 2030 2122 2131 2223 2333 3031 3040 3141 4142",[(3,3)])
        info = nf.forecast(b,**args)["yellow_search"]
        all_cells = {tuple(c) for c in info["cells"]}
        self.assertEqual(len(all_cells),6)
        reveals = {tuple(x["cell"]):set(map(tuple,x["reveals"])) for x in info["on_completion"]}
        self.assertEqual(reveals[3,0],{(2,0),(3,1)})
        self.assertEqual(reveals[3,1],{(2,1),(4,1)})
        self.assertEqual(reveals[1,3],{(0,1),(1,0),(2,1)})
        self.assertEqual(all_cells - reveals[3,0] - reveals[3,1] - reveals[1,1],{(1,0)})
        self.assertEqual(all_cells - reveals[3,0] - reveals[1,3],{(4,1)})
        self.assertNotIn("yellow_search",nf.forecast(b,shops_revealed=True,**args))
        b["coverage"]["topology_verified"]=False
        self.assertNotIn("yellow_search",nf.forecast(b,**args))

    def test_initial_residents_exclude_the_far_site_only_at_spawn(self):
        # 26:04-26:53. The yellow merchant is visible from the outset.
        b,args = predict("floor-2-09",[".UEBP","SEEEF","SUBHO","DSSED"],
            "0102 0111 0203 1020 1112 1121 1222 1323 2030 2122 2131 2223 2232 3031 3040 3132 3141 3242 3343 4243",
            [(2,1),(3,1),(3,3)])
        overlay=nf.forecast(b,**args)
        self.assertEqual(overlay["opening_settlement_sites"],[[1,2]])
        self.assertNotIn("yellow_search",overlay)
        self.assertEqual(next(n["kind"] for n in b["nodes"] if n["cell"]==[1,2]),K.UNKNOWN_OMINOUS)
        b["player"]=(3,0)
        self.assertNotIn("opening_settlement_sites",nf.forecast(b,**args))

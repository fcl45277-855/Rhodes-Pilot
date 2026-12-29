"""Repeat the model's route comparison after loading a mover. No service or saved run."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from bfpilot import llm_decision as llm, route, types as T
from guide import decisions


class ReviewSearch(TestCase):
    def setUp(self):
        token = llm._last_search.set(None)
        self.addCleanup(llm._last_search.reset, token)
        start, end = (0, 0), (1, 1)
        cells = {start:T.NodeKind.PLAYER, end:T.NodeKind.DEAD_END,
                 (1,0):T.NodeKind.ENCOUNTER, (0,1):T.NodeKind.BATTLE}
        nodes = {c:T.GNode(c,k,k.value,xy=c) for c,k in cells.items()}
        adj = {a:{b for b in cells if abs(a[0]-b[0])+abs(a[1]-b[1]) == 1} for a in cells}
        self.g = T.FloorGraph(nodes,adj,start,T.Anchor(start))
        self.req = route.MapPlanRequest(ap=3,values={(1,0):10,(0,1):9},
                                        exits={end:T.ExitGoal(T.NodeKind.DEAD_END,50)})
        self.st = T.RunState(floor=4,ap=3,ingots=19,hope=11,run_id="offline")
        self.board = dict(floor=4,ap=3,player=start,nodes=[dict(cell=c,kind=k.value) for c,k in cells.items()],
                          issues=[],coverage=dict(missing_details=[],complete=True),residents=[],utopia={})
        self.inventory = dict(parts=[dict(name="血橙",value=16),dict(name="标准引擎",initial_uses=3,uses_left=2)],
                              relics=[],squad=[],counts=dict(parts=dict(gap=0),relics=dict(gap=0)))
        self.enterContext(patch.object(llm.map_context,"snapshot",side_effect=lambda *a: deepcopy(self.board)))
        self.enterContext(patch("bfpilot.inventory_context.build",side_effect=lambda *a: deepcopy(self.inventory)))
        self.enterContext(patch("bfpilot.mission.strategic_brief",return_value=dict(goal="I")))
        self.enterContext(patch("bfpilot.macroplan.carry_targets",return_value=[]))
        self.refs = self.enterContext(patch.object(llm,"references",return_value=("test",[])))
        self.compute = self.enterContext(patch.object(route,"plan",wraps=route.plan))
        self.options = self.enterContext(patch.object(llm,"candidates",wraps=llm.candidates))
        self.page = T.Page(T.PageKind.MAP,hud=T.Hud(floor=4,ap=3,move_mode="walk"),payload=T.MapView())

    def read(self, step, session="s"):
        ctx = T.Ctx(self.st,T.PilotConfig(),None,None,step=step)
        ctx.llm_session = {"id":session}
        planner = llm.review_planner(ctx,self.page,self.g,self.req)
        initial = planner(self.g,self.req)
        return ctx,initial

    def select(self,step):
        ctx,initial = self.read(step)
        result,gaps = llm.select_route(self.g,self.page.payload,ctx,self.req,initial,self.page)
        self.assertFalse(gaps)
        self.st.flags["llm_last_map"] = ctx.llm_map
        return result

    def test_mode_switch_still_asks_and_can_choose_a_different_path(self):
        menus = []
        def choose(packet, **kw):
            menus.append([row["id"] for row in packet["choices"]])
            return dict(choice=("R1","A1","R2")[len(menus)-1])
        with patch.object(decisions,"decide",side_effect=choose):
            first = self.select(1371)
            first.legs[0].path.clear()
            self.page.hud.move_mode = "item"
            self.g.nodes[(0,1)].xy = (101,122)
            other = self.select(1377)
        self.assertNotEqual(first.legs[0].dst,other.legs[0].dst)
        self.assertEqual(menus[1],["R1","A1"])
        self.assertEqual(menus[0],menus[2])
        self.assertEqual((self.compute.call_count,self.options.call_count,self.refs.call_count),(1,1,2))

    def test_reused_primary_also_needs_a_fresh_replay(self):
        with patch.object(decisions,"decide",return_value=dict(choice="R1")):
            self.select(1)
            with patch.object(route,"replay",return_value=None), self.assertRaisesRegex(ValueError,"无法复核"):
                self.select(2)

    def test_resources_graph_scope_and_policy_invalidate(self):
        self.read(1)
        edits = [lambda: self.inventory["parts"][0].update(value=18),
                 lambda: self.inventory["parts"][1].update(uses_left=1),
                 lambda: self.inventory["squad"].append(dict(name="塔露拉",promoted=True)),
                 lambda: self.inventory["relics"].append(dict(name="追忆")),
                 lambda: self.g.adj[(0,0)].remove((1,0)),
                 lambda: self.board.update(residents=[[0,1]]),
                 lambda: self.board.update(utopia=dict(kind="改良")),
                 lambda: self.req.values.update({(0,1):18}),
                 lambda: setattr(self.st,"ingots",13),
                 lambda: setattr(self.st,"target_ending","II"),
                 lambda: None]
        for step,edit in enumerate(edits,2):
            self.st.flags["llm_last_map"] = dict(run_id="offline",step=step-1,route_review={"state":"test"})
            edit()
            self.read(step,session="other" if step == len(edits)+1 else "s")
            self.assertEqual(self.compute.call_count,step)

    def test_bad_reads_request_a_rescan_without_ballots_or_guide(self):
        ctx,initial = self.read(1)
        for reason in ("零件箱","移动件剩余","收藏品总数","拓扑未核对"):
            with self.subTest(reason=reason):
                self.inventory["counts"]["parts"]["gap"] = int(reason=="零件箱")
                self.inventory["parts"][1]["uses_left"] = None if reason=="移动件剩余" else 2
                self.inventory["counts"]["relics"]["gap"] = int(reason=="收藏品总数")
                self.board["issues"] = [reason] if reason=="拓扑未核对" else []
                _,gaps = llm.select_route(self.g,self.page.payload,ctx,self.req,initial,self.page)
                self.assertIn(reason," ".join(gaps))
        self.refs.assert_not_called()
        self.options.assert_not_called()

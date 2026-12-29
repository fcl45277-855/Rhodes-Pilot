from copy import deepcopy
import unittest

from guide.agent_view import prepare


class AgentViewTests(unittest.TestCase):
    def test_live_probes_use_only_current_actions_and_distinct_unseen_cells(self):
        def move(i, mode, left):
            return dict(id=i, target="未知的诡秘", kind="select_node",
                        terms=dict(mode=mode,dst=[1,1],ap_left=left,exit=False))
        packet = dict(step=2,run_id="r",map_source="current",map=dict(
            planning="agent",floor=4,step=2,run_id="r",
            coverage=dict(complete=True,topology_verified=True),
            nodes=[dict(cell=[1,i],kind="未知的诡秘",visited=i==3) for i in range(4)],
            forecast=dict(status="estimate",cells=[dict(cell=[1,i]) for i in range(4)],
                          reveal_on_completion=[dict(cell=[1,1],adjacent=[[1,0],[1,1]],
                              via_empty=[[1,0],[1,3]],lookout=[[1,2]])])),
            choices=[move("A1","walk",1),move("A2","标准引擎",1),move("A3","小八界",1),move("A4","walk",0)])
        original = deepcopy(packet)
        data = prepare(packet)
        self.assertEqual(packet, original)
        self.assertEqual(data["choices"],original["choices"])
        self.assertEqual(data["map"]["forecast"]["probes"], [
            dict(dst=[1,1],actions=["A1","A2"],landing=True,reveal=[[1,0],[1,2]]),
            dict(dst=[1,1],actions=["A4"],landing=True,reveal=[])])
        for changes in (dict(step=3),dict(run_id="other"),dict(map_source="previous")):
            self.assertNotIn("probes",prepare(dict(data,**changes))["map"]["forecast"])
        for key,value in (("floor",7),("issues",["unknown"]),("coverage",{})):
            stale = deepcopy(data)
            stale["map"][key] = value
            self.assertNotIn("probes",prepare(stale)["map"]["forecast"])

    def test_same_item_can_reach_exit_and_event(self):
        effect = "装载后能够移动至任意非作战节点，且移动后希望+2"
        def option(i, end, dst, score):
            return dict(id=i,end=end,estimated_score=score,notes=["脚本推荐"],
                        legs=[dict(src=[4,0],dst=dst,ap=1,mode="老妈妈的融雪",value=score)])
        packet = dict(goals=dict(squad="文明开化分队",ending="I"),evidence=[dict(id=1,excerpt="来源")],
                      state=dict(run=dict(floor=2,squad_effect="追猎提高实托邦概率"),
                                 parts=[dict(name="老妈妈的融雪",effect=effect,value=1)]),
                      choices=[option("R1","hunt",[0,0],58.35),option("R7","exit",[1,0],42)],
                      comparison=dict(baseline="R1",routes=[dict(id="R7",vs_baseline={"ap":0})]))
        before = deepcopy(packet)
        data = prepare(packet)
        self.assertEqual(before,packet)
        self.assertEqual(data["state"]["parts"][0]["value"],1)
        self.assertNotIn("baseline",data["comparison"])
        self.assertNotIn("estimated_score",data["choices"][0])
        self.assertNotIn("value",data["choices"][1]["legs"][0])
        self.assertEqual(data["exit_comparison"]["same_move"],[dict(
            mode="老妈妈的融雪",effect=effect,ap=1,exit=["R7"],hunt=["R1"])])
        self.assertEqual(data["authority"]["choice_type"],"compare")
        self.assertEqual(data["evidence"][0],packet["evidence"][0])
        self.assertTrue(any("探测先锋" in r["excerpt"] for r in data["evidence"]))

    def test_ballot_and_single_confirmation(self):
        p=dict(choices=[dict(id="R10",score=33,via=[1],end="hunt")],evidence=[{}],
               comparison=dict(segments={"1":dict(mode="walk",src=[2,3],dst=[2,4],ap=1)}))
        data=prepare(p)
        self.assertEqual(data["choices"],[dict(id="R10",via=[1],end="hunt")])
        self.assertEqual(data["exit_comparison"]["same_move"],[])
        data=prepare(dict(choices=[dict(id="A1",target="白模鸟",cost={"ingots":4},reason="分 73")]))
        self.assertEqual(data["authority"]["choice_type"],"verify_only")
        self.assertTrue(data["authority"]["can_stop"])
        self.assertEqual(data["choices"],[dict(id="A1",target="白模鸟",cost={"ingots":4})])

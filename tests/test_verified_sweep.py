"""Map sweeps use only synthetic screens, no game or emulator."""
from copy import deepcopy
import sys
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from recognition.scripts import arkinfo
with patch.object(sys, "path", list(sys.path)), patch.dict(sys.modules, {"arkinfo": arkinfo}):
    from recognition.scripts import arkflow as flow


class Sweep(TestCase):
    def setUp(self):
        self.cells = {(i,j):"空节点" for i in (-1,0,1) for j in (-1,0,1)}
        self.cells.update({(0,0):"当前位置", (0,1):"作战", (1,0):"羽瞰点", (1,1):"险路尽头"})
        self.edges = {(a,b) for a in self.cells for b in self.cells
                      if (b[0]-a[0],b[1]-a[1]) in ((0,1),(1,0))}
        self.best = dict(sure=True, tn=set(self.cells), te=set(map(frozenset,self.edges)), main=self.cells,
                         island={}, tpl={"id":"floor-2-test"}, origin=(1,1))
        self.enterContext(patch.object(flow.arkinfo, "floor_best_of", return_value=self.best))

    def test_separate_dots_only_when_complete_early_floor_without_markers(self):
        dots = {(4, i) for i in (-1,0,1)}
        labels = self.cells | dict.fromkeys(dots,"空节点")
        self.best["island"] = {p:labels[p] for p in dots}
        f = lambda n=2,c=labels,e=self.edges,b={}: flow._early_map_spill(None,n,c,e,b)
        self.assertEqual(f(), dots)
        self.assertFalse(f(n=3))
        self.assertFalse(f(c=labels | {(4,0):"未知节点"}))
        self.assertFalse(f(c=labels | {(4,0):"命运所指"}))
        self.assertFalse(f(b={(4,0):{"兽头"}}))
        self.assertFalse(f(e=set(sorted(self.edges)[1:])))
        self.assertFalse(f(e=self.edges|{((1,1),(4,1))}))
        self.assertFalse(f(c={k:v for k,v in labels.items() if k!=(0,1)}))
        self.best["sure"] = False
        self.assertFalse(f())
        self.assertNotIn("熄日余径", arkinfo.island_note(self.best["island"], self.cells, 2))
        self.assertIn("熄日余径", arkinfo.island_note(self.best["island"], self.cells, 4))

    def sweep(self, *, fog=False, same=False, failure=False, change=False, floor=2):
        centre = [640,355]
        moves, calls, lines = [], [], []
        words = [dict(t="甜美的伤口", x=654, y=8, w=128, h=25)] if fog else []
        def pan(e, dx, dy):
            moves.append((dx,dy))
            if not same:
                centre[0] += dx
                centre[1] += dy
        def model(*args, **kwargs):
            nodes = [dict(ij=ij,label=lab,x=centre[0]+101*ij[0],y=centre[1]+101*ij[1],
                          badge="beast" if ij==(-1,0) and not (change and len(moves)==1) else None)
                     for ij,lab in self.cells.items()]
            return dict(nodes=nodes, edges=deepcopy(self.edges), zoom=1., here=tuple(centre))
        def collect(r, targets, initial=None, *, flexible=False):
            self.assertTrue(flexible)
            self.assertIsNotNone(initial)
            calls.append([n["ij"] for n in targets])
            self.assertEqual(len(set(calls[-1])),len(targets))
            return [(n,None if failure else dict(desc="",utopia={} if n["ij"]==(1,0) else None),"",None)
                    for n in targets]
        e = NS(screen=lambda **kwargs:(None,words))
        with patch.object(flow, "rogue_on_map", side_effect=lambda r:(None,words,model())), \
                patch.object(flow.arkinfo, "rogue_map", side_effect=model), \
                patch.object(flow.arkinfo, "rogue_floor_no", return_value=floor), \
                patch.object(flow.arkinfo, "floor_prune", side_effect=lambda e,l,es,n:(es,[],None)), \
                patch.object(flow.arkinfo, "utopia_cover", return_value=None), \
                patch.object(flow, "_pan_map", side_effect=pan), \
                patch.object(flow, "cover_update"), patch.object(flow,"cover_report",return_value=(True,"",0)), \
                patch.object(flow, "scout_collect", side_effect=collect):
            flow.rogue_mapscan(NS(e=e, say=lines.append),[])
        self.assertEqual(centre,[640,355])
        return len(moves),calls,"\n".join(lines)

    def test_positional_badge_confirmation_needs_real_displacement_then_home(self):
        pans,calls,read = self.sweep()
        self.assertEqual((pans,calls),(3,[]))
        self.assertIn("省略纵向拖动",read)
        self.assertIn("徽记已核对 9/9",read)
        self.assertIn("[←1]=兽头",read)
        self.assertIn("连线 12/12",read)
        self.assertEqual(self.sweep(same=True)[0],6)
        self.assertEqual(self.sweep(floor=3)[0],6)
        pans,calls,read = self.sweep(change=True)
        self.assertEqual(pans,6)
        self.assertEqual(calls,[[(-1,0)]])
        self.assertIn("徽记已核对 8/9",read)

    def test_uncertain_fog_checks_each_panel_and_never_fills_unknowns(self):
        pans,calls,read = self.sweep(fog=True)
        self.assertEqual(pans,6)
        self.assertEqual(len(calls),1)
        self.assertEqual(set(calls[0]),set(self.cells)-{(0,0)})
        self.assertIn("面板确认实托邦影响: [→1]",read)
        self.assertIn("其中 1 个明确写有实托邦影响",read)
        self.assertNotIn("全层实托邦: 理想源",read)
        pans,calls,read = self.sweep(fog=True,failure=True)
        self.assertEqual((pans,len(calls)),(9,2))
        self.assertIn("已读取 0 个节点面板",read)
        pans,calls,read = self.sweep(fog=True,same=True,failure=True)
        self.assertEqual(len(calls),1)

"""Resident scout receipts. Small offline counterpart of F5 steps 1804 and 1805."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from bfpilot import engine, parse, policy_nodes as pn, types as T

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[3]/"recognition"/"scripts"), *sys.path]):
    import arkflow


class ResidentScoutDelta(TestCase):
    def setUp(self):
        self.fm = fm = T.FloorMemory(5, entered_step=1672, template="floor-5-test",
                                     player_cell=(4, 3), scouted=True, mapscanned=True,
                                     resident_scan_cell=(4, 3))
        self.st = T.RunState(floor=5, step=1804, floors={"5": fm},
                             flags={"scout_cov_f5": True, "link_cov_f5": True})
        self.ctx = T.Ctx(self.st, T.PilotConfig(), None, None, step=1805)
        labels = {(0, 0): "★我", (1, 0): "作战", (2, 0): "○", (0, -1): "羽瞰点",
                  (-1, -1): "“居民”据点", (-1, 0): "秘境行商", (0, 1): "未知的诡秘"}
        grid = T.GridMap(cells=labels, edges={T.sorted_edge(a, b) for a in labels for b in labels
                         if abs(a[0]-b[0])+abs(a[1]-b[1]) == 1})
        self.v = v = T.MapView(grid=grid, floor_grid=deepcopy(grid), template=fm.template,
                               template_me=fm.player_cell, template_fit="吻合", offscreen_count=0,
                               floor_node_count=len(labels), player_xy=(524, 443), spacing_px=101)
        def absolute(rel):
            return 4+rel[0], 3+rel[1]
        fm.verified_cells = sorted(absolute(rel) for rel in labels)
        fm.edges = sorted(T.sorted_edge(absolute(a), absolute(b)) for a, b in grid.edges)
        fm.verified_edges = deepcopy(fm.edges)
        for rel, label in labels.items():
            cell = absolute(rel)
            kind = T.node_kind(label)
            memo = T.NodeMemo(cell, label, kind)
            fm.nodes[T.cell_key(cell)] = memo
            if rel == (0, 0):
                continue
            if rel in ((0, -1), (2, 0)):
                memo.badge, memo.resident_seen_from = "兽头", fm.player_cell
            xy = (524+101*rel[0], 443+101*rel[1])
            v.nodes.append(T.MapNode(rel, label, kind, xy=xy, badge=memo.badge))
            if kind != T.NodeKind.EMPTY:
                old = "未知的凶戾" if label == "作战" else label
                base = kind == T.NodeKind.SETTLEMENT
                memo.detail = T.NodeDetail(label=old, kind_text=old if base else "事件",
                                           name="败叶" if base else old, rel=rel, step_read=1674)
        self.page = T.Page(T.PageKind.MAP, hud=T.Hud(floor=5), payload=v)
        self.page.actions = parse.build_actions(self.page)
        self.env = SimpleNamespace(state=self.st, last_page=self.page)

    def request(self):
        return pn._info_gathering(self.page, self.v, self.ctx, 5)

    def reply(self, action, mutate=None):
        nodes = [dict(ij=(0, 0), label="当前位置")]
        for n in self.v.nodes:
            nodes.append(dict(ij=n.rel, x=n.xy[0], y=n.xy[1], steps=1, route="→",
                              rel=parse.format_rel(n.rel), badge="beast" if n.badge else None,
                              label="空节点" if n.kind == T.NodeKind.EMPTY else n.label))
        model = dict(nodes=nodes, edges=self.v.grid.edges, zoom=1.)
        best = dict(sure=True, tn=set(self.v.grid.cells), te=set(map(frozenset, model["edges"])),
                    tpl={"id": self.v.template}, origin=(3, 4))
        if mutate:
            mutate({n["ij"]: n for n in nodes})
        lines = []
        panels = {"“居民”据点": ("“居民”据点", "败叶", "清除“居民”据点后，流窜“居民”也会从区域中消失"),
                  "羽瞰点": ("作战", "进退趋同", "“居民”占领了羽瞰点节点，战胜后此节点将变为林间空地"),
                  "作战": ("作战", "恶意讨薪", "一群竞技骑士"), "秘境行商": ("商店", "秘境行商", "")}
        def collect(r, todo, **kwargs):
            result = []
            for n in todo:
                kind, name, desc = panels[n["label"]]
                result.append((n, dict(kind=kind, name=name, desc=desc, go=None, utopia=None),
                               "", (n["x"], n["y"])))
            return result
        r = SimpleNamespace(e=SimpleNamespace(), say=lines.append)
        with patch.object(arkflow, "rogue_on_map", return_value=(None, [], model)), \
                patch.object(arkflow.arkinfo, "floor_best", return_value=best), \
                patch.object(arkflow.arkinfo, "rogue_floor_no", return_value=5), \
                patch.object(arkflow, "scout_collect", side_effect=collect) as probe, \
                patch.object(arkflow, "_close_node_panel", return_value=True):
            arkflow.rogue_scout(r, action.script.split()[1:])
        return "\n".join(lines), probe

    def receive(self, action, text):
        engine._absorb_exec(self.env, action, T.ArkResult(action.script, 1, text=text))
        self.assertNotIn("_absorb_errors", self.st.flags)
        return self.st.flags["scout_delta_f5"]["verified"]

    def test_new_stage_base_occupied_lookout_and_empty_beast(self):
        action = self.request().action
        delta = action.meta["scout_delta"]
        self.assertEqual(delta["targets"], [[-1, -1, "“居民”据点"], [0, -1, "羽瞰点"], [1, 0, "作战"]])
        self.assertEqual(delta["reused"], 2)
        text, probe = self.reply(action)
        self.assertEqual(len(probe.call_args.args[1]), 3)
        self.assertTrue(self.receive(action, text))
        self.assertEqual(self.fm.nodes["5,3"].detail.name, "恶意讨薪")
        self.assertEqual(self.fm.nodes["4,2"].detail.name, "进退趋同")
        self.assertEqual(self.fm.nodes["3,2"].detail.name, "败叶")
        self.assertEqual(self.fm.nodes["6,3"].badge, "兽头")
        self.assertEqual(self.fm.nodes["3,3"].detail.step_read, 1674)
        self.assertIsNone(self.request())

    def test_formerly_occupied_node_is_rechecked_and_restored(self):
        old = self.fm.nodes["3,3"].detail
        old.kind_text, old.name, old.desc = "作战", "进退趋同", "“居民”占领了秘境行商节点"
        action = self.request().action
        self.assertIn([-1, 0, "秘境行商"], action.meta["scout_delta"]["targets"])
        text, _ = self.reply(action)
        self.assertTrue(self.receive(action, text))
        self.assertEqual(self.fm.nodes["3,3"].detail.kind_text, "商店")
        self.assertIsNone(self.request())

    def unscanned_complete_view(self):
        fm, v = self.fm, self.v
        fm.mapscanned = False
        fm.verified_cells = fm.verified_edges = []
        fm.resident_scan_cell = None
        self.st.flags.pop("link_cov_f5")
        for m in fm.nodes.values():
            m.resident_seen_from = None
        for rel, badge in (((3,0), "兽头"), ((4,0), None)):
            cell = (4+rel[0], 3)
            fm.nodes[T.cell_key(cell)] = T.NodeMemo(cell, "○", T.NodeKind.EMPTY, badge="兽头")
            v.nodes.append(T.MapNode(rel, "○", T.NodeKind.EMPTY, xy=(524+101*rel[0],443), badge=badge))
            for grid in (v.grid,v.floor_grid):
                grid.cells[rel] = "○"
                grid.edges.add(((rel[0]-1,0),rel))
            fm.edges.append(((cell[0]-1,3),cell))
            v.floor_node_count += 1

    def test_two_fresh_views_can_prove_roaming_badges_after_moving(self):
        self.unscanned_complete_view()
        delta = pn.scout_delta(self.page, self.st)
        self.assertEqual(len(delta["targets"]), 3)
        self.assertEqual(self.fm.nodes["8,3"].badge, "兽头")
        action = pn.tool_action(self.page, T.ActKind.SCOUT, delta=delta)
        _, probe = self.reply(action, lambda ns: ns[(3,0)].update(badge=None))
        probe.assert_not_called()
        text, _ = self.reply(action)
        self.assertTrue(self.receive(action, text))
        self.assertIsNone(self.fm.nodes["8,3"].badge)
        for k in ("4,2", "6,3", "7,3"):
            self.assertEqual(self.fm.nodes[k].badge, "兽头")
            self.assertEqual(self.fm.nodes[k].resident_seen_from, self.fm.player_cell)
        self.assertIsNone(pn.scout_delta(self.page,self.st))

    def test_complete_roaming_opening_with_hidden_base_preserves_all_three_badges(self):
        self.unscanned_complete_view()
        self.fm.nodes["8,3"].badge = None
        self.fm.scouted = False
        self.fm.start_cell = self.fm.player_cell
        self.st.flags.clear()
        for memo in self.fm.nodes.values():
            memo.detail = None
        for rel, text in (((-1,-1), "未知的凶戾"), ((-1,0), "得偿所愿"), ((0,1), "误入奇境")):
            cell = T.cell_key((rel[0]+4, rel[1]+3))
            visible = next(n for n in self.v.nodes if n.rel == rel)
            self.v.grid.cells[rel] = self.v.floor_grid.cells[rel] = text
            for m in (self.fm.nodes[cell], visible):
                m.label, m.kind = text, T.node_kind(text)
        self.assertIsNone(pn.scout_delta(self.page,self.st))
        delta = pn.scout_delta(self.page,self.st,overview=True)
        self.assertCountEqual(delta["targets"], [[0,-1,"羽瞰点"],[1,0,"作战"]])
        self.assertEqual(len(delta["labels_only"]), 3)
        action = pn.tool_action(self.page,T.ActKind.SCOUT,delta=delta)
        for pos in ((2,0), (3,0), (0,-1)):
            _, probe = self.reply(action, lambda ns: ns[pos].update(badge=None))
            probe.assert_not_called()
        text, probe = self.reply(action)
        self.assertEqual(len(probe.call_args.args[1]), 2)
        self.assertTrue(self.receive(action,text))
        self.assertEqual(self.fm.nodes["4,2"].detail.name,"进退趋同")
        self.assertIsNone(self.fm.nodes["3,2"].detail)
        self.assertEqual(self.fm.nodes["3,2"].checked_label,"未知的凶戾")
        for key in ("4,2", "6,3", "7,3"):
            self.assertEqual(self.fm.nodes[key].resident_seen_from, self.fm.player_cell)

    def test_fourth_floor_cover_requires_fresh_proof_of_all_three_occupants(self):
        self.unscanned_complete_view()
        self.page.hud.floor = self.st.floor = self.fm.floor = 4
        self.fm.template = self.v.template = "floor-4-test"
        self.st.floors = {"4": self.fm}
        self.st.flags = {"scout_cov_f4": True}
        self.assertIsNone(pn.scout_delta(self.page,self.st))
        delta = pn.scout_delta(self.page,self.st,overview=True)
        self.assertEqual(len(delta["refresh_beasts"]),3)
        self.assertCountEqual(delta["targets"], [[-1,-1,"“居民”据点"], [0,-1,"羽瞰点"], [1,0,"作战"]])
        for case in ("missing","unknown","extra","occluded","stale","inferred","conflicting"):
            page,st = deepcopy(self.page),deepcopy(self.st)
            view = page.payload
            if case == "missing": view.nodes[-2].badge = None
            if case == "unknown": view.nodes[-2].badge = "其他"
            if case == "extra": view.nodes[-1].badge = "兽头"
            if case == "occluded": view.offscreen_count = 1
            if case == "stale": st.floors["4"].nodes["8,3"].resident_seen_from = self.fm.player_cell
            if case == "inferred": view.nodes[0].source = "floor"
            if case == "conflicting": page.info = ["画面上不明显、按整层版型补上的连线"]
            self.assertIsNone(pn.scout_delta(page,st,overview=True),case)

    def test_no_resident_refresh_with_partial_or_contradictory_view(self):
        self.unscanned_complete_view()
        self.v.nodes[-2].badge = None
        self.assertIsNone(pn.scout_delta(self.page, self.st))
        self.v.nodes[-2].badge = "兽头"
        self.fm.nodes["8,3"].resident_seen_from = self.fm.player_cell
        self.assertIsNone(pn.scout_delta(self.page, self.st))
        self.assertEqual(self.fm.nodes["8,3"].badge, "兽头")

    def test_without_checked_badges_and_current_graph_no_focus(self):
        for case in ("no_scan", "moved", "unverified", "empty_badge", "occupied_badge", "missing_edge"):
            with self.subTest(case=case):
                st = deepcopy(self.st)
                fm = st.floors["5"]
                if case == "no_scan": fm.mapscanned = False
                if case == "moved": fm.resident_scan_cell = (3, 3)
                if case == "unverified": fm.verified_cells.clear()
                if case == "empty_badge": fm.nodes["6,3"].resident_seen_from = None
                if case == "occupied_badge": fm.nodes["4,2"].badge = None
                if case == "missing_edge": fm.verified_edges.pop()
                self.assertIsNone(pn.scout_delta(self.page, st))

    def test_changed_badges_or_missing_required_taps_rejected_before_action(self):
        action = self.request().action
        for rel in ((0, -1), (2, 0)):
            for field in (dict(badge=None), dict(inferred=True)):
                _, probe = self.reply(action, lambda nodes: nodes[rel].update(field))
                probe.assert_not_called()
        for omission in ("-1:-1,", "0:-1,", ",1:0"):
            altered = deepcopy(action)
            altered.script = altered.script.replace(omission, "")
            _, probe = self.reply(altered)
            probe.assert_not_called()

    def test_wrong_or_incomplete_resident_receipt_never_updates_memory(self):
        action = self.request().action
        text, _ = self.reply(action)
        for bad in (text.replace("占领了羽瞰点节点", "占领了不期而遇节点"),
                    text.replace("占领了羽瞰点节点", "未核实"),
                    text.replace("进退趋同", "未知的凶戾"), text.replace("“居民”据点·", "事件·"),
                    text.replace("败叶", "未知节点"), text.replace("作战·进退趋同", "视野·羽瞰点"),
                    "\n".join(l for l in text.splitlines() if "进退趋同" not in l)):
            self.st.flags["scout_cov_f5"] = True
            self.assertFalse(self.receive(action, bad))
            self.assertEqual(self.fm.nodes["5,3"].detail.name, "未知的凶戾")
            self.assertEqual(self.fm.nodes["4,2"].detail.name, "羽瞰点")
            self.assertNotIn("focus=", self.request().action.script)

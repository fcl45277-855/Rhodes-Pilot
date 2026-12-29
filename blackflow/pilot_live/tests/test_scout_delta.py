"""The policy, recognition script and receipt must agree before any prior panel is reused."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from bfpilot import engine, parse, policy_nodes as pn, state, types as T

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[3]/"recognition"/"scripts"), *sys.path]):
    import arkflow


def setup_view():
    labels = {(0, 0): "★我", (0, -1): "作战", (1, 0): "秘境行商", (1, -1): "未知的诡秘", (-1, 0): "○"}
    edges = {((0, -1), (0, 0)), ((0, -1), (1, -1)), ((1, -1), (1, 0)),
             ((0, 0), (1, 0)), ((-1, 0), (0, 0))}
    grid = T.GridMap(cells=labels, edges=edges)
    view = T.MapView(grid=grid, floor_grid=deepcopy(grid), template="floor-4-test",
                     template_fit="吻合", template_me=(1, 2), floor_node_count=5,
                     offscreen_count=0, player_xy=(300, 446), spacing_px=101)
    fm = T.FloorMemory(4, entered_step=12, template=view.template, player_cell=(1, 2), scouted=True)
    def absolute(rel):
        return 1+rel[0], 2+rel[1]
    fm.edges = sorted(T.sorted_edge(absolute(a), absolute(b)) for a, b in edges)
    for rel, label in labels.items():
        cell = absolute(rel)
        kind = T.node_kind(label)
        memo = T.NodeMemo(cell, label, kind)
        fm.nodes[T.cell_key(cell)] = memo
        if rel == (0, 0):
            continue
        xy = (300+rel[0]*101, 446+rel[1]*101)
        view.nodes.append(T.MapNode(rel, label, kind, xy=xy, badge="兽头" if rel == (-1, 0) else None))
        if label != "○":
            before = "未知的凶戾" if label == "作战" else label
            memo.detail = T.NodeDetail(label=before, kind_text="作战" if label == "作战" else "事件",
                                       name=before, rel=(rel[0], rel[1]-1), step_read=16)
    st = T.RunState(run_id="local", floor=4, step=19, floors={"4": fm}, flags={"scout_cov_f4": True})
    page = T.Page(T.PageKind.MAP, hud=T.Hud(floor=4), payload=view)
    page.actions = parse.build_actions(page)
    return T.Ctx(st, T.PilotConfig(), None, None, step=20), page


class ScoutDelta(TestCase):
    def setUp(self):
        self.ctx, self.page = setup_view()
        self.view, self.st = self.page.payload, self.ctx.state
        self.fm = self.st.floors["4"]
        self.env = SimpleNamespace(state=self.st, last_page=self.page)
        self.action = self.request()
        self.token = self.action.meta["scout_delta"]["token"]

    def request(self):
        d = pn._info_gathering(self.page, self.view, self.ctx, 4)
        return d.action if d else None

    def model(self):
        v = self.view
        nodes = [dict(ij=(0, 0), label="当前位置")]
        for n in v.nodes:
            nodes.append(dict(ij=n.rel, x=n.xy[0], y=n.xy[1], label="空节点" if n.kind == T.NodeKind.EMPTY else n.label,
                              steps=1, rel="↑1", route="↑", badge="beast" if n.badge else None))
        return dict(nodes=nodes, edges=deepcopy(v.grid.edges), zoom=1.)

    def recognize(self, mutate=None, *, closed=True, inside=False):
        model = self.model()
        best = dict(sure=True, tn=set(self.view.grid.cells), te=set(map(frozenset, model["edges"])),
                    tpl={"id": self.view.template}, origin=(2, 1))
        if mutate:
            mutate(model, best)
        lines = []
        r = SimpleNamespace(e=SimpleNamespace(), say=lines.append)
        def collect(r, todo, **kwargs):
            info = dict(kind="作战", name="取景胜地", desc="记录生态", go=None, utopia={} if inside else None)
            return [(n, info, "", (n["x"], n["y"])) for n in todo]
        with patch.object(arkflow, "rogue_on_map", return_value=(None, [], model)), \
                patch.object(arkflow.arkinfo, "floor_best", return_value=best), \
                patch.object(arkflow.arkinfo, "rogue_floor_no", return_value=4), \
                patch.object(arkflow, "scout_collect", side_effect=collect) as probe, \
                patch.object(arkflow, "_close_node_panel", return_value=closed):
            arkflow.rogue_scout(r, self.action.script.split()[1:])
        return "\n".join(lines), probe

    def receive(self, text):
        engine._absorb_exec(self.env, self.action, T.ArkResult(self.action.script, 1, text=text))
        self.assertNotIn("_absorb_errors", self.st.flags)
        return self.st.flags["scout_delta_f4"]

    def test_one_new_stage_no_redundant_pan_or_repeat(self):
        self.assertEqual(self.action.kind, T.ActKind.SCOUT)
        self.assertIn(" focus=0:-1 ", self.action.script)
        self.assertEqual(self.action.meta["scout_delta"]["reused"], 2)
        prior = deepcopy(self.fm.nodes["2,2"].detail)
        text, probe = self.recognize()
        self.assertEqual([n["ij"] for n in probe.call_args.args[1]], [(0, -1)])
        self.assertEqual(len(parse.parse_scout(text)), 1)
        self.assertTrue(self.receive(text)["verified"])
        self.assertTrue(self.st.flags["scout_cov_f4"])
        self.assertEqual(self.fm.nodes["1,1"].detail.name, "取景胜地")
        self.assertEqual(self.fm.nodes["2,2"].detail, prior)
        self.assertIsNone(self.request())

    def test_incomplete_proof_falls_back_before_request(self):
        for reason in ("partial", "marker", "edges", "memory", "badge", "occupant", "weather",
                       "unknown", "unread", "outdated", "missing", "foreign"):
            with self.subTest(reason=reason):
                ctx, page = setup_view()
                st, v = ctx.state, page.payload
                fm = st.floors["4"]
                if reason == "partial": v.offscreen_count = 1
                if reason == "marker": v.marker_missing = True
                if reason == "edges": v.grid.edges.pop()
                if reason == "memory": fm.edges.pop()
                if reason == "badge": v.nodes[0].badge = "兽头"
                if reason == "occupant": fm.nodes["2,2"].detail.desc = "居民占领了秘境行商节点"
                if reason == "weather": page.hud.utopia_unread = True
                if reason == "unknown": v.nodes[1].kind = T.NodeKind.UNREAD
                if reason == "unread": st.flags["scout_cov_f4"] = False
                if reason == "outdated": fm.entered_step = 18
                if reason == "missing": v.nodes.pop()
                if reason == "foreign": fm.template = "floor-4-other"
                self.assertIsNone(pn.scout_delta(page, st))

    def test_fresh_view_must_reconfirm_each_edge_label_badge_and_anchor_before_tapping(self):
        for mutation in (
            lambda m,b: m["edges"].pop(),
            lambda m,b: m["nodes"][1].update(label="紧急作战"),
            lambda m,b: m["nodes"][-1].update(badge=None),
            lambda m,b: m["nodes"][1].update(inferred=True),
            lambda m,b: b.update(origin=(1, 2)),
            lambda m,b: b.update(sure=False),
            lambda m,b: m.update(zoom=1.713),
        ):
            text, probe = self.recognize(mutation)
            probe.assert_not_called()
            self.assertNotIn("节点补读回执", text)

    def test_missing_or_misassigned_panel_is_not_a_receipt(self):
        good, _ = self.recognize()
        for bad in (good.replace(self.token, "0"*64), good.replace("位置↑1", "位置→1"),
                    good.replace("取景胜地", "未知的凶戾"), good.replace("作战@", "紧急作战@"),
                    good+"\n"+good, self.recognize(closed=False)[0], self.recognize(inside=True)[0]):
            self.st.flags["scout_cov_f4"] = True
            self.assertFalse(self.receive(bad)["verified"])
            self.assertEqual(self.fm.nodes["1,1"].detail.name, "未知的凶戾")
            self.assertFalse(self.st.flags["scout_cov_f4"])
            fallback = pn._info_gathering(self.page, self.view, self.ctx, 4)
            self.assertEqual(fallback.action.kind, T.ActKind.SCOUT)
            self.assertNotIn("focus=", fallback.action.script)
            state.apply_memo(self.st, fallback.memo, self.ctx.step)
            self.assertTrue(self.st.flags["scout_delta_f4"]["retried"])

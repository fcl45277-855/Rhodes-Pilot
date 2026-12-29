"""四节点消耗螺旋里的小八界 (VOD-LS-XBJ-CAVE-01): bfpilot/cave_bagua.py + the two policy_nodes.plan_and_hop hooks.

Sources
  凉笙づ BV1VA8a6xE93 29:21 (小八界 card: 0 AP, random non-battle node, unlit 未知的诡秘 first, 「不会因进入误入奇境节点的
  特殊层而损坏」), 29:42–30:18 (「例如在有4节点的消耗螺旋中，小八界可以作为稳定的一步使用，帮你能吃满全部高收益节点」),
  30:21–30:50 (二层 example: use it once every landing is a wanted node).  The video shows no cave map.
  Live run 2026-12-03 (灌水贤者 run, F4 受害者腐殖 → orange 溯源 → floor 7 未萌生的摇篮), fixtures_cave_bagua/:
    live_20261203_cave_memory.json  floors["7"] of out/confirmed_20261203/cave_replay/run_state.json (step 484):
                                    entry row read at step 451 = ○ ★ 狭路相逢 诡秘 诡秘 ○ 诡秘, ap_start 3
    live_20261203_0483_map.txt      raw 0483: AP 2 after the first duel (zoomed, re-centred): ○ ★ 狭路相逢 诡秘 ○
    live_20261203_0523_map.txt      raw 0523: AP 1 after the second duel: ○ ○ ★ 应急助力 ○ 未知的诡秘
    live_20261203_0533_unknown.txt  raw 0533: 「离开黑潭 / 你耗尽了所有行动力，即将返回林间」
  The real run held no 小八界 (box: 喷气背包 / 引擎 / 苔藓球 / 玉米 / 白模鸟) and walked into 应急助力 with the last AP;
  the 4th node (5,0) stayed unvisited.

Kinds of test
  [实录]  real frames / recorded memory, real policy data and overlays.
  [重建]  the entry view (step 451) is rebuilt from the recorded memory cells/edges (no raw zoomed-out frame was kept).
  [对照]  counterfactual or control inputs on the same real map (added 小八界, other fog, other AP, …) or a hand-built
          row; each says what it varies.
Offline only: no ark, no game input."""
import json
import os
import sys
import unittest
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
PILOT = os.path.dirname(HERE)
for p in (PILOT, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

from bfpilot import cave_bagua as CB  # noqa: E402
from bfpilot import parse  # noqa: E402
from bfpilot import policy_nodes as PN  # noqa: E402
from bfpilot import policyload as PL  # noqa: E402
from bfpilot import types as T  # noqa: E402
from bfpilot.types import FloorMemory, OperatorEntry, PartEntry, PilotConfig, RunState  # noqa: E402

FX = Path(HERE) / "fixtures_cave_bagua"
QUIET = PilotConfig(zoom_out_on_floor_entry=False, mapscan_on_floor_entry=False, scout_on_floor_entry=False)
_PD: dict = {}
ENTERED = 441


def pd() -> dict:
    if not _PD:
        _PD.update(PL.load_policy_raw())
    return _PD


def frame(n: str):
    return parse.classify(parse.parse_see((FX / f"live_20261203_{n}_map.txt").read_text(encoding="utf8")))


def recorded_memory() -> dict:
    return json.loads((FX / "live_20261203_cave_memory.json").read_text(encoding="utf8"))


def row_view(labels: dict, edges, player=(0, 0), spacing=101, player_xy=(403, 330)) -> T.MapView:
    """A closed (zoomed-out) map view; labels / edges in cells relative to `player`."""
    cells = {(c[0] - player[0], c[1] - player[1]): lab for c, lab in labels.items()}
    cells[(0, 0)] = "★我"
    ed = {T.sorted_edge((a[0] - player[0], a[1] - player[1]), (b[0] - player[0], b[1] - player[1])) for a, b in edges}
    xs = [c[0] for c in cells]
    grid = T.GridMap(cells=cells, edges=ed, cols=(min(xs), max(xs)), rows=(0, 0))
    nodes = [T.MapNode(rel=c, label=lab, kind=T.node_kind(lab), xy=(player_xy[0] + c[0] * spacing, player_xy[1]))
             for c, lab in cells.items() if lab not in ("○", "★我")]
    return T.MapView(player_xy=player_xy, spacing_px=spacing, grid=grid, nodes=nodes)


def now_view(cells: dict, edges, seen: dict, walked, player, **kw) -> T.MapView:
    """A later frame of a hand-built row: walked cells show ○, revealed cells their kind (as in raw 0483 / 0523)."""
    lab = {c: ("○" if c in walked else seen.get(c, l)) for c, l in cells.items() if c != (0, 0) or c in walked}
    lab = {c: (l or "○") for c, l in lab.items()}
    return row_view(lab, edges, player=player, **kw)


def entry_view() -> T.MapView:
    """[重建] step-451 zoomed-out entry view from the recorded memory (cells read at step 451 with rel = position)."""
    mem = recorded_memory()
    labels = {tuple(int(x) for x in k.split(",")): v["label"] for k, v in mem["nodes"].items()}
    labels.pop((0, 0))
    return row_view(labels, [(tuple(a), tuple(b)) for a, b in mem["edges"]])


def state(ap, bagua=True, fog="orange", outer=4) -> RunState:
    st = RunState(floor=7, ap=ap, ingots=41, life=8, life_stale=False, squad_name="多边贸易分队", target_ending="IV",
                  move_mode="walk")
    st.floor_name = "未萌生的摇篮"
    st.squad = [OperatorEntry(name="维什戴尔", promoted=True)]
    st.parts = [PartEntry("一次性喷气背包", uses_left=1), PartEntry("标准引擎", uses_left=2), PartEntry("枯苔藓球"),
                PartEntry("枯苔藓球"), PartEntry("回声玉米"), PartEntry("白模鸟"), PartEntry("白模鸟"),
                PartEntry("小八界", uses_left=1) if bagua else PartEntry("枯苔藓球")]
    st.box_count, st.box_cap = 8, 14
    # the real run's floor-7 flags at step 523 (utopia read: 「每名干员仅可在一场狭路相逢中出战」 = 消耗螺旋)
    st.flags.update(box_read_f7=True, utopia_present_f7=True, utopia_type_f7="?(名字没认出)",
                    utopia_effect_f7="每名干员仅可在一场狭路相逢中出战败者亡命，胜者剥离，究竟谁在获益？",
                    utopia_read_f7=True, utopia_unread_f7=False, utopia_reads_f7=2, scout_cov_f7=True,
                    scout_runs_f7=1, mapscan_runs_f7=1)
    st.flags.update(wonderland_fog=fog, wonderland_fog_floor=outer, orange_outer_moves=[], orange_outer_spare=None)
    st.floors[str(outer)] = FloorMemory(floor=outer, name="受害者腐殖")
    st.floors["7"] = FloorMemory(floor=7, name="未萌生的摇篮", entered_step=ENTERED, ap_start=3)
    return st


def ctx_of(st, step=523) -> T.Ctx:
    return T.Ctx(state=st, config=QUIET, pd=pd(), kb=None, step=step, vars={})


def real_snapshots():
    """(entry snapshot, snapshot after tracking raw 0483)."""
    snap, why = CB.take_snapshot(entry_view(), ctx_of(state(3), 451))
    assert snap is not None, why
    st = state(2)
    st.flags[CB.FLAG] = snap
    m = CB.track(frame("0483").payload, ctx_of(st, 483), 7)
    return snap, m[f"flags.{CB.FLAG}"]


def decide(st, n="0523", step=523):
    return PN.decide_map(frame(n), ctx_of(st, step))


class RealRecording(unittest.TestCase):
    def test_frames_and_memory_show_a_four_node_orange_cave(self):
        """[实录] the cave the release is built for: 4 nodes in one row, AP 3, AP 0 returns to the outer floor."""
        mem = recorded_memory()
        labels = [v["label"] for v in mem["nodes"].values()]
        self.assertEqual(sorted(l for l in labels if l not in ("○", "★我")), ["未知的诡秘"] * 3 + ["狭路相逢"])
        self.assertEqual((mem["ap_start"], mem["entered_step"]), (3, ENTERED))
        f523 = frame("0523")
        self.assertEqual((f523.kind, f523.hud.ap, f523.hud.title), (T.PageKind.MAP, 1, "未萌生的摇篮"))
        cells = CB._view_cells(f523.payload)
        self.assertEqual(cells[(1, 0)], "应急助力")
        self.assertEqual(cells[(3, 0)], "未知的诡秘")
        self.assertIn("你耗尽了所有行动力，即将返回林间", (FX / "live_20261203_0533_unknown.txt").read_text(encoding="utf8"))
        self.assertEqual(CB.cave_identity(ctx_of(state(1)))[0], True)

    def test_snapshot_needs_closed_full_view_at_ap_start(self):
        """[重建] entry view → 4-node snapshot; [实录] the zoomed raw 0483 frame is never a snapshot."""
        snap, _ = real_snapshots()
        self.assertEqual(snap["ap_start"], 3)
        self.assertEqual(sum(1 for v in snap["cells"].values() if v not in ("○", "★我")), 4)
        self.assertFalse(CB.closed_view(frame("0483").payload)[0])            # 173 px zoom, (4,0)'s right is off screen
        self.assertIsNone(CB.take_snapshot(frame("0483").payload, ctx_of(state(3)))[0])
        self.assertIsNone(CB.take_snapshot(entry_view(), ctx_of(state(2)))[0])    # AP already spent

    def test_localises_the_recentred_cave_frames(self):
        """[实录] 0483 → player at (1,0), (2,0) revealed 狭路相逢; 0523 → (2,0).  A wrong spent count finds nothing."""
        snap, snap2 = real_snapshots()
        self.assertEqual(snap2["pos"], [1, 0])
        self.assertEqual(snap2["seen"], {"2,0": "狭路相逢"})
        self.assertEqual(CB.locate(snap2, frame("0523").payload, 2)[0], (2, 0))
        self.assertIsNone(CB.locate(snap2, frame("0523").payload, 1)[0])        # 对照: AP says 1 step, screen says 2
        self.assertIsNone(CB.locate(snap, frame("0483").payload, 0)[0])         # 对照: re-centred frame ≠ start

    def test_release_on_last_ap_with_bagua(self):
        """[对照: 实录 0523 + 小八界 added to the box] last AP, only (5,0) unlit → open the move panel for 小八界."""
        _, snap2 = real_snapshots()
        st = state(1)
        st.flags[CB.FLAG] = snap2
        ev = CB.evaluate(frame("0523").payload, ctx_of(st), 7, frame("0523"), {"floor": 7, "ap": 1})
        self.assertTrue(ev["ok"], ev["why"])
        self.assertEqual((ev["landing"], ev["kind"], ev["pos"]), ((5, 0), "狭路相逢", (2, 0)))
        self.assertGreater(ev["hop"], ev["walk"])
        d = decide(st)
        self.assertEqual(d.action.kind, T.ActKind.OPEN_MOVE_PANEL)
        self.assertEqual(d.pending.target, "小八界")
        self.assertEqual(d.memo.get("flags.bagua_planned"), 7)
        self.assertIn("VOD-LS-XBJ-CAVE-01", d.cites)
        self.assertIn("(5, 0)", d.reason)

    def test_real_run_without_bagua_walks_into_emergency_aid(self):
        """[实录 baseline] the real box (no 小八界): same decision as the live run — walk to 应急助力."""
        _, snap2 = real_snapshots()
        st = state(1, bagua=False)
        st.flags[CB.FLAG] = snap2
        d = decide(st)
        self.assertEqual(d.action.kind, T.ActKind.SELECT_NODE)
        self.assertEqual(d.action.target, "应急助力")

    def test_verified_bagua_selects_visible_landing_and_checks_recorded_button(self):
        from dataclasses import replace
        _, snap2 = real_snapshots()
        st = state(1)
        st.flags[CB.FLAG] = snap2
        st.loaded_item, st.move_mode, st.loaded_verified_step = "小八界", "item", 520
        cave = frame("0523")
        cave.hud.move_mode = "item"
        select = PN.decide_map(cave, ctx_of(st))
        self.assertEqual(select.action.kind, T.ActKind.SELECT_NODE)
        self.assertEqual(select.action.xy, (1158, 336))
        def vod(name):
            return parse.classify(parse.parse_see((FX / (name+".txt")).read_text(encoding="utf8")))
        for bv, before, panel, after in [("BV1aqWa66EUV",2018,2024,2025), ("BV1wFxs66EYs",2531,2535,2536)]:
            self.assertEqual(parse.parts_box_loaded(vod(f"{bv}_{before}").info), "小八界")
            got = vod(f"{bv}_{panel}")
            self.assertEqual((got.payload.selected.name,got.payload.selected.go_cost), ("未知的诡秘",0))
            self.assertTrue(any("小八界将你带到了" in t.t for t in vod(f"{bv}_{after}").texts))
        panel = vod("BV1aqWa66EUV_2024")
        panel.hud = replace(cave.hud)
        def forward():
            return PN.hop_step(panel,panel.payload,ctx_of(st),select.pending)
        go=forward()
        self.assertEqual(go.action.kind,T.ActKind.GO)
        self.assertEqual(go.action.xy,panel.payload.selected.go_xy)
        self.assertEqual(go.action.cost,{"ap":0})
        from bfpilot import safety
        self.assertTrue(safety.vet(select,cave,ctx_of(st)).ok)
        self.assertTrue(safety.vet(go,panel,ctx_of(st)).ok)
        self.assertEqual(go.memo["flags.bagua_used_cave_entry"],ENTERED)
        panel.hud.move_mode="walk"
        self.assertIsNone(forward().action)
        panel.hud.move_mode="item"
        panel.payload.selected=vod("BV1wFxs66EYs_4933").payload.selected
        self.assertIsNone(forward().action)
        st.flags["bagua_used_cave_entry"]=ENTERED
        self.assertFalse(CB.evaluate(cave.payload,ctx_of(st),7,cave,{"ap":1})["ok"])

    def test_without_0483_tracking_still_singleton_but_identity_unknown(self):
        """[对照: skip the 0483 frame] (2,0) unread → no composition inference, valued as 未知的诡秘, still > 应急助力."""
        snap, _ = real_snapshots()
        st = state(1)
        st.flags[CB.FLAG] = snap
        ev = CB.evaluate(frame("0523").payload, ctx_of(st), 7, frame("0523"), {"floor": 7, "ap": 1})
        self.assertTrue(ev["ok"], ev["why"])
        self.assertEqual(ev["kind"], "未知的诡秘")


class Controls(unittest.TestCase):
    """[对照] the same real map (0523, snapshot after 0483) with one input changed: no release."""
    def ev(self, st, n="0523", vars=None):
        pg = frame(n)
        return CB.evaluate(pg.payload, ctx_of(st), 7, pg, vars or {"floor": 7, "ap": st.ap})

    def st(self, **kw):
        _, snap2 = real_snapshots()
        st = state(kw.pop("ap", 1), **kw)
        st.flags[CB.FLAG] = snap2
        return st

    def test_two_ap_left_waits_for_the_last(self):            # [实录 0483 frame, AP 2] GR-EIGHT-LAST-AP
        st = self.st(ap=2)
        self.assertFalse(self.ev(st, "0483")["ok"])
        d = decide(st, "0483", 483)
        self.assertFalse(d.action is not None and d.action.kind == T.ActKind.OPEN_MOVE_PANEL
                         and getattr(d.pending, "target", None) == "小八界")

    def test_other_fog_is_not_the_spiral(self):
        for fog in ("red", "unknown", None):
            r = self.ev(self.st(fog=fog))
            self.assertFalse(r["ok"], fog)

    def test_outer_route_needs_bagua(self):                   # C01-57: committed outer uses first
        st = self.st()
        st.flags["orange_outer_moves"] = {"step": 440, "uses": {"小八界": 1}}
        self.assertIn("C01-57", self.ev(st)["why"])

    def test_floor3_cave_kept(self):                          # items.小八界 never_if floor 3
        self.assertFalse(self.ev(self.st(outer=3))["ok"])

    def test_no_snapshot_or_other_cave(self):
        st = state(1)
        self.assertFalse(self.ev(st)["ok"])                    # app restarted inside the cave: no entry view
        _, snap2 = real_snapshots()
        st.flags[CB.FLAG] = {**snap2, "entered_step": ENTERED - 100}
        self.assertFalse(self.ev(st)["ok"])

    def test_not_held_or_switch_off(self):
        self.assertEqual(self.ev(self.st(bagua=False))["why"], "")
        st = self.st()
        old = CB.CAVE_BAGUA_ON
        CB.CAVE_BAGUA_ON = False
        try:
            self.assertFalse(self.ev(st)["ok"])
            self.assertEqual(CB.track(frame("0523").payload, ctx_of(st), 7), {})
        finally:
            CB.CAVE_BAGUA_ON = old


class HandBuiltRows(unittest.TestCase):
    """[对照] hand-built closed rows (not recorded) for the topology gates."""
    def run_row(self, labels, edges, path_frames, ap_start=3):
        st = state(ap_start)
        st.floors["7"].ap_start = ap_start
        snap, why = CB.take_snapshot(row_view(labels, edges), ctx_of(st))
        if snap is None:
            return None, why
        for pos, ap in path_frames:
            st = state(ap)
            st.floors["7"].ap_start = ap_start
            st.flags[CB.FLAG] = snap
            v = row_view({c: lab for c, lab in labels.items()}, edges, player=pos)
            snap = CB.track(v, ctx_of(st), 7).get(f"flags.{CB.FLAG}", snap)
        st.flags[CB.FLAG] = snap
        pos = path_frames[-1][0]
        return CB.evaluate(row_view(labels, edges, player=pos), ctx_of(st), 7, None, {"floor": 7, "ap": st.ap}), ""

    def line(self, labels):
        cells = sorted(labels)
        return [(cells[i], cells[i + 1]) for i in range(len(cells) - 1)]

    def test_three_node_cave_never(self):
        labels = {(1, 0): "狭路相逢", (2, 0): "未知的诡秘", (3, 0): "未知的诡秘"}
        r, why = self.run_row(labels, self.line({(0, 0): "", **labels}), [((2, 0), 1)])
        self.assertIsNone(r)
        self.assertIn("3 个节点", why)

    def test_landing_in_walking_reach_walks(self):
        labels = {(1, 0): "狭路相逢", (2, 0): "狭路相逢", (3, 0): "未知的诡秘", (4, 0): "应急助力"}
        cells = {(0, 0): "", **labels}
        r, _ = self.run_row(labels, self.line(cells), [((2, 0), 1)])
        self.assertFalse(r["ok"])
        self.assertIn("走得到", r["why"])

    def test_high_value_neighbour_beats_unknown_landing(self):
        # (3,0) next to the player is a 狭路; the landing (5,0) is an unidentified 诡秘 (the other kinds do not fit the
        # 3 狭路 + 1 应急助力 composition) and has only empty neighbours
        labels = {(1, 0): "未知的诡秘", (3, 0): "狭路相逢", (5, 0): "未知的诡秘", (8, 0): "未知的诡秘"}
        cells = {(0, 0): "", (2, 0): "○", (4, 0): "○", (6, 0): "○", (7, 0): "○", **labels}
        edges = self.line(cells)
        st = state(3)
        wide = row_view({c: l for c, l in cells.items() if c != (0, 0)}, edges)
        self.assertIn("画面外", CB.closed_view(wide)[1])        # (9,0) would be off screen with the player at x 403
        snap, why = CB.take_snapshot(row_view({c: l for c, l in cells.items() if c != (0, 0)}, edges,
                                              player_xy=(200, 330)), ctx_of(st))
        self.assertIsNotNone(snap, why)
        seen = {(1, 0): "狭路相逢", (8, 0): "安全的角落"}
        snap = {**snap, "seen": {CB._key(c): l for c, l in seen.items()}}
        st = state(1)
        st.flags[CB.FLAG] = snap
        v = now_view(cells, edges, seen, {(0, 0), (1, 0)}, (2, 0), spacing=173, player_xy=(639, 336))
        v.zoomed = True
        r = CB.evaluate(v, ctx_of(st), 7, None, {"floor": 7, "ap": 1})
        self.assertFalse(r["ok"], r)
        self.assertEqual((r["landing"], r["kind"]), ((5, 0), "未知的诡秘"))
        self.assertLessEqual(r["hop"], r["walk"])

    def test_two_unlit_left_is_random(self):
        labels = {(1, 0): "未知的诡秘", (2, 0): "未知的诡秘", (4, 0): "未知的诡秘", (6, 0): "未知的诡秘"}
        cells = {(0, 0): "", (3, 0): "○", (5, 0): "○", **labels}
        st = state(3)
        snap, why = CB.take_snapshot(row_view({c: l for c, l in cells.items() if c != (0, 0)}, self.line(cells)),
                                     ctx_of(st))
        self.assertIsNotNone(snap, why)
        st = state(1)
        st.flags[CB.FLAG] = {**snap, "seen": {"1,0": "狭路相逢"}}
        v = now_view(cells, self.line(cells), {(1, 0): "狭路相逢"}, {(0, 0), (1, 0)}, (2, 0), spacing=173,
                     player_xy=(639, 336))
        v.zoomed = True
        r = CB.evaluate(v, ctx_of(st), 7, None, {"floor": 7, "ap": 1})
        self.assertFalse(r["ok"])
        self.assertIn("剩 2 个", r["why"])


if __name__ == "__main__":
    unittest.main()

"""A lone right-edge ○ after battle. Geometry only, no game or saved run."""
from copy import deepcopy
from unittest import TestCase

from bfpilot import state, types as T


def layout():
    # Column,row pairs of the 35 walking links on floor-4-08.
    links = """00-10 01-11 10-20 11-21 13-23 20-21 20-30 21-31 22-32 23-33
               24-34 30-40 31-32 31-41 32-42 33-34 33-43 40-41 40-50 41-42
               41-51 42-43 42-52 43-44 50-51 50-60 51-61 60-61 61-71 62-63
               62-72 63-64 70-71 71-72 72-73"""
    edges = [tuple(tuple(map(int,s)) for s in link.split("-")) for link in links.split()]
    cells = {c for edge in edges for c in edge}
    st = T.RunState(floor=4,target_ending="I",flags={"link_cov_f4":True})
    fm = state.ensure_floor(st,4,1347)
    fm.mapscanned = True
    fm.verified_cells, fm.verified_edges = sorted(cells), edges
    def rel(c):
        return c[0]-7,c[1]-3
    grid = T.GridMap(cells={rel(c):"○" for c in cells},
                     edges={T.sorted_edge(rel(a),rel(b)) for a,b in edges})
    grid.cells[(0,0)] = "★我"
    v = T.MapView(grid=grid,floor_grid=deepcopy(grid),player_xy=(992,442),spacing_px=101,
                  template="floor-4-08",template_fit="吻合",template_me=(7,3),
                  floor_rows=5,floor_cols=8,floor_node_count=32,offscreen_count=0)
    zoom = deepcopy(v)
    zoom.zoomed, zoom.offscreen_count = True,18
    zoom.spacing_px, zoom.player_xy = 173,(847,514)
    zoom.grid.cells[(2,-1)] = zoom.floor_grid.cells[(2,-1)] = "○"
    state._absorb_map(st,zoom,1448)
    return st,fm,v


class EdgeDot(TestCase):
    def test_second_complete_scan_matches_all_cells_and_links(self):
        st,fm,v = layout()
        self.assertEqual(len(fm.nodes),33)
        state._absorb_map(st,v,1449)
        self.assertEqual({n.cell for n in fm.nodes.values()},set(fm.verified_cells))
        self.assertEqual(set(fm.edges),set(fm.verified_edges))
        self.assertEqual((len(fm.nodes),len(fm.edges)),(32,35))

    def test_incomplete_or_conflicting_views_cannot_remove_a_node(self):
        for field,value in [("marker_missing",True),("zoomed",True),("zoom_incomplete",True),
                            ("panel_covers_map",True),("template_fit","基本吻合"),("offscreen_count",2),
                            ("template","黑潭三横道"),("separate_blocks",[((2,-1),)]),
                            ("player_xy",(1170,442)),("template_me",None)]:
            with self.subTest(field=field):
                st,fm,v = layout()
                setattr(v,field,value)
                state._absorb_map(st,v,1449)
                self.assertIn("9,2",fm.nodes)

    def test_do_not_discard_evidence_or_other_floor_types(self):
        for case in ("island","ending","cave","nonstandard","no_scan","no_edges","badge",
                     "visited","detail","fog","pending","extra_link","unread"):
            with self.subTest(case=case):
                st,fm,v = layout()
                n = fm.nodes["9,2"]
                if case == "island": st.flags["remnant_cells_f4"] = ["9,2"]
                if case == "ending": st.target_ending = "IV"
                if case == "cave":
                    st.floor = fm.floor = 7
                    st.floors["7"] = st.floors.pop("4")
                if case == "nonstandard": v.template = fm.template = "other"
                if case == "no_scan": fm.verified_cells.clear()
                if case == "no_edges": fm.verified_edges.clear()
                if case == "badge": n.badge = "兽头"
                if case == "visited": n.visited = True
                if case == "detail": n.detail = T.NodeDetail(name="命运所指")
                if case == "fog": n.kind,n.label = T.NodeKind.UNKNOWN_SECRET,"未知的诡秘"
                if case == "pending": n.pending_downgrade = "○"
                if case == "extra_link": fm.edges.append(((8,2),(9,2)))
                if case == "unread": v.grid.cells[(0,-1)] = "？"
                state._absorb_map(st,v,1449)
                self.assertIn("9,2",fm.nodes)

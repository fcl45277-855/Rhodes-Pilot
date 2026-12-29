"""Compare the coverage overlay and gameplay fit on artificial fog boundaries."""
from importlib.util import find_spec
import unittest

from recognition.scripts import arkinfo


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "recognition libraries required")
class Coverage(unittest.TestCase):
    def synthetic(self, zoom, reach):
        import numpy as np
        import cv2
        nodes = []
        mask = np.zeros((720, 1280), np.uint8)
        for i in range(-3, 4):
            for j in range(-2, 3):
                x, y = int(640+101*zoom*i), int(340+101*zoom*j)
                label = ("紧急作战" if (i,j) in ((0,0), (2,1)) else
                         "空节点" if (i+j) % 2 == 0 else "失与得")
                nodes.append(dict(ij=(i,j), x=x, y=y, label=label))
                if abs(i) + abs(j) <= reach:
                    cv2.circle(mask, (x,y), round(45*zoom), 255, -1)
        contour = cv2.morphologyEx(mask, cv2.MORPH_GRADIENT, np.ones((3,3), np.uint8))
        return cv2.cvtColor(contour, cv2.COLOR_GRAY2BGR), dict(nodes=nodes, zoom=zoom)

    def test_clipped_edges_alternative_sources_empty_tiles_and_zoom(self):
        for zoom, limit, count in ((1., None, 1121), (1., 805, 814), (.7, 805, 922), (1.25, None, 892)):
            image, m = self.synthetic(zoom, 2)
            a = arkinfo.utopia_cover(image, m, limit_x=limit)
            d = arkinfo.utopia_cover(image, m, limit_x=limit, detail=True)
            self.assertEqual(a, {k:d[k] for k in a})
            self.assertEqual((a["src"], a["reach"], a["score"]), ((0,0), 2, 1.0))
            self.assertEqual(len(a["nodes"]), 13)
            self.assertIn((-2,0), a["nodes"])
            self.assertEqual(len(d["cls"]), count)
            self.assertEqual(sum(map(len, d["hits"].values())), count)

    def test_three_steps_and_no_guess_when_source_missing(self):
        image, m = self.synthetic(.7, 3)
        a = arkinfo.utopia_cover(image, m)
        self.assertEqual((a["src"], a["reach"]), ((0,0), 3))
        self.assertIn((3,0), a["nodes"])
        for node in m["nodes"]:
            node["label"] = "空节点"
        self.assertIsNone(arkinfo.utopia_cover(image, m))
        self.assertIsNone(arkinfo.utopia_cover(image, dict(zoom=1., nodes=[])))

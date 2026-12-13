from pathlib import Path
import sys
import unittest

import numpy as np
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import natural_drift as drift
import outer_shrub_curve as curves


class NaturalDriftTests(unittest.TestCase):
    outer = [(0., 0., 0.), (16., 0., .15), (16., 10., 0.), (0., 10., 0.)]
    first = [(.05, 3), (4, 5), (11, 4), (16.65, 6)]

    def test_staggered_open_seams_and_tangent_junctions(self):
        result = drift.partition_bed(self.outer, [self.first, [(6, 10), (8, 7), (7, 4.5)]])
        self.assertEqual(len(result['faces']), 3)
        self.assertLess(unary_union(result['faces']).symmetric_difference(result['shape']).area, 1e-7)
        vertices = set(point[:2] for point in result['outer'])
        for seam in result['seams']:
            self.assertTrue({seam[0][:2], seam[-1][:2]}.issubset(vertices))
            vertices.update(point[:2] for point in seam)
            _, headings, turns, _ = curves._arcs(seam)
            kink = np.angle(np.exp(1j * (headings[:-2] + turns[:-2] - headings[1:-1])))
            self.assertLess(max(abs(kink)), 1e-7)

    def test_rejects_crossing_or_unplantable_cut(self):
        for cut in [[(7, 0), (9, 5), (10, 10)], [(0, .1), (7, .25), (16, .2)], [(8, 3), (5, 2)]]:
            with self.subTest(cut=cut), self.assertRaises(ValueError):
                drift.partition_bed(self.outer, [self.first, cut])

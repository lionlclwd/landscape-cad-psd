import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, box, mapping, shape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from lawn_space import site_beds
from outer_shrub_curve import sample_ring
from shrub_linework import build_group, cad_linework, write_project


def space(name, role, patch):
    return dict(id=name, role=role, geometry=mapping(patch))


def depth(bed, station):
    return LineString([(station, 0), (station, 30)]).intersection(bed).length


class SpatialEdgeTests(unittest.TestCase):
    def setUp(self):
        self.brief = json.loads((ROOT / 'references/lawn-space-example.json').read_text('utf8'))
        self.outer = self.brief['groups'][0]['outer']
        self.spaces = self.outer['lawn']['spaces']

    def draw(self):
        before = copy.deepcopy(self.brief)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'result.dxf'
            report = write_project(self.brief, path)[0]
            drawing = ezdxf.readfile(path)
        self.assertEqual(before, self.brief)
        audit = drawing.audit()
        self.assertFalse(audit.errors or audit.fixes)
        edge, = drawing.modelspace().query('LWPOLYLINE[layer=="SHRUB-EDGE"]')
        curve = report['outer_curve_audit']
        self.assertTrue(edge.closed)
        self.assertEqual(curve['status'], 'ok')
        self.assertLess(curve['max_free_kink_deg'], .001)
        self.assertEqual(len(curve['lawn']['spaces']), len(self.spaces) + 1)
        self.assertTrue(all(item['violation_m2'] == 0 for item in curve['lawn']['spaces']))
        json.dumps(report, allow_nan=False)
        return Polygon(sample_ring(edge.get_points('xyb'), .00002))

    def test_native_arcs_respect_seven_unequal_masses_without_free_points(self):
        bed = self.draw()
        self.assertTrue(bed.is_valid and shape(self.brief['plantable']).covers(bed))
        self.assertTrue(bed.disjoint(box(2, 15, 94, 27)))
        for item in self.spaces:
            patch = shape(item['geometry'])
            self.assertTrue(bed.covers(patch) if item['role'] == 'bed' else bed.disjoint(patch))
        widths = [depth(bed, station) for station in (12, 25, 42, 62, 72, 78, 87)]
        self.assertEqual(np.sign(np.diff(widths)).tolist(), [-1, 1, -1, 1, -1, 1])
        self.assertGreater(widths[2], max(widths[:2] + widths[3:]) + 3)

    def test_only_move_a_lawn_window_not_the_whole_border(self):
        del self.spaces[3:]
        first = self.draw()
        for coords in self.spaces[1]['geometry']['coordinates'][0]:
            coords[0] += 36
        moved = self.draw()
        self.assertGreater(depth(moved, 25.5) - depth(first, 25.5), 3.)
        self.assertGreater(depth(first, 61.5) - depth(moved, 61.5), 3.)
        for station in (12., 42., 87.):
            self.assertAlmostEqual(depth(first, station), depth(moved, station), delta=.3)

    def test_axis_affects_generation_not_only_post_check(self):
        self.outer['lawn']['depth_m'] = 10
        self.spaces[:] = [space('林下', 'bed', box(9, 6, 13, 8))]
        self.brief['lawn_axis'] = dict(points_m=[[27, 15], [48, 15]], width_m=18)
        bed = self.draw()
        self.assertTrue(bed.disjoint(box(27, 6, 48, 24)))
        self.assertGreater(depth(bed, 78), 9.)

    def test_unrelated_bed_cannot_occupy_grass_in_either_order(self):
        self.spaces[:] = [space('留草', 'lawn', box(43, 22, 49, 26))]
        self.brief.pop('lawn_axis')
        self.brief['groups'].append(dict(outer=mapping(box(42, 21, 62, 28)), widths_m=[]))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'existing.dxf'
            path.write_bytes(b'old')
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, '侵入.*留草'):
                    write_project(self.brief, path)
                self.assertEqual(path.read_bytes(), b'old')
                self.brief['groups'].reverse()

    def test_short_bank_and_incompatible_controls_are_not_silently_replaced(self):
        domain = box(0, 0, 15, 9)
        patch = Point(5, 1).buffer(.2)
        for spaces, error in [([], '非空'), ([space('1', 'bay', patch)], 'role'),
                              ([space('1', 'lawn', patch), space('2', 'bed', patch)], '冲突'),
                              ([space('1', 'lawn', patch)], '空间控线')]:
            outer = dict(frontage=[[1, 0], [5, 0], [9, 0]], lawn=dict(depth_m=2, spaces=spaces))
            with self.subTest(spaces=spaces), self.assertRaisesRegex(ValueError, error):
                build_group(domain, outer, [])

    def test_site_reaches_the_curb_and_exact_area_is_not_rejected(self):
        parcel = box(0, 0, 96, 40)
        along, back = np.eye(2)
        for role, patch in [('bed', box(0, 28, 96, 40)), ('lawn', box(0, 0, 96, 28))]:
            parts, _ = site_beds(parcel, .3, along, back, [space(role, role, patch)], .003)
            self.assertLess(parts[0].symmetric_difference(box(0, 28, 96, 40)).area, 1e-6)
        gate = box(24, 0, 34, 40)
        parts, _ = site_beds(parcel, .3, along, back, [space('草坪直达', 'lawn', gate)], .003)
        self.assertEqual(len(parts), 2)
        self.assertTrue(all(part.disjoint(gate) for part in parts))
        self.assertAlmostEqual(sum(part.area for part in parts), 1152, delta=.001)

    def test_rotated_surveys_preserve_shape_not_just_total_area(self):
        parcel = box(0, 0, 96, 40)
        controls = [('bed', Point(25, 22).buffer(2)), ('lawn', Point(67, 34).buffer(2))]
        origin = np.array([510000., 3228000.])
        for count in (0, 2):
            for angle in (0, 9, 45, 123):
                radians = np.deg2rad(angle)
                matrix = np.array([[np.cos(radians), np.sin(radians)], [-np.sin(radians), np.cos(radians)]])

                def rotate(patch):
                    return shapely.transform(patch, lambda points: points @ matrix + origin)

                spaces = [space(role, role, rotate(patch)) for role, patch in controls[:count]]
                parts, _ = site_beds(rotate(parcel), .35, *matrix, spaces, .003)
                actual = shapely.transform(shapely.union_all(parts), lambda points: (points - origin) @ matrix.T)
                if angle == 0:
                    expected = actual
                self.assertLess(expected.symmetric_difference(actual).area, 1e-4)
                self.assertLess(expected.hausdorff_distance(actual), 1e-4)

    def test_balancing_dense_controls_does_not_consume_the_grass_at_the_end(self):
        controls = [space(str(index), 'lawn' if index % 2 else 'bed', Point(4 + 8 * index, height).buffer(1.1))
                    for index, height in enumerate([8.8, 11.7, 8.7, 11.2, 8.1, 11.9])]
        parts, _ = site_beds(box(0, 0, 48, 20), .567, *np.eye(2), controls, .003)
        self.assertEqual(len(parts), 1)
        self.assertGreater(parts[0].bounds[1], 1.)
        self.assertAlmostEqual(parts[0].area, 48 * 20 * .567, delta=.001)

    def test_frontage_reverse_keeps_same_spatial_assignment(self):
        parcel = shape(self.brief['plantable'])
        self.outer['frontage'].reverse()
        group = build_group(parcel, self.outer, [1.1], divider_mode='auto')
        levels, joints = cad_linework(group, .003)
        self.assertTrue(joints)
        bed = Polygon(sample_ring(levels[0][0], .00002))
        self.assertEqual(group['outer_curve_audit']['status'], 'ok')
        self.assertGreater(depth(bed, 42.), 14.)
        self.assertLess(depth(bed, 78.), 3.)

import json
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
import numpy as np
from shapely.geometry import Point, Polygon, box, mapping, shape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import outer_shrub_curve as osc
import shrub_linework as sl


class LawnEdgeTests(unittest.TestCase):
    def setUp(self):
        self.brief = json.loads((ROOT / 'references/lawn-edge-example.json').read_text('utf8'))
        self.parcel = shape(self.brief['plantable'])
        self.front = self.brief['groups'][0]['outer']

    def test_two_banks_and_held_points_survive_dxf(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'edge.dxf'
            report = sl.write_project(self.brief, path)
            doc = ezdxf.readfile(path)
        self.assertFalse(doc.audit().has_errors)
        edges = doc.modelspace().query('LWPOLYLINE[layer=="SHRUB-EDGE"]')
        self.assertEqual(len(edges), 2)
        grass = self.parcel
        for entry, edge, record in zip(self.brief['groups'], edges, report):
            with self.subTest(side=entry['id']):
                audit = record['outer_curve_audit']
                self.assertEqual(audit['status'], 'ok')
                self.assertEqual(audit['style'], 'large_lawn')
                self.assertLess(audit['max_free_kink_deg'], .001)
                self.assertLess(audit['hard_edge_max_gap_mm'], .001)
                self.assertEqual(audit['inflections'], 2)
                self.assertEqual(len(audit['lawn']['stroke_lengths_m']), 3)
                self.assertTrue(edge.closed)
                boundary = Polygon(osc.sample_ring(edge.get_points('xyb'), .00005))
                self.assertTrue(boundary.is_valid and self.parcel.covers(boundary))
                grass = grass.difference(boundary)
                for role in ('shoulder', 'bay'):
                    mark = audit['lawn']['controls'][role]
                    point = Point(entry['outer']['free'][entry['outer']['lawn'][role]])
                    self.assertLessEqual(mark['error_m'], .2)
                    self.assertAlmostEqual(boundary.exterior.distance(point), mark['error_m'], delta=.00006)
                    self.assertLess(boundary.exterior.distance(Point(mark['xy_m'])), .00006)
        self.assertTrue(grass.covers(box(11, 13, 55, 27)))
        self.assertAlmostEqual(report[0]['lawn_axis']['open_patch_m2'], grass.area, delta=.03)
        self.assertAlmostEqual(report[0]['lawn_axis']['shoulder_stagger_m'], 35., delta=.1)
        self.assertGreater(report[0]['lawn_axis']['clear_width_m'], 14.)
        json.dumps(report, allow_nan=False)

    def test_tension_reduces_jumps_without_sacrificing_hard_edges(self):
        outer = dict(frontage=[[0, 9], [0, 23], [0, 39]], free=[
            [4, 10], [8, 14], [8.5, 18], [6, 22], [6, 25], [9, 29], [9, 33], [7, 37], [3, 38]])
        results = []
        for tension in (0, .85):
            group = sl.build_group(box(0, 0, 45, 45), dict(outer, lawn=dict(tension=tension)), [])
            sl.cad_linework(group, .003)
            audit = group['outer_curve_audit']
            self.assertEqual(audit['status'], 'ok')
            self.assertLess(audit['hard_edge_max_gap_mm'], .001)
            self.assertLessEqual(audit['drift_m'], group['profile']['max_drift_cap_m'])
            results.append(audit['lawn'])
        self.assertLess(results[1]['curvature_variation_per_m'], results[0]['curvature_variation_per_m'])

    def test_rotation_reversal_and_survey_origin(self):
        shift = np.array([510000., 3228000.])
        angle = .83
        matrix = np.array([[np.cos(angle), np.sin(angle)], [-np.sin(angle), np.cos(angle)]])
        rotated = dict(frontage=(np.array(self.front['frontage'][::-1]) @ matrix + shift).tolist(),
                       free=(np.array(self.front['free'][::-1]) @ matrix + shift).tolist(),
                       lawn=dict(shoulder=4, bay=2, tension=.8))
        domain = Polygon(np.array(self.parcel.exterior.coords) @ matrix + shift)
        group = sl.build_group(domain, rotated, [1.1], divider_mode='auto')
        levels, joins = sl.cad_linework(group, .003)
        self.assertTrue(joins)
        self.assertEqual(group['outer_curve_audit']['native_offset_count'], 1)
        self.assertEqual(group['outer_curve_audit']['status'], 'ok')
        axis = dict(points_m=(np.array([[0, 20], [66, 20]]) @ matrix + shift).tolist(), width_m=14)
        self.assertGreater(osc.audit_lawn_axis(axis, domain, [group])['clear_width_m'], 14.)
        measured = osc.audit_outer_ring_vertices(levels[0][0], domain_boundary=domain.boundary,
                                                  hard_edges=group['hard_edges'], profile=group['profile'])
        before = group['outer_curve_audit']['lawn']
        self.assertEqual(measured['lawn']['stroke_lengths_m'], before['stroke_lengths_m'])
        self.assertAlmostEqual(measured['lawn']['curvature_variation_per_m'], before['curvature_variation_per_m'], places=5)
        self.assertLess(before['controls']['shoulder']['error_m'], .02)

    def test_axis_rejects_local_pinch_and_opposed_shoulders_before_writing(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'old.dxf'
            path.write_bytes(b'old')
            self.brief['lawn_axis']['min_stagger_m'] = 38
            with self.assertRaisesRegex(ValueError, '错峰'):
                sl.write_project(self.brief, path)
            self.assertEqual(path.read_bytes(), b'old')
        axis = self.brief['lawn_axis']
        axis.pop('min_stagger_m')
        pinched = self.parcel.difference(box(26.231, 26.8, 26.234, 40))
        with self.assertRaisesRegex(ValueError, '净宽不足'):
            osc.audit_lawn_axis(axis, pinched, [])
        with self.assertRaisesRegex(ValueError, '切断'):
            osc.audit_lawn_axis(axis, self.parcel.difference(box(30, 15, 32, 23)), [])
        with self.assertRaisesRegex(ValueError, '切断'):
            osc.audit_lawn_axis(axis, self.parcel.difference(box(31, 15, 34, 23)), [])

    def test_shoulder_must_face_the_same_open_lawn(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'court.dxf'
            self.brief['protected'] = [mapping(box(0, 27.1, 66, 27.7))]
            with self.assertRaisesRegex(ValueError, '同一片草坪'):
                sl.write_project(self.brief, path)
            self.assertFalse(path.exists())
        groups = [sl.build_group(self.parcel, item['outer'], []) for item in self.brief['groups']]
        for group in groups:
            sl.cad_linework(group, .003)
        screened = self.parcel.difference(box(47, 27.5, 49, 28))
        with self.assertRaisesRegex(ValueError, '同一片草坪'):
            osc.audit_lawn_axis(self.brief['lawn_axis'], screened, groups)

    def test_no_false_shoulder_or_silent_downgrade(self):
        for options in [dict(tension=-.1), dict(tension=float('nan')), dict(shoulder=True), dict(bay=9),
                        dict(hold_m=0), dict(shoulder=3, bay=3), dict(shoulder=3), dict(tensoin=.5)]:
            with self.subTest(options=options), self.assertRaises(ValueError):
                sl.build_group(self.parcel, dict(self.front, lawn=options), [])
        for style in ('preserve', 'formal_block', 'garden_path'):
            with self.subTest(style=style), self.assertRaisesRegex(ValueError, 'outer.lawn'):
                sl.build_group(self.parcel, self.front, [], outer_style=style)
        with self.assertRaisesRegex(ValueError, '定稿'):
            sl.build_group(self.parcel, dict(vertices_xyb_m=[[2, 3, 1], [5, 3, 1]], lawn={}), [])
        with self.assertRaisesRegex(ValueError, '最小成片面积'):
            sl.build_group(self.parcel, self.front, [], min_component_area=self.parcel.area)

    def test_flat_ends_can_touch_a_curb_but_not_cut_a_corner(self):
        for angle in (0., .75):
            matrix = np.array([[np.cos(angle), np.sin(angle)], [-np.sin(angle), np.cos(angle)]])
            shift = np.array([510000., 3228000.])
            parcel = Polygon(np.asarray(self.parcel.exterior.coords) @ matrix + shift)
            for inset in (0., .0001, .01):
                points = np.array([[inset, 20], [66 - inset, 20]]) @ matrix + shift
                axis = dict(points_m=points.tolist(), width_m=18)
                result = osc.audit_lawn_axis(axis, parcel, [])
                self.assertAlmostEqual(result['clear_width_m'], 39.9995, places=4)
                wedge = Polygon(np.array([[0, 26], [0, 36], [6, 36]]) @ matrix + shift)
                with self.assertRaisesRegex(ValueError, '净宽不足'):
                    osc.audit_lawn_axis(axis, parcel.difference(wedge), [])

    def test_whole_strokes_expose_equal_waves_despite_unequal_cad_splits(self):
        lengths = np.array([1., 7., 3., 5., 6., 2.])
        rhythm = osc._lawn_rhythm(lengths * [.1, .1, -.1, -.1, .1, .1], lengths)
        self.assertTrue(rhythm['repeated_strokes'])
        self.assertEqual(rhythm['stroke_lengths_m'], [8., 8., 8.])
        self.assertEqual(rhythm['max_curvature_jump_per_m'], .2)
        self.assertFalse(osc._lawn_rhythm(lengths * .1, lengths)['repeated_strokes'])


if __name__ == '__main__':
    unittest.main()

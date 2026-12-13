import json
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
import numpy as np
import shapely
from shapely.geometry import Point, Polygon, box, mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import landscape_cli
import outer_shrub_curve as osc
import shrub_linework as sl


PARCEL = Polygon([(0, 5.4), (15, 4.8), (29, 4), (44, 4), (55, 4.8), (72, 4.8),
                  (72, 29), (69, 35), (59, 39), (12, 39), (3, 35), (0, 29)])
FRONTS = [
    dict(frontage=[[0, 9], [3, 35], [36.5, 39]], free=[
        [2.3, 9.5], [5.2, 11.6], [7.8, 14.9], [8.5, 18.1], [7.1, 21.1], [6.6, 24], [8.6, 26.5],
        [12.1, 27.7], [16, 27.3], [20.1, 25.4], [23.2, 25], [26, 26.2], [27.4, 29.1], [28.9, 32.3],
        [31.3, 35], [34.7, 37.4]]),
    dict(frontage=[[39.2, 4], [72, 4.8], [72, 22]], free=[
        [41.6, 5.15], [44.8, 8], [47.8, 10.3], [50.7, 10.9], [53.5, 10.2], [56.2, 9.2], [59.1, 9.3],
        [61.3, 10.9], [62.2, 13], [62.8, 16], [64.9, 18], [68.1, 18], [70.7, 20]]),
    dict(frontage=[[48.5, 39], [64, 37], [72, 25.5]], free=[
        [51, 38.45], [53.4, 36.8], [55.5, 34], [57.7, 32], [60.6, 31.45], [63.1, 32.05],
        [65.2, 31.8], [67.1, 30.1], [68.4, 27.9], [70.2, 26.4]]),
]
WIDTHS = [[1.35, 1.05], [1.2, .95], [1.05]]
RETURNS = [[1.12, .91], [1.04, .82], [.86]]


class OuterShrubCurveTests(unittest.TestCase):
    def test_three_frontages_three_scales(self):
        for style in ('large_lawn', 'natural', 'garden_path'):
            for index, front in enumerate(FRONTS):
                with self.subTest(style=style, group=index + 1):
                    group = sl.build_group(PARCEL, front, WIDTHS[index], return_radii=RETURNS[index],
                                           outer_style=style, divider_mode='auto', tolerance=.002)
                    levels, cuts = sl.cad_linework(group, .002)
                    report = group['outer_curve_audit']
                    self.assertEqual(report['mode'], 'designed')
                    self.assertEqual(report['issues'], [])
                    self.assertGreater(len(cuts), 1)
                    self.assertLessEqual(report['hard_edge_max_gap_mm'], 1.)
                    self.assertLess(report['max_free_kink_deg'], .001)
                    self.assertLessEqual(report['arcs_per_10m'], group['profile']['target_arcs_per_10m'][1])
                    self.assertLessEqual(report['inflections_per_10m'], group['profile']['target_inflections_per_10m_max'])
                    self.assertGreaterEqual(report['concave_to_convex_ratio'], group['profile']['concave_to_convex_ratio'])
                    self.assertEqual(report['native_offset_count'], len(WIDTHS[index]))
                    self.assertEqual(report['cad_arc_count'], sum(abs(vertex[2]) > 1e-9 for vertex in levels[0][0]))
                    self.assertLessEqual(report['max_pin_adjustment_mm'], .26)
                    self.assertLess(report['arc_count'], report['cad_arc_count'])
                    self.assertTrue(PARCEL.buffer(1e-8).covers(group['shrub']))
                    for depth, paths in enumerate(levels[1:]):
                        for path in paths:
                            inset = Polygon(osc.sample_ring(path))
                            parent = group['levels'][depth]
                            self.assertTrue(inset.is_valid and parent.contains(inset))
                            self.assertGreaterEqual(parent.boundary.distance(inset.boundary), WIDTHS[index][depth] - .001)
                            self.assertLess(osc.audit_outer_ring_vertices(path, domain_boundary=PARCEL.boundary)['max_free_kink_deg'], .01)

    def test_readback_preserves_shoulder_and_shared_cad_endpoints(self):
        brief = dict(plantable=mapping(PARCEL), groups=[dict(id=f'G{index + 1}', outer=front, widths_m=WIDTHS[index])
                                                      for index, front in enumerate(FRONTS)])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'brief.json'
            source.write_text(json.dumps(brief), encoding='utf8')
            payload = landscape_cli.call_tool('landscape_layered_planting', dict(
                brief=str(source), output=str(root / 'plan.dxf'), report=str(root / 'plan.json'), auto_dividers=True,
                outer_style='大草地', group_overrides={'G3': {'outer_style': '园路'}}))
            records = json.loads((root / 'plan.json').read_text('utf8'))
            doc = ezdxf.readfile(root / 'plan.dxf')
        self.assertFalse(doc.audit().has_errors)
        self.assertEqual(payload['outer_curve_summary']['designed_count'], 3)
        self.assertEqual(records[-1]['outer_curve_audit']['style'], 'garden_path')
        model = doc.modelspace()
        points = []
        for entity in model.query('LWPOLYLINE'):
            if entity.dxf.layer.startswith('SHRUB-'):
                self.assertTrue(entity.closed)
                points.extend(entity.get_points('xy'))
        edges = model.query('LWPOLYLINE[layer=="SHRUB-EDGE"]')
        self.assertEqual(len(edges), 3)
        for record, entity in zip(records, edges):
            measured = osc.audit_outer_ring_vertices(entity.get_points('xyb'), domain_boundary=PARCEL.boundary)
            audit = record['outer_curve_audit']
            self.assertEqual(measured['arc_count'], audit['cad_arc_count'])
            self.assertEqual(measured['inflections'], audit['inflections'])
            self.assertAlmostEqual(measured['perimeter_m'], audit['perimeter_m'], places=3)
            self.assertLess(measured['max_free_kink_deg'], .001)
        dividers = model.query('ARC[layer=="SHRUB-DIVIDER"]')
        self.assertGreater(len(dividers), 10)
        for cut in dividers:
            for point in (cut.start_point, cut.end_point):
                self.assertLess(np.linalg.norm(np.array(points) - [point.x, point.y], axis=1).min(), 1e-8)

    def test_preserve_source_and_concentric_formal_geometry(self):
        parcel = box(-50, -50, 50, 50)
        for name, row in sl.LIBRARY['outlines'].items():
            outer = dict(source=name, center=[0, 0], length=row['length_m'], width=row['width_m'])
            group = sl.build_group(parcel, outer, [])
            paths, _ = sl.cad_linework(group, .003)
            source = row['vertices_xyb_m']
            expected = source[:-1] if source[0][:2] == source[-1][:2] else source
            np.testing.assert_allclose(paths[0][0], expected, atol=1e-9)
        circle = dict(vertices_xyb_m=[[0, 0, 0], [0, 0, -1], [10, 0, -1], [0, 0, 0]])
        group = sl.build_group(parcel, circle, [1, .8], outer_style='formal_block')
        levels, _ = sl.cad_linework(group, .003)
        for level, radius in zip(levels, (5, 4, 3.2)):
            self.assertEqual(len(level[0]), 2)
            np.testing.assert_allclose(np.linalg.norm(osc.sample_ring(level[0]) - [5, 0], axis=1), radius, atol=1e-8)
        group = sl.build_group(parcel, [[0, 0], [10, 0], [10, 5], [0, 5]], [1], outer_style='formal_linear')
        levels, _ = sl.cad_linework(group, .003)
        self.assertTrue(all(len(level[0]) == 4 and not any(vertex[2] for vertex in level[0]) for level in levels))
        self.assertAlmostEqual(group['core'].area, 24.)

    def test_both_tangencies_and_closed_island(self):
        capsule = dict(vertices_xyb_m=[[0, 0, 0], [20, 0, 1], [20, 6, 0], [0, 6, 1]])
        group = sl.build_group(box(-10, 0, 60, 50), capsule, [1], outer_style='natural', outer_curb_join='smooth')
        sl.cad_linework(group, .003)
        self.assertEqual(group['outer_curve_audit']['curb_junction_deflections_deg'], [0., 0.])
        island = [[0, 2], [3, 0], [9, 1], [14, 0], [17, 3], [12, 7], [9, 6], [6, 7], [0, 6]]
        group = sl.build_group(box(-20, -20, 40, 30), island, [1, .8], outer_style='natural')
        sl.cad_linework(group, .003)
        audit = group['outer_curve_audit']
        self.assertEqual(audit['mode'], 'designed')
        self.assertIsNone(audit['hard_edge_max_gap_mm'])
        self.assertLess(audit['max_free_kink_deg'], .001)
        self.assertEqual(audit['native_offset_count'], 2)

    def test_large_survey_coordinates_prefer_viable_radii_over_fewer_spans(self):
        angles = np.linspace(0., 2 * np.pi, 32, endpoint=False)
        noise = np.random.default_rng(20261212).normal(size=(6, len(angles)))[-1]
        radii = 1 + .15 * np.cos(3 * angles + 5) + .035 * noise
        stations = np.stack([11 * radii * np.cos(angles), 3 * radii * np.sin(angles)], axis=1) + [510000, 3228000]
        group = sl.build_group(Polygon(stations).envelope.buffer(4), stations.tolist(), [.9, .8],
                               outer_style='large_lawn', divider_mode='auto')
        sl.cad_linework(group, .003)
        audit = group['outer_curve_audit']
        self.assertGreaterEqual(audit['min_convex_radius_m'], group['profile']['min_convex_radius_m'])
        self.assertEqual(audit['status'], 'ok')

    def test_residential_groups_keep_site_identity_and_area(self):
        stock = {name: dict(role='ground', source='测试') for name in ('麦冬', '茶梅', '栀子', '杜鹃')}
        groups = [dict(outer=front, widths_m=WIDTHS[index], return_radii_m=RETURNS[index],
                       auto_dividers=True, core_species='茶梅') for index, front in enumerate(FRONTS)]
        site = dict(id='R1', boundary=mapping(PARCEL), floor=list(stock), form='low', basis='园路侧',
                    outer_style='large_lawn', shrub_groups=groups)
        brief = dict(plantable=mapping(PARCEL), residential=dict(stock=stock), sites=[site])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'residential.dxf'
            result = sl.write_project(brief, path, shrub_linework_overrides={
                'group_overrides': {'R1-G3': {'outer_style': 'garden_path'}}})
            edges = ezdxf.readfile(path).modelspace().query('LWPOLYLINE[layer=="SHRUB-EDGE"]')
        self.assertEqual([edge.get_xdata('RESIDENTIAL_PLANTING')[1].value for edge in edges], [1, 2, 3])
        self.assertEqual(result['outer_curve_summary']['designed_count'], 3)
        record = result['sites'][0]
        self.assertLess(record['topology_error_m2'], 1e-5)
        self.assertEqual(record['shrub_groups'][2]['outer_curve_audit']['style'], 'garden_path')

    def test_uniform_wave_and_reversal_of_winding(self):
        vertices = [(0, 0, .2), (3, 0, -.2), (6, 0, .2), (9, 0, -.2), (12, 0, 0), (12, 5, 0), (0, 5, 0)]
        audit = osc.audit_outer_ring_vertices(vertices)
        self.assertTrue(audit['uniform_wave_warning'])
        self.assertEqual(audit['inflections'], 3)
        reversed_ring = [(*vertices[index][:2], -vertices[index - 1][2]) for index in reversed(range(len(vertices)))]
        reversed_audit = osc.audit_outer_ring_vertices(reversed_ring)
        self.assertEqual(audit.pop('curb_junction_deflections_deg'), reversed_audit.pop('curb_junction_deflections_deg')[::-1])
        self.assertEqual(audit, reversed_audit)

    def test_protected_hole_and_unbuildable_constraints_trigger_review(self):
        parcel = box(-1, -1, 20, 20).difference(box(5, 5, 7, 7))
        group = sl.build_group(parcel, mapping(box(1, 1, 14, 14)), [1], outer_style='garden_path')
        levels, _ = sl.cad_linework(group, .003)
        self.assertEqual(group['outer_curve_audit']['status'], 'review')
        self.assertEqual(len(levels[0]), 2)
        self.assertFalse(group['shrub'].covers(Point(6, 6)))
        with self.assertRaises(ValueError):
            sl.build_group(parcel, mapping(box(0, 0, 4, 4)), [], outer_style='wrong')
        with self.assertRaises(ValueError):
            sl.build_group(parcel, dict(vertices_xyb_m=[[0, 0, 0], [0, 0, 0]]), [])
        with self.assertRaises(ValueError):
            osc.split_at_pins([(0, 0, 1), (10, 0, 1)], [(5, 0)], .001)


if __name__ == '__main__':
    unittest.main()

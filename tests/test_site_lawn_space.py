import json
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
import numpy as np
import shapely
from shapely.affinity import scale
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box, mapping

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
from outer_shrub_curve import sample_ring
from planting_constraints import read_constraints
from shrub_linework import write_project
from shrub_sites import hosts, read_areas, site_groups, stock_table


def space(role, polygon, key=None):
    return dict(id=key or role, role=role, geometry=mapping(polygon))


def example(**changes):
    boundary = mapping(box(0, 0, 60, 20))
    site = dict(id="北林缘", scene="lawn_edge", light="sun", water="fresh", palette=["低植"],
                cover=.5, bearing_deg=0, view_from_m=[30, -5], boundary=boundary)
    site.update(changes)
    stock = {"低植": dict(source="试排", spacing_m=.8, height_m=.35, unit="丛", light=["sun"], water=["fresh"])}
    return dict(plantable=boundary, sites=[site], stock=stock)


def plan(brief):
    read_area, parcel, domain = read_areas(brief, ROOT)
    domain, controls = read_constraints(brief, read_area, domain)
    groups, report, _, _ = site_groups(brief, read_area, parcel, domain, stock_table(brief), .003, controls[1])
    json.dumps(report, allow_nan=False)
    return shapely.union_all([group["host"] for group in groups]), report["sites"][0]


class SiteLawnSpaceTests(unittest.TestCase):
    def test_empty_rectangles_do_not_get_a_stock_wave(self):
        for length in (24, 66, 115):
            with self.subTest(length=length):
                parts = hosts(box(0, 0, length, 20), "edge", .5, np.array([1., 0.]), np.array([0., 1.]),
                              np.random.default_rng(0), .003)
                planted = shapely.union_all(parts)
                self.assertLess(planted.symmetric_difference(box(0, 10, length, 20)).area, length*.003)
        planted, site = plan(example(view_from_m=[30, 25]))
        self.assertLess(planted.symmetric_difference(box(0, 0, 60, 10)).area, 60*.003)
        self.assertEqual(site["lawn_space"]["parts"][0]["spaces"], [])

    def test_moving_one_space_moves_the_edge_without_changing_cover(self):
        for role, bottom in (("bed", 7), ("lawn", 8)):
            with self.subTest(role=role):
                left = box(10, bottom, 15, bottom+5)
                right = box(45, bottom, 50, bottom+5)
                for required, other in ((left, right), (right, left)):
                    planted, site = plan(example(spaces=[space(role, required)]))
                    self.assertAlmostEqual(planted.area, 600., delta=.01)
                    used = planted if role == "bed" else box(0, 0, 60, 20).difference(planted)
                    self.assertLess(required.difference(used).area, 1e-6)
                    self.assertGreater(other.difference(used).area, 5.)
                    audit = site["lawn_space"]["parts"][0]
                    self.assertAlmostEqual(audit["target_m2"], 600.)
                    self.assertAlmostEqual(audit["planted_m2"], planted.area)
                    self.assertLess(audit["spaces"][0]["violation_m2"], 1e-6)

    def test_preexisting_opening_moves_edge_beyond_its_footprint(self):
        for center, opposite in ((14, 46), (46, 14)):
            opening = box(center-4, 0, center+4, 8)
            brief = example(scene="entrance")
            brief["sightlines"] = [dict(id="入口", mode="open", boundary=mapping(opening), source="底图")]
            planted, site = plan(brief)
            self.assertAlmostEqual(site["excluded_m2"], opening.area)
            self.assertAlmostEqual(planted.area, 568., delta=.01)
            self.assertLess(planted.intersection(box(center-1, 10.5, center+1, 12)).area, 1e-6)
            self.assertTrue(planted.covers(box(opposite-1, 10.5, opposite+1, 12)))

    def test_five_unequal_spaces_drive_turns_without_abrupt_kinks(self):
        controls = [space("bed", box(5, 8, 9, 14), "西树群"), space("lawn", box(14, 4, 18, 12), "入口"),
                    space("bed", box(22, 6, 29, 14), "主丛"), space("lawn", box(38, 8, 44, 13), "活动面"),
                    space("bed", box(52, 8, 54, 16), "收脚")]
        planted, site = plan(example(scene="sports_park", spaces=controls))
        self.assertEqual(len(site["lawn_space"]["parts"][0]["spaces"]), 5)
        self.assertAlmostEqual(planted.area, 600., delta=.01)
        depths = [planted.intersection(LineString([(station, 0), (station, 20)])).length
                  for station in (7, 16, 25, 41, 53)]
        self.assertEqual(np.sign(np.diff(depths)).tolist(), [-1, 1, -1, 1])
        ring = np.asarray(planted.exterior.coords[:-1])
        ring = np.roll(ring, -np.argmax(ring[:, 1]), axis=0)
        chords = np.diff(ring[ring[:, 1] < 20-1e-6], axis=0)
        headings = np.unwrap(np.arctan2(chords[:, 1], chords[:, 0]))
        self.assertLess(np.degrees(abs(np.diff(headings))).max(), 15.)

    def test_split_controls_open_and_low_are_preserved_in_saved_faces(self):
        planting = MultiPolygon([box(7, 8, 11, 13), box(47, 8, 53, 13)])
        lawn = box(16, 2, 24, 6)
        route, opening, low = box(28, 0, 32, 20), box(12, 0, 16, 7), box(4, 13, 15, 19)
        brief = example(spaces=[space("bed", planting), space("lawn", lawn)])
        brief.update(circulation=[dict(id="通道", kind="pedestrian", boundary=mapping(route), source="底图")],
                     sightlines=[dict(id="透景", mode="open", boundary=mapping(opening), source="底图"),
                                 dict(id="低植", mode="low", boundary=mapping(low), max_height_m=.4, source="剖面")])
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder)/"space.dxf"
            report = write_project(brief, destination)
            drawing = ezdxf.readfile(destination)
        json.dumps(report, allow_nan=False)
        audit = drawing.audit()
        self.assertFalse(audit.errors or audit.fixes)
        self.assertEqual(report["layout_status"], "ok")
        site = report["sites"][0]
        parts = site["lawn_space"]["parts"]
        self.assertEqual(len(parts), 2)
        entries = [item for part in parts for item in part["spaces"]]
        self.assertEqual(sorted(item["id"] for item in entries), ["bed", "bed", "lawn"])
        self.assertAlmostEqual(sum(item["area_m2"] for item in entries), planting.area+lawn.area)
        self.assertAlmostEqual(site["net_m2"], 1200-route.area-opening.area)
        faces = []
        for row in site["faces"]:
            loops = [[point[:2] for point in path.vertices] for path in drawing.entitydb[row["handle"]].paths]
            faces.append(Polygon(loops[0], loops[1:]))
        planted = shapely.union_all(faces)
        self.assertAlmostEqual(planted.area, site["net_m2"]*.5, delta=.01)
        self.assertAlmostEqual(planted.intersection(low).area, low.area)
        self.assertLess(planting.difference(planted).area, 1e-6)
        self.assertLess(planted.intersection(shapely.union_all([route, opening, lawn])).area, 1e-6)
        edges = drawing.modelspace().query('LWPOLYLINE[layer=="SHRUB-EDGE"]')
        self.assertTrue(edges and all(edge.closed for edge in edges))
        drawn = shapely.union_all([Polygon(sample_ring(edge.get_points("xyb"), .00005)) for edge in edges])
        self.assertLess(planting.difference(drawn).area, 1e-6)
        self.assertLess(drawn.intersection(shapely.union_all([route, opening, lawn])).area, 1e-6)

    def test_saved_arcs_hold_curved_site_boundary_and_registered_spaces(self):
        ellipse = scale(Point(30, 10).buffer(10, quad_segs=96), xfact=3, origin=(30, 10))
        for boundary, bed, lawn, arc_tol in (
                (ellipse, box(10, 8, 14, 12), box(45, 6, 49, 12), .003),
                (box(0, 0, 60, 20), box(5, 8, 9, 15), box(14, 5, 19, 13), .05)):
            with self.subTest(arc_tolerance_m=arc_tol), tempfile.TemporaryDirectory() as folder:
                brief = example(boundary=mapping(boundary), spaces=[space("bed", bed), space("lawn", lawn)])
                brief["arc_tolerance_m"] = arc_tol
                destination = Path(folder)/"edge.dxf"
                write_project(brief, destination)
                drawing = ezdxf.readfile(destination)
                edges = drawing.modelspace().query('LWPOLYLINE[layer=="SHRUB-EDGE"]')
                self.assertEqual(len(edges), 1)
                vertices = edges[0].get_points("xyb")
                self.assertTrue(edges[0].closed and any(point[2] for point in vertices))
                drawn = Polygon(sample_ring(vertices, .000005))
                self.assertTrue(drawn.is_valid)
                self.assertLess(drawn.difference(boundary).area, 1e-7)
                self.assertLess(bed.difference(drawn).area, 1e-7)
                self.assertLess(drawn.intersection(lawn).area, 1e-7)

    def test_no_silent_drop_on_wrong_scene_or_pending_inputs(self):
        controls = [space("bed", box(10, 8, 16, 12))]
        for changes in (dict(scene="street"), dict(scene="courtyard"), dict(scene="open"), dict(scene=None),
                        dict(cover=0), dict(light=None), dict(palette=[]), dict(spaces=None)):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "spaces"):
                plan(example(**{"spaces": controls, **changes}))
        brief = example(spaces=controls)
        del brief["sites"][0]["view_from_m"]
        with self.assertRaisesRegex(ValueError, "view_from_m"):
            plan(brief)
        with self.assertRaisesRegex(ValueError, "spaces"):
            plan(dict(example(spaces=controls), protected=[mapping(box(0, 0, 60, 20))]))

    def test_conflicts_area_and_cross_part_errors_stop_the_plan(self):
        shared = box(10, 8, 16, 12)
        for brief in (example(spaces=[space("bed", shared), space("lawn", shared)]),
                      example(spaces=[space("bed", box(0, 0, 55, 18))]),
                      example(cover=1, spaces=[space("lawn", shared)]),
                      example(spaces=[space("bed", box(-1, 8, 10, 10))])):
            with self.subTest(site=brief["sites"][0]), self.assertRaises(ValueError):
                plan(brief)
        for controls in ([space("lawn", shared), space("lawn", box(35, 4, 40, 7))],
                         [space("bed", box(22, 12, 36, 15))], [space("bed", box(29, 9, 31, 12))]):
            with self.subTest(controls=controls), self.assertRaises(ValueError):
                plan(dict(example(spaces=controls), protected=[mapping(box(28, 0, 32, 20))]))

    def test_after_height_split_unplantable_required_bed_cannot_pass(self):
        for width, cap in ((4, .2), (.2, .4)):
            patch = box(10, 12, 10+width, 16)
            brief = example(spaces=[space("bed", patch)])
            brief["sightlines"] = [dict(id="低植", mode="low", boundary=mapping(patch), max_height_m=cap, source="剖面")]
            with self.subTest(width=width), self.assertRaisesRegex(ValueError, "spaces"):
                plan(brief)

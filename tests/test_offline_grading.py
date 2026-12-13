import copy
import math
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
from ezdxf import path as cad_path
import numpy as np
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from concept_grading import Grade, Parcel, contours
from offline_grading import REFS, generate_option, parser, read_boundary, read_json, read_library, run, write_drawing
from ground_patterns import footprint, partition
from turtleback import NodedCurves, native_knots, value


class OfflineGrading(unittest.TestCase):
    def setUp(self):
        self.book=read_json(REFS/"planting-strata.json")
        self.profile=read_json(REFS/"zw-grading-options.json")["options"][0]
        self.site=Parcel(box(0,0,56,100))
        self.settings=dict(style="traditional_garden",mix="flower",interval=.2,scale=200,grid=.4,
                           trees=11,shrubs=9,balls=4)

    def test_layered_flower_border_and_paired_topiary_survive_dxf(self):
        r=generate_option(self.site,self.profile,self.book,self.settings)
        _,beds,zones,_,trees,middle,*_=r
        self.assertEqual((len(trees),len(middle)),(11,13))
        for bed in beds:
            children=[z for z in zones if z["bed"]==bed["id"]]
            self.assertLess(unary_union([c["shape"] for c in children]).symmetric_difference(bed["shape"]).area,1e-5)
            for z in children:
                self.assertAlmostEqual(z["shape"].area/bed["shape"].area,z["share"],places=5)
        balls=[t for t in middle if t["form"]=="ball"]
        for group in {t["group"] for t in balls}:
            a,b=[t for t in balls if t["group"]==group]
            self.assertAlmostEqual(math.dist(a["xy"],b["xy"]),a["crown_m"]+1,places=7)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"花境.dxf"
            write_drawing(path,self.site,r,self.profile,[],self.settings)
            m=ezdxf.readfile(path).modelspace()
            self.assertEqual(len(m.query('CIRCLE[layer=="TOPIARY"]')),4)
            self.assertEqual(len(m.query('HATCH[layer=="FLOWER-AREA"]')),len(zones))
            self.assertTrue(all(len({round(p[2],9) for p in e.control_points})==1 for e in m.query('SPLINE[layer=="CONTOUR"]')))

    def test_hole_and_designated_outlet(self):
        outer=box(0,0,24,30)
        island=box(9,8,15,18)
        parcel=Parcel(outer.difference(island))
        grade=Grade(parcel,dict(grade=.025,hills=[]))
        outlet=parcel.foot.tolist()
        audit=grade.grade_drainage([],step=.4,outlets=[outlet])
        self.assertGreater(audit["edge_exits"],0)
        self.assertGreaterEqual(audit["min_route_grade_percent"]["lawn"],1.)
        self.assertAlmostEqual(float(grade.z(outlet)),0)
        curves,_=contours(grade,.20)
        self.assertTrue(curves)
        for c in curves:
            line=LineString(c["xy"])
            self.assertFalse(line.intersects(island.buffer(-.001)))
            self.assertLess(c["z_error_m"],.003)
        self.assertLess(audit["edge_exits"],25)

    def test_reference_ground_forms_cover_the_measured_mass(self):
        bed = box(0, 0, 30, 12).difference(box(13, 4, 16, 6))
        axis, front = np.array([1., 0.]), np.array([0., -1.])
        for number in range(1, 10):
            with self.subTest(form=number):
                index = {}
                mass = footprint(bed, .66, axis, front, number, .0015, index)
                self.assertAlmostEqual(mass.area, .66*bed.area, places=4)
                faces = partition(mass, [("dark", 3), ("light", 2)], axis, front, number, .0015,
                                  index, 1., frontage=bed)
                self.assertEqual({role for role, _ in faces}, {"dark", "light"})
                self.assertAlmostEqual(sum(face.area for _, face in faces), mass.area, places=6)
                self.assertLess(unary_union([face for _, face in faces]).symmetric_difference(mass).area, 1e-6)
        bed = box(0, 0, 30, 12)
        mass = footprint(bed, .66, axis, front, 8, .0015, {})
        faces = partition(mass, [("dark", 3), ("light", 2)], axis, front, 8, .0015, {})
        core, = [face for role, face in faces if role == "dark"]
        self.assertGreater(core.distance(mass.boundary), .4)

    def test_cad_clipping_nodes_both_sides_of_shared_cubic(self):
        curve = np.array([[0.,0.], [2.,3.], [4.,3.], [6.,0.]])
        start, mid, end = [tuple(value(curve, t)) for t in (0., .5, 1.)]
        junction = tuple(.65*np.asarray(start) + .35*np.asarray(mid))
        main_edge = LineString([start, mid, end])
        clipped_edge = LineString([end, mid, junction])
        index = {(start,mid): (curve,0.,.5), (mid,start): (curve,.5,0.),
                 (mid,end): (curve,.5,1.), (end,mid): (curve,1.,.5)}
        noded = NodedCurves(index, [main_edge, clipped_edge])
        main = np.asarray(native_knots(main_edge, noded, closed=False)).reshape(-1,3,2)
        clipped = np.asarray(native_knots(clipped_edge, noded, closed=False)).reshape(-1,3,2)
        np.testing.assert_array_equal(main[1,1], junction)
        np.testing.assert_allclose(main[1,2], clipped[-1,0], atol=1e-12)
        np.testing.assert_allclose(main[-1,0], clipped[0,2], atol=1e-12)
        hard = LineString([junction, (.4,2.)])
        path = np.asarray(native_knots(hard, noded, closed=False)).reshape(-1,3,2)
        np.testing.assert_array_equal(path[:,0], path[:,1])
        np.testing.assert_array_equal(path[:,2], path[:,1])

    def test_named_flower_drifts_keep_species_and_takeoff_geometry(self):
        library = read_library(REFS/"planting-strata.json")
        scene = library["scenes"]["walk_blue"]
        settings = dict(self.settings, mix="walk_blue", ground_pattern=5)
        result = generate_option(self.site, self.profile, library, settings)
        _, beds, zones, joints, _, middle, *_ = result
        self.assertTrue(any(any(not np.allclose(k[:2], k[2:4]) for k in joint["knots"]) for joint in joints))
        names = {scene["matrix"], *(s for cluster in scene["clusters"] for s in cluster["species"])}
        for bed in beds:
            patches = [z for z in zones if z["bed"] == bed["id"]]
            self.assertEqual({z["species"] for z in patches}, names)
            self.assertLess(unary_union([z["shape"] for z in patches]).symmetric_difference(bed["shape"]).area, .001)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/"reference.dxf"
            write_drawing(target, self.site, result, self.profile, [], settings)
            doc = ezdxf.readfile(target)
            expected = {z["id"]: z["shape"].area for z in zones}
            for h in doc.modelspace().query('HATCH[layer=="FLOWER-AREA"]'):
                rings = list(cad_path.from_hatch(h))
                areas = [Polygon([(p.x,p.y) for p in ring.flattening(.001)]).area for ring in rings]
                self.assertAlmostEqual(areas[0]-sum(areas[1:]), expected.pop(h.get_xdata("LANDSCAPE")[0].value), places=6)
            self.assertFalse(expected)
            sheet = doc.layouts.get("G1-PLANT")
            labels = {e.get_xdata("LANDSCAPE")[0].value for e in sheet.query("TEXT") if e.has_xdata("LANDSCAPE")}
            self.assertTrue({m["id"] for m in middle if m["bed"] == "G1"} <= labels)
            self.assertEqual(len(sheet.query("DIMENSION")), 2)

    def test_zero_plants_single_species_and_retained_tree(self):
        self.settings.update(mix="single",trees=0,shrubs=0,balls=0)
        r=generate_option(self.site,self.profile,self.book,self.settings)
        self.assertEqual((len(r[1]),len(r[2]),r[3],r[4],r[5]),(5,5,[],[],[]))
        self.settings.update(trees=17,shrubs=10,balls=2)
        keep=[dict(id="old",xy=[30,64],diameter_m=8)]
        r=generate_option(self.site,self.profile,self.book,self.settings,keep)
        for t in r[4]+r[5]:
            self.assertGreaterEqual(math.dist(t["xy"],keep[0]["xy"]),4+t["crown_m"]/2+.30)

    def test_woodland_hatches_match_species_faces_at_an_entrance(self):
        site = Parcel(box(0, 0, 72, 39).difference(box(29, 0, 37, 11)))
        options = read_json(REFS / "zw-grading-options.json")
        profile = next(p for p in options["options"] if p["id"] == "lawn")
        settings = dict(self.settings, style=options["style"], basis_area_m2=options["basis_area_m2"],
                        mix="woodland", balls=0)
        result = generate_option(site, profile, self.book, settings)
        expected = {zone["id"]: zone["shape"] for zone in result[2]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "woodland.dxf"
            write_drawing(path, site, result, profile, [], settings)
            model = ezdxf.readfile(path).modelspace()
            for hatch in model.query('HATCH[layer=="GROUND-AREA"]'):
                zone = hatch.get_xdata("LANDSCAPE")[0].value
                # A DWG-to-text DXF round trip can round the last coordinate digits.
                rings = [[(float(f"{p.x:.15g}"), float(f"{p.y:.15g}")) for p in ring.flattening(.001)]
                         for ring in cad_path.from_hatch(hatch)]
                face = Polygon(rings[0], rings[1:])
                self.assertTrue(face.is_valid, zone)
                self.assertLess(face.symmetric_difference(expected.pop(zone)).area, 1e-6, zone)
        self.assertFalse(expected)

    def test_units_atomic_failure_and_unitless_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            file=folder/"site.dxf"
            doc=ezdxf.new()
            doc.units=0
            doc.layers.new("SITE")
            doc.modelspace().add_lwpolyline([(0,0),(56000,0),(56000,100000),(0,100000)],close=True,dxfattribs={"layer":"SITE"})
            doc.saveas(file)
            with self.assertRaises(ValueError):
                read_boundary(file,"SITE")
            parcel,*_=read_boundary(file,"SITE","mm")
            self.assertEqual(parcel.shape.area,5600)
            out=folder/"output"
            args=parser().parse_args([str(file),str(out),"--units","mm","--workers","2","--max-slope",".001"])
            with self.assertRaises(ValueError):
                run(args)
            self.assertFalse(out.exists())
            self.assertEqual(list(folder.glob(".grading-*")),[])


if __name__=="__main__":
    unittest.main()

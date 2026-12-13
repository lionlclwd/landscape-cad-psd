from collections import Counter
import copy
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
import numpy as np
import shapely
from shapely.geometry import Point, Polygon, box, mapping, shape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
from shrub_linework import write_project, write_with_report
from shrub_sites import stations, stock_table


class ShrubSiteTests(unittest.TestCase):
    def test_saved_plan_filters_local_height_and_accounts_for_every_station(self):
        brief = json.loads((ROOT/"references/shrub-site-example.json").read_text("utf8"))
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"plan.dxf"
            report = write_project(brief, out)
            doc = ezdxf.readfile(out)
        self.assertEqual(report["layout_status"], "ok")
        self.assertEqual(report["status"], "review")
        self.assertLess(report["unassigned_m2"], 1e-7)
        audit = doc.audit()
        self.assertFalse(audit.errors or audit.fixes)
        grouped = {}
        for station in doc.modelspace().query("INSERT"):
            key = station.get_xdata("SHRUB_PLANTING")[0].value
            grouped.setdefault(key, []).append(tuple(station.dxf.insert)[:2])
        excluded = [shape(m) for m in brief["protected"]]
        for record in report["analysis"]["circulation"]:
            for handle in record["handles"]:
                excluded.append(Polygon(doc.entitydb[handle].get_points("xy")))
        excluded.append(shape(brief["sightlines"][1]["boundary"]))
        excluded.append(Point(8,14).buffer(.6, quad_segs=32))
        excluded.append(shape(brief["sites"][2]["boundary"]))
        forbidden = shapely.union_all(excluded)
        low = shape(brief["sightlines"][0]["boundary"])
        low_planted = 0
        totals, parts = Counter(), []
        for site in report["sites"]:
            for face in site["faces"]:
                hatch = doc.entitydb[face["handle"]]
                loops = [[(x,y) for x,y,b in p.vertices] for p in hatch.paths]
                poly = Polygon(loops[0], loops[1:])
                parts.append(poly)
                self.assertLess(poly.intersection(forbidden).area, 1e-7)
                if poly.intersection(low).area > 1e-7:
                    self.assertLessEqual(face["height_m"], .42)
                    low_planted += face["placed"]
                centers = shapely.points(grouped.pop(face["handle"]))
                self.assertTrue(shapely.contains(poly, centers).all())
                step = face["spacing_m"]
                self.assertGreaterEqual(shapely.distance(poly.boundary, centers).min(), step/2-3e-8)
                pairs = shapely.STRtree(centers).query(centers, predicate="dwithin", distance=step-3e-8)
                self.assertTrue(np.array_equal(pairs[0], pairs[1]))
                self.assertEqual(len(centers), face["placed"])
                totals[face["species"]] += len(centers)
        self.assertFalse(grouped)
        self.assertGreater(low_planted, 0)
        self.assertEqual(totals, {r["species"]:r["placed"] for r in report["schedule"]})
        self.assertLess(sum(p.area for p in parts)-shapely.union_all(parts).area, 1e-7)
        analysis = report["analysis"]
        self.assertEqual([c["relation"] for c in analysis["crossings"]], ["at_grade"])
        self.assertTrue(analysis["trees"][0]["underplanting"])
        self.assertEqual(analysis["trees"][1]["route_checks"][0]["status"], "meets_given_clearance")
        self.assertTrue(all(x["length_m"] > 30 for x in analysis["circulation"]))
        samples = analysis["sightlines"][0]["samples"]
        self.assertTrue(all(not s["blocked_by"] and not s["unknown"] for s in samples))
        self.assertAlmostEqual(samples[1]["sight_z_m"], .875)

    def test_sight_section_canopy_season_and_minimum_density_shortfall(self):
        bounds = mapping(box(0,0,10,4))
        b = dict(plantable=bounds, sites=[dict(id="S",boundary=bounds,scene="street",palette=["苗"],
                 water="fresh",light="sun",season_focus=["autumn"])],
                 stock={"苗":dict(source="项目表",spacing_m=.9,height_m=.6,unit="株",light=["sun"],
                                water=["fresh"],density_rule="minimum")},
                 trees=[dict(id="T",species="槭",xy_m=[5,2],crown_m=3,height_m=5,crown_base_m=2.5,
                             ground_z_m=0,source="树表",seasons={"autumn":"色叶"})],
                 sightlines=[dict(id="V",mode="low",max_height_m=1,boundary=bounds,source="剖面",
                          section=dict(eye_xyz_m=[0,2,3],target_xyz_m=[10,2,3],
                              samples=[dict(t=.1,ground_z_m=0),dict(t=.5,ground_z_m=0),
                                       dict(t=.9,ground_z_m=0,obstacle_top_z_m=4)]))])
        with tempfile.TemporaryDirectory() as tmp:
            r = write_project(b,Path(tmp)/"s.dxf")
        samples = r["analysis"]["sightlines"][0]["samples"]
        self.assertEqual([s["blocked_by"] for s in samples],[[],["T"],["落地遮挡物"]])
        site = r["sites"][0]
        self.assertEqual(site["season_gaps"],[])
        self.assertEqual(site["canopy_seasons"]["autumn"],{"T":"色叶"})
        self.assertTrue(any("最低密度" in i for i in site["issues"]))
        self.assertEqual(r["status"],"review")

    def test_area_density_one_row_and_project_stock_authority(self):
        rows = stock_table({"stock":{"苗A":dict(density_m2=4, grid="staggered", unit="丛", source="表 6")}})
        step = rows["苗A"]["spacing_m"]
        self.assertAlmostEqual(step, math.sqrt(2/(4*math.sqrt(3))))
        self.assertGreaterEqual(len(stations(box(0,0,10,step), rows["苗A"])), 17)
        self.assertFalse(len(stations(box(0,0,10,step-.001), rows["苗A"])))
        unit_box = mapping(box(0,0,4,4))
        site = dict(id="Z", boundary=unit_box, scene="street", light="part", water="fresh")
        b = dict(plantable=unit_box, sites=[site], stock={"A":dict(source="表 A",light=["part"],water=["fresh"],
                 spacing_m=.45,height_m=.3,scenes=["street"],unit="株",seasons={"spring":"春花"})})
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"plan.dxf"
            site.update(season_focus=["winter"])
            report = write_project(b,out)
            self.assertEqual(report["sites"][0]["season_gaps"],["winter"])
            self.assertEqual([r["species"] for r in report["schedule"]], ["A"])
            site.update(water="wet")
            report = write_project(b,out)
            self.assertEqual(report["schedule"], [])
            self.assertTrue(report["sites"][0]["issues"])
            before = out.read_bytes()
            with self.assertRaises(ValueError):
                write_project(dict(b, sites=[site,dict(site,id="B")]),out)
            self.assertEqual(before, out.read_bytes())

    def test_cad_handles_mm_hatch_hole_and_distinct_traffic_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            cad = ezdxf.new("R2013"); cad.units = 4
            hatch = cad.modelspace().add_hatch()
            hatch.paths.add_polyline_path([(0,0),(8000,0),(8000,6000),(0,6000)],is_closed=True,flags=1)
            hatch.paths.add_polyline_path([(1000,1000),(2000,1000),(2000,2000),(1000,2000)],is_closed=True,flags=0)
            cad.saveas(path/"input.dxf")
            handle = hatch.dxf.handle
            site = dict(id="A",scene="street",light="sun",water="fresh",boundary=handle)
            b = dict(cad="input.dxf",plantable=handle,sites=[site],circulation=[
                dict(id="人",kind="pedestrian",level="地面",line_m=[[0,3],[8,3]],width_m=1,source="通道"),
                dict(id="车",kind="vehicle",level="桥面",boundary=mapping(box(4,0,5,6)),
                     exclude_planting=False,source="高架桥面")])
            report = write_project(b,path/"out.dxf",base_dir=path)
            self.assertAlmostEqual(report["net_m2"],39.)
            self.assertEqual(report["analysis"]["crossings"][0]["relation"],"different_levels")
            self.assertFalse(report["analysis"]["review"])

    def test_open_unassigned_pending_and_multiple_overlapping_caps(self):
        full = mapping(box(0,0,20,6))
        site = dict(id="B",scene="street",boundary=mapping(box(0,0,16,6)),light="part",water="fresh")
        b = dict(plantable=full,sites=[site],sightlines=[
            dict(id="宽",mode="low",max_height_m=.45,boundary=mapping(box(0,0,10,6)),source="剖面一"),
            dict(id="严",mode="low",max_height_m=.21,boundary=mapping(box(4,0,8,6)),source="剖面二")])
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"limits.dxf"
            r = write_project(b,out)
            self.assertAlmostEqual(r["unassigned_m2"],24.)
            self.assertTrue(any("严" in msg for msg in r["sites"][0]["issues"]))
            d = ezdxf.readfile(out)
            self.assertFalse(any(box(4,0,8,6).contains(Point(tuple(e.dxf.insert)[:2])) for e in d.modelspace().query("INSERT")))
            changed = copy.deepcopy(b)
            changed["sites"][0].update(scene="woodland")
            self.assertIn("主视点",write_project(changed,out)["sites"][0]["issues"][0])

    def test_fixed_groups_keep_their_shape_and_accept_measured_stock(self):
        geom = mapping(box(0,0,4,2))
        b = dict(plantable=geom,groups=[dict(id="老组团",outer=geom,widths_m=[],outer_radius_m=0,
                 core_species="毛鹃")],stock={"毛鹃":dict(unit="株",source="实排简报",density_m2=16,grid="square")})
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)/"legacy.dxf"
            report=write_project(b,out)
            doc=ezdxf.readfile(out)
        f=report[0]["faces"][0]
        self.assertEqual(f["theoretical"],128)
        self.assertEqual(f["placed"],len(doc.modelspace().query("INSERT")))
        self.assertEqual(f["placed"],128)
        self.assertEqual(doc.entitydb[f["handle"]].get_xdata("SHRUB_SPECIES")[0].value,"毛鹃")

    def test_failed_cad_publish_restores_companion_schedule(self):
        geom = mapping(box(0,0,2,2))
        brief = dict(plantable=geom, sites=[dict(id="留白",scene="open",boundary=geom)])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            dest = folder/"occupied.dxf"
            dest.mkdir()
            old = folder/"schedule.json"
            old.write_bytes(b'{"previous":true}')
            with self.assertRaises(OSError):
                write_with_report(brief, dest, old, folder)
            self.assertTrue(dest.is_dir())
            self.assertEqual(old.read_bytes(), b'{"previous":true}')

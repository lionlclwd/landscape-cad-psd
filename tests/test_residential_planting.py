import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
from shapely.geometry import Point, box, mapping
from shapely.ops import unary_union

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
from shrub_linework import write_project
from shrub_sites import read_areas


class ResidentialPlantingTests(unittest.TestCase):
    def test_open_line_network_keeps_only_evidenced_soil_and_its_hole(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = ezdxf.new("R2013", units=6)
            m = doc.modelspace()
            handles = []
            for boundary in (box(0,0,9,8), box(9,0,15,8), box(2,2,4,4)):
                points = list(boundary.exterior.coords)
                handles.extend(m.add_line(a,b).dxf.handle for a,b in zip(points,points[1:]))
            doc.saveas(Path(tmp)/"base.dxf")
            brief = dict(cad="base.dxf", plantable=dict(edges=handles,seeds_m=[[1,1]],snap_m=.001))
            _, _, land = read_areas(brief, Path(tmp))
        self.assertEqual(land.area, 68)
        self.assertFalse(land.covers(Point(3,3)))
        self.assertFalse(land.covers(Point(10,3)))

    def test_disconnected_frontages_estimate_per_parcel_and_preserve_clear_lawn(self):
        a,b,c = box(0,0,6,3),box(17,0,23,3),box(7,0,16,3)
        brief = dict(plantable=mapping(unary_union([a,b,c])), residential=dict(stock={
            "花乔":dict(role="small",source="样例苗木表",crown_m=2,soil_radius_m=.4),
            "草":dict(role="ground",source="样例草坪表")}), sites=[
            dict(id="宅前",form="frontage",basis="两个单元门边的独立窄带",
                 boundary=mapping(unary_union([a,b])),woody_palette=["花乔"],
                 guide_m=[[0,1.5],[23,1.5]],spacing_m=6,floor=["草"]),
            dict(id="开口",form="open",basis="中央草坪通视面",boundary=mapping(c),floor=["草"])])
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"frontages.dxf"
            report=write_project(brief,out)
            doc=ezdxf.readfile(out)
            self.assertEqual(report["status"],"ok")
            circles=list(doc.modelspace().query('CIRCLE[layer=="小乔木"]'))
            centers=[Point(e.dxf.center.x,e.dxf.center.y) for e in circles]
            self.assertEqual([sum(p.contains(pt) for pt in centers) for p in (a,b,c)],[1,1,0])
            self.assertAlmostEqual(report["unassigned_m2"],0)
            brief["sites"][0]["wood"]={"花乔":2}
            result=write_project(brief,out)
            self.assertEqual(sum(len(r["trees"]) for r in result["sites"]),2)
            brief["sites"][0]["wood"]={}
            result=write_project(brief,out)
            self.assertEqual(result["status"],"review")
            self.assertEqual(sum(bool(r["issues"]) for r in result["sites"]),2)

    def test_balls_and_excluded_soil_cannot_fulfill_a_tree_target(self):
        a,b = box(0,0,8,8),box(10,0,18,8)
        brief=dict(plantable=mapping(unary_union([a,b])),protected=[mapping(b)],residential=dict(stock={
            "球":dict(role="ball",source="校样",crown_m=1,soil_radius_m=.3),
            "树":dict(role="upper",source="校样",crown_m=3,soil_radius_m=.5),
            "地被":dict(role="ground",source="校样")}),sites=[
                dict(id="肩",form="grove",basis="树丛",wood={"球":2},floor=["地被"],boundary=mapping(a)),
                dict(id="退让",form="grove",basis="原方案树位",wood={"树":1},floor=["地被"],boundary=mapping(b))])
        with tempfile.TemporaryDirectory() as tmp:
            report=write_project(brief,Path(tmp)/"review.dxf")
        self.assertEqual(report["status"],"review")
        self.assertEqual(report["sites"][0]["counts"],{"ball":2})
        self.assertTrue(all(site["issues"] for site in report["sites"]))

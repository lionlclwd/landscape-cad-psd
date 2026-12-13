from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
from shapely.geometry import Point, box
from shapely.ops import unary_union

SKILL=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SKILL/"scripts"))
from construction_planting import grounds
from ground_relations import construction_faces, contours_on_print_sheet, ground_contours, tree_ground
from planting_design import design_planting, resolve_settings, ring_shape
from surveyed_terrain import section_profile, surface
from terrain_from_controls import from_controls


class ConstructionTests(unittest.TestCase):
    def test_original_closed_open_and_invalid(self):
        model=ezdxf.new().modelspace()
        good=model.add_lwpolyline([(0,0),(10,0),(10,10),(0,10),(0,0)])
        bad=model.add_lwpolyline([(20,0),(30,10),(20,10),(30,0)],close=True)
        opened=model.add_lwpolyline([(40,0),(42,1),(44,0)])
        hatch=model.add_hatch()
        for ring in (box(50,0,60,10).exterior,box(54,4,56,6).exterior):
            hatch.paths.add_polyline_path(list(ring.coords)[:-1],is_closed=True)
        rows,issues=grounds(model,{"ground_layer":"0","model_to_m":1})
        faces=construction_faces(rows)
        self.assertEqual(set(faces),{good.dxf.handle,hatch.dxf.handle})
        self.assertEqual(faces[hatch.dxf.handle].area,96)
        self.assertEqual(issues,[bad.dxf.handle])
        self.assertFalse(next(r for r in rows if r["handle"]==opened.dxf.handle)["fill"])

    def test_centre_membership_and_crown_spill(self):
        faces={"A":box(0,0,10,10).difference(box(2,2,4,4)),"B":box(10,0,20,10)}
        result=tree_ground(faces,[("edge",(10,5),1),("near",(9.7,5),1),("hole",(3,3),.2),("outer",(20,5),.5)])
        plants=result["plants"]
        self.assertEqual(plants["edge"]["center_faces"],["A","B"])
        self.assertEqual(plants["near"]["center_faces"],["A"])
        self.assertEqual(set(plants["near"]["crown_m2"]),{"A","B"})
        self.assertEqual(plants["hole"],dict(location="outside",center_faces=[],crown_m2={}))
        self.assertEqual(plants["outer"]["location"],"boundary")

    def test_contours_cut_once_and_keep_hole(self):
        terrain=dict(unit="m",project_sha256="P",contours=[dict(xy=[(-1,5),(21,5)],z_m=3)])
        p=box(0,0,10,10).difference(box(4,3,6,7))
        cells={"A":p,"B":box(10,0,20,10)}
        lines=ground_contours(terrain,"P",cells)
        self.assertEqual([r["xy"] for r in lines],[[[0,5],[4,5]],[[6,5],[20,5]]])
        with self.assertRaisesRegex(ValueError,"same project"):
            ground_contours(terrain,"other",cells)
        with self.assertRaises(ValueError):
            ground_contours(dict(terrain,unit="mm"),"P",cells)
        self.assertEqual(ground_contours(terrain,"P",{"elsewhere":box(90,90,100,100)}),[])
        transform=[[3,0,2],[0,-3,40]]
        display=[dict(name=h,loops=[[(2+3*x,40-3*y) for x,y in r.coords] for r in (f.exterior,*f.interiors)]) for h,f in cells.items()]
        with tempfile.TemporaryDirectory() as temp:
            file=Path(temp)/"clipped.png"
            layer,paths,rec=contours_on_print_sheet(terrain,"P",display,transform,(80,50),file,"FFFFFF")
            self.assertTrue(file.exists())
            self.assertEqual(len(rec),len(lines))
            for actual,expected in zip(rec,lines):
                self.assertEqual(actual["source"],expected["source"])
                self.assertEqual(actual["z_m"],expected["z_m"])
                for p,q in zip(actual["xy"],expected["xy"]):
                    self.assertLess(Point(p).distance(Point(q)),1e-12)
            for p,q in zip(paths[1]["lines"][0],[(20,25),(62,25)]):
                self.assertLess(Point(p).distance(Point(q)),1e-12)
            self.assertEqual(layer["left"],2)

    def test_triangle_limits_slope_and_plateau(self):
        xyz={"a":(0,0,0),"b":(6,0,2),"c":(0,6,2),"d":(6,6,2)}
        tr=[["a","b","c"],["b","d","c"]]
        tin=surface(xyz,tr,1,breaklines=[["b","c"]])
        self.assertEqual([r["z_m"] for r in tin["contours"]],[1,2])
        self.assertIsNone(tin["triangles"][1]["downhill"])
        self.assertAlmostEqual(section_profile(tin,"a","d")["distance_z"][-1][1],2)
        with self.assertRaisesRegex(ValueError,"breakline"):
            surface(xyz,tr,1,breaklines=[["a","d"]])
        with self.assertRaisesRegex(ValueError,"excluded"):
            surface(xyz,tr,1,excluded=[list(box(2,2,3,3).exterior.coords)])
        with self.assertRaisesRegex(ValueError,"unsurveyed"):
            section_profile(surface(xyz,tr[:1],1),"a","d")

    def test_new_centres_on_chosen_ground_and_original_in_place(self):
        outer=box(0,0,80,60)
        obstacle=box(35,15,42,40)
        row=dict(name="B",loops=[list(outer.exterior.coords),list(obstacle.exterior.coords)])
        options=dict(tree_count=12,ground_cover=.65,tree_ground_species=["麦冬"],tier_ratio=[0,0,1],
                     mix={"low":{"紫薇":1},"ground":{"麦冬":1,"苔草":1}},seed=8)
        cfg=resolve_settings(options,"terrain_narrative",scale=200)
        original=[dict(handle="A",center=[38,22],r=2)]
        def run(settings):
            return design_planting({"site":[row],"planting":[row]},original,outer.bounds,1,settings)
        plan=run(cfg)
        available=unary_union([ring_shape(r["loops"]) for r in plan["ground"] if r["species"]=="麦冬"])
        self.assertEqual(len(plan["trees"]),12)
        for t in plan["trees"]:
            self.assertTrue(available.contains(Point(t["center"])))
            self.assertGreaterEqual(obstacle.distance(Point(t["center"])),t["r"]+cfg["setback_m"])
        self.assertEqual(plan["tree_ground"]["plants"]["A"]["location"],"outside")
        self.assertEqual(original[0]["center"],[38,22])
        self.assertEqual(run(dict(cfg,tree_count=0))["trees"],[])
        with self.assertRaisesRegex(ValueError,"capacity"):
            run(dict(cfg,ground_cover=0))
        with self.assertRaisesRegex(ValueError,"tree_ground_species"):
            resolve_settings(dict(options,tree_ground_species=["荷花"]),"terrain_narrative",scale=200)

    def test_wall_keeps_both_terraces_and_decimal_ridge_level(self):
        pts={"a":(0,0,.2),"b":(4,0,.6),"c":(0,4,.6),"b2":(4,0,2.2),"c2":(0,4,2.2),"d":(4,4,2.6)}
        cfg=dict(project_sha256="fixture",unit="m",kind="design",datum="Project zero",crs="Local axes",
                 interval_m=.2,points={h:dict(xyz=p,source="Section A") for h,p in pts.items()},
                 zones=[dict(triangles=[["a","b","c"]]),dict(triangles=[["c2","b2","d"]])])
        result=from_controls(cfg,"fixture")
        z={round(v["z_m"],1) for v in result["contours"]}
        self.assertIn(.6,z)
        self.assertIn(2.2,z)
        self.assertFalse(any(.6<v<2.2 for v in z))
        self.assertEqual(result["area_m2"],16)
        with self.assertRaisesRegex(ValueError,"overlap"):
            from_controls(dict(cfg,zones=cfg["zones"]+[cfg["zones"][0]]),"fixture")


if __name__=="__main__":
    unittest.main()

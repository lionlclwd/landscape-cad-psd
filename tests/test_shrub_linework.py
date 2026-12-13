import math
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
import numpy as np
from ezdxf.path import make_path
from shapely.geometry import LineString, Point, Polygon, box, mapping
from shapely.ops import unary_union

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from shrub_linework import LIBRARY, Stroke, build_group, frontage_outline, write_project


class ShrubLineworkTests(unittest.TestCase):
    def test_hole_protected_strip_shared_joints_and_disjoint_fills(self):
        parcel=Polygon([(0,0),(35,0),(35,22),(0,22)],holes=[[(13,7),(16,7),(16,10),(13,10)]])
        protected=box(0,0,2,22)
        domain=parcel.difference(protected)
        outer=[(-3,6),(2,3),(9,4),(16,3),(21,6),(22,11),(18,15),(11,14),(7,16),(1,13)]
        marks=[dict(band=b,at=t,sagitta=.14 if b==1 else -.10) for b,ts in
               [(1,(.09,.36,.63,.85)),(2,(.18,.47,.73))] for t in ts]
        widths=[1.2,.9]
        group=build_group(domain,outer,widths,marks,outer_radius=0,return_radii=[0,0],
                          min_component_area=0,min_component_width=0)
        brief=dict(plantable=mapping(parcel),protected=[mapping(protected)],groups=[
            dict(outer=outer,widths_m=widths,dividers=marks,outer_radius_m=0,return_radii_m=[0,0],
                 min_component_area_m2=0,min_component_width_m=0)])
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"result.dxf"
            write_project(brief,path)
            doc=ezdxf.readfile(path)
        self.assertEqual(doc.units,6)
        audit=doc.audit()
        self.assertFalse(audit.errors or audit.fixes)
        fills=[]
        for h in doc.modelspace().query("HATCH"):
            self.assertTrue(doc.layers.get(h.dxf.layer).is_off())
            rings=[[(x,y) for x,y,_ in loop.vertices] for loop in h.paths]
            fills.append(Polygon(rings[0],rings[1:]))
        self.assertLess(unary_union(fills).symmetric_difference(group["shrub"]).area,1e-8)
        self.assertLess(sum(p.area for p in fills)-unary_union(fills).area,1e-8)
        rim_nodes=[]
        for i,curves in enumerate(group["levels"]):
            name="SHRUB-EDGE" if i==0 else f"SHRUB-OFFSET-{i}"
            exported=list(doc.modelspace().query(f'LWPOLYLINE[layer=="{name}"]'))
            rim_nodes.append([Point(x,y) for e in exported for x,y in e.get_points("xy")])
            traces=[LineString([(v.x,v.y) for v in make_path(e).flattening(.0002,segments=10)]) for e in exported]
            self.assertLess(unary_union(traces).hausdorff_distance(curves.boundary),.004)
        arcs=list(doc.modelspace().query("ARC"))
        # The hole splits the inner belt. A lone crosscut on its closed component would
        # leave the same planting face on both sides, so it must not become a species ARC.
        self.assertEqual(len(arcs),6)
        self.assertEqual(len(arcs)+len(group["skipped"]),len(marks))
        self.assertIn("同一品种面",group["skipped"][0][1])
        for e,s in zip(arcs,group["dividers"]):
            left,right=s.between
            self.assertNotEqual(group["sector_indices"][s.band][left],group["sector_indices"][s.band][right])
            body=LineString([(p.x,p.y) for p in e.flattening(.0001)])
            self.assertTrue(group["bands"][s.band].buffer(.0003).covers(body))
            for endpoint,level in [(s.a,s.band),(s.b,s.band+1)]:
                q=Point(endpoint)
                self.assertLess(min(q.distance(v) for v in rim_nodes[level]),1e-7)
                self.assertLess(min(q.distance(Point(body.coords[i])) for i in (0,-1)),1e-7)
        for i,b in enumerate(group["bands"]):
            self.assertLess(unary_union(group["parts"][i]).symmetric_difference(b).area,1e-8)

    def test_offset_distance_and_separate_species_in_each_ring(self):
        outer=dict(source="long_island",center=[20,20],length=26,width=13,angle=24)
        marks=[dict(band=b,at=t,sagitta=.13) for b,ts in [(1,(.08,.37,.71)),(2,(.22,.49,.82))] for t in ts]
        g=build_group(box(-5,-5,45,45),outer,[1.2,.9],marks,outer_radius=0,return_radii=[0,0],
                      min_component_area=0,min_component_width=0)
        self.assertEqual(list(map(len,g["parts"])),[3,3])
        for i,d in [(1,1.2),(2,2.1)]:
            for t in np.linspace(.035,.965,35):
                point=g["levels"][i].exterior.interpolate(t,normalized=True)
                self.assertAlmostEqual(g["shrub"].boundary.distance(point),d,delta=.003)

    def test_measured_outline_transfer_keeps_curve_after_rotation_and_scale(self):
        for name,row in LIBRARY["outlines"].items():
            master=Stroke.build(dict(source=name,center=[0,0],length=row["length_m"],width=row["width_m"]),.002)
            p=Stroke.build(dict(source=name,center=[510000,3228000],length=row["length_m"]*1.7,
                                width=row["width_m"]*.8,angle=37),.002)
            self.assertAlmostEqual(p.surface.area/master.surface.area,1.7*.8,delta=.001)
            self.assertTrue(p.outline.is_ring and p.surface.is_valid)

    def test_retire_small_offset_and_keep_last_plantable_core(self):
        parcel=box(0,0,22,12).union(box(22,3,30,5)).union(box(30,1,36,7))
        brief=dict(plantable=mapping(parcel),groups=[dict(outer=mapping(parcel),widths_m=[1.5,1.3,1.2,1.2,1.2],
            outer_radius_m=.85,return_radii_m=[1]*5,min_component_area_m2=7,min_component_width_m=2.1,
            dividers=[dict(band=5,at=[10,5])],core_species="南天竹")])
        with tempfile.TemporaryDirectory() as temp:
            out=Path(temp)/"rounded.dxf"
            info=write_project(brief,out)[0]
            doc=ezdxf.readfile(out)
        self.assertLess(info["actual_offsets"],5)
        self.assertTrue(info["merged_components"])
        self.assertEqual(len(info["skipped"]),1)
        core=list(doc.modelspace().query('HATCH[layer=="FILL-CORE"]'))
        self.assertEqual(len(core),1)
        self.assertEqual(core[0].get_xdata("SHRUB_SPECIES")[0].value,"南天竹")
        for e in doc.modelspace().query("LWPOLYLINE"):
            if e.dxf.layer=="SITE":continue
            self.assertTrue(e.closed)
            xy=np.asarray(e.get_points("xyb"))
            chord=np.roll(xy[:,:2],-1,axis=0)-xy[:,:2]
            direction=np.arctan2(chord[:,1],chord[:,0])
            half=2*np.arctan(xy[:,2])
            gap=np.angle(np.exp(1j*(direction-half-np.roll(direction+half,1))))
            self.assertLess(np.abs(np.degrees(gap)).max(),.01)
            pts=make_path(e).flattening(.0005,segments=6)
            p=Polygon([(v.x,v.y) for v in pts])
            self.assertTrue(p.is_valid and p.area>=7 and not p.buffer(-1.05).is_empty)
            self.assertLess(p.difference(parcel).area,.00001)

    def test_frontage_runs_through_selected_corner_and_protects_notch(self):
        parcel=Polygon([(0,0),(30,0),(30,20),(16,20),(16,12),(11,12),(11,20),(0,20)])
        outer=dict(frontage=[[0,12],[11,12],[30,12]],free=[[4,8],[9,6],[18,7],[24,5],[28,8]])
        raw=frontage_outline(parcel,outer,.003)
        self.assertTrue(raw.boundary.covers(LineString([(11,12),(16,12)])))
        result=build_group(parcel,outer,[1.3,.95],[dict(band=1,at=[5,8]),dict(band=1,at=[24,5])])
        self.assertLess(result["shrub"].difference(parcel).area,1e-7)
        self.assertGreater(result["shrub"].boundary.distance(Point(11,12)),.03)
        self.assertTrue(result["core"].is_valid and result["core"].area>6)
        faces=[p for band in result["parts"] for p in band]+[result["core"]]
        self.assertLess(unary_union(faces).symmetric_difference(result["shrub"]).area,1e-6)

    def test_only_mother_retains_both_bends_of_registered_wall_in_saved_cad(self):
        parcel=Polygon([(0,0),(30,0),(30,20),(16,20),(16,12),(11,12),(11,20),(0,20)])
        wall=LineString([(11,20),(11,12),(16,12),(16,20)])
        brief=dict(plantable=mapping(parcel),wall_edges=[mapping(wall)],groups=[dict(
            outer=dict(frontage=[[0,12],[11,12],[30,12]],free=[[4,8],[9,6],[18,7],[24,5],[28,8]]),
            widths_m=[1.3,.95],dividers=[dict(band=1,at=[4,8]),dict(band=1,at=[24,5])])])
        with tempfile.TemporaryDirectory() as temp:
            out=Path(temp)/"wall.dxf"
            write_project(brief,out)
            doc=ezdxf.readfile(out)
        q=doc.modelspace()
        edge=q.query('LWPOLYLINE[layer=="SHRUB-EDGE"]')[0]
        path=LineString([(p.x,p.y) for p in make_path(edge).flattening(.0002,segments=8)])
        self.assertLess(max(path.distance(wall.interpolate(t,normalized=True)) for t in np.linspace(0,1,321)),1e-7)
        for e in q.query("LWPOLYLINE"):
            if e.dxf.layer=="SITE":continue
            xy=np.asarray(e.get_points("xyb"))
            chord=np.roll(xy[:,:2],-1,axis=0)-xy[:,:2]
            direction=np.arctan2(chord[:,1],chord[:,0])
            half=2*np.arctan(xy[:,2])
            gap=np.abs(np.degrees(np.angle(np.exp(1j*(direction-half-np.roll(direction+half,1))))))
            if e.dxf.layer=="SHRUB-EDGE":
                for pt in wall.coords:
                    j=int(np.linalg.norm(xy[:,:2]-pt,axis=1).argmin())
                    self.assertLess(np.linalg.norm(xy[j,:2]-pt),1e-7)
                    self.assertAlmostEqual(gap[j],90,delta=.3)
                    gap[j]=0
            self.assertLess(gap.max(),.05)


if __name__=="__main__":
    unittest.main()

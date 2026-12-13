from collections import Counter
from itertools import combinations
import json
import math
from pathlib import Path
import sys
import unittest

import numpy as np
import shapely
from shapely.geometry import Point, box
from shapely.affinity import rotate

SKILL=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SKILL/"scripts"))
from planting_design import (SEASONS, design_planting, eligible_beds, palette_crowns, project_settings,
                             resolve_settings, ring_shape, set_season, visible_crowns)
from trained_plan_assets import bind_crowns, crown_image, rendered_crown, resolve_library
from style_asset_cases import ground_palette
from turtleback import PROFILES, cubic_controls, flatten_knots, value, velocity


def rectangle(name, bounds):
    return dict(name=name,loops=[list(box(*bounds).exterior.coords)[:-1]])


class PlantingTests(unittest.TestCase):
    frame=[0,0,100,80]
    geometry={"site":[rectangle("S",frame)], "fields":[rectangle("A",frame),rectangle("B",[70,0,110,80])],
              "paving":[rectangle("R",[44,0,52,80])], "extra":[rectangle("E",[80,55,95,75])]}
    geometry["site"][0]["loops"]+=rectangle("hole",[10,15,24,36])["loops"]
    fixed=[dict(handle="FAB",center=[64,30],r=6)]
    brief=SKILL/"references/xincheng-print.json"
    cfg=json.loads(brief.read_text("utf8"))

    def design(self, **options):
        options={"beds":["A","B"],"tree_count":40,"tier_ratio":[5,3,2],**options}
        settings=resolve_settings(options,"lush_realistic_park")
        return design_planting(self.geometry,self.fixed,self.frame,1,settings)

    def test_geometry_quota_and_coverage(self):
        plan=self.design()
        beds=eligible_beds(self.geometry,plan["settings"],self.frame)
        self.assertEqual(plan["tier_counts"],dict(high=20,mid=12,low=8))
        expected=box(*self.frame).difference(box(10,15,24,36)).difference(box(44,0,52,80)).difference(box(80,55,95,75))
        self.assertAlmostEqual(plan["bed_area_m2"],expected.area)
        self.assertAlmostEqual(plan["ground_area_m2"]/expected.area,.5,places=5)
        for t in plan["trees"]:
            p=Point(t["center"])
            self.assertTrue(beds[t["bed"]].contains(p))
            self.assertGreaterEqual(p.distance(expected.boundary),t["r"]+.4-1e-8)
        for a,b in combinations(plan["trees"]+self.fixed,2):
            self.assertGreaterEqual(math.dist(a["center"],b["center"]),a["r"]+b["r"]+.6)
        for row in plan["ground"]:
            self.assertLess(ring_shape(row["loops"]).difference(expected).area,.00001)
        self.assertEqual(Counter(t["species"] for t in plan["trees"] if t["tier"]=="high"),{"香樟":12,"银杏":8})

    def test_counts_density_zero_and_limits(self):
        self.assertEqual(self.design(cad_display="reference",tree_count=0,ground_cover=0)["visible_tree_count"],0)
        self.assertEqual(self.design(tree_count=0,ground_cover=1)["visible_tree_count"],1)
        for fraction in (0,.2,.85,1):
            p=self.design(ground_cover=fraction)
            self.assertAlmostEqual(p["ground_area_m2"]/p["bed_area_m2"],fraction,places=5)
        for options in (dict(tree_count=50000),dict(beds=["R"]),dict(beds=[]),dict(tree_count=-1),
                        dict(tier_ratio=[0,0,0]),dict(tint_strength=.4)):
            with self.subTest(options=options),self.assertRaises(ValueError):
                self.design(**options)
        tight=dict(site=[rectangle("S",[0,0,2,100])],fields=[rectangle("F",[0,0,2,100])])
        with self.assertRaisesRegex(ValueError,"placed 0 of 1"):
            design_planting(tight,[],[0,0,2,100],1,resolve_settings(dict(beds=["F"],tree_count=1),"lush_realistic_park"))
        for name in ("pale_editorial","lush_realistic_park"):
            s=resolve_settings(dict(beds=["A"]),"unused",{"axis_composition":{"site_domain":name}})
            p=design_planting(self.geometry,[],self.frame,1,s)
            self.assertEqual(len(p["trees"]),round(p["bed_area_m2"]*s["trees_per_ha"]/10000))

    def test_positions_and_seasons(self):
        p=self.design(seed=729)
        self.assertEqual(p,self.design(seed=729))
        self.assertNotEqual(p["trees"][0]["center"],self.design(seed=730)["trees"][0]["center"])
        layout=[(t["handle"],t["center"],t["r"],t["species"]) for t in p["trees"]]
        for season in SEASONS:
            set_season(p,season)
            self.assertEqual(layout,[(t["handle"],t["center"],t["r"],t["species"]) for t in p["trees"]])
        with self.assertRaises(ValueError):
            self.design(seasonal_bindings={"winter":{"银杏":"#994400"}})
        with self.assertRaises(ValueError):
            self.design(seasonal_bindings={"winter":{"麦冬":"water_hex"}})
        with self.assertRaises(ValueError):
            self.design(species={"银杏":{"colors":{"autumn":"DAB34D"}}})

    @unittest.skipUnless((SKILL.parent / '分析成果/植物素材/assets.json').is_file(), "Requires the optional project reference assets")
    def test_all_style_sources_and_four_seasons(self):
        profiles=json.loads((SKILL/"references/style-profiles.json").read_text("utf8"))["profiles"]
        for profile in profiles:
            with self.subTest(profile=profile["id"]):
                s=project_settings(dict(style=profile["id"],beds=["A"],tree_count=24),self.cfg,self.brief,None)
                p=design_planting(self.geometry,[],self.frame,1,s)
                by_season={}
                for season in SEASONS:
                    set_season(p,season)
                    by_season[season]=[t["style_asset_id"] for t in p["trees"]]
                    self.assertTrue(set(by_season[season])<=palette_crowns(s))
                    for g in p["ground"]:
                        self.assertEqual(g["color"],s["style_palette"]["swatches"][g["color_role"]])
                        if not s["style_palette"]["asset_case"]["sheet"]:
                            self.assertEqual(g["color"],profile["render_preset"][g["color_role"]])
                self.assertEqual(by_season["spring"],by_season["winter"])
                self.assertEqual(by_season["autumn"]!=by_season["summer"],bool(s["style_palette"]["autumn_accents"]))

    @unittest.skipUnless((SKILL.parent / '分析成果/植物素材/assets.json').is_file(), "Requires the optional project reference assets")
    def test_recipe_axes_and_individual_original_pixels(self):
        recipe={"axis_composition":{"site_domain":"lush_realistic_park","render_medium":"watercolor-depth"},
                "palette_overrides":{"sites":"000000","planting":"FFFFFF"}}
        s=project_settings(dict(beds=["A"],tree_count=7),self.cfg,self.brief,recipe)
        self.assertEqual((s["style"],s["style_palette"]["profile"]),("lush_realistic_park","watercolor-depth"))
        profiles=json.loads((SKILL/"references/style-profiles.json").read_text("utf8"))["profiles"]
        medium=next(p for p in profiles if p["id"]=="watercolor-depth")["render_preset"]
        self.assertEqual(s["style_palette"]["swatches"],ground_palette(s["style_palette"]["asset_case"],medium,separate=True)[0])
        self.assertNotEqual(s['style_palette']['swatches']['planting_hex'],s['style_palette']['swatches']['site_base_hex'])
        with self.assertRaisesRegex(ValueError,"conflicts"):
            project_settings({"style":"traditional_garden"},self.cfg,self.brief,recipe)
        accent=s["style_palette"]["large_crowns"][0]
        s["seasonal_bindings"]={"winter":{"银杏":accent,"麦冬":"site_base_hex"}}
        s["cad_species"]={"FAB":"银杏"}
        p=design_planting(self.geometry,self.fixed,self.frame,1,s)
        set_season(p,"winter")
        rows=visible_crowns(p,[dict(t) for t in self.fixed])
        library=resolve_library(self.brief,self.cfg,palette_crowns(s))
        bind_crowns(rows,self.cfg,library,Path("."))
        self.assertEqual(rows[0]["asset_id"],accent)
        for t in rows:
            clean=crown_image(library["crowns"][t["asset_id"]]["file"],t["diameter"],t["turn"])
            self.assertEqual(rendered_crown(t).tobytes(),clean.tobytes())
        self.assertTrue(all(g["color"]==s["style_palette"]["swatches"]["site_base_hex"]
                            for g in p["ground"] if g["species"]=="麦冬"))

    def test_turtleback_continuity_area_and_clipped_native_handles(self):
        for variant in PROFILES:
            curves=cubic_controls(variant)
            for a,b in zip(curves,np.roll(curves,-1,axis=0)):
                np.testing.assert_allclose(a[3],b[0])
                np.testing.assert_allclose(velocity(a,1),velocity(b,0),atol=1e-12)
                np.testing.assert_allclose(np.diff(a,n=2,axis=0)[1],np.diff(b,n=2,axis=0)[0],atol=1e-12)
            samples=np.vstack([value(c,np.arange(96)[:,None]/96) for c in curves])
            self.assertTrue(shapely.Polygon(samples).is_valid)
            edges=np.roll(samples,-1,axis=0)-samples
            self.assertTrue(np.all(samples[:,0]*edges[:,1]-samples[:,1]*edges[:,0]>0))
        p=self.design(tree_count=0,ground_cover=.38,arch_variant="double_shoulder")
        self.assertGreater(sum(1 for g in p["ground"] for r in g["bezier_loops"] for k in r if k[:2]!=k[2:4]),0)
        beds=eligible_beds(self.geometry,p["settings"],self.frame)
        by_species=Counter()
        for g in p["ground"]:
            native=ring_shape([flatten_knots(k,.001) for k in g["bezier_loops"]])
            self.assertLess(native.difference(beds[g["bed"]]).area,.01)
            self.assertGreaterEqual(g["area_m2"],4)
            by_species[g["species"]]+=g["area_m2"]
        self.assertAlmostEqual(by_species["麦冬"]/p["ground_area_m2"],.6,places=6)

    def test_groves_follow_rotated_frontage(self):
        def rotated_item(name,bounds):
            p=rotate(box(*bounds),32,origin=(0,0))
            return dict(name=name,loops=[list(p.exterior.coords)[:-1]])
        g=dict(site=[rotated_item("S",[-10,-10,130,55])],fields=[rotated_item("F",[0,0,120,45])],
               paving=[rotated_item("upper",[0,46,120,49]),rotated_item("lower",[0,-3,120,-1])])
        def draw(ref):
            s=resolve_settings(dict(beds=["F"],tree_count=22,grove_strength=1,
                    bed_layout={"F":{"scene":"woodland","frontage_id":ref}}),"lush_realistic_park")
            return design_planting(g,[],[-100,-100,200,200],1,s)
        a,b=draw("upper"),draw("lower")
        self.assertLess(np.dot(a["groves"][0]["toward_front"],b["groves"][0]["toward_front"]),-.98)
        np.testing.assert_allclose(a["groves"][0]["tangent"],[math.cos(math.radians(32)),math.sin(math.radians(32))],atol=.01)
        groups={t["grove"] for t in a["trees"]}
        self.assertGreater(sum(len({t["tier"] for t in a["trees"] if t["grove"]==i})>=2 for i in groups),1)
        self.assertEqual(a["groves"][0]["arch_variant"],"double_shoulder")

    def test_stock_grade_quotas_diameters_and_separate_maturity(self):
        args=dict(tree_count=18,tier_ratio=[1,0,0],mix={"high":{"香樟":1}},cad_display="reference")
        schedule={"香樟":[{"ref":"AK14","weight":2},{"ref":"AK07","weight":1}]}
        p=self.design(**args,stock_schedule=schedule)
        self.assertEqual(Counter((t["stock_grade"],2*t["r"]) for t in p["trees"]),{("AK14",4.75):12,("AK07",5.5):6})
        with self.assertRaisesRegex(ValueError,"mature"):
            self.design(**args,stock_schedule=schedule,crown_stage="mature")
        project={"香樟":[dict(label="A1",source="项目苗木表第1行",crown_m=3.2,height_m=5.8,
                             mature_crown_m=8,mature_source="项目远期冠幅表第1行")]}
        mature=self.design(**args,stock_schedule=project,crown_stage="mature")
        self.assertTrue(all(t["r"]==4 for t in mature["trees"]))
        self.assertEqual(mature["stock_lots"][0]["source_kind"],"project")
        self.assertEqual(mature["stock_lots"][0]["planting_crown_m"],3.2)
        for a,b in combinations(mature["trees"],2):
            self.assertGreaterEqual(math.dist(a["center"],b["center"]),8.6)
        for schedule in ({"香樟":[{"ref":"AK12"}]},{"香樟":[{"label":"A","crown_m":2,"height_m":4}]}):
            with self.assertRaises(ValueError):
                self.design(**args,stock_schedule=schedule)
        with self.assertRaisesRegex(ValueError,"榉树.*stock_schedule"):
            self.design(mix={"mid":{"榉树":1}})

    def test_reviewed_project_rows_control_species_grades_and_local_counts(self):
        def grade(label, n, crown):
            return dict(label=label, source="L-01 " + label, height_m=7, crown_m=crown, count=n)
        schedule = {"朴树": [grade("A", 1, 5), grade("B", 2, 3.5), grade("C", 0, 6)],
                    "桂花": [grade("D", 2, 3)]}
        options = dict(beds=["A"], stock_schedule=schedule, species={"朴树": {"tier": "high"}}, ground_cover=0)
        def plan(**extra):
            s = resolve_settings({**options, **extra}, "waterfront_ecological")
            return design_planting(self.geometry, self.fixed, self.frame, 1, s)
        p = plan()
        self.assertEqual(p["settings"]["stock_basis"], "project")
        self.assertEqual(Counter((t["species"], t["stock_grade"], 2*t["r"]) for t in p["trees"]),
                         {("朴树", "A", 5): 1, ("朴树", "B", 3.5): 2, ("桂花", "D", 3): 2})
        self.assertEqual({g["source_kind"] for g in p["stock_lots"]}, {"project"})
        weighted = {"桂花": [dict(label="桂-1", source="本项目第5行", crown_m=3, height_m=6, weight=1)]}
        self.assertEqual({t["species"] for t in plan(stock_schedule=weighted, tree_count=5)["trees"]}, {"桂花"})
        for extra in [dict(tree_count=7), dict(mix={"high": {"银杏": 1}}),
                      dict(stock_schedule={**schedule, "香樟": [{"ref": "AK14"}]}),
                      dict(stock_schedule={}, stock_basis="project"), dict(stock_basis="unresolved"),
                      dict(stock_schedule={"朴树": [grade("A", 1, 5), dict(label="B", source="表2", crown_m=3, height_m=5)]})]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                plan(**extra)
        p = plan(stock_schedule={}, stock_basis="native", species={}, tree_count=6)
        self.assertEqual({g["source_kind"] for g in p["stock_lots"]}, {"case"})
        self.assertTrue(all(g["stock_grade"].startswith("AK") for g in p["stock_lots"]))

    @unittest.skipUnless((SKILL.parent / '分析成果/植物素材/assets.json').is_file(), "Requires the optional project reference assets")
    def test_presentation_crown_scale_preserves_stock_and_center_across_seasons(self):
        opts = dict(tree_count=3, tier_ratio=[1,0,0], mix={"high":{"香樟":1}}, cad_species={"FAB":"香樟"})
        plain = self.design(**opts)
        display = {"species":{"香樟":1.12}, "trees":{"FAB":.92,"P000002":.94}}
        tuned = self.design(**opts, crown_display_scale=display)
        self.assertEqual(plain["stock_lots"], tuned["stock_lots"])
        for a,b in zip(plain["trees"],tuned["trees"]):
            self.assertEqual((a["r"],a["center"],a["crown_m"]),(b["r"],b["center"],b["crown_m"]))
        library = resolve_library(self.brief,self.cfg,palette_crowns(tuned["settings"]))
        for season in ("summer","winter"):
            set_season(tuned,season)
            rows = visible_crowns(tuned,[dict(t) for t in self.fixed])
            bind_crowns(rows,self.cfg,library,Path("."))
            self.assertEqual([r["symbol_scale"] for r in rows],[.92,1.12,.94,1.12])
            for r in rows:
                d = round(2*r["r"]*r["symbol_scale"])
                self.assertEqual(r["diameter"],d)
                self.assertEqual((r["left"],r["top"]),tuple(round(v-d/2) for v in r["center"]))
        for bad in ({"trees":{"missing":1.1}},{"species":{"香樟":0}},{"trees":{"FAB":float("inf")}}):
            with self.assertRaises(ValueError):
                self.design(**opts,crown_display_scale=bad)

    def test_shrub_faces_control_stems_and_leave_crowns_free_across_soft_edges(self):
        whole = rectangle("S", self.frame)
        shrub = rectangle("SH", [4, 10, 96, 12])
        hole = rectangle("H", [29, 10.1, 31, 11.9])
        shrub["loops"] += hole["loops"]
        road = rectangle("R", [40, 0, 47, 80])
        geom = dict(site=[whole], fields=[rectangle("A", self.frame)], extra=[shrub], paving=[road])
        opts = dict(beds=["A"], tree_center_ids=["SH"], stock_basis="native", tree_count=8,
                    tier_ratio=[1,0,0], mix={"high":{"香樟":1}}, ground_cover=0)
        def draw(**extra):
            return design_planting(geom, [], self.frame, 1, resolve_settings({**opts, **extra}, "lush_realistic_park"))
        p = draw()
        self.assertEqual(p["tree_center_faces"]["counts"], {"inside": 8})
        self.assertFalse(p["ground"])
        for tree in p["trees"]:
            pt, radius = Point(tree["center"]), tree["r"]
            self.assertTrue(ring_shape(shrub["loops"]).contains(pt))
            self.assertGreaterEqual(pt.distance(ring_shape(road["loops"])), radius+.4)
            relation = p["tree_center_faces"]["plants"][tree["handle"]]
            self.assertLess(relation["crown_m2"]["SH"], math.pi*radius**2*.8)
        for ids in ([], ["missing"]):
            with self.assertRaises(ValueError):
                draw(tree_center_ids=ids)
        implicit = {k:v for k,v in opts.items() if k != "stock_basis"}
        with self.assertRaisesRegex(ValueError, "schedule"):
            resolve_settings(implicit, "lush_realistic_park")
        self.assertFalse(draw(tree_center_ids=[], tree_count=0)["trees"])

    def test_designated_forest_closure_and_cad_consumer(self):
        g={"site":[rectangle("S",[0,0,100,35])],"fields":[rectangle("A",[0,0,25,35]),rectangle("B",[27,0,100,35])]}
        opts=dict(beds=["A","B"],tree_count=26,tier_ratio=[1,0,0],bed_layout={"A":{"scene":"woodland","canopy_class":"sparse"}})
        p=design_planting(g,[],[0,0,100,35],1,resolve_settings(opts,"lush_realistic_park"))
        projected=sum(math.pi*t["r"]**2 for t in p["trees"] if t["bed"]=="A")/p["beds"]["A"]
        self.assertAlmostEqual(p["canopy_checks"][0]["fraction"],projected,places=4)
        self.assertTrue(.1<=projected<=.4)
        with self.assertRaisesRegex(ValueError,"7.1.5"):
            design_planting(g,[],[0,0,100,35],1,resolve_settings(dict(opts,tree_count=0),"lush_realistic_park"))
        from site_planting import build
        ring=[[0,0],[75,0],[75,40],[0,40],[0,0]]
        cfg=dict(title="配植调用测试",unit="m",site={"boundary":ring},beds=[
            dict(id="A",scene="sports_park",boundary=ring,light="sun",water="fresh",wood_count=16)])
        cad=build(cfg,SKILL)
        self.assertEqual(len(cad["wood"]),16)
        for a,b in combinations(cad["wood"],2):
            self.assertGreaterEqual(math.dist(a["center"],b["center"]),(a["crown_m"]+b["crown_m"])/2+.3-1e-8)


if __name__=="__main__":
    unittest.main()

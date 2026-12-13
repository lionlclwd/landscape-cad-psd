from copy import deepcopy
import hashlib
from pathlib import Path
import sys
import unittest

from PIL import Image

SKILL=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(SKILL/"scripts"))
from planting_design import assign_retained_species, resolve_settings, set_season
from prepare_print_board import apply_style_recipe, bind_board_case, named_recipe
from board_style import color_geometry
from cad_tree_composition import bind_species_symbols
from style_asset_cases import BUNDLE, INDEX, RULES, apply_case, ground_palette, load, select_case, source_case_palette
from style_taxonomy import verify_taxonomy
from trained_plan_assets import PRESET_ASSET_CATALOG, bind_crowns, displayed_crown, resolve_library
from verify_style_cases import verify_sources
from verify_print_board import audit_crown_coverage


class StyleAssetCases(unittest.TestCase):
    def crown_library(self,selection):
        training = dict(profile=selection["profile"], asset_selection=selection, surfaces=[],
                        small_crowns=selection["small_crowns"], large_crowns=selection["large_crowns"])
        return resolve_library(Path("project/brief.json"), {"training": training}, selection["allowed"])

    @unittest.skipUnless((SKILL.parent / "PSD/小清新彩色平面树/SCALE 100-200.psd").is_file(),
                         "Requires the original layered PSD")
    def test_original_layers_and_pixels(self):
        report=verify_sources()
        self.assertEqual(report["counts"],dict(sheets=4,cases=11,legend_rows=79,single_crowns=38,surface_samples=37))
        one=report["cases"]["100-200/one"]
        two=report["cases"]["100-200/two"]
        self.assertEqual(one["roles"],["TREE","SHRUB","LAWN","WALL","WATER","BENCH"])
        self.assertEqual(two["roles"],["TREE","TREE (Background)","BAMBOO","SHRUB","WALL","WATER","VEHICLE"])
        self.assertNotIn("TREE-100-200-3",two["single_crown_layer_opacity"])
        for key in ("100-200/two","1000-2000/one"):
            alphas=list(report["cases"][key]["single_crown_layer_opacity"].values())
            self.assertLess(min(alphas),255)
            swatch=Image.new("RGBA",(1,1),(23,45,67,211))
            self.assertEqual(displayed_crown(swatch,min(alphas)).getpixel((0,0)),(23,45,67,(211*min(alphas)+127)//255))

    def test_all_style_scale_pairs(self):
        rules=load(RULES)
        catalog={t["id"]:t for t in load(BUNDLE/"catalog.json")["trees"]}
        profiles={p["id"]:p for p in load(RULES.with_name("style-profiles.json"))["profiles"]}
        self.assertEqual(set(rules["profiles"]),set(profiles))
        self.assertEqual(len(profiles),13)
        self.assertEqual(len(set(rules['profiles'].values())),13)
        for style,source_id in rules["profiles"].items():
            for scale in (150,250,450,800,1500):
                with self.subTest(style=style,scale=scale):
                    selection=select_case(style,scale)
                    self.assertEqual(selection['id'],source_id)
                    ids=set(selection["allowed"])
                    self.assertTrue(ids)
                    self.assertEqual(set(selection["large_crowns"]+selection["small_crowns"]+selection["accent_crowns"]),ids)
                    if style=='cloudwater-park':
                        self.assertEqual(selection['case'],'reference')
                        self.assertEqual(ids,{'PARK-GREY','PARK-GREEN','PARK-LIGHT','PARK-FOCAL','PARK-NEEDLE'})
                        continue
                    rows = [dict(handle=f"{index:X}",center=[index*5,8],r=6 if index%2 else 32,
                                 species=f"审查样株{index}",foliage_role=("deep","middle","light","gold","red")[index%5])
                            for index in range(40)]
                    library = self.crown_library(selection)
                    bind_species_symbols(rows,selection,library,40,{})
                    bind_crowns(rows,{"training":dict(selection,large_at_px=40,asset_selection=selection)},library,Path("."))
                    report=audit_crown_coverage(selection,rows)
                    self.assertFalse(set(report["unused"]) & set(selection["large_crowns"]+selection["small_crowns"]))
                    if selection['sheet']:
                        self.assertEqual({catalog[k]["case"] for k in ids},{selection["id"]})
                    else:
                        self.assertEqual(style,'luminous-nightscape')
                        self.assertEqual(selection["case"],"native")
                        original=profiles[style]["plant_roles"]
                        self.assertTrue(ids<=set(original["small_crowns"]+original["large_crowns"]+original["accent_crowns"]))

    def test_independent_park_source_and_all_seventeen_samples(self):
        selected=select_case('cloudwater-park',1000)
        manifest=load(RULES.with_name(selected['catalog']))
        self.assertEqual(selected['id'],'psd/1174578184')
        self.assertEqual(len(manifest['materials']),11)
        self.assertEqual(set(manifest['plants']),set(selected['allowed'])|{'PARK-BRANCH'})
        for row in [*manifest['plants'].values(),*manifest['materials'].values()]:
            path=BUNDLE/"modern-park"/row['file']
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),row.get('png_sha256') or row['sha256'])

    def test_small_cad_board_keeps_geometry_and_reports_missing_bright_green(self):
        case=select_case("warm-canopy-court",1000)
        roles=(("香樟","deep"),("桂花","middle"),("朴树","light"),("银杏","gold"))
        original=[dict(handle=f"{index*12:X}",center=[index*5,0],r=20,species=name,foliage_role=tone)
                  for index,(name,tone) in enumerate(roles)]
        rows=deepcopy(original)
        reordered=list(reversed(deepcopy(original)))
        for sample in (rows,reordered):
            bind_species_symbols(sample,case,self.crown_library(case),40,{})
            for tree in sample:
                tree["asset_id"]=tree["style_asset_id"]
            self.assertTrue(audit_crown_coverage(case,sample)["complete"])
        self.assertEqual(rows,list(reversed(reordered)))
        self.assertEqual([(row["handle"],row["center"],row["r"]) for row in rows],
                         [(row["handle"],row["center"],row["r"]) for row in original])
        bright=next(row for row in rows if row["asset_id"]=="TREE-600-1000-15")
        bright["asset_id"]="TREE-600-1000-1"
        with self.assertRaisesRegex(ValueError,"conflicts"):
            audit_crown_coverage(case,rows)
        for row in original[:2]:
            row["species"]="香樟"
            row["style_asset_id"]="TREE-600-1000-18"
        short=original[:3]
        bind_species_symbols(short,case,self.crown_library(case),40,{"香樟":"TREE-600-1000-18"})
        result=audit_crown_coverage(case,[dict(row,asset_id=row["style_asset_id"]) for row in short])
        self.assertEqual(result["counts"]["TREE-600-1000-18"],2)
        self.assertEqual(len(result["unused"]),2)

    def test_named_style_recipe_binds_the_original_scale_case(self):
        brief=load(SKILL/"references/xincheng-print.json")
        brief["scale"]=150
        recipe=named_recipe(SKILL/"references/xincheng-print.json","woodland-pond")
        updated,summary=apply_style_recipe(brief,recipe)
        bind_board_case(updated,None,recipe)
        selection=updated["training"]["asset_selection"]
        self.assertEqual(selection["id"],"100-200/two")
        self.assertEqual(selection["source"],"PSD/小清新彩色平面树/SCALE 100-200.psd")
        self.assertEqual(selection["case"],"two")
        self.assertNotEqual(selection["case"],"specimen")
        self.assertEqual(summary["source_case"]["id"],"100-200/two")
        self.assertEqual(summary["source_case"]["source_sha256"],selection["source_sha256"])
        self.assertEqual(summary["shadow_preset"],recipe["shadow_preset"])
        self.assertIsNone(updated["training"].get("crown_treatment"))
        self.assertEqual(updated["paint"]["colors"]["stone"],recipe["target_palette"]["paving_hex"]["active_hex"])
        self.assertEqual(updated["paint"]["colors"]["lawn"],source_case_palette(selection)[0]["site_base_hex"])
        self.assertTrue(updated["paint"]["source_case"])
        geom={"fields":[{"name":"F01 原始绿地","color":"AABBCC"}]}
        color_geometry(updated,geom,{})
        self.assertEqual(geom["fields"][0]["color"],updated["paint"]["colors"]["lawn"])

    def test_style_without_a_case_uses_its_native_library(self):
        brief=load(SKILL/"references/xincheng-print.json")
        recipe=named_recipe(SKILL/"references/xincheng-print.json","暗底夜景")
        updated, summary = apply_style_recipe(brief,recipe)
        bind_board_case(updated,None,summary)
        self.assertEqual(summary["asset_case"],"native")
        self.assertEqual(updated["training"]["asset_selection"]["id"],"native/night")
        self.assertTrue(updated["paint"]["dark"])

    @unittest.skipUnless((SKILL.parent / "PSD/小清新彩色平面树/SCALE 100-200.JPG").is_file(),
                         "Requires the original full preview sheet")
    def test_source_palette_anchors_trace_to_original_case_pixels(self):
        selection=select_case("woodland-pond",150)
        colors,sources=source_case_palette(selection)
        self.assertEqual(set(colors),set(sources))
        index=load(INDEX)
        for role,source in sources.items():
            if role == "paper_bg_hex":
                image_path=SKILL.parent/source["asset"]
                point=tuple(source["source_xy"])
                with Image.open(image_path) as im:
                    actual=bytes(im.convert("RGB").getpixel(point)).hex().upper()
                self.assertEqual(actual,colors[role])
                continue
            tile=index["tiles"][source["asset"]]
            with Image.open(BUNDLE/tile["file"]) as im:
                left,top=tile['bbox_px'][:2]
                point=source['source_xy'][0]-left,source['source_xy'][1]-top
                self.assertTrue(0<=point[0]<im.width and 0<=point[1]<im.height)
                actual=bytes(im.convert("RGB").getpixel(point)).hex().upper()
            self.assertEqual(colors[role],actual)
            self.assertEqual(tile["category"],source["role"])

    @unittest.skipUnless((SKILL / "references/style-asset-guide.html").is_file(),
                         "Requires the original full preview guide")
    def test_style_taxonomy_is_built_from_source_cases(self):
        report=verify_taxonomy()
        self.assertEqual(report["styles"],13)
        self.assertEqual(report["supported_styles"],13)
        self.assertEqual(report["source_cases"],48)
        references=load(SKILL/"references/style-reference-catalog.json")
        self.assertEqual(len(references["published_projects"]),9)
        self.assertEqual(len(references["source_sheets"]),4)
        guide=(SKILL/"references/style-asset-guide.html").read_text("utf8")
        self.assertIn("原板预设",guide)

    def test_bundled_files_match_their_manifest(self):
        inventory = load(PRESET_ASSET_CATALOG)
        self.assertEqual(set(inventory["presets"]), set(load(RULES)["profiles"]))
        for table in ("crowns", "materials", "symbols"):
            for key, entry in inventory[table].items():
                with self.subTest(asset=key):
                    path = BUNDLE / entry["file"]
                    self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),
                                     entry.get("png_sha256") or entry["sha256"])
        for key, preset in inventory["presets"].items():
            selection = select_case(key, 500)
            self.assertEqual(preset["crowns"], selection["allowed"])
            self.assertTrue(set(preset["materials"]) <= inventory["materials"].keys())
            with Image.open(SKILL / preset["preview"]["file"]) as image:
                self.assertEqual(image.size, (648, 388))

    def test_boundaries_and_explicit_case(self):
        style="warm-canopy-court"
        for scale in (None,50,100,200,250,300,600,600.1,1000,1000.1,2000,2001):
            self.assertEqual(select_case(style,scale,"one")["id"],"600-1000/one")
            self.assertEqual(select_case(style,scale)["case"],"one")
        for scale in (True,-10,float("nan"),float("inf"),"150"):
            with self.assertRaises(ValueError):
                select_case(style,scale)
        with self.assertRaises(ValueError):
            select_case(style,150,"three")
        with self.assertRaises(ValueError):
            select_case('lush_realistic_park',1000)

    @unittest.skipUnless((BUNDLE / 'trees/100-200-19.png').is_file(), "Requires the optional project reference assets")
    def test_soil_roles_ground_colors_and_seasonal_override(self):
        style="woodland-pond"
        first=select_case('olive-courtyard',150,"one")
        second=select_case(style,150,"two")
        def training():
            return dict(surfaces=[dict(palette_role=r,asset="MAT-0000",tone="FFFF00") for r in ("lawn","planting","water")])
        for selected in (first,second):
            cfg=training()
            apply_case(cfg,selected)
            for r in cfg["surfaces"]:
                if r.get("native_material_role"):
                    self.assertIn(r["asset"],selected["profile_materials"][r["native_material_role"]])
                elif not r.get("case_flat_fill"):
                    self.assertEqual(load(INDEX)["tiles"][r["asset"]]["case"],selected["id"])
                    self.assertNotIn("tone",r)
            colors,sources=ground_palette(selected,dict(planting_hex="000000",site_base_hex="000000"))
            for k,m in sources.items():
                tile=load(INDEX)["tiles"][m["asset"]]
                with Image.open(BUNDLE/tile["file"]) as im:
                    self.assertEqual(colors[k],bytes(im.getpixel((32,32))).hex().upper())
            if selected==second:
                self.assertEqual(cfg["surfaces"][0]["case_role"],"SHRUB")
                self.assertEqual(cfg['surfaces'][0]['asset'],cfg['surfaces'][1]['asset'])
                self.assertEqual(sources["site_base_hex"]["role"],"SHRUB")
        ordinary=training()
        night=select_case('luminous-nightscape',250)
        apply_case(ordinary,night)
        self.assertEqual([r["native_material_role"] for r in ordinary["surfaces"]],["vegetation_night","vegetation_night","water"])
        apply_case(ordinary,dict(night,profile_materials={}))
        self.assertTrue(ordinary["surfaces"][-1]["case_flat_fill"])
        with self.assertRaisesRegex(ValueError,"registered planting"):
            resolve_settings({"asset_case":"two","seasonal_bindings":{"autumn":{"银杏":first["allowed"][0]}}},style,scale=150)
        terrain=dict(surfaces=[dict(source_role="PAVE-feature",asset="ignored")])
        apply_case(terrain,select_case('muted-green-ivory',1500,"three"))
        self.assertEqual(terrain["surfaces"][0]["asset"],"CASE-1000-2000-three-pave-feature")
        apply_case(terrain,second)
        self.assertIn(terrain["surfaces"][0]["asset"],second["profile_materials"]["primary_paving"])

    def test_board_without_reference_family_uses_one_case_for_all_trees(self):
        cfg=deepcopy(load(SKILL/"references/xincheng-print.json"))
        cfg["presentation"].pop("reference_crowns",None)
        for brush in (False,True):
            with self.subTest(native_brush=brush):
                brief=deepcopy(cfg)
                brief.setdefault("presentation",{})["surface_method"]="native_brush" if brush else "case"
                self.assertEqual(bind_board_case(brief,None,None),brush)
                training=brief["training"]
                chosen=training["asset_selection"]
                self.assertEqual(chosen["id"],"600-1000/one")
                self.assertEqual(training["focal_crowns"],[])
                self.assertEqual(training["small_crowns"],chosen["small_crowns"])
                rows=[dict(handle="A1",r=15,center=[0,0],style_asset_id="TREE-600-1000-11")]
                with self.assertRaisesRegex(ValueError,"outside the selected CASE"):
                    bind_crowns(rows,brief,dict(crowns={}),Path("."))

    def test_reviewed_crowns_follow_project_reference_only(self):
        cfg=load(SKILL/"references/xincheng-print.json")
        brief=deepcopy(cfg)
        self.assertTrue(bind_board_case(brief,None,None))
        training=brief["training"]
        family=cfg["presentation"]["reference_crowns"]
        self.assertEqual(training["asset_selection"]["source_sha256"],family["source_sha256"])
        self.assertEqual(set(training["asset_selection"]["allowed"]),
                         set(family["regular"]+family["focal"]+list(family.get("species_symbols",{}).values())))
        rows=[dict(handle=h,center=[80,80],r=62.5) for h in ("80261","8028E")]
        library=dict(crowns={key:{"file":key+".png"} for key in training["asset_selection"]["allowed"]})
        bind_crowns(rows,brief,library,Path("."))
        self.assertIn(rows[0]["asset_id"],family["regular"])
        self.assertIn(rows[1]["asset_id"],family["focal"])
        chosen=select_case(training["profile"],cfg["scale"],"one")
        planting=dict(style_palette=dict(asset_case=chosen))
        for settings,recipe,explicit in ((None,{"style_id":training["profile"]},None),
                                         (planting,None,None),(None,None,"one")):
            with self.subTest(planting=bool(settings),recipe=bool(recipe),explicit=explicit):
                brief=deepcopy(cfg)
                if explicit:
                    brief["training"]["asset_case"]=explicit
                bind_board_case(brief,settings,recipe)
                self.assertEqual(brief["training"]["asset_selection"]["id"],chosen["id"])
                self.assertFalse(set(family["focal"]) & set(brief["training"]["focal_crowns"]))

    def test_original_positions_take_zone_and_pit_species_without_resizing(self):
        cfg={"cad_species":{"4":"紫薇"},"retained_mix":{"large_diameter_m":7,"pit_species":"桂花","zones":[
            {"beds":["F01"],"regular":"广玉兰","large":"银杏"},
            {"beds":["F02"],"regular":"香樟","large":"香樟"}]}}
        fields=[dict(name=f"F0{i+1} 场地",loops=[[(x,0),(x+20,0),(x+20,20),(x,20)]])
                for i,x in enumerate((0,30))]
        trees=[dict(handle=str(i+1),center=[x,9],r=r) for i,(x,r) in enumerate(((10,5),(19,3),(33,3),(36,3),(47,2)))]
        source=[(tuple(t['center']),t['r']) for t in trees]
        assign_retained_species(cfg,fields,trees,[{'tree':'3'}],1)
        self.assertEqual(cfg['cad_species'],{'1':'银杏','2':'广玉兰','3':'桂花','4':'紫薇','5':'香樟'})
        self.assertEqual(source,[(tuple(t['center']),t['r']) for t in trees])

    def test_scaled_source_shadow_keeps_the_photoshop_presence_flag_and_noise(self):
        cfg=load(SKILL/'references/xincheng-print.json')
        bind_board_case(cfg,None,None)
        catalog=load(SKILL/'references/modern-park-plants.json')
        library={'crowns':catalog['plants']}
        t=dict(handle='8028E',center=[120,120],r=56)
        bind_crowns([t],cfg,library,Path('.'))
        self.assertEqual(t['asset_id'],'PARK-FOCAL')
        source=library['crowns'][t['asset_id']]
        effect=t['native_shadow']
        self.assertTrue(effect['present'] and effect['enabled'])
        self.assertEqual(effect['noise']*100,source['source_shadow']['noise'])
        self.assertEqual(effect['angle'],37)
        self.assertAlmostEqual(effect['distance']['value'],source['source_shadow']['distance']*112/max(source['size_px']),places=3)

    def test_native_rows_for_size_and_sharpness(self):
        rows=[dict(tier="high",r=12,species="银杏",focal=True),dict(tier="mid",r=50,species="桂花",focal=True)]
        plan=dict(trees=rows,ground=[],large_cad_radius_px=42)
        plan["settings"]=resolve_settings({"asset_case":"three"},"muted-green-ivory",scale=1500)
        set_season(plan,"summer")
        self.assertEqual([r["style_asset_id"] for r in rows],["TREE-1000-2000-4","TREE-1000-2000-3"])
        plan["settings"]=resolve_settings({"asset_case":"one"},"watercolor-depth",scale=1500)
        for season,expected in (("summer",["13","2"]),("autumn",["15","5"])):
            set_season(plan,season)
            self.assertEqual([r["style_asset_id"] for r in rows],["TREE-1000-2000-"+v for v in expected])


if __name__=="__main__":
    unittest.main()

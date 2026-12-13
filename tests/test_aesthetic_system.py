from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))

from aesthetic_system import (
    audit_board_aesthetics,
    audit_palette_contrast,
    audit_text_pixel_contrast,
    build_aesthetic_plan,
    contrast_ratio,
    ensure_accessible_accent_text,
    load_aesthetic_config,
    matches_forbidden,
    parse_brand_colors,
    parse_forbidden_colors,
    parse_ref_image_args,
    select_accessible_ink,
)
from board_patch import cutout_asset, measure_outside_box_delta, patch_region, replace_region, retype_box
from board_style import color_geometry, paint_settings
from prepare_print_board import apply_style_recipe, named_recipe


class AestheticSystemTests(unittest.TestCase):
    def test_config_integrity_and_all_profiles_mapped(self):
        cfg = load_aesthetic_config()
        profiles = json.loads((SKILL / "references" / "style-profiles.json").read_text(encoding="utf-8"))["profiles"]
        profile_ids = {p["id"] for p in profiles}
        self.assertEqual(set(cfg["profile_default_strategy"]), profile_ids)
        for sid, spec in cfg["strategies"].items():
            with self.subTest(strategy=sid):
                self.assertEqual(sum(spec["area_budget_pct"].values()), 100)
        rubric_total = sum(d["max_score"] for d in cfg["review_rubric"]["dimensions"])
        self.assertEqual(rubric_total, 100)
        self.assertEqual(set(cfg["reference_roles"]), {"palette", "composition", "subject", "style_material", "brand_asset"})

    def test_wcag_contrast_matches_reference_values(self):
        expected = [
            ("#FC7518", "#FFFFFF", 2.73),
            ("#241718", "#FFFFFF", 17.34),
            ("#241718", "#FC7518", 6.36),
            ("#251511", "#C7550E", 3.96),
            ("#251511", "#F7E9CF", 14.67),
            ("#FFFFFF", "#8F241C", 8.62),
            ("#F75B0E", "#FACE47", 2.17),
            ("#FFFFFF", "#FACE47", 1.50),
            ("#000000", "#FACE47", 13.98),
            ("#F3E8DB", "#EE6B0D", 2.58),
            ("#143488", "#F3E8DB", 9.26),
            ("#FFFFFF", "#EE6B0D", 3.11),
        ]
        for fg, bg, ratio in expected:
            with self.subTest(fg=fg, bg=bg):
                self.assertAlmostEqual(contrast_ratio(fg, bg), ratio, places=2)

    def test_accessible_ink_preserves_passing_and_rescues_failing(self):
        ok = select_accessible_ink("F9F9F5", "293F38", min_ratio=4.5)
        self.assertFalse(ok["adjusted"])
        self.assertEqual(ok["hex"], "293F38")

        rescued = select_accessible_ink("FACE47", "FFFFFF", min_ratio=4.5)
        self.assertTrue(rescued["adjusted"])
        self.assertGreaterEqual(rescued["ratio"], 4.5)
        self.assertIsNotNone(rescued["backing_card_hex"])

        mid_bg = select_accessible_ink("6D7A68", "52665C", min_ratio=4.5, kind="muted")
        self.assertTrue(mid_bg["adjusted"])
        self.assertGreaterEqual(mid_bg["ratio"], 4.5)

    def test_brand_color_hard_constraint_activates_custom_mode(self):
        brand = parse_brand_colors(["site_base=#1D4E3E", "accent=#C85A32"])
        plan = build_aesthetic_plan(
            style_text="浅底极简公园",
            base_profile_id="pale_editorial",
            render_medium="minimalist_matte_paper",
            palette_hex_map={
                "paper_bg": "F7F7F3",
                "site_base": "DCE4CE",
                "paving": "E6E3DC",
                "planting": "9BB38A",
                "water": "BDD4DC",
                "accent": "C68B77",
            },
            brand_colors=brand,
        )
        self.assertEqual(plan["decision_axes"]["color_strategy"], "custom_constrained")
        self.assertEqual(plan["area_budget_total_pct"], 100)
        by_role = {row["role"]: row for row in plan["color_roles"]}
        self.assertEqual(by_role["site_base"]["hex"], "1D4E3E")
        self.assertEqual(by_role["site_base"]["provenance"], "user_constraint")
        self.assertEqual(by_role["accent"]["hex"], "C85A32")
        self.assertEqual(by_role["accent"]["provenance"], "user_constraint")
        self.assertEqual(len(plan["design_brief"]["sections"]), 9)
        self.assertIn("C85A32", plan["design_brief"]["compiled_prompt"])

    def test_forbidden_color_shifts_offending_preset_swatch(self):
        forbidden = parse_forbidden_colors(["orange", "#E29874"])
        plan = build_aesthetic_plan(
            style_text="扁平小清新矢量",
            base_profile_id="flat_fresh_vector",
            render_medium="flat_vector_clean",
            palette_hex_map={
                "paper_bg": "FBFBF8",
                "site_base": "D1E4B6",
                "paving": "EFECE4",
                "planting": "8EC07C",
                "water": "A9DAE4",
                "accent": "E29874",
            },
            forbidden_colors=forbidden,
        )
        self.assertEqual(plan["decision_axes"]["color_strategy"], "custom_constrained")
        by_role = {row["role"]: row for row in plan["color_roles"]}
        self.assertNotEqual(by_role["accent"]["hex"], "E29874")
        self.assertIsNone(matches_forbidden(by_role["accent"]["hex"], forbidden))
        self.assertTrue(plan["hard_constraints"]["forbidden_adjustments"])

    def test_three_axis_decoupling_and_secondary_strategy(self):
        plan = build_aesthetic_plan(
            style_text="扁平小清新矢量",
            base_profile_id="flat_fresh_vector",
            render_medium="flat_vector_clean",
            palette_hex_map={
                "paper_bg": "FBFBF8",
                "site_base": "D1E4B6",
                "paving": "EFECE4",
                "planting": "8EC07C",
                "water": "A9DAE4",
                "accent": "E29874",
            },
            requested_strategy="accent_driven",
            secondary_strategy="complementary_driven",
        )
        axes = plan["decision_axes"]
        self.assertEqual(axes["color_strategy"], "accent_driven")
        self.assertEqual(axes["secondary_strategy"], "complementary_driven")
        self.assertEqual(axes["render_medium"], "flat_vector_clean")
        self.assertIsNotNone(axes["secondary_scope"])

    def test_board_style_paint_settings_enforces_wcag_on_custom_paper(self):
        brief = json.loads((SKILL / "references" / "xincheng-print.json").read_text(encoding="utf-8"))
        # 1. Existing default light preset preserves original inks untouched.
        cfg_light = deepcopy(brief)
        paint_settings(cfg_light, {})
        self.assertEqual(cfg_light["paint"]["ink"], "293F38")
        self.assertEqual(cfg_light["paint"]["muted"], "52665C")
        self.assertTrue(cfg_light["paint"]["contrast_audit"]["passed"])

        # 2. Custom dark/mid paper outside nightscape_luminous still gets WCAG-accessible ink & muted.
        cfg_custom = deepcopy(brief)
        recipe = {
            "axis_composition": {"texture_mode": "minimalist_matte_paper"},
            "target_palette": {
                "paper_bg_hex": {"active_hex": "31423A"},
                "site_base_hex": {"active_hex": "6B8560"},
                "paving_hex": {"active_hex": "DCD6C8"},
                "planting_hex": {"active_hex": "455F3C"},
                "water_hex": {"active_hex": "7EA2AF"},
                "accent_hex": {"active_hex": "D9945F"},
            },
        }
        paint_settings(cfg_custom, recipe)
        self.assertGreaterEqual(contrast_ratio(cfg_custom["paint"]["ink"], "31423A"), 4.5)
        self.assertGreaterEqual(contrast_ratio(cfg_custom["paint"]["muted"], "31423A"), 4.5)
        self.assertTrue(cfg_custom["paint"]["contrast_audit"]["passed"])

    def test_cli_multi_reference_roles_and_apply_style_recipe(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Image 1: palette reference (warm sand + light sage + slate blue water)
            pal_img = tmp_dir / "ref_palette.png"
            im1 = Image.new("RGB", (400, 300), (244, 241, 234))
            d1 = ImageDraw.Draw(im1)
            d1.rectangle((30, 30, 220, 260), fill=(158, 178, 124))
            d1.rectangle((220, 30, 360, 150), fill=(216, 206, 188))
            d1.rectangle((220, 150, 360, 260), fill=(124, 166, 182))
            im1.save(pal_img)

            # Image 2: style_material reference (dark nightscape with luminous warm paths)
            sty_img = tmp_dir / "ref_night.png"
            im2 = Image.new("RGB", (400, 300), (24, 30, 40))
            d2 = ImageDraw.Draw(im2)
            d2.rectangle((40, 40, 340, 250), fill=(36, 46, 58))
            for y in range(60, 240, 36):
                d2.line((50, y, 330, y + 12), fill=(244, 198, 102), width=5)
            im2.save(sty_img)

            recipe_out = tmp_dir / "recipe.json"
            cmd = [
                sys.executable,
                str(SKILL / "scripts" / "select_landscape_style.py"),
                "滨水公园",
                "--color-strategy",
                "complementary_driven",
                "--brand-color",
                "accent=#D97828",
                "--forbid-color",
                "purple",
                "--ref-image",
                f"palette={pal_img}",
                "--ref-image",
                f"style_material={sty_img}",
                "--ref-image",
                f"composition={pal_img}",
                "--recipe-out",
                str(recipe_out),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=True)
            payload = json.loads(proc.stdout)
            self.assertEqual(len(payload["reference_image_roles"]), 3)
            recipe = payload["replication_recipe"]
            self.assertEqual(recipe["target_palette"]["accent_hex"]["active_hex"], "D97828")
            self.assertEqual(recipe["target_palette"]["accent_hex"]["source"], "user_constraint")
            self.assertEqual(recipe["aesthetic_system"]["decision_axes"]["color_strategy"], "complementary_driven")
            self.assertIn("composition_guidance", recipe["aesthetic_system"])
            self.assertTrue(all(row["source"] != "reference_image" for row in recipe["target_palette"].values()))
            self.assertTrue(recipe_out.is_file())

            # Locking paving via CLI also syncs warm_paving_hex to the brand color.
            cmd_paving = [
                sys.executable,
                str(SKILL / "scripts" / "select_landscape_style.py"),
                "muted-green-ivory",
                "--brand-color",
                "paving=#334455",
                "--forbid-color",
                "orange",
            ]
            proc_p = subprocess.run(cmd_paving, capture_output=True, text=True, encoding="utf-8", check=True)
            rec_p = json.loads(proc_p.stdout)["replication_recipe"]
            self.assertEqual(rec_p["target_palette"]["paving_hex"]["active_hex"], "334455")
            self.assertEqual(rec_p["target_palette"]["warm_paving_hex"]["active_hex"], "334455")
            self.assertEqual(rec_p["target_palette"]["warm_paving_hex"]["source"], "user_constraint")

            # Verify apply_style_recipe carries aesthetic_system cleanly into board brief.
            brief = json.loads((SKILL / "references" / "xincheng-print.json").read_text(encoding="utf-8"))
            updated, summary = apply_style_recipe(brief, recipe_out)
            self.assertIsNotNone(summary["aesthetic_system"])
            self.assertEqual(summary["aesthetic_system"]["decision_axes"]["color_strategy"], "complementary_driven")
            self.assertTrue(updated["paint"]["contrast_audit"]["passed"])

    def test_brand_and_forbidden_survive_board_style_and_audit(self):
        brief = json.loads((SKILL / "references" / "xincheng-print.json").read_text(encoding="utf-8"))
        brand = parse_brand_colors(["site_base=#1D4E3E", "accent=#143488"])
        forbidden = parse_forbidden_colors(["orange"])
        plan = build_aesthetic_plan(
            style_text="浅底极简竞赛",
            base_profile_id="pale_editorial",
            render_medium="minimalist_matte_paper",
            palette_hex_map={
                "paper_bg": "F7F7F3",
                "site_base": "DCE4CE",
                "paving": "E6E3DC",
                "planting": "9BB38A",
                "water": "BDD4DC",
                "accent": "C68B77",
            },
            brand_colors=brand,
            forbidden_colors=forbidden,
        )
        recipe = {
            "base_profile_id": "muted-green-ivory",
            "axis_composition": {"texture_mode": "minimalist_matte_paper"},
            "target_palette": {
                "paper_bg_hex": {"active_hex": "F7F7F3"},
                "site_base_hex": {"active_hex": "1D4E3E"},
                "paving_hex": {"active_hex": "E6E3DC"},
                "planting_hex": {"active_hex": "9BB38A"},
                "water_hex": {"active_hex": "BDD4DC"},
                "accent_hex": {"active_hex": "143488"},
            },
            "aesthetic_system": plan,
        }
        updated, summary = apply_style_recipe(brief, recipe)
        # Brand accent must not be tinted with terracotta brown.
        self.assertEqual(updated["paint"]["accent"], "143488")
        self.assertEqual(updated["paint"]["accent_text"], "143488")
        # Base fields must keep the locked site_base color untouched by 16% stone mixing.
        geom = {
            "fields": [
                {"name": "F01 主草坪", "color": "A5B165"},
                {"name": "F04 背景草地", "color": "6D8354"},
                {"name": "F999 常规草坪", "color": "A5B165"},
            ],
            "paving": [
                {"name": "8033E 主广场", "color": "B7B8B1"},
                {"name": "P999 石材铺装", "color": "B7B8B1"},
            ],
        }
        color_geometry(updated, geom, {})
        self.assertEqual(geom["fields"][0]["color"], "1D4E3E")
        self.assertEqual(geom["fields"][1]["color"], updated["paint"]["colors"]["shade"])
        self.assertEqual(geom["fields"][2]["color"], "1D4E3E")

        # Locking paving protects sand, warm_paving, and main_paving from hardcoded beige mixing.
        paving_brand = parse_brand_colors(["paving=#334455"])
        paving_plan = build_aesthetic_plan(
            style_text="浅底极简竞赛",
            base_profile_id="pale_editorial",
            render_medium="minimalist_matte_paper",
            palette_hex_map={
                "paper_bg": "F7F7F3",
                "site_base": "DCE4CE",
                "paving": "E6E3DC",
                "planting": "9BB38A",
                "water": "BDD4DC",
                "accent": "C68B77",
            },
            brand_colors=paving_brand,
            forbidden_colors=parse_forbidden_colors(["#E1DCCB", "#DBC3A0", "#C8CD8C"]),
        )
        paving_recipe = {
            "base_profile_id": "muted-green-ivory",
            "axis_composition": {"texture_mode": "minimalist_matte_paper"},
            "target_palette": {
                "paper_bg_hex": {"active_hex": "F7F7F3"},
                "site_base_hex": {"active_hex": "DCE4CE"},
                "paving_hex": {"active_hex": "334455"},
                "planting_hex": {"active_hex": "9BB38A"},
                "water_hex": {"active_hex": "BDD4DC"},
                "accent_hex": {"active_hex": "C68B77"},
            },
            "aesthetic_system": paving_plan,
        }
        paving_updated, _ = apply_style_recipe(brief, paving_recipe)
        self.assertEqual(paving_updated["paint"]["colors"]["stone"], "334455")
        self.assertEqual(paving_updated["paint"]["colors"]["sand"], "334455")
        paving_geom = {
            "fields": [{"name": "F01 主草坪", "color": "A5B165"}],
            "paving": [
                {"name": "8033E 主广场", "color": "B7B8B1"},
                {"name": "7C2B9 砂色园路", "color": "B7B8B1"},
            ],
        }
        color_geometry(paving_updated, paving_geom, {})
        self.assertEqual(paving_geom["paving"][0]["color"], "334455")
        self.assertEqual(paving_geom["paving"][1]["color"], "334455")
        self.assertIsNone(matches_forbidden(paving_geom["fields"][0]["color"], parse_forbidden_colors(["#C8CD8C"])))

        # Verify audit passes when brand colors are preserved and hard-fails if forbidden color leaks in.
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "board.png"
            im = Image.new("RGB", (600, 400), (247, 247, 243))
            dr = ImageDraw.Draw(im)
            dr.rectangle((40, 40, 560, 360), fill=(29, 78, 62))
            dr.rectangle((220, 120, 420, 260), fill=(230, 227, 220))
            im.save(img_path)
            job = {
                "size": [600, 400],
                "dpi": 300,
                "layers": [
                    {"name": "纸面", "children": [{"color": "F7F7F3"}]},
                    {"name": "地块底色", "children": [{"color": "1D4E3E"}]},
                    {"name": "铺装", "children": [{"color": "E6E3DC"}]},
                    {"name": "种植", "children": [{"color": "9BB38A"}]},
                    {"name": "水域", "children": [{"color": "BDD4DC"}]},
                    {"name": "版式", "children": [{"name": "页眉短线", "color": "143488"}]},
                ],
                "texts": [{"name": "标题", "text": "主标题", "x": 100, "y": 24, "pt": 14, "color": "293F38"}],
            }
            reg = {
                "group_names": {"paper": "纸面", "fields": "地块底色", "paving": "铺装", "planting": "种植", "water_context": "水域", "layout": "版式"},
                "applied_style_recipe": summary,
            }
            ok = audit_board_aesthetics(preview_path=img_path, job=job, registration=reg, expected_size=(600, 400))
            self.assertTrue(ok["passed"], ok["hard_fails"])

            # Injecting a forbidden orange swatch into a minority child layer triggers a hard fail.
            leaked_job = deepcopy(job)
            leaked_job["layers"][2]["children"].extend([{"color": "E6E3DC"}, {"color": "EE6B0D"}])
            leaked = audit_board_aesthetics(preview_path=img_path, job=leaked_job, registration=reg, expected_size=(600, 400))
            self.assertFalse(leaked["passed"])
            self.assertTrue(any("禁用色" in msg for msg in leaked["hard_fails"]))

        # Keep single-child water leak check as well.
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "board2.png"
            im = Image.new("RGB", (600, 400), (247, 247, 243))
            dr = ImageDraw.Draw(im)
            dr.rectangle((40, 40, 560, 360), fill=(29, 78, 62))
            dr.rectangle((220, 120, 420, 260), fill=(230, 227, 220))
            im.save(img_path)
            leaked_water_job = {
                "size": [600, 400],
                "dpi": 300,
                "layers": [
                    {"name": "纸面", "children": [{"color": "F7F7F3"}]},
                    {"name": "地块底色", "children": [{"color": "1D4E3E"}]},
                    {"name": "铺装", "children": [{"color": "E6E3DC"}]},
                    {"name": "种植", "children": [{"color": "9BB38A"}]},
                    {"name": "水域", "children": [{"color": "EE6B0D"}]},
                    {"name": "版式", "children": [{"name": "页眉短线", "color": "143488"}]},
                ],
                "texts": [{"name": "标题", "text": "主标题", "x": 100, "y": 24, "pt": 14, "color": "293F38"}],
            }
            reg2 = {
                "group_names": {"paper": "纸面", "fields": "地块底色", "paving": "铺装", "planting": "种植", "water_context": "水域", "layout": "版式"},
                "applied_style_recipe": summary,
            }
            leaked_w = audit_board_aesthetics(preview_path=img_path, job=leaked_water_job, registration=reg2, expected_size=(600, 400))
            self.assertFalse(leaked_w["passed"])
            self.assertTrue(any("禁用色" in msg for msg in leaked_w["hard_fails"]))

    def test_accent_text_rescue_and_real_pixel_text_contrast(self):
        # Low-contrast pale terracotta on off-white gets darkened along the same hue to >= 3.5:1.
        rescued = ensure_accessible_accent_text("C78462", "FBFBF8", min_ratio=3.5)
        self.assertTrue(rescued["adjusted"])
        self.assertGreaterEqual(rescued["ratio"], 3.5)

        # Real-pixel text contrast catches low-contrast text placed over a colored surface.
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "contrast_probe.png"
            im = Image.new("RGB", (500, 300), (249, 249, 245))
            dr = ImageDraw.Draw(im)
            dr.rectangle((260, 20, 480, 160), fill=(129, 159, 171))  # slate water #819FAB
            im.save(img_path)
            job = {
                "size": [500, 300],
                "dpi": 300,
                "texts": [
                    {"name": "主标题", "text": "公园总平", "x": 40, "y": 80, "pt": 16, "color": "293F38"},
                    {"name": "水上主标题", "text": "图例文字 A", "x": 300, "y": 90, "pt": 12, "color": "52665C"},
                    {"name": "Y", "text": "Y", "x": 360, "y": 120, "pt": 7.5, "color": "52665C", "align": "center"},
                ],
            }
            res = audit_text_pixel_contrast(img_path, job)
            self.assertEqual(res["checked_count"], 3)
            self.assertFalse(res["passed"])
            self.assertEqual([r["name"] for r in res["failing_primary_labels"]], ["水上主标题"])
            self.assertIn("Y", [r["name"] for r in res["failing_labels"]])

    def test_named_recipe_passes_style_text_signals_and_subject_ref(self):
        brief = SKILL / "references" / "xincheng-print.json"
        rec = named_recipe(brief, "扁平小清新 极简 留白")
        self.assertEqual(rec["aesthetic_system"]["decision_axes"]["color_strategy"], "accent_driven")

        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "subj.png"
            Image.new("RGB", (240, 180), (150, 175, 120)).save(img)
            cmd = [
                sys.executable,
                str(SKILL / "scripts" / "select_landscape_style.py"),
                "现代公园",
                "--text-density",
                "high",
                "--ref-image",
                f"subject={img}",
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=True)
            payload = json.loads(proc.stdout)
            ae = payload["replication_recipe"]["aesthetic_system"]
            self.assertIn("subject_guidance", ae)
            self.assertEqual(len(ae["design_brief"]["sections"]), 9)
            scores_by_id = {row["id"]: row["score"] for row in ae["strategy_scoring"]["ranking"]}
            self.assertGreaterEqual(scores_by_id["accent_driven"], 1)

    def test_all_profiles_clear_accent_text_wcag_gate(self):
        brief_path = SKILL / "references" / "xincheng-print.json"
        brief = json.loads(brief_path.read_text(encoding="utf-8"))
        profiles = json.loads((SKILL / "references" / "style-profiles.json").read_text(encoding="utf-8"))["profiles"]
        pale_accent_profiles = {
            "round-canopy-minimal",
            "watercolor-depth",
            "muted-green-ivory",
            "blue-lake-ripples",
        }
        seen = set()
        for profile in profiles:
            pid = profile["id"]
            seen.add(pid)
            with self.subTest(profile=pid):
                rec = named_recipe(brief_path, pid)
                updated, _ = apply_style_recipe(brief, rec)
                paint = updated["paint"]
                ratio = contrast_ratio(paint["accent_text"], paint["paper"])
                self.assertGreaterEqual(ratio, 3.5)
                self.assertEqual(paint["contrast_audit"]["pairs"]["accent_text_on_paper"]["status"], "pass")
                self.assertTrue(paint["contrast_audit"]["passed"])
        self.assertTrue(pale_accent_profiles <= seen)

        # Unrescued low-contrast accent text triggers hard failure in audit_palette_contrast.
        failing = audit_palette_contrast(
            {
                "paper_bg": "FBFBF8",
                "site_base": "D1E4B6",
                "paving": "EFECE4",
                "planting": "8EC07C",
                "water": "A9DAE4",
                "accent": "E29874",
            },
            ink_hex="293F38",
            muted_hex="52665C",
            accent_text_hex="E29874",
        )
        self.assertFalse(failing["passed"])
        self.assertEqual(failing["pairs"]["accent_text_on_paper"]["status"], "fail")

        # Accent text rescue also respects forbidden color constraints.
        forbid_orange = parse_forbidden_colors(["#B47657"])
        safe_accent = ensure_accessible_accent_text("C78462", "FBFBF8", min_ratio=3.5, forbidden_specs=forbid_orange)
        self.assertGreaterEqual(safe_accent["ratio"], 3.5)
        self.assertIsNone(matches_forbidden(safe_accent["hex"], forbid_orange))

    def test_board_patch_cutout_replace_and_retype_preserve_adjacent_pixels(self):
        # Build a base image with subtle vertical gradient and an adjacent landmark outside box.
        w, h = 400, 260
        base = Image.new("RGB", (w, h))
        px = base.load()
        for y in range(h):
            v = 246 - int(y * 12 / h)
            for x in range(w):
                px[x, y] = (v, v, v - 3)
        dr = ImageDraw.Draw(base)
        dr.rectangle((20, 40, 100, 200), fill=(92, 124, 88))   # Left neighbor must stay identical.
        dr.rectangle((290, 40, 380, 200), fill=(120, 152, 168)) # Right neighbor must stay identical.
        dr.rectangle((140, 60, 250, 180), fill=(185, 110, 75))  # Old defect inside target box.

        box = (120, 40, 270, 200)
        # 1. Cutout on light backdrop.
        stamp_src = Image.new("RGB", (120, 120), (248, 248, 246))
        ImageDraw.Draw(stamp_src).ellipse((24, 20, 96, 100), fill=(195, 120, 68))
        rgba, bbox, mode = cutout_asset(stamp_src, mode="auto", denoise=True)
        self.assertEqual(rgba.mode, "RGBA")
        self.assertLess(bbox[2] - bbox[0], 110)
        self.assertIn(mode, ("warm", "sat", "dist"))

        # 2. Replace region inside X0 Y0 X1 Y1 box and verify 0 changed pixels outside box.
        replaced, rep_report = replace_region(base, rgba, box, fit="contain", shadow=True, feather=7)
        self.assertTrue(rep_report["adjacent_pixels_preserved"])
        self.assertEqual(rep_report["outside_box_changed_pixels"], 0)

        # 3. Retype box with failing pale ink triggers WCAG auto-rescue and preserves neighbors.
        retyped, txt_report = retype_box(
            base,
            box,
            [("图例", "阳光草坪"), ("比例", "1:1000")],
            grid="1x2",
            label_size=18,
            value_size=16,
            label_color="#EFECE4",
            value_color="#E8E5DC",
            auto_contrast=True,
        )
        self.assertTrue(txt_report["adjacent_pixels_preserved"])
        self.assertEqual(txt_report["outside_box_changed_pixels"], 0)
        self.assertTrue(txt_report["wcag_passed"])
        self.assertTrue(txt_report["label_adjusted"])
        self.assertEqual(measure_outside_box_delta(base, retyped, box)["outside_box_changed_pixels"], 0)
    def test_board_aesthetic_audit_hard_fails_and_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 1. Missing preview MUST hard-fail and mark visual_review_completed=False.
            missing = audit_board_aesthetics(preview_path=tmp_dir / "missing.png")
            self.assertFalse(missing["visual_review_completed"])
            self.assertFalse(missing["passed"])
            self.assertTrue(missing["hard_fails"])

            # 2. Valid balanced board image passes >= 80 with zero hard fails.
            valid_img = tmp_dir / "valid.png"
            im = Image.new("RGB", (840, 594), (249, 249, 245))
            dr = ImageDraw.Draw(im)
            dr.rectangle((60, 70, 780, 500), fill=(154, 174, 118))
            dr.rectangle((260, 170, 540, 350), fill=(214, 208, 194))
            dr.rectangle((560, 120, 760, 320), fill=(128, 162, 176))
            dr.ellipse((110, 120, 220, 230), fill=(82, 108, 64))
            dr.rectangle((380, 240, 420, 280), fill=(176, 122, 92))
            im.save(valid_img)

            job = {
                "size": [840, 594],
                "layers": [
                    {"name": "纸面", "children": [{"color": "F9F9F5"}]},
                    {"name": "地块底色", "children": [{"color": "9AAE76"}]},
                    {"name": "铺装", "children": [{"color": "D6D0C2"}]},
                    {"name": "种植", "children": [{"color": "526C40"}]},
                    {"name": "水域", "children": [{"color": "80A2B0"}]},
                ],
                "texts": [
                    {"pt": 18, "color": "293F38"},
                    {"pt": 8, "color": "52665C"},
                ],
            }
            reg = {
                "group_names": {
                    "paper": "纸面",
                    "fields": "地块底色",
                    "paving": "铺装",
                    "planting": "种植",
                    "water_context": "水域",
                }
            }
            ok = audit_board_aesthetics(preview_path=valid_img, job=job, registration=reg, expected_size=(840, 594))
            self.assertTrue(ok["visual_review_completed"])
            self.assertTrue(ok["passed"])
            self.assertGreaterEqual(ok["total_score"], 80)
            self.assertEqual(ok["hard_fails"], [])

            # 3. Wrong dimensions triggers hard fail.
            wrong_dim = audit_board_aesthetics(preview_path=valid_img, job=job, registration=reg, expected_size=(1000, 594))
            self.assertFalse(wrong_dim["passed"])
            self.assertTrue(any("像素尺寸" in msg for msg in wrong_dim["hard_fails"]))

            # 4. Fused paving & site colors triggers hard fail.
            fused_job = deepcopy(job)
            fused_job["layers"][1]["children"][0]["color"] = "EE6B0D"
            fused_job["layers"][2]["children"][0]["color"] = "EB6C10"
            fused = audit_board_aesthetics(preview_path=valid_img, job=fused_job, registration=reg, expected_size=(840, 594))
            self.assertFalse(fused["passed"])
            self.assertTrue(any("融合" in msg for msg in fused["hard_fails"]))

            # 5. Low-contrast text triggers hard fail.
            bad_text_job = deepcopy(job)
            bad_text_job["texts"] = [{"pt": 18, "color": "F0EFE9"}]
            bad_text = audit_board_aesthetics(preview_path=valid_img, job=bad_text_job, registration=reg, expected_size=(840, 594))
            self.assertFalse(bad_text["passed"])
            self.assertTrue(any("WCAG" in msg for msg in bad_text["hard_fails"]))

    def test_real_boards_pass_when_present(self):
        batches = [
            (SKILL.parent / "验证结果" / "草坪叠加终校", ("意向参考版", "暗底夜景")),
            (
                SKILL.parent / "验证结果" / "美学融合终校",
                ("意向参考版", "扁平小清新矢量", "暗底夜景", "自定义品牌约束"),
            ),
        ]
        for root, style_names in batches:
            for style_name in style_names:
                board_dir = root / style_name
                if not (board_dir / "print-job.json").is_file():
                    continue
                job = json.loads((board_dir / "print-job.json").read_text(encoding="utf-8"))
                reg = json.loads((board_dir / "registration.json").read_text(encoding="utf-8"))
                aud = json.loads((board_dir / "audit.json").read_text(encoding="utf-8")) if (board_dir / "audit.json").is_file() else None
                preview = Path(job["preview"])
                if not preview.is_file():
                    continue
                res = audit_board_aesthetics(preview_path=preview, job=job, registration=reg, verify_report=aud, expected_size=tuple(job["size"]))
                with self.subTest(batch=root.name, board=style_name):
                    self.assertTrue(res["visual_review_completed"])
                    self.assertTrue(res["passed"], res["hard_fails"])
                    self.assertGreaterEqual(res["total_score"], 80)

    def test_markdown_local_links_valid(self):
        for rel in ("SKILL.md", "references/aesthetic-system.md", "references/visual-hierarchy.md", "references/acceptance.md"):
            file = SKILL / rel
            body = file.read_text(encoding="utf-8")
            links = [
                link.strip("<>").split("#", 1)[0]
                for link in re.findall(r"\]\((<[^>]+>|[^)]+)\)", body)
                if not link.startswith(("https://", "http://", "codex://"))
            ]
            missing = [item for item in links if not (file.parent / item).is_file()]
            self.assertEqual(missing, [], f"Broken local links in {rel}: {missing}")


if __name__ == "__main__":
    unittest.main(verbosity=2)

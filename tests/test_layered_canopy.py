import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ezdxf
from ezdxf.path import make_path
import numpy as np
from PIL import Image
from shapely.geometry import LineString, Point, Polygon, box, mapping
from shapely.ops import unary_union

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import landscape_cli
import layered_canopy
import offline_grading
import planting_strata
import render_layered_sheet
import shrub_linework
from concept_grading import Parcel


def _sample_two_group_brief(include_shrub_balls=True):
    parcel = box(0, 0, 56, 30)
    road = box(0, 0, 56, 4)
    g1_outer = [(2, 8), (8, 6.5), (16, 7.5), (22, 11), (24, 17), (22, 24), (15, 27), (6, 26), (2, 21), (1.5, 13)]
    g2_outer = [(34, 8), (42, 7), (52, 8.5), (54, 14), (52, 22), (45, 25), (37, 23), (33, 17), (32.5, 12)]
    return {
        "plantable": mapping(parcel),
        "protected": [mapping(road)],
        "include_shrub_balls": include_shrub_balls,
        "groups": [
            {
                "id": "G1",
                "outer": g1_outer,
                "widths_m": [1.35, 1.05],
                "return_radii_m": [1.10, 0.90],
                "dividers": [
                    {"band": 1, "at": 0.12, "sagitta": 0.15},
                    {"band": 1, "at": 0.45, "sagitta": -0.15},
                    {"band": 1, "at": 0.78, "sagitta": 0.15},
                    {"band": 2, "at": 0.24, "sagitta": -0.12},
                    {"band": 2, "at": 0.62, "sagitta": 0.12},
                ],
                "species": [["小叶栀子", "杜鹃", "阔叶麦冬"], ["金叶女贞", "茶梅", "海桐"]],
                "core_species": "南天竹",
                "outer_radius_m": 0.8,
                "min_component_area_m2": 4.5,
                "min_component_width_m": 1.4,
            },
            {
                "id": "G2",
                "outer": g2_outer,
                "widths_m": [1.20, 0.95],
                "return_radii_m": [0.95, 0.80],
                "dividers": [
                    {"band": 1, "at": 0.18, "sagitta": 0.14},
                    {"band": 1, "at": 0.64, "sagitta": -0.14},
                ],
                "species": [["阔叶麦冬", "杜鹃", "小叶栀子"], ["茶梅", "金叶女贞", "海桐"]],
                "core_species": "八角金盘",
                "outer_radius_m": 0.8,
                "min_component_area_m2": 4.5,
                "min_component_width_m": 1.4,
            },
        ],
        "canopy": {
            "stock": {
                "朴树": {"role": "high", "height_m": 8.5, "crown_m": 4.6, "soil_radius_m": 0.65, "source": "测试表"},
                "金桂": {"role": "mid", "height_m": 4.8, "crown_m": 3.4, "soil_radius_m": 0.55, "source": "测试表"},
                "鸡爪槭": {"role": "low", "height_m": 3.3, "crown_m": 2.6, "soil_radius_m": 0.45, "source": "测试表"},
                "茶梅球": {"role": "ball", "height_m": 1.0, "crown_m": 1.3, "soil_radius_m": 0.30, "source": "测试表"},
            },
            "view_from_m": [28.0, 2.0],
            "groups": [
                {"group_id": "G1", "counts": {"朴树": 2, "金桂": 2, "鸡爪槭": 2, "茶梅球": 3}, "focus_m": [13.0, 17.0]},
                {"group_id": "G2", "counts": {"朴树": 1, "金桂": 2, "鸡爪槭": 2, "茶梅球": 2}, "focus_m": [43.0, 16.0]},
            ],
        },
    }


class LayeredCanopyTests(unittest.TestCase):
    def test_rules_schema_and_three_cad_evidence(self):
        rules = layered_canopy.RULES
        for cad_key in ("zw", "ankang", "huachuan09"):
            self.assertIn(cad_key, rules["cad_evidence"])
        for tier_key in ("high", "mid", "low", "ball"):
            self.assertIn(tier_key, rules["tiers"])
        self.assertIn("adjustable_shrub_linework", rules)
        self.assertIn("group_overrides", rules["adjustable_shrub_linework"]["controls"])
        self.assertGreaterEqual(len(rules["default_zhejiang_stock"]), 10)

    def test_shrub_ball_option_precedence_and_strict_zero_when_off(self):
        self.assertTrue(layered_canopy.resolve_shrub_balls_option({}))
        self.assertFalse(layered_canopy.resolve_shrub_balls_option({"include_shrub_balls": False}))
        self.assertTrue(
            layered_canopy.resolve_shrub_balls_option(
                {"include_shrub_balls": False}, section={"include_shrub_balls": True}
            )
        )
        self.assertFalse(
            layered_canopy.resolve_shrub_balls_option(
                {"include_shrub_balls": True}, section={"include_shrub_balls": True}, site={"include_shrub_balls": False}
            )
        )
        self.assertTrue(
            layered_canopy.resolve_shrub_balls_option(
                {"include_shrub_balls": False},
                section={"include_shrub_balls": False},
                site={"include_shrub_balls": False},
                cli_override=True,
            )
        )

        brief = _sample_two_group_brief(include_shrub_balls=True)
        with tempfile.TemporaryDirectory() as tmp:
            out_off = Path(tmp) / "off.dxf"
            res = shrub_linework.write_project(brief, out_off, shrub_balls_override=False)
            doc = ezdxf.readfile(out_off)
            audit = doc.audit()
            self.assertFalse(audit.errors or audit.fixes)
            self.assertFalse(res["include_shrub_balls"])
            self.assertEqual(res["tier_summary"]["ball"], 0)
            self.assertEqual(res["omitted_balls"], {"茶梅球": 5})
            self.assertEqual(len(list(doc.modelspace().query('CIRCLE[layer=="SHRUB-BALL"]'))), 0)
            self.assertEqual(len(list(doc.modelspace().query('CIRCLE[layer=="TREE-HIGH"]'))), 3)
            self.assertEqual(len(list(doc.modelspace().query('CIRCLE[layer=="TREE-MID"]'))), 4)
            self.assertEqual(len(list(doc.modelspace().query('CIRCLE[layer=="TREE-LOW"]'))), 4)
            depths = res["canopy"]["tier_depth_stats_m"]
            self.assertGreater(depths["high"]["median_m"], depths["low"]["median_m"])

    def test_shrub_balls_on_depth_spacing_and_xdata(self):
        brief = _sample_two_group_brief(include_shrub_balls=False)
        with tempfile.TemporaryDirectory() as tmp:
            out_on = Path(tmp) / "on.dxf"
            res = shrub_linework.write_project(brief, out_on, shrub_balls_override=True)
            doc = ezdxf.readfile(out_on)
            audit = doc.audit()
            self.assertFalse(audit.errors or audit.fixes)
            self.assertTrue(res["include_shrub_balls"])
            self.assertEqual(res["tier_summary"]["ball"], 5)
            self.assertEqual(len(list(doc.modelspace().query('CIRCLE[layer=="SHRUB-BALL"]'))), 5)
            depths = res["canopy"]["tier_depth_stats_m"]
            self.assertGreater(depths["high"]["median_m"], depths["mid"]["median_m"])
            self.assertGreater(depths["mid"]["median_m"], depths["low"]["median_m"])
            self.assertGreater(depths["low"]["median_m"], depths["ball"]["median_m"])
            self.assertLess(depths["ball"]["median_m"], depths["high"]["median_m"])
            for ent in doc.modelspace().query("CIRCLE"):
                xdata = ent.get_xdata(layered_canopy.CANOPY_APP)
                self.assertGreaterEqual(len(xdata), 7)

    def test_freely_adjustable_layers_1_to_4_and_auto(self):
        brief = _sample_two_group_brief(include_shrub_balls=True)
        with tempfile.TemporaryDirectory() as tmp:
            for mode, expected_offsets in ((1, 0), (2, 1), (3, 2), (4, 3), ("auto", None)):
                out = Path(tmp) / f"layers_{mode}.dxf"
                ov = {"shrub_layers": mode, "auto_dividers": True}
                res = shrub_linework.write_project(brief, out, shrub_linework_overrides=ov)
                doc = ezdxf.readfile(out)
                audit = doc.audit()
                self.assertFalse(audit.errors or audit.fixes)
                self.assertEqual(res["status"], "ok")
                for grp in res["groups"]:
                    if expected_offsets is not None:
                        self.assertEqual(grp["actual_offsets"], expected_offsets)
                        self.assertEqual(grp["actual_layers"], expected_offsets + 1)
                    else:
                        self.assertGreaterEqual(grp["actual_layers"], 3)
                # Verify closed shrub rings and exact hatch area closure
                outer_polys = []
                for ent in doc.modelspace().query('LWPOLYLINE[layer=="SHRUB-EDGE"]'):
                    self.assertTrue(ent.closed)
                    pts = [(v.x, v.y) for v in make_path(ent).flattening(0.002)]
                    outer_polys.append(Polygon(pts))
                hatches = []
                for h in doc.modelspace().query("HATCH"):
                    rings = [[(x, y) for x, y, _ in loop.vertices] for loop in h.paths]
                    hatches.append(Polygon(rings[0], rings[1:]))
                u_outer = unary_union(outer_polys)
                u_hatches = unary_union(hatches)
                self.assertLess(sum(p.area for p in hatches) - u_hatches.area, 1e-6)
                self.assertLess(
                    u_hatches.symmetric_difference(u_outer).area / max(u_outer.area, 1e-6),
                    5e-4,
                )
                for go, gh in zip(
                    sorted(u_outer.geoms, key=lambda g: g.bounds),
                    sorted(u_hatches.geoms, key=lambda g: g.bounds),
                ):
                    self.assertLessEqual(go.exterior.hausdorff_distance(gh.exterior), 0.005)
                if expected_offsets == 0:
                    self.assertEqual(len(list(doc.modelspace().query("ARC"))), 0)
                else:
                    self.assertGreater(len(list(doc.modelspace().query("ARC"))), 0)

    def test_custom_widths_band_scale_and_safe_return_radii_clamping(self):
        brief = _sample_two_group_brief(include_shrub_balls=False)
        brief["groups"][0]["shrub_layers"] = 2
        domain = box(0, 0, 56, 30)
        # CLI widths override spec shrub_layers and clamp stale large return_radii_m
        resolved = shrub_linework.resolve_shrub_linework_spec(
            domain,
            brief["groups"][0],
            brief=brief,
            overrides={"widths_m": [0.85, 0.75, 0.70]},
            group_id="G1",
        )
        self.assertEqual(resolved["widths_m"], [0.85, 0.75, 0.70])
        self.assertEqual(resolved["resolved_target_layers"], 4)
        for r, w in zip(resolved["return_radii_m"], resolved["widths_m"]):
            self.assertLessEqual(r, w * 0.85)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "scaled.dxf"
            res = shrub_linework.write_project(
                brief,
                out,
                shrub_linework_overrides={"widths_m": [0.90, 0.80, 0.75], "band_scale": 0.95, "auto_dividers": True},
            )
            self.assertEqual(res["groups"][0]["actual_layers"], 4)
            self.assertEqual(res["groups"][0]["applied_widths_m"], [0.855, 0.76, 0.7125])

    def test_per_group_overrides_and_divider_modes(self):
        brief = _sample_two_group_brief(include_shrub_balls=True)
        parsed_layers = shrub_linework.parse_group_layers_option("G1=4,G2=2")
        parsed_widths = shrub_linework.parse_group_widths_option("G1=1.05/0.90/0.80;G2=1.35")
        self.assertEqual(parsed_layers, {"G1": 4, "G2": 2})
        self.assertEqual(parsed_widths, {"G1": [1.05, 0.9, 0.8], "G2": [1.35]})

        args = type("Args", (), {"group_layers": "G1=4,G2=2", "group_widths": "G1=1.05/0.90/0.80;G2=1.35", "divider_mode": "hybrid"})()
        ov = shrub_linework.build_linework_overrides_from_args(args)
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "per_group.dxf"
            res = shrub_linework.write_project(brief, out, shrub_linework_overrides=ov)
            by_id = {g["id"]: g for g in res["groups"]}
            self.assertEqual(by_id["G1"]["actual_layers"], 4)
            self.assertEqual(by_id["G1"]["applied_widths_m"], [1.05, 0.9, 0.8])
            self.assertEqual(by_id["G2"]["actual_layers"], 2)
            self.assertEqual(by_id["G2"]["applied_widths_m"], [1.35])
            self.assertEqual(res["shrub_linework_summary"]["group_layers"], {"G1": 4, "G2": 2})

    def test_residential_three_tier_ball_toggle_and_adjustable_layers(self):
        p1, p2 = box(0, 0, 18, 14), box(22, 0, 36, 12)
        brief = {
            "plantable": mapping(unary_union([p1, p2])),
            "include_shrub_balls": True,
            "residential": {
                "stock": {
                    "朴树": {"role": "high", "height_m": 8.5, "crown_m": 4.2, "soil_radius_m": 0.6, "source": "表"},
                    "金桂": {"role": "mid", "height_m": 4.8, "crown_m": 3.2, "soil_radius_m": 0.5, "source": "表"},
                    "鸡爪槭": {"role": "low", "height_m": 3.2, "crown_m": 2.4, "soil_radius_m": 0.4, "source": "表"},
                    "茶梅球": {"role": "ball", "height_m": 1.0, "crown_m": 1.2, "soil_radius_m": 0.3, "source": "表"},
                    "阔叶麦冬": {"role": "ground", "source": "表"},
                    "茶梅": {"role": "ground", "source": "表"},
                    "南天竹": {"role": "ground", "source": "表"},
                    "八角金盘": {"role": "ground", "source": "表"},
                }
            },
            "sites": [
                {
                    "id": "S1",
                    "form": "island",
                    "basis": "宽岛三层乔木+可切换灌木球",
                    "boundary": mapping(p1),
                    "wood": {"朴树": 1, "金桂": 1, "鸡爪槭": 1, "茶梅球": 2},
                    "minimum": {"high": 1, "ball": 2},
                    "floor": ["阔叶麦冬", "茶梅", "南天竹", "八角金盘"],
                },
                {
                    "id": "S2",
                    "form": "grove",
                    "basis": "自然树丛单地块关闭灌木球",
                    "boundary": mapping(p2),
                    "include_shrub_balls": False,
                    "wood": {"朴树": 1, "鸡爪槭": 1, "茶梅球": 2},
                    "floor": ["阔叶麦冬", "茶梅", "南天竹"],
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_mix = Path(tmp) / "mix.dxf"
            res_mix = shrub_linework.write_project(
                brief,
                out_mix,
                shrub_linework_overrides={"group_overrides": {"S1": {"shrub_layers": 4, "widths_m": [1.1, 0.9, 0.8]}}},
            )
            self.assertEqual(res_mix["status"], "ok")
            by_site = {s["id"]: s for s in res_mix["sites"]}
            self.assertTrue(by_site["S1"]["shrub_balls_enabled"])
            self.assertFalse(by_site["S2"]["shrub_balls_enabled"])
            self.assertEqual(by_site["S1"]["counts"].get("ball", 0), 2)
            self.assertEqual(by_site["S2"]["counts"].get("ball", 0), 0)
            self.assertEqual(by_site["S1"]["shrub_layers_actual"], 4)

            out_off = Path(tmp) / "all_off.dxf"
            res_off = shrub_linework.write_project(brief, out_off, shrub_balls_override=False)
            doc_off = ezdxf.readfile(out_off)
            self.assertEqual(res_off["status"], "ok")
            self.assertFalse(res_off["include_shrub_balls"])
            self.assertEqual(res_off["tier_summary"]["ball"], 0)
            self.assertEqual(len(list(doc_off.modelspace().query('CIRCLE[layer=="灌木球"]'))), 0)

    def test_planting_strata_shrub_ball_toggle(self):
        book = offline_grading.read_json(offline_grading.REFS / "planting-strata.json")
        profile = offline_grading.read_json(offline_grading.REFS / "zw-grading-options.json")["options"][0]
        site = Parcel(box(0, 0, 56, 100))
        base_settings = dict(
            style="traditional_garden",
            mix="flower",
            interval=0.2,
            scale=200,
            grid=0.4,
            trees=11,
            shrubs=9,
            balls=4,
        )
        r_on = offline_grading.generate_option(site, profile, book, dict(base_settings, include_shrub_balls=True))
        r_off = offline_grading.generate_option(site, profile, book, dict(base_settings, include_shrub_balls=False))
        mid_on = r_on[5]
        mid_off = r_off[5]
        self.assertEqual(sum(1 for t in mid_on if t["form"] == "ball"), 4)
        self.assertEqual(sum(1 for t in mid_off if t["form"] == "ball"), 0)
        self.assertEqual(sum(1 for t in mid_off if t["form"] == "shrub"), 9)
        with tempfile.TemporaryDirectory() as tmp:
            out_off = Path(tmp) / "no_balls.dxf"
            offline_grading.write_drawing(out_off, site, r_off, profile, [], dict(base_settings, include_shrub_balls=False))
            doc = ezdxf.readfile(out_off)
            self.assertEqual(len(list(doc.modelspace().query('CIRCLE[layer=="TOPIARY"]'))), 0)
        with self.assertRaises(ValueError):
            offline_grading.generate_option(site, profile, book, dict(base_settings, include_shrub_balls="no"))

    def test_cli_sdk_and_render_sheet(self):
        brief = _sample_two_group_brief(include_shrub_balls=True)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            brief_path = tmp_dir / "brief.json"
            brief_path.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
            dxf_on = tmp_dir / "on.dxf"
            rep_on = tmp_dir / "on.json"
            png_on = tmp_dir / "on.png"
            dxf_off = tmp_dir / "off.dxf"
            rep_off = tmp_dir / "off.json"
            png_off = tmp_dir / "off.png"
            cmp_png = tmp_dir / "compare.png"

            sdk_res = landscape_cli.call_tool(
                "landscape_layered_planting",
                {
                    "brief": str(brief_path),
                    "output": str(dxf_on),
                    "report": str(rep_on),
                    "include_shrub_balls": True,
                    "group_layers": "G1=4,G2=3",
                    "auto_dividers": True,
                    "render_sheet": str(png_on),
                },
            )
            self.assertEqual(sdk_res["status"], "ok")
            self.assertTrue(sdk_res["include_shrub_balls"])
            self.assertEqual(sdk_res["shrub_linework_summary"]["group_layers"], {"G1": 4, "G2": 3})
            self.assertTrue(png_on.is_file())
            with Image.open(png_on) as im:
                self.assertEqual(im.size, (1800, 863))

            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPTS_DIR / "landscape_cli.py"),
                    "layered-planting",
                    "--brief",
                    str(brief_path),
                    "--output",
                    str(dxf_off),
                    "--report",
                    str(rep_off),
                    "--no-shrub-balls",
                    "--shrub-layers",
                    "2",
                    "--auto-dividers",
                    "--render-sheet",
                    str(png_off),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)
            cli_payload = json.loads(proc.stdout)
            self.assertFalse(cli_payload["include_shrub_balls"])
            self.assertEqual(cli_payload["tier_summary"]["ball"], 0)
            self.assertEqual(cli_payload["shrub_linework_summary"]["group_layers"], {"G1": 2, "G2": 2})
            self.assertTrue(png_off.is_file())

            render_layered_sheet.render_comparison_sheet(
                [
                    {"dxf": dxf_off, "label": "关闭灌木球 · 2层", "caption": "零灌木球实体"},
                    {"dxf": dxf_on, "label": "开启灌木球 · 分组4/3层", "caption": "按组团自由调层"},
                ],
                cmp_png,
                brief=brief,
            )
            self.assertTrue(cmp_png.is_file())
            with Image.open(cmp_png) as im:
                self.assertEqual(im.size[0], 1800)

            cmp4_png = tmp_dir / "compare4.png"
            render_layered_sheet.render_comparison_sheet(
                [
                    {"dxf": dxf_off, "label": "案1"},
                    {"dxf": dxf_on, "label": "案2"},
                    {"dxf": dxf_off, "label": "案3"},
                    {"dxf": dxf_on, "label": "案4"},
                ],
                cmp4_png,
                brief=brief,
            )
            self.assertTrue(cmp4_png.is_file())
            with Image.open(cmp4_png) as im4:
                self.assertEqual(im4.size[0], 1800)
                self.assertGreater(im4.size[1], 1200)


if __name__ == "__main__":
    unittest.main()

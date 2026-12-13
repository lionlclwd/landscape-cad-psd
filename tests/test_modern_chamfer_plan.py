import json
import math
import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf
import numpy as np
from shapely.geometry import LineString, Point

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import modern_chamfer_plan as engine


class ModernChamferGeometryTests(unittest.TestCase):
    def test_fillet_and_chamfer_fillet_tangency_and_bulge(self):
        rect = [[0, 0], [20, 0], [20, 12], [0, 12]]
        xyb_fillet, meta = engine.apply_corners(rect, default_corner={"mode": "fillet", "r": 2.0})
        self.assertEqual(len(xyb_fillet), 8)
        expected_bulge = math.tan(math.pi / 8.0)
        for idx in (0, 2, 4, 6):
            self.assertAlmostEqual(xyb_fillet[idx, 2], expected_bulge, places=7)
        audit = engine.audit_polygon_angles_and_tangency(xyb_fillet, angle_family_deg=[0, 90])
        self.assertEqual(audit["fillet_arc_count"], 4)
        self.assertLess(audit["max_tangency_error_deg"], 1e-4)
        self.assertEqual(audit["out_of_family_edges"], [])

        xyb_cf, cf_meta = engine.apply_corners(
            rect,
            default_corner={"mode": "chamfer_fillet", "d": 3.0, "r": 0.6},
        )
        self.assertEqual(len(xyb_cf), 16)
        audit_cf = engine.audit_polygon_angles_and_tangency(xyb_cf, angle_family_deg=[0, 45, 90, 135])
        self.assertEqual(audit_cf["fillet_arc_count"], 8)
        self.assertLess(audit_cf["max_tangency_error_deg"], 1e-4)
        self.assertEqual(audit_cf["out_of_family_edges"], [])
        self.assertGreater(cf_meta[0]["remaining_face_m"], 3.0)

    def test_cw_reversal_preserves_asymmetric_chamfer_world_geometry(self):
        ccw_rect = [[0, 0], [10, 0], [10, 8], [0, 8]]
        cw_rect = list(reversed(ccw_rect))
        xyb_ccw, _ = engine.apply_corners(
            ccw_rect,
            vertex_overrides={1: {"mode": "chamfer", "d1": 3.0, "d2": 1.0}},
        )
        xyb_cw, _ = engine.apply_corners(
            cw_rect,
            vertex_overrides={2: {"mode": "chamfer", "d1": 1.0, "d2": 3.0}},
        )
        poly_ccw = engine.xyb_to_polygon(xyb_ccw)
        poly_cw = engine.xyb_to_polygon(xyb_cw)
        self.assertLess(poly_ccw.symmetric_difference(poly_cw).area, 1e-8)

    def test_corner_collision_and_micro_fillet_overflow_rejected(self):
        rect = [[0, 0], [6, 0], [6, 6], [0, 6]]
        with self.assertRaisesRegex(ValueError, "双端倒角退距之和"):
            engine.apply_corners(rect, default_corner={"mode": "fillet", "r": 3.0})
        with self.assertRaisesRegex(ValueError, "吞没切角直线面"):
            engine.apply_corners(
                [[0, 0], [20, 0], [20, 20], [0, 20]],
                default_corner={"mode": "chamfer_fillet", "d": 1.0, "r": 2.0},
            )

    def test_ribbon_equal_width_chamfer_and_concentric_fillet(self):
        width = 4.0
        axis_90 = [[0, 0], [20, 0], [20, 20]]
        xyb_sharp_inner, meta_sharp = engine.build_ribbon_xyb(
            axis_90,
            width_m=width,
            bend_mode="chamfer",
            bend_chamfers_m={1: {"d_inner": 0.0}},
        )
        self.assertTrue(engine.xyb_to_polygon(xyb_sharp_inner).is_valid)
        self.assertAlmostEqual(meta_sharp[0]["left_d_m"], 0.0, places=4)
        self.assertAlmostEqual(meta_sharp[0]["right_d_m"], width * (2.0 - math.sqrt(2.0)), places=4)
        outer_chamfer_line = LineString([xyb_sharp_inner[1, :2], xyb_sharp_inner[2, :2]])
        self.assertAlmostEqual(Point(18.0, 2.0).distance(outer_chamfer_line), width, places=6)

        xyb_both, meta_both = engine.build_ribbon_xyb(
            axis_90,
            width_m=width,
            bend_mode="chamfer",
            bend_chamfers_m=3.0,
        )
        self.assertAlmostEqual(
            meta_both[0]["right_d_m"] - meta_both[0]["left_d_m"],
            width * (2.0 - math.sqrt(2.0)),
            places=3,
        )
        outer_seg = LineString([xyb_both[1, :2], xyb_both[2, :2]])
        inner_mid = Point(0.5 * (xyb_both[5, :2] + xyb_both[6, :2]))
        self.assertAlmostEqual(inner_mid.distance(outer_seg), width, places=6)
        self.assertTrue(engine.xyb_to_polygon(xyb_both).is_valid)

        with self.assertRaisesRegex(ValueError, "等宽斜切退距不足"):
            engine.build_ribbon_xyb(axis_90, width_m=width, bend_mode="chamfer", bend_chamfers_m=0.5)

        xyb_fillet, meta_fillet = engine.build_ribbon_xyb(
            axis_90,
            width_m=width,
            bend_mode="fillet",
            bend_radii_m=6.0,
        )
        self.assertAlmostEqual(meta_fillet[0]["right_radius_m"] - meta_fillet[0]["left_radius_m"], width, places=6)
        audit_ribbon = engine.audit_polygon_angles_and_tangency(xyb_fillet)
        self.assertLess(audit_ribbon["max_tangency_error_deg"], 1e-4)

        with self.assertRaisesRegex(ValueError, "同心圆角内半径不足"):
            engine.build_ribbon_xyb(axis_90, width_m=width, bend_mode="fillet", bend_radii_m=2.0)

    def test_inset_xyb_exact_and_concave_l_island(self):
        l_shape = [[0, 0], [18, 0], [18, 5], [7, 5], [7, 11], [0, 11]]
        outer_xyb, _ = engine.apply_corners(
            l_shape,
            default_corner={"mode": "chamfer", "d": 1.2},
            vertex_overrides={3: {"mode": "crisp"}},
        )
        audit_l = engine.audit_polygon_angles_and_tangency(outer_xyb)
        self.assertGreaterEqual(audit_l["min_interior_angle_deg"], 134.9)
        self.assertTrue(any(angle > 269.0 for angle in audit_l["interior_angles_deg"]))

        inner_xyb = engine.inset_xyb_exact(outer_xyb, 0.45)
        self.assertTrue(engine.xyb_to_polygon(outer_xyb).covers(engine.xyb_to_polygon(inner_xyb)))

        cf_outer, _ = engine.apply_corners(
            [[0, 0], [14, 0], [14, 8], [0, 8]],
            default_corner={"mode": "chamfer_fillet", "d": 2.0, "r": 0.35},
        )
        cf_inner = engine.inset_xyb_exact(cf_outer, 0.45)
        self.assertTrue(engine.xyb_to_polygon(cf_outer).covers(engine.xyb_to_polygon(cf_inner)))

    def test_paving_seams_include_border_and_top_strip_cross_joints(self):
        poly = engine.xyb_to_polygon(
            engine.apply_corners([[0, 0], [10, 0], [10, 4.5], [0, 4.5]], default_corner={"mode": "chamfer", "d": 1.2})[0]
        )
        res = engine.generate_paving_seams(poly, angle_deg=0.0, pitch_m=1.0, length_m=2.0, border_width_m=0.3)
        self.assertTrue(res["border_absorbed"])
        self.assertEqual(res["sliver_count"], 0)
        max_y = max(max(c[1] for c in line.coords) for line in res["lines"])
        self.assertGreater(max_y, 4.0)


class ModernChamferMasterplanEndToEndTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.brief_path = self.folder / "brief.json"
        self.out_dxf = self.folder / "plan.dxf"
        self.out_report = self.folder / "report.json"
        self.cfg = {
            "project": {
                "name": "商业综合体测试总图",
                "units": "m",
                "angle_family_deg": [0, 45, 90, 135],
                "angle_tolerance_deg": 2.0,
                "strict_angle_family": True,
                "allow_priority_carve": True,
                "require_connected_circulation": True,
            },
            "site": {
                "boundary": {
                    "points_m": [[0, 0], [60, 0], [60, 40], [0, 40]],
                    "default_corner": {"mode": "fillet", "r": 4.0},
                },
                "exclusions": [
                    {
                        "id": "BLDG-A",
                        "kind": "building",
                        "points_m": [[16, 18], [44, 18], [44, 34], [16, 34]],
                    }
                ],
                "roads": [
                    {
                        "id": "ROAD-S",
                        "kind": "road",
                        "points_m": [[-10, -10], [70, -10], [70, 0], [-10, 0]],
                    }
                ],
            },
            "elements": [
                {
                    "id": "PLAZA-MAIN",
                    "role": "paving_main",
                    "zone": "01",
                    "why": "暖米商业主广场基底",
                    "priority": 1,
                    "paving_module": {"angle_deg": 0.0, "pitch_m": 1.2, "length_m": 2.4, "border_width_m": 0.3},
                    "geometry": {
                        "type": "polygon",
                        "points_m": [[0, 0], [60, 0], [60, 40], [0, 40]],
                        "default_corner": {"mode": "fillet", "r": 4.0},
                    },
                },
                {
                    "id": "RIBBON-SW",
                    "role": "paving_ribbon",
                    "zone": "01",
                    "why": "西南角等宽斜切引导折带",
                    "priority": 10,
                    "geometry": {
                        "type": "ribbon",
                        "axis_m": [[6, 12], [28, 12], [28, 17]],
                        "width_m": 4.0,
                        "bend_mode": "chamfer",
                        "bend_chamfers_m": {1: {"d_inner": 0.0}},
                    },
                },
                {
                    "id": "RED-RUNNER",
                    "role": "red_runner",
                    "zone": "02",
                    "why": "沿南街连续暗红慢跑活力带",
                    "priority": 12,
                    "geometry": {
                        "type": "ribbon",
                        "axis_m": [[6, 2], [54, 2]],
                        "width_m": 1.8,
                        "bend_mode": "miter",
                    },
                },
                {
                    "id": "DRIVE-NE",
                    "role": "paving_cool",
                    "zone": "03",
                    "why": "东北角同心圆角车行通道",
                    "priority": 11,
                    "geometry": {
                        "type": "ribbon",
                        "axis_m": [[48, 8], [48, 30], [56, 30]],
                        "width_m": 4.5,
                        "bend_mode": "fillet",
                        "bend_radii_m": 5.5,
                    },
                },
                {
                    "id": "ISLAND-SW",
                    "role": "lawn",
                    "zone": "01",
                    "why": "西南切角微圆角压顶绿岛",
                    "priority": 20,
                    "geometry": {
                        "type": "island",
                        "points_m": [[6, 4.5], [22, 4.5], [22, 9.5], [6, 9.5]],
                        "default_corner": {"mode": "chamfer_fillet", "d": 1.4, "r": 0.45},
                        "coping_width_m": 0.45,
                    },
                },
                {
                    "id": "ISLAND-NW",
                    "role": "bed",
                    "zone": "04",
                    "why": "西北L形切角压顶灌木岛",
                    "priority": 20,
                    "geometry": {
                        "type": "island",
                        "points_m": [[4, 20], [13, 20], [13, 24], [8, 24], [8, 32], [4, 32]],
                        "default_corner": {"mode": "chamfer", "d": 1.0},
                        "vertex_overrides": {3: {"mode": "crisp"}},
                        "coping_width_m": 0.4,
                    },
                },
                {
                    "id": "FOUNTAIN-POCKET",
                    "role": "fountain",
                    "zone": "01",
                    "why": "斜切口袋圆形焦点水景",
                    "priority": 25,
                    "geometry": {"type": "circle", "center_m": [35, 9], "radius_m": 2.0},
                },
                {
                    "id": "TREE-01",
                    "role": "tree",
                    "zone": "01",
                    "why": "西南绿岛骨架乔木",
                    "species": "香樟（方案建议）",
                    "root_radius_m": 1.0,
                    "geometry": {"type": "circle", "center_m": [14, 7], "radius_m": 2.4},
                },
            ],
            "checks": [
                {"name": "南向主折带净宽4m", "route_m": [[8, 12], [28, 12], [28, 16]], "width_m": 4.0},
                {"name": "喷泉口袋环绕净距2m", "pocket_focal_id": "FOUNTAIN-POCKET", "min_clearance_m": 2.0},
                {"name": "西南绿岛最小面积", "object_id": "ISLAND-SW", "min_area_m2": 35.0},
            ],
            "pending": ["消防转弯扫掠及顶板覆土须专项复核"],
        }

    def run_build(self):
        self.brief_path.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), "utf-8")
        return engine.build_chamfer_masterplan(self.brief_path, self.out_dxf, self.out_report)

    def assert_rejected(self, pattern: str):
        with self.assertRaisesRegex(ValueError, pattern):
            self.run_build()
        self.assertFalse(self.out_dxf.exists())
        self.assertFalse(self.out_report.exists())

    def test_full_masterplan_compile_readback_and_no_overwrite(self):
        result = self.run_build()
        self.assertEqual(result["status"], "verified_chamfer_masterplan")
        self.assertEqual(result["readback"]["audit_errors"], 0)
        self.assertEqual(result["readback"]["audit_fixes"], 0)
        self.assertGreater(result["summary"]["fillet_arc_count"], 8)
        self.assertLess(result["summary"]["max_tangency_error_deg"], 0.01)
        self.assertGreater(result["summary"]["paving_joint_count"], 40)
        doc = ezdxf.readfile(self.out_dxf)
        self.assertEqual(doc.dxfversion, "AC1032")
        self.assertEqual(doc.header["$MEASUREMENT"], 1)
        with self.assertRaisesRegex(ValueError, "禁止覆盖"):
            engine.build_chamfer_masterplan(self.brief_path, self.out_dxf, self.out_report)

    def test_folded_divisions_clip_at_planters_and_keep_model_units(self):
        self.cfg['project']['units'] = 'mm'
        self.cfg['division_runs'] = [dict(id='FIELD', why='穿行带转入门厅', host_ids=['PLAZA-MAIN'],
                                          axis_m=[[2,7],[25,7],[30,12],[48,12]], offsets_m=[0,0.3])]
        result = self.run_build()
        data = json.loads(self.out_report.read_text('utf-8'))
        entities = list(ezdxf.readfile(self.out_dxf).modelspace().query('LWPOLYLINE[layer=="MC-PAVING-DIVISION"]'))
        self.assertEqual(result['summary']['division_run_count'], 1)
        self.assertEqual(len(entities), data['division_runs'][0]['segment_count'])
        self.assertTrue(any(len(entity) >= 3 for entity in entities))
        for entity in entities:
            path = LineString(np.asarray(entity.get_points('xy')) / 1000)
            self.assertGreater(path.distance(Point(14, 7)), 2.1)
            self.assertEqual(entity.get_xdata(engine.APP_ID)[0].value, 'FIELD')

    def test_division_reuses_path_when_entrance_moves(self):
        source = self.cfg['elements'][1]['geometry']
        source['bend_mode'] = 'miter'
        self.cfg['division_runs'] = [dict(id='GUIDE', why='入园转折', host_ids=['RIBBON-SW'],
                                          axis_from='RIBBON-SW', offsets_m=[0.5])]
        first = engine._validate_and_compile(self.cfg)['divisions'][0]['parts'][0]
        source['axis_m'][-1][0] += 2
        source['axis_m'][-2][0] += 2
        second = engine._validate_and_compile(self.cfg)['divisions'][0]['parts'][0]
        self.assertEqual(first.coords[0], second.coords[0])
        self.assertAlmostEqual(second.coords[-1][0]-first.coords[-1][0],2)

    def test_line_language_rejects_unrelated_direction_and_non_paving_hosts(self):
        spec = dict(id='FOLD', why='分缝', host_ids=['PLAZA-MAIN'], axis_m=[[2,5],[26,9]])
        self.cfg['division_runs'] = [spec]
        self.assert_rejected('游离角度')
        spec.update(axis_m=[[2,5],[26,5]], host_ids=['ISLAND-SW'])
        self.assert_rejected('步行铺装面')
        spec.update(host_ids=['PLAZA-MAIN'], offsets_m=[0,0])
        self.assert_rejected('分割线重叠')

    def test_width_cannot_borrow_a_different_traffic_surface(self):
        self.cfg['checks'][0]['allowed_roles'] = ['driveway']
        self.assert_rejected('净宽核查')

    def test_reject_acute_dead_wedge_in_softscape(self):
        self.cfg["elements"].append(
            {
                "id": "BAD-WEDGE",
                "role": "bed",
                "zone": "99",
                "why": "锐角尖刺测试",
                "priority": 30,
                "geometry": {
                    "type": "polygon",
                    "points_m": [[38, 12], [44, 12], [44, 15.5]],
                },
            }
        )
        self.cfg["project"]["strict_angle_family"] = False
        self.assert_rejected("锐角死角")

    def test_reject_tree_root_outside_softscape_and_tree_collision(self):
        self.cfg["elements"].append(
            {
                "id": "TREE-BAD",
                "role": "tree",
                "zone": "99",
                "why": "种在硬地上的错误树位",
                "root_radius_m": 1.0,
                "geometry": {"type": "circle", "center_m": [30, 12], "radius_m": 2.0},
            }
        )
        self.assert_rejected("超出连续种植面")

        self.cfg["elements"][-1]["geometry"]["center_m"] = [15.2, 7.0]
        self.assert_rejected("根域碰撞")

    def test_reject_route_width_and_pocket_clearance_shortfall(self):
        self.cfg["checks"][0]["width_m"] = 6.5
        self.assert_rejected("通行净宽核查")

        self.cfg["checks"][0]["width_m"] = 4.0
        self.cfg["checks"][1]["min_clearance_m"] = 12.0
        self.assert_rejected("斜切口袋圆景净距核查")

    def test_reject_out_of_angle_family_in_strict_mode(self):
        self.cfg["elements"].append(
            {
                "id": "DRIFT-BED",
                "role": "bed",
                "zone": "99",
                "why": "游离角度测试",
                "priority": 22,
                "geometry": {
                    "type": "polygon",
                    "points_m": [[26, 4.5], [31, 5.8], [30, 8.8], [25, 7.5]],
                },
            }
        )
        self.assert_rejected("游离角度")

    def test_reject_overlap_when_strict_no_carve(self):
        self.cfg["project"]["allow_priority_carve"] = False
        self.assert_rejected("越界或侵入建筑/扣除区")

        self.cfg["elements"] = [
            elem for elem in self.cfg["elements"] if elem["id"] != "PLAZA-MAIN"
        ]
        self.cfg["elements"].append(
            {
                "id": "RIBBON-CLASH",
                "role": "paving_accent",
                "zone": "01",
                "why": "刻意重叠折带用于核验防叠面门禁",
                "priority": 15,
                "geometry": {
                    "type": "polygon",
                    "points_m": [[10, 10], [20, 10], [20, 14], [10, 14]],
                },
            }
        )
        self.assert_rejected("平面重叠")

    def test_carved_circle_and_island_priority_and_cli(self):
        import subprocess

        self.cfg["elements"].append(
            {
                "id": "FOUNTAIN-OUTER-RING",
                "role": "paving_accent",
                "zone": "02",
                "why": "围绕圆景水钵的放射外环，被中心水钵高优先级掏空",
                "priority": 22,
                "geometry": {"type": "circle", "center_m": [35, 9], "radius_m": 3.4},
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            brief_path = tmp_dir / "brief.json"
            dxf_path = tmp_dir / "out.dxf"
            report_path = tmp_dir / "report.json"
            brief_path.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")

            cli_path = Path(__file__).resolve().parents[1] / "scripts" / "landscape_cli.py"
            proc = subprocess.run(
                [
                    sys.executable,
                    str(cli_path),
                    "chamfer-plan",
                    "--brief",
                    str(brief_path),
                    "--output",
                    str(dxf_path),
                    "--report",
                    str(report_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            report = json.loads(report_path.read_text("utf-8"))
            ring_item = next(item for item in report["items"] if item["id"] == "FOUNTAIN-OUTER-RING")
            self.assertTrue(ring_item["carved"])
            self.assertIsNone(ring_item["circle"])
            self.assertEqual(len(ring_item["handles"]), 2)

            doc = ezdxf.readfile(dxf_path)
            handle_map = {e.dxf.handle: e for e in doc.modelspace()}
            for handle in ring_item["handles"]:
                self.assertEqual(handle_map[handle].dxftype(), "LWPOLYLINE")

            pieces, _ = engine._build_element_geometry(
                {
                    "id": "ISLAND-PRIO-CHECK",
                    "role": "lawn",
                    "zone": "01",
                    "why": "检查压顶与种植面优先级分离",
                    "priority": 22,
                    "geometry": {
                        "type": "island",
                        "points_m": [[0, 0], [10, 0], [10, 6], [0, 6]],
                        "default_corner": {"mode": "fillet", "r": 0.8},
                        "coping_width_m": 0.45,
                    },
                }
            )
            self.assertEqual(pieces[0]["priority"], 22)
            self.assertEqual(pieces[1]["priority"], 23)

    def test_vehicle_and_fire_lane_forbid_chamfer_and_enforce_min_inner_radius(self):
        axis_90 = [[0, 0], [30, 0], [30, 30]]
        with self.assertRaisesRegex(ValueError, "车行/消防折带"):
            engine.build_ribbon_xyb(
                axis_90,
                width_m=6.0,
                bend_mode="chamfer",
                bend_chamfers_m=4.0,
                traffic_mode="vehicle",
            )
        with self.assertRaisesRegex(ValueError, "车行/消防折带"):
            engine.build_ribbon_xyb(
                axis_90,
                width_m=6.0,
                bend_mode="miter",
                traffic_mode="fire",
            )
        with self.assertRaisesRegex(ValueError, "同心圆角内半径不足"):
            engine.build_ribbon_xyb(
                axis_90,
                width_m=6.0,
                bend_mode="fillet",
                bend_radii_m=8.0,
                traffic_mode="vehicle",
            )
        with self.assertRaisesRegex(ValueError, "同心圆角内半径不足"):
            engine.build_ribbon_xyb(
                axis_90,
                width_m=6.0,
                bend_mode="fillet",
                bend_radii_m=11.0,
                traffic_mode="fire",
            )
        xyb_ok, meta_ok = engine.build_ribbon_xyb(
            axis_90,
            width_m=6.0,
            bend_mode="fillet",
            bend_radii_m=12.0,
            traffic_mode="fire",
        )
        self.assertAlmostEqual(meta_ok[0]["left_radius_m"], 9.0, places=5)
        self.assertAlmostEqual(meta_ok[0]["right_radius_m"], 15.0, places=5)
        self.assertTrue(engine.xyb_to_polygon(xyb_ok).is_valid)

    @unittest.skipUnless((Path(__file__).resolve().parents[1] / 'assets/shimao-yuntu.zip').is_file(), "Requires the optional project reference assets")
    def test_analytical_ring_step_treads_and_forbid_arc_degradation(self):
        self.cfg["project"]["forbid_foreground_arc_degradation"] = True
        self.cfg["elements"].append(
            {
                "id": "FOUNTAIN-CARVED-CIRCLE",
                "role": "paving_accent",
                "zone": "02",
                "why": "故意与中心水钵重叠以触发前景弧线退化拦截",
                "priority": 18,
                "geometry": {"type": "circle", "center_m": [35, 9], "radius_m": 3.4},
            }
        )
        with self.assertRaisesRegex(ValueError, "前景弧线/圆图元"):
            engine._validate_and_compile(self.cfg)

        self.cfg["elements"].pop()
        self.cfg["elements"].append(
            {
                "id": "FOUNTAIN-EXACT-RING",
                "role": "paving_accent",
                "zone": "02",
                "why": "解析圆环零退化外环",
                "priority": 22,
                "geometry": {"type": "ring", "center_m": [35, 9], "outer_radius_m": 3.4, "inner_radius_m": 2.0},
            }
        )
        self.cfg["elements"].append(
            {
                "id": "STEPS-GRAND-TEST",
                "role": "steps",
                "zone": "02",
                "why": "测试自动生成大台阶踏步与休息平台线",
                "priority": 16,
                "step_treads": {
                    "direction_deg": 0.0,
                    "tread_depth_m": 0.45,
                    "landing_every_n": 5,
                    "landing_depth_m": 1.35,
                },
                "geometry": {
                    "type": "polygon",
                    "points_m": [[39, 13], [44.5, 13], [44.5, 17.5], [39, 17.5]],
                    "default_corner": {"mode": "crisp"},
                },
            }
        )
        self.cfg["project"]["yuntu_tree_blocks"] = True
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            brief_path = tmp_dir / "brief_ring.json"
            dxf_path = tmp_dir / "ring_out.dxf"
            report_path = tmp_dir / "ring_report.json"
            brief_path.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
            res = engine.build_chamfer_masterplan(brief_path, dxf_path, report_path)
            self.assertEqual(res["status"], "verified_chamfer_masterplan")
            self.assertGreaterEqual(res["summary"]["step_tread_count"], 8)
            self.assertNotIn("FOUNTAIN-EXACT-RING", res["summary"]["carved_arc_degraded_ids"])

            doc = ezdxf.readfile(dxf_path)
            tread_lines = [e for e in doc.modelspace() if e.dxf.layer == "MC-STEPS-TREAD"]
            self.assertEqual(len(tread_lines), res["summary"]["step_tread_count"])
            inserts = [e for e in doc.modelspace() if e.dxftype() == "INSERT" and e.dxf.layer == "MC-TREE-SYMBOL"]
            self.assertEqual(len(inserts), res["summary"]["tree_count"])

            rep = json.loads(report_path.read_text("utf-8"))
            ring_row = next(it for it in rep["items"] if it["id"] == "FOUNTAIN-EXACT-RING")
            expected_area = math.pi * (3.4**2 - 2.0**2)
            self.assertAlmostEqual(ring_row["area_m2"], expected_area, delta=0.05)
            handle_map = {e.dxf.handle: e for e in doc.modelspace()}
            for handle in ring_row["handles"]:
                pts = handle_map[handle].get_points("xyb")
                self.assertEqual(len(pts), 2)
                self.assertAlmostEqual(abs(pts[0][2]), 1.0, places=6)

    def test_paving_seams_strict_sliver_check_with_and_without_border(self):
        poly = engine.xyb_to_polygon(
            engine.apply_corners([[0, 0], [11.2, 0], [10.0, 5.1], [0.4, 5.1]], default_corner={"mode": "chamfer", "d": 1.1})[0]
        )
        with self.assertRaisesRegex(ValueError, "碎砖"):
            engine.generate_paving_seams(
                poly,
                angle_deg=14.0,
                pitch_m=1.2,
                length_m=2.4,
                border_width_m=0.0,
                strict_sliver_check=True,
            )
        ok = engine.generate_paving_seams(
            poly,
            angle_deg=14.0,
            pitch_m=1.2,
            length_m=2.4,
            border_width_m=0.30,
            strict_sliver_check=True,
        )
        self.assertTrue(ok["border_absorbed"])
        self.assertEqual(ok["sliver_count"], 0)

    def test_holed_continuous_road_context_layers_and_tool_dispatch(self):
        import landscape_cli

        self.cfg["site"]["roads"] = [
            {
                "id": "ROAD-RING",
                "kind": "road",
                "points_m": [[-10, -10], [70, -10], [70, 50], [-10, 50]],
                "default_corner": {"mode": "fillet", "r": 12.0},
                "holes": [
                    {
                        "points_m": [[0, 0], [60, 0], [60, 40], [0, 40]],
                        "default_corner": {"mode": "fillet", "r": 6.0},
                    }
                ],
            },
            {
                "id": "SKYBRIDGE-01",
                "kind": "skybridge",
                "points_m": [[20, 26], [30, 26], [30, 32], [20, 32]],
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            brief_path = tmp_dir / "brief_ctx.json"
            dxf_path = tmp_dir / "ctx_out.dxf"
            report_path = tmp_dir / "ctx_report.json"
            brief_path.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
            res = landscape_cli.call_tool(
                "landscape_chamfer_plan",
                {"brief": str(brief_path), "output": str(dxf_path), "report": str(report_path)},
            )
            self.assertEqual(res["status"], "verified_chamfer_masterplan")
            doc = ezdxf.readfile(dxf_path)
            road_entities = [e for e in doc.modelspace() if e.dxf.layer == "MC-ROAD-CURB"]
            bridge_entities = [e for e in doc.modelspace() if e.dxf.layer == "MC-SKYBRIDGE"]
            self.assertEqual(len(road_entities), 2)
            self.assertEqual(len(bridge_entities), 1)

    def test_carved_softscape_rejects_acute_wedge(self):
        self.cfg["project"]["allow_priority_carve"] = True
        self.cfg["project"]["strict_angle_family"] = False
        self.cfg["elements"].append(
            {
                "id": "LAWN-TO-CARVE",
                "role": "lawn",
                "zone": "01",
                "why": "会被高优先级斜切硬质削出锐角死角的测试绿岛",
                "priority": 18,
                "geometry": {
                    "type": "polygon",
                    "points_m": [[46.0, 18.0], [58.0, 18.0], [58.0, 24.0], [46.0, 24.0]],
                    "default_corner": {"mode": "crisp"},
                },
            }
        )
        self.cfg["elements"].append(
            {
                "id": "HARD-WEDGE-CUTTER",
                "role": "paving_accent",
                "zone": "01",
                "why": "高优先级斜向铺装，从绿岛切出 30° 锐角",
                "priority": 30,
                "geometry": {
                    "type": "polygon",
                    "points_m": [[46.0, 18.0], [58.0, 24.0], [46.0, 24.0]],
                    "default_corner": {"mode": "crisp"},
                },
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            brief_path = tmp_dir / "brief_carved_acute.json"
            brief_path.write_text(json.dumps(self.cfg, ensure_ascii=False), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "裁剪后存在锐角死角"):
                engine.build_chamfer_masterplan(brief_path, tmp_dir / "out.dxf", tmp_dir / "rep.json")


if __name__ == "__main__":
    unittest.main()

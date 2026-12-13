import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image
from shapely.geometry import Polygon, box
from shapely.ops import unary_union

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import reverse_colored_plan as reverse
from plan_recognition import check_recognition, recognition_template


class RasterPlanReverseTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.image = self.root / "reference.png"
        Image.new("RGB", (100, 80), "#E8E2D7").save(self.image)
        self.mask = self.root / "paving-instance-01.png"
        mask_pixels = np.zeros((80, 100), dtype=np.uint8)
        mask_pixels[20:55, 25:75] = 255
        mask_pixels[30:42, 38:55] = 0
        mask_pixels[63:68, 85:90] = 255
        Image.fromarray(mask_pixels).save(self.mask)
        self.wrong_size_mask = self.root / "wrong-size-instance.png"
        Image.fromarray(np.ones((79, 100), dtype=np.uint8)).save(self.wrong_size_mask)
        self.project_path = self.root / "job.json"
        self.project = {
            "schema_version": "1.0",
            "image": {"path": self.image.name, "width": 100, "height": 80,
                      "sha256": reverse._file_sha256(self.image)},
            "calibration": None,
            "audit": {"minimum_confidence": 0.9},
            "segmentation": None,
            "objects": [
                {"id": "S01", "class": "paving", "status": "accepted", "confidence": 0.99,
                 "evidence": "Manually traced visible site edge.",
                 "review": {"source_pixels_checked": True, "reviewer_role": "landscape designer", "reviewed_at": "2026-12-12T12:00:00+08:00"},
                 "loops_px": [[[10, 10], [90, 10], [90, 70], [10, 70]],
                              [[35, 30], [50, 30], [50, 45], [35, 45]]]},
                {"id": "T01", "class": "tree", "status": "accepted", "confidence": 0.94,
                 "evidence": "Visible marker center; not a crown-width measurement.",
                 "review": {"source_pixels_checked": True, "reviewer_role": "landscape designer", "reviewed_at": "2026-12-12T12:00:00+08:00"},
                 "center_px": [20.5, 20.5]},
                {"id": "U01", "class": "unknown", "status": "accepted", "confidence": 0.99,
                 "evidence": "Possible basin; class not independently established.",
                 "loops_px": [[[60, 45], [80, 45], [80, 60], [60, 60]]]},
            ],
        }

    def tearDown(self):
        self.temporary.cleanup()

    def write_project(self):
        self.project_path.write_text(json.dumps(self.project), encoding="utf-8")

    def register_inventory(self, *categories):
        record = recognition_template()
        record.update(scope_px=[0, 0, 100, 80], layout="A linear planting strip by the entrance.",
                      excluded_graphics="Legend and inset outside the main diagram.")
        record["cases"][0].update(code="L39", judgment="Check for a straight path beside planting.")
        record["cases"][1].update(code="L146", judgment="Exclude cast shadows from the lawn edge.")
        for category, item in record["inventory"].items():
            item.update(state="seen" if category in categories else "absent", evidence="Synthetic test plan inventory.")
        self.project.update(schema_version="1.1", recognition=record, objects=[])
        return record

    def test_hash_preserving_template_is_pixels_only_and_never_calls_segmentation(self):
        template_path = self.root / "empty.json"
        template = reverse.create_template(self.image, template_path)
        self.assertEqual(template["image"]["sha256"], reverse._file_sha256(self.image))
        self.assertEqual(template["image"]["width"], 100)
        self.assertIsNone(template["calibration"])
        self.assertEqual(template["objects"], [])
        with self.assertRaises(FileExistsError):
            reverse.create_template(self.image, template_path)

    def test_compile_reads_geometry_back_and_quarantines_unsupported_labels(self):
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "out")
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        drawing = reverse.ezdxf.readfile(result["dxf"])
        entities = list(drawing.modelspace())
        self.assertEqual(result["units"], "px")
        self.assertEqual(result["accepted"], 2)
        self.assertEqual(result["review_only"], 1)
        self.assertEqual(len(entities), 6)
        self.assertEqual(report["verification"]["ezdxf_audit_errors"], 0)
        self.assertTrue(report["verification"]["readback_entities_match"])
        self.assertFalse(report["verification"]["native_autocad_verified"])
        self.assertEqual(report["calibration"]["pixel_to_cad"], [[1.0, 0.0, 0.0], [0.0, -1.0, 80.0]])
        self.assertEqual(report["totals"]["entities_by_layer"]["R-REVIEW"], 2)
        self.assertEqual(report["object_index"][0]["loops_px"][1][0], [35.0, 30.0])
        self.assertIn("does not ship", report["limitations"][0])
        hatch = next(entity for entity in entities if entity.dxftype() == "HATCH")
        self.assertEqual(len(hatch.paths), 2)
        boundary = next(entity for entity in entities if entity.dxftype() == "LWPOLYLINE")
        self.assertTrue(boundary.closed)
        tree = next(entity for entity in entities if entity.dxftype() == "POINT")
        self.assertAlmostEqual(tree.dxf.location.x, 20.5)
        self.assertAlmostEqual(tree.dxf.location.y, 59.5)
        self.assertTrue(Path(result["preview"]).is_file())

    def test_native_autocad_open_audit_and_layer_counts_match(self):
        self.project["objects"].append({
            "id": "水岸01", "class": "water", "status": "candidate", "confidence": 0.65,
            "evidence": "Visible shore only", "path_px": [[0.75, 3], [13, 2.5], [22, 4]],
        })
        self.project["calibration"] = self._calibration()
        self.write_project()
        try:
            console = reverse._find_accoreconsole()
        except FileNotFoundError:
            self.skipTest("AutoCAD Core Console is unavailable.")
        result = reverse.build_reverse_dxf(
            self.project_path,
            self.root / "native-out",
            native_verify=True,
            accoreconsole_path=str(console),
        )
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        self.assertTrue(report["verification"]["native_autocad_verified"])
        native = report["verification"]["autocad"]
        self.assertEqual(native["audit_errors"], 0)
        self.assertEqual(native["audit_fixes"], 0)
        self.assertEqual(native["layer_entity_counts"], report["totals"]["entities_by_layer"])
        self.assertEqual(native["roundtrip_geometry"]["entities"], 7)
        self.assertEqual(native["roundtrip_geometry"]["vertices_checked"], 28)
        self.assertLess(native["roundtrip_geometry"]["max_error_px"], 1e-5)

    def _calibration(self):
        return {
            "units": "m",
            "evidence": "Four synthetic fit corners plus a withheld point.",
            "max_residual": 0.001,
            "control_points": [
                {"pixel": [0, 0], "cad": [1000, 2000]},
                {"pixel": [80, 0], "cad": [1000, 2000.8]},
                {"pixel": [0, 60], "cad": [1000.6, 2000]},
                {"pixel": [80, 60], "cad": [1000.6, 2000.8]},
            ],
            "verification_points": [{"pixel": [40, 30], "cad": [1000.3, 2000.4]}],
        }

    def test_verified_control_point_fit_recovers_rotation_translation_and_units(self):
        calibration = reverse._fit_calibration(self._calibration(), (100, 80), self.project["audit"])
        self.assertEqual(calibration["status"], "verified_checkpoint_fit")
        self.assertLess(calibration["max_residual"], 1e-10)
        self.assertLess(calibration["fit_max_residual"], 1e-10)
        np.testing.assert_allclose(calibration["pixel_to_cad"], [[0, 0.01, 1000], [0.01, 0, 2000]], atol=1e-10)
        self.assertEqual(len(calibration["fit_control_points"]), 4)
        self.assertEqual(len(calibration["verification_points"]), 1)

    def test_no_control_pixels_are_rejected_as_engineering_units(self):
        calibration = self._calibration()
        calibration["control_points"].pop()
        with self.assertRaisesRegex(ValueError, "at least 4"):
            reverse._fit_calibration(calibration, (100, 80), {})
        calibration = self._calibration()
        calibration["verification_points"] = []
        with self.assertRaisesRegex(ValueError, "independent"):
            reverse._fit_calibration(calibration, (100, 80), {})

    def test_control_and_independent_residuals_are_both_enforced(self):
        calibration = self._calibration()
        calibration["verification_points"][0]["cad"][0] += 0.01
        with self.assertRaisesRegex(ValueError, "residual"):
            reverse._fit_calibration(calibration, (100, 80), {})
        calibration = self._calibration()
        for control, shift in zip(calibration["control_points"], [0.1, -0.1, -0.1, 0.1]):
            control["cad"][0] += shift
        with self.assertRaisesRegex(ValueError, "Fit point residual"):
            reverse._fit_calibration(calibration, (100, 80), {})

    def test_checkpoints_cannot_reuse_fit_point_on_either_side(self):
        for field in ("pixel", "cad"):
            calibration = self._calibration()
            calibration["verification_points"][0][field] = calibration["control_points"][0][field]
            with self.assertRaisesRegex(ValueError, "distinct"):
                reverse._fit_calibration(calibration, (100, 80), {})
        calibration = self._calibration()
        for control in calibration["control_points"]:
            control["pixel"][1] = 0
        with self.assertRaisesRegex(ValueError, "non-collinear"):
            reverse._fit_calibration(calibration, (100, 80), {})

    def test_fitted_nonuniform_scale_is_rejected_before_export(self):
        calibration = self._calibration()
        for control in calibration["control_points"] + calibration["verification_points"]:
            control["cad"][0] = 1000 + 0.0102 * control["pixel"][1]
        with self.assertRaisesRegex(ValueError, "anisotropy"):
            reverse._fit_calibration(calibration, (100, 80), {})
        with self.assertRaisesRegex(ValueError, "justification"):
            reverse._fit_calibration(calibration, (100, 80), {"max_scale_anisotropy_ratio": 1.03})

    def test_mirroring_and_excessive_scale_tolerance_are_rejected(self):
        calibration = self._calibration()
        for control in calibration["control_points"] + calibration["verification_points"]:
            control["cad"][0] *= -1
        with self.assertRaisesRegex(ValueError, "mirrors"):
            reverse._fit_calibration(calibration, (100, 80), {})
        with self.assertRaisesRegex(ValueError, "above 1.05"):
            reverse._fit_calibration(self._calibration(), (100, 80), {"max_scale_anisotropy_ratio": 1.06})

    def test_self_intersections_and_pixel_bounds_cannot_be_exported(self):
        row = self.project["objects"][0]
        row["loops_px"] = [[[10, 10], [90, 70], [90, 10], [10, 70]]]
        with self.assertRaisesRegex(ValueError, "self-intersection"):
            reverse._validate_object(row, 100, 80, 0.9)
        row["loops_px"] = [[[10, 10], [101, 10], [90, 70], [10, 70]]]
        with self.assertRaisesRegex(ValueError, "outside"):
            reverse._validate_object(row, 100, 80, 0.9)

    def test_low_confidence_and_unknown_stay_on_review_layer(self):
        low_confidence = {"id": "P01", "class": "paving", "status": "accepted", "confidence": 0.4,
                          "evidence": "Boundary uncertain behind shadow.",
                          "loops_px": [[[10, 10], [20, 10], [20, 20], [10, 20]]]}
        result = reverse._validate_object(low_confidence, 100, 80, 0.9)
        self.assertEqual(result["layer"], "R-REVIEW-PAVING")
        self.assertEqual(result["status"], "review_only")

    def test_model_candidates_never_auto_promote_and_low_confidence_does_not_require_review(self):
        candidate = {"id": "P02", "class": "water", "status": "candidate", "confidence": 0.99,
                     "evidence": "Model-proposed blue region; not inspected by a designer.",
                     "loops_px": [[[10, 10], [20, 10], [20, 20], [10, 20]]]}
        self.assertEqual(reverse._validate_object(candidate, 100, 80, 0.9)["layer"], "R-REVIEW-WATER")
        low_confidence = dict(candidate, id="P03", confidence=0.4, status="accepted")
        self.assertEqual(reverse._validate_object(low_confidence, 100, 80, 0.9)["layer"], "R-REVIEW-WATER")

    def test_accepted_drawing_needs_traceable_pixel_review(self):
        accepted = {"id": "P04", "class": "paving", "status": "accepted", "confidence": 0.99,
                    "evidence": "Image boundary reviewed.",
                    "loops_px": [[[10, 10], [20, 10], [20, 20], [10, 20]]]}
        with self.assertRaisesRegex(ValueError, "source_pixels_checked"):
            reverse._validate_object(accepted, 100, 80, 0.9)

    def test_hash_mismatch_is_rejected_before_drawing(self):
        self.project["image"]["sha256"] = "0" * 64
        self.write_project()
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            reverse.build_reverse_dxf(self.project_path, self.root / "out")

    def test_external_instance_masks_polygonize_holes_islands_and_keep_model_provenance(self):
        self.project["objects"] = []
        self.project["segmentation"] = {
            "base_dir": ".",
            "source_image_sha256": self.project["image"]["sha256"],
            "model": {"name": "validated-segmentation-model", "version": "2.3.1"},
            "minimum_instance_area_px": 4,
            "boundary_simplification_tolerance_px": 0.25,
            "instances": [
                {"id": "PAVE01", "class": "paving", "mask_path": self.mask.name,
                 "mask_sha256": reverse._file_sha256(self.mask),
                 "mask_value": 255, "confidence": 0.96,
                 "evidence": "Mask proposed by external model; checked against the high-resolution plan crop.",
                 "review": {"approved_for_export": True, "source_pixels_checked": True, "reviewer_role": "landscape designer",
                            "reviewed_at": "2026-12-12T12:00:00+08:00"}},
            ],
        }
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "mask-out")
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        drawing = reverse.ezdxf.readfile(result["dxf"])
        indexed_parts = [item for item in report["object_index"] if item["id"].startswith("PAVE01-part")]
        self.assertEqual(len(indexed_parts), 2)
        self.assertEqual(report["verification"]["ezdxf_audit_errors"], 0)
        self.assertEqual(report["segmentation"]["status"], "external_model_masks_validated_and_polygonized")
        self.assertEqual(report["segmentation"]["model"], self.project["segmentation"]["model"])
        self.assertEqual(report["segmentation"]["masks"][0]["mask_sha256"], reverse._file_sha256(self.mask))
        self.assertEqual(report["object_index"][0]["layer"], "R-PAVING")
        self.assertEqual(len([item for item in report["object_index"] if len(item["loops_px"]) == 2]), 1)
        hatches = list(drawing.modelspace().query("HATCH"))
        self.assertEqual(len(hatches), 2)
        self.assertEqual(sorted(len(item.paths) for item in hatches), [1, 2])

        expected_areas = [1546, 25]
        actual_geometries = [
            Polygon(item["loops_px"][0], holes=item["loops_px"][1:])
            for item in report["object_index"]
        ]
        for actual_geometry, expected_area in zip(actual_geometries, expected_areas):
            self.assertAlmostEqual(actual_geometry.area, expected_area, places=7)
        source_mask = np.asarray(Image.open(self.mask), dtype=np.uint8) == 255
        expected_geometry = unary_union([
            box(start, row_index, end, row_index + 1)
            for row_index, row in enumerate(source_mask)
            for start, end in reverse._runs(row)
        ])
        actual_union = unary_union(actual_geometries)
        self.assertAlmostEqual(actual_union.symmetric_difference(expected_geometry).area, 0.0, places=8)
        self.assertLess(actual_union.boundary.hausdorff_distance(expected_geometry.boundary), 1e-9)

    def _segmentation_manifest(self, mask_path=None, classification="paving", confidence=0.96):
        mask_path = mask_path or self.mask
        return {
            "base_dir": ".",
            "source_image_sha256": self.project["image"]["sha256"],
            "model": {"name": "validated-segmentation-model", "version": "2.3.1"},
            "minimum_instance_area_px": 4,
            "boundary_simplification_tolerance_px": 0.25,
            "instances": [{
                "id": "MASK01",
                "class": classification,
                "mask_path": mask_path.name,
                "mask_sha256": reverse._file_sha256(mask_path),
                "mask_value": 255,
                "confidence": confidence,
                "evidence": "External mask output checked against the source-image crop.",
            }],
        }

    def test_model_manifest_rejects_mismatched_source_and_mask_hashes(self):
        self.project["objects"] = []
        self.project["segmentation"] = self._segmentation_manifest()
        self.project["segmentation"]["source_image_sha256"] = "0" * 64
        self.write_project()
        with self.assertRaisesRegex(ValueError, "source image SHA-256"):
            reverse.build_reverse_dxf(self.project_path, self.root / "bad-source-out")

        self.project["segmentation"] = self._segmentation_manifest()
        self.project["segmentation"]["instances"][0]["mask_sha256"] = "0" * 64
        self.write_project()
        with self.assertRaisesRegex(ValueError, "mask_sha256"):
            reverse.build_reverse_dxf(self.project_path, self.root / "bad-mask-out")

    def test_model_segmentation_stops_on_wrong_pixel_frame_or_overlapping_semantic_masks(self):
        self.project["objects"] = []
        self.project["segmentation"] = self._segmentation_manifest(self.wrong_size_mask)
        self.write_project()
        frame_output = self.root / "frame-out"
        with self.assertRaisesRegex(ValueError, "pixel grid"):
            reverse.build_reverse_dxf(self.project_path, frame_output)
        self.assertFalse(frame_output.exists())

        overlapping_mask = self.root / "overlapping-instance.png"
        overlapping_pixels = np.zeros((80, 100), dtype=np.uint8)
        overlapping_pixels[25:60, 25:75] = 255
        Image.fromarray(overlapping_pixels).save(overlapping_mask)
        manifest = self._segmentation_manifest()
        manifest["instances"].append({
            **manifest["instances"][0],
            "id": "MASK02",
            "class": "lawn",
            "mask_path": overlapping_mask.name,
            "mask_sha256": reverse._file_sha256(overlapping_mask),
        })
        self.project["segmentation"] = manifest
        self.write_project()
        with self.assertRaisesRegex(ValueError, "overlaps another polygon mask"):
            reverse.build_reverse_dxf(self.project_path, self.root / "overlap-out")

    def test_external_low_confidence_mask_is_registered_on_review_layer(self):
        self.project["objects"] = []
        self.project["segmentation"] = self._segmentation_manifest(classification="water", confidence=0.4)
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "low-mask-out")
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        self.assertGreater(report["totals"]["review_only_objects"], 0)
        self.assertTrue(all(item["layer"] == "R-REVIEW-WATER" for item in report["object_index"]))

    def test_mask_must_match_source_dimensions_and_semantic_class_whitelist(self):
        self.project["objects"] = []
        self.project["segmentation"] = self._segmentation_manifest(classification="tree_canopy")
        self.write_project()
        with self.assertRaisesRegex(ValueError, "whitelist"):
            reverse.build_reverse_dxf(self.project_path, self.root / "tree-mask-out")

    def test_only_verified_tree_center_marker_masks_emit_tree_center_points(self):
        pixels = np.zeros((80, 100), dtype=np.uint8)
        pixels[19:22, 29:32] = 255
        marker_mask = self.root / "tree-marker.png"
        Image.fromarray(pixels).save(marker_mask)
        manifest = self._segmentation_manifest(marker_mask, classification="tree_center")
        manifest["instances"][0]["mask_role"] = "canopy_outline"
        self.project["objects"] = []
        self.project["segmentation"] = manifest
        self.write_project()
        with self.assertRaisesRegex(ValueError, "crown masks cannot locate stems"):
            reverse.build_reverse_dxf(self.project_path, self.root / "invalid-tree-marker-out")

        manifest["instances"][0]["mask_role"] = "planting_center_marker"
        manifest["instances"][0]["review"] = {
            "approved_for_export": True, "source_pixels_checked": True, "reviewer_role": "test reviewer",
            "reviewed_at": "2026-12-12T12:00:00+08:00",
        }
        self.project["segmentation"] = manifest
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "tree-marker-out")
        drawing = reverse.ezdxf.readfile(result["dxf"])
        tree_points = list(drawing.modelspace().query("POINT[layer=='R-TREE-CENTER']"))
        self.assertEqual(len(tree_points), 1)
        self.assertAlmostEqual(tree_points[0].dxf.location.x, 30.5, places=6)
        self.assertAlmostEqual(tree_points[0].dxf.location.y, 59.5, places=6)

    def test_existing_output_directory_is_never_reused_or_overwritten(self):
        self.write_project()
        target = self.root / "out"
        target.mkdir()
        with self.assertRaises(FileExistsError):
            reverse.build_reverse_dxf(self.project_path, target)
        self.assertEqual(list(target.iterdir()), [])

    def test_template_cross_directory_and_mandatory_hash(self):
        path = self.root / "jobs" / "registered.json"
        registered = reverse.create_template(self.image, path)
        self.assertEqual(reverse._read_project(path)[1], self.image.resolve())
        del registered["image"]["sha256"]
        path.write_text(json.dumps(registered), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            reverse._read_project(path)

    def test_seed_tracing_from_source_preserves_hole_and_rejects_disconnected_same_color(self):
        raw = np.zeros((80, 100, 3), dtype=np.uint8)
        raw[17:40, 25:60] = [155, 175, 110]
        raw[20:24, 32:48] = 0
        raw[25, 30] = 0
        raw[40:50, 60:70] = [155, 175, 110]
        Image.fromarray(raw).save(self.image)
        self.project["image"]["sha256"] = reverse._file_sha256(self.image)
        self.project["objects"] = []
        self.project["seed_traces"] = [{
            "id": "L01", "class": "lawn", "window_px": [15, 10, 80, 60], "seed_px": [26, 20],
            "max_channel_delta": 2, "max_hole_area_px": 1, "evidence": "Test region with a genuine inner courtyard.",
        }]
        self.write_project()
        candidate_file = self.root / "nested" / "candidates.json"
        reverse.trace_seeds(self.project_path, candidate_file)
        with self.assertRaises(FileExistsError):
            reverse.trace_seeds(self.project_path, candidate_file)
        output = reverse.build_reverse_dxf(candidate_file, self.root / "seed-out")
        report = json.loads(Path(output["report"]).read_text(encoding="utf-8"))
        item = report["object_index"][0]
        self.assertEqual(item["layer"], "R-REVIEW-LAWN")
        self.assertEqual(item["attributes"]["filled_area_px"], 1)
        self.assertEqual(len(item["loops_px"]), 2)
        self.assertEqual(item["area_px2"], 35 * 23 - 64)
        self.assertEqual(output["entities"], {"HATCH": 1, "LWPOLYLINE": 2})

    def test_seed_window_is_not_treated_as_a_real_boundary(self):
        with Image.open(self.image) as source:
            trace = {"id": "L01", "class": "water", "window_px": [10, 5, 60, 65], "seed_px": [25, 17],
                     "max_channel_delta": 0, "evidence": "Solid test area."}
            with self.assertRaisesRegex(ValueError, "window edge"):
                reverse._trace_seed(source, trace)
            trace["class"] = "tree"
            with self.assertRaisesRegex(ValueError, "tree point"):
                reverse._trace_seed(source, trace)

    def test_seeded_manual_and_mask_overlap_checks_cover_mixed_sources(self):
        self.project["objects"] = [self.project["objects"][0]]
        self.project["segmentation"] = self._segmentation_manifest(classification="water")
        self.write_project()
        with self.assertRaisesRegex(ValueError, "Overlapping surface interiors"):
            reverse.build_reverse_dxf(self.project_path, self.root / "mixed")
        self.assertFalse((self.root / "mixed").exists())

    def test_mask_fragments_and_unapproved_status_do_not_disappear(self):
        with Image.open(self.mask) as opened:
            noise = np.array(opened)
        noise[1, 1:3] = 255
        Image.fromarray(noise).save(self.mask)
        self.project["segmentation"] = self._segmentation_manifest()
        record = self.project["segmentation"]["instances"][0]
        record["review"] = self.project["objects"][0]["review"].copy()
        self.project["objects"] = []
        self.write_project()
        output = reverse.build_reverse_dxf(self.project_path, self.root / "fragments")
        report = json.loads(Path(output["report"]).read_text(encoding="utf-8"))
        self.assertEqual(output["accepted"], 0)
        self.assertEqual(report["segmentation"]["discarded_components"], 1)
        self.assertEqual(report["segmentation"]["masks"][0]["discarded_area_px"], 2)
        record.update(status="candidate")
        record["review"]["approved_for_export"] = True
        self.write_project()
        self.assertEqual(reverse.build_reverse_dxf(self.project_path, self.root / "pending")["accepted"], 0)

    def test_mask_center_can_overlay_planting_but_cannot_merge_two_markers(self):
        pixels = np.zeros((80, 100), dtype=np.uint16)
        pixels[25:28, 29:32] = 260
        marker_mask = self.root / "marker16.png"
        Image.fromarray(pixels).save(marker_mask)
        manifest = self._segmentation_manifest(classification="planting")
        marker = self._segmentation_manifest(marker_mask, "tree_center")["instances"][0]
        marker.update(id="M2", mask_role="planting_center_marker", mask_value=260)
        manifest["instances"].append(marker)
        self.project.update(objects=[], segmentation=manifest)
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "overlay")
        self.assertEqual(result["entities"]["POINT"], 1)
        self.assertEqual(result["accepted"], 0)
        pixels[50, 50] = 260
        Image.fromarray(pixels).save(marker_mask)
        marker["mask_sha256"] = reverse._file_sha256(marker_mask)
        self.write_project()
        with self.assertRaisesRegex(ValueError, "exactly one"):
            reverse.build_reverse_dxf(self.project_path, self.root / "two-markers")

    def test_site_overlays_open_edges_and_internal_ground_without_filling(self):
        site = self.project["objects"][0]
        site["class"] = "site_boundary"
        self.project["objects"].extend([
            {"id": "R1", "class": "road", "status": "candidate", "confidence": 0.7,
             "evidence": "Partial road edge", "path_px": [[5, 2], [9, 8], [30, 8]]},
            {"id": "L1", "class": "lawn", "status": "candidate", "confidence": 0.6,
             "evidence": "Inside site", "loops_px": [[[12, 12], [25, 12], [25, 25]]]},
        ])
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "site")
        drawing = reverse.ezdxf.readfile(result["dxf"])
        self.assertFalse(list(drawing.modelspace().query("HATCH[layer=='R-SITE-EDGE']")))
        self.assertFalse(drawing.modelspace().query("LWPOLYLINE[layer=='R-REVIEW-ROAD']")[0].closed)

    def test_measured_building_outline_correction_retains_raw_and_stops_on_lost_hole(self):
        row = self.project["objects"][0]
        row["class"] = "building"
        row["outline_adjustment"] = {"offset_px": 2, "evidence": "Two pixel rim on the test graphic."}
        adjusted = reverse._validate_object(row, 100, 80, 0.9)
        self.assertEqual(adjusted["layer"], "R-REVIEW-BUILDING")
        self.assertEqual(Polygon(adjusted["loops_px"][0]).bounds, (8, 8, 92, 72))
        self.assertEqual(Polygon(adjusted["outline_adjustment"]["original_loops_px"][0]).bounds, (10, 10, 90, 70))
        row["outline_adjustment"]["offset_px"] = 8
        with self.assertRaisesRegex(ValueError, "changes topology"):
            reverse._validate_object(row, 100, 80, 0.9)

    def test_readback_rejects_coordinate_damage_even_with_equal_entity_counts(self):
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "original")
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        for kind in ("POINT", "HATCH", "LWPOLYLINE"):
            drawing = reverse.ezdxf.readfile(result["dxf"])
            entity = drawing.modelspace().query(kind)[0]
            entity.translate(0.05, 0, 0)
            with self.assertRaisesRegex(ValueError, "coordinates changed"):
                reverse._check_geometry(drawing, report["object_index"], report["calibration"])

    def test_published_mixed_example_compiles_with_registered_fixture_masks(self):
        example = SKILL / "references" / "raster-plan-reverse-example.json"
        self.project = json.loads(example.read_text(encoding="utf-8"))
        spec = self.project["image"]
        manifest = self.project["segmentation"]
        width, height = spec["width"], spec["height"]
        source = self.root / spec["path"]
        Image.new("RGB", (width, height), "white").save(source)
        manifest["source_image_sha256"] = spec["sha256"] = reverse._file_sha256(source)
        manifest["model"] = {"name": "synthetic-fixture", "version": "1"}
        masks = self.root / manifest["base_dir"]
        masks.mkdir()
        for instance in manifest["instances"]:
            pixels = np.zeros((height, width), dtype=np.uint8)
            if instance["class"] == "tree_center":
                pixels[470:473, 720:723] = 255
            else:
                pixels[350:520, 600:930] = 255
                pixels[455:480, 710:740] = 0
            mask_path = masks / instance["mask_path"]
            Image.fromarray(pixels).save(mask_path)
            instance["mask_sha256"] = reverse._file_sha256(mask_path)
        self.write_project()
        output = reverse.build_reverse_dxf(self.project_path, self.root / "mixed-example")
        self.assertEqual(output["review_only"], 4)
        self.assertEqual(output["entities"], {"LWPOLYLINE": 4, "CIRCLE": 1, "HATCH": 1})

    def test_failed_native_validation_never_publishes_a_partial_directory(self):
        self.write_project()
        output = self.root / "native-failure"
        with self.assertRaises(FileNotFoundError):
            reverse.build_reverse_dxf(self.project_path, output, native_verify=True,
                                      accoreconsole_path=str(self.root / "missing-accoreconsole.exe"))
        self.assertFalse(output.exists())
        self.assertEqual(reverse._file_sha256(self.image), self.project["image"]["sha256"])

    def test_new_template_requires_complete_recognition_before_tracing(self):
        template = reverse.create_template(self.image, self.root / "new.json")
        self.assertEqual(template["schema_version"], "1.1")
        with self.assertRaisesRegex(ValueError, "recognition.layout"):
            check_recognition(template, (100, 80))
        record = self.register_inventory("tree")
        record["inventory"]["water"]["evidence"] = ""
        self.project["tree_symbols"] = [{"class": "tree"}]
        self.write_project()
        with self.assertRaisesRegex(ValueError, "water"):
            reverse.trace_seeds(self.project_path, self.root / "missing.json")
        record["inventory"]["water"]["evidence"] = "No water indicated."
        record["cases"][1]["code"] = "L39"
        with self.assertRaisesRegex(ValueError, "distinct"):
            check_recognition(self.project, (100, 80))
        record["cases"][1]["code"] = "not-in-library"
        with self.assertRaisesRegex(ValueError, "reviewed case code"):
            check_recognition(self.project, (100, 80))

    def test_tree_symbol_extraction_excludes_legend_and_different_colored_badge(self):
        record = self.register_inventory("tree", "water", "access")
        record["scope_px"] = [0, 0, 100, 50]
        record["inventory"]["tree"]["expected_count"] = 3
        record["inventory"]["water"]["state"] = "uncertain"
        rows, columns = np.mgrid[:80, :100]
        pixels = np.full((80, 100, 3), 115, dtype=np.uint8)
        for east, south in ((18, 25), (50, 25), (82, 25), (18, 65)):
            distance = np.hypot(columns - east, rows - south)
            pixels[distance < 10] = (20, 115, 50) if east != 82 else (200, 80, 40)
            pixels[abs(distance - 10) <= 0.85] = 245
        Image.fromarray(pixels).save(self.image)
        self.project["image"]["sha256"] = reverse._file_sha256(self.image)
        self.project["tree_symbols"] = [{
            "id": "SHADE", "class": "tree", "sample_px": [19, 24, 10], "radius_range_px": [9, 11],
            "min_rim_contrast": 35, "max_color_error": 12, "evidence": "Light rim and green interior.",
        }]
        self.write_project()
        candidates = self.root / "symbols.json"
        self.assertEqual(reverse.trace_seeds(self.project_path, candidates)["plant_circles"], 2)
        result = reverse.build_reverse_dxf(candidates, self.root / "circles")
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        self.assertEqual(result["entities"], {"CIRCLE": 2})
        self.assertEqual(result["review_only"], 2)
        self.assertEqual(result["inventory_alerts"]["count_deltas"], {"tree": -1})
        self.assertEqual(result["inventory_alerts"]["seen_not_drawn"], ["access"])
        self.assertEqual(result["inventory_alerts"]["uncertain_classes"], ["water"])
        self.assertTrue(report["recognition"]["cases"][0]["title"])
        self.assertEqual(report["verification"]["readback_geometry"]["radii_checked"], 2)
        self.assertEqual(report["object_index"][0]["attributes"]["fitted_sample_px"], [18.5, 25.5])
        self.assertEqual([item["center_px"] for item in report["object_index"]], [[18.5, 25.5], [50.5, 25.5]])
        self.assertTrue(all(item["diameter_px"] == 20 for item in report["object_index"]))

    def test_tree_requires_size_and_cannot_conflict_with_inventory(self):
        tree = self.project["objects"][1]
        record = self.register_inventory("tree")
        self.project["objects"].append(tree)
        self.write_project()
        with self.assertRaisesRegex(ValueError, "diameter_px"):
            reverse.build_reverse_dxf(self.project_path, self.root / "nosize")
        tree.update(center_basis="locator", diameter_px=20)
        record["inventory"]["tree"]["state"] = "absent"
        self.write_project()
        with self.assertRaisesRegex(ValueError, "conflicts"):
            reverse.build_reverse_dxf(self.project_path, self.root / "absent")
        record["inventory"]["tree"]["state"] = "seen"
        record["scope_px"] = [15, 15, 90, 70]
        self.write_project()
        with self.assertRaisesRegex(ValueError, "outside recognition.scope_px"):
            reverse.build_reverse_dxf(self.project_path, self.root / "cropped")
        for invalid in (0, -2, float("nan"), True):
            with self.assertRaisesRegex(ValueError, "diameter_px"):
                reverse._validate_object({**tree, "diameter_px": invalid}, 100, 80, 0.9)

    def test_rotated_metric_tree_and_shrub_have_distinct_layers_and_radius_checks(self):
        tree = self.project["objects"][1]
        self.register_inventory("tree", "shrub_ball")
        tree.update(center_basis="locator", diameter_px=20)
        shrub = {**tree, "class": "shrub_ball", "id": "SB01", "center_basis": "symbol",
                 "center_px": [62.5, 22.5], "diameter_px": 10}
        self.project.update(objects=[tree, shrub], calibration=self._calibration())
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "plants")
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        drawing = reverse.ezdxf.readfile(result["dxf"])
        rings = list(drawing.modelspace().query("CIRCLE"))
        self.assertEqual([entity.dxf.layer for entity in rings], ["R-TREE", "R-REVIEW-SHRUB-BALL"])
        self.assertAlmostEqual(rings[0].dxf.radius, 0.1)
        self.assertAlmostEqual(rings[1].dxf.radius, 0.05)
        self.assertEqual(report["totals"]["tree_circles"], 1)
        self.assertEqual(report["totals"]["shrub_circles"], 1)
        rings[0].dxf.radius += 0.01
        with self.assertRaisesRegex(ValueError, "radius"):
            reverse._check_geometry(drawing, report["object_index"], report["calibration"])

    def test_geometry_is_rebuilt_in_stage_order_from_explicit_parameters(self):
        self.register_inventory("road", "bench", "terrain")
        common = {"status": "candidate", "confidence": 0, "evidence": "Measured outline."}
        bench = {**common, "class": "bench", "id": "SEAT1", "parameters": {
            "type": "rectangle", "center_px": [20, 45], "length_px": 24, "width_px": 6,
            "angle_deg": 90, "evidence": "Vertical seat."}}
        road = {**common, "class": "road", "id": "RD1", "parameters": {
            "type": "corridor", "axis_px": [[10, 10], [45, 10], [45, 30]], "width_px": 8,
            "evidence": "Equal width on both legs."}}
        contours = [{**common, "class": "terrain", "id": f"M{offset}", "loops_px": [
            [[50 + offset, 40 + offset], [85 - offset, 40 + offset], [85 - offset, 75 - offset], [50 + offset, 75 - offset]]
        ]} for offset in (0, 5)]
        self.project.update(objects=[bench, *contours, road])
        self.write_project()
        result = reverse.build_reverse_dxf(self.project_path, self.root / "parameters")
        report = json.loads(Path(result["report"]).read_text(encoding="utf-8"))
        items = report["object_index"]
        self.assertEqual([item["id"] for item in items], ["RD1", "M0", "M5", "SEAT1"])
        self.assertEqual(result["entities"]["HATCH"], 2)
        self.assertAlmostEqual(items[0]["area_px2"], 440)
        self.assertEqual(Polygon(items[-1]["loops_px"][0]).bounds, (17, 33, 23, 57))
        road["parameters"]["width_px"] = 10
        self.assertAlmostEqual(Polygon(reverse._validate_object(road, 100, 80, 0.9)["loops_px"][0]).area, 550)
        road["parameters"]["axis_px"] = [[20, 20], [55, 20], [55, 24], [20, 24]]
        with self.assertRaisesRegex(ValueError, "folds"):
            reverse._validate_object(road, 100, 80, 0.9)


if __name__ == "__main__":
    unittest.main()

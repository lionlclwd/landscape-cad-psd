import json
import tempfile
import unittest
from pathlib import Path

import sys

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from audit_project import PASS, REVIEW, audit_project, digest


class ProjectAuditTests(unittest.TestCase):
    def _fixture(self, root: Path, *, review: bool = False):
        for name in ("CAD", "work", "delivery"):
            (root / name).mkdir(exist_ok=True)
        source = root / "CAD" / "source.dxf"
        source.write_bytes(b"dxf")
        mapping = root / "CAD" / "mapping.json"
        mapping.write_text(json.dumps({
            "units": "m", "coordinate_system": "local-verified",
            "dimension_handles": ["A", "B"], "frame_handles": ["F"],
            "geometry_layers": {"SITE": "site"}, "source_dxf_sha256": digest(source),
        }), encoding="utf-8")
        brief = root / "brief.json"
        brief.write_text(json.dumps({"title": "fixture", "scale": "1:500", "dpi": 300}), encoding="utf-8")
        job = root / "work" / "plan-job.json"
        job.write_text(json.dumps({"source_dxf_sha256": digest(source), "units": "m", "cad_to_pixel": [[1, 0, 0], [0, -1, 0]],
                                   "dimension_checks": [{"id": 1}, {"id": 2}], "objects": [{"id": "F1"}],
                                   "trees": [{"handle": "T1"}]}), encoding="utf-8")
        planting = root / "work" / "planting-plan.json"
        planting.write_text(json.dumps({"settings": {"stock_basis": "project"},
                                        "trees": [{"handle": "T1", "tier": "high", "species": "香樟", "stock_grade": "H8", "center": [1, 2], "crown_m": 5}],
                                        "ground": [{"species": "麦冬", "area_m2": 12}],
                                        "tier_counts": {"high": 1}, "stock_lots": [{"source": "project schedule", "tier": "high", "species": "香樟", "stock_grade": "H8", "crown_m": 5, "count": 1}]}), encoding="utf-8")
        cad_audit = root / "work" / "cad-audit.json"
        cad_audit.write_text(json.dumps({"status": "passed", "error_count": 0, "fix_count": 0,
                                         "source_dxf_sha256": digest(source), "readback_sha256": "readback",
                                         "control_points": 3, "max_residual_m": 0.001}), encoding="utf-8")
        budget = root / "work" / "budget.json"
        budget.write_text(json.dumps({"status": "within_declared_scope", "overall": {"balance_cny": "1"}}), encoding="utf-8")
        delivery = root / "delivery" / "delivery-manifest.json"
        delivery.write_text(json.dumps({"status": "passed", "inputs": {
                                            "source_job_sha256": digest(job), "source_dxf_sha256": digest(source),
                                            "brief_sha256": digest(brief)},
                                        "outputs": {"psd": "board.psd", "preview": "board.png", "proofs": {}},
                                        "verification": {"level": "strict", "aesthetic_passed": True, "hard_fails": []},
                                        "planting": {"sha256": digest(planting)}}), encoding="utf-8")
        config = root / "project-manifest.json"
        requirements = {
            "planting_required": True, "budget_required": True,
            "coordinate_system": {"status": "verified", "source": "survey"},
            "circulation_evidence": {"status": "verified", "source": "plan"},
            "vertical_evidence": {"status": "verified", "source": "grading"},
            "climate_site_data": {"status": "review" if review else "verified", "source": "site"},
            "maintenance_basis": {"status": "verified", "source": "brief"},
            "grass_mounds": {"status": "not_applicable", "source": "场地为平坦既有运动场"},
            "output_scale": {"status": "verified", "source": "1:500"}, "dpi": {"status": "verified", "source": 300},
        }
        config.write_text(json.dumps({"project_id": "fixture", "mode": "commercial", "scope": "full",
                                      "requirements": requirements, "artifacts": {
                                          "source_dxf": str(source), "mapping": str(mapping), "brief": str(brief),
                                          "registered_job": str(job), "planting_design": str(planting),
                                           "cad_audit": str(cad_audit),
                                          "budget_report": str(budget), "delivery_manifest": str(delivery)}}, ensure_ascii=False), encoding="utf-8")
        return config

    def test_complete_project_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = audit_project(self._fixture(Path(tmp)), output=Path(tmp) / "audit.json")
            self.assertEqual(result["status"], PASS)
            self.assertTrue(result["signoff"])
            self.assertTrue(Path(tmp, "audit.json").is_file())

    def test_review_is_not_a_signoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = audit_project(self._fixture(Path(tmp), review=True))
            self.assertEqual(result["status"], REVIEW)
            self.assertFalse(result["signoff"])
            self.assertEqual(result["exit_code"], 1)
            allowed = audit_project(self._fixture(Path(tmp), review=True), allow_review=True)
            self.assertEqual(allowed["status"], REVIEW)
            self.assertEqual(allowed["exit_code"], 0)

    def test_missing_mapping_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._fixture(Path(tmp))
            data = json.loads(config.read_text(encoding="utf-8"))
            data["artifacts"].pop("mapping")
            config.write_text(json.dumps(data), encoding="utf-8")
            result = audit_project(config)
            self.assertEqual(result["status"], "blocked")
            self.assertTrue(any("mapping" in item or "映射" in item for item in result["blockers"]))

    def test_native_cad_audit_error_blocks_signoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._fixture(Path(tmp))
            data = json.loads(config.read_text(encoding="utf-8"))
            report = Path(data["artifacts"]["cad_audit"])
            cad_audit = json.loads(report.read_text(encoding="utf-8"))
            cad_audit["error_count"] = 1
            report.write_text(json.dumps(cad_audit), encoding="utf-8")

            result = audit_project(config)

            self.assertEqual(result["status"], "blocked")
            self.assertTrue(any("AUDIT 存在错误" in item for item in result["blockers"]))

    def test_stock_lot_count_mismatch_blocks_signoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._fixture(Path(tmp))
            data = json.loads(config.read_text(encoding="utf-8"))
            planting = Path(data["artifacts"]["planting_design"])
            plan = json.loads(planting.read_text(encoding="utf-8"))
            plan["stock_lots"][0]["count"] = 2
            planting.write_text(json.dumps(plan), encoding="utf-8")

            result = audit_project(config)

            self.assertEqual(result["status"], "blocked")
            self.assertTrue(any("数量与逐株" in item for item in result["blockers"]))

    def test_delivery_rejects_stale_planting_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._fixture(Path(tmp))
            data = json.loads(config.read_text(encoding="utf-8"))
            delivery_path = Path(data["artifacts"]["delivery_manifest"])
            delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
            delivery["planting"]["sha256"] = "stale"
            delivery_path.write_text(json.dumps(delivery), encoding="utf-8")

            result = audit_project(config)

            self.assertEqual(result["status"], "blocked")
            self.assertTrue(any("配植指纹不一致" in item for item in result["blockers"]))

    def test_delivery_rejects_wrong_registered_job_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = self._fixture(Path(tmp))
            data = json.loads(config.read_text(encoding="utf-8"))
            delivery_path = Path(data["artifacts"]["delivery_manifest"])
            delivery = json.loads(delivery_path.read_text(encoding="utf-8"))
            delivery["inputs"]["source_job_sha256"] = "stale"
            delivery_path.write_text(json.dumps(delivery), encoding="utf-8")

            result = audit_project(config)

            self.assertEqual(result["status"], "blocked")
            self.assertTrue(any("source_job_sha256" in item for item in result["blockers"]))

    def test_cli_audit_project_preserves_exit_contract(self):
        import io
        from contextlib import redirect_stdout
        import landscape_cli

        with tempfile.TemporaryDirectory() as tmp:
            config = self._fixture(Path(tmp), review=True)
            output = io.StringIO()
            with redirect_stdout(output):
                code = landscape_cli.main(["audit-project", str(config)])
            self.assertEqual(code, 1)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], REVIEW)
            self.assertFalse(result["signoff"])

            output = io.StringIO()
            with redirect_stdout(output):
                code = landscape_cli.main(["audit-project", str(config), "--allow-review"])
            self.assertEqual(code, 0)
            result = json.loads(output.getvalue())
            self.assertEqual(result["status"], REVIEW)
            self.assertFalse(result["signoff"])


if __name__ == "__main__":
    unittest.main()

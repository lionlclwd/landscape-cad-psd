import json
import tempfile
import unittest
from pathlib import Path

import sys

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from audit_delivery_manifest import audit_manifest, digest


class DeliveryManifestTests(unittest.TestCase):
    def fixture(self, root: Path):
        work = root / "work"
        delivery = root / "delivery"
        work.mkdir()
        delivery.mkdir()
        source_job = root / "source-job.json"
        dxf = root / "source.dxf"
        brief = root / "brief.json"
        source_job.write_text('{"version":1}\n', encoding="utf-8")
        dxf.write_bytes(b"DXF fixture")
        brief.write_text('{"title":"fixture"}\n', encoding="utf-8")
        output = delivery / "board.psd"
        preview = delivery / "board.png"
        stage = work / "stage.psd"
        before = work / "before.png"
        for path in (output, preview, stage, before):
            path.write_bytes(path.name.encode())
        job = {
            "speed_profile": "strict",
            "reopen_in_ps": True,
            "run_edit_probe": True,
            "stage": str(stage),
            "output": str(output),
            "preview": str(preview),
            "before": str(before),
            "sample_proof": {"file": str(work / "sample-proof.png")},
        }
        proof = work / "sample-proof.png"
        proof.write_bytes(b"proof")
        (work / "print-job.json").write_text(json.dumps(job), encoding="utf-8")
        registration = {
            "registered_job_sha256": digest(source_job),
            "source_dxf_sha256": digest(dxf),
            "brief_sha256": digest(brief),
        }
        (work / "registration.json").write_text(json.dumps(registration), encoding="utf-8")
        native = work / "native.json"
        native.write_text(json.dumps({
            "status": "success",
            "application": "Adobe Photoshop",
            "script": "C:/skill/finish_layered_psd.jsx",
            "result": "Reopened PSD, native layer count and edit probes passed.",
        }), encoding="utf-8")
        audit = work / "audit.json"
        audit.write_text(json.dumps({
            "sha256": digest(output),
            "source_dxf_sha256": digest(dxf),
            "output": output.name,
            "verify_level": "strict",
            "aesthetic_audit": {"passed": True, "hard_fails": [], "total_score": 96},
        }), encoding="utf-8")
        production = work / "production.json"
        production.write_text(json.dumps({
            "total_seconds": 1.5,
            "photoshop": {"status": "success"},
        }), encoding="utf-8")
        return work, source_job, dxf, brief, native, audit, production

    def test_audit_records_complete_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = self.fixture(Path(tmp))
            result = audit_manifest(*values[:4], native=values[4], audit=values[5], production=values[6])
            self.assertEqual(result["status"], "passed")
            self.assertEqual(result["inputs"]["source_dxf_sha256"], digest(values[2]))
            self.assertIn("sample_proof", result["outputs"]["proofs"])

    def test_audit_rejects_changed_source_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = self.fixture(Path(tmp))
            values[1].write_text('{"version":2}\n', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "Source job fingerprint"):
                audit_manifest(*values[:4], native=values[4], audit=values[5], production=values[6])

    def test_audit_rejects_missing_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = self.fixture(Path(tmp))
            values[0].joinpath("sample-proof.png").unlink()
            with self.assertRaisesRegex(ValueError, "sample_proof proof"):
                audit_manifest(*values[:4], native=values[4], audit=values[5], production=values[6])

    def test_balanced_profile_records_aesthetic_failure_without_signoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = self.fixture(Path(tmp))
            job_path = values[0] / "print-job.json"
            job = json.loads(job_path.read_text(encoding="utf-8"))
            job["speed_profile"] = "balanced"
            job_path.write_text(json.dumps(job), encoding="utf-8")
            audit_path = values[5]
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            audit["verify_level"] = "balanced"
            audit["aesthetic_audit"] = {"passed": False, "hard_fails": ["preview-only finding"]}
            audit_path.write_text(json.dumps(audit), encoding="utf-8")

            result = audit_manifest(*values[:4], native=values[4], audit=audit_path, production=values[6])

            self.assertEqual(result["status"], "passed")
            self.assertFalse(result["verification"]["aesthetic_passed"])
            self.assertEqual(result["verification"]["hard_fails"], ["preview-only finding"])

    def test_strict_profile_rejects_aesthetic_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = self.fixture(Path(tmp))
            audit_path = values[5]
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            audit["aesthetic_audit"] = {"passed": False, "hard_fails": ["unreadable title"]}
            audit_path.write_text(json.dumps(audit), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "Strict PSD audit contains aesthetic hard failures"):
                audit_manifest(*values[:4], native=values[4], audit=audit_path, production=values[6])

    def test_strict_verification_can_upgrade_balanced_render_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = self.fixture(Path(tmp))
            job_path = values[0] / "print-job.json"
            job = json.loads(job_path.read_text(encoding="utf-8"))
            job["speed_profile"] = "balanced"
            job_path.write_text(json.dumps(job), encoding="utf-8")

            result = audit_manifest(*values[:4], native=values[4], audit=values[5], production=values[6])

            self.assertEqual(result["verification"]["level"], "strict")

    def test_verification_cannot_be_weaker_than_render_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            values = self.fixture(Path(tmp))
            audit_path = values[5]
            audit = json.loads(audit_path.read_text(encoding="utf-8"))
            audit["verify_level"] = "balanced"
            audit_path.write_text(json.dumps(audit), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "below the print job profile"):
                audit_manifest(*values[:4], native=values[4], audit=audit_path, production=values[6])


if __name__ == "__main__":
    unittest.main()

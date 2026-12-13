"""Audit the provenance and required files of a Photoshop board delivery."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def require_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise ValueError(f"Missing {label}: {path}")
    return path


def _proof_files(job: dict[str, Any]) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    for key, value in job.items():
        if not key.endswith("_proof") or not isinstance(value, dict):
            continue
        filename = value.get("file")
        if filename:
            found.append((key, Path(filename)))
    return found


def audit_manifest(
    work: Path,
    source_job: Path,
    dxf: Path,
    brief: Path,
    *,
    native: Path | None = None,
    audit: Path | None = None,
    production: Path | None = None,
) -> dict[str, Any]:
    """Validate the immutable inputs and files referenced by a board job.

    This intentionally does not replace ``verify_print_board.py``.  It checks
    provenance and delivery completeness after that geometry/PSD audit passes.
    """
    work = work.resolve()
    source_job = require_file(source_job.resolve(), "source job")
    dxf = require_file(dxf.resolve(), "source DXF")
    brief = require_file(brief.resolve(), "project brief")
    job_path = require_file(work / "print-job.json", "print job")
    registration_path = require_file(work / "registration.json", "registration")
    job = read_json(job_path)
    registration = read_json(registration_path)
    source_job_sha256 = digest(source_job)
    dxf_sha256 = digest(dxf)
    brief_sha256 = digest(brief)
    if registration.get("registered_job_sha256") != source_job_sha256:
        raise ValueError("Source job fingerprint differs from registration")
    if registration.get("source_dxf_sha256") != dxf_sha256:
        raise ValueError("Source DXF fingerprint differs from registration")
    if registration.get("brief_sha256") != brief_sha256:
        raise ValueError("Project brief fingerprint differs from registration")
    if job.get("speed_profile") not in {"fast", "balanced", "strict"}:
        raise ValueError("Print job has no valid speed profile")

    output = require_file(Path(job["output"]), "PSD output")
    preview = require_file(Path(job["preview"]), "preview output")
    stage = require_file(Path(job["stage"]), "staged PSD")
    if job["speed_profile"] == "strict":
        if not job.get("reopen_in_ps") or not job.get("run_edit_probe"):
            raise ValueError("Strict print job does not require Photoshop reopen/edit probes")
        before = require_file(Path(job["before"]), "strict before proof")
    else:
        before = None
    proof_files = []
    for key, path in _proof_files(job):
        proof_files.append((key, str(require_file(path, f"{key} proof"))))

    native_path = require_file(native.resolve() if native else work / "native.json", "Photoshop receipt")
    native_record = read_json(native_path)
    if native_record.get("status") != "success" or native_record.get("application") != "Adobe Photoshop":
        raise ValueError("Photoshop receipt is not a successful native run")
    if Path(native_record.get("script", "")).name.lower() != "finish_layered_psd.jsx":
        raise ValueError("Photoshop receipt points to an unexpected script")
    result_text = str(native_record.get("result", ""))
    if job["speed_profile"] == "strict" and "edit probes passed" not in result_text:
        raise ValueError("Strict Photoshop receipt does not confirm edit probes")

    audit_path = require_file(audit.resolve() if audit else work / "audit.json", "PSD audit")
    audit_record = read_json(audit_path)
    if audit_record.get("sha256") != digest(output):
        raise ValueError("PSD audit hash differs from the delivered PSD")
    if audit_record.get("source_dxf_sha256") != dxf_sha256:
        raise ValueError("PSD audit source DXF fingerprint differs")
    if audit_record.get("output") != output.name:
        raise ValueError("PSD audit output does not match the delivered PSD")
    verification_level = audit_record.get("verify_level")
    profile_order = {"fast": 0, "balanced": 1, "strict": 2}
    if verification_level not in profile_order:
        raise ValueError("PSD audit has no valid verification level")
    if profile_order[verification_level] < profile_order[job["speed_profile"]]:
        raise ValueError("PSD verification level is below the print job profile")
    aesthetic = audit_record.get("aesthetic_audit") or {}
    if verification_level == "strict":
        if aesthetic.get("hard_fails"):
            raise ValueError("Strict PSD audit contains aesthetic hard failures")
        if not aesthetic.get("passed"):
            raise ValueError("Strict PSD aesthetic audit did not pass")

    planting_plan = None
    planting_registration = registration.get("planting_design")
    if planting_registration:
        planting_plan_path = require_file(work / "planting-plan.json", "registered planting plan")
        planting_plan_sha256 = digest(planting_plan_path)
        if planting_registration.get("plan_sha256") != planting_plan_sha256:
            raise ValueError("Planting plan fingerprint differs from registration")
        planting_data = read_json(planting_plan_path)
        planting_plan = {
            "file": str(planting_plan_path),
            "sha256": planting_plan_sha256,
            "tree_count": len(planting_data.get("trees") or []),
            "tier_counts": planting_data.get("tier_counts") or {},
            "ground_patch_count": len(planting_data.get("ground") or []),
            "ground_area_m2": planting_data.get("ground_area_m2"),
        }

    production_record = None
    production_path = None
    if production is not None or (work / "production.json").is_file():
        production_path = require_file(production.resolve() if production else work / "production.json", "production record")
        production_record = read_json(production_path)
        total_seconds = production_record.get("total_seconds")
        if not isinstance(total_seconds, (int, float)) or total_seconds < 0:
            raise ValueError("Production record has an invalid total duration")
        if not production_record.get("photoshop", {}).get("status") == "success":
            raise ValueError("Production record does not contain a successful Photoshop receipt")

    result = {
        "status": "passed",
        "work": str(work),
        "inputs": {
            "source_job": str(source_job),
            "source_job_sha256": source_job_sha256,
            "source_dxf": str(dxf),
            "source_dxf_sha256": dxf_sha256,
            "brief": str(brief),
            "brief_sha256": brief_sha256,
        },
        "outputs": {
            "psd": str(output),
            "preview": str(preview),
            "staged_psd": str(stage),
            "before": str(before) if before else None,
            "proofs": dict(proof_files),
        },
        "photoshop": {
            "receipt": str(native_path),
            "version": native_record.get("version"),
            "result": result_text,
        },
        "verification": {
            "level": verification_level,
            "aesthetic_passed": bool(aesthetic.get("passed")),
            "aesthetic_score": aesthetic.get("total_score"),
            "hard_fails": aesthetic.get("hard_fails") or [],
            "max_boundary_px": audit_record.get("max_boundary_px"),
            "trees_verified": audit_record.get("exact_saved_tree_pixel_layers", audit_record.get("individual_trees")),
        },
        "planting": planting_plan,
        "audit": {"file": str(audit_path), "sha256": audit_record["sha256"]},
        "production": str(production_path) if production_path else None,
    }
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work", type=Path)
    parser.add_argument("source_job", type=Path)
    parser.add_argument("dxf", type=Path)
    parser.add_argument("--brief", required=True, type=Path)
    parser.add_argument("--native", type=Path)
    parser.add_argument("--audit", type=Path)
    parser.add_argument("--production", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = audit_manifest(
        args.work,
        args.source_job,
        args.dxf,
        args.brief,
        native=args.native,
        audit=args.audit,
        production=args.production,
    )
    target = args.output or args.work / "delivery-manifest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()

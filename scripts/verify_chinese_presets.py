"""Audit the evidence links and delivery contract for Chinese-style presets."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


EXPECTED_STYLES = {
    "new_chinese",
    "jiangnan_landscape",
    "jingpai_courtyard",
    "lingnan_garden",
    "bashu_mountain",
    "traditional_garden",
}
REQUIRED_STYLE_KEYS = {
    "id",
    "name",
    "aliases",
    "evidence_cases",
    "thesis",
    "geometry",
    "planting",
    "render",
    "reject",
    "acceptance",
}
REQUIRED_GEOMETRY_KEYS = {"primary_order", "hard_edges", "soft_edges", "cad_actions", "plan_objects"}
REQUIRED_LAYER_GROUPS = {
    "00_source_readonly",
    "01_cad_anchor",
    "10_hardscape",
    "20_water_terrain",
    "30_lawn_bed",
    "40_planting",
    "50_shadow_expression",
    "90_annotation",
    "99_audit",
}


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def audit_presets(
    preset_path: Path,
    cases_path: Path,
    skill_path: Path | None = None,
) -> dict[str, Any]:
    preset = _read_json(preset_path)
    cases = _read_json(cases_path)
    errors: list[str] = []
    styles = preset.get("styles")
    if not isinstance(styles, list):
        errors.append("styles must be a list")
        styles = []
    style_ids = [row.get("id") for row in styles if isinstance(row, dict)]
    if set(style_ids) != EXPECTED_STYLES:
        errors.append(f"style ids must be exactly {sorted(EXPECTED_STYLES)}")
    if len(style_ids) != len(set(style_ids)):
        errors.append("style ids must be unique")

    case_rows = cases.get("cases")
    case_by_id = {
        row.get("code"): row
        for row in case_rows or []
        if isinstance(row, dict) and row.get("code")
    }
    evidence_ids: set[str] = set()
    for style in styles:
        if not isinstance(style, dict):
            errors.append("every style must be an object")
            continue
        sid = style.get("id", "<missing>")
        missing = REQUIRED_STYLE_KEYS - set(style)
        errors.extend(f"{sid}: missing {key}" for key in sorted(missing))
        geometry = style.get("geometry")
        if not isinstance(geometry, dict):
            errors.append(f"{sid}: geometry must be an object")
        else:
            errors.extend(f"{sid}: geometry missing {key}" for key in sorted(REQUIRED_GEOMETRY_KEYS - set(geometry)))
        evidence = style.get("evidence_cases")
        if not isinstance(evidence, list) or not evidence:
            errors.append(f"{sid}: evidence_cases must be non-empty")
            continue
        for item in evidence:
            if not isinstance(item, dict) or not item.get("id"):
                errors.append(f"{sid}: malformed evidence case")
                continue
            code = item["id"]
            evidence_ids.add(code)
            row = case_by_id.get(code)
            if row is None:
                errors.append(f"{sid}: evidence case not found: {code}")
            elif not row.get("url"):
                errors.append(f"{sid}: evidence case has no source URL: {code}")
            if item.get("level") not in {"direct", "inferred", "pending"}:
                errors.append(f"{sid}: invalid evidence level for {code}")
        if len(style.get("acceptance", [])) < 3:
            errors.append(f"{sid}: at least three acceptance checks are required")
        if len(style.get("reject", [])) < 2:
            errors.append(f"{sid}: at least two reject checks are required")

    layer_contract = preset.get("layer_contract")
    if not isinstance(layer_contract, dict) or set(layer_contract) != REQUIRED_LAYER_GROUPS:
        errors.append("layer_contract must contain the complete editable layer contract")
    for key in ("required_inputs", "commercial_gate"):
        if not preset.get(key):
            errors.append(f"missing non-empty {key}")
    if skill_path is not None:
        skill_text = skill_path.read_text(encoding="utf-8")
        if "chinese-style-masterplan.md" not in skill_text or "chinese-style-presets.json" not in skill_text:
            errors.append("SKILL.md does not route to both Chinese-style references")

    report = {
        "status": "ok" if not errors else "error",
        "preset": str(preset_path),
        "cases": str(cases_path),
        "style_count": len(styles),
        "evidence_count": len(evidence_ids),
        "styles": sorted(style_ids),
        "errors": errors,
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    root = Path(__file__).resolve().parents[1]
    parser.add_argument("--preset", type=Path, default=root / "references" / "chinese-style-presets.json")
    parser.add_argument("--cases", type=Path, default=root / "references" / "landscape-case-study.json")
    parser.add_argument("--skill", type=Path, default=root / "SKILL.md")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of a human-readable summary.")
    args = parser.parse_args(argv)
    try:
        report = audit_presets(args.preset, args.cases, args.skill)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        report = {"status": "error", "errors": [str(exc)]}
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"Chinese-style preset audit: {report['status']}")
        print(f"styles={report.get('style_count', 0)} evidence={report.get('evidence_count', 0)}")
        for error in report.get("errors", []):
            print(f"ERROR: {error}", file=sys.stderr)
    return 0 if report["status"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())

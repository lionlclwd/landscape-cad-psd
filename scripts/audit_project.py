"""Audit a landscape CAD -> planting -> Photoshop project manifest.

The audit is deliberately read-only.  It joins the hashes and reports already
produced by the individual stages, but it never invents missing dimensions,
plant specifications, budget values, or vertical design evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any


PASS = "passed"
REVIEW = "review"
BLOCKED = "blocked"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def _resolve(value: Any, base: Path) -> Path | None:
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value.strip()).expanduser()
    return path if path.is_absolute() else (base / path).resolve()


def _status(*, blockers: list[str], reviews: list[str]) -> str:
    return BLOCKED if blockers else REVIEW if reviews else PASS


def _stage(name: str, blockers: list[str], reviews: list[str], **data: Any) -> dict[str, Any]:
    return {"status": _status(blockers=blockers, reviews=reviews),
            "blockers": list(blockers), "reviews": list(reviews), **data}


def _artifact(
    name: str,
    value: Any,
    base: Path,
    blockers: list[str],
    records: dict[str, Any],
    *,
    required: bool,
) -> Path | None:
    path = _resolve(value, base)
    if path is None:
        if required:
            blockers.append(f"缺少必需文件：{name}")
        records[name] = {"path": None, "present": False}
        return None
    if not path.is_file():
        if required:
            blockers.append(f"必需文件不存在：{name} ({path})")
        records[name] = {"path": str(path), "present": False}
        return None
    records[name] = {
        "path": str(path),
        "present": True,
        "bytes": path.stat().st_size,
        "sha256": digest(path),
    }
    return path


def _requirement(
    name: str,
    value: Any,
    blockers: list[str],
    reviews: list[str],
    *,
    commercial: bool,
) -> dict[str, Any]:
    """Check a design-basis item without interpreting its engineering value."""
    if isinstance(value, dict):
        status = str(value.get("status", "")).strip().lower()
        source = value.get("source") or value.get("note")
    else:
        status = "verified" if isinstance(value, str) and value.strip() else ""
        source = value
    if not status:
        if commercial:
            blockers.append(f"缺少设计依据：{name}")
        else:
            reviews.append(f"待补设计依据：{name}")
        return {"status": "missing", "source": source}
    if status in {"pending", "unknown", "review", "unverified"}:
        reviews.append(f"设计依据待核：{name}")
    elif status not in {"verified", "provided", "not_applicable"}:
        reviews.append(f"设计依据状态不明：{name} ({status})")
    if status == "not_applicable" and not source:
        reviews.append(f"未说明为何不适用：{name}")
    return {"status": status, "source": source}


def _audit_source_and_calibration(
    manifest: dict[str, Any],
    base: Path,
    artifacts: dict[str, Any],
    *,
    commercial: bool,
) -> tuple[dict[str, Any], dict[str, Path | None]]:
    blockers: list[str] = []
    reviews: list[str] = []
    declared = manifest.get("artifacts") or {}
    mapping_path = _artifact("mapping", declared.get("mapping"), base, blockers, artifacts, required=commercial)
    mapping: dict[str, Any] = {}
    if mapping_path:
        try:
            mapping = read_json(mapping_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"映射文件不可读：{exc}")
    dxf_value = declared.get("source_dxf")
    dxf_path = _artifact("source_dxf", dxf_value, base, blockers, artifacts, required=True)
    dwg_value = declared.get("source_dwg") or mapping.get("source_dwg")
    dwg_path = _artifact("source_dwg", dwg_value, base, blockers, artifacts, required=bool(dwg_value))
    brief_path = _artifact("brief", declared.get("brief"), base, blockers, artifacts, required=commercial)

    if mapping:
        units = mapping.get("units")
        if not isinstance(units, str) or not units.strip():
            blockers.append("映射未声明 CAD 单位")
        handles = mapping.get("dimension_handles") or []
        expected = mapping.get("expected_dimensions") or {}
        if len(handles) < 2 and len(expected) < 2:
            blockers.append("映射未提供至少两条独立校核尺寸")
        if not (mapping.get("frame_handles") or mapping.get("boundary")):
            blockers.append("映射未提供场界或裁切框")
        declared_coordinate = (manifest.get("requirements") or {}).get("coordinate_system") or {}
        if not mapping.get("coordinate_system") and declared_coordinate.get("status") not in {"verified", "provided"}:
            if commercial:
                blockers.append("映射未声明坐标系")
            else:
                reviews.append("映射未声明坐标系")
        if not mapping.get("geometry_layers"):
            reviews.append("映射未登记几何图层")
        if mapping.get("source_dxf_sha256") and dxf_path:
            if mapping["source_dxf_sha256"] != artifacts["source_dxf"]["sha256"]:
                blockers.append("映射中的 DXF 指纹与当前源文件不一致")
        if mapping.get("source_dwg_sha256") and dwg_path:
            if mapping["source_dwg_sha256"] != artifacts["source_dwg"]["sha256"]:
                blockers.append("映射中的 DWG 指纹与当前源文件不一致")
    else:
        blockers.append("没有可读的项目映射")

    requirements = manifest.get("requirements") or {}
    basis: dict[str, Any] = {}
    for key in ("coordinate_system", "circulation_evidence", "vertical_evidence",
                "climate_site_data", "maintenance_basis", "output_scale", "dpi"):
        basis[key] = _requirement(key, requirements.get(key), blockers, reviews, commercial=commercial)
    if brief_path:
        try:
            brief = read_json(brief_path)
            if requirements.get("output_scale") and brief.get("scale") is None:
                reviews.append("brief 未显式记录输出比例")
            if requirements.get("dpi") and brief.get("dpi") is None:
                reviews.append("brief 未显式记录 DPI")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"brief 不可读：{exc}")
    return (
        _stage("source_and_calibration", blockers, reviews,
               units=mapping.get("units"), coordinate_system=mapping.get("coordinate_system"),
               dimension_check_count=len(mapping.get("dimension_handles") or mapping.get("expected_dimensions") or []),
               frame_handle_count=len(mapping.get("frame_handles") or []), design_basis=basis),
        {"source_dxf": dxf_path, "source_dwg": dwg_path, "mapping": mapping_path, "brief": brief_path},
    )


def _audit_registered_geometry(
    manifest: dict[str, Any],
    base: Path,
    artifacts: dict[str, Any],
    source_paths: dict[str, Path | None],
    *,
    commercial: bool,
) -> dict[str, Any]:
    blockers: list[str] = []
    reviews: list[str] = []
    registered = _artifact("registered_job", (manifest.get("artifacts") or {}).get("registered_job"), base,
                           blockers, artifacts, required=commercial)
    job: dict[str, Any] = {}
    if registered:
        try:
            job = read_json(registered)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"plan-job 不可读：{exc}")
    dxf_record = artifacts.get("source_dxf") or {}
    if job and job.get("source_dxf_sha256") != dxf_record.get("sha256"):
        blockers.append("plan-job 未绑定当前源 DXF")
    if job:
        for field in ("units", "cad_to_pixel", "dimension_checks", "objects"):
            if not job.get(field):
                blockers.append(f"plan-job 缺少 {field}")
        if len(job.get("dimension_checks") or []) < 2:
            blockers.append("plan-job 少于两条尺寸回读")
        if not job.get("trees"):
            reviews.append("plan-job 没有登记乔木定位")
        if not job.get("grass_mounds"):
            mound_basis = (manifest.get("requirements") or {}).get("grass_mounds")
            if isinstance(mound_basis, dict) and mound_basis.get("status") in {"verified", "not_applicable"}:
                pass
            else:
                reviews.append("plan-job 未发现草坡地形记录（需确认是否确实没有）")
    return _stage("registered_geometry", blockers, reviews,
                  plan_job=str(registered) if registered else None,
                  objects=len(job.get("objects") or []), trees=len(job.get("trees") or []),
                  grass_mounds=len(job.get("grass_mounds") or []))


def _audit_cad_readback(manifest: dict[str, Any], base: Path, artifacts: dict[str, Any],
                        source_paths: dict[str, Path | None], *, commercial: bool) -> dict[str, Any]:
    blockers: list[str] = []
    reviews: list[str] = []
    path = _artifact("cad_audit", (manifest.get("artifacts") or {}).get("cad_audit"), base,
                     blockers, artifacts, required=commercial)
    report: dict[str, Any] = {}
    if path:
        try:
            report = read_json(path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"CAD 回读审计不可读：{exc}")
        if report.get("status") != "passed":
            blockers.append("CAD 回读 AUDIT 未通过")
        if report.get("error_count") != 0 or report.get("fix_count") != 0:
            blockers.append("CAD 原生回读 AUDIT 存在错误或自动修复")
        source_hash = (artifacts.get("source_dxf") or {}).get("sha256")
        if not source_hash or report.get("source_dxf_sha256") != source_hash:
            blockers.append("CAD 回读审计没有绑定当前源 DXF")
        if not report.get("readback_sha256"):
            blockers.append("CAD 回读审计缺少回读文件指纹")
        if not isinstance(report.get("control_points"), int) or report.get("control_points", 0) < 3:
            blockers.append("CAD 回读审计未验证至少三个控制点")
        if report.get("max_residual_m") is None:
            blockers.append("CAD 回读审计未报告控制点残差")
    return _stage("cad_readback", blockers, reviews,
                  source_dxf_sha256=report.get("source_dxf_sha256"),
                  readback_sha256=report.get("readback_sha256"),
                  error_count=report.get("error_count"), fix_count=report.get("fix_count"),
                  control_points=report.get("control_points"), max_residual_m=report.get("max_residual_m"))


def _audit_planting(
    manifest: dict[str, Any],
    base: Path,
    artifacts: dict[str, Any],
    *,
    commercial: bool,
) -> dict[str, Any]:
    blockers: list[str] = []
    reviews: list[str] = []
    declared = manifest.get("artifacts") or {}
    required = bool((manifest.get("requirements") or {}).get("planting_required", True))
    planting_path = _artifact("planting_design", declared.get("planting_design"), base, blockers, artifacts,
                              required=commercial and required)
    report_path = _artifact("planting_report", declared.get("planting_report"), base, blockers, artifacts,
                            required=False)
    data: dict[str, Any] = {}
    if planting_path:
        try:
            data = read_json(planting_path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"配植方案不可读：{exc}")
    elif required:
        reviews.append("尚未绑定植物配植方案")
    trees = data.get("trees") or []
    ground = data.get("ground") or []
    if planting_path:
        if not isinstance(trees, list) or not isinstance(ground, list):
            blockers.append("配植方案 trees/ground 不是数组")
            trees, ground = [], []
        missing_tree = [i for i, row in enumerate(trees) if not isinstance(row, dict) or
                        any(not row.get(key) for key in ("tier", "species", "center", "crown_m"))]
        if missing_tree:
            blockers.append(f"{len(missing_tree)} 株配植缺 tier/species/center/crown_m")
        handles = [row.get("handle") for row in trees if isinstance(row, dict) and row.get("handle")]
        if len(handles) != len(set(handles)):
            blockers.append("配植方案存在重复树位 handle")
        if not ground:
            blockers.append("配植方案没有地被分种面")
        for row in ground:
            if not isinstance(row, dict) or not row.get("species"):
                blockers.append("地被分种面缺 species 或有效 area_m2")
                break
            try:
                area = float(row.get("area_m2", 0))
            except (TypeError, ValueError):
                area = 0.0
            if not (area > 0 and area < float("inf")):
                blockers.append("地被分种面缺 species 或有效 area_m2")
                break
        settings = data.get("settings") or {}
        if settings.get("stock_basis") not in {"project", "施工图", "project_schedule"}:
            reviews.append("苗木规格来源不是项目苗木表，当前只能作为方案建议")
        stock = data.get("stock_lots") or []
        if not stock:
            blockers.append("配植方案没有 stock_lots 规格来源")
        elif any(not isinstance(row, dict) or not row.get("source") or
                 not row.get("species") or not row.get("tier") or
                 not (row.get("stock_grade") or row.get("stock_label")) or
                 not (row.get("planting_crown_m") or row.get("crown_m")) or
                 not isinstance(row.get("count"), (int, float)) or row.get("count", 0) <= 0
                 for row in stock):
            blockers.append("stock_lots 存在缺 tier/species、规格、苗木冠幅、整数株/丛数或来源的规格行")
        elif commercial:
            tree_counts = Counter((row.get("tier"), row.get("species"), row.get("stock_grade"))
                                  for row in trees if isinstance(row, dict))
            lot_counts: Counter[tuple[Any, Any, Any]] = Counter()
            for row in stock:
                if not isinstance(row, dict):
                    continue
                key = (row.get("tier"), row.get("species"), row.get("stock_grade"))
                count = row.get("count")
                if not isinstance(count, (int, float)) or int(count) != count:
                    blockers.append("stock_lots 数量必须是整数株/丛/盆")
                    continue
                lot_counts[key] += int(count)
            if tree_counts != lot_counts:
                blockers.append("stock_lots 数量与逐株 species/tier/stock_grade 合计不一致")
    if report_path:
        try:
            report = read_json(report_path)
            if report.get("status") in {"review", "blocked", "partial_error"}:
                reviews.append(f"植物报告状态为 {report.get('status')}")
            if report.get("pending"):
                reviews.append(f"植物报告有 {len(report['pending'])} 项待核")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"植物报告不可读：{exc}")
    species = Counter(row.get("species") for row in trees if isinstance(row, dict) and row.get("species"))
    ground_area = 0.0
    for row in ground:
        if not isinstance(row, dict):
            continue
        try:
            area = float(row.get("area_m2", 0))
        except (TypeError, ValueError):
            area = 0.0
        if area > 0 and area < float("inf"):
            ground_area += area
    return _stage("planting", blockers, reviews,
                  tree_count=len(trees), tier_counts=data.get("tier_counts") or {},
                  species=dict(species), ground_area_m2=round(ground_area, 3), ground_patch_count=len(ground),
                  stock_lot_count=len(data.get("stock_lots") or []))


def _audit_budget(manifest: dict[str, Any], base: Path, artifacts: dict[str, Any], *, commercial: bool) -> dict[str, Any]:
    blockers: list[str] = []
    reviews: list[str] = []
    requirements = manifest.get("requirements") or {}
    required = bool(requirements.get("budget_required", commercial))
    path = _artifact("budget_report", (manifest.get("artifacts") or {}).get("budget_report"), base,
                     blockers, artifacts, required=required)
    report: dict[str, Any] = {}
    if path:
        try:
            report = read_json(path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"预算报告不可读：{exc}")
        if report.get("status") not in {"within_declared_scope", "passed", "ok"}:
            reviews.append(f"预算报告状态为 {report.get('status', 'unknown')}")
        if report.get("pending"):
            reviews.append(f"预算报告有 {len(report['pending'])} 项待核")
    elif required:
        blockers.append("商业签发未绑定预算报告")
    return _stage("budget", blockers, reviews, report_status=report.get("status"),
                  overall=report.get("overall"), pending_count=len(report.get("pending") or []))


def _audit_delivery(manifest: dict[str, Any], base: Path, artifacts: dict[str, Any], *, commercial: bool) -> dict[str, Any]:
    blockers: list[str] = []
    reviews: list[str] = []
    path = _artifact("delivery_manifest", (manifest.get("artifacts") or {}).get("delivery_manifest"), base,
                     blockers, artifacts, required=commercial)
    data: dict[str, Any] = {}
    if path:
        try:
            data = read_json(path)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            blockers.append(f"交付清单不可读：{exc}")
        if data.get("status") != "passed":
            blockers.append("交付指纹闸门未通过")
        outputs = data.get("outputs") or {}
        if not outputs.get("psd") or not outputs.get("preview"):
            blockers.append("交付清单缺 PSD 或预览")
        inputs = data.get("inputs") or {}
        expected_inputs = {
            "source_job_sha256": "registered_job",
            "source_dxf_sha256": "source_dxf",
            "brief_sha256": "brief",
        }
        for input_key, artifact_key in expected_inputs.items():
            expected_hash = (artifacts.get(artifact_key) or {}).get("sha256")
            actual_hash = inputs.get(input_key)
            if not expected_hash:
                continue
            if actual_hash != expected_hash:
                message = f"交付清单 {input_key} 与本项目文件指纹不一致或缺失"
                (blockers if commercial else reviews).append(message)
        if commercial:
            verification = data.get("verification") or {}
            if verification.get("level") != "strict" or not verification.get("aesthetic_passed") or verification.get("hard_fails"):
                blockers.append("正式签发需 strict PSD/CAD 审计、审美通过且零硬性否决")
            project_planting = artifacts.get("planting_design") or {}
            delivery_planting = data.get("planting") or {}
            if project_planting.get("present"):
                if not delivery_planting.get("sha256"):
                    blockers.append("交付清单没有绑定本项目的配植方案指纹")
                elif project_planting.get("sha256") != delivery_planting["sha256"]:
                    blockers.append("项目配植方案与交付彩平的配植指纹不一致")
    elif not commercial:
        reviews.append("概念稿未绑定 PSD 交付清单")
    return _stage("delivery", blockers, reviews, manifest_status=data.get("status"),
                  psd=(data.get("outputs") or {}).get("psd"),
                  proof_count=len((data.get("outputs") or {}).get("proofs") or {}))


def audit_project(config_path: Path, *, output: Path | None = None, allow_review: bool = False) -> dict[str, Any]:
    """Audit a project-manifest JSON and optionally write the audit report."""
    config_path = config_path.resolve()
    if not config_path.is_file():
        raise ValueError(f"Project manifest does not exist: {config_path}")
    manifest = read_json(config_path)
    base = config_path.parent
    mode = str(manifest.get("mode", "commercial")).strip().lower()
    commercial = mode in {"commercial", "construction", "final", "签发", "施工"}
    artifacts: dict[str, Any] = {"project_manifest": {
        "path": str(config_path), "present": True, "bytes": config_path.stat().st_size, "sha256": digest(config_path)}}
    source_stage, source_paths = _audit_source_and_calibration(manifest, base, artifacts, commercial=commercial)
    geometry_stage = _audit_registered_geometry(manifest, base, artifacts, source_paths, commercial=commercial)
    cad_stage = _audit_cad_readback(manifest, base, artifacts, source_paths, commercial=commercial)
    planting_stage = _audit_planting(manifest, base, artifacts, commercial=commercial)
    budget_stage = _audit_budget(manifest, base, artifacts, commercial=commercial)
    delivery_stage = _audit_delivery(manifest, base, artifacts, commercial=commercial)
    stages = {
        "source_and_calibration": source_stage,
        "registered_geometry": geometry_stage,
        "cad_readback": cad_stage,
        "planting": planting_stage,
        "budget": budget_stage,
        "delivery": delivery_stage,
    }
    blockers = [f"{name}: {item}" for name, stage in stages.items() for item in stage["blockers"]]
    reviews = [f"{name}: {item}" for name, stage in stages.items() for item in stage["reviews"]]
    status = _status(blockers=blockers, reviews=reviews)
    result = {
        "schema_version": "1.0.0",
        "status": status,
        "signoff": status == PASS,
        "mode": mode,
        "allow_review": bool(allow_review),
        "project_id": manifest.get("project_id") or manifest.get("title"),
        "scope": manifest.get("scope"),
        "config": str(config_path),
        "artifacts": artifacts,
        "stages": stages,
        "blockers": blockers,
        "reviews": reviews,
        "next_action": "补齐 blockers 后重新审计" if blockers else ("仅可作为概念稿，不得施工签发" if reviews else "可进入商业交付归档"),
    }
    result["exit_code"] = 0 if status == PASS or (status == REVIEW and allow_review) else 1
    if output is not None:
        output = output.resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        result["output"] = str(output)
        output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Project manifest JSON")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--allow-review", action="store_true", help="Allow a review-only concept package; never marks it signed off")
    args = parser.parse_args()
    try:
        result = audit_project(args.config, output=args.output, allow_review=args.allow_review)
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        print(json.dumps({"status": BLOCKED, "error": str(exc), "exit_code": 1}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())

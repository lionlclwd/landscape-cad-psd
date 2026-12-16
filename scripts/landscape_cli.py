"""Universal cross-model and cross-architecture CLI for landscape-cad-psd.

Designed so any AI model (frontier or lightweight, tight or wide timeout,
PowerShell/CMD/Bash/MCP caller) can run fast, reliable, verified Photoshop
colored-plan workflows with zero environment boilerplate and compact JSON output.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path, PureWindowsPath
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from _io_utils import configure_utf8_stdio
from cache_io import cache_lock
from runtime_env import (
    build_subprocess_env,
    default_cache_dir,
    discover_icc,
    discover_node,
    discover_powershell,
    discover_python,
    environment_report,
    recommended_workers,
)
from landscape_cost_system import estimate_from_json
from activity_palettes import activity_catalog, activity_default
from north_arrow import preset_info
from surface_profiles import finish_info

SPEED_PROFILES: dict[str, dict[str, Any]] = {
    "fast": {
        "label": "极速原画",
        "description": "完整 A3 300ppi 原生可编辑分层 PSD + PNG + AI 视觉缩略图，跳过冗余开关对照图与重开探针，适配短超时 AI 模型快速出图与迭代。",
        "verify_level": "fast",
        "include_proofs": False,
        "reopen_in_ps": False,
        "typical_seconds_warm": "8-14s",
    },
    "balanced": {
        "label": "标准交付",
        "description": "完整原生 PSD + Photoshop 重开结构/字体/边界校验 + 缓存加速的 79 面几何与 244 树冠核验 + 100 分美学审查，适合日常交付。",
        "verify_level": "balanced",
        "include_proofs": False,
        "reopen_in_ps": True,
        "typical_seconds_warm": "14-22s",
    },
    "strict": {
        "label": "商业全检",
        "description": "100% 保留全部 6 组开关对照 PNG、编辑性实测探针、全量几何/像素/美学审计，并通过并发加速与缓存提速 2-3 倍。",
        "verify_level": "strict",
        "include_proofs": True,
        "reopen_in_ps": True,
        "typical_seconds_warm": "24-36s",
    },
}


def _parse_last_json(stdout: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    if not text:
        return {}
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {"value": data}
    except json.JSONDecodeError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return {"raw_stdout": text[-1200:]}


def _run_checked(cmd: list[str], *, env: dict[str, str], step: str, timeout: int | None = None) -> tuple[str, float]:
    t0 = time.perf_counter()
    proc = subprocess.run(
        cmd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        if len(detail) > 1500:
            detail = detail[-1500:]
        raise RuntimeError(f"{step} failed (exit {proc.returncode}): {detail}")
    return proc.stdout, elapsed


def _generate_ai_preview(png_path: Path, jpg_path: Path, max_width: int = 1600) -> dict[str, Any] | None:
    if not png_path.is_file():
        return None
    from PIL import Image

    with Image.open(png_path) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        if w > max_width:
            nh = max(1, round(h * max_width / w))
            rgb = rgb.resize((max_width, nh), Image.Resampling.LANCZOS)
        jpg_path.parent.mkdir(parents=True, exist_ok=True)
        rgb.save(jpg_path, format="JPEG", quality=90, optimize=True)
        return {"path": str(jpg_path), "size": list(rgb.size), "bytes": jpg_path.stat().st_size}


def cmd_doctor(args: argparse.Namespace) -> dict[str, Any]:
    report = environment_report(check_photoshop=not args.no_ps, warm_photoshop=args.warm_ps)
    report["speed_profiles"] = SPEED_PROFILES
    return report


def cmd_styles(args: argparse.Namespace) -> dict[str, Any]:
    profiles = json.loads((SKILL_ROOT / "references" / "style-profiles.json").read_text("utf-8"))
    strategies = json.loads((SKILL_ROOT / "references" / "aesthetic-strategies.json").read_text("utf-8"))
    source_catalog = json.loads((SKILL_ROOT / "references" / "style-reference-catalog.json").read_text("utf-8"))
    preset_assets_path = "assets/plan-library/preset-assets.json"
    preset_assets = json.loads((SKILL_ROOT / preset_assets_path).read_text("utf-8"))["presets"]
    sample_paths = {key: asset["preview"]["file"] for key, asset in preset_assets.items()}
    preview_paths = {key: Path(path).with_suffix(".webp").as_posix() for key, path in sample_paths.items()}
    family_summaries = []
    source_styles = {row["id"]: row for row in source_catalog["style_sets"]}
    for style in source_catalog["style_sets"]:
        cases = [dict(row) for row in style["source_cases_by_scale"]]
        family_summaries.append({
            "id": style["id"],
            "name": style["name"],
            "preview_image": preview_paths[style["id"]],
            "sample_image": sample_paths[style["id"]],
            "north_arrow": preset_info(style["id"]),
            "surface_finish": finish_info(style["id"]),
            "member_profiles": [style["id"]],
            "source_cases_by_scale": cases,
            "source_basis": cases[0]['source_id'],
            "supported": True,
            "has_case_at_all_scales": all(row.get("case") for row in cases),
        })
    items = []
    for row in profiles.get("profiles", []):
        raw_cases = row.get("mooool_reference_cases") or row.get("representative_cases") or []
        cases = [
            c["case_id"] if isinstance(c, dict) and "case_id" in c else str(c)
            for c in raw_cases[:3]
        ]
        items.append({
            "id": row["id"],
            "name": row["name"],
            "preview_image": preview_paths[row["id"]],
            "sample_image": sample_paths[row["id"]],
            "bundled_assets": {"crowns": len(preset_assets[row["id"]]["crowns"]),
                               "materials": len(preset_assets[row["id"]]["materials"])},
            "style_family": {"id": row["id"], "name": row["name"]},
            "source_id": row['source_id'],
            "activity_palette": activity_default(row["id"]),
            "north_arrow": preset_info(row["id"]),
            "surface_finish": finish_info(row["id"]),
            "axis": row.get("axis", ""),
            "aliases": list(row.get("aliases") or [])[:4],
            "summary": row.get("visual_direction") or row.get("summary") or row.get("positioning", ""),
            "published_precedents": cases,
            "source_cases_by_scale": source_styles[row["id"]]["source_cases_by_scale"],
        })
    strategy_map = strategies.get("strategies") or strategies.get("color_strategies") or {}
    strategy_summaries = [
        {
            "id": sid,
            "code": sdata.get("code", ""),
            "name": sdata.get("name", sid),
        }
        for sid, sdata in strategy_map.items()
        if isinstance(sdata, dict)
    ]
    return {
        "count": len(items),
        "family_count": len(family_summaries),
        "preview_gallery": "references/style-gallery.md",
        "preset_asset_catalog": preset_assets_path,
        "style_families": family_summaries,
        "styles": items,
        "activity_palettes": activity_catalog()["presets"],
        "published_plan_precedents": source_catalog["published_projects"],
        "style_source_basis": source_catalog["selection_rule"],
        "color_strategies": list(strategy_map.keys()),
        "color_strategy_details": strategy_summaries,
        "speed_profiles": list(SPEED_PROFILES.keys()),
    }


_COLOR_STRATEGY_ALIASES: dict[str, str] = {
    "a": "accent_driven",
    "b": "theme_driven",
    "c": "analogous_driven",
    "d": "complementary_driven",
    "custom": "custom_constrained",
    "auto": "auto",
    "accent_driven": "accent_driven",
    "theme_driven": "theme_driven",
    "analogous_driven": "analogous_driven",
    "complementary_driven": "complementary_driven",
    "custom_constrained": "custom_constrained",
}

_TEXT_DENSITY_ALIASES: dict[str, str] = {
    "low": "normal",
    "medium": "normal",
    "normal": "normal",
    "high": "high",
}


def _normalize_color_strategy(value: str | None, *, allow_auto_or_custom: bool) -> str | None:
    if not value:
        return None
    mapped = _COLOR_STRATEGY_ALIASES.get(str(value).strip().lower())
    if mapped is None:
        raise ValueError(f"Unknown color strategy '{value}'.")
    if not allow_auto_or_custom and mapped in ("auto", "custom_constrained"):
        raise ValueError(f"Secondary color strategy cannot be '{value}'.")
    return mapped


def _normalize_text_density(value: str | None) -> str | None:
    if not value:
        return None
    mapped = _TEXT_DENSITY_ALIASES.get(str(value).strip().lower())
    if mapped is None:
        raise ValueError(f"Unknown text density '{value}'. Choose 'normal' or 'high'.")
    return mapped


def _normalize_scale(value: Any) -> str | None:
    if value is None or value == "":
        return None
    text = str(value).strip().replace("：", ":")
    if ":" in text:
        parts = [p.strip() for p in text.split(":", 1)]
        if parts[0] in ("1", "1.0") and parts[1]:
            text = parts[1]
    num = float(text)
    if num <= 0:
        raise ValueError(f"Scale must be positive, got {value!r}.")
    return str(int(num)) if num.is_integer() else str(num)


def cmd_select_style(args: argparse.Namespace) -> dict[str, Any]:
    py = discover_python(args.python)
    env = build_subprocess_env()
    cmd = [str(py), str(SCRIPTS_DIR / "select_landscape_style.py")]
    if args.query:
        cmd.append(args.query)
    if args.image:
        cmd.extend(["--image", str(args.image)])
    if getattr(args, "scale", None):
        cmd.extend(["--scale", _normalize_scale(args.scale)])
    if getattr(args, "case", None):
        cmd.extend(["--case", str(args.case)])
    if args.color_strategy:
        cmd.extend(["--color-strategy", _normalize_color_strategy(args.color_strategy, allow_auto_or_custom=True)])
    if args.secondary_strategy:
        cmd.extend(["--secondary-strategy", _normalize_color_strategy(args.secondary_strategy, allow_auto_or_custom=False)])
    if args.text_density:
        cmd.extend(["--text-density", _normalize_text_density(args.text_density)])
    for brand in args.brand_color or []:
        cmd.extend(["--brand-color", brand])
    for forbid in args.forbid_color or []:
        cmd.extend(["--forbid-color", forbid])
    for ref in args.ref_image or []:
        cmd.extend(["--ref-image", ref])
    if args.recipe_out:
        cmd.extend(["--recipe-out", str(Path(args.recipe_out).resolve())])
    stdout, elapsed = _run_checked(cmd, env=env, step="select_landscape_style")
    data = _parse_last_json(stdout)
    if args.compact and isinstance(data, dict):
        matched = data.get("matched_profiles") or data.get("matches") or data.get("reference_image_suggestions") or []
        top = matched[0] if matched and isinstance(matched[0], dict) else {}
        recipe = data.get("replication_recipe") or {}
        aesthetic = recipe.get("aesthetic_system") or {}
        axes = aesthetic.get("decision_axes") or {}
        return {
            "status": "ok",
            "elapsed_seconds": round(elapsed, 3),
            "selected_style": recipe.get("base_profile_id") or top.get("id") or data.get("selected_style_id"),
            "selected_name": recipe.get("base_profile_name") or top.get("name"),
            "source_id": (recipe.get('asset_selection') or {}).get('id'),
            "north_arrow": recipe.get("north_arrow"),
            "surface_finish": recipe.get("surface_finish"),
            "matched_profiles": [
                {"id": m.get("id"), "name": m.get("name"), "score": m.get("score")}
                for m in matched[:3]
                if isinstance(m, dict)
            ],
            "recipe_out": str(Path(args.recipe_out).resolve()) if args.recipe_out else None,
            "color_strategy": axes.get("color_strategy"),
            "color_strategy_code": axes.get("color_strategy_code"),
            "color_strategy_name": axes.get("color_strategy_name"),
            "secondary_strategy": axes.get("secondary_strategy"),
            "next_step": data.get("next_step"),
        }
    data["elapsed_seconds"] = round(elapsed, 3)
    return data


def _execute_render_single(params: dict[str, Any]) -> dict[str, Any]:
    directories = {Path(params[key]).resolve() for key in ("work", "delivery")}
    with ExitStack() as locks:
        for directory in sorted(directories):
            lock = directory.parent / f".{directory.name}.landscape-render.lock"
            try:
                locks.enter_context(cache_lock(lock, timeout_s=0))
            except TimeoutError as error:
                raise ValueError(f"Another render owns this output directory: {directory}") from error
        return _render_stages(params)


def _render_stages(params: dict[str, Any]) -> dict[str, Any]:
    total_t0 = time.perf_counter()
    profile = params.get("profile", "balanced")
    if profile not in SPEED_PROFILES:
        raise ValueError(f"Unknown profile '{profile}'. Choose one of: {', '.join(SPEED_PROFILES)}")
    verify_level = params.get("verify_level") or profile
    native_profile = max((profile, verify_level), key=tuple(SPEED_PROFILES).index)
    lock_timeout = int(params.get("lock_timeout", 300))
    if not 0 <= lock_timeout <= 2147483:
        raise ValueError("lock_timeout must be within the Photoshop writer's supported range")
    py = discover_python(params.get("python"))
    node = discover_node()
    pwsh = discover_powershell()
    if not node:
        raise RuntimeError("Node.js not found on PATH")
    if not pwsh:
        raise RuntimeError("PowerShell (pwsh or powershell) not found on PATH")
    env = build_subprocess_env()
    workers = recommended_workers(params.get("workers"))
    work_dir = Path(params["work"]).resolve()
    delivery_dir = Path(params["delivery"]).resolve()
    source_job = Path(params["source_job"]).resolve()
    dxf = Path(params["dxf"]).resolve()
    brief = Path(params["brief"]).resolve()
    cad_cache = Path(params["cad_cache"]).resolve() if params.get("cad_cache") else default_cache_dir()
    cad_cache.mkdir(parents=True, exist_ok=True)
    icc = discover_icc(params.get("icc"))

    # Stage 1: Prepare CAD & parallel assets
    prep_cmd = [
        str(py),
        str(SCRIPTS_DIR / "prepare_print_board.py"),
        str(source_job),
        str(dxf),
        str(brief),
        str(work_dir),
        str(delivery_dir),
        "--workers",
        str(workers),
        "--cad-cache",
        str(cad_cache),
        "--speed-profile",
        native_profile,
        "--lock-timeout",
        str(lock_timeout),
    ]
    if icc:
        prep_cmd.extend(["--icc", str(icc)])
    if params.get("min_coverage_ratio") and float(params["min_coverage_ratio"]) > 0:
        prep_cmd.extend(["--min-coverage-ratio", str(params["min_coverage_ratio"])])
    if params.get("style"):
        prep_cmd.extend(["--style", str(params["style"])])
    if params.get("style_recipe"):
        prep_cmd.extend(["--style-recipe", str(Path(params["style_recipe"]).resolve())])
    if params.get("track_style"):
        prep_cmd.extend(["--track-style", str(params["track_style"])])
    if params.get("court_palettes"):
        prep_cmd.extend(["--court-palettes", str(params["court_palettes"])])
    if params.get("planting_design"):
        prep_cmd.extend(["--planting-design", str(Path(params["planting_design"]).resolve())])
    if params.get("benchmark"):
        prep_cmd.append("--benchmark")

    _, prep_s = _run_checked(prep_cmd, env=env, step="CAD and asset preparation")
    job_path = work_dir / "print-job.json"
    native_job_path = work_dir / "native-job.json"
    receipt_path = work_dir / "native.json"
    audit_path = work_dir / "audit.json"

    # Stage 2: Parallel off-host PSD staging
    stage_out, stage_s = _run_checked(
        [str(node), str(SCRIPTS_DIR / "stage_layered_psd.cjs"), str(job_path)],
        env=env,
        step="PSD stack staging",
    )
    stage_info = _parse_last_json(stage_out)

    # Stage 3: Native Photoshop typesetting, save & export (serialized by COM lock)
    ps_cmd = [
        str(pwsh),
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPTS_DIR / "invoke_photoshop.ps1"),
        "-ScriptPath",
        str(SCRIPTS_DIR / "finish_layered_psd.jsx"),
        "-JobPath",
        str(native_job_path),
        "-ReceiptPath",
        str(receipt_path),
        "-LockTimeoutSeconds",
        str(lock_timeout),
    ]
    _, ps_s = _run_checked(ps_cmd, env=env, step="Photoshop native finish")
    receipt = json.loads(receipt_path.read_text("utf-8"))

    # Stage 4: Readback verification + AI preview thumbnail
    verify_cmd = [
        str(py),
        str(SCRIPTS_DIR / "verify_print_board.py"),
        str(work_dir),
        str(dxf),
        "--report",
        str(audit_path),
        "--verify-level",
        verify_level,
        "--cad-cache",
        str(cad_cache),
    ]
    if params.get("min_coverage_ratio") and float(params["min_coverage_ratio"]) > 0:
        verify_cmd.extend(["--min-coverage-ratio", str(params["min_coverage_ratio"])])
    if params.get("strict_aesthetic"):
        verify_cmd.append("--strict-aesthetic")

    # Run verification and lightweight AI vision preview generation in parallel
    job_data = json.loads(job_path.read_text("utf-8"))
    preview_png = Path(job_data["preview"])
    ai_preview_jpg = delivery_dir / (preview_png.stem + "-ai-preview.jpg")
    if params.get("no_ai_preview"):
        _, verify_s = _run_checked(verify_cmd, env=env, step="PSD and CAD readback")
        ai_preview_info = None
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            v_fut = pool.submit(_run_checked, verify_cmd, env=env, step="PSD and CAD readback")
            p_fut = pool.submit(_generate_ai_preview, preview_png, ai_preview_jpg, int(params.get("preview_max_width", 1600)))
            _, verify_s = v_fut.result()
            ai_preview_info = p_fut.result()

    total_s = time.perf_counter() - total_t0
    registration = json.loads((work_dir / "registration.json").read_text("utf-8"))
    report = json.loads(audit_path.read_text("utf-8"))
    production = {
        "profile": profile,
        "native_profile": native_profile,
        "verify_level": verify_level,
        "total_seconds": round(total_s, 3),
        "prepare_command_seconds": round(prep_s, 3),
        "stage_command_seconds": round(stage_s, 3),
        "photoshop_command_seconds": round(ps_s, 3),
        "verification_seconds": round(verify_s, 3),
        "preparation": registration.get("performance"),
        "stage": stage_info,
        "photoshop": receipt,
        "ai_preview": ai_preview_info,
        "verification": report,
    }
    (work_dir / "production.json").write_text(json.dumps(production, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest_path = work_dir / "delivery-manifest.json"
    _, manifest_s = _run_checked(
        [
            str(py),
            str(SCRIPTS_DIR / "audit_delivery_manifest.py"),
            str(work_dir),
            str(source_job),
            str(dxf),
            "--brief",
            str(brief),
            "--native",
            str(receipt_path),
            "--audit",
            str(audit_path),
            "--production",
            str(work_dir / "production.json"),
            "--output",
            str(manifest_path),
        ],
        env=env,
        step="Delivery provenance manifest",
    )

    aa = report.get("aesthetic_audit") or {}
    applied_style = registration.get("applied_style_recipe") or {}
    compact_summary = {
        "status": "ok",
        "profile": profile,
        "native_profile": native_profile,
        "verify_level": verify_level,
        "style": params.get("style") or applied_style.get("preset_id") or applied_style.get("style_id") or "project_reference",
        "total_seconds": round(total_s, 3),
        "timings": {
            "prepare_s": round(prep_s, 3),
            "stage_s": round(stage_s, 3),
            "photoshop_s": round(ps_s, 3),
            "writer_wait_s": receipt["lock_wait_seconds"],
            "writer_execution_s": receipt["execution_seconds"],
            "verify_s": round(verify_s, 3),
            "manifest_s": round(manifest_s, 3),
            "photoshop_phases": receipt.get("result"),
        },
        "outputs": {
            "psd": job_data.get("output") or report.get("output"),
            "png": job_data.get("preview"),
            "ai_preview_jpg": ai_preview_info["path"] if ai_preview_info else None,
            "audit_json": str(audit_path),
            "production_json": str(work_dir / "production.json"),
            "delivery_manifest": str(manifest_path),
        },
        "metrics": {
            "cad_cache_hit": bool((registration.get("performance") or {}).get("cad_cache_hit")),
            "dxf_verify_cache_hit": bool(report.get("dxf_verify_cache_hit")),
            "max_boundary_px": report.get("max_boundary_px"),
            "trees_verified": report.get("exact_saved_tree_pixel_layers", report.get("individual_trees")),
            "aesthetic_passed": aa.get("passed"),
            "aesthetic_score": aa.get("total_score"),
            "hard_fails": aa.get("hard_fails", []),
            "track_style": ((registration.get("presentation") or {}).get("paint_summary") or {}).get("track_style"),
            "court_palettes": ((registration.get("presentation") or {}).get("paint_summary") or {}).get("court_palettes"),
            "courts_and_tracks_verified": report.get("courts_and_tracks"),
            "north_arrow": report.get("north_arrow"),
            "surface_finish": report.get("surface_finish"),
            "visual_hierarchy": report.get('visual_hierarchy'),
        },
    }
    if registration.get("stem_design"):
        compact_summary["outputs"]["planting_schedule"] = registration["stem_design"]["schedule"]
    if report.get("stem_design"):
        compact_summary["metrics"]["designed_crowns_verified"] = report["stem_design"]["verified_stems"]
        compact_summary["metrics"]["resized_from_cad"] = report["stem_design"]["resized_from_cad"]
    if params.get("full"):
        compact_summary["production"] = production
    return compact_summary


def cmd_render(args: argparse.Namespace) -> dict[str, Any]:
    params = {
        "source_job": args.source_job,
        "dxf": args.dxf,
        "brief": args.brief,
        "work": args.work,
        "delivery": args.delivery,
        "style": args.style,
        "style_recipe": args.style_recipe,
        "track_style": args.track_style,
        "court_palettes": args.court_palettes,
        "planting_design": args.planting_design,
        "cad_cache": args.cad_cache,
        "profile": args.profile,
        "verify_level": args.verify_level,
        "workers": args.workers,
        "min_coverage_ratio": args.min_coverage_ratio,
        "strict_aesthetic": args.strict_aesthetic,
        "benchmark": args.benchmark,
        "no_ai_preview": args.no_ai_preview,
        "preview_max_width": args.preview_max_width,
        "lock_timeout": args.lock_timeout,
        "python": args.python,
        "icc": args.icc,
        "full": not args.compact,
    }
    return _execute_render_single(params)


def cmd_render_batch(args: argparse.Namespace) -> dict[str, Any]:
    """Pipeline multiple style renders: overlap CPU prepare/stage/verify with serial Photoshop COM."""
    raw_styles = args.styles
    if isinstance(raw_styles, list):
        styles = [str(s).strip() for s in raw_styles if str(s).strip()]
    else:
        styles = [s.strip() for s in str(raw_styles).split(",") if s.strip()]
    if not styles:
        raise ValueError("Provide at least one style ID in --styles")
    work_root = Path(args.work_root).resolve()
    delivery_root = Path(args.delivery_root).resolve()
    directories = {}
    for style in styles:
        folder = style.replace("/", "_").replace("\\", "_")
        if (folder in (".", "..") or folder.endswith(".") or PureWindowsPath(folder).is_reserved()
                or any(ord(char) < 32 or char in ':*?"<>|' for char in folder)):
            raise ValueError(f"Invalid style output directory: {style}")
        if folder.casefold() in directories:
            raise ValueError(f"Styles share an output directory: {directories[folder.casefold()]} / {style}")
        directories[folder.casefold()] = style
        if any((root / folder).resolve().parent != root for root in (work_root, delivery_root)):
            raise ValueError(f"Style output resolves outside its root: {style}")
    if not 1 <= args.pipeline_concurrency <= 4:
        raise ValueError("pipeline_concurrency must be between 1 and 4")
    worker_budget = recommended_workers(args.workers)
    concurrency = min(args.pipeline_concurrency, len(styles), worker_budget)
    per_job_workers = worker_budget // concurrency
    cad_cache = Path(args.cad_cache).resolve() if args.cad_cache else default_cache_dir()
    cad_cache.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()
    def run_one(style_id: str) -> dict[str, Any]:
        safe = style_id.replace("/", "_").replace("\\", "_")
        params = {
            "source_job": args.source_job,
            "dxf": args.dxf,
            "brief": args.brief,
            "work": str(work_root / safe),
            "delivery": str(delivery_root / safe),
            "style": style_id,
            "track_style": getattr(args, "track_style", "") or "",
            "court_palettes": getattr(args, "court_palettes", "") or "",
            "planting_design": getattr(args, "planting_design", "") or "",
            "cad_cache": str(cad_cache),
            "profile": args.profile,
            "verify_level": args.verify_level,
            "workers": per_job_workers,
            "min_coverage_ratio": args.min_coverage_ratio,
            "strict_aesthetic": args.strict_aesthetic,
            "no_ai_preview": args.no_ai_preview,
            "preview_max_width": args.preview_max_width,
            "lock_timeout": args.lock_timeout,
            "python": args.python,
            "icc": args.icc,
            "full": False,
        }
        try:
            return _execute_render_single(params)
        except Exception as exc:
            return {"status": "error", "style": style_id, "error": str(exc)}

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(run_one, styles))
    wall_s = time.perf_counter() - t0
    succeeded = [r for r in results if r.get("status") == "ok"]
    return {
        "status": "ok" if len(succeeded) == len(results) else "partial_error",
        "profile": args.profile,
        "pipeline_concurrency": concurrency,
        "workers_per_board": per_job_workers,
        "total_wall_seconds": round(wall_s, 3),
        "avg_seconds_per_board": round(wall_s / max(1, len(results)), 3),
        "succeeded": len(succeeded),
        "failed": len(results) - len(succeeded),
        "results": results,
    }


def cmd_verify(args: argparse.Namespace) -> dict[str, Any]:
    py = discover_python(args.python)
    env = build_subprocess_env()
    cad_cache = Path(args.cad_cache).resolve() if args.cad_cache else default_cache_dir()
    cmd = [
        str(py),
        str(SCRIPTS_DIR / "verify_print_board.py"),
        str(Path(args.work).resolve()),
        str(Path(args.dxf).resolve()),
        "--verify-level",
        args.verify_level,
        "--cad-cache",
        str(cad_cache),
    ]
    if args.report:
        cmd.extend(["--report", str(Path(args.report).resolve())])
    if args.min_coverage_ratio > 0:
        cmd.extend(["--min-coverage-ratio", str(args.min_coverage_ratio)])
    if args.strict_aesthetic:
        cmd.append("--strict-aesthetic")
    stdout, elapsed = _run_checked(cmd, env=env, step="verify_print_board")
    report = _parse_last_json(stdout)
    if args.compact:
        aa = report.get("aesthetic_audit") or {}
        return {
            "status": "ok",
            "elapsed_seconds": round(elapsed, 3),
            "verify_level": report.get("verify_level", args.verify_level),
            "dxf_verify_cache_hit": bool(report.get("dxf_verify_cache_hit")),
            "output": report.get("output"),
            "north_arrow": report.get("north_arrow"),
            "surface_finish": report.get("surface_finish"),
            "visual_hierarchy": report.get('visual_hierarchy'),
            "max_boundary_px": report.get("max_boundary_px"),
            "trees_verified": report.get("exact_saved_tree_pixel_layers", report.get("individual_trees")),
            "aesthetic_passed": aa.get("passed"),
            "aesthetic_score": aa.get("total_score"),
            "hard_fails": aa.get("hard_fails", []),
        }
    report["elapsed_seconds"] = round(elapsed, 3)
    return report


def _format_box_args(box: Any, flag: str) -> list[str]:
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError(f"'{flag}' requires an array of 4 integers [X0, Y0, X1, Y1].")
    return [flag, *[str(int(v)) for v in box]]


def _build_patch_argv(arguments: dict[str, Any]) -> list[str]:
    raw_args = arguments.get("patch_args")
    if raw_args:
        argv = [str(x) for x in raw_args]
        if argv and argv[0] == "--":
            argv = argv[1:]
        if not argv:
            raise ValueError("patch_args cannot be empty.")
        return argv
    op = arguments.get("operation")
    if not op:
        raise ValueError("Provide either structured 'operation' (cutout|patch-region|replace-region|retype-box) or raw 'patch_args'.")
    if op == "cutout":
        inp = arguments.get("input")
        out = arguments.get("output")
        if not inp or not out:
            raise ValueError("operation='cutout' requires 'input' and 'output'.")
        argv = ["cutout", str(inp), str(out)]
        if arguments.get("mode"):
            argv.extend(["--mode", str(arguments["mode"])])
        if arguments.get("lo") is not None:
            argv.extend(["--lo", str(arguments["lo"])])
        if arguments.get("hi") is not None:
            argv.extend(["--hi", str(arguments["hi"])])
        if arguments.get("denoise"):
            argv.append("--denoise")
        return argv
    if op == "patch-region":
        base = arguments.get("base")
        out = arguments.get("output")
        box = arguments.get("box")
        if not base or not out or box is None:
            raise ValueError("operation='patch-region' requires 'base', 'output', and 'box'.")
        argv = ["patch-region", "--base", str(base), "--out", str(out), *_format_box_args(box, "--box")]
        if arguments.get("feather") is not None:
            argv.extend(["--feather", str(int(arguments["feather"]))])
        if arguments.get("strip") is not None:
            argv.extend(["--strip", str(int(arguments["strip"]))])
        if arguments.get("warm_tol") is not None:
            argv.extend(["--warm-tol", str(arguments["warm_tol"])])
        return argv
    if op == "replace-region":
        base = arguments.get("base")
        replacement = arguments.get("replacement")
        out = arguments.get("output")
        box = arguments.get("box")
        if not base or not replacement or not out or box is None:
            raise ValueError("operation='replace-region' requires 'base', 'replacement', 'output', and 'box'.")
        argv = [
            "replace-region",
            "--base",
            str(base),
            "--replacement",
            str(replacement),
            "--out",
            str(out),
            *_format_box_args(box, "--box"),
        ]
        if arguments.get("fit"):
            argv.extend(["--fit", str(arguments["fit"])])
        if arguments.get("height") is not None:
            argv.extend(["--height", str(int(arguments["height"]))])
        if arguments.get("ref_box") is not None:
            argv.extend(_format_box_args(arguments["ref_box"], "--ref-box"))
        if arguments.get("shadow"):
            argv.append("--shadow")
        if arguments.get("feather") is not None:
            argv.extend(["--feather", str(int(arguments["feather"]))])
        if arguments.get("strip") is not None:
            argv.extend(["--strip", str(int(arguments["strip"]))])
        return argv
    if op == "retype-box":
        base = arguments.get("base")
        out = arguments.get("output")
        box = arguments.get("box")
        fields = arguments.get("fields")
        if not base or not out or box is None or not fields:
            raise ValueError("operation='retype-box' requires 'base', 'output', 'box', and 'fields'.")
        argv = [
            "retype-box",
            "--base",
            str(base),
            "--out",
            str(out),
            *_format_box_args(box, "--box"),
            "--fields",
            str(fields),
        ]
        if arguments.get("grid"):
            argv.extend(["--grid", str(arguments["grid"])])
        if arguments.get("label_size") is not None:
            argv.extend(["--label-size", str(int(arguments["label_size"]))])
        if arguments.get("value_size") is not None:
            argv.extend(["--value-size", str(int(arguments["value_size"]))])
        if arguments.get("label_color"):
            argv.extend(["--label-color", str(arguments["label_color"])])
        if arguments.get("value_color"):
            argv.extend(["--value-color", str(arguments["value_color"])])
        if arguments.get("no_auto_contrast"):
            argv.append("--no-auto-contrast")
        if arguments.get("font"):
            argv.extend(["--font", str(arguments["font"])])
        if arguments.get("font_bold"):
            argv.extend(["--font-bold", str(arguments["font_bold"])])
        return argv
    raise ValueError(f"Unsupported patch operation '{op}'. Choose cutout, patch-region, replace-region, or retype-box.")


def cmd_patch(args: argparse.Namespace) -> dict[str, Any]:
    py = discover_python(args.python)
    env = build_subprocess_env()
    patch_args = list(args.patch_args or [])
    if patch_args and patch_args[0] == "--":
        patch_args = patch_args[1:]
    if not patch_args:
        raise ValueError("Provide board_patch.py arguments (cutout, patch-region, replace-region, or retype-box).")
    cmd = [str(py), str(SCRIPTS_DIR / "board_patch.py"), *patch_args]
    stdout, elapsed = _run_checked(cmd, env=env, step="board_patch")
    data = _parse_last_json(stdout)
    data["elapsed_seconds"] = round(elapsed, 3)
    return data


def cmd_classify_cad(args: argparse.Namespace) -> dict[str, Any]:
    py = discover_python(args.python)
    env = build_subprocess_env()
    cmd = [str(py), str(SCRIPTS_DIR / "classify_landscape_cad.py"), str(Path(args.dxf).resolve())]
    if args.output:
        cmd.extend(["--output", str(Path(args.output).resolve())])
    if args.mapping:
        cmd.extend(["--mapping", str(Path(args.mapping).resolve())])
    stdout, elapsed = _run_checked(cmd, env=env, step="classify_landscape_cad")
    data = _parse_last_json(stdout)
    if args.compact and isinstance(data, dict) and "classification" in data:
        cls = data.get("classification") or {}
        sc = cls.get("sports_courts") or {}
        elements = cls.get('landscape_elements') or {}
        return {
            "status": "ok",
            "elapsed_seconds": round(elapsed, 3),
            "drawing_type_candidates": data.get("drawing_type_candidates"),
            "entity_count": data.get("model_entity_count"),
            "annotation_categories_present": cls.get("annotation_categories_present", []),
            "sports_courts_count": sc.get("count", 0),
            "grass_mound_count": (cls.get("grass_mounds") or {}).get("count",0),
            "grass_mound_scan_status": (cls.get("grass_mounds") or {}).get("scan_status"),
            "landscape_element_footprints": elements.get('by_role'),
            "landscape_element_review_count": elements.get('review_count'),
            "landscape_element_scan_status": elements.get('scan_status'),
            "sports_court_types": sc.get("types", []),
            "sports_court_scan_status": sc.get("scan_status"),
            "schematic_courts": sc.get("schematic_count", 0),
            "court_unit_conflict": sc.get("unit_conflict"),
            "unit_review": sc.get("unit_review"),
            "mapped_tree_count": (data.get("mapped_tree_scope") or {}).get("count"),
            "layer_or_block_inferred": cls.get("layer_or_block_inferred", []),
            "needs_visual_review_count": len(cls.get("needs_visual_review") or []),
            "calibration_status": (data.get("source_geometry_calibration") or {}).get("status"),
            "performance": data.get("performance"),
        }
    data.setdefault("status", "ok")
    data["elapsed_seconds"] = round(elapsed, 3)
    return data


def cmd_prepare_cad(args: argparse.Namespace) -> dict[str, Any]:
    py = discover_python(args.python)
    env = build_subprocess_env()
    out_dir = Path(args.output).resolve()
    cmd = [
        str(py),
        str(SCRIPTS_DIR / "prepare_cad_plan.py"),
        str(Path(args.dxf).resolve()),
        str(Path(args.mapping).resolve()),
        str(out_dir),
    ]
    stdout, elapsed = _run_checked(cmd, env=env, step="prepare_cad_plan")
    plan_job_path = out_dir / "plan-job.json"
    inventory_path = out_dir / "inventory.json"
    summary: dict[str, Any] = {
        "status": "ok",
        "elapsed_seconds": round(elapsed, 3),
        "output_dir": str(out_dir),
        "plan_job": str(plan_job_path),
        "inventory": str(inventory_path) if inventory_path.is_file() else None,
    }
    if plan_job_path.is_file():
        job = json.loads(plan_job_path.read_text("utf-8"))
        summary.update({
            "size": job.get("size"),
            "dpi": job.get("dpi"),
            "objects_count": len(job.get("objects") or []),
            "trees_count": len(job.get("trees") or []),
            "grass_mound_count": len(job.get("grass_mounds") or []),
            "line_sources_count": len(job.get("line_sources") or []),
            "north_arrow": job.get("north_arrow"),
        })
    if stdout.strip():
        summary["stdout"] = stdout.strip()
    return summary


def cmd_replicate_plan(args: argparse.Namespace) -> dict[str, Any]:
    from replicate_plan import replicate
    return replicate(args.source, args.output, getattr(args, "target", None))


def cmd_inspect_psd(args: argparse.Namespace) -> dict[str, Any]:
    py = discover_python(args.python)
    env = build_subprocess_env()
    cmd = [
        str(py),
        str(SCRIPTS_DIR / "inspect_psd.py"),
        str(Path(args.source).resolve()),
        "--output",
        str(Path(args.output).resolve()),
        "--thumbnails",
        str(int(args.thumbnails)),
    ]
    if args.visual_reference:
        cmd.append("--visual-reference")
    stdout, elapsed = _run_checked(cmd, env=env, step="inspect_psd")
    data = _parse_last_json(stdout)
    data.setdefault("status", "ok")
    data["elapsed_seconds"] = round(elapsed, 3)
    return data


def cmd_estimate_cost(args: argparse.Namespace) -> dict[str, Any]:
    """Run the landscape cost/planting capacity solver from a JSON config."""
    if getattr(args, "config", None):
        payload = json.loads(Path(args.config).read_text("utf-8-sig"))
    else:
        payload = dict(getattr(args, "payload", {}) or {})
    result = estimate_from_json(payload)
    if getattr(args, "output", None):
        out = Path(args.output).resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        result = {"status": result.get("status", "ok"), "written": str(out), "summary": {
            "area_m2": result.get("area_m2"),
            "budget": result.get("budget"),
            "capacity": result.get("capacity"),
            "warnings": result.get("warnings", []),
        }}
    return result


def cmd_audit_project(args: argparse.Namespace) -> dict[str, Any]:
    """Audit a project-manifest JSON without modifying any source artifact."""
    from audit_project import audit_project

    result = audit_project(
        Path(args.config),
        output=Path(args.output) if args.output else None,
        allow_review=bool(args.allow_review),
    )
    # Keep the regular CLI contract: a blocked/review gate is reported as a
    # structured result and main() returns non-zero unless explicitly allowed.
    return result


def cmd_transfer_design(args: argparse.Namespace) -> dict[str, Any]:
    from landscape_transfer import transfer

    return transfer(args.brief, args.output, args.report)


def cmd_chamfer_plan(args: argparse.Namespace) -> dict[str, Any]:
    from modern_chamfer_plan import build_chamfer_masterplan

    return build_chamfer_masterplan(args.brief, args.output, args.report)


def cmd_layered_planting(args: argparse.Namespace) -> dict[str, Any]:
    """Generate multi-layer shrub linework with high/mid/low canopy and optional shrub balls."""
    import shrub_linework

    brief_path = Path(args.brief).resolve()
    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    brief = json.loads(brief_path.read_text("utf-8-sig"))
    shrub_balls_override = getattr(args, "shrub_balls", None)
    linework_overrides = shrub_linework.build_linework_overrides_from_args(args)
    report_arg = getattr(args, "report", None)
    sheet_arg = getattr(args, "render_sheet", None)
    if report_arg:
        report_path = Path(report_arg).resolve()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        shrub_linework.write_with_report(
            brief,
            output_path,
            report_path,
            brief_path.parent,
            shrub_balls_override=shrub_balls_override,
            shrub_linework_overrides=linework_overrides,
        )
        report_data = json.loads(report_path.read_text("utf-8"))
        payload = {
            "status": report_data.get("status", "ok") if isinstance(report_data, dict) else "ok",
            "dxf": str(output_path),
            "report": str(report_path),
            "include_shrub_balls": report_data.get("include_shrub_balls") if isinstance(report_data, dict) else None,
            "tier_summary": report_data.get("tier_summary") if isinstance(report_data, dict) else None,
            "shrub_linework_summary": report_data.get("shrub_linework_summary") if isinstance(report_data, dict) else None,
        }
    else:
        result = shrub_linework.write_project(
            brief,
            output_path,
            base_dir=brief_path.parent,
            shrub_balls_override=shrub_balls_override,
            shrub_linework_overrides=linework_overrides,
        )
        report_data = result
        payload = {"dxf": str(output_path), **result} if isinstance(result, dict) else {"status": "ok", "dxf": str(output_path), "groups": result}
    if isinstance(report_data, list):
        payload["outer_curve_summary"] = shrub_linework.outer_curve_summary(report_data)
        if payload["outer_curve_summary"]["review_count"]:
            payload["status"] = "review"
    elif "outer_curve_summary" in report_data:
        payload["outer_curve_summary"] = report_data["outer_curve_summary"]
    if sheet_arg:
        import render_layered_sheet

        sheet_path = Path(sheet_arg).resolve()
        sheet_path.parent.mkdir(parents=True, exist_ok=True)
        render_layered_sheet.render_overlay_sheet(
            output_path,
            sheet_path,
            report=report_data if isinstance(report_data, dict) else None,
            base_dxf=(brief_path.parent / brief["cad"]).resolve() if "cad" in brief else None,
            brief=brief,
            title=getattr(args, "sheet_title", None),
            subtitle=getattr(args, "sheet_subtitle", None),
        )
        payload["sheet"] = str(sheet_path)
    return payload


def get_canonical_tools() -> list[dict[str, Any]]:
    """Single source of truth for MCP, OpenAI (Chat/Responses/Strict), Anthropic and Gemini tool schemas."""
    return [
        {
            "name": "landscape_doctor",
            "description": "Check Python, Node.js, ag-psd, ICC color profile, shared cache and Adobe Photoshop COM availability; optionally pre-warm Photoshop.",
            "parameters": {
                "type": "object",
                "properties": {
                    "warm_ps": {"type": "boolean", "description": "Launch or attach Photoshop COM to avoid cold-start delay during rendering.", "default": False},
                    "no_ps": {"type": "boolean", "description": "Skip Photoshop COM check for fast environment-only preflight.", "default": False},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_list_styles",
            "description": "List 13 built-in landscape presets with preview image paths and the selection gallery. Preview paths are relative to the skill root.",
            "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "landscape_select_style",
            "description": "Match a landscape colored-plan style and generate an aesthetic recipe JSON with WCAG contrast checks, brand/forbidden color rules and multi-reference roles.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Style ID, Chinese name or natural-language brief."},
                    "image": {"type": "string", "description": "Optional reference image for matching a preset by tone and rendering style."},
                    "scale": {"type": "string", "description": "Optional print scale hint such as 1:200, 1:500 or 1:1000."},
                    "case": {"type": "string", "enum": ["one", "two", "three", "native"], "description": "Optional source column assertion. A different column requires a different preset."},
                    "color_strategy": {
                        "type": "string",
                        "enum": ["auto", "accent_driven", "theme_driven", "analogous_driven", "complementary_driven", "custom_constrained", "A", "B", "C", "D", "custom"],
                        "description": "Primary color strategy (canonical name or A/B/C/D/custom shorthand).",
                    },
                    "secondary_strategy": {
                        "type": "string",
                        "enum": ["accent_driven", "theme_driven", "analogous_driven", "complementary_driven", "A", "B", "C", "D"],
                        "description": "Optional secondary accent strategy.",
                    },
                    "text_density": {
                        "type": "string",
                        "enum": ["normal", "high", "low", "medium"],
                        "description": "Board text density tier (normal or high; low/medium map to normal).",
                    },
                    "brand_color": {"type": "array", "items": {"type": "string"}, "description": "Hard-locked brand colors in role=#HEX format."},
                    "forbid_color": {"type": "array", "items": {"type": "string"}, "description": "Forbidden hues or #HEX colors."},
                    "ref_image": {"type": "array", "items": {"type": "string"}, "description": "Reference roles in role=path format."},
                    "recipe_out": {"type": "string", "description": "Destination JSON path to save the style recipe."},
                    "compact": {"type": "boolean", "default": True, "description": "Return a concise summary instead of the full recipe payload."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_validate_preset",
            "description": "Validate a saved custom landscape style preset before passing the same file to landscape_render_board as style_recipe.",
            "parameters": {
                "type": "object",
                "required": ["file"],
                "properties": {
                    "file": {"type": "string", "description": "Path to the project-owned custom preset JSON."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_classify_cad",
            "description": "Classify landscape CAD/DXF annotations, layers and block cues to support intake preflight before registration.",
            "parameters": {
                "type": "object",
                "required": ["dxf"],
                "properties": {
                    "dxf": {"type": "string", "description": "Path to source DXF file."},
                    "output": {"type": "string", "description": "Optional JSON file path to save the full classification report."},
                    "mapping": {"type": "string", "description": "Optional explicit project mapping JSON for geometry calibration."},
                    "compact": {"type": "boolean", "default": True, "description": "Return a concise classification summary when output is omitted."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_prepare_cad",
            "description": "Register a reviewed landscape DXF with a project mapping JSON into a plan-job.json and inventory.json for Photoshop rendering.",
            "parameters": {
                "type": "object",
                "required": ["dxf", "mapping", "output"],
                "properties": {
                    "dxf": {"type": "string", "description": "Path to source DXF file."},
                    "mapping": {"type": "string", "description": "Path to reviewed project mapping JSON."},
                    "output": {"type": "string", "description": "Fresh directory to write plan-job.json and inventory.json."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_replicate_plan",
            "description": "Recognize a colored landscape plan. Split a flat image into editable Photoshop layers or retain the native PSD/PSB stack with indexed assets. Inspect review.png and recognition.json for visual candidates.",
            "parameters": {
                "type": "object",
                "required": ["source", "output"],
                "properties": {
                    "source": {"type": "string", "description": "One PNG, JPEG, WebP, PSD or PSB plan."},
                    "target": {"type": "string", "description": "Optional second colored plan. Apply the reference tones and texture to its matching regions, producing new pixel layers."},
                    "output": {"type": "string", "description": "New directory for the replica and recognition report."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_inspect_psd",
            "description": "Inventory a PSD/PSB and export reusable full-size layer assets with provenance. Set visual_reference for a composite-only style reference.",
            "parameters": {
                "type": "object",
                "required": ["source", "output"],
                "properties": {
                    "source": {"type": "string", "description": "Path to a PSD/PSB file or folder of PSD files."},
                    "output": {"type": "string", "description": "Output directory for inventory, preview and source asset index."},
                    "thumbnails": {"type": "integer", "minimum": 0, "maximum": 500, "default": 48, "description": "Maximum number of layer thumbnails to render per file."},
                    "visual_reference": {"type": "boolean", "default": False, "description": "Treat the file as a visual reference and skip exporting layer images."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_render_board",
            "description": "Render an editable A3 300ppi layered Photoshop PSD colored plan from registered CAD geometry and DXF, with automatic environment resolution, caching, AI preview JPEG and verification.",
            "parameters": {
                "type": "object",
                "required": ["source_job", "dxf", "brief", "work", "delivery"],
                "properties": {
                    "source_job": {"type": "string", "description": "Path to registered plan-job.json."},
                    "dxf": {"type": "string", "description": "Path to source DXF file."},
                    "brief": {"type": "string", "description": "Path to project board brief JSON (e.g. references/xincheng-print.json)."},
                    "work": {"type": "string", "description": "Fresh working directory for staging and audit files."},
                    "delivery": {"type": "string", "description": "Fresh output directory for final PSD, PNG and AI preview JPG."},
                    "style": {"type": "string", "description": "Optional style ID or name (e.g. watercolor-depth, cloudwater-park, luminous-nightscape)."},
                    "style_recipe": {"type": "string", "description": "A generated style recipe or custom preset JSON. Supply either style or style_recipe."},
                    "planting_design": {"type": "string", "description": "Optional planting proposal JSON overriding brief.planting_design."},
                    "profile": {"type": "string", "enum": ["fast", "balanced", "strict"], "default": "balanced", "description": "Speed/audit tier: fast (~8-14s), balanced (~14-22s), strict (~24-36s full commercial proofs)."},
                    "verify_level": {"type": "string", "enum": ["fast", "balanced", "strict"], "description": "Optional readback audit depth overriding the speed profile default."},
                    "cad_cache": {"type": "string", "description": "Optional shared cache directory (auto-created by default)."},
                    "workers": {"type": "integer", "minimum": 1, "maximum": 16, "description": "Worker threads for parallel asset preparation."},
                    "min_coverage_ratio": {"type": "number", "minimum": 0, "maximum": 1, "description": "Fail if explicit CAD fill coverage falls below this threshold."},
                    "strict_aesthetic": {"type": "boolean", "default": False, "description": "Fail if aesthetic scorecard reports hard fails or score below pass threshold."},
                    "benchmark": {"type": "boolean", "default": False, "description": "Record detailed preparation stage timing breakdown."},
                    "no_ai_preview": {"type": "boolean", "default": False, "description": "Skip generating the lightweight *-ai-preview.jpg visual review image."},
                    "preview_max_width": {"type": "integer", "minimum": 320, "maximum": 4096, "default": 1600, "description": "Max width in pixels for the generated *-ai-preview.jpg."},
                    "lock_timeout": {"type": "integer", "minimum": 10, "maximum": 3600, "default": 300, "description": "Photoshop writer mutex timeout in seconds."},
                    "icc": {"type": "string", "description": "Optional explicit sRGB ICC profile path."},
                    "full": {"type": "boolean", "default": False, "description": "Include full nested production.json payload in the response."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_render_batch",
            "description": "Pipelined batch rendering of multiple styles in Photoshop: overlaps Python/Node staging and readback verification with serial Photoshop COM execution for high throughput.",
            "parameters": {
                "type": "object",
                "required": ["source_job", "dxf", "brief", "work_root", "delivery_root", "styles"],
                "properties": {
                    "source_job": {"type": "string"},
                    "dxf": {"type": "string"},
                    "brief": {"type": "string"},
                    "work_root": {"type": "string"},
                    "delivery_root": {"type": "string"},
                    "styles": {"type": "string", "description": "Comma-separated style IDs (e.g. watercolor-depth,luminous-nightscape,cloudwater-park)."},
                    "planting_design": {"type": "string", "description": "Optional planting proposal JSON overriding brief.planting_design."},
                    "profile": {"type": "string", "enum": ["fast", "balanced", "strict"], "default": "fast"},
                    "verify_level": {"type": "string", "enum": ["fast", "balanced", "strict"], "description": "Optional readback audit depth override."},
                    "cad_cache": {"type": "string"},
                    "workers": {"type": "integer", "minimum": 1, "maximum": 16, "description": "Total worker budget shared across concurrent pipeline lanes."},
                    "pipeline_concurrency": {"type": "integer", "minimum": 1, "maximum": 4, "default": 2},
                    "min_coverage_ratio": {"type": "number", "minimum": 0, "maximum": 1},
                    "strict_aesthetic": {"type": "boolean", "default": False},
                    "no_ai_preview": {"type": "boolean", "default": False},
                    "preview_max_width": {"type": "integer", "minimum": 320, "maximum": 4096, "default": 1600},
                    "lock_timeout": {"type": "integer", "minimum": 10, "maximum": 3600, "default": 300},
                    "icc": {"type": "string"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_verify_board",
            "description": "Independently read back and audit a generated Photoshop PSD against source DXF geometry, tree pixels, print resolution and aesthetic scorecard.",
            "parameters": {
                "type": "object",
                "required": ["work", "dxf"],
                "properties": {
                    "work": {"type": "string", "description": "Working directory containing print-job.json and registration.json."},
                    "dxf": {"type": "string", "description": "Source DXF path."},
                    "verify_level": {"type": "string", "enum": ["fast", "balanced", "strict"], "default": "balanced"},
                    "cad_cache": {"type": "string"},
                    "report": {"type": "string", "description": "Optional destination path for the audit JSON report."},
                    "min_coverage_ratio": {"type": "number", "minimum": 0, "maximum": 1},
                    "strict_aesthetic": {"type": "boolean", "default": False},
                    "compact": {"type": "boolean", "default": True, "description": "Return concise audit metrics instead of the full report JSON."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_patch_board",
            "description": "Apply localized non-destructive board edits (cutout, patch-region, replace-region, retype-box) via structured fields or legacy patch_args without re-rendering the entire PSD.",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {"type": "string", "enum": ["cutout", "patch-region", "replace-region", "retype-box"], "description": "Structured patch operation."},
                    "input": {"type": "string", "description": "Source image path for cutout."},
                    "output": {"type": "string", "description": "Destination PNG path for cutout, patch-region, replace-region, or retype-box."},
                    "base": {"type": "string", "description": "Source board PNG for patch-region, replace-region, or retype-box."},
                    "replacement": {"type": "string", "description": "Replacement image PNG for replace-region."},
                    "box": {"type": "array", "items": {"type": "integer"}, "description": "Target bounding box [X0, Y0, X1, Y1] in pixels."},
                    "fields": {"type": "string", "description": "Comma-separated Label:Value pairs for retype-box."},
                    "grid": {"type": "string", "description": "Optional grid layout such as 2x2 for retype-box."},
                    "mode": {"type": "string", "enum": ["auto", "warm", "sat", "dist"], "description": "Background removal mode for cutout."},
                    "lo": {"type": "number", "description": "Lower alpha ramp threshold for cutout."},
                    "hi": {"type": "number", "description": "Upper alpha ramp threshold for cutout."},
                    "denoise": {"type": "boolean", "description": "Enable edge speckle cleanup for cutout."},
                    "fit": {"type": "string", "enum": ["contain", "fill"], "description": "Placement fit mode for replace-region."},
                    "height": {"type": "integer", "description": "Optional target object height in pixels for replace-region."},
                    "ref_box": {"type": "array", "items": {"type": "integer"}, "description": "Optional reference box [X0, Y0, X1, Y1] for replace-region scale matching."},
                    "shadow": {"type": "boolean", "description": "Add soft contact shadow in replace-region."},
                    "feather": {"type": "integer", "description": "Feather width in pixels for patch-region or replace-region."},
                    "strip": {"type": "integer", "description": "Sampling strip width in pixels for patch-region or replace-region."},
                    "warm_tol": {"type": "number", "description": "Background warmth tolerance for patch-region."},
                    "label_size": {"type": "integer", "description": "Label font size for retype-box."},
                    "value_size": {"type": "integer", "description": "Value font size for retype-box."},
                    "label_color": {"type": "string", "description": "Label #HEX color for retype-box."},
                    "value_color": {"type": "string", "description": "Value #HEX color for retype-box."},
                    "no_auto_contrast": {"type": "boolean", "description": "Disable WCAG auto-contrast rescue for retype-box."},
                    "font": {"type": "string", "description": "Regular font file path for retype-box."},
                    "font_bold": {"type": "string", "description": "Bold font file path for retype-box."},
                    "patch_args": {"type": "array", "items": {"type": "string"}, "description": "Legacy raw CLI arguments passed directly to scripts/board_patch.py."},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "landscape_chamfer_plan",
            "description": "Compile and verify a modern straight-line + chamfer/fillet landscape masterplan DXF from a structured brief JSON with four-tier corner hierarchy, concentric vehicle fillets, equal-width chamfer ribbons, hollowed copings, paving seams, step treads and readback audit.",
            "parameters": {
                "type": "object",
                "required": ["brief", "output", "report"],
                "properties": {
                    "brief": {"type": "string", "description": "Path to the modern chamfer masterplan brief JSON."},
                    "output": {"type": "string", "description": "New destination DXF path (will not overwrite an existing file)."},
                    "report": {"type": "string", "description": "New destination JSON audit report path."},
                },
                "additionalProperties": False,
            },
        },
    ]


def _canonical_tool_map() -> dict[str, dict[str, Any]]:
    return {tool["name"]: tool for tool in get_canonical_tools()}


def _check_json_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def validate_tool_arguments(tool_name: str, arguments: Any) -> dict[str, Any]:
    """Validate and lightly normalize arguments against the canonical JSON Schema."""
    tool_map = _canonical_tool_map()
    if tool_name not in tool_map:
        raise KeyError(f"Unknown tool: {tool_name}")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ValueError(f"Tool '{tool_name}' arguments must be a JSON object.")
    schema = tool_map[tool_name]["parameters"]
    props = schema.get("properties") or {}
    required = schema.get("required") or []

    # Drop explicit nulls emitted by OpenAI strict-mode callers for optional fields.
    normalized: dict[str, Any] = {}
    for key, val in arguments.items():
        if val is None and key not in required:
            continue
        normalized[key] = val

    # Accept a JSON array of style IDs for landscape_render_batch.styles and join cleanly.
    if tool_name == "landscape_render_batch" and isinstance(normalized.get("styles"), list):
        normalized["styles"] = ",".join(str(item).strip() for item in normalized["styles"] if str(item).strip())
    if tool_name == "landscape_select_style" and isinstance(normalized.get("scale"), (int, float)) and not isinstance(normalized.get("scale"), bool):
        normalized["scale"] = str(normalized["scale"])

    if schema.get("additionalProperties") is False:
        unknown = sorted(set(normalized) - set(props))
        if unknown:
            raise ValueError(f"Unknown parameter(s) for '{tool_name}': {', '.join(unknown)}")
    missing = [key for key in required if key not in normalized or normalized[key] in (None, "")]
    if missing:
        raise ValueError(f"Missing required parameter(s) for '{tool_name}': {', '.join(missing)}")
    for key, val in normalized.items():
        spec = props.get(key)
        if not spec:
            continue
        expected_type = spec.get("type")
        if expected_type and not _check_json_type(val, expected_type):
            raise ValueError(f"Parameter '{key}' for '{tool_name}' must be {expected_type}, got {type(val).__name__}.")
        if "enum" in spec and val not in spec["enum"]:
            raise ValueError(f"Parameter '{key}' for '{tool_name}' must be one of {spec['enum']}, got {val!r}.")
        if expected_type == "array" and isinstance(spec.get("items"), dict):
            item_type = spec["items"].get("type")
            if item_type:
                for idx, item in enumerate(val):
                    if not _check_json_type(item, item_type):
                        raise ValueError(f"Parameter '{key}[{idx}]' for '{tool_name}' must be {item_type}.")
        if expected_type in ("integer", "number"):
            if "minimum" in spec and val < spec["minimum"]:
                raise ValueError(f"Parameter '{key}' for '{tool_name}' must be >= {spec['minimum']}.")
            if "maximum" in spec and val > spec["maximum"]:
                raise ValueError(f"Parameter '{key}' for '{tool_name}' must be <= {spec['maximum']}.")
    return normalized


def _sanitize_gemini_schema(node: Any) -> Any:
    """Strip JSON Schema fields rejected by strict Gemini functionDeclarations validators."""
    if isinstance(node, list):
        return [_sanitize_gemini_schema(v) for v in node]
    if not isinstance(node, dict):
        return node
    cleaned: dict[str, Any] = {}
    for k, v in node.items():
        if k in ("additionalProperties", "default"):
            continue
        cleaned[k] = _sanitize_gemini_schema(v)
    return cleaned


def _to_gemini_function_declaration(tool: dict[str, Any]) -> dict[str, Any]:
    decl: dict[str, Any] = {
        "name": tool["name"],
        "description": tool["description"],
    }
    sanitized = _sanitize_gemini_schema(tool["parameters"])
    if isinstance(sanitized, dict) and sanitized.get("properties"):
        decl["parameters"] = sanitized
    return decl


def _to_openai_strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Convert a canonical tool object schema into OpenAI strict=true JSON Schema."""
    props = schema.get("properties") or {}
    req_set = set(schema.get("required") or [])
    strict_props: dict[str, Any] = {}
    for name, spec in props.items():
        is_req = name in req_set
        cleaned = {k: v for k, v in spec.items() if k not in ("default", "minimum", "maximum")}
        if is_req:
            strict_props[name] = cleaned
        elif "enum" in cleaned:
            desc = cleaned.get("description")
            base = {k: v for k, v in cleaned.items() if k != "description"}
            prop_node: dict[str, Any] = {"anyOf": [base, {"type": "null"}]}
            if desc:
                prop_node["description"] = desc
            strict_props[name] = prop_node
        else:
            t = cleaned.get("type", "string")
            cleaned["type"] = [t, "null"] if isinstance(t, str) else list(dict.fromkeys([*t, "null"]))
            strict_props[name] = cleaned
    return {
        "type": "object",
        "properties": strict_props,
        "required": list(props.keys()),
        "additionalProperties": False,
    }


def export_schemas(fmt: str = "all") -> dict[str, Any]:
    canonical = get_canonical_tools()
    mcp_tools = [
        {"name": t["name"], "description": t["description"], "inputSchema": t["parameters"]}
        for t in canonical
    ]
    openai_tools = [
        {"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}}
        for t in canonical
    ]
    openai_responses_tools = [
        {"type": "function", "name": t["name"], "description": t["description"], "parameters": t["parameters"]}
        for t in canonical
    ]
    openai_strict_tools = [
        {
            "type": "function",
            "name": t["name"],
            "description": t["description"],
            "strict": True,
            "parameters": _to_openai_strict_schema(t["parameters"]),
        }
        for t in canonical
    ]
    anthropic_tools = [
        {"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
        for t in canonical
    ]
    gemini_tools = [
        {
            "functionDeclarations": [
                _to_gemini_function_declaration(t)
                for t in canonical
            ]
        }
    ]
    bundle = {
        "schema_version": "1.2.0",
        "skill": "landscape-cad-psd",
        "mcp": mcp_tools,
        "openai": openai_tools,
        "openai_responses": openai_responses_tools,
        "openai_strict": openai_strict_tools,
        "anthropic": anthropic_tools,
        "gemini": gemini_tools,
    }
    if fmt == "all":
        return bundle
    return {fmt: bundle[fmt]}


def cmd_schema(args: argparse.Namespace) -> dict[str, Any]:
    data = export_schemas(args.format)
    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return {"status": "ok", "written": str(out_path), "format": args.format}
    return data


def _dispatch_tool_call(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Direct in-process dispatcher shared by --input-json and MCP server."""
    # Cost estimation is a stable SDK/CLI extension; keep the legacy 10-tool
    # vendor schema unchanged so existing adapter manifests remain compatible.
    if tool_name == "landscape_estimate_cost":
        return estimate_from_json(arguments or {})
    if tool_name == "landscape_transfer_design":
        return cmd_transfer_design(argparse.Namespace(**arguments))
    if tool_name == "landscape_layered_planting":
        args_map = arguments or {}
        return cmd_layered_planting(
            argparse.Namespace(
                brief=args_map["brief"],
                output=args_map["output"],
                report=args_map.get("report"),
                shrub_balls=args_map.get("include_shrub_balls"),
                shrub_layers=args_map.get("shrub_layers"),
                shrub_widths=args_map.get("shrub_widths") or args_map.get("widths_m"),
                band_scale=args_map.get("band_scale"),
                group_layers=args_map.get("group_layers"),
                group_widths=args_map.get("group_widths"),
                group_overrides=args_map.get("group_overrides"),
                auto_dividers=args_map.get("auto_dividers"),
                divider_mode=args_map.get("divider_mode"),
                divider_spacing=args_map.get("divider_spacing_m") or args_map.get("divider_spacing"),
                divider_sagitta_ratio=args_map.get("divider_sagitta_ratio"),
                outer_radius=args_map.get("outer_radius_m", args_map.get("outer_radius")),
                outer_style=args_map.get("outer_style"),
                outer_scene=args_map.get("outer_scene"),
                outer_end_style=args_map.get("outer_end_style"),
                outer_curb_join=args_map.get("outer_curb_join"),
                min_component_area=args_map.get("min_component_area_m2") or args_map.get("min_component_area"),
                min_component_width=args_map.get("min_component_width_m") or args_map.get("min_component_width"),
                render_sheet=args_map.get("render_sheet"),
                sheet_title=args_map.get("sheet_title"),
                sheet_subtitle=args_map.get("sheet_subtitle"),
            )
        )
    arguments = validate_tool_arguments(tool_name, arguments)
    if tool_name == "landscape_doctor":
        return cmd_doctor(argparse.Namespace(warm_ps=bool(arguments.get("warm_ps", False)), no_ps=bool(arguments.get("no_ps", False))))
    if tool_name == "landscape_list_styles":
        return cmd_styles(argparse.Namespace())
    if tool_name == "landscape_validate_preset":
        return cmd_validate_preset(argparse.Namespace(file=arguments["file"]))
    if tool_name == "landscape_select_style":
        return cmd_select_style(
            argparse.Namespace(
                query=arguments.get("query"),
                image=arguments.get("image"),
                scale=arguments.get("scale"),
                case=arguments.get("case"),
                color_strategy=arguments.get("color_strategy"),
                secondary_strategy=arguments.get("secondary_strategy"),
                text_density=arguments.get("text_density"),
                brand_color=arguments.get("brand_color"),
                forbid_color=arguments.get("forbid_color"),
                ref_image=arguments.get("ref_image"),
                recipe_out=arguments.get("recipe_out"),
                python=None,
                compact=bool(arguments.get("compact", True)),
            )
        )
    if tool_name == "landscape_classify_cad":
        return cmd_classify_cad(
            argparse.Namespace(
                dxf=arguments["dxf"],
                output=arguments.get("output"),
                mapping=arguments.get("mapping"),
                python=None,
                compact=bool(arguments.get("compact", True)),
            )
        )
    if tool_name == "landscape_prepare_cad":
        return cmd_prepare_cad(
            argparse.Namespace(
                dxf=arguments["dxf"],
                mapping=arguments["mapping"],
                output=arguments["output"],
                python=None,
            )
        )
    if tool_name == "landscape_replicate_plan":
        return cmd_replicate_plan(argparse.Namespace(**arguments))
    if tool_name == "landscape_inspect_psd":
        return cmd_inspect_psd(
            argparse.Namespace(
                source=arguments["source"],
                output=arguments["output"],
                thumbnails=int(arguments.get("thumbnails", 48)),
                visual_reference=bool(arguments.get("visual_reference", False)),
                python=None,
            )
        )
    if tool_name == "landscape_render_board":
        params = dict(arguments)
        params.setdefault("profile", "balanced")
        params.setdefault("full", False)
        return _execute_render_single(params)
    if tool_name == "landscape_render_batch":
        return cmd_render_batch(
            argparse.Namespace(
                source_job=arguments["source_job"],
                dxf=arguments["dxf"],
                brief=arguments["brief"],
                work_root=arguments["work_root"],
                delivery_root=arguments["delivery_root"],
                styles=arguments["styles"],
                planting_design=arguments.get("planting_design", ""),
                profile=arguments.get("profile", "fast"),
                verify_level=arguments.get("verify_level"),
                cad_cache=arguments.get("cad_cache"),
                workers=arguments.get("workers"),
                pipeline_concurrency=int(arguments.get("pipeline_concurrency", 2)),
                min_coverage_ratio=float(arguments.get("min_coverage_ratio", 0.0)),
                strict_aesthetic=bool(arguments.get("strict_aesthetic", False)),
                no_ai_preview=bool(arguments.get("no_ai_preview", False)),
                preview_max_width=int(arguments.get("preview_max_width", 1600)),
                lock_timeout=int(arguments.get("lock_timeout", 300)),
                python=None,
                icc=arguments.get("icc"),
            )
        )
    if tool_name == "landscape_verify_board":
        return cmd_verify(
            argparse.Namespace(
                work=arguments["work"],
                dxf=arguments["dxf"],
                verify_level=arguments.get("verify_level", "balanced"),
                cad_cache=arguments.get("cad_cache"),
                report=arguments.get("report"),
                min_coverage_ratio=float(arguments.get("min_coverage_ratio", 0.0)),
                strict_aesthetic=bool(arguments.get("strict_aesthetic", False)),
                python=None,
                compact=bool(arguments.get("compact", True)),
            )
        )
    if tool_name == "landscape_patch_board":
        return cmd_patch(argparse.Namespace(patch_args=_build_patch_argv(arguments), python=None))
    if tool_name == "landscape_chamfer_plan":
        return cmd_chamfer_plan(
            argparse.Namespace(
                brief=arguments["brief"],
                output=arguments["output"],
                report=arguments["report"],
            )
        )
    raise KeyError(f"Unknown tool: {tool_name}")


def call_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Public in-process SDK entrypoint for Python agent frameworks (LangGraph, AutoGen, ADK, Agents SDK)."""
    return _dispatch_tool_call(tool_name, arguments or {})


def list_tools(fmt: str = "mcp") -> Any:
    """Return tool definitions in mcp, openai, openai_responses, openai_strict, anthropic, gemini or all format."""
    return export_schemas(fmt)


def cmd_stone(args):
    from stone_materials import lookup
    return lookup(args.query)


def cmd_validate_preset(args):
    from custom_style_preset import validate_custom_preset

    path = Path(args.file).resolve()
    preset = validate_custom_preset(json.loads(path.read_text("utf-8-sig")))
    return {"status": "ok", "file": str(path), "preset": preset}


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="Emit JSON output (always enabled for structured callers).")

    p = argparse.ArgumentParser(description="Universal multi-model CLI for landscape-cad-psd.", parents=[common])
    p.add_argument("--input-json", help="Path to JSON file (or '-' for stdin) containing {tool, arguments}.")
    sub = p.add_subparsers(dest="command")

    stone = sub.add_parser('stone', help='Search reviewed CC0 paving maps in the native material catalog.', parents=[common])
    stone.add_argument('--query', required=True, help='场地、石种、拼法或 MAT 编号')
    stone.set_defaults(func=cmd_stone)

    d = sub.add_parser("doctor", help="Check runtime dependencies and Photoshop availability.", parents=[common])
    d.add_argument("--warm-ps", action="store_true")
    d.add_argument("--no-ps", action="store_true")
    d.set_defaults(func=cmd_doctor)

    st = sub.add_parser("styles", help="List available styles, strategies and speed profiles.", parents=[common])
    st.set_defaults(func=cmd_styles)

    preset = sub.add_parser("validate-preset", help="Validate a user-defined style preset JSON.", parents=[common])
    preset.add_argument("file")
    preset.set_defaults(func=cmd_validate_preset)

    sel = sub.add_parser("select-style", help="Match a style and generate an aesthetic recipe.", parents=[common])
    sel.add_argument("query", nargs="?")
    sel.add_argument("--image")
    sel.add_argument("--scale")
    sel.add_argument("--case", choices=("one", "two", "three", "native"))
    sel.add_argument("--color-strategy")
    sel.add_argument("--secondary-strategy")
    sel.add_argument("--text-density")
    sel.add_argument("--brand-color", action="append")
    sel.add_argument("--forbid-color", action="append")
    sel.add_argument("--ref-image", action="append")
    sel.add_argument("--recipe-out")
    sel.add_argument("--python")
    sel.add_argument("--compact", action="store_true", default=True)
    sel.add_argument("--full", dest="compact", action="store_false")
    sel.set_defaults(func=cmd_select_style)

    cc = sub.add_parser("classify-cad", help="Classify landscape DXF annotations, layers and blocks.", parents=[common])
    cc.add_argument("--dxf", required=True)
    cc.add_argument("--output")
    cc.add_argument("--mapping")
    cc.add_argument("--python")
    cc.add_argument("--compact", action="store_true", default=True)
    cc.add_argument("--full", dest="compact", action="store_false")
    cc.set_defaults(func=cmd_classify_cad)

    pc = sub.add_parser("prepare-cad", help="Register a reviewed landscape DXF into plan-job.json.", parents=[common])
    pc.add_argument("--dxf", required=True)
    pc.add_argument("--mapping", required=True)
    pc.add_argument("--output", required=True)
    pc.add_argument("--python")
    pc.set_defaults(func=cmd_prepare_cad)

    rp = sub.add_parser("replicate-plan", help="Recognize and reproduce a colored plan as editable Photoshop layers.", parents=[common])
    rp.add_argument("--source", required=True)
    rp.add_argument("--target", help="Apply reference tones and textures to this second colored plan.")
    rp.add_argument("--output", required=True)
    rp.set_defaults(func=cmd_replicate_plan)

    ip = sub.add_parser("inspect-psd", help="Inventory a PSD/PSB file or folder without modifying it.", parents=[common])
    ip.add_argument("--source", required=True)
    ip.add_argument("--output", required=True)
    ip.add_argument("--thumbnails", type=int, default=48)
    ip.add_argument("--visual-reference", action="store_true")
    ip.add_argument("--python")
    ip.set_defaults(func=cmd_inspect_psd)

    ec = sub.add_parser("estimate-cost", help="Estimate landscape cost, planting capacity and species allocation from JSON.", parents=[common])
    ec.add_argument("--config", required=True, help="JSON config containing the landscape cost estimate inputs.")
    ec.add_argument("--output", help="Optional destination JSON for the full estimate report.")
    ec.set_defaults(func=cmd_estimate_cost)

    ap = sub.add_parser(
        "audit-project",
        help="Audit a project manifest across CAD, planting, budget and PSD delivery gates.",
        parents=[common],
    )
    ap.add_argument("config", help="Project manifest JSON (see templates/project-manifest.json).")
    ap.add_argument("--output", help="Optional destination JSON for the audit report.")
    ap.add_argument(
        "--allow-review",
        action="store_true",
        help="Allow a review-only concept package; it remains unsigned and never passes commercial sign-off.",
    )
    ap.set_defaults(func=cmd_audit_project)

    adaptation = sub.add_parser("transfer-design", help="Fit reviewed CAD or visual modules to a target DXF.", parents=[common])
    adaptation.add_argument("--brief", required=True)
    adaptation.add_argument("--output", required=True)
    adaptation.add_argument("--report", required=True)
    adaptation.set_defaults(func=cmd_transfer_design)

    chamfer = sub.add_parser(
        "chamfer-plan",
        help="Compile and verify a straight-line + chamfer/fillet modern landscape masterplan DXF.",
        parents=[common],
    )
    chamfer.add_argument("--brief", required=True, help="Masterplan brief JSON path.")
    chamfer.add_argument("--output", required=True, help="New destination DXF path.")
    chamfer.add_argument("--report", required=True, help="New destination audit report JSON path.")
    chamfer.set_defaults(func=cmd_chamfer_plan)

    lp = sub.add_parser(
        "layered-planting",
        help="Draw multi-layer shrub linework with high/mid/low trees and optional shrub balls.",
        parents=[common],
    )
    lp.add_argument("--brief", required=True, help="Planting brief JSON (groups+canopy, residential, or sites).")
    lp.add_argument("--output", required=True, help="Destination DXF path.")
    lp.add_argument("--report", help="Optional destination JSON report path.")
    lp.add_argument(
        "--shrub-balls",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Explicitly enable (--shrub-balls) or disable (--no-shrub-balls) trimmed shrub balls.",
    )
    lp.add_argument(
        "--shrub-layers",
        default=None,
        help="Freely adjust total shrub layers including core (e.g. 1, 2, 3, 4, or auto).",
    )
    lp.add_argument(
        "--shrub-widths",
        default=None,
        help="Freely specify comma-separated outer-to-inner band widths in metres (e.g. 1.25,0.95,0.85).",
    )
    lp.add_argument(
        "--band-scale",
        type=float,
        default=None,
        help="Scale all shrub band widths proportionally (>0, e.g. 0.85 or 1.15).",
    )
    lp.add_argument(
        "--group-layers",
        default=None,
        help="Per-group layer overrides (e.g. G1=4,G2=3,G3=2 or G1=auto).",
    )
    lp.add_argument(
        "--group-widths",
        default=None,
        help="Per-group band widths in metres (e.g. G1=1.10/0.95/0.80;G2=1.30/1.00;G3=1.05).",
    )
    lp.add_argument(
        "--auto-dividers",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable (--auto-dividers) or disable (--no-auto-dividers) automatic staggered short-arc species dividers.",
    )
    lp.add_argument(
        "--divider-mode",
        choices=("manual", "auto", "hybrid"),
        default=None,
        help="Species divider arc mode: manual, auto, or hybrid.",
    )
    lp.add_argument(
        "--divider-spacing",
        type=float,
        default=None,
        help="Target arc spacing in metres for automatic staggered species dividers.",
    )
    lp.add_argument(
        "--divider-sagitta-ratio",
        type=float,
        default=None,
        help="Sagitta-to-band-width ratio for automatic divider arcs (0 < r < 0.48, default 0.13).",
    )
    lp.add_argument("--outer-radius", type=float, default=None, help="Free-edge outer corner rounding radius in metres.")
    lp.add_argument("--outer-style", help="Groundcover style: auto, park, major_road, large_lawn, natural, building_edge, garden_path, key_node, residential, formal_linear, formal_block, preserve.")
    lp.add_argument("--outer-end-style", help="Landing: auto, return, tangent or preserve.")
    lp.add_argument("--outer-curb-join", help="Curb junction: auto, crisp or smooth.")
    lp.add_argument("--min-component-area", type=float, default=None, help="Minimum surviving offset island area (m2).")
    lp.add_argument("--min-component-width", type=float, default=None, help="Minimum surviving offset island diameter (m).")
    lp.add_argument(
        "--render-sheet",
        default=None,
        help="Optional PNG path to render the classic 2-panel layered shrub & high/mid/low canopy sheet directly from DXF.",
    )
    lp.add_argument("--sheet-title", default=None, help="Optional title override for --render-sheet.")
    lp.add_argument("--sheet-subtitle", default=None, help="Optional subtitle override for --render-sheet.")
    lp.set_defaults(func=cmd_layered_planting)

    r = sub.add_parser("render", help="Render an A3 layered PSD colored plan through Photoshop.", parents=[common])
    r.add_argument("--source-job", required=True)
    r.add_argument("--dxf", required=True)
    r.add_argument("--brief", required=True)
    r.add_argument("--work", required=True)
    r.add_argument("--delivery", required=True)
    r.add_argument("--style", default="")
    r.add_argument("--style-recipe", default="")
    r.add_argument("--track-style", default="", help="Greenway track color override (auto, blue_track, purple_track, red_track, gray_track, dual_lane_track, off)")
    r.add_argument("--court-palettes", default="", help="Sports court palette override (auto, off, sport=preset, or JSON)")
    r.add_argument("--planting-design", default="")
    r.add_argument("--cad-cache", default="")
    r.add_argument("--profile", choices=tuple(SPEED_PROFILES), default="balanced")
    r.add_argument("--verify-level", choices=("fast", "balanced", "strict"), default=None)
    r.add_argument("--workers", type=int, default=None)
    r.add_argument("--min-coverage-ratio", type=float, default=0.0)
    r.add_argument("--strict-aesthetic", action="store_true")
    r.add_argument("--benchmark", action="store_true")
    r.add_argument("--no-ai-preview", action="store_true")
    r.add_argument("--preview-max-width", type=int, default=1600)
    r.add_argument("--lock-timeout", type=int, default=300)
    r.add_argument("--python")
    r.add_argument("--icc")
    r.add_argument("--compact", action="store_true", default=True)
    r.add_argument("--full", dest="compact", action="store_false")
    r.set_defaults(func=cmd_render)

    rb = sub.add_parser("render-batch", help="Pipelined multi-style render through Photoshop.", parents=[common])
    rb.add_argument("--source-job", required=True)
    rb.add_argument("--dxf", required=True)
    rb.add_argument("--brief", required=True)
    rb.add_argument("--work-root", required=True)
    rb.add_argument("--delivery-root", required=True)
    rb.add_argument("--styles", required=True, help="Comma-separated style IDs")
    rb.add_argument("--track-style", default="", help="Optional greenway track override applied across batch")
    rb.add_argument("--court-palettes", default="", help="Optional sports court palette override applied across batch")
    rb.add_argument("--planting-design", default="")
    rb.add_argument("--cad-cache", default="")
    rb.add_argument("--profile", choices=tuple(SPEED_PROFILES), default="fast")
    rb.add_argument("--verify-level", choices=("fast", "balanced", "strict"), default=None)
    rb.add_argument("--workers", type=int, default=None)
    rb.add_argument("--pipeline-concurrency", type=int, default=2)
    rb.add_argument("--min-coverage-ratio", type=float, default=0.0)
    rb.add_argument("--strict-aesthetic", action="store_true")
    rb.add_argument("--no-ai-preview", action="store_true")
    rb.add_argument("--preview-max-width", type=int, default=1600)
    rb.add_argument("--lock-timeout", type=int, default=300)
    rb.add_argument("--python")
    rb.add_argument("--icc")
    rb.set_defaults(func=cmd_render_batch)

    v = sub.add_parser("verify", help="Verify an existing Photoshop PSD against source DXF.", parents=[common])
    v.add_argument("--work", required=True)
    v.add_argument("--dxf", required=True)
    v.add_argument("--report")
    v.add_argument("--verify-level", choices=("fast", "balanced", "strict"), default="balanced")
    v.add_argument("--cad-cache", default="")
    v.add_argument("--min-coverage-ratio", type=float, default=0.0)
    v.add_argument("--strict-aesthetic", action="store_true")
    v.add_argument("--python")
    v.add_argument("--compact", action="store_true", default=True)
    v.add_argument("--full", dest="compact", action="store_false")
    v.set_defaults(func=cmd_verify)

    pt = sub.add_parser("patch", help="Run localized non-destructive board_patch.py edits.", parents=[common])
    pt.add_argument("--python")
    pt.add_argument("patch_args", nargs=argparse.REMAINDER)
    pt.set_defaults(func=cmd_patch)

    sc = sub.add_parser("schema", help="Export OpenAI (Chat/Responses/Strict), Anthropic, Gemini and MCP tool schemas.", parents=[common])
    sc.add_argument("--format", choices=("all", "mcp", "openai", "openai_responses", "openai_strict", "anthropic", "gemini"), default="all")
    sc.add_argument("--out")
    sc.set_defaults(func=cmd_schema)
    return p


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.input_json:
            if args.input_json == "-":
                raw = sys.stdin.buffer.read().decode("utf-8-sig")
            else:
                raw = Path(args.input_json).read_text("utf-8-sig")
            payload = json.loads(raw)
            result = _dispatch_tool_call(payload["tool"], payload.get("arguments") or {})
        elif getattr(args, "func", None) is not None:
            result = args.func(args)
        else:
            parser.print_help()
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result.get("status") == "partial_error":
            return 1
        if result.get("status") in {"blocked", "review"} and result.get("exit_code", 0):
            return 1
        return 0
    except Exception as exc:
        err = {
            "status": "error",
            "error": str(exc),
            "hint": "Run 'landscape_cli.py doctor --json' to verify Python, Node, ag-psd and Photoshop readiness.",
        }
        print(json.dumps(err, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

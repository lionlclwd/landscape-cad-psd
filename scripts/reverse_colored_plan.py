"""Compile reviewed image-space landscape geometry into an auditable DXF."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import ezdxf
import numpy as np
from PIL import Image, ImageDraw
from shapely import STRtree
from shapely.geometry import LineString, Polygon
from shapely.ops import polygonize, unary_union

from _io_utils import configure_utf8_stdio
from plan_recognition import (
    PHASES, STAGE, check_recognition, match_tree_symbols, parametric_polygon,
    recognition_template, reconcile_inventory,
)


CLASS_LAYERS = {
    "site_boundary": "R-SITE-EDGE",
    "building": "R-BUILDING",
    "road": "R-ROAD",
    "paving": "R-PAVING",
    "water": "R-WATER",
    "lawn": "R-LAWN",
    "planting": "R-PLANTING",
    "structure": "R-STRUCTURE",
    "access": "R-ACCESS",
    "parking": "R-PARKING",
    "sport": "R-SPORT",
    "terrain": "R-TERRAIN",
    "pergola": "R-PERGOLA",
    "bench": "R-BENCH",
    "steps": "R-STEPS",
    "stepping_stone": "R-STEPPING-STONE",
    "tree_pit": "R-TREE-PIT",
}
TREE_LAYER = "R-TREE-CENTER"
PLANT_LAYERS = {"tree": "R-TREE", "shrub_ball": "R-SHRUB-BALL"}
REVIEW_LAYER = "R-REVIEW"
GROUND_CLASSES = {"building", "road", "paving", "water", "lawn", "planting"}
ACI_COLORS = {
    "R-SITE-EDGE": 7,
    "R-BUILDING": 8,
    "R-ROAD": 9,
    "R-PAVING": 8,
    "R-WATER": 5,
    "R-LAWN": 3,
    "R-PLANTING": 92,
    "R-STRUCTURE": 30,
    "R-ACCESS": 32, "R-PARKING": 9, "R-SPORT": 40, "R-TERRAIN": 94,
    "R-PERGOLA": 30, "R-BENCH": 34, "R-STEPS": 8, "R-STEPPING-STONE": 9,
    "R-TREE-PIT": 96, "R-TREE": 3, "R-SHRUB-BALL": 82,
    TREE_LAYER: 3,
    REVIEW_LAYER: 2,
}
REVIEW_LAYERS = {layer: f"R-REVIEW-{layer[2:]}" for layer in (*CLASS_LAYERS.values(), *PLANT_LAYERS.values(), TREE_LAYER)}
ACI_COLORS.update({name: 2 for name in REVIEW_LAYERS.values()})
UNIT_CODES = {"px": 0, "mm": ezdxf.units.MM, "m": ezdxf.units.M}
MINIMUM_FIT_CONTROL_POINTS = 4
MINIMUM_INDEPENDENT_CHECK_POINTS = 1
MAXIMUM_ANISOTROPY_RATIO = 1.01


def _finite_point(value: Any, name: str) -> np.ndarray:
    point = np.asarray(value, dtype=np.float64)
    if point.shape != (2,) or not np.isfinite(point).all():
        raise ValueError(f"{name} must contain two finite coordinates.")
    return point


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_registered_input(base_path: Path, input_spec: Any, name: str) -> Path:
    if not isinstance(input_spec, str) or not input_spec.strip():
        raise ValueError(f"{name} path must be a non-empty string.")
    candidate = Path(input_spec)
    if not candidate.is_absolute():
        candidate = base_path / candidate
    if not candidate.is_file():
        raise FileNotFoundError(f"{name} was not found: {candidate}")
    return candidate.resolve()


def _read_project(project_path: Path) -> tuple[dict[str, Any], Path, Image.Image]:
    project = json.loads(project_path.read_text(encoding="utf-8-sig"))
    if not isinstance(project, dict) or project.get("schema_version") not in ("1.0", "1.1"):
        raise ValueError("Expected a reverse-plan project with schema_version 1.0 or 1.1.")
    spec = project.get("image")
    if not isinstance(spec, dict):
        raise ValueError("Project requires a registered image.")
    image_path = _resolve_registered_input(project_path.parent, spec.get("path"), "Source image")
    if spec.get("sha256") != _file_sha256(image_path):
        raise ValueError("Missing or mismatched source image SHA-256; register and review the source image.")
    with Image.open(image_path) as opened:
        if opened.size != (spec.get("width"), spec.get("height")):
            raise ValueError("Image dimensions differ from the registered frame.")
        if opened.getexif().get(274, 1) != 1 or getattr(opened, "n_frames", 1) != 1:
            raise ValueError("Register a single, upright frame; resolve page and EXIF orientation before tracing.")
        source = opened.convert("RGB")
    if not isinstance(project.get("objects", []), list):
        raise ValueError("objects must be an array.")
    return project, image_path, source


def _trace_seed(source: Image.Image, trace: dict[str, Any]) -> dict[str, Any]:
    from scipy import ndimage

    if not isinstance(trace, dict) or trace.get("class") not in (*CLASS_LAYERS, "unknown"):
        raise ValueError("A seed needs a polygon class; do not infer a tree point from a coloured patch.")
    window = trace.get("window_px")
    seed = trace.get("seed_px")
    if not isinstance(window, list) or len(window) != 4 or not isinstance(seed, list) or len(seed) != 2:
        raise ValueError("Specify window_px [left, top, right, bottom] and seed_px [column, row].")
    if not all(type(value) is int for value in window + seed):
        raise ValueError("Seed and window coordinates must be integer pixel indices.")
    left, top, right, bottom = window
    column, row = seed
    if not (0 <= left < column < right - 1 < source.width and 0 <= top < row < bottom - 1 < source.height):
        raise ValueError("The seed must be inside the registered window, away from its edges.")
    delta = trace.get("max_channel_delta")
    hole_limit = trace.get("max_hole_area_px", 0)
    tolerance = trace.get("boundary_simplification_tolerance_px", 0.25)
    if type(delta) is not int or not 0 <= delta <= 255 or type(hole_limit) is not int or hole_limit < 0:
        raise ValueError("Set integer max_channel_delta in [0,255] and non-negative max_hole_area_px.")
    if type(tolerance) not in (float, int) or not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("Invalid boundary_simplification_tolerance_px.")
    pixels = np.asarray(source.crop(tuple(window)), dtype=np.int16)
    local = (row - top, column - left)
    allowed = (np.abs(pixels - pixels[local]) <= delta).all(axis=2)
    marker = np.zeros_like(allowed)
    marker[local] = True
    region = ndimage.binary_propagation(marker, mask=allowed)
    if region[[0, -1], :].any() or region[:, [0, -1]].any():
        raise ValueError(f"Seed {trace.get('id')} reaches the window edge. Check for leakage or use an open path_px.")
    filled_area = 0
    filled_count = 0
    if hole_limit:
        holes, _ = ndimage.label(ndimage.binary_fill_holes(region) & ~region)
        selected = np.bincount(holes.ravel()) <= hole_limit
        selected[0] = False
        filled_count = int(selected.sum())
        fill = selected[holes]
        filled_area = int(fill.sum())
        region |= fill
    parts, _, _ = _mask_to_parts(region, 1, tolerance)
    if len(parts) != 1:
        raise ValueError("Ambiguous seed component; review the source and trace the edges separately.")
    loops = [[(east + left, south + top) for east, south in ring] for ring in parts[0]]
    candidate = {
        "id": trace.get("id"), "class": trace["class"], "status": "candidate", "confidence": 0.0,
        "evidence": trace.get("evidence"), "loops_px": loops,
        "attributes": {
            "method": "seed_rgb_4_connected", "window_px": window, "seed_px": seed,
            "max_channel_delta": delta, "max_hole_area_px": hole_limit,
            "filled_holes": filled_count, "filled_area_px": filled_area,
            "source_region_pixels": int(region.sum()) - filled_area,
            "boundary_simplification_tolerance_px": tolerance,
        },
    }
    if "outline_adjustment" in trace:
        candidate["outline_adjustment"] = trace["outline_adjustment"]
    _validate_object(candidate, *source.size, 0.9)
    return candidate


def trace_seeds(project_path: Path, output_path: Path) -> dict[str, Any]:
    project, image_path, source = _read_project(project_path)
    recognition = check_recognition(project, source.size)
    traces = project.pop("seed_traces", [])
    profiles = project.pop("tree_symbols", [])
    if not isinstance(traces, list) or not isinstance(profiles, list) or not (traces or profiles):
        raise ValueError("Provide seed_traces or tree_symbols in the registered project.")
    if recognition:
        for candidate in [*traces, *profiles]:
            if not isinstance(candidate, dict):
                raise ValueError("Every trace and plant sample must be an object.")
            entry = recognition["inventory"].get(candidate.get("class"))
            if entry and entry["state"] == "absent":
                raise ValueError(f"Candidate {candidate.get('id')} conflicts with the landscape inventory.")
    objects = project.setdefault("objects", [])
    objects.extend(_trace_seed(source, trace) for trace in traces)
    symbols = []
    if profiles:
        symbols = match_tree_symbols(source, recognition["scope_px"], profiles)
        project.setdefault("tree_symbol_sources", []).extend(profiles)
        objects.extend(symbols)
    if len({item["id"] for item in objects}) != len(objects):
        raise ValueError("Object IDs must be unique within the project.")
    if output_path.parent.resolve() != project_path.parent.resolve():
        project["image"]["path"] = str(image_path)
        manifest = project.get("segmentation")
        if manifest:
            manifest["base_dir"] = str((project_path.parent / manifest.get("base_dir", ".")).resolve())
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("x", encoding="utf-8") as stream:
        json.dump(project, stream, ensure_ascii=False, indent=2)
    return {"project": str(output_path), "new_candidates": len(traces) + len(symbols), "plant_circles": len(symbols)}


def _load_segmentation_masks(
    project_path: Path,
    project: dict[str, Any],
    image_size: tuple[int, int],
    source_hash: str,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    manifest = project.get("segmentation")
    if manifest is None:
        return [], None
    if not isinstance(manifest, dict):
        raise ValueError("segmentation must be an external model-inference manifest object.")
    if manifest.get("source_image_sha256") != source_hash:
        raise ValueError("segmentation.source_image_sha256 must match the registered source image SHA-256.")
    model = manifest.get("model")
    if not isinstance(model, dict):
        raise ValueError("segmentation.model must document the actual model name and version.")
    for field in ("name", "version"):
        if not isinstance(model.get(field), str) or not model[field].strip():
            raise ValueError(f"segmentation.model.{field} must identify the model actually run.")
    items = manifest.get("instances")
    if not isinstance(items, list) or not items:
        raise ValueError("segmentation.instances must contain one or more class-labelled instance masks.")
    min_area = manifest.get("minimum_instance_area_px", 4)
    tolerance = manifest.get("boundary_simplification_tolerance_px", 0.25)
    if isinstance(min_area, bool) or not isinstance(min_area, (int, float)) or not math.isfinite(min_area) or min_area <= 0:
        raise ValueError("minimum_instance_area_px must be positive and finite.")
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("boundary_simplification_tolerance_px must be finite and at least 0.")
    manifest_root = project_path.parent / str(manifest.get("base_dir", "."))
    if not manifest_root.is_dir():
        raise FileNotFoundError(f"segmentation.base_dir was not found: {manifest_root}")
    width, height = image_size
    generated: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    occupied = {}
    discarded_area_total = 0.0
    discarded_components_total = 0
    for instance in items:
        if not isinstance(instance, dict):
            raise ValueError("Every segmentation instance record must be an object.")
        object_id = instance.get("id")
        if not isinstance(object_id, str) or not re.fullmatch(r"[\w-]+", object_id, flags=re.UNICODE):
            raise ValueError("Each segmentation instance needs a unique letter/digit/underscore/hyphen ID.")
        if object_id in seen_ids:
            raise ValueError(f"Duplicate segmentation instance ID: {object_id}.")
        seen_ids.add(object_id)
        classification = instance.get("class")
        if classification not in (*CLASS_LAYERS.keys(), "tree_center"):
            raise ValueError(f"Mask class {classification!r} is outside the reviewed polygon/tree-center whitelist.")
        confidence = instance.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise ValueError(f"Model instance {object_id} needs an explicit confidence in [0, 1].")
        confidence = float(confidence)
        if not math.isfinite(confidence) or not 0 <= confidence <= 1:
            raise ValueError(f"Model instance {object_id} confidence must be finite and in [0, 1].")
        label = instance.get("mask_value", 255)
        if isinstance(label, bool) or not isinstance(label, int) or not 1 <= label <= 65535:
            raise ValueError(f"Instance {object_id} mask_value must be an integer from 1 to 65535.")
        mask_path = _resolve_registered_input(manifest_root, instance.get("mask_path"), f"instance mask {object_id}")
        mask_hash = _file_sha256(mask_path)
        if instance.get("mask_sha256") != mask_hash:
            raise ValueError(f"Instance {object_id} mask_sha256 must match the registered one-channel mask.")
        with Image.open(mask_path) as opened:
            opened.verify()
        with Image.open(mask_path) as opened:
            if opened.size != (width, height) or len(opened.getbands()) != 1:
                raise ValueError(f"Instance {object_id} mask must be one-channel and exactly match the source-image pixel grid.")
            if opened.mode not in ("L", "P", "I", "I;16", "I;16B", "I;16L") or opened.format == "JPEG":
                raise ValueError(f"Instance {object_id} needs a lossless integer label mask.")
            mask = np.asarray(opened) == label
        if not mask.any():
            raise ValueError(f"Instance {object_id} mask_value={label} contains no foreground pixels.")
        group = "polygon" if classification in GROUND_CLASSES else classification
        if group in occupied:
            if np.any(occupied[group] & mask):
                raise ValueError(f"Instance {object_id} overlaps another {group} mask; resolve instance boundaries.")
            occupied[group] |= mask
        else:
            occupied[group] = mask.copy()
        rings, discarded_area_px, discarded_components = _mask_to_parts(
            mask, float(min_area), float(tolerance)
        )
        discarded_area_total += discarded_area_px
        discarded_components_total += discarded_components
        evidence = instance.get("evidence")
        if not isinstance(evidence, str) or not evidence.strip():
            raise ValueError(f"Instance {object_id} must include a reviewable visual/image-region evidence description.")
        review = instance.get("review", {})
        if not isinstance(review, dict):
            raise ValueError(f"Instance {object_id} review must be an object.")
        approved_for_export = review.get("approved_for_export", False)
        if not isinstance(approved_for_export, bool):
            raise ValueError(f"Instance {object_id} review.approved_for_export must be boolean when supplied.")
        status = instance.get("status", "accepted" if approved_for_export else "candidate")
        if status not in ("accepted", "candidate"):
            raise ValueError(f"Instance {object_id} needs status candidate or accepted.")
        if not approved_for_export:
            status = "candidate"
        marker_role = instance.get("mask_role")
        if classification == "tree_center" and marker_role != "planting_center_marker":
            raise ValueError(
                f"Tree-center mask {object_id} needs mask_role='planting_center_marker'; crown masks cannot locate stems."
            )
        if classification == "tree_center" and (len(rings) != 1 or discarded_components):
            raise ValueError(f"Tree-center mask {object_id} must contain exactly one planting-center marker region.")
        for part_index, loops in enumerate(rings, start=1):
            part_id = object_id if len(rings) == 1 else f"{object_id}-part{part_index:03d}"
            attributes = {
                **instance.get("attributes", {}),
                "derived_from_segmentation_mask": mask_path.name,
                "segmentation_model": f"{model['name']}@{model['version']}",
                "mask_value": label,
            }
            record = {
                "id": part_id, "class": classification, "status": status, "confidence": confidence,
                "evidence": evidence.strip(), "review": review, "attributes": attributes,
            }
            if classification == "tree_center":
                rows, columns = np.nonzero(mask)
                record.update({"class": "tree", "center_px": [float(columns.mean() + 0.5), float(rows.mean() + 0.5)]})
                if "diameter_px" in instance:
                    record.update(center_basis="locator", diameter_px=instance["diameter_px"])
                attributes["mask_role"] = marker_role
            else:
                record["loops_px"] = loops
            generated.append(record)
        provenance.append({
            "id": object_id,
            "class": classification,
            "mask_role": marker_role if classification == "tree_center" else None,
            "mask_file": mask_path.name,
            "mask_sha256": mask_hash,
            "mask_value": label,
            "confidence": confidence,
            "generated_closed_parts": len(rings),
            "foreground_pixels": int(mask.sum()),
            "discarded_area_px": float(discarded_area_px),
            "discarded_components": int(discarded_components),
            "approved_for_export": approved_for_export,
        })
    return generated, {
        "model": model,
        "minimum_instance_area_px": float(min_area),
        "boundary_simplification_tolerance_px": float(tolerance),
        "masks": provenance,
        "discarded_area_px": float(discarded_area_total),
        "discarded_components": int(discarded_components_total),
        "status": "external_model_masks_validated_and_polygonized",
        "semantic_review_completed": False,
    }


def _runs(binary_row: np.ndarray) -> list[tuple[int, int]]:
    padded = np.pad(np.asarray(binary_row, dtype=np.int8), (1, 1))
    changes = np.diff(padded)
    starts = np.flatnonzero(changes == 1)
    ends = np.flatnonzero(changes == -1)
    return list(zip(starts.tolist(), ends.tolist()))


def _mask_to_parts(
    mask: np.ndarray,
    min_area_px: float,
    simplify_tolerance_px: float,
) -> tuple[list[list[list[tuple[float, float]]]], float, int]:
    mask = np.asarray(mask, dtype=bool)
    rows = np.flatnonzero(mask.any(axis=1))
    columns = np.flatnonzero(mask.any(axis=0))
    if not len(rows):
        raise ValueError("The instance mask contains no foreground pixels.")
    origin_x, origin_y = int(columns[0]), int(rows[0])
    mask = mask[origin_y:rows[-1] + 1, origin_x:columns[-1] + 1]
    height, width = mask.shape
    segments: list[LineString] = []

    top = np.zeros_like(mask)
    top[0] = mask[0]
    top[1:] = mask[1:] & ~mask[:-1]
    bottom = np.zeros_like(mask)
    bottom[-1] = mask[-1]
    bottom[:-1] = mask[:-1] & ~mask[1:]
    left = np.zeros_like(mask)
    left[:, 0] = mask[:, 0]
    left[:, 1:] = mask[:, 1:] & ~mask[:, :-1]
    right = np.zeros_like(mask)
    right[:, -1] = mask[:, -1]
    right[:, :-1] = mask[:, :-1] & ~mask[:, 1:]

    for row in range(height):
        segments.extend(LineString(((x0, row), (x1, row))) for x0, x1 in _runs(top[row]))
        segments.extend(LineString(((x0, row + 1), (x1, row + 1))) for x0, x1 in _runs(bottom[row]))
    for column in range(width):
        segments.extend(LineString(((column, y0), (column, y1))) for y0, y1 in _runs(left[:, column]))
        segments.extend(LineString(((column + 1, y0), (column + 1, y1))) for y0, y1 in _runs(right[:, column]))
    if not segments:
        raise ValueError("The instance mask contains no foreground pixels.")

    polygons = []
    discarded_area_px = 0.0
    discarded_components = 0
    for face in polygonize(unary_union(segments)):
        if face.is_empty or face.area <= 0:
            continue
        interior = face.representative_point()
        column = max(0, min(width - 1, math.floor(interior.x)))
        row = max(0, min(height - 1, math.floor(interior.y)))
        if mask[row, column]:
            if face.area < min_area_px:
                discarded_area_px += float(face.area)
                discarded_components += 1
                continue
            simplified = face.simplify(simplify_tolerance_px, preserve_topology=True)
            if not simplified.is_valid or simplified.area < min_area_px or len(simplified.interiors) != len(face.interiors):
                raise ValueError("The polygonized segmentation mask lost valid topology during boundary simplification.")
            if simplified.boundary.hausdorff_distance(face.boundary) > simplify_tolerance_px + 1e-9:
                raise ValueError("Polygon simplification exceeds its declared source-image Hausdorff tolerance.")
            polygons.append(simplified)
    if not polygons:
        raise ValueError("The instance mask did not produce a classifiable closed boundary.")
    polygons.sort(key=lambda geometry: (-geometry.area, tuple(round(value, 6) for value in geometry.bounds)))
    return (
        [
            [
                [(east + origin_x, south + origin_y) for east, south in list(ring.coords)[:-1]]
                for ring in (poly.exterior, *poly.interiors)
            ]
            for poly in polygons
        ],
        discarded_area_px,
        discarded_components,
    )


def _fit_calibration(
    calibration: Any,
    image_size: tuple[int, int],
    audit: dict[str, Any],
) -> dict[str, Any]:
    if calibration is None:
        height = image_size[1]
        return {
            "status": "pixel_only",
            "units": "px",
            "pixel_to_cad": [[1.0, 0.0, 0.0], [0.0, -1.0, float(height)]],
            "fit_control_points": [],
            "verification_points": [],
            "rms_residual": None,
            "max_residual": None,
            "scale_anisotropy_ratio": 1.0,
            "evidence": "No physical-scale calibration was supplied.",
        }
    if not isinstance(calibration, dict):
        raise ValueError("calibration must be null or a verified control-point object.")
    units = calibration.get("units")
    if units not in ("mm", "m"):
        raise ValueError("Physical calibration units must be mm or m.")
    evidence = calibration.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        raise ValueError("Physical calibration requires a traceable evidence description.")
    controls = calibration.get("control_points")
    checks = calibration.get("verification_points")
    if not isinstance(controls, list) or len(controls) < MINIMUM_FIT_CONTROL_POINTS:
        raise ValueError(
            f"Physical calibration requires at least {MINIMUM_FIT_CONTROL_POINTS} "
            "non-collinear fit control points."
        )
    if not isinstance(checks, list) or len(checks) < MINIMUM_INDEPENDENT_CHECK_POINTS:
        raise ValueError(
            f"Physical calibration requires at least {MINIMUM_INDEPENDENT_CHECK_POINTS} "
            "independent, unused verification points."
        )
    if not all(isinstance(row, dict) for row in controls + checks):
        raise ValueError("Each fit and verification point must specify pixel and cad coordinates.")
    pixels = np.vstack([_finite_point(row.get("pixel"), "control point pixel") for row in controls])
    coordinates = np.vstack([_finite_point(row.get("cad"), "control point CAD") for row in controls])
    if (
        np.linalg.matrix_rank(pixels - pixels.mean(axis=0)) < 2
        or np.linalg.matrix_rank(coordinates - coordinates.mean(axis=0)) < 2
    ):
        raise ValueError("Calibration checkpoints must be non-collinear in both coordinate frames.")

    pixel_design = np.column_stack((pixels, np.ones(len(pixels))))
    if np.linalg.matrix_rank(pixel_design) < 3:
        raise ValueError("Calibration does not determine a two-dimensional registration.")
    fitted, _, _, _ = np.linalg.lstsq(pixel_design, coordinates, rcond=None)
    linear = fitted[:2].T
    if np.linalg.det(linear) >= 0:
        raise ValueError("Calibration mirrors the drawing: image Y down to CAD Y up requires a negative determinant.")
    singular_values = np.linalg.svd(linear, compute_uv=False)
    if singular_values[-1] <= np.finfo(np.float64).eps:
        raise ValueError("Calibration transform is singular.")
    anisotropy = float(singular_values[0] / singular_values[-1])
    anisotropy_setting = audit.get("max_scale_anisotropy_ratio", MAXIMUM_ANISOTROPY_RATIO)
    if isinstance(anisotropy_setting, bool) or not isinstance(anisotropy_setting, (int, float)):
        raise ValueError("max_scale_anisotropy_ratio must be a number at least 1.")
    maximum_anisotropy = float(anisotropy_setting)
    if not math.isfinite(maximum_anisotropy) or maximum_anisotropy < 1.0:
        raise ValueError("max_scale_anisotropy_ratio must be finite and at least 1.")
    if maximum_anisotropy > 1.05:
        raise ValueError("Scale anisotropy tolerance above 1.05 needs manual justification.")
    if anisotropy > maximum_anisotropy + 1e-10:
        raise ValueError(
            f"Calibration anisotropy {anisotropy:.6g} exceeds the documented limit "
            f"{maximum_anisotropy:.6g}; rectify and re-check the raster before export."
        )
    if anisotropy > MAXIMUM_ANISOTROPY_RATIO + 1e-10:
        justification = audit.get("anisotropy_justification")
        if not isinstance(justification, str) or not justification.strip():
            raise ValueError("Scale anisotropy above 1.01 needs a traceable anisotropy_justification in project audit.")

    verification_pixels = np.vstack([
        _finite_point(row.get("pixel"), "independent verification point pixel")
        for row in checks
    ])
    verification_coordinates = np.vstack([
        _finite_point(row.get("cad"), "independent verification point CAD")
        for row in checks
    ])
    all_pixels = np.vstack((pixels, verification_pixels))
    all_coordinates = np.vstack((coordinates, verification_coordinates))
    if any(len(np.unique(points, axis=0)) != len(points) for points in (all_pixels, all_coordinates)):
        raise ValueError("Fit and independent verification points must be distinct in both coordinate frames.")
    verification_design = np.column_stack((verification_pixels, np.ones(len(verification_pixels))))
    fit_residuals = np.linalg.norm(pixel_design @ fitted - coordinates, axis=1)
    residuals = np.linalg.norm(verification_design @ fitted - verification_coordinates, axis=1)
    allowed = calibration.get("max_residual")
    if isinstance(allowed, bool) or not isinstance(allowed, (int, float)) or not math.isfinite(allowed) or allowed <= 0:
        raise ValueError("max_residual must be a positive, independently selected CAD-unit tolerance.")
    if not np.isfinite(fit_residuals).all() or not np.isfinite(residuals).all():
        raise ValueError("Calibration produced non-finite residuals.")
    if float(fit_residuals.max()) > allowed:
        raise ValueError(f"Fit point residual {fit_residuals.max():.6g} {units} exceeds {allowed:.6g} {units}.")
    if float(residuals.max()) > float(allowed):
        raise ValueError(
            f"Calibration maximum residual {residuals.max():.6g} {units} exceeds "
            f"the declared {float(allowed):.6g} {units}."
        )

    width, height = image_size
    if np.any(all_pixels[:, 0] < 0) or np.any(all_pixels[:, 0] > width):
        raise ValueError("A calibration control point falls outside the registered image frame.")
    if np.any(all_pixels[:, 1] < 0) or np.any(all_pixels[:, 1] > height):
        raise ValueError("A calibration control point falls outside the registered image frame.")
    return {
        "status": "verified_checkpoint_fit",
        "units": units,
        "pixel_to_cad": [
            [float(fitted[0, 0]), float(fitted[1, 0]), float(fitted[2, 0])],
            [float(fitted[0, 1]), float(fitted[1, 1]), float(fitted[2, 1])],
        ],
        "fit_control_points": [
            {"pixel": pixel.tolist(), "cad": coordinate.tolist(), "residual": float(residual)}
            for pixel, coordinate, residual in zip(pixels, coordinates, fit_residuals)
        ],
        "verification_points": [
            {
                "pixel": pixel.tolist(),
                "cad": coordinate.tolist(),
                "residual": float(residual),
            }
            for pixel, coordinate, residual in zip(verification_pixels, verification_coordinates, residuals)
        ],
        "rms_residual": float(np.sqrt(np.mean(np.square(residuals)))),
        "max_residual": float(residuals.max()),
        "fit_max_residual": float(fit_residuals.max()),
        "fit_rms_residual": float(np.sqrt(np.mean(np.square(fit_residuals)))),
        "scale_range_per_pixel": [float(singular_values[-1]), float(singular_values[0])],
        "allowed_max_residual": float(allowed),
        "scale_anisotropy_ratio": anisotropy,
        "max_scale_anisotropy_ratio": maximum_anisotropy,
        "anisotropy_justification": str(audit.get("anisotropy_justification", "")),
        "evidence": evidence.strip(),
    }


def _validate_loop(loop: Any, name: str, width: int, height: int) -> list[tuple[float, float]]:
    if not isinstance(loop, list) or len(loop) < 3:
        raise ValueError(f"{name} must have at least three image-space vertices.")
    vertices = [_finite_point(vertex, f"{name} vertex") for vertex in loop]
    if np.any([point[0] < 0 or point[0] > width or point[1] < 0 or point[1] > height for point in vertices]):
        raise ValueError(f"{name} contains vertices outside the registered image frame.")
    coordinates = [(float(point[0]), float(point[1])) for point in vertices]
    if coordinates[0] == coordinates[-1]:
        coordinates.pop()
    if len(coordinates) < 3 or len(set(coordinates)) != len(coordinates):
        raise ValueError(f"{name} must enclose at least three distinct vertices without repetition.")
    return coordinates


def _validate_object(row: Any, width: int, height: int, minimum_confidence: float) -> dict[str, Any]:
    if not isinstance(row, dict):
        raise ValueError("Every object must be a JSON object.")
    object_id = row.get("id")
    if not isinstance(object_id, str) or not object_id.strip() or len(object_id) > 80 or len(object_id.encode()) > 255:
        raise ValueError("Every object requires a unique, non-empty ID of at most 80 characters.")
    if not re.fullmatch(r"[\w-]+", object_id, flags=re.UNICODE):
        raise ValueError(f"Object ID {object_id!r} must use letters, digits, underscores, or hyphens.")
    classification = row.get("class")
    if classification not in STAGE:
        raise ValueError(f"Object {object_id} has an unsupported semantic class: {classification!r}.")
    if "parameters" in row:
        if classification not in CLASS_LAYERS:
            raise ValueError(f"Object {object_id} cannot use polygon parameters.")
        row = {**row, "loops_px": parametric_polygon(row)}
    is_plant = classification in PLANT_LAYERS
    has_circle = "diameter_px" in row
    if has_circle:
        diameter = row["diameter_px"]
        if not is_plant or type(diameter) not in (float, int) or not math.isfinite(diameter) or diameter <= 0:
            raise ValueError(f"Plant {object_id} needs a positive finite diameter_px.")
        if row.get("center_basis") not in ("symbol", "locator"):
            raise ValueError(f"Plant {object_id} needs center_basis symbol or locator.")
    elif classification == "shrub_ball" or "center_basis" in row:
        raise ValueError(f"Plant {object_id} needs diameter_px.")
    status = row.get("status")
    if status not in ("accepted", "candidate"):
        raise ValueError(f"Object {object_id} status must be accepted or candidate.")
    confidence = row.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValueError(f"Object {object_id} confidence must be a number in [0, 1].")
    confidence = float(confidence)
    if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        raise ValueError(f"Object {object_id} confidence must be finite and in [0, 1].")
    evidence = row.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip():
        raise ValueError(f"Object {object_id} must record image evidence and review provenance.")
    review = row.get("review", {})
    if not isinstance(review, dict):
        raise ValueError(f"Object {object_id} review must be an object.")
    if not isinstance(review.get("approved_for_export", False), bool):
        raise ValueError(f"Object {object_id} approved_for_export must be boolean.")
    if (classification == "unknown" or confidence < minimum_confidence or review.get("approved_for_export") is False
            or row.get("center_basis") == "symbol"):
        status = "candidate"
    adjustment = row.get("outline_adjustment")
    if adjustment is not None:
        if not isinstance(adjustment, dict) or "loops_px" not in row or classification != "building":
            raise ValueError("outline_adjustment is only for explicit building polygons.")
        status = "candidate"
    if status == "accepted":
        reviewer = review.get("reviewer_role")
        reviewed_at = review.get("reviewed_at")
        if review.get("source_pixels_checked") is not True:
            raise ValueError(f"Accepted object {object_id} needs a manual source_pixels_checked review record.")
        if not isinstance(reviewer, str) or not reviewer.strip() or len(reviewer) > 120:
            raise ValueError(f"Accepted object {object_id} needs a traceable reviewer_role.")
        if not isinstance(reviewed_at, str):
            raise ValueError(f"Accepted object {object_id} needs a review timestamp.")
        try:
            from datetime import datetime
            datetime.fromisoformat(reviewed_at.replace("Z", "+00:00"))
        except (TypeError, ValueError) as error:
            raise ValueError(f"Accepted object {object_id} review timestamp must be ISO-8601.") from error
    is_review = status != "accepted"
    layer = PLANT_LAYERS[classification] if has_circle else CLASS_LAYERS.get(classification, TREE_LAYER if is_plant else REVIEW_LAYER)
    prepared: dict[str, Any] = {
        "id": object_id,
        "class": classification,
        "stage": STAGE[classification],
        "status": "review_only" if is_review else "accepted",
        "confidence": confidence,
        "evidence": evidence.strip(),
        "review": review,
        "layer": REVIEW_LAYERS.get(layer, REVIEW_LAYER) if is_review else layer,
        "attributes": row.get("attributes", {}),
    }
    if not isinstance(prepared["attributes"], dict):
        raise ValueError(f"Object {object_id} attributes must be a JSON object.")
    if "parameters" in row:
        prepared["parameters"] = row["parameters"]
    if "path_px" in row:
        if is_plant or "loops_px" in row or "center_px" in row:
            raise ValueError(f"Object {object_id} cannot combine an open path with a point or area.")
        path = row["path_px"]
        if not isinstance(path, list) or len(path) < 2:
            raise ValueError("An open path needs at least two points.")
        line = LineString([_finite_point(vertex, "path_px") for vertex in path])
        if line.is_closed or not line.is_simple or not line.length or len(set(line.coords)) != len(path):
            raise ValueError(f"Object {object_id} must be a simple open path.")
        if any(not (0 <= east <= width and 0 <= south <= height) for east, south in line.coords):
            raise ValueError(f"Object {object_id} path falls outside the registered image frame.")
        prepared["path_px"] = list(line.coords)
    elif is_plant:
        if "loops_px" in row:
            raise ValueError(f"Tree {object_id} is a planting-center point, not a canopy polygon.")
        center = _finite_point(row.get("center_px"), f"Tree {object_id} center_px")
        if not (0 <= center[0] <= width and 0 <= center[1] <= height):
            raise ValueError(f"Tree {object_id} center lies outside the registered image frame.")
        prepared["center_px"] = [float(center[0]), float(center[1])]
        if has_circle:
            if diameter / 2 > min(center[0], center[1], width - center[0], height - center[1]):
                raise ValueError(f"Plant {object_id} circle is cropped by the image frame.")
            prepared.update(diameter_px=float(diameter), center_basis=row["center_basis"])
    else:
        if "center_px" in row:
            raise ValueError(f"Polygon {object_id} cannot substitute a centroid for its traced boundary.")
        loops = row.get("loops_px")
        if not isinstance(loops, list) or not loops:
            raise ValueError(f"Polygon {object_id} requires an outer loops_px ring and optional holes.")
        checked_loops = [
            _validate_loop(loop, f"Object {object_id} ring {index}", width, height)
            for index, loop in enumerate(loops)
        ]
        geometry = Polygon(checked_loops[0], holes=checked_loops[1:])
        if geometry.is_empty or not geometry.is_valid or geometry.area <= 0:
            raise ValueError(f"Object {object_id} has an invalid boundary, overlapping hole, or self-intersection.")
        if adjustment is not None:
            offset = adjustment.get("offset_px")
            basis = adjustment.get("evidence")
            if type(offset) not in (float, int) or not math.isfinite(offset) or not offset or not isinstance(basis, str) or not basis.strip():
                raise ValueError(f"Building {object_id} needs a measured nonzero offset_px and evidence.")
            adjusted = geometry.buffer(offset, join_style="mitre")
            if (adjusted.is_empty or adjusted.geom_type != "Polygon" or not adjusted.is_valid
                    or len(adjusted.interiors) != len(geometry.interiors)):
                raise ValueError(f"Building {object_id} outline correction changes topology.")
            prepared["outline_adjustment"] = {"offset_px": offset, "evidence": basis, "original_loops_px": checked_loops}
            checked_loops = [
                _validate_loop(list(ring.coords), f"Adjusted {object_id}", width, height)
                for ring in (adjusted.exterior, *adjusted.interiors)
            ]
        prepared["loops_px"] = checked_loops
    return prepared


def _check_topology(objects: list[dict[str, Any]]) -> None:
    centers = set()
    surfaces = []
    groups = []
    for item in objects:
        if item["class"] in PLANT_LAYERS:
            center = tuple(item["center_px"])
            if center in centers:
                raise ValueError(f"Duplicate planting center for {item['id']}.")
            centers.add(center)
        elif item.get("loops_px") and item["class"] not in ("unknown", "terrain"):
            surfaces.append(item)
            groups.append("ground" if item["class"] in GROUND_CLASSES else item["class"])
    polygons = [Polygon(item["loops_px"][0], item["loops_px"][1:]) for item in surfaces]
    spatial = STRtree(polygons)
    for index, polygon in enumerate(polygons):
        for other in spatial.query(polygon):
            if other >= index or groups[index] != groups[other]:
                continue
            if polygon.relate_pattern(polygons[other], "T********"):
                raise ValueError(f"Overlapping surface interiors: {surfaces[index]['id']} and {surfaces[other]['id']}.")


def _image_point_to_cad(pixel: list[float], transform: list[list[float]]) -> tuple[float, float]:
    column, row = pixel
    return (
        transform[0][0] * column + transform[0][1] * row + transform[0][2],
        transform[1][0] * column + transform[1][1] * row + transform[1][2],
    )


def _find_accoreconsole(explicit: str | None = None) -> Path:
    if explicit:
        executable = Path(explicit)
        if executable.is_file():
            return executable.resolve()
        raise FileNotFoundError(f"accoreconsole.exe was not found: {executable}")
    on_path = shutil.which("accoreconsole.exe")
    if on_path:
        return Path(on_path).resolve()
    autodesk = Path(r"C:\Program Files\Autodesk")
    if autodesk.is_dir():
        matches = sorted(autodesk.glob("AutoCAD */accoreconsole.exe"), reverse=True)
        if matches:
            return matches[0]
    raise FileNotFoundError("AutoCAD Core Console was not found; pass --accoreconsole to enable native validation.")


def _check_geometry(drawing, index, calibration, preview=None) -> dict[str, Any]:
    transform = np.asarray(calibration["pixel_to_cad"], dtype=float)
    inverse = np.linalg.inv(transform[:, :2])
    if drawing.header.get("$INSUNITS") != UNIT_CODES[calibration["units"]]:
        raise ValueError("DXF readback units differ from the project.")
    expected = {item["id"]: item for item in index}
    seen = set()
    max_error = 0.0
    checked = 0
    radii_checked = 0
    max_radius_error = 0.0
    draw = ImageDraw.Draw(preview) if preview is not None else None

    def compare(coordinates, reference):
        nonlocal max_error, checked
        pixels = (np.asarray(coordinates, dtype=float) - transform[:, 2]) @ inverse.T
        if pixels.shape != np.shape(reference) or not np.isfinite(pixels).all():
            raise ValueError(f"DXF readback vertex mismatch for {object_id}.")
        deviation = float(np.linalg.norm(pixels - reference, axis=1).max())
        if deviation > 1e-5:
            raise ValueError(f"DXF readback coordinates changed for {object_id}: {deviation:.6g} px.")
        max_error = max(max_error, deviation)
        checked += len(pixels)
        return [tuple(vertex) for vertex in np.rint(pixels).astype(int).tolist()]

    for entity in drawing.modelspace():
        if not entity.has_xdata("LANDSCAPE_REVERSE"):
            raise ValueError("DXF readback entity lacks source XDATA.")
        tags = entity.get_xdata("LANDSCAPE_REVERSE")
        if len(tags) < 2:
            raise ValueError("Incomplete reverse-plan XDATA.")
        object_id = tags[0].value
        item = expected.get(object_id)
        if not item or entity.dxf.layer != item["layer"]:
            raise ValueError(f"DXF readback ID/layer mismatch for {object_id}.")
        kind = entity.dxftype()
        role = tags[1].value
        key = (object_id, kind, role)
        if key in seen:
            raise ValueError(f"Duplicate DXF entity for {object_id}/{role}.")
        seen.add(key)
        color = (255, 0, 204) if item["status"] == "review_only" else (0, 115, 235)
        loops = item.get("loops_px") or []
        if kind in ("HATCH", "POINT", "CIRCLE") and (role != item["class"] or len(tags) < 3 or tags[2].value != item["status"]):
            raise ValueError(f"DXF readback class/status mismatch for {object_id}.")
        if kind == "CIRCLE" and "diameter_px" in item:
            point = entity.dxf.center
            compare([(point.x, point.y)], [item["center_px"]])
            radius = entity.dxf.radius
            scale = math.sqrt(abs(np.linalg.det(transform[:, :2])))
            radius_error = abs(radius / scale - item["diameter_px"] / 2)
            if (not math.isfinite(radius_error) or radius_error > 1e-5 or point.z != 0 or entity.dxf.extrusion != (0, 0, 1)
                    or len(tags) < 4 or tags[3].value != item["center_basis"]):
                raise ValueError(f"DXF tree circle radius or placement changed for {object_id}.")
            radii_checked += 1
            max_radius_error = max(max_radius_error, radius_error)
            if draw:
                angles = np.linspace(0, 2 * math.pi, 97)
                ring = np.column_stack((np.cos(angles), np.sin(angles))) * radius + [point.x, point.y]
                pixels = (ring - transform[:, 2]) @ inverse.T
                draw.line([tuple(vertex) for vertex in np.rint(pixels).astype(int).tolist()], fill=color, width=2)
        elif kind == "POINT" and item.get("center_px") and "diameter_px" not in item:
            point = entity.dxf.location
            column, row = compare([(point.x, point.y)], [item["center_px"]])[0]
            if draw:
                draw.line((column - 8, row, column + 8, row), fill=color, width=2)
                draw.line((column, row - 8, column, row + 8), fill=color, width=2)
        elif kind == "HATCH" and loops and item["class"] not in ("site_boundary", "terrain"):
            if len(entity.paths) != len(loops) or not entity.dxf.solid_fill or entity.dxf.hatch_style != 0:
                raise ValueError(f"HATCH topology changed for {object_id}.")
            for ring_index, (path, loop) in enumerate(zip(entity.paths, loops)):
                if not path.is_closed or bool(path.path_type_flags & 1) != (ring_index == 0) or any(vertex[2] for vertex in path.vertices):
                    raise ValueError(f"Invalid HATCH ring for {object_id}.")
                compare([vertex[:2] for vertex in path.vertices], loop)
        elif kind == "LWPOLYLINE":
            if len(tags) < 4 or tags[2].value != item["class"] or tags[3].value != item["status"]:
                raise ValueError(f"DXF readback boundary class/status mismatch for {object_id}.")
            if role == "open-path" and item.get("path_px"):
                reference = item["path_px"]
            elif role == "outer-boundary" and loops:
                reference = loops[0]
            elif re.fullmatch(r"hole-[1-9][0-9]*", role) and int(role[5:]) < len(loops):
                reference = loops[int(role[5:])]
            else:
                raise ValueError(f"Unregistered DXF polyline for {object_id}/{role}.")
            if entity.closed != bool(loops) or entity.has_arc:
                raise ValueError(f"DXF curve or closure changed for {object_id}.")
            path = compare(entity.get_points("xy"), reference)
            if draw:
                draw.line(path + path[:int(entity.closed)], fill=color, width=3)
        else:
            raise ValueError(f"Unexpected DXF entity for {object_id}: {kind}.")
    if len(seen) != sum(item["entity_count"] for item in index):
        raise ValueError("Missing indexed DXF entities.")
    return {"entities": len(seen), "vertices_checked": checked, "max_error_px": max_error,
            "radii_checked": radii_checked, "max_radius_error_px": max_radius_error}


def _native_verify(dxf_path: Path, report: dict[str, Any], explicit: str | None = None) -> dict[str, Any]:
    executable = _find_accoreconsole(explicit)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="landscape-reverse-cad-") as temporary:
        root = Path(temporary)
        native_report = root / "native-report.txt"
        native_export = root / "roundtrip.dxf"
        script = root / "verify.scr"
        script.write_text(
            '(setvar "FILEDIA" 0)\n'
            '(setvar "CMDECHO" 0)\n'
            '_.AUDIT\n_Y\n'
            f'(setq reportFile (open "{native_report.as_posix()}" "w"))\n'
            '(write-line "REVERSE_PLAN_OPEN_OK" reportFile)\n'
            '(foreach item (list ' + ' '.join(f'"{layer}"' for layer in ACI_COLORS) + ')\n'
            ' (setq selection (ssget "X" (list (cons 8 item))))\n'
            ' (write-line (strcat item "=" (if selection (itoa (sslength selection)) "0")) reportFile))\n'
            '(close reportFile)\n'
            f'_.DXFOUT\n"{native_export}"\n16\n_.QUIT\n_Y\n',
            encoding="ascii",
        )
        process = subprocess.run(
            [
                str(executable),
                "/i", str(dxf_path.resolve()),
                "/s", str(script),
                "/isolate", "LANDSCAPE_REVERSE_VERIFY",
                str(root / "userdata"),
            ],
            capture_output=True,
            timeout=120,
            check=False,
        )
        stdout = process.stdout.decode(
            "utf-16-le" if b"\x00" in process.stdout else "utf-8", errors="replace"
        )
        if process.returncode or "ErrorStatus" in stdout or not native_report.is_file() or not native_export.is_file():
            raise ValueError(f"AutoCAD native open/AUDIT/DXFOUT failed (rc={process.returncode}).")
        lines = [line.strip() for line in native_report.read_text(encoding="utf-8").splitlines() if line.strip()]
        if not lines or lines[0] != "REVERSE_PLAN_OPEN_OK":
            raise ValueError(f"AutoCAD verification did not reach completion: {lines}")
        entity_counts = {
            name: int(count)
            for name, count in (line.split("=", 1) for line in lines[1:] if "=" in line)
            if int(count) > 0
        }
        audit = (
            re.search(r"共发现\s*(\d+)\s*个错误，已修复\s*(\d+)\s*个", stdout)
            or re.search(r"Total errors found\s+(\d+)\s+fixed\s+(\d+)", stdout, re.I)
        )
        if not audit:
            raise ValueError("AutoCAD AUDIT summary was not found; do not report a native pass.")
        errors, fixes = (int(item) for item in audit.groups())
        erased = (
            re.search(r"已删除\s*(\d+)\s*个对象", stdout)
            or re.search(r"Erased\s+(\d+)\s+objects", stdout, re.I)
        )
        deleted = int(erased.group(1)) if erased else None
        if errors or fixes or deleted:
            raise ValueError(f"AutoCAD AUDIT failed: errors={errors}, fixes={fixes}, erased={deleted}.")
        result = {
            "status": "passed",
            "executable": str(executable),
            "audit_errors": errors,
            "audit_fixes": fixes,
            "deleted_objects": deleted,
            "layer_entity_counts": {name: int(count) for name, count in entity_counts.items()},
            "roundtrip_geometry": _check_geometry(ezdxf.readfile(native_export), report["object_index"], report["calibration"]),
            "elapsed_seconds": round(time.perf_counter() - started, 3),
        }
    return result


def _build_reverse_dxf_into(project_path: Path, output_dir: Path) -> dict[str, Any]:
    project, image_path, source = _read_project(project_path)
    recognition = check_recognition(project, source.size)
    if project.get("seed_traces") or project.get("tree_symbols"):
        raise ValueError("Run --trace-seeds before compiling a project with seed_traces or tree_symbols.")
    width, height = source.size
    source_hash = project["image"]["sha256"]
    audit = project.get("audit", {})
    if not isinstance(audit, dict):
        raise ValueError("audit must be a JSON object.")
    minimum_confidence = audit.get("minimum_confidence", 0.9)
    if isinstance(minimum_confidence, bool) or not isinstance(minimum_confidence, (int, float)):
        raise ValueError("minimum_confidence must be a number in [0, 1].")
    minimum_confidence = float(minimum_confidence)
    if not math.isfinite(minimum_confidence) or not 0 <= minimum_confidence <= 1:
        raise ValueError("minimum_confidence must be finite and in [0, 1].")
    mask_objects, segmentation_report = _load_segmentation_masks(
        project_path, project, (width, height), source_hash
    )
    objects = project.get("objects", [])
    all_objects = [*objects, *mask_objects]
    if not all_objects:
        raise ValueError("At least one reviewed image-space vector, tree point, or verified external segmentation mask is required.")
    prepared = [_validate_object(row, width, height, minimum_confidence) for row in all_objects]
    identifiers = [row["id"] for row in prepared]
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("Object IDs must be unique within the project.")
    if recognition:
        prepared.sort(key=lambda item: tuple(PHASES).index(item["stage"]))
    recognition = reconcile_inventory(recognition, prepared)
    _check_topology(prepared)
    calibration = _fit_calibration(project.get("calibration"), (width, height), audit)
    transform = calibration["pixel_to_cad"]

    if not output_dir.is_dir():
        raise FileNotFoundError(f"Temporary DXF staging directory does not exist: {output_dir}")
    dxf_path = output_dir / "彩平逆向-可编辑.dxf"
    preview_path = output_dir / "彩平逆向-叠加复核.png"
    report_path = output_dir / "彩平逆向-验收.json"
    for target in (dxf_path, preview_path, report_path):
        if target.exists():
            raise FileExistsError(target)

    document = ezdxf.new("R2013", setup=False)
    units = calibration["units"]
    document.units = UNIT_CODES[units]
    document.header["$INSUNITS"] = UNIT_CODES[units]
    document.header["$PDMODE"] = 3
    document.header["$PDSIZE"] = -1.0
    document.appids.add("LANDSCAPE_REVERSE")
    for layer in sorted({item["layer"] for item in prepared}):
        document.layers.new(layer, dxfattribs={"color": ACI_COLORS[layer]})
    modelspace = document.modelspace()
    index = prepared
    for item in prepared:
        layer = item["layer"]
        metadata = [(1000, item["id"]), (1000, item["class"]), (1000, item["status"])]
        if item.get("path_px"):
            path = [_image_point_to_cad(point, transform) for point in item["path_px"]]
            entity = modelspace.add_lwpolyline(path, close=False, dxfattribs={"layer": layer})
            entity.set_xdata("LANDSCAPE_REVERSE", [(1000, item["id"]), (1000, "open-path"), *metadata[1:]])
            item["entity_count"] = 1
        elif "diameter_px" in item:
            point = _image_point_to_cad(item["center_px"], transform)
            item["diameter_cad"] = item["diameter_px"] * math.sqrt(abs(np.linalg.det(np.asarray(transform)[:, :2])))
            entity = modelspace.add_circle(point, item["diameter_cad"] / 2, dxfattribs={"layer": layer})
            entity.set_xdata("LANDSCAPE_REVERSE", [*metadata, (1000, item["center_basis"])])
            item["entity_count"] = 1
        elif item["class"] == "tree":
            point = _image_point_to_cad(item["center_px"], transform)
            entity = modelspace.add_point(point, dxfattribs={"layer": layer})
            entity.set_xdata("LANDSCAPE_REVERSE", metadata)
            item["entity_count"] = 1
        else:
            transformed = [[_image_point_to_cad(point, transform) for point in ring] for ring in item["loops_px"]]
            fill = item["class"] not in ("site_boundary", "terrain")
            if fill:
                hatch = modelspace.add_hatch(color=ACI_COLORS[layer], dxfattribs={"layer": layer})
                hatch.set_solid_fill(color=ACI_COLORS[layer], style=0)
                hatch.set_xdata("LANDSCAPE_REVERSE", metadata)
            for ring_index, ring in enumerate(transformed):
                if fill:
                    hatch.paths.add_polyline_path(ring, is_closed=True, flags=int(ring_index == 0))
                boundary = modelspace.add_lwpolyline(ring, close=True, dxfattribs={"layer": layer})
                role = "outer-boundary" if ring_index == 0 else f"hole-{ring_index}"
                boundary.set_xdata("LANDSCAPE_REVERSE", [(1000, item["id"]), (1000, role), *metadata[1:]])
            item["entity_count"] = len(transformed) + int(fill)
            item["area_px2"] = Polygon(item["loops_px"][0], item["loops_px"][1:]).area

    native_counts: dict[str, int] = {}
    for item in modelspace:
        native_counts[item.dxftype()] = native_counts.get(item.dxftype(), 0) + 1
    document.saveas(dxf_path)
    reread = ezdxf.readfile(dxf_path)
    problems = reread.audit()
    if problems.errors or problems.fixes:
        raise ValueError(f"Generated DXF failed ezdxf audit: {len(problems.errors)} errors, {len(problems.fixes)} fixes.")
    if len(reread.modelspace()) != sum(native_counts.values()):
        raise ValueError("Generated DXF modelspace entity count changed after file readback.")
    readback_counts: dict[str, int] = {}
    actual_layers: dict[str, int] = {}
    for entity in reread.modelspace():
        readback_counts[entity.dxftype()] = readback_counts.get(entity.dxftype(), 0) + 1
        actual_layers[entity.dxf.layer] = actual_layers.get(entity.dxf.layer, 0) + 1
    if native_counts != readback_counts:
        raise ValueError(f"DXF entity readback counts differ: expected={native_counts}, actual={readback_counts}.")
    geometry_check = _check_geometry(reread, index, calibration, source)
    source.save(preview_path, format="PNG")
    report = {
        "schema_version": project["schema_version"],
        "recognition": recognition,
        "tree_symbol_sources": project.get("tree_symbol_sources", []),
        "source_image": image_path.name,
        "source_image_sha256": source_hash,
        "project_sha256": _file_sha256(project_path),
        "dxf_sha256": _file_sha256(dxf_path),
        "source_image_size_px": [width, height],
        "calibration": calibration,
        "minimum_confidence": minimum_confidence,
        "dxf": dxf_path.name,
        "preview": preview_path.name,
        "object_index": index,
        "segmentation": segmentation_report,
        "totals": {
            "objects": len(index),
            "tree_circles": sum(item["class"] == "tree" and "diameter_px" in item for item in index),
            "shrub_circles": sum(item["class"] == "shrub_ball" for item in index),
            "accepted_objects": sum(item["status"] == "accepted" for item in index),
            "review_only_objects": sum(item["status"] == "review_only" for item in index),
            "semantic_classes": sorted({item["class"] for item in index}),
            "entities_before_readback": native_counts,
            "entities_after_readback": readback_counts,
            "entities_by_layer": actual_layers,
        },
        "verification": {
            "ezdxf_audit_errors": len(problems.errors),
            "ezdxf_audit_fixes": len(problems.fixes),
            "readback_entities_match": True,
            "readback_geometry": geometry_check,
            "native_autocad_verified": False,
            "human_review_completed": False,
        },
        "limitations": [
            "Seed tracing follows connected image colours. The compiler accepts external masks but does not ship, run or train a deep-learning model.",
            "Image color, texture, shadows and tree-canopy extents do not independently establish engineering classes, planting centers, real tree radii or measured dimensions.",
            "Raster geometry reconstruction is a design-base aid; review traceability, dimensions, site topology and native CAD delivery against project sources before relying on it.",
        ],
    }
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "dxf": str(dxf_path),
        "preview": str(preview_path),
        "report": str(report_path),
        "units": units,
        "objects": len(index),
        "accepted": report["totals"]["accepted_objects"],
        "review_only": report["totals"]["review_only_objects"],
        "tree_circles": report["totals"]["tree_circles"],
        "inventory_alerts": {key: recognition[key] for key in ("seen_not_drawn", "uncertain_classes", "count_deltas")} if recognition else None,
        "entities": readback_counts,
        "readback_audit_errors": len(problems.errors),
        "native_autocad_verified": False,
    }


def build_reverse_dxf(
    project_path: Path,
    output_dir: Path,
    *,
    native_verify: bool = False,
    accoreconsole_path: str | None = None,
) -> dict[str, Any]:
    output_dir = output_dir.absolute()
    if output_dir.exists():
        raise FileExistsError(f"Choose a new, non-existing output directory: {output_dir}")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="landscape-reverse-", dir=output_dir.parent) as stage:
        staging_dir = Path(stage)
        result = _build_reverse_dxf_into(project_path, staging_dir)
        report_path = Path(result["report"])
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if native_verify:
            native = _native_verify(Path(result["dxf"]), report, accoreconsole_path)
            if native["layer_entity_counts"] != report["totals"]["entities_by_layer"]:
                raise ValueError(
                    "AutoCAD native entity counts differ from the approved DXF object index: "
                    f"actual={native['layer_entity_counts']}, expected={report['totals']['entities_by_layer']}."
                )
            report["verification"].update({"native_autocad_verified": True, "autocad": native})
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(staging_dir, output_dir)
    for key in ("dxf", "preview", "report"):
        result[key] = str(output_dir / Path(result[key]).name)
    result["native_autocad_verified"] = native_verify
    return result


def create_template(image_path: Path, output_path: Path) -> dict[str, Any]:
    image_path = image_path.resolve()
    if not image_path.is_file():
        raise FileNotFoundError(image_path)
    with Image.open(image_path) as image:
        image.verify()
    with Image.open(image_path) as image:
        width, height = image.size
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        raise FileExistsError(output_path)
    template = {
        "schema_version": "1.1",
        "recognition": recognition_template(),
        "image": {
            "path": image_path.name if output_path.parent.resolve() == image_path.parent else str(image_path),
            "width": width,
            "height": height,
            "sha256": _file_sha256(image_path),
        },
        "calibration": None,
        "audit": {"minimum_confidence": 0.9},
        "objects": [],
        "segmentation": None,
    }
    with output_path.open("x", encoding="utf-8") as stream:
        json.dump(template, stream, ensure_ascii=False, indent=2)
    return template


def main() -> None:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Reviewed reverse-geometry JSON project.")
    parser.add_argument("--output", type=Path, required=True, help="New JSON file for registration/tracing or new folder for DXF export.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--template-from-image", action="store_true", help="Register an image as a hashed JSON project.")
    modes.add_argument("--trace-seeds", action="store_true", help="Extract seed_traces and repeated tree_symbols into editable candidates after landscape interpretation.")
    parser.add_argument("--native-verify", action="store_true", help="Open, AUDIT and count DXF layers in AutoCAD Core Console.")
    parser.add_argument("--accoreconsole", type=Path, help="Explicit AutoCAD Core Console executable.")
    arguments = parser.parse_args()
    if (arguments.template_from_image or arguments.trace_seeds) and arguments.native_verify:
        parser.error("--native-verify requires DXF export mode.")
    if arguments.template_from_image:
        result = create_template(arguments.project, arguments.output)
    elif arguments.trace_seeds:
        result = trace_seeds(arguments.project, arguments.output)
    else:
        result = build_reverse_dxf(
            arguments.project,
            arguments.output,
            native_verify=arguments.native_verify,
            accoreconsole_path=str(arguments.accoreconsole) if arguments.accoreconsole else None,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

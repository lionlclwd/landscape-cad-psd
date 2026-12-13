"""Check landscape interpretation and turn measured plan symbols into candidates."""

from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
from shapely import affinity
from shapely.geometry import LineString, box


PHASES = {
    "frame": ("site_boundary", "building"),
    "circulation": ("road", "access", "parking"),
    "ground": ("paving", "sport", "water", "terrain", "lawn", "planting"),
    "details": ("structure", "pergola", "bench", "steps", "stepping_stone", "tree_pit"),
    "plants": ("shrub_ball", "tree"),
    "unresolved": ("unknown",),
}
STAGE = {category: stage for stage, categories in PHASES.items() for category in categories}


def recognition_template():
    return {
        "scope_px": None,
        "layout": "",
        "excluded_graphics": "",
        "cases": [{"role": role, "code": "", "judgment": ""} for role in ("similar", "contrast")],
        "inventory": {category: {"state": "", "evidence": ""} for category in STAGE if category != "unknown"},
    }


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def check_recognition(project, size):
    if project["schema_version"] == "1.0" and "recognition" not in project:
        if project.get("tree_symbols"):
            raise ValueError("Tree symbol search requires a recognition inventory and scope_px.")
        return None
    record = project.get("recognition")
    if not isinstance(record, dict) or not all(_text(record.get(key)) for key in ("layout", "excluded_graphics")):
        raise ValueError("Complete recognition.layout and excluded_graphics before geometry extraction.")
    scope = record.get("scope_px")
    if (not isinstance(scope, list) or len(scope) != 4 or not all(type(value) is int for value in scope)
            or not (0 <= scope[0] < scope[2] <= size[0] and 0 <= scope[1] < scope[3] <= size[1])):
        raise ValueError("recognition.scope_px must bound the main plan in the registered image.")
    inventory = record.get("inventory")
    if not isinstance(inventory, dict) or set(inventory) != set(STAGE) - {"unknown"}:
        raise ValueError("Complete the landscape inventory from the current image registration template.")
    for category, item in inventory.items():
        if not isinstance(item, dict) or item.get("state") not in ("seen", "absent", "uncertain") or not _text(item.get("evidence")):
            raise ValueError(f"Inventory {category} needs seen, absent or uncertain and source evidence.")
        if "expected_count" in item and (type(item["expected_count"]) is not int or item["expected_count"] < 1 or item["state"] != "seen"):
            raise ValueError(f"Invalid expected_count for {category}.")
    comparisons = record.get("cases")
    if not isinstance(comparisons, list) or not all(isinstance(item, dict) for item in comparisons):
        raise ValueError("Provide similar and contrasting landscape cases.")
    catalog = Path(__file__).resolve().parents[1] / "references" / "landscape-case-study.json"
    cases = {item["code"]: item for item in json.loads(catalog.read_text(encoding="utf-8"))["cases"]}
    resolved = []
    for item in comparisons:
        code = item.get("code")
        if not _text(code) or code not in cases or not _text(item.get("judgment")):
            raise ValueError(f"Supply a reviewed case code and its judgment for the current plan: {code}.")
        resolved.append({**item, "title": cases[code]["title"], "observation": cases[code]["observation"]})
    if (not all(item.get("role") in ("similar", "contrast") for item in resolved)
            or {item["role"] for item in resolved} != {"similar", "contrast"}
            or len({item["code"] for item in resolved}) != len(resolved)):
        raise ValueError("Use distinct similar and contrast cases from the skill catalog.")
    return {**record, "cases": resolved}


def reconcile_inventory(record, objects):
    if record is None:
        return None
    inventory = record["inventory"]
    counts = Counter(item["class"] for item in objects)
    left, top, right, bottom = record["scope_px"]
    for item in objects:
        category = item["class"]
        if category != "unknown":
            state = inventory[category]["state"]
            if state == "absent" or (state == "uncertain" and item["status"] == "accepted"):
                raise ValueError(f"Object {item['id']} conflicts with the {category} inventory.")
        if category in PHASES["plants"] and "diameter_px" not in item:
            raise ValueError(f"Plant {item['id']} requires a measured symbol diameter_px for CIRCLE output.")
        if "center_px" in item:
            column, row = item["center_px"]
            radius = item["diameter_px"] / 2
            points = [(column - radius, row - radius), (column + radius, row + radius)]
        else:
            points = item.get("path_px") or [point for loop in item["loops_px"] for point in loop]
        if any(not (left <= column <= right and top <= row <= bottom) for column, row in points):
            raise ValueError(f"Object {item['id']} outside recognition.scope_px; check insets and cropped symbols.")
    missing = [key for key, item in inventory.items() if item["state"] == "seen" and not counts[key]]
    uncertain = [key for key, item in inventory.items() if item["state"] == "uncertain"]
    differences = {key: counts[key] - item["expected_count"] for key, item in inventory.items()
                   if "expected_count" in item and counts[key] != item["expected_count"]}
    return {
        **record, "drawn_counts": dict(counts), "seen_not_drawn": missing,
        "uncertain_classes": uncertain, "count_deltas": differences,
        "stages": {stage: [item["id"] for item in objects if item["class"] in categories]
                   for stage, categories in PHASES.items()},
        "needs_review": bool(missing or uncertain or differences or any(item["status"] != "accepted" for item in objects)),
    }


def _positive(value, name):
    if type(value) not in (float, int) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive finite number.")
    return value


def parametric_polygon(row):
    parameters = row.get("parameters")
    if not isinstance(parameters, dict) or any(key in row for key in ("loops_px", "path_px", "center_px")):
        raise ValueError("Specify parameters or explicit geometry, not both.")
    if not _text(parameters.get("evidence")):
        raise ValueError("Measured parameters need evidence from this plan.")
    width = _positive(parameters.get("width_px"), "width_px")
    if parameters.get("type") == "rectangle":
        length = _positive(parameters.get("length_px"), "length_px")
        center = np.asarray(parameters.get("center_px"), dtype=float)
        angle = parameters.get("angle_deg", 0.0)
        if center.shape != (2,) or not np.isfinite(center).all() or type(angle) not in (float, int) or not math.isfinite(angle):
            raise ValueError("Rectangle needs center_px and a finite angle_deg.")
        shape = box(-length / 2, -width / 2, length / 2, width / 2)
        shape = affinity.translate(affinity.rotate(shape, angle, origin=(0, 0)), *center)
    elif parameters.get("type") == "corridor":
        axis = np.asarray(parameters.get("axis_px"), dtype=float)
        if axis.ndim != 2 or axis.shape[1] != 2 or len(axis) < 2 or not np.isfinite(axis).all():
            raise ValueError("Corridor needs an axis_px polyline.")
        line = LineString(axis)
        if line.is_closed or not line.is_simple or len(set(line.coords)) != len(axis):
            raise ValueError("Corridor axis must be open, simple and free of duplicate points.")
        shape = line.buffer(width / 2, cap_style="flat", join_style="mitre")
        if shape.interiors or not math.isclose(shape.area, width * line.length, rel_tol=1e-6):
            raise ValueError("Corridor folds onto itself or clips a corner; split at the junction.")
    else:
        raise ValueError("Expected rectangle or corridor parameters.")
    return [list(shape.exterior.coords)[:-1]]


def _sample_disks(image, columns, rows, radius):
    angles = np.arange(48) * (2 * np.pi / 48)
    distances = np.repeat([0.32, 0.6, 0.84], len(angles)) * radius
    columns = np.asarray(columns)[:, None] + distances * np.tile(np.cos(angles), 3)
    rows = np.asarray(rows)[:, None] + distances * np.tile(np.sin(angles), 3)
    return image[rows.astype(int), columns.astype(int)].astype(np.float32)


def _rim_kernel(radius):
    grid = np.arange(-radius - 3, radius + 4, dtype=np.float32)
    distance = np.hypot(grid[:, None], grid) - radius
    rim = np.clip(1.35 - np.abs(distance), 0, 1)
    inner = np.clip(1.3 - np.abs(distance + 2.5), 0, 1)
    outer = np.clip(1.3 - np.abs(distance - 2.5), 0, 1)
    return rim / rim.sum() - 0.65 * inner / inner.sum() - 0.35 * outer / outer.sum()


def match_tree_symbols(source, scope, profiles):
    from scipy import ndimage, signal

    if not isinstance(profiles, list) or not profiles:
        raise ValueError("Provide tree_symbols from visually verified examples in the main plan.")
    left, top, right, bottom = scope
    image = np.asarray(source)
    luminance = image[top:bottom, left:right].mean(axis=2, dtype=np.float32)
    by_radius = {}
    seen = set()
    for profile in profiles:
        if not isinstance(profile, dict) or profile.get("class") not in PHASES["plants"]:
            raise ValueError("Choose tree or shrub_ball after reading the symbol legend.")
        name = profile.get("id")
        if not _text(name) or name in seen or not _text(profile.get("evidence")):
            raise ValueError("Each tree symbol profile needs a unique id and evidence.")
        seen.add(name)
        sample = profile.get("sample_px")
        if not isinstance(sample, list) or len(sample) != 3 or not all(type(value) is int for value in sample):
            raise ValueError("sample_px must be [column, row, radius] in integer pixels.")
        column, row, radius = sample
        limits = profile.get("radius_range_px", [radius, radius])
        if (not isinstance(limits, list) or len(limits) != 2 or not all(type(value) is int for value in limits)
                or not (5 <= limits[0] <= radius <= limits[1] <= min(luminance.shape) / 2)
                or not (left + radius <= column < right - radius and top + radius <= row < bottom - radius)):
            raise ValueError(f"Check {name} sample position and radius_range_px within the main plan.")
        _positive(profile.get("min_rim_contrast"), "min_rim_contrast")
        _positive(profile.get("max_color_error"), "max_color_error")
        margin = radius + 5
        if not (left + margin <= column < right - margin and top + margin <= row < bottom - margin):
            raise ValueError(f"Sample {name} needs five pixels of background around its rim.")
        window = luminance[row - top - margin:row - top + margin + 1, column - left - margin:column - left + margin + 1]
        response = signal.correlate(window, _rim_kernel(radius), mode="valid")
        if response.max() < profile["min_rim_contrast"]:
            raise ValueError(f"Sample {name} has no matching light rim. Recheck its radius or measure it manually.")
        south, east = np.unravel_index(response.argmax(), response.shape)
        fitted = [float(column + east - 2 + 0.5), float(row + south - 2 + 0.5)]
        profile = {**profile, "fitted_sample_px": fitted}
        sample_pixels = _sample_disks(image, [fitted[0]], [fitted[1]], radius)
        for trial in range(limits[0], limits[1] + 1):
            by_radius.setdefault(trial, []).append((profile, sample_pixels))

    hits = []
    for radius, options in by_radius.items():
        response = signal.oaconvolve(luminance, _rim_kernel(radius), mode="same")
        threshold = min(profile["min_rim_contrast"] for profile, _ in options)
        peaks = (response >= threshold) & (ndimage.maximum_filter(response, 7) == response)
        border = radius + 3
        peaks[:border] = peaks[-border:] = False
        peaks[:, :border] = peaks[:, -border:] = False
        rows, columns = np.nonzero(peaks)
        for start in range(0, len(rows), 2048):
            batch_rows = rows[start:start + 2048]
            batch_columns = columns[start:start + 2048]
            pixels = _sample_disks(image, batch_columns + left + 0.5, batch_rows + top + 0.5, radius)
            for profile, reference in options:
                errors = np.abs(pixels - reference).mean(axis=(1, 2))
                contrasts = response[batch_rows, batch_columns]
                for index in np.flatnonzero((errors <= profile["max_color_error"]) & (contrasts >= profile["min_rim_contrast"])):
                    hits.append((float(contrasts[index]), float(errors[index]), int(batch_columns[index]) + left + 0.5,
                                 int(batch_rows[index]) + top + 0.5, radius, profile))
    distinct = []
    cell_size = max(by_radius)
    occupied = {}
    for hit in sorted(hits, key=lambda row: (row[1] - row[0], row[2], row[3])):
        column = int(hit[2] // cell_size)
        row = int(hit[3] // cell_size)
        neighbors = (other for east in range(column - 1, column + 2) for south in range(row - 1, row + 2)
                     for other in occupied.get((east, south), []))
        if any(math.hypot(hit[2] - other[2], hit[3] - other[3]) < 0.7 * max(hit[4], other[4]) for other in neighbors):
            continue
        distinct.append(hit)
        occupied.setdefault((column, row), []).append(hit)
    counts = Counter()
    records = []
    for contrast, error, column, row, radius, profile in sorted(distinct, key=lambda hit: (hit[3], hit[2])):
        name = profile["id"]
        counts[name] += 1
        records.append({
            "id": f"{name}-{counts[name]:03d}", "class": profile["class"], "status": "candidate", "confidence": 0,
            "center_px": [column, row], "center_basis": "symbol", "diameter_px": radius * 2,
            "evidence": profile["evidence"], "attributes": {"profile": name, "fitted_sample_px": profile["fitted_sample_px"],
                                                           "rim_contrast": contrast, "color_error": error},
        })
    return records

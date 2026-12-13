"""Commercial-grade geometry compiler and validator for straight-line + chamfer/fillet modern landscape masterplans."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import tempfile
from pathlib import Path
from typing import Any

import ezdxf
import numpy as np
from shapely import union_all
from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.polygon import orient as orient_polygon
from shapely.ops import unary_union

from outer_shrub_curve import sample_ring

APP_ID = "MODERN_CHAMFER"
EPS = 1e-6
UNIT_TO_METERS = {4: 0.001, 5: 0.01, 6: 1.0}
UNIT_NAME_TO_CODE = {"mm": 4, "cm": 5, "m": 6}

ROLE_LAYERS: dict[str, tuple[str, int]] = {
    "paving_main": ("MC-PAVING-MAIN", 253),
    "paving_ribbon": ("MC-PAVING-RIBBON", 31),
    "paving_accent": ("MC-PAVING-ACCENT", 24),
    "paving_cool": ("MC-PAVING-COOL", 252),
    "red_runner": ("MC-RED-RUNNER", 12),
    "driveway": ("MC-DRIVEWAY", 251),
    "coping": ("MC-COPING", 7),
    "steps": ("MC-STEPS", 251),
    "water": ("MC-WATER", 141),
    "fountain": ("MC-FOUNTAIN", 131),
    "lawn": ("MC-LAWN", 82),
    "bed": ("MC-PLANTING-BED", 94),
    "seat": ("MC-SEAT", 34),
    "tree": ("MC-TREE", 96),
}

CONTEXT_KIND_LAYERS: dict[str, tuple[str, int]] = {
    "road": ("MC-ROAD-CURB", 8),
    "road_island": ("MC-ROAD-ISLAND", 252),
    "context_building": ("MC-CTX-BLDG", 250),
    "context_green": ("MC-CTX-GREEN", 82),
    "skybridge": ("MC-SKYBRIDGE", 9),
}

CIRCULATION_ROLES = frozenset(
    {"paving_main", "paving_ribbon", "paving_accent", "paving_cool", "red_runner", "driveway", "steps"}
)
SOFTSCAPE_ROLES = frozenset({"lawn", "bed"})
PLANAR_ROLES = frozenset(role for role in ROLE_LAYERS if role != "tree")


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def positive_float(value: Any, label: str) -> float:
    require(
        type(value) in (int, float) and math.isfinite(float(value)) and float(value) > 0.0,
        f"{label} 须为正有限数值",
    )
    return float(value)


def non_negative_float(value: Any, label: str) -> float:
    require(
        type(value) in (int, float) and math.isfinite(float(value)) and float(value) >= 0.0,
        f"{label} 须为非负有限数值",
    )
    return float(value)


def normalize_points_2d(raw_points: Any, min_count: int = 3) -> np.ndarray:
    points = np.asarray(raw_points, dtype=float)
    require(
        points.ndim == 2
        and points.shape[1] == 2
        and len(points) >= min_count
        and bool(np.isfinite(points).all()),
        f"坐标点组须为至少 {min_count} 个有限二维点",
    )
    if len(points) > min_count and np.linalg.norm(points[0] - points[-1]) <= EPS:
        points = points[:-1]
    require(len(points) >= min_count, f"去重后顶点不足 {min_count} 个")
    return points


def signed_area_2d(points: np.ndarray) -> float:
    shifted = np.roll(points, -1, axis=0)
    return 0.5 * float(np.sum(points[:, 0] * shifted[:, 1] - shifted[:, 0] * points[:, 1]))


def _unit_vector(delta: np.ndarray, label: str) -> tuple[np.ndarray, float]:
    length = float(np.linalg.norm(delta))
    require(length > 1e-5, f"{label} 存在重合顶点或零长度线段")
    return delta / length, length


def _corner_geometry_params(
    prev_point: np.ndarray,
    vertex: np.ndarray,
    next_point: np.ndarray,
    spec: dict[str, Any],
    vertex_index: int,
) -> dict[str, Any]:
    mode = str(spec.get("mode", "crisp")).strip().lower()
    require(
        mode in ("crisp", "chamfer", "fillet", "chamfer_fillet"),
        f"顶点 {vertex_index} 不支持的倒角模式: {mode}",
    )
    dir_to_prev, _ = _unit_vector(prev_point - vertex, f"顶点 {vertex_index} 入边")
    dir_to_next, _ = _unit_vector(next_point - vertex, f"顶点 {vertex_index} 出边")
    dot_value = max(-1.0, min(1.0, float(np.dot(dir_to_prev, dir_to_next))))
    interior_rad = math.acos(dot_value)
    turn_rad = math.pi - interior_rad
    forward_in = -dir_to_prev
    cross_value = float(forward_in[0] * dir_to_next[1] - forward_in[1] * dir_to_next[0])

    if mode == "crisp" or turn_rad < 1e-4 or interior_rad < 1e-4:
        return {
            "mode": "crisp",
            "setback_in": 0.0,
            "setback_out": 0.0,
            "xyb": [(float(vertex[0]), float(vertex[1]), 0.0)],
            "meta": {
                "vertex_index": vertex_index,
                "mode": "crisp",
                "turn_deg": round(math.degrees(turn_rad), 3),
                "interior_deg": round(math.degrees(interior_rad), 3),
            },
        }

    sign = 1.0 if cross_value >= 0.0 else -1.0

    if mode == "chamfer":
        if "cut_length" in spec:
            cut_length = positive_float(spec["cut_length"], f"顶点 {vertex_index} cut_length")
            setback_in = cut_length / (2.0 * math.sin(interior_rad / 2.0))
            setback_out = setback_in
        elif "d" in spec:
            setback_in = positive_float(spec["d"], f"顶点 {vertex_index} 切角距离 d")
            setback_out = setback_in
        else:
            setback_in = positive_float(spec.get("d1"), f"顶点 {vertex_index} d1")
            setback_out = positive_float(spec.get("d2"), f"顶点 {vertex_index} d2")
        cut_start = vertex + setback_in * dir_to_prev
        cut_end = vertex + setback_out * dir_to_next
        chamfer_vec = cut_end - cut_start
        chamfer_len = float(np.linalg.norm(chamfer_vec))
        chamfer_angle_deg = math.degrees(math.atan2(chamfer_vec[1], chamfer_vec[0])) % 180.0
        return {
            "mode": "chamfer",
            "setback_in": setback_in,
            "setback_out": setback_out,
            "xyb": [
                (float(cut_start[0]), float(cut_start[1]), 0.0),
                (float(cut_end[0]), float(cut_end[1]), 0.0),
            ],
            "meta": {
                "vertex_index": vertex_index,
                "mode": "chamfer",
                "d1_m": round(setback_in, 4),
                "d2_m": round(setback_out, 4),
                "cut_length_m": round(chamfer_len, 4),
                "chamfer_angle_deg": round(chamfer_angle_deg, 3),
                "turn_deg": round(math.degrees(turn_rad), 3),
                "interior_deg": round(math.degrees(interior_rad), 3),
            },
        }

    if mode == "fillet":
        radius = positive_float(spec.get("r"), f"顶点 {vertex_index} 圆角半径 r")
        tangent_setback = radius * math.tan(turn_rad / 2.0)
        tangent_start = vertex + tangent_setback * dir_to_prev
        tangent_end = vertex + tangent_setback * dir_to_next
        bulge = sign * math.tan(turn_rad / 4.0)
        return {
            "mode": "fillet",
            "setback_in": tangent_setback,
            "setback_out": tangent_setback,
            "xyb": [
                (float(tangent_start[0]), float(tangent_start[1]), float(bulge)),
                (float(tangent_end[0]), float(tangent_end[1]), 0.0),
            ],
            "meta": {
                "vertex_index": vertex_index,
                "mode": "fillet",
                "radius_m": round(radius, 4),
                "tangent_setback_m": round(tangent_setback, 4),
                "arc_deg": round(math.degrees(turn_rad), 3),
                "turn_deg": round(math.degrees(turn_rad), 3),
                "interior_deg": round(math.degrees(interior_rad), 3),
            },
        }

    if "cut_length" in spec:
        cut_length = positive_float(spec["cut_length"], f"顶点 {vertex_index} cut_length")
        chamfer_d1 = cut_length / (2.0 * math.sin(interior_rad / 2.0))
        chamfer_d2 = chamfer_d1
    elif "d" in spec:
        chamfer_d1 = positive_float(spec["d"], f"顶点 {vertex_index} 切角距离 d")
        chamfer_d2 = chamfer_d1
    else:
        chamfer_d1 = positive_float(spec.get("d1"), f"顶点 {vertex_index} d1")
        chamfer_d2 = positive_float(spec.get("d2"), f"顶点 {vertex_index} d2")
    micro_radius = positive_float(spec.get("r"), f"顶点 {vertex_index} 微圆角半径 r")
    corner_one = vertex + chamfer_d1 * dir_to_prev
    corner_two = vertex + chamfer_d2 * dir_to_next
    chamfer_dir, chamfer_len = _unit_vector(corner_two - corner_one, f"顶点 {vertex_index} 切角面")
    turn_one = math.acos(max(-1.0, min(1.0, float(np.dot(forward_in, chamfer_dir)))))
    turn_two = math.acos(max(-1.0, min(1.0, float(np.dot(chamfer_dir, dir_to_next)))))
    micro_t1 = micro_radius * math.tan(turn_one / 2.0)
    micro_t2 = micro_radius * math.tan(turn_two / 2.0)
    min_face_m = non_negative_float(spec.get("min_chamfer_face_m", 0.05), "min_chamfer_face_m")
    require(
        micro_t1 + micro_t2 <= chamfer_len - min_face_m,
        f"顶点 {vertex_index} 切角微圆角半径过大，吞没切角直线面（切边 {chamfer_len:.3f} m，双侧切距 {micro_t1 + micro_t2:.3f} m）",
    )
    arc1_start = corner_one - micro_t1 * forward_in
    arc1_end = corner_one + micro_t1 * chamfer_dir
    arc2_start = corner_two - micro_t2 * chamfer_dir
    arc2_end = corner_two + micro_t2 * dir_to_next
    bulge_one = sign * math.tan(turn_one / 4.0)
    bulge_two = sign * math.tan(turn_two / 4.0)
    chamfer_angle_deg = math.degrees(math.atan2(chamfer_dir[1], chamfer_dir[0])) % 180.0
    return {
        "mode": "chamfer_fillet",
        "setback_in": chamfer_d1 + micro_t1,
        "setback_out": chamfer_d2 + micro_t2,
        "xyb": [
            (float(arc1_start[0]), float(arc1_start[1]), float(bulge_one)),
            (float(arc1_end[0]), float(arc1_end[1]), 0.0),
            (float(arc2_start[0]), float(arc2_start[1]), float(bulge_two)),
            (float(arc2_end[0]), float(arc2_end[1]), 0.0),
        ],
        "meta": {
            "vertex_index": vertex_index,
            "mode": "chamfer_fillet",
            "d1_m": round(chamfer_d1, 4),
            "d2_m": round(chamfer_d2, 4),
            "micro_radius_m": round(micro_radius, 4),
            "cut_length_m": round(chamfer_len, 4),
            "remaining_face_m": round(chamfer_len - micro_t1 - micro_t2, 4),
            "chamfer_angle_deg": round(chamfer_angle_deg, 3),
            "turn_deg": round(math.degrees(turn_rad), 3),
            "interior_deg": round(math.degrees(interior_rad), 3),
        },
    }


def apply_corners(
    raw_points: Any,
    *,
    default_corner: dict[str, Any] | None = None,
    vertex_overrides: dict[str | int, dict[str, Any]] | None = None,
    closed: bool = True,
    min_straight_m: float = 0.05,
    enforce_ccw: bool = True,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    points = normalize_points_2d(raw_points, min_count=3 if closed else 2)
    reversed_order = False
    if closed and enforce_ccw and signed_area_2d(points) < 0.0:
        points = points[::-1].copy()
        reversed_order = True

    count = len(points)
    base_spec = dict(default_corner or {"mode": "crisp"})
    if reversed_order and "d1" in base_spec and "d2" in base_spec:
        base_spec["d1"], base_spec["d2"] = base_spec["d2"], base_spec["d1"]
    overrides: dict[int, dict[str, Any]] = {}
    for raw_key, value in (vertex_overrides or {}).items():
        idx = int(raw_key)
        require(0 <= idx < count, f"倒角顶点索引越界: {idx}")
        mapped = (count - 1 - idx) if reversed_order else idx
        item_spec = dict(value)
        if reversed_order and "d1" in item_spec and "d2" in item_spec:
            item_spec["d1"], item_spec["d2"] = item_spec["d2"], item_spec["d1"]
        overrides[mapped] = item_spec

    records: list[dict[str, Any]] = []
    for index in range(count):
        if not closed and (index == 0 or index == count - 1):
            records.append(
                {
                    "mode": "crisp",
                    "setback_in": 0.0,
                    "setback_out": 0.0,
                    "xyb": [(float(points[index][0]), float(points[index][1]), 0.0)],
                    "meta": {"vertex_index": index, "mode": "endpoint"},
                }
            )
            continue
        prev_point = points[(index - 1) % count]
        next_point = points[(index + 1) % count]
        spec = overrides.get(index, base_spec)
        records.append(_corner_geometry_params(prev_point, points[index], next_point, spec, index))

    edge_count = count if closed else count - 1
    for edge_index in range(edge_count):
        next_index = (edge_index + 1) % count
        edge_len = float(np.linalg.norm(points[next_index] - points[edge_index]))
        used = records[edge_index]["setback_out"] + records[next_index]["setback_in"]
        require(
            used <= edge_len - min_straight_m + 1e-9,
            f"边 {edge_index}->{next_index} 长度仅 {edge_len:.3f} m，双端倒角退距之和 {used:.3f} m 超限（须保留至少 {min_straight_m:.3f} m 直线段）",
        )

    output_xyb: list[tuple[float, float, float]] = []
    corner_meta: list[dict[str, Any]] = []
    for record in records:
        corner_meta.append(record["meta"])
        for entry in record["xyb"]:
            if output_xyb:
                prev_x, prev_y, prev_b = output_xyb[-1]
                if math.hypot(entry[0] - prev_x, entry[1] - prev_y) <= 1e-7 and abs(prev_b) <= 1e-9:
                    output_xyb[-1] = entry
                    continue
            output_xyb.append(entry)
    if closed and len(output_xyb) >= 2:
        first_x, first_y, _ = output_xyb[0]
        last_x, last_y, last_b = output_xyb[-1]
        if math.hypot(first_x - last_x, first_y - last_y) <= 1e-7 and abs(last_b) <= 1e-9:
            output_xyb.pop()

    xyb_array = np.asarray(output_xyb, dtype=float)
    require(len(xyb_array) >= (3 if closed else 2), "倒角后有效顶点数不足")
    return xyb_array, corner_meta


def xyb_to_polygon(xyb: np.ndarray, tolerance: float = 0.0001) -> Polygon:
    require(xyb.ndim == 2 and xyb.shape[1] == 3 and len(xyb) >= 3, "闭合轮廓须为 N×3 xyb 数组")
    require(bool(np.isfinite(xyb).all()), "轮廓包含非法浮点值")
    deltas = np.linalg.norm(np.roll(xyb[:, :2], -1, axis=0) - xyb[:, :2], axis=1)
    require(float(np.min(deltas)) > 1e-7, "轮廓存在零长度边或重复顶点")
    sampled = sample_ring(xyb, tolerance)
    poly = Polygon(sampled)
    require(poly.is_valid and not poly.is_empty and poly.area > EPS, "轮廓自交或无有效面积")
    return poly


def _line_intersection_2d(
    point_a: np.ndarray,
    dir_a: np.ndarray,
    point_b: np.ndarray,
    dir_b: np.ndarray,
) -> np.ndarray:
    denom = float(dir_a[0] * dir_b[1] - dir_a[1] * dir_b[0])
    require(abs(denom) > 1e-8, "相邻平行或反平行折边无法求斜接交点")
    diff = point_b - point_a
    param_t = float(diff[0] * dir_b[1] - diff[1] * dir_b[0]) / denom
    return point_a + param_t * dir_a


def _offset_open_polyline_miter(axis: np.ndarray, signed_offset: float, max_miter_ratio: float = 3.5) -> np.ndarray:
    count = len(axis)
    seg_dirs: list[np.ndarray] = []
    seg_normals: list[np.ndarray] = []
    for index in range(count - 1):
        unit_dir, _ = _unit_vector(axis[index + 1] - axis[index], f"折带中心线段 {index}")
        left_normal = np.array([-unit_dir[1], unit_dir[0]], dtype=float)
        seg_dirs.append(unit_dir)
        seg_normals.append(left_normal)

    result = [axis[0] + signed_offset * seg_normals[0]]
    for index in range(1, count - 1):
        dir_prev = seg_dirs[index - 1]
        dir_next = seg_dirs[index]
        dot_val = max(-1.0, min(1.0, float(np.dot(dir_prev, dir_next))))
        turn_rad = math.acos(dot_val)
        if turn_rad < 1e-6:
            result.append(axis[index] + signed_offset * seg_normals[index])
            continue
        miter_scale = 1.0 / math.cos(turn_rad / 2.0)
        require(
            miter_scale <= max_miter_ratio,
            f"折带拐点 {index} 转角过急（{math.degrees(turn_rad):.1f}°），斜接尖角超限，请先用斜切或圆弧过渡",
        )
        point_a = axis[index] + signed_offset * seg_normals[index - 1]
        point_b = axis[index] + signed_offset * seg_normals[index]
        result.append(_line_intersection_2d(point_a, dir_prev, point_b, dir_next))
    result.append(axis[-1] + signed_offset * seg_normals[-1])
    return np.asarray(result, dtype=float)


def build_ribbon_xyb(
    axis_m: Any,
    *,
    width_m: float | None = None,
    left_offset_m: float | None = None,
    right_offset_m: float | None = None,
    bend_mode: str = "miter",
    bend_radii_m: dict[str | int, float] | float | None = None,
    bend_chamfers_m: dict[str | int, float | dict[str, Any]] | float | None = None,
    min_straight_m: float = 0.05,
    traffic_mode: str = "pedestrian",
    min_inner_radius_m: float | None = None,
) -> tuple[np.ndarray, list[dict[str, Any]]]:
    axis = normalize_points_2d(axis_m, min_count=2)
    if left_offset_m is not None or right_offset_m is not None:
        require(left_offset_m is not None and right_offset_m is not None, "自定义偏移折带须同时提供 left_offset_m 与 right_offset_m")
        left_val = float(left_offset_m)
        right_val = float(right_offset_m)
        require(left_val > right_val + 1e-4, "left_offset_m 须严格大于 right_offset_m")
    else:
        half_width = positive_float(width_m, "折带宽度 width_m") / 2.0
        left_val = half_width
        right_val = -half_width

    mode = bend_mode.strip().lower()
    require(mode in ("miter", "chamfer", "fillet"), f"折带转角模式须为 miter、chamfer 或 fillet，收到: {mode}")
    traffic = str(traffic_mode or "pedestrian").strip().lower()
    require(traffic in ("pedestrian", "vehicle", "fire"), f"不支持的通行类型 traffic_mode: {traffic}")
    if traffic in ("vehicle", "fire") and len(axis) > 2:
        require(
            mode == "fillet",
            f"车行/消防折带（{traffic}）禁止使用 {mode} 折角或斜切，必须采用同心圆弧 fillet",
        )
    default_min_inner = 9.0 if traffic == "fire" else (6.0 if traffic == "vehicle" else 0.05)
    required_inner_r = positive_float(min_inner_radius_m, "min_inner_radius_m") if min_inner_radius_m is not None else default_min_inner

    left_pts = _offset_open_polyline_miter(axis, left_val)
    right_pts = _offset_open_polyline_miter(axis, right_val)

    for index in range(len(axis) - 1):
        axis_dir, _ = _unit_vector(axis[index + 1] - axis[index], f"中心线段 {index}")
        left_proj = float(np.dot(left_pts[index + 1] - left_pts[index], axis_dir))
        right_proj = float(np.dot(right_pts[index + 1] - right_pts[index], axis_dir))
        require(
            left_proj > min_straight_m and right_proj > min_straight_m,
            f"折带第 {index} 段宽度过大或过短，内侧边退化反转（左长 {left_proj:.3f} m，右长 {right_proj:.3f} m）",
        )

    if mode == "miter":
        ring_pts = np.vstack((right_pts, left_pts[::-1]))
        xyb = np.column_stack((ring_pts, np.zeros(len(ring_pts), dtype=float)))
        corners = []
        for index in range(1, len(axis) - 1):
            dir_prev, _ = _unit_vector(axis[index] - axis[index - 1], "prev")
            dir_next, _ = _unit_vector(axis[index + 1] - axis[index], "next")
            turn_deg = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(dir_prev, dir_next))))))
            corners.append({"vertex_index": index, "mode": "ribbon_miter", "turn_deg": round(turn_deg, 3)})
        return xyb, corners

    if mode == "chamfer":
        chamfer_map: dict[int, float | dict[str, Any]] = {}
        if isinstance(bend_chamfers_m, (int, float)):
            for index in range(1, len(axis) - 1):
                chamfer_map[index] = float(bend_chamfers_m)
        elif isinstance(bend_chamfers_m, dict):
            for raw_key, raw_val in bend_chamfers_m.items():
                chamfer_map[int(raw_key)] = raw_val
        require(len(axis) <= 2 or bool(chamfer_map), "chamfer 模式折带须指定 bend_chamfers_m")

        width_total = left_val - right_val
        right_overrides: dict[int, dict[str, Any]] = {}
        left_overrides: dict[int, dict[str, Any]] = {}
        chamfer_meta: list[dict[str, Any]] = []
        for index in range(1, len(axis) - 1):
            if index not in chamfer_map:
                continue
            dir_prev, _ = _unit_vector(axis[index] - axis[index - 1], "prev")
            dir_next, _ = _unit_vector(axis[index + 1] - axis[index], "next")
            cross_val = float(dir_prev[0] * dir_next[1] - dir_prev[1] * dir_next[0])
            if abs(cross_val) < 1e-8:
                continue
            dot_val = max(-1.0, min(1.0, float(np.dot(dir_prev, dir_next))))
            turn_rad = math.acos(dot_val)
            coeff = math.tan(turn_rad / 4.0) / math.cos(turn_rad / 2.0)
            spec_val = chamfer_map[index]
            if isinstance(spec_val, dict):
                if "d_inner" in spec_val:
                    d_inner = non_negative_float(spec_val["d_inner"], f"bend_chamfers_m[{index}].d_inner")
                    if cross_val > 0.0:
                        d_left = d_inner
                        d_right = d_inner + width_total * coeff
                    else:
                        d_right = d_inner
                        d_left = d_inner + width_total * coeff
                else:
                    d_center = non_negative_float(spec_val.get("d_center"), f"bend_chamfers_m[{index}].d_center")
                    if cross_val > 0.0:
                        d_left = d_center - left_val * coeff
                        d_right = d_center - right_val * coeff
                    else:
                        d_left = d_center + left_val * coeff
                        d_right = d_center + right_val * coeff
            else:
                d_center = non_negative_float(spec_val, f"bend_chamfers_m[{index}]")
                if cross_val > 0.0:
                    d_left = d_center - left_val * coeff
                    d_right = d_center - right_val * coeff
                else:
                    d_left = d_center + left_val * coeff
                    d_right = d_center + right_val * coeff
            require(
                d_left >= -1e-6 and d_right >= -1e-6,
                f"折带拐点 {index} 等宽斜切退距不足，无法保持净宽 {width_total:.3f} m（左退距 {d_left:.3f} m，右退距 {d_right:.3f} m）",
            )
            if d_left > 1e-5:
                left_overrides[index] = {"mode": "chamfer", "d": d_left}
            if d_right > 1e-5:
                right_overrides[index] = {"mode": "chamfer", "d": d_right}
            chamfer_meta.append(
                {
                    "vertex_index": index,
                    "mode": "equal_width_chamfer",
                    "left_d_m": round(max(0.0, d_left), 4),
                    "right_d_m": round(max(0.0, d_right), 4),
                    "width_m": round(width_total, 4),
                    "turn_deg": round(math.degrees(turn_rad), 3),
                }
            )

        right_xyb, _ = apply_corners(
            right_pts,
            default_corner={"mode": "crisp"},
            vertex_overrides=right_overrides,
            closed=False,
            min_straight_m=min_straight_m,
            enforce_ccw=False,
        )
        left_xyb, _ = apply_corners(
            left_pts,
            default_corner={"mode": "crisp"},
            vertex_overrides=left_overrides,
            closed=False,
            min_straight_m=min_straight_m,
            enforce_ccw=False,
        )
        left_rev = np.zeros_like(left_xyb)
        left_rev[:, :2] = left_xyb[::-1, :2]
        combined = np.vstack((right_xyb, left_rev))
        return combined, chamfer_meta

    radius_map: dict[int, float] = {}
    if isinstance(bend_radii_m, (int, float)):
        for index in range(1, len(axis) - 1):
            radius_map[index] = positive_float(bend_radii_m, "bend_radii_m")
    elif isinstance(bend_radii_m, dict):
        for raw_key, raw_rad in bend_radii_m.items():
            radius_map[int(raw_key)] = positive_float(raw_rad, f"bend_radii_m[{raw_key}]")
    require(len(axis) <= 2 or bool(radius_map), "fillet 模式折带须指定 bend_radii_m")

    right_overrides: dict[int, dict[str, Any]] = {}
    left_overrides: dict[int, dict[str, Any]] = {}
    concentric_meta: list[dict[str, Any]] = []
    for index in range(1, len(axis) - 1):
        if index not in radius_map:
            continue
        center_radius = radius_map[index]
        dir_prev, _ = _unit_vector(axis[index] - axis[index - 1], "prev")
        dir_next, _ = _unit_vector(axis[index + 1] - axis[index], "next")
        cross_val = float(dir_prev[0] * dir_next[1] - dir_prev[1] * dir_next[0])
        if abs(cross_val) < 1e-8:
            continue
        if cross_val > 0.0:
            left_radius = center_radius - left_val
            right_radius = center_radius - right_val
        else:
            left_radius = center_radius + left_val
            right_radius = center_radius + right_val
        require(
            left_radius >= required_inner_r - 1e-6 and right_radius >= required_inner_r - 1e-6,
            f"折带拐点 {index} 同心圆角内半径不足（要求 >= {required_inner_r:.2f} m，R_center={center_radius:.3f} m，左={left_radius:.3f} m，右={right_radius:.3f} m）",
        )
        right_overrides[index] = {"mode": "fillet", "r": right_radius}
        left_overrides[index] = {"mode": "fillet", "r": left_radius}
        concentric_meta.append(
            {
                "vertex_index": index,
                "mode": "concentric_fillet",
                "center_radius_m": round(center_radius, 4),
                "left_radius_m": round(left_radius, 4),
                "right_radius_m": round(right_radius, 4),
                "width_m": round(left_val - right_val, 4),
            }
        )

    right_xyb, _ = apply_corners(
        right_pts,
        default_corner={"mode": "crisp"},
        vertex_overrides=right_overrides,
        closed=False,
        min_straight_m=min_straight_m,
        enforce_ccw=False,
    )
    left_xyb, _ = apply_corners(
        left_pts,
        default_corner={"mode": "crisp"},
        vertex_overrides=left_overrides,
        closed=False,
        min_straight_m=min_straight_m,
        enforce_ccw=False,
    )
    left_rev = np.zeros_like(left_xyb)
    left_rev[:, :2] = left_xyb[::-1, :2]
    for idx in range(len(left_xyb) - 1):
        left_rev[idx, 2] = -left_xyb[len(left_xyb) - 2 - idx, 2]
    left_rev[-1, 2] = 0.0

    combined = np.vstack((right_xyb, left_rev))
    return combined, concentric_meta


def build_ring_xyb(
    center_m: Any,
    outer_radius_m: float,
    inner_radius_m: float,
) -> tuple[list[np.ndarray], Polygon]:
    """Build exact analytical concentric annulus (two 2-vertex bulge=±1 full-circle LWPOLYLINE loops)."""
    require(len(center_m) == 2, "ring 圆心须为二维坐标 [x, y]")
    cx, cy = float(center_m[0]), float(center_m[1])
    ro = positive_float(outer_radius_m, "outer_radius_m")
    ri = positive_float(inner_radius_m, "inner_radius_m")
    require(ro > ri + 0.05, f"ring 外径 {ro:.3f} m 须大于内径 {ri:.3f} m 至少 0.05 m")
    outer_xyb = np.array(
        [[cx + ro, cy, 1.0], [cx - ro, cy, 1.0]],
        dtype=float,
    )
    inner_xyb = np.array(
        [[cx + ri, cy, -1.0], [cx - ri, cy, -1.0]],
        dtype=float,
    )
    poly = Point(cx, cy).buffer(ro, quad_segs=128).difference(Point(cx, cy).buffer(ri, quad_segs=128))
    require(poly.is_valid and not poly.is_empty and poly.area > EPS, "解析圆环面积无效")
    return [outer_xyb, inner_xyb], poly


def inset_xyb_exact(outer_xyb: np.ndarray, inset_m: float) -> np.ndarray:
    """Analytical inward offset of a CCW xyb polygon composed of straight segments and tangent circular fillets."""
    require(inset_m > 0.0, "内偏压顶宽须为正数")
    outer_poly = xyb_to_polygon(outer_xyb)
    if signed_area_2d(np.asarray(outer_poly.exterior.coords[:-1])) < 0.0:
        raise ValueError("内偏要求外轮廓按逆时针方向组织")

    count = len(outer_xyb)
    segments_info: list[dict[str, Any]] = []
    for index in range(count):
        p_start = outer_xyb[index, :2]
        p_end = outer_xyb[(index + 1) % count, :2]
        bulge = float(outer_xyb[index, 2])
        if abs(bulge) <= 1e-8:
            unit_dir, seg_len = _unit_vector(p_end - p_start, f"外缘直线段 {index}")
            inward_normal = np.array([-unit_dir[1], unit_dir[0]], dtype=float)
            segments_info.append(
                {
                    "kind": "line",
                    "start": p_start + inset_m * inward_normal,
                    "end": p_end + inset_m * inward_normal,
                    "dir": unit_dir,
                    "length": seg_len,
                }
            )
        else:
            chord_vec = p_end - p_start
            chord_len = float(np.linalg.norm(chord_vec))
            theta = 4.0 * math.atan(abs(bulge))
            radius = chord_len / (2.0 * math.sin(theta / 2.0))
            midpoint = 0.5 * (p_start + p_end)
            chord_dir = chord_vec / chord_len
            left_perp = np.array([-chord_dir[1], chord_dir[0]], dtype=float)
            center_dist = radius * math.cos(theta / 2.0)
            sign = 1.0 if bulge > 0.0 else -1.0
            center = midpoint + sign * center_dist * left_perp
            new_radius = radius - inset_m if bulge > 0.0 else radius + inset_m
            segments_info.append(
                {
                    "kind": "arc",
                    "center": center,
                    "radius": radius,
                    "new_radius": new_radius,
                    "bulge": bulge,
                    "angle_start": math.atan2(p_start[1] - center[1], p_start[0] - center[0]),
                    "angle_end": math.atan2(p_end[1] - center[1], p_end[0] - center[0]),
                }
            )

    new_vertices: list[tuple[float, float, float]] = []
    seg_count = len(segments_info)
    for index in range(seg_count):
        curr = segments_info[index]
        prev = segments_info[(index - 1) % seg_count]
        if curr["kind"] == "line":
            if prev["kind"] == "line":
                corner_pt = _line_intersection_2d(prev["start"], prev["dir"], curr["start"], curr["dir"])
                new_vertices.append((float(corner_pt[0]), float(corner_pt[1]), 0.0))
            elif prev["kind"] == "arc" and prev["new_radius"] <= 1e-4:
                prev_line = segments_info[(index - 2) % seg_count]
                require(prev_line["kind"] == "line", "过小微圆角相邻段须为直线")
                corner_pt = _line_intersection_2d(prev_line["start"], prev_line["dir"], curr["start"], curr["dir"])
                new_vertices.append((float(corner_pt[0]), float(corner_pt[1]), 0.0))
        else:
            if curr["new_radius"] <= 1e-4:
                continue
            center = curr["center"]
            rad = curr["new_radius"]
            a_start = curr["angle_start"]
            a_end = curr["angle_end"]
            pt_start = center + rad * np.array([math.cos(a_start), math.sin(a_start)], dtype=float)
            pt_end = center + rad * np.array([math.cos(a_end), math.sin(a_end)], dtype=float)
            new_vertices.append((float(pt_start[0]), float(pt_start[1]), float(curr["bulge"])))
            new_vertices.append((float(pt_end[0]), float(pt_end[1]), 0.0))

    cleaned: list[tuple[float, float, float]] = []
    for entry in new_vertices:
        if cleaned:
            prev_x, prev_y, prev_b = cleaned[-1]
            if math.hypot(entry[0] - prev_x, entry[1] - prev_y) <= 1e-6 and abs(prev_b) <= 1e-9:
                cleaned[-1] = entry
                continue
        cleaned.append(entry)
    if len(cleaned) >= 2:
        fx, fy, _ = cleaned[0]
        lx, ly, lb = cleaned[-1]
        if math.hypot(fx - lx, fy - ly) <= 1e-6 and abs(lb) <= 1e-9:
            cleaned.pop()

    inner_xyb = np.asarray(cleaned, dtype=float)
    inner_poly = xyb_to_polygon(inner_xyb)
    require(outer_poly.buffer(1e-5).covers(inner_poly), "内偏压顶轮廓越出绿岛外边界")
    expected = outer_poly.buffer(-inset_m, join_style="mitre", quad_segs=64)
    require(not expected.is_empty and expected.area > EPS, "绿岛过窄，扣除压顶后无有效种植面")
    sym_diff = inner_poly.symmetric_difference(expected).area
    require(sym_diff <= max(0.02, 0.015 * expected.area), f"内偏解析轮廓与几何腐蚀偏差过大: {sym_diff:.4f} m²")
    return inner_xyb


def audit_polygon_angles_and_tangency(
    xyb: np.ndarray,
    *,
    angle_family_deg: list[float] | None = None,
    angle_tolerance_deg: float = 2.0,
) -> dict[str, Any]:
    count = len(xyb)
    straight_angles: list[float] = []
    out_of_family: list[dict[str, Any]] = []
    interior_angles: list[float] = []
    fillet_arcs: list[dict[str, Any]] = []
    max_tangency_error_deg = 0.0

    def _edge_tangents(edge_index: int) -> tuple[np.ndarray, np.ndarray, float, float]:
        p0 = xyb[edge_index, :2]
        p1 = xyb[(edge_index + 1) % count, :2]
        bulge = float(xyb[edge_index, 2])
        vec = p1 - p0
        length = float(np.linalg.norm(vec))
        unit = vec / length
        if abs(bulge) <= 1e-8:
            return unit, unit, length, 0.0
        half_delta = 2.0 * math.atan(bulge)
        cos_a, sin_a = math.cos(-half_delta), math.sin(-half_delta)
        start_tan = np.array([cos_a * unit[0] - sin_a * unit[1], sin_a * unit[0] + cos_a * unit[1]], dtype=float)
        cos_b, sin_b = math.cos(half_delta), math.sin(half_delta)
        end_tan = np.array([cos_b * unit[0] - sin_b * unit[1], sin_b * unit[0] + cos_b * unit[1]], dtype=float)
        return start_tan, end_tan, length, abs(2.0 * half_delta)

    tangents = [_edge_tangents(index) for index in range(count)]
    orientation_sign = 1.0 if signed_area_2d(sample_ring(xyb, 0.005)) >= 0.0 else -1.0
    for index in range(count):
        start_tan, _, chord_len, arc_rad = tangents[index]
        bulge = float(xyb[index, 2])
        if abs(bulge) <= 1e-8:
            heading_deg = math.degrees(math.atan2(start_tan[1], start_tan[0])) % 180.0
            straight_angles.append(round(heading_deg, 3))
            if angle_family_deg:
                min_diff = min(
                    min(abs(heading_deg - (target % 180.0)), 180.0 - abs(heading_deg - (target % 180.0)))
                    for target in angle_family_deg
                )
                if min_diff > angle_tolerance_deg:
                    out_of_family.append(
                        {
                            "edge_index": index,
                            "angle_deg": round(heading_deg, 3),
                            "length_m": round(chord_len, 3),
                            "deviation_deg": round(min_diff, 3),
                        }
                    )
        else:
            radius = chord_len / (2.0 * math.sin(arc_rad / 2.0))
            prev_end_tan = tangents[(index - 1) % count][1]
            next_start_tan = tangents[(index + 1) % count][0]
            arc_start_tan = tangents[index][0]
            arc_end_tan = tangents[index][1]
            err_in = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(prev_end_tan, arc_start_tan))))))
            err_out = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(arc_end_tan, next_start_tan))))))
            max_tangency_error_deg = max(max_tangency_error_deg, err_in, err_out)
            fillet_arcs.append(
                {
                    "edge_index": index,
                    "radius_m": round(radius, 4),
                    "arc_deg": round(math.degrees(arc_rad), 3),
                    "tangency_error_deg": round(max(err_in, err_out), 4),
                }
            )

        prev_end = tangents[(index - 1) % count][1]
        curr_start = tangents[index][0]
        turn_rad = math.acos(max(-1.0, min(1.0, float(np.dot(prev_end, curr_start)))))
        if turn_rad > 1e-3:
            cross_turn = float(prev_end[0] * curr_start[1] - prev_end[1] * curr_start[0]) * orientation_sign
            if cross_turn >= 0.0:
                interior_deg = 180.0 - math.degrees(turn_rad)
            else:
                interior_deg = 180.0 + math.degrees(turn_rad)
            interior_angles.append(round(interior_deg, 3))

    return {
        "straight_edge_count": len(straight_angles),
        "fillet_arc_count": len(fillet_arcs),
        "fillet_arcs": fillet_arcs,
        "max_tangency_error_deg": round(max_tangency_error_deg, 4),
        "min_interior_angle_deg": min(interior_angles) if interior_angles else 180.0,
        "interior_angles_deg": interior_angles,
        "out_of_family_edges": out_of_family,
    }


def generate_paving_seams(
    polygon: Polygon,
    *,
    angle_deg: float,
    pitch_m: float,
    length_m: float,
    border_width_m: float = 0.0,
    stagger: bool = True,
    strict_sliver_check: bool = False,
) -> dict[str, Any]:
    """Generate orthogonal paving joint lines aligned to spine angle and audit oblique edge slivers."""
    pitch = positive_float(pitch_m, "pitch_m")
    length = positive_float(length_m, "length_m")
    border = non_negative_float(border_width_m, "border_width_m")
    target = polygon.buffer(-border, join_style="mitre") if border > 0.0 else polygon
    if target.is_empty:
        return {"lines": [], "sliver_count": 0, "border_absorbed": border >= 0.3, "joint_count": 0}

    theta = math.radians(angle_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    rot_to_local = np.array([[cos_t, sin_t], [-sin_t, cos_t]], dtype=float)
    rot_to_world = rot_to_local.T

    bounds_pts = np.asarray(target.envelope.exterior.coords, dtype=float)
    local_pts = bounds_pts @ rot_to_local.T
    min_u, min_v = float(local_pts[:, 0].min()), float(local_pts[:, 1].min())
    max_u, max_v = float(local_pts[:, 0].max()), float(local_pts[:, 1].max())

    joint_lines: list[LineString] = []
    sliver_count = 0
    cross_sliver_threshold = pitch / 3.0
    length_sliver_threshold = length / 3.0
    if border > 0.0:
        for border_seg in _extract_lines(target.boundary):
            coords = list(border_seg.coords)
            for seg_idx in range(len(coords) - 1):
                seg_line = LineString([coords[seg_idx], coords[seg_idx + 1]])
                if seg_line.length > 0.02:
                    joint_lines.append(seg_line)

    row_index = 0
    v_pos = min_v + pitch
    while v_pos - pitch < max_v - 1e-4:
        if v_pos < max_v - 1e-4:
            p0 = np.array([min_u - 1.0, v_pos]) @ rot_to_world.T
            p1 = np.array([max_u + 1.0, v_pos]) @ rot_to_world.T
            clipped = LineString([p0, p1]).intersection(target)
            for seg in _extract_lines(clipped):
                if seg.length > 0.05:
                    joint_lines.append(seg)
                    if seg.length < length_sliver_threshold and border < 0.2:
                        sliver_count += 1
        u_offset = (length / 2.0) if (stagger and row_index % 2 == 1) else 0.0
        u_pos = min_u + u_offset
        row_cross_u: list[float] = []
        while u_pos < max_u - 1e-4:
            q0 = np.array([u_pos, v_pos - pitch]) @ rot_to_world.T
            q1 = np.array([u_pos, v_pos]) @ rot_to_world.T
            cross_clipped = LineString([q0, q1]).intersection(target)
            for seg in _extract_lines(cross_clipped):
                if seg.length > 0.05:
                    joint_lines.append(seg)
                    row_cross_u.append(u_pos)
                    if seg.length < cross_sliver_threshold and border < 0.2:
                        sliver_count += 1
            u_pos += length
        if border < 0.2:
            v_mid = min(v_pos - 0.5 * pitch, max_v - 1e-3)
            if v_mid > min_v + 1e-3:
                m0 = np.array([min_u - 1.0, v_mid]) @ rot_to_world.T
                m1 = np.array([max_u + 1.0, v_mid]) @ rot_to_world.T
                mid_clipped = LineString([m0, m1]).intersection(target)
                for seg in _extract_lines(mid_clipped):
                    if seg.length <= 0.05:
                        continue
                    seg_local = np.asarray(seg.coords, dtype=float) @ rot_to_local.T
                    u_start, u_end = float(seg_local[:, 0].min()), float(seg_local[:, 0].max())
                    inside_u = [u for u in row_cross_u if u_start + 1e-4 < u < u_end - 1e-4]
                    if inside_u:
                        if 0.05 < (inside_u[0] - u_start) < length_sliver_threshold:
                            sliver_count += 1
                        if 0.05 < (u_end - inside_u[-1]) < length_sliver_threshold:
                            sliver_count += 1
                    elif 0.05 < (u_end - u_start) < length_sliver_threshold:
                        sliver_count += 1
        v_pos += pitch
        row_index += 1

    if strict_sliver_check and border < 0.2:
        require(
            sliver_count == 0,
            f"斜交/异形边界产生 {sliver_count} 处窄于 1/3 模数的碎砖，请加设 >= 0.25 m 整条收边带或调整模数基准",
        )

    return {
        "lines": joint_lines,
        "joint_count": len(joint_lines),
        "sliver_count": sliver_count,
        "border_absorbed": border >= 0.2,
        "module_m": [pitch, length],
        "angle_deg": angle_deg,
    }


def generate_step_treads(
    polygon: Polygon,
    *,
    direction_deg: float,
    tread_depth_m: float,
    landing_every_n: int = 0,
    landing_depth_m: float = 0.0,
    inset_m: float = 0.02,
) -> list[LineString]:
    """Generate CAD riser lines across a steps polygon perpendicular to ascent direction_deg."""
    tread = positive_float(tread_depth_m, "tread_depth_m")
    inset = non_negative_float(inset_m, "inset_m")
    target = polygon.buffer(-inset, join_style="mitre") if inset > 0.0 else polygon
    if target.is_empty:
        return []
    theta = math.radians(direction_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    rot_to_local = np.array([[cos_t, sin_t], [-sin_t, cos_t]], dtype=float)
    rot_to_world = rot_to_local.T
    bounds_pts = np.asarray(target.envelope.exterior.coords, dtype=float)
    local_pts = bounds_pts @ rot_to_local.T
    min_u, max_u = float(local_pts[:, 0].min()), float(local_pts[:, 0].max())
    min_v, max_v = float(local_pts[:, 1].min()), float(local_pts[:, 1].max())

    risers: list[LineString] = []
    u_pos = min_u + tread
    step_idx = 1
    while u_pos < max_u - 0.05:
        p0 = np.array([u_pos, min_v - 1.0]) @ rot_to_world.T
        p1 = np.array([u_pos, max_v + 1.0]) @ rot_to_world.T
        clipped = LineString([p0, p1]).intersection(target)
        for seg in _extract_lines(clipped):
            if seg.length > 0.05:
                risers.append(seg)
        if landing_every_n > 0 and landing_depth_m > tread and step_idx % landing_every_n == 0:
            u_pos += float(landing_depth_m)
        else:
            u_pos += tread
        step_idx += 1
    return risers


def _extract_lines(geom: Any) -> list[LineString]:
    if geom.is_empty:
        return []
    if isinstance(geom, LineString):
        return [geom]
    if hasattr(geom, "geoms"):
        out: list[LineString] = []
        for sub in geom.geoms:
            out.extend(_extract_lines(sub))
        return out
    return []


def _extract_polygons(geom: Any) -> list[Polygon]:
    if geom.is_empty:
        return []
    if isinstance(geom, Polygon):
        return [geom] if geom.area > EPS else []
    if hasattr(geom, "geoms"):
        out: list[Polygon] = []
        for sub in geom.geoms:
            out.extend(_extract_polygons(sub))
        return out
    return []


def _polygon_to_xyb_loops(poly: Polygon) -> list[np.ndarray]:
    poly = orient_polygon(poly, sign=1.0)
    loops: list[np.ndarray] = []
    ext = np.asarray(poly.exterior.coords[:-1], dtype=float)
    loops.append(np.column_stack((ext, np.zeros(len(ext), dtype=float))))
    for interior in poly.interiors:
        hole = np.asarray(interior.coords[:-1], dtype=float)
        loops.append(np.column_stack((hole, np.zeros(len(hole), dtype=float))))
    return loops


def _build_element_geometry(spec: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Expand one declarative element spec into one or more concrete CAD objects."""
    elem_id = str(spec["id"]).strip()
    role = str(spec["role"]).strip()
    why = str(spec.get("why", "")).strip()
    zone = str(spec.get("zone", "00")).strip()
    require(bool(elem_id) and role in ROLE_LAYERS and bool(why), f"元素 {elem_id or '?'} 缺少 id、有效 role 或设计理由 why")

    geom_spec = spec["geometry"]
    require(isinstance(geom_spec, dict), f"{elem_id} 缺少 geometry 对象")
    kind = str(geom_spec.get("type", "")).strip().lower()

    if kind == "circle":
        require(role in ("tree", "fountain", "water", "paving_accent"), f"{elem_id} 圆轮廓仅适用于树木、喷泉、水景或焦点铺装")
        center = geom_spec["center_m"]
        radius = positive_float(geom_spec["radius_m"], f"{elem_id} radius_m")
        cx, cy = float(center[0]), float(center[1])
        poly = Point(cx, cy).buffer(radius, quad_segs=128)
        item = {
            "id": elem_id,
            "role": role,
            "zone": zone,
            "why": why,
            "tone": spec.get("tone"),
            "species": spec.get("species"),
            "root_radius_m": positive_float(spec["root_radius_m"], f"{elem_id} root_radius_m") if role == "tree" else None,
            "yuntu_block": spec.get("yuntu_block"),
            "circle": (cx, cy, radius),
            "xyb_loops": [],
            "polygon": poly,
            "corners": [],
            "min_area_m2": non_negative_float(spec.get("min_area_m2", 0.0), "min_area_m2"),
            "min_plantable_width_m": spec.get("min_plantable_width_m"),
            "min_interior_angle_deg": spec.get("min_interior_angle_deg"),
            "allow_acute": bool(spec.get("allow_acute", False)),
            "paving_module": spec.get("paving_module"),
            "step_treads": spec.get("step_treads"),
            "priority": int(spec.get("priority", 10)),
        }
        if role == "tree":
            require(item["root_radius_m"] is not None, f"乔木 {elem_id} 必须声明 root_radius_m")
        return [item], []

    if kind == "ring":
        require(role in ("paving_accent", "paving_ribbon", "coping", "water", "fountain", "paving_cool"), f"{elem_id} 解析圆环不适用于角色 {role}")
        ring_loops, poly = build_ring_xyb(
            geom_spec["center_m"],
            float(geom_spec["outer_radius_m"]),
            float(geom_spec["inner_radius_m"]),
        )
        return [
            {
                "id": elem_id,
                "role": role,
                "zone": zone,
                "why": why,
                "tone": spec.get("tone"),
                "circle": None,
                "xyb_loops": ring_loops,
                "polygon": poly,
                "corners": [],
                "min_area_m2": non_negative_float(spec.get("min_area_m2", 0.0), "min_area_m2"),
                "min_plantable_width_m": spec.get("min_plantable_width_m"),
                "min_interior_angle_deg": spec.get("min_interior_angle_deg"),
                "allow_acute": bool(spec.get("allow_acute", False)),
                "paving_module": spec.get("paving_module"),
                "step_treads": spec.get("step_treads"),
                "priority": int(spec.get("priority", 10)),
                "root_radius_m": None,
                "species": None,
            }
        ], []

    if kind == "polygon":
        xyb, corners = apply_corners(
            geom_spec["points_m"],
            default_corner=geom_spec.get("default_corner"),
            vertex_overrides=geom_spec.get("vertex_overrides"),
            closed=True,
            min_straight_m=float(geom_spec.get("min_straight_m", 0.05)),
        )
        poly = xyb_to_polygon(xyb)
        return [
            {
                "id": elem_id,
                "role": role,
                "zone": zone,
                "why": why,
                "tone": spec.get("tone"),
                "circle": None,
                "xyb_loops": [xyb],
                "polygon": poly,
                "corners": corners,
                "min_area_m2": non_negative_float(spec.get("min_area_m2", 0.0), "min_area_m2"),
                "min_plantable_width_m": spec.get("min_plantable_width_m"),
                "min_interior_angle_deg": spec.get("min_interior_angle_deg"),
                "allow_acute": bool(spec.get("allow_acute", False)),
                "paving_module": spec.get("paving_module"),
                "step_treads": spec.get("step_treads"),
                "priority": int(spec.get("priority", 10)),
                "root_radius_m": None,
                "species": None,
            }
        ], corners

    if kind == "xyb":
        xyb = np.asarray(geom_spec["xyb_m"], dtype=float)
        poly = xyb_to_polygon(xyb)
        return [
            {
                "id": elem_id,
                "role": role,
                "zone": zone,
                "why": why,
                "tone": spec.get("tone"),
                "circle": None,
                "xyb_loops": [xyb],
                "polygon": poly,
                "corners": [],
                "min_area_m2": non_negative_float(spec.get("min_area_m2", 0.0), "min_area_m2"),
                "min_plantable_width_m": spec.get("min_plantable_width_m"),
                "min_interior_angle_deg": spec.get("min_interior_angle_deg"),
                "allow_acute": bool(spec.get("allow_acute", False)),
                "paving_module": spec.get("paving_module"),
                "step_treads": spec.get("step_treads"),
                "priority": int(spec.get("priority", 10)),
                "root_radius_m": None,
                "species": None,
            }
        ], []

    if kind == "ribbon":
        default_traffic = "vehicle" if role == "driveway" else "pedestrian"
        traffic_mode = str(geom_spec.get("traffic_mode", spec.get("traffic_mode", default_traffic)))
        xyb, corners = build_ribbon_xyb(
            geom_spec["axis_m"],
            width_m=geom_spec.get("width_m"),
            left_offset_m=geom_spec.get("left_offset_m"),
            right_offset_m=geom_spec.get("right_offset_m"),
            bend_mode=str(geom_spec.get("bend_mode", "miter")),
            bend_radii_m=geom_spec.get("bend_radii_m"),
            bend_chamfers_m=geom_spec.get("bend_chamfers_m"),
            min_straight_m=float(geom_spec.get("min_straight_m", 0.05)),
            traffic_mode=traffic_mode,
            min_inner_radius_m=geom_spec.get("min_inner_radius_m"),
        )
        poly = xyb_to_polygon(xyb)
        return [
            {
                "id": elem_id,
                "role": role,
                "zone": zone,
                "why": why,
                "tone": spec.get("tone"),
                "circle": None,
                "xyb_loops": [xyb],
                "polygon": poly,
                "corners": corners,
                "min_area_m2": non_negative_float(spec.get("min_area_m2", 0.0), "min_area_m2"),
                "min_plantable_width_m": spec.get("min_plantable_width_m"),
                "min_interior_angle_deg": spec.get("min_interior_angle_deg"),
                "allow_acute": bool(spec.get("allow_acute", False)),
                "paving_module": spec.get("paving_module"),
                "step_treads": spec.get("step_treads"),
                "priority": int(spec.get("priority", 10)),
                "root_radius_m": None,
                "species": None,
            }
        ], corners

    if kind == "island":
        require(role in SOFTSCAPE_ROLES, f"island 复合绿岛 {elem_id} 的 role 须为 lawn 或 bed")
        outer_xyb, corners = apply_corners(
            geom_spec["points_m"],
            default_corner=geom_spec.get("default_corner"),
            vertex_overrides=geom_spec.get("vertex_overrides"),
            closed=True,
            min_straight_m=float(geom_spec.get("min_straight_m", 0.05)),
        )
        coping_w = positive_float(geom_spec.get("coping_width_m", 0.45), f"{elem_id} coping_width_m")
        inner_xyb = inset_xyb_exact(outer_xyb, coping_w)
        outer_poly = xyb_to_polygon(outer_xyb)
        inner_poly = xyb_to_polygon(inner_xyb)
        coping_poly = outer_poly.difference(inner_poly)
        require(coping_poly.is_valid and coping_poly.area > EPS, f"{elem_id} 压顶环面无效")
        base_priority = int(spec.get("priority", 20))
        coping_item = {
            "id": f"{elem_id}_coping",
            "role": "coping",
            "zone": zone,
            "why": f"{why}（{coping_w:.2f} m 压顶收边）",
            "tone": spec.get("coping_tone", "F8F7F4"),
            "circle": None,
            "xyb_loops": [outer_xyb, inner_xyb],
            "polygon": coping_poly,
            "corners": corners,
            "min_area_m2": 0.0,
            "min_plantable_width_m": None,
            "min_interior_angle_deg": None,
            "allow_acute": True,
            "paving_module": None,
            "step_treads": None,
            "priority": base_priority,
            "root_radius_m": None,
            "species": None,
        }
        soil_item = {
            "id": elem_id,
            "role": role,
            "zone": zone,
            "why": why,
            "tone": spec.get("tone"),
            "circle": None,
            "xyb_loops": [inner_xyb],
            "polygon": inner_poly,
            "corners": [],
            "min_area_m2": non_negative_float(spec.get("min_area_m2", 1.0), "min_area_m2"),
            "min_plantable_width_m": spec.get("min_plantable_width_m", 1.2),
            "min_interior_angle_deg": spec.get("min_interior_angle_deg", 60.0),
            "allow_acute": bool(spec.get("allow_acute", False)),
            "paving_module": None,
            "step_treads": None,
            "priority": base_priority + 1,
            "root_radius_m": None,
            "species": None,
        }
        return [coping_item, soil_item], corners

    raise ValueError(f"{elem_id} 不支持的几何类型: {kind}")


def _division_runs(cfg, objects, angle_family, tolerance):
    runs = cfg.get('division_runs', [])
    if not runs:
        return []
    require(isinstance(runs, list) and bool(angle_family), '折线分割须有角度族和分割线列表')
    require(all(math.isfinite(value) for value in angle_family) and 0 <= tolerance <= 2.0, '折线分割须有有效方向，容差不得超过 2°')
    geometries = {item['id']: item['geometry'] for item in cfg['elements']}
    used = set(objects)
    results = []
    for spec in runs:
        name = str(spec.get('id', '')).strip()
        why = str(spec.get('why', '')).strip()
        require(name and name not in used and why, '分割线须有独立编号和空间依据')
        used.add(name)
        hosts = spec.get('host_ids')
        require(isinstance(hosts, list) and hosts and all(
            key in objects and objects[key]['role'] in ('paving_main', 'paving_cool', 'paving_ribbon')
            for key in hosts), f'{name} 仅允许在指定的步行铺装面分割')
        surface = unary_union([objects[key]['polygon'] for key in hosts])
        source = spec.get('axis_from')
        require((source is not None) != ('axis_m' in spec), f'{name} 须指定唯一母线 axis_m 或 axis_from')
        if source is not None:
            geom = geometries.get(source, {})
            require(geom.get('type') == 'ribbon' and objects[source]['role'] == 'paving_ribbon'
                    and geom.get('bend_mode', 'miter') == 'miter', f'{name} 母线须为已定的直折步行带，斜切请显式给出切面折点')
            axis = normalize_points_2d(geom['axis_m'], min_count=2)
        else:
            axis = normalize_points_2d(spec['axis_m'], min_count=2)
        require(LineString(axis).is_simple, f'{name} 母线自交或回折')
        vectors = np.diff(axis, axis=0)
        for delta in vectors:
            heading = math.degrees(math.atan2(delta[1], delta[0]))
            require(min(abs((heading - angle + 90) % 180 - 90) for angle in angle_family) <= tolerance,
                    f'{name} 分割线游离角度 {heading:.2f}°')
        offsets = spec.get('offsets_m', [0.0])
        require(isinstance(offsets, list) and 0 < len(offsets) <= 128, f'{name} 须指定 1 至 128 个法向偏移')
        minimum = positive_float(spec.get('min_run_m', 0.6), f'{name} min_run_m')
        parts = []
        for value in offsets:
            distance = float(value)
            require(math.isfinite(distance), f'{name} 分割偏移无效')
            coords = _offset_open_polyline_miter(axis, distance)
            path = LineString(coords)
            require(path.is_simple and np.all((np.diff(coords, axis=0) * vectors).sum(axis=1) > 0),
                    f'{name} 分割线内侧反转，请减小偏移或移动转折点')
            clipped = path.intersection(surface).difference(surface.boundary)
            segments = [seg for seg in _extract_lines(clipped) if seg.length >= minimum]
            require(segments, f'{name} 偏移 {distance} m 后没有有效分割线')
            parts.extend(segments)
        combined = unary_union(parts)
        require(abs(combined.length - sum(part.length for part in parts)) < 1e-6, f'{name} 分割线重叠')
        results.append(dict(id=name, why=why, host_ids=hosts, axis_from=source, parts=parts,
                            length_m=round(combined.length, 3), segment_count=len(parts)))
    return results


def _validate_and_compile(cfg: dict[str, Any]) -> dict[str, Any]:
    project = cfg["project"]
    site_cfg = cfg["site"]
    unit_name = str(project.get("units", "m")).strip().lower()
    require(unit_name in UNIT_NAME_TO_CODE, f"不支持的单位 {unit_name}，支持 m/cm/mm")
    unit_code = UNIT_NAME_TO_CODE[unit_name]
    unit_to_m = UNIT_TO_METERS[unit_code]

    angle_family = [float(angle) for angle in project.get("angle_family_deg", [])]
    angle_tol = float(project.get("angle_tolerance_deg", 2.0))
    strict_angle_family = bool(project.get("strict_angle_family", False))
    allow_priority_carve = bool(project.get("allow_priority_carve", False))
    forbid_fg_arc_degrade = bool(project.get("forbid_foreground_arc_degradation", False))

    boundary_spec = site_cfg["boundary"]
    if isinstance(boundary_spec, dict):
        boundary_xyb, boundary_corners = apply_corners(
            boundary_spec["points_m"],
            default_corner=boundary_spec.get("default_corner"),
            vertex_overrides=boundary_spec.get("vertex_overrides"),
            closed=True,
        )
    else:
        boundary_xyb, boundary_corners = apply_corners(boundary_spec, closed=True)
    boundary_poly = xyb_to_polygon(boundary_xyb)

    exclusions: list[dict[str, Any]] = []
    for excl in site_cfg.get("exclusions", []):
        excl_id = str(excl["id"]).strip()
        excl_xyb, _ = apply_corners(
            excl["points_m"],
            default_corner=excl.get("default_corner"),
            vertex_overrides=excl.get("vertex_overrides"),
            closed=True,
        )
        excl_poly = xyb_to_polygon(excl_xyb)
        require(boundary_poly.intersects(excl_poly), f"扣除区 {excl_id} 位于场地边界外")
        exclusions.append({"id": excl_id, "kind": excl.get("kind", "building"), "xyb": excl_xyb, "polygon": excl_poly})

    excl_union = unary_union([entry["polygon"] for entry in exclusions]) if exclusions else Polygon()
    net_site = boundary_poly.difference(excl_union)
    require(net_site.is_valid and not net_site.is_empty and net_site.area > EPS, "扣除不可占区后无有效净用地")

    road_context: list[dict[str, Any]] = []
    for road in site_cfg.get("roads", []):
        road_id = str(road["id"])
        road_kind = str(road.get("kind", "road"))
        road_xyb, _ = apply_corners(
            road["points_m"],
            default_corner=road.get("default_corner"),
            vertex_overrides=road.get("vertex_overrides"),
            closed=True,
        )
        road_outer_audit = audit_polygon_angles_and_tangency(road_xyb)
        require(
            road_outer_audit["max_tangency_error_deg"] <= 0.5,
            f"周边语境 {road_id} 外环存在非相切圆弧，切向误差 {road_outer_audit['max_tangency_error_deg']:.3f}°",
        )
        road_loops = [road_xyb]
        road_poly = xyb_to_polygon(road_xyb)
        hole_polys: list[Polygon] = []
        for hole_idx, hole_spec in enumerate(road.get("holes", [])):
            hole_xyb, _ = apply_corners(
                hole_spec["points_m"],
                default_corner=hole_spec.get("default_corner"),
                vertex_overrides=hole_spec.get("vertex_overrides"),
                closed=True,
            )
            hole_audit = audit_polygon_angles_and_tangency(hole_xyb)
            require(
                hole_audit["max_tangency_error_deg"] <= 0.5,
                f"周边语境 {road_id} 孔洞 {hole_idx} 存在非相切圆弧，切向误差 {hole_audit['max_tangency_error_deg']:.3f}°",
            )
            road_loops.append(hole_xyb)
            hole_polys.append(xyb_to_polygon(hole_xyb))
        if hole_polys:
            road_poly = road_poly.difference(unary_union(hole_polys))
            require(road_poly.is_valid and not road_poly.is_empty and road_poly.area > EPS, f"周边语境 {road_id} 扣除孔洞后无有效面积")
        road_context.append(
            {
                "id": road_id,
                "kind": road_kind,
                "xyb": road_xyb,
                "xyb_loops": road_loops,
                "polygon": road_poly,
            }
        )

    raw_elements = cfg.get("elements", [])
    require(isinstance(raw_elements, list) and bool(raw_elements), "elements 不能为空")
    expanded: list[dict[str, Any]] = []
    for elem in raw_elements:
        pieces, _ = _build_element_geometry(elem)
        expanded.extend(pieces)

    seen_ids: set[str] = set()
    for item in expanded:
        require(item["id"] not in seen_ids, f"重复对象编号: {item['id']}")
        seen_ids.add(item["id"])

    planar_items = [item for item in expanded if item["role"] in PLANAR_ROLES]
    tree_items = [item for item in expanded if item["role"] == "tree"]

    carved_ids: list[str] = []
    carved_arc_degraded_ids: list[str] = []
    if allow_priority_carve:
        planar_items.sort(key=lambda entry: entry["priority"], reverse=True)
        occupied = Polygon()
        carved_planar: list[dict[str, Any]] = []
        for item in planar_items:
            clipped = item["polygon"].intersection(net_site)
            if not occupied.is_empty:
                clipped = clipped.difference(occupied)
            polys = _extract_polygons(clipped)
            require(bool(polys), f"{item['id']} 被高优先级对象完全覆盖或越出净场地")
            merged = unary_union(polys)
            had_analytical_curves = (item["circle"] is not None) or any(
                abs(float(b)) > 1e-8 for loop in item["xyb_loops"] for b in loop[:, 2]
            )
            if abs(merged.area - item["polygon"].area) > 1e-4:
                carved_ids.append(item["id"])
                if had_analytical_curves:
                    carved_arc_degraded_ids.append(item["id"])
                    if forbid_fg_arc_degrade and item["priority"] > 1:
                        raise ValueError(
                            f"{item['id']} 为前景弧线/圆图元，被高优先级对象裁剪导致圆弧退化为折线，请修正共边关系或改用解析 ring/island"
                        )
                loops: list[np.ndarray] = []
                for sub_poly in _extract_polygons(merged):
                    loops.extend(_polygon_to_xyb_loops(sub_poly))
                item = dict(item, polygon=merged, circle=None, xyb_loops=loops, carved=True, arc_degraded=had_analytical_curves)
            else:
                item = dict(item, carved=False, arc_degraded=False)
            occupied = unary_union([occupied, merged])
            carved_planar.append(item)
        planar_items = list(reversed(carved_planar))
    else:
        for item in planar_items:
            item["carved"] = False
            item["arc_degraded"] = False
            overflow = item["polygon"].difference(net_site).area
            require(
                overflow <= 1e-5,
                f"{item['id']} 越界或侵入建筑/扣除区，越界 {overflow:.5f} m²",
            )
        for index, first in enumerate(planar_items):
            for second in planar_items[index + 1 :]:
                overlap = first["polygon"].intersection(second["polygon"]).area
                require(
                    overlap <= 1e-5,
                    f"{first['id']} 与 {second['id']} 发生平面重叠 {overlap:.5f} m²",
                )

    by_id: dict[str, dict[str, Any]] = {}
    angle_audits: list[dict[str, Any]] = []
    seams_all: list[LineString] = []
    step_treads_all: list[LineString] = []
    seam_reports: list[dict[str, Any]] = []
    total_fillets = 0
    max_tangency_err = 0.0

    for item in planar_items:
        by_id[item["id"]] = item
        area_val = item["polygon"].area
        require(area_val >= item["min_area_m2"] - 1e-6, f"{item['id']} 面积 {area_val:.2f} m² 小于最小要求 {item['min_area_m2']:.2f} m²")

        if item["role"] in SOFTSCAPE_ROLES:
            min_w = float(item["min_plantable_width_m"] if item["min_plantable_width_m"] is not None else 1.2)
            eroded = item["polygon"].buffer(-min_w / 2.0)
            require(
                not eroded.is_empty and eroded.area > 1e-4,
                f"种植区 {item['id']} 可种宽度不足 {min_w:.2f} m，存在狭长死角",
            )

        for loop in item["xyb_loops"]:
            is_full_circle_loop = len(loop) == 2 and bool(np.all(np.abs(loop[:, 2]) > 1e-8))
            if len(loop) < 3 and not is_full_circle_loop:
                continue
            audit = audit_polygon_angles_and_tangency(
                loop,
                angle_family_deg=angle_family if angle_family else None,
                angle_tolerance_deg=angle_tol,
            )
            total_fillets += audit["fillet_arc_count"]
            max_tangency_err = max(max_tangency_err, audit["max_tangency_error_deg"])
            require(
                audit["max_tangency_error_deg"] <= 0.5,
                f"{item['id']} 存在非相切圆弧倒角，切向误差 {audit['max_tangency_error_deg']:.3f}°",
            )
            if item["role"] in SOFTSCAPE_ROLES and not item["allow_acute"] and not item["carved"]:
                min_angle_limit = float(
                    item["min_interior_angle_deg"] if item["min_interior_angle_deg"] is not None else 60.0
                )
                require(
                    audit["min_interior_angle_deg"] >= min_angle_limit - 0.5,
                    f"种植区 {item['id']} 存在锐角死角 {audit['min_interior_angle_deg']:.1f}°（须 >= {min_angle_limit:.1f}°，请斜切或微圆角处理）",
                )
            elif item["role"] in SOFTSCAPE_ROLES and not item["allow_acute"] and item["carved"]:
                min_angle_limit = float(
                    item["min_interior_angle_deg"] if item["min_interior_angle_deg"] is not None else 60.0
                )
                loop_count = len(loop)
                for edge_idx in range(loop_count):
                    prev_idx = (edge_idx - 1) % loop_count
                    if abs(float(loop[prev_idx, 2])) > 1e-8 or abs(float(loop[edge_idx, 2])) > 1e-8:
                        continue
                    v_prev = loop[edge_idx, :2] - loop[prev_idx, :2]
                    v_curr = loop[(edge_idx + 1) % loop_count, :2] - loop[edge_idx, :2]
                    len_prev = float(np.linalg.norm(v_prev))
                    len_curr = float(np.linalg.norm(v_curr))
                    if len_prev < 0.40 or len_curr < 0.40:
                        continue
                    u_prev = v_prev / len_prev
                    u_curr = v_curr / len_curr
                    turn_rad = math.acos(max(-1.0, min(1.0, float(np.dot(u_prev, u_curr)))))
                    cross_turn = float(u_prev[0] * u_curr[1] - u_prev[1] * u_curr[0])
                    if cross_turn > 0.0:
                        interior_deg = 180.0 - math.degrees(turn_rad)
                        require(
                            interior_deg >= min_angle_limit - 0.5,
                            f"种植区 {item['id']} 裁剪后存在锐角死角 {interior_deg:.1f}°（须 >= {min_angle_limit:.1f}°，请调整切角或边界关系）",
                        )
            if strict_angle_family and not item["carved"] and audit["out_of_family_edges"]:
                bad = audit["out_of_family_edges"][0]
                raise ValueError(
                    f"{item['id']} 存在游离角度 {bad['angle_deg']}°（偏离声明角度族 {bad['deviation_deg']}° > {angle_tol}°）"
                )
            angle_audits.append({"id": item["id"], "role": item["role"], **audit})

        if item["paving_module"]:
            mod = item["paving_module"]
            seam_info = generate_paving_seams(
                item["polygon"],
                angle_deg=float(mod["angle_deg"]),
                pitch_m=float(mod["pitch_m"]),
                length_m=float(mod["length_m"]),
                border_width_m=float(mod.get("border_width_m", 0.0)),
                stagger=bool(mod.get("stagger", True)),
                strict_sliver_check=bool(mod.get("strict_sliver_check", False)),
            )
            seams_all.extend(seam_info["lines"])
            seam_reports.append(
                {
                    "id": item["id"],
                    "joint_count": seam_info["joint_count"],
                    "sliver_count": seam_info["sliver_count"],
                    "border_absorbed": seam_info["border_absorbed"],
                    "module_m": seam_info["module_m"],
                    "angle_deg": seam_info["angle_deg"],
                }
            )

        if item.get("step_treads"):
            st = item["step_treads"]
            step_treads_all.extend(
                generate_step_treads(
                    item["polygon"],
                    direction_deg=float(st["direction_deg"]),
                    tread_depth_m=float(st["tread_depth_m"]),
                    landing_every_n=int(st.get("landing_every_n", 0)),
                    landing_depth_m=float(st.get("landing_depth_m", 0.0)),
                    inset_m=float(st.get("inset_m", 0.02)),
                )
            )

    divisions = _division_runs(cfg, by_id, angle_family, angle_tol)
    if divisions:
        dividers = unary_union([part for run in divisions for part in run['parts']])
        require(sum(part.length for run in divisions for part in run['parts']) - dividers.length < 1e-6, '不同组分割线重叠')
        seams_all = [part for joint in seams_all for part in _extract_lines(joint.difference(dividers)) if part.length > 1e-6]
    softscape = unary_union([item["polygon"] for item in planar_items if item["role"] in SOFTSCAPE_ROLES])
    circulation = union_all([item["polygon"] for item in planar_items if item["role"] in CIRCULATION_ROLES], grid_size=1e-7)

    placed_roots: list[tuple[str, Point, float]] = []
    for tree in tree_items:
        by_id[tree["id"]] = tree
        cx, cy, _ = tree["circle"]
        center = Point(cx, cy)
        root_r = float(tree["root_radius_m"])
        require(
            not softscape.is_empty and softscape.buffer(1e-5).covers(center.buffer(root_r)),
            f"乔木 {tree['id']} 根域（R={root_r:.2f} m）超出连续种植面，侵入硬地或界外",
        )
        for other_id, other_pt, other_r in placed_roots:
            dist = center.distance(other_pt)
            require(
                dist + 1e-5 >= root_r + other_r,
                f"乔木 {tree['id']} 与 {other_id} 根域碰撞（间距 {dist:.2f} m < {root_r + other_r:.2f} m）",
            )
        placed_roots.append((tree["id"], center, root_r))

    if not circulation.is_empty and bool(project.get("require_connected_circulation", True)):
        merged_circ = circulation.buffer(0.02)
        require(
            merged_circ.geom_type == "Polygon",
            "硬质通行面出现悬空孤岛，请补接连续通道",
        )

    checks = cfg.get("checks", [])
    require(isinstance(checks, list) and bool(checks), "必须至少声明一项净宽、口袋间距或必保面核查")
    check_results: list[dict[str, Any]] = []
    route_lines: list[LineString] = []
    for check in checks:
        check_name = str(check["name"]).strip()
        require(bool(check_name), "核查项缺少 name")
        if "route_m" in check:
            pts = normalize_points_2d(check["route_m"], min_count=2)
            route = LineString(pts)
            width = positive_float(check["width_m"], f"{check_name} width_m")
            corridor = route.buffer(width / 2.0, cap_style="flat", join_style="round")
            roles = check.get('allowed_roles', sorted(CIRCULATION_ROLES))
            require(isinstance(roles, list) and roles and all(role in CIRCULATION_ROLES for role in roles),
                    f'{check_name} allowed_roles 必须是非空通行地类列表')
            allowed = circulation if set(roles) == CIRCULATION_ROLES else union_all(
                [item['polygon'] for item in planar_items if item['role'] in roles], grid_size=1e-7)
            uncovered = corridor.difference(allowed).area
            require(
                uncovered <= 1e-4,
                f"通行净宽核查 [{check_name}] 未通过（宽 {width:.2f} m），缺口面积 {uncovered:.4f} m²",
            )
            route_lines.append(route)
            check_results.append(
                {"name": check_name, "type": "route", "allowed_roles": roles, "width_m": width, "length_m": round(route.length, 3), "uncovered_m2": round(uncovered, 6)}
            )
        elif "pocket_focal_id" in check:
            focal_id = str(check["pocket_focal_id"])
            require(focal_id in by_id, f"口袋核查焦点对象不存在: {focal_id}")
            clearance = positive_float(check["min_clearance_m"], f"{check_name} min_clearance_m")
            focal_poly = by_id[focal_id]["polygon"]
            ring_zone = focal_poly.buffer(clearance).difference(focal_poly)
            uncovered = ring_zone.difference(circulation).area
            require(
                uncovered <= 1e-4,
                f"斜切口袋圆景净距核查 [{check_name}] 未通过（要求四周 {clearance:.2f} m 畅通），缺口 {uncovered:.4f} m²",
            )
            check_results.append(
                {"name": check_name, "type": "pocket_clearance", "focal_id": focal_id, "min_clearance_m": clearance, "uncovered_m2": round(uncovered, 6)}
            )
        elif "object_id" in check:
            obj_id = str(check["object_id"])
            require(obj_id in by_id, f"必保面对象不存在: {obj_id}")
            if "area_m" in check:
                must_cover = Polygon(normalize_points_2d(check["area_m"], min_count=3))
                uncovered = must_cover.difference(by_id[obj_id]["polygon"]).area
                require(uncovered <= 1e-4, f"必保面 [{check_name}] 覆盖不足，缺口 {uncovered:.4f} m²")
                check_results.append({"name": check_name, "type": "object_cover", "object_id": obj_id, "uncovered_m2": round(uncovered, 6)})
            else:
                min_a = positive_float(check["min_area_m2"], f"{check_name} min_area_m2")
                actual = by_id[obj_id]["polygon"].area
                require(actual >= min_a - 1e-4, f"面积核查 [{check_name}] 不足：{actual:.2f} < {min_a:.2f} m²")
                check_results.append({"name": check_name, "type": "object_area", "object_id": obj_id, "area_m2": round(actual, 3)})
        else:
            raise ValueError(f"核查项 [{check_name}] 缺少支持的字段（route_m / pocket_focal_id / object_id）")

    role_areas = {
        role: round(sum(item["polygon"].area for item in planar_items if item["role"] == role), 3)
        for role in PLANAR_ROLES
    }
    allocated = unary_union([item["polygon"] for item in planar_items]) if planar_items else Polygon()
    unallocated_m2 = round(net_site.difference(allocated).area, 3)

    return {
        "project": project,
        "unit_name": unit_name,
        "unit_code": unit_code,
        "unit_to_m": unit_to_m,
        "boundary_xyb": boundary_xyb,
        "boundary_corners": boundary_corners,
        "boundary_poly": boundary_poly,
        "exclusions": exclusions,
        "net_site": net_site,
        "roads": road_context,
        "planar_items": planar_items,
        "tree_items": tree_items,
        "seams": seams_all,
        "divisions": divisions,
        "step_treads": step_treads_all,
        "seam_reports": seam_reports,
        "route_lines": route_lines,
        "checks": check_results,
        "angle_audits": angle_audits,
        "summary": {
            "gross_site_m2": round(boundary_poly.area, 3),
            "exclusion_m2": round(excl_union.area, 3) if not excl_union.is_empty else 0.0,
            "net_site_m2": round(net_site.area, 3),
            "allocated_m2": round(allocated.area, 3),
            "unallocated_m2": unallocated_m2,
            "role_areas_m2": role_areas,
            "planar_object_count": len(planar_items),
            "tree_count": len(tree_items),
            "fillet_arc_count": total_fillets,
            "max_tangency_error_deg": round(max_tangency_err, 4),
            "paving_joint_count": len(seams_all),
            "division_run_count": len(divisions),
            "step_tread_count": len(step_treads_all),
            "carved_count": len(carved_ids),
            "carved_arc_degraded_ids": carved_arc_degraded_ids,
        },
        "pending": list(cfg.get("pending", [])),
    }


def _write_dxf(compiled: dict[str, Any], target_path: Path) -> list[dict[str, Any]]:
    doc = ezdxf.new("R2018", units=compiled["unit_code"])
    doc.header["$MEASUREMENT"] = 1
    doc.header["$LUNITS"] = 2
    doc.header["$LUPREC"] = 3
    doc.header["$PSLTSCALE"] = 0
    doc.header["$PDMODE"] = 0
    doc.header["$INSBASE"] = (0.0, 0.0, 0.0)
    doc.appids.new(APP_ID)
    scale = 1.0 / compiled["unit_to_m"]

    extra_layers = {
        "MC-SITE-BOUNDARY": 1,
        "MC-BLDG-FOOTPRINT": 250,
        **{v[0]: v[1] for v in CONTEXT_KIND_LAYERS.values()},
        "MC-PAVING-SEAM": 254,
        "MC-STEPS-TREAD": 253,
        "MC-CHECK-ROUTE": 6,
        "MC-TREE-SYMBOL": 96,
    }
    for name, color in {**extra_layers, **{v[0]: v[1] for v in ROLE_LAYERS.values()}}.items():
        if name not in doc.layers:
            doc.layers.new(name, dxfattribs={"color": color})

    model = doc.modelspace()

    def _emit_xyb(xyb: np.ndarray, layer: str, tag_id: str, tag_role: str) -> str:
        scaled = xyb.copy()
        scaled[:, :2] *= scale
        entity = model.add_lwpolyline(scaled, format="xyb", close=True, dxfattribs={"layer": layer})
        entity.set_xdata(APP_ID, [(1000, tag_id), (1000, tag_role)])
        return entity.dxf.handle

    _emit_xyb(compiled["boundary_xyb"], "MC-SITE-BOUNDARY", "SITE_BOUNDARY", "boundary")
    for excl in compiled["exclusions"]:
        _emit_xyb(excl["xyb"], "MC-BLDG-FOOTPRINT", excl["id"], excl["kind"])
    for road in compiled["roads"]:
        road_layer = CONTEXT_KIND_LAYERS.get(road["kind"], ("MC-ROAD-CURB", 8))[0]
        for road_loop in road.get("xyb_loops", [road["xyb"]]):
            _emit_xyb(road_loop, road_layer, road["id"], road["kind"])

    emitted_records: list[dict[str, Any]] = []
    for item in compiled["planar_items"]:
        layer = ROLE_LAYERS[item["role"]][0]
        handles: list[str] = []
        if item["circle"] is not None:
            cx, cy, radius = item["circle"]
            entity = model.add_circle((cx * scale, cy * scale), radius * scale, dxfattribs={"layer": layer})
            entity.set_xdata(APP_ID, [(1000, item["id"]), (1000, item["role"])])
            handles.append(entity.dxf.handle)
        else:
            for loop in item["xyb_loops"]:
                handles.append(_emit_xyb(loop, layer, item["id"], item["role"]))
        emitted_records.append(
            {
                "id": item["id"],
                "role": item["role"],
                "zone": item["zone"],
                "why": item["why"],
                "layer": layer,
                "handles": handles,
                "area_m2": round(item["polygon"].area, 4),
                "carved": bool(item.get("carved", False)),
                "circle": item["circle"],
                "xyb_loops": [loop.tolist() for loop in item["xyb_loops"]],
            }
        )

    yuntu_sizes: dict[str, float] = {}
    use_yuntu_trees = bool(compiled["project"].get("yuntu_tree_blocks", False))
    default_yuntu_block = str(compiled["project"].get("yuntu_default_tree_block", "中庭大树"))
    if use_yuntu_trees and compiled["tree_items"]:
        from ezdxf import bbox as dxf_bbox
        from ezdxf.addons import Importer
        import yuntu_preset

        yuntu_src = yuntu_preset.resources("YT78")
        needed_blocks = {str(tree.get("yuntu_block") or default_yuntu_block) for tree in compiled["tree_items"]}
        importer = Importer(yuntu_src, doc)
        for bname in sorted(needed_blocks):
            blk = yuntu_src.blocks.get(bname)
            require(blk is not None, f"世茂云图 YT78 中未找到乔木图块: {bname}")
            ext = dxf_bbox.extents(blk)
            span = max(float(ext.size.x), float(ext.size.y))
            require(span > 1e-3, f"世茂云图乔木图块尺寸无效: {bname}")
            yuntu_sizes[bname] = span
            importer.import_block(bname, rename=False)
        importer.finalize()

    for tree in compiled["tree_items"]:
        layer = ROLE_LAYERS["tree"][0]
        cx, cy, radius = tree["circle"]
        entity = model.add_circle((cx * scale, cy * scale), radius * scale, dxfattribs={"layer": layer})
        entity.set_xdata(APP_ID, [(1000, tree["id"]), (1000, "tree")])
        if use_yuntu_trees:
            bname = str(tree.get("yuntu_block") or default_yuntu_block)
            blk_scale = (2.0 * radius * scale) / yuntu_sizes[bname]
            ref = model.add_blockref(
                bname,
                (cx * scale, cy * scale),
                dxfattribs={"layer": "MC-TREE-SYMBOL", "xscale": blk_scale, "yscale": blk_scale, "zscale": blk_scale},
            )
            ref.set_xdata(APP_ID, [(1000, tree["id"]), (1000, "tree_symbol")])
        emitted_records.append(
            {
                "id": tree["id"],
                "role": "tree",
                "zone": tree["zone"],
                "why": tree["why"],
                "species": tree.get("species"),
                "layer": layer,
                "handles": [entity.dxf.handle],
                "root_radius_m": tree["root_radius_m"],
                "circle": [cx, cy, radius],
                "xyb_loops": [],
            }
        )

    if compiled['divisions']:
        doc.layers.new('MC-PAVING-DIVISION', dxfattribs={'color': 134, 'lineweight': 25})
        for run in compiled['divisions']:
            run['handles'] = []
            for part in run['parts']:
                entity = model.add_lwpolyline(np.asarray(part.coords) * scale, dxfattribs={'layer': 'MC-PAVING-DIVISION'})
                entity.set_xdata(APP_ID, [(1000, run['id']), (1000, 'division')])
                run['handles'].append(entity.dxf.handle)
    for line in compiled["seams"]:
        coords = list(line.coords)
        if len(coords) == 2:
            model.add_line(
                (coords[0][0] * scale, coords[0][1] * scale),
                (coords[-1][0] * scale, coords[-1][1] * scale),
                dxfattribs={"layer": "MC-PAVING-SEAM"},
            )
        else:
            model.add_lwpolyline(
                [(coord[0] * scale, coord[1] * scale) for coord in coords],
                close=False,
                dxfattribs={"layer": "MC-PAVING-SEAM"},
            )
    for riser in compiled["step_treads"]:
        coords = list(riser.coords)
        if len(coords) == 2:
            model.add_line(
                (coords[0][0] * scale, coords[0][1] * scale),
                (coords[-1][0] * scale, coords[-1][1] * scale),
                dxfattribs={"layer": "MC-STEPS-TREAD"},
            )
        else:
            model.add_lwpolyline(
                [(coord[0] * scale, coord[1] * scale) for coord in coords],
                close=False,
                dxfattribs={"layer": "MC-STEPS-TREAD"},
            )
    for route in compiled["route_lines"]:
        pts = [(coord[0] * scale, coord[1] * scale) for coord in route.coords]
        model.add_lwpolyline(pts, close=False, dxfattribs={"layer": "MC-CHECK-ROUTE"})

    doc.saveas(target_path)
    return emitted_records


def _verify_saved_dxf(path: Path, unit_to_m: float, emitted: list[dict[str, Any]], divisions=()) -> dict[str, Any]:
    doc = ezdxf.readfile(path)
    audit = doc.audit()
    require(not audit.errors and not audit.fixes, f"DXF 重开审计失败：errors={len(audit.errors)}, fixes={len(audit.fixes)}")
    require(UNIT_TO_METERS.get(doc.units) == unit_to_m, "DXF 单位回读不符")
    entity_map = {entity.dxf.handle: entity for entity in doc.modelspace()}
    verified_count = 0
    for run in divisions:
        for handle, part in zip(run['handles'], run['parts'], strict=True):
            entity = entity_map[handle]
            require(not entity.closed and entity.dxf.layer == 'MC-PAVING-DIVISION' and
                    [tag.value for tag in entity.get_xdata(APP_ID)] == [run['id'], 'division'] and
                    np.allclose(np.asarray(entity.get_points('xy')) * unit_to_m, part.coords, atol=1e-6, rtol=0),
                    f"{run['id']} 铺装分割线回读异常")
            verified_count += 1
    for record in emitted:
        if record["circle"] is not None:
            handle = record["handles"][0]
            entity = entity_map.get(handle)
            require(entity is not None and entity.dxftype() == "CIRCLE", f"{record['id']} 圆图元回读缺失")
            actual = np.array([entity.dxf.center.x, entity.dxf.center.y, entity.dxf.radius], dtype=float) * unit_to_m
            expected = np.asarray(record["circle"], dtype=float)
            require(bool(np.allclose(actual, expected, atol=1e-6, rtol=0.0)), f"{record['id']} 圆坐标/半径回读偏差")
            require([tag.value for tag in entity.get_xdata(APP_ID)] == [record["id"], record["role"]], f"{record['id']} XDATA 回读异常")
            verified_count += 1
        else:
            for handle, expected_loop in zip(record["handles"], record["xyb_loops"]):
                entity = entity_map.get(handle)
                require(entity is not None and entity.dxftype() == "LWPOLYLINE" and entity.closed, f"{record['id']} 闭合多段线回读缺失")
                actual = np.asarray(entity.get_points("xyb"), dtype=float) * np.array([unit_to_m, unit_to_m, 1.0])
                expected = np.asarray(expected_loop, dtype=float)
                require(
                    actual.shape == expected.shape and bool(np.allclose(actual, expected, atol=1e-6, rtol=0.0)),
                    f"{record['id']} 顶点或凸度回读偏差",
                )
                require([tag.value for tag in entity.get_xdata(APP_ID)] == [record["id"], record["role"]], f"{record['id']} XDATA 回读异常")
                verified_count += 1
    return {
        "audit_errors": len(audit.errors),
        "audit_fixes": len(audit.fixes),
        "verified_entities": verified_count,
        "total_modelspace_entities": len(entity_map),
    }


def build_chamfer_masterplan(brief_path: str | Path, output_dxf: str | Path, report_json: str | Path) -> dict[str, Any]:
    brief = Path(brief_path).resolve()
    out_dxf = Path(output_dxf).resolve()
    out_report = Path(report_json).resolve()
    require(brief.exists(), f"方案简报不存在: {brief}")
    require(out_dxf.suffix.lower() == ".dxf" and out_report.suffix.lower() == ".json", "输出须为 .dxf 和 .json")
    require(len({brief, out_dxf, out_report}) == 3, "输出路径不可与输入重合")
    require(not out_dxf.exists() and not out_report.exists(), "禁止覆盖已有成果，请指定新文件名")

    cfg = json.loads(brief.read_text("utf-8-sig"))
    compiled = _validate_and_compile(cfg)

    out_dxf.parent.mkdir(parents=True, exist_ok=True)
    out_report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_dxf.parent) as temp_dir:
        staged_dxf = Path(temp_dir) / "masterplan.dxf"
        emitted = _write_dxf(compiled, staged_dxf)
        readback = _verify_saved_dxf(staged_dxf, compiled["unit_to_m"], emitted, compiled['divisions'])
        dxf_hash = file_sha256(staged_dxf)
        payload = {
            "status": "verified_chamfer_masterplan",
            "project": compiled["project"],
            "brief_sha256": file_sha256(brief),
            "dxf_sha256": dxf_hash,
            "summary": compiled["summary"],
            "checks": compiled["checks"],
            "seam_reports": compiled["seam_reports"],
            "division_runs": [{key: value for key, value in run.items() if key != 'parts'} for run in compiled['divisions']],
            "readback": readback,
            "pending": compiled["pending"],
            "limits": "仅完成二维几何、倒角/切向、角度族、共边零重叠、净宽、可种宽度与根域核查；竖向排水、消防扫掠、顶板荷载、石材防滑与苗木规格须专项复核。",
            "items": [
                {key: value for key, value in row.items() if key != "xyb_loops"}
                for row in emitted
            ],
        }
        report_text = json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2)
        with out_report.open("x", encoding="utf-8") as stream:
            stream.write(report_text)
        created_dxf = False
        try:
            with staged_dxf.open("rb") as src_stream, out_dxf.open("xb") as dst_stream:
                created_dxf = True
                shutil.copyfileobj(src_stream, dst_stream)
            require(file_sha256(out_dxf) == dxf_hash, "落盘 DXF 指纹校验不符")
        except (OSError, ValueError):
            if created_dxf and out_dxf.exists():
                out_dxf.unlink()
            if out_report.exists():
                out_report.unlink()
            raise

    return {
        "status": payload["status"],
        "dxf": str(out_dxf),
        "report": str(out_report),
        "dxf_sha256": dxf_hash,
        "summary": payload["summary"],
        "readback": readback,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and verify a straight-line + chamfer/fillet modern landscape masterplan DXF.")
    parser.add_argument("--brief", required=True, help="Path to masterplan brief JSON.")
    parser.add_argument("--output", required=True, help="Path to new output DXF.")
    parser.add_argument("--report", required=True, help="Path to new audit report JSON.")
    args = parser.parse_args(argv)
    result = build_chamfer_masterplan(args.brief, args.output, args.report)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

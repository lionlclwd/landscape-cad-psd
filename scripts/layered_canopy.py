"""Multi-layer shrub band and high/mid/low tree + optional shrub-ball pairing engine."""
from collections import Counter
import json
import math
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from ground_patterns import polygons
from site_planting import count, positive, xy


RULES_PATH = Path(__file__).resolve().parents[1] / "references" / "layered-shrub-canopy-rules.json"
RULES = json.loads(RULES_PATH.read_text("utf8"))

CANONICAL_ROLE_MAP = {
    "high": "high",
    "upper": "high",
    "mid": "mid",
    "low": "low",
    "small": "low",
    "ball": "ball",
    "ground": "ground",
}

WOODY_ROLES = {"high", "upper", "mid", "low", "small", "ball"}
TREE_ROLES = {"high", "upper", "mid", "low", "small"}
TIER_ORDER = ("high", "mid", "low", "ball")

RESIDENTIAL_LAYER_MAP = {
    "high": "高乔木",
    "upper": "乔木",
    "mid": "中乔木",
    "low": "低乔木",
    "small": "小乔木",
    "ball": "灌木球",
}

RESIDENTIAL_LAYER_COLORS = {
    "高乔木": 3,
    "乔木": 3,
    "中乔木": 82,
    "低乔木": 72,
    "小乔木": 72,
    "灌木球": 96,
}

GROUPS_LAYER_MAP = {
    "high": "TREE-HIGH",
    "mid": "TREE-MID",
    "low": "TREE-LOW",
    "ball": "SHRUB-BALL",
}

GROUPS_LAYER_COLORS = {
    "TREE-HIGH": 3,
    "TREE-MID": 82,
    "TREE-LOW": 72,
    "SHRUB-BALL": 96,
}

CANOPY_APP = "SHRUB_CANOPY"


def canonical_tier(role):
    if role not in CANONICAL_ROLE_MAP:
        raise ValueError(f"未知种植层次 {role}，支持 high/mid/low/ball/ground（兼容 upper/small）")
    return CANONICAL_ROLE_MAP[role]


def is_tree_role(role):
    return role in TREE_ROLES


def dxf_layer_for_residential_role(role):
    if role not in RESIDENTIAL_LAYER_MAP:
        raise ValueError(f"未知木本层次 {role}")
    return RESIDENTIAL_LAYER_MAP[role]


def _parse_bool_option(value, label):
    if not isinstance(value, bool):
        raise ValueError(f"{label} 必须为布尔值 true 或 false")
    return value


def resolve_shrub_balls_option(brief, *, section=None, site=None, cli_override=None):
    """Resolve whether shrub balls are enabled with explicit precedence."""
    if cli_override is not None:
        return _parse_bool_option(cli_override, "cli include_shrub_balls")
    if isinstance(site, dict) and "include_shrub_balls" in site:
        return _parse_bool_option(site["include_shrub_balls"], f"{site.get('id', 'site')}.include_shrub_balls")
    if isinstance(section, dict) and "include_shrub_balls" in section:
        return _parse_bool_option(section["include_shrub_balls"], "section.include_shrub_balls")
    if isinstance(brief, dict) and "include_shrub_balls" in brief:
        return _parse_bool_option(brief["include_shrub_balls"], "brief.include_shrub_balls")
    return True


def tier_spacing_gap(tier_a, crown_a, soil_a, tier_b, crown_b, soil_b, *, same_parcel=True, form="grove"):
    """Compute CAD-calibrated minimum center-to-center distance between two woody plants."""
    canon_a = canonical_tier(tier_a)
    canon_b = canonical_tier(tier_b)
    sum_radius = (crown_a + crown_b) / 2.0
    dense_form = same_parcel and form in ("grove", "island", "lawn_edge")
    ratios = RULES["spacing_ratios"]

    if canon_a == "ball" and canon_b == "ball":
        spec = ratios["ball_ball"]
        factor = spec["grove_island"] if dense_form else spec["general"]
        return max(sum_radius * factor, max(soil_a, soil_b) * 2.0)

    if (canon_a == "ball") != (canon_b == "ball"):
        ball_crown, ball_soil = (crown_a, soil_a) if canon_a == "ball" else (crown_b, soil_b)
        tree_tier, tree_soil = (canon_b, soil_b) if canon_a == "ball" else (canon_a, soil_a)
        if tree_tier == "high":
            return max(
                tree_soil + ball_crown * 0.42 + 0.22,
                max(ball_soil, tree_soil) + 0.45,
                1.15,
            )
        if tree_tier == "mid":
            return max(
                tree_soil + ball_crown * 0.50 + 0.26,
                sum_radius * (0.58 if dense_form else 0.66),
                1.30,
            )
        return max(
            tree_soil + ball_crown * 0.58 + 0.30,
            sum_radius * (0.72 if dense_form else 0.82),
            1.35,
        )

    pair_key = f"{canon_a}_{canon_b}" if f"{canon_a}_{canon_b}" in ratios else f"{canon_b}_{canon_a}"
    spec = ratios[pair_key]
    factor = spec["grove_island"] if dense_form else spec["general"]
    trunk_floor = max(soil_a, soil_b) + (0.65 if canon_a == canon_b else 0.55)
    return max(sum_radius * factor, trunk_floor)


def summarize_tiers(items):
    counts = Counter(canonical_tier(item["role"]) for item in items)
    high_cnt = counts.get("high", 0)
    mid_cnt = counts.get("mid", 0)
    low_cnt = counts.get("low", 0)
    ball_cnt = counts.get("ball", 0)
    base = min((value for value in (high_cnt, mid_cnt, low_cnt) if value > 0), default=0)
    ratio = [round(value / base, 2) for value in (high_cnt, mid_cnt, low_cnt)] if base else [0, 0, 0]
    return {
        "high": high_cnt,
        "mid": mid_cnt,
        "low": low_cnt,
        "ball": ball_cnt,
        "trees_total": high_cnt + mid_cnt + low_cnt,
        "high_mid_low_ratio": ratio,
    }


def band_zones_for_shrub_group(group, domain=None):
    """Extract outer/mid/inner shrub bands, core, species faces, and lawn-facing free edge."""
    bands_list = list(group["bands"])
    core_geom = group["core"]
    outer_band = bands_list[0] if bands_list else group["shrub"]
    mid_band = bands_list[1] if len(bands_list) >= 2 else outer_band
    inner_band = bands_list[-1] if bands_list else core_geom
    layer_count = len(bands_list) + (1 if core_geom is not None and not core_geom.is_empty else 0)

    walls = group.get("walls")
    outer_boundary = group["shrub"].boundary
    backing_parts = []
    if walls is not None and not walls.is_empty:
        backing_parts.append(walls.buffer(0.08))
    if domain is not None and not domain.is_empty:
        backing_parts.append(domain.boundary.buffer(0.08))
    if backing_parts:
        backing = unary_union(backing_parts)
        free_edge = outer_boundary.difference(backing)
        if free_edge.is_empty or free_edge.length < 0.25:
            free_edge = outer_boundary
    else:
        free_edge = outer_boundary

    outer_dividers = [divider.line for divider in group["dividers"] if divider.band == 0]
    divider_seams = unary_union(outer_dividers) if outer_dividers else LineString()
    max_depth_m = max(1.5, _max_inscribed_width(group["shrub"], tolerance=0.05))
    return {
        "shrub": group["shrub"],
        "core": core_geom,
        "bands": bands_list,
        "layer_count": layer_count,
        "outer_band": outer_band,
        "mid_band": mid_band,
        "inner_band": inner_band,
        "free_edge": free_edge,
        "divider_seams": divider_seams,
        "max_depth_m": float(max_depth_m),
    }


def _max_inscribed_width(geom, tolerance=0.05):
    parts = list(polygons(geom))
    if not parts:
        return 0.0
    return float(max(2.0 * shapely.maximum_inscribed_circle(poly, tolerance=tolerance).length for poly in parts))


def _exterior_coords(geom):
    parts = list(polygons(geom))
    if not parts:
        return np.empty((0, 2), dtype=float)
    return np.vstack([np.asarray(poly.exterior.coords, dtype=float) for poly in parts])


def preferred_zone_sequence(tier_name, group_zones):
    """Return ordered candidate support polygons for a canonical tier on a multi-layer shrub group."""
    canon = canonical_tier(tier_name)
    bands_list = group_zones["bands"]
    core_geom = group_zones["core"]
    shrub_geom = group_zones["shrub"]
    outer_band = group_zones["outer_band"]
    mid_band = group_zones["mid_band"]
    inner_band = group_zones["inner_band"]
    band_count = len(bands_list)

    if band_count == 0:
        raw = [("core", core_geom), ("shrub", shrub_geom)]
    elif canon == "high":
        raw = [("core", core_geom), ("inner_band", inner_band), ("shrub", shrub_geom)]
    elif canon == "mid":
        if band_count >= 3:
            deep_mid = unary_union([*bands_list[band_count // 2 :], core_geom])
            raw = [
                ("inner_mid_and_core", deep_mid),
                ("mid_band", mid_band),
                ("core", core_geom),
                ("shrub", shrub_geom),
            ]
        elif band_count == 2:
            raw = [
                ("mid_and_core", unary_union([mid_band, core_geom])),
                ("core", core_geom),
                ("shrub", shrub_geom),
            ]
        else:
            raw = [("core", core_geom), ("outer_band", outer_band), ("shrub", shrub_geom)]
    elif canon == "low":
        if band_count >= 3:
            mid_bands = unary_union(bands_list[1:])
            front_mid = unary_union(bands_list[: max(2, band_count - 1)])
            raw = [
                ("mid_bands", mid_bands),
                ("mid_band", mid_band),
                ("front_mid_bands", front_mid),
                ("outer_band", outer_band),
                ("shrub", shrub_geom),
            ]
        elif band_count == 2:
            raw = [
                ("mid_band", mid_band),
                ("mid_and_outer", unary_union([mid_band, outer_band])),
                ("shrub", shrub_geom),
            ]
        else:
            raw = [("core", core_geom), ("outer_and_core", unary_union([outer_band, core_geom])), ("outer_band", outer_band), ("shrub", shrub_geom)]
    else:
        if band_count >= 2:
            raw = [("outer_band", outer_band), ("mid_band", mid_band), ("shrub", shrub_geom)]
        else:
            raw = [("outer_band", outer_band), ("shrub", shrub_geom)]

    result = []
    for label, geom in raw:
        if geom is not None and not geom.is_empty and geom.area > 1e-6:
            result.append((label, geom))
    return result


def validate_canopy_stock(canopy_cfg):
    raw_stock = canopy_cfg.get("stock")
    if raw_stock == "default" or (raw_stock is None and canopy_cfg.get("use_default_stock")):
        raw_stock = RULES["default_zhejiang_stock"]
    if not isinstance(raw_stock, dict) or not raw_stock:
        raise ValueError("canopy.stock 必须登记高/中/低乔木（及可选灌木球）苗木规格")

    tier_defaults = RULES["tiers"]
    normalized = {}
    for species, row in raw_stock.items():
        if not isinstance(species, str) or not species.strip() or not isinstance(row, dict):
            raise ValueError("canopy.stock 含无效品种行")
        role = row.get("role") or row.get("tier")
        if role not in WOODY_ROLES:
            raise ValueError(f"{species} 的 role 须为 high/mid/low/ball（兼容 upper/small）")
        canon = canonical_tier(role)
        source = row.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"{species} 缺少苗木规格来源 source")
        crown_m = positive(row["crown_m"], f"{species} crown_m")
        soil_default = tier_defaults[canon]["default_soil_radius_m"]
        soil_radius_m = positive(row.get("soil_radius_m", soil_default), f"{species} soil_radius_m")
        height_range = tier_defaults[canon]["height_range_m"]
        height_m = positive(
            row.get("height_m", round((height_range[0] + height_range[1]) / 2.0, 2)),
            f"{species} height_m",
        )
        normalized[species] = {
            "species": species,
            "role": role,
            "tier": canon,
            "crown_m": float(crown_m),
            "height_m": float(height_m),
            "soil_radius_m": float(soil_radius_m),
            "source": source.strip(),
        }
    return normalized


def _sample_points_in_geom(geom, step_m, soil_inset_m, domain_safe):
    clipped = geom.intersection(domain_safe)
    parts = list(polygons(clipped))
    if not parts:
        return np.empty((0, 2), dtype=float)
    chunks = []
    for poly in parts:
        inner_center = shapely.maximum_inscribed_circle(poly, tolerance=0.03).coords[0]
        min_x, min_y, max_x, max_y = poly.bounds
        xs = np.arange(min_x + step_m / 2.0, max_x, step_m)
        ys = np.arange(min_y + step_m / 2.0, max_y, step_m)
        if len(xs) and len(ys):
            grid_x, grid_y = np.meshgrid(xs, ys)
            grid_x = grid_x + ((np.arange(len(ys)) % 2) * 0.5 * step_m)[:, None]
            inside = shapely.contains_xy(poly, grid_x, grid_y)
            chunks.extend(zip(grid_x[inside], grid_y[inside]))
        if poly.covers(Point(inner_center)):
            chunks.append(inner_center)
    if not chunks:
        return np.empty((0, 2), dtype=float)
    return np.asarray(chunks, dtype=float)


def _estimate_group_counts(group_zones, stock, include_shrub_balls):
    shrub_poly = group_zones["shrub"]
    width_m = _max_inscribed_width(shrub_poly, tolerance=0.04)
    area_m2 = shrub_poly.area
    by_tier = {}
    for species, row in stock.items():
        by_tier.setdefault(row["tier"], species)

    estimated = {}
    if width_m >= 3.5 and "high" in by_tier:
        high_n = max(1, min(4, round(area_m2 / 95.0)))
        estimated[by_tier["high"]] = high_n
    if width_m >= 2.2 and "mid" in by_tier:
        mid_n = max(1, min(4, round(area_m2 / 75.0)))
        estimated[by_tier["mid"]] = mid_n
    if width_m >= 1.6 and "low" in by_tier:
        base_low = max(1, min(5, round(area_m2 / (62.0 if not include_shrub_balls else 78.0))))
        estimated[by_tier["low"]] = base_low
    if include_shrub_balls and width_m >= 1.8 and "ball" in by_tier:
        ball_n = max(2, min(6, round(area_m2 / 55.0)))
        estimated[by_tier["ball"]] = ball_n
    return estimated


def _host_band_label(point_geom, group_zones):
    if group_zones["core"] is not None and group_zones["core"].covers(point_geom):
        return "core"
    for idx, band_geom in enumerate(group_zones["bands"], 1):
        if band_geom.covers(point_geom):
            return f"band_{idx}"
    return "shrub"


def _host_species_label(point_geom, face_records):
    for label, poly in face_records:
        if poly.covers(point_geom):
            return label
    return ""


def place_layered_canopy_on_groups(doc, built_entries, brief, domain, *, shrub_balls_override=None):
    """Overlay high/mid/low trees and optional shrub balls directly on multi-layer shrub bands."""
    canopy_cfg = brief["canopy"]
    stock = validate_canopy_stock(canopy_cfg)
    model = doc.modelspace()
    if CANOPY_APP not in doc.appids:
        doc.appids.new(CANOPY_APP)

    global_view = np.asarray(xy(canopy_cfg["view_from_m"]), dtype=float) if "view_from_m" in canopy_cfg else None
    crown_clear_geoms = []
    for clear_item in canopy_cfg.get("crown_clear", []):
        from shapely.geometry import shape as _shape
        crown_clear_geoms.append(_shape(clear_item))
    crown_clear = unary_union(crown_clear_geoms) if crown_clear_geoms else Polygon()
    per_group_cfg = {}
    for idx, item in enumerate(canopy_cfg.get("groups", [])):
        key = item.get("group_id") if "group_id" in item else item.get("group_index", idx)
        per_group_cfg[key] = item

    all_placed = []
    group_reports = []
    omitted_balls_total = Counter()
    issues = []

    for idx, entry in enumerate(built_entries):
        group_id = entry["id"]
        group = entry["group"]
        spec = entry["spec"]
        face_records = entry["faces"]
        zones = band_zones_for_shrub_group(group, domain=domain)
        gcfg = per_group_cfg.get(group_id, per_group_cfg.get(idx, {}))
        local_balls = resolve_shrub_balls_option(
            brief,
            section=canopy_cfg,
            site=gcfg if isinstance(gcfg, dict) else None,
            cli_override=shrub_balls_override,
        )

        if "counts" in gcfg:
            raw_counts = dict(gcfg["counts"])
        elif gcfg.get("auto", True):
            raw_counts = _estimate_group_counts(zones, stock, local_balls)
        else:
            raw_counts = {}

        for species in raw_counts:
            if species not in stock:
                raise ValueError(f"组团 {group_id} 指定了未在 canopy.stock 登记的品种：{species}")

        omitted_here = {}
        effective_counts = {}
        for species, qty in raw_counts.items():
            qty_int = count(qty, f"{group_id}.{species}")
            if stock[species]["tier"] == "ball" and not local_balls:
                if qty_int > 0:
                    omitted_here[species] = qty_int
                    omitted_balls_total[species] += qty_int
                continue
            if qty_int > 0:
                effective_counts[species] = qty_int

        shrub_poly = zones["shrub"]
        coords = _exterior_coords(shrub_poly)
        origin = np.asarray(shrub_poly.centroid.coords[0], dtype=float)
        centered = coords - origin
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        along = vh[0]
        back = np.array([-along[1], along[0]])
        view_pt = np.asarray(xy(gcfg["view_from_m"]), dtype=float) if "view_from_m" in gcfg else global_view
        if view_pt is not None and np.dot(view_pt - origin, back) > 0:
            back = -back
        u_vals = centered @ along
        v_vals = centered @ back
        u_min, u_max = float(np.min(u_vals)), float(np.max(u_vals))
        v_min, v_max = float(np.min(v_vals)), float(np.max(v_vals))
        focus_pt = np.asarray(xy(gcfg["focus_m"]), dtype=float) if "focus_m" in gcfg else None
        free_edge = zones["free_edge"]
        divider_seams = zones["divider_seams"]
        depth_scale = max(3.0, float(zones["max_depth_m"]))
        spec_widths = group.get("applied_widths_m", spec.get("widths_m")) or []
        outer_band_w = float(spec_widths[0]) if spec_widths else max(1.0, min(1.45, depth_scale * 0.18))
        mid_target_d = max(2.05, min(3.85, depth_scale * 0.52))
        low_target_d = max(1.55, min(2.45, max(outer_band_w + 0.55, depth_scale * 0.30)))
        ball_target_d = max(0.62, min(0.92, outer_band_w * 0.58))

        free_edge_parts = []
        if not free_edge.is_empty:
            if free_edge.geom_type == "LineString":
                free_edge_parts = [free_edge]
            elif hasattr(free_edge, "geoms"):
                free_edge_parts = [g for g in free_edge.geoms if g.geom_type == "LineString" and g.length > 0.5]
        main_free_line = max(free_edge_parts, key=lambda ln: ln.length) if free_edge_parts else None

        placed_here = []
        shortfalls = {}
        ordered_species = sorted(
            effective_counts.keys(),
            key=lambda name: (TIER_ORDER.index(stock[name]["tier"]), -stock[name]["crown_m"], name),
        )
        tier_totals = Counter()
        for sp_name, qty_val in effective_counts.items():
            tier_totals[stock[sp_name]["tier"]] += qty_val
        tier_seen = Counter()

        # Plan balanced 2-3 ball clusters across distinct free-edge stations (avoid 1D bead rows).
        ball_total = tier_totals.get("ball", 0)
        cluster_sizes = []
        rem_balls = ball_total
        while rem_balls > 0:
            if rem_balls == 4:
                cluster_sizes.extend([2, 2])
                rem_balls = 0
            elif rem_balls >= 3:
                cluster_sizes.append(3)
                rem_balls -= 3
            else:
                cluster_sizes.append(rem_balls)
                rem_balls = 0
        ball_cluster_map = []
        for cid, csize in enumerate(cluster_sizes):
            for pos_in_cluster in range(csize):
                ball_cluster_map.append((cid, pos_in_cluster, csize))
        ball_cluster_members = {cid: [] for cid in range(len(cluster_sizes))}
        ball_cluster_anchors = []

        for species in ordered_species:
            row = stock[species]
            tier = row["tier"]
            desired = effective_counts[species]
            if tier == "ball":
                primary_inset = max(row["soil_radius_m"] + 0.15, min(0.52, row["crown_m"] * 0.36))
            else:
                primary_inset = max(min(0.45, row["soil_radius_m"] * 0.85), 0.30)
            fallback_inset = min(0.25, row["soil_radius_m"] * 0.6)
            road_inset = max(row["soil_radius_m"], 0.90 if tier in ("high", "mid") else (0.70 if tier == "low" else row["soil_radius_m"]))
            domain_safe_primary = domain.buffer(-road_inset)
            domain_safe_fallback = domain.buffer(-row["soil_radius_m"])
            if not crown_clear.is_empty:
                clear_buf = crown_clear.buffer(row["crown_m"] / 2.0 + 0.05)
                domain_safe_primary = domain_safe_primary.difference(clear_buf)
                domain_safe_fallback = domain_safe_fallback.difference(clear_buf)
            soil_safe = domain_safe_primary.intersection(shrub_poly.buffer(-primary_inset))
            soil_safe_fallback = domain_safe_fallback.intersection(shrub_poly.buffer(-fallback_inset))
            step_m = max(0.22 if tier == "ball" else 0.32, row["crown_m"] * (0.16 if tier == "ball" else 0.20))
            zone_seq = preferred_zone_sequence(tier, zones)

            if tier == "high":
                free_min_primary = max(2.2, min(3.4, depth_scale * 0.28)) if depth_scale >= 5.5 else 1.4
                free_max_primary = None
            elif tier == "mid":
                free_min_primary = max(1.65, min(2.5, depth_scale * 0.22)) if depth_scale >= 5.0 else 1.15
                free_max_primary = None
            elif tier == "low":
                free_min_primary = max(1.22, row["soil_radius_m"] + 0.72) if depth_scale >= 4.2 else 0.85
                free_max_primary = None
            else:
                free_min_primary = max(0.45, row["soil_radius_m"] + 0.18)
                free_max_primary = max(1.28, outer_band_w + 0.20)

            for plant_idx in range(desired):
                chosen = None
                chosen_zone_name = None
                tier_idx = tier_seen[tier]
                tier_total = max(1, tier_totals[tier])
                frac_u = (tier_idx + 0.5) / tier_total
                if tier_total >= 2:
                    frac_u = 0.14 + 0.72 * frac_u
                depth_v = RULES["tiers"][tier]["depth_fraction"]
                depth_v += 0.08 * math.sin(2.3 * tier_idx + (0.7 if tier == "mid" else 0.0))
                target = origin + along * (u_min + frac_u * (u_max - u_min)) + back * (v_min + depth_v * (v_max - v_min))
                if tier == "high" and tier_idx == 0 and focus_pt is not None:
                    target = focus_pt

                cid = 0
                pos_in_cluster = 0
                csize = 1
                local_ball_target_d = ball_target_d
                if tier == "ball":
                    cid, pos_in_cluster, csize = ball_cluster_map[min(tier_idx, len(ball_cluster_map) - 1)]
                    n_clusters = max(1, len(cluster_sizes))
                    stagger_offsets = (-0.12, 0.24, -0.04)
                    local_ball_target_d = max(0.54, min(1.18, ball_target_d + stagger_offsets[pos_in_cluster % 3]))
                    members = ball_cluster_members[cid]
                    if pos_in_cluster == 0:
                        if main_free_line is not None and main_free_line.length > 4.0:
                            station_frac = (cid + 0.5) / n_clusters
                            if n_clusters >= 2:
                                station_frac = 0.24 + 0.52 * (cid / (n_clusters - 1))
                            else:
                                station_frac = 0.42
                            edge_pt = main_free_line.interpolate(station_frac, normalized=True)
                            target = np.asarray([edge_pt.x, edge_pt.y], dtype=float)
                        elif focus_pt is not None and cid == 0:
                            target = focus_pt - back * (row["crown_m"] * 1.4)
                    elif members:
                        anchor_xy = np.asarray(members[0], dtype=float)
                        if len(members) == 1:
                            offset_u, offset_v = (1.15 if cid % 2 == 0 else -1.15), 0.48
                        else:
                            offset_u, offset_v = (-0.65 if cid % 2 == 0 else 0.65), -0.95
                        target = anchor_xy + row["crown_m"] * (offset_u * along + offset_v * back)

                passes = (
                    (soil_safe, True),
                    (soil_safe_fallback, False),
                )
                for safe_mask, strict_depth in passes:
                    if safe_mask.is_empty:
                        continue
                    for zone_label, zone_geom in zone_seq:
                        pts = _sample_points_in_geom(zone_geom, step_m, row["soil_radius_m"], safe_mask)
                        if not len(pts):
                            continue
                        valid = np.ones(len(pts), dtype=bool)
                        for other in all_placed:
                            min_gap = tier_spacing_gap(
                                tier,
                                row["crown_m"],
                                row["soil_radius_m"],
                                other["tier"],
                                other["crown_m"],
                                other["soil_radius_m"],
                                same_parcel=(other["group_id"] == group_id),
                                form="lawn_edge",
                            )
                            valid &= np.sum((pts - other["xy_m"]) ** 2, axis=1) >= min_gap**2
                        if not valid.any():
                            continue

                        valid_pts = pts[valid]
                        edge_dists = np.array([free_edge.distance(Point(pt)) for pt in valid_pts], dtype=float)
                        if strict_depth:
                            depth_ok = edge_dists >= free_min_primary
                            if free_max_primary is not None:
                                depth_ok &= edge_dists <= free_max_primary
                            if depth_ok.any():
                                valid_pts = valid_pts[depth_ok]
                                edge_dists = edge_dists[depth_ok]
                            else:
                                continue

                        dist_target = np.linalg.norm(valid_pts - target, axis=1)
                        same_tier_here = [np.asarray(item["xy_m"], dtype=float) for item in placed_here if item["tier"] == tier]

                        if tier == "high":
                            score = 0.55 * dist_target - 0.85 * np.minimum(edge_dists, max(4.8, depth_scale * 0.85))
                            if same_tier_here:
                                min_same = np.min([np.linalg.norm(valid_pts - c, axis=1) for c in same_tier_here], axis=0)
                                score = score - 0.45 * np.minimum(min_same, 12.0)
                        elif tier == "mid":
                            score = 0.65 * dist_target + 0.75 * np.abs(edge_dists - mid_target_d)
                            if same_tier_here:
                                min_same = np.min([np.linalg.norm(valid_pts - c, axis=1) for c in same_tier_here], axis=0)
                                score = score - 0.32 * np.minimum(min_same, 9.5)
                        elif tier == "low":
                            score = 0.60 * dist_target + 1.15 * np.abs(edge_dists - low_target_d)
                            if same_tier_here:
                                min_same = np.min([np.linalg.norm(valid_pts - c, axis=1) for c in same_tier_here], axis=0)
                                score = score - 0.30 * np.minimum(min_same, 8.5)
                        else:
                            score = 0.55 * dist_target + 1.35 * np.abs(edge_dists - local_ball_target_d)
                            members = ball_cluster_members[cid]
                            if pos_in_cluster == 0 and ball_cluster_anchors:
                                min_anchor = np.min([np.linalg.norm(valid_pts - a, axis=1) for a in ball_cluster_anchors], axis=0)
                                score = score - 0.50 * np.minimum(min_anchor, 10.0)
                            elif members:
                                d_anchor = np.linalg.norm(valid_pts - np.asarray(members[0], dtype=float), axis=1)
                                desired_span = row["crown_m"] * (1.45 if pos_in_cluster == 1 else 1.75)
                                score = score + 1.10 * np.abs(d_anchor - desired_span)
                                if len(members) >= 2:
                                    # Reward asymmetric scalene triangle rather than collinear bead row.
                                    p0 = np.asarray(members[0], dtype=float)
                                    p1 = np.asarray(members[1], dtype=float)
                                    v01 = p1 - p0
                                    len01 = max(1e-6, float(np.linalg.norm(v01)))
                                    u01 = v01 / len01
                                    rel = valid_pts - p0
                                    perp = np.abs(rel[:, 0] * u01[1] - rel[:, 1] * u01[0])
                                    score = score - 0.95 * np.minimum(perp, row["crown_m"] * 0.95)
                            if not divider_seams.is_empty:
                                seam_dists = np.array([divider_seams.distance(Point(pt)) for pt in valid_pts], dtype=float)
                                score = score + 0.35 * np.minimum(seam_dists, 3.0)
                            woody_here = [item["xy_m"] for item in placed_here if item["tier"] != "ball"]
                            if woody_here:
                                nearest_tree = np.min(
                                    [np.linalg.norm(valid_pts - center, axis=1) for center in woody_here],
                                    axis=0,
                                )
                                score = score + 0.20 * np.abs(nearest_tree - 2.4)

                        if tier in ("high", "mid"):
                            clearance = shapely.distance(shapely.points(valid_pts), shrub_poly.boundary)
                            score -= .45 * np.minimum(clearance, max(outer_band_w * 2., depth_scale * .5))
                        best_idx = int(np.argmin(score))
                        chosen = valid_pts[best_idx].tolist()
                        chosen_zone_name = zone_label
                        break
                    if chosen is not None:
                        break

                if chosen is None:
                    break
                tier_seen[tier] += 1
                if tier == "ball":
                    ball_cluster_members[cid].append(chosen)
                    if pos_in_cluster == 0:
                        ball_cluster_anchors.append(np.asarray(chosen, dtype=float))

                pt_geom = Point(chosen)
                host_band = _host_band_label(pt_geom, zones)
                host_species = _host_species_label(pt_geom, face_records)
                dist_free = round(float(free_edge.distance(pt_geom)), 3)
                layer_name = GROUPS_LAYER_MAP[tier]
                if layer_name not in doc.layers:
                    doc.layers.new(layer_name, dxfattribs={"color": GROUPS_LAYER_COLORS[layer_name]})
                radius = row["crown_m"] / 2.0
                circle = model.add_circle(chosen, radius, dxfattribs={"layer": layer_name})
                circle.set_xdata(
                    CANOPY_APP,
                    [
                        (1000, str(group_id)),
                        (1000, species),
                        (1000, tier),
                        (1000, host_band),
                        (1000, host_species),
                        (1040, row["height_m"]),
                        (1040, row["crown_m"]),
                    ],
                )
                tick = max(0.14, min(0.28, radius * 0.14))
                model.add_line((chosen[0] - tick, chosen[1]), (chosen[0] + tick, chosen[1]), dxfattribs={"layer": layer_name})
                model.add_line((chosen[0], chosen[1] - tick), (chosen[0], chosen[1] + tick), dxfattribs={"layer": layer_name})

                record = {
                    "group_id": group_id,
                    "species": species,
                    "role": row["role"],
                    "tier": tier,
                    "xy_m": [round(chosen[0], 4), round(chosen[1], 4)],
                    "crown_m": row["crown_m"],
                    "height_m": row["height_m"],
                    "soil_radius_m": row["soil_radius_m"],
                    "host_band": host_band,
                    "host_species": host_species,
                    "selected_support": chosen_zone_name,
                    "dist_to_free_edge_m": dist_free,
                    "source": row["source"],
                    "layer": layer_name,
                    "handle": circle.dxf.handle,
                }
                all_placed.append(record)
                placed_here.append(record)

            actual_n = sum(1 for item in placed_here if item["species"] == species)
            if actual_n < desired:
                shortfalls[species] = desired - actual_n

        if shortfalls:
            issues.append(
                f"组团 {group_id} 未能落位：" + "、".join(f"{name} {qty} 株" for name, qty in shortfalls.items())
            )
        group_reports.append(
            {
                "group_id": group_id,
                "shrub_layer_count": zones["layer_count"],
                "shrub_balls_enabled": local_balls,
                "transition_mode": "shrub_balls_with_layered_shrubs" if local_balls else "multi_layer_shrub_bands_and_low_trees",
                "tier_counts": summarize_tiers(placed_here),
                "omitted_balls": omitted_here,
                "shortfalls": shortfalls,
                "placements": placed_here,
            }
        )

    summary = summarize_tiers(all_placed)
    tier_depth_stats = {}
    for tier_key in TIER_ORDER:
        vals = [item["dist_to_free_edge_m"] for item in all_placed if item["tier"] == tier_key]
        if vals:
            arr = np.asarray(vals, dtype=float)
            tier_depth_stats[tier_key] = {
                "count": len(vals),
                "min_m": round(float(np.min(arr)), 3),
                "median_m": round(float(np.median(arr)), 3),
                "max_m": round(float(np.max(arr)), 3),
            }
    effective_balls = any(item["shrub_balls_enabled"] for item in group_reports)
    return {
        "include_shrub_balls": bool(effective_balls),
        "transition_mode": "shrub_balls_with_layered_shrubs" if effective_balls else "multi_layer_shrub_bands_and_low_trees",
        "tier_summary": summary,
        "tier_depth_stats_m": tier_depth_stats,
        "omitted_balls": dict(omitted_balls_total),
        "groups": group_reports,
        "placements": all_placed,
        "issues": issues,
        "status": "review" if issues else "ok",
    }

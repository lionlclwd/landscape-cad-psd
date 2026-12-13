"""Lay out a reviewed residential planting plan, keeping each soil parcel accountable."""
import math
import os
import tempfile
from collections import Counter
from pathlib import Path

import ezdxf
import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon, shape
from shapely.ops import polygonize

from ground_patterns import polygons
from layered_canopy import (
    RESIDENTIAL_LAYER_MAP,
    TIER_ORDER,
    band_zones_for_shrub_group,
    canonical_tier,
    dxf_layer_for_residential_role,
    preferred_zone_sequence,
    resolve_shrub_balls_option,
    summarize_tiers,
    tier_spacing_gap,
)
from planting_design import apportion
from planting_constraints import read_constraints
from shrub_sites import axes, bands, read_areas
from site_planting import count, number, positive, xy


FORMS = {"row", "frontage", "grove", "island", "lawn_edge", "gateway", "low", "open"}
LAYERS = dict(RESIDENTIAL_LAYER_MAP)
APP = "RESIDENTIAL_PLANTING"


def evidenced_faces(lines, seed_points, snap_m):
    """Only accept bounded faces containing an independently identified planting point."""
    index = shapely.STRtree([Point(p) for p in seed_points])
    network = shapely.union_all(lines, grid_size=positive(snap_m, "snap_m"))
    return [p for p in polygonize(network) if len(index.query(p, predicate="contains"))]


def stocked(config):
    rows = config["stock"]
    for species, row in rows.items():
        if not species.strip() or not row.get("source") or row["role"] not in {*LAYERS, "ground"}:
            raise ValueError(f"{species} 缺少种植层次或规格依据")
        if row["role"] in LAYERS:
            positive(row["crown_m"], species + " 冠径")
            positive(row["soil_radius_m"], species + " 树心至土边最小距离")
        if "height_m" in row:
            positive(row["height_m"], species + " 高度")
    return rows


def _band_proportions(n):
    if n == 2:
        return [0.64, 0.36]
    if n == 3:
        return [0.48, 0.22, 0.30]
    raw = [0.34] + [0.40 / (n - 2)] * (n - 2) + [0.26]
    total = sum(raw)
    return [v / total for v in raw]


def floor_plan(part, site, reservations, stock, *, include_shrub_balls=True,
               brief=None, shrub_linework_overrides=None):
    """Keep low openings continuous; fit shared curves to the remaining actual soil."""
    from shrub_linework import (
        build_group,
        parse_shrub_layers_option,
        parse_shrub_widths_option,
        recommend_shrub_layers_for_width,
        resolve_shrub_linework_spec,
    )
    form = site["form"]
    palette = site["floor"]
    if not palette or any(stock[n]["role"] != "ground" for n in palette):
        raise ValueError(f"{site['id']} 缺少下层品种")
    rest = part
    faces = []
    for item, zone in reservations:
        overlap = rest.intersection(zone)
        faces.extend((item["floor"], p) for p in polygons(overlap))
        rest = rest.difference(zone)
    groups = []
    if site.get("shrub_groups"):
        for g_idx, spec in enumerate(site["shrub_groups"], 1):
            if rest.is_empty:
                break
            walls = shapely.union_all([shape(v) for v in spec.get("wall_edges", [])])
            site_lw = {
                k: site[k]
                for k in ("shrub_layers", "layer_count", "widths_m", "shrub_widths_m", "band_scale",
                          "auto_dividers", "divider_mode", "divider_spacing_m", "dividers_per_band",
                          "divider_sagitta_ratio", "divider_lead", "outer_style", "outer_scene",
                          "outer_end_style", "outer_curb_join")
                if k in site
            }
            merged_spec = {**site_lw, **spec}
            gid = spec.get("id")
            if gid is None:
                ov_map = ((shrub_linework_overrides or {}).get("group_overrides") or {})
                brief_ov_map = (((brief or {}).get("shrub_linework") or {}).get("group_overrides") or {})
                candidate_id = f"{site['id']}-G{g_idx}"
                if candidate_id in ov_map or candidate_id in brief_ov_map:
                    gid = candidate_id
                else:
                    gid = site["id"]
            resolved_lw = resolve_shrub_linework_spec(
                rest, merged_spec, brief=brief, overrides=shrub_linework_overrides, tolerance=.003, group_id=gid
            )
            spec_species = spec.get("species", [])
            band_palette_sizes = [
                len(spec_species[idx]) if idx < len(spec_species) and spec_species[idx] else len(palette)
                for idx in range(len(resolved_lw["widths_m"]))
            ]
            group = build_group(
                rest,
                spec["outer"],
                resolved_lw["widths_m"],
                spec.get("dividers", []),
                tolerance=.003,
                outer_radius=resolved_lw["outer_radius_m"],
                return_radii=resolved_lw["return_radii_m"],
                min_component_area=resolved_lw["min_component_area_m2"],
                min_component_width=resolved_lw["min_component_width_m"],
                wall_edges=walls,
                divider_mode=resolved_lw["divider_mode"],
                divider_spacing_m=resolved_lw["divider_spacing_m"],
                dividers_per_band=resolved_lw["dividers_per_band"],
                divider_sagitta_ratio=resolved_lw["divider_sagitta_ratio"],
                divider_lead=resolved_lw["divider_lead"],
                prune_out_of_range_dividers=resolved_lw["adjusted"],
                band_palette_sizes=band_palette_sizes,
                **resolved_lw["outer_options"],
            )
            host = group["shrub"]
            group["id"] = spec.get("id", f"{site['id']}-G{g_idx}")
            group["divider_mode"] = resolved_lw["divider_mode"]
            groups.append(group)
            for p in polygons(group["core"]):
                faces.append((spec["core_species"], p))
            for i, band in enumerate(group["parts"]):
                for j,p in enumerate(band):
                    sec_idx = group["sector_indices"][i][j]
                    band_pal = spec_species[i] if i < len(spec_species) and spec_species[i] else palette
                    if sec_idx < len(band_pal):
                        sp_name = band_pal[sec_idx]
                    else:
                        fallback_pool = [*band_pal, *[n for n in palette if n not in band_pal]]
                        sp_name = fallback_pool[sec_idx % len(fallback_pool)]
                    faces.append((sp_name, p))
            rest = rest.difference(host)
        if any(stock[n]["role"] != "ground" for n,p in faces):
            raise ValueError(f"{site['id']} 分种面须使用已核下层苗木")
        faces.extend((palette[0], p) for p in polygons(rest))
        return merged_faces(faces), groups

    brief_lw = (brief.get("shrub_linework") or {}) if isinstance(brief, dict) else {}
    ov = shrub_linework_overrides or {}
    site_id = site["id"]
    cli_site_ov = (ov.get("group_overrides") or {}).get(site_id) or {}
    brief_site_ov = (brief_lw.get("group_overrides") or {}).get(site_id) or {}

    def _pick(*vals):
        for v in vals:
            if v is not None:
                return v
        return None

    cli_site_widths = _pick(cli_site_ov.get("widths_m"), cli_site_ov.get("shrub_widths_m"))
    cli_global_widths = _pick(ov.get("widths_m"), ov.get("shrub_widths_m"))
    cli_site_layers = _pick(cli_site_ov.get("shrub_layers"), cli_site_ov.get("layer_count"))
    cli_global_layers = _pick(ov.get("shrub_layers"), ov.get("layer_count"))

    if cli_site_widths is not None and cli_site_layers is None:
        raw_layers = None
    elif cli_global_widths is not None and cli_site_layers is None and cli_global_layers is None:
        raw_layers = None
    else:
        raw_layers = _pick(
            cli_site_layers,
            cli_global_layers,
            site.get("shrub_layers"),
            site.get("layer_count"),
            brief_site_ov.get("shrub_layers"),
            brief_site_ov.get("layer_count"),
            brief_lw.get("shrub_layers"),
            brief_lw.get("layer_count"),
        )
    requested_layers = parse_shrub_layers_option(raw_layers)
    raw_widths = _pick(
        cli_site_widths,
        cli_global_widths,
        site.get("widths_m"),
        site.get("shrub_widths_m"),
        brief_site_ov.get("widths_m"),
        brief_site_ov.get("shrub_widths_m"),
        brief_lw.get("widths_m"),
        brief_lw.get("shrub_widths_m"),
    )
    custom_widths = parse_shrub_widths_option(raw_widths) if raw_widths is not None else None
    band_scale = float(
        _pick(
            cli_site_ov.get("band_scale"),
            ov.get("band_scale"),
            site.get("band_scale"),
            brief_site_ov.get("band_scale"),
            brief_lw.get("band_scale"),
            1.0,
        )
    )
    if not math.isfinite(band_scale) or band_scale <= 0:
        raise ValueError("band_scale 须为正数")

    for patch in polygons(rest):
        # A survey sliver at a low-zone edge can inherit that lower planting.
        # Keep its area and merge only across a shared boundary.
        if faces and patch.area < .25:
            contact, name = max((g.boundary.intersection(patch.boundary).length, n) for n, g in faces)
            if contact > 1e-7:
                faces.append((name, patch))
                continue
        names = list(dict.fromkeys(palette))
        if form in ("low", "open", "row") or len(names) == 1:
            faces.append((names[0], patch))
            continue
        width = 2 * shapely.maximum_inscribed_circle(patch, tolerance=.04).length
        band = positive(site.get("min_band_m", 1.), "min_band_m")
        eff_band = band
        if "min_band_m" not in site:
            if custom_widths:
                eff_band = min(band, max(0.35, min(custom_widths) * band_scale * 0.88))
            elif band_scale < 1.0:
                eff_band = min(band, max(0.35, band * band_scale * 0.88))
        def usable(p):
            return p.area >= eff_band**2 and not p.buffer(-eff_band/2).is_empty
        along, back = axes(patch, site)
        if form == "frontage":
            # The single change of species goes across the long bed at a widened end.
            along, back = back, -along
        if requested_layers == "auto":
            max_bands = recommend_shrub_layers_for_width(width)
        elif isinstance(requested_layers, int):
            max_bands = requested_layers
        elif custom_widths is not None:
            max_bands = len(custom_widths) + 1
        else:
            max_bands = 3 if (form != "frontage" or not include_shrub_balls) else 2
        n = min(len(names), max(1, int(width / eff_band)), max(1, max_bands))
        while n > 1:
            if form == "island":
                # A broad shoulder carries a core. Each inward offset follows the same edge.
                free = patch
                trial = []
                for i in range(n-1):
                    if custom_widths and i < len(custom_widths):
                        step_w = custom_widths[i] * band_scale
                    else:
                        step_w = max(band, width * (.14 if i == 0 else .11)) * band_scale
                    inner = free.buffer(-step_w)
                    trial.extend((names[i], p) for p in polygons(free.difference(inner)))
                    free = inner
                trial.extend((names[n-1], p) for p in polygons(free))
            else:
                trial, _ = bands(patch, names[:n], _band_proportions(n),
                                 along, back, 1.5)
            for _, fragment in sorted(trial, key=lambda pair: pair[1].area):
                if usable(fragment):
                    continue
                index = next((j for j, (_, geom) in enumerate(trial) if geom is fragment), None)
                if index is None:
                    continue
                neighbours = [(geom.boundary.intersection(fragment.boundary).length, j)
                              for j, (_, geom) in enumerate(trial) if j != index]
                if neighbours and max(neighbours)[0] > 1e-7:
                    j = max(neighbours)[1]
                    name, neighbour = trial[j]
                    trial[j] = (name, neighbour.union(fragment))
                    trial.pop(index)
            if len({name for name, p in trial}) == n and all(usable(p) for _, p in trial):
                faces.extend(trial)
                break
            n -= 1
        else:
            faces.append((names[0], patch))
    # Drop construction seams between identical matrices at adjoining openings.
    return merged_faces(faces), groups


def merged_faces(faces):
    # Snap sub-micron spikes together before the native DWG/DXF precision round trip.
    return [(name, p) for name in dict.fromkeys(n for n, _ in faces)
            for p in polygons(shapely.union_all([g for n, g in faces if n == name], grid_size=1e-7))]


def draw_shrub_groups(doc, groups, key):
    from shrub_linework import add_divider, cad_linework, rings
    m = doc.modelspace()
    handles, shared = [], []
    for index, group in enumerate(groups, 1):
        cad_levels, cad_joints = cad_linework(group, .003)
        for depth, level in enumerate(group["levels"]):
            layer = "SHRUB-EDGE" if depth == 0 else f"SHRUB-OFFSET-{depth}"
            if layer not in doc.layers:
                doc.layers.new(layer,dxfattribs={"color":3 if depth==0 else 92,"lineweight":35 if depth==0 else 18})
            for ring, vertices in zip(rings(level), cad_levels[depth]):
                e = m.add_lwpolyline(vertices,format="xyb",close=True,dxfattribs={"layer":layer})
                e.set_xdata(APP,[(1000,key),(1070,index),(1070,depth)])
                handles.append(e.dxf.handle)
                shared.append(ring)
        for s, joint in zip(group["dividers"], cad_joints):
            if "SHRUB-DIVIDER" not in doc.layers:
                doc.layers.new("SHRUB-DIVIDER",dxfattribs={"color":32,"lineweight":18})
            e = add_divider(m,"SHRUB-DIVIDER",*joint)
            e.set_xdata(APP,[(1000,key),(1070,index),(1070,s.band)])
            handles.append(e.dxf.handle)
            shared.append(s.line)
    return handles, shapely.union_all(shared)


def candidates(poly, site, forbidden, stock):
    # The root zone stays in soil. Crown overhang into ordinary adjacent ground is allowed.
    rim = stock["crown_m"]/2 + .015
    obstacles = forbidden.intersection(poly.envelope.buffer(rim+1))
    safe = poly.buffer(-stock["soil_radius_m"]).difference(obstacles.buffer(rim))
    parts = list(polygons(safe))
    if not parts:
        return np.empty((0, 2))
    step = max(.4, stock["crown_m"]*.24)
    chunks = []
    for p in parts:
        cx, cy = shapely.maximum_inscribed_circle(p, tolerance=.025).coords[0]
        lo, bot, hi, top = p.bounds
        xs = np.arange(lo+step/2, hi, step)
        ys = np.arange(bot+step/2, top, step)
        xx, yy = np.meshgrid(xs, ys)
        xx += ((np.arange(len(ys)) % 2)*.5*step)[:, None]
        ok = shapely.contains_xy(p, xx, yy)
        chunks.extend([(cx, cy), *zip(xx[ok], yy[ok])])
        # Keep the actual guide as a candidate, including very narrow green strips.
        if site.get("guide_m"):
            guide = LineString([xy(v) for v in site["guide_m"]])
            for s in np.arange(0, guide.length + step, step):
                pt = guide.interpolate(min(s, guide.length))
                if p.covers(pt):
                    chunks.append(pt.coords[0])
    return np.asarray(chunks)


def estimate_counts(part, site, stock, fixed_here, *, include_shrub_balls=True):
    """Use only the reviewed local palette. A small frontage can still carry one tree."""
    by_tier = {}
    for species in site.get("woody_palette", []):
        role = stock[species]["role"]
        if role not in LAYERS:
            raise ValueError(f"{species} 不属于木本层")
        canon = canonical_tier(role)
        if canon == "ball" and not include_shrub_balls:
            continue
        by_tier.setdefault(canon, species)
    proposed = {}
    for canon, species in by_tier.items():
        diameter = stock[species]["crown_m"]
        if site["form"] in ("row", "frontage"):
            guide = LineString([xy(p) for p in site["guide_m"]])
            spacing = positive(site.get("spacing_m", 1.65*diameter), "spacing_m")
            target = max(1, round(guide.intersection(part).length/spacing))
        else:
            target = max(1, round(part.area / ((2.5*diameter)**2 * len(by_tier))))
            if not include_shrub_balls and canon == "low" and part.area >= 120.0:
                target += 1
        proposed[species] = max(0, target-sum(canonical_tier(t["role"])==canon for t in fixed_here))
    return proposed


def place_group(part, site, stock, reservations, forbidden, all_trees, fixed_here, faces,
                *, shrub_groups=(), include_shrub_balls=True):
    form = site["form"]
    raw_wants = site.get("wood")
    if raw_wants is None:
        wants = estimate_counts(part, site, stock, fixed_here,
                                include_shrub_balls=include_shrub_balls) if form not in ("low","open") else {}
        omitted_balls = {}
    else:
        if any(n not in stock or stock[n]["role"] not in LAYERS for n in raw_wants):
            raise ValueError(f"{site['id']} 指定木本缺苗木表行或层次不符")
        omitted_balls = {}
        wants = {}
        for species_name, qty in raw_wants.items():
            qty_int = count(qty, species_name + " 株数")
            if not include_shrub_balls and canonical_tier(stock[species_name]["role"]) == "ball":
                if qty_int > 0:
                    omitted_balls[species_name] = qty_int
                continue
            wants[species_name] = qty_int
    if any(n not in stock or stock[n]["role"] not in LAYERS for n in wants):
        raise ValueError(f"{site['id']} 指定木本缺苗木表行或层次不符")
    if form in ("low", "open") and wants:
        raise ValueError(f"{site['id']} 留白区含有新增树木配额")
    if form in ("row", "frontage") and wants and not site.get("guide_m"):
        raise ValueError(f"{site['id']} 沿带种植需要种植导线 guide_m")
    guide = LineString([xy(pt) for pt in site["guide_m"]]) if site.get("guide_m") else None
    if guide is not None and guide.length <= 0:
        raise ValueError(f"{site['id']} 导线长度为零")
    low = shapely.union_all([g for _, g in reservations if g.intersects(part)])
    blocked = forbidden.union(low)
    along, back = axes(part, site)
    origin = np.array(part.centroid.coords[0])
    boundary = (np.array(part.exterior.coords)-origin)
    u0, u1 = np.min(boundary@along), np.max(boundary@along)
    v0, v1 = np.min(boundary@back), np.max(boundary@back)
    focal = np.array(xy(site["focus_m"])) if "focus_m" in site else None
    group_zones_list = [band_zones_for_shrub_group(grp, domain=part) for grp in shrub_groups]
    placed = []
    for species in sorted(wants, key=lambda n: (TIER_ORDER.index(canonical_tier(stock[n]["role"])), -stock[n]["crown_m"], n)):
        row = stock[species]
        role = row["role"]
        canon = canonical_tier(role)
        desired = count(wants[species], species + " 株数")
        points = candidates(part, site, blocked, row)
        tree_floor_map = site.get("tree_floor", {})
        hosts = (
            tree_floor_map.get(role)
            or tree_floor_map.get(canon)
            or (tree_floor_map.get("upper") if canon == "high" else (tree_floor_map.get("small") if canon == "low" else None))
        )
        if hosts and len(points):
            support = shapely.union_all([p for n,p in faces if n in hosts])
            points = points[shapely.contains_xy(support, points[:,0], points[:,1])]
        preferred_mask = None
        if group_zones_list and len(points):
            preferred_polys = [seq[0][1] for z in group_zones_list for seq in (preferred_zone_sequence(canon, z),) if seq]
            if preferred_polys:
                pref_union = shapely.union_all(preferred_polys)
                mask = shapely.contains_xy(pref_union, points[:, 0], points[:, 1])
                if mask.any():
                    preferred_mask = mask
        free_edge_union = None
        if group_zones_list:
            edge_geoms = [z["free_edge"] for z in group_zones_list if not z["free_edge"].is_empty]
            if edge_geoms:
                free_edge_union = shapely.union_all(edge_geoms)
        pocket = None
        for j in range(desired):
            if not len(points):
                break
            if guide is not None:
                target = np.array(guide.interpolate((j+.5)/desired, normalized=True).coords[0])
                if canon == "low":
                    target += back*row["crown_m"]*.30
                elif canon == "mid":
                    target += back*row["crown_m"]*.15
            else:
                # Higher crowns sit back on shoulders, flowering companions read from the approach.
                t = (j+.5)/desired
                if desired > 2 and form in ("grove", "lawn_edge"):
                    t = .11+.68*t if t < .5 else .24+.72*t
                v = {"high": .78, "mid": .58, "low": .40, "ball": .24}[canon]
                v += .12*math.sin(2.4*j + (.65 if canon == "mid" else (.95 if canon == "low" else 0)))
                target = origin + along*(u0+t*(u1-u0)) + back*(v0+v*(v1-v0))
                if j == 0 and focal is not None and canon == "high":
                    target = focal
            if canon == "ball" and form in ("grove", "island", "lawn_edge", "gateway"):
                if j % 3 == 0:
                    if j == 0 and focal is not None:
                        target = focal - back*row["crown_m"]
                    pocket = None
                elif pocket is not None:
                    dx, dy = (-1.2, .32) if j % 3 == 1 else (.52,-1.38)
                    target = pocket + row["crown_m"]*(dx*along+dy*back)
            dist = np.linalg.norm(points-target, axis=1)
            if canon == "ball" and placed:
                woody = [t["xy_m"] for t in placed if canonical_tier(t["role"]) != "ball"]
                if woody:
                    dist += .65*np.min([np.linalg.norm(points-c, axis=1) for c in woody], axis=0)
            if preferred_mask is not None:
                dist = np.where(preferred_mask, dist, dist + max(2.0, row["crown_m"] * 0.9))
            if free_edge_union is not None and len(points):
                edge_d = np.array([free_edge_union.distance(Point(pt)) for pt in points], dtype=float)
                if canon == "high":
                    dist = dist - 0.55 * np.minimum(edge_d, 4.5)
                elif canon == "mid":
                    dist = dist + 0.45 * np.abs(edge_d - 2.3)
                elif canon == "low":
                    dist = dist + 0.45 * np.abs(edge_d - 1.45)
                elif canon == "ball":
                    dist = dist + 0.85 * np.abs(edge_d - 0.85)
            valid = np.ones(len(points), dtype=bool)
            for other in all_trees:
                same = other["parcel"] == site["id"]
                gap = tier_spacing_gap(
                    canon,
                    row["crown_m"],
                    row["soil_radius_m"],
                    canonical_tier(other["role"]),
                    other["crown_m"],
                    other["soil_radius_m"],
                    same_parcel=same,
                    form=form,
                )
                valid &= np.sum((points - other["xy_m"])**2, axis=1) >= gap**2
            if not valid.any():
                break
            best = points[np.argmin(np.where(valid, dist, np.inf))].tolist()
            if canon == "ball" and j % 3 == 0:
                pocket = np.array(best)
            host_band = None
            if group_zones_list:
                pt_obj = Point(best)
                for grp_zones in group_zones_list:
                    if grp_zones["core"] is not None and grp_zones["core"].covers(pt_obj):
                        host_band = "core"
                        break
                    for b_idx, b_geom in enumerate(grp_zones["bands"], 1):
                        if b_geom.covers(pt_obj):
                            host_band = f"band_{b_idx}"
                            break
                    if host_band:
                        break
            tree = dict(parcel=site["id"], species=species, role=role, tier=canon, xy_m=best,
                        crown_m=row["crown_m"], soil_radius_m=row["soil_radius_m"], source=row["source"])
            if "height_m" in row:
                tree["height_m"] = row["height_m"]
            if host_band:
                tree["host_band"] = host_band
            tree["center_floor"] = [n for n,g in faces if g.covers(Point(best))]
            all_trees.append(tree)
            placed.append(tree)
    combined = [*placed, *fixed_here]
    totals = Counter(t["role"] for t in combined)
    canon_totals = Counter(canonical_tier(t["role"]) for t in combined)
    issues = []
    tree_total = canon_totals["high"] + canon_totals["mid"] + canon_totals["low"]
    if form not in ("open", "low") and tree_total == 0:
        issues.append("应配乔木或小乔，本块尚无树心")
    if form in ("open", "low") and fixed_here:
        issues.append("留白与保留树重合，需复核范围")
    for role, target in site.get("minimum", {}).items():
        if role not in LAYERS:
            raise ValueError(f"未知种植层次 {role}")
        canon_min = canonical_tier(role)
        if canon_min == "ball" and not include_shrub_balls:
            continue
        actual_min = canon_totals[canon_min]
        if actual_min < count(target, role):
            issues.append(f"{LAYERS[role]}需 {target} 株，实际 {actual_min} 株")
    short = {n:q-sum(t["species"]==n for t in placed) for n,q in wants.items()
             if q>sum(t["species"]==n for t in placed)}
    if "wood" in site and short:
        issues.append("指定株数未落位：" + "、".join(f"{n} {q} 株" for n,q in short.items()))
    return placed, issues, wants, short, omitted_balls


def line_parts(geom):
    if geom.geom_type in ("LineString", "LinearRing") and geom.length:
        yield geom
    else:
        for part in getattr(geom, "geoms", ()):
            yield from line_parts(part)


def write_residential(brief, dest, directory, *, shrub_balls_override=None, shrub_linework_overrides=None):
    from shrub_linework import arc_vertices
    config = brief["residential"]
    stock = stocked(config)
    project_balls = resolve_shrub_balls_option(brief, section=config, cli_override=shrub_balls_override)
    area, parcel, domain = read_areas(brief, directory)
    hard = shapely.union_all([area(g) for g in [*brief.get("protected", []), *config.get("crown_clear", [])]])
    reservations = [(r, area(r["boundary"])) for r in config.get("low_areas", [])]
    for item, _ in reservations:
        if not item.get("basis") or stock[item["floor"]]["role"] != "ground":
            raise ValueError("限植区须指定依据及低层品种")
    if brief.get("circulation") or brief.get("sightlines"):
        domain, (routes, views, _) = read_constraints(dict(brief, trees=[]), area, domain)
        cleared = [g for item,g in routes if item.get("exclude_planting", True)]
        cleared.extend(g for item,g in views if item["mode"]=="open")
        hard = hard.union(shapely.union_all(cleared))
        height_zones = []
        for item, g in sorted(views, key=lambda pair: pair[0].get("max_height_m", math.inf)):
            if item["mode"] == "low" and g.intersects(domain):
                eligible = [name for name,row in stock.items() if row["role"]=="ground" and
                            row.get("height_m", math.inf) <= item["max_height_m"]]
                name = item.get("floor", eligible[0] if eligible else None)
                if name not in eligible:
                    raise ValueError(f"{item['id']} 需登记满足维持高度的低层苗木及 height_m")
                height_zones.append((dict(floor=name, basis=item["source"]), g))
        reservations = height_zones + reservations
    doc = ezdxf.new("R2013", units=6)
    doc.appids.new(APP)
    m = doc.modelspace()
    base_layers = [("绿地边界", 8), ("灌木分种线", 94), ("分种计量面", 8),
                   ("高乔木", 3), ("中乔木", 82), ("低乔木", 72),
                   ("乔木", 3), ("小乔木", 72), ("灌木球", 96), ("保留树", 94), ("待核绿地", 1)]
    for name, color in base_layers:
        doc.layers.new(name, dxfattribs={"color": color})
    doc.layers.get("分种计量面").off()
    def tag(e, *items):
        e.set_xdata(APP, [(1000, str(s)) for s in items])
        return e.dxf.handle
    def outline(line, layer, *metadata):
        vertices = arc_vertices(line, [], .003)
        e = m.add_lwpolyline(vertices, format="xyb", close=line.is_ring, dxfattribs={"layer": layer})
        return tag(e, *metadata)
    fixed = []
    fixed_ids = set()
    for item in brief.get("trees", []):
        species = item["species"]
        diameter = positive(item["crown_m"], "保留树冠径")
        role = item.get("role", "upper")
        if role not in LAYERS or not item.get("source") or not item.get("id") or item["id"] in fixed_ids:
            raise ValueError("保留树须给依据和种植层次")
        fixed_ids.add(item["id"])
        fixed.append(dict(item, role=role, tier=canonical_tier(role), xy_m=xy(item["xy_m"]), crown_m=diameter, parcel=None,
                          soil_radius_m=number(item.get("soil_radius_m", 0), "保留根域")))
    all_trees = list(fixed)
    registered = Polygon()
    ids = set()
    records = []
    omitted_balls_total = Counter()
    for site in brief["sites"]:
        key = site["id"]
        if not isinstance(key, str) or not key.strip() or key in ids or site["form"] not in FORMS or not site.get("basis"):
            raise ValueError(f"地块编号、手法或依据无效 {key}")
        site_balls = resolve_shrub_balls_option(brief, section=config, site=site, cli_override=shrub_balls_override)
        ids.add(key)
        raw = area(site["boundary"])
        if raw.difference(parcel).area > .00001:
            raise ValueError(f"{key} 越出登记的可种范围")
        net = raw.intersection(domain)
        if net.intersection(registered).area > .00001:
            raise ValueError(f"{key} 重复登记土面")
        registered = registered.union(net)
        if net.is_empty:
            missing = 0
            omitted_empty = {}
            for n, q in site.get("wood", {}).items():
                qty_int = count(q, n)
                if not site_balls and n in stock and canonical_tier(stock[n]["role"]) == "ball":
                    if qty_int > 0:
                        omitted_empty[n] = qty_int
                        omitted_balls_total[n] += qty_int
                else:
                    missing += qty_int
            issues = ["扣除后无土面，指定的木本仍需另行落位"] if missing else []
            records.append(dict(id=key, form=site["form"], basis=site["basis"], net_m2=0,
                                shrub_balls_enabled=site_balls, omitted_balls=omitted_empty,
                                transition_mode="shrub_balls_with_layered_shrubs" if site_balls else "layered_shrub_and_low_tree",
                                counts={}, trees=[], fixed=[], faces=[], issues=issues,
                                status="review" if missing else "excluded"))
        parts = sorted(polygons(net), key=lambda p: (-p.area, p.bounds))
        allocations = {n:apportion(count(q, n), [p.area for p in parts])
                       for n,q in site.get("wood", {}).items()} if parts else {}
        for i, part in enumerate(parts, 1):
            record = dict(id=key, component=i, form=site["form"], basis=site["basis"], net_m2=part.area,
                          boundary_handles=[], faces=[], trees=[], issues=[])
            for ring in (part.exterior, *part.interiors):
                record["boundary_handles"].append(outline(ring, "绿地边界", key, i))
            here = [t for t in fixed if part.contains(Point(t["xy_m"]))]
            for t in here:
                t["parcel"] = key
            local = dict(site,wood={n:int(q[i-1]) for n,q in allocations.items()}) if "wood" in site else site
            faces, shrub_groups = floor_plan(
                part,
                site,
                reservations,
                stock,
                include_shrub_balls=site_balls,
                brief=brief,
                shrub_linework_overrides=shrub_linework_overrides,
            )
            new, issues, target, short, omitted_here = place_group(
                part, local, stock, reservations, hard, all_trees, here, faces,
                shrub_groups=shrub_groups, include_shrub_balls=site_balls,
            )
            omitted_balls_total.update(omitted_here)
            coverage = shapely.union_all([p for _, p in faces])
            err = max(coverage.symmetric_difference(part).area, sum(p.area for _, p in faces)-coverage.area)
            if err > max(.00001, part.area*1e-7):
                raise ValueError(f"{key} 分种面拼接误差 {err:.5f} m²")
            # Noding once retains each shared edge once, even when three species meet.
            boundaries = shapely.union_all([p.boundary for _, p in faces], grid_size=.000001)
            seams = shapely.line_merge(boundaries.difference(shapely.set_precision(part.boundary, .000001).buffer(.00001)))
            if shrub_groups:
                record["shrub_handles"], group_lines = draw_shrub_groups(doc, shrub_groups, key)
                record["shrub_groups"] = [dict(outer=len(list(polygons(g["shrub"]))), offsets=len(g["levels"])-1,
                                               id=g["id"], layers=len(g["levels"]), outer_curve_audit=g["outer_curve_audit"],
                                               applied_widths_m=g.get("applied_widths_m"),
                                               divider_mode=g.get("divider_mode"),
                                               dividers=len(g["dividers"]), skipped=g["skipped"]) for g in shrub_groups]
                for spec, group in zip(site["shrub_groups"], shrub_groups):
                    issues.extend(f"{group['id']}：{issue}" for issue in group["outer_curve_audit"]["issues"])
                    if group["shrub"].is_empty or (len(group["levels"]) > 1 and spec.get("dividers") and not group["dividers"]):
                        issues.append("该组团净宽未容纳所选外圈或短弧，请复核母线与可种宽度")
                seams = seams.difference(group_lines.buffer(.0001))
            record["seam_handles"] = [outline(line, "灌木分种线", key, i) for line in line_parts(seams) if line.length > .001]
            for species, p in faces:
                e = m.add_hatch(dxfattribs={"layer": "分种计量面"})
                for j, ring in enumerate((p.exterior, *p.interiors)):
                    e.paths.add_polyline_path(list(ring.coords)[:-1], is_closed=True, flags=1 if j==0 else 0)
                record["faces"].append(dict(species=species, area_m2=p.area, source=stock[species]["source"],
                                            handle=tag(e, key, i, species)))
            for tree in new:
                layer_name = dxf_layer_for_residential_role(tree["role"])
                e = m.add_circle(tree["xy_m"], tree["crown_m"]/2, dxfattribs={"layer": layer_name})
                tree["handle"] = tag(e, key, i, tree["species"])
            record.update(trees=new, fixed=[t["id"] for t in here], counts=dict(Counter(t["role"] for t in [*here,*new])),
                          canonical_counts=dict(Counter(canonical_tier(t["role"]) for t in [*here, *new])),
                          shrub_layers_actual=(max((len(g["levels"]) for g in shrub_groups), default=len({sp for sp, _ in faces}))),
                          shrub_balls_enabled=site_balls, omitted_balls=omitted_here,
                          transition_mode="shrub_balls_with_layered_shrubs" if site_balls else "layered_shrub_and_low_tree",
                          target=target, shortfall=short, topology_error_m2=err, issues=issues,
                          status="review" if issues else ("low" if site["form"] in ("low","open") else "planted"))
            records.append(record)
    for t in fixed:
        t["handle"] = tag(m.add_circle(t["xy_m"], t["crown_m"]/2, dxfattribs={"layer":"保留树"}),
                          t["id"], t["species"])
    rest = domain.difference(registered)
    for p in polygons(rest):
        for ring in (p.exterior, *p.interiors):
            outline(ring, "待核绿地", "未分配")
    review = any(r["issues"] for r in records) or rest.area > .00001
    a,b,c,d = parcel.bounds
    doc.set_modelspace_vport(height=max(d-b,c-a)*1.12, center=((a+c)/2,(b+d)/2))
    dest = Path(dest)
    with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".dxf", delete=False) as tmp:
        staged = Path(tmp.name)
    try:
        doc.saveas(staged)
        os.replace(staged, dest)
    finally:
        staged.unlink(missing_ok=True)
    effective_balls = any(r.get("shrub_balls_enabled", project_balls) for r in records) if records else project_balls
    from shrub_linework import outer_curve_summary
    return dict(status="review" if review else "ok", net_m2=domain.area, unassigned_m2=rest.area,
                outer_curve_summary=outer_curve_summary(row for site in records for row in site.get("shrub_groups", [])),
                include_shrub_balls=effective_balls, tier_summary=summarize_tiers(all_trees),
                omitted_balls=dict(omitted_balls_total),
                sites=records, fixed_trees=fixed)

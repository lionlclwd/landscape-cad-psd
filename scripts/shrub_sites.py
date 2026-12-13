"""Plan naturalistic shrub beds from reviewed site uses, environmental conditions and stock."""
import hashlib
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import Polygon, mapping, shape

from ground_patterns import polygons
from lawn_space import parse_spaces, site_beds
from planting_constraints import SEASONS, height_sections, seasonal_traits
from planting_strata import partition_bed
from site_planting import Source, major_angle, number, positive, split_ground, xy


BOOK = json.loads((Path(__file__).resolve().parents[1] / "references/shrub-site-recipes.json").read_text("utf8"))
LIGHT = {"sun", "part", "shade"}
WATER = {"dry", "fresh", "alternating", "wet"}


def stock_table(brief):
    project = "stock" in brief
    source = brief["stock"] if project else BOOK["stock"]
    if not isinstance(source, dict):
        raise ValueError("stock 应按品种或规格编号登记")
    rows = {}
    for name, row in source.items():
        if not isinstance(name, str) or not name.strip() or not isinstance(row, dict):
            raise ValueError("苗木表缺品种或规格行")
        unit = row.get("unit")
        basis = row.get("source") if project else "浙江技能库方案试排"
        if unit not in ("株", "丛", "盆") or not isinstance(basis, str) or not basis.strip():
            raise ValueError(f"{name} 需给出株、丛或盆及规格来源 source")
        if ("spacing_m" in row) == ("density_m2" in row):
            raise ValueError(f"{name} 应选定中心距 spacing_m 或面积密度 density_m2 作为排布依据")
        grid = row.get("grid", "staggered")
        if grid not in ("square", "staggered"):
            raise ValueError(f"{name} 的 grid 应为 square 或 staggered")
        factor = 1 if grid == "square" else 2 / math.sqrt(3)
        if "spacing_m" in row:
            spacing = positive(row["spacing_m"], name + " spacing_m")
        else:
            spacing = math.sqrt(factor / positive(row["density_m2"], name + " density_m2"))
        color = row.get("color", "8da47f")
        if not isinstance(color, str) or len(color) != 6 or any(c not in "0123456789abcdefABCDEF" for c in color):
            raise ValueError(f"{name} 的 color 应为 6 位 RGB")
        for key, valid in (("light", LIGHT), ("water", WATER)):
            if key in row and (not isinstance(row[key], list) or not row[key] or set(row[key]) - valid):
                raise ValueError(f"{name} 的 {key} 立地类别无效")
        if "height_m" in row:
            positive(row["height_m"], name + " height_m")
        if row.get("density_rule", "target") not in ("target", "minimum"):
            raise ValueError(f"{name} 的 density_rule 应为 target 或 minimum")
        traits = seasonal_traits(row) if project else BOOK["phenology"][name]
        rows[name] = dict(row, unit=unit, source=basis, grid=grid, spacing_m=spacing,
                          density_m2=factor / spacing**2, color=color, seasons=traits)
    return rows


def read_areas(brief, folder):
    cad = Source(brief, folder) if "cad" in brief else None

    def area(ref):
        if isinstance(ref, str):
            if cad is None:
                raise ValueError("CAD 句柄须提供 cad 与已核单位")
            return cad.area({"boundary": ref})
        if isinstance(ref, dict) and "edges" in ref:
            from residential_planting import evidenced_faces
            from shapely.geometry import LineString
            if cad is None:
                raise ValueError("共边拼面需要源 CAD")
            faces = evidenced_faces([LineString(cad.vertices(h)) for h in ref["edges"]],
                                    [xy(p) for p in ref["seeds_m"]], ref["snap_m"])
            if not faces:
                raise ValueError("开线网内未找到由已核种植点指认的闭合面")
            return shapely.union_all(faces)
        face = shape(ref)
        if face.geom_type not in ("Polygon", "MultiPolygon") or face.is_empty or not face.is_valid:
            raise ValueError("边界和扣除区应为有效 Polygon 或 MultiPolygon")
        return face

    parcel = area(brief["plantable"])
    masks = [area(m) for m in brief.get("protected", [])]
    return area, parcel, parcel.difference(shapely.union_all(masks))


def axes(poly, site):
    angle = math.radians(number(site.get("bearing_deg", major_angle(poly)), "bearing_deg", -math.inf))
    along = np.array([math.cos(angle), math.sin(angle)])
    back = np.array([-along[1], along[0]])
    if "view_from_m" in site:
        toward = np.asarray(xy(site["view_from_m"])) - poly.centroid.coords[0]
        # An end-on approach looks down the long axis of a narrow green rather than across it.
        if "bearing_deg" not in site and abs(toward @ back) < .45 * abs(toward @ along):
            along, back = back, -along
        if toward @ back > 0:
            back = -back
    return along, back


def bands(poly, names, shares, along, back, wave, ordinal=0):
    if len(names) == 1:
        return [(names[0], poly)], []
    bed = dict(id="bed", shape=poly, anchor=poly.centroid.coords[0], edge_index={})
    recipe = [dict(species=name, share=float(share) / sum(shares)) for name, share in zip(names, shares)]
    faces, seams = partition_bed(bed, recipe, "", ordinal, along, back, 0, wave)
    return [(f["species"], f["shape"]) for f in faces], [s["knots"] for s in seams]


def split_spaces(spaces, net, parts):
    if not spaces or len(parts) == 1:
        return [spaces] * len(parts)
    result = [[] for part in parts]
    for key, role, mask in parse_spaces(spaces, net):
        assigned = 0.
        for part, items in zip(parts, result):
            pieces = list(polygons(mask.intersection(part)))
            if pieces:
                clipped = shapely.union_all(pieces)
                items.append(dict(id=key, role=role, geometry=mapping(clipped)))
                assigned += clipped.area
        if not assigned or abs(assigned - mask.area) > max(1e-7, mask.area*1e-8):
            raise ValueError(f"{key} 的空间面没有完整分配到净地块")
    return result


def hosts(poly, method, cover, along, back, rng, tolerance, *, spaces=(), reports=None):
    if method == "edge":
        extents, report = site_beds(poly, cover, along, back, spaces, tolerance)
        if reports is not None:
            reports.append(report)
        return extents
    if spaces:
        raise ValueError("spaces 只能用于单面观赏区 edge")
    if cover == 1:
        return [poly]
    if method == "island":
        # Use the same fitted island contour even when the planted share exceeds half.
        angle = math.degrees(math.atan2(along[1], along[0]))
        faces = split_ground(poly, ["bed", "open"], [cover, 1-cover], "island", angle,
                             rng, tolerance, 0, island_input_order=True)
    else:
        faces, _ = bands(poly, ["open", "bed"], [1-cover, cover], along, back, 1.75)
    return [p for label, p in faces if label == "bed" and p.area > 1e-9]


def seasonal_order(names, stock, focus):
    return sorted(names, key=lambda n: -len(set(focus).intersection(stock[n]["seasons"])))


def ring_spec(poly, names, stock, focus):
    ordered = sorted(names, key=lambda n: stock[n]["height_m"])
    # Limit each inset by the actual soil that survives it. Keep a full core on thin islands.
    depth = 2 * shapely.maximum_inscribed_circle(poly, tolerance=.025).length
    widths, palettes, dividers = [], [], []
    for tier in range(min(2, len(ordered)-1)):
        candidates = ordered[tier:min(tier+3, len(ordered)-1)]
        step = max(stock[n]["spacing_m"] for n in candidates)
        width = max(2 * step, depth * (.14 if tier == 0 else .12))
        if 2 * (sum(widths) + width) + stock[ordered[-1]]["spacing_m"] > depth:
            break
        widths.append(width)
        palettes.append(seasonal_order(candidates, stock, focus))
        if len(candidates) > 1:
            count = max(2, round(poly.exterior.length / max(7*step, 2.8*depth)))
            # An even cycle is two-colourable, including the closing seam.
            count += count % 2
            for k in range(count):
                dividers.append(dict(band=tier+1, at=(k+.25+.39*tier)/count, sagitta=width*.14*(-1)**k))
    # On a narrow remnant, use the low matrix. A taller centre needs transverse room.
    core = ordered[-1] if widths or len(ordered) == 1 else seasonal_order(ordered[:2], stock, focus)[0]
    return dict(outer=mapping(poly), widths_m=widths, dividers=dividers, species=palettes,
                core_species=core, outer_radius_m=0, min_component_area_m2=0,
                min_component_width_m=stock[core]["spacing_m"] if widths else 0)


def directional_layout(poly, method, names, stock, along, back, focus):
    ordered = sorted(names, key=lambda n: stock[n]["height_m"])
    coords = np.asarray(poly.exterior.coords) - poly.centroid.coords[0]
    depth = np.ptp(coords @ back)
    step = max(stock[n]["spacing_m"] for n in names)
    # One continuous front matrix, larger rear masses, repeated accents along a long walk.
    n_tiers = max(1, min(len(names), 3, int(depth / (3*step))))
    if method in ("ribbon", "drift"):
        n_tiers = 1
    tiers = [list(v) for v in np.array_split(np.asarray(ordered, dtype=object), n_tiers)]
    weights = [1] if n_tiers == 1 else ([.46, .54] if n_tiers == 2 else [.36, .29, .35])
    layers, seams = bands(poly, range(n_tiers), weights, along, back, 1.4)
    faces = []
    for tier, patch in layers:
        palette = seasonal_order(tiers[tier], stock, focus)
        run = np.ptp((np.asarray(patch.exterior.coords) - poly.centroid.coords[0]) @ along)
        period = max(6*step, min(depth * 1.2, 9), 2.6)
        count = max(1, round(run / period)) if len(palette) > 1 else 1
        if n_tiers > 1 and tier == 0:
            count = 1
        labels = [palette[i % len(palette)] for i in range(count)]
        shares = [1.25 if i % 3 == 0 else .85 for i in range(count)]
        # Transverse drifts have a gently oblique shared edge through the length of the bed.
        skew = .38 if method == "drift" else .18
        transverse = back + skew*along
        transverse /= np.linalg.norm(transverse)
        normal = along - skew*back
        normal /= np.linalg.norm(normal)
        parts, joints = bands(patch, labels, shares, transverse, normal, min(.85, 2*depth/run), tier+1)
        faces.extend(parts)
        seams.extend(joints)
    return faces, seams


def site_palette(site, profile, stock):
    explicit = "palette" in site
    names = site.get("palette", profile["palette"])
    if not explicit:
        names = list(dict.fromkeys([*names, *(n for n,r in stock.items() if site["scene"] in r.get("scenes", []))]))
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names) or len(set(names)) != len(names):
        raise ValueError(f"{site['id']} 的 palette 应为不重复的品种或规格编号列表")
    if explicit and set(names) - stock.keys():
        raise ValueError(f"{site['id']} 的指定品种缺苗木表行：{', '.join(n for n in names if n not in stock)}")
    cap = positive(site["max_height_m"], "max_height_m") if "max_height_m" in site else math.inf
    return [n for n in names if n in stock and site["light"] in stock[n].get("light", ())
            and site["water"] in stock[n].get("water", ()) and stock[n].get("height_m", math.inf) <= cap
            and "height_m" in stock[n]]


def site_groups(brief, read_area, parcel, domain, stock, tolerance, views):
    sites, groups, assigned, boundaries = [], [], Polygon(), {}
    for site in brief["sites"]:
        key = site.get("id")
        if not isinstance(key, str) or not key.strip() or key in boundaries:
            raise ValueError("场地需要唯一 id")
        raw = read_area(site["boundary"])
        boundaries[key] = raw
        if raw.difference(parcel).area > max(1e-7, raw.area*1e-8):
            raise ValueError(f"{key} 的登记边界越出 plantable")
        net = raw.intersection(domain)
        if net.intersection(assigned).area > max(1e-7, net.area*1e-8):
            raise ValueError(f"{key} 与已登记场地重叠")
        assigned = assigned.union(net)
        scene = site.get("scene")
        focus = site.get("season_focus", [])
        if not isinstance(focus, list) or set(focus) - set(SEASONS):
            raise ValueError(f"{key} 的 season_focus 应登记春夏秋冬的季节代号")
        record = dict(id=key, scene=scene, net_m2=net.area, excluded_m2=raw.area-net.area,
                      planted_m2=0., season_focus=focus, faces=[], issues=[])
        sites.append(record)
        spaces = site.get("spaces", [])
        profile = BOOK["scenes"].get(scene)
        if not isinstance(spaces, list):
            raise ValueError(f"{key} 的 spaces 应为列表")
        if spaces and (net.area <= 1e-9 or not profile or profile["method"] != "edge"):
            raise ValueError(f"{key} 的 spaces 需要有可种净面的单面观赏区 edge")
        if net.area <= 1e-9:
            record["status"] = "excluded"
            continue
        if profile is None:
            record["issues"].append("场地用途待核")
            continue
        method = profile["method"]
        cover = number(site.get("cover", profile["cover"]), "cover", 0, 1)
        if method == "open" and cover:
            raise ValueError(f"{key} 的开敞保留区 cover 应为 0")
        record.update(method=method, target_cover=cover)
        if not cover:
            if spaces:
                raise ValueError(f"{key} 的 spaces 需要正的 cover")
            record["status"] = "open"
            continue
        if site.get("light") not in LIGHT or site.get("water") not in WATER:
            record["issues"].append("光照或水分分区待核")
        elif method == "edge" and "view_from_m" not in site:
            record["issues"].append("单面观赏区缺少主视点 view_from_m")
        else:
            names = site_palette(site, profile, stock)
            record["eligible"] = names
            if "palette" in site:
                record["filtered"] = [n for n in site["palette"] if n not in names]
            if not names:
                record["issues"].append("缺少符合本区光照、水分及限高的已登记苗木规格")
        if record["issues"]:
            if spaces:
                raise ValueError(f"{key} 的 spaces 无法落实：{record['issues'][0]}")
            continue
        rng = np.random.default_rng(int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big"))
        parts = list(polygons(net))
        reports = []
        for part, local in zip(parts, split_spaces(spaces, net, parts)):
            along, back = axes(part, site)
            for extent in hosts(part, method, cover, along, back, rng, tolerance, spaces=local, reports=reports):
                for host, cap, view_id in height_sections(extent, site.get("max_height_m", math.inf), views):
                    suitable = [n for n in names if stock[n]["height_m"] <= cap]
                    if not suitable:
                        record["issues"].append(f"{view_id} 内 {host.area:.2f} m² 缺少符合限高的苗木")
                        continue
                    smallest = min(stock[n]["spacing_m"] for n in suitable)
                    if host.buffer(-.48*smallest).is_empty:
                        record.setdefault("retired_fragments", []).append(
                            dict(area_m2=host.area, xy_m=list(host.representative_point().coords[0]),
                                 reason="扣除后净宽容不下一行", min_spacing_m=smallest))
                        continue
                    if method == "island":
                        spec = ring_spec(host, suitable, stock, focus)
                    else:
                        faces, seams = directional_layout(host, method, suitable, stock, along, back, focus)
                        spec = dict(faces=faces, seams=seams)
                    groups.append(dict(spec, host=host, site=record, view_id=view_id))
        if reports:
            record["lawn_space"] = dict(parts=reports)
            if spaces and (record["issues"] or record.get("retired_fragments")):
                reason = record["issues"][0] if record["issues"] else "扣除后净宽容不下一行"
                raise ValueError(f"{key} 的 spaces 和目标面积无法落实：{reason}")
    remainder = domain.difference(assigned)
    return groups, dict(sites=sites, protected_m2=parcel.area-domain.area,
                        unassigned_m2=remainder.area, net_m2=domain.area), boundaries, remainder


def stations(poly, row):
    """Compare phases on the long axis. Keep half a spacing to every edge, including holes."""
    step, stagger = row["spacing_m"], row["grid"] == "staggered"
    row_step = step * (math.sqrt(3)/2 if stagger else 1)
    eps = min(step*1e-6, 1e-8)
    # GEOS can collapse an exactly single-row bed when eroded to machine precision.
    # This broader prefilter leaves the final setback check to exact boundary distances.
    safe = poly.buffer(-.48*step)
    if safe.is_empty:
        return np.empty((0, 2))
    shapely.prepare(safe)
    rim = poly.boundary
    shapely.prepare(rim)
    angle = math.radians(major_angle(poly))
    along = np.array([math.cos(angle), math.sin(angle)])
    axes_matrix = np.array([along, [-along[1], along[0]]])
    origin = np.asarray(poly.centroid.coords[0])
    local = (np.asarray(poly.exterior.coords) - origin) @ axes_matrix.T
    low, high = local.min(axis=0), local.max(axis=0)
    origin = origin + ((low+high)/2) @ axes_matrix
    rx, ry = np.ceil((high-low) / (2*np.array([step, row_step]))).astype(int) + 1
    columns = np.arange(-rx, rx+1)
    best = np.empty((0, 2))
    for ox, oy in ((0, 0), (.5, 0), (0, .5), (.5, .5)):
        chunks = []
        for j in range(-ry, ry+1):
            shift = ox + (.5*(j % 2) if stagger else 0)
            points = origin + (columns+shift)[:, None]*step*along + (j+oy)*row_step*axes_matrix[1]
            points = points[shapely.intersects_xy(safe, points[:, 0], points[:, 1])]
            if len(points):
                valid = ~shapely.dwithin(rim, shapely.points(points), step/2-2*eps)
                chunks.append(points[valid])
        if chunks and sum(map(len, chunks)) > len(best):
            best = np.concatenate(chunks)
    return best


def plant_face(model, hatch, face, name, row, site_id):
    points = stations(face, row)
    doc = model.doc
    if "SHRUB-STATIONS" not in doc.layers:
        doc.layers.new("SHRUB-STATIONS", dxfattribs={"color":8})
        block = doc.blocks.new("SHRUB-STATION")
        block.add_circle((0, 0), .13, dxfattribs={"layer":"0"})
        doc.appids.new("SHRUB_PLANTING")
    handle = hatch.dxf.handle
    tags = [(1000, site_id), (1000, name), (1000, row["unit"]), (1040, row["spacing_m"])]
    hatch.set_xdata("SHRUB_PLANTING", [*tags, (1071, len(points)), (1000, row["source"])])
    for p in points:
        item = model.add_blockref("SHRUB-STATION", p, dxfattribs={"layer":"SHRUB-STATIONS",
                                  "xscale":row["spacing_m"], "yscale":row["spacing_m"]})
        item.set_xdata("SHRUB_PLANTING", [(1005, handle)])
    rule = row.get("density_rule", "target")
    expected = face.area * row["density_m2"]
    target = math.ceil(expected-1e-9) if rule == "minimum" else math.floor(expected+.5)
    return dict(handle=handle, species=name, source=row["source"], unit=row["unit"], grid=row["grid"],
                spacing_m=row["spacing_m"], density_m2=row["density_m2"], area_m2=face.area,
                theoretical=target, placed=len(points), delta=len(points)-target, density_rule=rule)


def finish_sites(report, stock_basis, stock):
    totals = {}
    for site in report["sites"]:
        counts = Counter()
        for face in site["faces"]:
            counts[face["unit"]] += face["placed"]
            key = face["species"], face["unit"]
            row = totals.setdefault(key, dict(species=key[0], unit=key[1], source=face["source"],
                                              area_m2=0., theoretical=0, placed=0))
            for field in ("area_m2", "theoretical", "placed"):
                row[field] += face[field]
            if not face["placed"]:
                site["issues"].append(f"分种面 {face['handle']} 容不下 {face['species']} 的登记株距")
            elif face["density_rule"] == "minimum" and face["delta"] < 0:
                site["issues"].append(f"分种面 {face['handle']} 较最低密度少 {-face['delta']}{face['unit']}")
        site["counts"] = dict(counts)
        present = list(dict.fromkeys(f["species"] for f in site["faces"] if f["placed"]))
        site["seasons"] = {s:{n:stock[n]["seasons"][s] for n in present if s in stock[n]["seasons"]}
                           for s in SEASONS}
        canopy = [t for t in report["analysis"]["trees"] if site["id"] in t["center_sites"] or
                  any(p["site"] == site["id"] for p in t["underplanting"])]
        site["canopy_seasons"] = {s:{t["id"]:t["seasons"][s] for t in canopy if s in t["seasons"]} for s in SEASONS}
        site["season_gaps"] = [s for s in site["season_focus"] if not (site["seasons"][s] or site["canopy_seasons"][s])]
        if site["season_gaps"]:
            site["issues"].append("本区乔木及实排下层缺已登记的目标季相：" + "、".join(site["season_gaps"]))
        site["planted_m2"] = sum(f["area_m2"] for f in site["faces"])
        retired = sum(f["area_m2"] for f in site.get("retired_fragments", []))
        if "target_cover" in site and not site["issues"] and site["net_m2"] > 0:
            if site["target_cover"] and not any(counts.values()):
                site["issues"].append("本区净宽容不下登记苗木，请核实边界或更换规格")
            elif abs(site["net_m2"]*site["target_cover"] - site["planted_m2"] - retired) > max(1e-5, site["net_m2"]*1e-5):
                site["issues"].append("实际成片面积与目标面积有差额，请核可种宽度")
        site.setdefault("status", "review" if site["issues"] else "planted")
    layout_review = report["unassigned_m2"] > 1e-6 or any(s["issues"] for s in report["sites"])
    report.update(stock_basis=stock_basis, schedule=list(totals.values()),
                  layout_status="review" if layout_review else "ok",
                  status="review" if layout_review or report["analysis"]["review"] else "ok")

"""Apply registered circulation and view envelopes to planting; relate measured trees to them."""
from itertools import combinations
from math import inf, hypot

import shapely
from shapely.geometry import LineString, Point

from ground_patterns import polygons
from site_planting import number, positive, xy

SEASONS = ("spring", "summer", "autumn", "winter")
PEOPLE = {"pedestrian", "accessible", "cycle"}
VEHICLES = {"vehicle", "service", "fire"}


def records(items):
    ids = set()
    for item in items:
        key = item.get("id")
        if not isinstance(key, str) or not key.strip() or key in ids or not item.get("source"):
            raise ValueError("分析对象需要独立编号 id 和实际依据 source")
        ids.add(key)
        yield item


def seasonal_traits(row):
    traits = row.get("seasons", {})
    if not isinstance(traits, dict) or set(traits) - set(SEASONS) or not all(
            isinstance(value, str) and value.strip() for value in traits.values()):
        raise ValueError("seasons 应按 spring、summer、autumn、winter 登记实际观赏特征")
    return traits


def read_constraints(brief, area, domain):
    routes, views, trees, masks = [], [], [], []
    for item in records(brief.get("circulation", [])):
        kind = item.get("kind")
        if kind not in PEOPLE | VEHICLES or not ("boundary" in item or "line_m" in item):
            raise ValueError(f"{item['id']} 需登记流线类型与净空边界")
        line = None
        if "line_m" in item:
            line = LineString([xy(p) for p in item["line_m"]])
            if not line.is_simple or line.length <= 0:
                raise ValueError(f"{item['id']} 需有效的通行中心线")
        if "boundary" in item:
            geom = area(item["boundary"])
            if line is not None and not geom.buffer(1e-7).covers(line):
                raise ValueError(f"{item['id']} 流线偏离已核通行包络")
        elif kind in PEOPLE:
            geom = line.buffer(positive(item["width_m"], "width_m")/2, cap_style="flat")
        else:
            raise ValueError(f"{item['id']} 车辆应提供经核实的车道或扫掠包络面")
        if "clear_height_m" in item:
            positive(item["clear_height_m"], "clear_height_m")
        if "surface_z_m" in item:
            number(item["surface_z_m"], "surface_z_m", -inf)
        if type(item.get("exclude_planting", True)) is not bool:
            raise ValueError("exclude_planting 应为布尔值")
        routes.append((item, geom))
        if item.get("exclude_planting", True):
            masks.append(geom)
    for item in records(brief.get("sightlines", [])):
        if item.get("mode") not in ("open", "low", "screen"):
            raise ValueError(f"{item['id']} 视域应登记 open、low 或 screen")
        geom = area(item["boundary"])
        if item["mode"] == "low":
            positive(item.get("max_height_m"), "max_height_m")
        elif item["mode"] == "open":
            masks.append(geom)
        views.append((item, geom))
    for item in records(brief.get("trees", [])):
        if not isinstance(item.get("species"), str) or not item["species"].strip():
            raise ValueError(f"{item['id']} 缺树种")
        center = Point(xy(item["xy_m"]))
        diameter = positive(item["crown_m"], "crown_m")
        if "crown_base_m" in item:
            number(item["crown_base_m"], "crown_base_m")
        if "ground_z_m" in item:
            number(item["ground_z_m"], "ground_z_m", -inf)
        if "keepout_radius_m" in item:
            masks.append(center.buffer(positive(item["keepout_radius_m"], "keepout_radius_m"), quad_segs=32))
        if "height_m" in item and positive(item["height_m"], "height_m") < item.get("crown_base_m", 0):
            raise ValueError(f"{item['id']} 树高低于冠底")
        seasonal_traits(item)
        trees.append((item, center, center.buffer(diameter/2, quad_segs=32)))
    return domain.difference(shapely.union_all(masks)), (routes, views, trees)


def height_sections(host, cap, views):
    """Disjoint soil pieces ordered by strictest local height, each attributed to its view."""
    rest = host
    for item, geom in sorted(views, key=lambda v: v[0].get("max_height_m", inf)):
        if item["mode"] != "low" or item["max_height_m"] >= cap or not rest.intersects(geom):
            continue
        for part in polygons(rest.intersection(geom)):
            yield part, item["max_height_m"], item["id"]
        rest = rest.difference(geom)
    for part in polygons(rest):
        yield part, cap, None


def sight_section(view, site_beds, trees):
    """Test supplied survey stations against soil, planted heights, surveyed obstacles and crowns."""
    section = view["section"]
    def station_xyz(key):
        p = section[key]
        if len(p) != 3:
            raise ValueError(f"{view['id']} 的 {key} 应给出平面坐标和绝对标高")
        return [number(v, key, -inf) for v in p]
    eye, target = station_xyz("eye_xyz_m"), station_xyz("target_xyz_m")
    if hypot(target[0]-eye[0], target[1]-eye[1]) <= 1e-8:
        raise ValueError(f"{view['id']} 视线剖面缺水平长度")
    samples = section.get("samples")
    if not samples:
        raise ValueError(f"{view['id']} 视线剖面缺地面采样标高")
    margin = number(section.get("margin_m", 0), "margin_m")
    results = []
    for sample in samples:
        t = number(sample["t"], "t", 0, 1)
        x, y, z = [a+t*(b-a) for a,b in zip(eye,target)]
        pt = Point(x, y)
        ground = number(sample["ground_z_m"], "ground_z_m", -inf)
        blocked = ["地面"] if ground >= z-margin else []
        unknown = []
        for _, species, p, height in site_beds:
            if p.covers(pt) and ground+height >= z-margin:
                blocked.append(species)
        if "obstacle_top_z_m" in sample and number(sample["obstacle_top_z_m"], "obstacle_top_z_m", -inf) >= z-margin:
            blocked.append("落地遮挡物")
        for tree, _, crown in trees:
            if not crown.covers(pt):
                continue
            if not all(k in tree for k in ("ground_z_m","crown_base_m","height_m")):
                unknown.append(tree["id"])
            elif tree["ground_z_m"] + tree["crown_base_m"] <= z+margin and tree["ground_z_m"] + tree["height_m"] >= z-margin:
                blocked.append(tree["id"])
        results.append(dict(t=t, xy_m=[x,y], sight_z_m=z, ground_z_m=ground, blocked_by=blocked, unknown=unknown))
    return results


def draw_analysis(doc, controls, site_beds, site_bounds):
    routes, views, trees = controls
    model = doc.modelspace()
    doc.appids.new("PLANT_ANALYSIS")

    def layer(name, color):
        if name not in doc.layers:
            doc.layers.new(name, dxfattribs={"color":color}).off()
        return name

    def trace(item, geom, name, color):
        handles = []
        for p in polygons(geom):
            for ring in (p.exterior, *p.interiors):
                e = model.add_lwpolyline(list(ring.coords)[:-1], close=True,
                                         dxfattribs={"layer":layer(name, color)})
                e.set_xdata("PLANT_ANALYSIS", [(1000,item["id"])])
                handles.append(e.dxf.handle)
        return {**{k:v for k,v in item.items() if k not in ("boundary","line_m")},
                "handles":handles, "area_m2":geom.area}

    flow = [trace(i, g, "FLOW-"+i["kind"].upper(), 4) for i,g in routes]
    for row, (item, _) in zip(flow, routes):
        if "line_m" in item:
            line = LineString(item["line_m"])
            e = model.add_lwpolyline(list(line.coords), dxfattribs={"layer":layer("FLOW-AXIS", 5)})
            e.set_xdata("PLANT_ANALYSIS", [(1000,item["id"])])
            row.update(axis_handle=e.dxf.handle, length_m=line.length)
    sight = [trace(i, g, "VIEW-"+i["mode"].upper(), 30) for i,g in views]
    for row, (item, _) in zip(sight, views):
        if "section" in item:
            row["samples"] = sight_section(item, site_beds, trees)
    conflicts = []
    for (first, a), (second, b) in combinations(routes, 2):
        kinds = {first["kind"], second["kind"]}
        overlap = a.intersection(b)
        if overlap.area <= 1e-8:
            continue
        levels = first.get("level"), second.get("level")
        relation = "level_unknown" if None in levels else ("at_grade" if levels[0] == levels[1] else "different_levels")
        if kinds <= VEHICLES:
            kind = "vehicle_merge"
        elif kinds & VEHICLES:
            kind = "people_vehicle"
        elif "cycle" in kinds and len(kinds) > 1:
            kind = "cycle_pedestrian"
        else:
            kind = "shared_route"
        for p in polygons(overlap):
            conflicts.append(dict(routes=[first["id"], second["id"]], kind=kind, relation=relation,
                                  xy_m=list(p.representative_point().coords[0]), area_m2=p.area))

    canopy = []
    for tree, center, crown in trees:
        e = model.add_circle(center.coords[0], tree["crown_m"]/2, dxfattribs={"layer":layer("TREE-REFERENCE", 94)})
        e.set_xdata("PLANT_ANALYSIS", [(1000,tree["id"]), (1000,tree["species"])])
        pairs = []
        for site_id, name, face, _ in site_beds:
            if crown.intersects(face):
                overlap = crown.intersection(face).area
                if overlap > 1e-8:
                    pairs.append(dict(site=site_id, species=name, under_crown_m2=overlap))
        checks = []
        for route, envelope in routes:
            if not crown.intersects(envelope):
                continue
            if envelope.covers(center) and route.get("exclude_planting", True):
                status = "trunk_in_route"
            elif all(k in tree for k in ("ground_z_m","crown_base_m")) and all(
                    k in route for k in ("surface_z_m","clear_height_m")):
                clearance = tree["ground_z_m"]+tree["crown_base_m"]-route["surface_z_m"]
                status = "meets_given_clearance" if clearance >= route["clear_height_m"] else "clearance_conflict"
            else:
                status = "needs_section"
            checks.append(dict(route=route["id"], status=status))
        canopy.append(dict(id=tree["id"], species=tree["species"], source=tree["source"], handle=e.dxf.handle,
                           seasons=seasonal_traits(tree), underplanting=pairs, route_checks=checks,
                           center_sites=[key for key,bound in site_bounds.items() if bound.covers(center)],
                           view_sections=[i["id"] for i,g in views if crown.intersects(g)]))
    review = [dict(objects=c["routes"], reason=c["kind"] + "/" + c["relation"]) for c in conflicts
              if c["relation"] != "different_levels" and c["kind"] != "shared_route"]
    for tree in canopy:
        review.extend(dict(objects=[tree["id"], r["route"]], reason=r["status"]) for r in tree["route_checks"]
                      if r["status"] != "meets_given_clearance")
        review.extend(dict(objects=[tree["id"], view], reason="tree_view_section") for view in tree["view_sections"])
    review.extend(dict(objects=[v["id"]], reason="screen_section") for v in sight if v["mode"] == "screen")
    for view in sight:
        if view["mode"] in ("open", "low") and any(s["blocked_by"] or s["unknown"] for s in view.get("samples", [])):
            review.append(dict(objects=[view["id"]], reason="view_sample_obstructed_or_unknown"))
    return dict(circulation=flow, crossings=conflicts, sightlines=sight, trees=canopy, review=review)
